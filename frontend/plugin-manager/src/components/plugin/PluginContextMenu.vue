<template>
  <Teleport to="body">
    <Transition name="context-menu-fade" appear>
      <div
        v-if="visible"
        class="context-menu-overlay"
        @click="$emit('close')"
        @contextmenu.prevent="$emit('close')"
      >
        <Transition name="context-menu-pop" appear>
          <div
            v-if="visible"
            ref="menuRef"
            class="context-menu"
            role="menu"
            tabindex="-1"
            data-yui-guide-id="plugin-list-context-menu"
            :style="menuStyle"
            @click.stop
            @contextmenu.prevent
          >
            <div
              v-for="section in groupedActions"
              :key="section.key"
              class="context-menu__section"
              :class="`context-menu__section--${section.tone}`"
            >
              <div class="context-menu__section-label">
                <span class="context-menu__section-dot" />
                {{ section.label }}
              </div>
              <button
                v-for="item in section.items"
                :key="item.action.id"
                type="button"
                class="context-menu__item"
                :class="{
                  'context-menu__item--danger': item.action.danger,
                  'context-menu__item--disabled': item.action.disabled,
                  'context-menu__item--active': focusedActionIndex === item.index,
                }"
                role="menuitem"
                :data-action-index="item.index"
                :tabindex="focusedActionIndex === item.index ? 0 : -1"
                :disabled="item.action.disabled"
                @mouseenter="focusAction(item.index)"
                @click="handleSelect(item.action)"
              >
                <span class="context-menu__icon" :class="`context-menu__icon--${item.action.sectionTone}`">
                  <el-icon><component :is="resolveActionIcon(item.action)" /></el-icon>
                </span>
                <span class="context-menu__content">
                  <span class="context-menu__label">{{ item.action.label }}</span>
                  <span v-if="item.action.danger" class="context-menu__hint">!</span>
                </span>
              </button>
            </div>
          </div>
        </Transition>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  Box,
  Delete,
  Document,
  FolderOpened,
  RefreshRight,
  Setting,
  SwitchButton,
  VideoPause,
  VideoPlay,
  View,
} from '@element-plus/icons-vue'
import type { ResolvedPluginListAction } from '@/composables/usePluginListContextActions'

const props = defineProps<{
  visible: boolean
  x: number
  y: number
  actions: ResolvedPluginListAction[]
}>()

const emit = defineEmits<{
  close: []
  select: [action: ResolvedPluginListAction]
}>()

const menuRef = ref<HTMLElement | null>(null)
const position = ref({ left: 0, top: 0 })
const focusedActionIndex = ref(-1)

const menuStyle = computed(() => ({
  left: `${position.value.left}px`,
  top: `${position.value.top}px`,
}))

const groupedActions = computed(() => {
  const grouped: Array<{
    key: string
    label: string
    tone: string
    items: Array<{
      action: ResolvedPluginListAction
      index: number
    }>
  }> = []

  props.actions.forEach((action, index) => {
    const lastGroup = grouped[grouped.length - 1]
    if (
      lastGroup &&
      lastGroup.key === action.sectionKey &&
      lastGroup.tone === action.sectionTone
    ) {
      lastGroup.items.push({ action, index })
      return
    }
    grouped.push({
      key: action.sectionKey,
      label: action.sectionLabel,
      tone: action.sectionTone,
      items: [{ action, index }],
    })
  })

  return grouped
})

const enabledActionIndexes = computed(() => {
  return props.actions
    .map((action, index) => action.disabled ? -1 : index)
    .filter((index) => index >= 0)
})

async function syncPosition() {
  if (!props.visible) {
    return
  }

  await nextTick()
  const menuRect = menuRef.value?.getBoundingClientRect()
  const padding = 12
  const menuWidth = menuRect?.width ?? 220
  const menuHeight = menuRect?.height ?? 0

  const maxLeft = Math.max(padding, window.innerWidth - menuWidth - padding)
  const maxTop = Math.max(padding, window.innerHeight - menuHeight - padding)

  position.value = {
    left: Math.min(Math.max(props.x, padding), maxLeft),
    top: Math.min(Math.max(props.y, padding), maxTop),
  }
}

