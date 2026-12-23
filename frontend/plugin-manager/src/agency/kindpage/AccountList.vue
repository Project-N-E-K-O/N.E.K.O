<template>
  <section class="alist">
    <header class="alist__head">
      <h2>{{ t('kinds.page.parts.accounts') }}</h2><b class="nk-num">{{ accounts.length }}</b>
      <button v-if="more" type="button" class="nk-btn nk-btn--secondary nk-btn--sm" data-testid="account-add" @click="emit('add')"><NekoIcon :icon="iconPlus" :size="15" /><span>{{ t('kinds.page.add') }}</span></button>
    </header>
    <ul class="nk-card alist__rows">
      <li v-for="each in accounts" :key="each.id" class="alist__row" :data-account="each.id" :data-state="each.state">
        <div class="alist__who">
          <span class="alist__name">{{ accountName(each, words) }}<small v-if="each.identity?.plan">{{ each.identity.plan }}</small></span>
          <span class="alist__about">{{ aboutWords(each) }}</span>
        </div>
        <span v-if="stateWords(each)" class="alist__state" :class="{ 'is-warn': each.state !== 'unknown' }"><i class="nk-status-dot" :class="{ 'nk-status-dot--warn': each.state !== 'unknown' }" />{{ stateWords(each) }}</span>
        <div v-else class="alist__meters">
          <span v-for="meter in metersOf(each)" :key="meter.id" class="alist__meter">
            <small>{{ windowWords(meter, words) }}</small><LeftBar :left="leftIn(meter)" :low="meter.status === 'warning' || meter.status === 'exceeded'" /><b class="nk-num">{{ leftIn(meter) }}%</b>
            <small class="alist__back">{{ meter.resets_at ? t('kinds.page.resets', { when: backWords(meter.resets_at, words) }) : '' }}</small>
          </span>
        </div>
        <button v-if="each.state === 'refused'" type="button" class="nk-btn nk-btn--secondary nk-btn--sm" @click="emit('act', 'remove', each)"><span>{{ t('kinds.page.seen') }}</span></button>
        <ActionMenu v-else :items="menuOf(each)" :label="t('kinds.page.menu.label')" size="sm" @select="emit('act', $event, each)" />
      </li>
    </ul>
    <p class="alist__note">{{ t('kinds.page.risk') }}</p>
  </section>
</template>

<script setup lang="ts">
import { iconEdit, iconKey, iconPlus, iconRefresh, iconTrash } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import ActionMenu from '@/components/console/ActionMenu.vue'
import LeftBar from '../components/LeftBar.vue'
import { accountName, backWords, leftIn, metersOf, windowWords } from '../summon/accounts'
import type { KindAccount } from '../summon/accounts'
import { useWords } from '../words'

/** The user's sign-ins in one kind: a line each. Signing in is done in its own program, never here. */
const props = defineProps<{ accounts: readonly KindAccount[]; more: boolean }>()
const emit = defineEmits<{ add: []; act: [what: string, account: KindAccount] }>()
const words = useWords()
const { t } = words
const aboutWords = (each: KindAccount) => [
  each.login === 'own' && each.name ? t('kinds.page.ownAccount') : each.login === 'key' ? t('kinds.page.byKey') : each.identity?.email,
  each.used_by.length ? t('kinds.account.using', { names: each.used_by.map((one) => one.name).join(t('kinds.account.and')) }) : '',
].filter(Boolean).join(' · ')
function stateWords(each: KindAccount): string {
  if (each.state === 'signing_in') return t('kinds.account.signingIn')
  if (each.state === 'needs_login') return t(each.can.sign_in ? 'kinds.account.signin' : 'kinds.page.ownSignin')
  const twin = each.state === 'refused' ? props.accounts.find((one) => one.id === each.same_as) : null
  if (each.state === 'refused') return twin ? t('kinds.page.same', { name: accountName(twin, words) }) : t('kinds.account.signin')
  return metersOf(each).length ? '' : t('kinds.account.unknown')
}
const menuOf = (each: KindAccount) => [
  ...(each.can.check ? [{ id: 'check', label: t('kinds.page.menu.check'), icon: iconRefresh }] : []),
  ...(each.can.sign_in ? [{ id: 'signin', label: t('kinds.page.menu.signin'), icon: iconKey }] : []),
  ...(each.can.rename ? [{ id: 'rename', label: t('kinds.page.menu.rename'), icon: iconEdit }] : []),
  ...(each.can.delete ? [{ id: 'remove', label: t('kinds.page.menu.remove'), icon: iconTrash, danger: true, divided: true }] : []),
]
</script>

<style scoped>
.alist__head { display: flex; align-items: center; gap: 10px; min-height: 34px; margin: 0 4px 12px; }
.alist__head h2 { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.alist__head b { color: var(--nk-ink-3); font-size: var(--nk-fs-md); font-weight: 500; }
.alist__head .nk-btn { margin-inline-start: auto; }
.alist__rows { margin: 0; padding: 4px 14px 4px 24px; list-style: none; }
.alist__row { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; align-items: center; column-gap: 18px; min-height: 80px; }
.alist__row + .alist__row { box-shadow: 0 -1px 0 color-mix(in srgb, var(--nk-line) 60%, transparent); }
.alist__who { display: grid; row-gap: 4px; min-width: 0; }
.alist__name { display: flex; align-items: baseline; gap: 10px; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); white-space: nowrap; }
.alist__name small { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.alist__about { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.alist__meters { display: grid; row-gap: 5px; --left-w: 84px; }
.alist__meter { display: grid; grid-template-columns: 44px 84px 38px 84px; align-items: center; column-gap: 10px; }
.alist__meter small { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.alist__meter small:first-child { text-align: end; }
.alist__meter b { color: var(--nk-ink); font: var(--nk-type-value); text-align: end; }
.alist__state { display: inline-flex; align-items: center; gap: 12px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.alist__state.is-warn { color: var(--nk-warn); }
.alist__state .nk-status-dot { width: 8px; height: 8px; }
.alist__note { margin: 10px 6px 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
