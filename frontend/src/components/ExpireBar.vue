<!--
  到期进度条：一条细横条 + 右侧百分比。

  两个列表（清单、商品库）和录入页的预览都用它，省得三处各写一遍百分比计算——
  口径错一处就会看到同一条牛奶在首页 71%、商品库 60%，那比没有进度条更糟。

  【起点】start 传生产日期；空串表示不知道，退回到今天（≈ 入库日）。
          做历史的演示数据时，调用方还可以传 created_at 的前 10 位。
  【颜色】按还剩几天分档，和清单上的徽章同口径：过期红、≤3 天橙、其余绿。
  【不显示】expire 为空或格式不对时整个组件不渲染（v-if 在根节点），
            调用方不用自己判断有没有日期。
-->
<script setup lang="ts">
import { computed } from 'vue'

import { expireProgress } from '@/data/options'

const props = withDefaults(
  defineProps<{
    /** 起点：生产日期 'YYYY-MM-DD'，空 = 用今天 */
    start?: string
    /** 到期日 'YYYY-MM-DD'，空 = 不显示 */
    expire?: string
    /** 右侧百分比，默认显示 */
    showPercent?: boolean
  }>(),
  { start: '', expire: '', showPercent: true },
)

const progress = computed(() => expireProgress(props.start, props.expire))

const title = computed(() =>
  progress.value
    ? `已过 ${progress.value.percent}%，保质期共 ${progress.value.total} 天`
    : '',
)
</script>

<template>
  <div v-if="progress" class="expire-bar" :title="title">
    <div class="expire-track">
      <span
        class="expire-fill"
        :class="`is-${progress.tone}`"
        :style="{ width: `${progress.percent}%` }"
      />
    </div>
    <span v-if="showPercent" class="expire-note">{{ progress.percent }}%</span>
  </div>
</template>
