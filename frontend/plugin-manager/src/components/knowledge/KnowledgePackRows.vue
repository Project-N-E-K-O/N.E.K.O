<template>
  <!-- The packs, one to a row: the row opens its drawer, the switch says whether she uses it. -->
  <div class="nk-card knowledge-packs" data-testid="knowledge-packs">
    <ListRow v-for="pack in packs" :key="pack.pack_id" class="pack-row" :class="{ 'pack-row--off': pack.enabled === false }" :data-pack-id="pack.pack_id">
      <template #title>
        <button type="button" class="pack-row__open" :aria-label="w('packs.openLabel', { name: nameOf(pack) })" @click="emit('open-pack', pack)">
          {{ nameOf(pack) }}
        </button>
      </template>
      <template v-if="lineOf(pack)" #sub>{{ lineOf(pack) }}</template>
      <template #meta>
        <span class="pack-row__meta">
          <span v-if="updates?.running[pack.pack_id]">{{ t('knowledge.updatingPack') }}</span>
          <el-button v-else-if="updates?.find(pack.pack_id)" class="pack-row__switch" link type="primary"
            @click.stop="updates.manual(pack.pack_id)">{{ t(updates.failed[pack.pack_id] ? 'common.retry' : 'knowledge.availableUpdates') }}</el-button>
          <StateDot v-if="stateOf(pack)" :kind="stateOf(pack)!.kind" :text="stateOf(pack)!.text" :title="stateOf(pack)!.hint" />
          <span class="pack-row__count">{{ countOf(pack) }}</span>
        </span>
      </template>
      <template #trail>
        <el-switch
          class="pack-row__switch"
          :model-value="pack.enabled !== false"
          :disabled="pack.broken || pack.retained || pendingPacks.has(pack.pack_id)"
          :aria-label="w('packs.switchLabel', { name: nameOf(pack) })"
          :title="t('knowledge.packEnabled')"
          :data-testid="`pack-enabled-${pack.pack_id}`"
          @change="emit('enabled', pack, Boolean($event))"
        />
      </template>
    </ListRow>
  </div>
</template>

<script setup lang="ts">
/** Presentation only: admission and consent stay on the page (views/KnowledgeManager.vue). */
import { useKnowledgeUpdates } from '@/composables/useKnowledgeUpdates'
import { useI18n } from 'vue-i18n'
import type { KnowledgePack } from '@/api/knowledge'
import { vectorModelIssue } from '@/utils/knowledgeDisplay'
import ListRow from '@/components/console/ListRow.vue'
import StateDot, { type StateKind } from '@/components/console/StateDot.vue'
import { useKnowledgeWords } from './words'

defineProps<{ packs: readonly KnowledgePack[]; pendingPacks: ReadonlySet<string> }>()
const emit = defineEmits<{ enabled: [pack: KnowledgePack, enabled: boolean]; 'open-pack': [pack: KnowledgePack] }>()
const { t } = useI18n()
const updates = useKnowledgeUpdates()
const { w } = useKnowledgeWords()

const nameOf = (pack: KnowledgePack) => pack.source?.name || pack.pack_id

/** What went wrong or is gone, in a line under the name; nothing for a pack that is fine. */
function lineOf(pack: KnowledgePack): string {
  if (pack.broken) return t('knowledge.brokenHint')
  return pack.retained ? t('knowledge.retainedPack') : ''
}

/** What is under way or wrong; how its index stands otherwise is in its drawer. */
function stateOf(pack: KnowledgePack): { kind: StateKind; text: string; hint?: string } | null {
  if (pack.broken) return { kind: 'error', text: t('knowledge.brokenTag') }
  if (pack.retained) return null
  const issue = vectorModelIssue(pack.vector_state)
  if (issue) return { kind: pack.vector_state === 'model_disabled' ? 'off' : 'error', text: t(issue.label), hint: t(issue.hint) }
  const index = t('knowledge.vectorCounts', { ready: pack.chunks_ready, total: pack.chunks_total })
  if (pack.vector_state === 'building') return { kind: 'update', text: t('knowledge.vectorBuilding'), hint: index }
  if (pack.vector_state === 'partial') return { kind: 'wait', text: t('knowledge.vectorPartial'), hint: index }
  return null
}

function countOf(pack: KnowledgePack): string {
  const parts = pack.retained ? [] : [w('packs.rowCount', { count: pack.entries ?? 0 }, pack.entries ?? 0)]
  if (pack.disabled_entries > 0) parts.push(w('overview.entriesOff', { count: pack.disabled_entries }))
  const origin = pack.origin ?? (pack.subscription ? 'market' : 'builtin')
  parts.push(origin === 'imported' ? w('packs.own') : origin === 'market' ? w('packs.market') : t('knowledge.originBuiltin'))
  return parts.join(' · ')
}
</script>

<style scoped>
.knowledge-packs { padding: var(--nk-s-2) var(--nk-s-3); }
/* The whole row opens the drawer (the name's button is stretched over it); the switch stays above. */
.pack-row { position: relative; transition: background-color var(--nk-t-base) ease; }
.pack-row:hover { background: var(--nk-primary-soft); }
.pack-row:hover + .pack-row { box-shadow: none; }
.pack-row__open { max-width: 100%; padding: 0; border: 0; background: none; color: inherit; font: inherit; letter-spacing: inherit; text-align: left; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer; }
.pack-row__open::after { content: ''; position: absolute; inset: 0; border-radius: var(--nk-r-row); }
.pack-row__open:focus-visible { outline: none; }
.pack-row__open:focus-visible::after { outline: 2px solid var(--nk-primary); outline-offset: -2px; }
.pack-row--off .pack-row__open { color: var(--nk-ink-2); }
.pack-row__meta { display: inline-flex; align-items: center; gap: var(--nk-s-5); }
.pack-row__count { font-variant-numeric: tabular-nums; }
.pack-row__switch { position: relative; z-index: 1; }
/* No room for both: how many entries goes under the name. */
@media (max-width: 960px) {
  .pack-row { grid-template-columns: minmax(0, 1fr) auto; gap: 4px var(--nk-s-4); }
  .pack-row :deep(.list-row__meta) { grid-column: 1; grid-row: 2; white-space: normal; }
  .pack-row :deep(.list-row__trail) { grid-column: 2; grid-row: 1 / span 2; }
  .pack-row__meta { flex-wrap: wrap; gap: 4px var(--nk-s-4); }
}
@media (prefers-reduced-motion: reduce) { .pack-row { transition: none; } }
</style>
