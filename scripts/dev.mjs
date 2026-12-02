/**
 * 一条命令起开发环境：后端 8100 + 前端 5173（零依赖，只用 Node 内置模块）。
 *
 * 用法：node scripts/dev.mjs        （或双击 scripts/dev.bat）
 * 退出：Ctrl+C，两个子进程一起收掉
 *
 * 为什么不写成两个终端：dev server 是临时进程，忘了开哪个就出现
 * 「手机/浏览器打不开」这种看起来像网络故障的问题。单入口能少一半排查。
 */
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { networkInterfaces } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..')
const IS_WIN = process.platform === 'win32'

const C = {
  dim: '\x1b[2m',
  red: '\x1b[31m',
  green: '\x1b[32m',
  cyan: '\x1b[36m',
  yellow: '\x1b[33m',
  reset: '\x1b[0m',
}

/** 后端解释器路径（venv 里那个，不是系统的） */
const PY = join(ROOT, 'backend', IS_WIN ? '.venv/Scripts/python.exe' : '.venv/bin/python')

function fail(msg) {
  console.error(`\n${C.red}[启动失败]${C.reset} ${msg}\n`)
  process.exit(1)
}

if (!existsSync(PY)) {
  fail(`找不到 Python 虚拟环境：${PY}\n           先执行：cd backend && python -m venv .venv && .venv/Scripts/pip install -r requirements.txt`)
}
if (!existsSync(join(ROOT, 'frontend', 'node_modules'))) {
  fail('frontend/node_modules 不存在，先执行：cd frontend && npm install')
}

/** 拿局域网 IPv4，手机要用这个地址访问 */
function lanIP() {
  for (const list of Object.values(networkInterfaces())) {
    for (const ni of list ?? []) {
      if (ni.family === 'IPv4' && !ni.internal) return ni.address
    }
  }
  return null
}

const children = []

/**
 * 起一个子进程并把输出加上前缀和颜色。
 * @param {string} label 前缀文字
 * @param {string} color ANSI 颜色
 * @param {string} cmd 可执行文件
 * @param {string[]} args 参数
 * @param {string} cwd 工作目录
 */
function run(label, color, cmd, args, cwd) {
  const child = spawn(cmd, args, {
    cwd,
    shell: IS_WIN, // Windows 上 npm 是 npm.cmd，必须走 shell
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, FORCE_COLOR: '1' },
  })
  children.push(child)

  const prefix = `${color}${label.padEnd(6)}${C.reset}${C.dim}│${C.reset} `
  const pipe = (stream, isErr) => {
    let buf = ''
    stream.setEncoding('utf8')
    stream.on('data', (chunk) => {
      buf += chunk
      const lines = buf.split('\n')
      buf = lines.pop() ?? ''
      for (const line of lines) {
        // 后端的错误日志走 stderr，但内容本身有颜色，这里只加前缀
        console.log(prefix + (isErr ? line : line))
      }
    })
  }
  pipe(child.stdout, false)
  pipe(child.stderr, true)

  child.on('exit', (code) => {
    if (code !== 0 && code !== null) {
      console.log(`${prefix}${C.red}已退出，code=${code}${C.reset}`)
    }
  })
  return child
}

/** 统一收尾：SIGINT / 退出时把两个子进程都杀掉 */
function shutdown() {
  for (const c of children) {
    if (!c.killed) c.kill('SIGTERM')
  }
  setTimeout(() => process.exit(0), 200)
}
process.on('SIGINT', shutdown)
process.on('SIGTERM', shutdown)
process.on('exit', () => {
  for (const c of children) {
    if (!c.killed) c.kill('SIGTERM')
  }
})

const ip = lanIP()

console.log(`
${C.cyan}保质期管家 · 开发环境${C.reset}

  后端    ${C.dim}http://127.0.0.1:8100${C.reset}
  电脑看  ${C.dim}http://127.0.0.1:5173${C.reset}
${ip ? `  手机看  ${C.green}http://${ip}:5173${C.reset}${C.dim}  （需连同一个 Wi-Fi）${C.reset}` : `  ${C.yellow}没检测到局域网 IP，手机可能连不上${C.reset}`}

  ${C.dim}Ctrl+C 停止全部${C.reset}
`)

run('后端', C.green, PY, ['app.py'], join(ROOT, 'backend'))
run('前端', C.cyan, 'npm', ['run', 'dev'], join(ROOT, 'frontend'))
