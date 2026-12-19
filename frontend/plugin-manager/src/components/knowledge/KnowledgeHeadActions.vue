<template>
  <!-- The knowledge base's buttons in the page head, the same on its three tabs: the market, importing, "more". -->
  <div class="knowledge-head" data-testid="knowledge-head-actions">
    <el-button
      :loading="knowledgeView.marketOpening"
      :disabled="!knowledgeView.ready"
      :title="w('head.marketHint')"
      data-testid="knowledge-market"
      @click="knowledgeHead.openMarket()"
    >
      {{ w('head.market') }}
    </el-button>
    <!-- While a drawer is open over the page, the drawer's main button is the one lit. -->
    <KnowledgeImportButton :primary="!knowledgeView.drawerOpen" data-testid="knowledge-import" />
    <ActionMenu :items="items" :label="w('head.more')" testid="knowledge-more" @select="onSelect" />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { iconLogs, iconRefresh } from 'virtual:neko-icons'
import ActionMenu, { type ActionMenuItem } from '@/components/console/ActionMenu.vue'
import KnowledgeImportButton from './KnowledgeImportButton.vue'
import { knowledgeHead, knowledgeView } from './knowledgeView'
import { useKnowledgeWords } from './words'

const { t } = useI18n()
const { w } = useKnowledgeWords()
const router = useRouter()

const items = computed<ActionMenuItem[]>(() => [
  { id: 'refresh', label: t('common.refresh'), icon: iconRefresh, disabled: !knowledgeView.ready || knowledgeView.refreshing },
  // Until the developer center takes it: kept here so nothing is lost on the way.
  { id: 'diagnostics', label: w('head.diagnostics'), icon: iconLogs, note: w('head.later'), divided: true },
])

function onSelect(id: string) {
  if (id === 'refresh') knowledgeHead.refresh()
  else if (id === 'diagnostics') void router.push('/knowledge/diagnostics')
}
</script>

<style scoped>
/* In a narrow window the buttons wrap onto a second line. */
.knowledge-head { display: flex; align-items: center; flex-wrap: wrap; justify-content: flex-end; gap: var(--nk-s-3); min-width: 0; }
</style>
