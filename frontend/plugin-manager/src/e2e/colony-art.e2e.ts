import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis } from './plugin-manager-test-helpers'
import {
  availableCardSpot,
  moveFamiliars,
  relativeCardRect,
  waitForPlacementSample,
} from './colony-review-helpers'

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
const askCard = (id: string) => ({
  ...card(id, 'boss', 'waiting_user'),
  commission: {
    id: `c-${id}`,
    title: 'Review this change',
    status: 'waiting_user',
    started_at: 0,
    ask: { id: `q-${id}`, kind: 'confirmation', question: 'Continue with this change?' },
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

test('registered artwork keeps the original hit boxes, shows distinct work actions, and uses independent formal-art fallback', async ({
  page,
}) => {
  await setup(page)
  const roles = [
    'boss',
    'worker',
    'scout',
    'inspector',
    'planner',
    'general',
    'messenger',
    'shadow',
  ]
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: 'art',
        projects: [
          project(
            'Art',
            roles.map((role) => card(role, role, 'working'))
          ),
        ],
        loose: [],
      },
    })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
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
    const figure = page.locator(`[data-cat="${role}"] .figure`)
    const size = await figure.evaluate((el) => ({ width: el.clientWidth, height: el.clientHeight }))
    expect(size).toEqual({ width: role === 'boss' ? 54 : 42, height: role === 'boss' ? 54 : 42 })
    for (const selector of ['.visual-stack']) {
      const innerSize = await figure
        .locator(selector)
        .evaluate((el) => ({ width: el.clientWidth, height: el.clientHeight }))
      expect(innerSize).toEqual(size)
    }
    const rendered = await figure.locator('[data-layer="base"]').evaluate((el) => {
      const box = el.getBoundingClientRect()
      return { width: box.width, height: box.height }
    })
    expect(rendered.width).toBeGreaterThan(0)
    expect(rendered.height).toBeGreaterThan(0)
    // Cat buttons must stack figure + tag tightly without inline baseline descender
    // whitespace, which otherwise shrinks clearance below the leader's inline bubble.
    const catSlack = await page.locator(`[data-cat="${role}"]`).evaluate((cat) => {
      const figureBox = cat.querySelector('.figure')!.getBoundingClientRect()
      const tagBox = cat.querySelector('.tag')!.getBoundingClientRect()
      return cat.getBoundingClientRect().height - (figureBox.height + tagBox.height)
    })
    expect(catSlack).toBeLessThanOrEqual(2)
    expect(
      await figure
        .locator('.visual-stack')
        .evaluate((el) => new DOMMatrix(getComputedStyle(el).transform).a)
    ).toBeCloseTo(1.15)
  }
  const actions = await figures
    .locator('.body-motion')
    .evaluateAll((elements) => elements.slice(0, 7).map((el) => getComputedStyle(el).animationName))
  expect(new Set(actions).size).toBe(7)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await expect
    .poll(() =>
      figures
        .first()
        .locator('.body-motion')
        .evaluate((el) => getComputedStyle(el).animationName)
    )
    .toBe('none')
  await page.locator('[data-cat="worker"] img').first().dispatchEvent('error')
  await expect(page.locator('[data-cat="worker"] [data-fallback="formal"]')).toBeVisible()
  for (const [id, size] of [['boss', 54], ['scout', 42]] as const) {
    const cat = page.locator(`[data-cat="${id}"]`)
    const before = await cat.evaluate(element => ({
      height: element.getBoundingClientRect().height,
      tagTop: element.querySelector('.tag')!.getBoundingClientRect().top,
    }))
    await cat.locator('img').first().dispatchEvent('error')
    const fallback = cat.locator('[data-fallback="formal"]')
    await expect(fallback).toBeVisible()
    await expect(fallback).toHaveCSS('width', `${size}px`)
    await expect(fallback).toHaveCSS('height', `${size}px`)
    expect(await cat.evaluate(element => ({
      height: element.getBoundingClientRect().height,
      tagTop: element.querySelector('.tag')!.getBoundingClientRect().top,
    }))).toEqual(before)
    await fallback.locator('img').dispatchEvent('error')
    await expect(fallback.locator('.silhouette')).toBeVisible()
    await expect(fallback).toHaveCSS('width', `${size}px`)
    await expect(fallback).toHaveCSS('height', `${size}px`)
  }
})

