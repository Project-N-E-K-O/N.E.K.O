// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import words from '@/i18n/power/en-US'
import chinese from '@/i18n/power/zh-CN'
import type { MessengerOverview } from '@/api/messenger'
import ChannelsTab from './ChannelsTab.vue'

const api = vi.hoisted(() => ({
  getMessengerOverview: vi.fn(),
  bindMessengerPlugin: vi.fn(),
  unbindMessengerPlugin: vi.fn(),
  setMessengerChannelPolicy: vi.fn(),
  deleteMessengerChannelPolicy: vi.fn(),
  startMessengerPairing: vi.fn(),
  confirmMessengerPairing: vi.fn(),
  rejectMessengerPairing: vi.fn(),
  unbindMessengerOwner: vi.fn(),
  setMessengerShareNo: vi.fn(),
  resolveMessengerApproval: vi.fn(),
}))

vi.mock('@/api/messenger', () => api)

let cleanup: (() => void) | undefined

async function flush() {
  for (let i = 0; i < 8; i++) {
    await Promise.resolve()
    await nextTick()
  }
}

async function mountTab() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp({ render: () => h(ChannelsTab) })
  app.use(ElementPlus)
  const i18n = createI18n({
    legacy: false,
    locale: 'en-US',
    messages: {
      'en-US': { power: words },
      'zh-CN': { power: chinese },
    },
  })
  app.use(i18n)
  app.mount(container)
  cleanup = () => {
    app.unmount()
    container.remove()
  }
  await flush()
  return container
}

function sampleOverview(overrides: Partial<MessengerOverview> = {}): MessengerOverview {
  return {
    owner: {
      loaded: true,
      owner_entity_id: 'ent_1',
      accounts: [
        {
          account_id: 'qq:10001',
          platform: 'qq',
          bound_at: '2026-12-04T00:00:00Z',
          bound_by: 'user_pairing_code',
          actor_scope: 'global',
          is_owner: true,
        },
      ],
    },
    plugin_bindings: [{ plugin_id: 'qq-bridge', platform: 'qq', enabled: true, updated_at: 1_800_000_000 }],
    channels: [
      {
        platform: 'qq',
        external_chat_id: 'g1',
        chat_type: 'group',
        lanlan_name: 'Xiao8',
        authorized: true,
        respond_mode: 'mention_only',
        display_name: 'Dev Group',
        expand_cross_group: false,
        updated_at: 1_800_000_000,
      },
    ],
    rejections: [
      {
        id: 7,
        plugin_id: 'qq-bridge',
        platform: 'qq',
        external_chat_id: 'g99',
        chat_type: 'group',
        sender_id: 'alice',
        sender_name: 'Alice',
        reason: 'unauthorized_group',
        created_at: 1_800_000_000,
      },
    ],
    pairing_codes: [
      {
        code: '123456',
        status: 'claimed',
        platform: 'telegram',
        sender_id: '777',
        sender_name: 'Me',
        created_at: 1_800_000_000,
        expires_at: 1_800_000_600,
        claimed_at: 1_800_000_010,
        confirmed_at: null,
      },
    ],
    share_no: [{ entity_key: 'qq:bob', platform: 'qq', reason: 'opt-out', updated_at: 1_800_000_000 }],
    outbox: { pending: 1, delivered: 4, failed: 0, unknown_delivery: 1, expired: 0 },
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  api.getMessengerOverview.mockResolvedValue(sampleOverview())
  api.startMessengerPairing.mockResolvedValue({ pairing: { code: '654321' } })
  api.confirmMessengerPairing.mockResolvedValue({ confirmed: { code: '123456' } })
  api.setMessengerChannelPolicy.mockResolvedValue({ channel: {} })
  api.setMessengerShareNo.mockResolvedValue({ entry: {} })
  api.unbindMessengerPlugin.mockResolvedValue({ removed: true })
  api.unbindMessengerOwner.mockResolvedValue({ result: { persisted: true } })
})

afterEach(() => {
  cleanup?.()
  cleanup = undefined
})

