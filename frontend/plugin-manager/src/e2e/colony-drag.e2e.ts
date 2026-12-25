import { expect, test, type CDPSession, type Page, type Route } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis } from './plugin-manager-test-helpers'
import { bodyPoint, colonyDebug, colonyReady, colonySettled, groupMiddle, handForGate, pickUp, quietColony } from './colony-review-helpers'

// The colony of the home page in a real browser: what a pointer does there goes through the
// browser's own events and the frame loop, which a made-up DOM does not have.

const card = (over: Record<string, unknown> = {}) => ({
  id: 'lead', name: 'Blog', kind: 'project', lanlan_name: 'Lan', runtime: 'builtin', workdir: 'D:/blog',
  preset: 'boss', avatar: 'boss', label: '', description: '', title: '', duty: '', duty_by: '', doing: '',
  state: 'idle', leader: true, parent: null, model: 'agent-model', commission: null, ...over,
})
const project = (name: string, members: unknown[]) => ({
  name, description: '', workdir: `D:/${name}`, archived: false, done_today: 0, members,
})
/** A project of four (a leader and three it started) and one of one. */
const blog = () => project('Blog', [
  card(),
  card({ id: 'w1', preset: 'worker', avatar: 'worker', leader: false, parent: 'lead', state: 'working' }),
  card({ id: 'w2', preset: 'scout', avatar: 'scout', leader: false, parent: 'lead', state: 'working' }),
  card({ id: 'w3', preset: 'general', avatar: 'general', leader: false, parent: 'lead', state: 'working' }),
])
const notes = () => project('Notes', [card({ id: 'notes', name: 'Notes' })])

async function setup(page: Page, board: () => unknown, layout?: (route: Route) => unknown) {
  await stubCorePluginManagerApis(page)
  await page.addInitScript(() => localStorage.setItem('locale', 'en-US'))
  await page.route('**/console/board*', (route) => route.fulfill({ json: board() }))
  await page.route('**/console/waits*', (route) => route.fulfill({ json: { success: true, waits: [], more: false } }))
  await page.route('**/console/commissions?*', (route) => route.fulfill({ json: { success: true, commissions: [], more: false } }))
  if (layout) await page.route('**/console/colony/layout*', layout)
}
const both = () => ({ success: true, revision: 'two', projects: [blog(), notes()], loose: [] })

/** A point on a group's pad that is no familiar's body (searched on a grid). */
async function padPoint(page: Page, key: string) {
  return page.locator(`[data-pad="${key}"]`).evaluate((pad) => {
    const box = pad.getBoundingClientRect()
    let best: { x: number; y: number } | null = null
    for (let j = 1; j < 20 && !best; j += 1) {
      for (let i = 1; i < 20 && !best; i += 1) {
        // Low on the pad first: above its familiars hang their tags and marks.
        const x = box.left + (box.width * i) / 20
        const y = box.bottom - (box.height * j) / 20
        if (document.elementFromPoint(x, y) === pad) best = { x, y }
      }
    }
    return best
  })
}

test('the gate closes when the project of the familiar that is held is put away elsewhere', async ({ page }) => {
  // Two projects at first; then only the other one, as when the first was put away in another window.
  let blogIsThere = true
  await setup(page, () => ({
    success: true, revision: blogIsThere ? 'with-blog' : 'without-blog',
    projects: [...(blogIsThere ? [project('Blog', [card()])] : []), notes()], loose: [],
  }))
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  const gate = page.getByTestId('colony-gate')
  await expect(gate).not.toHaveClass(/(^|\s)on(\s|$)/)
  await pickUp(page, 'lead', 40, 30, 5)
  await expect(gate).toHaveClass(/(^|\s)on(\s|$)/)

  // Its project goes while it is held: the next reading of the board takes the group away.
  blogIsThere = false
  await expect(page.locator('[data-tag="project:Blog"]')).toHaveCount(0, { timeout: 10_000 })
  await expect(page.locator('[data-tag="project:Notes"]')).toBeVisible()
  await expect(gate).not.toHaveClass(/(^|\s)on(\s|$)/)
  await page.mouse.up()
  // Nothing is asked about a project that is not there, and the other familiar can be picked up as before.
  await expect(page.getByTestId('colony-part-confirm')).toHaveCount(0)
  await pickUp(page, 'notes', 40, 30, 5)
  await expect(gate).toHaveClass(/(^|\s)on(\s|$)/)
  await page.mouse.up()
  await expect(gate).not.toHaveClass(/(^|\s)on(\s|$)/)
})

