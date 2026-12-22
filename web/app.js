/* 单招线索雷达 · 前端控制台（无外部依赖） */
(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"></use></svg>`;

  const STATUS = { new: { label: "待跟进" }, contacted: { label: "已联系" }, following: { label: "跟进中" }, converted: { label: "已转化" }, invalid: { label: "无效" } };
  const GRADE = { S: { label: "极高意向" }, A: { label: "高意向" }, B: { label: "可培育" }, C: { label: "低意向" } };
  const CHANGE_LABEL = { upgraded: "升级 ↑", downgraded: "降级 ↓", unchanged: "不变" };
  const TASK_STATUS = {
    queued: "排队中",
    running: "采集中",
    stopping: "停止中",
    waiting_verification: "等待验证",
    completed: "成功",
    partial_success: "部分成功",
    no_results: "无搜索结果",
    all_filtered: "全部被过滤",
    login_expired: "登录失效",
    failed: "采集失败",
    stopped: "已停止",
    interrupted: "已中断",
  };
  const TASK_ACTIVE = new Set(["queued", "running", "stopping"]);
  const isTaskActive = (task) => TASK_ACTIVE.has(task.status) || (task.status === "waiting_verification" && !task.finished_at);
  const PRIORITY_LABEL = { 1: "核心", 2: "拓展", 3: "观察" };
  const VIEW_META = {
    leads: { eyebrow: "LEAD OPERATIONS", title: "线索池", subtitle: "从抖音公开评论中识别有单招意向的学生，自动细分人群、需求与目标年份，按意向分优先跟进。" },
    keywords: { eyebrow: "KEYWORD LAB", title: "关键词库", subtitle: "围绕目标年份、省份和考生身份配置搜索词，决定每天能发现什么线索。" },
    tasks: { eyebrow: "COLLECTION TASKS", title: "采集任务", subtitle: "先用演示模式熟悉流程，登录后切换到真实采集，自动完成搜索、评论读取、去重与评分。" },
    import: { eyebrow: "DATA PIPELINE", title: "数据导入", subtitle: "接入其他工具或自有脚本采集的公开评论，统一去重、合并证据并计算意向分。" },
    evaluation: { eyebrow: "ANNOTATION & EVALUATION", title: "标注评估", subtitle: "独立人工标注与自动评分对照：查看各自动等级的高意向精确率、误判与漏判，支持盲标与分层抽样复核。" },
    scoring: { eyebrow: "SCORING ENGINE V4", title: "评分对比", subtitle: "100 分制 7 维评分与旧版 v3 只读并行对比：配置权重与 S/A/B/C 阈值、管理规则版本并支持一键回退。" },
    settings: { eyebrow: "SYSTEM SETTINGS", title: "系统设置", subtitle: "调整目标届别、识别阈值与采集参数，管理本地数据和运行环境。" },
  };
  // 六类人工标签（与后端 service.ANNOTATION_LABELS 保持一致，仅用于前端渲染）
  const ANNOTATION_LABELS = {
    high_intent: "高意向", normal_consult: "普通咨询", invalid: "无效线索",
    peer_org: "同行机构", non_target: "非目标学生", unknown: "无法判断",
  };
  const BLIND_KEY = "radar_blind_mode";
  function readBlindMode() { try { return window.localStorage.getItem(BLIND_KEY) === "1"; } catch (error) { return false; } }
  function writeBlindMode(on) { try { window.localStorage.setItem(BLIND_KEY, on ? "1" : "0"); } catch (error) { /* 忽略存储不可用 */ } }

  const emptyFilters = () => ({
    q: "", grade: "", status: "", data_mode: "", has_contact: "",
    persona: "", need_type: "", year_tag: "", region: "", keyword: "",
    hide_noise: "", hide_creator: "", due_follow: "", deleted: "",
    annotation: "", annotation_label: "",
  });

  const state = {
    view: "leads",
    overview: null,
    system: null,
    quickView: "all",
    filters: emptyFilters(),
    leads: { items: [], total: 0, page: 1, pages: 1, page_size: 20, sort: "score", selected: new Set() },
    keywords: [],
    suggestions: [],
    tasks: [],
    taskPollTimer: null,
    hadActiveTask: false,
    selectedTaskKeywords: new Set(),
    extraTaskKeywords: [],
    taskSelectionInitialized: false,
    currentLead: null,
    manualContactOpen: false,
    pendingConfirm: null,
    filterDebounce: null,
    blindMode: readBlindMode(),
    evaluation: null,
    sample: null,
    leadsSeq: 0,
    evalSeq: 0,
    sampleSeq: 0,
    openLeadSeq: 0,
    annotationSeqByLead: {},
    annotationCommittedSeqByLead: {},
    annotationLatestByLead: {},
    annotationDraftSeqByLead: {},
    scoring: {
      versions: [],
      activeVersion: null,
      activeV4Version: null,
      defaultV4Config: null,
      dimensionMeta: [],
      compareVersionId: "",
      compare: null,
      compareSeq: 0,
      filters: { data_mode: "", change_type: "", legacy_grade: "", new_grade: "", q: "" },
    },
  };

  // ---------- 基础工具 ----------
  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }
  function pad(value) { return String(value).padStart(2, "0"); }
  function localTodayStr() {
    const now = new Date();
    return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  }
  function addDaysStr(days) {
    const date = new Date();
    date.setDate(date.getDate() + days);
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  }
  function validDate(value) {
    const date = value ? new Date(value) : null;
    return date && !Number.isNaN(date.getTime()) ? date : null;
  }
  function fmtDateTime(value) {
    const date = validDate(value);
    return date ? `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}` : "—";
  }
  function fmtDate(value) {
    const date = validDate(value);
    return date ? `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}` : "—";
  }
  function fmtRelative(value) {
    const date = validDate(value);
    if (!date) return "—";
    const diff = Date.now() - date.getTime();
    if (diff < 0) return fmtDate(value);
    const minute = 60000, hour = 60 * minute, day = 24 * hour;
    if (diff < minute) return "刚刚";
    if (diff < hour) return `${Math.floor(diff / minute)} 分钟前`;
    if (diff < day) return `${Math.floor(diff / hour)} 小时前`;
    if (diff < 7 * day) return `${Math.floor(diff / day)} 天前`;
    return fmtDate(value);
  }
  function fmtDuration(start, end) {
    const startDate = validDate(start);
    if (!startDate) return "";
    const seconds = Math.max(0, Math.round(((validDate(end) || new Date()).getTime() - startDate.getTime()) / 1000));
    if (seconds < 60) return `${seconds} 秒`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
    return `${Math.floor(seconds / 3600)} 小时 ${Math.floor((seconds % 3600) / 60)} 分`;
  }

  function avatarHtml(name) {
    return `<div class="avatar" aria-hidden="true">${esc(String(name || "?").trim().slice(0, 1).toUpperCase() || "?")}</div>`;
  }

  async function api(path, options = {}) {
    const opts = { ...options };
    if (opts.body && typeof opts.body !== "string") {
      opts.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
      opts.body = JSON.stringify(opts.body);
    }
    let response;
    try { response = await fetch(path, opts); } catch (error) { throw new Error("无法连接本地服务，请确认启动终端仍在运行"); }
    let data = null;
    try { data = await response.json(); } catch (error) {
      if (!response.ok) throw new Error(`请求失败（HTTP ${response.status}）`);
      throw new Error("服务返回了无法解析的数据");
    }
    if (!response.ok || data.ok === false) throw new Error(data.error || `请求失败（HTTP ${response.status}）`);
    return data;
  }

  function toast(message, type = "success", duration = 2800) {
    const node = document.createElement("div");
    node.className = `toast ${type}`;
    node.innerHTML = `${icon(type === "error" ? "info" : "check")}<span>${esc(message)}</span>`;
    $("#toastRoot").appendChild(node);
    window.setTimeout(() => { node.classList.add("out"); window.setTimeout(() => node.remove(), 240); }, duration);
  }
  function showError(error) { toast(error && error.message ? error.message : "操作失败，请重试", "error", 4200); }

  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(text);
      else {
        const area = document.createElement("textarea");
        area.value = text; area.style.position = "fixed"; area.style.opacity = "0";
        document.body.appendChild(area); area.select(); document.execCommand("copy"); area.remove();
      }
      toast("已复制到剪贴板");
    } catch (error) { toast("复制失败，请手动选择文本复制", "error"); }
  }

  // ---------- 弹窗 ----------
  function closeModal() { $("#modalRoot").innerHTML = ""; state.pendingConfirm = null; }
  function openModal({ title, body, footer = "", wide = false }) {
    $("#modalRoot").innerHTML = `<div class="modal-overlay" id="modalOverlay"><div class="modal ${wide ? "wide" : ""}" role="dialog" aria-modal="true" aria-label="${esc(title)}">
      <div class="modal-head"><h3>${esc(title)}</h3><button class="icon-btn" type="button" data-close-modal aria-label="关闭">${icon("x")}</button></div>
      <div class="modal-body">${body}</div><div class="modal-foot">${footer || `<button class="btn ghost sm" type="button" data-close-modal>关闭</button>`}</div></div></div>`;
  }
  function confirmDialog({ title, message, confirmText = "确认", danger = false, onConfirm }) {
    openModal({
      title, body: `<p>${message}</p>`,
      footer: `<button class="btn ghost sm" type="button" data-close-modal>取消</button><button class="btn ${danger ? "danger" : "primary"} sm" type="button" id="modalConfirmBtn">${esc(confirmText)}</button>`,
    });
    state.pendingConfirm = onConfirm;
  }

  // ---------- 导航与总览 ----------
  function hasActiveTasks() {
    const tasks = state.tasks.length ? state.tasks : ((state.overview && state.overview.tasks) || []);
    return tasks.some((task) => isTaskActive(task));
  }
  function updateLiveDot() {
    const active = hasActiveTasks();
    $("#navLiveDot").classList.toggle("hidden", !active);
    if (active) {
      state.hadActiveTask = true;
      scheduleTaskPoll();
    }
  }

  async function switchView(view) {
    if (!VIEW_META[view]) return;
    if (state.view !== view) closeDrawer();
    state.view = view;
    $$(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.view === view));
    $$(".view").forEach((section) => section.classList.toggle("active", section.id === `view-${view}`));
    const meta = VIEW_META[view];
    const eyebrow = $("#pageEyebrow");
    if (eyebrow) eyebrow.textContent = meta.eyebrow;
    $("#pageTitle").textContent = meta.title; $("#pageSubtitle").textContent = meta.subtitle;
    try {
      if (view === "leads") {
        if (state.blindMode) { applyBlindMask(); await loadLeads(state.leads.page || 1); }
        else await Promise.all([loadOverview(), loadLeads(state.leads.page || 1)]);
      }
      else if (view === "evaluation") await loadEvaluation();
      else if (view === "scoring") await loadScoringView();
      else if (view === "keywords") await loadKeywords();
      else if (view === "tasks") { await Promise.all([loadKeywords(), loadSystem(), loadTasks()]); renderTaskModeHint(); syncTaskIpFilter(); scheduleTaskPoll(); }
      else if (view === "settings") await Promise.all([loadSystem(), loadSettings()]);
    } catch (error) { showError(error); }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  async function loadOverview() {
    state.overview = await api("/api/overview");
    renderOverview();
  }
  function renderClickableBars(container, items, labelKey, valueKey, filterKey, activeValue, emptyText) {
    if (!items || !items.length) { container.innerHTML = `<div class="bars-empty">${emptyText}</div>`; return; }
    const top = items.slice(0, 6);
    const max = Math.max(...top.map((item) => Number(item[valueKey] || 0)), 1);
    container.innerHTML = top.map((item) => {
      const label = item[labelKey] || "未标记";
      const count = Number(item[valueKey] || 0);
      const width = Math.max(6, Math.round((count / max) * 100));
      const active = activeValue === label ? " active" : "";
      return `<button type="button" class="bar-row clickable${active}" data-filter-key="${filterKey}" data-filter-value="${esc(label)}" title="点击筛选：${esc(label)}（${count} 条）">
        <span class="name">${esc(label)}</span>
        <span class="track"><span class="fill" style="width:${width}%"></span></span>
        <span class="count">${count}</span>
      </button>`;
    }).join("");
  }
  function syncKpiActiveState() {
    $$("[data-kpi-action]").forEach((card) => {
      const action = card.dataset.kpiAction;
      const active =
        (action === "grade_a" && state.filters.grade === "A") ||
        (action === "contact" && state.filters.has_contact === "1") ||
        (action === "today" && state.leads.sort === "created_at");
      card.classList.toggle("active", active);
    });
  }
  function renderOverview() {
    // 盲标模式下不渲染任何自动评分总览（含演示横幅、侧栏占比与高意向计数），避免后台轮询把隐藏信息重新显示出来
    if (state.blindMode) return;
    const data = state.overview;
    if (!data) return;
    const k = data.kpis, total = Number(k.total || 0);
    $("#navLeadCount").textContent = total;
    $("#kpiTotal").innerHTML = `${total}<span class="unit">条</span>`;
    const hiddenOutside = Number(k.excluded_region || 0);
    $("#kpiTotalSub").innerHTML = `真实 <strong>${k.real}</strong> · 演示 <strong>${k.demo}</strong>`
      + (hiddenOutside > 0 ? ` · 外省隐藏 <strong>${hiddenOutside}</strong>` : "");
    $("#kpiA").innerHTML = `${k.grade_a}<span class="unit">条</span>`;
    $("#kpiASub").innerHTML = `A 类占比 <strong>${total ? Math.round((k.grade_a / total) * 100) : 0}%</strong> · B 类 ${k.grade_b} 条`;
    $("#kpiContact").innerHTML = `${k.contact_count}<span class="unit">条</span>`;
    $("#kpiContactSub").textContent = "含公开评论提取与人工补录";
    $("#kpiToday").innerHTML = `${k.today_new}<span class="unit">条</span>`;
    const dueCount = Number(k.due_follow || 0);
    $("#kpiTodaySub").innerHTML = dueCount > 0
      ? `累计证据 ${k.evidences} 条 · 待回访 <strong>${dueCount}</strong>`
      : `累计评论证据 ${k.evidences} 条`;
    const pctA = total ? Math.round((k.grade_a / total) * 100) : 0, pctB = total ? (k.grade_b / total) * 100 : 0, pctC = total ? (k.grade_c / total) * 100 : 0;
    $("#gradeBig").textContent = `${pctA}%`; $("#gradeBarA").style.width = `${pctA}%`; $("#gradeBarB").style.width = `${pctB}%`; $("#gradeBarC").style.width = `${pctC}%`;
    $("#gradeLegendA").textContent = k.grade_a; $("#gradeLegendB").textContent = k.grade_b; $("#gradeLegendC").textContent = k.grade_c;
    $("#gradeConvert").textContent = k.converted; $("#gradeEvidence").textContent = k.evidences;

    renderClickableBars($("#regionBars"), data.regions, "region", "count", "region", state.filters.region, "暂无地域数据");
    renderClickableBars($("#keywordBars"), data.keywords, "keyword", "count", "keyword", state.filters.keyword, "暂无来源数据");
    renderClickableBars($("#personaBars"), data.personas || [], "name", "count", "persona", state.filters.persona, "暂无分类数据");
    renderClickableBars($("#needBars"), data.needs || [], "name", "count", "need_type", state.filters.need_type, "暂无需求分类");
    renderClickableBars($("#yearBars"), data.years || [], "name", "count", "year_tag", state.filters.year_tag, "暂无年份数据");

    const settings = data.settings || {};
    const targetLabel = `${settings.target_year || 2027}届`;
    $("#quickPriorityCount").textContent = Number(k.priority_new || 0);
    $("#quickContactCount").textContent = Number(k.contact_count || 0);
    $("#quickDueCount").textContent = dueCount;
    if ($("#quickTrashCount")) $("#quickTrashCount").textContent = Number(k.trash_count || 0);
    $("#quickYearLabel").textContent = targetLabel;

    const taskProvince = $("#taskIpProvince");
    if (taskProvince) taskProvince.textContent = settings.province || "湖南";
    const setOnlyProvinceName = $("#setOnlyProvinceName");
    if (setOnlyProvinceName) setOnlyProvinceName.textContent = settings.province || "湖南";
    const yearSelect = $("#filterYear");
    yearSelect.innerHTML = [["", "全部年份"], [targetLabel, targetLabel], ["其他年份", "其他年份"], ["未提及", "未提及"]]
      .map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`).join("");
    if (![targetLabel, "其他年份", "未提及"].includes(state.filters.year_tag)) state.filters.year_tag = "";
    yearSelect.value = state.filters.year_tag;
    $("#sideTargetYear").textContent = settings.target_year || "—";
    $("#sideTargetProvince").textContent = `${settings.province || "全国"} · 高职单招`;
    $("#sideIntentBar").style.width = `${pctA}%`; $("#sideIntentText").textContent = `高意向占比 ${pctA}%`;
    const banner = $("#demoBanner");
    if (Number(k.demo) > 0) {
      banner.classList.remove("hidden");
      $("#demoBannerText").textContent = Number(k.real) === 0
        ? `当前全部为内置演示数据（${k.demo} 条），用于体验完整流程，不代表真实用户。`
        : `当前包含 ${k.demo} 条演示线索（共 ${total} 条），仅用于体验流程，不代表真实用户。`;
    } else banner.classList.add("hidden");
    syncKpiActiveState();
    updateLiveDot();
    applyBlindMask();
  }

  // 盲标模式下的界面遮蔽：隐藏全部自动评分相关指标，仅保留人工标注进度。
  function applyBlindMask() {
    const on = !!state.blindMode;
    const kpi = $("#kpiGrid"), analytics = $("#analyticsPanel"), banner = $("#blindBanner"), evalBanner = $("#evalBlindBanner");
    if (kpi) kpi.classList.toggle("hidden", on);
    if (analytics) analytics.classList.toggle("hidden", on);
    if (banner) banner.classList.toggle("hidden", !on);
    if (evalBanner) evalBanner.classList.toggle("hidden", !on);
    const scoringBanner = $("#scoringBlindBanner"), scoringWs = $("#scoringWorkspace");
    if (scoringBanner) scoringBanner.classList.toggle("hidden", !on);
    if (scoringWs) scoringWs.classList.toggle("hidden", on);
    const misCard = $("#evalMisjudgedCard"); if (misCard) misCard.classList.toggle("hidden", on);
    if (on) {
      const demo = $("#demoBanner"); if (demo) demo.classList.add("hidden");
      const nav = $("#navLeadCount"); if (nav) nav.textContent = "—";
      const sideText = $("#sideIntentText"); if (sideText) sideText.textContent = "盲标模式 · 已隐藏自动评分";
      const sideBar = $("#sideIntentBar"); if (sideBar) sideBar.style.width = "0%";
    }
    const c1 = $("#toggleBlindMode"), c2 = $("#toggleBlindModeEval");
    if (c1) c1.checked = on;
    if (c2) c2.checked = on;
    const sortSel = $("#filterSort");
    if (sortSel) {
      sortSel.disabled = on;
      if (on) sortSel.value = "last_collected";
      else sortSel.value = state.leads.sort || "score";
    }
    ["#filterGrade", "#filterPersona", "#filterNeed", "#filterYear", "#toggleCleanMode"].forEach((sel) => {
      const node = $(sel); if (node) node.disabled = on;
    });
    $$("[data-quick]", $("#quickTabs")).forEach((tab) => {
      const blocked = on && (tab.dataset.quick === "priority" || tab.dataset.quick === "target_year");
      tab.disabled = blocked;
      tab.title = blocked ? "盲标模式下不可用" : "";
    });
    const reviewA = $("#btnReviewA");
    if (reviewA) { reviewA.disabled = on; reviewA.title = on ? "盲标模式下不可按自动分级复核" : ""; }
    const sampleGrade = $("#sampleGrade");
    if (sampleGrade) {
      sampleGrade.disabled = on;
      sampleGrade.title = on ? "盲标模式下已禁用单层选择，自动混合 B/C 两层" : "";
    }
    const sampleHint = $("#sampleBlindHint");
    if (sampleHint) sampleHint.classList.toggle("hidden", !on);
    if (on) { const clean = $("#toggleCleanMode"); if (clean) clean.checked = false; }
  }

  // ---------- 人工标注评估 ----------
  function fmtPct(value) {
    if (value == null || Number.isNaN(Number(value))) return "—";
    return `${(Number(value) * 100).toFixed(1)}%`;
  }
  function renderEvaluation() {
    const data = state.evaluation;
    if (!data) { $("#evalProgress").innerHTML = `<div class="eval-muted">正在读取评估数据…</div>`; return; }
    const blind = data.blind === true || state.blindMode;
    $("#evalScopeText").textContent = `评估范围：${data.scope?.description || "—"}（已删除线索不计入）`;
    const labels = data.labels || {};
    const labelRows = Object.entries(ANNOTATION_LABELS).map(([key, label]) => {
      const count = Number(labels[key] || 0);
      const share = data.annotated ? Math.round((count / data.annotated) * 100) : 0;
      return `<div class="eval-label-row"><span class="annotation-tag ann-${key}">${esc(label)}</span><span class="eval-label-track"><span class="fill" style="width:${share}%"></span></span><span class="eval-label-count">${count}</span></div>`;
    }).join("");

    if (blind) {
      $("#evalProgress").innerHTML = `<div class="eval-progress-grid">
          <div class="eval-stat"><small>已标注</small><b>${data.annotated}</b></div>
          <div class="eval-stat"><small>未标注</small><b>${data.unannotated}</b></div>
        </div>
        <div class="eval-callout">盲标中已隐藏自动分级分布、高意向精确率、误判与漏判统计，仅显示人工标注进度与标签分布。</div>
        <div class="eval-label-list">${labelRows}</div>`;
      $("#evalGradeCards").innerHTML = "";
      $("#evalMisjudged").innerHTML = `<div class="eval-muted">盲标中已隐藏误判与漏判统计。</div>`;
      $("#evalLabels").innerHTML = `<div class="eval-muted">盲标模式下仅显示上方的人工标注进度与标签分布。</div>`;
      $("#evalDefinition").innerHTML = "盲标口径：高意向精确率 = 人工标为高意向的条数 ÷ 有效标注数（已标注 − 无法判断）；覆盖率 = 已标注条数 ÷ 评估范围总数；无法判断单列，不计入误判与漏判。";
      applyBlindMask();
      return;
    }

    const total = Number(data.total || 0), annotated = Number(data.annotated || 0), unannotated = Number(data.unannotated || 0);
    const unknownCount = Number(labels.unknown || 0);
    const validAnnotated = data.valid_annotated != null ? Number(data.valid_annotated) : Math.max(0, annotated - unknownCount);
    $("#evalProgress").innerHTML = `<div class="eval-progress-grid">
        <div class="eval-stat"><small>评估范围总数</small><b>${total}</b></div>
        <div class="eval-stat"><small>已标注</small><b>${annotated}</b></div>
        <div class="eval-stat"><small>未标注</small><b>${unannotated}</b></div>
        <div class="eval-stat"><small>标注覆盖率</small><b>${fmtPct(data.coverage)}</b></div>
        <div class="eval-stat"><small>有效标注</small><b>${validAnnotated}</b><small class="hint">已标注 − 无法判断</small></div>
        <div class="eval-stat"><small>无法判断</small><b>${unknownCount}</b><small class="hint">单列，不进精确率分母</small></div>
        <div class="eval-stat"><small>人工高意向</small><b>${data.high_intent}</b></div>
        <div class="eval-stat"><small>整体高意向精确率</small><b>${fmtPct(data.high_intent_rate)}</b><small class="hint">高意向 ÷ 有效标注</small></div>
      </div>
      <div class="eval-label-list">${labelRows}</div>`;

    const grades = data.grades || {};
    $("#evalGradeCards").innerHTML = ["A", "B", "C"].map((g) => {
      const b = grades[g] || {};
      const rate = b.high_intent_rate;
      const bUnknown = Number(b.labels?.unknown || 0);
      const bValid = b.valid_annotated != null ? Number(b.valid_annotated) : Math.max(0, Number(b.annotated || 0) - bUnknown);
      return `<div class="card eval-card eval-grade-card grade-${g}">
        <div class="eval-grade-head"><span class="grade-pill grade-${g}">自动 ${g} 类</span><span class="eval-muted">${b.annotated || 0} / ${b.total || 0} 已标注</span></div>
        <div class="eval-grade-main"><b>${fmtPct(rate)}</b><small>高意向精确率${rate == null ? "（尚无有效标注）" : ""}</small></div>
        <div class="eval-grade-meta">
          <span>总数 <b>${b.total || 0}</b></span><span>已标注 <b>${b.annotated || 0}</b></span>
          <span>未标注 <b>${b.unannotated || 0}</b></span><span>高意向 <b>${b.high_intent || 0}</b></span>
          <span>有效标注 <b>${bValid}</b></span><span>无法判断 <b>${bUnknown}</b></span>
          <span>覆盖率 <b>${fmtPct(b.coverage)}</b></span>
        </div>
      </div>`;
    }).join("");

    const m = data.misjudged || {};
    const fpLabels = m.false_positive_labels || {};
    const fpRows = ["normal_consult", "invalid", "peer_org", "non_target"].map((key) => `<span class="eval-chip">${esc(ANNOTATION_LABELS[key])} <b>${Number(fpLabels[key] || 0)}</b></span>`).join("");
    const ml = m.missed_labels || {};
    $("#evalMisjudged").innerHTML = `<div class="eval-mis-grid">
        <div class="eval-mis-card">
          <div class="eval-mis-title">误判（误报）<span class="eval-muted">自动 A 类，但人工明确判为误判</span></div>
          <div class="eval-mis-num">${m.false_positive_total ?? 0}<small> 条</small></div>
          <div class="eval-chips">${fpRows}</div>
          <div class="eval-chips"><span class="eval-chip">无法判断 <b>${m.unknown_total ?? 0}</b><span class="eval-muted">（单列，不计入误判）</span></span></div>
          <div class="eval-muted">误判只统计人工明确判为普通咨询/无效线索/同行机构/非目标学生的自动 A 类线索；“无法判断”单列，不计入误判，也不计入精确率分母。</div>
        </div>
        <div class="eval-mis-card">
          <div class="eval-mis-title">漏判（漏报）<span class="eval-muted">自动 B / C 类，但人工标为高意向</span></div>
          <div class="eval-mis-num">${m.missed_total ?? 0}<small> 条</small></div>
          <div class="eval-chips"><span class="eval-chip">自动 B 类漏判 <b>${ml.B || 0}</b></span><span class="eval-chip">自动 C 类漏判 <b>${ml.C || 0}</b></span></div>
          <div class="eval-muted">漏判只统计人工明确标为“高意向”的线索；人工“无法判断”不计入漏判。</div>
        </div>
      </div>`;
    $("#evalLabels").innerHTML = `<div class="eval-label-list">${labelRows}</div>`;
    $("#evalDefinition").innerHTML = `<b>口径说明：</b>高意向精确率 = 高意向数 ÷ 有效标注数（已标注 − 无法判断）；覆盖率 = 已标注 ÷ 评估范围总数；有效标注 = 已标注 − 无法判断；误判 = 自动 A 中人工明确判为普通咨询/无效线索/同行机构/非目标学生；漏判 = 自动 B/C 中人工明确标为高意向；未标注与无法判断不进精确率分母；无法判断不计入误判与漏判。`;
    applyBlindMask();
  }
  async function loadEvaluation() {
    const seq = ++state.evalSeq;
    const blind = state.blindMode;
    try {
      const data = await api(`/api/annotations/evaluation${blind ? "?blind=1" : ""}`);
      if (seq !== state.evalSeq || blind !== state.blindMode) return;
      state.evaluation = data;
      renderEvaluation();
    } catch (error) { if (seq === state.evalSeq) showError(error); }
  }
  function renderSample() {
    const holder = $("#sampleResult");
    const data = state.sample;
    if (!data) { holder.innerHTML = ""; return; }
    const blind = data.blind === true || state.blindMode;
    const layerText = blind
      ? `盲标模式：各层已合并并打乱顺序，共 ${data.layers?.[0]?.sampled ?? data.items.length} 条`
      : (data.layers || []).map((layer) => `${layer.grade} 类：候选 ${layer.population} 条，抽中 ${layer.sampled} 条`).join(" · ");
    const emptyText = blind
      ? "盲标模式：没有符合条件的样本，可取消“仅抽未标注”后重试。"
      : "没有符合条件的样本，可调整层级或取消“仅抽未标注”。";
    const itemsHtml = (data.items || []).length
      ? data.items.map((lead) => `<div class="sample-item" data-sample-lead="${lead.id}">
          <div class="sample-main">
            <div class="sample-title"><b>${esc(lead.nickname)}</b>${lead.data_mode === "demo" ? `<span class="mini-tag demo">演示</span>` : ""}${annotationTagHtml(lead.annotation)}</div>
            <div class="sample-text">${esc(lead.latest_text || "暂无评论正文")}</div>
            <div class="sample-meta">${esc(lead.ip_location || "IP 未知")} · ${lead.evidence_count || 0} 条证据</div>
          </div>
          <button class="btn soft xs" type="button" data-open-lead="${lead.id}">查看并标注 ${icon("arrow")}</button>
        </div>`).join("")
      : `<div class="eval-muted">${emptyText}</div>`;
    holder.innerHTML = `<div class="sample-head"><span>随机种子 <b class="mono">${esc(data.seed)}</b> · 每层 ${data.limit} 条 · ${data.only_unannotated ? "仅未标注" : "全部线索"}</span><span class="eval-muted">${esc(layerText)}</span></div>${itemsHtml}`;
  }
  async function runSample() {
    const button = $("#btnRunSample");
    const blind = state.blindMode;
    const params = new URLSearchParams();
    // 盲标下不发送单层选择：后端强制合并 B/C 两层
    if (!blind) { const grade = $("#sampleGrade").value; if (grade) params.set("grade", grade); }
    const limit = $("#sampleLimit").value.trim(); if (limit !== "") params.set("limit", limit);
    const seed = $("#sampleSeed").value.trim(); if (seed) params.set("seed", seed);
    if ($("#sampleOnlyUnannotated").checked) params.set("only_unannotated", "1");
    if (blind) params.set("blind", "1");
    const seq = ++state.sampleSeq;
    button.disabled = true;
    try {
      const data = await api(`/api/annotations/sample?${params.toString()}`);
      if (seq !== state.sampleSeq || blind !== state.blindMode) return;
      state.sample = data;
      $("#sampleSeed").value = data.seed || "";
      renderSample();
      if (blind) toast("盲标抽样完成：已隐藏分层等级并打乱顺序");
    } catch (error) { if (seq === state.sampleSeq) showError(error); } finally { button.disabled = false; }
  }
  function goReviewLeads(grade, annotation) {
    state.filters = { ...emptyFilters(), data_mode: "real", annotation: annotation || "" };
    if (grade && !state.blindMode) state.filters.grade = grade;
    if (state.leads.sort === "deleted_at") state.leads.sort = "score";
    state.quickView = "custom";
    state.leads.page = 1;
    syncFilterControls();
    switchView("leads");
  }
  function setBlindMode(on) {
    state.blindMode = !!on;
    writeBlindMode(state.blindMode);
    if (state.blindMode) {
      state.filters.grade = ""; state.filters.persona = ""; state.filters.need_type = ""; state.filters.year_tag = "";
      state.filters.hide_noise = ""; state.filters.hide_creator = "";
      if (state.quickView === "priority" || state.quickView === "target_year") state.quickView = "all";
    }
    // 切换盲标会改变抽样口径：丢弃在途抽样结果，并恢复默认的 B/C 混合选择
    state.sample = null;
    state.sampleSeq++;
    const sr = $("#sampleResult"); if (sr) sr.innerHTML = "";
    const sg = $("#sampleGrade"); if (sg) sg.value = "B,C";
    syncFilterControls();
    applyBlindMask();
    if (state.view === "leads") {
      if (!state.blindMode) loadOverview().catch(() => {});
      loadLeads(1).catch(showError);
      if (state.currentLead && $("#leadDrawer").classList.contains("open")) openLead(state.currentLead.id);
    } else if (state.view === "evaluation") {
      if (state.blindMode) { state.evaluation = null; renderEvaluation(); }
      loadEvaluation().catch(() => {});
    } else if (state.view === "scoring") {
      if (!state.blindMode) loadScoringView().catch(() => {});
    }
    toast(state.blindMode ? "盲标模式已开启：已隐藏自动评分、分级、画像与误判统计" : "盲标模式已关闭：已恢复完整视图");
  }

  // ---------- 线索池 ----------
  function buildFilterParams(extra = {}) {
    const params = new URLSearchParams();
    Object.entries(state.filters).forEach(([key, value]) => { if (value !== "" && value != null) params.set(key, value); });
    Object.entries(extra).forEach(([key, value]) => { if (value !== "" && value != null) params.set(key, value); });
    return params;
  }
  function hasActiveFilters() { return Object.values(state.filters).some((value) => value !== ""); }

  function syncFilterControls() {
    $("#filterQuery").value = state.filters.q || "";
    $("#filterGrade").value = state.filters.grade || "";
    $("#filterPersona").value = state.filters.persona || "";
    $("#filterNeed").value = state.filters.need_type || "";
    $("#filterYear").value = state.filters.year_tag || "";
    $("#filterStatus").value = state.filters.status || "";
    $("#filterMode").value = state.filters.data_mode || "";
    $("#filterContact").value = state.filters.has_contact || "";
    $("#filterAnnotation").value = state.filters.annotation || "";
    $("#filterAnnotationLabel").value = state.filters.annotation_label || "";
    $("#toggleCleanMode").checked = state.filters.hide_noise === "1" && state.filters.hide_creator === "1";
    $("#toggleBlindMode").checked = !!state.blindMode;
    $("#filterSort").value = state.leads.sort || "score";
    $("#filterPageSize").value = String(state.leads.page_size || 20);
    $$(".quick-tab", $("#quickTabs")).forEach((tab) => {
      tab.classList.toggle("active", tab.dataset.quick === state.quickView);
    });
    renderActiveFilterChips();
    syncKpiActiveState();
  }

  function renderActiveFilterChips() {
    const holder = $("#activeFilterChips");
    const chips = [];
    if (state.filters.region) chips.push({ key: "region", label: `地域：${state.filters.region}` });
    if (state.filters.keyword) chips.push({ key: "keyword", label: `关键词：${state.filters.keyword}` });
    if (state.filters.due_follow === "1") chips.push({ key: "due_follow", label: "今日及逾期应回访" });
    if (state.filters.hide_creator === "1" && state.filters.hide_noise !== "1") chips.push({ key: "hide_creator", label: "排除机构号" });
    if (state.filters.annotation === "annotated") chips.push({ key: "annotation", label: "人工：已标注" });
    if (state.filters.annotation === "unannotated") chips.push({ key: "annotation", label: "人工：未标注" });
    if (state.filters.annotation_label) chips.push({ key: "annotation_label", label: `人工标签：${ANNOTATION_LABELS[state.filters.annotation_label] || state.filters.annotation_label}` });
    if (!chips.length) {
      holder.classList.add("hidden");
      holder.innerHTML = "";
      return;
    }
    holder.classList.remove("hidden");
    holder.innerHTML = `<span>当前叠加筛选：</span>` + chips.map(
      (chip) => `<span class="active-chip">${esc(chip.label)}<button type="button" data-clear-chip="${chip.key}" title="移除">×</button></span>`
    ).join("");
  }

  function applyQuickView(mode) {
    if (state.blindMode && (mode === "priority" || mode === "target_year")) {
      toast("盲标模式下不可按自动分级或画像筛选，请使用人工标注筛选", "error");
      return;
    }
    const cleanOn = $("#toggleCleanMode").checked;
    state.quickView = mode;
    state.filters = emptyFilters();
    if (cleanOn) {
      state.filters.hide_noise = "1";
      state.filters.hide_creator = "1";
    }
    const targetYear = (state.overview && state.overview.settings && state.overview.settings.target_year) || 2027;
    if (mode === "priority") {
      state.filters.grade = "A,B";
      state.filters.status = "new";
      state.filters.hide_creator = "1";
    } else if (mode === "target_year") {
      state.filters.year_tag = `${targetYear}届`;
    } else if (mode === "contact") {
      state.filters.has_contact = "1";
    } else if (mode === "due_follow") {
      state.filters.due_follow = "1";
      state.leads.sort = "next_follow";
    } else if (mode === "trash") {
      state.filters.deleted = "1";
      state.filters.hide_noise = "";
      state.filters.hide_creator = "";
      state.leads.sort = "deleted_at";
    }
    syncFilterControls();
    loadLeads(1).then(() => { if (state.overview) renderOverview(); }).catch(showError);
  }

  async function loadLeads(page = 1) {
    const targetPage = Math.max(1, Number(page) || 1);
    const blind = state.blindMode;
    const seq = ++state.leadsSeq;
    const params = buildFilterParams({ page: targetPage, page_size: state.leads.page_size, sort: blind ? "last_collected" : state.leads.sort });
    if (blind) params.set("blind", "1");
    try {
      const data = await api(`/api/leads?${params.toString()}`);
      // 丢弃过期响应：期间又发起了新请求，或盲标模式已切换
      if (seq !== state.leadsSeq || blind !== state.blindMode) return;
      state.leads = { ...state.leads, items: data.items, total: data.total, page: data.page, pages: data.pages, selected: new Set() };
      if (data.total > 0 && data.page > data.pages) return loadLeads(data.pages);
      renderLeads();
    } catch (error) { if (seq === state.leadsSeq) showError(error); }
  }
  function contactLines(contact) {
    const lines = [];
    (contact.phones || []).slice(0, 1).forEach((value) => lines.push({ kind: "手机", value }));
    (contact.wechat || []).slice(0, 1).forEach((value) => lines.push({ kind: "微信", value }));
    (contact.qq || []).slice(0, 1).forEach((value) => lines.push({ kind: "QQ", value }));
    return lines.slice(0, 3);
  }
  function signalChips(signals, max = 2) {
    return (signals || []).slice(0, max).map((signal) => `<span class="reason ${signal.kind === "negative" ? "neg" : ""}">${esc(signal.label)} ${signal.points > 0 ? "+" : ""}${signal.points}</span>`).join("");
  }
  function statusOptions(selected) {
    return Object.entries(STATUS).map(([value, meta]) => `<option value="${value}" ${value === selected ? "selected" : ""}>${meta.label}</option>`).join("");
  }
  function annotationTagHtml(annotation) {
    if (!annotation || !annotation.label) return `<span class="annotation-tag empty">未标注</span>`;
    const text = annotation.label_text || ANNOTATION_LABELS[annotation.label] || annotation.label;
    return `<span class="annotation-tag ann-${esc(annotation.label)}">${esc(text)}</span>`;
  }
  function renderLeadRow(lead) {
    const blind = state.blindMode || lead.blind === true;
    const contacts = contactLines(lead.contact || {});
    const contactHtml = contacts.length
      ? contacts.map((line) => `<div class="contact-line"><span class="kind">${line.kind}</span><span class="val" title="${esc(line.value)}">${esc(line.value)}</span></div>`).join("")
        + (lead.has_manual_contact ? `<span class="mini-tag manual">含手补</span>` : "")
      : `<span class="no-contact">未留联系方式</span>`;
    const videoLink = lead.latest_video_url ? `<a href="${esc(lead.latest_video_url)}" target="_blank" rel="noopener noreferrer">原视频 ${icon("external")}</a>` : "";
    const profileInline = lead.profile_url ? `<a class="profile-inline" href="${esc(lead.profile_url)}" target="_blank" rel="noopener noreferrer" title="直接打开抖音主页">主页 ${icon("external")}</a>` : "";
    const persona = lead.persona || "未识别", need = lead.need_type || "其他", yearTag = lead.year_tag || "未提及";
    const personaClass = persona === "未识别" ? "plain" : "persona";
    const needClass = need === "其他" ? "plain" : "need";
    const yearClass = yearTag === "未提及" ? "plain" : "year";
    const classifyHtml = blind
      ? `<span class="empty-note">盲标中已隐藏</span>`
      : `<div class="classify-cell"><div class="classify-main">
      <span class="profile-tag ${personaClass}">${esc(persona)}</span>
      <span class="profile-tag ${needClass}">${esc(need)}</span>
      <span class="profile-tag ${yearClass}">${esc(yearTag)}</span>
    </div><div class="classify-advice" title="${esc(lead.advice || "")}">${esc(lead.advice || "")}</div></div>`;
    const scoreHtml = blind
      ? `<div class="score-cell"><span class="soft-pill blind-pill">${icon("shield")} 盲标中 · 已隐藏</span></div>`
      : `<div class="score-cell"><div class="score-line"><span class="score-num">${lead.score}</span><span class="grade-pill grade-${lead.grade}">${lead.grade} · ${GRADE[lead.grade]?.label || ""}</span></div><div class="score-reasons">${signalChips(lead.signals, 2)}</div></div>`;
    let followBadge = "";
    if (lead.next_follow_at && !["converted", "invalid"].includes(lead.status)) {
      const dateStr = lead.next_follow_at.slice(0, 10);
      const isDue = dateStr <= localTodayStr();
      followBadge = `<div class="follow-badge-row"><span class="mini-tag ${isDue ? "due" : "upcoming"}">${isDue ? "待回访" : "回访"} ${esc(dateStr.slice(5))}</span></div>`;
    }
    const ipText = lead.ip_location || lead.region || "IP 未知";
    const activeTime = lead.last_active_at || "";
    const collectedTime = lead.last_collected_at || lead.last_seen;
    const timeTooltip = `真实活跃：${activeTime ? fmtDateTime(activeTime) : "未知"} · 最近采集：${fmtDateTime(collectedTime)} · 首次发现：${fmtDateTime(lead.first_seen)}`;
    const activeCellHtml = activeTime
      ? `${esc(fmtRelative(activeTime))}<div class="time-sub">${esc(fmtDate(activeTime))}</div>`
      : `未知<div class="time-sub">采 ${esc(fmtDate(collectedTime))}</div>`;
    const rowActionHtml = lead.is_deleted
      ? `<button class="row-action" type="button" data-restore-lead="${lead.id}">${icon("refresh")}恢复</button>`
      : `<button class="row-action" type="button" data-open-lead="${lead.id}">详情 ${icon("arrow")}</button>`;
    return `<tr data-lead-id="${lead.id}">
      <td><input type="checkbox" class="lead-check" data-id="${lead.id}" aria-label="选择 ${esc(lead.nickname)}" ${state.leads.selected.has(lead.id) ? "checked" : ""}></td>
      <td><div class="user-cell">${avatarHtml(lead.nickname)}<div style="min-width:0"><div class="nick" title="${esc(lead.nickname)}">${esc(lead.nickname)}</div><div class="meta"><span>${esc(ipText)}</span>${profileInline}${lead.data_mode === "demo" ? `<span class="mini-tag demo">演示</span>` : ""}${!blind && lead.is_creator ? `<span class="mini-tag creator">机构</span>` : ""}${!blind && lead.is_noise ? `<span class="mini-tag noise">水评</span>` : ""}</div></div></div></td>
      <td>${scoreHtml}</td>
      <td><div class="annotation-cell">${annotationTagHtml(lead.annotation)}</div></td>
      <td>${classifyHtml}</td>
      <td><div class="comment-cell"><div class="comment-text" title="${esc(lead.latest_text || "")}">${esc(lead.latest_text || "暂无评论正文")}</div><div class="comment-meta"><span class="kw-chip">${esc(lead.source_keyword || "未标记关键词")}</span><span>${lead.evidence_count || 0} 条证据</span>${videoLink}</div></div></td>
      <td><div class="contact-cell">${contactHtml}</div></td>
      <td><select class="status-select s-${lead.status}" data-status-select="${lead.id}" aria-label="跟进状态" ${lead.is_deleted ? "disabled" : ""}>${statusOptions(lead.status)}</select>${followBadge}</td>
      <td><div class="time-cell" title="${esc(timeTooltip)}">${activeCellHtml}</div></td>
      <td>${rowActionHtml}</td></tr>`;
  }
  function paginationNumbers(current, total) {
    if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1);
    const pages = [1], start = Math.max(2, current - 1), end = Math.min(total - 1, current + 1);
    if (start > 2) pages.push("…");
    for (let i = start; i <= end; i += 1) pages.push(i);
    if (end < total - 1) pages.push("…");
    pages.push(total);
    return pages;
  }
  function renderLeads() {
    const { items, total, page, pages } = state.leads;
    const hasItems = items.length > 0;
    $("#leadTableWrap").classList.toggle("hidden", !hasItems);
    $("#leadEmpty").classList.toggle("hidden", hasItems);
    $("#bulkBar").classList.add("hidden");
    $("#checkAllLeads").checked = false; $("#checkAllLeads").indeterminate = false;
    $("#tableTotalText").textContent = `共 ${total} 条线索`;
    $("#pageSizeText").textContent = `第 ${page} / ${pages} 页`;
    if (!hasItems) {
      $("#pagination").innerHTML = "";
      const filtered = hasActiveFilters();
      $("#leadEmptyTitle").textContent = filtered ? "没有符合条件的线索" : "线索池还是空的";
      $("#leadEmptyDesc").textContent = filtered ? "可以清空筛选条件查看全部线索，或者补充关键词后发起新一轮采集。" : "载入演示数据体验评分与跟进流程，或直接配置关键词发起一次采集。";
      $("#btnEmptyReset").classList.toggle("hidden", !filtered);
      $("#btnEmptySeed").classList.toggle("hidden", !!(state.overview && state.overview.kpis.demo > 0));
      return;
    }
    $("#leadTableBody").innerHTML = items.map(renderLeadRow).join("");
    const nums = paginationNumbers(page, pages);
    $("#pagination").innerHTML = `<button class="page-btn" data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>上一页</button>${nums.map((num) => num === "…" ? `<span style="padding:0 4px;color:var(--muted-2)">…</span>` : `<button class="page-btn ${num === page ? "active" : ""}" data-page="${num}">${num}</button>`).join("")}<button class="page-btn" data-page="${page + 1}" ${page >= pages ? "disabled" : ""}>下一页</button>`;
  }
  function updateBulkBar() {
    const count = state.leads.selected.size;
    const isTrash = state.filters.deleted === "1";
    $("#bulkBar").classList.toggle("hidden", count === 0); $("#bulkCount").textContent = count;
    $("#bulkStatus").classList.toggle("hidden", isTrash);
    $("#btnBulkApply").classList.toggle("hidden", isTrash);
    if ($("#btnBulkRestore")) $("#btnBulkRestore").classList.toggle("hidden", !isTrash);
    if ($("#btnBulkDeleteText")) $("#btnBulkDeleteText").textContent = isTrash ? "彻底删除" : "移入回收站";
    const boxes = $$(".lead-check", $("#leadTableBody"));
    boxes.forEach((box) => { box.checked = state.leads.selected.has(Number(box.dataset.id)); });
    const allBox = $("#checkAllLeads");
    allBox.checked = boxes.length > 0 && count === boxes.length;
    allBox.indeterminate = count > 0 && count < boxes.length;
  }
  async function updateLeadStatus(leadId, status) {
    try {
      const data = await api(`/api/leads/${leadId}${state.blindMode ? "?blind=1" : ""}`, { method: "PATCH", body: { status } });
      const item = state.leads.items.find((lead) => lead.id === leadId);
      if (item) item.status = status;
      const select = $(`[data-status-select="${leadId}"]`, $("#leadTableBody"));
      if (select) select.className = `status-select s-${status}`;
      if (state.currentLead && state.currentLead.id === leadId) {
        state.currentLead = data.lead;
        renderLeadDrawer(data.lead);
      }
      toast(`已更新为「${STATUS[status].label}」`);
      if (!state.blindMode) loadOverview().catch(() => {});
    } catch (error) { showError(error); loadLeads(state.leads.page).catch(() => {}); }
  }
  function resetLeadFilters() {
    state.quickView = "all";
    state.filters = emptyFilters();
    state.leads.sort = "score";
    syncFilterControls();
    loadLeads(1).then(() => { if (state.overview) renderOverview(); }).catch(showError);
  }
  function exportFiltered() {
    const params = buildFilterParams();
    window.location.href = `/api/leads/export?${params.toString()}`;
    toast("正在导出当前筛选结果为 CSV");
  }
  function exportExcelFiltered() {
    const params = buildFilterParams();
    window.location.href = `/api/leads/export.xlsx?${params.toString()}`;
    toast("正在生成 Excel：线索明细 + 分类统计");
  }

  // ---------- 线索详情抽屉 ----------
  function openDrawer() {
    $("#drawerOverlay").classList.add("open"); $("#leadDrawer").classList.add("open");
    $("#leadDrawer").setAttribute("aria-hidden", "false"); document.body.style.overflow = "hidden";
  }
  function closeDrawer() {
    $("#drawerOverlay").classList.remove("open"); $("#leadDrawer").classList.remove("open");
    $("#leadDrawer").setAttribute("aria-hidden", "true"); document.body.style.overflow = "";
    state.openLeadSeq++;
    state.currentLead = null;
    state.manualContactOpen = false;
  }
  function currentLeadIndex() {
    if (!state.currentLead) return -1;
    return state.leads.items.findIndex((item) => item.id === state.currentLead.id);
  }
  function navigateDrawer(delta) {
    const idx = currentLeadIndex();
    if (idx < 0) return;
    const nextIdx = idx + delta;
    if (nextIdx < 0 || nextIdx >= state.leads.items.length) return;
    openLead(state.leads.items[nextIdx].id);
  }
  function renderLeadDrawer(lead) {
    const contactItems = [];
    ["phones", "wechat", "qq"].forEach((kind) => (lead.contact?.[kind] || []).forEach((value) => contactItems.push({ kind: kind === "phones" ? "手机号" : kind === "wechat" ? "微信号" : "QQ", value })));
    const contactsHtml = contactItems.length
      ? `<div class="contact-grid">${contactItems.map((item) => `<div class="contact-box"><span class="kind">${item.kind}</span><span class="val">${esc(item.value)}</span><button type="button" data-copy-text="${esc(item.value)}" title="复制">${icon("copy")}</button></div>`).join("")}</div>`
      : `<div class="empty-note">该用户暂未在公开评论中留下联系方式。可在抖音互动拿到微信号后点击右上角“补录联系”。</div>`;
    const mc = lead.manual_contact || { phones: [], wechat: [], qq: [] };
    const manualFormHtml = `<div class="manual-contact-form ${state.manualContactOpen ? "" : "hidden"}" id="manualContactForm">
      <div class="manual-contact-grid">
        <input id="mcPhone" placeholder="手机号（多个用逗号分隔）" value="${esc((mc.phones || []).join(", "))}">
        <input id="mcWechat" placeholder="微信号" value="${esc((mc.wechat || []).join(", "))}">
        <input id="mcQQ" placeholder="QQ 号" value="${esc((mc.qq || []).join(", "))}">
      </div>
      <div style="display:flex;justify-content:flex-end;gap:6px">
        <button class="btn ghost xs" type="button" id="btnCancelManualContact">取消</button>
        <button class="btn primary xs" type="button" id="btnSaveManualContact">${icon("check")}保存补录</button>
      </div>
    </div>`;

    const positives = (lead.signals || []).filter((signal) => signal.points > 0).slice(0, 4);
    const summaryText = positives.length ? `命中：${positives.map((signal) => signal.label).join("、")}` : "暂未命中明显意向信号，可结合评论原文人工判断。";
    const signalsHtml = (lead.signals || []).map((signal) => `<span class="signal-chip ${signal.kind === "negative" ? "neg" : ""}">${esc(signal.label)} <b>${signal.points > 0 ? "+" : ""}${signal.points}</b></span>`).join("") || `<span class="empty-note">暂无评分依据</span>`;
    const scriptsHtml = (lead.scripts || []).map((script) => `
      <div class="script-box">
        <div class="script-head">
          <span class="script-kind">${icon("message")}${esc(script.title)}</span>
          <button class="btn soft xs" type="button" data-copy-text="${esc(script.text)}">${icon("copy")}复制话术</button>
        </div>
        <p class="script-text">${esc(script.text)}</p>
      </div>`).join("") || `<div class="empty-note">暂无可用话术</div>`;

    const evidenceHtml = (lead.evidences || []).map((item) => {
      const link = item.video_url ? `<a class="ev-link" href="${esc(item.video_url)}" target="_blank" rel="noopener noreferrer">${icon("external")}${esc(item.video_title || "查看原视频")}</a>` : `<span class="empty-note">${item.video_title ? esc(item.video_title) : "未记录视频链接"}</span>`;
      const timeLabel = item.comment_published_at ? `发布 ${fmtDateTime(item.comment_published_at)}` : `发布 未知 · 采集 ${fmtDateTime(item.captured_at)}`;
      return `<div class="evidence-card"><div class="ev-head"><span class="kw-chip">${esc(item.keyword || "未标记关键词")}</span><span>${esc(timeLabel)}</span>${item.author_region ? `<span>· IP ${esc(item.author_region)}</span>` : ""}${item.like_count ? `<span>· ${item.like_count} 赞</span>` : ""}</div><p class="ev-text">${esc(item.text)}</p><div class="ev-foot">${link}</div></div>`;
    }).join("") || `<div class="empty-note">暂无评论证据</div>`;

    const followLogsHtml = (lead.follow_logs || []).length
      ? `<div class="log-timeline">${lead.follow_logs.map((entry) => {
        const transition = entry.status_from && entry.status_to && entry.status_from !== entry.status_to
          ? `${STATUS[entry.status_from]?.label || entry.status_from} → ${STATUS[entry.status_to]?.label || entry.status_to}`
          : (entry.action_type === "trash" ? "移入回收站" : entry.action_type === "restore" ? "从回收站恢复" : (STATUS[entry.status_to]?.label || "记录更新"));
        const sourceTag = entry.source === "batch" ? `<span class="mini-tag">批量</span> ` : "";
        return `<div class="log-item"><div class="log-item-head"><span>${sourceTag}${esc(transition)}${entry.next_follow_at ? ` · 回访 ${esc(entry.next_follow_at)}` : ""}</span><span>${esc(fmtDateTime(entry.created_at))}</span></div>${entry.content ? `<div class="log-item-body">${esc(entry.content)}</div>` : ""}</div>`;
      }).join("")}</div>`
      : "";

    const modeTag = lead.data_mode === "demo" ? `<span class="mini-tag demo">演示数据</span>` : `<span class="mini-tag">真实数据</span>`;
    const blind = state.blindMode || lead.blind === true;
    const creatorTag = (!blind && lead.is_creator) ? `<span class="mini-tag creator">创作者 / 机构号</span>` : "";
    const noiseTag = (!blind && lead.is_noise) ? `<span class="mini-tag noise">纯水评</span>` : "";
    const profileLink = lead.profile_url ? `<a class="btn ghost xs" href="${esc(lead.profile_url)}" target="_blank" rel="noopener noreferrer">${icon("external")}抖音主页</a>` : "";
    const latestVideo = (lead.evidences || []).find((item) => item.video_url);
    const videoBtn = latestVideo ? `<a class="btn soft xs" href="${esc(latestVideo.video_url)}" target="_blank" rel="noopener noreferrer">${icon("play")}来源视频</a>` : "";
    const persona = lead.persona || "未识别", need = lead.need_type || "其他", yearTag = lead.year_tag || "未提及";
    const needLabels = ["培训报班", "备考资料", "报名政策", "考试时间", "费用/分数", "院校选择", "专业选择", "意向表达"];
    const tagClass = (tag) => {
      if (tag === persona && persona !== "未识别") return "persona";
      if (tag === yearTag && yearTag !== "未提及") return "year";
      if (needLabels.includes(tag)) return "need";
      return "plain";
    };
    const profileTagsHtml = (lead.tags || []).length
      ? lead.tags.map((tag) => `<span class="profile-tag ${tagClass(tag)}">${esc(tag)}</span>`).join("")
      : `<span class="empty-note">暂无详细标签</span>`;
    const classifyCard = `<div class="drawer-section"><h3>详细分类画像</h3>
      <div class="profile-grid">
        <div class="profile-item"><div class="k">人群身份</div><div class="v">${esc(persona)}</div></div>
        <div class="profile-item"><div class="k">核心需求</div><div class="v">${esc(need)}</div></div>
        <div class="profile-item"><div class="k">目标年份</div><div class="v">${esc(yearTag)}</div></div>
      </div>
      <div class="advice-box"><b>跟进建议：</b>${esc(lead.advice || "先人工查看评论原文与主页，判断是否为目标考生。")}</div>
      <div class="profile-tags">${profileTagsHtml}</div>
    </div>`;

    const idx = currentLeadIndex(), pageLen = state.leads.items.length;
    const navHtml = idx >= 0
      ? `<div class="drawer-nav">
          <button class="icon-btn" type="button" id="btnPrevLead" aria-label="上一条" title="上一条 (快捷键 K)" ${idx <= 0 ? "disabled" : ""}>${icon("chevron-left")}</button>
          <span class="drawer-pos">${idx + 1}/${pageLen}</span>
          <button class="icon-btn" type="button" id="btnNextLead" aria-label="下一条" title="下一条 (快捷键 J)" ${idx >= pageLen - 1 ? "disabled" : ""}>${icon("chevron-right")}</button>
        </div>`
      : "";

    const creatorStatusText = lead.manual_creator === true ? "已人工标为机构号"
      : (lead.manual_creator === false ? "已人工排除机构号" : (lead.is_creator ? "自动识别为机构/创作者" : "自动识别为普通用户"));
    const creatorOverrideHtml = `<div class="creator-override-row">
      <span>${icon("shield")} ${esc(creatorStatusText)}</span>
      <div class="creator-override-actions">
        ${lead.is_creator
          ? `<button class="btn soft xs" type="button" data-creator-override="false">取消机构号</button>`
          : `<button class="btn ghost xs" type="button" data-creator-override="true">标为机构号</button>`}
        ${lead.manual_creator !== null ? `<button class="btn text xs" type="button" data-creator-override="auto">恢复自动</button>` : ""}
      </div>
    </div>`;

    const regionSummaryParts = [`IP ${lead.ip_location || "未知"}`];
    if (lead.mentioned_region) regionSummaryParts.push(`提及 ${lead.mentioned_region}`);
    if (lead.college_region) regionSummaryParts.push(`院校 ${lead.college_region}`);
    const regionSummary = regionSummaryParts.join(" · ");
    const footDeleteBtn = lead.is_deleted
      ? `<button class="btn soft sm" type="button" id="btnRestoreLead">${icon("refresh")}恢复线索</button>`
      : `<button class="btn danger sm" type="button" id="btnDeleteLead">${icon("trash")}移入回收站</button>`;

    const v4Preview = (!blind && lead.v4_preview) ? lead.v4_preview : null;
    const drawerV4Html = v4Preview ? `<details class="drawer-v4-box">
      <summary><span>新引擎对照（${esc(v4Preview.version_code || "v4")} · 100分制）</span><span class="compare-scores"><span class="grade-pill grade-${esc(v4Preview.grade)}">${esc(v4Preview.grade)} · ${v4Preview.score}分</span><span class="change-pill change-${esc(v4Preview.grade_change)}">${CHANGE_LABEL[v4Preview.grade_change] || "—"}</span></span></summary>
      ${renderDimBarsHtml(v4Preview.dimensions || [])}
      ${renderV4FlagsHtml(v4Preview)}
      <div class="compare-explain">${esc(v4Preview.explanation || "")}</div>
    </details>` : "";

    $("#drawerContent").innerHTML = `<div class="drawer-head">${avatarHtml(lead.nickname)}<div class="who"><h2>${esc(lead.nickname)}</h2><div class="sub">${modeTag}${creatorTag}${noiseTag}<span>${esc(regionSummary)}</span><span>·</span><span class="mono" title="${esc(lead.platform_user_id || "")}">${esc(lead.platform_user_id ? `ID ${lead.platform_user_id.slice(0, 18)}${lead.platform_user_id.length > 18 ? "…" : ""}` : "无稳定平台 ID")}</span></div></div>${navHtml}<button class="icon-btn" type="button" id="btnCloseDrawer" aria-label="关闭">${icon("x")}</button></div>
      <div class="drawer-body">
        ${blind
          ? `<div class="drawer-section"><div class="blind-banner"><svg aria-hidden="true"><use href="#i-shield"></use></svg><span>盲标模式：已隐藏自动评分、分级、画像、评分依据与跟进话术。请仅依据公开评论原文、联系方式与证据时间线独立判断并标注。</span></div></div>`
          : `<div class="drawer-section"><div class="score-summary-row"><div class="score-stat"><b>${lead.score}</b><small>意向分</small></div><div class="summary-main"><div class="line"><span class="grade-pill grade-${lead.grade}">${lead.grade} · ${GRADE[lead.grade]?.label || ""}</span><span class="soft-pill" style="background:var(--neutral-soft);color:var(--muted)">${lead.evidences?.length || 0} 条评论证据</span></div><div class="meta-text">${esc(summaryText)}</div></div></div><div class="signal-list">${signalsHtml}</div>${drawerV4Html}${creatorOverrideHtml}</div>
        ${classifyCard}
        <div class="drawer-section"><div class="card-head-row"><h3>跟进话术</h3><span class="muted" style="font-size:11.5px">结合考生画像自动生成</span></div><div class="script-list">${scriptsHtml}</div></div>`}
        ${annotationSectionHtml(lead.annotation || null)}
        <div class="drawer-section"><div class="card-head-row"><h3>联系方式</h3><button class="btn soft xs" type="button" id="btnToggleManualContact">${icon("plus")}补录联系</button></div>${contactsHtml}${manualFormHtml}</div>
        <div class="drawer-section"><h3>跟进记录与回访</h3>
          <div class="follow-grid">
            <div class="field"><label for="drawerStatus">跟进状态</label><select id="drawerStatus">${statusOptions(lead.status)}</select></div>
            <div class="field"><label for="drawerNextFollow">下次回访日期</label><input id="drawerNextFollow" type="date" value="${esc((lead.next_follow_at || "").slice(0, 10))}">
              <div class="quick-date-row">
                <button class="quick-date-btn" type="button" data-quick-days="1">明天</button>
                <button class="quick-date-btn" type="button" data-quick-days="3">3天后</button>
                <button class="quick-date-btn" type="button" data-quick-days="7">7天后</button>
                <button class="quick-date-btn" type="button" data-quick-days="clear">清除</button>
              </div>
            </div>
          </div>
          <div class="field" style="margin-top:10px"><label for="drawerNote">跟进备注</label><textarea id="drawerNote" maxlength="1000" placeholder="例如：已私信发送公办院校对比表，约明天回访…">${esc(lead.note || "")}</textarea></div>
          <div class="follow-actions"><button class="btn primary sm" type="button" id="btnSaveFollow">${icon("check")}保存跟进</button><span class="muted" style="font-size:11.5px">首次发现 ${esc(fmtDateTime(lead.first_seen))} · 最近采集 ${esc(fmtDateTime(lead.last_collected_at || lead.last_seen))} · 真实活跃 ${esc(lead.last_active_at ? fmtDateTime(lead.last_active_at) : "未知")}</span></div>
          ${followLogsHtml}
        </div>
        <div class="drawer-section"><h3>公开评论证据 · ${lead.evidences?.length || 0} 条</h3><div class="timeline">${evidenceHtml}</div></div>
      </div>
      <div class="drawer-foot"><div class="left">${profileLink}${videoBtn}</div>${footDeleteBtn}</div>`;

    $("#btnCloseDrawer").addEventListener("click", closeDrawer);
    if ($("#btnPrevLead")) $("#btnPrevLead").addEventListener("click", () => navigateDrawer(-1));
    if ($("#btnNextLead")) $("#btnNextLead").addEventListener("click", () => navigateDrawer(1));
    $("#btnSaveFollow").addEventListener("click", saveFollow);
    if ($("#btnDeleteLead")) $("#btnDeleteLead").addEventListener("click", deleteCurrentLead);
    if ($("#btnRestoreLead")) $("#btnRestoreLead").addEventListener("click", () => restoreLeadsFromUi([lead.id], true));
    $("#btnToggleManualContact").addEventListener("click", () => {
      state.manualContactOpen = !state.manualContactOpen;
      $("#manualContactForm").classList.toggle("hidden", !state.manualContactOpen);
    });
    $("#btnCancelManualContact").addEventListener("click", () => {
      state.manualContactOpen = false;
      $("#manualContactForm").classList.add("hidden");
    });
    $("#btnSaveManualContact").addEventListener("click", saveManualContact);
    $$("[data-quick-days]", $("#drawerContent")).forEach((btn) => {
      btn.addEventListener("click", () => {
        const val = btn.dataset.quickDays;
        $("#drawerNextFollow").value = val === "clear" ? "" : addDaysStr(Number(val));
      });
    });
    $$("[data-creator-override]", $("#drawerContent")).forEach((btn) => {
      btn.addEventListener("click", () => applyCreatorOverride(btn.dataset.creatorOverride));
    });
    if ($("#btnSaveAnnotation")) $("#btnSaveAnnotation").addEventListener("click", saveAnnotation);
    if ($("#btnClearAnnotation")) $("#btnClearAnnotation").addEventListener("click", clearAnnotation);
    const annSection = $("#annotationSection");
    if (annSection) {
      const markDraft = () => {
        bumpAnnotationDraftSeq(lead.id);
        const saveBtn = $("#btnSaveAnnotation");
        if (saveBtn) saveBtn.disabled = false;
      };
      $$('input[name="annotationLabel"]', annSection).forEach((el) => el.addEventListener("change", markDraft));
      const noteInput = $("#annotationNote"); if (noteInput) noteInput.addEventListener("input", markDraft);
      const annotatorInput = $("#annotationAnnotator"); if (annotatorInput) annotatorInput.addEventListener("input", markDraft);
    }
  }

  // ---------- 人工标注（独立于自动评分持久化） ----------
  function annotationSectionHtml(annotation) {
    const ann = annotation || null;
    const options = Object.entries(ANNOTATION_LABELS).map(([key, label]) => `
      <label class="annotation-option">
        <input type="radio" name="annotationLabel" value="${key}" ${ann && ann.label === key ? "checked" : ""}>
        <span>${esc(label)}</span>
      </label>`).join("");
    const statusText = ann
      ? `<span class="annotation-tag ann-${esc(ann.label)}">${esc(ann.label_text || ANNOTATION_LABELS[ann.label] || ann.label)}</span>`
      : `<span class="annotation-tag empty">未标注</span>`;
    const metaText = ann
      ? `第 ${Number(ann.revision) || 1} 次修订 · 更新于 ${esc(fmtDateTime(ann.updated_at))}${ann.annotator ? ` · 标注人 ${esc(ann.annotator)}` : ""}`
      : "尚未人工标注";
    return `<div class="drawer-section annotation-section" id="annotationSection">
      <div class="card-head-row"><h3>人工标注</h3><span class="annotation-status">当前：${statusText}</span></div>
      <div class="annotation-options" role="radiogroup" aria-label="人工标签">${options}</div>
      <div class="field"><label for="annotationNote">标注备注（可选）</label><textarea id="annotationNote" maxlength="1000" placeholder="记录判断依据，例如：评论明确询问 2027 年单招报名时间，目标考生。">${esc(ann ? ann.note || "" : "")}</textarea></div>
      <div class="field"><label for="annotationAnnotator">标注人（可选）</label><input id="annotationAnnotator" type="text" maxlength="60" value="${esc(ann ? ann.annotator || "" : "")}" placeholder="例如：张老师" autocomplete="off"></div>
      <div class="annotation-foot">
        <button class="btn primary sm" type="button" id="btnSaveAnnotation">${icon("check")}保存标注</button>
        ${ann ? `<button class="btn ghost sm" type="button" id="btnClearAnnotation">${icon("trash")}清除标注</button>` : ""}
        <span class="annotation-meta">${metaText}</span>
      </div>
      <div class="eval-callout">人工标注单独存放：重新评分、重复采集、修改跟进状态或联系方式、过期清理都不会覆盖或删除；仅手动彻底删除线索时一并删除。</div>
    </div>`;
  }
  // 标注变更后按线索 id 精确回写本地状态（抽屉、线索列表、抽样列表），不依赖“当前抽屉”是谁
  function syncAnnotationToState(leadId, annotation) {
    if (leadId == null) return;
    const value = annotation || null;
    const match = (lead) => lead && Number(lead.id) === Number(leadId);
    if (match(state.currentLead)) state.currentLead.annotation = value;
    const item = state.leads.items.find(match);
    if (item) item.annotation = value;
    const samples = (state.sample && state.sample.items) || [];
    const sampleItem = samples.find(match);
    if (sampleItem) sampleItem.annotation = value;
  }
  // 按当前抽样参数（种子、每层条数、仅未标注、盲标）重新拉取抽样结果，保持范围与评估一致
  async function refreshSample() {
    const sample = state.sample;
    if (!sample) return;
    const blind = sample.blind === true || state.blindMode;
    const params = new URLSearchParams();
    if (!blind) { const grade = $("#sampleGrade") ? $("#sampleGrade").value : ""; if (grade) params.set("grade", grade); }
    params.set("limit", String(sample.limit || 10));
    params.set("seed", sample.seed || "");
    if (sample.only_unannotated) params.set("only_unannotated", "1");
    if (blind) params.set("blind", "1");
    const seq = ++state.sampleSeq;
    try {
      const data = await api(`/api/annotations/sample?${params.toString()}`);
      if (seq !== state.sampleSeq || blind !== state.blindMode || !state.sample) return;
      state.sample = data;
      const seedInput = $("#sampleSeed"); if (seedInput) seedInput.value = data.seed || "";
      renderSample();
    } catch (error) { if (seq === state.sampleSeq) showError(error); }
  }
  function annotationLeadKey(leadId) { return String(Number(leadId)); }
  function getAnnotationSeq(leadId) { return Number(state.annotationSeqByLead[annotationLeadKey(leadId)] || 0); }
  function nextAnnotationSeq(leadId) {
    const key = annotationLeadKey(leadId);
    const next = Number(state.annotationSeqByLead[key] || 0) + 1;
    state.annotationSeqByLead[key] = next;
    return next;
  }
  function isLatestAnnotationSeq(leadId, seq) { return seq === getAnnotationSeq(leadId); }
  function getAnnotationCommittedSeq(leadId) { return Number(state.annotationCommittedSeqByLead[annotationLeadKey(leadId)] || 0); }
  function getAnnotationDraftSeq(leadId) { return Number(state.annotationDraftSeqByLead[annotationLeadKey(leadId)] || 0); }
  function bumpAnnotationDraftSeq(leadId) {
    const key = annotationLeadKey(leadId);
    const next = Number(state.annotationDraftSeqByLead[key] || 0) + 1;
    state.annotationDraftSeqByLead[key] = next;
    return next;
  }
  function syncAnnotationDrawerStatus(leadId, annotation, draftChanged) {
    if (!state.currentLead || Number(state.currentLead.id) !== Number(leadId)) return;
    if (!draftChanged) {
      renderLeadDrawer(state.currentLead);
      return;
    }
    // 请求在途期间用户已修改草稿：仅同步状态标签、修订信息与清除按钮，不覆盖表单草稿输入
    const section = $("#annotationSection");
    if (!section) return;
    const ann = annotation || null;
    const statusEl = $(".annotation-status", section);
    if (statusEl) {
      const badge = ann
        ? `<span class="annotation-tag ann-${esc(ann.label)}">${esc(ann.label_text || ANNOTATION_LABELS[ann.label] || ann.label)}</span>`
        : `<span class="annotation-tag empty">未标注</span>`;
      statusEl.innerHTML = `当前：${badge}`;
    }
    const metaEl = $(".annotation-meta", section);
    if (metaEl) {
      metaEl.textContent = ann
        ? `第 ${Number(ann.revision) || 1} 次修订 · 更新于 ${fmtDateTime(ann.updated_at)}${ann.annotator ? ` · 标注人 ${ann.annotator}` : ""}`
        : "尚未人工标注";
    }
    const clearBtn = $("#btnClearAnnotation");
    if (ann && !clearBtn) {
      const saveBtn = $("#btnSaveAnnotation");
      if (saveBtn) {
        saveBtn.insertAdjacentHTML("afterend", `<button class="btn ghost sm" type="button" id="btnClearAnnotation">${icon("trash")}清除标注</button>`);
        const added = $("#btnClearAnnotation");
        if (added) added.addEventListener("click", clearAnnotation);
      }
    } else if (!ann && clearBtn) {
      clearBtn.remove();
    }
  }
  async function saveAnnotation() {
    const lead = state.currentLead;
    if (!lead) return;
    const leadId = lead.id;
    const selected = document.querySelector('input[name="annotationLabel"]:checked');
    if (!selected) { toast("请先选择一个六类人工标签", "error"); return; }
    const button = $("#btnSaveAnnotation");
    const body = { label: selected.value, note: $("#annotationNote").value, annotator: $("#annotationAnnotator").value.trim() };
    const seq = nextAnnotationSeq(leadId);
    const draftSeq = getAnnotationDraftSeq(leadId);
    if (button) button.disabled = true;
    try {
      const data = await api(`/api/leads/${leadId}/annotation`, { method: "PUT", body });
      // 同一线索按请求序号保护：若期间已有更新的保存或清除请求，丢弃迟到响应
      if (!isLatestAnnotationSeq(leadId, seq)) return;
      const saved = data.annotation || null;
      state.annotationCommittedSeqByLead[annotationLeadKey(leadId)] = seq;
      state.annotationLatestByLead[annotationLeadKey(leadId)] = saved;
      // 只回写被保存的那条线索；若期间已切到别的线索，不覆盖当前抽屉；若草稿已修改，不覆盖草稿
      syncAnnotationToState(leadId, saved);
      syncAnnotationDrawerStatus(leadId, saved, getAnnotationDraftSeq(leadId) !== draftSeq);
      await loadLeads(state.leads.page);
      if (!isLatestAnnotationSeq(leadId, seq)) return;
      await refreshSample();
      if (!isLatestAnnotationSeq(leadId, seq)) return;
      if (state.evaluation || state.view === "evaluation") loadEvaluation().catch(() => {});
      toast(`已保存人工标注：${ANNOTATION_LABELS[saved.label] || saved.label}`);
    } catch (error) {
      if (isLatestAnnotationSeq(leadId, seq)) showError(error);
    } finally {
      if (isLatestAnnotationSeq(leadId, seq) && state.currentLead && Number(state.currentLead.id) === Number(leadId)) {
        const b = $("#btnSaveAnnotation");
        if (b) b.disabled = false;
      }
    }
  }
  async function clearAnnotation() {
    const lead = state.currentLead;
    if (!lead) return;
    const leadId = lead.id;
    confirmDialog({
      title: "清除该条人工标注？",
      message: `将清除「${esc(lead.nickname)}」的人工标签、备注与标注人，线索本身与自动评分不受影响。`,
      confirmText: "清除标注", danger: true,
      onConfirm: async () => {
        const seq = nextAnnotationSeq(leadId);
        const draftSeq = getAnnotationDraftSeq(leadId);
        try {
          await api(`/api/leads/${leadId}/annotation`, { method: "DELETE" });
          if (!isLatestAnnotationSeq(leadId, seq)) return;
          state.annotationCommittedSeqByLead[annotationLeadKey(leadId)] = seq;
          state.annotationLatestByLead[annotationLeadKey(leadId)] = null;
          syncAnnotationToState(leadId, null);
          syncAnnotationDrawerStatus(leadId, null, getAnnotationDraftSeq(leadId) !== draftSeq);
          await loadLeads(state.leads.page);
          if (!isLatestAnnotationSeq(leadId, seq)) return;
          await refreshSample();
          if (!isLatestAnnotationSeq(leadId, seq)) return;
          if (state.evaluation || state.view === "evaluation") loadEvaluation().catch(() => {});
          toast("已清除人工标注");
        } catch (error) {
          if (isLatestAnnotationSeq(leadId, seq)) throw error;
        }
      },
    });
  }
  async function openLead(leadId) {
    const seq = ++state.openLeadSeq;
    const committedSeq = getAnnotationCommittedSeq(leadId);
    try {
      state.manualContactOpen = false;
      const blind = state.blindMode;
      const params = new URLSearchParams();
      if (blind) params.set("blind", "1");
      else if (state.scoring.compareVersionId) params.set("version_id", state.scoring.compareVersionId);
      const qs = params.toString();
      const data = await api(`/api/leads/${leadId}${qs ? `?${qs}` : ""}`);
      // 丢弃过期响应：已关闭抽屉、已打开另一条线索、或盲标模式已切换
      if (seq !== state.openLeadSeq || blind !== state.blindMode) return;
      const key = annotationLeadKey(leadId);
      if (committedSeq !== getAnnotationCommittedSeq(leadId) && Object.prototype.hasOwnProperty.call(state.annotationLatestByLead, key)) {
        data.lead.annotation = state.annotationLatestByLead[key];
      }
      state.currentLead = data.lead;
      renderLeadDrawer(data.lead);
      openDrawer();
    } catch (error) { if (seq === state.openLeadSeq) showError(error); }
  }
  async function saveFollow() {
    if (!state.currentLead) return;
    const leadId = state.currentLead.id;
    const button = $("#btnSaveFollow");
    const status = $("#drawerStatus").value;
    const note = $("#drawerNote").value;
    const next_follow_at = $("#drawerNextFollow").value;
    button.disabled = true;
    try {
      const data = await api(`/api/leads/${leadId}${state.blindMode ? "?blind=1" : ""}`, { method: "PATCH", body: { status, note, next_follow_at } });
      const item = state.leads.items.find((lead) => lead.id === data.lead.id);
      if (item) { item.status = status; item.note = note; item.next_follow_at = data.lead.next_follow_at; }
      // 只有仍停留在同一条线索时才刷新抽屉，避免把上一条的响应写到另一条上
      if (state.currentLead && state.currentLead.id === data.lead.id) { state.currentLead = data.lead; renderLeadDrawer(data.lead); }
      if (state.leads.items.length) renderLeads();
      if (!state.blindMode) await loadOverview();
      toast("跟进信息与记录已保存");
    } catch (error) { showError(error); } finally { button.disabled = false; }
  }
  async function saveManualContact() {
    if (!state.currentLead) return;
    const leadId = state.currentLead.id;
    const button = $("#btnSaveManualContact");
    const manual_contact = {
      phones: $("#mcPhone").value.trim(),
      wechat: $("#mcWechat").value.trim(),
      qq: $("#mcQQ").value.trim(),
    };
    button.disabled = true;
    try {
      const data = await api(`/api/leads/${leadId}${state.blindMode ? "?blind=1" : ""}`, { method: "PATCH", body: { manual_contact } });
      if (state.currentLead && state.currentLead.id === leadId) {
        state.currentLead = data.lead;
        state.manualContactOpen = false;
        renderLeadDrawer(data.lead);
      }
      if (state.blindMode) await loadLeads(state.leads.page);
      else await Promise.all([loadLeads(state.leads.page), loadOverview()]);
      toast("补录联系方式已保存（重算评分时永久保留）");
    } catch (error) { showError(error); } finally { button.disabled = false; }
  }
  async function applyCreatorOverride(mode) {
    if (!state.currentLead) return;
    const leadId = state.currentLead.id;
    const manual_creator = mode === "auto" ? null : (mode === "true");
    try {
      const data = await api(`/api/leads/${leadId}${state.blindMode ? "?blind=1" : ""}`, { method: "PATCH", body: { manual_creator } });
      if (state.currentLead && state.currentLead.id === leadId) { state.currentLead = data.lead; renderLeadDrawer(data.lead); }
      if (state.blindMode) await loadLeads(state.leads.page);
      else await Promise.all([loadLeads(state.leads.page), loadOverview()]);
      toast(mode === "true" ? "已标为机构号并重算评分" : (mode === "false" ? "已取消机构号标记并重算评分" : "已恢复自动判定"));
    } catch (error) { showError(error); }
  }
  function deleteCurrentLead() {
    if (!state.currentLead) return;
    const lead = state.currentLead;
    const leadId = lead.id;
    confirmDialog({
      title: "将线索移入回收站？", message: `将把「${esc(lead.nickname)}」移入回收站，可在回收站中随时恢复。`, confirmText: "移入回收站", danger: true,
      onConfirm: async () => {
        await api(`/api/leads/${leadId}`, { method: "DELETE" });
        if (state.currentLead && state.currentLead.id === leadId) closeDrawer();
        if (state.blindMode) await loadLeads(state.leads.page);
        else await Promise.all([loadOverview(), loadLeads(state.leads.page)]);
        if (state.evaluation || state.view === "evaluation") loadEvaluation().catch(() => {});
        refreshSample();
        toast("线索已移入回收站");
      },
    });
  }
  async function restoreLeadsFromUi(ids, closeAfter = false) {
    if (!ids.length) return;
    try {
      const data = await api("/api/leads/restore", { method: "POST", body: { ids } });
      if (closeAfter) closeDrawer();
      toast(`已从回收站恢复 ${data.affected} 条线索`);
      await Promise.all([loadOverview(), loadLeads(state.leads.page)]);
    } catch (error) { showError(error); }
  }

  // ---------- P1-08 评分重构 · 新旧并行对比与规则版本管理 ----------
  function renderDimBarsHtml(dimensions) {
    if (!dimensions || !dimensions.length) return "";
    return `<div class="dim-bars">${dimensions.map((d) => {
      const pct = d.weight ? Math.min(100, Math.round((Number(d.points || 0) / Number(d.weight)) * 100)) : 0;
      const matched = (d.matched || []).length ? `<div class="dim-bar-matched">${esc(d.matched.join(" · "))}</div>` : "";
      return `<div class="dim-bar-row"><div class="dim-bar-top"><span>${esc(d.label)}</span><b>${Number(d.points || 0)} / ${Number(d.weight || 0)}</b></div><div class="dim-bar-track"><span class="dim-bar-fill" style="width:${pct}%"></span></div>${matched}</div>`;
    }).join("")}</div>`;
  }
  function renderV4FlagsHtml(v4) {
    const chips = [];
    (v4.penalties || []).forEach((p) => chips.push(`<span class="reason neg">${esc(p.label)} ${p.points}</span>`));
    (v4.caps || []).forEach((c) => chips.push(`<span class="reason neg">上限：${esc(c.label)}（≤${c.max_score}分）</span>`));
    (v4.ignored_signals || []).forEach((s) => chips.push(`<span class="reason">${esc(s)}</span>`));
    return chips.length ? `<div class="compare-flags">${chips.join("")}</div>` : "";
  }
  function isStrictIntText(raw) {
    return /^\d+$/.test(String(raw ?? "").trim());
  }
  function getSelectedV4Version() {
    const versions = state.scoring.versions || [];
    const targetId = String(state.scoring.compareVersionId || "");
    return versions.find((v) => v.engine === "v4" && String(v.id) === targetId)
      || state.scoring.activeV4Version
      || versions.find((v) => v.engine === "v4")
      || null;
  }
  function syncSandboxVersionBadge() {
    const badge = $("#sandboxVersionBadge");
    if (!badge) return;
    const ver = getSelectedV4Version();
    if (!ver) { badge.textContent = "试算版本：—"; return; }
    const parsed = parseScoringFormConfigStrict();
    const isModified = parsed.ok && JSON.stringify(parsed.config) !== JSON.stringify(ver.config);
    badge.textContent = `试算版本：${ver.version_code}（${ver.name}）${isModified ? " · 含未保存试调" : ""}`;
  }
  function fillScoringConfigForm(config) {
    const cfg = config || state.scoring.defaultV4Config;
    if (!cfg) return;
    const meta = state.scoring.dimensionMeta || [];
    const holder = $("#scoringWeightsGrid");
    if (holder) {
      holder.innerHTML = meta.map((dim) => {
        const val = cfg.weights?.[dim.key] ?? dim.default_weight;
        return `<div class="field"><label for="v4w_${dim.key}"><span>${esc(dim.label)}</span><small>默认 ${dim.default_weight}</small></label><input id="v4w_${dim.key}" data-v4-weight="${dim.key}" type="number" step="1" min="0" max="100" value="${val}" title="${esc(dim.desc)}"></div>`;
      }).join("");
      $$("[data-v4-weight]", holder).forEach((input) => input.addEventListener("input", updateScoringWeightSum));
    }
    const th = cfg.thresholds || { grade_s: 75, grade_a: 50, grade_b: 25 };
    if ($("#v4GradeS")) $("#v4GradeS").value = th.grade_s;
    if ($("#v4GradeA")) $("#v4GradeA").value = th.grade_a;
    if ($("#v4GradeB")) $("#v4GradeB").value = th.grade_b;
    updateScoringWeightSum();
  }
  function parseScoringFormConfigStrict() {
    const weights = {};
    const weightInputs = $$("[data-v4-weight]");
    for (const input of weightInputs) {
      const raw = String(input.value ?? "").trim();
      if (!isStrictIntText(raw)) {
        return { ok: false, error: `权重「${input.dataset.v4Weight}」必须是整数，不允许小数` };
      }
      weights[input.dataset.v4Weight] = Number(raw);
    }
    const thDefs = [
      ["grade_s", "#v4GradeS", "S 类阈值"],
      ["grade_a", "#v4GradeA", "A 类阈值"],
      ["grade_b", "#v4GradeB", "B 类阈值"],
    ];
    const thresholds = {};
    for (const [key, sel, label] of thDefs) {
      const raw = String($(sel)?.value ?? "").trim();
      if (!isStrictIntText(raw)) {
        return { ok: false, error: `${label}必须是整数，不允许小数` };
      }
      thresholds[key] = Number(raw);
    }
    return { ok: true, config: { weights, thresholds } };
  }
  function updateScoringWeightSum() {
    const parsed = parseScoringFormConfigStrict();
    const badge = $("#scoringWeightSum");
    if (!parsed.ok) {
      if (badge) {
        badge.textContent = "仅支持整数";
        badge.classList.add("invalid");
      }
      syncSandboxVersionBadge();
      return;
    }
    const { weights, thresholds } = parsed.config;
    const sum = Object.values(weights).reduce((acc, n) => acc + n, 0);
    if (badge) {
      badge.textContent = `总权重 ${sum} / 100`;
      badge.classList.toggle("invalid", sum !== 100);
    }
    const cPrev = $("#v4GradeCPreview");
    if (cPrev) cPrev.value = `< ${thresholds.grade_b} 分`;
    syncSandboxVersionBadge();
  }
  async function selectScoringCompareVersion(versionId, { reloadCompare = true } = {}) {
    const ver = (state.scoring.versions || []).find((v) => v.engine === "v4" && String(v.id) === String(versionId));
    if (!ver) return;
    state.scoring.compareVersionId = String(ver.id);
    fillScoringConfigForm(ver.config);
    renderScoringVersions();
    syncSandboxVersionBadge();
    if (reloadCompare) await loadScoringCompare(1);
    if (!state.blindMode && state.currentLead && $("#leadDrawer").classList.contains("open")) {
      openLead(state.currentLead.id);
    }
  }
  function renderScoringVersions() {
    const versions = state.scoring.versions || [];
    const active = state.scoring.activeVersion;
    const activeBadge = $("#scoringActiveBadge");
    if (activeBadge) {
      activeBadge.textContent = active ? `当前激活：${active.version_code}（${active.engine.toUpperCase()}）` : "当前激活：—";
    }
    const cnt = $("#scoringVersionCount");
    if (cnt) cnt.textContent = `${versions.length} 个版本`;

    const sel = $("#compareVersionSelect");
    if (sel) {
      const v4List = versions.filter((v) => v.engine === "v4");
      const currentId = String(state.scoring.compareVersionId || state.scoring.activeV4Version?.id || "");
      sel.innerHTML = v4List.map((v) => `<option value="${v.id}" ${String(v.id) === currentId ? "selected" : ""}>${esc(v.version_code)} · ${esc(v.name)}</option>`).join("");
    }

    const holder = $("#scoringVersionList");
    if (!holder) return;
    holder.innerHTML = versions.map((v) => {
      const th = v.engine === "v4"
        ? `阈值 S≥${v.config?.thresholds?.grade_s ?? 75} / A≥${v.config?.thresholds?.grade_a ?? 50} / B≥${v.config?.thresholds?.grade_b ?? 25}`
        : `旧版阈值 A≥${v.config?.grade_a ?? 32} / B≥${v.config?.grade_b ?? 16}`;
      const compareBtn = v.engine === "v4"
        ? `<button class="btn soft xs" type="button" data-compare-version="${v.id}">用于对比</button>`
        : "";
      const rollbackBtn = v.is_active
        ? `<span class="mini-tag manual">当前激活</span>`
        : `<button class="btn ghost xs" type="button" data-rollback-version="${v.id}">${v.engine === "v3" ? "回退旧版" : "切换/回退"}</button>`;
      return `<div class="scoring-version-item ${v.is_active ? "active" : ""}">
        <div class="scoring-version-main">
          <div class="scoring-version-title">
            <span class="mono">${esc(v.version_code)}</span>
            <span>${esc(v.name)}</span>
            <span class="mini-tag">${esc(v.engine.toUpperCase())}</span>
            ${v.is_builtin ? `<span class="mini-tag">内置</span>` : ""}
          </div>
          <div class="scoring-version-meta">${esc(th)}${v.note ? ` · ${esc(v.note)}` : ""}</div>
        </div>
        <div class="scoring-version-actions">${compareBtn}${rollbackBtn}</div>
      </div>`;
    }).join("") || `<div class="eval-muted">暂无规则版本</div>`;
  }
  async function loadScoringVersions() {
    const data = await api("/api/scoring/versions");
    state.scoring.versions = data.versions || [];
    state.scoring.activeVersion = data.active_version || null;
    state.scoring.activeV4Version = data.active_v4_version || null;
    state.scoring.defaultV4Config = data.default_v4_config || null;
    state.scoring.dimensionMeta = data.dimension_meta || [];
    const selected = getSelectedV4Version();
    if (selected) state.scoring.compareVersionId = String(selected.id);
    fillScoringConfigForm(selected?.config || state.scoring.defaultV4Config);
    renderScoringVersions();
    syncSandboxVersionBadge();
  }
  async function loadScoringCompare(page = 1) {
    if (state.blindMode) { applyBlindMask(); return; }
    const seq = ++state.scoring.compareSeq;
    const f = state.scoring.filters;
    const params = new URLSearchParams({ page: String(Math.max(1, Number(page) || 1)), page_size: "15" });
    if (state.scoring.compareVersionId) params.set("version_id", state.scoring.compareVersionId);
    if (f.data_mode) params.set("data_mode", f.data_mode);
    if (f.change_type) params.set("change_type", f.change_type);
    if (f.legacy_grade) params.set("legacy_grade", f.legacy_grade);
    if (f.new_grade) params.set("new_grade", f.new_grade);
    if (f.q) params.set("q", f.q);
    try {
      const data = await api(`/api/scoring/compare?${params.toString()}`);
      if (seq !== state.scoring.compareSeq || state.blindMode) return;
      state.scoring.compare = data;
      renderScoringCompare();
    } catch (error) { if (seq === state.scoring.compareSeq) showError(error); }
  }
  async function loadScoringView() {
    applyBlindMask();
    if (state.blindMode) return;
    await loadScoringVersions();
    await loadScoringCompare(1);
  }
  function renderScoringCompare() {
    const data = state.scoring.compare;
    if (!data || data.blind) return;
    const s = data.summary || {};
    const rv = data.rule_version || {};
    if ($("#scoringScopeText")) $("#scoringScopeText").textContent = `对比范围：${data.scope?.description || "—"}`;
    if ($("#compareRuleBadge")) $("#compareRuleBadge").textContent = `对比版本：${rv.version_code || "—"}（${rv.name || ""}）`;

    const lg = s.legacy_grades || {};
    const ng = s.new_grades || {};
    const mx = s.transition_matrix || {};
    const align = s.annotation_alignment || {};
    const alignHtml = (align.v3_a_valid || align.v4_sa_valid)
      ? `<div class="eval-callout">人工标注对照（只读）：旧版 A 类精确率 <b>${fmtPct(align.v3_a_precision)}</b>（${align.v3_a_high_intent}/${align.v3_a_valid}） · 新版 S+A 类精确率 <b>${fmtPct(align.v4_sa_precision)}</b>（${align.v4_sa_high_intent}/${align.v4_sa_valid}）</div>`
      : "";

    const matrixRows = ["A", "B", "C"].map((oldG) => {
      const cells = ["S", "A", "B", "C"].map((newG) => {
        const val = Number(mx[oldG]?.[newG] || 0);
        return `<td class="${val > 0 ? "matrix-cell-nonzero" : ""}">${val}</td>`;
      }).join("");
      return `<tr><th>旧 ${oldG} 类（${lg[oldG] || 0}）</th>${cells}</tr>`;
    }).join("");

    $("#scoringSummary").innerHTML = `
      <div class="eval-progress-grid">
        <div class="eval-stat"><small>对比线索总数</small><b>${s.total || 0}</b></div>
        <div class="eval-stat"><small>等级升级</small><b>${s.upgraded || 0}</b></div>
        <div class="eval-stat"><small>等级降级</small><b>${s.downgraded || 0}</b></div>
        <div class="eval-stat"><small>等级不变</small><b>${s.unchanged || 0}</b></div>
        <div class="eval-stat"><small>平均分对比</small><b>${s.avg_legacy_score ?? 0} → ${s.avg_new_score ?? 0}</b></div>
        <div class="eval-stat"><small>触发拦截 / 负向</small><b>${s.capped_count || 0} / ${s.penalized_count || 0}</b></div>
      </div>
      <div class="scoring-summary-grid">
        <div class="eval-mis-card">
          <div class="eval-mis-title">等级分布对照 <span class="eval-muted">旧 3 级 vs 新 4 级（S/A/B/C）</span></div>
          <div class="eval-chips">
            <span class="eval-chip">旧 A <b>${lg.A || 0}</b></span>
            <span class="eval-chip">旧 B <b>${lg.B || 0}</b></span>
            <span class="eval-chip">旧 C <b>${lg.C || 0}</b></span>
          </div>
          <div class="eval-chips">
            <span class="eval-chip"><span class="grade-pill grade-S">S</span> <b>${ng.S || 0}</b></span>
            <span class="eval-chip"><span class="grade-pill grade-A">A</span> <b>${ng.A || 0}</b></span>
            <span class="eval-chip"><span class="grade-pill grade-B">B</span> <b>${ng.B || 0}</b></span>
            <span class="eval-chip"><span class="grade-pill grade-C">C</span> <b>${ng.C || 0}</b></span>
          </div>
          <div class="eval-muted">视频标题年份未计入个人届别：<b>${s.video_year_ignored_count || 0}</b> 条 · 地域仅筛选不参与意向加分。</div>
        </div>
        <div class="matrix-wrap">
          <table class="matrix-table" aria-label="新旧等级转移矩阵">
            <thead><tr><th>旧 \\ 新</th><th>新 S</th><th>新 A</th><th>新 B</th><th>新 C</th></tr></thead>
            <tbody>${matrixRows}</tbody>
          </table>
        </div>
      </div>${alignHtml}`;

    const items = data.items || [];
    $("#compareTotalText").textContent = `筛选匹配 ${data.total || 0} 条 · 第 ${data.page || 1} / ${data.pages || 1} 页`;
    if (!items.length) {
      $("#scoringCompareList").innerHTML = `<div class="empty-compact">当前筛选条件下暂无对比线索。</div>`;
      $("#comparePagination").innerHTML = "";
      return;
    }
    $("#scoringCompareList").innerHTML = `<div class="compare-list">${items.map((item) => {
      const v3 = item.legacy || {}, v4 = item.v4 || {};
      const deltaStr = item.score_delta > 0 ? `+${item.score_delta}` : `${item.score_delta}`;
      return `<div class="compare-item" data-compare-lead="${item.id}">
        <div class="compare-item-head">
          <div class="compare-user">
            <strong>${esc(item.nickname)}</strong>
            ${item.data_mode === "demo" ? `<span class="mini-tag demo">演示</span>` : `<span class="mini-tag">真实</span>`}
            <span class="mini-tag">IP ${esc(item.ip_location || "未知")}（仅筛选）</span>
            ${annotationTagHtml(item.annotation)}
          </div>
          <div class="compare-scores">
            <span class="eval-muted">旧</span><span class="grade-pill grade-${esc(v3.grade)}">${esc(v3.grade)} · ${v3.score}</span>
            <span class="eval-muted">→ 新</span><span class="grade-pill grade-${esc(v4.grade)}">${esc(v4.grade)} · ${v4.score}</span>
            <span class="change-pill change-${esc(item.grade_change)}">${CHANGE_LABEL[item.grade_change] || "—"} (${deltaStr})</span>
            <button class="btn soft xs" type="button" data-open-lead="${item.id}">详情</button>
          </div>
        </div>
        <div class="compare-text">${esc(item.latest_text || "暂无评论正文")}</div>
        ${renderDimBarsHtml(v4.dimensions || [])}
        ${renderV4FlagsHtml(v4)}
        <div class="compare-explain">${esc(v4.explanation || "")}</div>
      </div>`;
    }).join("")}</div>`;

    const p = data.page || 1, pages = data.pages || 1;
    const nums = paginationNumbers(p, pages);
    $("#comparePagination").innerHTML = `<button class="page-btn" data-compare-page="${p - 1}" ${p <= 1 ? "disabled" : ""}>上一页</button>${nums.map((n) => n === "…" ? `<span style="padding:0 4px;color:var(--muted-2)">…</span>` : `<button class="page-btn ${n === p ? "active" : ""}" data-compare-page="${n}">${n}</button>`).join("")}<button class="page-btn" data-compare-page="${p + 1}" ${p >= pages ? "disabled" : ""}>下一页</button>`;
  }
  async function saveScoringVersion(event) {
    event.preventDefault();
    const parsed = parseScoringFormConfigStrict();
    if (!parsed.ok) { toast(parsed.error, "error"); return; }
    const { weights, thresholds } = parsed.config;
    const name = ($("#v4VersionName")?.value || "").trim();
    const note = ($("#v4VersionNote")?.value || "").trim();
    const activate = Boolean($("#v4ActivateOnSave")?.checked);
    const btn = $("#btnSaveScoringVersion");
    if (btn) btn.disabled = true;
    try {
      const data = await api("/api/scoring/versions", {
        method: "POST",
        body: { name, note, weights, thresholds, activate },
      });
      state.scoring.versions = data.versions || [];
      state.scoring.activeVersion = data.active_version || null;
      state.scoring.activeV4Version = data.active_v4_version || null;
      if ($("#v4VersionName")) $("#v4VersionName").value = "";
      if ($("#v4VersionNote")) $("#v4VersionNote").value = "";
      if (data.version?.id) await selectScoringCompareVersion(data.version.id, { reloadCompare: true });
      else { renderScoringVersions(); await loadScoringCompare(1); }
      toast(`已保存规则版本 ${data.version.version_code}（未覆盖旧评分）`);
    } catch (error) { showError(error); } finally { if (btn) btn.disabled = false; }
  }
  async function rollbackScoringVersion(targetIdOrLegacy, confirmLabel) {
    confirmDialog({
      title: `一键回退/切换至「${esc(confirmLabel)}」？`,
      message: "将把当前激活规则切换为所选版本，保留全部历史版本，不覆盖历史旧评分（v3），也不修改人工标注。",
      confirmText: "确认切换",
      onConfirm: async () => {
        const url = targetIdOrLegacy === "legacy"
          ? "/api/scoring/rollback-legacy"
          : `/api/scoring/versions/${Number(targetIdOrLegacy)}/rollback`;
        const data = await api(url, { method: "POST", body: {} });
        state.scoring.versions = data.versions || [];
        state.scoring.activeVersion = data.active_version || null;
        state.scoring.activeV4Version = data.active_v4_version || null;
        const targetV4Id = data.version?.engine === "v4"
          ? data.version.id
          : (state.scoring.activeV4Version?.id || state.scoring.compareVersionId);
        if (targetV4Id) await selectScoringCompareVersion(targetV4Id, { reloadCompare: true });
        else { renderScoringVersions(); await loadScoringCompare(1); }
        toast(`已回退/切换至规则版本 ${data.version.version_code}`);
      },
    });
  }
  async function runSandbox() {
    const raw = ($("#sandboxComments")?.value || "").trim();
    const comments = raw.split(/\n+/).map((line) => line.trim()).filter(Boolean);
    if (!comments.length) { toast("请先输入至少一条试算评论", "warn"); return; }
    const parsed = parseScoringFormConfigStrict();
    if (!parsed.ok) { toast(parsed.error, "error"); return; }
    const selectedVer = getSelectedV4Version();
    const configOverride = selectedVer && JSON.stringify(parsed.config) === JSON.stringify(selectedVer.config)
      ? null
      : parsed.config;
    const btn = $("#btnRunSandbox");
    if (btn) btn.disabled = true;
    try {
      const data = await api("/api/scoring/evaluate-text", {
        method: "POST",
        body: {
          comments,
          video_title: ($("#sandboxVideoTitle")?.value || "").trim(),
          author_region: ($("#sandboxRegion")?.value || "").trim(),
          is_creator: Boolean($("#sandboxIsCreator")?.checked),
          version_id: selectedVer ? selectedVer.id : (state.scoring.compareVersionId || null),
          v4_config: configOverride,
        },
      });
      const v3 = data.legacy, v4 = data.v4;
      const deltaStr = data.score_delta > 0 ? `+${data.score_delta}` : `${data.score_delta}`;
      const v3Signals = (v3.signals || []).map((s) => `<span class="reason ${s.kind === "negative" ? "neg" : ""}">${esc(s.label)} ${s.points > 0 ? "+" : ""}${s.points}</span>`).join("") || `<span class="eval-muted">无命中信号</span>`;
      $("#sandboxResult").innerHTML = `<div class="sandbox-compare-grid">
        <div class="sandbox-panel">
          <div class="sandbox-panel-head"><strong>旧版引擎（v3 基线）</strong><span class="grade-pill grade-${esc(v3.grade)}">${esc(v3.grade)} · ${GRADE[v3.grade]?.label || ""}</span></div>
          <div class="sandbox-score-big">${v3.score} <small class="eval-muted">分</small></div>
          <div class="eval-muted" style="margin:6px 0">画像：${esc(v3.persona)} · ${esc(v3.need_type)} · ${esc(v3.year_tag)}</div>
          <div class="compare-flags">${v3Signals}</div>
        </div>
        <div class="sandbox-panel">
          <div class="sandbox-panel-head">
            <strong>新版引擎（${esc(v4.version_code || "v4")} · 100分制）</strong>
            <span class="compare-scores"><span class="grade-pill grade-${esc(v4.grade)}">${esc(v4.grade)} · ${GRADE[v4.grade]?.label || ""}</span><span class="change-pill change-${esc(data.grade_change)}">${CHANGE_LABEL[data.grade_change] || "—"} (${deltaStr})</span></span>
          </div>
          <div class="sandbox-score-big">${v4.score} <small class="eval-muted">/ 100 分（正向 ${v4.raw_positive} / 负向 ${v4.total_penalty}）</small></div>
          ${renderDimBarsHtml(v4.dimensions || [])}
          ${renderV4FlagsHtml(v4)}
          <div class="compare-explain">${esc(v4.explanation || "")}</div>
        </div>
      </div>`;
    } catch (error) { showError(error); } finally { if (btn) btn.disabled = false; }
  }

  // ---------- 关键词库 ----------
  async function loadKeywords() {
    const [keywordData, suggestionData] = await Promise.all([api("/api/keywords"), api("/api/keywords/suggestions")]);
    state.keywords = keywordData.items || []; state.suggestions = suggestionData.items || [];
    renderKeywords();
  }
  function renderKeywords() {
    const enabledCount = state.keywords.filter((item) => item.enabled).length;
    $("#keywordCountText").textContent = `${enabledCount} 个启用 · 共 ${state.keywords.length} 个`;
    $("#keywordList").innerHTML = state.keywords.map((item) => `<div class="keyword-row"><label class="switch" title="${item.enabled ? "点击停用" : "点击启用"}"><input type="checkbox" data-kw-toggle="${item.id}" ${item.enabled ? "checked" : ""}><span></span></label><div class="main-info"><div class="kw-name ${item.enabled ? "" : "off"}">${esc(item.keyword)}<span class="priority p${item.priority}">P${item.priority} · ${PRIORITY_LABEL[item.priority] || "拓展"}</span></div><div class="kw-sub">${esc(item.notes || "暂无备注")} · 已采集证据 ${item.evidence_count || 0} 条 · 关联 A/B 线索 ${item.qualified_count || 0} 条</div></div><button class="icon-btn" type="button" data-kw-delete="${item.id}" title="删除关键词">${icon("trash")}</button></div>`).join("") || `<div class="empty-compact">关键词库为空，先在上方添加一个关键词。</div>`;
    $("#suggestionList").innerHTML = state.suggestions.slice(0, 10).map((item) => `<div class="suggest-item"><span title="${esc(item.keyword)}">${esc(item.keyword)}</span><button type="button" data-add-suggestion="${esc(item.keyword)}" title="加入关键词库">+</button></div>`).join("") || `<div class="empty-compact">建议词已全部加入关键词库。</div>`;
    $("#btnAddAllSuggestions").disabled = state.suggestions.length === 0;
    renderTaskKeywordPicker();
  }
  async function addKeyword(keyword, priority = 2, notes = "") {
    await api("/api/keywords", { method: "POST", body: { keyword, priority, notes } });
    await Promise.all([loadKeywords(), loadOverview()]);
  }

  // ---------- 任务与全局轮询 ----------
  function ensureTaskSelection() {
    const enabled = state.keywords.filter((item) => item.enabled).map((item) => item.keyword);
    const valid = new Set([...enabled, ...state.extraTaskKeywords]);
    Array.from(state.selectedTaskKeywords).forEach((keyword) => { if (!valid.has(keyword)) state.selectedTaskKeywords.delete(keyword); });
    if (!state.taskSelectionInitialized && state.keywords.length) { enabled.slice(0, 4).forEach((keyword) => state.selectedTaskKeywords.add(keyword)); state.taskSelectionInitialized = true; }
  }
  function renderExtraKeywordTags() {
    $("#extraKeywordTags").innerHTML = state.extraTaskKeywords.map((keyword) => `<span class="kw-chip" style="height:24px;padding:0 4px 0 8px;gap:4px">${esc(keyword)}<button type="button" data-remove-extra-kw="${esc(keyword)}" style="border:0;background:transparent;color:#277562;font-size:14px;line-height:1;padding:0 2px" title="移除">×</button></span>`).join("");
  }
  function renderTaskKeywordPicker() {
    const picker = $("#taskKeywordPicker");
    if (!picker) return;
    ensureTaskSelection();
    const all = Array.from(new Set([...state.keywords.filter((item) => item.enabled).map((item) => item.keyword), ...state.extraTaskKeywords]));
    picker.innerHTML = all.map((keyword) => `<label class="kw-pick"><input type="checkbox" data-task-kw value="${esc(keyword)}" ${state.selectedTaskKeywords.has(keyword) ? "checked" : ""}><span>${esc(keyword)}</span></label>`).join("") || `<span class="no-contact">还没有启用中的关键词，可先在“关键词库”添加，或在下方临时补充。</span>`;
    $("#selectedKwCount").textContent = `已选 ${state.selectedTaskKeywords.size} 个`;
    renderExtraKeywordTags();
  }
  function currentTaskMode() { const checked = $('input[name="taskMode"]:checked'); return checked ? checked.value : "demo"; }
  function renderTaskModeHint() {
    const hint = $("#taskModeHint");
    if (!hint) return;
    if (currentTaskMode() === "demo") {
      hint.textContent = "演示模式使用内置合成评论，不会访问抖音，适合先熟悉评分与跟进流程。";
      $("#btnCreateTask").innerHTML = `${icon("play")}开始演示采集`;
    } else {
      const missing = state.system && state.system.playwright_installed === false;
      const isWin = state.system && String(state.system.platform || "").toLowerCase() === "windows";
      hint.textContent = missing
        ? (isWin ? "真实采集依赖尚未安装。请先双击项目目录下的「1_首次安装.bat」，完成后再发起。" : "真实采集依赖尚未安装。请先在终端运行 ./start.sh install-collector，安装完成后再发起。")
        : "真实模式会自动跳过外省视频与冷却期内重复视频；首次使用请在“系统设置”打开 Chrome 扫码登录。";
      $("#btnCreateTask").innerHTML = `${icon("radar")}开始真实采集`;
    }
  }
  function syncTaskIpFilter() {
    const filter = $("#taskIpFilter");
    if (!filter) return;
    const settings = (state.overview && state.overview.settings) || {};
    filter.checked = settings.only_target_province !== false;
    const label = $("#taskIpProvince");
    if (label) label.textContent = settings.province || "湖南";
  }
  async function loadTasks() { const data = await api("/api/tasks"); state.tasks = data.items || []; renderTasks(); updateLiveDot(); }
  function renderTasks() {
    const tasks = state.tasks;
    $("#taskCountText").textContent = `${tasks.length} 个任务`;
    if (!tasks.length) { $("#taskList").innerHTML = `<div class="card empty-compact">还没有采集任务。选择关键词后点击上方“开始演示采集”，先看看完整流程。</div>`; return; }
    $("#taskList").innerHTML = tasks.map((task) => {
      const stats = task.stats || {}, active = isTaskActive(task);
      const progress = Math.max(0, Math.min(100, Number(stats.progress || (["completed", "partial_success", "no_results", "all_filtered"].includes(task.status) ? 100 : 0))));
      const duration = task.started_at ? fmtDuration(task.started_at, task.finished_at) : "";
      const keywordChips = (task.keywords || []).slice(0, 8).map((keyword) => `<span class="kw-chip">${esc(keyword)}</span>`).join("") + ((task.keywords || []).length > 8 ? `<span class="reason">+${task.keywords.length - 8}</span>` : "");
      const message = stats.message || (task.status === "queued" ? "等待启动采集进程…" : "");
      const current = stats.current_keyword && active ? ` · 当前词：${esc(stats.current_keyword)}` : "";
      const failureReason = task.failure_reason || task.error || "";
      const failedItems = task.failed_items || [];
      const canRetryFailed = !active && (failedItems.length > 0 || ["partial_success", "failed", "login_expired", "waiting_verification", "interrupted"].includes(task.status));
      const videosAttempted = Number(stats.videos_attempted ?? 0);
      const videosSucceeded = Number(stats.videos_succeeded ?? stats.scanned_videos ?? 0);
      const videosFailed = Number(stats.videos_failed ?? 0);
      const videoStatChip = videosAttempted > 0
        ? `<span class="stat-chip">视频成功 <b>${videosSucceeded}</b>/${videosAttempted}</span>`
        : `<span class="stat-chip">视频 <b>${stats.scanned_videos || 0}</b></span>`;
      const extraStats = [
        videosFailed > 0 ? `<span class="stat-chip" style="background:#fff1ee;color:#a8524a">视频失败 <b>${videosFailed}</b></span>` : "",
        Number(stats.skipped_videos_region || 0) > 0 ? `<span class="stat-chip">跳过外省视频 <b>${stats.skipped_videos_region}</b></span>` : "",
        Number(stats.skipped_videos_dup || 0) > 0 ? `<span class="stat-chip">跳过重复视频 <b>${stats.skipped_videos_dup}</b></span>` : "",
        Number(stats.replies_expanded || 0) > 0 ? `<span class="stat-chip">展开回复 <b>${stats.replies_expanded}</b></span>` : "",
      ].join("");
      return `<div class="card task-item ${task.status}"><div class="task-head"><div style="min-width:0"><div class="task-title"><strong>${esc(task.name)}</strong><span class="status-badge ts-${task.status}">${TASK_STATUS[task.status] || task.status}</span><span class="mode-badge ${task.mode}">${task.mode === "demo" ? "演示采集" : "真实采集"}</span></div><div class="task-meta"><span>#${task.id}</span>${task.parent_task_id ? `<span class="sep">·</span><span>重试自 #${task.parent_task_id}</span>` : ""}<span class="sep">·</span><span>${esc(fmtDateTime(task.created_at))}</span><span class="sep">·</span><span>${(task.keywords || []).length} 个关键词</span>${duration ? `<span class="sep">·</span><span>耗时 ${esc(duration)}</span>` : ""}</div></div></div>
        <div class="task-body"><div class="progress-line"><div class="progress-track"><span class="progress-fill" style="width:${progress}%"></span></div><span class="progress-pct">${progress}%</span></div><div class="task-message">${esc(message)}${current}</div><div class="task-stats">${videoStatChip}<span class="stat-chip">评论 <b>${stats.comments_seen || 0}</b></span><span class="stat-chip">新线索 <b>${stats.new_leads || 0}</b></span><span class="stat-chip">更新线索 <b>${stats.updated_leads || 0}</b></span><span class="stat-chip">新证据 <b>${stats.new_evidence || 0}</b></span><span class="stat-chip">跳过重复 <b>${stats.skipped || 0}</b></span>${extraStats}${Number(stats.errors || 0) > 0 ? `<span class="stat-chip" style="background:#fff1ee;color:#a8524a">失败项 <b>${Math.max(Number(stats.errors || 0), failedItems.length)}</b></span>` : ""}</div>${Number(stats.filtered_region || 0) > 0 ? `<div class="task-message" style="color:#98620d">IP 属地筛选：已跳过 <b>${stats.filtered_region}</b> 条外省或无属地的评论</div>` : ""}${failureReason ? `<div class="task-error">${esc(failureReason)}</div>` : ""}<div class="task-keywords">${keywordChips}</div></div>
        <div class="task-actions"><button class="btn soft xs" type="button" data-task-log="${task.id}">${icon("terminal")}运行日志</button>${active ? `<button class="btn danger xs" type="button" data-task-stop="${task.id}">${icon("stop")}停止任务</button>` : ""}${canRetryFailed ? `<button class="btn soft xs" type="button" data-task-retry-failed="${task.id}">${icon("refresh")}重试失败部分</button>` : ""}${!active ? `<button class="btn ghost xs" type="button" data-task-restart="${task.id}">${icon("refresh")}全部重跑</button>` : ""}<span class="spacer"></span>${!active ? `<button class="btn text xs" type="button" data-task-delete="${task.id}" style="color:var(--muted)">${icon("trash")}删除记录</button>` : ""}</div></div>`;
    }).join("");
  }
  function scheduleTaskPoll() {
    if (state.taskPollTimer) window.clearTimeout(state.taskPollTimer);
    state.taskPollTimer = null;
    if (!hasActiveTasks()) return;
    const interval = state.view === "tasks" ? 1800 : 5000;
    state.taskPollTimer = window.setTimeout(async () => {
      state.taskPollTimer = null;
      try {
        const data = await api("/api/tasks");
        state.tasks = data.items || [];
        if (state.view === "tasks") renderTasks();
        await loadOverview();
        const stillActive = state.tasks.some((task) => isTaskActive(task));
        $("#navLiveDot").classList.toggle("hidden", !stillActive);
        if (!stillActive && state.hadActiveTask) {
          state.hadActiveTask = false;
          toast("采集任务已结束，最新线索已刷新！");
          if (state.view === "leads") await loadLeads(state.leads.page || 1);
          return;
        }
        if (stillActive) scheduleTaskPoll();
      } catch (error) {
        scheduleTaskPoll();
      }
    }, interval);
  }
  async function openTaskLog(taskId) {
    openModal({ title: `运行日志 · 任务 #${taskId}`, wide: true, body: `<pre class="log-pre" id="logPre">正在读取日志…</pre>`, footer: `<button class="btn soft sm" type="button" id="btnRefreshLog">${icon("refresh")}刷新日志</button><button class="btn ghost sm" type="button" data-close-modal>关闭</button>` });
    const loadLog = async () => {
      const data = await api(`/api/tasks/${taskId}/log`);
      const pre = $("#logPre"); if (pre) { pre.textContent = data.log || "暂无日志输出。任务启动后日志会显示在这里。"; pre.scrollTop = pre.scrollHeight; }
    };
    try { await loadLog(); } catch (error) { const pre = $("#logPre"); if (pre) pre.textContent = `日志读取失败：${error.message}`; }
    const refresh = $("#btnRefreshLog"); if (refresh) refresh.addEventListener("click", () => loadLog().catch(showError));
  }
  async function submitTaskForm(event) {
    event.preventDefault();
    const mode = currentTaskMode();
    if (mode === "real" && state.system && state.system.playwright_installed === false) {
      const isWin = String(state.system.platform || "").toLowerCase() === "windows";
      toast(isWin ? "尚未安装 Playwright，请先双击「1_首次安装.bat」" : "尚未安装 Playwright，请先在终端运行 ./start.sh install-collector", "error", 4800);
      return;
    }
    const keywords = Array.from(state.selectedTaskKeywords);
    if (!keywords.length) { toast("请至少选择一个关键词", "warn"); return; }
    const button = $("#btnCreateTask"), original = button.innerHTML;
    button.disabled = true; button.textContent = "正在启动…";
    try {
      if (mode === "real") {
        const ipFilter = $("#taskIpFilter").checked;
        const current = state.overview && state.overview.settings
          ? state.overview.settings.only_target_province !== false : true;
        if (current !== ipFilter) {
          const savedSettings = await api("/api/settings", { method: "PATCH", body: { only_target_province: ipFilter } });
          if (state.overview) state.overview.settings = savedSettings.settings;
        }
      }
      const config = {
        max_videos: Math.max(1, Math.min(200, Number($("#taskMaxVideos").value) || 12)),
        max_comments: Math.max(1, Math.min(500, Number($("#taskMaxComments").value) || 80)),
        include_replies: $("#taskIncludeReplies") ? $("#taskIncludeReplies").checked : true,
        max_reply_expands: 5,
        publish_time: $("#taskPublishTime") ? $("#taskPublishTime").value : "0",
        sort_type: $("#taskSortType") ? $("#taskSortType").value : "0",
        skip_recent_hours: Math.max(0, Math.min(720, Number($("#taskSkipHours")?.value ?? 24))),
        wait_captcha: true,
      };
      const data = await api("/api/tasks", { method: "POST", body: { name: $("#taskName").value.trim(), mode, keywords, config } });
      $("#taskName").value = ""; state.extraTaskKeywords = []; renderTaskKeywordPicker();
      state.hadActiveTask = true;
      toast(data.task.mode === "demo" ? "演示采集已启动" : "真实采集已启动，Chrome 窗口即将打开");
      await Promise.all([loadTasks(), loadOverview()]); scheduleTaskPoll();
    } catch (error) { showError(error); } finally { button.disabled = false; button.innerHTML = original; renderTaskModeHint(); }
  }

  // ---------- 数据导入 ----------
  const IMPORT_EXAMPLE = [
    { text: "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", nickname: "示例用户A", author_id: "example_001", author_region: "湖南·长沙", keyword: "湖南单招", video_title: "湖南单招院校推荐", is_creator: false },
    { text: "A类，湖南石油化工职业技术学院，学考253，机会大吗？", nickname: "示例用户B", author_id: "example_002", author_region: "湖南·株洲", keyword: "湖南单招学校", video_title: "2027湖南单招公办院校解析", is_creator: false },
  ];
  const CSV_ALIASES = {
    text: ["text", "content", "comment", "评论", "评论内容", "内容", "最新评论", "代表评论"],
    nickname: ["nickname", "author_name", "author", "昵称", "用户名", "用户昵称"],
    author_id: ["author_id", "sec_uid", "uid", "用户id", "抖音用户id", "平台用户id"],
    author_region: ["author_region", "region", "ip_label", "属地", "地域", "ip属地"],
    keyword: ["keyword", "source_keyword", "关键词", "来源关键词"],
    video_id: ["video_id", "aweme_id", "视频id"], video_title: ["video_title", "视频标题"],
    video_url: ["video_url", "视频链接", "评论视频"], profile_url: ["profile_url", "author_url", "主页链接"],
    like_count: ["like_count", "点赞数"], is_creator: ["is_creator", "是否创作者"],
    data_mode: ["data_mode", "数据模式"], captured_at: ["captured_at", "采集时间", "发现时间"],
  };
  const CSV_REVERSE = {};
  Object.entries(CSV_ALIASES).forEach(([canonical, aliases]) => aliases.forEach((alias) => { CSV_REVERSE[alias.toLowerCase()] = canonical; }));

  function parseCSV(text) {
    let source = String(text || ""); if (source.charCodeAt(0) === 0xfeff) source = source.slice(1);
    const rows = []; let row = [], field = "", inQuotes = false;
    for (let i = 0; i < source.length; i += 1) {
      const ch = source[i];
      if (inQuotes) { if (ch === '"') { if (source[i + 1] === '"') { field += '"'; i += 1; } else inQuotes = false; } else field += ch; }
      else if (ch === '"' && field === "") inQuotes = true;
      else if (ch === ",") { row.push(field); field = ""; }
      else if (ch === "\n" || ch === "\r") { if (ch === "\r" && source[i + 1] === "\n") i += 1; row.push(field); rows.push(row); row = []; field = ""; }
      else field += ch;
    }
    if (field !== "" || row.length) { row.push(field); rows.push(row); }
    const nonEmpty = rows.filter((cells) => cells.some((cell) => String(cell).trim() !== ""));
    if (nonEmpty.length < 2) throw new Error("CSV 至少需要表头和一行数据");
    const mappedHeaders = nonEmpty[0].map((cell) => CSV_REVERSE[cell.trim().toLowerCase()] || null);
    if (!mappedHeaders.some((header) => header === "text")) throw new Error("CSV 缺少 text（或“评论 / 内容 / 最新评论”）列");
    const records = [];
    nonEmpty.slice(1).forEach((cells) => {
      const record = {};
      mappedHeaders.forEach((key, index) => { if (!key) return; const value = String(cells[index] == null ? "" : cells[index]).trim(); if (value !== "") record[key] = value; });
      if (record.is_creator != null) record.is_creator = ["true", "1", "是", "yes", "y"].includes(String(record.is_creator).toLowerCase());
      if (record.data_mode === "演示数据" || record.data_mode === "demo") record.data_mode = "demo";
      else if (record.data_mode === "真实数据" || record.data_mode === "real") record.data_mode = "real";
      if (record.text) records.push(record);
    });
    return records;
  }
  function parseImportText(text) {
    const trimmed = String(text || "").trim();
    if (!trimmed) throw new Error("请先粘贴 JSON 或读取一个 JSON / CSV 文件");
    let data;
    try { data = JSON.parse(trimmed); } catch (error) { throw new Error("JSON 格式有误，请检查括号、引号和逗号"); }
    let records;
    if (Array.isArray(data)) records = data;
    else if (data && Array.isArray(data.records)) records = data.records;
    else if (data && typeof data === "object" && (data.text || data.content || data.comment)) records = [data];
    else throw new Error("JSON 需要是记录数组，或 { \"records\": [...] } 结构");
    if (!records.length) throw new Error("没有可导入的记录");
    if (records.length > 3000) throw new Error("单次最多导入 3000 条记录，请分批导入");
    return records;
  }
  function updateImportPreview() {
    const text = $("#importTextarea").value.trim(), node = $("#importLineCount");
    if (!text) { node.textContent = "等待输入"; return; }
    try { node.textContent = `已识别 ${parseImportText(text).length} 条记录`; } catch (error) { node.textContent = "格式待检查"; }
  }
  function handleImportFile(file) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const text = String(reader.result || "");
        const records = file.name.toLowerCase().endsWith(".csv") ? parseCSV(text) : parseImportText(text);
        if (records.length > 3000) throw new Error("文件超过 3000 条记录，请拆分后导入");
        $("#importTextarea").value = JSON.stringify(records, null, 2); updateImportPreview();
        toast(`已读取 ${records.length} 条记录，确认数据标记后点击“导入并评分”`);
      } catch (error) { showError(error); }
    };
    reader.onerror = () => toast("文件读取失败", "error");
    reader.readAsText(file, "utf-8");
  }
  async function doImport() {
    const button = $("#btnDoImport"); let records;
    try { records = parseImportText($("#importTextarea").value); } catch (error) { showError(error); return; }
    button.disabled = true; button.textContent = "正在导入…";
    try {
      const data = await api("/api/import", { method: "POST", body: { records, data_mode: $("#importMode").value } });
      const box = $("#importResult"); box.classList.remove("hidden");
      box.innerHTML = `导入完成：收到 <b>${data.received}</b> 条，新增线索 <b>${data.new_leads}</b> 条，合并更新 <b>${data.updated_leads}</b> 条，新增评论证据 <b>${data.new_evidence}</b> 条，跳过重复/无效 <b>${data.skipped}</b> 条，IP 属地筛选跳过 <b>${data.filtered_region || 0}</b> 条。<button class="btn text xs" type="button" id="btnImportGoLeads" style="margin-left:4px">去线索池查看 ${icon("arrow")}</button>`;
      toast(`导入完成，新增 ${data.new_leads} 条线索，更新 ${data.updated_leads} 条`);
      await loadOverview(); if (state.view === "leads") await loadLeads(1);
    } catch (error) { showError(error); } finally { button.disabled = false; button.innerHTML = `${icon("database")}导入并评分`; }
  }

  // ---------- 设置与数据管理 ----------
  function fillSettingsForm() {
    const overview = state.overview; if (!overview) return;
    const settings = overview.settings || {}, provinceSelect = $("#setProvince"), provinces = (overview.meta && overview.meta.provinces) || [];
    const currentProvince = settings.province || "湖南", list = provinces.includes(currentProvince) ? provinces : [currentProvince, ...provinces];
    provinceSelect.innerHTML = list.map((province) => `<option value="${esc(province)}">${esc(province)}</option>`).join("");
    provinceSelect.value = currentProvince;
    const map = { setTargetYear: "target_year", setGradeA: "grade_a", setGradeB: "grade_b", setMaxVideos: "max_videos_per_keyword", setMaxComments: "max_comments_per_video", setDelayMin: "delay_min", setDelayMax: "delay_max", setKeepDays: "keep_days" };
    Object.entries(map).forEach(([id, key]) => { $(`#${id}`).value = settings[key] != null ? settings[key] : ""; });
    $("#setOnlyProvince").checked = settings.only_target_province !== false;
    $("#setOnlyProvinceName").textContent = currentProvince;
    const k = overview.kpis;
    const hidden = Number(k.excluded_region || 0);
    $("#dataCountText").textContent = `当前共 ${k.total} 条线索（真实 ${k.real} / 演示 ${k.demo}），${k.evidences} 条评论证据，全部保存在本机 SQLite 数据库中。`
      + (hidden > 0 ? ` 另有 ${hidden} 条外省真实线索已按 IP 限制隐藏（未删除）。` : "");
  }
  async function loadSettings() { if (!state.overview) await loadOverview(); fillSettingsForm(); }
  async function saveSettings(event) {
    event.preventDefault();
    const button = $("#btnSaveSettings");
    const payload = { target_year: Number($("#setTargetYear").value), province: $("#setProvince").value, only_target_province: $("#setOnlyProvince").checked, grade_a: Number($("#setGradeA").value), grade_b: Number($("#setGradeB").value), max_videos_per_keyword: Number($("#setMaxVideos").value), max_comments_per_video: Number($("#setMaxComments").value), delay_min: Number($("#setDelayMin").value), delay_max: Number($("#setDelayMax").value), keep_days: Number($("#setKeepDays").value) };
    button.disabled = true;
    try { await api("/api/settings", { method: "PATCH", body: payload }); toast("设置已保存，线索与分类已更新"); await Promise.all([loadOverview(), loadKeywords()]); fillSettingsForm(); }
    catch (error) { showError(error); } finally { button.disabled = false; }
  }
  async function loadSystem() { state.system = await api("/api/system"); renderSystemInfo(); renderTaskModeHint(); }
  function renderSystemInfo() {
    const holder = $("#sysInfo"); if (!holder) return;
    const info = state.system;
    if (!info) { holder.innerHTML = `<div class="empty-compact">正在检查运行环境…</div>`; return; }
    const missing = !info.playwright_installed;
    const isWin = String(info.platform || "").toLowerCase() === "windows";
    const installHint = isWin ? "1_首次安装.bat" : "./start.sh install-collector";
    let loginText = "尚未登录";
    let loginClass = "";
    if (info.chrome_cookies_exists) {
      loginText = info.chrome_profile_updated_at ? `已登录（${fmtDate(info.chrome_profile_updated_at)}）` : "已保存登录态";
      loginClass = "sys-ok";
    } else if (info.chrome_profile_exists) {
      loginText = "目录已建，待扫码登录";
    }
    const browserRow = info.browser_found === undefined
      ? ""
      : `<div class="sys-row"><span class="k">本机浏览器</span><span class="v ${info.browser_found ? "sys-ok" : "sys-bad"}">${info.browser_found ? esc(info.browser_name || "Chrome / Edge") : "未检测到 Chrome / Edge"}</span></div>`;
    holder.innerHTML = `<div class="sys-row"><span class="k">运行环境</span><span class="v">Python ${esc(info.python)} · ${esc(info.platform)}</span></div><div class="sys-row"><span class="k">本地数据库</span><span class="v sys-ok">已就绪</span></div>${browserRow}<div class="sys-row"><span class="k">Playwright 采集依赖</span><span class="v ${missing ? "sys-bad" : "sys-ok"}">${missing ? "未安装" : "已安装"}</span></div><div class="sys-row"><span class="k">抖音登录态</span><span class="v ${loginClass}">${esc(loginText)}</span></div><div class="sys-row"><span class="k">控制台版本</span><span class="v">v${esc(info.version)}</span></div>${missing ? `<div class="code-line" style="margin-top:10px"><span>${esc(installHint)}</span><button type="button" class="copy-cmd" data-copy="${esc(installHint)}">复制</button></div>` : ""}`;
    const loginCallout = $("#loginCmdCallout");
    if (loginCallout) loginCallout.classList.toggle("hidden", isWin);
    const openBtn = $("#btnOpenLogin");
    if (openBtn) openBtn.disabled = missing;
  }
  async function rescoreAllFromUi() {
    const button = $("#btnRescoreAll");
    button.disabled = true;
    try {
      const data = await api("/api/leads/rescore", { method: "POST", body: {} });
      await Promise.all([loadOverview(), loadKeywords()]);
      fillSettingsForm();
      toast(`已重新计算 ${data.rescored} 条线索的评分与分类`);
    } catch (error) { showError(error); } finally { button.disabled = false; }
  }
  async function cleanupExpiredFromUi() {
    try {
      const includeUnknown = Boolean($("#chkCleanupIncludeUnknown") && $("#chkCleanupIncludeUnknown").checked);
      const preview = await api("/api/leads/cleanup-preview", {
        method: "POST",
        body: { include_unknown_active: includeUnknown },
      });
      const annotatedProtected = Number(preview.annotated_protected_count || 0);
      if (!preview.count) {
        const notes = [];
        if (preview.protected_count) notes.push(`已保护 ${preview.protected_count} 条有跟进/回访/备注/联系方式或人工标注的线索`);
        if (annotatedProtected) notes.push(`其中人工标注保护 ${annotatedProtected} 条`);
        if (preview.unknown_active_skipped_count) notes.push(`另有 ${preview.unknown_active_skipped_count} 条活跃时间未知线索默认受保护`);
        const suffix = notes.length ? `（${notes.join("；")}）` : "";
        toast(`当前没有超过 ${preview.keep_days} 天且符合清理条件的 C 类线索${suffix}`, "warn");
        return;
      }
      const sampleText = (preview.sample || []).slice(0, 5)
        .map((item) => `· ${esc(item.nickname)}（${esc(item.ip_location || "IP未知")} · ${esc(item.cleanup_basis_label || "按真实活跃时间")}）`)
        .join("<br>");
      const basisLine = `清理依据：按真实活跃时间 <b>${preview.by_active_time_count || 0}</b> 条`
        + (includeUnknown ? `，按最近采集时间（活跃时间未知）<b>${preview.by_collected_time_count || 0}</b> 条` : "")
        + (preview.unknown_active_skipped_count ? `；另有 <b>${preview.unknown_active_skipped_count}</b> 条活跃时间未知线索默认受保护` : "");
      confirmDialog({
        title: `将 ${preview.count} 条过期低意向线索移入回收站？`,
        message: `将把符合清理条件、无跟进历史/回访计划/备注/联系方式且无人工标注的 C 类真实线索移入回收站（共 ${preview.count} 条，可在回收站恢复）。<br>${basisLine}`
          + (preview.protected_count ? `<br>已自动保护 <b>${preview.protected_count}</b> 条包含跟进历史、回访计划、备注、联系方式或人工标注的线索。` : "")
          + (annotatedProtected ? `<br>其中因人工标注受保护 <b>${annotatedProtected}</b> 条。` : "")
          + (sampleText ? `<br><br><small>${sampleText}</small>` : ""),
        confirmText: "移入回收站",
        danger: true,
        onConfirm: async () => {
          const result = await api("/api/leads/cleanup", {
            method: "POST",
            body: { include_unknown_active: includeUnknown },
          });
          const protectedNote = Number(result.annotated_protected_count || 0);
          toast(`已将 ${result.moved_to_trash ?? result.deleted} 条过期低意向线索移入回收站` + (protectedNote ? `（人工标注保护 ${protectedNote} 条）` : ""));
          if (state.blindMode) await loadKeywords(); else await Promise.all([loadOverview(), loadKeywords()]);
          fillSettingsForm();
          await loadLeads(state.leads.page);
          await refreshSample();
          if (state.evaluation || state.view === "evaluation") loadEvaluation().catch(() => {});
        },
      });
    } catch (error) { showError(error); }
  }
  async function openLoginFromUi() {
    const button = $("#btnOpenLogin");
    button.disabled = true;
    try {
      const data = await api("/api/system/login", { method: "POST", body: {} });
      toast(data.message || "已打开 Chrome 登录窗口", "success", 4500);
      window.setTimeout(() => loadSystem().catch(() => {}), 3000);
    } catch (error) { showError(error); } finally { button.disabled = false; }
  }
  async function doSeedDemo() {
    const data = await api("/api/demo/seed", { method: "POST", body: {} });
    toast(`已载入演示数据：${data.stats.new_leads} 条线索、${data.records} 条评论证据`);
    state.taskSelectionInitialized = false; state.selectedTaskKeywords.clear();
    await Promise.all([loadOverview(), loadLeads(1)]);
  }
  function seedDemoFromUi(confirmFirst = true) {
    if (!confirmFirst) { doSeedDemo().catch(showError); return; }
    confirmDialog({ title: "重新载入演示数据？", message: "会先清空现有演示线索和演示任务，再写入一套全新的演示数据；真实数据不受影响。", confirmText: "重新载入", onConfirm: doSeedDemo });
  }
  function clearDemoFromUi() {
    confirmDialog({ title: "清空全部演示数据？", message: "将删除所有标记为“演示”的线索、评论证据及演示任务；真实采集的数据不会被删除。", confirmText: "清空演示数据", danger: true, onConfirm: async () => {
      const data = await api("/api/demo/clear", { method: "POST", body: {} });
      toast(`已清空 ${data.deleted_leads} 条演示线索`);
      state.taskSelectionInitialized = false; state.selectedTaskKeywords.clear();
      await loadOverview(); if (state.view === "leads") await loadLeads(1); if (state.view === "tasks") await loadTasks();
    } });
  }

  // ---------- 事件绑定 ----------
  function handleDistributionFilterClick(event) {
    const row = event.target.closest("[data-filter-key]");
    if (!row) return;
    const key = row.dataset.filterKey, value = row.dataset.filterValue;
    const nextValue = state.filters[key] === value ? "" : value;
    state.filters[key] = nextValue;
    state.quickView = "custom";
    syncFilterControls();
    loadLeads(1).then(() => { if (state.overview) renderOverview(); }).catch(showError);
  }

  function bindEvents() {
    $$(".nav-item").forEach((button) => button.addEventListener("click", () => switchView(button.dataset.view)));
    $("#btnImport").addEventListener("click", () => switchView("import"));
    $("#btnNewTask").addEventListener("click", async () => { await switchView("tasks"); const nameInput = $("#taskName"); if (nameInput) nameInput.focus(); });
    $("#btnBannerTasks").addEventListener("click", () => switchView("tasks"));
    $("#btnBannerClear").addEventListener("click", clearDemoFromUi);

    // KPI 卡片点击筛选
    $("#kpiGrid").addEventListener("click", (event) => {
      const card = event.target.closest("[data-kpi-action]");
      if (!card) return;
      const action = card.dataset.kpiAction;
      if (action === "all") {
        resetLeadFilters();
      } else if (action === "grade_a") {
        state.filters.grade = state.filters.grade === "A" ? "" : "A";
        state.quickView = state.filters.grade ? "custom" : "all";
        syncFilterControls();
        loadLeads(1).then(() => { if (state.overview) renderOverview(); }).catch(showError);
      } else if (action === "contact") {
        state.filters.has_contact = state.filters.has_contact === "1" ? "" : "1";
        state.quickView = state.filters.has_contact === "1" ? "contact" : "all";
        syncFilterControls();
        loadLeads(1).then(() => { if (state.overview) renderOverview(); }).catch(showError);
      } else if (action === "today") {
        state.leads.sort = state.leads.sort === "created_at" ? "score" : "created_at";
        syncFilterControls();
        loadLeads(1).catch(showError);
        toast(state.leads.sort === "created_at" ? "已按首次发现时间排序" : "已恢复按意向分排序");
      }
    });

    // 快捷视角 + 隐藏水评机构 + 排序 + 分页大小
    $("#quickTabs").addEventListener("click", (event) => {
      const tab = event.target.closest("[data-quick]");
      if (tab) applyQuickView(tab.dataset.quick);
    });
    $("#toggleCleanMode").addEventListener("change", (event) => {
      const checked = event.target.checked;
      state.filters.hide_noise = checked ? "1" : "";
      state.filters.hide_creator = checked ? "1" : (state.quickView === "priority" ? "1" : "");
      syncFilterControls();
      loadLeads(1).catch(showError);
    });
    $("#filterSort").addEventListener("change", (event) => {
      state.leads.sort = event.target.value;
      syncKpiActiveState();
      loadLeads(1).catch(showError);
    });
    $("#filterPageSize").addEventListener("change", (event) => {
      state.leads.page_size = Number(event.target.value) || 20;
      loadLeads(1).catch(showError);
    });
    $("#activeFilterChips").addEventListener("click", (event) => {
      const btn = event.target.closest("[data-clear-chip]");
      if (!btn) return;
      state.filters[btn.dataset.clearChip] = "";
      if (btn.dataset.clearChip === "due_follow" && state.quickView === "due_follow") state.quickView = "all";
      syncFilterControls();
      loadLeads(1).then(() => { if (state.overview) renderOverview(); }).catch(showError);
    });

    $("#filterQuery").addEventListener("input", () => {
      if (state.filterDebounce) window.clearTimeout(state.filterDebounce);
      state.filterDebounce = window.setTimeout(() => { state.filters.q = $("#filterQuery").value.trim(); loadLeads(1).catch(showError); }, 320);
    });
    [["filterGrade", "grade"], ["filterPersona", "persona"], ["filterNeed", "need_type"], ["filterYear", "year_tag"], ["filterStatus", "status"], ["filterMode", "data_mode"], ["filterContact", "has_contact"], ["filterAnnotation", "annotation"], ["filterAnnotationLabel", "annotation_label"]].forEach(([id, key]) => {
      $(`#${id}`).addEventListener("change", (event) => {
        state.filters[key] = event.target.value;
        state.quickView = "custom";
        syncFilterControls();
        loadLeads(1).then(() => { if (state.overview) renderOverview(); }).catch(showError);
      });
    });
    // 分布分析面板 Tab 切换与收起/展开
    $$("[data-analytics-tab]").forEach((tab) => {
      tab.addEventListener("click", () => {
        const target = tab.dataset.analyticsTab;
        $$("[data-analytics-tab]").forEach((btn) => {
          const isActive = btn.dataset.analyticsTab === target;
          btn.classList.toggle("active", isActive);
          btn.setAttribute("aria-selected", isActive ? "true" : "false");
        });
        $("#analyticsTabProfile").classList.toggle("hidden", target !== "profile");
        $("#analyticsTabSource").classList.toggle("hidden", target !== "source");
        if ($("#analyticsPanel").classList.contains("collapsed")) {
          $("#analyticsPanel").classList.remove("collapsed");
          $("#analyticsBody").classList.remove("hidden");
          $("#btnToggleAnalytics").textContent = "收起分布";
          $("#btnToggleAnalytics").setAttribute("aria-expanded", "true");
        }
      });
    });
    $("#btnToggleAnalytics").addEventListener("click", () => {
      const panel = $("#analyticsPanel");
      const collapsed = panel.classList.toggle("collapsed");
      $("#analyticsBody").classList.toggle("hidden", collapsed);
      $("#btnToggleAnalytics").textContent = collapsed ? "展开分布" : "收起分布";
      $("#btnToggleAnalytics").setAttribute("aria-expanded", collapsed ? "false" : "true");
    });
    $("#analyticsBody").addEventListener("click", handleDistributionFilterClick);
    $("#filterReset").addEventListener("click", resetLeadFilters);
    $("#btnExportFiltered").addEventListener("click", exportFiltered);
    $("#btnExportExcel").addEventListener("click", exportExcelFiltered);

    $("#leadTableBody").addEventListener("click", (event) => {
      const restoreBtn = event.target.closest("[data-restore-lead]");
      if (restoreBtn) { restoreLeadsFromUi([Number(restoreBtn.dataset.restoreLead)]); return; }
      const openBtn = event.target.closest("[data-open-lead]");
      if (openBtn) { openLead(Number(openBtn.dataset.openLead)); return; }
      const checkbox = event.target.closest(".lead-check");
      if (checkbox) { const id = Number(checkbox.dataset.id); if (checkbox.checked) state.leads.selected.add(id); else state.leads.selected.delete(id); updateBulkBar(); return; }
      if (event.target.closest("select, a, button")) return;
      const row = event.target.closest("tr[data-lead-id]"); if (row) openLead(Number(row.dataset.leadId));
    });
    $("#leadTableBody").addEventListener("change", (event) => { if (event.target.matches("[data-status-select]")) updateLeadStatus(Number(event.target.dataset.statusSelect), event.target.value); });
    $("#checkAllLeads").addEventListener("change", (event) => {
      if (event.target.checked) state.leads.items.forEach((lead) => state.leads.selected.add(lead.id)); else state.leads.selected.clear();
      updateBulkBar();
    });
    $("#pagination").addEventListener("click", (event) => { const button = event.target.closest("[data-page]"); if (button && !button.disabled) loadLeads(Number(button.dataset.page)).catch(showError); });
    $("#btnBulkApply").addEventListener("click", async () => {
      const ids = Array.from(state.leads.selected); if (!ids.length) return;
      try { const data = await api("/api/leads/bulk", { method: "POST", body: { ids, action: "status", value: $("#bulkStatus").value } }); toast(`已更新 ${data.affected} 条线索的跟进状态`); await Promise.all([loadLeads(state.leads.page), loadOverview()]); }
      catch (error) { showError(error); }
    });
    if ($("#btnBulkRestore")) {
      $("#btnBulkRestore").addEventListener("click", () => {
        const ids = Array.from(state.leads.selected); if (!ids.length) return;
        restoreLeadsFromUi(ids);
      });
    }
    $("#btnBulkDelete").addEventListener("click", () => {
      const ids = Array.from(state.leads.selected); if (!ids.length) return;
      const isTrash = state.filters.deleted === "1";
      confirmDialog({
        title: isTrash ? `彻底删除选中的 ${ids.length} 条回收站线索？` : `将选中的 ${ids.length} 条线索移入回收站？`,
        message: isTrash ? "彻底删除后无法恢复，请确认不再需要这些线索。" : "所选线索将移入回收站，可随时在回收站中恢复。",
        confirmText: isTrash ? "彻底删除" : "移入回收站",
        danger: true,
        onConfirm: async () => {
          const data = await api("/api/leads/bulk", { method: "POST", body: { ids, action: isTrash ? "purge" : "delete" } });
          toast(isTrash ? `已彻底删除 ${data.affected} 条线索` : `已将 ${data.affected} 条线索移入回收站`);
          await Promise.all([loadLeads(1), loadOverview()]);
        },
      });
    });
    $("#btnEmptyReset").addEventListener("click", resetLeadFilters);
    $("#btnEmptySeed").addEventListener("click", () => seedDemoFromUi(false));
    $("#btnEmptyTask").addEventListener("click", () => switchView("tasks"));
    $("#btnEmptyImport").addEventListener("click", () => switchView("import"));
    $("#drawerOverlay").addEventListener("click", closeDrawer);

    $("#keywordForm").addEventListener("submit", async (event) => {
      event.preventDefault(); const keyword = $("#kwInput").value.trim(); if (!keyword) return;
      try { await addKeyword(keyword, Number($("#kwPriority").value), $("#kwNote").value.trim()); $("#kwInput").value = ""; $("#kwNote").value = ""; toast(`已添加关键词「${keyword}」`); } catch (error) { showError(error); }
    });
    $("#keywordList").addEventListener("change", async (event) => {
      const input = event.target.closest("[data-kw-toggle]"); if (!input) return;
      try { await api(`/api/keywords/${Number(input.dataset.kwToggle)}`, { method: "PATCH", body: { enabled: input.checked } }); await Promise.all([loadKeywords(), loadOverview()]); toast(input.checked ? "关键词已启用" : "关键词已停用"); }
      catch (error) { showError(error); loadKeywords().catch(() => {}); }
    });
    $("#keywordList").addEventListener("click", (event) => {
      const button = event.target.closest("[data-kw-delete]"); if (!button) return;
      const id = Number(button.dataset.kwDelete), item = state.keywords.find((keyword) => keyword.id === id);
      confirmDialog({ title: "删除关键词？", message: `将删除关键词「${esc(item ? item.keyword : "")}」。已采集到的线索和证据不会被删除。`, confirmText: "删除关键词", danger: true, onConfirm: async () => { await api(`/api/keywords/${id}`, { method: "DELETE" }); await Promise.all([loadKeywords(), loadOverview()]); toast("关键词已删除"); } });
    });
    $("#suggestionList").addEventListener("click", async (event) => {
      const button = event.target.closest("[data-add-suggestion]"); if (!button) return;
      const keyword = button.dataset.addSuggestion; button.disabled = true;
      try { await addKeyword(keyword, 2, "系统建议"); toast(`已加入关键词「${keyword}」`); } catch (error) { showError(error); button.disabled = false; }
    });
    $("#btnAddAllSuggestions").addEventListener("click", async () => {
      const items = state.suggestions.slice(0, 10); if (!items.length) return;
      const button = $("#btnAddAllSuggestions"); button.disabled = true;
      try {
        for (const item of items) { try { await api("/api/keywords", { method: "POST", body: { keyword: item.keyword, priority: 2, notes: "系统建议" } }); } catch (error) { /* 已存在则跳过 */ } }
        await Promise.all([loadKeywords(), loadOverview()]); toast(`已批量加入 ${items.length} 个建议词`);
      } catch (error) { showError(error); } finally { button.disabled = false; }
    });

    $$('input[name="taskMode"]').forEach((radio) => radio.addEventListener("change", renderTaskModeHint));
    $("#taskKeywordPicker").addEventListener("change", (event) => {
      const box = event.target.closest("[data-task-kw]"); if (!box) return;
      const kw = box.value || box.dataset.taskKw;
      if (box.checked) state.selectedTaskKeywords.add(kw); else state.selectedTaskKeywords.delete(kw);
      $("#selectedKwCount").textContent = `已选 ${state.selectedTaskKeywords.size} 个`;
    });
    $("#btnAddExtraKeyword").addEventListener("click", () => {
      const input = $("#taskExtraKeywords"), existing = new Set([...state.keywords.map((item) => item.keyword), ...state.extraTaskKeywords]);
      input.value.split(/[,，\n]+/).map((part) => part.trim()).filter(Boolean).forEach((keyword) => { if (!existing.has(keyword) && keyword.length <= 40) { existing.add(keyword); state.extraTaskKeywords.push(keyword); } state.selectedTaskKeywords.add(keyword); });
      input.value = ""; renderTaskKeywordPicker(); input.focus();
    });
    $("#extraKeywordTags").addEventListener("click", (event) => {
      const button = event.target.closest("[data-remove-extra-kw]"); if (!button) return;
      const keyword = button.dataset.removeExtraKw; state.extraTaskKeywords = state.extraTaskKeywords.filter((item) => item !== keyword); state.selectedTaskKeywords.delete(keyword); renderTaskKeywordPicker();
    });
    $("#taskForm").addEventListener("submit", submitTaskForm);
    $("#btnRefreshTasks").addEventListener("click", async () => { try { await Promise.all([loadTasks(), loadOverview()]); toast("任务列表已刷新"); } catch (error) { showError(error); } scheduleTaskPoll(); });
    $("#taskList").addEventListener("click", async (event) => {
      const logBtn = event.target.closest("[data-task-log]"); if (logBtn) { openTaskLog(Number(logBtn.dataset.taskLog)); return; }
      const stopBtn = event.target.closest("[data-task-stop]");
      if (stopBtn) { const id = Number(stopBtn.dataset.taskStop); stopBtn.disabled = true; try { await api(`/api/tasks/${id}/stop`, { method: "POST", body: {} }); toast("任务已停止"); await Promise.all([loadTasks(), loadOverview()]); } catch (error) { showError(error); } scheduleTaskPoll(); return; }
      const retryFailedBtn = event.target.closest("[data-task-retry-failed]");
      if (retryFailedBtn) { const id = Number(retryFailedBtn.dataset.taskRetryFailed); try { const res = await api(`/api/tasks/${id}/retry-failed`, { method: "POST", body: {} }); state.hadActiveTask = true; toast(`已创建重试任务 #${res.task.id}`); await Promise.all([loadTasks(), loadOverview()]); } catch (error) { showError(error); } scheduleTaskPoll(); return; }
      const restartBtn = event.target.closest("[data-task-restart]");
      if (restartBtn) { const id = Number(restartBtn.dataset.taskRestart); try { await api(`/api/tasks/${id}/restart`, { method: "POST", body: {} }); state.hadActiveTask = true; toast("任务已重新进入队列"); await Promise.all([loadTasks(), loadOverview()]); } catch (error) { showError(error); } scheduleTaskPoll(); return; }
      const deleteBtn = event.target.closest("[data-task-delete]");
      if (deleteBtn) { const id = Number(deleteBtn.dataset.taskDelete); confirmDialog({ title: `删除任务记录 #${id}？`, message: "仅删除任务记录和日志文件，不会删除已入库的线索与证据。", confirmText: "删除记录", danger: true, onConfirm: async () => { await api(`/api/tasks/${id}`, { method: "DELETE" }); await loadTasks(); toast("任务记录已删除"); } }); }
    });

    $("#btnImportExample").addEventListener("click", () => { $("#importTextarea").value = JSON.stringify(IMPORT_EXAMPLE, null, 2); $("#importMode").value = "real"; updateImportPreview(); toast("已填入 2 条示例记录，可直接点击“导入并评分”"); });
    $("#importTextarea").addEventListener("input", updateImportPreview);
    $("#fileInput").addEventListener("change", (event) => { const file = event.target.files && event.target.files[0]; handleImportFile(file); event.target.value = ""; });
    $("#btnDoImport").addEventListener("click", doImport);
    $("#importResult").addEventListener("click", (event) => { if (event.target.closest("#btnImportGoLeads")) switchView("leads"); });

    $("#settingsForm").addEventListener("submit", saveSettings);
    $("#btnExportAll").addEventListener("click", () => { window.location.href = "/api/leads/export"; toast("正在导出全部线索"); });
    $("#btnExportAllExcel").addEventListener("click", () => { window.location.href = "/api/leads/export.xlsx"; toast("正在生成全部线索 Excel"); });
    $("#btnRescoreAll").addEventListener("click", rescoreAllFromUi);
    $("#btnCleanupExpired").addEventListener("click", cleanupExpiredFromUi);
    $("#btnOpenLogin").addEventListener("click", openLoginFromUi);
    $("#btnSeedDemo").addEventListener("click", () => seedDemoFromUi(true));
    $("#btnClearDemo").addEventListener("click", clearDemoFromUi);

    // 人工标注评估与盲标
    $("#toggleBlindMode").addEventListener("change", (event) => setBlindMode(event.target.checked));
    $("#toggleBlindModeEval").addEventListener("change", (event) => setBlindMode(event.target.checked));
    $("#btnRunSample").addEventListener("click", runSample);
    $("#btnReviewA").addEventListener("click", () => goReviewLeads("A", "unannotated"));
    $("#btnReviewUnannotated").addEventListener("click", () => goReviewLeads("", "unannotated"));
    $("#view-evaluation").addEventListener("click", (event) => {
      const openBtn = event.target.closest("[data-open-lead]");
      if (openBtn) openLead(Number(openBtn.dataset.openLead));
    });
    ["#sampleGrade", "#sampleLimit", "#sampleOnlyUnannotated"].forEach((sel) => {
      const node = $(sel); if (node) node.addEventListener("change", () => { state.sample = null; renderSample(); });
    });

    // P1-08 评分重构：权重配置、版本管理与一键回退、并行对比与文本沙盒
    if ($("#scoringConfigForm")) $("#scoringConfigForm").addEventListener("submit", saveScoringVersion);
    ["#v4GradeS", "#v4GradeA", "#v4GradeB"].forEach((sel) => {
      const node = $(sel); if (node) node.addEventListener("input", updateScoringWeightSum);
    });
    if ($("#btnResetScoringDefaults")) {
      $("#btnResetScoringDefaults").addEventListener("click", () => {
        fillScoringConfigForm(state.scoring.defaultV4Config);
        toast("已恢复默认 100 分制权重与 S/A/B/C 阈值");
      });
    }
    if ($("#btnRollbackLegacy")) {
      $("#btnRollbackLegacy").addEventListener("click", () => rollbackScoringVersion("legacy", "旧版评分引擎（v3 基线）"));
    }
    if ($("#scoringVersionList")) {
      $("#scoringVersionList").addEventListener("click", (event) => {
        const cmpBtn = event.target.closest("[data-compare-version]");
        if (cmpBtn) {
          selectScoringCompareVersion(cmpBtn.dataset.compareVersion, { reloadCompare: true }).catch(showError);
          return;
        }
        const rbBtn = event.target.closest("[data-rollback-version]");
        if (rbBtn) {
          const vid = Number(rbBtn.dataset.rollbackVersion);
          const ver = state.scoring.versions.find((v) => v.id === vid);
          rollbackScoringVersion(vid, ver ? `${ver.version_code} · ${ver.name}` : `#${vid}`);
        }
      });
    }
    if ($("#btnSandboxSample")) {
      $("#btnSandboxSample").addEventListener("click", () => {
        $("#sandboxComments").value = "我家孩子现在中专二年级，明年2027年想走单招，平时文化分220左右，想报长沙民政的护理专业，请问稳不稳？\n顺便问下中专生跨专业报口腔可以吗，什么时候开始报名？";
        $("#sandboxVideoTitle").value = "2027湖南单招公办学校攻略";
        $("#sandboxRegion").value = "湖南·长沙";
        $("#sandboxIsCreator").checked = false;
      });
    }
    if ($("#btnRunSandbox")) $("#btnRunSandbox").addEventListener("click", runSandbox);
    [["compareDataMode", "data_mode"], ["compareChangeType", "change_type"], ["compareLegacyGrade", "legacy_grade"], ["compareNewGrade", "new_grade"]].forEach(([id, key]) => {
      const node = $(`#${id}`);
      if (node) node.addEventListener("change", (event) => { state.scoring.filters[key] = event.target.value; loadScoringCompare(1).catch(showError); });
    });
    if ($("#compareVersionSelect")) {
      $("#compareVersionSelect").addEventListener("change", (event) => {
        selectScoringCompareVersion(event.target.value, { reloadCompare: true }).catch(showError);
      });
    }
    if ($("#compareQuery")) {
      $("#compareQuery").addEventListener("input", () => {
        if (state.filterDebounce) window.clearTimeout(state.filterDebounce);
        state.filterDebounce = window.setTimeout(() => { state.scoring.filters.q = $("#compareQuery").value.trim(); loadScoringCompare(1).catch(showError); }, 300);
      });
    }
    if ($("#btnRefreshCompare")) $("#btnRefreshCompare").addEventListener("click", () => loadScoringCompare(1).catch(showError));
    if ($("#comparePagination")) {
      $("#comparePagination").addEventListener("click", (event) => {
        const btn = event.target.closest("[data-compare-page]");
        if (btn && !btn.disabled) loadScoringCompare(Number(btn.dataset.comparePage)).catch(showError);
      });
    }
    if ($("#scoringCompareList")) {
      $("#scoringCompareList").addEventListener("click", (event) => {
        const btn = event.target.closest("[data-open-lead]");
        if (btn) openLead(Number(btn.dataset.openLead));
      });
    }

    document.addEventListener("click", async (event) => {
      const copyBtn = event.target.closest(".copy-cmd, [data-copy-text]");
      if (copyBtn) { const text = copyBtn.dataset.copy || copyBtn.dataset.copyText || ""; if (text) copyText(text); return; }
      if (event.target.closest("[data-close-modal]")) { closeModal(); return; }
      if (event.target.id === "modalOverlay") { closeModal(); return; }
      if (event.target.id === "modalConfirmBtn") {
        const handler = state.pendingConfirm; if (!handler) { closeModal(); return; }
        const button = event.target, oldText = button.textContent; button.disabled = true; button.textContent = "处理中…";
        try { await handler(); closeModal(); } catch (error) { showError(error); button.disabled = false; button.textContent = oldText; }
      }
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        if ($("#modalRoot").innerHTML) { closeModal(); return; }
        if ($("#leadDrawer").classList.contains("open")) closeDrawer();
        return;
      }
      if ($("#modalRoot").innerHTML || !$("#leadDrawer").classList.contains("open")) return;
      const tag = (document.activeElement && document.activeElement.tagName) || "";
      if (["INPUT", "TEXTAREA", "SELECT"].includes(tag) || (document.activeElement && document.activeElement.isContentEditable)) return;
      if (event.key === "j" || event.key === "J") { event.preventDefault(); navigateDrawer(1); }
      else if (event.key === "k" || event.key === "K") { event.preventDefault(); navigateDrawer(-1); }
    });
  }

  async function init() {
    bindEvents();
    try {
      if (state.blindMode) await Promise.all([loadSystem(), loadKeywords()]);
      else await Promise.all([loadOverview(), loadSystem(), loadKeywords()]);
      syncFilterControls(); applyBlindMask(); await loadLeads(1); syncTaskIpFilter();
    } catch (error) { showError(error); }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
