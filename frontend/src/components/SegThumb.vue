<!-- 分段控件滑块：放进任意含 .is-active 子项的容器内，实测选中项位置并平滑滑动 -->
<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps<{ activeSelector?: string }>()

const el = ref<HTMLElement | null>(null)
const thumb = ref({ left: 0, top: 0, width: 0, height: 0, ready: false })
let observer: MutationObserver | undefined
let resizer: ResizeObserver | undefined

function measure() {
  const host = el.value?.parentElement
  if (!host) return
  const btn = host.querySelector<HTMLElement>(props.activeSelector ?? '.is-active')
  if (!btn) return
  thumb.value = {
    left: btn.offsetLeft,
    top: btn.offsetTop,
    width: btn.offsetWidth,
    height: btn.offsetHeight,
    ready: true,
  }
}

onMounted(() => {
  const host = el.value?.parentElement
  if (!host) return
  void nextTick(measure)
  observer = new MutationObserver(measure)
  observer.observe(host, { attributes: true, attributeFilter: ['class'], subtree: true, childList: true })
  resizer = new ResizeObserver(measure)
  resizer.observe(host)
  void document.fonts.ready.then(measure)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  resizer?.disconnect()
})
</script>

<template>
  <span
    ref="el"
    class="seg-thumb"
    :class="{ 'is-ready': thumb.ready }"
    :style="{
      width: `${thumb.width}px`,
      height: `${thumb.height}px`,
      transform: `translate(${thumb.left}px, ${thumb.top}px)`,
    }"
    aria-hidden="true"
  />
</template>