test('a familiar let go in the gate is drawn in, asks to put its project away, and comes out again when that is refused', async ({ page }) => {
  await setup(page, both)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await quietColony(page)
  const gate = page.getByTestId('colony-gate')
  const cat = page.locator('[data-cat="w1"]')
  await pickUp(page, 'w1', 30, 20, 4)
  await expect(gate).toHaveClass(/(^|\s)on(\s|$)/)
  await expect(gate.locator('.gate__whirl').first()).toBeVisible()
  // The pointer in the mouth is not enough: the body hangs below it, still outside.
  const low = await handForGate(page, 'w1')
  await page.mouse.move(low.mouth.x + low.mouth.width / 2, low.mouth.y + low.mouth.height - 6, { steps: 8 })
  await expect(gate).toHaveClass(/is-near/)
  await expect(gate).not.toHaveClass(/is-over/)
  // The body in the mouth, near its upper rim: the pointer is above it, outside, and it counts.
  const high = await handForGate(page, 'w1', 0, -0.8)
  expect(high.y).toBeLessThan(high.mouth.y)
  await page.mouse.move(high.x, high.y, { steps: 8 })
  await expect(gate).toHaveClass(/is-over/)
  // The one held is drawn before the gate, and the gate before everyone else.
  const order = await page.evaluate(() => {
    const z = (el: Element) => Number(getComputedStyle(el).zIndex)
    const gateZ = z(document.querySelector('[data-colony-gate]')!)
    return { held: z(document.querySelector('[data-cat="w1"]')!) - gateZ, others: [...document.querySelectorAll('[data-cat]:not([data-cat="w1"])')].map((el) => z(el) - gateZ) }
  })
  expect(order.held).toBeGreaterThan(0)
  expect(Math.max(...order.others)).toBeLessThan(0)
  await page.mouse.up()
  await expect(page.getByTestId('colony-part-confirm')).toBeVisible()
  await expect(page.getByRole('dialog')).toContainText('Blog')
  // Inside while the user is asked, the gate open.
  await expect(cat).toHaveCSS('opacity', '0')
  await expect(gate).toHaveClass(/(^|\s)on(\s|$)/)
  // Putting a project away is never what Enter does by itself.
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('colony-part-confirm')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  // Not put away: it comes out and walks back; nothing gathers around where it was let go.
  await colonySettled(page)
  await expect(cat).toHaveCSS('opacity', '1')
  await expect(gate).not.toHaveClass(/(^|\s)on(\s|$)/)
  // Closed, it stands still: nothing goes on turning where nobody sees it.
  await expect(gate.locator('.gate__whirl').first()).toHaveCSS('animation-play-state', 'paused')
  expect((await colonyDebug(page)).manual).toBe(false)
})

