"use strict";

const chatElement = document.getElementById("chat");
const chatJumpBottomButton = document.getElementById("chat-jump-bottom");
const composerElement = document.querySelector(".composer");
const sessionsElement = document.getElementById("sessions");
const sessionSearchToggle = document.getElementById("session-search-toggle");
const sessionSearchBox = document.getElementById("session-search-box");
const sessionSearchInput = document.getElementById("session-search-input");
const sessionSearchClose = document.getElementById("session-search-close");
const formElement = document.getElementById("chat-form");
const inputElement = document.getElementById("message");
const sendButton = document.getElementById("send");
const stopButton = document.getElementById("stop");
const attachButton = document.getElementById("attach");
const attachmentInput = document.getElementById("attachment-input");
const attachmentListElement = document.getElementById("attachment-list");
const statusText = document.getElementById("status-text");
const statusDot = document.getElementById("status-dot");
const noticeElement = document.getElementById("notice");
const sessionTitleElement = document.getElementById("current-title");
const workflowListElement = document.getElementById("workflow-list");
const workflowCountElement = document.getElementById("workflow-count");
const queryListElement = document.getElementById("query-list");
const queryCountElement = document.getElementById("query-count");
const chatRailElement = document.getElementById("chat-rail");
const railBarsElement = document.getElementById("rail-bars");
const railPanelElement = document.getElementById("rail-panel");
const workflowModalElement = document.getElementById("workflow-modal");
const activeSessionStorageKey = "supply-agent-active-session";

let activeSessionId = localStorage.getItem(activeSessionStorageKey);
let activeSessionTitle = "新对话";
let busy = false;
let activeRequestController = null;
let noticeTimer = null;
let savedWorkflowSourceIds = new Set();
let stateSessions = [];
let sessionSearchOpen = false;
let sessionSearchTimer = null;
let sessionSearchRequestId = 0;
let dragState = null;
let suppressSessionClick = false;
let railEntries = [];
let railAnimationFrame = null;
let pendingAttachments = [];
let uploadingAttachments = false;

const toolInformation = {
  search_products: ["商品档案", "按 SKU、商品名称或厂商型号查询商品信息"],
  get_inventory: ["库存查询", "查看现货、预留、在途和可用库存"],
  get_low_stock: ["库存告警查询", "告急为红色补货提醒，警戒线 1.5 倍以内为预警"],
  get_daily_report: ["日报查询", "汇总指定日期的销售和库存信息"],
  get_weekly_report: ["周报生成", "汇总指定或上一自然周的销售信息"],
  get_inventory_forecast: ["库存预测", "按商品和仓库的近期已发货销量估算可售天数和库存风险"],
  get_market_price_forecast: ["商城价格走势预测", "查看指定型号的商城低价走势和中位价预测"],
  get_sales_summary: ["销售汇总", "按日期范围汇总销售额和热销商品"],
  get_promotion_candidates: ["推广商品筛选", "仅列出本地单价下降的自有商品"],
  get_sales_orders: ["订单查询", "按日期或订单状态查找销售订单"],
  get_market_price_summary: ["市场价格比较", "比较商品在已记录平台页面上的最新零售价"],
  get_price_history: ["价格历史", "查看平台零售价格或采购报价快照"],
  get_supplier_quotes: ["采购报价", "查询供应商进货报价历史"],
  get_supplier_quote_changes: ["采购降价扫描", "汇总各商品当前有效的供应商报价降幅"],
  compare_supplier_quotes: ["报价比较", "比较各供应商最新采购报价"],
  get_mall_price_history: ["商城价格历史", "查询商城页面零售价格历史"],
  lookup_email_recipients: ["收件人邮箱查询", "按姓名或公司查找系统用户或已订阅的潜在客户"],
  prepare_email: ["邮件草稿", "核对草稿后可确认发送"],
  save_email_to_mailbox: ["保存到邮箱草稿箱", "已存入邮箱草稿，可继续编辑"],
};

const exampleQuestions = [
  "现在有哪些商品库存偏低？",
  "总结今天的销售情况。",
  "查询 RAM001 的平台价格。",
];

function showNotice(message) {
  noticeElement.textContent = message;
  noticeElement.classList.add("show");
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => noticeElement.classList.remove("show"), 4200);
}

function updateChatJumpBottomButton() {
  const distanceToBottom = chatElement.scrollHeight - chatElement.scrollTop - chatElement.clientHeight;
  chatJumpBottomButton.hidden = !chatElement.children.length || distanceToBottom <= 100;
}

function syncChatJumpBottomPosition() {
  // 按输入区实际高度定位，附件列表展开时按钮仍停在输入框上方。
  chatJumpBottomButton.style.bottom = `${composerElement.offsetHeight + 14}px`;
}

chatElement.addEventListener("scroll", updateChatJumpBottomButton, { passive: true });
chatJumpBottomButton.addEventListener("click", () => {
  chatElement.scrollTo({ top: chatElement.scrollHeight, behavior: "smooth" });
});
syncChatJumpBottomPosition();
if ("ResizeObserver" in window) {
  new ResizeObserver(syncChatJumpBottomPosition).observe(composerElement);
} else {
  window.addEventListener("resize", syncChatJumpBottomPosition);
}

function renderPendingAttachments() {
  attachButton.disabled = busy || uploadingAttachments;
  attachmentListElement.replaceChildren();
  attachmentListElement.hidden = pendingAttachments.length === 0;
  for (const attachment of pendingAttachments) {
    const chip = document.createElement("div");
    chip.className = "attachment-chip";
    const name = document.createElement("span");
    name.className = "attachment-chip-name";
    const kindLabel = attachment.kind === "image" ? "图片" : "附件";
    name.title = `${kindLabel}：${attachment.filename}（${formatFileSize(attachment.size_bytes)}）`;
    name.textContent = `${kindLabel} · ${attachment.filename}`;
    const remove = document.createElement("button");
    remove.className = "attachment-remove";
    remove.type = "button";
    remove.textContent = "×";
    remove.title = "移除附件";
    remove.setAttribute("aria-label", `移除附件 ${attachment.filename}`);
    remove.disabled = busy || uploadingAttachments;
    remove.addEventListener("click", () => removePendingAttachment(attachment.attachment_id));
    chip.append(name, remove);
    attachmentListElement.append(chip);
  }
}

function formatFileSize(size) {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(0)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

async function uploadAttachmentFiles(files) {
  const remaining = 10 - pendingAttachments.length;
  if (remaining <= 0) {
    showNotice("每次最多添加 10 个附件。");
    return;
  }
  uploadingAttachments = true;
  sendButton.disabled = true;
  renderPendingAttachments();
  for (const file of [...files].slice(0, remaining)) {
    const form = new FormData();
    form.append("file", file, file.name || "粘贴的图片.png");
    const isImage = file.type.startsWith("image/") || /\.(png|jpe?g|gif|webp)$/i.test(file.name || "");
    const kind = isImage ? "image" : "attachment";
    try {
      const endpoint = isImage ? "/agent/email-images" : "/agent/email-attachments";
      const response = await fetch(endpoint, { method: "POST", body: form });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || `上传失败：${response.status}`);
      pendingAttachments.push(result);
      renderPendingAttachments();
    } catch (error) {
      showNotice(`${kind === "image" ? "图片添加失败" : `附件“${file.name || "粘贴的文件"}”添加失败`}：${error.message}`);
    }
  }
  uploadingAttachments = false;
  sendButton.disabled = busy;
  renderPendingAttachments();
  if (files.length > remaining) showNotice("已达到 10 个附件上限，其余文件未添加。");
}

async function removePendingAttachment(attachmentId) {
  try {
    await apiRequest(`/agent/email-attachments/${encodeURIComponent(attachmentId)}`, { method: "DELETE" });
    pendingAttachments = pendingAttachments.filter((item) => item.attachment_id !== attachmentId);
    renderPendingAttachments();
  } catch (error) {
    showNotice(`无法移除附件：${error.message}`);
  }
}

async function clearPendingAttachments() {
  pendingAttachments = [];
  renderPendingAttachments();
}

async function apiRequest(path, options = {}) {
  const response = await fetch(path, options);
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json") ? await response.json() : null;
  if (!response.ok) throw new Error(body?.detail || `请求失败：${response.status}`);
  return body;
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value.replace(" ", "T") + (value.endsWith("Z") ? "" : "Z"));
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).format(date);
}

