from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

from app.config import EXTRA_DOC_PATH, PERSONAL_SEED_PATH, SEED_SOURCES_DIR
from app.db import db_session, init_db, utc_now_iso
from app.seed.reference_tables import KEIGO_TABLE, KINSHIP_TABLE
from app.service import (
    make_canonical_key,
    normalize_text,
)

HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_html(s: str) -> str:
    return normalize_text(HTML_TAG_RE.sub("", s or ""))


def _parse_eggrolls_level(deck: str) -> tuple[str, str]:
    m = re.search(r"(N[1-5])", deck or "")
    lvl = m.group(1) if m else ""
    tier = ""
    for label in ("高频", "中频", "低频"):
        if label in (deck or ""):
            tier = label
            break
    return lvl, tier


def _detect_verb_meta(pos: str) -> tuple[bool, str, str]:
    p = pos or ""
    is_verb = any(tok in p for tok in ("动", "動", "五段", "一段", "サ変", "カ変", "自五", "他五", "自一", "他一"))
    if not is_verb:
        return False, "", ""
    vgroup = ""
    if "五" in p or "动1" in p or "動1" in p:
        vgroup = "五段"
    elif "一" in p or "动2" in p or "動2" in p:
        vgroup = "一段"
    elif "サ" in p or "动3" in p or "動3" in p:
        vgroup = "サ变"
    elif "カ" in p:
        vgroup = "カ变"

    trans = ""
    if "自" in p and "他" in p:
        trans = "自他"
    elif "自" in p:
        trans = "自"
    elif "他" in p:
        trans = "他"
    return True, vgroup, trans


