<!--
  清单页（首页）。
  职责：筛选 tab、搜索框、条目列表；数据来自 stores/items.ts，这里只负责展示与触发动作。

  【加一种筛选】tabs 数组加一项，同时后端 repository.list_items 加对应分支。
  【加卡片操作】卡片整块是 RouterLink，跳到 /item/:id 编辑页；要加"一键吃掉"这类
              快捷按钮的话，放在 RouterLink 外面（嵌套 a 里不能放 button）。
  【录入入口】右下角悬浮 + 弹「录入什么」选择层：商品录入（入库一件，跳 /item/new）
              或 食材录入（往字典加分类词，跳 /ingredients?new=1）。见 components/CreateSheet.vue。
  【卡片长什么样】缩略图（借关联商品的主图，没有就首字占位）+ 名称/元信息/标签/到期徽章，
                下面一条到期进度条，起点取生产日期，没填就用入库日。见 components/ExpireBar.vue。
  【改剩余天数文案】dueText() / dueClass() 两个函数。
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useRouter } from 'vue-router'

import { api } from '@/api/client'
import { assetUrl } from '@/utils/base'
import { useItemsStore } from '@/stores/items'
import type { FilterKey, Item, Stats } from '@/types'

import ExpireBar from '@/components/ExpireBar.vue'
import CreateSheet from '@/components/CreateSheet.vue'

const store = useItemsStore()
const router = useRouter()
const { items, filter, keyword, loading, error, itemsReady } = storeToRefs(store)

/** 顶部提醒条的数字。拉失败就整条不显示，不能让首页跟着报错 */
const stats = ref<Stats | null>(null)

const tabs: { key: FilterKey; label: string }[] = [
  { key: 'active', label: '在库' },
  { key: 'soon', label: '临期' },
  { key: 'expired', label: '过期' },
  { key: 'used', label: '吃掉' },
  { key: 'tossed', label: '扔掉' },
]

onMounted(() => {
  void store.fetchItems()
  // 侧栏计数会因新增/删除分组变化，进列表页时对齐一次
  void store.fetchGroups()
  // 卡片上的标签是从商品档案带出来的，点它要跳商品库，得先有标签表能换到 id
  void store.fetchTags()
  // 食材段在侧栏，卡片上也要显示食材名（后端 join 的），先拉一份
  void store.fetchIngredients()
  void loadStats()
})

async function loadStats() {
  try {
    stats.value = await api.get<Stats>('/api/stats')
  } catch {
    // 首页的主体是清单，提醒条只是加分项，静默失败
    stats.value = null
  }
}

/**
 * 搜索框防抖。
 *
 * 原来只有按回车 / 点按钮才搜，输完半天没反应像卡住了；
 * 每敲一个字就请求又太费。300ms 是「打字停顿」和「响应快」之间的折中。
 */
let searchTimer: number | null = null

function runSearch() {
  if (searchTimer !== null) {
    window.clearTimeout(searchTimer)
    searchTimer = null
  }
  void store.fetchItems()
}

watch(keyword, () => {
  if (searchTimer !== null) window.clearTimeout(searchTimer)
  searchTimer = window.setTimeout(runSearch, 300)
})

onBeforeUnmount(() => {
  if (searchTimer !== null) window.clearTimeout(searchTimer)
  stopOutTimer()
  if (errorTimer !== null) window.clearTimeout(errorTimer)
  if (noticeTimer !== null) window.clearTimeout(noticeTimer)
})

// ---------------------------------------------------------------------------
// 快捷出库
// ---------------------------------------------------------------------------
//
// 卡片上直接扣 1，不打开编辑页。扣的是**这张卡对应的批次**，
// 不是按商品先到期先出——用户点的是哪一条，哪一条就该变。
// 取消统一走 5 秒撤销条：扣错了不用重新录一遍。

const lastOut = ref<{ logId: number; text: string; left: number } | null>(null)
const outBusy = ref(0)
const actionError = ref('')

/** 录入选择层。+ 不再是直链，先在这里分「商品 / 食材」 */
const chooser = ref(false)
let outTimer: number | null = null
let errorTimer: number | null = null

function stopOutTimer() {
  if (outTimer !== null) {
    window.clearInterval(outTimer)
    outTimer = null
  }
}

function showActionError(text: string) {
  actionError.value = text
  if (errorTimer !== null) window.clearTimeout(errorTimer)
  errorTimer = window.setTimeout(() => {
    actionError.value = ''
    errorTimer = null
  }, 3000)
}

