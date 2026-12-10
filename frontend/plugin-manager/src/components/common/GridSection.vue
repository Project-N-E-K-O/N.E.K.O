<template>
  <Transition
    appear
    :css="false"
    @leave-cancelled="cancel"
    @enter="enterSection"
    @leave="leaveSection"
  >
    <section
      v-if="items.length > 0"
      class="grid-section"
      :class="[
        sectionClass,
        {
          'grid-section--large': items.length > motionPolicy.largeList,
          'grid-section--with-header': Boolean($slots.header || title),
        },
      ]"
      :data-yui-guide-id="sectionGuideId"
    >
      <div
        v-if="$slots.header || title"
        class="grid-section__header"
        :class="headerClass"
        :data-yui-guide-id="headerGuideId"
      >
        <slot name="header">
          <span class="grid-section__title" data-motion="move">
            <el-icon v-if="icon" class="grid-section__icon"><component :is="icon" /></el-icon>
            <span class="grid-section__heading">
              <span class="grid-section__label nk-capbox">{{ title }}</span>
              <span class="grid-section__title-count nk-capbox">(<Transition name="count-fade" mode="out-in"><span :key="displayCount" class="grid-section__count-num">{{ displayCount }}</span></Transition>)</span>
            </span>
          </span>
        </slot>
      </div>

      <TransitionGroup
        ref="grid"
        :css="false"
        :move-class="motionPhase === 'filter' || items.length > motionPolicy.largeList ? 'grid-item-still' : 'grid-item-move'"
        @enter="enterItem"
        @leave="leaveItem"
        @leave-cancelled="element => { cancel(element); clearLeavingItemStyles(element) }"
        tag="div"
        class="grid-section__grid"
        :class="gridLayoutClass"
        :style="{ '--grid-section-item-rows': sharedRows ? itemRowSpan : undefined }"
        @before-leave="pinLeavingItem"
        @after-leave="clearLeavingItemStyles"
      >
        <div
          v-for="(item, index) in items"
          :key="item.id"
          class="grid-section__item"
          :class="itemClass(item)"
          :data-yui-guide-id="itemGuideIdFor(item, index)"
          :data-motion-index="index"
        >
          <Transition name="check-pop">
            <button
              v-if="multiSelectEnabled"
              type="button"
              class="grid-section__select"
              data-reflow="end"
              :aria-pressed="isItemSelected(item.id)"
              :aria-label="t('common.toggleSelection')"
              @click.stop="handleToggleSelection(item.id, $event)"
            >
              <span
                class="grid-section__paw nk-pawmark"
                :class="{ 'is-on': isItemSelected(item.id) }"
                aria-hidden="true"
              />
            </button>
          </Transition>

          <slot
            name="item"
            :item="item"
            :index="index"
            :layout-mode="layoutMode"
            :is-selected="isItemSelected(item.id)"
            :multi-select-enabled="multiSelectEnabled"
            :shared-rows="sharedRows"
          />
        </div>
      </TransitionGroup>
    </section>
  </Transition>
</template>

<script setup lang="ts" generic="T extends { id: string }">
import { computed, nextTick, onUpdated, useTemplateRef, type Component } from 'vue'
import { unrefElement, useResizeObserver } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { useGridMotionController } from '@/motion/grid'
import { nkFlash, nkFlashOff } from '@/motion/nkFlash'
import { motionPolicy } from '@/motion/policy'
import type { LayoutMode } from '@/composables/useGridWorkbench'

const props = withDefaults(defineProps<{
  title?: string
  icon?: Component
  items: T[]
  /** 标题里显示的总数；分页时传入全部命中数，默认取 items.length。 */
  count?: number
  layoutMode: LayoutMode
  multiSelectEnabled: boolean
  selectedIds: string[]
  variant?: string
  /** Opt in to content-sized row tracks shared by neighbouring items. */
  itemRowSpan?: number
  /** 可选：用于 data-yui-guide-id 的前缀（如 "plugin-list"）。 */
  guidePrefix?: string
  /** Lightweight updates used while the user is actively filtering. */
  motionPhase?: 'initial' | 'filter'
}>(), {
  title: undefined,
  icon: undefined,
  count: undefined,
  variant: 'default',
  itemRowSpan: 1,
  guidePrefix: undefined,
  motionPhase: 'initial',
})

const emit = defineEmits<{
  'toggle-selection': [id: string]
}>()

const { t } = useI18n()

const {
  pinLeavingItem, clearLeavingItemStyles, enterSection, leaveSection,
  enterItem, leaveItem, cancel, reflowColumns, syncColumns,
} = useGridMotionController({
  phase: () => props.motionPhase,
})

