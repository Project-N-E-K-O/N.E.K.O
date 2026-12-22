// @vitest-environment happy-dom
/**
 * The default texts of the hosted panel components follow the language of the interface, give way
 * to what the panel's author passes, and fall back to English.
 */
import { fireEvent } from '@testing-library/dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import runtimeSource from './ui-kit/runtime.js?raw'
import { buildUiKitBundle } from './uiKitBundle'
import { uiKitWords } from './uiKitWords'
import { SUPPORTED_LOCALES } from '@/i18n'
import type { HostedUiKitMessages } from '@/i18n/hosted-ui-kit/en-US'
import enUS from '@/i18n/hosted-ui-kit/en-US'
import es from '@/i18n/hosted-ui-kit/es'
import ja from '@/i18n/hosted-ui-kit/ja'
import ko from '@/i18n/hosted-ui-kit/ko'
import pt from '@/i18n/hosted-ui-kit/pt'
import ru from '@/i18n/hosted-ui-kit/ru'
import zhCN from '@/i18n/hosted-ui-kit/zh-CN'
import zhTW from '@/i18n/hosted-ui-kit/zh-TW'

type Word = keyof HostedUiKitMessages
const PACKS = { 'zh-CN': zhCN, 'zh-TW': zhTW, 'en-US': enUS, ja, ko, ru, es, pt }
const WORDS = Object.keys(enUS) as Word[]
const ONE_PIXEL = 'data:image/png;base64,iVBORw0KGgo='

let ui: any
let root: HTMLElement
/** How the host answers a request of the panel; `null` leaves it without an answer. */
let answer: (message: any) => Record<string, unknown> | null
/** What the runtime listens to on the window, to take off again after the test. */
const listening: Parameters<typeof window.removeEventListener>[] = []

function install(locale: string) {
  document.body.innerHTML = ''
  Object.defineProperty(window, 'parent', {
    configurable: true,
    value: {
      postMessage(message: any) {
        const reply = message.type === 'neko-hosted-surface-request' ? answer(message) : null
        if (!reply) return
        window.dispatchEvent(new MessageEvent('message', {
          data: { type: 'neko-hosted-surface-response', requestId: message.requestId, ...reply },
        }))
      },
    },
  })
  const listen = window.addEventListener.bind(window)
  vi.spyOn(window, 'addEventListener').mockImplementation((...args: Parameters<typeof listen>) => {
    listening.push(args)
    listen(...args)
  })
  // The language of the interface and the plugin's own words are apart from the kit's words.
  ;(window as any).__NEKO_PAYLOAD = { locale, host: { origin: 'https://host.example' } }
  new Function(buildUiKitBundle(locale).runtime).call(window)
  ui = (window as any).NekoUiKit
  root = document.body.appendChild(document.createElement('main'))
}

const settle = async () => { for (let i = 0; i < 12; i++) await Promise.resolve() }
const text = (selector: string, scope: ParentNode = root) => scope.querySelector(selector)?.textContent
const fails = () => { throw new Error('boom') }
/** Renders one component and reads a text of it. */
const shown = (name: string, props: object, selector: string) => {
  ui.render(ui.h(ui[name], props), root)
  return text(selector)
}
const lastToast = () => [...document.querySelectorAll('.neko-toast')].at(-1)?.textContent
/** What a user is shown for a request that fails. */
async function failure(request: () => Promise<unknown>, after?: () => Promise<unknown>) {
  const caught = request().then(() => null, (error: unknown) => error)
  await after?.()
  ui.showToast(await caught)
  return lastToast()
}
async function submitForm(schema: object, value?: unknown) {
  const action = { id: 'save', label: 'Save', input_schema: { properties: { port: { ...schema, default: value } }, required: ['port'] } }
  ui.render(ui.h(ui.ActionForm, { action }), root)
  fireEvent.submit(root.querySelector('form')!)
  await settle()
}
const fieldCheck = (schema: object, value?: unknown) => async () => {
  await submitForm(schema, value)
  return text('.neko-field-error')
}
async function chooseFile(component: string, file: File, props: object = {}) {
  ui.render(ui.h(ui[component], props), root)
  const input = root.querySelector('input')!
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  fireEvent.change(input)
  await settle()
}

