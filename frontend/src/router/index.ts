/**
 * 路由表。四条一级路由对应底部四个 tab。
 *
 * 【加一个页面】
 * 1. 在 src/views/ 下建 XxxView.vue；
 * 2. 在 routes 里加一条（照着现有的懒加载写法）；
 * 3. 需要底部入口的话，再去 components/TabBar.vue 的 tabs 里加一项。
 */
import { createRouter, createWebHistory } from 'vue-router'

import { INGRESS_PREFIX } from '@/utils/base'

const router = createRouter({
  // ingress 面板下页面前缀是 /api/hassio_ingress/<token>，
  // 路由 base 必须跟着走，否则点一下 tab 就跳到 HA Core 的路径上去了。
  history: createWebHistory(INGRESS_PREFIX || '/'),
  routes: [
    {
      path: '/',
      name: 'home',
      component: () => import('@/views/HomeView.vue'),
      meta: { title: '清单' },
    },
    {
      path: '/scan',
      name: 'scan',
      component: () => import('@/views/ScanView.vue'),
      meta: { title: '扫码' },
    },
    {
      path: '/skus',
      name: 'skus',
      component: () => import('@/views/SkuListView.vue'),
      meta: { title: '商品库' },
    },
    {
      path: '/brands',
      name: 'brands',
      component: () => import('@/views/BrandsView.vue'),
      meta: { title: '品牌' },
    },
    {
      // 分类和位置原来写死在 data/options.ts，改不动也加不了；现在归这一页管
      path: '/options',
      name: 'options',
      component: () => import('@/views/OptionsView.vue'),
      meta: { title: '分类与位置' },
    },
    {
      // 食材：受限词表，商品和批次各挂一个，食记按它判断能不能做菜
      path: '/ingredients',
      name: 'ingredients',
      component: () => import('@/views/IngredientsView.vue'),
      meta: { title: '食材' },
    },
    {
      path: '/print',
      name: 'print',
      component: () => import('@/views/PrintView.vue'),
      // 打印页必须是「一张白纸」：藏掉侧栏和底部导航，否则会被一起打进纸里
      meta: { title: '打印标签', hideTab: true },
    },
    {
      path: '/stats',
      name: 'stats',
      component: () => import('@/views/StatsView.vue'),
      meta: { title: '统计' },
    },
    {
      path: '/settings',
      name: 'settings',
      component: () => import('@/views/SettingsView.vue'),
      meta: { title: '设置' },
    },
    // 录入 / 编辑是同一个组件，靠路径上有没有 id 区分模式。
    // 「录入」两个字已经分给两种了：这里是「商品录入」（入库一件），
    // 食材录入落在 /ingredients?new=1。首页的 + 先弹选择层（components/CreateSheet.vue）。
    // hideTab：表单页是全屏面板，藏掉底部导航，避免用户在填一半时误跳走。
    {
      path: '/item/new',
      name: 'item-new',
      component: () => import('@/views/ItemEditView.vue'),
      meta: { title: '商品录入', hideTab: true },
    },
    {
      path: '/item/:id',
      name: 'item-edit',
      component: () => import('@/views/ItemEditView.vue'),
      meta: { title: '编辑', hideTab: true },
    },
    // 商品档案：新建和编辑共用一个组件，靠路径上有没有 id 区分
    {
      path: '/sku/new',
      name: 'sku-new',
      component: () => import('@/views/SkuEditView.vue'),
      meta: { title: '新建商品', hideTab: true },
    },
    {
      path: '/sku/:id',
      name: 'sku-edit',
      component: () => import('@/views/SkuEditView.vue'),
      meta: { title: '商品', hideTab: true },
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
  scrollBehavior: () => ({ top: 0 }),
})

router.afterEach((to) => {
  const title = to.meta.title as string | undefined
  document.title = title ? `${title} · 保质期管家` : '保质期管家'
})

export default router
