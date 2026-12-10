import { expect, test, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis } from './plugin-manager-test-helpers'
import {
  availableCardSpot,
  moveFamiliar,
  relativeCardRect,
  waitForPlacementSample,
} from './colony-review-helpers'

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
async function setup(
  page: Page,
  options: {
    members?: () => unknown[]
    positions?: Record<string, { x: number; y: number }>
  } = {}
) {
  await stubCorePluginManagerApis(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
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
  await page.route('**/console/colony/layout*', (route) =>
    route.fulfill({
      json: {
        success: true,
        positions: options.positions ?? {
          one: { x: 50, y: 80 },
          a: { x: 20, y: 20 },
          b: { x: 80, y: 20 },
        },
      },
    })
  )
  await page.route('**/console/waits*', (route) =>
    route.fulfill({ json: { success: true, waits: [], more: false } })
  )
  await page.route('**/console/commissions?*', (route) =>
    route.fulfill({ json: { success: true, commissions: [] } })
  )
}
async function open(page: Page) {
  const label = page.locator('[data-ask-label="one"]')
  await label.click()
  await expect(label).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByTestId('bubble-close')).toBeFocused()
}
async function draft(page: Page) {
  await open(page)
  await page.getByTestId('bubble-say').click()
  await page.getByTestId('bubble-reply').fill('Unsubmitted reply')
}

async function delayQuestionChunk(page: Page) {
  let release!: () => void
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route('**/assets/AskBubble-*.js', async (route) => {
    await gate
    await route.continue()
  })
  return { release }
}

async function holdFamiliar(page: Page) {
  const box = (await page.locator('[data-cat="one"]').boundingBox())!
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width / 2 + 20, box.y + box.height / 2, { steps: 3 })
}

async function readyWhileHeld(page: Page) {
  await expect(page.getByTestId('bubble-close')).toHaveCount(1)
  await expect(page.locator('[data-ask-of="one"] [data-ask-bubble]')).toBeHidden()
  await page.evaluate(
    () =>
      new Promise<void>((done) => requestAnimationFrame(() => requestAnimationFrame(() => done())))
  )
}

async function focusOutsideColony(page: Page) {
  await page.evaluate(() => {
    const input = document.createElement('input')
    input.dataset.testid = 'outside-colony'
    document.body.append(input)
  })
  await page.getByTestId('outside-colony').fill('Continue typing elsewhere')
}

for (const migration of [
  'fallback',
  'label-again',
  'other-before',
  'other-after',
  'blurred-after',
]) {
  test(`lazy question preserves focus ownership through automatic entrance migration: ${migration}`, async ({
    page,
  }) => {
    await setup(page, {
      positions: { one: { x: 50, y: 85 }, a: { x: 80, y: 65 }, b: { x: 20, y: 30 } },
    })
    const loading = await delayQuestionChunk(page)
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await expect(page.locator('[data-cat="one"] .figure.sprite')).toBeVisible()
    await expect(page.locator('[data-cat="one"]')).toHaveAttribute('style', /top: 85%/)
    const label = page.locator('[data-ask-label="one"]')
    const fallback = page.locator('[data-ask-fallback="one"]')
    const other = page.locator('[data-cat="b"]')
    await label.focus()
    const request = page.waitForRequest((request) =>
      /\/assets\/AskBubble-.*\.js/.test(request.url())
    )
    await page.keyboard.press('Enter')
    await request
    if (migration === 'other-before') await other.focus()
    await moveFamiliar(page, 'a', { x: 0.5, y: 0.65 })
    await expect(fallback).toBeVisible()
    await expect(migration === 'other-before' ? other : fallback).toBeFocused()
    if (migration === 'label-again') {
      await moveFamiliar(page, 'a', { x: 0.8, y: 0.65 })
      await expect(fallback).toHaveCount(0)
      await expect(label).toBeFocused()
    } else if (migration === 'other-after' || migration === 'blurred-after') {
      await other.focus()
      if (migration === 'blurred-after') await other.evaluate((el: HTMLElement) => el.blur())
    }
    loading.release()
    await expect(page.getByTestId('bubble-close')).toBeVisible()
    await expect(fallback).toHaveCount(0)
    await expect(label).toHaveAttribute('aria-expanded', 'true')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await waitForPlacementSample(page)
    if (migration === 'fallback' || migration === 'label-again') {
      await expect(page.getByTestId('bubble-close')).toBeFocused()
    } else {
      await expect(page.getByTestId('bubble-close')).not.toBeFocused()
      if (migration === 'blurred-after')
        expect(await page.evaluate(() => document.activeElement === document.body)).toBe(true)
      else await expect(other).toBeFocused()
    }
  })
}

