import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import { VitePWA } from 'vite-plugin-pwa'

// https://vite.dev/config/
export default defineConfig({
  // 资源用相对路径（./assets/xxx.js），配合 index.html 里的 <base href="/">
  // 同一份产物才能同时跑在「根路径直连」和「/api/hassio_ingress/<token>/」下。
  // 只写 '/' 的话，ingress 里会去 HA Core 根下找资源，直接白屏。
  base: './',
  build: {
    // 保留传统 @media / -webkit-backdrop-filter 前缀：审计脚本与老 WebView 都依赖它们
    cssTarget: ['chrome87', 'safari14'],
  },
  plugins: [
    vue(),
    VitePWA({
      registerType: 'autoUpdate',
      includeAssets: ['icon.svg'],
      // 注册改成手动（src/main.ts）：ingress 面板里不注册 SW。
      // ingress 的 scope 带临时 token，容器一重启 token 就变，
      // 旧的离线缓存会全部失效，还会和 HA 自己的缓存打架。
      injectRegister: false,
      manifest: {
        name: '屯屯鼠',
        short_name: '屯屯鼠',
        description: '食物与物品保质期管理',
        lang: 'zh-CN',
        theme_color: '#0f172a',
        background_color: '#0f172a',
        display: 'standalone',
        // 不锁方向：横屏时界面会切到「侧栏常驻 + 紧凑留白」的布局，
        // 装在平板上更适合横着看（原来写死 portrait 会强行转回来）
        orientation: 'any',
        // 相对值：manifest 本身在 ingress 前缀下时，'./' 才会解析成那个前缀，
        // 写成 '/' 会把 PWA 的启动页指到 HA Core 首页
        start_url: './',
        scope: './',
        icons: [
          {
            src: 'icon.svg',
            sizes: 'any',
            type: 'image/svg+xml',
            purpose: 'any',
          },
        ],
      },
      workbox: {
        globPatterns: ['**/*.{js,css,html,svg,png,ico,woff2}'],
        navigateFallback: 'index.html',
        cleanupOutdatedCaches: true,
      },
    }),
  ],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    host: true,
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8100',
        changeOrigin: true,
      },
      // 商品主图由后端从 data/media 托管。不转发的话开发时
      // <img src="/media/x.jpg"> 会落到 vite 上 404，页面显示破图。
      '/media': {
        target: 'http://127.0.0.1:8100',
        changeOrigin: true,
      },
    },
  },
})
