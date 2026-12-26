import { expect, test, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis } from './plugin-manager-test-helpers'
import { colonyDebug, colonyReady, colonySettled, groupMiddle, handForGate, pickUp, quietColony } from './colony-review-helpers'

const card = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  name: id,
  kind: 'project',
  lanlan_name: 'Lan',
  runtime: 'builtin',
  workdir: 'D:/review',
  preset: 'worker',
  avatar: 'worker',
  label: '',
  description: '',
  title: '',
  duty: '',
  duty_by: '',
  doing: '',
  state: 'working',
  leader: false,
  parent: null,
  model: 'agent-model',
  commission: null,
  ...over,
})
const asking = (id = 'one', question = `q-${id}`) =>
  card(id, {
    state: 'waiting_user',
    commission: {
      id: `c-${id}`,
      title: 'Review this change',
      status: 'waiting_user',
      started_at: 0,
      ask: { id: question, kind: 'confirmation', question: 'Continue with this change?' },
    },
  })
async function setup(page: Page, options: { members?: () => unknown[]; reduced?: boolean } = {}) {
  await stubCorePluginManagerApis(page)
  if (options.reduced !== false) await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.addInitScript(() => localStorage.setItem('locale', 'en-US'))
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: JSON.stringify(options.members?.() ?? 'review'),
        loose: [],
        projects: [
          {
            name: 'Review',
            workdir: 'D:/review',
            description: '',
            archived: false,
            done_today: 0,
            members: options.members?.() ?? [asking(), card('a'), card('b')],
          },
        ],
      },
    })
  )
  // What the old colony kept for each familiar is still there: nothing of it is read.
  await page.route('**/console/colony/layout*', (route) =>
    route.fulfill({ json: { success: true, positions: { one: { x: 50, y: 80 }, a: { x: 20, y: 20 }, b: { x: 80, y: 20 } } } })
  )
  await page.route('**/console/waits*', (route) =>
    route.fulfill({ json: { success: true, waits: [], more: false } })
  )
  await page.route('**/console/commissions?*', (route) =>
    route.fulfill({ json: { success: true, commissions: [] } })
  )
}
const nextFrames = (page: Page) =>
  page.evaluate(() => new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))))

