<template>
  <div class="authoring-collection">
    <div class="authoring-filters">
      <el-input
        v-model="query"
        :prefix-icon="SearchIcon"
        :placeholder="t('authoring.search')"
        clearable
        :aria-label="t('authoring.search')"
      />
      <span class="authoring-count">
        <span class="authoring-count__num">{{ filtered.length }}</span>
        <span class="authoring-count__sep" aria-hidden="true">/</span>
        <span class="authoring-count__num">{{ projects.length }}</span>
      </span>
    </div>

    <div v-if="!filtered.length" class="authoring-empty nk-card">
      <EmptyState
        :description="projects.length ? t('common.noData') : t('authoring.noProjects')"
        :icon="iconFolderEntry"
      >
        <el-button v-if="!projects.length" type="primary" @click="emit('create')">{{
          t('authoring.newProject')
        }}</el-button>
      </EmptyState>
    </div>

    <div v-else class="authoring-project-grid">
      <article
        v-for="project in filtered"
        :key="project.project_id"
        class="authoring-project-card nk-card"
        @click="emit('open', project.project_id)"
      >
        <header class="authoring-card__header">
          <div class="authoring-card__heading">
            <h3 class="authoring-card__name">
              <button
                type="button"
                class="authoring-card__name-button"
                @click.stop="emit('open', project.project_id)"
              >
                {{ projectTitle(project) }}
              </button>
            </h3>
            <span v-if="project.plugin_id" class="authoring-card__id"
              >ID: {{ project.plugin_id }}</span
            >
          </div>
          <div class="authoring-card__statuses">
            <AuthoringProjectStatus :project="project" />
            <span
              v-if="project.familiar_project || project.in_development"
              class="authoring-card__sep"
              aria-hidden="true"
            >·</span>
            <AuthoringFamiliarTags :project="project" />
          </div>
        </header>

        <p class="authoring-card__description">
          {{ project.description || t('common.noData') }}
        </p>

        <footer class="authoring-card__footer">
          <span v-if="project.version" class="authoring-card__version">v{{ project.version }}</span>
          <span v-if="project.version && project.source_dir" class="authoring-card__sep" aria-hidden="true">·</span>
          <span class="authoring-card__path" :title="project.source_dir">{{
            project.source_dir
          }}</span>
        </footer>
      </article>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import { iconFolderEntry, iconSearch } from 'virtual:neko-icons'
import EmptyState from '@/components/common/EmptyState.vue'
import AuthoringProjectStatus from '@/components/authoring/AuthoringProjectStatus.vue'
import AuthoringFamiliarTags from '@/components/authoring/AuthoringFamiliarTags.vue'
import type { AuthoringProject } from '@/api/pluginProjects'
import { projectTitle } from '@/composables/useAuthoringProjects'
const SearchIcon = nekoElIcon(iconSearch)

const props = defineProps<{ projects: AuthoringProject[] }>()
const emit = defineEmits<{ open: [projectId: string]; create: [] }>()
const { t } = useI18n()
const query = ref('')
function resetFilters() {
  query.value = ''
}
defineExpose({ resetFilters })
const filtered = computed(() => {
  const text = query.value.trim().toLocaleLowerCase()
  if (!text) return props.projects
  return props.projects.filter((project) =>
    [project.name, project.plugin_id, project.description, project.source_dir]
      .join(' ')
      .toLocaleLowerCase()
      .includes(text)
  )
})
</script>

<style scoped>
.authoring-collection {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  min-width: 0;
}

.authoring-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--nk-s-3);
}

.authoring-filters > .el-input {
  flex: 1 1 220px;
  max-width: 360px;
}

.authoring-count {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  margin-left: auto;
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  letter-spacing: 0;
}

.authoring-count__num {
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--nk-ink);
}

.authoring-count__sep {
  color: var(--nk-ink-3);
}

.authoring-empty {
  padding: var(--nk-s-5);
}

.authoring-project-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(280px, 100%), 1fr));
  gap: var(--card-gap);
}

/* Mirrors PluginCard: single-layer .nk-card, pure-typography status & metadata footer, zero hover shift. */
.authoring-project-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  border: var(--nk-stroke) solid transparent;
  cursor: pointer;
  transition:
    border-color var(--nk-t-base) var(--nk-ease),
    box-shadow var(--nk-t-base) var(--nk-ease),
    filter var(--nk-t-base) var(--nk-ease);
}

.authoring-project-card:hover,
.authoring-project-card:focus-within {
  border-color: var(--nk-primary);
}

.authoring-project-card:hover {
  filter: var(--nk-hover);
  box-shadow: var(--nk-hover-ring), 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow);
}

.authoring-card__header {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--nk-s-2);
  padding: var(--nk-s-4) var(--nk-s-4) 0;
}

.authoring-card__heading {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--nk-s-1);
  width: 100%;
  min-width: 0;
}

.authoring-card__name {
  margin: 0;
  max-width: 100%;
  font: var(--nk-type-row);
  letter-spacing: var(--nk-type-row-track);
}

.authoring-card__name-button {
  display: block;
  max-width: 100%;
  padding: 0;
  border: 0;
  border-radius: var(--nk-r-mark);
  background: transparent;
  color: var(--nk-ink);
  font: inherit;
  letter-spacing: inherit;
  text-align: left;
  overflow-wrap: anywhere;
  cursor: pointer;
}

.authoring-card__name-button:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 3px;
}

.authoring-card__id {
  max-width: 100%;
  color: var(--nk-ink-3);
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.authoring-card__statuses {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  min-width: 0;
  max-width: 100%;
}

.authoring-card__sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.authoring-card__description {
  flex: 1;
  margin: 0;
  padding: var(--nk-s-3) var(--nk-s-4) 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.authoring-card__footer {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  margin: var(--nk-s-3) var(--nk-s-4) 0;
  padding: var(--nk-s-3) 0 var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
  font: var(--nk-type-note);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.authoring-card__version {
  flex-shrink: 0;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.authoring-card__path {
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  direction: rtl;
  text-align: left;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-3);
}

@media (prefers-reduced-motion: reduce) {
  .authoring-project-card {
    transition: none;
  }
}
</style>