test('once the user said so, the others of the project go through the gate as well, and it closes behind them', async ({ page }) => {
  let away = false
  await setup(page, () => ({ success: true, revision: away ? 'one' : 'two', projects: away ? [notes()] : [blog(), notes()], loose: [] }))
  await page.route('**/console/space/projects/archive', (route) => {
    away = true
    return route.fulfill({ json: { success: true, project: { name: 'Blog' } } })
  })
  // The board is slow to be read again, slower than the dialog is to fade out (which says of itself that it closed).
  await page.route('**/console/board*', async (route) => {
    if (away) await new Promise((resolve) => setTimeout(resolve, 900))
    await route.fallback()
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await quietColony(page)
  await pickUp(page, 'w1', 30, 20, 4)
  const to = await handForGate(page, 'w1')
  await page.mouse.move(to.x, to.y, { steps: 8 })
  await page.mouse.up()
  await page.getByTestId('colony-part-confirm').click()
  await expect(page.locator('[data-tag="project:Blog"].is-leaving')).toHaveCount(1)
  await expect(page.getByTestId('colony-gate')).toHaveClass(/(^|\s)on(\s|$)/)
  // Where the last one of them was last seen: in the mouth.
  const last = await page.locator('[data-cat="lead"]').evaluate(async (el) => {
    let at = { x: 0, y: 0 }
    while (el.isConnected) {
      const box = el.getBoundingClientRect()
      if (box.width) at = { x: box.x + box.width / 2, y: box.y + box.height / 2 }
      await new Promise((resolve) => requestAnimationFrame(resolve))
    }
    return at
  })
  expect(Math.abs(last.x - (to.mouth.x + to.mouth.width / 2))).toBeLessThan(to.mouth.width / 2)
  expect(Math.abs(last.y - (to.mouth.y + to.mouth.height / 2))).toBeLessThan(to.mouth.height / 2)
  await expect(page.locator('[data-cat]')).toHaveCount(1)
  await expect(page.getByTestId('colony-gate')).not.toHaveClass(/(^|\s)on(\s|$)/)
})

test('the gate stands in the part of the canvas in view, where the canvas runs on below the window too', async ({ page }) => {
  // Lower than the canvas: its foot is out of view until the page is scrolled.
  await page.setViewportSize({ width: 1000, height: 460 })
  await setup(page, both)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await quietColony(page)
  const where = () => page.locator('[data-testid="colony-field"]').evaluate((field) => {
    let shownTo = window.innerHeight
    for (let up = field.parentElement; up; up = up.parentElement) {
      if (getComputedStyle(up).overflowY !== 'visible') shownTo = Math.min(shownTo, up.getBoundingClientRect().bottom)
    }
    const box = field.getBoundingClientRect()
    const gate = field.querySelector('[data-colony-gate]')!.getBoundingClientRect()
    return { top: box.top, bottom: box.bottom, shownTo, gateTop: gate.top, gateBottom: gate.bottom }
  })
  expect((await where()).bottom).toBeGreaterThan((await where()).shownTo + 120)
  const gate = page.getByTestId('colony-gate')
  // One of the upper group, in view (the gate, laid at the canvas's foot, would not be).
  const top = (await colonyDebug(page)).cats.filter((cat) => /^w\d$/.test(cat.id)).sort((p, q) => p.y - q.y)[0]!
  await pickUp(page, top.id, 30, -10, 4)
  await expect(gate).toHaveClass(/(^|\s)on(\s|$)/)
  let now = await where()
  expect(now.gateBottom).toBeLessThanOrEqual(now.shownTo)
  expect(now.gateBottom).toBeGreaterThan(now.shownTo - 40)
  expect(now.gateTop).toBeGreaterThanOrEqual(now.top)
  // The page scrolled by the wheel while one is held: the gate keeps to the foot of what is in view.
  await page.mouse.wheel(0, 80)
  await expect.poll(async () => (await where()).top).toBeLessThan(now.top - 40)
  now = await where()
  expect(now.gateBottom).toBeLessThanOrEqual(now.shownTo)
  expect(now.gateBottom).toBeGreaterThan(now.shownTo - 40)
  // Reached in the same gesture: dropped there, it asks to put its project away.
  const to = await handForGate(page, top.id)
  await page.mouse.move(to.x, to.y, { steps: 8 })
  await expect(gate).toHaveClass(/is-over/)
  await page.mouse.up()
  await expect(page.getByTestId('colony-part-confirm')).toBeVisible()
  await page.keyboard.press('Escape')
})

test('one light familiar dragged away tears from its pad, waits, and walks back; the group hardly moves', async ({ page }) => {
  await setup(page, both)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await quietColony(page)
  const before = await groupMiddle(page, 'project:Blog')
  const pad = page.locator('[data-pad="project:Blog"]')
  const restShape = await pad.getAttribute('d')
  // Away from the other group: the side of the canvas the group is nearer to.
  const dir = before.x < before.W / 2 ? -1 : 1
  await pickUp(page, 'w1', dir * before.s * 0.9, 0, 10)
  // Within reach the pad stretches towards it...
  await expect.poll(async () => (await pad.getAttribute('d')) !== restShape).toBe(true)
  expect((await colonyDebug(page)).cats.find((cat) => cat.id === 'w1')!.attached).toBe(true)
  // ...and further away it tears off with a small pad of its own.
  await page.mouse.move(...(await (async () => {
    const box = (await page.locator('[data-cat="w1"]').boundingBox())!
    return [box.x + box.width / 2 + dir * before.s * 1.6, box.y + box.height * 0.64] as const
  })()), { steps: 10 })
  await expect.poll(async () => {
    const w1 = (await colonyDebug(page)).cats.find((cat) => cat.id === 'w1')!
    return !w1.attached && w1.carry
  }).toBe(true)
  await page.mouse.up()
  // Let go: it waits there a moment for another to be dragged, then the group gathers.
  const held = (await colonyDebug(page)).cats.find((cat) => cat.id === 'w1')!
  expect(held.hold).toBe(true)
  expect((await colonyDebug(page)).pending).toEqual(['project:Blog'])
  await colonySettled(page)
  const after = await groupMiddle(page, 'project:Blog')
  expect(Math.hypot(after.x - before.x, after.y - before.y) / before.s).toBeLessThan(0.3)
})

test('the leader dragged away takes the whole group with it, and where it stands is kept', async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 1000 })
  await setup(page, both)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await quietColony(page)
  const before = await groupMiddle(page, 'project:Blog')
  const dir = before.x < before.W / 2 ? 1 : -1
  // Towards the middle and past it, where there is room for the whole group.
  const far = Math.min(before.s * 2.2, Math.abs(before.W / 2 - before.x) + before.s * 0.6)
  await pickUp(page, 'lead', dir * far, 0, 16)
  await page.mouse.up()
  await colonySettled(page, 20_000)
  const after = await groupMiddle(page, 'project:Blog')
  expect(((after.x - before.x) * dir) / far).toBeGreaterThan(0.6)
  expect((await colonyDebug(page)).manual).toBe(true)
  await expect(page.getByTestId('colony-tidy')).toBeVisible()
  // To another tab and back: the group stands where it was left.
  await page.locator('.console-tabs [data-tab="commissions"]').click()
  await expect(page.locator('[data-testid="colony-field"]')).toHaveCount(0)
  await page.locator('.console-tabs [data-tab="now"]').click()
  await colonyReady(page)
  await expect.poll(async () => {
    const back = await groupMiddle(page, 'project:Blog')
    return Math.round(Math.abs(back.x - after.x) + Math.abs(back.y - after.y))
  }).toBeLessThan(4)
})

