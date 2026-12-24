# 屯屯鼠

跑在 Home Assistant 上的食物/物品保质期管理应用（以前叫「仓鼠囤 / 保质期管家」，现在统一叫**屯屯鼠**）。前端是 Vue 3 PWA，后端是 Python + aiohttp + SQLite，打包成 HA 加载项，用**独立端口 + 自有子域名**作为主入口（不走 ingress，因为相机和 PWA 都需要顶层页面）。

---

## 快速开始

> **懒人入口**：双击 `scripts/dev.bat`（或执行 `node scripts/dev.mjs`）——一条命令同时起前后端，输出带 `后端`/`前端` 前缀，自动打印手机访问地址，Ctrl+C 全停。
>
> 服务是临时进程，**电脑重启或窗口关掉就没了**。浏览器/手机突然打不开，先确认这两个端口在不在听：`netstat -ano | findstr ":5173 :8100"`。

前置：Node 20+、Python 3.13。

```bash
# 终端 1：后端
cd backend
./.venv/Scripts/python.exe app.py          # Windows
# .venv/bin/python app.py                   # macOS / Linux
# → http://127.0.0.1:8100

# 终端 2：前端
cd frontend
npm run dev                                # → http://localhost:5173
```

首次拉代码需要装依赖：

```bash
# Windows：用 py 启动器，避免撞上微软商店的 python.exe 占位符
cd backend && py -3.13 -m venv .venv && ./.venv/Scripts/python.exe -m pip install -r requirements.txt
# macOS / Linux：python3 -m venv .venv && ./.venv/bin/python -m pip install -r requirements.txt

cd frontend && npm install
```

> **虚拟环境必须用系统里的真 Python 建**，不要指向编辑器或工具自带的私有运行时——那些目录在工具升级后会被替换或删除，`.venv` 会跟着失效，报 `Fatal error in launcher` 或直接找不到解释器。建完可以用 `./.venv/Scripts/python.exe -c "import sys; print(sys.base_prefix)"` 确认指向的是哪个 Python。

VS Code 直接打开项目根目录即可，`.vscode/` 里已配好推荐扩展和 Python 解释器路径。

### 想先看效果？灌一批演示数据

统计页、商品库、打印页都需要「有历史」才看得出样子，空库打开全是占位。`scripts/seed_demo.py` 会造 14 个商品、7 个标签、70 天的出入库流水：

```bash
backend/.venv/Scripts/python.exe scripts/seed_demo.py          # 灌
backend/.venv/Scripts/python.exe scripts/seed_demo.py --clear   # 撤
backend/.venv/Scripts/python.exe scripts/seed_demo.py --reset   # 先撤再灌
```

三条规矩，都是踩过才写下来的：

1. **只删自己灌的**。新建行的 id 记在 `backend/data/.demo-seed.json`，`--clear` 按 id 精确删除；你原有的分组和物品一条不碰，自建的组空了也不删。
2. **每次动手前整库备份**到 `backend/data/backup/`。用 sqlite 的 `backup()` API 而不是 `cp`——WAL 模式下直接复制 `.db` 会漏掉还在 `-wal` 里没落盘的部分。
3. **三处数字必须对得上**：先按天生成入库/出库事件，按 FEFO 扣减，剩下的量才写成 `items` 批次。所以「商品库库存 = 流水净额 = 批次合计」，不会出现库存 0 但流水显示还有 10 件的鬼数据。

随机种子固定，重跑结果一样，方便对比截图。

---

## 目录与模块职责

### 根目录

| 文件 | 作用 |
|---|---|
| `config.yaml` | HA 加载项清单：name/slug（`tuntunshu`）、端口 8100、watchdog、可调参数（soon_days 等） |
| `repository.yaml` | HA「加载项仓库」清单：HA 里添加本仓库 URL 后，商店会显示「屯屯鼠」 |
| `Dockerfile` | 两阶段构建：Node 阶段在容器里 `npm ci && npm run build` 出前端，Python 阶段跑后端；基础镜像走 DaoCloud 加速 |
| `.dockerignore` | 构建时排除 node_modules / .venv / dist / scripts，减小 context（注意前端源码要保留，容器里要现构建） |
| `scripts/pack-addon.sh` | 可选：打一个干净的本地加载项目录丢进 HA 的 `/addons`（仓库安装用不到，留作离线/本地调试） |
| `scripts/seed_demo.py` | 灌/撤演示数据，只动自己建的行，动手前整库备份 |
| `.env.example` | 后端环境变量样例（复制成 `.env` 后改） |

### 后端 `backend/`

分层：**控制器 → 业务 → 仓储 → 数据库**。依赖方向只能从上往下，不能反向。

| 文件 | 职责 | 什么时候改它 |
|---|---|---|
| `app.py` | 进程入口。日志格式、三个全局中间件、静态托管、启动流程 | 加全局中间件、改日志、改静态策略 |
| `config.py` | 配置收口：环境变量 + `/data/options.json`，启动时校验 | 加一个配置项 |
| `errors.py` | `ApiError(status, message)`，业务层唯一该抛的异常 | 需要新的错误分类时（一般不用） |
| `db.py` | 连接上下文（WAL + 串行锁）、建表 SQL、`_MIGRATIONS` 补列 | 加字段、加索引、改表结构 |
| `repository.py` | 只写 SQL，只回数据。`COLUMNS` 是可写字段白名单 | 加字段、加查询、改排序 |
| `service.py` | 业务规则：输入校验、日期口径、统计组装、统一 SKU 归并、入库出库、第三方识别调度 | **绝大多数功能改动在这里** |
| `barcode_api.py` | 第三方条码识别 provider 抽象 + 注册表；已预留万维易源（showapi）、极数本源（apizero）适配器，后续只改这里 | 接入/更换第三方条码识别服务 |
| `routes.py` | HTTP 控制器：解析请求 → 调 service → 返回 JSON；底部是路由总表 | 加接口、改接口参数 |
| `qr.py` | 商品条码 → 二维码 SVG（纯 Python，不需要 Pillow） | 改二维码样式/内容 |
| `ha_bridge.py` | 把汇总写进 4 个 HA 传感器；发 HA 通知（持久通知 + 可选 `notify_service` 手机推送） | 加传感器、改实体属性、改通知发送 |
| `notifier.py` | 到期提醒后台循环：每 10 分钟检查、每天最多发一次、发成功才记当天日期 | 改提醒调度、改检查频率 |

### 前端 `frontend/src/`

| 文件 | 职责 | 什么时候改它 |
|---|---|---|
| `main.ts` | 挂 Pinia + Router | 全局注册组件库/指令 |
| `App.vue` | 外壳：侧栏 + 路由出口 + 底部导航 + 抽屉开合状态 | 加全局顶栏、弹层、登录遮罩 |
| `router/index.ts` | 路由表：一级路由 清单 / 扫码 / 商品库 / 品牌 / 分类与位置 / 食材 / 打印 / 统计 / 设置，另有两条物品表单路由和两条商品表单路由（表单页 `meta.hideTab` 隐藏导航） | 加页面 |
| `views/HomeView.vue` | 清单页：筛选 tab、搜索、列表；卡片带出关联商品的**主图**和**到期进度条**，标签可点跳商品库；右下角 `+` 弹**录入选择层**（商品录入 / 食材录入） | 改列表展示、加卡片操作 |
| `views/ItemEditView.vue` | **商品录入 / 编辑页**（同一组件，靠路径有无 `id` 区分）；到期支持「只填到期日 / 生产日→到期日」两种填法，只填到期日时可改**添加日期**当进度起点，含进度预览、扫码回填、条码字段旁的「本地扫描 / 万维易源 / 极数本源」三种识别方式（任选其一，本地扫描直接写回条码）、分组/食材选择、删除 | 改表单字段、改校验、改保存逻辑 |
| `views/ScanView.vue` | 扫码页：扫**包装商品条码** → 查商品 → 入库 +1 / 出库 −1；未建档时可「用这个码新建」或选第三方接口（万维易源 / 极数本源）补全资料；无摄像头时有手动输入兜底 | 改扫码后的操作 |
| `views/SkuListView.vue` | 商品库列表：主图、商品条码、在库数量、到期提示、标签 chips、到期进度条，可搜索，URL 的 `?tag=` / `?brand=` 是筛选真源；「选择」进入多选，可批量加/移除标签 | 改商品列表展示、改批量操作 |
| `views/SkuEditView.vue` | **商品档案**（新建/编辑同一组件）：资料表单（条码即包装条码，可留空）、条码字段旁的「本地扫描 / 万维易源 / 极数本源」三种识别方式（任选其一）、主图上传、品牌选择、标签编辑、二维码（无条码时隐藏）、库存加减、批次列表、删除；支持从扫码/识别页带 query 预填名称/品类/单位/品牌；「记录购买」按批填购买日/到期日/生产日/数量，到期日留空时按**购买日+保质期**推算；进度条只给最早到期的临期/过期批次画 | 改商品字段、改库存交互 |
| `views/BrandsView.vue` | **品牌管理页**：按品牌分类分组，就地改名 / 换分类 / 删除 / 看该品牌商品；顶部一行新建 | 改品牌整理方式 |
| `views/OptionsView.vue` | **分类与位置管理页**：两段列表，新建 / 改名 / 删除候选；显示每项被多少条记录引用，有引用就不能删 | 改下拉候选的来源 |
| `views/IngredientsView.vue` | **食材管理页**：顶部一行新建（名称 / 别名 / 大类），`?new=1` 时自动聚焦名称框并亮一下新建条（首页「食材录入」就落到这），按大类分组的列表，就地改名/改大类/改别名，删除（被引用时 409），「还有 N 件在库没挂食材 → 试算一下」的自动归类弹层；每行「批次 / 记一批」按食材记多次购买，列出商品档案入库 + 手记的全部在库批次（含购买日期），只给临期批次画进度条 | 改食材词表、名称规则、自动归类、按食材记批次 |
| `views/PrintView.vue` | **标签打印页**：只列带条码的商品，勾选后 A4 网格排二维码，`window.print()` 走原生打印 | 改贴纸排版、改每页行列 |
| `views/StatsView.vue` | 统计页：KPI 图标卡、出库趋势、出库分布（分组/品类环形图）、排行、库存构成 | 加图表 |
| `views/SettingsView.vue` | 导入导出（含商品档案、品牌、标签与食材字典）、商品库 / 品牌管理 / 食材管理入口、第三方条码识别服务状态（只读，不含密钥）、**到期提醒**（开关 / 提前几天 / 保存 / 测试通知） | 加设置项 |
| `components/BarcodeLookup.vue` | **商品条码识别方式选择器**：把「本地扫描」（内嵌摄像头，html5-qrcode，扫到即 `v-model:barcode` 写回）和两家第三方接口（万维易源 / 极数本源）并排展示，各按钮带「预留/未配置/可用」小状态；点某家显式带 `provider=` 调 `/api/barcode/lookup`，成功 emit 结果，未配置/未接入原样展示后端 message；扫码页未建档卡片同样展示三选一 | 改条码识别交互或样式 |
| `components/SideBar.vue` | **左侧栏，四段 + 一组固定入口**：分组（管清单）、标签与品牌（管商品库，品牌按名称平铺，段标题右侧「管理」进 `/brands`）、食材（也管清单，和分组可叠加；按大类分段，大类行点筛整类、右侧箭头只切换该类展开，类下缩进列「现在真有东西」的食材，末行「未归类」，标题右侧「管理」进 `/ingredients`），都能就地改名/删除；底部六格 新建分组/新建标签/商品库/扫码/统计/设置 同级排列。列表区独立滚动，入口始终可见 | 加侧栏入口、改分组或标签交互 |
| `components/ExpireBar.vue` | **到期进度条**：清单、商品库、录入页预览共用。起点依次取生产日期 → 添加日期 → 入库日；颜色按剩余天数分绿/橙/红 | 改进度口径、改颜色档位 |
| `components/OptionPicker.vue` | **分类 / 位置选择器**：下拉 + 「＋」弹层新建，两个表单页共用。记录上的值不在候选里时补一条「（旧值）」 | 改分类位置的录入方式 |
| `components/TabBar.vue` | 底部导航，`tabs` 数组（≥1200 自动隐藏）。形态是**离底 12 的悬浮胶囊**（实底 + 阴影 + 顶部圆角，当前项带淡底），并带一个 `.tabbar-scrim` 渐隐垫层吃掉浮岛下那条缝。改宽度上限、加渐隐都在这两处 | 加/减底部入口 |
| `components/CreateSheet.vue` | **录入选择层**：底部抽屉（桌面居中），两个入口——商品录入 `/item/new`、食材录入 `/ingredients?new=1`；Esc 与点遮罩关闭，打开时锁背景滚动。类名统一 `create-` 前缀，**不要用 `.sheet`**（打印页的标签网格占着这个名字） | 加一种录入方式、改入口文案 |
| `stores/items.ts` | 清单状态（筛选、列表、加载态）+ 分组 + 标签 + 品牌（`brands` / `activeBrand` / `brandsError` / `skuRevision`）+ 食材（`ingredients` / `activeIngredient` / `activeIngredientKind` / `ingredientGroups` / `untaggedCount`，和分组可叠加，大类与单个食材互斥）+ 分类位置候选（`categories` / `locations`） | 加前端状态 |
| `data/options.ts` | 单位候选、快速日期、`dateStr()` / `daysLeft()` / `expireProgress()`；物品页和商品页共用。**分类、位置、品牌分类都不在这里**，统一走 `/api/options` | 加一个常用单位或日期快捷项 |
| `api/client.ts` | 类型化 fetch：4xx 不重试、5xx 重试 3 次、统一 `ApiError` | 加认证头、改重试策略 |
| `types/index.ts` | 前后端共享的数据结构（手写） | 改字段时必须同步 |
| `style.css` | 全局 CSS 变量 + 通用类，跟随系统深浅色 | 改主题、加通用类 |
| `vite.config.ts` | PWA 配置、`/api` 代理、`@` 别名 | 改代理地址、PWA 图标 |

