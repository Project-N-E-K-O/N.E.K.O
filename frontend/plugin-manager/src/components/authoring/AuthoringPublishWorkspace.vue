<template>
  <section class="authoring-workspace" :aria-label="t('authoring.workspaceTitle')">
    <h4>{{ t('authoring.workspaceTitle') }}</h4>
    <p v-if="!workspace" class="authoring-muted authoring-small">{{ t('authoring.workspaceNoRepo') }}</p>
    <template v-else>
      <dl class="authoring-workspace__facts">
        <div class="authoring-workspace__fact">
          <dt>{{ t('authoring.workspaceBranch') }}</dt>
          <dd>
            <code v-if="repository.branch">{{ repository.branch }}</code>
            <span v-else class="authoring-muted">{{ t('authoring.workspaceNoBranch') }}</span>
          </dd>
        </div>
        <div class="authoring-workspace__fact">
          <dt>{{ t('authoring.workspaceUpstream') }}</dt>
          <dd>
            <code v-if="repository.upstream">{{ repository.upstream }}</code>
            <span v-else class="authoring-muted">{{ t('authoring.workspaceNoUpstream') }}</span>
          </dd>
        </div>
        <div class="authoring-workspace__fact">
          <dt>{{ t('authoring.workspaceSync') }}</dt>
          <dd>{{ syncText }}</dd>
        </div>
        <div class="authoring-workspace__fact">
          <dt>{{ t('authoring.workspaceOrigin') }}</dt>
          <dd>
            <code v-if="repository.origin_url">{{ repository.origin_url }}</code>
            <span v-else class="authoring-muted">{{ t('authoring.workspaceNoOrigin') }}</span>
          </dd>
        </div>
      </dl>

      <div class="authoring-workspace__block">
        <h5>
          <span>{{ t('authoring.workspaceChanges') }}</span>
          <span
            class="authoring-workspace__count"
            :class="workspace.changes_total ? 'authoring-workspace__count--warn' : 'authoring-workspace__count--ok'"
          >
            {{ workspace.changes_total }}
          </span>
        </h5>
        <p v-if="!workspace.changes_total" class="authoring-muted authoring-small">
          {{ t('authoring.workspaceClean') }}
        </p>
        <template v-else>
          <p class="authoring-small authoring-muted">{{ t('authoring.workspaceChangesHint') }}</p>
          <ul class="authoring-workspace__changes">
            <li v-for="change in workspace.changes" :key="change.path">
              <span
                class="authoring-workspace__kind"
                :class="`authoring-workspace__kind--${CHANGE_TONES[change.kind]}`"
              >
                {{ t(CHANGE_LABELS[change.kind]) }}
              </span>
              <code>{{ change.path }}</code>
            </li>
          </ul>
          <p v-if="workspace.changes_total > workspace.changes.length" class="authoring-muted authoring-small">
            {{ t('authoring.workspaceChangesMore', { n: workspace.changes_total - workspace.changes.length }) }}
          </p>
        </template>
      </div>

      <div class="authoring-workspace__block">
        <h5>{{ t('authoring.workspaceCommits') }}</h5>
        <p v-if="!workspace.commits.length" class="authoring-muted authoring-small">
          {{ t('authoring.workspaceNoCommits') }}
        </p>
        <ol v-else class="authoring-workspace__commits">
          <li v-for="commit in workspace.commits" :key="commit.sha">
            <code class="authoring-workspace__sha" :title="commit.sha">{{ commit.sha.slice(0, 7) }}</code>
            <span class="authoring-workspace__subject">{{ commit.subject }}</span>
            <span v-if="commit.sha === repository.head" class="authoring-workspace__ref authoring-workspace__ref--head">HEAD</span>
            <span
              v-if="repository.tag_at_head && commit.sha === repository.head"
              class="authoring-workspace__ref authoring-workspace__ref--tag"
            >{{ repository.tag }}</span>
            <span
              v-if="commit.pushed === false"
              class="authoring-workspace__ref authoring-workspace__ref--warn"
            >{{ t('authoring.workspaceNotPushed') }}</span>
            <span class="authoring-workspace__meta authoring-muted authoring-small">
              {{ commit.author }} · {{ formatRunTimestamp(commit.timestamp, true) }}
            </span>
          </li>
        </ol>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type {
  PublishRepositoryState,
  WorkspaceChangeKind,
  WorkspaceLog,
} from '@/api/pluginProjects'
import { formatRunTimestamp } from '@/utils/runDisplay'

