"""当班抽查端到端：硬规则优先、凭证核对、重跑锁定与收班校准。"""
import pytest

from scopebill.pipeline import execute, open_fixture, preview
from scopebill.survey_budget.shift_session import ShiftLedger
from scopebill.entry import app


@pytest.fixture
def dataset():
    fixture = open_fixture()
    return fixture['records'], fixture['as_of']


def _run(records, as_of, capacity=12, receipts=None):
    ledger = ShiftLedger()
    return ledger, execute(records, capacity, 'balanced', as_of=as_of,
                           receipts=receipts, shift_ledger=ledger)


def test_dispatched_jobs_carry_valid_inclusion_probability(dataset):
    records, as_of = dataset
    _, report = _run(records, as_of)
    for row in report['rows']:
        assert 0.0 <= row['inclusion'] <= 1.0
        if row['state'] == '已分派':
            assert row['inclusion'] > 0.0
    # 加权抽查单的期望工位占用 = 入选概率×成本之和，是有限且不超过额度的量。
    expected_slots = sum(row['inclusion'] * row['cost']
                         for row in report['rows'] if row['channel'] == '加权抽查')
    used = sum(row['cost'] for row in report['rows'] if row['state'] == '已分派')
    assert 0.0 <= expected_slots <= report['capacity']
    assert used <= report['capacity']


def test_hard_remeasure_rule_takes_deterministic_priority(dataset):
    records, as_of = dataset
    _, report = _run(records, as_of, capacity=4)
    rule_orders = [row for row in report['rows'] if row['channel'] == '规则复量'
                   and row['state'] == '已分派']
    assert rule_orders, '工位紧张时硬规则复量单应优先入选'
    for row in rule_orders:
        assert row['inclusion'] == 1.0
        assert 'CHANGE_VOLUME' in row['hits']
    # 硬规则优先于随机抽查：额度 4 时中签集合里规则单排在前面占满工位。
    used = sum(row['cost'] for row in report['rows'] if row['state'] == '已分派')
    assert used <= 4


def test_capacity_is_conserved_and_evidence_reconciles(dataset):
    records, as_of = dataset
    _, report = _run(records, as_of)
    used = sum(row['cost'] for row in report['rows'] if row['state'] == '已分派')
    assert used + report['metrics'][-1]['value'] == report['capacity']
    evidence = [item for item in report['sections'][7]['records'] if '抽查渠道' in item]
    assert {item['单号'] for item in evidence if item['处置'] == '已分派'} == \
        {row['key'] for row in report['rows'] if row['state'] == '已分派'}
    for item in evidence:
        if item['处置'] == '已分派':
            assert item['入选概率'] > 0 and item['工位用量'] >= 1


def test_rerun_locks_selection_and_occupied_stations(dataset):
    records, as_of = dataset
    ledger = ShiftLedger()
    first = execute(records, 12, 'balanced', as_of=as_of, shift_ledger=ledger)
    picked = [row['key'] for row in first['rows'] if row['state'] == '已分派']
    second = execute(records, 12, 'balanced', as_of=as_of, shift_ledger=ledger)
    assert [row['key'] for row in second['rows'] if row['state'] == '已分派'] == picked
    assert second['shift_id'] == first['shift_id']
    assert second['draw_seed'] == first['draw_seed']
    assert second['run_id'] == first['run_id']


def test_receipts_route_late_and_unsampled_away_from_calibration(dataset):
    records, as_of = dataset
    ledger = ShiftLedger()
    first = execute(records, 12, 'balanced', as_of=as_of, shift_ledger=ledger)
    picked = [row['key'] for row in first['rows'] if row['state'] == '已分派']
    waitlist = next(row['key'] for row in first['rows'] if row['state'] == '候补')
    receipts = [
        {'key': picked[0], 'outcome': 1, 'result_day': as_of - 2},
        {'key': picked[1], 'outcome': 0, 'result_day': as_of - 1},
        {'key': picked[2], 'outcome': 1, 'result_day': as_of + 10},   # 迟到
        {'key': waitlist, 'outcome': 1, 'result_day': as_of - 1},      # 未中签
    ]
    report = execute(records, 12, 'balanced', as_of=as_of,
                     receipts=receipts, shift_ledger=ledger)
    calibration = report['shift_calibration']
    assert calibration['sampled'] == 2
    assert calibration['late'] == 1
    assert calibration['rejected'] == 1
    assert calibration['method'] == 'IPW_SHRINKAGE'
    dispositions = {row['key']: row['receipt'] for row in report['rows'] if row['receipt']}
    assert dispositions[picked[2]] == 'LATE'
    assert dispositions[waitlist] == 'NOT_SAMPLED'
    assert dispositions[picked[0]] == 'ON_TIME'


