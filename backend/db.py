"""
数据层基础：连接管理 + 建表。

设计要点（每条都是踩过的坑）：
- 显式 contextmanager，不用 `with sqlite3.connect(...)` —— 那个不会关连接；
- 全局串行锁：SQLite 是单写多读，串行化写入避免 "database is locked"；
- WAL 模式：读不阻塞写，家庭成员同时看清单不会互相卡；
- 表结构只在这里定义一次。

【加字段时】
改 SCHEMA 后，还要同步 repository.COLUMNS 和 INSERT 列表，
否则 service 的校验不认这个字段、更新时会漏掉。
老库不会自动迁移，开发期可以直接删掉 db 文件重建。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import Iterator

# 全局锁：所有连接串行进出，简单但足够家庭场景
_LOCK = Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS groups (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,                 -- 分组名，唯一
    sort       INTEGER NOT NULL DEFAULT 0,    -- 排序，越小越靠前
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_groups_name ON groups(name);

-- 品牌档案：商品挂一个品牌，品牌自己还有一层分类（乳品 / 零食 / 日化…）。
-- 为什么品牌要单独建表而不是商品上一个品牌文本框：
-- 同一个品牌会被十几个商品用到，改名、改分类要能一处改完全生效；
-- 侧栏也要按品牌分类归拢，文本框做不到。
CREATE TABLE IF NOT EXISTS brands (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,                 -- 品牌名，唯一
    category   TEXT NOT NULL DEFAULT '',      -- 品牌分类，空 = 未分类
    sort       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_brands_name ON brands(name);
CREATE INDEX IF NOT EXISTS idx_brands_category ON brands(category);

-- 食材字典：商品（skus）和批次（items）各挂一个，是「食记」判断能不能做菜的桥。
--
-- 和 options.category 的区别（别混）：
-- - category 是粗放的存放分类（乳制品 / 冷冻 / 调味），自由文本，只影响统计和筛选；
-- - ingredients 是具体到能对上菜谱配料的词（鸡蛋 / 白菜 / 番茄），**只能从这张表里选**。
--   菜谱写「西红柿 2 个」能命中「番茄」，靠的就是这里的 aliases。
--
-- 为什么存 id 而不是文本：食材名要能改（「番茄」改成「西红柿」）而不影响历史，
-- 食记那边也只需要一个稳定的名字，不需要跟着商品名去猜。
CREATE TABLE IF NOT EXISTS ingredients (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,                 -- 食材名，唯一，如 鸡蛋
    kind       TEXT NOT NULL DEFAULT '',      -- 食材大类：蛋奶 / 蔬菜 / 肉类 …（固定几个，不给自由填）
    aliases    TEXT NOT NULL DEFAULT '',      -- 别名，逗号分隔：西红柿,番茄
    unit       TEXT NOT NULL DEFAULT '',      -- 常用单位，可空
    sort       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ingredients_name ON ingredients(name);
CREATE INDEX IF NOT EXISTS idx_ingredients_kind ON ingredients(kind);

-- 分类 / 位置的候选字典。
-- 为什么物品和商品上还存文本、却要这张表：
-- 两个字段从来都是「随手打」，写「乳品」也写「乳制品」，筛选和统计就裂成两组。
-- 存 id 要改所有读写和导出，收益不值；这里只做两件事——
-- 一是「下拉里有哪些可选」（一处维护，页面和手机上都能选），
-- 二是「改名时把 items / skus 里的同名文本一起改掉」（否则改了等于没改）。
CREATE TABLE IF NOT EXISTS options (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,                 -- category | location
    name       TEXT NOT NULL,
    sort       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_options_kind_name ON options(kind, name);

-- 杂项键值。目前只放 options_seed：标记「默认候选已经种过」。
-- 没有这条标记，每次启动都会把用户主动删掉的默认分类补回来，删了等于没删。
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

-- 删除的物品先放这儿，给 5 秒撤销留余地。存整行 JSON 而不是给 items 加
-- deleted_at：软删除要改所有查询、统计和导出，漏一处就多出一条幽灵记录。
-- 这里删的是真行，回收站只负责「还能捡回来」，7 天后启动时清掉。
CREATE TABLE IF NOT EXISTS trash (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    payload    TEXT NOT NULL,                 -- 整行 JSON
    name       TEXT NOT NULL DEFAULT '',      -- 冗余一份名字，日志和提示用
    deleted_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_trash_deleted ON trash(deleted_at);

-- 商品档案（模板）：手动填写，统一用包装条码作 SKU 标识，入库出库都记在这个条码上
CREATE TABLE IF NOT EXISTS skus (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT NOT NULL DEFAULT '',      -- 包装商品条码，非空时唯一；空 = 无条码
    name            TEXT NOT NULL,
    category        TEXT NOT NULL DEFAULT '',
    unit            TEXT NOT NULL DEFAULT '件',
    location        TEXT NOT NULL DEFAULT '',
    group_id        INTEGER NOT NULL DEFAULT 0,
    shelf_life_days INTEGER NOT NULL DEFAULT 0,    -- 默认保质期天数，0 = 不自动算到期日
    note            TEXT NOT NULL DEFAULT '',      -- 备注
    ingredient_id   INTEGER NOT NULL DEFAULT 0,    -- 关联食材，0 = 未归类（食记只能按名称兜底）
    created_at      TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_skus_code ON skus(code);

CREATE TABLE IF NOT EXISTS items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,                 -- 名称，唯一必填
    barcode    TEXT NOT NULL DEFAULT '',      -- 包装条码，扫码/回填用；统一 SKU 后与档案 code 一致
    sku_id     INTEGER NOT NULL DEFAULT 0,    -- 关联商品档案，0 = 手工散装录入
    category   TEXT NOT NULL DEFAULT '',      -- 分类：乳制品 / 冷冻 / 调料……
    qty        REAL NOT NULL DEFAULT 1,       -- 数量，允许小数（0.5 袋）
    unit       TEXT NOT NULL DEFAULT '件',    -- 单位：件 / 盒 / 袋 / 克
    location   TEXT NOT NULL DEFAULT '',      -- 位置：冰箱 / 冷冻层 / 橱柜
    group_id   INTEGER NOT NULL DEFAULT 0,    -- 所属分组，0 = 未分组（不设外键，删组时手动归零）
    expire_on  TEXT NOT NULL DEFAULT '',      -- 到期日 YYYY-MM-DD，空 = 未标日期
    produced_on TEXT NOT NULL DEFAULT '',     -- 生产日期 YYYY-MM-DD，空 = 不知道；有它才算得准保质期进度
    added_on   TEXT NOT NULL DEFAULT '',      -- 添加（买入/入库）日期 YYYY-MM-DD；只填到期日时，进度从这天算
    note       TEXT NOT NULL DEFAULT '',      -- 备注
    ingredient_id INTEGER NOT NULL DEFAULT 0, -- 关联食材，0 = 未归类（食记只能按名称兜底）
    status     TEXT NOT NULL DEFAULT 'active',-- active | used | tossed
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
CREATE INDEX IF NOT EXISTS idx_items_expire ON items(expire_on);

-- 商品标签：只作用于商品档案（skus），是「早餐」「孩子爱喝」这种多选维度。
-- 和 groups 的区别：分组是归属（一件东西只能在一个组），标签是描述（可挂多个）。
CREATE TABLE IF NOT EXISTS tags (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    sort       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tags_name ON tags(name);

-- 多对多关联。删标签只删关联，不删商品；删商品时由 service 顺手清关联。
CREATE TABLE IF NOT EXISTS sku_tags (
    sku_id INTEGER NOT NULL,
    tag_id INTEGER NOT NULL,
    PRIMARY KEY (sku_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_sku_tags_tag ON sku_tags(tag_id);

-- 库存流水：每次入库 / 出库记一行。
-- 为什么需要这张表：items 只存「现在还剩多少」，扣掉的量当场就被覆盖了，
-- 光靠它算不出「这周用了多少、扔了多少、在哪个分组用掉」。
-- qty 正数入库、负数出库；day 单独存一份，按天分组时不用每次 substr() 扫全表。
CREATE TABLE IF NOT EXISTS stock_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id     INTEGER NOT NULL DEFAULT 0,   -- 关联商品档案，0 = 手工散装
    item_id    INTEGER NOT NULL DEFAULT 0,   -- 关联批次；批次删了这里只留快照
    name       TEXT NOT NULL DEFAULT '',     -- 当时的名字快照，删商品后流水仍可读
    category   TEXT NOT NULL DEFAULT '',
    group_id   INTEGER NOT NULL DEFAULT 0,   -- 不做外键：改名走 join，删组就是未分组
    qty        REAL NOT NULL DEFAULT 0,      -- 正数入库，负数出库
    unit       TEXT NOT NULL DEFAULT '',
    reason     TEXT NOT NULL DEFAULT 'used', -- in | used | tossed
    day        TEXT NOT NULL DEFAULT '',     -- YYYY-MM-DD
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_logs_day ON stock_logs(day);
"""

