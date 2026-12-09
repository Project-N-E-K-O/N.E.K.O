<template>
  <el-drawer v-model="drawerOpen" class="knowledge-entry-drawer" size="min(600px, 94vw)">
    <template #header>
      <div v-if="selectedEntry" class="entry-drawer-header">
        <h2 class="entry-drawer-title" :title="selectedEntry.title">{{ selectedEntry.title }}</h2>
        <div class="entry-drawer-meta">
          <span
            class="entry-meta-item"
            :class="selectedEntry.disabled ? 'entry-meta-item--danger' : 'entry-meta-item--ok'"
          >
            <span
              class="entry-dot"
              :class="selectedEntry.disabled ? 'entry-dot--danger' : 'entry-dot--ok'"
              aria-hidden="true"
            />
            <span class="nk-capbox">
              {{ selectedEntry.disabled ? t('knowledge.entryDisabled') : t('knowledge.entryEnabled') }}
            </span>
          </span>
          <span class="entry-meta-sep" aria-hidden="true">·</span>
          <span
            class="entry-meta-item"
            :class="selectedEntry.material_type === 'corpus' ? 'entry-meta-item--corpus' : 'entry-meta-item--primary'"
          >
            {{ materialTypeLabel(selectedEntry.material_type) }}
          </span>
          <span class="entry-meta-sep" aria-hidden="true">·</span>
          <span class="entry-meta-item entry-meta-item--pack" :title="selectedEntry.pack_id">
            {{ selectedEntry.source?.name || selectedEntry.pack_id }}
          </span>
        </div>
      </div>
    </template>

    <div v-if="selectedEntry" class="entry-drawer-body">
      <section class="entry-section">
        <h3 class="entry-section__label">{{ t('knowledge.summary') }}</h3>
        <p class="entry-summary">{{ selectedEntry.summary || EMPTY_MARK }}</p>
      </section>

      <section v-if="selectedEntryTermGroups.length" class="entry-section">
        <h3 class="entry-section__label">{{ t('knowledge.terms') }}</h3>
        <div class="term-groups">
          <div v-for="group in selectedEntryTermGroups" :key="group.key" class="term-group">
            <span class="term-group__label">{{ group.label }}</span>
            <div class="token-list">
              <span v-for="value in group.values" :key="value" class="entry-token">{{ value }}</span>
            </div>
          </div>
        </div>
      </section>

      <section v-if="selectedEntry.tags?.length" class="entry-section">
        <h3 class="entry-section__label">{{ t('knowledge.tags') }}</h3>
        <div class="token-list">
          <span v-for="tag in selectedEntry.tags" :key="tag" class="entry-token">{{ tag }}</span>
        </div>
      </section>

      <section class="entry-section">
        <h3 class="entry-section__label">{{ t('knowledge.content') }}</h3>
        <pre class="entry-content">{{ selectedEntry.content }}</pre>
      </section>

      <section class="entry-section">
        <h3 class="entry-section__label">{{ t('knowledge.source') }}</h3>
        <dl class="source-kv">
          <div class="source-kv__row">
            <dt>{{ t('knowledge.pack') }}</dt>
            <dd>
              <span>{{ selectedEntry.source?.name || EMPTY_MARK }}</span>
              <code class="source-kv__mono">{{ selectedEntry.pack_id }}</code>
            </dd>
          </div>
          <div class="source-kv__row">
            <dt>{{ t('knowledge.homepage') }}</dt>
            <dd>
              <a
                v-if="selectedEntry.source?.homepage"
                href="#"
                class="source-kv__link"
                @click.prevent="openExternalUrl(selectedEntry.source.homepage)"
              >{{ selectedEntry.source.homepage }}</a>
              <span v-else class="source-kv__empty">{{ EMPTY_MARK }}</span>
            </dd>
          </div>
          <div class="source-kv__row">
            <dt>{{ t('knowledge.license') }}</dt>
            <dd>
              <span v-if="selectedEntry.source?.license">{{ selectedEntry.source.license }}</span>
              <span v-else class="source-kv__empty">{{ EMPTY_MARK }}</span>
            </dd>
          </div>
        </dl>
      </section>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