function handleSelect(action: ResolvedPluginListAction) {
  if (action.disabled) {
    return
  }
  emit('select', action)
}

function resolveActionIcon(action: ResolvedPluginListAction) {
  switch (action.id) {
    case 'open_detail':
      return View
    case 'open_config':
      return Setting
    case 'open_logs':
      return Document
    case 'open_panel':
      return FolderOpened
    case 'open_guide':
      return Document
    case 'start':
      return VideoPlay
    case 'stop':
      return VideoPause
    case 'reload':
      return RefreshRight
    case 'build':
      return Box
    case 'delete':
      return Delete
    case 'open_ui':
      return FolderOpened
    default:
      return action.danger ? Delete : SwitchButton
  }
}

function focusAction(index: number) {
  const action = props.actions[index]
  if (!action || action.disabled) {
    return
  }
  focusedActionIndex.value = index
  syncFocusedElement()
}

function syncFocusedElement() {
  nextTick(() => {
    const items = menuRef.value?.querySelectorAll<HTMLElement>('[role="menuitem"]')
    items?.forEach((item) => {
      item.tabIndex = item.dataset.actionIndex === String(focusedActionIndex.value) ? 0 : -1
    })
    const target = focusedActionIndex.value < 0
      ? menuRef.value
      : menuRef.value?.querySelector<HTMLElement>(`[data-action-index="${focusedActionIndex.value}"]`)
    target?.focus()
  })
}

function focusFirstAction() {
  focusedActionIndex.value = enabledActionIndexes.value[0] ?? -1
  syncFocusedElement()
}

function moveFocus(delta: number) {
  const indexes = enabledActionIndexes.value
  if (indexes.length === 0) {
    focusedActionIndex.value = -1
    return
  }

  const currentPosition = indexes.indexOf(focusedActionIndex.value)
  const nextPosition = currentPosition < 0
    ? 0
    : (currentPosition + delta + indexes.length) % indexes.length
  focusedActionIndex.value = indexes[nextPosition] ?? -1
  syncFocusedElement()
}

function handleKeydown(event: KeyboardEvent) {
  if (!props.visible) {
    return
  }

  if (event.key === 'Escape') {
    event.preventDefault()
    emit('close')
    return
  }

  if (event.key === 'ArrowDown') {
    event.preventDefault()
    moveFocus(1)
    return
  }

  if (event.key === 'ArrowUp') {
    event.preventDefault()
    moveFocus(-1)
    return
  }

  if (event.key === 'Home') {
    event.preventDefault()
    focusFirstAction()
    return
  }

  if (event.key === 'End') {
    event.preventDefault()
    const indexes = enabledActionIndexes.value
    focusedActionIndex.value = indexes[indexes.length - 1] ?? -1
    syncFocusedElement()
    return
  }

  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    const action = props.actions[focusedActionIndex.value]
    if (action) {
      handleSelect(action)
    }
  }
}

function handleViewportChange() {
  if (props.visible) {
    emit('close')
  }
}

watch(
  () => [props.visible, props.x, props.y, props.actions.length],
  () => {
    syncPosition()
    if (props.visible) {
      nextTick(() => {
        focusFirstAction()
      })
    }
  },
)

onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
  window.addEventListener('resize', handleViewportChange)
  window.addEventListener('scroll', handleViewportChange, true)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  window.removeEventListener('resize', handleViewportChange)
  window.removeEventListener('scroll', handleViewportChange, true)
})
</script>

<style scoped>
.context-menu-overlay {
  position: fixed;
  inset: 0;
  z-index: var(--nk-z-dialog);
}

.context-menu {
  position: fixed;
  width: min(244px, calc(100vw - 24px));
  padding: var(--nk-s-2);
  border: var(--nk-stroke) solid var(--nk-line-strong);
  border-radius: var(--nk-r-card);
  background: var(--nk-surface-solid);
  background-image: none;
  box-shadow: var(--nk-shadow-2);
  backdrop-filter: none;
  color: var(--nk-ink);
  transform-origin: top left;
  outline: none;
}

.context-menu__section {
  padding: var(--nk-s-1) 3px;
}

.context-menu__section + .context-menu__section {
  margin-top: 5px;
  padding-top: 7px;
  border-top: 1px solid var(--nk-line);
}

