"""角色默认权限、用户级覆盖权限及权限检查共用定义。"""

from __future__ import annotations

from typing import Any


PERMISSION_MODULES = {
    "products": "商品档案",
    "inventory": "库存与流水",
    "sales": "销售订单与汇总",
    "suppliers": "供应商档案",
    "listings": "平台商品页面",
    "procurement": "采购报价",
    "mall_prices": "商城零售价格",
    "reports": "经营日报",
    "email": "邮件发送",
}
PERMISSION_ACTIONS = ("read", "write")


def _empty_permissions() -> dict[str, dict[str, bool]]:
    """创建完整的关闭状态权限结构，便于前端稳定绘制设置项。"""
    return {
        module: {action: False for action in PERMISSION_ACTIONS}
        for module in PERMISSION_MODULES
    }


ROLE_DEFAULTS: dict[str, dict[str, dict[str, bool]]] = {  #默认角色权限
    "admin": {
        module: {"read": True, "write": True}
        for module in PERMISSION_MODULES
    },
    "internal": {
        **_empty_permissions(),
        "products": {"read": True, "write": False},
        "inventory": {"read": True, "write": False},
        "sales": {"read": True, "write": False},
        "suppliers": {"read": True, "write": False},
        "listings": {"read": True, "write": False},
        "procurement": {"read": True, "write": False},
        "mall_prices": {"read": True, "write": False},
        "reports": {"read": True, "write": False},
        "email": {"read": False, "write": False},
    },
    "external": {
        **_empty_permissions(),
        "products": {"read": True, "write": False},
        "mall_prices": {"read": True, "write": False},
        "email": {"read": False, "write": False},
    },
}


def normalize_permissions(value: Any) -> dict[str, dict[str, bool]] | None:
    """校验并规整用户覆盖权限；空值代表继承角色默认权限。"""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("权限配置必须是对象，或为空以继承角色默认权限")
    unknown_modules = set(value) - set(PERMISSION_MODULES)
    if unknown_modules:
        raise ValueError("权限配置包含未知业务模块")
    normalized = _empty_permissions()
    for module, actions in value.items():
        if not isinstance(actions, dict) or set(actions) - set(PERMISSION_ACTIONS):
            raise ValueError(f"{PERMISSION_MODULES[module]}权限格式无效")
        for action, enabled in actions.items():
            if not isinstance(enabled, bool):
                raise ValueError("权限值必须为 true 或 false")
            normalized[module][action] = enabled
        if normalized[module]["write"]:
            normalized[module]["read"] = True
    return normalized


def effective_permissions(role: str, custom: Any = None) -> dict[str, dict[str, bool]]:
    """计算账号最终权限；管理员始终完整授权，覆盖配置采用缺省拒绝。"""
    if role == "admin":
        return {module: dict(actions) for module, actions in ROLE_DEFAULTS["admin"].items()}
    if custom is None:
        return {
            module: dict(actions)
            for module, actions in ROLE_DEFAULTS.get(role, _empty_permissions()).items()
        }
    normalized = normalize_permissions(custom)
    return normalized or _empty_permissions()


def has_permission(user: dict[str, Any], module: str, action: str = "read") -> bool:
    """检查当前用户是否具有指定模块的读取或写入权限。"""
    if user.get("role") == "admin":
        return True
    permissions = user.get("permissions")
    if not isinstance(permissions, dict):
        permissions = effective_permissions(str(user.get("role", "")))
    grant = permissions.get(module) or {}
    return bool(grant.get(action)) or (action == "read" and bool(grant.get("write")))