function addBubble(role, content, tools = [], messageId = null, sourcePrompt = "", steps = []) {
  const bubble = document.createElement("article");
  bubble.className = `bubble ${role}`;
  if (messageId !== null && messageId !== undefined) bubble.dataset.messageId = String(messageId);
  const isSystemExecution = role === "assistant" && content.startsWith("【系统快速执行记录】");
  if (isSystemExecution) bubble.classList.add("system-execution");
  // 旧会话可能只保存工具名称，缺少逐步参数时用工具清单补齐预览。
  const savedSteps = steps.length
    ? steps
    : tools.map((tool) => ({ tool, arguments: {} }));
  const reusableSteps = savedSteps.filter((step) => !["prepare_email", "save_email_to_mailbox"].includes(step.tool));
  if (role === "assistant" && steps.length && !isSystemExecution) {
    const statusLog = document.createElement("div");
    statusLog.className = "status-log";
    for (const step of steps) addToolStepRow(statusLog, step, false);
    bubble.append(statusLog);
  }
  if (isSystemExecution) {
    renderSystemExecutionBubble(bubble, content, steps);
  } else if (role === "assistant") {
    const answer = document.createElement("div");
    answer.className = "answer-content";
    bubble.__answer = answer;
    renderAgentMarkdown(answer, content, true);
    bubble.append(answer);
  } else {
    bubble.textContent = content;
  }
  if (tools.length && !isSystemExecution) appendToolNote(bubble, tools);
  if (role === "assistant" && !isSystemExecution && messageId && reusableSteps.length && sourcePrompt) {
    const actions = document.createElement("div");
    actions.className = "bubble-actions";
    const saveButton = document.createElement("button");
    saveButton.className = "save-workflow";
    saveButton.type = "button";
    const alreadySaved = savedWorkflowSourceIds.has(messageId);
    saveButton.textContent = alreadySaved ? "已保存为流程" : "保存为可复用流程";
    saveButton.disabled = alreadySaved;
    if (!alreadySaved) {
      saveButton.addEventListener("click", () => openWorkflowModal(messageId, sourcePrompt, reusableSteps, saveButton));
    }
    actions.append(saveButton);
    bubble.append(actions);
  }
  chatElement.append(bubble);
  chatElement.scrollTop = chatElement.scrollHeight;
  updateChatJumpBottomButton();
  return bubble;
}

function renderSystemExecutionBubble(bubble, content, steps) {
  const card = document.createElement("section");
  card.className = "system-execution-card";
  const heading = document.createElement("strong");
  heading.className = "system-execution-heading";
  heading.textContent = "系统快速执行";
  const description = document.createElement("p");
  description.className = "system-execution-description";
  description.textContent = content.replace("【系统快速执行记录】", "").trim();
  card.append(heading, description);
  for (const [index, step] of steps.entries()) {
    const item = document.createElement("section");
    item.className = `system-execution-step ${step.ok ? "success" : "failed"}`;
    const summary = document.createElement("div");
    summary.className = "system-execution-step-heading";
    const label = toolInformation[step.tool]?.[0] || step.tool || `查询 ${index + 1}`;
    const title = document.createElement("strong");
    title.textContent = label;
    const status = document.createElement("span");
    status.className = "system-execution-status";
    status.textContent = step.ok ? "成功" : "失败";
    const brief = document.createElement("p");
    brief.className = "system-execution-brief";
    brief.textContent = step.summary || (step.ok ? "查询完成" : "查询失败");
    summary.append(title, status);
    item.append(summary, brief);
    if (step.ok && step.result !== undefined) {
      const output = document.createElement("div");
      output.className = "system-execution-result";
      renderReadableWorkflowResult(output, step.result);
      item.append(output);
    } else if (step.error) {
      const error = document.createElement("p");
      error.className = "system-execution-error";
      error.textContent = step.error;
      item.append(error);
    }
    card.append(item);
  }
  bubble.append(card);
}

function renderReadableWorkflowResult(container, result) {
  if (typeof result === "string") {
    container.textContent = result;
    return;
  }
  if (result && typeof result.markdown === "string") {
    const markdown = document.createElement("div");
    markdown.className = "answer-content";
    renderAgentMarkdown(markdown, result.markdown, true);
    container.append(markdown);
    return;
  }
  const fields = {
    sku: "SKU", product_sku: "商品 SKU", product_name: "商品名称", product_name_snapshot: "商品名称", name: "名称",
    category: "类别", brand: "品牌", manufacturer_part_number: "厂商型号",
    warehouse_code: "仓库", available: "可用库存", on_hand: "现货", reserved: "预留",
    in_transit: "在途", safety_stock: "警戒线", severity: "风险状态", status: "状态",
    units_shipped: "统计期发货销量", sales_days: "有销量天数",
    unmapped_sales_units: "未分配仓库销量", unmapped_sales_items: "未分配仓库明细数",
    daily_demand: "日均销量", days_of_cover: "预计可售天数", estimated_stockout_date: "预计见底日期",
    estimated_safety_stock_date: "预计低于警戒线日期", days_until_safety_stock: "预计到达警戒线天数",
    daily_projection: "未来逐日库存估算", days_ahead: "未来第几天", projected_available: "预计可用库存",
    below_safety_stock: "是否达到或低于警戒线",
    date: "日期", start_date: "开始日期", end_date: "结束日期", report_date: "报表日期",
    as_of_date: "预测基准日", window_start: "统计开始日期", window_end: "统计结束日期",
    window_days: "统计窗口（天）", horizon_days: "风险观察期（天）",
    minimum_sales_days: "最低有效销售天数",
    order_count: "订单数", units_sold: "销量", net_sales: "净销售额", gross_sales: "销售额",
    sales_after_discount_before_refunds: "折后销售额", discount_amount: "优惠金额",
    refund_amount: "退款金额", currency: "币种", supplier_name: "供应商", supplier_code: "供应商编码",
    price_amount: "报价", unit_price: "单价", minimum_order_quantity: "起订量",
    lead_time_days: "交货周期（天）", shipping_cost: "运费", tax_included: "含税",
    observed_at: "采集时间", platform_code: "平台", title: "商品页面", availability: "供货状态",
    updated_at: "更新时间", inventory_updated_at: "库存更新时间",
    is_lowest_in_group: "是否为该组最低价", comparison_group: "报价比较组",
    total: "记录总数", urgent_total: "告急数", urgent_count: "告急项数",
    watch_total: "预警数", watch_count: "预警项数", risky_count: "风险项数",
    product_count: "商品数", warehouse_item_count: "商品仓位数",
    incomplete_warehouse_count: "仓库归属不完整数",
    insufficient_data_count: "销量样本不足数", unmapped_sales_item_count: "未关联仓库的订单明细数",
    threshold: "统一警戒线", threshold_mode: "警戒线口径", warning_multiplier: "预警倍数",
    only_risky: "仅显示风险项", count: "数量",
    caveat: "预测说明", calculation_notes: "计算口径",
    average_price: "平均价", lowest_price: "最低价", highest_price: "最高价",
    comparison_basis: "比较口径", comparable_group_count: "可比较报价组数",
  };
  const labels = {
    urgent: "告急", watch: "预警", healthy: "正常", out_of_stock: "无库存",
    in_stock: "有库存", available: "有货", pending: "待付款", paid: "已付款",
    shipped: "已发货", completed: "已完成", cancelled: "已取消",
    partially_refunded: "部分退款", refunded: "已退款",
    per_inventory_row: "按各仓位警戒线", override: "统一使用指定警戒线",
    warehouse_data_incomplete: "仓库销量归属不完整",
    no_recent_sales: "近期无销量", insufficient_data: "数据不足", true: "是", false: "否",
  };
  const translateKey = (key) => fields[key] || key.replaceAll("_", " ");
  const formatValue = (value) => {
    if (value === null || value === undefined || value === "") return "—";
    if (typeof value === "boolean") return value ? "是" : "否";
    if (Array.isArray(value)) return value.map((entry) => labels[String(entry)] || String(entry)).join("、");
    if (typeof value === "object") return Object.entries(value).map(([key, item]) => `${translateKey(key)}：${formatValue(item)}`).join("；");
    return labels[String(value)] || String(value);
  };
  const listKey = ["items", "lowest_quotes", "points", "daily", "top_products"]
    .find((key) => Array.isArray(result?.[key]));
  const rows = listKey ? result[listKey] : Array.isArray(result) ? result : null;
  if (rows) {
    if (!rows.length) {
      const empty = document.createElement("p");
      empty.textContent = "没有查到符合条件的记录。";
      container.append(empty);
    } else {
      const columns = Object.keys(rows.find((row) => row && typeof row === "object") || {})
        .filter((key) => !["id", "product_id", "supplier_id", "platform_listing_id", "movement_id"].includes(key));
      if (!columns.length && rows.some((row) => row === null || typeof row !== "object")) columns.push("value");
      const wrapper = document.createElement("div");
      wrapper.className = "system-execution-table-wrap";
      const table = document.createElement("table");
      const head = document.createElement("thead");
      const headerRow = document.createElement("tr");
      for (const key of columns) {
        const cell = document.createElement("th");
        cell.textContent = translateKey(key);
        headerRow.append(cell);
      }
      head.append(headerRow);
      const body = document.createElement("tbody");
      for (const row of rows.slice(0, 10)) {
        const tableRow = document.createElement("tr");
        for (const key of columns) {
          const cell = document.createElement("td");
          if (key === "daily_projection" && Array.isArray(row?.[key])) {
            const points = row[key];
            const details = document.createElement("details");
            details.className = "forecast-projection";
            const summary = document.createElement("summary");
            summary.textContent = `查看未来 ${points.length} 天`;
            const projectionWrap = document.createElement("div");
            projectionWrap.className = "system-execution-table-wrap";
            const projectionTable = document.createElement("table");
            const projectionHead = document.createElement("thead");
            const projectionHeader = document.createElement("tr");
            ["未来第几天", "日期", "预计可用库存", "警戒状态"].forEach((label) => {
              const th = document.createElement("th");
              th.textContent = label;
              projectionHeader.append(th);
            });
            projectionHead.append(projectionHeader);
            const projectionBody = document.createElement("tbody");
            for (const point of points) {
              const projectionRow = document.createElement("tr");
              const values = [
                `第 ${point.days_ahead} 天`, point.date,
                `${point.projected_available} 件`,
                Number(point.safety_stock) <= 0
                  ? "未设置警戒线"
                  : point.below_safety_stock ? "已达到或低于警戒线" : "高于警戒线",
              ];
              for (const value of values) {
                const td = document.createElement("td");
                td.textContent = value;
                projectionRow.append(td);
              }
              projectionBody.append(projectionRow);
            }
            projectionTable.append(projectionHead, projectionBody);
            projectionWrap.append(projectionTable);
            details.append(summary, projectionWrap);
            cell.append(details);
          } else {
            cell.textContent = key === "value" ? formatValue(row) : formatValue(row?.[key]);
          }
          tableRow.append(cell);
        }
        body.append(tableRow);
      }
      table.append(head, body);
      wrapper.append(table);
      container.append(wrapper);
      const expandButton = document.createElement("button");
      expandButton.type = "button";
      expandButton.className = "md-table-expand";
      expandButton.textContent = "放大查看";
      expandButton.hidden = false;
      expandButton.addEventListener("click", () => openAgentTableModal(table));
      container.append(expandButton);
      if (rows.length > 10) {
        const more = document.createElement("p");
        more.className = "system-execution-more";
        more.textContent = `另有 ${rows.length - 10} 条记录；完整结果已保存在会话中，可继续让 Agent 分析。`;
        container.append(more);
      }
    }
  }
  const summary = result && !Array.isArray(result) && typeof result === "object" ? result : null;
  if (summary) {
    const topEntries = [];
    const collectFacts = (value, depth = 0) => {
      if (!value || typeof value !== "object" || Array.isArray(value) || depth > 2) return;
      for (const [key, item] of Object.entries(value)) {
        if (key === listKey || ["report", "method", "calculation_notes", "included_statuses"].includes(key)
            || Array.isArray(item)) continue;
        if (item && typeof item === "object") collectFacts(item, depth + 1);
        else topEntries.push([key, item]);
      }
    };
    collectFacts(summary);
    if (topEntries.length) {
      const facts = document.createElement("div");
      facts.className = "system-execution-facts";
      for (const [key, value] of topEntries) {
        const fact = document.createElement("div");
        const term = document.createElement("span");
        term.textContent = translateKey(key);
        const detail = document.createElement("strong");
        detail.textContent = formatValue(value);
        fact.append(term, detail);
        facts.append(fact);
      }
      container.prepend(facts);
    }
  }
  if (!container.childElementCount) {
    const empty = document.createElement("p");
    empty.textContent = "查询已完成，结果已记录，可继续要求 Agent 分析。";
    container.append(empty);
  }
}

