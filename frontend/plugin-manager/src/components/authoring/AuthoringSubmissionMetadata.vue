<template>
  <div class="authoring-submission-metadata">
    <el-alert v-if="zonesError" :title="zonesError" type="warning" :closable="false" show-icon />
    <el-form-item :label="t('authoring.submissionZone')" :required="required">
      <el-select
        :model-value="zoneSlug"
        filterable
        :loading="zonesLoading"
        :disabled="disabled"
        :placeholder="t('authoring.submissionZonePlaceholder')"
        @update:model-value="emit('update:zoneSlug', $event)"
      >
        <el-option v-for="zone in zones" :key="zone.id" :label="zoneLabel(zone)" :value="zone.id" />
      </el-select>
    </el-form-item>
    <el-form-item :label="t('authoring.submissionTags')" :required="required">
      <div class="authoring-submission-tags">
        <el-check-tag
          v-for="tag in tagOptions"
          :key="tag"
          :checked="tags.includes(tag)"
          :disabled="disabled || (!tags.includes(tag) && tags.length >= SUBMISSION_TAGS_MAX)"
          @change="toggleTag(tag)"
        >
          {{ tagLabel(tag) }}
        </el-check-tag>
      </div>
      <p class="authoring-submission-tags__count authoring-muted authoring-small">
        {{ t('authoring.submissionTagsCount', { count: tags.length, max: SUBMISSION_TAGS_MAX }) }}
      </p>
    </el-form-item>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  STANDARD_SUBMISSION_TAGS,
  SUBMISSION_TAGS_MAX,
  type MarketZone,
} from '@/api/marketSubmissions'

/** The Market zone and its standard tags (1 to 5), as the Market's own form offers them. */
const props = defineProps<{
  zoneSlug: string
  tags: string[]
  zones: MarketZone[]
  zonesLoading: boolean
  zonesError: string
  required: boolean
  disabled: boolean
}>()
const emit = defineEmits<{
  (event: 'update:zoneSlug', value: string): void
  (event: 'update:tags', value: string[]): void
}>()
const { t, te } = useI18n()

function zoneLabel(zone: MarketZone): string {
  const key = `market.zones.${zone.id}`
  return te(key) ? t(key) : zone.name
}

const standardTagIds = new Map<string, string>(STANDARD_SUBMISSION_TAGS.map((tag) => [tag.value, tag.id]))
const extraTags = ref<string[]>([])
watch(() => props.tags, (tags) => {
  extraTags.value = [...new Set([...extraTags.value, ...tags.filter((tag) => !standardTagIds.has(tag))])]
}, { immediate: true })
/** The standard tags, plus any other tag the submission already carries. */
const tagOptions = computed(() => [
  ...STANDARD_SUBMISSION_TAGS.map((tag) => tag.value),
  ...extraTags.value,
])

function tagLabel(tag: string): string {
  const id = standardTagIds.get(tag)
  return id ? t(`authoring.submissionTag${id[0]!.toUpperCase()}${id.slice(1)}`) : tag
}

function toggleTag(tag: string) {
  if (props.tags.includes(tag)) {
    emit('update:tags', props.tags.filter((current) => current !== tag))
  } else if (props.tags.length < SUBMISSION_TAGS_MAX) {
    emit('update:tags', [...props.tags, tag])
  }
}
</script>

<style scoped>
.authoring-submission-metadata {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.authoring-submission-metadata .el-select {
  width: 100%;
  max-width: 420px;
}

.authoring-submission-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.authoring-submission-tags :deep(.el-check-tag) {
  padding: 5px 12px;
  border: 1px solid var(--nk-edge);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-2);
  color: var(--nk-ink-2);
  font: 500 var(--nk-fs-xs) / 1.4 var(--nk-font);
  letter-spacing: var(--nk-type-note-track);
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    border-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease);
}

.authoring-submission-tags :deep(.el-check-tag:hover:not(.is-disabled)) {
  border-color: var(--nk-edge-strong);
  background: var(--nk-surface);
  color: var(--nk-ink);
}

.authoring-submission-tags :deep(.el-check-tag.is-checked) {
  border-color: var(--nk-primary);
  background: var(--nk-primary-soft);
  color: var(--nk-primary-ink);
}

.authoring-submission-tags :deep(.el-check-tag.is-checked:hover:not(.is-disabled)) {
  border-color: var(--nk-primary);
  background: var(--nk-primary-soft);
  color: var(--nk-primary-ink);
}

.authoring-submission-tags :deep(.el-check-tag.is-disabled) {
  opacity: 0.45;
  cursor: not-allowed;
}

.authoring-submission-tags :deep(.el-check-tag:focus-visible) {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

.authoring-submission-tags__count {
  margin: var(--nk-s-2) 0 0;
  font-variant-numeric: tabular-nums;
}

@media (prefers-reduced-motion: reduce) {
  .authoring-submission-tags :deep(.el-check-tag) {
    transition: none;
  }
}
</style>
