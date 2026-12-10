<!--
  录入选择层。首页右下角的 + 不再直接进录入页，先问一句「录什么」。

  为什么必须分开：两种录入落的是两张表，字段和后果完全不同——
  商品录入 = 入库一件东西（数量、保质期、位置），会出现在清单里；
  食材录入 = 往字典里加一个分类词（鸡蛋、白菜），不进清单，只给商品挂、
  给食记对菜谱用。混在一个「录入」里，用户会以为食材录完就等于买了。

  【加一种录入】在 .create-list 里加一条 RouterLink + 对应路由即可。
  【改文案】两处 create-note 各自说清「落哪张表」。
-->
<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'
import { RouterLink } from 'vue-router'

const emit = defineEmits<{ (e: 'close'): void }>()

/** Esc 关闭：桌面端用户的习惯，顺手给上 */
function onKey(event: KeyboardEvent) {
  if (event.key === 'Escape') emit('close')
}

// 打开期间锁住背景滚动，否则手机上滑动会带动后面的清单
onMounted(() => {
  document.addEventListener('keydown', onKey)
  document.body.classList.add('create-open')
})
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKey)
  document.body.classList.remove('create-open')
})
</script>

<template>
  <div class="create-mask" role="presentation" @click.self="emit('close')">
    <div class="create-sheet" role="dialog" aria-modal="true" aria-labelledby="create-title">
      <p id="create-title" class="create-title">录入什么？</p>
      <p class="create-desc">两种录入落的是两张表，选错要重填。</p>

      <div class="create-list">
        <RouterLink class="create-opt" to="/item/new" @click="emit('close')">
          <span class="create-ico create-ico-goods" aria-hidden="true">
            <svg viewBox="0 0 24 24">
              <path d="M4 8.5 12 4l8 4.5v7L12 20l-8-4.5v-7Z" />
              <path d="M4 8.5 12 13l8-4.5M12 13v7" />
            </svg>
          </span>
          <span class="create-body">
            <span class="create-name">商品录入</span>
            <span class="create-note">入库一件东西：名称、数量、保质期、放哪</span>
          </span>
          <span class="create-arrow" aria-hidden="true">›</span>
        </RouterLink>

        <RouterLink class="create-opt" to="/ingredients?new=1" @click="emit('close')">
          <span class="create-ico create-ico-ing" aria-hidden="true">
            <svg viewBox="0 0 24 24">
              <path d="M20 4C11 4 4 9 4 18c0 1 .3 2 .3 2" />
              <path d="M20 4c0 9-6 14-13 14" />
            </svg>
          </span>
          <span class="create-body">
            <span class="create-name">食材录入</span>
            <span class="create-note">加一个分类词：鸡蛋、白菜，食记按它对菜谱</span>
          </span>
          <span class="create-arrow" aria-hidden="true">›</span>
        </RouterLink>
      </div>

      <p class="create-tip">
        只建商品档案（不带数量和保质期）在
        <RouterLink class="link" to="/skus" @click="emit('close')">商品库 → 新建</RouterLink>
      </p>

      <button class="btn create-cancel" type="button" @click="emit('close')">取消</button>
    </div>
  </div>
</template>