describe('ChannelsTab', () => {
  it('renders owner identity, pairing cards, bindings, quarantined groups, share:no, and outbox stats', async () => {
    const root = await mountTab()
    expect(root.textContent).toContain('qq:10001')
    expect(root.textContent).toContain('123456')
    expect(root.textContent).toContain('telegram:777')
    expect(root.textContent).toContain('qq-bridge')
    expect(root.textContent).toContain('qq:g99')
    expect(root.textContent).toContain('qq:bob')
    expect(root.querySelector('[data-testid="channels-outbox-stats"]')?.textContent).toContain('Delivered 4')
  })

  it('triggers pairing generation, claimed pairing confirmation, one-click group authorization, and share:no removal', async () => {
    const root = await mountTab()

    ;(root.querySelector('[data-testid="pairing-start"]') as HTMLElement).click()
    await flush()
    expect(api.startMessengerPairing).toHaveBeenCalledTimes(1)

    ;(root.querySelector('[data-testid="pairing-confirm-123456"]') as HTMLElement).click()
    await flush()
    expect(api.confirmMessengerPairing).toHaveBeenCalledWith('123456')

    ;(root.querySelector('[data-testid="authorize-rejection-7"]') as HTMLElement).click()
    await flush()
    expect(api.setMessengerChannelPolicy).toHaveBeenCalledWith({
      platform: 'qq',
      external_chat_id: 'g99',
      chat_type: 'group',
      authorized: true,
      respond_mode: 'mention_only',
    })

    ;(root.querySelector('[data-testid="share-no-remove-qq:bob"]') as HTMLElement).click()
    await flush()
    expect(api.setMessengerShareNo).toHaveBeenCalledWith({ entity_key: 'qq:bob', blocked: false })
  })

  it('displays localized error message when an action fails', async () => {
    api.confirmMessengerPairing.mockRejectedValueOnce({
      response: { data: { detail: { code: 'pairing_not_claimed' } } },
    })
    const root = await mountTab()
    ;(root.querySelector('[data-testid="pairing-confirm-123456"]') as HTMLElement).click()
    await flush()
    expect(root.querySelector('[data-testid="channels-error"]')?.textContent).toContain(
      words.errors.pairing_not_claimed,
    )
  })

  it('ignores stale overview responses when a newer load completes first', async () => {
    let resolveFirst!: (val: MessengerOverview) => void
    let resolveSecond!: (val: MessengerOverview) => void
    api.getMessengerOverview
      .mockResolvedValueOnce(sampleOverview())
      .mockImplementationOnce(() => new Promise<MessengerOverview>((r) => { resolveFirst = r }))
      .mockImplementationOnce(() => new Promise<MessengerOverview>((r) => { resolveSecond = r }))

    const root = await mountTab()
    ;(root.querySelector('[data-testid="channels-refresh"]') as HTMLElement).click()
    await flush()
    ;(root.querySelector('[data-testid="pairing-start"]') as HTMLElement).click()
    await flush()

    resolveSecond(sampleOverview({ share_no: [{ entity_key: 'qq:fresh', platform: 'qq', reason: '', updated_at: 2 }] }))
    await flush()
    expect(root.textContent).toContain('qq:fresh')

    resolveFirst(sampleOverview({ share_no: [{ entity_key: 'qq:stale', platform: 'qq', reason: '', updated_at: 1 }] }))
    await flush()
    expect(root.textContent).toContain('qq:fresh')
    expect(root.textContent).not.toContain('qq:stale')
  })

  it('normalizes platform case and preserves existing authorized/display_name/expand_cross_group on policy save', async () => {
    api.getMessengerOverview.mockResolvedValueOnce(
      sampleOverview({
        channels: [
          {
            platform: 'qq',
            external_chat_id: 'g_disabled',
            chat_type: 'group',
            lanlan_name: 'Xiao8',
            authorized: false,
            respond_mode: 'mention_only',
            display_name: 'Disabled Group',
            expand_cross_group: true,
            updated_at: 1_800_000_000,
          },
        ],
      }),
    )
    api.setMessengerChannelPolicy.mockResolvedValueOnce({
      channel: {
        platform: 'qq',
        external_chat_id: 'g_disabled',
        chat_type: 'group',
        lanlan_name: 'Xiao8',
        authorized: false,
        respond_mode: 'mention_only',
        display_name: 'Disabled Group',
        expand_cross_group: true,
        updated_at: 1_800_000_010,
      },
    })
    const root = await mountTab()
    const platInput = root.querySelector('[data-testid="policy-platform-input"]') as HTMLInputElement
    const chatInput = root.querySelector('[data-testid="policy-chat-input"]') as HTMLInputElement
    platInput.value = 'QQ'
    platInput.dispatchEvent(new Event('input', { bubbles: true }))
    chatInput.value = 'g_disabled'
    chatInput.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()

    ;(root.querySelector('[data-testid="policy-save-btn"]') as HTMLButtonElement).click()
    await flush()

    expect(api.setMessengerChannelPolicy).toHaveBeenCalledWith({
      platform: 'qq',
      external_chat_id: 'g_disabled',
      chat_type: 'group',
      respond_mode: 'mention_only',
      lanlan_name: 'Xiao8',
      authorized: false,
      display_name: 'Disabled Group',
      expand_cross_group: true,
    })
  })

  it('keeps policy save disabled when initial overview load fails so disabled channels are not auto-authorized', async () => {
    api.getMessengerOverview.mockRejectedValueOnce(new Error('network_down'))
    const root = await mountTab()
    const platInput = root.querySelector('[data-testid="policy-platform-input"]') as HTMLInputElement
    const chatInput = root.querySelector('[data-testid="policy-chat-input"]') as HTMLInputElement
    platInput.value = 'qq'
    platInput.dispatchEvent(new Event('input', { bubbles: true }))
    chatInput.value = 'g_disabled'
    chatInput.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()

    const saveBtn = root.querySelector('[data-testid="policy-save-btn"]') as HTMLButtonElement
    expect(saveBtn.disabled).toBe(true)
    saveBtn.click()
    await flush()
    expect(api.setMessengerChannelPolicy).not.toHaveBeenCalled()
  })

  it('shows disabled-channel inline hint and resolves pending Q<id> approvals', async () => {
    api.resolveMessengerApproval.mockResolvedValue({ approval: { id: 'Qabc12345', status: 'approved' } })
    api.getMessengerOverview.mockResolvedValue(sampleOverview({
      channels: [
        {
          platform: 'qq',
          external_chat_id: 'g_disabled',
          chat_type: 'group',
          lanlan_name: 'Xiao8',
          authorized: false,
          respond_mode: 'mention_only',
          display_name: 'Disabled Group',
          expand_cross_group: false,
          updated_at: 1_800_000_000,
        },
      ],
      pending_approvals: [
        {
          id: 'Qabc12345',
          kind: 'limit_raise',
          lanlan_name: 'Xiao8',
          requester_channel_slug: 'ch_1',
          requester_session_id: '',
          action_kind: 'limit_raise',
          target_scope: 'ch_1',
          ultra_high_risk_category: '',
          desktop_only: false,
          payload: { limit_key: 'dialogue_external_max_requests', delta: 4 },
          reason: 'Need extra requests for active thread',
          evidence_ref: '',
          evidence_excerpt: '',
          status: 'pending',
          decision: '',
          decision_note: '',
          decided_by: '',
          decided_evidence_ref: '',
          created_at: 1_800_000_000,
          expires_at: 1_800_000_900,
          decided_at: null,
        },
      ],
    }))
    const root = await mountTab()
    const platInput = root.querySelector('[data-testid="policy-platform-input"]') as HTMLInputElement
    const chatInput = root.querySelector('[data-testid="policy-chat-input"]') as HTMLInputElement
    platInput.value = 'qq'
    platInput.dispatchEvent(new Event('input', { bubbles: true }))
    chatInput.value = 'g_disabled'
    chatInput.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()
    expect(root.querySelector('[data-testid="policy-disabled-hint"]')).toBeTruthy()

    const detailEl = root.querySelector('[data-testid="approval-detail-Qabc12345"]')
    expect(detailEl?.textContent).toContain('dialogue_external_max_requests')
    expect(detailEl?.textContent).toContain('+4')

    const approveBtn = root.querySelector('[data-testid="approval-approve-Qabc12345"]') as HTMLButtonElement
    expect(approveBtn).toBeTruthy()
    approveBtn.click()
    await flush()
    expect(api.resolveMessengerApproval).toHaveBeenCalledWith('Qabc12345', 'once')
  })
})
