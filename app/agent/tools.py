"""Agent 工具注册表、权限映射及业务 API 执行器。"""

from __future__ import annotations

import copy
import json
import os
import re
from typing import Any
from urllib.parse import quote

import httpx
from app.permissions import has_permission


# 每项工具在此统一声明模型描述、参数、默认值与业务 API 路由。
TOOL_REGISTRY: dict[str, dict[str, Any]] = {
    "search_products": {
        "description": "按 SKU、名称或厂商型号查询商品档案。",
        "method": "GET",
        "path": "/products",
        "parameters": {
            "keyword": {"type": "string", "description": "搜索关键词"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "最多返回条数"},
        },
        "defaults": {"limit": 20},
    },
    "get_inventory": {
        "description": "查询库存，可按 SKU/名称、仓库或低库存阈值筛选。",
        "method": "GET",
        "path": "/inventory",
        "parameters": {
            "keyword": {"type": "string", "description": "商品 SKU、名称或厂商型号"},
            "warehouse_code": {"type": "string", "description": "仓库编码"},
            "low_stock_below": {"type": "integer", "minimum": 0, "description": "可用库存阈值"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "最多返回条数"},
        },
        "defaults": {"limit": 50},
    },
    "get_low_stock": {
        "description": "查询库存告急和预警：可用库存 ≤ 各仓位警戒线为告急，高于警戒线且 ≤ 1.5 倍警戒线为预警；仅当用户明确指定统一阈值时才传 threshold。",
        "method": "GET",
        "path": "/inventory/low-stock",
        "parameters": {
            "threshold": {"type": "integer", "minimum": 0, "description": "低库存阈值"},
        },
        "defaults": {},
    },
    "get_daily_report": {
        "description": "获取指定日期的销售、库存、低库存、热销商品、库存消耗预测，以及按当日热销型号计算的次日商城中位价预测（含最新价格、预计波动比例和拟合度）。价格预测以日报生成时可查到的报价为基准，属于线性估算；日期格式 YYYY-MM-DD。单独生成日报时，优先直接展示接口返回的日报正文，不要重新组织或改写表格。",
        "method": "GET",
        "path": "/reports/daily",
        "parameters": {
            "report_date": {"type": "string", "description": "日报日期，格式 YYYY-MM-DD"},
            "low_stock_threshold": {"type": "integer", "minimum": 0, "description": "可选统一覆盖各仓位警戒线"},
        },
        "defaults": {},
    },
    "get_weekly_report": {
        "description": "生成固定格式的周报，包含销售汇总、逐日销售、热销商品排行，以及本周热销型号过去 7 天商城最低价和中位价、未来 7 天中位价预测与折线图。价格曲线以周报生成当天为 0 点（-1 昨天，+1 明天）。开始和结束日期须同时提供，格式 YYYY-MM-DD；省略时统计上一完整自然周。单独生成周报时，直接展示接口返回的 markdown 正文和图表，不要重新组织或改写统计口径。",
        "method": "GET",
        "path": "/reports/weekly",
        "parameters": {
            "start_date": {"type": "string", "description": "周报开始日期 YYYY-MM-DD；需与结束日期同时提供"},
            "end_date": {"type": "string", "description": "周报结束日期 YYYY-MM-DD；需与开始日期同时提供"},
        },
        "defaults": {},
    },
    "get_inventory_forecast": {
        "description": "按商品和仓库估算库存还能销售多少天、预计见底日期，并逐日返回未来可用库存及预计达到/低于警戒线的日期。使用近 N 个完整自然日内已发货订单的仓库分配数量，结合对应仓库的可用库存和警戒线估算；未记录仓库的历史销售会标记数据不完整，不得自行分摊。用户问库存还能撑几天、未来每天库存、何时低于警戒线、何时见底、是否可能缺货或哪些商品需要补货时优先调用。",
        "method": "GET",
        "path": "/forecast/inventory",
        "parameters": {
            "days": {"type": "integer", "minimum": 7, "maximum": 90, "description": "近期销量统计天数，默认 30"},
            "horizon": {"type": "integer", "minimum": 1, "maximum": 60, "description": "风险观察天数，默认 14"},
            "sku": {"type": "string", "description": "商品 SKU；省略时查询全部商品"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "description": "最多返回条数"},
            "only_risky": {"type": "boolean", "description": "是否只返回缺货、告急或观察项"},
        },
        "defaults": {"days": 30, "horizon": 14, "limit": 10, "only_risky": False},
    },
    "get_market_price_forecast": {
        "description": "查询商城价格走势。提供 SKU 时直接分析该型号近 7 天最低价和商家报价中位数，并用最多 21 天的每日中位价外推未来 7 天；每家商家每天只计一条最新报价。提供 as_of_date 可指定截止日期，省略则取今天。未提供 SKU 时按销售统计区间选择销量件数最多的型号，日期省略则取上一完整自然周。结果是商城标价估算，不含运费和税费。用户已说出 SKU 时必须传 sku，不要自行从销量中选择型号，也不要读取大量原始价格快照自行计算。",
        "method": "GET",
        "path": "/forecast/weekly-top-seller-market-price",
        "parameters": {
            "sku": {"type": "string", "description": "要直接查询的商品 SKU；提供后不读取销售数据"},
            "as_of_date": {"type": "string", "description": "指定 SKU 模式下的截止日期 YYYY-MM-DD；省略时取今天"},
            "start_date": {"type": "string", "description": "销量统计开始日期 YYYY-MM-DD；需与结束日期同时提供"},
            "end_date": {"type": "string", "description": "销量统计结束日期 YYYY-MM-DD；需与开始日期同时提供"},
        },
        "defaults": {},
    },
    "get_sales_summary": {
        "description": "汇总日期范围内销售额、订单数、销量和热销商品。",
        "method": "GET",
        "path": "/sales/summary",
        "parameters": {
            "start_date": {"type": "string", "description": "开始日期 YYYY-MM-DD"},
            "end_date": {"type": "string", "description": "结束日期 YYYY-MM-DD"},
        },
        "required": ["start_date", "end_date"],
    },
    "get_promotion_candidates": {
        "description": "筛选可用于潜在客户推广的自有商品。只基于本地销售订单折后单价，返回近 7 天成交单价低于前 7 天的商品和单价变化；不返回销量、销售额、订单数、商城商家或竞品信息。推广邮件前必须调用，只能推广此工具返回的商品。",
        "method": "GET",
        "path": "/sales/promotion-candidates",
        "parameters": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "最多返回的降价商品数"},
        },
        "defaults": {"limit": 10},
    },
    "get_sales_orders": {
        "description": "按日期和状态查询销售订单。",
        "method": "GET",
        "path": "/sales/orders",
        "parameters": {
            "start_date": {"type": "string", "description": "订单开始日期 YYYY-MM-DD"},
            "end_date": {"type": "string", "description": "订单结束日期 YYYY-MM-DD"},
            "status": {
                "type": "string",
                "enum": ["pending", "paid", "shipped", "completed", "partially_refunded", "refunded", "cancelled"],
                "description": "订单状态",
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "最多返回条数"},
        },
        "defaults": {"limit": 20},
    },
    "get_market_price_summary": {
        "description": "比较一个商品在已记录平台页面上的最新可售零售价。",
        "method": "GET",
        "path": "/price-history/market-summary/{product_sku}",
        "parameters": {
            "product_sku": {"type": "string", "description": "商品 SKU"},
        },
        "required": ["product_sku"],
    },
    "get_price_history": {
        "description": "兼容查询商品、商家或平台页面的价格历史，可按类型筛选。",
        "method": "GET",
        "path": "/price-history",
        "parameters": {
            "product_sku": {"type": "string", "description": "商品 SKU"},
            "supplier_id": {"type": "integer", "minimum": 1, "description": "商家 ID"},
            "platform_listing_id": {"type": "integer", "minimum": 1, "description": "平台商品页面 ID"},
            "quote_type": {"type": "string", "enum": ["retail", "procurement"], "description": "零售价或采购报价"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "最多返回条数"},
        },
        "defaults": {"limit": 20},
    },
    "get_supplier_quotes": {
        "description": "查询供应商采购报价历史，不包含商城零售价。",
        "method": "GET",
        "path": "/supplier-quotes",
        "parameters": {
            "product_sku": {"type": "string", "description": "商品 SKU"},
            "supplier_id": {"type": "integer", "minimum": 1, "description": "供应商 ID"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "最多返回条数"},
        },
        "defaults": {"limit": 20},
    },
    "get_supplier_quote_changes": {
        "description": "跨所有商品一次汇总当前有效、有货且可比口径一致的供应商采购报价降价记录，返回供应商、当前价、前次价、降幅和是否同组最低价。用户询问‘哪些采购报价降幅大’、‘最近哪些供应商降价’、‘采购价异动’时优先调用此工具，不要逐个 SKU 查询价格历史或重复调用多个单品报价工具。min_drop_percent 是降幅百分比绝对值门槛，例如 5 表示至少降价 5%；未明确门槛时传 0，返回所有降价记录。用户指定 SKU 时可传 product_sku。",
        "method": "GET",
        "path": "/supplier-quotes/changes",
        "parameters": {
            "min_drop_percent": {"type": "number", "minimum": 0, "maximum": 100, "description": "最低降幅百分比；例如 5 表示至少降价 5%"},
            "product_sku": {"type": "string", "description": "可选商品 SKU；省略时扫描全部商品"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "最多返回的降价记录数"},
        },
        "defaults": {"min_drop_percent": 0, "limit": 50},
    },
    "compare_supplier_quotes": {
        "description": "比较指定商品每家供应商最新的采购报价；只在币种、价格基础、含税和含运费口径一致时标记最低价，并返回固定结构结果。",
        "method": "GET",
        "path": "/supplier-quotes/compare/{product_sku}",
        "parameters": {
            "product_sku": {"type": "string", "description": "统一商品 SKU"},
        },
        "required": ["product_sku"],
    },
    "get_mall_price_history": {
        "description": "查询商城商品页面零售价格历史，不包含供应商采购报价。",
        "method": "GET",
        "path": "/mall-price-history",
        "parameters": {
            "product_sku": {"type": "string", "description": "商品 SKU"},
            "supplier_id": {"type": "integer", "minimum": 1, "description": "商家 ID"},
            "platform_listing_id": {"type": "integer", "minimum": 1, "description": "商城页面 ID"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "最多返回条数"},
        },
        "defaults": {"limit": 20},
    },
    "lookup_email_recipients": {
        "description": "按姓名或公司查找系统用户、潜在客户的收件邮箱，并返回潜客的订阅状态；当用户说‘给我发’、‘发到我的邮箱’时，使用 scope=self 查询当前登录用户档案中的邮箱；不要猜测或编造邮箱。",
        "method": "GET",
        "path": "/email-recipients",
        "parameters": {
            "query": {"type": "string", "description": "用户或潜在客户的姓名、公司名称；查询本人时填‘我’"},
            "scope": {"type": "string", "enum": ["all", "system", "potential", "self"], "description": "查找范围：全部、系统用户、潜在客户，或当前登录用户本人"},
            "purpose": {"type": "string", "enum": ["business", "promotion"], "description": "用途；给潜在客户发送优惠或推广内容时选择 promotion"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "最多返回条数"},
        },
        "required": ["query"],
        "defaults": {"scope": "all", "purpose": "business", "limit": 20},
    },
    "prepare_email": {
        "description": "根据用户明确要求准备邮件草稿，返回待确认卡片；此工具绝不直接发送。日报、周报和推广邮件必须使用 sender_role=system（读取环境变量系统邮箱）；推广邮件还必须设置 email_type=promotion。仅当用户明确要求用个人邮箱给他人发送普通业务邮件时才用 sender_role=user。links 可传入官方链接，会由 RPA 以可点击超链接形式插入正文。attachments 是普通附件编号，images 是正文插图编号，编号只能来自本轮用户上传文件。发送前必须由用户核对并点击卡片确认。",
        "method": "LOCAL",
        "path": "",
        "parameters": {
            "sender_role": {"type": "string", "enum": ["system", "user"], "description": "发件身份：system 使用系统邮箱；user 使用当前登录用户档案中的邮箱"},
            "email_type": {"type": "string", "enum": ["business", "promotion"], "description": "邮件类型；优惠或推销邮件必须选择 promotion，后端会强制使用系统邮箱"},
            "promotion_skus": {"type": "array", "items": {"type": "string"}, "maxItems": 50, "description": "推广商品 SKU；只能从 get_promotion_candidates 返回的降价商品中选择"},
            "recipients": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 50, "description": "收件人邮箱列表"},
            "cc_recipients": {"type": "array", "items": {"type": "string"}, "maxItems": 50, "description": "可选抄送邮箱列表"},
            "subject": {"type": "string", "description": "邮件主题"},
            "body": {"type": "string", "description": "邮件正文"},
            "attachments": {"type": "array", "items": {"type": "string"}, "maxItems": 10, "description": "普通邮件附件编号，仅使用本轮上传的文件编号"},
            "images": {"type": "array", "items": {"type": "string"}, "maxItems": 10, "description": "插入邮件正文的图片编号，仅使用本轮上传的图片编号"},
            "links": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}, "url": {"type": "string"}}, "required": ["name", "url"]}, "maxItems": 10, "description": "以可点击超链接形式插入正文的官方链接；只能使用用户提供或已配置的真实链接，不得编造"},
        },
        "required": ["sender_role", "email_type", "recipients", "subject", "body"],
    },
    "save_email_to_mailbox": {
        "description": "将邮件直接保存到指定发件身份的邮箱草稿箱，绝不发送，也不创建待确认卡片。适用于用户明确要求保存到邮箱草稿、希望之后在邮箱中手动修改的场景。日报、周报和推广邮件使用 sender_role=system；普通业务邮件可使用 user。attachments 是普通附件编号，images 是正文插图编号，编号只能来自本轮上传文件。",
        "method": "LOCAL",
        "path": "",
        "parameters": {
            "sender_role": {"type": "string", "enum": ["system", "user"], "description": "发件身份：system 使用系统邮箱；user 使用当前登录用户已绑定的个人邮箱"},
            "email_type": {"type": "string", "enum": ["business", "promotion"], "description": "邮件类型；推广邮件必须选择 promotion，后端会强制使用系统邮箱和安全内容"},
            "promotion_skus": {"type": "array", "items": {"type": "string"}, "maxItems": 50, "description": "推广商品 SKU；只能从 get_promotion_candidates 返回的降价商品中选择"},
            "recipients": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 50, "description": "收件人邮箱列表"},
            "cc_recipients": {"type": "array", "items": {"type": "string"}, "maxItems": 50, "description": "可选抄送邮箱列表"},
            "subject": {"type": "string", "description": "邮件主题"},
            "body": {"type": "string", "description": "邮件正文"},
            "attachments": {"type": "array", "items": {"type": "string"}, "maxItems": 10, "description": "普通邮件附件编号，仅使用本轮上传的文件编号"},
            "images": {"type": "array", "items": {"type": "string"}, "maxItems": 10, "description": "插入邮件正文的图片编号，仅使用本轮上传的图片编号"},
            "links": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}, "url": {"type": "string"}}, "required": ["name", "url"]}, "maxItems": 10, "description": "以可点击超链接形式插入正文的官方链接；只能使用用户提供或已配置的真实链接"},
        },
        "required": ["sender_role", "email_type", "recipients", "subject", "body"],
    },
}

