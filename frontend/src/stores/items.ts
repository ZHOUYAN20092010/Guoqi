/**
 * 清单 + 分组状态（Pinia setup store）。
 *
 * 只保存"当前筛选条件下的列表"和加载/错误状态，不做全量缓存。
 * 分组数据也只存一份：侧栏、录入页下拉都读这里，避免各页面各查一次。
 *
 * 【加状态】定义 ref / computed 之后，记得在末尾 return 里暴露，
 * 页面用 storeToRefs(store) 取出来才能保持响应式。
 *
 * 【分组怎么传】activeGroup 是 null / 'none' / 数字，
 * 发给后端时统一转成 all / none / id（见 groupParam）。
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { api } from '@/api/client'
import type {
  Brand,
  BrandsPayload,
  FilterKey,
  Group,
  GroupKey,
  GroupsPayload,
  Ingredient,
  IngredientsPayload,
  Item,
  OptionItem,
  OptionsPayload,
  Tag,
  TagsPayload,
} from '@/types'

export const useItemsStore = defineStore('items', () => {
  const items = ref<Item[]>([])
  const filter = ref<FilterKey>('active')
  const keyword = ref('')
  const loading = ref(false)
  const error = ref('')
  /** 是否已经成功加载过至少一次。页面用它区分「首屏转圈」和「换筛选时的原地刷新」 */
  const itemsReady = ref(false)
  /** 请求序号，只认最新一次的结果（见 fetchItems 里的说明） */
  let itemsSeq = 0
  /** 正在飞的分组请求。同一帧被要两次时复用同一个 Promise */
  let groupsInflight: Promise<void> | null = null
  let tagsInflight: Promise<void> | null = null
  let brandsInflight: Promise<void> | null = null
  let optionsInflight: Promise<void> | null = null
  let ingredientsInflight: Promise<void> | null = null
  let configInflight: Promise<void> | null = null

  /** 临期天数：进度条只在「剩 ≤ 这个数或已过期」时才画，口径同清单的临期筛选 */
  const soonDays = ref(3)

  const groups = ref<Group[]>([])
  const ungrouped = ref(0)
  const activeGroup = ref<GroupKey>(null)

  /**
   * 食材筛选（侧栏第四段）。
   *
   * 和 activeGroup 一样只作用于清单，但它俩是**同一维度的两种看法**，互斥：
   * 点了食材就不看分组，点了分组也不看食材——两个条件求交集通常是空表，
   * 用户只会以为筛选坏了。切换时由 store 清掉对方（不是 SideBar 各清各的）。
   * null = 不限，'none' = 只看未归类，数字 = 该食材。
   */
  const ingredients = ref<Ingredient[]>([])
  const ingredientKinds = ref<string[]>([])
  const activeIngredient = ref<GroupKey>(null)
  /**
   * 食材大类筛选（侧栏「食材」段的小标题行）。
   *
   * 和 activeIngredient 是**同一维度的两种粒度**，所以互斥：
   * 点了「肉类」就不再看单个「猪肉」，反之亦然。切分组时同样不清它。
   * null = 不限，'none' = 食材没填大类，其余 = 该大类原文。
   */
  const activeIngredientKind = ref<string | null>(null)

  /**
   * 商品标签（侧栏第二段）。
   *
   * 和 activeGroup 是两个独立维度，作用于不同页面：
   * activeGroup 筛清单（items），activeTag 筛商品库（skus）。
   * 商品列表在 SkuListView 里自己管，所以 setTag 只改状态不发请求，
   * 由那个页面 watch activeTag 去拉数据——这里发请求就重复了。
   */
  const tags = ref<Tag[]>([])
  const skuTotal = ref(0)
  const activeTag = ref<number | null>(null)

  /**
   * 商品品牌（侧栏第三段）。
   *
   * 和标签同样是商品库的筛选维度，但语义不同：标签可多选、是描述；
   * 品牌只能有一个、是归属。activeBrand 和 activeTag 互斥使用，
   * 切换时由 SideBar 清掉对方，避免两个筛选条件叠加出一个空列表。
   */
  const brands = ref<Brand[]>([])
  const activeBrand = ref<number | null>(null)
  /**
   * 品牌加载失败的原因。
   *
   * fetchBrands 仍然是静默的（侧栏挂了不该影响主流程），
   * 但品牌管理页要靠它显示错误，所以把 message 留下来给页面读。
   */
  const brandsError = ref('')

  /**
   * 商品库需要重载的信号。
   *
   * 商品列表数据在 SkuListView 里，侧栏改完标签（改名、删除）后要通知它刷新。
   * 不能直接调页面里的 load()，所以用自增的版本号：页面 watch 它即可。
   */
  const skuRevision = ref(0)

  function touchSkus() {
    skuRevision.value += 1
  }

  function groupParam(): string {
    if (activeGroup.value === null) return 'all'
    if (activeGroup.value === 'none') return 'none'
    return String(activeGroup.value)
  }

  function ingredientParam(): string {
    if (activeIngredient.value === null) return 'all'
    if (activeIngredient.value === 'none') return 'none'
    return String(activeIngredient.value)
  }

  /** 大类筛选的查询参数。activeIngredientKind 已经是后端认的值，直接给 */
  function ingredientKindParam(): string {
    return activeIngredientKind.value ?? 'all'
  }

  async function fetchItems() {
    // 竞态保护：搜索防抖 300ms、切筛选也只有一个方向，
    // 但慢网络下「牛」的响应可能比「牛奶」晚到，后到的旧结果会把新列表盖掉。
    // 每次请求领一个号，只有最新那号的响应算数。
    const seq = ++itemsSeq
    loading.value = true
    error.value = ''
    try {
      const params = new URLSearchParams({
        filter: filter.value,
        sort: 'expire',
        group: groupParam(),
        ingredient: ingredientParam(),
        ingredient_kind: ingredientKindParam(),
      })
      if (keyword.value.trim()) params.set('q', keyword.value.trim())
      const data = await api.get<Item[]>(`/api/items?${params.toString()}`)
      if (seq !== itemsSeq) return
      items.value = data
      // 第一次拿到数据之后，后续切筛选就不再整块显示「加载中…」，
      // 改成保留旧列表原地换内容，避免每次点 tab 都闪一下白。
      itemsReady.value = true
    } catch (e) {
      if (seq !== itemsSeq) return
      error.value = e instanceof Error ? e.message : '加载失败'
    } finally {
      // 旧请求收尾时不能把 loading 关掉，否则新请求的转圈会提前消失
      if (seq === itemsSeq) loading.value = false
    }
  }

  /**
   * 拉分组与计数。失败只静默处理：侧栏是辅助导航，
   * 挂了不该让整个清单页跟着报错。
   *
   * 同时在做（in-flight）时不重复发：App 和首页会在同一帧各要一次，
   * 没这层去重，每次进首页都会把 /api/groups 拉两遍。
   */
  function fetchGroups(): Promise<void> {
    if (groupsInflight) return groupsInflight
    const task = (async () => {
      try {
        const data = await api.get<GroupsPayload>('/api/groups')
        groups.value = data.groups
        ungrouped.value = data.ungrouped
        // 当前选中的分组被删掉了 → 退回「全部」，否则列表会空着且没有解释
        if (
          typeof activeGroup.value === 'number' &&
          !data.groups.some((g) => g.id === activeGroup.value)
        ) {
          activeGroup.value = null
        }
      } catch {
        /* 静默：分组加载失败不影响清单 */
      }
    })()
    groupsInflight = task.finally(() => {
      groupsInflight = null
    })
    return groupsInflight
  }

  function setFilter(next: FilterKey) {
    if (filter.value === next) return
    filter.value = next
    void fetchItems()
  }

  /**
   * 拉标签与各自商品数。和 fetchGroups 一样只静默失败：
   * 侧栏第二段挂了不影响主流程。
   */
  function fetchTags(): Promise<void> {
    if (tagsInflight) return tagsInflight
    const task = (async () => {
      try {
        const data = await api.get<TagsPayload>('/api/tags')
        tags.value = data.tags
        skuTotal.value = data.total
        // 当前选中的标签被删了 → 退回「全部商品」，否则商品库空着且没有解释
        if (activeTag.value !== null && !data.tags.some((t) => t.id === activeTag.value)) {
          activeTag.value = null
        }
      } catch {
        /* 静默：标签加载失败不影响清单 */
      }
    })()
    tagsInflight = task.finally(() => {
      tagsInflight = null
    })
    return tagsInflight
  }

  /** 切标签。只记状态，列表由商品库页自己拉（见上面的说明）。 */
  function setTag(next: number | null) {
    activeTag.value = next
  }

  /** 当前标签名，商品库页副标题用 */
  const activeTagName = computed(() => {
    if (activeTag.value === null) return ''
    return tags.value.find((t) => t.id === activeTag.value)?.name ?? ''
  })

  /** 拉品牌与各自商品数。失败不抛错：侧栏挂了不影响商品库，错误留给品牌管理页显示。 */
  function fetchBrands(): Promise<void> {
    if (brandsInflight) return brandsInflight
    const task = (async () => {
      try {
        const data = await api.get<BrandsPayload>('/api/brands')
        brands.value = data.brands
        brandsError.value = ''
        if (
          activeBrand.value !== null &&
          !data.brands.some((b) => b.id === activeBrand.value)
        ) {
          activeBrand.value = null
        }
      } catch (e) {
        brandsError.value = e instanceof Error ? e.message : '品牌加载失败'
      }
    })()
    brandsInflight = task.finally(() => {
      brandsInflight = null
    })
    return brandsInflight
  }

  /** 切品牌。和 setTag 一样只记状态，列表由商品库页按 URL 拉。 */
  function setBrand(next: number | null) {
    activeBrand.value = next
  }

  /** 当前品牌名，商品库页标题用 */
  const activeBrandName = computed(() => {
    if (activeBrand.value === null) return ''
    return brands.value.find((b) => b.id === activeBrand.value)?.name ?? ''
  })

  /**
   * 分类 / 位置候选。
   *
   * 以前这两项写死在 data/options.ts，和库里实际用的值完全脱节
   * （库里在用的「冲饮」「速冻食品」压根不在候选里）。现在后端一张字典表统一维护，
   * 名录入页和商品档案页都读这里，新建 / 改名后调一次 fetchOptions 即可。
   */
  const categories = ref<OptionItem[]>([])
  const locations = ref<OptionItem[]>([])

  function fetchConfig(): Promise<void> {
    if (configInflight) return configInflight
    const task = (async () => {
      try {
        const data = await api.get<{ soon_days: number }>('/api/config')
        if (Number.isInteger(data.soon_days) && data.soon_days >= 0) {
          soonDays.value = data.soon_days
        }
      } catch {
        /* 静默：拉不到就用默认 3 天，页面不会因为配置接口挂掉而白屏 */
      }
    })()
    configInflight = task.finally(() => {
      configInflight = null
    })
    return configInflight
  }

  function fetchOptions(): Promise<void> {
    if (optionsInflight) return optionsInflight
    const task = (async () => {
      try {
        const data = await api.get<OptionsPayload>('/api/options')
        categories.value = data.categories
        locations.value = data.locations
      } catch {
        /* 静默：候选拉不到时下拉会退化成只有「旧值」，表单本身还能用 */
      }
    })()
    optionsInflight = task.finally(() => {
      optionsInflight = null
    })
    return optionsInflight
  }
  /**
   * 食材表（侧栏第四段 + 录入页下拉 + 管理页共用一份）。
   *
   * 失败静默：食材拉不到时下拉会退化成「未归类」，录入本身还能用；
   * 管理页自己会再拉一次并把错误显示出来。
   */
  function fetchIngredients(): Promise<void> {
    if (ingredientsInflight) return ingredientsInflight
    const task = (async () => {
      try {
        const data = await api.get<IngredientsPayload>('/api/ingredients')
        ingredients.value = data.ingredients
        ingredientKinds.value = data.kinds
        untaggedCount.value = data.untagged
        // 当前选中的食材被删了 → 退回「全部」，否则列表空着且没有解释
        if (
          typeof activeIngredient.value === 'number' &&
          !data.ingredients.some((item) => item.id === activeIngredient.value)
        ) {
          activeIngredient.value = null
        }
      } catch {
        /* 静默：食材是辅助维度，拉不到不该让清单页报错 */
      }
    })()
    ingredientsInflight = task.finally(() => {
      ingredientsInflight = null
    })
    return ingredientsInflight
  }

  /** 切食材筛选：和切分组一样立刻重拉列表 */
  async function setIngredient(next: GroupKey, sync = true) {
    // 和「按大类筛」是同一维度的两种粒度：这次点了什么就以什么为准。
    // next = null（全部食材）也要把大类清掉，否则点「全部」还在筛着「肉类」。
    // 同时和分组互斥：点食材就把分组清掉，避免两个条件叠加出空表。
    const changed =
      activeIngredient.value !== next ||
      activeIngredientKind.value !== null ||
      activeGroup.value !== null
    activeIngredient.value = next
    activeIngredientKind.value = null
    activeGroup.value = null
    if (!sync || !changed) return
    await fetchItems()
  }

  /**
   * 切食材大类：侧栏点「肉类」「蔬菜」这些标题行时用。
   *
   * 和 setIngredient 镜像：选了整类就把单个食材让出来，免得两个条件求交集后空表；
   * 传 null（全部食材）时同样两边都清。key = 'none' 表示「食材没填大类」的那一组。
   */
  async function setIngredientKind(next: string | null, sync = true) {
    const changed =
      activeIngredientKind.value !== next ||
      activeIngredient.value !== null ||
      activeGroup.value !== null
    activeIngredientKind.value = next
    activeIngredient.value = null
    activeGroup.value = null
    if (!sync || !changed) return
    await fetchItems()
  }

  /** 当前食材名，页头标题用；「未归类」也返回文字 */
  const activeIngredientName = computed(() => {
    if (activeIngredient.value === null) return ''
    if (activeIngredient.value === 'none') return '未归类'
    return (
      ingredients.value.find((item) => item.id === activeIngredient.value)?.name ?? ''
    )
  })

  /** 当前食材大类名，页头标题用；没有大类筛选时是空串 */
  const activeIngredientKindName = computed(() => {
    if (activeIngredientKind.value === null) return ''
    if (activeIngredientKind.value === 'none') return '未分类'
    return activeIngredientKind.value
  })

  /** 页头「食材 · X」统一取这个：按单个食材和按大类只有一种生效 */
  const activeIngredientLabel = computed(
    () => activeIngredientName.value || activeIngredientKindName.value,
  )

  /** 侧栏只列「现在真有东西」的食材，几十个空食材堆在侧栏没人看 */
  const stockedIngredients = computed(() =>
    ingredients.value.filter((item) => item.item_count > 0),
  )

  /**
   * 侧栏「食材」段的分段：大类标题 + 该类下在库的食材。
   *
   * 顺序用后端给的固定顺序（蛋奶、蔬菜、菌菇、肉类……），
   * 没填大类的食材兜到最后一段「未分类」；空的段直接不显示，
   * 免得侧栏被十个标题撑长。
   */
  const ingredientGroups = computed(() => {
    const pool = stockedIngredients.value
    const order = ingredientKinds.value.length
      ? ingredientKinds.value
      : [...new Set(pool.map((item) => item.kind).filter(Boolean))]

    const groups = order
      .map((kind) => {
        const items = pool.filter((item) => item.kind === kind)
        return {
          key: kind,
          label: kind,
          items,
          count: items.reduce((sum, item) => sum + item.item_count, 0),
        }
      })
      .filter((group) => group.items.length > 0)

    const blank = pool.filter((item) => !item.kind)
    if (blank.length) {
      groups.push({
        key: 'none',
        label: '未分类',
        items: blank,
        count: blank.reduce((sum, item) => sum + item.item_count, 0),
      })
    }
    return groups
  })

  /** 未归类的在库条数：老数据没挂食材时给个数字，点进去就能补 */
  const untaggedCount = ref(0)

  /**
   * 切分组：列表和计数一起刷新。
   *
   * sync=false 表示「只记状态，先别发请求」——用于在扫码/统计页点分组时：
   * 马上要跳回首页，跳过去后 HomeView 的 onMounted 会统一拉一次，
   * 这里再拉就是重复请求。
   */
  async function setGroup(next: GroupKey, sync = true) {
    // 分组和食材（含食材大类）只能选一个：点分组就把食材那两个清掉。
    // changed 要把被清掉的也算进去，否则「原分组相同、但食材正选着」时不会重拉列表。
    const changed =
      activeGroup.value !== next ||
      activeIngredient.value !== null ||
      activeIngredientKind.value !== null
    activeGroup.value = next
    activeIngredient.value = null
    activeIngredientKind.value = null
    if (!sync || !changed) return
    await Promise.all([fetchItems(), fetchGroups()])
  }

  const count = computed(() => items.value.length)

  /** 侧栏「全部」的数字：各分组 + 未分组 = 在库总数，不用再发一次请求 */
  const activeTotal = computed(
    () => groups.value.reduce((sum, g) => sum + g.count, 0) + ungrouped.value,
  )

  /** 当前分组名，页面副标题用；「全部」时为空字符串 */
  const activeGroupName = computed(() => {
    if (activeGroup.value === null) return ''
    if (activeGroup.value === 'none') return '未分组'
    return groups.value.find((g) => g.id === activeGroup.value)?.name ?? ''
  })

  return {
    items,
    filter,
    keyword,
    loading,
    error,
    itemsReady,
    count,
    groups,
    ungrouped,
    activeGroup,
    activeTotal,
    activeGroupName,
    tags,
    skuTotal,
    activeTag,
    activeTagName,
    brands,
    brandsError,
    activeBrand,
    activeBrandName,
    skuRevision,
    categories,
    locations,
    ingredients,
    ingredientKinds,
    activeIngredient,
    activeIngredientName,
    activeIngredientKind,
    activeIngredientKindName,
    activeIngredientLabel,
    stockedIngredients,
    ingredientGroups,
    untaggedCount,
    soonDays,
    fetchConfig,
    fetchItems,
    fetchGroups,
    fetchTags,
    fetchBrands,
    fetchOptions,
    fetchIngredients,
    setFilter,
    setGroup,
    setTag,
    setBrand,
    setIngredient,
    setIngredientKind,
    touchSkus,
  }
})
