<!--
  【标签打印】只打印带包装条码的商品，把条码排成 A4 贴纸，剪下来贴在保鲜盒/袋子上。
  没有条码的商品（code 为空）不能生成二维码，不在这个列表里出现。

  【为什么单独一页】打印要的是「一整张纸的排版」，跟 App 的卡片布局完全是两套东西：
  屏幕上用 2~3 列的预览，打印时切到 mm 单位、去掉所有导航。
  混在商品库里做 @media print 会把列表也一起打进纸里。

  【二维码】后端 /api/skus/{id}/qr.svg 出的是矢量图，放大到多少 mm 都清晰；
  URL 带 ?v=updated_at，改了商品信息能破缓存。

  【打印】window.print() 走浏览器原生打印，用户自己选「另存为 PDF」。
  PWA 独立窗口里 iOS 可能不弹窗，那就用系统浏览器打开同一地址。
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { api } from '@/api/client'
import { assetUrl } from '@/utils/base'
import type { Sku } from '@/types'

const skus = ref<Sku[]>([])
const picked = ref<number[]>([])
const loading = ref(true)
const error = ref('')

/** 打印顺序按名称排，找起来比按最近修改排更直观 */
const pickedSkus = computed(() =>
  skus.value
    .filter((s) => picked.value.includes(s.id))
    .slice()
    .sort((a, b) => a.name.localeCompare(b.name, 'zh')),
)

const allPicked = computed(
  () => skus.value.length > 0 && picked.value.length === skus.value.length,
)

onMounted(async () => {
  try {
    const list = await api.get<Sku[]>('/api/skus')
    // 只有填了包装条码的商品才能生成二维码；没条码的档案不打标签
    skus.value = list.filter((s) => Boolean(s.code))
    // 默认全选：这个页面最常见的用法就是「把所有码一次打出来」
    picked.value = skus.value.map((s) => s.id)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    loading.value = false
  }
})

function toggle(id: number) {
  picked.value = picked.value.includes(id)
    ? picked.value.filter((x) => x !== id)
    : [...picked.value, id]
}

function toggleAll() {
  picked.value = allPicked.value ? [] : skus.value.map((s) => s.id)
}

function meta(s: Sku): string {
  return [s.unit, s.location, s.shelf_life_days ? `${s.shelf_life_days} 天` : '']
    .filter(Boolean)
    .join(' · ')
}

function print() {
  if (picked.value.length) window.print()
}
</script>

<template>
  <section class="print-page">
    <header class="page-head print-toolbar">
      <div class="page-head-left">
        <!-- 打印页是 hideTab 的全屏页，没有侧栏和底部导航，必须自己给返回入口 -->
        <RouterLink class="back" to="/skus" aria-label="返回商品库">
          <svg
            viewBox="0 0 24 24"
            width="22"
            height="22"
            aria-hidden="true"
            fill="none"
            stroke="currentColor"
            stroke-width="2.4"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path d="M15 5 8 12l7 7" />
          </svg>
        </RouterLink>
        <div>
          <h1 class="title">打印标签</h1>
          <p class="subtitle">选中的商品会排成 A4 贴纸，剪下来贴到实物上</p>
        </div>
      </div>
      <div class="head-actions">
        <button class="head-link" type="button" @click="toggleAll">
          {{ allPicked ? '全不选' : '全选' }}
        </button>
        <button
          class="head-link head-link-strong"
          type="button"
          :disabled="!picked.length"
          @click="print"
        >
          打印
        </button>
      </div>
    </header>

    <p v-if="loading" class="state">加载中…</p>
    <p v-else-if="error" class="state state-error">{{ error }}</p>

    <template v-else>
      <div v-if="!skus.length" class="empty">
        <p class="empty-title">还没有带条码的商品</p>
        <p class="empty-hint">
          先去 <RouterLink class="link" to="/sku/new">新建商品</RouterLink>，填上包装条码后才能打印
        </p>
      </div>

      <template v-else>
        <!-- 屏幕上的选择区，打印时整块隐藏 -->
        <div class="print-picker">
          <p class="print-picker-title">
            已选 {{ picked.length }} / {{ skus.length }} 个
          </p>
          <label v-for="s in skus" :key="s.id" class="print-pick">
            <input
              type="checkbox"
              :checked="picked.includes(s.id)"
              @change="toggle(s.id)"
            />
            <span class="print-pick-name">{{ s.name }}</span>
            <span class="print-pick-code">{{ s.code }}</span>
          </label>
        </div>

        <div class="print-stage">
          <div class="sheet">
            <div v-for="s in pickedSkus" :key="s.id" class="label">
              <img
                class="label-qr"
                :src="assetUrl(`/api/skus/${s.id}/qr.svg?v=${encodeURIComponent(s.updated_at)}`)"
                :alt="s.code"
                loading="lazy"
              />
              <p class="label-name">{{ s.name }}</p>
              <p class="label-code">{{ s.code }}</p>
              <p v-if="meta(s)" class="label-meta">{{ meta(s) }}</p>
            </div>
          </div>
        </div>

        <p v-if="!picked.length" class="state">还没选商品，上面勾几个再打印</p>
        <p class="print-hint">
          打印时选「实际大小 / 100%」，不要勾「适应页面」，否则贴纸尺寸会缩。
        </p>
      </template>
    </template>
  </section>
</template>
