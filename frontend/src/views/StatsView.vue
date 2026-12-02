<!--
  统计页：库存概览 + 出库分析。

  两块数据、两个接口：
  - /api/stats        → 四个核心数字（和 HA 传感器同一份口径）
  - /api/stats/report → 趋势 / 分布 / 排行（带 days 参数）

  刻意没引图表库：这里只要柱状图和环形图，手写 SVG 几十行，
  省掉一个 200KB 的依赖，深色模式和主题变量也能直接吃到。

  【加一张图】在 report 返回里加字段（service.build_report），
              这里按现有 section-card 的结构再写一块。
  【改出库口径】只改 repository.logs_between / service.build_report，
              页面不参与计算，只负责把数字画出来。
-->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { api } from '@/api/client'
import { useItemsStore } from '@/stores/items'
import type { Stats, StatsReport } from '@/types'

const store = useItemsStore()
const router = useRouter()

const stats = ref<Stats | null>(null)
const report = ref<StatsReport | null>(null)
const error = ref('')
const loading = ref(false)
/** 报表请求序号，只认最新一次的结果 */
let reportSeq = 0
/** 分布图看哪个维度：分组 = 东西放哪儿用掉的，品类 = 什么类型的消耗多 */
const distMode = ref<'group' | 'category'>('group')

const ranges = [
  { days: 7, label: '7 天' },
  { days: 30, label: '30 天' },
  { days: 90, label: '90 天' },
]
const days = ref(30)

/** 环形图半径与周长。改半径时周长要跟着算，写死会出现"少画一段" */
const RING_R = 62
const RING_C = 2 * Math.PI * RING_R

const tiles = [
  {
    key: 'total',
    label: '在库',
    tone: 'blue',
    cls: 'stat-total',
    icon: 'M3 8.5 12 4l9 4.5v7L12 20l-9-4.5v-7Z M3 8.5 12 13l9-4.5 M12 13v7',
  },
  {
    key: 'soon',
    label: '临期',
    tone: 'orange',
    cls: 'stat-soon',
    icon: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z M12 7.5V12l3.2 2',
  },
  {
    key: 'expired',
    label: '已过期',
    tone: 'red',
    cls: 'stat-danger',
    icon: 'M12 3.5 2.6 20h18.8L12 3.5Z M12 9.6v4.6 M12 17.4h.01',
  },
  {
    key: 'next',
    label: '最近到期（天）',
    tone: 'green',
    cls: 'stat-next',
    icon: 'M4 6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v12A2.5 2.5 0 0 1 17.5 21h-11A2.5 2.5 0 0 1 4 18.5v-12Z M8 2.6v4 M16 2.6v4 M4 10h16',
  },
] as const

const rangeText = computed(() => {
  if (!report.value) return '一眼看清库存与消耗'
  const fmtDay = (iso: string) => iso.slice(5).replace('-', '/')
  return `${report.value.days} 天 · ${fmtDay(report.value.from)} 至 ${fmtDay(report.value.to)}`
})

/** 出库总量。趋势、环形图中心、排行都用它，别各算各的 */
const outTotal = computed(() => report.value?.summary.out ?? 0)

const hasTrend = computed(() => (report.value?.trend ?? []).some((b) => b.out > 0))

/** 柱子的高度基准。全是 0 时给 1，避免除零把高度算成 NaN */
const trendMax = computed(() => Math.max(1, ...(report.value?.trend ?? []).map((b) => b.out)))

const trendBars = computed(() =>
  (report.value?.trend ?? []).map((bucket) => ({
    ...bucket,
    // 两段叠在一起：总高出库，红色是其中扔掉的量
    total: (bucket.out / trendMax.value) * 100,
    tossedPart: bucket.out > 0 ? (bucket.tossed / trendMax.value) * 100 : 0,
    tip: `${bucket.label}　出库 ${num(bucket.out)}${bucket.tossed ? ` · 丢弃 ${num(bucket.tossed)}` : ''}`,
  })),
)

