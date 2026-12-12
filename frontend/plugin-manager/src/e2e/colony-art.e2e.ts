import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis } from './plugin-manager-test-helpers'
import { colonyReady } from './colony-review-helpers'

const card = (id: string, avatar = 'boss', state = 'idle') => ({
  id,
  name: id,
  kind: 'project',
  lanlan_name: 'Lan',
  runtime: 'builtin',
  workdir: 'D:/art',
  preset: avatar,
  avatar,
  label: '',
  description: '',
  title: '',
  duty: '',
  duty_by: '',
  doing: '',
  state,
  leader: avatar === 'boss',
  parent: null,
  model: 'agent-model',
  commission: null,
})
const askCard = (id: string, ask: Record<string, unknown> = { kind: 'confirmation', question: 'Continue with this change?' }) => ({
  ...card(id, 'worker', 'waiting_user'),
  leader: false,
  commission: {
    id: `c-${id}`,
    title: 'Review this change',
    status: 'waiting_user',
    started_at: 0,
    ask: { id: `q-${id}`, ...ask },
  },
})
const project = (name: string, members: unknown[]) => ({
  name,
  description: '',
  workdir: 'D:/art',
  archived: false,
  done_today: 0,
  members,
})

async function setup(page: Page) {
  await stubCorePluginManagerApis(page)
  await page.addInitScript(() => {
    localStorage.setItem('locale', 'en-US')
    localStorage.setItem('neko-dark-mode', 'false')
  })
  await page.route('**/console/waits*', (route) =>
    route.fulfill({ json: { success: true, waits: [], more: false } })
  )
  await page.route('**/console/commissions?*', (route) =>
    route.fulfill({ json: { success: true, commissions: [] } })
  )
}

/** Whether a box lies within the canvas. */
const insideCanvas = (page: Page, selector: string) =>
  page.locator(selector).evaluate((el) => {
    const box = el.getBoundingClientRect(),
      field = el.closest('[data-testid="colony-field"]')!.getBoundingClientRect()
    return box.top >= field.top - 1 && box.bottom <= field.bottom + 1 && box.left >= field.left - 1 && box.right <= field.right + 1
  })

test('registered artwork is drawn at 160 pixels as registered, shows distinct work actions, and falls back per familiar', async ({
  page,
}) => {
  await setup(page)
  const roles = ['boss', 'worker', 'scout', 'inspector', 'planner', 'general', 'messenger', 'shadow']
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: 'art',
        projects: [project('Art', roles.map((role) => card(role, role, 'working')))],
        loose: [],
      },
    })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  const figures = page.locator('[data-testid="colony-field"] .figure')
  await expect(figures).toHaveCount(8)
  await expect(page.locator('[data-testid="colony-field"] .figure.sprite')).toHaveCount(8)
  await expect
    .poll(() =>
      figures.locator('img').evaluateAll(
        (images) =>
          images.length > 0 &&
          images.every((image) => {
            const img = image as HTMLImageElement
            return img.complete && img.naturalWidth === 256 && img.naturalHeight === 256
          })
      )
    )
    .toBe(true)
  for (const role of roles) {
    // Laid out at 160 pixels (the canvas scales the whole familiar from there), without the small sizes' enlargement.
    const figure = page.locator(`[data-cat="${role}"] .figure`)
    expect(await figure.evaluate((el) => ({ width: el.clientWidth, height: el.clientHeight }))).toEqual({ width: 160, height: 160 })
    expect(await figure.locator('.visual-stack').evaluate((el) => getComputedStyle(el).transform)).toBe('none')
    const rendered = await figure.locator('[data-layer="base"]').evaluate((el) => {
      const box = el.getBoundingClientRect()
      return { width: box.width, height: box.height }
    })
    expect(rendered.width).toBeGreaterThan(0)
    expect(rendered.height).toBeGreaterThan(0)
  }
  // The leader is drawn larger than the others by the canvas, not by its artwork.
  const scale = (id: string) =>
    page.locator(`[data-cat="${id}"]`).evaluate((el) => new DOMMatrix(getComputedStyle(el).transform).a)
  expect(await scale('boss')).toBeGreaterThan(await scale('worker'))
  const actions = await figures
    .locator('.body-motion')
    .evaluateAll((elements) => elements.slice(0, 7).map((el) => getComputedStyle(el).animationName))
  expect(new Set(actions).size).toBe(7)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await expect
    .poll(() => figures.first().locator('.body-motion').evaluate((el) => getComputedStyle(el).animationName))
    .toBe('none')
  for (const id of ['boss', 'scout']) {
    const cat = page.locator(`[data-cat="${id}"]`)
    const before = await cat.evaluate((element) => element.getBoundingClientRect().toJSON())
    await cat.locator('img').first().dispatchEvent('error')
    const fallback = cat.locator('[data-fallback="formal"]')
    await expect(fallback).toBeVisible()
    await expect(fallback).toHaveCSS('width', '160px')
    await expect(fallback).toHaveCSS('height', '160px')
    expect(await cat.evaluate((element) => element.getBoundingClientRect().toJSON())).toEqual(before)
    await fallback.locator('img').dispatchEvent('error')
    await expect(fallback.locator('.silhouette')).toBeVisible()
    await expect(fallback).toHaveCSS('width', '160px')
  }
  // The others keep their own artwork.
  await expect(page.locator('[data-cat="worker"] .figure.sprite')).toBeVisible()
})

