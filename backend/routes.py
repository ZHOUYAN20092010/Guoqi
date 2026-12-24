"""
HTTP 控制器：只做三件事 —— 解析请求、调用 service、格式化响应。

不写业务规则，不直接碰 SQL。想看"某条规则是什么"去 service.py；
想看"某个字段怎么存"去 repository.py。

【新增一个接口的完整步骤】
1. 在 service.py 写业务函数（输入校验 + 取数/写库）；
2. 在这里写一个 async handler（解析参数 → 调 service → 返回 json）；
3. 在文件底部的 register() 里挂一行路由；
4. 前端在 src/api/ 加一个调用方法。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from aiohttp import web

import db
import ha_bridge
import notifier
import qr
import service
from errors import ApiError

log = logging.getLogger("tuntunshu.api")


# ---------------------------------------------------------------------------
# 请求解析小工具
# ---------------------------------------------------------------------------


def _cfg(request: web.Request) -> Any:
    """从 app 上取配置。create_app 里挂上去的，全局唯一。"""
    return request.app["cfg"]


async def _json(request: web.Request) -> Any:
    """读 JSON 体；不是合法 JSON 一律回 400，不要把解析异常漏成 500。"""
    try:
        return await request.json()
    except Exception as exc:
        raise ApiError(400, "请求体不是合法 JSON") from exc


def _item_id(request: web.Request) -> int:
    """取路径里的 {item_id} 并转整数。"""
    try:
        return int(request.match_info["item_id"])
    except (KeyError, ValueError) as exc:
        raise ApiError(400, "item_id 必须是整数") from exc


# ---------------------------------------------------------------------------
# HA 传感器同步：写操作之后异步推，不拖慢响应
# ---------------------------------------------------------------------------


async def _safe_push(cfg: Any, stats: dict[str, Any]) -> None:
    """包一层 try，保证后台任务失败不会变成 "Task exception was never retrieved"。"""
    try:
        await ha_bridge.push_states(cfg, stats)
    except Exception:
        log.warning("HA sync failed", exc_info=True)


def _queue_push(request: web.Request) -> None:
    """写操作后异步同步传感器，不阻塞响应。没配 HA 时 push_states 会自己跳过。"""
    try:
        stats = service.build_stats(_cfg(request))
        asyncio.create_task(_safe_push(_cfg(request), stats))
    except Exception:
        log.warning("build stats for HA push failed", exc_info=True)


# ---------------------------------------------------------------------------
# 健康检查（HA 的 watchdog 会打 /health）
# ---------------------------------------------------------------------------


async def health(_: web.Request) -> web.Response:
    """存活探针：进程还在就回 200，不碰数据库。"""
    return web.json_response({"status": "ok"})


async def ready(request: web.Request) -> web.Response:
    """就绪探针：能连上数据库才算就绪。"""
    with db.connect(_cfg(request).db_path) as conn:
        conn.execute("SELECT 1")
    return web.json_response({"status": "ready"})


# ---------------------------------------------------------------------------
# 清单 CRUD
# ---------------------------------------------------------------------------


async def list_items(request: web.Request) -> web.Response:
    """
    GET /api/items?filter=active&q=牛奶&group=2&ingredient=5&ingredient_kind=蔬菜

    filter    : active | soon | expired | used | tossed
    q         : 名称 / 条码 / 位置模糊搜索
    group     : all | none | 分组 id
    ingredient: all | none | 食材 id（侧栏「食材」段点某个食材时用）
    ingredient_kind: all | none | 食材大类（侧栏「食材」段点大类时用）
    """
    items = service.list_items(
        _cfg(request),
        filter_key=request.query.get("filter", "active"),
        keyword=request.query.get("q", ""),
        group=request.query.get("group", "all"),
        ingredient=request.query.get("ingredient", "all"),
        ingredient_kind=request.query.get("ingredient_kind", "all"),
    )
    return web.json_response(items)


async def get_item(request: web.Request) -> web.Response:
    """GET /api/items/{id} —— 编辑页回填表单用。"""
    return web.json_response(service.get_item(_cfg(request), _item_id(request)))


async def create_item(request: web.Request) -> web.Response:
    """POST /api/items —— 新建，成功返回 201 + 完整记录。"""
    item = service.create_item(_cfg(request), await _json(request))
    _queue_push(request)
    return web.json_response(item, status=201)


async def update_item(request: web.Request) -> web.Response:
    """PUT / PATCH /api/items/{id} —— 两个动词共用，语义都是"只改传来的字段"。"""
    item = service.update_item(_cfg(request), _item_id(request), await _json(request))
    _queue_push(request)
    return web.json_response(item)


async def delete_item(request: web.Request) -> web.Response:
    """
    DELETE /api/items/{id} —— 删到回收站，返回 {deleted, trash_id, name}。

    不是 204 了：前端要拿 trash_id 做 5 秒撤销。
    """
    result = service.delete_item(_cfg(request), _item_id(request))
    _queue_push(request)
    return web.json_response(result)


async def consume_item(request: web.Request) -> web.Response:
    """POST /api/items/{id}/out —— 首页卡片快捷出库，扣指定批次。"""
    result = service.consume_item(_cfg(request), _item_id(request), await _json(request))
    _queue_push(request)
    return web.json_response(result)


async def undo_consume(request: web.Request) -> web.Response:
    """POST /api/logs/{log_id}/undo —— 撤销一次快捷出库。"""
    try:
        log_id = int(request.match_info["log_id"])
    except (KeyError, ValueError) as exc:
        raise ApiError(400, "log_id 必须是整数") from exc
    result = service.undo_consume(_cfg(request), log_id)
    _queue_push(request)
    return web.json_response(result)


async def list_trash(request: web.Request) -> web.Response:
    """GET /api/trash —— 回收站列表，设置页展开时拉一次。"""
    return web.json_response({"items": service.list_trash(_cfg(request))})


async def restore_item(request: web.Request) -> web.Response:
    """POST /api/trash/{trash_id}/restore —— 撤销删除，返回恢复后的 {id, name}。"""
    try:
        trash_id = int(request.match_info["trash_id"])
    except (KeyError, ValueError) as exc:
        raise ApiError(400, "trash_id 必须是整数") from exc
    result = service.restore_item(_cfg(request), trash_id)
    _queue_push(request)
    return web.json_response(result)


# ---------------------------------------------------------------------------
# 分组：左侧栏用
# ---------------------------------------------------------------------------


def _group_id(request: web.Request) -> int:
    try:
        return int(request.match_info["group_id"])
    except (KeyError, ValueError) as exc:
        raise ApiError(400, "group_id 必须是整数") from exc


async def list_groups(request: web.Request) -> web.Response:
    """GET /api/groups —— {groups: [{id,name,sort,count}], ungrouped: n}"""
    return web.json_response(service.list_groups(_cfg(request)))


async def create_group(request: web.Request) -> web.Response:
    """POST /api/groups —— 新建，201 + 分组。"""
    group = service.create_group(_cfg(request), await _json(request))
    return web.json_response(group, status=201)


async def update_group(request: web.Request) -> web.Response:
    """PATCH /api/groups/{id} —— 改名。"""
    group = service.rename_group(_cfg(request), _group_id(request), await _json(request))
    return web.json_response(group)


async def delete_group(request: web.Request) -> web.Response:
    """DELETE /api/groups/{id} —— 组内条目移到未分组，返回 {deleted, moved}。"""
    result = service.delete_group(_cfg(request), _group_id(request))
    _queue_push(request)
    return web.json_response(result)


# ---------------------------------------------------------------------------
# 统计与备份
# ---------------------------------------------------------------------------


async def get_stats(request: web.Request) -> web.Response:
    """GET /api/stats —— 统计页和 HA 传感器共用同一份口径。"""
    return web.json_response(service.build_stats(_cfg(request)))


async def get_report(request: web.Request) -> web.Response:
    """
    GET /api/stats/report?days=30 —— 统计页的图表数据。

    和 /api/stats 分开：那个是 HA 传感器在轮询的稳定四数字，
    这里的字段会随图表改，混在一起每次改图都得担心传感器。
    """
    raw = request.query.get("days", "30").strip()
    try:
        days = int(raw)
    except ValueError as exc:
        raise ApiError(400, "days 必须是整数") from exc
    if days <= 0:
        raise ApiError(400, "days 必须是正数")
    return web.json_response(service.build_report(_cfg(request), days))


async def get_ingredient_report(request: web.Request) -> web.Response:
    """
    GET /api/stats/ingredient-report?days=30 —— 统计页「食材统计」的图表数据。

    和商品报表口径分开：按食材归属聚合消耗、大类占比、临期食材数。
    流水靠 item/sku 归属 + 名称别名回溯到食材，历史流水也能归类。
    """
    raw = request.query.get("days", "30").strip()
    try:
        days = int(raw)
    except ValueError as exc:
        raise ApiError(400, "days 必须是整数") from exc
    if days <= 0:
        raise ApiError(400, "days 必须是正数")
    return web.json_response(service.build_ingredient_report(_cfg(request), days))


async def export_items(request: web.Request) -> web.Response:
    """
    GET /api/export —— 带 Content-Disposition，浏览器直接下载 JSON。

    导的是整个库：items + skus + tags + sku_tags。只导 items 的话，
    换台机器恢复后批次上的 sku_id 全是悬空的。
    """
    body = json.dumps(service.export_all(_cfg(request)), ensure_ascii=False, indent=2)
    response = web.Response(text=body, content_type="application/json")
    response.headers["Content-Disposition"] = 'attachment; filename="expiry-backup.json"'
    return response


async def import_items(request: web.Request) -> web.Response:
    """POST /api/import —— 全量替换，返回 {imported: 条数}。"""
    result = service.import_all(_cfg(request), await _json(request))
    _queue_push(request)
    return web.json_response(result)


async def lookup(request: web.Request) -> web.Response:
    """GET /api/lookup?barcode=xxx —— 按统一 SKU 条码或历史条码回填。"""
    barcode = request.query.get("barcode", "").strip()
    if not barcode:
        raise ApiError(400, "缺少 barcode 参数")
    return web.json_response(service.lookup(_cfg(request), barcode))


async def barcode_providers(request: web.Request) -> web.Response:
    """GET /api/barcode/providers —— 第三方识别服务列表与当前状态（不含密钥）。"""
    return web.json_response(service.barcode_providers(_cfg(request)))


async def barcode_lookup(request: web.Request) -> web.Response:
    """
    GET /api/barcode/lookup?barcode=xxx&provider=showapi —— 第三方识别。

    未配置或适配器未接入时也回 200，带 found=false 与 message，
    前端直接把 message 展示在按钮下方；provider 不传就用配置里的默认值。
    """
    barcode = request.query.get("barcode", "").strip()
    if not barcode:
        raise ApiError(400, "缺少 barcode 参数")
    provider = request.query.get("provider", "").strip()
    return web.json_response(service.lookup_barcode_external(_cfg(request), barcode, provider))


# ---------------------------------------------------------------------------
# 商品档案 + 库存加减：扫码流程的主干
# ---------------------------------------------------------------------------


def _sku_id(request: web.Request) -> int:
    try:
        return int(request.match_info["sku_id"])
    except (KeyError, ValueError) as exc:
        raise ApiError(400, "sku_id 必须是整数") from exc


def _query_id(request: web.Request, name: str) -> int:
    """取 ?xxx= 这类查询参数并转成正整数，非法值统一报 400。"""
    raw = request.query.get(name, "").strip()
    if not raw:
        return 0
    try:
        value = int(raw)
    except ValueError as exc:
        raise ApiError(400, f"{name} 必须是整数 id") from exc
    return value if value > 0 else 0


async def list_skus(request: web.Request) -> web.Response:
    """GET /api/skus?q=牛奶&tag=3&brand=2 —— 商品库列表；tag / brand 传 id 筛。"""
    return web.json_response(
        service.list_skus(
            _cfg(request),
            request.query.get("q", ""),
            _query_id(request, "tag"),
            _query_id(request, "brand"),
        )
    )


async def sku_suggest(request: web.Request) -> web.Response:
    """
    GET /api/skus/suggest?q=薯片 —— 录入页名称联想。

    输入时按名字模糊找已有商品档案（最多 8 条），前端选中后自动补全
    单位 / 位置 / 分组 / 分类 / 食材。q 为空返回 []。
    """
    limit = request.query.get("limit", "8")
    try:
        n = int(limit)
    except ValueError:
        raise ApiError(400, "limit 必须是整数") from None
    return web.json_response(service.suggest_skus(_cfg(request), request.query.get("q", ""), n))


async def get_sku(request: web.Request) -> web.Response:
    """GET /api/skus/{id} —— 编辑页回填。?batches=all 时连吃掉/扔掉的批次一起返回。"""
    return web.json_response(
        service.get_sku(_cfg(request), _sku_id(request), request.query.get("batches") == "all")
    )


async def find_sku(request: web.Request) -> web.Response:
    """
    GET /api/skus/code/{code} —— 扫码后按商品条码定位商品。

    扫到不存在的码返回 404，前端据此提示"还没有这个商品"。
    """
    return web.json_response(service.find_sku_by_code(_cfg(request), request.match_info["code"]))


async def create_sku(request: web.Request) -> web.Response:
    """POST /api/skus —— 新建商品档案；code 就是包装条码，不再自动生成自建码。"""
    sku = service.create_sku(_cfg(request), await _json(request))
    return web.json_response(sku, status=201)


async def update_sku(request: web.Request) -> web.Response:
    """PUT / PATCH /api/skus/{id} —— 只改传来的字段。"""
    sku = service.update_sku(_cfg(request), _sku_id(request), await _json(request))
    return web.json_response(sku)


async def delete_sku(request: web.Request) -> web.Response:
    """DELETE /api/skus/{id} —— 有库存会 400，返回 {deleted, detached}。"""
    return web.json_response(service.delete_sku(_cfg(request), _sku_id(request)))


async def adjust_stock(request: web.Request) -> web.Response:
    """
    POST /api/skus/{id}/stock —— 入库 / 出库。

    请求体（delta=1 入库）：
        {"delta": 1, "qty": 1,
         "added_on": "2026-12-01",     -- 购买日期，不传为今天
         "expire_on": "2026-12-31",    -- 到期日，不传按 购买日 + 保质期
         "produced_on": "2026-10-01"}  -- 生产日期，选填
    请求体（delta=-1 出库）：
        {"delta": -1, "qty": 1, "reason": "used" | "tossed"}
    """
    result = service.adjust_stock(_cfg(request), _sku_id(request), await _json(request))
    _queue_push(request)
    return web.json_response(result)


async def sku_qr(request: web.Request) -> web.Response:
    """GET /api/skus/{id}/qr.svg —— 商品条码二维码，矢量图，可直接打印。"""
    sku = service.get_sku(_cfg(request), _sku_id(request))
    if not sku.get("code"):
        raise ApiError(400, "这个商品还没有条码，填上包装条码后再打印二维码")
    body = qr.svg_bytes(str(sku["code"]))
    return web.Response(
        body=body,
        content_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


# ---------------------------------------------------------------------------
# 标签：商品库的多选描述，侧栏第二段
# ---------------------------------------------------------------------------


def _tag_id(request: web.Request) -> int:
    try:
        return int(request.match_info["tag_id"])
    except (KeyError, ValueError) as exc:
        raise ApiError(400, "tag_id 必须是整数") from exc


async def list_tags(request: web.Request) -> web.Response:
    """GET /api/tags —— {tags: [{id,name,sort,count}], total: 商品总数}"""
    return web.json_response(service.list_tags(_cfg(request)))


async def create_tag(request: web.Request) -> web.Response:
    """POST /api/tags —— 新建，重名直接返回已有的那个。"""
    tag = service.create_tag(_cfg(request), await _json(request))
    return web.json_response(tag, status=201)


async def update_tag(request: web.Request) -> web.Response:
    """PATCH /api/tags/{id} —— 改名。"""
    tag = service.rename_tag(_cfg(request), _tag_id(request), await _json(request))
    return web.json_response(tag)


async def delete_tag(request: web.Request) -> web.Response:
    """DELETE /api/tags/{id} —— 只解除关联，返回 {deleted, unlinked}。"""
    return web.json_response(service.delete_tag(_cfg(request), _tag_id(request)))


async def tag_skus(request: web.Request) -> web.Response:
    """
    POST /api/tags/{id}/skus —— 批量打标签。

    请求：{sku_ids: [1,2,3], action: "add" | "remove"}
    返回：{tag_id, action, affected: 实际变化条数, count: 标签现有关联数}
    """
    return web.json_response(
        service.tag_skus(_cfg(request), _tag_id(request), await _json(request))
    )


# ---------------------------------------------------------------------------
# 品牌：商品归属方，品牌自己还有分类（侧栏按分类分组显示）
# ---------------------------------------------------------------------------


def _brand_id(request: web.Request) -> int:
    try:
        return int(request.match_info["brand_id"])
    except (KeyError, ValueError) as exc:
        raise ApiError(400, "brand_id 必须是整数") from exc


async def list_brands(request: web.Request) -> web.Response:
    """GET /api/brands —— {brands: [{id,name,category,count}], total}"""
    return web.json_response(service.list_brands(_cfg(request)))


async def create_brand(request: web.Request) -> web.Response:
    """POST /api/brands —— 重名直接返回已有的那个（顺手补分类）。"""
    brand = service.create_brand(_cfg(request), await _json(request))
    return web.json_response(brand, status=201)


async def update_brand(request: web.Request) -> web.Response:
    """PATCH /api/brands/{id} —— 改名 / 改品牌分类。"""
    brand = service.update_brand(_cfg(request), _brand_id(request), await _json(request))
    return web.json_response(brand)


async def delete_brand(request: web.Request) -> web.Response:
    """DELETE /api/brands/{id} —— 商品变「无品牌」，返回 {deleted, detached}。"""
    return web.json_response(service.delete_brand(_cfg(request), _brand_id(request)))


# ---------------------------------------------------------------------------
# 食材：受限词表，商品和批次挂一个，食记按它判断能不能做菜
# ---------------------------------------------------------------------------


def _ingredient_id(request: web.Request) -> int:
    try:
        return int(request.match_info["ingredient_id"])
    except (KeyError, ValueError) as exc:
        raise ApiError(400, "ingredient_id 必须是整数") from exc


async def get_ui_config(request: web.Request) -> web.Response:
    """GET /api/config —— 前端只读配置：{soon_days}，进度条按同一临期口径显示。"""
    return web.json_response(service.ui_config(_cfg(request)))


# ---------------------------------------------------------------------------
# 到期提醒设置（通过 HA 通知）
# ---------------------------------------------------------------------------


async def get_notify_settings(request: web.Request) -> web.Response:
    """GET /api/notify/settings —— 提醒开关、提前天数、HA 是否连通、上次通知日期。"""
    return web.json_response(service.get_notify_settings(_cfg(request)))


async def put_notify_settings(request: web.Request) -> web.Response:
    """PUT /api/notify/settings —— 保存 {enabled?, days?}，保存后立刻触发一次检查。"""
    cfg = _cfg(request)
    result = service.update_notify_settings(cfg, await _json(request))
    # 刚打开提醒 / 改小天数时，今天还没发过就马上发一条，不用等下一轮轮询
    notifier.trigger_check(cfg)
    return web.json_response(result)


async def test_notify(request: web.Request) -> web.Response:
    """POST /api/notify/test —— 立刻发一条测试通知，验证 HA 通知链路是否打通。"""
    cfg = _cfg(request)
    settings = service.get_notify_settings(cfg)
    title = "屯屯鼠 · 测试通知"
    message = (
        "通知链路已连通："
        f"以后会在商品到期前 {settings['days']} 天通过 HA 提醒你。"
    )
    result = await ha_bridge.send_notification(
        cfg, title, message, notification_id="tuntunshu_test"
    )
    return web.json_response(result)


async def list_ingredient_batches(request: web.Request) -> web.Response:
    """GET /api/ingredients/{id}/batches —— {ingredient, batches, stock}，批次按先到期先出。"""
    return web.json_response(
        service.list_ingredient_batches(_cfg(request), _ingredient_id(request))
    )


async def add_ingredient_batch(request: web.Request) -> web.Response:
    """POST /api/ingredients/{id}/batches —— 记一次购买批次。

    请求体：{added_on: 购买日(默认今天), expire_on, produced_on, qty, unit, location, note}
    到期日不填就是「未标到期」；保质期按包装自己填，不从食材名猜。
    """
    return web.json_response(
        service.add_ingredient_batch(
            _cfg(request), _ingredient_id(request), await _json(request)
        ),
        status=201,
    )


async def list_ingredients(request: web.Request) -> web.Response:
    """GET /api/ingredients —— {ingredients: [{id,name,kind,aliases,item_count,sku_count}], kinds}"""
    return web.json_response(service.list_ingredients(_cfg(request)))


async def create_ingredient(request: web.Request) -> web.Response:
    """POST /api/ingredients —— 同名返回已有的那条（created=false，200），不报错。"""
    ingredient = service.create_ingredient(_cfg(request), await _json(request))
    return web.json_response(ingredient, status=201 if ingredient.get("created") else 200)


async def update_ingredient(request: web.Request) -> web.Response:
    """PATCH /api/ingredients/{id} —— 改名 / 换大类 / 改别名。"""
    ingredient = service.update_ingredient(
        _cfg(request), _ingredient_id(request), await _json(request)
    )
    return web.json_response(ingredient)


async def delete_ingredient(request: web.Request) -> web.Response:
    """DELETE /api/ingredients/{id} —— 还有记录在用时 409。"""
    return web.json_response(
        service.delete_ingredient(_cfg(request), _ingredient_id(request))
    )


async def auto_assign_ingredients(request: web.Request) -> web.Response:
    """
    POST /api/ingredients/auto-assign —— 按名称给未归类的记录挂食材。

    请求：{"apply": false} 只试算；true 才写库。返回 matched / ambiguous / examples。
    """
    return web.json_response(
        service.auto_assign_ingredients(_cfg(request), await _json(request))
    )


# ---------------------------------------------------------------------------
# 分类 / 位置候选字典
# ---------------------------------------------------------------------------


def _option_id(request: web.Request) -> int:
    try:
        return int(request.match_info["option_id"])
    except (KeyError, ValueError) as exc:
        raise ApiError(400, "option_id 必须是整数") from exc


async def list_options(request: web.Request) -> web.Response:
    """GET /api/options —— {categories: [...], locations: [...]}，各自带引用数。"""
    return web.json_response(service.list_options(_cfg(request)))


async def create_option(request: web.Request) -> web.Response:
    """POST /api/options —— 重名直接返回已有的那条。"""
    option = service.create_option(_cfg(request), await _json(request))
    return web.json_response(option, status=201)


async def update_option(request: web.Request) -> web.Response:
    """PATCH /api/options/{id} —— 改名，连带把记录上的同名文本一起改。"""
    option = service.rename_option(_cfg(request), _option_id(request), await _json(request))
    return web.json_response(option)


async def delete_option(request: web.Request) -> web.Response:
    """DELETE /api/options/{id} —— 有记录在用时 409，不会悄悄抹掉分类。"""
    return web.json_response(service.delete_option(_cfg(request), _option_id(request)))


# ---------------------------------------------------------------------------
# 图片：请求体直接是图片字节，不用 multipart
# ---------------------------------------------------------------------------
#
# 为什么不用 multipart：前端只传一张图，没必要为它引一个表单解析；
# Content-Type 已经能说明格式，文件头再校验一次就够。
# 返回的 path 直接写进 skus.image，浏览器从 /media/xxx.jpg 取图。


async def upload_image(request: web.Request) -> web.Response:
    """POST /api/media —— 图片字节直传，返回 {path, bytes}。"""
    body = await request.read()
    result = service.save_image(_cfg(request), body, request.headers.get("Content-Type", ""))
    return web.json_response(result, status=201)


async def delete_image(request: web.Request) -> web.Response:
    """DELETE /api/media/{name} —— 删掉一张没人用的图（换图后清理用）。"""
    name = request.match_info.get("name", "")
    return web.json_response({"removed": service.delete_image(_cfg(request), f"/media/{name}")})


# ---------------------------------------------------------------------------
# 路由总表：加接口只改这里
# ---------------------------------------------------------------------------


def register(app: web.Application) -> None:
    """
    所有路由在此登记。

    注意顺序：app.py 会在这些之后注册静态资源的 catch-all，
    所以 /api/* 必须先挂上，否则会被 SPA fallback 吃掉。
    """
    router = app.router
    router.add_get("/health", health)
    router.add_get("/ready", ready)

    router.add_get("/api/items", list_items)
    router.add_get("/api/items/{item_id}", get_item)
    router.add_post("/api/items", create_item)
    router.add_put("/api/items/{item_id}", update_item)
    router.add_patch("/api/items/{item_id}", update_item)
    router.add_delete("/api/items/{item_id}", delete_item)
    # 快捷出库：扣卡片对应的那条批次，和「按商品 FEFO 出库」是两条入口
    router.add_post("/api/items/{item_id}/out", consume_item)
    router.add_post("/api/logs/{log_id}/undo", undo_consume)
    # 撤销删除。路径走 /api/trash 而不是 /api/items/{id}/restore：
    # 这时候 id 已经不在 items 里了，能查到的是回收站记录的 trash_id。
    router.add_get("/api/trash", list_trash)
    router.add_post("/api/trash/{trash_id}/restore", restore_item)

    router.add_get("/api/stats", get_stats)
    router.add_get("/api/stats/report", get_report)
    router.add_get("/api/stats/ingredient-report", get_ingredient_report)
    router.add_get("/api/config", get_ui_config)
    router.add_get("/api/notify/settings", get_notify_settings)
    router.add_put("/api/notify/settings", put_notify_settings)
    router.add_post("/api/notify/test", test_notify)
    router.add_get("/api/groups", list_groups)
    router.add_post("/api/groups", create_group)
    router.add_patch("/api/groups/{group_id}", update_group)
    router.add_delete("/api/groups/{group_id}", delete_group)
    router.add_get("/api/export", export_items)
    router.add_post("/api/import", import_items)
    router.add_get("/api/lookup", lookup)
    # 第三方条码识别：providers 看状态，lookup 按条码查商品信息（provider 可留口）
    router.add_get("/api/barcode/providers", barcode_providers)
    router.add_get("/api/barcode/lookup", barcode_lookup)

    # 商品档案：注意 /code/{code} 要写在 /{sku_id} 前面，
    # 否则 "code" 会被当成一个 sku_id 去转整数
    router.add_get("/api/skus", list_skus)
    router.add_post("/api/skus", create_sku)
    router.add_get("/api/skus/code/{code}", find_sku)
    # 联想路由必须排在 /api/skus/{sku_id} 前面，不然 "suggest" 会被当成 id 吃掉
    router.add_get("/api/skus/suggest", sku_suggest)
    router.add_get("/api/skus/{sku_id}", get_sku)
    router.add_put("/api/skus/{sku_id}", update_sku)
    router.add_patch("/api/skus/{sku_id}", update_sku)
    router.add_delete("/api/skus/{sku_id}", delete_sku)
    router.add_post("/api/skus/{sku_id}/stock", adjust_stock)
    router.add_get("/api/skus/{sku_id}/qr.svg", sku_qr)

    router.add_get("/api/tags", list_tags)
    router.add_post("/api/tags", create_tag)
    router.add_patch("/api/tags/{tag_id}", update_tag)
    router.add_delete("/api/tags/{tag_id}", delete_tag)
    # 批量打标签：/skus 这一段让路由跟上面的单标签操作区分开
    router.add_post("/api/tags/{tag_id}/skus", tag_skus)

    router.add_get("/api/brands", list_brands)
    router.add_post("/api/brands", create_brand)
    router.add_patch("/api/brands/{brand_id}", update_brand)
    router.add_delete("/api/brands/{brand_id}", delete_brand)

    # 食材：auto-assign 是固定路径，必须写在 /{ingredient_id} 之前（不同动词也一样，
    # 免得以后改成 GET 时被当成一个 id）
    router.add_get("/api/ingredients", list_ingredients)
    router.add_post("/api/ingredients", create_ingredient)
    router.add_post("/api/ingredients/auto-assign", auto_assign_ingredients)
    router.add_get("/api/ingredients/{ingredient_id}/batches", list_ingredient_batches)
    router.add_post("/api/ingredients/{ingredient_id}/batches", add_ingredient_batch)
    router.add_patch("/api/ingredients/{ingredient_id}", update_ingredient)
    router.add_delete("/api/ingredients/{ingredient_id}", delete_ingredient)

    router.add_get("/api/options", list_options)
    router.add_post("/api/options", create_option)
    router.add_patch("/api/options/{option_id}", update_option)
    router.add_delete("/api/options/{option_id}", delete_option)

    router.add_post("/api/media", upload_image)
    router.add_delete("/api/media/{name}", delete_image)
