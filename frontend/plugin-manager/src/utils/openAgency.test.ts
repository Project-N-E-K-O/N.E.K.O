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
})
