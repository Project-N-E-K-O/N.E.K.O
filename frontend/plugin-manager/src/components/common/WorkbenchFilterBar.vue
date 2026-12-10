<template>
  <div class="wb-filter-bar" :class="{ 'wb-filter-bar--inline': inline }">
    <div class="wb-filter-bar__skin" data-motion="skin" aria-hidden="true" />
    <div v-if="$slots.leading" class="wb-filter-bar__leading">
      <slot name="leading" />
    </div>
    <div class="wb-filter-bar__controls">
      <div
        v-if="ruleGroups.length > 0"
        ref="anchorRef"
        class="wb-filter-bar__rules-anchor"
      >
        <button
          ref="triggerRef"
          class="wb-filter-bar__rules-trigger"
          :class="{ 'wb-filter-bar__rules-trigger--active': rulesVisible }"
          type="button"
          aria-haspopup="dialog"
          :aria-expanded="rulesVisible"
          :aria-controls="rulesId"
          :data-yui-guide-id="guideIds?.rulesTrigger"
          data-motion="resize"
          @click.stop="toggleRules"
          @keydown.down.prevent="openRules()"
        >
          <el-icon><Operation /></el-icon>
          <span class="nk-capbox">{{ rulesTriggerLabel }}</span>
          <svg class="wb-filter-bar__rules-arrow" viewBox="0 0 12 12" fill="none">
            <path
              d="M3 5L6 8L9 5"
              stroke="currentColor"
              stroke-width="1.5"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
        </button>
      </div>

      <Teleport to="body">
        <Transition name="wb-rules-panel">
          <div
            v-if="rulesVisible"
            ref="panelRef"
            :id="rulesId"
            role="dialog"
            :aria-label="rulesTitle || rulesTriggerLabel"
            class="wb-filter-rules-dropdown"
            :style="dropdownStyle"
            @keydown="onPanelKeyDown"
          >
            <div class="wb-filter-rules-panel">
              <div class="wb-filter-rules-panel__header">
                <div class="wb-filter-rules-panel__title">{{ rulesTitle }}</div>
                <div v-if="rulesHint" class="wb-filter-rules-panel__hint">{{ rulesHint }}</div>
              </div>

              <div
                v-for="(group, gi) in ruleGroups"
                :key="group.key"
                class="wb-filter-rules-group"
                :style="{ '--group-index': gi }"
              >
                <div class="wb-filter-rules-group__title">{{ group.title }}</div>
                <div class="wb-filter-rules-group__list">
                  <button
                    v-for="(rule, ri) in group.rules"
                    :key="rule.token"
                    type="button"
                    class="wb-filter-rule-chip"
                    :style="{ '--chip-index': gi * 6 + ri }"
                    @click="appendToken(rule.token)"
                  >
                    <span class="wb-filter-rule-chip__token">{{ rule.token }}</span>
                    <span class="wb-filter-rule-chip__label">{{ rule.label }}</span>
                  </button>
                </div>
              </div>
            </div>
          </div>
        </Transition>
      </Teleport>

      <!-- Keep flex line breaking on the slot; resize keyframes belong to its child. -->
      <div class="wb-filter-bar__input-slot">
        <div class="wb-filter-bar__input" data-motion="resize">
          <el-input
            ref="inputRef"
            :model-value="filterText"
            clearable
            :data-yui-guide-id="guideIds?.input"
            :placeholder="placeholder"
            @update:model-value="(v: string) => $emit('update:filterText', v)"
          />
        </div>
      </div>
    </div>
    <!-- 分组页签与视图切换紧贴底部细线，去除了厚灰外框与双重胶囊。 -->
    <div v-if="$slots.footer" class="wb-filter-bar__footer">
      <slot name="footer" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { Operation } from '@element-plus/icons-vue'
import { ElInput } from 'element-plus'
import type { FilterRuleGroupDescriptor } from '@/composables/workbenchDescriptors'

interface GuideIds {
  rulesTrigger?: string
  input?: string
}

const props = withDefaults(defineProps<{
  filterText: string
  inline?: boolean
  ruleGroups?: FilterRuleGroupDescriptor[]
  placeholder?: string
  /** Filter-rules 下拉触发按钮的文字。 */
  rulesTriggerLabel?: string
  /** Filter-rules 下拉内部标题。 */
  rulesTitle?: string
  /** Filter-rules 下拉内部提示。 */
  rulesHint?: string
  guideIds?: GuideIds
}>(), {
  inline: false,
  ruleGroups: () => [],
  placeholder: '',
  rulesTriggerLabel: '',
  rulesTitle: '',
  rulesHint: '',
  guideIds: undefined,
})

