"""
配置层：把环境变量与 HA 加载项的 options.json 统一收口成不可变的 Config。

读取优先级：环境变量 > /data/options.json > 代码默认值。
启动时校验，不合法直接退出（fail fast），避免带病运行。

【要加一个配置项时】
1. 在 Config 里加字段；
2. 在 load() 里用 text() / integer() 读一次；
3. 想让用户在 HA 界面里能改，同步改根目录 config.yaml 的 options + schema；
4. 补到 .env.example，别只写在自己脑子里。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import barcode_api

# backend/ 目录。所有默认路径都以它为基准，换机器不用改代码
BASE_DIR = Path(__file__).resolve().parent


class ConfigError(RuntimeError):
    """配置缺失或非法。由 app.main() 捕获后直接退出，不会传到 HTTP 层。"""


def _env_int(name: str, default: int) -> int:
    """读整数环境变量；非法值直接报错，不静默回退成默认值。"""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是整数，当前值：{raw!r}") from exc


def _env_list(name: str) -> tuple[str, ...]:
    """读逗号分隔的环境变量，去掉空项和尾部斜杠（用于 CORS 白名单）。"""
    raw = os.getenv(name, "").strip()
    if not raw:
        return ()
    return tuple(item.strip().rstrip("/") for item in raw.split(",") if item.strip())


@dataclass(frozen=True)
class Config:
    """只读配置快照。请求处理期间不会变，可以放心到处传。"""

    port: int
    db_path: str
    static_dir: str
    soon_days: int
    ha_url: str
    ha_token: str
    # HA 推送用的 notify 服务名（如 mobile_app_iphone）；留空只发 HA 持久通知
    notify_service: str
    cors_origins: tuple[str, ...]
    # 第三方条码识别：provider 为空 = 不启用；密钥只留在后端，不下发前端
    barcode_api_provider: str
    barcode_api_key: str
    barcode_api_secret: str
    barcode_api_timeout: int

    @property
    def ha_enabled(self) -> bool:
        """HA 地址和令牌都齐了才推送传感器，否则整个 HA 同步静默跳过。"""
        return bool(self.ha_url and self.ha_token)


def _load_options() -> dict[str, Any]:
    """HA 加载项会把界面里填的配置写到 /data/options.json；本地开发没有这个文件。"""
    path = Path("/data/options.json")
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load() -> Config:
    """组装配置。本地读环境变量，加载项内读 options.json + SUPERVISOR_TOKEN。"""
    options = _load_options()

    def text(env_name: str, option_key: str, default: str = "") -> str:
        """环境变量优先，其次 options.json，最后默认值。"""
        value = os.getenv(env_name, "").strip()
        if value:
            return value
        option = options.get(option_key)
        return str(option).strip() if option not in (None, "") else default

    def integer(env_name: str, option_key: str, default: int) -> int:
        """同上，但转成整数。"""
        if os.getenv(env_name, "").strip():
            return _env_int(env_name, default)
        option = options.get(option_key)
        if option in (None, ""):
            return default
        try:
            return int(option)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"options.{option_key} 必须是整数") from exc

    ha_url = text("HA_URL", "ha_url").rstrip("/")
    ha_token = text("HA_TOKEN", "ha_token")

    # 加载项内部可直接走 Supervisor 代理，免去手填长期令牌
    supervisor_token = os.getenv("SUPERVISOR_TOKEN", "").strip()
    if not ha_url and supervisor_token:
        ha_url = "http://supervisor/core"
        ha_token = supervisor_token

    barcode_provider = barcode_api.normalize_key(
        text("BARCODE_API_PROVIDER", "barcode_api_provider")
    )

    cfg = Config(
        port=integer("PORT", "port", 8100),
        db_path=text("DB_PATH", "db_path", str(BASE_DIR / "data" / "expiry.db")),
        # 加载项内 dist 在 /app/static；本地默认读 frontend/dist
        static_dir=text("STATIC_DIR", "static_dir", str(BASE_DIR.parent / "frontend" / "dist")),
        soon_days=integer("SOON_DAYS", "soon_days", 3),
        ha_url=ha_url,
        ha_token=ha_token,
        notify_service=text("NOTIFY_SERVICE", "notify_service"),
        cors_origins=_env_list("CORS_ORIGINS"),
        barcode_api_provider=barcode_provider,
        barcode_api_key=text("BARCODE_API_KEY", "barcode_api_key"),
        barcode_api_secret=text("BARCODE_API_SECRET", "barcode_api_secret"),
        barcode_api_timeout=integer("BARCODE_API_TIMEOUT", "barcode_api_timeout", 8),
    )

    # 边界校验：宁可启动失败，也别跑起来才发现端口越界
    if not 0 <= cfg.port <= 65535:
        raise ConfigError(f"PORT 超出范围：{cfg.port}")
    if cfg.soon_days < 0:
        raise ConfigError("SOON_DAYS 不能为负数")
    if cfg.ha_url and not cfg.ha_url.startswith(("http://", "https://")):
        raise ConfigError("HA_URL 必须以 http:// 或 https:// 开头")
    if cfg.barcode_api_provider and barcode_api.get_provider(cfg.barcode_api_provider) is None:
        known = barcode_api.known_keys()
        raise ConfigError(
            f"BARCODE_API_PROVIDER 不支持：{cfg.barcode_api_provider}（可选：{known}）"
        )
    if not 1 <= cfg.barcode_api_timeout <= 60:
        raise ConfigError("BARCODE_API_TIMEOUT 需在 1 ~ 60 秒之间")

    return cfg