for (const duringDrag of [false, true]) {
  for (const target of ['label', 'familiar', 'blurred-label']) {
    test(`first question loading ${duringDrag ? 'during a drag' : 'normally'} respects another ${target} in its territory`, async ({
      page,
    }) => {
      await setup(page, {
        members: () => [asking(), asking('two'), card('a')],
        positions: { one: { x: 50, y: 80 }, two: { x: 50, y: 20 }, a: { x: 20, y: 20 } },
      })
      const loading = await delayQuestionChunk(page)
      await page.goto(`${PREVIEW_ORIGIN}/ui/`)
      await expect(page.locator('[data-cat="one"] .figure.sprite')).toBeVisible()
      await expect(page.locator('[data-cat="one"]')).toHaveAttribute('style', /top: 80%/)
      const request = page.waitForRequest((request) =>
        /\/assets\/AskBubble-.*\.js/.test(request.url())
      )
      await page.locator('[data-ask-label="one"]').click()
      await request
      if (duringDrag) await holdFamiliar(page)
      const other = page.locator(
        target === 'familiar' ? '[data-cat="two"]' : '[data-ask-label="two"]'
      )
      if (!duringDrag && target !== 'familiar') await page.keyboard.press('Tab')
      else await other.focus()
      await expect(other).toBeFocused()
      if (target === 'blurred-label') await other.evaluate((el: HTMLElement) => el.blur())
      loading.release()
      if (duringDrag) {
        await readyWhileHeld(page)
        await page.mouse.up()
      }
      await expect(page.locator('[data-ask-of="one"] [data-testid="bubble-close"]')).toBeVisible()
      await waitForPlacementSample(page)
      if (target === 'blurred-label') {
        expect(await page.evaluate(() => document.activeElement === document.body)).toBe(true)
      } else {
        await expect(other).toBeFocused()
        if (target === 'label') {
          await page.keyboard.press('Enter')
          // B has no inline slot in this layout after A has been placed; Enter must open B's dialog.
          await expect(page.getByRole('dialog', { name: 'two', exact: true })).toBeVisible()
          await expect(page.locator('[data-ask-of="one"] [data-ask-bubble]')).toHaveCount(0)
        }
      }
    })
  }

  test(`first question loading ${duringDrag ? 'during a drag' : 'normally'} respects focus outside the colony`, async ({
    page,
  }) => {
    await setup(page)
    const loading = await delayQuestionChunk(page)
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await expect(page.locator('[data-cat="one"] .figure.sprite')).toBeVisible()
    await expect(page.locator('[data-cat="one"]')).toHaveAttribute('style', /top: 80%/)
    const request = page.waitForRequest((request) =>
      /\/assets\/AskBubble-.*\.js/.test(request.url())
    )
    await page.locator('[data-ask-label="one"]').click()
    await request
    if (duringDrag) await holdFamiliar(page)
    await focusOutsideColony(page)
    loading.release()
    if (duringDrag) {
      await readyWhileHeld(page)
      await page.mouse.up()
    }
    await expect(page.getByTestId('bubble-close')).toBeVisible()
    await waitForPlacementSample(page)
    await expect(page.getByTestId('outside-colony')).toBeFocused()
    await expect(page.getByTestId('outside-colony')).toHaveValue('Continue typing elsewhere')
  })
}

