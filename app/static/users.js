/* 用户管理页面通过受保护的用户 API 维护档案，不直接访问数据库。 */
const roleLabels = { admin: "管理员", internal: "普通用户", external: "外部用户" };
const permissionModules = {
  products: "商品档案", inventory: "库存与流水", sales: "销售订单与汇总",
  suppliers: "供应商档案", listings: "平台商品页面", procurement: "采购报价",
  mall_prices: "商城零售价格", reports: "经营日报", email: "邮件发送",
};
const rolePermissions = {
  internal: Object.fromEntries(Object.keys(permissionModules).map((key) => [key, { read: key !== "email", write: false }])),
  external: Object.fromEntries(Object.keys(permissionModules).map((key) => [key, { read: ["products", "mall_prices"].includes(key), write: false }])),
  admin: Object.fromEntries(Object.keys(permissionModules).map((key) => [key, { read: true, write: true }])),
};
const subscriptionChannels = { wechat_bot: "企业微信 Bot", email: "邮箱" };
const subscriptionTypes = {
  daily_report: "日报", weekly_report: "周报", low_stock_alert: "低库存提醒",
  procurement_alert: "采购报价提醒", promotion_alert: "优惠信息",
};
const notice = document.getElementById("notice");
let noticeTimer;

function showNotice(message, isError = false) {
  notice.textContent = message;
  notice.className = `toast show${isError ? " error" : ""}`;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice.className = "toast"; }, 3500);
}

async function request(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.body) headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...options, headers });
  const body = response.status === 204 ? null : await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body?.detail || `请求失败（${response.status}）`);
  return body;
}

function makeCell(row, value) {
  const cell = row.insertCell();
  cell.textContent = value || "—";
  return cell;
}

async function loadUsers() {
  try {
    const result = await request("/users");
    document.getElementById("user-count").textContent = `共 ${result.total} 个账号`;
    const container = document.getElementById("users-table");
    container.replaceChildren();
    if (!result.items.length) {
      container.textContent = "还没有用户，请先创建账号档案。";
      return;
    }
    const table = document.createElement("table");
    const head = table.createTHead().insertRow();
    ["账号 / 名称", "角色", "权限设置", "企业微信 ID", "Bot 访问", "邮箱", "状态", "操作"].forEach((title) => {
      const th = document.createElement("th"); th.textContent = title; head.append(th);
    });
    const body = table.createTBody();
    result.items.forEach((user) => {
      const row = body.insertRow();
      const identity = row.insertCell();
      const account = document.createElement("strong"); account.textContent = user.username;
      const display = document.createElement("small"); display.textContent = user.display_name;
      display.style.cssText = "display:block;color:#7a8497;margin-top:4px";
      identity.append(account, display);
      const role = row.insertCell();
      const tag = document.createElement("span");
      tag.className = `role-tag${user.role === "external" ? " role-external" : ""}`;
      tag.textContent = roleLabels[user.role] || user.role; role.append(tag);
      makeCell(row, user.role === "admin" ? "管理员全权限" : user.permissions_customized ? "单独配置" : "继承角色默认");
      makeCell(row, user.wechat_user_id);
      makeCell(row, user.wechat_bot_enabled ? "已允许" : "未允许");
      makeCell(row, user.email);
      const state = row.insertCell(); state.textContent = user.is_active ? "启用" : "已停用";
      if (!user.is_active) state.className = "inactive";
      const actionCell = row.insertCell();
      const actions = document.createElement("div"); actions.className = "user-actions";
      const edit = document.createElement("button"); edit.className = "button button-quiet button-small";
      edit.textContent = "编辑"; edit.addEventListener("click", () => editUser(user));
      const password = document.createElement("button"); password.className = "button button-quiet button-small";
      password.textContent = "重置密码"; password.addEventListener("click", () => resetUserPassword(user));
      const toggle = document.createElement("button"); toggle.className = "button button-quiet button-small";
      toggle.textContent = user.is_active ? "停用" : "启用";
      toggle.addEventListener("click", () => toggleUser(user));
      actions.append(edit, password, toggle);
      actionCell.append(actions);
    });
    container.append(table);
  } catch (error) {
    document.getElementById("user-count").textContent = "无法读取用户档案";
    showNotice(error.message, true);
  }
}

