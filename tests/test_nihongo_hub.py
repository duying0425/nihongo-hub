from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, main as main_mod
from app.db import init_db
from app.main import create_app
from app.mastery import apply_review
from app.models import (
    AutoExamRequest,
    ExamCreateRequest,
    ExamGradingRequest,
    ExamQuestionCreate,
    GradeQuestionResult,
    IngestRequest,
    KnowledgeItemInput,
    QuestionNoteInput,
    WebAnswerItem,
    WebExamSubmitRequest,
)
from app.service import (
    create_exam,
    get_knowledge_item,
    get_learning_dashboard,
    get_review_candidates,
    ingest_study_notes,
    lookup_knowledge,
    submit_exam_grading,
    submit_web_exam,
)


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "test_nihongo.db"
    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(main_mod, "API_KEY", "")
    init_db(db_file)
    return db_file


def test_fsrs_mastery_graduation_and_lapse():
    """Verify multi-day graduation threshold prevents same-day cramming and lapses on mistake."""
    item = {
        "status": "inbox",
        "fsrs_stability": 0.0,
        "fsrs_difficulty": 5.0,
        "fsrs_state": 0,
        "proficiency_score": 10.0,
        "review_count": 0,
        "correct_count": 0,
        "wrong_count": 0,
        "lapse_count": 0,
        "streak": 0,
        "active_recall_correct": 0,
        "distinct_correct_days": 0,
        "correct_dates_json": "[]",
        "last_reviewed_at": None,
        "mastered_at": None,
    }
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)

    # 1. Same-day 4x cramming should NOT graduate (fails distinct_days >= 3 & stability >= 21)
    cur = dict(item)
    for i in range(4):
        out = apply_review(cur, rating=3, recall_depth="recognition", now=t0 + timedelta(minutes=10 * i))
        cur.update(
            status=out.new_status,
            fsrs_stability=out.new_stability,
            fsrs_difficulty=out.new_difficulty,
            fsrs_state=out.new_fsrs_state,
            proficiency_score=out.new_proficiency,
            review_count=out.review_count,
            correct_count=out.correct_count,
            wrong_count=out.wrong_count,
            lapse_count=out.lapse_count,
            streak=out.streak,
            active_recall_correct=out.active_recall_correct,
            distinct_correct_days=out.distinct_correct_days,
            correct_dates_json=json.dumps(out.correct_dates),
            last_reviewed_at=(t0 + timedelta(minutes=10 * i)).isoformat(),
            mastered_at=out.mastered_at,
        )
    assert cur["status"] != "mastered"
    assert cur["distinct_correct_days"] == 1

    # 2. Properly spaced reviews across days DO graduate to mastered
    cur = dict(item)
    review_days = [0, 2, 7, 16]
    for day_offset in review_days:
        dt = t0 + timedelta(days=day_offset)
        out = apply_review(cur, rating=4, recall_depth="production", now=dt)
        cur.update(
            status=out.new_status,
            fsrs_stability=out.new_stability,
            fsrs_difficulty=out.new_difficulty,
            fsrs_state=out.new_fsrs_state,
            proficiency_score=out.new_proficiency,
            review_count=out.review_count,
            correct_count=out.correct_count,
            wrong_count=out.wrong_count,
            lapse_count=out.lapse_count,
            streak=out.streak,
            active_recall_correct=out.active_recall_correct,
            distinct_correct_days=out.distinct_correct_days,
            correct_dates_json=json.dumps(out.correct_dates),
            last_reviewed_at=dt.isoformat(),
            mastered_at=out.mastered_at,
        )
    assert cur["status"] == "mastered"
    assert cur["fsrs_stability"] >= 21.0
    assert cur["distinct_correct_days"] >= 3

    # 3. Getting a mastered item wrong lapses it back to learning with lapse_count++
    lapse_out = apply_review(cur, rating=1, recall_depth="production", now=t0 + timedelta(days=40))
    assert lapse_out.new_status == "learning"
    assert lapse_out.transition_event == "lapsed"
    assert lapse_out.lapse_count == 1
    assert lapse_out.streak == 0


