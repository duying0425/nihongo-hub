from __future__ import annotations

import random
from datetime import datetime
from pathlib import Path
from typing import Any

from app.db import db_session
from app.models import AutoExamRequest, ExamCreateRequest, ExamQuestionCreate
from app.service import create_exam, get_review_candidates, serialize_item


def _fetch_distractors(
    conn: Any,
    item: dict[str, Any],
    field: str,
    count: int = 3,
) -> list[str]:
    target_val = (item.get(field) or "").strip()
    level = item.get("jlpt_level") or ""
    itype = item.get("item_type") or "vocab"

    rows = conn.execute(
        f"""
        SELECT {field} FROM knowledge_items
        WHERE id != ? AND item_type = ? AND {field} != '' AND {field} != ?
        ORDER BY CASE WHEN jlpt_level = ? THEN 0 ELSE 1 END, RANDOM()
        LIMIT 25
        """,
        (item["id"], itype, target_val, level),
    ).fetchall()

    vals: list[str] = []
    seen = {target_val}
    for r in rows:
        v = str(r[0]).strip()
        if v and v not in seen and len(v) <= 80:
            seen.add(v)
            vals.append(v)
        if len(vals) >= count:
            break

    # Fallback across all types if not enough
    if len(vals) < count:
        more = conn.execute(
            f"""
            SELECT {field} FROM knowledge_items
            WHERE id != ? AND {field} != '' AND {field} != ?
            ORDER BY RANDOM()
            LIMIT 20
            """,
            (item["id"], target_val),
        ).fetchall()
        for r in more:
            v = str(r[0]).strip()
            if v and v not in seen and len(v) <= 80:
                seen.add(v)
                vals.append(v)
            if len(vals) >= count:
                break
    return vals


