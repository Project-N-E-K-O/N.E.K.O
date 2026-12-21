<template>
  <span
    class="plugin-card-motif"
    :class="`plugin-card-motif--${spec.id}`"
    :data-motif-id="spec.id"
    aria-hidden="true"
  >
    <!-- 晴窗（日间）层：柔和双色瓷感纸雕色块（--nk-refract-opacity = .78 时显影） -->
    <svg
      class="plugin-card-motif__svg plugin-card-motif__layer--day"
      viewBox="0 0 140 120"
      focusable="false"
      aria-hidden="true"
    >
      <defs v-if="hasMask">
        <mask :id="maskId" maskUnits="userSpaceOnUse" x="0" y="0" width="140" height="120">
          <rect x="0" y="0" width="140" height="120" fill="white" />
          <path
            v-for="(d, idx) in paperCutSpec.maskFill"
            :key="`mf${idx}`"
            :d="d"
            fill="black"
          />
          <path
            v-for="(stroke, idx) in paperCutSpec.maskStrokes"
            :key="`ms${idx}`"
            :d="stroke[0]"
            fill="none"
            stroke="black"
            :stroke-width="stroke[1]"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
          <circle
            v-for="(c, idx) in paperCutSpec.maskCircles"
            :key="`mc${idx}`"
            :cx="c[0]"
            :cy="c[1]"
            :r="c[2]"
            :fill="c[3] ?? 'black'"
          />
        </mask>
      </defs>
      <g :transform="paperCutSpec.tx">
        <circle
          v-for="(ring, idx) in paperCutSpec.rings"
          :key="`dr${idx}`"
          :class="ring[3]"
          :cx="ring[0]"
          :cy="ring[1]"
          :r="ring[2]"
          :stroke-width="ring[4]"
        />
        <path
          v-for="(p, idx) in paperCutSpec.paths"
          :key="`dp${idx}`"
          :class="p[1]"
          :d="p[0]"
          :mask="p[2] && hasMask ? `url(#${maskId})` : undefined"
          :stroke-width="p[3]"
        />
        <rect
          v-for="(r, idx) in paperCutSpec.rects"
          :key="`drc${idx}`"
          :class="r[5]"
          :x="r[0]"
          :y="r[1]"
          :width="r[2]"
          :height="r[3]"
          :rx="r[4]"
          :transform="r[6]"
          :mask="r[7] && hasMask ? `url(#${maskId})` : undefined"
        />
        <ellipse
          v-for="(e, idx) in paperCutSpec.ellipses"
          :key="`de${idx}`"
          :class="e[5]"
          :cx="e[0]"
          :cy="e[1]"
          :rx="e[2]"
          :ry="e[3]"
          :transform="e[4]"
        />
        <circle
          v-for="(dot, idx) in paperCutSpec.dots"
          :key="`dd${idx}`"
          :class="dot[3]"
          :cx="dot[0]"
          :cy="dot[1]"
          :r="dot[2]"
        />
      </g>
      <path
        v-for="(p, idx) in paperCutSpec.outerPaths"
        :key="`dop${idx}`"
        :class="p[1]"
        :d="p[0]"
      />
      <circle
        v-for="(dot, idx) in paperCutSpec.outerDots"
        :key="`dod${idx}`"
        :class="dot[3]"
        :cx="dot[0]"
        :cy="dot[1]"
        :r="dot[2]"
      />
    </svg>

    <!-- 星辉（夜间）层：极简星图手绘细线金丝（--nk-refract-opacity = 0 时显影） -->
    <svg
      class="plugin-card-motif__svg plugin-card-motif__layer--night"
      viewBox="0 0 122 104"
      fill="none"
      focusable="false"
      aria-hidden="true"
    >
      <g :transform="spec.tx">
        <path
          v-for="(p, idx) in spec.paths"
          :key="`p${idx}`"
          :class="p[1]"
          :d="p[0]"
          :transform="p[2]"
        />
        <rect
          v-for="(r, idx) in spec.rects"
          :key="`r${idx}`"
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
          :class="e[4]"
          :cx="e[0]"
          :cy="e[1]"
          :rx="e[2]"
          :ry="e[3]"
          :transform="e[5]"
        />
        <circle
          v-for="(c, idx) in spec.circles"
          :key="`c${idx}`"
          :class="c[3]"
          :cx="c[0]"
          :cy="c[1]"
          :r="c[2]"
        />
      </g>
      <path
        v-for="(p, idx) in spec.outerPaths"
        :key="`op${idx}`"
        :class="p[1]"
        :d="p[0]"
        :transform="p[2]"
      />
      <circle
        v-for="(c, idx) in spec.outerCircles"
        :key="`oc${idx}`"
        :class="c[3]"
        :cx="c[0]"
        :cy="c[1]"
        :r="c[2]"
      />
    </svg>
  </span>
</template>

<script lang="ts">
let motifMaskSeq = 0
</script>

<script setup lang="ts">
import { computed } from 'vue'
import { resolvePluginCardMotif, type MotifId, type MotifSpec } from './pluginCardMotifs'
import {
  PLUGIN_CARD_PAPERCUT_MOTIFS,
  type PaperCutMotifSpec,
} from './pluginCardPaperCutMotifs'