// Column count changes on resize glide instead of snapping (motion/grid.ts).
const grid = useTemplateRef('grid')
const gridElement = () => unrefElement(grid) as HTMLElement | null | undefined
useResizeObserver(grid, () => {
  const element = gridElement()
  if (element) reflowColumns(element)
})
onUpdated(() => {
  const element = gridElement()
  if (element) syncColumns(element)
})
const displayCount = computed(() => props.count ?? props.items.length)
const sharedRows = computed(() => props.itemRowSpan > 1 && props.layoutMode !== 'list')
const gridLayoutClass = computed(() => `grid-section__grid--${props.layoutMode}`)

const headerClass = computed(() => {
  if (props.variant === 'adapter') return 'grid-section__header--adapter'
  return ''
})

const sectionClass = computed(() => {
  if (props.variant === 'adapter') return 'grid-section--adapter'
  return ''
})

const sectionGuideId = computed(() =>
  props.guidePrefix ? `${props.guidePrefix}-section-${props.variant}` : undefined,
)
const headerGuideId = computed(() =>
  props.guidePrefix ? `${props.guidePrefix}-section-${props.variant}-header` : undefined,
)

function itemGuideIdFor(item: T, index: number): string | undefined {
  if (!props.guidePrefix) return undefined
  return index === 0
    ? `${props.guidePrefix}-card`
    : `${props.guidePrefix}-card-${item.id}`
}

const selectedIdSet = computed(() => new Set(props.selectedIds))

function isItemSelected(id: string): boolean {
  return selectedIdSet.value.has(id)
}

function handleToggleSelection(id: string, event: MouseEvent) {
  const paw = event.currentTarget instanceof Element
    ? event.currentTarget.querySelector('.nk-pawmark')
    : null
  emit('toggle-selection', id)
  if (!paw) return
  void nextTick(() => {
    if (!paw.isConnected) return
    if (isItemSelected(id)) nkFlash(paw)
    else nkFlashOff(paw)
  })
}

function itemClass(item: T) {
  const selected = props.multiSelectEnabled && isItemSelected(item.id)
  return {
    'grid-section__item--selection-mode': props.multiSelectEnabled,
    'grid-section__item--selected': selected,
    'grid-section__item--shared-rows': sharedRows.value,
    'grid-section__item--list-layout': props.layoutMode === 'list',
  }
}
</script>

<style scoped>
.grid-section {
  position: relative;
}

.grid-section--adapter.grid-section--with-header {
  margin-top: var(--nk-s-6);
}

.grid-section__header {
  margin-bottom: var(--nk-s-3);
}

.grid-section__title {
  display: inline-flex;
  align-items: center;
  gap: var(--nk-s-2);
  font: var(--nk-type-group);
  letter-spacing: var(--nk-type-group-track);
  color: var(--nk-ink);
}

.grid-section__icon {
  flex: none;
  font-size: 14px;
  color: var(--nk-ink-2);
}

.grid-section__heading {
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
}

.grid-section__label {
  display: inline-block;
}

.grid-section__title-count {
  display: inline-block;
  font: 400 var(--nk-fs-sm) / 1.2 var(--nk-font);
  letter-spacing: 0;
  color: var(--nk-ink-2);
}

.grid-section__count-num {
  display: inline-block;
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums lining-nums;
  font-weight: 500;
  line-height: 1;
  text-box: trim-both cap alphabetic;
}

.grid-section__grid {
  display: grid;
  gap: 16px;
  align-items: stretch;
  position: relative;
}

.grid-section__grid--list,
.grid-section__grid--single {
  grid-template-columns: 1fr;
}

.grid-section__grid--double {
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 360px), 1fr));
}

.grid-section__grid--compact {
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 240px), 1fr));
}

.grid-section__item {
  position: relative;
  display: flex;
  flex-direction: column;
  height: 100%;
}

/* Swallows hover while scrolling. A shield instead of pointer-events on the
   grid: that inherited toggle restyles every card node at scroll start/stop. */
[data-scrolling] .grid-section__grid::after {
  content: '';
  position: absolute;
  inset: 0;
  z-index: 3;
}

/* Keep the full DOM for selection, tutorial anchors, and keyboard navigation,
 * while letting Chromium skip layout/paint work for far-off cards in large
 * registries. The placeholder height tracks a typical card so the scroll
 * track barely moves before an item is first measured; `auto` keeps the real
 * size afterwards.
 *
 * The paint containment this implies clips the hover shadow/lift and the
 * select badge. The clip margin is scoped to the states that paint outside
 * the card: on every item it costs ~15% scroll fps under CPU throttling.
 * Dropping it waits out the card's hover shadow fade. */
