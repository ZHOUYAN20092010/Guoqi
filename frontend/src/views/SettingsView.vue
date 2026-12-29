<!--
  设置页：数据备份与导入。
  - 导出直接走 <a href="/api/export" download>，下载头由后端加。
  - 导入是「全量替换」：先清空再写入，界面文案要提醒用户这一点。
  【加设置项】照现有 .form-section > .form-group > .list-link 结构加一行，
              图标用 .list-icon.icon-blue / .icon-green / .icon-orange 换色。
-->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { api } from '@/api/client'
import { useItemsStore } from '@/stores/items'
import {
  STYLE_OPTIONS,
  THEME_OPTIONS,
  getStyle,
  getTheme,
  setStyle,
  setTheme,
  type StyleMode,
  type ThemeMode,
} from '@/utils/appearance'
import type {
  BarcodeProvidersPayload,
  ImportResult,
  NotifySendResult,
  NotifySettings,
  TrashEntry,
} from '@/types'

const message = ref('')
const importError = ref('')
const importing = ref(false)

// 外观：风格（ubnt / apple / glass）与主题（system / light / dark）相互独立，
// 切换后立刻写入 html[data-style] / html[data-theme] 并持久化到 localStorage
const style = ref<StyleMode>(getStyle())
const theme = ref<ThemeMode>(getTheme())

function chooseStyle(value: StyleMode) {
  style.value = value
  setStyle(value)
}

function chooseTheme(value: ThemeMode) {
  theme.value = value
  setTheme(value)
}

const store = useItemsStore()

// 第三方条码识别服务状态：只展示是否已配置 / 适配器是否接入，密钥不下发
const providers = ref<BarcodeProvidersPayload | null>(null)
const providerStatus = computed(() => {
  const data = providers.value
  if (!data) return '读取中…'
  const current = data.providers.find((p) => p.key === data.current)
  if (!current) return '未配置'
  if (!current.implemented) return `${current.label}（已预留）`
  if (!current.configured) return `${current.label}（缺少配置）`
  return data.ready ? `${current.label}（已启用）` : `${current.label}（未就绪）`
})

async function loadProviders() {
  try {
    providers.value = await api.get<BarcodeProvidersPayload>('/api/barcode/providers')
  } catch {
    providers.value = null
  }
}

/** 回收站。删完 5 秒撤销没点上，还能在这儿捡回来，不用改数据库 */
const trash = ref<TrashEntry[]>([])
const trashLoading = ref(false)
const trashError = ref('')
const trashMessage = ref('')
const restoringId = ref(0)

async function loadTrash() {
  trashLoading.value = true
  trashError.value = ''
  try {
    const res = await api.get<{ items: TrashEntry[] }>('/api/trash')
    trash.value = res.items
  } catch (e) {
    trashError.value = e instanceof Error ? e.message : '回收站读取失败'
  } finally {
    trashLoading.value = false
  }
}

async function restoreTrash(entry: TrashEntry) {
  if (restoringId.value) return
  restoringId.value = entry.trash_id
  trashError.value = ''
  trashMessage.value = ''
  try {
    await api.post(`/api/trash/${entry.trash_id}/restore`)
    trash.value = trash.value.filter((t) => t.trash_id !== entry.trash_id)
    trashMessage.value = `已恢复「${entry.name}」`
    // 清单和侧栏计数都变了，顺手刷新；失败也已经在各自那里提示
    void store.fetchItems()
    void store.fetchGroups()
  } catch (e) {
    trashError.value = e instanceof Error ? e.message : '恢复失败'
  } finally {
    restoringId.value = 0
  }
}

// ---------------------------------------------------------------------------
// 到期提醒：开关 + 提前几天，每天最多通过 HA 通知一次
// ---------------------------------------------------------------------------
const notify = ref<NotifySettings | null>(null)
const notifyDays = ref(3)
const notifyBusy = ref(false)
const notifyTesting = ref(false)
const notifyMsg = ref('')
const notifyErr = ref('')

const notifyServiceName = computed(() =>
  (notify.value?.notify_service || '').replace(/^notify\./, ''),
)

async function loadNotify() {
  try {
    notify.value = await api.get<NotifySettings>('/api/notify/settings')
    notifyDays.value = notify.value.days
  } catch (e) {
    notifyErr.value = e instanceof Error ? e.message : '提醒设置读取失败'
  }
}