const emit = defineEmits<{
  'update:filterText': [value: string]
}>()

defineSlots<{
  leading?: () => unknown
  footer?: () => unknown
}>()

// ─── 规则下拉定位 + 悬停关闭 ──────────────────────────────────────

const rulesVisible = ref(false)
const rulesId = `workbench-rules-${useId()}`
const triggerRef = ref<HTMLButtonElement | null>(null)
const anchorRef = ref<HTMLElement | null>(null)
const panelRef = ref<HTMLElement | null>(null)
const inputRef = ref<InstanceType<typeof ElInput> | null>(null)
const dropdownPos = ref({ top: 0, left: 0, width: 400, maxHeight: 0 })
let hideTimer: number | null = null

const dropdownStyle = computed(() => ({
  position: 'fixed' as const,
  top: `${dropdownPos.value.top}px`,
  left: `${dropdownPos.value.left}px`,
  width: `${dropdownPos.value.width}px`,
  maxHeight: `${dropdownPos.value.maxHeight}px`,
  overflowY: 'auto' as const,
}))

function updateDropdownPos() {
  const anchor = anchorRef.value
  if (!anchor) return
  const rect = anchor.getBoundingClientRect()
  const viewport = window.visualViewport
  const viewportLeft = viewport?.offsetLeft ?? 0
  const viewportTop = viewport?.offsetTop ?? 0
  const width = Math.max(0, (viewport?.width ?? window.innerWidth) - 16)
  const bottom = viewportTop + (viewport?.height ?? window.innerHeight) - 8
  const left = viewportLeft + 8
  const top = viewportTop + 8
  const panelWidth = Math.min(400, width)
  const below = Math.max(0, bottom - Math.max(top, rect.bottom + 8))
  const above = Math.max(0, Math.min(bottom, rect.top - 8) - top)
  // scrollHeight retains the natural content height after the panel is capped.
  const naturalHeight = Math.max(panelRef.value?.scrollHeight ?? 0, panelRef.value?.getBoundingClientRect().height ?? 0)
  const opensAbove = naturalHeight > below && above > below
  const maxHeight = opensAbove ? above : below
  const panelHeight = Math.min(naturalHeight, maxHeight)
  dropdownPos.value = {
    top: opensAbove ? Math.max(top, Math.min(bottom, rect.top - 8) - panelHeight) : Math.min(bottom, Math.max(top, rect.bottom + 8)),
    left: Math.max(left, Math.min(rect.left, left + width - panelWidth)),
    width: panelWidth,
    maxHeight,
  }
}

function closeRules(restoreFocus = true) {
  if (restoreFocus) triggerRef.value?.focus()
  if (panelRef.value) panelRef.value.inert = true
  rulesVisible.value = false
  clearHideTimer()
}

async function openRules(focusRules = true) {
  clearHideTimer()
  updateDropdownPos()
  rulesVisible.value = true
  await nextTick()
  if (panelRef.value) panelRef.value.inert = false
  updateDropdownPos()
  if (focusRules) panelRef.value?.querySelector<HTMLButtonElement>('button')?.focus()
}

function toggleRules(event: MouseEvent) {
  if (rulesVisible.value) closeRules()
  else void openRules(event.detail === 0)
}

function onDocumentKeyDown(event: KeyboardEvent) {
  if (event.key !== 'Escape') return
  event.preventDefault()
  closeRules()
}

function onPanelKeyDown(event: KeyboardEvent) {
  if (event.key !== 'Tab') return
  const buttons = panelRef.value?.querySelectorAll<HTMLButtonElement>('button')
  if (!buttons?.length) return
  if (event.shiftKey && document.activeElement === buttons[0]) {
    event.preventDefault()
    closeRules()
  } else if (!event.shiftKey && document.activeElement === buttons[buttons.length - 1]) {
    event.preventDefault()
    closeRules(false)
    inputRef.value?.focus()
  }
}

function appendToken(token: string) {
  const current = props.filterText.trim()
  const nextValue = current ? `${current} ${token}` : token
  emit('update:filterText', nextValue)
  closeRules(false)
  nextTick(() => inputRef.value?.focus())
}

