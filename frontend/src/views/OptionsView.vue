<!--
  分类 / 位置管理页。

  【为什么要有这一页】
  这两个字段原来是前端写死的候选项（options.ts），库里实际在用「冲饮」「速冻食品」
  这些反倒不在候选里；手机上的 datalist 还经常不弹，看起来就像「改不动」。
  现在候选收进后端字典表，界面上能建、能改名、能删。

  【改名为什么危险】
  items / skus 上存的是**文本**，不是 id。所以改名必须连带 UPDATE 那些记录，
  否则用户会觉得「改了等于没改」。这一步在 service.rename_option 里做，
  返回的 changed 就是被一起改掉的记录数，页面上要说清楚。

  【删除为什么会被拒】
  还有记录在用时后端直接 409。删候选的语义是「以后别再选它」，
  不是把这些记录的分类抹掉——那等于悄悄改数据，用户下次看清单会以为分类丢了。
  页面上把按钮置灰 + 写明「N 条在用」，比让用户点了再报错友好。

  【入口】设置页「商品」组 + 侧栏没有位置了，手机上从设置进。
-->
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'

import { api } from '@/api/client'
import { useItemsStore } from '@/stores/items'
import type { OptionItem, OptionsPayload } from '@/types'

type Kind = 'category' | 'location'

const store = useItemsStore()

const rows = ref<OptionItem[]>([])
const loading = ref(true)
const acting = ref(false)
const flash = ref('')
const error = ref('')

const KIND_LABEL: Record<Kind, string> = { category: '分类', location: '位置' }
/** 模板里按这个顺序渲染两段（模板表达式不认 TS 的 as const，所以放这儿） */
const kinds: Kind[] = ['category', 'location']

/** 两段各自的新建输入框 */
const newNames = ref<Record<Kind, string>>({ category: '', location: '' })

/** 就地改名：同一时刻只展开一行 */
const editingId = ref<number | null>(null)
const editName = ref('')

const pendingDelete = ref<OptionItem | null>(null)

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

const categories = computed(() => rows.value.filter((r) => r.kind === 'category'))
const locations = computed(() => rows.value.filter((r) => r.kind === 'location'))

/** 被引用的总条数，页头副标题用 */
const usedTotal = computed(() => rows.value.filter((r) => r.count > 0).length)

async function load() {
  try {
    const data = await api.get<OptionsPayload>('/api/options')
    rows.value = [...data.categories, ...data.locations]
    error.value = ''
  } catch (e) {
    error.value = msg(e, '加载失败')
  } finally {
    loading.value = false
  }
}

/**
 * 写操作之后的统一刷新。
 *
 * 分类 / 位置是文本字段，改名会直接改到 items 和 skus 上，所以三样都要刷：
 * 候选（下拉）、清单（首页卡片显示分类）、商品库（卡片同样显示）。
 */
async function refresh() {
  await store.fetchOptions()
  await Promise.all([store.fetchItems(), load()])
  store.touchSkus()
}

async function create(kind: Kind) {
  const name = newNames.value[kind].trim()
  if (!name || acting.value) return
  const list = kind === 'category' ? categories.value : locations.value
  if (list.some((o) => o.name === name)) {
    error.value = `已经有「${name}」这个${KIND_LABEL[kind]}了`
    return
  }
  acting.value = true
  error.value = ''
  try {
    await api.post<OptionItem>('/api/options', { kind, name })
    newNames.value[kind] = ''
    await refresh()
    showFlash(`已添加${KIND_LABEL[kind]}「${name}」`)
  } catch (e) {
    error.value = msg(e, '新建失败')
  } finally {
    acting.value = false
  }
}

async function startEdit(option: OptionItem) {
  if (acting.value) return
  editingId.value = option.id
  editName.value = option.name
  error.value = ''
  await nextTick()
  const input = document.querySelector<HTMLInputElement>('.opt-manage-edit input')
  input?.focus()
  input?.select()
}

function cancelEdit() {
  editingId.value = null
  editName.value = ''
}

async function save(option: OptionItem) {
  const name = editName.value.trim()
  if (!name) {
    error.value = '名称不能为空'
    return
  }
  if (name === option.name) {
    cancelEdit()
    return
  }
  const list = option.kind === 'category' ? categories.value : locations.value
  if (list.some((o) => o.id !== option.id && o.name === name)) {
    error.value = `已经有「${name}」这个${KIND_LABEL[option.kind]}了`
    return
  }
  acting.value = true
  error.value = ''
  try {
    const res = await api.patch<OptionItem & { changed: number }>(
      `/api/options/${option.id}`,
      { name },
    )
    cancelEdit()
    await refresh()
    showFlash(
      res.changed
        ? `已改成「${name}」，${res.changed} 条记录跟着改了`
        : `已改成「${name}」，没有记录用到它`,
    )
  } catch (e) {
    error.value = msg(e, '保存失败')
  } finally {
    acting.value = false
  }
}