# 依赖迁移补出来的列，所以不能放在 SCHEMA 里——老库执行到建索引那一步会报
# "no such column"。补完列之后再建索引，顺序才正确。
_POST_MIGRATION_SQL = """
CREATE INDEX IF NOT EXISTS idx_items_group ON items(group_id);
CREATE INDEX IF NOT EXISTS idx_items_sku ON items(sku_id);
CREATE INDEX IF NOT EXISTS idx_items_ingredient ON items(ingredient_id);
CREATE INDEX IF NOT EXISTS idx_skus_ingredient ON skus(ingredient_id);
"""

# 轻量迁移：老库（表已存在但缺列）在这里补列，避免每次加字段都删库。
# 只做「加列」这一件事；改类型、删列仍然要手动处理。
_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("items", "group_id", "INTEGER NOT NULL DEFAULT 0"),
    ("items", "sku_id", "INTEGER NOT NULL DEFAULT 0"),
    # 品牌与主图。存的是 brands.id 和 /media/xxx.jpg 这样的相对路径，
    # 图片文件本身放在库文件旁边的 media/ 目录（跟着 data 卷走，不会随镜像丢）。
    ("skus", "brand_id", "INTEGER NOT NULL DEFAULT 0"),
    ("skus", "image", "TEXT NOT NULL DEFAULT ''"),
    # 生产日期。只在「从生产日期到到期日」这种录入方式下才有值；
    # 留空时前端拿 added_on / created_at 当起点，进度条照样能画。
    ("items", "produced_on", "TEXT NOT NULL DEFAULT ''"),
    # 添加日期。包装上只有到期日时，进度得有个起点；用户还能填成实际买入日，
    # 不然今天录入的东西进度永远是 0%。
    ("items", "added_on", "TEXT NOT NULL DEFAULT ''"),
    # 食材（食材字典的 id）。老数据一律 0 = 未归类，先保持原样，
    # 由管理页的「按名称自动归类」一次性补上，别在启动时猜名字污染数据。
    ("items", "ingredient_id", "INTEGER NOT NULL DEFAULT 0"),
    ("skus", "ingredient_id", "INTEGER NOT NULL DEFAULT 0"),
)


@contextmanager
def connect(db_path: str) -> Iterator[sqlite3.Connection]:
    """
    打开连接并保证关闭。

    用法：
        with db.connect(cfg.db_path) as conn:
            conn.execute(...)
    正常退出自动 commit，异常自动 rollback，最后一定 close。
    """
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    with _LOCK:
        conn = sqlite3.connect(str(target), timeout=10)
        conn.row_factory = sqlite3.Row  # 查询结果可以按列名取值
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db(db_path: str) -> None:
    """启动时建表 + 补列。CREATE TABLE IF NOT EXISTS，重复调用安全。"""
    with connect(db_path) as conn:
        conn.executescript(SCHEMA)
        _apply_migrations(conn)


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """缺哪列补哪列。PRAGMA table_info 拿现有列名，已存在就跳过。"""
    for table, column, ddl in _MIGRATIONS:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    # 补完列再回填：老条目没有 added_on，用入库时间的前 10 位顶上，
    # 这样「只填到期日」的历史数据也能画进度，而且和以前看到的口径一致。
    conn.execute(
        "UPDATE items SET added_on = substr(created_at, 1, 10)"
        " WHERE added_on = '' AND created_at != ''"
    )
    conn.executescript(_POST_MIGRATION_SQL)
