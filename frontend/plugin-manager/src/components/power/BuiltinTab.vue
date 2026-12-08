<template>
  <div v-loading="loading && !switches" class="builtin-tab">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" />
    <template v-if="switches">
      <el-alert
        v-if="!switches.enabled"
        :title="t('power.runtime.builtin.needsPower')"
        type="info"
        :closable="false"
        show-icon
        class="block"
        data-testid="builtin-needs-power"
      />

      <section class="panel">
        <h2>{{ t('power.runtime.builtin.keyboard') }}</h2>
        <div class="row">
          <div class="label">
            {{ t('power.runtime.builtin.keyboardSwitch') }}
            <small>{{ t('power.runtime.builtin.keyboardHint') }}</small>
            <small v-if="reasonOf('computer_use')" class="warn" data-testid="keyboard-reason">
              {{ t('power.runtime.builtin.notReady', { reason: reasonOf('computer_use') }) }}
            </small>
          </div>
          <el-switch
            :model-value="!!switches.flags.computer_use_enabled"
            :loading="switching === 'computer_use_enabled'"
            :disabled="switching !== ''"
            :aria-label="t('power.runtime.builtin.keyboardSwitch')"
            data-testid="switch-keyboard"
            @change="(value: string | number | boolean) => flip('computer_use_enabled', value === true)"
          />
        </div>
        <div class="row">
          <div class="label">
            {{ t('power.runtime.builtin.images') }}
            <small data-testid="model-images">{{ imagesText }}</small>
            <details v-if="switches.model_images.reason">
              <summary>{{ t('power.runtime.builtin.imagesReason') }}</summary>
              <code>{{ switches.model_images.reason }}</code>
            </details>
          </div>
        </div>
      </section>

      <section class="panel">
        <h2>{{ t('power.runtime.builtin.browser') }}</h2>
        <div class="row">
          <div class="label">
            {{ t('power.runtime.builtin.browserSwitch') }}
            <small>{{ t('power.runtime.builtin.browserHint') }}</small>
            <small v-if="reasonOf('browser_use')" class="warn" data-testid="browser-reason">
              {{ t('power.runtime.builtin.notReady', { reason: reasonOf('browser_use') }) }}
            </small>
          </div>
          <el-switch
            :model-value="!!switches.flags.browser_use_enabled"
            :loading="switching === 'browser_use_enabled'"
            :disabled="switching !== ''"
            :aria-label="t('power.runtime.builtin.browserSwitch')"
            data-testid="switch-browser"
            @change="(value: string | number | boolean) => flip('browser_use_enabled', value === true)"
          />
        </div>

        <template v-if="browser">
          <div class="row">
            <div class="label">
              {{ t('power.runtime.builtin.login') }}
              <small>{{ t('power.runtime.builtin.loginHint') }}</small>
            </div>
            <el-select
              :model-value="browser.settings.mode"
              class="wide"
              :disabled="saving"
              :aria-label="t('power.runtime.builtin.login')"
              data-testid="browser-mode"
              @change="(mode: string) => save({ mode })"
            >
              <el-option
                v-for="mode in browser.modes"
                :key="mode"
                :value="mode"
                :label="te(`power.runtime.builtin.modes.${mode}`) ? t(`power.runtime.builtin.modes.${mode}`) : mode"
              />
            </el-select>
          </div>
          <div class="row">
            <div class="label">
              {{ t('power.runtime.builtin.which') }}
              <small>{{ foundText }}</small>
            </div>
            <el-select
              :model-value="browser.settings.executable ?? ''"
              :empty-values="[null, undefined]"
              class="wide"
              :disabled="saving"
              :aria-label="t('power.runtime.builtin.which')"
              data-testid="browser-executable"
              @change="(executable: string) => save({ executable: executable || null })"
            >
              <el-option value="" :label="t('power.runtime.builtin.whichAuto')" />
              <el-option v-for="found in browser.browsers" :key="found.executable" :value="found.executable" :label="found.name" />
            </el-select>
          </div>
          <div v-if="browser.settings.headless" class="row">
            <div class="label">
              {{ t('power.runtime.builtin.headlessLegacy') }}
              <small>{{ t('power.runtime.builtin.headlessLegacyHint') }}</small>
            </div>
            <el-switch
              :model-value="browser.settings.headless"
              :disabled="saving"
              :aria-label="t('power.runtime.builtin.headlessLegacy')"
              data-testid="browser-headless"
              @change="(value: string | number | boolean) => save({ headless: value === true })"
            />
          </div>
          <div v-if="browser.status" class="row" data-testid="browser-status-row">
            <div class="label">
              {{ t('power.runtime.builtin.browserWindow') }}
              <small data-testid="browser-status-text">{{ browserStatusText }}</small>
            </div>
            <el-button
              v-if="browser.status.open || browser.status.connected || browser.status.pending_close"
              size="small"
              :loading="closingBrowser"
              data-testid="browser-close-btn"
              @click="closeBrowser"
            >
              {{ browser.status.attached ? t('power.runtime.builtin.detachBrowser') : t('power.runtime.builtin.closeBrowser') }}
            </el-button>
          </div>
          <p v-if="browserNote" class="muted" role="status" data-testid="browser-note">{{ browserNote }}</p>
          <p class="muted">{{ t('power.runtime.builtin.changeNote') }}</p>
        </template>
      </section>

      <section class="panel">
        <h2>{{ t('power.runtime.builtin.headlessBrowser') }}</h2>
        <div class="row">
          <div class="label">
            {{ t('power.runtime.builtin.headlessBrowserSwitch') }}
            <small>{{ t('power.runtime.builtin.headlessBrowserHint') }}</small>
            <small v-if="reasonOf('headless_browser')" class="warn" data-testid="headless-browser-reason">
              {{ t('power.runtime.builtin.notReady', { reason: reasonOf('headless_browser') }) }}
            </small>
          </div>
          <el-switch
            :model-value="!!switches.flags.headless_browser_enabled"
            :loading="switching === 'headless_browser_enabled'"
            :disabled="switching !== ''"
            :aria-label="t('power.runtime.builtin.headlessBrowserSwitch')"
            data-testid="switch-headless-browser"
            @change="(value: string | number | boolean) => flip('headless_browser_enabled', value === true)"
          />
        </div>
      </section>

      <!-- Not a capability, and not held by the switch for all of it: whether the main page shows the task HUD. -->
      <section v-if="switches.task_hud_visible !== undefined" class="panel">
        <h2>{{ t('power.runtime.builtin.taskHud') }}</h2>
        <div class="row">
          <div class="label">
            {{ t('power.runtime.builtin.taskHudSwitch') }}
            <small>{{ t('power.runtime.builtin.taskHudHint') }}</small>
          </div>
          <el-switch
            :model-value="switches.task_hud_visible"
            :loading="switching === 'task_hud_visible'"
            :disabled="switching !== ''"
            :aria-label="t('power.runtime.builtin.taskHudSwitch')"
            data-testid="switch-task-hud"
            @change="(value: string | number | boolean) => flip('task_hud_visible', value === true)"
          />
        </div>
      </section>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { closeVisibleBrowser, getBrowser, getSwitches, setBrowser, setDeviceSwitch } from '@/api/console'
