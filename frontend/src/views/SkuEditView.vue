<!--
  商品档案页：新建 / 编辑同一个组件。

  路由：
  - /sku/new             新建；支持 ?code=xxx（扫码页/第三方识别带过来），
                         以及 name / category / unit / brand 预填
  - /sku/:id             编辑；同时用来展示二维码和做入库出库

  【统一 SKU】包装条码就是商品的唯一标识，不再自动生成 GQ-XXXX 自建码。
  没条码的商品也允许建档，只是不能扫码定位、不能打印二维码。

  【为什么商品和物品分开】
  这里填的是"这个商品长什么样"（名称、单位、保质期天数），长期复用；
  入库时才按它生成一条有到期日的物品记录。改档案不会改历史批次。

  【二维码】由后端 /api/skus/{id}/qr.svg 生成，矢量图，放大不糊。
             src 带了 updated_at 做版本号，改了码才不会看到旧图。
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import { assetUrl } from '@/utils/base'
import { dateStr, daysLeft, isSoonExpire, unitOptions } from '@/data/options'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import { useItemsStore } from '@/stores/items'
import type { BarcodeLookupResult, Brand, Sku, StockResult, UploadResult } from '@/types'

import BarcodeLookup from '@/components/BarcodeLookup.vue'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ExpireBar from '@/components/ExpireBar.vue'
import OptionPicker from '@/components/OptionPicker.vue'

const route = useRoute()
const router = useRouter()
const store = useItemsStore()

/** 路径里的 id。0 = 新建。 */
const skuId = computed(() => {
  const raw = route.params.id
  const id = Number(Array.isArray(raw) ? raw[0] : raw)
  return Number.isInteger(id) && id > 0 ? id : 0
})
const isEdit = computed(() => skuId.value > 0)

interface FormState {
  name: string
  code: string
  category: string
  unit: string
  location: string
  group_id: number
  brand_id: number
  image: string
  shelf_life_days: number
  note: string
  /** 标签是整份提交的：保存时传什么就是什么，所以直接在表单里维护数组 */
  tags: string[]
}

const form = reactive<FormState>({
  name: '',
  code: '',
  category: '',
  unit: '件',
  location: '',
  group_id: 0,
  brand_id: 0,
  image: '',
  shelf_life_days: 0,
  note: '',
  tags: [],
})

const sku = ref<Sku | null>(null)
const loading = ref(false)
const saving = ref(false)
const removing = ref(false)
const busy = ref(false)
const error = ref('')
const flash = ref('')
const copied = ref(false)
/** 删除确认弹层。不用 window.confirm：预览面板 / iframe 里可能被拦掉 */
const pendingDelete = ref(false)

// ---------------------------------------------------------------------------
// 购买批次
// ---------------------------------------------------------------------------
//
// 同一件东西隔段时间就会再买一次，每买一次都是一条独立批次（后端 items），
// 各有自己的购买日和到期日。这里只做三件事：记一次购买、把每批的日期列清楚、
// 给「最近要过期的那批」画进度条。
//
// 为什么进度条只画一批：几批的平均进度没有任何含义——用户真正要决定的是
// 「先吃哪一包」，所以只看最早到期的那批（和商品库卡片同口径）。
// 只有「快到期」才画：都还远着的时候画满屏进度条反而制造焦虑，
// 门槛跟清单页的临期筛选共用 store.soonDays（加载项配置里可调）。

/** 在库批次里最早到期的临期/过期批次；没有临期批次就不画进度条 */
const soonest = computed(() => {
  const limit = store.soonDays
  return (
    sku.value?.items?.find(
      (batch) =>
        !!batch.expire_on && isSoonExpire(batch.expire_on, limit),
    ) ?? null
  )
})

/** 2026-12-15 → 12-15，批次行上省宽度，手机上也不折行 */
function fmtMD(iso: string): string {
  return iso ? `${iso.slice(5, 7)}-${iso.slice(8, 10)}` : ''
}

/** 剩余天数的颜色档，和清单上的徽章同口径 */
function leftTone(expireOn: string): string {
  const days = daysLeft(expireOn)
  if (days === null) return 'muted'
  if (days < 0) return 'red'
  if (days <= 3) return 'orange'
  return 'green'
}

