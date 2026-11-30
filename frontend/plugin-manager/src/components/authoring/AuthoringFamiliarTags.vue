<template>
  <span
    v-if="project.familiar_project || (project.in_development && !detailed)"
    class="authoring-familiar-tags"
  >
    <!-- Kept after a person edits the project: it says who started it. -->
    <el-tag
      v-if="project.familiar_project"
      size="small"
      type="primary"
      effect="plain"
      class="authoring-familiar-tag"
      role="link"
      tabindex="0"
      data-testid="authoring-familiar-tag"
      :title="t('authoring.familiarAuthoredTitle', { project: project.familiar_project })"
      @click.stop="openFamiliarProject"
      @keydown.enter.stop.prevent="openFamiliarProject"
      >{{ detailed ? project.familiar_project : t('authoring.familiarAuthored') }}</el-tag
    >
    <el-tag
      v-if="project.familiar_binding === 'invalid'"
      size="small"
      type="warning"
      effect="light"
      data-testid="authoring-binding-invalid-tag"
      >{{ t('authoring.bindingInvalid') }}</el-tag
    >
    <el-tag
      v-if="project.in_development && !detailed"
      size="small"
      type="info"
      effect="light"
      data-testid="authoring-in-development-tag"
      >{{ t('authoring.inDevelopment') }}</el-tag
    >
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
  gap: 4px;
  align-items: center;
}

.authoring-familiar-tag {
  cursor: pointer;
}
</style>
