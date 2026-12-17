// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, markRaw, nextTick } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus, { ElMessageBox } from 'element-plus'
import type { MessageBoxData } from 'element-plus'
import ModelApi from './ModelApi.vue'
import modelApiEnUs from '@/i18n/model-api/en-US'
import { maskedKeyCopy, modelSlotForm, modelSlotPayload, needsModelKeyUpdate } from './model-api-form'
import type { ModelSlot, ModelUsageResult } from '@/types/model-api'

const modelApiMessages = { 'en-US': modelApiEnUs }

const api = vi.hoisted(() => ({ listModelSlots: vi.fn(), createModelSlot: vi.fn(), updateModelSlot: vi.fn(), deleteModelSlot: vi.fn(), deleteModelBinding: vi.fn(), testModelSlot: vi.fn(), getModelUsage: vi.fn() }))
vi.mock('@/api/models', () => api)
vi.mock('@/utils/request', () => ({ formatHttpError: (error: Error) => error.message }))
vi.mock('vue-router', () => ({ useRoute: () => ({ query: {} }) }))

const saved: ModelSlot = { id: 'slot_123', name: 'Vision model', source: 'manual', host_api: null, protocol: 'openai_chat', base_url: 'https://example.test/v1', model: 'model-a', api_key: '__NEKO_SECRET_MASKED__', api_key_preview: 'sk-abc......wxyz', capabilities: ['text', 'image_input'], defaults: { max_output_tokens: null }, timeout_seconds: 60, fallback_slot_id: null, bound_by: [{ plugin_id: 'example', usage_id: 'vision', version: 0 }] }
const emptyUsage: ModelUsageResult = { requests: [], filters: { plugin_id: null, slot_id: null }, summary: { window: 'recent_retained', retained_request_count: 0, logical_request_count: 0, upstream_attempt_count: 0, usage_counts: { reported: 0, partial: 0, unknown: 0 }, status_counts: { success: 0, error: 0, timeout: 0, cancelled: 0 }, tokens: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, cached_tokens: 0 } } }
let cleanup: (() => void) | undefined
const NativeMutationObserver = globalThis.MutationObserver
async function flush() { for (let i = 0; i < 5; i++) { await Promise.resolve(); await nextTick() } }
async function mount() {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp(ModelApi)
  app.use(ElementPlus)
  app.use(createI18n({ legacy: false, locale: 'en-US', messages: { 'en-US': { modelApi: modelApiMessages['en-US'], common: { edit: 'Edit', save: 'Save', cancel: 'Cancel', delete: 'Delete', refresh: 'Refresh' } } } }))
  app.component('RouterLink', defineComponent({ props: ['to'], setup: (_, { slots }) => () => h('a', slots.default?.()) }))
  app.mount(container)
  cleanup = () => { app.unmount(); container.remove() }
  await flush()
  return container
}
async function clickText(text: string) {
  const button = [...document.querySelectorAll('button')].find(element => element.textContent?.trim() === text)
  expect(button, `Missing button ${text}`).toBeTruthy()
  button!.click()
  await flush()
}
function input(testId: string): HTMLInputElement { return document.querySelector(`[data-testid="${testId}"] input, input[data-testid="${testId}"]`) as HTMLInputElement }
async function fill(testId: string, value: string) { const element = input(testId); element.value = value; element.dispatchEvent(new Event('input', { bubbles: true })); await flush() }

