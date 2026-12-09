<template>
  <span
    class="plugin-card-motif"
    :class="`plugin-card-motif--${spec.id}`"
    aria-hidden="true"
  >
    <svg
      class="plugin-card-motif__svg"
      viewBox="0 0 140 120"
      fill="none"
      focusable="false"
      aria-hidden="true"
    >
      <defs>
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
type PathTuple = readonly [d: string, cls: string, masked?: 1, strokeWidth?: number]
type RingTuple = readonly [cx: number, cy: number, r: number, cls: string, strokeWidth: number]
type DotTuple = readonly [cx: number, cy: number, r: number, cls: string]
type RectTuple = readonly [x: number, y: number, w: number, h: number, rx: number, cls: string]
type EllipseTuple = readonly [cx: number, cy: number, rx: number, ry: number, tx: string, cls: string]

interface MotifSpec {
  id: 'daimao' | 'cat-ears-rings' | 'cat-paw' | 'diamond-star' | 'star-hairpin' | 'cloud-starlight'
  tx: string
  maskFill?: string
  maskStrokes?: readonly (readonly [d: string, w: number])[]
  maskCircles?: readonly (readonly [cx: number, cy: number, r: number, fill: 'black' | 'white'])[]
  rings?: readonly RingTuple[]
  paths: readonly PathTuple[]
  rects?: readonly RectTuple[]
  ellipses?: readonly EllipseTuple[]
  dots?: readonly DotTuple[]
  outerPaths?: readonly (readonly [d: string, cls: string])[]
  outerDots?: readonly DotTuple[]
}

const P = 'm-p'
const S = 'm-s'
const SS = 'm-s m-soft'
const ST = 'm-st'
const STS = 'm-st m-soft'
const B = 'm-b'
const PS = 'm-p m-soft'