def test_ingest_dedupe_reactivate_and_lapse(temp_db: Path):
    # Pre-seed one unseen N3 item and one mastered item
    res1 = ingest_study_notes(
        IngestRequest(
            source_ai="claude",
            raw_input="締切に間に合わないかもしれません。",
            items=[
                KnowledgeItemInput(
                    item_type="verb",
                    term="間に合う",
                    reading="まにあう",
                    jlpt_level="N4",
                    meaning_zh="赶上、来得及",
                    extra={"verb_group": "五段", "transitivity": "自"},
                    examples=["電車に間に合いました"],
                    initial_status="mastered",
                ),
                KnowledgeItemInput(
                    item_type="grammar",
                    term="～かもしれない",
                    jlpt_level="N4",
                    meaning_zh="也许、说不定",
                    extra={"structure": "普通形 + かもしれない"},
                ),
            ],
            questions=[
                QuestionNoteInput(
                    title="間に合う 的助词用 に 还是 を？",
                    source_sentence="締切に間に合わないかもしれません。",
                    doubt_point="不确定赶上时间点用什么助词",
                    ai_resolution="「間に合う」是自动词，对象用助词「に」（締切に間に合う）。",
                    related_terms=["間に合う"],
                )
            ],
        ),
        db_path=temp_db,
    )
    assert len(res1["receipt"]["created"]) == 2
    assert len(res1["receipt"]["questions_logged"]) == 1

    # Verify core filter excludes question cards while bidirectional links connect verb <-> question
    core_list = lookup_knowledge(item_type="core", active_only=True, db_path=temp_db)
    assert all(x["item_type"] != "question" for x in core_list["items"])
    qid = res1["receipt"]["questions_logged"][0]["id"]
    vid = res1["receipt"]["created"][0]["id"]
    q_detail = get_knowledge_item(qid, db_path=temp_db)
    v_detail = get_knowledge_item(vid, db_path=temp_db)
    assert any(x["id"] == vid for x in q_detail["linked_items"])
    assert any(x["id"] == qid for x in v_detail["referenced_by"])

    # Re-ingest same verb with mark_confused=True -> should lapse from mastered!
    res2 = ingest_study_notes(
        IngestRequest(
            source_ai="codex",
            raw_input="会議に間に合いますか？",
            items=[
                KnowledgeItemInput(
                    item_type="verb",
                    term="間に合う",
                    reading="まにあう",
                    meaning_zh="赶得上",
                    examples=["会議に間に合いますか？"],
                    mark_confused=True,
                )
            ],
        ),
        db_path=temp_db,
    )
    assert len(res2["receipt"]["lapsed_from_mastered"]) == 1
    lapsed_id = res2["receipt"]["lapsed_from_mastered"][0]["id"]
    item = get_knowledge_item(lapsed_id, db_path=temp_db)
    assert item is not None
    assert item["status"] == "learning"
    assert item["lapse_count"] == 1
    assert len(item["examples"]) == 2


