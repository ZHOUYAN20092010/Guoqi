"""
数据访问层（仓储）：只写 SQL、只回数据，不做业务判断、不抛业务错误。

分层约定：
- 这一层不认识 HTTP，也不认识 cfg，只接收 conn + 参数；
- "该不该让用户改这个值"属于 service，"怎么写进库"属于这里。

【COLUMNS 是可写字段白名单】
新增字段时按顺序改四处，少一处就会出问题：
1. db.SCHEMA 建表语句；
2. 这里的 COLUMNS；
3. insert_item / replace_all 的 INSERT 列表；
4. service._clean() 的校验分支（如果要特殊处理）。
"""

from __future__ import annotations

import sqlite3
from typing import Any

# 允许客户端写入的字段。id / created_at / updated_at 由后端管理，不在此列
COLUMNS = (
    "name",
    "barcode",
    "sku_id",
    "category",
    "ingredient_id",
    "qty",
    "unit",
    "location",
    "group_id",
    "expire_on",
    "produced_on",
    "added_on",
    "note",
    "status",
)


def list_items(
    conn: sqlite3.Connection,
    *,
    filter_key: str,
    keyword: str,
    today: str,
    soon_until: str,
    group_id: int | None = None,
    ingredient_id: int | None = None,
    ingredient_kind: str | None = None,
) -> list[dict[str, Any]]:
    """
    按筛选条件取清单。

    filter_key 的语义：
    - active  在库（真实状态）
    - used    吃掉（真实状态）
    - tossed  扔掉（真实状态）
    - expired 已过期（算出来的：active 且到期日 < 今天）
    - soon    临期（算出来的：active 且到期日在 [今天, 今天+soon_days]）

    group_id：None = 不限分组，0 = 只看未分组，>0 = 只看该分组。
    ingredient_id：同上，None = 不限食材，0 = 只看未归类，>0 = 只看该食材。
    ingredient_kind：None = 不限，'none' = 挂了食材但食材没填大类，其他 = 该大类。
                     （「没挂食材」属于 ingredient_id=0，和这里的 'none' 不是一回事）

    左连 groups / ingredients 把名字一起带出来：前端卡片直接显示、食记那边
    也靠 ingredient 这个字段做菜谱匹配，都不用二次查询。
    注意：join 之后所有列名都要写 items. 前缀，否则 name / id 会歧义报错。
    """
    sql = (
        "SELECT items.*, COALESCE(groups.name, '') AS group_name,"
        " COALESCE(ingredients.name, '') AS ingredient,"
        " COALESCE(ingredients.kind, '') AS ingredient_kind,"
        # 别名给「食记」用：「西红柿」要能对上食材「番茄」。这里是逗号分隔的字符串
        " COALESCE(ingredients.aliases, '') AS ingredient_aliases,"
        # 主图借商品档案的：手工散装条目没有 sku_id，子查询自然是空串，前端显示首字占位
        " COALESCE((SELECT skus.image FROM skus WHERE skus.id = items.sku_id), '') AS image"
        " FROM items LEFT JOIN groups ON groups.id = items.group_id"
        " LEFT JOIN ingredients ON ingredients.id = items.ingredient_id"
        " WHERE 1=1"
    )
    params: list[Any] = []

    if filter_key == "active":
        sql += " AND items.status = 'active'"
    elif filter_key == "used":
        sql += " AND items.status = 'used'"
    elif filter_key == "tossed":
        sql += " AND items.status = 'tossed'"
    elif filter_key == "expired":
        sql += " AND items.status = 'active' AND items.expire_on != '' AND items.expire_on < ?"
        params.append(today)
    elif filter_key == "soon":
        sql += (
            " AND items.status = 'active' AND items.expire_on != ''"
            " AND items.expire_on >= ? AND items.expire_on <= ?"
        )
        params.extend([today, soon_until])

    if group_id is not None:
        sql += " AND items.group_id = ?"
        params.append(group_id)

    if ingredient_id is not None:
        sql += " AND items.ingredient_id = ?"
        params.append(ingredient_id)

    # 大类筛选：侧栏「食材」段按肉类 / 蔬菜 / 调料那几档点进来时用。
    # 只按 ingredients.kind 过滤，没挂食材的记录（ingredient_id=0）任何大类都不属于。
    if ingredient_kind == "none":
        sql += " AND items.ingredient_id != 0 AND COALESCE(ingredients.kind, '') = ''"
    elif ingredient_kind:
        sql += " AND ingredients.kind = ?"
        params.append(ingredient_kind)

    # 搜索：名称 / 条码 / 位置三个字段模糊匹配
    if keyword:
        sql += " AND (items.name LIKE ? OR items.barcode LIKE ? OR items.location LIKE ?)"
        like = f"%{keyword}%"
        params.extend([like, like, like])

    # 有日期的排前面，按到期日升序；没填日期的沉底
    sql += (
        " ORDER BY CASE WHEN items.expire_on = '' THEN 1 ELSE 0 END,"
        " items.expire_on ASC, items.id DESC"
    )
    return [dict(row) for row in conn.execute(sql, params)]


def get_item(conn: sqlite3.Connection, item_id: int) -> dict[str, Any] | None:
    """取单条，不存在返回 None（由 service 决定要不要报 404）。"""
    row = conn.execute(
        "SELECT items.*,"
        " COALESCE(ingredients.name, '') AS ingredient,"
        " COALESCE(ingredients.kind, '') AS ingredient_kind,"
        " COALESCE(ingredients.aliases, '') AS ingredient_aliases,"
        " COALESCE((SELECT skus.image FROM skus WHERE skus.id = items.sku_id), '') AS image"
        " FROM items LEFT JOIN ingredients ON ingredients.id = items.ingredient_id"
        " WHERE items.id = ?",
        (item_id,),
    ).fetchone()
    return dict(row) if row else None