function appendToolNote(bubble, tools) {
  const note = document.createElement("div");
  note.className = "bubble-tools";
  const hasNonQueryTool = tools.some((name) => ["prepare_email", "save_email_to_mailbox"].includes(name));
  note.textContent = `${hasNonQueryTool ? "使用工具" : "查询工具"}：${[...new Set(tools)].map((name) => toolInformation[name]?.[0] || name).join("、")}`;
  bubble.append(note);
}

function renderWelcome() {
  chatElement.replaceChildren();
  const welcome = document.createElement("div");
  welcome.className = "welcome";
  const title = document.createElement("strong");
  title.textContent = "供货业务 Agent";
  const description = document.createElement("span");
  description.textContent = "你可以直接询问库存、订单、日报和已录入的价格信息。";
  const examples = document.createElement("div");
  examples.className = "examples";
  for (const question of exampleQuestions) {
    const button = document.createElement("button");
    button.className = "example";
    button.type = "button";
    button.textContent = question;
    button.addEventListener("click", () => sendMessage(question));
    examples.append(button);
  }
  welcome.append(title, description, examples);
  chatElement.append(welcome);
  chatElement.scrollTop = 0;
  updateChatJumpBottomButton();
  refreshConversationRail();
}

function renderMessages(messages) {
  chatElement.replaceChildren();
  if (!messages.length) {
    renderWelcome();
    renderQueryLog([]);
    updateChatJumpBottomButton();
    return;
  }
  let sourcePrompt = "";
  for (const message of messages) {
    if (message.role === "user") sourcePrompt = message.content;
    const bubble = addBubble(
      message.role, message.content, message.tools_used || [], message.id, sourcePrompt,
      message.steps || [],
    );
    if (message.role === "assistant") {
      for (const step of message.steps || []) {
        if (step.email_draft) createEmailDraftCard(bubble, step.email_draft);
      }
    }
  }
  renderQueryLog(messages);
  refreshConversationRail();
  chatElement.scrollTop = chatElement.scrollHeight;
  updateChatJumpBottomButton();
}

function renderQueryLog(messages) {
  queryListElement.replaceChildren();
  const entries = [];
  for (const message of messages) {
    if (message.role !== "assistant") continue;
    if (message.steps?.length) {
      for (const [index, step] of message.steps.entries()) {
        entries.push({ ...step, tool: step.tool, at: message.created_at, messageId: message.id, stepIndex: index + 1 });
      }
    } else {
      for (const tool of message.tools_used || []) {
        entries.push({ tool, at: message.created_at, messageId: message.id, ok: null, summary: "历史记录未保存执行摘要" });
      }
    }
  }
  entries.reverse();
  queryCountElement.textContent = entries.length ? `${entries.length} 次` : "";
  if (!entries.length) {
    const empty = document.createElement("div");
    empty.className = "query-empty";
    empty.textContent = "本会话还没有调用查询工具。每轮回答会显示实际使用的工具。";
    queryListElement.append(empty);
  } else {
    for (const entry of entries) queryListElement.append(createExecutionRow(entry));
  }
}

function createExecutionRow(entry) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = `query-row ${entry.ok === true ? "success" : entry.ok === false ? "error" : entry.ok === null ? "" : "active"}`;
  row.dataset.messageId = entry.messageId ? String(entry.messageId) : "";
  row.__targetBubble = entry.targetBubble || null;
  const name = document.createElement("span");
  name.className = "tool-name";
  const label = document.createElement("span");
  label.textContent = toolInformation[entry.tool]?.[0] || entry.tool || "工具调用";
  const state = document.createElement("span");
  state.className = "query-state";
  state.textContent = entry.ok === true ? "成功" : entry.ok === false ? "失败" : entry.ok === null ? "状态未知" : "执行中";
  name.append(label, state);
  const meta = document.createElement("span");
  meta.className = "query-meta";
  meta.textContent = [entry.summary || "", formatTime(entry.at), entry.duration_ms ? `${entry.duration_ms} ms` : ""].filter(Boolean).join(" · ");
  row.append(name, meta);
  row.addEventListener("click", () => jumpToMessage(row.dataset.messageId, row.__targetBubble));
  return row;
}

function jumpToMessage(messageId, fallbackNode = null) {
  const bubble = messageId
    ? chatElement.querySelector(`.bubble[data-message-id="${CSS.escape(String(messageId))}"]`)
    : fallbackNode;
  if (!bubble) return;
  const top = bubble.getBoundingClientRect().top - chatElement.getBoundingClientRect().top + chatElement.scrollTop - 12;
  chatElement.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
  bubble.classList.remove("locator-highlight");
  void bubble.offsetWidth;
  bubble.classList.add("locator-highlight");
  setTimeout(() => bubble.classList.remove("locator-highlight"), 1900);
}

