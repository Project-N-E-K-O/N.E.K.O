<template>
  <div ref="reader" class="output-reader" :class="{ 'output-reader--fullscreen': fullScreen }">
    <div class="reader-toolbar">
      <template v-if="isJson && !needsLoad">
        <div class="reader-fold-group" role="group">
          <button type="button" class="reader-fold-btn" @click="setCollapsed(false)">
            <span class="nk-capbox">{{ t('runs.expandAll') }}</span>
          </button>
          <span class="reader-fold-sep" aria-hidden="true" />
          <button type="button" class="reader-fold-btn" @click="setCollapsed(true)">
            <span class="nk-capbox">{{ t('runs.collapseAll') }}</span>
          </button>
        </div>
        <div class="reader-search">
          <input
            v-model="query"
            type="search"
            :aria-label="t('runs.findOutput')"
            :placeholder="t('runs.findOutput')"
            @keydown.enter.prevent="moveMatch($event.shiftKey ? -1 : 1)"
            @keydown.esc="query = ''"
          />
          <span v-if="query" class="reader-search__count" role="status">{{
            matches.length ? `${matchIndex + 1}/${matches.length}` : t('runs.noMatches')
          }}</span>
          <button
            v-if="query"
            type="button"
            class="reader-search__step"
            :disabled="!matches.length"
            :aria-label="t('runs.previousMatch')"
            @click="moveMatch(-1)"
          >
            <el-icon aria-hidden="true"><ChevUpIcon /></el-icon>
          </button>
          <button
            v-if="query"
            type="button"
            class="reader-search__step"
            :disabled="!matches.length"
            :aria-label="t('runs.nextMatch')"
            @click="moveMatch(1)"
          >
            <el-icon aria-hidden="true"><ChevDownIcon /></el-icon>
          </button>
        </div>
      </template>
      <div class="reader-tools">
        <el-button
          size="small"
          type="primary"
          plain
          :icon="copied ? CheckIcon : CopyIcon"
          @click="copyOutput"
          >{{ t(copied ? 'runs.copied' : 'runs.copyOutput') }}</el-button
        >
        <el-button
          v-if="!fullScreen"
          size="small"
          :icon="ExpandIcon"
          @click="$emit('expand')"
          >{{ t('runs.expandReading') }}</el-button
        >
      </div>
    </div>

    <div v-if="needsLoad" class="reader-deferred" role="status">
      <p>{{ t('runs.largeOutput') }}</p>
      <el-button size="small" type="primary" plain @click="loadPreview">{{
        t('runs.loadOutput')
      }}</el-button>
    </div>

    <div v-else-if="isJson" class="output-code" :aria-label="t('runs.outputTitle')">
      <div
        v-for="line in pageLines"
        :key="line.id"
        class="json-line"
        :class="{
          'json-line--match': matchSet.has(line.id),
          'json-line--active': !!query && line.id === activeMatch,
        }"
        :data-json-line="line.id"
        :style="{ '--json-depth': Math.min(line.depth, 12) }"
      >
        <span class="json-line__number" aria-hidden="true">{{ line.id + 1 }}</span>
        <span class="json-line__content">
          <button
            v-if="line.kind === 'open'"
            type="button"
            class="json-toggle"
            :aria-label="
              t(isCollapsed(line.id) ? 'runs.expandNode' : 'runs.collapseNode', {
                key: line.key ?? '$',
              })
            "
            :aria-expanded="!isCollapsed(line.id)"
            @click="toggle(line.id)"
          >
            <el-icon class="json-toggle__chev" :class="{ 'json-toggle--open': !isCollapsed(line.id) }" aria-hidden="true"
              ><ChevDownIcon
            /></el-icon>
          </button>
          <span v-else class="json-toggle-space" aria-hidden="true"></span>
          <span class="json-line__tokens"
            ><span v-if="line.key !== null" class="json-key"
              >{{ line.indexKey ? line.key : JSON.stringify(line.key)
              }}<span class="json-punctuation">: </span></span
            ><span :class="`json-${line.kind}`">{{ line.text }}</span
            ><template v-if="line.kind === 'open' && isCollapsed(line.id)"
              ><span class="json-preview"> … {{ line.text === '[' ? ']' : '}' }}</span
              ><span class="json-size">{{
                t('runs.jsonEntries', { count: line.count })
              }}</span></template
            ><span v-if="line.kind !== 'open' || isCollapsed(line.id)" class="json-punctuation">{{
              line.suffix
            }}</span></span
          >
        </span>
      </div>
      <nav
        v-if="visible.length > PAGE_SIZE"
        class="reader-pages"
        :aria-label="t('runs.outputTitle')"
      >
        <el-button size="small" :disabled="page === 0" @click="changePage(-1)">{{
          t('runs.previousChunk')
        }}</el-button>
        <span class="reader-pages__range"
          >{{ page * PAGE_SIZE + 1 }}–{{ Math.min((page + 1) * PAGE_SIZE, visible.length) }} /
          {{ visible.length }}</span
        >
        <el-button
          size="small"
          :disabled="(page + 1) * PAGE_SIZE >= visible.length"
          @click="changePage(1)"
          >{{ t('runs.nextChunk') }}</el-button
        >
      </nav>
    </div>

    <div v-else-if="item.type === 'url' || item.type === 'binary_url'" class="output-text">
      <button
        class="output-link"
        type="button"
        @click="openExternalUrl(item.url || item.binary_url || '')"
      >
        {{ item.url || item.binary_url }}
      </button>
    </div>

    <pre v-else class="output-text">{{ item.type === 'text' ? item.text : item.binary }}</pre>
  </div>