/** 轴上只标三个点，30 根柱子下面挤满日期反而看不清 */
const axis = computed(() => {
  const list = report.value?.trend ?? []
  if (list.length === 0) return []
  if (list.length === 1) return [list[0].label]
  return [list[0].label, list[Math.floor((list.length - 1) / 2)].label, list[list.length - 1].label]
})

const slices = computed(() => {
  const list =
    distMode.value === 'group' ? (report.value?.by_group ?? []) : (report.value?.by_category ?? [])
  const total = list.reduce((sum, s) => sum + s.qty, 0)
  let acc = 0
  return list.map((slice, index) => {
    const length = total > 0 ? (slice.qty / total) * RING_C : 0
    const segment = {
      ...slice,
      color: `var(--chart-${(index % 6) + 1})`,
      // 减 1.5 是两段之间那道细缝；长度太小时保底 0.4，否则 0 宽的圆点看不见
      dash: `${Math.max(length - 1.5, 0.4)} ${RING_C}`,
      offset: -acc,
      percent: total > 0 ? Math.round((slice.qty / total) * 100) : 0,
    }
    acc += length
    return segment
  })
})

const distTotal = computed(() => slices.value.reduce((sum, s) => sum + s.qty, 0))

const wasteRate = computed(() => {
  const summary = report.value?.summary
  if (!summary || summary.out <= 0) return 0
  return Math.round((summary.tossed / summary.out) * 100)
})

const deltaText = computed(() => {
  const summary = report.value?.summary
  if (!summary) return ''
  if (summary.prev_out <= 0) return summary.out > 0 ? '上期没有出库' : '—'
  const diff = Math.round(((summary.out - summary.prev_out) / summary.prev_out) * 100)
  return `${diff > 0 ? '+' : ''}${diff}% 环比`
})

const topMax = computed(() => Math.max(1, ...(report.value?.top ?? []).map((t) => t.qty)))
const stockMax = computed(() =>
  Math.max(1, ...(report.value?.stock.groups ?? []).map((g) => g.count)),
)

/** 数量保留两位以内的小数，整数不带 ".0" */
function num(value: number): string {
  if (!Number.isFinite(value)) return '—'
  return Number.isInteger(value) ? String(value) : value.toFixed(1)
}

function statValue(key: (typeof tiles)[number]['key']): string {
  const value = stats.value?.[key]
  return value === null || value === undefined ? '—' : String(value)
}

async function loadSummary() {
  try {
    stats.value = await api.get<Stats>('/api/stats')
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
  }
}

async function loadReport() {
  // 快速点 7 / 30 / 90 时，先发的请求可能后到，会把新窗口的数据盖掉
  const seq = ++reportSeq
  loading.value = true
  error.value = ''
  try {
    const data = await api.get<StatsReport>(`/api/stats/report?days=${days.value}`)
    if (seq !== reportSeq) return
    report.value = data
  } catch (e) {
    if (seq !== reportSeq) return
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    if (seq === reportSeq) loading.value = false
  }
}

/** 点库存构成里的分组 → 只记状态再跳首页，别在这里多发一次清单请求 */
async function openGroup(id: number) {
  await store.setGroup(id === 0 ? 'none' : id, false)
  void router.push('/')
}

onMounted(() => {
  void loadSummary()
  void loadReport()
})

// 切时间窗只重载报表，四个核心数字跟时间无关
watch(days, () => void loadReport())
</script>