function updateLiveExecution(row, data) {
  if (!row) return;
  const success = Boolean(data.success);
  row.classList.remove("active");
  row.classList.add(success ? "success" : "error");
  row.querySelector(".query-state").textContent = success ? "成功" : "失败";
  row.querySelector(".query-meta").textContent = [data.summary || (success ? "查询完成" : "执行失败"), data.duration_ms ? `${data.duration_ms} ms` : ""].filter(Boolean).join(" · ");
}

function addLiveExecution(entry) {
  const row = createExecutionRow(entry);
  row.dataset.stepId = entry.step_id || "";
  if (queryListElement.firstElementChild?.classList.contains("query-empty")) queryListElement.replaceChildren();
  queryListElement.prepend(row);
  const count = queryListElement.querySelectorAll(".query-row").length;
  queryCountElement.textContent = `${count} 次`;
  return row;
}

function refreshConversationRail() {
  // 定位条同时收录用户提问和系统快速执行记录，直接保存消息节点引用。
  railEntries = [...chatElement.querySelectorAll(".bubble.user, .bubble.system-execution")].map((node) => {
    if (node.classList.contains("system-execution")) {
      const description = node.querySelector(".system-execution-description")?.textContent || "";
      const workflowName = description.match(/按流程“([^”]+)”/)?.[1];
      return { node, text: `系统快速执行：${workflowName || "查询结果"}` };
    }
    return { node, text: node.textContent.trim() };
  });
  if (railEntries.length < 2) {
    chatRailElement.hidden = true;
    chatRailElement.classList.remove("open");
    railBarsElement.replaceChildren();
    railPanelElement.replaceChildren();
    return;
  }
  chatRailElement.hidden = false;
  railBarsElement.replaceChildren();
  railPanelElement.replaceChildren();
  railEntries.forEach((entry, index) => {
    const bar = document.createElement("button");
    bar.type = "button";
    bar.className = "rail-bar";
    bar.dataset.index = String(index);
    bar.setAttribute("aria-label", `定位到第 ${index + 1} 条对话记录`);
    railBarsElement.append(bar);

    const item = document.createElement("button");
    item.type = "button";
    item.className = "rail-item";
    item.dataset.index = String(index);
    const number = document.createElement("span");
    number.className = "rail-index";
    number.textContent = String(index + 1).padStart(2, "0");
    const question = document.createElement("span");
    question.className = "rail-question";
    question.textContent = entry.text || "（空提问）";
    item.append(number, question);
    railPanelElement.append(item);
  });
  updateConversationRailActive();
}

function setConversationRailActive(index) {
  railBarsElement.querySelectorAll(".rail-bar").forEach((bar, itemIndex) => {
    bar.classList.toggle("active", itemIndex === index);
    bar.setAttribute("aria-pressed", String(itemIndex === index));
  });
  railPanelElement.querySelectorAll(".rail-item").forEach((item, itemIndex) => {
    item.classList.toggle("active", itemIndex === index);
    item.setAttribute("aria-current", itemIndex === index ? "location" : "false");
  });
}

function updateConversationRailActive() {
  if (chatRailElement.hidden || !railEntries.length) return;
  const top = chatElement.getBoundingClientRect().top;
  let active = 0;
  railEntries.forEach((entry, index) => {
    if (entry.node.getBoundingClientRect().top - top <= 96) active = index;
  });
  setConversationRailActive(active);
}

function locateConversation(index) {
  const entry = railEntries[index];
  if (!entry) return;
  const top = entry.node.getBoundingClientRect().top - chatElement.getBoundingClientRect().top + chatElement.scrollTop - 12;
  chatElement.scrollTo({ top: Math.max(0, top), behavior: "smooth" });
  entry.node.classList.remove("locator-highlight");
  void entry.node.offsetWidth;
  entry.node.classList.add("locator-highlight");
  setTimeout(() => entry.node.classList.remove("locator-highlight"), 1900);
  setConversationRailActive(index);
  chatRailElement.classList.remove("open");
}

function bindConversationRail() {
  railBarsElement.addEventListener("click", (event) => {
    const bar = event.target.closest(".rail-bar");
    if (!bar) return;
    if (window.matchMedia("(hover: none)").matches) {
      chatRailElement.classList.toggle("open");
      return;
    }
    locateConversation(Number(bar.dataset.index));
  });
  railPanelElement.addEventListener("click", (event) => {
    const item = event.target.closest(".rail-item");
    if (item) locateConversation(Number(item.dataset.index));
  });
  chatElement.addEventListener("scroll", () => {
    if (railAnimationFrame) return;
    railAnimationFrame = requestAnimationFrame(() => {
      railAnimationFrame = null;
      updateConversationRailActive();
    });
  }, { passive: true });
  document.addEventListener("click", (event) => {
    if (!chatRailElement.contains(event.target)) chatRailElement.classList.remove("open");
  });
}

async function loadWorkflows() {
  const result = await apiRequest("/agent/workflows");
  savedWorkflowSourceIds = new Set(
    result.items.map((workflow) => workflow.source_message_id).filter((id) => id !== null)
  );
  workflowListElement.replaceChildren();
  workflowCountElement.textContent = result.total ? `${result.total} 条` : "";
  if (!result.items.length) {
    const empty = document.createElement("div");
    empty.className = "query-empty";
    empty.textContent = "完成一次查询后，可在回答下方保存实际使用的查询步骤；之后可按流程名称让 Agent 执行。";
    workflowListElement.append(empty);
    return;
  }
  for (const workflow of result.items) {
    const row = document.createElement("details");
    row.className = "workflow-row";
    const title = document.createElement("summary");
    title.className = "workflow-title";
    title.textContent = workflow.name;
    const description = document.createElement("div");
    description.className = "workflow-desc";
    description.textContent = workflow.instruction;
    const steps = document.createElement("ol");
    steps.className = "workflow-steps";
    for (const [index, workflowStep] of workflow.steps.entries()) {
      const item = document.createElement("li");
      item.className = "step-chip";
      const toolName = workflowStep.tool;
      const relativeRule = (workflowStep.date_ranges || []).find((rule) => rule.mode === "relative");
      const dateLabel = relativeRule
        ? ` · 滚动近 ${relativeRule.days} 天${relativeRule.end_offset_days === 0 ? "（含今天）" : "（截至昨天）"}`
        : "";
      item.textContent = `${index + 1}. ${toolInformation[toolName]?.[0] || toolName}${dateLabel}`;
      steps.append(item);
    }
    const actions = document.createElement("div");
    actions.className = "workflow-actions";
    const quickButton = document.createElement("button");
    quickButton.className = "workflow-button quick-run";
    quickButton.type = "button";
    quickButton.textContent = "快速执行";
    quickButton.addEventListener("click", () => runWorkflowQuickly(workflow, quickButton));
    const runButton = document.createElement("button");
    runButton.className = "workflow-button";
    runButton.type = "button";
    runButton.textContent = "让 Agent 执行";
    runButton.addEventListener("click", () => runWorkflow(workflow));
    const deleteButton = document.createElement("button");
    deleteButton.className = "workflow-button delete";
    deleteButton.type = "button";
    deleteButton.textContent = "删除";
    deleteButton.addEventListener("click", () => removeWorkflow(workflow));
    actions.append(quickButton, runButton, deleteButton);
    row.append(title, description, steps, actions);
    workflowListElement.append(row);
  }
}

let pendingWorkflow = null;

// 将查询步骤参数改成中文标签显示，后端与工具定义仍使用英文键和值。
function formatToolArguments(argumentsValue) {
  // 邮件正文已完整展示在确认卡片中，步骤参数只保留摘要，避免重复铺开展示。
  if (argumentsValue && typeof argumentsValue.body === "string") {
    const sender = argumentsValue.sender_role === "user" ? "个人邮箱" : "系统邮箱";
    const recipients = Array.isArray(argumentsValue.recipients)
      ? argumentsValue.recipients.join("、")
      : String(argumentsValue.recipients || "未设置");
    const subject = String(argumentsValue.subject || "未设置");
    return `发件身份：${sender}；收件人：${recipients}；主题：${subject}；正文：见邮件确认卡片（${argumentsValue.body.length} 字）`;
  }
  const names = {
    start_date: "开始日期", end_date: "结束日期", product_sku: "商品 SKU",
    supplier_id: "商家 ID", platform_listing_id: "平台页面 ID", quote_type: "价格类型",
    status: "订单状态", limit: "返回条数", threshold: "低库存线", lookback_days: "回看天数",
  };
  const values = {
    pending: "待付款", paid: "已付款", shipped: "已发货", completed: "已完成",
    partially_refunded: "部分退款", refunded: "已退款", cancelled: "已取消",
    retail: "商城零售价", procurement: "供应商采购价",
  };
  const entries = Object.entries(argumentsValue || {});
  if (!entries.length) return "无参数";
  return entries.map(([key, value]) => {
    const display = Array.isArray(value)
      ? value.map((item) => values[item] || item).join("、")
      : values[value] || value;
    return `${names[key] || key}：${display}`;
  }).join("；");
}

