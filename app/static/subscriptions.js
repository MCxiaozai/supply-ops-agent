/* 个人订阅页只访问当前登录用户的订阅接口，不接受前端传入其他用户 ID。 */
const notificationTypes = {
  daily_report: ["经营日报", "每日经营汇总"],
  weekly_report: ["经营周报", "每周经营汇总"],
  low_stock_alert: ["低库存提醒", "库存达到关注或告急条件时提醒"],
  procurement_alert: ["采购报价提醒", "供应商采购报价出现值得关注的变化时提醒内部采购人员"],
  promotion_alert: ["优惠信息", "发现可关注的优惠信息时提醒"],
};

async function subscriptionRequest(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.body) headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...options, headers, credentials: "same-origin" });
  const body = response.status === 204 ? null : await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body?.detail || `请求失败（${response.status}）`);
  return body;
}

function renderChannel(channel, containerId, subscriptions, permissions, role) {
  const container = document.getElementById(containerId);
  const enabled = new Set(subscriptions
    .filter((item) => item.channel === channel && item.is_enabled)
    .map((item) => item.notification_type));
  container.replaceChildren();
  for (const [type, [title, description]] of Object.entries(notificationTypes)) {
    if (role === "external" && type !== "promotion_alert") continue;
    if (type === "procurement_alert" && !permissions?.procurement?.read && !permissions?.procurement?.write) continue;
    const label = document.createElement("label");
    label.className = "subscription-option";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.dataset.channel = channel;
    checkbox.dataset.notificationType = type;
    checkbox.checked = enabled.has(type);
    const text = document.createElement("span");
    const heading = document.createElement("strong");
    heading.textContent = title;
    const detail = document.createElement("small");
    detail.textContent = description;
    text.append(heading, detail);
    label.append(checkbox, text);
    container.append(label);
  }
}

function renderProfile(user) {
  document.getElementById("profile-username").value = user.username || "";
  document.getElementById("profile-display-name").value = user.display_name || "";
  document.getElementById("profile-email").value = user.email || "";
  document.getElementById("profile-wechat-id").value = user.wechat_user_id || "";
}

function updatePersonalEmailStatus(user) {
  const bindButton = document.getElementById("bind-email-button");
  const bindStatus = document.getElementById("personal-email-status");
  const canBindEmail = Boolean(user.permissions?.email?.write);
  bindButton.disabled = !canBindEmail || !user.email;
  bindButton.textContent = user.personal_email_bound ? "重新绑定邮箱" : "绑定邮箱";
  if (!canBindEmail) {
    bindStatus.textContent = "当前账号没有个人邮箱绑定权限。";
  } else if (!user.email) {
    bindStatus.textContent = "请先在个人资料中填写邮箱。";
  } else if (user.personal_email_bound) {
    bindStatus.textContent = `已绑定 ${user.email}；Agent 后续发信会复用登录状态。`;
  } else {
    bindStatus.textContent = `待绑定邮箱：${user.email}。绑定时会打开可见浏览器，请登录此邮箱。`;
  }
  document.getElementById("email-hint").textContent = user.email
    ? `将发送至 ${user.email}。`
    : "当前账号尚未设置邮箱；填写邮箱后即可用于投递。";
}

async function loadSubscriptions() {
  const notice = document.getElementById("subscription-notice");
  const saveButton = document.getElementById("save-subscriptions");
  saveButton.disabled = true;
  try {
    const user = await window.supplyAuthReady;
    if (!user) return;
    renderProfile(user);
    if (user.role === "external") {
      document.querySelector(".subscription-top p").textContent = "外部用户仅可订阅优惠信息；内部经营报表和采购提醒不对外开放。";
    }
    const { items } = await subscriptionRequest("/subscriptions/me");
    renderChannel("wechat_bot", "wechat-options", items, user.permissions, user.role);
    renderChannel("email", "email-options", items, user.permissions, user.role);
    document.getElementById("wechat-hint").textContent = user.wechat_bot_enabled && user.wechat_user_id
      ? `将发送至已绑定的企业微信账号（${user.wechat_user_id}）。`
      : "当前账号尚未获准使用 Bot 或未绑定企业微信 ID；保存的订阅会保留，配置完成后即可用于投递。";
    updatePersonalEmailStatus(user);
    notice.textContent = "订阅设置已加载。实际推送功能接入后，将按这些选择发送。";
  } catch (error) {
    notice.textContent = error.message;
    notice.style.color = "#c33f49";
  } finally {
    saveButton.disabled = false;
  }
}