---

## 一次请求怎么走

**读**（打开清单页）：

```
HomeView.vue
  └─ store.fetchItems()
       └─ api.get('/api/items?filter=active')
            └─ routes.list_items()            ← 只解析参数
                 └─ service.list_items()      ← 校验 + 算"今天"和"临期边界"
                      └─ repository.list_items()  ← 拼 SQL
                           └─ db.connect()    ← WAL + 锁
                                └─ SQLite
```

**写**（新建一条）比上面多一步：

```
routes.create_item()
  ├─ service.create_item()        ← 校验、补默认值、写库
  └─ _queue_push()                ← 异步任务，不阻塞响应
       └─ ha_bridge.push_states() → POST 到 HA 的 4 个传感器
```

这条链路决定了改代码时的判断标准：**业务规则只该出现在 `service.py`**，控制器里出现业务 if/else，基本就是放错地方了。

### 请求层的三个约定

都在 `frontend/src/api/client.ts` 和 `stores/items.ts` 里，加接口时不需要重新想：

- **只有读请求重试**。GET 重发几次结果一样，但 POST 重发可能真的多建一条——网关 504 时服务端其实已经写进去了。所以 `SAFE_TO_RETRY` 之外的动词 `maxRetries` 直接归零，宁可让用户看到「网络错误」重点一下。
- **并发去重**。分组 / 标签 / 品牌 / 候选四个接口在 App 和页面挂载时会被同时要两次（父子组件 `onMounted` 都在同一帧），store 里各留一个 in-flight Promise，第二个调用直接复用。首屏请求数因此从 8 个降到 6 个。
- **只认最新响应**。清单、商品库、统计报表都带请求序号（`itemsSeq` / `loadSeq` / `reportSeq`），慢网络下先发的请求后到会被丢掉，不会把新筛选的结果盖回旧数据。

### 后端中间件的顺序不能随便换

`app.py` 里是 `access_log → cors → error → cache → handler`（**列表第一个在最外层**）。错误翻译必须在访问日志里面：它在内层把异常变成 4xx JSON，日志才拿得到真实状态码；反过来的话所有 400/404 都会被记成 500，看日志会误以为后端在崩。CORS 放在错误翻译外面，是为了让错误响应也带 `Access-Control-*` 头。

静态资源分两档缓存：`/assets/*` 一年 immutable（文件名带内容哈希），`/media/*` 一小时（同名图会被覆盖），`index.html` 一律 `no-cache`（它写死了当前构建的 JS 哈希名，缓存住就指向旧文件）。

---

## 商品条码与库存怎么算

**统一 SKU：包装上的商品条码就是 SKU 的唯一标识，不再自动生成 `GQ-XXXX` 自建码。**

扫码、手机录入两条路径都按同一个条码归并：
- 手机录入带了包装条码 → 按条码找 SKU；找不到才新建一个 `code = 条码` 的档案（不会再多出一条自建码档案）；
- 扫码页扫包装条码 → 同样按 `code = 条码` 定位；没建档就提示用这个码新建，或选第三方接口补全资料；
- 没条码的散装商品可以录入，同名会归并到一个 `code` 为空的档案，只是不能扫码定位；
- 同名但条码不同（不同规格）不会被合并，条码优先；
- 老数据里已有的 `GQ-XXXX` / 自定义码继续有效：扫到它的包装条码时，会按批次上的 `items.barcode` 反查回同一个 SKU。

**两个概念，两张表**

| | 是什么 | 例子 |
|---|---|---|
| 商品档案 `skus` | 手填的资料模板，长期复用，`code` 就是包装条码 | 「全脂牛奶」，单位盒，保质期 7 天，条码 `6901234567890` |
| 物品 / 批次 `items` | 一次入库产生的一条实物记录，有到期日，会吃掉会扔掉 | 12-08 到期的 2 盒牛奶 |

**条码规则**：2~32 位字母、数字或短横线，统一大写、去空格，非空时全局唯一；空字符串表示没有条码。前端的扫码库（html5-qrcode）能识别的 EAN-13 / UPC / Code128 等都落在这个范围里。

**第三方识别（预留口）**：录入页和商品档案页的条码字段旁把「本地扫描 / 万维易源 / 极数本源」全部摊开任选，扫码页未建档卡片也展示全部三种（本地扫描可再扫一个新码，查不到就带着码去新建），点击显式带 `provider=` 调用 `GET /api/barcode/lookup?barcode=...&provider=...`。后端在 `backend/barcode_api.py` 里定义了可插拔的 `BarcodeProvider` 接口，目前注册了「万维易源（showapi）」适配器占位（`implemented=False`，尚未接入具体请求）。以后只要实现 `ShowApiProvider.lookup()`，再在加载项配置里填好 `barcode_api_provider / barcode_api_key / barcode_api_secret` 即可，路由、按钮、配置项都不用改。未配置或未接入时会返回可读的 `message` 直接展示，不会 500。

**到期提醒（HA 通知）**：设置页「到期提醒」可开关、设置**离到期还有几天时开始提醒**（0–60，0 = 到期当天，默认 3），以及发一条测试通知。
- 判定口径：只算在库（`status=active`）且填了到期日的批次，`expire_on <= 今天 + days`（含已过期）；没有可提醒的就不发。
- 发送方式：默认调 HA `POST /api/services/persistent_notification/create`（HA 右上角铃铛里的持久通知，`notification_id=tuntunshu_expiry`，同名覆盖不会越堆越多）；在加载项配置里填了 `notify_service`（如 `mobile_app_iphone`，写 `notify.mobile_app_iphone` 也行）时再调 `/api/services/notify/{service}` 推到手机。
- 频控：`meta` 表记 `notify_last_on`，**每天最多成功发一次**；保存设置后会立刻检查一次（当天还没发过就马上发），平时由 `notifier.py` 启动 10 秒后先查一次、之后每 10 分钟轮询。
- 设置存在 `meta` 表（`notify_enabled` / `notify_days`），不用改加载项配置或重启；只有 `notify_service` 在加载项配置（`options.notify_service` 或环境变量 `NOTIFY_SERVICE`）里填。

**入库（+1）**：按商品档案新建一条 `items`，`expire_on = 购买日 + shelf_life_days`（档案里填 0 就不算，留空）。请求里带了 `expire_on` 就以请求为准（包装上印的日期更准）。**购买日来自 `added_on`，不传才是今天**——补录上周买的牛奶，到期日必须跟着购买日走，不能凭空多活一周。「记录购买」弹层里购买日、到期日、生产日是这一批各自的，不写回商品档案；同一商品隔几天再买就是新的一条批次。

**进度条只画临期那批**：多批取平均没有意义，用户要决定的是「先吃哪一包」。商品档案页和食材管理页都只给**最早到期的临期/已过期批次**画一条进度条，门槛取 `/api/config` 的 `soon_days`（默认 3 天，和清单页的「临期」筛选同一个值）；离到期还远时整块不显示。批次列表仍列全部在库批次，每行都有购买日和到期日。

**出库（−1）**：按**先到期先出**扣——有日期的按日期升序、没日期的沉底，逐条扣数量，扣光的那条改成 `used`（吃掉）或 `tossed`（扔掉）。库存不够直接 400，不会静默扣成负数。

**为什么要两张表**：改商品档案（比如把保质期从 7 天改成 10 天）不能影响已经入库的历史批次，否则昨天的牛奶今天就变日期了。档案是模板，批次是快照。

**打印**：`GET /api/skus/{id}/qr.svg` 出的是矢量 SVG，`<img>` 直接放或丢进 A4 排版都清晰。二维码内容是纯码字符串，不是 URL——改成 URL 需要外网可达的固定域名，等有子域名了再考虑。

---

## 分组、标签、品牌、食材：四个维度，别混着用

侧栏分四段，看着像重复，其实管的是四样东西：

| | 分组 `groups` | 标签 `tags` | 品牌 `brands` | 食材 `ingredients` |
|---|---|---|---|---|
| 挂在谁身上 | 物品批次 `items` | 商品档案 `skus` | 商品档案 `skus` | **两者都挂**（`items.ingredient_id` + `skus.ingredient_id`） |
| 关系 | 归属，**一个只能一个组**（`group_id` 单值） | 描述，**一个可挂多个**（`sku_tags` 多对多） | 归属，**一个只能一个品牌**（`brand_id` 单值） | 归属，**一个只能一个食材**（单值，指向受限词表） |
| 取值自由吗 | 自由建组 | 自由建标签 | 自由建品牌 | **不自由**：只能从 `ingredients` 表里选，名字受正则限制 |
| 自己还有层级吗 | 没有 | 没有 | **有**：品牌按 `category` 归拢（乳品 / 零食 / 日化…） | **有**：食材按 `kind` 归拢（蛋奶 / 蔬菜 / 菌菇 / 肉类 / 水产 / 主食 / 豆制品 / 水果 / 干货 / 其他） |
| 计数含义 | 组内**在库**数量（`status='active'`） | 挂这个标签的**档案数**，不看库存 | 属于这个品牌的**档案数** | 侧栏只列 `item_count > 0` 的（在库批次），管理页另给 `item_count` / `sku_count` |
| 侧栏点它 | 回首页清单，按组筛 | 进商品库，按标签筛 | 进商品库，按品牌筛 | 回首页清单：点**大类**筛整类、点**食材**筛单个（都**和分组可叠加**） |
| 能做什么 | 新建、改名、删（组内物品转未分组） | 新建、改名、删（只解绑，商品不删） | 在商品档案里新建；改分类走接口（商品变无品牌，商品不删） | 新建、改名、改大类、加别名、删（**被引用时 409，不解绑**） |

**标签和品牌为什么互斥**：两者都筛商品库，同时生效就是求交集，通常直接空列表。所以点标签会清掉品牌、点品牌会清掉标签，URL 上永远只有 `?tag=` 或 `?brand=` 其中一个。

**食材和分组为什么不互斥**：一个管「东西在哪」（冰箱 / 冷冻层），一个管「这是什么东西」（鸡蛋 / 白菜），两个一起用才是「冰箱里的鸡蛋」。所以 `pickIngredient()` / `pickIngredientKind()` 都不动 `activeGroup`，URL 上 `?group=1&ingredient=3` 或 `?group=1&ingredient_kind=蔬菜` 可以同时存在。

**「大类」和「单个食材」为什么互斥**：它们是同一维度的两种粒度——筛「肉类」时再筛「猪肉」只会得到同一个集合，反而让人以为筛选叠加出了问题。所以两者在 store 里是 `activeIngredient` / `activeIngredientKind` 一对状态：点任一边都会把另一边清空，传 `null`（全部食材）时两边一起清。

