<template>
  <div class="kinds">
    <p v-if="error" class="kinds__error" role="status" data-testid="runtime-error">{{ error }}</p>
    <template v-if="view">
      <div class="kinds__main">
        <section class="kinds__top" data-testid="runtime-default">
          <template v-if="first">
            <KindFigure :kind="first.name" :state="stateOf(first)" class="kinds__cat" />
            <div class="kinds__who"><small>{{ t('kinds.runtime.first') }}</small><strong :title="nameOf(first)">{{ nameOf(first) }}</strong><KindStateWord :row="first" /></div>
          </template>
          <el-popover v-if="takers.some((row) => row !== first)" v-model:visible="choosing" trigger="click" placement="bottom-end" :width="320" popper-class="kinds-pop" :persistent="false" @after-enter="focusChosen">
            <template #reference><button ref="swap" type="button" class="nk-btn nk-btn--secondary kinds__swap" data-testid="runtime-swap"><span>{{ t('kinds.runtime.swap') }}</span></button></template>
            <div ref="picks" class="kinds-pop__picks" role="radiogroup" :aria-label="t('kinds.runtime.first')">
              <button v-for="row in takers" :key="row.name" type="button" role="radio" :aria-checked="row === first" :disabled="busy" :data-kind="row.name" @click="choose(row.name)">
                <span class="kinds-pop__star"><i class="nk-star" /></span><KindHead :kind="row.name" :state="stateOf(row)" class="nk-fam--lg" /><strong>{{ nameOf(row) }}</strong>
              </button>
            </div>
            <p class="kinds-pop__note">{{ t('kinds.runtime.now') }}</p>
          </el-popover>
        </section>

        <section v-for="group in groups" :key="group.id" class="kinds__group" :data-group="group.id">
          <header>
            <h2>{{ group.title }}</h2>
            <p v-if="group.about">{{ group.about }}</p>
            <p v-if="group.heed" class="is-heed"><NekoIcon :icon="iconShield" :size="15" /><span>{{ group.heed }}</span></p>
          </header>
          <div class="nk-card kinds__rows">
            <template v-for="line in group.lines" :key="line.id">
              <ListRow v-if="line.row" clickable :title="nameOf(line.row)" :sub="line.about" :data-kind="line.row.name" @open="router.push({ name: 'FamiliarKind', params: { kind: line.row.name } })">
                <template #lead><KindHead :kind="line.row.name" :state="stateOf(line.row)" class="kinds__head" /></template>
                <template v-if="line.heed" #sub><span class="is-heed">{{ line.about }}</span></template>
                <template #meta><KindStateWord :row="line.row" /></template>
                <template #trail><NekoIcon :icon="iconChevRight" :size="16" /></template>
              </ListRow>
              <ListRow v-else clickable :title="line.title" :sub="line.about" :aria-expanded="unfolded" data-testid="runtime-away" @open="unfolded = !unfolded">
                <template #lead><span class="nk-fam kinds__head kinds__asleep" aria-hidden="true"><span class="nk-fam__plate"><img :src="spriteOf('', 'general', 'sleeping')" alt="" draggable="false" decoding="async"></span></span></template>
                <!-- Its place is kept, or what is at the end of the row stands off the line of the others. -->
                <template #meta><span /></template>
                <template #trail><NekoIcon :icon="unfolded ? iconChevUp : iconChevDown" :size="16" /></template>
              </ListRow>
            </template>
          </div>
        </section>

        <WorkLimits v-if="outside.length" />
      </div>
      <AgencyGuide class="kinds__her" :say="say" small="(max-width: 1240px), (max-height: 700px)" />
    </template>
  </div>
</template>

<script setup lang="ts">
import 'virtual:neko-ui-agency.css'
import '@/agency/summon/catalog'
import { computed, onBeforeUnmount, ref } from 'vue'
import { useEventListener } from '@vueuse/core'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { iconChevDown, iconChevRight, iconChevUp, iconShield } from 'virtual:neko-icons'
import AgencyGuide from '@/agency/components/AgencyGuide.vue'
import KindFigure from '@/agency/components/KindFigure.vue'
import KindHead from '@/agency/components/KindHead.vue'
import { kindOf } from '@/agency/kinds'
import { spriteOf } from '@/agency/sprites'
import { aboutOf } from '@/agency/summon/catalog'
import { wordsOfDsh } from '@/agency/summon/fetching'
import { asksOf, canCome, isHere, isOurs, stateOf } from '@/agency/summon/kindRow'
import type { KindRow } from '@/agency/summon/kindRow'
import { provideWords } from '@/agency/words'
import { getRuntime, setDefaultRuntime } from '@/api/console'
import type { RuntimeView } from '@/api/console'
import NekoIcon from '@/components/common/NekoIcon.vue'
import ListRow from '@/components/console/ListRow.vue'
import { describeConsoleError } from '../powerFormat'
import KindStateWord from './KindStateWord.vue'
import WorkLimits from './WorkLimits.vue'