async function saveNotify(options?: { enabled?: boolean; days?: number }) {
  if (!notify.value || notifyBusy.value) return
  const days = options?.days ?? Number(notifyDays.value)
  if (!Number.isInteger(days) || days < 0 || days > 60) {
    notifyErr.value = '提前天数要是 0–60 的整数'
    notifyMsg.value = ''
    return
  }
  notifyBusy.value = true
  notifyMsg.value = ''
  notifyErr.value = ''
  try {
    const res = await api.put<NotifySettings>('/api/notify/settings', {
      enabled: options?.enabled ?? notify.value.enabled,
      days,
    })
    notify.value = res
    notifyDays.value = res.days
    notifyMsg.value = res.enabled
      ? `已保存：离到期 ${res.days} 天开始提醒`
      : '已保存：到期提醒已关闭'
  } catch (e) {
    notifyErr.value = e instanceof Error ? e.message : '保存失败'
  } finally {
    notifyBusy.value = false
  }
}

function toggleNotify() {
  if (!notify.value) return
  void saveNotify({ enabled: !notify.value.enabled })
}

async function testNotify() {
  if (!notify.value || notifyTesting.value) return
  notifyTesting.value = true
  notifyMsg.value = ''
  notifyErr.value = ''
  try {
    const res = await api.post<NotifySendResult>('/api/notify/test')
    if (res.sent) {
      if (res.push && res.persistent) {
        notifyMsg.value = '测试通知已发送：HA 持久通知 + 手机推送都成功'
      } else if (res.push) {
        notifyMsg.value = '测试通知已发送到手机（持久通知失败，详见加载项日志）'
      } else {
        notifyMsg.value = '测试通知已发送，去 HA 右上角铃铛看看'
      }
    } else {
      notifyErr.value = res.error || '测试通知发送失败'
    }
  } catch (e) {
    notifyErr.value = e instanceof Error ? e.message : '测试通知发送失败'
  } finally {
    notifyTesting.value = false
  }
}

onMounted(() => {
  void loadTrash()
  void loadProviders()
  void loadNotify()
})

/** 选完文件先停在这儿，等用户确认。导入是全量替换，没有回头路 */
interface PendingImport {
  data: unknown
  items: number
  skus: number
  brands: number
  tags: number
  /** 备份里有没有商品段。旧备份只替换物品，不动商品库和标签 */
  hasCatalog: boolean
}
const pendingImport = ref<PendingImport | null>(null)

function countOf(value: unknown): number {
  return Array.isArray(value) ? value.length : 0
}

async function onImport(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return

  importError.value = ''
  message.value = ''
  try {
    const data = JSON.parse(await file.text()) as Record<string, unknown>
    if (!Array.isArray(data.items)) {
      importError.value = '这个文件里没有 items，不像是本应用的备份'
      return
    }
    pendingImport.value = {
      data,
      items: data.items.length,
      skus: countOf(data.skus),
      brands: countOf(data.brands),
      tags: countOf(data.tags),
      hasCatalog: Array.isArray(data.skus) || Array.isArray(data.tags),
    }
  } catch {
    importError.value = '这个文件不是合法的 JSON'
  } finally {
    // 清空 value，否则选同一个文件不会再触发 change
    input.value = ''
  }
}

async function confirmImport() {
  if (!pendingImport.value || importing.value) return
  importing.value = true
  importError.value = ''
  try {
    const result = await api.post<ImportResult>('/api/import', pendingImport.value.data)
    pendingImport.value = null
    const summary =
      result.catalog === 'kept'
        ? `已导入 ${result.imported} 条物品。这份是旧备份（不含商品档案），商品库和标签保持原样。`
        : `已导入 ${result.imported} 条物品、${result.skus} 个商品档案、${result.brands ?? 0} 个品牌、${result.tags} 个标签。`
    message.value = result.backup
      ? `${summary}导入前的数据已备份为 ${result.backup}。`
      : summary
    // 导入是整表替换：分组、标签、品牌、食材、分类候选全都换了一批。
    // 不重拉的话，侧栏还挂着旧分组名和旧计数，点进去是一个空列表，
    // 甚至选中的分组 id 已经不存在了。这里统一对齐一次。
    void store.fetchGroups()
    void store.fetchTags()
    void store.fetchBrands()
    void store.fetchOptions()
    void store.fetchIngredients()
    // 商品列表自己缓存了一份，靠版本号通知它重载
    store.touchSkus()
  } catch (e) {
    importError.value = e instanceof Error ? e.message : '导入失败'
  } finally {
    importing.value = false
  }
}
</script>