**食材为什么不能自由输入**：它是给食记（`E:\tools\cook`，同一台 HA 上的另一个加载项）对菜谱配料用的。菜谱里写的「鸡蛋」「番茄」要和库存对得上，靠的是**名字精确**——自由文本会出现「鸡蛋」「鲜鸡蛋」「土鸡蛋」三种写法，对不上就永远判成缺料。所以：

- 名字只允许中文、字母、数字，**不允许空格、括号、标点**，≤ 8 字（`INGREDIENT_NAME_RE`）。「鸡蛋（散装）」这种直接 400，前端新建框里也会立刻提示。
- 同义词走 `aliases`（逗号分隔，≤ 4 个），例如 番茄 = `西红柿,洋柿子`。食记会拿别名一起匹配。
- 它是**粗分类**，不是具体商品名：录「白菜」而不是「胶州大白菜 500g」。具体品名留在商品的 `name` 上，两者各管一层。

**为什么要同时挂在商品档案和批次上**：商品档案上挂的是「这类东西是什么」，入库时批次**自动继承**（`service.adjust_stock()` 里从 `skus.ingredient_id` 复制）；但真正决定「冰箱里有没有」的是**批次**——同一个商品可能一半吃了一半还冻着。所以清单一律按批次的 `ingredient_id` 算，改商品档案的食材不会追溯改历史批次的归类（和保质期同一条原则：档案是模板，批次是快照）。

**自动归类**：老数据升级上来时 `ingredient_id` 都是 0（迁移只加列，绝不猜名）。管理页的「试算一下」会按商品名给出建议：`_norm_food()` 去掉括号内容、标点、空白后，用「完全相等 100 分 + 包含则按长度得分」的方式找最长命中——`大白菜 → 白菜`、`西红柿 → 番茄`（走别名）、`鸡胸肉 → 鸡肉`；同分命中两个不同食材就记 `ambiguous` 并跳过，不瞎猜。**必须点确认才落库**，而且只填 `ingredient_id = 0` 的记录，已经手选过的绝不覆盖。

**默认食材是种子，不是固定项**：首次建库时种 76 条（`DEFAULT_INGREDIENTS`），`meta` 表记一个 `ingredients_seed` 标记，只种一次。用户删掉的默认食材**重启不会复活**——和 `options_seed` 同一套机制。

**删除为什么是硬拦截**：分组/标签/品牌删掉时是「就地解绑」（物品转未分组、商品不删），因为那些是归类便利；食材是食记的匹配依据，悄悄把 10 条记录的食材清成 0 会让「能做啥」突然变少且查不出原因。所以 `DELETE /api/ingredients/{id}` 在有引用时直接 409，让用户先处理那几条记录。

**首页和侧栏的计数口径**：侧栏「全部食材」显示的是**当前清单的件数**（和「分组 → 全部」一致，不是字典条数 76 那个概念）；大类行是该类下在库批次的合计，每个食材后面的数字是它自己的在库批次数；「未归类」只在真有 `ingredient_id = 0` 的批次时才出现。侧栏食材段**只列有库存的大类**，空类不占位置。

---

## 添加功能该去什么地方

**品牌为什么不直接存商品上**：同一品牌会被十几个商品用到，改名、改分类要能一处改完全生效；侧栏还要按品牌分类归拢。存成文本字段这两件事都做不到。

**为什么标签不进 `items`**：标签描述的是「这个牌子/这款东西是什么」，同一款商品的所有批次都该一样。挂在批次上，每进一次货就要重打一遍标签。

**存储方式**：`tags` 存名字，`sku_tags` 存关联。商品行上的 `tags` 是列表接口用 `tag_map()` 一次查出来附上的（不是 N+1），改名只改 `tags.name`，商品侧自动跟着变。

**录入时可以直接敲新标签**：`_resolve_tag_ids()` 会在 `sku_tags` 里找不到对应名字时顺手建一个，所以不用先去侧栏建标签再回来选。

**首页也能看到标签**：`list_items()` 会把每条物品关联商品的标签一起带出来（同一份 `tag_map()`），所以清单卡片上能显示「早餐」这类描述。手工散装录入的 `sku_id = 0`，没有商品档案也就没有标签，这是刻意的——标签属于档案，不属于某一袋东西。

**批量打标签**：商品库点「选择」进多选，底部「加标签 / 移除标签」一次处理一批。接口是 `POST /api/tags/{id}/skus`，返回的 `affected` 是**实际变化**条数（已经挂过该标签的商品不算）。

---

## 添加功能该去什么地方

### 场景 1：加一个数据字段（以「价格 cost」为例）

按顺序改六处，少一处就会出错：

1. `backend/db.py` — `SCHEMA` 里加一列：`cost REAL NOT NULL DEFAULT 0,`
2. `backend/repository.py` — `COLUMNS` 加 `"cost"`，并在 `insert_item()`、`replace_all()` 的 INSERT 字段列表里补上
3. `backend/service.py` — `_clean()` 里加类型校验（照 `qty` 那段抄）
4. `frontend/src/types/index.ts` — `Item` 接口加 `cost: number`
5. 前端表单/列表 — `views/ItemEditView.vue` 里改三处：`FormState` 接口 + `form` 初值、`loadItem()` 的 `Object.assign`、`save()` 的 `payload`；列表再按需要展示
6. `backend/db.py` 的 `_MIGRATIONS` 加一行 `("items", "cost", "REAL NOT NULL DEFAULT 0")` —— 启动时自动 `ALTER TABLE` 补列，老数据保住。只有改类型、删列才需要删库重建

> 为什么第 2 步的 `COLUMNS` 这么关键：`_clean()` 遍历它做校验、`update_item()` 用它拼 SET 子句。漏了它，字段能插进去但改不动。

### 场景 2：加一个接口

| 步骤 | 文件 |
|---|---|
| 1. 写业务函数 | `service.py`，签名 `def xxx(cfg, ...) -> dict` |
| 2. 写 handler | `routes.py`，`async def xxx(request)`，解析 → 调 service → `web.json_response` |
| 3. 挂路由 | `routes.py` 底部 `register()` 加一行 |
| 4. 前端调用 | `api/client.ts` 加方法，或页面里直接 `api.get/post` |

### 场景 3：加一个页面

1. 建 `frontend/src/views/XxxView.vue`
2. `router/index.ts` 加一条路由（用 `() => import(...)` 懒加载）
3. 需要底部入口就去 `components/TabBar.vue` 的 `tabs` 加一项（SVG 用 24×24 描边路径）
4. 如果是全屏表单类页面（不要底部导航），路由 `meta` 加 `hideTab: true`，`App.vue` 会自动隐藏 TabBar

### 场景 4：加一种筛选

- 前端：`HomeView.vue` 的 `tabs` 数组加一项
- 后端：`service.list_items()` 的白名单加 key，`repository.list_items()` 加 elif 分支拼条件

### 场景 5：加一个 HA 传感器

- `ha_bridge.py` 的 `entities` 字典加一条 `sensor.expiry_xxx`
- 如果状态值是新的统计量，先在 `service.build_stats()` 里算出来
- 仪表盘上就能直接引用，不用重启 HA

### 场景 6：加一个统计指标

分两种情况，别混：

**只要一个数字（首页四个格子 / HA 传感器用）**

1. `repository.py` 加一个 `count_xxx(conn, ...)` 只读函数
2. `service.build_stats()` 组装进返回字典
3. `StatsView.vue` 顶部那四张卡读的是它
4. 需要给 HA 用的话，`ha_bridge.py` 加实体

**要画图（趋势 / 分布 / 排行）**

1. 数据从 `stock_logs` 来：`repository.logs_between(conn, start, end)` 一次取够
2. 在 `service.build_report()` 里聚合并返回新字段（时间窗、分桶都在这里定）
3. `StatsView.vue` 按现有 `section-card` 的结构加一块
4. 时间窗只认 `service.REPORT_DAYS` 里的值，加窗口记得同步前端 `ranges`

`build_stats` 和 `build_report` 刻意分成两个接口：前者被 HA 传感器轮询，形状不能随便动；后者是画图用的，字段可以随图改。

### 场景 7：改过期/临期口径

- 「今天」只从 `service.today_str()` 取，别在别处写 `datetime.now()`
- 临期窗口：`service.soon_until(today, cfg.soon_days)`
- SQL 条件在 `repository.list_items()` 的 `expired` / `soon` 分支

### 场景 8：加登录 / 家庭共享

- 后端：在 `app.py` 的 `middlewares` 列表最前面加认证中间件；用户身份可从 HA 的 `X-Remote-User-Id` 头取，或自己发 PIN
- 数据层：`db.py` 的表加 `owner TEXT`，`service.list_items()` 按 owner 过滤
- 前端：`api/client.ts` 统一往 headers 塞令牌，401 时跳登录页
- 实时刷新：aiohttp 的 `StreamResponse` 做 SSE，前端用 `EventSource`（还没实现）

### 场景 9：给商品档案加字段（以「最低库存 min_stock」为例）

商品走的是另一套白名单，顺序和物品那条线平行：

1. `backend/db.py` — `skus` 建表语句加 `min_stock INTEGER NOT NULL DEFAULT 0,`
2. `backend/db.py` — 老库补列：`_MIGRATIONS` 加 `("skus", "min_stock", "INTEGER NOT NULL DEFAULT 0")`
3. `backend/repository.py` — `SKU_COLUMNS` 加 `"min_stock"`，同步改 `insert_sku()` 与 `update_sku()` 的字段拼接
4. `backend/service.py` — `_clean_sku()` 加整数分支（照 `shelf_life_days` 抄）
5. `frontend/src/types/index.ts` — `Sku` 加 `min_stock: number`
6. `frontend/src/views/SkuEditView.vue` — `FormState` + `form` 初值、`load()` 的 `Object.assign`、`save()` 的 `payload`
7. 要用起来（比如库存低于它显示红字）就在 `SkuListView.vue` / `ScanView.vue` 里判断

### 场景 10：改分组功能

侧栏的所有交互在 `components/SideBar.vue`，数据在 `stores/items.ts` 的 `groups` / `activeGroup`：

| 想做什么 | 改哪里 |
|---|---|
| 加一种固定入口（如「临期」快捷分组） | SideBar 里照「未分组」加一个 `pick(GroupKey)`，`GroupKey` 目前是 `number \| 'none' \| null` |
| 分组排序 / 拖动 | `groups.sort` 字段已存在；补一个 `PATCH /api/groups/{id}` 带 sort，或新增 `/api/groups/reorder` |
| 改删除行为（如禁止删除有物品的组） | `service.delete_group()`，现在是「物品转未分组」 |
| 按分组统计 | `repository.list_groups()` 的 count 子查询，或 `service.build_stats()` 加一个维度 |

> 注意：`activeGroup` 被删掉后 `fetchGroups()` 会自动回落到「全部」。删组的代码里**必须先刷 groups 再刷 items**，否则列表还用着已删除的 group id，查出来是空的。

### 场景 11：改条码规则或库存策略

| 想做什么 | 改哪里 |
|---|---|
| 放宽条码字符/长度限制 | `service.py` 的 `SKU_CODE_RE`（前端 `SkuEditView.validate()` 要同步改） |
| 调整统一 SKU 的归并规则 | `service.create_item()`：条码优先、同名补绑空条码、同名不同条码另建档都在这里 |
| 老数据条码别名反查 | `repository.get_sku_by_item_barcode()` + `service._find_sku_by_barcode()` |
| 出库改成"后到期先出"或按指定批次扣 | `repository.sku_batches()` 的 ORDER BY；按批次扣则在 `service.adjust_stock()` 里接一个 `batch_id` |
| 出库时记一条流水（可统计消耗） | 新建 `movements` 表 + `repository.insert_movement()`，在 `adjust_stock()` 两个分支里各写一条 |
| 入库默认数量改成 1 箱 | `adjust_stock()` 的 `qty` 默认值，或商品档案加一个 `default_qty` 字段 |
| 扫码后直接出库不确认 | `ScanView.vue` 的 `handleCode()` 里拿到 `sku` 后直接调 `adjust(-1)` |

> 商品档案和物品的字段是两套：`repository.SKU_COLUMNS` 管商品，`repository.COLUMNS` 管物品。给商品加字段时顺序是 `db.SCHEMA` → `SKU_COLUMNS` → `insert_sku()/update_sku()` 的 SET/INSERT → `service._clean_sku()` → `types/index.ts` 的 `Sku`。