/** 记一次购买：购买日、到期日、数量都是这一批的，不是商品档案的 */
const buyOpen = ref(false)
const buyBusy = ref(false)
/** 弹层内的报错单独放：页面级 error 会被遮罩盖住，用户看不到 */
const buyError = ref('')
const buyForm = reactive({
  added_on: dateStr(0),
  expire_on: '',
  produced_on: '',
  qty: 1,
})

function openBuy() {
  if (!sku.value) return
  const days = sku.value.shelf_life_days
  buyForm.added_on = dateStr(0)
  // 到期日先按档案的保质期填上，用户照着包装改；0 表示档案没设保质期
  buyForm.expire_on = days > 0 ? dateStr(days) : ''
  buyForm.produced_on = ''
  buyForm.qty = 1
  buyError.value = ''
  buyOpen.value = true
  document.body.classList.add('buy-open')
}

function closeBuy() {
  buyOpen.value = false
  document.body.classList.remove('buy-open')
}

/** Esc 关弹层：桌面端顺手能用 */
function onBuyKey(event: KeyboardEvent) {
  if (event.key === 'Escape' && buyOpen.value) closeBuy()
}

onMounted(() => document.addEventListener('keydown', onBuyKey))
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onBuyKey)
  document.body.classList.remove('buy-open')
})

async function submitBuy() {
  const current = sku.value
  if (!current || buyBusy.value) return

  const qty = Number(buyForm.qty)
  if (!Number.isFinite(qty) || qty <= 0) {
    buyError.value = '数量要大于 0'
    return
  }
  if (buyForm.produced_on && buyForm.expire_on && buyForm.produced_on > buyForm.expire_on) {
    buyError.value = '生产日期不能晚于到期日'
    return
  }

  buyBusy.value = true
  buyError.value = ''
  try {
    await api.post<StockResult>(`/api/skus/${current.id}/stock`, {
      delta: 1,
      qty,
      added_on: buyForm.added_on,
      expire_on: buyForm.expire_on,
      produced_on: buyForm.produced_on,
    })
    // 和 adjust() 一样只回读整份商品：表单里可能还有没保存的档案改动
    const fresh = await api.get<Sku>(`/api/skus/${current.id}`)
    sku.value = fresh
    closeBuy()
    flash.value = `已记下 ${fmtQty(qty)} ${fresh.unit}`
    setTimeout(() => (flash.value = ''), 1800)
  } catch (e) {
    buyError.value = e instanceof Error ? e.message : '记录失败'
  } finally {
    buyBusy.value = false
  }
}


/**
 * 未保存保护：改档案也要填不少字段，误触返回不该白改。
 * tags 是数组，展开一份再序列化，避免快照跟着引用一起变。
 */
const guard = useUnsavedGuard(() => ({ ...form, tags: [...form.tags] }))
const { pending: leavePending, stay: cancelLeave, leave: confirmLeave } = guard

const qrUrl = computed(() => {
  if (!sku.value?.code) return ''
  const version = encodeURIComponent(sku.value.updated_at)
  return assetUrl(`/api/skus/${sku.value.id}/qr.svg?v=${version}`)
})

/** 保质期天数的实时提示：让用户知道入库时会算成哪天到期 */
const shelfHint = computed(() => {
  if (!form.shelf_life_days) return '0 表示不自动算到期日，入库时手动选'
  return `入库时按今天 + ${form.shelf_life_days} 天自动填到期日（${dateStr(form.shelf_life_days)}）`
})

// ---------------------------------------------------------------------------
// 主图
// ---------------------------------------------------------------------------
//
// 手机直出的照片动辄 4MB，直接传会让磁盘和加载都很难看。
// 所以先在浏览器里用 canvas 压到长边 1200、JPEG 质量 0.82（通常 100~250KB），
// 再上传。后端只负责存字节，不做图像处理——省掉 Pillow 这个依赖。

const fileInput = ref<HTMLInputElement | null>(null)
const imageBusy = ref(false)
const MAX_IMAGE_EDGE = 1200

function pickImage() {
  if (imageBusy.value) return
  fileInput.value?.click()
}

/**
 * 把用户选的图片压成 JPEG。
 *
 * createImageBitmap 带 imageOrientation: 'from-image'，否则 iPhone 竖拍的照片
 * 会被转 90 度（EXIF 里写明了方向，canvas 默认不认）。
 * 浏览器解不了这种格式（比如 HEIC）时返回 null，交给调用方提示。
 */
