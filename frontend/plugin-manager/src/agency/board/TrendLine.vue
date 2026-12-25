<template>
  <!-- How one number went over the last few requests: one line on a scale of its own. The value beside it is the last one's, or that of the one pointed at. -->
  <div
    class="trend" role="slider" tabindex="0" :aria-label="label" aria-valuemin="1" :aria-valuemax="values.length" :aria-valuenow="at + 1" :aria-valuetext="shown ? say(shown.value) : '—'"
    @pointermove="point" @pointerleave="emit('hot', null)" @blur="emit('hot', null)" @keydown="step"
  >
    <span class="trend__name">{{ label }}</span>
    <span class="trend__plot" ref="plot" :style="{ '--trend-c': color }">
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        <path v-for="(piece, index) in pieces" :key="`a${index}`" class="trend__wash" :d="piece.wash" />
        <path v-for="(piece, index) in pieces" :key="index" class="trend__line" :d="piece.line" />
      </svg>
      <i v-if="hot !== null" class="trend__hair" :style="{ left: `${xOf(hot)}%` }" />
      <i v-if="shown" class="trend__dot" :style="{ left: `${xOf(shown.at)}%`, top: `${yOf(shown.value)}%` }" />
    </span>
    <span class="trend__value">{{ shown ? say(shown.value) : '—' }}</span>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'

const props = defineProps<{
  label: string
  /** The oldest first; null: not known of that one. */
  values: readonly (number | null)[]
  /** What the top of the scale stands for; the largest of them where it is not given. The bottom is 0. */
  most?: number
  color: string
  say: (value: number) => string
  hot: number | null
}>()
const emit = defineEmits<{ hot: [index: number | null] }>()
const plot = ref<HTMLElement | null>(null)
const top = computed(() => props.most ?? Math.max(1e-6, ...props.values.map((value) => value ?? 0)) * 1.08)
const xOf = (index: number) => (props.values.length > 1 ? (index / (props.values.length - 1)) * 100 : 100)
const yOf = (value: number) => 100 - Math.min(1, value / top.value) * 100
const pieces = computed(() => {
  const runs: { index: number; value: number }[][] = []
  let run: { index: number; value: number }[] = []
  props.values.forEach((value, index) => {
    if (value === null) {
      if (run.length) runs.push(run)
      run = []
    } else run.push({ index, value })
  })
  if (run.length) runs.push(run)
  return runs.filter((each) => each.length > 1).map((each) => {
    const line = each.map(({ index, value }, at) => `${at ? 'L' : 'M'}${xOf(index).toFixed(2)} ${yOf(value).toFixed(2)}`).join('')
    return { line, wash: `${line}L${xOf(each[each.length - 1]!.index).toFixed(2)} 100L${xOf(each[0]!.index).toFixed(2)} 100Z` }
  })
})
const last = computed(() => {
  for (let at = props.values.length - 1; at >= 0; at -= 1) if (props.values[at] !== null) return { at, value: props.values[at]! }
  return null
})
const shown = computed(() => {
  const value = props.hot === null ? null : props.values[props.hot] ?? null
  return props.hot === null ? last.value : value === null ? null : { at: props.hot, value }
})
const at = computed(() => props.hot ?? last.value?.at ?? 0)
/** With the keys, from one request to the next. */
function step(event: KeyboardEvent) {
  const to = { ArrowLeft: at.value - 1, ArrowRight: at.value + 1, Home: 0, End: props.values.length - 1 }[event.key]
  if (to === undefined) return
  event.preventDefault()
  emit('hot', Math.min(props.values.length - 1, Math.max(0, to)))
}
function point(event: PointerEvent) {
  const box = plot.value?.getBoundingClientRect()
  if (!box?.width || !props.values.length) return
  const share = Math.min(1, Math.max(0, (event.clientX - box.left) / box.width))
  emit('hot', Math.round(share * (props.values.length - 1)))
}
</script>

<style scoped>
.trend { border-radius: var(--nk-r-row); display: grid; grid-template-columns: 5.4em minmax(0, 1fr) 4.4em; align-items: center; column-gap: 10px; height: 40px; }
.trend__name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.trend__plot { position: relative; height: 32px; box-shadow: 0 1px 0 var(--nk-line); }
.trend__plot svg { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; }
.trend__line { fill: none; stroke: var(--trend-c); stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; vector-effect: non-scaling-stroke; }
.trend__wash { fill: var(--trend-c); opacity: .12; }
.trend__dot { position: absolute; width: 8px; height: 8px; margin: -4px 0 0 -4px; border-radius: 50%; background: var(--trend-c); box-shadow: 0 0 0 2px var(--nk-surface-solid); }
.trend__hair { position: absolute; top: -2px; bottom: 0; width: 1px; background: var(--nk-line-strong); }
.trend__value { text-align: end; color: var(--nk-ink); font: var(--nk-type-value); font-variant-numeric: tabular-nums; letter-spacing: 0; }
</style>
