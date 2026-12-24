<template>
  <el-dialog v-model="open" :title="title" width="480px" append-to-body :close-on-click-modal="false">
    <form :id="formId" class="desk" @submit.prevent="go">
      <template v-if="task === 'command'">
        <p class="desk__say">{{ command!.then ? t('kinds.bring.signinThen', { then: command!.then }) : t('kinds.bring.signinHow') }}</p>
        <code class="desk__command nk-selectable" :title="command!.command">{{ command!.command }}</code>
      </template>
      <template v-else-if="task === 'remove'">
        <p class="desk__say">{{ t('kinds.desk.removeAbout') }}</p>
        <p v-if="one!.used_by.length" class="desk__heed"><NekoIcon :icon="iconInfo" :size="16" /><span>{{ n('kinds.desk.removeUsed', one!.used_by.length, { names: usersOf(one!) }) }}</span></p>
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
            <el-input v-else v-model="key[field.name]" :type="field.name === 'key' ? 'password' : 'text'" autocomplete="off" :placeholder="field.required && task === 'add' ? '' : t(task === 'key' ? 'kinds.desk.asItWas' : 'kinds.desk.optional')" />
          </label>
        </template>
        <label v-if="task !== 'key'" class="desk__field" data-field="name"><span>{{ t('kinds.desk.name') }}</span><el-input v-model="name" maxlength="60" :placeholder="t(task === 'add' && way === 'key' ? 'kinds.desk.nameHint' : 'kinds.desk.nameEmpty')" /></label>
        <section v-if="warned" class="desk__again" data-testid="account-second">
          <ul><li v-for="point in 3" :key="point"><i class="nk-star" />{{ t(`kinds.page.addSecond.points.${point - 1}`) }}</li></ul>
          <p class="desk__heed"><NekoIcon :icon="iconInfo" :size="16" /><span>{{ t('kinds.page.risk') }}</span></p>
        </section>
      </template>
      <p v-if="trouble" class="desk__trouble" role="alert" data-testid="account-trouble">{{ trouble }}</p>
    </form>
    <template #footer>
      <el-button text @click="open = false">{{ t(task === 'command' ? 'kinds.desk.later' : 'kinds.desk.cancel') }}</el-button>
      <el-button v-if="task === 'command'" round data-testid="account-copy" @click="copy">{{ t(copied ? 'kinds.bring.copied' : 'kinds.bring.copy') }}</el-button>
      <el-button :type="task === 'remove' ? 'danger' : 'primary'" native-type="submit" :form="formId" round :loading="busy" :disabled="!ready" data-testid="account-go">{{ goWord }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconInfo } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { accountName } from '../summon/accounts'
import type { AccountKey, KindAccount } from '../summon/accounts'
import { addKey, addSignIn, changeKey, checkAccount, removeAccount, renameAccount, signInAgain } from '../summon/client'
import type { SignIn } from '../summon/client'
import type { KindRow } from '../summon/kindRow'
import { refusedWords } from '../summon/refused'
import { useCopied } from '../useCopied'
import { useWords } from '../words'

/**
 * Whatever is done about one of the user's sign-ins, or to add one: one dialog, one thing at a time.
 * There is no field for a password in it: signing in is done in the program's own window. A key is
 * handed to the host and never comes back.
 */
type Task = 'add' | 'command' | 'key' | 'rename' | 'remove'
const props = defineProps<{ kind: string; ways: NonNullable<KindRow['accounts']>; accounts: readonly KindAccount[] }>()
const emit = defineEmits<{ changed: [now: KindAccount[] | KindAccount] }>()
const words = useWords()
const { t, n, has } = words
const { t: tt, te } = useI18n()
const formId = useId()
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
/** The host wants it said first, whatever was reckoned here. */
const wanted = ref(false)
/** Another of the same kind by signing in: what that does and does not do is said before it is done. */
const warned = computed(() => task.value === 'add' && way.value === 'subscription' && (wanted.value || props.accounts.some((each) => (each.login === 'subscription' && each.state !== 'refused') || (each.login === 'own' && each.state === 'ok'))))
const title = computed(() => {
  if (task.value === 'command') return t('kinds.bring.signinTitle')
  if (task.value === 'remove') return t('kinds.desk.remove', { name: accountName(one.value!, words) })
  if (task.value === 'add') return t(warned.value ? 'kinds.page.addSecond.title' : 'kinds.desk.add')
  return t(`kinds.page.menu.${task.value}`)
})
const goWord = computed(() => t(
  task.value === 'command' ? 'kinds.desk.signedIn' : task.value === 'remove' ? 'kinds.page.menu.remove'
    : task.value !== 'add' ? 'kinds.desk.save' : way.value === 'key' ? 'kinds.desk.keep' : 'kinds.page.addSecond.go',
))
/** Only what was filled in, and only what this kind takes. */
const given = computed<AccountKey>(() => Object.fromEntries(props.ways.key_fields.map((field) => [field.name, key[field.name]?.trim()]).filter(([, value]) => value)))
const ready = computed(() => {
  if (task.value === 'key') return Object.keys(given.value).length > 0
  return task.value !== 'add' || way.value === 'subscription' || props.ways.key_fields.every((field) => !field.required || given.value[field.name])
})
const usersOf = (each: KindAccount) => each.used_by.map((user) => user.name).join(t('kinds.desk.between'))

