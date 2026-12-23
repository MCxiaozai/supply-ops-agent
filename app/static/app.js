/* 页面只通过业务 API 读写数据，不直接操作 SQLite 文件。 */
let activeProducts = [];
let activeSuppliers = [];
let activeListings = [];
let activeWarehouses = [];
let toastTimer;
let reportImageUrl = null;
let inventoryAlertImageUrl = null;
let weeklyReportImageUrl = null;
let procurementAlertImageUrl = null;

const titles = {
  overview: "业务总览", products: "自家商品档案", inventory: "库存与流水",
  merchants: "平台商家档案", suppliers: "供货商档案", listings: "平台商品页面", quotes: "供货商采购报价",
  "mall-prices": "商城零售价格", orders: "销售订单", report: "业务报表", scheduler: "定时任务", approvals: "决策审核",
};

const scheduledJobTitles = {
  daily_report: "日报生成", weekly_report: "周报生成", inventory_alert_scan: "库存预警扫描", promotion_scan: "优惠候选扫描", procurement_quote_scan: "采购报价扫描",
};

function showToast(message, isError = false) {
  const toast = document.getElementById("toast");
  toast.textContent = message;
  toast.className = `toast show${isError ? " error" : ""}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.className = "toast"; }, 3600);
}

async function request(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.body) headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...options, headers });
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json") ? await response.json() : await response.text();
  if (!response.ok) {
    const detail = typeof body === "object" ? body.detail : body;
    throw new Error(`${response.status}: ${detail || response.statusText}`);
  }
  return body;
}

function cellText(value) {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function renderTable(containerId, columns, rows) {
  const container = document.getElementById(containerId);
  container.replaceChildren();
  if (!rows || rows.length === 0) {
    const empty = document.createElement("div");
    empty.className = "table-empty";
    empty.textContent = "暂无数据";
    container.append(empty);
    return;
  }
  const table = document.createElement("table");
  table.className = "data-table";
  const head = document.createElement("thead");
  const headerRow = document.createElement("tr");
  for (const column of columns) {
    const th = document.createElement("th");
    th.textContent = column.label;
    headerRow.append(th);
  }
  head.append(headerRow);
  const body = document.createElement("tbody");
  for (const row of rows) {
    const tr = document.createElement("tr");
    for (const column of columns) {
      const td = document.createElement("td");
      const value = column.render ? column.render(row) : row[column.key];
      td.textContent = cellText(value);
      tr.append(td);
    }
    body.append(tr);
  }
  table.append(head, body);
  container.append(table);
}

function setSelectOptions(selectId, rows, valueKey, labelFn, placeholder) {
  const select = document.getElementById(selectId);
  const previous = select.value;
  select.replaceChildren();
  if (placeholder !== null) {
    const first = document.createElement("option");
    first.value = "";
    first.textContent = placeholder;
    select.append(first);
  }
  for (const row of rows) {
    const option = document.createElement("option");
    option.value = String(row[valueKey]);
    option.textContent = labelFn(row);
    select.append(option);
  }
  if ([...select.options].some((option) => option.value === previous)) select.value = previous;
}

function optionalNumber(form, field, integer = true) {
  const value = new FormData(form).get(field);
  if (value === null || value === "") return null;
  return integer ? Number.parseInt(value, 10) : Number(value);
}

function optionalText(form, field) {
  const value = new FormData(form).get(field);
  return value === null || value === "" ? null : String(value).trim();
}

function localDateTimeValue() {
  const now = new Date(Date.now() - new Date().getTimezoneOffset() * 60000);
  return now.toISOString().slice(0, 16);
}

function localDateValue() {
  return localDateTimeValue().slice(0, 10);
}

function supplierTypeName(value) {
  return ({ supplier: "供应商", retailer: "零售商", importer: "进口商", manufacturer: "制造商", other: "其他" })[value] || value;
}

function statusName(value) {
  return ({ pending: "待付款", paid: "已付款", shipped: "已发货", completed: "已完成", partially_refunded: "部分退款", refunded: "已退款", cancelled: "已取消", active: "在售", in_stock: "有货", out_of_stock: "缺货", unavailable: "不可用", unknown: "未知" })[value] || value;
}

function movementTypeName(value) {
  return ({
    inbound: "入库", outbound: "出库", reserve: "预留", release: "释放预留",
    adjustment: "盘点调整", transit_in: "转为在途", transit_received: "在途到货",
  })[value] || value;
}

function syncMovementFormFields() {
  const form = document.getElementById("movement-form");
  const isAdjustment = form.elements.movement_type.value === "adjustment";
  const quantityField = document.getElementById("movement-quantity-field");
  const countedField = document.getElementById("movement-counted-field");
  const quantityInput = form.elements.quantity;
  const countedInput = form.elements.counted_on_hand;

  quantityField.hidden = isAdjustment;
  quantityInput.disabled = isAdjustment;
  quantityInput.required = !isAdjustment;
  countedField.hidden = !isAdjustment;
  countedInput.disabled = !isAdjustment;
  countedInput.required = isAdjustment;
}

function setConnection(isOnline) {
  const label = document.getElementById("connection-label");
  label.textContent = isOnline ? "API 已连接" : "API 未连接";
  label.previousElementSibling.classList.toggle("online", isOnline);
}

async function loadProducts() {
  const data = await request("/products?limit=200");
  activeProducts = data.items;
  document.getElementById("products-count").textContent = `共 ${data.total} 条商品档案`;
  document.getElementById("stat-products").textContent = data.total;
  renderTable("products-table", [
    { key: "sku", label: "SKU" }, { key: "name", label: "商品名称" },
    { key: "brand", label: "品牌" }, { key: "manufacturer_part_number", label: "厂商型号" },
    { key: "capacity_gb", label: "单根 GB" }, { key: "ddr_generation", label: "代数" },
    { key: "speed_mts", label: "速率 MT/s" }, { key: "module_count", label: "根数" },
  ], data.items);
  setSelectOptions("inventory-sku", activeProducts, "sku", (row) => `${row.sku} · ${row.name}`, "选择商品");
  setSelectOptions("order-sku", activeProducts, "sku", (row) => `${row.sku} · ${row.name}`, "选择商品");
  setSelectOptions("listing-product", activeProducts, "sku", (row) => `${row.sku} · ${row.name}`, "暂不匹配");
  setSelectOptions("quote-product", activeProducts, "sku", (row) => `${row.sku} · ${row.name}`, "选择商品");
  setSelectOptions("mall-product", activeProducts, "sku", (row) => `${row.sku} · ${row.name}`, "选择商品");
}

async function loadInventory() {
  const [inventory, movements, warehouseData] = await Promise.all([
    request("/inventory?limit=200"), request("/inventory/movements?limit=100"),
    request("/warehouses"),
  ]);
  document.getElementById("inventory-count").textContent = `共 ${inventory.total} 条库存记录`;
  document.getElementById("stat-inventory").textContent = inventory.total;
  activeWarehouses = warehouseData.items;
  setSelectOptions("movement-warehouse", activeWarehouses, "code", (row) => `${row.name} · ${row.code}`, null);
  setSelectOptions("safety-warehouse", activeWarehouses, "code", (row) => `${row.name} · ${row.code}`, "选择仓库");
  setSelectOptions("order-warehouse", activeWarehouses, "code", (row) => row.code, "按库存自动分配");
  const stockedProducts = [...new Map(inventory.items.map((row) => [row.sku, row])).values()];
  setSelectOptions("safety-sku", stockedProducts, "sku", (row) => `${row.sku} · ${row.name}`, "选择商品");
  renderTable("inventory-table", [
    { key: "sku", label: "SKU" }, { key: "name", label: "商品" },
    { key: "warehouse_code", label: "仓库" }, { key: "on_hand", label: "现货" },
    { key: "reserved", label: "预留" }, { key: "available", label: "可用" },
    { key: "in_transit", label: "在途" }, { key: "safety_stock", label: "警戒线" },
  ], inventory.items);
  renderTable("movements-table", [
    { key: "created_at", label: "时间" }, { key: "sku", label: "SKU" },
    { key: "warehouse_code", label: "仓库" },
    { key: "movement_type", label: "操作", render: (row) => movementTypeName(row.movement_type) },
    { key: "quantity", label: "数量" },
    {
      key: "balance_after",
      label: "盘点后现货",
      render: (row) => row.movement_type === "adjustment" ? row.balance_after : "—",
    },
    { key: "reference", label: "参考号" },
    { key: "note", label: "备注" },
  ], movements.items);
}

async function loadSuppliers() {
  const data = await request("/suppliers?limit=200");
  activeSuppliers = data.items;
  // 同一份合作方数据按类型拆分展示，避免平台卖家与供货商混在一起。
  const platformMerchants = data.items.filter((row) => ["retailer", "importer", "other"].includes(row.supplier_type));
  const supplyPartners = data.items.filter((row) => ["supplier", "manufacturer"].includes(row.supplier_type));
  document.getElementById("merchants-count").textContent = `共 ${platformMerchants.length} 家平台商家`;
  document.getElementById("suppliers-count").textContent = `共 ${supplyPartners.length} 家供货商`;
  document.getElementById("stat-suppliers").textContent = data.total;
  const merchantColumns = [
    { key: "supplier_code", label: "商家编码" }, { key: "name", label: "商家名称" },
    { key: "supplier_type", label: "类型", render: (row) => supplierTypeName(row.supplier_type) },
    { key: "country", label: "国家/地区" }, { key: "contact_name", label: "联系人" },
    { key: "contact_email", label: "邮箱" }, { key: "contact_phone", label: "电话" },
  ];
  renderTable("merchants-table", merchantColumns, platformMerchants);
  renderTable("suppliers-table", merchantColumns.map((column) => ({
    ...column,
    label: column.label.replace("商家", "供货商"),
  })), supplyPartners);
  setSelectOptions("listing-supplier", platformMerchants, "id", (row) => `${row.name} · ${row.supplier_code}`, "选择平台商家");
  setSelectOptions("quote-supplier", supplyPartners, "id", (row) => `${row.name} · ${row.supplier_code}`, "选择供货商");
  setSelectOptions("mall-supplier", platformMerchants, "id", (row) => `${row.name} · ${row.supplier_code}`, "选择平台商家/店铺");
}

async function loadListings() {
  const data = await request("/platform-listings?limit=200");
  activeListings = data.items;
  document.getElementById("listings-count").textContent = `共 ${data.total} 个页面`;
  document.getElementById("stat-listings").textContent = data.total;
  renderTable("listings-table", [
    { key: "platform_code", label: "平台" }, { key: "supplier_name", label: "商家" },
    { key: "product_sku", label: "匹配 SKU" }, { key: "title", label: "页面标题" },
    { key: "platform_product_id", label: "平台商品 ID" },
    { key: "listing_status", label: "状态", render: (row) => statusName(row.listing_status) },
    { key: "listing_url", label: "商品链接" },
  ], data.items);
  updateMallListingOptions();
}

function updateMallListingOptions() {
  const supplierId = document.getElementById("mall-supplier").value;
  const productSku = document.getElementById("mall-product").value;
  const matching = activeListings.filter((row) =>
    String(row.supplier_id) === supplierId && row.product_sku === productSku
  );
  setSelectOptions(
    "mall-listing", matching, "id",
    (row) => `${row.platform_code} · ${row.title}`,
    "不关联页面",
  );
}

async function loadSupplierQuotes() {
  const data = await request("/supplier-quotes?limit=100");
  document.getElementById("quotes-count").textContent = `共 ${data.total} 条采购报价`;
  renderTable("quotes-table", [
    { key: "observed_at", label: "采集时间" },
    { key: "product_sku", label: "SKU" }, { key: "supplier_name", label: "商家" },
    { key: "price_amount", label: "采购单价" },
    { key: "currency", label: "币种" }, { key: "shipping_amount", label: "运费" },
    { key: "tax_amount", label: "税费" }, { key: "minimum_order_quantity", label: "起订量" },
    { key: "available_quantity", label: "可供数量" }, { key: "lead_time_days", label: "交期（天）" },
    { key: "price_basis", label: "报价口径" },
    { key: "availability", label: "库存状态", render: (row) => statusName(row.availability) },
  ], data.items);
}

async function loadMallPrices() {
  const data = await request("/mall-price-history?limit=100");
  document.getElementById("mall-prices-count").textContent = `共 ${data.total} 条商城价格`;
  renderTable("mall-prices-table", [
    { key: "observed_at", label: "采集时间" },
    { key: "product_sku", label: "SKU" }, { key: "supplier_name", label: "商家/店铺" },
    { key: "platform_code", label: "平台" }, { key: "price_amount", label: "当前售价" },
    { key: "list_price_amount", label: "页面标价" }, { key: "currency", label: "币种" },
    { key: "shipping_amount", label: "运费" }, { key: "available_quantity", label: "页面库存" },
    { key: "availability", label: "库存状态", render: (row) => statusName(row.availability) },
    { key: "promotion_details", label: "促销信息" },
  ], data.items);
}

async function loadOrders() {
  const data = await request("/sales/orders?limit=100");
  document.getElementById("orders-count").textContent = `共 ${data.total} 笔订单`;
  renderTable("orders-table", [
    { key: "order_no", label: "订单号" }, { key: "order_time", label: "下单时间" },
    { key: "channel", label: "渠道" },
    { key: "status", label: "状态", render: (row) => statusName(row.status) },
    { key: "net_amount", label: "净额（元）" },
    { key: "items", label: "商品 / 仓库", render: (row) => row.items.map((item) => {
      const locations = item.allocations.map((allocation) => allocation.shipped_quantity > 0
        ? `${allocation.warehouse_code} 已发${allocation.shipped_quantity}件`
        : `${allocation.warehouse_code} 分配${allocation.quantity}件`).join("、");
      return `${item.sku} × ${item.quantity}${locations ? `（${locations}）` : "（仓库未记录）"}`;
    }).join("；") },
  ], data.items);
}

async function loadOverview() {
  const [report, lowStock] = await Promise.all([
    request(`/reports/daily?report_date=${localDateValue()}`),
    request("/inventory/low-stock"),
  ]);
  const totals = report.report.sales.totals;
  document.getElementById("overview-sales").innerHTML = "";
  const number = document.createElement("div");
  number.className = "sales-number";
  const amount = document.createElement("strong");
  amount.textContent = `¥${totals.net_sales}`;
  const amountLabel = document.createElement("span");
  amountLabel.textContent = "今日净销售额";
  number.append(amount, amountLabel);
  const meta = document.createElement("div");
  meta.className = "sales-meta";
  for (const [label, value] of [
    ["订单数", totals.order_count], ["销量", totals.units_sold], ["退款", `¥${totals.refund_amount}`],
  ]) {
    const line = document.createElement("span");
    const valueNode = document.createElement("b");
    line.textContent = label;
    valueNode.textContent = String(value);
    line.append(valueNode);
    meta.append(line);
  }
  document.getElementById("overview-sales").append(number, meta);
  const list = document.getElementById("overview-lowstock");
  list.replaceChildren();
  if (!lowStock.items.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "当前没有低库存记录";
    list.append(empty);
  } else {
    for (const item of lowStock.items.slice(0, 5)) {
      const row = document.createElement("div");
      row.className = "compact-row";
      const name = document.createElement("span");
      name.textContent = cellText(item.sku);
      const detail = document.createElement("small");
      detail.textContent = `${cellText(item.name)} · ${cellText(item.warehouse_code)}`;
      name.append(detail);
      const count = document.createElement("span");
      const isUrgent = item.severity === "urgent";
      count.className = `stock-count severity-badge ${isUrgent ? "severity-urgent" : "severity-warning"}`;
      count.textContent = `${isUrgent ? "告急" : "预警"} · 可用 ${item.available}`;
      row.append(name, count);
      list.append(row);
    }
  }
}

async function loadReport() {
  const reportDate = document.getElementById("report-date").value;
  const response = await request(`/reports/daily?report_date=${encodeURIComponent(reportDate)}`);
  document.getElementById("report-content").textContent = response.markdown;
  document.getElementById("report-json").textContent = JSON.stringify(response.report, null, 2);
  document.getElementById("report-generated").textContent = `生成于 ${response.report.generated_at}`;
}

async function loadAll() {
  try {
    setConnection(true);
    const permissions = window.supplyUser?.permissions || {};
    const canRead = (module) => Boolean(permissions[module]?.read || permissions[module]?.write);
    const tasks = [];
    if (canRead("products")) tasks.push(loadProducts());
    if (canRead("inventory")) tasks.push(loadInventory());
    if (canRead("suppliers")) tasks.push(loadSuppliers());
    if (canRead("sales")) tasks.push(loadOrders());
    if (canRead("listings")) tasks.push(loadListings());
    if (canRead("procurement")) tasks.push(loadSupplierQuotes());
    if (canRead("mall_prices")) tasks.push(loadMallPrices());
    if (canRead("reports") && canRead("inventory")) tasks.push(loadOverview());
    await Promise.all(tasks);
  } catch (error) {
    setConnection(false);
    showToast(error.message, true);
  }
}

function navigate(page) {
  document.querySelectorAll(".page").forEach((section) => section.classList.toggle("active", section.id === `page-${page}`));
  document.querySelectorAll(".nav-item").forEach((button) => button.classList.toggle("active", button.dataset.page === page));
  document.getElementById("page-title").textContent = titles[page] || "业务数据台";
  if (page === "scheduler") loadScheduler().catch((error) => showToast(error.message, true));
  if (page === "approvals") loadApprovals().catch((error) => showToast(error.message, true));
}

// 使用 DOM 节点和 textContent 展示任务数据，避免把数据库内容当作 HTML 执行。
function createNode(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// 将数据库中的调度字段转换成用户可读的中文计划。
function scheduleLabel(job) {
  if (job.schedule_type === "daily") return `每天 ${job.time_of_day}`;
  if (job.schedule_type === "weekly") {
    const day = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][Number(job.weekday) - 1] || "周一";
    return `每周${day} ${job.time_of_day}`;
  }
  if (job.schedule_type === "interval_days") return `每 ${job.interval_days} 天`;
  return `每 ${job.interval_minutes} 分钟`;
}

// 同步优惠与采购扫描的时间输入，只提交当前选择的周期参数。
function syncFlexibleScheduleFields(form) {
  const scheduleType = form.elements.schedule_type?.value;
  form.querySelectorAll("[data-schedule-type]").forEach((field) => {
    const visible = field.dataset.scheduleType === scheduleType;
    field.hidden = !visible;
    field.querySelector("input")?.toggleAttribute("disabled", !visible);
  });
}

// 按任务类型创建启停、排程、手动运行和下次执行信息。
function renderSchedulerJobs(jobs) {
  const container = document.getElementById("scheduler-jobs");
  container.replaceChildren();
  for (const job of jobs) {
    const card = createNode("article", "panel scheduler-job-card");
    const heading = createNode("div", "panel-heading");
    const titleBox = createNode("div");
    titleBox.append(createNode("h3", "", scheduledJobTitles[job.job_name] || job.job_name));
    titleBox.append(createNode("p", "", `计划：${scheduleLabel(job)} · ${job.enabled ? "已启用" : "已停用"}`));
    heading.append(titleBox, createNode("span", `scheduler-state ${job.enabled ? "is-enabled" : ""}`, job.enabled ? "已启用" : "已停用"));
    card.append(heading);

    const form = createNode("form", "scheduler-form");
    form.dataset.jobName = job.job_name;
    const enabledLabel = createNode("label", "scheduler-toggle");
    const enabled = document.createElement("input");
    enabled.type = "checkbox";
    enabled.name = "enabled";
    enabled.checked = Boolean(job.enabled);
    enabledLabel.append(enabled, createNode("span", "", "启用此任务"));
    form.append(enabledLabel);

    if (job.job_name === "procurement_quote_scan") {
      const approvalLabel = createNode("label", "", "采购推送策略");
      const approvalMode = document.createElement("select");
      approvalMode.name = "approval_mode";
      [
        ["auto_approve", "系统自动通过并发送"],
        ["manual_review", "等待管理员审核后发送"],
      ].forEach(([value, label]) => {
        const option = createNode("option", "", label);
        option.value = value;
        option.selected = (job.approval_mode || "auto_approve") === value;
        approvalMode.append(option);
      });
      approvalLabel.append(approvalMode);
      form.append(approvalLabel);
    }

    const flexibleSchedule = ["promotion_scan", "procurement_quote_scan"].includes(job.job_name);
    if (flexibleSchedule) {
      const scheduleLabel = createNode("label", "", "执行周期");
      const scheduleType = document.createElement("select");
      scheduleType.name = "schedule_type";
      [
        ["daily", "每天固定时间"],
        ["interval", "按分钟间隔"],
        ["interval_days", "按天间隔"],
      ].forEach(([value, label]) => {
        const option = createNode("option", "", label);
        option.value = value;
        option.selected = job.schedule_type === value;
        scheduleType.append(option);
      });
      scheduleLabel.append(scheduleType);
      form.append(scheduleLabel);

      const timeLabel = createNode("label", "", "执行时间（北京时间）");
      timeLabel.dataset.scheduleType = "daily";
      const time = document.createElement("input");
      time.type = "time";
      time.name = "time_of_day";
      time.value = job.time_of_day || "10:00";
      timeLabel.append(time);
      form.append(timeLabel);

      const minuteLabel = createNode("label", "", "扫描间隔（分钟，1–10080）");
      minuteLabel.dataset.scheduleType = "interval";
      const minutes = document.createElement("input");
      minutes.type = "number";
      minutes.name = "interval_minutes";
      minutes.min = "1";
      minutes.max = "10080";
      minutes.step = "1";
      minutes.value = String(job.interval_minutes || 60);
      minuteLabel.append(minutes);
      form.append(minuteLabel);

      const dayLabel = createNode("label", "", "扫描间隔（天，1–365）");
      dayLabel.dataset.scheduleType = "interval_days";
      const days = document.createElement("input");
      days.type = "number";
      days.name = "interval_days";
      days.min = "1";
      days.max = "365";
      days.step = "1";
      days.value = String(job.interval_days || 1);
      dayLabel.append(days);
      form.append(dayLabel);
      syncFlexibleScheduleFields(form);
      scheduleType.addEventListener("change", () => syncFlexibleScheduleFields(form));
    } else if (job.schedule_type === "daily" || job.schedule_type === "weekly") {
      const timeLabel = createNode("label", "", "执行时间（北京时间）");
      const time = document.createElement("input");
      time.type = "time";
      time.name = "time_of_day";
      time.value = job.time_of_day || "08:30";
      timeLabel.append(time);
      form.append(timeLabel);
    }
    if (job.schedule_type === "weekly") {
      const dayLabel = createNode("label", "", "执行星期");
      const day = document.createElement("select");
      day.name = "weekday";
      ["周一", "周二", "周三", "周四", "周五", "周六", "周日"].forEach((name, index) => {
        const option = createNode("option", "", name);
        option.value = String(index + 1);
        option.selected = Number(job.weekday) === index + 1;
        day.append(option);
      });
      dayLabel.append(day);
      form.append(dayLabel);
    }
    if (!flexibleSchedule && job.schedule_type === "interval") {
      const intervalLabel = createNode("label", "", "扫描间隔（分钟，5–1440）");
      const interval = document.createElement("input");
      interval.type = "number";
      interval.name = "interval_minutes";
      interval.min = "5";
      interval.max = "1440";
      interval.step = "1";
      interval.value = String(job.interval_minutes || 60);
      intervalLabel.append(interval);
      form.append(intervalLabel);
    }

    const actions = createNode("div", "scheduler-actions");
    const save = createNode("button", "button button-primary", "保存设置");
    save.type = "submit";
    const run = createNode("button", "button button-quiet", job.running ? "正在执行…" : "立即执行");
    run.type = "button";
    run.dataset.runJob = job.job_name;
    run.disabled = Boolean(job.running);
    actions.append(save, run);
    form.append(actions);
    card.append(form);
    const nextRun = job.next_run_at ? new Date(job.next_run_at).toLocaleString("zh-CN", { hour12: false }) : "未安排（任务停用）";
    card.append(createNode("p", "scheduler-next-run", `下次执行：${nextRun}`));
    container.append(card);
  }

  container.querySelectorAll(".scheduler-form").forEach((form) => form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form).entries());
    data.enabled = form.elements.enabled.checked;
    if (data.weekday) data.weekday = Number(data.weekday);
    if (data.interval_minutes) data.interval_minutes = Number(data.interval_minutes);
    if (data.interval_days) data.interval_days = Number(data.interval_days);
    try {
      await request(`/scheduler/jobs/${encodeURIComponent(form.dataset.jobName)}`, { method: "PATCH", body: JSON.stringify(data) });
      showToast("定时任务设置已保存");
      await loadScheduler();
    } catch (error) { showToast(error.message, true); }
  }));
  container.querySelectorAll("[data-run-job]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    button.textContent = "正在执行…";
    try {
      const result = await request(`/scheduler/jobs/${encodeURIComponent(button.dataset.runJob)}/run`, { method: "POST" });
      showToast(result.status === "success" ? result.summary : (result.error || result.summary), result.status === "failed");
      await loadScheduler();
    } catch (error) {
      showToast(error.message, true);
      button.disabled = false;
      button.textContent = "立即执行";
    }
  }));
}

// 展示最近任务运行状态，并允许展开查看生成的报表或扫描结果。
function renderSchedulerRuns(runs) {
  const container = document.getElementById("scheduler-runs");
  container.replaceChildren();
  if (!runs.length) {
    container.append(createNode("div", "table-empty", "暂无执行记录。可以先手动运行任务查看效果。"));
    return;
  }
  const table = document.createElement("table");
  table.className = "data-table scheduler-run-table";
  const head = document.createElement("thead");
  const header = document.createElement("tr");
  ["任务", "触发方式", "开始时间", "状态", "结果"].forEach((label) => header.append(createNode("th", "", label)));
  head.append(header);
  const body = document.createElement("tbody");
  for (const run of runs) {
    const row = document.createElement("tr");
    const values = [scheduledJobTitles[run.job_name] || run.job_name, run.trigger_source === "manual" ? "手动" : "定时", new Date(run.started_at).toLocaleString("zh-CN", { hour12: false }), ({ success: "成功", failed: "失败", skipped: "跳过", running: "执行中" })[run.status] || run.status];
    values.forEach((value) => row.append(createNode("td", "", value)));
    const detailCell = document.createElement("td");
    detailCell.append(createNode("div", "", run.error_text || run.summary || "—"));
    if (run.result_json && run.result_json !== "{}") {
      const details = document.createElement("details");
      details.className = "scheduler-result-details";
      let result = null;
      try { result = JSON.parse(run.result_json); } catch { result = null; }
      if (run.job_name === "promotion_scan" && result) {
        details.append(createNode("summary", "", "查看降价商品"));
        const content = createNode("div", "scheduler-promotion-result");
        content.append(createNode(
          "p",
          "",
          `统计区间：${result.recent_period?.start_date || "—"} 至 ${result.recent_period?.end_date || "—"}；` +
            `对比区间：${result.previous_period?.start_date || "—"} 至 ${result.previous_period?.end_date || "—"}；` +
            `可联系订阅人数：${result.subscriber_count ?? 0}。本次只扫描记录，未发送。`,
        ));
        if (result.agent_analysis) {
          const analysis = result.agent_analysis;
          const verdictLabels = { push: "建议进入促销审核", hold: "暂缓推广", skip: "无需推广" };
          const analysisBox = createNode(
            "section",
            `scheduler-agent-analysis is-${analysis.verdict || "hold"}`,
          );
          analysisBox.append(createNode(
            "strong",
            "",
            `${verdictLabels[analysis.verdict] || "Agent 分析"}：${analysis.headline || "促销候选评估"}`,
          ));
          analysisBox.append(createNode("p", "", analysis.reason || "未提供分析依据。"));
          if (analysis.selected_skus?.length) {
            analysisBox.append(createNode("p", "", `建议关注商品：${analysis.selected_skus.join("、")}`));
          }
          const confidence = Number(analysis.confidence);
          if (Number.isFinite(confidence)) {
            analysisBox.append(createNode("small", "", `分析置信度 ${(confidence * 100).toFixed(0)}%`));
          }
          analysisBox.append(createNode(
            "small",
            "",
            analysis.verdict === "push" && analysis.proposed_notice
              ? "依据本地成交单价变化；后端已按固定模板生成邮件，待管理员审核，尚未发送。"
              : "依据本地成交单价变化；本次未生成或发送推广邮件。",
          ));
          if (analysis.decision_id) {
            const recordStatusLabels = {
              pending_review: "待审核", approved: "已批准，处理中", sent: "已发送",
              failed: "发送失败", rejected: "已驳回", recorded: "已记录",
            };
            const recordStatus = recordStatusLabels[analysis.record_status] || "已记录";
            analysisBox.append(createNode("small", "", `决策记录 #${analysis.decision_id} · ${recordStatus}`));
          }
          if (analysis.proposed_notice) {
            const preview = document.createElement("details");
            preview.append(createNode("summary", "", "预览固定格式推广邮件"));
            preview.append(createNode("pre", "json-content", analysis.proposed_notice));
            analysisBox.append(preview);
          }
          content.append(analysisBox);
        } else if (result.agent_analysis_error) {
          content.append(createNode(
            "p",
            "scheduler-agent-analysis-error",
            `Agent 分析未完成：${result.agent_analysis_error}。扫描数据仍已保存。`,
          ));
        }
        const items = result.items || [];
        if (items.length) {
          const candidates = document.createElement("table");
          candidates.className = "data-table";
          const head = document.createElement("thead");
          const header = document.createElement("tr");
          ["SKU", "商品", "近 7 天均价", "前 7 天均价", "降幅"].forEach((label) => header.append(createNode("th", "", label)));
          head.append(header);
          const body = document.createElement("tbody");
          for (const item of items) {
            const candidateRow = document.createElement("tr");
            [
              item.sku,
              item.product_name,
              `¥${Number(item.current_unit_price || 0).toFixed(2)}`,
              `¥${Number(item.previous_unit_price || 0).toFixed(2)}`,
              `${Math.abs(Number(item.change_percent || 0)).toFixed(2)}%`,
            ].forEach((value) => candidateRow.append(createNode("td", "", value)));
            body.append(candidateRow);
          }
          candidates.append(head, body);
          content.append(candidates);
        } else {
          content.append(createNode("p", "", "本次没有发现符合条件的降价商品。"));
        }
        content.append(createNode("p", "", result.pricing_basis || ""));
        details.append(content);
      } else if (run.job_name === "procurement_quote_scan" && result) {
        details.append(createNode("summary", "", "查看供应商最新报价"));
        const content = createNode("div", "scheduler-procurement-result");
        content.append(createNode(
          "p",
          "",
          `扫描日期：${result.as_of_date || "—"}；最新报价 ${result.quote_count ?? 0} 条；` +
            `较上一条报价下降 ${result.price_drop_count ?? 0} 条；同口径最低价 ${result.lowest_quote_count ?? 0} 条。` +
            "Agent 会根据当前策略自动推送或等待管理员审核。",
        ));
        if (result.agent_analysis) {
          const analysis = result.agent_analysis;
          const verdictLabels = { push: "建议通知采购人员", hold: "暂缓通知", skip: "无需通知" };
          const analysisBox = createNode(
            "section",
            `scheduler-agent-analysis is-${analysis.verdict || "hold"}`,
          );
          analysisBox.append(createNode(
            "strong",
            "",
            `${verdictLabels[analysis.verdict] || "Agent 分析"}：${analysis.headline || "采购报价评估"}`,
          ));
          analysisBox.append(createNode("p", "", analysis.reason || "未提供分析依据。"));
          if (analysis.selected_skus?.length) {
            analysisBox.append(createNode("p", "", `建议关注商品：${analysis.selected_skus.join("、")}`));
          }
          const confidence = Number(analysis.confidence);
          if (Number.isFinite(confidence)) {
            analysisBox.append(createNode("small", "", `分析置信度 ${(confidence * 100).toFixed(0)}%`));
          }
          const policyDescription = analysis.approval_mode === "manual_review"
            ? "Agent 根据本次扫描证据作出判断；推送需管理员审核。"
            : analysis.approval_mode === "auto_approve"
              ? "Agent 根据本次扫描证据作出判断；推送策略为系统自动通过。"
              : analysis.decided_by === "agent"
                ? "Agent 根据本次扫描证据作出判断；本次无需推送。"
                : "无有效报价，系统按规则跳过分析。";
          analysisBox.append(createNode("small", "", policyDescription));
          if (analysis.decision_id) {
            const recordStatusLabels = {
              pending_review: "待审核", approved: "已批准，待发送", sent: "已发送",
              failed: "推送失败", rejected: "已驳回", recorded: "已记录",
            };
            const recordStatus = recordStatusLabels[analysis.record_status] || "已记录";
            analysisBox.append(createNode("small", "", `决策记录 #${analysis.decision_id} · ${recordStatus}`));
            if (analysis.record_status === "pending_review") {
              if (analysis.proposed_notice) {
                const noticePreview = document.createElement("details");
                const noticeSummary = createNode("summary", "", "预览待推送内容");
                const noticeBody = createNode("pre", "json-content", analysis.proposed_notice);
                noticePreview.append(noticeSummary, noticeBody);
                analysisBox.append(noticePreview);
              }
              const reviewActions = createNode("div", "scheduler-review-actions");
              const approve = createNode("button", "button button-primary", "批准并发送");
              approve.type = "button";
              approve.dataset.reviewDecision = String(analysis.decision_id);
              approve.dataset.reviewAction = "approve";
              const reject = createNode("button", "button button-quiet", "驳回");
              reject.type = "button";
              reject.dataset.reviewDecision = String(analysis.decision_id);
              reject.dataset.reviewAction = "reject";
              reviewActions.append(approve, reject);
              analysisBox.append(reviewActions);
            }
          }
          content.append(analysisBox);
        } else if (result.agent_analysis_error) {
          content.append(createNode(
            "p",
            "scheduler-agent-analysis-error",
            `Agent 分析未完成：${result.agent_analysis_error}。扫描数据仍已保存。`,
          ));
        }
        const items = result.items || [];
        if (items.length) {
          const quotes = document.createElement("table");
          quotes.className = "data-table";
          const head = document.createElement("thead");
          const header = document.createElement("tr");
          ["SKU", "商品", "供应商", "最新报价", "上一条报价", "变化", "同口径最低", "报价时间", "上次报价时间", "有效状态", "有效期"].forEach((label) => header.append(createNode("th", "", label)));
          head.append(header);
          const body = document.createElement("tbody");
          for (const item of items) {
            const quoteRow = document.createElement("tr");
            const changeText = item.change_percent === null || item.change_percent === undefined
              ? item.change_status
              : `${item.change_status} ${Math.abs(Number(item.change_percent)).toFixed(2)}%`;
            [
              item.product_sku,
              item.product_name,
              item.supplier_name,
              `${item.currency || "CNY"} ${item.price_amount}`,
              item.previous_price_amount ? `${item.currency || "CNY"} ${item.previous_price_amount}` : "—",
              changeText,
              item.is_lowest_in_group ? "是" : "—",
              item.observed_at,
              item.previous_observed_at || "—",
              item.is_expired ? "已过期" : item.availability === "out_of_stock" ? "缺货" : "有效",
              item.quote_valid_until || "未注明",
            ].forEach((value) => quoteRow.append(createNode("td", "", value ?? "—")));
            body.append(quoteRow);
          }
          quotes.append(head, body);
          content.append(quotes);
        } else {
          content.append(createNode("p", "", "当前没有已录入的供应商采购报价。"));
        }
        content.append(createNode("p", "", result.comparison_basis || ""));
        details.append(content);
      } else {
        details.append(createNode("summary", "", "查看生成内容"));
        const pre = document.createElement("pre");
        pre.className = "json-content";
        pre.textContent = result ? JSON.stringify(result, null, 2) : run.result_json;
        details.append(pre);
      }
      detailCell.append(details);
    }
    row.append(detailCell);
    body.append(row);
  }
  table.append(head, body);
  container.append(table);
  container.querySelectorAll("[data-review-decision]").forEach((button) => button.addEventListener("click", async () => {
    const decisionId = button.dataset.reviewDecision;
    const action = button.dataset.reviewAction;
    const siblingButtons = button.parentElement?.querySelectorAll("button") || [];
    siblingButtons.forEach((item) => { item.disabled = true; });
    try {
      const result = await request(`/decisions/${encodeURIComponent(decisionId)}/${action}`, {
        method: "POST",
        body: JSON.stringify({ note: action === "approve" ? "管理员批准采购报价提醒" : "管理员驳回采购报价提醒" }),
      });
      const status = result.decision?.status || result.status;
      showToast(action === "approve"
        ? (status === "sent" ? "采购提醒已批准并发送" : (result.error || "已批准，但推送未完成"))
        : "采购推送已驳回", action === "approve" && status !== "sent");
      await loadScheduler();
    } catch (error) {
      showToast(error.message, true);
      siblingButtons.forEach((item) => { item.disabled = false; });
    }
  }));
}

