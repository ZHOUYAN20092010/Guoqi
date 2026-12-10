<!--
  食材管理页：一份**受限制**的词表，商品档案和批次各挂一个。

  【和「分类与位置」的区别，别混】
  分类（options.category）是存放归类：乳制品、冷冻、调味，自由文本，随便写。
  食材是能对上菜谱配料的词：鸡蛋、白菜、番茄，**只能从这一页加**。
  录入页的下拉只给这里已有的项，不给「＋新建」——手打一个「鲜鸡蛋」，
  食记那边就会把一道菜判成缺料。

  【为什么不叫「食材分类」】
  每一项本身就是一层粗分类（鸡蛋、白菜），再往下拆（土鸡蛋、洋鸡蛋）没有意义：
  食记只需要知道「冰箱里有没有鸡蛋」。大类（kind）只用来把长名单分成几段。

  【名称限制】
  2~8 字、只允许汉字/字母/数字、不许空格和标点、全表唯一。
  规则在 service._ingredient_text 里，这里只做即时提示，最终以后端为准。

  【删除为什么会被拒】
  还有批次或商品档案挂着它时，后端直接 409。食材是强关联：
  悄悄解除归类等于让某道菜突然「缺料」，用户却不知道发生了什么。

  【自动归类】
  老数据没有 ingredient_id，一个个点太痛苦。这里按「名称/别名最长命中」
  先试算给用户看，确认后才写；已经手动选过的记录一律不动。
-->

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import { dateStr, daysLeft, isSoonExpire } from '@/data/options'
import { useItemsStore } from '@/stores/items'
import type {
  AutoAssignResult,
  Ingredient,
  IngredientsPayload,
  Item,
} from '@/types'

import ExpireBar from '@/components/ExpireBar.vue'

const store = useItemsStore()
const route = useRoute()
const router = useRouter()

const rows = ref<Ingredient[]>([])
const kinds = ref<string[]>([])
const untagged = ref(0)
const loading = ref(true)
const acting = ref(false)
const flash = ref('')
const error = ref('')

/** 顶部新建条 */
const newName = ref('')
const newKind = ref('')
const newAliases = ref('')
/** 从「食材录入」进来时把光标直接放这里，省得用户再点一下 */
const newNameInput = ref<HTMLInputElement | null>(null)
const arrivedToCreate = ref(false)

/** 就地编辑：同一时刻只展开一行 */
const editingId = ref<number | null>(null)
const editName = ref('')
const editKind = ref('')
const editAliases = ref('')

const pendingDelete = ref<Ingredient | null>(null)

/** 自动归类的试算结果。null = 没弹层；dry_run=false 说明已经写进去了 */
const assignPreview = ref<AutoAssignResult | null>(null)

// ---------------------------------------------------------------------------
// 购买批次：食材页直接记「买了几次」，不经过商品档案
// ---------------------------------------------------------------------------
//
// 同一食材可能从商品档案入库（sku_id>0），也可能在这里手记（sku_id=0）。
// 后端按 ingredient_id 把两种都查出来，页面只管展示和提交，不自己拼数据。

/** 后端 ingredient_batches 在 items 行上多带一个 sku_name */
type IngredientBatch = Item & { sku_name: string }
interface BatchPayload {
  ingredient: Ingredient
  batches: IngredientBatch[]
  stock: number
}

/** 当前展开批次的食材 id */
const batchFor = ref<number | null>(null)
const batchData = ref<BatchPayload | null>(null)
const batchLoading = ref(false)
const batchBusy = ref(false)
const batchError = ref('')

/** 记一批的弹层；类名沿用 buy- 前缀，避开打印标签占用的 .sheet */
const buyOpen = ref(false)
const buyError = ref('')
const buyForm = reactive({
  /** 这一批的自定义名称（如「菜场土鸡蛋」「会员价那箱」），存 item.note */
  note: '',
  added_on: dateStr(0),
  expire_on: '',
  produced_on: '',
  qty: 1,
  unit: '件',
  location: '',
})

