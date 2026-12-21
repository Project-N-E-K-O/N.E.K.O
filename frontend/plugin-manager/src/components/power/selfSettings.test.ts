// @vitest-environment happy-dom
import ElementPlus from 'element-plus'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, markRaw, nextTick, reactive } from 'vue'
import type { Component } from 'vue'
import { createI18n } from 'vue-i18n'
import type { BoardAsk } from '@/api/console'
import type { SettingChange } from '@/api/selfSettings'
import powerEn from '@/i18n/power/en-US'
import powerZhCN from '@/i18n/power/zh-CN'
import powerZhTW from '@/i18n/power/zh-TW'
import powerJa from '@/i18n/power/ja'
import powerKo from '@/i18n/power/ko'
import powerRu from '@/i18n/power/ru'
import powerEs from '@/i18n/power/es'
import powerPt from '@/i18n/power/pt'
import AskBox from './AskBox.vue'
import SettingChangesTab from './SettingChangesTab.vue'
import ColonyAsk from './colony/ColonyAsk.vue'
import {
  askFacts,
  askLines,
  askOptions,
  askShape,
  blocksBubbleQuickApprove,
  describeAnswerError,
  settingChangeOf,
  settingConflictText,
  settingKeyLabel,
} from './ask'

const selfSettingsApi = vi.hoisted(() => ({
  listSettingChanges: vi.fn(),
  listConsoleQuestions: vi.fn(),
  rollbackSettingChange: vi.fn(),
  retryBackupCleanup: vi.fn(),
}))

vi.mock('@/api/selfSettings', async () => {
  const actual = await vi.importActual<typeof import('@/api/selfSettings')>('@/api/selfSettings')
  return {
    ...actual,
    listSettingChanges: selfSettingsApi.listSettingChanges,
    listConsoleQuestions: selfSettingsApi.listConsoleQuestions,
    rollbackSettingChange: selfSettingsApi.rollbackSettingChange,
    retryBackupCleanup: selfSettingsApi.retryBackupCleanup,
  }
})

const consoleApi = vi.hoisted(() => ({
  answerCommission: vi.fn(),
  getRuntime: vi.fn(async () => ({
    dsh: {
      version: '0.2.1', supported: true, installed: false, downloading: false,
      last_error: null, last_error_code: null, preference: 'builtin', sessions: 0,
    },
    plugins: [],
    default: 'builtin',
    runtimes: [],
  })),
  consoleErrorCode: (error: unknown) => {
    const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
    return detail && typeof detail === 'object' && typeof (detail as { code?: unknown }).code === 'string'
      ? (detail as { code: string }).code
      : null
  },
}))

vi.mock('@/api/console', () => consoleApi)

const routeState = vi.hoisted(() => ({
  query: {} as Record<string, string>,
}))
const routerReplace = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({
  useRoute: () => routeState,
  useRouter: () => ({ replace: routerReplace }),
}))


const NativeMutationObserver = globalThis.MutationObserver
let cleanups: Array<() => void> = []

async function flush() {
  for (let i = 0; i < 8; i++) {
    await Promise.resolve()
    await nextTick()
  }
}

async function mount(component: Component, props: Record<string, unknown> = {}, locale: 'en-US' | 'zh-CN' = 'en-US') {
  const container = document.createElement('div')
  document.body.appendChild(container)
  const state = reactive({ props })
  const app = createApp({ render: () => h(component, state.props) })
  app.use(ElementPlus)
  app.use(createI18n({
    legacy: false,
    locale,
    messages: {
      'en-US': { common: { cancel: 'Cancel' }, power: powerEn },
      'zh-CN': { common: { cancel: '取消' }, power: powerZhCN },
    },
  }))
  app.mount(container)
  cleanups.push(() => {
    app.unmount()
    container.remove()
  })
  await flush()
  return { container, state }
}

async function click(element: Element | null | undefined) {
  expect(element).toBeTruthy()
  ;(element as HTMLElement).click()
  await flush()
}

const i18nEn = createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { power: powerEn } } }).global

beforeEach(() => {
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) {
      super(callback)
      markRaw(this)
    }
  })
  vi.clearAllMocks()
  selfSettingsApi.listConsoleQuestions.mockResolvedValue({ questions: [] })
  consoleApi.answerCommission.mockResolvedValue({ success: true })
  routeState.query = {}
})