beforeEach(() => {
  // Element Plus stores observers in reactive state; happy-dom's private fields cannot be proxied.
  vi.stubGlobal('MutationObserver', class extends NativeMutationObserver {
    constructor(callback: MutationCallback) { super(callback); markRaw(this) }
  })
  vi.clearAllMocks()
  api.listModelSlots.mockResolvedValue({ schema_version: 1, slots: [structuredClone(saved)] })
  api.getModelUsage.mockResolvedValue(structuredClone(emptyUsage))
  api.updateModelSlot.mockResolvedValue(saved)
  api.createModelSlot.mockResolvedValue(saved)
  api.testModelSlot.mockResolvedValue({ slot_id: saved.id, status: 'success', duration_ms: 20, usage_status: 'unknown', usage: null })
})
afterEach(() => { cleanup?.(); cleanup = undefined; document.body.innerHTML = ''; vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('model slot credentials', () => {
  it('keeps the stored credential out of form inputs and update payloads', () => {
    const form = modelSlotForm(saved)
    expect(form.api_key).toBe('sk-abc......wxyz')
    expect(modelSlotPayload(form)).not.toHaveProperty('api_key')
    expect(JSON.stringify(modelSlotPayload(form))).not.toContain('__NEKO_SECRET_MASKED__')
  })
  it('requires explicit credential choice when changing the destination or protocol', () => {
    const form = modelSlotForm(saved)
    form.base_url = 'https://other.test/v1'
    expect(needsModelKeyUpdate(form, saved)).toBe(true)
    form.api_key = ''; form.key_edited = true
    expect(needsModelKeyUpdate(form, saved)).toBe(false)
    expect(modelSlotPayload(form).api_key).toBe('')
    form.api_key = ' new-secret '
    expect(modelSlotPayload(form).api_key).toBe('new-secret')
    form.api_key = form.initial_api_key; form.key_edited = false; form.base_url = saved.base_url; form.protocol = 'anthropic_messages'
    expect(needsModelKeyUpdate(form, saved)).toBe(true)
  })
  it('treats the dashscope protocol as Chat Completions for the credential check', () => {
    const form = modelSlotForm(saved)
    form.protocol = 'dashscope'
    expect(needsModelKeyUpdate(form, { ...saved, protocol: 'openai_chat' })).toBe(false)
    expect(needsModelKeyUpdate(form, { ...saved, protocol: 'anthropic_messages' })).toBe(true)
    expect(modelSlotPayload(form).protocol).toBe('dashscope')
  })
  it('accepts a normalized equivalent endpoint and sends no default temperature', () => {
    const form = modelSlotForm(saved)
    form.base_url = 'https://EXAMPLE.test:443/v1/'
    expect(needsModelKeyUpdate(form, saved)).toBe(false)
    expect(modelSlotPayload(form).defaults).toEqual({ max_output_tokens: null })
  })
  it('builds a host-follow payload without endpoint, model or credentials', () => {
    const form = modelSlotForm()
    form.name = 'Host task agent'
    form.source = 'host_follow'
    form.host_api = 'agent'
    form.base_url = 'https://leftover.test/v1'
    form.model = 'leftover-model'
    form.api_key = 'leftover-key'
    form.key_edited = true
    const payload = modelSlotPayload(form)
    expect(payload.source).toBe('host_follow')
    expect(payload.host_api).toBe('agent')
    expect(payload.base_url).toBe('')
    expect(payload.model).toBe('')
    expect(payload).not.toHaveProperty('api_key')
    expect(needsModelKeyUpdate(form, null)).toBe(false)
  })
  it('switching a manual slot to host-follow drops the credential-update requirement', () => {
    const form = modelSlotForm(saved)
    form.source = 'host_follow'
    expect(needsModelKeyUpdate(form, saved)).toBe(false)
    expect(modelSlotPayload(form).api_key).toBeUndefined()
  })
})

describe('Plugin API page', () => {
  it('loads slots and usage without calling a model or mutating configuration', async () => {
    const container = await mount()
    expect(container.textContent).toContain('Vision model')
    expect(container.textContent).toContain('example / vision')
    expect(container.textContent).not.toContain('__NEKO_SECRET_MASKED__')
    expect(api.testModelSlot).not.toHaveBeenCalled()
    expect(api.createModelSlot).not.toHaveBeenCalled()
    expect(container.querySelector('.usage-summary strong')?.textContent).toBe('0')
    expect(container.querySelectorAll('.usage-summary strong')[2]?.textContent).toBe('—')
  })
  it.each([
    ['isComposing', { key: 'Process', keyCode: 229, isComposing: true }],
    ['keyCode 229 alone', { key: 'Enter', keyCode: 229 }],
  ])('does not filter usage at the Enter that picks a word of an input method (%s)', async (_name, picking) => {
    const container = await mount()
    const filter = container.querySelector('.usage-filters input') as HTMLInputElement
    expect(filter).toBeTruthy()
    const before = api.getModelUsage.mock.calls.length
    filter.value = '示例'; filter.dispatchEvent(new Event('input', { bubbles: true })); await flush()
    // Only the way down says a word is being picked; let go, it is an Enter like any other.
    filter.dispatchEvent(new KeyboardEvent('keydown', { ...picking, bubbles: true }))
    filter.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', keyCode: 13, bubbles: true }))
    await flush()
    expect(api.getModelUsage.mock.calls.length).toBe(before)
    // Enter once more, with no word left to pick: now it filters.
    filter.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 13, bubbles: true }))
    filter.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', keyCode: 13, bubbles: true }))
    await flush()
    expect(api.getModelUsage.mock.calls.length).toBe(before + 1)
    expect(api.getModelUsage.mock.calls.at(-1)?.[0]).toMatchObject({ plugin_id: '示例' })
  })
  it.each([
    ['openai_chat', 'https://api.openai.com/v1'],
    ['anthropic_messages', 'https://api.anthropic.com'],
  ] as const)('shows the usual address of a %s endpoint where none is typed', async (protocol, address) => {
    api.listModelSlots.mockResolvedValue({ schema_version: 1, slots: [{ ...structuredClone(saved), protocol, base_url: '' }] })
    await mount(); await clickText('Edit')
    expect(input('slot-endpoint').value).toBe('')
    expect(input('slot-endpoint').placeholder).toBe(address)
  })
  it('shows the usual address of the other kind of endpoint once the protocol is changed in the editor', async () => {
    await mount(); await clickText('Edit')
    expect(input('slot-endpoint').placeholder).toBe('https://api.openai.com/v1')
    // The protocol is the select that offers the two of them.
    const protocol = [...document.querySelectorAll<HTMLElement>('.el-dialog .el-select')].find(select => select.textContent?.includes('OpenAI Chat Completions'))
    expect(protocol, 'the protocol select').toBeTruthy()
    protocol!.querySelector<HTMLElement>('.el-select__wrapper')!.click()
    await flush()
    const other = [...document.querySelectorAll<HTMLElement>('.el-select-dropdown__item')].find(item => item.textContent?.trim() === 'Anthropic Messages')
    expect(other, 'the Anthropic option').toBeTruthy()
    other!.click()
    await flush()
    expect(input('slot-endpoint').placeholder).toBe('https://api.anthropic.com')
  })
  it('renames the same slot while preserving the saved key and bindings', async () => {
    await mount(); await clickText('Edit')
    expect(input('slot-key').value).toBe('sk-abc......wxyz')
    await fill('slot-name', 'Renamed')
    await clickText('Save')
    expect(api.updateModelSlot).toHaveBeenCalledWith(saved.id, expect.objectContaining({ name: 'Renamed' }))
    expect(api.updateModelSlot.mock.calls[0]![1]).not.toHaveProperty('api_key')
    expect(api.createModelSlot).not.toHaveBeenCalled()
    expect(api.testModelSlot).not.toHaveBeenCalled()
  })
  it('blocks saving a changed destination until the user replaces or clears the key', async () => {
    await mount(); await clickText('Edit'); await fill('slot-endpoint', 'https://other.test/v1')
    expect((document.querySelector('[data-testid="save-slot"]') as HTMLButtonElement).disabled).toBe(true)
    expect(document.body.textContent).toContain('The endpoint or protocol changed')
    await fill('slot-key', ''); await clickText('Save')
    expect(api.updateModelSlot).toHaveBeenCalledWith(saved.id, expect.objectContaining({ api_key: '', base_url: 'https://other.test/v1' }))
  })
  it('reports saved-slot connection failures inline and prevents deleting a bound slot', async () => {
    api.testModelSlot.mockRejectedValue(new Error('Invalid provider credential'))
    const container = await mount()
    const deleteButton = [...container.querySelectorAll('button')].find(el => el.textContent?.trim() === 'Delete')!
    expect(deleteButton.disabled).toBe(true)
    await clickText('Test connection')
    expect(api.testModelSlot).toHaveBeenCalledExactlyOnceWith(saved.id)
    expect(container.textContent).toContain('Invalid provider credential')
  })
  it('shows configuration read failures without disguising them as an empty list', async () => {
    api.listModelSlots.mockRejectedValue(new Error('Configuration is invalid'))
    const container = await mount()
    expect(container.textContent).toContain('Configuration is invalid')
    expect(container.textContent).not.toContain('No model slots yet')
  })
  it('renders a host-follow slot with the resolved main-app model and no stored key', async () => {
    const hostSlot: ModelSlot = { ...saved, id: 'slot_host', name: 'Familiar', source: 'host_follow', host_api: 'agent', base_url: '', model: '', api_key: '', api_key_preview: '', capabilities: ['text', 'streaming'], host_status: { configured: true, model: 'qwen3.8-flash', protocol: 'openai_chat', free: false }, bound_by: [] }
    api.listModelSlots.mockResolvedValue({ schema_version: 1, slots: [hostSlot] })
    const container = await mount()
    expect(container.textContent).toContain('Main app familiar model')
    expect(container.textContent).toContain('qwen3.8-flash')
    expect(container.textContent).toContain('Managed by the main app')
    expect(container.textContent).not.toContain('__NEKO_SECRET_MASKED__')
  })
  it('flags a realtime core endpoint as unsupported, not as unconfigured', async () => {
    const hostSlot: ModelSlot = { ...saved, id: 'slot_host', name: 'Host task agent', source: 'host_follow', host_api: 'agent', base_url: '', model: '', api_key: '', api_key_preview: '', host_status: { configured: false, error_code: 'host_api_unsupported' }, bound_by: [] }
    api.listModelSlots.mockResolvedValue({ schema_version: 1, slots: [hostSlot] })
    const container = await mount()
    expect(container.textContent).toContain('The followed main app model is not an HTTP chat endpoint — plugin chat calls are not supported')
    expect(container.textContent).not.toContain('Main app API not configured')
  })
  it('flags a host-follow slot whose main-app API is not configured with the translated label', async () => {
    const hostSlot: ModelSlot = { ...saved, id: 'slot_host', name: 'Familiar', source: 'host_follow', host_api: 'agent', base_url: '', model: '', api_key: '', api_key_preview: '', host_status: { configured: false, error_code: 'host_api_not_configured', message: 'Configure the main app API before using this slot' }, bound_by: [] }
    api.listModelSlots.mockResolvedValue({ schema_version: 1, slots: [hostSlot] })
    const container = await mount()
    expect(container.textContent).toContain('Main app API not configured')
    expect(container.textContent).not.toContain('Configure the main app API before using this slot')
    expect(container.textContent).not.toContain('not an HTTP chat endpoint')
  })
  it('falls back to the server message only for unknown error codes', async () => {
    const hostSlot: ModelSlot = { ...saved, id: 'slot_host', name: 'Familiar', source: 'host_follow', host_api: 'agent', base_url: '', model: '', api_key: '', api_key_preview: '', defaults: { max_output_tokens: null }, host_status: { configured: false, error_code: 'future_error_code', message: 'An actionable server explanation.' }, bound_by: [] }
    api.listModelSlots.mockResolvedValue({ schema_version: 1, slots: [hostSlot] })
    const container = await mount()
    expect(container.textContent).toContain('An actionable server explanation.')
    expect(container.textContent).not.toContain('Main app API not configured')
  })
  it('removes a stale plugin usage binding and enables slot deletion after refreshing', async () => {
    api.listModelSlots.mockResolvedValue({ schema_version: 1, slots: [{ ...saved, bound_by: [{ plugin_id: 'uninstalled_plugin', usage_id: 'removed_usage', version: 0 }] }] })
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as MessageBoxData)
    api.deleteModelBinding.mockResolvedValue({ success: true })
    const container = await mount()
    const deleteButton = () => [...container.querySelectorAll('button')].find(el => el.textContent?.trim() === 'Delete')!
    expect(deleteButton().disabled).toBe(true)
    api.listModelSlots.mockResolvedValue({ schema_version: 1, slots: [{ ...saved, bound_by: [] }] })
    await clickText('Unbind')
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('uninstalled_plugin / removed_usage'), 'Unbind', expect.objectContaining({ confirmButtonText: 'Unbind' }))
    expect(api.deleteModelBinding).toHaveBeenCalledExactlyOnceWith('uninstalled_plugin', 'removed_usage', 0)
    expect(api.listModelSlots).toHaveBeenCalledTimes(2)
    expect(deleteButton().disabled).toBe(false)
    expect(container.textContent).not.toContain('uninstalled_plugin / removed_usage')
  })
  it('keeps a binding when unbinding is cancelled and reports failed writes inline', async () => {
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const container = await mount()
    await clickText('Unbind')
    expect(api.deleteModelBinding).not.toHaveBeenCalled()
    confirm.mockResolvedValue('confirm' as MessageBoxData)
    api.deleteModelBinding.mockRejectedValue(new Error('Binding could not be saved'))
    await clickText('Unbind')
    expect(container.textContent).toContain('The change could not be completed')
    expect(container.textContent).toContain('example / vision')
  })
  it('labels partial counters and does not invent missing totals for an interrupted attempt', async () => {
    const data = structuredClone(emptyUsage)
    data.summary.logical_request_count = 1
    data.summary.usage_counts.partial = 1
    data.summary.tokens.prompt_tokens = 20
    data.requests = [{ request_id: 'request-1', plugin_id: 'example', usage_id: 'vision', slot_id: saved.id, started_at: 1, duration_ms: 40, status: 'error', error_code: 'upstream_error', attempts: [{ attempt_id: 'attempt-1', slot_id: saved.id, protocol: 'openai_chat', model: 'model-a', duration_ms: 30, status: 'error', error_code: 'upstream_error', upstream_started: true, usage_status: 'partial', usage: { prompt_tokens: 20 } }] }]
    api.getModelUsage.mockResolvedValue(data)
    const container = await mount()
    expect(container.querySelectorAll('.usage-summary strong')[2]?.textContent).toBe('—')
    const expand = container.querySelector('.el-table__expand-icon') as HTMLElement
    expect(expand).toBeTruthy()
    expand.click(); await flush()
    expect(container.textContent).toContain('Partial usage · Input 20 · Output — · Total —')
  })
})


