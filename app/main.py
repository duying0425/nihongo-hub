from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from urllib.parse import parse_qs

from app.config import API_KEY, BASE_DIR, PORT, PUBLIC_URL, STATIC_DIR
from app.db import db_session, init_db
from app.exam_generator import generate_auto_exam
from app.mcp_server import build_mcp_server
from app.oauth import create_oauth_router, verify_oauth_access_token
from mcp.server.transport_security import TransportSecuritySettings
from app.models import (
    AutoExamRequest,
    ExamCreateRequest,
    ExamGradingRequest,
    IngestRequest,
    KnowledgeItemInput,
    KnowledgeUpdateRequest,
    LessonCompleteRequest,
    LessonPlanRequest,
    MasterySettingsUpdate,
    QuickReviewRequest,
    StatusUpdateRequest,
    WebExamSubmitRequest,
)
from app.seed.reference_tables import ALL_REFERENCE_TABLES
from app.service import (
    complete_ai_lesson,
    create_exam,
    create_single_knowledge_item,
    get_exam_detail,
    get_knowledge_item,
    get_learning_dashboard,
    get_lesson_detail,
    get_mastery_settings,
    get_review_candidates,
    ingest_study_notes,
    list_captures,
    list_exams,
    list_lessons,
    list_mistakes,
    lookup_knowledge,
    plan_ai_lesson,
    record_quick_review,
    submit_exam_grading,
    submit_web_exam,
    update_knowledge_item,
    update_knowledge_status,
    update_mastery_settings,
)


logger = logging.getLogger("uvicorn.error")


class APIKeyASGIMiddleware:
    """Pure ASGI auth middleware supporting static API key AND MCP OAuth 2.0 Bearer tokens."""

    def __init__(self, app: Any, db_path: Path | None = None) -> None:
        self.app = app
        self.db_path = db_path

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("method") == "OPTIONS" or not API_KEY:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if (path.startswith("/api/v1/") or path.startswith("/mcp")) and path != "/api/v1/health":
            raw_headers = {k.decode("latin1").lower(): v.decode("latin1").strip() for k, v in scope.get("headers", [])}
            header_key = raw_headers.get("x-api-key", "")
            auth = raw_headers.get("authorization", "")
            bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            qs = parse_qs(scope.get("query_string", b"").decode("latin1"))
            query_key = (qs.get("api_key", [""])[0] or "").strip()

            is_static = API_KEY in (header_key, bearer, query_key)
            is_oauth = (not is_static) and bool(bearer) and verify_oauth_access_token(bearer, db_path=self.db_path)
            authorized = is_static or is_oauth
            if path.startswith("/mcp"):
                ua = raw_headers.get("user-agent", "-")[:80]
                tok_hint = bearer[:12] if bearer.startswith("nhat_") else ("present" if bearer else "none")
                logger.info(
                    "[mcp-auth] %s %s auth=%s mode=%s bearer=%s ua=%r",
                    scope.get("method", "?"),
                    path,
                    "ok" if authorized else "401",
                    "static" if is_static else ("oauth" if is_oauth else "none"),
                    tok_hint,
                    ua,
                )
            if not authorized:
                # RFC 9728 WWW-Authenticate header so Gemini / Claude / ChatGPT auto-discover OAuth 2.0
                if PUBLIC_URL and "localhost" not in PUBLIC_URL and "127.0.0.1" not in PUBLIC_URL:
                    origin = PUBLIC_URL.rstrip("/")
                else:
                    proto = raw_headers.get("x-forwarded-proto") or scope.get("scheme", "http")
                    host = raw_headers.get("x-forwarded-host") or raw_headers.get("host") or f"localhost:{PORT}"
                    origin = f"{proto}://{host}"
                www_auth = f'Bearer realm="nihongo-hub", resource_metadata="{origin}/.well-known/oauth-protected-resource"'
                resp = JSONResponse(
                    status_code=401,
                    headers={"WWW-Authenticate": www_auth},
                    content={"detail": "Unauthorized: provide X-API-Key, Bearer token, or connect via MCP OAuth 2.0."},
                )
                await resp(scope, receive, send)
                return

        await self.app(scope, receive, send)