afterEach(() => {
  cleanups.forEach(done => done())
  cleanups = []
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

describe('ask.ts setting_change helpers', () => {
  it('parses detail.setting_change cleanly and hides it from generic askFacts', () => {
    const detail = {
      setting_change: {
        setting_key: 'character.persona_preset',
        risk: 'persona',
        via: 'tool',
        target_name: 'Lanlan',
        restarts_session: true,
        clears_recent_history: true,
        conflict_warnings: [
          { code: 'custom_prompt_conflicts_with_preset', ui_location_id: 'character_editor' },
          'independent_asr_disabled',
        ],
        diffs: [
          { field: 'persona_preset', before: null, after: 'tsundere' },
          { field: '', before: 'ignored', after: 'ignored' },
        ],
      },
      extra: 'kept',
    }

    const parsed = settingChangeOf(detail)
    expect(parsed).toEqual({
      setting_key: 'character.persona_preset',
      risk: 'persona',
      via: 'tool',
      target_name: 'Lanlan',
      restarts_session: true,
      clears_recent_history: true,
      conflict_warnings: [
        { code: 'custom_prompt_conflicts_with_preset', ui_location_id: 'character_editor' },
        { code: 'independent_asr_disabled', ui_location_id: '' },
      ],
      diffs: [{ field: 'persona_preset', before: null, after: 'tsundere' }],
    })
    expect(settingChangeOf(undefined)).toBeNull()
    expect(settingChangeOf({ setting_change: 'not-an-object' })).toBeNull()

    const facts = askFacts({ category: 'self_persona', detail }, i18nEn.t, i18nEn.te)
    expect(facts.map(f => f.name)).toEqual(['extra'])
  })

  it('resolves category names, setting labels, conflict messages, and choices/options', () => {
    expect(askLines({ category: 'self_setting' }, i18nEn.t, i18nEn.te)).toEqual([powerEn.ask.categories.self_setting])
    expect(askLines({ category: 'self_persona' }, i18nEn.t, i18nEn.te)).toEqual([powerEn.ask.categories.self_persona])
    expect(settingKeyLabel('proactive.mode', i18nEn.t, i18nEn.te)).toBe(powerEn.settings.keys.proactive_mode)
    expect(settingKeyLabel('character.voice_id', i18nEn.t, i18nEn.te)).toBe(powerEn.settings.keys.character_voice_id)

    const c1 = settingConflictText({ code: 'privacy_mode_blocks_vision', ui_location_id: 'privacy' }, i18nEn.t, i18nEn.te)
    expect(c1).toContain(powerEn.settings.uiLocations.privacy)
    const c2 = settingConflictText({ code: 'proactive_main_switch_off', ui_location_id: '' }, i18nEn.t, i18nEn.te)
    expect(c2).toBe(powerEn.settings.conflicts.proactive_main_switch_off)
    expect(c2).not.toBe('proactive_main_switch_off')

    const withChoices = { kind: 'permission', choices: ['once', 'deny'] } as unknown as BoardAsk
    expect(askOptions(withChoices)).toEqual(['once', 'deny'])
    expect(askShape(withChoices)).toBe('permission')

    expect(describeAnswerError({ response: { status: 409, data: { detail: { code: 'setting_drifted' } } } }, i18nEn.t, i18nEn.te))
      .toBe(powerEn.errors.setting_drifted)
  })

  it('computes the bubble quick-approve blocking rules accurately', () => {
    expect(blocksBubbleQuickApprove({
      category: 'self_persona',
      detail: {
        setting_change: {
          setting_key: 'user.profile', risk: 'persona', restarts_session: false, clears_recent_history: false,
          conflict_warnings: [], diffs: [{ field: 'hobby', before: '', after: 'music' }],
        },
      },
    })).toBe(true)

    expect(blocksBubbleQuickApprove({
      category: 'self_setting',
      detail: {
        setting_change: {
          setting_key: 'character.voice_id', risk: 'medium', restarts_session: true, clears_recent_history: false,
          conflict_warnings: [], diffs: [{ field: 'voice_id', before: 'a', after: 'b' }],
        },
      },
    })).toBe(true)

    expect(blocksBubbleQuickApprove({
      category: 'self_setting',
      detail: {
        setting_change: {
          setting_key: 'character.language_preference', risk: 'medium', restarts_session: false, clears_recent_history: true,
          conflict_warnings: [], diffs: [{ field: 'language_preference', before: 'zh', after: 'en' }],
        },
      },
    })).toBe(true)

    expect(blocksBubbleQuickApprove({
      category: 'self_setting',
      detail: {
        setting_change: {
          setting_key: 'independentAsrProviderPreference', risk: 'medium', restarts_session: false, clears_recent_history: false,
          conflict_warnings: [{ code: 'independent_asr_disabled', ui_location_id: '' }],
          diffs: [{ field: 'independentAsrProviderPreference', before: 'auto', after: 'faster_whisper' }],
        },
      },
    })).toBe(true)

    expect(blocksBubbleQuickApprove({
      category: 'self_setting',
      detail: {
        setting_change: {
          setting_key: 'autoMemoryRecallEnabled', risk: 'medium', restarts_session: false, clears_recent_history: false,
          conflict_warnings: [], diffs: [{ field: 'autoMemoryRecallEnabled', before: false, after: true }],
        },
      },
    })).toBe(false)
  })
})

describe('AskBox.vue setting_change rendering and safety guards', () => {
  it('renders warning banners, default-expanded diffs, and hides always choice', async () => {
    const answers: unknown[] = []
    const ask: BoardAsk = {
      id: 'q-setting-1',
      kind: 'permission',
      category: 'self_persona',
      question: 'Switch persona preset to Tsundere?',
      options: ['always', 'session', 'once', 'deny'],
      detail: {
        setting_change: {
          setting_key: 'character.persona_preset',
          risk: 'persona',
          via: 'sidecar',
          target_name: 'Lanlan',
          restarts_session: true,
          clears_recent_history: true,
          conflict_warnings: [{ code: 'custom_prompt_conflicts_with_preset', ui_location_id: 'character_editor' }],
          diffs: [{ field: 'persona_preset', before: null, after: 'tsundere\nline2' }],
        },
      },
    }

    const { container } = await mount(AskBox, {
      ask,
      busy: '',
      onAnswer: (given: unknown) => answers.push(given),
    })

    const conflictAlert = container.querySelector('[data-testid="ask-setting-conflict"]')
    expect(conflictAlert?.getAttribute('data-conflict-code')).toBe('custom_prompt_conflicts_with_preset')
    expect(conflictAlert?.textContent).toContain(powerEn.settings.uiLocations.character_editor)
    expect(container.querySelector('[data-testid="ask-setting-restarts-session"]')).toBeTruthy()
    expect(container.querySelector('[data-testid="ask-setting-clears-history"]')).toBeTruthy()

    const diffs = container.querySelector('[data-testid="ask-setting-diffs"]') as HTMLDetailsElement | null
    expect(diffs).toBeTruthy()
    expect(diffs!.open).toBe(true)
    expect(container.querySelector('[data-testid="ask-setting-diff-before"]')?.textContent).toBe('Default')
    expect(container.querySelector('[data-testid="ask-setting-diff-after"]')?.textContent).toBe('tsundere\nline2')
    // Structured AskBox uses the self-settings heading and omits duplicate raw question text above the card.
    expect(container.querySelector('strong')?.textContent).toBe(powerEn.ask.categories.self_persona)
    expect(container.querySelector('[data-testid="familiar-asked"]')).toBeNull()

    // Never show `always` choice on self_setting / self_persona cards.
    const choices = [...container.querySelectorAll('[data-choice]')].map(el => el.getAttribute('data-choice'))
    expect(choices).toEqual(['once', 'deny'])

    const onceBtn = container.querySelector('[data-choice="once"]') as HTMLButtonElement
    expect(onceBtn.disabled).toBe(false)
    await click(onceBtn)
    expect(answers).toEqual([{ choice: 'once', note: undefined }])
  })

  it.each([['male', '病弱弟弟', '优雅全能管家'], ['female', '病弱妹妹', '优雅全能管家'], [undefined, '病弱妹妹', '优雅全能管家']])(
    'names a preset the way a %s character has it, on the card and in the history', async (target_gender, name, sameForBoth) => {
      const values = { before: 'elegant_butler', after: 'frail_younger_sister' }
      const ask: BoardAsk = {
        id: 'q-preset-name', kind: 'permission', category: 'self_persona', question: '?', options: ['once', 'deny'],
        detail: { setting_change: {
          setting_key: 'character.persona_preset', risk: 'persona', target_name: 'Lanlan', target_gender,
          diffs: [{ field: 'character.persona_preset', ...values }],
        } },
      }
      const card = await mount(AskBox, { ask, busy: '' }, 'zh-CN')
      expect(card.container.querySelector('[data-testid="ask-setting-diff-before"]')?.textContent).toBe(sameForBoth)
      expect(card.container.querySelector('[data-testid="ask-setting-diff-after"]')?.textContent).toBe(name)

      selfSettingsApi.listSettingChanges.mockResolvedValue({ success: true, changes: [{
        change_id: 'chg-preset-name', lanlan_name: 'Lanlan', target_gender, setting_key: 'character.persona_preset',
        target_scope: 'character:Lanlan', risk: 'persona', via: 'tool', old_value: values.before, new_value: values.after,
        restarts_session: true, clears_recent_history: true, status: 'applied', reverted_by_change_id: null, created_at: 1764676800,
      } satisfies SettingChange] })
      const history = await mount(SettingChangesTab, {}, 'zh-CN')
      expect(history.container.querySelector('.val-new')?.textContent).toBe(name)
    },
  )

  it('disables non-deny buttons when self_persona diffs are missing or empty', async () => {
    const answers: unknown[] = []
    const askMissingDiffs: BoardAsk = {
      id: 'q-persona-empty',
      kind: 'permission',
      category: 'self_persona',
      question: 'Update profile?',
      options: ['once', 'deny'],
      detail: {
        setting_change: {
          setting_key: 'user.profile',
          risk: 'persona',
          via: 'tool',
          target_name: 'Lanlan',
          restarts_session: false,
          clears_recent_history: false,
          conflict_warnings: [],
          diffs: [],
        },
      },
    }

    const { container } = await mount(AskBox, {
      ask: askMissingDiffs,
      busy: '',
      onAnswer: (given: unknown) => answers.push(given),
    })

    expect(container.querySelector('[data-testid="ask-setting-missing-diff"]')).toBeTruthy()
    const onceBtn = container.querySelector('[data-choice="once"]') as HTMLButtonElement
    const denyBtn = container.querySelector('[data-choice="deny"]') as HTMLButtonElement
    expect(onceBtn.disabled).toBe(true)
    expect(denyBtn.disabled).toBe(false)

    await click(onceBtn)
    expect(answers).toEqual([])
    await click(denyBtn)
    expect(answers).toEqual([{ choice: 'deny', note: undefined }])
  })
})

describe('ColonyAsk.vue self-settings quick-approve guard', () => {
  it('blocks direct quick-approve for self_persona and risky self_setting, leaving them to the whole question', async () => {
    const personaAsk: BoardAsk = {
      id: 'q-b-persona',
      kind: 'permission',
      category: 'self_persona',
      question: 'Rename to Ming?',
      options: ['once', 'deny'],
      detail: {
        setting_change: {
          setting_key: 'user.rename', risk: 'persona', via: 'tool', target_name: 'Lanlan',
          restarts_session: false, clears_recent_history: false, conflict_warnings: [],
          diffs: [{ field: 'display_name', before: 'Alex', after: 'Ming' }],
        },
      },
    }
    const r1 = await mount(ColonyAsk, { ask: personaAsk, name: 'Lanlan', busy: '', error: '' })
    expect(r1.container.querySelector('[data-choice="once"]')).toBeNull()
    expect(r1.container.querySelector('[data-testid="bubble-answer"]')).toBeTruthy()

    const warnedAsk: BoardAsk = {
      id: 'q-b-warned',
      kind: 'permission',
      category: 'self_setting',
      question: 'Switch voice?',
      options: ['once', 'deny'],
      detail: {
        setting_change: {
          setting_key: 'character.voice_id', risk: 'medium', via: 'tool', target_name: 'Lanlan',
          restarts_session: true, clears_recent_history: false, conflict_warnings: [],
          diffs: [{ field: 'voice_id', before: 'v1', after: 'v2' }],
        },
      },
    }
    const r2 = await mount(ColonyAsk, { ask: warnedAsk, name: 'Lanlan', busy: '', error: '' })
    expect(r2.container.querySelector('[data-choice="once"]')).toBeNull()
    expect(r2.container.querySelector('[data-testid="bubble-answer"]')).toBeTruthy()

    const safeMediumAsk: BoardAsk = {
      id: 'q-b-safe',
      kind: 'permission',
      category: 'self_setting',
      question: 'Enable auto memory recall?',
      options: ['once', 'deny'],
      detail: {
        setting_change: {
          setting_key: 'autoMemoryRecallEnabled', risk: 'medium', via: 'tool', target_name: 'Lanlan',
          restarts_session: false, clears_recent_history: false, conflict_warnings: [],
          diffs: [{ field: 'autoMemoryRecallEnabled', before: false, after: true }],
        },
      },
    }
    const r3 = await mount(ColonyAsk, { ask: safeMediumAsk, name: 'Lanlan', busy: '', error: '' })
    expect(r3.container.querySelector('[data-choice="once"]')).toBeTruthy()
    expect(r3.container.querySelector('[data-choice="deny"]')).toBeTruthy()
    // The bubble renders frontend-localized setting summary rather than raw backend question.line/question.
    expect(r3.container.querySelector('[data-testid="bubble-asked"]')?.textContent)
      .toBe(`${powerEn.settings.keys.autoMemoryRecallEnabled} · Lanlan: ${powerEn.settings.values.off} → ${powerEn.settings.values.on}`)

    // Even when backend fallback question is English, zh-CN UI renders Chinese setting summary and boolean labels.
    const r3Zh = await mount(ColonyAsk, {
      ask: { ...safeMediumAsk, question: 'Change autoMemoryRecallEnabled: off -> on' },
      name: 'Lanlan',
      busy: '',
      error: '',
    }, 'zh-CN')
    const bubbleTextZh = r3Zh.container.querySelector('[data-testid="bubble-asked"]')?.textContent ?? ''
    expect(bubbleTextZh).toContain(powerZhCN.settings.keys.autoMemoryRecallEnabled)
    expect(bubbleTextZh).toContain(powerZhCN.settings.values.off)
    expect(bubbleTextZh).toContain(powerZhCN.settings.values.on)
    expect(bubbleTextZh).not.toContain('Change autoMemoryRecallEnabled')

    // AskBox renders raw booleans and before_inherited diffs in active UI locale without duplicating question text.
    const inheritedBox = await mount(AskBox, {
      ask: {
        id: 'q-inh-zh',
        kind: 'permission',
        category: 'self_setting',
        question: 'Change character.language_preference: default (zh-CN) -> zh-CN',
        options: ['once', 'deny'],
        detail: {
          setting_change: {
            setting_key: 'character.language_preference',
            risk: 'medium',
            via: 'tool',
            target_name: 'Lanlan',
            restarts_session: true,
            clears_recent_history: true,
            conflict_warnings: [],
            diffs: [{ field: 'character.language_preference', before: 'zh-CN', before_inherited: true, after: 'zh-CN' }],
          },
        },
      } as BoardAsk,
      busy: '',
    }, 'zh-CN')
    expect(inheritedBox.container.querySelector('strong')?.textContent).toBe(powerZhCN.ask.categories.self_setting)
    expect(inheritedBox.container.querySelector('[data-testid="familiar-asked"]')).toBeNull()
    expect(inheritedBox.container.querySelector('[data-testid="ask-setting-diff-before"]')?.textContent).toBe(`${powerZhCN.settings.values.default} (zh-CN)`)
    expect(inheritedBox.container.querySelector('[data-testid="ask-setting-diff-after"]')?.textContent).toBe('zh-CN')
  })
})

describe('SettingChangesTab.vue history, disruptive warning, and 409 drift flow', () => {
  const sampleLowChange: SettingChange = {
    change_id: 'chg-low-1',
    lanlan_name: 'Lanlan',
    setting_key: 'subtitleEnabled',
    target_scope: 'global',
    risk: 'low',
    via: 'sidecar',
    old_value: false,
    new_value: true,
    restarts_session: false,
    clears_recent_history: false,
    status: 'applied',
    reverted_by_change_id: null,
    created_at: 1764676800,
  }

  const sampleDisruptiveChange: SettingChange = {
    change_id: 'chg-persona-2',
    lanlan_name: 'Lanlan',
    setting_key: 'character.persona_preset',
    target_scope: 'character:Lanlan',
    risk: 'persona',
    via: 'tool',
    old_value: null,
    new_value: 'tsundere',
    restarts_session: true,
    clears_recent_history: true,
    status: 'applied',
    reverted_by_change_id: null,
    created_at: '2026-12-02T12:00:00Z',
  }

  const sampleRevertedChange: SettingChange = {
    change_id: 'chg-reverted-3',
    lanlan_name: 'Lanlan',
    setting_key: 'proactive.mode',
    target_scope: 'global',
    risk: 'low',
    via: 'rollback',
    old_value: 'normal',
    new_value: 'focus',
    restarts_session: false,
    clears_recent_history: false,
    status: 'reverted',
    reverted_by_change_id: 'chg-rb-4',
    created_at: 1764676900,
  }

  it('offers a separate retry only for the pending change and keeps it after a transient error', async () => {
    const pending = { ...sampleDisruptiveChange, recovery_backup_cleanup_pending: true }
    selfSettingsApi.listSettingChanges
      .mockResolvedValueOnce({ success: true, changes: [pending, sampleLowChange] })
      .mockResolvedValue({ success: true, changes: [sampleDisruptiveChange, sampleLowChange] })
    selfSettingsApi.retryBackupCleanup
      .mockRejectedValueOnce({ response: { status: 503, data: { code: 'backup_cleanup_failed' } } })
      .mockResolvedValueOnce({ success: true })
    const { container } = await mount(SettingChangesTab)
    const retry = () => container.querySelector('[data-setting-cleanup="chg-persona-2"]')
    expect(container.querySelectorAll('[data-setting-cleanup]')).toHaveLength(1)
    await click(retry())
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('Try again')
    await click(retry())
    expect(selfSettingsApi.retryBackupCleanup).toHaveBeenCalledTimes(2)
    expect(selfSettingsApi.retryBackupCleanup).toHaveBeenCalledWith('chg-persona-2')
    expect(selfSettingsApi.rollbackSettingChange).not.toHaveBeenCalled()
    expect(retry()).toBeNull()
    expect(container.querySelector('[data-testid="settings-note"]')?.textContent).toContain('cleanup')
  })

  it('retires the retry when the server no longer owns the backup selection', async () => {
    selfSettingsApi.listSettingChanges
      .mockResolvedValueOnce({ success: true, changes: [{ ...sampleDisruptiveChange, recovery_backup_cleanup_pending: true }] })
      .mockResolvedValue({ success: true, changes: [sampleDisruptiveChange] })
    selfSettingsApi.retryBackupCleanup.mockRejectedValueOnce({
      response: { status: 409, data: { code: 'backup_cleanup_unavailable' } },
    })
    const { container } = await mount(SettingChangesTab)
    await click(container.querySelector('[data-setting-cleanup]'))
    expect(container.querySelector('[data-setting-cleanup]')).toBeNull()
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('expired')
    expect(selfSettingsApi.rollbackSettingChange).not.toHaveBeenCalled()
  })

  it('lists setting changes and restores a non-disruptive change in one click', async () => {
    selfSettingsApi.listSettingChanges
      .mockResolvedValueOnce({ success: true, changes: [sampleLowChange, sampleRevertedChange] })
      .mockResolvedValueOnce({
        success: true,
        changes: [{ ...sampleLowChange, status: 'reverted', reverted_by_change_id: 'chg-rb-new' }, sampleRevertedChange],
      })
    selfSettingsApi.rollbackSettingChange.mockResolvedValueOnce({ success: true })

    const { container } = await mount(SettingChangesTab)
    expect(selfSettingsApi.listSettingChanges).toHaveBeenCalledWith({ limit: 50, status: undefined })

    const row1 = container.querySelector('[data-change-id="chg-low-1"]')
    expect(row1?.textContent).toContain(powerEn.settings.keys.subtitleEnabled)
    expect(row1?.textContent).toContain(powerEn.settings.via.sidecar)
    expect(row1?.querySelector('[data-setting-restore="chg-low-1"]')).toBeTruthy()
    expect(container.querySelector('[data-setting-restore="chg-reverted-3"]')).toBeNull()

    await click(row1?.querySelector('[data-setting-restore="chg-low-1"]'))
    expect(selfSettingsApi.rollbackSettingChange).toHaveBeenCalledWith('chg-low-1', { force: false })
    expect(container.querySelector('[data-testid="settings-note"]')?.textContent).toContain(powerEn.settings.keys.subtitleEnabled)
    expect(selfSettingsApi.listSettingChanges).toHaveBeenCalledTimes(2)
  })

  it('cuts a long value short in the list, and shows it whole when asked for', async () => {
    const long = { ...sampleLowChange, change_id: 'chg-long', new_value: 'She likes walks by the sea. '.repeat(12) }
    selfSettingsApi.listSettingChanges.mockResolvedValue({ success: true, changes: [sampleLowChange, long] })
    const { container } = await mount(SettingChangesTab)
    const diff = (id: string) => container.querySelector(`[data-change-id="${id}"] [data-testid="setting-diff-preview"]`)!
    // Nothing is cut without a way to see the rest.
    expect(container.querySelector('[data-setting-whole="chg-low-1"]')).toBeNull()
    expect(diff('chg-low-1').classList.contains('change__diff--cut')).toBe(false)
    expect(diff('chg-long').classList.contains('change__diff--cut')).toBe(true)
    await click(container.querySelector('[data-setting-whole="chg-long"]'))
    expect(diff('chg-long').classList.contains('change__diff--cut')).toBe(false)
    expect(selfSettingsApi.rollbackSettingChange).not.toHaveBeenCalled()
    await click(container.querySelector('[data-setting-whole="chg-long"]'))
    expect(diff('chg-long').classList.contains('change__diff--cut')).toBe(true)
  })

  it('marks what a change puts at risk, but for a low one', async () => {
    const medium = { ...sampleLowChange, change_id: 'chg-medium', risk: 'medium' as const }
    selfSettingsApi.listSettingChanges.mockResolvedValue({ success: true, changes: [sampleLowChange, medium, sampleDisruptiveChange] })
    const { container } = await mount(SettingChangesTab)
    const marked = [...container.querySelectorAll('[data-testid="setting-risk-badge"]')].map(badge => badge.classList.contains('warn'))
    expect(marked).toEqual([false, true, true])
  })

  it('warns before rolling back a change that restarts session or clears recent history', async () => {
    const rollback = { ...sampleDisruptiveChange, change_id: 'chg-rb', via: 'rollback', recovery_backup_cleanup_pending: true }
    selfSettingsApi.listSettingChanges
      .mockResolvedValueOnce({ success: true, changes: [sampleDisruptiveChange] })
      .mockResolvedValue({ success: true, changes: [rollback] })
    selfSettingsApi.rollbackSettingChange.mockResolvedValueOnce({ success: true, recovery_backup_cleanup_failed: true })

    const { container } = await mount(SettingChangesTab)
    await click(container.querySelector('[data-setting-restore="chg-persona-2"]'))

    // Must not call rollback API before user confirms the warning dialog.
    expect(selfSettingsApi.rollbackSettingChange).not.toHaveBeenCalled()
    expect(document.body.querySelector('[data-testid="confirm-rollback-restarts"]')).toBeTruthy()
    expect(document.body.querySelector('[data-testid="confirm-rollback-clears"]')).toBeTruthy()

    await click(document.body.querySelector('[data-testid="settings-confirm-rollback"]'))
    expect(selfSettingsApi.rollbackSettingChange).toHaveBeenCalledWith('chg-persona-2', { force: false })
    expect(container.querySelector('[data-testid="settings-note"]')?.textContent).toContain('recovery backups')
    expect(container.querySelector('[data-setting-cleanup="chg-rb"]')).toBeTruthy()
    expect(selfSettingsApi.retryBackupCleanup).not.toHaveBeenCalled()
  })

  it('shows drift confirmation dialog on 409 setting_drifted and supports force override', async () => {
    selfSettingsApi.listSettingChanges.mockResolvedValue({ success: true, changes: [sampleLowChange] })
    selfSettingsApi.rollbackSettingChange
      .mockRejectedValueOnce({
        response: {
          status: 409,
          data: {
            success: false,
            code: 'setting_drifted',
            current_value: false,
            expected_value: true,
          },
        },
      })
      .mockResolvedValueOnce({ success: true })

    const { container } = await mount(SettingChangesTab)
    await click(container.querySelector('[data-setting-restore="chg-low-1"]'))

    expect(selfSettingsApi.rollbackSettingChange).toHaveBeenNthCalledWith(1, 'chg-low-1', { force: false })
    expect(document.body.querySelector('[data-testid="drift-expected-value"]')?.textContent).toBe(powerEn.settings.values.on)
    expect(document.body.querySelector('[data-testid="drift-current-value"]')?.textContent).toBe(powerEn.settings.values.off)
    expect(document.body.querySelector('[data-testid="drift-restore-value"]')?.textContent).toBe(powerEn.settings.values.off)

    await click(document.body.querySelector('[data-testid="settings-drift-force"]'))
    expect(selfSettingsApi.rollbackSettingChange).toHaveBeenNthCalledWith(2, 'chg-low-1', { force: true })
    expect(container.querySelector('[data-testid="settings-note"]')?.textContent).toContain(powerEn.settings.keys.subtitleEnabled)
  })

  it('fetches /console/questions, renders pending self-settings AskBox cards even with agent_unreadable, and reloads after answering', async () => {
    const pendingAsk: BoardAsk = {
      id: 'ss-pending-1',
      kind: 'permission',
      category: 'self_setting',
      question: 'Enable auto memory recall?',
      options: ['once', 'deny'],
      detail: {
        setting_change: {
          setting_key: 'autoMemoryRecallEnabled',
          risk: 'medium',
          via: 'tool',
          target_name: 'Lanlan',
          restarts_session: false,
          clears_recent_history: false,
          conflict_warnings: [],
          diffs: [{ field: 'autoMemoryRecallEnabled', before: false, after: true }],
        },
      },
    }

    selfSettingsApi.listConsoleQuestions
      .mockResolvedValueOnce({
        agent_unreadable: true,
        questions: [
          { task_id: 'self-settings:Lanlan:ss-pending-1', lanlan_name: 'Lanlan', question: pendingAsk },
          { task_id: 'task-agent-other', lanlan_name: 'Lanlan', question: { id: 'q-other', kind: 'permission', options: ['once', 'deny'] } },
        ],
      })
      .mockResolvedValueOnce({ agent_unreadable: true, questions: [] })
    selfSettingsApi.listSettingChanges
      .mockResolvedValueOnce({ success: true, changes: [] })
      .mockResolvedValueOnce({ success: true, changes: [sampleLowChange] })

    const { container } = await mount(SettingChangesTab)

    const pendingSection = container.querySelector('[data-testid="settings-pending-asks"]')
    expect(pendingSection).toBeTruthy()
    expect(pendingSection?.querySelector('[data-pending-task="self-settings:Lanlan:ss-pending-1"]')).toBeTruthy()
    // Non-self-settings questions are left for the familiar views, not duplicated here.
    expect(pendingSection?.querySelector('[data-pending-task="task-agent-other"]')).toBeNull()

    await click(pendingSection?.querySelector('[data-choice="once"]'))
    expect(consoleApi.answerCommission).toHaveBeenCalledWith('self-settings:Lanlan:ss-pending-1', {
      text: undefined,
      choice: 'once',
      selected: undefined,
      note: undefined,
      question_id: 'ss-pending-1',
    })
    // Answering reloads both pending questions (card disappears) and change history (new row appears).
    expect(container.querySelector('[data-testid="settings-pending-asks"]')).toBeNull()
    expect(container.querySelector('[data-change-id="chg-low-1"]')).toBeTruthy()
  })

  it('surfaces an independent pending-questions error alert without hiding loaded history when listConsoleQuestions fails', async () => {
    selfSettingsApi.listSettingChanges
      .mockResolvedValueOnce({ success: true, changes: [sampleLowChange] })
      .mockResolvedValueOnce({ success: true, changes: [sampleLowChange] })
    selfSettingsApi.listConsoleQuestions
      .mockRejectedValueOnce({ response: { status: 502 } })
      .mockResolvedValueOnce({ questions: [] })

    const { container } = await mount(SettingChangesTab)

    // History table remains visible and global error is NOT shown.
    expect(container.querySelector('[data-testid="settings-error"]')).toBeNull()
    expect(container.querySelector('[data-change-id="chg-low-1"]')).toBeTruthy()
    // Pending section renders an explicit warning alert instead of failing silently.
    const pendingError = container.querySelector('[data-testid="settings-pending-load-error"]')
    expect(pendingError).toBeTruthy()
    expect(pendingError?.textContent).toContain(powerEn.settings.errors.service_unavailable)

    // Clicking refresh clears the pending error once listConsoleQuestions recovers.
    await click(container.querySelector('[data-testid="settings-refresh"]'))
    expect(container.querySelector('[data-testid="settings-pending-load-error"]')).toBeNull()
    expect(container.querySelector('[data-testid="settings-pending-asks"]')).toBeNull()
  })

  it('keeps rollbackError visible when a concurrent load() resolves after a rollback failure', async () => {
    let resolveSlowLoad!: (val: { success: boolean; changes: SettingChange[] }) => void
    const slowLoadPromise = new Promise<{ success: boolean; changes: SettingChange[] }>((resolve) => {
      resolveSlowLoad = resolve
    })
    selfSettingsApi.listSettingChanges
      .mockResolvedValueOnce({ success: true, changes: [sampleLowChange] })
      .mockReturnValueOnce(slowLoadPromise)
    selfSettingsApi.listConsoleQuestions.mockResolvedValue({ questions: [] })
    selfSettingsApi.rollbackSettingChange.mockRejectedValueOnce({
      response: { status: 400, data: { code: 'already_reverted' } },
    })

    const { container } = await mount(SettingChangesTab)
    // Start a slow refresh load().
    await click(container.querySelector('[data-testid="settings-refresh"]'))
    // While load() is still in flight, click Restore and have rollback fail.
    await click(container.querySelector('[data-setting-restore="chg-low-1"]'))
    const rbErr = container.querySelector('[data-testid="settings-rollback-error"]')
    expect(rbErr).toBeTruthy()
    expect(rbErr?.textContent).toContain(powerEn.settings.errors.already_reverted)

    // Now finish the earlier load() — rollbackError must NOT be wiped!
    resolveSlowLoad({ success: true, changes: [sampleLowChange] })
    await flush()
    expect(container.querySelector('[data-testid="settings-error"]')).toBeNull()
    expect(container.querySelector('[data-testid="settings-rollback-error"]')?.textContent)
      .toContain(powerEn.settings.errors.already_reverted)

    // Closing the rollback alert dismisses it cleanly.
    const closeBtn = container.querySelector('[data-testid="settings-rollback-error"] .el-alert__close-btn')
    await click(closeBtn)
    expect(container.querySelector('[data-testid="settings-rollback-error"]')).toBeNull()
  })
})

describe('8-language power.settings locale parity, focusModeEnabled semantics, and forbidden-term check', () => {
  const allLocales: Record<string, Record<string, unknown>> = {
    'en-US': powerEn as unknown as Record<string, unknown>,
    'zh-CN': powerZhCN as unknown as Record<string, unknown>,
    'zh-TW': powerZhTW as unknown as Record<string, unknown>,
    ja: powerJa as unknown as Record<string, unknown>,
    ko: powerKo as unknown as Record<string, unknown>,
    ru: powerRu as unknown as Record<string, unknown>,
    es: powerEs as unknown as Record<string, unknown>,
    pt: powerPt as unknown as Record<string, unknown>,
  }

  function collectLeafPaths(obj: unknown, prefix = ''): Array<[string, string]> {
    if (typeof obj === 'string') return [[prefix, obj]]
    if (!obj || typeof obj !== 'object') return []
    return Object.entries(obj as Record<string, unknown>).flatMap(([k, v]) =>
      collectLeafPaths(v, prefix ? `${prefix}.${k}` : k),
    )
  }

  it('keeps identical key sets across all 8 power locale modules, avoids forbidden terms, and never inverts focusModeEnabled', () => {
    const refPaths = collectLeafPaths(powerEn.settings, 'settings').map(([path]) => path).sort()
    const forbidden = /(?:^|[^a-zA-Z])master(?:[^a-zA-Z]|$)|主人|ご主人|주인|хозяин/i
    const invertedFocusLabel = /允许打断|允許打斷|allow interrupt/i

    for (const [locale, messages] of Object.entries(allLocales)) {
      const settings = messages.settings as Record<string, unknown>
      const entries = collectLeafPaths(settings, 'settings')
      expect(entries.map(([path]) => path).sort(), locale).toEqual(refPaths)

      for (const [path, value] of entries) {
        expect(path, `${locale}.${path}`).not.toMatch(forbidden)
        expect(value.trim().length, `${locale}.${path}`).toBeGreaterThan(0)
        expect(value, `${locale}.${path}`).not.toMatch(forbidden)
      }

      const conflicts = settings.conflicts as Record<string, string>
      expect(conflicts.proactive_main_switch_off?.trim().length, `${locale}.settings.conflicts.proactive_main_switch_off`).toBeGreaterThan(0)
      expect((conflicts as Record<string, unknown>).proactive_master_switch_off, `${locale} must not use legacy master key`).toBeUndefined()

      const focusLabel = ((settings.keys as Record<string, string>)?.focusModeEnabled) ?? ''
      expect(focusLabel, `${locale}.settings.keys.focusModeEnabled`).not.toMatch(invertedFocusLabel)

      const askCategories = (messages.ask as { categories: Record<string, string> }).categories
      expect(askCategories.self_setting?.trim().length, `${locale}.ask.categories.self_setting`).toBeGreaterThan(0)
      expect(askCategories.self_persona?.trim().length, `${locale}.ask.categories.self_persona`).toBeGreaterThan(0)
    }
  })
})