test('questions start as labels, expand one across territories, close with Escape, and use the real answer endpoint', async ({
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
          project('A', [answered ? card('one') : askCard('one')]),
          project('B', [askCard('two')]),
        ],
        loose: [],
      },
    })
  )
  await page.route('**/console/colony/layout*', (route) =>
    route.fulfill({
      json: {
        success: true,
        positions: { one: { x: 50, y: 80 }, two: { x: 50, y: 80 } },
      },
    })
  )
  await page.route('**/console/commissions/c-one/answer', async (route) => {
    sent.push(route.request().postDataJSON())
    answered = true
    await route.fulfill({ json: { success: true } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  const label = (id: string) => page.locator(`[data-ask-label="${id}"]`)
  await expect(label('one')).toBeVisible()
  await expect(label('two')).toBeVisible()
  await expect
    .poll(() => page.locator('[data-cat="one"]').evaluate((el) => (el as HTMLElement).style.top))
    .toBe('80%')
  await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
  await label('one').focus()
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-ask-of="one"] [data-ask-bubble]')).toBeVisible()
  await expect(page.locator('[data-ask-of="one"] [data-testid="bubble-close"]')).toBeFocused()
  const bounds = await page.locator('[data-ask-of="one"] [data-ask-bubble]').evaluate((el) => {
    const box = el.getBoundingClientRect()
    const land = el.closest('[data-territory]')!.getBoundingClientRect()
    return {
      left: box.left - land.left,
      right: land.right - box.right,
      top: box.top - land.top,
      bottom: land.bottom - box.bottom,
    }
  })
  expect(Object.values(bounds).every((value) => value >= 0)).toBe(true)
  await label('two').click()
  await expect(page.locator('[data-ask-bubble]')).toHaveCount(1)
  await expect(label('one')).toBeVisible()
  await page.locator('[data-testid="bubble-close"]').click()
  await expect(label('two')).toBeFocused()
  await label('one').click()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
  await expect(label('one')).toBeFocused()
  await label('one').click()
  await page.locator('[data-ask-bubble] [data-confirm="yes"]').click()
  await expect.poll(() => sent.length).toBe(1)
  expect(sent[0]).toMatchObject({ choice: 'yes' })
  await expect(label('one')).toHaveCount(0)
  await page.setViewportSize({ width: 390, height: 844 })
  await label('two').click()
  await expect
    .poll(
      async () =>
        (await page.locator('[data-ask-bubble]:visible').count()) +
        (await page.getByRole('dialog').count())
    )
    .toBe(1)
  expect(
    await page
      .locator('[data-testid="colony-field"]')
      .evaluate((el) => el.scrollWidth <= el.clientWidth + 1)
  ).toBe(true)
})

test('a crowded question keeps a focusable local entrance that opens the full dialog on demand', async ({
  page,
}) => {
  await setup(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const middle = { ...askCard('middle'), avatar: 'worker', preset: 'worker', leader: false }
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: 'column',
        projects: [project('Column', [card('top', 'worker'), middle, card('bottom', 'general')])],
        loose: [],
      },
    })
  )
  await page.route('**/console/colony/layout*', (route) =>
    route.fulfill({
      json: {
        success: true,
        positions: { top: { x: 50, y: 30 }, middle: { x: 50, y: 50 }, bottom: { x: 50, y: 70 } },
      },
    })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  const entrance = page.locator('[data-ask-fallback="middle"]')
  await expect(entrance).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  const overlapsCat = await entrance.evaluate((el) => {
    const box = el.getBoundingClientRect()
    return [...el.closest('[data-territory]')!.querySelectorAll('[data-cat]')].some((cat) => {
      const other = cat.getBoundingClientRect()
      return (
        box.left < other.right &&
        box.right > other.left &&
        box.top < other.bottom &&
        box.bottom > other.top
      )
    })
  })
  expect(overlapsCat).toBe(false)
  await entrance.focus()
  await expect(entrance).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
})

test('an oversized question opens the existing full dialog only after a label click', async ({
  page,
}) => {
  await setup(page)
  const one = {
    ...askCard('one'),
    commission: {
      ...askCard('one').commission,
      ask: {
        id: 'q-one',
        kind: 'permission',
        category: 'run_command',
        options: ['once', 'deny'],
        detail: { command: 'npm run build', cwd: 'D:/' + 'long-approved-directory/'.repeat(30) },
      },
    },
  }
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: 'crowded',
        projects: [project('Art', [one])],
        loose: [],
      },
    })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await expect(page.locator('[data-ask-label="one"]')).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.locator('[data-ask-label="one"]').click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
})