test('where a group was moved is kept by the host under keys of its own, and tidying forgets it', async ({ page }) => {
  const puts: Array<{ at: number; body: { positions: Record<string, { x: number; y: number } | null>; merge?: boolean } }> = []
  const saved: Record<string, { x: number; y: number }> = {}
  await setup(page, both, async (route) => {
    const request = route.request()
    if (request.method() === 'PUT') {
      const body = request.postDataJSON()
      puts.push({ at: Date.now(), body })
      for (const [key, value] of Object.entries(body.positions as Record<string, { x: number; y: number } | null>)) {
        if (value) saved[key] = value
        else delete saved[key]
      }
      return route.fulfill({ json: { success: true, positions: saved } })
    }
    // What the old colony kept per familiar is still in the store: it is not read.
    return route.fulfill({ json: { success: true, positions: { lead: { x: 3, y: 3 }, w1: { x: 97, y: 97 }, ...saved } } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await quietColony(page)
  await expect(page.getByTestId('colony-tidy')).toHaveCount(0)
  const before = await groupMiddle(page, 'project:Notes')
  const at = (await padPoint(page, 'project:Notes'))!
  expect(at).not.toBeNull()
  // The one-familiar group, dragged by its pad across the canvas.
  const dx = before.x < before.W / 2 ? before.s * 1.5 : -before.s * 1.5
  await page.mouse.move(at.x, at.y)
  await page.mouse.down()
  await page.mouse.move(at.x + dx, at.y + before.s * 0.3, { steps: 12 })
  const released = Date.now()
  await page.mouse.up()
  await expect.poll(() => puts.length, { timeout: 5000 }).toBe(1)
  // Sent a moment after it was let go, as one request, only of its own keys.
  expect(puts[0]!.at - released).toBeGreaterThanOrEqual(300)
  expect(puts[0]!.at - released).toBeLessThan(2500)
  expect(puts[0]!.body.merge).toBe(true)
  const keys = Object.keys(puts[0]!.body.positions)
  expect(keys).toContain('colony.group:project:Notes')
  expect(keys.every((key) => key.startsWith('colony.group:'))).toBe(true)
  const kept = puts[0]!.body.positions['colony.group:project:Notes']!
  expect(kept.x).toBeGreaterThanOrEqual(0)
  expect(kept.x).toBeLessThanOrEqual(100)
  await colonySettled(page)
  await page.waitForTimeout(600)
  expect(puts.length).toBe(1)
  await expect(page.getByTestId('colony-tidy')).toBeVisible()

  // Opened anew: the group stands where it was left, in the same part of the canvas.
  await page.reload()
  await colonyReady(page)
  await expect.poll(async () => {
    const m = await groupMiddle(page, 'project:Notes')
    return Math.abs((100 * m.x) / m.W - kept.x) + Math.abs((100 * m.y) / m.H - kept.y)
  }, { timeout: 10_000 }).toBeLessThan(4)
  await expect(page.getByTestId('colony-tidy')).toBeVisible()

  // Tidied: everything the canvas kept is forgotten, and the button goes.
  const sent = puts.length
  await page.getByTestId('colony-tidy').click()
  await expect(page.getByTestId('colony-tidy')).toHaveCount(0)
  await expect.poll(() => puts.length, { timeout: 5000 }).toBe(sent + 1)
  const forgot = puts.at(-1)!.body.positions
  expect(forgot['colony.group:project:Notes']).toBeNull()
  expect(Object.values(forgot).every((value) => value === null)).toBe(true)
  expect(Object.keys(forgot).every((key) => key.startsWith('colony.group:'))).toBe(true)
})

test('with reduced motion a drag still counts, everything lands at once, and the loop stops', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await setup(page, both)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  // Nothing moves on its own: the loop is not running once the first frame was drawn.
  await expect.poll(async () => (await colonyDebug(page)).running).toBe(false)
  const before = await groupMiddle(page, 'project:Blog')
  const dir = before.x < before.W / 2 ? 1 : -1
  const far = Math.min(before.s * 1.8, Math.abs(before.W / 2 - before.x) + before.s * 0.5)
  await pickUp(page, 'lead', dir * far, 0, 10)
  await page.mouse.up()
  await colonySettled(page)
  const after = await groupMiddle(page, 'project:Blog')
  expect(((after.x - before.x) * dir) / far).toBeGreaterThan(0.6)
  await expect.poll(async () => (await colonyDebug(page)).running).toBe(false)
})

/** A finger pressed at `from`, moved by (dx, dy) in steps; lifted unless told to keep holding. */
async function finger(cdp: CDPSession, from: { x: number; y: number }, dx: number, dy: number, lift = true) {
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: from.x, y: from.y, id: 1 }] })
  for (let i = 1; i <= 12; i += 1) {
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: from.x + (dx * i) / 12, y: from.y + (dy * i) / 12, id: 1 }] })
    await new Promise((resolve) => setTimeout(resolve, 16))
  }
  if (lift) await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
}