def _make_question_for_item(
    conn: Any, item: dict[str, Any], rng: random.Random
) -> ExamQuestionCreate:
    itype = item["item_type"]
    term = item["term"]
    reading = item.get("reading") or ""
    meaning = item.get("meaning_zh") or ""
    explanation = item.get("explanation") or ""
    extra = item.get("extra") or {}
    examples = item.get("examples") or []
    ex_ja = examples[0]["ja"] if examples and isinstance(examples[0], dict) else ""
    ex_zh = examples[0].get("zh", "") if examples and isinstance(examples[0], dict) else ""

    # 1. Grammar items
    if itype == "grammar":
        structure = extra.get("structure") or ""
        if ex_ja and meaning:
            distractors = _fetch_distractors(conn, item, "meaning_zh", 3)
            if len(distractors) >= 3:
                options = distractors + [meaning]
                rng.shuffle(options)
                return ExamQuestionCreate(
                    question_type="single_choice",
                    recall_depth="recognition",
                    prompt=f"语法「{term}」（{item.get('jlpt_level') or '通用'}）最准确的核心含义是？",
                    context_ja=ex_ja,
                    options=options,
                    correct_answer=meaning,
                    explanation=f"接续：{structure}\n{explanation}" if structure else (explanation or meaning),
                    knowledge_item_ids=[item["id"]],
                )
        return ExamQuestionCreate(
            question_type="short_answer",
            recall_depth="production",
            prompt=f"请说明语法「{term}」的接续方式与核心含义，并尝试造一个简单例句：",
            context_ja=ex_ja,
            correct_answer=f"含义：{meaning}" + (f"；接续：{structure}" if structure else ""),
            explanation=explanation or f"{meaning} / 例句：{ex_ja} {ex_zh}",
            knowledge_item_ids=[item["id"]],
        )

    # 2. Keigo items
    if itype == "keigo":
        teineigo = extra.get("teineigo") or term
        kenjougo = extra.get("kenjougo") or ""
        sonkeigo = extra.get("sonkeigo") or ""
        if kenjougo and kenjougo != "—" and rng.random() < 0.5:
            return ExamQuestionCreate(
                question_type="short_answer",
                recall_depth="production",
                prompt=f"敬语转换：请写出「{teineigo}」（{meaning}）对应的【自谦语（謙譲語）】表达：",
                correct_answer=kenjougo,
                explanation=f"普通礼貌体：{teineigo} ｜ 自谦语：{kenjougo} ｜ 尊敬语：{sonkeigo or '—'}",
                knowledge_item_ids=[item["id"]],
            )
        if sonkeigo and sonkeigo != "—":
            return ExamQuestionCreate(
                question_type="short_answer",
                recall_depth="production",
                prompt=f"敬语转换：请写出「{teineigo}」（{meaning}）对应的【尊敬语（尊敬語）】表达：",
                correct_answer=sonkeigo,
                explanation=f"普通礼貌体：{teineigo} ｜ 自谦语：{kenjougo or '—'} ｜ 尊敬语：{sonkeigo}",
                knowledge_item_ids=[item["id"]],
            )

    # 3. Nuance items
    if itype == "nuance":
        return ExamQuestionCreate(
            question_type="short_answer",
            recall_depth="production",
            prompt=f"近义词语感辨析：请区分「{term}」之间的核心语感差异与使用场景：",
            context_ja=ex_ja,
            correct_answer=meaning or explanation,
            explanation=explanation or meaning,
            knowledge_item_ids=[item["id"]],
        )

    # 4. Question / confusion items
    if itype == "question":
        src_sent = extra.get("source_sentence") or ex_ja
        doubt = extra.get("doubt_point") or meaning
        res = extra.get("ai_resolution") or explanation
        return ExamQuestionCreate(
            question_type="short_answer",
            recall_depth="production",
            prompt=f"历史疑问复测：{term}\n当时的困惑点：{doubt}\n请用自己的话写出正确理解或用法：",
            context_ja=src_sent,
            correct_answer=res,
            explanation=res,
            knowledge_item_ids=[item["id"]] + list(extra.get("linked_item_ids") or []),
        )

    # 5. Verbs: alternate between reading, transitivity/group, and meaning
    if itype == "verb":
        vgroup = extra.get("verb_group") or ""
        trans = extra.get("transitivity") or ""
        pair = extra.get("pair_word") or ""
        roll = rng.random()
        if reading and reading != term and roll < 0.40:
            return ExamQuestionCreate(
                question_type="reading",
                recall_depth="production",
                prompt=f"请写出动词「{term}」的平假名读音：" + (f"（含义：{meaning}）" if meaning else ""),
                context_ja=ex_ja,
                correct_answer=reading,
                acceptable_answers=[reading],
                explanation=f"{term}（{reading}）｜{vgroup} {trans}｜{meaning}" + (f"｜自他对应：{pair}" if pair else ""),
                knowledge_item_ids=[item["id"]],
            )
        if vgroup and trans and roll < 0.65:
            opts = ["五段·自动词", "五段·他动词", "一段·自动词", "一段·他动词"]
            base_g = "五段" if "五段" in vgroup else ("一段" if "一段" in vgroup else vgroup)
            base_t = "自动词" if trans == "自" else ("他动词" if trans == "他" else f"{trans}动词")
            ans = f"{base_g}·{base_t}"
            if ans not in opts:
                opts[0] = ans
            rng.shuffle(opts)
            return ExamQuestionCreate(
                question_type="single_choice",
                recall_depth="recognition",
                prompt=f"动词「{term}（{reading}）」的分类与自他属性是？",
                context_ja=ex_ja,
                options=opts,
                correct_answer=ans,
                explanation=f"{term}（{reading}）：{vgroup} / {trans} / {meaning}" + (f" / {pair}" if pair else ""),
                knowledge_item_ids=[item["id"]],
            )

    # 6. General vocab / katakana / proper_noun / expression / counter
    has_kanji = bool(reading and reading != term)
    if has_kanji and rng.random() < 0.45:
        return ExamQuestionCreate(
            question_type="reading",
            recall_depth="production",
            prompt=f"请写出「{term}」的假名读音：" + (f"（提示：{meaning}）" if meaning else ""),
            context_ja=ex_ja,
            correct_answer=reading,
            acceptable_answers=[reading],
            explanation=f"{term}（{reading}）：{meaning}" + (f"\n例句：{ex_ja} {ex_zh}" if ex_ja else ""),
            knowledge_item_ids=[item["id"]],
        )

    if meaning:
        distractors = _fetch_distractors(conn, item, "meaning_zh", 3)
        if len(distractors) >= 3:
            options = distractors + [meaning]
            rng.shuffle(options)
            reading_hint = f"（{reading}）" if reading and reading != term else ""
            return ExamQuestionCreate(
                question_type="single_choice",
                recall_depth="recognition",
                prompt=f"请选择「{term}」{reading_hint} 最准确的中文含义：",
                context_ja=ex_ja,
                options=options,
                correct_answer=meaning,
                explanation=f"{term}{reading_hint} [{item.get('pos') or itype}]：{meaning}"
                + (f"\n{explanation}" if explanation else "")
                + (f"\n例句：{ex_ja} {ex_zh}" if ex_ja else ""),
                knowledge_item_ids=[item["id"]],
            )

    # Fallback reading / recall
    return ExamQuestionCreate(
        question_type="reading" if reading else "short_answer",
        recall_depth="production",
        prompt=f"请写出「{term}」的读音或中文含义：",
        context_ja=ex_ja,
        correct_answer=reading or meaning or term,
        acceptable_answers=[x for x in (reading, meaning) if x],
        explanation=f"{term}（{reading}）：{meaning}",
        knowledge_item_ids=[item["id"]],
    )


