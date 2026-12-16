<template>
  <component :is="menu || 'span'" class="language-control">
    <button
      ref="trigger"
      type="button"
      class="language-trigger nk-winbtn"
      :aria-label="t('common.chooseLanguage')"
      :title="t('common.chooseLanguage')"
      :aria-busy="loading || localeLoadState.pending !== null"
      aria-haspopup="menu"
      data-testid="language-switcher"
      @click="openMenu"
      @keydown.down="openMenu"
      @keydown.esc="cancelOpen"
      @blur="cancelOpen"
    >
      <span class="language-icon">{{ displayLabel }}</span>
    </button>
  </component>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, shallowRef } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { getLocale, localeLoadState, type AppLocale } from '@/i18n'
import { retryableModule } from '@/utils/retryableModule'

const { t } = useI18n()
const trigger = ref<HTMLButtonElement>()
const loadMenu = retryableModule(() => import('./LanguageMenu.vue'))
const menu = shallowRef<Awaited<ReturnType<typeof loadMenu>>['default']>()
const loading = ref(false)

// Only the first activation needs to load the dropdown and positioning code.
// Once mounted, Element Plus handles subsequent clicks and keyboard navigation.
function cancelOpen() {
  loading.value = false
}

async function openMenu(event: Event) {
  if (menu.value) return
  event.preventDefault()
  if (loading.value) return
  loading.value = true
  try {
    const loaded = await loadMenu()
    if (!loading.value || !trigger.value) return
    menu.value = loaded.default
    await nextTick()
    trigger.value?.focus({ preventScroll: true })
  } catch {
    if (loading.value && trigger.value) ElMessage.error(t('common.languageLoadFailed'))
  } finally {
    loading.value = false
  }
}

const LOCALE_SHORT_LABELS: Record<AppLocale, string> = {
  'zh-CN': '简',
  'zh-TW': '繁',
  'en-US': 'EN',
  'ja': 'JP',
  'ko': 'KR',
  'ru': 'RU',
  'es': 'ES',
  'pt': 'PT'
}

const displayLabel = computed(() => LOCALE_SHORT_LABELS[getLocale()])
</script>

<style scoped>
.language-control {
  display: inline-flex;
}

.language-icon {
  font: 500 var(--nk-fs-sm) / 1 var(--nk-font);
  letter-spacing: 0;
  color: inherit;
  text-box: trim-both cap alphabetic;
}
</style>
