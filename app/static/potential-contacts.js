/* 潜在客户页面只通过受保护的管理 API 读写档案与邮件订阅。 */
const subscriptionTypes = {
  promotion_alert: "优惠信息",
  newsletter: "新闻通讯",
  product_update: "商品更新",
};

const notice = document.getElementById("contacts-notice");
const dialog = document.getElementById("contact-dialog");
const form = document.getElementById("contact-form");
let editingContact = null;
let noticeTimer;

function showNotice(message, isError = false) {
  notice.textContent = message;
  notice.classList.toggle("error", isError);
  clearTimeout(noticeTimer);
  if (message) noticeTimer = setTimeout(() => { notice.textContent = ""; }, 4200);
}

async function request(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.body) headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...options, headers, credentials: "same-origin" });
  const body = response.status === 204 ? null : await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body?.detail || `请求失败（${response.status}）`);
  return body;
}

function renderSubscriptionOptions(subscriptions = []) {
  const enabled = new Set(subscriptions.filter((item) => item.is_enabled).map((item) => item.notification_type));
  const container = document.getElementById("subscription-options");
  container.replaceChildren();
  for (const [type, title] of Object.entries(subscriptionTypes)) {
    const label = document.createElement("label");
    label.className = "subscription-choice";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.name = "subscription_type";
    checkbox.value = type;
    checkbox.checked = enabled.has(type);
    const text = document.createElement("span");
    text.textContent = title;
    label.append(checkbox, text);
    container.append(label);
  }
  updateActiveControls();
}

function updateActiveControls() {
  const active = form.elements.is_active.checked;
  document.querySelectorAll('#subscription-options input[name="subscription_type"]').forEach((checkbox) => {
    if (!active) checkbox.checked = false;
    checkbox.disabled = !active;
  });
}

function readSubscriptions() {
  const consentSource = form.elements.consent_source.value.trim() || null;
  return [...document.querySelectorAll('#subscription-options input[name="subscription_type"]')].map((checkbox) => ({
    notification_type: checkbox.value,
    is_enabled: checkbox.checked && form.elements.is_active.checked,
    consent_source: checkbox.checked ? consentSource : null,
  }));
}

function openCreateDialog() {
  editingContact = null;
  form.reset();
  form.elements.is_active.checked = true;
  form.elements.is_active.disabled = true;
  form.elements.email.required = false;
  document.getElementById("dialog-title").textContent = "新增潜在客户";
  document.getElementById("save-contact").textContent = "保存联系人";
  form.elements.consent_source.value = "";
  renderSubscriptionOptions();
  dialog.showModal();
  form.elements.display_name.focus();
}

function openEditDialog(contact) {
  editingContact = contact;
  form.reset();
  form.elements.display_name.value = contact.display_name || "";
  form.elements.company.value = contact.company || "";
  form.elements.email.value = contact.email || "";
  form.elements.phone.value = contact.phone || "";
  form.elements.wechat_id.value = contact.wechat_id || "";
  form.elements.source.value = contact.source || "";
  form.elements.notes.value = contact.notes || "";
  form.elements.is_active.disabled = false;
  form.elements.is_active.checked = Boolean(contact.is_active);
  form.elements.consent_source.value = contact.subscriptions.find((item) => item.consent_source)?.consent_source || "";
  document.getElementById("dialog-title").textContent = "编辑潜在客户";
  document.getElementById("save-contact").textContent = "保存修改";
  renderSubscriptionOptions(contact.subscriptions);
  dialog.showModal();
  form.elements.display_name.focus();
}

function appendTextCell(row, text, className = "") {
  const cell = row.insertCell();
  cell.textContent = text || "—";
  if (className) cell.className = className;
  return cell;
}