test('on a touch screen a swipe from the bare ground scrolls the page, and familiars and pads are still dragged', async ({ browser }) => {
  // Lower than the page: it scrolls (as it does where a narrow window grows the canvas higher).
  const context = await browser.newContext({ hasTouch: true, viewport: { width: 1000, height: 620 } })
  const page = await context.newPage()
  try {
    await setup(page, both)
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await colonyReady(page)
    await quietColony(page)
    const cdp = await context.newCDPSession(page)
    const scroller = () => page.locator('[data-testid="colony-field"]').evaluate((el) => {
      let box = el.parentElement
      while (box && !/(auto|scroll)/.test(getComputedStyle(box).overflowY)) box = box.parentElement
      return (box ?? document.scrollingElement!).scrollTop
    })
    expect(await scroller()).toBe(0)

    // Check the non-scrolling drags before swiping the bare ground: Chromium's compositor can still
    // carry uncommitted touch-scroll deltas past a programmatic `scrollTop = 0` reset, which would
    // bleed into the assertions below under CI load.
    // A familiar pressed and moved upward: it is carried, and the page stays where it is.
    const lead = await bodyPoint(page, 'lead')
    await finger(cdp, lead, -60, -50, false)
    expect((await colonyDebug(page)).cats.find((cat) => cat.id === 'lead')!.held).toBe(true)
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
    expect(await scroller()).toBe(0)
    await colonySettled(page, 20_000)
    expect((await colonyDebug(page)).manual).toBe(true)

    // A pad pressed and moved: the whole group goes along, and the page still does not scroll.
    const at = (await padPoint(page, 'project:Notes'))!
    expect(at).toBeTruthy()
    const was = (await colonyDebug(page)).pads['project:Notes']!
    await finger(cdp, at, 0, -50)
    expect(await scroller()).toBe(0)
    await expect.poll(async () => Math.round(was.cy - (await colonyDebug(page)).pads['project:Notes']!.cy), { timeout: 10_000 }).toBeGreaterThan(20)
    await colonySettled(page, 20_000)

    // A point of the canvas that is no familiar, pad, tag or button: swiping it scrolls the page.
    const ground = await page.locator('[data-testid="colony-field"]').evaluate((field) => {
      const box = field.getBoundingClientRect()
      for (let j = 1; j < 30; j += 1) {
        for (let i = 1; i < 30; i += 1) {
          const x = box.left + (box.width * i) / 30
          const y = box.top + (Math.min(box.height, window.innerHeight - 40 - box.top) * j) / 30
          const hit = document.elementFromPoint(x, y)
          if (hit && field.contains(hit) && !hit.closest('.cc-cat, .cc-pad, .cc-tag, .cc-ask, .cc-mark, button')) return { x, y }
        }
      }
      return null
    })
    expect(ground).toBeTruthy()
    expect(await scroller()).toBe(0)
    await finger(cdp, ground!, 0, -180)
    await expect.poll(() => scroller()).toBeGreaterThan(40)
  } finally {
    await context.close()
  }
})