// 读取管理员专用的定时任务配置和历史记录。
async function loadScheduler() {
  const response = await request("/scheduler/status");
  renderSchedulerJobs(response.jobs);
  renderSchedulerRuns(response.recent_runs);
}

// 将决策状态翻译成页面用语，兼容历史记录未提供中文标签的情况。
function decisionStatusLabel(decision) {
  return decision.status_label || ({ pending_review: "待审核", approved: "已批准", rejected: "已驳回", sent: "已发送", failed: "处理失败", recorded: "仅记录" })[decision.status] || decision.status || "未知状态";
}

// 以可读格式显示决策时间，不因无效或空时间戳导致页面渲染失败。
function decisionTime(value) {
  if (!value) return "时间未记录";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? String(value) : parsed.toLocaleString("zh-CN", { hour12: false });
}

// 绘制单条决策卡片，报价证据和拟发送正文均使用 textContent 防止内容注入。
function renderDecisionCard(decision) {
  const card = createNode("article", `panel approval-card is-${decision.status || "unknown"}`);
  card.dataset.topic = decision.topic || "";
  const heading = createNode("div", "approval-card-heading");
  const titleBlock = createNode("div", "approval-title-block");
  const topicLabel = decision.topic === "promotion" ? "优惠推广" : decision.topic === "procurement" ? "采购报价" : "Agent 决策";
  titleBlock.append(createNode("h3", "", `${topicLabel} · ${decision.headline || "决策记录"}`));
  titleBlock.append(createNode("p", "", `#${decision.id} · ${decisionTime(decision.created_at)} · ${decision.trigger_source === "schedule" ? "定时扫描" : "手动分析"}`));
  const status = createNode("span", `approval-status status-${decision.status || "unknown"}`, decisionStatusLabel(decision));
  heading.append(titleBlock, status);
  card.append(heading);

  const summary = createNode("div", "approval-summary");
  const verdictLabels = { push: "建议推送", hold: "暂缓推送", skip: "无需推送" };
  const confidence = Number(decision.confidence);
  summary.append(createNode("span", "approval-chip", `Agent 判断：${verdictLabels[decision.verdict] || decision.verdict_label || decision.verdict || "未注明"}`));
  if (Number.isFinite(confidence)) summary.append(createNode("span", "approval-chip", `判断置信度：${Math.round(confidence * 100)}%`));
  const selectedSkus = decision.action?.selected_skus || [];
  if (selectedSkus.length) summary.append(createNode("span", "approval-chip", `涉及商品：${selectedSkus.join("、")}`));
  if (decision.topic === "promotion" && decision.action?.recipient_count != null) {
    summary.append(createNode("span", "approval-chip", `扫描时订阅人数：${decision.action.recipient_count}`));
  }
  card.append(summary);

  card.append(createNode("p", "approval-reason", decision.reason || "Agent 未提供详细判断理由。"));

  const evidenceItems = decision.evidence?.items || [];
  const selected = new Set(selectedSkus.map(String));
  const isPromotion = decision.topic === "promotion";
  const rows = evidenceItems.filter((item) => {
    const sku = String(isPromotion ? item.sku : item.product_sku);
    return !selected.size || selected.has(sku);
  });
  if (rows.length) {
    const evidenceBox = createNode("div", "approval-evidence");
    evidenceBox.append(createNode("h4", "", `${isPromotion ? "降价商品依据" : "报价依据"}（${rows.length} 条）`));
    const wrap = createNode("div", "approval-evidence-wrap");
    const table = document.createElement("table");
    table.className = "data-table approval-evidence-table";
    const head = document.createElement("thead");
    const header = document.createElement("tr");
    const labels = isPromotion
      ? ["SKU", "商品", "近 7 天成交单价均值", "前 7 天成交单价均值", "降幅"]
      : ["SKU / 商品", "供应商", "最新报价", "前次报价", "变化", "比较状态"];
    labels.forEach((label) => header.append(createNode("th", "", label)));
    head.append(header);
    const body = document.createElement("tbody");
    for (const item of rows) {
      const row = document.createElement("tr");
      if (isPromotion) {
        [
          item.sku || "—",
          item.product_name || "—",
          `¥${item.current_unit_price ?? "—"}/件`,
          `¥${item.previous_unit_price ?? "—"}/件`,
          item.change_percent == null ? "—" : `${Math.abs(Number(item.change_percent)).toFixed(2)}%`,
        ].forEach((value) => row.append(createNode("td", "", value)));
        body.append(row);
        continue;
      }
      const change = item.change_percent === null || item.change_percent === undefined
        ? (item.change_status || "未注明")
        : `${item.change_status || "变化"} ${Math.abs(Number(item.change_percent)).toFixed(2)}%`;
      [
        `${item.product_sku || "—"} · ${item.product_name || ""}`,
        item.supplier_name || "未注明",
        `${item.currency || "CNY"} ${item.price_amount ?? "—"}`,
        item.previous_price_amount == null ? "—" : `${item.currency || "CNY"} ${item.previous_price_amount}`,
        change,
        item.is_expired ? "已过期" : item.availability === "out_of_stock" ? "缺货" : item.is_lowest_in_group ? "同口径最低" : "可供比较",
      ].forEach((value) => row.append(createNode("td", "", value)));
      body.append(row);
    }
    table.append(head, body);
    wrap.append(table);
    evidenceBox.append(wrap);
    card.append(evidenceBox);
  } else {
    card.append(createNode("p", "approval-muted", "这条决策没有附带可展示的报价明细。"));
  }

  const proposedBody = decision.action?.body || decision.action?.proposed_notice;
  if (proposedBody) {
    const details = document.createElement("details");
    details.className = "approval-message-details";
    details.append(createNode("summary", "", decision.topic === "promotion" ? "预览固定格式推广邮件" : "预览待发送内容"));
    if (decision.action?.subject) {
      details.append(createNode("p", "approval-message-subject", `主题：${decision.action.subject}`));
    }
    details.append(createNode("pre", "approval-message-preview", proposedBody));
    card.append(details);
  }

  if (decision.action?.delivery) {
    const deliveries = Object.entries(decision.action.delivery).map(([channel, result]) => {
      const label = channel === "wechat_bot" ? "企业微信" : channel === "email" ? "邮件" : channel;
      return `${label}：成功 ${result.sent || 0}，失败 ${result.failed || 0}`;
    });
    if (deliveries.length) card.append(createNode("p", "approval-muted", `发送结果 · ${deliveries.join("；")}`));
  }
  if (decision.review_note) card.append(createNode("p", "approval-muted", `审核说明：${decision.review_note}`));

  if (decision.status === "pending_review" && decision.verdict === "push") {
    const actions = createNode("div", "approval-actions");
    const hasPromotionContent = Boolean(decision.action?.subject && decision.action?.body);
    if (isPromotion && !hasPromotionContent) {
      card.append(createNode("p", "approval-muted", "这条旧优惠记录没有保存推广邮件内容，不能批准发送；请重新运行优惠扫描生成待审核邮件。"));
    }
    if (!isPromotion || hasPromotionContent) {
    const approve = createNode("button", "button button-primary", isPromotion ? "批准并发送推广邮件" : "批准并发送");
    approve.type = "button";
    approve.dataset.approvalId = String(decision.id);
    approve.dataset.approvalAction = "approve";
    actions.append(approve);
    }
    const reject = createNode("button", "button button-quiet approval-reject", "驳回");
    reject.type = "button";
    reject.dataset.approvalId = String(decision.id);
    reject.dataset.approvalAction = "reject";
    actions.append(reject);
    card.append(actions);
  }
  return card;
}

