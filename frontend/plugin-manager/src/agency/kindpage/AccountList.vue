<template>
  <section class="alist">
    <header class="alist__head">
      <h2>{{ t('kinds.page.parts.accounts') }}</h2><b class="nk-num">{{ accounts.filter((each) => each.login !== 'host').length }}</b><small v-if="aside">{{ aside }}</small>
      <button v-if="ways.subscription === 'many' || ways.key" type="button" class="nk-btn nk-btn--secondary nk-btn--sm" data-testid="account-add" @click="emit('add')"><NekoIcon :icon="iconPlus" :size="15" /><span>{{ t('kinds.page.add') }}</span></button>
    </header>
    <div class="nk-card alist__card">
    <div v-if="accounts.some((each) => !stateWords(each) && metersOf(each).length)" class="alist__cols" aria-hidden="true"><span>{{ t('kinds.page.left') }}</span></div>
    <ul class="alist__rows">
      <li v-for="each in accounts" :key="each.id" class="alist__row" :class="{ 'is-off': hostAmiss(each) }" :data-account="each.id" :data-state="each.state">
        <div class="alist__who">
          <span class="alist__name"><span :title="accountName(each, words)">{{ accountName(each, words) }}</span><small v-if="each.identity?.plan || each.model" :title="each.model ?? undefined">{{ each.identity?.plan ?? each.model }}</small></span>
          <span class="alist__about">{{ aboutWords(each) }}</span>
        </div>
        <span v-if="asking.has(each.id) || waiting.has(each.id)" class="alist__state" role="status">{{ t(asking.has(each.id) ? 'kinds.page.asking' : 'kinds.page.waiting') }}</span>
        <span v-else-if="stateWords(each)" class="alist__state" :class="{ 'is-warn': isAmiss(each) }"><i class="nk-status-dot" :class="{ 'nk-status-dot--warn': isAmiss(each), 'nk-status-dot--ok': each.state === 'ok' && usable(each) }" />{{ stateWords(each) }}<button v-if="each.code === 'account_unconfirmed' && each.can.check" type="button" class="nk-btn nk-btn--secondary nk-btn--sm" data-testid="account-check" @click="emit('act', 'check', each)"><span>{{ t('kinds.page.menu.check') }}</span></button></span>
        <div v-else class="alist__meters">
          <span v-for="meter in metersOf(each)" :key="meter.of + meter.id" class="alist__meter">
            <small>{{ windowWords(meter, words) }}</small><LeftBar :left="leftIn(meter)" :low="isNearly(meter)" /><b class="nk-num">{{ leftIn(meter) }}%</b>
            <small class="alist__back">{{ meter.resets_at ? t('kinds.page.resets', { when: backWords(meter.resets_at, words) }) : '' }}</small>
          </span>
        </div>
        <button v-if="each.state === 'refused'" type="button" class="nk-btn nk-btn--secondary nk-btn--sm" @click="emit('act', 'remove', each)"><span>{{ t('kinds.page.seen') }}</span></button>
        <ActionMenu v-else-if="menuOf(each).length" :class="{ alist__wait: asking.has(each.id) || waiting.has(each.id) }" :items="menuOf(each)" :label="t('kinds.page.menu.label')" size="sm" @select="emit('act', $event, each)" />
        <!-- Nothing can be done with it here: what is said of it stands where it does in the other lines. -->
        <span v-else class="alist__none" />
      </li>
    </ul>
    </div>
    <p class="alist__note"><NekoIcon :icon="iconInfo" :size="15" /><span>{{ t('kinds.page.risk') }}</span></p>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { iconEdit, iconInfo, iconKey, iconPlus, iconRefresh, iconTrash } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import ActionMenu from '@/components/console/ActionMenu.vue'
import LeftBar from '../components/LeftBar.vue'
import { accountName, backWords, hostAmiss, isNearly, leftIn, metersOf, spentUntil, usable, usingWords, windowWords } from '../summon/accounts'
import type { KindAccount } from '../summon/accounts'
import type { KindRow } from '../summon/kindRow'
import { useWords } from '../words'

