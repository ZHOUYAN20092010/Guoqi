<!--
  录入 / 编辑页（同一个组件，两种模式）。

  路由：
  - /item/new            新建；支持 ?barcode=xxx，进来先查本地历史自动回填
  - /item/:id            编辑；数据来自 GET /api/items/{id}

  【为什么新建和编辑合在一起】
  字段完全一样，拆成两个文件只会让校验规则和表单布局写两遍。

  【加一个字段】这里要改三处：
  1. FormState 接口 + form 的初始值；
  2. loadItem() 里的 Object.assign；
  3. save() 里的 payload。
  别忘了后端 db.SCHEMA / repository.COLUMNS / service._clean()（见 README 场景 1）。

  【改快速到期按钮】改 quickDates 数组，days 是相对今天的天数。

  【到期有两种填法】dateMode：
  - expire：只填到期日（默认，包装上通常只印这个）；
  - range ：生产日期 → 到期日，进度条按真实保质期算。
  切换不销毁已填的值，但保存时只按当前模式带 produced_on——
  否则用户切回「只填到期日」后，那个偷偷留着的老日期会一直影响进度。

  【注意日期口径】dateStr() 用的是本地时间，不要换成 toISOString()，
  那会在早上 8 点前算错一天（和后端 service.today_str 对齐）。
-->
<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import { dateStr, daysLeft, expireProgress, quickDates, unitOptions } from '@/data/options'
import { useUnsavedGuard } from '@/composables/useUnsavedGuard'
import { useItemsStore } from '@/stores/items'
import type { Item, ItemStatus } from '@/types'

import ConfirmDialog from '@/components/ConfirmDialog.vue'
import ExpireBar from '@/components/ExpireBar.vue'
import OptionPicker from '@/components/OptionPicker.vue'

const route = useRoute()
const router = useRouter()
const store = useItemsStore()

/** 路径里的 id。0 表示新建。 */
const itemId = computed(() => {
  const raw = route.params.id
  const id = Number(Array.isArray(raw) ? raw[0] : raw)
  return Number.isInteger(id) && id > 0 ? id : 0
})
const isEdit = computed(() => itemId.value > 0)

interface FormState {
  name: string
  qty: number
  unit: string
  category: string
  location: string
  /** 食材：只能从食材表里选，0 = 未归类（食记只能按名称兜底） */
  ingredient_id: number
  group_id: number
  expire_on: string
  produced_on: string
  /** 添加日期：只填到期日时的进度起点，默认今天，可改成实际买入日 */
  added_on: string
  barcode: string
  note: string
  status: ItemStatus
}

const form = reactive<FormState>({
  name: '',
  qty: 1,
  unit: '件',
  category: '',
  location: '',
  ingredient_id: 0,
  group_id: 0,
  expire_on: '',
  produced_on: '',
  added_on: dateStr(0),
  barcode: '',
  note: '',
  status: 'active',
})

/**
 * 食材下拉按大类分组。食材表可能有几十项，平铺的话用户得从头扫到底。
 * 顺序用 store.ingredientKinds（后端固定顺序），不按中文名排。
 */
const ingredientGroups = computed(() => {
  const order = store.ingredientKinds
  return order
    .map((kind) => ({
      kind,
      label: kind || '未分类',
      items: store.ingredients.filter((item) => item.kind === kind),
    }))
    .filter((group) => group.items.length > 0)
})

// ---------------------------------------------------------------------------
// 批次列表（含当前批）
// ---------------------------------------------------------------------------
//
// 商品录入按名称归并到同一商品档案（后端 create_item 里做），每次录入各算
// 一批、日期各自独立。编辑页把该商品的全部批次列出来（包括正在编辑的这条，
// 漏了当前批用户就会觉得"明明录了三批只显示两批"），按添加时间编上批次1、
// 批次2……最早买的是批次1。每批右侧直接改状态、下面画自己的进度条。
//
// 已有档案的批次走 /api/skus/{id}?batches=all（连吃掉/扔掉的历史批也带上，
// 不然中间吃掉一批编号就断了）；没有档案的老散装数据（sku_id=0）按名称粗查
// /api/items?filter=all，前端再按名称精确滤一遍。
const batches = ref<Item[]>([])
const batchSku = ref<{ id: number; name: string } | null>(null)
const batchLoading = ref(false)
/** 正在改状态的批次 id，胶囊上禁用防止连点 */
const batchStatusBusy = ref(0)

