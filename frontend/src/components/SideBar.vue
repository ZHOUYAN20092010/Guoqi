<!--
  左侧栏：上段「分组」、中段「标签」、下段「品牌」、末段「食材」。

  四段作用于不同维度，别混：
  - 分组 → 首页清单（items），一件东西只属于一个组，计数看在库数量；
  - 标签 → 商品库（skus），一个商品可挂多个标签，计数看档案数量；
  - 品牌 → 商品库（skus），一个商品只属于一个品牌；
  - 食材 → 首页清单（items），商品和批次都可挂，计数看在库批次。
    食材和分组作用于同一张清单，是**互斥**的：选了食材就清分组，选分组就清食材，
    免得两个条件求交集得到空表。清对方这件事统一在 store 的 setter 里做。

  食材段按**大类分档**（蛋奶、蔬菜、菌菇、肉类……），和食材管理页的分段同一份顺序：
  大类那行点一下筛整类，右侧箭头只负责收起/展开该类的食材；
  默认全展开，收起的记忆只存在这个组件里，刷新就恢复。

  食材段只列「现在真有东西」的食材 + 「未归类」那一行：
  食材表可能有几十项，空的全列出来只会把侧栏撑长。

  品牌段是**平铺**的（按名称排），不再按品牌分类切小标题：
  侧栏要的是「快速点到某个品牌」，分类那层结构属于品牌管理页（/brands），
  那里才按分类分组，顺带提供改名 / 改分类 / 删除。

  标签和品牌都筛商品库，同时生效会得到一个交集（通常是空的），
  所以 pickTag / pickBrand 会互相清掉对方，切换即互斥。

  高亮规则：哪一段对应你当前所在的页面，就只有那段高亮。
  所以在清单页分组段亮、在 /skus 页标签或品牌段亮。

  两种形态由 CSS 决定，组件本身不判断屏宽：
  - ≥900px：常驻在左侧（.app-side 变 sticky）
  - <900px：position:fixed 抽屉，由 App.vue 传 open 控制滑出，遮罩点击关闭

  数据全部来自 stores/items.ts，侧栏自己不缓存。

  【加一行固定入口】照「未分组」那条写，注意传给 pick 的 GroupKey：
                    null = 全部、'none' = 未分组、数字 = 分组 id。
  【改分组/标签操作】重命名是就地编辑（editingXxxId），删除走 pendingDelete 二次确认。
-->
<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import { useItemsStore } from '@/stores/items'
import type { Group, GroupKey, Tag } from '@/types'

defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: [] }>()

const route = useRoute()
const router = useRouter()
const store = useItemsStore()
const {
  groups,
  ungrouped,
  activeGroup,
  activeTotal,
  tags,
  skuTotal,
  activeTag,
  brands,
  activeBrand,
  stockedIngredients,
  ingredientGroups,
  untaggedCount,
  activeIngredient,
  activeIngredientKind,
} = storeToRefs(store)

// 分组那段的状态
const newGroupName = ref('')
const creatingGroup = ref(false)
const groupCreateInput = ref<HTMLInputElement | null>(null)
const editingGroupId = ref<number | null>(null)
const editingGroupName = ref('')
const pendingDelete = ref<Group | null>(null)

// 标签那段的状态。和分组分开，避免「正在改分组名」时标签行也变成输入框
const newTagName = ref('')
const creatingTag = ref(false)
const tagCreateInput = ref<HTMLInputElement | null>(null)
const editingTagId = ref<number | null>(null)
const editingTagName = ref('')
const pendingDeleteTag = ref<Tag | null>(null)

const busy = ref(false)
const error = ref('')

