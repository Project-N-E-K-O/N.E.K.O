<template>
  <!-- A round "more" button and the list of what can be done. The list is Element Plus's dropdown
       (layer, focus and keys come with it); `open()` shows the same list from elsewhere, e.g. a right click. -->
  <el-dropdown
    ref="dropdown"
    trigger="click"
    :placement="placement"
    :persistent="false"
    :max-height="maxHeight"
    popper-class="action-menu__popper"
    @command="onCommand"
    @visible-change="onVisibleChange"
  >
    <button
      ref="button"
      type="button"
      class="action-menu__trigger nk-winbtn"
      :class="{ 'action-menu__trigger--sm': size === 'sm' }"
      :aria-label="label"
      :title="label"
      :data-testid="testid"
      :data-yui-guide-id="triggerGuideId"
      @click.stop
    >
      <NekoIcon :icon="iconMore" class="action-menu__more" />
    </button>
    <template #dropdown>
      <el-dropdown-menu class="action-menu" :data-yui-guide-id="menuGuideId">
        <el-dropdown-item
          v-for="item in items"
          :key="item.command ?? item.id"
          :command="item.command ?? item.id"
          :disabled="item.disabled"
          :divided="item.divided"
          :class="{ 'action-menu__item--danger': item.danger }"
          :data-action="item.id"
          :data-checked="item.checked === undefined ? undefined : String(item.checked)"
        >
          <span class="action-menu__row">
            <NekoIcon v-if="item.icon" class="action-menu__icon" :icon="item.icon" />
            <span class="action-menu__label">{{ item.label }}</span>
            <span v-if="item.note" class="action-menu__note">{{ item.note }}</span>
            <!-- A choice that is on or off: a tick when it is on (its place is kept while it is off). -->
            <span
              v-if="item.checked !== undefined"
              class="action-menu__check"
              :class="{ 'is-on': item.checked }"
              v-bind="checkWords(item) ? { role: 'img', 'aria-label': checkWords(item) } : { 'aria-hidden': 'true' }"
            >
              <NekoIcon :icon="iconCheck" class="action-menu__tick" />
            </span>
          </span>
        </el-dropdown-item>
      </el-dropdown-menu>
    </template>
  </el-dropdown>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { iconCheck, iconMore, type NekoIconDef } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'

export interface ActionMenuItem {
  /** Marks the item in the page (`data-action`). */
  id: string
  /** What `select` reports, when it must differ from `id` (items from two sources whose ids could meet). */
  command?: string
  label: string
  /** An icon from the registry (`import { iconX } from 'virtual:neko-icons'`). */
  icon?: NekoIconDef
  /** A few words on the right: the current value, or where the item leads. */
  note?: string
  /** Danger color; put these last. */
  danger?: boolean
  disabled?: boolean
  /** A line above the item. */
  divided?: boolean
  /** The item is a choice that is on or off, and what a screen reader says for each. */
  checked?: boolean
  checkedLabel?: string
  uncheckedLabel?: string
}

withDefaults(defineProps<{
  items: readonly ActionMenuItem[]
  label: string
  size?: 'sm' | 'md'
  placement?: 'bottom-end' | 'bottom-start'
  testid?: string
  /** Marks for the tutorial: the button, and the list once open. */
  triggerGuideId?: string
  menuGuideId?: string
}>(), { size: 'md', placement: 'bottom-end', testid: undefined, triggerGuideId: undefined, menuGuideId: undefined })

/** How the tick is read out. */
const checkWords = (item: ActionMenuItem) => (item.checked ? item.checkedLabel : item.uncheckedLabel)
const emit = defineEmits<{ select: [id: string]; 'visible-change': [open: boolean] }>()
const dropdown = ref<{ handleOpen: () => void; handleClose: () => void } | null>(null)
const button = ref<HTMLButtonElement | null>(null)

/**
 * The list never grows past the roomier side of the button; a longer one scrolls inside. Element Plus
 * puts no limit on it, and a list that runs out of a low window leaves its last items out of reach.
 * Measured as it opens: the gap to the button and to the edge of the window come off.
 */
const LIST_MARGIN = 24
const LIST_MIN = 120
const maxHeight = ref<number | undefined>()
function onVisibleChange(open: boolean) {
  if (open && button.value) {
    const { top, bottom } = button.value.getBoundingClientRect()
    maxHeight.value = Math.max(LIST_MIN, Math.floor(Math.max(top, window.innerHeight - bottom)) - LIST_MARGIN)
  }
  emit('visible-change', open)
}

function onCommand(command: string | number | object) {
  emit('select', String(command))
}

defineExpose({
  open: () => dropdown.value?.handleOpen(),
  close: () => dropdown.value?.handleClose(),
})
</script>

<style scoped>
.action-menu__trigger { flex: none; color: var(--nk-ink-2); }
.action-menu__more { width: 18px; height: 18px; }
.action-menu__trigger--sm { width: 28px; height: 28px; }
.action-menu__trigger--sm .action-menu__more { width: 16px; height: 16px; }
.action-menu__row { display: flex; align-items: center; gap: 12px; width: 100%; min-width: 0; }
.action-menu__icon { width: 18px; height: 18px; color: var(--nk-ink-2); }
.action-menu__label { min-width: 0; flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.action-menu__check { display: flex; flex: none; margin-inline-start: auto; padding-inline-start: var(--nk-s-4); color: transparent; }
/* 16px in a 40px row: whole pixels (it was 17px and sat on a half pixel). */
.action-menu__tick { width: 16px; height: 16px; }
.action-menu__check.is-on { color: var(--nk-primary-ink); }
.action-menu__note + .action-menu__check { margin-inline-start: 0; padding-inline-start: 0; }
.action-menu__note { margin-inline-start: auto; padding-inline-start: var(--nk-s-4); color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>

<style>
/* The list lives in a layer outside the component. */
.action-menu__popper .action-menu { min-width: 220px; padding: 6px; }
.action-menu__popper .action-menu .el-dropdown-menu__item {
  height: 40px; padding: 0 12px;
  font: var(--nk-type-hint); font-size: var(--nk-fs-md); letter-spacing: var(--nk-type-hint-track);
}
/* Only items that can be used get the full ink: a disabled one keeps Element Plus's disabled color. */
.action-menu__popper .action-menu .el-dropdown-menu__item:not(.is-disabled) { color: var(--nk-ink); }
.action-menu__popper .action-menu .el-dropdown-menu__item.is-disabled .action-menu__icon { color: inherit; }
.action-menu__popper .action-menu .el-dropdown-menu__item--divided { margin-top: 5px; }
.action-menu__popper .action-menu .el-dropdown-menu__item--divided::before { margin: 0 8px; background: var(--nk-line); }
.action-menu__popper .action-menu .action-menu__item--danger:not(.is-disabled),
.action-menu__popper .action-menu .action-menu__item--danger:not(.is-disabled) .action-menu__icon { color: var(--nk-danger); }
.action-menu__popper .action-menu .action-menu__item--danger:not(.is-disabled):hover { background: var(--nk-danger-soft); color: var(--nk-danger); }
</style>
