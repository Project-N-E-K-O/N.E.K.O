<template>
  <div class="pull-request" data-testid="familiar-pull-request">
    <a v-if="pullRequest" :href="pullRequest.url" target="_blank" rel="noopener noreferrer">
      {{ t('power.trees.pullRequest.link', { number: pullRequest.number }) }}
    </a>
    <span role="status">
      {{ t(`power.trees.pullRequest.${failed || !pullRequest ? 'unavailable' : pullRequest.state}`) }}
      <template v-if="!failed && pullRequest?.checks"> · {{ t(`power.trees.pullRequest.${pullRequest.checks}`) }}</template>
      <template v-if="!failed && pullRequest?.review"> · {{ t(`power.trees.pullRequest.${pullRequest.review}`) }}</template>
    </span>
    <el-button size="small" :loading="loading" @click="emit('refresh')">{{ t(failed ? 'common.retry' : 'common.refresh') }}</el-button>
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import type { WorktreePullRequest } from '@/api/console'

defineProps<{ pullRequest: WorktreePullRequest | null; loading: boolean; failed: boolean }>()
const emit = defineEmits<{ refresh: [] }>()
const { t } = useI18n()
</script>

<style scoped>
.pull-request { display: flex; flex-wrap: wrap; align-items: center; gap: var(--nk-s-2); margin: var(--nk-s-2) 0; }
a { margin-left: 6px; color: var(--nk-primary-ink); word-break: break-all; }
span { color: var(--nk-ink-2); font-size: var(--nk-fs-sm); line-height: 1.6; }
</style>
