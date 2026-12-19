<template>
  <article
    class="plugin-card"
    :class="{ 'plugin-card--selected': isSelected, 'plugin-card--shared-rows': sharedRows }"
    @click="$emit('click')"
    @contextmenu.prevent="$emit('contextmenu', $event)"
  >
    <div class="plugin-card__surface" data-reflow="surface" aria-hidden="true">
      <PluginCardMotif :plugin-id="plugin.id" />
    </div>
    <div class="plugin-card__content" data-reflow="content">
      <header class="plugin-card-header">
        <div class="plugin-heading">
          <h3 class="plugin-name">
            <button
              type="button"
              class="plugin-name__button"
              data-testid="plugin-details-button"
              @click.stop="$emit('click')"
            >{{ displayText.name }}</button>
          </h3>
          <span
            v-if="showIdentity"
            class="plugin-identity"
            data-testid="plugin-identity"
          >ID: {{ plugin.id }}</span>
        </div>
        <div class="plugin-statuses">
          <StatusIndicator :status="plugin.status || 'stopped'" />
          <span
            v-if="isPartlyUnconfirmed(plugin.consent)"
            class="plugin-partial-note"
            :title="t('pluginConsent.findings.partialTagHint')"
            data-testid="plugin-blind-spots"
          >{{ t('pluginConsent.findings.partialTag') }}</span>
        </div>
      </header>

      <div class="plugin-card-body">
        <p class="plugin-description">{{ displayText.description || t('common.noData') }}</p>
        <PluginMetricsInline
          v-if="showMetrics"
          :plugin-id="plugin.id"
          :plugin-status="plugin.status || 'stopped'"
        />
        <SourceDetailRow
          v-if="showSourceDetail"
          :install-source="plugin.install_source"
          :latest-version="latestVersion"
        />
      </div>

      <footer class="plugin-card-footer" data-reflow="bottom">
        <div class="plugin-card-footer__main">
          <span class="plugin-version-tag" :title="`v${plugin.version}`">
            <span class="plugin-version-tag__label">v{{ plugin.version }}</span>
          </span>
          <span v-if="hasVisibleSource" class="plugin-meta-sep" aria-hidden="true">·</span>
          <SourceTag
            :source="plugin.install_source?.source"
            :registry-source="plugin.source"
            :has-update="hasUpdate"
            compact
          />
          <span v-if="plugin.autoStart === true" class="plugin-meta-sep" aria-hidden="true">·</span>
          <PluginAutoStartBadge v-if="plugin.autoStart === true" />
        </div>
        <el-button
          v-if="availableUiAction"
          data-testid="plugin-open-ui"
          data-reflow="end"
          class="plugin-ui-action"
          size="small"
          type="primary"
          plain
          @click.stop="$emit('open-ui', availableUiAction)"
        >
          <span>{{ t('plugins.ui.open') }}</span>
          <ChevRightIcon class="plugin-ui-action__arrow" aria-hidden="true" />
        </el-button>
      </footer>
    </div>
  </article>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevRight } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import StatusIndicator from '@/components/common/StatusIndicator.vue'
import PluginAutoStartBadge from './PluginAutoStartBadge.vue'
import PluginCardMotif from './PluginCardMotif.vue'
import PluginMetricsInline from '@/components/plugin/PluginMetricsInline.vue'
import SourceTag from '@/components/plugin/SourceTag.vue'
import SourceDetailRow from '@/components/plugin/SourceDetailRow.vue'
import { useMarketVersionsStore } from '@/stores/marketVersions'
import { hasNewerVersion } from '@/utils/version'
import { resolvePluginDisplayText } from '@/utils/pluginDisplay'
import { isOpenUiNavigationAction } from '@/utils/pluginListActions'
import { isPartlyUnconfirmed } from '@/utils/pluginCapabilities'
import type { PluginListAction, PluginMeta, PluginInstallSourceDetailMarket } from '@/types/api'
const ChevRightIcon = nekoElIcon(iconChevRight)

interface Props {
  plugin: PluginMeta & { status?: string; enabled?: boolean; autoStart?: boolean; type?: string }
  isSelected?: boolean
  showMetrics?: boolean
  showSourceDetail?: boolean
  enableUiAction?: boolean
  showIdentity?: boolean
  sharedRows?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  isSelected: false,
  showMetrics: false,
  showSourceDetail: false,
  enableUiAction: false,
  showIdentity: false,
  sharedRows: false,
})

const { t, locale } = useI18n()
const marketVersions = useMarketVersionsStore()

