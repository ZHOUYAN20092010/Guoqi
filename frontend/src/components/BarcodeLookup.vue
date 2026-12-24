<!--
  商品条码识别方式选择器：本地扫描 + 第三方服务全部摊开，点哪个用哪个。

  以前只有一个「第三方识别（当前服务）」，用户在别的页面里根本看不到
  另一家接口；现在把「本地扫描」和两家预留的第三方接口（万维易源 / 极数本源）
  并排展示，点一下就按那一种方式识别，不用先去设置里切默认服务。
  - 本地扫描：调 html5-qrcode 打开摄像头，扫到条码直接写回绑定值（v-model:barcode）
  - 第三方：GET /api/barcode/lookup?barcode=...&provider=<key>
    显式带上 provider，后端按这个服务查；没有接入/没配密钥时把后端提示原样展示
  - 扫码页本身就在扫，传 :local-scan="false" 只留两家第三方按钮

  【加/换第三方服务】只改后端 barcode_api.py 和加载项配置，这里不用动：
  按钮列表来自 /api/barcode/providers，拉不到时用下面的兜底列表。
-->
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import type { Html5Qrcode } from 'html5-qrcode'

import { api } from '@/api/client'
import type { BarcodeLookupResult, BarcodeProviderInfo, BarcodeProvidersPayload } from '@/types'

const props = withDefaults(
  defineProps<{
    barcode: string
    /** true = 整块撑满一行（扫码页卡片里用） */
    block?: boolean
    /** 是否显示「本地扫描」；扫码页已经在扫，传 false 避免重复入口 */
    localScan?: boolean
  }>(),
  { block: false, localScan: true },
)

const emit = defineEmits<{
  result: [payload: BarcodeLookupResult]
  'update:barcode': [value: string]
  scanned: [code: string]
}>()

/** 后端状态拉不到时也要把两家接口展示出来，别让按钮凭空消失 */
const FALLBACK_PROVIDERS: BarcodeProviderInfo[] = [
  { key: 'showapi', label: '万维易源', implemented: false, configured: false, ready: false, missing: [] },
  { key: 'apizero', label: '极数本源', implemented: false, configured: false, ready: false, missing: [] },
]

const info = ref<BarcodeProvidersPayload | null>(null)
const busyKey = ref('')
const message = ref('')
const tone = ref<'ok' | 'warn' | 'error'>('warn')

const providers = computed<BarcodeProviderInfo[]>(() =>
  info.value?.providers.length ? info.value.providers : FALLBACK_PROVIDERS,
)

/** 每个按钮右上角的小状态：预留 / 未配置 / 可用 */
function stateFor(p: BarcodeProviderInfo): string {
  if (!info.value) return ''
  if (!p.implemented) return '预留'
  if (!p.configured) return '未配置'
  return '可用'
}

function titleFor(p: BarcodeProviderInfo): string {
  if (!info.value) return `用${p.label}识别`
  if (!p.implemented) return `${p.label}接口已预留，尚未接入`
  if (!p.configured) return `${p.label}缺少配置：${p.missing.join('、')}`
  return `用${p.label}识别`
}

onMounted(async () => {
  try {
    info.value = await api.get<BarcodeProvidersPayload>('/api/barcode/providers')
  } catch {
    // 状态拉不到不阻塞页面，点按钮时后端还会再给一次明确提示
  }
})

async function lookupWith(p: BarcodeProviderInfo) {
  const code = props.barcode.trim()
  if (!code) {
    tone.value = 'warn'
    message.value = '先在上面填好商品条码，再点识别方式'
    return
  }
  if (busyKey.value) return
  busyKey.value = p.key
  message.value = ''
  try {
    const res = await api.get<BarcodeLookupResult>(
      `/api/barcode/lookup?barcode=${encodeURIComponent(code)}&provider=${encodeURIComponent(p.key)}`,
    )
    if (res.found && res.item) {
      tone.value = 'ok'
      message.value = `已通过${res.provider_label || p.label}识别：${res.item.name || '未命名商品'}`
      emit('result', res)
    } else {
      tone.value = 'warn'
      message.value = res.message || `${p.label}没有识别到这件商品`
    }
  } catch (e) {
    tone.value = 'error'
    message.value = e instanceof Error ? e.message : `${p.label}识别失败`
  } finally {
    busyKey.value = ''
  }
}

