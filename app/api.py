"""供货业务 API 应用入口：负责生命周期、静态页面与路由装配。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.routes.agent import router as agent_router
from app.routes.auth import COOKIE_NAME, router as auth_router
from app.routes.catalog import router as catalog_router
from app.routes.decisions import router as decisions_router
from app.routes.forecast import router as forecast_router
from app.routes.market import router as market_router
from app.routes.potential_contacts import router as potential_contacts_router
from app.routes.reports import router as reports_router
from app.routes.sales import router as sales_router
from app.routes.scheduler import router as scheduler_router
from app.routes.users import personal_router as personal_subscriptions_router
from app.routes.users import profile_router as user_profile_router
from app.routes.users import router as users_router
from app.storage.database import initialize_database
from app.integrations import wechat_bot
from app.services import scheduler as scheduler_service
from app.services.authentication import get_user_for_token


@asynccontextmanager
async def lifespan(_: FastAPI):
    """初始化数据库，启动定时任务及可选的企业微信 Bot 长连接。"""
    initialize_database()
    scheduler_service.start()
    try:
        await wechat_bot.start()
        yield
    finally:
        scheduler_service.shutdown()
        await wechat_bot.stop()


app = FastAPI(
    title="供货业务数据 API",
    description="查询商品、库存和供应商；管理员可维护商品和提交库存业务流水。",
    version="0.1.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def authenticate_requests(request: Request, call_next):
    """除登录、健康检查和静态资源外，所有页面/API 都要求有效登录。"""
    path = request.url.path
    public_paths = {
        "/health", "/login", "/auth/status", "/auth/login",
        "/auth/bootstrap", "/auth/logout",
    }
    static_asset = path.startswith("/ui/") and path.lower().endswith(
        (".css", ".js", ".map", ".woff", ".woff2", ".ttf", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".ico")
    )
    is_business_ui_page = path == "/ui" or path.startswith("/ui/") and not static_asset
    if path not in public_paths and not static_asset:
        user = get_user_for_token(request.cookies.get(COOKIE_NAME))
        if user is None:
            if request.method in {"GET", "HEAD"} and path not in {"/docs", "/redoc", "/openapi.json"}:
                next_url = quote(path + (f"?{request.url.query}" if request.url.query else ""), safe="")
                return RedirectResponse(url=f"/login?next={next_url}", status_code=303)
            return JSONResponse(status_code=401, content={"detail": "请先登录"})
        request.state.user = user
        # 外部用户不能打开业务台中的任何页面；页面使用的静态脚本和样式仍可加载。
        if user.get("role") == "external" and is_business_ui_page:
            return HTMLResponse(
                status_code=403,
                headers={"Cache-Control": "no-store"},
                content=(
                    "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                    "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                    "<title>无权访问</title><style>"
                    "*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;"
                    "place-items:center;background:#f4f6fa;color:#263248;font:16px/1.7 sans-serif}"
                    ".card{width:min(440px,calc(100% - 32px));padding:34px;border:1px solid #e4e8f0;"
                    "border-radius:16px;background:#fff;box-shadow:0 12px 40px #17203312;text-align:center}"
                    ".code{font-size:42px;font-weight:700;color:#315fc8}.card p{color:#69758a}"
                    "a{display:inline-block;margin-top:12px;padding:9px 16px;border-radius:8px;"
                    "background:#315fc8;color:#fff;text-decoration:none}"
                    "</style><main class='card'><div class='code'>403</div>"
                    "<h1>无权访问业务数据台</h1><p>当前账号没有访问内部业务工作台的权限。"
                    "你仍可在 Agent 中查询获准查看的商品和商城零售价格。</p>"
                    "<a href='/agent'>前往 Agent</a></main></html>"
                ),
            )
        if path in {"/user-management", "/potential-contact-management"} or path.startswith(("/users", "/potential-contacts")):
            if user.get("role") != "admin":
                return JSONResponse(status_code=403, content={"detail": "此页面仅限管理员使用"})
    response = await call_next(request)
    if is_business_ui_page:
        # 避免浏览器复用旧版业务台 HTML，绕过最新的服务端权限判断。
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response
app.mount(
    "/ui",
    StaticFiles(directory=Path(__file__).resolve().parent / "static", html=True),
    name="ui",
)


@app.get("/health")
def health() -> dict[str, str]:
    """返回服务健康状态。"""
    return {"status": "ok"}


@app.get("/login", include_in_schema=False)
def login_page() -> FileResponse:
    """打开登录和首次管理员初始化页面。"""
    return FileResponse(Path(__file__).resolve().parent / "static" / "login.html")


@app.get("/agent", include_in_schema=False)
def agent_page() -> FileResponse:
    """打开独立的 Agent 对话页面。"""
    return FileResponse(
        Path(__file__).resolve().parent / "static" / "agent.html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/user-management", include_in_schema=False)
def users_page() -> FileResponse:
    """打开用户档案管理页面。"""
    return FileResponse(
        Path(__file__).resolve().parent / "static" / "users.html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/potential-contact-management", include_in_schema=False)
def potential_contacts_page() -> FileResponse:
    """打开管理员维护潜在客户与邮件订阅的页面。"""
    return FileResponse(
        Path(__file__).resolve().parent / "static" / "potential-contacts.html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/notification-subscriptions", include_in_schema=False)
def notification_subscriptions_page() -> FileResponse:
    """打开当前登录用户的个人通知订阅设置。"""
    return FileResponse(
        Path(__file__).resolve().parent / "static" / "subscriptions.html",
        headers={"Cache-Control": "no-store"},
    )


app.include_router(agent_router)
app.include_router(auth_router)
app.include_router(catalog_router)
app.include_router(decisions_router)
app.include_router(forecast_router)
app.include_router(market_router)
app.include_router(potential_contacts_router)
app.include_router(sales_router)
app.include_router(reports_router)
app.include_router(scheduler_router)
app.include_router(users_router)
app.include_router(personal_subscriptions_router)
app.include_router(user_profile_router)