interface BatchRow extends Item {
  /** 按添加时间排出来的批次号，从 1 起 */
  no: number
}

/** 添加日期口径：老数据没记 added_on 就退回 created_at 的日期部分 */
function batchAdded(item: Item): string {
  return item.added_on || item.created_at.slice(0, 10)
}

/** 全部批次按添加时间升序编号；同一天买的按 id 稳定排序 */
const batchRows = computed<BatchRow[]>(() =>
  [...batches.value]
    .sort((a, b) => {
      const da = batchAdded(a)
      const db = batchAdded(b)
      if (da !== db) return da < db ? -1 : 1
      return a.id - b.id
    })
    .map((b, i) => ({ ...b, no: i + 1 })),
)

/** 2026-12-15 → 12-15，和商品档案页同款 */
function fmtMD(iso: string): string {
  return iso ? `${iso.slice(5, 7)}-${iso.slice(8, 10)}` : ''
}

/** 剩余天数：日期口径统一走 options.daysLeft */
function batchLeft(expireOn: string): string {
  if (!expireOn) return '未标到期'
  const days = daysLeft(expireOn)
  if (days === null) return '未标到期'
  if (days < 0) return `过期 ${-days} 天`
  if (days === 0) return '今天到期'
  return `还剩 ${days} 天`
}

async function loadBatches(item: Item) {
  batches.value = []
  batchSku.value = null
  if (!item.name) return
  batchLoading.value = true
  try {
    if (item.sku_id > 0) {
      const sku = await api.get<{ id: number; name: string; items?: Item[] }>(
        `/api/skus/${item.sku_id}?batches=all`,
      )
      batchSku.value = { id: sku.id, name: sku.name }
      batches.value = sku.items ?? []
    } else {
      // 老散装数据没有档案：按名称查（filter=all 连吃掉/扔掉也拉），再精确滤同名
      const all = await api.get<Item[]>(`/api/items?filter=all&q=${encodeURIComponent(item.name)}`)
      batches.value = all.filter((b) => b.name === item.name)
    }
  } catch {
    // 辅助信息，拉不到就当没有，别挡住主表单
  } finally {
    batchLoading.value = false
  }
}

/** 切到同商品另一批：先清守卫快照再跳，否则未保存改动会被确认框拦住 */
async function editBatch(batch: Item) {
  guard.markClean()
  await router.replace(`/item/${batch.id}`)
}

/** 批次右侧的状态胶囊：当前批跟着主表单走（点保存才落库），其它批点了立即生效 */
function setBatchStatus(row: BatchRow, status: ItemStatus) {
  if (row.id === itemId.value) {
    form.status = status
    return
  }
  if (batchStatusBusy.value) return
  batchStatusBusy.value = row.id
  error.value = ''
  api
    .patch<Item>(`/api/items/${row.id}`, { status })
    .then((updated) => {
      // 原地替换这一条，不整表重拉，避免列表闪一下
      const i = batches.value.findIndex((b) => b.id === row.id)
      if (i >= 0) batches.value[i] = updated
      flash(`批次${row.no}已改为「${statusTabs.find((s) => s.key === status)?.label ?? status}」`)
    })
    .catch((e) => {
      error.value = e instanceof Error ? e.message : '状态修改失败'
    })
    .finally(() => {
      batchStatusBusy.value = 0
    })
}

/**
 * 到期时间的两种填法：
 * - expire：只知道到期日（包装上通常只印这个），进度条起点退回入库日；
 * - range ：生产日期 → 到期日，进度条按真实保质期算。
 * 切换只影响「保存时要不要带 produced_on」，不销毁已填的值。
 */
