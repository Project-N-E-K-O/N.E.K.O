<template>
  <div
    class="package-manager"
    :class="{ 'package-manager--embedded nk-card': embedded }"
    data-yui-guide-id="package-manager-root"
  >
    <div
      class="main-grid"
      :class="{ 'main-grid--embedded': embedded }"
      data-yui-guide-id="package-manager-grid"
    >
      <PluginSelectorPanel
        v-if="!embedded"
        :loading="pluginsLoading"
        :total-count="selectablePlugins.length"
        :selected-count="selectedPluginIds.length"
        :plugin-filter="pluginFilter"
        :selected-types="selectedTypes"
        :layout-mode="layoutMode"
        :plugin-count="pluginCount"
        :adapter-count="adapterCount"
        :filtered-pure-plugins="filteredPurePlugins"
        :filtered-adapters="filteredAdapters"
        :selected-plugin-ids="selectedPluginIds"
        @refresh="refreshPluginSources"
        @select-all-visible="selectAllVisible"
        @clear-selection="clearSelection"
        @toggle-plugin="togglePlugin"
        @update:plugin-filter="pluginFilter = $event"
        @update:selected-types="selectedTypes = $event"
        @update:layout-mode="layoutMode = $event"
      />

      <div
        class="pkg-workspace"
        :class="{ 'pkg-workspace--standalone nk-card': !embedded }"
        data-yui-guide-id="package-manager-content"
      >
        <header
          class="pkg-header"
          data-yui-guide-id="package-manager-heading"
        >
          <div class="pkg-header__copy">
            <h2 class="pkg-header__title">{{ t('packageManager.title') }}</h2>
            <p
              class="pkg-summary-line"
              data-yui-guide-id="package-manager-selection-summary"
            >
              <template v-if="embedded">
                <span>
                  {{ t('packageManager.summarySelected') }}
                  <span class="pkg-summary-line__num">{{ selectedPluginIds.length }}</span>
                </span>
                <span class="pkg-summary-line__sep" aria-hidden="true">·</span>
                <span>
                  {{ t('packageManager.summaryBuildable') }}
                  <span class="pkg-summary-line__num">{{ selectablePlugins.length }}</span>
                </span>
                <span class="pkg-summary-line__sep" aria-hidden="true">·</span>
              </template>
              <span>
                {{ t('packageManager.summaryTargets') }}
                <span class="pkg-summary-line__num">{{ resolvedBuildTargets.length }}</span>
              </span>
            </p>
          </div>

          <div
            class="pkg-header__actions"
            data-yui-guide-id="package-manager-toolbar"
          >
            <el-button size="small" class="history-button" @click="openResultDialog">
              <span>{{ t('packageManager.history') }}</span>
              <span v-if="resultHistory.length > 0" class="history-count">
                {{ resultHistory.length }}
              </span>
            </el-button>
            <el-button
              v-if="embedded"
              text
              circle
              :aria-label="t('common.close')"
              @click="$emit('close')"
            >
              <el-icon><XIcon /></el-icon>
            </el-button>
          </div>
        </header>

        <section
          class="pkg-operations"
          data-yui-guide-id="package-manager-operations"
        >
          <el-tabs v-model="activeTab" stretch class="pkg-tabs">
            <el-tab-pane :label="t('packageManager.tabBuild')" name="build">
              <el-form label-position="top" class="pkg-form">
                <el-form-item :label="t('packageManager.buildMode')">
                  <el-radio-group v-model="buildMode" class="wb-segmented">
                    <el-radio-button label="selected">
                      {{ t('packageManager.modeSelected') }}
                    </el-radio-button>
                    <el-radio-button label="single">
                      {{ t('packageManager.modeSingle') }}
                    </el-radio-button>
                    <el-radio-button label="bundle">
                      {{ t('packageManager.modeBundle') }}
                    </el-radio-button>
                    <el-radio-button label="all">
                      {{ t('packageManager.modeAll') }}
                    </el-radio-button>
                  </el-radio-group>
                </el-form-item>

                <el-form-item
                  v-if="buildMode === 'single'"
                  :label="t('packageManager.plugin')"
                >
                  <el-select
                    v-model="buildForm.plugin"
                    :placeholder="t('packageManager.selectPlugin')"
                    clearable
                    filterable
                  >
                    <el-option
                      v-for="plugin in selectablePlugins"
                      :key="plugin.id"
                      :label="plugin.displayName || plugin.name"
                      :value="plugin.id"
                    />
                  </el-select>
                </el-form-item>

                <template v-if="buildMode === 'bundle'">
                  <el-form-item :label="t('packageManager.bundleId')">
                    <el-input
                      v-model="buildForm.bundle_id"
                      :placeholder="t('packageManager.bundleIdPlaceholder')"
                    />
                  </el-form-item>

                  <el-form-item :label="t('packageManager.bundleName')">
                    <el-input
                      v-model="buildForm.package_name"
                      :placeholder="t('packageManager.bundleNamePlaceholder')"
                    />
                  </el-form-item>

                  <el-form-item :label="t('packageManager.bundleDesc')">
                    <el-input
                      v-model="buildForm.package_description"
                      type="textarea"
                      :rows="2"
                      :placeholder="t('packageManager.optional')"
                    />
                  </el-form-item>

                  <el-form-item :label="t('packageManager.bundleVersion')">
                    <el-input
                      v-model="buildForm.version"
                      :placeholder="t('packageManager.bundleVersionPlaceholder')"
                    />
                  </el-form-item>
                </template>

                <details class="pkg-advanced">
                  <summary class="pkg-advanced__summary">
                    <NekoIcon :icon="iconChevDown" class="pkg-advanced__caret" />
                    <span class="nk-capbox">{{ t('packageManager.advancedOptions') }}</span>
                  </summary>
                  <div class="pkg-advanced__body">
                    <el-form-item :label="t('packageManager.outputDir')">
                      <el-input
                        v-model="buildForm.target_dir"
                        :placeholder="t('packageManager.outputDirPlaceholder')"
                      />
                    </el-form-item>

                    <div class="pkg-switch-row">
                      <div class="pkg-switch-row__copy">
                        <span class="pkg-switch-row__label">
                          {{ t('packageManager.keepTempDir') }}
                        </span>
                        <span class="pkg-switch-row__hint">
                          {{ t('packageManager.keepTempDirHint') }}
                        </span>
                      </div>
                      <el-switch
                        v-model="buildForm.keep_staging"
                        :aria-label="t('packageManager.keepTempDir')"
                      />
                    </div>
                  </div>
                </details>

                <div class="action-row">
                  <el-button
                    type="primary"
                    :plain="embedded"
                    :loading="building"
                    @click="handleBuild"
                  >
                    {{ t('packageManager.runBuild') }}
                  </el-button>
                  <span class="action-row__note">
                    {{ t('packageManager.buildTargetHint', { count: resolvedBuildTargets.length }) }}
                  </span>
                </div>
              </el-form>
            </el-tab-pane>

            <el-tab-pane :label="t('packageManager.tabInspect')" name="inspect" lazy>
              <el-form label-position="top" class="pkg-form">
                <el-form-item :label="t('packageManager.packagePathOrName')">
                  <el-input
                    v-model="packageRef.package"
                    :placeholder="t('packageManager.packageExample')"
                  />
                </el-form-item>

                <div class="action-row">
                  <el-button :loading="inspecting" @click="handleInspect">
                    {{ t('packageManager.inspectPackage') }}
                  </el-button>
                  <el-button type="primary" plain :loading="verifying" @click="handleVerify">
                    {{ t('packageManager.verifyPackage') }}
                  </el-button>
                </div>
              </el-form>
            </el-tab-pane>

            <el-tab-pane :label="t('packageManager.tabInstall')" name="install" lazy>
              <el-form label-position="top" class="pkg-form">
                <el-form-item :label="t('packageManager.packagePath')">
                  <el-input
                    v-model="installForm.package"
                    :placeholder="t('packageManager.packageExample')"
                  />
                </el-form-item>

                <el-form-item :label="t('packageManager.pluginsDir')">
                  <el-input
                    v-model="installForm.plugins_root"
                    :placeholder="t('packageManager.pluginsDirPlaceholder')"
                  />
                </el-form-item>

                <p class="install-safety-note">
                  {{ t('package.install.safeUpgradeHint') }}
                </p>

                <div class="action-row">
                  <el-button
                    type="primary"
                    :plain="embedded"
                    :loading="installing"
                    @click="handleInstall"
                  >
                    {{ t('packageManager.runInstall') }}
                  </el-button>
                </div>
              </el-form>
            </el-tab-pane>

            <el-tab-pane :label="t('packageManager.tabAnalyze')" name="analyze" lazy>
              <el-form label-position="top" class="pkg-form">
                <el-form-item :label="t('packageManager.pluginList')">
                  <el-select
                    v-model="analyzeForm.plugins"
                    multiple
                    filterable
                    :placeholder="t('packageManager.selectMultiplePlugins')"
                  >
                    <el-option
                      v-for="plugin in selectablePlugins"
                      :key="plugin.id"
                      :label="plugin.displayName || plugin.name"
                      :value="plugin.id"
                    />
                  </el-select>
                </el-form-item>

                <el-form-item :label="t('packageManager.currentSdkVersion')">
                  <el-input
                    v-model="analyzeForm.current_sdk_version"
                    :placeholder="t('packageManager.sdkExample')"
                  />
                </el-form-item>

                <div class="action-row">
                  <el-button type="primary" plain :loading="analyzing" @click="handleAnalyze">
                    {{ t('packageManager.runAnalyze') }}
                  </el-button>
                </div>
              </el-form>
            </el-tab-pane>
          </el-tabs>
        </section>

        <div class="pkg-archives-section" data-yui-guide-id="package-manager-archives">
          <PackageArchiveListPanel
            :loading="packagesLoading"
            :total-count="localPackages.length"
            :target-dir="targetDir"
            :active-package="packageRef.package"
            :package-filter-type="packageFilterType"
            :packages="filteredLocalPackages"
            @refresh="refreshPackageSources"
            @select="selectPackage"
            @inspect="inspectSelectedPackage"
            @verify="verifySelectedPackage"
            @prepare-install="prepareInstallPackage"
            @update:package-filter-type="packageFilterType = $event"
          />
        </div>
      </div>
    </div>

    <PackageResultPanel
      v-model:visible="resultDialogVisible"
      :result-history="resultHistory"
      :active-result-id="activeResultId"
      :active-result-record="activeResultRecord"
      @select="setActiveResult"
    />
  </div>