// 打开流程保存弹窗，并把本次执行的真实步骤列给用户确认。
function openWorkflowModal(messageId, sourcePrompt, steps, button) {
  if (!steps?.length) {
    showNotice("这条回答没有可保存的查询步骤。");
    return;
  }
  pendingWorkflow = { messageId, sourcePrompt, steps, button };
  document.getElementById("workflow-name").value = suggestWorkflowName(steps);
  document.getElementById("workflow-instruction").value = "";
  const preview = document.getElementById("workflow-step-preview");
  preview.replaceChildren();
  for (const [index, step] of steps.entries()) {
    const row = document.createElement("div");
    row.className = "workflow-step-preview-row";
    const label = document.createElement("strong");
    label.textContent = `${index + 1}. ${toolInformation[step.tool]?.[0] || step.label || step.tool}`;
    const args = document.createElement("code");
    const relativeRule = (step.date_ranges || []).find((rule) => rule.mode === "relative");
    const displayArguments = { ...(step.arguments || {}) };
    if (relativeRule) {
      delete displayArguments[relativeRule.start_parameter];
      delete displayArguments[relativeRule.end_parameter];
    }
    const dateLabel = relativeRule
      ? `日期：滚动近 ${relativeRule.days} 天${relativeRule.end_offset_days === 0 ? "（含今天）" : "（截至昨天）"}`
      : "";
    const argumentSummary = Object.keys(displayArguments).length ? formatToolArguments(displayArguments) : "";
    args.textContent = [argumentSummary, dateLabel].filter(Boolean).join("；") || "无参数";
    row.append(label, args);
    preview.append(row);
  }
  workflowModalElement.hidden = false;
  document.getElementById("workflow-name").focus();
}

function suggestWorkflowName(steps) {
  // 用本次真实调用的工具名称生成简短默认标题，用户仍可自行修改。
  const labels = [...new Set(steps.map((step) => toolInformation[step.tool]?.[0] || step.label || step.tool))];
  return `${labels.slice(0, 2).join(" + ")} 查询`;
}

// 关闭弹窗并清理待保存的流程引用。
function closeWorkflowModal() {
  workflowModalElement.hidden = true;
  pendingWorkflow = null;
}

// 将流程名称、执行说明和来源消息提交到后端保存。
async function saveWorkflow() {
  if (!pendingWorkflow) return;
  const { messageId, sourcePrompt, button } = pendingWorkflow;
  const name = document.getElementById("workflow-name").value.trim();
  const instruction = document.getElementById("workflow-instruction").value.trim();
  if (!name) {
    showNotice("请填写流程名称。");
    document.getElementById("workflow-name").focus();
    return;
  }
  button.disabled = true;
  const saveButton = document.getElementById("workflow-save-button");
  saveButton.disabled = true;
  try {
    await apiRequest("/agent/workflows", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name,
        instruction: instruction || `按已记录的查询步骤执行，并根据结果回答用户请求：${sourcePrompt}`.slice(0, 1000),
        source_session_id: activeSessionId,
        source_message_id: messageId,
      }),
    });
    savedWorkflowSourceIds.add(messageId);
    button.textContent = "已保存为流程";
    closeWorkflowModal();
    await loadWorkflows();
    showNotice(`已保存流程“${name}”。之后可直接说“执行${name}”，也可点击右侧流程卡片。`);
  } catch (error) {
    showNotice(`保存流程失败：${error.message}`);
  } finally {
    button.disabled = false;
    saveButton.disabled = false;
  }
}

async function runWorkflow(workflow) {
  await sendMessage(`请执行已保存的流程“${workflow.name}”。`);
}

async function runWorkflowQuickly(workflow, button) {
  if (busy) {
    showNotice("当前对话仍在处理中，请稍后再执行流程。");
    return;
  }
  button.disabled = true;
  const originalText = button.textContent;
  button.textContent = "执行中…";
  try {
    const result = await apiRequest(`/agent/workflows/${encodeURIComponent(workflow.workflow_id)}/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: activeSessionId, arguments: {} }),
    });
    activeSessionId = result.session_id;
    localStorage.setItem(activeSessionStorageKey, activeSessionId);
    await loadSessions();
    await openSession(activeSessionId, true);
    const failed = (result.executed_steps || []).filter((step) => !step.ok).length;
    showNotice(failed ? `流程已执行，${failed} 项查询失败；结果已写入当前会话。` : `流程“${workflow.name}”已完成，结果已写入当前会话。`);
  } catch (error) {
    showNotice(`快速执行失败：${error.message}`);
  } finally {
    button.disabled = false;
    button.textContent = originalText;
  }
}

async function removeWorkflow(workflow) {
  if (!window.confirm(`删除可复用流程“${workflow.name}”？`)) return;
  try {
    await apiRequest(`/agent/workflows/${encodeURIComponent(workflow.workflow_id)}`, { method: "DELETE" });
    await loadWorkflows();
    showNotice(`已删除流程“${workflow.name}”。`);
  } catch (error) {
    showNotice(`删除流程失败：${error.message}`);
  }
}

function renderSessions(items) {
  closeSessionMenus();
  stateSessions = items;
  sessionsElement.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "query-empty";
    empty.textContent = "还没有对话记录。";
    sessionsElement.append(empty);
    return;
  }
  const pinned = items.filter((session) => session.pinned);
  const recent = items.filter((session) => !session.pinned);
  const createGroup = (label, isPinned, sessions) => {
    if (!sessions.length) return;
    const group = document.createElement("section");
    group.className = "session-group";
    const heading = document.createElement("div");
    heading.className = "session-group-label";
    heading.textContent = label;
    const stack = document.createElement("div");
    stack.className = "session-stack";
    stack.dataset.pinned = isPinned ? "1" : "0";
    sessions.forEach((session) => stack.append(createSessionCard(session)));
    group.append(heading, stack);
    sessionsElement.append(group);
  };
  createGroup("置顶", true, pinned);
  createGroup(pinned.length ? "其他对话" : "对话记录", false, recent);
}

function closeSessionMenus() {
  document.querySelectorAll(".session-menu:not([hidden])").forEach((menu) => {
    menu.hidden = true;
    menu.classList.remove("opens-up");
    menu.parentElement?.querySelector(".session-more")?.setAttribute("aria-expanded", "false");
  });
}

function renderSessionSearchResults(items, query) {
  sessionsElement.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "session-search-empty";
    empty.textContent = `没有找到包含“${query}”的对话内容。`;
    sessionsElement.append(empty);
    return;
  }
  for (const item of items) {
    const result = document.createElement("button");
    result.type = "button";
    result.className = "session-search-result";
    const title = document.createElement("span");
    title.className = "session-search-result-title";
    title.textContent = item.title || "新对话";
    const snippet = document.createElement("span");
    snippet.className = "session-search-result-snippet";
    snippet.textContent = item.snippet || "";
    const meta = document.createElement("span");
    meta.className = "session-search-result-meta";
    meta.textContent = `${item.role === "user" ? "你的提问" : "Agent 回复"} · ${formatTime(item.created_at)}`;
    result.append(title, snippet, meta);
    result.addEventListener("click", async () => {
      await openSession(item.session_id);
      jumpToMessage(item.message_id);
    });
    sessionsElement.append(result);
  }
}

async function searchSessionMessages(query) {
  const requestId = ++sessionSearchRequestId;
  if (!query) {
    renderSessions(stateSessions);
    return;
  }
  const loading = document.createElement("div");
  loading.className = "session-search-empty";
  loading.textContent = "正在搜索…";
  sessionsElement.replaceChildren(loading);
  try {
    const result = await apiRequest(`/agent/sessions/search?q=${encodeURIComponent(query)}`);
    if (requestId === sessionSearchRequestId && sessionSearchInput.value.trim() === query) {
      renderSessionSearchResults(result.items, query);
    }
  } catch (error) {
    if (requestId === sessionSearchRequestId) {
      const failure = document.createElement("div");
      failure.className = "session-search-empty";
      failure.textContent = `搜索失败：${error.message}`;
      sessionsElement.replaceChildren(failure);
    }
  }
}

function createSessionCard(session) {
    const row = document.createElement("div");
    row.className = `session${session.session_id === activeSessionId ? " active" : ""}`;
    row.dataset.id = session.session_id;
    row.dataset.pinned = session.pinned ? "1" : "0";
    row.tabIndex = 0;
    const grip = document.createElement("span");
    grip.className = "session-drag-grip";
    grip.textContent = "⋮⋮";
    grip.setAttribute("aria-hidden", "true");
    const body = document.createElement("div");
    body.className = "session-body";
    const title = document.createElement("div");
    title.className = "session-title";
    if (session.pinned) {
      const pin = document.createElement("span");
      pin.className = "session-pin-dot";
      pin.textContent = "●";
      title.append(pin);
    }
    const titleText = document.createElement("span");
    titleText.className = "session-title-text";
    titleText.textContent = session.title;
    title.append(titleText);
    const meta = document.createElement("div");
    meta.className = "session-meta";
    meta.textContent = `${formatTime(session.updated_at)}${session.message_count ? ` · ${Math.floor(session.message_count / 2)} 轮` : " · 未开始"}`;
    const actions = document.createElement("div");
    actions.className = "session-actions";
    const moreButton = document.createElement("button");
    moreButton.className = "session-more";
    moreButton.type = "button";
    moreButton.textContent = "···";
    moreButton.setAttribute("aria-label", `对话“${session.title}”的更多操作`);
    moreButton.setAttribute("aria-haspopup", "menu");
    moreButton.setAttribute("aria-expanded", "false");
    const menu = document.createElement("div");
    menu.className = "session-menu";
    menu.id = `session-menu-${session.session_id}`;
    menu.setAttribute("role", "menu");
    menu.hidden = true;
    moreButton.setAttribute("aria-controls", menu.id);

    const createMenuItem = (label, action, extraClass = "") => {
      const item = document.createElement("button");
      item.className = `session-menu-item${extraClass ? ` ${extraClass}` : ""}`;
      item.type = "button";
      item.setAttribute("role", "menuitem");
      item.textContent = label;
      item.addEventListener("click", (event) => {
        event.stopPropagation();
        closeSessionMenus();
        action();
      });
      return item;
    };
    menu.append(
      createMenuItem(session.pinned ? "取消置顶" : "置顶", () => toggleSessionPin(session)),
      createMenuItem("重命名", () => renameSession(session)),
      createMenuItem("删除", () => removeSession(session), "danger"),
    );
    moreButton.addEventListener("click", (event) => {
      event.stopPropagation();
      const shouldOpen = menu.hidden;
      closeSessionMenus();
      if (!shouldOpen) return;
      const bounds = row.getBoundingClientRect();
      const listBounds = sessionsElement.getBoundingClientRect();
      menu.classList.toggle("opens-up", bounds.bottom + 120 > Math.min(window.innerHeight, listBounds.bottom));
      menu.hidden = false;
      moreButton.setAttribute("aria-expanded", "true");
    });
    actions.append(moreButton, menu);
    body.append(title, meta);
    row.append(grip, body, actions);
    row.addEventListener("click", () => {
      if (!suppressSessionClick) openSession(session.session_id);
    });
    row.addEventListener("keydown", (event) => {
      if (event.target.closest("button")) return;
      if (event.key === "Enter" || event.key === " ") openSession(session.session_id);
    });
    return row;
}

async function toggleSessionPin(session) {
  if (busy) return;
  const nextPinned = !session.pinned;
  try {
    await apiRequest(`/agent/sessions/${encodeURIComponent(session.session_id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pinned: nextPinned }),
    });
    const others = stateSessions.filter((item) => item.session_id !== session.session_id);
    session.pinned = nextPinned;
    const pinned = others.filter((item) => item.pinned);
    const recent = others.filter((item) => !item.pinned);
    const ordered = nextPinned ? [session, ...pinned, ...recent] : [...pinned, session, ...recent];
    await persistSessionOrder(ordered.map((item) => ({ session_id: item.session_id, pinned: item.pinned })));
    await loadSessions();
    showNotice(nextPinned ? "已置顶，可拖动调整顺序。" : "已取消置顶。" );
  } catch (error) {
    showNotice(`更新置顶状态失败：${error.message}`);
  }
}

