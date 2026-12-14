# Nihongo Hub — AI 协同日语学习与熟练度管理系统

内置 **JLPT N5–N1 全量词汇（10,645 词）+ 语法（955 条）+ 4 大速查参考表**，以 **FSRS-4.5 遗忘曲线 + 教育学跨日毕业规则**为内核，通过 **MCP（Streamable HTTP + Stdio）与 REST API 双协议**打通 Codex、Claude、Gemini / Antigravity 等各类 AI 工具。

## 核心特性

- **N5–N1 全量知识基座 + 10 类知识结构**：支持词汇 (`vocab`)、动词详解 (`verb`)、语法文型 (`grammar`)、固定短语 (`expression`)、近义词语感辨析 (`nuance`)、敬语三态 (`keigo`)、外来语词源 (`katakana`)、数量词 (`counter`)、专有名词 (`proper_noun`) 及疑问解构本 (`question`)。
- **跨 AI 自动化采集与入库**：随时将遇到的日语截图、长难句或疑问发给 Codex / Claude / Gemini，AI 调用 `tool_ingest_study_notes` 自动去重、激活内置词条、补充例句并返回结构化回执（已学会词条再次遗忘支持 `mark_confused=true` 一键回炉）。
- **FSRS-4.5 遗忘曲线 + 教育学毕业规则**：6 档状态机（`unseen → inbox → learning → reviewing → familiar → mastered`），默认需同时满足连对 ≥ 4 次、跨 ≥ 3 个自然日、FSRS 稳定性 ≥ 21 天、正确率 ≥ 80% 才自动毕业，已学会词条保留 10% 低频防遗忘抽检。
- **Web + AI 对话双模式考卷**：既可在 Web 端一键按 FSRS 生成并作答（客观题即时判分，主观题支持自评或交由外部 AI 精批），也可由 AI 直接出卷并调用 `tool_submit_exam_grading` 批改回写熟练度。
- **开箱即用的群晖 NAS / Docker 部署**：内置 `Dockerfile`、`docker-compose.yml` 与可选 `NIHONGO_API_KEY` 鉴权保护。

## 快速启动

### 方式 1：本机 Python 运行

```bash
pip install -r requirements.txt
python -m app.seed.importer
uvicorn app.main:app --host 0.0.0.0 --port 8765
```

Windows 用户可直接双击 `start.bat` 或运行 `.\start.ps1`。

启动后访问：
- Web 控制台与互动答题本：`http://localhost:8765`
- MCP Streamable HTTP 端点：`http://localhost:8765/mcp`
- OpenAPI Swagger 文档：`http://localhost:8765/docs`

### 方式 2：Docker / 群晖 NAS 部署

```bash
cp .env.example .env
# 按需修改 .env 中的 NIHONGO_PUBLIC_URL 与 NIHONGO_API_KEY
docker compose up -d --build
```

## 跨 AI 工具接入（Codex / Claude / Gemini）

打开 Web 端「⚡ 跨 AI 接入中心」可直接一键复制当前服务对应的 MCP 配置与提示词：

- **Streamable HTTP MCP**（推荐，本机与 NAS/公网域名通用）：连接 `https://<your-domain>/mcp`（如启用 `NIHONGO_API_KEY`，配置请求头 `X-API-Key` 或 `Authorization: Bearer <key>`）。
- **本机 Stdio MCP**：运行 `python -m app.mcp_server`；若服务端部署在 NAS 或云端，只需在 `env` 中配置 `NIHONGO_API_URL=https://<your-domain>` 和 `NIHONGO_API_KEY` 即可透明代理。

## 开源数据声明

详见 [NOTICE.md](NOTICE.md)。
