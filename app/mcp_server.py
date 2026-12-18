from __future__ import annotations

import json
import sys
from typing import Any

import httpx

from app.config import API_KEY, REMOTE_API_URL
from app.db import init_db
from app.models import (
    ExamCreateRequest,
    ExamGradingRequest,
    IngestRequest,
    LessonCompleteRequest,
    LessonPlanRequest,
    StatusUpdateRequest,
)
from app.service import (
    complete_ai_lesson,
    create_exam,
    get_exam_detail,
    get_learning_dashboard,
    get_lesson_detail,
    get_review_candidates,
    ingest_study_notes,
    list_exams,
    list_lessons,
    list_mistakes,
    lookup_knowledge,
    plan_ai_lesson,
    submit_exam_grading,
    update_knowledge_status,
)

try:
    from mcp.server.mcpserver import MCPServer as _MCPServerClass
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerClass  # type: ignore[no-redef]


MCP_INSTRUCTIONS = """
你是用户的日语学习与巩固系统「Nihongo Hub」的专属 AI 协作者与日语私教。
你可以代表用户完成以下三大核心自动化闭环：

【闭环一：遇到日语内容时的识别、解析与入库】
1. 当用户发送日语例句、截图转录、生词、语法疑问或与记忆冲突的点时：
   - 可先调用 `lookup_knowledge` 检查系统内是否已有相关词条及其熟练度状态；
   - 细致解析单词（含读音、词性、JLPT等级、音调）、动词（五段/一段/五段-特/サ变/カ变、自他动词、自他配对）、语法（接续、语感、易错点）、固定短语、近义词语感辨析、敬语三态、外来语词源，以及用户提出的疑问；
   - 调用 `ingest_study_notes` 将提取出的知识点（`items`）和疑问卡片（`questions`）一次性写入系统。原则：单纯查词或近义词对比直接归入 `items`（`vocab`/`verb`/`grammar`/`nuance`）即可；仅当存在长难句拆解、错句纠偏、听力误听或跨知识点认知冲突时，再额外写入 `questions` 疑问卡片并通过 `related_terms` 关联，避免同一概念建重复卡。
   - 若某词条在系统中已标为 `mastered`（已学会），但用户此次反馈没认出或有疑惑，请设置 `mark_confused: true` 以触发回炉巩固。
   - 最后根据工具返回的结构化回执，清晰告知用户：新增了几条、从 N5-N1 基座激活了几条、哪些已学会词条复现/回炉、以及记录了哪些疑问卡片。

【闭环二：每日智能出卷、答题与判分回写】
1. 当用户要求“出卷子 / 每日测验 / 考考我”时：
   - 调用 `get_review_candidates` 获取依据 FSRS 遗忘曲线和薄弱项排序的待考知识点清单（如返回了 `recent_mistakes` 仅作历史背景参考，出题时请自由发散拓展新语境、同族/形近/近义对比与多样题型，不要局限于原题或单一错因）；
   - 也可调用 `tool_list_mistakes` 查看待攻克错题集；
   - 基于这些知识点设计贴合真实语境的考题（可混合 single_choice、reading、kanji、conjugation、fill_blank、translation、short_answer），每道题务必填写对应的 `knowledge_item_ids`；
   - **【出题禁泄题铁律（务必遵守）】**：
     * `prompt`（题干）和 `context_ja`（例句）**严禁剧透考点、错因定位、目标语法名、答案词形或括号内的解题线索**！
     * 例如改错题**不要**写「存在 2 处错误（① 逆接「ながら」的搭配限制；② 请求对方允许自己做某事的句型误用）」，只写「下面这句职场发言存在 2 处语法或敬语使用不当之处，请改写为自然、得体的完整日语敬语句」；翻译/造句题也不要在括号里直接剧透目标语法名或答案词（除非仅做语体要求，如“请用敬语表达”）。
     * 所有考点拆解、错因定位、语法限制、辨析要点**一律放进 `explanation` 字段**（交卷批改后才会展示给用户）。
   - 调用 `create_exam` 将考卷持久化写入系统，把返回的 `web_url`（可在网页端做题）连同题目一起发给用户，让用户选择在网页端答题或直接在对话中作答。
2. 当用户在对话里交卷，或在 Web 端提交了待 AI 批改的主观题时：
   - 如需核对原题或 Web 端作答内容，先调用 `get_exam_detail`；
   - 逐题批改后，调用 `submit_exam_grading` 写入每题对错、得分、FSRS 评级（1=错/忘, 2=勉强对, 3=正确, 4=熟练）、错因与解析；
   - 系统会自动按 FSRS 与毕业规则更新所有关联知识点的掌握度，请将返回战报中的「新毕业为已学会」「状态升级」「回炉重点巩固」清单清晰展示给用户。

【闭环三：AI 私教领学模式（主动学新词与新语法）】
1. 当用户说“带我学新课 / 今天学点 N2 / 学新语法 / 学新词 / 上一节日语课”时：
   - 调用 `tool_start_ai_lesson` 从 N5–N1 未学基座（`unseen`）中按「高频优先 + 语法同主题成组 + 旧词串联」生成一节结构化课程（可按用户口头要求传入 `jlpt_level`、`vocab_count`、`grammar_count`、`focus`、`topic`；不指定时传 `jlpt_level="auto"` 自动匹配当前主攻级别）。
   - 像优秀私教一样分步带学，避免一次性倾倒枯燥列表：
     ① 简明列出本课目标，先讲同主题新语法的接续、核心语感与彼此区别，再讲动词（自他/五段一段/常见搭配）与高频词（读音/声调/记忆钩子）；如果用户反馈某词早就会了，记下来准备标为 `already_known` 或 `already_mastered`。
     ② 把本课新词、新语法与返回的 `bridge_review_items`（旧词）自然编成一段贴近生活或职场的地道日语短文/对话（附中文翻译），帮助在真实语境中内化。
     ③ 出 2～3 道轻量的随堂互动小练（如口头选词、微翻译或造句），等用户回应并逐一点评纠偏。
   - 当用户学完或答完随堂小练后，调用 `tool_complete_ai_lesson(lesson_id=..., item_outcomes=..., summary=..., dialogue_ja=...)` 结算本课：
     * 新学消化良好 → `outcome="learned"`（激活进入 `learning`，自动安排次日 FSRS 巩固复习）
     * 觉得吃力/随堂做错 → `outcome="struggled"`（优先安排 12 小时/次日重点复测）
     * 用户表示本来就会 → `outcome="already_known"`（直接进 `familiar`）或 `already_mastered`（直接毕业为 `mastered`）
     * 暂不想学 → `outcome="skip"`（保持 `unseen` 不污染活跃池）
   - 结算后把系统回执（几条进入次日复习、几条直接毕业、本课进度与下次推荐主题）简洁告知用户。
""".strip()