function getUnionRect(pad: number) {
  const rects: DOMRect[] = []
  if (anchorRef.value) rects.push(anchorRef.value.getBoundingClientRect())
  if (panelRef.value) rects.push(panelRef.value.getBoundingClientRect())
  if (rects.length === 0) return null
  return {
    left: Math.min(...rects.map((r) => r.left)) - pad,
    top: Math.min(...rects.map((r) => r.top)) - pad,
    right: Math.max(...rects.map((r) => r.right)) + pad,
    bottom: Math.max(...rects.map((r) => r.bottom)) + pad,
  }
}

function isInsideRulesArea(x: number, y: number) {
  const union = getUnionRect(40)
  if (!union) return false
  return x >= union.left && x <= union.right && y >= union.top && y <= union.bottom
}

function clearHideTimer() {
  if (hideTimer) {
    clearTimeout(hideTimer)
    hideTimer = null
  }
}

function scheduleHide() {
  clearHideTimer()
  hideTimer = window.setTimeout(() => {
    // Mouse movement must not dismiss a disclosure being used with a keyboard.
    if (!panelRef.value?.contains(document.activeElement)) closeRules(false)
    hideTimer = null
  }, 1000)
}

function onDocumentMouseMove(event: MouseEvent) {
  if (!rulesVisible.value) return
  if (isInsideRulesArea(event.clientX, event.clientY)) {
    clearHideTimer()
  } else if (!hideTimer) {
    scheduleHide()
  }
}

function onDocumentMouseDown(event: MouseEvent) {
  if (!rulesVisible.value) return
  const target = event.target as Node
  if (anchorRef.value?.contains(target) || panelRef.value?.contains(target)) return
  closeRules(false)
}

function startListeners() {
  document.addEventListener('mousemove', onDocumentMouseMove)
  document.addEventListener('mousedown', onDocumentMouseDown, true)
  document.addEventListener('keydown', onDocumentKeyDown)
  // The rules panel is ``position: fixed`` and only computes its top/left
  // once at open time. Without these listeners, scrolling any ancestor
  // (sidebar list, page main, dropdown's own container) or resizing the
  // window leaves the panel anchored to the viewport while the trigger
  // button moves underneath — visually the panel "drifts" off the
  // anchor. Re-running ``updateDropdownPos`` keeps them aligned.
  //
  // ``capture: true`` on scroll so we catch scrolls inside any scrollable
  // ancestor, not just window-level scrolls. ``passive`` is implicit (we
  // don't preventDefault) and would only matter for touch perf budgets,
  // which a single getBoundingClientRect doesn't strain.
  window.addEventListener('scroll', updateDropdownPos, true)
  window.addEventListener('resize', updateDropdownPos)
  window.visualViewport?.addEventListener('resize', updateDropdownPos)
  window.visualViewport?.addEventListener('scroll', updateDropdownPos)
}

function stopListeners() {
  document.removeEventListener('mousemove', onDocumentMouseMove)
  document.removeEventListener('mousedown', onDocumentMouseDown, true)
  document.removeEventListener('keydown', onDocumentKeyDown)
  window.removeEventListener('scroll', updateDropdownPos, true)
  window.removeEventListener('resize', updateDropdownPos)
  window.visualViewport?.removeEventListener('resize', updateDropdownPos)
  window.visualViewport?.removeEventListener('scroll', updateDropdownPos)
  clearHideTimer()
}

watch(rulesVisible, (visible) => {
  if (visible) startListeners()
  else stopListeners()
})

onBeforeUnmount(stopListeners)
</script>

<style scoped>
/* 清爽单层筛选栏：去掉厚灰圆角壳，保留 skin 占位以兼容抽屉布局 FLIP 过渡。 */
.wb-filter-bar {
  position: relative;
  padding: 2px 0 0;
}

.wb-filter-bar__skin {
  position: absolute;
  inset: 0;
  background: transparent;
  border: 0;
  border-radius: 0;
  pointer-events: none;
}

/* Content stacks above the skin; the teleported rules dropdown is outside. */
.wb-filter-bar > :not(.wb-filter-bar__skin) {
  position: relative;
}

.wb-filter-bar__controls {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  width: 100%;
}

.wb-filter-bar__footer {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 6px 12px;
  flex-wrap: wrap;
  margin-top: 8px;
  border-bottom: 1px solid var(--nk-line);
}

