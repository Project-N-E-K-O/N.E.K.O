<template>
  <div
    ref="pageElement"
    class="runs-page"
    :data-detail="showingDetail && !!selectedRun"
    data-yui-guide-id="runs-page"
  >
    <div class="runs-shell">
      <div
        class="runs-workspace nk-card"
        :class="{ 'runs-workspace--single': !runs.length && !selectedRun }"
      >
        <section
          class="runs-list-pane"
          data-yui-guide-id="runs-list-panel"
          :aria-label="t('runs.title')"
        >
          <header class="runs-pane-header">
            <div class="runs-pane-title">
              <h1 class="runs-pane-heading">
                <span class="nk-capbox">{{ t('runs.title') }}</span>
              </h1>
              <span v-if="listLoaded" class="runs-count nk-capbox">{{ runs.length }}</span>
            </div>
            <el-button
              v-if="refreshInList"
              :icon="RefreshIcon"
              size="small"
              data-yui-guide-id="runs-refresh"
              :loading="refreshing"
              @click="refreshWorkbench"
              >{{ t('common.refresh') }}</el-button
            >
          </header>
          <div class="runs-list-scroll">
            <div v-if="listError" class="runs-feedback" role="alert">
              <span class="runs-feedback__text">{{ t(listError) }}</span>
              <el-button size="small" :loading="refreshing" @click="refreshWorkbench">{{
                t('runs.retry')
              }}</el-button>
            </div>
            <p
              v-else-if="!connected"
              class="runs-connection-note"
              data-yui-guide-id="runs-ws-disconnected"
              role="status"
            >
              <span
                class="runs-status-dot"
                :class="connecting ? 'runs-status-dot--off' : 'runs-status-dot--warn'"
                aria-hidden="true"
              />
              <span>{{ t(connecting ? 'runs.wsConnecting' : 'runs.wsDisconnected') }}</span>
            </p>
            <div v-if="listLoading && !runs.length" class="runs-empty" role="status">
              <el-icon class="is-loading"><SpinnerIcon /></el-icon>
              <span>{{ t('common.loading') }}</span>
            </div>
            <div
              v-else-if="listLoaded && !runs.length && !listError"
              class="runs-empty"
              data-yui-guide-id="runs-empty"
            >
              <NekoIcon :icon="iconListEntry" class="runs-empty__icon" />
              <strong>{{ t('runs.noRuns') }}</strong>
              <p>{{ t('runs.emptyHint') }}</p>
            </div>
            <RunList
              v-if="runs.length"
              ref="runList"
              :runs="runs"
              :selected-id="selectedId"
              @select="selectRun"
            />
          </div>
        </section>

        <section
          v-if="runs.length || selectedRun"
          id="run-detail-panel"
          class="runs-detail-pane"
          data-yui-guide-id="runs-detail-panel"
          :aria-label="t('runs.detail')"
        >
          <header class="runs-pane-header">
            <div class="runs-pane-title">
              <button ref="backButton" type="button" class="runs-back" @click="backToList">
                <el-icon aria-hidden="true"><ChevLeftIcon /></el-icon>
                <span class="nk-capbox">{{ t('common.back') }}</span>
              </button>
              <h2 class="runs-pane-heading">
                <span class="nk-capbox">{{ t('runs.detail') }}</span>
              </h2>
            </div>
            <div class="runs-actions">
              <el-button
                v-if="!refreshInList"
                :icon="RefreshIcon"
                size="small"
                data-yui-guide-id="runs-refresh"
                :loading="refreshing"
                @click="refreshWorkbench"
                >{{ t('common.refresh') }}</el-button
              >
              <el-button
                v-if="canCancel"
                size="small"
                data-yui-guide-id="runs-detail-cancel"
                :loading="cancellingId === selectedId"
                :disabled="!!cancellingId"
                @click="cancelSelected"
                >{{ t('runs.cancel') }}</el-button
              >
            </div>
          </header>
          <div ref="detailScroll" class="runs-detail-scroll">
            <div
              v-if="!selectedRun"
              class="runs-empty runs-empty--detail"
              data-yui-guide-id="runs-detail-empty"
            >
              <NekoIcon :icon="iconFileEntry" class="runs-empty__icon" />
              <strong>{{ t('runs.selectRun') }}</strong>
              <p>{{ t('runs.selectHint') }}</p>
            </div>
            <RunDetail
              v-else
              :key="selectedRun.run_id"
              :run="selectedRun"
              :outputs="outputs"
              :detail="detail"
              :output="output"
              :cancel-uncertain="cancelUncertain"
              :visible="width >= 900 || showingDetail"
              @retry="retryDetail"
              @retry-output="retryOutput"
            />
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useElementSize } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { iconChevLeft, iconFileEntry, iconListEntry, iconRefresh, iconSpinner } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useRunWorkbench } from '@/composables/useRunWorkbench'
import { PANEL_HOST_MIN_HEIGHT } from '@/utils/constants'
import RunList from '@/components/runs/RunList.vue'
import RunDetail from '@/components/runs/RunDetail.vue'
const ChevLeftIcon = nekoElIcon(iconChevLeft)
const RefreshIcon = nekoElIcon(iconRefresh)
const SpinnerIcon = nekoElIcon(iconSpinner)