function renderContacts(items) {
  const container = document.getElementById("contacts-table");
  container.replaceChildren();
  if (!items.length) {
    const empty = document.createElement("div");
    empty.className = "contacts-empty";
    empty.textContent = "没有找到潜在客户。可以新增联系人，或调整搜索条件。";
    container.append(empty);
    return;
  }

  const table = document.createElement("table");
  table.className = "contacts-table";
  const header = table.createTHead().insertRow();
  ["联系人", "邮箱", "电话 / 微信", "邮件订阅", "状态", "操作"].forEach((title) => {
    const cell = document.createElement("th");
    cell.textContent = title;
    header.append(cell);
  });
  const body = table.createTBody();
  for (const contact of items) {
    const row = body.insertRow();
    const identityCell = row.insertCell();
    identityCell.className = "contact-name";
    const name = document.createElement("strong");
    name.textContent = contact.display_name;
    const company = document.createElement("small");
    company.textContent = contact.company || (contact.source ? `来源：${contact.source}` : "潜在客户");
    identityCell.append(name, company);
    appendTextCell(row, contact.email, "email-value");
    appendTextCell(row, [contact.phone, contact.wechat_id ? `微信 ${contact.wechat_id}` : ""].filter(Boolean).join(" · "));

    const subscriptionCell = row.insertCell();
    const enabled = (contact.subscriptions || []).filter((item) => item.is_enabled);
    if (enabled.length) {
      const tags = document.createElement("div");
      tags.className = "subscription-tags";
      enabled.forEach((item) => {
        const tag = document.createElement("span");
        tag.className = "subscription-tag";
        tag.textContent = subscriptionTypes[item.notification_type] || item.notification_type;
        tags.append(tag);
      });
      subscriptionCell.append(tags);
    } else {
      subscriptionCell.textContent = "未订阅";
      subscriptionCell.className = "email-value";
    }

    const stateCell = row.insertCell();
    const stateTag = document.createElement("span");
    stateTag.className = `state-tag${contact.is_active ? "" : " inactive"}`;
    stateTag.textContent = contact.is_active ? "启用" : "已停用";
    stateCell.append(stateTag);

    const actionCell = row.insertCell();
    const actions = document.createElement("div");
    actions.className = "contact-actions";
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "button button-quiet button-small";
    edit.textContent = "编辑";
    edit.addEventListener("click", () => openEditDialog(contact));
    actions.append(edit);
    if (contact.is_active) {
      const deactivate = document.createElement("button");
      deactivate.type = "button";
      deactivate.className = "button button-quiet button-small";
      deactivate.textContent = "停用";
      deactivate.addEventListener("click", () => deactivateContact(contact));
      actions.append(deactivate);
    }
    actionCell.append(actions);
  }
  container.append(table);
}

async function loadContacts() {
  const count = document.getElementById("contacts-count");
  const container = document.getElementById("contacts-table");
  count.textContent = "正在读取…";
  const query = document.getElementById("search-query").value.trim();
  const state = document.getElementById("search-state").value;
  const params = new URLSearchParams({ limit: "500" });
  if (query) params.set("query", query);
  if (state === "all") params.set("include_inactive", "true");
  else params.set("is_active", state);
  try {
    const result = await request(`/potential-contacts?${params.toString()}`);
    count.textContent = `当前显示 ${result.total} 位联系人`;
    renderContacts(result.items || []);
  } catch (error) {
    count.textContent = "无法读取潜在客户档案";
    container.innerHTML = "";
    const message = document.createElement("div");
    message.className = "contacts-empty";
    message.textContent = error.message;
    container.append(message);
    showNotice(error.message, true);
  }
}

async function saveContact(event) {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(form).entries());
  delete data.subscription_type;
  delete data.consent_source;
  data.is_active = form.elements.is_active.checked;
  if (!editingContact) delete data.is_active;
  data.subscriptions = readSubscriptions();
  for (const field of ["company", "email", "phone", "wechat_id", "source", "notes"]) {
    data[field] = data[field].trim() || null;
  }
  if (data.subscriptions.some((item) => item.is_enabled) && !data.email) {
    showNotice("启用邮件订阅前请填写邮箱地址。", true);
    form.elements.email.focus();
    return;
  }

  const button = document.getElementById("save-contact");
  button.disabled = true;
  try {
    await request(editingContact
      ? `/potential-contacts/${encodeURIComponent(editingContact.contact_id)}`
      : "/potential-contacts", {
        method: editingContact ? "PATCH" : "POST",
        body: JSON.stringify(data),
      });
    dialog.close();
    showNotice(editingContact ? "联系人资料已更新。" : "潜在客户已添加。");
    await loadContacts();
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function deactivateContact(contact) {
  if (!window.confirm(`停用「${contact.display_name}」？停用后会自动关闭其邮件订阅。`)) return;
  try {
    await request(`/potential-contacts/${encodeURIComponent(contact.contact_id)}`, { method: "DELETE" });
    showNotice("联系人已停用，邮件订阅已关闭。");
    await loadContacts();
  } catch (error) {
    showNotice(error.message, true);
  }
}

document.getElementById("contacts-search").addEventListener("submit", (event) => {
  event.preventDefault();
  loadContacts();
});
document.getElementById("refresh-contacts").addEventListener("click", loadContacts);
document.getElementById("add-contact").addEventListener("click", openCreateDialog);
document.getElementById("close-dialog").addEventListener("click", () => dialog.close());
document.getElementById("cancel-dialog").addEventListener("click", () => dialog.close());
document.getElementById("contact-form").addEventListener("submit", saveContact);
document.getElementById("contact-form").elements.is_active.addEventListener("change", updateActiveControls);
dialog.addEventListener("close", () => { editingContact = null; });

loadContacts();