/** 批次列表里最早到期的临期/过期批次；没有就不画进度条 */
const soonestBatch = computed(
  () =>
    batchData.value?.batches.find(
      (batch) => !!batch.expire_on && isSoonExpire(batch.expire_on, store.soonDays),
    ) ?? null,
)

function fmtMD(iso: string): string {
  return iso ? `${iso.slice(5, 7)}-${iso.slice(8, 10)}` : ''
}

function batchTone(expireOn: string): string {
  const days = daysLeft(expireOn)
  if (days === null) return 'muted'
  if (days < 0) return 'red'
  if (days <= 3) return 'orange'
  return 'green'
}

async function loadBatches(ingredient: Ingredient) {
  batchFor.value = ingredient.id
  batchData.value = null
  batchError.value = ''
  batchLoading.value = true
  try {
    batchData.value = await api.get<BatchPayload>(
      `/api/ingredients/${ingredient.id}/batches`,
    )
  } catch (e) {
    batchError.value = msg(e, '批次加载失败')
  } finally {
    batchLoading.value = false
  }
}

function closeBatches() {
  batchFor.value = null
  batchData.value = null
  batchError.value = ''
}

function openBuy(ingredient: Ingredient) {
  buyForm.note = ''
  buyForm.added_on = dateStr(0)
  buyForm.expire_on = ''
  buyForm.produced_on = ''
  buyForm.qty = 1
  buyForm.unit = ingredient.unit || '件'
  buyForm.location = ''
  buyError.value = ''
  buyOpen.value = true
  document.body.classList.add('buy-open')
}

function closeBuy() {
  buyOpen.value = false
  document.body.classList.remove('buy-open')
}

function onBuyKey(event: KeyboardEvent) {
  if (event.key === 'Escape' && buyOpen.value) closeBuy()
}

async function submitBuy() {
  const ingredientId = batchFor.value
  if (!ingredientId || batchBusy.value) return
  const qty = Number(buyForm.qty)
  if (!Number.isFinite(qty) || qty <= 0) {
    buyError.value = '数量要大于 0'
    return
  }
  if (buyForm.produced_on && buyForm.expire_on && buyForm.produced_on > buyForm.expire_on) {
    buyError.value = '生产日期不能晚于到期日'
    return
  }

  batchBusy.value = true
  buyError.value = ''
  try {
    await api.post(`/api/ingredients/${ingredientId}/batches`, {
      note: buyForm.note.trim(),
      added_on: buyForm.added_on,
      expire_on: buyForm.expire_on,
      produced_on: buyForm.produced_on,
      qty,
      unit: buyForm.unit.trim() || '件',
      location: buyForm.location.trim(),
    })
    closeBuy()
    // 计数、清单、批次列表一起刷，避免三个地方的数字对不上
    const target = rows.value.find((item) => item.id === ingredientId)
    await Promise.all([refresh(), target ? loadBatches(target) : Promise.resolve()])
    showFlash('已记下这一批')
  } catch (e) {
    buyError.value = msg(e, '记录失败')
  } finally {
    batchBusy.value = false
  }
}

let flashTimer: ReturnType<typeof setTimeout> | undefined