/** Every place of the runtime that has a text of its own: the word it shows, and how to get there. */
const PLACES: [place: string, word: Word, read: () => unknown, params?: Record<string, unknown>][] = [
  ['DataTable without rows', 'noData', () => shown('DataTable', { data: [] }, '.neko-empty-title')],
  ['DataTable true', 'yes', () => shown('DataTable', { data: [{ on: true }] }, 'td')],
  ['DataTable false', 'no', () => shown('DataTable', { data: [{ on: false }] }, 'td')],
  ['DataTable cell that throws', 'cellFailed', () => shown('DataTable', { data: [{ a: 1 }], columns: [{ key: 'a', render: fails }] }, 'td strong')],
  ['List item that throws', 'itemFailed', () => shown('List', { items: ['a'], render: fails }, '.neko-list-item strong')],
  ['InlineError title', 'error', () => shown('InlineError', { message: 'x' }, 'strong')],
  ['InlineError without an error', 'unknownError', () => shown('InlineError', {}, 'pre')],
  ['ErrorBoundary title', 'renderFailed', async () => {
    ui.render(ui.h(ui.ErrorBoundary, null, ui.h(fails)), root)
    await settle()
    return text('strong')
  }],
  ['component that throws', 'componentFailed', () => {
    ui.render(ui.h(function Broken() { return fails() }), root)
    return text('strong')
  }, { name: 'Broken' }],
  ['AsyncBlock while loading', 'loading', () => shown('AsyncBlock', { load: () => new Promise(() => {}) }, 'p')],
  ['AsyncBlock after a failure', 'loadFailed', async () => {
    ui.render(ui.h(ui.AsyncBlock, { load: fails }), root)
    await settle()
    return text('strong')
  }],
  ['toast promise while it runs', 'loading', () => {
    void ui.showToast.promise(new Promise(() => {}))
    return lastToast()
  }],
  ['toast promise when done', 'done', async () => {
    await ui.showToast.promise(Promise.resolve())
    return lastToast()
  }],
  ['useForm error without a message', 'invalid', async () => {
    let form: any
    ui.render(ui.h(() => {
      form = ui.useForm({}, { validate: () => [{ name: 'port' }] })
      return ui.h('b', null, form.errors.port)
    }), root)
    form.validate()
    await settle()
    return text('b')
  }],
  ...(['h2', 'button:first-child', 'button:last-child'] as const).map((selector, index) => [
    `useConfirm ${['title', 'cancel', 'confirm'][index]}`, (['confirmTitle', 'cancel', 'confirm'] as const)[index]!, () => {
      ui.render(ui.h(() => { void ui.useConfirm()('Sure?'); return null }), root)
      return text(`.neko-modal ${selector}`, document)
    },
  ] as [string, Word, () => unknown]),
  ['ConfirmDialog cancel', 'cancel', () => shown('ConfirmDialog', { open: true }, 'button:first-child')],
  ['ConfirmDialog confirm', 'confirm', () => shown('ConfirmDialog', { open: true }, 'button:last-child')],
  ['Modal without a title', 'dialog', () => {
    ui.render(ui.h(ui.Modal, { open: true }), root)
    return root.querySelector('.neko-modal')!.getAttribute('aria-label')
  }],
  ['ImageUpload', 'uploadImage', () => shown('ImageUpload', {}, 'label span')],
  ['AudioUpload', 'uploadAudio', () => shown('AudioUpload', {}, 'label span')],
  ['VideoUpload', 'uploadVideo', () => shown('VideoUpload', {}, 'label span')],
  ['ImageUpload picture', 'uploadedImage', () => {
    ui.render(ui.h(ui.ImageUpload, { value: ONE_PIXEL }), root)
    return root.querySelector('img')!.getAttribute('alt')
  }],
  ['upload of a file too large', 'fileTooLarge', async () => {
    await chooseFile('ImageUpload', new File([new Uint8Array(1024 * 1024 + 1)], 'a.png'), { maxBytes: 1 })
    return text('.neko-field-error')
  }, { size: 2 }],
  ['upload of a file that cannot be read', 'fileReadFailed', async () => {
    vi.stubGlobal('FileReader', class {
      error = new DOMException('denied by the browser')
      onerror = () => {}
      readAsDataURL() { this.onerror() }
    })
    await chooseFile('ImageUpload', new File(['x'], 'a.png'))
    return text('.neko-field-error')
  }],
  ['ImagePreview without a picture', 'noImage', () => shown('ImagePreview', {}, '.neko-empty-title')],
  ['ImagePreview picture', 'imagePreview', () => {
    ui.render(ui.h(ui.ImagePreview, { src: ONE_PIXEL }), root)
    return root.querySelector('img')!.getAttribute('alt')
  }],
  ['AudioPlayer without a sound', 'noAudio', () => shown('AudioPlayer', {}, '.neko-empty-title')],
  ['VideoPlayer without a video', 'noVideo', () => shown('VideoPlayer', {}, '.neko-empty-title')],
  ['Gallery without pictures', 'noItems', () => shown('Gallery', {}, '.neko-empty-title')],
  ['Gallery picture', 'imageNumber', () => {
    ui.render(ui.h(ui.Gallery, { items: [{ src: ONE_PIXEL }] }), root)
    return root.querySelector('img')!.getAttribute('alt')
  }, { number: 1 }],
  ['ArtifactList without artifacts', 'noArtifacts', () => shown('ArtifactList', {}, '.neko-empty-title')],
  ['ArtifactRenderer file', 'open', () => shown('ArtifactRenderer', { artifact: { type: 'file' } }, 'button')],
  ['FileDownload', 'download', () => shown('FileDownload', { path: '/a.zip' }, 'button')],
  ['RefreshButton', 'refresh', () => shown('RefreshButton', {}, 'button')],
  ['ActionForm without an action', 'actionUnavailable', () => shown('ActionForm', {}, 'strong')],
  ['ActionForm without an action, why', 'actionMissing', () => shown('ActionForm', {}, 'pre')],
  ['ActionForm submit', 'submit', () => shown('ActionForm', { action: { entry_id: 'save' } }, 'button')],
  ['ActionForm after an action', 'actionCompleted', async () => {
    await submitForm({ type: 'string' }, 'x')
    return text('[role=status]')
  }],
  ['ActionForm with a wrong field', 'fixFormErrors', async () => {
    await submitForm({ type: 'string' })
    return text('.neko-action-error')
  }],
  ['ActionForm required', 'fieldRequired', fieldCheck({ type: 'string' }), { field: 'port' }],
  ['ActionForm enum', 'fieldEnum', fieldCheck({ enum: ['a'] }, 'b'), { field: 'port' }],
  ['ActionForm integer', 'fieldInteger', fieldCheck({ type: 'integer' }, 'x'), { field: 'port' }],
  ['ActionForm number', 'fieldNumber', fieldCheck({ type: 'number' }, 'x'), { field: 'port' }],
  ['ActionForm boolean', 'fieldBoolean', fieldCheck({ type: 'boolean' }, 'x'), { field: 'port' }],
  ['ActionForm array', 'fieldArray', fieldCheck({ type: 'array' }, 'x'), { field: 'port' }],
  ['ActionForm object', 'fieldObject', fieldCheck({ type: 'object' }, 'x'), { field: 'port' }],
  ['request the host fails without a reason', 'requestFailed', async () => {
    answer = () => ({ ok: false })
    ui.render(ui.h(ui.RefreshButton), root)
    fireEvent.click(root.querySelector('button')!)
    await settle()
    return text('.neko-action-error')
  }],
  ['request that times out', 'requestTimedOut', () => {
    answer = () => null
    return failure(() => ui.api.call('save', {}, { timeoutMs: 50 }), () => vi.advanceTimersByTimeAsync(50))
  }],
  ['request that is stopped', 'requestCancelled', () => failure(() => ui.api.call('save', {}, { signal: AbortSignal.abort() }))],
  ['document that takes too long', 'documentTimedOut', () => {
    answer = () => null
    return failure(() => ui.api.parseDocument(new File(['x'], 'a.pdf'), { timeoutMs: 50 }), () => vi.advanceTimersByTimeAsync(50))
  }],
  ['confirmation the host never answers', 'confirmTimedOut', async () => {
    answer = () => null
    ui.render(ui.h(ui.ActionButton, { actionId: 'save', confirm: 'Sure?' }), root)
    fireEvent.click(root.querySelector('button')!)
    await vi.advanceTimersByTimeAsync(125_000)
    return text('.neko-action-error')
  }],
  ['copy that does not work', 'clipboardFailed', async () => {
    vi.stubGlobal('navigator', {})
    document.execCommand = () => false
    let clipboard: any
    ui.render(ui.h(() => { clipboard = ui.useClipboard(); return ui.h(ui.InlineError, { error: clipboard.error }) }), root)
    await clipboard.write('x')
    await settle()
    return text('pre')
  }],
]

