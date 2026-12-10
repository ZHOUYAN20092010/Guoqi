<!--
  商品库：手动填写的商品档案列表。

  一个商品档案 = 一份可复用的资料（名称、单位、分类、位置、保质期天数）+ 一个商品码。
  扫码页靠这个码找到档案，再 +1 / -1 加减库存。

  【数据来源】GET /api/skus，后端已经把在库数量、批次数、最近到期日、最近一批的起点、标签算好带出来，
             这里不做二次请求，也不在前端重算库存——口径只留一份。
             卡片上的进度条用 next_start_on → next_expire_on（最早到期那批），
             起点是生产日期，没填退回该批入库日（见 components/ExpireBar.vue）。

  【标签筛选】URL 的 ?tag= 是真源（刷新、分享链接都能还原），
             store.activeTag 只是它的镜像，给侧栏高亮用。
             侧栏点标签 → 改 URL → 这里的 watch 拉数据。

  【批量打标签】「选择」进入多选，行本身仍是 RouterLink，
             靠 click 里 preventDefault 同时完成「拦住跳转 + 切换选中」。
             不要把行换成 div：那样普通模式还得再写一份卡片模板。

  和分组别搞混：分组筛的是首页清单，标签筛的是这里，两者互不影响。
-->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'

import { api } from '@/api/client'
import { assetUrl } from '@/utils/base'
import { daysLeft } from '@/data/options'
import { useItemsStore } from '@/stores/items'
import type { BulkTagResult, Sku, Tag } from '@/types'

import ExpireBar from '@/components/ExpireBar.vue'

const route = useRoute()
const router = useRouter()
const store = useItemsStore()
const { activeTagName, activeBrandName } = storeToRefs(store)

const list = ref<Sku[]>([])
const keyword = ref('')
const loading = ref(true)
/** 首次加载完成。之后切筛选只做原地刷新，不再整块显示「加载中…」 */
const loaded = ref(false)
/** 请求序号，只认最新一次的结果 */
let loadSeq = 0
const error = ref('')

// 批量操作
const selecting = ref(false)
const selected = ref<number[]>([])
const bulkOpen = ref(false)
const bulkAction = ref<'add' | 'remove'>('add')
const bulkBusy = ref(false)
const flash = ref('')
let flashTimer: ReturnType<typeof setTimeout> | undefined

/** 当前标签 id，null = 全部商品。从 URL 读，非数字一律当没传 */
const queryTag = computed(() => {
  const raw = route.query.tag
  const n = Number(typeof raw === 'string' ? raw : NaN)
  return Number.isInteger(n) && n > 0 ? n : null
})

/** 当前品牌 id，规则同标签。品牌和标签互斥，同时传时以品牌为准 */
const queryBrand = computed(() => {
  const raw = route.query.brand
  const n = Number(typeof raw === 'string' ? raw : NaN)
  return Number.isInteger(n) && n > 0 ? n : null
})

async function load() {
  // 和清单页同样的竞态保护：快速切标签 / 品牌时，先发的请求可能后到，
  // 不加序号就会把新筛选的结果盖回旧数据。
  const seq = ++loadSeq
  loading.value = true
  error.value = ''
  try {
    const params = new URLSearchParams()
    const q = keyword.value.trim()
    if (q) params.set('q', q)
    if (queryTag.value !== null) params.set('tag', String(queryTag.value))
    if (queryBrand.value !== null) params.set('brand', String(queryBrand.value))
    const qs = params.toString()
    const data = await api.get<Sku[]>(`/api/skus${qs ? `?${qs}` : ''}`)
    if (seq !== loadSeq) return
    list.value = data
    loaded.value = true
  } catch (e) {
    if (seq !== loadSeq) return
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

// 筛选条件变了就重拉；immediate 顺带做首次加载，省掉一个 onMounted。
// 标签和品牌都可能是 URL 上的真源，所以一起 watch（切换筛选时两者只留一个）
watch(
  [queryTag, queryBrand],
  ([tag, brand]) => {
    store.setTag(tag)
    store.setBrand(brand)
    void load()
  },
  { immediate: true },
)

// 侧栏改了标签名 / 删了标签时，卡片上显示的标签要跟着变（列表得重载）
watch(
  () => store.skuRevision,
  () => void load(),
)

onMounted(() => {
  void store.fetchTags()
  void store.fetchBrands()
})

const totalStock = computed(() => list.value.reduce((sum, s) => sum + s.stock, 0))

function fmtQty(n: number): string {
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)))
}

