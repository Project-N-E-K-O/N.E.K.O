<template>
  <div ref="holder" class="titlebar-power" :class="[`is-${phase}`, { 'is-warn': !!warning }]">
    <div class="titlebar-power__lead">
      <!-- The brand's star is the switch: a shooting star while it is on, gone out and back at the start while off. -->
      <button
        type="button"
        role="switch"
        class="spark"
        :class="{ 'is-lit-now': lit }"
        :aria-checked="!!switches?.enabled"
        :aria-label="t('power.home.power')"
        :aria-describedby="note ? 'titlebar-power-note' : undefined"
        :aria-busy="switching"
        :disabled="!switches"
        :title="hint"
        data-testid="power-switch"
        :aria-haspopup="phase === 'on' ? 'dialog' : undefined"
        @click="press"
        @animationend="lit = false"
      ><span class="rail"><span class="rail__dots" /><span class="rail__tail" /><svg class="star" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 0C12.7 6.9 17.1 11.3 24 12C17.1 12.7 12.7 17.1 12 24C11.3 17.1 6.9 12.7 0 12C6.9 11.3 11.3 6.9 12 0Z" /></svg></span><slot /></button>
    </div>
    <!-- What there is to say of it, in the empty stretch of the titlebar, in line with the page under it. -->
    <div class="titlebar-power__room">
      <MotionTransition mode="out-in">
        <span v-if="note" id="titlebar-power-note" class="titlebar-power__note" :data-testid="noteIs">{{ note }}</span>
      </MotionTransition>
    </div>
    <!-- Switched off from a card that says what that stops, not by the press alone. -->
    <MotionTransition preset="quiet" mode="out-in">
      <PowerCard v-if="asking" class="titlebar-power__card" from="left" :warning="flipError" :busy="switching" @sleep="sleep" @close="close" />
    </MotionTransition>
  </div>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getSwitches, setPower } from '@/api/console'
import type { Switches } from '@/api/console'
import MotionTransition from '@/motion/MotionTransition.vue'
import { usePopCard } from '@/composables/usePopCard'
import { announcePowerFlipped, flipPower, powerEnabled, powerWarning } from '@/composables/usePowerState'
import { describeConsoleError } from '@/components/power/powerFormat'

const PowerCard = defineAsyncComponent(() => import('./PowerCard.vue'))

const { t, te } = useI18n()
const switches = ref<Switches | null>(null)
const switching = ref(false)
const error = ref('')
// Why the switch did not take: said until it is pressed again, whatever is read meanwhile.
const flipError = ref('')
// How often the switch is read again, in milliseconds: it changes elsewhere too (a character
// switch on the main page puts it off), and one that could not be read comes to be usable.
const READ_MS = 5000
let timer: ReturnType<typeof setInterval> | null = null

/** Why it is on and cannot be used yet, as the service says it; '' when there is nothing to say. */
const reason = computed(() => {
  const now = switches.value
  if (!now?.enabled || now.gate?.ready !== false) return ''
  return (now.gate.reasons ?? [])[0] ?? ''
})
const warning = computed(() => flipError.value || error.value || (reason.value ? t('power.home.notReady', { reason: reason.value }) : ''))
watch(warning, (words) => { powerWarning.value = words }, { immediate: true })
const off = computed(() => switches.value?.enabled === false)
/** Beside the switch: what is wrong with it, or else what its being off comes to. */
const note = computed(() => warning.value || (off.value ? t('power.home.off') : ''))
const noteIs = computed(() => (flipError.value || error.value ? 'power-error' : warning.value ? 'power-reason' : 'power-off'))
/** The whole of it on hover: in a narrow window the titlebar has no room for it. */
const hint = computed(() => note.value || (switches.value ? t('power.home.on') : ''))
const phase = computed(() => (!switches.value ? (error.value ? 'unread' : 'off') : switches.value.enabled ? 'on' : 'off'))
// Just lit by the user: the star does once what a star does in this theme.
const lit = ref(false)

