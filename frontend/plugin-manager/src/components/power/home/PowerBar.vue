<template>
  <section class="power-bar nk-card">
    <div class="switch">
      <!-- A switch of its own, and the meters below as plain bars: this is the
           first page shown, and the library's switch and progress styles would
           be loaded with it for these three small things. -->
      <button
        type="button"
        role="switch"
        class="toggle"
        :class="{ 'toggle--on': !!switches?.enabled, 'toggle--busy': switching }"
        :aria-checked="!!switches?.enabled"
        :aria-label="t('power.home.power')"
        :aria-busy="switching"
        :disabled="!switches || switching"
        data-testid="power-switch"
        @click="flip(!switches?.enabled, $event)"
      ><span class="toggle__knob" /></button>
      <div class="words">
        <strong>{{ t('power.home.power') }}</strong>
        <small v-if="flipError || error" class="warn" data-testid="power-error">{{ flipError || error }}</small>
        <small v-else-if="switches" data-testid="power-state">{{ t(switches.enabled ? 'power.home.on' : 'power.home.off') }}</small>
        <small v-if="reason" class="warn" data-testid="power-reason">{{ t('power.home.notReady', { reason }) }}</small>
      </div>
    </div>
    <div v-if="metrics" class="meters" data-testid="power-meters">
      <span class="meter">
        {{ t('power.home.cpu') }}
        <span class="bar" role="presentation"><i :style="{ width: `${cpu}%` }" /></span>
        {{ cpu.toFixed(0) }}%
      </span>
      <span class="meter">
        {{ t('power.home.memory') }}
        <span class="bar" role="presentation"><i :style="{ width: `${memory}%` }" /></span>
        {{ formatBytes(metrics.total_memory_mb * 1024 * 1024) }}
      </span>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { getSwitches, setPower } from '@/api/console'
import type { Switches } from '@/api/console'
import { getAllMetrics } from '@/api/metrics'
import type { GlobalMetrics } from '@/types/api'
import { nkFlash } from '@/motion/nkFlash'
import { describeConsoleError, formatBytes } from '../powerFormat'

const emit = defineEmits<{ changed: [enabled: boolean] }>()
const { t, te } = useI18n()
const switches = ref<Switches | null>(null)
const metrics = ref<GlobalMetrics | null>(null)
const switching = ref(false)
const error = ref('')
// Why the switch did not take: said until it is pressed again, whatever is read meanwhile.
const flipError = ref('')
// How often the two meters are read, in milliseconds. They are an aside: a read that fails is skipped.
const METERS_MS = 5000
let timer: ReturnType<typeof setInterval> | null = null

const cpu = computed(() => Math.min(100, Math.max(0, metrics.value?.total_cpu_percent ?? 0)))
const memory = computed(() => Math.min(100, Math.max(0, metrics.value?.total_memory_percent ?? 0)))
/** Why it is on and cannot be used yet, as the service says it; '' when there is nothing to say. */
const reason = computed(() => {
  const now = switches.value
  if (!now?.enabled || now.gate?.ready !== false) return ''
  return (now.gate.reasons ?? [])[0] ?? ''
})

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
  if (switches.value) emit('changed', switches.value.enabled)
}

async function readMeters() {
  try {
    metrics.value = (await getAllMetrics()).global ?? null
  } catch {
    /* Left as they were. */
  }
}

onMounted(() => {
  void load()
  void readMeters()
  timer = setInterval(() => {
    void readMeters()
    // The switch is read again as well: it changes elsewhere too (a character switch on the main
    // page puts it off), and one that could not be read comes to be usable.
    if (!switching.value) void load()
  }, METERS_MS)
})
onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
defineExpose({ load })
</script>

<style scoped>
.power-bar, .switch, .meters { display: flex; align-items: center; }
.power-bar { justify-content: space-between; gap: var(--nk-s-5); flex-wrap: wrap; padding: 14px var(--nk-s-5); }
.switch { gap: 14px; min-width: 0; }
.words { display: flex; flex-direction: column; line-height: 1.5; min-width: 0; }
.words strong { font-size: var(--nk-fs-md); font-weight: 500; }
.words small { font-size: var(--nk-fs-sm); color: var(--nk-ink-2); }
.words small.warn { color: var(--nk-warn); }
.meters { gap: var(--nk-s-5); color: var(--nk-ink-2); font: 400 var(--nk-fs-xs) / 1 var(--nk-font-num); font-variant-numeric: tabular-nums; }
.meter { display: inline-flex; align-items: center; gap: 8px; white-space: nowrap; }
.bar, .bar i { border-radius: var(--nk-r-pill); }
.bar { display: inline-block; width: 72px; height: 6px; background: var(--nk-groove); overflow: hidden; }
.bar i { display: block; height: 100%; background: var(--nk-lit); transition: width var(--nk-t-base) var(--nk-ease); }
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
@media (prefers-reduced-motion: reduce) { .toggle, .toggle__knob, .toggle__knob::after, .bar i { transition: none; animation: none; } }
</style>