### 场景 12：接第三方条码识别服务（万维易源 / 极数本源）

接口和按钮已经留好，接入只改后端适配器：

1. 在 `backend/barcode_api.py` 对应子类里把 `implemented = True`，实现 `lookup(cfg, barcode)`：
   - `ShowApiProvider`（万维易源，key=`showapi`）：用 `barcode_api_key / barcode_api_secret` 调服务商接口；
   - `ApizeroProvider`（极数本源，key=`apizero`，别名 `jishu`）：只需 `barcode_api_key`。官方「商品条码查询PRO」是 `GET https://v1.apizero.cn/api/barcode-gs1?code=<条码>`，请求头 `Authorization: Bearer <API Key>`；外层 `code == 0` 且 `data.found == true` 才算查到（`found=false` 是没收录，不是错误，别重试）；`name / brand / category / images[0]` 可直接映射到 `BarcodeResult`。另有免费版 `GET /api/barcode-lookup?barcode=<条码>`，注意参数名是 `barcode`、且不含图片；
   - 两边超时统一用 `cfg.barcode_api_timeout`，网络/解析/业务异常都包成 `BarcodeProviderError`，返回 `BarcodeResult(name, brand, category, unit, image_url, raw)`；
2. 新增服务就再加一个 `BarcodeProvider` 子类并注册进 `PROVIDERS`（可选 `aliases` 写别名），同时在 `config.yaml` / `.env.example` 里加对应选项；
3. 在加载项配置（或环境变量）里设置 `barcode_api_provider=showapi` 或 `apizero`（写 `jishu` 也可以）与密钥即可，前端「第三方识别」按钮会自动显示服务名并工作。

注意：外部服务挂了不能拖垮页面（8 秒超时）；识别结果由用户确认后才保存，不自动落库；极数本源按次计费且免费额度很低（未登录约 2~5 次/日），后续可在 `service.lookup_barcode_external()` 外面加缓存表避免重复扣费；商品图地址来自外站，要长期保存需另接下载/上传逻辑。

### 场景 13：改标签的行为

| 想做什么 | 改哪里 |
|---|---|
| 改数量上限 / 标签名长度 | `service.py` 的 `MAX_SKU_TAGS` / `MAX_TAG_NAME_LEN`（前端 `SkuEditView` 的 `MAX_TAGS` 同步） |
| 标签改成必须从已有里选，不能现敲 | `service._resolve_tag_ids()` 改成「找不到就 400」，前端去掉 `.tag-input` |
| 标签也能打在物品批次上 | 新建 `item_tags` 关联表 + `repository.item_tag_map()`，在 `_clean()` 里接 `tags`，与 `sku_tags` 互不干扰 |
| 侧栏标签段只显示有商品的 | `repository.list_tags()` 的 SQL 加 `WHERE (SELECT COUNT(*) ...) > 0` |
| 点标签时按「标签 + 关键词」联合筛 | 后端已支持（`tag` 和 `q` 可同时传），前端 `SkuListView.load()` 里两个参数都带上即可 |

> 标签和分组的字段完全是两套：标签在 `tags` / `sku_tags`，不进 `items` 也不进 `skus` 的列。所以加标签功能**不需要**动 `COLUMNS` / `SKU_COLUMNS`。

### 场景 14：加一种批量操作（以「批量改存放位置」为例）

前端照 `SkuListView.vue` 里现成的多选来做：

1. `selecting` / `selected` 已经在了，底部 `.bulk-bar` 加一个按钮；
2. 点按钮时把 `selected` 发给后端，成功后 `await load()` 并把 `selected = []`；
3. 提示条用 `showFlash()`，不要用 `alert`（预览面板/iframe 里会被拦）。

后端照 `service.tag_skus()` 写：先 `repository.existing_sku_ids()` 过滤掉已删除的 id，再批量 UPDATE，**返回实际影响条数**而不是传入条数——否则界面会提示「改了 5 个」，其实只有 2 个真的变了。路由挂在 `/api/skus/bulk-xxx` 这种路径下，避免和 `/api/skus/{sku_id}` 的整数转换打架。

### 场景 15：改打印排版

`PrintView.vue` 只管选商品和排 DOM，真正的版式在 `style.css` 末尾：

| 想做什么 | 改哪里 |
|---|---|
| 一页几列 | `@media print` 里 `.sheet { grid-template-columns: repeat(3, 1fr) }` |
| 纸型 / 页边距 | `@page { size: A4; margin: 8mm }` |
| 二维码大小 | `.label-qr { width: 18mm }`（屏幕预览的那份在 `@media (min-width: 640px)` 外面） |
| 贴纸改标签机纸（如 50×30mm） | `@page { size: 50mm 30mm }`，`.sheet` 改成 1 列，`.label` 去掉虚线框 |

二维码必须始终白底（`.label-qr { background: #fff }`）：SVG 是黑色模块 + 透明底，深色模式下不铺白就消失了。打印时 `body` 也要强制白底，否则暗色主题会把整张纸染黑。

### 场景 16：改食材行为

食材是「受限词表 + 别名 + 自动归类」三件事，改的地方各不相同：

| 想做什么 | 改哪里 |
|---|---|
| 放宽/收紧名字规则 | `service.py` 的 `INGREDIENT_NAME_RE` / `MAX_INGREDIENT_NAME_LEN`；前端 `IngredientsView.vue` 的 `nameProblem()` 是同一套规则的即时提示，要一起改 |
| 加一个大类 | `service.py` 的 `INGREDIENT_KINDS`（顺序即侧栏/管理页的显示顺序）；侧栏无需改动，`ingredientGroups` 直接按这份顺序分段。老数据里该大类的食材不受影响 |
| 改侧栏食材段的分层 | `stores/items.ts` 的 `ingredientGroups`（分段与计数）+ `SideBar.vue` 的 `pickIngredientKind()` / `collapsedKinds`（点大类筛整类、箭头只折叠）；按大类筛选的后端入口在 `repository.list_items` 的 `ingredient_kind` 分支 |
| 别名上限改了 | `service.py` 的 `MAX_INGREDIENT_ALIASES` |
| 改默认食材清单 | `service.py` 的 `DEFAULT_INGREDIENTS`。**只对新库生效**——`meta.ingredients_seed` 已经写过一次，老库不会补种；要补给老库得手动删掉那行 meta 标记，或者让用户自己加 |
| 改自动归类的打分规则 | `service.py` 的 `_norm_food()` / `_guess_ingredient()`。改完先跑 `POST /api/ingredients/auto-assign {apply:false}` 看一遍建议再落库 |
| 让排序按拼音/字数而不是大类 | `service.list_ingredients()` 末尾的重排那段。**不要改 `repository.list_ingredients` 的 ORDER BY 来排中文**：SQLite 按 UTF-8 字节比，中文会排成「主食、蔬菜、水果…」这种莫名其妙的位置 |
| 删除时改成「自动解绑」 | `service.delete_ingredient()` 的 409 分支。语义上不建议——食记会因此悄悄少做几道菜 |
| 加一种「录入」 | `components/CreateSheet.vue` 的 `.create-list` 加一条 `RouterLink`（记得在 `router/index.ts` 补路由）；入口仍是首页的 `+`，`HomeView` 里只控制 `chooser` 开关 |
| 让食材录入直达弹窗而不是页面 | 现在故意落到 `/ingredients?new=1` 聚焦名称框——建食材要选大类、看名称规则，弹窗里塞不下。真要弹窗，得在 `CreateSheet` 里加一个表单分支 |
| 食记按新别名匹配 | 别名本身就会随 `list_items` 的 `ingredient_aliases` 一起下发，食记侧不用改；但**改完要等它的缓存过期**（`pantry_cache_seconds`，默认 60s） |

> 食材是唯一一个「名字被另一个应用依赖」的字段。改名前先想一下：食记里那些菜谱的配料写的是哪个名字，改完是否还能对上（对不上就会从「能做」变「差一样」，而且不会报错）。

---

