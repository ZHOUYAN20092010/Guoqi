<!--
  通用确认弹层。
  样式复用 .side-modal（见 style.css），和删除确认长得一致。

  【用法】<ConfirmDialog :open="yes" title="…" desc="…" confirm-text="删除"
                       :danger="true" @cancel="yes = false" @confirm="doIt" />
  不要用 window.confirm：预览面板 / iframe 里可能被浏览器拦掉，而且样式不统一。
-->
<script setup lang="ts">
withDefaults(
  defineProps<{
    open: boolean
    title: string
    desc?: string
    confirmText?: string
    cancelText?: string
    /** true 用红色确认按钮，只给真正会造成损失的操作 */
    danger?: boolean
    busy?: boolean
  }>(),
  {
    desc: '',
    confirmText: '确定',
    cancelText: '取消',
    danger: false,
    busy: false,
  },
)

const emit = defineEmits<{ cancel: []; confirm: [] }>()
</script>

<template>
  <div v-if="open" class="side-modal-mask" @click.self="emit('cancel')">
    <div class="side-modal" role="dialog" aria-modal="true" :aria-label="title">
      <p class="side-modal-title">{{ title }}</p>
      <p v-if="desc" class="side-modal-desc">{{ desc }}</p>
      <div class="side-modal-actions">
        <button class="btn" type="button" @click="emit('cancel')">{{ cancelText }}</button>
        <button
          class="btn"
          :class="danger ? 'btn-danger' : 'btn-primary'"
          type="button"
          :disabled="busy"
          @click="emit('confirm')"
        >
          {{ confirmText }}
        </button>
      </div>
    </div>
  </div>
</template>
