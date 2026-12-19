import { afterEach, describe, expect, it, vi } from 'vitest'
import { GuideStepRunner, type GuideStepHost } from '../../../shared-yui-guide/steps'

function makeRunner() {
  const host = {
    findTarget: vi.fn((id: string) => id === 'absent' ? null : id),
    begin: vi.fn(),
    navigate: vi.fn(async () => {}),
    dispatchAction: vi.fn(),
    present: vi.fn(),
    move: vi.fn(async () => true),
    ellipse: vi.fn(async () => {}),
    click: vi.fn(),
    stop: vi.fn(),
  } satisfies GuideStepHost<string>
  return { host, runner: new GuideStepRunner<string>(host) }
}

const step = { targetId: 'button', title: 'Start', body: 'Hello' }

describe('guide step sequence', () => {
  afterEach(() => vi.useRealTimers())

  it('dispatches after navigation, shows each target and guards early input per step', async () => {
    vi.useFakeTimers()
    const { host, runner } = makeRunner()
    const play = runner.play([
      { ...step, route: '/plugins', action: 'open', motion: 'click', durationMs: 1000 },
      { ...step, targetId: 'panel', motion: 'ellipse', durationMs: 1500 },
    ])
    await vi.advanceTimersByTimeAsync(119)
    expect(host.begin).toHaveBeenCalledWith('button')
    expect(host.navigate).toHaveBeenCalledWith('/plugins')
    expect(host.navigate).toHaveBeenCalledBefore(host.dispatchAction)
    expect(host.dispatchAction).toHaveBeenCalledWith('open')
    expect(host.move).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(host.move).toHaveBeenCalledWith('button', 700, expect.any(Function))
    expect(host.click).toHaveBeenCalledOnce()
    expect(runner.advance()).toBe(false)
    await vi.advanceTimersByTimeAsync(500)
    expect(runner.advance()).toBe(true)
    await vi.advanceTimersByTimeAsync(0)
    expect(host.move).toHaveBeenLastCalledWith('panel', 460, expect.any(Function))
    expect(host.ellipse).toHaveBeenCalledWith('panel', 1500, expect.any(Function))
    expect(runner.advance()).toBe(false)
    await vi.advanceTimersByTimeAsync(1500)
    await play
    expect(vi.getTimerCount()).toBe(0)
  })

  it('releases an outstanding target poll when cancelled, without resurrecting the overlay', async () => {
    vi.useFakeTimers()
    const { host, runner } = makeRunner()
    const play = runner.play([{ ...step, targetId: 'absent' }])
    await vi.advanceTimersByTimeAsync(75)
    runner.cancel()
    runner.cancel()
    await play
    expect(vi.getTimerCount()).toBe(0)
    expect(host.stop).toHaveBeenCalledOnce()
    expect(host.begin).not.toHaveBeenCalled()
    expect(host.present).not.toHaveBeenCalled()
    expect(runner.advance()).toBe(false)
  })

  it('skips optional missing targets and rejects a required missing target', async () => {
    vi.useFakeTimers()
    const { host, runner } = makeRunner()
    const play = runner.play([
      { ...step, targetId: 'absent', allowMissing: true },
      step,
      { ...step, targetId: 'absent' },
    ])
    const rejected = expect(play).rejects.toThrow('absent')
    await vi.runAllTimersAsync()
    await rejected
    expect(host.present).toHaveBeenCalledExactlyOnceWith(step, 'button')
    expect(vi.getTimerCount()).toBe(0)
  })
})