async function quickOut(item: Item) {
  if (outBusy.value) return
  outBusy.value = item.id
  try {
    const res = await api.post<{ item: Item; log_id: number }>(
      `/api/items/${item.id}/out`,
      { qty: 1, reason: 'used' },
    )
    // 连点两次时上一笔就放弃撤销：只给最近一次后悔的机会，逻辑简单也不会撤销错
    stopOutTimer()
    lastOut.value = {
      logId: res.log_id,
      text: `已吃掉 1 ${item.unit || '件'}「${item.name}」`,
      left: 5,
    }
    outTimer = window.setInterval(() => {
      if (!lastOut.value) return
      lastOut.value.left -= 1
      if (lastOut.value.left <= 0) {
        stopOutTimer()
        lastOut.value = null
      }
    }, 1000)

    await store.fetchItems()
    void loadStats()
  } catch (e) {
    showActionError(e instanceof Error ? e.message : '出库失败')
  } finally {
    outBusy.value = 0
  }
}

async function undoQuickOut() {
  const pending = lastOut.value
  if (!pending) return
  // 先收起撤销条再发请求：连点两下不会撤两次，第二下拿不到 pending
  lastOut.value = null
  stopOutTimer()
  try {
    await api.post(`/api/logs/${pending.logId}/undo`)
    await store.fetchItems()
    void loadStats()
  } catch (e) {
    showActionError(e instanceof Error ? e.message : '撤销失败')
  }
}

/**
 * 标签是挂在商品档案上的，所以点卡片标签只能跳去商品库。
 * 手工散装录入（sku_id = 0）没有标签，这里不会渲染。
 */
function openTag(name: string) {
  const tag = store.tags.find((t) => t.name === name)
  if (tag) void router.push({ path: '/skus', query: { tag: String(tag.id) } })
}

/**
 * 点卡片上的食材 → 就地按这个食材筛清单。
 * 食材是在批次上的，不用跳商品库，也不用解析 URL：写进 store 再重拉即可。
 */
function openIngredient(name: string) {
  const found = store.ingredients.find((item) => item.name === name)
  if (found) void store.setIngredient(found.id)
  else void store.setIngredient('none')
}

function daysLeft(expireOn: string): number | null {
  if (!expireOn) return null
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const target = new Date(`${expireOn}T00:00:00`)
  return Math.round((target.getTime() - today.getTime()) / 86_400_000)
}

function dueText(item: Item): string {
  const days = daysLeft(item.expire_on)
  if (days === null) return '未标日期'
  if (days < 0) return `已过期 ${-days} 天`
  if (days === 0) return '今天到期'
  return `还剩 ${days} 天`
}

function dueClass(item: Item): string {
  const days = daysLeft(item.expire_on)
  if (days === null) return 'badge'
  if (days < 0) return 'badge badge-danger'
  if (days <= 3) return 'badge badge-warn'
  return 'badge'
}
// ---------------------------------------------------------------------------
// 按商品聚合：同档案 / 同名的批次在首页合成一张卡
// ---------------------------------------------------------------------------
//
// 库里一条 item 就是一个购买批次，但首页要回答的是「这件商品还剩多少、
// 什么时候坏」——批次明细进编辑页看。聚合规则：sku 相同（散装退回按名称）
// 合成一行，数量求和；进度条只画**最先到期**的那批（后端本就按到期日升序，
// 代表批次取组内最早到期，排序也跟着它走）。
// 吃掉 / 扔掉两个 tab 是消耗记录，一条就是一次事件，不聚合。

interface ListRow {
  key: string // 聚合键：多选按行选，删除时整组一起删
  ids: number[] // 这一行覆盖的所有批次 id
  rep: Item // 代表批次：在库视图 = 最先到期那批；历史视图 = 本身
  qty: number // 聚合数量
  batchCount: number // 批次数（>1 时卡片上加「N 批」小标）
}

const MERGED_FILTERS = new Set<string>(['active', 'soon', 'expired'])