test('the earliest question opens beside its familiar, another is picked by its mark, and a yes goes to the real answer endpoint', async ({
  page,
}) => {
  await setup(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  let answered = false
  const sent: unknown[] = []
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: answered ? 'answered' : 'waiting',
        projects: [
          project('A', [answered ? card('one', 'worker') : askCard('one')]),
          project('B', [askCard('two')]),
        ],
        loose: [],
      },
    })
  )
  await page.route('**/console/commissions/c-one/answer', async (route) => {
    sent.push(route.request().postDataJSON())
    answered = true
    await route.fulfill({ json: { success: true } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  // One bubble at a time, by the one asking first; the other waits with a mark at its shoulder.
  await expect(page.locator('[data-ask-bubble]')).toHaveCount(1)
  await expect(page.locator('[data-ask-of="one"] [data-ask-bubble]')).toBeVisible()
  await expect(page.locator('[data-ask-label="two"]')).toBeVisible()
  await expect(page.locator('[data-ask-label="one"]')).toHaveCount(0)
  expect(await insideCanvas(page, '[data-ask-of="one"] [data-ask-bubble]')).toBe(true)
  // A question that is a yes or no is answered in the bubble.
  await expect(page.locator('[data-ask-of="one"] [data-confirm]')).toHaveCount(2)
  await expect(page.locator('[data-ask-of="one"] [data-testid="bubble-answer"]')).toHaveCount(0)
  // The lit button is the bubble's: the one to summon a familiar steps back meanwhile.
  await expect(page.getByTestId('familiar-create')).not.toHaveClass(/el-button--primary/)

  await page.locator('[data-ask-label="two"]').click()
  await expect(page.locator('[data-ask-bubble]')).toHaveCount(1)
  await expect(page.locator('[data-ask-of="two"] [data-ask-bubble]')).toBeVisible()
  await expect(page.locator('[data-ask-label="one"]')).toBeVisible()
  await page.locator('[data-ask-label="one"]').click()
  await expect(page.locator('[data-ask-of="one"] [data-ask-bubble]')).toBeVisible()

  await page.locator('[data-ask-of="one"] [data-confirm="yes"]').click()
  await expect.poll(() => sent.length).toBe(1)
  expect(sent[0]).toMatchObject({ choice: 'yes' })
  // Answered: the other one's question takes the bubble.
  await expect(page.locator('[data-ask-of="two"] [data-ask-bubble]')).toBeVisible({ timeout: 10_000 })
  await expect(page.locator('[data-ask-label="one"]')).toHaveCount(0)

  // A narrow window: the question is still there and the page does not scroll sideways.
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.locator('[data-ask-of="two"] [data-ask-bubble]')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true)
})

/** What of the colony lies outside its canvas (familiars, tags, the bubble), by how many pixels at most. */
const outsideCanvas = (page: Page) =>
  page.locator('[data-testid="colony-field"]').evaluate((field) => {
    const fb = field.getBoundingClientRect()
    let worst = 0
    for (const el of field.querySelectorAll('.cc-cat, .cc-tag, .cc-ask')) {
      const b = el.getBoundingClientRect()
      worst = Math.max(worst, fb.left - b.left, b.right - fb.right, fb.top - b.top, b.bottom - fb.bottom)
    }
    return Math.round(worst)
  })
const crowd = () => [
  project('A', [askCard('one'), card('a1', 'scout', 'working'), card('a2', 'planner', 'idle')]),
  project('B', [card('b0', 'boss', 'working'), card('b1', 'worker', 'working'), card('b2', 'general', 'asleep')]),
  project('C', [card('c0', 'planner', 'idle'), card('c1', 'inspector', 'working')]),
  project('D', [card('d0', 'general', 'asleep')]),
]

for (const [width, height] of [[1440, 900], [900, 800]] as const) {
  test(`every familiar, tag and the bubble stay inside the canvas at ${width} wide`, async ({ page }) => {
    await setup(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width, height })
    await page.route('**/console/board*', (route) =>
      route.fulfill({ json: { success: true, revision: 'crowd', projects: crowd(), loose: [] } })
    )
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await colonyReady(page)
    await expect(page.locator('[data-ask-bubble]')).toBeVisible()
    expect(await outsideCanvas(page)).toBeLessThanOrEqual(1)
  })
}

