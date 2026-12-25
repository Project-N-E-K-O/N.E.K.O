<template>
  <!-- DeepSeek Harness is ours to install, so it is ours to remove. Not while somebody works in it. -->
  <button type="button" class="nk-btn nk-btn--ghost nk-btn--sm dshr" :disabled="!!row.sessions" :title="row.sessions ? tt('power.runtime.dsh.inUse') : undefined" data-testid="dsh-uninstall" @click="ask"><span>{{ tt('power.runtime.dsh.uninstall') }}</span></button>
  <el-dialog v-model="asking" :title="tt('power.runtime.dsh.uninstallTitle')" width="460px" append-to-body>
    <p class="dshr__text">{{ tt('power.runtime.dsh.uninstallText') }}</p>
    <el-checkbox v-model="purge" class="dshr__purge" data-testid="dsh-purge">{{ tt('power.runtime.dsh.purge') }}</el-checkbox>
    <template #footer>
      <el-button text @click="asking = false">{{ tt('common.cancel') }}</el-button>
      <el-button type="danger" round :loading="busy" data-testid="dsh-uninstall-confirm" @click="remove">{{ tt('power.runtime.dsh.uninstall') }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { uninstallDsh } from '@/api/console'
import { describeConsoleError } from '@/components/power/powerFormat'
import type { KindRow } from '../summon/kindRow'

defineProps<{ row: KindRow }>()
const emit = defineEmits<{ gone: [] }>()
const { t: tt, te } = useI18n()
const asking = ref(false)
const purge = ref(false)
const busy = ref(false)
function ask() {
  // Its records go only when that is said anew each time.
  purge.value = false
  asking.value = true
}
async function remove() {
  busy.value = true
  try {
    await uninstallDsh(purge.value)
    asking.value = false
    emit('gone')
  } catch (error) {
    ElMessage.error(describeConsoleError(error, tt, te))
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.dshr { margin: 10px 0 0 8px; }
.dshr__text { margin: 0 0 14px; color: var(--nk-ink); line-height: 1.7; }
.dshr__purge { height: auto; white-space: normal; }
</style>
