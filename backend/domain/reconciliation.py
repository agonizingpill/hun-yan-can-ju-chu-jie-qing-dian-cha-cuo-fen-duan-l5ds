"""撤席对账：三段回单 + 缺件箱整段分配建议。

规则（对应撤席对账需求）：
- 每箱缺件全算在一个交接段；
- 已归责（responsible_segment 已定）的箱先按归责段扣除件数；
- 其余缺件箱在三段间分配，使三段总数分别对上回单，并取模型票比之和最高的分法；
- 三段回单未到齐或任何分法都凑不平，则整台不出建议；
- 新缺件箱签入、回单改数、归责都会推高宴台账版本并撤下旧建议；
- 建议在事务外按某版本快照计算，落库前锁宴台行复核版本，版本已变就按新账重算。
"""
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from core.audit import record
from core.db import transaction
from domain.evidence_tables import counts, issues
from domain.labels import ReconciliationStatus, SEGMENT_VALUES
from domain.manifest import banquet_tables, placements
from domain.readback import all_rows, one
from domain.reconcile_solver import solve
from domain.reconciliation_tables import receipts, reconciliation_lines, reconciliations

# 建议求解在锁外进行，账在计算中变动时按新账重算的上限。
MAX_RECOMPUTE = 6


def collect_snapshot(conn, table_code):
    """读某宴台当前对账账：三段回单 + 全部清点缺件箱（含已归责/已结案）。"""
    placements_rows = all_rows(conn, placements, placements.c.table_code == table_code)
    case_rows = []
    for placement in placements_rows:
        frame = conn.execute(select(counts).where(
            counts.c.placement_code == placement['code'])).mappings().first()
        if frame is None or frame['missing'] <= 0:
            continue
        issue = conn.execute(select(issues).where(
            issues.c.frame_code == frame['code'])).mappings().first()
        if issue is None or issue['category'] != 'count_loss':
            continue
        case_rows.append({'issue_code': issue['code'], 'case_code': placement['case_code'],
                          'missing': frame['missing'], 'fixed': issue['responsible_segment'],
                          'votes': frame['votes'], 'state': issue['state']})
    receipt_rows = [dict(row) for row in conn.execute(select(receipts).where(
        receipts.c.table_code == table_code).order_by(receipts.c.segment)).mappings()]
    receipt_map = {row['segment']: row['missing_total'] for row in receipt_rows}
    return case_rows, receipt_map


def bump_ledger(conn, table_code):
    """锁宴台行、账版本 +1，并撤下该台所有现行建议。

    仅由三类账变调用：新缺件箱签入、回单改数、归责。调用方须已在同一事务内，
    且按“先宴台行后箱/差错行”的顺序加锁以避免死锁。
    """
    table = one(conn, banquet_tables, table_code, lock=True)
    conn.execute(banquet_tables.update().where(banquet_tables.c.code == table_code)
                 .values(ledger_version=table['ledger_version'] + 1))
    conn.execute(reconciliations.update()
                 .where(reconciliations.c.table_code == table_code,
                        reconciliations.c.active.is_(True))
                 .values(active=False, status=ReconciliationStatus.WITHDRAWN))
    return table['ledger_version'] + 1


def record_receipt(form, user):
    """回单签入或改数：同宴台同段覆盖，照收并按新账重算（撤旧建议、版本 +1）。"""
    with transaction() as conn:
        one(conn, banquet_tables, form.table_code, lock=True)
        version = bump_ledger(conn, form.table_code)
        values = {'table_code': form.table_code, 'segment': form.segment,
                  'missing_total': form.missing_total, 'entered_by': user['sub']}
        if conn.dialect.name == 'postgresql':
            from sqlalchemy.dialects.postgresql import insert as dialect_insert
        else:  # 测试用 SQLite：同样支持 on_conflict_do_update
            from sqlalchemy.dialects.sqlite import insert as dialect_insert
        conn.execute(dialect_insert(receipts).values(**values).on_conflict_do_update(
            index_elements=['table_code', 'segment'],
            set_={'missing_total': form.missing_total, 'entered_by': user['sub']}))
        record(conn, user,
               f'receipt:{form.table_code}:{form.segment}:{form.missing_total}:v{version}')
        saved = conn.execute(select(receipts).where(
            receipts.c.table_code == form.table_code,
            receipts.c.segment == form.segment)).mappings().one()
    return dict(saved)


