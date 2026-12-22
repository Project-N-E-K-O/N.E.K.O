<template>
  <!-- The Market tab's buttons in the page head: the search, the channel, the market account, the market in a browser. -->
  <!-- With no market set up there is nothing to search, pick a channel of or sign in to: the page says so. -->
  <div v-if="marketView.available" class="market-head" data-testid="market-head-actions">
    <el-input
      v-model="marketView.query"
      class="market-head__search"
      clearable
      :placeholder="w('market.search')"
      :aria-label="w('market.search')"
      data-testid="market-search"
    >
      <template #prefix><NekoIcon :icon="iconSearch" class="market-head__search-icon" /></template>
    </el-input>

    <el-select
      v-model="userPref.channel"
      class="market-head__channel select-fit"
      :style="channelFit"
      :aria-label="w('market.channel')"
      :title="t('settings.channelHint')"
      data-testid="market-channel"
    >
      <template #prefix><span class="market-head__lead">{{ w('market.channel') }}</span></template>
      <el-option value="stable" :label="t('settings.channelStable')" />
      <el-option value="beta" :label="t('settings.channelBeta')" />
    </el-select>

    <!-- The account: sign in, signed in (who, and signing out), or a sign-in being confirmed. -->
    <el-button
      v-if="marketAuth.auth_state === 'pending'"
      size="small"
      :loading="marketLogoutBusy"
      :title="t('market.authVerificationPendingLabel')"
      data-testid="market-account"
      data-account="pending"
      @click="confirmLogout"
    >
      {{ w('market.account.pending') }} · {{ w('market.account.logout') }}
    </el-button>
    <el-popover
      v-else-if="marketAuth.authenticated"
      placement="bottom-end"
      :width="300"
      trigger="click"
      popper-class="market-head__account-popper"
      @show="loadMarketAccountSummary"
    >
      <template #reference>
        <el-button size="small" :loading="marketAuthBusy" data-testid="market-account" data-account="connected" :title="t('market.accountConnected', { name: marketAuthDisplayName })">
          <i class="market-head__dot" aria-hidden="true" />
          <span class="market-head__name">{{ marketAuthDisplayName }}</span>
        </el-button>
      </template>
      <div class="market-account" v-loading="marketAccountSummaryBusy">
        <div class="market-account__who">
          <el-avatar :size="40" :src="marketAccountSummary?.profile?.avatar_url || ''">{{ marketAuthDisplayName.slice(0, 1) }}</el-avatar>
          <div class="market-account__names">
            <strong>{{ marketAccountSummary?.profile?.display_name || marketAuthDisplayName }}</strong>
            <span v-if="marketAccountSummary?.profile?.username">@{{ marketAccountSummary.profile.username }}</span>
          </div>
        </div>
        <p class="market-account__line">
          <span>{{ w('market.account.connected') }}</span>
          <template v-if="marketAuthStateMessageKey"> · {{ t(marketAuthStateMessageKey) }}</template>
          <template v-else-if="marketAccountSummary?.market">
            <template v-if="marketAccountSummary.market.member_days !== null"> · {{ t('market.accountMemberDays', { days: marketAccountSummary.market.member_days }) }}</template>
            <template v-if="marketAccountSummary.market.published_plugins !== null"> · {{ t('market.accountPublished', { count: marketAccountSummary.market.published_plugins }) }}</template>
          </template>
        </p>
        <el-button size="small" data-testid="market-logout" @click="confirmLogout">{{ w('market.account.logout') }}</el-button>
      </div>
    </el-popover>
    <el-button v-else size="small" :loading="marketAuthBusy" data-testid="market-account" data-account="signed-out" @click="startMarketLogin()">
      <NekoIcon :icon="iconUser" class="market-head__icon" />
      <span class="nk-capbox">{{ w('market.account.login') }}</span>
    </el-button>

    <button v-if="marketView.webUrl" type="button" class="nk-winbtn market-head__external" :aria-label="w('market.openInBrowser')" :title="w('market.openInBrowser')" data-testid="market-open-browser" @click="openExternalUrl(marketView.webUrl)">
      <NekoIcon :icon="iconExternal" class="market-head__external-icon" />
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import { iconExternal, iconSearch, iconUser } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { useMarketAuth } from '@/composables/useMarketAuth'
import { useUserPreferenceStore } from '@/stores/userPreference'
import { openExternalUrl } from '@/utils/openExternal'
import { selectFit } from '@/utils/selectFit'
import { loadMarketWebUrl, marketView } from './marketView'
import { usePluginConsoleWords } from './words'

