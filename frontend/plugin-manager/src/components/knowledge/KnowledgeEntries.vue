<template>
  <div class="knowledge-entries">
    <div ref="top" class="knowledge-entries__tools">
      <el-input
        v-model="query"
        class="knowledge-entries__search"
        clearable
        :placeholder="w('entries.search')"
        :aria-label="t('knowledge.searchPlaceholder')"
        :title="t('knowledge.searchPlaceholder')"
        data-testid="knowledge-search"
        @keydown="enterKey.down"
        @keyup.enter="enterKey.up(search)"
        @input="searchSoon"
      >
        <template #prefix><NekoIcon :icon="iconSearch" class="knowledge-entries__search-icon" /></template>
      </el-input>
      <el-select
        v-model="packFilter"
        class="knowledge-entries__pack"
        clearable
        :placeholder="t('knowledge.allPacks')"
        :aria-label="t('knowledge.pack')"
        :title="selectedPackTitle"
        data-testid="knowledge-pack-filter"
        @change="search"
      >
        <el-option v-for="pack in packs" :key="pack.pack_id" :label="packOptionLabel(pack)" :value="pack.pack_id">
          <span class="pack-option" :title="packOptionLabel(pack)">
            <span class="pack-option__name">{{ pack.source?.name?.trim() || pack.pack_id }}</span>
            <span v-if="pack.source?.name?.trim() && pack.source.name.trim() !== pack.pack_id" class="pack-option__id">{{ pack.pack_id }}</span>
          </span>
        </el-option>
      </el-select>
      <span class="knowledge-entries__count" aria-live="polite" data-testid="knowledge-entry-count">{{ countLabel }}</span>
    </div>

    <LoadingSpinner v-if="!entries.length && entriesLoading" :loading="true" :text="t('common.loading')" />
    <ConsoleEmpty v-else-if="!entries.length && notReady" :text="notReady" data-testid="knowledge-not-ready" />
    <!-- Nothing found says which of the two it is: nothing there at all, or nothing that fits. -->
    <ConsoleEmpty v-else-if="!entries.length && (narrowed || offset > 0)" :text="w('entries.noMatch')" data-testid="knowledge-no-match">
      <el-button v-if="narrowed" @click="showAll">{{ w('entries.clear') }}</el-button>
    </ConsoleEmpty>
    <ConsoleEmpty v-else-if="!entries.length" :text="w('entries.empty')" :hint="w('entries.emptyHint')" data-testid="knowledge-no-entries">
      <KnowledgeImportButton v-if="!packs.length" />
    </ConsoleEmpty>
    <!-- A page of entries stays, a little dimmed, until the next one is there: the page keeps its height. -->
    <div v-else class="nk-card knowledge-entries__list" :class="{ 'is-loading': entriesLoading }" :aria-busy="entriesLoading">
      <ListRow
        v-for="entry in entries"
        :key="entryRowKey(entry)"
        clickable
        :title="entry.title"
        :sub="entryPreview(entry)"
        :data-entry="entry.title"
        @open="emit('open-entry', entry)"
      >
        <template #meta>
          <span class="entry-meta" :title="entry.pack_id">
            <span v-if="entry.material_type === 'corpus'" class="entry-meta__kind">{{ t('knowledge.typeCorpus') }} ·</span>
            <span class="entry-meta__pack">{{ entry.source?.name || entry.pack_id }}</span>
          </span>
        </template>
        <template #trail><StateDot class="entry-state" :kind="entry.disabled ? 'off' : 'on'" :text="entry.disabled ? w('entries.off') : w('entries.on')" /></template>
      </ListRow>
    </div>
    <!-- On an empty page too (the list got shorter elsewhere): the way back to the one before. -->
    <ConsolePager
      v-if="entries.length || offset > 0"
      :page="page"
      :pages="pages"
      :at="totalEntries === null ? w('entries.page', { page }) : undefined"
      :label="w('entries.pager')"
      :prev-label="t('knowledge.previous')"
      :next-label="t('knowledge.next')"
      @update:page="turn"
    />
  </div>
</template>

<script setup lang="ts">
/** Catalog display and filter inputs; reads and mutations stay on the page. */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { KnowledgeEntry, KnowledgePack } from '@/api/knowledge'
import ConsoleEmpty from '@/components/console/ConsoleEmpty.vue'
import { iconSearch } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import ConsolePager from '@/components/console/ConsolePager.vue'
import ListRow from '@/components/console/ListRow.vue'
import StateDot from '@/components/console/StateDot.vue'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import { ENTRIES_PAGE_SIZE } from '@/composables/useKnowledgeCatalog'
import { motionSuppressed } from '@/motion/runtime'
import { knowledgeEntryKey as entryRowKey } from '@/utils/knowledgeDisplay'
import { useEnterKey } from '@/utils/enterKey'
import KnowledgeImportButton from './KnowledgeImportButton.vue'
import { useKnowledgeWords } from './words'

/** Typing searches once it pauses; Enter searches at once. */
const SEARCH_PAUSE_MS = 400

