<template>
  <!-- A window with a cat's ears. Unlit until a familiar's body is in its mouth; then its rim and the star at its corner light up. -->
  <span class="gate" :class="{ 'is-near': near !== 'far', 'is-lit': near === 'in' }">
    <span class="gate__in">
      <svg ref="sky" class="gate__sky" viewBox="0 0 400 400">
        <defs>
          <radialGradient id="colony-gate-sky"><stop offset="0" class="c0" /><stop offset=".24" class="c1" /><stop offset=".62" class="c2" /><stop offset="1" class="c3" /></radialGradient>
          <path id="colony-gate-arm" d="M217 200Q223 205 226 210Q229 214 232 221Q234 227 234 236Q235 244 232 254Q230 264 224 275Q218 286 208 297Q198 307 183 316Q168 326 149 332Q129 338 105 339Q81 340 55 334L29 328Q100 318 124 309Q149 300 164 289Q180 279 189 269Q199 259 204 251Q209 243 211 236Q214 230 215 225Q216 220 216 217Q217 213 217 211Q217 208 217 206Q216 204 216 202Z" />
          <path id="colony-gate-thread" d="M221 215Q221 224 220 229Q218 234 215 240Q212 245 207 251Q202 256 195 261Q188 267 177 270Q167 274 155 276Q142 278 127 276Q112 275 94 269Q77 263 59 252Q40 241 22 222Q44 240 63 250Q82 261 99 266Q116 271 131 272Q146 273 158 271Q170 269 179 265Q188 261 195 257Q202 252 207 247Q212 242 214 237Q217 232 219 227Q220 223 221 219Z" />
        </defs>
        <circle cx="200" cy="200" r="200" fill="url(#colony-gate-sky)" />
        <g v-for="turn in 5" :key="turn" :transform="`rotate(${turn * 72} 200 200)`">
          <use href="#colony-gate-arm" class="arm" :class="{ 'arm--warm': turn % 2 }" /><use href="#colony-gate-thread" class="thread" />
        </g>
        <path v-for="([x, y, r]) in DOTS" :key="x" class="dot" :d="star(x, y, r)" />
      </svg>
    </span>
    <svg class="gate__frame" viewBox="0 0 352 352">
      <defs>
        <linearGradient id="colony-gate-frame" x1="0" y1="0" x2="0" y2="1"><stop offset="0" class="f0" /><stop offset="1" class="f1" /></linearGradient>
        <linearGradient id="colony-gate-lit"><stop offset="0" class="l0" /><stop offset="1" class="l1" /></linearGradient>
      </defs>
      <path class="wood" fill-rule="evenodd" d="M44 296V172C44 144 50 124 59 106C54 82 53 54 59 35C63 22 73 20 83 26C98 35 112 44 124 51A132 132 0 0 1 228 51C240 44 254 35 269 26C279 20 289 22 293 35C299 54 298 82 293 106C302 124 308 144 308 172V296ZM72 296V170A104 104 0 0 1 280 170V296Z" />
      <path class="ear" d="M74 88C68 68 68 52 71 43C73 38 78 38 82 41C91 46 99 51 106 57C92 65 82 75 74 88ZM278 88C284 68 284 52 281 43C279 38 274 38 270 41C261 46 253 51 246 57C260 65 270 75 278 88Z" />
      <path class="rim" d="M72 292V170A104 104 0 0 1 280 170V292" /><path class="rim rim--lit" d="M72 292V170A104 104 0 0 1 280 170V292" />
      <path class="shine" d="M57 214V172C57 156 60 141 66 127" />
      <rect class="wood" x="24" y="289" width="304" height="33" rx="15" /><path class="shine" d="M42 300H180M196 300H207" />
      <path class="paw" transform="translate(176 47) scale(1.02)" d="M0 2C5 2 9 7 9 11.5C9 15 6 16 3.4 15.2C1.4 14.6 -1.4 14.6 -3.4 15.2C-6 16 -9 15 -9 11.5C-9 7 -5 2 0 2ZM-12.4 2.4C-14.2 -1.6 -12.8 -4.4 -10.6 -4.8C-8.2 -5.2 -6.6 -2.6 -6.2 .2C-5.8 3 -7 5 -8.8 5.2C-10.4 5.4 -11.6 4.2 -12.4 2.4ZM12.4 2.4C14.2 -1.6 12.8 -4.4 10.6 -4.8C8.2 -5.2 6.6 -2.6 6.2 .2C5.8 3 7 5 8.8 5.2C10.4 5.4 11.6 4.2 12.4 2.4ZM-3.6 -9.4C-1.4 -9.4 0 -7.2 0 -4.6C0 -2 -1.4 0 -3.4 0C-5.6 0 -7 -2 -7 -4.8C-7 -7.4 -5.6 -9.4 -3.6 -9.4ZM3.6 -9.4C1.4 -9.4 0 -7.2 0 -4.6C0 -2 1.4 0 3.4 0C5.6 0 7 -2 7 -4.8C7 -7.4 5.6 -9.4 3.6 -9.4Z" />
      <path class="corner" :d="star(301, 27, 25)" /><path class="corner corner--small" :d="star(326, 60, 11)" />
    </svg>
  </span>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import type { GateNear } from './canvas/engine'