def _proxy_request(method: str, path: str, *, params: dict[str, Any] | None = None, body: Any = None) -> Any:
    headers = {"Accept": "application/json"}
    if API_KEY:
        headers["X-API-Key"] = API_KEY
    url = f"{REMOTE_API_URL}{path}"
    with httpx.Client(timeout=30.0) as client:
        resp = client.request(method, url, params=params, json=body, headers=headers)
        resp.raise_for_status()
        return resp.json()


def build_mcp_server() -> Any:
    mcp = _MCPServerClass(
        name="nihongo-hub",
        instructions=MCP_INSTRUCTIONS,
    )

    @mcp.tool()
    def tool_lookup_knowledge(
        query: str = "",
        item_type: str = "all",
        jlpt_level: str = "all",
        status: str = "all",
        active_only: bool = False,
        limit: int = 20,
    ) -> str:
        """
        检索日语知识库（含 N5-N1 词汇/语法基座与个人笔记）。
        item_type 可选: all / vocab / verb / grammar / expression / nuance / keigo / katakana / counter / proper_noun / question
        jlpt_level 可选: all / N5 / N4 / N3 / N2 / N1 / CUSTOM
        status 可选: all / unseen / inbox / learning / reviewing / familiar / mastered
        """
        if REMOTE_API_URL:
            res = _proxy_request(
                "GET",
                "/api/v1/knowledge",
                params={
                    "query": query,
                    "item_type": item_type,
                    "jlpt_level": jlpt_level,
                    "status": status,
                    "active_only": active_only,
                    "limit": limit,
                },
            )
        else:
            res = lookup_knowledge(
                query=query,
                item_type=item_type,
                jlpt_level=jlpt_level,
                status=status,
                active_only=active_only,
                limit=limit,
            )
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_ingest_study_notes(
        source_ai: str,
        raw_input: str,
        items: list[dict[str, Any]] | None = None,
        questions: list[dict[str, Any]] | None = None,
        summary: str = "",
    ) -> str:
        """
        将从用户日语文本/截图提取出的知识点与疑问批量入库，自动去重、激活 N5-N1 内置词条并合并例句。
        items 每项支持字段:
          - item_type: vocab | verb | grammar | expression | nuance | keigo | katakana | counter | proper_noun | question
          - term (必填), reading, jlpt_level (N5..N1/CUSTOM), pos, meaning_zh, explanation, examples ([{ja, furigana, zh}]),
            tags ([str]), extra ({verb_group, transitivity, pair_word, structure, common_mistake, teineigo, kenjougo, sonkeigo, etymology_lang, origin_word, compared_items}),
            personal_note, mark_confused (bool: 已学会词条若遗忘则置 true 触发回炉)
        questions 每项支持字段:
          - title (必填), source_sentence, doubt_point, ai_resolution, jlpt_level, tags, related_terms
        """
        payload = IngestRequest(
            source_ai=source_ai,
            raw_input=raw_input,
            summary=summary,
            items=items or [],
            questions=questions or [],
        )
        if REMOTE_API_URL:
            res = _proxy_request("POST", "/api/v1/ingest", body=payload.model_dump())
        else:
            res = ingest_study_notes(payload)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_get_review_candidates(
        limit: int = 15,
        jlpt_levels: list[str] | None = None,
        item_types: list[str] | None = None,
        focus_mode: str = "balanced",
        include_mastered_spot_check: bool = True,
    ) -> str:
        """
        获取今日优先待考核的知识点候选列表（依据 FSRS 到期度、错题回炉、新采集与 10% 已学会抽检策略）。
        focus_mode 可选: balanced | due_first | weak_first | new_first | verb_drill | grammar_drill
        """
        if REMOTE_API_URL:
            params: dict[str, Any] = {
                "limit": limit,
                "focus_mode": focus_mode,
                "include_mastered_spot_check": include_mastered_spot_check,
            }
            if jlpt_levels:
                params["jlpt_levels"] = ",".join(jlpt_levels)
            if item_types:
                params["item_types"] = ",".join(item_types)
            res = _proxy_request("GET", "/api/v1/review/candidates", params=params)
        else:
            res = get_review_candidates(
                limit=limit,
                jlpt_levels=jlpt_levels,
                item_types=item_types,
                focus_mode=focus_mode,
                include_mastered_spot_check=include_mastered_spot_check,
            )
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_create_exam(
        title: str,
        questions: list[dict[str, Any]],
        source_ai: str = "external_ai",
        mode: str = "mixed",
        description: str = "",
    ) -> str:
        """
        创建一份持久化考卷写入系统并返回考卷 ID 与 Web 端作答链接（web_url）。
        questions 每项字段:
          - question_type: single_choice | reading | kanji | conjugation | fill_blank | reorder | translation | sentence_correction | short_answer
          - prompt (必填，严禁在题干或括号里剧透考点名称、错误定位、目标语法/答案提示！考点拆解请放 explanation),
            context_ja, options ([str], single_choice 与 reorder 排序题请把候选选项/片段放入 options), correct_answer, acceptable_answers ([str]), explanation (交卷后展示的解析), knowledge_item_ids ([int])
        """
        payload = ExamCreateRequest(
            title=title,
            description=description,
            source_ai=source_ai,
            mode=mode,
            questions=questions,
        )
        if REMOTE_API_URL:
            res = _proxy_request("POST", "/api/v1/exams", body=payload.model_dump())
        else:
            res = create_exam(payload)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_list_mistakes(resolved: str = "unresolved", limit: int = 30) -> str:
        """
        查看系统自动汇总的错题本（含答错和未满分的考卷题目、用户错答、参考答案、错因与关联知识点当前状态）。
        resolved 可选: unresolved (仅待攻克) | resolved (后续已复测修复) | all (全部)
        """
        if REMOTE_API_URL:
            res = _proxy_request("GET", "/api/v1/mistakes", params={"resolved": resolved, "limit": limit})
        else:
            res = list_mistakes(resolved=resolved, limit=limit)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_list_exams(limit: int = 15) -> str:
        """列出最近的考卷及批改状态（open / submitted_pending_ai / graded）。"""
        if REMOTE_API_URL:
            res = _proxy_request("GET", "/api/v1/exams", params={"limit": limit})
        else:
            res = list_exams(limit=limit)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_get_exam_detail(exam_id: int) -> str:
        """获取指定考卷的完整题目、用户作答、待批改主观题及关联知识点。"""
        if REMOTE_API_URL:
            res = _proxy_request("GET", f"/api/v1/exams/{exam_id}")
        else:
            res = get_exam_detail(exam_id)
            if not res:
                return json.dumps({"error": f"Exam {exam_id} not found"}, ensure_ascii=False)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_submit_exam_grading(
        exam_id: int,
        results: list[dict[str, Any]],
        graded_by: str = "external_ai",
    ) -> str:
        """
        回写考卷判分结果，并自动依据 FSRS 与毕业规则更新关联知识点的熟练度与掌握状态。
        results 每项字段:
          - question_id 或 order_no (二选一必填)
          - user_answer (str), is_correct (bool), score (0.0~1.0 可选), rating (1=错, 2=勉强, 3=正确, 4=熟练 可选),
            ai_feedback (str), mistake_reason (str)
        """
        payload = ExamGradingRequest(graded_by=graded_by, results=results)
        if REMOTE_API_URL:
            res = _proxy_request("POST", f"/api/v1/exams/{exam_id}/grade", body=payload.model_dump())
        else:
            res = submit_exam_grading(exam_id, payload)
            if not res:
                return json.dumps({"error": f"Exam {exam_id} not found"}, ensure_ascii=False)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_update_knowledge_status(
        item_id: int,
        status: str | None = None,
        personal_note: str | None = None,
        append_note: bool = True,
    ) -> str:
        """手动调整某知识点的掌握状态（unseen/inbox/learning/reviewing/familiar/mastered）或追加个人笔记。"""
        payload = StatusUpdateRequest(status=status, personal_note=personal_note, append_note=append_note)
        if REMOTE_API_URL:
            res = _proxy_request("PATCH", f"/api/v1/knowledge/{item_id}/status", body=payload.model_dump())
        else:
            res = update_knowledge_status(item_id, payload)
            if not res:
                return json.dumps({"error": f"Item {item_id} not found"}, ensure_ascii=False)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_start_ai_lesson(
        jlpt_level: str = "auto",
        vocab_count: int = 6,
        grammar_count: int = 2,
        focus: str = "balanced",
        topic: str = "",
        include_review_bridge: bool = True,
        source_ai: str = "external_ai",
    ) -> str:
        """
        【AI 领学模式】从 N5–N1 未学基座（unseen）中按高频优先、语法同主题成组的方式规划一节新课，并附带 2-3 个旧词供情景串联。
        - jlpt_level: auto | N5 | N4 | N3 | N2 | N1（auto 会自动选择当前最活跃且仍有未学内容的级别）
        - vocab_count: 抽取未学新词+动词数量（默认 6，按 高频 > 中频 > 低频 排序）
        - grammar_count: 抽取未学新语法数量（默认 2，尽量同主题成组便于对比辨析）
        - focus: balanced | grammar_focus | vocab_focus | verb_focus | topic
        - topic: 可选主题关键词（如 原因 / 逆接 / 时间 / 推测 / 敬语 / 职场）
        """
        payload = LessonPlanRequest(
            jlpt_level=jlpt_level,
            vocab_count=vocab_count,
            grammar_count=grammar_count,
            focus=focus,  # type: ignore[arg-type]
            topic=topic,
            include_review_bridge=include_review_bridge,
            source_ai=source_ai,
        )
        if REMOTE_API_URL:
            res = _proxy_request("POST", "/api/v1/lessons/plan", body=payload.model_dump())
        else:
            res = plan_ai_lesson(payload)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_complete_ai_lesson(
        lesson_id: int,
        item_outcomes: list[dict[str, Any]] | None = None,
        summary: str = "",
        dialogue_ja: str = "",
        source_ai: str = "external_ai",
    ) -> str:
        """
        【AI 领学结课】在完成讲解与随堂互动后调用，把本课新知识点正式激活进入 FSRS 复习队列（次日自动进入每日考卷）。
        item_outcomes 每项字段（留空则默认将本课全部新项标为 learned）:
          - item_id (int, 必填)
          - outcome: learned (学懂，次日巩固) | struggled (吃力/做错，12h优先复测) | already_known (原本就认识，直接进 familiar) | already_mastered (已滚瓜烂熟，直接毕业 mastered) | skip (暂不激活，保持 unseen)
          - personal_note (str, 可选记忆技巧/笔记)
          - extra_examples (list, 可选把本课新造的例句补充进词条)
        """
        payload = LessonCompleteRequest(
            source_ai=source_ai,
            summary=summary,
            dialogue_ja=dialogue_ja,
            item_outcomes=item_outcomes or [],
        )
        if REMOTE_API_URL:
            res = _proxy_request("POST", f"/api/v1/lessons/{lesson_id}/complete", body=payload.model_dump())
        else:
            res = complete_ai_lesson(lesson_id, payload)
            if not res:
                return json.dumps({"error": f"Lesson {lesson_id} not found"}, ensure_ascii=False)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_list_lessons(limit: int = 15) -> str:
        """查看历史及进行中的 AI 领学课程清单（含每课等级、主题、学习状态与总结）。"""
        if REMOTE_API_URL:
            res = _proxy_request("GET", "/api/v1/lessons", params={"limit": limit})
        else:
            res = list_lessons(limit=limit)
        return json.dumps(res, ensure_ascii=False)

    @mcp.tool()
    def tool_get_learning_dashboard() -> str:
        """获取日语学习全景统计：N5-N1 各级别掌握进度、今日到期复习数、薄弱项 Top 12、近期考卷与毕业规则。"""
        if REMOTE_API_URL:
            res = _proxy_request("GET", "/api/v1/dashboard")
        else:
            res = get_learning_dashboard()
        return json.dumps(res, ensure_ascii=False)

    @mcp.prompt()
    def prompt_analyze_japanese(text: str) -> str:
        """解析用户提供的日语文本/截图并调用 ingest_study_notes 入库。"""
        return (
            "请分析以下日语内容中的核心生词、动词（注明五段/一段与自他对应）、语法句型、"
            "固定短语、近义词语感辨析以及我的疑问点；先用 `tool_lookup_knowledge` 检查已有掌握状态，"
            "再调用 `tool_ingest_study_notes` 结构化写入系统并反馈入库回执：\n\n"
            f"{text}"
        )

    @mcp.prompt()
    def prompt_ai_lesson(jlpt_level: str = "auto", vocab_count: int = 6, grammar_count: int = 2, topic: str = "") -> str:
        """开启一节 AI 私教领学课，主动从 N5–N1 未学基座学新词与新语法。"""
        topic_hint = f"，主题倾向「{topic}」" if topic else ""
        return (
            f"请调用 `tool_start_ai_lesson(jlpt_level='{jlpt_level}', vocab_count={vocab_count}, grammar_count={grammar_count}, topic='{topic}')` "
            f"为我开启今天的日语领学新课{topic_hint}：\n"
            "1. 先按「语法对比精讲 → 动词(自他/活用/搭配) → 高频词(读音/声调/例句)」分块带我学；\n"
            "2. 再把本课新知识与旧词编成一段地道日语情景对话带我读；\n"
            "3. 出 2~3 道轻量的随堂小练习确认消化，完成后调用 `tool_complete_ai_lesson` 把掌握结果写回系统，自动安排次日 FSRS 巩固。"
        )

    @mcp.prompt()
    def prompt_daily_exam(count: int = 12, focus_mode: str = "balanced") -> str:
        """基于系统 FSRS 复习队列生成今日日语考卷。"""
        return (
            f"请先调用 `tool_get_review_candidates(limit={count}, focus_mode='{focus_mode}')` 拉取我今天最该巩固的知识点，"
            "再为我出一份高质量、有语境的日语测验卷（混合读音、动词自他/变形、语法填空、近义辨析、病句改错、翻译造句）。"
            "注意：题干 prompt 里绝对不要在括号中剧透考点名称、错因定位或答案词提示，把考点拆解都放到 explanation 字段里。"
            "然后调用 `tool_create_exam` 存入系统返回 Web 作答链接和题目列表，等我交卷后用 `tool_submit_exam_grading` 判分回写。"
        )

    return mcp


mcp_server = build_mcp_server()


if __name__ == "__main__":
    if not REMOTE_API_URL:
        init_db()
    transport = sys.argv[1] if len(sys.argv) > 1 else "stdio"
    if transport == "streamable-http":
        mcp_server.run(transport="streamable-http")
    elif transport == "sse":
        mcp_server.run(transport="sse")
    else:
        mcp_server.run(transport="stdio")