<template>
  <section>
    <header class="page-head">
      <div>
        <h1 class="title">统计</h1>
        <p class="subtitle">{{ rangeText }}</p>
      </div>
      <div class="segmented seg-range" role="tablist" aria-label="统计区间">
        <button
          v-for="range in ranges"
          :key="range.days"
          type="button"
          class="chip"
          role="tab"
          :aria-selected="days === range.days"
          :class="{ 'is-active': days === range.days }"
          @click="days = range.days"
        >
          {{ range.label }}
        </button>
      </div>
    </header>

    <p v-if="error" class="state state-error">{{ error }}</p>

    <template v-else>
      <!-- 在库概览：四个数字，各带一个彩色图标 -->
      <div class="stat-grid">
        <div v-for="tile in tiles" :key="tile.key" class="card stat stat-tile">
          <span class="stat-icon" :class="`tone-${tile.tone}`">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path :d="tile.icon" />
            </svg>
          </span>
          <p class="stat-value" :class="tile.cls">{{ statValue(tile.key) }}</p>
          <p class="stat-label">{{ tile.label }}</p>
        </div>
      </div>

      <!-- 出库：本期总量 + 每天/每周的柱子 -->
      <section class="card section-card">
        <div class="card-head">
          <p class="card-title">
            <span class="card-icon tone-blue">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M4 19V5 M4 19h16 M8 15l3.5-4 3 2.4L20 7" />
              </svg>
            </span>
            出库趋势
          </p>
          <span class="card-note">{{ report?.daily ? '按天' : '按周' }}</span>
        </div>

        <div class="kpi-row">
          <div class="kpi">
            <p class="kpi-value">{{ num(outTotal) }}</p>
            <p class="kpi-label">出库</p>
            <p class="kpi-sub">{{ deltaText }}</p>
          </div>
          <div class="kpi">
            <p class="kpi-value tone-text-orange">{{ num(report?.summary.tossed ?? 0) }}</p>
            <p class="kpi-label">其中丢弃</p>
            <p class="kpi-sub">{{ outTotal > 0 ? `浪费 ${wasteRate}%` : '—' }}</p>
          </div>
          <div class="kpi">
            <p class="kpi-value tone-text-green">{{ num(report?.summary.inbound ?? 0) }}</p>
            <p class="kpi-label">入库</p>
            <p class="kpi-sub">{{ report?.summary.kinds ?? 0 }} 种商品</p>
          </div>
          <div class="kpi">
            <p class="kpi-value">{{ report?.summary.times ?? 0 }}</p>
            <p class="kpi-label">出库笔数</p>
            <p class="kpi-sub">扫码即记一笔</p>
          </div>
        </div>

        <div v-if="hasTrend" class="trend">
          <div
            v-for="bar in trendBars"
            :key="bar.key"
            class="trend-col"
            :title="bar.tip"
            :aria-label="bar.tip"
          >
            <span class="trend-bar" :style="{ height: `${Math.max(bar.total, 0.6)}%` }">
              <span
                v-if="bar.tossedPart > 0"
                class="trend-tossed"
                :style="{ height: `${(bar.tossedPart / Math.max(bar.total, 0.6)) * 100}%` }"
              />
            </span>
          </div>
        </div>
        <p v-else class="empty-mini">
          这段时间还没有出库记录。{{ loading ? '正在加载…' : '扫码出库或用掉一件之后，这里会长出柱子。' }}
        </p>

        <div v-if="hasTrend" class="trend-axis">
          <span v-for="label in axis" :key="label">{{ label }}</span>
        </div>
        <p class="card-hint">蓝色是吃掉的量，红色是扔掉的量；数量按各商品单位累加。</p>
      </section>

      <!-- 出库分布：环形图 + 图例，分组/品类可切 -->
      <section class="card section-card">
        <div class="card-head">
          <p class="card-title">
            <span class="card-icon tone-orange">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M12 3v9h9 M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z" />
              </svg>
            </span>
            出库分布
          </p>
          <div class="mini-seg" role="tablist" aria-label="分布维度">
            <button
              type="button"
              role="tab"
              :aria-selected="distMode === 'group'"
              :class="{ 'is-on': distMode === 'group' }"
              @click="distMode = 'group'"
            >
              分组
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="distMode === 'category'"
              :class="{ 'is-on': distMode === 'category' }"
              @click="distMode = 'category'"
            >
              品类
            </button>
          </div>
        </div>

        <div v-if="slices.length" class="donut-wrap">
          <svg class="donut" viewBox="0 0 160 160" role="img" aria-label="出库分布环形图">
            <circle cx="80" cy="80" :r="RING_R" fill="none" stroke="var(--fill)" stroke-width="19" />
            <g transform="rotate(-90 80 80)">
              <circle
                v-for="slice in slices"
                :key="slice.name"
                cx="80"
                cy="80"
                :r="RING_R"
                fill="none"
                :stroke="slice.color"
                stroke-width="19"
                :stroke-dasharray="slice.dash"
                :stroke-dashoffset="slice.offset"
              />
            </g>
            <text class="donut-num" x="80" y="78" text-anchor="middle">{{ num(distTotal) }}</text>
            <text class="donut-cap" x="80" y="97" text-anchor="middle">
              {{ distMode === 'group' ? '出库 · 按分组' : '出库 · 按品类' }}
            </text>
          </svg>

          <ul class="legend">
            <li v-for="slice in slices" :key="slice.name" class="legend-item">
              <span class="legend-dot" :style="{ background: slice.color }" />
              <span class="legend-name">{{ slice.name }}</span>
              <span class="legend-value">{{ num(slice.qty) }}</span>
              <span class="legend-pct">{{ slice.percent }}%</span>
            </li>
          </ul>
        </div>
        <p v-else class="empty-mini">还没有出库，分布画不出来。</p>
      </section>

      <!-- 出库排行：哪几样消耗最快 -->
      <section class="card section-card">
        <div class="card-head">
          <p class="card-title">
            <span class="card-icon tone-red">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M8 4h8v4a4 4 0 0 1-8 0V4Z M8 5H5v2a3 3 0 0 0 3 3 M16 5h3v2a3 3 0 0 1-3 3 M12 12v5 M9 20h6" />
              </svg>
            </span>
            出库排行
          </p>
          <span class="card-note">前 {{ report?.top.length || 5 }} 名</span>
        </div>

        <ul v-if="report?.top.length" class="bar-list">
          <li v-for="item in report.top" :key="item.name" class="bar-row">
            <p class="bar-name">{{ item.name }}</p>
            <span class="bar-track">
              <span class="bar-fill" :style="{ width: `${(item.qty / topMax) * 100}%` }" />
            </span>
            <span class="bar-value">{{ num(item.qty) }} {{ item.unit }}</span>
          </li>
        </ul>
        <p v-else class="empty-mini">还没有出库记录。</p>
      </section>

      <!-- 库存构成：在库的东西都在哪儿，点一行回清单看那个分组 -->
      <section class="card section-card">
        <div class="card-head">
          <p class="card-title">
            <span class="card-icon tone-green">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M4 7h7v7H4V7Z M13 7h7v4h-7V7Z M4 16h7v4H4v-4Z M13 13h7v7h-7v-7Z" />
              </svg>
            </span>
            库存构成
          </p>
          <span class="card-note">{{ report?.stock.total ?? 0 }} 项在库</span>
        </div>

        <ul v-if="report?.stock.groups.length" class="bar-list">
          <li v-for="group in report.stock.groups" :key="group.id">
            <button type="button" class="bar-row bar-row-btn" @click="openGroup(group.id)">
              <p class="bar-name">{{ group.name }}</p>
              <span class="bar-track">
                <span
                  class="bar-fill bar-fill-accent"
                  :style="{ width: `${(group.count / stockMax) * 100}%` }"
                />
              </span>
              <span class="bar-value">{{ group.count }} 项</span>
              <span class="chev" aria-hidden="true" />
            </button>
          </li>
        </ul>
        <p v-else class="empty-mini">还没有在库的东西。</p>

        <p v-if="report?.stock.categories.length" class="card-hint">
          按品类：{{ report.stock.categories.map((c) => `${c.name} ${c.count}`).join(' · ') }}
        </p>
      </section>
    </template>
  </section>
</template>
