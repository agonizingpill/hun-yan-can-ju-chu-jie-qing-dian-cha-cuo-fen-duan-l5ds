"""测试隔离：每个测试类使用独立的 SQLite engine 并重建全部领域表。

应用模块在导入时读取环境变量创建单例 engine；测试通过显式替换 core.db.engine
并重建 metadata，使不同测试类互不串数据。生产路径（PostgreSQL）不受影响。

内存 SQLite 的每个连接各持一份独立库，必须用 StaticPool 复用同一连接，
否则建表连接与请求线程里的连接看到的表集合不一致。
"""
"""测试隔离：每个测试类使用独立的 SQLite engine 并重建全部领域表。

应用模块在导入时读取环境变量创建单例 engine；测试通过显式替换 core.db.engine
并重建 metadata，使不同测试类互不串数据。生产路径（PostgreSQL）不受影响。

内存 SQLite 的每个连接各持一份独立库，必须用 StaticPool 复用同一连接，
否则建表连接与请求线程里的连接看到的表集合不一致。
"""
from importlib import import_module

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

# 这些模块在导入时把 Table 注册到共享 metadata，需在建表前确保全部加载。
_TABLE_MODULES = ('core.audit', 'domain.manifest', 'domain.evidence_tables',
                  'domain.reconciliation_tables')


def fresh_database():
    for module_name in _TABLE_MODULES:
        import_module(module_name)
    from core import db
    engine = create_engine('sqlite+pysqlite:///:memory:',
                           connect_args={'check_same_thread': False},
                           poolclass=StaticPool)
    db.engine = engine
    db.metadata.drop_all(engine)
    db.metadata.create_all(engine)
    return engine