const props = defineProps<{
  pluginId: string
  motifId?: MotifId
}>()

const maskId = `nk-cm-${++motifMaskSeq}`
const spec = computed<MotifSpec>(() => resolvePluginCardMotif(props.pluginId, props.motifId))
const paperCutSpec = computed<PaperCutMotifSpec>(() => PLUGIN_CARD_PAPERCUT_MOTIFS[spec.value.id])
const hasMask = computed<boolean>(() =>
  Boolean(
    paperCutSpec.value.maskFill?.length ||
      paperCutSpec.value.maskStrokes?.length ||
      paperCutSpec.value.maskCircles?.length,
  ),
)
</script>

<style scoped>
/* 晴窗与星辉双态纹样（零硬编码色值、零 [data-theme="dark"] 选择器分叉）：
 * 利用 --nk-refract-opacity（晴窗日间 .78，星辉/黑金夜间 0）归一为 --motif-day-mix ∈ [0, 1]：
 * - 晴窗（日间）：day-mix = 1 → 纸雕色块显影（静置 0.235 / 悬停 0.35），细线层归零；
 * - 星辉（夜间）：day-mix = 0 → 细线金丝显影（静置 0.31 / 悬停 0.45），色块层归零。 */
.plugin-card-motif {
  --motif-day-mix: clamp(0, calc(var(--nk-refract-opacity, 0) / 0.78), 1);

  /* 日间双色瓷感纸雕色槽 */
  --motif-primary: var(--nk-lit-a);
  --motif-secondary: color-mix(in srgb, var(--nk-pink) 65%, var(--nk-lit-b));
  --motif-blush: var(--nk-pink);

  /* 夜间星图手绘细线色槽 */
  --motif-line: color-mix(in srgb, var(--nk-line-strong) 66%, var(--nk-primary) 34%);
  --motif-accent: color-mix(in srgb, var(--nk-primary) 82%, var(--nk-line-strong) 18%);

  /* 宿主卡片悬停 / 选中通过覆盖 opacity: var(--motif-hover-opacity) 自动联动双层 */
  --motif-rest-opacity: calc(0.31 - var(--motif-day-mix) * 0.075);
  --motif-hover-opacity: calc(0.45 - var(--motif-day-mix) * 0.1);

  position: absolute;
  top: 0;
  right: 0;
  width: clamp(76px, 34%, 94px);
  aspect-ratio: 140 / 120;
  pointer-events: none;
  user-select: none;
  opacity: var(--motif-rest-opacity);
  transform-origin: 86% 16%;
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-base) var(--nk-ease);
}

.plugin-card-motif--daimao .plugin-card-motif__layer--night {
  -webkit-mask-image: linear-gradient(180deg, black 0%, black 79%, transparent 99%);
  mask-image: linear-gradient(180deg, black 0%, black 79%, transparent 99%);
}

.plugin-card-motif--tail-star {
  top: 0;
  right: -2px;
}

.plugin-card-motif__svg {
  position: absolute;
  inset: 0;
  display: block;
  width: 100%;
  height: 100%;
  overflow: visible;
  transition: opacity var(--nk-t-base) var(--nk-ease);
}

.plugin-card-motif__layer--day {
  opacity: var(--motif-day-mix);
}

.plugin-card-motif__layer--night {
  opacity: calc(1 - var(--motif-day-mix));
}

/* ── 日间层：双色瓷感纸雕色块 ── */
.pc-p {
  fill: var(--motif-primary);
}

.pc-pt {
  fill: none;
  stroke: var(--motif-primary);
  stroke-linecap: round;
  stroke-linejoin: round;
}

.pc-s {
  fill: var(--motif-secondary);
}

.pc-st {
  fill: none;
  stroke: var(--motif-secondary);
  stroke-linecap: round;
  stroke-linejoin: round;
}

.pc-b {
  fill: var(--motif-blush);
}

.pc-bt {
  fill: none;
  stroke: var(--motif-blush);
  stroke-linecap: round;
  stroke-linejoin: round;
}

.pc-soft {
  opacity: 0.78;
}

/* ── 夜间层：极简星图细线金丝 ── */
.m-l,
.m-a,
.m-f,
.m-bs {
  fill: none;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.m-l {
  stroke: var(--motif-line);
  stroke-width: 1.7;
}

.m-a {
  stroke: var(--motif-accent);
  stroke-width: 1.65;
}

.m-f {
  stroke: var(--motif-line);
  stroke-width: 1.35;
  opacity: 0.86;
}

.m-bs {
  stroke: var(--nk-pink);
  stroke-width: 1.55;
  opacity: 0.9;
}

.m-e {
  fill: var(--motif-line);
  opacity: 0.92;
}

.m-b {
  fill: var(--nk-pink);
  opacity: 0.92;
}

.m-s {
  fill: var(--motif-accent);
  opacity: 0.88;
}

.m-sb {
  fill: var(--nk-primary);
  opacity: 0.96;
}

.m-d {
  fill: var(--motif-accent);
  opacity: 0.82;
}

@media (prefers-reduced-motion: reduce) {
  .plugin-card-motif,
  .plugin-card-motif__svg {
    transition: none;
  }
}
</style>