async function persistSessionOrder(items = readSessionOrder()) {
  await apiRequest("/agent/sessions/reorder", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items }),
  });
}

function readSessionOrder() {
  return [...sessionsElement.querySelectorAll(".session-stack")].flatMap((stack) =>
    [...stack.querySelectorAll(".session")].map((item) => ({
      session_id: item.dataset.id,
      pinned: stack.dataset.pinned === "1",
    }))
  );
}

function bindSessionDrag() {
  sessionsElement.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || event.target.closest("button")) return;
    const item = event.target.closest(".session");
    if (!item) return;
    const rect = item.getBoundingClientRect();
    dragState = {
      item, startX: event.clientX, startY: event.clientY,
      offsetX: event.clientX - rect.left, offsetY: event.clientY - rect.top,
      active: false, ghost: null,
    };
  });
  window.addEventListener("pointermove", (event) => {
    if (!dragState) return;
    if (!dragState.active) {
      if (Math.abs(event.clientX - dragState.startX) < 4 && Math.abs(event.clientY - dragState.startY) < 4) return;
      activateSessionDrag();
    }
    event.preventDefault();
    moveSessionDrag(event);
  }, { passive: false });
  window.addEventListener("pointerup", finishSessionDrag);
  window.addEventListener("pointercancel", finishSessionDrag);
}

function activateSessionDrag() {
  const { item } = dragState;
  const rect = item.getBoundingClientRect();
  const ghost = item.cloneNode(true);
  ghost.classList.add("session-ghost");
  ghost.style.width = `${rect.width}px`;
  ghost.style.left = `${rect.left}px`;
  ghost.style.top = `${rect.top}px`;
  document.body.append(ghost);
  item.classList.add("dragging");
  dragState.ghost = ghost;
  dragState.active = true;
}

function moveSessionDrag(event) {
  const { ghost, item } = dragState;
  ghost.style.left = `${event.clientX - dragState.offsetX}px`;
  ghost.style.top = `${event.clientY - dragState.offsetY}px`;
  const target = document.elementFromPoint(event.clientX, event.clientY);
  const stack = target?.closest(".session-stack");
  if (!stack || !sessionsElement.contains(stack)) return;
  const siblings = [...stack.querySelectorAll(".session")].filter((node) => node !== item);
  let before = null;
  for (const sibling of siblings) {
    const rect = sibling.getBoundingClientRect();
    if (event.clientY < rect.top + rect.height / 2) { before = sibling; break; }
  }
  if (stack.contains(item) && item.nextElementSibling === before) return;
  const previous = new Map([...sessionsElement.querySelectorAll(".session")].map((node) => [node, node.getBoundingClientRect()]));
  stack.insertBefore(item, before);
  for (const node of sessionsElement.querySelectorAll(".session")) {
    const old = previous.get(node);
    if (!old) continue;
    const delta = old.top - node.getBoundingClientRect().top;
    if (!delta) continue;
    node.style.transition = "none";
    node.style.transform = `translateY(${delta}px)`;
    requestAnimationFrame(() => { node.style.transition = ""; node.style.transform = ""; });
  }
}

async function finishSessionDrag() {
  if (!dragState) return;
  const { active, ghost, item } = dragState;
  dragState = null;
  if (!active) return;
  ghost?.remove();
  item.classList.remove("dragging");
  suppressSessionClick = true;
  setTimeout(() => { suppressSessionClick = false; }, 250);
  try {
    await persistSessionOrder();
    await loadSessions();
  } catch (error) {
    showNotice(`保存会话顺序失败：${error.message}`);
    await loadSessions();
  }
}

async function loadSessions() {
  const result = await apiRequest("/agent/sessions");
  stateSessions = result.items;
  if (!sessionSearchOpen || !sessionSearchInput.value.trim()) renderSessions(result.items);
  return result.items;
}

async function openSession(sessionId, force = false) {
  if ((busy && !force) || !sessionId) return;
  try {
    const session = await apiRequest(`/agent/sessions/${encodeURIComponent(sessionId)}`);
    activeSessionId = session.session_id;
    activeSessionTitle = session.title;
    localStorage.setItem(activeSessionStorageKey, activeSessionId);
    sessionTitleElement.textContent = activeSessionTitle;
    renderMessages(session.messages);
    void loadEmailDrafts(activeSessionId);
    await loadSessions();
  } catch (error) {
    showNotice(error.message);
  }
}

async function createSession() {
  if (busy) return;
  // 新对话先作为页面草稿展示，等用户首次发送消息时由聊天接口创建记录。
  activeSessionId = null;
  activeSessionTitle = "新对话";
  localStorage.removeItem(activeSessionStorageKey);
  sessionTitleElement.textContent = activeSessionTitle;
  renderMessages([]);
  await loadSessions();
  inputElement.focus();
}