/**
 * The kinds a familiar may be of: the one new work goes to first, those that come with us, and the
 * programs of others. Each has a page of its own, where it is brought here, signed in to and removed.
 */
const emit = defineEmits<{ loaded: [view: RuntimeView] }>()
const words = provideWords()
const { t, n } = words
const { t: tt, te } = useI18n()
const router = useRouter()

const view = ref<RuntimeView | null>(null)
const error = ref('')
const busy = ref(false)
const EVERY_MS = 1000
let later: ReturnType<typeof setTimeout> | undefined
let gone = false
// An answer asked for before a change that was taken since is older than it, and says nothing.
let changes = 0
/** One that is being fetched goes on over there, also after an answer that did not come: looked at again and again until it is here. One such look at a time. */
function goOn() {
  clearTimeout(later)
  if (!gone && (view.value?.dsh.downloading || rows.value.some((row) => row.installing))) later = setTimeout(() => void load(), error.value ? EVERY_MS * 3 : EVERY_MS)
}
async function load() {
  clearTimeout(later)
  const before = changes
  try {
    const read = await getRuntime()
    if (gone || before !== changes) return
    view.value = read
    error.value = ''
    emit('loaded', read)
  } catch (failure) {
    if (gone || before !== changes) return
    error.value = describeConsoleError(failure, tt, te)
  } finally {
    goOn()
  }
}
void load()
onBeforeUnmount(() => { gone = true; clearTimeout(later) })

const rows = computed(() => (view.value?.runtimes ?? []) as KindRow[])
const first = computed(() => rows.value.find((row) => row.name === view.value!.default))
const takers = computed(() => rows.value.filter((row) => canCome(stateOf(row))))
const ours = computed(() => rows.value.filter(isOurs))
const outside = computed(() => rows.value.filter((row) => !isOurs(row)))
const nameOf = (row: KindRow) => kindOf(row.name).full ?? (row.name === 'builtin' ? t('kind.house') : row.display || row.name)

/** Under its name: what of it is here and who works in it; without either, how it comes. */
function aboutRow(row: KindRow): string {
  const state = stateOf(row)
  const using = row.sessions ? n('kinds.runtime.using', row.sessions) : ''
  if (state === 'house') return [t('kinds.runtime.comes'), using].filter(Boolean).join(' · ')
  if (state === 'away' || state === 'coming') {
    if (row.name !== 'dsh') return t(row.installable ? 'kinds.fetch.here' : 'kinds.runtime.how')
    const { dsh } = view.value!
    return dsh.downloading || dsh.last_error_code || !dsh.supported ? wordsOfDsh(dsh, tt, te) : t('kinds.runtime.fetched')
  }
  const version = row.version ?? row.problem?.have ?? (row.name === 'dsh' ? view.value!.dsh.version : null)
  // Some say it with their name before it, as it is on their own page.
  const said = !version ? '' : /^\d/.test(version) ? t('kinds.runtime.version', { version }) : version
  return [said, using].filter(Boolean).join(' · ') || t(`kinds.about.${aboutOf(row.name)}`)
}

const heedOf = (some: KindRow[]) => (some.some((row) => asksOf(row.capabilities) === 'writes_and_commands') ? t('kinds.runtime.reads') : '')
const unfolded = ref(false)
interface Line { id: string; about: string; heed?: boolean; row?: KindRow; title?: string }
const groups = computed(() => {
  // One that asks about nothing, or was not tried yet, says so itself: what stands over them all is not true of it.
  const line = (row: KindRow): Line => {
    const asks = asksOf(row.capabilities)
    const own = asks === 'none' || (asks === 'untried' && isHere(stateOf(row)))
    return own ? { id: row.name, about: t(`kind.asks.${asks}.long`), heed: true, row } : { id: row.name, about: aboutRow(row), row }
  }
  const here = outside.value.filter((row) => stateOf(row) !== 'away')
  const away = outside.value.filter((row) => stateOf(row) === 'away')
  const many = away.length > 1
  return [
    { id: 'ours', title: t('kinds.partners.ours'), about: ours.value.every((row) => asksOf(row.capabilities) === 'every_tool') ? t('kind.asks.every_tool.long') : '', heed: heedOf(ours.value), lines: ours.value.map(line) },
    {
      id: 'outside', title: t('kinds.partners.outsideTitle'), about: t('kinds.runtime.outside'),
      heed: heedOf(outside.value),
      lines: [
        ...here.map(line),
        ...(many ? [{ id: '…', title: n('kinds.runtime.away', away.length), about: away.map(nameOf).join(' · ') }] : []),
        ...(!many || unfolded.value ? away.map(line) : []),
      ] as Line[],
    },
  ].filter((group) => group.lines.length)
})
// Whatever keeps it away, the host has the built-in one stand in for it: also where it is only not signed in to.
const say = computed(() => t(!first.value || canCome(stateOf(first.value)) ? 'kinds.her.house' : 'kinds.runtime.meanwhile'))

