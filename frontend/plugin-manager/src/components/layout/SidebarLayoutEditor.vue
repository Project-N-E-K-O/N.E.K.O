<template>
  <div class="nav-editor-shell">
    <div id="sidebar-navigation" class="nav-editor">
      <!-- Visible top-level module cards: only top-level modules can be reordered; children stay nested in-place. -->
      <div
        v-for="group in visibleGroups"
        :key="group.id"
        class="nav-edit-group"
        :class="{
          'nav-edit-group--dragging': draggingGroupId === group.id,
          'nav-edit-group--drop-target': dragOverGroupId === group.id && draggingGroupId !== group.id,
        }"
        :data-group-id="group.id"
        draggable="true"
        tabindex="0"
        :aria-label="itemFor(group.id)?.label"
        @dragstart="handleDragStart($event, group.id)"
        @dragover.prevent="handleDragOver(group.id)"
        @drop.prevent="handleDrop(group.id)"
        @dragend="handleDragEnd"
        @keydown.up.self.prevent="$emit('move-group-by', group.id, -1)"
        @keydown.down.self.prevent="$emit('move-group-by', group.id, 1)"
      >
        <div class="nav-edit-row">
          <span class="nav-edit-row__grip" aria-hidden="true">
            <svg viewBox="0 0 10 14" width="9" height="13" fill="currentColor">
              <circle cx="2.5" cy="3" r="1.1" /><circle cx="7.5" cy="3" r="1.1" />
              <circle cx="2.5" cy="7" r="1.1" /><circle cx="7.5" cy="7" r="1.1" />
              <circle cx="2.5" cy="11" r="1.1" /><circle cx="7.5" cy="11" r="1.1" />
            </svg>
          </span>
          <el-icon v-if="itemFor(group.id)" class="nav-edit-row__icon">
            <component :is="itemFor(group.id)!.icon" />
          </el-icon>
          <span class="nav-edit-row__label">{{ itemFor(group.id)?.label }}</span>
          <button
            type="button"
            class="nav-edit-btn nav-edit-btn--hide"
            :disabled="visibleGroups.length <= 1"
            :aria-label="t('nav.customizeHideItem', { name: itemFor(group.id)?.label ?? '' })"
            :title="visibleGroups.length <= 1 ? t('nav.customizeMinOneHint') : t('nav.customizeHideItem', { name: itemFor(group.id)?.label ?? '' })"
            @click.stop="$emit('hide-group', group.id)"
          >
            <svg viewBox="0 0 12 12" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
              <path d="M2.5 6h7" />
            </svg>
          </button>
        </div>

        <!-- Sub-items stay bound to their parent in canonical order; hidden children stay in-place for 1-click restore. -->
        <div v-if="group.children.length > 0" class="nav-edit-children">
          <div
            v-for="child in group.children"
            :key="child.path"
            class="nav-edit-child"
            :class="{ 'nav-edit-child--hidden': child.hidden }"
            :data-child-path="child.path"
          >
            <el-icon v-if="itemFor(child.path)" class="nav-edit-child__icon">
              <component :is="itemFor(child.path)!.icon" />
            </el-icon>
            <span class="nav-edit-child__label">{{ itemFor(child.path)?.label }}</span>
            <button
              type="button"
              class="nav-edit-btn"
              :class="child.hidden ? 'nav-edit-btn--add' : 'nav-edit-btn--hide'"
              :aria-label="t(child.hidden ? 'nav.customizeShowItem' : 'nav.customizeHideItem', { name: itemFor(child.path)?.label ?? '' })"
              :title="t(child.hidden ? 'nav.customizeShowItem' : 'nav.customizeHideItem', { name: itemFor(child.path)?.label ?? '' })"
              @click.stop="$emit('toggle-child', child.path)"
            >
              <svg
                v-if="child.hidden"
                viewBox="0 0 12 12"
                width="11"
                height="11"
                fill="none"
                stroke="currentColor"
                stroke-width="1.8"
                stroke-linecap="round"
                aria-hidden="true"
              >
                <path d="M6 2.5v7M2.5 6h7" />
              </svg>
              <svg
                v-else
                viewBox="0 0 12 12"
                width="11"
                height="11"
                fill="none"
                stroke="currentColor"
                stroke-width="1.8"
                stroke-linecap="round"
                aria-hidden="true"
              >
                <path d="M2.5 6h7" />
              </svg>
            </button>
          </div>
        </div>
      </div>

      <!-- Hidden top-level modules tray -->
      <template v-if="hiddenGroupList.length > 0">
        <div class="nav-editor__divider" />
        <div class="nav-edit-section-label">{{ t('nav.customizeHiddenGroup') }}</div>
        <button
          v-for="group in hiddenGroupList"
          :key="group.id"
          type="button"
          class="nav-hidden-row"
          :data-hidden-group-id="group.id"
          :aria-label="t('nav.customizeShowItem', { name: itemFor(group.id)?.label ?? '' })"
          :title="t('nav.customizeShowItem', { name: itemFor(group.id)?.label ?? '' })"
          @click="$emit('show-group', group.id)"
        >
          <el-icon v-if="itemFor(group.id)" class="nav-edit-row__icon">
            <component :is="itemFor(group.id)!.icon" />
          </el-icon>
          <span class="nav-edit-row__label">{{ itemFor(group.id)?.label }}</span>
          <span v-if="group.children.length > 0" class="nav-hidden-row__subcount" aria-hidden="true">
            +{{ group.children.length }}
          </span>
          <span class="nav-edit-btn nav-edit-btn--add" aria-hidden="true">
            <svg viewBox="0 0 12 12" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">
              <path d="M6 2.5v7M2.5 6h7" />
            </svg>
          </span>
        </button>
      </template>
    </div>

    <div class="nav-editor-footer">
      <button
        type="button"
        class="nav-editor-footer__reset"
        :disabled="isDefault"
        data-testid="sidebar-customize-reset"
        @click="$emit('reset')"
      >
        {{ t('nav.customizeReset') }}
      </button>
      <button
        type="button"
        class="nav-editor-footer__done"
        data-testid="sidebar-customize-done"
        @click="$emit('done')"
      >
        {{ t('nav.customizeDone') }}
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, type Component } from 'vue'
import { useI18n } from 'vue-i18n'
import type { SidebarLayoutGroupView } from '@/composables/useSidebarLayout'