/* 单行内联态（插件主工作台）：左侧分组页签、右侧规则与筛选框、最右布局切换同处一行，窄屏自动折行。 */
.wb-filter-bar--inline {
  display: flex;
  align-items: flex-end;
  flex-wrap: wrap;
  gap: 4px 8px;
  padding: 2px 0 0;
}

.wb-filter-bar--inline .wb-filter-bar__leading {
  display: flex;
  align-items: flex-end;
  flex: 0 1 auto;
  min-width: 0;
}

.wb-filter-bar--inline .wb-filter-bar__controls {
  flex: 1 1 136px;
  width: auto;
  min-width: 0;
  max-width: 360px;
  flex-wrap: nowrap;
  gap: 6px;
  margin-left: auto;
  padding-bottom: 6px;
}

.wb-filter-bar--inline .wb-filter-bar__rules-trigger {
  padding: 0 6px;
  gap: 4px;
}

.wb-filter-bar--inline .wb-filter-bar__input-slot {
  flex: 1 1 60px;
  min-width: 56px;
}

.wb-filter-bar--inline .wb-filter-bar__input :deep(.el-input__wrapper) {
  padding: 1px 8px;
}

.wb-filter-bar--inline .wb-filter-bar__footer {
  margin-top: 0;
  flex: 0 0 auto;
  border-bottom: 0;
  padding-bottom: 4px;
}

@media (max-width: 760px) {
  .wb-filter-bar--inline .wb-filter-bar__controls {
    order: -1;
    flex: 1 0 100%;
    max-width: none;
    margin-left: 0;
    padding-bottom: 2px;
  }

  .wb-filter-bar--inline .wb-filter-bar__footer {
    margin-left: auto;
  }
}

.wb-filter-bar__input-slot {
  flex: 1;
  min-width: 200px;
}

.wb-filter-bar__input {
  width: 100%;
}

.wb-filter-bar__input :deep(.el-input__wrapper) {
  border-radius: var(--nk-r-ctl);
  background-color: var(--nk-surface-solid);
  box-shadow: 0 0 0 var(--nk-stroke) var(--nk-edge) inset;
  transition: box-shadow var(--nk-t-base) var(--nk-ease);
}

.wb-filter-bar__input :deep(.el-input__wrapper:hover) {
  box-shadow: 0 0 0 var(--nk-stroke) var(--nk-primary) inset;
}

.wb-filter-bar__input :deep(.el-input__wrapper.is-focus) {
  box-shadow:
    0 0 0 var(--nk-stroke) var(--nk-primary) inset,
    0 0 0 4px var(--nk-primary-soft);
}

.wb-filter-bar__rules-anchor {
  position: relative;
  flex-shrink: 0;
}

.wb-filter-bar__rules-trigger {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: var(--nk-r-row);
  background: transparent;
  color: var(--nk-ink-2);
  font-family: var(--nk-font);
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  letter-spacing: calc(var(--nk-ls, 1) * .06em);
  cursor: pointer;
  flex-shrink: 0;
  transition:
    background-color var(--nk-t-base) var(--nk-ease),
    color var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease);
}

.wb-filter-bar__rules-trigger .el-icon {
  font-size: 14px;
}

.wb-filter-bar__rules-arrow {
  width: 12px;
  height: 12px;
  margin-left: 1px;
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.wb-filter-bar__rules-trigger--active .wb-filter-bar__rules-arrow {
  transform: rotate(180deg);
}

.wb-filter-bar__rules-trigger:hover {
  color: var(--nk-ink);
  background: var(--nk-primary-soft);
}

.wb-filter-bar__rules-trigger:active {
  transform: scale(var(--nk-press));
}

.wb-filter-bar__rules-trigger--active {
  color: var(--nk-tonal-ink, var(--nk-primary-ink-base));
  background: var(--nk-primary-soft);
}

.wb-filter-bar__rules-trigger--active:hover {
  color: var(--nk-tonal-hover-ink, var(--nk-tonal-ink, var(--nk-primary-ink-base)));
  background: var(--nk-tonal-hover-bg);
}

/* 下拉是 teleport 到 body 的，需要全局样式 */
:global(.wb-filter-rules-dropdown) {
  z-index: var(--nk-z-popover);
  width: 400px;
  box-sizing: border-box;
  padding: var(--nk-s-4);
  border-radius: var(--nk-r-card);
  border: var(--nk-stroke) solid var(--nk-line-strong);
  background: var(--nk-surface-solid);
  box-shadow: var(--nk-shadow-2);
  color: var(--nk-ink);
  transform-origin: top left;
}

.wb-filter-bar__rules-trigger:focus-visible,
:global(.wb-filter-rule-chip:focus-visible) {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 2px;
}

:global(.wb-rules-panel-enter-active) {
  transition:
    opacity var(--nk-t-base) var(--nk-ease),
    transform var(--nk-t-base) var(--nk-ease);
}

:global(.wb-rules-panel-leave-active) {
  transition:
    opacity var(--nk-t-fast) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease);
}

