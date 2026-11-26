from enum import StrEnum


class TableState(StrEnum):
    ARRANGED = 'arranged'
    CLEARED = 'cleared'


class CaseState(StrEnum):
    STAGED = 'staged'
    AT_TABLE = 'at_table'
    LOCKED = 'locked'
    CLOSED = 'closed'


class Segment(StrEnum):
    OUTBOUND = 'outbound'
    TABLE = 'table'
    COLLECTION = 'collection'
    BALANCED = 'balanced'


# 三段交接（对账只在这三段之间分配，balanced 表示无缺件，不参与）。
SEGMENT_VALUES = (Segment.OUTBOUND, Segment.TABLE, Segment.COLLECTION)


class IssueState(StrEnum):
    OPEN = 'open'
    ASSIGNED = 'assigned'
    RESOLVED = 'resolved'


class ReconciliationStatus(StrEnum):
    AVAILABLE = 'available'
    WITHDRAWN = 'withdrawn'


class LineSource(StrEnum):
    ASSIGNED = 'assigned'
    MODEL = 'model'
