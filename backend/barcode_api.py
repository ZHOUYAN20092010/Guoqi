"""
第三方条码识别服务接入层（可插拔 provider）。

默认不启用外部服务；在加载项配置或环境变量里选定 provider 并填好密钥后，
前端点「第三方识别」会走这里：商品条码 -> 商品名 / 品牌 / 品类 / 单位 / 图片。

当前只预留了两个适配器（都尚未实现具体 HTTP 调用）：
- 万维易源（showapi）：商品条码查商品信息，需 key + secret；
- 极数本源（apizero）：apizero.cn 的条码查询，只需一个 API Key，key 也可写别名 jishu。

以后接入时只改对应子类的 lookup()，路由、配置项和前端按钮都不用动。

【接入一个新服务】
1. 继承 BarcodeProvider，设置 key / label / aliases / requires / implemented；
2. 实现 lookup(cfg, barcode) -> BarcodeResult | None，失败抛 BarcodeProviderError；
3. 加进 PROVIDERS；
4. 在 config.yaml 的 barcode_api_provider（或环境变量 BARCODE_API_PROVIDER）里填对应 key 或别名。

【约定】
- 超时统一用 cfg.barcode_api_timeout（默认 8 秒），外部服务挂了不能拖垮页面；
- 密钥只从配置读，不写日志、不回传前端；
- 返回字段尽量映射到 BarcodeResult 的通用字段，原始响应放进 raw 便于排查。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any


class BarcodeProviderError(RuntimeError):
    """第三方识别失败（超时 / 限流 / 返回异常 / 适配器未接入）。"""


@dataclass
class BarcodeResult:
    """第三方服务识别出的商品信息，字段已归一成应用内使用的通用名字。"""

    barcode: str
    name: str = ""
    brand: str = ""
    category: str = ""
    unit: str = ""
    image_url: str = ""
    provider: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class BarcodeProvider(ABC):
    """条码识别服务适配器基类。一个服务一个子类，实例无状态、全局复用。"""

    key: str = ""
    label: str = ""
    # 配置里可以写的别名（例如把 apizero 写成 jishu），统一解析到规范 key。
    aliases: tuple[str, ...] = ()
    # 适配器代码是否已经接好。只占位、还没写实际请求的写 False。
    implemented: bool = False
    # 需要哪些配置项（对应 Config.barcode_api_<name>），缺一个就算未配置。
    requires: tuple[str, ...] = ("key", "secret")

    def missing_config(self, cfg: Any) -> list[str]:
        """返回缺失的配置字段名（带 barcode_api_ 前缀，方便直接照抄）。"""
        missing: list[str] = []
        for name in self.requires:
            if not str(getattr(cfg, f"barcode_api_{name}", "") or "").strip():
                missing.append(f"barcode_api_{name}")
        return missing

    def configured(self, cfg: Any) -> bool:
        return not self.missing_config(cfg)

    def ready(self, cfg: Any) -> bool:
        """既接好了代码、又填齐了配置，才真正可用。"""
        return bool(self.implemented and self.configured(cfg))

    @abstractmethod
    def lookup(self, cfg: Any, barcode: str) -> BarcodeResult | None:
        """按条码查商品信息。查不到返回 None，出错抛 BarcodeProviderError。"""


class ShowApiProvider(BarcodeProvider):
    """
    万维易源（showapi.com）条码查询商品信息的预留适配器。

    以后接入步骤：
    1. 把 implemented 改成 True；
    2. 在 lookup() 里用 urllib.request 调万维易源接口，带上
       cfg.barcode_api_key / cfg.barcode_api_secret（按服务商要求拼 appid / sign）；
    3. 超时用 cfg.barcode_api_timeout，网络/解析异常统一包成 BarcodeProviderError；
    4. 把返回字段映射到 BarcodeResult，原始响应放进 raw。
    """

    key = "showapi"
    label = "万维易源"
    implemented = False
    requires = ("key", "secret")

    def lookup(self, cfg: Any, barcode: str) -> BarcodeResult | None:
        raise BarcodeProviderError("万维易源条码识别接口已预留，尚未接入具体调用")


class ApizeroProvider(BarcodeProvider):
    """
    极数本源（apizero.cn）条码查询的预留适配器。

    官方「商品条码查询PRO」接口信息（接入时按此实现，文档会更新，以官网为准）：
    - 请求：GET https://v1.apizero.cn/api/barcode-gs1?code=<13位条码>
    - 鉴权：请求头 Authorization: Bearer <API Key>（也兼容 X-API-Key）
    - 返回：外层 {"code": 0, "msg": "...", "data": {...}}；先判外层 code==0，
      再看 data.found；found=false 表示没查到（不是错误，不要重试）。
    - 关键字段：name（完整品名）、brand、category、images（商品图 URL 列表，
      会员版才有）、specification / net_content（规格，可拼进备注）、manufacturer。
    - 另有免费版 GET https://v1.apizero.cn/api/barcode-lookup?barcode=<条码>，
      注意参数名是 barcode 而不是 code，只返回文本字段、不含图片。
    - 只覆盖国内注册条码（常见 69 开头），进口条码可能查不到。

    以后接入步骤：
    1. 把 implemented 改成 True；
    2. 在 lookup() 里用 urllib.request 带 Bearer 头请求，超时用 cfg.barcode_api_timeout，
       网络/解析/业务码非 0 统一包成 BarcodeProviderError；
    3. 把 name / brand / category 映射进 BarcodeResult；
       image_url 取 images[0]（若要做图片落库需另接上传逻辑）；raw 放原始 data。
    """

    key = "apizero"
    label = "极数本源"
    aliases = ("jishu", "jishu-api")
    implemented = False
    # 极数本源只用一个 API Key，不需要 secret
    requires = ("key",)

    def lookup(self, cfg: Any, barcode: str) -> BarcodeResult | None:
        raise BarcodeProviderError("极数本源条码识别接口已预留，尚未接入具体调用")


PROVIDERS: dict[str, BarcodeProvider] = {
    ShowApiProvider.key: ShowApiProvider(),
    ApizeroProvider.key: ApizeroProvider(),
}


def normalize_key(raw: Any) -> str:
    """把配置里的 none / off / 空统一成空字符串；其余统一小写。"""
    key = str(raw or "").strip().lower()
    return "" if key in ("", "none", "off", "disabled") else key


def get_provider(key: str) -> BarcodeProvider | None:
    """按规范 key 或别名取适配器。"""
    norm = normalize_key(key)
    if not norm:
        return None
    provider = PROVIDERS.get(norm)
    if provider is not None:
        return provider
    for item in PROVIDERS.values():
        if norm in item.aliases:
            return item
    return None


def known_keys() -> str:
    """给报错提示用的可选 key 列表。"""
    return "、".join(PROVIDERS) or "无"


def provider_states(cfg: Any) -> dict[str, Any]:
    """给前端和设置页看的状态：有哪些服务、当前选了谁、能不能用。"""
    raw_current = normalize_key(getattr(cfg, "barcode_api_provider", ""))
    provider = get_provider(raw_current)
    # current 回填成规范 key，前端才能用 key === current 找到对应服务
    current = provider.key if provider is not None else raw_current
    providers = []
    for item in PROVIDERS.values():
        providers.append(
            {
                "key": item.key,
                "label": item.label,
                "implemented": bool(item.implemented),
                "configured": item.configured(cfg),
                "ready": item.ready(cfg),
                "missing": item.missing_config(cfg),
            }
        )
    return {
        "current": current,
        "ready": bool(provider is not None and provider.ready(cfg)),
        "providers": providers,
        "timeout_seconds": float(getattr(cfg, "barcode_api_timeout", 8) or 8),
    }
