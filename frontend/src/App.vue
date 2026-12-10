<!--
  应用外壳（根组件）。
  - 布局：左侧分组栏 + 主内容列 + 底部 TabBar。
  - 侧栏形态由 CSS 断点决定（≥900px 常驻），这里只管抽屉的开合状态。
  - 全局的东西（顶栏、全局 toast、登录遮罩）都加在这个文件里。
  - 具体页面在 src/views/，路由表在 src/router/index.ts。
-->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { RouterView, useRoute } from 'vue-router'

import SideBar from '@/components/SideBar.vue'
import TabBar from '@/components/TabBar.vue'
import { useItemsStore } from '@/stores/items'

const route = useRoute()
const store = useItemsStore()

// 表单类页面（meta.hideTab）走全屏：不显示底部导航，也不需要分组抽屉
const showTab = computed(() => !route.meta.hideTab)
const sideOpen = ref(false)

/**
 * 手机顶栏那个抽屉按钮上显示什么。
 *
 * 侧栏现在有四段：分组和食材管清单，标签和品牌管商品库。按钮文案必须跟着当前页面走，
 * 否则在商品库页点开侧栏，标题写着「早餐」却看不出那是标签还是分组。
 * 品牌优先：标签和品牌互斥，同时有值时一定是品牌刚被点过。
 */
const toggleLabel = computed(() => {
  if (route.path === '/skus') {
    return store.activeBrandName || store.activeTagName || '全部商品'
  }
  if (route.path === '/') {
    // 食材筛选会盖住分组标题（页头也是这么显示的），两边口径保持一致。
    // 单个食材和整类共用同一个标签计算属性：同一维度只有一种生效
    if (store.activeIngredientLabel) return `食材 · ${store.activeIngredientLabel}`
    return store.activeGroupName || '全部分组'
  }
  return '分组、标签、品牌与食材'
})

// 换页面时收起抽屉，避免返回列表时它还开着
watch(
  () => route.fullPath,
  () => {
    sideOpen.value = false
  },
)

// 分组 / 标签 / 品牌 / 食材 / 分类位置都是全局数据（侧栏 + 表单下拉都读它），在外壳里拉一次
onMounted(() => {
  void store.fetchConfig()
  void store.fetchGroups()
  void store.fetchTags()
  void store.fetchBrands()
  void store.fetchOptions()
  void store.fetchIngredients()
})
</script>

<template>
  <div class="app-shell" :class="{ 'has-toggle': showTab }">
    <!-- 表单页（录入/编辑）不渲染侧栏：宽屏下它常驻可点，
         填到一半误点分组会直接跳回首页、丢掉未保存的内容 -->
    <SideBar v-if="showTab" :open="sideOpen" @close="sideOpen = false" />

    <div class="app-col">
      <main class="app-main">
        <RouterView />
      </main>
    </div>

    <TabBar v-if="showTab" />

    <button v-if="showTab" class="side-toggle" type="button" @click="sideOpen = true">
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M4 7h16M4 12h16M4 17h10" />
      </svg>
      <span>{{ toggleLabel }}</span>
    </button>

    <div v-if="sideOpen" class="side-mask" @click="sideOpen = false" />
  </div>
</template>
