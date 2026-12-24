/**
 * 应用入口：装 Pinia、装 Router、按运行环境决定要不要注册 Service Worker。
 * 以后要全局注册组件库、指令、全局样式，都在这里加。
 */
import { createPinia } from 'pinia'
import { createApp } from 'vue'
import { registerSW } from 'virtual:pwa-register'

import App from './App.vue'
import router from './router'
import { INGRESS_PREFIX } from './utils/base'
import './style.css'

const app = createApp(App)

app.use(createPinia())
app.use(router)
app.mount('#app')

/**
 * 是否嵌在 HA 的 ingress 面板（iframe）里。
 *
 * HA 侧边栏打开加载项时，页面是套在 HA 自己的 iframe 里的，顶部的状态栏和
 * HA 顶栏已经由外层让开了；但 iOS 在 iframe 里仍会把 env(safe-area-inset-top)
 * 报成刘海高度（约 59px），照着它做顶部留白就会在「屯屯鼠」标题上方多出
 * 一大块空白。打上 is-embedded 后，style.css 会把顶部安全区按 0 处理。
 */
if (INGRESS_PREFIX && window.self !== window.top) {
  document.documentElement.classList.add('is-embedded')
}

/**
 * PWA 只在「有自己的域名/端口」时注册。
 *
 * ingress 面板的 scope 是 /api/hassio_ingress/<token>/，token 每次重启加载项都会变，
 * 缓存下来的页面和资源立刻就指向了不存在的旧前缀；HA App 的 WebView 对 SW 的支持
 * 也不一致。ingress 里本来也不需要离线能力，直接跳过。
 */
if (!INGRESS_PREFIX) {
  registerSW({ immediate: true })
}
