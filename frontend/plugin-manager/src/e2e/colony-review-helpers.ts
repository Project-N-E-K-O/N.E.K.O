import { expect, type Page } from '@playwright/test'

/** What the colony's frame loop says of each familiar (`ColonyEngine.debug`). */
export interface ColonyCat {
  id: string
  group: string
  x: number
  y: number
  size: number
  ax: number
  ay: number
  kind: string
  held: boolean
  hold: boolean
  body: boolean
  attached: boolean
  carry: boolean
}
export interface ColonyDebug {
  cats: ColonyCat[]
  pads: Record<string, { cx: number; cy: number }>
  running: boolean
  manual: boolean
  pending: string[]
  s: number
  W: number
  H: number
}

const FIELD = '[data-testid="colony-field"]'

/** The canvas is laid out and its frame loop (loaded after the first screen) has taken over. */
export async function colonyReady(page: Page) {
  await expect(page.locator(`${FIELD}.is-ready`)).toBeVisible()
  // The frame loop is there and has drawn its first frame: every familiar on the canvas stands somewhere
  // (an empty canvas is ready as it is).
  await expect
    .poll(() =>
      page.locator(FIELD).evaluate((el) => {
        const engine = (el as unknown as { __colony?: { debug(): { cats: Array<{ id: string; x: number; y: number }> } } }).__colony
        if (!engine) return false
        const shown = el.querySelectorAll('.cc-cat:not(.is-leaving)').length
        const cats = engine.debug().cats
        return cats.length === shown && cats.every((cat) => Number.isFinite(cat.x) && Number.isFinite(cat.y))
      })
    )
    .toBe(true)
}

/** What the frame loop says now. */
export function colonyDebug(page: Page): Promise<ColonyDebug> {
  return page
    .locator(FIELD)
    .evaluate((el) => (el as unknown as { __colony: { debug(): ColonyDebug } }).__colony.debug())
}

/** Hold strolls and hops back, so that only what a test does moves anybody. */
export async function quietColony(page: Page) {
  await page
    .locator(FIELD)
    .evaluate((el) => (el as unknown as { __colony: { pauseLife(paused: boolean): void } }).__colony.pauseLife(true))
}

/**
 * Where a familiar's body is on the page: the part of its square that is pressed and dragged
 * (`.cc-cat::before`, 16%–84% across and 38%–90% down).
 */
export async function bodyPoint(page: Page, id: string) {
  const box = (await page.locator(`[data-cat="${id}"]`).boundingBox())!
  return { x: box.x + box.width * 0.5, y: box.y + box.height * 0.64 }
}

/** Press a familiar's body, move it by (dx, dy) in steps, and keep holding it. */
export async function pickUp(page: Page, id: string, dx: number, dy: number, steps = 12) {
  const at = await bodyPoint(page, id)
  await page.mouse.move(at.x, at.y)
  await page.mouse.down()
  await page.mouse.move(at.x + 6, at.y + 4, { steps: 2 })
  await page.mouse.move(at.x + dx, at.y + dy, { steps })
  return { x: at.x + dx, y: at.y + dy }
}

/**
 * Where the pointer has to be for the body of the one it holds (which hangs below it) to be at a point of the
 * gate's mouth: `across` and `down` from its middle, 1 being the rim.
 */
export async function handForGate(page: Page, id: string, across = 0, down = 0) {
  const mouth = (await page.locator('[data-gate-mouth]').boundingBox())!
  const size = await page.locator(FIELD).evaluate((el, cat) =>
    (el as unknown as { __colony: { scene: { layout: { cats: Array<{ id: string; size: number }> } } } }).__colony.scene.layout.cats.find((each) => each.id === cat)!.size, id)
  return { x: mouth.x + (mouth.width / 2) * (1 + across), y: mouth.y + (mouth.height / 2) * (1 + down) - size * 0.35, mouth, size }
}

/** Nobody held, nobody waiting to gather or on the way back: everyone on their pads. */
export async function colonySettled(page: Page, timeout = 15_000) {
  await expect
    .poll(
      async () => {
        const d = await colonyDebug(page)
        return !d.pending.length && d.cats.every((cat) => !cat.held && !cat.hold && !cat.body && cat.attached)
      },
      { timeout }
    )
    .toBe(true)
}

/** The middle of a group, from where its familiars stand (not counting strolls), in pixels of the canvas. */
export async function groupMiddle(page: Page, group: string) {
  const d = await colonyDebug(page)
  const mine = d.cats.filter((cat) => cat.group === group)
  return {
    x: mine.reduce((sum, cat) => sum + cat.ax, 0) / mine.length,
    y: mine.reduce((sum, cat) => sum + cat.ay, 0) / mine.length,
    s: d.s,
    W: d.W,
    H: d.H,
  }
}
