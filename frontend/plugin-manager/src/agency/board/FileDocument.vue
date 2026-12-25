<template>
  <div class="fdoc">
    <template v-for="(block, at) in blocks" :key="at">
      <div v-if="block.type === 'table'" class="fdoc__table"><FileTable :rows="block.rows" /></div>
      <!-- Under the name of the file, which is the second heading of the page. -->
      <component :is="block.type === 'heading' ? `h${Math.min(6, block.level + 2)}` : 'p'" v-else :class="[`fdoc__${block.type}`, block.type === 'heading' && `is-${Math.min(3, block.level)}`]" :style="block.type === 'item' ? { '--in': block.level } : undefined">
        <span v-if="block.marker" class="fdoc__marker">{{ block.marker }}</span><span><component :is="run.bold ? 'strong' : 'span'" v-for="(run, place) in block.runs" :key="place"><em v-if="run.italic">{{ run.text }}</em><template v-else>{{ run.text }}</template></component></span>
      </component>
    </template>
  </div>
</template>

<script setup lang="ts">
import type { HandedBlock } from '@/api/console'
import FileTable from './FileTable.vue'

/** The text of a document: how it is put together, not how its pages are laid out. */
defineProps<{ blocks: readonly HandedBlock[] }>()
</script>

<style scoped>
.fdoc { color: var(--nk-ink); font-size: var(--nk-fs-md); line-height: 1.8; letter-spacing: var(--nk-track); overflow-wrap: anywhere; }
.fdoc > * { margin: 0; }
.fdoc > * + * { margin-top: 10px; }
.fdoc span, .fdoc strong, .fdoc em { white-space: pre-wrap; }
.fdoc strong { font-weight: 600; }
.fdoc__heading { font: 600 var(--nk-fs-md)/1.6 var(--nk-font); letter-spacing: var(--nk-type-row-track); }
.fdoc__heading.is-1 { font-size: var(--nk-fs-lg); }
.fdoc__heading.is-3 { font-size: var(--nk-fs-sm); }
.fdoc > * + .fdoc__heading { margin-top: 22px; }
.fdoc__marker { margin-inline-end: .5em; }
.fdoc__item { display: grid; grid-template-columns: auto minmax(0, 1fr); padding-inline-start: calc(var(--in) * 1.4em); }
.fdoc__item + .fdoc__item { margin-top: 4px; }
.fdoc__item .fdoc__marker { min-width: 1em; color: var(--nk-ink-3); font-variant-numeric: tabular-nums; }
.fdoc__table { overflow-x: auto; }
</style>
