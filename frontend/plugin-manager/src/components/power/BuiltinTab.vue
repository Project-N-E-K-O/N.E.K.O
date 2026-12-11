<template>
  <SettingCard :id="cardElementId('builtin')" v-loading="loading && !switches" :title="w('cards.builtin')" class="builtin-tab">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <template v-if="switches">
      <p v-if="!switches.enabled" class="off" data-testid="builtin-needs-power">{{ t('power.runtime.builtin.needsPower') }}</p>

      <div>
        <SettingRow :name="w('builtin.keyboard')" :hint="w('builtin.keyboardHint')">
          <template #below>
            <p v-if="reasonOf('computer_use')" class="line warn" data-testid="keyboard-reason">
              {{ t('power.runtime.builtin.notReady', { reason: reasonOf('computer_use') }) }}
            </p>
            <!-- Read only: whether the model is shown what is on the screen. -->
            <p class="line">
              {{ t('power.runtime.builtin.images') }}{{ w('colon') }}<span data-testid="model-images">{{ imagesText }}</span>
            </p>
            <details v-if="switches.model_images.reason" class="line">
              <summary>{{ t('power.runtime.builtin.imagesReason') }}</summary>
              <code>{{ switches.model_images.reason }}</code>
            </details>
          </template>
          <el-switch
            :model-value="!!switches.flags.computer_use_enabled"
            :loading="switching === 'computer_use_enabled'"
            :disabled="switching !== ''"
            :aria-label="w('builtin.keyboard')"
            data-testid="switch-keyboard"
            @change="(value: string | number | boolean) => flip('computer_use_enabled', value === true)"
          />
        </SettingRow>

        <SettingRow :name="w('builtin.browser')" :hint="w('builtin.browserHint')">
          <template #below>
            <p v-if="reasonOf('browser_use')" class="line warn" data-testid="browser-reason">
              {{ t('power.runtime.builtin.notReady', { reason: reasonOf('browser_use') }) }}
            </p>
          </template>
          <el-switch
            :model-value="!!switches.flags.browser_use_enabled"
            :loading="switching === 'browser_use_enabled'"
            :disabled="switching !== ''"
            :aria-label="w('builtin.browser')"
            data-testid="switch-browser"
            @change="(value: string | number | boolean) => flip('browser_use_enabled', value === true)"
          />
        </SettingRow>

        <!-- What goes with a browser: the choice of one is shared by both, the rest is the visible one's. -->
        <div v-if="browser && (usesBrowser || usesHeadless || hasWindow)" class="sub" data-testid="browser-settings">
          <SettingRow
            v-if="usesBrowser"
            compact
            :name="w('builtin.login')"
            :hint="w('builtin.loginHint')"
            :more="t('power.runtime.builtin.loginHint')"
            :more-label="w('more')"
          >
            <el-radio-group
              :model-value="browser.settings.mode"
              class="wb-segmented"
              :disabled="saving"
              :aria-label="w('builtin.login')"
              data-testid="browser-mode"
              @change="(mode: string | number | boolean | undefined) => save({ mode: String(mode) })"
            >
              <el-radio-button v-for="mode in browser.modes" :key="mode" :value="mode">{{ modeWord(mode) }}</el-radio-button>
            </el-radio-group>
          </SettingRow>
          <SettingRow v-if="usesBrowser || usesHeadless" compact :name="w('builtin.which')" :hint="foundText">
            <el-select
              :model-value="browser.settings.executable ?? ''"
              :empty-values="[null, undefined]"
              class="pick"
              :disabled="saving"
              :aria-label="w('builtin.which')"
              data-testid="browser-executable"
              @change="(executable: string) => save({ executable: executable || null })"
            >
              <el-option value="" :label="t('power.runtime.builtin.whichAuto')" />
              <el-option v-for="found in browser.browsers" :key="found.executable" :value="found.executable" :label="found.name" />
            </el-select>
          </SettingRow>
          <SettingRow
            v-if="usesBrowser && browser.settings.headless"
            compact
            :name="t('power.runtime.builtin.headlessLegacy')"
            :hint="t('power.runtime.builtin.headlessLegacyHint')"
          >
            <el-switch
              :model-value="browser.settings.headless"
              :disabled="saving"
              :aria-label="t('power.runtime.builtin.headlessLegacy')"
              data-testid="browser-headless"
              @change="(value: string | number | boolean) => save({ headless: value === true })"
            />
          </SettingRow>
          <SettingRow v-if="browser.status && (usesBrowser || hasWindow)" compact :name="w('builtin.window')" data-testid="browser-status-row">
            <template #hint><span data-testid="browser-status-text">{{ browserStatusText }}</span></template>
            <el-button
              v-if="hasWindow"
              size="small"
              :loading="closingBrowser"
              data-testid="browser-close-btn"
              @click="closeBrowser"
            >
              {{ browser.status.attached ? t('power.runtime.builtin.detachBrowser') : t('power.runtime.builtin.closeBrowser') }}
            </el-button>
          </SettingRow>
          <p v-if="browserNote" class="line" role="status" data-testid="browser-note">{{ browserNote }}</p>
          <p class="line">{{ w('builtin.changeNote') }}</p>
        </div>

        <!-- A switch of its own: the browser that shows no window works with the other one off. -->
        <SettingRow :name="w('builtin.headless')" :hint="w('builtin.headlessHint')">
          <template #below>
            <p v-if="reasonOf('headless_browser')" class="line warn" data-testid="headless-browser-reason">
              {{ t('power.runtime.builtin.notReady', { reason: reasonOf('headless_browser') }) }}
            </p>
          </template>
          <el-switch
            :model-value="!!switches.flags.headless_browser_enabled"
            :loading="switching === 'headless_browser_enabled'"
            :disabled="switching !== ''"
            :aria-label="w('builtin.headless')"
            data-testid="switch-headless-browser"
            @change="(value: string | number | boolean) => flip('headless_browser_enabled', value === true)"
          />
        </SettingRow>

        <!-- Not held by the switch for all of it: whether the main page shows the task HUD. -->
        <SettingRow v-if="switches.task_hud_visible !== undefined" :name="w('builtin.hud')" :hint="w('builtin.hudHint')">
          <el-switch
            :model-value="switches.task_hud_visible"
            :loading="switching === 'task_hud_visible'"
            :disabled="switching !== ''"
            :aria-label="w('builtin.hud')"
            data-testid="switch-task-hud"
            @change="(value: string | number | boolean) => flip('task_hud_visible', value === true)"
          />
        </SettingRow>
      </div>
    </template>
  </SettingCard>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { cardElementId } from '@/components/settings/cards'