// 按当前筛选条件读取采购决策，并在卡片上处理批准或驳回动作。
async function loadApprovals() {
  const container = document.getElementById("approval-list");
  container.replaceChildren(createNode("div", "panel table-empty", "正在读取审核记录…"));
  const status = document.getElementById("approval-status").value;
  const topic = document.getElementById("approval-topic").value;
  const query = new URLSearchParams({ limit: "100" });
  if (topic !== "all") query.set("topic", topic);
  if (status !== "all") query.set("status", status);
  const response = await request(`/decisions?${query.toString()}`);
  container.replaceChildren();
  if (!response.items?.length) {
    container.append(createNode("div", "panel approval-empty", status === "pending_review" ? "当前没有符合条件的待审核决策。" : "没有符合筛选条件的决策记录。"));
    return;
  }
  const summary = createNode("div", "approval-count", `共 ${response.total} 条记录 · 当前显示 ${response.items.length} 条`);
  container.append(summary, ...response.items.map(renderDecisionCard));
  container.querySelectorAll("[data-approval-id]").forEach((button) => button.addEventListener("click", async () => {
    const id = button.dataset.approvalId;
    const action = button.dataset.approvalAction;
      const isPromotion = button.closest(".approval-card")?.dataset.topic === "promotion";
    const cardButtons = button.closest(".approval-card")?.querySelectorAll("button") || [];
    cardButtons.forEach((item) => { item.disabled = true; });
    try {
      const result = await request(`/decisions/${encodeURIComponent(id)}/${action}`, {
        method: "POST",
        body: JSON.stringify({ note: action === "approve" ? "管理员在决策审核页面批准" : "管理员在决策审核页面驳回" }),
      });
      const finalStatus = result.decision?.status || result.status;
      if (action === "approve" && finalStatus !== "sent") {
        showToast(result.error || "已批准，但至少有一个推送渠道未完成发送", true);
      } else {
        showToast(action === "approve"
          ? (isPromotion ? "优惠推广邮件已发送" : "采购提醒已发送")
          : (isPromotion ? "优惠推广已驳回" : "采购提醒已驳回"));
      }
      await loadApprovals();
    } catch (error) {
      showToast(error.message, true);
      cardButtons.forEach((item) => { item.disabled = false; });
    }
  }));
}

