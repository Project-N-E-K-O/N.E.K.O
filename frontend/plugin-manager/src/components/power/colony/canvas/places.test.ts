// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ getColonyLayout: vi.fn(), saveColonyLayout: vi.fn() }))
vi.mock('@/api/console', () => api)

import { flushPlaces, forgetAllPlaces, loadPlaces, putPlaces, resetColonyPlaces, useColonyPlaces } from './places'

/**
 * Where the user moved the groups, as the host keeps it: read once, sent a moment after a move
 * (only what changed, merged into what the host keeps), sent again when it was not taken.
 */
const settle = async () => { for (let i = 0; i < 6; i += 1) await Promise.resolve() }

beforeEach(() => {
  vi.resetAllMocks()
  localStorage.clear()
  resetColonyPlaces()
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
  resetColonyPlaces()
})

describe('the places of the groups, kept by the host', () => {
  it('reads what the host keeps once, and only the groups’ own keys of it', async () => {
    api.getColonyLayout.mockResolvedValue({ positions: { 'colony.group:project:Blog': { x: 30, y: 40 }, 'old-familiar-id': { x: 5, y: 5 } } })
    const { places, loaded } = useColonyPlaces()
    await loadPlaces()
    await loadPlaces()
    expect(api.getColonyLayout).toHaveBeenCalledTimes(1)
    expect(loaded.value).toBe(true)
    expect(places.value).toEqual({ 'colony.group:project:Blog': { x: 30, y: 40 } })
  })

  it('reads again after a read that failed, and is not taken for read meanwhile', async () => {
    api.getColonyLayout.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ positions: {} })
    const { loaded } = useColonyPlaces()
    await loadPlaces()
    expect(loaded.value).toBe(false)
    await loadPlaces()
    expect(api.getColonyLayout).toHaveBeenCalledTimes(2)
    expect(loaded.value).toBe(true)
  })

  it('sends a move a moment later, several as one, only what changed, merged into what the host keeps', async () => {
    api.saveColonyLayout.mockResolvedValue({ positions: {} })
    putPlaces({ 'colony.group:project:Blog': { x: 20, y: 30 } })
    putPlaces({ 'colony.group:loose': { x: 70, y: 60 } })
    await vi.advanceTimersByTimeAsync(399)
    expect(api.saveColonyLayout).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    await settle()
    expect(api.saveColonyLayout).toHaveBeenCalledTimes(1)
    expect(api.saveColonyLayout).toHaveBeenCalledWith(
      { 'colony.group:project:Blog': { x: 20, y: 30 }, 'colony.group:loose': { x: 70, y: 60 } }, { merge: true },
    )
    // Taken: nothing is sent again.
    await flushPlaces()
    expect(api.saveColonyLayout).toHaveBeenCalledTimes(1)
  })

  it('forgets a group’s place by sending nothing for it', async () => {
    api.saveColonyLayout.mockResolvedValue({ positions: {} })
    const { places } = useColonyPlaces()
    putPlaces({ 'colony.group:project:Blog': { x: 20, y: 30 } })
    putPlaces({ 'colony.group:project:Blog': null })
    expect(places.value['colony.group:project:Blog']).toBeUndefined()
    await vi.advanceTimersByTimeAsync(400)
    await settle()
    expect(api.saveColonyLayout).toHaveBeenCalledWith({ 'colony.group:project:Blog': null }, { merge: true })
  })

  it('sends again what was not taken, and says so to whoever asked to be told', async () => {
    api.saveColonyLayout.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ positions: {} })
    const told: unknown[] = []
    const { dirty } = useColonyPlaces()
    putPlaces({ 'colony.group:loose': { x: 10, y: 10 } }, failure => told.push(failure))
    await vi.advanceTimersByTimeAsync(400)
    await settle()
    expect(told).toHaveLength(1)
    expect(dirty.value).toBe(true)
    await flushPlaces()
    await settle()
    expect(api.saveColonyLayout).toHaveBeenCalledTimes(2)
    expect(api.saveColonyLayout.mock.calls[1]![0]).toEqual({ 'colony.group:loose': { x: 10, y: 10 } })
    expect(dirty.value).toBe(false)
  })

  it('keeps what was changed here over what the host answers meanwhile', async () => {
    let answer!: (value: unknown) => void
    api.getColonyLayout.mockReturnValue(new Promise(resolve => { answer = resolve }))
    api.saveColonyLayout.mockRejectedValue(new Error('offline'))
    const { places } = useColonyPlaces()
    const reading = loadPlaces()
    putPlaces({ 'colony.group:project:Blog': { x: 55, y: 45 }, 'colony.group:loose': null })
    answer({ positions: { 'colony.group:project:Blog': { x: 10, y: 10 }, 'colony.group:loose': { x: 90, y: 90 }, 'colony.group:channels': { x: 50, y: 20 } } })
    await reading
    expect(places.value).toEqual({ 'colony.group:project:Blog': { x: 55, y: 45 }, 'colony.group:channels': { x: 50, y: 20 } })
  })

  it('sends one request after the other, a later change of a key in a later one', async () => {
    const answers: Array<(value: unknown) => void> = []
    api.saveColonyLayout.mockImplementation(() => new Promise(resolve => { answers.push(resolve) }))
    putPlaces({ 'colony.group:project:Blog': { x: 20, y: 30 } })
    await vi.advanceTimersByTimeAsync(400)
    await settle()
    expect(answers).toHaveLength(1)
    // Moved again while the first request is on its way: waits for it, then sends the latest only.
    putPlaces({ 'colony.group:project:Blog': { x: 25, y: 35 } })
    await vi.advanceTimersByTimeAsync(400)
    await settle()
    expect(answers).toHaveLength(1)
    answers[0]!({ positions: {} })
    await settle()
    expect(answers).toHaveLength(2)
    expect(api.saveColonyLayout.mock.calls[1]![0]).toEqual({ 'colony.group:project:Blog': { x: 25, y: 35 } })
    answers[1]!({ positions: {} })
    await settle()
  })

  it('keeps a move the host took while the first read was on its way over what that read brings', async () => {
    let answer: (value: unknown) => void = () => {}
    api.getColonyLayout.mockReturnValue(new Promise(resolve => { answer = resolve }))
    api.saveColonyLayout.mockResolvedValue({ positions: {} })
    const { places } = useColonyPlaces()
    const reading = loadPlaces()
    putPlaces({ 'colony.group:project:Blog': { x: 20, y: 30 }, 'colony.group:loose': null })
    await flushPlaces()
    expect(api.saveColonyLayout).toHaveBeenCalledTimes(1)
    // The read answers late, with what the host kept before the move.
    answer({ positions: { 'colony.group:project:Blog': { x: 80, y: 80 }, 'colony.group:loose': { x: 10, y: 10 }, 'colony.group:channels': { x: 50, y: 50 } } })
    await reading
    expect(places.value).toEqual({ 'colony.group:project:Blog': { x: 20, y: 30 }, 'colony.group:channels': { x: 50, y: 50 } })
  })

  it('tidied before the host was read: forgets every group the host keeps once it is read', async () => {
    let answer: (value: unknown) => void = () => {}
    api.getColonyLayout.mockReturnValue(new Promise(resolve => { answer = resolve }))
    api.saveColonyLayout.mockResolvedValue({ positions: {} })
    const reading = loadPlaces()
    forgetAllPlaces(['colony.group:project:Blog'])
    await flushPlaces()
    expect(api.saveColonyLayout).toHaveBeenLastCalledWith({ 'colony.group:project:Blog': null }, { merge: true })
    // A group not shown now, kept by the host: forgotten too, once the read tells of it. Nothing else of the host's is.
    answer({ positions: { 'colony.group:project:Blog': { x: 80, y: 80 }, 'colony.group:project:Away': { x: 10, y: 10 }, 'old-familiar-id': { x: 5, y: 5 } } })
    await reading
    await flushPlaces()
    expect(api.saveColonyLayout).toHaveBeenLastCalledWith({ 'colony.group:project:Away': null }, { merge: true })
    expect(useColonyPlaces().places.value).toEqual({})
  })

  it('tidied before the host was read, then a group moved and taken: that move is not forgotten once read', async () => {
    let answer: (value: unknown) => void = () => {}
    api.getColonyLayout.mockReturnValue(new Promise(resolve => { answer = resolve }))
    // Taken, and nothing said of the rest.
    api.saveColonyLayout.mockResolvedValue({ success: true })
    const reading = loadPlaces()
    forgetAllPlaces([])
    putPlaces({ 'colony.group:project:Blog': { x: 20, y: 30 } })
    await flushPlaces()
    // The read answers with what the host kept before the tidying.
    answer({ positions: { 'colony.group:project:Blog': { x: 80, y: 80 }, 'colony.group:project:Away': { x: 10, y: 10 } } })
    await reading
    await flushPlaces()
    expect(api.saveColonyLayout).toHaveBeenLastCalledWith({ 'colony.group:project:Away': null }, { merge: true })
    expect(useColonyPlaces().places.value).toEqual({ 'colony.group:project:Blog': { x: 20, y: 30 } })
  })

  it('tidied once the host was read: forgets what it keeps at once, and nothing more after', async () => {
    api.getColonyLayout.mockResolvedValue({ positions: { 'colony.group:project:Away': { x: 10, y: 10 } } })
    api.saveColonyLayout.mockResolvedValue({ positions: {} })
    await loadPlaces()
    forgetAllPlaces(['colony.group:project:Blog'])
    await flushPlaces()
    expect(api.saveColonyLayout).toHaveBeenCalledTimes(1)
    expect(api.saveColonyLayout).toHaveBeenCalledWith({ 'colony.group:project:Away': null, 'colony.group:project:Blog': null }, { merge: true })
  })

  it('sends again after a reload what was not taken before it, and keeps nothing once it is taken', async () => {
    api.saveColonyLayout.mockRejectedValue(new Error('offline'))
    putPlaces({ 'colony.group:project:Blog': { x: 20, y: 30 }, 'colony.group:loose': null })
    await flushPlaces()
    // The page is loaded anew (nothing of it is left but what this browser keeps).
    resetColonyPlaces()
    api.getColonyLayout.mockResolvedValue({ positions: { 'colony.group:project:Blog': { x: 80, y: 80 }, 'colony.group:loose': { x: 5, y: 5 } } })
    api.saveColonyLayout.mockReset().mockResolvedValue({ positions: {} })
    const { places } = useColonyPlaces()
    await loadPlaces()
    // What was not taken stands over what the host still keeps, and is sent again.
    expect(places.value).toEqual({ 'colony.group:project:Blog': { x: 20, y: 30 } })
    await vi.advanceTimersByTimeAsync(400)
    await settle()
    expect(api.saveColonyLayout).toHaveBeenCalledWith({ 'colony.group:project:Blog': { x: 20, y: 30 }, 'colony.group:loose': null }, { merge: true })
    // Taken: another reload sends nothing.
    resetColonyPlaces()
    api.saveColonyLayout.mockClear()
    await loadPlaces()
    await vi.advanceTimersByTimeAsync(400)
    await settle()
    expect(api.saveColonyLayout).not.toHaveBeenCalled()
  })

  it('keeps what waits in one record all pages share, and takes out of it only what this page saw taken', async () => {
    // Another tab's move of the loose ones waits there, and an older one of Blog.
    localStorage.setItem('nk.colony.places.waiting', JSON.stringify({ 'colony.group:loose': { x: 1, y: 2 }, 'colony.group:project:Blog': { x: 9, y: 9 } }))
    api.saveColonyLayout.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ success: true })
    putPlaces({ 'colony.group:project:Blog': { x: 20, y: 30 } })
    await flushPlaces()
    const kept = () => JSON.parse(localStorage.getItem('nk.colony.places.waiting') ?? 'null')
    // Not taken yet: merged in by its key; the other tab's stays.
    expect(kept()).toEqual({ 'colony.group:loose': { x: 1, y: 2 }, 'colony.group:project:Blog': { x: 20, y: 30 } })
    await flushPlaces()
    // Taken: only that key goes.
    expect(kept()).toEqual({ 'colony.group:loose': { x: 1, y: 2 } })
  })

  it('writes only what was changed just now into the shared record, not what waits here from before', async () => {
    api.saveColonyLayout.mockRejectedValue(new Error('offline'))
    putPlaces({ 'colony.group:loose': { x: 10, y: 10 } })
    await flushPlaces()
    // Another tab moves the loose ones on afterwards.
    const shared = JSON.parse(localStorage.getItem('nk.colony.places.waiting')!)
    localStorage.setItem('nk.colony.places.waiting', JSON.stringify({ ...shared, 'colony.group:loose': { x: 20, y: 20 } }))
    // This one moves Blog: its older move of the loose ones is not written back over the newer one.
    putPlaces({ 'colony.group:project:Blog': { x: 5, y: 5 } })
    expect(JSON.parse(localStorage.getItem('nk.colony.places.waiting')!)).toEqual({
      'colony.group:loose': { x: 20, y: 20 }, 'colony.group:project:Blog': { x: 5, y: 5 },
    })
  })

  it('leaves a key in the shared record that another tab changed since this one sent it', async () => {
    api.saveColonyLayout.mockResolvedValue({ success: true })
    putPlaces({ 'colony.group:loose': { x: 10, y: 10 } })
    // Another tab moves the loose ones on before this one's request is taken.
    localStorage.setItem('nk.colony.places.waiting', JSON.stringify({ 'colony.group:loose': { x: 20, y: 20 } }))
    await flushPlaces()
    expect(JSON.parse(localStorage.getItem('nk.colony.places.waiting')!)).toEqual({ 'colony.group:loose': { x: 20, y: 20 } })
  })

  it('starts from a shared record it cannot read as from none, and writes it anew', async () => {
    localStorage.setItem('nk.colony.places.waiting', '{')
    api.getColonyLayout.mockResolvedValue({ positions: {} })
    api.saveColonyLayout.mockRejectedValue(new Error('offline'))
    await loadPlaces()
    putPlaces({ 'colony.group:loose': { x: 3, y: 4 } })
    expect(JSON.parse(localStorage.getItem('nk.colony.places.waiting')!)).toEqual({ 'colony.group:loose': { x: 3, y: 4 } })
  })

  it('starts from nothing again once reset', async () => {
    api.getColonyLayout.mockResolvedValue({ positions: { 'colony.group:loose': { x: 1, y: 2 } } })
    const { places, loaded } = useColonyPlaces()
    await loadPlaces()
    putPlaces({ 'colony.group:project:Blog': { x: 3, y: 4 } })
    resetColonyPlaces()
    expect(places.value).toEqual({})
    expect(loaded.value).toBe(false)
    await vi.advanceTimersByTimeAsync(1000)
    expect(api.saveColonyLayout).not.toHaveBeenCalled()
  })
})
