"""
造一批假数据，用来看统计页 / 商品库 / 打印页的实际效果。

用法（在项目根目录）：

    backend\\.venv\\Scripts\\python.exe scripts\\seed_demo.py          # 灌数据
    backend\\.venv\\Scripts\\python.exe scripts\\seed_demo.py --clear  # 撤掉灌进去的
    backend\\.venv\\Scripts\\python.exe scripts\\seed_demo.py --reset  # 先撤再灌

设计要点：

1. **可逆**。所有新增行的 id 记在 `data/.demo-seed.json`，--clear 只删这些 id，
   不碰你原来的分组和物品。灌之前还会用 sqlite 的 backup API 存一份整库快照
   到 `data/backup/`（WAL 模式下直接复制 .db 会漏掉未落盘的部分，所以不用 cp）。
2. **流水要自洽**。先按天生成「入库 / 吃掉 / 扔掉」事件，再按 FEFO 扣减，
   最后剩下的量才写成 items 批次。这样「商品库库存 = 流水净额 = 批次合计」
   三处对得上，不会出现库存 0 但流水显示还有 10 件的鬼数据。
3. **过期日是从真实入库日 + 保质期推出来的**，不是随手编的，所以首页的
   临期 / 已过期分布看起来合理。
4. 随机种子固定，两次运行结果一样，方便截图对比。
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402

DB_PATH = BACKEND / "data" / "expiry.db"
MANIFEST = BACKEND / "data" / ".demo-seed.json"
BACKUP_DIR = BACKEND / "data" / "backup"

SEED = 20261201
WINDOW_DAYS = 70  # 覆盖 90 天视图（按周）也不至于左边一片空

# 商品档案：group 用名字，运行时会 get-or-create。
# brand=(品牌名, 品牌分类)，侧栏品牌段按分类归组
# restock=一次入库的基准量，consume=单次出库量上限，toss=扔掉概率（生鲜高、冻货低）
SKUS = [
    # 冷藏室
    dict(name="全脂牛奶 1L", category="乳制品", brand=("伊利", "乳品"), unit="盒", group="冷藏室", shelf=7,
         tags=["早餐", "常备"], restock=6, consume=2, toss=0.12),
    dict(name="原味酸奶", category="乳制品", brand=("伊利", "乳品"), unit="盒", group="冷藏室", shelf=21,
         tags=["早餐", "孩子爱喝"], restock=8, consume=2, toss=0.06),
    dict(name="鸡蛋", category="蛋类", brand=("德青源", "生鲜"), unit="个", group="冷藏室", shelf=30,
         tags=["常备"], restock=20, consume=4, toss=0.02),
    dict(name="生菜", category="蔬菜", brand=("本地农场", "生鲜"), unit="棵", group="冷藏室", shelf=5,
         tags=["沙拉"], restock=3, consume=1, toss=0.35),
    dict(name="草莓", category="水果", brand=("本地农场", "生鲜"), unit="盒", group="冷藏室", shelf=4,
         tags=["孩子爱喝"], restock=2, consume=1, toss=0.4),
    dict(name="番茄", category="蔬菜", brand=("本地农场", "生鲜"), unit="个", group="冷藏室", shelf=10,
         tags=["沙拉"], restock=6, consume=2, toss=0.2),
    # 冷冻层
    dict(name="冷冻虾仁", category="冷冻海鲜", brand=("国联水产", "冷冻"), unit="袋", group="冷冻层", shelf=180,
         tags=["常备"], restock=2, consume=1, toss=0.02),
    dict(name="速冻饺子", category="速冻食品", brand=("湾仔码头", "冷冻"), unit="袋", group="冷冻层", shelf=365,
         tags=["常备", "夜宵"], restock=3, consume=1, toss=0.01),
    dict(name="香草冰淇淋", category="冷饮", brand=("哈根达斯", "冷冻"), unit="盒", group="冷冻层", shelf=240,
         tags=["零食", "孩子爱喝"], restock=2, consume=1, toss=0.03),
    # 零食柜
    dict(name="原味薯片", category="休闲零食", brand=("乐事", "零食"), unit="袋", group="零食柜", shelf=180,
         tags=["零食"], restock=4, consume=2, toss=0.05),
    dict(name="挂耳咖啡", category="冲饮", brand=("三顿半", "饮料"), unit="盒", group="零食柜", shelf=365,
         tags=["早餐"], restock=2, consume=1, toss=0.01),
    dict(name="每日坚果", category="休闲零食", brand=("三只松鼠", "零食"), unit="袋", group="零食柜", shelf=120,
         tags=["零食", "早餐"], restock=3, consume=1, toss=0.04),
    # 未分组（故意留两个，用来看「未分组」那一栏）
    dict(name="东北大米", category="主食", brand=("柴火大院", "粮油"), unit="斤", group="", shelf=365,
         tags=["常备"], restock=5, consume=2, toss=0.01),
    dict(name="生抽酱油", category="调味", brand=("海天", "调味"), unit="瓶", group="", shelf=540,
         tags=["调味"], restock=1, consume=1, toss=0.01),
]

CODES = [
    "GQ-7K3M", "GQ-2F9P", "GQ-5R8T", "GQ-4W6Y", "GQ-3H7N", "GQ-9C2V",
    "GQ-6B4X", "GQ-8J5D", "GQ-2L9S", "GQ-7Q3Z", "GQ-5M8K", "GQ-4T2G",
    "GQ-9Y6R", "GQ-3N7W",
]


def backup(reason: str) -> Path:
    """用 sqlite 的 backup API 存整库快照。WAL 下直接复制文件会漏数据。"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = BACKUP_DIR / f"expiry-{stamp}-{reason}.db"
    src = sqlite3.connect(str(DB_PATH))
    dst = sqlite3.connect(str(target))
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    return target


