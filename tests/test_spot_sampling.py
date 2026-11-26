"""当班加权抽查：入选概率、工位约束与抽签一致性。"""
import pytest

from scopebill.survey_budget.sampling import Ticket, inclusion_probabilities, weighted_draw
from random import Random


def tickets(spec):
    return [Ticket(key, cohort, cost, weight) for key, cohort, cost, weight in spec]


def test_high_risk_has_higher_inclusion_but_low_score_keeps_a_chance():
    # 同成本同组、只剩一个工位：高风险权重 9 倍，低分单仍须保留正概率。
    pool = tickets([('hi', '甲区', 1, 9.0), ('lo', '甲区', 1, 1.0)])
    probs = inclusion_probabilities(pool, 1, 9)
    assert probs[0] == pytest.approx(0.9)
    assert probs[1] == pytest.approx(0.1)
    assert probs[1] > 0
    assert probs[0] + probs[1] == pytest.approx(1.0)


def test_last_slot_goes_to_fitting_low_score_order():
    # 余位只够一单：成本 3 的高风险单放不下（概率 0），放得下的低成本单入选。
    pool = tickets([('big', '甲区', 3, 99.0), ('small', '甲区', 1, 0.001)])
    probs = inclusion_probabilities(pool, 1, 9)
    assert probs[0] == 0.0
    assert probs[1] == 1.0


def test_draw_frequency_matches_exact_marginals():
    pool = tickets([
        ('a', '甲区', 1, 3.0), ('b', '乙区', 2, 1.0), ('c', '甲区', 3, 7.0),
        ('d', '乙区', 1, 0.2), ('e', '甲区', 2, 5.0), ('f', '乙区', 1, 4.0)])
    exact = inclusion_probabilities(pool, 6, 4)
    rng = Random(20261126)
    rounds = 60000
    freq = [0.0] * len(pool)
    for _ in range(rounds):
        chosen, load = weighted_draw(pool, 6, 4, rng)
        for i, item in enumerate(pool):
            if item.key in chosen:
                freq[i] += 1 / rounds
        assert sum(load.values()) <= 6
        assert all(used <= 4 for used in load.values())
    assert max(abs(a - b) for a, b in zip(exact, freq)) < 0.012


def test_group_quota_blocks_second_order_in_same_zone():
    pool = tickets([('a', '甲区', 1, 3.0), ('b', '甲区', 1, 3.0), ('c', '乙区', 1, 3.0)])
    probs = inclusion_probabilities(pool, 3, 1)
    assert probs[0] == pytest.approx(0.5)
    assert probs[1] == pytest.approx(0.5)
    assert probs[2] == 1.0


def test_when_everything_fits_all_are_selected():
    pool = tickets([('a', '甲区', 1, 2.0), ('b', '乙区', 2, 0.5), ('c', '甲区', 3, 9.0)])
    probs = inclusion_probabilities(pool, 99, 99)
    assert probs == [1.0, 1.0, 1.0]
    chosen, load = weighted_draw(pool, 99, 99, Random(1))
    assert chosen == {'a', 'b', 'c'}


def test_zero_weight_is_never_selected():
    pool = tickets([('a', '甲区', 1, 4.0), ('dead', '甲区', 1, 0.0)])
    probs = inclusion_probabilities(pool, 2, 9)
    assert probs[1] == 0.0
    for seed in range(20):
        chosen, _ = weighted_draw(pool, 2, 9, Random(seed))
        assert 'dead' not in chosen


def test_same_seed_produces_identical_draw():
    pool = tickets([('a', '甲区', 1, 3.0), ('b', '甲区', 2, 1.0), ('c', '乙区', 1, 7.0)])
    first = weighted_draw(pool, 3, 3, Random(99))
    second = weighted_draw(pool, 3, 3, Random(99))
    assert first == second


def test_empty_pool_is_safe():
    assert inclusion_probabilities([], 5, 3) == []
    assert weighted_draw([], 5, 3, Random(0)) == (frozenset(), {})
