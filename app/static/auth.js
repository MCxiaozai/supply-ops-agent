/* 展示当前登录用户，并提供统一退出入口。 */
window.supplyAuthReady = (async () => {
  const response = await fetch("/auth/me", { credentials: "same-origin" });
  if (!response.ok) {
    const next = encodeURIComponent(location.pathname + location.search);
    location.replace(`/login?next=${next}`);
    return null;
  }
  const { user } = await response.json();
  window.supplyUser = user;
  const permissions = user.permissions || {};
  const can = (module, action = "read") => Boolean(permissions[module]?.[action] || (action === "read" && permissions[module]?.write));
  if (location.pathname.startsWith("/ui/")) {
    const pageModules = { products: "products", inventory: "inventory", merchants: "suppliers", suppliers: "suppliers", listings: "listings", quotes: "procurement", "mall-prices": "mall_prices", orders: "sales", report: "reports" };
    document.querySelectorAll(".nav-item[data-page]").forEach((item) => {
      const module = pageModules[item.dataset.page];
      if (module && !can(module)) item.hidden = true;
      if (item.dataset.page === "overview" && !(can("reports") && can("inventory"))) item.hidden = true;
    });
    document.querySelectorAll(".page[id^='page-']").forEach((section) => {
      const page = section.id.slice(5), module = pageModules[page];
      if (module && !can(module)) section.hidden = true;
      if (page === "overview" && !(can("reports") && can("inventory"))) section.hidden = true;
    });
    const forms = { "product-form": "products", "movement-form": "inventory", "platform-merchant-form": "suppliers", "supplier-form": "suppliers", "listing-form": "listings", "quote-form": "procurement", "mall-price-form": "mall_prices", "order-form": "sales" };
    for (const [id, module] of Object.entries(forms)) {
      const form = document.getElementById(id);
      if (form && !can(module, "write")) form.hidden = true;
    }
    const userManagementLink = document.querySelector('a[href="/user-management"]');
    if (userManagementLink && user.role !== "admin") userManagementLink.hidden = true;
    const potentialContactsLink = document.querySelector('a[href="/potential-contact-management"]');
    if (potentialContactsLink && user.role !== "admin") potentialContactsLink.hidden = true;
    const schedulerNav = document.querySelector('.nav-item[data-page="scheduler"]');
    const schedulerPage = document.getElementById("page-scheduler");
    const approvalsNav = document.querySelector('.nav-item[data-page="approvals"]');
    const approvalsPage = document.getElementById("page-approvals");
    if (user.role === "admin") {
      schedulerNav.hidden = false;
      approvalsNav.hidden = false;
    }
    else {
      schedulerNav.hidden = true;
      schedulerPage.hidden = true;
      approvalsNav.hidden = true;
      approvalsPage.hidden = true;
    }
    document.querySelectorAll("[data-nav-group]").forEach((group) => {
      const visibleItems = [...group.querySelectorAll(".nav-item")].some((item) => !item.hidden);
      group.hidden = !visibleItems;
    });
    const visiblePages = [...document.querySelectorAll(".nav-item[data-page]")].filter((item) => !item.hidden);
    if (visiblePages.length === 0) {
      const emptyPage = document.getElementById("page-no-permissions");
      emptyPage.hidden = false;
      emptyPage.classList.add("active");
    }
  }
  const style = document.createElement("style");
  style.textContent = "[hidden]{display:none!important}.auth-actions{flex:none}.auth-user{display:flex;align-items:center;gap:8px;color:var(--muted,#778294);font:11px -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;white-space:nowrap}.auth-identity{display:flex;align-items:center;gap:8px}.auth-avatar{display:grid;place-items:center;width:30px;height:30px;flex:none;border:1px solid var(--line,#e0e5ed);border-radius:50%;background:var(--brand-soft,#eff4ff);color:var(--brand,#3159d4);font-size:12px;font-weight:650}.auth-identity-text{display:grid;gap:2px}.auth-user strong{color:var(--text,#344057);font-weight:600}.auth-user small{color:var(--muted,#929aaa);font-size:9px}.auth-menu-wrap{position:relative}.auth-menu-trigger{display:grid;place-items:center;width:30px;height:30px;padding:0;border:1px solid transparent;border-radius:8px;background:transparent;color:var(--muted,#778294);font-family:inherit;font-size:17px;font-weight:700;line-height:1;letter-spacing:1px;cursor:pointer;transition:background .14s ease,border-color .14s ease,color .14s ease}.auth-menu-trigger:hover,.auth-menu-trigger[aria-expanded=true],.auth-menu-trigger:focus-visible{border-color:var(--line,#e0e5ed);background:var(--brand-soft,#eff4ff);color:var(--brand,#3159d4);outline:none}.auth-menu{position:absolute;top:calc(100% + 7px);right:0;z-index:50;display:grid;gap:2px;min-width:148px;padding:5px;border:1px solid var(--line,#e0e5ed);border-radius:10px;background:var(--card,#fff);color:var(--text,#344057);box-shadow:0 10px 28px #17203324}.auth-menu-item{width:100%;padding:8px 10px;border:0;border-radius:7px;background:transparent;color:inherit;font:inherit;text-align:left;cursor:pointer}.auth-menu-item:hover,.auth-menu-item:focus-visible{background:var(--brand-soft,#eff4ff);color:var(--brand,#3159d4);outline:none}@media(max-width:540px){.auth-user{gap:5px}.auth-avatar{width:27px;height:27px}.auth-menu-trigger{width:27px;height:27px}.auth-user small{display:none}}";
  document.head.append(style);
  const slot = document.querySelector("#auth-actions") || document.querySelector(".top-actions") || document.querySelector(".topbar");
  if (!slot) return user;
  const box = document.createElement("div"); box.className = "auth-user";
  const name = document.createElement("strong"); name.textContent = user.display_name || user.username;
  const roleLabels = { admin: "管理员", internal: "普通用户", external: "外部用户" };
  const role = document.createElement("small"); role.textContent = roleLabels[user.role] || "已登录";
  const identity = document.createElement("span"); identity.className = "auth-identity";
  const avatar = document.createElement("span"); avatar.className = "auth-avatar";
  avatar.setAttribute("aria-hidden", "true");
  avatar.textContent = [...(user.display_name || user.username || "用")][0];
  const identityText = document.createElement("span"); identityText.className = "auth-identity-text";
  identityText.append(name, role);
  identity.append(avatar, identityText);

  const menuWrap = document.createElement("div"); menuWrap.className = "auth-menu-wrap";
  const menuId = "auth-user-menu";
  const menuTrigger = document.createElement("button");
  menuTrigger.className = "auth-menu-trigger";
  menuTrigger.type = "button";
  menuTrigger.textContent = "···";
  menuTrigger.setAttribute("aria-label", "账号菜单");
  menuTrigger.setAttribute("aria-haspopup", "menu");
  menuTrigger.setAttribute("aria-expanded", "false");
  menuTrigger.setAttribute("aria-controls", menuId);
  const menu = document.createElement("div");
  menu.className = "auth-menu";
  menu.id = menuId;
  menu.setAttribute("role", "menu");
  menu.hidden = true;
  const profile = document.createElement("button");
  profile.className = "auth-menu-item";
  profile.type = "button";
  profile.setAttribute("role", "menuitem");
  profile.textContent = "个人设置";
  profile.addEventListener("click", () => { location.href = "/notification-subscriptions"; });
  const logout = document.createElement("button");
  logout.className = "auth-menu-item";
  logout.type = "button";
  logout.setAttribute("role", "menuitem");
  logout.textContent = "退出登录";
  logout.addEventListener("click", async () => {
    await fetch("/auth/logout", { method: "POST", credentials: "same-origin" });
    location.replace("/login");
  });
  menu.append(profile, logout);
  menuTrigger.addEventListener("click", (event) => {
    event.stopPropagation();
    menu.hidden = !menu.hidden;
    menuTrigger.setAttribute("aria-expanded", String(!menu.hidden));
  });
  document.addEventListener("click", (event) => {
    if (!menuWrap.contains(event.target)) {
      menu.hidden = true;
      menuTrigger.setAttribute("aria-expanded", "false");
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !menu.hidden) {
      menu.hidden = true;
      menuTrigger.setAttribute("aria-expanded", "false");
      menuTrigger.focus();
    }
  });
  menuWrap.append(menuTrigger, menu);
  box.append(identity, menuWrap); slot.append(box);
  return user;
})();

