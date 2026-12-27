<template>
  <!-- One the host installed for the user: another version of it is fetched beside the one in use, and it is ours to remove.
       Of one that drives the program of the desktop app, only the small part is ours; the whole of it can be fetched instead.
       Where that app has it no more, the small part is here still, and all there is to do with it here is to remove it. -->
  <div class="mkind">
    <p v-if="fetching && (fetching.coming.value || fetching.failed.value || fetching.lost.value)" class="mkind__far" role="status" data-testid="kind-update-far"><LeftBar v-if="fetching.coming.value" :left="fetching.part.value ?? 0" /><span class="nk-num">{{ fetching.about.value }}</span></p>
    <div class="mkind__does">
      <button v-if="fetching?.coming.value" type="button" class="nk-btn nk-btn--ghost nk-btn--sm" data-testid="kind-update-cancel" :disabled="fetching.stopping.value" @click="fetching.stop()"><span>{{ t('kinds.fetch.cancel') }}</span></button>
      <button v-else-if="fetching && !fetching.here.value" type="button" class="nk-btn nk-btn--sm" :class="install?.adapter && !install.update ? 'nk-btn--ghost' : 'nk-btn--secondary'" data-testid="kind-update" :title="size" @click="fetching.start()"><span>{{ label }}</span></button>
      <button type="button" class="nk-btn nk-btn--ghost nk-btn--sm" :disabled="!!row.sessions || !!fetching?.coming.value" :title="row.sessions ? t('kinds.fetch.inUse') : undefined" data-testid="kind-uninstall" @click="asking = true"><span>{{ t(removes) }}</span></button>
    </div>
  </div>
  <el-dialog v-model="asking" :title="t(`${removes}Title`, { name })" width="460px" append-to-body>
    <p class="mkind__text">{{ t(`${removes}About`) }}</p>
    <template #footer>
      <el-button text @click="asking = false">{{ tt('common.cancel') }}</el-button>
      <el-button type="danger" round :loading="busy" data-testid="kind-uninstall-confirm" @click="remove">{{ t(removes) }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { consoleErrorCode } from '@/api/console'
import { describeConsoleError, formatBytes } from '@/components/power/powerFormat'
import LeftBar from '../components/LeftBar.vue'
import { readInstall, uninstallKind } from '../summon/client'
import { useFetching } from '../summon/fetching'
import type { Way } from '../summon/fetching'
import type { KindRow } from '../summon/kindRow'
import { useWords } from '../words'

const props = defineProps<{ row: KindRow; /** What it is called. */ name: string }>()
const emit = defineEmits<{ changed: [] }>()
const { t } = useWords()
const { t: tt, te } = useI18n()
const install = props.row.installation?.install
// Of the small part a newer one comes first; where there is none, the whole of it can be had in its place.
const way: Way = install?.adapter && install.update ? 'desktop' : 'whole'
// Only where there is another one: nothing is asked for otherwise.
const fetching = install?.update || (install?.adapter && install.installed) || (props.row.installing && props.row.managed) ? useFetching(props.row.name, () => emit('changed'), way) : null
const download = formatBytes(way === 'desktop' ? install?.desktop?.download_bytes : install?.download_bytes)
const size = computed(() => (way === 'whole' && install?.download_bytes ? t('kinds.fetch.size', { download, installed: formatBytes(install.unpacked_bytes) }) : undefined))
const label = computed(() => {
  if (fetching?.failed.value || fetching?.lost.value) return t('kinds.fetch.again')
  if (way === 'desktop') return t('kinds.fetch.updateAdapter', { download })
  return install?.adapter ? t('kinds.fetch.whole', { download }) : t('kinds.fetch.update', { version: install?.version ?? '' })
})
/** What is ours of it is said by its name: next to the user's desktop app a plain "uninstall" is read as being about that. */
const removes = install?.adapter ? 'kinds.fetch.removeAdapter' : 'kinds.fetch.remove'
const asking = ref(false)
const busy = ref(false)
const REFUSED: Record<string, string> = { runtime_in_use: 'kinds.fetch.inUse', runtime_install_busy: 'kinds.fetch.removeBusy' }
async function remove() {
  busy.value = true
  try {
    // The small part was asked about: what another window put in its place since is not to go with it.
    if (install?.adapter && !(await readInstall(props.row.name)).install?.adapter) {
      asking.value = false
      return emit('changed')
    }
    await uninstallKind(props.row.name)
    asking.value = false
    emit('changed')
  } catch (error) {
    const known = REFUSED[consoleErrorCode(error) ?? '']
    ElMessage.error(known ? t(known) : describeConsoleError(error, tt, te))
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
/* The two side by side in Chinese: what sticks out is the empty edge of a button. */
.mkind { margin: 10px -6px 0 8px; }
.mkind__far { --left-w: 96px; display: flex; align-items: center; gap: 12px; margin: 0 0 8px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.mkind__far .left { flex: none; }
.mkind__does { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.mkind__text { margin: 0; color: var(--nk-ink); line-height: 1.7; }
</style>
