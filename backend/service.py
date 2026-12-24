"""
业务层：输入校验、日期口径、数据组装。不依赖 aiohttp，方便单测。

【两条核心口径，改之前先想清楚】
1. "过期"不是数据库里的状态，而是用 expire_on 和今天现算的。
   状态字段只存 active / used / tossed，否则每天都要跑一遍 UPDATE，
   而且"状态"和"日期"两份口径迟早会对不上。
2. "今天"一律用 date.today()（本地时区）。
   不要用 datetime.utcnow() 或 toISOString()，早上 8 点前会差一天。

【加业务功能时】
- 新的校验规则 → _clean()
- 新的统计/派生值 → build_stats()
- 新的业务动作 → 在这里加函数，routes 只负责调用
"""

from __future__ import annotations

import json
import math
import re
import secrets
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import barcode_api
import db
import repository
from errors import ApiError

# 状态机：只有这三个真实状态，过期/临期都是算出来的
ALLOWED_STATUS = {"active", "used", "tossed"}
MAX_NAME_LEN = 80
MAX_QTY = 1_000_000
MAX_GROUP_NAME_LEN = 20
# 批量打标签一次最多选多少商品。家庭场景几百个撑死，设上限只为防误传大数组
MAX_BULK_SKUS = 500
MAX_SHELF_LIFE_DAYS = 3650
MAX_TAG_NAME_LEN = 12
MAX_SKU_TAGS = 8
MAX_BRAND_NAME_LEN = 24
MAX_BRAND_CATEGORY_LEN = 12
# 分类 / 位置的名字。比品牌名短一点就够（「速冻食品」「冰箱冷藏」都是 4 字）
MAX_OPTION_NAME_LEN = 20
# 食材名必须短且干净：「娃娃菜」3 字、「金针菇」3 字，超过 8 字基本是写成了商品名。
# 名字里不许有空格、标点、括号——食记那边是按这些词去对菜谱配料的，
# 多一个「（散装）」就永远对不上。
MAX_INGREDIENT_NAME_LEN = 8
MAX_INGREDIENT_ALIASES = 4
INGREDIENT_NAME_RE = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9]+$")
# 主图上限 5MB：前端已经压到 200KB 上下，留这个余量是防别的客户端直接怼原图
MAX_MEDIA_BYTES = 5 * 1024 * 1024
MEDIA_MIME_EXT = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}
# 商品图片只认这两种路径：本站上传的 /media/xxx，或者空（没图）
MEDIA_PATH_RE = re.compile(r"^/media/[A-Za-z0-9_-]{1,64}\.(jpg|png|webp)$")


# ---------------------------------------------------------------------------
# 时间口径
# ---------------------------------------------------------------------------


def today_str() -> str:
    """本地日期的 YYYY-MM-DD。全项目只在这里取"今天"。"""
    return date.today().isoformat()


def soon_until(today: str, soon_days: int) -> str:
    """临期窗口的右边界：今天 + soon_days 天。"""
    return (date.fromisoformat(today) + timedelta(days=soon_days)).isoformat()


def now_str() -> str:
    """带秒的本地时间戳，写 created_at / updated_at 用。"""
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 库存流水：所有「数量变了」的地方都必须经过这里
# ---------------------------------------------------------------------------
#
# 出库统计（趋势 / 分布 / 排行）全从 stock_logs 算，而 items 只留「现在还剩多少」。
# 所以任何扣减库存的代码路径都要记一笔，漏一处的后果是统计数字悄悄偏小。


def _record(conn: Any, source: dict[str, Any], qty: float, reason: str, stamp: str) -> int | None:
    """
    记一笔流水。source 是 items / skus 的一行，字段按需取。

    qty 的符号由调用方给：入库正、出库负。reason 取 in / used / tossed。
    返回流水 id（qty 为 0 时不记，返回 None），撤销出库要用。
    """
    if not qty:
        return None
    return repository.add_log(
        conn,
        {
            "sku_id": source.get("sku_id", 0),
            "item_id": source.get("id", 0),
            "name": source.get("name", ""),
            "category": source.get("category", ""),
            "group_id": source.get("group_id", 0),
            "qty": qty,
            "unit": source.get("unit", ""),
            "reason": reason,
            "day": stamp[:10],
            "created_at": stamp,
        },
    )


# ---------------------------------------------------------------------------
# 输入校验：所有写入都必须经过这里，不信任客户端
# ---------------------------------------------------------------------------