/** The user's sign-ins in one kind: a line each. Signing in is done in its own program, never here. */
const props = defineProps<{ accounts: readonly KindAccount[]; ways: NonNullable<KindRow['accounts']>; /** Those whose program is being asked just now. */ asking: ReadonlySet<string>; /** Those that wait for a program to end before they are changed. */ waiting: ReadonlySet<string> }>()
const emit = defineEmits<{ add: []; act: [what: string, account: KindAccount] }>()
const words = useWords()
const { t } = words
/** What cannot be had of this kind, said once and not on every line. */
const aside = computed(() => [props.ways.quota === 'none' && t('kinds.account.noQuota'), props.ways.subscription === 'own_only' && t('kinds.page.ownOnly')].filter(Boolean).join(' · '))
const aboutWords = (each: KindAccount) => [
  each.login === 'host' ? !hostAmiss(each) && t('kinds.page.hostAbout') : each.login === 'own' && each.name ? t('kinds.page.ownAccount') : each.login === 'key' ? t('kinds.page.byKey') : each.identity?.email,
  usingWords(each, words),
].filter(Boolean).join(' · ')
function stateWords(each: KindAccount): string {
  if (each.login === 'host') return hostAmiss(each) ? t(`trouble.why.${each.code}`) : t('kinds.page.hostReady')
  const spent = spentUntil(each)
  if (spent && each.state === 'ok') return spent.at ? t('kinds.account.out', { when: backWords(spent.at, words) }) : t('kinds.account.outNow')
  if (each.state === 'signing_in') return t('kinds.account.signingIn')
  if (each.state === 'needs_login' && each.code === 'account_other_person') return t('kinds.page.otherPerson')
  // Signed in to again a moment ago: to say that it has to be would be wrong.
  if (each.state === 'needs_login' && each.code === 'account_unconfirmed') return t('kinds.page.unconfirmed')
  if (each.state === 'needs_login' && each.login === 'key') return t('kinds.page.badKey')
  if (each.state === 'needs_login') return t(each.can.sign_in ? 'kinds.account.signin' : 'kinds.page.ownSignin')
  const twin = each.state === 'refused' ? props.accounts.find((one) => one.id === each.same_as) : null
  if (each.state === 'refused') return twin ? t('kinds.page.same', { name: accountName(twin, words) }) : t('kinds.account.signin')
  // One with a key cannot be asked, so there is nothing to say of it.
  if (each.login === 'key' || metersOf(each).length) return ''
  return t(each.state === 'ok' ? 'kinds.account.signedIn' : 'kinds.account.unknown')
}
/** Something for the user to do; not asked yet, or used up for now, is none. */
const isAmiss = (each: KindAccount) => each.state !== 'unknown' && each.state !== 'ok'
const menuOf = (each: KindAccount) => [
  ...(each.can.check ? [{ id: 'check', label: t('kinds.page.menu.check'), icon: iconRefresh }] : []),
  ...(each.can.sign_in ? [each.login === 'key' ? { id: 'key', label: t('kinds.page.menu.key'), icon: iconKey } : { id: 'signin', label: t('kinds.page.menu.signin'), icon: iconKey }] : []),
  ...(each.can.rename ? [{ id: 'rename', label: t('kinds.page.menu.rename'), icon: iconEdit }] : []),
  ...(each.can.delete ? [{ id: 'remove', label: t('kinds.page.menu.remove'), icon: iconTrash, danger: true, divided: true }] : []),
]
</script>

<style scoped>
.alist__head { display: flex; align-items: center; gap: 10px; min-height: 34px; margin: 0 4px 12px; }
.alist__head h2 { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.alist__head b { color: var(--nk-ink-3); font-size: var(--nk-fs-md); font-weight: 500; }
.alist__head small { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.alist__head .nk-btn { flex: none; margin-inline-start: auto; }
.alist__card { padding: 6px 14px 4px 24px; }
.alist__rows { margin: 0; padding: 0; list-style: none; }
/* Above the numbers, once: that they are what is left, not what was used. */
.alist__cols { display: flex; justify-content: flex-end; height: 22px; margin-top: 4px; padding-inline-end: calc(28px + 18px + 84px + 10px); color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); line-height: 22px; }
.alist__row { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; align-items: center; column-gap: 18px; min-height: 80px; }
.alist__row + .alist__row { box-shadow: 0 -1px 0 color-mix(in srgb, var(--nk-line) 60%, transparent); }
.alist__who { display: grid; row-gap: 4px; min-width: 0; }
.alist__name { display: flex; align-items: baseline; min-width: 0; gap: 10px; color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); white-space: nowrap; }
.alist__name > span { min-width: 3em; overflow: hidden; text-overflow: ellipsis; }
.alist__name small { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.alist__about { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.alist__name small[title] { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.is-off .alist__name { color: var(--nk-ink-3); }
.alist__meters { display: grid; row-gap: 5px; --left-w: 84px; }
.alist__meter { display: grid; grid-template-columns: 44px 84px 38px 84px; align-items: center; column-gap: 10px; }
.alist__meter small { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); white-space: nowrap; }
.alist__meter small:first-child { text-align: end; }
.alist__meter b { color: var(--nk-ink); font: var(--nk-type-value); text-align: end; }
.alist__state { display: inline-flex; align-items: center; gap: 12px; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.alist__wait { visibility: hidden; }
.alist__none { width: 28px; }
.alist__state.is-warn { color: var(--nk-warn); }
/* Why the model set up with us is none it can use is a sentence, and not a word as in the other lines: it has a line of its own, under what it is of. */
.alist__row.is-off { grid-template-columns: minmax(0, 1fr) auto; align-content: center; row-gap: 5px; }
.is-off .alist__state { grid-area: 2 / 1 / auto / -1; gap: 11px; padding-inline-start: 4px; }
.is-off .alist__none { grid-area: 1 / 2; }
.alist__state .nk-status-dot { width: 8px; height: 8px; }
.alist__note { display: flex; align-items: center; gap: 9px; margin: 24px 6px 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