def insert_item(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    """插入并返回新 id。data 必须已补齐所有字段。"""
    conn.execute(
        """
        INSERT INTO items (name, barcode, sku_id, category, ingredient_id, qty, unit, location,
                           group_id, expire_on, produced_on, added_on, note, status,
                           created_at, updated_at)
        VALUES (:name, :barcode, :sku_id, :category, :ingredient_id, :qty, :unit, :location,
                :group_id, :expire_on, :produced_on, :added_on, :note, :status,
                :created_at, :updated_at)
        """,
        data,
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def update_item(conn: sqlite3.Connection, item_id: int, data: dict[str, Any]) -> None:
    """整行更新。data 需含 COLUMNS 全部字段 + updated_at（service 会先合并旧值）。"""
    assignments = ", ".join(f"{col} = :{col}" for col in COLUMNS)
    payload = {**data, "id": item_id}
    conn.execute(f"UPDATE items SET {assignments}, updated_at = :updated_at WHERE id = :id", payload)


def delete_item(conn: sqlite3.Connection, item_id: int) -> None:
    """物理删除。要改成软删除的话，加 deleted_at 字段并把这里换成 UPDATE。"""
    conn.execute("DELETE FROM items WHERE id = ?", (item_id,))


# ---------------------------------------------------------------------------
# 统计相关：均为只读计数，供 service.build_stats() 组装
# ---------------------------------------------------------------------------


def count_active(conn: sqlite3.Connection) -> int:
    """在库总数。"""
    return int(conn.execute("SELECT COUNT(*) FROM items WHERE status = 'active'").fetchone()[0])


def count_expired(conn: sqlite3.Connection, today: str) -> int:
    """已过期：在库 + 有日期 + 到期日早于今天。"""
    row = conn.execute(
        "SELECT COUNT(*) FROM items"
        " WHERE status = 'active' AND expire_on != '' AND expire_on < ?",
        (today,),
    ).fetchone()
    return int(row[0])


def count_soon(conn: sqlite3.Connection, today: str, soon_until: str) -> int:
    """临期：在库 + 到期日落在 [今天, 今天+soon_days]。"""
    row = conn.execute(
        "SELECT COUNT(*) FROM items"
        " WHERE status = 'active' AND expire_on != ''"
        " AND expire_on >= ? AND expire_on <= ?",
        (today, soon_until),
    ).fetchone()
    return int(row[0])


def next_due(conn: sqlite3.Connection, today: str) -> sqlite3.Row | None:
    """
    最近到期的那件。

    口径（第一版踩过坑）：
    优先在"未过期"里取最早的一件；全过期了才退回"过期最晚"的一件，
    否则会把早就过期的牛奶当成"最近到期"。
    """
    row = conn.execute(
        "SELECT name, expire_on FROM items"
        " WHERE status = 'active' AND expire_on != '' AND expire_on >= ?"
        " ORDER BY expire_on ASC LIMIT 1",
        (today,),
    ).fetchone()
    if row is not None:
        return row
    return conn.execute(
        "SELECT name, expire_on FROM items"
        " WHERE status = 'active' AND expire_on != ''"
        " ORDER BY expire_on DESC LIMIT 1"
    ).fetchone()


# ---------------------------------------------------------------------------
# 导入导出
# ---------------------------------------------------------------------------


def all_items(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """全量导出（含已吃掉/扔掉的），按 id 升序方便人看。"""
    return [dict(row) for row in conn.execute("SELECT * FROM items ORDER BY id ASC")]


def replace_all(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    """
    全量替换：先清空再逐条插入，整体在一个事务里（connect 负责 commit）。
    导入是"替换"而不是"合并"，与 v1 行为一致。
    """
    conn.execute("DELETE FROM items")
    for row in rows:
        conn.execute(
            """
            INSERT INTO items (name, barcode, sku_id, category, ingredient_id, qty, unit, location,
                               group_id, expire_on, produced_on, added_on, note, status,
                               created_at, updated_at)
            VALUES (:name, :barcode, :sku_id, :category, :ingredient_id, :qty, :unit, :location,
                    :group_id, :expire_on, :produced_on, :added_on, :note, :status,
                    :created_at, :updated_at)
            """,
            row,
        )
    return len(rows)


# ---------------------------------------------------------------------------
# 分组：侧栏的数据来源
# ---------------------------------------------------------------------------


def list_groups(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """
    所有分组 + 每组在库数量。

    count 只统计 status='active'，因为侧栏计数跟清单默认的「在库」筛选对齐；
    已吃掉/扔掉的还挂在原分组上，但不占计数。
    """
    rows = conn.execute(
        """
        SELECT groups.id, groups.name, groups.sort, groups.created_at,
               (SELECT COUNT(*) FROM items
                 WHERE items.group_id = groups.id AND items.status = 'active') AS count
        FROM groups
        ORDER BY groups.sort ASC, groups.id ASC
        """
    )
    return [dict(row) for row in rows]


def count_ungrouped(conn: sqlite3.Connection) -> int:
    """未分组（group_id = 0）的在库数量，侧栏「未分组」那一行用。"""
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM items WHERE group_id = 0 AND status = 'active'"
        ).fetchone()[0]
    )


def get_group(conn: sqlite3.Connection, group_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, name, sort, created_at FROM groups WHERE id = ?", (group_id,)
    ).fetchone()
    return dict(row) if row else None


def find_group_by_name(
    conn: sqlite3.Connection, name: str, exclude_id: int = 0
) -> dict[str, Any] | None:
    """重名检查用。exclude_id 是"重命名时排除自己"。"""
    row = conn.execute(
        "SELECT id, name FROM groups WHERE name = ? AND id != ?", (name, exclude_id)
    ).fetchone()
    return dict(row) if row else None


def max_sort(conn: sqlite3.Connection) -> int:
    """新分组追加到末尾：取当前最大 sort，没有分组时返回 0。"""
    row = conn.execute("SELECT COALESCE(MAX(sort), 0) FROM groups").fetchone()
    return int(row[0])


def insert_group(conn: sqlite3.Connection, name: str, sort: int, created_at: str) -> int:
    conn.execute(
        "INSERT INTO groups (name, sort, created_at) VALUES (?, ?, ?)",
        (name, sort, created_at),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def rename_group(conn: sqlite3.Connection, group_id: int, name: str) -> None:
    conn.execute("UPDATE groups SET name = ? WHERE id = ?", (name, group_id))


def count_group_items(conn: sqlite3.Connection, group_id: int) -> int:
    """组内条目总数（含吃掉/扔掉），删除前告知用户用。"""
    return int(
        conn.execute("SELECT COUNT(*) FROM items WHERE group_id = ?", (group_id,)).fetchone()[0]
    )


def delete_group(conn: sqlite3.Connection, group_id: int) -> None:
    """
    删分组：先把组内条目的 group_id 归零（变未分组），再删分组。
    这样删组不会连带删掉物品数据——这是刻意的，物品比分组重要。
    """
    conn.execute("UPDATE items SET group_id = 0 WHERE group_id = ?", (group_id,))
    conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))


# ---------------------------------------------------------------------------
# 商品档案 + 库存
# ---------------------------------------------------------------------------

# 商品可写字段白名单。和 items 的 COLUMNS 分开，两者别混用
SKU_COLUMNS = (
    "code",
    "name",
    "category",
    "ingredient_id",
    "unit",
    "location",
    "group_id",
    "shelf_life_days",
    "note",
    "brand_id",
    "image",
)

# 列表和详情都要带这三个派生值：在库数量、在库批次数、最近到期日。
# 用相关子查询而不是 JOIN + GROUP BY，是因为这里永远只查单个/少量商品，
# 子查询写法更直白，也不会因为 join 把空商品的 stock 变成 NULL。
# brand 也走子查询：品牌名改了这里自动跟着变，商品行不用回写冗余字段。
_SKU_SELECT = (
    "SELECT skus.*,"
    " COALESCE((SELECT SUM(items.qty) FROM items"
    "   WHERE items.sku_id = skus.id AND items.status = 'active'), 0) AS stock,"
    " (SELECT COUNT(*) FROM items"
    "   WHERE items.sku_id = skus.id AND items.status = 'active') AS batches,"
    " COALESCE((SELECT MIN(items.expire_on) FROM items"
    "   WHERE items.sku_id = skus.id AND items.status = 'active'"
    "   AND items.expire_on != ''), '') AS next_expire_on,"
    # 进度条的起点：跟 next_expire_on 同一批次（最早到期的那批）的生产日期。
    # 没填生产日期就用添加日期，再没有才退回入库日，这样老数据也能画进度。
    " COALESCE((SELECT COALESCE(NULLIF(items.produced_on, ''), NULLIF(items.added_on, ''),"
    "   substr(items.created_at, 1, 10))"
    "   FROM items WHERE items.sku_id = skus.id AND items.status = 'active'"
    "   AND items.expire_on != ''"
    "   ORDER BY items.expire_on ASC, items.id ASC LIMIT 1), '') AS next_start_on,"
    " COALESCE((SELECT name FROM brands WHERE brands.id = skus.brand_id), '') AS brand,"
    # 食材名：改名后商品卡片和食记都自动跟着变，不用回写
    " COALESCE((SELECT name FROM ingredients WHERE ingredients.id = skus.ingredient_id), '')"
    "   AS ingredient"
    " FROM skus"
)


def list_skus(
    conn: sqlite3.Connection,
    keyword: str = "",
    tag_id: int = 0,
    brand_id: int = 0,
) -> list[dict[str, Any]]:
    """
    商品库列表。按最近改动排序——刚录的商品应该排在最上面。

    tag_id > 0 时只留挂了这个标签的商品（走 sku_tags 子查询，不 join 免重复行）；
    brand_id > 0 同理，按品牌筛。关键词顺带搜品牌名，输入「伊利」能出它家所有商品。
    """
    sql = _SKU_SELECT + " WHERE 1=1"
    params: list[Any] = []
    if keyword:
        like = f"%{keyword}%"
        sql += (
            " AND (skus.name LIKE ? OR skus.code LIKE ? OR skus.location LIKE ?"
            " OR skus.brand_id IN (SELECT id FROM brands WHERE name LIKE ?))"
        )
        params.extend([like, like, like, like])
    if tag_id:
        sql += " AND skus.id IN (SELECT sku_id FROM sku_tags WHERE tag_id = ?)"
        params.append(tag_id)
    if brand_id:
        sql += " AND skus.brand_id = ?"
        params.append(brand_id)
    sql += " ORDER BY skus.updated_at DESC, skus.id DESC"
    return _attach_tags(conn, [dict(row) for row in conn.execute(sql, params)])


def get_sku(conn: sqlite3.Connection, sku_id: int) -> dict[str, Any] | None:
    row = conn.execute(_SKU_SELECT + " WHERE skus.id = ?", (sku_id,)).fetchone()
    if row is None:
        return None
    return _attach_tags(conn, [dict(row)])[0]


def get_sku_by_code(conn: sqlite3.Connection, code: str) -> dict[str, Any] | None:
    """扫码定位。调用方负责把码统一成大写并去空格。"""
    row = conn.execute(_SKU_SELECT + " WHERE skus.code = ?", (code,)).fetchone()
    if row is None:
        return None
    return _attach_tags(conn, [dict(row)])[0]


def find_sku_by_code(
    conn: sqlite3.Connection, code: str, exclude_id: int = 0
) -> dict[str, Any] | None:
    """重码检查。exclude_id 是"改名时排除自己"。"""
    row = conn.execute(
        "SELECT id, code FROM skus WHERE code = ? AND id != ?", (code, exclude_id)
    ).fetchone()
    return dict(row) if row else None


def find_sku_suggestions(
    conn: sqlite3.Connection, keyword: str, limit: int = 8
) -> list[dict[str, Any]]:
    """
    名称联想：录入页输入时按名字模糊找已有商品档案，用于自动补全属性。

    只回补全要用的轻字段，不带 stock / batches 这些统计列。
    keyword 非空时做包含匹配（LIKE %kw%），按最近改动排序——刚录的最常用。
    """
    sql = (
        "SELECT id, name, code, category, unit, location, group_id,"
        " ingredient_id, shelf_life_days FROM skus WHERE name LIKE ?"
        " ORDER BY skus.updated_at DESC, skus.id DESC LIMIT ?"
    )
    return [
        dict(row)
        for row in conn.execute(sql, (f"%{keyword}%", int(limit)))
    ]


def find_sku_by_name(
    conn: sqlite3.Connection, name: str, exclude_id: int = 0
) -> dict[str, Any] | None:
    """
    按名称精确找商品档案。商品录入的同名归并用；exclude_id 排除自己。

    COLLATE NOCASE 只影响英文大小写；中文仍是逐字精确匹配——
    「鸡蛋」不会吃到「土鸡蛋」，这点很重要，归并错比不归并更糟。
    """
    row = conn.execute(
        "SELECT * FROM skus WHERE name = ? COLLATE NOCASE AND id != ? LIMIT 1",
        (name, exclude_id),
    ).fetchone()
    return dict(row) if row else None


def attach_same_name_items(conn: sqlite3.Connection, name: str, sku_id: int) -> int:
    """
    把库里所有同名散装条目挂到这个档案下，返回挂过去的条数。

    只动 sku_id=0 的散装条目，且名称逐字精确匹配——历史数据里同名的
    条目是「同一个东西买了几次」，归到一档各算一批才对；不同名的绝不碰。
    只补 sku_id，不碰数量/日期/状态，归并前后清单看起来完全一样。
    """
    cur = conn.execute(
        "UPDATE items SET sku_id = ? WHERE sku_id = 0 AND name = ? COLLATE NOCASE",
        (sku_id, name),
    )
    return int(cur.rowcount or 0)


def attach_same_barcode_items(conn: sqlite3.Connection, barcode: str, sku_id: int) -> int:
    """把库里同条码的散装条目挂到这个 SKU 下，返回挂过去的条数。"""
    if not barcode:
        return 0
    cur = conn.execute(
        "UPDATE items SET sku_id = ? WHERE sku_id = 0 AND barcode = ?",
        (sku_id, barcode),
    )
    return int(cur.rowcount or 0)


def get_sku_by_item_barcode(conn: sqlite3.Connection, barcode: str) -> dict[str, Any] | None:
    """
    兼容老数据：老 SKU 的 code 还是自建码，但它的批次上记过包装条码。
    扫到/录入这个条码时，仍然应该定位到同一个 SKU。
    """
    if not barcode:
        return None
    row = conn.execute(
        "SELECT sku_id FROM items WHERE barcode = ? AND sku_id > 0"
        " ORDER BY updated_at DESC, id DESC LIMIT 1",
        (barcode,),
    ).fetchone()
    if row is None:
        return None
    return get_sku(conn, int(row["sku_id"]))


def set_sku_code(conn: sqlite3.Connection, sku_id: int, code: str, updated_at: str) -> None:
    """给还没有条码的 SKU 补绑包装条码（统一 SKU 时用）。"""
    conn.execute(
        "UPDATE skus SET code = ?, updated_at = ? WHERE id = ?",
        (code, updated_at, sku_id),
    )


def insert_sku(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    conn.execute(
        """
        INSERT INTO skus (code, name, category, ingredient_id, unit, location, group_id,
                          shelf_life_days, note, brand_id, image, created_at, updated_at)
        VALUES (:code, :name, :category, :ingredient_id, :unit, :location, :group_id,
                :shelf_life_days, :note, :brand_id, :image, :created_at, :updated_at)
        """,
        data,
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def update_sku(conn: sqlite3.Connection, sku_id: int, data: dict[str, Any]) -> None:
    """整行更新，data 需含 SKU_COLUMNS 全部字段 + updated_at。"""
    assignments = ", ".join(f"{col} = :{col}" for col in SKU_COLUMNS)
    conn.execute(
        f"UPDATE skus SET {assignments}, updated_at = :updated_at WHERE id = :id",
        {**data, "id": sku_id},
    )


def delete_sku(conn: sqlite3.Connection, sku_id: int) -> None:
    """
    删商品档案。不连带删批次——历史记录还挂在 items 上（sku_id 指向已删的商品），
    想彻底清掉得先出库。service 会在有在库批次时直接拒绝。
    """
    conn.execute("DELETE FROM skus WHERE id = ?", (sku_id,))


def sku_stock(conn: sqlite3.Connection, sku_id: int) -> float:
    row = conn.execute(
        "SELECT COALESCE(SUM(qty), 0) FROM items WHERE sku_id = ? AND status = 'active'",
        (sku_id,),
    ).fetchone()
    return float(row[0])


def sku_batches(
    conn: sqlite3.Connection, sku_id: int, only_active: bool = True
) -> list[dict[str, Any]]:
    """
    该商品的批次，按先到期先出（FEFO）排好：有日期的按日期升序，没日期的沉底。
    出库直接按这个顺序扣，不用再排一次。

    only_active=False 时连吃掉/扔掉的批次也返回——编辑页按添加时间给批次编号、
    每批单独改状态，历史批次也得在列表里占一个号，不然编号会跳。
    """
    sql = "SELECT * FROM items WHERE sku_id = ?"
    if only_active:
        sql += " AND status = 'active'"
    sql += " ORDER BY CASE WHEN expire_on = '' THEN 1 ELSE 0 END, expire_on ASC, id ASC"
    rows = conn.execute(sql, (sku_id,))
    return [dict(row) for row in rows]


def ingredient_batches(conn: sqlite3.Connection, ingredient_id: int) -> list[dict[str, Any]]:
    """
    该食材的在库批次，排序口径和 sku_batches 一致：先到期先出，没日期的沉底。

    这里按 ingredient_id 查，不按 sku_id：食材页记的批次 sku_id=0，
    商品档案入库的批次 sku_id>0，但两者都挂了同一个食材，应当一起出现，
    否则「鸡蛋」在食材页会漏掉那些从「鸡蛋」商品入库的批次。
    """
    rows = conn.execute(
        "SELECT items.*, COALESCE((SELECT skus.name FROM skus"
        " WHERE skus.id = items.sku_id), '') AS sku_name"
        " FROM items WHERE items.ingredient_id = ? AND items.status = 'active'"
        " ORDER BY CASE WHEN items.expire_on = '' THEN 1 ELSE 0 END,"
        " items.expire_on ASC, items.id ASC",
        (ingredient_id,),
    )
    return [dict(row) for row in rows]


def set_item_qty(
    conn: sqlite3.Connection, item_id: int, qty: float, status: str, updated_at: str
) -> None:
    """出库扣量：只动数量和状态，其余字段保持不变。"""
    conn.execute(
        "UPDATE items SET qty = ?, status = ?, updated_at = ? WHERE id = ?",
        (qty, status, updated_at, item_id),
    )


def count_sku_items(conn: sqlite3.Connection, sku_id: int) -> int:
    """该商品关联的批次总数（含已吃掉/扔掉），删除前告知用户用。"""
    return int(
        conn.execute("SELECT COUNT(*) FROM items WHERE sku_id = ?", (sku_id,)).fetchone()[0]
    )


def detach_sku_items(conn: sqlite3.Connection, sku_id: int) -> None:
    """
    删商品前把历史批次解绑（sku_id 归零），避免留下指向不存在商品的悬空引用。
    条目本身保留——吃掉/扔掉的历史不该因为删档案而消失。
    """
    conn.execute("UPDATE items SET sku_id = 0 WHERE sku_id = ?", (sku_id,))


# ---------------------------------------------------------------------------
# 食材字典：商品档案和批次共用的一层归类，食记按它判断能不能做菜
# ---------------------------------------------------------------------------
#
# 和 brands 的相似处：记录上存 id，改名不用回写，展示时 join 出来。
# 和 brands 的区别：食材同时挂在**批次**（items）上——真正决定「冰箱里有没有这颗蛋」
# 的是批次，不是商品档案。商品档案上的食材只在入库时带过去。
#
# count 分开给两个数：item_count（在库批次）给侧栏筛选和「冰箱里有多少」，
# sku_count（商品档案）给管理页显示「这个食材被多少个商品用到」。


_INGREDIENT_SELECT = (
    "SELECT ingredients.id, ingredients.name, ingredients.kind, ingredients.aliases,"
    " ingredients.unit, ingredients.sort, ingredients.created_at,"
    " (SELECT COUNT(*) FROM items"
    "   WHERE items.ingredient_id = ingredients.id AND items.status = 'active') AS item_count,"
    " (SELECT COUNT(*) FROM skus WHERE skus.ingredient_id = ingredients.id) AS sku_count"
    " FROM ingredients"
)


def list_ingredients(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """
    全部食材 + 在库批次 / 商品档案的引用数。

    排序按大类再按 sort，但大类**不在这里排**：SQLite 按 UTF-8 字节排中文，
    顺序会变成「主食、蔬菜、水果…」这种看不懂的样子。真正的展示顺序由
    service.list_ingredients 按 INGREDIENT_KINDS 的固定顺序重排。
    """
    rows = conn.execute(
        _INGREDIENT_SELECT + " ORDER BY ingredients.sort ASC, ingredients.id ASC"
    )
    return [dict(row) for row in rows]


def get_ingredient(conn: sqlite3.Connection, ingredient_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        _INGREDIENT_SELECT + " WHERE ingredients.id = ?", (ingredient_id,)
    ).fetchone()
    return dict(row) if row else None


def find_ingredient_by_name(
    conn: sqlite3.Connection, name: str, exclude_id: int = 0
) -> dict[str, Any] | None:
    """重名检查。exclude_id 是「改名时排除自己」。COLLATE NOCASE 管英文大小写。"""
    row = conn.execute(
        "SELECT id, name FROM ingredients WHERE name = ? COLLATE NOCASE AND id != ?",
        (name, exclude_id),
    ).fetchone()
    return dict(row) if row else None


def max_ingredient_sort(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(sort), 0) FROM ingredients").fetchone()
    return int(row[0])


def insert_ingredient(
    conn: sqlite3.Connection,
    name: str,
    kind: str,
    aliases: str,
    unit: str,
    sort: int,
    created_at: str,
) -> int:
    conn.execute(
        "INSERT INTO ingredients (name, kind, aliases, unit, sort, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (name, kind, aliases, unit, sort, created_at),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def update_ingredient(
    conn: sqlite3.Connection,
    ingredient_id: int,
    name: str,
    kind: str,
    aliases: str,
    unit: str,
) -> None:
    """改名 / 换大类 / 改别名。记录上存的是 id，不需要回写。"""
    conn.execute(
        "UPDATE ingredients SET name = ?, kind = ?, aliases = ?, unit = ? WHERE id = ?",
        (name, kind, aliases, unit, ingredient_id),
    )


def count_ingredient_usage(conn: sqlite3.Connection, ingredient_id: int) -> int:
    """被多少条记录引用（批次 + 商品档案，含已吃掉/扔掉的批次）。删除前拦一下。"""
    row = conn.execute(
        "SELECT (SELECT COUNT(*) FROM items WHERE ingredient_id = ?)"
        "     + (SELECT COUNT(*) FROM skus  WHERE ingredient_id = ?)",
        (ingredient_id, ingredient_id),
    ).fetchone()
    return int(row[0])


def delete_ingredient(conn: sqlite3.Connection, ingredient_id: int) -> None:
    """
    删食材。调用方（service）已经拦过「还有记录在用」，
    这里仍然先把引用归零再删，避免以后有人绕过 service 直接调时留下悬空 id。
    """
    conn.execute("UPDATE items SET ingredient_id = 0 WHERE ingredient_id = ?", (ingredient_id,))
    conn.execute("UPDATE skus SET ingredient_id = 0 WHERE ingredient_id = ?", (ingredient_id,))
    conn.execute("DELETE FROM ingredients WHERE id = ?", (ingredient_id,))


def count_untagged_active(conn: sqlite3.Connection) -> int:
    """在库但没归类的条数。侧栏「未归类」那个数字，用来提醒去补。"""
    return int(
        conn.execute(
            "SELECT COUNT(*) FROM items WHERE status = 'active' AND ingredient_id = 0"
        ).fetchone()[0]
    )


def untagged_records(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """还没归到食材的记录（批次 + 商品档案），「按名称自动归类」用。"""
    rows = conn.execute(
        "SELECT 'item' AS target, id, name FROM items WHERE ingredient_id = 0"
        " UNION ALL"
        " SELECT 'sku' AS target, id, name FROM skus WHERE ingredient_id = 0"
        " ORDER BY target ASC, id ASC"
    )
    return [dict(row) for row in rows]


def set_record_ingredient(
    conn: sqlite3.Connection, target: str, record_id: int, ingredient_id: int
) -> None:
    """给一条批次或商品档案挂食材。target 只认 item / sku，白名单挡住拼接注入。"""
    if target == "item":
        conn.execute("UPDATE items SET ingredient_id = ? WHERE id = ?", (ingredient_id, record_id))
    elif target == "sku":
        conn.execute("UPDATE skus SET ingredient_id = ? WHERE id = ?", (ingredient_id, record_id))
    else:
        raise ValueError(f"未知的记录类型: {target}")


def all_ingredients(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """导出：保留 id，items / skus 的 ingredient_id 靠它关联。"""
    rows = conn.execute(
        "SELECT id, name, kind, aliases, unit, sort, created_at FROM ingredients ORDER BY id ASC"
    )
    return [dict(row) for row in rows]


def replace_ingredients(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    """先清后写，保留原 id——批次和商品档案直接指过来。"""
    conn.execute("DELETE FROM ingredients")
    for row in rows:
        conn.execute(
            "INSERT INTO ingredients (id, name, kind, aliases, unit, sort, created_at)"
            " VALUES (:id, :name, :kind, :aliases, :unit, :sort, :created_at)",
            {
                "id": int(row.get("id") or 0),
                "name": str(row.get("name") or ""),
                "kind": str(row.get("kind") or ""),
                "aliases": str(row.get("aliases") or ""),
                "unit": str(row.get("unit") or ""),
                "sort": int(row.get("sort") or 0),
                "created_at": str(row.get("created_at") or ""),
            },
        )
    return len(rows)


# ---------------------------------------------------------------------------
# 品牌：商品档案的归属方，品牌自己还有一层分类
# ---------------------------------------------------------------------------
#
# 三层关系别搞混：
# - groups 管清单（items）的归属；
# - brands 管商品（skus）的归属，且品牌自己按 category 归拢，侧栏按这个分组显示；
# - tags 管商品的描述，多对多。
# 一个商品只能属于一个品牌（brand_id 单值），这点和 tags 不一样。


def list_brands(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """
    所有品牌 + 各自的商品档案数。侧栏品牌段的数据来源。

    排序按分类名再按品牌 sort：侧栏要按分类归组，
    同一分类的行必须连在一起，所以先排 category。
    """
    rows = conn.execute(
        """
        SELECT brands.id, brands.name, brands.category, brands.sort,
               (SELECT COUNT(*) FROM skus WHERE skus.brand_id = brands.id) AS count
        FROM brands
        ORDER BY CASE WHEN brands.category = '' THEN 1 ELSE 0 END,
                 brands.category ASC, brands.sort ASC, brands.id ASC
        """
    )
    return [dict(row) for row in rows]


def get_brand(conn: sqlite3.Connection, brand_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, name, category, sort, created_at FROM brands WHERE id = ?", (brand_id,)
    ).fetchone()
    return dict(row) if row else None


def find_brand_by_name(
    conn: sqlite3.Connection, name: str, exclude_id: int = 0
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, name FROM brands WHERE name = ? AND id != ?", (name, exclude_id)
    ).fetchone()
    return dict(row) if row else None


def max_brand_sort(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(sort), 0) FROM brands").fetchone()
    return int(row[0])


def insert_brand(
    conn: sqlite3.Connection, name: str, category: str, sort: int, created_at: str
) -> int:
    conn.execute(
        "INSERT INTO brands (name, category, sort, created_at) VALUES (?, ?, ?, ?)",
        (name, category, sort, created_at),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def update_brand(
    conn: sqlite3.Connection, brand_id: int, name: str, category: str
) -> None:
    """改名/改分类。商品上存的是 id，不需要回写 skus。"""
    conn.execute(
        "UPDATE brands SET name = ?, category = ? WHERE id = ?",
        (name, category, brand_id),
    )


def count_brand_skus(conn: sqlite3.Connection, brand_id: int) -> int:
    return int(
        conn.execute("SELECT COUNT(*) FROM skus WHERE brand_id = ?", (brand_id,)).fetchone()[0]
    )


def delete_brand(conn: sqlite3.Connection, brand_id: int) -> None:
    """删品牌把商品上的 brand_id 归零（变无品牌），商品本身不动。"""
    conn.execute("UPDATE skus SET brand_id = 0 WHERE brand_id = ?", (brand_id,))
    conn.execute("DELETE FROM brands WHERE id = ?", (brand_id,))


def brand_ids_by_sku(conn: sqlite3.Connection, sku_ids: list[int]) -> dict[int, dict[str, Any]]:
    """批量取商品对应的品牌（id + 名字 + 分类），打印页/卡片要一次拿全。"""
    if not sku_ids:
        return {}
    placeholders = ",".join("?" * len(sku_ids))
    rows = conn.execute(
        "SELECT skus.id AS sku_id, brands.id, brands.name, brands.category"
        " FROM skus JOIN brands ON brands.id = skus.brand_id"
        f" WHERE skus.id IN ({placeholders})",
        sku_ids,
    )
    return {int(row["sku_id"]): dict(row) for row in rows}


# 导出：品牌 id 要保留，skus.brand_id 靠它关联
def all_brands(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, name, category, sort, created_at FROM brands ORDER BY id ASC"
    )
    return [dict(row) for row in rows]


def replace_brands(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    """先清后写，保留原 id——商品上的 brand_id 直接指过来。"""
    conn.execute("DELETE FROM brands")
    for row in rows:
        conn.execute(
            "INSERT INTO brands (id, name, category, sort, created_at)"
            " VALUES (:id, :name, :category, :sort, :created_at)",
            {
                "id": int(row.get("id") or 0),
                "name": str(row.get("name") or ""),
                "category": str(row.get("category") or ""),
                "sort": int(row.get("sort") or 0),
                "created_at": str(row.get("created_at") or ""),
            },
        )
    return len(rows)


# ---------------------------------------------------------------------------
# 标签：商品档案的多选描述
# ---------------------------------------------------------------------------
#
# 和分组是两套东西，别混：
# - groups 是归属，一件东西只能在一个组，计数看在库数量；
# - tags 是描述，一个商品可挂多个，计数看档案数量（不看库存）。


def list_tags(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """所有标签 + 每个标签下的商品档案数。侧栏标签段的数据来源。"""
    rows = conn.execute(
        """
        SELECT tags.id, tags.name, tags.sort,
               (SELECT COUNT(*) FROM sku_tags WHERE sku_tags.tag_id = tags.id) AS count
        FROM tags
        ORDER BY tags.sort ASC, tags.id ASC
        """
    )
    return [dict(row) for row in rows]


def get_tag(conn: sqlite3.Connection, tag_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, name, sort FROM tags WHERE id = ?", (tag_id,)
    ).fetchone()
    return dict(row) if row else None


def find_tag_by_name(
    conn: sqlite3.Connection, name: str, exclude_id: int = 0
) -> dict[str, Any] | None:
    """get-or-create 和重命名查重共用。exclude_id 用来排除自己。"""
    row = conn.execute(
        "SELECT id, name FROM tags WHERE name = ? AND id != ?", (name, exclude_id)
    ).fetchone()
    return dict(row) if row else None


def max_tag_sort(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(sort), 0) FROM tags").fetchone()
    return int(row[0])


def insert_tag(conn: sqlite3.Connection, name: str, sort: int, created_at: str) -> int:
    conn.execute(
        "INSERT INTO tags (name, sort, created_at) VALUES (?, ?, ?)",
        (name, sort, created_at),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def rename_tag(conn: sqlite3.Connection, tag_id: int, name: str) -> None:
    """商品上存的是关联 id，改名不需要动 sku_tags，展示时 join 出来的名字自动变。"""
    conn.execute("UPDATE tags SET name = ? WHERE id = ?", (name, tag_id))


def count_tag_skus(conn: sqlite3.Connection, tag_id: int) -> int:
    return int(
        conn.execute("SELECT COUNT(*) FROM sku_tags WHERE tag_id = ?", (tag_id,)).fetchone()[0]
    )


def delete_tag(conn: sqlite3.Connection, tag_id: int) -> None:
    """删标签只删关联，商品本身不动——标签是描述，不是归属。"""
    conn.execute("DELETE FROM sku_tags WHERE tag_id = ?", (tag_id,))
    conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))


def tag_map(conn: sqlite3.Connection, sku_ids: list[int]) -> dict[int, list[str]]:
    """一次查出这批商品各自的标签名，避免每行查一次（N+1）。"""
    if not sku_ids:
        return {}
    placeholders = ",".join("?" * len(sku_ids))
    rows = conn.execute(
        "SELECT sku_tags.sku_id, tags.name FROM sku_tags"
        " JOIN tags ON tags.id = sku_tags.tag_id"
        f" WHERE sku_tags.sku_id IN ({placeholders})"
        " ORDER BY tags.sort ASC, tags.id ASC",
        sku_ids,
    )
    out: dict[int, list[str]] = {}
    for row in rows:
        out.setdefault(int(row["sku_id"]), []).append(str(row["name"]))
    return out


def _attach_tags(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给商品行补上 tags 字段（字符串数组）。列表和详情共用，口径只留一份。"""
    mapping = tag_map(conn, [int(r["id"]) for r in rows])
    for row in rows:
        row["tags"] = mapping.get(int(row["id"]), [])
    return rows


def set_sku_tags(conn: sqlite3.Connection, sku_id: int, tag_ids: list[int]) -> None:
    """
    全量替换某商品的标签。先清后插，调用方负责把名字解析成 id。
    标签编辑是整份提交的，不需要增量合并。
    """
    conn.execute("DELETE FROM sku_tags WHERE sku_id = ?", (sku_id,))
    if tag_ids:
        conn.executemany(
            "INSERT OR IGNORE INTO sku_tags (sku_id, tag_id) VALUES (?, ?)",
            [(sku_id, tid) for tid in tag_ids],
        )


def clear_sku_tags(conn: sqlite3.Connection, sku_id: int) -> None:
    """删商品时清掉它的标签关联，避免 sku_tags 里留下指向不存在商品的死行。"""
    conn.execute("DELETE FROM sku_tags WHERE sku_id = ?", (sku_id,))


def count_skus(conn: sqlite3.Connection) -> int:
    """商品档案总数，侧栏「全部商品」用。和标签计数分开算，别用 list 的长度。"""
    return int(conn.execute("SELECT COUNT(*) FROM skus").fetchone()[0])


# ---------------------------------------------------------------------------
# 全量导出 / 导入：商品档案和标签也要一起走
# ---------------------------------------------------------------------------
#
# 只导 items 是不够的：换台机器恢复后，批次上的 sku_id 指向不存在的商品，
# 扫码、库存、标签全废。所以四张表一起导，并且**保留原 id**——
# items.sku_id 和 sku_tags 都靠 id 关联，重新编号等于把关系撕断。
#
# 导入是「先清空再写入」，所以能安全沿用旧 id，不会撞主键。


def all_skus(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute("SELECT * FROM skus ORDER BY id ASC")]


def all_tags(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute("SELECT * FROM tags ORDER BY sort ASC, id ASC")]


def all_sku_tags(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT sku_id, tag_id FROM sku_tags ORDER BY sku_id, tag_id")
    return [dict(row) for row in rows]


def replace_tags(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    """写入标签。id 由调用方保留，sort 缺省按数组顺序补。

    不负责清 sku_tags：关联表统一交给 replace_sku_tags 处理，
    否则两处都删同一张表，读代码的人会以为漏了一步。
    """
    conn.execute("DELETE FROM tags")
    for index, row in enumerate(rows):
        conn.execute(
            "INSERT INTO tags (id, name, sort, created_at) VALUES (:id, :name, :sort, :created_at)",
            {
                "id": row["id"],
                "name": row["name"],
                "sort": row.get("sort") or index + 1,
                "created_at": row.get("created_at") or "",
            },
        )
    return len(rows)


def replace_skus(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    conn.execute("DELETE FROM skus")
    for row in rows:
        conn.execute(
            """
            INSERT INTO skus (id, code, name, category, ingredient_id, unit, location, group_id,
                              shelf_life_days, note, brand_id, image, created_at, updated_at)
            VALUES (:id, :code, :name, :category, :ingredient_id, :unit, :location, :group_id,
                    :shelf_life_days, :note, :brand_id, :image, :created_at, :updated_at)
            """,
            {
                # 旧备份没有 brand_id / image / ingredient_id，用默认值兜住，别让 KeyError 炸掉导入
                "brand_id": 0,
                "image": "",
                "ingredient_id": 0,
                **row,
            },
        )
    return len(rows)


def replace_sku_tags(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    """关联表最后写，所以 tags / skus 必须已经在库里（调用方按顺序调）。"""
    conn.execute("DELETE FROM sku_tags")
    conn.executemany(
        "INSERT OR IGNORE INTO sku_tags (sku_id, tag_id) VALUES (:sku_id, :tag_id)",
        rows,
    )
    return len(rows)


# ---------------------------------------------------------------------------
# 批量打标签：商品库多选后用
# ---------------------------------------------------------------------------


def existing_sku_ids(conn: sqlite3.Connection, ids: list[int]) -> list[int]:
    """过滤掉已经不存在的商品 id，避免往关联表里塞死行。"""
    if not ids:
        return []
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT id FROM skus WHERE id IN ({placeholders})", ids
    )
    return [int(row[0]) for row in rows]


def add_tag_to_skus(conn: sqlite3.Connection, tag_id: int, sku_ids: list[int]) -> int:
    """
    批量加标签。返回**真正新增**的条数——已经挂过该标签的商品不算，
    否则界面会提示「给 5 个商品加了标签」，实际只新增 2 个。
    """
    if not sku_ids:
        return 0
    before = count_tag_skus(conn, tag_id)
    conn.executemany(
        "INSERT OR IGNORE INTO sku_tags (sku_id, tag_id) VALUES (?, ?)",
        [(sku_id, tag_id) for sku_id in sku_ids],
    )
    return count_tag_skus(conn, tag_id) - before


def remove_tag_from_skus(conn: sqlite3.Connection, tag_id: int, sku_ids: list[int]) -> int:
    """批量移除标签，返回实际解除的条数。商品本身不动。"""
    if not sku_ids:
        return 0
    placeholders = ",".join("?" * len(sku_ids))
    cur = conn.execute(
        f"DELETE FROM sku_tags WHERE tag_id = ? AND sku_id IN ({placeholders})",
        [tag_id, *sku_ids],
    )
    return int(cur.rowcount or 0)


# ---------------------------------------------------------------------------
# 库存流水：出库统计的唯一数据来源
# ---------------------------------------------------------------------------
#
# 写流水只在这里，读也是。别在 service 里手拼 SQL——
# 「qty 正数入库、负数出库」这条约定必须只有一个地方解释。


def add_log(conn: sqlite3.Connection, row: dict[str, Any]) -> int:
    """
    记一笔库存变动。调用方负责填 qty 的符号：入库正、出库负。

    name / category / group_id 都是**当时的快照**：商品改名、换分组之后，
    历史流水仍按当时的情况统计，不会把上个月的消耗追认到新分组头上。

    返回流水 id，快捷出库的「撤销」要靠它定位这一笔。
    """
    cursor = conn.execute(
        """
        INSERT INTO stock_logs (sku_id, item_id, name, category, group_id,
                                qty, unit, reason, day, created_at)
        VALUES (:sku_id, :item_id, :name, :category, :group_id,
                :qty, :unit, :reason, :day, :created_at)
        """,
        {
            "sku_id": int(row.get("sku_id") or 0),
            "item_id": int(row.get("item_id") or 0),
            "name": str(row.get("name") or ""),
            "category": str(row.get("category") or ""),
            "group_id": int(row.get("group_id") or 0),
            "qty": float(row.get("qty") or 0),
            "unit": str(row.get("unit") or ""),
            "reason": str(row.get("reason") or "used"),
            "day": str(row.get("day") or ""),
            "created_at": str(row.get("created_at") or ""),
        },
    )
    return int(cursor.lastrowid)


def get_log(conn: sqlite3.Connection, log_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM stock_logs WHERE id = ?", (log_id,)).fetchone()
    return dict(row) if row else None


def delete_log(conn: sqlite3.Connection, log_id: int) -> None:
    """撤销出库时把这笔流水删掉，统计口径才不会多算一次消耗。"""
    conn.execute("DELETE FROM stock_logs WHERE id = ?", (log_id,))


def logs_between(conn: sqlite3.Connection, start_day: str, end_day: str) -> list[dict[str, Any]]:
    """
    取一段时间内的流水（含两端）。

    一次全取出来、在 service 里用 Python 聚合，而不是写四五条 GROUP BY：
    家庭场景 90 天最多几百行，读一次比发五条查询更快，
    而且「按天 / 按周 / 按分组 / 按品类」能复用同一批数据，口径不会打架。
    """
    rows = conn.execute(
        "SELECT * FROM stock_logs WHERE day >= ? AND day <= ? ORDER BY day ASC, id ASC",
        (start_day, end_day),
    )
    return [dict(row) for row in rows]


def clear_logs(conn: sqlite3.Connection) -> None:
    """导入全量替换时清空：库存换成另一套了，接着旧流水算会统计出鬼数字。"""
    conn.execute("DELETE FROM stock_logs")


# 导出时不带 id：流水 id 没人引用，重新编号反而能让导入后的表更紧实
_LOG_EXPORT_COLUMNS = (
    "sku_id",
    "item_id",
    "name",
    "category",
    "group_id",
    "qty",
    "unit",
    "reason",
    "day",
    "created_at",
)


def all_logs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """全量导出流水。备份里不带它的话，恢复之后出库统计就全空了。"""
    rows = conn.execute(
        f"SELECT {', '.join(_LOG_EXPORT_COLUMNS)} FROM stock_logs ORDER BY day ASC, id ASC"
    )
    return [dict(row) for row in rows]


def replace_logs(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    """先清后写。字段用白名单来取，多余的键不会把 INSERT 弄崩。"""
    conn.execute("DELETE FROM stock_logs")
    for row in rows:
        conn.execute(
            f"INSERT INTO stock_logs ({', '.join(_LOG_EXPORT_COLUMNS)})"
            f" VALUES ({', '.join(':' + col for col in _LOG_EXPORT_COLUMNS)})",
            {col: row.get(col, "") for col in _LOG_EXPORT_COLUMNS},
        )
    return len(rows)


# ---------------------------------------------------------------------------
# 库存构成：在库物品按分组 / 品类分布
# ---------------------------------------------------------------------------


def inventory_by_group(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """
    在库物品按分组汇总：条目数 + 数量合计。

    一次 left join 出全部，包括空分组（count = 0）——统计页要显示
    「这个组有东西但都是过期的」，空组返回 0 比返回不存在的行更好用。
    """
    rows = conn.execute(
        """
        SELECT groups.id AS id, groups.name AS name,
               COUNT(items.id) AS count,
               COALESCE(SUM(items.qty), 0) AS qty
        FROM groups
        LEFT JOIN items ON items.group_id = groups.id AND items.status = 'active'
        GROUP BY groups.id
        ORDER BY qty DESC, count DESC, groups.sort ASC
        """
    )
    return [dict(row) for row in rows]


def count_active_ungrouped(conn: sqlite3.Connection) -> dict[str, Any]:
    """未分组那一格。分开查是因为它没有 groups 行可以 join。"""
    row = conn.execute(
        "SELECT COUNT(*) AS count, COALESCE(SUM(qty), 0) AS qty"
        " FROM items WHERE status = 'active' AND group_id = 0"
    ).fetchone()
    return {"id": 0, "name": "未分组", "count": int(row["count"]), "qty": float(row["qty"])}


def inventory_by_category(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """在库物品按品类汇总。空品类单独归成「未分类」。"""
    rows = conn.execute(
        """
        SELECT category AS name, COUNT(*) AS count, COALESCE(SUM(qty), 0) AS qty
        FROM items
        WHERE status = 'active'
        GROUP BY category
        ORDER BY qty DESC, count DESC
        """
    )
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# 分类 / 位置字典
#
# items、skus 上存的仍然是文本（统计、导出、HA 传感器都按文本读），
# 这张表只管两件事：候选从哪儿来、改名时把同名文本一起改掉。
# ---------------------------------------------------------------------------

# kind → 对应列。只认这两个值，拼接前先过白名单，避免把 kind 直接塞进 SQL。
_OPTION_COLUMNS = {"category": "category", "location": "location"}


def _option_column(kind: str) -> str:
    column = _OPTION_COLUMNS.get(kind)
    if column is None:
        raise ValueError(f"未知的 options.kind: {kind}")
    return column


def list_options(conn: sqlite3.Connection, kind: str = "") -> list[dict[str, Any]]:
    """
    候选列表，附带各自被多少条记录引用（items + skus；分类还包括品牌）。

    count 用来提示「删了这个还有 N 条在用」，也方便管理页按用得多的排前面。
    """
    sql = """
        SELECT options.id, options.kind, options.name, options.sort,
               CASE options.kind
                 WHEN 'category' THEN
                   (SELECT COUNT(*) FROM items  WHERE items.category  = options.name) +
                   (SELECT COUNT(*) FROM skus   WHERE skus.category   = options.name) +
                   (SELECT COUNT(*) FROM brands WHERE brands.category = options.name)
                 ELSE
                   (SELECT COUNT(*) FROM items WHERE items.location = options.name) +
                   (SELECT COUNT(*) FROM skus  WHERE skus.location  = options.name)
               END AS count
        FROM options
    """
    args: list[Any] = []
    if kind:
        sql += " WHERE options.kind = ?"
        args.append(kind)
    sql += " ORDER BY options.kind ASC, options.sort ASC, options.id ASC"
    return [dict(row) for row in conn.execute(sql, args)]


def get_option(conn: sqlite3.Connection, option_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, kind, name, sort FROM options WHERE id = ?", (option_id,)
    ).fetchone()
    return dict(row) if row else None


def find_option_by_name(
    conn: sqlite3.Connection, kind: str, name: str, exclude_id: int = 0
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, kind, name, sort FROM options"
        " WHERE kind = ? AND name = ? AND id != ?",
        (kind, name, exclude_id),
    ).fetchone()
    return dict(row) if row else None


def insert_option(
    conn: sqlite3.Connection, kind: str, name: str, sort: int, created_at: str
) -> int:
    conn.execute(
        "INSERT INTO options (kind, name, sort, created_at) VALUES (?, ?, ?, ?)",
        (kind, name, sort, created_at),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def update_option(conn: sqlite3.Connection, option_id: int, name: str) -> None:
    conn.execute("UPDATE options SET name = ? WHERE id = ?", (name, option_id))


def delete_option(conn: sqlite3.Connection, option_id: int) -> None:
    """只删候选。记录上的文本不动——删候选是「以后别再选它」，不是抹数据。"""
    conn.execute("DELETE FROM options WHERE id = ?", (option_id,))


def max_option_sort(conn: sqlite3.Connection, kind: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(sort), 0) FROM options WHERE kind = ?", (kind,)
    ).fetchone()
    return int(row[0])


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    """读一条杂项标记，没有返回 None（和「有但值为空」区分开）。"""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    """写入或覆盖一条杂项标记。"""
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def count_option_usage(conn: sqlite3.Connection, kind: str, name: str) -> int:
    """这个候选被多少条记录引用。删之前要先问一句。"""
    column = _option_column(kind)
    # 品牌分类和商品分类共用 category 字典：品牌也按 category 文本挂靠
    brand_sql = " + (SELECT COUNT(*) FROM brands WHERE category = ?)" if kind == "category" else ""
    args = (name, name, name) if kind == "category" else (name, name)
    row = conn.execute(
        f"SELECT (SELECT COUNT(*) FROM items WHERE {column} = ?)"
        f"     + (SELECT COUNT(*) FROM skus  WHERE {column} = ?)" + brand_sql,
        args,
    ).fetchone()
    return int(row[0])


def rename_option_values(
    conn: sqlite3.Connection, kind: str, old: str, new: str
) -> int:
    """
    改名时把记录上的同名文本一起换掉。返回改了多少条。

    这一步是这张表存在的理由：文本字段不像品牌 id，改字典不改数据等于没改。
    """
    column = _option_column(kind)
    changed = conn.execute(
        f"UPDATE items SET {column} = ? WHERE {column} = ?", (new, old)
    ).rowcount
    changed += conn.execute(
        f"UPDATE skus SET {column} = ? WHERE {column} = ?", (new, old)
    ).rowcount
    if kind == "category":
        # 品牌分类候选也来自这张字典，改名时品牌上的文本一起改
        changed += conn.execute(
            "UPDATE brands SET category = ? WHERE category = ?", (new, old)
        ).rowcount
    return int(changed)


def distinct_option_values(conn: sqlite3.Connection, kind: str) -> list[dict[str, Any]]:
    """
    库里的历史值 + 各自被引用次数。

    启动时用它把「以前手打、但不在候选里」的值收编进字典，
    否则用户升级后会发现下拉里选不到自己明明在用的分类。
    """
    column = _option_column(kind)
    brand_union = (
        " UNION ALL SELECT category AS value FROM brands WHERE category != ''"
        if kind == "category"
        else ""
    )
    rows = conn.execute(
        f"""
        SELECT value AS name, COUNT(*) AS count FROM (
            SELECT {column} AS value FROM items WHERE {column} != ''
            UNION ALL
            SELECT {column} AS value FROM skus WHERE {column} != ''
            {brand_union}
        )
        GROUP BY value
        ORDER BY count DESC, value ASC
        """
    )
    return [dict(row) for row in rows]


def all_options(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, kind, name, sort, created_at FROM options ORDER BY id ASC"
    )
    return [dict(row) for row in rows]


def replace_options(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    """导入时整体替换字典（保留备份里的 id 和顺序）。"""
    conn.execute("DELETE FROM options")
    for row in rows:
        conn.execute(
            "INSERT INTO options (id, kind, name, sort, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                int(row["id"]),
                str(row["kind"]),
                str(row["name"]),
                int(row.get("sort") or 0),
                str(row.get("created_at") or ""),
            ),
        )
    return len(rows)


# ---------------------------------------------------------------------------
# 回收站
#
# 删除是「先搬进回收站再删行」，撤销就是把 JSON 插回去。存整行而不是软删除，
# 是因为软删除要让 list / stats / export / 库存计算全加 deleted_at 过滤，
# 漏一处就多一条幽灵记录；这里只有删除和撤销两个入口，改起来不容易漏。
# ---------------------------------------------------------------------------

# 回收站里的行要能原样插回去，所以带 id 和时间戳；items 的 INSERT 平时不带 id。
_TRASH_INSERT_COLS = ("id",) + COLUMNS + ("created_at", "updated_at")


def insert_item_with_id(conn: sqlite3.Connection, data: dict[str, Any]) -> None:
    """插回原 id。正常新建走 insert_item，这个只给撤销用。

    用 get(col, 默认值) 取值：升级前存进回收站的整行 JSON 没有 added_on /
    ingredient_id，直接 data[col] 会 KeyError，用户点撤销就 500。
    数字列必须补 0 而不是 ""——空串会以 TEXT 存进 INTEGER 列，
    之后按 ingredient_id 关联食材就永远匹配不上。
    """
    numeric = {"sku_id", "group_id", "ingredient_id", "qty"}
    payload = {
        col: data.get(col, 0 if col in numeric else "") for col in _TRASH_INSERT_COLS
    }
    cols = ", ".join(_TRASH_INSERT_COLS)
    vals = ", ".join(f":{col}" for col in _TRASH_INSERT_COLS)
    conn.execute(f"INSERT INTO items ({cols}) VALUES ({vals})", payload)


def insert_trash(
    conn: sqlite3.Connection, payload: str, name: str, deleted_at: str
) -> int:
    conn.execute(
        "INSERT INTO trash (payload, name, deleted_at) VALUES (?, ?, ?)",
        (payload, name, deleted_at),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def list_trash(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    """回收站列表，后删的在前。payload 交给 service 解析，这里不展开。"""
    return conn.execute(
        """
        SELECT id AS trash_id, payload, name, deleted_at
        FROM trash
        ORDER BY deleted_at DESC, id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


def get_trash(conn: sqlite3.Connection, trash_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, payload, name, deleted_at FROM trash WHERE id = ?", (trash_id,)
    ).fetchone()
    return dict(row) if row else None


def delete_trash(conn: sqlite3.Connection, trash_id: int) -> None:
    conn.execute("DELETE FROM trash WHERE id = ?", (trash_id,))


def purge_trash_before(conn: sqlite3.Connection, before: str) -> int:
    """清掉 before 之前删除的记录。启动时跑，回收站不会无限长。"""
    return int(conn.execute("DELETE FROM trash WHERE deleted_at < ?", (before,)).rowcount)


def count_trash(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM trash").fetchone()[0])
