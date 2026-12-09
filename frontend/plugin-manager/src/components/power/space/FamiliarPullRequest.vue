<template>
  <div class="pull-request" data-testid="familiar-pull-request">
    <span class="status-dot" :class="`status-dot--${stateTone}`" aria-hidden="true" />
    <a v-if="pullRequest" class="pull-request__link" :href="pullRequest.url" target="_blank" rel="noopener noreferrer">
      {{ t('power.trees.pullRequest.link', { number: pullRequest.number }) }}
    </a>
    <span class="pull-request__meta" role="status">
      {{ t(`power.trees.pullRequest.${failed || !pullRequest ? 'unavailable' : pullRequest.state}`) }}
      <template v-if="!failed && pullRequest?.checks"> · {{ t(`power.trees.pullRequest.${pullRequest.checks}`) }}</template>
      <template v-if="!failed && pullRequest?.review"> · {{ t(`power.trees.pullRequest.${pullRequest.review}`) }}</template>
    </span>
    <el-button class="pull-request__act" size="small" :loading="loading" @click="emit('refresh')">{{ t(failed ? 'common.retry' : 'common.refresh') }}</el-button>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { WorktreePullRequest } from '@/api/console'

const props = defineProps<{ pullRequest: WorktreePullRequest | null; loading: boolean; failed: boolean }>()
const emit = defineEmits<{ refresh: [] }>()
const { t } = useI18n()

const stateTone = computed(() => {
  if (props.failed || !props.pullRequest) return 'warn'
  if (props.pullRequest.state === 'merged') return 'ok'
  if (props.pullRequest.state === 'closed') return 'off'
  if (props.pullRequest.checks === 'checksFailed' || props.pullRequest.review === 'changesRequested') return 'warn'
  return 'primary'
})
</script>

<style scoped>
.pull-request {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-2) var(--nk-s-3);
  margin: var(--nk-s-3) 0;
  padding: var(--nk-s-2) var(--nk-s-3);
  border-radius: var(--nk-r-row);
  background: var(--nk-surface-sunken);
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--nk-ink-3);
}

.status-dot--ok {
  background: var(--nk-ok);
}

.status-dot--primary {
  background: var(--nk-primary);
}

.status-dot--warn {
  background: var(--nk-warn);
}

.status-dot--off {
  background: var(--nk-ink-3);
}

.pull-request__link {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: 0;
  color: var(--nk-primary-ink);
  text-decoration: none;
  word-break: break-all;
}

.pull-request__link:hover {
  text-decoration: underline;
}

.pull-request__meta {
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  line-height: 1.5;
}

.pull-request__act {
  margin-inline-start: auto;
}
</style>