function msg(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

/**
 * 「全部」这几行到底算不算选中。
 *
 * 分组和食材在 store 里是互斥的同一维度，点「全部」和点「全部食材」落到的是
 * 同一个状态（都没有筛选）——纯按状态判断必然两行同时亮，这就是老 bug；
 * 反过来把它们一律排除高亮，点起来又像点不动的死按钮。
 *
 * 所以记一下「无筛选这个状态归哪一行」：只做视觉归属，不参与任何请求参数。
 * 点某一具体分组 / 食材 / 标签 / 品牌时归零，回到各页顶部的「全部 / 全部商品」。
 */
type AllRow = 'home' | 'ingredient' | 'sku' | 'brand'
const allRow = ref<AllRow>('home')

function pickAllHome() {
  allRow.value = 'home'
  void pick(null)
}

async function pickAllIngredient() {
  allRow.value = 'ingredient'
  await pickIngredient(null)
}

function pickAllSku() {
  allRow.value = 'sku'
  pickTag(null)
}

function pickAllBrand() {
  allRow.value = 'brand'
  pickBrand(null)
}

/**
 * 选一个分组。分组只作用于清单页。
 *
 * 如果当前在扫码/商品库/统计页，必须跳回首页——否则只是 store 里换了分组，
 * 界面上什么都不动，用户会以为侧栏坏了。
 * 这种情况下先只记状态（sync=false），跳过去后由 HomeView 统一拉数据。
 */
async function pick(key: GroupKey) {
  // 选了具体分组就不再是「全部」状态，视觉归属交回顶部「全部」
  allRow.value = 'home'
  if (route.path !== '/') {
    await store.setGroup(key, false)
    void router.push('/')
  } else {
    await store.setGroup(key)
  }
  emit('close')
}

/**
 * 选一个标签。标签只作用于商品库页。
 *
 * setTag 只改状态、不发请求——商品列表在 SkuListView 里，
 * 它会 watch activeTag 自己拉数据。URL 的 ?tag= 也由那个页面同步。
 */
function pickTag(id: number | null) {
  if (id !== null) allRow.value = 'sku'
  store.setTag(id)
  // 标签和品牌都筛商品库，两个一起用等于求交集，通常直接空列表。
  // 换筛选维度时把另一个清掉。
  store.setBrand(null)
  const query = id === null ? {} : { tag: String(id) }
  // 已经在商品库页就 replace（不往历史里塞一串筛选记录），否则 push 过去。
  // URL 的 ?tag= 是筛选的真源，商品库页会读它。
  if (route.path === '/skus') void router.replace({ path: '/skus', query })
  else void router.push({ path: '/skus', query })
  emit('close')
}

/**
 * 选一个品牌。和 pickTag 镜像：只改状态 + 改 URL，列表由商品库页读 URL 后自己拉。
 */
function pickBrand(id: number | null) {
  if (id !== null) allRow.value = 'sku'
  store.setBrand(id)
  store.setTag(null)
  const query = id === null ? {} : { brand: String(id) }
  if (route.path === '/skus') void router.replace({ path: '/skus', query })
  else void router.push({ path: '/skus', query })
  emit('close')
}

/**
 * 选一个食材。和分组一样只作用于清单，且两者互斥：
 * 选食材时 store 会清掉 activeGroup，选分组时反过来，避免交集空表。
 */
async function pickIngredient(key: GroupKey) {
  if (key !== null) allRow.value = 'home'
  if (route.path !== '/') {
    await store.setIngredient(key, false)
    void router.push('/')
  } else {
    await store.setIngredient(key)
  }
  emit('close')
}

/**
 * 点大类标题：筛这一整类，和选单个食材互斥（store 会清掉对方）。
 * 顺手把这一组展开——收起状态下点标题却看不到内容，会以为是没筛上。
 */
async function pickIngredientKind(key: string) {
  allRow.value = 'home'
  collapsedKinds.value[key] = false
  if (route.path !== '/') {
    await store.setIngredientKind(key, false)
    void router.push('/')
  } else {
    await store.setIngredientKind(key)
  }
  emit('close')
}

/**
 * 大类的折叠状态。只记「被收起的那些」，没记过的一律当展开——
 * 这样新增大类、换了账号都不会莫名其妙全是收起的。
 */
const collapsedKinds = ref<Record<string, boolean>>({})

function toggleKind(key: string) {
  collapsedKinds.value[key] = !collapsedKinds.value[key]
}

/**
 * 品牌平铺显示，按名称排。
 *
 * 后端是按「分类 → 排序号」返回的，那是给品牌管理页用的顺序；
 * 侧栏没有分类小标题了，再按分类排只会让人觉得顺序莫名其妙。
 * localeCompare 带 'zh' 走拼音序，中文名之间才有稳定顺序。
 */
const sortedBrands = computed(() => [...brands.value].sort((a, b) => a.name.localeCompare(b.name, 'zh')))

// ---------------------------------------------------------------------------
// 分组：新建 / 改名 / 删除
// ---------------------------------------------------------------------------

async function createGroup() {
  const name = newGroupName.value.trim()
  if (!name || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await api.post('/api/groups', { name })
    newGroupName.value = ''
    creatingGroup.value = false
    await store.fetchGroups()
  } catch (e) {
    error.value = msg(e, '新建分组失败')
  } finally {
    busy.value = false
  }
}

/**
 * 新建输入框不在段落里常驻，而是由底部「新建分组」按钮唤出。
 *
 * 唤出后必须程序化聚焦：输入框是 v-if 刚渲染的，autofocus 在
 * 无头浏览器/iframe 里不可靠，跟就地改名同一个坑。
 */
async function toggleCreateGroup() {
  creatingTag.value = false
  if (creatingGroup.value) {
    creatingGroup.value = false
    newGroupName.value = ''
    return
  }
  creatingGroup.value = true
  error.value = ''
  await nextTick()
  groupCreateInput.value?.focus()
}

function cancelCreateGroup() {
  creatingGroup.value = false
  newGroupName.value = ''
}

async function startRename(group: Group) {
  editingGroupId.value = group.id
  editingGroupName.value = group.name
  error.value = ''
  // 等 v-if 把输入框渲染出来再聚焦，避免依赖 autofocus 的时机。
  // 同一时刻只会有一个编辑框，所以按类名取是安全的。
  await nextTick()
  const input = document.querySelector<HTMLInputElement>('.side-input-group')
  input?.focus()
  input?.select()
}

function cancelRename() {
  editingGroupId.value = null
  editingGroupName.value = ''
}

async function saveRename(group: Group) {
  const name = editingGroupName.value.trim()
  if (!name || name === group.name) {
    cancelRename()
    return
  }
  busy.value = true
  try {
    await api.patch(`/api/groups/${group.id}`, { name })
    await store.fetchGroups()
    cancelRename()
  } catch (e) {
    error.value = msg(e, '重命名失败')
  } finally {
    busy.value = false
  }
}

async function confirmDelete() {
  const group = pendingDelete.value
  if (!group || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await api.del(`/api/groups/${group.id}`)
    pendingDelete.value = null
    // 必须先刷分组（可能把 activeGroup 重置成 null），再刷列表；
    // 并行的话列表可能还用着已删除的 group id，查出来是空的
    await store.fetchGroups()
    await store.fetchItems()
  } catch (e) {
    error.value = msg(e, '删除失败')
  } finally {
    busy.value = false
  }
}

// ---------------------------------------------------------------------------
// 标签：新建 / 改名 / 删除
// ---------------------------------------------------------------------------

async function createTag() {
  const name = newTagName.value.trim()
  if (!name || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await api.post('/api/tags', { name })
    newTagName.value = ''
    creatingTag.value = false
    await store.fetchTags()
  } catch (e) {
    error.value = msg(e, '新建标签失败')
  } finally {
    busy.value = false
  }
}

async function toggleCreateTag() {
  creatingGroup.value = false
  if (creatingTag.value) {
    creatingTag.value = false
    newTagName.value = ''
    return
  }
  creatingTag.value = true
  error.value = ''
  await nextTick()
  tagCreateInput.value?.focus()
}

function cancelCreateTag() {
  creatingTag.value = false
  newTagName.value = ''
}

async function startRenameTag(tag: Tag) {
  editingTagId.value = tag.id
  editingTagName.value = tag.name
  error.value = ''
  await nextTick()
  const input = document.querySelector<HTMLInputElement>('.side-input-tag')
  input?.focus()
  input?.select()
}

function cancelRenameTag() {
  editingTagId.value = null
  editingTagName.value = ''
}

async function saveRenameTag(tag: Tag) {
  const name = editingTagName.value.trim()
  if (!name || name === tag.name) {
    cancelRenameTag()
    return
  }
  busy.value = true
  try {
    await api.patch(`/api/tags/${tag.id}`, { name })
    await store.fetchTags()
    // 商品卡片上显示的是标签名（后端 join 出来的），改名后列表得重载
    store.touchSkus()
    cancelRenameTag()
  } catch (e) {
    error.value = msg(e, '重命名失败')
  } finally {
    busy.value = false
  }
}

async function confirmDeleteTag() {
  const tag = pendingDeleteTag.value
  if (!tag || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await api.del(`/api/tags/${tag.id}`)
    pendingDeleteTag.value = null
    // 先刷标签（可能把 activeTag 重置成 null），再让商品库重载
    await store.fetchTags()
    store.touchSkus()
  } catch (e) {
    error.value = msg(e, '删除失败')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <aside class="app-side" :class="{ 'is-open': open }">
    <div class="side-head">
      <span class="side-brand">保质期管家</span>
      <button class="side-close" type="button" aria-label="收起侧栏" @click="emit('close')">
        ×
      </button>
    </div>

    <!--
      中间两段放进独立滚动区：分组/标签再多也只滚这一块，
      底部那组固定入口（新建 / 页面导航）永远可见。
      横屏或分组很多时尤其重要，否则「新建分组」会被推到屏幕外。
    -->
    <div class="side-scroll">
      <!-- ---------- 上段：分组（作用于首页清单） ---------- -->
      <p class="side-section">分组</p>

    <!-- 新建框由底部「新建分组」按钮唤出，回车保存、Esc 取消 -->
    <form
      v-if="creatingGroup"
      class="side-new side-new-inline"
      @submit.prevent="createGroup"
    >
      <input
        ref="groupCreateInput"
        v-model="newGroupName"
        class="side-input"
        maxlength="20"
        placeholder="新分组名称"
        @keyup.esc="cancelCreateGroup"
      />
      <button class="side-add" type="submit" :disabled="busy || !newGroupName.trim()">＋</button>
    </form>

    <nav class="side-nav">
      <button
        class="side-item"
        type="button"
        :class="{
          'is-active':
            activeGroup === null &&
            activeIngredient === null &&
            activeIngredientKind === null &&
            allRow !== 'ingredient' &&
            route.path === '/',
        }"
        @click="pickAllHome()"
      >
        <span class="side-name">全部</span>
        <span class="side-count">{{ activeTotal }}</span>
      </button>

      <div
        v-for="group in groups"
        :key="group.id"
        class="side-row"
        :class="{ 'is-active': activeGroup === group.id && route.path === '/' }"
      >
        <input
          v-if="editingGroupId === group.id"
          v-model="editingGroupName"
          class="side-input side-input-edit side-input-group"
          maxlength="20"
          @keyup.enter="saveRename(group)"
          @keyup.esc="cancelRename"
          @blur="cancelRename"
        />
        <template v-else>
          <button class="side-item side-item-plain" type="button" @click="pick(group.id)">
            <span class="side-name">{{ group.name }}</span>
            <span class="side-count">{{ group.count }}</span>
          </button>
          <button
            class="side-op"
            type="button"
            aria-label="重命名"
            title="重命名"
            @click.stop="startRename(group)"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M4 20h4L20 8l-4-4L4 16v4Z" />
            </svg>
          </button>
          <button
            class="side-op side-op-danger"
            type="button"
            aria-label="删除分组"
            title="删除分组"
            @click.stop="pendingDelete = group"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
        </template>
      </div>

      <button
        class="side-item"
        type="button"
        :class="{ 'is-active': activeGroup === 'none' && route.path === '/' }"
        @click="pick('none')"
      >
        <span class="side-name side-name-muted">未分组</span>
        <span class="side-count">{{ ungrouped }}</span>
      </button>
    </nav>

    <!-- ---------- 下段：标签（作用于商品库） ---------- -->
    <p class="side-section">标签</p>

    <form v-if="creatingTag" class="side-new side-new-inline" @submit.prevent="createTag">
      <input
        ref="tagCreateInput"
        v-model="newTagName"
        class="side-input"
        maxlength="12"
        placeholder="新标签名称"
        @keyup.esc="cancelCreateTag"
      />
      <button class="side-add" type="submit" :disabled="busy || !newTagName.trim()">＋</button>
    </form>

    <nav class="side-nav">
      <button
        class="side-item"
        type="button"
        :class="{
          'is-active': activeTag === null && activeBrand === null && allRow !== 'brand' && route.path === '/skus',
        }"
        @click="pickAllSku()"
      >
        <span class="side-name">全部商品</span>
        <span class="side-count">{{ skuTotal }}</span>
      </button>

      <div
        v-for="tag in tags"
        :key="tag.id"
        class="side-row"
        :class="{ 'is-active': activeTag === tag.id }"
      >
        <input
          v-if="editingTagId === tag.id"
          v-model="editingTagName"
          class="side-input side-input-edit side-input-tag"
          maxlength="12"
          @keyup.enter="saveRenameTag(tag)"
          @keyup.esc="cancelRenameTag"
          @blur="cancelRenameTag"
        />
        <template v-else>
          <button class="side-item side-item-plain" type="button" @click="pickTag(tag.id)">
            <span class="side-name">{{ tag.name }}</span>
            <span class="side-count">{{ tag.count }}</span>
          </button>
          <button
            class="side-op"
            type="button"
            aria-label="重命名标签"
            title="重命名标签"
            @click.stop="startRenameTag(tag)"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M4 20h4L20 8l-4-4L4 16v4Z" />
            </svg>
          </button>
          <button
            class="side-op side-op-danger"
            type="button"
            aria-label="删除标签"
            title="删除标签"
            @click.stop="pendingDeleteTag = tag"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
        </template>
      </div>
    </nav>

      <!-- ---------- 第三段：品牌（也作用于商品库，平铺按名称排） ---------- -->
      <div class="side-section-row">
        <p class="side-section">品牌</p>
        <RouterLink class="side-section-link" to="/brands">管理</RouterLink>
      </div>

      <nav class="side-nav">
        <!-- 品牌段的「全部品牌」是正经单选项：点它就选中它，
             顶部「全部商品」自动让位（allRow 记着归属），全栏始终只亮一行。 -->
        <button
          class="side-item"
          type="button"
          :class="{
            'is-active':
              activeBrand === null && activeTag === null && allRow === 'brand' && route.path === '/skus',
          }"
          @click="pickAllBrand()"
        >
          <span class="side-name">全部品牌</span>
          <span class="side-count">{{ skuTotal }}</span>
        </button>

        <button
          v-for="brand in sortedBrands"
          :key="brand.id"
          class="side-item"
          type="button"
          :class="{ 'is-active': activeBrand === brand.id && route.path === '/skus' }"
          @click="pickBrand(brand.id)"
        >
          <span class="side-name">{{ brand.name }}</span>
          <span class="side-count">{{ brand.count }}</span>
        </button>

        <p v-if="!brands.length" class="side-empty">
          还没有品牌。在商品档案里填品牌时可以顺手新建，也可以去「管理」里加。
        </p>
      </nav>

      <!-- ---------- 第四段：食材（作用于清单，和分组是两个维度，可叠加） ---------- -->
      <div class="side-section-row">
        <p class="side-section">食材</p>
        <RouterLink class="side-section-link" to="/ingredients">管理</RouterLink>
      </div>

      <nav class="side-nav">
        <!-- 「全部食材」是正经单选项：点它就选中它，顶部「全部」自动让位。
             全栏永远只有一行高亮，不会两行同亮，也不会点了没反应。 -->
        <button
          class="side-item"
          type="button"
          :class="{
            'is-active':
              activeIngredient === null &&
              activeIngredientKind === null &&
              activeGroup === null &&
              allRow === 'ingredient' &&
              route.path === '/',
          }"
          @click="pickAllIngredient()"
        >
          <span class="side-name">全部食材</span>
          <span class="side-count">{{ activeTotal }}</span>
        </button>

        <!-- 大类 → 该类在库食材。大类行点筛整类，箭头只切换展开 -->
        <template v-for="group in ingredientGroups" :key="group.key">
          <div
            class="side-row side-kind"
            :class="{ 'is-active': activeIngredientKind === group.key && route.path === '/' }"
          >
            <button
              class="side-item side-item-plain side-item-kind"
              type="button"
              @click="pickIngredientKind(group.key)"
            >
              <span class="side-name">{{ group.label }}</span>
              <span class="side-count">{{ group.count }}</span>
            </button>
            <button
              class="side-kind-toggle"
              type="button"
              :class="{ 'is-open': !collapsedKinds[group.key] }"
              :aria-expanded="!collapsedKinds[group.key]"
              :aria-label="`展开或收起${group.label}`"
              @click.stop="toggleKind(group.key)"
            >
              <svg class="kind-chev" viewBox="0 0 24 24" aria-hidden="true">
                <path d="m9 6 6 6-6 6" />
              </svg>
            </button>
          </div>

          <button
            v-for="ing in group.items"
            v-show="!collapsedKinds[group.key]"
            :key="ing.id"
            class="side-item side-item-child"
            type="button"
            :class="{ 'is-active': activeIngredient === ing.id && route.path === '/' }"
            @click="pickIngredient(ing.id)"
          >
            <span class="side-name">{{ ing.name }}</span>
            <span class="side-count">{{ ing.item_count }}</span>
          </button>
        </template>

        <button
          v-if="untaggedCount"
          class="side-item"
          type="button"
          :class="{ 'is-active': activeIngredient === 'none' && route.path === '/' }"
          @click="pickIngredient('none')"
        >
          <span class="side-name side-name-muted">未归类</span>
          <span class="side-count">{{ untaggedCount }}</span>
        </button>

        <p v-if="!stockedIngredients.length && !untaggedCount" class="side-empty">
          还没有在库食材。食材是给商品挂的归类，去「管理」里加。
        </p>
      </nav>

      <p v-if="error" class="side-error">{{ error }}</p>
    </div>

    <div class="side-bottom">
      <!--
        固定入口区：新建分组 / 新建标签 与 商品库/扫码/统计/设置 **完全同级**。
        六项同一套样式（图标在上、文字在下），只是排成两行，
        不再是「段内的附属按钮 + 底部的导航」那种两层结构。

        手机端只留前两个（后四个在底部 TabBar 里已有），所以是 2 列一行。
      -->
      <nav class="side-links">
        <button
          class="side-item side-item-link"
          type="button"
          :class="{ 'is-active': creatingGroup }"
          :aria-expanded="creatingGroup"
          @click="toggleCreateGroup"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>
          <span class="side-name">新建分组</span>
        </button>
        <button
          class="side-item side-item-link"
          type="button"
          :class="{ 'is-active': creatingTag }"
          :aria-expanded="creatingTag"
          @click="toggleCreateTag"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>
          <span class="side-name">新建标签</span>
        </button>

        <RouterLink
          to="/skus"
          class="side-item side-item-link side-link-nav"
          active-class="is-active"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 8.5 12 4l8 4.5v7L12 20l-8-4.5v-7Z" />
            <path d="M4 8.5 12 13l8-4.5M12 13v7" />
          </svg>
          <span class="side-name">商品库</span>
        </RouterLink>
        <RouterLink
          to="/scan"
          class="side-item side-item-link side-link-nav"
          active-class="is-active"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 8V6a2 2 0 0 1 2-2h2M16 4h2a2 2 0 0 1 2 2v2M20 16v2a2 2 0 0 1-2 2h-2M8 20H6a2 2 0 0 1-2-2v-2" />
          </svg>
          <span class="side-name">扫码</span>
        </RouterLink>
        <RouterLink
          to="/stats"
          class="side-item side-item-link side-link-nav"
          active-class="is-active"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M5 19v-7M12 19V5M19 19v-4" />
          </svg>
          <span class="side-name">统计</span>
        </RouterLink>
        <RouterLink
          to="/settings"
          class="side-item side-item-link side-link-nav"
          active-class="is-active"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="12" cy="12" r="3.2" />
            <path
              d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z"
            />
          </svg>
          <span class="side-name">设置</span>
        </RouterLink>
      </nav>
      <p class="side-tip">分组、食材管清单；标签、品牌管商品库</p>
    </div>

    <!-- 删除分组确认：不用 window.confirm，预览面板/iframe 里可能被拦 -->
    <div v-if="pendingDelete" class="side-modal-mask" @click.self="pendingDelete = null">
      <div class="side-modal">
        <p class="side-modal-title">删除分组「{{ pendingDelete.name }}」？</p>
        <p class="side-modal-desc">
          组内 {{ pendingDelete.count }} 件在库物品会变成「未分组」，不会被删除。
        </p>
        <div class="side-modal-actions">
          <button class="btn" type="button" @click="pendingDelete = null">取消</button>
          <button class="btn btn-danger" type="button" :disabled="busy" @click="confirmDelete">
            删除分组
          </button>
        </div>
      </div>
    </div>

    <!-- 删除标签确认 -->
    <div v-if="pendingDeleteTag" class="side-modal-mask" @click.self="pendingDeleteTag = null">
      <div class="side-modal">
        <p class="side-modal-title">删除标签「{{ pendingDeleteTag.name }}」？</p>
        <p class="side-modal-desc">
          {{ pendingDeleteTag.count }} 个商品会少掉这个标签，商品本身不会被删除。
        </p>
        <div class="side-modal-actions">
          <button class="btn" type="button" @click="pendingDeleteTag = null">取消</button>
          <button class="btn btn-danger" type="button" :disabled="busy" @click="confirmDeleteTag">
            删除标签
          </button>
        </div>
      </div>
    </div>
  </aside>
</template>
