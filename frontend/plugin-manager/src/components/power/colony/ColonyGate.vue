<template>
  <!-- A round gate with a cat's ears. Unlit until a familiar comes; the nearer, the brighter and the livelier; what goes through makes it gulp. -->
  <span ref="gate" class="gate" :class="{ 'is-near': near !== 'far', 'is-lit': near === 'in', 'is-giving': giving }" :style="{ '--glow': glow }">
    <i class="gate__halo" /><i ref="ripple" class="gate__ripple" />
    <span class="gate__in">
      <!-- The same whirl twice, the inner one smaller and quicker: it looks deep. -->
      <img ref="whirl" class="gate__whirl" :src="art.swirl" alt="" :draggable="false">
      <img ref="core" class="gate__whirl gate__whirl--core" :src="art.swirl" alt="" :draggable="false">
      <i class="gate__pull" /><i class="gate__pull gate__pull--2" />
      <i class="gate__shade" />
      <i ref="flash" class="gate__flash" />
    </span>
    <img class="gate__frame gate__frame--rest" :src="art.frame" alt="" :draggable="false">
    <img class="gate__frame gate__frame--lit" :src="art.frame" alt="" :draggable="false">
    <i class="gate__rim" /><i class="gate__runner" />
    <!-- Stars drawn in from around it. -->
    <span class="gate__motes"><i v-for="([turn, far, wait, size]) in MOTES" :key="turn" :style="{ '--turn': `${turn}deg`, '--far': far, '--wait': `${wait}s`, '--size': `${size}px` }" /></span>
    <!-- And thrown out where one goes through. -->
    <span ref="sparks" class="gate__sparks"><i v-for="turn in 9" :key="turn" :style="{ '--size': `${turn % 3 ? 9 : 14}px` }" /></span>
    <!-- One after another: the two on the frame, the small one at the corner; the large one once it is in. -->
    <svg class="gate__stars" viewBox="0 0 100 100"><path :d="star(18.8, 28, 5.2)" /><path :d="star(81.2, 28, 5.2)" /><path class="is-corner" :d="star(96, 17, 4)" /><path class="is-corner is-last" :d="star(87, 5, 9.5)" /></svg>
  </span>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useDarkMode } from '@/composables/useDarkMode'
import type { GateNear } from './canvas/engine'

/**
 * The gate a familiar is dropped into (`ColonyCanvas.vue` places it, and judges what is in it). Its own chunk, read once
 * a familiar is pointed at. The two pictures of each theme are in `assets/colony/`; all that moves or shines is drawn
 * here, in the theme's own colours, with nothing but `transform` and `opacity`.
 */
const props = defineProps<{
  near: GateNear
  /** By how much of its light a familiar that comes nearer is met (0 to 1). */
  glow: number
  /** One comes out of it again: the stars are blown out, not drawn in. */
  giving: boolean
  /** Counts who went through its mouth, in or out: it gulps each time. */
  gulps: number
}>()

const files = import.meta.glob<string>('@/assets/colony/gate-*.webp', { eager: true, query: '?url&no-inline', import: 'default' })
const byName = new Map(Object.entries(files).map(([path, url]) => [path.slice(path.lastIndexOf('/') + 1, -'.webp'.length), url]))
const { palette } = useDarkMode()
const art = computed(() => {
  const of = (part: string) => byName.get(`gate-${part}-${palette.value}`) ?? byName.get(`gate-${part}-xinghui`)!
  return { frame: of('frame'), swirl: of('swirl') }
})

