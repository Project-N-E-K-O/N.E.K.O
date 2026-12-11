<template>
  <div class="titlebar-power" :class="{ 'titlebar-power--on': switches?.enabled, 'titlebar-power--warn': !!warning }">
    <!-- All of the pill is the switch. The brand beside it is its name: it only says where it stands.
         A switch of its own: the library's switch and its paw masks are not loaded with the first page. -->
    <button
      ref="pill"
      type="button"
      role="switch"
      class="pill"
      :aria-checked="!!switches?.enabled"
      :aria-label="t('power.home.power')"
      :aria-describedby="note ? 'titlebar-power-note' : undefined"
      :aria-busy="switching"
      :disabled="!switches"
      :title="hint"
      data-testid="power-switch"
      @click="flip(!switches?.enabled)"
    >
      <span class="pill__word" :data-other="other"><span data-testid="power-state">{{ word }}</span></span>
      <span ref="toggle" class="toggle" :class="{ 'is-checked': !!switches?.enabled }"><span class="toggle__knob" /></span>
    </button>
    <!-- What there is to say of it, in the empty stretch of the titlebar; nothing while it is on and well. -->
    <div ref="stretch" class="titlebar-power__stretch">
      <MotionTransition mode="out-in">
        <div v-if="note" ref="line" class="titlebar-power__line" :class="{ 'titlebar-power__line--out': !fits }">
          <span id="titlebar-power-note" class="titlebar-power__note" :data-testid="noteIs">{{ note }}</span>
          <el-button v-if="off" type="primary" plain class="titlebar-power__on" data-testid="power-turn-on" @click="turnOn">{{ t('console.powerTurnOn') }}</el-button>
        </div>
      </MotionTransition>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getSwitches, setPower } from '@/api/console'
import type { Switches } from '@/api/console'
import MotionTransition from '@/motion/MotionTransition.vue'
import { nkFlash } from '@/motion/nkFlash'
import { announcePowerFlipped, powerEnabled } from '@/composables/usePowerState'
import { describeConsoleError } from '@/components/power/powerFormat'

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
const off = computed(() => switches.value?.enabled === false)
/** Beside the switch: what is wrong with it, or else what its being off comes to. */
const note = computed(() => warning.value || (off.value ? t('power.home.off') : ''))
const noteIs = computed(() => (flipError.value || error.value ? 'power-error' : warning.value ? 'power-reason' : 'power-off'))
/** The whole of it on hover: in a narrow window the titlebar has no room for it. */
const hint = computed(() => note.value || (switches.value ? t('power.home.on') : ''))
/** Where it stood when last read, as the switch shows it too, though a read since then failed; never read yet, that. */
const word = computed(() => (switches.value ? t(off.value ? 'console.powerOff' : 'console.powerOn') : error.value ? t('console.powerUnread') : ''))
// The pill is as wide as the longer of its two words: the switch does not move from under the pointer that flips it.
const other = computed(() => t(off.value ? 'console.powerOn' : 'console.powerOff'))

const pill = ref<HTMLElement | null>(null)
const toggle = ref<HTMLElement | null>(null)
const stretch = ref<HTMLElement | null>(null)
const line = ref<HTMLElement | null>(null)
// The line is shown only where there is room for it: not cut off, and no button in it that cannot be seen.
const fits = ref(true)
const sizes = new ResizeObserver(() => { fits.value = !line.value || line.value.offsetWidth <= stretch.value!.clientWidth })
watch(line, (now, before) => {
  if (before) sizes.unobserve(before)
  if (now) sizes.observe(now)
}, { flush: 'post' })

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

async function flip(enabled: boolean) {
  // Pressed again meanwhile: not sent twice. Not disabled for that, or the keyboard would lose its place on it.
  if (switching.value) return
  switching.value = true
  flipError.value = ''
  try {
    await setPower(enabled)
  } catch (failure) {
    flipError.value = describeConsoleError(failure, t, te)
  }
  // What is shown is where the service stands now, whether the switch took or not.
  await load()
  switching.value = false
  if (enabled && switches.value?.enabled) nkFlash(toggle.value)
  if (switches.value) announcePowerFlipped(switches.value.enabled)
}

/** From the button that goes away once it is on: the keyboard's place goes to the switch instead of being lost. */
async function turnOn(event: MouseEvent) {
  const from = event.currentTarget as Element
  await flip(true)
  await nextTick()
  if (!off.value && [from, document.body].includes(document.activeElement!)) pill.value?.focus()
}