const CHANGE_LABELS: Record<WorkspaceChangeKind, string> = {
  modified: 'authoring.workspaceChangeModified',
  added: 'authoring.workspaceChangeAdded',
  deleted: 'authoring.workspaceChangeDeleted',
  renamed: 'authoring.workspaceChangeRenamed',
  untracked: 'authoring.workspaceChangeUntracked',
  conflicted: 'authoring.workspaceChangeConflicted',
}
const CHANGE_TONES: Record<WorkspaceChangeKind, 'warn' | 'ok' | 'danger' | 'muted'> = {
  modified: 'warn',
  added: 'ok',
  deleted: 'danger',
  renamed: 'muted',
  untracked: 'muted',
  conflicted: 'danger',
}

/** Page 1: what is on this computer that GitHub does not have yet. */
const props = defineProps<{ repository: PublishRepositoryState; workspace: WorkspaceLog | null }>()
const { t } = useI18n()
const syncText = computed(() => {
  const log = props.workspace
  if (!log || log.ahead === null || log.behind === null) return t('authoring.workspaceSyncUnknown')
  if (!log.ahead && !log.behind) return t('authoring.workspaceSyncLevel')
  const parts: string[] = []
  if (log.ahead) parts.push(t('authoring.workspaceAhead', { n: log.ahead }))
  if (log.behind) parts.push(t('authoring.workspaceBehind', { n: log.behind }))
  return parts.join(t('authoring.workspaceListSeparator'))
})
</script>

<style scoped>
/* Flush hairline-divided workspace block inside the active step card */
.authoring-workspace {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-3);
  padding-top: var(--nk-s-3);
  border-top: 1px solid var(--nk-line);
}

.authoring-workspace h4 {
  margin: 0;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
  color: var(--nk-ink);
}

.authoring-workspace h5 {
  display: flex;
  align-items: baseline;
  gap: var(--nk-s-2);
  margin: 0;
  font: var(--nk-type-group);
  letter-spacing: var(--nk-type-group-track);
  color: var(--nk-ink-2);
}

.authoring-workspace p {
  margin: 0;
}

.authoring-workspace__facts {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 var(--nk-s-5);
  margin: 0;
  border-top: 1px solid var(--nk-line);
}

.authoring-workspace__fact {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: var(--nk-s-2) 0;
  border-bottom: 1px solid var(--nk-line);
  min-width: 0;
}

.authoring-workspace__fact dt {
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  font-weight: 500;
}

.authoring-workspace__fact dd {
  margin: 0;
  font-size: var(--nk-fs-sm);
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.authoring-workspace__block {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.authoring-workspace__count {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0;
}

.authoring-workspace__count--warn {
  color: var(--nk-warn);
}

.authoring-workspace__count--ok {
  color: var(--nk-ok);
}

.authoring-workspace__changes,
.authoring-workspace__commits {
  display: flex;
  flex-direction: column;
  max-height: 240px;
  margin: 0;
  padding: 0;
  overflow: auto;
  list-style: none;
  border-top: 1px solid var(--nk-line);
}

.authoring-workspace__changes li,
.authoring-workspace__commits li {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px var(--nk-s-2);
  padding: 7px 0;
  border-bottom: 1px solid var(--nk-line);
  min-width: 0;
  font-size: var(--nk-fs-sm);
}

.authoring-workspace__kind {
  flex-shrink: 0;
  min-width: 44px;
  font: var(--nk-type-note);
  font-weight: 500;
  letter-spacing: var(--nk-type-note-track);
}

.authoring-workspace__kind--warn {
  color: var(--nk-warn);
}

.authoring-workspace__kind--ok {
  color: var(--nk-ok);
}

.authoring-workspace__kind--danger {
  color: var(--nk-danger);
}

.authoring-workspace__kind--muted {
  color: var(--nk-ink-2);
}

.authoring-workspace__changes code {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.authoring-workspace__sha {
  flex-shrink: 0;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: 0;
  color: var(--nk-primary-ink);
}

.authoring-workspace__subject {
  min-width: 0;
  color: var(--nk-ink);
  overflow-wrap: anywhere;
}

.authoring-workspace__ref {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: 0;
}

.authoring-workspace__ref--head {
  color: var(--nk-primary-ink);
}

.authoring-workspace__ref--tag {
  color: var(--nk-ok);
}

.authoring-workspace__ref--warn {
  font-family: var(--nk-font);
  color: var(--nk-warn);
}

.authoring-workspace__meta {
  margin-inline-start: auto;
  font-variant-numeric: tabular-nums;
}

@media (max-width: 640px) {
  .authoring-workspace__facts {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