</template>

<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTimeoutFn } from '@vueuse/core'
import { ElMessage } from 'element-plus'
import { iconCheck, iconChevDown, iconChevUp, iconCopy, iconExpand } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { RUN_OUTPUT_PAGE_SIZE, type RunOutputReader } from '@/composables/useRunOutputReader'
import { openExternalUrl } from '@/utils/openExternal'
const CheckIcon = nekoElIcon(iconCheck)
const ChevDownIcon = nekoElIcon(iconChevDown)
const ChevUpIcon = nekoElIcon(iconChevUp)
const CopyIcon = nekoElIcon(iconCopy)
const ExpandIcon = nekoElIcon(iconExpand)

const props = withDefaults(
  defineProps<{ model: RunOutputReader; fullScreen?: boolean; active?: boolean }>(),
  { active: true }
)
defineEmits<{ expand: [] }>()
const { t } = useI18n()
const reader = ref<HTMLElement>()
const PAGE_SIZE = RUN_OUTPUT_PAGE_SIZE
const {
  item,
  isJson,
  jsonValue,
  query,
  pageLines,
  matches,
  matchSet,
  activeMatch,
  matchIndex,
  page,
  visible,
  needsLoad,
  loadPreview,
  isCollapsed,
  toggle,
  setCollapsed,
} = props.model
const copied = ref(false)
const { start: resetCopied } = useTimeoutFn(
  () => {
    copied.value = false
  },
  1500,
  { immediate: false }
)

async function copyOutput() {
  const current = item.value
  try {
    const text = isJson.value
      ? (JSON.stringify(jsonValue.value, null, 2) ?? '')
      : (current.text ?? current.url ?? current.binary_url ?? current.binary ?? '')
    await navigator.clipboard.writeText(text)
    copied.value = true
    resetCopied()
  } catch {
    copied.value = false
    ElMessage.error(t('runs.copyFailed'))
  }
}

async function focusMatch() {
  const index = visible.value.findIndex((line) => line.id === activeMatch.value)
  if (index < 0 || !props.active) return
  page.value = Math.floor(index / PAGE_SIZE)
  await nextTick()
  reader.value
    ?.querySelector(`[data-json-line="${activeMatch.value}"]`)
    ?.scrollIntoView({ block: 'nearest' })
}

