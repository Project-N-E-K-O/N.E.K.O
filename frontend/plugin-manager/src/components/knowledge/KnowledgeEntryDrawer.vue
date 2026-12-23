<template>
  <!-- One entry, opened from its row: what it says, the words that bring it up, and whether she uses it. -->
  <ConsoleDrawer
    v-model="drawerOpen"
    :title="selectedEntry?.title ?? ''"
    :close-label="t('common.close')"
    size="min(560px, calc(100vw - 48px))"
    drawer-class="knowledge-entry-drawer"
    testid="knowledge-entry-drawer"
  >
    <template #sub>
      <span v-if="selectedEntry" class="entry-drawer__sub">
        <StateDot :kind="selectedEntry.disabled ? 'off' : 'on'" :text="selectedEntry.disabled ? w('entries.off') : w('entries.on')" />
        <span class="entry-drawer__from" :title="selectedEntry.pack_id">{{ w('entries.from', { name: selectedEntry.source?.name || selectedEntry.pack_id }) }}</span>
        <span class="entry-drawer__kind">{{ selectedEntry.material_type === 'corpus' ? t('knowledge.typeCorpus') : t('knowledge.typeKnowledge') }}</span>
      </span>
    </template>

    <div v-if="selectedEntry" class="entry-drawer">
      <section v-if="selectedEntry.summary" class="entry-part">
        <h3 class="entry-part__title">{{ t('knowledge.summary') }}</h3>
        <p class="entry-part__text">{{ selectedEntry.summary }}</p>
      </section>

      <section class="entry-part">
        <h3 class="entry-part__title">{{ t('knowledge.content') }}</h3>
        <p class="entry-part__text entry-part__text--full" data-testid="knowledge-entry-content">{{ selectedEntry.content }}</p>
      </section>

      <section v-for="group in termGroups" :key="group.key" class="entry-part" :data-terms="group.key">
        <h3 class="entry-part__title">{{ group.label }}</h3>
        <div class="entry-words">
          <span v-for="value in group.values" :key="value" class="entry-word">{{ value }}</span>
        </div>
      </section>

      <section v-if="selectedEntry.source?.homepage || selectedEntry.source?.license" class="entry-part">
        <h3 class="entry-part__title">{{ t('knowledge.source') }}</h3>
        <dl class="entry-facts">
          <template v-if="selectedEntry.source?.homepage">
            <dt>{{ t('knowledge.homepage') }}</dt>
            <dd><a href="#" class="entry-facts__link" @click.prevent="openExternalUrl(selectedEntry.source.homepage)">{{ selectedEntry.source.homepage }}</a></dd>
          </template>
          <template v-if="selectedEntry.source?.license">
            <dt>{{ t('knowledge.license') }}</dt>
            <dd>{{ selectedEntry.source.license }}</dd>
          </template>
        </dl>
      </section>

      <section class="entry-part entry-part--set">
        <KnowledgeRow :name="w('entries.use')" :hint="w('entries.useHint')">
          <el-switch
            :model-value="!selectedEntry.disabled"
            :loading="pending"
            :aria-label="w('entries.use')"
            data-testid="knowledge-entry-switch"
            @change="emit('toggle', selectedEntry, !$event)"
          />
        </KnowledgeRow>
      </section>
    </div>
  </ConsoleDrawer>
</template>

<script setup lang="ts">
/** Entry detail presentation; the page keeps request identity and write reconciliation. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { KnowledgeEntryDetail } from '@/api/knowledge'
import ConsoleDrawer from '@/components/console/ConsoleDrawer.vue'
import StateDot from '@/components/console/StateDot.vue'
import { openExternalUrl } from '@/utils/openExternal'
import KnowledgeRow from './KnowledgeRow.vue'
import { useKnowledgeWords } from './words'

const props = defineProps<{ selectedEntry: KnowledgeEntryDetail | null; pending: boolean }>()
const emit = defineEmits<{ toggle: [entry: KnowledgeEntryDetail, disabled: boolean] }>()
const drawerOpen = defineModel<boolean>({ required: true })
const { t } = useI18n()
const { w } = useKnowledgeWords()

const termGroups = computed(() => {
  const entry = props.selectedEntry
  if (!entry) return []
  return [
    { key: 'alias', label: t('knowledge.aliasTerms'), values: uniqueTerms(entry.terms?.alias) },
    { key: 'recognition', label: t('knowledge.recognitionPhrases'), values: uniqueTerms(entry.terms?.recognition) },
    { key: 'tags', label: t('knowledge.tags'), values: uniqueTerms(entry.tags) },
  ].filter((group) => group.values.length > 0)
})

function uniqueTerms(values: unknown): string[] {
  if (!Array.isArray(values)) return []
  return [...new Set(values.map((value) => String(value ?? '').trim()).filter(Boolean))]
}
</script>

<style scoped>
.entry-drawer__sub { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 6px var(--nk-s-4); }
.entry-drawer__from { overflow-wrap: anywhere; }
.entry-drawer__kind { color: var(--nk-ink-3); }

/* One sheet: the parts are divided by a thin line, nothing gets a box of its own. */
.entry-part { padding: var(--nk-s-5) 0; }
.entry-part:first-child { padding-top: 0; }
.entry-part + .entry-part { border-top: 1px solid var(--nk-line); }
.entry-part__title { margin: 0 0 var(--nk-s-2); color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.entry-part__text { margin: 0; color: var(--nk-ink); font-size: var(--nk-fs-md); line-height: 1.75; overflow-wrap: anywhere; -webkit-user-select: text; user-select: text; }
.entry-part__text--full { white-space: pre-wrap; }
.entry-part--set { padding: var(--nk-s-1) 0 0; }

.entry-words { display: flex; flex-wrap: wrap; gap: var(--nk-s-2); min-width: 0; }
.entry-word { display: inline-flex; align-items: center; min-height: 24px; max-width: 100%; padding: 2px 10px; box-sizing: border-box; border-radius: var(--nk-r-pill); background: var(--nk-surface-sunken); color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); overflow-wrap: anywhere; -webkit-user-select: text; user-select: text; }

.entry-facts { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px var(--nk-s-5); margin: 0; font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.entry-facts dt { color: var(--nk-ink-3); }
.entry-facts dd { margin: 0; min-width: 0; color: var(--nk-ink); overflow-wrap: anywhere; -webkit-user-select: text; user-select: text; }
.entry-facts__link { color: var(--nk-primary-ink); letter-spacing: 0; }
</style>