## API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/items?filter=&q=&group=&ingredient=&ingredient_kind=` | filter: active / soon / expired / used / tossed；group: all / none / 分组 id；ingredient: all / none / 食材 id；ingredient_kind: all / none / 食材大类（侧栏点大类时用，`none` = 食材没填大类，和「没挂食材」的 `ingredient=none` 不是一回事）；三者可同时传；每条带 `tags`（从关联商品档案借来的，手工散装录入为 `[]`）和 `ingredient` / `ingredient_kind` / `ingredient_aliases`（未归类时为 `""`） |
| GET | `/api/items/{id}` | 单条详情，编辑页回填用；不存在返回 404 |
| POST | `/api/items` | 新建，201 + 完整记录 |
| PUT / PATCH | `/api/items/{id}` | 部分更新（两者共用同一 handler） |
| DELETE | `/api/items/{id}` | 删到回收站，返回 `{deleted, trash_id, name}`；前端拿 `trash_id` 做 5 秒撤销 |
| POST | `/api/items/{id}/out` | 快捷出库：直接扣**这条批次**（不是按商品 FEFO），body `{qty: 1, reason: "used"\|"tossed"}`，返回 `{item, log_id, qty, reason}` |
| POST | `/api/logs/{log_id}/undo` | 撤销快捷出库：数量加回、状态改回在库、删掉那笔流水。重复撤销 404，批次已删则 409 |
| GET | `/api/trash` | 回收站列表 `{items: [{trash_id, name, qty, unit, category, expire_on, deleted_at, days_left}]}`，后删的在前，最多 50 条 |
| POST | `/api/trash/{trash_id}/restore` | 撤销删除，返回 `{id, name}`。原 id 被占用时换新 id。回收站保留 7 天，启动时清过期的 |
| GET | `/api/groups` | `{groups: [{id,name,sort,count}], ungrouped}`，count 为该组在库数 |
| POST | `/api/groups` | 新建分组，重名返回 400 |
| PATCH | `/api/groups/{id}` | 重命名 |
| DELETE | `/api/groups/{id}` | 删分组，组内物品转为未分组，返回 `{deleted, moved}` |
| GET | `/api/stats` | total / soon / expired / next / next_name / next_expire_on（HA 传感器共用这份） |
| GET | `/api/stats/report?days=30` | 统计页图表：`summary`（本期出库/丢弃/入库/笔数/环比）、`trend`（按天或按周，>31 天自动切周）、`by_group` / `by_category` / `top`、`stock`（在库按分组/品类构成）。days 只认 7 / 30 / 90 |
| GET | `/api/skus?q=&tag=&brand=` | 商品库列表，带 `stock` / `batches` / `next_expire_on` / `next_start_on` / `tags` / `brand` / `image`；`tag` / `brand` 传 id 分别按标签、品牌筛；关键词也搜品牌名 |
| POST | `/api/skus` | 新建商品档案，201；`code` 就是包装条码（可留空 = 没有条码），不再自动生成自建码；`tags` 里的新名字会自动建标签 |
| GET | `/api/skus/{id}` | 商品详情 + `items`（在库批次，先到期先出顺序）+ `tags` |
| PUT / PATCH | `/api/skus/{id}` | 部分更新；改条码时校验唯一；**带了 `tags` 才动标签**（整份替换） |
| DELETE | `/api/skus/{id}` | 有在库数量返回 400；成功后返回 `{deleted, detached}`，并清掉它的标签关联 |
| GET | `/api/skus/code/{code}` | **扫码定位**，按统一条码（含老数据批次条码别名）取商品 + 批次；不存在 404 |
| POST | `/api/skus/{id}/stock` | 入库/出库：`{delta: 1 \| -1, qty, expire_on?, reason?}` |
| GET | `/api/skus/{id}/qr.svg` | 商品条码二维码（`image/svg+xml`，缓存 1 天）；没有条码返回 400 |
| GET | `/api/tags` | `{tags: [{id,name,sort,count}], total}`；count 是挂这个标签的商品数，total 是商品总数 |
| POST | `/api/tags` | 新建标签，重名直接返回已有的那个（不报错） |
| PATCH | `/api/tags/{id}` | 重命名；商品上的标签名是 join 出来的，自动跟着变 |
| DELETE | `/api/tags/{id}` | 只解除关联，商品不删；返回 `{deleted, unlinked}` |
| POST | `/api/tags/{id}/skus` | **批量打标签**：`{sku_ids: [...], action: "add" \| "remove"}`；返回 `{tag_id, action, affected, count}`，`affected` 是实际变化条数（已挂过的不算） |
| GET | `/api/brands` | `{brands: [{id,name,category,sort,count}], total}`；按品牌分类排序，未分类沉底 |
| POST | `/api/brands` | 新建品牌 `{name, category}`；重名返回已有的那个（顺手补分类），不报错 |
| PATCH | `/api/brands/{id}` | 改名 / 改分类；商品上存的是 id，改完所有商品自动跟着变 |
| DELETE | `/api/brands/{id}` | 商品变「无品牌」，商品不删；返回 `{deleted, detached}` |
| GET | `/api/options` | 分类 / 位置候选：`{categories: [{id,kind,name,sort,count}], locations: [...]}`，`count` = 被多少条 items+skus（分类还含 brands）引用；品牌分类下拉也读这份 categories |
| POST | `/api/options` | 新建候选 `{kind: 'category'\|'location', name}`；重名返回已有的那条 |
| PATCH | `/api/options/{id}` | 改名。**会连带 UPDATE items / skus 上同名文本（分类还会更新 brands.category）**，返回 `changed` = 一起改掉的记录数 |
| DELETE | `/api/options/{id}` | 删候选；还有 items / skus / brands 在用时 409，不会把记录上的分类抹掉 |
| GET | `/api/config` | 前端只读配置 `{soon_days}`；进度条是否显示、清单页「临期」筛选共用这个门槛，配置在加载项 options 里改 |
| GET | `/api/notify/settings` | 到期提醒设置 `{enabled, days, ha_connected, notify_service, last_notified_on}` |
| PUT | `/api/notify/settings` | 保存 `{enabled?, days?}`；`days` 为 0–60 的整数，非法 400；保存后会立刻触发一次提醒检查 |
| POST | `/api/notify/test` | 立刻发测试通知 `屯屯鼠 · 测试通知`，返回 `{sent, persistent, push, error}`；未连 HA 时 `sent=false` 并在 `error` 说明 |
| GET | `/api/ingredients` | 食材字典：`{ingredients: [{id,name,kind,aliases,unit,sort,item_count,sku_count}], kinds, untagged}`；`item_count` 是在库批次数、`sku_count` 是商品档案数；按 `INGREDIENT_KINDS` 固定顺序分组，不按拼音/字节 |
| POST | `/api/ingredients` | 新建 `{name, kind, aliases, unit}`；名字过 `INGREDIENT_NAME_RE`（中文/字母/数字，≤8 字），大类必须在内置 10 类里；重名不报错，返回已有那条并带 `created: false` |
| PATCH | `/api/ingredients/{id}` | 改名 / 改大类 / 改别名；改名的唯一性同样校验 |
| DELETE | `/api/ingredients/{id}` | **有引用直接 409**（返回被多少条 items/skus 引用），不做解绑 |
| POST | `/api/ingredients/auto-assign` | 自动归类：`{apply: false}` 只试算返回建议列表，`{apply: true}` 落库；只填 `ingredient_id = 0` 的记录，`ambiguous` 的跳过 |
| GET | `/api/ingredients/{id}/batches` | 该食材的在库批次 `{ingredient, batches, stock}`；**商品档案入库的和食材页手记的都算**（都按 `ingredient_id` 查），带 `sku_name` 标来源，先到期先出 |
| POST | `/api/ingredients/{id}/batches` | 记一次购买 `{added_on, expire_on, produced_on, qty, unit, location, note}`；建 `sku_id=0` 的批次，不造商品档案；购买日默认今天，到期日留空就是「未标到期」 |
| POST | `/api/media` | **上传主图**：请求体直接是图片字节，`Content-Type` 限 `image/jpeg\|png\|webp`，≤5MB；返回 `{path, bytes}`，path 写进 `skus.image` |
| DELETE | `/api/media/{name}` | 删图（换图 / 删商品时由后端自动调用，前端一般不用管） |
| GET | `/api/lookup?barcode=` | 本地回填：优先按统一 SKU 条码（含旧条码别名）返回 `source:"sku"`，其次历史物品 `source:"local"`，否则 `none` |
| GET | `/api/barcode/providers` | 第三方识别服务状态：`{current, ready, providers:[{key,label,implemented,configured,ready,missing}], timeout_seconds}`，不含密钥 |
| GET | `/api/barcode/lookup?barcode=&provider=` | 第三方识别：返回 `{barcode, provider, provider_label, configured, found, item, message}`；未配置/未接入也回 200，用 `message` 提示 |
| GET | `/api/export` | 全量 JSON 下载（version 7），含 `items` / `skus` / `brands` / `tags` / `sku_tags` / `options` / `ingredients` / `logs`，前六张表保留原 id（**图片文件不在 JSON 里**，只带 `skus.image` 路径） |
| POST | `/api/import` | 全量替换；旧格式（只有 items）导入时保留商品库，返回 `catalog: "kept"`。备份里没有 `logs` 键则清空流水（库存已换了一套，旧流水留着统计会自相矛盾）。**导入前自动整库快照**到 `data/backup/auto-*.db`（保留 5 份），文件名在返回的 `backup` 里 |
| GET | `/health` `/ready` | 存活 / 就绪（HA watchdog 打 /health） |

错误统一返回 `{"error": "可读文案"}`，状态码语义正常（400 / 404 / 500）。

---

## 数据模型

```sql
items(
  id, name, barcode, category, qty, unit, location,
  sku_id,             -- 关联的商品档案，0 = 手工散装录入
  group_id,           -- 所属分组，0 = 未分组（不设外键，删组时手动归零）
  ingredient_id,      -- 所属食材，0 = 未归类（指向 ingredients，入库时从档案继承）
  expire_on,          -- YYYY-MM-DD，空 = 未标日期
  produced_on,        -- YYYY-MM-DD，生产日期，空 = 不知道（进度条退回用添加日期）
  added_on,           -- YYYY-MM-DD，添加（买入/入库）日期，只填到期日时进度从这天算
  note,
  status,             -- active | used | tossed
  created_at, updated_at
)

groups(
  id, name,           -- 名称唯一
  sort,               -- 排序，越小越靠前
  created_at
)

skus(
  id, code,           -- 包装商品条码（SKU 唯一标识；空 = 无条码）；扫码 +1/-1 都认它
  name, category, unit, location, group_id,
  brand_id,           -- 所属品牌，0 = 无品牌（单值，跟 tags 的多对多不同）
  ingredient_id,      -- 所属食材，0 = 未归类。入库时批次继承这一格
  image,              -- 主图路径 /media/xxxx.jpg，空 = 没图。字节在磁盘不在这里
  shelf_life_days,    -- 入库时按这个天数自动算到期日，0 = 不算
  note, created_at, updated_at
)

brands(
  id, name,           -- 品牌名唯一，如「伊利」
  category,           -- 品牌分类，取值来自 options(kind='category')；侧栏按它给品牌归组
  sort, created_at
)

ingredients(          -- 食材字典：受限词表，商品和批次各挂一个，食记按它对菜谱配料
  id,
  name,               -- 名称唯一，只允许中文/字母/数字，≤8 字，如「鸡蛋」「白菜」
  kind,               -- 大类：蛋奶/蔬菜/菌菇/肉类/水产/主食/豆制品/水果/干货/其他
  aliases,            -- 别名，逗号分隔，≤4 个，如「西红柿,洋柿子」。食记一起匹配
  unit, sort, created_at
)

meta(                 -- 杂项键值。options_seed 标记默认候选已种过（有它才不会把删掉的默认项重启补回来）
  key, value
)

trash(                -- 回收站：删除的条目先整行 JSON 存这儿，撤销时原样插回
  id, payload, name, deleted_at   -- 7 天后启动时清掉
)

options(
  id,
  kind,               -- category | location。items/skus 上仍存文本，这张表只管候选
  name,               -- 候选名，如「乳制品」「冰箱冷藏」。(kind, name) 唯一
  sort, created_at
)

tags(
  id, name,           -- 名称唯一，如「早餐」「减脂」
  sort, created_at
)

sku_tags(             -- 多对多，商品挂标签。复合主键天然去重
  sku_id, tag_id,
  PRIMARY KEY (sku_id, tag_id)
)

stock_logs(           -- 库存流水：每次入库/出库一行，统计页的唯一数据源
  id, sku_id, item_id,
  name, category, group_id,  -- 变化当时的快照：换分组不会追认到新分组头上
  qty,                 -- 正数入库、负数出库
  unit, reason,        -- reason: in | used | tossed
  day,                 -- YYYY-MM-DD，按天分组用，避免每次 substr() 扫全表
  created_at
)
```

**商品图片为什么不进数据库**：一张图几百 KB，塞进 SQLite 之后每次查商品都会带着它，备份 JSON 也会被撑爆。所以拆成两半——路径写 `skus.image`，字节落在**库文件旁边的 `data/media/`**。这个目录跟着 HA 的 `/data` 持久卷走，升级镜像不丢；换机器时如果只拷了 JSON 备份，图会显示成没图（路径还在、文件不在），要连 `data/media` 一起拷。

**为什么要多一张流水表**：`items` 只存「现在还剩多少」，出库扣掉的量当场就被覆盖了，光靠它算不出「这周用了多少、扔了多少、在哪儿用掉的」。所以任何扣减库存的代码路径都必须走 `service._record()` 记一笔——漏一处，统计数字就会悄悄偏小。商品改名、换分组不影响历史流水（记的是快照），但删商品不会清流水（历史归历史）。

**关键约定：`status` 只有三个值，"过期"不是状态，是算出来的。**

否则每天要跑一遍 UPDATE，而且状态和日期两份口径迟早打架。要查"哪些过期了"，永远用 `expire_on < 今天` 现算。

**到期进度条怎么算**：`(今天 − 起点) ÷ (到期日 − 起点)`。起点依次取 `produced_on`（生产日期）→ `added_on`（添加日期）→ `created_at` 前 10 位（入库日）。包装上只印到期日的东西也能画出进度；「添加日期」在录入页可以改，买了好几天才补录也能算准——不然今天录的东西进度永远是 0%。百分比不落库：它每天都在变，存下来第二天就是错的。颜色只看还剩几天（过期红 / ≤3 天橙 / 其余绿），和清单徽章同一套口径，所以逻辑只写在 `data/options.ts` 的 `expireProgress()` 里，三个页面共用。

**分组为什么用 id 而不是名字**：改名只动 `groups` 一行，不必更新所有物品；删组也是 `UPDATE items SET group_id = 0`，物品数据不丢。

**删除为什么先进回收站**：删条目是家里最容易误触的操作，物理删除没有回头路。现在删的是真行，但整行 JSON 先存进 `trash`，接口返回 `trash_id`，前端拿它做 5 秒撤销。没有给 `items` 加 `deleted_at` 做软删除，是因为那样 `list_items` / 统计 / 导出 / 库存计算全都要加过滤条件，漏一处就多出一条幽灵记录；回收站只有「删除」和「撤销」两个入口，不容易漏。

**5 秒之后也能捡回来**：撤销条只是当场兜底，错过就没了。设置页的「回收站」会列出 7 天内删掉的条目（名字、数量、删除日期、还剩几天清理），点「恢复」原样插回——id 和创建时间都保留，流水里的 `item_id` 还对得上；原 id 被新数据占用时自动换新 id，内容不变。列表只返回认得出的字段，整行 payload 里的备注不外发。

**数据自己会收拾的两件事**（启动时跑，失败只记日志）：回收站里超过 7 天的记录清掉；`data/media` 里没有任何商品引用、且超过 24 小时的图片删掉——图片是选中就上传落盘、保存才写进 `skus.image`，用户选了图又取消，文件就没人引用了。24 小时的门槛是留给「正在编辑、还没点保存」的那张。

**备份文件长什么样**（`GET /api/export`）：

```json
{
  "version": 7,
  "exported_at": "2026-12-01T19:20:00",
  "items":   [ ... ],          // 物品批次（含 produced_on 生产日期、added_on 添加日期、ingredient_id）
  "skus":    [ ... ],          // 商品档案（含 brand_id / ingredient_id / image 路径）
  "brands":  [ ... ],          // 品牌档案（含分类）
  "tags":    [ ... ],          // 标签
  "sku_tags": [{"sku_id": 1, "tag_id": 3}],
  "options": [{"id": 1, "kind": "category", "name": "乳制品", "sort": 1}],
  "ingredients": [{"id": 1, "name": "鸡蛋", "kind": "蛋奶", "aliases": "蛋,土鸡蛋", "unit": "", "sort": 1}],
  "logs":    [ ... ]           // 库存流水，恢复后出库统计才不会空
}
```

