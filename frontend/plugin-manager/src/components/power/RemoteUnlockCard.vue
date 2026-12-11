<template>
  <SettingCard :id="cardElementId('remote')" v-loading="loading && !loaded" :title="w('cards.remote')" data-testid="remote-unlock-card">
    <template #hint><span data-testid="remote-unlock-warning">{{ w('remote.hint') }}</span></template>

    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="remote-unlock-error" />

    <SettingRow
      :name="w('remote.duration')"
      :hint="w('remote.durationHint')"
      :more="`${t('power.remoteUnlock.hint')} ${t('power.remoteUnlock.localOnlyWarning')}`"
      :more-label="w('more')"
    >
      <el-select
        v-model="durationHours"
        class="duration"
        :disabled="busy !== ''"
        :aria-label="w('remote.duration')"
        data-testid="remote-unlock-duration"
      >
        <el-option v-for="hours in DURATION_OPTIONS" :key="hours" :value="hours" :label="t('power.remoteUnlock.durationHours', { n: hours })" />
      </el-select>
      <el-button
        :loading="busy === 'revoke-all'"
        :disabled="busy !== '' || unlockedCount === 0"
        data-testid="remote-unlock-revoke-all"
        @click="revokeAll"
      >
        {{ t('power.remoteUnlock.revokeAll') }}
      </el-button>
      <template #below>
        <p v-if="note" class="note" role="status" data-testid="remote-unlock-note">{{ note }}</p>
      </template>
    </SettingRow>

    <ConsoleFold
      v-if="unlocks.length"
      :title="w('remote.categories')"
      :hint="w('remote.unlocked', { count: unlockedCount })"
      :start-open="unlockedCount > 0"
    >
      <div data-testid="remote-unlock-list">
        <SettingRow
          v-for="item in unlocks"
          :key="item.category"
          compact
          :name="categoryTitle(item.category)"
          :hint="categoryDesc(item.category)"
          :data-remote-unlock-category="item.category"
        >
          <template #below>
            <!-- Only one that is open says so: shut (this computer only) is what they all are otherwise. -->
            <p v-if="item.unlocked" class="state">
              <StateDot kind="wait" :text="t('power.remoteUnlock.statusUnlocked')" :data-testid="`remote-unlock-status-${item.category}`" />
              <span v-if="item.expires_at" :data-testid="`remote-unlock-expiry-${item.category}`">
                {{ t('power.remoteUnlock.expiresAt', { time: formatExpiry(item.expires_at) }) }}
              </span>
            </p>
          </template>
          <el-switch
            :model-value="item.unlocked"
            :loading="busy === `toggle:${item.category}`"
            :disabled="busy !== ''"
            :aria-label="categoryTitle(item.category)"
            :data-testid="`remote-unlock-switch-${item.category}`"
            @change="(val: string | number | boolean) => toggleCategory(item.category, val === true)"
          />
        </SettingRow>
      </div>
    </ConsoleFold>
  </SettingCard>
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
import ConsoleFold from '@/components/console/ConsoleFold.vue'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import StateDot from '@/components/console/StateDot.vue'
import { cardElementId } from '@/components/settings/cards'
import { useSettingsWords } from '@/components/settings/words'
import { describeConsoleError } from './powerFormat'

const DURATION_OPTIONS = [1, 4, 24, 72] as const
const MAX_TIMEOUT_MS = 2_147_483_647

const { t, te } = useI18n()
const { w } = useSettingsWords()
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
.block { margin: 8px 0; }
.duration { width: 132px; }
.state { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; margin: 4px 0 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.note { margin: 4px 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
</style>
