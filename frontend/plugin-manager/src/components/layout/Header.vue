<template>
  <!-- Language and day/night. Refreshing the plugins is the plugin list's own (its "More" menu);
       after the service comes back, the console reads them again by itself (useReconnectRefresh). -->
  <div class="header__actions">
    <LanguageSwitcher />
    <button
      type="button"
      class="header-btn nk-winbtn"
      :title="themeToggleLabel"
      :aria-label="themeToggleLabel"
      data-testid="theme-switcher"
      @click="toggleDarkMode"
    >
      <el-icon :size="16"><SunIcon v-if="isDark" /><MoonIcon v-else /></el-icon>
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconMoon, iconSun } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import LanguageSwitcher from '@/components/common/LanguageSwitcher.vue'
import { useDarkMode } from '@/composables/useDarkMode'
const MoonIcon = nekoElIcon(iconMoon)
const SunIcon = nekoElIcon(iconSun)

const { t } = useI18n()
const { isDark, toggleDarkMode } = useDarkMode()

const themeToggleLabel = computed(() =>
  isDark.value ? t('common.switchToLight') : t('common.switchToDark'),
)
</script>

<style scoped>
.header__actions {
  display: flex;
  align-items: center;
  gap: 6px;
  -webkit-app-region: no-drag;
}
</style>