// Counts the reads of the switch: an answer is not shown over one that was asked for after it.
// One that is only slow is shown all the same: left out because a later read was sent meanwhile,
// a service that takes longer than the time between reads would never be shown at all.
let asked = 0
let shown = 0

async function load() {
  const mine = ++asked
  try {
    const answer = (await getSwitches()).switches ?? null
    if (mine < shown) return
    shown = mine
    switches.value = answer
    error.value = switches.value ? '' : t('power.errors.agent_unreachable')
  } catch (failure) {
    if (mine < shown) return
    shown = mine
    error.value = describeConsoleError(failure, t, te)
  }
  powerEnabled.value = switches.value ? switches.value.enabled : null
}

// The one on its way: pressed again meanwhile, it is not sent twice. (Nothing is disabled for that, or the keyboard
// would lose its place on what was pressed.)
let flipping: Promise<string> | null = null
/** Resolves to why it did not take, or ''. */
function flip(enabled: boolean): Promise<string> {
  if (flipping) return flipping
  // `release` is only called after the first await in `send`, so `task` is assigned by then.
  const task = send(enabled, () => { if (flipping === task) flipping = null })
  flipping = task
  return task
}
async function send(enabled: boolean, release: () => void) {
  switching.value = true
  flipError.value = ''
  let failed = ''
  try {
    try {
      await setPower(enabled)
    } catch (failure) {
      failed = describeConsoleError(failure, t, te)
    }
    // What is shown is where the service stands now, whether the switch took or not.
    await load()
  } finally {
    // Free the one on its way before the failure is said: whoever sees it can press again at once, and is not turned away.
    release()
    switching.value = false
  }
  flipError.value = failed
  lit.value = enabled && !!switches.value?.enabled
  if (switches.value) announcePowerFlipped(switches.value.enabled)
  return failed
}

// On at a press, off only from the card.
const { holder, open: asking, close } = usePopCard()
function press() {
  if (switches.value?.enabled) asking.value = !asking.value
  else void flip(true)
}
async function sleep() {
  if (!await flip(false)) close(true)
}
// Switched off elsewhere meanwhile: there is nothing to ask any more.
watch(off, (now) => { if (now) asking.value = false })