for (const finish of ['drop', 'cancel', 'outside', 'switch', 'replace']) {
  test(`dragged reply restores its input focus safely on ${finish}`, async ({ page }) => {
    let member = asking()
    await setup(page, {
      members: () => [member, asking('two'), card('a')],
      positions: { one: { x: 50, y: 80 }, two: { x: 50, y: 20 }, a: { x: 20, y: 20 } },
    })
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await expect(page.locator('[data-cat="one"]')).toHaveAttribute('style', /top: 80%/)
    await draft(page)
    await expect(page.getByTestId('bubble-reply')).toBeFocused()
    await holdFamiliar(page)
    await expect(page.locator('[data-ask-of="one"] [data-ask-bubble]')).toBeHidden()
    if (finish === 'outside') await focusOutsideColony(page)
    if (finish === 'switch') {
      await page.locator('[data-ask-label="two"]').focus()
      await page.keyboard.press('Enter')
      await expect(page.locator('[data-ask-of="two"] [data-testid="bubble-close"]')).toBeFocused()
    }
    if (finish === 'replace') {
      member = asking('one', 'replacement')
      await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
      await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
    }
    if (finish === 'cancel')
      await page.locator('[data-cat="one"]').dispatchEvent('pointercancel', { pointerId: 1 })
    else await page.mouse.up()
    await waitForPlacementSample(page)
    if (finish === 'drop' || finish === 'cancel') {
      await expect(page.getByTestId('bubble-reply')).toBeFocused()
      await expect(page.getByTestId('bubble-reply')).toHaveValue('Unsubmitted reply')
      await page.keyboard.type(' after dragging')
      await expect(page.getByTestId('bubble-reply')).toHaveValue('Unsubmitted reply after dragging')
    } else if (finish === 'outside') {
      await expect(page.getByTestId('outside-colony')).toBeFocused()
      await expect(page.getByTestId('bubble-reply')).toHaveValue('Unsubmitted reply')
    } else if (finish === 'switch') {
      await expect(page.locator('[data-ask-of="two"] [data-testid="bubble-close"]')).toBeFocused()
    } else {
      await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
      await open(page)
      await page.getByTestId('bubble-say').click()
      await expect(page.getByTestId('bubble-reply')).toHaveValue('')
    }
  })
}

for (const duringDrag of [true, false]) {
  test(`first question loading ${duringDrag ? 'during' : 'after'} dragging completes the initial focus once`, async ({
    page,
  }) => {
    await setup(page)
    const loading = await delayQuestionChunk(page)
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await expect(page.locator('[data-cat="one"] .figure.sprite')).toBeVisible()
    await expect(page.locator('[data-cat="one"]')).toHaveAttribute('style', /top: 80%/)
    const request = page.waitForRequest((request) =>
      /\/assets\/AskBubble-.*\.js/.test(request.url())
    )
    await page.locator('[data-ask-label="one"]').click()
    await request
    await holdFamiliar(page)
    if (duringDrag) {
      loading.release()
      await readyWhileHeld(page)
    }
    await page.mouse.up()
    if (!duringDrag) loading.release()
    await expect(page.locator('[data-ask-label="one"]')).toHaveAttribute('aria-expanded', 'true')
    await expect(page.getByTestId('bubble-close')).toBeFocused()
    await page.getByTestId('bubble-say').click()
    await page.getByTestId('bubble-reply').fill('Keep the initialized draft')
    await holdFamiliar(page)
    await page.mouse.up()
    await expect(page.getByTestId('bubble-reply')).toHaveValue('Keep the initialized draft')
    await waitForPlacementSample(page)
    await expect(page.getByTestId('bubble-close')).not.toBeFocused()
  })
}

for (const cancellation of ['close', 'switch', 'replace']) {
  test(`${cancellation} cancels the old question's pending initial focus`, async ({ page }) => {
    let member = asking()
    await setup(page, {
      members: () => [member, asking('two'), card('a')],
      positions: {
        one: { x: 50, y: 80 },
        two: { x: 50, y: 20 },
        a: { x: 20, y: 20 },
      },
    })
    const loading = await delayQuestionChunk(page)
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await expect(page.locator('[data-cat="one"] .figure.sprite')).toBeVisible()
    await expect(page.locator('[data-cat="one"]')).toHaveAttribute('style', /top: 80%/)
    const request = page.waitForRequest((request) =>
      /\/assets\/AskBubble-.*\.js/.test(request.url())
    )
    await page.locator('[data-ask-label="one"]').click()
    await request
    if (cancellation === 'close') {
      await page.keyboard.press('Escape')
      await expect(page.locator('[data-ask-label="one"]')).toBeFocused()
      loading.release()
      await waitForPlacementSample(page)
      await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
      await expect(page.locator('[data-ask-label="one"]')).toBeFocused()
    } else {
      await holdFamiliar(page)
      loading.release()
      await readyWhileHeld(page)
      if (cancellation === 'switch') {
        await page.locator('[data-ask-label="two"]').focus()
        await page.keyboard.press('Enter')
        await expect(page.locator('[data-ask-of="two"] [data-testid="bubble-close"]')).toBeFocused()
      } else {
        await page.getByTestId('colony-tidy').focus()
        member = asking('one', 'replacement')
        await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
        await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
      }
      await page.mouse.up()
      await waitForPlacementSample(page)
      await expect(page.locator('[data-ask-of="one"] [data-ask-bubble]')).toHaveCount(0)
      if (cancellation === 'switch')
        await expect(page.locator('[data-ask-of="two"] [data-testid="bubble-close"]')).toBeFocused()
      else {
        await expect(page.getByTestId('colony-tidy')).toBeFocused()
        await open(page)
      }
    }
  })
}

