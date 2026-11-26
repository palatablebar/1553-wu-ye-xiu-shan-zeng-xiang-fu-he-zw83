"""当班抽查的班次会话：重跑锁定、回执登记与收班校准。

同班重跑以 (作业区集合, 策略, 额度, 当班单号序列) 标识。已中签单和已占工位在
重跑时不得改换，新到候选单只能补剩余工位。回执在收班截止工日（含）前回传才算
准时；迟到回执只登记、不进校准；未中签单的回执不接受为正常实绩。
"""
from dataclasses import dataclass, replace
from hashlib import blake2s
from math import fsum

from .contracts import RECEIPT_LATE, RECEIPT_NOT_SAMPLED, RECEIPT_ON_TIME, ShiftCalibration


def shift_identity(cohorts, mode, capacity, keys):
    # cohorts 去重后排序（同一作业区在多张单重复出现不影响班次标识）；
    # keys 排序消除入站顺序影响。
    payload = (tuple(sorted(set(cohorts))), mode, capacity, tuple(sorted(keys)))
    return blake2s(repr(payload).encode(), digest_size=8).hexdigest()


def draw_seed(identity, policy_hash):
    seed_text = f'{identity}|{policy_hash}'
    return int.from_bytes(blake2s(seed_text.encode(), digest_size=8).digest(), 'big')


@dataclass(frozen=True, slots=True)
class Receipt:
    key: str
    outcome: int
    result_day: int
    on_time: bool
    included: bool
    inclusion: float


@dataclass(frozen=True, slots=True)
class ShiftSession:
    identity: str
    seed: int
    jobs: tuple                      # 当班全部 Job 的不可变快照
    selected: frozenset[str]
    load_by_group: tuple[tuple[str, int], ...]
    receipts: tuple[Receipt, ...] = ()

    def job(self, key):
        for item in self.jobs:
            if item.key == key:
                return item
        raise KeyError(key)

    def with_receipts(self, receipts):
        return replace(self, receipts=tuple(receipts))

    def reused(self, identity):
        return self.identity == identity


class ShiftLedger:
    """进程内班次登记簿；同一 identity 的重跑返回锁定结果。"""

    def __init__(self):
        self._sessions = {}

    def get(self, identity):
        return self._sessions.get(identity)

    def open(self, session):
        if session.identity not in self._sessions:
            self._sessions[session.identity] = session
        return self._sessions[session.identity]

    def reset(self):
        self._sessions.clear()


# 默认进程级登记簿，工作台入口共用；测试可自建独立 ShiftLedger。
ledger = ShiftLedger()


def register_receipts(session, receipts, close_day):
    """登记回执并返回新的会话快照。

    receipts 为 (key, outcome, result_day) 序列。未中签单不接受实绩（标记
    NOT_SAMPLED）；迟到回执标记 LATE 并排除在校准之外。
    """
    known = {job.key: job for job in session.jobs}
    rows = list(session.receipts)
    seen = {row.key for row in rows}
    for key, outcome, result_day in receipts:
        if key not in known:
            raise ValueError('回执关联的单据不在本班清册')
        if key in seen:
            raise ValueError('同一单据的回执重复登记')
        if outcome not in (0, 1):
            raise ValueError('实绩标签必须为 0 或 1')
        job = known[key]
        included = job.state == '已分派'
        on_time = included and int(result_day) <= int(close_day)
        rows.append(Receipt(key, int(outcome), int(result_day), on_time, included, job.inclusion))
    return session.with_receipts(rows)


def receipt_disposition(receipt):
    if receipt is None:
        return None
    if not receipt.included:
        return RECEIPT_NOT_SAMPLED
    return RECEIPT_ON_TIME if receipt.on_time else RECEIPT_LATE


def _shrinkage(rows):
    """以入选机会倒数（IPW）加权的保序收缩：向实绩先验收缩。

    rows: (key, outcome, estimate, inclusion)
    """
    weights = [1.0 / row[3] for row in rows]
    total_w = fsum(weights)
    base = fsum(w * row[1] for w, row in zip(weights, rows)) / total_w
    spread = fsum(w * (row[2] - base) ** 2 for w, row in zip(weights, rows))
    margin = fsum(w * (row[2] - base) * (row[1] - base) for w, row in zip(weights, rows))
    gain = min(1.0, max(0.08, margin / (spread + 0.08 * total_w)))
    return base, gain


def close_shift(session):
    """收班校准。

    仅准时回执的中签实绩参与纠偏；迟到回执和未中签单都不算正常实绩。
    若合格实绩只有单一类别（全 0 或全 1），无法确认正负样本，保留原预测结果。
    """
    late = sum(not r.on_time and r.included for r in session.receipts)
    rejected = sum(not r.included for r in session.receipts)
    eligible = [r for r in session.receipts if r.included and r.on_time]
    positives = sum(r.outcome == 1 for r in eligible)
    negatives = len(eligible) - positives

    def detail_row(receipt, calibrated=None):
        return (receipt.key, round(receipt.inclusion, 6),
                round(session.job(receipt.key).estimate, 6), receipt.outcome,
                receipt_disposition(receipt), calibrated)

    if not eligible:
        return ShiftCalibration('NO_MATURE_RECEIPT', 0, 0, 0, late, rejected, None, None,
                                tuple(detail_row(r) for r in session.receipts))
    if positives == 0 or negatives == 0:
        return ShiftCalibration('SINGLE_CLASS_RETAINED', len(eligible), positives, negatives,
                                late, rejected, None, None,
                                tuple(detail_row(r) for r in session.receipts))
    rows = [(r.key, r.outcome, session.job(r.key).estimate, r.inclusion) for r in eligible]
    base, gain = _shrinkage(rows)
    detail = tuple(
        detail_row(r, round(gain * session.job(r.key).estimate + (1 - gain) * base, 6))
        for r in session.receipts if r.included and r.on_time)
    return ShiftCalibration('IPW_SHRINKAGE', len(eligible), positives, negatives,
                            late, rejected, round(base, 6), round(gain, 6), detail)