defineEmits<{
  click: []
  contextmenu: [event: MouseEvent]
  'open-ui': [action: PluginListAction]
}>()

const displayText = computed(() => resolvePluginDisplayText(props.plugin, locale.value))
const availableUiAction = computed(() => {
  if (!props.enableUiAction) return null
  return props.plugin.list_actions?.find((action) => {
    if (!isOpenUiNavigationAction(action) || action.disabled) return false
    return !action.requires_running || props.plugin.status === 'running'
  }) || null
})

/** Look up the market's latest version for this plugin, IF it was installed
 *  from the market. Returns null for non-market / unknown plugins. Callers
 *  (PluginList) kick off the market refresh when they turn the "show source
 *  detail" toggle on, so by the time we render here the store is populated
 *  (or never will be, if market is offline — in which case latest stays
 *  null and no "update available" badge appears). */
const latestVersion = computed<string | null>(() => {
  const src = props.plugin.install_source
  if (!src || src.source !== 'market') return null
  const detail = src.source_detail as PluginInstallSourceDetailMarket | null
  if (!detail?.plugin_market_id) return null
  return marketVersions.latest(detail.plugin_market_id, detail.channel)
})

const hasVisibleSource = computed<boolean>(() => {
  const source = props.plugin.source === 'project' ? 'project' : props.plugin.install_source?.source
  return Boolean(source && source !== 'unknown')
})

const hasUpdate = computed<boolean>(() => {
  const src = props.plugin.install_source
  if (!src || src.source !== 'market') return false
  const detail = src.source_detail as PluginInstallSourceDetailMarket | null
  return hasNewerVersion(detail?.version, latestVersion.value)
})
</script>

<style scoped>
/* The surface owns the rounded fill, border and shadow. A transparent content
 * layer can be clipped during reflow without painting a second rounded fill
 * or scaling the text (see motion/grid.ts). */
.plugin-card {
  --plugin-card-control-height: 22px;
  --plugin-card-radius: var(--plugin-entry-radius, var(--nk-r-card));
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  grid-template-rows: auto 1fr auto;
  gap: 0;
  min-width: 0;
  cursor: pointer;
}

.plugin-card__surface,
.plugin-card__content {
  grid-area: 1 / 1 / -1 / -1;
  min-width: 0;
  border: 1px solid transparent;
  border-radius: var(--plugin-card-radius);
  background: var(--nk-card) padding-box;
  transition: background-color var(--nk-t-base) var(--nk-ease);
}

.plugin-card__surface {
  position: relative;
  overflow: hidden;
  border-color: var(--nk-card-edge);
  box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
  transform-origin: 0 0;
  transition:
    background-color var(--nk-t-base) var(--nk-ease),
    box-shadow var(--nk-t-base) var(--nk-ease),
    border-color var(--nk-t-base) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease);
}

/* Positioned so it stays above the surface while the surface is transformed. */
.plugin-card__content {
  position: relative;
  background: transparent;
  display: grid;
  grid-template-rows: auto 1fr auto;
}

/* Three tracks: header (name + state), body, footer.
 * Only grids that opt in share these tracks with their neighbouring cards. */
@supports (grid-template-rows: subgrid) {
  .plugin-card--shared-rows {
    grid-row: 1 / -1;
    grid-template-rows: subgrid;
  }

  .plugin-card__content {
    grid-template-rows: subgrid;
  }
}

.plugin-card:hover .plugin-card__surface {
  border-color: var(--nk-primary);
  filter: var(--nk-hover);
  box-shadow: var(--nk-hover-ring), 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

.plugin-card:hover .plugin-card__surface :deep(.plugin-card-motif),
.plugin-card--selected .plugin-card__surface :deep(.plugin-card-motif) {
  opacity: var(--motif-hover-opacity);
}

.plugin-card:hover .plugin-card__surface :deep(.plugin-card-motif) {
  transform: scale(1.03);
}

.plugin-card--selected .plugin-card__surface,
.plugin-card--selected:hover .plugin-card__surface {
  border-color: var(--nk-primary);
  box-shadow: 0 0 0 4px var(--nk-primary-soft), var(--nk-lit-glow);
}

.plugin-card-header {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  padding: var(--nk-s-4) var(--nk-s-4) 0;
}

.plugin-heading {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--nk-s-1);
  min-width: 0;
}

