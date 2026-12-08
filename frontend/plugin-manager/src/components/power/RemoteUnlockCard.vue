<template>
  <section v-loading="loading && !loaded" class="panel" data-testid="remote-unlock-card">
    <div class="head">
      <div>
        <h2>{{ t('power.remoteUnlock.title') }}</h2>
        <p class="muted">{{ t('power.remoteUnlock.hint') }}</p>
      </div>
      <div class="head-actions">
        <el-select
          v-model="durationHours"
          size="small"
          class="duration-select"
          :disabled="busy !== ''"
          data-testid="remote-unlock-duration"
        >
          <el-option v-for="hours in DURATION_OPTIONS" :key="hours" :value="hours" :label="t('power.remoteUnlock.durationHours', { n: hours })" />
        </el-select>
        <el-button
          size="small"
          :loading="busy === 'revoke-all'"
          :disabled="busy !== '' || unlockedCount === 0"
          data-testid="remote-unlock-revoke-all"
          @click="revokeAll"
        >
          {{ t('power.remoteUnlock.revokeAll') }}
        </el-button>
      </div>
    </div>

    <el-alert
      :title="t('power.remoteUnlock.localOnlyWarning')"
      type="warning"
      :closable="false"
      show-icon
      class="block"
      data-testid="remote-unlock-warning"
    />

    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="remote-unlock-error" />
    <p v-if="note" class="muted status-note" role="status" data-testid="remote-unlock-note">{{ note }}</p>

    <div v-if="unlocks.length" class="unlock-list" data-testid="remote-unlock-list">
      <div
        v-for="item in unlocks"
        :key="item.category"
        class="unlock-row"
        :data-remote-unlock-category="item.category"
      >
        <div class="unlock-info">
          <div class="unlock-title-line">
            <strong>{{ categoryTitle(item.category) }}</strong>
            <el-tag
              size="small"
              :type="item.unlocked ? 'danger' : 'info'"
              effect="plain"
              :data-testid="`remote-unlock-status-${item.category}`"
            >
              {{ item.unlocked ? t('power.remoteUnlock.statusUnlocked') : t('power.remoteUnlock.statusDesktopOnly') }}
            </el-tag>
            <span v-if="item.unlocked && item.expires_at" class="muted small" :data-testid="`remote-unlock-expiry-${item.category}`">
              {{ t('power.remoteUnlock.expiresAt', { time: formatExpiry(item.expires_at) }) }}
            </span>
          </div>
          <p class="muted small">{{ categoryDesc(item.category) }}</p>
        </div>
        <el-switch
          :model-value="item.unlocked"
          :loading="busy === `toggle:${item.category}`"
          :disabled="busy !== ''"
          :data-testid="`remote-unlock-switch-${item.category}`"
          @change="(val: string | number | boolean) => toggleCategory(item.category, val === true)"
        />
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  getMessengerRemoteUnlocks,
  revokeAllMessengerRemoteUnlocks,
  setMessengerRemoteUnlock,
} from '@/api/messenger'
import type { MessengerRemoteUnlockItem } from '@/api/messenger'
import { describeConsoleError } from './powerFormat'

const DURATION_OPTIONS = [1, 4, 24, 72] as const
const MAX_TIMEOUT_MS = 2_147_483_647

const { t, te } = useI18n()
const unlocks = ref<MessengerRemoteUnlockItem[]>([])
const durationHours = ref<number>(24)
const loading = ref(false)
const loaded = ref(false)
const busy = ref('')
const error = ref('')
const note = ref('')
let expiryTimer: ReturnType<typeof setTimeout> | null = null
let unmounted = false
let writeEpoch = 0
let lastOverdueExpiryMs: number | null = null
let overdueBackoffCount = 0
let loadRetryBackoffCount = 0

const unlockedCount = computed(() => unlocks.value.filter(item => item.unlocked).length)

function clearExpiryTimer() {
  if (expiryTimer !== null) {
    clearTimeout(expiryTimer)
    expiryTimer = null
  }
}

function scheduleNextExpiryRefresh() {
  clearExpiryTimer()
  if (unmounted) return
  const nowMs = Date.now()
  let earliestMs: number | null = null
  for (const item of unlocks.value) {
    if (!item.unlocked || typeof item.expires_at !== 'number') continue
    const targetMs = item.expires_at * 1000
    if (earliestMs === null || targetMs < earliestMs) {
      earliestMs = targetMs
    }
  }
  if (earliestMs === null) {
    lastOverdueExpiryMs = null
    overdueBackoffCount = 0
    return
  }
  let delayMs: number
  if (earliestMs <= nowMs) {
    // If local wall clock is ahead of the host clock and the same item keeps coming back as
    // unlocked, apply exponential backoff instead of tight 50ms polling.
    if (lastOverdueExpiryMs === earliestMs) {
      overdueBackoffCount += 1
      delayMs = Math.min(60_000, 1000 * (2 ** Math.min(overdueBackoffCount - 1, 6)))
    } else {
      lastOverdueExpiryMs = earliestMs
      overdueBackoffCount = 0
      delayMs = 50
    }
  } else {
    lastOverdueExpiryMs = null
    overdueBackoffCount = 0
    delayMs = Math.min(MAX_TIMEOUT_MS, Math.max(50, earliestMs - nowMs + 50))
  }
  expiryTimer = setTimeout(() => {
    expiryTimer = null
    if (!unmounted) void load()
  }, delayMs)
}

