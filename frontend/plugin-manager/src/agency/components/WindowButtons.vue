<template>
  <span class="win">
    <button type="button" class="nk-winbtn" :aria-label="t('common.minimize')" :title="t('common.minimize')" @click="call('minimize')"><NekoIcon :icon="iconWinMin" :size="16" /></button>
    <button type="button" class="nk-winbtn" :aria-label="large" :title="large" @click="toggle"><NekoIcon :icon="maximized ? iconWinRestore : iconWinMax" :size="16" /></button>
    <button type="button" class="nk-winbtn nk-winbtn--close" :aria-label="t('common.close')" :title="t('common.close')" @click="shut"><NekoIcon :icon="iconX" :size="16" /></button>
  </span>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconWinMax, iconWinMin, iconWinRestore, iconX } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'

/** The window's own buttons: the desktop shell answers them; in a browser only "close" does something. */
const { t } = useI18n()
const maximized = ref(false)
const large = computed(() => t(maximized.value ? 'common.restore' : 'common.maximize'))
async function look() {
  try {
    maximized.value = Boolean(await window.nekoWindowControl?.isMaximized?.())
  } catch {
    // The shell of another version: the button stays what it is.
  }
}
async function call(what: 'minimize' | 'maximize') {
  try {
    await window.nekoWindowControl?.[what]?.()
  } catch {
    // As above.
  }
}
async function toggle() {
  await call('maximize')
  await look()
}
const shut = () => window.close()
onMounted(() => { void look(); window.addEventListener('resize', look) })
onBeforeUnmount(() => window.removeEventListener('resize', look))
</script>

<style scoped>
.win { display: inline-flex; gap: 6px; }
</style>