onMounted(() => {
  flipPower.value = flip
  void load()
  timer = setInterval(() => {
    // Not while the window is hidden: it is read again the next time round once it shows.
    if (!switching.value && !document.hidden) void load()
  }, READ_MS)
})
onBeforeUnmount(() => {
  flipPower.value = null
  powerWarning.value = ''
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
/* The titlebar moves the window: only the brand and its card do not. */
.titlebar-power { flex: 1 1 auto; position: relative; display: flex; align-items: center; min-width: min-content; }
.titlebar-power__lead { flex: none; box-sizing: border-box; width: var(--side, auto); padding-left: var(--lead-pad, 16px); overflow: clip; overflow-clip-margin: 8px; transition: width var(--nk-t-base) var(--nk-ease), padding var(--nk-t-base) var(--nk-ease); }
.titlebar-power__card { position: absolute; z-index: 1; top: 2px; left: calc(var(--side) + 14px); max-width: calc(100vw - var(--side) - 28px); }

.spark { display: flex; align-items: center; gap: 8px; height: 36px; padding: 0; border: 0; background: none; color: inherit; cursor: pointer; -webkit-app-region: no-drag; }
.spark:disabled { cursor: not-allowed; }
.spark[aria-busy="true"] { cursor: progress; }
.spark:focus-visible { outline: none; }
/* A slim tube of glass, with the star that goes along it taller than it is. */
.rail { --x: 0px; flex: none; position: relative; width: 50px; height: 20px; border-radius: var(--nk-r-pill); background: var(--nk-surface-2); box-shadow: inset 0 0 0 1px var(--nk-line-strong); transition: box-shadow var(--nk-t-base); }
.is-on .rail { --x: 24px; }
.is-unread .rail { --x: 12px; }
.is-on:not(.is-warn) .rail { background: linear-gradient(90deg, transparent, var(--nk-tonal-active-bg)), var(--nk-surface-2); }
.star { position: absolute; top: -3px; left: var(--x); width: 26px; height: 26px; overflow: visible; transition: left var(--nk-t-knob) var(--nk-ease-lit), scale var(--nk-t-base) var(--nk-ease); }
.star path { fill: transparent; stroke: currentColor; stroke-width: 1.7; stroke-linejoin: round; transition: fill var(--nk-t-lit), stroke var(--nk-t-lit); }
.is-on:not(.is-warn) .star { filter: drop-shadow(0 0 3px var(--nk-star-rim)); }
.is-on:not(.is-warn) .star path { fill: var(--nk-star); stroke: var(--nk-star-rim); }
.is-warn .star path { stroke: var(--nk-warn); }
.is-lit-now .star { animation: var(--nk-star-fx, nk-twinkle) var(--nk-t-glow) var(--nk-ease); }
/* The way it has not gone: dots, left out where the star is. */
.rail__dots { position: absolute; inset: 7px 5px; background: radial-gradient(circle, currentColor 1.2px, transparent 1.7px) 50% 0 / 6px 6px; opacity: .5; mask: linear-gradient(90deg, #000 calc(var(--x) - 7px), transparent 0 calc(var(--x) + 18px), #000 0); transition: opacity var(--nk-t-base); }
/* And the way it has: its light behind it. */
.rail__tail { position: absolute; top: 4.5px; left: 4px; width: 34px; height: 11px; background: linear-gradient(90deg, transparent, var(--nk-lit-a) 45%, var(--nk-lit-b)); clip-path: polygon(0 46%, 100% 0, 100% 100%, 0 54%); mask: radial-gradient(circle 7px at 33px 50%, transparent 96%, #000); transform: scaleX(0); transform-origin: 0 50%; opacity: 0; transition: transform var(--nk-t-knob) var(--nk-ease-lit), opacity var(--nk-t-base); }
.is-on:not(.is-warn) .rail__dots { opacity: 0; }
.is-on:not(.is-warn) .rail__tail { transform: none; opacity: 1; }
/* About to be pressed: the tube is lit all round, the star larger and a little on its way. */
.spark:not(:disabled):is(:hover, :focus-visible) .rail { box-shadow: inset 0 0 0 1.5px var(--nk-primary), 0 0 0 4px var(--nk-primary-soft); }
.spark:not(:disabled):is(:hover, :focus-visible) .star { scale: 1.14; }
.spark:not(:disabled):active .star { scale: 1; }
.is-off .spark:not(:disabled):is(:hover, :focus-visible) .rail { --x: 4px; }
.is-on .spark:not(:disabled):is(:hover, :focus-visible) .rail { --x: 20px; }
.spark:focus-visible .rail { outline: 2px solid var(--nk-primary-ink-base); outline-offset: 4px; }

/* One line high: what does not fit goes to a second one, out of sight, all of it. */
.titlebar-power__room { flex: 1 1 0; width: 0; height: 20px; overflow: hidden; display: flex; flex-wrap: wrap; padding: 0 12px 0 var(--line, 24px); }
.titlebar-power__room::before { content: ""; height: 100%; }
.titlebar-power__note { font: var(--nk-type-hint); line-height: 20px; letter-spacing: var(--nk-type-hint-track); color: var(--nk-ink-2); white-space: nowrap; }
/* A warning may be cut short instead (all of it is on the star, on hover). */
.is-warn .titlebar-power__note { box-sizing: border-box; min-width: 11em; max-width: 100%; overflow: hidden; text-overflow: ellipsis; color: var(--nk-warn); }

@media (prefers-reduced-motion: reduce) { .titlebar-power__lead, .rail, .rail__dots, .rail__tail, .star, .star path { transition: none; animation: none; } }
</style>