function msg(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

function showFlash(text: string) {
  flash.value = text
  clearTimeout(flashTimer)
  flashTimer = setTimeout(() => (flash.value = ''), 4500)
}

onBeforeUnmount(() => {
  clearTimeout(flashTimer)
  document.removeEventListener('keydown', onBuyKey)
  document.body.classList.remove('buy-open')
})

/** 按大类分段，顺序用后端给的固定顺序；'' 归成「未分类」放最后 */
const groups = computed(() => {
  const order = kinds.value.length ? kinds.value : [...new Set(rows.value.map((r) => r.kind))]
  const out = order.map((kind) => ({
    kind,
    label: kind || '未分类',
    items: rows.value.filter((row) => row.kind === kind),
  }))
  return out.filter((group) => group.items.length > 0)
})

/** 有东西在库的食材数 + 在库总条数，页头副标题用 */
const stocked = computed(() => rows.value.filter((row) => row.item_count > 0).length)
const stockedItems = computed(() => rows.value.reduce((sum, row) => sum + row.item_count, 0))

async function load() {
  try {
    const data = await api.get<IngredientsPayload>('/api/ingredients')
    rows.value = data.ingredients
    kinds.value = data.kinds
    untagged.value = data.untagged
    error.value = ''
  } catch (e) {
    error.value = msg(e, '加载失败')
  } finally {
    loading.value = false
  }
}

/**
 * 写操作后统一刷新。
 *
 * 食材名会出现在清单卡片、商品卡片上（后端 join 出来的），改名后都要重载；
 * 侧栏的分段和计数也来自同一份数据，所以 store.fetchIngredients 不能省。
 */
async function refresh() {
  await Promise.all([load(), store.fetchIngredients()])
  await store.fetchItems()
  store.touchSkus()
}

/** 名称的即时校验：只提示，最终以后端为准 */
function nameProblem(name: string): string {
  if (!name) return '食材名不能为空'
  if (name.length > 8) return '最长 8 字，写具体食材而不是商品名'
  if (!/^[\u4e00-\u9fa5A-Za-z0-9]+$/.test(name)) {
    return '只能是汉字、字母或数字，不要空格、括号和标点'
  }
  return ''
}

async function create() {
  const name = newName.value.trim()
  const problem = nameProblem(name)
  if (problem) {
    error.value = problem
    return
  }
  if (acting.value) return
  acting.value = true
  error.value = ''
  try {
    const created = await api.post<Ingredient & { created: boolean }>('/api/ingredients', {
      name,
      kind: newKind.value,
      aliases: newAliases.value,
    })
    newName.value = ''
    newAliases.value = ''
    await refresh()
    // 重名时后端返回已有的那条：说清楚，别让用户以为又加了一条
    showFlash(
      created.created ? `已添加「${name}」` : `「${created.name}」已经在表里了，没有重复添加`,
    )
  } catch (e) {
    error.value = msg(e, '添加失败')
  } finally {
    acting.value = false
  }
}

async function startEdit(ingredient: Ingredient) {
  if (acting.value) return
  editingId.value = ingredient.id
  editName.value = ingredient.name
  editKind.value = ingredient.kind
  editAliases.value = ingredient.aliases
  error.value = ''
  await nextTick()
  const input = document.querySelector<HTMLInputElement>('.ing-edit input')
  input?.focus()
  input?.select()
}

function cancelEdit() {
  editingId.value = null
  error.value = ''
}

async function save(ingredient: Ingredient) {
  const name = editName.value.trim()
  const problem = nameProblem(name)
  if (problem) {
    error.value = problem
    return
  }
  if (name === ingredient.name && editKind.value === ingredient.kind && editAliases.value === ingredient.aliases) {
    cancelEdit()
    return
  }
  acting.value = true
  error.value = ''
  try {
    await api.patch(`/api/ingredients/${ingredient.id}`, {
      name,
      kind: editKind.value,
      aliases: editAliases.value,
    })
    cancelEdit()
    await refresh()
    showFlash(
      name === ingredient.name
        ? `已更新「${name}」`
        : `已改成「${name}」，所有用到它的记录跟着变了`,
    )
  } catch (e) {
    error.value = msg(e, '保存失败')
  } finally {
    acting.value = false
  }
}

async function confirmDelete() {
  const ingredient = pendingDelete.value
  if (!ingredient || acting.value) return
  acting.value = true
  error.value = ''
  try {
    await api.del(`/api/ingredients/${ingredient.id}`)
    pendingDelete.value = null
    if (editingId.value === ingredient.id) cancelEdit()
    await refresh()
    showFlash(`已删除食材「${ingredient.name}」`)
  } catch (e) {
    // 409：还有记录在挂。后端文案已经说清楚有几条，直接显示
    error.value = msg(e, '删除失败')
    pendingDelete.value = null
  } finally {
    acting.value = false
  }
}

/** 看清单：先把筛选条件写进 store 再跳，首页不用解析 URL 也能对上 */
function viewList(ingredient: Ingredient) {
  void store.setIngredient(ingredient.id, false)
  void router.push('/')
}

/** 自动归类：先试算，确认后才写 */
async function previewAssign() {
  if (acting.value || !untagged.value) return
  acting.value = true
  error.value = ''
  try {
    assignPreview.value = await api.post<AutoAssignResult>(
      '/api/ingredients/auto-assign',
      { apply: false },
    )
    if (!assignPreview.value.matched && !assignPreview.value.ambiguous) {
      assignPreview.value = null
      showFlash('没有能自动对上的记录，可能得手动挂食材')
    }
  } catch (e) {
    error.value = msg(e, '试算失败')
  } finally {
    acting.value = false
  }
}

async function applyAssign() {
  if (acting.value) return
  acting.value = true
  error.value = ''
  try {
    const result = await api.post<AutoAssignResult>('/api/ingredients/auto-assign', {
      apply: true,
    })
    assignPreview.value = null
    await refresh()
    showFlash(`已给 ${result.applied} 条记录挂上食材`)
  } catch (e) {
    error.value = msg(e, '归类失败')
  } finally {
    acting.value = false
  }
}

onMounted(async () => {
  document.addEventListener('keydown', onBuyKey)
  await load()
  // 侧栏和录入页下拉共用 store 里那份，进这页时对齐一次
  void store.fetchIngredients()

  // 从首页「录入 → 食材录入」进来（?new=1）：光标落到名称框上。
  // 这里不自动聚焦到弹窗，因为建食材要在页面上选大类、看提示，跳不掉这一步。
  if (route.query.new) {
    arrivedToCreate.value = true
    await nextTick()
    newNameInput.value?.focus()
    // 高亮两秒就够了，一直亮着反而像报错
    setTimeout(() => (arrivedToCreate.value = false), 2000)
  }
})
</script>

<template>
  <section>
    <header class="page-head">
      <div>
        <h1 class="title">食材</h1>
        <p class="subtitle">
          {{ rows.length }} 个食材 · {{ stocked }} 个在库 · {{ stockedItems }} 件在库{{
            untagged ? ` · ${untagged} 件未归类` : ''
          }}
        </p>
      </div>
      <div class="head-actions">
        <RouterLink class="head-link" to="/">物品清单</RouterLink>
      </div>
    </header>

    <!-- 新建：名称 + 大类 + 别名。回车即建 -->
    <form
      class="card brand-create ing-create"
      :class="{ 'is-focus': arrivedToCreate }"
      @submit.prevent="create"
    >
      <input
        ref="newNameInput"
        v-model="newName"
        class="brand-create-name ing-create-name"
        type="text"
        maxlength="8"
        placeholder="食材名，如 鸡蛋"
        aria-label="新食材名称"
      />
      <input
        v-model="newAliases"
        class="brand-create-name ing-create-alias"
        type="text"
        maxlength="40"
        placeholder="别名，可留空"
        aria-label="新食材别名"
      />
      <select v-model="newKind" class="brand-create-cat" aria-label="食材大类">
        <option value="">未分类</option>
        <option v-for="k in kinds" :key="k" :value="k">{{ k }}</option>
      </select>
      <button class="btn btn-primary brand-create-btn" type="submit" :disabled="acting">
        添加
      </button>
    </form>

    <p class="brand-hint">
      食材是「鸡蛋、白菜」这种能对上菜谱配料的词，只能在这一页加；录入和商品档案里只给选，不给手打。
      别名用逗号分隔（如 西红柿,番茄），食记会拿它去对配料。首页 <strong>+</strong> →「食材录入」也是落到这一页。
    </p>

    <!-- 自动归类：老数据没挂食材时的一次性搬迁 -->
    <div v-if="untagged" class="card ing-assign">
      <div class="ing-assign-text">
        <p class="ing-assign-title">还有 {{ untagged }} 件在库没挂食材</p>
        <p class="ing-assign-desc">
          按名称和别名自动对一遍，对不上的会留着让你手动选；已经手选过的不会被改。
        </p>
      </div>
      <button class="btn ing-assign-btn" type="button" :disabled="acting" @click="previewAssign">
        试算一下
      </button>
    </div>

    <p v-if="flash" class="flash">{{ flash }}</p>
    <p v-if="error" class="state state-error">{{ error }}</p>
    <p v-if="loading" class="state">加载中…</p>

    <div v-else-if="!rows.length" class="empty">
      <div class="empty-icon">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M12 3c3 3.5 6 6.6 6 10a6 6 0 1 1-12 0c0-3.4 3-6.5 6-10Z" />
        </svg>
      </div>
      <p class="empty-title">食材表还是空的</p>
      <p class="empty-hint">在上面加一个，比如「鸡蛋」「白菜」。加几个之后，食记就能按它算能做哪些菜。</p>
    </div>

    <div v-else class="brand-groups">
      <section v-for="g in groups" :key="g.kind || 'none'" class="brand-group">
        <p class="brand-group-title">
          <span>{{ g.label }}</span>
          <span class="brand-group-count">{{ g.items.length }}</span>
        </p>

        <ul class="item-list">
          <li v-for="ing in g.items" :key="ing.id">
            <div
              class="brand-item"
              :class="{
                'is-open': editingId === ing.id,
                'is-batch-open': batchFor === ing.id,
              }"
            >
              <button
                class="brand-head"
                type="button"
                :aria-expanded="editingId === ing.id"
                @click="editingId === ing.id ? cancelEdit() : startEdit(ing)"
              >
                <span class="brand-name">{{ ing.name }}</span>
                <span v-if="ing.aliases" class="ing-alias">{{ ing.aliases }}</span>
                <span class="brand-count">
                  {{ ing.item_count ? `${ing.item_count} 件在库` : '没在库' }}
                  <template v-if="ing.sku_count"> · {{ ing.sku_count }} 个商品</template>
                </span>
                <span class="chev brand-chev" :class="{ 'is-down': editingId === ing.id }" />
              </button>

              <!-- 批次操作独立于「编辑食材名」：一个管买了几次，一个管词表本身 -->
              <div class="ing-batch-actions">
                <button
                  class="btn ing-batch-btn"
                  type="button"
                  :disabled="acting"
                  @click="batchFor === ing.id ? closeBatches() : loadBatches(ing)"
                >
                  {{ batchFor === ing.id ? '收起批次' : `批次${ing.item_count ? ` ${ing.item_count}` : ''}` }}
                </button>
                <button
                  class="btn btn-primary ing-batch-btn"
                  type="button"
                  :disabled="acting"
                  @click="batchFor === ing.id ? openBuy(ing) : (void loadBatches(ing).then(() => openBuy(ing)))"
                >
                  记一批
                </button>
              </div>

              <div v-if="batchFor === ing.id" class="ing-batch-panel">
                <p v-if="batchLoading" class="state">批次加载中…</p>
                <p v-else-if="batchError" class="state state-error">{{ batchError }}</p>
                <template v-else-if="batchData">
                  <p class="ing-batch-total">
                    在库 {{ batchData.batches.length }} 批 · {{ batchData.stock }} {{ batchData.ingredient.unit || '件' }}
                  </p>

                  <!-- 只给临期那批画进度条，门槛和商品页、清单页共用 -->
                  <div v-if="soonestBatch" class="batch-summary">
                    <div class="batch-summary-row">
                      <span class="batch-summary-label">临期批次</span>
                      <span class="batch-summary-date">{{ fmtMD(soonestBatch.expire_on) }}</span>
                    </div>
                    <ExpireBar
                      :start="soonestBatch.produced_on || soonestBatch.added_on"
                      :expire="soonestBatch.expire_on"
                    />
                    <p class="batch-summary-hint">
                      {{
                        soonestBatch.added_on
                          ? `${fmtMD(soonestBatch.added_on)} 买的 ${soonestBatch.qty} ${soonestBatch.unit}`
                          : `这批 ${soonestBatch.qty} ${soonestBatch.unit}`
                      }}
                    </p>
                  </div>

                  <div v-if="batchData.batches.length" class="batch-list">
                    <div
                      v-for="batch in batchData.batches"
                      :key="batch.id"
                      class="batch"
                      :class="{ 'is-soonest': soonestBatch && batch.id === soonestBatch.id }"
                    >
                      <span class="batch-main">
                        <span class="batch-expire">
                          <span v-if="batch.note" class="batch-name">{{ batch.note }}</span>
                          <span v-else>{{ batch.expire_on ? `${fmtMD(batch.expire_on)} 到期` : '未标到期' }}</span>
                        </span>
                        <span class="batch-sub">
                          <template v-if="batch.note">
                            {{ batch.expire_on ? `${fmtMD(batch.expire_on)} 到期` : '未标到期' }}
                          </template>
                          <template v-else>
                            {{ batch.added_on ? `${fmtMD(batch.added_on)} 买` : '没记购买日' }}
                          </template>
                          · {{ batch.qty }} {{ batch.unit }}
                          <template v-if="batch.produced_on"> · 生产 {{ fmtMD(batch.produced_on) }}</template>
                          <template v-if="batch.sku_name"> · {{ batch.sku_name }}</template>
                        </span>
                      </span>
                      <span class="batch-left" :class="`tone-${batchTone(batch.expire_on)}`">
                        <span v-if="soonestBatch && batch.id === soonestBatch.id" class="batch-tag">临期</span>
                        {{ batch.expire_on ? `${daysLeft(batch.expire_on)} 天` : '—' }}
                      </span>
                    </div>
                  </div>
                  <p v-else class="field-hint">还没记过批次，点「记一批」加第一条</p>
                </template>
              </div>

              <div v-if="editingId === ing.id" class="brand-edit ing-edit">
                <label class="brand-field">
                  <span class="brand-field-label">名称</span>
                  <input
                    v-model="editName"
                    type="text"
                    maxlength="8"
                    @keyup.enter="save(ing)"
                    @keyup.esc="cancelEdit"
                  />
                </label>

                <label class="brand-field">
                  <span class="brand-field-label">大类</span>
                  <select v-model="editKind">
                    <option value="">未分类</option>
                    <option v-for="k in kinds" :key="k" :value="k">{{ k }}</option>
                  </select>
                </label>

                <label class="brand-field">
                  <span class="brand-field-label">别名</span>
                  <input
                    v-model="editAliases"
                    type="text"
                    maxlength="40"
                    placeholder="逗号分隔，如 西红柿,番茄"
                    @keyup.enter="save(ing)"
                    @keyup.esc="cancelEdit"
                  />
                </label>

                <p v-if="ing.item_count || ing.sku_count" class="opt-manage-warn">
                  改名、改别名会立刻影响「食记」的做菜判断，用到它的记录会一起跟着变。
                </p>

                <div class="brand-edit-actions">
                  <button class="btn" type="button" @click="viewList(ing)">看清单</button>
                  <button
                    class="btn btn-danger-text"
                    type="button"
                    :disabled="acting || ing.item_count > 0 || ing.sku_count > 0"
                    :title="
                      ing.item_count || ing.sku_count
                        ? '还有记录挂着它，先把它们改成别的食材'
                        : '删除这个食材'
                    "
                    @click="pendingDelete = ing"
                  >
                    删除
                  </button>
                  <button class="btn btn-primary" type="button" :disabled="acting" @click="save(ing)">
                    保存
                  </button>
                </div>
              </div>
            </div>
          </li>
        </ul>
      </section>
    </div>

    <!-- 自动归类：先给试算结果，确认才写库 -->
    <div v-if="assignPreview" class="side-modal-mask" @click.self="assignPreview = null">
      <div class="side-modal">
        <p class="side-modal-title">自动归类 {{ assignPreview.matched }} 条记录？</p>
        <p class="side-modal-desc">
          扫了 {{ assignPreview.scanned }} 条没挂食材的记录，按名称和别名对上了
          {{ assignPreview.matched }} 条<template v-if="assignPreview.ambiguous">，另有
          {{ assignPreview.ambiguous }} 条对上多个食材，先跳过</template>。
        </p>

        <ul v-if="assignPreview.examples.length" class="ing-assign-list">
          <li v-for="ex in assignPreview.examples" :key="`${ex.target}-${ex.id}`">
            <span class="ing-assign-from">{{ ex.name }}</span>
            <span class="ing-assign-arrow">→</span>
            <span class="ing-assign-to">{{ ex.ingredient }}</span>
          </li>
        </ul>

        <div class="side-modal-actions">
          <button class="btn" type="button" @click="assignPreview = null">取消</button>
          <button
            class="btn btn-primary"
            type="button"
            :disabled="acting || !assignPreview.matched"
            @click="applyAssign"
          >
            确认归类
          </button>
        </div>
      </div>
    </div>

    <!-- 食材记批次：日期属于这一批，不是食材词表本身 -->
    <Teleport to="body">
      <div v-if="buyOpen" class="buy-mask" role="presentation" @click.self="closeBuy">
        <div class="buy-sheet" role="dialog" aria-modal="true" aria-labelledby="ing-buy-title">
          <p id="ing-buy-title" class="buy-title">记一批 {{ batchData?.ingredient?.name || '' }}</p>
          <p class="buy-desc">同一食材买过几回就记几批，每批的日期各算各的。</p>

          <label class="field">
            <span class="field-label">这批叫什么（选填）</span>
            <input
              v-model="buyForm.note"
              type="text"
              maxlength="40"
              placeholder="如：菜场那箱、会员价囤货"
            />
            <span class="field-hint">给这批起个名，批次列表里会更好认</span>
          </label>

          <label class="field">
            <span class="field-label">购买日期</span>
            <input v-model="buyForm.added_on" type="date" />
          </label>

          <div class="buy-row">
            <label class="field">
              <span class="field-label">到期日（选填）</span>
              <input v-model="buyForm.expire_on" type="date" />
            </label>
            <label class="field">
              <span class="field-label">数量</span>
              <input v-model.number="buyForm.qty" type="number" min="0.01" step="1" />
            </label>
          </div>

          <div class="buy-row">
            <label class="field">
              <span class="field-label">单位</span>
              <input v-model="buyForm.unit" type="text" maxlength="8" placeholder="件 / 斤 / 盒" />
            </label>
            <label class="field">
              <span class="field-label">位置（选填）</span>
              <input v-model="buyForm.location" type="text" maxlength="40" placeholder="冰箱 / 冷冻层" list="ing-buy-locations" />
            </label>
          </div>
          <datalist id="ing-buy-locations">
            <option v-for="loc in store.locations" :key="loc.id" :value="loc.name" />
          </datalist>

          <label class="field">
            <span class="field-label">生产日期（选填）</span>
            <input v-model="buyForm.produced_on" type="date" />
          </label>

          <p class="buy-hint">
            到期日不填就显示「未标到期」，不会画进度条；填了生产日期，进度条按真实保质期算，否则从购买日起算。
          </p>

          <p v-if="buyError" class="buy-error">{{ buyError }}</p>

          <div class="buy-actions">
            <button class="btn" type="button" :disabled="batchBusy" @click="closeBuy">取消</button>
            <button class="btn btn-primary" type="button" :disabled="batchBusy" @click="submitBuy">
              {{ batchBusy ? '记录中…' : '记下这一批' }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>

    <!-- 删除确认：不用 window.confirm，预览面板/iframe 里可能被拦 -->
    <div v-if="pendingDelete" class="side-modal-mask" @click.self="pendingDelete = null">
      <div class="side-modal">
        <p class="side-modal-title">删除食材「{{ pendingDelete.name }}」？</p>
        <p class="side-modal-desc">
          没有记录挂它，删掉只是以后下拉里不再出现，已有数据不受影响。
        </p>
        <div class="side-modal-actions">
          <button class="btn" type="button" @click="pendingDelete = null">取消</button>
          <button class="btn btn-danger" type="button" :disabled="acting" @click="confirmDelete">
            删除食材
          </button>
        </div>
      </div>
    </div>
  </section>
</template>