def get_or_create(
    conn: sqlite3.Connection, table: str, name: str, stamp: str
) -> tuple[int, bool]:
    """
    返回 (id, 是否本次新建)。

    必须区分「本来就有」和「这次建的」：撤数据时只能删自己建的组，
    否则用户手建的「零食柜」空掉之后会被一起清走。
    """
    row = conn.execute(f"SELECT id FROM {table} WHERE name = ?", (name,)).fetchone()
    if row:
        return int(row["id"]), False
    cur = conn.execute(
        f"INSERT INTO {table} (name, sort, created_at) VALUES (?, 0, ?)", (name, stamp)
    )
    return int(cur.lastrowid), True


def ensure_brand(
    conn: sqlite3.Connection, name: str, category: str, stamp: str
) -> tuple[int, bool]:
    """品牌 get-or-create。返回 (id, 是否本次新建) —— 撤数据时只删自己建的。"""
    row = conn.execute(
        "SELECT id FROM brands WHERE name = ?", (name,)
    ).fetchone()
    if row:
        return int(row["id"]), False
    cur = conn.execute(
        "INSERT INTO brands (name, category, sort, created_at) VALUES (?, ?, 0, ?)",
        (name, category, stamp),
    )
    return int(cur.lastrowid), True


def simulate(spec: dict, rng: random.Random, today: date) -> tuple[list[dict], list[dict]]:
    """
    给一个商品跑一遍时间线，返回 (批次, 流水)。

    批次 = 每次入库形成的一批，按 FEFO 被吃掉一部分后剩下的量；
    流水 = 每一次入库 / 出库各一条。
    """
    batches: list[dict] = []
    logs: list[dict] = []
    stock = 0.0
    step = 0.5 if spec["unit"] == "斤" else 1.0

    # 第一次进货放在窗口开头几天，后面随机补货
    first = -WINDOW_DAYS + rng.randint(0, 5)

    for offset in range(-WINDOW_DAYS, 1):
        day = today + timedelta(days=offset)

        # 补货阈值定在「半批」：低于这个量才买，多了就会一直囤着，
        # FEFO 轮不到旧批次，最后凭空多出一堆过期鸡蛋、过期牛奶。
        # 另外留一点随手买的概率，别让每个商品的节奏一模一样。
        restock = offset == first or (stock < spec["restock"] * 0.5 and rng.random() < 0.7)
        if not restock:
            restock = rng.random() < 0.015
        if restock:
            qty = round(spec["restock"] * rng.uniform(0.8, 1.3) / step) * step
            qty = max(step, qty)
            batches.append(
                {
                    "in": day,
                    "qty": qty,
                    "left": qty,
                    "expire": day + timedelta(days=spec["shelf"]),
                }
            )
            stock += qty
            logs.append({"day": day, "qty": qty, "reason": "in"})
            continue

        # 出库：周末消耗更猛一点，看起来更像真人
        chance = 0.42 if day.weekday() >= 5 else 0.3
        if stock < step or rng.random() > chance:
            continue

        want = rng.randint(1, spec["consume"]) * step
        take = min(want, stock)
        take = round(take / step) * step
        if take < step:
            continue

        reason = "tossed" if rng.random() < spec["toss"] else "used"
        # FEFO：先吃到期早的
        remaining = take
        for batch in sorted(batches, key=lambda b: (b["expire"], b["in"])):
            if remaining <= 0:
                break
            use = min(batch["left"], remaining)
            batch["left"] = round(batch["left"] - use, 3)
            remaining = round(remaining - use, 3)
        stock = round(stock - take, 3)
        logs.append({"day": day, "qty": -take, "reason": reason})

    # 收尾：库存为 0 的话补一次进货，否则商品列表里看不到它，看着像丢了
    if stock <= 0:
        qty = spec["restock"]
        batches.append(
            {
                "in": today - timedelta(days=rng.randint(1, 4)),
                "qty": qty,
                "left": qty,
                "expire": today + timedelta(days=spec["shelf"] - rng.randint(1, 4)),
            }
        )
        logs.append({"day": today - timedelta(days=rng.randint(1, 4)), "qty": qty, "reason": "in"})

    return batches, logs


