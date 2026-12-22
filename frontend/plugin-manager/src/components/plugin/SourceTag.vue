<template>
  <span
    v-if="displaySource && displaySource !== 'unknown'"
    class="source-tag-group"
    :class="{ 'source-tag-group--compact': compact }"
  >
    <!-- Match the cadence of the surrounding tags (disabled
         / manual-start): ``size="small"`` + ``effect="plain"``, icon
         inline, single Chinese/English word. Intentionally no custom
         font-size or padding overrides. -->
    <el-tag
      :type="tagType"
      size="small"
      effect="plain"
      class="source-tag source-tag--channel"
      :title="sourceLabel"
    >
      <el-icon class="source-tag__icon"><component :is="icon" /></el-icon>
      <span class="source-tag__label">{{ sourceLabel }}</span>
    </el-tag>
    <el-tag
      v-if="hasUpdate"
      type="warning"
      size="small"
      effect="plain"
      class="source-tag source-tag--update"
      :title="updateLabel"
    >
      <el-icon class="source-tag__icon"><UpdateIcon /></el-icon>
      <span class="source-tag__label">{{ updateLabel }}</span>
    </el-tag>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconBox, iconCart, iconFlask, iconImport, iconUpdate, iconUser } from 'virtual:neko-icons'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import type { PluginInstallSourceChannel } from '@/types/api'
const BoxIcon = nekoElIcon(iconBox)
const CartIcon = nekoElIcon(iconCart)
const FlaskIcon = nekoElIcon(iconFlask)
const ImportIcon = nekoElIcon(iconImport)
const UpdateIcon = nekoElIcon(iconUpdate)
const UserIcon = nekoElIcon(iconUser)

interface Props {
  source?: PluginInstallSourceChannel
  /** Workbench projects have a registry source rather than an installation record. */
  registrySource?: string
  hasUpdate?: boolean
  compact?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  source: undefined,
  hasUpdate: false,
  compact: false,
})

const { t } = useI18n()

const displaySource = computed(() => (
  props.registrySource === 'project' ? 'project' : props.source
))
const sourceLabel = computed(() => (
  displaySource.value ? t(`plugins.installSource.channel.${displaySource.value}`) : ''
))
const updateLabel = computed(() => t('plugins.installSource.updateAvailable'))

/** Tag colour, aligned with semantic conventions elsewhere in the app:
 *   builtin  -> info   (neutral, "shipped with the product")
 *   manual   -> info   (same family — no emphasis needed)
 *   imported -> primary (user-driven action, worth noting)
 *   project  -> primary (an editable workbench project)
 *   market   -> success (comes from an official channel)
 *  builtin and manual both land on info so the default card doesn't
 *  scream at the user — there are 10+ built-ins in a fresh install and
 *  they should sit in the background. */
const tagType = computed(() => {
  switch (displaySource.value) {
    case 'builtin': return 'info'
    case 'manual': return 'info'
    case 'imported': return 'primary'
    case 'project': return 'primary'
    case 'market': return 'success'
    default: return 'info'
  }
})

const icon = computed(() => {
  switch (displaySource.value) {
    case 'builtin': return BoxIcon
    case 'manual': return UserIcon
    case 'imported': return ImportIcon
    case 'project': return FlaskIcon
    case 'market': return CartIcon
    default: return BoxIcon
  }
})
</script>

<style scoped>
.source-tag__icon {
  /* Match Element Plus' convention for icon-in-tag: sit inline with
   * text, slight trailing gap, vertical-center via flex on the parent. */
  flex: 0 0 auto;
  width: 1em;
  height: 1em;
  margin-right: 3px;
}

.source-tag__label {
  display: inline-block;
  min-width: 0;
  overflow-x: clip;
  overflow-y: visible;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.source-tag {
  max-width: 100%;
  border-radius: var(--nk-r-pill);
  font-size: var(--nk-fs-xs);
  font-weight: 500;
  overflow: hidden;
}

.source-tag :deep(.el-tag__content) {
  display: inline-flex;
  align-items: center;
  flex-wrap: nowrap;
  min-width: 0;
  max-width: 100%;
  line-height: 1;
}

.source-tag-group {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  flex: 0 1 auto;
  min-width: 0;
  max-width: 100%;
}

.source-tag-group :deep(.el-tag) {
  flex: 0 1 auto;
  max-width: 100%;
}

.source-tag-group--compact {
  flex: 0 1 auto;
  flex-wrap: wrap;
  gap: 4px;
  min-width: 0;
  max-width: 100%;
  white-space: normal;
}

.source-tag-group--compact .source-tag {
  min-width: 0;
  max-width: 100%;
}

.source-tag-group--compact :deep(.el-tag) {
  flex: 0 1 auto;
}

.source-tag-group--compact .source-tag--channel {
  flex: 0 0 auto;
}
</style>
