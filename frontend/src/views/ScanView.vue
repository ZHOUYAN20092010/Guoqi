<!--
  扫码页：扫商品条码 -> 看到库存 -> 一键入库 / 出库。

  统一 SKU：包装上的商品条码（EAN/UPC 等）就是 SKU 的唯一标识，
  不再有 GQ-XXXX 自建码；手机录入带同一个条码也会归到同一个商品档案。

  流程：识别到文本 -> GET /api/skus/code/{code} -> 显示库存
        -> POST /api/skus/{id}/stock {delta: 1 | -1}
  扫到没建档的条码：可以直接用这个条码新建商品，也可以点「第三方识别」
  让外部服务补全商品名称（provider 接口见 backend/barcode_api.py）。

  【没有摄像头怎么办】手动输入框兜底（http 局域网下浏览器不给摄像头权限）。
  【识别率】html5-qrcode 只认条码/二维码，不认字，所以不要拿它当 OCR 用。
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import type { Html5Qrcode } from 'html5-qrcode'

import { ApiError, api } from '@/api/client'
import { daysLeft } from '@/data/options'
import type { BarcodeLookupResult, Sku, StockResult } from '@/types'

import BarcodeLookup from '@/components/BarcodeLookup.vue'

const router = useRouter()

const scanning = ref(false)
const starting = ref(false)
const looking = ref(false)
const busy = ref(false)
const error = ref('')
/** 操作成功后的短暂提示，2 秒后自动消失 */
const flash = ref('')
const manual = ref('')
const sku = ref<Sku | null>(null)
/** 扫到了码但商品库没有：给出码值，方便直接去新建 */
const missingCode = ref('')

let scanner: Html5Qrcode | null = null
let flashTimer: ReturnType<typeof setTimeout> | undefined

async function start() {
  if (starting.value || scanning.value) return
  error.value = ''
  sku.value = null
  missingCode.value = ''
  starting.value = true
  try {
    // 动态 import：370KB 的扫码库不进首屏包，进这个页面才加载
    const { Html5Qrcode } = await import('html5-qrcode')
    scanner?.clear()
    scanner = new Html5Qrcode('reader')
    await scanner.start(
      { facingMode: 'environment' },
      { fps: 10, qrbox: { width: 260, height: 190 } },
      (decoded) => {
        void handleCode(decoded)
      },
      () => {
        /* 单帧识别失败不提示，等下一帧 */
      },
    )
    scanning.value = true
  } catch (e) {
    // 启动失败时把扫码库塞了一半的节点清掉，下次还能重来
    try {
      scanner?.clear()
    } catch {
      /* 没东西可清就算了 */
    }
    scanner = null
    scanning.value = false
    const raw = e instanceof Error ? e.message : typeof e === 'string' ? e : ''
    const reason = raw ? `（${raw}）` : ''
    error.value =
      `无法启动摄像头${reason}。` +
      '摄像头需要 HTTPS 或 localhost，且不能在受限的内嵌页面里使用；' +
      '在 HA 侧栏打不开的话，请用浏览器新标签页打开本页面再试，或改用下面的手动输入。'
  } finally {
    starting.value = false
  }
}

async function stop() {
  if (scanner?.isScanning) {
    try {
      await scanner.stop()
    } catch {
      /* 已经停了就别再抛错 */
    }
  }
  scanner?.clear()
  scanner = null
  scanning.value = false
}

onBeforeUnmount(() => {
  void stop()
  if (flashTimer) clearTimeout(flashTimer)
})

/** 扫到东西：先关摄像头省电，再查商品 */
async function handleCode(text: string) {
  await stop()
  manual.value = text.trim()
  await lookup(text)
}

async function lookup(raw: string) {
  const code = raw.trim().toUpperCase()
  if (!code) {
    error.value = '先扫码，或手动输入商品条码'
    return
  }
  looking.value = true
  error.value = ''
  missingCode.value = ''
  try {
    sku.value = await api.get<Sku>(`/api/skus/code/${encodeURIComponent(code)}`)
  } catch (e) {
    sku.value = null
    if (e instanceof ApiError && e.status === 404) {
      missingCode.value = code
    } else {
      error.value = e instanceof Error ? e.message : '查询失败'
    }
  } finally {
    looking.value = false
  }
}

/** 入库 +1 / 出库 -1。做完重新拉一次，确保库存和到期日都是后端算出来的值。 */
async function adjust(delta: 1 | -1) {
  const current = sku.value
  if (!current || busy.value) return
  if (delta === -1 && current.stock <= 0) return

  busy.value = true
  error.value = ''
  try {
    const res = await api.post<StockResult>(`/api/skus/${current.id}/stock`, { delta, qty: 1 })
    sku.value = await api.get<Sku>(`/api/skus/code/${encodeURIComponent(current.code)}`)
    flash.value = delta === 1 ? `已入库 1 ${res.sku.unit}` : `已出库 1 ${res.sku.unit}`
    if (flashTimer) clearTimeout(flashTimer)
    flashTimer = setTimeout(() => {
      flash.value = ''
    }, 2200)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '操作失败'
  } finally {
    busy.value = false
  }
}

/** 库存数字：整数不显示小数点，2.5 这种照常显示 */
function fmtQty(n: number): string {
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)))
}

const dueText = computed(() => {
  const s = sku.value
  if (!s) return ''
  if (!s.next_expire_on) {
    return s.stock > 0 ? '在库的都没标到期日' : '当前没有库存，扫一次就入库了'
  }
  const days = daysLeft(s.next_expire_on)
  if (days === null) return ''
  if (days < 0) return `最近一批已过期 ${-days} 天`
  if (days === 0) return '最近一批今天到期'
  return `最近一批 ${s.next_expire_on} 到期，还剩 ${days} 天`
})

