<template>
  <p v-if="denied" class="legacy-consent" data-test="legacy-consent">
    <span class="legacy-consent__title">{{ t('pluginConsent.decision.denied') }}</span>
    <span class="legacy-consent__desc">{{ t('pluginConsent.banner.deniedDesc') }}</span>
    <el-button size="small" :loading="busy" :disabled="busy" data-test="legacy-revoke" @click="revoke">
      {{ t('pluginConsent.revokeDecision') }}
    </el-button>
  </p>
</template>

<script setup lang="ts">
/**
 * An earlier plugin-wide "deny", shown as one line above the permission tab
 * with a way to withdraw it. Nothing else of the earlier decision is shown.
 */
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { messageKeyReady } from '@/i18n'
import { ElMessage } from 'element-plus'
import { getPluginConsent, revokePluginConsent, type PluginConsent } from '@/api/pluginConsent'
import { consentSaveErrorKey } from '@/utils/pluginCapabilities'

const props = defineProps<{ pluginId: string }>()
const emit = defineEmits<{ changed: [] }>()
const { t } = useI18n()
const record = ref<PluginConsent | null>(null)
const busy = ref(false)
const denied = computed(() => record.value?.decision === 'denied')
let sequence = 0

async function load() {
  const seq = ++sequence
  const id = props.pluginId
  try {
    const next = await getPluginConsent(id)
    if (seq === sequence) record.value = next
  } catch {
    // The tab works without it; the line just stays hidden.
    if (seq === sequence) record.value = null
  }
}
watch(() => props.pluginId, () => void load(), { immediate: true })

async function revoke() {
  busy.value = true
  try {
    const next = await revokePluginConsent(props.pluginId)
    sequence++
    record.value = next
  } catch (error) {
    // Not awaited: the handler goes on; the toast waits for its on-demand words.
    void messageKeyReady(consentSaveErrorKey(error)).then((key) => ElMessage.error(t(key)))
    void load()
  } finally {
    busy.value = false
    emit('changed')
  }
}
</script>

<style scoped>
/* One line of words with a small dot, not a banner. */
.legacy-consent { display: flex; align-items: center; flex-wrap: wrap; gap: 6px var(--nk-s-3); margin: var(--nk-s-3) 0 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.legacy-consent::before { content: ""; flex: none; width: 8px; height: 8px; border-radius: 50%; background: var(--nk-danger); }
.legacy-consent__title { color: var(--nk-danger); font-weight: 500; }
</style>
