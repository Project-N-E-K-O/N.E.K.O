<template>
  <div class="authoring-toolchain">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <el-skeleton v-if="page.state === 'unknown' && !error" :rows="4" animated />
    <ul v-else class="authoring-toolchain__list">
      <li
        v-for="tool in page.tools"
        :key="tool.id"
        class="authoring-toolchain__item"
        :class="`authoring-toolchain__item--${tool.state}`"
        :data-tool="tool.id"
      >
        <details :open="tool.state === 'missing'">
          <summary class="authoring-toolchain__summary">
            <el-icon class="authoring-toolchain__icon" aria-hidden="true">
              <CheckCircleIcon v-if="tool.state === 'ok'" />
              <WarningIcon v-else-if="tool.state === 'missing'" />
              <HelpIcon v-else />
            </el-icon>
            <span class="authoring-toolchain__name">{{ TOOL_NAMES[tool.id] }}</span>
            <span class="authoring-toolchain__sep" aria-hidden="true">·</span>
            <span
              class="authoring-toolchain__req"
              :class="{ 'authoring-toolchain__req--required': tool.required }"
            >
              {{ t(tool.required ? 'authoring.toolRequired' : 'authoring.toolRecommended') }}
            </span>
            <span class="authoring-toolchain__state">
              {{ stateText(tool) }}
            </span>
            <NekoIcon :icon="iconChevDown" class="fold-chev" />
          </summary>
          <div class="authoring-toolchain__help">
            <p>{{ guide.tools[tool.id].purpose }}</p>
            <h5>{{ guide.labels.howToInstall }}</h5>
            <div
              v-for="install in guide.tools[tool.id].install"
              :key="install.platform"
              class="authoring-toolchain__install"
            >
              <span class="authoring-toolchain__platform">{{ install.platform }}</span>
              <AuthoringGuideCommand
                v-for="command in install.commands"
                :key="command"
                :command="command"
              />
              <p v-if="install.note" class="authoring-small authoring-muted">{{ install.note }}</p>
            </div>
            <template v-if="guide.tools[tool.id].after?.length">
              <h5>{{ guide.labels.afterInstall }}</h5>
              <ol>
                <li v-for="text in guide.tools[tool.id].after" :key="text">{{ text }}</li>
              </ol>
            </template>
            <p v-if="guide.tools[tool.id].links?.length" class="authoring-toolchain__links">
              <a
                v-for="link in guide.tools[tool.id].links"
                :key="link.url"
                href="#"
                @click.prevent="openExternalUrl(link.url)"
                >{{ link.label }}</a
              >
            </p>
          </div>
        </details>
      </li>
    </ul>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconCheckCircle, iconChevDown, iconHelp, iconWarning } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { nekoElIcon } from '@/components/common/nekoElIcon'
import AuthoringGuideCommand from '@/components/authoring/AuthoringGuideCommand.vue'
import { publishGuide } from '@/components/authoring/publishGuide'
import { TOOL_NAMES, type ToolCheck, type ToolchainPage } from '@/components/authoring/publishFlow'
import { openExternalUrl } from '@/utils/openExternal'
const CheckCircleIcon = nekoElIcon(iconCheckCircle)
const HelpIcon = nekoElIcon(iconHelp)
const WarningIcon = nekoElIcon(iconWarning)

/** Step 0: each tool with its state, and how to install it when it is missing. */
defineProps<{ page: ToolchainPage; error: string }>()
const { t, locale } = useI18n()
const guide = computed(() => publishGuide(locale.value))

function stateText(tool: ToolCheck) {
  if (tool.state === 'unknown') return t('authoring.publishStatusUnknown')
  if (tool.state === 'missing') {
    return t(tool.id === 'githubAccount' ? 'authoring.toolSignedOut' : 'authoring.toolMissing')
  }
  return tool.value ? t('authoring.toolReadyValue', { value: tool.value }) : t('authoring.toolReady')
}
</script>

<style scoped>
/* Unified hairline group list (no nested card per tool) */
.authoring-toolchain__list {
  display: flex;
  flex-direction: column;
  margin: 0;
  padding: 0;
  list-style: none;
  border-top: 1px solid var(--nk-line);
}