describe('masked clipboard', () => {
  it('copies only a preview, including while entering a replacement', async () => {
    await mount(); await clickText('Edit')
    expect(document.querySelectorAll('input[type="radio"]').length).toBe(0)
    const clipboard = { setData: vi.fn() }
    const copy = new Event('copy', { bubbles: true, cancelable: true })
    Object.defineProperty(copy, 'clipboardData', { value: clipboard })
    input('slot-key').dispatchEvent(copy)
    expect(copy.defaultPrevented).toBe(true)
    expect(clipboard.setData).toHaveBeenLastCalledWith('text/plain', 'sk-abc......wxyz')
    await fill('slot-key', 'sk-new-very-private-value-1234')
    const cut = new Event('cut', { bubbles: true, cancelable: true })
    Object.defineProperty(cut, 'clipboardData', { value: clipboard })
    input('slot-key').dispatchEvent(cut)
    expect(clipboard.setData).toHaveBeenLastCalledWith('text/plain', 'sk-new......1234')
    expect(input('slot-key').type).toBe('password')
  })
  it('fully masks short keys and saves explicit replacements containing dots', async () => {
    expect(maskedKeyCopy('short-key')).toBe('******')
    await mount(); await clickText('Edit')
    await fill('slot-key', 'sk-abc......wxyz-edited')
    await clickText('Save')
    expect(api.updateModelSlot).toHaveBeenCalledWith(saved.id, expect.objectContaining({ api_key: 'sk-abc......wxyz-edited' }))
  })
})