async function compressImage(file: Blob): Promise<Blob | null> {
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' })
    const scale = Math.min(1, MAX_IMAGE_EDGE / Math.max(bitmap.width, bitmap.height))
    const width = Math.max(1, Math.round(bitmap.width * scale))
    const height = Math.max(1, Math.round(bitmap.height * scale))
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const ctx = canvas.getContext('2d')
    if (!ctx) return null
    ctx.drawImage(bitmap, 0, 0, width, height)
    bitmap.close()
    return await new Promise<Blob | null>((resolve) =>
      canvas.toBlob((blob) => resolve(blob), 'image/jpeg', 0.82),
    )
  } catch {
    return null
  }
}

async function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const picked = input.files?.[0]
  if (!picked) return

  imageBusy.value = true
  error.value = ''
  try {
    // 先把字节读进内存再清空 input。
    // Chromium 在 input.value = '' 之后会让原来那个 File 的底层引用失效，
    // 之后再 canvas 解码就会报 ERR_BLOB_REFERENCED_FILE_UNAVAILABLE。
    // 清空本身还是必要的：同一张图删掉再选一次，不重置就不会触发 change。
    const raw = new Blob([await picked.arrayBuffer()], { type: picked.type })
    input.value = ''

    const blob = (await compressImage(raw)) ?? raw
    if (!/^image\/(jpeg|png|webp)$/.test(blob.type)) {
      error.value = '这张图浏览器打不开，换成 JPG / PNG 再试'
      return
    }
    const result = await api.upload<UploadResult>('/api/media', blob)
    // 只改表单里的路径，真正落库要点保存；这样点取消不会改到已有商品
    form.image = result.path
  } catch (e) {
    error.value = e instanceof Error ? e.message : '上传失败'
  } finally {
    imageBusy.value = false
  }
}

function clearImage() {
  form.image = ''
}

// ---------------------------------------------------------------------------
// 品牌
// ---------------------------------------------------------------------------

const brandOpen = ref(false)
const brandName = ref('')
const brandCategory = ref('')
const brandBusy = ref(false)
/** 第三方识别/扫码新建带来的品牌名：已有品牌直接选中，没有就展开新建表单预填 */
const pendingBrandName = ref('')

function applyPendingBrand() {
  const name = pendingBrandName.value.trim()
  if (!name) return
  const found = store.brands.find((b) => b.name.toLowerCase() === name.toLowerCase())
  if (found) {
    form.brand_id = found.id
    pendingBrandName.value = ''
    return
  }
  // 品牌库里还没有这个牌子：把「＋新建」表单展开填好，用户点保存即创建并选中
  brandOpen.value = true
  brandName.value = name
  brandCategory.value = ''
}

async function createBrand() {
  const name = brandName.value.trim()
  if (!name || brandBusy.value) return
  brandBusy.value = true
  error.value = ''
  try {
    const brand = await api.post<Brand>('/api/brands', {
      name,
      category: brandCategory.value,
    })
    await store.fetchBrands()
    form.brand_id = brand.id
    pendingBrandName.value = ''
    brandOpen.value = false
    brandName.value = ''
    brandCategory.value = ''
  } catch (e) {
    error.value = e instanceof Error ? e.message : '新建品牌失败'
  } finally {
    brandBusy.value = false
  }
}

/**
 * 新建品牌的分类候选：与「分类与位置」共用后端字典（store.categories），
 * 那边新建 / 改名 / 删除后这里跟着变；已有品牌上的旧分类兜底保留。
 */
const brandCategories = computed(() => {
  const list = store.categories.map((o) => o.name)
  const seen = new Set(list)
  for (const brand of store.brands) {
    if (brand.category && !seen.has(brand.category)) {
      seen.add(brand.category)
      list.push(brand.category)
    }
  }
  return list
})

// ---------------------------------------------------------------------------
// 标签
// ---------------------------------------------------------------------------

const tagInput = ref('')
const MAX_TAGS = 8

/** 已有标签里还没被选中的，做成「点一下就加」，免得每次都手打 */
const suggestTags = computed(() =>
  store.tags
    .map((t) => t.name)
    .filter((name) => !form.tags.includes(name))
    .slice(0, 6),
)