test('an open reply survives pressing and dragging its own familiar', async ({ page }) => {
  await setup(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await expect(page.locator('[data-cat="one"]')).toHaveAttribute('style', /top: 80%/)
  await draft(page)
  const box = (await page.locator('[data-cat="one"]').boundingBox())!
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.down()
  await expect(page.locator('[data-ask-bubble]')).toBeHidden()
  await expect(page.getByTestId('bubble-reply')).toHaveValue('Unsubmitted reply')
  await page.mouse.move(box.x + box.width / 2 + 20, box.y + box.height / 2, { steps: 3 })
  await page.mouse.up()
  await expect(page.locator('[data-ask-bubble]')).toBeVisible()
  await expect(page.getByTestId('bubble-reply')).toHaveValue('Unsubmitted reply')
  await waitForPlacementSample(page)
  await expect(page.getByTestId('bubble-close')).not.toBeFocused()
  await expect(page.getByRole('dialog')).toHaveCount(0)
})

test('IME and consumed Escape events keep the reply, while ordinary Escape closes it', async ({
  page,
}) => {
  await setup(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await draft(page)
  for (const variant of ['composing', 'legacy', 'prevented', 'document-composing']) {
    await page.evaluate((variant) => {
      const event = new KeyboardEvent('keydown', {
        key: 'Escape',
        bubbles: true,
        cancelable: true,
        isComposing: variant === 'composing' || variant === 'document-composing',
        keyCode: variant === 'legacy' ? 229 : 27,
      })
      if (variant === 'prevented') event.preventDefault()
      const target = document.querySelector(
        variant === 'document-composing' ? '[data-cat="one"]' : '[data-testid="bubble-reply"]'
      )!
      target.dispatchEvent(event)
    }, variant)
    await expect(page.getByTestId('bubble-reply')).toHaveValue('Unsubmitted reply')
  }
  await page.getByTestId('colony-tidy').focus()
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('bubble-reply')).toHaveValue('Unsubmitted reply')
  await expect(page.getByTestId('colony-tidy')).toBeFocused()
  await page.getByTestId('bubble-reply').focus()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
  await expect(page.locator('[data-ask-label="one"]')).toBeFocused()
})

test('Escape closes another dialog without closing the open reply', async ({ page }) => {
  await setup(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await draft(page)
  const cat = (await page.locator('[data-cat="b"]').boundingBox())!
  await page.mouse.move(cat.x + cat.width / 2, cat.y + cat.height / 2)
  await page.mouse.down()
  await page.mouse.move(cat.x + cat.width / 2 + 10, cat.y + cat.height / 2 + 10)
  await expect(page.getByTestId('colony-gate')).toHaveClass(/\bon\b/)
  const gate = (await page.getByTestId('colony-gate').boundingBox())!
  await page.mouse.move(gate.x + gate.width / 2, gate.y + gate.height / 2, { steps: 3 })
  await page.mouse.up()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByTestId('bubble-reply')).toHaveValue('Unsubmitted reply')
})

for (const focused of [false, true]) {
  test(`label-to-fallback keeps layout stable and ${focused ? 'transfers label focus' : 'preserves unrelated focus'}`, async ({
    page,
  }) => {
    await setup(page, {
      positions: { one: { x: 50, y: 50 }, a: { x: 20, y: 30 }, b: { x: 80, y: 70 } },
    })
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    const label = page.locator('[data-ask-label="one"]'),
      entrance = page.locator('[data-ask-fallback="one"]')
    await expect(page.locator('[data-cat="a"]')).toHaveAttribute('style', /left: 20%/)
    await expect(label).toBeVisible()
    const height = await page
      .getByTestId('colony-field')
      .evaluate((el) => el.getBoundingClientRect().height)
    const target = focused ? label : page.getByTestId('colony-tidy')
    await target.focus()
    await moveFamiliar(page, 'a', { x: 0.5, y: 0.3 })
    await moveFamiliar(page, 'b', { x: 0.5, y: 0.7 })
    await expect(entrance).toBeVisible()
    expect(
      await page.getByTestId('colony-field').evaluate((el) => el.getBoundingClientRect().height)
    ).toBe(height)
    await expect(focused ? entrance : target).toBeFocused()
    if (focused) {
      await page.keyboard.press('Enter')
      await expect(page.getByRole('dialog')).toBeVisible()
    }
  })
}

test('a failed question chunk opens the complete question', async ({ page }) => {
  await setup(page)
  await page.route('**/assets/AskBubble-*.js', (route) => route.abort('failed'))
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await page.locator('[data-ask-label="one"]').click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.getByRole('dialog').getByText('one', { exact: true })).toBeVisible()
  await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
})