it.each(['prefix......suffix-extra', 'abcdef......wxyz', '******', '********'])('masks an opaque replacement on copy and cut: %s', async (key) => {
  await mount(); await clickText('Edit')
  await fill('slot-key', key)
  for (const action of ['copy', 'cut']) {
    const clipboard = { setData: vi.fn() }
    const event = new Event(action, { bubbles: true, cancelable: true })
    Object.defineProperty(event, 'clipboardData', { value: clipboard })
    input('slot-key').dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
    expect(clipboard.setData).toHaveBeenCalledWith('text/plain', maskedKeyCopy(key))
    expect(clipboard.setData.mock.calls[0]![1]).not.toBe(key)
  }
  await clickText('Save')
  expect(api.updateModelSlot).toHaveBeenCalledWith(saved.id, expect.objectContaining({ api_key: key }))
})

it('saves an explicitly entered key even when it equals the old preview', async () => {
  await mount(); await clickText('Edit')
  await fill('slot-key', saved.api_key_preview!)
  await clickText('Save')
  expect(api.updateModelSlot).toHaveBeenCalledWith(saved.id, expect.objectContaining({ api_key: saved.api_key_preview }))
})

it('reloads slot consumers when an old unbind conflicts with a newer binding', async () => {
  vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue({ action: 'confirm' } as MessageBoxData)
  api.deleteModelBinding.mockRejectedValue(new Error('MODEL_BINDING_CONFLICT'))
  const container = await mount()
  await clickText('Unbind')
  expect(api.deleteModelBinding).toHaveBeenCalledWith('example', 'vision', 0)
  expect(api.listModelSlots).toHaveBeenCalledTimes(2)
  expect(container.textContent).toContain('This binding changed elsewhere')
  expect(container.textContent).toContain('example / vision')
})