// ---------------------------------------------------------------------------
// 本地扫描：复用扫码页那套 html5-qrcode，但内嵌在表单里
// ---------------------------------------------------------------------------

const scanOpen = ref(false)
const scanStarting = ref(false)
const scanId = `barcode-local-${Math.random().toString(36).slice(2, 8)}`
let scanner: Html5Qrcode | null = null
let decodedOnce = false

async function startScan() {
  if (scanStarting.value || scanOpen.value) return
  message.value = ''
  decodedOnce = false
  scanOpen.value = true
  scanStarting.value = true
  try {
    await nextTick()
    const { Html5Qrcode } = await import('html5-qrcode')
    scanner = new Html5Qrcode(scanId)
    await scanner.start(
      { facingMode: 'environment' },
      { fps: 10, qrbox: { width: 240, height: 160 } },
      (decoded) => {
        void onDecoded(decoded)
      },
      () => {
        /* 单帧识别失败不提示，等下一帧 */
      },
    )
  } catch (e) {
    try {
      scanner?.clear()
    } catch {
      /* 没东西可清就算了 */
    }
    scanner = null
    scanOpen.value = false
    tone.value = 'error'
    const raw = e instanceof Error ? e.message : typeof e === 'string' ? e : ''
    message.value =
      `无法启动摄像头${raw ? `（${raw}）` : ''}。` +
      '摄像头需要 HTTPS 或 localhost，且不能在受限的内嵌页面里使用；' +
      '在 HA 侧栏打不开的话，请用浏览器新标签页打开本页面再试。'
  } finally {
    scanStarting.value = false
  }
}

async function stopScan() {
  if (scanner?.isScanning) {
    try {
      await scanner.stop()
    } catch {
      /* 已经停了就别再抛错 */
    }
  }
  try {
    scanner?.clear()
  } catch {
    /* ignore */
  }
  scanner = null
  scanOpen.value = false
  scanStarting.value = false
}

async function onDecoded(decoded: string) {
  if (decodedOnce) return
  decodedOnce = true
  await stopScan()
  const code = decoded.trim()
  if (!code) return
  emit('update:barcode', code)
  emit('scanned', code)
  tone.value = 'ok'
  message.value = `已扫描到条码：${code}`
}

onBeforeUnmount(() => {
  void stopScan()
})
</script>

<template>
  <div class="barcode-lookup" :class="{ 'is-block': block }">
    <span class="barcode-methods-label">条码识别方式（任选一种）</span>
    <div class="barcode-methods" role="group" aria-label="商品条码识别方式">
      <button
        v-if="localScan"
        class="barcode-method"
        :class="{ 'is-active': scanOpen }"
        type="button"
        :disabled="scanStarting || busyKey !== ''"
        title="用手机摄像头扫描包装条码并填入"
        @click="startScan"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M4 8V6a2 2 0 0 1 2-2h2M16 4h2a2 2 0 0 1 2 2v2M20 16v2a2 2 0 0 1-2 2h-2M8 20H6a2 2 0 0 1-2-2v-2" />
          <path d="M4 12h16" />
        </svg>
        {{ scanStarting ? '启动中…' : '本地扫描' }}
      </button>
      <button
        v-for="p in providers"
        :key="p.key"
        class="barcode-method"
        :class="{ 'is-ready': p.ready }"
        type="button"
        :disabled="busyKey !== '' || scanStarting"
        :title="titleFor(p)"
        @click="lookupWith(p)"
      >
        {{ busyKey === p.key ? '识别中…' : p.label }}
        <span v-if="stateFor(p)" class="barcode-method-state">{{ stateFor(p) }}</span>
      </button>
    </div>

    <div v-if="scanOpen" class="barcode-scan-panel">
      <div :id="scanId" class="barcode-scan-reader" />
      <p class="barcode-lookup-hint">把包装上的条码对准取景框，识别到后自动填入并关闭扫描</p>
      <button class="btn" type="button" @click="stopScan">停止扫描</button>
    </div>

    <p v-if="message" class="barcode-lookup-msg" :class="`is-${tone}`">{{ message }}</p>
  </div>
</template>