前六张表**保留原 id**：`items.sku_id`、`items.ingredient_id`、`sku_tags`、`skus.brand_id`、`skus.ingredient_id` 都靠 id 关联，重新编号等于把关系撕断。导入是"先清空再写入"，所以沿用旧 id 不会撞主键。旧备份没有 `ingredients` 段时，导入只替换商品那套数据，**现有食材字典原样保留**（不然用户误点一次旧备份，辛辛苦苦整理的食材就没了）。

**图片不在备份里**：JSON 只带 `image` 路径。要完整搬家就连 `backend/data/media/`（加载项里是 `/data/media`）一起拷。

旧备份（`version` 缺省、只有 `items`）照样能导，此时商品档案和标签**保持不动**——不然用户误点一次旧备份，辛苦填的商品就没了。`version ≤ 3` 的备份没有 `brands` 段，导入后商品全部变成「无品牌」；`version ≤ 4` 的没有 `produced_on`，导入后生产日期为空（进度条退回入库日）；`version ≤ 5` 的没有 `options`，导入后按记录里的值自动收编进字典；`version ≤ 6` 的没有 `ingredients` 段，导入后食材字典和所有 `ingredient_id` **保持原样**（不会因为导了老备份就丢掉整理好的食材）。其余照常。

**分类和位置为什么是「字典表 + 文本字段」**：`items` / `skus` / `brands` 上存的仍然是文本（统计、导出、HA 传感器全按文本读，改成 id 是一次大迁移），`options` 表只管两件事——下拉里有哪些候选、改名时把同名文本一起改掉。品牌分类和商品分类共用同一份 `category` 字典：新建 / 改名 / 删除后，品牌管理页和商品档案页的「新建品牌」下拉会立即跟着更新。启动时会自动把库里已有但不在候选里的值收编进来，所以老库升级后不会出现「选不到自己在用的分类」。手机上的表单用 `<select>` 而不是 `<input list>`：datalist 在 iOS Safari / 微信内置浏览器里大多不弹候选，看起来就像个改不动的输入框。

---

## 部署到 HA

### 先确认你的 HA 是哪种装法

| 装法 | 能装加载项吗 | 怎么装 |
|---|---|---|
| HA OS（官方镜像烧到盒子/虚拟机） | ✅ | 加载项仓库（本文主路径） |
| HA Supervised（Debian 上装 supervisor） | ✅ | 同上；离线时也可退回本地加载项目录，`/addons` 实际在 `/usr/share/hassio/addons` |
| HA Container（纯 docker，无 supervisor） | ❌ | 跳过本文，直接用最后的「纯 Docker 运行」 |

判断方法：左侧栏有「设置 → 加载项」就是前两种；没有就只有容器。

### 1. 添加加载项仓库（主路径）

仓库根目录有 `repository.yaml`，Supervisor 会把它当作「加载项仓库」；`Dockerfile` 的 Node 阶段在 HA 上现构建前端，
所以 **GitHub 上只放源码**（`frontend/dist` 不进 git）。以后改 `version` 并 `git push`，在 HA 里点一下就能升级。

1. 仓库已公开：<https://github.com/ZHOUYAN20092010/Guoqi>
2. HA → 设置 → 加载项 → 加载项商店 → 右上角 ⋮ → **仓库** → 填上面的 URL → 添加
   （在能打开 HA 的设备上点这个链接也行：[在 HA 里添加本仓库](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FZHOUYAN20092010%2FGuoqi)）
3. 回到商店，搜索或往下拉找到「**屯屯鼠**」→ 点进去 → **安装**
4. 第一次安装是 HA 上现场构建镜像：Node 阶段拉 `node:22-alpine`、`npm ci`（走 npmmirror）、`vite build`；
   Python 阶段拉 `python:3.13-slim` 并装两个依赖。树莓派上约 5–10 分钟，日志滚动是正常的
5. 启动。状态变绿、日志出现 `started ... "ha": true` 就成了

> 为什么 slug 改成了 `tuntunshu`：旧的本地加载项完整 ID 是 `local_expiry_keeper_v2`，仓库版是 `<仓库ID>_tuntunshu`。
> Supervisor 按完整 ID 分 `/data`，所以两个是独立加载项、可以并存——**先别卸载旧的**，数据搬完再清。

### 2. 从旧的本地版（仓鼠囤 / 保质期管家）搬数据

旧版的 `/data` 不会自动带到新版，用浏览器就能搬走大部分数据：

1. 旧加载项 → 设置 → **导出**，下载 `expiry-backup.json`（物品、商品档案、品牌、食材、标签、分组、选项、流水都在里面）
2. 新的「屯屯鼠」→ 设置 → **导入 JSON** → 覆盖导入
3. **图片不在 JSON 里**（导出只带 `/media/xxx.jpg` 路径）：
   - 能进文件的话，把旧数据目录 `media/` 里的图拷到新数据目录（路径见「5. 数据在哪、怎么搬家」）；
   - 不行就重新传这几张图。
4. 确认新版数据没问题后，卸载旧加载项，并删掉 `/addons/expiry_keeper_v2` 目录
5. 旧的别再留着一起跑：`ha_bridge` 写的是同一组传感器 ID（见「7. 踩过的坑 ③」）

### 3. 备选：本地加载项（加不了仓库时）

只在 HA 访问不了 GitHub 时用：

```bash
bash scripts/pack-addon.sh            # 生成 .build/addon（后端 + 前端源码 + Dockerfile，约 1MB）
```

HA 上仍然是 `Dockerfile` 现构建（前端在 Node 阶段构建），不用先在本机 `npm run build`。

把 `.build/addon` 的内容落到 HA 的 `/addons/<目录名>/`（`slug` 才是身份，这里的 slug 是 `tuntunshu`）：
Samba 装 **Samba share** 加载项后往 `\\<HA地址>\addons` 拷，或 SSH 用
`scp -r .build/addon/* user@<HA地址>:/addons/<目录名>/`。
然后 设置 → 加载项 → 加载项商店 → 右上角 ⋮ → **检查更新** → 底部「本地加载项」出现「屯屯鼠」→ 安装 → 启动。

### 4. 访问

加载项起来后有三种入口，用的是同一份前端和同一个库：

| 入口 | 地址 | 特点 |
|---|---|---|
| **HA 左侧栏**（推荐） | 侧栏里点「保质期」 | 直接嵌在 HA 里，不弹新窗口、不占额外域名 |
| 加载项页面按钮 | 加载项详情 → 打开 Web UI | 同上，走 ingress |
| 直连 | `http://<HA地址>:8100` / 反向代理域名 | 唯一能装 PWA、能正常调摄像头扫码的入口 |

**左侧栏那一项**是运行时开关，不在 `config.yaml` 里：加载项详情页有「在侧边栏显示」开关，
打开即可；命令行等价于

```bash
curl -X POST -H "Authorization: Bearer $SUPERVISOR_TOKEN" \
     -H 'Content-Type: application/json' -d '{"ingress_panel":true}' \
     http://supervisor/addons/<完整ID>/options
```

完整 ID 在 `ha store` 或加载项页面 URL 里看：仓库版是 `<仓库ID>_tuntunshu`，本地版是 `local_<slug>`。

> 注意：`config.yaml` 里写 `panel_icon` / `panel_title` 在 Supervisor 2026.11 上会被忽略
> （info 里连字段都不返回），只有上面的 `ingress_panel` 有效。所以侧栏用的是加载项的默认图标。

### 4.1 ingress 是怎么打通的（这几处必须同时成立）

HA 的 ingress 会把页面挂在 `/api/hassio_ingress/<token>/` 下，并且**把这个前缀原样转发**给加载项。
任何一处没处理就白屏或 502：

| 位置 | 做了什么 | 不做会怎样 |
|---|---|---|
| `vite.config.ts` | `base: './'`，资源变相对路径 | 去 HA 根找 `/assets/x.js` → 404 → 白屏 |
| `index.html` + `backend/app.py` | `<base href="/">`，后端按 `X-Ingress-Path` 请求头把它换成带前缀的 | `/item/3` 刷新时资源解析到 `/item/assets/` → 404 |
| `backend/app.py` `IngressRouter` | 路由匹配前剥掉前缀 | `/api/items` 匹配不到，掉进 SPA fallback 返回 HTML，前端当 JSON 解析报错 |
| `src/utils/base.ts` | API 请求、图片、二维码地址统一补前缀 | 请求打到 HA Core 上 404，页面「能打开但全是空的」 |
| `config.yaml` `ingress_port: 8100` | Supervisor 默认转发到 8099 | **502 Bad Gateway** |

`src/main.ts` 在 ingress 下不注册 Service Worker：ingress 的 scope 带临时 token，
容器一重启 token 就变，缓存的页面全部失效，还会和 HA 自己的缓存打架。
直连和独立域名照常注册 PWA。

**为什么不用 webui 只写一个按钮**：Supervisor 只要看到 `webui` 就把 `ingress_panel` 置 false，
侧栏不会出现入口。现在的配置把 `webui` 删掉了，直连地址依然可用，只是加载项页面不额外给按钮。

### 5. 数据在哪、怎么搬家

| 内容 | 加载项内路径 | 说明 |
|---|---|---|
| 数据库 | `/data/expiry.db` | `/data` 是 HA 的持久卷，升级镜像不丢 |
| 商品图片 | `/data/media/` | 图片字节不进数据库 |
| 自动备份 | `/data/backup/` | 每次导入前留 5 份快照 |

`/data` 按**完整加载项 ID** 分目录（HAOS 宿主：`/mnt/data/supervisor/addons/data/<完整ID>/`，
Samba 的 `addons` 共享或终端里一般对应 `/addons/data/<完整ID>/`）：

| 装法 | 完整 ID |
|---|---|
| 旧的本地版 | `local_expiry_keeper_v2` |
| 仓库版「屯屯鼠」 | `<仓库ID>_tuntunshu`（`ha store` 或加载项页面 URL 里看） |

从本地开发环境搬到 HA、或从旧本地版搬到仓库版：设置 → 导出（version 7 的 JSON，含食材字典）→ 新加载项里导入。
**JSON 只带图片路径、不带字节**，图片要另拷 `/data/media/`，否则商品显示成没图。

### 6. 升级

**仓库版（主路径）**：改 `config.yaml` 的 `version`（不改版本号 HA 不认新构建）→ `git push` →
HA 里 设置 → 加载项 → 加载项商店 → 右上角 ⋮ → **检查更新**（让 Supervisor 重新拉一遍仓库，和 `ha store reload` 等价）
→ 加载项页面出现「更新」→ 点更新，`/data` 保留。
**本地版**：`pack-addon.sh` → 覆盖 `/addons/<目录>` → 重启 Supervisor → 「检查更新」→ 更新（见「7. 踩过的坑 ②」）。
数据库结构变更由 `db.py` 的 `_MIGRATIONS` 在启动时自动补列，不需要手动 SQL。

### 7. 三个踩过的坑

**① `homeassistant_api` 少一个字母，传感器全 401**

加载项配置里这两个开关管的事完全不同：

| 配置项 | 给的是什么 | 少了会怎样 |
|---|---|---|
| `hassio_api: true` | `SUPERVISOR_TOKEN` 环境变量 | `ha_bridge` 认不出自己在加载项里，`"ha": false`，完全不推 |
| `homeassistant_api: true` | 允许经 supervisor 代理调 HA Core 的 `/api/states` | 日志里每个传感器一条 `HA rejected sensor.expiry_items: 401 Unauthorized`，页面正常但仪表盘永远是旧值 |

两个都要开。401 是代理层拒的，跟长期令牌无关，排查时别往令牌方向找。

**② 本地加载项改了文件，Supervisor 不会自己发现**

`ha store reload` 只重新拉 git 仓库，**不重扫 `/addons`**；文件拷进去后商店里依然看不见。
必须重启 Supervisor 服务才重新扫描：

```bash
ha supervisor restart      # 只重启 supervisor，HA 核心和其它加载项不受影响
```

然后改过 `version` 的会显示为可更新。所以本地开发的完整循环是：
覆盖文件 → 改 `version` → 重启 supervisor → 更新加载项。