export interface SidebarNavItemDescriptor {
  path: string
  icon: Component
  label: string
}

const props = defineProps<{
  visibleGroups: readonly SidebarLayoutGroupView[]
  hiddenGroupList: readonly SidebarLayoutGroupView[]
  itemMap: ReadonlyMap<string, SidebarNavItemDescriptor>
  isDefault: boolean
}>()

const emit = defineEmits<{
  'move-group': [fromId: string, toId: string]
  'move-group-by': [groupId: string, delta: -1 | 1]
  'hide-group': [groupId: string]
  'show-group': [groupId: string]
  'toggle-child': [childPath: string]
  reset: []
  done: []
}>()

const { t } = useI18n()
const draggingGroupId = ref<string | null>(null)
const dragOverGroupId = ref<string | null>(null)

function itemFor(path: string): SidebarNavItemDescriptor | undefined {
  return props.itemMap.get(path)
}

function handleDragStart(event: DragEvent, groupId: string) {
  draggingGroupId.value = groupId
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', groupId)
  }
}

function handleDragOver(groupId: string) {
  if (draggingGroupId.value && draggingGroupId.value !== groupId) {
    dragOverGroupId.value = groupId
  }
}

function handleDrop(targetGroupId: string) {
  if (draggingGroupId.value && draggingGroupId.value !== targetGroupId) {
    emit('move-group', draggingGroupId.value, targetGroupId)
  }
  draggingGroupId.value = null
  dragOverGroupId.value = null
}