const choosing = ref(false)
const swap = ref<HTMLElement | null>(null)
const picks = ref<HTMLElement | null>(null)
const focusChosen = () => (picks.value?.querySelector<HTMLElement>('[aria-checked="true"]') ?? picks.value?.querySelector<HTMLElement>('button'))?.focus()
// The popover itself does not hear Escape once something in it has the focus.
useEventListener(window, 'keydown', (event) => {
  if (event.key !== 'Escape' || !choosing.value) return
  event.preventDefault()
  event.stopPropagation()
  choosing.value = false
  swap.value?.focus()
}, { capture: true })
async function choose(name: string) {
  if (name === view.value!.default) { choosing.value = false; return }
  busy.value = true
  try {
    const chosen = await setDefaultRuntime(name)
    changes += 1
    view.value = { ...view.value!, default: chosen.default, runtimes: chosen.runtimes }
    choosing.value = false
    swap.value?.focus()
  } catch (failure) {
    ElMessage.error(describeConsoleError(failure, tt, te))
  } finally {
    busy.value = false
    goOn()
  }
}
</script>

<style scoped>
.kinds { display: grid; grid-template-columns: minmax(0, 720px) minmax(0, 1fr); column-gap: 40px; align-items: start; }
.kinds__error { grid-column: 1 / -1; margin: 0 0 16px; color: var(--nk-warn); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.kinds__top { --fig: .92; display: flex; align-items: center; gap: 24px; height: 178px; padding-inline-end: 28px; }
.kinds__cat { flex: none; align-self: flex-end; margin-inline: -8px -16px; }
/* As high above the name as below it: what is beside it stands level with the name. */
.kinds__who { display: grid; grid-template-rows: 22px auto 22px; align-items: center; gap: 6px; min-width: 0; }
.kinds__who small { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: calc(var(--nk-ls) * .14em); }
.kinds__who strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-fw-title) var(--nk-fs-2xl)/1.2 var(--nk-font-display); letter-spacing: calc(var(--nk-ls) * .04em); }
.kinds__swap { flex: none; margin-inline-start: auto; }
.kinds__group { margin-top: 28px; }
.kinds__group > header { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px 16px; margin: 0 6px 12px; }
.kinds__group h2 { flex: none; margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.kinds__group p { display: inline-flex; align-items: baseline; gap: 7px; margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.kinds .is-heed { color: var(--nk-warn); }
.kinds__group p .nk-icon { flex: none; align-self: center; }
.kinds__rows { padding: 6px 12px; }
/* A straight line between two, clear of the round corners of the ground that comes under the pointer. */
.kinds__rows :deep(.list-row + .list-row) { position: relative; box-shadow: none; }
.kinds__rows :deep(.list-row + .list-row)::before { content: ""; position: absolute; inset: -.5px 14px auto; height: 1px; background: var(--nk-line); opacity: .7; }
.kinds__head { --nk-fam-size: 48px; margin-inline-end: 2px; }
.kinds__asleep > .nk-fam__plate { opacity: .62; }
.kinds__her { position: sticky; top: calc(100vh - 460px); justify-self: end; --nk-guide-pet: 208px; --nk-guide-w: 268px; --nk-guide-font: var(--nk-fs-md); }
@media (max-width: 1240px), (max-height: 700px) {
  .kinds { grid-template-columns: minmax(0, 1fr); }
  .kinds__main { max-width: 760px; }
  .kinds__her { position: static; order: -1; justify-self: stretch; margin-bottom: 12px; }
}
@media (max-width: 900px) { .kinds__top { --fig: .7; height: 140px; gap: 18px; padding-inline-end: 0; } }
</style>
<style>
.kinds-pop.el-popover.el-popper { padding: 10px; border: var(--nk-stroke) solid var(--nk-line-strong); border-radius: var(--nk-r-card); background: var(--nk-surface-solid); box-shadow: var(--nk-shadow-2); }
.kinds-pop__picks { display: grid; row-gap: 2px; max-height: 420px; overflow-y: auto; }
.kinds-pop__picks button { display: grid; grid-template-columns: 20px 34px minmax(0, 1fr); align-items: center; column-gap: 14px; height: 50px; padding: 0 12px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; text-align: start; }
.kinds-pop__picks button:hover { background: var(--nk-primary-soft); }
.kinds-pop__picks button:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: -2px; }
.kinds-pop__picks strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: calc(var(--nk-ls) * .04em); }
.kinds-pop__star { display: grid; place-items: center; width: 20px; height: 20px; border-radius: 50%; box-shadow: inset 0 0 0 1.5px var(--nk-line-strong); color: transparent; }
.kinds-pop__star .nk-star { width: 11px; height: 11px; }
.kinds-pop__picks [aria-checked="true"] .kinds-pop__star { background: var(--nk-lit); box-shadow: var(--nk-lit-glow); color: var(--nk-on-lit); }
.kinds-pop__note { margin: 8px 12px 6px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
