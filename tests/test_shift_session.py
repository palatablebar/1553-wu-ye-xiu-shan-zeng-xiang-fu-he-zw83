"""班次会话：重跑锁定、回执登记、收班校准纠偏。"""
import pytest

from scopebill.survey_budget.contracts import Job
from scopebill.survey_budget.shift_session import (ShiftLedger, ShiftSession, close_shift,
                                                   receipt_disposition, register_receipts,
                                                   shift_identity)


def make_job(key, state='已分派', estimate=0.6, inclusion=0.5, cohort='甲区', cost=2):
    return Job(key, cohort, estimate, None, None, cost, state,
               'ABOVE_TRIGGER', '达到本班复核阈值', estimate, (), inclusion, '加权抽查', None)


def make_session(jobs, identity='shift-1', seed=7, receipts=()):
    selected = frozenset(job.key for job in jobs if job.state == '已分派')
    load = {}
    for job in jobs:
        if job.state == '已分派':
            load[job.cohort] = load.get(job.cohort, 0) + job.cost
    return ShiftSession(identity, seed, tuple(jobs), selected,
                        tuple(sorted(load.items())), tuple(receipts))


def test_shift_identity_is_order_independent():
    a = shift_identity({'甲区', '乙区'}, 'balanced', 12, ('k1', 'k2'))
    b = shift_identity({'乙区', '甲区'}, 'balanced', 12, ('k2', 'k1'))
    assert a == b
    c = shift_identity({'甲区'}, 'balanced', 12, ('k1', 'k2'))
    assert a != c


def test_rerun_returns_locked_selection_and_load():
    jobs = [make_job('a'), make_job('b', state='候补', inclusion=0.4)]
    session = make_session(jobs)
    ledger = ShiftLedger()
    stored = ledger.open(session)
    again = ledger.open(make_session(jobs))
    assert again is stored
    assert again.selected == frozenset({'a'})
    assert dict(again.load_by_group) == {'甲区': 2}


def test_late_receipt_is_recorded_but_excluded_from_calibration():
    jobs = [make_job('a', estimate=0.7, inclusion=0.4),
            make_job('b', estimate=0.8, inclusion=0.8)]
    session = make_session(jobs)
    session = register_receipts(session, [('a', 1, 90), ('b', 1, 200)], close_day=96)
    late = next(r for r in session.receipts if r.key == 'b')
    on_time = next(r for r in session.receipts if r.key == 'a')
    assert receipt_disposition(late) == 'LATE'
    assert receipt_disposition(on_time) == 'ON_TIME'
    report = close_shift(session)
    assert report.method == 'SINGLE_CLASS_RETAINED'
    assert report.sampled == 1 and report.late == 1


def test_unsampled_order_receipt_is_not_treated_as_outcome():
    jobs = [make_job('a'), make_job('b', state='候补', inclusion=0.3)]
    session = make_session(jobs)
    session = register_receipts(session, [('a', 1, 90), ('b', 0, 90)], close_day=96)
    rejected = next(r for r in session.receipts if r.key == 'b')
    assert receipt_disposition(rejected) == 'NOT_SAMPLED'
    report = close_shift(session)
    assert report.rejected == 1
    assert report.sampled == 1  # 未中签单不进校准


def test_single_class_outcome_retains_original_prediction():
    jobs = [make_job('a', estimate=0.7), make_job('b', estimate=0.8, inclusion=0.6)]
    session = make_session(jobs)
    session = register_receipts(session, [('a', 1, 90), ('b', 1, 91)], close_day=96)
    report = close_shift(session)
    assert report.method == 'SINGLE_CLASS_RETAINED'
    assert report.base is None and report.gain is None
    assert report.positives == 2 and report.negatives == 0


def test_dual_class_outcome_applies_inverse_propensity_shrinkage():
    jobs = [make_job('a', estimate=0.7, inclusion=0.25),
            make_job('b', estimate=0.8, inclusion=0.25),
            make_job('c', estimate=0.3, inclusion=0.5),
            make_job('d', estimate=0.4, inclusion=0.5)]
    session = make_session(jobs)
    session = register_receipts(
        session, [('a', 1, 90), ('b', 1, 91), ('c', 0, 92), ('d', 0, 93)], close_day=96)
    report = close_shift(session)
    assert report.method == 'IPW_SHRINKAGE'
    assert report.sampled == 4 and report.positives == 2 and report.negatives == 2
    assert 0.0 < report.gain <= 1.0 and 0.0 < report.base < 1.0
    # 低入选概率的阳性实绩获得更高权重，先验应高于朴素 0.5。
    assert report.base > 0.5
    for key, inclusion, estimate, outcome, disposition, calibrated in report.rows:
        assert 0.0 < calibrated < 1.0
        assert disposition == 'ON_TIME'


def test_no_mature_receipt_returns_none_parameters():
    jobs = [make_job('a')]
    session = make_session(jobs)
    report = close_shift(session)
    assert report.method == 'NO_MATURE_RECEIPT'
    assert report.base is None and report.gain is None


def test_unknown_and_duplicate_receipts_are_rejected():
    session = make_session([make_job('a')])
    with pytest.raises(ValueError, match='不在本班清册'):
        register_receipts(session, [('ghost', 1, 90)], close_day=96)
    session = register_receipts(session, [('a', 1, 90)], close_day=96)
    with pytest.raises(ValueError, match='重复'):
        register_receipts(session, [('a', 0, 91)], close_day=96)
    with pytest.raises(ValueError, match='二元|0 或 1'):
        register_receipts(make_session([make_job('a')]), [('a', 2, 90)], close_day=96)