**③ 同一个实体 id 只能有一个写入方**

`ha_bridge` 写的是固定的 `sensor.expiry_items / _soon / _expired / _next`。
如果旧版加载项（v1，写的是同一组 id）还在跑，两边各自推自己的数字，
仪表盘上的值会来回跳。**升级时一定要把旧版停掉**，并在它页面上把「启动时启动」关掉
（`boot: manual`），否则 HA 重启后它又自己起来抢。

### 纯 Docker 运行（没有 supervisor 的情况）

在仓库根目录构建即可（多阶段会把前端一起打进去，不需要先 `npm run build`）：

```bash
docker build -t tuntunshu:0.3.3 .
docker run -d --name tuntunshu --restart unless-stopped \
  -p 8100:8100 -v /srv/tuntunshu-data:/data tuntunshu:0.3.3
```

这种跑法拿不到 `SUPERVISOR_TOKEN`，HA 传感器推不上去，要在加载项配置里手动填 `ha_url`
（`http://<HA地址>:8123`）和长期访问令牌 `ha_token`。加载项方式不需要填。

### 装不上时先看这几处

| 现象 | 原因 |
|---|---|
| 商店里搜不到「屯屯鼠」 | 仓库 URL 没添加成功（看 Supervisor 日志）；或添加后没刷新商店（右上角 ⋮ → 检查更新） |
| 本地加载项列表里没有「屯屯鼠」 | 没点「检查更新」；或目录层级错了（`/addons/x/x/config.yaml` 多套了一层） |
| 构建很久，日志停在 npm | 第一次要拉两个镜像并 `npm ci` + `vite build`，属正常；网络慢只能等 |
| 构建失败卡在拉镜像 | HA 连不上 Docker Hub，`Dockerfile` 已换 DaoCloud；换源就改 `config.yaml` 的 `build.args.BUILD_FROM` / `BUILD_NODE` |
| 前端阶段 `npm ci` 失败 | `frontend/package-lock.json` 与 `package.json` 不同步，本机重新 `npm install` 后把 lock 提交 |
| 启动报端口占用 | 宿主 8100 被别的服务占了，改 `ports` 两边端口号 |
| 打开是白屏 | 走了 ingress；用 `:8100` 直连，或反代时不要加路径前缀 |
| 状态反复重启 | 看加载项日志最后几行，`/data` 权限或 SQLite 打不开居多 |

### 备选：在 Home 仪表盘里再放一个 iframe 视图

左侧栏入口已经能满足「在 HA 里直接打开」，这一节只在你还想在 `Home` 仪表盘
（`url_path: home-pad`）里再放一张卡片时用。`scripts/ha_expiry_view.json` 就是那份配置：
`panel` 单卡铺满，`custom:mod-card` 包一个 `type: iframe`，指向独立域名。

**前置条件：App 必须有一个 HTTPS 入口**。HA 公网是 https，浏览器不允许 https 页面里嵌 http 的
iframe（混合内容），所以要单独一条反代：

| 项 | 值 |
|---|---|
| 域名 | `guoqila.kooldns.cn`（任意子域名，证书用现有 `*.kooldns.cn`） |
| 上游 | `http://192.168.50.5:8100` |
| 路径 | 转发到 `/`，**不要加前缀** |
| `X-Frame-Options` | **不要加**。跨子域算不同源，`SAMEORIGIN` 会让 iframe 直接白屏 |
| 上传大小 | ≥ 20MB（传商品照片） |

**怎么放进去**：打开 Home 仪表盘 → 右上角「编辑仪表盘」→ 右上角 ⋮ →「原始配置编辑器」，
把 JSON 对象粘到 `views: [...]` 末尾（前一项补逗号），保存。URL 是 `/home-pad/expiry`。

两个入口并存不会冲突，只是重复。只想要侧栏的话，把 `views` 里 `path: expiry` 那一项删掉即可。

> iframe 里调摄像头在 iOS Safari / HA App 上大概率被拦，扫码要走直连地址；
> ingress 面板同理（HA App 的 WebView 对 `getUserMedia` 限制更严）。

### 手机 / 平板 / 桌面的排列差异

三档断点各自一套排法，不用手动切换：

| 视口宽度 | 侧栏 | 清单 | 底部导航 | 其他 |
|---|---|---|---|---|
| < 640（手机） | 抽屉，左上「全部分组」悬浮按钮 | 单列 | 420 宽悬浮胶囊，离底 12 | 筛选条 5 等分 |
| 640–1199（平板） | 抽屉 | **两列** | 480 宽悬浮胶囊，离底 12 | 筛选条按内容居中，不拉伸 |
| ≥ 1200（桌面） | 常驻侧栏 | 单列 | 无 | 统计页 KPI 一行四个 |

平板的 640–1199 这一档特意**不常驻侧栏**：iPad 竖屏只有 768 宽，侧栏一占就去掉四分之一，
能放的卡片还不如手机，所以用「抽屉 + 两列 + 底部导航」。

**顶部留白为什么是 `max(76px, ...)`**：抽屉按钮是 `fixed`，高 34、top 10，底边在 44。
内容区必须让开它。但 iOS 把页面嵌进 HA 的 iframe 时 `env(safe-area-inset-top)` 经常是 0，
只写 `calc(env + 50)` 会算成 60，标题离按钮只剩 16px，看起来像被压住（真机截图确认过）。
所以给一个 76 的下限，env 为 0 时也有 32 的间距，有刘海时再按安全区继续往下让。

**已知限制**：

- **iframe 里调摄像头在 iOS Safari / HA App 上大概率被拦**，扫码按钮点了可能没反应；
  手输条码、手动录入、出库、统计、照片上传都不受影响。真机要扫码还是用 App 原地址。
- ingress 方式不可行（前端是 `createWebHistory` + 绝对资源路径，挂在
  `/api/hassio_ingress/<token>/` 下会 404 白屏），所以这里走独立子域名。
- **只想要「数字概览」而不是嵌 App**：早先做过一版 `sections` 布局的传感器卡片视图
  （标题 + 2×2 数字格 + 最近到期 + 过期红条），数据源是 `sensor.expiry_*`，
  需要时用 `git log scripts/ha_expiry_view.json` 找回旧版。

---

## 移动端适配与本地预览

### 在电脑上怎么看手机效果

**方式一：DevTools 设备模拟（日常首选）**

1. Chrome 打开 `http://127.0.0.1:5173`
2. `F12` → 左上角「切换设备工具栏」（或 `Ctrl+Shift+M`）
3. 顶部选 `iPhone 14 Pro` / `Pixel 7`，勾上「Show device frame」看真实边框

好处：用的是 `localhost`，属于**安全上下文**，扫码功能可以直接调电脑摄像头，整条录入链路都能测。这是最快的验证方式，不用碰手机。

**方式二：真机同局域网**

`vite.config.ts` 里已配 `server.host: true`，dev server 监听 `0.0.0.0`，手机连同一个 Wi-Fi 直接开：

```bash
# 查本机局域网 IP
powershell -c "(Get-NetIPAddress -AddressFamily IPv4).IPAddress"   # 或 ipconfig
# 手机上访问 http://<那个IP>:5173
```

例如 `http://192.168.50.195:5173`。打不开的话按顺序查：Windows 防火墙是否放行 Node（首次启动会弹窗，选「允许专用网络」）→ 手机和电脑是否同一个网段 → 路由器是否开了 AP 隔离。

**⚠️ 真机上扫码用不了**：手机通过 `http://192.168.x.x` 访问时不是安全上下文，`getUserMedia` 会被浏览器直接拒绝；自签 https 证书也没用（证书不受信任时 Safari/Chrome 同样不放行摄像头）。要真机测扫码，只能带一个受信任的 https 域名（Cloudflare Tunnel、ngrok，或 mkcert 自签 + 手机装根证书）。日常测扫码用方式一就够。

### 交互上做过的取舍

- **首页卡片快捷出库**：卡片右下角的「吃掉 1 / 吃完」直接扣这一条批次，不跳编辑页；扣完弹 5 秒撤销条，撤销会把数量加回去并把流水删掉。和商品页的 +1/−1 不同——那个按商品先到期先出，可能扣到别的批次；这个点哪张卡就扣哪条，手工散装也能用。「吃掉」是唯一的一键动作，「扔掉」还是进编辑页改状态，避免误触。
- **未保存拦截**：录入 / 商品档案改到一半点返回、取消或刷新，会先弹「放弃未保存的修改？」。逻辑在 `composables/useUnsavedGuard.ts`：路由守卫 + `beforeunload` 双保险，快照用 JSON 比较。**加载完、保存成功、删除后必须调 `markClean()`**，否则保存完跳回列表也会被自己拦下来。只是打开编辑页、没改任何东西时不会弹。
- **底部导航五个入口**：清单 / 商品库 / 扫码 / 统计 / 设置。商品库原来只能从首页右上角或侧栏进，手机上要两步；现在一步可达，扫码仍放在正中间。
- **首页提醒胶囊**：有过期或临期时，标题下面出现「N 件已过期」「N 件快到期」，点一下直接切到对应筛选。数字取 `/api/stats`，拉失败整条不显示——首页主体是清单，不能因为提醒条挂了跟着报错。
- **搜索防抖 300ms**：原来只有回车 / 点按钮才搜，输完没反应像卡住；现在停顿即搜，回车和按钮仍然立即触发。
- **商品页加减库存不再整份回填**：`adjust()` 只重新拉库存和批次，不动表单。以前点 +1 会把正在改的名字、保质期一起冲成库里的旧值。
- **新建商品时整份清空表单**：`/sku/1 → /sku/new` 复用同一个组件实例，以前只清了品牌和图片，名称、标签、保质期会跟着带过去。
- **切筛选不闪白**：`loading` 只在首次加载时显示「加载中…」，之后切 tab / 搜索都保留旧列表、整体压暗到 55%（`.item-list.is-refreshing`）再原地换内容。半透明期间禁用点击，免得点到即将消失的卡片。
- **导入后重拉侧栏**：导入是整表替换，分组、标签、品牌、分类候选全换了一批。不重拉的话侧栏还挂着旧分组名和旧计数，点进去是空列表。`confirmImport()` 成功后统一调四个 fetch + `touchSkus()`。

### 适配现状

| 项 | 状态 |
|---|---|
| 断点 | 主断点 `min-width: 640px`，**其余样式都是移动优先**，即基础样式就是手机布局 |
| 侧栏 | <640px 是抽屉（左上角 ☰ 药丸 + 遮罩）；640–899 常驻但收窄（`--side-w: clamp(196px, 27vw, 240px)`）；≥900 常驻 260px |
| 底部导航 | <640 与 640–1199 都显示（宽 420 / 480 的悬浮胶囊，离底 12）；≥1200 隐藏，改用侧栏底部那组六格入口 |
| 侧栏滚动 | 分组/标签列表在 `.side-scroll` 里独立滚动，底部入口固定不动（`min-height: 0` 是关键） |
| 横屏 | PWA 不锁方向；`orientation: landscape and (max-height: 520px)` 下收紧标题与留白、隐藏说明文字、把底部弹层改成居中卡片 |
| 安全区 | `viewport-fit=cover` + 所有固定条都带 `env(safe-area-inset-bottom)` |
| 字号 | **全部 rem**，根字号 `html { font-size: 100% }` 跟随系统设置；表单值 1.0625rem（17px），辅助文字 0.78125–0.8125rem。手机窄屏把侧栏输入框提到 1rem，避开 iOS 聚焦缩放 |
| 触屏 | `-webkit-tap-highlight-color: transparent`、`touch-action: manipulation`、hover 只在 `(hover: hover)` 下生效 |
| PWA | `display: standalone` + `orientation: any`，可「添加到主屏幕」 |

### 视觉规范（iOS / Apple 风格）

整套视觉只有 `frontend/src/style.css` 一个来源，改配色或间距改那里的变量即可。

**层次**：页面底色 `--bg` → 卡片 `--surface` → 卡片内控件 `--fill`。不用描边区分，靠底色差 + `0.5px` 发丝分割线（`--separator`）。深色自动切到 `#000 / #1C1C1E / #2C2C2E`。

