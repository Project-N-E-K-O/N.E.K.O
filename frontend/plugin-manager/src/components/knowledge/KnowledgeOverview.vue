<template>
  <div v-loading="loading && !status" class="knowledge-overview">
    <template v-if="status">
      <!-- Something to look at: one line of words, not a banner. -->
      <p v-if="brokenPacks.length" class="knowledge-overview__attention" role="status" data-testid="knowledge-attention">
        <i class="knowledge-overview__attention-dot" aria-hidden="true" />
        <span>{{ w('packs.broken', { packs: brokenPacks.join(', ') }) }}</span>
        <span class="knowledge-overview__attention-why">{{ t('knowledge.brokenHint') }}</span>
      </p>

      <!-- The switch over all of it, the three numbers, and how the index stands. -->
      <section class="nk-card knowledge-master">
        <KnowledgeRow :name="w('overview.master')" :hint="status.state === 'ready' && status.enabled !== true ? w('overview.masterOffHint') : w('overview.masterHint')">
          <el-switch
            :model-value="status.enabled === true"
            :loading="savingEnabled"
            :disabled="status.state !== 'ready'"
            :aria-label="w('overview.master')"
            data-testid="knowledge-global-switch"
            @change="emit('enabled', Boolean($event))"
          />
        </KnowledgeRow>

        <dl v-if="status.state === 'ready'" class="knowledge-numbers">
          <div v-for="number in numbers" :key="number.id" class="knowledge-numbers__item" :data-number="number.id" :title="number.title">
            <dt class="knowledge-numbers__label">
              {{ number.label }}<span v-if="number.note" class="knowledge-numbers__note"> · {{ number.note }}</span>
            </dt>
            <dd class="knowledge-numbers__value">{{ number.value }}</dd>
          </div>
        </dl>

        <p class="knowledge-foot" data-testid="knowledge-state">
          <StateDot :kind="serviceKind" :text="serviceText" />
          <span v-if="serviceWhy" class="knowledge-foot__part">{{ serviceWhy }}</span>
          <template v-if="status.state === 'ready'">
            <span class="knowledge-foot__part" :title="t(embedding.hint)" data-testid="knowledge-index">
              {{ indexText }}<template v-if="(status.chunks_failed ?? 0) > 0"> · <span class="knowledge-foot__warn">{{ t('knowledge.chunksFailed', { count: status.chunks_failed }) }}</span></template>
            </span>
            <span class="knowledge-foot__part" :title="t(embedding.hint)">{{ t(embedding.label) }}<code v-if="status.embedding?.model_id" class="knowledge-foot__mono">{{ status.embedding.model_id }}</code></span>
          </template>
        </p>
      </section>

      <template v-if="status.state === 'ready'">
        <KnowledgeSection v-if="packs.length" class="knowledge-overview__packs" :title="t('knowledge.tabPacks')">
          <template #aside>
            <router-link class="knowledge-link" :to="PACKS_TAB">
              {{ packs.length > SHOWN ? w('overview.all', { count: packs.length }) : w('overview.manage') }}
            </router-link>
          </template>
          <KnowledgePackRows :packs="packs.slice(0, SHOWN)" :pending-packs="pendingPacks" @enabled="(pack, on) => emit('pack-enabled', pack, on)" @open-pack="emit('open-pack', $event)" />
        </KnowledgeSection>
        <ConsoleEmpty v-else-if="packsLoaded" :text="w('packs.empty')" :hint="w('packs.emptyHint')" data-testid="knowledge-empty">
          <KnowledgeImportButton />
        </ConsoleEmpty>
      </template>
    </template>

    <ConsoleEmpty v-else-if="!loading" :text="t('knowledge.loadFailed')" data-testid="knowledge-load-failed">
      <el-button @click="emit('retry')">{{ t('market.retry') }}</el-button>
    </ConsoleEmpty>
  </div>
</template>

