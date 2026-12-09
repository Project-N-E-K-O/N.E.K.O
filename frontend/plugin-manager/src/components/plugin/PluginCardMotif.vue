<template>
  <span
    class="plugin-card-motif"
    :class="`plugin-card-motif--${spec.id}`"
    :data-motif-id="spec.id"
    aria-hidden="true"
  >
    <svg
      class="plugin-card-motif__svg"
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

<script setup lang="ts">
import { computed } from 'vue'
import { resolvePluginCardMotif, type MotifId, type MotifSpec } from './pluginCardMotifs'

const props = defineProps<{
  pluginId: string
  motifId?: MotifId | string
}>()

const spec = computed<MotifSpec>(() => resolvePluginCardMotif(props.pluginId, props.motifId))
</script>

<style scoped>
/* 极简星图手绘细线稿背景符号（零硬编码色值、零按主题选择器分叉）
 * --nk-refract-opacity 在晴窗日间为 .78、星辉/黑金夜间为 0：
 * 晴窗静置约 0.40（瓷白底上清透浅青粉手绘笔触），星辉静置 0.31（深靛底上沉静星图金丝）。 */
.plugin-card-motif {
  --motif-line: color-mix(in srgb, var(--nk-line-strong) 66%, var(--nk-primary) 34%);
  --motif-accent: color-mix(in srgb, var(--nk-primary) 82%, var(--nk-line-strong) 18%);
  --motif-rest-opacity: calc(0.31 + var(--nk-refract-opacity, 0) * 0.115);
  --motif-hover-opacity: calc(0.45 + var(--nk-refract-opacity, 0) * 0.14);

  position: absolute;
  top: 2px;
  right: 2px;
  width: clamp(74px, 34%, 92px);
  aspect-ratio: 122 / 104;
  pointer-events: none;
  user-select: none;
  opacity: var(--motif-rest-opacity);
  transform-origin: 86% 16%;
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-base) var(--nk-ease);
}

.plugin-card-motif--daimao {
  top: -2px;
  right: 2px;
  width: clamp(78px, 35%, 92px);
  -webkit-mask-image: linear-gradient(180deg, black 0%, black 79%, transparent 99%);
  mask-image: linear-gradient(180deg, black 0%, black 79%, transparent 99%);
}

.plugin-card-motif--tail-star {
  top: 0;
  right: -2px;
}

.plugin-card-motif__svg {
  display: block;
  width: 100%;
  height: 100%;
  overflow: visible;
}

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
  .plugin-card-motif {
    transition: none;
  }
}
</style>