test('one familiar at its default position opens short, long and permission questions inline', async ({
  page,
}) => {
  await setup(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const asks = [
    { id: 'short', kind: 'confirmation', question: 'Continue with this change?' },
    {
      id: 'long',
      kind: 'confirmation',
      question:
        'Please check the complete result and confirm whether this change should be applied to the current project.',
    },
    {
      id: 'permission',
      kind: 'permission',
      category: 'run_command',
      options: ['once', 'deny'],
      detail: { command: 'npm run build', cwd: 'D:/workspace/project' },
    },
  ]
  let current = asks[0]!
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: current.id,
        projects: [
          project('Default', [
            {
              ...askCard('one'),
              avatar: 'worker',
              preset: 'worker',
              leader: false,
              commission: { ...askCard('one').commission, ask: current },
            },
          ]),
        ],
        loose: [],
      },
    })
  )
  for (const ask of asks) {
    current = ask
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await expect(page.locator('[data-cat="one"] .figure')).toBeVisible()
    await expect
      .poll(() => page.locator('[data-cat="one"]').evaluate((el) => (el as HTMLElement).style.top))
      .toBe('52%')
    await page.locator('[data-ask-label="one"]').click()
    await expect(page.locator('[data-ask-bubble]'), ask.id).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    const insideField = await page.locator('[data-ask-bubble]').evaluate((el) => {
      const box = el.getBoundingClientRect(),
        field = el.closest('[data-testid="colony-field"]')!.getBoundingClientRect()
      return (
        box.top >= field.top &&
        box.bottom <= field.bottom &&
        box.left >= field.left &&
        box.right <= field.right
      )
    })
    expect(insideField, ask.id).toBe(true)
  }
})

test('an open reply survives later obstruction without replacing it with a dialog', async ({
  page,
}) => {
  await setup(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: 'draft',
        projects: [
          project('Draft', [
            askCard('one'),
            card('a', 'worker', 'working'),
            card('b', 'general', 'working'),
          ]),
        ],
        loose: [],
      },
    })
  )
  let releaseLayout!: () => void
  const layoutReady = new Promise<void>((resolve) => {
    releaseLayout = resolve
  })
  await page.route('**/console/colony/layout*', async (route) => {
    if (route.request().method() === 'GET') await layoutReady
    await route.fulfill({
      json: {
        success: true,
        positions: { one: { x: 50, y: 65 }, a: { x: 20, y: 20 }, b: { x: 80, y: 20 } },
      },
    })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await expect(page.locator('[data-cat="one"] .figure')).toBeVisible()
  await page.locator('[data-ask-label="one"]').click()
  await page.getByTestId('bubble-say').click()
  const input = page.getByTestId('bubble-reply')
  await input.fill('Keep this unfinished reply')
  releaseLayout()
  await expect
    .poll(() => page.locator('[data-cat="one"]').evaluate((el: HTMLElement) => el.style.top))
    .toBe('65%')
  await expect(input).toHaveValue('Keep this unfinished reply')
  await waitForPlacementSample(page)
  const before = await relativeCardRect(page, 'one')
  await moveFamiliars(page, { a: { x: 0.5, y: 0.35 }, b: { x: 0.5, y: 0.85 } })
  await expect.poll(() => availableCardSpot(page, 'one')).toBeNull()
  await waitForPlacementSample(page)
  expect(await relativeCardRect(page, 'one')).toEqual(before)
  await expect(input).toHaveValue('Keep this unfinished reply')
  await expect(input).toBeFocused()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(input).toHaveValue('Keep this unfinished reply')
  await expect(page.getByRole('dialog')).toHaveCount(0)
})

async function setupFocusLayout(page: Page, crowded: boolean) {
  await setup(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: 'focus',
        projects: [
          project('Focus', [
            card('top', 'worker', 'working'),
            { ...askCard('middle'), avatar: 'worker', preset: 'worker', leader: false },
            card('bottom', 'general', 'working'),
          ]),
        ],
        loose: [],
      },
    })
  )
  await page.route('**/console/colony/layout*', (route) =>
    route.fulfill({
      json: {
        success: true,
        positions: {
          top: { x: crowded ? 50 : 20, y: 30 },
          middle: { x: 50, y: 50 },
          bottom: { x: crowded ? 50 : 80, y: 70 },
        },
      },
    })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
}