function handleDragEnd() {
  draggingGroupId.value = null
  dragOverGroupId.value = null
}
</script>

<style scoped>
.nav-editor-shell {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}

.nav-editor {
  display: flex;
  flex-direction: column;
  gap: 5px;
  flex: 1;
  min-height: 0;
  overflow: hidden auto;
  padding: 6px 14px 12px 12px;
}

.nav-edit-group {
  display: flex;
  flex-direction: column;
  border: 1px solid color-mix(in srgb, var(--nk-line-strong) 48%, transparent);
  border-radius: var(--nk-r-ctl);
  background: color-mix(in srgb, var(--nk-surface-solid) 46%, transparent);
  cursor: grab;
  transition:
    background-color var(--nk-t-fast),
    border-color var(--nk-t-fast),
    opacity var(--nk-t-fast),
    box-shadow var(--nk-t-fast);
}
.nav-edit-group:active { cursor: grabbing; }
.nav-edit-group:hover {
  background: color-mix(in srgb, var(--nk-surface-solid) 72%, transparent);
  border-color: var(--nk-primary);
}
.nav-edit-group:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: 1px;
}
.nav-edit-group--dragging { opacity: .45; }
.nav-edit-group--drop-target {
  border-color: var(--nk-primary);
  box-shadow: 0 -2px 0 0 var(--nk-primary);
}

.nav-edit-row {
  display: flex;
  align-items: center;
  gap: 7px;
  min-height: 34px;
  padding: 0 7px 0 7px;
  color: var(--nk-ink-sky);
  font: var(--nk-fw-text) var(--nk-fs-sm) / 1 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .06em);
}
.nav-edit-row__grip {
  display: flex;
  align-items: center;
  color: var(--nk-ink-sky-2);
  opacity: .55;
  flex-shrink: 0;
}
.nav-edit-row__icon {
  font-size: 16px;
  flex-shrink: 0;
  width: 18px;
  height: 18px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--nk-icon);
}
.nav-edit-row__label {
  min-width: 0;
  flex: 1;
  line-height: 1.35;
  white-space: nowrap;
  overflow-x: clip;
  overflow-y: visible;
  text-overflow: ellipsis;
  text-box: trim-both cap alphabetic;
}

.nav-edit-children {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0 7px 6px 19px;
  padding-left: 9px;
  border-left: 1.5px solid color-mix(in srgb, var(--nk-line-strong) 72%, transparent);
  cursor: default;
}

.nav-edit-child {
  display: flex;
  align-items: center;
  gap: 7px;
  min-height: 28px;
  padding: 0 0 0 4px;
  border-radius: var(--nk-r-row);
  color: var(--nk-ink-sky-2);
  font: var(--nk-fw-text) var(--nk-fs-xs) / 1 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .05em);
  transition: opacity var(--nk-t-fast), color var(--nk-t-fast);
}
.nav-edit-child--hidden { opacity: .56; }
.nav-edit-child__icon {
  font-size: 14px;
  flex-shrink: 0;
  width: 16px;
  height: 16px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--nk-icon);
}
.nav-edit-child__label {
  min-width: 0;
  flex: 1;
  line-height: 1.3;
  white-space: nowrap;
  overflow-x: clip;
  overflow-y: visible;
  text-overflow: ellipsis;
  text-box: trim-both cap alphabetic;
}
.nav-edit-child--hidden .nav-edit-child__label {
  text-decoration: line-through;
  text-decoration-color: color-mix(in srgb, var(--nk-ink-sky-2) 55%, transparent);
}