def seed() -> None:
    if not DB_PATH.is_file():
        raise SystemExit(f"找不到数据库：{DB_PATH}（先启动一次服务让它建库）")

    saved = backup("before-seed")
    db.init_db(str(DB_PATH))
    rng = random.Random(SEED)
    today = date.today()
    stamp = datetime.now().isoformat(timespec="seconds")

    manifest = {
        "created_at": stamp,
        "groups": [],
        "tags": [],
        "brands": [],
        "skus": [],
        "items": [],
        "logs": 0,
    }

    with db.connect(str(DB_PATH)) as conn:
        for index, spec in enumerate(SKUS):
            group_id = 0
            if spec["group"]:
                group_id, made = get_or_create(conn, "groups", spec["group"], stamp)
                if made and group_id not in manifest["groups"]:
                    manifest["groups"].append(group_id)

            brand_id = 0
            if spec.get("brand"):
                brand_name, brand_category = spec["brand"]
                brand_id, made = ensure_brand(conn, brand_name, brand_category, stamp)
                if made and brand_id not in manifest["brands"]:
                    manifest["brands"].append(brand_id)

            tag_ids = []
            for tag in spec["tags"]:
                tag_id, made = get_or_create(conn, "tags", tag, stamp)
                if made and tag_id not in manifest["tags"]:
                    manifest["tags"].append(tag_id)
                tag_ids.append(tag_id)

            cur = conn.execute(
                """
                INSERT INTO skus (code, name, category, unit, location, group_id,
                                  brand_id, shelf_life_days, note, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    CODES[index % len(CODES)],
                    spec["name"],
                    spec["category"],
                    spec["unit"],
                    "",
                    group_id,
                    brand_id,
                    spec["shelf"],
                    "",
                    stamp,
                    stamp,
                ),
            )
            sku_id = int(cur.lastrowid)
            manifest["skus"].append(sku_id)
            for tag_id in tag_ids:
                conn.execute(
                    "INSERT OR IGNORE INTO sku_tags (sku_id, tag_id) VALUES (?, ?)",
                    (sku_id, tag_id),
                )

            batches, logs = simulate(spec, rng, today)
            item_ids: list[int] = []
            for batch in batches:
                left = round(batch["left"], 3)
                status = "active" if left > 0 else "used"
                cur = conn.execute(
                    """
                    INSERT INTO items (name, barcode, sku_id, category, qty, unit, location,
                                       group_id, expire_on, note, status, created_at, updated_at)
                    VALUES (?, '', ?, ?, ?, ?, '', ?, ?, '', ?, ?, ?)
                    """,
                    (
                        spec["name"],
                        sku_id,
                        spec["category"],
                        max(0.0, left),
                        spec["unit"],
                        group_id,
                        batch["expire"].isoformat(),
                        status,
                        f"{batch['in'].isoformat()}T08:00:00",
                        f"{batch['in'].isoformat()}T08:00:00",
                    ),
                )
                item_ids.append(int(cur.lastrowid))

            # 流水挂到「当前还在库、且到期最早」的批次上，扫码页点进去能看到批次
            anchor = item_ids[-1] if item_ids else 0
            for log in logs:
                conn.execute(
                    """
                    INSERT INTO stock_logs (sku_id, item_id, name, category, group_id,
                                            qty, unit, reason, day, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sku_id,
                        anchor,
                        spec["name"],
                        spec["category"],
                        group_id,
                        log["qty"],
                        spec["unit"],
                        log["reason"],
                        log["day"].isoformat(),
                        f"{log['day'].isoformat()}T{8 + (len(str(log['qty'])) % 11):02d}:00:00",
                    ),
                )
                manifest["logs"] += 1
            manifest["items"].extend(item_ids)

    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"已备份改前整库：{saved}")
    print(
        f"灌入 {len(manifest['skus'])} 个商品、{len(manifest['items'])} 个批次、"
        f"{manifest['logs']} 条流水、{len(manifest['tags'])} 个标签"
    )
    print("刷新页面即可看到效果。撤销：--clear")