const dateMode = ref<'expire' | 'range'>('expire')
/** 没填生产日期时的起点：新建 = 今天，编辑 = 这条的入库日 */
const baseStart = ref(dateStr(0))

/**
 * 未保存保护：录入要点十来下，误触返回 / 刷新不该白填。
 * 快照带上 dateMode——只切「只填到期日 / 生产→到期」也算改动。
 */
const guard = useUnsavedGuard(() => ({ ...form, dateMode: dateMode.value }))
const { pending: leavePending, stay: cancelLeave, leave: confirmLeave } = guard

const loading = ref(false)
const saving = ref(false)
const removing = ref(false)
const error = ref('')
const hint = ref('')
/** 删除确认弹层。不用 window.confirm：预览面板 / iframe 里可能被拦掉 */
const pendingDelete = ref(false)
/** 删除后的撤销窗口，left 是剩余秒数；到 0 就回清单 */
const undo = ref<{ trashId: number; left: number } | null>(null)
let undoTimer: number | null = null
/** 撤销成功后的短提示，2 秒淡出 */
const notice = ref('')
let noticeTimer: number | null = null

function flash(text: string) {
  notice.value = text
  if (noticeTimer !== null) window.clearTimeout(noticeTimer)
  noticeTimer = window.setTimeout(() => {
    notice.value = ''
    noticeTimer = null
  }, 2200)
}
/** 条码默认折叠；一旦有值（编辑旧数据、或扫码进来）就展开，别让用户猜。 */
const barcodeOpen = ref(false)

/** 单位和快速日期在 @/data/options；分类、位置由后端字典给候选（见 OptionPicker） */

const statusTabs: { key: ItemStatus; label: string }[] = [
  { key: 'active', label: '在库' },
  { key: 'used', label: '吃掉' },
  { key: 'tossed', label: '扔掉' },
]

// ---------------------------------------------------------------------------
// 日期
// ---------------------------------------------------------------------------

/** 录入时的进度预览：区间模式用生产日期，只填到期日用添加日期 */
const preview = computed(() =>
  expireProgress(
    dateMode.value === 'range' ? form.produced_on : form.added_on || baseStart.value,
    form.expire_on,
  ),
)

/** 到期日下方的实时提示：让用户在保存前就知道这条会在清单里显示成什么。 */
const expireHint = computed(() => {
  if (!form.expire_on) return '不填也行，清单里会显示「未标日期」'
  if (dateMode.value === 'range' && form.produced_on && form.produced_on > form.expire_on) {
    return '生产日期不能晚于到期日'
  }
  const p = preview.value
  if (!p) return '日期格式不对'
  const base = p.days < 0 ? `已过期 ${-p.days} 天` : p.days === 0 ? '今天到期' : `还剩 ${p.days} 天`
  return dateMode.value === 'range' && form.produced_on ? `${base}（保质期 ${p.total} 天）` : base
})

function setDateMode(next: 'expire' | 'range') {
  dateMode.value = next
  // 切到区间时给个起点，比留空好填；用户看到不对手改就行
  if (next === 'range' && !form.produced_on) form.produced_on = baseStart.value
}

// ---------------------------------------------------------------------------
// 读写
// ---------------------------------------------------------------------------

async function loadItem(id: number) {
  loading.value = true
  error.value = ''
  try {
    const item = await api.get<Item>(`/api/items/${id}`)
    Object.assign(form, {
      name: item.name,
      qty: item.qty,
      unit: item.unit || '件',
      category: item.category,
      location: item.location,
      ingredient_id: item.ingredient_id || 0,
      group_id: item.group_id,
      expire_on: item.expire_on,
      produced_on: item.produced_on || '',
      // 老数据没有 added_on（后端迁移会用 created_at 回填），这里再兜一层
      added_on: item.added_on || item.created_at.slice(0, 10),
      barcode: item.barcode,
      note: item.note,
      status: item.status,
    })
    // 有生产日期的旧记录直接进区间模式，否则保持「只填到期日」
    dateMode.value = item.produced_on ? 'range' : 'expire'
    if (item.created_at) baseStart.value = item.created_at.slice(0, 10)
    barcodeOpen.value = Boolean(item.barcode)
    // 该商品全部批次（含当前批），编辑时并排给用户看（辅助信息，失败不影响主表单）
    void loadBatches(item)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    loading.value = false
    // 回填完就是干净状态，此后任何改动都该被拦
    guard.markClean()
  }
}