function bindForm(formId, submitter) {
  document.getElementById(formId).addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    try {
      await submitter(form);
      showToast("保存成功");
      form.reset();
      if (formId === "movement-form") syncMovementFormFields();
      if (formId === "order-form") form.elements.order_time.value = localDateTimeValue();
      await loadAll();
    } catch (error) {
      showToast(error.message, true);
    }
  });
}

document.querySelectorAll(".nav-item").forEach((button) => button.addEventListener("click", () => navigate(button.dataset.page)));
// 保留用户上次展开的导航分组状态，方便侧边栏较长时收起暂不用的内容。
document.querySelectorAll("[data-nav-group]").forEach((group, index) => {
  const toggle = group.querySelector(".nav-group-toggle");
  const items = group.querySelector(".nav-group-items");
  const storageKey = `supply-nav-group-${index}`;
  const savedState = localStorage.getItem(storageKey);
  if (savedState === "collapsed") {
    items.hidden = true;
    toggle.setAttribute("aria-expanded", "false");
  }
  toggle.addEventListener("click", () => {
    const expanded = toggle.getAttribute("aria-expanded") !== "true";
    toggle.setAttribute("aria-expanded", String(expanded));
    items.hidden = !expanded;
    localStorage.setItem(storageKey, expanded ? "expanded" : "collapsed");
  });
});
document.querySelectorAll("[data-go]").forEach((button) => button.addEventListener("click", () => navigate(button.dataset.go)));
document.getElementById("refresh-button").addEventListener("click", loadAll);
document.getElementById("scheduler-refresh").addEventListener("click", () => loadScheduler().catch((error) => showToast(error.message, true)));
document.getElementById("approval-refresh").addEventListener("click", () => loadApprovals().catch((error) => showToast(error.message, true)));
document.getElementById("approval-status").addEventListener("change", () => loadApprovals().catch((error) => showToast(error.message, true)));
document.getElementById("approval-topic").addEventListener("change", () => loadApprovals().catch((error) => showToast(error.message, true)));
document.getElementById("mall-supplier").addEventListener("change", updateMallListingOptions);
document.getElementById("mall-product").addEventListener("change", updateMallListingOptions);
document.getElementById("movement-form").elements.movement_type.addEventListener("change", syncMovementFormFields);
syncMovementFormFields();
document.getElementById("report-load").addEventListener("click", async () => {
  try { await loadReport(); } catch (error) { showToast(error.message, true); }
});
document.getElementById("copy-report").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText(document.getElementById("report-content").textContent); showToast("日报文本已复制"); }
  catch { showToast("复制失败，请手动选择日报文本", true); }
});
document.getElementById("report-image-generate").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const status = document.getElementById("report-image-status");
  const image = document.getElementById("report-image-preview");
  const empty = document.getElementById("report-image-empty");
  const download = document.getElementById("report-image-download");
  const reportDate = document.getElementById("report-date").value;
  button.disabled = true;
  status.textContent = "正在生成日报图片…";
  try {
    const response = await fetch(`/reports/daily/image?report_date=${encodeURIComponent(reportDate)}&_=${Date.now()}`);
    if (!response.ok) {
      const contentType = response.headers.get("content-type") || "";
      const errorBody = contentType.includes("application/json") ? await response.json() : await response.text();
      throw new Error(`${response.status}: ${errorBody.detail || errorBody || response.statusText}`);
    }
    const imageBlob = await response.blob();
    if (reportImageUrl) URL.revokeObjectURL(reportImageUrl);
    reportImageUrl = URL.createObjectURL(imageBlob);
    image.src = reportImageUrl;
    image.hidden = false;
    empty.hidden = true;
    download.href = reportImageUrl;
    download.download = `供货业务日报-${reportDate}.png`;
    download.hidden = false;
    status.textContent = `图片已生成 · ${(imageBlob.size / 1024).toFixed(0)} KB`;
    showToast("日报图片已生成");
  } catch (error) {
    status.textContent = "生成失败";
    showToast(error.message, true);
  } finally {
    button.disabled = false;
  }
});
document.getElementById("weekly-report-image-generate").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const status = document.getElementById("weekly-report-image-status");
  const image = document.getElementById("weekly-report-image-preview");
  const empty = document.getElementById("weekly-report-image-empty");
  const download = document.getElementById("weekly-report-image-download");
  const startDate = document.getElementById("weekly-start-date").value;
  const endDate = document.getElementById("weekly-end-date").value;
  if (Boolean(startDate) !== Boolean(endDate)) {
    showToast("周报开始日期和结束日期需要同时填写", true);
    return;
  }
  const query = new URLSearchParams();
  if (startDate && endDate) {
    query.set("start_date", startDate);
    query.set("end_date", endDate);
  }
  query.set("_", Date.now().toString());
  button.disabled = true;
  status.textContent = "正在生成周报图片…";
  try {
    const response = await fetch(`/reports/weekly/image?${query.toString()}`);
    if (!response.ok) {
      const contentType = response.headers.get("content-type") || "";
      const errorBody = contentType.includes("application/json") ? await response.json() : await response.text();
      throw new Error(`${response.status}: ${errorBody.detail || errorBody || response.statusText}`);
    }
    const imageBlob = await response.blob();
    if (weeklyReportImageUrl) URL.revokeObjectURL(weeklyReportImageUrl);
    weeklyReportImageUrl = URL.createObjectURL(imageBlob);
    image.src = weeklyReportImageUrl;
    image.hidden = false;
    empty.hidden = true;
    download.href = weeklyReportImageUrl;
    download.download = `供货业务周报-${startDate || "上一完整周"}-${endDate || ""}.png`;
    download.hidden = false;
    status.textContent = `图片已生成 · ${(imageBlob.size / 1024).toFixed(0)} KB`;
    showToast("周报图片已生成");
  } catch (error) {
    status.textContent = "生成失败";
    showToast(error.message, true);
  } finally {
    button.disabled = false;
  }
});
document.getElementById("inventory-alert-image-generate").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const status = document.getElementById("inventory-alert-image-status");
  const image = document.getElementById("inventory-alert-image-preview");
  const empty = document.getElementById("inventory-alert-image-empty");
  const download = document.getElementById("inventory-alert-image-download");
  button.disabled = true;
  status.textContent = "正在生成低库存预警图片…";
  try {
    const response = await fetch(`/reports/inventory-alerts/image?_=${Date.now()}`);
    if (!response.ok) {
      const contentType = response.headers.get("content-type") || "";
      const errorBody = contentType.includes("application/json") ? await response.json() : await response.text();
      throw new Error(`${response.status}: ${errorBody.detail || errorBody || response.statusText}`);
    }
    const imageBlob = await response.blob();
    if (inventoryAlertImageUrl) URL.revokeObjectURL(inventoryAlertImageUrl);
    inventoryAlertImageUrl = URL.createObjectURL(imageBlob);
    image.src = inventoryAlertImageUrl;
    image.hidden = false;
    empty.hidden = true;
    download.href = inventoryAlertImageUrl;
    download.download = `低库存预警-${new Date().toLocaleDateString("sv-SE")}.png`;
    download.hidden = false;
    status.textContent = `图片已生成 · ${(imageBlob.size / 1024).toFixed(0)} KB · 当前库存快照`;
    showToast("低库存预警图片已生成");
  } catch (error) {
    status.textContent = "生成失败";
    showToast(error.message, true);
  } finally {
    button.disabled = false;
  }
});
document.getElementById("procurement-alert-image-generate").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const status = document.getElementById("procurement-alert-image-status");
  const image = document.getElementById("procurement-alert-image-preview");
  const empty = document.getElementById("procurement-alert-image-empty");
  const download = document.getElementById("procurement-alert-image-download");
  button.disabled = true;
  status.textContent = "正在生成最近一次采购报价提醒图片…";
  try {
    const response = await fetch("/reports/procurement-alerts/image?_=" + Date.now());
    if (!response.ok) {
      const contentType = response.headers.get("content-type") || "";
      const errorBody = contentType.includes("application/json") ? await response.json() : await response.text();
      throw new Error(response.status + ": " + (errorBody.detail || errorBody || response.statusText));
    }
    const imageBlob = await response.blob();
    if (procurementAlertImageUrl) URL.revokeObjectURL(procurementAlertImageUrl);
    procurementAlertImageUrl = URL.createObjectURL(imageBlob);
    image.src = procurementAlertImageUrl;
    image.hidden = false;
    empty.hidden = true;
    download.href = procurementAlertImageUrl;
    download.download = "采购报价提醒.png";
    download.hidden = false;
    status.textContent = "图片已生成 · " + (imageBlob.size / 1024).toFixed(0) + " KB · 最近一次建议推送";
    showToast("采购报价提醒图片已生成");
  } catch (error) {
    status.textContent = "生成失败";
    showToast(error.message, true);
  } finally {
    button.disabled = false;
  }
});

