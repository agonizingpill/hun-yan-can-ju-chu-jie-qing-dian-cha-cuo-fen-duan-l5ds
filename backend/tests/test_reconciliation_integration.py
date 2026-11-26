"""撤席对账端到端集成测试：用 SQLite 建表，走真实事务与版本控制。"""
import os
import unittest
from unittest import mock

# 必须在导入应用模块前配置环境。
os.environ.setdefault('DATABASE_URL', 'sqlite+pysqlite:///:memory:')
os.environ.setdefault('REDIS_URL', 'redis://localhost:6379/0')
os.environ.setdefault('JWT_SECRET', 'test-secret')
os.environ.setdefault('SEED_DEMO', 'false')

from sqlalchemy import select  # noqa: E402

from core import db  # noqa: E402
from core.audit import audit  # noqa: E402
from domain import counting, disposition, reconciliation  # noqa: E402
from domain.evidence_tables import issues  # noqa: E402
from domain.forms import Custody, Receipt, Signature  # noqa: E402
from domain.labels import CaseState, IssueState, Segment  # noqa: E402
from domain.manifest import banquet_tables, cases, placements  # noqa: E402
from domain.reconciliation_tables import (  # noqa: E402
    receipts, reconciliation_lines, reconciliations)
from tests.support import fresh_database  # noqa: E402

REVIEWER = {'sub': 'reviewer@demo.test', 'role': 'reviewer'}
OPERATOR = {'sub': 'operator@demo.test', 'role': 'operator'}
VOTES = {Segment.OUTBOUND: .7, Segment.TABLE: .2, Segment.COLLECTION: .1, Segment.BALANCED: 0.0}


class ReconcileFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fresh_database()

    def _seed_table_case(self, table='MH-T1', case='CASE-1', capacity=12, outbound=12):
        with db.transaction() as conn:
            conn.execute(banquet_tables.insert().values(
                code=table, hall='测试厅', party='测试宴', seats=10,
                course='冷盘', runner='何师傅', state='arranged', ledger_version=0))
            conn.execute(cases.insert().values(
                code=case, dish='盖盘', capacity=capacity, lid_tag='LID-' + case,
                state=CaseState.AT_TABLE))
            conn.execute(placements.insert().values(
                code='P-' + table, table_code=table, case_code=case,
                outbound_count=outbound, counted_by=OPERATOR['sub']))

    def _certify_loss(self, frame='CT-1', table='MH-T1', case='CASE-1',
                      table_count=8, return_count=7):
        fake_job = {'input': {'counts': {
            'placement_code': 'P-' + table, 'table_count': table_count,
            'return_count': return_count, 'covered_ratio': .2, 'blur_share': .2,
            'edge_overlap': .2, 'handoff_gap': .2}},
            'result': {'model_segment': Segment.OUTBOUND, 'votes': VOTES}}
        token = ('%032d' % abs(hash(frame)))[:32]
        with mock.patch.object(counting, 'result', return_value=fake_job):
            return counting.certify(Signature(code=frame, token=token), OPERATOR)

    def test_01_certify_loss_bumps_ledger_and_locks(self):
        self._seed_table_case()
        frame = self._certify_loss()
        self.assertEqual(frame['missing'], 5)
        with db.transaction() as conn:
            table = conn.execute(select(banquet_tables)).mappings().one()
            self.assertEqual(table['ledger_version'], 1)  # 新缺件箱签入推版本
            case_row = conn.execute(select(cases)).mappings().one()
            self.assertEqual(case_row['state'], CaseState.LOCKED)
            issue = conn.execute(select(issues)).mappings().one()
            self.assertEqual(issue['state'], IssueState.OPEN)
            self.assertIsNone(issue['responsible_segment'])

    def _all_three_receipts(self, table, totals=(3, 1, 1)):
        for seg, total in zip((Segment.OUTBOUND, Segment.TABLE, Segment.COLLECTION), totals):
            reconciliation.record_receipt(
                Receipt(table_code=table, segment=seg, missing_total=total), OPERATOR)

    def test_02_receipt_upsert_and_suggest(self):
        table = 'MH-T1'
        # 先签一组凑不平的回单（整箱 5 件不可拆），再逐段改成可行账，演示同段覆盖。
        self._all_three_receipts(table, totals=(3, 1, 1))
        with db.transaction() as conn:
            self.assertEqual(conn.execute(select(banquet_tables)).mappings().one()['ledger_version'], 4)
        reconciliation.record_receipt(
            Receipt(table_code=table, segment=Segment.OUTBOUND, missing_total=5), OPERATOR)
        reconciliation.record_receipt(
            Receipt(table_code=table, segment=Segment.TABLE, missing_total=0), OPERATOR)
        reconciliation.record_receipt(
            Receipt(table_code=table, segment=Segment.COLLECTION, missing_total=0), OPERATOR)
        with db.transaction() as conn:
            rows = conn.execute(select(receipts).where(receipts.c.table_code == table)).mappings().all()
            self.assertEqual(len(rows), 3)  # 改数走覆盖而非新增
            out = next(r for r in rows if r['segment'] == Segment.OUTBOUND)
            self.assertEqual(out['missing_total'], 5)
        run = reconciliation.suggest(table, REVIEWER)
        self.assertEqual(run['status'], 'available')
        self.assertEqual(len(run['lines']), 1)
        self.assertEqual(run['lines'][0]['segment'], Segment.OUTBOUND)  # 整箱 5 件对回单 outbound=5
        self.assertEqual(run['lines'][0]['missing'], 5)
        self.assertEqual(run['total_score'], int(.7 * 10000))

    def test_03_suggest_is_idempotent_per_version(self):
        table = 'MH-T1'
        first = reconciliation.suggest(table, REVIEWER)
        second = reconciliation.suggest(table, REVIEWER)
        self.assertEqual(first['code'], second['code'])  # 同版本复用，不重复建建议
        with db.transaction() as conn:
            self.assertEqual(len(conn.execute(select(reconciliations).where(
                reconciliations.c.table_code == table)).mappings().all()), 1)

    def test_04_assign_withdraws_and_fixed_deducted(self):
        table = 'MH-T1'
        before = reconciliation.reconciliation_view(table)
        self.assertIsNotNone(before['suggestion'])
        issue_code = 'LOSS-CT-1'
        disposition.attribute(issue_code,
                              Custody(segment=Segment.OUTBOUND, person='何师傅'), REVIEWER)
        with db.transaction() as conn:
            self.assertEqual(
                conn.execute(select(banquet_tables)).mappings().one()['ledger_version'], 8)
            old = conn.execute(select(reconciliations).where(
                reconciliations.c.table_code == table)).mappings().all()
            self.assertTrue(all(r['active'] is False for r in old))  # 旧建议全部撤下
        after = reconciliation.reconciliation_view(table)
        self.assertIsNone(after['suggestion'])  # 撤旧后尚未重算
        run = reconciliation.suggest(table, REVIEWER)
        self.assertEqual(run['lines'][0]['source'], 'assigned')  # 已归责箱先扣，不参与模型
        self.assertEqual(run['lines'][0]['segment'], Segment.OUTBOUND)
        self.assertEqual(run['lines'][0]['score'], 0)

    def test_05_infeasible_returns_no_suggestion(self):
        table = 'MH-T2'
        self._seed_table_case(table=table, case='CASE-2')
        self._certify_loss(frame='CT-2', table=table, case='CASE-2')
        # 回单要三段各 1，但只有一个 5 件整箱，无法拆 → 凑不平。
        self._all_three_receipts(table, totals=(1, 1, 3))
        result = reconciliation.suggest(table, REVIEWER)
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['lines'], [])
        with db.transaction() as conn:
            self.assertEqual(
                conn.execute(select(reconciliations).where(
                    reconciliations.c.table_code == table)).mappings().all(), [])

    def test_06_missing_receipt_segment_no_suggestion(self):
        table = 'MH-T3'
        self._seed_table_case(table=table, case='CASE-3')
        self._certify_loss(frame='CT-3', table=table, case='CASE-3')
        reconciliation.record_receipt(
            Receipt(table_code=table, segment=Segment.OUTBOUND, missing_total=5), OPERATOR)
        result = reconciliation.suggest(table, REVIEWER)
        self.assertEqual(result['status'], 'unavailable')
        self.assertIn('回单', result['reason'])

    def test_07_stale_snapshot_recomputes_on_new_ledger(self):
        table = 'MH-T4'
        self._seed_table_case(table=table, case='CASE-4')
        self._certify_loss(frame='CT-4', table=table, case='CASE-4')
        self._all_three_receipts(table, totals=(5, 0, 0))
        real_solve = reconciliation.solve
        calls = {'n': 0}

        def bumping_solve(snapshot):
            calls['n'] += 1
            if calls['n'] == 1:
                # 模拟“算到一半”另一事务改账：在锁外窗口推高版本并提交。
                with db.engine.begin() as conn:
                    row = conn.execute(select(banquet_tables).where(
                        banquet_tables.c.code == table)).mappings().one()
                    conn.execute(banquet_tables.update().where(
                        banquet_tables.c.code == table).values(ledger_version=row['ledger_version'] + 1))
            return real_solve(snapshot)

        with mock.patch.object(reconciliation, 'solve', side_effect=bumping_solve):
            run = reconciliation.suggest(table, REVIEWER)
        self.assertGreaterEqual(calls['n'], 2)  # 首次结果作废，按新账重算
        self.assertEqual(run['status'], 'available')
        with db.transaction() as conn:
            active = conn.execute(select(reconciliations).where(
                reconciliations.c.table_code == table,
                reconciliations.c.active.is_(True))).mappings().all()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0]['ledger_version'], run['ledger_version'])

    def _seed_second_box(self, table, case, capacity=10, outbound=10):
        with db.transaction() as conn:
            conn.execute(cases.insert().values(
                code=case, dish='小盘', capacity=capacity, lid_tag='LID-' + case,
                state=CaseState.AT_TABLE))
            conn.execute(placements.insert().values(
                code='P-' + case, table_code=table, case_code=case,
                outbound_count=outbound, counted_by=OPERATOR['sub']))

    def test_09_multi_box_max_vote_assignment_matches_each_segment(self):
        table = 'MH-T5'
        self._seed_table_case(table=table, case='CASE-5A', capacity=12, outbound=12)
        self._seed_second_box(table, 'CASE-5B')
        # A 箱缺 4（回 8），B 箱缺 3（回 7）。
        self._certify_loss(frame='CT-5A', table=table, case='CASE-5A',
                           table_count=10, return_count=8)
        # 第二个 frame 用不同票比偏好：偏向 collection。
        votes_b = {Segment.OUTBOUND: .1, Segment.TABLE: .2,
                   Segment.COLLECTION: .8, Segment.BALANCED: 0.0}
        fake_job = {'input': {'counts': {
            'placement_code': 'P-CASE-5B', 'table_count': 9, 'return_count': 7,
            'covered_ratio': .2, 'blur_share': .2, 'edge_overlap': .2, 'handoff_gap': .2}},
            'result': {'model_segment': Segment.COLLECTION, 'votes': votes_b}}
        token = ('%032x' % abs(hash('CT-5B')))[:32]
        with mock.patch.object(counting, 'result', return_value=fake_job):
            counting.certify(Signature(code='CT-5B', token=token), OPERATOR)
        # 回单：outbound 4、table 0、collection 3；A(4) 只能去 outbound，B(3) 去 collection。
        for seg, total in ((Segment.OUTBOUND, 4), (Segment.TABLE, 0), (Segment.COLLECTION, 3)):
            reconciliation.record_receipt(
                Receipt(table_code=table, segment=seg, missing_total=total), OPERATOR)
        run = reconciliation.suggest(table, REVIEWER)
        self.assertEqual(run['status'], 'available')
        by_case = {line['case_code']: line for line in run['lines']}
        self.assertEqual(by_case['CASE-5A']['segment'], Segment.OUTBOUND)
        self.assertEqual(by_case['CASE-5B']['segment'], Segment.COLLECTION)
        # 三段总数严格对上回单。
        totals = {seg: 0 for seg in (Segment.OUTBOUND, Segment.TABLE, Segment.COLLECTION)}
        for line in run['lines']:
            totals[line['segment']] += line['missing']
        self.assertEqual(totals, {Segment.OUTBOUND: 4, Segment.TABLE: 0, Segment.COLLECTION: 3})
        # 票比之和 = A.outbound(0.7) + B.collection(0.8)。
        self.assertEqual(run['total_score'], int((.7 + .8) * 10000))

    def test_10_no_missing_case_no_empty_suggestion(self):
        table = 'MH-T6'
        self._seed_table_case(table=table, case='CASE-6', capacity=8, outbound=8)
        for seg in (Segment.OUTBOUND, Segment.TABLE, Segment.COLLECTION):
            reconciliation.record_receipt(
                Receipt(table_code=table, segment=seg, missing_total=0), OPERATOR)
        result = reconciliation.suggest(table, REVIEWER)
        self.assertEqual(result['status'], 'unavailable')
        with db.transaction() as conn:
            self.assertEqual(conn.execute(select(reconciliations).where(
                reconciliations.c.table_code == table)).mappings().all(), [])

    def test_08_view_payload_and_audit_trail(self):
        view = reconciliation.reconciliation_view('MH-T1')
        self.assertEqual(view['table_code'], 'MH-T1')
        self.assertEqual(len(view['receipts']), 3)
        self.assertTrue(all('missing_total' in r for r in view['receipts']))
        self.assertEqual(view['missing_cases'][0]['case_code'], 'CASE-1')
        self.assertIsNotNone(view['suggestion'])
        with db.transaction() as conn:
            self.assertGreater(
                conn.execute(select(audit).where(audit.c.operation.like('ledger-bump%')))
                .mappings().all().__len__(), 0)
            # 每个现行建议的行都能关联到箱与差错。
            lines = conn.execute(select(reconciliation_lines)).mappings().all()
            self.assertTrue(all(line['missing'] >= 0 for line in lines))


if __name__ == '__main__':
    unittest.main()