</template>

<script setup lang="ts">
import { iconChevDown, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { useI18n } from 'vue-i18n'
import PackageArchiveListPanel from '@/components/plugin/PackageArchiveListPanel.vue'
import PackageResultPanel from '@/components/plugin/PackageResultPanel.vue'
import PluginSelectorPanel from '@/components/plugin/PluginSelectorPanel.vue'
import { usePackageManager } from '@/composables/usePackageManager'
const XIcon = nekoElIcon(iconX)

const props = withDefaults(
  defineProps<{
    embedded?: boolean
    externalSelectedPluginIds?: readonly string[]
  }>(),
  {
    embedded: false,
    externalSelectedPluginIds: undefined,
  },
)

const { t } = useI18n()

defineEmits<{
  close: []
}>()

const {
  activeTab,
  layoutMode,
  buildMode,
  pluginFilter,
  selectedTypes,
  pluginsLoading,
  packagesLoading,
  localPackages,
  targetDir,
  packageFilterType,
  building,
  inspecting,
  verifying,
  installing,
  analyzing,
  resultDialogVisible,
  resultHistory,
  activeResultId,
  activeResultRecord,
  buildForm,
  packageRef,
  installForm,
  analyzeForm,
  selectablePlugins,
  pluginCount,
  adapterCount,
  filteredPurePlugins,
  filteredAdapters,
  selectedPluginIds,
  resolvedBuildTargets,
  filteredLocalPackages,
  setActiveResult,
  openResultDialog,
  togglePlugin,
  selectAllVisible,
  clearSelection,
  refreshPluginSources,
  refreshPackageSources,
  selectPackage,
  inspectSelectedPackage,
  verifySelectedPackage,
  prepareInstallPackage,
  handleBuild,
  handleInspect,
  handleVerify,
  handleInstall,
  handleAnalyze,
} = usePackageManager({
  externalSelectedPluginIds: () => props.externalSelectedPluginIds,
})
</script>

<style scoped>
.package-manager {
  display: flex;
  flex-direction: column;
}

.package-manager--embedded {
  padding: var(--nk-s-5);
  background: var(--nk-card);
  border-radius: var(--nk-r-card);
  border: 0;
  box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

.main-grid {
  display: grid;
  grid-template-columns: 440px minmax(0, 1fr);
  gap: var(--nk-s-5);
  align-items: start;
}

.main-grid--embedded {
  grid-template-columns: minmax(0, 1fr);
  gap: 0;
}

.pkg-workspace {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.pkg-workspace--standalone {
  padding: var(--nk-s-5);
  background: var(--nk-card);
  border-radius: var(--nk-r-card);
  border: 0;
  box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

/* ── Unified single header ── */
.pkg-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--nk-s-3);
  padding-bottom: var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
}

.pkg-header__copy {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.pkg-header__title {
  margin: 0;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.pkg-summary-line {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.pkg-summary-line__num {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  font-size: var(--nk-fs-sm);
  letter-spacing: 0;
  color: var(--nk-ink);
}

.pkg-summary-line__sep {
  color: var(--nk-ink-3);
}

.pkg-header__actions {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  flex-shrink: 0;
}

.history-button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.history-count {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  color: var(--nk-primary-ink);
}

/* ── Operations section (directly below divider, no nested card) ── */
.pkg-operations {
  padding: var(--nk-s-3) 0 var(--nk-s-4);
}

.pkg-form :deep(.el-select) {
  width: 100%;
}

.pkg-form :deep(.el-form-item) {
  margin-bottom: var(--nk-s-4);
}

.pkg-form :deep(.el-form-item__label) {
  color: var(--nk-ink-2);
  font-weight: 500;
  font-size: var(--nk-fs-sm);
  letter-spacing: var(--nk-type-hint-track);
}

/* ── Collapsible advanced options (<details>) ── */
.pkg-advanced {
  margin-bottom: var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
  padding-top: var(--nk-s-3);
}

.pkg-advanced__summary {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-1) 6px;
  margin-left: -6px;
  border-radius: var(--nk-r-row);
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  cursor: pointer;
  list-style: none;
  user-select: none;
  transition:
    color var(--nk-t-base) var(--nk-ease),
    background-color var(--nk-t-base) var(--nk-ease);
}

.pkg-advanced__summary::-webkit-details-marker {
  display: none;
}

.pkg-advanced__summary:hover {
  color: var(--nk-ink);
  background: var(--nk-primary-soft);
}

.pkg-advanced__summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

/* The fold arrow: the registry's chev-down, pointing right while closed and down when open. */
.pkg-advanced__caret {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  transform: rotate(-90deg);
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.pkg-advanced[open] .pkg-advanced__caret {
  transform: none;
}

.pkg-advanced::details-content {
  opacity: 0;
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    content-visibility var(--nk-t-base) allow-discrete;
}

.pkg-advanced[open]::details-content {
  opacity: 1;
}

.pkg-advanced__body {
  padding-top: var(--nk-s-3);
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.pkg-advanced__body :deep(.el-form-item) {
  margin-bottom: var(--nk-s-2);
}

/* ── Standard paw-pad switch row (text left, switch right) ── */
.pkg-switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-4);
  padding: var(--nk-s-2) 0;
}

.pkg-switch-row__copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.pkg-switch-row__label {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink);
}

.pkg-switch-row__hint {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  line-height: 1.45;
}

/* ── Action row & plain text note (no tag pill) ── */
.action-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-3);
  margin-top: var(--nk-s-1);
}

.action-row__note {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.install-safety-note {
  margin: 0 0 var(--nk-s-4);
  padding: 2px 0 2px var(--nk-s-3);
  border-left: 2px solid var(--nk-primary);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  line-height: 1.5;
}

/* ── Bottom divider directly connecting archives ── */
.pkg-archives-section {
  padding-top: var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

/* ── Tab content transition ── */
.pkg-tabs :deep(.el-tabs__content) {
  overflow: visible;
}

.pkg-tabs :deep(.el-tab-pane) {
  animation: tab-enter var(--nk-t-base) var(--nk-ease) backwards;
}

@keyframes tab-enter {
  from {
    opacity: 0;
    transform: translateY(calc(var(--nk-rise-shift, 14px) * 0.5));
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

.pkg-tabs :deep(.el-tabs__nav-wrap) {
  margin-bottom: var(--nk-s-2);
}

.pkg-tabs :deep(.el-tabs__item) {
  transition: color var(--nk-t-base) var(--nk-ease);
}

.pkg-tabs :deep(.el-tabs__active-bar) {
  transition:
    transform var(--nk-t-base) var(--nk-ease),
    width var(--nk-t-base) var(--nk-ease);
}

@media (max-width: 1380px) {
  .main-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 768px) {
  .pkg-header {
    flex-direction: column;
    align-items: stretch;
  }

  .pkg-header__actions {
    justify-content: space-between;
  }
}

@media (prefers-reduced-motion: reduce) {
  .pkg-tabs :deep(.el-tab-pane) {
    animation: none;
  }

  .pkg-tabs :deep(.el-tabs__item),
  .pkg-tabs :deep(.el-tabs__active-bar),
  .pkg-advanced__summary,
  .pkg-advanced__caret,
  .pkg-advanced::details-content {
    transition: none;
  }
}
</style>