def suggest(table_code, user):
    """生成（或复用现行）对账建议；账在计算中变动则按新账重算。"""
    for _ in range(MAX_RECOMPUTE):
        # 1) 事务外取某版本的账快照，求解在锁外进行，不阻塞归责与回单签入。
        with transaction() as conn:
            table = one(conn, banquet_tables, table_code)
            base_version = table['ledger_version']
            case_rows, receipt_map = collect_snapshot(conn, table_code)
        if any(segment not in receipt_map for segment in SEGMENT_VALUES):
            return {'table_code': table_code, 'ledger_version': base_version, 'status': 'unavailable',
                    'reason': '三段回单未到齐', 'receipts': _receipt_payload(receipt_map), 'lines': []}
        if not case_rows:
            return {'table_code': table_code, 'ledger_version': base_version, 'status': 'unavailable',
                    'reason': '该宴台暂无清点缺件箱，无需对账',
                    'receipts': _receipt_payload(receipt_map), 'lines': []}
        snapshot = {'targets': {seg: receipt_map[seg] for seg in SEGMENT_VALUES}, 'cases': case_rows}
        plan = solve(snapshot)
        if plan is None:
            return {'table_code': table_code, 'ledger_version': base_version, 'status': 'unavailable',
                    'reason': '现有缺件箱无法与三段回单凑平，整台不出建议',
                    'receipts': _receipt_payload(receipt_map), 'lines': []}
        # 2) 锁宴台行复核版本：算到一半账变了就丢弃结果，按新账重算。
        with transaction() as conn:
            table = one(conn, banquet_tables, table_code, lock=True)
            if table['ledger_version'] != base_version:
                record(conn, user, f'reconcile:stale:{table_code}:v{base_version}')
                continue
            existing = conn.execute(select(reconciliations).where(
                reconciliations.c.table_code == table_code,
                reconciliations.c.ledger_version == base_version,
                reconciliations.c.active.is_(True))).mappings().first()
            if existing is not None:
                return _load_run(conn, existing)
            run_code = 'RUN-' + uuid4().hex[:22].upper()
            conn.execute(reconciliations.insert().values(
                code=run_code, table_code=table_code, ledger_version=base_version,
                active=True, status=ReconciliationStatus.AVAILABLE,
                total_score=plan['total_score'], created_by=user['sub']))
            for line in plan['lines']:
                conn.execute(reconciliation_lines.insert().values(
                    run_code=run_code, issue_code=line['issue_code'], case_code=line['case_code'],
                    segment=line['segment'], missing=line['missing'], score=line['score'],
                    source=line['source']))
            record(conn, user, f'reconcile:{run_code}:{table_code}:v{base_version}')
            return _load_run(conn, conn.execute(select(reconciliations).where(
                reconciliations.c.code == run_code)).mappings().one())
    raise HTTPException(409, '对账账本变动频繁，请稍后再试')


def _receipt_payload(receipt_map):
    return [{'segment': seg, 'missing_total': receipt_map.get(seg)} for seg in SEGMENT_VALUES]


def _load_run(conn, run):
    lines = [dict(row) for row in conn.execute(select(reconciliation_lines).where(
        reconciliation_lines.c.run_code == run['code']).order_by(
        reconciliation_lines.c.case_code)).mappings()]
    return {**dict(run), 'lines': lines}


def reconciliation_view(table_code):
    """撤席页读取：三段回单、现行建议（无则 None）、最近一条建议的状态。"""
    with transaction() as conn:
        one(conn, banquet_tables, table_code)
        case_rows, receipt_map = collect_snapshot(conn, table_code)
        run = conn.execute(select(reconciliations).where(
            reconciliations.c.table_code == table_code,
            reconciliations.c.active.is_(True))).mappings().first()
        latest = conn.execute(select(reconciliations).where(
            reconciliations.c.table_code == table_code).order_by(
            reconciliations.c.ledger_version.desc()).limit(1)).mappings().first()
        return {'table_code': table_code,
                'receipts': _receipt_payload(receipt_map),
                'missing_cases': case_rows,
                'suggestion': _load_run(conn, run) if run is not None else None,
                'latest_status': latest['status'] if latest else None}