/**
 * The gate a familiar is dropped into (`ColonyCanvas.vue` places it, and judges what is in it). Its own chunk, read
 * once a familiar is pointed at. Every colour comes from the theme's own (`--nk-*`), so it goes with each of them:
 * by day the sky that shines in, by night the stars outside.
 */
const props = defineProps<{ near: GateNear }>()
const DOTS = [[338, 258, 11], [208, 310, 8], [63, 283, 9], [111, 167, 7], [156, 67, 12], [285, 115, 8], [220, 133, 5]] as const
/** A star of four points, its sides drawn in. */
function star(x: number, y: number, r: number) {
  const c = r * 0.16
  return `M${x} ${y - r}Q${x + c} ${y - c} ${x + r} ${y}Q${x + c} ${y + c} ${x} ${y + r}Q${x - c} ${y + c} ${x - r} ${y}Q${x - c} ${y - c} ${x} ${y - r}Z`
}
const sky = ref<SVGElement | null>(null)
// It turns faster the nearer a familiar comes: the turn that runs is sped up, as another duration would make it jump.
const TURNS: Record<GateNear, number> = { far: 1, near: 2.2, in: 4 }
watch(() => props.near, (near) => {
  for (const turn of sky.value?.getAnimations?.() ?? []) turn.playbackRate = TURNS[near]
}, { flush: 'post' })
</script>

