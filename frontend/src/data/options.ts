/**
 * 表单共用的选项与日期小工具。
 *
 * 录入页（物品）和商品档案页（商品）填的是同一套字段，
 * 这些常量放这里一份，改的时候不用满项目找。
 */

/**
 * 单位：商品档案页是**只能选**的下拉框，不再让人手打。
 *
 * 为什么不让自由输入：同一个东西一会儿写「盒」一会儿写「合」，
 * 统计和列表里就分成两种单位了，看着像两码事。
 * 列表里没有的单位先别急着加——真需要再加一行，比事后清洗数据便宜。
 */
export const unitOptions = [
  '个',
  '件',
  '盒',
  '袋',
  '瓶',
  '罐',
  '包',
  '桶',
  '条',
  '支',
  '卷',
  '张',
  '片',
  '份',
  '把',
  '斤',
  '克',
  '千克',
  '毫升',
  '升',
]

/**
 * 品牌分类：侧栏按它给品牌归组，所以取值要收敛，
 * 太随意的分类（「好喝的」「常买的」）最后会变成一堆只放一个品牌的组。
 */
export const brandCategoryOptions = [
  '乳品',
  '饮料',
  '粮油',
  '调味',
  '零食',
  '冷冻',
  '生鲜',
  '日化',
  '母婴',
  '其他',
]

/**
 * 分类和位置**不在这里**：它们改成后端字典表（options）维护了，
 * 候选走 GET /api/options，管理在 /options 页面。
 *
 * 为什么搬走：写死在文件里的候选和库里真实在用的值脱节
 * （库里用着「冲饮」「速冻食品」，候选里却是「肉类」「水产」），
 * 而且改一个分类要改前端代码重新构建，家里用的人根本改不了。
 * 现在界面上能自己建、改名、删，改名还会把记录上的同名文本一起改掉。
 */

/** 快速选日期的按钮，days 是相对今天的天数 */
export const quickDates = [
  { label: '今天', days: 0 },
  { label: '3 天', days: 3 },
  { label: '1 周', days: 7 },
  { label: '1 个月', days: 30 },
  { label: '半年', days: 180 },
  { label: '1 年', days: 365 },
]

/**
 * 相对今天偏移若干天的 YYYY-MM-DD。
 *
 * 一定要用本地时间，别用 toISOString()——那是 UTC，
 * 早上 8 点前会算成前一天，和后端 service.today_str() 对不上。
 */
export function dateStr(offsetDays: number): string {
  const d = new Date()
  d.setHours(0, 0, 0, 0)
  d.setDate(d.getDate() + offsetDays)
  const month = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${d.getFullYear()}-${month}-${day}`
}

/** 距离某个日期还有几天（负数 = 已过期）。日期为空返回 null。 */
export function daysLeft(expireOn: string): number | null {
  if (!expireOn) return null
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const target = new Date(`${expireOn}T00:00:00`)
  if (Number.isNaN(target.getTime())) return null
  return Math.round((target.getTime() - today.getTime()) / 86_400_000)
}

/**
 * 是否值得画进度条：临期窗口内或已过期。
 *
 * 和后端 list_items 的 soon/expired 口径对齐：days <= soon_days（含负数）。
 * 单独抽出来是因为商品页、食材页都要用它，各自写 `< 3` 迟早会分叉。
 */
export function isSoonExpire(expireOn: string, soonDays: number): boolean {
  const days = daysLeft(expireOn)
  return days !== null && days <= soonDays
}

/** 进度条的量：已过百分比 + 距到期天数 + 保质期总天数 + 颜色档位 */
export interface ExpireProgress {
  /** 0~100，起点到今天的比例；过期固定 100 */
  percent: number
  /** 距到期天数，负数 = 已过期 */
  days: number
  /** 起点到到期日的总天数（至少 1，避免除以 0） */
  total: number
  /** safe 绿色 / warn 橙色 / danger 红色 */
  tone: 'safe' | 'warn' | 'danger'
}

const DAY_MS = 86_400_000

/**
 * 算到期进度。
 *
 * startOn 是生产日期；没有就退回 today（= 入库日），这样老数据也有进度可看。
 * 起点被夹在「今天」之前：生产日期填成未来值时，进度从 0 开始而不是负数。
 * 颜色只看还剩几天，和清单上的徽章口径一致（≤3 天橙、过期红）。
 */
export function expireProgress(
  startOn: string,
  expireOn: string,
  now = new Date(),
): ExpireProgress | null {
  if (!expireOn) return null
  const end = new Date(`${expireOn}T00:00:00`)
  if (Number.isNaN(end.getTime())) return null

  const today = new Date(now)
  today.setHours(0, 0, 0, 0)

  const parsedStart = startOn ? new Date(`${startOn}T00:00:00`) : today
  const startMs = Number.isNaN(parsedStart.getTime())
    ? today.getTime()
    : Math.min(parsedStart.getTime(), today.getTime())

  const days = Math.round((end.getTime() - today.getTime()) / DAY_MS)
  const total = Math.max(1, Math.round((end.getTime() - startMs) / DAY_MS))
  const elapsed = Math.min(total, Math.max(0, Math.round((today.getTime() - startMs) / DAY_MS)))
  const percent = days < 0 ? 100 : Math.round((elapsed / total) * 100)

  return {
    percent,
    days,
    total,
    tone: days < 0 ? 'danger' : days <= 3 ? 'warn' : 'safe',
  }
}