bindForm("product-form", async (form) => {
  const data = Object.fromEntries(new FormData(form).entries());
  for (const field of ["brand", "manufacturer_part_number", "ddr_generation", "module_type", "form_factor"]) data[field] = data[field] || null;
  for (const field of ["capacity_gb", "speed_mts", "module_count"]) data[field] = optionalNumber(form, field);
  for (const field of ["ecc", "registered"]) data[field] = data[field] === "" ? null : data[field] === "true";
  await request("/products", { method: "POST", body: JSON.stringify(data) });
});

bindForm("platform-merchant-form", async (form) => {
  await request("/suppliers", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(form).entries())) });
});

bindForm("supplier-form", async (form) => {
  await request("/suppliers", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(form).entries())) });
});

bindForm("listing-form", async (form) => {
  const data = Object.fromEntries(new FormData(form).entries());
  data.supplier_id = Number(data.supplier_id);
  data.product_sku = data.product_sku || null;
  data.platform_product_id = data.platform_product_id || null;
  data.specification_text = data.specification_text || null;
  await request("/platform-listings", { method: "POST", body: JSON.stringify(data) });
});

bindForm("quote-form", async (form) => {
  const data = Object.fromEntries(new FormData(form).entries());
  data.supplier_id = Number(data.supplier_id);
  for (const field of ["shipping_amount", "tax_amount"]) data[field] = data[field] || null;
  for (const field of ["minimum_order_quantity", "available_quantity", "lead_time_days"]) data[field] = data[field] === "" ? null : Number(data[field]);
  for (const field of ["shipping_included", "tax_included"]) data[field] = data[field] === "" ? null : data[field] === "true";
  for (const field of ["price_basis", "quote_valid_until", "source_reference"]) data[field] = data[field] || null;
  await request("/supplier-quotes", { method: "POST", body: JSON.stringify(data) });
});

