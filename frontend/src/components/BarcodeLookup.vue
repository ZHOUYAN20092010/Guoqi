<!--
  第三方条码识别按钮。

  放在扫码页「没查到这个条码」卡片、录入页 / 商品档案页的条码字段下方：
  点一下拿当前条码去调后端 /api/barcode/lookup，后端再转发给配置好的 provider
  （万维易源、极数本源等，接口见 backend/barcode_api.py）。识别成功把结果 emit 给父组件，
  未配置或适配器还没接入时把后端给的 message 直接展示出来，不弹窗打断。

  【加/换第三方服务】只改后端 barcode_api.py 和加载项配置，这里不用动；
  按钮文案会自动显示当前选中的服务名。
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { api } from '@/api/client'
import type { BarcodeLookupResult, BarcodeProvidersPayload } from '@/types'

const props = defineProps<{
  barcode: string
  /** true = 按钮撑满一行（扫码页卡片里用） */
  block?: boolean
}>()

const emit = defineEmits<{
  result: [payload: BarcodeLookupResult]
}>()

const info = ref<BarcodeProvidersPayload | null>(null)
const busy = ref(false)
const message = ref('')
const tone = ref<'ok' | 'warn' | 'error'>('warn')

const current = computed(
  () => info.value?.providers.find((p) => p.key === info.value?.current) ?? null,
)

const buttonText = computed(() => {
  if (busy.value) return '识别中…'
  return current.value ? `第三方识别（${current.value.label}）` : '第三方识别'
})

/** 按钮下面那行小字：告诉用户当前是没配置还是适配器还没接入 */
const hint = computed(() => {
  const data = info.value
  if (!data) return ''
  const provider = data.providers.find((p) => p.key === data.current)
  if (!provider) return '尚未配置第三方识别服务，可在加载项选项里启用'
  if (!provider.implemented) return `${provider.label}适配器已预留，待接入`
  if (!provider.configured) return `${provider.label}缺少配置：${provider.missing.join('、')}`
  return ''
})

onMounted(async () => {
  try {
    info.value = await api.get<BarcodeProvidersPayload>('/api/barcode/providers')
  } catch {
    // 状态拉不到不阻塞页面，点按钮时后端还会再给一次明确提示
  }
})

async function lookup() {
  const code = props.barcode.trim()
  if (!code) {
    tone.value = 'warn'
    message.value = '先填商品条码，再用第三方识别'
    return
  }
  if (busy.value) return
  busy.value = true
  message.value = ''
  try {
    const res = await api.get<BarcodeLookupResult>(
      `/api/barcode/lookup?barcode=${encodeURIComponent(code)}`,
    )
    if (res.found && res.item) {
      tone.value = 'ok'
      message.value = `已通过${res.provider_label || '第三方'}识别：${res.item.name || '未命名商品'}`
      emit('result', res)
    } else {
      tone.value = 'warn'
      message.value = res.message || '没有识别到这件商品'
    }
  } catch (e) {
    tone.value = 'error'
    message.value = e instanceof Error ? e.message : '第三方识别失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="barcode-lookup">
    <button
      class="btn"
      :class="{ 'btn-block': block }"
      type="button"
      :disabled="busy"
      @click="lookup"
    >
      {{ buttonText }}
    </button>
    <span v-if="hint" class="barcode-lookup-hint">{{ hint }}</span>
    <p v-if="message" class="barcode-lookup-msg" :class="`is-${tone}`">{{ message }}</p>
  </div>
</template>
