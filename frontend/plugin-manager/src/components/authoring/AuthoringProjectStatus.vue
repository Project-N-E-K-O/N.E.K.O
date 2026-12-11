<template>
  <el-tag
    v-if="problem"
    size="small"
    :type="problem.type"
    effect="light"
    class="authoring-status-tag"
    :class="`authoring-status-tag--${problem.type}`"
  >
    <span class="authoring-status-tag__dot" aria-hidden="true" />
    <span class="nk-capbox">{{ t(`authoring.${problem.label}`) }}</span>
  </el-tag>
  <StatusIndicator v-else :status="project.running ? 'running' : 'stopped'" />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import StatusIndicator from '@/components/common/StatusIndicator.vue'
import type { AuthoringProject } from '@/api/pluginProjects'

const props = defineProps<{ project: AuthoringProject }>()
const { t } = useI18n()
// A loaded project uses the same running/stopped indicator as every plugin,
// unless the runtime reports a problem with it.
const RUNTIME_PROBLEMS: Partial<
  Record<NonNullable<AuthoringProject['problem']>, { type: 'danger' | 'warning'; label: string }>
> = {
  load_failed: { type: 'danger', label: 'statusLoadFailed' },
  reload_failed: { type: 'danger', label: 'statusReloadFailed' },
  startup_degraded: { type: 'warning', label: 'statusStartupDegraded' },
}
const problem = computed(() => {
  if (props.project.status === 'missing') return { type: 'danger', label: 'statusMissing' } as const
  if (props.project.status === 'invalid')
    return { type: 'warning', label: 'statusInvalid' } as const
  if (!props.project.loaded) {
    // The plugin system being off is no fault of the project.
    return props.project.problem === 'runtime_inactive'
      ? ({ type: 'info', label: 'statusRuntimeInactive' } as const)
      : ({ type: 'warning', label: 'notLoaded' } as const)
  }
  return props.project.problem ? (RUNTIME_PROBLEMS[props.project.problem] ?? null) : null
})
</script>

<style scoped>
/* De-pilled inline status indicator matching StatusIndicator: static 8px dot + semantic ink,
   zero box/pill chrome while keeping the .el-tag contract intact. */
.authoring-status-tag.el-tag {
  display: inline-flex;
  align-items: center;
  height: auto;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  white-space: nowrap;
  flex-shrink: 0;
  font: 500 var(--nk-fs-sm) / 1.35 var(--nk-font);
  letter-spacing: var(--nk-type-note-track);
  --authoring-status-dot: var(--nk-dot-off);
  --authoring-status-halo: transparent;
}

.authoring-status-tag.el-tag :deep(.el-tag__content) {
  display: inline-flex;
  align-items: center;
  gap: 7px;
}

.authoring-status-tag__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--authoring-status-dot);
  box-shadow: 0 0 0 3px var(--authoring-status-halo);
}

.authoring-status-tag--danger.el-tag {
  color: var(--nk-danger);
  --authoring-status-dot: var(--nk-danger);
  --authoring-status-halo: var(--nk-danger-soft);
}

.authoring-status-tag--warning.el-tag {
  color: var(--nk-warn);
  --authoring-status-dot: var(--nk-dot-warn);
  --authoring-status-halo: var(--nk-warn-soft);
}

.authoring-status-tag--info.el-tag {
  color: var(--nk-ink-2);
  --authoring-status-dot: var(--nk-dot-off);
}
</style>
