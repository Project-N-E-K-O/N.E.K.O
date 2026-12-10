<template>
  <section class="catalog-card nk-card">
    <div class="toolbar catalog-toolbar">
      <el-input
        v-model="query"
        clearable
        :placeholder="t('knowledge.searchPlaceholder')"
        @keydown="enterKey.down"
        @keyup.enter="enterKey.up(() => emit('search'))"
        @clear="emit('search')"
      />
      <el-select
        v-model="packFilter"
        clearable
        :placeholder="t('knowledge.allPacks')"
        :title="selectedPackTitle"
        @change="emit('search')"
      >
        <el-option
          v-for="pack in packs"
          :key="pack.pack_id"
          :label="packOptionLabel(pack)"
          :value="pack.pack_id"
        >
          <span class="pack-option" :title="packOptionLabel(pack)">
            <span class="pack-option__name">{{ pack.source?.name?.trim() || pack.pack_id }}</span>
            <span
              v-if="pack.source?.name?.trim() && pack.source.name.trim() !== pack.pack_id"
              class="pack-option__id"
            >
              {{ pack.pack_id }}
            </span>
          </span>
        </el-option>
      </el-select>
      <el-button type="primary" @click="emit('search')">{{ t('common.search') }}</el-button>
    </div>

    <div class="table-shell">
      <el-table :data="entries" v-loading="entriesLoading" :row-key="entryRowKey" :empty-text="t('knowledge.noEntries')">
        <el-table-column :label="t('knowledge.entryTitle')" min-width="160">
          <template #default="scope">
            <button type="button" class="link-cell" :title="scope.row.title" @click="emit('open-entry', scope.row)">
              {{ scope.row.title }}
            </button>
          </template>
        </el-table-column>
        <el-table-column :label="t('knowledge.summary')" min-width="210" show-overflow-tooltip>
          <template #default="scope">
            <span class="summary-cell">{{ entryPreview(scope.row) }}</span>
          </template>
        </el-table-column>
        <el-table-column :label="t('knowledge.pack')" width="144" show-overflow-tooltip>
          <template #default="scope">
            <span class="pack-cell" :title="scope.row.pack_id">{{ scope.row.source?.name || scope.row.pack_id }}</span>
          </template>
        </el-table-column>
        <el-table-column :label="t('knowledge.materialType')" width="96">
          <template #default="scope">
            <span
              class="material-indicator"
              :class="scope.row.material_type === 'corpus' ? 'material-indicator--corpus' : 'material-indicator--knowledge'"
            >
              <span
                class="kn-status-dot"
                :class="scope.row.material_type === 'corpus' ? 'kn-status-dot--corpus' : 'kn-status-dot--primary'"
                aria-hidden="true"
              />
              <span class="nk-capbox">{{ materialTypeLabel(scope.row.material_type) }}</span>
            </span>
          </template>
        </el-table-column>
        <el-table-column :label="t('knowledge.entryEnabled')" width="88" align="center">
          <template #default="scope">
            <el-switch
              size="small"
              :model-value="!scope.row.disabled"
              :loading="pendingEntries.has(entryRowKey(scope.row))"
              :aria-label="t('knowledge.entryEnabled')"
              @change="emit('toggle-entry', scope.row, !$event)"
            />
          </template>
        </el-table-column>
        <el-table-column :label="t('knowledge.actions')" min-width="104" align="right">
          <template #default="scope">
            <el-button size="small" type="primary" plain @click="emit('open-entry', scope.row)">
              {{ t('knowledge.details') }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <footer class="pager">
      <span class="pager__range kn-num">{{ pageRangeLabel }}</span>
      <div class="pager__actions">
        <el-button size="small" :disabled="offset === 0 || entriesLoading" @click="emit('previous')">
          {{ t('knowledge.previous') }}
        </el-button>
        <el-button size="small" :disabled="!hasMore || entriesLoading" @click="emit('next')">
          {{ t('knowledge.next') }}
        </el-button>
      </div>
    </footer>
  </section>
</template>

<script setup lang="ts">
/** Catalog display and filter inputs; reads and mutations stay on the page. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { KnowledgeEntry, KnowledgeMaterialType, KnowledgePack } from '@/api/knowledge'
import { knowledgeEntryKey as entryRowKey } from '@/utils/knowledgeDisplay'
import { useEnterKey } from '@/utils/enterKey'

const props = defineProps<{
  packs: KnowledgePack[]
  entries: KnowledgeEntry[]
  entriesLoading: boolean
  offset: number
  totalEntries: number | null
  hasMore: boolean
  pendingEntries: ReadonlySet<string>
}>()
const query = defineModel<string>('query', { required: true })
const packFilter = defineModel<string>('packFilter', { required: true })
const emit = defineEmits<{
  search: []
  previous: []
  next: []
  'open-entry': [entry: KnowledgeEntry]
  'toggle-entry': [entry: KnowledgeEntry, disabled: boolean]
}>()
const { t } = useI18n()
// Keep the input-method Enter guard with the catalog's search field.
const enterKey = useEnterKey()
const EMPTY_MARK = '—'

function packOptionLabel(pack: KnowledgePack): string {
  const name = pack.source?.name?.trim()
  return name && name !== pack.pack_id ? `${name} (${pack.pack_id})` : pack.pack_id
}

const selectedPackTitle = computed(() => {
  if (!packFilter.value) return undefined
  const selected = props.packs.find((pack) => pack.pack_id === packFilter.value)
  return selected ? packOptionLabel(selected) : packFilter.value
})

const pageRangeLabel = computed(() => {
  if (!props.entries.length) return '0'
  const from = props.offset + 1
  const to = props.offset + props.entries.length
  return props.totalEntries === null
    ? t('knowledge.pageRange', { from, to })
    : t('knowledge.pageRangeTotal', { from, to, total: props.totalEntries })
})

function materialTypeLabel(type: KnowledgeMaterialType | string | null | undefined): string {
  return type === 'corpus' ? t('knowledge.typeCorpus') : t('knowledge.typeKnowledge')
}

function entryPreview(row: KnowledgeEntry): string {
  return String(row.summary || row.content_preview || '').trim() || EMPTY_MARK
}
</script>

<!-- Scope shared table chrome to this component, never to unrelated pages. -->
<style scoped src="./knowledgeTables.css"></style>

<style scoped>
.catalog-card {
  overflow: hidden;
  min-width: 0;
}

.catalog-toolbar {
  padding: var(--nk-s-4) var(--nk-s-5);
  border-bottom: 1px solid var(--nk-line);
}

.pack-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2);
  width: 100%;
  max-width: min(420px, 78vw);
  min-width: 0;
}

.pack-option__name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pack-option__id {
  flex-shrink: 0;
  color: var(--nk-ink-3);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
}

.link-cell {
  display: block;
  max-width: 100%;
  padding: 0;
  overflow: hidden;
  border: 0;
  background: none;
  color: var(--nk-ink);
  font: inherit;
  font-weight: 500;
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  transition: color var(--nk-t-fast) var(--nk-ease);
}

.link-cell:hover,
.link-cell:focus-visible {
  color: var(--nk-primary-ink);
}

.link-cell:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
  border-radius: var(--nk-r-mark);
}

.summary-cell {
  color: var(--nk-ink-2);
}

.pack-cell {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
}

/* De-pilled pure-typographic material type indicator */
.material-indicator {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: var(--nk-type-note-track);
  white-space: nowrap;
}

.material-indicator--knowledge {
  color: var(--nk-primary-ink);
}

.material-indicator--corpus {
  color: var(--code-number, var(--nk-ok));
}

.kn-status-dot--corpus {
  background: var(--code-number, var(--nk-ok));
}

.material-indicator .kn-status-dot {
  width: 6px;
  height: 6px;
}

.pager {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-3);
  padding: var(--nk-s-3) var(--nk-s-5);
  border-top: 1px solid var(--nk-line);
}

.pager__range {
  color: var(--nk-ink-2);
  font-size: var(--nk-fs-xs);
}

.pager__actions {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
}

@media (max-width: 640px) {
  .catalog-toolbar,
  .pager {
    padding: var(--nk-s-3) var(--nk-s-4);
  }
}

@media (prefers-reduced-motion: reduce) {
  .link-cell {
    transition: none;
  }
}
</style>
