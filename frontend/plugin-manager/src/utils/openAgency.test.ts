// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'

/** An agency window as this one sees it: `go` where the application stands in it. */
const agencyWindow = (go?: (page: string) => void) => ({ closed: false, focus: vi.fn(), postMessage: vi.fn(), ...(go ? { nekoAgencyGo: go } : {}) })

describe('the window of the agency', () => {
  let open: MockInstance<typeof window.open>
  let agency: typeof import('./openAgency')
  beforeEach(async () => {
    vi.resetModules()
    agency = await import('./openAgency')
    open = vi.spyOn(window, 'open')
  })
  afterEach(() => open.mockRestore())

  it('goes to another page by itself while it stands, and comes to the front', () => {
    const go = vi.fn()
    const there = agencyWindow(go)
    open.mockReturnValue(there as unknown as Window)
    agency.openAgency('one')
    expect(open).toHaveBeenCalledTimes(1)
    expect(go).not.toHaveBeenCalled()
    there.focus.mockClear()
    agency.openAgency('two/a')
    agency.openSummon()
    agency.openSummon('codex')
    expect(go.mock.calls).toEqual([['/s/two%2Fa'], ['/summon'], ['/summon?kind=codex&step=what']])
    expect(there.focus).toHaveBeenCalledTimes(3)
    // Loaded anew, it would lose sight of what is under way in it.
    expect(open).toHaveBeenCalledTimes(1)
  })

  it('is opened at the page where nothing in it can take that: closed, still loading, or at a page that is not ours', () => {
    const loading = agencyWindow()
    const elsewhere = { ...agencyWindow(), get nekoAgencyGo(): never { throw new DOMException('Blocked a frame', 'SecurityError') } }
    const closed = { ...agencyWindow(vi.fn()), closed: true }
    for (const there of [loading, elsewhere, closed]) {
      open.mockClear()
      open.mockReturnValue(there as unknown as Window)
      agency.openAgency('one')
      agency.openAgency('two')
      expect(open.mock.calls.map(call => String(call[0]).replace(/^.*agency/, ''))).toEqual(['/s/one', '/s/two'])
    }
  })

  describe('opened from the main page, where nobody here has hold of it', () => {
    /** As the browser has them: by name, all pages of one origin alike. */
    let held: string[]
    let on: Set<Channel>
    class Channel {
      onmessage: ((event: { data: unknown }) => void) | null = null
      constructor(readonly name: string) { on.add(this) }
      postMessage(data: unknown) { for (const each of on) if (each !== this && each.name === this.name) each.onmessage?.({ data }) }
      close() { on.delete(this) }
    }
    const locks = {
      query: async () => ({ held: held.map((name) => ({ name })) }),
      request: async (name: string, _how: unknown, during: () => Promise<void>) => { held.push(name); await during(); held.splice(held.indexOf(name), 1) },
    }
    const settle = () => new Promise((done) => setTimeout(done))
    const restore = vi.fn()
    beforeEach(() => {
      held = []
      on = new Set()
      restore.mockClear()
      Object.defineProperty(navigator, 'locks', { configurable: true, value: locks })
      vi.stubGlobal('BroadcastChannel', Channel)
    })
    afterEach(() => {
      Reflect.deleteProperty(navigator, 'locks')
      Reflect.deleteProperty(window, 'nekoWindowControl')
      vi.unstubAllGlobals()
    })

    it('is found by its name in a browser, and not loaded anew', async () => {
      const go = vi.fn()
      agency.standAsAgency(vi.fn())
      const there = agencyWindow(go)
      open.mockReturnValue(there as unknown as Window)
      agency.openAgency()
      await settle()
      // With no address: with one it would be loaded anew, and at its first page.
      expect(open.mock.calls.map((call) => call.slice(0, 2))).toEqual([['', 'neko_agency']])
      expect(there.focus).toHaveBeenCalledOnce()
      expect(go).not.toHaveBeenCalled()
      // From here on this one has hold of it.
      agency.openAgency('one')
      expect(go.mock.calls).toEqual([['/s/one']])
      expect(open).toHaveBeenCalledTimes(1)
    })

    it('goes where it is asked to the first time as well, and is opened there where that name is of an empty one', async () => {
      const go = vi.fn()
      agency.standAsAgency(vi.fn())
      open.mockReturnValueOnce(agencyWindow(go) as unknown as Window)
      agency.openSummon()
      await settle()
      expect([open.mock.calls.length, go.mock.calls]).toEqual([1, [['/summon']]])

      vi.resetModules()
      const another = await import('./openAgency')
      open.mockClear()
      open.mockReturnValue(agencyWindow() as unknown as Window)
      for (const session of [undefined, 'one']) {
        another.openAgency(session)
        await settle()
        if (!session) expect(open.mock.calls.map((call) => String(call[0]).replace(/^.*agency/, '@'))).toEqual(['', '@'])
      }
      expect(open.mock.lastCall![0]).toMatch(/agency\/s\/one$/)
    })

    it('is opened once where nobody has it open, however often it is pressed before that is known', async () => {
      const there = agencyWindow()
      open.mockReturnValue(there as unknown as Window)
      agency.openAgency()
      agency.openAgency()
      await settle()
      expect(open.mock.calls.map((call) => String(call[0]).replace(/^.*agency/, '@'))).toEqual(['@'])
      expect(there.focus).toHaveBeenCalledTimes(2)
    })

    it('goes there and comes to the front by itself on the desktop, with no window opened for it', async () => {
      Object.assign(window, { nekoWindowControl: { restore } })
      const go = vi.fn()
      const leave = agency.standAsAgency(go)
      agency.openAgency()
      await settle()
      expect([go.mock.calls, restore.mock.calls.length]).toEqual([[], 1])
      agency.openAgency('one')
      agency.openSummon('codex')
      await settle()
      expect([go.mock.calls, restore.mock.calls.length]).toEqual([[['/s/one'], ['/summon?kind=codex&step=what']], 3])
      expect(open).not.toHaveBeenCalled()
      // It is gone: there is nobody to ask, and it is opened.
      leave()
      await settle()
      open.mockReturnValue(agencyWindow() as unknown as Window)
      agency.openAgency('two')
      await settle()
      expect(open.mock.calls.map((call) => String(call[0]).replace(/^.*agency/, ''))).toEqual(['/s/two'])
      expect(on.size).toBe(0)
    })
  })
})