.grid-section--large .grid-section__item {
  content-visibility: auto;
  contain-intrinsic-size: auto 0px auto 200px;
  transition: overflow-clip-margin 0s var(--motion-duration-normal) allow-discrete;
}

/* Select badge sits 6px outside, plus its own shadow. */
.grid-section--large .grid-section__item--selection-mode {
  overflow-clip-margin: 20px;
  transition-delay: 0s;
}

/* Reserve room for hover shadows and keyboard focus outside the card. */
.grid-section--large .grid-section__item:is(:hover, :focus-within, .grid-section__item--selected) {
  overflow-clip-margin: 48px;
  transition-delay: 0s;
}

.grid-section__select {
  position: absolute;
  top: -6px;
  right: -6px;
  z-index: 2;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  border: 0;
  padding: 0;
  margin: 0;
  background: var(--nk-surface-solid);
  border-radius: var(--nk-r-mark);
  box-shadow: var(--nk-shadow-1);
  font: inherit;
  color: inherit;
  -webkit-appearance: none;
  appearance: none;
  transition: transform var(--nk-t-fast) var(--nk-ease), box-shadow var(--nk-t-base) var(--nk-ease);
}

.grid-section__select:hover {
  box-shadow: var(--nk-hover-ring), var(--nk-shadow-1);
}

.grid-section__select:hover .grid-section__paw:not(.is-on) {
  border-color: var(--nk-primary);
}

.grid-section__select:active {
  transform: scale(var(--nk-press-sm));
}

.grid-section__select:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 4px;
  border-radius: var(--nk-r-mark);
}

.grid-section__paw {
  width: 24px;
  height: 24px;
}

.check-pop-enter-active {
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-base) var(--nk-ease);
}

.check-pop-leave-active {
  transition:
    opacity var(--nk-t-fast) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease);
}

.check-pop-enter-from,
.check-pop-leave-to {
  opacity: 0;
  transform: translateY(calc(var(--nk-rise-shift, 14px) * -0.3));
}

.grid-section__item--selected :deep(.plugin-card__surface),
.grid-section__item--selected :deep(.grid-section-card),
.grid-section__item--selected :deep(.plugin-list-row-card) {
  border-color: var(--nk-primary);
  box-shadow: 0 0 0 3px var(--nk-primary-soft), var(--nk-lit-glow);
}

.grid-section__item--selection-mode {
  cursor: pointer;
}

.grid-section__item--selection-mode:hover :deep(.plugin-card__surface),
.grid-section__item--selection-mode:hover :deep(.plugin-list-row-card) {
  border-color: var(--nk-primary);
}

.grid-section__item :deep(.plugin-card) {
  height: 100%;
}

/* Subgrid needs each card to contribute its intrinsic content sizes. Size
 * containment for offscreen items would replace these with placeholders. */
@supports (grid-template-rows: subgrid) {
  .grid-section__item--shared-rows {
    display: grid;
    grid-row: span var(--grid-section-item-rows);
    grid-template-rows: subgrid;
    row-gap: 0;
    height: auto;
  }

  .grid-section--large .grid-section__item--shared-rows {
    content-visibility: visible;
    contain-intrinsic-size: none;
  }
}

.grid-section__item :deep(.el-card__body) {
  flex: 1;
  display: flex;
  flex-direction: column;
}

.grid-item-move {
  transition: transform var(--motion-duration-normal) var(--motion-ease-standard);
}

.count-fade-enter-active,
.count-fade-leave-active {
  transition:
    opacity var(--motion-duration-fast) var(--motion-ease-standard),
    transform var(--motion-duration-fast) var(--motion-ease-standard);
}

.count-fade-enter-from,
.count-fade-leave-to {
  opacity: 0;
  transform: translateY(calc(var(--nk-rise-shift, 14px) * 0.4));
}

@media (prefers-reduced-motion: reduce) {
  .grid-item-move,
  .count-fade-enter-active,
  .count-fade-leave-active {
    transition-duration: 0.01ms;
    transition-delay: 0ms;
  }

  .grid-section__item :deep(.plugin-card),
  .grid-section__item :deep(.plugin-card__surface),
  .grid-section__item :deep(.plugin-list-row-card),
  .grid-section__select,
  .check-pop-enter-active,
  .check-pop-leave-active {
    transition: none;
  }

  .grid-section__select:active {
    transform: none;
  }
}
</style>