async function setFocusLayout(page: Page, crowded: boolean) {
  // Use the existing nudge handler so Vue owns the new positions without moving keyboard focus.
  await page.evaluate((crowded) => {
    for (const [id, key] of [
      ['top', crowded ? 'ArrowRight' : 'ArrowLeft'],
      ['bottom', crowded ? 'ArrowLeft' : 'ArrowRight'],
    ]) {
      const cat = document.querySelector<HTMLElement>(`[data-cat="${id}"]`)!
      for (let step = 0; step < 10; step++) {
        cat.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }))
      }
    }
  }, crowded)
}

for (const focused of [true, false]) {
  test(`restoring a normal question label ${focused ? 'transfers its fallback focus' : 'does not steal unrelated focus'}`, async ({
    page,
  }) => {
    await setupFocusLayout(page, true)
    const entrance = page.locator('[data-ask-fallback="middle"]')
    const label = page.locator('[data-ask-label="middle"]')
    const target = focused ? entrance : page.getByTestId('colony-tidy')
    await expect(entrance).toBeVisible()
    await target.focus()
    await setFocusLayout(page, false)
    await expect(entrance).toHaveCount(0)
    await expect(label).toBeVisible()
    await expect(focused ? label : target).toBeFocused()
    if (focused) {
      await page.keyboard.press('Enter')
      await expect(page.locator('[data-ask-bubble]')).toBeVisible()
      await expect(page.getByTestId('bubble-close')).toBeFocused()
    }
  })
}

for (const close of ['button', 'Escape']) {
  test(`closing with ${close} restores focus to a fallback when the label becomes obstructed`, async ({
    page,
  }) => {
    await setupFocusLayout(page, false)
    const label = page.locator('[data-ask-label="middle"]')
    await expect(label).toBeVisible()
    await label.click()
    await expect(page.getByTestId('bubble-close')).toBeFocused()
    await setFocusLayout(page, true)
    await expect(label).toHaveCSS('visibility', 'hidden')
    await expect(page.locator('[data-ask-bubble]')).toBeVisible()
    if (close === 'button') await page.getByTestId('bubble-close').click()
    else await page.keyboard.press('Escape')
    const entrance = page.locator('[data-ask-fallback="middle"]')
    await expect(entrance).toBeVisible()
    await expect(entrance).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(page.getByRole('dialog')).toBeVisible()
    await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
  })
}

async function waitForQuestionPlacement(page: Page, id: string) {
  await expect
    .poll(
      async () =>
        ((await page.locator(`[data-ask-label="${id}"]`).getAttribute('aria-expanded')) ===
          'true' &&
          (await page.locator(`[data-ask-of="${id}"] [data-ask-bubble]`).isVisible())) ||
        (await page.getByRole('dialog').isVisible())
    )
    .toBe(true)
}

test('first card placement ignores its own temporary fallback and restores that entrance on close', async ({
  page,
}) => {
  await setup(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.route('**/console/board*', (route) =>
    route.fulfill({
      json: {
        success: true,
        revision: 'own-fallback',
        projects: [
          project('Own fallback', [
            { ...askCard('one'), avatar: 'worker', preset: 'worker', leader: false },
            card('blocker', 'worker', 'working'),
            card('third', 'worker', 'working'),
          ]),
        ],
        loose: [],
      },
    })
  )
  await page.route('**/console/colony/layout*', (route) =>
    route.fulfill({
      json: {
        success: true,
        positions: { one: { x: 50, y: 85 }, blocker: { x: 80, y: 65 }, third: { x: 20, y: 30 } },
      },
    })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  const label = page.locator('[data-ask-label="one"]')
  const entrance = page.locator('[data-ask-fallback="one"]')
  await label.click()
  await expect(label).toHaveAttribute('aria-expanded', 'true')
  await page.getByTestId('bubble-close').click()
  await expect(label).toBeVisible()
  const monitor = await page.evaluateHandle(() => {
    let sawTemporaryEntrance = false
    const observer = new MutationObserver(() => {
      if (document.querySelector('[data-ask-fallback="one"]')) sawTemporaryEntrance = true
    })
    observer.observe(document.querySelector('[data-testid="colony-field"]')!, {
      childList: true,
      subtree: true,
    })
    return {
      stop() {
        observer.disconnect()
        return sawTemporaryEntrance
      },
    }
  })
  await page.evaluate(() => {
    const blocker = document.querySelector<HTMLElement>('[data-cat="blocker"]')!
    for (let step = 0; step < 10; step++)
      blocker.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }))
    document.querySelector<HTMLButtonElement>('[data-ask-label="one"]')!.click()
  })
  await expect(label).toHaveAttribute('aria-expanded', 'true')
  await expect(page.locator('[data-ask-of="one"] [data-ask-bubble]')).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByTestId('bubble-close')).toBeFocused()
  expect(await monitor.evaluate((state) => state.stop())).toBe(true)
  await monitor.dispose()
  await expect(entrance).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(entrance).toBeVisible()
  await expect(entrance).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.getByRole('dialog').getByText('one', { exact: true })).toBeVisible()
})