import type { BrowserSettings, BrowserView, ConsoleSwitch, Switches } from '@/api/console'
import { describeConsoleError } from './powerFormat'

const props = withDefaults(defineProps<{ active?: boolean }>(), { active: true })
const BROWSER_POLL_MS = 5000

const { t, te, locale } = useI18n()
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
let browserRefreshing = false
let browserPollTimer: ReturnType<typeof setInterval> | null = null

/** Why a capability that is switched on cannot be used right now, or '' when it can or is off. */
function reasonOf(capability: 'computer_use' | 'browser_use' | 'headless_browser'): string {
  const now = switches.value
  if (!now?.flags[`${capability}_enabled`]) return ''
  const state = now.capabilities[capability]
  return state && state.ready === false ? state.reason || '' : ''
}

const imagesText = computed(() => {
  const images = switches.value?.model_images
  if (!images || images.sees) return t('power.runtime.builtin.imagesYes')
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
  const seq = ++browserReqSeq
  loading.value = true
  try {
    const [nextSwitches, nextBrowser] = await Promise.all([getSwitches(), getBrowser()])
    // An answer without them is no answer: said, rather than an empty page shown.
    if (!nextSwitches?.switches || !nextBrowser?.settings) throw new Error('incomplete answer')
    switches.value = nextSwitches.switches
    if (seq === browserReqSeq) browser.value = nextBrowser
    error.value = ''
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    loading.value = false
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

async function flip(key: ConsoleSwitch, value: boolean) {
  switching.value = key
  try {
    await setDeviceSwitch(key, value)
    error.value = ''
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  }
  // Whether it took or not, what is shown is what the agent process says now:
  // a switch can be put off again right away (a model that cannot be reached).
  try {
    switches.value = (await getSwitches()).switches
  } catch (failure) {
    // The change may have been taken and cannot be shown: said, unless why it was not taken is said already.
    if (!error.value) error.value = describeConsoleError(failure, t, te)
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
    error.value = describeConsoleError(failure, t, te)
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
      error.value = t('power.errors.generic')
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
    error.value = describeConsoleError(failure, t, te)
  } finally {
    closingBrowser.value = false
  }
}

function onVisibilityChange() {
  if (!document.hidden) void refreshBrowserStatus()
}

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
.panel { background: var(--nk-card); border: 1px solid var(--nk-card-edge); box-shadow: var(--nk-card-shadow); border-radius: var(--nk-r-card); padding: 18px 20px; margin-bottom: 16px; }
.panel h2 { margin: 0 0 4px; font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.row { display: flex; align-items: center; gap: 16px; padding: 14px 0; border-top: 1px solid var(--nk-card-edge); }
.panel h2 + .row { border-top: 0; }
.label { flex: 1; min-width: 0; line-height: 1.5; }
.label small { display: block; color: var(--nk-ink-2); line-height: 1.6; margin-top: 2px; }
.label small.warn { color: var(--nk-warn); }
.label details { margin-top: 4px; font-size: var(--nk-fs-xs); color: var(--nk-ink-2); }
.label code { display: block; margin-top: 4px; font-family: var(--nk-font-mono); letter-spacing: 0; overflow-wrap: anywhere; }
.wide { width: 240px; max-width: 45%; flex: none; }
.muted { color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; margin: 10px 0 0; }
.block { margin-bottom: 12px; }
</style>
