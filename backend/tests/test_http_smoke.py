"""HTTP 冒烟：路由、鉴权、表单校验与撤席对账接口（用 SQLite，不触 Redis）。"""
import os
import unittest

os.environ.setdefault('DATABASE_URL', 'sqlite+pysqlite:///:memory:')
os.environ.setdefault('REDIS_URL', 'redis://localhost:6379/0')
os.environ.setdefault('JWT_SECRET', 'smoke-secret')
os.environ.setdefault('SEED_DEMO', 'false')

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from core import db  # noqa: E402
from core.app import app  # noqa: E402
from domain.evidence_tables import counts, issues  # noqa: E402
from domain.labels import CaseState, IssueState, Segment  # noqa: E402
from domain.manifest import banquet_tables, cases, placements  # noqa: E402
from domain.reconciliation_tables import reconciliations  # noqa: E402
from tests.support import fresh_database  # noqa: E402

PASSWORD = 'DemoC0de!2026'


class HttpSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fresh_database()
        cls.client = TestClient(app)
        cls.tokens = {}
        for role in ('operator', 'reviewer', 'viewer'):
            resp = cls.client.post('/auth/login',
                                   json={'email': f'{role}@demo.test', 'password': PASSWORD})
            assert resp.status_code == 200, resp.text
            cls.tokens[role] = resp.json()['token']
        with db.transaction() as conn:
            conn.execute(banquet_tables.insert().values(
                code='MH-S1', hall='冒烟厅', party='冒烟宴', seats=10, course='冷盘',
                runner='何师傅', state='arranged', ledger_version=0))
            conn.execute(cases.insert().values(
                code='CASE-S1', dish='盖盘', capacity=12, lid_tag='LID-S1',
                state=CaseState.LOCKED))
            conn.execute(placements.insert().values(
                code='P-S1', table_code='MH-S1', case_code='CASE-S1',
                outbound_count=12, counted_by='operator@demo.test'))
            conn.execute(counts.insert().values(
                code='CT-S1', placement_code='P-S1', table_count=8, return_count=7,
                covered_ratio=.2, blur_share=.2, edge_overlap=.2, handoff_gap=.2,
                model_segment=Segment.OUTBOUND,
                votes={Segment.OUTBOUND: .7, Segment.TABLE: .2,
                       Segment.COLLECTION: .1, Segment.BALANCED: 0.0},
                missing=5, compute_token='a' * 32, signed_by='operator@demo.test'))
            conn.execute(issues.insert().values(
                code='LOSS-CT-S1', case_code='CASE-S1', placement_code='P-S1',
                frame_code='CT-S1', category='count_loss', state=IssueState.OPEN))

    def _h(self, role):
        return {'Authorization': 'Bearer ' + self.tokens[role]}

    def test_01_unauthenticated_rejected(self):
        self.assertEqual(self.client.get('/reconcile/MH-S1').status_code, 401)

    def test_02_viewer_can_read_but_not_write(self):
        r = self.client.get('/reconcile/MH-S1', headers=self._h('viewer'))
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()['suggestion'])
        # viewer 无 WRITE 权限。
        r = self.client.post('/reconcile/receipts', headers=self._h('viewer'),
                             json={'table_code': 'MH-S1', 'segment': 'outbound', 'missing_total': 5})
        self.assertEqual(r.status_code, 403)

    def test_03_balanced_segment_rejected(self):
        r = self.client.post('/reconcile/receipts', headers=self._h('operator'),
                             json={'table_code': 'MH-S1', 'segment': 'balanced', 'missing_total': 1})
        self.assertEqual(r.status_code, 422)

    def test_04_operator_writes_receipts_reviewer_suggests(self):
        for seg, total in (('outbound', 5), ('table', 0), ('collection', 0)):
            r = self.client.post('/reconcile/receipts', headers=self._h('operator'),
                                 json={'table_code': 'MH-S1', 'segment': seg, 'missing_total': total})
            self.assertEqual(r.status_code, 201, r.text)
        # 作业员不能出建议（仅复核员）。
        self.assertEqual(self.client.post('/reconcile/MH-S1/suggest',
                                          headers=self._h('operator')).status_code, 403)
        r = self.client.post('/reconcile/MH-S1/suggest', headers=self._h('reviewer'))
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body['status'], 'available')
        self.assertEqual(body['lines'][0]['segment'], 'outbound')
        self.assertEqual(body['lines'][0]['missing'], 5)

    def test_05_infeasible_when_receipts_change_then_recompute(self):
        # 改成凑不平：整箱 5 件无法满足 outbound=1/table=1/collection=3。
        for seg, total in (('outbound', 1), ('table', 1), ('collection', 3)):
            self.client.post('/reconcile/receipts', headers=self._h('operator'),
                             json={'table_code': 'MH-S1', 'segment': seg, 'missing_total': total})
        r = self.client.post('/reconcile/MH-S1/suggest', headers=self._h('reviewer'))
        self.assertEqual(r.json()['status'], 'unavailable')
        self.assertEqual(r.json()['lines'], [])
        # 旧建议已被回单改数撤下。
        with db.transaction() as conn:
            runs = conn.execute(select(reconciliations).where(
                reconciliations.c.table_code == 'MH-S1')).mappings().all()
            self.assertTrue(all(row['active'] is False for row in runs))
        # 改回可行账后重算成功。
        for seg, total in (('outbound', 5), ('table', 0), ('collection', 0)):
            self.client.post('/reconcile/receipts', headers=self._h('operator'),
                             json={'table_code': 'MH-S1', 'segment': seg, 'missing_total': total})
        r = self.client.post('/reconcile/MH-S1/suggest', headers=self._h('reviewer'))
        self.assertEqual(r.json()['status'], 'available')

    def test_06_assign_withdraws_active_suggestion(self):
        r = self.client.post('/custody/LOSS-CT-S1/assign', headers=self._h('reviewer'),
                             json={'segment': 'outbound', 'person': '何师傅'})
        self.assertEqual(r.status_code, 200, r.text)
        view = self.client.get('/reconcile/MH-S1', headers=self._h('reviewer')).json()
        self.assertIsNone(view['suggestion'])  # 归责即撤旧
        self.assertEqual(view['missing_cases'][0]['fixed'], 'outbound')


if __name__ == '__main__':
    unittest.main()