let editingUser = null;

async function editUser(user) {
  let subscriptions;
  try {
    subscriptions = (await request(`/users/${encodeURIComponent(user.user_id)}/subscriptions`)).items;
  } catch (error) {
    showNotice(error.message, true);
    return;
  }
  editingUser = user;
  const form = document.getElementById("edit-form");
  form.elements.display_name.value = user.display_name || "";
  form.elements.role.value = user.role;
  form.elements.wechat_user_id.value = user.wechat_user_id || "";
  form.elements.wechat_bot_enabled.checked = Boolean(user.wechat_bot_enabled);
  form.elements.email.value = user.email || "";
  form.elements.notes.value = user.notes || "";
  renderSubscriptionFields(subscriptions);
  document.getElementById("inherit-permissions").checked = !user.permissions_customized || user.role === "admin";
  renderPermissionFields(user.permissions, user.role === "admin");
  updatePermissionControls();
  document.getElementById("edit-account").textContent = `账号：${user.username}`;
  document.getElementById("edit-dialog").showModal();
  form.elements.display_name.focus();
}

// 以“渠道 × 信息类型”展示订阅开关，保存时写入独立订阅表。
function renderSubscriptionFields(subscriptions) {
  const enabled = new Set(
    subscriptions.filter((item) => item.is_enabled)
      .map((item) => `${item.channel}:${item.notification_type}`),
  );
  const grid = document.getElementById("subscription-grid");
  grid.replaceChildren();
  for (const [channel, channelLabel] of Object.entries(subscriptionChannels)) {
    for (const [notificationType, typeLabel] of Object.entries(subscriptionTypes)) {
      const label = document.createElement("label");
      label.className = "subscription-check";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.dataset.channel = channel;
      checkbox.dataset.notificationType = notificationType;
      checkbox.checked = enabled.has(`${channel}:${notificationType}`);
      const text = document.createElement("span");
      text.textContent = `${channelLabel} · ${typeLabel}`;
      label.append(checkbox, text);
      grid.append(label);
    }
  }
}

function readSubscriptionFields() {
  return [...document.querySelectorAll("#subscription-grid input")].map((checkbox) => ({
    channel: checkbox.dataset.channel,
    notification_type: checkbox.dataset.notificationType,
    is_enabled: checkbox.checked,
  }));
}

async function saveUserEdit(event) {
  event.preventDefault();
  if (!editingUser) return;
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  const inheritPermissions = document.getElementById("inherit-permissions").checked;
  data.permissions = inheritPermissions ? null : readPermissionFields();
  data.wechat_bot_enabled = form.elements.wechat_bot_enabled.checked;
  for (const field of ["email", "wechat_user_id", "notes"]) data[field] = data[field].trim() || null;
  try {
    await request(`/users/${encodeURIComponent(editingUser.user_id)}`, {
      method: "PATCH", body: JSON.stringify(data),
    });
    await request(`/users/${encodeURIComponent(editingUser.user_id)}/subscriptions`, {
      method: "PUT", body: JSON.stringify({ items: readSubscriptionFields() }),
    });
    document.getElementById("edit-dialog").close();
    editingUser = null;
    showNotice("用户资料和通知订阅已更新"); await loadUsers();
  } catch (error) { showNotice(error.message, true); }
}

function renderPermissionFields(currentPermissions, isAdmin) {
  const grid = document.getElementById("permission-grid");
  grid.replaceChildren();
  for (const [module, title] of Object.entries(permissionModules)) {
    const row = document.createElement("div");
    row.className = "permission-row";
    row.dataset.module = module;
    const name = document.createElement("span"); name.textContent = title; row.append(name);
    for (const [action, label] of [["read", "读取"], ["write", "写入"]]) {
      const wrapper = document.createElement("label"); wrapper.className = "permission-check";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox"; checkbox.dataset.action = action;
      checkbox.checked = Boolean((currentPermissions || {})[module]?.[action]);
      checkbox.disabled = isAdmin;
      checkbox.addEventListener("change", () => {
        if (action === "write" && checkbox.checked) row.querySelector('[data-action="read"]').checked = true;
        if (action === "read" && !checkbox.checked) row.querySelector('[data-action="write"]').checked = false;
      });
      const text = document.createElement("span"); text.textContent = label;
      wrapper.append(checkbox, text); row.append(wrapper);
    }
    grid.append(row);
  }
  document.getElementById("permission-note").textContent = isAdmin
    ? "管理员账号始终拥有全部业务模块的读取和写入权限，不能单独收窄。"
    : "写入权限自动包含读取权限；取消继承后，未勾选的模块将无法访问。";
}

