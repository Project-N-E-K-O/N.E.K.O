<template>
  <ul class="made" :class="`made--${look}`">
    <li v-for="item in inOrder" :key="item.id" :ref="(el) => { if (item.id === at) shown = el as HTMLElement | null }" :class="{ 'has-picture': pictured(item) }" :data-made="item.id">
      <!-- A picture says what it is: beside the talk it opens larger, and there it opens in a window of its own. -->
      <template v-if="pictured(item)">
        <a v-if="look === 'panel'" class="made__picture" :href="urlOf(item.id)" target="_blank" rel="noopener noreferrer" :title="item.name" @click="handleExternalLinkClick($event, urlOf(item.id))"><img :src="urlOf(item.id)" :alt="item.name" loading="lazy" @error="unseen.add(item.id)"></a>
        <button v-else type="button" class="made__picture" :title="item.name" :aria-label="t('board.overview.enlarge', { name: item.name })" @click="emit('open', item.id)"><img :src="urlOf(item.id)" :alt="item.name" loading="lazy" @error="unseen.add(item.id)"></button>
        <span v-if="look !== 'talk'" class="made__name" @pointerenter="titleWhenCut">{{ item.name }}</span>
      </template>
      <!-- Anything else is a file: its name, and how large it is under that. -->
      <div v-else class="made__file">
        <span class="made__sheet"><NekoIcon :icon="iconFile" /></span>
        <span class="made__text"><span class="made__name" @pointerenter="titleWhenCut">{{ item.name }}</span><span class="made__size">{{ sizeOf(item) }}</span></span>
      </div>
    </li>
  </ul>
</template>

<script setup lang="ts">
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { iconFile } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { getCommissionArtifactContentUrl } from '@/api/console'
import { formatBytes } from '@/components/power/powerFormat'
import { titleWhenCut } from '@/utils/cutTitle'
import { handleExternalLinkClick } from '@/utils/openExternal'
import type { Artifact } from '../journal/types'
import { useWords } from '../words'

/**
 * What it handed over: a picture as itself, anything else as a file. At the end of a turn (`talk`), in the overview
 * (`small`), or with all of the overview's place (`panel`), where `at` is the one that was opened.
 */
const props = withDefaults(defineProps<{ commission: string; made: readonly Artifact[]; look?: 'talk' | 'small' | 'panel'; at?: string }>(), { look: 'panel', at: '' })
const emit = defineEmits<{ open: [item: string] }>()
const { t } = useWords()
/** Pictures that cannot be fetched any more: a file like any other. */
const unseen = reactive(new Set<string>())
const urlOf = (id: string) => getCommissionArtifactContentUrl(props.commission, id)
/** What the host gives out of what was handed over: these four, and nothing else. */
const PICTURES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif'])
const pictured = ({ id, mime }: Artifact) => PICTURES.has(mime.split(';', 1)[0]!.trim().toLowerCase()) && !unseen.has(id)
/** At the end of a turn the pictures come first, side by side, and the files below them. */
const inOrder = computed(() => (props.look === 'talk' ? [...props.made.filter(pictured), ...props.made.filter((item) => !pictured(item))] : props.made))
/** What kind of file it is goes by its name: `PDF · 1.2 MB`. */
function sizeOf({ name, bytes }: Artifact): string {
  const kind = /\.([A-Za-z0-9]{1,5})$/.exec(name)?.[1]?.toUpperCase()
  return [kind, formatBytes(bytes)].filter(Boolean).join(' · ')
}
const shown = ref<HTMLElement | null>(null)
watch(() => props.at, async (now) => {
  if (!now) return
  await nextTick()
  shown.value?.scrollIntoView?.({ block: 'nearest' })
}, { immediate: true })
</script>

<style scoped>
.made { display: grid; row-gap: 20px; margin: 0; padding: 0; list-style: none; }
.made li { display: grid; justify-items: start; row-gap: 8px; min-width: 0; }
.made__name { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.made__picture { display: block; max-width: 100%; padding: 0; border: 0; border-radius: var(--nk-r-ctl); background: none; cursor: zoom-in; }
.made__picture img { display: block; max-width: 100%; max-height: 420px; border-radius: var(--nk-r-ctl); box-shadow: 0 0 0 .75px var(--nk-card-edge); transition: box-shadow var(--nk-t-base) var(--nk-ease); }
.made__picture:hover img { box-shadow: 0 0 0 1px var(--nk-line-strong), var(--nk-shadow-1); }
.made__file { display: grid; grid-template-columns: 36px minmax(0, 1fr); align-items: center; column-gap: 12px; width: min(300px, 100%); padding: 10px 14px 10px 10px; border: var(--nk-stroke) solid var(--nk-line); border-radius: var(--nk-r-ctl); background: var(--nk-surface-solid); }
.made__sheet { display: grid; place-items: center; width: 36px; height: 36px; border-radius: var(--nk-r-row); background: var(--nk-primary-soft); color: var(--nk-primary-ink); }
.made__sheet .nk-icon { width: 18px; height: 18px; }
.made__text { display: grid; row-gap: 1px; min-width: 0; }
.made__file .made__name { color: var(--nk-ink); }
.made__size { color: var(--nk-ink-3); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; }
/* At the end of a turn: pictures beside each other as far as there is room, each file on a line of its own. */
.made--talk { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 10px; }
.made--talk .made__picture img { max-width: 240px; max-height: 160px; }
.made--talk > li:not(.has-picture) { flex: 0 0 100%; }
/* In the overview: a small picture at the beginning of its line. */
.made--small { row-gap: 8px; }
.made--small li.has-picture { grid-template-columns: 54px minmax(0, 1fr); align-items: center; column-gap: 12px; }
.made--small .made__picture img { width: 54px; height: 40px; border-radius: var(--nk-r-row); object-fit: cover; }
.made--small .made__file { width: 100%; padding-block: 7px; }
@media (prefers-reduced-motion: reduce) { .made__picture img { transition: none; } }
</style>