/** 有库存才提示到期，没库存的提示没意义 */
function dueText(s: Sku): string {
  if (s.stock <= 0) return '没有库存'
  const days = daysLeft(s.next_expire_on)
  if (days === null) return '未标日期'
  if (days < 0) return `过期 ${-days} 天`
  if (days === 0) return '今天到期'
  return `${days} 天后`
}

function dueClass(s: Sku): string {
  if (s.stock <= 0) return 'badge badge-muted'
  const days = daysLeft(s.next_expire_on)
  if (days === null) return 'badge badge-muted'
  if (days < 0) return 'badge badge-danger'
  if (days <= 3) return 'badge badge-warn'
  return 'badge'
}

/** 点卡片上的标签 = 切到那个标签，省得回侧栏找 */
function filterByTag(name: string) {
  const tag = store.tags.find((t) => t.name === name)
  if (tag) void router.push({ path: '/skus', query: { tag: String(tag.id) } })
}

/** 点卡片上的品牌 = 切到那个品牌 */
function filterByBrand(id: number) {
  if (id > 0) void router.push({ path: '/skus', query: { brand: String(id) } })
}

function clearFilter() {
  void router.push({ path: '/skus' })
}

// ---------------------------------------------------------------------------
// 批量选择
// ---------------------------------------------------------------------------

const allSelected = computed(
  () => list.value.length > 0 && selected.value.length === list.value.length,
)

function toggleSelecting() {
  selecting.value = !selecting.value
  selected.value = []
  bulkOpen.value = false
  if (!selecting.value) flash.value = ''
}

/**
 * 行的点击。普通模式什么都不做，让 RouterLink 正常跳转；
 * 选择模式拦住导航，改成切换选中。
 *
 * 必须用捕获阶段（模板上的 @click.capture）：
 * RouterLink 自己也监听 click 并先判断 defaultPrevented，
 * 如果我们在冒泡阶段再 preventDefault，它已经跳走了。
 *
 * 标签 chip 交给自己的 onTagClick 处理（它带 .stop），这里放行，
 * 否则一次点击会被 toggle 两下、等于没选。
 */
function onRowClick(event: Event, sku: Sku) {
  if (!selecting.value) return
  if ((event.target as HTMLElement | null)?.closest('.tag-chip')) return
  event.preventDefault()
  toggleSelect(sku.id)
}

function toggleSelect(id: number) {
  selected.value = selected.value.includes(id)
    ? selected.value.filter((x) => x !== id)
    : [...selected.value, id]
}

function toggleSelectAll() {
  selected.value = allSelected.value ? [] : list.value.map((s) => s.id)
}

/** 选择模式下点标签应该算「选中这一行」，而不是跳去筛标签 */
function onTagClick(event: Event, name: string, sku: Sku) {
  if (selecting.value) {
    event.preventDefault()
    toggleSelect(sku.id)
    return
  }
  filterByTag(name)
}

function openBulk(action: 'add' | 'remove') {
  if (!selected.value.length) return
  bulkAction.value = action
  bulkOpen.value = true
}

function showFlash(text: string) {
  flash.value = text
  clearTimeout(flashTimer)
  flashTimer = setTimeout(() => (flash.value = ''), 4000)
}

async function applyTag(tag: Tag) {
  if (bulkBusy.value || !selected.value.length) return
  const count = selected.value.length
  bulkBusy.value = true
  try {
    const result = await api.post<BulkTagResult>(`/api/tags/${tag.id}/skus`, {
      sku_ids: selected.value,
      action: bulkAction.value,
    })
    showFlash(
      bulkAction.value === 'add'
        ? `已给 ${count} 个商品加「${tag.name}」，新增 ${result.affected} 个`
        : `已从 ${count} 个商品上移除「${tag.name}」，解除 ${result.affected} 个`,
    )
    bulkOpen.value = false
    selected.value = []
    // 标签计数变了，侧栏要跟着刷；列表自己的标签也变了，得重载
    await Promise.all([load(), store.fetchTags()])
  } catch (e) {
    showFlash(e instanceof Error ? e.message : '操作失败')
  } finally {
    bulkBusy.value = false
  }
}
</script>