it('hides old consumers while the unbind result cannot be confirmed', async () => {
  vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue({ action: 'confirm' } as MessageBoxData)
  const container = await mount()
  api.deleteModelBinding.mockRejectedValue(new Error('MODEL_BINDING_RESULT_UNKNOWN'))
  api.listModelSlots.mockRejectedValue(new Error('MODEL_BINDING_RESULT_UNKNOWN'))
  await clickText('Unbind')
  expect(container.textContent).toContain('The result is not confirmed')
  expect(container.textContent).not.toContain('example / vision')
  api.listModelSlots.mockResolvedValue({ schema_version: 1, slots: [saved] })
  await clickText('Refresh')
  expect(container.textContent).toContain('example / vision')
  expect(container.textContent).not.toContain('The result is not confirmed')
})

it('clears the unknown warning when reload confirms the requested unbind', async () => {
  vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue({ action: 'confirm' } as MessageBoxData)
  const container = await mount()
  api.deleteModelBinding.mockRejectedValue(new Error('MODEL_BINDING_RESULT_UNKNOWN'))
  api.listModelSlots.mockResolvedValue({ schema_version: 1, slots: [{ ...saved, bound_by: [] }] })
  await clickText('Unbind')
  expect(container.textContent).not.toContain('example / vision')
  expect(container.textContent).not.toContain('The result is not confirmed')
  expect(container.textContent).not.toContain('The change could not be completed')
})

