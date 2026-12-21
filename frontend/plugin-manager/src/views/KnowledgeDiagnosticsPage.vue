<template>
  <!-- The knowledge base's recent lookups and indexing, as they were: a page of their own until the
       developer center takes them (its place is the route's `meta.section`). -->
  <div class="knowledge-diagnostics">
    <header class="knowledge-diagnostics__head">
      <router-link class="knowledge-diagnostics__back" to="/knowledge" data-testid="knowledge-diagnostics-back">
        <NekoIcon :icon="iconChevLeft" class="knowledge-diagnostics__back-icon" />
        <span class="nk-capbox">{{ w('diagnostics.back') }}</span>
      </router-link>
      <h1>{{ w('diagnostics.title') }}</h1>
      <el-button class="knowledge-diagnostics__refresh" :loading="diagnosticsLoading" @click="load">{{ t('common.refresh') }}</el-button>
    </header>
    <KnowledgeDiagnostics :queries="queries" :index-batches="indexBatches" :diagnostics-loading="diagnosticsLoading" />
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { knowledgeFailureReason } from '@/api/knowledge'
import { iconChevLeft } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import KnowledgeDiagnostics from '@/components/knowledge/KnowledgeDiagnostics.vue'
import { useKnowledgeWords } from '@/components/knowledge/words'
import { useKnowledgeDiagnostics } from '@/composables/useKnowledgeDiagnostics'
import { KNOWLEDGE_STARTING_POLL_MS } from '@/utils/knowledgeDisplay'

const { t } = useI18n()
const { w } = useKnowledgeWords()
let retry: number | null = null
const { queries, indexBatches, diagnosticsLoading, loadDiagnostics, dispose } = useKnowledgeDiagnostics((error) => {
  const reason = knowledgeFailureReason(error)
  // Refused while the knowledge base is still starting: asked for again until it is there.
  if (reason === 'knowledge_starting') {
    retry = window.setTimeout(load, KNOWLEDGE_STARTING_POLL_MS)
    return
  }
  ElMessage.error(`${t('knowledge.loadFailed')}: ${t(`knowledge.reasons.${reason}`)}`)
})

function load() {
  if (retry !== null) window.clearTimeout(retry)
  retry = null
  void loadDiagnostics()
}

onMounted(load)
onUnmounted(() => {
  if (retry !== null) window.clearTimeout(retry)
  dispose()
})
</script>

<style scoped>
.knowledge-diagnostics { display: flex; flex-direction: column; gap: var(--nk-s-5); width: 100%; max-width: 1240px; min-width: 0; margin: 0 auto; padding: var(--content-padding); padding-bottom: 72px; box-sizing: border-box; }
.knowledge-diagnostics__head { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-3) var(--nk-s-4); }
.knowledge-diagnostics__head h1 { margin: 0; color: var(--nk-ink); font: var(--nk-type-page-title); letter-spacing: var(--nk-type-page-title-track); }
.knowledge-diagnostics__refresh { margin-inline-start: auto; }
.knowledge-diagnostics__back { display: inline-flex; align-items: center; gap: 6px; height: 36px; margin-inline-start: -6px; padding: 0 12px 0 6px; box-sizing: border-box; border-radius: var(--nk-r-pill); color: var(--nk-ink-2); text-decoration: none; white-space: nowrap; font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); transition: background-color var(--nk-t-base) ease, color var(--nk-t-base) ease; }
.knowledge-diagnostics__back:hover { color: var(--nk-ink); background: var(--nk-primary-soft); }
.knowledge-diagnostics__back:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; }
.knowledge-diagnostics__back-icon { width: 18px; height: 18px; }
@media (max-width: 768px) { .knowledge-diagnostics { padding: var(--content-padding-compact); padding-bottom: 72px; } }
@media (prefers-reduced-motion: reduce) { .knowledge-diagnostics__back { transition: none; } }
</style>
