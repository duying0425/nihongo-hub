from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.config import DEFAULT_MASTERY_SETTINGS, PUBLIC_URL
from app.db import db_session, utc_now_iso
from app.mastery import apply_review, compute_proficiency_score, compute_retrievability
from app.models import (
    ExamCreateRequest,
    ExamGradingRequest,
    IngestRequest,
    KnowledgeItemInput,
    KnowledgeUpdateRequest,
    LessonCompleteRequest,
    LessonItemOutcome,
    LessonPlanRequest,
    MasterySettingsUpdate,
    QuickReviewRequest,
    StatusUpdateRequest,
    WebExamSubmitRequest,
)

PRODUCTION_QUESTION_TYPES = {
    "reading",
    "kanji",
    "conjugation",
    "fill_blank",
    "reorder",
    "translation",
    "sentence_correction",
    "short_answer",
}

OBJECTIVE_QUESTION_TYPES = {
    "single_choice",
    "reading",
    "kanji",
    "conjugation",
    "fill_blank",
    "reorder",
}


def normalize_text(text: str) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text).strip()
    s = re.sub(r"\s+", " ", s)
    return s


def normalize_for_key(text: str) -> str:
    s = normalize_text(text).lower()
    s = s.replace("〜", "~").replace("～", "~").replace("・", "").replace(" ", "")
    return s


def katakana_to_hiragana(text: str) -> str:
    out = []
    for ch in text:
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:
            out.append(chr(code - 0x60))
        else:
            out.append(ch)
    return "".join(out)


def make_canonical_key(item_type: str, term: str, reading: str = "") -> str:
    t = normalize_for_key(term)
    r = normalize_for_key(katakana_to_hiragana(reading))
    if item_type in ("grammar", "nuance", "expression", "question", "keigo", "counter"):
        return f"{item_type}:{t}"
    return f"{item_type}:{t}:{r}"