const MOTIFS: readonly MotifSpec[] = [
  // 0. 呆猫剪影色块：原图同款自然歪头、宽萌猫耳、放大三连菱格发带、[✦]星芒发卡与清晰留距、豆豆眼与粉腮红
  {
    id: 'daimao',
    tx: 'translate(7 2) rotate(9.5 75 60)',
    maskFill:
      'M47 20C53 25.5 58.5 31 63 35.5L55.5 36.2L58 41.2L48.5 42.2C46.5 34.5 46.2 26.8 47 20Z' +
      'M103 20C97 25.5 91.5 31 87 35.5L94.5 36.2L92 41.2L101.5 42.2C103.5 34.5 103.8 26.8 103 20Z' +
      'M101 56.2L102.3 58.7L104.8 60L102.3 61.3L101 63.8L99.7 61.3L97.2 60L99.7 58.7Z' +
      'M46 69C50.5 66.5 53 69.5 55.5 72C58 64.5 60.5 59 63.5 57C65.8 62.5 67.5 68.5 70.2 72C73.2 66 75.5 60 78.2 58C81 63.5 83 69.5 86 72.5C88.5 67 91 62 93.8 60C96.5 64.5 99.5 68.2 104 70C106.8 82 102.5 96 92.5 102C84 107 66 107 57.5 102C47.5 96 43.2 82 46 69Z',
    maskStrokes: [
      ['M49 46.5L58.5 37L68 46.5L77.5 37L87 46.5L95 38.5M49 37L58.5 46.5L68 37L77.5 46.5L87 37L95 45', 2.9],
      ['M93.5 54.8C98.5 54 103.5 54 108.5 54.8C110.2 55.1 111 56.2 111 58V62C111 63.8 110.2 64.9 108.5 65.2C103.5 65.9 98.5 65.9 93.5 65.2C91.8 64.9 91 63.8 91 62V58C91 56.2 91.8 55.1 93.5 54.8Z', 2.3],
    ],
    paths: [
      ['M41 50C31 59 26 74 27 91C27.5 96.5 31 99 35 95.5C38.5 91.5 40.5 80 43 66ZM109 50C120 59 125.5 74 124.5 91C124 96.5 120.5 99 116.5 95.5C112.5 91.5 110 80 107 66Z', SS],
      ['M44 35A13 13 0 1 0 34 59M106 35A13 13 0 1 1 116 59', ST, undefined, 5.5],
      ['M41 43C40.5 26.5 42 13.5 46.5 9.5C49.5 6.8 59 15.5 69.5 28.8C73.2 28.2 76.8 28.2 80.5 28.8C91 15.5 100.5 6.8 103.5 9.5C108 13.5 109.5 26.5 109 43C118.2 53.5 121 70 116 86.5C112.5 98 103.5 105 93.5 107.2C86.5 108.8 63.5 108.8 56.5 107.2C46.5 105 37.5 98 34 86.5C29 70 31.8 53.5 41 43Z', P, 1],
    ],
    rects: [
      [57.5, 73.5, 7.8, 16.8, 3.9, P],
      [84.7, 73.5, 7.8, 16.8, 3.9, P],
    ],
    ellipses: [
      [52, 91, 6.8, 3.9, 'rotate(8 52 91)', B],
      [98, 91, 6.8, 3.9, 'rotate(-8 98 91)', B],
    ],
    outerDots: [[127, 17, 3.2, S]],
  },
  // 1. 几何猫耳与双环：圆润瓷感内耳柔弧镂空 + 轻盈拱形猫耳发箍与双环
  {
    id: 'cat-ears-rings',
    tx: 'translate(7 4) rotate(5 76 58)',
    maskFill:
      'M48.5 32.5C52.8 38.2 56.5 45.2 58.2 52.8C58.8 55.6 57 57.8 54.2 58C49 58.4 44.2 58 41.2 57C39 56.2 38.2 54.2 38.8 51.8C40.4 44.8 43 38 45.8 32.6C46.6 31.1 47.8 31.2 48.5 32.5Z' +
      'M103.5 30C99.2 36 95.5 43.2 93.8 50.8C93.2 53.6 95 55.8 97.8 56C103 56.4 107.8 56 110.8 55C113 54.2 113.8 52.2 113.2 49.8C111.6 42.8 109 36 106.2 30.2C105.4 28.7 104.2 28.8 103.5 30Z',
    maskCircles: [[76, 110, 33, 'black']],
    rings: [
      [37, 68, 15.5, STS, 6.2],
      [115, 69, 14.5, ST, 5.8],
    ],
    paths: [
      ['M32.5 76.5C35.2 58 39 40 43.2 24.8C44.8 19 50 18 53.8 22.8C60 30.8 65.5 39 70.2 46.2C74 45.2 78 45.2 81.8 46.2C86.5 38.5 92 29.8 98.2 21.2C102 16.4 107.2 17.4 108.8 23.2C113 38.8 116.8 57.5 119.5 76.5C121.2 87.5 114.5 96.2 104.5 97H47.5C37.5 96.2 30.8 87.5 32.5 76.5Z', P, 1],
      ['M76 14C77.5 21.5 80.5 24.5 88 26C80.5 27.5 77.5 30.5 76 38C74.5 30.5 71.5 27.5 64 26C71.5 24.5 74.5 21.5 76 14Z', S],
    ],
    dots: [
      [76, 64, 4.4, B],
      [33, 30, 3.2, PS],
    ],
  },
  // 2. 柔和猫爪色块：双层纸雕肉垫 + 四枚圆润猫爪豆
  {
    id: 'cat-paw',
    tx: 'translate(8 0) rotate(-14 77 64)',
    maskFill: 'M77 65C77.9 69.8 80.2 72.1 85 73C80.2 73.9 77.9 76.2 77 81C76.1 76.2 73.8 73.9 69 73C73.8 72.1 76.1 69.8 77 65Z',
    paths: [
      ['M60 68C60 56.5 70 50 82 50C94 50 104 56.5 104 68C104 80.5 95 88.5 87 87C83.5 86.3 80.5 86.3 77 87C69 88.5 60 80.5 60 68Z', SS],
      ['M55 70C55 58.5 65 52 77 52C89 52 99 58.5 99 70C99 82.5 90 90.5 82 89C78.5 88.3 75.5 88.3 72 89C64 90.5 55 82.5 55 70Z', P, 1],
    ],
    ellipses: [
      [44.5, 48, 8.6, 11.4, 'rotate(-24 44.5 48)', B],
      [65, 33.5, 9.2, 12.2, 'rotate(-8 65 33.5)', P],
      [89, 33.5, 9.2, 12.2, 'rotate(8 89 33.5)', P],
      [109.5, 48, 8.6, 11.4, 'rotate(24 109.5 48)', B],
    ],
    outerDots: [
      [37, 74, 3.6, S],
      [45, 20, 2.8, PS],
    ],
  },
  // 3. 菱格星羽色块：柔角圆润瓷感交错菱格 + 柔和四芒星
  {
    id: 'diamond-star',
    tx: 'translate(5 3) rotate(-13 82 61)',
    maskFill:
      'M56.8 57.7Q59 55.5 61.2 57.7L67.3 63.8Q69.5 66 67.3 68.2L61.2 74.3Q59 76.5 56.8 74.3L50.7 68.2Q48.5 66 50.7 63.8Z' +
      'M102.8 57.7Q105 55.5 107.2 57.7L113.3 63.8Q115.5 66 113.3 68.2L107.2 74.3Q105 76.5 102.8 74.3L96.7 68.2Q94.5 66 96.7 63.8Z',
    paths: [
      ['M77.5 35.5Q82 31 86.5 35.5L102.5 51.5Q107 56 102.5 60.5L86.5 76.5Q82 81 77.5 76.5L61.5 60.5Q57 56 61.5 51.5Z', S],
      ['M54.8 47.2Q59 43 63.2 47.2L77.8 61.8Q82 66 77.8 70.2L63.2 84.8Q59 89 54.8 84.8L40.2 70.2Q36 66 40.2 61.8ZM100.8 47.2Q105 43 109.2 47.2L123.8 61.8Q128 66 123.8 70.2L109.2 84.8Q105 89 100.8 84.8L86.2 70.2Q82 66 86.2 61.8Z', P, 1],
      ['M80 49.5Q82 47.5 84 49.5L88.5 54Q90.5 56 88.5 58L84 62.5Q82 64.5 80 62.5L75.5 58Q73.5 56 75.5 54Z', B],
    ],
    outerPaths: [
      ['M51 12C52.7 20.4 56.3 24 64.8 25.8C56.3 27.6 52.7 31.2 51 39.6C49.3 31.2 45.7 27.6 37.2 25.8C45.7 24 49.3 20.4 51 12Z', P],
      ['M34.6 48.9Q36 47.5 37.4 48.9L40.1 51.6Q41.5 53 40.1 54.4L37.4 57.1Q36 58.5 34.6 57.1L31.9 54.4Q30.5 53 31.9 51.6Z', S],
    ],
    outerDots: [[119, 22, 3.6, B]],
  },
  // 4. 双色星芒发卡徽章：微收腰枕形发卡 + 净窗镂空与璀璨四芒星
  {
    id: 'star-hairpin',
    tx: 'translate(7 2) rotate(-11 75 60)',
    maskFill: 'M48 44C65 41.5 85 41.5 102 44C107 44.8 110 48.5 110 54V68C110 73.5 107 77.2 102 78C85 80.5 65 80.5 48 78C43 77.2 40 73.5 40 68V54C40 48.5 43 44.8 48 44Z',
    paths: [
      ['M44 40C65 37 89 37 110 40C119 41.2 124 47.5 124 56V72C124 80.5 119 86.8 110 88C89 91 65 91 44 88C35 86.8 30 80.5 30 72V56C30 47.5 35 41.2 44 40Z', SS, 1],
      ['M38 34C61 30.8 89 30.8 112 34C121 35.2 126 41.5 126 50V72C126 80.5 121 86.8 112 88C89 91.2 61 91.2 38 88C29 86.8 24 80.5 24 72V50C24 41.5 29 35.2 38 34Z', P, 1],
      ['M75 44C77.1 54.4 81.2 58.5 91.5 61C81.2 63.5 77.1 67.6 75 78C72.9 67.6 68.8 63.5 58.5 61C68.8 58.5 72.9 54.4 75 44Z', B],
    ],
    outerPaths: [['M46 14C47.2 19.4 49.6 21.8 55 23C49.6 24.2 47.2 26.6 46 32C44.8 26.6 42.4 24.2 37 23C42.4 21.8 44.8 19.4 46 14Z', P]],
    outerDots: [
      [119, 22, 3.8, S],
      [33, 50, 2.8, PS],
    ],
  },
  // 5. 云朵星辉剪影：晴窗云带与星辉夜幕的轻盈叠层剪影
  {
    id: 'cloud-starlight',
    tx: 'translate(8 0)',
    maskCircles: [
      [91, 74, 10.5, 'black'],
      [96, 70.5, 9.2, 'white'],
    ],
    paths: [
      ['M46 80C35 80 27 72 27 62C27 53 34 45 43 44C47 32 59 25 72 28C81 30 87 36 90 43C101 42 111 50 112 61C113 72 104 80 93 80Z', SS],
      ['M44 98C31 98 22 89 22 78C22 68 30 60 40 59C45 45 59 38 73 41C82 43 89 49 93 56C105 54 117 62 119 74C121 87 111 98 98 98Z', P, 1],
      ['M104 12C105.8 20.5 109.5 24.2 118 26C109.5 27.8 105.8 31.5 104 40C102.2 31.5 98.5 27.8 90 26C98.5 24.2 102.2 20.5 104 12Z', S],
      ['M40 22C40.9 26.6 43 28.7 47.5 29.5C43 30.3 40.9 32.4 40 37C39.1 32.4 37 30.3 32.5 29.5C37 28.7 39.1 26.6 40 22Z', P],
    ],
    dots: [[83, 18, 3.2, B]],
  },
]

let motifUidCounter = 0

/** IEEE CRC-32 deterministic hash so every plugin ID stably picks a motif with balanced spread. */
function hashPluginId(id: string): number {
  let crc = 0xffffffff
  for (let i = 0; i < id.length; i += 1) {
    crc ^= id.charCodeAt(i)
    for (let bit = 0; bit < 8; bit += 1) {
      crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1))
    }
  }
  return ~crc >>> 0
}
</script>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  pluginId: string
}>()

const maskId = `nk-cm-${++motifUidCounter}`

const spec = computed<MotifSpec>(() => {
  const key = props.pluginId || 'default'
  return MOTIFS[hashPluginId(key) % MOTIFS.length]!
})
</script>

<style scoped>
/* 方案 B：柔和双色色块剪影（零硬编码色值、零按主题选择器分叉）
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