.nav-edit-btn {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--nk-ink-sky-2);
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color var(--nk-t-fast), color var(--nk-t-fast), transform var(--nk-t-fast);
}
.nav-edit-btn:disabled { opacity: .3; pointer-events: none; }
.nav-edit-btn--hide { color: var(--nk-danger); background: var(--nk-danger-soft); }
.nav-edit-btn--hide:hover { background: var(--nk-danger-hover-bg); color: var(--nk-danger-hover-ink, var(--nk-danger)); }
.nav-edit-btn--add { color: var(--nk-primary-ink-base); background: var(--nk-primary-soft); }
.nav-edit-btn--add:hover { background: var(--nk-tonal-hover-bg); color: var(--nk-tonal-hover-ink, var(--nk-primary-ink-base)); }
.nav-edit-btn:active { transform: scale(var(--nk-press-sm)); }

.nav-editor__divider {
  flex: none;
  height: 1px;
  margin: 6px 6px 4px;
  background: var(--nk-line-strong);
  opacity: .7;
}
.nav-edit-section-label {
  padding: 2px 6px 2px;
  font: var(--nk-type-group);
  letter-spacing: var(--nk-type-group-track);
  color: var(--nk-ink-sky-2);
}

.nav-hidden-row {
  display: flex;
  align-items: center;
  gap: 7px;
  flex: none;
  width: 100%;
  min-height: 34px;
  padding: 0 7px 0 10px;
  border: 1px dashed color-mix(in srgb, var(--nk-line-strong) 62%, transparent);
  border-radius: var(--nk-r-ctl);
  background: transparent;
  color: var(--nk-ink-sky-2);
  font: var(--nk-fw-text) var(--nk-fs-sm) / 1 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .06em);
  cursor: pointer;
  text-align: left;
  opacity: .84;
  transition: background-color var(--nk-t-fast), border-color var(--nk-t-fast), color var(--nk-t-fast), opacity var(--nk-t-fast);
}
.nav-hidden-row:hover {
  background: var(--nk-primary-soft);
  border-color: var(--nk-primary);
  color: var(--nk-ink);
  opacity: 1;
}
.nav-hidden-row__subcount {
  font-family: var(--nk-font-num);
  font-variant-numeric: tabular-nums;
  font-size: var(--nk-fs-xs);
  color: var(--nk-ink-sky-2);
  letter-spacing: 0;
  flex-shrink: 0;
}

.nav-editor-footer {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 8px 14px 12px 12px;
  border-top: 1px solid color-mix(in srgb, var(--nk-line-strong) 65%, transparent);
}
.nav-editor-footer__reset,
.nav-editor-footer__done {
  flex: 1;
  height: 32px;
  padding: 0 10px;
  border-radius: var(--nk-r-pill);
  border: var(--nk-stroke) solid transparent;
  font: 500 var(--nk-fs-xs) / 1 var(--nk-font);
  letter-spacing: calc(var(--nk-ls, 1) * .08em);
  cursor: pointer;
  white-space: nowrap;
  transition: background-color var(--nk-t-base), color var(--nk-t-base), filter var(--nk-t-base), transform var(--nk-t-fast);
}
.nav-editor-footer__reset { background: transparent; color: var(--nk-ink-sky-2); }
.nav-editor-footer__reset:hover:not(:disabled) { background: var(--nk-primary-soft); color: var(--nk-ink); }
.nav-editor-footer__reset:disabled { opacity: .4; pointer-events: none; }
.nav-editor-footer__done { background: var(--nk-primary-soft); color: var(--nk-tonal-ink, var(--nk-ink-sky)); }
.nav-editor-footer__done:hover { background: var(--nk-tonal-hover-bg); color: var(--nk-tonal-hover-ink, var(--nk-ink-sky)); }
.nav-editor-footer__reset:active,
.nav-editor-footer__done:active { transform: scale(var(--nk-press-sm)); }

@media (prefers-reduced-motion: reduce) {
  .nav-edit-group,
  .nav-edit-child,
  .nav-edit-btn,
  .nav-hidden-row,
  .nav-editor-footer__reset,
  .nav-editor-footer__done {
    transition: none;
  }
}
</style>