_PATH_PARAMETER = re.compile(r"{([a-zA-Z_][a-zA-Z0-9_]*)}")
EXTERNAL_TOOL_NAMES = {"search_products", "get_market_price_summary"}  #外部人员可用工具


def tool_names_for_role(role: str) -> set[str]:
    """返回角色可调用的工具名称。"""
    if role == "external":
        return set(EXTERNAL_TOOL_NAMES)
    if role in {"admin", "internal"}:
        return set(TOOL_REGISTRY)
    return set()


def tool_names_for_user(user: dict[str, Any]) -> set[str]:
    """根据账号的最终模块权限筛出可调用的工具。"""
    tool_permissions = {
        "search_products": ("products", "read"),
        "get_inventory": ("inventory", "read"),
        "get_low_stock": ("inventory", "read"),
        "get_daily_report": (("reports", "read"), ("inventory", "read"), ("sales", "read"), ("mall_prices", "read")),
        "get_weekly_report": (("sales", "read"), ("mall_prices", "read")),
        "get_inventory_forecast": (("inventory", "read"), ("sales", "read")),
        "get_market_price_forecast": ("mall_prices", "read"),
        "get_sales_summary": ("sales", "read"),
        "get_promotion_candidates": ("sales", "read"),
        "get_sales_orders": ("sales", "read"),
        "get_market_price_summary": ("mall_prices", "read"),
        "get_price_history": None,
        "get_supplier_quotes": ("procurement", "read"),
        "get_supplier_quote_changes": ("procurement", "read"),
        "compare_supplier_quotes": ("procurement", "read"),
        "get_mall_price_history": ("mall_prices", "read"),
        "lookup_email_recipients": ("email", "read"),
        "prepare_email": ("email", "write"),
        "save_email_to_mailbox": ("email", "write"),
    }
    allowed: set[str] = set()
    for name, requirement in tool_permissions.items():
        if name == "lookup_email_recipients" and user.get("role") == "external":
            continue
        if requirement is None:
            if has_permission(user, "procurement", "read") or has_permission(user, "mall_prices", "read"):
                allowed.add(name)
        elif requirement and isinstance(requirement[0], tuple):
            if all(has_permission(user, *item) for item in requirement):
                allowed.add(name)
        elif has_permission(user, *requirement):
            allowed.add(name)
    return allowed