def normalize_answer_str(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").strip().lower()
    s = re.sub(r"[\s。．.、,，！!？?「」『』()（）\[\]【】]", "", s)
    return s


def _normalize_examples(examples: list[Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for ex in examples:
        if isinstance(ex, str):
            ja = ex.strip()
            if not ja:
                continue
            item = {"ja": ja, "furigana": "", "zh": "", "source": ""}
        elif hasattr(ex, "model_dump"):
            item = ex.model_dump()
        elif isinstance(ex, dict):
            item = {
                "ja": str(ex.get("ja") or "").strip(),
                "furigana": str(ex.get("furigana") or "").strip(),
                "zh": str(ex.get("zh") or "").strip(),
                "source": str(ex.get("source") or "").strip(),
            }
        else:
            continue
        key = normalize_for_key(item["ja"])
        if key and key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _merge_examples(existing_json: str, new_examples: list[Any]) -> str:
    try:
        cur = json.loads(existing_json or "[]")
    except Exception:
        cur = []
    merged = _normalize_examples(cur + list(new_examples))
    return json.dumps(merged, ensure_ascii=False)


def _merge_tags(existing_json: str, new_tags: list[str]) -> str:
    try:
        cur = json.loads(existing_json or "[]")
    except Exception:
        cur = []
    seen = set()
    out = []
    for t in list(cur) + list(new_tags or []):
        ts = normalize_text(str(t))
        if ts and ts not in seen:
            seen.add(ts)
            out.append(ts)
    return json.dumps(out, ensure_ascii=False)


def _merge_extra(existing_json: str, new_extra: dict[str, Any]) -> str:
    try:
        cur = json.loads(existing_json or "{}")
    except Exception:
        cur = {}
    if not isinstance(cur, dict):
        cur = {}
    for k, v in (new_extra or {}).items():
        if v is not None and v != "" and v != [] and v != {}:
            cur[k] = v
    return json.dumps(cur, ensure_ascii=False)


def serialize_item(row: Any) -> dict[str, Any]:
    d = dict(row)
    for field, default in (
        ("examples_json", []),
        ("tags_json", []),
        ("extra_json", {}),
        ("correct_dates_json", []),
    ):
        raw = d.pop(field, None)
        target_name = field.replace("_json", "")
        try:
            d[target_name] = json.loads(raw) if raw else default
        except Exception:
            d[target_name] = default

    # Compute live retrievability if reviewed
    stability = float(d.get("fsrs_stability") or 0.0)
    last_rev = d.get("last_reviewed_at")
    if stability > 0 and last_rev:
        try:
            dt = datetime.fromisoformat(str(last_rev).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            elapsed = max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0)
            d["retrievability"] = round(compute_retrievability(elapsed, stability), 3)
        except Exception:
            d["retrievability"] = None
    else:
        d["retrievability"] = None
    return d


def get_mastery_settings(db_path: Path | None = None) -> dict[str, Any]:
    cfg = dict(DEFAULT_MASTERY_SETTINGS)
    with db_session(db_path) as conn:
        rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
        for r in rows:
            try:
                cfg[r["key"]] = json.loads(r["value_json"])
            except Exception:
                pass
    return cfg


def update_mastery_settings(
    payload: MasterySettingsUpdate, db_path: Path | None = None
) -> dict[str, Any]:
    updates = payload.model_dump(exclude_none=True)
    now = utc_now_iso()
    with db_session(db_path) as conn:
        for k, v in updates.items():
            conn.execute(
                """
                INSERT INTO settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (k, json.dumps(v), now),
            )
    return get_mastery_settings(db_path)


def lookup_knowledge(
    *,
    query: str = "",
    item_type: str | None = None,
    jlpt_level: str | None = None,
    status: str | None = None,
    active_only: bool = False,
    tag: str | None = None,
    source: str | None = None,
    sort_by: str = "relevance",
    limit: int = 30,
    offset: int = 0,
    db_path: Path | None = None,
) -> dict[str, Any]:
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))
    where: list[str] = []
    params: list[Any] = []

    if item_type == "core":
        where.append("item_type != 'question'")
    elif item_type and item_type != "all":
        where.append("item_type = ?")
        params.append(item_type)
    if jlpt_level and jlpt_level != "all":
        where.append("jlpt_level = ?")
        params.append(jlpt_level.upper() if jlpt_level.upper() in ("N5", "N4", "N3", "N2", "N1", "CUSTOM") else jlpt_level)
    if status and status != "all":
        where.append("status = ?")
        params.append(status)
    if active_only:
        where.append("status != 'unseen'")
    if source and source != "all":
        where.append("source = ?")
        params.append(source)
    if tag:
        where.append("tags_json LIKE ?")
        params.append(f"%{tag}%")

    q_norm = normalize_text(query)
    if q_norm:
        like = f"%{q_norm}%"
        q_hira = katakana_to_hiragana(q_norm)
        like_hira = f"%{q_hira}%"
        where.append(
            "(term LIKE ? OR reading LIKE ? OR reading LIKE ? OR meaning_zh LIKE ? "
            "OR meaning_en LIKE ? OR explanation LIKE ? OR tags_json LIKE ? OR personal_note LIKE ?)"
        )
        params.extend([like, like, like_hira, like, like, like, like, like])

    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    if sort_by == "proficiency_asc":
        order_sql = "ORDER BY proficiency_score ASC, updated_at DESC"
    elif sort_by == "proficiency_desc":
        order_sql = "ORDER BY proficiency_score DESC, updated_at DESC"
    elif sort_by == "recent":
        order_sql = "ORDER BY updated_at DESC, id DESC"
    elif sort_by == "due":
        order_sql = "ORDER BY CASE WHEN next_review_at IS NULL THEN 1 ELSE 0 END, next_review_at ASC, id ASC"
    elif sort_by == "level":
        order_sql = (
            "ORDER BY CASE jlpt_level WHEN 'N5' THEN 1 WHEN 'N4' THEN 2 WHEN 'N3' THEN 3 "
            "WHEN 'N2' THEN 4 WHEN 'N1' THEN 5 ELSE 6 END, id ASC"
        )
    else:
        if q_norm:
            order_sql = (
                "ORDER BY CASE "
                "WHEN term = ? THEN 0 "
                "WHEN reading = ? THEN 1 "
                "WHEN term LIKE ? THEN 2 "
                "WHEN reading LIKE ? THEN 3 "
                "WHEN status != 'unseen' THEN 4 "
                "ELSE 5 END, "
                "CASE WHEN status != 'unseen' THEN 0 ELSE 1 END, "
                "CASE jlpt_level WHEN 'N5' THEN 1 WHEN 'N4' THEN 2 WHEN 'N3' THEN 3 WHEN 'N2' THEN 4 WHEN 'N1' THEN 5 ELSE 6 END, id ASC"
            )
            order_params: list[Any] = [q_norm, katakana_to_hiragana(q_norm), f"{q_norm}%", f"{katakana_to_hiragana(q_norm)}%"]
        else:
            order_sql = (
                "ORDER BY CASE status WHEN 'inbox' THEN 0 WHEN 'learning' THEN 1 WHEN 'reviewing' THEN 2 "
                "WHEN 'familiar' THEN 3 WHEN 'mastered' THEN 4 ELSE 5 END, updated_at DESC, id ASC"
            )
            order_params = []

    if sort_by != "relevance" or not q_norm:
        order_params = []

    with db_session(db_path) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM knowledge_items {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM knowledge_items {where_sql} {order_sql} LIMIT ? OFFSET ?",
            params + order_params + [limit, offset],
        ).fetchall()

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [serialize_item(r) for r in rows],
    }


def get_knowledge_item(item_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return None
        item = serialize_item(row)
        logs = conn.execute(
            "SELECT * FROM review_logs WHERE item_id = ? ORDER BY reviewed_at DESC LIMIT 20",
            (item_id,),
        ).fetchall()
        item["recent_reviews"] = [dict(l) for l in logs]

        # Outgoing links (e.g., question card -> linked vocab/grammar/nuance items)
        linked_ids = [int(i) for i in (item.get("extra") or {}).get("linked_item_ids") or [] if str(i).isdigit()]
        linked_items: list[dict[str, Any]] = []
        if linked_ids:
            ph = ",".join(["?"] * len(linked_ids))
            lrows = conn.execute(
                f"SELECT id, term, reading, item_type, jlpt_level, status, meaning_zh FROM knowledge_items WHERE id IN ({ph})",
                linked_ids,
            ).fetchall()
            linked_items = [dict(r) for r in lrows]
        item["linked_items"] = linked_items

        # Incoming backlinks: question cards linking this item_id, plus nuance cards comparing this term
        ref_map: dict[int, dict[str, Any]] = {}
        qrows = conn.execute(
            """
            SELECT id, term, reading, item_type, jlpt_level, status, meaning_zh, extra_json
            FROM knowledge_items
            WHERE id != ? AND item_type = 'question' AND extra_json LIKE ?
            ORDER BY updated_at DESC LIMIT 20
            """,
            (item_id, f"%{item_id}%"),
        ).fetchall()
        for qr in qrows:
            try:
                ex = json.loads(qr["extra_json"] or "{}")
            except Exception:
                ex = {}
            lids = [int(x) for x in (ex.get("linked_item_ids") or []) if str(x).isdigit()]
            if item_id in lids:
                ref_map[qr["id"]] = {
                    "id": qr["id"],
                    "term": qr["term"],
                    "reading": qr["reading"],
                    "item_type": qr["item_type"],
                    "jlpt_level": qr["jlpt_level"],
                    "status": qr["status"],
                    "meaning_zh": qr["meaning_zh"],
                }

        term_clean = (item.get("term") or "").strip()
        if item["item_type"] != "question" and len(term_clean) >= 2:
            nrows = conn.execute(
                """
                SELECT id, term, reading, item_type, jlpt_level, status, meaning_zh
                FROM knowledge_items
                WHERE id != ? AND item_type = 'nuance' AND (term LIKE ? OR extra_json LIKE ?)
                LIMIT 10
                """,
                (item_id, f"%{term_clean}%", f"%{term_clean}%"),
            ).fetchall()
            for nr in nrows:
                if nr["id"] not in ref_map and nr["id"] not in linked_ids:
                    ref_map[nr["id"]] = dict(nr)

        item["referenced_by"] = list(ref_map.values())
        return item


def _find_matching_existing(
    conn: Any, item: KnowledgeItemInput
) -> Any | None:
    term_n = normalize_text(item.term)
    read_n = normalize_text(item.reading)
    ck = make_canonical_key(item.item_type, term_n, read_n)

    # 1. Exact canonical key
    row = conn.execute("SELECT * FROM knowledge_items WHERE canonical_key = ?", (ck,)).fetchone()
    if row:
        return row

    # 2. Cross-type match for vocab <-> verb (seed 10k stores verbs under item_type='verb' or 'vocab')
    if item.item_type in ("vocab", "verb"):
        other_type = "verb" if item.item_type == "vocab" else "vocab"
        ck2 = make_canonical_key(other_type, term_n, read_n)
        row = conn.execute("SELECT * FROM knowledge_items WHERE canonical_key = ?", (ck2,)).fetchone()
        if row:
            return row
        if read_n:
            row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_type IN ('vocab', 'verb') AND term = ? AND reading = ? LIMIT 1",
                (term_n, read_n),
            ).fetchone()
            if row:
                return row
        else:
            row = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_type IN ('vocab', 'verb') AND term = ? ORDER BY CASE WHEN status != 'unseen' THEN 0 ELSE 1 END LIMIT 1",
                (term_n,),
            ).fetchone()
            if row:
                return row

    # 3. Grammar fuzzy match ignoring leading ～ / 〜
    if item.item_type == "grammar":
        stripped = term_n.lstrip("～〜~")
        if stripped:
            rows = conn.execute(
                "SELECT * FROM knowledge_items WHERE item_type = 'grammar' AND (term = ? OR term = ? OR term = ?) LIMIT 1",
                (term_n, f"～{stripped}", stripped),
            ).fetchall()
            if rows:
                return rows[0]

    # 4. Exact term + item_type if reading was empty
    if not read_n:
        row = conn.execute(
            "SELECT * FROM knowledge_items WHERE item_type = ? AND term = ? LIMIT 1",
            (item.item_type, term_n),
        ).fetchone()
        if row:
            return row

    return None


def create_single_knowledge_item(
    item: KnowledgeItemInput, source: str = "manual", db_path: Path | None = None
) -> dict[str, Any]:
    now = utc_now_iso()
    term_n = normalize_text(item.term)
    read_n = normalize_text(item.reading)
    ck = make_canonical_key(item.item_type, term_n, read_n)
    init_status = item.initial_status or "inbox"
    init_stab = 30.0 if init_status == "mastered" else 0.0
    init_prof = compute_proficiency_score(
        status=init_status,
        stability=init_stab,
        retrievability=1.0,
        review_count=0,
        correct_count=0,
        streak=0,
        distinct_correct_days=0,
    )
    next_rev = None if init_status == "unseen" else now
    mastered_at = now if init_status == "mastered" else None

    with db_session(db_path) as conn:
        existing = _find_matching_existing(conn, item)
        if existing:
            # Update existing instead of throwing conflict
            return _merge_existing_item(conn, existing, item, now)["item"]

        cur = conn.execute(
            """
            INSERT INTO knowledge_items (
                item_type, canonical_key, term, reading, jlpt_level, pos,
                meaning_zh, meaning_en, explanation, examples_json, tags_json, extra_json,
                source, personal_note, status, proficiency_score, fsrs_stability,
                next_review_at, mastered_at, encounter_count, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                item.item_type,
                ck,
                term_n,
                read_n,
                normalize_text(item.jlpt_level).upper(),
                normalize_text(item.pos),
                normalize_text(item.meaning_zh),
                normalize_text(item.meaning_en),
                item.explanation.strip(),
                json.dumps(_normalize_examples(item.examples), ensure_ascii=False),
                json.dumps([normalize_text(t) for t in item.tags if normalize_text(t)], ensure_ascii=False),
                json.dumps(item.extra or {}, ensure_ascii=False),
                source,
                item.personal_note.strip(),
                init_status,
                init_prof,
                init_stab,
                next_rev,
                mastered_at,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (cur.lastrowid,)).fetchone()
        return serialize_item(row)


def _merge_existing_item(
    conn: Any, existing: Any, incoming: KnowledgeItemInput, now: str
) -> dict[str, Any]:
    ex_d = dict(existing)
    item_id = ex_d["id"]
    prev_status = ex_d["status"]
    new_status = prev_status
    action = "updated"
    notice = ""

    # Upgrade item_type vocab -> verb if incoming provides rich verb info
    item_type = ex_d["item_type"]
    if item_type == "vocab" and incoming.item_type == "verb":
        item_type = "verb"

    reading = ex_d["reading"] or normalize_text(incoming.reading)
    jlpt_level = ex_d["jlpt_level"] or normalize_text(incoming.jlpt_level).upper()
    pos = ex_d["pos"] or normalize_text(incoming.pos)
    meaning_zh = ex_d["meaning_zh"]
    inc_meaning = normalize_text(incoming.meaning_zh)
    if inc_meaning and not meaning_zh:
        meaning_zh = inc_meaning
    elif inc_meaning and inc_meaning not in meaning_zh and len(meaning_zh) < 120:
        # Keep original, append distinct nuance if concise
        meaning_zh = f"{meaning_zh}；{inc_meaning}"

    meaning_en = ex_d["meaning_en"] or normalize_text(incoming.meaning_en)
    explanation = ex_d["explanation"]
    if incoming.explanation.strip():
        if not explanation:
            explanation = incoming.explanation.strip()
        elif incoming.explanation.strip() not in explanation:
            explanation = f"{explanation}\n\n【补充】{incoming.explanation.strip()}"

    personal_note = ex_d["personal_note"]
    if incoming.personal_note.strip():
        if not personal_note:
            personal_note = incoming.personal_note.strip()
        elif incoming.personal_note.strip() not in personal_note:
            personal_note = f"{personal_note} / {incoming.personal_note.strip()}"

    examples_json = _merge_examples(ex_d["examples_json"], incoming.examples)
    tags_json = _merge_tags(ex_d["tags_json"], incoming.tags)
    extra_json = _merge_extra(ex_d["extra_json"], incoming.extra)

    next_review_at = ex_d["next_review_at"]
    lapse_count = int(ex_d["lapse_count"] or 0)
    streak = int(ex_d["streak"] or 0)
    mastered_at = ex_d["mastered_at"]
    proficiency_score = float(ex_d["proficiency_score"] or 0.0)
    encounter_count = int(ex_d["encounter_count"] or 0) + 1

    if prev_status == "unseen":
        new_status = incoming.initial_status or "inbox"
        next_review_at = now
        proficiency_score = max(proficiency_score, 10.0)
        action = "activated_from_seed"
        notice = f"已从内置 {jlpt_level or '标准'} 知识库激活加入待巩固队列"
    elif prev_status == "mastered":
        if incoming.mark_confused:
            new_status = "learning"
            lapse_count += 1
            streak = 0
            mastered_at = None
            next_review_at = now
            proficiency_score = min(proficiency_score, 35.0)
            action = "lapsed_from_mastered"
            notice = "原为已学会，因本次遇到有疑问/遗忘，已回炉至 learning 重点复习"
        else:
            action = "already_mastered"
            notice = "该知识点当前为「已学会」，已同步补充例句/笔记（如实际已忘，可标记回炉复习）"
    else:
        if incoming.mark_confused:
            new_status = "learning"
            streak = 0
            next_review_at = now
            notice = "已在学习中，本次标记为困惑点，已提升至优先复习"
        else:
            next_review_at = next_review_at or now
            notice = f"已在学习队列（当前状态：{prev_status}），已合并补充信息"

    conn.execute(
        """
        UPDATE knowledge_items
        SET item_type = ?, reading = ?, jlpt_level = ?, pos = ?,
            meaning_zh = ?, meaning_en = ?, explanation = ?,
            examples_json = ?, tags_json = ?, extra_json = ?,
            personal_note = ?, status = ?, proficiency_score = ?,
            lapse_count = ?, streak = ?, next_review_at = ?,
            mastered_at = ?, encounter_count = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            item_type,
            reading,
            jlpt_level,
            pos,
            meaning_zh,
            meaning_en,
            explanation,
            examples_json,
            tags_json,
            extra_json,
            personal_note,
            new_status,
            proficiency_score,
            lapse_count,
            streak,
            next_review_at,
            mastered_at,
            encounter_count,
            now,
            item_id,
        ),
    )

    if action == "lapsed_from_mastered":
        conn.execute(
            """
            INSERT INTO review_logs (
                item_id, source, rating, is_correct, recall_depth,
                prev_status, new_status, prev_stability, new_stability,
                prev_proficiency, new_proficiency, note, reviewed_at
            ) VALUES (?, 'ingest_lapse', 1, 0, 'recognition', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                prev_status,
                new_status,
                float(ex_d["fsrs_stability"] or 0.0),
                max(1.0, float(ex_d["fsrs_stability"] or 0.0) * 0.25),
                float(ex_d["proficiency_score"] or 0.0),
                proficiency_score,
                "日常采集反馈遗忘/困惑，自动回炉",
                now,
            ),
        )

    row = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
    return {
        "action": action,
        "notice": notice,
        "item": serialize_item(row),
    }


def ingest_study_notes(
    payload: IngestRequest, db_path: Path | None = None
) -> dict[str, Any]:
    now = utc_now_iso()
    receipt: dict[str, Any] = {
        "created": [],
        "activated_from_seed": [],
        "updated": [],
        "lapsed_from_mastered": [],
        "already_mastered_notices": [],
        "questions_logged": [],
    }
    extracted_ids: list[int] = []
    term_to_id: dict[str, int] = {}

    with db_session(db_path) as conn:
        for incoming in payload.items:
            existing = _find_matching_existing(conn, incoming)
            if existing:
                res = _merge_existing_item(conn, existing, incoming, now)
                it = res["item"]
                extracted_ids.append(it["id"])
                term_to_id[normalize_text(it["term"])] = it["id"]
                entry_summary = {
                    "id": it["id"],
                    "term": it["term"],
                    "reading": it["reading"],
                    "item_type": it["item_type"],
                    "jlpt_level": it["jlpt_level"],
                    "status": it["status"],
                    "notice": res["notice"],
                }
                if res["action"] == "activated_from_seed":
                    receipt["activated_from_seed"].append(entry_summary)
                elif res["action"] == "lapsed_from_mastered":
                    receipt["lapsed_from_mastered"].append(entry_summary)
                elif res["action"] == "already_mastered":
                    receipt["already_mastered_notices"].append(entry_summary)
                else:
                    receipt["updated"].append(entry_summary)
            else:
                term_n = normalize_text(incoming.term)
                read_n = normalize_text(incoming.reading)
                ck = make_canonical_key(incoming.item_type, term_n, read_n)
                # Ensure canonical_key collision safety if reading differed slightly
                if conn.execute("SELECT 1 FROM knowledge_items WHERE canonical_key = ?", (ck,)).fetchone():
                    ck = f"{ck}:{int(datetime.now(timezone.utc).timestamp())}"
                init_status = incoming.initial_status or "inbox"
                init_stab = 30.0 if init_status == "mastered" else 0.0
                init_prof = compute_proficiency_score(
                    status=init_status,
                    stability=init_stab,
                    retrievability=1.0,
                    review_count=0,
                    correct_count=0,
                    streak=0,
                    distinct_correct_days=0,
                )
                cur = conn.execute(
                    """
                    INSERT INTO knowledge_items (
                        item_type, canonical_key, term, reading, jlpt_level, pos,
                        meaning_zh, meaning_en, explanation, examples_json, tags_json, extra_json,
                        source, personal_note, status, proficiency_score, fsrs_stability,
                        next_review_at, mastered_at, encounter_count, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        incoming.item_type,
                        ck,
                        term_n,
                        read_n,
                        normalize_text(incoming.jlpt_level).upper() or "CUSTOM",
                        normalize_text(incoming.pos),
                        normalize_text(incoming.meaning_zh),
                        normalize_text(incoming.meaning_en),
                        incoming.explanation.strip(),
                        json.dumps(_normalize_examples(incoming.examples), ensure_ascii=False),
                        json.dumps([normalize_text(t) for t in incoming.tags if normalize_text(t)], ensure_ascii=False),
                        json.dumps(incoming.extra or {}, ensure_ascii=False),
                        f"ai:{payload.source_ai}",
                        incoming.personal_note.strip(),
                        init_status,
                        init_prof,
                        init_stab,
                        now,
                        now if init_status == "mastered" else None,
                        now,
                        now,
                    ),
                )
                new_id = cur.lastrowid
                extracted_ids.append(new_id)
                term_to_id[term_n] = new_id
                receipt["created"].append(
                    {
                        "id": new_id,
                        "term": term_n,
                        "reading": read_n,
                        "item_type": incoming.item_type,
                        "jlpt_level": normalize_text(incoming.jlpt_level).upper() or "CUSTOM",
                        "status": init_status,
                        "notice": "新知识点已入库并加入待巩固队列",
                    }
                )

        # Log doubt / question cards
        for q in payload.questions:
            linked_ids: list[int] = []
            for rt in q.related_terms:
                rt_n = normalize_text(rt)
                if rt_n in term_to_id:
                    linked_ids.append(term_to_id[rt_n])
                else:
                    found = conn.execute(
                        "SELECT id FROM knowledge_items WHERE term = ? LIMIT 1", (rt_n,)
                    ).fetchone()
                    if found:
                        linked_ids.append(found["id"])
            title_n = normalize_text(q.title)
            ck = f"question:{normalize_for_key(title_n)}:{int(datetime.now(timezone.utc).timestamp() * 1000)}"
            extra = {
                "source_sentence": q.source_sentence.strip(),
                "doubt_point": q.doubt_point.strip(),
                "ai_resolution": q.ai_resolution.strip(),
                "linked_item_ids": sorted(set(linked_ids)),
                "related_terms": q.related_terms,
            }
            examples = [{"ja": q.source_sentence.strip(), "furigana": "", "zh": "", "source": payload.source_ai}] if q.source_sentence.strip() else []
            cur = conn.execute(
                """
                INSERT INTO knowledge_items (
                    item_type, canonical_key, term, reading, jlpt_level, pos,
                    meaning_zh, explanation, examples_json, tags_json, extra_json,
                    source, personal_note, status, proficiency_score, next_review_at,
                    encounter_count, created_at, updated_at
                ) VALUES ('question', ?, ?, '', ?, '疑问解构', ?, ?, ?, ?, ?, ?, '', 'inbox', 10.0, ?, 1, ?, ?)
                """,
                (
                    ck,
                    title_n,
                    normalize_text(q.jlpt_level).upper() or "CUSTOM",
                    q.doubt_point.strip()[:200],
                    q.ai_resolution.strip(),
                    json.dumps(examples, ensure_ascii=False),
                    json.dumps([normalize_text(t) for t in q.tags if normalize_text(t)] or ["疑问本"], ensure_ascii=False),
                    json.dumps(extra, ensure_ascii=False),
                    f"ai:{payload.source_ai}",
                    now,
                    now,
                    now,
                ),
            )
            qid = cur.lastrowid
            extracted_ids.append(qid)
            receipt["questions_logged"].append(
                {
                    "id": qid,
                    "title": title_n,
                    "linked_item_ids": extra["linked_item_ids"],
                }
            )

        summary_parts = []
        if receipt["created"]:
            summary_parts.append(f"新增 {len(receipt['created'])} 条")
        if receipt["activated_from_seed"]:
            summary_parts.append(f"从 N5-N1 基座激活 {len(receipt['activated_from_seed'])} 条")
        if receipt["updated"]:
            summary_parts.append(f"更新合并 {len(receipt['updated'])} 条")
        if receipt["lapsed_from_mastered"]:
            summary_parts.append(f"已学会回炉 {len(receipt['lapsed_from_mastered'])} 条")
        if receipt["already_mastered_notices"]:
            summary_parts.append(f"已学会复现提示 {len(receipt['already_mastered_notices'])} 条")
        if receipt["questions_logged"]:
            summary_parts.append(f"记录疑问卡片 {len(receipt['questions_logged'])} 条")
        summary_text = "；".join(summary_parts) if summary_parts else "已记录原始采集（未提取新条目）"

        cur_cap = conn.execute(
            """
            INSERT INTO captures (
                source_ai, raw_input, summary, status,
                extracted_item_ids_json, ingest_receipt_json, created_at
            ) VALUES (?, ?, ?, 'processed', ?, ?, ?)
            """,
            (
                payload.source_ai,
                payload.raw_input.strip(),
                payload.summary.strip() or summary_text,
                json.dumps(sorted(set(extracted_ids))),
                json.dumps(receipt, ensure_ascii=False),
                now,
            ),
        )
        capture_id = cur_cap.lastrowid

    return {
        "capture_id": capture_id,
        "source_ai": payload.source_ai,
        "summary": summary_text,
        "total_affected": len(set(extracted_ids)),
        "receipt": receipt,
    }


def update_knowledge_item(
    item_id: int, payload: KnowledgeUpdateRequest, db_path: Path | None = None
) -> dict[str, Any] | None:
    now = utc_now_iso()
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return None
        cur = dict(row)
        data = payload.model_dump(exclude_none=True)

        term = normalize_text(data["term"]) if "term" in data else cur["term"]
        reading = normalize_text(data["reading"]) if "reading" in data else cur["reading"]
        jlpt_level = normalize_text(data["jlpt_level"]).upper() if "jlpt_level" in data else cur["jlpt_level"]
        pos = normalize_text(data["pos"]) if "pos" in data else cur["pos"]
        meaning_zh = normalize_text(data["meaning_zh"]) if "meaning_zh" in data else cur["meaning_zh"]
        meaning_en = normalize_text(data["meaning_en"]) if "meaning_en" in data else cur["meaning_en"]
        explanation = data["explanation"].strip() if "explanation" in data else cur["explanation"]
        examples_json = (
            json.dumps(_normalize_examples(data["examples"]), ensure_ascii=False)
            if "examples" in data
            else cur["examples_json"]
        )
        tags_json = (
            json.dumps([normalize_text(t) for t in data["tags"] if normalize_text(t)], ensure_ascii=False)
            if "tags" in data
            else cur["tags_json"]
        )
        extra_json = (
            json.dumps(data["extra"], ensure_ascii=False)
            if "extra" in data
            else cur["extra_json"]
        )
        personal_note = data["personal_note"].strip() if "personal_note" in data else cur["personal_note"]

        status = data.get("status", cur["status"])
        proficiency = float(cur["proficiency_score"] or 0.0)
        stability = float(cur["fsrs_stability"] or 0.0)
        mastered_at = cur["mastered_at"]
        next_review_at = cur["next_review_at"]

        if "status" in data and status != cur["status"]:
            if status == "mastered":
                stability = max(stability, 30.0)
                proficiency = max(proficiency, 90.0)
                mastered_at = now
            elif status in ("inbox", "learning"):
                mastered_at = None
                next_review_at = now
                if cur["status"] == "mastered":
                    proficiency = min(proficiency, 35.0)
            elif status == "unseen":
                mastered_at = None
                next_review_at = None
                proficiency = 0.0

        conn.execute(
            """
            UPDATE knowledge_items
            SET term = ?, reading = ?, jlpt_level = ?, pos = ?,
                meaning_zh = ?, meaning_en = ?, explanation = ?,
                examples_json = ?, tags_json = ?, extra_json = ?,
                personal_note = ?, status = ?, proficiency_score = ?,
                fsrs_stability = ?, mastered_at = ?, next_review_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                term,
                reading,
                jlpt_level,
                pos,
                meaning_zh,
                meaning_en,
                explanation,
                examples_json,
                tags_json,
                extra_json,
                personal_note,
                status,
                proficiency,
                stability,
                mastered_at,
                next_review_at,
                now,
                item_id,
            ),
        )
        updated = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
        return serialize_item(updated)


def update_knowledge_status(
    item_id: int, payload: StatusUpdateRequest, db_path: Path | None = None
) -> dict[str, Any] | None:
    now = utc_now_iso()
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return None
        cur = dict(row)
        prev_status = cur["status"]
        new_status = payload.status or prev_status
        note = cur["personal_note"]
        if payload.personal_note is not None:
            if payload.append_note and note and payload.personal_note.strip():
                if payload.personal_note.strip() not in note:
                    note = f"{note}\n{payload.personal_note.strip()}"
            else:
                note = payload.personal_note.strip()

        stability = float(cur["fsrs_stability"] or 0.0)
        proficiency = float(cur["proficiency_score"] or 0.0)
        mastered_at = cur["mastered_at"]
        next_review_at = cur["next_review_at"]
        streak = int(cur["streak"] or 0)

        if new_status != prev_status:
            if new_status == "mastered":
                stability = max(stability, 30.0)
                proficiency = max(proficiency, 90.0)
                mastered_at = now
            elif new_status in ("inbox", "learning"):
                mastered_at = None
                next_review_at = now
                if prev_status == "mastered":
                    streak = 0
                    proficiency = min(proficiency, 35.0)
                    stability = min(stability, 2.0)
            elif new_status == "unseen":
                mastered_at = None
                next_review_at = None
                proficiency = 0.0
                stability = 0.0

            conn.execute(
                """
                INSERT INTO review_logs (
                    item_id, source, rating, is_correct, recall_depth,
                    prev_status, new_status, prev_stability, new_stability,
                    prev_proficiency, new_proficiency, note, reviewed_at
                ) VALUES (?, 'manual', ?, ?, 'recognition', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    4 if new_status == "mastered" else 1,
                    1 if new_status == "mastered" else 0,
                    prev_status,
                    new_status,
                    float(cur["fsrs_stability"] or 0.0),
                    stability,
                    float(cur["proficiency_score"] or 0.0),
                    proficiency,
                    f"手动调整状态 {prev_status} -> {new_status}",
                    now,
                ),
            )

        conn.execute(
            """
            UPDATE knowledge_items
            SET status = ?, personal_note = ?, fsrs_stability = ?,
                proficiency_score = ?, mastered_at = ?, next_review_at = ?,
                streak = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_status, note, stability, proficiency, mastered_at, next_review_at, streak, now, item_id),
        )
        updated = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
        return serialize_item(updated)


def record_quick_review(
    item_id: int, payload: QuickReviewRequest, db_path: Path | None = None
) -> dict[str, Any] | None:
    cfg = get_mastery_settings(db_path)
    now_dt = datetime.now(timezone.utc)
    now = now_dt.replace(microsecond=0).isoformat()

    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return None
        outcome = apply_review(dict(row), rating=payload.rating, recall_depth=payload.recall_depth, now=now_dt, settings=cfg)
        _persist_mastery_outcome(
            conn,
            item_id=item_id,
            outcome=outcome,
            rating=payload.rating,
            recall_depth=payload.recall_depth,
            source=payload.source,
            exam_id=None,
            question_id=None,
            note=payload.note or outcome.reason,
            now=now,
        )
        updated = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
        return {
            "item": serialize_item(updated),
            "transition": {
                "event": outcome.transition_event,
                "prev_status": outcome.prev_status,
                "new_status": outcome.new_status,
                "prev_proficiency": outcome.prev_proficiency,
                "new_proficiency": outcome.new_proficiency,
                "new_stability_days": outcome.new_stability,
                "next_review_at": outcome.next_review_at,
                "reason": outcome.reason,
            },
        }


def _persist_mastery_outcome(
    conn: Any,
    *,
    item_id: int,
    outcome: Any,
    rating: int,
    recall_depth: str,
    source: str,
    exam_id: int | None,
    question_id: int | None,
    note: str,
    now: str,
) -> None:
    conn.execute(
        """
        UPDATE knowledge_items
        SET status = ?, proficiency_score = ?, fsrs_stability = ?, fsrs_difficulty = ?,
            fsrs_state = ?, review_count = ?, correct_count = ?, wrong_count = ?,
            lapse_count = ?, streak = ?, active_recall_correct = ?,
            distinct_correct_days = ?, correct_dates_json = ?,
            last_reviewed_at = ?, next_review_at = ?, mastered_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            outcome.new_status,
            outcome.new_proficiency,
            outcome.new_stability,
            outcome.new_difficulty,
            outcome.new_fsrs_state,
            outcome.review_count,
            outcome.correct_count,
            outcome.wrong_count,
            outcome.lapse_count,
            outcome.streak,
            outcome.active_recall_correct,
            outcome.distinct_correct_days,
            json.dumps(outcome.correct_dates),
            now,
            outcome.next_review_at,
            outcome.mastered_at,
            now,
            item_id,
        ),
    )
    conn.execute(
        """
        INSERT INTO review_logs (
            item_id, exam_id, question_id, source, rating, is_correct, recall_depth,
            prev_status, new_status, prev_stability, new_stability,
            prev_proficiency, new_proficiency, note, reviewed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item_id,
            exam_id,
            question_id,
            source,
            rating,
            1 if rating >= 2 else 0,
            recall_depth,
            outcome.prev_status,
            outcome.new_status,
            outcome.prev_stability,
            outcome.new_stability,
            outcome.prev_proficiency,
            outcome.new_proficiency,
            note,
            now,
        ),
    )


def get_review_candidates(
    *,
    limit: int = 20,
    jlpt_levels: list[str] | None = None,
    item_types: list[str] | None = None,
    focus_mode: str = "balanced",
    include_mastered_spot_check: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    cfg = get_mastery_settings(db_path)
    limit = max(1, min(100, int(limit)))
    now = utc_now_iso()

    filters: list[str] = []
    filter_params: list[Any] = []
    if jlpt_levels:
        lvls = [l.upper() for l in jlpt_levels if l]
        if lvls:
            filters.append(f"jlpt_level IN ({','.join(['?'] * len(lvls))})")
            filter_params.extend(lvls)

    effective_types = list(item_types or [])
    if focus_mode == "verb_drill" and not effective_types:
        effective_types = ["verb"]
    elif focus_mode == "grammar_drill" and not effective_types:
        effective_types = ["grammar", "nuance", "expression"]

    if effective_types:
        filters.append(f"item_type IN ({','.join(['?'] * len(effective_types))})")
        filter_params.extend(effective_types)

    extra_where = (" AND " + " AND ".join(filters)) if filters else ""

    spot_ratio = float(cfg.get("mastered_spot_check_ratio", 0.10))
    spot_quota = max(1, round(limit * spot_ratio)) if (include_mastered_spot_check and spot_ratio > 0 and limit >= 5) else 0
    active_quota = limit - spot_quota

    selected: list[dict[str, Any]] = []
    selected_ids: set[int] = set()

    def _add_rows(rows: list[Any], reason: str, cap: int) -> None:
        for r in rows:
            if len(selected) >= cap:
                break
            rid = r["id"]
            if rid in selected_ids:
                continue
            selected_ids.add(rid)
            it = serialize_item(r)
            it["selection_reason"] = reason
            selected.append(it)

    with db_session(db_path) as conn:
        # Bucket 1: Lapsed / high-error learning items
        weak_rows = conn.execute(
            f"""
            SELECT * FROM knowledge_items
            WHERE status IN ('learning', 'reviewing') AND (lapse_count > 0 OR wrong_count > correct_count) {extra_where}
            ORDER BY lapse_count DESC, wrong_count DESC, proficiency_score ASC, updated_at DESC
            LIMIT ?
            """,
            filter_params + [limit],
        ).fetchall()

        # Bucket 2: Due for FSRS review
        due_rows = conn.execute(
            f"""
            SELECT * FROM knowledge_items
            WHERE status IN ('learning', 'reviewing', 'familiar')
              AND (next_review_at IS NULL OR next_review_at <= ?) {extra_where}
            ORDER BY CASE WHEN next_review_at IS NULL THEN 0 ELSE 1 END, next_review_at ASC, proficiency_score ASC
            LIMIT ?
            """,
            [now] + filter_params + [limit],
        ).fetchall()

        # Bucket 3: Newly ingested inbox items
        inbox_rows = conn.execute(
            f"""
            SELECT * FROM knowledge_items
            WHERE status = 'inbox' {extra_where}
            ORDER BY encounter_count DESC, created_at DESC
            LIMIT ?
            """,
            filter_params + [limit],
        ).fetchall()

        # Bucket 4: Other active items not yet mastered
        active_rows = conn.execute(
            f"""
            SELECT * FROM knowledge_items
            WHERE status IN ('learning', 'reviewing', 'familiar') {extra_where}
            ORDER BY proficiency_score ASC, CASE WHEN last_reviewed_at IS NULL THEN 0 ELSE 1 END, last_reviewed_at ASC
            LIMIT ?
            """,
            filter_params + [limit],
        ).fetchall()

        if focus_mode == "weak_first":
            _add_rows(weak_rows, "易忘/错题重点回炉", active_quota)
            _add_rows(due_rows, "到达 FSRS 遗忘临界复习点", active_quota)
            _add_rows(inbox_rows, "新采集待首轮巩固", active_quota)
            _add_rows(active_rows, "活跃巩固队列", active_quota)
        elif focus_mode == "new_first":
            _add_rows(inbox_rows, "新采集待首轮巩固", active_quota)
            _add_rows(weak_rows, "易忘/错题重点回炉", active_quota)
            _add_rows(due_rows, "到达 FSRS 遗忘临界复习点", active_quota)
            _add_rows(active_rows, "活跃巩固队列", active_quota)
        elif focus_mode == "due_first":
            _add_rows(due_rows, "到达 FSRS 遗忘临界复习点", active_quota)
            _add_rows(weak_rows, "易忘/错题重点回炉", active_quota)
            _add_rows(inbox_rows, "新采集待首轮巩固", active_quota)
            _add_rows(active_rows, "活跃巩固队列", active_quota)
        else:
            # Balanced mix: up to 35% weak, 35% due, 30% inbox, then fill remaining
            _add_rows(weak_rows, "易忘/错题重点回炉", min(active_quota, max(2, int(active_quota * 0.35))))
            _add_rows(due_rows, "到达 FSRS 遗忘临界复习点", min(active_quota, len(selected) + max(2, int(active_quota * 0.40))))
            _add_rows(inbox_rows, "新采集待首轮巩固", min(active_quota, len(selected) + max(2, int(active_quota * 0.35))))
            _add_rows(due_rows, "到达 FSRS 遗忘临界复习点", active_quota)
            _add_rows(inbox_rows, "新采集待首轮巩固", active_quota)
            _add_rows(active_rows, "活跃巩固队列", active_quota)

        # Bucket 5: Spot-check mastered items (oldest reviewed first)
        if spot_quota > 0 and len(selected) < limit:
            mastered_rows = conn.execute(
                f"""
                SELECT * FROM knowledge_items
                WHERE status = 'mastered' {extra_where}
                ORDER BY CASE WHEN last_reviewed_at IS NULL THEN 0 ELSE 1 END, last_reviewed_at ASC, fsrs_stability ASC
                LIMIT ?
                """,
                filter_params + [spot_quota + 3],
            ).fetchall()
            _add_rows(mastered_rows, "已学会防遗忘抽检", limit)

        # Fallback if user filtered to a level with only unseen seed items
        if len(selected) < limit:
            seed_rows = conn.execute(
                f"""
                SELECT * FROM knowledge_items
                WHERE status = 'unseen' {extra_where}
                ORDER BY CASE jlpt_level WHEN 'N5' THEN 1 WHEN 'N4' THEN 2 WHEN 'N3' THEN 3 WHEN 'N2' THEN 4 WHEN 'N1' THEN 5 ELSE 6 END, id ASC
                LIMIT ?
                """,
                filter_params + [limit - len(selected)],
            ).fetchall()
            _add_rows(seed_rows, "N5-N1 基座新知识探索", limit)

        # Attach recent mistake history as non-restrictive background context for AI variant generation
        if selected:
            wrong_qrows = conn.execute(
                """
                SELECT eq.exam_id, eq.order_no, eq.prompt, eq.user_answer, eq.correct_answer,
                       eq.mistake_reason, eq.graded_at, eq.knowledge_item_ids_json
                FROM exam_questions eq
                WHERE eq.graded_at IS NOT NULL AND (eq.is_correct = 0 OR eq.score < 1.0)
                ORDER BY eq.graded_at DESC, eq.id DESC
                LIMIT 200
                """
            ).fetchall()
            mistakes_by_item: dict[int, list[dict[str, Any]]] = {}
            for wq in wrong_qrows:
                try:
                    lids = json.loads(wq["knowledge_item_ids_json"] or "[]")
                except Exception:
                    lids = []
                for lid in lids:
                    bucket = mistakes_by_item.setdefault(int(lid), [])
                    if len(bucket) < 2:
                        bucket.append(
                            {
                                "exam_id": wq["exam_id"],
                                "prompt": wq["prompt"],
                                "user_answer": wq["user_answer"],
                                "correct_answer": wq["correct_answer"],
                                "mistake_reason": wq["mistake_reason"],
                                "graded_at": wq["graded_at"],
                            }
                        )
            for cand in selected:
                rm = mistakes_by_item.get(cand["id"])
                if rm:
                    cand["recent_mistakes"] = rm

    return {
        "focus_mode": focus_mode,
        "count": len(selected),
        "design_note": "recent_mistakes 仅为历史失误背景参考，请自由发散拓展新语境、形近/近义对比与多样题型，无需局限于原题或单一错因。",
        "graduation_rules": {
            "streak": cfg["graduation_streak"],
            "distinct_days": cfg["graduation_distinct_days"],
            "stability_days": cfg["graduation_stability_days"],
            "min_accuracy": cfg["graduation_min_accuracy"],
        },
        "candidates": selected,
    }


def create_exam(payload: ExamCreateRequest, db_path: Path | None = None) -> dict[str, Any]:
    now = utc_now_iso()
    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO exams (
                title, description, source_ai, mode, status, total_questions, created_at
            ) VALUES (?, ?, ?, ?, 'open', ?, ?)
            """,
            (
                payload.title.strip(),
                payload.description.strip(),
                payload.source_ai.strip() or "external_ai",
                payload.mode.strip() or "mixed",
                len(payload.questions),
                now,
            ),
        )
        exam_id = cur.lastrowid

        for idx, q in enumerate(payload.questions, start=1):
            depth = q.recall_depth or (
                "production" if q.question_type in PRODUCTION_QUESTION_TYPES else "recognition"
            )
            conn.execute(
                """
                INSERT INTO exam_questions (
                    exam_id, order_no, question_type, recall_depth,
                    prompt, context_ja, options_json, correct_answer,
                    acceptable_answers_json, explanation, knowledge_item_ids_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exam_id,
                    idx,
                    q.question_type,
                    depth,
                    q.prompt.strip(),
                    q.context_ja.strip(),
                    json.dumps(q.options, ensure_ascii=False),
                    q.correct_answer.strip(),
                    json.dumps(q.acceptable_answers, ensure_ascii=False),
                    q.explanation.strip(),
                    json.dumps([int(i) for i in q.knowledge_item_ids]),
                ),
            )

    detail = get_exam_detail(exam_id, db_path=db_path)
    assert detail is not None
    return detail


def list_exams(limit: int = 30, db_path: Path | None = None) -> list[dict[str, Any]]:
    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM exams ORDER BY created_at DESC, id DESC LIMIT ?",
            (max(1, min(100, limit)),),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["summary"] = json.loads(d.pop("summary_json", "{}") or "{}")
        except Exception:
            d["summary"] = {}
        d["web_url"] = f"{PUBLIC_URL}/#exam/{d['id']}"
        out.append(d)
    return out


def get_exam_detail(exam_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        erow = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        if not erow:
            return None
        exam = dict(erow)
        try:
            exam["summary"] = json.loads(exam.pop("summary_json", "{}") or "{}")
        except Exception:
            exam["summary"] = {}
        exam["web_url"] = f"{PUBLIC_URL}/#exam/{exam['id']}"

        qrows = conn.execute(
            "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY order_no ASC",
            (exam_id,),
        ).fetchall()

        all_item_ids: set[int] = set()
        questions: list[dict[str, Any]] = []
        for qr in qrows:
            qd = dict(qr)
            qd["options"] = json.loads(qd.pop("options_json", "[]") or "[]")
            qd["acceptable_answers"] = json.loads(qd.pop("acceptable_answers_json", "[]") or "[]")
            qd["knowledge_item_ids"] = json.loads(qd.pop("knowledge_item_ids_json", "[]") or "[]")
            qd["is_correct"] = None if qd["is_correct"] is None else bool(qd["is_correct"])
            all_item_ids.update(qd["knowledge_item_ids"])
            questions.append(qd)

        item_map: dict[int, dict[str, Any]] = {}
        if all_item_ids:
            placeholders = ",".join(["?"] * len(all_item_ids))
            irows = conn.execute(
                f"SELECT id, term, reading, item_type, jlpt_level, meaning_zh, status, proficiency_score FROM knowledge_items WHERE id IN ({placeholders})",
                list(all_item_ids),
            ).fetchall()
            for ir in irows:
                item_map[ir["id"]] = dict(ir)

        for qd in questions:
            qd["linked_items"] = [item_map[i] for i in qd["knowledge_item_ids"] if i in item_map]

        exam["questions"] = questions
        return exam


def _check_objective_match(user_answer: str, correct_answer: str, acceptable: list[str], options: list[str]) -> bool:
    ua = normalize_answer_str(user_answer)
    if not ua:
        return False
    targets = [correct_answer] + list(acceptable or [])
    # Allow matching choice letter ("A"/"1") or full option text
    if options and correct_answer:
        for idx, opt in enumerate(options):
            letter = chr(ord("A") + idx)
            if normalize_answer_str(opt) == normalize_answer_str(correct_answer):
                targets.extend(
                    [
                        letter,
                        str(idx + 1),
                        f"{letter}.{opt}",
                        f"{letter}. {opt}",
                        f"{letter}({opt})",
                        f"{letter}（{opt}）",
                    ]
                )
            elif normalize_answer_str(correct_answer) in (letter.lower(), str(idx + 1)):
                targets.extend([opt, f"{letter}.{opt}", f"{letter}. {opt}", f"{letter}({opt})", f"{letter}（{opt}）"])
    norm_targets = {normalize_answer_str(t) for t in targets if normalize_answer_str(t)}
    if ua in norm_targets:
        return True
    # Also accept hiragana equivalent for reading questions
    if katakana_to_hiragana(ua) in {katakana_to_hiragana(t) for t in norm_targets}:
        return True
    return False


def submit_web_exam(
    exam_id: int, payload: WebExamSubmitRequest, db_path: Path | None = None
) -> dict[str, Any] | None:
    cfg = get_mastery_settings(db_path)
    now_dt = datetime.now(timezone.utc)
    now = now_dt.replace(microsecond=0).isoformat()
    answer_map = {a.question_id: a for a in payload.answers}

    transitions: list[dict[str, Any]] = []
    pending_subjective: list[int] = []

    with db_session(db_path) as conn:
        erow = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        if not erow:
            return None
        qrows = conn.execute(
            "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY order_no ASC",
            (exam_id,),
        ).fetchall()

        graded_count = 0
        correct_count = 0
        score_sum = 0.0

        for qr in qrows:
            qd = dict(qr)
            qid = qd["id"]
            if qd["graded_at"] is not None:
                # Preserve already-graded questions (e.g. earlier AI or web grading on partial exam)
                graded_count += 1
                if qd["is_correct"]:
                    correct_count += 1
                score_sum += float(qd["score"] or 0.0)
                continue

            ans_obj = answer_map.get(qid)
            user_answer = (ans_obj.user_answer if ans_obj else (qd["user_answer"] or "")).strip()
            self_rating = ans_obj.self_rating if ans_obj else None

            options = json.loads(qd["options_json"] or "[]")
            acceptable = json.loads(qd["acceptable_answers_json"] or "[]")
            linked_ids = json.loads(qd["knowledge_item_ids_json"] or "[]")

            can_auto_grade = (
                qd["question_type"] in OBJECTIVE_QUESTION_TYPES
                and bool((qd["correct_answer"] or "").strip())
            )

            mistake_reason = ""
            if can_auto_grade:
                is_ok = _check_objective_match(user_answer, qd["correct_answer"], acceptable, options)
                rating = 3 if is_ok else 1
                score = 1.0 if is_ok else 0.0
                if is_ok:
                    feedback = "系统自动判分：回答正确"
                elif not user_answer:
                    feedback = f"主动留空（不会，已记入错题本并安排重点巩固）｜参考答案「{qd['correct_answer']}」"
                    mistake_reason = "主动留空（不会）"
                else:
                    feedback = f"系统自动判分：参考答案「{qd['correct_answer']}」"
                graded_by = "system_auto"
            elif self_rating is not None:
                rating = int(self_rating)
                is_ok = rating >= 2
                score = {1: 0.0, 2: 0.6, 3: 0.9, 4: 1.0}[rating]
                feedback = f"Web 自评完成（评级 {rating}/4）"
                if not is_ok and not user_answer:
                    mistake_reason = "主动留空（不会）"
                graded_by = "self_review"
            else:
                # Save user answer and wait for AI grading
                conn.execute(
                    "UPDATE exam_questions SET user_answer = ? WHERE id = ?",
                    (user_answer, qid),
                )
                pending_subjective.append(qd["order_no"])
                continue

            conn.execute(
                """
                UPDATE exam_questions
                SET user_answer = ?, is_correct = ?, score = ?, rating = ?,
                    ai_feedback = ?, mistake_reason = ?, graded_by = ?, graded_at = ?
                WHERE id = ?
                """,
                (user_answer, 1 if is_ok else 0, score, rating, feedback, mistake_reason, graded_by, now, qid),
            )
            graded_count += 1
            if is_ok:
                correct_count += 1
            score_sum += float(score)

            for item_id in linked_ids:
                irow = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
                if not irow:
                    continue
                outcome = apply_review(
                    dict(irow),
                    rating=rating,
                    recall_depth=qd["recall_depth"],
                    now=now_dt,
                    settings=cfg,
                )
                _persist_mastery_outcome(
                    conn,
                    item_id=item_id,
                    outcome=outcome,
                    rating=rating,
                    recall_depth=qd["recall_depth"],
                    source="exam",
                    exam_id=exam_id,
                    question_id=qid,
                    note=f"考卷 #{exam_id} 第{qd['order_no']}题：{outcome.reason}",
                    now=now,
                )
                transitions.append(
                    {
                        "item_id": item_id,
                        "term": irow["term"],
                        "reading": irow["reading"],
                        "event": outcome.transition_event,
                        "prev_status": outcome.prev_status,
                        "new_status": outcome.new_status,
                        "new_proficiency": outcome.new_proficiency,
                        "new_stability_days": outcome.new_stability,
                        "next_review_at": outcome.next_review_at,
                        "reason": outcome.reason,
                    }
                )

        exam_status = "submitted_pending_ai" if pending_subjective else "graded"
        score_pct = round(100.0 * score_sum / max(1, graded_count), 1) if graded_count > 0 else None
        existing_summary = {}
        try:
            existing_summary = json.loads(erow["summary_json"] or "{}")
        except Exception:
            pass
        summary = _build_grading_summary(transitions, pending_subjective, merge_prev=existing_summary)

        conn.execute(
            """
            UPDATE exams
            SET status = ?, correct_questions = ?, score_percent = ?,
                summary_json = ?, submitted_at = ?, graded_at = ?
            WHERE id = ?
            """,
            (
                exam_status,
                correct_count,
                score_pct,
                json.dumps(summary, ensure_ascii=False),
                now,
                None if pending_subjective else now,
                exam_id,
            ),
        )

    detail = get_exam_detail(exam_id, db_path=db_path)
    assert detail is not None
    detail["mastery_transitions"] = transitions
    return detail


def submit_exam_grading(
    exam_id: int, payload: ExamGradingRequest, db_path: Path | None = None
) -> dict[str, Any] | None:
    cfg = get_mastery_settings(db_path)
    now_dt = datetime.now(timezone.utc)
    now = now_dt.replace(microsecond=0).isoformat()

    transitions: list[dict[str, Any]] = []
    with db_session(db_path) as conn:
        erow = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        if not erow:
            return None
        qrows = conn.execute(
            "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY order_no ASC",
            (exam_id,),
        ).fetchall()
        by_id = {r["id"]: dict(r) for r in qrows}
        by_order = {r["order_no"]: dict(r) for r in qrows}

        for res in payload.results:
            qd = None
            if res.question_id is not None and res.question_id in by_id:
                qd = by_id[res.question_id]
            elif res.order_no is not None and res.order_no in by_order:
                qd = by_order[res.order_no]
            if not qd:
                continue

            qid = qd["id"]
            already_graded = qd["graded_at"] is not None
            rating = res.rating if res.rating is not None else (3 if res.is_correct else 1)
            score = res.score if res.score is not None else (1.0 if res.is_correct else 0.0)
            user_answer = res.user_answer if res.user_answer != "" else (qd["user_answer"] or "")

            conn.execute(
                """
                UPDATE exam_questions
                SET user_answer = ?, is_correct = ?, score = ?, rating = ?,
                    ai_feedback = ?, mistake_reason = ?, graded_by = ?, graded_at = ?
                WHERE id = ?
                """,
                (
                    user_answer,
                    1 if res.is_correct else 0,
                    score,
                    rating,
                    res.ai_feedback.strip(),
                    res.mistake_reason.strip(),
                    payload.graded_by,
                    now,
                    qid,
                ),
            )

            if not already_graded:
                linked_ids = json.loads(qd["knowledge_item_ids_json"] or "[]")
                for item_id in linked_ids:
                    irow = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
                    if not irow:
                        continue
                    outcome = apply_review(
                        dict(irow),
                        rating=rating,
                        recall_depth=qd["recall_depth"],
                        now=now_dt,
                        settings=cfg,
                    )
                    note_txt = f"AI({payload.graded_by}) 批改考卷 #{exam_id} 第{qd['order_no']}题"
                    if res.mistake_reason.strip():
                        note_txt += f" | 错因：{res.mistake_reason.strip()}"
                    _persist_mastery_outcome(
                        conn,
                        item_id=item_id,
                        outcome=outcome,
                        rating=rating,
                        recall_depth=qd["recall_depth"],
                        source="ai_chat",
                        exam_id=exam_id,
                        question_id=qid,
                        note=note_txt,
                        now=now,
                    )
                    transitions.append(
                        {
                            "item_id": item_id,
                            "term": irow["term"],
                            "reading": irow["reading"],
                            "event": outcome.transition_event,
                            "prev_status": outcome.prev_status,
                            "new_status": outcome.new_status,
                            "new_proficiency": outcome.new_proficiency,
                            "new_stability_days": outcome.new_stability,
                            "next_review_at": outcome.next_review_at,
                            "reason": outcome.reason,
                        }
                    )

        # Recompute overall exam stats
        refreshed = conn.execute(
            "SELECT order_no, is_correct, score, graded_at FROM exam_questions WHERE exam_id = ?",
            (exam_id,),
        ).fetchall()
        ungraded = [r["order_no"] for r in refreshed if r["graded_at"] is None]
        correct_total = sum(1 for r in refreshed if r["is_correct"] == 1)
        graded_total = sum(1 for r in refreshed if r["graded_at"] is not None)
        score_sum = sum(float(r["score"] or 0.0) for r in refreshed if r["graded_at"] is not None)
        score_pct = round(100.0 * score_sum / max(1, graded_total), 1) if graded_total else None

        existing_summary = {}
        try:
            existing_summary = json.loads(erow["summary_json"] or "{}")
        except Exception:
            pass
        new_summary = _build_grading_summary(transitions, ungraded, merge_prev=existing_summary)

        conn.execute(
            """
            UPDATE exams
            SET status = ?, correct_questions = ?, score_percent = ?,
                summary_json = ?, submitted_at = COALESCE(submitted_at, ?), graded_at = ?
            WHERE id = ?
            """,
            (
                "submitted_pending_ai" if ungraded else "graded",
                correct_total,
                score_pct,
                json.dumps(new_summary, ensure_ascii=False),
                now,
                None if ungraded else now,
                exam_id,
            ),
        )

    detail = get_exam_detail(exam_id, db_path=db_path)
    assert detail is not None
    detail["mastery_transitions"] = transitions
    return detail


def _build_grading_summary(
    transitions: list[dict[str, Any]],
    pending_order_nos: list[int],
    merge_prev: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prev = merge_prev or {}
    graduated = list(prev.get("graduated", []))
    upgraded = list(prev.get("upgraded", []))
    lapsed = list(prev.get("lapsed", []))

    for t in transitions:
        label = f"{t['term']}（{t['reading']}）" if t.get("reading") and t["reading"] != t["term"] else t["term"]
        if t["event"] == "graduated":
            graduated.append({"item_id": t["item_id"], "label": label, "reason": t["reason"]})
        elif t["event"] == "upgraded":
            upgraded.append(
                {
                    "item_id": t["item_id"],
                    "label": label,
                    "from": t["prev_status"],
                    "to": t["new_status"],
                    "reason": t["reason"],
                }
            )
        elif t["event"] in ("lapsed", "reset"):
            lapsed.append(
                {
                    "item_id": t["item_id"],
                    "label": label,
                    "from": t["prev_status"],
                    "to": t["new_status"],
                    "reason": t["reason"],
                }
            )

    return {
        "graduated": graduated,
        "upgraded": upgraded,
        "lapsed": lapsed,
        "pending_subjective_order_nos": pending_order_nos,
    }


def list_mistakes(
    *,
    resolved: str = "all",
    limit: int = 50,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """
    Aggregate all wrong or partial-credit exam questions into an automatic Mistakes Notebook.
    A mistake is considered 'resolved' once every linked knowledge item has been answered correctly
    strictly after the mistake timestamp (or reached mastered).
    """
    limit = max(1, min(200, int(limit)))
    with db_session(db_path) as conn:
        qrows = conn.execute(
            """
            SELECT eq.*, e.title AS exam_title, e.source_ai AS exam_source_ai
            FROM exam_questions eq
            JOIN exams e ON e.id = eq.exam_id
            WHERE eq.graded_at IS NOT NULL AND (eq.is_correct = 0 OR eq.score < 1.0)
            ORDER BY eq.graded_at DESC, eq.id DESC
            LIMIT 300
            """
        ).fetchall()

        all_item_ids: set[int] = set()
        parsed_rows: list[tuple[dict[str, Any], list[int]]] = []
        for r in qrows:
            qd = dict(r)
            lids = [int(i) for i in json.loads(qd.pop("knowledge_item_ids_json", "[]") or "[]")]
            qd["options"] = json.loads(qd.pop("options_json", "[]") or "[]")
            qd["acceptable_answers"] = json.loads(qd.pop("acceptable_answers_json", "[]") or "[]")
            qd["knowledge_item_ids"] = lids
            qd["is_correct"] = bool(qd["is_correct"])
            all_item_ids.update(lids)
            parsed_rows.append((qd, lids))

        item_map: dict[int, dict[str, Any]] = {}
        latest_ok_map: dict[int, str] = {}
        if all_item_ids:
            ph = ",".join(["?"] * len(all_item_ids))
            irows = conn.execute(
                f"""
                SELECT id, term, reading, item_type, jlpt_level, meaning_zh,
                       status, proficiency_score, streak, wrong_count, lapse_count
                FROM knowledge_items WHERE id IN ({ph})
                """,
                list(all_item_ids),
            ).fetchall()
            for ir in irows:
                item_map[ir["id"]] = dict(ir)

            ok_rows = conn.execute(
                f"""
                SELECT item_id, MAX(reviewed_at) AS max_ok_at
                FROM review_logs
                WHERE item_id IN ({ph}) AND is_correct = 1 AND rating >= 3
                GROUP BY item_id
                """,
                list(all_item_ids),
            ).fetchall()
            for orow in ok_rows:
                if orow["max_ok_at"]:
                    latest_ok_map[orow["item_id"]] = orow["max_ok_at"]

    all_mistakes: list[dict[str, Any]] = []
    unresolved_count = 0
    resolved_count = 0

    for qd, lids in parsed_rows:
        linked = [item_map[i] for i in lids if i in item_map]
        graded_at = qd.get("graded_at") or ""
        if linked:
            is_resolved = all(
                (li["status"] == "mastered")
                or (latest_ok_map.get(li["id"], "") > graded_at and li["streak"] >= 1)
                for li in linked
            )
        else:
            is_resolved = False

        if is_resolved:
            resolved_count += 1
        else:
            unresolved_count += 1

        qd["linked_items"] = linked
        qd["is_resolved"] = is_resolved
        qd["severity"] = "wrong" if not qd["is_correct"] else "partial"

        if resolved == "unresolved" and is_resolved:
            continue
        if resolved == "resolved" and not is_resolved:
            continue
        all_mistakes.append(qd)

    return {
        "total": len(all_mistakes),
        "unresolved_count": unresolved_count,
        "resolved_count": resolved_count,
        "mistakes": all_mistakes[:limit],
    }


def list_captures(limit: int = 30, db_path: Path | None = None) -> list[dict[str, Any]]:
    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM captures ORDER BY created_at DESC, id DESC LIMIT ?",
            (max(1, min(100, limit)),),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["extracted_item_ids"] = json.loads(d.pop("extracted_item_ids_json", "[]") or "[]")
        d["ingest_receipt"] = json.loads(d.pop("ingest_receipt_json", "{}") or "{}")
        out.append(d)
    return out


def get_learning_dashboard(db_path: Path | None = None) -> dict[str, Any]:
    now = utc_now_iso()
    today_prefix = now[:10]
    cfg = get_mastery_settings(db_path)

    with db_session(db_path) as conn:
        total_items = conn.execute("SELECT COUNT(*) FROM knowledge_items").fetchone()[0]
        status_rows = conn.execute(
            "SELECT status, COUNT(*) as cnt FROM knowledge_items GROUP BY status"
        ).fetchall()
        status_counts = {r["status"]: r["cnt"] for r in status_rows}

        type_rows = conn.execute(
            """
            SELECT item_type,
                   COUNT(*) as total,
                   SUM(CASE WHEN status != 'unseen' THEN 1 ELSE 0 END) as active,
                   SUM(CASE WHEN status = 'mastered' THEN 1 ELSE 0 END) as mastered
            FROM knowledge_items
            GROUP BY item_type
            ORDER BY active DESC, total DESC
            """
        ).fetchall()

        level_rows = conn.execute(
            """
            SELECT CASE WHEN jlpt_level = '' THEN 'CUSTOM' ELSE jlpt_level END as lvl,
                   COUNT(*) as total,
                   SUM(CASE WHEN status != 'unseen' THEN 1 ELSE 0 END) as active,
                   SUM(CASE WHEN status = 'mastered' THEN 1 ELSE 0 END) as mastered,
                   SUM(CASE WHEN status IN ('inbox', 'learning', 'reviewing', 'familiar') THEN 1 ELSE 0 END) as in_progress
            FROM knowledge_items
            GROUP BY lvl
            """
        ).fetchall()
        level_order = {"N5": 1, "N4": 2, "N3": 3, "N2": 4, "N1": 5, "CUSTOM": 6}
        level_breakdown = sorted([dict(r) for r in level_rows], key=lambda x: level_order.get(x["lvl"], 99))

        due_today = conn.execute(
            """
            SELECT COUNT(*) FROM knowledge_items
            WHERE status IN ('inbox', 'learning', 'reviewing', 'familiar')
              AND (next_review_at IS NULL OR next_review_at <= ?)
            """,
            (now,),
        ).fetchone()[0]

        reviews_today = conn.execute(
            "SELECT COUNT(*) FROM review_logs WHERE reviewed_at LIKE ?",
            (f"{today_prefix}%",),
        ).fetchone()[0]

        weak_rows = conn.execute(
            """
            SELECT * FROM knowledge_items
            WHERE status IN ('learning', 'reviewing', 'inbox')
            ORDER BY lapse_count DESC, wrong_count DESC, proficiency_score ASC, encounter_count DESC
            LIMIT 12
            """
        ).fetchall()

        recent_grad = conn.execute(
            """
            SELECT * FROM knowledge_items
            WHERE status = 'mastered' AND mastered_at IS NOT NULL
            ORDER BY mastered_at DESC
            LIMIT 10
            """
        ).fetchall()

        recent_exams = conn.execute(
            "SELECT id, title, source_ai, mode, status, total_questions, correct_questions, score_percent, created_at FROM exams ORDER BY created_at DESC LIMIT 8"
        ).fetchall()

        pending_exams = conn.execute(
            "SELECT COUNT(*) FROM exams WHERE status IN ('open', 'submitted_pending_ai')"
        ).fetchone()[0]

        captures_count = conn.execute("SELECT COUNT(*) FROM captures").fetchone()[0]

        recent_lessons = conn.execute(
            """
            SELECT id, title, jlpt_level, focus, topic, source_ai, status,
                   item_ids_json, summary, created_at, completed_at
            FROM lessons
            ORDER BY created_at DESC, id DESC
            LIMIT 8
            """
        ).fetchall()
        lessons_completed = conn.execute(
            "SELECT COUNT(*) FROM lessons WHERE status = 'completed'"
        ).fetchone()[0]

    mistake_summary = list_mistakes(resolved="all", limit=1, db_path=db_path)

    active_total = total_items - status_counts.get("unseen", 0)
    mastered_total = status_counts.get("mastered", 0)

    serialized_lessons = []
    for lr in recent_lessons:
        ld = dict(lr)
        ld["item_ids"] = json.loads(ld.pop("item_ids_json", "[]") or "[]")
        ld["item_count"] = len(ld["item_ids"])
        serialized_lessons.append(ld)

    return {
        "totals": {
            "all_knowledge": total_items,
            "active_learning_pool": active_total,
            "mastered": mastered_total,
            "in_progress": active_total - mastered_total,
            "inbox": status_counts.get("inbox", 0),
            "due_today": due_today,
            "reviews_today": reviews_today,
            "pending_exams": pending_exams,
            "captures_total": captures_count,
            "unresolved_mistakes": mistake_summary["unresolved_count"],
            "lessons_completed": lessons_completed,
        },
        "status_counts": status_counts,
        "level_breakdown": level_breakdown,
        "type_breakdown": [dict(r) for r in type_rows],
        "weak_items": [serialize_item(r) for r in weak_rows],
        "recently_graduated": [serialize_item(r) for r in recent_grad],
        "recent_exams": [dict(r) for r in recent_exams],
        "recent_lessons": serialized_lessons,
        "mastery_settings": cfg,
    }


def _freq_rank(item: dict[str, Any]) -> int:
    extra = item.get("extra") or {}
    tier = str(extra.get("frequency_tier") or "")
    tags_str = " ".join(str(t) for t in (item.get("tags") or []))
    text = f"{tier} {tags_str}"
    if "高频" in text:
        return 0
    if "中频" in text:
        return 1
    if "低频" in text:
        return 2
    return 3


def _grammar_theme(item: dict[str, Any]) -> str:
    extra = item.get("extra") or {}
    gt = str(extra.get("grammar_type") or "").strip()
    if gt:
        return gt
    for t in (item.get("tags") or []):
        ts = str(t).strip()
        if ts and ts not in ("N5", "N4", "N3", "N2", "N1", "CUSTOM", "JLPT", "语法"):
            return ts
    return "核心句型"


def _matches_topic(item: dict[str, Any], topic_q: str) -> bool:
    if not topic_q:
        return False
    q = topic_q.lower()
    extra_s = json.dumps(item.get("extra") or {}, ensure_ascii=False).lower()
    tags_s = " ".join(str(t) for t in (item.get("tags") or [])).lower()
    hay = " ".join(
        [
            str(item.get("term") or "").lower(),
            str(item.get("reading") or "").lower(),
            str(item.get("meaning_zh") or "").lower(),
            str(item.get("explanation") or "").lower(),
            tags_s,
            extra_s,
        ]
    )
    return q in hay


def plan_ai_lesson(
    payload: LessonPlanRequest,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """
    Build a structured AI-guided new lesson from unseen JLPT N5-N1 knowledge items:
    - Prioritizes high-frequency unseen vocab & verbs (高频 > 中频 > 低频)
    - Groups unseen grammar by thematic grammar_type for side-by-side nuance contrast
    - Optionally attaches 2-3 existing active items as a spiral review bridge for contextual dialogues
    """
    jlpt_levels_order = ["N5", "N4", "N3", "N2", "N1"]
    req_level = (payload.jlpt_level or "auto").strip().upper()
    topic_q = normalize_text(payload.topic or "")

    with db_session(db_path) as conn:
        # Build N5-N1 roadmap
        rm_rows = conn.execute(
            """
            SELECT jlpt_level,
                   COUNT(*) AS total,
                   SUM(CASE WHEN status = 'unseen' THEN 1 ELSE 0 END) AS unseen,
                   SUM(CASE WHEN status != 'unseen' THEN 1 ELSE 0 END) AS active,
                   SUM(CASE WHEN status = 'mastered' THEN 1 ELSE 0 END) AS mastered
            FROM knowledge_items
            WHERE jlpt_level IN ('N5','N4','N3','N2','N1')
            GROUP BY jlpt_level
            """
        ).fetchall()
        rm_map = {r["jlpt_level"]: dict(r) for r in rm_rows}
        roadmap = [
            rm_map.get(lvl, {"jlpt_level": lvl, "total": 0, "unseen": 0, "active": 0, "mastered": 0})
            for lvl in jlpt_levels_order
        ]

        # Auto-pick target level: choose the level with highest active engagement that still has unseen items
        if req_level not in jlpt_levels_order:
            candidates_lv = [r for r in roadmap if r["unseen"] > 0]
            if candidates_lv:
                chosen = max(candidates_lv, key=lambda r: (r["active"], -jlpt_levels_order.index(r["jlpt_level"])))
                target_level = chosen["jlpt_level"]
            else:
                target_level = "N3"
        else:
            target_level = req_level

        # Avoid repeating items already sitting in recent unfinished lessons
        ip_rows = conn.execute(
            "SELECT id, title, jlpt_level, item_ids_json, created_at FROM lessons WHERE status = 'in_progress' ORDER BY id DESC LIMIT 5"
        ).fetchall()
        in_progress_ids: set[int] = set()
        pending_lessons = []
        for ir in ip_rows:
            ids_i = [int(x) for x in json.loads(ir["item_ids_json"] or "[]")]
            in_progress_ids.update(ids_i)
            pending_lessons.append(
                {
                    "id": ir["id"],
                    "title": ir["title"],
                    "jlpt_level": ir["jlpt_level"],
                    "item_count": len(ids_i),
                    "created_at": ir["created_at"],
                }
            )

        # 1. Fetch unseen grammar for target_level
        g_rows = conn.execute(
            """
            SELECT * FROM knowledge_items
            WHERE status = 'unseen' AND jlpt_level = ? AND item_type = 'grammar'
            ORDER BY id ASC
            """,
            (target_level,),
        ).fetchall()
        all_unseen_grammar = [serialize_item(r) for r in g_rows]

        # Compute remaining grammar themes menu for syllabus navigation
        theme_buckets: dict[str, list[dict[str, Any]]] = {}
        for g in all_unseen_grammar:
            th = _grammar_theme(g)
            theme_buckets.setdefault(th, []).append(g)

        available_grammar_themes = [
            {"theme": th, "remaining": len(items)}
            for th, items in theme_buckets.items()
        ][:15]

        # Select grammar items (exclude in_progress first, fallback if needed)
        selected_grammar: list[dict[str, Any]] = []
        chosen_theme = ""
        if payload.grammar_count > 0 and all_unseen_grammar:
            fresh_g = [g for g in all_unseen_grammar if g["id"] not in in_progress_ids] or all_unseen_grammar
            if topic_q:
                matched_g = [g for g in fresh_g if _matches_topic(g, topic_q)]
                selected_grammar.extend(matched_g[: payload.grammar_count])
                if selected_grammar:
                    chosen_theme = _grammar_theme(selected_grammar[0])
            if len(selected_grammar) < payload.grammar_count:
                taken_ids = {x["id"] for x in selected_grammar}
                # Group fresh grammar by theme preserving textbook id order
                fresh_buckets: list[tuple[str, list[dict[str, Any]]]] = []
                bmap: dict[str, list[dict[str, Any]]] = {}
                for g in fresh_g:
                    if g["id"] in taken_ids:
                        continue
                    th = _grammar_theme(g)
                    if th not in bmap:
                        bmap[th] = []
                        fresh_buckets.append((th, bmap[th]))
                    bmap[th].append(g)
                for th, items in fresh_buckets:
                    if not chosen_theme:
                        chosen_theme = th
                    for g in items:
                        if len(selected_grammar) >= payload.grammar_count:
                            break
                        selected_grammar.append(g)
                    if len(selected_grammar) >= payload.grammar_count:
                        break

        # 2. Fetch unseen vocab & verbs for target_level, ranked by frequency_tier (高频 > 中频 > 低频)
        vv_rows = conn.execute(
            """
            SELECT * FROM knowledge_items
            WHERE status = 'unseen' AND jlpt_level = ? AND item_type IN ('vocab', 'verb')
            ORDER BY id ASC
            """,
            (target_level,),
        ).fetchall()
        all_unseen_vv = [serialize_item(r) for r in vv_rows]
        fresh_vv = [x for x in all_unseen_vv if x["id"] not in in_progress_ids] or all_unseen_vv

        def _vv_sort_key(x: dict[str, Any]) -> tuple[int, int, int, int]:
            topic_miss = 0 if (topic_q and _matches_topic(x, topic_q)) else 1
            fr = _freq_rank(x)
            no_expl = 0 if (x.get("explanation") or "").strip() else 1
            return (topic_miss, fr, no_expl, int(x["id"]))

        unseen_verbs = sorted([x for x in fresh_vv if x["item_type"] == "verb"], key=_vv_sort_key)
        unseen_vocabs = sorted([x for x in fresh_vv if x["item_type"] == "vocab"], key=_vv_sort_key)

        selected_vv: list[dict[str, Any]] = []
        v_need = int(payload.vocab_count)
        if v_need > 0:
            if payload.focus == "verb_focus":
                picked_verbs = unseen_verbs[:v_need]
                selected_vv = list(picked_verbs)
            elif payload.focus == "vocab_focus":
                picked_vocabs = unseen_vocabs[:v_need]
                selected_vv = list(picked_vocabs)
            else:
                # Balanced mix (~40% verb / ~60% vocab), while never letting 低频 jump ahead of 高频/中频
                verb_target = max(1, round(v_need * 0.4)) if v_need >= 2 else 0
                vocab_target = max(0, v_need - verb_target)
                hi_mid_verbs = [x for x in unseen_verbs if _freq_rank(x) <= 1]
                hi_mid_vocabs = [x for x in unseen_vocabs if _freq_rank(x) <= 1]
                selected_vv = hi_mid_verbs[:verb_target] + hi_mid_vocabs[:vocab_target]

            # Backfill any remaining slots strictly by overall priority (topic -> 高频 -> 中频 -> 低频)
            if len(selected_vv) < v_need:
                picked_ids = {x["id"] for x in selected_vv}
                for cand in sorted(fresh_vv, key=_vv_sort_key):
                    if cand["id"] not in picked_ids:
                        selected_vv.append(cand)
                        picked_ids.add(cand["id"])
                    if len(selected_vv) >= v_need:
                        break

        new_items = selected_grammar + selected_vv
        new_item_ids = [int(x["id"]) for x in new_items]

        # 3. Spiral review bridge: 2-3 existing active items from same level (or any active) to weave into dialogue
        bridge_items: list[dict[str, Any]] = []
        if payload.include_review_bridge:
            now_iso = utc_now_iso()
            b_rows = conn.execute(
                """
                SELECT * FROM knowledge_items
                WHERE status IN ('learning', 'reviewing', 'inbox')
                  AND item_type IN ('vocab', 'verb', 'grammar', 'expression')
                ORDER BY
                    CASE WHEN jlpt_level = ? THEN 0 ELSE 1 END,
                    CASE WHEN next_review_at IS NULL OR next_review_at <= ? THEN 0 ELSE 1 END,
                    lapse_count DESC, wrong_count DESC, proficiency_score ASC
                LIMIT 3
                """,
                (target_level, now_iso),
            ).fetchall()
            bridge_items = [serialize_item(r) for r in b_rows]

        bridge_ids = [int(x["id"]) for x in bridge_items]

        # Build lesson title & persist lesson record
        lesson_no = int(conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0]) + 1
        theme_label = topic_q or chosen_theme or ("动词专项" if payload.focus == "verb_focus" else "高频精讲")
        title = f"Lesson #{lesson_no} · {target_level} {theme_label}"
        now_iso = utc_now_iso()

        cur = conn.execute(
            """
            INSERT INTO lessons (
                title, jlpt_level, focus, topic, source_ai, status,
                item_ids_json, bridge_item_ids_json, created_at
            ) VALUES (?, ?, ?, ?, ?, 'in_progress', ?, ?, ?)
            """,
            (
                title,
                target_level,
                payload.focus,
                theme_label,
                normalize_text(payload.source_ai) or "external_ai",
                json.dumps(new_item_ids),
                json.dumps(bridge_ids),
                now_iso,
            ),
        )
        lesson_id = int(cur.lastrowid)

    return {
        "lesson_id": lesson_id,
        "title": title,
        "jlpt_level": target_level,
        "focus": payload.focus,
        "topic": theme_label,
        "status": "in_progress",
        "new_items_count": len(new_items),
        "new_items": new_items,
        "bridge_review_items": bridge_items,
        "available_grammar_themes": available_grammar_themes,
        "level_roadmap": roadmap,
        "pending_in_progress_lessons": pending_lessons,
        "teaching_guide": (
            "建议按 4 步开展本节 AI 私教领学："
            "① 先展示本课目标清单，按「语法对比精讲 → 动词(自他/五段一段/搭配) → 高频词汇(读音/声调/例句)」分块讲解，并询问哪些用户已经熟悉；"
            "② 把本课新词新语法与 bridge_review_items 里的旧词自然串成一段地道日语情景短文或职场/生活对话（附中文翻译）；"
            "③ 出 2~3 道轻量的随堂口头造句/选词互动小练，确认用户真正消化；"
            "④ 学完后调用 tool_complete_ai_lesson(lesson_id=...) 逐项回写掌握结果（learned / struggled / already_known / already_mastered / skip）并保存情景短文，让新学知识点自动进入次日 FSRS 巩固队列。"
        ),
    }


def complete_ai_lesson(
    lesson_id: int,
    payload: LessonCompleteRequest,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """Complete an AI-guided lesson and activate/schedule learned items into FSRS review queue."""
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.replace(microsecond=0).isoformat()
    cfg = get_mastery_settings(db_path)

    with db_session(db_path) as conn:
        lrow = conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
        if not lrow:
            return None
        lesson_item_ids: list[int] = [int(x) for x in json.loads(lrow["item_ids_json"] or "[]")]

        outcomes_in: list[LessonItemOutcome] = list(payload.item_outcomes or [])
        if not outcomes_in:
            outcomes_in = [LessonItemOutcome(item_id=iid, outcome="learned") for iid in lesson_item_ids]

        receipt: dict[str, list[dict[str, Any]]] = {
            "entered_learning": [],
            "flagged_struggled": [],
            "marked_familiar": [],
            "marked_mastered": [],
            "skipped": [],
        }
        recorded_outcomes: list[dict[str, Any]] = []

        for oc in outcomes_in:
            irow = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (oc.item_id,)).fetchone()
            if not irow:
                continue
            item = dict(irow)
            label = f"{item['term']}（{item['reading']}）" if item["reading"] and item["reading"] != item["term"] else item["term"]

            # Merge optional note & extra examples produced during teaching
            new_note = item["personal_note"]
            if oc.personal_note.strip():
                new_note = f"{new_note}\n{oc.personal_note.strip()}".strip() if new_note else oc.personal_note.strip()
            new_examples_json = (
                _merge_examples(item["examples_json"], oc.extra_examples)
                if oc.extra_examples
                else item["examples_json"]
            )

            if oc.outcome == "skip":
                receipt["skipped"].append({"item_id": oc.item_id, "label": label})
                recorded_outcomes.append({"item_id": oc.item_id, "outcome": "skip"})
                continue

            if oc.outcome == "already_mastered":
                prev_status = item["status"]
                prev_stab = float(item["fsrs_stability"] or 0.0)
                prev_prof = float(item["proficiency_score"] or 0.0)
                new_stab = max(30.0, prev_stab)
                new_prof = max(92.0, prev_prof)
                next_rev = (now_dt + timedelta(days=30)).replace(microsecond=0).isoformat()
                mastered_at = item["mastered_at"] or now_iso
                conn.execute(
                    """
                    UPDATE knowledge_items SET
                        status = 'mastered', proficiency_score = ?, fsrs_stability = ?,
                        fsrs_state = 2, last_reviewed_at = ?, next_review_at = ?,
                        mastered_at = ?, personal_note = ?, examples_json = ?,
                        encounter_count = encounter_count + 1, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_prof, new_stab, now_iso, next_rev, mastered_at, new_note, new_examples_json, now_iso, oc.item_id),
                )
                conn.execute(
                    """
                    INSERT INTO review_logs (
                        item_id, source, rating, is_correct, recall_depth,
                        prev_status, new_status, prev_stability, new_stability,
                        prev_proficiency, new_proficiency, note, reviewed_at
                    ) VALUES (?, 'lesson', 4, 1, 'production', ?, 'mastered', ?, ?, ?, ?, ?, ?)
                    """,
                    (oc.item_id, prev_status, prev_stab, new_stab, prev_prof, new_prof, f"Lesson #{lesson_id} 已滚瓜烂熟跳过", now_iso),
                )
                receipt["marked_mastered"].append({"item_id": oc.item_id, "label": label, "next_review_at": next_rev})
                recorded_outcomes.append({"item_id": oc.item_id, "outcome": "already_mastered"})
                continue

            # learned / struggled / already_known -> run FSRS engine
            if oc.outcome == "struggled":
                rating = 1
                depth = "recognition"
            elif oc.outcome == "already_known":
                rating = 4
                depth = "production"
            else:
                rating = 3
                depth = "recognition"

            res = apply_review(item, rating=rating, recall_depth=depth, now=now_dt, settings=cfg)
            final_status = res.new_status
            final_next_review = res.next_review_at

            if oc.outcome == "learned":
                # Brand-new lesson items should surface in tomorrow's exam (~24h) for Ebbinghaus Day-1 consolidation
                if item["status"] in ("unseen", "inbox"):
                    final_status = "learning"
                    final_next_review = (now_dt + timedelta(days=1)).replace(microsecond=0).isoformat()
            elif oc.outcome == "already_known":
                if final_status not in ("familiar", "mastered"):
                    final_status = "familiar"
                    final_next_review = (now_dt + timedelta(days=7)).replace(microsecond=0).isoformat()

            conn.execute(
                """
                UPDATE knowledge_items SET
                    status = ?, proficiency_score = ?, fsrs_stability = ?, fsrs_difficulty = ?,
                    fsrs_state = ?, review_count = ?, correct_count = ?, wrong_count = ?,
                    lapse_count = ?, streak = ?, active_recall_correct = ?,
                    distinct_correct_days = ?, correct_dates_json = ?,
                    last_reviewed_at = ?, next_review_at = ?, mastered_at = ?,
                    personal_note = ?, examples_json = ?,
                    encounter_count = encounter_count + 1, updated_at = ?
                WHERE id = ?
                """,
                (
                    final_status,
                    res.new_proficiency,
                    res.new_stability,
                    res.new_difficulty,
                    res.new_fsrs_state,
                    res.review_count,
                    res.correct_count,
                    res.wrong_count,
                    res.lapse_count,
                    res.streak,
                    res.active_recall_correct,
                    res.distinct_correct_days,
                    json.dumps(res.correct_dates),
                    now_iso,
                    final_next_review,
                    res.mastered_at,
                    new_note,
                    new_examples_json,
                    now_iso,
                    oc.item_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO review_logs (
                    item_id, source, rating, is_correct, recall_depth,
                    prev_status, new_status, prev_stability, new_stability,
                    prev_proficiency, new_proficiency, note, reviewed_at
                ) VALUES (?, 'lesson', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    oc.item_id,
                    rating,
                    1 if rating >= 2 else 0,
                    depth,
                    res.prev_status,
                    final_status,
                    res.prev_stability,
                    res.new_stability,
                    res.prev_proficiency,
                    res.new_proficiency,
                    f"Lesson #{lesson_id} ({oc.outcome})",
                    now_iso,
                ),
            )

            entry = {
                "item_id": oc.item_id,
                "label": label,
                "from": res.prev_status,
                "to": final_status,
                "next_review_at": final_next_review,
            }
            if oc.outcome == "struggled":
                receipt["flagged_struggled"].append(entry)
            elif oc.outcome == "already_known":
                receipt["marked_familiar"].append(entry)
            else:
                receipt["entered_learning"].append(entry)
            recorded_outcomes.append({"item_id": oc.item_id, "outcome": oc.outcome, "status": final_status})

        conn.execute(
            """
            UPDATE lessons SET
                status = 'completed',
                outcomes_json = ?,
                summary = CASE WHEN ? != '' THEN ? ELSE summary END,
                dialogue_ja = CASE WHEN ? != '' THEN ? ELSE dialogue_ja END,
                source_ai = CASE WHEN ? != '' THEN ? ELSE source_ai END,
                completed_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(recorded_outcomes, ensure_ascii=False),
                payload.summary.strip(),
                payload.summary.strip(),
                payload.dialogue_ja.strip(),
                payload.dialogue_ja.strip(),
                payload.source_ai.strip(),
                payload.source_ai.strip(),
                now_iso,
                lesson_id,
            ),
        )

    return {
        "lesson_id": lesson_id,
        "title": lrow["title"],
        "jlpt_level": lrow["jlpt_level"],
        "status": "completed",
        "completed_at": now_iso,
        "receipt": receipt,
    }


def list_lessons(limit: int = 20, db_path: Path | None = None) -> list[dict[str, Any]]:
    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM lessons ORDER BY created_at DESC, id DESC LIMIT ?",
            (max(1, min(100, int(limit))),),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["item_ids"] = json.loads(d.pop("item_ids_json", "[]") or "[]")
        d["bridge_item_ids"] = json.loads(d.pop("bridge_item_ids_json", "[]") or "[]")
        d["outcomes"] = json.loads(d.pop("outcomes_json", "[]") or "[]")
        d["item_count"] = len(d["item_ids"])
        out.append(d)
    return out


def get_lesson_detail(lesson_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        item_ids = [int(x) for x in json.loads(d.pop("item_ids_json", "[]") or "[]")]
        bridge_ids = [int(x) for x in json.loads(d.pop("bridge_item_ids_json", "[]") or "[]")]
        d["outcomes"] = json.loads(d.pop("outcomes_json", "[]") or "[]")
        d["item_ids"] = item_ids
        d["bridge_item_ids"] = bridge_ids

        def _fetch_items(ids: list[int]) -> list[dict[str, Any]]:
            if not ids:
                return []
            ph = ",".join(["?"] * len(ids))
            rows = conn.execute(f"SELECT * FROM knowledge_items WHERE id IN ({ph})", ids).fetchall()
            imap = {r["id"]: serialize_item(r) for r in rows}
            return [imap[i] for i in ids if i in imap]

        d["items"] = _fetch_items(item_ids)
        d["bridge_items"] = _fetch_items(bridge_ids)
    return d