def clear() -> None:
    if not MANIFEST.is_file():
        raise SystemExit("没有找到 .demo-seed.json，说明这批数据不是本脚本灌的，不动它。")

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    skus = manifest.get("skus", [])
    items = manifest.get("items", [])
    tags = manifest.get("tags", [])
    brands = manifest.get("brands", [])
    groups = manifest.get("groups", [])
    if not (skus or items):
        MANIFEST.unlink()
        print("记录为空，已删除清单文件。")
        return

    saved = backup("before-clear")
    marks = ",".join("?" * len(skus)) or "NULL"
    marks_i = ",".join("?" * len(items)) or "NULL"
    marks_t = ",".join("?" * len(tags)) or "NULL"
    marks_g = ",".join("?" * len(groups)) or "NULL"

    media_dir = DB_PATH.parent / "media"
    removed_images: list[str] = []

    with db.connect(str(DB_PATH)) as conn:
        if skus:
            # 先记下这些商品用到的图片文件，删完库再删文件，别留一堆孤儿图
            for row in conn.execute(
                f"SELECT image FROM skus WHERE id IN ({marks})", skus
            ):
                path = str(row[0] or "")
                if path.startswith("/media/"):
                    removed_images.append(path.rsplit("/", 1)[-1])
            conn.execute(f"DELETE FROM stock_logs WHERE sku_id IN ({marks})", skus)
            conn.execute(f"DELETE FROM sku_tags WHERE sku_id IN ({marks})", skus)
            conn.execute(f"DELETE FROM items WHERE sku_id IN ({marks})", skus)
            conn.execute(f"DELETE FROM skus WHERE id IN ({marks})", skus)
        if items:
            conn.execute(f"DELETE FROM items WHERE id IN ({marks_i})", items)
        if tags:
            conn.execute(f"DELETE FROM sku_tags WHERE tag_id IN ({marks_t})", tags)
            conn.execute(f"DELETE FROM tags WHERE id IN ({marks_t})", tags)
        if brands:
            marks_b = ",".join("?" * len(brands))
            conn.execute(f"DELETE FROM brands WHERE id IN ({marks_b})", brands)
        if groups:
            # 只删自己建的组，且组里已经没东西了才删——不能连带删掉用户自己的物品
            for group_id in groups:
                left_items = conn.execute(
                    "SELECT COUNT(*) FROM items WHERE group_id = ?", (group_id,)
                ).fetchone()[0]
                left_skus = conn.execute(
                    "SELECT COUNT(*) FROM skus WHERE group_id = ?", (group_id,)
                ).fetchone()[0]
                if not left_items and not left_skus:
                    conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))

    for name in removed_images:
        (media_dir / name).unlink(missing_ok=True)

    MANIFEST.unlink()
    print(f"已备份撤前整库：{saved}")
    print(
        f"撤掉 {len(skus)} 个商品、{len(items)} 个批次、约 {manifest.get('logs', 0)} 条流水、"
        f"{len(tags)} 个标签、{len(brands)} 个品牌。你自己的分组和物品没动。"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="给过期啦灌演示数据")
    parser.add_argument("--clear", action="store_true", help="撤掉上次灌进去的数据")
    parser.add_argument("--reset", action="store_true", help="先撤再灌")
    args = parser.parse_args()

    if args.reset and MANIFEST.is_file():
        clear()
    if not args.clear:
        seed()


if __name__ == "__main__":
    main()
