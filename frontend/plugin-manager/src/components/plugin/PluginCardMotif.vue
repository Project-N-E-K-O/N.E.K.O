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
            stroke-linejoin="miter"
            stroke-miterlimit="3"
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
  // 0. 呆猫剪影色块：Q 版猫耳、双圆环、三连菱格发带、[✦]星芒发卡、竖胶囊眼与柔粉腮红
  {
    id: 'daimao',
    tx: 'translate(2 2) rotate(7 75 60)',
    maskFill:
      'M47 20C53 25.5 58.5 31 63 35.5L55.5 36.2L58 41.2L48.5 42.2C46.5 34.5 46.2 26.8 47 20Z' +
      'M103 20C97 25.5 91.5 31 87 35.5L94.5 36.2L92 41.2L101.5 42.2C103.5 34.5 103.8 26.8 103 20Z' +
      'M100 54.3L101.3 56.8L103.8 58.1L101.3 59.4L100 61.9L98.7 59.4L96.2 58.1L98.7 56.8Z' +
      'M46 68C50.5 65.5 53 68.5 55.5 71C58 63.5 60.5 58 63.5 56C65.8 61.5 67.5 67.5 70.2 71C73.2 65 75.5 59 78.2 57C81 62.5 83 68.5 86 71.5C88.5 66 91 61 93.8 59C96.5 63.5 99.5 67.2 104 69C106.8 81 102.5 95.5 92.5 101.5C84 106.6 66 106.6 57.5 101.5C47.5 95.5 43.2 81 46 68Z',
    maskStrokes: [
      ['M52 47.5L60.5 39L69 47.5L77.5 39L86 47.5L94.5 39M52 39L60.5 47.5L69 39L77.5 47.5L86 39L94.5 47.5', 2.6],
      ['M92.5 52.8C97.5 52 102.5 52 107.5 52.8C109.2 53.1 110 54.2 110 56V60.2C110 62 109.2 63.1 107.5 63.4C102.5 64.1 97.5 64.1 92.5 63.4C90.8 63.1 90 62 90 60.2V56C90 54.2 90.8 53.1 92.5 52.8Z', 2.3],
    ],
    paths: [
      ['M40 49C28 59 22.5 75 23.5 93C24 98.5 28 101 32.5 97.5C36.5 93 39 81 42 66ZM110 49C122 59 127.5 75 126.5 93C126 98.5 122 101 117.5 97.5C113.5 93 111 81 108 66Z', SS],
      ['M43 34A13.5 13.5 0 1 0 32 59M107 34A13.5 13.5 0 1 1 118 59', ST, undefined, 5.5],
      ['M41 43C40.5 26.5 42 13.5 46.5 9.5C49.5 6.8 59 15.5 69.5 28.8C73.2 28.2 76.8 28.2 80.5 28.8C91 15.5 100.5 6.8 103.5 9.5C108 13.5 109.5 26.5 109 43C118.2 53.5 121 70 116 86.5C112.5 98 103.5 105 93.5 107.2C86.5 108.8 63.5 108.8 56.5 107.2C46.5 105 37.5 98 34 86.5C29 70 31.8 53.5 41 43Z', P, 1],
    ],
    rects: [
      [57.5, 72.5, 7.8, 16.8, 3.9, P],
      [84.7, 72.5, 7.8, 16.8, 3.9, P],
    ],
    ellipses: [
      [52, 90, 6.8, 3.9, 'rotate(8 52 90)', B],
      [98, 90, 6.8, 3.9, 'rotate(-8 98 90)', B],
    ],
    outerPaths: [['M21 16C22 21 24 23 29 24C24 25 22 27 21 32C20 27 18 25 13 24C18 23 20 21 21 16Z', S]],
  },
  // 1. 几何猫耳与双环：轻盈弧带猫耳剪影 + 交叠柔和双环与四芒星
  {
    id: 'cat-ears-rings',
    tx: 'translate(2 4) rotate(5 76 58)',
    maskFill: 'M47 34L58 58L39 59ZM105 31L94 56L113 57Z',
    maskCircles: [[76, 109, 33, 'black']],
    rings: [
      [35, 68, 16, STS, 6.2],
      [117, 69, 14.5, ST, 5.8],
    ],
    paths: [
      ['M32 76L43 24C44.2 18.5 49.5 17.5 53 22L70 46C74 45 78 45 82 46L99 20C102.5 15.5 107.8 16.5 109 22L120 76C122 87 115 96 105 97H47C37 96 30 87 32 76Z', P, 1],
      ['M76 14C77.5 21.5 80.5 24.5 88 26C80.5 27.5 77.5 30.5 76 38C74.5 30.5 71.5 27.5 64 26C71.5 24.5 74.5 21.5 76 14Z', S],
    ],
    dots: [
      [76, 64, 4.2, B],
      [26, 30, 3.2, PS],
    ],
  },
  // 2. 柔和猫爪色块：双层纸雕肉垫 + 四枚圆润猫爪豆
  {
    id: 'cat-paw',
    tx: 'translate(4 0) rotate(-14 77 64)',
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
      [29, 74, 3.6, S],
      [39, 20, 2.8, PS],
    ],
  },
  // 3. 菱格星羽色块：呼应呆猫三连发带的交错几何菱格 + 柔和四芒星
  {
    id: 'diamond-star',
    tx: 'translate(2 2) rotate(-14 78 60)',
    maskFill: 'M43 66L54 55L65 66L54 77ZM91 66L102 55L113 66L102 77Z',
    paths: [
      ['M78 30L104 56L78 82L52 56Z', S],
      ['M54 42L78 66L54 90L30 66ZM102 42L126 66L102 90L78 66Z', P, 1],
      ['M78 48L86 56L78 64L70 56Z', B],
    ],
    outerPaths: [
      ['M42 12C43.8 20.8 47.6 24.6 56.5 26.5C47.6 28.4 43.8 32.2 42 41C40.2 32.2 36.4 28.4 27.5 26.5C36.4 24.6 40.2 20.8 42 12Z', P],
      ['M24 49L29 54L24 59L19 54Z', S],
    ],
    outerDots: [[115, 22, 3.6, B]],
  },
  // 4. 双色星芒发卡徽章：微收腰枕形发卡 + 镂空净窗与璀璨四芒星
  {
    id: 'star-hairpin',
    tx: 'translate(3 2) rotate(-11 75 60)',
    maskFill: 'M48 44C65 41.5 85 41.5 102 44C107 44.8 110 48.5 110 54V68C110 73.5 107 77.2 102 78C85 80.5 65 80.5 48 78C43 77.2 40 73.5 40 68V54C40 48.5 43 44.8 48 44Z',
    paths: [
      ['M44 40C65 37 89 37 110 40C119 41.2 124 47.5 124 56V72C124 80.5 119 86.8 110 88C89 91 65 91 44 88C35 86.8 30 80.5 30 72V56C30 47.5 35 41.2 44 40Z', SS, 1],
      ['M38 34C61 30.8 89 30.8 112 34C121 35.2 126 41.5 126 50V72C126 80.5 121 86.8 112 88C89 91.2 61 91.2 38 88C29 86.8 24 80.5 24 72V50C24 41.5 29 35.2 38 34Z', P, 1],
      ['M75 44C77.1 54.4 81.2 58.5 91.5 61C81.2 63.5 77.1 67.6 75 78C72.9 67.6 68.8 63.5 58.5 61C68.8 58.5 72.9 54.4 75 44Z', B],
    ],
    outerPaths: [['M36 14C37.2 19.6 39.8 22.2 45.5 23.5C39.8 24.8 37.2 27.4 36 33C34.8 27.4 32.2 24.8 26.5 23.5C32.2 22.2 34.8 19.6 36 14Z', P]],
    outerDots: [
      [115, 22, 3.8, S],
      [22, 50, 2.8, PS],
    ],
  },
  // 5. 云朵星辉剪影：晴窗云带与星辉夜幕的轻盈叠层剪影
  {
    id: 'cloud-starlight',
    tx: 'translate(4 0)',
    maskCircles: [
      [91, 74, 10.5, 'black'],
      [96, 70.5, 9.2, 'white'],
    ],
    paths: [
      ['M46 80C35 80 27 72 27 62C27 53 34 45 43 44C47 32 59 25 72 28C81 30 87 36 90 43C101 42 111 50 112 61C113 72 104 80 93 80Z', SS],
      ['M44 98C31 98 22 89 22 78C22 68 30 60 40 59C45 45 59 38 73 41C82 43 89 49 93 56C105 54 117 62 119 74C121 87 111 98 98 98Z', P, 1],
      ['M104 12C105.8 20.5 109.5 24.2 118 26C109.5 27.8 105.8 31.5 104 40C102.2 31.5 98.5 27.8 90 26C98.5 24.2 102.2 20.5 104 12Z', S],
      ['M34 23C34.9 27.6 37 29.7 41.5 30.5C37 31.3 34.9 33.4 34 38C33.1 33.4 31 31.3 26.5 30.5C31 29.7 33.1 27.6 34 23Z', P],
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
 * 晴窗（--nk-refract-opacity: .78）→ 晴空青蓝 + 柔樱粉的通透浅纸雕色块
 * 星辉（--nk-refract-opacity: 0）  → 暖星辉金 + 暮光紫梅的沉静微光剪影 */
.plugin-card-motif {
  --motif-primary: color-mix(in srgb, var(--nk-primary) 80%, var(--nk-icon));
  --motif-secondary: color-mix(
    in srgb,
    var(--nk-pink) calc(var(--nk-refract-opacity, 0) * 96%),
    color-mix(in srgb, var(--nk-icon) 52%, var(--nk-lit-b))
  );
  --motif-blush: var(--nk-pink);
  --motif-rest-opacity: calc(0.165 + var(--nk-refract-opacity, 0) * 0.065);
  --motif-hover-opacity: calc(0.245 + var(--nk-refract-opacity, 0) * 0.09);

  position: absolute;
  top: -2px;
  right: -4px;
  width: clamp(82px, 38%, 102px);
  aspect-ratio: 140 / 120;
  pointer-events: none;
  user-select: none;
  opacity: var(--motif-rest-opacity);
  transform-origin: 85% 18%;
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
  opacity: 0.72;
}

@media (prefers-reduced-motion: reduce) {
  .plugin-card-motif {
    transition: none;
  }
}
</style>
