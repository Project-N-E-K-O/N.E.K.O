<template>
  <table class="ftable" :class="{ 'ftable--sheet': sheet }">
    <tbody>
      <tr v-for="(row, at) in rows" :key="at">
        <td v-for="(cell, place) in filled(row)" :key="place" :class="{ 'is-number': cell.number || numbers.has(place), 'is-bold': cell.bold }" :colspan="cell.span"><div>{{ cell.text }}</div></td>
      </tr>
    </tbody>
  </table>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { HandedCell } from '@/api/console'

/** A table of a file, as it is written there. `sheet`: one of a spreadsheet, whose lines go on to its right edge and whose cells keep to one line. */
const props = defineProps<{ rows: readonly (readonly HandedCell[])[]; sheet?: boolean }>()
const width = computed(() => (props.sheet ? Math.max(0, ...props.rows.map((row) => row.length)) : 0))
/** The columns of a sheet that are numbers but for what stands over them: that stands to the right as they do. */
const numbers = computed(() => {
  const found = new Set<number>()
  for (let place = 0; place < width.value; place += 1) {
    const cells = props.rows.map((row) => row[place]).filter((cell) => cell !== undefined && cell !== '')
    const counted = cells.filter((cell) => typeof cell === 'object' && cell.number).length
    if (counted && cells.length - counted <= 1) found.add(place)
  }
  return found
})
type Shown = Exclude<HandedCell, string>
function filled(row: readonly HandedCell[]): Shown[] {
  const cells = row.map((cell) => (typeof cell === 'string' ? { text: cell } : cell))
  return [...cells, ...Array.from({ length: Math.max(0, width.value - cells.length) }, () => ({ text: '' }))]
}
</script>

<style scoped>
.ftable { width: 100%; border-collapse: collapse; color: var(--nk-ink); font-size: var(--nk-fs-sm); line-height: 1.6; }
.ftable td { padding: 7px 16px 7px 0; border-bottom: 1px solid var(--nk-line); text-align: start; vertical-align: top; overflow-wrap: anywhere; white-space: pre-wrap; }
.ftable td:last-child { padding-inline-end: 0; }
.ftable .is-bold { font-weight: 600; }
.ftable .is-number { text-align: end; font-variant-numeric: tabular-nums; }
.ftable--sheet { width: auto; min-width: 100%; }
/* As wide as what is in it, up to where a long text goes on in the next line. */
.ftable--sheet td > div { width: max-content; min-width: 1em; max-width: 280px; }
.ftable--sheet .is-number > div { margin-inline-start: auto; }
</style>