import { useSettingsWords } from '@/components/settings/words'
import { closeVisibleBrowser, getBrowser, getSwitches, setBrowser, setDeviceSwitch } from '@/api/console'
import type { BrowserSettings, BrowserView, ConsoleSwitch, Switches } from '@/api/console'
import { onPowerFlipped } from '@/composables/usePowerState'
import { describeConsoleError } from './powerFormat'

const props = withDefaults(defineProps<{ active?: boolean }>(), { active: true })
const BROWSER_POLL_MS = 5000

const { t, te, locale } = useI18n()
const { w } = useSettingsWords()
const switches = ref<Switches | null>(null)
const browser = ref<BrowserView | null>(null)
const loading = ref(false)
const switching = ref('')
const saving = ref(false)
const closingBrowser = ref(false)
const browserNote = ref('')
const error = ref('')
let alive = true
let browserReqSeq = 0
/** Which reading of the switches was asked for last: one asked for before that (or before a switch was flipped) and answered late is not shown over it. */
let switchesReqSeq = 0
// What a load says about itself (that it runs, what went wrong) is the last one's to say.
let loadSeq = 0
// How many changes have failed: a load asked for before one does not take back what was said about it.
let failedChanges = 0
let browserRefreshing = false
let browserPollTimer: ReturnType<typeof setInterval> | null = null

/** Why a capability that is switched on cannot be used right now, or '' when it can or is off. */
function reasonOf(capability: 'computer_use' | 'browser_use' | 'headless_browser'): string {
  const now = switches.value
  if (!now?.flags[`${capability}_enabled`]) return ''
  const state = now.capabilities[capability]
  return state && state.ready === false ? state.reason || '' : ''
}

const usesBrowser = computed(() => !!switches.value?.flags.browser_use_enabled)
const usesHeadless = computed(() => !!switches.value?.flags.headless_browser_enabled)
/** A browser window of the familiars' is there to be closed (also one left open after the switch was put off). */
const hasWindow = computed(() => {
  const status = browser.value?.status
  return !!status && (status.open || status.connected || !!status.pending_close)
})
/** The two ways to log in have short names here; one the host adds later is told by its own. */
function modeWord(mode: string): string {
  if (mode === 'own_profile' || mode === 'attach') return w(`builtin.modes.${mode}`)
  const key = `power.runtime.builtin.modes.${mode}`
  return te(key) ? t(key) : mode
}

const imagesText = computed(() => {
  const images = switches.value?.model_images
  if (!images || images.sees) return w('builtin.imagesYes')
  if (images.source !== 'refused') return t('power.runtime.builtin.imagesByHand')
  const until = images.lapses_at
    ? t('power.runtime.builtin.imagesUntil', { date: new Date(images.lapses_at * 1000).toLocaleDateString(locale.value) })
    : ''
  return t('power.runtime.builtin.imagesRefused', { until })
})
const foundText = computed(() => {
  const found = browser.value?.browsers ?? []
  if (!found.length) {
    return browser.value?.fallback_available
      ? t('power.runtime.builtin.whichFallback')
      : t('power.runtime.builtin.whichNone')
  }
  return t('power.runtime.builtin.whichHint', { names: found.map(item => item.name).join(', ') })
})
const browserStatusText = computed(() => {
  const st = browser.value?.status
  if (!st || (!st.open && !st.connected)) return t('power.runtime.builtin.browserIdle')
  if (st.attached) return t('power.runtime.builtin.browserAttached', { pages: st.pages })
  return t('power.runtime.builtin.browserRunning', { pages: st.pages })
})