defineOptions({ name: 'RunHistory' })
const { t } = useI18n()
const {
  runs,
  selectedId,
  selectedRun,
  outputs,
  detail,
  output,
  cancelUncertain,
  connected,
  connecting,
  listLoaded,
  listLoading,
  listError,
  refreshing,
  canCancel,
  cancellingId,
  select,
  refreshWorkbench,
  retryDetail,
  retryOutput,
  cancelSelected,
} = useRunWorkbench()
const pageElement = ref<HTMLElement>()
const detailScroll = ref<HTMLElement>()
const backButton = ref<HTMLButtonElement>()
const runList = ref<InstanceType<typeof RunList>>()
const { width } = useElementSize(pageElement)
const showingDetail = ref(!!selectedId.value)
// Keep a single refresh action in the visible header, including the empty state.
const refreshInList = computed(
  () =>
    (!runs.value.length && !selectedRun.value) ||
    (width.value > 0 && width.value < 900 && !(showingDetail.value && selectedRun.value))
)
async function selectRun(id: string) {
  void select(id)
  showingDetail.value = true
  await nextTick()
  if (width.value > 0 && width.value < 900) backButton.value?.focus({ preventScroll: true })
}
async function backToList() {
  showingDetail.value = false
  await nextTick()
  runList.value?.focusSelected()
}
watch(selectedId, async () => {
  await nextTick()
  if (detailScroll.value) detailScroll.value.scrollTop = 0
})
</script>

<style scoped>
.runs-page {
  --run-radius: var(--nk-r-row);
  container-type: inline-size;
  container-name: run-workbench;
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: v-bind('PANEL_HOST_MIN_HEIGHT');
  background: transparent;
  min-width: 0;
}

/* Keeps >= 20px breathing gap from the left sidebar shadow while preserving exact
   900px container-query / clientWidth alignment on .runs-page itself. */
.runs-shell {
  flex: 1 1 0;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  padding: var(--content-padding);
  box-sizing: border-box;
}

.runs-workspace {
  flex: 1 1 0;
  min-height: 0;
  min-width: 0;
  display: grid;
  grid-template-columns: clamp(300px, 34cqw, 420px) minmax(0, 1fr);
  overflow: clip;
}

.runs-list-pane,
.runs-detail-pane {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.runs-list-pane {
  border-inline-end: 1px solid var(--nk-line);
}

.runs-pane-header {
  --el-component-size-small: 28px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  min-height: 52px;
  padding: var(--nk-s-3) var(--nk-s-5);
  border-bottom: 1px solid var(--nk-line);
  flex-shrink: 0;
}

.runs-pane-title {
  display: flex;
  align-items: center;
  min-width: 0;
  gap: var(--nk-s-2);
}

.runs-pane-heading {
  display: inline-flex;
  align-items: center;
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  color: var(--nk-ink);
  margin: 0;
  min-width: 0;
  overflow-wrap: anywhere;
}

.runs-count {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink-3);
  flex-shrink: 0;
}

