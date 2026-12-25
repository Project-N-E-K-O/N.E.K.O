<template>
  <div class="fview" :data-file="view?.kind ?? 'none'" data-testid="file-view">
    <div v-if="lost" class="fview__closed" role="status">
      <p>{{ t('board.file.unread') }}</p>
      <button type="button" class="nk-btn nk-btn--sm nk-btn--secondary" @click="read"><span>{{ t('board.file.again') }}</span></button>
    </div>
    <p v-else-if="!view" class="fview__wait" role="status">{{ t('board.file.opening') }}</p>
    <div v-else-if="view.kind === 'closed'" class="fview__closed" data-testid="file-closed">
      <span class="fview__sheet"><NekoIcon :icon="iconFile" /></span>
      <p>{{ t(`board.file.why.${view.why}`) }}</p>
      <!-- There is no such place any more for one that is gone. -->
      <FileFolder v-if="view.why !== 'gone'" here :commission="commission" :item="item.id" />
    </div>
    <img v-else-if="view.kind === 'picture'" :src="content" :alt="item.name" @error="unread">
    <!-- The browser's own viewer, without its bars: as wide as there is room. -->
    <iframe v-else-if="view.kind === 'pdf'" class="fview__pdf" :src="`${content}#toolbar=0&navpanes=0&view=FitH`" :title="item.name" />
    <template v-else>
      <div v-if="view.kind === 'sheets' && view.sheets.length > 1" class="nk-tabs fview__tabs" role="group" :aria-label="item.name" data-testid="file-sheets">
        <button v-for="(each, at) in view.sheets" :key="at" type="button" :aria-pressed="at === sheet" @click="sheet = at">{{ each.name }}</button>
      </div>
      <!-- Another sheet begins at its own beginning. -->
      <div :key="sheet" class="fview__text" :class="{ 'is-sheet': view.kind === 'sheets' }" tabindex="0" data-page-scroll>
        <p v-if="large" class="fview__note">{{ t('board.file.why.large') }}</p>
        <p v-else-if="empty" class="fview__note">{{ t(view.kind === 'sheets' ? 'board.file.emptySheet' : 'board.file.empty') }}</p>
        <FileTable v-else-if="view.kind === 'sheets'" sheet :rows="view.sheets[sheet]!.rows" />
        <FileDocument v-else-if="view.kind === 'document'" :blocks="view.blocks" />
        <ol v-else-if="view.kind === 'slides'" class="fview__slides">
          <li v-for="slide in view.slides" :key="slide.number"><span class="fview__note">{{ t('board.file.slide', { number: slide.number }) }}</span><p v-for="(line, at) in slide.lines" :key="at">{{ line }}</p></li>
        </ol>
        <ProseText v-else-if="view.kind === 'markdown'" :text="view.text" />
        <CodeBlock v-else :text="view.text" :lang="languageOf(item.name) ? item.name : ''" :wrap="!languageOf(item.name)" />
        <p v-if="cut" class="fview__note" data-testid="file-cut">{{ t('board.file.cut') }}</p>
        <p v-if="view.kind === 'document' || view.kind === 'slides'" class="fview__note">{{ t(`board.file.only.${view.kind}`) }}</p>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef } from 'vue'
import { iconFile } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { getCommissionArtifactContentUrl, getCommissionArtifactView } from '@/api/console'
import type { HandedFileView } from '@/api/console'
import FileDocument from './FileDocument.vue'
import FileFolder from './FileFolder.vue'
import FileTable from './FileTable.vue'
import CodeBlock from '../components/CodeBlock.vue'
import ProseText from '../components/ProseText'
import { languageOf } from '../journal/highlight'
import type { Artifact } from '../journal/types'
import { useWords } from '../words'

/** One file that was handed over, as it was then: a PDF as it is, of anything else what is in it. */
const props = defineProps<{ commission: string; item: Artifact }>()
const { t } = useWords()
const view = shallowRef<HandedFileView | null>(null)
const lost = ref(false)
const sheet = ref(0)
const content = computed(() => getCommissionArtifactContentUrl(props.commission, props.item.id))
let here = true
onBeforeUnmount(() => { here = false })
async function read() {
  lost.value = false
  try {
    const found = await getCommissionArtifactView(props.commission, props.item.id)
    if (here) view.value = found
  } catch {
    if (here) lost.value = true
  }
}
/** It was there a moment ago: asked for again, it is said what became of it. */
function unread() {
  view.value = null
  lost.value = true
}
void read()
/** One sheet of it is too large; the others may be seen. */
const large = computed(() => view.value?.kind === 'sheets' && Boolean(view.value.sheets[sheet.value]?.large))
const empty = computed(() => {
  const now = view.value
  if (now?.kind === 'sheets') return !now.sheets[sheet.value]?.rows.length
  if (now?.kind === 'document') return !now.blocks.length
  if (now?.kind === 'slides') return !now.slides.some((slide) => slide.lines.length)
  return (now?.kind === 'text' || now?.kind === 'markdown') && !now.text.trim()
})
/** There is more of what is shown than is shown. (That sheets are left out is said on the last of them.) */
const cut = computed(() => {
  const now = view.value
  if (now?.kind === 'sheets') return Boolean((now.sheets[sheet.value]?.truncated && !large.value) || (now.truncated && sheet.value === now.sheets.length - 1))
  return Boolean(now && 'truncated' in now && now.truncated)
})
</script>

<style scoped>
.fview { display: grid; grid-template-rows: minmax(0, 1fr); grid-template-columns: minmax(0, 1fr); min-width: 0; min-height: 0; }
.fview:has(> .fview__tabs) { grid-template-rows: auto minmax(0, 1fr); }
.fview img { max-width: 100%; border-radius: var(--nk-r-ctl); }
.fview__pdf { display: block; width: 100%; height: 100%; border: 0; border-radius: var(--nk-r-ctl); }
.fview__tabs { margin: 0 22px; overflow-x: auto; }
.fview__tabs button { flex: none; }
.fview__text { min-width: 0; min-height: 0; overflow: auto; padding: 8px 22px 24px; }
.fview__text:focus-visible { outline-offset: -3px; }
.fview__text.is-sheet { padding-block-start: 4px; }
.fview__note { margin: 0; color: var(--nk-ink-3); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.fview__text > * + .fview__note { margin-top: 20px; }
.fview__text > .fview__note + .fview__note { margin-top: 4px; }
.fview__slides { display: grid; row-gap: 22px; margin: 0; padding: 0; list-style: none; color: var(--nk-ink); font-size: var(--nk-fs-md); line-height: 1.7; }
.fview__slides p { margin: 4px 0 0; overflow-wrap: anywhere; white-space: pre-wrap; }
.fview__closed { display: grid; place-content: center; justify-items: center; row-gap: 14px; padding: 24px; text-align: center; color: var(--nk-ink-2); font: var(--nk-type-row); }
.fview__closed p { max-width: 320px; margin: 0; }
.fview__sheet { display: grid; place-items: center; width: 52px; height: 52px; border-radius: var(--nk-r-ctl); background: var(--nk-primary-soft); color: var(--nk-primary-ink); }
.fview__sheet .nk-icon { width: 24px; height: 24px; }
/* Said only where it takes a while. */
.fview__wait { place-self: center; margin: 0; color: var(--nk-ink-3); font: var(--nk-type-hint); animation: fview-late .2s .4s both; }
@keyframes fview-late { from { opacity: 0; } }
</style>
