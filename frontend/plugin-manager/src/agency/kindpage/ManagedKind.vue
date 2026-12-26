<template>
  <!-- One the host installed for the user: another version of it is fetched beside the one in use, and it is ours to remove. -->
  <div class="mkind">
    <p v-if="fetching && (fetching.coming.value || fetching.failed.value || fetching.lost.value)" class="mkind__far" role="status" data-testid="kind-update-far"><LeftBar v-if="fetching.coming.value" :left="fetching.part.value ?? 0" /><span class="nk-num">{{ fetching.about.value }}</span></p>
    <div class="mkind__does">
      <button v-if="fetching?.coming.value" type="button" class="nk-btn nk-btn--ghost nk-btn--sm" data-testid="kind-update-cancel" :disabled="fetching.stopping.value" @click="fetching.stop()"><span>{{ t('kinds.fetch.cancel') }}</span></button>
      <button v-else-if="fetching && !fetching.here.value" type="button" class="nk-btn nk-btn--secondary nk-btn--sm" data-testid="kind-update" :title="size" @click="fetching.start()"><span>{{ t(fetching.failed.value || fetching.lost.value ? 'kinds.fetch.again' : 'kinds.fetch.update', { version: next }) }}</span></button>
      <button type="button" class="nk-btn nk-btn--ghost nk-btn--sm" :disabled="!!row.sessions || !!fetching?.coming.value" :title="row.sessions ? t('kinds.fetch.inUse') : undefined" data-testid="kind-uninstall" @click="asking = true"><span>{{ t('kinds.fetch.remove') }}</span></button>
    </div>
  </div>
  <el-dialog v-model="asking" :title="t('kinds.fetch.removeTitle', { name })" width="460px" append-to-body>
    <p class="mkind__text">{{ t('kinds.fetch.removeAbout') }}</p>
    <template #footer>
      <el-button text @click="asking = false">{{ tt('common.cancel') }}</el-button>
      <el-button type="danger" round :loading="busy" data-testid="kind-uninstall-confirm" @click="remove">{{ t('kinds.fetch.remove') }}</el-button>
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
import { uninstallKind } from '../summon/client'
import { useFetching } from '../summon/fetching'
import type { KindRow } from '../summon/kindRow'
import { useWords } from '../words'

const props = defineProps<{ row: KindRow; /** What it is called. */ name: string }>()
const emit = defineEmits<{ changed: [] }>()
const { t } = useWords()
const { t: tt, te } = useI18n()
const install = props.row.installation?.install
// Only where there is another one: nothing is asked for otherwise.
const fetching = install?.update || props.row.installing ? useFetching(props.row.name, () => emit('changed')) : null
const next = install?.version ?? ''
const size = computed(() => (install?.download_bytes ? t('kinds.fetch.size', { download: formatBytes(install.download_bytes), installed: formatBytes(install.unpacked_bytes) }) : undefined))
const asking = ref(false)
const busy = ref(false)
const REFUSED: Record<string, string> = { runtime_in_use: 'kinds.fetch.inUse', runtime_install_busy: 'kinds.fetch.removeBusy' }
async function remove() {
  busy.value = true
  try {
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
.mkind { margin: 10px 8px 0; }
.mkind__far { --left-w: 96px; display: flex; align-items: center; gap: 12px; margin: 0 0 8px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.mkind__far .left { flex: none; }
.mkind__does { display: flex; align-items: center; gap: 8px; }
.mkind__text { margin: 0; color: var(--nk-ink); line-height: 1.7; }
</style>