function start(what: Task, account: KindAccount | null = null) {
  task.value = what
  one.value = account
  way.value = props.ways.subscription === 'many' ? 'subscription' : 'key'
  name.value = what === 'rename' ? account!.name : ''
  for (const field of ['key', 'base_url', 'model', 'region'] as const) key[field] = ''
  trouble.value = ''
  wanted.value = false
  open.value = true
}
/** Where a window was opened there is no more to do here; where none could be, the user runs the command themselves. */
function begun(sign: SignIn) {
  emit('changed', sign.account)
  one.value = sign.account
  if (sign.window) return true
  command.value = sign
  task.value = 'command'
  return false
}
/** What the button does; true when nothing is left to do here. */
async function done(): Promise<boolean> {
  const id = one.value?.id ?? ''
  if (task.value === 'add' && way.value === 'subscription') return begun(await addSignIn(props.kind, name.value.trim(), warned.value))
  if (task.value === 'remove') {
    emit('changed', (await removeAccount(props.kind, id)).accounts)
    return true
  }
  const { account } = await (task.value === 'add' ? addKey(props.kind, name.value.trim(), given.value)
    : task.value === 'key' ? changeKey(props.kind, id, given.value)
      : task.value === 'rename' ? renameAccount(props.kind, id, name.value.trim()) : checkAccount(props.kind, id))
  emit('changed', account)
  // Told that they are signed in, and they are not: the command stays where it is.
  if (task.value === 'command' && account.state !== 'ok' && account.state !== 'refused') {
    trouble.value = t('kinds.desk.notYet')
    return false
  }
  return true
}
async function go() {
  if (busy.value || !ready.value) return
  busy.value = true
  trouble.value = ''
  try {
    if (await done()) open.value = false
  } catch (error) {
    const { code, said } = refusedWords(error, words, tt, te)
    if (code === 'account_confirm') wanted.value = true
    else trouble.value = said
  } finally {
    busy.value = false
  }
}
const { copied, copy: put } = useCopied()
const copy = () => void put(command.value!.command)
defineExpose({
  start,
  /** Signing in to one again: a window of its own, or the command for it here. */
  signIn: async (account: KindAccount) => {
    const sign = await signInAgain(props.kind, account.id)
    trouble.value = ''
    if (!begun(sign)) open.value = true
  },
})
</script>

<style scoped>
.desk { display: grid; row-gap: 16px; padding-top: 2px; }
.desk__say { margin: 0; color: var(--nk-ink); font: var(--nk-type-hint); font-size: var(--nk-fs-md); line-height: 1.7; letter-spacing: var(--nk-type-hint-track); }
.desk__command { display: block; max-height: 132px; padding: 12px 16px; overflow: auto; border-radius: var(--nk-r-ctl); background: var(--nk-surface-sunken); color: var(--nk-ink); font: 400 12px/1.7 var(--nk-font-mono); letter-spacing: 0; overflow-wrap: anywhere; }
.desk__ways { display: grid; row-gap: 2px; margin: 0 -10px 2px; }
.desk__way { display: grid; grid-template-columns: 20px minmax(0, 1fr); align-items: center; column-gap: 14px; min-height: 56px; padding: 6px 10px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; text-align: start; }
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
.desk__again .nk-star { width: 13px; height: 13px; margin-top: 6px; color: var(--nk-primary); }
.desk__heed { display: flex; align-items: center; gap: 10px; margin: 0; padding: 12px 16px; border-radius: var(--nk-r-ctl); background: var(--nk-warn-soft); color: var(--nk-warn); font: var(--nk-type-hint); line-height: 1.6; letter-spacing: var(--nk-type-hint-track); }
.desk__heed .nk-icon { flex: none; }
.desk__trouble { margin: 0; color: var(--nk-danger); font: var(--nk-type-hint); line-height: 1.6; letter-spacing: var(--nk-type-hint-track); }
</style>
