<template>
  <!-- The Installed tab's buttons in the page head: a light filter by state, the search, and "more". -->
  <div class="installed-head" data-testid="installed-head-actions">
    <el-select
      v-model="installedView.filter"
      class="installed-head__filter"
      popper-class="installed-head__filter-popper"
      :aria-label="w('installed.filterLabel')"
      data-testid="installed-filter"
      data-yui-guide-id="plugin-list-filter"
    >
      <template #prefix><span class="installed-head__filter-lead">{{ w('installed.filterLabel') }}</span></template>
      <el-option
        v-for="filter in INSTALLED_FILTERS"
        :key="filter"
        :value="filter"
        :label="w(`installed.filter.${filter}`)"
        :data-filter="filter"
      />
    </el-select>
    <el-input
      v-model="installedView.query"
      class="installed-head__search"
      clearable
      :placeholder="w('installed.search')"
      :aria-label="w('installed.search')"
      data-testid="installed-search"
      data-yui-guide-id="plugin-list-filter-input"
    >
      <template #prefix><ConsoleIcon name="search" class="installed-head__search-icon" /></template>
    </el-input>
    <ActionMenu
      :items="items"
      :label="w('installed.more')"
      testid="plugin-list-more-actions"
      @select="onSelect"
    />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import ActionMenu, { type ActionMenuItem } from '@/components/console/ActionMenu.vue'
import ConsoleIcon from '@/components/console/ConsoleIcon.vue'
import { usePluginStore } from '@/stores/plugin'
import { usePluginUpdatesStore } from '@/stores/pluginUpdates'
import { INSTALLED_FILTERS, installedView, refreshInstalled, reloadAllPlugins } from './installedView'
import { usePluginConsoleWords } from './words'

const { t } = useI18n()
const { w } = usePluginConsoleWords()
const pluginStore = usePluginStore()
const updates = usePluginUpdatesStore()

const anyRunning = computed(() => pluginStore.pluginSummariesWithStatus.some((plugin) => plugin.status === 'running'))

const items = computed<ActionMenuItem[]>(() => [
  { id: 'checkUpdates', label: updates.checking ? w('installed.menu.checking') : w('installed.menu.checkUpdates'), icon: 'update', disabled: updates.busy },
  { id: 'import', label: installedView.importing ? w('installed.menu.importing') : w('installed.menu.import'), icon: 'import', disabled: installedView.importing },
  { id: 'refresh', label: w('installed.menu.refresh'), icon: 'refresh', disabled: installedView.pending > 0 },
  { id: 'reloadAll', label: w('installed.menu.reloadAll'), icon: 'reloadAll', disabled: installedView.reloadingAll || !anyRunning.value },
  // Until the settings and the developer center take them over: kept here so nothing is lost on the way.
  { id: 'mirror', label: w('installed.menu.mirror'), icon: 'globe', note: w('installed.menu.later'), divided: true },
  { id: 'packages', label: w('installed.menu.packages'), icon: 'box', note: w('installed.menu.later') },
])

function onSelect(id: string) {
  switch (id) {
    case 'checkUpdates':
      // Opens the list of updates and checks again: it always answers, even with "nothing to update".
      void updates.openFromButton()
      return
    case 'import':
      if (!installedView.importing) installedView.importOpen = true
      return
    case 'refresh':
      void refreshInstalled('full', t)
      return
    case 'reloadAll':
      void reloadAllPlugins(t)
      return
    case 'mirror':
    case 'packages':
      installedView.drawer = id
      return
  }
}
</script>

<style scoped>
/* In a narrow window the buttons wrap onto a second line instead of squeezing the search away. */
.installed-head { display: flex; align-items: center; flex-wrap: wrap; justify-content: flex-end; gap: var(--nk-s-3); min-width: 0; }
/* A quiet select: no frame at rest, only when pointed at or open. */
.installed-head__filter { width: 168px; flex: none; }
.installed-head__filter :deep(.el-select__wrapper) { box-shadow: none; background: transparent; }
.installed-head__filter :deep(.el-select__wrapper:hover),
.installed-head__filter :deep(.el-select__wrapper.is-focused) { box-shadow: 0 0 0 var(--nk-stroke, 1px) var(--nk-primary) inset; background: var(--nk-surface-solid); }
.installed-head__filter-lead { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.installed-head__search { flex: 0 1 240px; min-width: 150px; }
.installed-head__search-icon { font-size: 16px; color: var(--nk-ink-3); }
</style>
