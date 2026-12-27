<template>
  <el-dialog v-model="open" :title="title" width="480px" append-to-body :close-on-click-modal="false" @opened="settle">
    <form ref="desk" class="desk" @submit.prevent="onEnter">
      <template v-if="task === 'command' || task === 'kept'">
        <template v-if="task === 'kept'"><p v-for="about in keptAbout" :key="about" class="desk__say">{{ t(about) }}</p></template>
        <p v-else class="desk__say">{{ command!.then ? t('kinds.bring.signinThen', { then: command!.then }) : t('kinds.bring.signinHow') }}</p>
        <div class="desk__run">
          <code class="desk__command nk-selectable">{{ toCopy }}</code>
          <button type="button" class="nk-winbtn desk__copy" :aria-label="t(copied ? 'kinds.bring.copied' : 'kinds.bring.copy')" :title="t(copied ? 'kinds.bring.copied' : 'kinds.bring.copy')" data-testid="account-copy" @click="copy"><NekoIcon :icon="copied ? iconCheck : iconCopy" :size="16" /></button>
        </div>
      </template>
      <template v-else-if="task === 'remove'">
        <p class="desk__say">{{ t('kinds.desk.removeAbout') }}</p>
        <p v-if="one!.used_by.length" class="desk__heed"><NekoIcon :icon="iconInfo" :size="16" /><SaidText :text="n('kinds.desk.removeUsed', one!.used_by.length, { names: usersOf(one!) })" /></p>
      </template>
      <template v-else>
        <div v-if="task === 'add' && ways.key && ways.subscription === 'many'" class="desk__ways" role="radiogroup" :aria-label="title">
          <button v-for="each in WAYS" :key="each" type="button" role="radio" class="desk__way" :aria-checked="way === each" :data-way="each" @click="way = each">
            <span class="desk__pick"><i class="nk-star" /></span><span class="desk__what"><strong>{{ t(`kinds.desk.ways.${each}`) }}</strong><small>{{ t(`kinds.desk.ways.${each}About`) }}</small></span>
          </button>
        </div>
        <template v-if="task === 'key' || (task === 'add' && way === 'key')">
          <label v-for="field in ways.key_fields" :key="field.name" class="desk__field" :data-field="field.name">
            <span>{{ t(`kinds.desk.fields.${field.name}`) }}</span>
            <el-select v-if="field.choices" v-model="key[field.name]" :aria-label="t(`kinds.desk.fields.${field.name}`)"><el-option v-for="choice in field.choices" :key="choice" :value="choice" :label="has(`kinds.desk.regions.${choice}`) ? t(`kinds.desk.regions.${choice}`) : choice" /></el-select>
            <el-input v-else v-model="key[field.name]" :show-password="field.name === 'key'" autocomplete="off" :placeholder="hintOf(field)" />
          </label>
          <p class="desk__note" data-testid="account-key-note">{{ t('kinds.desk.keyNote') }}</p>
        </template>
        <label v-if="task !== 'key'" class="desk__field" data-field="name"><span>{{ t('kinds.desk.name') }}</span><el-input v-model="name" maxlength="60" :placeholder="t(task === 'add' && way === 'key' ? 'kinds.desk.nameHint' : 'kinds.desk.nameEmpty')" /></label>
        <section v-if="warned" class="desk__again" data-testid="account-second">
          <ul><li v-for="point in 3" :key="point"><i class="desk__dot" />{{ t(`kinds.page.addSecond.points.${point - 1}`) }}</li></ul>
          <p class="desk__heed"><NekoIcon :icon="iconInfo" :size="16" /><span>{{ t('kinds.page.risk') }}</span></p>
        </section>
      </template>
      <p v-if="trouble" class="desk__trouble" role="alert" data-testid="account-trouble">{{ trouble }}</p>
      <p v-else-if="waiting" class="desk__wait" role="status" data-testid="account-wait">{{ t('kinds.desk.waiting') }}</p>
    </form>
    <template #footer>
      <el-button v-if="task !== 'kept'" ref="leave" text @click="open = false">{{ t(task === 'command' ? 'kinds.desk.later' : 'kinds.desk.cancel') }}</el-button>
      <el-button :type="task === 'remove' ? 'danger' : 'primary'" round :loading="busy" :disabled="!ready" data-testid="account-go" @click="go">{{ goWord }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { iconCheck, iconCopy, iconInfo } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import SaidText from '../components/SaidText.vue'
import { strong } from '../strong'
import { accountName } from '../summon/accounts'
import type { AccountKey, KindAccount } from '../summon/accounts'
import { addKey, addSignIn, changeKey, checkAccount, removeAccount, renameAccount, signInAgain } from '../summon/client'
import type { SignIn } from '../summon/client'
import { WAITS_MS } from './waits'
import type { KeyField, KindRow } from '../summon/kindRow'
import { refusedWords } from '../summon/refused'
import { useCopied } from '../useCopied'
import { useWords } from '../words'

/**
 * Whatever is done about one of the user's sign-ins, or to add one: one dialog, one thing at a time.
 * There is no field for a password in it: signing in is done in the program's own window. A key is
 * handed to the host and never comes back. `kept`: one was removed, and what was put aside of its
 * sessions was not: where that is.
 */
type Task = 'add' | 'command' | 'key' | 'rename' | 'remove' | 'kept'
const props = defineProps<{ kind: string; ways: NonNullable<KindRow['accounts']>; accounts: readonly KindAccount[] }>()
/** `stale`: something was changed, and what is there now is to be read. */
const emit = defineEmits<{ changed: [now: KindAccount[] | KindAccount]; stale: [] }>()
const words = useWords()
const { t, n, has } = words
const { t: tt, te } = useI18n()
const WAYS = ['subscription', 'key'] as const
const open = ref(false)
const task = ref<Task>('add')
const one = ref<KindAccount | null>(null)
const way = ref<(typeof WAYS)[number]>('subscription')
const name = ref('')
const key = reactive<AccountKey>({})
const busy = ref(false)
const trouble = ref('')
const command = ref<Pick<SignIn, 'command' | 'then'> | null>(null)
const kept = ref<readonly string[]>([])
/** That it is there, or that all of it is once the host has started again; and that not all of the rest could be deleted. */
const keptAbout = ref<readonly string[]>([])
const UNDELETED = 'kinds.desk.undeletedAbout'
/** What is to be copied: the command, or where the folders are. */
const toCopy = computed(() => (task.value === 'kept' ? kept.value.join('\n') : command.value?.command ?? ''))
/** The host wants it said first, whatever was reckoned here. */
const wanted = ref(false)
/** Another of the same kind by signing in: what that does and does not do is said before it is done. */
const warned = computed(() => task.value === 'add' && way.value === 'subscription' && (wanted.value || props.accounts.some((each) => (each.login === 'subscription' && each.state !== 'refused') || (each.login === 'own' && each.state === 'ok'))))
const title = computed(() => {
  if (task.value === 'command') return t('kinds.bring.signinTitle')
  if (task.value === 'kept') return t(keptAbout.value.includes(UNDELETED) ? 'kinds.desk.undeleted' : 'kinds.desk.removed')
  if (task.value === 'remove') return t('kinds.desk.remove', { name: accountName(one.value!, words) })
  if (task.value === 'add') return t('kinds.desk.add')
  return t(`kinds.page.menu.${task.value}`)
})
const goWord = computed(() => t(
  task.value === 'command' ? 'kinds.desk.signedIn' : task.value === 'kept' ? 'kinds.page.seen' : task.value === 'remove' ? 'kinds.page.menu.remove'
    : task.value !== 'add' ? 'kinds.desk.save' : way.value === 'key' ? 'kinds.desk.keep' : 'kinds.page.addSecond.go',
))
/** Only what was filled in, and only what this kind takes. */
const given = computed<AccountKey>(() => Object.fromEntries(props.ways.key_fields.map((field) => [field.name, key[field.name]?.trim()]).filter(([, value]) => value)))
const ready = computed(() => {
  if (task.value === 'key') return Object.keys(given.value).length > 0
  return task.value !== 'add' || way.value === 'subscription' || props.ways.key_fields.every((field) => !field.required || given.value[field.name])
})
const usersOf = (each: KindAccount) => each.used_by.map((user) => strong(user.name)).join(t('kinds.desk.between'))

/** Whichever was begun last has the dialog: what comes of an earlier one changes nothing here. */
let turn = 0
/** A program that reads what was said with one has to end before that one is changed, and that may take minutes: said once it lasts. */
const waiting = ref(false)
let patience: ReturnType<typeof setTimeout> | undefined
function rest() {
  clearTimeout(patience)
  busy.value = waiting.value = false
}
// Gone from the page is put away as well.
onBeforeUnmount(() => { anew() })
function anew(): () => boolean {
  rest()
  const mine = ++turn
  return () => mine !== turn
}
watch(open, (is) => { if (!is) anew() }, { flush: 'sync' })
function start(what: Task, account: KindAccount | null = null) {
  anew()
  task.value = what
  one.value = account
  way.value = props.ways.subscription === 'many' ? 'subscription' : 'key'
  name.value = what === 'rename' ? account!.name : ''
  for (const field of ['key', 'base_url', 'model', 'region'] as const) key[field] = ''
  trouble.value = ''
  wanted.value = false
  open.value = true
}
/** What came of it, for the page. Of one that was put away the answer may be older than what was done since: that is read, then. */
const tell = (now: KindAccount[] | KindAccount, isOver: () => boolean) => { if (isOver()) emit('stale'); else emit('changed', now) }
/** Where a window was opened there is no more to do here; where none could be, the user runs the command themselves. */
function begun(sign: SignIn, isOver: () => boolean) {
  tell(sign.account, isOver)
  if (sign.window || isOver()) return true
  one.value = sign.account
  command.value = sign
  task.value = 'command'
  return false
}
/** What the button does; true when nothing is left to do here. */
async function done(isOver: () => boolean): Promise<boolean> {
  const id = one.value?.id ?? ''
  const what = task.value
  if (task.value === 'add' && way.value === 'subscription') return begun(await addSignIn(props.kind, name.value.trim(), warned.value), isOver)
  if (task.value === 'remove') {
    const left = await removeAccount(props.kind, id)
    tell(left.accounts, isOver)
    // Theirs, and nowhere else perhaps; or their sign-in, which was said to be deleted: where it is has to be told, also to whoever put this away.
    const about = [...(left.kept?.length ? [left.kept_later ? 'kinds.desk.keptLater' : 'kinds.desk.kept'] : []), ...(left.undeleted ? [UNDELETED] : [])]
    const where = [...(left.kept ?? []), ...(left.undeleted ? [left.undeleted] : [])]
    if (!about.length) return true
    if (isOver()) ElMessage({ message: [...about.map((each) => t(each)), ...where].join(' '), duration: 0, showClose: true })
    else [kept.value, keptAbout.value, task.value] = [where, about, 'kept']
    return isOver()
  }
  const { account } = await (task.value === 'add' ? addKey(props.kind, name.value.trim(), given.value)
    : task.value === 'key' ? changeKey(props.kind, id, given.value)
      : task.value === 'rename' ? renameAccount(props.kind, id, name.value.trim()) : checkAccount(props.kind, id))
  tell(account, isOver)
  if (what !== 'command' || isOver()) return true
  // Many a program does not say who is signed in: it can be worked with all the same.
  if (account.state === 'unknown') ElMessage.info(t('kinds.desk.unanswered'))
  // Told that they are signed in, and they are not: the command stays where it is.
  if (account.state === 'needs_login' || account.state === 'signing_in') {
    trouble.value = t(account.code === 'account_other_person' ? 'kinds.page.otherPerson' : 'kinds.desk.notYet')
    return false
  }
  return true
}
async function go() {
  if (busy.value || !ready.value) return
  if (task.value === 'kept') return void (open.value = false)
  const what = task.value
  const isOver = anew()
  busy.value = true
  if (what === 'remove' || what === 'key') patience = setTimeout(() => { waiting.value = true }, WAITS_MS)
  trouble.value = ''
  try {
    if (await done(isOver) && !isOver()) open.value = false
  } catch (error) {
    const { code, said } = refusedWords(error, words, tt, te)
    // It was put away before that was known: what the user asked for was not done all the same.
    if (isOver()) return void (what !== 'command' && code !== 'account_confirm' && ElMessage.error(said))
    if (code === 'account_confirm') wanted.value = true
    else trouble.value = said
  } finally {
    if (!isOver()) rest()
  }
}
const desk = ref<HTMLFormElement | null>(null)
const leave = ref<{ ref?: HTMLButtonElement } | null>(null)
/**
 * The menu this was opened from takes the keys back as it closes. Once the dialog stands they go to what is to be
 * filled in, or picked, or copied; where there is nothing of the kind, to the button that leaves things as they are.
 */
function settle() {
  if (desk.value?.contains(document.activeElement)) return
  const first = ['[role="radio"][aria-checked="true"]', 'input', '[data-testid="account-copy"]'].map((each) => desk.value?.querySelector<HTMLElement>(each)).find(Boolean)
  ;(first ?? leave.value?.ref)?.focus({ preventScroll: true })
}
/** What a sign-in does and does not do is agreed to with the button, and one is removed with it: an Enter does neither. */
const onEnter = () => { if (task.value === 'rename' || task.value === 'key') void go() }
/** Before a field is filled in: nothing of one that has to be, when it is needed of the address. */
const hintOf = (field: KeyField) => (task.value === 'key' ? t('kinds.desk.asItWas') : field.required ? '' : t(field.name === 'base_url' ? 'kinds.desk.urlHint' : 'kinds.desk.optional'))
const { copied, copy: put } = useCopied()
const copy = () => void put(toCopy.value)
defineExpose({
  start,
  /** Signing in to one again: a window of its own, or the command for it here. */
  signIn: async (account: KindAccount) => {
    const isOver = anew()
    const sign = await signInAgain(props.kind, account.id)
    if (begun(sign, isOver)) return
    trouble.value = ''
    open.value = true
  },
})
</script>

<style scoped>
.desk { display: grid; row-gap: 16px; padding-top: 2px; }
.desk__say { margin: 0; color: var(--nk-ink); font: var(--nk-type-hint); font-size: var(--nk-fs-md); line-height: 1.7; letter-spacing: var(--nk-type-hint-track); }
.desk__wait { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); line-height: 1.6; letter-spacing: var(--nk-type-hint-track); }
.desk__run { position: relative; }
.desk__copy { position: absolute; inset-block-start: 6px; inset-inline-end: 6px; }
.desk__command { display: block; max-height: 132px; padding: 12px 48px 12px 16px; overflow: auto; border-radius: var(--nk-r-ctl); background: var(--nk-surface-sunken); color: var(--nk-ink); font: 400 12px/1.7 var(--nk-font-mono); letter-spacing: 0; overflow-wrap: anywhere; }
.desk__ways { display: grid; row-gap: 4px; }
.desk__way { display: grid; grid-template-columns: 20px minmax(0, 1fr); align-items: center; column-gap: 14px; min-height: 56px; padding: 6px 14px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; text-align: start; }
.desk__way:hover { background: var(--nk-primary-soft); }
.desk__way:focus-visible { outline: 2px solid var(--nk-primary-ink); outline-offset: -2px; }
.desk__way[aria-checked="true"] { background: color-mix(in srgb, var(--nk-primary) 8%, transparent); }
.desk__pick { display: grid; place-items: center; width: 20px; height: 20px; border-radius: 50%; box-shadow: inset 0 0 0 1.5px var(--nk-line-strong); color: transparent; }
.desk__pick .nk-star { width: 11px; height: 11px; }
[aria-checked="true"] > .desk__pick { background: var(--nk-lit); box-shadow: var(--nk-lit-glow); color: var(--nk-on-lit); }
.desk__what { display: grid; row-gap: 3px; }
.desk__what strong { color: var(--nk-ink); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.desk__what small { color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.desk__field { display: grid; grid-template-columns: 96px minmax(0, 1fr); align-items: center; column-gap: 16px; color: var(--nk-ink-2); font: var(--nk-type-row); letter-spacing: var(--nk-type-row-track); }
.desk__field :deep(.el-input__inner) { text-overflow: ellipsis; }
.desk__again { display: grid; row-gap: 16px; margin-top: 4px; }
.desk__again ul { display: grid; row-gap: 10px; margin: 0; padding: 0; list-style: none; }
.desk__again li { display: grid; grid-template-columns: 14px minmax(0, 1fr); column-gap: 14px; align-items: start; color: var(--nk-ink); font: var(--nk-fw-text) var(--nk-fs-md)/1.6 var(--nk-font); letter-spacing: calc(var(--nk-ls) * .04em); }
.desk__dot { width: 5px; height: 5px; margin: 10px 4px 0; border-radius: 50%; background: var(--nk-ink-3); }
.desk__heed { display: flex; align-items: center; gap: 10px; margin: 0; padding: 12px 16px; border-radius: var(--nk-r-ctl); background: var(--nk-warn-soft); color: var(--nk-warn); font: var(--nk-type-hint); line-height: 1.6; letter-spacing: var(--nk-type-hint-track); }
.desk__heed .nk-icon { flex: none; }
.desk__note { margin: -4px 0 0; padding-inline-start: 112px; color: var(--nk-ink-2); font: var(--nk-type-note); line-height: 1.6; letter-spacing: var(--nk-type-note-track); }
.desk__trouble { margin: 0; color: var(--nk-danger); font: var(--nk-type-hint); line-height: 1.6; letter-spacing: var(--nk-type-hint-track); }
</style>
