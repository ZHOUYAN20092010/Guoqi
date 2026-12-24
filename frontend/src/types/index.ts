/**
 * 前后端共享的数据结构（手写维护）。
 *
 * 改字段时三处要对齐：
 * 1. 这里的 TypeScript 类型；
 * 2. backend/db.py 的 SCHEMA；
 * 3. backend/repository.py 的 COLUMNS + backend/service.py 的 _clean()。
 * 项目小，没上代码生成，改字段名记得全局搜一遍。
 */

export type ItemStatus = 'active' | 'used' | 'tossed'

/** 清单筛选：active/used/tossed 是真实状态，soon/expired 由到期日现算 */
export type FilterKey = ItemStatus | 'soon' | 'expired'

export interface Item {
  id: number
  name: string
  /** 包装商品条码，统一 SKU 后与关联档案的 code 保持一致；空串 = 没条码 */
  barcode: string
  /** 关联的商品档案 id，0 = 手工散装录入 */
  sku_id: number
  category: string
  /**
   * 关联的食材 id，0 = 未归类。
   * 食材和分类是两层：分类是「乳制品/蔬菜」这种存放分类，
   * 食材是「鸡蛋/白菜」这种能对上菜谱配料的词，只能从食材表里选。
   */
  ingredient_id: number
  /** 派生：食材名（后端 join 出来的），未归类为空串 */
  ingredient: string
  /** 派生：食材大类（蛋奶/蔬菜…），未归类为空串 */
  ingredient_kind: string
  /** 派生：食材别名，逗号分隔（给「食记」匹配菜谱用，界面一般不显示） */
  ingredient_aliases: string
  qty: number
  unit: string
  location: string
  /** 所属分组，0 = 未分组 */
  group_id: number
  /** 列表接口左连带出来的分组名，未分组或单条查询时为 '' */
  group_name: string
  /** 'YYYY-MM-DD'，空字符串表示未标日期 */
  expire_on: string
  /** 'YYYY-MM-DD'，生产日期；空 = 不知道，进度条退回用添加日期 */
  produced_on: string
  /** 'YYYY-MM-DD'，添加（买入/入库）日期；只填到期日时，进度条从这天算 */
  added_on: string
  /** 派生：关联商品档案的主图，手工条目为空串 */
  image: string
  note: string
  status: ItemStatus
  /** 关联商品档案上的标签（借 sku_id 带出来）。手工散装录入为 [] */
  tags: string[]
  created_at: string
  updated_at: string
}

export type ItemDraft = Pick<
  Item,
  | 'name'
  | 'barcode'
  | 'category'
  | 'ingredient_id'
  | 'qty'
  | 'unit'
  | 'location'
  | 'group_id'
  | 'expire_on'
  | 'produced_on'
  | 'note'
>

/**
 * 商品档案：手动填写的模板，统一用包装条码作为 SKU 标识。
 * 扫码 +1 按它新建一条物品，扫码 -1 按先到期先出扣掉一条。
 */
export interface Sku {
  id: number
  /** 商品条码（包装上的 EAN/UPC 等），扫的就是它；空串 = 没有条码、不能扫码定位 */
  code: string
  name: string
  category: string
  /** 关联食材 id，0 = 未归类。入库时批次会继承它，食记按它算「能做什么菜」 */
  ingredient_id: number
  /** 派生：食材名 */
  ingredient: string
  unit: string
  location: string
  group_id: number
  /** 品牌 id，0 = 无品牌。品牌本身是一张表，另有分类 */
  brand_id: number
  /** 派生：品牌名（后端 join 出来的），无品牌时为空串 */
  brand: string
  /** 主图路径，如 /media/a1b2c3.jpg；空串 = 没图 */
  image: string
  /** 默认保质期天数，0 = 入库时不自动算到期日 */
  shelf_life_days: number
  note: string
  created_at: string
  updated_at: string
  /** 派生：在库数量合计 */
  stock: number
  /** 派生：在库批次数 */
  batches: number
  /** 派生：最近到期日，'' 表示在库的都没标日期 */
  next_expire_on: string
  /** 派生：最近到期那批的生产日期；没填就退回该批入库日，都没有为 '' */
  next_start_on: string
  /** 商品标签名数组。只给商品档案用，和 group_id（归属）是两回事 */
  tags: string[]
  /** 只有 /api/skus/code/{code} 会带：在库批次，按先到期先出排好 */
  items?: Item[]
}

export type SkuDraft = Pick<
  Sku,
  | 'code'
  | 'name'
  | 'category'
  | 'ingredient_id'
  | 'unit'
  | 'location'
  | 'group_id'
  | 'brand_id'
  | 'image'
  | 'shelf_life_days'
  | 'note'
> & {
  /** 整份替换：传什么就是什么，不传后端不动 */
  tags?: string[]
}

/** 入库/出库接口的返回 */
export interface StockResult {
  sku: Sku
  stock: number
  delta: number
  qty: number
  inbound: boolean
}