bindForm("mall-price-form", async (form) => {
  const data = Object.fromEntries(new FormData(form).entries());
  data.supplier_id = Number(data.supplier_id);
  data.platform_listing_id = data.platform_listing_id ? Number(data.platform_listing_id) : null;
  for (const field of ["list_price_amount", "shipping_amount", "tax_amount"]) data[field] = data[field] || null;
  data.available_quantity = data.available_quantity === "" ? null : Number(data.available_quantity);
  data.promotion_details = data.promotion_details || null;
  data.source_reference = data.source_reference || null;
  await request("/mall-price-history", { method: "POST", body: JSON.stringify(data) });
});

bindForm("movement-form", async (form) => {
  const data = Object.fromEntries(new FormData(form).entries());
  if (data.movement_type === "adjustment") {
    data.counted_on_hand = Number(data.counted_on_hand);
    delete data.quantity;
  } else {
    data.quantity = Number(data.quantity);
    delete data.counted_on_hand;
  }
  data.reference = data.reference || null;
  data.note = data.note || null;
  await request("/inventory/movements", { method: "POST", body: JSON.stringify(data) });
});

bindForm("safety-stock-form", async (form) => {
  const data = Object.fromEntries(new FormData(form).entries());
  const { sku, warehouse_code, safety_stock } = data;
  await request(
    `/inventory/${encodeURIComponent(sku)}/${encodeURIComponent(warehouse_code)}/safety-stock`,
    { method: "PATCH", body: JSON.stringify({ safety_stock: Number(safety_stock) }) },
  );
});

