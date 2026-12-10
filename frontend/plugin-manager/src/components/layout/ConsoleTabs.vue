<template>
  <!-- An entry's tabs. They are pages with addresses of their own, so links, not a tablist. -->
  <nav ref="bar" class="console-tabs" :aria-label="label">
    <router-link v-for="tab in tabs" :key="tab.id" :to="tab.to" custom v-slot="{ href, navigate }">
      <a
        :href="href"
        class="console-tabs__tab"
        :class="{ 'is-current': tab.id === current }"
        :aria-current="tab.id === current ? 'page' : undefined"
        :data-tab="tab.id"
        @click="navigate"
      >{{ t(tab.label) }}</a>
    </router-link>
    <!-- One line under the current tab, sliding from the old one to the new one. -->
    <span ref="ink" class="console-tabs__ink" aria-hidden="true" />
  </nav>
</template>

<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { ConsoleTab } from './consoleNav'

const props = defineProps<{ tabs: readonly ConsoleTab[]; current: string | null; label: string }>()
const { t } = useI18n()
const bar = ref<HTMLElement | null>(null)
const ink = ref<HTMLElement | null>(null)

const reducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true

/** Put the line under the current tab; `instant` when nothing was chosen (mounted, resized, fonts in). */
function placeInk(instant: boolean) {
  const line = ink.value
  const nav = bar.value
  if (!line || !nav) return
  const now = nav.querySelector<HTMLElement>('.console-tabs__tab.is-current')
  if (!now) {
    line.style.opacity = '0'
    return
  }
  const inset = Math.max(0, parseFloat(getComputedStyle(now).paddingLeft) - 4)
  if (instant) line.classList.add('is-instant')
  line.style.opacity = ''
  line.style.width = `${Math.max(0, now.offsetWidth - inset * 2)}px`
  line.style.transform = `translateX(${now.offsetLeft + inset}px)`
  if (instant) {
    void line.offsetWidth
    line.classList.remove('is-instant')
  }
  // A row wider than the page scrolls sideways: the current tab is kept in sight.
  if (nav.scrollWidth > nav.clientWidth) {
    const left = now.offsetLeft - 24
    const right = now.offsetLeft + now.offsetWidth + 24 - nav.clientWidth
    if (nav.scrollLeft > left) nav.scrollTo({ left, behavior: instant || reducedMotion() ? 'auto' : 'smooth' })
    else if (nav.scrollLeft < right) nav.scrollTo({ left: right, behavior: instant || reducedMotion() ? 'auto' : 'smooth' })
  }
}

let resized: ResizeObserver | null = null
onMounted(() => {
  placeInk(true)
  if (typeof ResizeObserver === 'function' && bar.value) {
    resized = new ResizeObserver(() => placeInk(true))
    resized.observe(bar.value)
    for (const tab of bar.value.querySelectorAll('.console-tabs__tab')) resized.observe(tab)
  }
  void document.fonts?.ready.then(() => placeInk(true))
})
onBeforeUnmount(() => resized?.disconnect())
watch(() => props.current, () => { void nextTick(() => placeInk(reducedMotion())) })
</script>

<style scoped>
.console-tabs {
  position: relative; display: flex; gap: var(--nk-s-2); flex: none; min-width: 0;
  overflow-x: auto; overflow-y: hidden; scrollbar-width: none;
  box-shadow: inset 0 -1px 0 var(--nk-line);
}
.console-tabs::-webkit-scrollbar { display: none; }
.console-tabs__tab {
  position: relative; flex: none; display: inline-flex; align-items: center; height: 48px; padding: 0 16px;
  color: var(--nk-ink-2); text-decoration: none; white-space: nowrap; border-radius: var(--nk-r-row) var(--nk-r-row) 0 0;
  font: 500 var(--nk-fs-md) / 1 var(--nk-font); letter-spacing: calc(var(--nk-ls, 1) * .16em);
  transition: color var(--nk-t-base), background-color var(--nk-t-base);
}
.console-tabs__tab:hover { color: var(--nk-ink); background: var(--nk-primary-soft); }
.console-tabs__tab.is-current { color: var(--nk-ink); }
.console-tabs__tab:focus-visible { outline: 2px solid var(--nk-primary); outline-offset: -2px; }
.console-tabs__ink {
  position: absolute; left: 0; bottom: 0; width: 0; height: 3px; border-radius: 3px 3px 0 0;
  background: var(--nk-primary); pointer-events: none;
  transition: transform var(--nk-t-base) var(--nk-ease), width var(--nk-t-base) var(--nk-ease);
}
.console-tabs__ink.is-instant { transition: none; }
@media (prefers-reduced-motion: reduce) { .console-tabs__tab, .console-tabs__ink { transition: none; } }
</style>