test('a question chunk failing after close cannot open an obsolete dialog', async ({ page }) => {
  await setup(page)
  let release!: () => void
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route('**/assets/AskBubble-*.js', async (route) => {
    await gate
    await route.abort('failed')
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  const request = page.waitForRequest((request) => /\/assets\/AskBubble-.*\.js/.test(request.url()))
  await page.locator('[data-ask-label="one"]').click()
  await request
  await page.keyboard.press('Escape')
  const failure = page.waitForEvent('requestfailed', (request) =>
    request.url().includes('/assets/AskBubble-')
  )
  release()
  await failure
  await waitForPlacementSample(page)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.locator('[data-ask-label="one"]')).toBeFocused()
})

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
      ['profession', 'lean', 'successcue', 'success-cue'].filter(name => element.hasAttribute(name))
    )).toEqual([])
    await expect(fallback).toHaveCSS('opacity', '0.55')
    await expect(fallback).toHaveCSS('filter', 'none')
    await expect(page.locator('[data-cat="one"] .figure')).toHaveCSS('opacity', '1')
    const request = failed
      ? page.waitForEvent('requestfailed', (request) =>
          request.url().includes('/assets/FamiliarFigure-')
        )
      : undefined
    release()
    if (failed) {
      await request
      await waitForPlacementSample(page)
      await expect(ghost.locator('[data-fallback="formal"]')).toBeVisible()
      expect(await ghost.locator('[data-fallback="formal"]').evaluate(element =>
        ['profession', 'lean', 'successcue', 'success-cue'].filter(name => element.hasAttribute(name))
      )).toEqual([])
      await expect(fallback).toHaveCSS('opacity', '0.55')
      await expect(fallback).toHaveCSS('filter', 'none')
    } else {
      await expect(ghost.locator('.figure.sprite')).toBeVisible()
      await expect(ghost.locator('.body-motion')).toHaveCSS('opacity', '0.55')
    }
  })

  test(`figure ${failed ? 'failure keeps' : 'loading reserves'} the 42px and 54px formal fallback`, async ({
    page,
  }) => {
    await setup(page, {
      members: () => [
        asking(),
        card('a', { avatar: 'boss', preset: 'boss', leader: true }),
        card('b'),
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
    const before = await page
      .locator('[data-cat="one"]')
      .evaluate((el) => el.getBoundingClientRect().height)
    for (const [id, size] of [
      ['one', 42],
      ['a', 54],
    ] as const)
      expect(
        await page
          .locator(`[data-cat="${id}"] .figure`)
          .evaluate((el) => ({ width: el.clientWidth, height: el.clientHeight }))
      ).toEqual({ width: size, height: size })
    const failure = failed
      ? page.waitForEvent('requestfailed', (request) =>
          request.url().includes('/assets/FamiliarFigure-')
        )
      : undefined
    release()
    if (failed) {
      await failure
      await waitForPlacementSample(page)
      await expect(page.locator('[data-cat="one"] [data-fallback="formal"]')).toBeVisible()
    } else await expect(page.locator('[data-cat="one"] [data-layer="base"]')).toBeVisible()
    expect(
      await page.locator('[data-cat="one"]').evaluate((el) => el.getBoundingClientRect().height)
    ).toBe(before)
  })
}

test('an above card grows upward on errors without overlapping its familiar', async ({ page }) => {
  await setup(page)
  await page.route('**/console/commissions/c-one/answer', (route) =>
    route.fulfill({ status: 500, json: { detail: 'unavailable' } })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await expect(page.locator('[data-cat="one"]')).toHaveAttribute('style', /top: 80%/)
  await draft(page)
  await expect(page.locator('[data-ask-bubble]')).not.toHaveClass(/\bbelow\b/)
  const probe = await page.evaluateHandle(() => {
    let overlap = false
    const sample = () => {
      const a = document.querySelector('[data-ask-bubble]')!.getBoundingClientRect(),
        b = document.querySelector('[data-cat="one"]')!.getBoundingClientRect()
      overlap ||= a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top
    }
    const observer = new MutationObserver(sample)
    observer.observe(document.querySelector('[data-ask-of="one"]')!, {
      attributes: true,
      childList: true,
      subtree: true,
    })
    return {
      stop() {
        sample()
        observer.disconnect()
        return overlap
      },
    }
  })
  await page.locator('[data-confirm="yes"]').click()
  await expect(page.getByTestId('bubble-error')).toBeVisible()
  expect(await probe.evaluate((probe) => probe.stop())).toBe(false)
  await probe.dispose()
  await expect(page.getByTestId('bubble-reply')).toHaveValue('Unsubmitted reply')
})

test('retaining a blocked card clamps its tail inside the card', async ({ page }) => {
  await setup(page, {
    positions: { one: { x: 20, y: 50 }, a: { x: 80, y: 20 }, b: { x: 80, y: 80 } },
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await open(page)
  const before = await relativeCardRect(page, 'one')
  await page.locator('[data-cat="one"]').evaluate((el) => {
    for (let step = 0; step < 20; step++)
      el.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
  })
  await expect.poll(() => availableCardSpot(page, 'one')).toBeNull()
  await waitForPlacementSample(page)
  expect(await relativeCardRect(page, 'one')).toEqual(before)
  const { tail, width } = await page.locator('[data-ask-bubble]').evaluate((el: HTMLElement) => ({
    tail: parseFloat(el.style.getPropertyValue('--tail')),
    width: el.offsetWidth,
  }))
  expect(tail).toBeGreaterThanOrEqual(10)
  expect(tail).toBeLessThanOrEqual(width - 10)
})

for (const answered of [false, true]) {
  test(`question ${answered ? 'completion' : 'replacement'} restores focused input to an available control`, async ({
    page,
  }) => {
    let member = asking()
    await setup(page, { members: () => [member, card('a'), card('b')] })
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await draft(page)
    member = answered ? card('one') : asking('one', 'replacement')
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
    await expect(page.locator('[data-ask-bubble]')).toHaveCount(0)
    if (answered) await expect(page.locator('.land-name')).toBeFocused()
    else {
      await expect(page.locator('[data-ask-label="one"]')).toBeFocused()
      await page.keyboard.press('Enter')
      await expect(page.locator('[data-ask-bubble]')).toBeVisible()
      await expect(page.locator('[data-confirm="yes"]')).toBeDisabled()
    }
  })
}

test('a card really fits inline while avoiding another members fallback', async ({ page }) => {
  await setup(page, {
    members: () => [
      asking(),
      asking('two'),
      card('blocker'),
      card('above'),
      card('far-a'),
      card('far-b'),
    ],
    positions: {
      one: { x: 30, y: 80 },
      two: { x: 45, y: 20 },
      blocker: { x: 45, y: 35 },
      above: { x: 30, y: 55 },
      'far-a': { x: 80, y: 25 },
      'far-b': { x: 80, y: 65 },
    },
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  const entrance = page.locator('[data-ask-fallback="two"]')
  await expect(entrance).toBeVisible()
  await open(page)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.locator('[data-ask-bubble]')).toHaveClass(/\bbelow\b/)
  const a = (await page.locator('[data-ask-bubble]').boundingBox())!,
    b = (await entrance.boundingBox())!
  expect(a.x + a.width).toBeLessThan(b.x)
  await entrance.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('dialog').getByText('two', { exact: true })).toBeVisible()
})
