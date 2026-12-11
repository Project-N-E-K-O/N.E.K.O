<template>
  <SettingCard
    :id="cardElementId('permissions')"
    v-loading="loading && !view"
    :title="w('cards.permissions')"
    :hint="w('permissions.hint')"
    class="permissions-tab"
  >
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon class="block" data-testid="permissions-error" />
    <template v-if="view">
      <el-alert
        v-if="view.unreadable"
        :title="t('power.runtime.permissions.unreadable')"
        type="warning"
        :closable="false"
        show-icon
        class="block"
        data-testid="permissions-unreadable"
      />
      <ConsoleFold
        v-for="(group, index) in groups"
        :key="group.id"
        :title="w(`permissions.groups.${group.id}`)"
        :hint="summary(group.rows)"
        :start-open="index === 0"
        :data-permission-group="group.id"
      >
        <SettingRow
          v-for="row in group.rows"
          :key="row.category"
          compact
          :name="t(`power.runtime.permissions.categories.${row.category}`)"
          :hint="row.mode === 'auto' ? w('permissions.autoIs', { mode: modeName(row.auto) }) : ''"
          :more="noteOf(row.category)"
          :more-label="w('more')"
          :data-category="row.category"
        >
          <el-select
            :model-value="row.mode"
            :disabled="view.unreadable || saving !== ''"
            :loading="saving === row.category"
            :aria-label="t(`power.runtime.permissions.categories.${row.category}`)"
            class="mode"
            :class="{ 'mode--deny': row.mode === 'deny' }"
            @change="(mode: PermissionMode) => change(row.category, mode)"
          >
            <el-option v-for="mode in view.modes" :key="mode" :value="mode" :label="modeName(mode)" />
          </el-select>
        </SettingRow>
      </ConsoleFold>
    </template>
    <template v-if="view" #foot>{{ t('power.runtime.permissions.fixed') }}</template>
  </SettingCard>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import ConsoleFold from '@/components/console/ConsoleFold.vue'
import SettingCard from '@/components/console/SettingCard.vue'
import SettingRow from '@/components/console/SettingRow.vue'
import { cardElementId } from '@/components/settings/cards'
import { useSettingsWords } from '@/components/settings/words'
import { consoleErrorCode, getPermissions, setPermission } from '@/api/console'
import type { PermissionMode, PermissionRow, PermissionsView } from '@/api/console'
import { describeConsoleError } from './powerFormat'

/**
 * The four groups the kinds of things are shown in, in order. They hold every kind the host shows here (the MCP
 * servers' one it leaves to their own card); a kind it adds later goes to a group of its own at the end.
 */
const GROUPS: ReadonlyArray<{ id: string; categories: readonly string[] }> = [
  { id: 'files', categories: ['workdir_files', 'outside_read', 'outside_write'] },
  { id: 'computer', categories: ['run_command', 'keyboard_mouse', 'browser', 'headless_browser'] },
  { id: 'code', categories: ['plugin_entry', 'other', 'plugin_run', 'github_pr'] },
  { id: 'crew', categories: ['open_session', 'open_beside', 'managed_delivery'] },
]
const { t, te } = useI18n()
const { w } = useSettingsWords()
const view = ref<PermissionsView | null>(null)
const loading = ref(false)
const saving = ref('')
const error = ref('')

const groups = computed(() => {
  const rows = view.value?.categories ?? []
  const known = new Set(GROUPS.flatMap((group) => group.categories))
  return [
    ...GROUPS.map((group) => ({
      id: group.id,
      rows: group.categories.map((category) => rows.find((row) => row.category === category)).filter((row) => !!row),
    })),
    { id: 'rest', rows: rows.filter((row) => !known.has(row.category)) },
  ].filter((group) => group.rows.length > 0)
})
const modeName = (mode: string) => t(`power.runtime.permissions.modes.${mode}`)
const noteOf = (category: string) => {
  const key = `power.runtime.permissions.notes.${category}`
  return te(key) ? t(key) : ''
}
/** What a folded group is set to: "4, 3 ask the first time, 1 every time". */
function summary(rows: PermissionRow[]): string {
  const counts = new Map<PermissionMode, number>()
  for (const row of rows) counts.set(row.mode, (counts.get(row.mode) ?? 0) + 1)
  if (counts.size === 1) return w('permissions.allSame', { count: rows.length, mode: modeName(rows[0]!.mode) })
  const parts = [...counts].map(([mode, count]) => w('permissions.some', { count, mode: modeName(mode) }))
  return w('permissions.mixed', { count: rows.length, parts: parts.join(w('listSeparator')) })
}

async function load() {
  loading.value = true
  try {
    view.value = await getPermissions()
    error.value = ''
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
  } finally {
    loading.value = false
  }
}

async function change(category: string, mode: PermissionMode) {
  if (!view.value) return
  saving.value = category
  try {
    view.value = await setPermission(category, mode, view.value.version)
    error.value = ''
  } catch (failure) {
    error.value = describeConsoleError(failure, t, te)
    // Changed in another window meanwhile: show what is there now, so the
    // user decides on that and not on what this page still showed.
    if (consoleErrorCode(failure) === 'stale') {
      try {
        view.value = await getPermissions()
      } catch {
        /* The message above stays. */
      }
    }
  } finally {
    saving.value = ''
  }
}

onMounted(() => void load())
defineExpose({ load })
</script>

<style scoped>
.block { margin: 8px 0; }
.mode { width: 148px; }
/* Longer words: cut short, "ask the first time" and "ask every time" would read alike. */
.mode:not(:lang(zh)):not(:lang(ja)):not(:lang(ko)) { width: 232px; }
.mode--deny :deep(.el-select__selected-item) { color: var(--nk-danger); }
</style>
