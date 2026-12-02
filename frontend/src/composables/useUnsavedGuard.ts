/**
 * 表单页的「未保存」保护。
 *
 * 录入一件东西要点十来下，误触返回 / 刷新就全没了。这里做两件事：
 * 1. 路由离开前拦一下，弹确认（界面自己画，不依赖 window.confirm）；
 * 2. 刷新 / 关标签页时挂 beforeunload，浏览器给一句通用提示。
 *
 * 用法：
 *   const guard = useUnsavedGuard(() => ({ ...form, dateMode: dateMode.value }))
 *   数据加载完 / 保存成功后调 guard.markClean()；
 *   模板里放 <ConfirmDialog :open="guard.pending.value" ... @cancel="guard.stay" @confirm="guard.leave" />。
 *
 * 快照用 JSON.stringify 比较。表单都是纯值对象，字段顺序固定，够用；
 * 别把 Date / Map 这类 stringify 不稳定的东西放进快照。
 */
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'

export function useUnsavedGuard(snapshot: () => unknown) {
  const router = useRouter()
  /** 有未保存改动、且用户正要离开时为 true，界面据此弹确认 */
  const pending = ref(false)
  /** 被拦下来的去向，确认后往这里跳 */
  const target = ref('')
  /** 上一次「干净」时的快照 */
  const baseline = ref('')

  function isDirty(): boolean {
    return JSON.stringify(snapshot()) !== baseline.value
  }

  /** 数据加载完、保存成功后调用，把当前状态记为干净 */
  function markClean() {
    baseline.value = JSON.stringify(snapshot())
  }

  onBeforeRouteLeave((to) => {
    if (!isDirty()) return true
    target.value = to.fullPath
    pending.value = true
    // 先别走，等用户在弹层里选
    return false
  })

  /** 继续编辑 */
  function stay() {
    pending.value = false
    target.value = ''
  }

  /** 放弃修改并离开 */
  async function leave() {
    const to = target.value
    pending.value = false
    target.value = ''
    // 先标干净再跳，免得二次触发守卫
    markClean()
    if (to) await router.push(to)
  }

  function beforeUnload(event: BeforeUnloadEvent) {
    if (!isDirty()) return
    event.preventDefault()
    // 老浏览器只认 returnValue
    event.returnValue = ''
  }

  onMounted(() => window.addEventListener('beforeunload', beforeUnload))
  onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))

  // 初始快照：新建页是空表单，编辑页会在 load 后 markClean
  markClean()

  return { pending, isDirty, markClean, stay, leave }
}
