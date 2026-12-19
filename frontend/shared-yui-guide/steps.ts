export type GuideStepMotion = 'point' | 'click' | 'ellipse'

export type GuideStep = {
  targetId: string
  title: string
  body: string
  route?: string
  motion?: GuideStepMotion
  action?: string
  waitMs?: number
  allowMissing?: boolean
  durationMs?: number
}

/** The runner owns time and cancellation. Navigation, target discovery and
 * presentation belong to the host: no router, component tree or DOM is assumed. */
export interface GuideStepHost<T> {
  findTarget(id: string): T | null
  begin(target: T | null): void
  navigate(route: string): Promise<void>
  dispatchAction(action: string): void
  present(step: GuideStep, target: T): void
  move(target: T, duration: number, current: () => boolean): Promise<unknown>
  ellipse(target: T, duration: number, current: () => boolean): Promise<unknown>
  click(): void
  stop(): void
}

export class GuideStepRunner<T> {
  private readonly host: GuideStepHost<T>
  private cancelled = false
  private cancelWait?: () => void
  private advanceWait?: () => void
  private current = () => !this.cancelled

  constructor(host: GuideStepHost<T>) {
    this.host = host
  }

  cancel() {
    if (this.cancelled) return
    this.cancelled = true
    this.cancelWait?.()
    this.host.stop()
  }

  advance(): boolean {
    if (!this.advanceWait) return false
    this.advanceWait()
    return true
  }

  /** Only the active step can be advanced. Both timers are cleared even on
   * an early skip, so no callback can open the next step's 500ms guard. */
  private wait(delayMs: number, canAdvance = false): Promise<void> {
    if (this.cancelled) return Promise.resolve()
    return new Promise((resolve) => {
      const finish = () => {
        clearTimeout(timeout)
        if (arm !== undefined) clearTimeout(arm)
        this.cancelWait = undefined
        this.advanceWait = undefined
        resolve()
      }
      this.cancelWait = finish
      const timeout = setTimeout(finish, Math.max(0, Math.round(delayMs)))
      const arm = canAdvance ? setTimeout(() => { this.advanceWait = finish }, 500) : undefined
    })
  }

  private async find(step: GuideStep, timeoutMs = 3600) {
    const id = String(step.targetId || '').trim()
    if (!id) return null
    const startedAt = Date.now()
    while (this.current() && Date.now() - startedAt < timeoutMs) {
      const target = this.host.findTarget(id)
      if (target) return target
      await this.wait(80)
    }
    return null
  }

  async play(steps: readonly GuideStep[]): Promise<void> {
    const first = steps[0]
    if (!first || this.cancelled) return
    const initial = await this.find(first, 1200)
    if (this.cancelled) return
    this.host.begin(initial)

    for (const step of steps) {
      if (this.cancelled) return
      const route = String(step.route || '').trim()
      if (route) await this.host.navigate(route)
      if (this.cancelled) return
      const action = String(step.action || '').trim()
      if (action) this.host.dispatchAction(action)
      if (step.waitMs && step.waitMs > 0) await this.wait(step.waitMs)
      else if (step.action) await this.wait(120)
      if (this.cancelled) return

      const target = await this.find(step)
      if (this.cancelled) return
      if (!target) {
        if (step.allowMissing) continue
        throw new Error('Missing tutorial target: ' + (step.targetId || '(unknown)'))
      }

      this.host.present(step, target)
      const durationMs = Math.max(600, Math.round(step.durationMs || 1800))
      const moveDuration = step.motion === 'ellipse' ? 460 : Math.min(700, durationMs)
      await this.host.move(target, moveDuration, this.current)
      if (this.cancelled) return
      if (step.motion === 'ellipse') await this.host.ellipse(target, durationMs, this.current)
      else if (step.motion === 'click') this.host.click()
      if (this.cancelled) return
      await this.wait(Math.max(1200, durationMs), true)
    }
  }
}