.context-menu__section-dot {
  width: 6px;
  height: 6px;
  border-radius: var(--nk-r-pill);
  background: var(--nk-primary);
  opacity: 0.78;
}

.context-menu__section--mint .context-menu__section-dot {
  background: var(--nk-dot-ok);
}

.context-menu__section--sky .context-menu__section-dot {
  background: var(--nk-ink-3);
}

.context-menu__section-label {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 2px 7px 6px;
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: calc(var(--nk-ls, 1) * .08em);
  color: var(--nk-ink-2);
  text-transform: uppercase;
}

.context-menu__item {
  width: 100%;
  border: 1px solid transparent;
  border-radius: var(--nk-r-row);
  padding: 6px 7px;
  background: transparent;
  color: var(--nk-ink);
  text-align: left;
  cursor: pointer;
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr);
  align-items: center;
  gap: var(--nk-s-2);
  transition:
    background-color var(--nk-t-fast) var(--nk-ease),
    border-color var(--nk-t-fast) var(--nk-ease),
    color var(--nk-t-fast) var(--nk-ease),
    box-shadow var(--nk-t-fast) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease);
}

.context-menu__item + .context-menu__item {
  margin-top: var(--nk-s-1);
}

.context-menu__item:hover,
.context-menu__item:focus-visible,
.context-menu__item--active {
  border-color: transparent;
  background: var(--nk-primary-soft);
  box-shadow: var(--nk-hover-ring);
  outline: none;
}

.context-menu__item:active:not(:disabled) {
  transform: scale(var(--nk-press));
}

.context-menu__icon {
  width: 28px;
  height: 28px;
  border-radius: var(--nk-r-row);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--nk-primary-ink);
  background: var(--nk-primary-soft);
}

.context-menu__icon--mint {
  color: var(--nk-ok);
  background: var(--nk-ok-soft);
}

.context-menu__icon--sky {
  color: var(--nk-ink-2);
  background: var(--nk-surface-sunken);
}

.context-menu__content {
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--nk-s-2);
}

.context-menu__item--danger {
  color: var(--nk-danger);
}

.context-menu__item--danger .context-menu__icon {
  color: var(--nk-danger);
  background: var(--nk-danger-soft);
}

.context-menu__item--danger:hover,
.context-menu__item--danger:focus-visible,
.context-menu__item--danger.context-menu__item--active {
  border-color: transparent;
  background: var(--nk-danger-soft);
  box-shadow: none;
}

.context-menu__item--disabled,
.context-menu__item:disabled {
  opacity: 0.42;
  cursor: not-allowed;
}

.context-menu__item--disabled:hover,
.context-menu__item:disabled:hover {
  border-color: transparent;
  background: transparent;
  transform: none;
  box-shadow: none;
}

.context-menu__label {
  display: block;
  font: 500 var(--nk-fs-sm) / 1.35 var(--nk-font);
  letter-spacing: var(--nk-type-hint-track);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.context-menu__hint {
  min-width: 18px;
  height: 18px;
  border-radius: var(--nk-r-pill);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--nk-danger);
  background: var(--nk-danger-soft);
  font-family: var(--nk-font-num);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  letter-spacing: 0;
}

.context-menu-fade-enter-active,
.context-menu-fade-leave-active {
  transition: opacity var(--nk-t-fast) var(--nk-ease);
}

.context-menu-fade-enter-from,
.context-menu-fade-leave-to {
  opacity: 0;
}

.context-menu-pop-enter-active,
.context-menu-pop-leave-active {
  transition:
    opacity var(--nk-t-fast) var(--nk-ease),
    transform var(--nk-t-fast) var(--nk-ease);
}

.context-menu-pop-enter-from,
.context-menu-pop-leave-to {
  opacity: 0;
  transform: translateY(var(--nk-drop-shift, -8px));
}

@media (prefers-reduced-motion: reduce) {
  .context-menu__item,
  .context-menu-pop-enter-active,
  .context-menu-pop-leave-active,
  .context-menu-fade-enter-active,
  .context-menu-fade-leave-active {
    transition: none;
  }

  .context-menu-pop-enter-from,
  .context-menu-pop-leave-to,
  .context-menu__item:active:not(:disabled) {
    transform: none;
  }
}
</style>