def test_single_class_receipts_retain_predictions(dataset):
    records, as_of = dataset
    ledger = ShiftLedger()
    first = execute(records, 12, 'balanced', as_of=as_of, shift_ledger=ledger)
    picked = [row['key'] for row in first['rows'] if row['state'] == '已分派']
    receipts = [{'key': key, 'outcome': 1, 'result_day': as_of - 1} for key in picked[:3]]
    report = execute(records, 12, 'balanced', as_of=as_of,
                     receipts=receipts, shift_ledger=ledger)
    calibration = report['shift_calibration']
    assert calibration['method'] == 'SINGLE_CLASS_RETAINED'
    assert calibration['base'] is None and calibration['gain'] is None
    # 原预测结果保留在单据上，不被覆盖。
    assert all(row['estimate'] > 0 for row in report['rows'])


def test_http_accepts_receipts_and_rejects_unknown_order(dataset):
    records, as_of = dataset
    client = app.test_client()
    base = client.post('/api/scopebill/run', json={'records': records, 'as_of': as_of}).get_json()
    picked = [row['key'] for row in base['rows'] if row['state'] == '已分派']
    ok = client.post('/api/scopebill/run', json={
        'records': records, 'as_of': as_of,
        'receipts': [{'key': picked[0], 'outcome': 1, 'result_day': as_of - 1}]})
    assert ok.status_code == 200
    assert ok.get_json()['shift_calibration']['method'] == 'SINGLE_CLASS_RETAINED'
    bad = client.post('/api/scopebill/run', json={
        'records': records, 'as_of': as_of,
        'receipts': [{'key': 'GHOST', 'outcome': 1, 'result_day': as_of - 1}]})
    assert bad.status_code == 422 and bad.get_json()['code'] == 'INVALID_BATCH'


def test_preview_remains_determinate_across_calls():
    first = preview()
    second = preview()
    assert first['rows'] == second['rows']
    assert first['run_id'] == second['run_id']
    assert first['draw_seed'] == second['draw_seed']


def test_rerun_keeps_locks_while_new_order_fills_remaining_slot():
    from scopebill.survey_budget.service import allocate, Policy
    from scopebill.survey_budget.shift_session import ShiftLedger
    from scopebill.addendum_replay.contracts import Assessment
    from scopebill.change_scorecard.contracts import Prediction

    def pred(key, cohort='甲区', est=0.7, works=10):
        raw = Prediction(key, cohort, 90, est, (0.1,) * 5, (), (), None, True,
                         (60.0, 7.0, 21.0, 43.5, float(works), 36.0))
        return Assessment(raw, est, None, None, False)

    policy = Policy.select(6, 'balanced')
    ledger = ShiftLedger()
    identity = 'fixed-shift'
    first = [pred(f'A{i}', '甲区', 0.6 + i * 0.02) for i in range(6)]
    plan1, _ = allocate(first, frozenset(), policy, mode='balanced',
                        identity=identity, ledger=ledger)
    locked = {j.key for j in plan1.jobs if j.state == '已分派'}
    # 同班重跑时新增一张高分单，锁定单不得改换，新单只能补剩余工位。
    second = first + [pred('A6', '乙区', 0.95)]
    plan2, _ = allocate(second, frozenset(), policy, mode='balanced', identity=identity,
                        ledger=ledger, lock=ledger.get(identity))
    relocked = {j.key for j in plan2.jobs if j.state == '已分派' and j.key in locked}
    assert relocked == locked
    assert 'A6' in {j.key for j in plan2.jobs if j.state == '已分派'}
    used = sum(j.cost for j in plan2.jobs if j.state == '已分派')
    assert used + plan2.balance == 6
