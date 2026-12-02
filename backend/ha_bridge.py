"""
HA 桥接：把汇总数据写进 Home Assistant 的传感器实体。

只同步汇总，不同步明细 —— 几百条明细灌进 HA 的 recorder 会撑爆数据库，
而且仪表盘上也只需要"在库几件 / 临期几件 / 过期几件 / 最近到期几天"。

【要加传感器】
在 push_states() 的 entities 字典里加一条即可，
entity_id 用 sensor.expiry_xxx，HA 会自动创建。

失败策略：任何一个传感器推失败只记 warning，绝不影响主流程。
"""

from __future__ import annotations

import logging
from typing import Any

import aiohttp

log = logging.getLogger("expiry.ha")

TIMEOUT = aiohttp.ClientTimeout(total=8)


async def push_states(cfg: Any, stats: dict[str, Any]) -> None:
    """
    推送 4 个传感器。

    stats 来自 service.build_stats()，字段：
    total / soon / expired / next / next_name / next_expire_on

    没配 HA_URL + HA_TOKEN（且不在加载项内）时直接返回，本地开发不会报错。
    """
    if not cfg.ha_enabled:
        return

    headers = {
        "Authorization": f"Bearer {cfg.ha_token}",
        "Content-Type": "application/json",
    }

    # 最近到期用"天数"当状态，名称/日期放属性里，仪表盘可以拿来当副标题
    next_state = "unknown" if stats["next"] is None else str(stats["next"])
    next_attributes: dict[str, Any] = {
        "friendly_name": "最近到期",
        "icon": "mdi:calendar-clock",
        "unit_of_measurement": "天",
    }
    if stats.get("next_name"):
        next_attributes["名称"] = stats["next_name"]
        next_attributes["到期日"] = stats["next_expire_on"]

    entities = {
        "sensor.expiry_items": {
            "state": str(stats["total"]),
            "attributes": {"friendly_name": "在库", "icon": "mdi:package-variant"},
        },
        "sensor.expiry_soon": {
            "state": str(stats["soon"]),
            "attributes": {"friendly_name": "临期", "icon": "mdi:clock-alert"},
        },
        "sensor.expiry_expired": {
            "state": str(stats["expired"]),
            "attributes": {"friendly_name": "已过期", "icon": "mdi:alert-circle"},
        },
        "sensor.expiry_next": {
            "state": next_state,
            "attributes": next_attributes,
        },
    }

    async with aiohttp.ClientSession(timeout=TIMEOUT, headers=headers) as session:
        for entity_id, body in entities.items():
            try:
                async with session.post(
                    f"{cfg.ha_url}/api/states/{entity_id}", json=body
                ) as resp:
                    if resp.status >= 400:
                        log.warning(
                            "HA rejected %s: %s %s", entity_id, resp.status, await resp.text()
                        )
            except Exception:
                # 传感器同步失败不应该影响主流程
                log.warning("push %s failed", entity_id, exc_info=True)