/** Where each star comes from (degrees), from how far (in radii of the gate), when, and how large. Those from below start on the gate: under it stands what it is for. */
const MOTES = [[8, 1.2, 0, 15], [52, 0.96, -1.1, 11], [97, 0.94, -0.5, 9], [138, 1.32, -1.7, 16], [181, 1.2, -0.9, 10], [226, 1.36, -0.2, 14], [268, 1.18, -1.4, 9], [311, 1.3, -0.7, 12]] as const
/** A star of four points, its sides drawn in. */
function star(x: number, y: number, r: number) {
  const c = r * 0.16
  return `M${x} ${y - r}Q${x + c} ${y - c} ${x + r} ${y}Q${x + c} ${y + c} ${x} ${y + r}Q${x - c} ${y + c} ${x - r} ${y}Q${x - c} ${y - c} ${x} ${y - r}Z`
}

const gate = ref<HTMLElement | null>(null)
const whirl = ref<HTMLElement | null>(null)
const core = ref<HTMLElement | null>(null)
const flash = ref<HTMLElement | null>(null)
const ripple = ref<HTMLElement | null>(null)
const sparks = ref<HTMLElement | null>(null)
// It turns faster the nearer one comes: the turn that runs is sped up, as another duration would make it jump.
const TURNS: Record<GateNear, number> = { far: 1, near: 3, in: 6 }
watch(() => props.near, (near) => {
  for (const el of [whirl.value, core.value]) for (const turn of el?.getAnimations?.() ?? []) turn.playbackRate = TURNS[near]
}, { flush: 'post' })

