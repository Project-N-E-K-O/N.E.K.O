<template>
  <!-- Every kind there is, those that came first. A few get a line each; more of them a tile each, and past a dozen there is a field to find one. -->
  <div ref="root" class="roster" :class="`roster--${shape}`" @keydown="onKey">
    <label v-if="shape === 'small'" class="roster__find">
      <NekoIcon :icon="iconSearch" :size="15" /><input ref="field" v-model="find" type="search" :placeholder="t('kinds.who.find')" :aria-label="t('kinds.who.find')"><kbd v-if="!find">/</kbd>
    </label>
    <div class="roster__scroll">
      <template v-for="group in groups" :key="group.id">
        <h2 v-if="group.rows.length" class="roster__head"><span>{{ t(`kinds.who.${group.id}`) }}</span><b>{{ group.rows.length }}</b></h2>
        <div v-if="group.rows.length" class="roster__group" role="listbox" :aria-label="t(`kinds.who.${group.id}`)">
          <button
            v-for="each in group.rows" :key="each.row.name" type="button" role="option" class="tile" :aria-selected="each.row.name === modelValue"
            :aria-current="each.row.name === modelValue ? 'true' : undefined" :data-kind="each.row.name" :data-state="each.state" :title="shape === 'row' ? undefined : fullName(each.row)"
            @click="emit('update:modelValue', each.row.name)" @dblclick="emit('take')"
          >
            <KindHead :kind="each.row.name" :state="each.state" class="tile__head" />
            <span class="tile__text">
              <span class="tile__name" :class="{ 'is-latin': kindOf(each.row.name).full }">{{ shape === 'row' ? fullName(each.row) : kindOf(each.row.name).short ?? t('kind.house') }}</span>
              <span v-if="shape === 'row'" class="tile__about">{{ t(`kinds.about.${aboutOf(each.row.name)}`) }}</span>
            </span>
            <span v-if="shape === 'row'" class="tile__state" :class="{ 'is-warn': toneOf(each.state) === 'warn' }">{{ stateWords(each.state, words) }}</span>
          </button>
        </div>
      </template>
      <p v-if="find && !groups.some((group) => group.rows.length)" class="roster__none">{{ t('kinds.who.none') }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { iconSearch } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import KindHead from '../components/KindHead.vue'
import { kindOf } from '../kinds'
import { useWords } from '../words'
import { aboutOf } from './catalog'
import { stateOf, stateWords, toneOf } from './kindRow'
import type { KindRow } from './kindRow'

const props = defineProps<{ rows: readonly KindRow[]; modelValue: string }>()
const emit = defineEmits<{ 'update:modelValue': [name: string]; take: [] }>()
const words = useWords()
const { t } = words
const find = ref('')
const root = ref<HTMLElement | null>(null)
const field = ref<HTMLInputElement | null>(null)

const fullName = (row: KindRow) => kindOf(row.name).full ?? t('kind.house')
const shape = computed(() => (props.rows.length <= 6 ? 'row' : props.rows.length <= 12 ? 'large' : 'small'))
const groups = computed(() => {
  const words = find.value.trim().toLocaleLowerCase()
  const all = props.rows.filter((row) => !words || fullName(row).toLocaleLowerCase().includes(words)).map((row) => ({ row, state: stateOf(row) }))
  const away = (state: string) => state === 'away' || state === 'coming'
  return [{ id: 'here', rows: all.filter((each) => !away(each.state)) }, { id: 'away', rows: all.filter((each) => away(each.state)) }]
})

/** The arrows go to the nearest tile that way, whatever the number of columns; Enter takes the one that is shown. */
function onKey(event: KeyboardEvent) {
  const way = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key]
  const at = (event.target as HTMLElement).closest<HTMLElement>('.tile')
  if (event.key === 'Enter' && at) {
    event.preventDefault()
    // Gone to with Tab, it is not the one that is shown yet: the first Enter shows it, the next takes it.
    if (at.dataset.kind === props.modelValue) emit('take')
    else emit('update:modelValue', at.dataset.kind!)
  }
  if (!way || event.target === field.value) return
  const tiles = [...root.value?.querySelectorAll<HTMLElement>('.tile') ?? []]
  const from = (tiles.find((tile) => tile.dataset.kind === props.modelValue) ?? tiles[0])?.getBoundingClientRect()
  if (!from) return
  event.preventDefault()
  const far = (tile: HTMLElement) => {
    const box = tile.getBoundingClientRect()
    const x = box.left + box.width / 2 - from.left - from.width / 2
    const y = box.top + box.height / 2 - from.top - from.height / 2
    const along = x * way[0]! + y * way[1]!
    return along > 8 ? along + 3 * Math.abs(x * way[1]! + y * way[0]!) : Infinity
  }
  const next = tiles.map((tile) => ({ tile, far: far(tile) })).sort((a, b) => a.far - b.far)[0]
  if (!next || next.far === Infinity) return
  emit('update:modelValue', next.tile.dataset.kind!)
  next.tile.focus()
}
function onSlash(event: KeyboardEvent) {
  if (event.key !== '/' || !field.value || (event.target as HTMLElement).closest('input, textarea')) return
  event.preventDefault()
  field.value.focus()
}
onMounted(() => window.addEventListener('keydown', onSlash))
onBeforeUnmount(() => window.removeEventListener('keydown', onSlash))
</script>

