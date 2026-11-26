"""当班加权抽查引擎。

候选单按风险权重在工位与作业区双重约束下做无放回抽样。分布定义为可行子集上的
Gibbs 分布：P(S) ∝ Π_{i∈S} w_i，并条件化于"用尽量多工位"（填得下的余额必须
用掉，填不满仅由成本与分区限额决定）。

入选概率是该分布下的精确边际概率，由前向-后向配分 DP 计算；抽签用同一套配分
表做条件抽样，因此处置凭证上的入选概率与实际抽签机制严格一致。
"""
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Ticket:
    key: str
    cohort: str
    cost: int
    weight: float


def _knapsack(items, weights, costs, limit):
    """组内 0/1 背包：返回 {用量: 配分}。"""
    dp = {0: 1.0}
    for i in items:
        w = weights[i]
        c = costs[i]
        nxt = dict(dp)
        for used, partition in dp.items():
            if used + c <= limit:
                nxt[used + c] = nxt.get(used + c, 0.0) + partition * w
        dp = nxt
    return dp


def _group_blocks(tickets):
    blocks = {}
    order = []
    for pos, ticket in enumerate(tickets):
        if ticket.cohort not in blocks:
            blocks[ticket.cohort] = []
            order.append(ticket.cohort)
        blocks[ticket.cohort].append(pos)
    return [(cohort, blocks[cohort]) for cohort in order]


def _global_tables(blocks, weights, costs, capacity, group_quota):
    transitions = [_knapsack(idx, weights, costs, group_quota) for _, idx in blocks]
    forward = [{0: 1.0}]
    for table in transitions:
        cur = defaultdict(float)
        for used, partition in forward[-1].items():
            for inner, weight in table.items():
                if used + inner <= capacity:
                    cur[used + inner] += partition * weight
        forward.append(dict(cur))
    # 条件化于最大可达总用量：用尽量多工位。
    maximum = max(forward[-1])
    backward = [None] * (len(blocks) + 1)
    backward[len(blocks)] = {maximum: 1.0}
    for g in range(len(blocks) - 1, -1, -1):
        cur = {}
        for used in forward[g]:
            value = 0.0
            for inner, weight in transitions[g].items():
                target = used + inner
                if target <= capacity and target in backward[g + 1]:
                    value += weight * backward[g + 1][target]
            if value > 0:
                cur[used] = value
        backward[g] = cur
    return forward, backward, transitions, maximum


def inclusion_probabilities(tickets, capacity, group_quota):
    """每张候选单在加权抽查设计下的精确边际入选概率。

    权重非正的单不进入抽查设计，边际概率为 0。
    """
    if not tickets:
        return []
    active = [pos for pos, t in enumerate(tickets) if t.weight > 0]
    result = [0.0] * len(tickets)
    if not active:
        return result
    sub = [tickets[pos] for pos in active]
    weights = [t.weight for t in sub]
    costs = [t.cost for t in sub]
    blocks = _group_blocks(sub)
    forward, backward, _, maximum = _global_tables(blocks, weights, costs, capacity, group_quota)
    normalizer = forward[-1][maximum]
    for g, (_, idx) in enumerate(blocks):
        for k, pos in enumerate(idx):
            prefix = _knapsack(idx[:k], weights, costs, group_quota)
            suffix = _knapsack(idx[k + 1:], weights, costs, group_quota)
            w = weights[pos]
            c = costs[pos]
            acc = 0.0
            for used0, part0 in forward[g].items():
                for inner0, part1 in prefix.items():
                    for inner1, part2 in suffix.items():
                        group_used = inner0 + c + inner1
                        total = used0 + group_used
                        if group_used <= group_quota and total <= capacity and total in backward[g + 1]:
                            acc += part0 * part1 * w * part2 * backward[g + 1][total]
            result[active[pos]] = acc / normalizer
    return result


def weighted_draw(tickets, capacity, group_quota, rng):
    """按精确条件分布抽一次签，返回入选单号集合与每个作业区占用工位数。"""
    if not tickets:
        return frozenset(), {}
    active = [pos for pos, t in enumerate(tickets) if t.weight > 0]
    if not active:
        return frozenset(), {}
    sub = [tickets[pos] for pos in active]
    weights = [t.weight for t in sub]
    costs = [t.cost for t in sub]
    blocks = _group_blocks(sub)
    forward, backward, transitions, maximum = _global_tables(blocks, weights, costs, capacity, group_quota)
    chosen = set()
    used_total = 0
    group_load = {}
    for g, (cohort, idx) in enumerate(blocks):
        options = [(inner, part * backward[g + 1].get(used_total + inner, 0.0))
                   for inner, part in transitions[g].items()
                   if used_total + inner <= capacity and (used_total + inner) in backward[g + 1]]
        scale = sum(prob for _, prob in options)
        dart = rng.random() * scale
        cumulative = 0.0
        target_inner = options[-1][0]
        for inner, prob in options:
            cumulative += prob
            if dart <= cumulative:
                target_inner = inner
                break
        # 组内逐项条件抽样：每步用剩余物品的后缀配分表求条件概率。
        remaining = list(idx)
        need = target_inner
        while remaining:
            pos = remaining[0]
            rest = remaining[1:]
            suffix = _knapsack(rest, weights, costs, group_quota)
            w = weights[pos]
            c = costs[pos]
            p_skip = suffix.get(need, 0.0)
            p_take = w * suffix.get(need - c, 0.0) if need >= c else 0.0
            total = p_skip + p_take
            if total > 0 and rng.random() * total <= p_take:
                chosen.add(pos)
                need -= c
            remaining = rest
        if need != 0:
            raise ArithmeticError('加权抽查未能凑出目标工位用量')
        group_load[cohort] = target_inner
        used_total += target_inner
    if used_total != maximum:
        raise ArithmeticError('加权抽查未达到设计占用量')
    return frozenset(sub[pos].key for pos in chosen), group_load