const listRows = computed<ListRow[]>(() => {
  if (!MERGED_FILTERS.has(filter.value)) {
    return items.value.map((it) => ({
      key: `i${it.id}`,
      ids: [it.id],
      rep: it,
      qty: it.qty,
      batchCount: 1,
    }))
  }
  const groups = new Map<string, Item[]>()
  for (const it of items.value) {
    const key = it.sku_id > 0 ? `s${it.sku_id}` : `n${it.name}`
    const bucket = groups.get(key)
    if (bucket) bucket.push(it)
    else groups.set(key, [it])
  }
  const rows: ListRow[] = []
  for (const [key, list] of groups) {
    const dated = list.filter((i) => i.expire_on)
    // 代表 = 最先到期的那批；整组都没填日期就用第一条
    const rep = dated.length
      ? dated.reduce((a, b) => (b.expire_on! < a.expire_on! ? b : a))
      : list[0]
    rows.push({
      key,
      ids: list.map((i) => i.id),
      rep,
      qty: list.reduce((sum, i) => sum + (Number(i.qty) || 0), 0),
      batchCount: list.length,
    })
  }
  return rows
})

// ---------------------------------------------------------------------------
// 多选批量删除
// ---------------------------------------------------------------------------
//
// 清一堆临期 / 过期的东西，一条条点进编辑页再删太折磨。进多选态后卡片点击
// 变成「选中/取消」，底部浮条做全选和批量删。删除走每条一次的回收站接口，
// 删错了能在回收站找回，不另外做批量撤销。
// 聚合后一行 = 一件商品的所有批次：多选按行选，删除时整组一起删。

const selectMode = ref(false)
const selectedIds = ref<Set<string>>(new Set())
const deleting = ref(false)

