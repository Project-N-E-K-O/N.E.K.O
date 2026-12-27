<template>
  <nav class="authoring-stepper" :aria-label="t('authoring.publishStepperLabel')">
    <ol ref="list" class="authoring-stepper__list">
      <li v-for="(step, index) in steps" :key="step.id" class="authoring-stepper__item">
        <button
          type="button"
          class="authoring-stepper__node"
          :class="[
            `authoring-stepper__node--${step.state}`,
            {
              'authoring-stepper__node--current': step.id === currentStepId,
              'authoring-stepper__node--selected': step.id === selectedStepId,
            },
          ]"
          :aria-current="step.id === selectedStepId ? 'step' : undefined"
          :data-step="step.id"
          :aria-label="`${index}. ${t(titles[step.id])}: ${t(stateLabels[step.state])}`"
          @click="emit('select', step.id)"
        >
          <span class="authoring-stepper__marker" aria-hidden="true">
            <i v-if="step.state === 'done'" class="authoring-stepper__paw" />
            <el-icon v-else-if="step.state === 'failed'"><XCircleIcon /></el-icon>
            <el-icon v-else-if="step.state === 'waiting'"><ClockIcon /></el-icon>
            <el-icon v-else-if="step.state === 'unknown'"><HelpIcon /></el-icon>
            <template v-else>{{ index }}</template>
          </span>
          <span class="authoring-stepper__text">
            <span class="authoring-stepper__title">{{ t(titles[step.id]) }}</span>
            <span class="authoring-stepper__state">{{ t(stateLabels[step.state]) }}</span>
          </span>
        </button>
      </li>
    </ol>
    <div class="authoring-stepper__actions">
      <slot name="actions" />
    </div>
  </nav>
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconClock, iconHelp, iconXCircle } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import type { PublishPageId, PublishStep, PublishStepState } from '@/components/authoring/publishFlow'
const ClockIcon = nekoElIcon(iconClock)
const HelpIcon = nekoElIcon(iconHelp)
const XCircleIcon = nekoElIcon(iconXCircle)

/** The publish pages as one row of page tabs; a click asks the page to show that page. */
const props = defineProps<{
  /** Step 0 first, then the publish steps; a page is numbered by its index. */
  steps: (Omit<PublishStep, 'id'> & { id: PublishPageId })[]
  /** The page to act on next. */
  currentStepId: PublishPageId | null
  /** The page shown. */
  selectedStepId: PublishPageId
  titles: Record<PublishPageId, string>
  stateLabels: Record<PublishStepState, string>
}>()
const emit = defineEmits<{ select: [id: PublishPageId] }>()
const { t } = useI18n()

const list = ref<HTMLElement | null>(null)

/**
 * The names take two lines, or one line each: all of them alike. Two lines wherever every name fits in two
 * without breaking a word; as soon as one does not, every name keeps to one line and ends in an ellipsis.
 * Set on the element, not bound: it is read and written in one go, before anything is painted.
 */
function fitNames() {
  const row = list.value
  if (!row) return
  delete row.dataset.names
  const titles = [...row.querySelectorAll<HTMLElement>('.authoring-stepper__title')]
  // A name being scrolled (hover or focus) has its width and indent set on it by neko-ui.js: measured without them.
  const scrolling = titles.map((title) => title.style.cssText)
  titles.forEach((title) => { title.style.cssText = '' })
  const fits = titles.every((title) => (
    title.scrollWidth <= title.clientWidth
    && title.clientHeight <= Number.parseFloat(getComputedStyle(title).lineHeight) * 2.5
  ))
  titles.forEach((title, index) => { title.style.cssText = scrolling[index] ?? '' })
  // Without a width (the names are hidden in a narrow window) every one of them "fits".
  if (!fits) row.dataset.names = 'one-line'
}

let resized: ResizeObserver | null = null
let alive = true
onMounted(() => {
  fitNames()
  void document.fonts?.ready.then(() => { if (alive) fitNames() })
  if (typeof ResizeObserver !== 'function' || !list.value) return
  // The width only: switching between the two changes the height.
  let width = -1
  resized = new ResizeObserver((entries) => {
    const now = entries[0]?.contentRect.width ?? 0
    if (now === width) return
    width = now
    fitNames()
  })
  resized.observe(list.value)
})
onBeforeUnmount(() => {
  alive = false
  resized?.disconnect()
})
watch(() => props.steps.map((step) => t(props.titles[step.id])).join('\n'), fitNames, { flush: 'post' })
</script>

<style scoped>
.authoring-stepper {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-3);
  padding-bottom: var(--nk-s-3);
  border-bottom: 1px solid var(--nk-line);
}

.authoring-stepper__list {
  display: grid;
  grid-template-rows: auto auto auto;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  flex: 1 1 560px;
  min-width: 0;
  margin: 0;
  padding: 0;
  list-style: none;
  gap: 0 var(--nk-s-1);
}

.authoring-stepper__item {
  position: relative;
  min-width: 0;
}

/* The mark, the name and the state of every step in one set of rows (subgrid): where a name takes two
   lines, all of them have the room for two, and the states stay on one line. */