/** Entry detail presentation; the page keeps request identity and write reconciliation. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { KnowledgeEntryDetail, KnowledgeMaterialType } from '@/api/knowledge'
import { openExternalUrl } from '@/utils/openExternal'

const props = defineProps<{ selectedEntry: KnowledgeEntryDetail | null }>()
const drawerOpen = defineModel<boolean>({ required: true })
const { t } = useI18n()
const EMPTY_MARK = '—'
const selectedEntryTermGroups = computed(() => {
  const entry = props.selectedEntry
  if (!entry) return []
  return [
    { key: 'alias', label: t('knowledge.aliasTerms'), values: uniqueTerms(entry.terms?.alias) },
    { key: 'recognition', label: t('knowledge.recognitionPhrases'), values: uniqueTerms(entry.terms?.recognition) },
  ].filter((group) => group.values.length > 0)
})

function materialTypeLabel(type: KnowledgeMaterialType | string | null | undefined): string {
  return type === 'corpus' ? t('knowledge.typeCorpus') : t('knowledge.typeKnowledge')
}

function uniqueTerms(values: unknown): string[] {
  if (!Array.isArray(values)) return []
  return [...new Set(values.map((value) => String(value ?? '').trim()).filter(Boolean))]
}
</script>

<style scoped>
:global(.knowledge-entry-drawer) {
  min-width: 0;
}

:global(.knowledge-entry-drawer .el-drawer__header) {
  margin: 0;
  padding: var(--nk-s-5) var(--nk-s-6) var(--nk-s-4);
  border-bottom: 1px solid var(--nk-line);
}

:global(.knowledge-entry-drawer .el-drawer__body) {
  padding: 0;
  color: var(--nk-ink-2);
}

.entry-drawer-header {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  min-width: 0;
}

.entry-drawer-title {
  margin: 0;
  color: var(--nk-ink);
  font: var(--nk-type-card);
  letter-spacing: var(--nk-type-card-track);
  line-height: 1.35;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  line-clamp: 3;
  overflow: hidden;
}

/* Pure-typographic header metadata strip (zero pill tags) */
.entry-drawer-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
  min-width: 0;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
}

.entry-meta-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
  color: var(--nk-ink-2);
}

.entry-meta-item--ok {
  color: var(--nk-ok);
}

.entry-meta-item--danger {
  color: var(--nk-danger);
}

.entry-meta-item--primary {
  color: var(--nk-primary-ink);
}

.entry-meta-item--corpus {
  color: var(--code-number, var(--nk-ok));
}

.entry-meta-item--pack {
  font-weight: 400;
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
}

.entry-meta-sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.entry-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}

.entry-dot--ok {
  background: var(--nk-ok);
}

.entry-dot--danger {
  background: var(--nk-danger);
}

/* Single-layer hairline reading flow (no card-inside-drawer boxes) */
.entry-drawer-body {
  display: flex;
  flex-direction: column;
  padding: var(--nk-s-5) var(--nk-s-6) var(--nk-s-8);
}

.entry-section {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  min-width: 0;
  padding: var(--nk-s-4) 0;
}

.entry-section:first-child {
  padding-top: 0;
}

.entry-section + .entry-section {
  border-top: 1px solid var(--nk-line);
}

.entry-section__label {
  margin: 0;
  color: var(--nk-ink-3);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  font-weight: 500;
}

.entry-summary {
  margin: 0;
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  line-height: 1.75;
  overflow-wrap: anywhere;
}

.term-groups {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
}

.term-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.term-group__label {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
}

.token-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

/* Quiet flat token chip (replaces heavy bordered pill clouds) */
.entry-token {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  padding: 3px 10px;
  border-radius: var(--nk-r-row);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink);
  font-size: var(--nk-fs-xs);
  font-weight: 400;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.entry-content {
  max-height: 360px;
  margin: 0;
  padding: var(--nk-s-4);
  overflow: auto;
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  color: var(--nk-ink);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  letter-spacing: 0;
  line-height: 1.75;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

/* Hairline .nk-kv-style source metadata table */
.source-kv {
  display: flex;
  flex-direction: column;
  margin: 0;
}

.source-kv__row {
  display: grid;
  grid-template-columns: minmax(76px, 96px) minmax(0, 1fr);
  gap: var(--nk-s-3);
  align-items: baseline;
  padding: 8px 0;
}

.source-kv__row + .source-kv__row {
  border-top: 1px dashed var(--nk-line);
}

.source-kv__row dt {
  color: var(--nk-ink-3);
  font-size: var(--nk-fs-xs);
  font-weight: 400;
}

.source-kv__row dd {
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  color: var(--nk-ink);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  overflow-wrap: anywhere;
}

.source-kv__mono {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 400;
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.source-kv__link {
  color: var(--nk-primary-ink);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 400;
  letter-spacing: 0;
  text-decoration: none;
  overflow-wrap: anywhere;
}

.source-kv__link:hover {
  text-decoration: underline;
}

.source-kv__empty {
  color: var(--nk-ink-3);
  font-weight: 400;
}

@media (max-width: 640px) {
  :global(.knowledge-entry-drawer .el-drawer__header) {
    padding: var(--nk-s-4);
  }

  .entry-drawer-body {
    padding: var(--nk-s-4) var(--nk-s-4) var(--nk-s-6);
  }

  .source-kv__row {
    grid-template-columns: minmax(0, 1fr);
    gap: 2px;
  }
}
</style>
