/* 登录页负责账号登录和首次创建管理员，不在浏览器保存登录令牌。 */
const loginForm = document.getElementById("login-form");
const setupForm = document.getElementById("setup-form");
const nextPath = new URLSearchParams(location.search).get("next");

function destination() {
  return nextPath && nextPath.startsWith("/") && !nextPath.startsWith("//") ? nextPath : "/ui/";
}

async function send(path, payload, token = "") {
  const headers = { "Content-Type": "application/json" };
  if (token) headers["X-Admin-Token"] = token;
  const response = await fetch(path, {
    method: "POST", headers, body: JSON.stringify(payload), credentials: "same-origin",
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `请求失败（${response.status}）`);
  return body;
}

async function initializePage() {
  try {
    const response = await fetch("/auth/status");
    const data = await response.json();
    if (data.setup_required) {
      loginForm.hidden = true;
      setupForm.hidden = false;
      document.getElementById("heading").textContent = "初始化管理员账号";
      document.getElementById("description").textContent = "创建系统中的首个管理员账号后，即可登录使用。";
    }
  } catch {
    document.getElementById("login-error").textContent = "无法连接服务，请确认后端已启动。";
  }
}

loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = document.getElementById("login-error"); error.textContent = "";
  try {
    await send("/auth/login", {
      username: document.getElementById("username").value,
      password: document.getElementById("password").value,
    });
    location.replace(destination());
  } catch (reason) { error.textContent = reason.message; }
});

setupForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = document.getElementById("setup-error"); error.textContent = "";
  const username = document.getElementById("setup-username").value;
  const password = document.getElementById("setup-password").value;
  try {
    await send("/auth/bootstrap", {
      username,
      password,
      display_name: document.getElementById("setup-name").value,
    }, document.getElementById("admin-token").value);
    await send("/auth/login", { username, password });
    location.replace(destination());
  } catch (reason) { error.textContent = reason.message; }
});

initializePage();
