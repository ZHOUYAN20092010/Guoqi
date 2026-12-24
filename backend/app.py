"""
进程入口：日志、中间件、路由注册、静态托管、启动。

启动链路：
    main() → config.load()（校验配置）→ create_app()（建库、挂路由）
           → web.run_app()（监听 0.0.0.0:PORT）

【改这里通常是为了】
- 加全局中间件 → 写一个 @web.middleware，加进 create_app 的 middlewares 列表
- 改静态托管策略 → _setup_static()
- 改日志格式 → JsonFormatter
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

# 允许 `python backend/app.py` 与 `python -m backend.app` 两种运行方式
sys.path.insert(0, str(Path(__file__).resolve().parent))

from aiohttp import web  # noqa: E402

import config  # noqa: E402
import db  # noqa: E402
import notifier  # noqa: E402
import routes  # noqa: E402
import service  # noqa: E402
from errors import ApiError  # noqa: E402

log = logging.getLogger("tuntunshu")

# Windows 控制台默认可能是 GBK，日志里有中文会炸，这里强制 UTF-8
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# 结构化日志：一行一个 JSON，方便以后丢给日志系统
# ---------------------------------------------------------------------------


class JsonFormatter(logging.Formatter):
    """把 log record 序列化成单行 JSON，附带请求上下文。"""

    # 这些字段通过 log.info(..., extra={...}) 传进来
    _EXTRA = ("request_id", "method", "path", "status", "ms", "port", "db", "ha")

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in self._EXTRA:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging() -> None:
    """接管 root logger。aiohttp 自带的访问日志关掉，避免和我们的重复。"""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


# ---------------------------------------------------------------------------
# 全局中间件（注意顺序：列表第一个在最外层）
# ---------------------------------------------------------------------------


@web.middleware
async def error_middleware(
    request: web.Request, handler: Any
) -> web.StreamResponse:
    """
    最外层：把所有异常翻译成规范 JSON。

    - ApiError        → 原样返回它的 status + message
    - aiohttp HTTP 异常 → 用 reason 当 message（404 之类）
    - 其他未捕获异常   → 记完整堆栈到日志，客户端只看到"服务器内部错误"
    """
    try:
        return await handler(request)
    except ApiError as exc:
        return web.json_response({"error": exc.message}, status=exc.status)
    except web.HTTPException as exc:
        if exc.status < 400:
            raise
        return web.json_response({"error": exc.reason}, status=exc.status)
    except Exception:
        log.exception("unhandled error: %s %s", request.method, request.path)
        return web.json_response({"error": "服务器内部错误"}, status=500)


def ingress_prefix_of(request: web.Request) -> str:
    """
    当前请求的 ingress 前缀，直连时返回空串。

    Supervisor 把面板请求原样转发给加载项，路径前面会挂着
    /api/hassio_ingress/<token>，同时用 X-Ingress-Path 头把这段也告诉加载项。
    token 每次重启容器都会重新生成，所以只能从请求里读，不能写死。
    """
    prefix = request.headers.get("X-Ingress-Path", "").rstrip("/")
    # 这段会被拼进 HTML 的 <base href>，只接受干净的路径形态
    if not prefix.startswith("/") or any(c in prefix for c in '<>"\' \t\r\n'):
        return ""
    return prefix


def strip_ingress_prefix(request: web.Request) -> str:
    """把 request.path 上的 ingress 前缀去掉，得到加载项自己能理解的路径。"""
    prefix = ingress_prefix_of(request)
    path = request.path
    if prefix and (path == prefix or path.startswith(prefix + "/")):
        return path[len(prefix):] or "/"
    return path


class IngressRouter(web.UrlDispatcher):
    """
    匹配路由前先剥掉 ingress 前缀。

    不做这一步，/api/hassio_ingress/<token>/api/items 这种请求就匹配不到
    /api/items，会掉进 SPA catch-all 返回一段 HTML，前端拿它当 JSON 解析直接报错；
    静态文件同理，/assets/x.js 会被当成不存在的文件而回 index.html → 白屏。

    在 router 层剥而不是用路径重写中间件：aiohttp 的中间件跑在路由匹配之后，
    改 request.rel_url 已经来不及影响匹配结果了。
    """

    async def resolve(self, request: web.Request) -> Any:  # type: ignore[override]
        prefix = ingress_prefix_of(request)
        if prefix and (request.path == prefix or request.path.startswith(prefix + "/")):
            request = request.clone(rel_url=request.rel_url.with_path(strip_ingress_prefix(request)))
        return await super().resolve(request)


@web.middleware
async def access_log(request: web.Request, handler: Any) -> web.StreamResponse:
    """
    访问日志：生成/透传 X-Request-ID，记录方法、路径、状态、耗时。
    客户端可以带 X-Request-ID 进来，方便串联前后端日志。
    """
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    started = time.perf_counter()
    status = 500
    try:
        response = await handler(request)
        status = response.status
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        log.info(
            "request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.path,
                "status": status,
                "ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )


@web.middleware
async def cache_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """
    给静态资源补缓存头。

    aiohttp 的静态托管默认不带 Cache-Control，浏览器每次刷新都要回源校验一遍，
    首屏得等十几个 304 往返。这里分两档：

    - /assets/*：Vite 打出来的文件名带内容哈希，内容一变名字就变，可以长缓存；
    - /media/*：商品主图文件名不带哈希，同名的图会被覆盖，只能用短缓存。

    找不到文件（404）不加，免得把错误页缓存下来。
    """
    response = await handler(request)
    if request.method == "GET" and response.status in (200, 304):
        # ingress 下 request.path 带着 /api/hassio_ingress/<token> 前缀，
        # 不剥掉的话这两条规则永远匹配不上，静态资源就退化成每次回源。
        path = strip_ingress_prefix(request)
        if path.startswith("/assets/"):
            response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        elif path.startswith("/media/"):
            response.headers.setdefault("Cache-Control", "public, max-age=3600")
    return response


@web.middleware
async def cors_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """
    只为跨域调试服务：默认同源部署（前端 dist 由本进程托管），不需要 CORS。
    只有 CORS_ORIGINS 里配了来源才会回 Access-Control-* 头。
    """
    # 预检请求直接放行，不用进业务 handler
    if request.method == "OPTIONS":
        response: web.StreamResponse = web.Response(status=204)
    else:
        response = await handler(request)

    origin = request.headers.get("Origin")
    allowed = request.app["cfg"].cors_origins
    if origin and (origin in allowed or "*" in allowed):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
        response.headers["Vary"] = "Origin"
    return response


# ---------------------------------------------------------------------------
# 静态托管：生产环境由后端直接吐前端 dist，不需要额外 nginx
# ---------------------------------------------------------------------------


def _setup_static(app: web.Application, static_dir: str) -> None:
    """
    托管 Vite 构建产物。

    - 文件存在 → 直接返回（JS/CSS/图标/manifest/sw.js 都走这条）
    - 路径不存在 → 返回 index.html，交给 vue-router 处理（SPA fallback）
    - /api/* 找不到 → 404，不要回 index.html，否则前端会拿到一段 HTML 当 JSON

    开发时没有 dist 也没关系，这里只警告一句，前端用 vite dev server。
    """
    root = Path(static_dir)
    index = root / "index.html"
    if not index.is_file():
        log.warning("static not ready: %s（开发时用 vite dev server 即可）", root)
        return

    root_resolved = root.resolve()
    # 只读一次：index.html 每次请求都从磁盘读太浪费，内容又是构建死的
    index_html = index.read_text(encoding="utf-8")

    def index_response(request: web.Request) -> web.Response:
        """
        返回 index.html，并把 <base href> 换成当前入口的前缀。

        资源在 index.html 里都是相对路径（./assets/…），靠 base 决定相对谁解析：
        直连时是 "/"，ingress 面板下必须是 /api/hassio_ingress/<token>/，
        否则深层路由（/item/1）刷新时会去 HA Core 的 /item/assets/ 找文件。
        """
        html = index_html
        prefix = ingress_prefix_of(request)
        if prefix:
            html = html.replace('<base href="/"', f'<base href="{prefix}/"', 1)
        # index.html 不能缓存：它里面写死了当前构建的 JS/CSS 哈希名，
        # 缓存住就永远指向旧文件，更新后白屏。
        return web.Response(
            text=html,
            content_type="text/html",
            headers={"Cache-Control": "no-cache"},
        )

    async def index_handler(request: web.Request) -> web.StreamResponse:
        return index_response(request)

    async def spa_handler(request: web.Request) -> web.StreamResponse:
        tail = request.match_info.get("tail", "")
        if tail.startswith("api/"):
            raise web.HTTPNotFound()
        candidate = (root / tail).resolve()
        # 防目录穿越：解析后的路径必须仍在 dist 内
        if root_resolved in candidate.parents and candidate.is_file():
            return web.FileResponse(candidate)
        return index_response(request)

    app.router.add_get("/", index_handler)
    app.router.add_get("/{tail:.*}", spa_handler)
    log.info("serving static from %s", root)


async def _on_startup(app: web.Application) -> None:
    """启动钩子：打一行启动摘要，并启动到期提醒的后台循环。"""
    cfg: config.Config = app["cfg"]
    log.info(
        "started",
        extra={"port": cfg.port, "db": cfg.db_path, "ha": cfg.ha_enabled},
    )
    # 到期提醒：后台常驻，每天最多经 HA 发一次通知（见 notifier.py）
    app["notify_task"] = asyncio.create_task(notifier.notification_loop(app))


async def _on_cleanup(app: web.Application) -> None:
    """关闭钩子：取消后台提醒任务，别让退出时挂着 pending task。"""
    task = app.get("notify_task")
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# ---------------------------------------------------------------------------
# 组装应用
# ---------------------------------------------------------------------------


def _setup_media(app: web.Application, cfg: config.Config) -> None:
    """
    托管商品主图。

    目录跟着数据库走（data/media）：HA 加载项里 /data 是持久卷，
    升级镜像不会丢；本地开发也就是 backend/data/media。
    必须挂在 SPA catch-all 之前，否则 /media/x.jpg 会被当成前端路由。
    """
    root = Path(cfg.db_path).parent / "media"
    root.mkdir(parents=True, exist_ok=True)
    app["media_dir"] = str(root)
    app.router.add_static("/media", root, name="media", show_index=False)
    log.info("serving media from %s", root)


def create_app(cfg: config.Config) -> web.Application:
    """
    创建 application。

    顺序很重要：先建库 → 挂 API 路由 → 挂图片静态目录 → 最后挂静态 catch-all，
    否则 /api/* 和 /media/* 会被 SPA fallback 截走。
    """
    db.init_db(cfg.db_path)
    # 分类 / 位置候选对齐：补默认值 + 收编老库里手打的历史值。
    # 放在建表之后、对外服务之前，前端第一次拉 /api/options 就是齐的。
    service.sync_options(cfg)
    # 食材起步清单：新库才种，靠 meta 标记只种一次（用户删掉的不复活）。
    # 种子放在这里而不是前端硬编码，是为了让「自动归类」和食记联动开箱可用。
    try:
        seeded = service.sync_ingredients(cfg)
        if seeded:
            log.info("seeded %d default ingredients", seeded)
    except Exception:  # noqa: BLE001
        log.exception("seed ingredients failed")
    # 回收站过期清理 + 无人引用的图片清理。都是后台维护动作，
    # 失败只记日志，不影响启动——宁可留着垃圾，也不能让服务起不来。
    try:
        purged = service.purge_trash(cfg)
        orphans = service.clean_orphan_media(cfg)
        if purged or orphans:
            log.info("startup cleanup: trash=%d media=%d", purged, orphans)
    except Exception:  # noqa: BLE001
        log.exception("startup cleanup failed")
    app = web.Application(
        # 自定义 router：ingress 面板的请求路径带 /api/hassio_ingress/<token> 前缀，
        # 在匹配前剥掉，路由表才能只写一份（详见 IngressRouter 的说明）。
        router=IngressRouter(),
        # 顺序（第一个在最外层）：访问日志 → CORS → 错误翻译 → 缓存头 → handler。
        #
        # 错误翻译必须放在访问日志**里面**：它在内层把异常变成 4xx JSON 之后，
        # 日志才拿得到真实状态码。反过来的话，所有 400/404 都会被记成 500，
        # 排查问题时看日志会误以为后端在崩。CORS 放在错误翻译外面，
        # 是为了让错误响应也带上 Access-Control-* 头（跨域调试时能看到具体原因）。
        middlewares=[access_log, cors_middleware, error_middleware, cache_middleware],
        client_max_size=8 * 1024 * 1024,  # 导入 JSON 最大 8MB
    )
    app["cfg"] = cfg
    routes.register(app)
    _setup_media(app, cfg)
    _setup_static(app, cfg.static_dir)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
    return app


def main() -> None:
    """进程入口。配置不合法直接退出，别带病启动。"""
    setup_logging()
    try:
        cfg = config.load()
    except config.ConfigError as exc:
        log.error("配置错误: %s", exc)
        raise SystemExit(2) from exc

    app = create_app(cfg)
    # print=None 关掉 aiohttp 自带的启动横幅和访问日志，我们有自己的
    web.run_app(app, host="0.0.0.0", port=cfg.port, print=None)


if __name__ == "__main__":
    main()