<template>
  <section :class="{ 'has-bulk': selecting }">
    <header class="page-head">
      <div>
        <h1 class="title">{{ activeBrandName || activeTagName || '商品库' }}</h1>
        <p class="subtitle">
          {{ list.length }} 个商品 · 在库 {{ fmtQty(totalStock) }} 件
        </p>
      </div>
      <div class="head-actions">
        <button class="head-link" type="button" @click="toggleSelecting">
          {{ selecting ? '完成' : '选择' }}
        </button>
        <RouterLink v-if="!selecting" class="head-link" to="/print">打印</RouterLink>
        <RouterLink v-if="!selecting" class="head-link" to="/sku/new">新建</RouterLink>
      </div>
    </header>

    <p v-if="flash" class="flash">{{ flash }}</p>

    <div
      v-if="(queryTag !== null || queryBrand !== null) && !selecting"
      class="filter-state"
    >
      <span class="filter-state-name">
        {{
          queryBrand !== null
            ? `只看品牌「${activeBrandName}」`
            : `只看标签「${activeTagName}」`
        }}
      </span>
      <button class="filter-state-clear" type="button" @click="clearFilter">看全部</button>
    </div>

    <div v-if="!selecting" class="search">
      <label class="search-field">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <circle cx="11" cy="11" r="7" />
          <path d="M16.5 16.5 21 21" />
        </svg>
        <input
          v-model="keyword"
          type="search"
          placeholder="搜索名称、商品码或位置"
          aria-label="搜索商品"
          @keyup.enter="load"
        />
      </label>
      <button class="btn btn-ghost" type="button" @click="load">搜索</button>
    </div>

    <p v-if="loading && !loaded" class="state">加载中…</p>
    <p v-else-if="error" class="state state-error">{{ error }}</p>

    <div v-else-if="list.length === 0" class="empty">
      <div class="empty-icon">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M4 8.5 12 4l8 4.5v7L12 20l-8-4.5v-7Z" />
          <path d="M4 8.5 12 13l8-4.5M12 13v7" />
        </svg>
      </div>
      <p class="empty-title">
        {{
          keyword
            ? '没找到匹配的商品'
            : queryBrand !== null
              ? '这个品牌下还没有商品'
              : queryTag !== null
                ? '这个标签下还没有商品'
                : '商品库还是空的'
        }}
      </p>
      <p class="empty-hint">
        <template v-if="keyword">换个关键词试试</template>
        <template v-else-if="queryBrand !== null">
          在商品档案里把品牌选成「{{ activeBrandName }}」，就会出现在这里
        </template>
        <template v-else-if="queryTag !== null">
          在商品档案里给它加上「{{ activeTagName }}」标签，就会出现在这里
        </template>
        <template v-else>
          先建一个商品档案，它会得到一个专属商品码，之后扫码就能直接入库出库
        </template>
      </p>
      <RouterLink
        v-if="!keyword && queryTag === null && queryBrand === null"
        class="btn btn-primary btn-block empty-action"
        to="/sku/new"
      >
        新建商品
      </RouterLink>
    </div>

    <ul v-else class="item-list" :class="{ 'is-refreshing': loading }">
      <li v-for="s in list" :key="s.id">
        <RouterLink
          :to="`/sku/${s.id}`"
          class="card item item-card"
          :class="{ 'is-selected': selecting && selected.includes(s.id) }"
          @click.capture="onRowClick($event, s)"
        >
          <div class="row-top">
            <span
              v-if="selecting"
              class="select-dot"
              :class="{ 'is-on': selected.includes(s.id) }"
              aria-hidden="true"
            />
            <!-- 有图显示图，没图显示首字占位：两种行高度一致，列表不会参差 -->
            <img
              v-if="s.image"
              class="item-thumb item-thumb-lg"
              :src="assetUrl(s.image)"
              :alt="`${s.name} 的图片`"
              loading="lazy"
            />
            <span v-else class="item-thumb item-thumb-lg item-thumb-empty" aria-hidden="true">
              {{ s.name.slice(0, 1) }}
            </span>

            <div class="item-main">
              <p class="item-name">{{ s.name }}</p>
              <p class="item-meta">
                <span class="code-chip">{{ s.code }}</span>
                <span
                  v-if="s.brand"
                  class="brand-chip"
                  role="button"
                  tabindex="0"
                  :title="selecting ? '选中这件商品' : `只看「${s.brand}」`"
                  @click.prevent.stop="selecting ? toggleSelect(s.id) : filterByBrand(s.brand_id)"
                  @keydown.enter.prevent.stop="
                    selecting ? toggleSelect(s.id) : filterByBrand(s.brand_id)
                  "
                >
                  {{ s.brand }}
                </span>
                <!-- 食材是给「食记」用的归类，不属于标签，所以只做展示不带点击 -->
                <span v-if="s.ingredient" class="ing-chip" :title="`食材：${s.ingredient}`">
                  {{ s.ingredient }}
                </span>
                <span v-if="s.location">{{ s.location }}</span>
              </p>
              <p v-if="s.tags.length" class="item-tags">
                <span
                  v-for="t in s.tags"
                  :key="t"
                  class="tag-chip tag-chip-sm"
                  role="button"
                  tabindex="0"
                  :title="selecting ? '选中这件商品' : `只看「${t}」`"
                  @click.prevent.stop="onTagClick($event, t, s)"
                  @keydown.enter.prevent.stop="onTagClick($event, t, s)"
                >
                  {{ t }}
                </span>
              </p>
              <p class="item-badges">
                <span :class="s.stock > 0 ? 'badge' : 'badge badge-muted'">
                  {{ fmtQty(s.stock) }} {{ s.unit }}
                </span>
                <span :class="dueClass(s)">{{ dueText(s) }}</span>
              </p>
            </div>

            <span v-if="!selecting" class="chev" aria-hidden="true" />
          </div>

          <!-- 在库有到期日才画：按最近到期那批的起点算，卖完/吃完就不显示了 -->
          <ExpireBar v-if="s.stock > 0" :start="s.next_start_on" :expire="s.next_expire_on" />
        </RouterLink>
      </li>
    </ul>

    <RouterLink v-if="!selecting" class="fab" to="/sku/new" aria-label="新建商品">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>
    </RouterLink>

    <!-- 多选操作条：固定在底部（手机要叠在 TabBar 之上） -->
    <div v-if="selecting" class="bulk-bar">
      <div class="bulk-head">
        <span class="bulk-count">已选 {{ selected.length }} / {{ list.length }}</span>
        <button class="bulk-text" type="button" @click="toggleSelectAll">
          {{ allSelected ? '全不选' : '全选' }}
        </button>
      </div>
      <div class="bulk-actions">
        <button
          class="btn"
          type="button"
          :disabled="!selected.length || bulkBusy"
          @click="openBulk('remove')"
        >
          移除标签
        </button>
        <button
          class="btn btn-primary"
          type="button"
          :disabled="!selected.length || bulkBusy"
          @click="openBulk('add')"
        >
          加标签
        </button>
      </div>
    </div>

    <!-- 选标签：点一个立刻应用，不做二次确认（选错了再点一次移除即可） -->
    <div v-if="bulkOpen" class="bulk-mask" @click.self="bulkOpen = false">
      <div class="bulk-sheet">
        <p class="bulk-title">
          {{ bulkAction === 'add' ? '给选中的商品加标签' : '从选中的商品上移除标签' }}
        </p>
        <p class="bulk-desc">共选中 {{ selected.length }} 个商品，点标签立刻生效</p>
        <div class="tag-picker">
          <button
            v-for="t in store.tags"
            :key="t.id"
            class="tag-chip tag-chip-btn"
            type="button"
            :disabled="bulkBusy"
            @click="applyTag(t)"
          >
            {{ t.name }}
          </button>
          <p v-if="!store.tags.length" class="bulk-empty">
            还没有标签，先在左侧栏点「新建标签」
          </p>
        </div>
        <button class="btn btn-block" type="button" @click="bulkOpen = false">取消</button>
      </div>
    </div>
  </section>
</template>
