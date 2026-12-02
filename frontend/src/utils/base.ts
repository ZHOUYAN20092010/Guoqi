/**
 * 运行环境前缀探测。
 *
 * 同一份构建产物要跑在三种入口下，路径规则完全不同：
 *
 * | 入口 | 页面 URL | 请求前缀 |
 * |---|---|---|
 * | 加载项直连 / 独立反代域名 | `/`、`/item/1` | 空 |
 * | HA ingress 面板 | `/api/hassio_ingress/<token>/...` | `/api/hassio_ingress/<token>` |
 *
 * ingress 下如果把请求写成绝对路径 `/api/items`，浏览器会打到 HA Core 上，
 * 拿到 404 或一段 HTML，页面看起来就是「能打开但全是空的」。
 * 所以所有后端请求和图片地址都必须带上这个前缀。
 *
 * token 由 Supervisor 生成，容器重启后会变，所以不能写死，只能运行时从
 * location.pathname 里取。这里只取一次：页面生命周期内前缀不会变。
 */
export const INGRESS_PREFIX = (() => {
  const matched = location.pathname.match(/^\/api\/hassio_ingress\/[^/]+/)
  return matched ? matched[0] : ''
})()

/**
 * 把后端返回的绝对路径（`/media/x.jpg`、`/api/skus/1/qr.svg`）转成当前入口下可用的地址。
 * - 已经是 http(s):// / data: / blob: 的原样返回
 * - 空串原样返回，交给 `v-if` 判断
 */
export function assetUrl(path: string | null | undefined): string {
  if (!path) return ''
  if (/^(https?:|data:|blob:)/i.test(path)) return path
  const normalized = path.startsWith('/') ? path : `/${path}`
  return `${INGRESS_PREFIX}${normalized}`
}