document.getElementById("profile-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = document.getElementById("save-profile");
  const notice = document.getElementById("profile-notice");
  const current = await window.supplyAuthReady;
  if (!current) return;
  button.disabled = true;
  notice.style.color = "";
  try {
    const { user } = await subscriptionRequest("/profile/me", {
      method: "PATCH",
      body: JSON.stringify({
        display_name: document.getElementById("profile-display-name").value,
        email: document.getElementById("profile-email").value || null,
        wechat_user_id: document.getElementById("profile-wechat-id").value || null,
      }),
    });
    Object.assign(current, user);
    window.supplyUser = current;
    renderProfile(current);
    updatePersonalEmailStatus(current);
    document.getElementById("wechat-hint").textContent = current.wechat_bot_enabled && current.wechat_user_id
      ? `将发送至已绑定的企业微信账号（${current.wechat_user_id}）。`
      : "当前账号尚未获准使用 Bot 或未绑定企业微信 ID；保存的订阅会保留，配置完成后即可用于投递。";
    const authName = document.querySelector(".auth-identity strong");
    if (authName) authName.textContent = current.display_name || current.username;
    notice.textContent = user.email_binding_reset
      ? "个人资料已保存。邮箱已变更，请重新绑定邮箱登录状态。"
      : "个人资料已保存。";
  } catch (error) {
    notice.textContent = error.message;
    notice.style.color = "#c33f49";
  } finally {
    button.disabled = false;
  }
});

document.getElementById("bind-email-button").addEventListener("click", async () => {
  const button = document.getElementById("bind-email-button");
  const status = document.getElementById("personal-email-status");
  const notice = document.getElementById("subscription-notice");
  button.disabled = true;
  button.textContent = "正在打开邮箱登录…";
  status.textContent = "请在弹出的邮箱浏览器中完成登录；系统不会保存你输入的密码。";
  notice.style.color = "";
  try {
    const result = await subscriptionRequest("/subscriptions/me/email-binding", { method: "POST" });
    status.textContent = result.message || "个人邮箱已绑定，后续发信会复用登录状态。";
    button.textContent = "重新绑定邮箱";
    notice.textContent = "邮箱绑定成功。密码未写入用户资料或数据库。";
  } catch (error) {
    status.textContent = "邮箱绑定尚未完成。可检查登录状态后重试。";
    notice.textContent = error.message;
    notice.style.color = "#c33f49";
    button.textContent = "重新尝试绑定";
  } finally {
    const user = await window.supplyAuthReady;
    button.disabled = !user?.permissions?.email?.write || !user?.email;
  }
});

document.getElementById("save-subscriptions").addEventListener("click", async () => {
  const button = document.getElementById("save-subscriptions");
  const notice = document.getElementById("subscription-notice");
  const items = [...document.querySelectorAll(".subscription-option input")].map((checkbox) => ({
    channel: checkbox.dataset.channel,
    notification_type: checkbox.dataset.notificationType,
    is_enabled: checkbox.checked,
  }));
  button.disabled = true;
  notice.style.color = "";
  try {
    await subscriptionRequest("/subscriptions/me", {
      method: "PUT",
      body: JSON.stringify({ items }),
    });
    notice.textContent = "订阅设置已保存。实际推送功能接入后，将按这些选择发送。";
  } catch (error) {
    notice.textContent = error.message;
    notice.style.color = "#c33f49";
  } finally {
    button.disabled = false;
  }
});

loadSubscriptions();