watch(() => props.gulps, () => {
  if (!gate.value?.animate || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return
  const [soft, fade] = ['cubic-bezier(.2, .7, .3, 1)', 'ease-in']
  gate.value.animate(
    [{ transform: 'none' }, { transform: 'scale(1.1, .91)', offset: 0.22 }, { transform: 'scale(.95, 1.08)', offset: 0.5 }, { transform: 'scale(1.02, .985)', offset: 0.76 }, { transform: 'none' }],
    { duration: 600, easing: 'ease-out' },
  )
  flash.value?.animate([{ transform: 'scale(.15)', opacity: 0, easing: soft }, { transform: 'scale(.95)', opacity: 1, offset: 0.34, easing: 'ease-in-out' }, { transform: 'scale(1.3)', opacity: 0 }], 640)
  ripple.value?.animate([{ transform: 'scale(.9)', opacity: 0, easing: soft }, { transform: 'scale(1.12)', opacity: 0.6, offset: 0.3, easing: 'ease-out' }, { transform: 'scale(1.4)', opacity: 0 }], 900)
  ;[...(sparks.value?.children ?? [])].forEach((spark, i) => {
    // Never twice the same way: a little off, by how many went before. Downwards not so far: under the gate stands what it is for.
    const turn = (i * 40 + props.gulps * 17) % 360, down = turn > 25 && turn < 155
    const at = (radii: number, more: number, size: number) => `rotate(${turn + more}deg) translateX(calc(var(--gate) * ${(down ? Math.min(radii, 0.94) : radii) / 2})) scale(${size})`
    spark.animate(
      [{ transform: at(0.6, 0, 0.3), opacity: 0, easing: soft }, { transform: at(1.16, 14, 1.15), opacity: 1, offset: 0.36, easing: fade }, { transform: at(1.3 + ((i * 7) % 4) * 0.07, 26, 0.15), opacity: 0 }],
      { duration: 820 + (i % 3) * 110 },
    )
  })
}, { flush: 'post' })
</script>

<style scoped>
.gate {
  --gate: var(--cc-door, 176px);
  --light: var(--nk-lit-a); --light-2: var(--nk-lit-b); --mote: var(--nk-lit-a); --burst: var(--nk-star); --quick: var(--nk-t-fast);
  /* Unlit by day: a little pale, as glass with no sun on it, and lifted off the light ground by a cool edge and a shadow. */
  --shade: color-mix(in srgb, var(--nk-ink) 30%, var(--nk-sky-a)); --shade-a: .24; --halo: .42;
  --rest: saturate(.62) brightness(.98) drop-shadow(0 0 1.5px color-mix(in srgb, var(--nk-icon) 70%, transparent)) drop-shadow(0 5px 7px color-mix(in srgb, var(--nk-ink) 24%, transparent));
  position: absolute; inset: 0; display: block;
}
.gate > *, .gate__in > *, .gate__motes > *, .gate__sparks > * { position: absolute; display: block; }
.gate__frame { inset: 0; width: 100%; height: 100%; }
.gate__frame--rest { filter: var(--rest); }
/* All that lights up does so with `--glow`; the short transition only joins its steps. */
.gate__frame--lit { opacity: var(--glow); transition: opacity var(--quick) linear; }

/* The mouth, a little wider than the frame lets see. */
.gate__in { left: 15%; top: 15%; width: 70%; height: 70%; overflow: hidden; border-radius: 50%; filter: saturate(calc(1 + .4 * var(--glow))); transition: filter var(--quick) linear; }
.gate__whirl { left: -21.43%; top: -21.43%; width: 142.86%; height: 142.86%; max-width: none; animation: gate-turn 44s linear infinite; }
.gate__whirl--core { scale: .66; opacity: calc(.95 * var(--glow)); animation-duration: 25s; -webkit-mask: radial-gradient(circle, #000 22%, transparent 35%); mask: radial-gradient(circle, #000 22%, transparent 35%); transition: opacity var(--quick) linear; }
@keyframes gate-turn { to { transform: rotate(360deg); } }
.gate__shade { inset: 0; background: var(--shade); opacity: calc(var(--shade-a) * (1 - var(--glow))); transition: opacity var(--quick) linear; }
.gate__flash { inset: 0; border-radius: 50%; background: radial-gradient(circle, white 8%, color-mix(in srgb, var(--burst) 80%, transparent) 34%, transparent 70%); opacity: 0; }

/* Rings that close in on the middle. */
.gate__pull { inset: 0; border-radius: 50%; background: radial-gradient(closest-side, transparent 52%, color-mix(in srgb, white 62%, var(--light)) 80%, transparent); opacity: 0; }
.is-near .gate__pull { animation: gate-pull 2.6s cubic-bezier(.5, 0, .9, .6) infinite; }
.is-near .gate__pull--2 { animation-delay: -1.3s; }
.is-lit .gate__pull { animation-duration: 1.5s; }
.is-lit .gate__pull--2 { animation-delay: -.75s; }
.is-giving .gate__pull { animation-direction: reverse; }
@keyframes gate-pull { 0% { transform: scale(1); opacity: 0; } 40% { opacity: .42; } 100% { transform: scale(.05); opacity: 0; } }

/* What is lit: the rim of the mouth, and a gleam that runs along it. */
.gate__rim, .gate__runner {
  left: 15.8%; top: 15.8%; width: 68.4%; height: 68.4%; border-radius: 50%; opacity: 0; transition: opacity var(--quick) var(--nk-ease);
  -webkit-mask: radial-gradient(closest-side, transparent calc(100% - 5px), #000 calc(100% - 4.2px)); mask: radial-gradient(closest-side, transparent calc(100% - 5px), #000 calc(100% - 4.2px));
}
.gate__rim { background: linear-gradient(100deg, var(--light), var(--light-2)); }
.gate__runner { background: conic-gradient(transparent 0 52%, color-mix(in srgb, white 80%, var(--light)) 78%, white 82%, transparent 86%); }
.is-near .gate__rim { opacity: .3; }
.is-lit .gate__rim { opacity: 1; }
/* Twice around, and then the rim stands still: lit, not blinking. */
.is-lit .gate__runner { animation: gate-run 2.8s cubic-bezier(.3, .2, .5, 1) both; }
@keyframes gate-run { 0%, 78% { opacity: 1; } 100% { transform: rotate(720deg); opacity: 0; } }
.gate__halo { inset: -5%; border-radius: 50%; background: radial-gradient(closest-side, color-mix(in srgb, var(--light) 60%, transparent) 72%, transparent); opacity: calc(var(--halo) * .4 * var(--glow)); transition: opacity var(--quick) linear; }
.is-lit .gate__halo { opacity: var(--halo); animation: gate-breathe 1.1s ease-in-out 2; }
@keyframes gate-breathe { 50% { transform: scale(1.06); } }
.gate__ripple { inset: 0; border-radius: 50%; background: radial-gradient(closest-side, transparent 80%, color-mix(in srgb, var(--light) 85%, white) 93%, transparent); opacity: 0; }

.gate__motes, .gate__sparks { left: 50%; top: 50%; width: 0; height: 0; }
.gate__motes { opacity: var(--glow); transition: opacity var(--quick) linear; }
.gate__motes > i, .gate__sparks > i {
  left: calc(var(--size) / -2); top: calc(var(--size) / -2); width: var(--size); height: var(--size); opacity: 0;
  background: var(--mote); clip-path: polygon(50% 0, 61% 39%, 100% 50%, 61% 61%, 50% 100%, 39% 61%, 0 50%, 39% 39%);
}
.gate__motes > i:nth-child(3n) { background: var(--light-2); }
.is-near .gate__motes > i { animation: gate-mote 2.8s cubic-bezier(.45, 0, .8, .7) var(--wait) infinite; }
.is-lit .gate__motes > i { animation-duration: 1.9s; }
.is-giving .gate__motes > i { animation-direction: reverse; }
@keyframes gate-mote {
  0% { transform: rotate(var(--turn)) translateX(calc(var(--gate) * var(--far) / 2)) scale(.2); opacity: 0; }
  32% { transform: rotate(calc(var(--turn) + 34deg)) translateX(calc(var(--gate) * var(--far) * .43)) scale(1); opacity: 1; }
  78% { opacity: 1; }
  100% { transform: rotate(calc(var(--turn) + 210deg)) translateX(calc(var(--gate) * .03)) scale(.25); opacity: 0; }
}

/* The stars: each pops up a moment after the one before. */
.gate__stars { inset: 0; width: 100%; height: 100%; overflow: visible; }
.gate__stars > path {
  fill: var(--mote); opacity: 0; transform: scale(.1) rotate(-50deg); transform-box: fill-box; transform-origin: center;
  transition: opacity var(--quick) var(--nk-ease), transform 360ms cubic-bezier(.3, 1.9, .5, 1);
}
.is-near .gate__stars > path:not(.is-last), .is-lit .gate__stars > path { opacity: 1; transform: none; }
.is-near .gate__stars > :nth-child(2) { transition-delay: 130ms; }
.is-near .gate__stars > :nth-child(3) { transition-delay: 260ms; }
.gate__stars > .is-corner { fill: var(--light-2); stroke: var(--nk-surface-solid); stroke-width: 1.4; paint-order: stroke; }

@media (prefers-reduced-motion: reduce) {
  .gate, .gate * { animation: none !important; transition: none !important; }
  .gate__motes, .gate__pull, .gate__runner { display: none; }
}
</style>
<style>
/* Nobody in the hand, no gate shown: nothing moves in it. */
.cc-gate:not(.on) .gate * { animation-play-state: paused; }
/* By night the room is dark: unlit, the gate is too. */
[data-theme="dark"] .gate { --light: var(--nk-lit-a); --mote: var(--nk-star); --shade: var(--nk-sky-a); --shade-a: .56; --rest: brightness(.56) saturate(.6); --halo: .66; }
/* Ink on ink: unlit, the frame keeps a little more light, or its ears are lost in the ground. */
[data-theme="dark"][data-nk-palette="blackgold"] .gate { --shade-a: .5; --rest: brightness(.8) saturate(.55) drop-shadow(0 0 1.5px color-mix(in srgb, var(--nk-icon) 42%, transparent)); }
[data-theme="dark"] .gate__stars > .is-corner { fill: var(--nk-star); stroke: var(--nk-sky-a); }
</style>
