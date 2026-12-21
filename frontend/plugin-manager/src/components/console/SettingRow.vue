<template>
  <!-- One setting: its name, a line on it, and its control on the right (under the words where the card
       is too narrow for both). Rows one after another are divided by a thin line; `compact` ones, inside a
       fold, sit closer together without it. -->
  <div class="setting-row" :class="{ 'setting-row--compact': compact }">
    <span v-if="$slots.lead" class="setting-row__lead"><slot name="lead" /></span>
    <div class="setting-row__main">
      <div class="setting-row__name">
        <slot name="name">{{ name }}</slot>
        <button
          v-if="more"
          type="button"
          class="setting-row__more"
          :aria-expanded="open"
          :aria-controls="moreId"
          @click="open = !open"
        >{{ moreLabel }}</button>
      </div>
      <div v-if="hint || $slots.hint" class="setting-row__hint"><slot name="hint">{{ hint }}</slot></div>
      <p v-if="more" :id="moreId" class="setting-row__long" :hidden="!open">{{ more }}</p>
      <slot name="below" />
    </div>
    <div v-if="$slots.default" class="setting-row__ctl"><slot /></div>
  </div>
</template>

<script setup lang="ts">
import { ref, useId } from 'vue'

withDefaults(defineProps<{
  name?: string
  hint?: string
  /** What takes more than a line to say: shown when asked for. */
  more?: string
  /** The word that asks for it. */
  moreLabel?: string
  compact?: boolean
}>(), { name: '', hint: '', more: '', moreLabel: '', compact: false })

const open = ref(false)
const moreId = useId()
</script>

<style scoped>
.setting-row { display: flex; align-items: center; flex-wrap: wrap; gap: var(--nk-s-2) var(--nk-s-6); padding: 16px 0; }
.setting-row + .setting-row { border-top: 1px solid var(--nk-line); }
.setting-row__lead { flex: none; display: flex; align-items: center; margin-inline-end: calc(var(--nk-s-4) - var(--nk-s-6)); }
.setting-row__main { flex: 1 1 220px; min-width: 0; }
.setting-row__name { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 10px; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.setting-row__hint { margin-top: 4px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.setting-row__long { margin: 6px 0 0; padding-inline-start: var(--nk-s-3); box-shadow: inset 1.5px 0 0 var(--nk-line); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.setting-row__long[hidden] { display: none; }
.setting-row__more {
  padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink);
  font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); border-radius: var(--nk-r-mark);
}
.setting-row__more:hover { text-decoration: underline; text-underline-offset: 3px; }
.setting-row__more:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 2px; }
.setting-row__ctl { flex: none; display: flex; align-items: center; flex-wrap: wrap; justify-content: flex-end; gap: var(--nk-s-2); max-width: 100%; margin-inline-start: auto; }

.setting-row--compact { padding: 9px 0; }
.setting-row--compact + .setting-row--compact { border-top: 0; }
.setting-row--compact .setting-row__name { font-weight: 400; }
</style>