.plugin-name {
  margin: 0;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.plugin-name__button {
  display: block;
  max-width: 100%;
  padding: 0;
  border: 0;
  border-radius: var(--nk-r-mark);
  background: transparent;
  color: inherit;
  font: inherit;
  letter-spacing: inherit;
  line-height: inherit;
  text-align: left;
  overflow-wrap: inherit;
  cursor: pointer;
}

.plugin-name__button:focus-visible,
.plugin-ui-action:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 3px;
}

.plugin-card:focus-within .plugin-card__surface {
  border-color: var(--nk-primary);
}

.plugin-statuses {
  display: flex;
  align-items: center;
  align-content: start;
  flex-wrap: wrap;
  gap: 4px 8px;
  min-width: 0;
}

.plugin-statuses :deep(.status-indicator) {
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
}

.plugin-partial-note {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.plugin-partial-note::before {
  content: "·";
  margin-right: 6px;
  color: var(--nk-ink-3);
}

.plugin-identity {
  max-width: 100%;
  color: var(--nk-ink-2);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.plugin-card-body {
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: var(--nk-s-3) var(--nk-s-4) 0;
}

.plugin-card-body :deep(.metrics-cell),
.plugin-card-body :deep(.source-cell) {
  min-width: 0;
  max-width: 100%;
  flex-wrap: wrap;
  line-height: 1.4;
}

.plugin-card-body :deep(.metrics-cell__value),
.plugin-card-body :deep(.source-cell__value) {
  min-width: 0;
  overflow-wrap: anywhere;
}

.plugin-card-body :deep(.source-cell__value--mono) {
  white-space: normal;
}

.plugin-description {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* Metadata and the optional action share one line and wrap only when they
 * cannot fit. The footer sits at the bottom of its shared track, so a card
 * without an action keeps the same bottom inset as its neighbours. */
.plugin-card-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  align-self: end;
  gap: var(--nk-s-2);
  padding: var(--nk-s-3) var(--nk-s-4) var(--nk-s-4);
  min-width: 0;
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
}

.plugin-card-footer__main {
  display: flex;
  align-items: center;
  gap: 2px 6px;
  flex-wrap: wrap;
  min-width: 0;
  max-width: 100%;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.plugin-meta-sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.plugin-ui-action {
  margin: 0 0 0 auto;
  max-width: 100%;
  height: auto;
  min-height: var(--plugin-card-control-height);
  padding: 2px 10px;
  font-size: var(--nk-fs-xs);
  line-height: 1.4;
  white-space: normal;
  overflow-wrap: anywhere;
  transition:
    color var(--nk-t-base) var(--nk-ease),
    background-color var(--nk-t-base) var(--nk-ease),
    border-color var(--nk-t-base) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease);
}

.plugin-ui-action :deep(> span) {
  min-width: 0;
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.plugin-ui-action__arrow {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
}

/* 去胶囊化纯排版元信息条：版本号、来源、自动启动与有新版本共用 22px 行高，零边框零药丸底色。 */
.plugin-version-tag {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  min-height: var(--plugin-card-control-height);
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  color: var(--nk-ink-2);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 400;
  letter-spacing: 0;
  line-height: 1.4;
  white-space: normal;
}

.plugin-version-tag__label {
  min-width: 0;
  overflow-wrap: anywhere;
}

.plugin-card-footer :deep(.source-tag-group) {
  gap: 2px 6px;
}

.plugin-card-footer :deep(.source-tag) {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  height: auto;
  min-height: var(--plugin-card-control-height);
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.4;
  white-space: normal;
  overflow: visible;
}

.plugin-card-footer :deep(.source-tag--channel .source-tag__icon) {
  display: none;
}

.plugin-card-footer :deep(.source-tag--update) {
  color: var(--nk-primary-ink);
  font-weight: 500;
}

.plugin-card-footer :deep(.source-tag--update::before) {
  content: "·";
  margin-right: 6px;
  color: var(--nk-ink-3);
  font-weight: 400;
}

.plugin-card-footer :deep(.source-tag--update .source-tag__icon) {
  margin-right: 2px;
  font-size: 12px;
}

.plugin-card-footer :deep(.plugin-start-mode) {
  display: inline-flex;
  align-items: center;
  gap: 0;
  min-height: var(--plugin-card-control-height);
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.4;
}

.plugin-card-footer :deep(.plugin-start-mode__icon) {
  display: none;
}

@media (prefers-reduced-motion: reduce) {
  .plugin-card,
  .plugin-card__surface,
  .plugin-card__content,
  .plugin-ui-action {
    transition: none;
  }

  .plugin-card:hover .plugin-card__surface :deep(.plugin-card-motif) {
    transform: none;
  }
}
</style>
