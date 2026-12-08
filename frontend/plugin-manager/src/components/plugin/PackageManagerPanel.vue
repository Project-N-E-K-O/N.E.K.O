<template>
  <div class="package-manager" :class="{ 'package-manager--embedded': embedded }" data-yui-guide-id="package-manager-root">
    <div class="toolbar-row" :class="{ 'toolbar-row--embedded': embedded }" data-yui-guide-id="package-manager-toolbar">
      <div v-if="embedded" class="embedded-heading" data-yui-guide-id="package-manager-heading">
        <div class="embedded-heading__copy">
          <span class="embedded-heading__title">包管理</span>
          <span class="embedded-heading__hint">复用左侧插件列表的筛选、多选和分类结果</span>
        </div>
        <div class="embedded-heading__actions">
          <el-button class="history-button" @click="openResultDialog">
            执行记录
            <el-badge v-if="resultHistory.length > 0" :value="resultHistory.length" class="history-badge" />
          </el-button>
          <el-button text circle @click="$emit('close')">
            <el-icon><Close /></el-icon>
          </el-button>
        </div>
      </div>

      <el-button v-else class="history-button" @click="openResultDialog">
        执行记录
        <el-badge v-if="resultHistory.length > 0" :value="resultHistory.length" class="history-badge" />
      </el-button>
    </div>

    <div class="main-grid" :class="{ 'main-grid--embedded': embedded }" data-yui-guide-id="package-manager-grid">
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

      <div class="content-stack" data-yui-guide-id="package-manager-content">
        <div v-if="embedded" class="embedded-selection-summary" data-yui-guide-id="package-manager-selection-summary">
          <el-tag size="small" type="primary">已选 {{ selectedPluginIds.length }}</el-tag>
          <el-tag size="small" type="info">可构建 {{ selectablePlugins.length }}</el-tag>
          <span class="embedded-selection-summary__text">
            构建和整合分析默认使用左侧当前可见范围与已选插件。
          </span>
        </div>

        <el-card class="operations-card" data-yui-guide-id="package-manager-operations">
          <template #header>
            <div class="card-header">
              <span>包管理</span>
              <el-tag size="small" type="info">目标 {{ resolvedBuildTargets.length }}</el-tag>
            </div>
          </template>

          <el-tabs v-model="activeTab" stretch class="pkg-tabs">
            <el-tab-pane label="构建" name="build">
              <el-form label-position="top">
                <el-form-item label="构建模式">
                  <el-radio-group v-model="buildMode" class="wb-segmented">
                    <el-radio-button label="selected">构建选中插件</el-radio-button>
                    <el-radio-button label="single">构建单个插件</el-radio-button>
                    <el-radio-button label="bundle">构建整合包</el-radio-button>
                    <el-radio-button label="all">构建全部插件</el-radio-button>
                  </el-radio-group>
                </el-form-item>

                <el-form-item v-if="buildMode === 'single'" label="插件">
                  <el-select v-model="buildForm.plugin" placeholder="选择插件" clearable filterable>
                    <el-option
                      v-for="plugin in selectablePlugins"
                      :key="plugin.id"
                      :label="plugin.displayName || plugin.name"
                      :value="plugin.id"
                    />
                  </el-select>
                </el-form-item>

                <template v-if="buildMode === 'bundle'">
                  <el-form-item label="整合包 ID">
                    <el-input v-model="buildForm.bundle_id" placeholder="默认按插件 ID 自动生成" />
                  </el-form-item>

                  <el-form-item label="整合包名称">
                    <el-input v-model="buildForm.package_name" placeholder="默认自动生成" />
                  </el-form-item>

                  <el-form-item label="整合包描述">
                    <el-input
                      v-model="buildForm.package_description"
                      type="textarea"
                      :rows="2"
                      placeholder="可选"
                    />
                  </el-form-item>

                  <el-form-item label="整合包版本">
                    <el-input v-model="buildForm.version" placeholder="默认 0.1.0" />
                  </el-form-item>
                </template>

                <el-form-item label="输出目录">
                  <el-input v-model="buildForm.target_dir" placeholder="默认使用应用插件包目录" />
                </el-form-item>

                <el-form-item label="保留 staging">
                  <el-switch v-model="buildForm.keep_staging" />
                </el-form-item>

                <div class="hint-row">
                  <el-tag type="info" effect="plain">
                    当前会处理 {{ resolvedBuildTargets.length }} 个插件
                  </el-tag>
                </div>

                <div class="action-row">
                  <el-button type="primary" :plain="embedded" :loading="building" @click="handleBuild">
                    执行构建
                  </el-button>
                </div>
              </el-form>
            </el-tab-pane>

            <el-tab-pane label="检查 / 校验" name="inspect" lazy>
              <el-form label-position="top">
                <el-form-item label="包路径或 target 中的包名">
                  <el-input v-model="packageRef.package" placeholder="例如 qq_auto_reply.neko-plugin" />
                </el-form-item>

                <div class="action-row">
                  <el-button :loading="inspecting" @click="handleInspect">检查包</el-button>
                  <el-button type="primary" plain :loading="verifying" @click="handleVerify">
                    校验包
                  </el-button>
                </div>
              </el-form>
            </el-tab-pane>

            <el-tab-pane label="安装" name="install" lazy>
              <el-form label-position="top">
                <el-form-item label="包路径">
                  <el-input v-model="installForm.package" placeholder="例如 qq_auto_reply.neko-plugin" />
                </el-form-item>

                <el-form-item label="插件目录">
                  <el-input v-model="installForm.plugins_root" placeholder="默认写入我的文档下的用户插件目录" />
                </el-form-item>

                <el-alert
                  class="install-safety-note"
                  :title="t('package.install.safeUpgradeHint')"
                  type="info"
                  :closable="false"
                  show-icon
                />

                <div class="action-row">
                  <el-button type="primary" :plain="embedded" :loading="installing" @click="handleInstall">
                    执行安装
                  </el-button>
                </div>
              </el-form>
            </el-tab-pane>

            <el-tab-pane label="整合包分析" name="analyze" lazy>
              <el-form label-position="top">
                <el-form-item label="插件列表">
                  <el-select
                    v-model="analyzeForm.plugins"
                    multiple
                    filterable
                    placeholder="选择多个插件"
                  >
                    <el-option
                      v-for="plugin in selectablePlugins"
                      :key="plugin.id"
                      :label="plugin.displayName || plugin.name"
                      :value="plugin.id"
                    />
                  </el-select>
                </el-form-item>

                <el-form-item label="当前 SDK 版本">
                  <el-input v-model="analyzeForm.current_sdk_version" placeholder="例如 0.1.0" />
                </el-form-item>

                <div class="action-row">
                  <el-button type="primary" plain :loading="analyzing" @click="handleAnalyze">
                    执行分析
                  </el-button>
                </div>
              </el-form>
            </el-tab-pane>
          </el-tabs>
        </el-card>

        <div data-yui-guide-id="package-manager-archives">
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
import { Close } from '@element-plus/icons-vue'
import { useI18n } from 'vue-i18n'
import PackageArchiveListPanel from '@/components/plugin/PackageArchiveListPanel.vue'
import PackageResultPanel from '@/components/plugin/PackageResultPanel.vue'
import PluginSelectorPanel from '@/components/plugin/PluginSelectorPanel.vue'
import { usePackageManager } from '@/composables/usePackageManager'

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
  gap: var(--nk-s-4);
}