function moveMatch(direction: number) {
  props.model.moveMatch(direction)
  void focusMatch()
}

async function changePage(delta: number) {
  page.value += delta
  await nextTick()
  reader.value?.querySelector('.output-code')?.scrollIntoView({ block: 'start' })
}

watch(activeMatch, () => void focusMatch(), { immediate: true })
</script>

<style scoped>
.output-reader {
  --json-key: var(--code-key);
  --json-string: var(--code-string);
  --json-number: var(--code-number);
  --json-boolean: var(--code-keyword);
  min-width: 0;
  color: var(--nk-ink);
}

.reader-toolbar {
  --el-component-size-small: 26px;
  position: sticky;
  top: 0;
  z-index: 2;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-2) var(--nk-s-3);
  border-bottom: 1px solid var(--nk-line);
  background: color-mix(in srgb, var(--nk-surface-solid) 92%, var(--nk-surface-sunken));
}

.reader-toolbar :deep(.el-button + .el-button) {
  margin-inline-start: 0;
}

.reader-fold-group {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-sunken);
  flex-shrink: 0;
}

.reader-fold-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 22px;
  padding: 0 9px;
  border: 0;
  border-radius: var(--nk-r-pill);
  background: transparent;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  font-weight: 500;
  letter-spacing: var(--nk-type-note-track);
  cursor: pointer;
  white-space: nowrap;
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease);
}

.reader-fold-btn:hover {
  background: var(--nk-primary-soft);
  color: var(--nk-ink);
}

.reader-fold-btn:active {
  transform: scale(var(--nk-press-sm));
}

.reader-fold-btn:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 1px;
}

.reader-fold-sep {
  width: 1px;
  height: 12px;
  background: var(--nk-line);
  flex-shrink: 0;
}

.reader-tools {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2);
  margin-inline-start: auto;
}

.reader-search {
  display: flex;
  flex: 1 1 155px;
  align-items: center;
  min-width: 0;
  max-width: 320px;
  min-height: 26px;
  border: var(--nk-stroke) solid var(--nk-edge);
  border-radius: var(--nk-r-pill);
  background: var(--nk-surface-solid);
  transition:
    border-color var(--nk-t-base) var(--nk-ease),
    box-shadow var(--nk-t-base) var(--nk-ease);
}

.reader-search:hover {
  border-color: var(--nk-primary);
}

.reader-search:focus-within {
  border-color: var(--nk-primary);
  box-shadow: 0 0 0 3px var(--nk-primary-soft);
}

.reader-search input {
  width: 100%;
  min-width: 50px;
  background: transparent;
  color: inherit;
  border: 0;
  padding: 3px 10px;
  font: inherit;
  font-size: var(--nk-fs-xs);
  line-height: 1.4;
  outline: none;
}

.reader-search input::placeholder {
  color: var(--nk-ink-3);
  opacity: 1;
}

.reader-search__count {
  white-space: nowrap;
  padding-inline: 4px;
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.reader-search__step {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 5px;
  border: 0;
  background: transparent;
  color: var(--nk-ink-2);
  cursor: pointer;
  border-radius: var(--nk-r-pill);
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease);
}

.reader-search__step:not(:disabled):hover {
  background: var(--nk-primary-soft);
  color: var(--nk-ink);
}

.reader-search__step:disabled {
  opacity: 0.4;
  cursor: default;
}

.output-code {
  padding: var(--nk-s-3) var(--nk-s-3) var(--nk-s-3) 0;
  font: 400 var(--nk-fs-sm) / 1.7 var(--nk-font-mono);
  letter-spacing: 0;
  overflow-y: visible;
}

.json-line {
  display: flex;
  align-items: flex-start;
  min-height: 1.7em;
  scroll-margin-block: 120px 12px;
}

/* Highlight tints stay light enough that every code colour keeps 4.5:1 on the
 * highlighted row; the active row is told apart by its warning edge. */
