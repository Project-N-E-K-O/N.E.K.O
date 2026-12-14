<template>
  <section class="authoring-guide" :aria-label="guide.labels.guide">
    <p class="authoring-guide__summary">{{ fill(page.summary) }}</p>
    <details class="authoring-guide__details" :open="open">
      <summary>
        <el-icon aria-hidden="true"><Reading /></el-icon>
        <span>{{ guide.labels.guide }}</span>
      </summary>
      <div class="authoring-guide__body">
        <section v-for="section in page.sections" :key="section.title" class="authoring-guide__section">
          <h4>{{ section.title }}</h4>
          <p v-for="(text, index) in section.paragraphs ?? []" :key="`p${index}`">{{ fill(text) }}</p>
          <ol v-if="section.steps?.length">
            <li v-for="(text, index) in section.steps" :key="`s${index}`">{{ fill(text) }}</li>
          </ol>
          <AuthoringGuideCommand
            v-for="(item, index) in section.commands ?? []"
            :key="`c${index}`"
            :label="item.label ? fill(item.label) : undefined"
            :command="fill(item.command)"
            :note="unsafeNote(item.note)"
          />
          <p v-if="section.links?.length" class="authoring-guide__links">
            <a
              v-for="link in section.links"
              :key="link.url"
              href="#"
              @click.prevent="openExternalUrl(link.url)"
              >{{ link.label }}</a
            >
          </p>
        </section>
      </div>
    </details>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { Reading } from '@element-plus/icons-vue'
import AuthoringGuideCommand from '@/components/authoring/AuthoringGuideCommand.vue'
import { fillGuide, publishGuide, type GuideNoteId, type GuideParams } from '@/components/authoring/publishGuide'
import type { PublishPageId } from '@/components/authoring/publishFlow'
import { openExternalUrl } from '@/utils/openExternal'

/**
 * The beginner guide of one publish page: a summary that is always shown, and
 * the full explanation in a disclosure collapsed by default unless `open` is true.
 */
const props = withDefaults(
  defineProps<{ pageId: PublishPageId; params: GuideParams; open?: boolean }>(),
  { open: false },
)
const { locale, t } = useI18n()
const guide = computed(() => publishGuide(locale.value))
const page = computed(() => guide.value.pages[props.pageId])
const fill = (text: string) => fillGuide(text, props.params)
const UNSAFE_NOTES = { branch: 'publishGuideBranchUnsafe', dirArg: 'publishGuideDirUnsafe' } as const
/** Asks to rename a value no quoting keeps literal; the raw value is never offered for pasting. */
function unsafeNote(id: GuideNoteId | undefined) {
  return id && props.params.unsafe?.[id] ? t(`authoring.${UNSAFE_NOTES[id]}`) : undefined
}
</script>

<style scoped>
.authoring-guide {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
}

.authoring-guide__summary {
  margin: 0;
  color: var(--nk-ink-2);
  font: var(--nk-type-hint);
  letter-spacing: var(--nk-type-hint-track);
  line-height: 1.65;
  -webkit-user-select: text;
  user-select: text;
}

/* Flush disclosure tray (no nested card shadow) */
.authoring-guide__details {
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
}

.authoring-guide__details > summary {
  display: flex;
  align-items: center;
  gap: var(--nk-s-2);
  padding: var(--nk-s-2) var(--nk-s-3);
  border-radius: var(--nk-r-ctl);
  color: var(--nk-primary-ink);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  cursor: pointer;
  list-style: none;
  user-select: none;
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.authoring-guide__details > summary::-webkit-details-marker {
  display: none;
}

.authoring-guide__details > summary::after {
  content: '';
  margin-inline-start: auto;
  width: 6px;
  height: 6px;
  flex-shrink: 0;
  border-right: 1.5px solid currentColor;
  border-bottom: 1.5px solid currentColor;
  transform: rotate(-45deg);
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.authoring-guide__details[open] > summary::after {
  transform: rotate(45deg);
}

.authoring-guide__details > summary:hover {
  background: var(--nk-primary-soft);
}

.authoring-guide__details > summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
}

.authoring-guide__body {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
  padding: var(--nk-s-2) var(--nk-s-4) var(--nk-s-4);
  border-top: 1px solid var(--nk-line);
}

.authoring-guide__section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.authoring-guide__section h4 {
  margin: 0;
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: var(--nk-type-hint-track);
  color: var(--nk-ink);
}

.authoring-guide__section p,
.authoring-guide__section ol {
  margin: 0;
  font-size: var(--nk-fs-sm);
  line-height: 1.65;
  color: var(--nk-ink-2);
  -webkit-user-select: text;
  user-select: text;
}

.authoring-guide__section ol {
  padding-left: 1.4em;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.authoring-guide__links {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-4);
}

.authoring-guide__links a {
  color: var(--nk-primary-ink);
  font-weight: 500;
  text-decoration: none;
}

.authoring-guide__links a:hover {
  text-decoration: underline;
  text-underline-offset: 2px;
}

@media (prefers-reduced-motion: reduce) {
  .authoring-guide__details > summary,
  .authoring-guide__details > summary::after {
    transition: none;
  }
}
</style>