function updatePermissionControls() {
  const inherited = document.getElementById("inherit-permissions").checked;
  const role = document.querySelector('#edit-form select[name="role"]').value;
  const isAdmin = role === "admin";
  document.querySelectorAll(".permission-row").forEach((row) => {
    row.classList.toggle("is-disabled", inherited || isAdmin);
    row.querySelectorAll("input").forEach((input) => {
      input.disabled = inherited || isAdmin;
      if (inherited) input.checked = Boolean(rolePermissions[role]?.[row.dataset.module]?.[input.dataset.action]);
      if (isAdmin) input.checked = true;
    });
  });
  document.getElementById("inherit-permissions").disabled = isAdmin;
  document.getElementById("permission-note").textContent = isAdmin
    ? "管理员账号始终拥有全部业务模块的读取和写入权限，不能单独收窄。"
    : inherited
      ? "当前继承角色默认权限；关闭此选项后，可逐模块配置读取和写入权限。"
      : "写入权限自动包含读取权限；未勾选的模块将无法访问。";
}

function readPermissionFields() {
  const permissions = {};
  document.querySelectorAll(".permission-row").forEach((row) => {
    permissions[row.dataset.module] = {
      read: row.querySelector('[data-action="read"]').checked,
      write: row.querySelector('[data-action="write"]').checked,
    };
  });
  return permissions;
}

async function resetUserPassword(user) {
  const password = prompt(`为 ${user.username} 设置新密码（至少 8 位）`);
  if (password === null) return;
  try {
    await request(`/users/${encodeURIComponent(user.user_id)}/password`, {
      method: "PUT", body: JSON.stringify({ password }),
    });
    showNotice("密码已重置");
  } catch (error) { showNotice(error.message, true); }
}

async function toggleUser(user) {
  const isActive = !user.is_active;
  if (!confirm(`${isActive ? "启用" : "停用"}账号 ${user.username}？`)) return;
  try {
    await request(`/users/${encodeURIComponent(user.user_id)}`, {
      method: "PATCH", body: JSON.stringify({ is_active: isActive }),
    });
    showNotice(`账号已${isActive ? "启用" : "停用"}`); await loadUsers();
  } catch (error) { showNotice(error.message, true); }
}

document.getElementById("refresh-users").addEventListener("click", loadUsers);
document.getElementById("edit-form").addEventListener("submit", saveUserEdit);
document.getElementById("close-edit").addEventListener("click", () => document.getElementById("edit-dialog").close());
document.getElementById("cancel-edit").addEventListener("click", () => document.getElementById("edit-dialog").close());
document.getElementById("edit-dialog").addEventListener("close", () => { editingUser = null; });
document.getElementById("inherit-permissions").addEventListener("change", updatePermissionControls);
document.querySelector('#edit-form select[name="role"]').addEventListener("change", () => {
  const role = document.querySelector('#edit-form select[name="role"]').value;
  if (role === "admin") document.getElementById("inherit-permissions").checked = true;
  updatePermissionControls();
});
document.getElementById("create-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  data.wechat_bot_enabled = form.elements.wechat_bot_enabled.checked;
  for (const field of ["email", "wechat_user_id", "notes"]) data[field] = data[field] || null;
  try {
    await request("/users", { method: "POST", body: JSON.stringify(data) });
    form.reset(); showNotice("用户已创建"); await loadUsers();
  } catch (error) { showNotice(error.message, true); }
});
loadUsers();