// A 390 wide window gives a canvas 284 wide: the colony is laid out higher than wide, the canvas
// grows higher, and the bubble is put where it covers least instead of being given room beside.
test('every familiar, tag and the bubble stay inside the canvas of a narrow window', async ({ page }) => {
  await setup(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.route('**/console/board*', (route) =>
    route.fulfill({ json: { success: true, revision: 'crowd', projects: crowd(), loose: [] } })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  expect(await outsideCanvas(page)).toBeLessThanOrEqual(1)
})

test('an approval offers saying no, this once, and the whole question; the folder it runs in is shown whole', async ({
  page,
}) => {
  await setup(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const sent: unknown[] = []
  const cwd = 'D:/' + 'long-approved-directory/'.repeat(6)
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: 'permission',
        projects: [
          project('Art', [
            card('lead', 'boss', 'working'),
            askCard('one', {
              kind: 'permission',
              category: 'run_command',
              options: ['once', 'always', 'deny'],
              detail: { command: 'npm run build', cwd },
            }),
          ]),
        ],
        loose: [],
      },
    })
  )
  await page.route('**/console/commissions/c-one/answer', async (route) => {
    sent.push(route.request().postDataJSON())
    await route.fulfill({ json: { success: true } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  const bubble = page.locator('[data-ask-of="one"] [data-ask-bubble]')
  await expect(bubble).toBeVisible()
  // Saying no first, the approval for this once last; approving for good only where all of it is shown.
  expect(await bubble.locator('[data-choice]').evaluateAll((els) => els.map((el) => el.getAttribute('data-choice')))).toEqual(['deny', 'once'])
  await expect(bubble.getByTestId('bubble-more')).toBeVisible()
  await expect(bubble.getByTestId('bubble-cwd')).toContainText(cwd)
  expect(await insideCanvas(page, '[data-ask-of="one"] [data-ask-bubble]')).toBe(true)
  await bubble.getByTestId('bubble-more').click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await bubble.locator('[data-choice="once"]').click()
  await expect.poll(() => sent.length).toBe(1)
  expect(sent[0]).toMatchObject({ choice: 'once' })
})

test('a question with options or in words is answered where all of it is shown', async ({ page }) => {
  await setup(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: 'questions',
        projects: [
          project('Art', [
            askCard('one', {
              kind: 'question',
              questions: [{ question: 'Which colour for the cover?', options: ['Blue', 'Red', 'Green'] }],
            }),
          ]),
        ],
        loose: [],
      },
    })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  const bubble = page.locator('[data-ask-of="one"] [data-ask-bubble]')
  await expect(bubble).toBeVisible()
  await expect(bubble.locator('[data-choice], [data-confirm], [data-option]')).toHaveCount(0)
  await expect(bubble.getByTestId('bubble-more')).toHaveCount(0)
  await bubble.getByTestId('bubble-answer').click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.getByRole('dialog')).toContainText('Which colour for the cover?')
})
