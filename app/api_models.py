"""API 请求模型：集中定义各业务接口的输入校验。"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class AgentChatRequest(BaseModel):
    """Agent 对话请求，不接受系统提示词或工具调用内容。"""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, min_length=1, max_length=80)
    attachments: list[str] = Field(default_factory=list, max_length=10)
    images: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def normalize_message(self) -> "AgentChatRequest":
        """去除当前消息首尾空白，拒绝空白消息。"""
        self.message = self.message.strip()
        if not self.message:
            raise ValueError("消息不能为空")
        if any(not item.strip() for item in [*self.attachments, *self.images]):
            raise ValueError("附件编号不能为空")
        self.attachments = [item.strip() for item in self.attachments]
        self.images = [item.strip() for item in self.images]
        if set(self.attachments) & set(self.images):
            raise ValueError("同一文件不能同时作为图片和普通附件上传")
        return self


class AgentSessionUpdate(BaseModel):
    """会话标题或置顶状态修改请求。"""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=80)
    pinned: bool | None = None

    @model_validator(mode="after")
    def normalize_title(self) -> "AgentSessionUpdate":
        """去掉标题首尾空格并拒绝空白标题。"""
        if self.title is not None:
            self.title = self.title.strip()
            if not self.title:
                raise ValueError("会话标题不能为空")
        if self.title is None and self.pinned is None:
            raise ValueError("至少提供 title 或 pinned")
        return self


class AgentSessionOrderItem(BaseModel):
    """侧栏排序中的单条会话位置。"""

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1, max_length=80)
    pinned: bool = False


class AgentSessionReorder(BaseModel):
    """侧栏会话顺序和置顶分组请求。"""

    model_config = ConfigDict(extra="forbid")

    items: list[AgentSessionOrderItem] = Field(max_length=500)


class AgentWorkflowCreate(BaseModel):
    """从助手回答中保存一条用户命名的可复用流程。"""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    instruction: str = Field(min_length=3, max_length=1000)
    source_session_id: str = Field(min_length=1, max_length=80)
    source_message_id: int = Field(gt=0)

    @model_validator(mode="after")
    def normalize_fields(self) -> "AgentWorkflowCreate":
        """清理名称和流程目标，并拒绝空白内容。"""
        self.name = self.name.strip()
        self.instruction = self.instruction.strip()
        if not self.name or len(self.instruction) < 3:
            raise ValueError("流程名称不能为空，流程目标至少需要 3 个字符")
        return self


class AgentWorkflowRunRequest(BaseModel):
    """直接执行已保存的只读流程，可覆盖流程中声明的查询参数。"""

    model_config = ConfigDict(extra="forbid")

    session_id: str | None = Field(default=None, min_length=1, max_length=80)
    arguments: dict[str, object] = Field(default_factory=dict)


class UserCreate(BaseModel):
    """新建用户档案及其初始登录密码。"""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=1, max_length=100)
    wechat_user_id: str | None = Field(default=None, max_length=120)
    wechat_bot_enabled: bool = False
    role: Literal["admin", "internal", "external"] = "internal"
    email: str | None = Field(default=None, max_length=254)
    notes: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def normalize_user_fields(self) -> "UserCreate":
        """统一清理可选文本字段，空值保存为 NULL。"""
        self.username = self.username.strip()
        self.display_name = self.display_name.strip()
        self.wechat_user_id = self.wechat_user_id.strip() or None if self.wechat_user_id else None
        self.email = self.email.strip() or None if self.email else None
        self.notes = self.notes.strip() or None if self.notes else None
        if not self.display_name:
            raise ValueError("显示名称不能为空")
        return self


class UserUpdate(BaseModel):
    """修改用户资料、角色、权限或启停状态。"""

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    wechat_user_id: str | None = Field(default=None, max_length=120)
    wechat_bot_enabled: bool | None = None
    role: Literal["admin", "internal", "external"] | None = None
    email: str | None = Field(default=None, max_length=254)
    is_active: bool | None = None
    notes: str | None = Field(default=None, max_length=1000)
    permissions: dict[str, dict[str, bool]] | None = None


class UserProfileUpdate(BaseModel):
    """当前用户自行修改的基本资料，不包含角色与权限字段。"""

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    email: str | None = Field(default=None, max_length=254)
    wechat_user_id: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def normalize_profile_fields(self) -> "UserProfileUpdate":
        """清理个人资料文本并校验邮箱格式。"""
        if not self.model_fields_set:
            raise ValueError("至少需要提供一个要修改的资料字段")
        for field_name in ("display_name", "email", "wechat_user_id"):
            if field_name in self.model_fields_set:
                value = getattr(self, field_name)
                if isinstance(value, str):
                    value = value.strip()
                    setattr(self, field_name, value or None)
        if "display_name" in self.model_fields_set and not self.display_name:
            raise ValueError("显示名称不能为空")
        if self.email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", self.email):
            raise ValueError("邮箱格式无效")
        if self.email:
            self.email = self.email.lower()
        return self


class NotificationSubscriptionItem(BaseModel):
    """单个用户在指定渠道订阅的一类通知。"""

    model_config = ConfigDict(extra="forbid")

    channel: Literal["wechat_bot", "email"]
    notification_type: Literal[
        "daily_report", "weekly_report", "low_stock_alert", "procurement_alert", "promotion_alert"
    ]
    is_enabled: bool = True


class NotificationSubscriptionsUpdate(BaseModel):
    """批量替换一个用户的通知订阅设置。"""

    model_config = ConfigDict(extra="forbid")

    items: list[NotificationSubscriptionItem] = Field(default_factory=list, max_length=50)


class UserPasswordReset(BaseModel):
    """由管理员为用户设置新密码。"""

    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=8, max_length=128)


class PotentialContactSubscriptionItem(BaseModel):
    """潜在客户在邮件渠道订阅的一类信息。"""

    model_config = ConfigDict(extra="forbid")

    notification_type: Literal["promotion_alert", "newsletter", "product_update"]
    is_enabled: bool = False
    consent_source: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def normalize_consent_source(self) -> "PotentialContactSubscriptionItem":
        """清理订阅来源说明。"""
        self.consent_source = self.consent_source.strip() or None if self.consent_source else None
        return self


class PotentialContactCreate(BaseModel):
    """创建独立于登录账号的潜在客户档案。"""

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=100)
    company: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=80)
    wechat_id: str | None = Field(default=None, max_length=120)
    source: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=2000)
    subscriptions: list[PotentialContactSubscriptionItem] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def normalize_contact(self) -> "PotentialContactCreate":
        """规整潜客字段，并校验电子邮箱格式和订阅前提。"""
        self.display_name = self.display_name.strip()
        for key in ("company", "phone", "wechat_id", "source", "notes"):
            value = getattr(self, key)
            setattr(self, key, value.strip() or None if value else None)
        self.email = self.email.strip().lower() or None if self.email else None
        if not self.display_name:
            raise ValueError("联系人名称不能为空")
        if self.email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", self.email):
            raise ValueError("邮箱格式无效")
        types = [item.notification_type for item in self.subscriptions]
        if len(types) != len(set(types)):
            raise ValueError("同一种订阅类型不能重复")
        if any(item.is_enabled for item in self.subscriptions) and not self.email:
            raise ValueError("启用邮件订阅前必须填写邮箱")
        return self


class PotentialContactUpdate(BaseModel):
    """更新潜在客户资料；未提供的字段保持不变。"""

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    company: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=80)
    wechat_id: str | None = Field(default=None, max_length=120)
    source: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=2000)
    is_active: bool | None = None
    subscriptions: list[PotentialContactSubscriptionItem] | None = Field(default=None, max_length=10)

    @model_validator(mode="after")
    def normalize_contact_update(self) -> "PotentialContactUpdate":
        """清理本次提交的文本字段。"""
        if self.display_name is not None:
            self.display_name = self.display_name.strip()
            if not self.display_name:
                raise ValueError("联系人名称不能为空")
        for key in ("company", "phone", "wechat_id", "source", "notes"):
            value = getattr(self, key)
            if value is not None:
                setattr(self, key, value.strip() or None)
        if self.email is not None:
            self.email = self.email.strip().lower() or None
            if self.email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", self.email):
                raise ValueError("邮箱格式无效")
        if self.subscriptions is not None:
            types = [item.notification_type for item in self.subscriptions]
            if len(types) != len(set(types)):
                raise ValueError("同一种订阅类型不能重复")
        return self


class LoginRequest(BaseModel):
    """网页账号密码登录请求。"""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)


class InitialAdminCreate(BaseModel):
    """首次启动时创建首个管理员账号。"""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(min_length=1, max_length=100)


class ProductCreate(BaseModel):
    """商品新建数据，SKU 是内部唯一编码。"""

    model_config = ConfigDict(extra="forbid")

    sku: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=80)
    brand: str | None = Field(default=None, max_length=100)
    manufacturer_part_number: str | None = Field(default=None, max_length=120)
    description: str | None = None
    capacity_gb: int | None = Field(default=None, gt=0)
    ddr_generation: str | None = Field(default=None, max_length=20)
    speed_mts: int | None = Field(default=None, gt=0)
    module_count: int | None = Field(default=None, gt=0)
    module_type: str | None = Field(default=None, max_length=30)
    ecc: bool | None = None
    registered: bool | None = None
    form_factor: str | None = Field(default=None, max_length=30)
    voltage_v: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def normalize_text(self) -> "ProductCreate":
        """去掉商品编码和必填文本首尾空格，并拒绝空白内容。"""
        for field_name in ("sku", "name", "category"):
            value = getattr(self, field_name).strip()
            if not value:
                raise ValueError(f"{field_name} 不能为空")
            setattr(self, field_name, value)
        return self


class ProductUpdate(BaseModel):
    """商品修改数据；未提供的字段保持不变。"""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = Field(default=None, min_length=1, max_length=80)
    brand: str | None = Field(default=None, max_length=100)
    manufacturer_part_number: str | None = Field(default=None, max_length=120)
    description: str | None = None
    capacity_gb: int | None = Field(default=None, gt=0)
    ddr_generation: str | None = Field(default=None, max_length=20)
    speed_mts: int | None = Field(default=None, gt=0)
    module_count: int | None = Field(default=None, gt=0)
    module_type: str | None = Field(default=None, max_length=30)
    ecc: bool | None = None
    registered: bool | None = None
    form_factor: str | None = Field(default=None, max_length=30)
    voltage_v: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_required_fields(self) -> "ProductUpdate":
        """商品名称和品类不可被清空。"""
        for field_name in ("name", "category"):
            value = getattr(self, field_name)
            if field_name in self.model_fields_set:
                if value is None or not value.strip():
                    raise ValueError(f"{field_name} 不能设为空")
                setattr(self, field_name, value.strip())
        return self


class PlatformListingCreate(BaseModel):
    """某个平台上由某个商家销售的具体商品页面。"""

    model_config = ConfigDict(extra="forbid")

    supplier_id: int = Field(gt=0)
    product_sku: str | None = Field(default=None, max_length=80)
    platform_code: str = Field(min_length=1, max_length=80)
    platform_product_id: str | None = Field(default=None, max_length=160)
    seller_sku: str | None = Field(default=None, max_length=160)
    title: str = Field(min_length=1, max_length=500)
    specification_text: str | None = Field(default=None, max_length=5000)
    listing_url: HttpUrl
    listing_status: Literal["active", "out_of_stock", "unavailable", "unknown"] = "unknown"

    @model_validator(mode="after")
    def normalize_listing(self) -> "PlatformListingCreate":
        """规范平台代号、标题和 SKU 文本。"""
        self.platform_code = self.platform_code.strip().casefold()
        self.title = self.title.strip()
        if not self.platform_code or not self.title:
            raise ValueError("平台代号和页面标题不能为空")
        if self.product_sku is not None:
            self.product_sku = self.product_sku.strip()
            if not self.product_sku:
                self.product_sku = None
        return self


class PlatformListingUpdate(BaseModel):
    """允许修改页面档案或后续补充商品匹配。"""

    model_config = ConfigDict(extra="forbid")

    product_sku: str | None = Field(default=None, max_length=80)
    platform_code: str | None = Field(default=None, min_length=1, max_length=80)
    platform_product_id: str | None = Field(default=None, max_length=160)
    seller_sku: str | None = Field(default=None, max_length=160)
    title: str | None = Field(default=None, min_length=1, max_length=500)
    specification_text: str | None = Field(default=None, max_length=5000)
    listing_url: HttpUrl | None = None
    listing_status: Literal["active", "out_of_stock", "unavailable", "unknown"] | None = None

    @model_validator(mode="after")
    def normalize_listing_update(self) -> "PlatformListingUpdate":
        """拒绝清空必填页面字段，并规范商品 SKU。"""
        for field_name in ("platform_code", "title", "listing_url", "listing_status"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} 不能设为空")
        if self.platform_code is not None:
            self.platform_code = self.platform_code.strip().casefold()
        if self.title is not None:
            self.title = self.title.strip()
        if self.product_sku is not None:
            self.product_sku = self.product_sku.strip()
        return self


class SupplierCreate(BaseModel):
    """商家基本档案，可区分电商零售店和进口商。"""

    model_config = ConfigDict(extra="forbid")

    supplier_code: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    supplier_type: Literal[
        "supplier", "retailer", "importer", "manufacturer", "other"
    ] = "supplier"
    contact_name: str | None = Field(default=None, max_length=120)
    contact_email: str | None = Field(default=None, max_length=254)
    contact_phone: str | None = Field(default=None, max_length=80)
    country: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def normalize_supplier(self) -> "SupplierCreate":
        """规范商家编码和名称，拒绝空白内容。"""
        self.supplier_code = self.supplier_code.strip()
        self.name = self.name.strip()
        if not self.supplier_code or not self.name:
            raise ValueError("商家编码和名称不能为空")
        return self


class PriceObservationCreate(BaseModel):
    """某商家对统一商品的一次零售价格或采购报价快照。"""

    model_config = ConfigDict(extra="forbid")

    supplier_id: int = Field(gt=0)
    product_sku: str = Field(min_length=1, max_length=80)
    platform_listing_id: int | None = Field(default=None, gt=0)
    quote_type: Literal["retail", "procurement"]
    price_amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    list_price_amount: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    currency: str = Field(default="CNY", pattern="^[A-Za-z]{3}$")
    shipping_amount: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    tax_amount: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    other_fees: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=2)
    shipping_included: bool | None = None
    tax_included: bool | None = None
    price_basis: Literal["EXW", "FOB", "CFR", "CIF", "DAP", "DDP", "other"] | None = None
    minimum_order_quantity: int | None = Field(default=None, gt=0)
    available_quantity: int | None = Field(default=None, ge=0)
    lead_time_days: int | None = Field(default=None, ge=0)
    availability: Literal["in_stock", "out_of_stock", "unknown"] = "unknown"
    promotion_details: str | None = Field(default=None, max_length=2000)
    quote_valid_until: date | None = None
    observed_at: datetime | None = None
    recorded_via: Literal["manual", "crawler", "api", "import"] = "manual"
    source_reference: str | None = Field(default=None, max_length=300)
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def normalize_price_observation(self) -> "PriceObservationCreate":
        """规范 SKU 和币种格式。"""
        self.product_sku = self.product_sku.strip()
        if not self.product_sku:
            raise ValueError("商品 SKU 不能为空")
        self.currency = self.currency.upper()
        return self


class SupplierQuoteCreate(PriceObservationCreate):
    """供应商采购报价请求；类型固定为采购报价。"""

    quote_type: Literal["procurement"] = "procurement"


class MallPriceCreate(PriceObservationCreate):
    """商城零售价格请求；类型固定为零售价。"""

    quote_type: Literal["retail"] = "retail"


class StockMovement(BaseModel):
    """库存变化请求；盘点时填写实盘现货数。"""

    model_config = ConfigDict(extra="forbid")

    sku: str = Field(min_length=1, max_length=80)
    warehouse_code: str = Field(min_length=1, max_length=80)
    movement_type: str = Field(
        pattern="^(inbound|outbound|reserve|release|adjustment|transit_in|transit_received)$"
    )
    quantity: int | None = Field(default=None, gt=0)
    counted_on_hand: int | None = Field(default=None, ge=0)
    reference: str | None = Field(default=None, max_length=120)
    note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def validate_movement_fields(self) -> "StockMovement":
        """确保每类库存操作只接收适用的数量字段。"""
        if self.movement_type == "adjustment":
            if self.counted_on_hand is None or self.quantity is not None:
                raise ValueError("盘点调整必须填写 counted_on_hand，不能填写 quantity")
        elif self.quantity is None or self.counted_on_hand is not None:
            raise ValueError("此库存操作必须填写正整数 quantity，不能填写 counted_on_hand")
        return self


class InventorySafetyStockUpdate(BaseModel):
    """设置某个商品仓位的低库存警戒线。"""

    safety_stock: int = Field(ge=0)


class WarehouseCreate(BaseModel):
    """新增仓库主数据。"""

    code: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["self", "third_party", "virtual"] = "self"
    location: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def normalize_warehouse(self) -> "WarehouseCreate":
        """仓库编码统一为大写，名称去除首尾空白。"""
        self.code = self.code.strip().upper()
        self.name = self.name.strip()
        if not self.code or not self.name:
            raise ValueError("仓库编码和名称不能为空")
        return self


class SalesOrderLine(BaseModel):
    """销售订单中的一项商品。"""

    model_config = ConfigDict(extra="forbid")

    sku: str = Field(min_length=1, max_length=80)
    warehouse_code: str | None = Field(default=None, min_length=1, max_length=80)
    quantity: int = Field(gt=0)
    returned_quantity: int = Field(default=0, ge=0)
    unit_price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    discount_amount: Decimal = Field(default=Decimal("0.00"), ge=0, max_digits=12, decimal_places=2)

    @model_validator(mode="after")
    def validate_line(self) -> "SalesOrderLine":
        """校验退货数和折扣金额不超过销售明细金额。"""
        if self.returned_quantity > self.quantity:
            raise ValueError("退货数量不能超过销售数量")
        if self.discount_amount > self.quantity * self.unit_price:
            raise ValueError("商品折扣不能超过该行商品金额")
        self.sku = self.sku.strip()
        self.warehouse_code = self.warehouse_code.strip() if self.warehouse_code else None
        return self


class SalesOrderCreate(BaseModel):
    """新增销售订单及其商品明细。"""

    model_config = ConfigDict(extra="forbid")

    order_no: str = Field(min_length=1, max_length=120)
    channel: str = Field(default="manual", min_length=1, max_length=80)
    status: Literal[
        "pending", "paid", "shipped", "completed", "partially_refunded", "refunded", "cancelled"
    ] = "paid"
    order_time: datetime
    currency: Literal["CNY"] = "CNY"
    refunded_amount: Decimal = Field(default=Decimal("0.00"), ge=0, max_digits=12, decimal_places=2)
    memo: str | None = Field(default=None, max_length=1000)
    items: list[SalesOrderLine] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_order(self) -> "SalesOrderCreate":
        """统一使用上海本地业务时间，并校验退款金额和订单状态。"""
        local_zone = ZoneInfo("Asia/Shanghai")
        if self.order_time.tzinfo is None:
            self.order_time = self.order_time.replace(tzinfo=local_zone)
        else:
            self.order_time = self.order_time.astimezone(local_zone)
        if not self.order_no.strip() or not self.channel.strip():
            raise ValueError("订单号和渠道不能为空")
        net_total = sum(
            item.quantity * item.unit_price - item.discount_amount for item in self.items
        )
        if self.refunded_amount > net_total:
            raise ValueError("退款金额不能超过订单折后金额")
        if self.status == "refunded" and self.refunded_amount != net_total:
            raise ValueError("全额退款订单的退款金额必须等于订单折后金额")
        if self.status == "partially_refunded" and not (0 < self.refunded_amount < net_total):
            raise ValueError("部分退款订单的退款金额必须大于 0 且小于订单折后金额")
        if self.status not in {"partially_refunded", "refunded"} and self.refunded_amount != 0:
            raise ValueError("只有退款状态的订单可以填写退款金额")
        self.order_no = self.order_no.strip()
        self.channel = self.channel.strip()
        return self


class SalesOrderUpdate(BaseModel):
    """更新订单状态、退款金额或备注。"""

    model_config = ConfigDict(extra="forbid")

    status: Literal[
        "pending", "paid", "shipped", "completed", "partially_refunded", "refunded", "cancelled"
    ] | None = None
    refunded_amount: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    memo: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def reject_null_status(self) -> "SalesOrderUpdate":
        """状态字段若被显式提交，不允许清空。"""
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("订单状态不能设为空")
        return self