<template>
  <section>
    <header class="page-head">
      <div>
        <h1 class="title">设置</h1>
        <p class="subtitle">数据备份与导入</p>
      </div>
    </header>

    <div class="form">
      <div class="form-section">
        <h2 class="form-section-title">外观</h2>
        <div class="appearance-group" role="radiogroup" aria-label="界面风格">
          <button
            v-for="opt in STYLE_OPTIONS"
            :key="opt.value"
            class="appearance-option"
            :class="{ 'is-active': style === opt.value }"
            type="button"
            role="radio"
            :aria-checked="style === opt.value"
            @click="chooseStyle(opt.value)"
          >
            <strong>{{ opt.label }}</strong>
            <small>{{ opt.desc }}</small>
            <span v-if="opt.badge" class="appearance-tag">{{ opt.badge }}</span>
          </button>
        </div>
        <div class="theme-row" role="radiogroup" aria-label="深浅主题">
          <button
            v-for="opt in THEME_OPTIONS"
            :key="opt.value"
            class="chip"
            :class="{ 'is-active': theme === opt.value }"
            type="button"
            role="radio"
            :aria-checked="theme === opt.value"
            @click="chooseTheme(opt.value)"
          >
            {{ opt.label }}
          </button>
        </div>
        <p class="settings-note">
          风格与主题互相独立：UBNT 控制台偏紧凑、不用毛玻璃；Apple 简约使用分组圆角卡片；
          Liquid Glass 在 Apple 布局上为侧栏、底栏和弹层启用毛玻璃。选择保存在本机，也可以
          用地址参数 ?style=ubnt&amp;theme=dark 直接指定。
        </p>
      </div>

      <div class="form-section">
        <h2 class="form-section-title">商品</h2>
        <div class="form-group">
          <RouterLink class="list-link" to="/skus">
            <span class="list-icon icon-blue">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M4 8.5 12 4l8 4.5v7L12 20l-8-4.5v-7Z" />
                <path d="M4 8.5 12 13l8-4.5M12 13v7" />
              </svg>
            </span>
            <span class="list-label">商品库</span>
            <span class="chev" aria-hidden="true" />
          </RouterLink>

          <RouterLink class="list-link" to="/brands">
            <span class="list-icon icon-orange">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M4.5 4.5h6L20 14l-6 6L4.5 10.5v-6Z" />
                <circle cx="8.2" cy="8.2" r="1.3" />
              </svg>
            </span>
            <span class="list-label">品牌管理</span>
            <span class="chev" aria-hidden="true" />
          </RouterLink>

          <RouterLink class="list-link" to="/options">
            <span class="list-icon icon-green">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M4 6h16M4 12h16M4 18h10" />
                <circle cx="19" cy="18" r="2" />
              </svg>
            </span>
            <span class="list-label">分类与位置</span>
            <span class="chev" aria-hidden="true" />
          </RouterLink>

          <RouterLink class="list-link" to="/ingredients">
            <span class="list-icon icon-orange">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M12 3c3 3.5 6 6.6 6 10a6 6 0 1 1-12 0c0-3.4 3-6.5 6-10Z" />
              </svg>
            </span>
            <span class="list-label">食材管理</span>
            <span class="chev" aria-hidden="true" />
          </RouterLink>
        </div>
        <p class="settings-note">
          商品档案统一用包装上的商品条码作为 SKU 标识，手机录入同一个条码和扫码入库会归到同一档；
          没有条码的商品也可以建档，只是不能扫码定位。
        </p>
        <p class="settings-note">
          品牌是商品的归属方，一个商品只属于一个品牌。改名或换分类在「品牌管理」里做，改完所有商品跟着变。
        </p>
        <p class="settings-note">
          分类和位置是录入时的下拉候选。库里已有的值会自动收进来，不用手动补。
        </p>
        <p class="settings-note">
          食材是「鸡蛋、白菜」这种能对上菜谱配料的词，只能在食材管理里加；商品和批次挂上它，
          「食记」就能算出哪些菜现在能做。
        </p>
      </div>

      <div class="form-section">
        <h2 class="form-section-title">第三方识别</h2>
        <div class="form-group">
          <div class="list-link">
            <span class="list-icon icon-orange">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <rect x="3" y="5" width="7" height="14" rx="1.5" />
                <rect x="14" y="5" width="7" height="14" rx="1.5" />
                <path d="M10 9v6M14 12H5M19 12h-5" />
              </svg>
            </span>
            <span class="list-label">条码识别服务</span>
            <span class="list-value">{{ providerStatus }}</span>
          </div>
        </div>
        <p class="settings-note">
          扫码页和录入页的「第三方识别」按钮会按商品条码去外部服务查名称、品牌、品类。
          当前预留了万维易源（showapi）和极数本源（apizero）适配器，均尚未接入具体调用；
          在加载项配置里设置 barcode_api_provider 和 barcode_api_key
          （万维易源还需要 barcode_api_secret）即可启用。
        </p>
      </div>

      <div class="form-section">
        <h2 class="form-section-title">数据</h2>
        <div class="form-group">
          <a class="list-link" href="/api/export" download>
            <span class="list-icon icon-blue">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M12 15V4M8 8l4-4 4 4M5 15v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3" />
              </svg>
            </span>
            <span class="list-label">导出 JSON</span>
            <span class="chev" aria-hidden="true" />
          </a>

          <label class="list-link">
            <span class="list-icon icon-green">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M12 4v11M8 11l4 4 4-4M5 15v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3" />
              </svg>
            </span>
            <span class="list-label">{{ importing ? '导入中…' : '导入 JSON' }}</span>
            <input type="file" accept="application/json,.json" hidden @change="onImport" />
            <span class="chev" aria-hidden="true" />
          </label>
        </div>
        <p class="settings-note">
          导出的是整个库：物品清单、商品档案、标签与它们的关联。换设备恢复后扫码和标签都能直接用。
        </p>
        <p class="settings-note">
          导入是全量替换：先清空现有物品再写入文件里的数据，导出前建议先备份一份。
          旧版备份（只有物品）导入时不会动商品档案和标签。
        </p>
        <p v-if="message" class="settings-note">{{ message }}</p>
        <p v-if="importError" class="settings-note settings-note-error">{{ importError }}</p>
      </div>

      <div class="form-section">
        <h2 class="form-section-title">回收站</h2>
        <div v-if="trash.length" class="form-group">
          <div v-for="entry in trash" :key="entry.trash_id" class="list-link trash-row">
            <span class="list-icon icon-red">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M4 7h16M9 7V5h6v2M6 7l1 12h10l1-12" />
                <path d="M10 11v5M14 11v5" />
              </svg>
            </span>
            <span class="trash-body">
              <span class="trash-name">{{ entry.name }}</span>
              <span class="trash-meta">
                <template v-if="entry.qty">{{ entry.qty }} {{ entry.unit }} · </template>
                {{ entry.deleted_at.slice(5, 10) }} 删除 · {{ entry.days_left }} 天后清理
              </span>
            </span>
            <button
              class="trash-restore"
              type="button"
              :disabled="restoringId === entry.trash_id"
              @click="restoreTrash(entry)"
            >
              {{ restoringId === entry.trash_id ? '恢复中' : '恢复' }}
            </button>
          </div>
        </div>
        <p v-else class="settings-note">
          {{ trashLoading ? '读取中…' : '回收站是空的。删掉的条目会在这里保留 7 天，随时能捡回来。' }}
        </p>
        <p v-if="trash.length" class="settings-note">
          超过 7 天的条目会在下次启动时自动清掉。恢复时如果原编号被占用，会自动换一个新编号，内容不变。
        </p>
        <p v-if="trashError" class="settings-note settings-note-error">{{ trashError }}</p>
        <p v-if="trashMessage" class="settings-note settings-note-ok">{{ trashMessage }}</p>
      </div>

      <div class="form-section">
        <h2 class="form-section-title">到期提醒</h2>
        <div class="form-group">
          <div class="notify-row">
            <span class="list-icon icon-orange">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M6 9a6 6 0 0 1 12 0c0 4 2 5 2 5H4s2-1 2-5ZM10 20a2 2 0 0 0 4 0" />
              </svg>
            </span>
            <span class="notify-main">
              <span class="list-label">开启到期提醒</span>
              <span class="notify-sub">
                {{
                  notify
                    ? notify.ha_connected
                      ? '通过 HA 通知，每天最多提醒一次'
                      : '尚未连接 HA，通知暂时发不出去'
                    : '读取中…'
                }}
              </span>
            </span>
            <button
              class="notify-switch"
              :class="{ 'is-on': notify?.enabled }"
              type="button"
              role="switch"
              :aria-checked="!!notify?.enabled"
              :aria-label="notify?.enabled ? '关闭到期提醒' : '开启到期提醒'"
              :disabled="notifyBusy || !notify"
              @click="toggleNotify"
            >
              <span class="notify-knob" />
            </button>
          </div>

          <div class="field">
            <label class="field-label" for="notify-days">离到期还有几天时开始提醒</label>
            <div class="notify-days-row">
              <input
                id="notify-days"
                v-model.number="notifyDays"
                type="number"
                min="0"
                max="60"
                step="1"
                inputmode="numeric"
                :disabled="notifyBusy || !notify"
              />
              <span class="notify-days-unit">天</span>
              <button
                class="btn btn-primary notify-save"
                type="button"
                :disabled="notifyBusy || !notify"
                @click="saveNotify()"
              >
                {{ notifyBusy ? '保存中…' : '保存' }}
              </button>
            </div>
            <span class="field-hint">
              0 = 到期当天开始提醒；已过期的也会一起列出。默认提前 3 天，最多 60 天。
            </span>
          </div>

          <div class="field">
            <button
              class="btn notify-test"
              type="button"
              :disabled="notifyTesting || !notify"
              @click="testNotify"
            >
              {{ notifyTesting ? '发送中…' : '发一条测试通知' }}
            </button>
          </div>
        </div>

        <p v-if="notifyMsg" class="settings-note settings-note-ok">{{ notifyMsg }}</p>
        <p v-if="notifyErr" class="settings-note settings-note-error">{{ notifyErr }}</p>
        <p v-if="notify && !notify.ha_connected" class="settings-note settings-note-error">
          当前没有可用的 HA 连接：加载项内通常自动可用；纯 Docker 部署需要在配置里填 ha_url 和 ha_token。
        </p>
        <p class="settings-note">
          默认通过 HA 持久通知发送（HA 右上角铃铛），每天最多一条，同一天不会重复提醒。
          在加载项配置里填写 notify_service（例如 mobile_app_iphone）后会同时推送到手机。
        </p>
        <p v-if="notify?.notify_service || notify?.last_notified_on" class="settings-note">
          <template v-if="notifyServiceName">手机推送：notify.{{ notifyServiceName }}</template>
          <template v-if="notify?.notify_service && notify?.last_notified_on"> · </template>
          <template v-if="notify?.last_notified_on">上次提醒：{{ notify.last_notified_on }}</template>
        </p>
      </div>
    </div>

    <!-- 导入确认。选完文件不直接写库：全量替换一旦点错，只能靠备份捡回来 -->
    <div v-if="pendingImport" class="side-modal-mask" @click.self="pendingImport = null">
      <div class="side-modal">
        <p class="side-modal-title">覆盖导入？</p>
        <p class="side-modal-desc">
          <template v-if="pendingImport.hasCatalog">
            会用文件里的 {{ pendingImport.items }} 条物品、{{ pendingImport.skus }} 个商品档案、
            {{ pendingImport.brands }} 个品牌、{{ pendingImport.tags }} 个标签，替换现在的全部数据。
          </template>
          <template v-else>
            这份备份只有 {{ pendingImport.items }} 条物品，导入后商品库和标签保持原样。
          </template>
          导入前会自动整库备份一份。
        </p>
        <div class="side-modal-actions">
          <button class="btn" type="button" @click="pendingImport = null">取消</button>
          <button class="btn btn-danger" type="button" :disabled="importing" @click="confirmImport">
            {{ importing ? '导入中…' : '覆盖导入' }}
          </button>
        </div>
      </div>
    </div>
  </section>
</template>
