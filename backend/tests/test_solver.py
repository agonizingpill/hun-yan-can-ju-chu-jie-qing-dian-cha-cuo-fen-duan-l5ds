"""撤席对账纯求解器单测：整箱归一段、先扣已归责、票比之和最高、凑不平不出建议。"""
import unittest

from domain.labels import LineSource, Segment
from domain.reconcile_solver import SCORE_SCALE, solve


def case(issue, case_code, missing, fixed=None, votes=None):
    return {'issue_code': issue, 'case_code': case_code, 'missing': missing,
            'fixed': fixed, 'votes': votes or {}, 'state': 'open'}


def v(outbound=0.0, table=0.0, collection=0.0):
    return {Segment.OUTBOUND: outbound, Segment.TABLE: table,
            Segment.COLLECTION: collection, Segment.BALANCED: 0.0}


def targets(outbound, table, collection):
    return {Segment.OUTBOUND: outbound, Segment.TABLE: table,
            Segment.COLLECTION: collection}


class SolveTest(unittest.TestCase):
    def test_single_open_case_follows_receipt(self):
        snapshot = {'targets': targets(3, 0, 0),
                    'cases': [case('LOSS-1', 'CASE-A', 3, votes=v(outbound=.9))]}
        plan = solve(snapshot)
        self.assertIsNotNone(plan)
        self.assertEqual(len(plan['lines']), 1)
        self.assertEqual(plan['lines'][0]['segment'], Segment.OUTBOUND)
        self.assertEqual(plan['lines'][0]['source'], LineSource.MODEL)
        self.assertEqual(plan['lines'][0]['score'], int(.9 * SCORE_SCALE))
        self.assertEqual(plan['total_score'], int(.9 * SCORE_SCALE))

    def test_max_vote_sum_across_assignment(self):
        # 两个 2 件箱，回单每段各 2；票比偏好不同，应各取高分段。
        c1 = case('LOSS-1', 'CASE-A', 2, votes=v(outbound=.8, table=.3, collection=.2))
        c2 = case('LOSS-2', 'CASE-B', 2, votes=v(outbound=.2, table=.7, collection=.1))
        plan = solve({'targets': targets(2, 2, 0), 'cases': [c1, c2]})
        by_case = {line['case_code']: line for line in plan['lines']}
        self.assertEqual(by_case['CASE-A']['segment'], Segment.OUTBOUND)
        self.assertEqual(by_case['CASE-B']['segment'], Segment.TABLE)
        self.assertEqual(plan['total_score'],
                         int(.8 * SCORE_SCALE) + int(.7 * SCORE_SCALE))

    def test_fixed_assigned_deducted_first(self):
        # 已归责 4 件落到 table；剩余一个 2 件箱只能去 outbound 凑回单。
        fixed = case('LOSS-1', 'CASE-A', 4, fixed=Segment.TABLE,
                     votes=v(outbound=.99, table=.99))
        open_case = case('LOSS-2', 'CASE-B', 2, votes=v(outbound=.9, table=.1))
        plan = solve({'targets': targets(2, 4, 0), 'cases': [fixed, open_case]})
        by_case = {line['case_code']: line for line in plan['lines']}
        self.assertEqual(by_case['CASE-A']['segment'], Segment.TABLE)
        self.assertEqual(by_case['CASE-A']['source'], LineSource.ASSIGNED)
        self.assertEqual(by_case['CASE-A']['score'], 0)
        self.assertEqual(by_case['CASE-B']['segment'], Segment.OUTBOUND)

    def test_fixed_overload_makes_infeasible(self):
        # 归责到 table 5 件，但回单 table 只认 3 件 -> 扣完为负，无解。
        fixed = case('LOSS-1', 'CASE-A', 5, fixed=Segment.TABLE)
        self.assertIsNone(solve({'targets': targets(0, 3, 2), 'cases': [fixed]}))

    def test_total_mismatch_no_plan(self):
        snapshot = {'targets': targets(2, 0, 0),
                    'cases': [case('LOSS-1', 'CASE-A', 3)]}
        self.assertIsNone(solve(snapshot))

    def test_indivisible_box_cannot_split(self):
        # 回单要每段 1 件，但只有一个 3 件整箱，无法拆 -> 无解。
        snapshot = {'targets': targets(1, 1, 1),
                    'cases': [case('LOSS-1', 'CASE-A', 3, votes=v())]}
        self.assertIsNone(solve(snapshot))

    def test_no_open_cases_balanced_when_targets_zero(self):
        fixed = case('LOSS-1', 'CASE-A', 2, fixed=Segment.COLLECTION)
        plan = solve({'targets': targets(0, 0, 2), 'cases': [fixed]})
        self.assertIsNotNone(plan)
        self.assertEqual(plan['total_score'], 0)
        self.assertEqual(len(plan['lines']), 1)

    def test_deterministic_tie_break(self):
        c1 = case('LOSS-1', 'CASE-A', 1, votes=v(.5, .5, .5))
        c2 = case('LOSS-2', 'CASE-B', 1, votes=v(.5, .5, .5))
        first = solve({'targets': targets(1, 1, 0), 'cases': [c1, c2]})
        second = solve({'targets': targets(1, 1, 0), 'cases': [c1, c2]})
        self.assertEqual([l['segment'] for l in first['lines']],
                         [l['segment'] for l in second['lines']])

    def test_segment_totals_match_receipts(self):
        c1 = case('LOSS-1', 'CASE-A', 3, votes=v(.7, .2, .1))
        c2 = case('LOSS-2', 'CASE-B', 2, votes=v(.1, .8, .1))
        c3 = case('LOSS-3', 'CASE-C', 5, votes=v(.2, .2, .6))
        plan = solve({'targets': targets(3, 2, 5), 'cases': [c1, c2, c3]})
        totals = {seg: 0 for seg in targets(0, 0, 0)}
        for line in plan['lines']:
            totals[line['segment']] += line['missing']
        self.assertEqual(totals, targets(3, 2, 5))


if __name__ == '__main__':
    unittest.main()