for (const failed of [false, true]) {
  test(`unborn familiars remain faded during figure loading and ${failed ? 'failure' : 'successful loading'}`, async ({
    page,
  }) => {
    await setup(page)
    await page.route('**/console/commissions?*', (route) =>
      route.fulfill({
        json: {
          success: true,
          more: false,
          commissions: [
            {
              id: 'ghost',
              title: 'Open another familiar',
              status: 'waiting_user',
              project: 'Review',
              ask: {
                id: 'q-ghost',
                kind: 'permission',
                category: 'open_beside',
                options: ['once', 'deny'],
                detail: {
                  tool: 'beside',
                  title: 'Open another familiar',
                  preset: 'general',
                  tree: true,
                  member: 'Review/general-2',
                  project: 'Review',
                  beside: 'one',
                  beside_session: 'one',
                },
              },
            },
          ],
        },
      })
    )
    let release!: () => void
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    await page.route('**/assets/FamiliarFigure-*.js', async (route) => {
      await gate
      if (failed) await route.abort('failed')
      else await route.continue()
    })
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    const ghost = page.locator('[data-cat="beside:ghost"]')
    const fallback = ghost.locator('.figure')
    await expect(ghost).toHaveAttribute('data-look', 'unborn')
    await expect(ghost.locator('[data-fallback="formal"]')).toBeVisible()
    expect(await ghost.locator('[data-fallback="formal"]').evaluate(element =>
      ['profession', 'lean', 'successcue', 'success-cue', 'size'].filter(name => element.hasAttribute(name))
    )).toEqual([])
    await expect(fallback).toHaveCSS('opacity', '0.55')
    await expect(fallback).toHaveCSS('filter', 'none')
    await expect(page.locator('[data-cat="one"] .figure')).toHaveCSS('opacity', '1')
    // One that is not there yet is answered by its mark, which opens the whole question.
    await expect(page.locator('[data-ask-label="beside:ghost"]')).toBeVisible()
    const request = failed
      ? page.waitForEvent('requestfailed', (request) =>
          request.url().includes('/assets/FamiliarFigure-')
        )
      : undefined
    release()
    if (failed) {
      await request
      await nextFrames(page)
      await expect(ghost.locator('[data-fallback="formal"]')).toBeVisible()
      await expect(fallback).toHaveCSS('opacity', '0.55')
      await expect(fallback).toHaveCSS('filter', 'none')
    } else {
      await expect(ghost.locator('.figure.sprite')).toBeVisible()
      await expect(ghost.locator('.body-motion')).toHaveCSS('opacity', '0.55')
    }
    await page.locator('[data-ask-label="beside:ghost"]').click()
    await expect(page.getByRole('dialog')).toBeVisible()
  })

  test(`figure ${failed ? 'failure keeps' : 'loading reserves'} the 160 pixel formal fallback`, async ({
    page,
  }) => {
    await setup(page, {
      members: () => [
        asking(),
        card('a', { avatar: 'boss', preset: 'boss', leader: true }),
        card('b', { parent: 'a' }),
      ],
    })
    let release!: () => void
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    await page.route('**/assets/FamiliarFigure-*.js', async (route) => {
      await gate
      if (failed) await route.abort('failed')
      else await route.continue()
    })
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await expect(page.locator('[data-cat="one"] [data-fallback="formal"]')).toBeVisible()
    const box = () => page.locator('[data-cat="one"]').evaluate((el) => {
      const r = el.getBoundingClientRect()
      return { width: Math.round(r.width), height: Math.round(r.height) }
    })
    const before = await box()
    for (const id of ['one', 'a'])
      expect(
        await page
          .locator(`[data-cat="${id}"] .figure`)
          .evaluate((el) => ({ width: el.clientWidth, height: el.clientHeight }))
      ).toEqual({ width: 160, height: 160 })
    const failure = failed
      ? page.waitForEvent('requestfailed', (request) =>
          request.url().includes('/assets/FamiliarFigure-')
        )
      : undefined
    release()
    if (failed) {
      await failure
      await nextFrames(page)
      await expect(page.locator('[data-cat="one"] [data-fallback="formal"]')).toBeVisible()
    } else await expect(page.locator('[data-cat="one"] [data-layer="base"]').first()).toBeVisible()
    expect(await box()).toEqual(before)
  })
}

