<!--
  品牌管理页：新建、改名、改分类、删除。

  为什么单独一页：品牌是「商品的归属方」，商品档案页只能选它、顺手建一个，
  但改名和改分类在那儿做不了（那一页的主语是商品）。分类没有筛选价值
  （筛选靠品牌本身），只用于把这堆品牌整理成一棵浅树，所以只在这里展示。

  数据直接用 store.brands：侧栏、商品档案下拉、这一页共用一份，
  改完只调 store.fetchBrands()，三处一起更新，不用各查一次。
  商品的 brand 字段是后端 join 出来的快照，改名后商品卡片也得重载 → touchSkus()。

  【分类为什么是下拉】和单位同一个理由：手打的分类会分裂成「乳品 / 乳制品」两组，
  而分类在这里唯一的作用就是分组，同义不同名等于没分组。
  下拉候选和「分类与位置」共用同一份后端字典（store.categories），
  在那一页新建 / 改名 / 删除分类后这里跟着变；已有品牌上的旧分类兜底保留。

  【删除语义】删品牌只是把商品上的 brand_id 归零（变成无品牌），商品不删。
  页面上要写清楚，否则用户会以为连商品一起没了。
-->
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { RouterLink } from 'vue-router'

import { api } from '@/api/client'
import { useItemsStore } from '@/stores/items'
import type { Brand } from '@/types'

const store = useItemsStore()
const { brands, brandsError, categories: optionCategories } = storeToRefs(store)

const loading = ref(true)
/** 任一写操作进行中：按钮统一禁用，避免连点建出两个同名品牌 */
const acting = ref(false)
const flash = ref('')
const error = ref('')

// 新建表单
const newName = ref('')
const newCategory = ref('')

// 就地编辑：同一时刻只有一行展开
const editingId = ref<number | null>(null)
const editName = ref('')
const editCategory = ref('')

// 删除确认
const pendingDelete = ref<Brand | null>(null)

let flashTimer: ReturnType<typeof setTimeout> | undefined