def test_dual_mode_exam_web_and_ai_grading(temp_db: Path):
    ing = ingest_study_notes(
        IngestRequest(
            source_ai="gemini",
            raw_input="検収が完了しました。",
            items=[
                KnowledgeItemInput(item_type="vocab", term="検収", reading="けんしゅう", jlpt_level="N1", meaning_zh="验收"),
                KnowledgeItemInput(item_type="verb", term="整える", reading="ととのえる", jlpt_level="N3", meaning_zh="整理、调整"),
            ],
        ),
        db_path=temp_db,
    )
    id1 = ing["receipt"]["created"][0]["id"]
    id2 = ing["receipt"]["created"][1]["id"]

    # AI creates a mixed exam with 1 objective + 1 subjective question
    exam = create_exam(
        ExamCreateRequest(
            title="每日测试 #1",
            source_ai="gemini",
            questions=[
                ExamQuestionCreate(
                    question_type="reading",
                    prompt="请写出「検収」的假名读音",
                    correct_answer="けんしゅう",
                    knowledge_item_ids=[id1],
                ),
                ExamQuestionCreate(
                    question_type="translation",
                    prompt="请将「请整理好会议资料」翻译成日语（使用 整える）",
                    correct_answer="会議の資料を整えてください。",
                    knowledge_item_ids=[id2],
                ),
            ],
        ),
        db_path=temp_db,
    )
    assert exam["status"] == "open"
    q1_id = exam["questions"][0]["id"]
    q2_id = exam["questions"][1]["id"]

    # User submits on Web: q1 auto-graded, q2 left for AI grading
    web_res = submit_web_exam(
        exam["id"],
        WebExamSubmitRequest(
            answers=[
                WebAnswerItem(question_id=q1_id, user_answer="けんしゅう"),
                WebAnswerItem(question_id=q2_id, user_answer="会議の資料を整えてください"),
            ]
        ),
        db_path=temp_db,
    )
    assert web_res is not None
    assert web_res["status"] == "submitted_pending_ai"
    assert web_res["questions"][0]["is_correct"] is True
    assert web_res["questions"][1]["is_correct"] is None

    # External AI grades subjective q2
    ai_res = submit_exam_grading(
        exam["id"],
        ExamGradingRequest(
            graded_by="claude",
            results=[
                GradeQuestionResult(
                    order_no=2,
                    is_correct=True,
                    score=1.0,
                    rating=4,
                    ai_feedback="表达非常地道准确！",
                )
            ],
        ),
        db_path=temp_db,
    )
    assert ai_res is not None
    assert ai_res["status"] == "graded"
    assert ai_res["score_percent"] == 100.0
    assert get_knowledge_item(id1, db_path=temp_db)["correct_count"] == 1
    assert get_knowledge_item(id2, db_path=temp_db)["correct_count"] == 1

    # Blank / skipped objective choice should grade as wrong with explicit "主动留空（不会）" mistake_reason
    exam_blank = create_exam(
        ExamCreateRequest(
            title="留空不蒙测试",
            source_ai="gemini",
            questions=[
                ExamQuestionCreate(
                    question_type="single_choice",
                    prompt="请选择「検収」的正确含义",
                    options=["验收", "检讨", "收集", "修理"],
                    correct_answer="验收",
                    knowledge_item_ids=[id1],
                )
            ],
        ),
        db_path=temp_db,
    )
    blank_res = submit_web_exam(
        exam_blank["id"],
        WebExamSubmitRequest(answers=[WebAnswerItem(question_id=exam_blank["questions"][0]["id"], user_answer="")]),
        db_path=temp_db,
    )
    assert blank_res is not None
    assert blank_res["questions"][0]["is_correct"] is False
    assert blank_res["questions"][0]["mistake_reason"] == "主动留空（不会）"


def test_fastapi_and_streamable_http_mcp_endpoints(temp_db: Path):
    app = create_app(db_path=temp_db)
    with TestClient(app) as client:
        # Health & Dashboard & References
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/dashboard").status_code == 200
        refs = client.get("/api/v1/references").json()
        assert "verb_conjugation" in refs and "keigo" in refs

        # REST ingest -> auto exam -> web submit
        ing = client.post(
            "/api/v1/ingest",
            json={
                "source_ai": "codex",
                "raw_input": "稟議を通す",
                "items": [
                    {"item_type": "vocab", "term": "稟議", "reading": "りんぎ", "meaning_zh": "审批流程"},
                    {"item_type": "vocab", "term": "納品", "reading": "のうひん", "meaning_zh": "交付成果物"},
                    {"item_type": "vocab", "term": "工数", "reading": "こうすう", "meaning_zh": "工时"},
                    {"item_type": "vocab", "term": "進捗", "reading": "しんちょく", "meaning_zh": "进展"},
                ],
            },
        )
        assert ing.status_code == 200
        assert len(ing.json()["receipt"]["created"]) == 4

        auto = client.post("/api/v1/exams/auto", json={"count": 4, "focus_mode": "balanced"})
        assert auto.status_code == 200
        assert auto.json()["total_questions"] == 4

        # Streamable HTTP MCP endpoint JSON-RPC initialize + tools/list
        mcp_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        init_resp = client.post(
            "/mcp",
            follow_redirects=False,
            headers=mcp_headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-client", "version": "1.0"},
                },
            },
        )
        assert init_resp.status_code == 200
        init_data = init_resp.json()
        assert "result" in init_data
        assert init_data["result"]["serverInfo"]["name"] == "nihongo-hub"

        tools_resp = client.post(
            "/mcp",
            headers=mcp_headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert tools_resp.status_code == 200
        tool_names = [t["name"] for t in tools_resp.json()["result"]["tools"]]
        assert "tool_ingest_study_notes" in tool_names
        assert "tool_get_review_candidates" in tool_names
        assert "tool_list_mistakes" in tool_names
        assert "tool_create_exam" in tool_names
        assert "tool_submit_exam_grading" in tool_names

        # Grade one question wrong and verify automatic Mistakes Notebook + recent_mistakes context
        exam_id = auto.json()["id"]
        grade_resp = client.post(
            f"/api/v1/exams/{exam_id}/grade",
            json={
                "graded_by": "pytest_ai",
                "results": [
                    {"order_no": 1, "user_answer": "wrong", "is_correct": False, "mistake_reason": "测试错因"}
                ],
            },
        )
        assert grade_resp.status_code == 200
        m_resp = client.get("/api/v1/mistakes?resolved=unresolved")
        assert m_resp.status_code == 200
        assert m_resp.json()["unresolved_count"] == 1
        assert m_resp.json()["mistakes"][0]["mistake_reason"] == "测试错因"

        # Actually invoke an MCP tool over Streamable HTTP
        call_resp = client.post(
            "/mcp",
            headers=mcp_headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "tool_lookup_knowledge", "arguments": {"query": "稟議"}},
            },
        )
        assert call_resp.status_code == 200
        content_text = call_resp.json()["result"]["content"][0]["text"]
        parsed = json.loads(content_text)
        assert parsed["total"] == 1
        assert parsed["items"][0]["term"] == "稟議"


