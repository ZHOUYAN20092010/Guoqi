// 外观风格与主题：ubnt（默认）/ apple / glass；与浅色、深色、跟随系统正交。
// 首屏由 index.html 内联脚本同步写入 data-style / data-theme，避免闪烁；
// 这里负责运行时的读取、切换与持久化。

export type StyleMode = 'ubnt' | 'apple' | 'glass'
export type ThemeMode = 'system' | 'light' | 'dark'

const STYLE_KEY = 'guoqi:style'
const THEME_KEY = 'guoqi:theme'

export const STYLE_OPTIONS: { value: StyleMode; label: string; desc: string; badge?: string }[] = [
  {
    value: 'ubnt',
    label: 'UBNT 控制台',
    desc: '冷中性表面、1px 结构线与紧凑密度，搭配 Apple 手感；无毛玻璃',
    badge: '默认',
  },
  {
    value: 'apple',
    label: 'Apple 简约',
    desc: 'iOS 分组式圆角卡片、系统蓝与柔和阴影，实体材质',
  },
  {
    value: 'glass',
    label: 'Liquid Glass',
    desc: '在 Apple 布局基础上，为侧栏、底栏、弹层和提示条启用毛玻璃',
    badge: '可选',
  },
]

export const THEME_OPTIONS: { value: ThemeMode; label: string }[] = [
  { value: 'system', label: '跟随系统' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
]

function safeGet(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function safeSet(key: string, value: string): void {
  try {
    localStorage.setItem(key, value)
  } catch {
    // 隐私模式下存储不可用，本次会话仍生效
  }
}

export function getStyle(): StyleMode {
  const current = document.documentElement.dataset.style
  if (current === 'ubnt' || current === 'apple' || current === 'glass') return current
  const saved = safeGet(STYLE_KEY)
  if (saved === 'ubnt' || saved === 'apple' || saved === 'glass') return saved
  return 'ubnt'
}

export function setStyle(style: StyleMode): void {
  document.documentElement.dataset.style = style
  safeSet(STYLE_KEY, style)
}

export function getTheme(): ThemeMode {
  const current = document.documentElement.dataset.theme
  if (current === 'light' || current === 'dark') return current
  const saved = safeGet(THEME_KEY)
  if (saved === 'light' || saved === 'dark' || saved === 'system') return saved
  return 'system'
}

export function setTheme(theme: ThemeMode): void {
  const root = document.documentElement
  if (theme === 'light' || theme === 'dark') root.dataset.theme = theme
  else delete root.dataset.theme
  safeSet(THEME_KEY, theme)
}
