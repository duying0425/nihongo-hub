from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlparse, urlunparse

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import config
from app.db import db_session, utc_now_iso

logger = logging.getLogger("uvicorn.error")

ACCESS_TOKEN_TTL_SECONDS = 30 * 24 * 3600   # 30 days
REFRESH_TOKEN_TTL_SECONDS = 180 * 24 * 3600  # 180 days
AUTH_CODE_TTL_SECONDS = 300                  # 5 minutes

NO_STORE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _req_meta(request: Request) -> str:
    ip = request.headers.get("x-forwarded-for") or (request.client.host if request.client else "-")
    ua = (request.headers.get("user-agent") or "-")[:80]
    return f"ip={ip} ua={ua!r}"


def _issuer_url(request: Request) -> str:
    """Resolve canonical public origin behind reverse proxy / EdgeOne."""
    if config.PUBLIC_URL and "localhost" not in config.PUBLIC_URL and "127.0.0.1" not in config.PUBLIC_URL:
        return config.PUBLIC_URL.rstrip("/")
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}".rstrip("/")


def _append_query_params(url: str, params: dict[str, str]) -> str:
    parsed = urlparse(url)
    existing = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing.update({k: v for k, v in params.items() if v is not None and v != ""})
    new_query = urlencode(existing)
    return urlunparse(parsed._replace(query=new_query))


def _verify_pkce(verifier: str, challenge: str, method: str) -> bool:
    if not challenge:
        return True
    if not verifier:
        return False
    m = (method or "S256").upper()
    if m == "S256":
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return hmac.compare_digest(computed, challenge.rstrip("="))
    if m == "PLAIN":
        return hmac.compare_digest(verifier, challenge)
    return False


def verify_oauth_access_token(token: str, db_path: Path | None = None) -> bool:
    if not token or not token.startswith("nhat_"):
        return False
    now_iso = utc_now_iso()
    try:
        with db_session(db_path) as conn:
            row = conn.execute(
                "SELECT expires_at, revoked FROM oauth_tokens WHERE access_token = ?",
                (token,),
            ).fetchone()
            if not row or row["revoked"]:
                return False
            return str(row["expires_at"]) > now_iso
    except Exception:
        return False


