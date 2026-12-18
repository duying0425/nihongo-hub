/* Nihongo Hub Frontend SPA */

const STATUS_LABELS = {
  unseen: "未激活基座",
  inbox: "新收录",
  learning: "学习中",
  reviewing: "巩固中",
  familiar: "较熟悉",
  mastered: "已学会",
};

const TYPE_LABELS = {
  vocab: "词汇",
  verb: "动词",
  grammar: "语法",
  expression: "固定短语",
  nuance: "语感辨析",
  keigo: "敬语",
  katakana: "外来语",
  counter: "数量词",
  proper_noun: "专有名词",
  question: "疑问本",
};

const QTYPE_LABELS = {
  single_choice: "单选题",
  reading: "写假名读音",
  kanji: "写日语汉字",
  conjugation: "动词活用变形",
  fill_blank: "语法/语境填空",
  reorder: "排序题",
  translation: "中译日 / 翻译",
  sentence_correction: "改错题",
  short_answer: "主观辨析 / 造句",
};

const state = {
  view: "dashboard",
  kbOffset: 0,
  kbLimit: 30,
  kbTotal: 0,
  selectedItemId: null,
  currentExam: null,
  draftAnswers: {},
  draftSelfRatings: {},
  mistakeFilter: "unresolved",
  lastMistakesData: null,
  references: null,
  activeRefKey: "verb_conjugation",
  apiKey: localStorage.getItem("nihongo_api_key") || "",
};

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function apiFetch(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (state.apiKey) headers["X-API-Key"] = state.apiKey;
  const resp = await fetch(path, { ...options, headers });
  if (resp.status === 401) {
    if (!apiFetch._prompting) {
      apiFetch._prompting = true;
      const entered = prompt("此 Nihongo Hub 实例已启用 API Key 保护，请输入 NIHONGO_API_KEY（将保存在本机浏览器）：", state.apiKey);
      apiFetch._prompting = false;
      if (entered && entered.trim()) {
        state.apiKey = entered.trim();
        localStorage.setItem("nihongo_api_key", state.apiKey);
        return apiFetch(path, options);
      }
    }
    showToast("需要配置正确的 API Key（点击左下角 🔑 API Key 配置）");
    throw new Error("Unauthorized");
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `HTTP ${resp.status}`);
  }
  return data;
}

function statusBadge(status) {
  return `<span class="badge b-${esc(status)}">${esc(STATUS_LABELS[status] || status)}</span>`;
}

function typeBadge(t) {
  return `<span class="badge b-type">${esc(TYPE_LABELS[t] || t)}</span>`;
}

function levelBadge(lvl) {
  if (!lvl) return "";
  return `<span class="badge b-level">${esc(lvl)}</span>`;
}

function copyText(text, label = "已复制到剪贴板") {
  navigator.clipboard.writeText(text).then(() => showToast(label)).catch(() => showToast("复制失败，请手动选中复制"));
}

/* ---------- Navigation & Hash Routing ---------- */
function switchView(viewName, updateHash = true) {
  state.view = viewName;
  document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
  const target = document.getElementById(`view-${viewName}`);
  if (target) target.classList.add("active");

  document.querySelectorAll("#mainNav .nav-item").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === viewName);
  });

  if (updateHash && !location.hash.startsWith("#exam/")) {
    history.replaceState(null, "", `#${viewName}`);
  }

  if (viewName === "dashboard") loadDashboard();
  else if (viewName === "knowledge") loadKnowledgeList();
  else if (viewName === "exams") {
    document.getElementById("examHubContainer").classList.remove("hidden");
    document.getElementById("examBookletContainer").classList.add("hidden");
    loadExamList();
  } else if (viewName === "mistakes") loadMistakes();
  else if (viewName === "inbox") loadCaptures();
  else if (viewName === "references") loadReferences();
  else if (viewName === "integrations") loadIntegrations();
}