onMounted(() => {
  sizes.observe(stretch.value!)
  void load()
  timer = setInterval(() => {
    // Not while the window is hidden: it is read again the next time round once it shows.
    if (!switching.value && !document.hidden) void load()
  }, READ_MS)
})
onBeforeUnmount(() => {
  sizes.disconnect()
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
/* The titlebar moves the window: only what is pressed here does not. */
.titlebar-power { flex: 1 1 auto; display: flex; align-items: center; gap: 14px; min-width: min-content; padding-left: 16px; }
.pill, .titlebar-power__on { -webkit-app-region: no-drag; }
/* On the paper's colour, as it lies half on the sidebar's glass and half on the pages'. */
.pill { flex: none; position: relative; display: flex; align-items: center; gap: 10px; height: 36px; padding: 0 3px 0 16px; border: 0; border-radius: var(--nk-r-pill); background: linear-gradient(var(--nk-groove), var(--nk-groove)), var(--nk-surface-solid); color: var(--nk-ink); cursor: pointer; transition: box-shadow var(--nk-t-base), filter var(--nk-t-base), transform var(--nk-t-fast) var(--nk-ease); }
.titlebar-power--on .pill { background: linear-gradient(var(--nk-primary-soft), var(--nk-primary-soft)), var(--nk-surface-solid); color: var(--nk-primary-ink-base); }
.pill:not(:disabled):hover { filter: var(--nk-hover); box-shadow: var(--nk-hover-ring); }
.pill:not(:disabled):active { transform: scale(var(--nk-press-sm)); }
.pill:disabled { cursor: not-allowed; }
.pill[aria-busy="true"] { cursor: progress; }
.pill:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: 2px; }
.pill__word { display: grid; justify-items: center; font: 500 var(--nk-fs-sm) / 1.4 var(--nk-font); letter-spacing: var(--nk-type-row-track); white-space: nowrap; }
.pill__word::after { content: attr(data-other); height: 0; overflow: hidden; visibility: hidden; }
.toggle { flex: none; position: relative; width: 64px; height: 30px; border-radius: var(--nk-r-pill); border: var(--nk-stroke) solid var(--nk-edge); --nk-wash: 0; background: var(--nk-lit) 0 0 / calc(var(--nk-wash) * 100%) 100% no-repeat border-box, var(--nk-groove); transition: --nk-wash var(--nk-t-lit) var(--nk-ease-lit), border-color var(--nk-t-base), box-shadow var(--nk-t-base); }
.toggle.is-checked { --nk-wash: 1; border-color: transparent; box-shadow: var(--nk-lit-glow); }
.pill:disabled .toggle { opacity: .55; }
.toggle__knob { position: absolute; top: 2px; left: 2px; width: 30px; height: 23px; border-radius: 12px; background: var(--nk-knob); box-shadow: var(--nk-shadow-1); transition: transform var(--nk-t-knob) var(--nk-ease-lit), background-color var(--nk-t-base); }
.is-checked .toggle__knob { transform: translateX(27px); background: var(--nk-knob-on); }
.toggle__knob::after { content: ""; position: absolute; inset: 0; background: var(--nk-pink); opacity: 0; mask: var(--nk-paw-mask) center / 15px 15px no-repeat; transition: opacity var(--nk-t-lit); }
.is-checked .toggle__knob::after { opacity: 1; }
/* Not read, not ready or not taken: a dot says so where the words do not fit. */
.titlebar-power--warn .pill::after { content: ""; position: absolute; top: 0; right: 2px; width: 8px; height: 8px; border-radius: 50%; background: var(--nk-warn); box-shadow: 0 0 0 2px var(--nk-surface-solid); }

.titlebar-power__stretch { flex: 1 1 0; width: 0; min-width: 0; overflow: clip; overflow-clip-margin: 6px; }
.titlebar-power__line { display: flex; align-items: center; gap: 12px; width: max-content; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); color: var(--nk-ink-2); white-space: nowrap; }
.titlebar-power__line--out { visibility: hidden; }
.titlebar-power__line--out .titlebar-power__on { -webkit-app-region: initial; }
/* A warning may be cut short (all of it is on the pill, on hover). */
.titlebar-power--warn .titlebar-power__line { max-width: 100%; min-width: 11em; color: var(--nk-warn); }
.titlebar-power__note { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.titlebar-power__on { height: 30px; padding: 0 14px; font-size: var(--nk-fs-sm); }

/* The narrowest windows: the switch alone, whole. */
@media (max-width: 520px) { .titlebar-power { gap: 0; padding-left: 8px; } .pill { padding-left: 3px; } .pill__word { display: none; } }
@media (prefers-reduced-motion: reduce) { .pill, .toggle, .toggle__knob, .toggle__knob::after { transition: none; animation: none; } }
</style>
