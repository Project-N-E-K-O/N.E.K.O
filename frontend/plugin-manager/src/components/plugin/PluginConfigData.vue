<template>
  <!-- A plugin's configuration as data: what the host resolves now, and what the profile sets.
       Secrets are covered in both. (What edits not saved yet would make of it: the editor's review.) -->
  <el-dialog
    :model-value="visible"
    :title="t('plugins.configUi.configData')"
    width="min(900px, 94vw)"
    append-to-body
    data-testid="config-data"
    @update:model-value="emit('update:visible', $event)"
  >
    <div class="config-meta">
      <p v-if="configPath">
        <strong>{{ t('plugins.configPath') }}</strong
        ><code>{{ configPath }}</code>
      </p>
      <p v-if="lastModified">{{ t('plugins.lastModified') }}: {{ lastModified }}</p>
      <p v-if="selected">{{ t('plugins.profiles') }}: {{ selected }}</p>
    </div>
    <p class="data-hint">{{ t('plugins.configUi.dataHint') }}</p>
    <p v-if="error || current?.error" class="data-error" role="alert">{{ error || current?.error }}</p>
    <SectionTabs v-model="tab" :items="tabs" :label="t('plugins.configUi.configData')" :id-prefix="prefix" />
    <pre :id="`${prefix}-panel`" class="config-json" role="tabpanel" tabindex="0">{{ loading && !ready ? t('common.loading') : json }}</pre>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, toRef, useId, watch } from 'vue'
import SectionTabs from '@/components/console/SectionTabs.vue'
import { useConfigEditorI18n } from '@/composables/useConfigEditorI18n'
import { usePluginConfigDrafts } from '@/composables/usePluginConfigDrafts'
import { redactConfigSecrets } from './configEditorSchema'

const props = defineProps<{ pluginId: string; visible: boolean }>()
const emit = defineEmits<{ 'update:visible': [visible: boolean] }>()
const { t } = useConfigEditorI18n()
const prefix = useId()
const { schema, effective, selected, current, loading, ready, error, configPath, lastModified, loadAll } = usePluginConfigDrafts(toRef(props, 'pluginId'))

const tab = ref('effective')
const tabs = computed(() => [
  { id: 'effective', label: t('plugins.configUi.resolvedConfig') },
  { id: 'overlay', label: t('plugins.configUi.draftOverlay') },
])
// Opened again: what is stored may have changed meanwhile.
watch(() => props.visible, (visible, was) => { if (visible && !was && !loading.value) void loadAll(true) })

const json = computed(() => {
  const value = tab.value === 'effective' ? effective.value : current.value?.original ?? {}
  return JSON.stringify(redactConfigSecrets(value, schema.value), null, 2)
})
</script>

<style scoped>
.config-meta, .data-hint { color: var(--nk-ink-2); font-size: var(--nk-fs-xs); }
.config-meta p { margin: 0 0 4px; }
.config-meta strong { margin-inline-end: 10px; }
.config-meta code { font-family: var(--nk-font-mono); letter-spacing: 0; overflow-wrap: anywhere; }
.data-error { color: var(--nk-danger); font-size: var(--nk-fs-sm); }
.config-json {
  margin: var(--nk-s-4) 0 0; padding: var(--nk-s-4); border-radius: var(--nk-r-ctl); background: var(--nk-surface-sunken); max-height: 50vh; overflow: auto;
  font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); line-height: 1.6; letter-spacing: 0; color: var(--nk-ink); white-space: pre;
}
</style>