const { t } = useI18n()
const { w } = usePluginConsoleWords()
const userPref = useUserPreferenceStore()
const {
  marketAuth,
  marketAuthBusy,
  marketLogoutBusy,
  marketAuthDisplayName,
  marketAuthStateMessageKey,
  marketAccountSummary,
  marketAccountSummaryBusy,
  loadMarketAuthStatus,
  loadMarketAccountSummary,
  logoutMarketAccount,
  startMarketLogin,
} = useMarketAuth()

const channelFit = computed(() => selectFit([t('settings.channelStable'), t('settings.channelBeta')]))

async function confirmLogout() {
  try {
    await ElMessageBox.confirm(t('market.logoutConfirm'), t('common.logoutConfirmTitle'), {
      confirmButtonText: t('common.confirm'), cancelButtonText: t('common.cancel'), type: 'warning',
    })
  } catch (error) {
    const action = typeof error === 'object' && error !== null && 'action' in error ? (error as { action?: unknown }).action : error
    if (action === 'cancel' || action === 'close') return
    ElMessage.error(error instanceof Error ? error.message : t('market.logoutFailed'))
    return
  }
  try {
    await logoutMarketAccount()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : t('market.logoutFailed'))
  }
}

// The account is the market's: asked for once the page found the market there.
watch(() => marketView.available, (available) => {
  if (!available) return
  if (!marketView.webUrl) void loadMarketWebUrl()
  loadMarketAuthStatus().catch(() => {})
}, { immediate: true })
</script>

<style scoped>
.market-head { display: flex; align-items: center; gap: var(--nk-s-3); min-width: 0; flex-wrap: wrap; justify-content: flex-end; }
.market-head__search { flex: 0 1 220px; min-width: 150px; }
.market-head__search-icon { width: 16px; height: 16px; color: var(--nk-ink-3); }
/* A quiet select, like the Installed tab's filter. */
.market-head__channel { min-width: 150px; flex: none; }
.market-head__channel :deep(.el-select__wrapper) { box-shadow: none; background: transparent; }
.market-head__channel :deep(.el-select__wrapper:hover),
.market-head__channel :deep(.el-select__wrapper.is-focused) { box-shadow: 0 0 0 var(--nk-stroke, 1px) var(--nk-primary) inset; background: var(--nk-surface-solid); }
.market-head__lead { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.market-head__icon { width: 14px; height: 14px; margin-inline-end: 6px; }
.market-head__dot { width: 8px; height: 8px; margin-inline-end: 8px; border-radius: 50%; background: var(--nk-dot-ok); box-shadow: 0 0 0 3px color-mix(in srgb, var(--nk-dot-ok) 22%, transparent); }
.market-head__name { max-width: 12em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 18px in a 30px button: whole pixels (17px sat on a half pixel). */
.market-head__external-icon { width: 18px; height: 18px; }
.market-head :deep(.el-button > span) { display: inline-flex; align-items: center; }
.market-account { display: flex; flex-direction: column; gap: var(--nk-s-3); align-items: flex-start; }
.market-account__who { display: flex; align-items: center; gap: var(--nk-s-3); }
.market-account__names { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.market-account__names strong { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.market-account__names span { color: var(--nk-ink-3); font: var(--nk-type-note); }
.market-account__line { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