.runs-count::before {
  content: '·';
  color: var(--nk-ink-3);
  font-family: var(--nk-font);
  font-weight: 400;
}

.runs-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  align-items: center;
  gap: var(--nk-s-2);
  flex-shrink: 0;
}

.runs-actions :deep(.el-button + .el-button) {
  margin-inline-start: 0;
}

.runs-list-scroll,
.runs-detail-scroll {
  flex: 1 1 0;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
}

.runs-detail-scroll {
  padding: var(--nk-s-4) var(--nk-s-6) var(--nk-s-5);
}

.runs-feedback {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2) var(--nk-s-3);
  margin: var(--nk-s-3) var(--nk-s-4);
  padding: var(--nk-s-2) var(--nk-s-3);
  border: 1px solid var(--nk-card-edge);
  border-inline-start: 3px solid var(--nk-warn);
  border-radius: var(--run-radius);
  background: var(--nk-surface-2);
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.runs-feedback__text {
  color: var(--nk-warn);
  font-weight: 500;
  min-width: 0;
  flex: 1 1 160px;
}

.runs-connection-note {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  margin: 0;
  padding: var(--nk-s-2) var(--nk-s-5);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
  border-bottom: 1px solid var(--nk-line);
  background: color-mix(in srgb, var(--nk-surface-sunken) 40%, transparent);
}

.runs-status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}

.runs-status-dot--warn {
  background: var(--nk-warn);
}

.runs-status-dot--off {
  background: var(--nk-ink-3);
}

.runs-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--nk-s-2);
  text-align: center;
  padding: var(--nk-s-10) var(--nk-s-5);
  min-height: 240px;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.runs-empty__icon {
  width: 30px;
  height: 30px;
  color: var(--nk-primary-ink);
}

.runs-empty strong {
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  font-weight: 500;
  color: var(--nk-ink);
}

.runs-empty p {
  margin: 0;
  max-width: 28em;
  color: var(--nk-ink-2);
}

.runs-empty--detail {
  min-height: 100%;
  box-sizing: border-box;
}

.runs-workspace--single {
  grid-template-columns: minmax(0, 1fr);
}

.runs-workspace--single .runs-list-pane {
  border-inline-end: 0;
}

.runs-workspace--single .runs-empty {
  min-height: 100%;
  box-sizing: border-box;
}

.runs-back {
  display: none;
  align-items: center;
  gap: var(--nk-s-1);
  min-height: 28px;
  border: 0;
  border-radius: var(--nk-r-pill);
  padding: 4px var(--nk-s-2);
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  font-weight: 500;
  letter-spacing: var(--nk-type-note-track);
  background: transparent;
  cursor: pointer;
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease);
}

.runs-back:hover {
  background: var(--nk-primary-soft);
  color: var(--nk-ink);
}

.runs-back:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

@supports (grid-template-rows: subgrid) {
  .runs-workspace {
    grid-template-rows: auto minmax(0, 1fr);
  }
  .runs-list-pane,
  .runs-detail-pane {
    display: grid;
    grid-row: 1 / -1;
    grid-template-rows: subgrid;
  }
}

@container run-workbench (max-width: 899px) {
  .runs-workspace {
    display: flex;
    flex-direction: column;
  }
  .runs-list-pane,
  .runs-detail-pane {
    display: flex;
    flex: 1 1 0;
    border-inline-end: 0;
    grid-template-rows: none;
    grid-row: auto;
  }
  .runs-workspace .runs-detail-pane {
    display: none;
  }
  .runs-page[data-detail='true'] .runs-list-pane {
    display: none;
  }
  .runs-page[data-detail='true'] .runs-detail-pane {
    display: flex;
  }
  .runs-back {
    display: inline-flex;
  }
  .runs-pane-header {
    flex-wrap: wrap;
    padding-inline: var(--nk-s-4);
  }
  .runs-detail-scroll {
    padding: var(--nk-s-4);
  }
}

@media (max-width: 640px) {
  .runs-shell {
    padding: var(--content-padding-compact);
  }
}

@media (pointer: coarse) {
  .runs-back {
    min-height: 44px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .runs-back {
    transition: none;
  }
}
</style>
