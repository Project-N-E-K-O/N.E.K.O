<template>
  <span
    class="plugin-card-motif"
    :class="`plugin-card-motif--${spec.id}`"
    :data-motif-id="spec.id"
    aria-hidden="true"
  >
    <svg
      class="plugin-card-motif__svg"
      viewBox="0 0 140 120"
      fill="none"
      focusable="false"
      aria-hidden="true"
    >
      <defs v-if="hasMask">
        <mask :id="maskId" maskUnits="userSpaceOnUse" x="0" y="0" width="140" height="120">
          <rect width="140" height="120" fill="white" />
          <path v-if="spec.maskFill" :d="spec.maskFill" fill="black" />
          <path
            v-for="(s, idx) in spec.maskStrokes"
            :key="idx"
            :d="s[0]"
            fill="none"
            stroke="black"
            :stroke-width="s[1]"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
          <circle
            v-for="(c, idx) in spec.maskCircles"
            :key="`mc${idx}`"
            :cx="c[0]"
            :cy="c[1]"
            :r="c[2]"
            :fill="c[3]"
          />
        </mask>
      </defs>
      <g :transform="spec.tx">
        <circle
          v-for="(c, idx) in spec.rings"
          :key="`r${idx}`"
          :class="c[3]"
          :cx="c[0]"
          :cy="c[1]"
          :r="c[2]"
          :stroke-width="c[4]"
        />
        <path
          v-for="(p, idx) in spec.paths"
          :key="`p${idx}`"
          :class="p[1]"
          :d="p[0]"
          :mask="p[2] ? `url(#${maskId})` : undefined"
          :stroke-width="p[3]"
          :stroke-linecap="p[3] ? 'round' : undefined"
          :stroke-linejoin="p[3] ? 'round' : undefined"
        />
        <rect
          v-for="(r, idx) in spec.rects"
          :key="`q${idx}`"
          :class="r[5]"
          :x="r[0]"
          :y="r[1]"
          :width="r[2]"
          :height="r[3]"
          :rx="r[4]"
          :transform="r[6]"
        />
        <ellipse
          v-for="(e, idx) in spec.ellipses"
          :key="`e${idx}`"
          :class="e[5]"
          :cx="e[0]"
          :cy="e[1]"
          :rx="e[2]"
          :ry="e[3]"
          :transform="e[4]"
        />
        <circle
          v-for="(d, idx) in spec.dots"
          :key="`d${idx}`"
          :class="d[3]"
          :cx="d[0]"
          :cy="d[1]"
          :r="d[2]"
        />
      </g>
      <path
        v-for="(p, idx) in spec.outerPaths"
        :key="`op${idx}`"
        :class="p[1]"
        :d="p[0]"
      />
      <circle
        v-for="(d, idx) in spec.outerDots"
        :key="`od${idx}`"
        :class="d[3]"
        :cx="d[0]"
        :cy="d[1]"
        :r="d[2]"
      />
    </svg>
  </span>
</template>

<script lang="ts">
let motifUidCounter = 0
</script>

<script setup lang="ts">
import { computed } from 'vue'
import { resolvePluginCardMotif, type MotifId, type MotifSpec } from './pluginCardMotifs'

const props = defineProps<{
  pluginId: string
  motifId?: MotifId | string
}>()

const maskId = `nk-cm-${++motifUidCounter}`

const spec = computed<MotifSpec>(() => resolvePluginCardMotif(props.pluginId, props.motifId))

const hasMask = computed(
  () =>
    Boolean(spec.value.maskFill) ||
    Boolean(spec.value.maskStrokes?.length) ||
    Boolean(spec.value.maskCircles?.length),
)
</script>

<style scoped>
/* 柔和双色纸雕背景符号（零硬编码色值、零按主题选择器分叉）
 * 晴窗：--nk-lit-a 晴空蓝 + 樱花粉（--nk-pink / --nk-lit-b）的通透浅纸雕色块
 * 星辉：--nk-lit-a 纯蜜金 + 星辉粉金的沉静微光剪影（不掺冷紫冲灰） */
.plugin-card-motif {
  --motif-primary: var(--nk-lit-a);
  --motif-secondary: color-mix(in srgb, var(--nk-pink) 65%, var(--nk-lit-b));
  --motif-blush: var(--nk-pink);
  --motif-rest-opacity: calc(0.20 + var(--nk-refract-opacity, 0) * 0.025);
  --motif-hover-opacity: calc(0.30 + var(--nk-refract-opacity, 0) * 0.04);

  position: absolute;
  top: -3px;
  right: -4px;
  width: clamp(74px, 34%, 94px);
  aspect-ratio: 140 / 120;
  pointer-events: none;
  user-select: none;
  opacity: var(--motif-rest-opacity);
  transform-origin: 86% 16%;
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-base) var(--nk-ease);
}

.plugin-card-motif__svg {
  display: block;
  width: 100%;
  height: 100%;
  overflow: visible;
}

.m-p {
  fill: var(--motif-primary);
}

.m-pt {
  fill: none;
  stroke: var(--motif-primary);
}

.m-s {
  fill: var(--motif-secondary);
}

.m-st {
  fill: none;
  stroke: var(--motif-secondary);
}

.m-b {
  fill: var(--motif-blush);
}

.m-soft {
  opacity: 0.78;
}

@media (prefers-reduced-motion: reduce) {
  .plugin-card-motif {
    transition: none;
  }
}
</style>