function msg(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

function showFlash(text: string) {
  flash.value = text
  clearTimeout(flashTimer)
  flashTimer = setTimeout(() => (flash.value = ''), 4000)
}

onBeforeUnmount(() => clearTimeout(flashTimer))

/**
 * 分类候选：直接读「分类与位置」维护的字典，顺序也按字典顺序；
 * 品牌上还挂着但字典里已经没有的旧分类追加在后，避免编辑时选不到原值。
 */
const categories = computed(() => {
  const list = optionCategories.value.map((o) => o.name)
  const seen = new Set(list)
  for (const brand of brands.value) {
    if (brand.category && !seen.has(brand.category)) {
      seen.add(brand.category)
      list.push(brand.category)
    }
  }
  return list
})

/** 品牌数覆盖的商品档案数，页头副标题用 */
const covered = computed(() => brands.value.reduce((sum, b) => sum + b.count, 0))

/**
 * 按分类分组。
 *
 * 顺序跟分类字典一致（就是上面候选列表的顺序），字典外的旧分类靠后，未分类沉底。
 */
const groups = computed(() => {
  const order = new Map(categories.value.map((name, index) => [name, index]))
  const map = new Map<string, Brand[]>()
  for (const brand of brands.value) {
    const key = brand.category || ''
    const bucket = map.get(key)
    if (bucket) bucket.push(brand)
    else map.set(key, [brand])
  }
  return [...map.entries()]
    .map(([name, items]) => ({
      name,
      label: name || '未分类',
      items: [...items].sort((a, b) => a.name.localeCompare(b.name, 'zh')),
    }))
    .sort(
      (a, b) =>
        (a.name ? (order.get(a.name) ?? categories.value.length) : 999) -
          (b.name ? (order.get(b.name) ?? categories.value.length) : 999) ||
        a.name.localeCompare(b.name, 'zh'),
    )
})

/**
 * 刷品牌 + 通知商品库。
 *
 * 顺序不能反：先拿到新名字，商品卡片重载时 join 出来才是新的品牌名。
 */
async function refresh() {
  await store.fetchBrands()
  store.touchSkus()
}

async function create() {
  const name = newName.value.trim()
  if (!name || acting.value) return
  // 后端遇到同名会静默返回已有品牌（商品页连点两下不报错），
  // 但在这里那等于「什么都没发生」，得先说清楚。
  if (brands.value.some((b) => b.name === name)) {
    error.value = `已经有「${name}」这个品牌了`
    return
  }
  acting.value = true
  error.value = ''
  try {
    await api.post<Brand>('/api/brands', { name, category: newCategory.value })
    newName.value = ''
    await refresh()
    showFlash(
      newCategory.value
        ? `已添加「${name}」，归到「${newCategory.value}」`
        : `已添加「${name}」，还没分类`,
    )
  } catch (e) {
    error.value = msg(e, '新建品牌失败')
  } finally {
    acting.value = false
  }
}

async function startEdit(brand: Brand) {
  if (acting.value) return
  editingId.value = brand.id
  editName.value = brand.name
  editCategory.value = brand.category
  error.value = ''
  // 输入框是 v-if 刚渲染的，autofocus 在无头环境里不可靠，手动聚焦
  await nextTick()
  const input = document.querySelector<HTMLInputElement>('.brand-edit input')
  input?.focus()
  input?.select()
}

function cancelEdit() {
  editingId.value = null
  editName.value = ''
  editCategory.value = ''
}

async function save(brand: Brand) {
  const name = editName.value.trim()
  if (!name) {
    error.value = '品牌名不能为空'
    return
  }
  if (name === brand.name && editCategory.value === brand.category) {
    cancelEdit()
    return
  }
  if (
    name !== brand.name &&
    brands.value.some((b) => b.id !== brand.id && b.name === name)
  ) {
    error.value = `已经有「${name}」这个品牌了`
    return
  }
  acting.value = true
  error.value = ''
  try {
    await api.patch<Brand>(`/api/brands/${brand.id}`, {
      name,
      category: editCategory.value,
    })
    cancelEdit()
    await refresh()
    showFlash(`已保存「${name}」`)
  } catch (e) {
    error.value = msg(e, '保存失败')
  } finally {
    acting.value = false
  }
}

async function confirmDelete() {
  const brand = pendingDelete.value
  if (!brand || acting.value) return
  acting.value = true
  error.value = ''
  try {
    await api.del(`/api/brands/${brand.id}`)
    pendingDelete.value = null
    if (editingId.value === brand.id) cancelEdit()
    await refresh()
    showFlash(
      brand.count
        ? `已删除「${brand.name}」，${brand.count} 个商品变成无品牌`
        : `已删除「${brand.name}」`,
    )
  } catch (e) {
    error.value = msg(e, '删除失败')
  } finally {
    acting.value = false
  }
}

onMounted(async () => {
  // App.vue 挂载时已经拉过一次，这里再拉是保证进页面看到的不是旧数据（很便宜）；
  // 分类字典也一起刷新，免得别处刚建 / 删的分类没反映到下拉
  await Promise.all([store.fetchBrands(), store.fetchOptions()])
  loading.value = false
})
</script>

<template>
  <section>
    <header class="page-head">
      <div>
        <h1 class="title">品牌</h1>
        <p class="subtitle">{{ brands.length }} 个品牌 · 覆盖 {{ covered }} 个商品</p>
      </div>
      <div class="head-actions">
        <RouterLink class="head-link" to="/skus">商品库</RouterLink>
      </div>
    </header>

    <!-- 新建：一行填完，回车即建。分类可以不选，之后再补 -->
    <form class="card brand-create" @submit.prevent="create">
      <input
        v-model="newName"
        class="brand-create-name"
        type="text"
        maxlength="24"
        placeholder="品牌名，如 伊利"
        aria-label="新品牌名称"
      />
      <select v-model="newCategory" class="brand-create-cat" aria-label="新品牌分类">
        <option value="">未分类</option>
        <option v-for="c in categories" :key="c" :value="c">{{ c }}</option>
      </select>
      <button
        class="btn btn-primary brand-create-btn"
        type="submit"
        :disabled="acting || !newName.trim()"
      >
        添加
      </button>
    </form>

    <p class="brand-hint">
      点一行展开，可以改名、换分类或删除。分类只用来整理品牌，不影响筛选；删除只是商品变「无品牌」，商品本身不动。
    </p>

    <p v-if="flash" class="flash">{{ flash }}</p>
    <p v-if="error" class="state state-error">{{ error }}</p>
    <p v-else-if="brandsError" class="state state-error">{{ brandsError }}</p>

    <p v-if="loading" class="state">加载中…</p>

    <div v-else-if="!brands.length" class="empty">
      <div class="empty-icon">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M4.5 4.5h6L20 14l-6 6L4.5 10.5v-6Z" />
          <circle cx="8.2" cy="8.2" r="1.3" />
        </svg>
      </div>
      <p class="empty-title">还没有品牌</p>
      <p class="empty-hint">
        在上面输入品牌名添加，或者在商品档案里填品牌时顺手新建一个。
      </p>
    </div>

    <div v-else class="brand-groups">
      <section v-for="g in groups" :key="g.name" class="brand-group">
        <p class="brand-group-title">
          <span>{{ g.label }}</span>
          <span class="brand-group-count">{{ g.items.length }}</span>
        </p>

        <ul class="item-list">
          <li v-for="b in g.items" :key="b.id">
            <div class="brand-item" :class="{ 'is-open': editingId === b.id }">
              <button
                class="brand-head"
                type="button"
                :aria-expanded="editingId === b.id"
                @click="editingId === b.id ? cancelEdit() : startEdit(b)"
              >
                <span class="brand-name">{{ b.name }}</span>
                <span class="brand-count">{{ b.count }} 个商品</span>
                <span class="chev brand-chev" :class="{ 'is-down': editingId === b.id }" />
              </button>

              <div v-if="editingId === b.id" class="brand-edit">
                <label class="brand-field">
                  <span class="brand-field-label">名称</span>
                  <input
                    v-model="editName"
                    type="text"
                    maxlength="24"
                    @keyup.enter="save(b)"
                    @keyup.esc="cancelEdit"
                  />
                </label>

                <label class="brand-field">
                  <span class="brand-field-label">分类</span>
                  <select v-model="editCategory">
                    <option value="">未分类</option>
                    <option v-for="c in categories" :key="c" :value="c">{{ c }}</option>
                  </select>
                </label>

                <div class="brand-edit-actions">
                  <RouterLink class="btn" :to="{ path: '/skus', query: { brand: String(b.id) } }">
                    看商品
                  </RouterLink>
                  <button
                    class="btn btn-danger-text"
                    type="button"
                    :disabled="acting"
                    @click="pendingDelete = b"
                  >
                    删除
                  </button>
                  <button
                    class="btn btn-primary"
                    type="button"
                    :disabled="acting || !editName.trim()"
                    @click="save(b)"
                  >
                    保存
                  </button>
                </div>
              </div>
            </div>
          </li>
        </ul>
      </section>
    </div>

    <!-- 删除确认：不用 window.confirm，预览面板/iframe 里可能被拦 -->
    <div v-if="pendingDelete" class="side-modal-mask" @click.self="pendingDelete = null">
      <div class="side-modal">
        <p class="side-modal-title">删除品牌「{{ pendingDelete.name }}」？</p>
        <p class="side-modal-desc">
          {{
            pendingDelete.count
              ? `${pendingDelete.count} 个商品会变成「无品牌」，商品本身不会被删除。`
              : '这个品牌下还没有商品。'
          }}
        </p>
        <div class="side-modal-actions">
          <button class="btn" type="button" @click="pendingDelete = null">取消</button>
          <button class="btn btn-danger" type="button" :disabled="acting" @click="confirmDelete">
            删除品牌
          </button>
        </div>
      </div>
    </div>
  </section>
</template>