for (const sameRound of [false, true]) {
  test(`an overcrowded card uses the full question without covering ${sameRound ? 'a same-round new' : 'an existing'} fallback entrance`, async ({
    page,
  }) => {
    await setup(page)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    const waiter = (id: string) => ({
      ...askCard(id),
      avatar: 'worker',
      preset: 'worker',
      leader: false,
    })
    await page.route('**/console/board*', (route) =>
      route.fulfill({
        json: {
          success: true,
          revision: 'overflow',
          projects: [
            project('Overflow', [waiter('one'), waiter('two'), card('three', 'worker', 'working')]),
          ],
          loose: [],
        },
      })
    )
    await page.route('**/console/colony/layout*', (route) =>
      route.fulfill({
        json: {
          success: true,
          positions: {
            one: { x: 20, y: 65 },
            two: { x: 45, y: 20 },
            three: { x: sameRound ? 81 : 30, y: 35 },
          },
        },
      })
    )
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    const entrance = page.locator('[data-ask-fallback="two"]')
    const label = page.locator('[data-ask-label="one"]')
    if (sameRound) {
      await expect(page.locator('[data-ask-label="two"]')).toBeVisible()
      await expect(entrance).toHaveCount(0)
      // Cache the async card so it can mount in the same render as the changed layout.
      await label.click()
      await expect(label).toHaveAttribute('aria-expanded', 'true')
      await expect(page.getByTestId('bubble-close')).toBeFocused()
      await page.getByTestId('bubble-close').click()
      await expect(label).toBeVisible()
    } else await expect(entrance).toBeVisible()
    const monitor = await page.evaluateHandle(() => {
      let overlaps = 0
      const sample = () => {
        const bubble = document.querySelector<HTMLElement>('[data-ask-of="one"] [data-ask-bubble]')
        const entrance = document.querySelector<HTMLElement>('[data-ask-fallback="two"]')
        if (!bubble || !entrance || getComputedStyle(bubble).visibility === 'hidden') return
        const box = bubble.getBoundingClientRect(),
          other = entrance.getBoundingClientRect()
        if (
          box.left < other.right &&
          box.right > other.left &&
          box.top < other.bottom &&
          box.bottom > other.top
        )
          overlaps++
      }
      const observer = new MutationObserver(sample)
      observer.observe(document.querySelector('[data-testid="colony-field"]')!, {
        childList: true,
        attributes: true,
        subtree: true,
      })
      return {
        stop() {
          sample()
          observer.disconnect()
          return overlaps
        },
      }
    })
    if (sameRound) {
      await page.evaluate(() => {
        const cat = document.querySelector<HTMLElement>('[data-cat="three"]')!
        for (let step = 0; step < 17; step++)
          cat.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }))
        document.querySelector<HTMLButtonElement>('[data-ask-label="one"]')!.click()
      })
    } else await label.click()
    await waitForQuestionPlacement(page, 'one')
    await expect(page.getByRole('dialog')).toBeVisible()
    await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
    await expect(entrance).toBeVisible()
    const covered = await entrance.evaluate((el) => {
      const box = el.getBoundingClientRect()
      return [...el.closest('[data-territory]')!.querySelectorAll('[data-ask-bubble]')].some(
        (bubble) => {
          const other = bubble.getBoundingClientRect()
          return (
            box.left < other.right &&
            box.right > other.left &&
            box.top < other.bottom &&
            box.bottom > other.top
          )
        }
      )
    })
    expect(covered).toBe(false)
    expect(await monitor.evaluate((state) => state.stop())).toBe(0)
    await monitor.dispose()
    if (await page.getByRole('dialog').isVisible()) {
      await page.keyboard.press('Escape')
      await expect(page.getByRole('dialog')).toHaveCount(0)
    }
    await entrance.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByRole('dialog')).toBeVisible()
    await expect(page.getByRole('dialog').getByText('two', { exact: true })).toBeVisible()
  })
}