/**
 * 加一个标签。
 *
 * 可以直接敲新名字——后端会把没有的标签顺手建出来，
 * 所以这里不用先去侧栏建好再回来选。
 */
function addTag(raw?: string) {
  const name = (raw ?? tagInput.value).trim()
  if (!name) return
  if (raw === undefined) tagInput.value = ''
  if (form.tags.includes(name)) return
  if (name.length > 12) {
    error.value = '标签名最长 12 字'
    return
  }
  if (form.tags.length >= MAX_TAGS) {
    error.value = `最多 ${MAX_TAGS} 个标签`
    return
  }
  error.value = ''
  form.tags.push(name)
}

function removeTag(name: string) {
  form.tags = form.tags.filter((t) => t !== name)
}

async function load(id: number) {
  loading.value = true
  error.value = ''
  try {
    const data = await api.get<Sku>(`/api/skus/${id}`)
    sku.value = data
    Object.assign(form, {
      name: data.name,
      code: data.code,
      category: data.category,
      unit: data.unit || '件',
      location: data.location,
      group_id: data.group_id,
      brand_id: data.brand_id ?? 0,
      image: data.image ?? '',
      shelf_life_days: data.shelf_life_days,
      note: data.note,
      tags: [...(data.tags ?? [])],
    })
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    loading.value = false
    guard.markClean()
  }
}

onMounted(() => {
  void store.fetchGroups()
  void store.fetchTags()
  void store.fetchOptions()
  void store.fetchBrands().then(() => {
    if (pendingBrandName.value && !form.brand_id) applyPendingBrand()
  })
})

/**
 * 用 watch 而不是 onMounted 里直接 load：
 * /sku/new 保存后会 replace 到 /sku/:id，两条路由共用这个组件实例，
 * onMounted 不会再跑一次，二维码和库存就会是空的。
 */
watch(
  skuId,
  (id) => {
    if (id > 0) {
      pendingBrandName.value = ''
      void load(id)
      return
    }
    sku.value = null
    error.value = ''
    flash.value = ''
    const q = route.query
    const preset = typeof q.code === 'string' ? q.code.trim() : ''
    const presetName = typeof q.name === 'string' ? q.name.trim() : ''
    const presetCategory = typeof q.category === 'string' ? q.category.trim() : ''
    const presetUnit = typeof q.unit === 'string' ? q.unit.trim() : ''
    const presetBrand = typeof q.brand === 'string' ? q.brand.trim() : ''
    // /sku/1 → /sku/new 不会重建组件，表单是复用的：整份清空，
    // 否则新建页会带着上一个商品的名称、标签和保质期，很容易存错
    Object.assign(form, {
      name: presetName,
      code: preset ? preset.toUpperCase() : '',
      category: presetCategory,
      unit: presetUnit || '件',
      location: '',
      group_id: 0,
      brand_id: 0,
      image: '',
      shelf_life_days: 0,
      note: '',
      tags: [],
    })
    pendingBrandName.value = presetBrand
    if (presetBrand && store.brands.length) applyPendingBrand()
    guard.markClean()
  },
  { immediate: true },
)

/** 本地扫描到条码：条码框已由 v-model 写入，清掉之前残留的报错即可 */
function onLocalScanned(code: string) {
  form.code = code.toUpperCase()
  error.value = ''
}

/** 第三方识别成功：把识别到的名称 / 品类 / 单位 / 品牌填进表单 */
function onBarcodeLookupResult(res: BarcodeLookupResult) {
  const item = res.item
  if (!item) return
  if (item.name) form.name = item.name
  if (item.category) form.category = item.category
  if (item.unit) form.unit = item.unit
  if (item.brand) {
    pendingBrandName.value = item.brand
    applyPendingBrand()
  }
  error.value = ''
}

function validate(): boolean {
  if (!form.name.trim()) {
    error.value = '商品名称不能为空'
    return false
  }
  const code = form.code.trim().toUpperCase()
  if (code && !/^[A-Z0-9][A-Z0-9-]{1,31}$/.test(code)) {
    error.value = '商品条码只能是 2~32 位字母、数字或短横线'
    return false
  }
  const days = Number(form.shelf_life_days)
  if (!Number.isFinite(days) || days < 0) {
    error.value = '保质期天数要填 0 或正数'
    return false
  }
  return true
}

