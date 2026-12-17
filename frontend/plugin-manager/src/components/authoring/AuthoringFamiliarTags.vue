<template>
  <span
    v-if="project.familiar_project || (project.in_development && !detailed)"
    class="authoring-familiar-tags"
  >
    <!-- Kept after a person edits the project: it says who started it. -->
    <span
      v-if="project.familiar_project"
      class="authoring-familiar-link"
      :class="{ 'authoring-familiar-link--mono': detailed }"
      role="link"
      tabindex="0"
      data-testid="authoring-familiar-tag"
      :title="t('authoring.familiarAuthoredTitle', { project: project.familiar_project })"
      @click.stop="openFamiliarProject"
      @keydown.enter.stop.prevent="openFamiliarProject"
    >{{ detailed ? project.familiar_project : t('authoring.familiarAuthored') }}</span>
    <span
      v-if="project.binding === 'invalid'"
      class="authoring-familiar-warn"
      data-testid="authoring-binding-invalid-tag"
    >
      <span v-if="project.familiar_project" class="authoring-familiar-sep" aria-hidden="true">·</span>
      <span class="authoring-familiar-warn__dot" aria-hidden="true" />
      <span>{{ t('authoring.bindingInvalid') }}</span>
    </span>
    <span
      v-if="project.in_development && !detailed"
      class="authoring-familiar-dev"
      data-testid="authoring-in-development-tag"
    >
      <span
        v-if="project.familiar_project || project.binding === 'invalid'"
        class="authoring-familiar-sep"
        aria-hidden="true"
      >·</span>
      <span>{{ t('authoring.inDevelopment') }}</span>
    </span>
  </span>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import type { AuthoringProject } from '@/api/pluginProjects'

// `detailed`: the details row, which names the familiar project and has its own development switch.
const props = defineProps<{ project: AuthoringProject; detailed?: boolean }>()
const { t } = useI18n()
const router = useRouter()

/** The familiar space opens the project the address names (`?project=`). */
function openFamiliarProject() {
  const project = props.project.familiar_project
  if (!project) return
  void router.push({ path: '/familiars/space', query: { project } })
}
</script>

<style scoped>
.authoring-familiar-tags {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-2);
}

.authoring-familiar-sep {
  color: var(--nk-ink-3);
  margin-right: 4px;
  user-select: none;
}

.authoring-familiar-link {
  display: inline-flex;
  align-items: center;
  border-radius: var(--nk-r-mark);
  color: var(--nk-primary-ink);
  font-weight: 500;
  cursor: pointer;
  text-decoration: none;
  transition: color var(--nk-t-fast) var(--nk-ease);
}

.authoring-familiar-link--mono {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-sm);
  letter-spacing: 0;
}

.authoring-familiar-link:hover {
  text-decoration: underline;
  text-underline-offset: 2px;
}

.authoring-familiar-link:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

.authoring-familiar-warn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--nk-warn);
  font-weight: 500;
}

.authoring-familiar-warn__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--nk-dot-warn);
}

.authoring-familiar-dev {
  display: inline-flex;
  align-items: center;
  color: var(--nk-ink-2);
  font-weight: 500;
}

@media (prefers-reduced-motion: reduce) {
  .authoring-familiar-link {
    transition: none;
  }
}
</style>