async function renameSession(session) {
  if (busy) return;
  const title = window.prompt("为这段对话输入新名称：", session.title);
  if (title === null || !title.trim()) return;
  try {
    await apiRequest(`/agent/sessions/${encodeURIComponent(session.session_id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: title.trim() }),
    });
    if (session.session_id === activeSessionId) {
      activeSessionTitle = title.trim();
      sessionTitleElement.textContent = activeSessionTitle;
    }
    await loadSessions();
  } catch (error) {
    showNotice(`重命名失败：${error.message}`);
  }
}

async function removeSession(session) {
  if (busy) return;
  if (!window.confirm(`删除对话“${session.title}”及其聊天记录？`)) return;
  try {
    await apiRequest(`/agent/sessions/${encodeURIComponent(session.session_id)}`, { method: "DELETE" });
    if (session.session_id === activeSessionId) {
      activeSessionId = null;
      localStorage.removeItem(activeSessionStorageKey);
      const sessions = await loadSessions();
      if (sessions.length) await openSession(sessions[0].session_id);
      else await createSession();
    } else {
      await loadSessions();
    }
  } catch (error) {
    showNotice(`删除失败：${error.message}`);
  }
}

async function readAgentEvents(response, onEvent) {
  if (!response.ok) {
    const result = await response.json();
    throw new Error(result.detail || `请求失败：${response.status}`);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    let boundary = buffer.indexOf("\n\n");
    while (boundary >= 0) {
      const frame = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const eventName = frame.match(/^event:(.*)$/m)?.[1]?.trim();
      const dataLine = frame.match(/^data:(.*)$/m)?.[1];
      if (eventName && dataLine) onEvent(eventName, JSON.parse(dataLine));
      boundary = buffer.indexOf("\n\n");
    }
    if (done) break;
  }
}

async function sendMessage(message) {
  if (busy || uploadingAttachments || !message.trim()) return;
  const previousSessionId = activeSessionId;
  const requestController = new AbortController();
  activeRequestController = requestController;
  busy = true;
  inputElement.value = "";
  sendButton.disabled = true;
  sendButton.textContent = "处理中";
  stopButton.hidden = false;
  renderPendingAttachments();
  const liveTurnId = `live-${Date.now()}`;
  const userBubble = addBubble("user", message);
  userBubble.dataset.turnId = liveTurnId;
  refreshConversationRail();
  const answerBubble = addBubble("assistant", "");
  answerBubble.dataset.turnId = liveTurnId;
  answerBubble.dataset.answerFor = liveTurnId;
  answerBubble.classList.add("pending");
  const statusLog = document.createElement("div");
  statusLog.className = "status-log";
  answerBubble.prepend(statusLog);
  let rawAnswer = "";
  const toolRows = new Map();
  const sideToolRows = new Map();
  let currentThinkingRow = null;
  const toolsUsed = [];
  const attachmentIds = pendingAttachments.filter((item) => item.kind !== "image").map((item) => item.attachment_id);
  const imageIds = pendingAttachments.filter((item) => item.kind === "image").map((item) => item.attachment_id);
  let answerReceived = false;
  try {
    const response = await fetch("/agent/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: activeSessionId, message, attachments: attachmentIds, images: imageIds }),
      signal: requestController.signal,
    });
    await readAgentEvents(response, (eventName, data) => {
      if (eventName === "start" && data.session_id) {
        // 服务端在收到首条消息后创建正式会话，并通过开始事件返回会话编号。
        activeSessionId = data.session_id;
        localStorage.setItem(activeSessionStorageKey, activeSessionId);
      }
      if (eventName === "thinking") {
        finishStatusRow(currentThinkingRow, true, "分析阶段完成");
        currentThinkingRow = addStatusRow(statusLog, data.message || "正在处理…", "active");
      }
      if (eventName === "delta") {
        rawAnswer += data.text || "";
        renderAgentMarkdown(answerBubble.__answer, rawAnswer, false);
        chatElement.scrollTop = chatElement.scrollHeight;
        updateChatJumpBottomButton();
      }
      if (eventName === "reset") {
        rawAnswer = "";
        renderAgentMarkdown(answerBubble.__answer, "", false);
      }
      if (eventName === "tool_start") {
        finishStatusRow(currentThinkingRow, true, "已确定查询步骤");
        const label = toolInformation[data.name]?.[0] || data.name;
        const row = addToolStepRow(statusLog, { ...data, label }, true);
        toolRows.set(data.step_id, row);
        sideToolRows.set(data.step_id, addLiveExecution({
          tool: data.name, ok: undefined, summary: "执行中…", at: "", targetBubble: answerBubble,
          stepIndex: data.step_number, step_id: data.step_id,
        }));
      }
      if (eventName === "tool_end") {
        if (data.success) toolsUsed.push(data.name);
        finishToolStepRow(toolRows.get(data.step_id), data);
        updateLiveExecution(sideToolRows.get(data.step_id), data);
        if (data.email_draft) {
          createEmailDraftCard(answerBubble, data.email_draft);
          clearPendingAttachments();
        }
        if (Array.isArray(data.consumed_attachment_ids) && data.consumed_attachment_ids.length) {
          const consumedIds = new Set(data.consumed_attachment_ids);
          pendingAttachments = pendingAttachments.filter((item) => !consumedIds.has(item.attachment_id));
          renderPendingAttachments();
        }
      }
      if (eventName === "done") {
        finishStatusRow(currentThinkingRow, true, "分析与查询完成");
        const answer = data.answer || "我暂时无法生成回答。";
        if (!rawAnswer) rawAnswer = answer;
        renderAgentMarkdown(answerBubble.__answer, answer, true);
        addStatusRow(statusLog, "回答已生成", "success");
        answerBubble.classList.remove("pending");
        if (toolsUsed.length) appendToolNote(answerBubble, toolsUsed);
        answerReceived = true;
      }
      if (eventName === "error") {
        finishStatusRow(currentThinkingRow, false, "处理未完成");
        rawAnswer += rawAnswer ? `\n\n---\n\n暂时无法处理：${data.message}` : `暂时无法处理：${data.message}`;
        renderAgentMarkdown(answerBubble.__answer, rawAnswer, true);
        addStatusRow(statusLog, `执行失败：${data.message}`, "error");
        answerBubble.classList.remove("pending");
      }
    });
    if (answerReceived) {
      await openSession(activeSessionId, true);
      await loadSessions();
    }
  } catch (error) {
    if (error.name === "AbortError") {
      if (previousSessionId) {
        await openSession(previousSessionId, true);
      } else {
        activeSessionId = null;
        activeSessionTitle = "新对话";
        localStorage.removeItem(activeSessionStorageKey);
        sessionTitleElement.textContent = activeSessionTitle;
        renderMessages([]);
        await loadSessions();
      }
      showNotice("已停止当前轮次；未完成的内容不会保存到对话记录。 ");
      return;
    }
    renderAgentMarkdown(answerBubble.__answer, `暂时无法处理：${error.message}`, true);
    addStatusRow(statusLog, `连接中断：${error.message}`, "error");
    answerBubble.classList.remove("pending");
  } finally {
    busy = false;
    activeRequestController = null;
    stopButton.hidden = true;
    sendButton.disabled = false;
    renderPendingAttachments();
    sendButton.textContent = "发送";
    inputElement.focus();
  }
}

function createEmailDraftCard(bubble, draft) {
  if (!draft?.draft_id || bubble.querySelector(`[data-email-draft-id="${CSS.escape(draft.draft_id)}"]`)) return null;
  const card = document.createElement("section");
  card.className = "email-confirm-card";
  card.dataset.emailDraftId = draft.draft_id;
  const heading = document.createElement("div");
  heading.className = "email-confirm-heading";
  const title = document.createElement("strong");
  title.textContent = "邮件发送确认";
  const state = document.createElement("span");
  state.className = "email-confirm-state";
  heading.append(title, state);
  const sender = document.createElement("div");
  sender.className = "email-confirm-meta";
  sender.textContent = `发件身份：${draft.sender_role === "user" ? "个人邮箱" : "系统邮箱"}`;
  const recipients = document.createElement("div");
  recipients.className = "email-confirm-meta";
  recipients.textContent = `收件人：${(draft.recipients || []).join("、") || "未设置"}`;
  const cc = document.createElement("div");
  cc.className = "email-confirm-meta";
  cc.textContent = `抄送：${(draft.cc_recipients || []).join("、") || "无"}`;
  const subject = document.createElement("div");
  subject.className = "email-confirm-subject";
  subject.textContent = `主题：${draft.subject || "（无主题）"}`;
  const body = document.createElement("pre");
  body.className = "email-confirm-body";
  body.textContent = draft.body || "";
  card.append(heading, sender, recipients, cc, subject, body);
  if (draft.links?.length) {
    const links = document.createElement("div");
    links.className = "email-confirm-meta";
    links.textContent = `正文链接：${draft.links.map((item) => `${item.name}（${item.url}）`).join("、")}`;
    card.append(links);
  }
  if (draft.attachments?.length) {
    const attachments = document.createElement("div");
    attachments.className = "email-confirm-meta";
    attachments.textContent = `附件：${draft.attachments.join("、")}`;
    card.append(attachments);
  }
  if (draft.images?.length) {
    const images = document.createElement("div");
    images.className = "email-confirm-meta";
    images.textContent = `正文插图：${draft.images.join("、")}`;
    card.append(images);
  }
  const actions = document.createElement("div");
  actions.className = "email-confirm-actions";
  const confirm = document.createElement("button");
  confirm.type = "button";
  confirm.className = "email-confirm-send";
  confirm.textContent = "确认并发送";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "email-confirm-cancel";
  cancel.textContent = "取消草稿";
  actions.append(confirm, cancel);
  card.append(actions);

  const setState = (status, detail = "") => {
    const labels = {
      pending: "待确认", sending: "发送中", sent: "已发送", failed: "发送失败",
      unknown: "结果待核实", cancelled: "已取消",
    };
    state.textContent = labels[status] || status;
    state.dataset.status = status;
    actions.hidden = status !== "pending";
    if (detail) {
      let note = card.querySelector(".email-confirm-result");
      if (!note) {
        note = document.createElement("div");
        note.className = "email-confirm-result";
        card.append(note);
      }
      note.textContent = detail;
    }
  };
  confirm.addEventListener("click", async () => {
    if (!window.confirm(`确认发送这封邮件给 ${(draft.recipients || []).join("、")}？`)) return;
    confirm.disabled = true;
    cancel.disabled = true;
    setState("sending");
    try {
      const result = await apiRequest(`/agent/email-drafts/${encodeURIComponent(draft.draft_id)}/confirm`, { method: "POST" });
      const detail = result.status === "unknown"
        ? "发送结果暂时无法确认，请先检查邮箱已发送记录，不要重复发送。"
        : result.status === "sent"
          ? "邮件已发送。"
          : (result.result?.error || "邮件发送失败。请检查原因后重新起草。");
      setState(result.status, detail);
    } catch (error) {
      setState("unknown", `发送结果无法确认：${error.message}。请先检查邮箱已发送记录，不要重复发送。`);
    } finally {
      confirm.disabled = false;
      cancel.disabled = false;
    }
  });
  cancel.addEventListener("click", async () => {
    cancel.disabled = true;
    confirm.disabled = true;
    try {
      await apiRequest(`/agent/email-drafts/${encodeURIComponent(draft.draft_id)}/cancel`, { method: "POST" });
      setState("cancelled");
    } catch (error) {
      setState("pending", error.message);
    } finally {
      confirm.disabled = false;
      cancel.disabled = false;
    }
  });
  bubble.append(card);
  setState(draft.status || "pending");
  return card;
}

async function loadEmailDrafts(sessionId) {
  if (!sessionId) return;
  try {
    const result = await apiRequest(`/agent/sessions/${encodeURIComponent(sessionId)}/email-drafts`);
    for (const draft of result.items || []) {
      let card = chatElement.querySelector(`[data-email-draft-id="${CSS.escape(draft.draft_id)}"]`);
      if (!card) {
        const assistantBubbles = chatElement.querySelectorAll(".bubble.assistant");
        const lastAssistant = assistantBubbles[assistantBubbles.length - 1];
        if (lastAssistant) card = createEmailDraftCard(lastAssistant, draft);
      }
      if (!card) continue;
      const state = card.querySelector(".email-confirm-state");
      const labels = { pending: "待确认", sending: "发送中", sent: "已发送", failed: "发送失败", unknown: "结果待核实", cancelled: "已取消" };
      state.textContent = labels[draft.status] || draft.status;
      state.dataset.status = draft.status;
      card.querySelector(".email-confirm-actions").hidden = draft.status !== "pending";
      let message = "";
      if (draft.status === "sent") message = "邮件已发送。";
      if (draft.status === "unknown") message = "发送结果暂时无法确认，请先检查邮箱已发送记录，不要重复发送。";
      if (draft.status === "failed") message = draft.result?.error || "邮件发送失败。请检查原因后重新起草。";
      if (draft.status === "sending") message = "邮件正在发送，请稍候。";
      if (message) {
        let note = card.querySelector(".email-confirm-result");
        if (!note) {
          note = document.createElement("div");
          note.className = "email-confirm-result";
          card.append(note);
        }
        note.textContent = message;
      }
    }
  } catch (error) {
    if (!String(error.message).includes("无权查看邮件草稿")) showNotice(`读取邮件草稿状态失败：${error.message}`);
  }
}

stopButton.addEventListener("click", () => activeRequestController?.abort());

async function loadStatus() {
  try {
    const status = await apiRequest("/agent/status");
    attachButton.hidden = !(status.tools || []).some((name) => ["prepare_email", "save_email_to_mailbox"].includes(name));
    if (status.configured) {
      statusText.textContent = `模型已连接 · ${status.model}`;
      statusDot.classList.add("online");
    } else {
      statusText.textContent = "模型未配置";
      statusDot.classList.add("error");
      showNotice("Agent 页面已就绪；请在项目根目录 .env 中配置模型密钥和模型名称后重启服务。聊天记录会保存在本地数据库中。 ");
    }
  } catch (error) {
    attachButton.hidden = true;
    statusText.textContent = "服务未连接";
    statusDot.classList.add("error");
  }
}

formElement.addEventListener("submit", (event) => {
  event.preventDefault();
  sendMessage(inputElement.value.trim());
});

attachButton.addEventListener("click", () => attachmentInput.click());
attachmentInput.addEventListener("change", async () => {
  await uploadAttachmentFiles(attachmentInput.files || []);
  attachmentInput.value = "";
});
inputElement.addEventListener("paste", async (event) => {
  const clipboard = event.clipboardData;
  const clipboardFiles = [...(clipboard?.files || [])];
  if (!clipboardFiles.length && clipboard?.items) {
    for (const item of clipboard.items) {
      if (item.kind === "file") {
        const file = item.getAsFile();
        if (file) clipboardFiles.push(file);
      }
    }
  }
  if (!clipboardFiles.length) return;
  event.preventDefault();
  await uploadAttachmentFiles(clipboardFiles);
});

inputElement.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendMessage(inputElement.value.trim());
  }
});

document.getElementById("new-chat").addEventListener("click", createSession);
sessionSearchToggle.addEventListener("click", () => {
  sessionSearchOpen = true;
  sessionSearchBox.hidden = false;
  sessionSearchToggle.setAttribute("aria-expanded", "true");
  sessionSearchInput.focus();
});
sessionSearchInput.addEventListener("input", () => {
  clearTimeout(sessionSearchTimer);
  const query = sessionSearchInput.value.trim();
  if (!query) {
    sessionSearchRequestId += 1;
    renderSessions(stateSessions);
    return;
  }
  sessionSearchTimer = setTimeout(() => searchSessionMessages(query), 250);
});
sessionSearchInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    clearTimeout(sessionSearchTimer);
    searchSessionMessages(sessionSearchInput.value.trim());
  }
  if (event.key === "Escape") sessionSearchClose.click();
});
sessionSearchClose.addEventListener("click", () => {
  clearTimeout(sessionSearchTimer);
  sessionSearchRequestId += 1;
  sessionSearchOpen = false;
  sessionSearchInput.value = "";
  sessionSearchBox.hidden = true;
  sessionSearchToggle.setAttribute("aria-expanded", "false");
  renderSessions(stateSessions);
  sessionSearchToggle.focus();
});
bindConversationRail();
bindSessionDrag();
document.addEventListener("click", (event) => {
  if (!event.target.closest(".session-actions")) closeSessionMenus();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeSessionMenus();
});
document.getElementById("workflow-save-button").addEventListener("click", saveWorkflow);
workflowModalElement.querySelector("[data-close-workflow]").addEventListener("click", closeWorkflowModal);
workflowModalElement.addEventListener("click", (event) => {
  if (event.target === workflowModalElement) closeWorkflowModal();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !workflowModalElement.hidden) closeWorkflowModal();
});

async function initialize() {
  try {
    await loadWorkflows();
  } catch (error) {
    showNotice(`无法读取工作流：${error.message}`);
  }
  await loadStatus();
  try {
    const sessions = await loadSessions();
    const selected = sessions.find((session) => session.session_id === activeSessionId);
    if (selected) await openSession(selected.session_id);
    else if (sessions.length) await openSession(sessions[0].session_id);
    else await createSession();
  } catch (error) {
    renderWelcome();
    showNotice(`无法读取会话记录：${error.message}`);
  }
}

initialize();