/**
 * 扫码进来时的回填：先查本地历史，同一件商品第二次扫就自动填好。
 * 查不到不报错——用户照样可以手填，只是少了点便利。
 */
async function prefillByBarcode(barcode: string) {
  form.barcode = barcode
  barcodeOpen.value = true
  try {
    const found = await api.get<{
      source: string
      name?: string
      category?: string
      unit?: string
      location?: string
    }>(`/api/lookup?barcode=${encodeURIComponent(barcode)}`)

    if (found.source === 'local') {
      form.name = found.name ?? ''
      form.category = found.category ?? ''
      form.unit = found.unit || '件'
      form.location = found.location ?? ''
      hint.value = '已按历史记录填好，核对一下到期日'
    } else {
      hint.value = '这个条码还没有历史记录，填一下名称和到期日'
    }
  } catch {
    hint.value = '回填失败，手动填也可以'
  } finally {
    // 扫码带过来的名字 / 分类算预填，不该一进页面就提示「有未保存修改」
    guard.markClean()
  }
}

// ---------------------------------------------------------------------------
// 名称联想：输入名字时按已有商品档案补全大概率相同的属性
// ---------------------------------------------------------------------------

/** 联想结果只要补全要用的字段，库存统计那些重列不拉 */
interface SkuSuggest {
  id: number
  name: string
  code: string
  category: string
  unit: string
  location: string
  group_id: number
  ingredient_id: number
  shelf_life_days: number
}

const suggests = ref<SkuSuggest[]>([])
const suggestOpen = ref(false)
let suggestTimer: number | null = null

function onNameBlur() {
  // 稍等再收起，让选项的点击先落地（mousedown.prevent 已挡焦点转移，这里是兜底）
  window.setTimeout(() => {
    suggestOpen.value = false
  }, 150)
}

function onNameInput() {
  // 只在新录入时联想；编辑旧记录改名是修正错字，弹补全反而添乱
  if (isEdit.value) return
  if (suggestTimer !== null) window.clearTimeout(suggestTimer)
  const q = form.name.trim()
  if (!q) {
    suggests.value = []
    suggestOpen.value = false
    return
  }
  // 打字有停顿才发请求，每敲一个字打一次后端太吵
  suggestTimer = window.setTimeout(async () => {
    try {
      const list = await api.get<SkuSuggest[]>(
        `/api/skus/suggest?q=${encodeURIComponent(q)}`,
      )
      // 前缀命中的排前面：打「OO」想找的是 OO 薯片，不是 PB 薯片
      const lower = q.toLowerCase()
      list.sort(
        (a, b) =>
          Number(!a.name.toLowerCase().startsWith(lower)) -
          Number(!b.name.toLowerCase().startsWith(lower)),
      )
      suggests.value = list
      suggestOpen.value = list.length > 0
    } catch {
      // 联想是锦上添花，挂了就当没有
      suggests.value = []
      suggestOpen.value = false
    }
  }, 250)
}

/** 选中联想项：名称整条补上（打「薯片」选中后就是「PB薯片」），
 * 再补齐大概率相同的属性；日期数量不动，这一批的日期得自己填 */
function pickSuggest(s: SkuSuggest) {
  form.name = s.name
  form.category = s.category
  form.unit = s.unit || '件'
  form.location = s.location
  form.group_id = s.group_id
  form.ingredient_id = s.ingredient_id
  suggests.value = []
  suggestOpen.value = false
  hint.value = `已按「${s.name}」补好名称和位置这些，核对一下日期`
}

