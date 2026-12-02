<!--
  分类 / 位置选择器：下拉 + 就地新建。

  【为什么不再是 input + datalist】
  datalist 在手机上（iOS Safari、微信内置浏览器）大多不弹候选，
  用户看到的只是「一个改不动的输入框」；而且候选原来硬编码在前端，
  和库里真实在用的分类（冲饮、速冻食品…）完全对不上。
  换成 select 之后：移动端一定会弹原生选择器，候选也只剩库里真有的值。

  【为什么要就地新建】
  下拉只能选已有项，遇到没录过的分类还得先跑一趟管理页，太绕。
  这里「＋」展开一行输入，保存后自动选中新值——建完就走，不用离开表单。

  【旧值兜底】
  记录上的文本可能不在字典里（导入的老数据、字典还没收编的情况），
  此时补一个「xxx（旧值）」选项，否则 select 会显示成空，看着像数据丢了。
-->
<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

import { api } from '@/api/client'
import { useItemsStore } from '@/stores/items'
import type { OptionItem } from '@/types'

const props = withDefaults(
  defineProps<{
    modelValue: string
    kind: 'category' | 'location'
    /** 「分类」「位置」，用在 placeholder 和新建提示里 */
    label: string
    /** 不选时显示什么 */
    emptyLabel?: string
  }>(),
  { emptyLabel: '不填' },
)

const emit = defineEmits<{ 'update:modelValue': [value: string] }>()

const store = useItemsStore()

const options = computed<OptionItem[]>(() =>
  props.kind === 'category' ? store.categories : store.locations,
)

/** 记录上的值不在候选里：补一条，别让 select 显示成空 */
const orphan = computed(() =>
  props.modelValue && !options.value.some((o) => o.name === props.modelValue)
    ? props.modelValue
    : '',
)

const open = ref(false)
const draft = ref('')
const busy = ref(false)
const error = ref('')
const inputEl = ref<HTMLInputElement | null>(null)

watch(open, async (next) => {
  if (!next) {
    draft.value = ''
    error.value = ''
    return
  }
  // 弹层刚渲染出来，聚焦要等一拍
  await nextTick()
  inputEl.value?.focus()
})

function close() {
  open.value = false
}

function pick(event: Event) {
  emit('update:modelValue', (event.target as HTMLSelectElement).value)
}

async function create() {
  const name = draft.value.trim()
  if (!name || busy.value) return
  // 已经有同名：直接选中，不重复建（后端也会返回已有的那条）
  const existing = options.value.find((o) => o.name === name)
  if (existing) {
    emit('update:modelValue', existing.name)
    open.value = false
    return
  }
  busy.value = true
  error.value = ''
  try {
    await api.post<OptionItem>('/api/options', { kind: props.kind, name })
    await store.fetchOptions()
    emit('update:modelValue', name)
    open.value = false
  } catch (e) {
    error.value = e instanceof Error ? e.message : '新建失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="opt-picker">
    <div class="opt-select-row">
      <select :value="modelValue" :aria-label="label" @change="pick">
        <option value="">{{ emptyLabel }}</option>
        <option v-if="orphan" :value="orphan">{{ orphan }}（旧值）</option>
        <option v-for="o in options" :key="o.id" :value="o.name">{{ o.name }}</option>
      </select>
      <button
        class="opt-add-btn"
        type="button"
        :aria-expanded="open"
        :title="`新建${label}`"
        @click="open = true"
      >
        ＋
      </button>
    </div>
  </div>

  <!-- 新建用弹层，不在行内展开：表单里分类和位置是并排的两个半宽格子，
       行内输入框只有 150px 左右，名字稍长就被截成「时验证分类」 -->
  <div v-if="open" class="side-modal-mask" @click.self="close">
    <form class="side-modal" @submit.prevent="create">
      <p class="side-modal-title">新建{{ label }}</p>
      <input
        ref="inputEl"
        v-model="draft"
        class="opt-modal-input"
        type="text"
        maxlength="20"
        :placeholder="kind === 'category' ? '比如：烘焙' : '比如：阳台柜'"
        :aria-label="`新${label}名`"
      />
      <p v-if="error" class="opt-add-error">{{ error }}</p>
      <div class="side-modal-actions">
        <button class="btn" type="button" @click="close">取消</button>
        <button class="btn btn-primary" type="submit" :disabled="busy || !draft.trim()">
          {{ busy ? '…' : '添加' }}
        </button>
      </div>
    </form>
  </div>
</template>