it('switches between slots and usage tabs via tablist controls and collapses low-frequency notes by default', async () => {
  const container = await mount()
  const slotsTab = container.querySelector('#model-api-tab-slots') as HTMLButtonElement
  const usageTab = container.querySelector('#model-api-tab-usage') as HTMLButtonElement
  expect(slotsTab.getAttribute('aria-selected')).toBe('true')
  expect(usageTab.getAttribute('aria-selected')).toBe('false')
  expect(slotsTab.getAttribute('tabindex')).toBe('0')
  expect(usageTab.getAttribute('tabindex')).toBe('-1')
  const disclosures = [...container.querySelectorAll<HTMLDetailsElement>('.guide-disclosure')]
  expect(disclosures.length).toBe(2)
  expect(disclosures.every((el) => !el.open)).toBe(true)

  slotsTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }))
  await flush()
  expect(slotsTab.getAttribute('aria-selected')).toBe('false')
  expect(usageTab.getAttribute('aria-selected')).toBe('true')
  expect(slotsTab.getAttribute('tabindex')).toBe('-1')
  expect(usageTab.getAttribute('tabindex')).toBe('0')

  usageTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
  await flush()
  expect(slotsTab.getAttribute('aria-selected')).toBe('true')
  expect(slotsTab.getAttribute('tabindex')).toBe('0')
  expect(usageTab.getAttribute('tabindex')).toBe('-1')

  usageTab.click()
  await flush()
  expect(slotsTab.getAttribute('aria-selected')).toBe('false')
  expect(usageTab.getAttribute('aria-selected')).toBe('true')

  usageTab.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }))
  await flush()
  expect(slotsTab.getAttribute('aria-selected')).toBe('true')
})

it('collapses advanced dialog settings when defaults apply and auto-expands when editing custom overrides', async () => {
  await mount()
  await clickText('Edit')
  const defaultDetails = document.querySelector<HTMLDetailsElement>('.dialog-advanced')
  expect(defaultDetails?.open).toBe(false)

  await clickText('Cancel')
  api.listModelSlots.mockResolvedValue({
    schema_version: 1,
    slots: [{ ...structuredClone(saved), timeout_seconds: 120, defaults: { max_output_tokens: 2048 } }],
  })
  await clickText('Refresh')
  await clickText('Edit')
  const customDetails = document.querySelector<HTMLDetailsElement>('.dialog-advanced')
  expect(customDetails?.open).toBe(true)
})