def tool_definitions(names: set[str] | None = None) -> list[dict[str, Any]]:
    """从注册表生成 OpenAI 兼容的函数工具定义。"""
    definitions: list[dict[str, Any]] = []
    for name, spec in TOOL_REGISTRY.items():
        if names is not None and name not in names:
            continue
        parameters: dict[str, Any] = {
            "type": "object",
            "properties": copy.deepcopy(spec["parameters"]),
            "additionalProperties": False,
        }
        if spec.get("required"):
            parameters["required"] = list(spec["required"])
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": spec["description"],
                    "parameters": parameters,
                },
            }
        )
    return definitions

async def execute_read_tool(
    name: str, arguments: dict[str, Any], auth_token: str | None = None
) -> Any:
    """按注册表过滤参数、填入默认值并调用只读业务 API。"""
    spec = TOOL_REGISTRY.get(name)
    if spec is None:
        raise ValueError("不支持的 Agent 工具")
    if not isinstance(arguments, dict):
        raise ValueError("工具参数必须为 JSON 对象")

    allowed_parameters = spec["parameters"]
    parameters = dict(spec.get("defaults") or {})
    for key, value in arguments.items():
        if key in allowed_parameters and value is not None and value != "":
            parameters[key] = value

    for key in spec.get("required", []):
        if parameters.get(key) in (None, ""):
            raise ValueError(f"缺少必填参数：{key}")

    path = spec["path"]
    for key in _PATH_PARAMETER.findall(path):
        value = parameters.pop(key, None)
        if value is None or not str(value).strip():
            raise ValueError(f"缺少路径参数：{key}")
        path = path.replace("{" + key + "}", quote(str(value).strip(), safe=""))

    # 只把已声明的查询参数发给业务 API，避免额外参数越过工具边界。
    query = {key: value for key, value in parameters.items() if key in allowed_parameters}
    base_url = os.getenv("SUPPLY_API_BASE_URL", "http://127.0.0.1:9000").rstrip("/")
    headers = {"Cookie": f"supply_session={auth_token}"} if auth_token else {}
    async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
        response = await client.request(spec["method"], path, params=query, headers=headers)
    if response.is_error:
        try:
            detail = response.json().get("detail", response.text)
        except (ValueError, AttributeError):
            detail = response.text
        raise RuntimeError(f"业务 API 返回 {response.status_code}：{detail}")
    return response.json()


