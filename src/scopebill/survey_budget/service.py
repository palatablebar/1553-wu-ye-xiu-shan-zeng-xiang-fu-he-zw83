from collections import Counter
from math import exp, isfinite
from random import Random

from .contracts import (CAPACITY_REACHED, DISPATCHED, GROUP_CAP_REACHED, MANDATORY_OVERFILL,
                        NOT_DRAWN, OBSERVING, SUSPENDED, WAITLIST, Job, Plan, Policy, RuleNotice)
from .sampling import Ticket, inclusion_probabilities, weighted_draw
from .shift_session import ShiftSession, draw_seed, shift_identity
from .operating_ledger import operating_ledger

__all__ = ('plan_jobs', 'action_evidence', 'allocate', 'recommend', 'operating_ledger',
           'price_group', 'operating_group', 'confidence_weight')

# 复量硬规则（非暂停类）：工位紧张时也优先于普通候选的随机抽查。
RULE_CHANNEL = '规则复量'
SAMPLE_CHANNEL = '加权抽查'
RULE_SAMPLE = SAMPLE_CHANNEL


def measures(raw):
    return tuple(raw)


def signals(data, estimate, missing=()):
    absent=frozenset(missing)
    extra_pct, revisions, photos, quote_age, works, vendor_lag = data
    hits = []
    if not absent.intersection(('extra_pct', 'photos')) and (photos <= 2 and extra_pct > 55):
        hits.append(RuleNotice('NO_WITNESS', '增项缺见证资料', hard=True))
    if not absent.intersection(('extra_pct', 'quote_age')) and (quote_age > 66 and extra_pct > 32):
        hits.append(RuleNotice('QUOTE_EXPIRED', '重索有效报价', hard=False))
    if not absent.intersection(('revisions', 'works')) and (revisions >= 9 and works >= 13):
        hits.append(RuleNotice('CHANGE_VOLUME', '申请第三方复量', hard=False))
    return tuple(hits)


def expected_load(measurements):
    extra_pct, revisions, photos, quote_age, works, vendor_lag = measurements
    return 1 + int(works>18) + int(extra_pct>57)


def dispatch_pressure(values, estimate):
    extra_pct, revisions, photos, quote_age, works, vendor_lag = values
    return extra_pct/60 + works/(1+photos)/11 + revisions/31


def confidence_weight(estimate, cutoff):
    shifted = (estimate - cutoff) / max(.5, abs(cutoff) * .35)
    if shifted >= 0:
        return 1 / (1 + exp(-shifted))
    bounded = exp(shifted)
    return bounded / (1 + bounded)


def recommend(assessment, attention, policy):
    raw = assessment.raw
    data = measures(raw.input_values)
    estimate = assessment.estimate
    domain_codes = signals(data, estimate, raw.missing)
    level = confidence_weight(estimate, policy.trigger)
    cost = expected_load(data)
    if not isfinite(estimate) or not 1 <= cost <= 12:
        raise ValueError('处置量不在有效范围')
    if domain_codes and domain_codes[0].hard:
        state = SUSPENDED
        reason = domain_codes[0].rule_id
        summary = domain_codes[0].meaning
    elif raw.key in attention or assessment.uncertain:
        state = '人工判读'
        reason = 'OUT_OF_REFERENCE' if raw.key in attention else 'INSUFFICIENT_CALIBRATION'
        summary = '分布偏移或校准量不足，需核对原始单据'
    elif domain_codes or estimate >= policy.trigger:
        state = '候选'
        reason = domain_codes[0].rule_id if domain_codes else 'ABOVE_TRIGGER'
        summary = domain_codes[0].meaning if domain_codes else '达到本班复核阈值'
    else:
        state = OBSERVING
        reason = 'BELOW_TRIGGER'
        summary = '保留记录并等待下一次巡查'
    rule_ids = tuple(item.rule_id for item in domain_codes)
    is_hard = bool(domain_codes) and domain_codes[0].hard
    channel = RULE_CHANNEL if ('CHANGE_VOLUME' in rule_ids and not is_hard) else SAMPLE_CHANNEL
    return Job(raw.key, raw.cohort, round(estimate, 4), assessment.lower, assessment.upper, cost,
               state, reason, summary, round(level, 5), rule_ids, channel=channel)


def _rank_key(job):
    # 规则复量内部按风险与处置压力排序，确定性优先占位。
    return (-job.priority, -job.estimate, -job.cost, job.key)


def _sample_weight(job):
    # 高风险单权重更高；保留正的下界，低分单在余位放得下时仍有中签机会。
    return max(1e-3, job.priority)