<style scoped>
.roster { min-width: 0; min-height: 0; }
.roster__find { display: flex; align-items: center; gap: 10px; height: 38px; margin: 0 0 14px; padding: 0 14px; border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-pill); background: var(--nk-surface-sunken); color: var(--nk-ink-3); }
.roster__find:focus-within { border-color: var(--nk-line-strong); }
.roster__find input { flex: 1; min-width: 0; border: 0; outline: none; background: none; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.roster__find input::-webkit-search-cancel-button { appearance: none; }
.roster__find kbd { padding: 2px 6px; border-radius: 5px; background: color-mix(in srgb, var(--nk-ink-3) 9%, transparent); font: 400 11px/1 var(--nk-font-mono); }
.roster--small .roster__scroll { max-height: calc(100vh - 300px); margin: 0 -10px; padding: 0 10px 28px; overflow-y: auto; -webkit-mask-image: linear-gradient(180deg, #000 calc(100% - 44px), transparent); mask-image: linear-gradient(180deg, #000 calc(100% - 44px), transparent); }
.roster__head { display: flex; align-items: baseline; gap: 8px; height: 26px; margin: 0; padding: 0 4px; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.roster__head b { color: var(--nk-ink-3); font: var(--nk-type-value); letter-spacing: 0; }
.roster__none { margin: 14px 4px; color: var(--nk-ink-2); font: var(--nk-type-hint); }
.roster__group { display: grid; margin: 6px 0 20px; }
.tile { position: relative; display: grid; box-sizing: border-box; min-width: 0; border: 0; border-radius: var(--nk-r-ctl); background: none; cursor: pointer; transition: background var(--nk-t-base) var(--nk-ease), box-shadow var(--nk-t-base) var(--nk-ease); }
.tile:hover { background: color-mix(in srgb, var(--nk-card) 60%, transparent); }
.tile[aria-current="true"] { background: color-mix(in srgb, var(--nk-primary) 8%, var(--nk-card)); box-shadow: 0 0 0 1px color-mix(in srgb, var(--nk-primary) 75%, transparent), 0 0 0 4px color-mix(in srgb, var(--nk-primary) 14%, transparent); }
.tile:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: 5px; }
.tile__text { min-width: 0; }
.tile__name { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); }
.tile[data-state="away"] .tile__name { color: var(--nk-ink-2); }

.roster--row .roster__group { row-gap: 4px; }
.roster--row .tile { grid-template-columns: 46px minmax(0, 1fr) auto; align-items: center; column-gap: 16px; height: 66px; padding: 0 16px 0 12px; text-align: start; }
.roster--row .tile__head { --nk-fam-size: 46px; }
.roster--row .tile__text { display: grid; row-gap: 3px; }
.roster--row .tile__name { font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.roster--row .tile__name.is-latin { letter-spacing: .01em; }
.tile__about { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.tile__state { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.tile__state.is-warn { color: var(--nk-warn); }

.roster:is(.roster--large, .roster--small) .tile { justify-items: center; align-content: start; text-align: center; }
.roster--large .roster__group { grid-template-columns: repeat(3, minmax(0, 118px)); gap: 10px 14px; }
.roster--large .tile { row-gap: 8px; height: 114px; padding: 12px 2px 0; }
.roster--large .tile__head { --nk-fam-size: 66px; }
.roster--large .tile__head :deep(.nk-ktag:not(.nk-ktag--mark)) { right: -8px; bottom: 0; min-width: 26px; height: 16px; font-size: 10.5px; }
.roster--large .tile__head :deep(.nk-ktag--mark) { --nk-ktag-size: 26px; --nk-ktag-mark: 19px; }
.roster--large .tile__name { max-width: 110px; font: var(--nk-fw-text) var(--nk-fs-sm)/1.3 var(--nk-font); }
.roster--small .roster__group { grid-template-columns: repeat(4, minmax(0, 88px)); gap: 8px 10px; }
.roster--small .tile { row-gap: 7px; height: 98px; padding: 10px 2px 0; }
.roster--small .tile__head { --nk-fam-size: 54px; }
.roster--small .tile__name { max-width: 84px; font: var(--nk-fw-text) var(--nk-fs-xs)/1.3 var(--nk-font); }
@media (prefers-reduced-motion: reduce) { .tile { transition: none; } }
</style>
