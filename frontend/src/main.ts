/**
 * 应用入口：装 Pinia、装 Router、挂载。
 * 以后要全局注册组件库、指令、全局样式，都在这里加。
 */
import { createPinia } from 'pinia'
import { createApp } from 'vue'

import App from './App.vue'
import router from './router'
import './style.css'

const app = createApp(App)

app.use(createPinia())
app.use(router)
app.mount('#app')