def _render_authorize_html(
    *,
    client_name: str,
    redirect_uri: str,
    scope: str,
    form_fields: dict[str, str],
    error_msg: str = "",
    requires_key: bool = True,
) -> str:
    host_display = urlparse(redirect_uri).netloc or redirect_uri
    hidden_inputs = "\n".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}" />'
        for k, v in form_fields.items()
    )
    err_html = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
    key_block = (
        """
        <label>
          <span>请输入 Nihongo Hub 访问密钥（NIHONGO_API_KEY）</span>
          <input type="password" name="api_key" required autofocus placeholder="粘贴你的 nhk_... 密钥" />
        </label>
        """
        if requires_key
        else '<p class="muted">当前实例未配置 API Key，点击下方按钮即可完成授权。</p>'
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>授权连接 · Nihongo Hub MCP</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 20px;
      background: #F3F5F8; color: #18202F; font-family: "Microsoft YaHei", "PingFang SC", system-ui, sans-serif;
    }}
    .card {{
      background: #fff; border: 1px solid #DCE2EB; border-radius: 14px; padding: 28px 30px;
      max-width: 460px; width: 100%; box-shadow: 0 10px 30px rgba(24,32,47,0.08);
    }}
    .brand {{ display: flex; align-items: center; gap: 12px; margin-bottom: 18px; }}
    .mark {{
      width: 40px; height: 40px; border-radius: 10px; background: #2B4A9B; color: #fff;
      font-size: 20px; font-weight: 700; display: grid; place-items: center;
    }}
    h1 {{ margin: 0; font-size: 19px; }}
    .sub {{ font-size: 12.5px; color: #7A8498; margin-top: 2px; }}
    .info {{
      background: #F8FAFC; border: 1px solid #DCE2EB; border-radius: 10px; padding: 12px 14px;
      font-size: 13.5px; margin-bottom: 16px; line-height: 1.6;
    }}
    .perms {{ margin: 6px 0 0 18px; padding: 0; color: #4A5468; font-size: 13px; }}
    label {{ display: flex; flex-direction: column; gap: 6px; font-size: 13px; color: #4A5468; margin-bottom: 16px; }}
    input[type="password"] {{
      padding: 10px 12px; border: 1.5px solid #DCE2EB; border-radius: 8px; font-size: 14px; outline: none;
    }}
    input[type="password"]:focus {{ border-color: #2B4A9B; }}
    .err {{
      background: #FBE8E6; color: #B82921; border: 1px solid #F5C2BE; border-radius: 8px;
      padding: 9px 12px; font-size: 13px; margin-bottom: 14px;
    }}
    .actions {{ display: flex; gap: 10px; }}
    button {{
      flex: 1; padding: 10px 14px; border-radius: 8px; font-size: 14px; font-weight: 600;
      cursor: pointer; border: 1px solid transparent;
    }}
    .approve {{ background: #2B4A9B; color: #fff; }}
    .approve:hover {{ background: #213A7C; }}
    .deny {{ background: #fff; color: #4A5468; border-color: #DCE2EB; }}
    .muted {{ font-size: 13px; color: #7A8498; margin-bottom: 16px; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="brand">
      <div class="mark">語</div>
      <div>
        <h1>授权连接到 Nihongo Hub</h1>
        <div class="sub">MCP OAuth 2.0 安全授权</div>
      </div>
    </div>
    <div class="info">
      <div><strong>请求方应用：</strong>{html.escape(client_name or "MCP AI Client")}</div>
      <div><strong>回调地址：</strong><code>{html.escape(host_display)}</code></div>
      <div><strong>请求权限（{html.escape(scope)}）：</strong></div>
      <ul class="perms">
        <li>检索你的 N5–N1 词库、语法库与错题本</li>
        <li>自动解析并写入新词条、例句与疑问卡片</li>
        <li>创建每日考卷、批改并更新 FSRS 熟练度</li>
      </ul>
    </div>
    {err_html}
    <form method="post" action="/oauth/authorize">
      {hidden_inputs}
      {key_block}
      <div class="actions">
        <button class="deny" type="submit" name="decision" value="deny" formnovalidate>拒绝</button>
        <button class="approve" type="submit" name="decision" value="approve">确认授权</button>
      </div>
    </form>
  </div>
</body>
</html>"""


def create_oauth_router(db_path: Path | None = None, api_key_getter: Any = None) -> APIRouter:
    router = APIRouter()

    def _get_api_key() -> str:
        if api_key_getter is not None:
            return str(api_key_getter() or "").strip()
        return config.API_KEY

    @router.get("/.well-known/oauth-protected-resource")
    @router.get("/.well-known/oauth-protected-resource/mcp")
    def protected_resource_metadata(request: Request) -> dict[str, Any]:
        issuer = _issuer_url(request)
        logger.info("[oauth] GET %s issuer=%s %s", request.url.path, issuer, _req_meta(request))
        return {
            "resource": f"{issuer}/mcp",
            "authorization_servers": [issuer],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["mcp:tools", "nihongo:read", "nihongo:write"],
        }

    @router.get("/.well-known/oauth-authorization-server")
    @router.get("/.well-known/oauth-authorization-server/mcp")
    @router.get("/.well-known/openid-configuration")
    def authorization_server_metadata(request: Request) -> dict[str, Any]:
        issuer = _issuer_url(request)
        logger.info("[oauth] GET %s issuer=%s %s", request.url.path, issuer, _req_meta(request))
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/oauth/authorize",
            "token_endpoint": f"{issuer}/oauth/token",
            "registration_endpoint": f"{issuer}/oauth/register",
            "revocation_endpoint": f"{issuer}/oauth/revoke",
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
            "code_challenge_methods_supported": ["S256", "plain"],
            "scopes_supported": ["mcp:tools", "nihongo:read", "nihongo:write"],
            "authorization_response_iss_parameter_supported": True,
        }

    @router.post("/oauth/register")
    async def register_client(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            logger.warning("[oauth] POST /oauth/register invalid JSON %s", _req_meta(request))
            return JSONResponse(status_code=400, headers=NO_STORE_HEADERS, content={"error": "invalid_client_metadata"})

        redirect_uris = body.get("redirect_uris") or []
        if not isinstance(redirect_uris, list) or not redirect_uris:
            logger.warning("[oauth] POST /oauth/register missing redirect_uris keys=%s", sorted(body.keys()) if isinstance(body, dict) else type(body).__name__)
            return JSONResponse(
                status_code=400,
                headers=NO_STORE_HEADERS,
                content={"error": "invalid_redirect_uri", "error_description": "redirect_uris is required"},
            )
        for u in redirect_uris:
            parsed = urlparse(str(u))
            if parsed.scheme not in ("https", "http") or not parsed.netloc:
                return JSONResponse(
                    status_code=400,
                    headers=NO_STORE_HEADERS,
                    content={"error": "invalid_redirect_uri", "error_description": f"Invalid redirect_uri: {u}"},
                )

        auth_method = str(body.get("token_endpoint_auth_method") or "none")
        grant_types = body.get("grant_types") or ["authorization_code", "refresh_token"]
        response_types = body.get("response_types") or ["code"]
        client_name = str(body.get("client_name") or "MCP Client").strip()[:120]
        req_scope = str(body.get("scope") or "").strip()

        client_id = "nhc_" + secrets.token_hex(12)
        client_secret = "" if auth_method == "none" else ("nhs_" + secrets.token_hex(20))
        now = utc_now_iso()
        issued_at = int(datetime.now(timezone.utc).timestamp())

        with db_session(db_path) as conn:
            conn.execute(
                """
                INSERT INTO oauth_clients (
                    client_id, client_secret, client_name, redirect_uris_json,
                    grant_types_json, response_types_json, token_endpoint_auth_method, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    client_id,
                    client_secret,
                    client_name,
                    json.dumps(redirect_uris),
                    json.dumps(grant_types),
                    json.dumps(response_types),
                    auth_method,
                    now,
                ),
            )

        resp_payload: dict[str, Any] = {
            "client_id": client_id,
            "client_id_issued_at": issued_at,
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "grant_types": grant_types,
            "response_types": response_types,
            "token_endpoint_auth_method": auth_method,
        }
        if req_scope:
            resp_payload["scope"] = req_scope
        if client_secret:
            resp_payload["client_secret"] = client_secret
            resp_payload["client_secret_expires_at"] = 0
        logger.info(
            "[oauth] POST /oauth/register OK client_id=%s name=%r auth_method=%s uris=%d keys=%s %s",
            client_id,
            client_name,
            auth_method,
            len(redirect_uris),
            sorted(body.keys()),
            _req_meta(request),
        )
        return JSONResponse(status_code=201, headers=NO_STORE_HEADERS, content=resp_payload)

    def _lookup_client(client_id: str) -> dict[str, Any] | None:
        with db_session(db_path) as conn:
            row = conn.execute("SELECT * FROM oauth_clients WHERE client_id = ?", (client_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["redirect_uris"] = json.loads(d.get("redirect_uris_json") or "[]")
            return d

    @router.get("/oauth/authorize")
    def authorize_get(request: Request) -> Any:
        q = request.query_params
        client_id = q.get("client_id", "").strip()
        redirect_uri = q.get("redirect_uri", "").strip()
        response_type = q.get("response_type", "code").strip()
        state = q.get("state", "")
        code_challenge = q.get("code_challenge", "")
        code_challenge_method = q.get("code_challenge_method", "S256")
        scope = q.get("scope", "mcp:tools") or "mcp:tools"
        resource = q.get("resource", "")

        logger.info(
            "[oauth] GET /oauth/authorize client_id=%s redirect_uri=%s resp_type=%s scope=%r resource=%r state_len=%d pkce=%s/%d qkeys=%s %s",
            client_id,
            redirect_uri,
            response_type,
            scope,
            resource,
            len(state),
            code_challenge_method,
            len(code_challenge),
            sorted(q.keys()),
            _req_meta(request),
        )

        client = _lookup_client(client_id)
        if not client:
            logger.warning("[oauth] GET /oauth/authorize unknown client_id=%s", client_id)
            return HTMLResponse("<h3>无效的 client_id，请重新发起 MCP OAuth 连接。</h3>", status_code=400, headers=NO_STORE_HEADERS)
        if not redirect_uri or redirect_uri not in client["redirect_uris"]:
            logger.warning("[oauth] GET /oauth/authorize redirect_uri not registered: %s", redirect_uri)
            return HTMLResponse("<h3>无效的 redirect_uri（未在客户端注册列表中）。</h3>", status_code=400, headers=NO_STORE_HEADERS)
        if response_type != "code":
            return RedirectResponse(
                _append_query_params(
                    redirect_uri,
                    {"error": "unsupported_response_type", "state": state, "iss": _issuer_url(request)},
                ),
                status_code=302,
                headers=NO_STORE_HEADERS,
            )

        page = _render_authorize_html(
            client_name=client["client_name"],
            redirect_uri=redirect_uri,
            scope=scope,
            form_fields={
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": code_challenge_method,
                "scope": scope,
                "resource": resource,
            },
            requires_key=bool(_get_api_key()),
        )
        return HTMLResponse(page, headers=NO_STORE_HEADERS)

    @router.post("/oauth/authorize")
    async def authorize_post(request: Request) -> Any:
        form = await request.form()
        client_id = str(form.get("client_id", "")).strip()
        redirect_uri = str(form.get("redirect_uri", "")).strip()
        state = str(form.get("state", ""))
        code_challenge = str(form.get("code_challenge", ""))
        code_challenge_method = str(form.get("code_challenge_method", "S256"))
        scope = str(form.get("scope", "mcp:tools")) or "mcp:tools"
        resource = str(form.get("resource", ""))
        decision = str(form.get("decision", "approve"))
        submitted_key = str(form.get("api_key", "")).strip()

        client = _lookup_client(client_id)
        if not client or redirect_uri not in client["redirect_uris"]:
            logger.warning("[oauth] POST /oauth/authorize invalid client/redirect client_id=%s", client_id)
            return HTMLResponse("<h3>无效的授权请求。</h3>", status_code=400, headers=NO_STORE_HEADERS)

        if decision != "approve":
            logger.info("[oauth] POST /oauth/authorize denied client_id=%s", client_id)
            return RedirectResponse(
                _append_query_params(
                    redirect_uri,
                    {"error": "access_denied", "state": state, "iss": _issuer_url(request)},
                ),
                status_code=302,
                headers=NO_STORE_HEADERS,
            )

        expected_key = _get_api_key()
        if expected_key and not hmac.compare_digest(submitted_key, expected_key):
            logger.warning("[oauth] POST /oauth/authorize wrong api_key client_id=%s", client_id)
            page = _render_authorize_html(
                client_name=client["client_name"],
                redirect_uri=redirect_uri,
                scope=scope,
                form_fields={
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "state": state,
                    "code_challenge": code_challenge,
                    "code_challenge_method": code_challenge_method,
                    "scope": scope,
                    "resource": resource,
                },
                error_msg="密钥不正确，请核对 .env 中的 NIHONGO_API_KEY 后重试。",
                requires_key=True,
            )
            return HTMLResponse(page, status_code=401, headers=NO_STORE_HEADERS)

        code = "nhcode_" + secrets.token_urlsafe(24)
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.replace(microsecond=0).isoformat()
        exp_iso = (now_dt + timedelta(seconds=AUTH_CODE_TTL_SECONDS)).replace(microsecond=0).isoformat()

        with db_session(db_path) as conn:
            conn.execute(
                """
                INSERT INTO oauth_codes (
                    code, client_id, redirect_uri, code_challenge, code_challenge_method,
                    scope, resource, expires_at, used, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (code, client_id, redirect_uri, code_challenge, code_challenge_method, scope, resource, exp_iso, now_iso),
            )

        issuer = _issuer_url(request)
        target_url = _append_query_params(redirect_uri, {"code": code, "state": state, "iss": issuer})
        logger.info(
            "[oauth] POST /oauth/authorize APPROVED client_id=%s code_prefix=%s state_len=%d iss=%s redirect_host=%s %s",
            client_id,
            code[:12],
            len(state),
            issuer,
            urlparse(redirect_uri).netloc,
            _req_meta(request),
        )
        return RedirectResponse(target_url, status_code=302, headers=NO_STORE_HEADERS)

    @router.post("/oauth/token")
    async def token_exchange(request: Request) -> JSONResponse:
        ctype = (request.headers.get("content-type") or "").lower()
        raw_body = await request.body()
        params: dict[str, str] = {}
        if "application/json" in ctype:
            try:
                parsed_json = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                if isinstance(parsed_json, dict):
                    params = {str(k): str(v) for k, v in parsed_json.items() if v is not None}
            except Exception:
                params = {}
        elif "multipart/form-data" in ctype:
            try:
                form = await request.form()
                params = {k: str(v) for k, v in form.items()}
            except Exception:
                params = {}
        else:
            # Parse application/x-www-form-urlencoded (and tolerate missing/non-standard Content-Type)
            if raw_body:
                try:
                    params = {k: v for k, v in parse_qsl(raw_body.decode("utf-8", errors="ignore"), keep_blank_values=True)}
                except Exception:
                    params = {}
            if not params and raw_body:
                try:
                    parsed_json = json.loads(raw_body.decode("utf-8"))
                    if isinstance(parsed_json, dict):
                        params = {str(k): str(v) for k, v in parsed_json.items() if v is not None}
                except Exception:
                    pass

        # Fallback: merge any parameters passed in query string without overwriting body params
        for qk, qv in request.query_params.items():
            if qk not in params:
                params[qk] = qv

        # Support HTTP Basic Auth for confidential clients (RFC 6749 §2.3.1 URL-decoding)
        client_id = str(params.get("client_id") or "").strip()
        client_secret = str(params.get("client_secret") or "").strip()
        auth_header = request.headers.get("authorization") or ""
        has_basic_auth = auth_header.lower().startswith("basic ")
        if has_basic_auth:
            try:
                decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
                if ":" in decoded:
                    b_id, b_sec = decoded.split(":", 1)
                    client_id = client_id or unquote_plus(b_id).strip()
                    client_secret = client_secret or unquote_plus(b_sec).strip()
            except Exception as exc:
                logger.warning("[oauth] POST /oauth/token Basic Auth decode failed: %s", exc)

        grant_type = str(params.get("grant_type") or "").strip()
        code_raw = str(params.get("code") or "").strip()
        logger.info(
            "[oauth] POST /oauth/token ctype=%r body_len=%d keys=%s qkeys=%s grant_type=%r client_id=%s has_secret=%s has_basic=%s code_prefix=%s has_verifier=%s redirect_uri=%r %s",
            ctype,
            len(raw_body),
            sorted(params.keys()),
            sorted(request.query_params.keys()),
            grant_type,
            client_id,
            bool(client_secret),
            has_basic_auth,
            code_raw[:12] if code_raw else "",
            bool(params.get("code_verifier")),
            params.get("redirect_uri", ""),
            _req_meta(request),
        )

        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.replace(microsecond=0).isoformat()

        if grant_type == "authorization_code":
            code = code_raw
            redirect_uri = str(params.get("redirect_uri") or "").strip()
            code_verifier = str(params.get("code_verifier") or "").strip()

            with db_session(db_path) as conn:
                crow = conn.execute("SELECT * FROM oauth_codes WHERE code = ?", (code,)).fetchone()
                if not crow or crow["used"] or str(crow["expires_at"]) <= now_iso:
                    reason = "not_found" if not crow else ("already_used" if crow["used"] else f"expired({crow['expires_at']} <= {now_iso})")
                    logger.warning("[oauth] POST /oauth/token 400 invalid_grant reason=%s code_prefix=%s", reason, code[:12])
                    return JSONResponse(status_code=400, headers=NO_STORE_HEADERS, content={"error": "invalid_grant", "error_description": "Invalid or expired code"})
                if client_id and crow["client_id"] != client_id:
                    logger.warning("[oauth] POST /oauth/token 400 client_id mismatch req=%s expected=%s", client_id, crow["client_id"])
                    return JSONResponse(status_code=400, headers=NO_STORE_HEADERS, content={"error": "invalid_grant", "error_description": "client_id mismatch"})
                effective_cid = crow["client_id"]
                if redirect_uri and crow["redirect_uri"] != redirect_uri:
                    logger.warning("[oauth] POST /oauth/token 400 redirect_uri mismatch req=%r expected=%r", redirect_uri, crow["redirect_uri"])
                    return JSONResponse(status_code=400, headers=NO_STORE_HEADERS, content={"error": "invalid_grant", "error_description": "redirect_uri mismatch"})

                cl_row = conn.execute("SELECT * FROM oauth_clients WHERE client_id = ?", (effective_cid,)).fetchone()
                if cl_row and cl_row["client_secret"] and not hmac.compare_digest(client_secret, cl_row["client_secret"]):
                    logger.warning(
                        "[oauth] POST /oauth/token 401 invalid_client client_id=%s auth_method=%s secret_len_req=%d secret_len_expected=%d has_basic=%s",
                        effective_cid,
                        cl_row["token_endpoint_auth_method"],
                        len(client_secret),
                        len(cl_row["client_secret"]),
                        has_basic_auth,
                    )
                    return JSONResponse(status_code=401, headers=NO_STORE_HEADERS, content={"error": "invalid_client"})

                if not _verify_pkce(code_verifier, crow["code_challenge"], crow["code_challenge_method"]):
                    logger.warning(
                        "[oauth] POST /oauth/token 400 PKCE failed client_id=%s method=%s verifier_len=%d challenge_len=%d",
                        effective_cid,
                        crow["code_challenge_method"],
                        len(code_verifier),
                        len(crow["code_challenge"] or ""),
                    )
                    return JSONResponse(status_code=400, headers=NO_STORE_HEADERS, content={"error": "invalid_grant", "error_description": "PKCE verification failed"})

                conn.execute("UPDATE oauth_codes SET used = 1 WHERE code = ?", (code,))

                access_token = "nhat_" + secrets.token_urlsafe(32)
                refresh_token = "nhrt_" + secrets.token_urlsafe(32)
                acc_exp = (now_dt + timedelta(seconds=ACCESS_TOKEN_TTL_SECONDS)).replace(microsecond=0).isoformat()
                ref_exp = (now_dt + timedelta(seconds=REFRESH_TOKEN_TTL_SECONDS)).replace(microsecond=0).isoformat()

                conn.execute(
                    """
                    INSERT INTO oauth_tokens (
                        access_token, refresh_token, client_id, scope, resource,
                        expires_at, refresh_expires_at, revoked, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (access_token, refresh_token, effective_cid, crow["scope"], crow["resource"], acc_exp, ref_exp, now_iso),
                )

            logger.info("[oauth] POST /oauth/token 200 ISSUED client_id=%s token_prefix=%s scope=%r", effective_cid, access_token[:12], crow["scope"])
            return JSONResponse(
                status_code=200,
                headers=NO_STORE_HEADERS,
                content={
                    "access_token": access_token,
                    "token_type": "Bearer",
                    "expires_in": ACCESS_TOKEN_TTL_SECONDS,
                    "refresh_token": refresh_token,
                    "scope": crow["scope"],
                },
            )

        if grant_type == "refresh_token":
            rt = str(params.get("refresh_token") or "").strip()
            with db_session(db_path) as conn:
                trow = conn.execute("SELECT * FROM oauth_tokens WHERE refresh_token = ?", (rt,)).fetchone()
                if not trow or trow["revoked"] or str(trow["refresh_expires_at"]) <= now_iso:
                    logger.warning("[oauth] POST /oauth/token 400 invalid refresh_token client_id=%s", client_id)
                    return JSONResponse(status_code=400, headers=NO_STORE_HEADERS, content={"error": "invalid_grant", "error_description": "Invalid refresh_token"})
                if client_id and trow["client_id"] != client_id:
                    logger.warning("[oauth] POST /oauth/token 400 refresh client_id mismatch req=%s expected=%s", client_id, trow["client_id"])
                    return JSONResponse(status_code=400, headers=NO_STORE_HEADERS, content={"error": "invalid_grant", "error_description": "client_id mismatch"})

                cl_row = conn.execute("SELECT * FROM oauth_clients WHERE client_id = ?", (trow["client_id"],)).fetchone()
                if cl_row and cl_row["client_secret"] and client_secret and not hmac.compare_digest(client_secret, cl_row["client_secret"]):
                    logger.warning("[oauth] POST /oauth/token 401 refresh invalid_client client_id=%s", trow["client_id"])
                    return JSONResponse(status_code=401, headers=NO_STORE_HEADERS, content={"error": "invalid_client"})

                conn.execute("UPDATE oauth_tokens SET revoked = 1 WHERE refresh_token = ?", (rt,))
                new_at = "nhat_" + secrets.token_urlsafe(32)
                new_rt = "nhrt_" + secrets.token_urlsafe(32)
                acc_exp = (now_dt + timedelta(seconds=ACCESS_TOKEN_TTL_SECONDS)).replace(microsecond=0).isoformat()
                ref_exp = (now_dt + timedelta(seconds=REFRESH_TOKEN_TTL_SECONDS)).replace(microsecond=0).isoformat()

                conn.execute(
                    """
                    INSERT INTO oauth_tokens (
                        access_token, refresh_token, client_id, scope, resource,
                        expires_at, refresh_expires_at, revoked, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (new_at, new_rt, trow["client_id"], trow["scope"], trow["resource"], acc_exp, ref_exp, now_iso),
                )

            logger.info("[oauth] POST /oauth/token 200 REFRESHED client_id=%s token_prefix=%s", trow["client_id"], new_at[:12])
            return JSONResponse(
                status_code=200,
                headers=NO_STORE_HEADERS,
                content={
                    "access_token": new_at,
                    "token_type": "Bearer",
                    "expires_in": ACCESS_TOKEN_TTL_SECONDS,
                    "refresh_token": new_rt,
                    "scope": trow["scope"],
                },
            )

        logger.warning("[oauth] POST /oauth/token 400 unsupported_grant_type grant_type=%r keys=%s", grant_type, sorted(params.keys()))
        return JSONResponse(status_code=400, headers=NO_STORE_HEADERS, content={"error": "unsupported_grant_type"})

    @router.post("/oauth/revoke")
    async def revoke_token(request: Request) -> JSONResponse:
        form = await request.form()
        tok = str(form.get("token") or "").strip()
        if tok:
            with db_session(db_path) as conn:
                conn.execute(
                    "UPDATE oauth_tokens SET revoked = 1 WHERE access_token = ? OR refresh_token = ?",
                    (tok, tok),
                )
        return JSONResponse(status_code=200, content={"revoked": True})

    return router