const dueClass = computed(() => {
  const s = sku.value
  if (!s || !s.next_expire_on) return 'stock-due'
  const days = daysLeft(s.next_expire_on)
  if (days === null) return 'stock-due'
  if (days < 0) return 'stock-due is-danger'
  if (days <= 3) return 'stock-due is-warn'
  return 'stock-due'
})

function createFromCode() {
  void router.push({ path: '/sku/new', query: { code: missingCode.value } })
}

/** 未建档卡片里用本地扫描又扫到新码：按普通扫码处理，先去查库存 */
function onRescan(code: string) {
  manual.value = code
  void lookup(code)
}

/** 第三方识别成功：带着条码和识别出的资料去新建商品页，用户核对后保存 */
function onThirdPartyResult(res: BarcodeLookupResult) {
  const item = res.item
  if (!item) return
  const query: Record<string, string> = { code: missingCode.value }
  if (item.name) query.name = item.name
  if (item.category) query.category = item.category
  if (item.unit) query.unit = item.unit
  if (item.brand) query.brand = item.brand
  void router.push({ path: '/sku/new', query })
}
</script>

<template>
  <section>
    <header class="page-head">
      <div>
        <h1 class="title">扫码</h1>
        <p class="subtitle">扫商品条码，入库或出库</p>
      </div>
      <RouterLink class="head-link" to="/skus">商品库</RouterLink>
    </header>

    <div id="reader" class="reader" />

    <p v-if="error" class="state state-error">{{ error }}</p>

    <!-- 扫到了：库存面板 -->
    <div v-if="sku" class="card stock-card">
      <div class="stock-top">
        <div class="stock-info">
          <p class="item-name">{{ sku.name }}</p>
          <p class="item-meta">
            <span class="code-chip">{{ sku.code }}</span>
            <span v-if="sku.location">{{ sku.location }}</span>
            <span v-if="sku.category">{{ sku.category }}</span>
          </p>
        </div>
        <p class="stock-value">
          {{ fmtQty(sku.stock) }}<span class="stock-unit">{{ sku.unit }}</span>
        </p>
      </div>

      <p :class="dueClass">{{ dueText }}</p>

      <div class="stock-actions">
        <button class="btn btn-primary" type="button" :disabled="busy" @click="adjust(1)">
          +1 入库
        </button>
        <button
          class="btn"
          type="button"
          :disabled="busy || sku.stock <= 0"
          @click="adjust(-1)"
        >
          −1 出库
        </button>
      </div>

      <p v-if="flash" class="stock-flash">{{ flash }}</p>

      <div class="stock-links">
        <RouterLink class="link" :to="`/sku/${sku.id}`">查看商品档案</RouterLink>
        <button class="link link-btn" type="button" @click="start">继续扫码</button>
      </div>
    </div>

    <!-- 扫到了码，但商品库没这个条码 -->
    <div v-else-if="missingCode" class="card stock-card">
      <p class="item-name">{{ missingCode }}</p>
      <p class="stock-due is-warn">
        商品库里还没有这个条码，可以直接用它建档，或让第三方识别补全商品信息
      </p>
      <div class="missing-actions">
        <button class="btn btn-primary btn-block" type="button" @click="createFromCode">
          用这个码新建商品
        </button>
        <BarcodeLookup
          v-model:barcode="missingCode"
          block
          @result="onThirdPartyResult"
          @scanned="onRescan"
        />
      </div>
      <div class="stock-links">
        <button class="link link-btn" type="button" @click="start">重新扫码</button>
      </div>
    </div>

    <!-- 未开始：引导 + 手动输入 -->
    <template v-else>
      <div v-if="!scanning" class="card scan-intro">
        <div class="empty-icon">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 8V6a2 2 0 0 1 2-2h2M16 4h2a2 2 0 0 1 2 2v2M20 16v2a2 2 0 0 1-2 2h-2M8 20H6a2 2 0 0 1-2-2v-2" />
            <path d="M4 12h16" />
          </svg>
        </div>
        <p class="empty-title">对准商品条码</p>
        <p class="empty-hint">扫包装上的条码，入库 +1 / 出库 −1</p>
        <button
          class="btn btn-primary btn-block"
          type="button"
          :disabled="looking || starting"
          @click="start"
        >
          {{ looking ? '查询中…' : starting ? '正在启动摄像头…' : '开始扫码' }}
        </button>
      </div>

      <div v-else class="actions">
        <button class="btn" type="button" @click="stop">停止扫码</button>
      </div>

      <form class="manual" @submit.prevent="lookup(manual)">
        <label class="search-field">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="11" cy="11" r="7" />
            <path d="M16.5 16.5 21 21" />
          </svg>
          <input
            v-model="manual"
            type="text"
            autocapitalize="characters"
            placeholder="手动输入商品条码，如 6901234567890"
            aria-label="商品条码"
          />
        </label>
        <button class="btn btn-ghost" type="submit" :disabled="looking">查询</button>
      </form>

      <p class="hint">
        扫包装上的商品条码（如 690 开头的 EAN 码），同一个条码在手机录入和扫码入库时会归到同一个商品。
        摄像头只在 HTTPS 或 localhost 下可用，局域网 http 访问时请用上面的手动输入。
      </p>
    </template>
  </section>
</template>
