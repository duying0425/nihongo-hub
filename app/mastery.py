from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import DEFAULT_MASTERY_SETTINGS

# Standard FSRS-4.5 default parameter vector (19 weights)
FSRS_W = [
    0.40255,
    1.18385,
    3.173,
    15.69105,
    7.1949,
    0.5345,
    1.4604,
    0.0046,
    1.54575,
    0.1192,
    1.01925,
    1.9395,
    0.11,
    0.29605,
    2.2698,
    0.2315,
    2.9898,
    0.51655,
    0.6621,
]

DECAY = -0.5
FACTOR = 19.0 / 81.0


@dataclass
class MasteryOutcome:
    prev_status: str
    new_status: str
    prev_stability: float
    new_stability: float
    new_difficulty: float
    new_fsrs_state: int
    prev_proficiency: float
    new_proficiency: float
    review_count: int
    correct_count: int
    wrong_count: int
    lapse_count: int
    streak: int
    active_recall_correct: int
    distinct_correct_days: int
    correct_dates: list[str]
    next_review_at: str
    mastered_at: str | None
    transition_event: str  # "graduated" | "upgraded" | "lapsed" | "reset" | "maintained"
    reason: str


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def compute_retrievability(elapsed_days: float, stability: float) -> float:
    if stability <= 0.0:
        return 0.0
    if elapsed_days <= 0.0:
        return 1.0
    return float((1.0 + FACTOR * (elapsed_days / stability)) ** DECAY)


def _clamp_difficulty(d: float) -> float:
    return max(1.0, min(10.0, d))


def _initial_stability(rating: int) -> float:
    return max(0.1, FSRS_W[rating - 1])


def _initial_difficulty(rating: int) -> float:
    d0 = FSRS_W[4] - math.exp(FSRS_W[5] * (rating - 1)) + 1.0
    return _clamp_difficulty(d0)


def _next_difficulty(d: float, rating: int) -> float:
    d_init_easy = _initial_difficulty(4)
    delta_d = -FSRS_W[6] * (rating - 3)
    d_next = d + delta_d * (10.0 - d) / 9.0
    # Mean reversion toward initial difficulty for rating 4
    d_reverted = FSRS_W[7] * d_init_easy + (1.0 - FSRS_W[7]) * d_next
    return _clamp_difficulty(d_reverted)


def _next_recall_stability(d: float, s: float, r: float, rating: int) -> float:
    hard_penalty = FSRS_W[15] if rating == 2 else 1.0
    easy_bonus = FSRS_W[16] if rating == 4 else 1.0
    inc = (
        math.exp(FSRS_W[8])
        * (11.0 - d)
        * (s ** (-FSRS_W[9]))
        * (math.exp((1.0 - r) * FSRS_W[10]) - 1.0)
        * hard_penalty
        * easy_bonus
    )
    return max(0.1, s * (1.0 + inc))


def _next_forget_stability(d: float, s: float, r: float) -> float:
    s_new = (
        FSRS_W[11]
        * (d ** (-FSRS_W[12]))
        * (((s + 1.0) ** FSRS_W[13]) - 1.0)
        * math.exp((1.0 - r) * FSRS_W[14])
    )
    return max(0.1, min(s_new, s))


def _same_day_stability(s: float, rating: int) -> float:
    return max(0.1, s * math.exp(FSRS_W[17] * (rating - 3 + FSRS_W[18])))


def next_interval_days(stability: float, desired_retention: float = 0.90) -> float:
    retention = max(0.70, min(0.98, desired_retention))
    interval = (stability / FACTOR) * ((retention ** (1.0 / DECAY)) - 1.0)
    return max(0.25, interval)