def generate_auto_exam(
    payload: AutoExamRequest, db_path: Path | None = None
) -> dict[str, Any]:
    if payload.item_ids:
        with db_session(db_path) as conn:
            ph = ",".join(["?"] * len(payload.item_ids))
            rows = conn.execute(
                f"SELECT * FROM knowledge_items WHERE id IN ({ph})",
                [int(i) for i in payload.item_ids],
            ).fetchall()
            candidates = [serialize_item(r) for r in rows]
    else:
        cand_resp = get_review_candidates(
            limit=payload.count,
            jlpt_levels=payload.jlpt_levels or None,
            item_types=payload.item_types or None,
            focus_mode=payload.focus_mode,
            include_mastered_spot_check=payload.include_mastered_spot_check,
            db_path=db_path,
        )
        candidates = cand_resp["candidates"]
    if not candidates:
        raise ValueError("当前筛选条件下没有可用的知识点，请放宽等级或类型筛选")

    rng = random.Random()
    questions: list[ExamQuestionCreate] = []
    with db_session(db_path) as conn:
        for item in candidates:
            questions.append(_make_question_for_item(conn, item, rng))

    today = datetime.now().strftime("%Y-%m-%d")
    mode_labels = {
        "balanced": "综合智能复习卷",
        "due_first": "遗忘临界抢救卷",
        "weak_first": "错题薄弱攻坚卷",
        "new_first": "新采集首轮巩固卷",
        "verb_drill": "动词专项训练卷",
        "grammar_drill": "语法与辨析专项卷",
    }
    lvl_tag = f" [{'/'.join(payload.jlpt_levels)}]" if payload.jlpt_levels else ""
    title = payload.title.strip() or f"{today} {mode_labels.get(payload.focus_mode, '每日巩固卷')}{lvl_tag}"
    desc = (
        f"系统依据 FSRS 遗忘曲线自动生成（共 {len(questions)} 题，"
        f"策略：{mode_labels.get(payload.focus_mode, payload.focus_mode)}）。"
        f"提交后客观题自动判分并实时更新熟练度，主观题支持自评或交给外部 AI 精批。"
    )

    return create_exam(
        ExamCreateRequest(
            title=title,
            description=desc,
            source_ai="system_auto",
            mode=payload.focus_mode,
            questions=questions,
        ),
        db_path=db_path,
    )