.package-manager--embedded {
  gap: var(--nk-s-3);
  padding: 18px 18px var(--nk-s-6);
  background: var(--nk-card);
  border-radius: var(--nk-r-card);
  border: 1px solid var(--nk-card-edge);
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
  gap: var(--nk-s-4);
}

.content-stack {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-5);
}

.toolbar-row {
  display: flex;
  justify-content: flex-end;
  align-items: center;
}

.toolbar-row--embedded {
  justify-content: stretch;
}

.embedded-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  width: 100%;
  padding: 14px var(--nk-s-4);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  border: 1px solid var(--nk-card-edge);
}

.embedded-heading__copy {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-1);
  min-width: 0;
}

.embedded-heading__title {
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.embedded-heading__hint {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.embedded-heading__actions {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
}

.embedded-selection-summary {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: var(--nk-s-3) 14px;
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  border: 1px solid var(--nk-card-edge);
}

.embedded-selection-summary__text {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.history-button {
  position: relative;
  padding-inline: 18px;
}

.history-badge {
  margin-left: 10px;
}

.operations-card {
  border-radius: var(--nk-r-card);
  background: var(--nk-card);
  border-color: var(--nk-card-edge);
  box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
}

.card-header > span:not(.el-tag) {
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
}

.action-row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-3);
  margin-top: 6px;
}

.hint-row {
  margin: 6px 0 4px;
}

.install-safety-note {
  margin-bottom: 14px;
}

/* ── Tab content transition ── */
.pkg-tabs :deep(.el-tabs__content) {
  overflow: visible;
}

.pkg-tabs :deep(.el-tab-pane) {
  animation: tab-enter var(--nk-t-base) var(--nk-ease) both;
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

/* ── Tab nav bar polish ── */
.pkg-tabs :deep(.el-tabs__nav-wrap) {
  margin-bottom: 4px;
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
  .embedded-heading {
    flex-direction: column;
    align-items: stretch;
  }

  .embedded-heading__actions {
    justify-content: space-between;
  }
}

@media (prefers-reduced-motion: reduce) {
  .pkg-tabs :deep(.el-tab-pane) {
    animation: none;
  }

  .pkg-tabs :deep(.el-tabs__item),
  .pkg-tabs :deep(.el-tabs__active-bar) {
    transition: none;
  }
}
</style>
