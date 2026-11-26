from dataclasses import dataclass, replace

RISK_CUTOFF = 0.5

# 处置状态
SUSPENDED = '暂停'
MANUAL = '人工判读'
CANDIDATE = '候选'
DISPATCHED = '已分派'
WAITLIST = '候补'
OBSERVING = '观察'

# 候补原因码
CAPACITY_REACHED = 'CAPACITY_REACHED'          # 本班工位已占满
GROUP_CAP_REACHED = 'GROUP_CAP_REACHED'        # 本作业区工位已占满
MANDATORY_OVERFILL = 'RULE_OVER_CAPACITY'      # 硬规则复量单因工位不足顺延
NOT_DRAWN = 'SAMPLING_NOT_DRAWN'               # 加权抽查未中签

# 回执登记结论
RECEIPT_ON_TIME = 'ON_TIME'
RECEIPT_LATE = 'LATE'
RECEIPT_NOT_SAMPLED = 'NOT_SAMPLED'


@dataclass(frozen=True, slots=True)
class Policy:
    capacity: int
    group_quota: int
    trigger: float

    @classmethod
    def select(cls, capacity, mode):
        if type(capacity) is not int or not 1 <= capacity <= 60:
            raise ValueError('本班额度须在 1 至 60 之间')
        if mode == 'balanced':
            per_group = max(3, (capacity*3 + 4)//5)
            return cls(capacity, per_group, RISK_CUTOFF)
        if mode == 'focus':
            return cls(capacity, capacity, RISK_CUTOFF * .92)
        raise ValueError('未知复核策略')


@dataclass(frozen=True, slots=True)
class RuleNotice:
    rule_id: str
    meaning: str
    hard: bool = False


@dataclass(frozen=True, slots=True)
class Job:
    key: str
    cohort: str
    estimate: float
    lower: float | None
    upper: float | None
    cost: int
    state: str
    reason: str
    summary: str
    priority: float
    rule_hits: tuple[str, ...]
    inclusion: float = 0.0
    channel: str = '观察'
    receipt: str | None = None

    def change(self, state=None, reason=None, summary=None, **extra):
        fields = {}
        if state is not None:
            fields['state'] = state
        if reason is not None:
            fields['reason'] = reason
        if summary is not None:
            fields['summary'] = summary
        fields.update(extra)
        return replace(self, **fields)


@dataclass(frozen=True, slots=True)
class Plan:
    jobs: tuple[Job, ...]
    capacity: int
    balance: int
    used_by_group: tuple[tuple[str, int], ...]
    seed: int = 0
    draw: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReceiptRecord:
    key: str
    outcome: int
    result_day: int
    on_time: bool
    included: bool
    inclusion: float


@dataclass(frozen=True, slots=True)
class ShiftCalibration:
    method: str
    sampled: int
    positives: int
    negatives: int
    late: int
    rejected: int
    base: float | None
    gain: float | None
    # (单号, 入选概率, 原预测, 实绩, 回执处置, 校准值[仅 IPW 分支非空])
    rows: tuple[tuple[str, float, float, int, str, float | None], ...]