<script setup lang="ts">
/** Overview presentation only; the page owns status loading and the writes. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { KnowledgePack, KnowledgeStatus } from '@/api/knowledge'
import ConsoleEmpty from '@/components/console/ConsoleEmpty.vue'
import StateDot, { type StateKind } from '@/components/console/StateDot.vue'
import { embeddingIssues, vectorProgressPercent } from '@/utils/knowledgeDisplay'
import KnowledgeImportButton from './KnowledgeImportButton.vue'
import KnowledgePackRows from './KnowledgePackRows.vue'
import KnowledgeRow from './KnowledgeRow.vue'
import KnowledgeSection from './KnowledgeSection.vue'
import { useKnowledgeWords } from './words'

/** As many packs as fit under the numbers; the packs tab has them all. */
const SHOWN = 6
const PACKS_TAB = '/knowledge?tab=packs'

const props = defineProps<{
  status: KnowledgeStatus | null
  packs: KnowledgePack[]
  loading: boolean
  packsLoaded: boolean
  savingEnabled: boolean
  pendingPacks: ReadonlySet<string>
}>()
const emit = defineEmits<{
  enabled: [enabled: boolean]
  'pack-enabled': [pack: KnowledgePack, enabled: boolean]
  'open-pack': [pack: KnowledgePack]
  retry: []
}>()
const { t } = useI18n()
const { w } = useKnowledgeWords()

const serviceKind = computed<StateKind>(() => {
  if (props.status?.state === 'ready') return 'on'
  return props.status?.state === 'starting' ? 'wait' : 'error'
})

const serviceText = computed(() => {
  const state = props.status?.state
  if (state === 'starting') return t('knowledge.startingHint')
  if (state !== 'ready') return t('knowledge.unavailableHint')
  return `${t('knowledge.stateReady')} · ${props.status?.tool_available ? t('knowledge.toolOffered') : t('knowledge.toolNotOffered')}`
})

/** Why it did not start. */
const serviceWhy = computed(() => {
  const code = String(props.status?.error_code || '').trim()
  if (props.status?.state !== 'unavailable' || !code) return ''
  if (code === 'registry_invalid') return t('knowledge.statusErrorRegistryInvalid')
  return t('knowledge.statusErrorGeneric', { code })
})

const brokenPacks = computed(() => {
  const names = new Map(props.packs.map((pack) => [pack.pack_id, pack.source?.name || pack.pack_id]))
  const fromPacks = props.packs.filter((pack) => pack.broken).map((pack) => pack.pack_id)
  return [...new Set([...(props.status?.broken_packs ?? []), ...fromPacks])].map((id) => names.get(id) ?? id)
})

interface Figure { id: string; value: number | string; label: string; note: string; title?: string }
const numbers = computed<Figure[]>(() => {
  const entries = props.status?.entries ?? 0
  // A pack removed but for its documents is listed (to get them back), not counted.
  const installed = props.packs.filter((pack) => !pack.retained)
  const packs = installed.length
  const disabled = props.status?.disabled_entries ?? 0
  // Both kinds there: how many of each, with their entries when pointed at.
  const kinds = [false, true].map((corpus) => {
    const own = installed.filter((pack) => (pack.effective_material_type === 'corpus') === corpus)
    return {
      name: t(corpus ? 'knowledge.typeCorpus' : 'knowledge.typeKnowledge'),
      packs: own.length, entries: own.reduce((sum, pack) => sum + (pack.entries ?? 0), 0),
    }
  })
  const split = kinds.every((kind) => kind.packs > 0)
  return [
    { id: 'entries', value: entries, label: w('overview.entries', entries), note: disabled > 0 ? w('overview.entriesOff', { count: disabled }) : '' },
    { id: 'packs', value: props.packsLoaded ? packs : '—', label: w('overview.packs', packs),
      note: split ? kinds.map((kind) => `${kind.name} ${kind.packs}`).join(' · ') : '',
      title: split ? kinds.map((kind) => `${kind.name}: ${t('knowledge.splitMeta', { packs: kind.packs, entries: kind.entries })}`).join(', ') : undefined },
    { id: 'off', value: props.packsLoaded ? installed.filter((pack) => pack.enabled === false).length : '—', label: w('overview.off'), note: '' },
  ]
})

