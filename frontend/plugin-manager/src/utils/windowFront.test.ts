// @vitest-environment happy-dom
import { afterEach, beforeAll, expect, it, vi } from 'vitest'
import { comeWhenAsked, front } from './windowFront'

const restore = vi.fn()
const RESTORE = { type: 'neko:restore-window' }
const mainPage = 'http://127.0.0.1:48911'
const elsewhere = 'https://main.example'

function told(data: unknown, origin: string, source: Window | null = window) {
  restore.mockClear()
  window.dispatchEvent(new MessageEvent('message', { data, origin, source }))
  return restore.mock.calls.length
}

beforeAll(() => {
  Object.assign(window, { nekoWindowControl: { restore } })
  comeWhenAsked()
})
afterEach(() => { Object.defineProperty(window, 'opener', { configurable: true, value: null }) })

it('comes when the main page asks, also where another window has opened it again since', () => {
  // The API settings or the agency: `window.opener` is theirs by then, and the main page still has its own handle.
  Object.defineProperty(window, 'opener', { configurable: true, value: {} })
  for (const origin of [mainPage, 'http://localhost:48911', window.location.origin]) expect(told(RESTORE, origin), origin).toBe(1)
})

it('comes when what opened it asks, on whatever machine that is', () => {
  const opener = {} as Window
  expect(told(RESTORE, elsewhere, opener)).toBe(0)
  Object.defineProperty(window, 'opener', { configurable: true, value: opener })
  expect(told(RESTORE, elsewhere, opener)).toBe(1)
})

it('stays for anybody else, and for anything else', () => {
  // Without an opener both are null: that is not the same window.
  expect(told(RESTORE, elsewhere, null)).toBe(0)
  expect(told(RESTORE, 'null')).toBe(0)
  for (const data of [{ type: 'neko:restore-window-if-minimized' }, 'neko:restore-window', null]) expect(told(data, window.location.origin)).toBe(0)
})

it('outlives a shell that refuses', async () => {
  restore.mockRejectedValueOnce(new Error('no such channel'))
  window.dispatchEvent(new MessageEvent('message', { data: RESTORE, origin: window.location.origin }))
  await Promise.resolve()
})

it('asks another window by message as well as by focus', () => {
  const other = { focus: vi.fn(), postMessage: vi.fn() }
  front(other as unknown as Window)
  expect(other.postMessage).toHaveBeenCalledWith(RESTORE, window.location.origin)
  expect(other.focus).toHaveBeenCalledOnce()
})
