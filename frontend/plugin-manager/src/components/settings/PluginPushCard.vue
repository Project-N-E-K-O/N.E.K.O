<template>
  <SettingCard :id="cardElementId('pushes')" :title="w('cards.pushes')">
    <el-alert v-if="failure" :title="failure" type="error" :closable="false" show-icon class="block" data-testid="pushes-error" />
    <template v-if="scope">
      <SettingRow :name="w('pushes.own')" :hint="w('pushes.ownHint')" :more="w('pushes.ownMore')" :more-label="w('more')">
        <el-switch
          :model-value="scope.own_tools_only"
          :disabled="saving"
          :aria-label="w('pushes.own')"
          data-testid="pushes-own"
          @change="(value: string | number | boolean) => save({ own_tools_only: value === true })"
        />
      </SettingRow>
      <SettingRow v-if="scope.own_tools_only" :name="w('pushes.exempt')" :hint="scope.exempt ? w('pushes.exemptHint') : w('pushes.exemptUnread')">
        <el-select
          v-if="scope.exempt"
          :model-value="scope.exempt"
          multiple
          filterable
          collapse-tags
          collapse-tags-tooltip
          class="pick"
          :disabled="saving"
          :placeholder="w('pushes.exemptNone')"
          :aria-label="w('pushes.exempt')"
          data-testid="pushes-exempt"
          @update:model-value="pick"
        >
          <el-option v-for="plugin in choices" :key="plugin.id" :value="plugin.id" :label="plugin.name" />
        </el-select>
      </SettingRow>
    </template>
  </SettingCard>
</template>

<script setup lang="ts">
/** Whether what a plugin pushes may make her use more than that plugin's own tools, and which plugins it may for. */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { consoleErrorCode } from '@/api/console'
import { changePushToolScope, getPushToolScope } from '@/api/pluginPush'
import type { PushToolScope } from '@/api/pluginPush'
import { describeConsoleError } from '@/components/power/powerFormat'
import { usePluginStore } from '@/stores/plugin'
import { cardElementId } from './cards'
import { useSettingsWords } from './words'

const { t, te } = useI18n()
const { w } = useSettingsWords()
const store = usePluginStore()
const scope = ref<PushToolScope | null>(null)
const saving = ref(false)
const failure = ref('')

// One that is exempt and not installed (any more) is still listed: it can be taken off.
const choices = computed(() => {
  const installed = store.pluginSummariesWithStatus.map((plugin) => ({ id: plugin.id, name: plugin.name || plugin.id }))
  const known = new Set(installed.map((plugin) => plugin.id))
  const gone = (scope.value?.exempt ?? []).filter((id) => !known.has(id)).map((id) => ({ id, name: id }))
  return [...installed, ...gone].sort((a, b) => a.name.localeCompare(b.name))
})

function pick(ids: string[]) {
  const now = scope.value?.exempt ?? []
  return save({ add: ids.filter((id) => !now.includes(id)), remove: now.filter((id) => !ids.includes(id)) })
}

async function save(change: Parameters<typeof changePushToolScope>[0]) {
  if (!scope.value || saving.value) return
  saving.value = true
  try {
    scope.value = await changePushToolScope(change)
    failure.value = ''
  } catch (error) {
    failure.value = w(consoleErrorCode(error) === 'PLUGIN_PERMISSION_SOURCE_UNKNOWN' ? 'pushes.sourceUnknown' : 'pushes.failed')
    // Part of a change of several may be in force: show what the host has.
    try { scope.value = await getPushToolScope() } catch { /* stays as it was */ }
  } finally {
    saving.value = false
  }
}

onMounted(async () => {
  if (!store.pluginSummariesWithStatus.length) void store.ensurePluginSummaries().catch(() => {})
  try {
    scope.value = await getPushToolScope()
  } catch (error) {
    failure.value = describeConsoleError(error, t, te)
  }
})
</script>

<style scoped>
.block { margin: 8px 0; }
.pick { width: 240px; max-width: 100%; }
</style>