.json-line--match {
  background: color-mix(in srgb, var(--nk-warn) 6%, transparent);
}

.json-line--active {
  background: color-mix(in srgb, var(--nk-warn) 10%, transparent);
  box-shadow: inset 2px 0 var(--nk-warn);
}

.json-line__number {
  flex: 0 0 3.5em;
  padding-inline: 6px 10px;
  text-align: end;
  user-select: none;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
  color: var(--nk-ink-3);
  border-inline-end: 1px solid color-mix(in srgb, var(--nk-line) 40%, transparent);
  margin-inline-end: var(--nk-s-2);
}

.json-line__content {
  display: flex;
  flex: 1;
  min-width: 0;
  padding-inline-start: calc(var(--json-depth) * var(--json-indent, 1.25em));
}

.json-line__tokens {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  min-width: 0;
  -webkit-user-select: text;
  user-select: text;
}

.json-toggle,
.json-toggle-space {
  flex: 0 0 16px;
  width: 16px;
  height: 1.7em;
}

.json-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--nk-ink-2);
  cursor: pointer;
  border-radius: var(--nk-r-mark);
  font: inherit;
  transition: color var(--nk-t-fast) var(--nk-ease);
}

.json-toggle:hover {
  color: var(--nk-primary-ink);
}

/* chev-down: points right while folded, down when open */
.json-toggle__chev {
  transform: rotate(-90deg);
}

.json-toggle__chev.json-toggle--open {
  transform: none;
}

.json-key {
  color: var(--json-key);
}

.json-string {
  color: var(--json-string);
}

.json-number {
  color: var(--json-number);
}

.json-boolean {
  color: var(--json-boolean);
}

.json-punctuation,
.json-open,
.json-close,
.json-null,
.json-preview {
  color: var(--nk-ink-2);
}

.json-size {
  padding-inline-start: var(--nk-s-2);
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-xs);
}

.reader-deferred {
  padding: var(--nk-s-3) var(--nk-s-4) var(--nk-s-4);
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
}

.reader-deferred p {
  margin: 0 0 var(--nk-s-3);
}

.reader-pages {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--nk-s-3);
  align-items: center;
  margin-top: var(--nk-s-3);
  padding: var(--nk-s-3) var(--nk-s-3) var(--nk-s-1);
  border-top: 1px solid color-mix(in srgb, var(--nk-line) 55%, transparent);
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.reader-pages__range {
  font-family: var(--nk-font-num);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
}

.output-text {
  margin: 0;
  padding: var(--nk-s-4);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font: 400 var(--nk-fs-sm) / 1.7 var(--nk-font-mono);
  letter-spacing: 0;
  -webkit-user-select: text;
  user-select: text;
}

.output-link {
  user-select: text;
  padding: 0;
  border: 0;
  background: transparent;
  font: inherit;
  color: var(--nk-primary-ink);
  cursor: pointer;
  text-align: start;
  overflow-wrap: anywhere;
  text-decoration: underline;
}

.json-toggle:focus-visible,
.reader-search__step:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
}

.output-reader--fullscreen {
  --run-radius: var(--nk-r-row);
}

@container run-workbench (max-width: 560px) {
  .reader-search {
    order: -1;
    flex: 1 1 100%;
    max-width: none;
  }

  .reader-tools {
    margin-inline-start: auto;
  }
}

@container run-workbench (max-width: 500px) {
  .output-reader {
    --json-indent: 0.7em;
  }
  .json-line__number {
    flex-basis: 2.75em;
    padding-inline: 4px 6px;
  }
}

@media (max-width: 500px) {
  .output-reader--fullscreen {
    --json-indent: 0.7em;
  }
}

@media (pointer: coarse) {
  .json-toggle {
    min-height: 28px;
  }
  .reader-search__step {
    padding: 8px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .reader-search,
  .reader-search__step,
  .reader-fold-btn,
  .json-toggle {
    transition: none;
  }
}
</style>