/** 侧栏分组。count 是组内「在库」数量 */
export interface Group {
  id: number
  name: string
  sort: number
  count: number
}

export interface GroupsPayload {
  groups: Group[]
  /** 未分组（group_id = 0）的在库数量 */
  ungrouped: number
}

/** 当前选中的分组：null = 全部，'none' = 未分组，数字 = 具体分组 */
export type GroupKey = number | 'none' | null

/**
 * 商品标签。只作用于商品档案（skus），和分组是两套东西：
 * 分组是「归属」（一件东西只在一个组），标签是「描述」（可挂多个）。
 * count 是挂了这个标签的商品档案数，不看库存。
 */
export interface Tag {
  id: number
  name: string
  sort: number
  count: number
}

export interface TagsPayload {
  tags: Tag[]
  /** 商品档案总数，侧栏「全部商品」用 */
  total: number
}

/**
 * 品牌：商品的归属方，自己还带一层分类。
 *
 * 和标签的区别：一个商品只能属于一个品牌（brand_id 单值），
 * 但品牌会按 category 归拢——侧栏「品牌」段就是按分类分组的。
 */
export interface Brand {
  id: number
  name: string
  /** 品牌分类，空串 = 未分类（侧栏排在最后） */
  category: string
  sort: number
  /** 这个品牌下有多少个商品档案 */
  count: number
}

export interface BrandsPayload {
  brands: Brand[]
  total: number
}

/**
 * 食材：一份**受限**的词表，商品档案和批次各挂一个。
 *
 * 和分类（options.category）的区别：
 * - 分类是存放归类（乳制品/冷冻），自由文本，只影响筛选和统计；
 * - 食材是具体到能对上菜谱配料的词（鸡蛋/白菜/番茄），只能从这份表里选。
 *
 * 为什么要限制：食记按食材名去对菜谱配料，写「鸡蛋」又写「鲜鸡蛋」就会
 * 把一道菜判成缺料。别名（aliases）用来吸收「西红柿/番茄」这类同义词。
 */
export interface Ingredient {
  id: number
  name: string
  /** 食材大类：蛋奶 / 蔬菜 / 菌菇 / 肉类 / 水产 / 主食 / 豆制品 / 水果 / 干货 / 其他 */
  kind: string
  /** 别名，逗号分隔的字符串（后端存的就是这个形状） */
  aliases: string
  /** 常用单位，可空 */
  unit: string
  sort: number
  /** 在库批次数（侧栏「有几样」看这个） */
  item_count: number
  /** 引用它的商品档案数 */
  sku_count: number
  created_at?: string
}

export interface IngredientsPayload {
  ingredients: Ingredient[]
  /** 固定的大类顺序，页面按它分组 */
  kinds: string[]
  /** 在库但没挂食材的条数（侧栏「未归类」和自动归类提示用） */
  untagged: number
}

/** 自动归类的结果：dry_run = true 时只试算，库里的数据没动 */
export interface AutoAssignResult {
  applied: number
  matched: number
  ambiguous: number
  scanned: number
  dry_run: boolean
  examples: {
    target: 'item' | 'sku'
    id: number
    name: string
    ingredient_id: number
    ingredient: string
  }[]
  ambiguous_examples: {
    target: 'item' | 'sku'
    id: number
    name: string
    candidates: string[]
  }[]
}

/**
 * 分类 / 位置候选。
 *
 * items 和 skus 上存的仍然是文本，这里只是「下拉里有哪些可选」的字典，
 * 外加一个引用计数——管理页要显示「这条被 N 条记录用着」，删除前也得靠它拦一下。
 */
export interface OptionItem {
  id: number
  kind: 'category' | 'location'
  name: string
  sort: number
  /** 有多少条 items / skus 用着这个名字 */
  count: number
}

export interface OptionsPayload {
  categories: OptionItem[]
  locations: OptionItem[]
}

/** 上传接口返回：path 直接写进 skus.image */
export interface UploadResult {
  path: string
  bytes: number
}

/**
 * 第三方条码识别服务状态（GET /api/barcode/providers）。
 * 密钥不会下发到前端，只反映是否已配置、适配器是否已接入。
 */
export interface BarcodeProviderInfo {
  key: string
  label: string
  /** 适配器代码是否已经接入具体调用；预留位为 false */
  implemented: boolean
  /** key / secret 等配置是否填齐 */
  configured: boolean
  /** implemented && configured，真正能查 */
  ready: boolean
  /** 缺少哪些配置项（字段名，如 barcode_api_key） */
  missing: string[]
}

export interface BarcodeProvidersPayload {
  /** 当前配置选中的 provider；空串 = 未配置 */
  current: string
  ready: boolean
  timeout_seconds: number
  providers: BarcodeProviderInfo[]
}