async function confirmDelete() {
  const option = pendingDelete.value
  if (!option || acting.value) return
  acting.value = true
  error.value = ''
  try {
    await api.del(`/api/options/${option.id}`)
    pendingDelete.value = null
    if (editingId.value === option.id) cancelEdit()
    await refresh()
    showFlash(`已删除${KIND_LABEL[option.kind]}「${option.name}」`)
  } catch (e) {
    // 409：还有记录在用。后端文案已经说清楚了，直接显示
    error.value = msg(e, '删除失败')
    pendingDelete.value = null
  } finally {
    acting.value = false
  }
}

onMounted(load)
</script>

<template>
  <section>
    <header class="page-head">
      <div>
        <h1 class="title">分类与位置</h1>
        <p class="subtitle">
          {{ categories.length }} 个分类 · {{ locations.length }} 个位置 · {{ usedTotal }} 项在用
        </p>
      </div>
      <div class="head-actions">
        <RouterLink class="head-link" to="/">物品清单</RouterLink>
      </div>
    </header>

    <p class="brand-hint">
      这两个是录入时的下拉候选。改名会把已经用着这个名字的记录一起改掉；不在用的才能删。
    </p>

    <p v-if="flash" class="flash">{{ flash }}</p>
    <p v-if="error" class="state state-error">{{ error }}</p>
    <p v-if="loading" class="state">加载中…</p>

    <template v-else>
      <section v-for="kind in kinds" :key="kind" class="opt-manage-section">
        <h2 class="opt-manage-title">
          {{ KIND_LABEL[kind] }}
          <span class="opt-manage-count">{{ kind === 'category' ? categories.length : locations.length }}</span>
        </h2>

        <form class="card opt-manage-create" @submit.prevent="create(kind)">
          <input
            v-model="newNames[kind]"
            type="text"
            maxlength="20"
            :placeholder="kind === 'category' ? `新分类名，如 烘焙` : `新位置，如 阳台柜`"
            :aria-label="`新${KIND_LABEL[kind]}名`"
          />
          <button
            class="btn btn-primary opt-manage-create-btn"
            type="submit"
            :disabled="acting || !newNames[kind].trim()"
          >
            添加
          </button>
        </form>

        <ul v-if="(kind === 'category' ? categories : locations).length" class="item-list">
          <li v-for="o in kind === 'category' ? categories : locations" :key="o.id">
            <div class="opt-manage-item" :class="{ 'is-open': editingId === o.id }">
              <button
                class="opt-manage-head"
                type="button"
                :aria-expanded="editingId === o.id"
                @click="editingId === o.id ? cancelEdit() : startEdit(o)"
              >
                <span class="opt-manage-name">{{ o.name }}</span>
                <span class="opt-manage-used" :class="{ 'is-zero': !o.count }">
                  {{ o.count ? `${o.count} 条在用` : '没在用' }}
                </span>
                <span class="chev brand-chev" :class="{ 'is-down': editingId === o.id }" />
              </button>

              <div v-if="editingId === o.id" class="opt-manage-edit">
                <label class="brand-field">
                  <span class="brand-field-label">名称</span>
                  <input
                    v-model="editName"
                    type="text"
                    maxlength="20"
                    @keyup.enter="save(o)"
                    @keyup.esc="cancelEdit"
                  />
                </label>

                <p v-if="o.count" class="opt-manage-warn">
                  改名会把 {{ o.count }} 条记录上的「{{ o.name }}」一起改掉，不会丢数据。
                </p>

                <div class="brand-edit-actions">
                  <button
                    class="btn btn-danger-text"
                    type="button"
                    :disabled="acting || o.count > 0"
                    :title="o.count ? `还有 ${o.count} 条记录在用，不能删` : '删除这个候选'"
                    @click="pendingDelete = o"
                  >
                    删除
                  </button>
                  <button
                    class="btn btn-primary"
                    type="button"
                    :disabled="acting || !editName.trim()"
                    @click="save(o)"
                  >
                    保存
                  </button>
                </div>
              </div>
            </div>
          </li>
        </ul>
        <p v-else class="side-empty">还没有{{ KIND_LABEL[kind] }}，在上面加一个。</p>
      </section>
    </template>

    <!-- 删除确认：不用 window.confirm，预览面板/iframe 里可能被拦 -->
    <div v-if="pendingDelete" class="side-modal-mask" @click.self="pendingDelete = null">
      <div class="side-modal">
        <p class="side-modal-title">
          删除{{ KIND_LABEL[pendingDelete.kind] }}「{{ pendingDelete.name }}」？
        </p>
        <p class="side-modal-desc">
          没有记录在用它，删掉只是以后下拉里不再出现，已有数据不受影响。
        </p>
        <div class="side-modal-actions">
          <button class="btn" type="button" @click="pendingDelete = null">取消</button>
          <button class="btn btn-danger" type="button" :disabled="acting" @click="confirmDelete">
            删除
          </button>
        </div>
      </div>
    </div>
  </section>
</template>