test('an answer that is not taken says why in the bubble, which stays beside its familiar and inside the canvas', async ({ page }) => {
  await setup(page)
  await page.route('**/console/commissions/c-one/answer', (route) =>
    route.fulfill({ status: 500, json: { detail: 'unavailable' } })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  const bubble = page.locator('[data-ask-of="one"] [data-ask-bubble]')
  await expect(bubble).toBeVisible()
  await bubble.locator('[data-confirm="yes"]').click()
  await expect(page.getByTestId('bubble-error')).toBeVisible()
  const facts = await page.evaluate(() => {
    const b = document.querySelector('[data-ask-bubble]')!.getBoundingClientRect()
    const cat = document.querySelector('[data-cat="one"]')!.getBoundingClientRect()
    const field = document.querySelector('[data-testid="colony-field"]')!.getBoundingClientRect()
    // The familiar's body: the middle of its square, as it is pressed.
    const body = { left: cat.left + cat.width * 0.16, right: cat.left + cat.width * 0.84, top: cat.top + cat.height * 0.38, bottom: cat.top + cat.height * 0.9 }
    return {
      onCat: b.left < body.right && b.right > body.left && b.top < body.bottom && b.bottom > body.top,
      inside: b.left >= field.left - 1 && b.right <= field.right + 1 && b.top >= field.top - 1 && b.bottom <= field.bottom + 1,
    }
  })
  expect(facts).toEqual({ onCat: false, inside: true })
  await expect(page.getByRole('dialog')).toHaveCount(0)
  // Brought into view (as focus does): the page scrolls, never the canvas itself, so what is drawn stays where the loop put it.
  const scrolled = await page.evaluate(() => {
    const field = document.querySelector('[data-testid="colony-field"]')!
    for (const el of field.querySelectorAll('[data-cat], [data-ask-bubble] button')) el.scrollIntoView({ block: 'start', inline: 'start' })
    return [field.scrollTop, field.scrollLeft]
  })
  expect(scrolled).toEqual([0, 0])
})

test('the bubble goes with its familiar while it is dragged and stays open after; no dialog is opened', async ({ page }) => {
  await setup(page, { reduced: false })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await quietColony(page)
  const bubble = page.locator('[data-ask-of="one"]')
  await expect(bubble.locator('[data-ask-bubble]')).toBeVisible()
  const start = (await bubble.boundingBox())!
  await pickUp(page, 'one', 40, 20, 6)
  await expect.poll(async () => {
    const now = (await bubble.boundingBox())!
    return Math.round(now.x - start.x)
  }).toBeGreaterThan(25)
  await page.mouse.up()
  await colonySettled(page)
  await expect(bubble.locator('[data-ask-bubble]')).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
})

test('Escape closes the dialog of putting a project away and leaves the question beside its familiar', async ({ page }) => {
  await setup(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await expect(page.locator('[data-ask-of="one"] [data-ask-bubble]')).toBeVisible()
  await pickUp(page, 'b', 10, 10, 2)
  await expect(page.getByTestId('colony-gate')).toHaveClass(/\bon\b/)
  const to = await handForGate(page, 'b')
  await page.mouse.move(to.x, to.y, { steps: 4 })
  await page.mouse.up()
  await expect(page.getByTestId('colony-part-confirm')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.locator('[data-ask-of="one"] [data-ask-bubble]')).toBeVisible()
})

test('familiars are opened with Enter and their group is moved with the arrow keys', async ({ page }) => {
  await setup(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await expect(page.getByTestId('colony-tidy')).toHaveCount(0)
  const before = await groupMiddle(page, 'project:Review')
  const cat = page.locator('[data-cat="a"]')
  await cat.focus()
  await expect(cat).toHaveAttribute('aria-label', /a/)
  const dir = before.x < before.W / 2 ? 'ArrowRight' : 'ArrowLeft'
  for (let step = 0; step < 3; step++) await page.keyboard.press(dir)
  // Still on the familiar: every step went to it (said first, should one ever not have).
  await expect(cat).toBeFocused()
  await colonySettled(page)
  const after = await groupMiddle(page, 'project:Review')
  expect(Math.abs(after.x - before.x) / before.s).toBeGreaterThan(0.5)
  // The whole group moved, not just the one with the focus.
  const d = await colonyDebug(page)
  expect(d.manual).toBe(true)
  await expect(page.getByTestId('colony-tidy')).toBeVisible()
  await expect(cat).toBeFocused()
  // What was said in it is in the agency's window; this one stays where it is.
  const opened = page.waitForEvent('popup')
  await page.keyboard.press('Enter')
  expect(new URL((await opened).url()).pathname).toBe('/ui/agency/s/a')
  await expect(page).toHaveURL(/\/ui\/$/)
})

test('a familiar is opened with the mouse in the agency, and summoned there', async ({ page }) => {
  await setup(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await colonyReady(page)
  await quietColony(page)
  const opened = page.waitForEvent('popup')
  await page.locator('[data-cat="b"]').click()
  expect(new URL((await opened).url()).pathname).toBe('/ui/agency/s/b')
  // The window is one, and goes there by itself when it is open: what is under way in it is not cut off by its being loaded anew.
  const agency = await opened
  await agency.waitForFunction(() => 'nekoAgencyGo' in window)
  await agency.evaluate(() => Object.assign(window, { loadedOnce: true }))
  await page.getByTestId('familiar-create').click()
  await expect(agency).toHaveURL(/\/ui\/agency\/summon$/)
  await page.locator('[data-cat="a"]').click()
  await expect(agency).toHaveURL(/\/ui\/agency\/s\/a$/)
  expect(await agency.evaluate(() => 'loadedOnce' in window)).toBe(true)
  await expect(page).toHaveURL(/\/ui\/$/)
})
