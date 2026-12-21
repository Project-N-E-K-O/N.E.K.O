<template>
  <!-- 结构和类名跟登记表的 NekoIcons.create() 一样；样式在 neko-ui.css 的 .nk-icon / 「入口图标」，构建时切进来 -->
  <svg
    :class="['nk-icon', { 'nk-icon--entry': isEntry }]"
    viewBox="0 0 24 24"
    aria-hidden="true"
    focusable="false"
    :data-nk-icon="icon.name"
    :style="sizeStyle"
    v-html="markup"
  />
</template>

<script lang="ts">
// 一个页面里蒙版 id 不能重复：每个实例拿一个序号（不用 useId：同一页上可能有好几个 Vue 应用）
let maskSeq = 0
</script>

<script setup lang="ts">
/**
 * 图标。数据只有一份：图标登记表 static/avatar/avatar-ui-icons.js，构建时变成 virtual:neko-icons（见 src/assets/icons/nekoIcons.mjs）。
 *
 *   import { iconRefresh, iconPuzzleEntry } from 'virtual:neko-icons'
 *   <NekoIcon :icon="iconRefresh" />                    小图标：一色细线，跟文字色
 *   <NekoIcon :icon="iconPuzzleEntry" :size="22" />     入口图标（icon…Entry）：晴窗显剪纸、星辉显细线（样式库按主题切）；
 *                                                        这个名字没有剪纸层时照旧只出细线
 * 传的是图标对象不是名字：打包器才能只留用到的那几个。小图标和入口图标是两个导出，剪纸数据只跟着入口图标走。
 * 喂给 Element Plus 的 `:icon=` 用 nekoElIcon(iconX)（./nekoElIcon.ts）。
 */
import { computed } from 'vue'
import { nekoIconCut, type NekoIconDef } from 'virtual:neko-icons'

const props = withDefaults(
  defineProps<{
    /** 小图标用 iconX，入口图标（22px 以上的入口：侧栏、开发者中心的行、空状态）用 iconXEntry */
    icon: NekoIconDef
    /** 宽高；数字按 px。不给就用样式表的（.nk-icon 默认 20px，调用方自己的类可以改） */
    size?: number | string
  }>(),
  { size: undefined },
)

const maskId = `nk-i-m-pm${++maskSeq}`

const isEntry = computed(() => Boolean(props.icon.cut))
const markup = computed(() =>
  isEntry.value ? `<g class="nk-i-line">${props.icon.line}</g>${nekoIconCut(props.icon, maskId)}` : props.icon.line,
)
const sizeStyle = computed(() => {
  if (props.size === undefined || props.size === null || props.size === '') return undefined
  const value = typeof props.size === 'number' ? `${props.size}px` : props.size
  return { width: value, height: value }
})
</script>