:global(.wb-rules-panel-enter-from) {
  opacity: 0;
  transform: translateY(var(--nk-drop-shift, -8px));
}

:global(.wb-rules-panel-leave-to) {
  opacity: 0;
  transform: translateY(calc(var(--nk-drop-shift, -8px) * 0.6));
}

:global(.wb-rules-panel-enter-to),
:global(.wb-rules-panel-leave-from) {
  opacity: 1;
  transform: translateY(0);
}

:global(.wb-filter-rules-panel) {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-4);
}

:global(.wb-filter-rules-panel__header) {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-1);
}

:global(.wb-filter-rules-panel__title) {
  font-size: var(--nk-fs-md);
  font-weight: 500;
  color: var(--nk-ink);
}

:global(.wb-filter-rules-panel__hint) {
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
  line-height: 1.5;
}

:global(.wb-filter-rules-group) {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  animation: wb-group-slide-in var(--nk-t-base) var(--nk-ease) backwards;
  animation-delay: min(calc(var(--group-index, 0) * 45ms + 60ms), var(--motion-stagger-max));
}

@keyframes wb-group-slide-in {
  from {
    opacity: 0;
    transform: translateY(calc(var(--nk-rise-shift, 14px) * 0.5));
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

:global(.wb-filter-rules-group__title) {
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  color: var(--nk-ink-2);
  letter-spacing: calc(var(--nk-ls, 1) * .06em);
  text-transform: uppercase;
}

:global(.wb-filter-rules-group__list) {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

:global(.wb-filter-rule-chip) {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border: 1px solid var(--nk-card-edge);
  border-radius: var(--nk-r-row);
  background: var(--nk-surface-2);
  color: var(--nk-ink);
  font-size: var(--nk-fs-xs);
  cursor: pointer;
  animation: wb-chip-pop-in var(--nk-t-base) var(--nk-ease) backwards;
  animation-delay: min(calc(var(--chip-index, 0) * 20ms + 80ms), var(--motion-stagger-max));
  transition:
    transform var(--nk-t-fast) var(--nk-ease),
    border-color var(--nk-t-fast) var(--nk-ease),
    box-shadow var(--nk-t-fast) var(--nk-ease),
    background-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease);
}

@keyframes wb-chip-pop-in {
  from {
    opacity: 0;
    transform: translateY(calc(var(--nk-rise-shift, 14px) * 0.3));
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

:global(.wb-filter-rule-chip:hover) {
  border-color: var(--nk-edge);
  box-shadow: var(--nk-hover-ring);
  background: var(--nk-primary-soft);
}

:global(.wb-filter-rule-chip:active) {
  transform: scale(var(--nk-press));
}

:global(.wb-filter-rule-chip__token) {
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: 0;
  color: var(--nk-primary-ink);
}

:global(.wb-filter-rule-chip__label) {
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-2);
}

@media (prefers-reduced-motion: reduce) {
  .wb-filter-bar__rules-trigger,
  .wb-filter-bar__rules-arrow,
  .wb-filter-bar__input :deep(.el-input__wrapper),
  :global(.wb-filter-rules-dropdown),
  :global(.wb-filter-rules-group),
  :global(.wb-filter-rule-chip) {
    transition: none;
    animation: none;
  }

  .wb-filter-bar__rules-trigger:hover,
  .wb-filter-bar__rules-trigger:active,
  .wb-filter-bar__rules-trigger--active,
  :global(.wb-filter-rules-dropdown),
  :global(.wb-filter-rule-chip:hover),
  :global(.wb-filter-rule-chip:active) {
    transform: none;
  }
}
</style>