def _clean(payload: Any, *, partial: bool) -> dict[str, Any]:
    """
    校验并规格化请求体。

    partial=False：新建/导入，必填 name，其余字段补默认值；
    partial=True ：PATCH，只处理请求里出现的字段，不做补全。

    注意：这里遍历的是 repository.COLUMNS（可写字段白名单），
    所以新增字段只要进了 COLUMNS，就会自动参与校验和更新。
    """
    if not isinstance(payload, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")

    data: dict[str, Any] = {}
    for col in repository.COLUMNS:
        if col not in payload:
            continue
        value = payload[col]

        if col == "qty":
            try:
                qty = float(value)
            except (TypeError, ValueError) as exc:
                raise ApiError(400, "qty 必须是数字") from exc
            if qty < 0 or qty > MAX_QTY:
                raise ApiError(400, f"qty 需在 0 ~ {MAX_QTY} 之间")
            data[col] = qty
        elif col in ("expire_on", "produced_on", "added_on"):
            text = str(value or "").strip()
            if text:
                try:
                    date.fromisoformat(text)
                except ValueError as exc:
                    raise ApiError(400, f"{col} 必须是 YYYY-MM-DD") from exc
            data[col] = text
        elif col == "group_id":
            # 0 = 未分组。不在这里校验分组是否存在：删组时会把组内条目归零，
            # 前端下拉也只能选到已存在的组，多一次查询不值当。
            try:
                group_id = int(value)
            except (TypeError, ValueError) as exc:
                raise ApiError(400, "group_id 必须是整数") from exc
            if group_id < 0:
                raise ApiError(400, "group_id 不能为负")
            data[col] = group_id
        elif col == "sku_id":
            # 同上，0 = 手工散装录入，没关联商品档案
            try:
                sku_id = int(value)
            except (TypeError, ValueError) as exc:
                raise ApiError(400, "sku_id 必须是整数") from exc
            if sku_id < 0:
                raise ApiError(400, "sku_id 不能为负")
            data[col] = sku_id
        elif col == "ingredient_id":
            # 0 = 未归类。不校验食材是否存在：删食材会被「还有记录在用」拦住，
            # 前端下拉也只给已有食材，多一次查询不值当。
            try:
                ingredient_id = int(value or 0)
            except (TypeError, ValueError) as exc:
                raise ApiError(400, "ingredient_id 必须是整数") from exc
            if ingredient_id < 0:
                raise ApiError(400, "ingredient_id 不能为负")
            data[col] = ingredient_id
        elif col == "status":
            status = str(value or "").strip()
            if status not in ALLOWED_STATUS:
                raise ApiError(400, f"status 只能是 {sorted(ALLOWED_STATUS)}")
            data[col] = status
        elif col == "barcode":
            # 商品条码是 SKU 的统一标识：统一大写、去空格，空值表示没有条码
            data[col] = _normalize_code(value)
        else:
            data[col] = str(value or "").strip()

    if "name" in data and len(data["name"]) > MAX_NAME_LEN:
        raise ApiError(400, f"name 最长 {MAX_NAME_LEN} 字")

    # 新建时补齐缺省字段，保证 INSERT 不会缺列
    if not partial:
        if not data.get("name"):
            raise ApiError(400, "name 不能为空")
        data.setdefault("status", "active")
        data.setdefault("unit", "件")
        data.setdefault("qty", 1.0)
        for col in repository.COLUMNS:
            if col == "qty":
                data.setdefault(col, 1.0)
            elif col in ("group_id", "sku_id", "ingredient_id"):
                data.setdefault(col, 0)
            else:
                data.setdefault(col, "")

    return data


def _check_dates(data: dict[str, Any]) -> None:
    """
    生产日期不能晚于到期日。

    两个都填了才校验：只填到期日是正常用法（包装上常常只有到期日），
    只填生产日期也不会报错——用户可能正边填边改。
    """
    produced = str(data.get("produced_on") or "")
    expire = str(data.get("expire_on") or "")
    if produced and expire and produced > expire:
        raise ApiError(400, "生产日期不能晚于到期日")


# ---------------------------------------------------------------------------
# 清单读写
# ---------------------------------------------------------------------------


def parse_group(raw: str) -> int | None:
    """
    把查询参数 group 转成 group_id。

    all / 空 → None（不限分组）
    none / 0 → 0（只看未分组）
    纯数字   → 该分组 id
    """
    text = str(raw or "all").strip().lower()
    if text in {"", "all"}:
        return None
    if text in {"none", "0"}:
        return 0
    if not text.isdigit():
        raise ApiError(400, "group 只能是 all / none / 分组 id")
    return int(text)


def parse_ingredient(raw: str) -> int | None:
    """把查询参数 ingredient 转成 ingredient_id。语义和 parse_group 完全一致。"""
    text = str(raw or "all").strip().lower()
    if text in {"", "all"}:
        return None
    if text in {"none", "0"}:
        return 0
    if not text.isdigit():
        raise ApiError(400, "ingredient 只能是 all / none / 食材 id")
    return int(text)


def parse_ingredient_kind(raw: str) -> str | None:
    """
    把查询参数 ingredient_kind 转成大类的值。

    None = 不限；'none' = 食材没填大类；其余必须是 INGREDIENT_KINDS 里的那一档。
    和 ingredient 是两个维度：按大类和按单个食材互斥，前端切换时会清掉对方。
    """
    text = str(raw or "all").strip()
    if text in {"", "all"}:
        return None
    if text == "none":
        return "none"
    if text not in INGREDIENT_KINDS:
        raise ApiError(400, f"ingredient_kind 只能是 all / none / {'、'.join(INGREDIENT_KINDS)}")
    return text


def list_items(
    cfg: Any,
    filter_key: str,
    keyword: str,
    group: str = "all",
    ingredient: str = "all",
    ingredient_kind: str = "all",
) -> list[dict[str, Any]]:
    """按分组 + 食材 + 食材大类 + 筛选 + 关键词取清单。语义见 repository.list_items 注释。"""
    # all：不限状态，编辑页批次列表要连吃掉/扔掉的历史批一起编号
    if filter_key not in {"active", "used", "tossed", "soon", "expired", "all"}:
        raise ApiError(400, "filter 取值不合法")

    group_id = parse_group(group)
    ingredient_id = parse_ingredient(ingredient)
    kind = parse_ingredient_kind(ingredient_kind)
    today = today_str()
    with db.connect(cfg.db_path) as conn:
        rows = repository.list_items(
            conn,
            filter_key=filter_key,
            keyword=keyword.strip(),
            today=today,
            soon_until=soon_until(today, cfg.soon_days),
            group_id=group_id,
            ingredient_id=ingredient_id,
            ingredient_kind=kind,
        )
        # 标签是挂在商品档案上的，批次通过 sku_id 借过来展示。
        # 手工散装录入（sku_id = 0）没有标签，这里给空数组，前端不用判 undefined。
        sku_ids = sorted({int(row.get("sku_id") or 0) for row in rows} - {0})
        mapping = repository.tag_map(conn, sku_ids)
        for row in rows:
            row["tags"] = mapping.get(int(row.get("sku_id") or 0), [])
    return rows


def get_item(cfg: Any, item_id: int) -> dict[str, Any]:
    """
    取单条。编辑页靠它回填表单。

    为什么不让前端从清单里找：用户直接打开 /item/12 时清单可能还没加载，
    而清单默认只查 active，已吃掉/扔掉的条目根本不在里面。
    """
    with db.connect(cfg.db_path) as conn:
        row = repository.get_item(conn, item_id)
    if row is None:
        raise ApiError(404, "条目不存在")
    return row


def create_item(cfg: Any, payload: Any) -> dict[str, Any]:
    """
    新建物品批次。返回落库后的完整记录（带 id 和时间戳）。

    【统一 SKU：包装条码就是 SKU 的唯一标识，不再自动生成自建码】
    商品录入和扫码走同一套归并规则：
    - 带了商品条码：先按条码找 SKU（含老数据里批次上记过的条码别名）；
      命中就挂到它下面；没有就建一个 code=条码 的新档案。
    - 没带条码：按名称精确匹配已有档案；命中就挂过去，没有就建一个
      code 为空的档案（没有条码的商品也能分组，只是不能扫码定位）。
    同名但条码不同的商品不会被合并到同一个 SKU——条码优先。
    只在「手工录入没指定 sku_id」时归并；扫码入库本来就带档案，不重复建。
    """
    data = _clean(payload, partial=False)
    _check_dates(data)
    # 没填添加日期就记成今天：只填到期日时，进度条从这天开始算
    if not str(data.get("added_on") or ""):
        data["added_on"] = date.today().isoformat()
    # 新建就填 0 件，说明是"已经吃完"的记录，别留一条 0 件在库
    if float(data.get("qty") or 0) <= 1e-9 and str(data.get("status")) == "active":
        data["status"] = "used"
    stamp = now_str()
    data["created_at"] = stamp
    data["updated_at"] = stamp

    with db.connect(cfg.db_path) as conn:
        # 只有散装录入（sku_id=0）才尝试归并，避免覆盖调用方显式指定的档案
        if int(data.get("sku_id") or 0) == 0:
            name = str(data.get("name") or "")
            barcode = str(data.get("barcode") or "")
            sku = _find_sku_by_barcode(conn, barcode) if barcode else None

            if sku is None and name:
                by_name = repository.find_sku_by_name(conn, name)
                if by_name is not None:
                    existing_code = str(by_name.get("code") or "").strip()
                    # 同名且：没填条码 / 老档案还没绑条码 / 条码一致 → 才归并；
                    # 同名但条码不同说明是不同规格，按条码另建档案。
                    if not barcode or not existing_code or existing_code == barcode:
                        sku = by_name
                        if barcode and not existing_code:
                            repository.set_sku_code(conn, int(sku["id"]), barcode, stamp)
                            sku["code"] = barcode

            if sku is not None:
                sku_id = int(sku["id"])
                data["sku_id"] = sku_id
                if name:
                    repository.attach_same_name_items(conn, name, sku_id)
                if barcode:
                    repository.attach_same_barcode_items(conn, barcode, sku_id)
                # 批次上也记一份条码，清单搜索和历史 lookup 都能用
                if not data.get("barcode") and sku.get("code"):
                    data["barcode"] = str(sku["code"])
            else:
                # 顺手建一个档案：条码就是它的 code（没有条码就留空，绝不生成自建码）；
                # 继承这次录入的品类/单位/位置/食材/分组，保质期留 0——
                # 录入时到期日已经明确，不需要档案再推算。
                sku_data = {
                    "code": barcode,
                    "name": name,
                    "category": str(data.get("category") or ""),
                    "ingredient_id": int(data.get("ingredient_id") or 0),
                    "unit": str(data.get("unit") or "件"),
                    "location": str(data.get("location") or ""),
                    "group_id": int(data.get("group_id") or 0),
                    "shelf_life_days": 0,
                    "note": "",
                    "brand_id": 0,
                    "image": "",
                    "created_at": stamp,
                    "updated_at": stamp,
                }
                data["sku_id"] = repository.insert_sku(conn, sku_data)
                if name:
                    repository.attach_same_name_items(conn, name, int(data["sku_id"]))
                if barcode:
                    repository.attach_same_barcode_items(conn, barcode, int(data["sku_id"]))

        item_id = repository.insert_item(conn, data)
        created = repository.get_item(conn, item_id)
        # 手工录一条在库物品，也算一次入库，否则统计页的「入库」永远只有扫码来的
        if created is not None and created["status"] == "active" and float(created["qty"]) > 0:
            _record(conn, created, float(created["qty"]), "in", created["created_at"])
    assert created is not None
    return created


def update_item(cfg: Any, item_id: int, payload: Any) -> dict[str, Any]:
    """
    部分更新（PATCH 语义）：只覆盖请求里带的字段。

    实现上是"先读旧值、合并、再整行写回"，多一步查询换来
    不用为每个字段拼动态 SQL。
    """
    data = _clean(payload, partial=True)
    if not data:
        raise ApiError(400, "没有可更新的字段")

    stamp = now_str()
    with db.connect(cfg.db_path) as conn:
        existing = repository.get_item(conn, item_id)
        if existing is None:
            raise ApiError(404, "条目不存在")
        merged = {**existing, **data, "updated_at": stamp}
        _check_dates(merged)
        # 数量改成 0 就等于吃完了：自动归到「吃掉」。
        # 编辑页只改数量、改不到状态，原来会把 0 件条目留在「在库」里，
        # 用户看着像没保存成功。显式选了「扔掉」就尊重用户的选择。
        if float(merged.get("qty") or 0) <= 1e-9 and str(merged.get("status")) == "active":
            merged["status"] = "used"
        repository.update_item(conn, item_id, merged)
        updated = repository.get_item(conn, item_id)

        # 在编辑页把状态改成「吃掉 / 扔掉」，等价于一次出库，要记流水；
        # 改回在库就是撤销，记一笔入库把这笔补回来。
        before = str(existing["status"])
        after = str(merged["status"])
        if updated is not None and before == "active" and after in {"used", "tossed"}:
            _record(conn, updated, -abs(float(existing["qty"])), after, stamp)
        elif updated is not None and before in {"used", "tossed"} and after == "active":
            _record(conn, updated, abs(float(updated["qty"])), "in", stamp)
    assert updated is not None
    return updated


# 删除后进回收站。5 秒是界面上的撤销窗口，7 天是回收站寿命——
# 过了 5 秒用户还能通过接口找回，但界面不再提；超过 7 天启动时清掉。
TRASH_KEEP_DAYS = 7
# 回收站列表一次最多显示多少条。家庭场景删不了这么多，上限只为防前端一次拉整表
TRASH_LIST_LIMIT = 50

# 导入快照保留份数。导入是全量替换，留最近几份够回滚，不至于把磁盘塞满。
BACKUP_KEEP = 5

# 没被引用的图片超过这个时间才清。给「刚上传、还没点保存」留余地。
ORPHAN_MEDIA_MIN_AGE = 24 * 3600


def delete_item(cfg: Any, item_id: int) -> dict[str, Any]:
    """
    删除。先搬进回收站再删行，返回 trash_id 让前端做 5 秒撤销。

    回收站存整行 JSON：撤销时原样插回去，id 和创建时间都不变，
    流水里的 item_id 也就还对得上。
    """
    with db.connect(cfg.db_path) as conn:
        row = repository.get_item(conn, item_id)
        if row is None:
            raise ApiError(404, "条目不存在")
        # get_item 多带了 image / group_name 这些派生列，插回去时不要
        payload = {
            key: row[key]
            for key in ("id",) + repository.COLUMNS + ("created_at", "updated_at")
        }
        trash_id = repository.insert_trash(
            conn, json.dumps(payload, ensure_ascii=False), row["name"], now_str()
        )
        repository.delete_item(conn, item_id)
    return {"deleted": item_id, "trash_id": trash_id, "name": row["name"]}


def restore_item(cfg: Any, trash_id: int) -> dict[str, Any]:
    """
    从回收站捡回来。原 id 被新条目占用时换新 id 插入，内容不受影响。

    这种情况很少见（删除后新建了足够多的条目把 id 用满），但手动导入过
    带 id 的备份就可能撞上，所以不能让它 500。
    """
    with db.connect(cfg.db_path) as conn:
        entry = repository.get_trash(conn, trash_id)
        if entry is None:
            raise ApiError(404, "这条已不在回收站（可能已经清理）")
        data = json.loads(entry["payload"])
        try:
            repository.insert_item_with_id(conn, data)
        except sqlite3.IntegrityError:
            data.pop("id", None)
            data["id"] = repository.insert_item(conn, data)
        repository.delete_trash(conn, trash_id)
    return {"id": int(data["id"]), "name": str(data["name"])}


def list_trash(cfg: Any, limit: int = TRASH_LIST_LIMIT) -> list[dict[str, Any]]:
    """
    回收站列表，后删的在前，带「还有几天自动清理」。

    只返回名字、数量这些够认出来的字段，整行 payload（含备注）不外发。
    解析不了的脏 payload 也要显示出来——名字还留在 trash.name 上，
    总比整页 500 让用户以为数据没了强。
    """
    with db.connect(cfg.db_path) as conn:
        rows = repository.list_trash(conn, limit)

    now = datetime.now()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            data = json.loads(row["payload"])
        except (TypeError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        try:
            # 时间戳统一是 isoformat（带 T），早期记录里可能有空格分隔的，两种都认
            raw_ts = str(row["deleted_at"]).replace("T", " ")
            deleted = datetime.strptime(raw_ts, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            deleted = now
        # 启动清理是「超过 7 天」才删，所以这里向上取整，别显示成 0 天后还在
        left = TRASH_KEEP_DAYS - (now - deleted).total_seconds() / 86400
        out.append(
            {
                "trash_id": int(row["trash_id"]),
                "name": str(row["name"]),
                "qty": float(data.get("qty") or 0),
                "unit": str(data.get("unit") or ""),
                "category": str(data.get("category") or ""),
                "expire_on": str(data.get("expire_on") or ""),
                "deleted_at": str(row["deleted_at"]),
                "days_left": max(0, math.ceil(left)),
            }
        )
    return out


def purge_trash(cfg: Any) -> int:
    """清掉超过保留期的回收站记录。启动时跑，返回清了几条。"""
    cutoff = (datetime.now() - timedelta(days=TRASH_KEEP_DAYS)).isoformat(
        timespec="seconds"
    )
    with db.connect(cfg.db_path) as conn:
        return repository.purge_trash_before(conn, cutoff)


def snapshot_db(cfg: Any) -> str | None:
    """
    导入前整库快照，返回文件名。

    用 SQLite 的 backup API 而不是直接拷文件：WAL 模式下复制 .db 可能拿到
    半截事务，恢复出来是个坏库。backup API 拿到的是一致性快照。
    """
    source = Path(cfg.db_path)
    if not source.is_file():
        return None

    target_dir = source.parent / "backup"
    target_dir.mkdir(parents=True, exist_ok=True)
    # 精确到毫秒，避免同一秒连点两次导入时重名覆盖
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    target = target_dir / f"auto-{stamp}.db"

    src = sqlite3.connect(str(source))
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()

    for old in sorted(target_dir.glob("auto-*.db"))[:-BACKUP_KEEP]:
        old.unlink(missing_ok=True)
    return target.name


def clean_orphan_media(cfg: Any) -> int:
    """
    清掉没有任何商品引用、且超过一天的图片，返回删了几个。

    图片是选中就上传落盘、保存才写进 skus.image。用户选了图又取消编辑，
    文件就孤零零留在 data/media 里；不清理会越堆越多。
    一天的门槛是为了不误删「正在编辑、还没点保存」的那张。
    """
    root = media_root(cfg)
    if not root.is_dir():
        return 0

    with db.connect(cfg.db_path) as conn:
        used = {
            str(row[0]).rsplit("/", 1)[-1]
            for row in conn.execute("SELECT image FROM skus WHERE image != ''")
        }

    now = time.time()
    removed = 0
    for entry in root.iterdir():
        if not entry.is_file() or entry.name in used:
            continue
        try:
            if now - entry.stat().st_mtime < ORPHAN_MEDIA_MIN_AGE:
                continue
            entry.unlink()
            removed += 1
        except OSError:
            # 单个文件删不掉（占用 / 权限）就跳过，不影响启动
            continue
    return removed


# ---------------------------------------------------------------------------
# 分组：侧栏的增删改查
# ---------------------------------------------------------------------------


def _group_name(payload: Any) -> str:
    """分组名校验。接受 {"name": "x"} 或直接 "x" 两种请求体。"""
    raw = payload.get("name", "") if isinstance(payload, dict) else payload
    name = str(raw or "").strip()
    if not name:
        raise ApiError(400, "分组名不能为空")
    if len(name) > MAX_GROUP_NAME_LEN:
        raise ApiError(400, f"分组名最长 {MAX_GROUP_NAME_LEN} 字")
    return name


def list_groups(cfg: Any) -> dict[str, Any]:
    """侧栏数据：分组列表（带在库数量）+ 未分组数量。"""
    with db.connect(cfg.db_path) as conn:
        return {
            "groups": repository.list_groups(conn),
            "ungrouped": repository.count_ungrouped(conn),
        }


def create_group(cfg: Any, payload: Any) -> dict[str, Any]:
    """新建分组，追加到末尾。重名直接拒绝——侧栏上一堆同名分组没法用。"""
    name = _group_name(payload)
    with db.connect(cfg.db_path) as conn:
        if repository.find_group_by_name(conn, name) is not None:
            raise ApiError(400, "已有同名分组")
        group_id = repository.insert_group(
            conn, name, repository.max_sort(conn) + 1, now_str()
        )
        created = repository.get_group(conn, group_id)
    assert created is not None
    return {**created, "count": 0}


def rename_group(cfg: Any, group_id: int, payload: Any) -> dict[str, Any]:
    """重命名。物品存的是 group_id，改名不用动 items 表。"""
    name = _group_name(payload)
    with db.connect(cfg.db_path) as conn:
        if repository.get_group(conn, group_id) is None:
            raise ApiError(404, "分组不存在")
        if repository.find_group_by_name(conn, name, exclude_id=group_id) is not None:
            raise ApiError(400, "已有同名分组")
        repository.rename_group(conn, group_id, name)
        updated = repository.get_group(conn, group_id)
    assert updated is not None
    return updated


def delete_group(cfg: Any, group_id: int) -> dict[str, int]:
    """
    删除分组。组内物品不会被删，只是变成「未分组」——
    返回 moved 条数，前端可以提示"3 件物品已移到未分组"。
    """
    with db.connect(cfg.db_path) as conn:
        if repository.get_group(conn, group_id) is None:
            raise ApiError(404, "分组不存在")
        moved = repository.count_group_items(conn, group_id)
        repository.delete_group(conn, group_id)
    return {"deleted": group_id, "moved": moved}


# ---------------------------------------------------------------------------
# 商品档案（模板）：手动填写，一个商品一个码
# ---------------------------------------------------------------------------
#
# 为什么商品和条目要分两张表：
# 条目（items）是「一袋奶、两盒蛋」这种有保质期的实物，会吃掉会扔掉；
# 商品（skus）是「这个牌子的奶长什么样」的档案，长期存在、可复用。
# 扫码 +1 一次，就是按档案新建一条条目；扫码 -1 一次，就是按先到期先出扣掉一条。
#
# 统一 SKU：包装条码就是 SKU 的唯一标识，不再自动生成 GQ-XXXX 自建码。
# 有包装条码就用条码（EAN-13 / UPC / Code128 等，统一大写去空格）；
# 没有条码的商品（散装、自制）允许 code 为空，只是不能扫码定位。
# 老数据里已经存在的 GQ-XXXX / 自定义码继续有效，并可按批次上的条码别名反查。

SKU_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{1,31}$")


def _upper_code(raw: Any) -> str:
    """条码查询用的宽松归一化：去空格、转大写，不做格式校验。"""
    return str(raw or "").strip().upper().replace(" ", "")


def _normalize_code(raw: Any) -> str:
    """统一大写、去空格。空值返回空串（表示这件商品没有条码）。"""
    code = _upper_code(raw)
    if not code:
        return ""
    if not SKU_CODE_RE.match(code):
        raise ApiError(400, "商品条码只能是 2~32 位字母、数字或短横线")
    return code


def _clean_sku(payload: Any, *, partial: bool) -> dict[str, Any]:
    """商品档案的校验与规格化。规则和 _clean 保持一致，只是字段不同。"""
    if not isinstance(payload, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")

    data: dict[str, Any] = {}
    for col in repository.SKU_COLUMNS:
        if col not in payload:
            continue
        value = payload[col]

        if col == "shelf_life_days":
            try:
                days = int(value or 0)
            except (TypeError, ValueError) as exc:
                raise ApiError(400, "保质期天数必须是整数") from exc
            if days < 0 or days > MAX_SHELF_LIFE_DAYS:
                raise ApiError(400, f"保质期天数需在 0 ~ {MAX_SHELF_LIFE_DAYS} 之间")
            data[col] = days
        elif col in ("group_id", "brand_id", "ingredient_id"):
            try:
                target = int(value or 0)
            except (TypeError, ValueError) as exc:
                raise ApiError(400, f"{col} 必须是整数") from exc
            if target < 0:
                raise ApiError(400, f"{col} 不能为负")
            data[col] = target
        elif col == "image":
            # 只收本站上传接口发出来的路径，别让人往这里塞外站 URL 或 ../ 路径
            data[col] = _clean_media_path(value)
        elif col == "code":
            data[col] = _normalize_code(value)
        else:
            data[col] = str(value or "").strip()

    if "name" in data and len(data["name"]) > MAX_NAME_LEN:
        raise ApiError(400, f"名称最长 {MAX_NAME_LEN} 字")

    if not partial:
        if not data.get("name"):
            raise ApiError(400, "商品名称不能为空")
        data.setdefault("code", "")
        data.setdefault("unit", "件")
        data.setdefault("group_id", 0)
        data.setdefault("shelf_life_days", 0)
        for col in repository.SKU_COLUMNS:
            data.setdefault(
                col,
                0 if col in ("group_id", "shelf_life_days", "brand_id", "ingredient_id") else "",
            )

    return data


def list_skus(
    cfg: Any, keyword: str = "", tag_id: int = 0, brand_id: int = 0
) -> list[dict[str, Any]]:
    """商品库列表，带在库数量 / 批次数 / 最近到期日 / 标签 / 品牌。"""
    with db.connect(cfg.db_path) as conn:
        return repository.list_skus(conn, keyword.strip(), tag_id, brand_id)


def suggest_skus(cfg: Any, keyword: str, limit: int = 8) -> list[dict[str, Any]]:
    """
    录入页名称联想。keyword 空就返回空（前端不打这请求）；
    limit 收在 1..20，防呆。
    """
    kw = str(keyword or "").strip()
    if not kw:
        return []
    limit = max(1, min(int(limit), 20))
    with db.connect(cfg.db_path) as conn:
        return repository.find_sku_suggestions(conn, kw, limit)


def get_sku(cfg: Any, sku_id: int, all_batches: bool = False) -> dict[str, Any]:
    """单条商品 + 批次（按先到期先出排好），编辑页和二维码接口共用。

    all_batches=True 时吃掉/扔掉的批次也带上：编辑页要给全部批次按添加时间
    编号、每批单独改状态，只回在库的话编号对不上。
    """
    with db.connect(cfg.db_path) as conn:
        row = repository.get_sku(conn, sku_id)
        if row is None:
            raise ApiError(404, "商品不存在")
        row["items"] = repository.sku_batches(conn, sku_id, only_active=not all_batches)
    return row


def _find_sku_by_barcode(conn: Any, code: str) -> dict[str, Any] | None:
    """
    统一按条码找 SKU：
    1. 先匹配 skus.code（新数据的 SKU 标识就是包装条码）；
    2. 老数据里 SKU 还是 GQ-XXXX 自建码、但批次上记过包装条码的，
       按 items.barcode 反查它挂的 SKU——扫码和手机录入都能落到同一档。
    """
    row = repository.get_sku_by_code(conn, code)
    if row is not None:
        return row
    return repository.get_sku_by_item_barcode(conn, code)


def find_sku_by_code(cfg: Any, raw_code: str) -> dict[str, Any]:
    """
    扫码定位入口。返回商品 + 在库批次（按先到期先出排好），
    扫码页拿到就能直接展示"库存几件、最早哪天到期"。
    """
    code = _normalize_code(raw_code)
    if not code:
        raise ApiError(400, "缺少商品条码")
    with db.connect(cfg.db_path) as conn:
        row = _find_sku_by_barcode(conn, code)
        if row is None:
            raise ApiError(404, f"没有这个商品条码：{code}")
        row["items"] = repository.sku_batches(conn, int(row["id"]))
    return row


def _clean_tags(payload: Any) -> list[str]:
    """
    商品标签校验。接受 ["早餐", "孩子爱喝"]，也容忍逗号分隔的字符串。

    去空、去重（保留首次出现的顺序）。数量上限 8 个、每个 12 字——
    标签是给筛选用的，一屏放得下才有意义。
    """
    raw = payload.get("tags", []) if isinstance(payload, dict) else []
    if isinstance(raw, str):
        raw = raw.replace("，", ",").split(",")
    if not isinstance(raw, list):
        raise ApiError(400, "tags 必须是数组")

    out: list[str] = []
    for item in raw:
        name = str(item or "").strip()
        if not name:
            continue
        if len(name) > MAX_TAG_NAME_LEN:
            raise ApiError(400, f"标签名最长 {MAX_TAG_NAME_LEN} 字")
        if name not in out:
            out.append(name)
    if len(out) > MAX_SKU_TAGS:
        raise ApiError(400, f"一个商品最多 {MAX_SKU_TAGS} 个标签")
    return out


def _resolve_tag_ids(conn: Any, names: list[str], stamp: str) -> list[int]:
    """
    标签名 → id，没有的就顺手建出来。

    这样录商品时可以直接敲「新到的」，不用先去侧栏建标签再回来选。
    新建时 sort 递增，保证侧栏顺序跟第一次出现的顺序一致。
    """
    ids: list[int] = []
    sort = repository.max_tag_sort(conn)
    for name in names:
        found = repository.find_tag_by_name(conn, name)
        if found is not None:
            ids.append(int(found["id"]))
            continue
        sort += 1
        ids.append(repository.insert_tag(conn, name, sort, stamp))
    return ids


def create_sku(cfg: Any, payload: Any) -> dict[str, Any]:
    """
    新建商品档案。code 就是包装条码，不再自动生成自建码；
    不传或传空表示这个商品没有条码（仍可手动入库、挂标签）。
    tags 里的新名字会自动建成标签。
    """
    data = _clean_sku(payload, partial=False)
    tags = _clean_tags(payload)
    stamp = now_str()
    data["created_at"] = stamp
    data["updated_at"] = stamp

    with db.connect(cfg.db_path) as conn:
        if data.get("code") and repository.find_sku_by_code(conn, data["code"]) is not None:
            raise ApiError(400, "这个商品条码已被占用")
        sku_id = repository.insert_sku(conn, data)
        if tags:
            repository.set_sku_tags(conn, sku_id, _resolve_tag_ids(conn, tags, stamp))
        created = repository.get_sku(conn, sku_id)
    assert created is not None
    return created


def update_sku(cfg: Any, sku_id: int, payload: Any) -> dict[str, Any]:
    """
    部分更新。改码时校验格式和重码。

    【tags 的语义】请求里带了 tags 才动标签（整份替换）；没带就保持原样。
    不这么做的话，在别处 PATCH 一个名字会把标签悄悄清空。
    """
    data = _clean_sku(payload, partial=True)
    tags_supplied = isinstance(payload, dict) and "tags" in payload
    tags = _clean_tags(payload) if tags_supplied else []
    if not data and not tags_supplied:
        raise ApiError(400, "没有可更新的字段")

    with db.connect(cfg.db_path) as conn:
        existing = repository.get_sku(conn, sku_id)
        if existing is None:
            raise ApiError(404, "商品不存在")
        if data.get("code"):
            if repository.find_sku_by_code(conn, data["code"], exclude_id=sku_id) is not None:
                raise ApiError(400, "这个商品条码已被占用")
        else:
            # 传了空码等于不改，别把条码清掉——条码是扫码定位的唯一入口
            data.pop("code", None)
        stamp = now_str()
        merged = {**existing, **data, "updated_at": stamp}
        repository.update_sku(conn, sku_id, merged)
        if tags_supplied:
            repository.set_sku_tags(conn, sku_id, _resolve_tag_ids(conn, tags, stamp))
        updated = repository.get_sku(conn, sku_id)

    # 换图/删图后把旧文件收拾掉。放在事务外面：文件删失败也不该回滚已保存的数据库
    old_image = str(existing.get("image") or "")
    if old_image and old_image != str(merged.get("image") or ""):
        delete_image(cfg, old_image)
    assert updated is not None
    return updated


def delete_sku(cfg: Any, sku_id: int) -> dict[str, int]:
    """
    删除商品档案。有在库数量直接拒绝——先出库再删，
    否则用户点一下删除就把一柜子东西从账上抹了。
    """
    with db.connect(cfg.db_path) as conn:
        existing = repository.get_sku(conn, sku_id)
        if existing is None:
            raise ApiError(404, "商品不存在")
        stock = repository.sku_stock(conn, sku_id)
        if stock > 0:
            raise ApiError(400, f"还有 {stock:g} 件在库，先出库再删商品")
        detached = repository.count_sku_items(conn, sku_id)
        repository.detach_sku_items(conn, sku_id)
        repository.clear_sku_tags(conn, sku_id)
        repository.delete_sku(conn, sku_id)

    # 图片跟着商品一起走，别在 media/ 里留一堆没人引用的孤儿文件
    old_image = str(existing.get("image") or "")
    if old_image:
        delete_image(cfg, old_image)
    return {"deleted": sku_id, "detached": detached}


# ---------------------------------------------------------------------------
# 商品主图：文件存磁盘，商品上只存路径
# ---------------------------------------------------------------------------
#
# 不塞数据库：一张图几百 KB，塞进 SQLite 之后每次查商品都会带着它，
# 备份和导入也会被撑爆。所以分成两半——路径进 skus.image，字节进 media/ 目录。
# media 目录放在库文件旁边（data/media），跟着 HA 的 /data 卷走，升级镜像不丢。


def media_root(cfg: Any) -> Path:
    """图片目录：和数据库同级。换 DB_PATH 时图片跟着换，不会指到别处。"""
    return Path(cfg.db_path).parent / "media"


def _clean_media_path(value: Any) -> str:
    """校验并归一化商品图片路径。空 = 没图；其他一律拒绝。"""
    path = str(value or "").strip()
    if not path:
        return ""
    if not MEDIA_PATH_RE.match(path):
        raise ApiError(400, "图片路径不合法，只能先用上传接口传图")
    return path


def _magic_ok(body: bytes, ext: str) -> bool:
    """看文件头，防止把 .exe 改名成 .jpg 传上来。"""
    if ext == "jpg":
        return body[:3] == b"\xff\xd8\xff"
    if ext == "png":
        return body[:8] == b"\x89PNG\r\n\x1a\n"
    if ext == "webp":
        return body[:4] == b"RIFF" and body[8:12] == b"WEBP"
    return False


def save_image(cfg: Any, body: bytes, content_type: str) -> dict[str, Any]:
    """
    存一张商品主图，返回可直接写进 skus.image 的路径。

    文件名用随机串而不是商品名：商品名有中文、有空格、还会改，
    用原名当文件名迟早撞上 URL 编码问题。
    """
    mime = (content_type or "").split(";")[0].strip().lower()
    ext = MEDIA_MIME_EXT.get(mime)
    if ext is None:
        raise ApiError(400, "只支持 JPG / PNG / WebP 图片")
    if not body:
        raise ApiError(400, "图片内容为空")
    if len(body) > MAX_MEDIA_BYTES:
        raise ApiError(413, f"图片不能超过 {MAX_MEDIA_BYTES // 1024 // 1024} MB")
    if not _magic_ok(body, ext):
        raise ApiError(400, "文件内容不像图片，换一张试试")

    name = f"{secrets.token_hex(8)}.{ext}"
    root = media_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_bytes(body)
    return {"path": f"/media/{name}", "bytes": len(body)}


def delete_image(cfg: Any, path: str) -> bool:
    """
    删文件。路径必须合法，且只按文件名取——不接受 ../ 之类的东西，
    否则一个删图的请求就能删到项目别处去。文件不在就当已经删过。
    """
    if not MEDIA_PATH_RE.match(path or ""):
        return False
    target = media_root(cfg) / path.rsplit("/", 1)[-1]
    if not target.is_file():
        return False
    target.unlink()
    return True


# ---------------------------------------------------------------------------
# 分类 / 位置的候选字典
#
# 为什么要有这张表：分类和位置一直是自由文本框，写「乳品」也写「乳制品」，
# 筛选和统计就裂成两组；手机上 datalist 还经常根本不弹候选，
# 用户看到的就是一个"改不动"的框。现在候选集中在一处维护，能建、能改名、能删。
#
# 为什么记录上还存文本、不改成 id：统计、导出、HA 传感器、旧备份全都按文本走，
# 换 id 是一次大迁移，收益却只有"改名"这一条——而改名在这一层同步一下就够了。
# ---------------------------------------------------------------------------

OPTION_KINDS = {"category": "分类", "location": "位置"}

# meta 表里的标记：默认候选种过了没有。有它才能区分「新库」和「用户删过某项」。
OPTIONS_SEED_KEY = "options_seed"

# 首次启动播种的常用值。收编库里已有值时会追加在后面，不会覆盖。
DEFAULT_OPTIONS: dict[str, tuple[str, ...]] = {
    "category": (
        "乳制品",
        "蔬菜",
        "水果",
        "肉类",
        "水产",
        "蛋类",
        "主食",
        "烘焙",
        "零食",
        "休闲零食",
        "冲饮",
        "饮料",
        "冷饮",
        "速冻食品",
        "冷冻海鲜",
        "冷冻",
        "调味",
        "生鲜",
        "日化",
        "药品",
    ),
    "location": (
        "冰箱冷藏",
        "冰箱冷冻",
        "橱柜",
        "储物间",
        "厨房台面",
        "阳台",
        "浴室",
        "药箱",
    ),
}


def _parse_option_kind(payload: Any) -> str:
    if not isinstance(payload, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")
    kind = str(payload.get("kind") or "").strip()
    if kind not in OPTION_KINDS:
        raise ApiError(400, "kind 只能是 category 或 location")
    return kind


def _parse_option_name(raw: Any) -> str:
    name = str(raw or "").strip()
    if not name:
        raise ApiError(400, "名称不能为空")
    if len(name) > MAX_OPTION_NAME_LEN:
        raise ApiError(400, f"名称最长 {MAX_OPTION_NAME_LEN} 字")
    return name


def sync_options(cfg: Any) -> dict[str, int]:
    """
    启动时把字典对齐一次：种默认值（只种一次）+ 收编库里已有但不在候选里的值。

    幂等，反复跑不会重复插。收编这一步每次都要跑——老用户库里可能有一堆手打的
    分类（冲饮、速冻食品…），不并进来，改成下拉之后他们反而选不到自己在用的值。

    默认候选只在**新库**种一次，靠 meta 里的 options_seed 判断。以前是每次启动
    补差集，结果是用户主动删掉的默认分类重启就复活，删了等于没删。
    """
    added = 0
    adopted = 0
    with db.connect(cfg.db_path) as conn:
        if repository.get_meta(conn, OPTIONS_SEED_KEY) is None:
            # 已经有候选却没有标记 = 从旧版本升上来的库。这种情况只写标记，
            # 不补默认值，避免把用户之前删掉的项又塞回去。
            if not repository.list_options(conn):
                for kind, names in DEFAULT_OPTIONS.items():
                    for name in names:
                        repository.insert_option(
                            conn,
                            kind,
                            name,
                            repository.max_option_sort(conn, kind) + 1,
                            now_str(),
                        )
                        added += 1
            repository.set_meta(conn, OPTIONS_SEED_KEY, "1")

        for kind in OPTION_KINDS:
            existing = {row["name"] for row in repository.list_options(conn, kind)}
            # distinct_option_values 按引用次数降序，常用的排在前面
            for row in repository.distinct_option_values(conn, kind):
                name = str(row["name"])
                if name in existing:
                    continue
                repository.insert_option(
                    conn, kind, name, repository.max_option_sort(conn, kind) + 1, now_str()
                )
                existing.add(name)
                adopted += 1

    return {"added": added, "adopted": adopted}


def list_options(cfg: Any) -> dict[str, list[dict[str, Any]]]:
    """录入页 / 商品档案页的下拉候选，带上各自被引用多少次。"""
    with db.connect(cfg.db_path) as conn:
        rows = repository.list_options(conn)
    return {
        "categories": [row for row in rows if row["kind"] == "category"],
        "locations": [row for row in rows if row["kind"] == "location"],
    }


def create_option(cfg: Any, payload: Any) -> dict[str, Any]:
    """
    新建候选。同名的直接返回已有的那条——
    编辑页里「＋新建」连点两下不该报错，也不该出现两条一样的。
    """
    kind = _parse_option_kind(payload)
    name = _parse_option_name(payload.get("name"))
    with db.connect(cfg.db_path) as conn:
        found = repository.find_option_by_name(conn, kind, name)
        if found is not None:
            return {
                "id": int(found["id"]),
                "kind": kind,
                "name": str(found["name"]),
                "count": repository.count_option_usage(conn, kind, str(found["name"])),
            }
        option_id = repository.insert_option(
            conn, kind, name, repository.max_option_sort(conn, kind) + 1, now_str()
        )
    return {"id": option_id, "kind": kind, "name": name, "count": 0}


def rename_option(cfg: Any, option_id: int, payload: Any) -> dict[str, Any]:
    """
    改名。字典和记录上的文本一起改——只改字典等于什么都没发生，
    因为 items / skus 存的是文本本身。
    """
    if not isinstance(payload, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")
    name = _parse_option_name(payload.get("name"))
    with db.connect(cfg.db_path) as conn:
        existing = repository.get_option(conn, option_id)
        if existing is None:
            raise ApiError(404, "这一项不存在")
        kind = str(existing["kind"])
        old = str(existing["name"])
        if name == old:
            return {
                "id": option_id,
                "kind": kind,
                "name": old,
                "count": repository.count_option_usage(conn, kind, old),
                "changed": 0,
            }
        if repository.find_option_by_name(conn, kind, name, exclude_id=option_id) is not None:
            raise ApiError(400, f"已经有「{name}」了")
        repository.update_option(conn, option_id, name)
        changed = repository.rename_option_values(conn, kind, old, name)
        count = repository.count_option_usage(conn, kind, name)
    return {"id": option_id, "kind": kind, "name": name, "count": count, "changed": changed}


def delete_option(cfg: Any, option_id: int) -> dict[str, Any]:
    """
    删候选。还有记录在用时直接拒绝：候选是「以后别再选它」，
    不是把这些记录上的分类抹掉——那等于悄悄改数据，用户下次看清单会发现分类没了。
    """
    with db.connect(cfg.db_path) as conn:
        existing = repository.get_option(conn, option_id)
        if existing is None:
            raise ApiError(404, "这一项不存在")
        kind = str(existing["kind"])
        name = str(existing["name"])
        usage = repository.count_option_usage(conn, kind, name)
        if usage:
            label = OPTION_KINDS[kind]
            raise ApiError(
                409, f"还有 {usage} 条记录在用这个{label}，先把它们改成别的{label}再删"
            )
        repository.delete_option(conn, option_id)
    return {"deleted": 1, "kind": kind, "name": name}


# ---------------------------------------------------------------------------
# 品牌：商品归属方，品牌自己再按分类归拢（侧栏按分类分组显示）
# ---------------------------------------------------------------------------


def _brand_fields(payload: Any, *, partial: bool) -> tuple[str, str]:
    """校验品牌名和分类。partial=True 时 name 可以不带（只改分类）。"""
    if not isinstance(payload, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")

    name = str(payload.get("name") or "").strip()
    category = str(payload.get("category") or "").strip()

    if not partial or "name" in payload:
        if not name:
            raise ApiError(400, "品牌名不能为空")
    if len(name) > MAX_BRAND_NAME_LEN:
        raise ApiError(400, f"品牌名最长 {MAX_BRAND_NAME_LEN} 字")
    if len(category) > MAX_BRAND_CATEGORY_LEN:
        raise ApiError(400, f"品牌分类最长 {MAX_BRAND_CATEGORY_LEN} 字")
    return name, category


def list_brands(cfg: Any) -> dict[str, Any]:
    """侧栏品牌段：品牌 + 各自商品档案数，另给一个商品总数。"""
    with db.connect(cfg.db_path) as conn:
        return {
            "brands": repository.list_brands(conn),
            "total": repository.count_skus(conn),
        }


def create_brand(cfg: Any, payload: Any) -> dict[str, Any]:
    """
    新建品牌。同名就返回已有的那条（顺手把分类补上，如果这次给了的话）——
    商品页里「新建品牌」连点两下不该报错。
    """
    name, category = _brand_fields(payload, partial=False)
    with db.connect(cfg.db_path) as conn:
        found = repository.find_brand_by_name(conn, name)
        if found is not None:
            # 同名已存在：把这次给的分类补上去（商品页里可能只填了名字）
            brand_id = int(found["id"])
            existing = repository.get_brand(conn, brand_id) or {}
            final_category = category or str(existing.get("category") or "")
            if final_category != str(existing.get("category") or ""):
                repository.update_brand(conn, brand_id, str(existing.get("name") or name), final_category)
            return {
                "id": brand_id,
                "name": str(existing.get("name") or name),
                "category": final_category,
                "count": repository.count_brand_skus(conn, brand_id),
            }
        brand_id = repository.insert_brand(
            conn, name, category, repository.max_brand_sort(conn) + 1, now_str()
        )
    return {"id": brand_id, "name": name, "category": category, "count": 0}


def update_brand(cfg: Any, brand_id: int, payload: Any) -> dict[str, Any]:
    """改名 / 改分类。商品上存的是 id，改完所有商品自动跟着变。"""
    name, category = _brand_fields(payload, partial=True)
    with db.connect(cfg.db_path) as conn:
        existing = repository.get_brand(conn, brand_id)
        if existing is None:
            raise ApiError(404, "品牌不存在")
        final_name = name or str(existing["name"])
        final_category = category if "category" in payload else str(existing["category"])
        clash = repository.find_brand_by_name(conn, final_name, exclude_id=brand_id)
        if clash is not None:
            raise ApiError(400, "已有同名品牌")
        repository.update_brand(conn, brand_id, final_name, final_category)
        count = repository.count_brand_skus(conn, brand_id)
    return {"id": brand_id, "name": final_name, "category": final_category, "count": count}


def delete_brand(cfg: Any, brand_id: int) -> dict[str, int]:
    """
    删品牌把商品上的 brand_id 归零，商品不删——品牌是归属维度，
    删掉品牌只该让商品变成「无品牌」，不该连带删商品。
    """
    with db.connect(cfg.db_path) as conn:
        if repository.get_brand(conn, brand_id) is None:
            raise ApiError(404, "品牌不存在")
        detached = repository.count_brand_skus(conn, brand_id)
        repository.delete_brand(conn, brand_id)
    return {"deleted": brand_id, "detached": detached}


# ---------------------------------------------------------------------------
# 食材：一份受限的词表，商品和批次挂一个，食记按它判断「这道菜能不能做」
# ---------------------------------------------------------------------------
#
# 三条约束都是刻意的：
# 1. **名字只能从这份表里选**：录入页是下拉不是文本框。写「鸡蛋」又写「鲜鸡蛋」，
#    食记那边就会把一道菜判成缺料——这件事只能靠词表统一，靠人自觉不现实。
# 2. **名字格式受限**：≤8 字，只允许汉字 / 字母 / 数字，不许空格、括号、标点。
#    菜谱配料写成「鸡蛋（约 2 个）」是常态，食材名里带括号就永远对不上。
# 3. **大类固定几档**：分得太细没人维护，太粗又起不到归类作用。
#
# 为什么记录上存 id：食材名要能改（「番茄」改成「西红柿」）而历史记录跟着变，
# 只存文本就得像 options 那样批量回写，容易漏。

INGREDIENT_KINDS = (
    "蛋奶",
    "蔬菜",
    "菌菇",
    "肉类",
    "水产",
    "主食",
    "豆制品",
    "水果",
    "干货",
    "其他",
)

# 首次启动的起步清单（name, kind, 别名）。
# 为什么要种：食材表是手动添加的，但空着的话「按名称自动归类」和食记联动都没法用，
# 用户得先手打几十个词才能看到效果。这里只给一份常见的起点，可以改、可以删。
# 别名是给菜谱用的：「西红柿 2 个」要能对上「番茄」。
DEFAULT_INGREDIENTS: tuple[tuple[str, str, str], ...] = (
    ("鸡蛋", "蛋奶", "蛋,土鸡蛋,鸡蛋液"),
    ("鸭蛋", "蛋奶", "咸鸭蛋"),
    ("牛奶", "蛋奶", "纯牛奶,鲜牛奶"),
    ("酸奶", "蛋奶", ""),
    ("黄油", "蛋奶", ""),
    ("奶酪", "蛋奶", "芝士,干酪"),
    ("淡奶油", "蛋奶", "奶油"),
    ("白菜", "蔬菜", "大白菜"),
    ("娃娃菜", "蔬菜", "小白菜"),
    ("生菜", "蔬菜", "油麦菜"),
    ("菠菜", "蔬菜", ""),
    ("油菜", "蔬菜", "青菜,小油菜"),
    ("芹菜", "蔬菜", "西芹"),
    ("韭菜", "蔬菜", ""),
    ("西兰花", "蔬菜", "西蓝花"),
    ("花菜", "蔬菜", "菜花"),
    ("土豆", "蔬菜", "马铃薯,洋芋"),
    ("胡萝卜", "蔬菜", ""),
    ("白萝卜", "蔬菜", "萝卜"),
    ("黄瓜", "蔬菜", ""),
    ("番茄", "蔬菜", "西红柿"),
    ("茄子", "蔬菜", ""),
    ("青椒", "蔬菜", "柿子椒"),
    ("尖椒", "蔬菜", "辣椒"),
    ("洋葱", "蔬菜", ""),
    ("南瓜", "蔬菜", ""),
    ("冬瓜", "蔬菜", ""),
    ("莲藕", "蔬菜", "藕"),
    ("玉米", "蔬菜", "玉米粒"),
    ("豆角", "蔬菜", "四季豆,豇豆"),
    ("山药", "蔬菜", ""),
    ("苦瓜", "蔬菜", ""),
    ("西葫芦", "蔬菜", ""),
    ("香菇", "菌菇", ""),
    ("蘑菇", "菌菇", "口蘑,平菇"),
    ("金针菇", "菌菇", ""),
    ("木耳", "菌菇", "黑木耳"),
    ("银耳", "菌菇", ""),
    ("猪肉", "肉类", "五花肉,里脊肉,猪里脊"),
    ("牛肉", "肉类", "牛腩,肥牛"),
    ("羊肉", "肉类", "羊肉片"),
    ("鸡肉", "肉类", "鸡腿,鸡胸,鸡翅"),
    ("排骨", "肉类", "猪排骨"),
    ("培根", "肉类", ""),
    ("火腿", "肉类", "火腿肠"),
    ("香肠", "肉类", "腊肠"),
    ("鱼", "水产", "鲈鱼,草鱼,鲫鱼,带鱼"),
    ("虾", "水产", "虾仁,基围虾"),
    ("蟹", "水产", "螃蟹"),
    ("蛤蜊", "水产", "花蛤"),
    ("大米", "主食", "香米,东北米"),
    ("面粉", "主食", "中筋面粉"),
    ("面条", "主食", "挂面,拉面"),
    ("馒头", "主食", ""),
    ("饺子皮", "主食", "馄饨皮"),
    ("面包", "主食", "吐司"),
    ("粉丝", "主食", "粉条,冬粉"),
    ("年糕", "主食", ""),
    ("豆腐", "豆制品", "嫩豆腐,老豆腐,北豆腐"),
    ("豆干", "豆制品", "香干"),
    ("腐竹", "豆制品", ""),
    ("豆浆", "豆制品", ""),
    ("苹果", "水果", ""),
    ("香蕉", "水果", ""),
    ("橙子", "水果", "橙,脐橙"),
    ("柠檬", "水果", ""),
    ("草莓", "水果", ""),
    ("西瓜", "水果", ""),
    ("葡萄", "水果", ""),
    ("梨", "水果", "雪梨"),
    ("紫菜", "干货", "海苔"),
    ("虾皮", "干货", ""),
    ("花生", "干货", "花生米"),
    ("芝麻", "干货", ""),
    ("红枣", "干货", "大枣"),
    ("枸杞", "干货", ""),
)

# meta 表里的标记：起步清单种过了没有。有了它，用户删掉的默认食材才不会重启复活。
INGREDIENTS_SEED_KEY = "ingredients_seed"


def _ingredient_text(raw: Any, *, label: str = "食材名") -> str:
    """食材名 / 别名的格式校验。规则见本节开头第 2 条。"""
    name = str(raw or "").strip()
    if not name:
        raise ApiError(400, f"{label}不能为空")
    if len(name) > MAX_INGREDIENT_NAME_LEN:
        raise ApiError(400, f"{label}最长 {MAX_INGREDIENT_NAME_LEN} 字，写具体食材而不是商品名")
    if not INGREDIENT_NAME_RE.match(name):
        raise ApiError(400, f"{label}只能是汉字、字母或数字，不要空格、括号和标点")
    return name


def _ingredient_aliases(raw: Any, name: str) -> list[str]:
    """别名：接受数组或逗号分隔的字符串。去空、去重、去掉和正名重复的。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = re.split(r"[,，、;；\s]+", raw)
    if not isinstance(raw, list):
        raise ApiError(400, "aliases 必须是数组或逗号分隔的字符串")
    out: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if not text:
            continue
        text = _ingredient_text(text, label="别名")
        if text == name or text in out:
            continue
        if len(out) >= MAX_INGREDIENT_ALIASES:
            raise ApiError(400, f"一个食材最多 {MAX_INGREDIENT_ALIASES} 个别名")
        out.append(text)
    return out


def _ingredient_kind(raw: Any) -> str:
    """大类只能是固定几档，留空 = 未分类（管理页排在最后）。"""
    kind = str(raw or "").strip()
    if kind and kind not in INGREDIENT_KINDS:
        raise ApiError(400, f"食材大类只能是：{'、'.join(INGREDIENT_KINDS)}")
    return kind


def ui_config(cfg: Any) -> dict[str, Any]:
    """
    前端只读配置。目前只有临期天数：进度条要不要画，必须跟清单页
    「临期」筛选同一个口径，不能让两个页面各自写死 3 天。
    """
    return {"soon_days": int(cfg.soon_days)}


# ---------------------------------------------------------------------------
# 到期提醒（HA 通知）
# ---------------------------------------------------------------------------
#
# 设置存在 meta 表里（不改表结构）：
# - notify_enabled   "1"/"0"，默认开
# - notify_days      "N"，0 = 到期当天，默认 3，最大 60
# - notify_last_on   上次成功通知的日期 YYYY-MM-DD，每天最多提醒一次
#
# 「离到期多久」口径：days_left <= notify_days（含已过期），
# 只算在库（status=active）且填了到期日的批次。

NOTIFY_ENABLED_KEY = "notify_enabled"
NOTIFY_DAYS_KEY = "notify_days"
NOTIFY_LAST_KEY = "notify_last_on"
NOTIFY_DEFAULT_DAYS = 3
NOTIFY_MAX_DAYS = 60
# 通知正文最多列几条，再多堆在手机上没人看
NOTIFY_MAX_LINES = 12


def get_notify_settings(cfg: Any) -> dict[str, Any]:
    """读取提醒设置，并带上 HA 是否连通等只读状态给设置页展示。"""
    with db.connect(cfg.db_path) as conn:
        enabled_raw = repository.get_meta(conn, NOTIFY_ENABLED_KEY)
        days_raw = repository.get_meta(conn, NOTIFY_DAYS_KEY)
        last_raw = repository.get_meta(conn, NOTIFY_LAST_KEY)

    enabled = True if enabled_raw is None else enabled_raw not in ("0", "false", "off")
    try:
        days = int(days_raw) if days_raw not in (None, "") else NOTIFY_DEFAULT_DAYS
    except (TypeError, ValueError):
        days = NOTIFY_DEFAULT_DAYS
    days = max(0, min(NOTIFY_MAX_DAYS, days))
    return {
        "enabled": enabled,
        "days": days,
        "ha_connected": bool(cfg.ha_enabled),
        "notify_service": getattr(cfg, "notify_service", "") or "",
        "last_notified_on": last_raw or "",
    }


def update_notify_settings(cfg: Any, data: Any) -> dict[str, Any]:
    """保存提醒开关 / 提前天数。只校验和写传进来的字段，其他保持原样。"""
    if not isinstance(data, dict):
        raise ApiError(400, "请求体必须是对象")
    updates: dict[str, str] = {}
    if "enabled" in data:
        enabled = data["enabled"]
        if not isinstance(enabled, bool):
            raise ApiError(400, "enabled 必须是 true 或 false")
        updates[NOTIFY_ENABLED_KEY] = "1" if enabled else "0"
    if "days" in data:
        raw = data["days"]
        if isinstance(raw, bool):
            raise ApiError(400, "days 必须是整数")
        try:
            days = int(raw)
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "days 必须是整数") from exc
        if not 0 <= days <= NOTIFY_MAX_DAYS:
            raise ApiError(400, f"days 需在 0 ~ {NOTIFY_MAX_DAYS} 之间")
        updates[NOTIFY_DAYS_KEY] = str(days)
    if updates:
        with db.connect(cfg.db_path) as conn:
            for key, value in updates.items():
                repository.set_meta(conn, key, value)
    return get_notify_settings(cfg)


def mark_notified(cfg: Any, day: str) -> None:
    """记下今天已经提醒过，避免同一天重复通知。"""
    with db.connect(cfg.db_path) as conn:
        repository.set_meta(conn, NOTIFY_LAST_KEY, day)


def expiry_digest(cfg: Any, days: int) -> dict[str, Any] | None:
    """
    汇总「提前 days 天内到期 + 已过期」的在库批次，拼成通知标题和正文。
    没有可提醒的返回 None。每个批次一行（同名多批都列出来，方便知道要处理几件）。
    """
    today = today_str()
    today_date = date.fromisoformat(today)
    until = soon_until(today, days)
    with db.connect(cfg.db_path) as conn:
        rows = conn.execute(
            "SELECT name, qty, unit, expire_on FROM items"
            " WHERE status = 'active' AND expire_on != '' AND expire_on <= ?"
            " ORDER BY expire_on ASC, id ASC",
            (until,),
        ).fetchall()

    if not rows:
        return None

    expired = 0
    lines: list[str] = []
    for row in rows:
        expire_on = str(row["expire_on"] or "")
        days_left = (date.fromisoformat(expire_on) - today_date).days
        if days_left < 0:
            expired += 1
            state = f"已过期 {-days_left} 天"
        elif days_left == 0:
            state = "今天到期"
        else:
            state = f"还剩 {days_left} 天"
        qty = float(row["qty"] or 0)
        qty_text = str(int(qty)) if qty == int(qty) else str(round(qty, 2))
        unit = str(row["unit"] or "")
        name = str(row["name"] or "")
        lines.append(f"· {name}（{qty_text} {unit}）{state}，{expire_on} 到期")

    shown = lines[:NOTIFY_MAX_LINES]
    hidden = len(lines) - len(shown)
    if hidden > 0:
        shown.append(f"…… 还有 {hidden} 条没列出")
    if days > 0:
        lead = f"以下 {len(rows)} 件商品已过期或将在 {days} 天内到期："
    else:
        lead = f"以下 {len(rows)} 件商品今天到期或已经过期："
    body = "\n".join([lead, *shown, "", "打开「屯屯鼠」查看完整清单。"])
    title = f"屯屯鼠到期提醒 · {len(rows)} 件"
    return {"title": title, "message": body, "count": len(rows), "expired": expired}


def list_ingredients(cfg: Any) -> dict[str, Any]:
    """
    食材表 + 每项的引用数。

    item_count 是在库批次数（侧栏「有几样东西」按它算），
    sku_count 是商品档案数（管理页显示「被多少商品用到」）。
    """
    with db.connect(cfg.db_path) as conn:
        rows = repository.list_ingredients(conn)
        untagged = repository.count_untagged_active(conn)
    # 大类按固定顺序排（蛋奶 → 蔬菜 → …），没归类的沉底；
    # 同一类里保持插入顺序，不要按中文名再排一次——用户是自己一个个加的
    order = {kind: index for index, kind in enumerate(INGREDIENT_KINDS)}
    rows.sort(key=lambda row: (order.get(str(row["kind"]), len(order)), int(row["sort"])))
    return {"ingredients": rows, "kinds": list(INGREDIENT_KINDS), "untagged": untagged}


def create_ingredient(cfg: Any, payload: Any) -> dict[str, Any]:
    """
    新建食材。同名的直接返回已有的那条（created=false）。

    为什么不报错：录入页的「＋新建食材」可能被连点两下，
    报个「已存在」纯属添堵；返回已有 id 让表单直接选中它更顺。
    """
    if not isinstance(payload, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")
    name = _ingredient_text(payload.get("name"))
    kind = _ingredient_kind(payload.get("kind"))
    aliases = _ingredient_aliases(payload.get("aliases"), name)
    unit = str(payload.get("unit") or "").strip()[:8]

    with db.connect(cfg.db_path) as conn:
        found = repository.find_ingredient_by_name(conn, name)
        if found is not None:
            row = repository.get_ingredient(conn, int(found["id"]))
            assert row is not None
            return {**row, "created": False}
        ingredient_id = repository.insert_ingredient(
            conn,
            name,
            kind,
            ",".join(aliases),
            unit,
            repository.max_ingredient_sort(conn) + 1,
            now_str(),
        )
        created = repository.get_ingredient(conn, ingredient_id)
    assert created is not None
    return {**created, "created": True}


def update_ingredient(cfg: Any, ingredient_id: int, payload: Any) -> dict[str, Any]:
    """
    改名 / 换大类 / 改别名。记录上存的是 id，改完所有记录自动跟着变。

    改名是最危险的一步（食记按名字对菜谱），但仍然允许：
    用户可能把「番茄」统一成「西红柿」，那是他的自由，改了会立刻生效。
    """
    if not isinstance(payload, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")
    with db.connect(cfg.db_path) as conn:
        existing = repository.get_ingredient(conn, ingredient_id)
        if existing is None:
            raise ApiError(404, "食材不存在")
        name = (
            _ingredient_text(payload.get("name"))
            if "name" in payload
            else str(existing["name"])
        )
        if name != str(existing["name"]):
            if repository.find_ingredient_by_name(conn, name, exclude_id=ingredient_id):
                raise ApiError(400, f"已经有「{name}」这个食材了")
        kind = (
            _ingredient_kind(payload.get("kind"))
            if "kind" in payload
            else str(existing["kind"])
        )
        aliases = (
            _ingredient_aliases(payload.get("aliases"), name)
            if "aliases" in payload
            else [a for a in str(existing["aliases"]).split(",") if a]
        )
        unit = (
            str(payload.get("unit") or "").strip()[:8]
            if "unit" in payload
            else str(existing["unit"])
        )
        repository.update_ingredient(conn, ingredient_id, name, kind, ",".join(aliases), unit)
        updated = repository.get_ingredient(conn, ingredient_id)
    assert updated is not None
    return updated


def _read_date_field(raw: Any, label: str) -> str:
    """批次表单里的日期字段：空串放行，非法值 400。"""
    text = str(raw or "").strip()
    if text:
        try:
            date.fromisoformat(text)
        except ValueError as exc:
            raise ApiError(400, f"{label} 必须是 YYYY-MM-DD") from exc
    return text


def list_ingredient_batches(cfg: Any, ingredient_id: int) -> dict[str, Any]:
    """食材的在库批次：列表按 FEFO 排好，前端只做展示，不再自己排序。"""
    with db.connect(cfg.db_path) as conn:
        ingredient = repository.get_ingredient(conn, ingredient_id)
        if ingredient is None:
            raise ApiError(404, "食材不存在")
        batches = repository.ingredient_batches(conn, ingredient_id)
    stock = sum(float(batch["qty"]) for batch in batches)
    return {"ingredient": ingredient, "batches": batches, "stock": stock}


def add_ingredient_batch(cfg: Any, ingredient_id: int, payload: Any) -> dict[str, Any]:
    """
    给食材记一次购买批次，不挂商品档案（sku_id=0）。

    为什么单独做接口，而不是复用 /api/skus/{id}/stock：
    食材页记的是「买了 2 斤白菜」，没有商品码、没有商品档案、也不一定有包装上的
    生产日期。硬造一个商品档案出来会污染商品库，还会让侧栏计数翻倍。
    """
    if not isinstance(payload, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")

    try:
        qty = float(payload.get("qty", 1))
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "qty 必须是数字") from exc
    if qty <= 0 or qty > MAX_QTY:
        raise ApiError(400, f"qty 需在 0 到 {MAX_QTY:g} 之间")

    added_on = _read_date_field(payload.get("added_on"), "购买日期") or today_str()
    expire_on = _read_date_field(payload.get("expire_on"), "到期日")
    produced_on = _read_date_field(payload.get("produced_on"), "生产日期")
    if produced_on and expire_on and produced_on > expire_on:
        raise ApiError(400, "生产日期不能晚于到期日")

    stamp = now_str()
    with db.connect(cfg.db_path) as conn:
        ingredient = repository.get_ingredient(conn, ingredient_id)
        if ingredient is None:
            raise ApiError(404, "食材不存在")
        unit = str(payload.get("unit") or ingredient["unit"] or "件")[:8]
        row = {
            "name": str(ingredient["name"]),
            "barcode": "",
            "sku_id": 0,
            "category": "",
            "ingredient_id": ingredient_id,
            "qty": qty,
            "unit": unit,
            "location": str(payload.get("location") or "")[:40],
            "group_id": 0,
            "expire_on": expire_on,
            "produced_on": produced_on,
            "added_on": added_on,
            "note": str(payload.get("note") or "")[:200],
            "status": "active",
            "created_at": stamp,
            "updated_at": stamp,
        }
        item_id = repository.insert_item(conn, row)
        created = repository.get_item(conn, item_id)
        if created is not None:
            _record(conn, created, qty, "in", stamp)

    return {**row, "id": item_id}


def delete_ingredient(cfg: Any, ingredient_id: int) -> dict[str, Any]:
    """
    删食材。还有记录在用时直接 409——和有「分类候选」的删除口径不同：
    食材是强约束的关系（食记靠它对菜谱），悄悄把记录解除归类等于让那道菜突然缺料。
    """
    with db.connect(cfg.db_path) as conn:
        existing = repository.get_ingredient(conn, ingredient_id)
        if existing is None:
            raise ApiError(404, "食材不存在")
        usage = repository.count_ingredient_usage(conn, ingredient_id)
        if usage:
            raise ApiError(
                409,
                f"还有 {usage} 条记录在用「{existing['name']}」，先把它们的食材改成别的再删",
            )
        repository.delete_ingredient(conn, ingredient_id)
    return {"deleted": ingredient_id, "name": str(existing["name"])}


# 自动归类：把批次和商品名的括号、空格、标点去掉，再用「最长命中」去对食材名和别名。
# 单字不参与包含匹配（防止「油」吃到「油麦菜」），这和食记那边的口径一致。
_FOOD_NOISE = re.compile(r"[（(【\[][^)）】\]]*[)）】\]]")
_FOOD_PUNCT = re.compile(r"[\s·\-—_/\\,，.。、:：;；'\"“”‘’]+")


def _norm_food(text: str) -> str:
    """食材 / 记录名的归一化：去括号补充、去标点空白、转小写。"""
    body = _FOOD_NOISE.sub("", text or "")
    return _FOOD_PUNCT.sub("", body).lower()


def _guess_ingredient(record_name: str, ingredients: list[dict[str, Any]]) -> dict[str, Any] | None:
    """
    猜一条记录该归到哪个食材。

    打分规则（分高者胜）：
    - 完全相等：100 + 长度，越长越具体（「娃娃菜」胜过「白菜」的包含关系）；
    - 包含：命中词的长度，「鸡蛋」在「土鸡蛋」里得 2 分；
    同分且是**不同食材**就算ambiguous，宁可不归类也不猜错。
    """
    target = _norm_food(record_name)
    if not target:
        return None

    best_score = 0
    best: list[dict[str, Any]] = []
    for ingredient in ingredients:
        terms = [str(ingredient["name"])]
        terms.extend(a for a in str(ingredient.get("aliases") or "").split(",") if a)
        for term in terms:
            probe = _norm_food(term)
            if not probe:
                continue
            if probe == target:
                score = 100 + len(probe)
            elif len(probe) >= 2 and probe in target:
                score = len(probe)
            else:
                continue
            if score > best_score:
                best_score, best = score, [ingredient]
            elif score == best_score and all(b["id"] != ingredient["id"] for b in best):
                best.append(ingredient)

    if not best:
        return None
    if len(best) > 1:
        return {
            "ambiguous": True,
            "id": 0,
            "name": "",
            "candidates": [str(b["name"]) for b in best],
        }
    return {"ambiguous": False, "id": int(best[0]["id"]), "name": str(best[0]["name"])}


# 自动归类一次最多处理多少条。家庭场景几百条撑死，上限只为防误传大库
MAX_ASSIGN_RECORDS = 2000


def auto_assign_ingredients(cfg: Any, payload: Any) -> dict[str, Any]:
    """
    按名称把「还没归类」的批次和商品档案归到食材上。

    apply=false 只试算（页面先让用户看清楚要改多少条），true 才真写。
    只处理 ingredient_id = 0 的记录：已经手动选过的绝不被覆盖——
    自动归类的价值在「省事」，不是「替我改主意」。
    """
    apply = bool(payload.get("apply")) if isinstance(payload, dict) else False

    with db.connect(cfg.db_path) as conn:
        ingredients = repository.list_ingredients(conn)
        if not ingredients:
            raise ApiError(400, "食材表还是空的，先加几个食材再自动归类")
        records = repository.untagged_records(conn)[:MAX_ASSIGN_RECORDS]

        matched: list[dict[str, Any]] = []
        ambiguous: list[dict[str, Any]] = []
        for record in records:
            guess = _guess_ingredient(str(record["name"]), ingredients)
            if guess is None:
                continue
            if guess["ambiguous"]:
                ambiguous.append(
                    {
                        "target": record["target"],
                        "id": int(record["id"]),
                        "name": str(record["name"]),
                        "candidates": guess["candidates"],
                    }
                )
                continue
            matched.append(
                {
                    "target": record["target"],
                    "id": int(record["id"]),
                    "name": str(record["name"]),
                    "ingredient_id": guess["id"],
                    "ingredient": guess["name"],
                }
            )

        if apply:
            for hit in matched:
                repository.set_record_ingredient(
                    conn, str(hit["target"]), int(hit["id"]), int(hit["ingredient_id"])
                )

    # 例子只给前 8 条：页面是让用户确认「大概会做什么」，不是给他一屏清单
    return {
        "applied": len(matched) if apply else 0,
        "matched": len(matched),
        "ambiguous": len(ambiguous),
        "scanned": len(records),
        "dry_run": not apply,
        "examples": matched[:8],
        "ambiguous_examples": ambiguous[:5],
    }


def sync_ingredients(cfg: Any) -> int:
    """
    启动时种一份起步清单。幂等：靠 meta 里的标记，只种一次。

    只在**新库**种（表为空才种）。用户删掉的默认食材不会在重启后复活——
    这也是为什么用标记而不是每次补差集。
    """
    with db.connect(cfg.db_path) as conn:
        if repository.get_meta(conn, INGREDIENTS_SEED_KEY) is not None:
            return 0
        added = 0
        if not repository.list_ingredients(conn):
            for name, kind, aliases in DEFAULT_INGREDIENTS:
                if repository.find_ingredient_by_name(conn, name) is not None:
                    continue
                repository.insert_ingredient(
                    conn,
                    name,
                    kind,
                    aliases,
                    "",
                    repository.max_ingredient_sort(conn) + 1,
                    now_str(),
                )
                added += 1
        repository.set_meta(conn, INGREDIENTS_SEED_KEY, "1")
    return added


# ---------------------------------------------------------------------------
# 标签：商品档案的多选描述，侧栏按它筛选商品库
# ---------------------------------------------------------------------------


def _tag_name(payload: Any) -> str:
    """标签名校验。接受 {"name": "x"} 或直接 "x"。"""
    raw = payload.get("name", "") if isinstance(payload, dict) else payload
    name = str(raw or "").strip()
    if not name:
        raise ApiError(400, "标签名不能为空")
    if len(name) > MAX_TAG_NAME_LEN:
        raise ApiError(400, f"标签名最长 {MAX_TAG_NAME_LEN} 字")
    return name


def list_tags(cfg: Any) -> dict[str, Any]:
    """侧栏标签段：每个标签 + 挂了多少个商品档案（不看库存）。"""
    with db.connect(cfg.db_path) as conn:
        return {
            "tags": repository.list_tags(conn),
            "total": repository.count_skus(conn),
        }


def create_tag(cfg: Any, payload: Any) -> dict[str, Any]:
    """新建空标签。已经存在同名标签就原样返回，不报错——侧栏连点两下不该失败。"""
    name = _tag_name(payload)
    with db.connect(cfg.db_path) as conn:
        found = repository.find_tag_by_name(conn, name)
        if found is not None:
            return {**found, "count": repository.count_tag_skus(conn, int(found["id"]))}
        tag_id = repository.insert_tag(
            conn, name, repository.max_tag_sort(conn) + 1, now_str()
        )
    return {"id": tag_id, "name": name, "count": 0}


def rename_tag(cfg: Any, tag_id: int, payload: Any) -> dict[str, Any]:
    """重命名。商品只存关联 id，改名不用动 sku_tags。"""
    name = _tag_name(payload)
    with db.connect(cfg.db_path) as conn:
        if repository.get_tag(conn, tag_id) is None:
            raise ApiError(404, "标签不存在")
        if repository.find_tag_by_name(conn, name, exclude_id=tag_id) is not None:
            raise ApiError(400, "已有同名标签")
        repository.rename_tag(conn, tag_id, name)
    return {"id": tag_id, "name": name}


def delete_tag(cfg: Any, tag_id: int) -> dict[str, int]:
    """
    删标签只解除关联，商品本身不动——标签是描述，不是归属。
    返回 unlinked 告诉前端「N 个商品少了这个标签」。
    """
    with db.connect(cfg.db_path) as conn:
        if repository.get_tag(conn, tag_id) is None:
            raise ApiError(404, "标签不存在")
        unlinked = repository.count_tag_skus(conn, tag_id)
        repository.delete_tag(conn, tag_id)
    return {"deleted": tag_id, "unlinked": unlinked}


def tag_skus(cfg: Any, tag_id: int, payload: Any) -> dict[str, Any]:
    """
    给一批商品加 / 移除同一个标签（商品库多选后用）。

    action = "add"（默认）| "remove"。返回 affected 是**实际变化**的条数，
    不是传入的 id 数——已经挂过该标签的商品不该算进「新增 5 个」里。

    不存在的商品 id 直接忽略（页面可能停在旧列表上，删过的商品还挂着）。
    """
    if not isinstance(payload, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")

    raw = payload.get("sku_ids")
    if not isinstance(raw, list):
        raise ApiError(400, "sku_ids 必须是数组")

    sku_ids: list[int] = []
    for value in raw:
        try:
            sku_id = int(value)
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "sku_ids 里必须都是整数") from exc
        if sku_id > 0 and sku_id not in sku_ids:
            sku_ids.append(sku_id)
    if not sku_ids:
        raise ApiError(400, "先选商品")
    if len(sku_ids) > MAX_BULK_SKUS:
        raise ApiError(400, f"一次最多选 {MAX_BULK_SKUS} 个商品")

    action = str(payload.get("action") or "add").strip().lower()
    if action not in {"add", "remove"}:
        raise ApiError(400, "action 只能是 add 或 remove")

    with db.connect(cfg.db_path) as conn:
        if repository.get_tag(conn, tag_id) is None:
            raise ApiError(404, "标签不存在")
        alive = repository.existing_sku_ids(conn, sku_ids)
        if action == "add":
            affected = repository.add_tag_to_skus(conn, tag_id, alive)
        else:
            affected = repository.remove_tag_from_skus(conn, tag_id, alive)
        count = repository.count_tag_skus(conn, tag_id)
    return {"tag_id": tag_id, "action": action, "affected": affected, "count": count}


# ---------------------------------------------------------------------------
# 入库 / 出库：扫码后的两个动作
# ---------------------------------------------------------------------------


def adjust_stock(cfg: Any, sku_id: int, payload: Any) -> dict[str, Any]:
    """
    库存 +1 或 -1（也支持一次加减多件）。

    delta = 1  入库：按商品档案新建一条批次。到期日 = 购买日 + 档案里的保质期天数
                     （请求里带了 expire_on 就以请求为准，比如包装上印的日期）
                     added_on 是购买日期，不传为今天；produced_on 选填，
                     填了进度条按真实保质期算。每次购买都是一条独立批次。
    delta = -1 出库：先到期先出，逐条扣数量；扣光的那条改成 used / tossed
                     库存不够直接 400，不静默扣成负数

    返回最新的商品（带 stock），前端据此刷新数字，不用再查一次。
    """
    if not isinstance(payload, dict):
        raise ApiError(400, "请求体必须是 JSON 对象")

    try:
        delta = int(payload.get("delta", 0))
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "delta 必须是整数") from exc
    if delta not in (1, -1):
        raise ApiError(400, "delta 只能是 1（入库）或 -1（出库）")

    try:
        qty = float(payload.get("qty", 1) or 1)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "qty 必须是数字") from exc
    if qty <= 0 or qty > MAX_QTY:
        raise ApiError(400, f"qty 需在 0 ~ {MAX_QTY} 之间")

    reason = str(payload.get("reason") or "used")
    if reason not in {"used", "tossed"}:
        raise ApiError(400, "reason 只能是 used（吃掉）或 tossed（扔掉）")

    expire_on = str(payload.get("expire_on") or "").strip()
    if expire_on:
        try:
            date.fromisoformat(expire_on)
        except ValueError as exc:
            raise ApiError(400, "expire_on 必须是 YYYY-MM-DD") from exc

    # 购买日期：同一样东西会分几次买，每批各自的买入日要能单独记。
    # 不传就按今天算（扫码 +1 的路径永远不带它）。
    added_on = str(payload.get("added_on") or "").strip()
    if added_on:
        try:
            date.fromisoformat(added_on)
        except ValueError as exc:
            raise ApiError(400, "added_on 必须是 YYYY-MM-DD") from exc

    produced_on = str(payload.get("produced_on") or "").strip()
    if produced_on:
        try:
            date.fromisoformat(produced_on)
        except ValueError as exc:
            raise ApiError(400, "produced_on 必须是 YYYY-MM-DD") from exc
        if expire_on and produced_on > expire_on:
            raise ApiError(400, "生产日期不能晚于到期日")

    stamp = now_str()
    with db.connect(cfg.db_path) as conn:
        sku = repository.get_sku(conn, sku_id)
        if sku is None:
            raise ApiError(404, "商品不存在")

        if delta == 1:
            # 保质期是从**买的那天**往后算，不是从今天。补录上周买的东西，
            # 到期日必须跟着购买日走，否则记账当天它就凭空多活了一周。
            if not expire_on and sku["shelf_life_days"] > 0:
                base_day = date.fromisoformat(added_on) if added_on else date.fromisoformat(today_str())
                expire_on = (base_day + timedelta(days=int(sku["shelf_life_days"]))).isoformat()
            item_id = repository.insert_item(
                conn,
                {
                    "name": sku["name"],
                    # 批次上也带一份条码，统一 SKU 后它与 skus.code 一致
                    "barcode": str(sku.get("code") or ""),
                    "sku_id": int(sku["id"]),
                    "category": sku["category"],
                    "ingredient_id": int(sku.get("ingredient_id") or 0),
                    "qty": qty,
                    "unit": sku["unit"],
                    "location": sku["location"],
                    "group_id": int(sku["group_id"]),
                    "expire_on": expire_on,
                    # 生产日期选填：填了进度条按真实保质期算，没填就退回购买日
                    "produced_on": produced_on,
                    # 购买日期：不传按今天。缺这个字段 INSERT 会直接报
                    # 「没给 :added_on 绑定值」，上一版加列时漏了这里，扫码 +1 会 500。
                    "added_on": added_on or stamp[:10],
                    "note": sku["note"],
                    "status": "active",
                    "created_at": stamp,
                    "updated_at": stamp,
                },
            )
            created = repository.get_item(conn, item_id)
            if created is not None:
                _record(conn, created, qty, "in", stamp)
            inbound = True
        else:
            batches = repository.sku_batches(conn, sku_id)
            available = sum(float(batch["qty"]) for batch in batches)
            if available + 1e-9 < qty:
                raise ApiError(400, f"库存不足，当前只有 {available:g} {sku['unit']}")
            remaining = qty
            for batch in batches:
                take = min(float(batch["qty"]), remaining)
                left = float(batch["qty"]) - take
                repository.set_item_qty(
                    conn,
                    int(batch["id"]),
                    left,
                    "active" if left > 1e-9 else reason,
                    stamp,
                )
                # 按批次记流水：同一商品的两条批次可能在不同分组/不同到期日，
                # 合成一笔就丢掉了「哪一批先被用掉」这个信息
                _record(conn, batch, -take, reason, stamp)
                remaining -= take
                if remaining <= 1e-9:
                    break
            inbound = False

        stock = repository.sku_stock(conn, sku_id)
        updated = repository.get_sku(conn, sku_id)
    assert updated is not None
    return {"sku": updated, "stock": stock, "delta": delta, "qty": qty, "inbound": inbound}


# ---------------------------------------------------------------------------
# 快捷出库：首页卡片上直接扣一条，不打开编辑页
# ---------------------------------------------------------------------------


def consume_item(cfg: Any, item_id: int, payload: Any) -> dict[str, Any]:
    """
    从指定批次扣数量，默认扣 1、算「吃掉」。

    和 adjust_stock 的区别：那个是**按商品**先到期先出，可能扣到别的批次；
    这个是**按卡片**扣，用户点的是哪一条就扣哪一条，手上的东西和屏幕上的对得上。
    手工散装（sku_id=0）也能用，不用先建商品档案。

    返回 log_id，前端拿它做 5 秒撤销。
    """
    data = payload if isinstance(payload, dict) else {}
    reason = str(data.get("reason") or "used")
    if reason not in {"used", "tossed"}:
        raise ApiError(400, "reason 只能是 used（吃掉）或 tossed（扔掉）")

    try:
        amount = float(data.get("qty", 1) or 1)
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "qty 必须是数字") from exc
    if amount <= 0 or amount > MAX_QTY:
        raise ApiError(400, f"qty 需在 0 ~ {MAX_QTY} 之间")

    stamp = now_str()
    with db.connect(cfg.db_path) as conn:
        row = repository.get_item(conn, item_id)
        if row is None:
            raise ApiError(404, "条目不存在")
        if str(row["status"]) != "active":
            raise ApiError(400, "这条已经出库了")
        left = float(row["qty"])
        if left <= 0:
            raise ApiError(400, "这条数量已经是 0")

        take = min(amount, left)
        remain = left - take
        # 扣光的那条改成 used / tossed，清单的「在库」里就看不到了；
        # 和 FEFO 出库保持同一套状态口径
        repository.set_item_qty(
            conn, item_id, remain, "active" if remain > 1e-9 else reason, stamp
        )
        log_id = _record(conn, row, -take, reason, stamp)
        updated = repository.get_item(conn, item_id)

    assert updated is not None
    return {"item": updated, "log_id": log_id, "qty": take, "reason": reason}


def undo_consume(cfg: Any, log_id: int) -> dict[str, Any]:
    """
    撤销一次快捷出库：把数量加回去、状态改回在库，并删掉那笔流水。

    只认负数（出库）流水。重复撤销会 404——流水已经删了。
    批次被删进回收站后不能撤销，返回 409 让前端提示，而不是 500。
    """
    with db.connect(cfg.db_path) as conn:
        log = repository.get_log(conn, log_id)
        if log is None:
            raise ApiError(404, "这笔记录已经撤销或不存在了")
        qty = float(log["qty"])
        if qty >= 0:
            raise ApiError(400, "只有出库记录能撤销")

        item_id = int(log["item_id"] or 0)
        if item_id <= 0:
            raise ApiError(409, "这笔流水没有关联批次，无法撤销")
        row = repository.get_item(conn, item_id)
        if row is None:
            raise ApiError(409, "原批次已经删除，无法撤销")

        repository.set_item_qty(
            conn, item_id, float(row["qty"]) + abs(qty), "active", now_str()
        )
        repository.delete_log(conn, log_id)
        updated = repository.get_item(conn, item_id)

    assert updated is not None
    return {"item": updated}


# ---------------------------------------------------------------------------
# 统计：HA 传感器和统计页共用这一份
# ---------------------------------------------------------------------------


def build_stats(cfg: Any) -> dict[str, Any]:
    """
    汇总口径。多返回 next_name / next_expire_on，供 HA 传感器属性用，
    前端可以忽略这两个字段。
    """
    today = today_str()
    with db.connect(cfg.db_path) as conn:
        total = repository.count_active(conn)
        expired = repository.count_expired(conn, today)
        soon = repository.count_soon(conn, today, soon_until(today, cfg.soon_days))
        row = repository.next_due(conn, today)

    next_days: int | None = None
    next_name = ""
    next_expire = ""
    if row is not None:
        next_expire = row["expire_on"]
        next_name = row["name"]
        next_days = (date.fromisoformat(next_expire) - date.fromisoformat(today)).days

    return {
        "total": total,
        "soon": soon,
        "expired": expired,
        "next": next_days,
        "next_name": next_name,
        "next_expire_on": next_expire,
    }


# 统计页支持的时间窗。7 天看习惯、30 天看月度、90 天看季度趋势
REPORT_DAYS = (7, 30, 90)
# 出库排行取前几名。再多就没人看了，也把卡片撑太长
REPORT_TOP = 5


def _round(value: float) -> float:
    """流水里的 qty 是浮点累加，别让 2.0000000000000004 漏到界面上。"""
    return round(float(value) + 0.0, 2)


def _buckets(start: date, end: date) -> tuple[bool, list[dict[str, Any]]]:
    """
    造出趋势图的时间轴。

    区间 ≤ 31 天按天，否则按周（周一归组）。90 根柱子挤在手机上只剩 3px，
    看不出任何形状，所以长区间必须换成周——这里的取舍放在后端，
    前端只按返回的桶画，不再自己判。
    """
    daily = (end - start).days + 1 <= 31
    out: list[dict[str, Any]] = []
    if daily:
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            out.append(_empty_bucket(day))
        return True, out

    cursor = start - timedelta(days=start.weekday())
    while cursor <= end:
        out.append(_empty_bucket(cursor))
        cursor += timedelta(days=7)
    return False, out


def _empty_bucket(day: date) -> dict[str, Any]:
    return {
        "key": day.isoformat(),
        "label": f"{day.month}/{day.day}",
        "out": 0.0,
        "used": 0.0,
        "tossed": 0.0,
        "inbound": 0.0,
    }


def build_report(cfg: Any, days: int) -> dict[str, Any]:
    """
    统计页的完整报表（趋势 + 分布 + 排行 + 库存构成）。

    和 build_stats 分开：build_stats 是 HA 传感器和首页共用的「四个数字」，
    形状必须稳定；这里是画图用的，字段多、还要按时间窗变，混在一起会让
    传感器那边每次改图都跟着抖。

    口径说明：
    - 「出库」= stock_logs 里 qty < 0 的绝对值，吃掉和扔掉都算；
    - 「丢弃」只挑 reason = tossed 的部分，用来看浪费；
    - 分布 / 排行按**流水当时的**分组和品类算（读的是日志自带的快照），
      这样商品换了分组，上个月的记录不会被追认到新分组头上。
    """
    if days not in REPORT_DAYS:
        days = 30

    today = date.fromisoformat(today_str())
    start = today - timedelta(days=days - 1)
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    start_s, today_s = start.isoformat(), today.isoformat()

    with db.connect(cfg.db_path) as conn:
        # 一次取到上一期的起点：本期和上期共用同一批行，少一次往返
        logs = repository.logs_between(conn, prev_start.isoformat(), today_s)
        group_names = {int(g["id"]): str(g["name"]) for g in repository.list_groups(conn)}
        ungrouped = repository.count_active_ungrouped(conn)
        inv_groups = repository.inventory_by_group(conn)
        inv_categories = repository.inventory_by_category(conn)
        total_active = repository.count_active(conn)

    rows = [row for row in logs if str(row["day"]) >= start_s]
    previous = [row for row in logs if str(row["day"]) < start_s]

    out_total = sum(-float(r["qty"]) for r in rows if float(r["qty"]) < 0)
    tossed = sum(
        -float(r["qty"]) for r in rows if float(r["qty"]) < 0 and r["reason"] == "tossed"
    )
    inbound = sum(float(r["qty"]) for r in rows if float(r["qty"]) > 0)
    times = sum(1 for r in rows if float(r["qty"]) < 0)
    prev_out = sum(-float(r["qty"]) for r in previous if float(r["qty"]) < 0)

    # ---- 趋势 ----
    daily, buckets = _buckets(start, today)
    index = {bucket["key"]: bucket for bucket in buckets}
    for row in rows:
        qty = float(row["qty"])
        day = date.fromisoformat(str(row["day"]))
        key = day.isoformat() if daily else (day - timedelta(days=day.weekday())).isoformat()
        bucket = index.get(key)
        if bucket is None:
            continue
        if qty < 0:
            bucket["out"] += -qty
            if row["reason"] == "tossed":
                bucket["tossed"] += -qty
            else:
                bucket["used"] += -qty
        else:
            bucket["inbound"] += qty

    for bucket in buckets:
        for field in ("out", "used", "tossed", "inbound"):
            bucket[field] = _round(bucket[field])

    # ---- 分布：分组 / 品类，一次循环出两份 ----
    by_group: dict[int, dict[str, Any]] = {}
    by_category: dict[str, dict[str, Any]] = {}
    top: dict[str, dict[str, Any]] = {}
    for row in rows:
        qty = float(row["qty"])
        if qty >= 0:
            continue
        amount = -qty
        group_id = int(row["group_id"] or 0)
        group = by_group.setdefault(
            group_id,
            {
                "id": group_id,
                "name": "未分组" if group_id == 0 else group_names.get(group_id, "已删分组"),
                "qty": 0.0,
                "times": 0,
            },
        )
        group["qty"] += amount
        group["times"] += 1

        category = str(row["category"] or "").strip() or "未分类"
        slot = by_category.setdefault(category, {"name": category, "qty": 0.0, "times": 0})
        slot["qty"] += amount
        slot["times"] += 1

        name = str(row["name"] or "未命名")
        item = top.setdefault(
            name,
            {"name": name, "qty": 0.0, "times": 0, "unit": str(row["unit"] or "件")},
        )
        item["qty"] += amount
        item["times"] += 1

    def _sorted(rows_in: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rows_in.sort(key=lambda x: (-x["qty"], -x["times"], x.get("name") or ""))
        for row_in in rows_in:
            row_in["qty"] = _round(row_in["qty"])
        return rows_in

    # ---- 库存构成：在库物品按分组/品类，跟时间窗无关，永远看当下 ----
    stock_groups = [
        {"id": g["id"], "name": g["name"], "count": int(g["count"]), "qty": _round(g["qty"])}
        for g in inv_groups
        if int(g["count"]) > 0
    ]
    if ungrouped["count"] > 0:
        stock_groups.append(
            {
                "id": 0,
                "name": "未分组",
                "count": int(ungrouped["count"]),
                "qty": _round(ungrouped["qty"]),
            }
        )
    stock_groups.sort(key=lambda x: (-x["count"], -x["qty"]))
    stock_categories = [
        {
            "id": 0,
            "name": str(c["name"] or "").strip() or "未分类",
            "count": int(c["count"]),
            "qty": _round(c["qty"]),
        }
        for c in inv_categories
    ]

    return {
        "days": days,
        "from": start_s,
        "to": today_s,
        "daily": daily,
        "summary": {
            "out": _round(out_total),
            "used": _round(out_total - tossed),
            "tossed": _round(tossed),
            "inbound": _round(inbound),
            "times": times,
            "prev_out": _round(prev_out),
            "stock": total_active,
            "kinds": len(top),
        },
        "trend": buckets,
        "by_group": _sorted(list(by_group.values())),
        "by_category": _sorted(list(by_category.values())),
        "top": _sorted(list(top.values()))[:REPORT_TOP],
        "stock": {
            "total": total_active,
            "groups": stock_groups,
            "categories": stock_categories,
        },
    }


def _ingredient_index(ingredients: list[dict[str, Any]]) -> tuple[dict[int, dict[str, Any]], dict[str, int]]:
    """
    食材字典建两份索引：id → 行，以及 名称/别名 → id。

    流水表没有 ingredient_id（加列对历史流水无效），只能靠名字把流水认回食材。
    别名也要认——记录里可能写「西红柿」，字典里叫「番茄」。
    """
    by_id: dict[int, dict[str, Any]] = {}
    by_name: dict[str, int] = {}
    for row in ingredients:
        ing_id = int(row["id"])
        by_id[ing_id] = row
        by_name[str(row["name"]).strip()] = ing_id
        for alias in str(row.get("aliases") or "").split(","):
            key = alias.strip()
            if key:
                by_name.setdefault(key, ing_id)
    return by_id, by_name


def build_ingredient_report(cfg: Any, days: int) -> dict[str, Any]:
    """
    统计页「食材统计」的独立报表。

    为什么要独立：商品报表按分组/品类聚合，而食材是另一条线（食记按它判断能做哪些菜），
    用户关心的是「哪种食材消耗最多、按肉类/蔬菜等大类占比、多少食材临期」。
    混进商品报表会让两边的口径互相污染。

    【食材归属怎么来】流水表 stock_logs 只有 item_id / sku_id，没有 ingredient_id：
    1. item_id → items.ingredient_id（手记批次，直接挂了食材）；
    2. sku_id → skus.ingredient_id（商品档案入库的批次）；
    3. 都没有 → 用流水里的名字去食材字典按名称/别名认。
    三条都认不出来就归到「未归类」，不猜、不丢。
    历史流水因为只存了快照，主要靠第 3 条兜底，可能略有偏差，但比直接丢掉强。
    """
    if days not in REPORT_DAYS:
        days = 30

    today = date.fromisoformat(today_str())
    start = today - timedelta(days=days - 1)
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    start_s, today_s = start.isoformat(), today.isoformat()

    with db.connect(cfg.db_path) as conn:
        logs = repository.logs_between(conn, prev_start.isoformat(), today_s)
        ingredients = repository.list_ingredients(conn)
        all_items = repository.all_items(conn)
        all_skus = repository.list_skus(conn)

    by_id, by_name = _ingredient_index(ingredients)
    # item / sku → 食材 id 的映射。只对 >0 的建立，未归类不进映射。
    item_to_ing = {
        int(i["id"]): int(i["ingredient_id"])
        for i in all_items
        if int(i.get("ingredient_id") or 0) > 0
    }
    sku_to_ing = {
        int(s["id"]): int(s["ingredient_id"])
        for s in all_skus
        if int(s.get("ingredient_id") or 0) > 0
    }

    def resolve_ing(row: dict[str, Any]) -> int:
        """把一条流水认回食材 id；认不出来返回 0。"""
        item_id = int(row.get("item_id") or 0)
        if item_id and item_id in item_to_ing:
            return item_to_ing[item_id]
        sku_id = int(row.get("sku_id") or 0)
        if sku_id and sku_id in sku_to_ing:
            return sku_to_ing[sku_id]
        name = str(row.get("name") or "").strip()
        return by_name.get(name, 0)

    rows = [r for r in logs if str(r["day"]) >= start_s]
    previous = [r for r in logs if str(r["day"]) < start_s]

    out_total = 0.0
    tossed = 0.0
    times = 0
    prev_out = 0.0
    used_kinds: set[int] = set()

    # ---- 趋势 ----
    daily, buckets = _buckets(start, today)
    index = {bucket["key"]: bucket for bucket in buckets}
    for row in rows:
        qty = float(row["qty"])
        if not resolve_ing(row):
            continue  # 未归类的流水不进食材报表
        day = date.fromisoformat(str(row["day"]))
        key = day.isoformat() if daily else (day - timedelta(days=day.weekday())).isoformat()
        bucket = index.get(key)
        if qty < 0:
            amount = -qty
            out_total += amount
            times += 1
            used_kinds.add(resolve_ing(row))
            if row["reason"] == "tossed":
                tossed += amount
            if bucket is not None:
                bucket["out"] += amount
                if row["reason"] == "tossed":
                    bucket["tossed"] += amount
                else:
                    bucket["used"] += amount
        elif qty > 0 and bucket is not None:
            bucket["inbound"] += qty
    for row in previous:
        if float(row["qty"]) < 0 and resolve_ing(row):
            prev_out += -float(row["qty"])
    for bucket in buckets:
        for field in ("out", "used", "tossed", "inbound"):
            bucket[field] = _round(bucket[field])

    # ---- 按食材聚合：消耗排行 + 大类占比 ----
    by_ingredient: dict[int, dict[str, Any]] = {}
    for row in rows:
        qty = float(row["qty"])
        if qty >= 0:
            continue
        ing_id = resolve_ing(row)
        if not ing_id:
            continue
        ing = by_id.get(ing_id, {})
        slot = by_ingredient.setdefault(
            ing_id,
            {
                "id": ing_id,
                "name": str(ing.get("name") or "未命名"),
                "kind": str(ing.get("kind") or ""),
                "unit": str(ing.get("unit") or str(row.get("unit") or "件")),
                "qty": 0.0,
                "times": 0,
            },
        )
        slot["qty"] += -qty
        slot["times"] += 1

    def _sorted(items_in: list[dict[str, Any]]) -> list[dict[str, Any]]:
        items_in.sort(key=lambda x: (-x["qty"], -x["times"], x.get("name") or ""))
        for it in items_in:
            it["qty"] = _round(it["qty"])
        return items_in

    ranked = _sorted(list(by_ingredient.values()))

    # 大类占比：INGREDIENT_KINDS 固定顺序，未归类的沉底
    by_kind_acc: dict[str, dict[str, Any]] = {}
    for slot in by_ingredient.values():
        kind = str(slot.get("kind") or "") or "未分类"
        k = by_kind_acc.setdefault(kind, {"name": kind, "qty": 0.0, "times": 0})
        k["qty"] += float(slot["qty"])
        k["times"] += int(slot["times"])
    kind_order = {kind: i for i, kind in enumerate(INGREDIENT_KINDS)}
    by_kind = _sorted(list(by_kind_acc.values()))
    by_kind.sort(key=lambda x: kind_order.get(str(x["name"]), len(kind_order)))

    # ---- 在库食材构成（和时间窗无关，永远看当下）----
    soon_boundary = soon_until(today_str(), cfg.soon_days)
    stock_kinds: dict[str, dict[str, Any]] = {}
    soon_kinds: set[int] = set()
    expired_kinds: set[int] = set()
    stock_ing_ids: set[int] = set()
    for item in all_items:
        if str(item.get("status") or "") != "active":
            continue
        ing_id = int(item.get("ingredient_id") or 0)
        if not ing_id or ing_id not in by_id:
            continue
        stock_ing_ids.add(ing_id)
        expire = str(item.get("expire_on") or "")
        if expire and expire < today_s:
            expired_kinds.add(ing_id)
        elif expire and expire <= soon_boundary:
            soon_kinds.add(ing_id)
        kind = str(by_id[ing_id].get("kind") or "") or "未分类"
        k = stock_kinds.setdefault(kind, {"name": kind, "count": 0, "qty": 0.0})
        k["count"] += 1
        k["qty"] += float(item.get("qty") or 0)
    stock_list = list(stock_kinds.values())
    stock_list.sort(key=lambda x: (-x["count"], kind_order.get(str(x["name"]), len(kind_order))))
    for s in stock_list:
        s["qty"] = _round(s["qty"])

    return {
        "days": days,
        "from": start_s,
        "to": today_s,
        "daily": daily,
        "summary": {
            "out": _round(out_total),
            "tossed": _round(tossed),
            "times": times,
            "prev_out": _round(prev_out),
            "used_kinds": len(used_kinds),
            "stock_kinds": len(stock_ing_ids),
            "soon_kinds": len(soon_kinds - expired_kinds),
            "expired_kinds": len(expired_kinds),
        },
        "trend": buckets,
        "by_kind": by_kind,
        "top": ranked[:REPORT_TOP],
        "stock": {
            "total": len(stock_ing_ids),
            "kinds": stock_list,
        },
    }


# ---------------------------------------------------------------------------
# 导入导出
# ---------------------------------------------------------------------------


def export_all(cfg: Any) -> dict[str, Any]:
    """
    全量导出。

    只导 items 是不够的：换台机器恢复后，批次上的 sku_id 指向不存在的商品，
    扫码、库存、标签全废。所以四张表一起导，并且**保留原 id**——
    items.sku_id 和 sku_tags 都靠 id 关联，重新编号等于把关系撕断。

    version 7 = 再加 ingredients（食材字典）。6 = options（分类 / 位置候选）；
    5 = items 加生产日期（produced_on）；4 = 有品牌；3 = 有流水；
    2 = 有商品和标签；1 只有 items。
    导入按缺哪些键自动降级，旧备份照常能导。

    注意：**图片文件不在 JSON 里**，只带了 skus.image 这个路径。
    换机器恢复后路径还在、文件不在，界面会显示成没图——这是有意的，
    把图片 base64 塞进备份会让文件膨胀几十倍，真要迁机器就连 data/media 一起拷。
    食材同理：字典在 JSON 里，但记录上的 ingredient_id 指向它，所以 id 必须保留。
    """
    with db.connect(cfg.db_path) as conn:
        return {
            "version": 7,
            "exported_at": now_str(),
            "items": repository.all_items(conn),
            "skus": repository.all_skus(conn),
            "brands": repository.all_brands(conn),
            "ingredients": repository.all_ingredients(conn),
            "tags": repository.all_tags(conn),
            "sku_tags": repository.all_sku_tags(conn),
            "options": repository.all_options(conn),
            "logs": repository.all_logs(conn),
        }


def import_all(cfg: Any, payload: Any) -> dict[str, int]:
    """
    全量导入（替换）。逐条过校验，第几条出错就报第几条，
    避免用户拿到一个语焉不详的 400。

    兼容旧备份：只有 items 的数组/{items} 照常能导，商品档案留给用户重录。
    """
    if isinstance(payload, list):
        payload = {"items": payload}
    if not isinstance(payload, dict):
        raise ApiError(400, "导入格式应为 {items: [...]} 或数组")

    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        raise ApiError(400, "导入格式应为 {items: [...]} 或数组")

    # 先快照再动数据。格式确认没问题才做，避免一次无效导入留个垃圾备份；
    # 快照失败不挡住导入——磁盘满的时候用户还是应该能把数据导进来。
    try:
        backup_name = snapshot_db(cfg)
    except Exception:  # noqa: BLE001 —— 快照是保险，不能因为保险失败就拒绝导入
        backup_name = None

    rows: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_items):
        try:
            data = _clean(raw, partial=False)
        except ApiError as exc:
            raise ApiError(400, f"第 {index + 1} 条数据有问题：{exc.message}") from exc
        data["created_at"] = str(raw.get("created_at") or now_str())
        data["updated_at"] = str(raw.get("updated_at") or data["created_at"])
        # 旧备份没有 added_on：拿入库时间前 10 位补，进度条不会因为导过一次就变 0%
        if not str(data.get("added_on") or ""):
            data["added_on"] = data["created_at"][:10]
        rows.append(data)

    with db.connect(cfg.db_path) as conn:
        # 备份里有没有商品段，决定要不要动商品库：
        # - 新版备份一定有 "skus"/"tags" 键（哪怕是空数组）→ 照做，全量替换；
        # - 旧备份只有 items → **保留**现有商品档案和标签。
        #   否则用户误导一次旧备份，辛苦填的商品和标签全没了。
        has_catalog = "skus" in payload or "tags" in payload
        # 食材字典只有 v7 起才有。带了就整份替换；没带（v6 及更早）就保留现有字典——
        # 旧备份里的记录本来也没有 ingredient_id，保留字典不会让它们指错。
        ingredient_rows = (
            _import_ingredient_rows(payload.get("ingredients"))
            if "ingredients" in payload
            else None
        )
        if has_catalog:
            brand_rows = _import_brand_rows(payload.get("brands") or [])
            sku_rows = _import_sku_rows(payload.get("skus") or [])
            tag_rows = _import_tag_rows(payload.get("tags") or [])
            link_rows = _import_link_rows(
                payload.get("sku_tags") or [], sku_rows, tag_rows
            )
            # 顺序有讲究：食材 → 品牌 → 标签 → 商品 → 关联 → 批次。
            # 被引用的先写，引用方最后写；旧 items 在 replace_all 开头就被清掉了。
            if ingredient_rows is not None:
                repository.replace_ingredients(conn, ingredient_rows)
            repository.replace_brands(conn, brand_rows)
            repository.replace_tags(conn, tag_rows)
            repository.replace_skus(conn, sku_rows)
            repository.replace_sku_tags(conn, link_rows)
        else:
            brand_rows, sku_rows, tag_rows, link_rows = [], [], [], []
            # 没有商品段的旧备份仍然可能带 items 的 ingredient_id——
            # 字典必须先落库，否则那些 id 全指空
            if ingredient_rows is not None:
                repository.replace_ingredients(conn, ingredient_rows)
        count = repository.replace_all(conn, rows)
        # 流水跟库存是一体的：备份里带了就用备份的，没带（v1/v2）就清空。
        # 留着旧流水不动是最糟的选择——物品已经换成另一套了，趋势图会前后矛盾。
        log_rows = _import_log_rows(payload.get("logs"))
        repository.replace_logs(conn, log_rows)
        # 字典段只有 v6 起才有。带了就整份替换；没带（v5 及更早）就不动，
        # 等下面 sync_options 按导入进来的记录把缺的值收编进去。
        option_rows = (
            _import_option_rows(payload.get("options"))
            if "options" in payload
            else None
        )
        if option_rows is not None:
            repository.replace_options(conn, option_rows)

    # 必须在 with 之外：sync_options 自己再开一次连接，而连接是串行的（不可重入）。
    sync_options(cfg)

    return {
        "imported": count,
        "skus": len(sku_rows),
        "brands": len(brand_rows),
        "ingredients": len(ingredient_rows) if ingredient_rows is not None else 0,
        "tags": len(tag_rows),
        "links": len(link_rows),
        "logs": len(log_rows),
        "options": len(option_rows) if option_rows is not None else 0,
        "catalog": "replaced" if has_catalog else "kept",
        # 导入前自动快照的文件名，前端提示「已备份为 xxx」；失败时为 None
        "backup": backup_name,
    }


def _import_option_rows(raw_options: Any) -> list[dict[str, Any]]:
    """
    导入分类 / 位置候选。和其他 _import_*_rows 一样宽松：坏行跳过，不整份报错。

    id 重新按顺序编：这张表没有被别的表引用，原 id 没人需要；
    沿用备份里的 id 反而可能和现有行撞主键（导入是整表替换，但先去重更稳）。
    同名同类型只留一条，避免下拉里出现两个「乳制品」。
    """
    if not isinstance(raw_options, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for raw in raw_options:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "").strip()
        name = str(raw.get("name") or "").strip()
        if kind not in OPTION_KINDS or not name:
            continue
        if len(name) > MAX_OPTION_NAME_LEN:
            continue
        key = (kind, name)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "id": len(out) + 1,
                "kind": kind,
                "name": name,
                "sort": int(raw.get("sort") or len(out) + 1),
                "created_at": str(raw.get("created_at") or now_str()),
            }
        )
    return out


def _import_log_rows(raw_logs: Any) -> list[dict[str, Any]]:
    """
    导入流水。**宽松校验**：格式不对的单行直接跳过，不整份报错。

    理由和 items 相反：items 错了会让清单缺东西，用户必须知道；
    流水只是统计素材，为了它挡住整次恢复不值得。至少 name/qty/day 得齐。
    """
    if not isinstance(raw_logs, list):
        return []
    out: list[dict[str, Any]] = []
    for raw in raw_logs:
        if not isinstance(raw, dict):
            continue
        try:
            qty = float(raw.get("qty") or 0)
        except (TypeError, ValueError):
            continue
        day = str(raw.get("day") or "").strip()
        if not day:
            continue
        try:
            date.fromisoformat(day)
        except ValueError:
            continue
        reason = str(raw.get("reason") or "used")
        out.append(
            {
                "sku_id": _safe_int(raw.get("sku_id")),
                "item_id": _safe_int(raw.get("item_id")),
                "name": str(raw.get("name") or ""),
                "category": str(raw.get("category") or ""),
                "group_id": _safe_int(raw.get("group_id")),
                "qty": qty,
                "unit": str(raw.get("unit") or ""),
                "reason": reason if reason in {"in", "used", "tossed"} else "used",
                "day": day,
                "created_at": str(raw.get("created_at") or day),
            }
        )
    return out


def _safe_int(value: Any) -> int:
    """导入时的数字兜底：转不了就当 0，不让一个脏字段毁掉整条流水。"""
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


def _import_ingredient_rows(raw_ingredients: Any) -> list[dict[str, Any]]:
    """
    导入食材字典。**宽松校验**：坏行跳过，不整份报错。

    和 options 不同，这里必须保留备份里的 id——items 和 skus 的 ingredient_id
    直接指过来，重新编号等于把「鸡蛋」这个关联撕断。同名 / 同 id 只留第一条。
    """
    if not isinstance(raw_ingredients, list):
        return []
    out: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    seen_names: set[str] = set()
    for raw in raw_ingredients:
        if not isinstance(raw, dict):
            continue
        ingredient_id = _safe_int(raw.get("id"))
        name = str(raw.get("name") or "").strip()
        if (
            ingredient_id <= 0
            or ingredient_id in seen_ids
            or not name
            or len(name) > MAX_INGREDIENT_NAME_LEN
            or not INGREDIENT_NAME_RE.match(name)
            or name in seen_names
        ):
            continue
        seen_ids.add(ingredient_id)
        seen_names.add(name)
        kind = str(raw.get("kind") or "").strip()
        aliases = [
            a
            for a in str(raw.get("aliases") or "").replace("，", ",").split(",")
            if a and a != name and len(a) <= MAX_INGREDIENT_NAME_LEN
        ]
        out.append(
            {
                "id": ingredient_id,
                "name": name,
                "kind": kind if kind in INGREDIENT_KINDS else "",
                "aliases": ",".join(aliases[:MAX_INGREDIENT_ALIASES]),
                "unit": str(raw.get("unit") or "").strip()[:8],
                "sort": _safe_int(raw.get("sort")),
                "created_at": str(raw.get("created_at") or now_str()),
            }
        )
    return out


def _import_brand_rows(raw_brands: Any) -> list[dict[str, Any]]:
    """
    导入品牌。**宽松校验**：单条不合法就跳过，不整份报错。

    理由：品牌只是给商品做归属分类的，丢一两个不该让整次恢复失败；
    真正要保的是 items/skus 那些有实际数据的表。
    """
    if not isinstance(raw_brands, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_brands:
        if not isinstance(raw, dict):
            continue
        brand_id = _safe_int(raw.get("id"))
        name = str(raw.get("name") or "").strip()[:MAX_BRAND_NAME_LEN]
        if brand_id <= 0 or not name or name in seen:
            continue
        seen.add(name)
        out.append(
            {
                "id": brand_id,
                "name": name,
                "category": str(raw.get("category") or "").strip()[:MAX_BRAND_CATEGORY_LEN],
                "sort": _safe_int(raw.get("sort")),
                "created_at": str(raw.get("created_at") or now_str()),
            }
        )
    return out


def _import_sku_rows(raw_skus: Any) -> list[dict[str, Any]]:
    """导入文件里的商品。id 必须带，否则批次和标签的引用就断了。"""
    if not isinstance(raw_skus, list):
        raise ApiError(400, "skus 必须是数组")
    out: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_skus):
        if not isinstance(raw, dict):
            raise ApiError(400, f"第 {index + 1} 个商品格式不对")
        try:
            data = _clean_sku(raw, partial=False)
        except ApiError as exc:
            raise ApiError(400, f"第 {index + 1} 个商品有问题：{exc.message}") from exc
        if not data.get("code"):
            # 统一 SKU 后没有自建码：归档旧备份时也允许没有条码的商品
            data["code"] = ""
        try:
            sku_id = int(raw.get("id") or 0)
        except (TypeError, ValueError) as exc:
            raise ApiError(400, f"第 {index + 1} 个商品的 id 不合法") from exc
        if sku_id <= 0:
            raise ApiError(400, f"第 {index + 1} 个商品缺少 id，无法还原关联")
        stamp = str(raw.get("created_at") or now_str())
        out.append(
            {
                **data,
                "id": sku_id,
                "created_at": stamp,
                "updated_at": str(raw.get("updated_at") or stamp),
            }
        )
    return out


def _import_tag_rows(raw_tags: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_tags, list):
        raise ApiError(400, "tags 必须是数组")
    out: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_tags):
        if not isinstance(raw, dict):
            raise ApiError(400, f"第 {index + 1} 个标签格式不对")
        name = str(raw.get("name") or "").strip()
        if not name:
            raise ApiError(400, f"第 {index + 1} 个标签缺少名称")
        try:
            tag_id = int(raw.get("id") or 0)
            sort = int(raw.get("sort") or 0) or index + 1
        except (TypeError, ValueError) as exc:
            raise ApiError(400, f"第 {index + 1} 个标签的 id/sort 不合法") from exc
        if tag_id <= 0:
            raise ApiError(400, f"第 {index + 1} 个标签缺少 id，无法还原关联")
        out.append(
            {
                "id": tag_id,
                "name": name,
                "sort": sort,
                "created_at": str(raw.get("created_at") or ""),
            }
        )
    return out


def _import_link_rows(
    raw_links: Any, sku_rows: list[dict[str, Any]], tag_rows: list[dict[str, Any]]
) -> list[dict[str, int]]:
    """
    商品↔标签关联。指向不存在商品/标签的行直接丢掉——
    宁可少几个标签，也别让整次导入因为一条脏关联失败。
    """
    if not isinstance(raw_links, list):
        raise ApiError(400, "sku_tags 必须是数组")
    sku_ids = {int(row["id"]) for row in sku_rows}
    tag_ids = {int(row["id"]) for row in tag_rows}
    out: list[dict[str, int]] = []
    for raw in raw_links:
        if not isinstance(raw, dict):
            continue
        try:
            sku_id = int(raw.get("sku_id"))
            tag_id = int(raw.get("tag_id"))
        except (TypeError, ValueError):
            continue
        if sku_id in sku_ids and tag_id in tag_ids:
            out.append({"sku_id": sku_id, "tag_id": tag_id})
    return out


# ---------------------------------------------------------------------------
# 扫码查询
# ---------------------------------------------------------------------------


def lookup(cfg: Any, barcode: str) -> dict[str, Any]:
    """
    扫码/录入前的本地回填：
    1. 先按统一 SKU 找（skus.code = 条码，或老数据批次上的条码别名）；
    2. 找不到再查历史物品里的条码记录；
    3. 都没有返回 source=none，由调用方决定是手填还是走第三方识别。
    """
    code = _upper_code(barcode)
    if not code:
        return {"source": "none", "barcode": ""}

    with db.connect(cfg.db_path) as conn:
        sku = _find_sku_by_barcode(conn, code)
        if sku is not None:
            return {
                "source": "sku",
                "barcode": code,
                "sku_id": int(sku["id"]),
                "name": str(sku.get("name") or ""),
                "category": str(sku.get("category") or ""),
                "unit": str(sku.get("unit") or "件"),
                "location": str(sku.get("location") or ""),
                "brand": str(sku.get("brand") or ""),
                "image": str(sku.get("image") or ""),
            }
        row = conn.execute(
            "SELECT name, category, unit, location FROM items"
            " WHERE barcode = ? ORDER BY updated_at DESC LIMIT 1",
            (code,),
        ).fetchone()

    if row is not None:
        return {"source": "local", "barcode": code, **dict(row)}
    return {"source": "none", "barcode": code}


# ---------------------------------------------------------------------------
# 第三方条码识别（可插拔 provider，见 barcode_api.py）
# ---------------------------------------------------------------------------


def barcode_providers(cfg: Any) -> dict[str, Any]:
    """返回已注册的第三方识别服务与当前配置状态，给前端按钮和设置页用。"""
    return barcode_api.provider_states(cfg)


def lookup_barcode_external(cfg: Any, barcode: str, provider_key: str = "") -> dict[str, Any]:
    """
    按条码调用第三方识别服务。统一返回可展示结构，外部失败不抛 500：

        {barcode, provider, provider_label, configured, found, item, message}

    - 没配置 provider：configured=false，message 提示去哪里配置；
    - 适配器只预留未接入（如当前的万维易源）：configured 按密钥是否填齐，
      found=false，message 说明已预留；
    - 查到商品：found=true，item 里是归一化后的 name / brand / category / unit / image_url。
    """
    code = _upper_code(barcode)
    if not code:
        raise ApiError(400, "缺少 barcode 参数")

    key = barcode_api.normalize_key(provider_key) or barcode_api.normalize_key(
        getattr(cfg, "barcode_api_provider", "")
    )
    result: dict[str, Any] = {
        "barcode": code,
        "provider": key,
        "provider_label": "",
        "configured": False,
        "found": False,
        "item": None,
        "message": "",
    }
    if not key:
        result["message"] = (
            "还没有配置第三方识别服务：在加载项配置（或环境变量）里设置 "
            "barcode_api_provider，并填好 barcode_api_key"
            "（万维易源还需要 barcode_api_secret，极数本源不需要）"
        )
        return result

    provider = barcode_api.get_provider(key)
    if provider is None:
        known = barcode_api.known_keys()
        raise ApiError(400, f"不支持的第三方识别服务：{key}（可选：{known}）")

    result["provider"] = provider.key
    result["provider_label"] = provider.label
    result["configured"] = provider.configured(cfg)

    if not provider.implemented:
        result["message"] = f"{provider.label}识别接口已预留，尚未接入具体调用"
        return result

    missing = provider.missing_config(cfg)
    if missing:
        result["message"] = f"{provider.label}未配置：缺少 {'、'.join(missing)}"
        return result

    try:
        found = provider.lookup(cfg, code)
    except barcode_api.BarcodeProviderError as exc:
        result["message"] = str(exc)
        return result
    except Exception as exc:  # 适配器内部异常也转成可展示消息，不把 500 甩给前端
        result["message"] = f"{provider.label}识别失败：{exc}"
        return result

    if found is None:
        result["message"] = f"{provider.label}没有查到这件商品"
        return result

    result["found"] = True
    result["item"] = {
        "name": str(found.name or "")[:MAX_NAME_LEN],
        "brand": str(found.brand or "")[:MAX_BRAND_NAME_LEN],
        "category": str(found.category or "")[:40],
        "unit": str(found.unit or "")[:8],
        "image_url": str(found.image_url or ""),
    }
    return result
