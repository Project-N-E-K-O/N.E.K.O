<template>
  <el-dialog v-if="updates" :model-value="updates.visible" append-to-body destroy-on-close
    width="min(600px, 94vw)" :title="t('knowledge.availableUpdates')" :show-close="!updates.submitted"
    :close-on-click-modal="!updates.submitted" :close-on-press-escape="!updates.submitted"
    @opened="updates.opened" @close="updates.dismiss">
    <el-checkbox-group v-model="updates.selected" class="releases">
      <article v-for="item in updates.shown" :key="item.sha256">
        <el-checkbox :value="item.pack_id" :disabled="updates.submitted">
          <strong>{{ item.title }}</strong> · {{ item.author }}
        </el-checkbox>
        <p class="meta">{{ t('knowledge.edition', { n: item.installed_number }) }} → {{ t('knowledge.edition', { n: item.release_number }) }}
          · {{ t('knowledge.entries') }} {{ item.installed_entries }} → {{ item.entry_count }}
          · {{ formatKnowledgeSize(item.byte_size, locale) }}
          <template v-if="item.released_at"> · {{ formatKnowledgeTime(item.released_at) }}</template>
        </p>
        <p>{{ item.release_notes || t('knowledge.noNotes') }}</p>
        <p v-for="release in history[item.sha256]?.items" :key="release.release_number">
          <b>{{ t('knowledge.edition', { n: release.release_number }) }}</b> · {{ release.release_notes || t('knowledge.noNotes') }}
        </p>
        <el-button v-if="item.release_number - item.installed_number > 1 && history[item.sha256]?.next !== null"
          link type="primary" :loading="history[item.sha256]?.loading" @click="loadHistory(item)">
          {{ t('knowledge.missedReleases') }}
        </el-button>
      </article>
    </el-checkbox-group>
    <template #footer>
      <el-button :disabled="updates.submitted" @click="updates.dismiss">{{ t('knowledge.later') }}</el-button>
      <el-button type="primary" :loading="updates.submitted" :disabled="!updates.selected.length" @click="updates.install">
        {{ t('knowledge.installSelected', { count: updates.selected.length }) }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { reactive } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { knowledgeApi, type KnowledgeUpdate, type KnowledgeRelease } from '@/api/knowledge'
import { useKnowledgeUpdates } from '@/composables/useKnowledgeUpdates'
import { formatKnowledgeSize, formatKnowledgeTime } from '@/utils/knowledgeDisplay'

const updates = useKnowledgeUpdates()
const { t, locale } = useI18n()
const history = reactive<Record<string, { items: KnowledgeRelease[]; next: number | null; loading: boolean }>>({})
async function loadHistory(item: KnowledgeUpdate) {
  history[item.sha256] ??= { items: [], next: item.release_number, loading: false }
  const page = history[item.sha256]!
  if (page.loading || !page.next) return
  page.loading = true
  try {
    const result = await knowledgeApi.updateHistory(item.package_id, item.installed_number, page.next)
    page.items.push(...result.items)
    page.next = result.next_before
  } catch { ElMessage.error(t('knowledge.checkIncomplete')) }
  finally { page.loading = false }
}
</script>

<style scoped>
.releases { line-height: 1.55; font-size: var(--el-font-size-base); max-height: 58vh; overflow: auto; }
article { overflow-wrap: anywhere; padding: var(--nk-s-3) 0; }
article + article { border-top: 1px solid var(--el-border-color); }
.el-checkbox { height: auto; white-space: normal; max-width: 100%; }
p { line-height: 1.55; white-space: pre-wrap; margin: var(--nk-s-2) 0; }
.meta { color: var(--nk-ink-2); font: var(--nk-type-hint); }
</style>
