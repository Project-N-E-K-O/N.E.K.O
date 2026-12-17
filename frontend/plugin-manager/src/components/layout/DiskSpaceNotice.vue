<template>
  <MotionTransition preset="quiet">
    <div v-if="worst" class="disk-notice" :role="blocked ? 'alert' : 'status'" data-testid="disk-notice" :data-level="worst.level">
      <div class="disk-notice__inner nk-accent-card" :class="blocked ? 'nk-accent-card--danger' : 'nk-accent-card--warn'">
        <p class="disk-notice__words">
          <span class="disk-notice__lead" :class="{ 'disk-notice__lead--blocked': blocked }">{{ w('disk.lead', values) }}</span>
          <span>{{ w(meaning, values) }}</span>
        </p>
        <!-- Only where cleaning up helps: what NekoPower keeps is on the disk its data is on. -->
        <el-button v-if="worst.data" size="small" data-testid="disk-notice-clean" @click="clean">{{ w('disk.clean') }}</el-button>
      </div>
    </div>
  </MotionTransition>
</template>

<script setup lang="ts">
/**
 * Says that a disk NekoPower works on is nearly full, over every page: with little room left, that new
 * tasks will be turned down; with too little, that they are. How much is too little is the service's
 * to say. Nothing is asked for while NekoPower is off, which has no tasks to turn down.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { getDiskSpace } from '@/api/console'
import type { DiskSpace, LowDisk } from '@/api/console'
import { cardLocation } from '@/components/settings/cards'
import { diskSpaceChanges } from '@/composables/diskSpaceSignal'
import { powerEnabled } from '@/composables/usePowerState'
import { usePageWords } from '@/i18n/pageWords'
import MotionTransition from '@/motion/MotionTransition.vue'
import enUS from '@/i18n/disk-space/en-US'
import es from '@/i18n/disk-space/es'
import ja from '@/i18n/disk-space/ja'
import ko from '@/i18n/disk-space/ko'
import pt from '@/i18n/disk-space/pt'
import ru from '@/i18n/disk-space/ru'
import zhCN from '@/i18n/disk-space/zh-CN'
import zhTW from '@/i18n/disk-space/zh-TW'

// How often the disks are looked at again, in milliseconds.
const READ_MS = 60_000
const GIB = 1024 ** 3

const w = usePageWords({ 'zh-CN': zhCN, 'zh-TW': zhTW, 'en-US': enUS, ja, ko, es, pt, ru })
const router = useRouter()
const space = ref<DiskSpace | null>(null)

/** The disk that matters most: one that holds work up, and of those the one every task needs. */
const worst = computed<LowDisk | null>(() => {
  // (Not while it could not be read just now: what was read before stands.)
  if (powerEnabled.value === false) return null
  const weight = (disk: LowDisk) => (disk.level === 'blocked' ? 2 : 0) + (disk.data ? 1 : 0)
  return [...(space.value?.disks ?? [])].sort((a, b) => weight(b) - weight(a))[0] ?? null
})
const blocked = computed(() => worst.value?.level === 'blocked')
const meaning = computed(() =>
  `disk.${blocked.value ? 'blocked' : 'low'}${worst.value?.data ? 'Data' : 'Project'}`)
const values = computed(() => ({
  disk: worst.value?.disk ?? '',
  // Rounded down: "3.0 GB left" under a limit of 3 GB would read as enough.
  free: `${(Math.floor(((worst.value?.free ?? 0) / GIB) * 10) / 10).toFixed(1)} GB`,
  needed: `${(space.value?.block_bytes ?? 0) / GIB} GB`,
}))

let asked = 0
async function read() {
  const mine = ++asked
  try {
    const answer = await getDiskSpace()
    if (mine === asked) space.value = answer
  } catch {
    // What was read before stands; a service without this route has nothing to show.
  }
}
function readIfShown() {
  if (powerEnabled.value === true && !document.hidden) void read()
}

async function clean() {
  const to = cardLocation('storage')
  const at = router.currentRoute.value
  if (at.path !== to.path || at.hash !== to.hash) return void router.push(to)
  // There already, scrolled away from it perhaps: the page goes to the card its address names when
  // that changes, and the same address once more is no change.
  await router.replace({ path: to.path })
  await nextTick()
  await router.replace(to)
}

let timer: ReturnType<typeof setInterval> | null = null
watch([powerEnabled, diskSpaceChanges], readIfShown)
onMounted(() => {
  readIfShown()
  timer = setInterval(readIfShown, READ_MS)
  document.addEventListener('visibilitychange', readIfShown)
})
onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
  document.removeEventListener('visibilitychange', readIfShown)
})
</script>

<style scoped>
/* On the stage the pages are laid out on, so that its edges are theirs. */
.disk-notice { flex-shrink: 0; width: 100%; max-width: var(--console-stage-w); box-sizing: border-box; margin-inline: auto; padding: var(--nk-s-4) var(--console-gutter) 0; }
.disk-notice__inner { display: flex; align-items: center; gap: var(--nk-s-5); padding: var(--nk-s-3) var(--nk-s-4) var(--nk-s-3) var(--nk-s-5); border-radius: var(--nk-r-ctl); }
.disk-notice__words { flex: 1; min-width: 0; display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px var(--nk-s-3); margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.disk-notice__lead { color: var(--nk-ink); font-weight: 500; }
.disk-notice__lead--blocked { color: var(--nk-danger); }
.disk-notice__inner > .el-button { flex: none; }
</style>