async function save() {
  error.value = ''
  if (!validate()) return

  const payload = {
    name: form.name.trim(),
    code: form.code.trim().toUpperCase(),
    category: form.category.trim(),
    unit: form.unit.trim() || '件',
    location: form.location.trim(),
    group_id: Number(form.group_id) || 0,
    brand_id: Number(form.brand_id) || 0,
    image: form.image,
    shelf_life_days: Number(form.shelf_life_days) || 0,
    note: form.note.trim(),
    tags: [...form.tags],
  }

  saving.value = true
  try {
    if (isEdit.value) {
      const updated = await api.patch<Sku>(`/api/skus/${skuId.value}`, payload)
      sku.value = { ...updated, items: sku.value?.items }
      guard.markClean()
      flash.value = '已保存'
      setTimeout(() => (flash.value = ''), 1800)
    } else {
      const created = await api.post<Sku>('/api/skus', payload)
      // 建完直接进详情：用户马上能看到二维码和入库按钮
      guard.markClean()
      await router.replace(`/sku/${created.id}`)
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : '保存失败'
  } finally {
    saving.value = false
  }
}

async function adjust(delta: 1 | -1) {
  const current = sku.value
  if (!current || busy.value) return
  if (delta === -1 && current.stock <= 0) return

  busy.value = true
  error.value = ''
  try {
    const res = await api.post<StockResult>(`/api/skus/${current.id}/stock`, { delta, qty: 1 })
    // 只刷新库存和批次，不整份 load()：表单里可能还有没保存的修改，
    // 整份回填会把用户刚改的名字 / 保质期悄悄冲掉
    const fresh = await api.get<Sku>(`/api/skus/${current.id}`)
    sku.value = fresh
    flash.value = delta === 1 ? `已入库 1 ${res.sku.unit}` : `已出库 1 ${res.sku.unit}`
    setTimeout(() => (flash.value = ''), 1800)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '操作失败'
  } finally {
    busy.value = false
  }
}

function remove() {
  if (!isEdit.value || removing.value) return
  pendingDelete.value = true
}

async function confirmRemove() {
  if (!isEdit.value || removing.value) return
  removing.value = true
  error.value = ''
  try {
    await api.del(`/api/skus/${skuId.value}`)
    pendingDelete.value = false
    guard.markClean()
    await router.replace('/skus')
  } catch (e) {
    error.value = e instanceof Error ? e.message : '删除失败'
    pendingDelete.value = false
  } finally {
    removing.value = false
  }
}

async function copyCode() {
  if (!sku.value) return
  try {
    await navigator.clipboard.writeText(sku.value.code)
    copied.value = true
    setTimeout(() => (copied.value = false), 1500)
  } catch {
    error.value = '复制失败，长按上面的码手动复制'
  }
}

function fmtQty(n: number): string {
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)))
}

function batchText(expireOn: string): string {
  const days = daysLeft(expireOn)
  if (days === null) return '未标日期'
  if (days < 0) return `过期 ${-days} 天`
  if (days === 0) return '今天到期'
  return `还剩 ${days} 天`
}

function goBack() {
  if (window.history.length > 1) router.back()
  else void router.replace('/skus')
}
</script>