function categoryTitle(category: string): string {
  const key = `power.remoteUnlock.categories.${category}.title`
  return te(key) ? t(key) : category
}

function categoryDesc(category: string): string {
  const key = `power.remoteUnlock.categories.${category}.desc`
  return te(key) ? t(key) : ''
}

function formatExpiry(epochSeconds: number): string {
  try {
    return new Date(epochSeconds * 1000).toLocaleString()
  } catch {
    return String(epochSeconds)
  }
}

async function load() {
  loading.value = true
  const epoch = writeEpoch
  try {
    const res = await getMessengerRemoteUnlocks()
    if (unmounted) return
    if (epoch === writeEpoch) {
      unlocks.value = Array.isArray(res.unlocks) ? res.unlocks : []
      loadRetryBackoffCount = 0
      scheduleNextExpiryRefresh()
    }
    error.value = ''
    loaded.value = true
  } catch (failure) {
    if (!unmounted) {
      error.value = describeConsoleError(failure, t, te)
      // If initial load or an expiry refresh fails transiently, reschedule a capped
      // backoff retry so the card recovers automatically once connectivity returns.
      if ((!loaded.value || unlockedCount.value > 0) && expiryTimer === null) {
        loadRetryBackoffCount += 1
        const retryMs = Math.min(60_000, 1000 * (2 ** Math.min(loadRetryBackoffCount - 1, 6)))
        expiryTimer = setTimeout(() => {
          expiryTimer = null
          if (!unmounted) void load()
        }, retryMs)
      }
    }
  } finally {
    if (!unmounted) loading.value = false
  }
}

async function toggleCategory(category: string, enabled: boolean) {
  if (busy.value) return
  busy.value = `toggle:${category}`
  error.value = ''
  note.value = ''
  try {
    const res = await setMessengerRemoteUnlock({
      category,
      enabled,
      ...(enabled ? { duration_hours: durationHours.value } : {}),
    })
    writeEpoch += 1
    if (unmounted) return
    if (Array.isArray(res.unlocks)) {
      unlocks.value = res.unlocks
      scheduleNextExpiryRefresh()
    }
    note.value = enabled ? t('power.remoteUnlock.unlockedNote') : t('power.remoteUnlock.revokedNote')
  } catch (failure) {
    if (!unmounted) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (!unmounted) busy.value = ''
  }
}

async function revokeAll() {
  if (busy.value || unlockedCount.value === 0) return
  busy.value = 'revoke-all'
  error.value = ''
  note.value = ''
  try {
    const res = await revokeAllMessengerRemoteUnlocks()
    writeEpoch += 1
    if (unmounted) return
    if (Array.isArray(res.unlocks)) {
      unlocks.value = res.unlocks
      scheduleNextExpiryRefresh()
    }
    note.value = t('power.remoteUnlock.revokedAllNote')
  } catch (failure) {
    if (!unmounted) error.value = describeConsoleError(failure, t, te)
  } finally {
    if (!unmounted) busy.value = ''
  }
}

onMounted(() => {
  void load()
})

onUnmounted(() => {
  unmounted = true
  clearExpiryTimer()
})
</script>

<style scoped>
.panel { margin-top: 16px; background: var(--nk-card); border: 1px solid var(--nk-card-edge); box-shadow: var(--nk-card-shadow); border-radius: var(--nk-r-card); padding: 18px 20px; display: flex; flex-direction: column; gap: 10px; }
.head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.head h2 { margin: 0 0 4px; font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.head-actions { display: flex; align-items: center; gap: 8px; }
.duration-select { width: 120px; }
.muted { margin: 0; color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.5; }
.small { font-size: var(--nk-fs-xs); }
.block { margin: 2px 0; }
.status-note { font-size: var(--nk-fs-sm); }
.unlock-list { display: flex; flex-direction: column; gap: 8px; }
.unlock-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 12px; border: 1px solid var(--nk-card-edge); border-radius: var(--nk-r-ctl); background: var(--nk-surface-2); }
.unlock-info { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.unlock-title-line { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: var(--nk-fs-sm); }
</style>