def compute_proficiency_score(
    *,
    status: str,
    stability: float,
    retrievability: float,
    review_count: int,
    correct_count: int,
    streak: int,
    distinct_correct_days: int,
    graduation_stability: float = 21.0,
) -> float:
    """Compute an intuitive 0-100 proficiency score combining FSRS stability, retrievability, accuracy & spacing."""
    if status == "unseen":
        return 0.0
    if review_count == 0:
        if status == "mastered":
            return 90.0
        if status == "familiar":
            return 72.0
        if status == "reviewing":
            return 45.0
        if status == "learning":
            return 20.0
        return 10.0  # inbox

    accuracy = correct_count / max(1, review_count)
    # Log-scaled stability progress toward graduation threshold (and slightly beyond)
    stab_ratio = min(1.0, math.log1p(max(0.0, stability)) / math.log1p(max(1.0, graduation_stability * 1.5)))
    spacing_ratio = min(1.0, distinct_correct_days / 4.0)
    streak_ratio = min(1.0, streak / 5.0)
    raw = (
        40.0 * stab_ratio
        + 20.0 * max(0.0, min(1.0, retrievability))
        + 20.0 * accuracy
        + 10.0 * spacing_ratio
        + 10.0 * streak_ratio
    )
    if status == "mastered":
        raw = max(raw, 85.0)
    return round(max(0.0, min(100.0, raw)), 1)