<template>
  <section>
    <header class="page-head">
      <div class="page-head-left">
        <button class="back" type="button" aria-label="返回" @click="goBack">
          <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">
            <path d="M15 5 8 12l7 7" />
          </svg>
        </button>
        <div>
          <h1 class="title">{{ isEdit ? '商品' : '新建商品' }}</h1>
          <p class="subtitle">{{ isEdit ? '改完点保存' : '取名、定单位，条码用包装上的' }}</p>
        </div>
      </div>
      <button v-if="isEdit" class="btn btn-danger-text" type="button" @click="remove">
        删除
      </button>
    </header>

    <p v-if="loading" class="state">加载中…</p>

    <form v-else class="form" @submit.prevent="save">
      <!-- 编辑态才有二维码和库存：新建时还没有 id，也还没东西在库 -->
      <section v-if="isEdit && sku" class="form-section">
        <h2 class="form-section-title">商品条码</h2>
        <div class="form-group">
          <div v-if="sku.code" class="qr-row">
            <img class="qr-img" :src="qrUrl" :alt="`商品条码 ${sku.code}`" />
            <div class="qr-info">
              <p class="qr-code">{{ sku.code }}</p>
              <p class="qr-hint">包装条码就是它的唯一标识；扫这个二维码同样可以入库 +1、出库 −1</p>
              <button class="btn btn-ghost qr-copy" type="button" @click="copyCode">
                {{ copied ? '已复制' : '复制条码' }}
              </button>
            </div>
          </div>
          <p v-else class="field-hint">
            还没有条码。在下面的「商品条码」里填上包装条码，保存后这里会生成可打印的二维码。
          </p>
        </div>
      </section>

      <section v-if="isEdit && sku" class="form-section">
        <h2 class="form-section-title">库存</h2>
        <div class="form-group">
          <div class="stock-row">
            <p class="stock-value">
              {{ fmtQty(sku.stock) }}<span class="stock-unit">{{ sku.unit }}</span>
            </p>
            <div class="stock-btns">
              <button class="btn btn-primary" type="button" :disabled="busy" @click="openBuy">
                记录购买
              </button>
              <button class="btn" type="button" :disabled="busy || sku.stock <= 0" @click="adjust(-1)">
                −1
              </button>
            </div>
          </div>

          <!-- 只给最早到期的临期批次画进度条：几批混成一条平均值没有意义，
               离到期还远时画条也没用。门槛用设置里的临期天数。 -->
          <div v-if="soonest" class="batch-summary">
            <div class="batch-summary-row">
              <span class="batch-summary-label">临期批次</span>
              <span class="batch-summary-date">{{ fmtMD(soonest.expire_on) }}</span>
            </div>
            <ExpireBar
              :start="soonest.produced_on || soonest.added_on"
              :expire="soonest.expire_on"
            />
            <p class="batch-summary-hint">
              {{
                soonest.added_on
                  ? `${fmtMD(soonest.added_on)} 买的 ${fmtQty(soonest.qty)} ${soonest.unit}`
                  : `这批 ${fmtQty(soonest.qty)} ${soonest.unit}`
              }}<template v-if="soonest.produced_on"> · 生产 {{ fmtMD(soonest.produced_on) }}</template>
              · 共存 {{ sku.items?.length ?? 0 }} 批
            </p>
          </div>

          <div v-if="sku.items && sku.items.length" class="batch-list">
            <div
              v-for="batch in sku.items"
              :key="batch.id"
              class="batch"
              :class="{ 'is-soonest': soonest && batch.id === soonest.id }"
            >
              <span class="batch-main">
                <span class="batch-expire">
                  {{ batch.expire_on ? `${fmtMD(batch.expire_on)} 到期` : '未标到期' }}
                </span>
                <span class="batch-sub">
                  {{ batch.added_on ? `${fmtMD(batch.added_on)} 买` : '没记购买日' }}
                  · {{ fmtQty(batch.qty) }} {{ batch.unit }}
                  <template v-if="batch.produced_on"> · 生产 {{ fmtMD(batch.produced_on) }}</template>
                </span>
              </span>
              <span class="batch-left" :class="`tone-${leftTone(batch.expire_on)}`">
                <span v-if="soonest && batch.id === soonest.id" class="batch-tag">临期</span>
                {{ batchText(batch.expire_on) }}
              </span>
            </div>
          </div>
          <p v-else class="field-hint">当前没有在库批次，点「记录购买」加第一批</p>
        </div>
      </section>

      <section class="form-section">
        <div class="form-group">
          <label class="field">
            <span class="field-label">名称 <em>*</em></span>
            <input v-model="form.name" type="text" maxlength="80" placeholder="比如：全脂牛奶" />
          </label>

          <div class="field">
            <span class="field-label">商品条码</span>
            <input
              v-model="form.code"
              type="text"
              maxlength="32"
              autocapitalize="characters"
              inputmode="numeric"
              placeholder="包装上的条码，如 6901234567890"
            />
            <span class="field-hint">
              统一用包装条码识别商品，不再自动生成码；没有条码的商品可以留空
            </span>
            <BarcodeLookup
              v-model:barcode="form.code"
              @result="onBarcodeLookupResult"
              @scanned="onLocalScanned"
            />
          </div>

          <div class="field">
            <span class="field-label">品牌</span>
            <div class="brand-row">
              <select v-model.number="form.brand_id" class="brand-select" aria-label="品牌">
                <option :value="0">无品牌</option>
                <option v-for="b in store.brands" :key="b.id" :value="b.id">
                  {{ b.category ? `${b.category} · ` : '' }}{{ b.name }}
                </option>
              </select>
              <button class="btn btn-ghost" type="button" @click="brandOpen = !brandOpen">
                {{ brandOpen ? '收起' : '＋ 新建' }}
              </button>
            </div>

            <div v-if="brandOpen" class="brand-new">
              <input v-model="brandName" type="text" maxlength="24" placeholder="品牌名，如 伊利" />
              <select v-model="brandCategory" aria-label="品牌分类">
                <option value="">未分类</option>
                <option v-for="c in brandCategories" :key="c" :value="c">{{ c }}</option>
              </select>
              <button
                class="btn btn-primary"
                type="button"
                :disabled="brandBusy || !brandName.trim()"
                @click="createBrand"
              >
                保存
              </button>
            </div>

            <span class="field-hint">
              品牌按分类归拢，左侧栏点品牌就能筛出它家的商品；留空就是无品牌
            </span>
          </div>

          <!-- 商品只按「分组」归类，不再单独填「分类」，免得和分组搞混。
               历史 category 仍存在档案里，不在这里编辑。 -->
          <label class="field">
            <span class="field-label">单位</span>
            <select v-model="form.unit">
              <option v-for="u in unitOptions" :key="u" :value="u">{{ u }}</option>
              <!-- 老数据里可能有不在清单里的单位（比如「公斤」），留着别丢 -->
              <option v-if="!unitOptions.includes(form.unit)" :value="form.unit">
                {{ form.unit }}（旧值）
              </option>
            </select>
          </label>

          <div class="field-row">
            <div class="field field-grow">
              <span class="field-label">位置</span>
              <OptionPicker
                v-model="form.location"
                kind="location"
                label="位置"
                empty-label="不填"
              />
            </div>
            <label class="field field-grow">
              <span class="field-label">分组</span>
              <select v-model.number="form.group_id">
                <option :value="0">未分组</option>
                <option v-for="g in store.groups" :key="g.id" :value="g.id">{{ g.name }}</option>
              </select>
            </label>
          </div>
        </div>
      </section>

      <section class="form-section">
        <h2 class="form-section-title">主图</h2>
        <div class="form-group">
          <div class="image-picker">
            <button
              v-if="form.image"
              class="image-thumb"
              type="button"
              :disabled="imageBusy"
              aria-label="更换主图"
              @click="pickImage"
            >
              <img :src="assetUrl(form.image)" alt="商品主图" />
              <span v-if="imageBusy" class="image-mask">上传中…</span>
            </button>
            <button
              v-else
              class="image-empty"
              type="button"
              :disabled="imageBusy"
              @click="pickImage"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <rect x="3" y="5" width="18" height="14" rx="2.5" />
                <circle cx="9" cy="10" r="1.6" />
                <path d="m4.5 17 4.8-4.6 3.2 3 2.4-2.2 4.6 3.8" />
              </svg>
              <span>{{ imageBusy ? '上传中…' : '加一张图' }}</span>
            </button>

            <div class="image-actions">
              <div class="image-btns">
                <button class="btn btn-ghost" type="button" :disabled="imageBusy" @click="pickImage">
                  {{ form.image ? '换一张' : '选图片' }}
                </button>
                <button
                  v-if="form.image"
                  class="btn btn-danger-text"
                  type="button"
                  :disabled="imageBusy"
                  @click="clearImage"
                >
                  删除
                </button>
              </div>
              <p class="field-hint">拍照或从相册选，会自动压到长边 1200px 再传</p>
            </div>

            <!-- 隐藏的原生文件选择：样式统一由上面的按钮控制，accept 限定图片 -->
            <input
              ref="fileInput"
              class="image-input"
              type="file"
              accept="image/*"
              @change="onFileChange"
            />
          </div>
        </div>
      </section>

      <section class="form-section">
        <h2 class="form-section-title">标签</h2>
        <div class="form-group">
          <div class="tag-picker">
            <span v-for="t in form.tags" :key="t" class="tag-chip is-on">
              {{ t }}
              <button
                class="tag-x"
                type="button"
                :aria-label="`移除标签 ${t}`"
                @click="removeTag(t)"
              >
                ×
              </button>
            </span>
            <input
              v-model="tagInput"
              class="tag-input"
              type="text"
              maxlength="12"
              placeholder="加标签，回车"
              @keydown.enter.prevent="addTag()"
            />
          </div>
          <div v-if="suggestTags.length" class="tag-suggest">
            <button
              v-for="t in suggestTags"
              :key="t"
              class="tag-chip"
              type="button"
              @click="addTag(t)"
            >
              ＋ {{ t }}
            </button>
          </div>
          <span class="field-hint">
            最多 8 个，新名字会自动建成标签，之后左侧栏点它就能筛商品
          </span>
        </div>
      </section>

      <section class="form-section">
        <h2 class="form-section-title">保质期</h2>
        <div class="form-group">
          <label class="field">
            <span class="field-label">默认保质期（天）</span>
            <input v-model.number="form.shelf_life_days" type="number" min="0" step="1" inputmode="numeric" />
            <span class="field-hint">{{ shelfHint }}</span>
          </label>
        </div>
      </section>

      <section class="form-section">
        <h2 class="form-section-title">备注</h2>
        <div class="form-group">
          <label class="field">
            <textarea v-model="form.note" rows="3" maxlength="200" placeholder="开封后 3 天内喝完…" />
          </label>
        </div>
      </section>

      <p v-if="flash" class="state">{{ flash }}</p>
      <p v-if="error" class="state state-error">{{ error }}</p>
    </form>

    <div v-if="!loading" class="form-bar">
      <button class="btn" type="button" @click="goBack">取消</button>
      <button class="btn btn-primary" type="button" :disabled="saving" @click="save">
        {{ saving ? '保存中…' : '保存' }}
      </button>
    </div>

    <!-- 记一次购买：日期属于「这一批」，不是商品档案的。
         类名用 buy- 前缀，别复用 .sheet（打印标签网格占用了它，会塌成两列）。 -->
    <Teleport to="body">
      <div v-if="buyOpen" class="buy-mask" role="presentation" @click.self="closeBuy">
        <div class="buy-sheet" role="dialog" aria-modal="true" aria-labelledby="buy-title">
          <p id="buy-title" class="buy-title">记一次购买</p>
          <p class="buy-desc">
            每买一次就记一批。同一样东西买过几回就有几条，日期各算各的。
          </p>

          <label class="field">
            <span class="field-label">购买日期</span>
            <input v-model="buyForm.added_on" type="date" />
          </label>

          <div class="buy-row">
            <label class="field">
              <span class="field-label">到期日</span>
              <input v-model="buyForm.expire_on" type="date" />
            </label>
            <label class="field">
              <span class="field-label">数量</span>
              <input v-model.number="buyForm.qty" type="number" min="0.01" step="1" />
            </label>
          </div>

          <label class="field">
            <span class="field-label">生产日期（选填）</span>
            <input v-model="buyForm.produced_on" type="date" />
          </label>

          <p class="buy-hint">
            到期日不填就显示「未标到期」；填了生产日期，进度条按真实保质期算，否则从购买日起算。
          </p>

          <p v-if="buyError" class="buy-error">{{ buyError }}</p>

          <div class="buy-actions">
            <button class="btn" type="button" :disabled="buyBusy" @click="closeBuy">取消</button>
            <button class="btn btn-primary" type="button" :disabled="buyBusy" @click="submitBuy">
              {{ buyBusy ? '记录中…' : '记下这一批' }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>

    <!-- 离开确认：档案改到一半点返回 / 取消时拦一下 -->
    <ConfirmDialog
      :open="leavePending"
      title="放弃未保存的修改？"
      desc="这个商品这次的改动不会保留。已经保存过的内容不受影响。"
      confirm-text="放弃离开"
      cancel-text="继续编辑"
      danger
      @cancel="cancelLeave"
      @confirm="confirmLeave"
    />

    <!-- 删除确认：不用 window.confirm，预览面板里可能被拦掉 -->
    <ConfirmDialog
      :open="pendingDelete"
      :title="`删除商品「${form.name || '这个商品'}」？`"
      desc="归档的历史批次和流水会保留，但会脱离这个商品。删掉后要重新建档才能再扫码入库。"
      confirm-text="删除"
      danger
      :busy="removing"
      @cancel="pendingDelete = false"
      @confirm="confirmRemove"
    />
  </section>
</template>