def allocate(assessments, attention, policy, *, mode, identity, policy_hash='policy',
             ledger=None, lock=None):
    selected = {}
    candidates = []
    for sample in assessments:
        signed = recommend(sample, attention, policy)
        if signed.key in selected:
            raise ValueError('处置登记号重复')
        selected[signed.key] = signed
        if signed.state == '候选':
            candidates.append(signed)

    seed = draw_seed(identity, policy_hash)
    rng = Random(seed)

    allocation = Counter()
    group_load = Counter()
    mandatory = sorted((job for job in candidates if job.channel == RULE_CHANNEL), key=_rank_key)
    optional = [job for job in candidates if job.channel == RULE_SAMPLE]

    prior_receipts = ()
    reused_lock = lock is not None and lock.reused(identity)
    if reused_lock:
        # 同班重跑：已中签单和已占工位锁定，不得改换；历史回执随会话保留。
        prior_receipts = lock.receipts
        locked_jobs = {job.key: job for job in lock.jobs}
        current_keys = set(selected)
        if set(locked_jobs) <= current_keys:
            # 清册未缩小：整体复用首次处置，保证重跑结果与首次完全一致。
            for key, prior in locked_jobs.items():
                selected[key] = prior
                if prior.state == DISPATCHED:
                    allocation[prior.cohort] += prior.cost
                    group_load[prior.cohort] += prior.cost
            known = set(locked_jobs)
            mandatory = [job for job in mandatory if job.key not in known]
            optional = [job for job in optional if job.key not in known]
        else:
            reused_lock = False  # 清册变化，无法安全复用，重新抽查

    def admit(job):
        within_group = group_load[job.cohort] + job.cost <= policy.group_quota
        within_total = allocation.total() + job.cost <= policy.capacity
        return within_group and within_total

    # 工位紧张时硬规则复量优先：先确定性占位，再让普通候选进入随机抽查。
    for job in mandatory:
        if admit(job):
            allocation[job.cohort] += job.cost
            group_load[job.cohort] += job.cost
            selected[job.key] = job.change(DISPATCHED, job.reason, job.summary, inclusion=1.0)
        else:
            blocked_by_group = (group_load[job.cohort] + job.cost > policy.group_quota
                                and allocation.total() + job.cost <= policy.capacity)
            code = GROUP_CAP_REACHED if blocked_by_group else CAPACITY_REACHED
            note = '本区复核位已占满' if blocked_by_group else '本班工位上限已达，规则复量顺延下班'
            selected[job.key] = job.change(WAITLIST, MANDATORY_OVERFILL, note)

    remaining = policy.capacity - allocation.total()
    tickets = [Ticket(job.key, job.cohort, job.cost, _sample_weight(job)) for job in optional]
    marginals = inclusion_probabilities(tickets, remaining, policy.group_quota)
    marginal_by_key = {ticket.key: prob for ticket, prob in zip(tickets, marginals)}
    drawn, _ = weighted_draw(tickets, remaining, policy.group_quota, rng)

    for job in optional:
        prob = marginal_by_key[job.key]
        if job.key in drawn:
            allocation[job.cohort] += job.cost
            group_load[job.cohort] += job.cost
            selected[job.key] = job.change(DISPATCHED, job.reason, job.summary,
                                           inclusion=round(prob, 6), channel=SAMPLE_CHANNEL)
        else:
            fits_total = allocation.total() + job.cost <= policy.capacity
            fits_group = group_load[job.cohort] + job.cost <= policy.group_quota
            if not fits_group and fits_total:
                code, note = GROUP_CAP_REACHED, '本区复核位已占满'
            elif not fits_total:
                code, note = CAPACITY_REACHED, '本班工位上限已达'
            else:
                code, note = NOT_DRAWN, '加权抽查未中签，保留入选概率凭证'
            selected[job.key] = job.change(WAITLIST, code, note,
                                           inclusion=round(prob, 6), channel=SAMPLE_CHANNEL)

    if any(item.state == '候选' for item in selected.values()):
        raise ArithmeticError('存在尚未排完的作业')
    balance = policy.capacity - allocation.total()
    handoff = sorted(selected.values(),
                     key=lambda item: (item.state != DISPATCHED, -item.priority, item.cost, item.key))
    dispatched_keys = frozenset(job.key for job in handoff if job.state == DISPATCHED)
    plan = Plan(tuple(handoff), policy.capacity, balance,
                tuple(sorted((group, total) for group, total in group_load.items() if total)),
                seed=seed, draw=tuple(sorted(dispatched_keys)))

    session = ShiftSession(identity, seed, plan.jobs, dispatched_keys,
                           tuple(sorted(group_load.items())), prior_receipts)
    if ledger is not None:
        ledger.open(session)
    return plan, session


def plan_jobs(assessments, attention, capacity, mode='balanced', *, policy_hash='policy',
              ledger=None, lock=None):
    identity = shift_identity([line.raw.cohort for line in assessments], mode, capacity,
                              [line.raw.key for line in assessments])
    plan, _ = allocate(assessments, frozenset(attention), Policy.select(capacity, mode),
                       mode=mode, identity=identity, policy_hash=policy_hash,
                       ledger=ledger, lock=lock)
    return plan


def action_evidence(plan):
    counts = Counter(job.state for job in plan.jobs)
    status = [{'处置': state, '单量': count} for state, count in sorted(counts.items())]
    status.extend({'处置': '分区 ' + group, '额度': cost} for group, cost in plan.used_by_group)
    status += [{'处置': '剩余额度', '额度': plan.balance}]
    return status


def price_group(raw):
    extra_pct = raw[0]
    return int(extra_pct//18)


def operating_group(assessments, progression):
    source={line.raw.key:line.raw.input_values for line in assessments}
    cells=Counter()
    for work in progression.jobs:
        if work.state != DISPATCHED:
            continue
        band=price_group(source[work.key])
        cells[work.cohort,band] += work.cost
    return [{ '作业区': zone, '增项档': band, '班组用量': total } for (zone,band),total in sorted(cells.items())]