.authoring-stepper__item,
.authoring-stepper__node {
  display: grid;
  grid-row: 1 / span 3;
  grid-template-rows: subgrid;
  grid-template-columns: minmax(0, 1fr);
}

/* Subtle horizontal track linking step circles */
.authoring-stepper__item:not(:last-child)::after {
  content: '';
  position: absolute;
  top: 21px;
  left: calc(50% + 18px);
  right: calc(-50% + 18px - var(--nk-s-1));
  height: 1px;
  background: var(--nk-line);
  pointer-events: none;
}

.authoring-stepper__node {
  position: relative;
  z-index: 1;
  justify-items: center;
  row-gap: 0;
  width: 100%;
  padding: 7px 3px 8px;
  border: 1px solid transparent;
  border-radius: var(--nk-r-ctl);
  background: transparent;
  color: var(--nk-ink-2);
  font: inherit;
  text-align: center;
  cursor: pointer;
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    border-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease);
}

.authoring-stepper__node:hover:not(.authoring-stepper__node--selected) {
  background: var(--nk-surface-2);
  color: var(--nk-ink);
}

.authoring-stepper__node:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

/* The step to act on next: a dashed outline. */
.authoring-stepper__node--current {
  border-color: var(--nk-primary);
  border-style: dashed;
}

/* The page shown: solid, soft primary highlight. */
.authoring-stepper__node--selected {
  border-color: var(--nk-primary);
  border-style: solid;
  background: var(--nk-primary-soft);
  color: var(--nk-primary-ink);
}

.authoring-stepper__marker {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border: var(--nk-stroke) solid currentColor;
  border-radius: 50%;
  background: var(--nk-surface);
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.authoring-stepper__paw {
  position: relative;
  display: inline-block;
  width: 15px;
  height: 15px;
}

.authoring-stepper__paw::before,
.authoring-stepper__paw::after {
  content: '';
  position: absolute;
  inset: 0;
}

.authoring-stepper__paw::before {
  background: var(--nk-on-lit-mark-shadow, transparent);
  mask: var(--nk-paw-shadow-mask) center / contain no-repeat;
}

.authoring-stepper__paw::after {
  background: var(--nk-on-lit-mark);
  mask: var(--nk-paw-mask) center / contain no-repeat;
}

.authoring-stepper__node--done .authoring-stepper__marker,
.authoring-stepper__node--selected .authoring-stepper__marker {
  border-color: transparent;
  background: var(--nk-lit);
  color: var(--nk-on-lit);
  box-shadow: var(--nk-lit-glow);
}

.authoring-stepper__node--failed:not(.authoring-stepper__node--selected) .authoring-stepper__marker {
  border-color: var(--nk-danger);
  color: var(--nk-danger);
}

.authoring-stepper__node--todo:not(.authoring-stepper__node--selected) .authoring-stepper__marker {
  border-color: var(--nk-warn);
  color: var(--nk-warn);
}

.authoring-stepper__node--waiting:not(.authoring-stepper__node--selected) .authoring-stepper__marker {
  border-color: var(--nk-edge);
  border-style: dashed;
  color: var(--nk-ink-2);
}

.authoring-stepper__node--unknown:not(.authoring-stepper__node--selected) .authoring-stepper__marker {
  border-color: var(--nk-edge);
  color: var(--nk-ink-3);
}

.authoring-stepper__text {
  display: contents;
}

.authoring-stepper__title {
  align-self: start;
  max-width: 100%;
  margin-top: 6px;
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  line-height: 1.35;
  text-wrap: balance;
}

/* Lines end between words only. */
.authoring-stepper__title:lang(ja) {
  word-break: auto-phrase;
}

.authoring-stepper__title:lang(ko) {
  word-break: keep-all;
}

/* One line each, where one of the names would need a third (fitNames). Cut across only: the tails of g and y stay.
   Pointing at a step scrolls its name (neko-ui.js). */
.authoring-stepper__list[data-names='one-line'] .authoring-stepper__title {
  white-space: nowrap;
  overflow-x: clip;
  overflow-y: visible;
  text-overflow: ellipsis;
}

.authoring-stepper__state {
  max-width: 100%;
  margin: 2px 0 -2px;
  padding-bottom: 2px; /* room for the tails of g and y inside the clip */
  color: var(--nk-ink-2);
  font: var(--nk-type-note);
  font-size: var(--nk-fs-2xs, 11px);
  line-height: 1.3;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.authoring-stepper__actions {
  display: flex;
  margin-left: auto;
  flex-shrink: 0;
}

@container authoring (max-width: 780px) {
  .authoring-stepper__text {
    display: none;
  }

  .authoring-stepper__node {
    padding: 6px 4px;
  }

  .authoring-stepper__item:not(:last-child)::after {
    top: 20px;
  }
}

@media (max-width: 780px) {
  .authoring-stepper__text {
    display: none;
  }

  .authoring-stepper__node {
    padding: 6px 4px;
  }

  .authoring-stepper__item:not(:last-child)::after {
    top: 20px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .authoring-stepper__node {
    transition: none;
  }
}
</style>
