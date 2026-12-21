<template>
  <div class="knowledge-packs-tab">
    <KnowledgeJobs
      :jobs="jobs" :packs="packs" :retried-jobs="retriedJobs" :pending-jobs="pendingJobs"
      @cancel-job="emit('cancel-job', $event)" @retry-job="emit('retry-job', $event)" @discard-job="emit('discard-job', $event)"
    />

    <section v-loading="packsLoading && !packs.length" class="knowledge-packs-tab__list">
      <template v-if="packs.length">
        <p class="knowledge-packs-tab__note">
          <span data-testid="knowledge-pack-count">{{ w('packs.count', { total: installed.length, on: inUse }) }}</span>
          <span class="knowledge-packs-tab__formats" :title="t('knowledge.importHint')">{{ w('packs.formats') }}</span>
        </p>
        <KnowledgePackRows :packs="packs" :pending-packs="pendingPacks" @enabled="(pack, on) => emit('enabled', pack, on)" @open-pack="emit('open-pack', $event)" />
      </template>
      <ConsoleEmpty v-else-if="notReady" :text="notReady" data-testid="knowledge-not-ready" />
      <ConsoleEmpty v-else-if="!packsLoaded && !packsLoading" :text="t('knowledge.loadFailed')" data-testid="knowledge-load-failed">
        <el-button @click="emit('retry')">{{ t('market.retry') }}</el-button>
      </ConsoleEmpty>
      <ConsoleEmpty v-else-if="!packsLoading" :text="w('packs.empty')" :hint="`${w('packs.emptyHint')} · ${w('packs.formats')}`" data-testid="knowledge-no-packs">
        <KnowledgeImportButton />
      </ConsoleEmpty>
    </section>

    <!-- Exports outlive the packs they were made from: here whether or not one is still installed. -->
    <KnowledgeSection v-if="packs.length || exports.finished.length" :title="t('knowledge.exportHistoryTitle')" data-testid="knowledge-completed-exports">
      <p class="knowledge-packs-tab__hint">{{ exports.finished.length ? t('knowledge.retainedExportsHint') : t('knowledge.exportEmpty') }}</p>
      <div v-if="exports.finished.length" class="nk-card knowledge-packs-tab__exports">
        <KnowledgeExportRows :jobs="exports.finished" />
      </div>
    </KnowledgeSection>
  </div>
</template>

<script setup lang="ts">
/** The packs tab: what is being imported, the packs, and those exported as files. Writes stay on the page. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { KnowledgePack, KnowledgePackJob } from '@/api/knowledge'
import ConsoleEmpty from '@/components/console/ConsoleEmpty.vue'
import { useKnowledgeExports } from '@/composables/useKnowledgeExports'
import KnowledgeExportRows from './KnowledgeExportRows.vue'
import KnowledgeImportButton from './KnowledgeImportButton.vue'
import KnowledgeJobs from './KnowledgeJobs.vue'
import KnowledgePackRows from './KnowledgePackRows.vue'
import KnowledgeSection from './KnowledgeSection.vue'
import { useKnowledgeWords } from './words'

const props = defineProps<{
  packs: KnowledgePack[]
  /** They were read at least once: an empty list means there are none. */
  packsLoaded: boolean
  packsLoading: boolean
  /** Why there is nothing yet. */
  notReady: string
  jobs: KnowledgePackJob[]
  retriedJobs: ReadonlySet<string>
  pendingJobs: ReadonlySet<string>
  pendingPacks: ReadonlySet<string>
}>()
const emit = defineEmits<{
  'cancel-job': [job: KnowledgePackJob]
  'retry-job': [job: KnowledgePackJob]
  'discard-job': [job: KnowledgePackJob]
  enabled: [pack: KnowledgePack, enabled: boolean]
  'open-pack': [pack: KnowledgePack]
  retry: []
}>()
const { t } = useI18n()
const { w } = useKnowledgeWords()
const exports = useKnowledgeExports()

const installed = computed(() => props.packs.filter((pack) => !pack.retained))
const inUse = computed(() => installed.value.filter((pack) => pack.enabled !== false).length)
</script>

<style scoped>
.knowledge-packs-tab { display: flex; flex-direction: column; gap: var(--nk-s-8); min-width: 0; }
.knowledge-packs-tab__list { min-height: 64px; }
.knowledge-packs-tab__note { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px var(--nk-s-4); margin: 0 4px var(--nk-s-4); color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.knowledge-packs-tab__formats { margin-inline-start: auto; color: var(--nk-ink-3); }
.knowledge-packs-tab__hint { margin: 0 4px var(--nk-s-3); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.knowledge-packs-tab__exports { padding: var(--nk-s-2) var(--nk-s-3); }
@media (max-width: 720px) { .knowledge-packs-tab__formats { margin-inline-start: 0; } }
</style>