async function load() {
  const run = ++loadSeq
  const failedBefore = failedChanges
  // The browser's settings are being written: the answer to that is the one to show, not one read meanwhile.
  const seq = saving.value || closingBrowser.value ? null : ++browserReqSeq
  const switchesSeq = ++switchesReqSeq
  loading.value = true
  try {
    const [nextSwitches, nextBrowser] = await Promise.all([getSwitches(), getBrowser()])
    // An answer without them is no answer: said, rather than an empty page shown.
    if (!nextSwitches?.switches || !nextBrowser?.settings) throw new Error('incomplete answer')
    if (switchesSeq === switchesReqSeq) switches.value = nextSwitches.switches
    if (seq === browserReqSeq) browser.value = nextBrowser
    if (run === loadSeq && failedBefore === failedChanges) error.value = ''
  } catch (failure) {
    if (run === loadSeq && failedBefore === failedChanges) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (run === loadSeq) loading.value = false
  }
}

async function refreshBrowserStatus() {
  if (!alive || !props.active || document.hidden || loading.value || saving.value || closingBrowser.value || browserRefreshing) return
  browserRefreshing = true
  const seq = ++browserReqSeq
  try {
    const nextBrowser = await getBrowser()
    if (!alive || seq !== browserReqSeq || !nextBrowser?.settings) return
    browser.value = nextBrowser
  } catch {
    // Ignore transient background refresh errors so existing controls stay usable.
  } finally {
    browserRefreshing = false
  }
}

function sayFailed(message: string) {
  failedChanges++
  error.value = message
}

async function flip(key: ConsoleSwitch, value: boolean) {
  switching.value = key
  try {
    await setDeviceSwitch(key, value)
    error.value = ''
  } catch (failure) {
    sayFailed(describeConsoleError(failure, t, te))
  }
  // Whether it took or not, what is shown is what the agent process says now:
  // a switch can be put off again right away (a model that cannot be reached).
  const switchesSeq = ++switchesReqSeq
  try {
    const next = (await getSwitches()).switches
    if (switchesSeq === switchesReqSeq) switches.value = next
  } catch (failure) {
    // The change may have been taken and cannot be shown: said, unless why it was not taken is said already.
    if (!error.value) sayFailed(describeConsoleError(failure, t, te))
  } finally {
    switching.value = ''
  }
}

async function save(change: Partial<BrowserSettings>) {
  const seq = ++browserReqSeq
  saving.value = true
  browserNote.value = ''
  try {
    const nextBrowser = await setBrowser(change)
    if (seq === browserReqSeq) browser.value = nextBrowser
    error.value = ''
  } catch (failure) {
    sayFailed(describeConsoleError(failure, t, te))
  } finally {
    saving.value = false
  }
}

async function closeBrowser() {
  const seq = ++browserReqSeq
  closingBrowser.value = true
  browserNote.value = ''
  try {
    const res = await closeVisibleBrowser()
    if (res.pending_close) {
      sayFailed(t('power.errors.generic'))
      browserNote.value = ''
    } else {
      error.value = ''
      browserNote.value = res.detached
        ? t('power.runtime.builtin.browserDetachedDone')
        : res.closed
          ? t('power.runtime.builtin.browserClosedDone')
          : t('power.runtime.builtin.browserIdle')
    }
    const nextBrowser = await getBrowser()
    if (seq === browserReqSeq && nextBrowser?.settings) browser.value = nextBrowser
  } catch (failure) {
    sayFailed(describeConsoleError(failure, t, te))
  } finally {
    closingBrowser.value = false
  }
}

function onVisibilityChange() {
  if (!document.hidden) void refreshBrowserStatus()
}

// The switch for all of it is in the titlebar: what is said about it here follows.
onPowerFlipped(() => { void load() })

watch(() => props.active, (active) => {
  if (active) void refreshBrowserStatus()
})

onMounted(() => {
  alive = true
  void load()
  browserPollTimer = setInterval(() => void refreshBrowserStatus(), BROWSER_POLL_MS)
  document.addEventListener('visibilitychange', onVisibilityChange)
})
onBeforeUnmount(() => {
  alive = false
  if (browserPollTimer) {
    clearInterval(browserPollTimer)
    browserPollTimer = null
  }
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
defineExpose({ load })
</script>

<style scoped>
.block { margin: 8px 0; }
.off, .line { margin: 6px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.warn { color: var(--nk-warn); }
.line code { display: block; margin-top: 4px; font-family: var(--nk-font-mono); letter-spacing: 0; overflow-wrap: anywhere; }
.line summary { cursor: pointer; }
/* More that comes with a switch that is on: a thin line and an indent, not a box. */
.sub { margin: 0 0 var(--nk-s-3) var(--nk-s-6); padding-inline-start: var(--nk-s-5); box-shadow: inset 1.5px 0 0 var(--nk-line); animation: sub-in var(--nk-t-base) var(--nk-ease) backwards; }
.sub + .setting-row { border-top: 1px solid var(--nk-line); }
@keyframes sub-in { from { opacity: 0; } }
.pick { width: 200px; }
@media (prefers-reduced-motion: reduce) { .sub { animation: none; } }
</style>