const fill = (word: string, params: Record<string, unknown> = {}) =>
  word.replace(/\{(\w+)\}/g, (_match, name) => String(params[name]))

beforeEach(() => {
  vi.useFakeTimers()
  vi.spyOn(console, 'error').mockImplementation(() => {})
  answer = () => ({ ok: true, result: {} })
})
afterEach(() => {
  for (const args of listening.splice(0)) window.removeEventListener(...args)
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('default texts of the panel components', () => {
  describe.each(['zh-CN', 'en-US', 'ja', 'ru'] as const)('in %s', (locale) => {
    it.each(PLACES)('%s', async (_place, word, read, params) => {
      install(locale)
      expect(await read()).toBe(fill(PACKS[locale][word], params))
    })
  })

  it.each([
    ['zh-CN', '暂无数据', '是', '刷新', 'port 必须是整数'],
    ['en-US', 'No data', 'Yes', 'Refresh', 'port must be a whole number'],
    ['ja', 'データなし', 'はい', '更新', 'port は整数で入力してください'],
  ])('reads naturally in %s', async (locale, noData, yes, refresh, integer) => {
    install(locale)
    expect(shown('DataTable', { data: [] }, '.neko-empty-title')).toBe(noData)
    expect(shown('DataTable', { data: [{ on: true }] }, 'td')).toBe(yes)
    expect(shown('RefreshButton', {}, 'button')).toBe(refresh)
    expect(await fieldCheck({ type: 'integer' }, 'x')()).toBe(integer)
  })

  it('covers every word, and the runtime has no other text of its own', () => {
    expect(new Set(PLACES.map(([, word]) => word))).toEqual(new Set(WORDS))
    expect(runtimeSource).not.toMatch(/[\u3040-\u30ff\u4e00-\u9fff]/)
  })
})

describe("the author's own texts", () => {
  beforeEach(() => install('ja'))

  it.each<[string, object, string]>([
    ['DataTable', { data: [], emptyText: 'mine' }, '.neko-empty-title'],
    ['InlineError', { title: 'mine', message: 'x' }, 'strong'],
    ['RefreshButton', { label: 'mine' }, 'button'],
    ['FileDownload', { label: 'mine', path: '/a.zip' }, 'button'],
    ['Gallery', { emptyText: 'mine' }, '.neko-empty-title'],
    ['ArtifactList', { emptyText: 'mine' }, '.neko-empty-title'],
    ['ImagePreview', { emptyText: 'mine' }, '.neko-empty-title'],
    ['AudioPlayer', { emptyText: 'mine' }, '.neko-empty-title'],
    ['VideoPlayer', { emptyText: 'mine' }, '.neko-empty-title'],
    ['ImageUpload', { placeholder: 'mine' }, 'label span'],
    ['ConfirmDialog', { open: true, cancelLabel: 'mine' }, 'button:first-child'],
    ['ConfirmDialog', { open: true, confirmLabel: 'mine' }, 'button:last-child'],
    ['AsyncBlock', { load: () => new Promise(() => {}), loadingText: 'mine' }, 'p'],
    ['ActionForm', { action: { id: 'save' }, submitLabel: 'mine' }, 'button'],
  ])('%s %o', (name, props, selector) => {
    expect(shown(name, props, selector)).toBe('mine')
  })

  it('ActionForm successMessage', async () => {
    ui.render(ui.h(ui.ActionForm, { action: { id: 'save' }, successMessage: 'mine' }), root)
    fireEvent.submit(root.querySelector('form')!)
    await settle()
    expect(text('[role=status]')).toBe('mine')
  })

  it('useConfirm title and labels', () => {
    ui.render(ui.h(() => {
      void ui.useConfirm()({ title: 'T', confirmLabel: 'Y', cancelLabel: 'N' })
      return null
    }), root)
    expect(['h2', 'button:first-child', 'button:last-child'].map((selector) => text(`.neko-modal ${selector}`, document))).toEqual(['T', 'N', 'Y'])
  })

  it('a reason the host gives', async () => {
    answer = () => ({ ok: false, error: 'host reason' })
    expect(await failure(() => ui.api.call('save'))).toBe('host reason')
  })
})

describe("the runtime's own errors", () => {
  it('keep an English message for code to compare, whatever the language', async () => {
    install('ja')
    answer = () => null
    const caught = ui.api.call('save', {}, { timeoutMs: 50 }).catch((error: Error) => error)
    await vi.advanceTimersByTimeAsync(50)
    expect((await caught).message).toBe('Hosted surface request timed out')
  })

  it('reach the host log in English, next to the text the host shows', async () => {
    install('ja')
    answer = () => null
    const posted = vi.spyOn(window.parent, 'postMessage')
    ui.render(ui.h(ui.RefreshButton), root)
    fireEvent.click(root.querySelector('button')!)
    await vi.advanceTimersByTimeAsync(30_000)
    const payloads = posted.mock.calls.map(([message]) => message).filter((message) => message.type === 'neko-hosted-surface-error')
    expect(payloads).toEqual([expect.objectContaining({
      payload: expect.objectContaining({ message: 'Hosted surface request timed out', displayMessage: ja.requestTimedOut }),
    })])
  })
})

describe('words handed to a panel', () => {
  it.each(SUPPORTED_LOCALES)('%s has every word, with the same placeholders as English', (locale) => {
    const placeholders = (word: string) => (word.match(/\{\w+\}/g) ?? []).sort()
    expect(Object.keys(PACKS[locale]).sort()).toEqual([...WORDS].sort())
    for (const word of WORDS) {
      expect(PACKS[locale][word].trim(), word).not.toBe('')
      expect(placeholders(PACKS[locale][word]), word).toEqual(placeholders(enUS[word]))
    }
    expect(uiKitWords(locale)).toEqual(PACKS[locale])
  })

  it.each(['fr', '', 'constructor', 'undefined'])('are English for a language we do not have (%j)', (locale) => {
    expect(uiKitWords(locale)).toEqual(enUS)
    install(locale)
    expect(shown('DataTable', { data: [] }, '.neko-empty-title')).toBe('No data')
  })

  it('are English where a language lacks one', () => {
    const { refresh, noData } = ja
    try {
      delete (ja as Partial<HostedUiKitMessages>).refresh
      ja.noData = ''
      install('ja')
      expect(shown('RefreshButton', {}, 'button')).toBe('Refresh')
      expect(shown('DataTable', { data: [] }, '.neko-empty-title')).toBe('No data')
      expect(shown('InlineError', { message: 'x' }, 'strong')).toBe('エラー')
    } finally {
      Object.assign(ja, { refresh, noData })
    }
  })
})