/** 第三方识别结果（GET /api/barcode/lookup） */
export interface BarcodeLookupResult {
  barcode: string
  provider: string
  provider_label: string
  configured: boolean
  found: boolean
  item: {
    name: string
    brand: string
    category: string
    unit: string
    image_url: string
  } | null
  /** 未配置 / 未接入 / 查不到时的可读提示 */
  message: string
}

/** 到期提醒设置（GET/PUT /api/notify/settings） */
export interface NotifySettings {
  enabled: boolean
  /** 离到期还有几天开始提醒；0 = 到期当天 */
  days: number
  /** 当前是否连上 HA（才发得出通知） */
  ha_connected: boolean
  /** 加载项配置里填的 notify 推送服务，空 = 只发 HA 持久通知 */
  notify_service: string
  /** 上次成功提醒的日期 YYYY-MM-DD；空 = 还没提醒过 */
  last_notified_on: string
}

/** POST /api/notify/test 的返回 */
export interface NotifySendResult {
  sent: boolean
  /** HA 持久通知（右上角铃铛）是否成功 */
  persistent: boolean
  /** notify_service 手机推送是否成功；没配置时为 false */
  push: boolean
  /** 失败原因；部分成功时也带具体哪条失败 */
  error: string
}

/** 批量打标签的返回。affected 是实际变化条数，不是选中的商品数 */
export interface BulkTagResult {
  tag_id: number
  action: 'add' | 'remove'
  affected: number
  count: number
}

/**
 * 导入结果。
 * catalog = "kept" 表示这份备份是旧格式（只有 items），
 * 商品档案和标签保持原样没被清空。
 */
export interface ImportResult {
  imported: number
  skus: number
  /** 品牌数。旧备份没有这段，后端会回 0 */
  brands?: number
  /** 食材数。v6 及更早的备份没有这段，返回 0 且保留现有食材表 */
  ingredients?: number
  tags: number
  links: number
  catalog: 'replaced' | 'kept'
  /** 导入前自动快照的文件名（在 data/backup 下），失败时为 null */
  backup?: string | null
}

export interface TrashEntry {
  trash_id: number
  name: string
  qty: number
  unit: string
  category: string
  expire_on: string
  /** 删除时间，格式 YYYY-MM-DD HH:MM:SS */
  deleted_at: string
  /** 还剩几天到 7 天保留期，向上取整 */
  days_left: number
}

export interface Stats {
  total: number
  soon: number
  expired: number
  next: number | null
}

/**
 * 统计页报表（/api/stats/report）。
 *
 * 和 Stats 分开：Stats 是 HA 传感器在轮询的稳定四数字，形状不能随便动；
 * 这里是画图用的，字段会随图表改。
 *
 * 所有数量都是「各商品自己的单位累加」（盒 + 袋 + 件），混合单位时只能看趋势，
 * 不能当精确总量。
 */
export interface ReportBucket {
  /** 桶的起点日期，日视图是当天，周视图是周一 */
  key: string
  /** 轴标签，如 12/1 */
  label: string
  /** 出库合计 = used + tossed */
  out: number
  used: number
  tossed: number
  inbound: number
}

/** 分布切片：分组或品类二选一，qty 是出库数量，times 是笔数 */
export interface ReportSlice {
  name: string
  id?: number
  qty: number
  times: number
}

/** 出库排行的一行 */
export interface ReportTop {
  name: string
  qty: number
  times: number
  unit: string
}

/** 库存构成切片，count 是条目数，qty 是数量合计 */
export interface StockSlice {
  id: number
  name: string
  count: number
  qty: number
}

export interface StatsReport {
  days: number
  from: string
  to: string
  /** true = 按天分桶（区间 ≤ 31 天），false = 按周 */
  daily: boolean
  summary: {
    out: number
    used: number
    tossed: number
    inbound: number
    /** 出库笔数，不是件数 */
    times: number
    /** 上一段同样长度的出库量，用来算环比 */
    prev_out: number
    /** 在库条目数 */
    stock: number
    /** 有出库记录的商品种类数 */
    kinds: number
  }
  trend: ReportBucket[]
  by_group: ReportSlice[]
  by_category: ReportSlice[]
  top: ReportTop[]
  stock: {
    total: number
    groups: StockSlice[]
    categories: StockSlice[]
  }
}

/** 食材消耗排行：比 ReportTop 多带食材 id 和所属大类 */
export interface IngredientTop {
  id: number
  name: string
  kind: string
  unit: string
  qty: number
  times: number
}

/** 统计页「食材统计」的报表，口径与商品报表独立 */
export interface IngredientReport {
  days: number
  from: string
  to: string
  daily: boolean
  summary: {
    out: number
    tossed: number
    times: number
    prev_out: number
    used_kinds: number
    stock_kinds: number
    soon_kinds: number
    expired_kinds: number
  }
  trend: ReportBucket[]
  by_kind: ReportSlice[]
  top: IngredientTop[]
  stock: {
    total: number
    kinds: Array<{ name: string; count: number; qty: number }>
  }
}