onMounted(() => {
  // 分组下拉的数据；失败也不影响填表，只是选项少
  void store.fetchGroups()
  // 食材下拉：表是手动维护的，拉不到就只剩「未归类」，保存本身不受影响
  void store.fetchIngredients()

  if (isEdit.value) {
    void loadItem(itemId.value)
    return
  }
  const barcode = typeof route.query.barcode === 'string' ? route.query.barcode.trim() : ''
  if (barcode) void prefillByBarcode(barcode)
})

function validate(): boolean {
  if (!form.name.trim()) {
    error.value = '名称不能为空'
    return false
  }
  const qty = Number(form.qty)
  if (!Number.isFinite(qty) || qty < 0) {
    error.value = '数量要填 0 或正数'
    return false
  }
  // 后端也会挡一次，但前后端各说一遍用户才能立刻看到是哪两个日期打架
  if (
    dateMode.value === 'range' &&
    form.produced_on &&
    form.expire_on &&
    form.produced_on > form.expire_on
  ) {
    error.value = '生产日期不能晚于到期日'
    return false
  }
  return true
}

async function save() {
  error.value = ''
  if (!validate()) return

  // 只送表单里有的字段；status 在新建时也带上，让后端不用猜
  const payload = {
    name: form.name.trim(),
    barcode: form.barcode.trim(),
    category: form.category.trim(),
    location: form.location.trim(),
    // 食材只发 id：名称由后端 join，改了食材名所有记录自动跟着变
    ingredient_id: Number(form.ingredient_id) || 0,
    unit: form.unit.trim() || '件',
    qty: Number(form.qty),
    group_id: Number(form.group_id) || 0,
    expire_on: form.expire_on,
    // 只填到期日时明确发空串：切换过模式但没保存的那份生产日期不该偷偷写进去
    produced_on: dateMode.value === 'range' ? form.produced_on : '',
    // 添加日期一直带上：区间模式下它是兜底起点，只填到期日时它就是进度起点
    added_on: form.added_on,
    note: form.note.trim(),
    status: form.status,
  }

  saving.value = true
  try {
    if (isEdit.value) {
      await api.patch<Item>(`/api/items/${itemId.value}`, payload)
    } else {
      await api.post<Item>('/api/items', payload)
      // 新建后回清单，并切到「在库」，否则当前筛选是过期/吃掉时会看不到刚录的这条
      store.filter = 'active'
    }
    guard.markClean()
    await router.replace('/')
  } catch (e) {
    error.value = e instanceof Error ? e.message : '保存失败'
  } finally {
    saving.value = false
  }
}

function stopUndoTimer() {
  if (undoTimer !== null) {
    window.clearInterval(undoTimer)
    undoTimer = null
  }
}

/** 撤销窗口结束：回清单。清掉计时器，别让它在别的页面继续跑 */
function leaveAfterDelete() {
  stopUndoTimer()
  undo.value = null
  guard.markClean()
  void router.replace('/')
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
    const res = await api.del<{ trash_id: number; name: string }>(`/api/items/${itemId.value}`)
    pendingDelete.value = false
    // 删完先别跳：给 5 秒反悔时间，误删不用重新录一遍
    undo.value = { trashId: res.trash_id, left: 5 }
    stopUndoTimer()
    undoTimer = window.setInterval(() => {
      if (!undo.value) return
      undo.value.left -= 1
      if (undo.value.left <= 0) leaveAfterDelete()
    }, 1000)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '删除失败'
    pendingDelete.value = false
  } finally {
    removing.value = false
  }
}

async function undoRemove() {
  if (!undo.value) return
  const { trashId } = undo.value
  stopUndoTimer()
  try {
    const back = await api.post<{ id: number; name: string }>(`/api/trash/${trashId}/restore`)
    undo.value = null
    // 原 id 一般会保留；万一被占用后端会换新 id，地址跟着换
    if (back.id !== itemId.value) await router.replace(`/item/${back.id}`)
    await loadItem(back.id)
    flash(`已恢复「${back.name}」`)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '撤销失败'
    undo.value = null
    guard.markClean()
    void router.replace('/')
  }
}