**字号**：全部用 `rem`，根字号写 `100%`（等于浏览器默认 16px），**不要在 `html` 上写死 px** —— 那样用户调系统字体大小就不生效了。大标题 2rem（≥640px 时 34px ≈ 2.125rem）/ 700 / 负字距；行标题 1–1.0625rem / 600；表单值 1.0625rem；辅助信息 0.8125rem；说明文字 0.78125rem。打印样式是唯一例外（用 `pt`，纸张有自己的尺寸体系）。

**圆角**：卡片 14px，控件 10–12px，胶囊/徽标 999px。

**颜色**：主色 `--accent` = 系统蓝 `#007AFF`（深色 `#0A84FF`）；语义色 `--green / --orange / --red`。小字用 `--*-text`（加深），大数字用 `--*-strong`（中间档），纯系统色只用于填充块和图标。

**现成组件**（直接用 class，别再手写一套）：

| 结构 | 用法 |
|---|---|
| 页头 | `.page-head` > `.title` + `.subtitle`（可选 `.page-head-left` + `.back`） |
| 分段控件 | `.segmented` > `.chip`，选中加 `.is-active` |
| 胶囊 chips | `.chips` > `.chip`（快速日期这种次要选项） |
| 标签 | `.tag-chip`（灰底）、`.tag-chip.is-on`（选中，强调色）、`.tag-chip-sm`（列表行里的小号）；可编辑的一组用 `.tag-picker` + `.tag-input` + `.tag-suggest` |
| 分组列表 | `.item-list` > `li` > `.card.item`，行尾 `.chev` |
| 表单 | `.form` > `.form-section`（`.form-section-title` + `.form-group`）> `.field` |
| 设置项 | `.form-group` > `.list-link`（`.list-icon.icon-blue|green|orange` + `.list-label` + `.chev`） |
| 底部固定条 | `.form-bar`（毛玻璃贴底）/ `.tabbar`（实底悬浮胶囊）+ `.tabbar-scrim`（浮岛下那 12px 缝的底色渐隐），都带安全区 |

**一个容易踩的坑**：`.segmented .chip.is-active` 必须显式写 `color: var(--text)`。因为 `.chip.is-active`（蓝底白字，给胶囊用的）定义在后面，不覆盖的话浅色模式下就是白底白字，整段文字看不见。

### 写新组件时要守的几条

1. **别写固定 px 宽度**，用 `max-width` + `%`/`flex`；主内容列在 ≥640px 时被侧栏挤窄。改侧栏宽度只动 `--side-w`，底部操作条和悬浮按钮都读它。
2. **输入框字号不低于 16px**（移动端）。低于 16px iOS 一聚焦就放大整页，且不会自动缩回。
3. **hover 效果包进 `@media (hover: hover) and (pointer: fine)`**。否则触屏点完会保持高亮，看起来像"卡住了"。
4. **一行放不下的文字用 `flex-wrap: wrap`**，别让 flex 把中文压到逐字换行（见 `已知坑`）。
5. **触控目标 ≥ 40px**。图标可以小，但要用伪元素把热区撑开，参考 `.side-op::after`；横向相邻的按钮不要互相扩，会吃掉点击。
6. **固定定位的条**（底栏、悬浮按钮）带 `env(safe-area-inset-bottom)`，否则 iPhone 会被小白条压住。

### 还没做的

- **物品级标签**：标签挂在商品档案上，首页条目显示的是「它关联的那个商品」的标签；手工散装录入（`sku_id = 0`）没有标签。真要给单件物品单独打标签，得加 `item_tags` 表和录入页的标签选择。
- **打印只做了 A4 3 列**：50×30mm 这类标签机纸、以及整页起始位置的偏移还没做成可选项。要支持就在 `@media print` 里换一套 `@page` 和网格。
- **设置页缺「载入示例数据 / 清空数据」**：现在清空只能导入一份空备份。
- **HA 传感器没有分组/标签维度**：只有总数、临期、过期、最近到期。要按冷藏室/冷冻层分开推送，得在 `ha_bridge.py` 里按 group 再算一轮。
- **到期提醒不指定钟点**：每天第一次检查（启动后约 10 秒，或之后每 10 分钟轮询）时就发，想固定在早上 8 点提醒得再加时间判定。

---

## 已知坑

| 现象 | 原因 / 处理 |
|---|---|
| 构建卡在拉镜像 | 这台 HA 连不上 Docker Hub，`Dockerfile` 已换 DaoCloud 源 |
| 日期差一天 | 别用 `toISOString()`，统一 `date.today()` |
| `database is locked` | 已用全局锁串行化；自己加新连接时也要走 `db.connect()` |
| 扫码没反应 | 页面在 iframe 里摄像头被拒，必须用独立端口/子域名访问 |
| 加载项不进侧边栏 | `ingress_panel` 默认 false，但这套设计本来就不靠 ingress |
| 老库启动报 `no such column: group_id` | 建索引语句不能和建表放一起：`SCHEMA` 先跑（老表不会新增列），再 `_MIGRATIONS` 补列，最后才建依赖新列的索引（见 `_POST_MIGRATION_SQL`） |
| 改表结构后报错 | 加列会自动迁移；改类型、删列仍需手动删 `backend/data/expiry.db` |
| 侧栏点分组「没反应」 | 分组只作用于清单页。侧栏常驻在所有非表单页，所以 `pick()` 必须先判断 `route.path !== '/'` 再 `router.push('/')`，否则数据换了页面不动。新增全局导航项时留意这一点 |
| 中文被逐字拆行（「乳制/品」「2026-11-/27」） | flex 容器没写 `flex-wrap` 时，子项会被压到最小内容宽度，文字只好一个字一行。给容器 `flex-wrap: wrap`、给子项 `white-space: nowrap`，见 `.item-meta` |
| 手机上输入框一聚焦就整页放大 | 输入框字号 < 16px 触发 iOS Safari 自动缩放。窄屏统一提到 16px，桌面保持原字号 |
| 新建商品后详情页没有二维码 / 库存是空的 | `/sku/new` 和 `/sku/:id` 共用同一个组件实例，`router.replace` 不会重跑 `onMounted`。要用 `watch(skuId, ..., { immediate: true })` 监听参数变化再去 `load()` |
| 深色模式下二维码看不见 | SVG 二维码是黑色模块 + 透明底，铺在深色卡片上就没了。`.qr-img` 必须给 `background: #fff` 和一点内边距（兼作静区） |
| 库存显示成 `2.0 件` | 后端 `qty` 是 REAL，JSON 里就是浮点。前端一律过 `fmtQty()`（整数不带小数点），别直接插值 |
| 在商品库页点侧栏「全部」，分组高亮了但页面没变 | 分组只管清单、标签只管商品库。侧栏两段的高亮都带 `route.path` 判断，只有当前页面对应的那段会亮；新增导航项时别只判断状态不看路径 |
| 商品列表里标签把一行挤成两行，右侧徽章歪掉 | 标签塞进 `.item-meta` 会和商品条码、位置抢宽度。标签单独一行 `.item-tags`，`.item-meta` 只管码和位置 |
| 多选模式下点一行就跳进详情页了 | 行本身是 `RouterLink`，它在冒泡阶段先判断 `defaultPrevented` 再导航。`@click` 里 `preventDefault()` 已经太晚，必须写 `@click.capture`，在捕获阶段拦下来 |
| 多选模式下点标签，选中状态闪一下就没了 | 行上的捕获处理器和标签自己的点击处理器各 toggle 了一次。捕获里要放行 `.tag-chip`（`closest('.tag-chip')`），让它自己处理 |
| 分组/标签多了以后，侧栏底部的「新建」跑出屏幕 | `.app-side` 整体滚动时，`margin-top: auto` 失效。把两段包进 `.side-scroll`（`flex: 1; min-height: 0; overflow-y: auto`），底部那组入口自然固定 |
| 导入旧备份后商品档案全没了 | 旧备份只有 `items`，如果照「全量替换」执行就会清空 `skus`/`tags`。导入前判断 payload 里有没有 `skus`/`tags` 键，没有就保留商品库（返回 `catalog: "kept"`） |
| 改了根字号，界面只有一部分变大 | 字号必须走 `rem`，且 `html` 上不能写死 px。圆角、间距仍用 px——那是版式，不该跟字号一起膨胀 |
| `PATCH /api/skus/{id}` 把标签清空了 | 更新逻辑里 `tags` 是「传了才动、整份替换」。改别的字段时不要顺手带 `tags: []`；只提交改动字段最安全 |
| 删标签后商品上的标签还在 | 前端 `store.tags` 是缓存。删/改名后要 `fetchTags()`，并 `store.touchSkus()` 让商品库页重载（`skuRevision` 就是干这个的） |
| 侧栏底部导航被挤出视口 | 侧栏两段内容变长后，纵向排列的四个入口会掉到屏幕外。`.side-links` 在 ≥900px 改成横排一行图标 |
| 统计页的出库趋势是空的，但明明用掉过东西 | 流水表是这次新加的，**加之前**的出库没有留痕（`items` 里只剩 0，扣掉的量早被覆盖了）。只能从现在开始记，导入带 `logs` 的备份可以带回来 |
| 出库笔数比实际点按次数多 | 一次出库跨多个批次（先到期先出）时按批次各记一笔，这样分布才能算到各自的到期日上。要看「点了多少次」得另存一个操作日志 |
| 商品图在列表里是破图 | 图片由后端 `/media` 托管，开发时 vite 必须把 `/media` 一起代理到 8100。只代理 `/api` 的话 `<img src="/media/x.jpg">` 会落到 vite 上 404 |
| 选完图页面像卡住 / 上传 500 | 先 `input.value = ''` 再读 `File`，Chromium 会让底层文件引用失效（`ERR_BLOB_REFERENCED_FILE_UNAVAILABLE`）。必须先把字节读进内存（`await file.arrayBuffer()`）再清空 input |
| iPhone 拍的 HEIC 传不上去 | 浏览器 `createImageBitmap` 解不了 HEIC，代码会提示换格式。相机设置里改成「兼容性最佳」，或直接截图 |
| 单位下拉里冒出一个「XX（旧值）」 | 老数据的单位不在清单里（比如「公斤」），`select` 会额外渲染这一项兜住，别手动删——删了就等于悄悄改数据 |
| 底部悬浮导航里能看见卡片的字 | `.tabbar` 是**实底**（`var(--surface)` + 阴影），不是毛玻璃。半透明那版在部分内嵌 webview / 无 `backdrop-filter` 的环境里不模糊，后面的卡片标题会直接透出来；浮岛下面那 12px 的缝另用 `.tabbar-scrim` 渐变垫掉 |
| 点标签筛选后品牌筛选没了 | 故意的：两者都筛商品库，同时生效等于求交集，通常直接空列表。URL 上永远只有 `?tag=` 或 `?brand=` 之一 |
| 食材列表里「主食、蔬菜、水果」排在最前面，和预期顺序不一样 | SQLite 的 `ORDER BY name` 是按 UTF-8 字节比，中文顺序没有意义。`repository.list_ingredients` 只按 `sort` 取，分组顺序在 `service.list_ingredients` 里用 `INGREDIENT_KINDS` 重排 |
| 食材名存不进去，400 提示「只能用中文、字母、数字」 | 名字里带了空格、括号、标点（「鸡蛋（散装）」）。食材要拿去做菜谱配料的精确匹配，这些字符会让对不上。改成 `鸡蛋`，括号里的内容放商品名 |
| 重建前端后页面白屏、资源 404 | 后端 `_setup_static` 把 `index.html` 读进内存（只读一次），新构建的 JS 哈希变了但页面还指向旧的。**重跑 `npm run build` 后必须重启后端进程** |
| 新写的弹层在桌面端变成两列、文字竖着折行 | 类名撞了：`.sheet` 是打印页的标签网格（`display:grid; grid-template-columns:repeat(2,1fr)`），后加的样式只覆盖了部分属性，`display/grid-template-columns` 还在。弹层统一用 `create-` 前缀，别复用 `.sheet` |

---

## 编码约定

- **控制器不写业务**：`routes.py` 里出现业务判断就是放错了，挪去 `service.py`
- **业务层不碰 HTTP**：`service.py` 不 import `aiohttp`，方便以后补单测
- **仓储层不抛业务错**：只回数据，404 由 service 决定
- **所有写入过 `_clean()`**：不信任客户端，边界校验只有一处
- **时间只用 `service.today_str()` / `now_str()`**
- **密钥只进环境变量**：`.env` 已在 `.gitignore` 里，别写进代码或 README
