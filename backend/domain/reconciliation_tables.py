from sqlalchemy import Boolean, CheckConstraint, Column, ForeignKey, Integer, String, Table, UniqueConstraint
from core.db import metadata
from domain.labels import SEGMENT_VALUES

# 撤席对账：三段（后场装箱 / 宴台清点 / 撤席回收）回单，按宴台+交接段唯一，改数走 upsert 覆盖。
receipts = Table(
    'segment_receipts', metadata,
    Column('table_code', String(22), ForeignKey('banquet_tables.code'), primary_key=True),
    Column('segment', String(18), primary_key=True),
    Column('missing_total', Integer, nullable=False),
    Column('entered_by', String(80), nullable=False),
    CheckConstraint('missing_total >= 0'),
    CheckConstraint("segment IN ('outbound','table','collection')"),
)

# 一次对账建议的表头；同一宴台只保留一条 active，账变后旧建议置 withdrawn。
reconciliations = Table(
    'reconciliation_runs', metadata,
    Column('code', String(26), primary_key=True),
    Column('table_code', String(22), ForeignKey('banquet_tables.code'), nullable=False),
    Column('ledger_version', Integer, nullable=False),
    Column('active', Boolean, nullable=False, default=True),
    Column('status', String(16), nullable=False),
    Column('total_score', Integer, nullable=False),
    Column('created_by', String(80), nullable=False),
    UniqueConstraint('table_code', 'ledger_version'),
    CheckConstraint("status IN ('available','withdrawn')"),
)

# 建议落到每个缺件箱的分配：整箱缺件全算在一个交接段。
reconciliation_lines = Table(
    'reconciliation_lines', metadata,
    Column('run_code', String(26), ForeignKey('reconciliation_runs.code'), primary_key=True),
    Column('issue_code', String(26), ForeignKey('custody_discrepancies.code'), primary_key=True),
    Column('case_code', String(22), ForeignKey('lidded_cases.code'), nullable=False),
    Column('segment', String(18), nullable=False),
    Column('missing', Integer, nullable=False),
    Column('score', Integer, nullable=False),
    Column('source', String(10), nullable=False),
    CheckConstraint('missing >= 0 AND score >= 0'),
    CheckConstraint("segment IN ('outbound','table','collection')"),
    CheckConstraint("source IN ('assigned','model')"),
)

# 仅用于静态引用，避免循环导入时拿不到段字典。
assert sorted(SEGMENT_VALUES) == ['collection', 'outbound', 'table']