function handleHashRoute() {
  const h = location.hash || "#dashboard";
  if (h.startsWith("#exam/")) {
    const id = parseInt(h.slice(6), 10);
    if (!Number.isNaN(id)) {
      switchView("exams", false);
      openExamBooklet(id);
      return;
    }
  }
  const view = h.replace(/^#/, "") || "dashboard";
  if (["dashboard", "knowledge", "exams", "mistakes", "inbox", "references", "integrations"].includes(view)) {
    switchView(view, false);
  } else {
    switchView("dashboard", false);
  }
}

/* ---------- Dashboard ---------- */
async function loadDashboard() {
  try {
    const data = await apiFetch("/api/v1/dashboard");
    const t = data.totals;
    document.getElementById("navActiveCount").textContent = t.active_learning_pool;
    document.getElementById("navPendingExams").textContent = t.pending_exams;
    document.getElementById("navMistakesCount").textContent = t.unresolved_mistakes ?? 0;

    document.getElementById("dashboardKpis").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">全量知识库 (N5–N1 + 个人)</div>
        <div class="kpi-value">${t.all_knowledge.toLocaleString()}</div>
        <div class="kpi-sub">活跃学习池 ${t.active_learning_pool} 条</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">今日到期复习</div>
        <div class="kpi-value warn">${t.due_today}</div>
        <div class="kpi-sub">新收录待测 ${t.inbox} 条</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">已学会（毕业）</div>
        <div class="kpi-value ok">${t.mastered}</div>
        <div class="kpi-sub">活跃池掌握率 ${t.active_learning_pool ? Math.round((100 * t.mastered) / t.active_learning_pool) : 0}%</div>
      </div>
      <div class="kpi-card" style="cursor:pointer" onclick="location.hash='#mistakes'">
        <div class="kpi-label">待攻克错题</div>
        <div class="kpi-value" style="color:var(--ng)">${t.unresolved_mistakes ?? 0}</div>
        <div class="kpi-sub">点击进入错题本 →</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">今日完成复习题次</div>
        <div class="kpi-value accent">${t.reviews_today}</div>
        <div class="kpi-sub">AI 采集 ${t.captures_total} 次 · 待办卷 ${t.pending_exams} 份</div>
      </div>
    `;

    // Level progress
    document.getElementById("levelProgressList").innerHTML = data.level_breakdown
      .map((lv) => {
        const mPct = lv.total ? (100 * lv.mastered) / lv.total : 0;
        const aPct = lv.total ? (100 * lv.in_progress) / lv.total : 0;
        return `
          <div class="level-row" onclick="jumpToLevel('${esc(lv.lvl)}')">
            <div class="level-top">
              <strong>${esc(lv.lvl)}</strong>
              <span class="muted">已学会 ${lv.mastered} · 学习中 ${lv.in_progress} · 共 ${lv.total} 条</span>
            </div>
            <div class="level-bar">
              <div class="bar-mastered" style="width:${Math.min(100, mPct).toFixed(2)}%"></div>
              <div class="bar-active" style="width:${Math.min(100 - mPct, aPct).toFixed(2)}%"></div>
            </div>
          </div>
        `;
      })
      .join("");

    // Settings
    const s = data.mastery_settings;
    document.getElementById("settingsForm").innerHTML = `
      <label><span>毕业连续答对次数 (streak)</span><input class="input" type="number" id="setStreak" value="${s.graduation_streak}" min="1" max="20" /></label>
      <label><span>毕业跨自然日数 (days)</span><input class="input" type="number" id="setDays" value="${s.graduation_distinct_days}" min="1" max="14" /></label>
      <label><span>FSRS 记忆稳定性门槛 (天)</span><input class="input" type="number" step="0.5" id="setStab" value="${s.graduation_stability_days}" min="1" max="365" /></label>
      <label><span>最低正确率门槛 (0.5–1.0)</span><input class="input" type="number" step="0.05" id="setAcc" value="${s.graduation_min_accuracy}" min="0.5" max="1.0" /></label>
      <label><span>FSRS 目标保留率 (默认 0.90)</span><input class="input" type="number" step="0.01" id="setRet" value="${s.desired_retention}" min="0.7" max="0.98" /></label>
      <label><span>已学会防遗忘抽检比例</span><input class="input" type="number" step="0.05" id="setSpot" value="${s.mastered_spot_check_ratio}" min="0" max="0.5" /></label>
    `;

    // Weak items with instant flashcard rating
    const weakEl = document.getElementById("weakItemsList");
    if (!data.weak_items.length) {
      weakEl.innerHTML = `<div class="empty-state">太棒了，当前没有积压的薄弱词条！</div>`;
    } else {
      weakEl.innerHTML = data.weak_items
        .map(
          (it) => `
          <div class="list-row">
            <div style="min-width:0; flex:1; cursor:pointer" onclick="jumpToItem(${it.id})">
              <div>
                <strong class="jp" style="font-size:16px">${esc(it.term)}</strong>
                ${it.reading && it.reading !== it.term ? `<span class="muted">（${esc(it.reading)}）</span>` : ""}
                ${levelBadge(it.jlpt_level)} ${statusBadge(it.status)}
              </div>
              <div class="muted" style="margin-top:2px">
                ${esc(it.meaning_zh || "暂无释义")} · 熟练度 ${it.proficiency_score} · 连对 ${it.streak}
                ${it.lapse_count ? `· 回炉 ${it.lapse_count} 次` : ""}
              </div>
            </div>
            <div class="rating-btns">
              <button class="btn btn-sm btn-danger" title="1=忘了/答错" onclick="quickRateItem(${it.id}, 1)">忘</button>
              <button class="btn btn-sm btn-warn" title="2=勉强想起" onclick="quickRateItem(${it.id}, 2)">勉</button>
              <button class="btn btn-sm btn-secondary" title="3=记得" onclick="quickRateItem(${it.id}, 3)">记</button>
              <button class="btn btn-sm btn-ok" title="4=秒答熟练" onclick="quickRateItem(${it.id}, 4)">熟</button>
            </div>
          </div>
        `
        )
        .join("");
    }

    // Recent exams
    const exEl = document.getElementById("recentExamsList");
    if (!data.recent_exams.length) {
      exEl.innerHTML = `<div class="empty-state">还没有考卷，点击右上角一键生成，或让 Claude / Codex / Gemini 为你出卷！</div>`;
    } else {
      exEl.innerHTML = data.recent_exams
        .map(
          (ex) => `
          <div class="list-row clickable" onclick="openExamByHash(${ex.id})">
            <div>
              <strong>#${ex.id} ${esc(ex.title)}</strong>
              <div class="muted">来源：${esc(ex.source_ai)} · ${ex.total_questions} 题 · ${esc(ex.created_at.slice(0, 10))}</div>
            </div>
            <div>
              ${
                ex.status === "graded"
                  ? `<span class="badge b-mastered">${ex.score_percent ?? 0} 分</span>`
                  : ex.status === "submitted_pending_ai"
                  ? `<span class="badge b-learning">待 AI 精批</span>`
                  : `<span class="badge b-reviewing">待作答</span>`
              }
            </div>
          </div>
        `
        )
        .join("");
    }

    // Recent AI lessons
    const lesEl = document.getElementById("recentLessonsList");
    if (lesEl) {
      const lessons = data.recent_lessons || [];
      if (!lessons.length) {
        lesEl.innerHTML = `<div class="muted" style="font-size:13px">暂无课程记录：直接对 Gemini / Claude 说「今天带我学一节 N3/N2 新课」即可开课！</div>`;
      } else {
        lesEl.innerHTML = lessons
          .slice(0, 5)
          .map(
            (ls) => `
            <div class="list-row clickable" onclick="openLessonDetail(${ls.id})">
              <div>
                <strong>${esc(ls.title)}</strong>
                <div class="muted">来源：${esc(ls.source_ai)} · ${ls.item_count} 个新知识点 · ${esc((ls.created_at || "").slice(0, 10))}</div>
              </div>
              <div>
                ${
                  ls.status === "completed"
                    ? `<span class="badge b-mastered">已结课</span>`
                    : `<span class="badge b-learning">学习中</span>`
                }
              </div>
            </div>
          `
          )
          .join("");
      }
    }

    // Recently graduated
    const gradEl = document.getElementById("recentGraduatedList");
    gradEl.innerHTML = data.recently_graduated.length
      ? data.recently_graduated
          .map(
            (it) =>
              `<span class="chip jp" onclick="jumpToItem(${it.id})">✓ ${esc(it.term)}${it.reading && it.reading !== it.term ? `(${esc(it.reading)})` : ""}</span>`
          )
          .join("")
      : `<span class="muted">暂无记录</span>`;
  } catch (err) {
    showToast(`加载总览失败：${err.message}`);
  }
}

window.jumpToLevel = function (lvl) {
  document.getElementById("kbLevel").value = lvl;
  document.getElementById("kbStatus").value = "all";
  state.kbOffset = 0;
  switchView("knowledge");
};

window.jumpToItem = async function (id) {
  document.getElementById("lessonModal")?.classList.add("hidden");
  switchView("knowledge");
  await selectKnowledgeItem(id);
};

window.openLessonDetail = async function (lessonId) {
  const modal = document.getElementById("lessonModal");
  const titleEl = document.getElementById("lessonModalTitle");
  const bodyEl = document.getElementById("lessonModalBody");
  if (!modal || !bodyEl) return;
  try {
    const ls = await apiFetch(`/api/v1/lessons/${lessonId}`);
    titleEl.textContent = ls.title || `Lesson #${lessonId}`;
    const outcomeMap = {};
    (ls.outcomes || []).forEach((o) => {
      outcomeMap[o.item_id] = o.outcome;
    });
    const outcomeLabel = {
      learned: "已学（入巩固）",
      struggled: "吃力（优先复测）",
      already_known: "原本熟悉",
      already_mastered: "直接毕业",
      skip: "跳过",
    };
    bodyEl.innerHTML = `
      <div class="muted" style="font-size:13px">
        等级：${levelBadge(ls.jlpt_level)} · 状态：${ls.status === "completed" ? `<span class="badge b-mastered">已结课</span>` : `<span class="badge b-learning">学习中</span>`} · 来源：${esc(ls.source_ai)}
      </div>
      ${ls.summary ? `<div class="info-box"><strong>课程总结：</strong><div style="margin-top:4px;white-space:pre-wrap">${esc(ls.summary)}</div></div>` : ""}
      ${ls.dialogue_ja ? `<div class="info-box"><strong>情景短文 / 对话：</strong><div class="jp" style="margin-top:6px;white-space:pre-wrap;line-height:1.8">${esc(ls.dialogue_ja)}</div></div>` : ""}
      <div>
        <strong>本课新知识点（${(ls.items || []).length} 条，点击查看详情）：</strong>
        <div class="stack-list" style="margin-top:8px">
          ${(ls.items || [])
            .map(
              (it) => `
              <div class="list-row clickable" onclick="jumpToItem(${it.id})">
                <div>
                  <strong class="jp">${esc(it.term)}</strong>
                  ${it.reading && it.reading !== it.term ? `<span class="muted">（${esc(it.reading)}）</span>` : ""}
                  <span class="muted">· ${esc(it.meaning_zh || "")}</span>
                </div>
                <div>
                  ${outcomeMap[it.id] ? `<span class="badge b-reviewing">${esc(outcomeLabel[outcomeMap[it.id]] || outcomeMap[it.id])}</span>` : ""}
                  ${statusBadge(it.status)}
                </div>
              </div>
            `
            )
            .join("")}
        </div>
      </div>
    `;
    modal.classList.remove("hidden");
  } catch (err) {
    showToast(`加载课程详情失败：${err.message}`);
  }
};

window.quickRateItem = async function (id, rating) {
  try {
    const res = await apiFetch(`/api/v1/knowledge/${id}/review`, {
      method: "POST",
      body: JSON.stringify({ rating, recall_depth: "production", source: "flashcard" }),
    });
    const tr = res.transition;
    showToast(`${res.item.term}：${tr.reason}`);
    if (state.view === "dashboard") loadDashboard();
    if (state.selectedItemId === id) selectKnowledgeItem(id);
    if (state.view === "knowledge") loadKnowledgeList();
  } catch (err) {
    showToast(`评分失败：${err.message}`);
  }
};

/* ---------- Knowledge Explorer ---------- */
async function loadKnowledgeList() {
  const q = document.getElementById("kbSearch").value.trim();
  const itemType = document.getElementById("kbType").value;
  const level = document.getElementById("kbLevel").value;
  const statusSel = document.getElementById("kbStatus").value;
  const sortBy = document.getElementById("kbSort").value;

  const params = new URLSearchParams({
    query: q,
    item_type: itemType,
    jlpt_level: level,
    sort_by: sortBy,
    limit: String(state.kbLimit),
    offset: String(state.kbOffset),
  });
  if (statusSel === "active_only") {
    params.set("active_only", "true");
    params.set("status", "all");
  } else {
    params.set("status", statusSel);
  }

  try {
    const data = await apiFetch(`/api/v1/knowledge?${params.toString()}`);
    state.kbTotal = data.total;
    const page = Math.floor(state.kbOffset / state.kbLimit) + 1;
    const totalPages = Math.max(1, Math.ceil(data.total / state.kbLimit));
    document.getElementById("kbCountInfo").textContent = `共匹配 ${data.total.toLocaleString()} 条（第 ${page}/${totalPages} 页）`;
    document.getElementById("kbPageNum").textContent = `${page} / ${totalPages}`;
    document.getElementById("btnKbPrev").disabled = state.kbOffset <= 0;
    document.getElementById("btnKbNext").disabled = state.kbOffset + state.kbLimit >= data.total;

    const wrap = document.getElementById("kbTableWrap");
    if (!data.items.length) {
      wrap.innerHTML = `<div class="empty-state">未找到匹配知识点。试试将状态切为「全部（含未激活 N5-N1）」或换关键词。</div>`;
      return;
    }

    wrap.innerHTML = data.items
      .map(
        (it) => `
        <div class="kb-row ${state.selectedItemId === it.id ? "selected" : ""}" onclick="selectKnowledgeItem(${it.id})">
          <div class="kb-row-top">
            <div>
              <span class="kb-term">${esc(it.term)}</span>
              ${it.reading && it.reading !== it.term ? `<span class="kb-reading">${esc(it.reading)}</span>` : ""}
            </div>
            <div style="display:flex; gap:5px; align-items:center; flex-shrink:0">
              ${levelBadge(it.jlpt_level)}
              ${typeBadge(it.item_type)}
              ${statusBadge(it.status)}
            </div>
          </div>
          <div class="kb-meaning">${esc(it.meaning_zh || it.explanation || "（无释义）")}</div>
        </div>
      `
      )
      .join("");
  } catch (err) {
    showToast(`查询知识库失败：${err.message}`);
  }
}

window.selectKnowledgeItem = async function (id) {
  state.selectedItemId = id;
  document.querySelectorAll(".kb-row").forEach((el) => el.classList.remove("selected"));
  try {
    const it = await apiFetch(`/api/v1/knowledge/${id}`);
    renderItemDetail(it);
  } catch (err) {
    showToast(`加载详情失败：${err.message}`);
  }
};

function renderItemDetail(it) {
  const pane = document.getElementById("kbDetailPane");
  const ex = it.extra || {};
  const examples = it.examples || [];
  const tags = it.tags || [];

  let extraHtml = "";
  if (it.item_type === "verb") {
    extraHtml = `
      <div class="detail-box">
        <h4>动词详解属性</h4>
        <div>分类：<strong>${esc(ex.verb_group || it.pos || "—")}</strong> ｜ 自他：<strong>${esc(ex.transitivity || "—")}</strong> ${ex.pair_word ? `｜ 自他对应：<strong>↔ ${esc(ex.pair_word)}</strong>` : ""}</div>
      </div>`;
  } else if (it.item_type === "grammar") {
    extraHtml = `
      <div class="detail-box">
        <h4>语法结构与要点</h4>
        ${ex.structure ? `<div><strong>接续：</strong><span class="jp">${esc(ex.structure)}</span></div>` : ""}
        ${ex.usage_note ? `<div style="margin-top:6px"><strong>使用注意：</strong>${esc(ex.usage_note)}</div>` : ""}
        ${ex.common_mistake ? `<div style="margin-top:6px; color:var(--ng)"><strong>易错陷阱：</strong>${esc(ex.common_mistake)}</div>` : ""}
        ${ex.memory_tip ? `<div style="margin-top:6px; color:var(--ok)"><strong>记忆技巧：</strong>${esc(ex.memory_tip)}</div>` : ""}
      </div>`;
  } else if (it.item_type === "keigo") {
    extraHtml = `
      <div class="detail-box">
        <h4>敬语三态</h4>
        <div>丁寧語：<strong>${esc(ex.teineigo || "—")}</strong></div>
        <div>謙譲語（自谦）：<strong>${esc(ex.kenjougo || "—")}</strong></div>
        <div>尊敬語（尊敬）：<strong>${esc(ex.sonkeigo || "—")}</strong></div>
      </div>`;
  } else if (it.item_type === "katakana" && (ex.origin_word || ex.etymology_lang)) {
    extraHtml = `
      <div class="detail-box">
        <h4>外来语词源</h4>
        <div>${esc(ex.etymology_lang || "")}：<strong>${esc(ex.origin_word || "")}</strong></div>
      </div>`;
  } else if (it.item_type === "question") {
    extraHtml = `
      <div class="detail-box">
        <h4>原句与疑问解构</h4>
        ${ex.source_sentence ? `<div class="jp"><strong>原句：</strong>${esc(ex.source_sentence)}</div>` : ""}
        ${ex.doubt_point ? `<div style="margin-top:6px"><strong>困惑点：</strong>${esc(ex.doubt_point)}</div>` : ""}
        ${ex.ai_resolution ? `<div style="margin-top:6px"><strong>解答：</strong>${esc(ex.ai_resolution)}</div>` : ""}
      </div>`;
  } else if (ex.pitch_accent) {
    extraHtml = `<div class="muted" style="margin-top:6px">音调：${esc(ex.pitch_accent)} ${ex.frequency_tier ? `｜ 频度：${esc(ex.frequency_tier)}` : ""}</div>`;
  }

  pane.innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:10px;">
      <div>
        <div class="detail-title">${esc(it.term)}</div>
        <div style="margin-top:4px; display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
          ${it.reading ? `<span class="jp" style="font-size:16px; color:var(--indigo)">${esc(it.reading)}</span>` : ""}
          ${levelBadge(it.jlpt_level)}
          ${typeBadge(it.item_type)}
          ${it.pos ? `<span class="badge b-level">${esc(it.pos)}</span>` : ""}
          ${statusBadge(it.status)}
        </div>
      </div>
      <div style="display:flex; gap:6px;">
        <button class="btn btn-sm btn-ghost" onclick="openEditModal(${it.id})">编辑</button>
      </div>
    </div>

    <div style="margin-top:12px; font-size:15.5px; font-weight:600;">${esc(it.meaning_zh || "（尚未填写中文释义）")}</div>
    ${it.meaning_en ? `<div class="muted">${esc(it.meaning_en)}</div>` : ""}
    ${extraHtml}

    ${it.explanation ? `<div class="detail-box"><h4>详细解析</h4><div style="white-space:pre-wrap">${esc(it.explanation)}</div></div>` : ""}
    ${it.personal_note ? `<div class="detail-box"><h4>个人笔记</h4><div style="white-space:pre-wrap">${esc(it.personal_note)}</div></div>` : ""}

    ${
      examples.length
        ? `<div class="detail-box">
            <h4>例句</h4>
            ${examples
              .map(
                (e) => `<div class="example-item">
                  <div class="jp">${esc(e.ja || "")}</div>
                  ${e.zh ? `<div class="muted">${esc(e.zh)}</div>` : ""}
                </div>`
              )
              .join("")}
          </div>`
        : ""
    }

    ${
      (it.linked_items && it.linked_items.length) || (it.referenced_by && it.referenced_by.length)
        ? `<div class="detail-box">
            <h4>双向关联知识与历史疑问</h4>
            ${
              it.linked_items && it.linked_items.length
                ? `<div style="margin-bottom:8px">
                    <div class="muted" style="margin-bottom:4px">本条关联的核心词条 / 语法：</div>
                    <div class="chip-wrap">
                      ${it.linked_items
                        .map(
                          (li) =>
                            `<span class="chip jp" onclick="jumpToItem(${li.id})">${typeBadge(li.item_type)} ${esc(li.term)}${li.reading && li.reading !== li.term ? `(${esc(li.reading)})` : ""} · ${esc(STATUS_LABELS[li.status] || li.status)}</span>`
                        )
                        .join("")}
                    </div>
                  </div>`
                : ""
            }
            ${
              it.referenced_by && it.referenced_by.length
                ? `<div>
                    <div class="muted" style="margin-bottom:4px">关联到本词条的辨析卡 / 历史疑问：</div>
                    <div class="stack-list" style="gap:6px">
                      ${it.referenced_by
                        .map(
                          (rb) =>
                            `<div class="list-row clickable" style="padding:8px 10px" onclick="jumpToItem(${rb.id})">
                              <div style="min-width:0; flex:1">
                                <div>${typeBadge(rb.item_type)} <strong class="jp">${esc(rb.term)}</strong></div>
                                ${rb.meaning_zh ? `<div class="muted" style="margin-top:2px">${esc(rb.meaning_zh)}</div>` : ""}
                              </div>
                              ${statusBadge(rb.status)}
                            </div>`
                        )
                        .join("")}
                    </div>
                  </div>`
                : ""
            }
          </div>`
        : ""
    }

    <div class="detail-box">
      <h4>FSRS 熟练度与状态控制</h4>
      <div class="fsrs-grid">
        <div class="fsrs-cell"><div class="val">${it.proficiency_score}</div><div class="lbl">熟练度(0-100)</div></div>
        <div class="fsrs-cell"><div class="val">${it.fsrs_stability}天</div><div class="lbl">稳定性 S</div></div>
        <div class="fsrs-cell"><div class="val">${it.streak}次</div><div class="lbl">连续答对</div></div>
        <div class="fsrs-cell"><div class="val">${it.distinct_correct_days}天</div><div class="lbl">跨日正确</div></div>
      </div>
      <div class="muted" style="margin-top:8px">
        累计测验 ${it.review_count} 次（对 ${it.correct_count} / 错 ${it.wrong_count} / 回炉 ${it.lapse_count}）
        ${it.next_review_at ? `｜ 下次复习：${esc(it.next_review_at.slice(0, 10))}` : ""}
      </div>

      <div style="margin-top:12px; display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
        <span class="muted">闪卡自测：</span>
        <button class="btn btn-sm btn-danger" onclick="quickRateItem(${it.id}, 1)">1 忘了</button>
        <button class="btn btn-sm btn-warn" onclick="quickRateItem(${it.id}, 2)">2 勉强</button>
        <button class="btn btn-sm btn-secondary" onclick="quickRateItem(${it.id}, 3)">3 记得</button>
        <button class="btn btn-sm btn-ok" onclick="quickRateItem(${it.id}, 4)">4 熟练</button>
      </div>
      <div style="margin-top:10px; display:flex; gap:6px; flex-wrap:wrap;">
        ${it.status === "unseen" ? `<button class="btn btn-sm btn-primary" onclick="setItemStatus(${it.id}, 'inbox')">＋ 激活加入学习</button>` : ""}
        ${it.status !== "mastered" ? `<button class="btn btn-sm btn-ok" onclick="setItemStatus(${it.id}, 'mastered')">✓ 直接标为已学会</button>` : `<button class="btn btn-sm btn-warn" onclick="setItemStatus(${it.id}, 'learning')">↺ 回炉重新学习</button>`}
      </div>
    </div>

    ${tags.length ? `<div class="chip-wrap" style="margin-top:10px">${tags.map((t) => `<span class="badge b-level">#${esc(t)}</span>`).join("")}</div>` : ""}
  `;
}

window.setItemStatus = async function (id, newStatus) {
  try {
    await apiFetch(`/api/v1/knowledge/${id}/status`, {
      method: "PATCH",
      body: JSON.stringify({ status: newStatus }),
    });
    showToast(`已将状态调整为「${STATUS_LABELS[newStatus] || newStatus}」`);
    await selectKnowledgeItem(id);
    loadKnowledgeList();
  } catch (err) {
    showToast(`更新状态失败：${err.message}`);
  }
};

/* ---------- Add / Edit Item Modal ---------- */
function openAddModal() {
  document.getElementById("itemModalTitle").textContent = "新增知识点";
  document.getElementById("fItemId").value = "";
  document.getElementById("itemForm").reset();
  document.getElementById("fStatus").value = "inbox";
  document.getElementById("itemModal").classList.remove("hidden");
}

window.openEditModal = async function (id) {
  const it = await apiFetch(`/api/v1/knowledge/${id}`);
  document.getElementById("itemModalTitle").textContent = `编辑知识点 #${id}`;
  document.getElementById("fItemId").value = String(id);
  document.getElementById("fItemType").value = it.item_type;
  document.getElementById("fJlptLevel").value = it.jlpt_level || "CUSTOM";
  document.getElementById("fStatus").value = it.status === "unseen" ? "inbox" : it.status;
  document.getElementById("fTerm").value = it.term || "";
  document.getElementById("fReading").value = it.reading || "";
  document.getElementById("fPos").value = it.pos || "";
  document.getElementById("fMeaningZh").value = it.meaning_zh || "";
  document.getElementById("fExplanation").value = it.explanation || "";
  document.getElementById("fExamples").value = (it.examples || [])
    .map((e) => (e.zh ? `${e.ja} | ${e.zh}` : e.ja))
    .join("\n");
  document.getElementById("fTags").value = (it.tags || []).join(", ");
  document.getElementById("fNote").value = it.personal_note || "";
  document.getElementById("itemModal").classList.remove("hidden");
};

function closeItemModal() {
  document.getElementById("itemModal").classList.add("hidden");
}

async function handleSaveItem(ev) {
  ev.preventDefault();
  const id = document.getElementById("fItemId").value;
  const exLines = document
    .getElementById("fExamples")
    .value.split("\n")
    .map((l) => l.trim())
    .filter(Boolean)
    .map((l) => {
      const [ja, zh] = l.split("|").map((x) => x.trim());
      return { ja, zh: zh || "", furigana: "", source: "manual" };
    });
  const tags = document
    .getElementById("fTags")
    .value.split(/[,，]/)
    .map((t) => t.trim())
    .filter(Boolean);

  const payload = {
    item_type: document.getElementById("fItemType").value,
    term: document.getElementById("fTerm").value.trim(),
    reading: document.getElementById("fReading").value.trim(),
    jlpt_level: document.getElementById("fJlptLevel").value,
    pos: document.getElementById("fPos").value.trim(),
    meaning_zh: document.getElementById("fMeaningZh").value.trim(),
    explanation: document.getElementById("fExplanation").value.trim(),
    examples: exLines,
    tags,
    personal_note: document.getElementById("fNote").value.trim(),
  };

  try {
    let saved;
    if (id) {
      payload.status = document.getElementById("fStatus").value;
      saved = await apiFetch(`/api/v1/knowledge/${id}`, { method: "PATCH", body: JSON.stringify(payload) });
      showToast("知识点已更新");
    } else {
      payload.initial_status = document.getElementById("fStatus").value;
      saved = await apiFetch("/api/v1/knowledge", { method: "POST", body: JSON.stringify(payload) });
      showToast("新知识点已入库");
    }
    closeItemModal();
    if (state.view === "knowledge") {
      loadKnowledgeList();
      selectKnowledgeItem(saved.id);
    } else {
      loadDashboard();
    }
  } catch (err) {
    showToast(`保存失败：${err.message}`);
  }
}

/* ---------- Exams & Interactive Booklet ---------- */
async function loadExamList() {
  try {
    const exams = await apiFetch("/api/v1/exams?limit=40");
    const el = document.getElementById("examListContainer");
    if (!exams.length) {
      el.innerHTML = `<div class="empty-state">暂无考卷。可使用上方按钮一键生成，或让外部 AI 工具通过 MCP 推送定制考卷。</div>`;
      return;
    }
    el.innerHTML = exams
      .map(
        (ex) => `
        <div class="list-row clickable" onclick="openExamByHash(${ex.id})">
          <div>
            <strong>#${ex.id} ${esc(ex.title)}</strong>
            <div class="muted">
              来源：${esc(ex.source_ai)} · 模式：${esc(ex.mode)} · 共 ${ex.total_questions} 题 · 创建于 ${esc(ex.created_at.replace("T", " ").slice(0, 16))}
            </div>
          </div>
          <div style="display:flex; gap:8px; align-items:center;">
            ${
              ex.status === "graded"
                ? `<span class="badge b-mastered">得分 ${ex.score_percent ?? 0}%（${ex.correct_questions}/${ex.total_questions}）</span>`
                : ex.status === "submitted_pending_ai"
                ? `<span class="badge b-learning">已交卷 · 待 AI 批主观题</span>`
                : `<span class="badge b-reviewing">待作答 →</span>`
            }
          </div>
        </div>
      `
      )
      .join("");
  } catch (err) {
    showToast(`加载考卷列表失败：${err.message}`);
  }
}

window.openExamByHash = function (id) {
  location.hash = `#exam/${id}`;
};

async function generateAutoExam(quick = false) {
  const mode = quick ? "balanced" : document.getElementById("autoExamMode").value;
  const count = quick ? 12 : parseInt(document.getElementById("autoExamCount").value, 10) || 12;
  const lvl = quick ? "" : document.getElementById("autoExamLevel").value;
  const spot = quick ? true : document.getElementById("autoExamSpotCheck").checked;

  try {
    const exam = await apiFetch("/api/v1/exams/auto", {
      method: "POST",
      body: JSON.stringify({
        count,
        focus_mode: mode,
        jlpt_levels: lvl ? [lvl] : [],
        include_mastered_spot_check: spot,
      }),
    });
    showToast(`已生成考卷 #${exam.id}（${exam.total_questions} 题）`);
    location.hash = `#exam/${exam.id}`;
  } catch (err) {
    showToast(`生成考卷失败：${err.message}`);
  }
}

async function openExamBooklet(examId) {
  document.getElementById("examHubContainer").classList.add("hidden");
  const container = document.getElementById("examBookletContainer");
  container.classList.remove("hidden");
  container.innerHTML = `<div class="card empty-state">正在加载考卷 #${examId}...</div>`;

  try {
    const exam = await apiFetch(`/api/v1/exams/${examId}`);
    state.currentExam = exam;
    state.draftAnswers = {};
    state.draftSelfRatings = {};
    for (const q of exam.questions) {
      if (q.user_answer) state.draftAnswers[q.id] = q.user_answer;
      if (q.rating) state.draftSelfRatings[q.id] = q.rating;
    }
    renderExamBooklet();
  } catch (err) {
    container.innerHTML = `<div class="card empty-state">加载考卷失败：${esc(err.message)}</div>`;
  }
}

function normalizeChoiceStr(str) {
  return String(str ?? "")
    .normalize("NFKC")
    .trim()
    .replace(/\s+/g, " ")
    .toLowerCase();
}

function matchOptionAnswer(opt, idx, answer) {
  const ans = normalizeChoiceStr(answer);
  if (!ans) return false;
  const normOpt = normalizeChoiceStr(opt);
  if (ans === normOpt) return true;
  const letter = String.fromCharCode(65 + idx).toLowerCase();
  const num = String(idx + 1);
  if (ans === letter || ans === num) return true;
  const variants = [
    `${letter}.${normOpt}`,
    `${letter}. ${normOpt}`,
    `${letter}、${normOpt}`,
    `${letter}:${normOpt}`,
    `${letter}: ${normOpt}`,
    `${letter}(${normOpt})`,
    `${letter} (${normOpt})`,
    `${num}.${normOpt}`,
    `${num}. ${normOpt}`,
    `${num}、${normOpt}`,
    `${num}(${normOpt})`,
    `${num} (${normOpt})`,
  ];
  return variants.includes(ans);
}

function isSinglePickOptionsQuestion(q, isObj) {
  if (!Array.isArray(q.options) || !q.options.length) return false;
  if (q.question_type === "single_choice") return true;
  if (!isObj) return false;
  const corr = String(q.correct_answer ?? "").trim();
  if (corr) {
    return q.options.some((opt, idx) => matchOptionAnswer(opt, idx, corr));
  }
  if (q.question_type === "reorder") {
    const text = `${q.prompt || ""} ${q.context_ja || ""}`;
    return /★|选出|选择|哪一项|哪一个/.test(text);
  }
  return true;
}

function renderExamBooklet() {
  const exam = state.currentExam;
  const container = document.getElementById("examBookletContainer");
  const isGraded = exam.status === "graded";
  const isPendingAi = exam.status === "submitted_pending_ai";
  const summary = exam.summary || {};

  let reportHtml = "";
  if (isGraded || isPendingAi) {
    const gradList = (summary.graduated || []).map((g) => `<span class="badge b-mastered">🎓 毕业：${esc(g.label)}</span>`).join(" ");
    const upList = (summary.upgraded || []).map((u) => `<span class="badge b-reviewing">⬆ ${esc(u.label)} (${u.from}→${u.to})</span>`).join(" ");
    const lapList = (summary.lapsed || []).map((l) => `<span class="badge b-learning">🔁 回炉：${esc(l.label)}</span>`).join(" ");
    const pendingNos = summary.pending_subjective_order_nos || [];

    reportHtml = `
      <div class="report-banner">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
          <div>
            <h2>${isGraded ? `考卷批改完成 · 得分 ${exam.score_percent ?? 0}%（${exam.correct_questions}/${exam.total_questions}）` : `客观题已自动判分 · 另有第 ${pendingNos.join("、")} 题待 AI 精批`}</h2>
            <p class="muted" style="margin-top:4px">所有已批改题目已按 FSRS 遗忘曲线自动更新关联知识点熟练度。</p>
          </div>
          ${
            isPendingAi
              ? `<button class="btn btn-primary btn-sm" onclick="copyAiGradePrompt(${exam.id})">📋 复制提示词发给 AI 精批主观题</button>`
              : ""
          }
        </div>
        ${
          gradList || upList || lapList
            ? `<div class="chip-wrap" style="margin-top:12px">${gradList} ${upList} ${lapList}</div>`
            : ""
        }
      </div>
    `;
  }

  const questionsHtml = exam.questions
    .map((q) => {
      const val = state.draftAnswers[q.id] ?? "";
      const graded = q.graded_at !== null;
      const cardCls = graded ? (q.is_correct ? "is-ok" : "is-ng") : isPendingAi ? "is-pending" : "";
      const isObj = ["single_choice", "reading", "kanji", "conjugation", "fill_blank", "reorder"].includes(q.question_type);
      const hasOptions = Array.isArray(q.options) && q.options.length > 0;
      const useSinglePickOptions = isSinglePickOptionsQuestion(q, isObj);

      let inputHtml = "";
      if (useSinglePickOptions) {
        inputHtml = `<div class="options-list">
          ${q.options
            .map((opt, idx) => {
              const letter = String.fromCharCode(65 + idx);
              const sel = matchOptionAnswer(opt, idx, val);
              let extraCls = sel ? "selected" : "";
              if (graded) {
                if (matchOptionAnswer(opt, idx, q.correct_answer)) extraCls = "correct-opt";
                else if (sel && !q.is_correct) extraCls = "wrong-opt";
              }
              return `<div class="option-item ${extraCls}" onclick="${graded ? "" : `pickOption(${q.id}, ${idx})`}">
                <span class="opt-letter">${letter}</span>
                <span class="jp">${esc(opt)}</span>
              </div>`;
            })
            .join("")}
        </div>
        ${
          !graded
            ? `<div style="margin-top:8px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
                <span class="muted" style="font-size:12px">${
                  val
                    ? "再次点击已选项可取消选择；不会的题请直接留空，避免蒙对掩盖薄弱点"
                    : "不会的题请直接留空交卷（自动记入错题本与重点巩固，不靠蒙）"
                }</span>
                ${
                  val
                    ? `<button type="button" class="btn btn-sm btn-ghost" onclick="clearOption(${q.id})">✕ 取消选择（不会/留空）</button>`
                    : ""
                }
              </div>`
            : ""
        }`;
      } else if (isObj) {
        const bankHtml = hasOptions
          ? `<div class="option-bank">
              <div class="option-bank-head">
                <span class="muted">${q.question_type === "reorder" ? "候选片段（可点击按顺序填入，也可直接输入）：" : "候选参考项（点击填入）："}</span>
                ${
                  !graded && val
                    ? `<button type="button" class="btn btn-sm btn-ghost" onclick="clearOption(${q.id})">✕ 清空</button>`
                    : ""
                }
              </div>
              <div class="option-bank-chips">
                ${q.options
                  .map((opt, idx) => {
                    const letter = String.fromCharCode(65 + idx);
                    return `<button type="button" class="option-chip jp" ${graded ? "disabled" : ""} onclick="appendOptionFragment(${q.id}, ${idx})">
                      <span class="opt-letter">${letter}</span>
                      <span>${esc(opt)}</span>
                    </button>`;
                  })
                  .join("")}
              </div>
            </div>`
          : "";
        inputHtml = `${bankHtml}<input type="text" id="q-input-${q.id}" class="input full-width jp" style="font-size:16px" ${graded ? "disabled" : ""}
          value="${esc(val)}" placeholder="输入你的日语答案..." oninput="setDraftAnswer(${q.id}, this.value)" />`;
      } else {
        // Subjective: textarea + optional reveal reference & self-rate OR leave for AI
        const sr = state.draftSelfRatings[q.id];
        const refBankHtml = hasOptions
          ? `<div class="option-bank">
              <div class="option-bank-head"><span class="muted">参考候选片段：</span></div>
              <div class="option-bank-chips">
                ${q.options
                  .map((opt, idx) => {
                    const letter = String.fromCharCode(65 + idx);
                    return `<span class="option-chip readonly jp"><span class="opt-letter">${letter}</span><span>${esc(opt)}</span></span>`;
                  })
                  .join("")}
              </div>
            </div>`
          : "";
        inputHtml = `
          ${refBankHtml}
          <textarea class="textarea jp" rows="3" ${graded ? "disabled" : ""}
            placeholder="输入你的作答（交卷时可下方自评，也可留空自评后直接让 Claude / Codex / Gemini 精批）..."
            oninput="setDraftAnswer(${q.id}, this.value)">${esc(val)}</textarea>
          ${
            !graded
              ? `<div style="margin-top:10px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
                  <button type="button" class="btn btn-sm btn-ghost" onclick="toggleSubjRef(${q.id})">👁 查看参考要点并自评（可选）</button>
                  <div class="rating-btns">
                    <span class="muted">自评：</span>
                    ${[
                      [1, "1 不会", "btn-danger"],
                      [2, "2 勉强", "btn-warn"],
                      [3, "3 正确", "btn-secondary"],
                      [4, "4 地道", "btn-ok"],
                    ]
                      .map(
                        ([r, lbl, cls]) =>
                          `<button type="button" class="btn btn-sm ${sr === r ? "btn-primary" : cls}" onclick="setSelfRating(${q.id}, ${r})">${lbl}</button>`
                      )
                      .join("")}
                  </div>
                </div>
                <div id="subj-ref-${q.id}" class="detail-box hidden">
                  <strong>参考答案：</strong>${esc(q.correct_answer || "—")}<br/>
                  ${q.explanation ? `<span class="muted">${esc(q.explanation)}</span>` : ""}
                </div>`
              : ""
          }
        `;
      }

      let feedbackHtml = "";
      if (graded) {
        feedbackHtml = `<div class="feedback-box ${q.is_correct ? "ok" : "ng"}">
          <strong>${q.is_correct ? "✓ 正确" : "✕ 需巩固"}</strong>${q.graded_by ? `（批改：${esc(q.graded_by)}）` : ""}
          ${q.correct_answer ? `\n参考答案：${esc(q.correct_answer)}` : ""}
          ${q.ai_feedback ? `\n评语：${esc(q.ai_feedback)}` : ""}
          ${q.mistake_reason ? `\n错因：${esc(q.mistake_reason)}` : ""}
          ${q.explanation ? `\n解析：${esc(q.explanation)}` : ""}
        </div>`;
      } else if (isPendingAi) {
        feedbackHtml = (q.user_answer || "").trim()
          ? `<div class="feedback-box pending">⏳ 已保存你的作答，等待外部 AI 批改并回写。</div>`
          : `<div class="feedback-box pending">📝 此题尚未作答/批改，完成后可点击右侧提交，或发给外部 AI 批改。</div>`;
      }

      // Only reveal linked knowledge items AFTER grading so prompts don't leak answers during the exam
      const linkedHtml = graded
        ? (q.linked_items || [])
            .map((li) => `<span class="badge b-level" style="cursor:pointer" onclick="jumpToItem(${li.id})">${esc(li.term)} · ${esc(STATUS_LABELS[li.status] || li.status)}</span>`)
            .join(" ")
        : "";

      return `
        <article class="question-card ${cardCls}" id="q-card-${q.order_no}">
          <div class="q-head">
            <span class="q-num">第 ${q.order_no} 题</span>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <span class="badge b-type">${esc(QTYPE_LABELS[q.question_type] || q.question_type)}</span>
              ${q.recall_depth === "production" ? `<span class="badge b-inbox">主动产出</span>` : `<span class="badge b-level">识别选择</span>`}
            </div>
          </div>
          <div class="q-prompt">${esc(q.prompt)}</div>
          ${q.context_ja ? `<div class="q-context">${esc(q.context_ja)}</div>` : ""}
          ${inputHtml}
          ${feedbackHtml}
          ${linkedHtml ? `<div style="margin-top:10px; display:flex; gap:6px; flex-wrap:wrap; align-items:center;"><span class="muted">关联知识点：</span>${linkedHtml}</div>` : ""}
        </article>
      `;
    })
    .join("");

  const bubblesHtml = exam.questions
    .map((q) => {
      let cls = "";
      if (q.graded_at !== null) cls = q.is_correct ? "ok" : "ng";
      else if (isPendingAi) cls = "pending";
      else if (state.draftAnswers[q.id]) cls = "answered";
      return `<div class="bubble ${cls}" onclick="document.getElementById('q-card-${q.order_no}').scrollIntoView({behavior:'smooth', block:'center'})">${q.order_no}</div>`;
    })
    .join("");

  container.innerHTML = `
    <header class="page-header">
      <div>
        <p class="eyebrow">EXAM #${exam.id} · SOURCE: ${esc(exam.source_ai.toUpperCase())}</p>
        <h1>${esc(exam.title)}</h1>
        ${exam.description ? `<p class="muted" style="margin-top:4px">${esc(exam.description)}</p>` : ""}
      </div>
      <div class="header-actions">
        <button class="btn btn-ghost" onclick="backToExamHub()">← 返回考卷列表</button>
        <button class="btn btn-secondary" onclick="openExamBooklet(${exam.id})">刷新批改状态</button>
      </div>
    </header>

    ${reportHtml}

    <div class="booklet-grid">
      <div>${questionsHtml}</div>
      <aside class="card mark-rail">
        <h3>答题卡（解答用紙）</h3>
        <div class="muted" style="margin-top:4px">共 ${exam.total_questions} 题 · 点击题号跳转</div>
        <div class="bubble-grid" id="bubbleGrid">${bubblesHtml}</div>
        ${
          !isGraded
            ? `<button class="btn btn-primary full-width" onclick="submitCurrentWebExam()">提交并自动判分</button>
               <p class="muted" style="margin-top:8px; font-size:12px">客观题立即判分并更新熟练度；主观题如未自评，交卷后可一键交给外部 AI 精批。</p>`
            : `<button class="btn btn-secondary full-width" onclick="generateAutoExam(true)">再生成一套新巩固卷</button>`
        }
      </aside>
    </div>
  `;
}

window.backToExamHub = function () {
  location.hash = "#exams";
};

window.pickOption = function (qid, optIndex) {
  const q = state.currentExam.questions.find((x) => x.id === qid);
  if (!q) return;
  const picked = q.options[optIndex];
  if (matchOptionAnswer(picked, optIndex, state.draftAnswers[qid])) {
    delete state.draftAnswers[qid];
  } else {
    state.draftAnswers[qid] = picked;
  }
  renderExamBooklet();
};

window.appendOptionFragment = function (qid, optIndex) {
  const q = state.currentExam.questions.find((x) => x.id === qid);
  if (!q || !q.options) return;
  const frag = q.options[optIndex] || "";
  const cur = state.draftAnswers[qid] || "";
  state.draftAnswers[qid] = cur ? `${cur}${frag}` : frag;
  renderExamBooklet();
  const inp = document.getElementById(`q-input-${qid}`);
  if (inp) inp.focus();
};

window.clearOption = function (qid) {
  delete state.draftAnswers[qid];
  renderExamBooklet();
};

window.setDraftAnswer = function (qid, val) {
  state.draftAnswers[qid] = val;
  const q = state.currentExam.questions.find((x) => x.id === qid);
  if (q) {
    const bubbles = document.querySelectorAll("#bubbleGrid .bubble");
    const b = bubbles[q.order_no - 1];
    if (b) b.classList.toggle("answered", Boolean(val.trim()));
  }
};

window.setSelfRating = function (qid, rating) {
  state.draftSelfRatings[qid] = state.draftSelfRatings[qid] === rating ? undefined : rating;
  renderExamBooklet();
};

window.toggleSubjRef = function (qid) {
  const el = document.getElementById(`subj-ref-${qid}`);
  if (el) el.classList.toggle("hidden");
};

window.submitCurrentWebExam = async function () {
  const exam = state.currentExam;
  const answers = exam.questions.map((q) => ({
    question_id: q.id,
    user_answer: (state.draftAnswers[q.id] || "").trim(),
    self_rating: state.draftSelfRatings[q.id] ?? null,
  }));
  try {
    const updated = await apiFetch(`/api/v1/exams/${exam.id}/submit-web`, {
      method: "POST",
      body: JSON.stringify({ answers }),
    });
    state.currentExam = updated;
    renderExamBooklet();
    window.scrollTo({ top: 0, behavior: "smooth" });
    showToast("考卷已提交并完成判分与熟练度更新！");
  } catch (err) {
    showToast(`交卷失败：${err.message}`);
  }
};

window.copyAiGradePrompt = function (examId) {
  const txt = `我刚刚在 Nihongo Hub 提交了考卷 #${examId}（里面有主观题待批改）。请调用 nihongo-hub 的 tool_get_exam_detail(exam_id=${examId}) 查看我的作答，逐题精批后调用 tool_submit_exam_grading 回写成绩，并告诉我本次哪些知识点升级、毕业或回炉了。`;
  copyText(txt, "已复制给 AI 的精批指令！");
};

/* ---------- Mistakes Notebook ---------- */
async function loadMistakes() {
  try {
    const data = await apiFetch(`/api/v1/mistakes?resolved=${encodeURIComponent(state.mistakeFilter)}&limit=100`);
    state.lastMistakesData = data;
    document.getElementById("mCountUnresolved").textContent = data.unresolved_count;
    document.getElementById("mCountResolved").textContent = data.resolved_count;
    document.getElementById("navMistakesCount").textContent = data.unresolved_count;

    document.querySelectorAll("#mistakeTabs .tab").forEach((b) => {
      b.classList.toggle("active", b.dataset.resolved === state.mistakeFilter);
    });

    const el = document.getElementById("mistakesListContainer");
    if (!data.mistakes.length) {
      el.innerHTML = `<div class="card empty-state">${
        state.mistakeFilter === "unresolved"
          ? "当前没有待攻克的错题，继续保持！"
          : "暂无符合条件的错题记录。"
      }</div>`;
      return;
    }

    el.innerHTML = data.mistakes
      .map((m) => {
        const cardCls = m.is_resolved ? "resolved" : m.severity === "partial" ? "partial" : "";
        const statusPill = m.is_resolved
          ? `<span class="badge b-mastered">✓ 后续已复测修复</span>`
          : m.severity === "partial"
          ? `<span class="badge b-learning">🟡 瑕疵待打磨 (${Math.round((m.score || 0) * 100)}%)</span>`
          : `<span class="badge b-danger" style="background:var(--ng-bg);color:var(--ng)">✕ 答错待攻克</span>`;
        const linkedHtml = (m.linked_items || [])
          .map(
            (li) =>
              `<span class="chip jp" onclick="jumpToItem(${li.id})">${esc(li.term)}${li.reading && li.reading !== li.term ? `(${esc(li.reading)})` : ""} · ${esc(STATUS_LABELS[li.status] || li.status)} · ${li.proficiency_score}分</span>`
          )
          .join("");

        return `
          <article class="mistake-card ${cardCls}">
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:8px;">
              <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
                <strong style="cursor:pointer; color:var(--indigo)" onclick="openExamByHash(${m.exam_id})">考卷 #${m.exam_id} 第 ${m.order_no} 题</strong>
                <span class="badge b-type">${esc(QTYPE_LABELS[m.question_type] || m.question_type)}</span>
                ${statusPill}
              </div>
              <span class="muted">${esc((m.graded_at || "").replace("T", " ").slice(0, 16))} · 批改：${esc(m.graded_by || "system")}</span>
            </div>

            <div class="q-prompt" style="margin-bottom:8px">${esc(m.prompt)}</div>
            ${m.context_ja ? `<div class="q-context">${esc(m.context_ja)}</div>` : ""}
            ${
              Array.isArray(m.options) && m.options.length
                ? `<div class="mistake-options">
                    ${m.options
                      .map((opt, idx) => {
                        const letter = String.fromCharCode(65 + idx);
                        const isRightOpt = matchOptionAnswer(opt, idx, m.correct_answer);
                        const isWrongUserOpt = !isRightOpt && matchOptionAnswer(opt, idx, m.user_answer);
                        const cls = isRightOpt ? "is-right" : isWrongUserOpt ? "is-wrong" : "";
                        return `<span class="mistake-opt-pill jp ${cls}"><strong>${letter}.</strong> ${esc(opt)}</span>`;
                      })
                      .join("")}
                  </div>`
                : ""
            }

            <div class="ans-compare">
              <div class="ans-box wrong"><strong>你的作答：</strong><span class="jp">${esc(m.user_answer || "（未作答）")}</span></div>
              <div class="ans-box right"><strong>参考答案：</strong><span class="jp">${esc(m.correct_answer || "—")}</span></div>
            </div>

            ${m.mistake_reason ? `<div style="margin-top:10px; font-size:13.5px;"><strong>错因摘要：</strong>${esc(m.mistake_reason)}</div>` : ""}
            ${m.ai_feedback ? `<div style="margin-top:6px; font-size:13.5px; color:var(--ink-2); white-space:pre-wrap"><strong>评语：</strong>${esc(m.ai_feedback)}</div>` : ""}
            ${m.explanation ? `<div style="margin-top:6px; font-size:13px; color:var(--ink-3); white-space:pre-wrap"><strong>解析：</strong>${esc(m.explanation)}</div>` : ""}

            ${
              linkedHtml
                ? `<div class="chip-wrap" style="margin-top:12px; align-items:center;"><span class="muted">关联知识点：</span>${linkedHtml}</div>`
                : ""
            }
          </article>
        `;
      })
      .join("");
  } catch (err) {
    showToast(`加载错题本失败：${err.message}`);
  }
}

async function drillMistakeItems() {
  const data = state.lastMistakesData || (await apiFetch("/api/v1/mistakes?resolved=unresolved&limit=50"));
  const ids = [];
  const seen = new Set();
  for (const m of data.mistakes || []) {
    if (m.is_resolved) continue;
    for (const li of m.linked_items || []) {
      if (!seen.has(li.id)) {
        seen.add(li.id);
        ids.push(li.id);
      }
    }
  }
  if (!ids.length) {
    showToast("当前没有待攻克的错题知识点！");
    return;
  }
  try {
    const exam = await apiFetch("/api/v1/exams/auto", {
      method: "POST",
      body: JSON.stringify({
        title: `${new Date().toISOString().slice(0, 10)} 错题知识点专项巩固卷`,
        count: ids.length,
        item_ids: ids,
        focus_mode: "weak_first",
        include_mastered_spot_check: false,
      }),
    });
    showToast(`已针对 ${ids.length} 个错题知识点生成巩固卷 #${exam.id}`);
    location.hash = `#exam/${exam.id}`;
  } catch (err) {
    showToast(`生成错题卷失败：${err.message}`);
  }
}

/* ---------- AI Capture Audit Log & Question Cards ---------- */
async function loadCaptures() {
  try {
    const [list, qData] = await Promise.all([
      apiFetch("/api/v1/captures?limit=40"),
      apiFetch("/api/v1/knowledge?item_type=question&limit=40&sort_by=recent"),
    ]);
    const el = document.getElementById("capturesList");
    if (!list.length) {
      el.innerHTML = `<div class="empty-state">还没有 AI 采集记录。把日语截图或句子直接发给 Codex / Claude / Gemini，它们会自动调用 MCP 写入这里。</div>`;
    } else {
      el.innerHTML = list
        .map(
          (c) => `
          <div class="detail-box" style="margin-top:0">
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:6px;">
              <span class="badge b-type">来源：${esc(c.source_ai)}</span>
              <span class="muted">${esc(c.created_at.replace("T", " ").slice(0, 16))}</span>
            </div>
            <div class="jp" style="font-size:14.5px; margin-bottom:6px;">${esc(c.raw_input)}</div>
            <div style="font-size:13px; color:var(--ok); font-weight:600;">${esc(c.summary)}</div>
          </div>
        `
        )
        .join("");
    }

    const qEl = document.getElementById("questionCardsList");
    if (!qData.items.length) {
      qEl.innerHTML = `<div class="empty-state">暂无疑问解构卡片。平时问 AI 某个日语疑问时，AI 会自动把你的困惑与解答沉淀到这里。</div>`;
    } else {
      qEl.innerHTML = qData.items
        .map((q) => {
          const ex = q.extra || {};
          return `
            <div class="detail-box" style="margin-top:0; cursor:pointer" onclick="jumpToItem(${q.id})">
              <div style="display:flex; justify-content:space-between; gap:8px; align-items:center;">
                <strong>${esc(q.term)}</strong>
                ${statusBadge(q.status)}
              </div>
              ${ex.source_sentence ? `<div class="jp muted" style="margin-top:4px">${esc(ex.source_sentence)}</div>` : ""}
              ${q.meaning_zh ? `<div style="margin-top:4px; font-size:13px">困惑：${esc(q.meaning_zh)}</div>` : ""}
              ${q.explanation ? `<div style="margin-top:4px; font-size:13px; color:var(--ink-2)">解答：${esc(q.explanation)}</div>` : ""}
            </div>
          `;
        })
        .join("");
    }
  } catch (err) {
    showToast(`加载采集记录失败：${err.message}`);
  }
}

/* ---------- References ---------- */
async function loadReferences() {
  if (!state.references) {
    state.references = await apiFetch("/api/v1/references");
  }
  renderReferenceTable(state.activeRefKey);
}

function renderReferenceTable(key) {
  state.activeRefKey = key;
  document.querySelectorAll("#refTabs .tab").forEach((b) => b.classList.toggle("active", b.dataset.ref === key));
  const tbl = state.references[key];
  if (!tbl) return;
  document.getElementById("refTableContainer").innerHTML = `
    <div style="margin-bottom:14px">
      <h2>${esc(tbl.title)}</h2>
      <p class="muted" style="margin-top:3px">${esc(tbl.subtitle)}</p>
    </div>
    <div class="table-scroll">
      <table class="ref-table jp">
        <thead><tr>${tbl.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
        <tbody>
          ${tbl.rows.map((r) => `<tr>${r.map((cell) => `<td>${esc(cell)}</td>`).join("")}</tr>`).join("")}
        </tbody>
      </table>
    </div>
  `;
}

/* ---------- Cross-AI Integrations ---------- */
async function loadIntegrations() {
  try {
    const d = await apiFetch("/api/v1/integrations");
    const stdioJson = JSON.stringify(d.stdio_mcp_config, null, 2);
    const httpJson = JSON.stringify(d.streamable_http_mcp_config, null, 2);

    document.getElementById("integrationsContent").innerHTML = `
      <div class="card">
        <h2>方式 A：Streamable HTTP MCP（支持 OAuth 2.0 一键授权 &amp; API Key 双模式）</h2>
        <p class="hint" style="margin-top:6px">
          统一地址：<strong>${esc(d.mcp_http_url)}</strong> ｜ OpenAPI 文档：<a href="${esc(d.openapi_url)}" target="_blank">${esc(d.openapi_url)}</a><br/>
          • <strong>Gemini / Claude / ChatGPT 网页及客户端（OAuth 2.0 自动发现）</strong>：直接添加 MCP 地址 <code>${esc(d.mcp_http_url)}</code>，点击连接后会弹出 Nihongo Hub 授权页，粘贴你的 <code>NIHONGO_API_KEY</code> 点「确认授权」即可（自动支持 RFC 9728 + PKCE + 动态客户端注册，Token 有效期 30 天自动续期）。<br/>
          • <strong>Codex / Claude Code / Antigravity（静态 Header 直连）</strong>：也可直接配置下方 JSON / TOML。
        </p>
        <h3>通用 MCP JSON 配置（Claude Code / Antigravity / Cursor 等）</h3>
        <div class="code-block" id="codeHttp">${esc(httpJson)}<button class="btn btn-sm btn-secondary copy-btn" onclick="copyById('codeHttp')">复制</button></div>

        <h3 style="margin-top:16px">OpenAI Codex CLI 配置（~/.codex/config.toml）</h3>
        <div class="code-block" id="codeCodex">${esc(d.codex_toml_snippet)}<button class="btn btn-sm btn-secondary copy-btn" onclick="copyById('codeCodex')">复制</button></div>
      </div>

      <div class="card">
        <h2>方式 B：本机 Stdio MCP（Claude Desktop / 无常驻端口场景）</h2>
        <p class="hint" style="margin-top:6px">
          如果不常驻 Web 服务，也可让 AI 客户端直接拉起本机 stdio MCP 进程；若后端部署在群晖 NAS，只需在 <code>env</code> 中加上 <code>"NIHONGO_API_URL": "http://你的NAS_IP:8765"</code> 即可自动代理转发！
        </p>
        <div class="code-block" id="codeStdio">${esc(stdioJson)}<button class="btn btn-sm btn-secondary copy-btn" onclick="copyById('codeStdio')">复制</button></div>
      </div>

      <div class="card">
        <h2>常用 AI 协同黄金指令（复制到 Codex / Claude / Gemini 直接用）</h2>
        <div class="stack-list" style="margin-top:10px">
          <div>
            <strong>1. AI 私教领学新课（主动从 N5–N1 学新词 + 新语法）：</strong>
            <div class="code-block" id="pLesson">${esc(d.ai_lesson_prompt || "")}<button class="btn btn-sm btn-secondary copy-btn" onclick="copyById('pLesson')">复制</button></div>
          </div>
          <div>
            <strong>2. 遇到日语截图/句子 → 自动拆解并入库：</strong>
            <div class="code-block" id="pCap">${esc(d.ai_capture_prompt)}<button class="btn btn-sm btn-secondary copy-btn" onclick="copyById('pCap')">复制</button></div>
          </div>
          <div>
            <strong>3. 每日让 AI 依据 FSRS 记忆库出考卷：</strong>
            <div class="code-block" id="pExam">${esc(d.ai_exam_prompt)}<button class="btn btn-sm btn-secondary copy-btn" onclick="copyById('pExam')">复制</button></div>
          </div>
          <div>
            <strong>4. Web 交卷后请 AI 精批主观题并更新熟练度：</strong>
            <div class="code-block" id="pGrade">${esc(d.ai_grade_web_prompt)}<button class="btn btn-sm btn-secondary copy-btn" onclick="copyById('pGrade')">复制</button></div>
          </div>
        </div>
      </div>
    `;
  } catch (err) {
    showToast(`加载接入指南失败：${err.message}`);
  }
}

window.copyById = function (elId) {
  const el = document.getElementById(elId);
  if (!el) return;
  const clone = el.cloneNode(true);
  clone.querySelectorAll("button").forEach((b) => b.remove());
  copyText(clone.textContent.trim());
};

/* ---------- Init & Event Wiring ---------- */
async function checkHealth() {
  const ind = document.getElementById("healthIndicator");
  try {
    const h = await apiFetch("/api/v1/health");
    ind.textContent = h.auth_required ? "● 在线（已启用 Key 鉴权）" : "● 服务在线 · MCP 就绪";
  } catch {
    ind.textContent = "● 服务连接异常";
    ind.style.color = "var(--ng)";
  }
}

function initTheme() {
  const saved = localStorage.getItem("nihongo_theme");
  if (saved) document.documentElement.dataset.theme = saved;
}

document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  checkHealth();

  document.querySelectorAll("#mainNav .nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      location.hash = `#${btn.dataset.view}`;
    });
  });

  document.querySelectorAll("[data-jump]").forEach((btn) => {
    btn.addEventListener("click", () => {
      location.hash = `#${btn.dataset.jump}`;
    });
  });

  document.getElementById("btnToggleTheme").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("nihongo_theme", next);
  });

  document.getElementById("btnApiKey").addEventListener("click", () => {
    const val = prompt("如果服务端设置了 NIHONGO_API_KEY，请在此输入（留空清除）：", state.apiKey);
    if (val !== null) {
      state.apiKey = val.trim();
      localStorage.setItem("nihongo_api_key", state.apiKey);
      showToast(state.apiKey ? "API Key 已保存" : "API Key 已清除");
      loadDashboard();
    }
  });

  // Dashboard buttons
  document.getElementById("btnQuickAutoExam").addEventListener("click", () => generateAutoExam(true));
  document.getElementById("btnQuickAddModal").addEventListener("click", openAddModal);
  document.getElementById("btnAddItemTop").addEventListener("click", openAddModal);
  document.getElementById("btnCloseLessonModal")?.addEventListener("click", () => {
    document.getElementById("lessonModal")?.classList.add("hidden");
  });
  document.getElementById("btnCopyAiLessonPrompt")?.addEventListener("click", () => {
    copyText(
      "请调用 nihongo-hub 的 tool_start_ai_lesson 为我开启今天的日语领学新课（默认自动选级别，6个高频新词+2个同主题新语法）：先分块精讲，再结合旧词编成一段日语情景对话带我读，出 2-3 道轻量的随堂小练习，学完后调用 tool_complete_ai_lesson 把掌握情况写回系统。"
    );
  });
  document.getElementById("btnSaveSettings").addEventListener("click", async () => {
    try {
      await apiFetch("/api/v1/settings", {
        method: "PATCH",
        body: JSON.stringify({
          graduation_streak: parseInt(document.getElementById("setStreak").value, 10),
          graduation_distinct_days: parseInt(document.getElementById("setDays").value, 10),
          graduation_stability_days: parseFloat(document.getElementById("setStab").value),
          graduation_min_accuracy: parseFloat(document.getElementById("setAcc").value),
          desired_retention: parseFloat(document.getElementById("setRet").value),
          mastered_spot_check_ratio: parseFloat(document.getElementById("setSpot").value),
        }),
      });
      showToast("掌握度毕业规则与 FSRS 参数已保存");
    } catch (err) {
      showToast(`保存失败：${err.message}`);
    }
  });

  // Knowledge search & filters
  let searchTimer = null;
  document.getElementById("kbSearch").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.kbOffset = 0;
      loadKnowledgeList();
    }, 220);
  });
  ["kbType", "kbLevel", "kbStatus", "kbSort"].forEach((id) => {
    document.getElementById(id).addEventListener("change", () => {
      state.kbOffset = 0;
      loadKnowledgeList();
    });
  });
  document.getElementById("btnKbPrev").addEventListener("click", () => {
    state.kbOffset = Math.max(0, state.kbOffset - state.kbLimit);
    loadKnowledgeList();
  });
  document.getElementById("btnKbNext").addEventListener("click", () => {
    if (state.kbOffset + state.kbLimit < state.kbTotal) {
      state.kbOffset += state.kbLimit;
      loadKnowledgeList();
    }
  });

  // Exam hub
  document.getElementById("btnGenerateExam").addEventListener("click", () => generateAutoExam(false));
  document.getElementById("btnRefreshExams").addEventListener("click", loadExamList);

  // Mistakes Notebook
  document.querySelectorAll("#mistakeTabs .tab").forEach((b) => {
    b.addEventListener("click", () => {
      state.mistakeFilter = b.dataset.resolved;
      loadMistakes();
    });
  });
  document.getElementById("btnDrillMistakes").addEventListener("click", drillMistakeItems);
  document.getElementById("btnCopyAiMistakePrompt").addEventListener("click", () => {
    const prompt =
      "请调用 nihongo-hub 的 tool_list_mistakes(resolved='unresolved') 和 tool_get_review_candidates，了解我最近的薄弱知识点，然后自由发散出 10 道全新的变式实战题（不要拘泥于原题和单一错因，可以拓展同族词、形近词、新职场/生活语境与不同题型；注意题干里不要在括号中剧透考点、错误定位或目标语法名，解析全放 explanation），调用 tool_create_exam 写入系统并发给我作答！";
    copyText(prompt, "已复制给 AI 的变式出题指令！");
  });

  // Inbox
  document.getElementById("btnRefreshCaptures").addEventListener("click", loadCaptures);

  // References
  document.querySelectorAll("#refTabs .tab").forEach((b) => {
    b.addEventListener("click", () => renderReferenceTable(b.dataset.ref));
  });

  // Item Modal
  document.getElementById("btnCloseItemModal").addEventListener("click", closeItemModal);
  document.getElementById("btnCancelItemModal").addEventListener("click", closeItemModal);
  document.getElementById("itemForm").addEventListener("submit", handleSaveItem);

  window.addEventListener("hashchange", handleHashRoute);
  handleHashRoute();
});
