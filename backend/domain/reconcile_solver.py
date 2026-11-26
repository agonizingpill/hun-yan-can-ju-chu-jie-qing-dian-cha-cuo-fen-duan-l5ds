"""撤席对账纯求解器：无数据库、无框架依赖，便于单测与重算复用。"""
from domain.labels import LineSource, SEGMENT_VALUES

# 票比是 [0,1] 浮点，落库与比较统一放大成整数，避免浮点误差影响“最高分之和”的判定。
SCORE_SCALE = 10000


def vote_score(votes, segment):
    return int(round(float((votes or {}).get(segment, 0.0)) * SCORE_SCALE))


def solve(snapshot):
    """给定回单目标与缺件箱快照，返回最优整段分配，无解返回 None。

    规则：
    - 每箱缺件全算在一个交接段（整箱不可拆）；
    - 已归责箱先按归责段扣除件数，不参与模型打分；
    - 其余箱在三段间分配，使三段总数分别对上回单，并取模型票比之和最高的分法；
    - 扣完为负、总量不等或无可行整段分配时返回 None（整台不出建议）。

    snapshot = {
      'targets': {segment: 回单缺件总数}，三段齐全，
      'cases': [{'issue_code','case_code','missing','fixed'(段或None),'votes':{...},'state'}]
    }
    """
    targets = snapshot['targets']
    fixed_load = {seg: 0 for seg in SEGMENT_VALUES}
    open_cases = []
    for case in snapshot['cases']:
        if case['fixed']:
            fixed_load[case['fixed']] += case['missing']
        else:
            open_cases.append(case)
    # 先扣已归责件数，剩余各段还要凑的缺件数。
    remaining = {seg: targets[seg] - fixed_load[seg] for seg in SEGMENT_VALUES}
    if any(value < 0 for value in remaining.values()):
        return None
    # 缺件总量先对平，再谈逐段分配。
    if sum(case['missing'] for case in open_cases) != sum(remaining.values()):
        return None
    # 大件先分，剪枝更早；同尺寸按箱码稳定排序，保证结果可复现。
    order = sorted(range(len(open_cases)),
                   key=lambda i: (-open_cases[i]['missing'], open_cases[i]['case_code']))
    weights = [{seg: vote_score(open_cases[i]['votes'], seg) for seg in SEGMENT_VALUES}
               for i in range(len(open_cases))]
    rem0 = tuple(remaining[seg] for seg in SEGMENT_VALUES)
    memo = {}

    def dfs(index, rem):
        if index == len(order):
            return (0, ()) if not any(rem) else None
        key = (index, rem)
        if key in memo:
            return memo[key]
        missing = open_cases[order[index]]['missing']
        best_weight, best_choice = -1, None
        for seg_index, segment in enumerate(SEGMENT_VALUES):
            if rem[seg_index] < missing:
                continue
            nxt = list(rem)
            nxt[seg_index] -= missing
            tail = dfs(index + 1, tuple(nxt))
            if tail is None:
                continue
            weight = weights[order[index]][segment] + tail[0]
            choice = (seg_index,) + tail[1]
            if weight > best_weight or (weight == best_weight and
                                        (best_choice is None or choice < best_choice)):
                best_weight, best_choice = weight, choice
        result = None if best_choice is None else (best_weight, best_choice)
        memo[key] = result
        return result

    best = dfs(0, rem0)
    if best is None:
        return None
    total_weight, choice = best
    lines = []
    # 已归责箱：整箱落到归责段，不参与模型打分。
    for case in snapshot['cases']:
        if case['fixed']:
            lines.append({'issue_code': case['issue_code'], 'case_code': case['case_code'],
                          'segment': case['fixed'], 'missing': case['missing'],
                          'score': 0, 'source': LineSource.ASSIGNED, 'state': case['state']})
    # 待归责箱：按最优分法落段，记录该段模型票比折算分。
    for choice_index, case_index in enumerate(order):
        case = open_cases[case_index]
        segment = SEGMENT_VALUES[choice[choice_index]]
        lines.append({'issue_code': case['issue_code'], 'case_code': case['case_code'],
                      'segment': segment, 'missing': case['missing'],
                      'score': weights[case_index][segment], 'source': LineSource.MODEL,
                      'state': case['state']})
    return {'lines': lines, 'total_score': total_weight}