def test_mcp_oauth2_pkce_dcr_flow(temp_db: Path, monkeypatch: pytest.MonkeyPatch):
    """End-to-end RFC 9728 + RFC 8414 + RFC 7591 + PKCE OAuth 2.0 flow for Gemini/Claude/ChatGPT MCP."""
    import base64
    import hashlib
    from urllib.parse import parse_qs, urlparse

    monkeypatch.setattr(main_mod, "API_KEY", "test_secret_key_123")
    app = create_app(db_path=temp_db)
    with TestClient(app) as client:
        # 1. Unauthenticated /mcp returns 401 with RFC 9728 WWW-Authenticate header
        r401 = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        assert r401.status_code == 401
        assert "resource_metadata=" in r401.headers.get("www-authenticate", "")

        # 2. Discovery metadata endpoints
        prm = client.get("/.well-known/oauth-protected-resource").json()
        assert prm["resource"].endswith("/mcp")
        asm = client.get("/.well-known/oauth-authorization-server").json()
        assert asm["registration_endpoint"].endswith("/oauth/register")
        assert "S256" in asm["code_challenge_methods_supported"]
        assert asm["authorization_response_iss_parameter_supported"] is True

        # 3. Dynamic Client Registration (RFC 7591)
        reg = client.post(
            "/oauth/register",
            json={
                "client_name": "Gemini MCP Connector",
                "redirect_uris": ["https://gemini.google.com/oauth/callback"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert reg.status_code == 201
        client_id = reg.json()["client_id"]

        # 4. Authorization page + PKCE S256
        verifier = "verifier_abc1234567890_secret_pkce_string"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")

        auth_get = client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": "https://gemini.google.com/oauth/callback",
                "state": "xyz999",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "scope": "mcp:tools",
            },
        )
        assert auth_get.status_code == 200
        assert "Gemini MCP Connector" in auth_get.text

        # Wrong key -> 401
        bad_post = client.post(
            "/oauth/authorize",
            follow_redirects=False,
            data={
                "client_id": client_id,
                "redirect_uri": "https://gemini.google.com/oauth/callback",
                "state": "xyz999",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "scope": "mcp:tools",
                "decision": "approve",
                "api_key": "wrong_key",
            },
        )
        assert bad_post.status_code == 401

        # Correct key -> 302 redirect with auth code
        ok_post = client.post(
            "/oauth/authorize",
            follow_redirects=False,
            data={
                "client_id": client_id,
                "redirect_uri": "https://gemini.google.com/oauth/callback",
                "state": "xyz999",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "scope": "mcp:tools",
                "decision": "approve",
                "api_key": "test_secret_key_123",
            },
        )
        assert ok_post.status_code == 302
        qs = parse_qs(urlparse(ok_post.headers["location"]).query)
        assert qs["state"][0] == "xyz999"
        assert qs["iss"][0] == asm["issuer"]
        code = qs["code"][0]

        # 5. Token exchange with PKCE verifier
        tok_resp = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": client_id,
                "redirect_uri": "https://gemini.google.com/oauth/callback",
                "code_verifier": verifier,
            },
        )
        assert tok_resp.status_code == 200
        tok = tok_resp.json()
        access_token = tok["access_token"]
        refresh_token = tok["refresh_token"]
        assert access_token.startswith("nhat_")

        # 6. Call /mcp using OAuth Bearer token
        mcp_ok = client.post(
            "/mcp",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {access_token}",
            },
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert mcp_ok.status_code == 200
        assert len(mcp_ok.json()["result"]["tools"]) >= 9

        # 7. Refresh token rotation works
        ref_resp = client.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id},
        )
        assert ref_resp.status_code == 200
        assert ref_resp.json()["access_token"].startswith("nhat_")

        # 8. Confidential client (Google-style client_secret_post + Basic Auth + missing Content-Type tolerance)
        reg2 = client.post(
            "/oauth/register",
            json={
                "client_name": "Google",
                "redirect_uris": ["https://oauth-redirect.googleusercontent.com/r/custom-mcp-test"],
                "token_endpoint_auth_method": "client_secret_post",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
        assert reg2.status_code == 201
        cid2 = reg2.json()["client_id"]
        csec2 = reg2.json()["client_secret"]
        assert csec2.startswith("nhs_")

        ok_post2 = client.post(
            "/oauth/authorize",
            follow_redirects=False,
            data={
                "client_id": cid2,
                "redirect_uri": "https://oauth-redirect.googleusercontent.com/r/custom-mcp-test",
                "state": "opaque_state+with/chars==",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "scope": "mcp:tools nihongo:read nihongo:write",
                "decision": "approve",
                "api_key": "test_secret_key_123",
            },
        )
        assert ok_post2.status_code == 302
        qs2 = parse_qs(urlparse(ok_post2.headers["location"]).query)
        assert qs2["state"][0] == "opaque_state+with/chars=="
        code2 = qs2["code"][0]

        basic_hdr = base64.b64encode(f"{cid2}:{csec2}".encode("utf-8")).decode("ascii")
        raw_body = (
            f"grant_type=authorization_code&code={code2}"
            f"&redirect_uri=https%3A%2F%2Foauth-redirect.googleusercontent.com%2Fr%2Fcustom-mcp-test"
            f"&code_verifier={verifier}"
        ).encode("utf-8")
        tok2 = client.post(
            "/oauth/token",
            content=raw_body,
            headers={"Authorization": f"Basic {basic_hdr}"},
        )
        assert tok2.status_code == 200
        assert tok2.json()["access_token"].startswith("nhat_")
        assert tok2.json()["refresh_token"].startswith("nhrt_")


def test_ai_guided_lesson_mode_and_mcp(temp_db: Path):
    """End-to-end AI Tutor Guided Lesson flow: plan high-freq + thematic grammar -> complete -> FSRS schedule."""
    # Seed unseen N2 items (high/low freq vocab + verbs + grouped grammar) plus 1 active bridge item
    ingest_study_notes(
        IngestRequest(
            source_ai="seed",
            raw_input="lesson seed",
            items=[
                KnowledgeItemInput(
                    item_type="vocab",
                    term="低頻語",
                    reading="ていひんご",
                    jlpt_level="N2",
                    meaning_zh="低频测试词",
                    tags=["N2", "N2低频"],
                    extra={"frequency_tier": "低频"},
                    initial_status="unseen",
                ),
                KnowledgeItemInput(
                    item_type="vocab",
                    term="把握",
                    reading="はあく",
                    jlpt_level="N2",
                    meaning_zh="把握、掌握",
                    tags=["N2", "N2高频"],
                    extra={"frequency_tier": "高频"},
                    initial_status="unseen",
                ),
                KnowledgeItemInput(
                    item_type="verb",
                    term="見直す",
                    reading="みなおす",
                    jlpt_level="N2",
                    meaning_zh="重新审视、复查",
                    tags=["N2", "N2高频"],
                    extra={"frequency_tier": "高频", "verb_group": "五段", "transitivity": "他"},
                    initial_status="unseen",
                ),
                KnowledgeItemInput(
                    item_type="verb",
                    term="割り切る",
                    reading="わりきる",
                    jlpt_level="N2",
                    meaning_zh="想得开、干脆区分",
                    tags=["N2", "N2中频"],
                    extra={"frequency_tier": "中频", "verb_group": "五段", "transitivity": "他"},
                    initial_status="unseen",
                ),
                KnowledgeItemInput(
                    item_type="grammar",
                    term="～ものだから",
                    jlpt_level="N2",
                    meaning_zh="因为（带解释语气）",
                    tags=["N2", "原因与理由"],
                    extra={"grammar_type": "原因・理由", "structure": "普通形 + ものだから"},
                    initial_status="unseen",
                ),
                KnowledgeItemInput(
                    item_type="grammar",
                    term="～ばかりに",
                    jlpt_level="N2",
                    meaning_zh="正因为…导致坏结果",
                    tags=["N2", "原因与理由"],
                    extra={"grammar_type": "原因・理由", "structure": "普通形 + ばかりに"},
                    initial_status="unseen",
                ),
                KnowledgeItemInput(
                    item_type="vocab",
                    term="進捗",
                    reading="しんちょく",
                    jlpt_level="N2",
                    meaning_zh="进展",
                    initial_status="learning",
                ),
            ],
        ),
        db_path=temp_db,
    )

    app = create_app(db_path=temp_db)
    with TestClient(app) as client:
        mcp_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        # 1. Verify MCP exposes the new lesson tools
        tools_resp = client.post(
            "/mcp",
            headers=mcp_headers,
            json={"jsonrpc": "2.0", "id": 10, "method": "tools/list", "params": {}},
        )
        assert tools_resp.status_code == 200
        tool_names = [t["name"] for t in tools_resp.json()["result"]["tools"]]
        assert "tool_start_ai_lesson" in tool_names
        assert "tool_complete_ai_lesson" in tool_names
        assert "tool_list_lessons" in tool_names

        # 2. Start an AI lesson via MCP
        start_resp = client.post(
            "/mcp",
            headers=mcp_headers,
            json={
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "tool_start_ai_lesson",
                    "arguments": {
                        "jlpt_level": "N2",
                        "vocab_count": 3,
                        "grammar_count": 2,
                        "source_ai": "gemini",
                    },
                },
            },
        )
        assert start_resp.status_code == 200
        lesson = json.loads(start_resp.json()["result"]["content"][0]["text"])
        assert lesson["jlpt_level"] == "N2"
        assert lesson["new_items_count"] == 5
        # High-frequency vocab/verb prioritized over 低頻語
        terms = [x["term"] for x in lesson["new_items"]]
        assert "把握" in terms
        assert "見直す" in terms
        assert "割り切る" in terms
        assert "低頻語" not in terms
        # Thematic grammar paired together
        assert "~ものだから" in terms and "~ばかりに" in terms
        # Existing active item attached as spiral review bridge
        assert any(b["term"] == "進捗" for b in lesson["bridge_review_items"])

        # 3. Complete the lesson with mixed outcomes via MCP
        id_by_term = {x["term"]: x["id"] for x in lesson["new_items"]}
        complete_resp = client.post(
            "/mcp",
            headers=mcp_headers,
            json={
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "tool_complete_ai_lesson",
                    "arguments": {
                        "lesson_id": lesson["lesson_id"],
                        "source_ai": "gemini",
                        "summary": "学习了原因表达与两个高频职场动词",
                        "dialogue_ja": "進捗を見直すものだから、全体の状況を把握できた。",
                        "item_outcomes": [
                            {"item_id": id_by_term["~ものだから"], "outcome": "learned", "personal_note": "带解释委婉语气"},
                            {"item_id": id_by_term["~ばかりに"], "outcome": "struggled"},
                            {"item_id": id_by_term["見直す"], "outcome": "already_known"},
                            {"item_id": id_by_term["把握"], "outcome": "already_mastered"},
                            {"item_id": id_by_term["割り切る"], "outcome": "skip"},
                        ],
                    },
                },
            },
        )
        assert complete_resp.status_code == 200
        done = json.loads(complete_resp.json()["result"]["content"][0]["text"])
        assert done["status"] == "completed"
        assert len(done["receipt"]["entered_learning"]) == 1
        assert len(done["receipt"]["flagged_struggled"]) == 1
        assert len(done["receipt"]["marked_familiar"]) == 1
        assert len(done["receipt"]["marked_mastered"]) == 1
        assert len(done["receipt"]["skipped"]) == 1

        # Verify DB states updated accurately
        assert get_knowledge_item(id_by_term["~ものだから"], db_path=temp_db)["status"] == "learning"
        assert get_knowledge_item(id_by_term["~ばかりに"], db_path=temp_db)["status"] == "learning"
        assert get_knowledge_item(id_by_term["見直す"], db_path=temp_db)["status"] == "familiar"
        assert get_knowledge_item(id_by_term["把握"], db_path=temp_db)["status"] == "mastered"
        assert get_knowledge_item(id_by_term["割り切る"], db_path=temp_db)["status"] == "unseen"

        # Verify lesson detail & dashboard exposure
        detail = client.get(f"/api/v1/lessons/{lesson['lesson_id']}").json()
        assert detail["status"] == "completed"
        assert "見直す" in detail["dialogue_ja"]
        dash = client.get("/api/v1/dashboard").json()
        assert dash["totals"]["lessons_completed"] == 1
        assert len(dash["recent_lessons"]) == 1