const indexText = computed(() => {
  const total = props.status?.chunks_total ?? 0
  if (total <= 0) return t('knowledge.noVectorChunks')
  return w('overview.index', {
    ready: props.status?.chunks_ready ?? 0, total, percent: vectorProgressPercent(props.status?.chunks_ready, total),
  })
})

const embedding = computed(() => {
  const state = props.status?.embedding?.state
  if (state === 'ready') return { label: 'knowledge.embeddingReady', hint: 'knowledge.vectorHint' }
  if (state === 'loading') return { label: 'knowledge.embeddingLoading', hint: 'knowledge.vectorHint' }
  return embeddingIssues[state ?? 'unavailable'] ?? embeddingIssues.unavailable
})
</script>

<style scoped>
.knowledge-overview { display: flex; flex-direction: column; gap: var(--nk-s-5); min-height: 120px; }
.knowledge-overview__packs { margin-top: var(--nk-s-3); }

.knowledge-overview__attention { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px var(--nk-s-3); margin: 0 4px; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.knowledge-overview__attention-dot { align-self: center; width: 8px; height: 8px; border-radius: 50%; background: var(--nk-dot-warn); box-shadow: 0 0 0 3px color-mix(in srgb, var(--nk-dot-warn) 22%, transparent); }
.knowledge-overview__attention-why { color: var(--nk-ink-2); }

.knowledge-master { padding: var(--nk-s-3) var(--nk-s-6) var(--nk-s-4); }

.knowledge-numbers { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); margin: 0; padding: var(--nk-s-5) 0; box-shadow: 0 -1px 0 var(--nk-line); }
.knowledge-numbers__item { display: flex; flex-direction: column-reverse; justify-content: flex-end; padding: 0 var(--nk-s-6); min-width: 0; }
.knowledge-numbers__item:first-child { padding-inline-start: 0; }
.knowledge-numbers__item + .knowledge-numbers__item { box-shadow: -1px 0 0 var(--nk-line); }
.knowledge-numbers__value { margin: 0; color: var(--nk-ink); font: var(--nk-fw-thin) var(--nk-fs-2xl) / 1.1 var(--nk-font-num); }
.knowledge-numbers__label { margin-top: 6px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.knowledge-numbers__note { color: var(--nk-ink-3); }

.knowledge-foot { display: flex; align-items: center; flex-wrap: wrap; gap: 8px var(--nk-s-5); margin: 0; padding: var(--nk-s-4) 4px 0; box-shadow: 0 -1px 0 var(--nk-line); color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); font-variant-numeric: tabular-nums; }
.knowledge-foot__part { color: var(--nk-ink-2); }
.knowledge-foot__warn { color: var(--nk-warn); }
.knowledge-foot__mono { margin-inline-start: 8px; color: var(--nk-ink-3); font-family: var(--nk-font-mono); font-size: var(--nk-fs-xs); letter-spacing: 0; overflow-wrap: anywhere; }

.knowledge-link { color: var(--nk-primary-ink); font: var(--nk-type-hint); font-weight: 500; letter-spacing: var(--nk-type-hint-track); text-decoration: underline; text-decoration-color: color-mix(in srgb, var(--nk-primary-ink) 35%, transparent); text-underline-offset: 4px; transition: text-decoration-color var(--nk-t-base) ease; }
.knowledge-link:hover { text-decoration-color: currentColor; }
.knowledge-link:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; border-radius: var(--nk-r-mark); }

@media (max-width: 560px) {
  .knowledge-master { padding-inline: var(--nk-s-4); }
  .knowledge-numbers__item { padding-inline: var(--nk-s-3); }
}
</style>