def create_app(db_path: Path | None = None) -> FastAPI:
    # Build Streamable HTTP MCP sub-app (stateless mode works cleanly across Docker/NAS restarts)
    mcp_srv = build_mcp_server()
    mcp_http_app = mcp_srv.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        init_db(db_path)
        async with mcp_srv.session_manager.run():
            yield

    app = FastAPI(
        title="Nihongo Hub API",
        description="AI-assisted Japanese Learning, Mastery (FSRS), Exam & Cross-AI MCP Hub",
        version="1.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["WWW-Authenticate", "Mcp-Session-Id"],
    )

    app.add_middleware(APIKeyASGIMiddleware, db_path=db_path)

    # Mount MCP OAuth 2.0 (RFC 9728 / 8414 / 7591 + PKCE) endpoints for Gemini / Claude / ChatGPT connectors
    app.include_router(create_oauth_router(db_path=db_path, api_key_getter=lambda: API_KEY))

    # Note: Streamable HTTP MCP app is mounted at "/" after all FastAPI routes so POST /mcp returns 200 directly without 307 redirect.

    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "nihongo-hub",
            "mcp_endpoint": f"{PUBLIC_URL}/mcp",
            "auth_required": bool(API_KEY),
        }

    @app.get("/api/v1/dashboard")
    def api_dashboard() -> dict[str, Any]:
        return get_learning_dashboard(db_path=db_path)

    @app.get("/api/v1/settings")
    def api_get_settings() -> dict[str, Any]:
        return get_mastery_settings(db_path=db_path)

    @app.patch("/api/v1/settings")
    def api_update_settings(payload: MasterySettingsUpdate) -> dict[str, Any]:
        return update_mastery_settings(payload, db_path=db_path)

    @app.get("/api/v1/knowledge")
    def api_list_knowledge(
        query: str = "",
        item_type: str = "all",
        jlpt_level: str = "all",
        status: str = "all",
        active_only: bool = False,
        tag: str | None = None,
        source: str | None = None,
        sort_by: str = "relevance",
        limit: int = Query(30, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        return lookup_knowledge(
            query=query,
            item_type=item_type,
            jlpt_level=jlpt_level,
            status=status,
            active_only=active_only,
            tag=tag,
            source=source,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
            db_path=db_path,
        )

    @app.post("/api/v1/knowledge")
    def api_create_knowledge(payload: KnowledgeItemInput) -> dict[str, Any]:
        return create_single_knowledge_item(payload, source="manual", db_path=db_path)

    @app.get("/api/v1/knowledge/{item_id}")
    def api_get_knowledge(item_id: int) -> dict[str, Any]:
        item = get_knowledge_item(item_id, db_path=db_path)
        if not item:
            raise HTTPException(status_code=404, detail="Knowledge item not found")
        return item

    @app.patch("/api/v1/knowledge/{item_id}")
    def api_update_knowledge(item_id: int, payload: KnowledgeUpdateRequest) -> dict[str, Any]:
        item = update_knowledge_item(item_id, payload, db_path=db_path)
        if not item:
            raise HTTPException(status_code=404, detail="Knowledge item not found")
        return item

    @app.patch("/api/v1/knowledge/{item_id}/status")
    def api_update_status(item_id: int, payload: StatusUpdateRequest) -> dict[str, Any]:
        item = update_knowledge_status(item_id, payload, db_path=db_path)
        if not item:
            raise HTTPException(status_code=404, detail="Knowledge item not found")
        return item

    @app.post("/api/v1/knowledge/{item_id}/review")
    def api_quick_review(item_id: int, payload: QuickReviewRequest) -> dict[str, Any]:
        res = record_quick_review(item_id, payload, db_path=db_path)
        if not res:
            raise HTTPException(status_code=404, detail="Knowledge item not found")
        return res

    @app.delete("/api/v1/knowledge/{item_id}")
    def api_delete_knowledge(item_id: int) -> dict[str, Any]:
        with db_session(db_path) as conn:
            cur = conn.execute("DELETE FROM knowledge_items WHERE id = ?", (item_id,))
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Knowledge item not found")
        return {"deleted": True, "id": item_id}

    @app.post("/api/v1/ingest")
    def api_ingest(payload: IngestRequest) -> dict[str, Any]:
        return ingest_study_notes(payload, db_path=db_path)

    @app.get("/api/v1/captures")
    def api_captures(limit: int = Query(30, ge=1, le=100)) -> list[dict[str, Any]]:
        return list_captures(limit=limit, db_path=db_path)

    @app.get("/api/v1/mistakes")
    def api_mistakes(
        resolved: str = "all",
        limit: int = Query(50, ge=1, le=200),
    ) -> dict[str, Any]:
        return list_mistakes(resolved=resolved, limit=limit, db_path=db_path)

    @app.get("/api/v1/review/candidates")
    def api_review_candidates(
        limit: int = Query(15, ge=1, le=100),
        jlpt_levels: str | None = None,
        item_types: str | None = None,
        focus_mode: str = "balanced",
        include_mastered_spot_check: bool = True,
    ) -> dict[str, Any]:
        lvls = [x.strip() for x in jlpt_levels.split(",") if x.strip()] if jlpt_levels else None
        types = [x.strip() for x in item_types.split(",") if x.strip()] if item_types else None
        return get_review_candidates(
            limit=limit,
            jlpt_levels=lvls,
            item_types=types,
            focus_mode=focus_mode,
            include_mastered_spot_check=include_mastered_spot_check,
            db_path=db_path,
        )

    @app.get("/api/v1/exams")
    def api_list_exams(limit: int = Query(30, ge=1, le=100)) -> list[dict[str, Any]]:
        return list_exams(limit=limit, db_path=db_path)

    @app.post("/api/v1/exams")
    def api_create_exam(payload: ExamCreateRequest) -> dict[str, Any]:
        return create_exam(payload, db_path=db_path)

    @app.post("/api/v1/exams/auto")
    def api_auto_exam(payload: AutoExamRequest) -> dict[str, Any]:
        try:
            return generate_auto_exam(payload, db_path=db_path)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.get("/api/v1/exams/{exam_id}")
    def api_get_exam(exam_id: int) -> dict[str, Any]:
        detail = get_exam_detail(exam_id, db_path=db_path)
        if not detail:
            raise HTTPException(status_code=404, detail="Exam not found")
        return detail

    @app.post("/api/v1/exams/{exam_id}/submit-web")
    def api_submit_web_exam(exam_id: int, payload: WebExamSubmitRequest) -> dict[str, Any]:
        detail = submit_web_exam(exam_id, payload, db_path=db_path)
        if not detail:
            raise HTTPException(status_code=404, detail="Exam not found")
        return detail

    @app.post("/api/v1/exams/{exam_id}/grade")
    def api_grade_exam(exam_id: int, payload: ExamGradingRequest) -> dict[str, Any]:
        detail = submit_exam_grading(exam_id, payload, db_path=db_path)
        if not detail:
            raise HTTPException(status_code=404, detail="Exam not found")
        return detail

    @app.get("/api/v1/lessons")
    def api_list_lessons(limit: int = Query(20, ge=1, le=100)) -> list[dict[str, Any]]:
        return list_lessons(limit=limit, db_path=db_path)

    @app.post("/api/v1/lessons/plan")
    def api_plan_lesson(payload: LessonPlanRequest) -> dict[str, Any]:
        return plan_ai_lesson(payload, db_path=db_path)

    @app.get("/api/v1/lessons/{lesson_id}")
    def api_get_lesson(lesson_id: int) -> dict[str, Any]:
        detail = get_lesson_detail(lesson_id, db_path=db_path)
        if not detail:
            raise HTTPException(status_code=404, detail="Lesson not found")
        return detail

    @app.post("/api/v1/lessons/{lesson_id}/complete")
    def api_complete_lesson(lesson_id: int, payload: LessonCompleteRequest) -> dict[str, Any]:
        res = complete_ai_lesson(lesson_id, payload, db_path=db_path)
        if not res:
            raise HTTPException(status_code=404, detail="Lesson not found")
        return res

    @app.get("/api/v1/references")
    def api_references() -> dict[str, Any]:
        return ALL_REFERENCE_TABLES

    @app.get("/api/v1/integrations")
    def api_integrations(request: Request) -> dict[str, Any]:
        # Respect reverse proxy X-Forwarded-Proto / NIHONGO_PUBLIC_URL when behind EdgeOne / Nginx
        base = PUBLIC_URL if PUBLIC_URL and "localhost" not in PUBLIC_URL else str(request.base_url).rstrip("/")
        proj_dir = str(BASE_DIR).replace("\\", "\\\\")
        http_entry: dict[str, Any] = {"url": f"{base}/mcp"}
        stdio_env: dict[str, str] = {"NIHONGO_PUBLIC_URL": base}
        if API_KEY:
            http_entry["headers"] = {"X-API-Key": "<YOUR_NIHONGO_API_KEY>"}
            stdio_env["NIHONGO_API_URL"] = base
            stdio_env["NIHONGO_API_KEY"] = "<YOUR_NIHONGO_API_KEY>"
        codex_headers = '\nhttp_headers = { "X-API-Key" = "<YOUR_NIHONGO_API_KEY>" }' if API_KEY else ""
        return {
            "base_url": base,
            "mcp_http_url": f"{base}/mcp",
            "openapi_url": f"{base}/docs",
            "project_dir": str(BASE_DIR),
            "stdio_mcp_config": {
                "mcpServers": {
                    "nihongo-hub": {
                        "command": "python",
                        "args": ["-m", "app.mcp_server"],
                        "cwd": str(BASE_DIR),
                        "env": stdio_env,
                    }
                }
            },
            "streamable_http_mcp_config": {
                "mcpServers": {
                    "nihongo-hub": http_entry,
                }
            },
            "codex_toml_snippet": (
                "[mcp_servers.nihongo_hub]\n"
                f'url = "{base}/mcp"{codex_headers}\n\n'
                "# 或本机 stdio 代理模式：\n"
                "# [mcp_servers.nihongo_hub]\n"
                '# command = "python"\n'
                '# args = ["-m", "app.mcp_server"]\n'
                f'# cwd = "{proj_dir}"'
            ),
            "ai_capture_prompt": (
                "我发给你的日语截图/句子里可能有我不熟悉的词汇、动词（请区分五段/一段与自他对应）、语法、固定短语或语感疑问。\n"
                "请先用 nihongo-hub 的 lookup_knowledge 查一下我系统里是否已有记录及掌握状态，\n"
                "然后帮我逐项拆解讲透，并调用 ingest_study_notes 把提取到的知识点和疑问卡片写入系统（如果原为已学会但这次我又忘了，请设 mark_confused=true），\n"
                "最后把系统的入库回执告诉我。"
            ),
            "ai_lesson_prompt": (
                "请开启今天的 Nihongo Hub AI 私教领学课：调用 tool_start_ai_lesson(jlpt_level='auto', vocab_count=6, grammar_count=2, focus='balanced') "
                "从我还没学过的 N5-N1 知识库里按高频和同主题抽一节新课（也可以让我指定级别或主题）。\n"
                "先逐项把语法接续/语感辨析、动词自他与搭配、高频词读音声调讲透；再把本课新知识与旧词串成一段地道日语情景对话带我读；"
                "接着出 2-3 道轻量的随堂互动造句/选词小练习；等我答完消化后，调用 tool_complete_ai_lesson 把掌握情况写回系统，自动纳入次日 FSRS 巩固队列。"
            ),
            "ai_exam_prompt": (
                "请调用 nihongo-hub 的 get_review_candidates(limit=12, focus_mode='balanced') 获取我今天最该巩固的日语知识点，"
                "结合真实日语职场与生活语境为我出 12 道考题（混合单选、汉字写假名、动词自他/变形、语法填空、近义辨析、病句改错与中译日）。"
                "注意：题干中不要剧透考点、错误定位或答案提示（例如不要在括号里写出考查的语法名或错误原因），所有考点解析统一放入 explanation 字段。"
                "调用 create_exam 写入系统并把 Web 作答链接和题目发给我。等我交卷后，你再调用 submit_exam_grading 判分并汇报哪些词条升级或毕业了。"
            ),
            "ai_grade_web_prompt": (
                "我刚刚在 Nihongo Hub 网页端提交了考卷 #考卷ID（里面的客观题已自动判分，主观题待精批）。"
                "请调用 get_exam_detail 读取我的作答，对主观题给出地道日语点评和错因分析，然后调用 submit_exam_grading 回写成绩并告诉我本次熟练度变化。"
            ),
        }

    # Serve Static Web UI
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    # Mount Streamable HTTP MCP app last so /mcp handles POST directly without 307 trailing-slash redirect
    app.mount("/", mcp_http_app)

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=PORT, reload=False)