<style scoped>
.gate {
  --line: color-mix(in srgb, var(--nk-ink) 66%, var(--nk-sky-a));
  --f0: var(--nk-surface-solid); --f1: color-mix(in srgb, var(--nk-sky-a) 78%, var(--nk-surface-solid));
  --rest: color-mix(in srgb, var(--nk-icon) 38%, var(--nk-sky-a)); --ear: color-mix(in srgb, var(--nk-pink) 52%, var(--nk-surface-solid)); --shine: var(--nk-star);
  --c0: var(--nk-star); --c1: color-mix(in srgb, var(--nk-sky-a) 50%, var(--nk-star)); --c2: color-mix(in srgb, var(--nk-lit-a) 48%, var(--nk-star)); --c3: color-mix(in srgb, var(--nk-lit-a) 74%, var(--nk-icon));
  --arm: var(--nk-star); --warm: color-mix(in srgb, var(--nk-pink) 60%, var(--nk-star)); --thread: var(--nk-star); --cut: var(--nk-surface-solid);
  position: absolute; inset: 0; display: block;
}
.gate__in { position: absolute; left: 20.2%; top: 18.5%; width: 59.6%; height: 65.5%; overflow: hidden; border-radius: 50% 50% 0 0 / 45.5% 45.5% 0 0; opacity: .86; transition: opacity var(--nk-t-base) var(--nk-ease); }
.is-near .gate__in { opacity: 1; }
.gate__sky { position: absolute; left: -20%; top: -4%; width: 140%; aspect-ratio: 1; animation: gate-turn 26s linear infinite; }
@keyframes gate-turn { to { transform: rotate(-360deg); } }
.gate__frame { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; }
.c0 { stop-color: var(--c0); } .c1 { stop-color: var(--c1); } .c2 { stop-color: var(--c2); } .c3 { stop-color: var(--c3); }
.f0 { stop-color: var(--f0); } .f1 { stop-color: var(--f1); } .l0 { stop-color: var(--nk-lit-a); } .l1 { stop-color: var(--nk-lit-b); }
.arm { fill: var(--arm); opacity: .42; } .arm--warm { fill: var(--warm); opacity: .5; } .thread { fill: var(--thread); opacity: .6; } .dot { fill: var(--nk-star); }
.wood { fill: url(#colony-gate-frame); stroke: var(--line); stroke-width: 5; stroke-linejoin: round; }
.ear { fill: var(--ear); } .paw { fill: var(--nk-pink); }
.rim { fill: none; stroke: var(--rest); stroke-width: 6; }
.rim--lit { stroke: url(#colony-gate-lit); stroke-width: 8; opacity: 0; transition: opacity var(--nk-t-base) var(--nk-ease); }
.shine { fill: none; stroke: var(--shine); stroke-width: 6; stroke-linecap: round; opacity: .9; }
/* The star of what is lit: it comes with the light. */
.corner {
  fill: var(--nk-lit-b); stroke: var(--cut); stroke-width: 5; paint-order: stroke; opacity: 0; transform: scale(.2) rotate(-40deg); transform-box: fill-box; transform-origin: center;
  transition: opacity var(--nk-t-base) var(--nk-ease), transform var(--nk-t-slow) var(--nk-ease);
}
.corner--small { transition-delay: calc(var(--nk-t-fast) * .6); }
.is-lit .rim--lit { opacity: 1; }
.is-lit .corner { opacity: 1; transform: none; }
@media (prefers-reduced-motion: reduce) {
  .gate__sky { animation: none; }
  .gate__in, .rim--lit, .corner { transition: none; }
}
</style>
<style>
/* Nobody in the hand, no gate shown: nothing turns behind it. */
.cc-gate:not(.on) .gate__sky { animation-play-state: paused; }
/* By night the frame is of the dark room and the sky is the one outside; only what is lit is of the light's colour. */
[data-theme="dark"] .gate {
  --line: color-mix(in srgb, var(--nk-sky-a) 55%, black);
  --f0: color-mix(in srgb, var(--nk-icon) 40%, var(--nk-sky-b)); --f1: color-mix(in srgb, var(--nk-icon) 13%, var(--nk-sky-b));
  --rest: color-mix(in srgb, var(--nk-icon) 70%, var(--nk-sky-b)); --ear: color-mix(in srgb, var(--nk-pink) 66%, var(--nk-sky-b)); --shine: color-mix(in srgb, var(--nk-icon) 45%, transparent);
  --c0: color-mix(in srgb, var(--nk-star) 34%, white); --c1: color-mix(in srgb, var(--nk-icon) 62%, var(--nk-pink)); --c2: color-mix(in srgb, var(--nk-icon) 30%, var(--nk-sky-b)); --c3: color-mix(in srgb, var(--nk-sky-a) 82%, black);
  --arm: color-mix(in srgb, var(--nk-icon) 88%, var(--nk-sky-b)); --warm: var(--nk-pink); --thread: color-mix(in srgb, var(--nk-star) 60%, white); --cut: var(--nk-sky-a);
}
[data-theme="dark"] .gate .corner { fill: var(--nk-star); }
[data-theme="dark"] .gate .rim--lit { filter: drop-shadow(var(--nk-lit-glow)); }
</style>
