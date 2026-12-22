<template>
  <!-- A few words with a small arrow, and the list behind it: no pill, it is not what the eye should land on. -->
  <el-dropdown trigger="click" :placement="placement" :persistent="false" popper-class="agency-menu__popper" @command="(id: string) => emit('pick', id)">
    <button type="button" class="pick" :aria-label="`${label}: ${word}`" :data-testid="testid">
      <span>{{ word }}</span><NekoIcon :icon="iconChevDown" class="pick__caret" />
    </button>
    <template #dropdown>
      <el-dropdown-menu class="agency-menu">
        <el-dropdown-item v-for="item in items" :key="item.id" :command="item.id" :data-pick="item.id">
          <span class="pick__row"><span class="pick__name">{{ item.name }}</span><span v-if="item.about" class="pick__about">{{ item.about }}</span></span>
          <NekoIcon :icon="iconCheck" class="pick__on" :class="{ 'is-on': item.id === picked }" />
        </el-dropdown-item>
      </el-dropdown-menu>
    </template>
  </el-dropdown>
</template>

<script setup lang="ts">
import { iconCheck, iconChevDown } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'

withDefaults(defineProps<{
  word: string
  label: string
  picked: string
  items: readonly { id: string; name: string; about?: string }[]
  placement?: 'top-start' | 'bottom-start'
  testid?: string
}>(), { placement: 'top-start', testid: undefined })
const emit = defineEmits<{ pick: [id: string] }>()
</script>

<style scoped>
.pick {
  display: inline-flex; align-items: center; gap: 6px; height: 32px; padding: 0 10px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer;
  color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .08em); transition: background var(--nk-t-fast) var(--nk-ease), color var(--nk-t-fast) var(--nk-ease);
}
.pick:hover { background: var(--nk-primary-soft); color: var(--nk-hover-ink); }
.pick__caret { width: 11px; height: 11px; stroke-width: 2.2; opacity: .75; }
.pick__row { display: grid; row-gap: 1px; padding-block: 5px; line-height: 1.45; }
.pick__name { font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.pick__about { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.pick__on { width: 16px; height: 16px; margin-inline-start: 18px; opacity: 0; color: var(--nk-primary-ink); }
.pick__on.is-on { opacity: 1; }
</style>

<style>
/* The list lives in a layer outside the component. */
.agency-menu__popper .agency-menu { min-width: 200px; padding: 6px; }
.agency-menu__popper .agency-menu .el-dropdown-menu__item { height: auto; min-height: 40px; padding: 0 12px; color: var(--nk-ink); }
</style>
