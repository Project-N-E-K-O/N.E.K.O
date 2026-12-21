<template>
  <!-- Slides in from the right. Element Plus's drawer carries the layer, the focus and Esc, and
       names the dialog with `title` (its own header is off); the head (title, one line under it,
       the close button) is the console's own. -->
  <el-drawer
    :model-value="modelValue"
    :title="title"
    :size="size"
    :with-header="false"
    :append-to-body="true"
    :destroy-on-close="destroyOnClose"
    :close-on-click-modal="closeOnClickModal"
    :close-on-press-escape="closeOnPressEscape"
    :before-close="beforeClose"
    class="console-drawer"
    :class="drawerClass"
    :data-testid="testid"
    @update:model-value="emit('update:modelValue', $event)"
    @closed="emit('closed')"
    @opened="emit('opened')"
  >
    <div class="console-drawer__frame">
      <header class="console-drawer__head">
        <div class="console-drawer__heading">
          <h2 class="console-drawer__title">{{ title }}</h2>
          <div v-if="$slots.sub" class="console-drawer__sub"><slot name="sub" /></div>
        </div>
        <div v-if="$slots.actions" class="console-drawer__actions"><slot name="actions" /></div>
        <button type="button" class="console-drawer__x nk-winbtn" :aria-label="closeLabel" :title="closeLabel" data-drawer-close @click="emit('update:modelValue', false)">
          <NekoIcon :icon="iconX" class="console-drawer__x-icon" />
        </button>
      </header>
      <div v-if="$slots.tabs" class="console-drawer__tabs"><slot name="tabs" /></div>
      <div ref="body" class="console-drawer__body">
        <slot />
      </div>
      <footer v-if="$slots.footer" class="console-drawer__foot"><slot name="footer" /></footer>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'

withDefaults(defineProps<{
  modelValue: boolean
  title: string
  closeLabel: string
  size?: string
  destroyOnClose?: boolean
  closeOnClickModal?: boolean
  closeOnPressEscape?: boolean
  /** Asked before a click outside or Esc closes it (the close button always closes). */
  beforeClose?: (done: () => void) => void
  drawerClass?: string
  testid?: string
}>(), {
  size: 'min(520px, calc(100vw - 48px))',
  destroyOnClose: false,
  closeOnClickModal: true,
  closeOnPressEscape: true,
  beforeClose: undefined,
  drawerClass: '',
  testid: undefined,
})

const emit = defineEmits<{ 'update:modelValue': [open: boolean]; closed: []; opened: [] }>()
const body = ref<HTMLElement | null>(null)

/** The drawer's scroller: a section switch sends it back to the top. */
defineExpose({ body })
</script>

<style>
/* The drawer itself is teleported out of the component; its surface is the skin's (el-skins/drawer.css). */
.el-drawer.console-drawer .el-drawer__body { padding: 0; display: flex; flex-direction: column; min-height: 0; overflow: hidden; }
.console-drawer__frame { display: flex; flex-direction: column; flex: 1; min-height: 0; }
.console-drawer__head { display: flex; align-items: flex-start; gap: var(--nk-s-3); padding: var(--nk-s-6) var(--nk-s-5) var(--nk-s-3) var(--nk-s-8); }
.console-drawer__heading { flex: 1; min-width: 0; }
.console-drawer__title { margin: 0; color: var(--nk-ink); font: var(--nk-type-page-title); letter-spacing: var(--nk-type-page-title-track); overflow-wrap: anywhere; }
.console-drawer__sub { margin-top: 8px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.console-drawer__actions { display: flex; align-items: center; gap: var(--nk-s-2); padding-top: 2px; }
.console-drawer__x { flex: none; }
.console-drawer__x-icon { width: 18px; height: 18px; }
.console-drawer__tabs { flex: none; padding: 0 var(--nk-s-8); }
.console-drawer__body { position: relative; flex: 1; min-height: 0; overflow: hidden auto; padding: var(--nk-s-5) var(--nk-s-8) var(--nk-s-8); }
.console-drawer__foot {
  flex: none; display: flex; align-items: center; justify-content: flex-end; gap: var(--nk-s-3);
  padding: var(--nk-s-4) var(--nk-s-8) var(--nk-s-6); box-shadow: 0 -1px 0 var(--nk-line);
}
@media (max-width: 560px) {
  .console-drawer__head { padding-inline: var(--nk-s-5) var(--nk-s-4); }
  .console-drawer__tabs, .console-drawer__body, .console-drawer__foot { padding-inline: var(--nk-s-5); }
}
</style>