const props = defineProps<{
  packs: KnowledgePack[]
  entries: KnowledgeEntry[]
  entriesLoading: boolean
  offset: number
  totalEntries: number | null
  hasMore: boolean
  /** The rows shown are those of a search or of one pack. */
  narrowed: boolean
  /** Why there is nothing yet. */
  notReady: string
}>()
const query = defineModel<string>('query', { required: true })
const packFilter = defineModel<string>('packFilter', { required: true })
const emit = defineEmits<{
  search: []
  previous: []
  next: []
  'open-entry': [entry: KnowledgeEntry]
}>()
const { t } = useI18n()
const { w } = useKnowledgeWords()
// Keep the input-method Enter guard with the catalog's search field.
const enterKey = useEnterKey()
const top = ref<HTMLElement | null>(null)

let pause: ReturnType<typeof setTimeout> | null = null
function search() {
  if (pause !== null) clearTimeout(pause)
  pause = null
  emit('search')
}
function searchSoon(value: string) {
  // The field emptied: everything again, at once.
  if (!value) {
    search()
    return
  }
  // Even when it reads as it did at the last search: the list may have been read again meanwhile
  // with what stood here in between.
  if (pause !== null) clearTimeout(pause)
  pause = setTimeout(search, SEARCH_PAUSE_MS)
}
onBeforeUnmount(() => { if (pause !== null) clearTimeout(pause) })

function showAll() {
  query.value = ''
  packFilter.value = ''
  search()
}

const page = computed(() => Math.floor(props.offset / ENTRIES_PAGE_SIZE) + 1)
// A search is not counted by the server: one page more while there is one.
const pages = computed(() => props.totalEntries === null
  ? page.value + (props.hasMore ? 1 : 0)
  : Math.max(page.value, Math.ceil(props.totalEntries / ENTRIES_PAGE_SIZE)))

/** Turned a page: its first rows are looked at first. */
let turnedFrom: number | null = null
function turn(to: number) {
  if (props.entriesLoading) return
  turnedFrom = props.offset
  if (to > page.value) emit('next')
  else emit('previous')
}
watch(() => props.entriesLoading, (loading) => {
  if (loading || turnedFrom === null) return
  const stayed = props.offset === turnedFrom
  turnedFrom = null
  // The page could not be read: still the one that was looked at.
  if (stayed) return
  const main = top.value?.closest<HTMLElement>('.app-main')
  if (!main || !top.value) return
  const above = top.value.getBoundingClientRect().top - main.getBoundingClientRect().top
  if (above >= 0) return
  main.scrollTo({ top: main.scrollTop + above - 16, behavior: motionSuppressed() ? 'auto' : 'smooth' })
}, { flush: 'post' })

const countLabel = computed(() => {
  if (!props.entries.length) return ''
  return props.totalEntries === null
    ? w('entries.range', { from: props.offset + 1, to: props.offset + props.entries.length })
    : w('entries.count', { count: props.totalEntries }, props.totalEntries)
})

function packOptionLabel(pack: KnowledgePack): string {
  const name = pack.source?.name?.trim()
  return name && name !== pack.pack_id ? `${name} (${pack.pack_id})` : pack.pack_id
}

const selectedPackTitle = computed(() => {
  if (!packFilter.value) return undefined
  const selected = props.packs.find((pack) => pack.pack_id === packFilter.value)
  return selected ? packOptionLabel(selected) : packFilter.value
})

function entryPreview(row: KnowledgeEntry): string {
  return String(row.summary || row.content_preview || '').trim()
}
</script>

<style scoped>
.knowledge-entries__tools { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-3) var(--nk-s-4); margin-bottom: var(--nk-s-5); }
.knowledge-entries__search { flex: 0 1 320px; min-width: 200px; }
.knowledge-entries__search-icon { width: 16px; height: 16px; color: var(--nk-ink-3); }
.knowledge-entries__pack { width: 200px; flex: none; }
.knowledge-entries__count { margin-inline-start: auto; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); font-variant-numeric: tabular-nums; }

.knowledge-entries__list { padding: var(--nk-s-2) var(--nk-s-3); transition: opacity var(--nk-t-fast) ease; }
.knowledge-entries__list.is-loading { opacity: .62; }
.entry-meta { display: inline-flex; gap: 6px; max-width: 16em; min-width: 0; }
.entry-meta__kind { color: var(--nk-ink-3); }
.entry-meta__pack { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.entry-state { min-width: 4.7em; }

.pack-option { display: flex; align-items: center; justify-content: space-between; gap: var(--nk-s-2); width: 100%; max-width: min(420px, 78vw); min-width: 0; }
.pack-option__name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pack-option__id { flex-shrink: 0; color: var(--nk-ink-3); font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); letter-spacing: 0; }

@media (max-width: 960px) {
  .knowledge-entries__list :deep(.list-row) { grid-template-columns: minmax(0, 1fr) auto; gap: 4px var(--nk-s-4); }
  .knowledge-entries__list :deep(.list-row__meta) { grid-column: 1; grid-row: 2; }
  .knowledge-entries__list :deep(.list-row__trail) { grid-column: 2; grid-row: 1 / span 2; }
}
@media (max-width: 720px) {
  .knowledge-entries__search { flex: 1 1 100%; }
  .knowledge-entries__pack { flex: 1 1 160px; width: auto; }
}
@media (prefers-reduced-motion: reduce) { .knowledge-entries__list { transition: none; } }
</style>