function toggleSel(key: string) {
  // 每次换一个新 Set：Set 的内部变更能被 Vue 追踪，但整体替换最省心
  const next = new Set(selectedIds.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  selectedIds.value = next
}

function enterSelect() {
  selectMode.value = true
  selectedIds.value = new Set()
}

function exitSelect() {
  selectMode.value = false
  selectedIds.value = new Set()
}

const isAllSelected = computed(
  () =>
    listRows.value.length > 0 &&
    listRows.value.every((r) => selectedIds.value.has(r.key)),
)

function toggleAll() {
  selectedIds.value = isAllSelected.value
    ? new Set()
    : new Set(listRows.value.map((r) => r.key))
}

/** 批量删除成功的短提示：和错误条同一个位置，3 秒淡出 */
const notice = ref('')
let noticeTimer: number | null = null

function flashNotice(text: string) {
  notice.value = text
  if (noticeTimer !== null) window.clearTimeout(noticeTimer)
  noticeTimer = window.setTimeout(() => {
    notice.value = ''
    noticeTimer = null
  }, 3000)
}

async function deleteSelected() {
  const rows = listRows.value.filter((r) => selectedIds.value.has(r.key))
  const ids = rows.flatMap((r) => r.ids)
  if (!rows.length || deleting.value) return
  // 批量动作影响一大片，先确认；删除是进回收站的，反悔还有退路
  const label = rows.length === ids.length ? `${rows.length} 条` : `${rows.length} 项（共 ${ids.length} 批）`
  if (!window.confirm(`把选中的 ${label}删到回收站？`)) return
  deleting.value = true
  try {
    const results = await Promise.allSettled(
      ids.map((id) => api.del<{ deleted: boolean }>(`/api/items/${id}`)),
    )
    const ok = results.filter((r) => r.status === 'fulfilled').length
    exitSelect()
    await Promise.all([store.fetchItems(), loadStats()])
    if (ok === ids.length) {
      flashNotice(`已删 ${ok} 条，误删的到回收站找回`)
    } else {
      showActionError(`有 ${ids.length - ok} 条没删掉，稍后再试`)
    }
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <section>
    <header class="page-head">
      <div>
        <h1 class="title">
          {{
            store.activeIngredientLabel
              ? `食材 · ${store.activeIngredientLabel}`
              : store.activeGroupName || '保质期'
          }}
        </h1>
        <p class="subtitle">
          {{
            store.activeIngredientLabel && store.activeGroupName
              ? `${store.activeGroupName} · 共 ${listRows.length} 件`
              : `共 ${listRows.length} 件`
          }}
        </p>
      </div>
      <div class="head-actions">
        <button class="head-link" type="button" @click="selectMode ? exitSelect() : enterSelect()">
          {{ selectMode ? '取消' : '多选' }}
        </button>
        <RouterLink class="head-link" to="/skus">商品库</RouterLink>
      </div>
    </header>

    <!-- 过期 / 临期提醒：只在真有东西时出现，点一下直接切到对应筛选 -->
    <div
      v-if="stats && ((stats.expired && filter !== 'expired') || (stats.soon && filter !== 'soon'))"
      class="alert-strip"
    >
      <button
        v-if="stats.expired && filter !== 'expired'"
        class="alert-chip alert-chip-danger"
        type="button"
        @click="store.setFilter('expired')"
      >
        <strong>{{ stats.expired }}</strong> 件已过期
      </button>
      <button
        v-if="stats.soon && filter !== 'soon'"
        class="alert-chip alert-chip-warn"
        type="button"
        @click="store.setFilter('soon')"
      >
        <strong>{{ stats.soon }}</strong> 件快到期
      </button>
    </div>

    <div class="search">
      <label class="search-field">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="11" cy="11" r="7" />
          <path d="M16.5 16.5 21 21" />
        </svg>
        <input
          v-model="keyword"
          type="search"
          placeholder="搜索"
          aria-label="搜索名称、条码或位置"
          @keyup.enter="runSearch"
        />
      </label>
      <button class="btn btn-ghost" type="button" @click="runSearch">搜索</button>
    </div>

    <div class="segmented" role="tablist" aria-label="筛选">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        type="button"
        class="chip"
        role="tab"
        :aria-selected="filter === tab.key"
        :class="{ 'is-active': filter === tab.key }"
        @click="store.setFilter(tab.key)"
      >
        {{ tab.label }}
      </button>
    </div>

    <p v-if="loading && !itemsReady" class="state">加载中…</p>
    <p v-else-if="error" class="state state-error">{{ error }}</p>
    <div v-else-if="items.length === 0" class="empty">
      <div class="empty-icon">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M6 8h12l-1 12H7L6 8Z" />
          <path d="M9 8V6a3 3 0 0 1 6 0v2" />
        </svg>
      </div>
      <p class="empty-title">
        {{
          store.activeIngredientKindName
            ? '这一类食材没有在库的东西'
            : store.activeIngredientName
              ? '这个食材没有在库的东西'
              : store.activeGroupName
                ? '这个分组还是空的'
                : '这里还没有东西'
        }}
      </p>
      <p class="empty-hint">
        点右下角的 <strong>+</strong> 选「商品录入」，或者
        <RouterLink class="link" to="/scan">扫码</RouterLink> 试试
      </p>
    </div>

    <ul v-else class="item-list" :class="{ 'is-refreshing': loading }">
      <!-- row = 聚合后的一件商品；批次明细不在卡片上，进编辑页看 -->
      <li v-for="row in listRows" :key="row.key">
        <!-- 多选态换成 div：RouterLink 的内部导航先于外层 click 执行，
             靠 preventDefault 拦不住，干脆不渲染链接 -->
        <component
          :is="selectMode ? 'div' : 'RouterLink'"
          :to="selectMode ? undefined : `/item/${row.rep.id}`"
          class="card item item-card"
          :class="{ 'is-picking': selectMode }"
          @click="selectMode ? toggleSel(row.key) : undefined"
        >
          <div class="row-top">
            <!-- 主图借关联商品的；手工散装条目没有商品档案，用首字占位，行高一致 -->
            <img
              v-if="row.rep.image"
              class="item-thumb item-thumb-lg"
              :src="assetUrl(row.rep.image)"
              :alt="`${row.rep.name} 的图片`"
              loading="lazy"
            />
            <span v-else class="item-thumb item-thumb-lg item-thumb-empty" aria-hidden="true">
              {{ row.rep.name.slice(0, 1) }}
            </span>

            <div class="item-main">
              <p class="item-name">
                {{ row.rep.name }}
                <!-- 多批时标一下，提示批次明细在编辑页里 -->
                <span v-if="row.batchCount > 1" class="row-batches">{{ row.batchCount }} 批</span>
              </p>
              <p class="item-meta">
                <span v-if="row.rep.category">{{ row.rep.category }}</span>
                <span v-if="row.rep.group_name">{{ row.rep.group_name }}</span>
                <span v-if="row.rep.location">{{ row.rep.location }}</span>
                <span v-if="row.qty">{{ row.qty }} {{ row.rep.unit }}</span>
                <!-- 到期日显示最先到期那批的；吃掉 / 扔掉的条目不显示 -->
                <span v-if="row.rep.expire_on && row.rep.status === 'active'">{{ row.rep.expire_on }}</span>
              </p>
              <p v-if="!selectMode && (row.rep.ingredient || row.rep.tags.length)" class="item-tags">
                <!-- 食材是链接到「食记」的那层归类，点一下就筛出同食材的东西 -->
                <span
                  v-if="row.rep.ingredient"
                  class="tag-chip tag-chip-sm tag-chip-ing"
                  role="button"
                  tabindex="0"
                  :title="`只看食材「${row.rep.ingredient}」`"
                  @click.prevent.stop="openIngredient(row.rep.ingredient)"
                  @keydown.enter.prevent.stop="openIngredient(row.rep.ingredient)"
                >
                  食材 {{ row.rep.ingredient }}
                </span>
                <span
                  v-for="t in row.rep.tags"
                  :key="t"
                  class="tag-chip tag-chip-sm"
                  role="button"
                  tabindex="0"
                  :title="`在商品库里只看「${t}」`"
                  @click.prevent.stop="openTag(t)"
                  @keydown.enter.prevent.stop="openTag(t)"
                >
                  {{ t }}
                </span>
              </p>
              <p class="item-badges">
                <!-- 只有还在库的才谈得上保质期；已出库的标一下归属就够 -->
                <span v-if="row.rep.status === 'active'" :class="dueClass(row.rep)">
                  {{ dueText(row.rep) }}
                </span>
                <span v-else class="badge">{{ row.rep.status === 'used' ? '已吃掉' : '已扔掉' }}</span>
                <button
                  v-if="row.rep.status === 'active' && row.qty > 0 && !selectMode"
                  class="quick-out"
                  type="button"
                  :disabled="outBusy === row.rep.id"
                  :aria-label="`吃掉 1 ${row.rep.unit || '件'} ${row.rep.name}`"
                  @click.prevent.stop="quickOut(row.rep)"
                >
                  {{ outBusy === row.rep.id ? '…' : row.qty > 1 ? '吃掉 1' : '吃完' }}
                </button>
              </p>
            </div>

            <!-- 多选态右侧换成勾选圈，平时还是进编辑页的箭头 -->
            <span
              v-if="selectMode"
              class="pick-dot"
              :class="{ 'is-on': selectedIds.has(row.key) }"
              aria-hidden="true"
            >
              <svg viewBox="0 0 24 24"><path d="M5 12l5 5 9-11" /></svg>
            </span>
            <span v-else class="chev" aria-hidden="true" />
          </div>

          <!-- 进度条只画最先到期那批（row.rep）；起点依次取生产日期 → 添加日期 → 入库日。
               已吃掉 / 已扔掉的批次不再画：那条保质期已经结束了 -->
          <ExpireBar
            v-if="row.rep.status === 'active'"
            :start="row.rep.produced_on || row.rep.added_on || row.rep.created_at.slice(0, 10)"
            :expire="row.rep.expire_on"
          />
        </component>
      </li>
    </ul>

    <!-- 多选操作条：全选 / 已选数 / 批量删除，位置对齐撤销条（底栏上方） -->
    <div v-if="selectMode" class="pick-bar" role="toolbar" aria-label="批量操作">
      <button class="btn btn-ghost" type="button" @click="toggleAll">
        {{ isAllSelected ? '全不选' : '全选' }}
      </button>
      <span class="pick-count">已选 {{ selectedIds.size }} 件</span>
      <button
        class="btn btn-danger"
        type="button"
        :disabled="!selectedIds.size || deleting"
        @click="deleteSelected"
      >
        {{ deleting ? '删除中…' : '删除' }}
      </button>
    </div>

    <!-- 快捷出库的撤销条：压在底部导航上方，5 秒后自己消失 -->
    <div v-if="!selectMode && lastOut" class="undo-bar undo-bar-quick" role="status" aria-live="polite">
      <span class="undo-text">{{ lastOut.text }}</span>
      <button class="undo-btn" type="button" @click="undoQuickOut">
        撤销（{{ lastOut.left }}）
      </button>
    </div>
    <div v-else-if="!selectMode && actionError" class="undo-bar undo-bar-quick undo-bar-error" role="status">
      <span class="undo-text">{{ actionError }}</span>
    </div>
    <div v-else-if="notice" class="undo-bar undo-bar-quick" role="status" aria-live="polite">
      <span class="undo-text">{{ notice }}</span>
    </div>

    <button
      v-if="!selectMode && !lastOut && !actionError"
      class="fab"
      type="button"
      aria-label="录入"
      aria-haspopup="dialog"
      @click="chooser = true"
    >
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>
    </button>

    <CreateSheet v-if="chooser" @close="chooser = false" />
  </section>
</template>