def _seed_jlpt_vocab(conn: Any, now: str) -> int:
    tsv_path = SEED_SOURCES_DIR / "jlpt_vocab_eggrolls.tsv"
    if not tsv_path.exists():
        return 0

    inserted = 0
    seen_keys: set[str] = {
        r[0] for r in conn.execute("SELECT canonical_key FROM knowledge_items").fetchall()
    }
    batch: list[tuple[Any, ...]] = []

    with tsv_path.open("r", encoding="utf-8") as f:
        for line in f:
            if not line or line.startswith("#"):
                continue
            cols = line.rstrip("\r\n").split("\t")
            if len(cols) < 15:
                continue
            deck = cols[1]
            term = _clean_html(cols[3])
            pitch = _clean_html(cols[4])
            pos = _clean_html(cols[5])
            reading = _clean_html(cols[6]) or term
            meaning_zh = _clean_html(cols[7])
            vocab_plus = _clean_html(cols[9]) if len(cols) > 9 else ""
            if not term:
                continue

            jlpt_level, freq_tier = _parse_eggrolls_level(deck)
            is_verb, vgroup, trans = _detect_verb_meta(pos)
            item_type = "verb" if is_verb else "vocab"
            ck = make_canonical_key(item_type, term, reading)
            if ck in seen_keys:
                continue
            seen_keys.add(ck)

            examples = []
            # Up to 4 example sentences in columns (12..14), (18..20), (24..26), (30..32)
            for base_idx in (12, 18, 24, 30):
                if len(cols) > base_idx + 2:
                    s_ja = _clean_html(cols[base_idx])
                    s_furi = _clean_html(cols[base_idx + 1])
                    s_zh = _clean_html(cols[base_idx + 2])
                    if s_ja:
                        examples.append({"ja": s_ja, "furigana": s_furi, "zh": s_zh, "source": "JLPT10k"})

            tags = [t for t in [jlpt_level, f"{jlpt_level}{freq_tier}" if freq_tier else ""] if t]
            extra: dict[str, Any] = {}
            if pitch:
                extra["pitch_accent"] = pitch
            if freq_tier:
                extra["frequency_tier"] = freq_tier
            if vgroup:
                extra["verb_group"] = vgroup
            if trans:
                extra["transitivity"] = trans

            batch.append(
                (
                    item_type,
                    ck,
                    term,
                    reading,
                    jlpt_level,
                    pos,
                    meaning_zh,
                    "",
                    vocab_plus,
                    json.dumps(examples, ensure_ascii=False),
                    json.dumps(tags, ensure_ascii=False),
                    json.dumps(extra, ensure_ascii=False),
                    "seed_vocab",
                    "",
                    "unseen",
                    0.0,
                    0.0,
                    now,
                    now,
                )
            )
            if len(batch) >= 1000:
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO knowledge_items (
                        item_type, canonical_key, term, reading, jlpt_level, pos,
                        meaning_zh, meaning_en, explanation, examples_json, tags_json, extra_json,
                        source, personal_note, status, proficiency_score, fsrs_stability,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    batch,
                )
                inserted += len(batch)
                batch.clear()

    if batch:
        conn.executemany(
            """
            INSERT OR IGNORE INTO knowledge_items (
                item_type, canonical_key, term, reading, jlpt_level, pos,
                meaning_zh, meaning_en, explanation, examples_json, tags_json, extra_json,
                source, personal_note, status, proficiency_score, fsrs_stability,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            batch,
        )
        inserted += len(batch)
    return inserted


def _seed_jlpt_grammar(conn: Any, now: str) -> int:
    json_path = SEED_SOURCES_DIR / "jlpt_grammar.json"
    if not json_path.exists():
        return 0

    data = json.loads(json_path.read_text(encoding="utf-8"))
    seen_keys: set[str] = {
        r[0] for r in conn.execute("SELECT canonical_key FROM knowledge_items WHERE item_type = 'grammar'").fetchall()
    }
    seen_title_lvl: set[tuple[str, str]] = {
        (r[0], r[1])
        for r in conn.execute("SELECT term, jlpt_level FROM knowledge_items WHERE item_type = 'grammar'").fetchall()
    }
    batch: list[tuple[Any, ...]] = []
    inserted = 0

    for g in data:
        title = normalize_text(str(g.get("title") or ""))
        if not title:
            continue
        lvl = normalize_text(str(g.get("jlptLevel") or "")).upper()
        if (title, lvl) in seen_title_lvl:
            continue
        ck = make_canonical_key("grammar", title)
        if ck in seen_keys:
            ck = f"{ck}:{lvl.lower()}"
        if ck in seen_keys:
            continue
        seen_keys.add(ck)
        seen_title_lvl.add((title, lvl))

        meaning_zh = normalize_text(str(g.get("meaningCn") or ""))
        meaning_en = normalize_text(str(g.get("meaningEn") or ""))
        structure = normalize_text(str(g.get("structure") or ""))
        explanation = str(g.get("explanation") or "").strip()
        usage_note = str(g.get("usageNote") or "").strip()
        common_mistake = str(g.get("commonMistake") or "").strip()
        memory_tip = str(g.get("memoryTip") or "").strip()
        similar = g.get("similarGrammar") or []

        examples = []
        ex_ja = str(g.get("exampleJp") or "").strip()
        ex_zh = str(g.get("exampleCn") or "").strip()
        if ex_ja:
            examples.append({"ja": ex_ja, "furigana": str(g.get("furigana") or ""), "zh": ex_zh, "source": "JLPT Grammar"})

        tags = [t for t in ([lvl] + list(g.get("tags") or [])) if normalize_text(str(t))]
        extra = {
            "structure": structure,
            "usage_note": usage_note,
            "common_mistake": common_mistake,
            "memory_tip": memory_tip,
            "similar_grammar": similar,
            "grammar_type": str(g.get("grammarType") or ""),
        }

        batch.append(
            (
                "grammar",
                ck,
                title,
                "",
                lvl,
                str(g.get("grammarType") or "语法"),
                meaning_zh,
                meaning_en,
                explanation,
                json.dumps(examples, ensure_ascii=False),
                json.dumps(tags, ensure_ascii=False),
                json.dumps(extra, ensure_ascii=False),
                "seed_grammar",
                "",
                "unseen",
                0.0,
                0.0,
                now,
                now,
            )
        )

    if batch:
        conn.executemany(
            """
            INSERT OR IGNORE INTO knowledge_items (
                item_type, canonical_key, term, reading, jlpt_level, pos,
                meaning_zh, meaning_en, explanation, examples_json, tags_json, extra_json,
                source, personal_note, status, proficiency_score, fsrs_stability,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            batch,
        )
        inserted = len(batch)
    return inserted


def _upsert_personal_item(
    conn: Any,
    *,
    item_type: str,
    term: str,
    reading: str,
    jlpt_level: str,
    pos: str,
    meaning_zh: str,
    explanation: str,
    example_ja: str,
    tags: list[str],
    extra: dict[str, Any],
    personal_note: str,
    target_status: str,
    source: str,
    now: str,
) -> str:
    term_n = normalize_text(term)
    read_n = normalize_text(reading)
    ck = make_canonical_key(item_type, term_n, read_n)

    row = conn.execute("SELECT * FROM knowledge_items WHERE canonical_key = ?", (ck,)).fetchone()
    if not row and item_type in ("vocab", "verb"):
        other = "verb" if item_type == "vocab" else "vocab"
        row = conn.execute(
            "SELECT * FROM knowledge_items WHERE canonical_key = ?",
            (make_canonical_key(other, term_n, read_n),),
        ).fetchone()
    if not row and item_type in ("vocab", "verb") and read_n:
        row = conn.execute(
            "SELECT * FROM knowledge_items WHERE item_type IN ('vocab', 'verb') AND term = ? AND reading = ? LIMIT 1",
            (term_n, read_n),
        ).fetchone()
    if not row and item_type in ("vocab", "verb") and not read_n:
        row = conn.execute(
            "SELECT * FROM knowledge_items WHERE item_type IN ('vocab', 'verb') AND term = ? LIMIT 1",
            (term_n,),
        ).fetchone()

    new_examples = [{"ja": example_ja, "furigana": "", "zh": "", "source": source}] if example_ja else []

    if row:
        d = dict(row)
        merged_type = "verb" if (item_type == "verb" or d["item_type"] == "verb") else d["item_type"]
        # Preserve seed dictionary richness while merging user's meaning/examples/notes
        m_zh = d["meaning_zh"] or meaning_zh
        if meaning_zh and d["meaning_zh"] and meaning_zh not in d["meaning_zh"] and len(d["meaning_zh"]) < 50:
            m_zh = f"{d['meaning_zh']}（个人注：{meaning_zh}）"

        cur_ex = json.loads(d["examples_json"] or "[]")
        ex_seen = {normalize_text(x.get("ja", "")) for x in cur_ex if isinstance(x, dict)}
        for ex in new_examples:
            if normalize_text(ex["ja"]) not in ex_seen:
                cur_ex.insert(0, ex)
                ex_seen.add(normalize_text(ex["ja"]))

        cur_tags = json.loads(d["tags_json"] or "[]")
        for t in tags:
            if t and t not in cur_tags:
                cur_tags.append(t)

        cur_extra = json.loads(d["extra_json"] or "{}")
        for k, v in extra.items():
            if v not in (None, "", [], {}):
                cur_extra[k] = v

        cur_note = d["personal_note"]
        if personal_note and personal_note not in cur_note:
            cur_note = f"{cur_note}；{personal_note}".strip("；")

        cur_expl = d["explanation"]
        if explanation and explanation not in cur_expl:
            cur_expl = f"{cur_expl}\n{explanation}".strip()

        # Status upgrade precedence: mastered > learning/reviewing > inbox > unseen
        rank = {"unseen": 0, "inbox": 1, "learning": 2, "reviewing": 3, "familiar": 4, "mastered": 5}
        final_status = target_status if rank.get(target_status, 0) >= rank.get(d["status"], 0) else d["status"]
        stab = float(d["fsrs_stability"] or 0.0)
        prof = float(d["proficiency_score"] or 0.0)
        mastered_at = d["mastered_at"]
        next_rev = d["next_review_at"]

        if final_status == "mastered":
            stab = max(stab, 30.0)
            prof = max(prof, 90.0)
            mastered_at = mastered_at or now
        elif final_status in ("inbox", "learning"):
            prof = max(prof, 20.0 if final_status == "learning" else 10.0)
            next_rev = next_rev or now

        conn.execute(
            """
            UPDATE knowledge_items
            SET item_type = ?, reading = ?, jlpt_level = ?, pos = ?,
                meaning_zh = ?, explanation = ?, examples_json = ?, tags_json = ?,
                extra_json = ?, personal_note = ?, status = ?, proficiency_score = ?,
                fsrs_stability = ?, mastered_at = ?, next_review_at = ?,
                encounter_count = encounter_count + 1, updated_at = ?
            WHERE id = ?
            """,
            (
                merged_type,
                d["reading"] or read_n,
                d["jlpt_level"] or jlpt_level,
                d["pos"] or pos,
                m_zh,
                cur_expl,
                json.dumps(cur_ex, ensure_ascii=False),
                json.dumps(cur_tags, ensure_ascii=False),
                json.dumps(cur_extra, ensure_ascii=False),
                cur_note,
                final_status,
                prof,
                stab,
                mastered_at,
                next_rev,
                now,
                d["id"],
            ),
        )
        return "merged"

    # Insert new personal item
    stab = 30.0 if target_status == "mastered" else 0.0
    prof = 90.0 if target_status == "mastered" else (20.0 if target_status == "learning" else 10.0)
    mastered_at = now if target_status == "mastered" else None
    next_rev = None if target_status == "unseen" else now

    conn.execute(
        """
        INSERT INTO knowledge_items (
            item_type, canonical_key, term, reading, jlpt_level, pos,
            meaning_zh, meaning_en, explanation, examples_json, tags_json, extra_json,
            source, personal_note, status, proficiency_score, fsrs_stability,
            next_review_at, mastered_at, encounter_count, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (
            item_type,
            ck,
            term_n,
            read_n,
            jlpt_level or "CUSTOM",
            pos,
            meaning_zh,
            explanation,
            json.dumps(new_examples, ensure_ascii=False),
            json.dumps([t for t in tags if t], ensure_ascii=False),
            json.dumps(extra, ensure_ascii=False),
            source,
            personal_note,
            target_status,
            prof,
            stab,
            next_rev,
            mastered_at,
            now,
            now,
        ),
    )
    return "inserted"


def _seed_personal_excel(conn: Any, now: str) -> dict[str, int]:
    stats = {"inserted": 0, "merged": 0}
    if not PERSONAL_SEED_PATH.exists():
        return stats
    pdata = json.loads(PERSONAL_SEED_PATH.read_text(encoding="utf-8"))

    def track(res: str) -> None:
        stats[res] = stats.get(res, 0) + 1

    # 1. 词汇
    for term, reading, pos, meaning, mastered, example, note in pdata.get("vocab", []):
        track(
            _upsert_personal_item(
                conn,
                item_type="vocab",
                term=term,
                reading=reading,
                jlpt_level="",
                pos=pos,
                meaning_zh=meaning,
                explanation="",
                example_ja=example,
                tags=["个人表格", "词汇"],
                extra={},
                personal_note=note,
                target_status="mastered" if mastered else "learning",
                source="personal_excel",
                now=now,
            )
        )

    # 2. 动词
    for term, reading, vgroup, trans, meaning, note, example in pdata.get("verbs", []):
        pair = ""
        if "↔" in note:
            pair = note.split("↔", 1)[1].strip()
        track(
            _upsert_personal_item(
                conn,
                item_type="verb",
                term=term,
                reading=reading,
                jlpt_level="",
                pos=f"{vgroup}·{trans}",
                meaning_zh=meaning,
                explanation="",
                example_ja=example,
                tags=["个人表格", "动词", vgroup],
                extra={"verb_group": vgroup, "transitivity": trans, "pair_word": pair},
                personal_note=note,
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 3. 数量关键规则
    for term, reading, explanation, lvl in pdata.get("key_counters", []):
        track(
            _upsert_personal_item(
                conn,
                item_type="counter",
                term=term,
                reading=reading,
                jlpt_level=lvl,
                pos="数量词",
                meaning_zh=explanation[:80],
                explanation=explanation,
                example_ja="",
                tags=["个人表格", "数量"],
                extra={"counter_category": term},
                personal_note="",
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 4. 称谓
    for rel, self_term, self_read, other_term, other_read in KINSHIP_TABLE["rows"]:
        track(
            _upsert_personal_item(
                conn,
                item_type="proper_noun",
                term=f"{self_term} / {other_term}",
                reading=f"{self_read} / {other_read}",
                jlpt_level="N5",
                pos="称谓",
                meaning_zh=f"{rel}（己方：{self_term} ｜ 对方：{other_term}）",
                explanation=f"向他人介绍自己家人用「{self_term}（{self_read}）」，称呼对方家人用「{other_term}（{other_read}）」。",
                example_ja="",
                tags=["个人表格", "称谓"],
                extra={"subtype": "kinship", "self_form": self_term, "other_form": other_term},
                personal_note="",
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 5. 人名
    for term, reading in pdata.get("person_names", []):
        track(
            _upsert_personal_item(
                conn,
                item_type="proper_noun",
                term=term,
                reading=reading,
                jlpt_level="CUSTOM",
                pos="人名",
                meaning_zh=f"日本姓氏：{term}",
                explanation="",
                example_ja="",
                tags=["个人表格", "人名"],
                extra={"subtype": "person_name"},
                personal_note="",
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 6. 身体
    for term, reading, meaning in pdata.get("body_words", []):
        track(
            _upsert_personal_item(
                conn,
                item_type="vocab",
                term=term,
                reading=reading,
                jlpt_level="N5",
                pos="名",
                meaning_zh=meaning,
                explanation="",
                example_ja="",
                tags=["个人表格", "身体"],
                extra={},
                personal_note="",
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 7. 蔬菜水果
    for term, reading, meaning in pdata.get("veg_words", []):
        track(
            _upsert_personal_item(
                conn,
                item_type="vocab",
                term=term,
                reading=reading,
                jlpt_level="N4",
                pos="名",
                meaning_zh=meaning,
                explanation="",
                example_ja="",
                tags=["个人表格", "蔬菜水果"],
                extra={},
                personal_note="",
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 8. 地点
    for term, reading in pdata.get("places", []):
        track(
            _upsert_personal_item(
                conn,
                item_type="proper_noun",
                term=term,
                reading=reading,
                jlpt_level="CUSTOM",
                pos="地名",
                meaning_zh=f"地名：{term}",
                explanation="",
                example_ja="",
                tags=["个人表格", "地点"],
                extra={"subtype": "place_name"},
                personal_note="",
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 9. 奇怪的片假名
    for term, lang, origin, meaning, example in pdata.get("katakana", []):
        track(
            _upsert_personal_item(
                conn,
                item_type="katakana",
                term=term,
                reading=term,
                jlpt_level="N4",
                pos="外来语",
                meaning_zh=meaning,
                explanation=f"词源：{lang}「{origin}」",
                example_ja=example,
                tags=["个人表格", "片假名"],
                extra={"etymology_lang": lang, "origin_word": origin},
                personal_note="",
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 10. 固定短语
    for term, meaning in pdata.get("expressions", []):
        track(
            _upsert_personal_item(
                conn,
                item_type="expression",
                term=term,
                reading=term,
                jlpt_level="N4",
                pos="固定短语",
                meaning_zh=meaning,
                explanation="",
                example_ja="",
                tags=["个人表格", "固定短语"],
                extra={},
                personal_note="",
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 11. 近义词语感
    for grp in pdata.get("nuances", []):
        compared = grp["compared_items"]
        expl_lines = [f"・{c['term']}：{c['nuance']}" for c in compared]  # type: ignore[index]
        track(
            _upsert_personal_item(
                conn,
                item_type="nuance",
                term=str(grp["term"]),
                reading="",
                jlpt_level=str(grp["jlpt_level"]),
                pos="近义辨析",
                meaning_zh=str(grp["meaning_zh"]),
                explanation="\n".join(expl_lines),
                example_ja="",
                tags=["个人表格", "近义词语感"],
                extra={"compared_items": compared},
                personal_note="",
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 12. 敬语
    for meaning, teinei, kenjou, sonkei in KEIGO_TABLE["rows"]:
        track(
            _upsert_personal_item(
                conn,
                item_type="keigo",
                term=f"{teinei}（{meaning}）",
                reading="",
                jlpt_level="N4",
                pos="敬语",
                meaning_zh=f"{meaning}｜自谦：{kenjou}｜尊敬：{sonkei}",
                explanation=f"普通礼貌体：{teinei}\n自谦语（謙譲語）：{kenjou}\n尊敬语（尊敬語）：{sonkei}",
                example_ja="",
                tags=["个人表格", "敬语"],
                extra={"teineigo": teinei, "kenjougo": kenjou, "sonkeigo": sonkei},
                personal_note="",
                target_status="learning",
                source="personal_excel",
                now=now,
            )
        )

    # 13. 中文姓名
    for term, reading, meaning in pdata.get("cn_names", []):
        track(
            _upsert_personal_item(
                conn,
                item_type="proper_noun",
                term=term,
                reading=reading,
                jlpt_level="CUSTOM",
                pos="中文姓名",
                meaning_zh=meaning,
                explanation="",
                example_ja="",
                tags=["个人表格", "中文姓名"],
                extra={"subtype": "cn_name"},
                personal_note="",
                target_status="mastered",
                source="personal_excel",
                now=now,
            )
        )

    return stats


def _seed_n3_course_doc(conn: Any, now: str) -> dict[str, int]:
    stats = {"vocab_merged_or_inserted": 0, "grammar_merged_or_inserted": 0}
    if not EXTRA_DOC_PATH or not EXTRA_DOC_PATH.exists():
        return stats

    text = EXTRA_DOC_PATH.read_text(encoding="utf-8")
    current_lesson = "N3课程"
    lines = text.splitlines()

    # Parse markdown vocab tables and ##### grammar blocks
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        m_lesson = re.match(r"^###\s+(第\d+课[：:].+)$", line)
        if m_lesson:
            current_lesson = m_lesson.group(1).split("：")[0].split(":")[0]
            i += 1
            continue

        # Vocab markdown table row: | **目指す** | めざす | 动1他 | 含义 | 辨析 |
        if line.startswith("|") and "**" in line and not line.startswith("| 词汇") and not line.startswith("| :---"):
            parts = [p.strip() for p in line.strip("|").split("|")]
            if len(parts) >= 4:
                raw_term = re.sub(r"\*\*", "", parts[0]).strip()
                raw_term = re.sub(r"【补】|【改】", "", raw_term).strip()
                reading = re.sub(r"\*\*|<br\s*/?>", " ", parts[1]).strip()
                pos = parts[2].strip()
                meaning_raw = re.sub(r"<br\s*/?>", " ", parts[3]).strip()
                meaning_clean = re.sub(r"\*\*", "", meaning_raw)
                pitfall = re.sub(r"\*\*|<br\s*/?>", " ", parts[4]).strip() if len(parts) >= 5 else ""

                # Skip comparison headers or non-word rows
                if raw_term and len(raw_term) <= 28 and "⇔" not in raw_term and not raw_term.startswith("第"):
                    is_verb, vgroup, trans = _detect_verb_meta(pos)
                    ex_ja = ""
                    m_ex = re.search(r"例[：:]([^。]+。?)", meaning_clean)
                    if m_ex:
                        ex_ja = m_ex.group(1).strip()
                        meaning_short = meaning_clean[: m_ex.start()].strip()
                    else:
                        meaning_short = meaning_clean[:120]

                    _upsert_personal_item(
                        conn,
                        item_type="verb" if is_verb else "vocab",
                        term=raw_term,
                        reading=reading if len(reading) <= 30 else "",
                        jlpt_level="N3",
                        pos=pos[:20],
                        meaning_zh=meaning_short,
                        explanation=pitfall,
                        example_ja=ex_ja,
                        tags=["N3课程", current_lesson],
                        extra={"verb_group": vgroup, "transitivity": trans} if is_verb else {},
                        personal_note=f"来自《大家的日语中级1》{current_lesson}",
                        target_status="learning",
                        source="n3_course",
                        now=now,
                    )
                    stats["vocab_merged_or_inserted"] += 1

        # Grammar block: ##### ① ～でしょうか：礼貌疑问
        m_gram = re.match(r"^#####\s+[①-⑳\d\.、]+\s*(?:【[补改]】)?\s*(.+)$", line)
        if m_gram:
            raw_title = m_gram.group(1).strip()
            if "：" in raw_title:
                g_term, g_mean = [x.strip() for x in raw_title.split("：", 1)]
            elif ":" in raw_title:
                g_term, g_mean = [x.strip() for x in raw_title.split(":", 1)]
            else:
                g_term, g_mean = raw_title, ""

            body_lines: list[str] = []
            j = i + 1
            while j < len(lines) and not lines[j].startswith("#"):
                if lines[j].strip():
                    body_lines.append(lines[j].strip())
                j += 1
            body = "\n".join(body_lines)
            structure = ""
            m_st = re.search(r"\*\*接续\*\*[：:]\s*(.+)", body)
            if m_st:
                structure = m_st.group(1).strip()
            ex_ja = ""
            m_ex = re.search(r"(?:\*\*例句\*\*|例)[：:]\s*(.+)", body)
            if m_ex:
                ex_ja = re.sub(r"\*\*", "", m_ex.group(1)).strip()

            _upsert_personal_item(
                conn,
                item_type="grammar",
                term=g_term,
                reading="",
                jlpt_level="N3",
                pos="N3课程语法",
                meaning_zh=g_mean,
                explanation=re.sub(r"\*\*", "", body)[:800],
                example_ja=ex_ja[:200],
                tags=["N3课程", current_lesson],
                extra={"structure": structure},
                personal_note=f"来自《大家的日语中级1》{current_lesson}",
                target_status="learning",
                source="n3_course",
                now=now,
            )
            stats["grammar_merged_or_inserted"] += 1
            i = j
            continue

        i += 1

    return stats


def run_full_seed(db_path: Path | None = None) -> dict[str, Any]:
    init_db(db_path)
    now = utc_now_iso()
    with db_session(db_path) as conn:
        vocab_count = _seed_jlpt_vocab(conn, now)
        grammar_count = _seed_jlpt_grammar(conn, now)
        excel_stats = _seed_personal_excel(conn, now)
        n3_stats = _seed_n3_course_doc(conn, now)
        total = conn.execute("SELECT COUNT(*) FROM knowledge_items").fetchone()[0]
        active = conn.execute("SELECT COUNT(*) FROM knowledge_items WHERE status != 'unseen'").fetchone()[0]
        mastered = conn.execute("SELECT COUNT(*) FROM knowledge_items WHERE status = 'mastered'").fetchone()[0]

    return {
        "seed_jlpt_vocab_added": vocab_count,
        "seed_jlpt_grammar_added": grammar_count,
        "personal_excel": excel_stats,
        "n3_course_doc": n3_stats,
        "db_totals": {
            "all_knowledge": total,
            "active_learning_pool": active,
            "mastered": mastered,
        },
    }


if __name__ == "__main__":
    result = run_full_seed()
    print(json.dumps(result, ensure_ascii=False, indent=2))
