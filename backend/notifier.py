"""
到期提醒调度：后台定时检查，通过 HA 通知（每天最多一次）。

为什么放后台循环而不是定时任务框架：
应用是单进程 aiohttp，没有额外依赖；每天只看一次库，10 分钟轮询一次开销可以忽略。
是否发送的判定在 check_and_notify() 里，跟调度解耦，测试可以直接调。

【判定顺序】
1. 设置里关了提醒 → 不发送；
2. 今天已经成功发过（meta.notify_last_on == 今天）→ 不重复；
3. 按当前「提前几天」汇总临期 + 已过期批次，没有就不发；
4. 调 ha_bridge.send_notification；成功才记今天，失败下次轮询重试。

【配置】提前天数 / 开关在设置页改（存 meta），不用改加载项配置；
       HA 连接走 stack 里的 ha_url/ha_token（加载项内自动用 SUPERVISOR_TOKEN）；
       想推手机再在加载项配置里填 notify_service。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import ha_bridge
import service

log = logging.getLogger("tuntunshu.notify")

# 轮询间隔：提醒精确到天，10 分钟足够，也避免失败时频繁打 HA
CHECK_INTERVAL = 600

# 串行化检查：设置保存触发的检查和后台轮询可能撞在同一时刻，
# 不锁住的话两边都看到「今天还没发」，会发两条重复通知
_CHECK_LOCK = asyncio.Lock()


async def check_and_notify(cfg: Any) -> dict[str, Any]:
    """检查一次并按需发送通知（加锁串行，避免重复发送）。"""
    async with _CHECK_LOCK:
        return await _check_and_notify(cfg)


async def _check_and_notify(cfg: Any) -> dict[str, Any]:
    """
    检查一次并按需发送通知。

    返回 {sent, reason, error, count}：
    - reason: disabled / already_sent / empty / not_connected / sent
    - error: HA 发送失败时的原因（可能部分失败）
    """
    settings = service.get_notify_settings(cfg)
    if not settings["enabled"]:
        return {"sent": False, "reason": "disabled", "error": "", "count": 0}

    today = service.today_str()
    if settings["last_notified_on"] == today:
        return {"sent": False, "reason": "already_sent", "error": "", "count": 0}

    digest = service.expiry_digest(cfg, int(settings["days"]))
    if digest is None:
        return {"sent": False, "reason": "empty", "error": "", "count": 0}

    result = await ha_bridge.send_notification(cfg, digest["title"], digest["message"])
    if not result["sent"]:
        return {
            "sent": False,
            "reason": "not_connected" if not cfg.ha_enabled else "failed",
            "error": str(result.get("error") or ""),
            "count": digest["count"],
        }

    service.mark_notified(cfg, today)
    return {"sent": True, "reason": "sent", "error": "", "count": digest["count"]}


async def _safe_check(cfg: Any) -> None:
    """后台任务里用：任何异常只记日志，不把未处理异常抛给事件循环。"""
    try:
        result = await check_and_notify(cfg)
        if result["sent"]:
            log.info("expiry notification sent, count=%s", result["count"])
        elif result["reason"] in ("failed", "not_connected"):
            log.warning(
                "expiry notification failed (%s): %s",
                result["reason"],
                result["error"],
            )
    except Exception:  # noqa: BLE001
        log.warning("expiry notification check crashed", exc_info=True)


def trigger_check(cfg: Any) -> None:
    """设置保存后立刻检查一次（不阻塞响应，结果看日志）。"""
    asyncio.create_task(_safe_check(cfg))


async def notification_loop(app: Any) -> None:
    """
    应用启动后常驻：稍等 10 秒避开启动高峰，之后每 10 分钟检查一次。
    启动后如果今天还没发过且有待提醒商品，会立刻发一条。
    """
    cfg = app["cfg"]
    try:
        await asyncio.sleep(10)
        while True:
            await _safe_check(cfg)
            await asyncio.sleep(CHECK_INTERVAL)
    except asyncio.CancelledError:
        log.info("expiry notification loop stopped")
        raise