bindForm("order-form", async (form) => {
  const data = Object.fromEntries(new FormData(form).entries());
  data.order_time = data.order_time;
  data.currency = "CNY";
  data.refunded_amount = "0.00";
  data.memo = "前端测试数据";
  data.items = [{
    sku: data.sku, warehouse_code: data.warehouse_code || null,
    quantity: Number(data.quantity), returned_quantity: 0,
    unit_price: data.unit_price, discount_amount: data.discount_amount || "0.00",
  }];
  delete data.sku;
  delete data.quantity;
  delete data.unit_price;
  delete data.discount_amount;
  delete data.warehouse_code;
  await request("/sales/orders", { method: "POST", body: JSON.stringify(data) });
});

document.getElementById("report-date").value = localDateValue();
const weeklyToday = new Date();
const daysSinceMonday = (weeklyToday.getDay() + 6) % 7;
const previousWeekMonday = new Date(weeklyToday);
previousWeekMonday.setDate(weeklyToday.getDate() - daysSinceMonday - 7);
const previousWeekSunday = new Date(previousWeekMonday);
previousWeekSunday.setDate(previousWeekMonday.getDate() + 6);
const inputDate = (value) => `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(value.getDate()).padStart(2, "0")}`;
document.getElementById("weekly-start-date").value = inputDate(previousWeekMonday);
document.getElementById("weekly-end-date").value = inputDate(previousWeekSunday);
document.getElementById("order-form").elements.order_time.value = localDateTimeValue();
window.supplyAuthReady?.then((user) => {
  if (!user) return;
  const firstVisible = [...document.querySelectorAll(".nav-item[data-page]")].find((button) => !button.hidden);
  if (firstVisible && document.querySelector(".nav-item.active")?.hidden) navigate(firstVisible.dataset.page);
  return loadAll();
});