def test_reorder_options_and_partial_web_resubmit_preserves_ai_grades(temp_db: Path):
    """Reorder questions with options auto-grade cleanly and partial web resubmit keeps prior AI grades intact."""
    ing = ingest_study_notes(
        IngestRequest(
            source_ai="gemini",
            raw_input="彼は家に帰るか帰らないかのうちに眠ってしまった。",
            items=[
                KnowledgeItemInput(
                    item_type="grammar",
                    term="〜か〜ないかのうちに",
                    jlpt_level="N2",
                    meaning_zh="刚一……就……",
                ),
                KnowledgeItemInput(
                    item_type="vocab",
                    term="得意",
                    reading="とくい",
                    jlpt_level="N3",
                    meaning_zh="擅长",
                ),
            ],
        ),
        db_path=temp_db,
    )
    gid = ing["receipt"]["created"][0]["id"]
    vid = ing["receipt"]["created"][1]["id"]

    exam = create_exam(
        ExamCreateRequest(
            title="排序题与局部重交测试",
            source_ai="gemini",
            questions=[
                ExamQuestionCreate(
                    question_type="single_choice",
                    prompt="请选择「得意」的正确选项",
                    options=["得意", "苦手", "普通", "簡単"],
                    correct_answer="得意",
                    knowledge_item_ids=[vid],
                ),
                ExamQuestionCreate(
                    question_type="reorder",
                    prompt="请将下列 4 个片段排成通顺的句子，并选出填入（ ★ ）位置的一项：",
                    context_ja="彼は家に（ 1 ）（ 2 ）（ ★ ）（ 4 ）すぐにソファで眠ってしまった。",
                    options=["コートも脱がず", "のうちに", "帰るか", "帰らないか"],
                    correct_answer="のうちに",
                    acceptable_answers=["のうちに", "B"],
                    knowledge_item_ids=[gid],
                ),
            ],
        ),
        db_path=temp_db,
    )
    q1_id = exam["questions"][0]["id"]
    q2_id = exam["questions"][1]["id"]

    # 1. External AI grades only Q1 first (leaving Q2 ungraded -> submitted_pending_ai)
    part = submit_exam_grading(
        exam["id"],
        ExamGradingRequest(
            graded_by="gemini",
            results=[
                GradeQuestionResult(
                    order_no=1,
                    user_answer="A（得意）",
                    is_correct=True,
                    score=1.0,
                    rating=4,
                    ai_feedback="Gemini 精批：准确无误",
                )
            ],
        ),
        db_path=temp_db,
    )
    assert part is not None
    assert part["status"] == "submitted_pending_ai"
    assert part["summary"]["pending_subjective_order_nos"] == [2]

    # 2. User now completes Q2 (reorder with options) on Web and submits
    res = submit_web_exam(
        exam["id"],
        WebExamSubmitRequest(
            answers=[
                WebAnswerItem(question_id=q1_id, user_answer="A（得意）"),
                WebAnswerItem(question_id=q2_id, user_answer="のうちに"),
            ]
        ),
        db_path=temp_db,
    )
    assert res is not None
    assert res["status"] == "graded"
    assert res["score_percent"] == 100.0
    # Q1 must retain Gemini's grade, feedback, and not be double-counted in FSRS
    assert res["questions"][0]["graded_by"] == "gemini"
    assert res["questions"][0]["ai_feedback"] == "Gemini 精批：准确无误"
    assert res["questions"][0]["is_correct"] is True
    assert get_knowledge_item(vid, db_path=temp_db)["review_count"] == 1
    # Q2 reorder auto-graded correctly via option text
    assert res["questions"][1]["graded_by"] == "system_auto"
    assert res["questions"][1]["is_correct"] is True
    assert get_knowledge_item(gid, db_path=temp_db)["correct_count"] == 1
    # Prior summary transitions preserved & merged
    upgraded_ids = {u["item_id"] for u in res["summary"]["upgraded"]}
    assert vid in upgraded_ids and gid in upgraded_ids
