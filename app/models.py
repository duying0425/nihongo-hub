from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field

ItemType = Literal[
    "vocab",
    "verb",
    "grammar",
    "expression",
    "nuance",
    "keigo",
    "katakana",
    "counter",
    "proper_noun",
    "question",
]

MasteryStatus = Literal[
    "unseen",
    "inbox",
    "learning",
    "reviewing",
    "familiar",
    "mastered",
]

JLPTLevel = Literal["N5", "N4", "N3", "N2", "N1", "CUSTOM", ""]

QuestionType = Literal[
    "single_choice",
    "reading",
    "kanji",
    "conjugation",
    "fill_blank",
    "reorder",
    "translation",
    "sentence_correction",
    "short_answer",
]

RecallDepth = Literal["recognition", "production"]


class ExampleSentence(BaseModel):
    ja: str
    furigana: str = ""
    zh: str = ""
    source: str = ""


class KnowledgeItemInput(BaseModel):
    item_type: ItemType = "vocab"
    term: str = Field(..., min_length=1, description="日语词条、语法名、辨析标题或疑问标题")
    reading: str = Field("", description="假名读音")
    jlpt_level: str = Field("", description="N5/N4/N3/N2/N1/CUSTOM")
    pos: str = Field("", description="词性或语法类别，如 名/形1/动1自/语法")
    meaning_zh: str = Field("", description="中文核心含义")
    meaning_en: str = Field("", description="英文释义（可选）")
    explanation: str = Field("", description="详细讲解、接续规则、辨析说明或答疑结论")
    examples: list[ExampleSentence | str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(
        default_factory=dict,
        description="类型专属字段，如 verb_group/transitivity/pair_word/structure/common_mistake/teineigo/kenjougo/sonkeigo/etymology_lang/compared_items",
    )
    personal_note: str = Field("", description="个人备注或记忆技巧")
    mark_confused: bool = Field(
        False,
        description="如果该词条原本已掌握，但本次用户表示不认识或与记忆冲突，设为 true 以触发回炉复习",
    )
    initial_status: MasteryStatus | None = Field(
        None,
        description="可选指定初始状态（默认新采集进入 inbox）",
    )


class QuestionNoteInput(BaseModel):
    title: str = Field(..., min_length=1, description="疑问/错题简短标题")
    source_sentence: str = Field("", description="遇到的原句或截图文字")
    doubt_point: str = Field("", description="用户不懂或与记忆冲突的点")
    ai_resolution: str = Field("", description="AI 给出的清晰解答结论")
    jlpt_level: str = Field("", description="相关等级")
    tags: list[str] = Field(default_factory=list)
    related_terms: list[str] = Field(default_factory=list, description="关联的单词或语法词形")


class IngestRequest(BaseModel):
    source_ai: str = Field("external_ai", description="来源工具，如 codex / claude / gemini / antigravity / web")
    raw_input: str = Field(..., min_length=1, description="用户原始发送的日语文本、截图转录或问题")
    summary: str = Field("", description="AI 对本次提取的一句话总结")
    items: list[KnowledgeItemInput] = Field(default_factory=list)
    questions: list[QuestionNoteInput] = Field(default_factory=list)


class KnowledgeUpdateRequest(BaseModel):
    term: str | None = None
    reading: str | None = None
    jlpt_level: str | None = None
    pos: str | None = None
    meaning_zh: str | None = None
    meaning_en: str | None = None
    explanation: str | None = None
    examples: list[ExampleSentence | str] | None = None
    tags: list[str] | None = None
    extra: dict[str, Any] | None = None
    personal_note: str | None = None
    status: MasteryStatus | None = None


class StatusUpdateRequest(BaseModel):
    status: MasteryStatus | None = None
    personal_note: str | None = None
    append_note: bool = True


class QuickReviewRequest(BaseModel):
    rating: int = Field(..., ge=1, le=4, description="1=忘了/答错, 2=勉强想起, 3=正常答对, 4=秒答熟练")
    recall_depth: RecallDepth = "production"
    note: str = ""
    source: str = "flashcard"


class ExamQuestionCreate(BaseModel):
    question_type: QuestionType = "single_choice"
    recall_depth: RecallDepth | None = None
    prompt: str = Field(..., min_length=1)
    context_ja: str = ""
    options: list[str] = Field(default_factory=list)
    correct_answer: str = ""
    acceptable_answers: list[str] = Field(default_factory=list)
    explanation: str = ""
    knowledge_item_ids: list[int] = Field(default_factory=list)


class ExamCreateRequest(BaseModel):
    title: str = Field(..., min_length=1)
    description: str = ""
    source_ai: str = "external_ai"
    mode: str = "mixed"
    questions: list[ExamQuestionCreate] = Field(..., min_length=1)


class AutoExamRequest(BaseModel):
    title: str = ""
    count: int = Field(15, ge=1, le=60)
    jlpt_levels: list[str] = Field(default_factory=list)
    item_types: list[str] = Field(default_factory=list)
    item_ids: list[int] = Field(default_factory=list, description="可选：直接指定要考核的知识点 ID 列表（如错题专项复测）")
    focus_mode: Literal["balanced", "due_first", "weak_first", "new_first", "verb_drill", "grammar_drill"] = "balanced"
    include_mastered_spot_check: bool = True


class WebAnswerItem(BaseModel):
    question_id: int
    user_answer: str = ""
    self_rating: int | None = Field(None, ge=1, le=4, description="主观题可选自评 1-4")


class WebExamSubmitRequest(BaseModel):
    answers: list[WebAnswerItem]


class GradeQuestionResult(BaseModel):
    question_id: int | None = None
    order_no: int | None = None
    user_answer: str = ""
    is_correct: bool
    score: float | None = Field(None, ge=0.0, le=1.0)
    rating: int | None = Field(None, ge=1, le=4, description="FSRS 评级: 1=错, 2=勉强对, 3=正确, 4=熟练")
    ai_feedback: str = ""
    mistake_reason: str = ""


class ExamGradingRequest(BaseModel):
    graded_by: str = "external_ai"
    results: list[GradeQuestionResult] = Field(..., min_length=1)


class MasterySettingsUpdate(BaseModel):
    graduation_streak: int | None = Field(None, ge=1, le=20)
    graduation_distinct_days: int | None = Field(None, ge=1, le=14)
    graduation_stability_days: float | None = Field(None, ge=1.0, le=365.0)
    graduation_min_accuracy: float | None = Field(None, ge=0.5, le=1.0)
    desired_retention: float | None = Field(None, ge=0.7, le=0.98)
    mastered_spot_check_ratio: float | None = Field(None, ge=0.0, le=0.5)
    daily_exam_default_size: int | None = Field(None, ge=3, le=60)


class LessonPlanRequest(BaseModel):
    jlpt_level: str = Field(
        "auto",
        description="目标学习等级：N5 / N4 / N3 / N2 / N1 / auto（自动按当前活跃学习进度推荐最合适的下一级别）",
    )
    vocab_count: int = Field(6, ge=0, le=20, description="抽取未学新词+动词数量（优先高频）")
    grammar_count: int = Field(2, ge=0, le=10, description="抽取未学新语法数量（尽量按同主题成组抽取便于对比）")
    focus: Literal["balanced", "grammar_focus", "vocab_focus", "verb_focus", "topic"] = "balanced"
    topic: str = Field("", description="可选主题关键词（如 原因 / 逆接 / 时间 / 推测 / 敬语 / 职场 / 感情）")
    include_review_bridge: bool = Field(True, description="是否附带 2~3 个已学/待巩固旧词条供串联进情景短文")
    source_ai: str = Field("external_ai", description="发起领学的 AI 客户端，如 gemini / claude / codex")


class LessonItemOutcome(BaseModel):
    item_id: int
    outcome: Literal["learned", "struggled", "already_known", "already_mastered", "skip"] = "learned"
    personal_note: str = ""
    extra_examples: list[ExampleSentence | str] = Field(default_factory=list)


class LessonCompleteRequest(BaseModel):
    source_ai: str = Field("external_ai", description="完成领学的 AI 客户端")
    summary: str = Field("", description="本课学习总结或老师点评")
    dialogue_ja: str = Field("", description="本课串联新词与语法的情景短文或对话（可选保存供回顾）")
    item_outcomes: list[LessonItemOutcome] = Field(
        default_factory=list,
        description="逐项记录掌握结果；若留空则默认将本课全部新知识点标记为 learned 进入次日 FSRS 巩固队列",
    )