function goBack() {
  // 直接打开链接时没有上一页，回退会退出应用，所以兜底回清单
  if (window.history.length > 1) router.back()
  else void router.replace('/')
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
          <h1 class="title">{{ isEdit ? '编辑' : '商品录入' }}</h1>
          <p class="subtitle">{{ isEdit ? '改完点保存' : '名称必填，其余可以留空' }}</p>
        </div>
      </div>
      <button v-if="isEdit && !undo" class="btn btn-danger-text" type="button" @click="remove">
        删除
      </button>
    </header>

    <p v-if="loading" class="state">加载中…</p>

    <form v-else class="form" @submit.prevent="save">
      <section class="form-section">
        <div class="form-group">
          <div class="field field-name">
            <span class="field-label">名称 <em>*</em></span>
            <input
              v-model="form.name"
              type="text"
              maxlength="80"
              placeholder="比如：全脂牛奶"
              enterkeyhint="done"
              @input="onNameInput"
              @blur="onNameBlur"
            />
            <!-- 名称联想：库里已有相近商品时下拉提示，选中自动补全大概率相同的属性 -->
            <ul
              v-if="suggestOpen && suggests.length"
              class="name-suggest"
              role="listbox"
              aria-label="已有商品联想"
            >
              <li v-for="s in suggests" :key="s.id">
                <button type="button" class="ns-item" @mousedown.prevent="pickSuggest(s)">
                  <span class="ns-name">{{ s.name }}</span>
                  <span class="ns-meta">
                    {{ s.unit }}<template v-if="s.location"> · {{ s.location }}</template>
                  </span>
                </button>
              </li>
            </ul>
          </div>

          <div class="field-row">
            <label class="field field-grow">
              <span class="field-label">数量</span>
              <input v-model.number="form.qty" type="number" min="1" step="1" inputmode="numeric" />
            </label>
            <label class="field field-grow">
              <span class="field-label">单位</span>
              <!-- 和商品档案页一致：只能选，不许手打。同一个东西写「盒」又写「合」，
                   统计里就变成两种单位了 -->
              <select v-model="form.unit">
                <option v-for="u in unitOptions" :key="u" :value="u">{{ u }}</option>
                <option v-if="!unitOptions.includes(form.unit)" :value="form.unit">
                  {{ form.unit }}（旧值）
                </option>
              </select>
            </label>
          </div>

          <!-- 商品只按「分组」归类，不再单独填「分类」：两个维度容易混。
               历史 category 数据保留在库里，不在这里编辑，也不影响统计口径。 -->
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

          <div class="field">
            <span class="field-label">食材</span>
            <!-- 只能选，不许手打：多一个「鲜鸡蛋」这种同义词，食记就会判成缺料 -->
            <select v-model.number="form.ingredient_id" aria-label="食材">
              <option :value="0">未归类</option>
              <optgroup
                v-for="group in ingredientGroups"
                :key="group.kind || 'none'"
                :label="group.label"
              >
                <option v-for="ing in group.items" :key="ing.id" :value="ing.id">
                  {{ ing.name }}
                </option>
              </optgroup>
            </select>
            <span class="field-hint">
              食记按食材判断哪些菜能做；表里没有的先去
              <RouterLink class="link" to="/ingredients">食材管理</RouterLink> 加
            </span>
          </div>
        </div>
      </section>

      <section class="form-section">
        <h2 class="form-section-title">到期</h2>
        <div class="form-group">
          <div class="field">
            <span class="field-label">怎么填</span>
            <div class="segmented" role="tablist" aria-label="到期时间录入方式">
              <button
                class="chip"
                type="button"
                role="tab"
                :aria-selected="dateMode === 'expire'"
                :class="{ 'is-active': dateMode === 'expire' }"
                @click="setDateMode('expire')"
              >
                只填到期日
              </button>
              <button
                class="chip"
                type="button"
                role="tab"
                :aria-selected="dateMode === 'range'"
                :class="{ 'is-active': dateMode === 'range' }"
                @click="setDateMode('range')"
              >
                生产日 → 到期日
              </button>
            </div>
            <span class="field-hint">
              {{
                dateMode === 'range'
                  ? '两个日期都填，清单里按保质期画进度条'
                  : '包装上只有到期日就选这个，进度从添加日期算起'
              }}
            </span>
          </div>

          <label v-if="dateMode === 'range'" class="field">
            <span class="field-label">生产日期</span>
            <input
              v-model="form.produced_on"
              type="date"
              :max="form.expire_on || undefined"
            />
          </label>

          <!-- 只填到期日时，进度条得有个起点：默认今天，买了好几天才补录就改一下 -->
          <label v-else class="field">
            <span class="field-label">添加日期</span>
            <input v-model="form.added_on" type="date" :max="form.expire_on || dateStr(0)" />
            <span class="field-hint">进度从这天算到到期日，默认今天</span>
          </label>

          <div class="field">
            <span class="field-label">到期日</span>
            <input
              v-model="form.expire_on"
              type="date"
              :min="dateMode === 'range' ? form.produced_on || undefined : undefined"
            />
            <div class="chips chips-wrap">
              <button
                v-for="q in quickDates"
                :key="q.label"
                class="chip chip-sm"
                type="button"
                @click="form.expire_on = dateStr(q.days)"
              >
                {{ q.label }}
              </button>
              <button
                v-if="form.expire_on"
                class="chip chip-sm"
                type="button"
                @click="form.expire_on = ''"
              >
                清除
              </button>
            </div>
            <span class="field-hint">{{ expireHint }}</span>
          </div>

          <!-- 保存前就能看到清单里那条进度条，省得回首页再看一遍 -->
          <div v-if="form.expire_on" class="field">
            <span class="field-label">保质期进度</span>
            <ExpireBar
              :start="dateMode === 'range' ? form.produced_on : form.added_on || baseStart"
              :expire="form.expire_on"
            />
          </div>
        </div>
      </section>

      <!-- 该商品的全部批次（含正在编辑的这条）：按添加时间编号，最早买的是批次1。
           每批右侧直接改状态，下面画这一批自己的进度条。点其它批切过去编辑。 -->
      <section v-if="isEdit && batchRows.length" class="form-section">
        <h2 class="form-section-title">
          批次
          <span class="sibling-count">{{ batchRows.length }}</span>
        </h2>
        <div class="form-group">
          <p class="field-hint sibling-hint">
            「{{ batchSku?.name || form.name }}」共 {{ batchRows.length }} 批，按添加时间编号；
            每批状态、进度各自独立，点其它批切过去改那一批。
          </p>
          <div class="batch-list">
            <div
              v-for="row in batchRows"
              :key="row.id"
              class="batch batch-card"
              :class="{ 'is-current': row.id === itemId }"
            >
              <div class="batch-row">
                <!-- 当前批不可点（就在编辑它）；其它批整块可点切过去。
                     多选态不能用 RouterLink 是同理：button 里不能再套按钮，所以
                     主块用 component 动态渲染，状态胶囊是它的兄弟节点。 -->
                <component
                  :is="row.id === itemId ? 'div' : 'button'"
                  :type="row.id === itemId ? undefined : 'button'"
                  class="batch-main batch-click"
                  v-on="row.id === itemId ? {} : { click: () => editBatch(row) }"
                >
                  <span class="batch-no">
                    批次{{ row.no }}
                    <em v-if="row.id === itemId" class="batch-cur">当前</em>
                  </span>
                  <span class="batch-meta">
                    <span v-if="row.note" class="batch-name">{{ row.note }}</span>
                    <span class="batch-qty">{{ row.qty }} {{ row.unit }}</span>
                    <span v-if="row.status !== 'active'" class="batch-gone">
                      {{ row.status === 'used' ? '已吃掉' : '已扔掉' }}
                    </span>
                  </span>
                </component>
                <div class="batch-status" role="group" aria-label="批次状态">
                  <button
                    v-for="s in statusTabs"
                    :key="s.key"
                    class="chip chip-xs"
                    type="button"
                    :class="{
                      'is-active': row.id === itemId ? form.status === s.key : row.status === s.key,
                    }"
                    :disabled="batchStatusBusy === row.id"
                    @click="setBatchStatus(row, s.key)"
                  >
                    {{ s.label }}
                  </button>
                </div>
              </div>
              <p class="batch-dates">
                {{ row.added_on ? `${fmtMD(row.added_on)} 添加` : '没记添加日' }}
                · {{ row.expire_on ? `${fmtMD(row.expire_on)} 到期` : '未标到期' }}
                <template v-if="row.produced_on"> · 生产 {{ fmtMD(row.produced_on) }}</template>
                · {{ batchLeft(row.expire_on) }}
              </p>
              <!-- 每批自己的进度条：起点用生产日期，没记就退回添加日 -->
              <ExpireBar
                v-if="row.expire_on"
                :start="row.produced_on || row.added_on || row.created_at.slice(0, 10)"
                :expire="row.expire_on"
              />
            </div>
          </div>
        </div>
      </section>

      <!-- 兜底：批次列表没拉到（接口挂了/名称为空）时，状态还是得有个地方改 -->
      <section v-if="isEdit && !batchRows.length" class="form-section">
        <h2 class="form-section-title">状态</h2>
        <div class="form-group">
          <div class="field">
            <div class="segmented">
              <button
                v-for="s in statusTabs"
                :key="s.key"
                class="chip"
                type="button"
                :class="{ 'is-active': form.status === s.key }"
                @click="form.status = s.key"
              >
                {{ s.label }}
              </button>
            </div>
          </div>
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

      <section class="form-section">
        <details class="form-group field-more" :open="barcodeOpen">
          <summary>条码</summary>
          <label class="field">
            <input v-model="form.barcode" type="text" inputmode="numeric" placeholder="可留空" />
          </label>
        </details>
      </section>

      <p v-if="hint" class="field-hint">{{ hint }}</p>
      <p v-if="error" class="state state-error">{{ error }}</p>
    </form>

    <div v-if="!loading && !undo" class="form-bar">
      <button class="btn" type="button" @click="goBack">取消</button>
      <button class="btn btn-primary" type="button" :disabled="saving" @click="save">
        {{ saving ? '保存中…' : '保存' }}
      </button>
    </div>

    <!-- 删除确认。不用 window.confirm：预览面板 / iframe 里可能被拦掉 -->
    <div v-if="pendingDelete" class="side-modal-mask" @click.self="pendingDelete = false">
      <div class="side-modal">
        <p class="side-modal-title">删除「{{ form.name || '这条记录' }}」？</p>
        <p class="side-modal-desc">
          删掉后 5 秒内还能撤销，过了要重新录入。商品档案和流水不受影响。
        </p>
        <div class="side-modal-actions">
          <button class="btn" type="button" @click="pendingDelete = false">取消</button>
          <button class="btn btn-danger" type="button" :disabled="removing" @click="confirmRemove">
            {{ removing ? '删除中…' : '删除' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 离开确认：填到一半点返回 / 取消时拦一下，别让这一页白填 -->
    <ConfirmDialog
      :open="leavePending"
      title="放弃未保存的修改？"
      desc="这条记录这次的改动不会保留。已经保存过的内容不受影响。"
      confirm-text="放弃离开"
      cancel-text="继续编辑"
      danger
      @cancel="cancelLeave"
      @confirm="confirmLeave"
    />

    <!-- 撤销条：删除后停留 5 秒，点撤销就把这条从回收站捡回来 -->
    <div v-if="undo" class="undo-bar" role="status" aria-live="polite">
      <span class="undo-text">已删除「{{ form.name || '这条记录' }}」</span>
      <button class="undo-btn" type="button" @click="undoRemove">
        撤销（{{ undo.left }}）
      </button>
    </div>

    <!-- 恢复成功的短提示，落在同一位置，不用再找 -->
    <div v-else-if="notice" class="undo-bar undo-bar-ok" role="status" aria-live="polite">
      <span class="undo-text">{{ notice }}</span>
    </div>
  </section>
</template>