def apply_review(
    item: dict[str, Any],
    rating: int,
    recall_depth: str = "recognition",
    now: datetime | None = None,
    settings: dict[str, Any] | None = None,
) -> MasteryOutcome:
    """
    Update FSRS memory variables and educational mastery status after one review/exam item.
    rating: 1=Again (wrong/forgot), 2=Hard (barely right), 3=Good (correct), 4=Easy (instant mastery)
    """
    cfg = {**DEFAULT_MASTERY_SETTINGS, **(settings or {})}
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    today_str = now_dt.astimezone().strftime("%Y-%m-%d")

    prev_status = str(item.get("status") or "unseen")
    prev_stability = float(item.get("fsrs_stability") or 0.0)
    prev_difficulty = float(item.get("fsrs_difficulty") or 5.0)
    prev_state = int(item.get("fsrs_state") or 0)
    prev_proficiency = float(item.get("proficiency_score") or 0.0)

    review_count = int(item.get("review_count") or 0) + 1
    correct_count = int(item.get("correct_count") or 0)
    wrong_count = int(item.get("wrong_count") or 0)
    lapse_count = int(item.get("lapse_count") or 0)
    streak = int(item.get("streak") or 0)
    active_recall_correct = int(item.get("active_recall_correct") or 0)

    raw_dates = item.get("correct_dates_json") or "[]"
    try:
        correct_dates: list[str] = list(json.loads(raw_dates)) if isinstance(raw_dates, str) else list(raw_dates)
    except Exception:
        correct_dates = []

    is_correct = rating >= 2
    last_dt = _parse_iso(item.get("last_reviewed_at"))
    elapsed_days = max(0.0, (now_dt - last_dt).total_seconds() / 86400.0) if last_dt else 0.0

    # 1. FSRS stability & difficulty update
    if prev_stability <= 0.0 or (review_count == 1 and prev_state == 0):
        new_s = _initial_stability(rating)
        new_d = _initial_difficulty(rating)
        # If pre-marked mastered from Excel and first spot check passed, preserve high stability
        if prev_status == "mastered" and is_correct and prev_stability >= 20.0:
            new_s = max(new_s, prev_stability * (1.2 if rating >= 3 else 1.05))
        new_state = 2 if is_correct else 1
    else:
        r_now = compute_retrievability(elapsed_days, prev_stability)
        new_d = _next_difficulty(prev_difficulty, rating)
        if not is_correct:
            new_s = _next_forget_stability(new_d, prev_stability, r_now)
            new_state = 3  # Relearning
        elif elapsed_days < 0.5:
            # Same-day repeated review: modest stability bump so same-day cramming cannot cheat graduation
            new_s = _same_day_stability(prev_stability, rating)
            new_state = 2 if prev_state >= 2 else 1
        else:
            new_s = _next_recall_stability(new_d, prev_stability, r_now, rating)
            # Active production recall (conjugation, fill-blank, translation) strengthens memory more than passive MCQ
            if recall_depth == "production" and rating >= 3:
                new_s *= 1.15
            new_state = 2

    new_s = round(min(3650.0, max(0.1, new_s)), 2)
    new_d = round(new_d, 2)

    # 2. Counters & spacing days
    if is_correct:
        correct_count += 1
        streak += 1
        if recall_depth == "production":
            active_recall_correct += 1
        if today_str not in correct_dates:
            correct_dates.append(today_str)
            correct_dates = correct_dates[-30:]
    else:
        wrong_count += 1
        if prev_status in ("reviewing", "familiar", "mastered"):
            lapse_count += 1
        streak = 0

    distinct_days = len(set(correct_dates))
    accuracy = correct_count / max(1, review_count)

    # 3. Educational mastery state machine
    grad_streak = int(cfg["graduation_streak"])
    grad_days = int(cfg["graduation_distinct_days"])
    grad_stab = float(cfg["graduation_stability_days"])
    grad_acc = float(cfg["graduation_min_accuracy"])
    desired_ret = float(cfg["desired_retention"])

    mastered_at = item.get("mastered_at")
    transition_event = "maintained"
    reason = ""

    if not is_correct:
        new_status = "learning"
        mastered_at = None
        if prev_status in ("mastered", "familiar"):
            transition_event = "lapsed"
            reason = f"答错触发回炉（原状态 {prev_status} → learning），已安排次日优先复测"
        else:
            transition_event = "reset"
            reason = "本次答错，连胜归零，继续留在 learning 重点巩固"
    else:
        meets_graduation = (
            streak >= grad_streak
            and distinct_days >= grad_days
            and new_s >= grad_stab
            and accuracy >= grad_acc
        )
        if prev_status == "mastered":
            new_status = "mastered"
            mastered_at = mastered_at or now_dt.replace(microsecond=0).isoformat()
            transition_event = "maintained"
            reason = f"抽检通过，稳固保持已学会状态（稳定性 {new_s:.1f} 天）"
        elif meets_graduation:
            new_status = "mastered"
            mastered_at = now_dt.replace(microsecond=0).isoformat()
            transition_event = "graduated"
            reason = (
                f"达到毕业门槛！连对 {streak} 次 · 跨 {distinct_days} 天 · "
                f"稳定性 {new_s:.1f} 天 · 正确率 {accuracy * 100:.0f}%"
            )
        elif streak >= max(3, grad_streak - 1) and distinct_days >= max(2, grad_days - 1) and new_s >= 5.0:
            new_status = "familiar"
            transition_event = "upgraded" if prev_status != "familiar" else "maintained"
            reason = (
                f"进入较熟悉阶段（还差：连对 {max(0, grad_streak - streak)} 次 / "
                f"跨日 {max(0, grad_days - distinct_days)} 天 / 稳定性 {max(0.0, grad_stab - new_s):.1f} 天即可毕业）"
            )
        elif streak >= 2 or (streak >= 1 and distinct_days >= 2):
            new_status = "reviewing"
            transition_event = "upgraded" if prev_status in ("unseen", "inbox", "learning") else "maintained"
            reason = f"进入巩固期（当前连对 {streak} 次，跨 {distinct_days} 天，稳定性 {new_s:.1f} 天）"
        else:
            new_status = "learning"
            transition_event = "upgraded" if prev_status in ("unseen", "inbox") else "maintained"
            reason = f"首次测试通过，进入学习巩固期（连对 {streak} 次）"

    # 4. Next review timestamp
    if not is_correct:
        interval_days = 0.5  # Review again within 12 hours / next day
    else:
        interval_days = next_interval_days(new_s, desired_ret)
        if new_status == "learning":
            interval_days = min(interval_days, 2.0)
        elif new_status == "reviewing":
            interval_days = max(1.0, min(interval_days, 10.0))
        elif new_status == "mastered":
            interval_days = max(21.0, interval_days)

    next_review_dt = now_dt + timedelta(days=interval_days)
    next_review_at = next_review_dt.replace(microsecond=0).isoformat()

    new_proficiency = compute_proficiency_score(
        status=new_status,
        stability=new_s,
        retrievability=1.0 if is_correct else 0.35,
        review_count=review_count,
        correct_count=correct_count,
        streak=streak,
        distinct_correct_days=distinct_days,
        graduation_stability=grad_stab,
    )

    return MasteryOutcome(
        prev_status=prev_status,
        new_status=new_status,
        prev_stability=prev_stability,
        new_stability=new_s,
        new_difficulty=new_d,
        new_fsrs_state=new_state,
        prev_proficiency=prev_proficiency,
        new_proficiency=new_proficiency,
        review_count=review_count,
        correct_count=correct_count,
        wrong_count=wrong_count,
        lapse_count=lapse_count,
        streak=streak,
        active_recall_correct=active_recall_correct,
        distinct_correct_days=distinct_days,
        correct_dates=correct_dates,
        next_review_at=next_review_at,
        mastered_at=mastered_at,
        transition_event=transition_event,
        reason=reason,
    )
