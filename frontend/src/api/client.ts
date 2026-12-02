/**
 * 类型化 fetch 封装。
 * - Base URL：VITE_API_BASE（构建时写死）→ ingress 前缀（运行时探测）→ 空
 *   本地开发留空，由 Vite proxy 转发到 8100；HA ingress 面板下自动补前缀
 * - 只重试**读**请求：GET 重发几次结果都一样，但 POST「新建条目」重发
 *   可能真的建出两条（网关超时、响应丢了，服务端其实已经写进去了）
 * - 4xx 不重试；502/503/504 / 网络错误最多重试 3 次（指数退避）
 * - 错误统一抛 ApiError，页面只负责把 message 展示给用户
 *
 * 【加接口】在这里加方法，或在页面里直接用 api.get / api.post。
 * 【调重试策略】改 RETRYABLE 集合和 retries 默认值。
 * 【加认证】在这里统一往 headers 里塞令牌，不要散落在各页面。
 */
import { INGRESS_PREFIX } from '@/utils/base'

const BASE = (
  import.meta.env.VITE_API_BASE || INGRESS_PREFIX || ''
).replace(/\/$/, '')

export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

interface RequestOptions extends Omit<RequestInit, 'body'> {
  body?: unknown
  retries?: number
}

const RETRYABLE = new Set([502, 503, 504])

/** 可以安全重发的动词：没有副作用，或者满足幂等性 */
const SAFE_TO_RETRY = new Set(['GET', 'HEAD', 'OPTIONS'])

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { body, retries = 3, headers, ...rest } = options
  const method = (rest.method ?? 'GET').toUpperCase()
  // 写操作一次就够。宁可让用户看到「网络错误」重点一下，
  // 也别悄悄建出两条一模一样的记录。
  const maxRetries = SAFE_TO_RETRY.has(method) ? retries : 0
  let lastError: unknown

  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    try {
      const res = await fetch(`${BASE}${path}`, {
        ...rest,
        headers: {
          Accept: 'application/json',
          ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
          ...headers,
        },
        body: body !== undefined ? JSON.stringify(body) : undefined,
      })

      if (res.ok) {
        if (res.status === 204) return undefined as T
        return (await res.json()) as T
      }

      const retryable = RETRYABLE.has(res.status)
      if (!retryable || attempt === maxRetries) {
        throw new ApiError(await readError(res), res.status)
      }
    } catch (err) {
      if (err instanceof ApiError) throw err
      lastError = err
      if (attempt === maxRetries) {
        throw new ApiError('网络连接失败，请检查后端是否已启动', 0)
      }
    }

    await new Promise((r) => setTimeout(r, 300 * 2 ** attempt))
  }

  throw lastError instanceof Error ? lastError : new ApiError('请求失败', 0)
}

async function readError(res: Response): Promise<string> {
  try {
    const data = (await res.json()) as { error?: string; message?: string }
    return data.error || data.message || `请求失败 (${res.status})`
  } catch {
    return `请求失败 (${res.status})`
  }
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, body?: unknown) => request<T>(path, { method: 'POST', body }),
  put: <T>(path: string, body?: unknown) => request<T>(path, { method: 'PUT', body }),
  patch: <T>(path: string, body?: unknown) => request<T>(path, { method: 'PATCH', body }),
  del: <T>(path: string) => request<T>(path, { method: 'DELETE' }),
  /**
   * 原样上传二进制（图片）。
   *
   * 不能走上面的 post：那里一定会 JSON.stringify，图片塞进去会变成
   * 一坨 base64 字符串再被包一层引号，后端收到的是文本不是字节。
   * 这里直接 fetch，Content-Type 用图片自己的类型。
   */
  upload: async <T>(path: string, blob: Blob): Promise<T> => {
    const res = await fetch(`${BASE}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': blob.type || 'application/octet-stream' },
      body: blob,
    })
    if (!res.ok) throw new ApiError(await readError(res), res.status)
    return (await res.json()) as T
  },
}