.authoring-toolchain__item {
  position: relative;
  border-bottom: 1px solid var(--nk-line);
}

.authoring-toolchain__item--missing::before {
  content: '';
  position: absolute;
  inset: 6px auto 6px 0;
  width: 3px;
  border-radius: 2px;
  background: var(--nk-warn);
  pointer-events: none;
}

.authoring-toolchain__summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--nk-s-2);
  padding: var(--nk-s-3) var(--nk-s-2);
  border-radius: var(--nk-r-row);
  cursor: pointer;
  list-style: none;
  user-select: none;
  transition: background-color var(--nk-t-fast) var(--nk-ease);
}

.authoring-toolchain__item--missing .authoring-toolchain__summary {
  padding-left: var(--nk-s-3);
}

.authoring-toolchain__summary::-webkit-details-marker {
  display: none;
}

/* The fold arrow: the registry's chev-down, pointing right while closed and down when open. */
.authoring-toolchain__summary > .fold-chev {
  width: 12px;
  height: 12px;
  flex-shrink: 0;
  color: var(--nk-ink-3);
  transform: rotate(-90deg);
  transition: transform var(--nk-t-base) var(--nk-ease);
}

.authoring-toolchain__item details[open] .authoring-toolchain__summary > .fold-chev {
  transform: none;
}

.authoring-toolchain__summary:hover {
  background: var(--nk-primary-soft);
}

.authoring-toolchain__summary:focus-visible {
  outline: 2px solid var(--nk-primary-ink);
  outline-offset: -2px;
}

.authoring-toolchain__icon {
  font-size: var(--nk-fs-md);
  flex-shrink: 0;
}

.authoring-toolchain__item--ok .authoring-toolchain__icon {
  color: var(--nk-ok);
}

.authoring-toolchain__item--missing .authoring-toolchain__icon {
  color: var(--nk-warn);
}

.authoring-toolchain__item--unknown .authoring-toolchain__icon {
  color: var(--nk-ink-3);
}

.authoring-toolchain__name {
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink);
}

.authoring-toolchain__sep {
  color: var(--nk-ink-3);
  user-select: none;
}

.authoring-toolchain__req {
  font: var(--nk-type-note);
  letter-spacing: var(--nk-type-note-track);
  color: var(--nk-ink-3);
}

.authoring-toolchain__req--required {
  color: var(--nk-danger);
  font-weight: 500;
}

.authoring-toolchain__state {
  margin-inline-start: auto;
  font-family: var(--nk-font-mono);
  font-size: var(--nk-fs-xs);
  letter-spacing: 0;
  color: var(--nk-ink-2);
  overflow-wrap: anywhere;
}

.authoring-toolchain__help {
  display: flex;
  flex-direction: column;
  gap: var(--nk-s-2);
  margin: 0 0 var(--nk-s-3);
  padding: var(--nk-s-3) var(--nk-s-4);
  border-radius: var(--nk-r-ctl);
  background: var(--nk-surface-sunken);
  font-size: var(--nk-fs-sm);
  line-height: 1.65;
  color: var(--nk-ink-2);
}

.authoring-toolchain__help p,
.authoring-toolchain__help ol {
  margin: 0;
}

.authoring-toolchain__help ol {
  padding-left: 1.4em;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.authoring-toolchain__help h5 {
  margin: var(--nk-s-1) 0 0;
  font-size: var(--nk-fs-sm);
  font-weight: 500;
  color: var(--nk-ink);
}

.authoring-toolchain__platform {
  font: var(--nk-type-note);
  font-weight: 500;
  color: var(--nk-ink);
}

.authoring-toolchain__install {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.authoring-toolchain__links {
  display: flex;
  flex-wrap: wrap;
  gap: var(--nk-s-4);
}

.authoring-toolchain__links a {
  color: var(--nk-primary-ink);
  font-weight: 500;
  text-decoration: none;
}

.authoring-toolchain__links a:hover {
  text-decoration: underline;
  text-underline-offset: 2px;
}

@media (prefers-reduced-motion: reduce) {
  .authoring-toolchain__summary,
  .authoring-toolchain__summary > .fold-chev {
    transition: none;
  }
}
</style>