def compact_tool_result(value: Any, maximum_characters: int = 24000) -> str:
    """将工具结果转为有限长度 JSON，避免过大数据占满模型上下文。"""
    serialized = json.dumps(value, ensure_ascii=False, default=str)
    if len(serialized) > maximum_characters:
        return serialized[:maximum_characters] + "…（结果已截断）"
    return serialized


def summarize_tool_result(value: Any) -> str:
    """生成简短状态摘要，只概括 API 实际返回的内容。"""
    if isinstance(value, dict):
        if value.get("error"):
            return f"失败：{value['error']}"
        if "matching_drop_count" in value and isinstance(value.get("items"), list):
            items = value["items"]
            sku_count = len({item.get("product_sku") for item in items if item.get("product_sku")})
            largest_drop = min(
                (float(item["change_percent"]) for item in items if item.get("change_percent") is not None),
                default=0,
            )
            return (
                f"采购报价降价扫描：符合条件 {value.get('matching_drop_count', 0)} 条，"
                f"返回 {value.get('returned_count', len(items))} 条，涉及 {sku_count} 个型号；"
                f"最大降幅 {abs(largest_drop):.2f}%"
            )
        report = value.get("report")
        if isinstance(report, dict):
            totals = (report.get("sales") or {}).get("totals") or {}
            if report.get("start_date") and report.get("end_date"):
                return (
                    f"{report['start_date']} 至 {report['end_date']} 周报："
                    f"销售额 ¥{totals.get('net_sales', '0.00')}，订单 {totals.get('order_count', 0)} 笔"
                )
            return f"{report.get('report_date', '日报')}：销售额 ¥{totals.get('net_sales', '0.00')}，订单 {totals.get('order_count', 0)} 笔"
        if value.get("warning_multiplier") == 1.5 and isinstance(value.get("items"), list):
            items = value["items"]
            if len(items) == 1:
                item = items[0]
                severity_label = "告急，建议补货" if item.get("severity") == "urgent" else "预警，建议关注"
                return (
                    f"{item.get('sku', '商品')} / {item.get('warehouse_code', '仓库')}：{severity_label}；"
                    f"可用 {item.get('available', 0)} 件，警戒线 {item.get('safety_stock', 0)} 件"
                )
            return (
                f"库存扫描 {value.get('total', len(items))} 项："
                f"告急 {value.get('urgent_total', 0)} 项，预警 {value.get('watch_total', 0)} 项"
            )
        if value.get("method") == "warehouse_allocated_shipped_units_rolling_average":
            summary = value.get("summary") or {}
            items = value.get("items") or []
            if len(items) == 1:
                item = items[0]
                if item.get("status") == "out_of_stock":
                    return f"{item.get('sku', '商品')} 当前可用库存为 0"
                if item.get("days_of_cover") is not None:
                    stockout_date = item.get("estimated_stockout_date")
                    stockout_summary = (
                        f"，预计 {stockout_date} 见底" if stockout_date else "，预计见底日期暂不可估"
                    )
                    safety_date = item.get("estimated_safety_stock_date")
                    if int(item.get("safety_stock") or 0) <= 0:
                        safety_summary = "，该仓位未设置有效警戒线"
                    elif safety_date and int(item.get("days_until_safety_stock") or 0) > 0:
                        safety_summary = f"，预计 {safety_date} 达到或低于警戒线"
                    elif safety_date:
                        safety_summary = "，当前已达到或低于警戒线"
                    else:
                        safety_summary = "，未来观察期内预计不会低于警戒线"
                    return (
                        f"{item.get('sku', '商品')} 可用 {item.get('available', 0)} 件，"
                        f"按日均 {item.get('daily_demand', 0)} 件估算可售 {item['days_of_cover']} 天"
                        f"{safety_summary}{stockout_summary}"
                    )
                if item.get("status") == "no_recent_sales":
                    return f"{item.get('sku', '商品')} 统计窗口内没有有效销量，暂不估算可售天数"
                if item.get("status") == "warehouse_data_incomplete":
                    return (
                        f"{item.get('sku', '商品')} 在 {item.get('warehouse_code', '该仓')} 的仓库归属销量不完整，"
                        "暂不估算分仓可售天数"
                    )
                return f"{item.get('sku', '商品')} 有销量的日期不足，暂不估算可售天数"
            result = (
                f"预测 {summary.get('warehouse_item_count', 0)} 个商品仓位，"
                f"告急 {summary.get('urgent_count', 0)} 项、观察 {summary.get('watch_count', 0)} 项"
            )
            if summary.get("unmapped_sales_item_count", 0):
                result += (
                    f"；另有 {summary['unmapped_sales_item_count']} 条销售明细缺少仓库归属，"
                    "相关仓位暂不做耗尽日期估算"
                )
            return result
        if value.get("method") in {
            "weekly_top_seller_daily_supplier_median_linear_regression",
            "specified_sku_daily_supplier_median_linear_regression",
        }:
            product = value.get("product") or {}
            forecast = value.get("price_forecast") or {}
            sku = product.get("sku", "销量最高商品")
            if value.get("status") == "no_sales":
                return "统计区间内没有有效销量，无法选择价格分析商品"
            if value.get("status") == "product_unavailable":
                return f"{sku} 已不在启用商品档案中，无法关联商城价格"
            if value.get("status") == "no_price_data":
                return f"{sku} 近 {forecast.get('trend_days', 7)} 天没有有效商城价格记录"
            if value.get("status") == "insufficient_data":
                return (
                    f"{sku} 已返回近 {len(forecast.get('trend') or [])} 天最低价走势；"
                    f"中位价只有 {forecast.get('sample_days', 0)} 个有效日期，样本不足，未预测"
                )
            direction = {"up": "预计上涨", "down": "预计下降", "flat": "预计基本持平"}.get(
                forecast.get("direction"), "趋势未知"
            )
            seller_summary = (
                f"（销量 {product['units_sold']} 件）" if product.get("units_sold") is not None else ""
            )
            return (
                f"{sku}{seller_summary}：近 {len(forecast.get('trend') or [])} 天低价走势；"
                f"未来 {forecast.get('horizon_days', 7)} 天中位价 {direction}至 ¥{forecast.get('predicted_median_price', '—')}"
            )
        totals = value.get("totals")
        if isinstance(totals, dict) and "net_sales" in totals:
            return f"销售额 ¥{totals.get('net_sales', '0.00')}，订单 {totals.get('order_count', 0)} 笔，销量 {totals.get('units_sold', 0)} 件"
        lowest_quotes = value.get("lowest_quotes")
        if isinstance(lowest_quotes, list):
            if not lowest_quotes:
                return f"已比较 {value.get('supplier_count', 0)} 家供应商，暂无可比较的有效报价"
            lowest = lowest_quotes[0]
            return f"已比较 {value.get('supplier_count', 0)} 家，最低 ¥{lowest.get('price_amount')}（{lowest.get('supplier_name', '供应商')}）"
        if isinstance(value.get("items"), list):
            count = len(value["items"])
            total = value.get("total")
            if value.get("threshold") is not None:
                if not value["items"]:
                    return f"低库存 {count} 项（阈值 {value['threshold']} 件）"
                item = min(value["items"], key=lambda row: row.get("available", 0))
                return f"低库存 {count} 项，最低 {item.get('sku', '商品')} 可用 {item.get('available', 0)} 件"
            if value.get("threshold_mode") == "per_inventory_row":
                return f"低于各仓位警戒线的库存 {count} 项"
            return f"返回 {count} 条" if total is None else f"匹配 {total} 条，本页 {count} 条"
        if "total" in value:
            return f"共 {value['total']} 条"
        if isinstance(value.get("points"), list):
            return f"返回 {len(value['points'])} 个数据点"
        if "date" in value:
            return f"完成 {value['date']} 的查询"
        return f"查询完成，返回 {len(value)} 个字段"
    if isinstance(value, list):
        return f"返回 {len(value)} 条"
    return "查询完成"
