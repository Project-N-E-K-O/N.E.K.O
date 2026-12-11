<template>
  <div class="titlebar-power" :class="{ 'titlebar-power--warn': !!warning }">
    <span id="titlebar-power-words" class="titlebar-power__words" :title="hint">
      <span class="titlebar-power__name">{{ t('power.home.power') }}</span>
      <span v-if="flipError || error" class="titlebar-power__state titlebar-power__state--warn" data-testid="power-error">{{ flipError || error }}</span>
      <span v-else-if="switches" class="titlebar-power__state" data-testid="power-state">{{ t(switches.enabled ? 'console.powerOn' : 'console.powerOff') }}</span>
      <span v-if="reason" class="titlebar-power__state titlebar-power__state--warn" data-testid="power-reason">{{ t('power.home.notReady', { reason }) }}</span>
    </span>
    <!-- A switch of its own: the library's switch and its paw masks are not loaded with the first page. -->
    <button
      type="button"
      role="switch"
      class="toggle"
      :class="{ 'toggle--on': !!switches?.enabled, 'toggle--busy': switching }"
      :aria-checked="!!switches?.enabled"
      :aria-label="t('power.home.power')"
      :aria-describedby="warning ? 'titlebar-power-words' : undefined"
      :aria-busy="switching"
      :disabled="!switches || switching"
      :title="hint"
      data-testid="power-switch"
      @click="flip(!switches?.enabled, $event)"
    ><span class="toggle__knob" /></button>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getSwitches, setPower } from '@/api/console'
import type { Switches } from '@/api/console'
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
/** The whole sentence on hover: the titlebar has room for a word or two. */
const hint = computed(() => warning.value || (switches.value ? t(switches.value.enabled ? 'power.home.on' : 'power.home.off') : ''))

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

async function flip(enabled: boolean, event?: MouseEvent) {
  const target = event?.currentTarget instanceof Element ? event.currentTarget : null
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
  if (enabled && switches.value?.enabled && target) nkFlash(target)
  if (switches.value) announcePowerFlipped(switches.value.enabled)
}

onMounted(() => {
  void load()
  timer = setInterval(() => {
    // Not while the window is hidden: it is read again the next time round once it shows.
    if (!switching.value && !document.hidden) void load()
  }, READ_MS)
})
onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
.titlebar-power { display: flex; align-items: center; gap: 12px; min-width: 0; -webkit-app-region: no-drag; }
.titlebar-power__words { display: inline-flex; align-items: baseline; gap: 8px; min-width: 0; white-space: nowrap; }
.titlebar-power__name { font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); color: var(--nk-ink); }
.titlebar-power__state { min-width: 0; max-width: 18em; overflow: hidden; text-overflow: ellipsis; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-2); }
.titlebar-power__state--warn { color: var(--nk-warn); }
.toggle { flex: none; position: relative; width: 56px; height: 26px; padding: 0; border-radius: var(--nk-r-pill); border: var(--nk-stroke) solid var(--nk-edge); --nk-wash: 0; background: var(--nk-lit) 0 0 / calc(var(--nk-wash) * 100%) 100% no-repeat border-box, var(--nk-groove); cursor: pointer; transition: --nk-wash var(--nk-t-lit) var(--nk-ease-lit), border-color var(--nk-t-base), box-shadow var(--nk-t-base), filter var(--nk-t-base); }
.toggle--on { --nk-wash: 1; border-color: transparent; box-shadow: var(--nk-lit-glow); }
.toggle:not(:disabled):hover { border-color: var(--nk-primary); box-shadow: var(--nk-hover-ring), 0 0 0 4px var(--nk-primary-soft); }
.toggle--on:not(:disabled):hover { border-color: transparent; filter: var(--nk-hover); }
.toggle:disabled { cursor: not-allowed; opacity: .55; }
.toggle:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: 2px; }
.toggle__knob { position: absolute; top: 2px; left: 2px; width: 26px; height: 19px; border-radius: 10px; background: var(--nk-knob); box-shadow: var(--nk-shadow-1); transition: transform var(--nk-t-knob) var(--nk-ease-lit), background-color var(--nk-t-base); }
.toggle--on .toggle__knob { transform: translateX(23px); background: var(--nk-knob-on); }
.toggle__knob::after { content: ""; position: absolute; inset: 0; background: var(--nk-pink); opacity: 0; mask: var(--nk-paw-mask) center / 13px 13px no-repeat; transition: opacity var(--nk-t-lit); }
.toggle--on .toggle__knob::after { opacity: 1; }
/* Not ready or not taken: a dot on the switch says so where the words do not fit. */
.titlebar-power--warn .toggle::after { content: ""; position: absolute; top: -3px; right: -3px; width: 8px; height: 8px; border-radius: 50%; background: var(--nk-warn); box-shadow: 0 0 0 2px var(--nk-surface-solid); }

@media (max-width: 1080px) { .titlebar-power__name { display: none; } }
@media (max-width: 760px) { .titlebar-power__words { display: none; } }
@media (prefers-reduced-motion: reduce) { .toggle, .toggle__knob, .toggle__knob::after { transition: none; animation: none; } }
</style>
