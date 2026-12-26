/** What the agency shows of how far a familiar is and how much it uses, against the same stand-in for the host as `agency.e2e.ts`. */
import { expect, test, type Page } from '@playwright/test'
import { createMock } from '../../scripts/agency-mock.mjs'

let mock: ReturnType<typeof createMock>
let origin: string
test.beforeEach(async () => {
  mock = createMock({ scene: 'board' })
  origin = `http://127.0.0.1:${await mock.listen(0)}`
})
test.afterEach(async () => { await mock.close() })
async function open(page: Page, path: string, locale = 'zh-CN') {
  await page.addInitScript((words) => { localStorage.setItem('locale', words); localStorage.setItem('neko-dark-mode', 'false') }, locale)
  await page.goto(`${origin}/ui/agency${path}`)
}
const session = '/s/s-xiaodi'

test('of the three cards over the small numbers one is open at a time, and Escape puts it away', async ({ page }) => {
  await open(page, session)
  await page.getByTestId('number-context').focus()
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('context-card')).toBeVisible()
  await page.getByTestId('number-speed').focus()
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('speed-card')).toBeVisible()
  await expect(page.getByTestId('context-card')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('speed-card')).toHaveCount(0)
  await expect(page.getByTestId('number-speed')).toBeFocused()
})

test('a kind that says only how much it remembers has that number, and what it does not say is not put as nothing', async ({ page }) => {
  mock.state.sessions.find(({ id }) => id === 's-xiaodi')!.runtime = 'codex'
  await open(page, session)
  await expect(page.getByTestId('number-context')).toHaveText('记了 34%')
  await expect(page.getByTestId('number-speed')).toHaveText('—')
  await expect(page.getByTestId('number-allowance')).toHaveText('—')
  await page.getByTestId('number-context').click()
  const card = page.getByTestId('context-card')
  await expect(card).toContainText('8.7 万 / 25.8 万')
  // One bar, without the parts it does not tell.
  await expect(card.locator('.nk-gauge')).toBeVisible()
  await expect(card.locator('.parts')).toHaveCount(0)
  await page.getByTestId('number-speed').click()
  await expect(page.getByTestId('speed-card')).toContainText('这种使魔不报这个数')
})

test('a step of the plan leads to where in the conversation it was done', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await open(page, session)
  await page.getByTestId('board-task').locator('.bcard__head').click()
  await page.locator('.tstep', { hasText: '加进总表' }).first().click()
  const line = page.locator('.stream__inner [data-entry]:focus-within')
  await expect(line).toBeInViewport()
  await expect(line).toContainText('总表')
})

test('what came of the work is a line each, which opens where it is and leads on to all of it', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await open(page, session)
  const line = page.getByTestId('board-changes').locator('.quiet__head')
  await expect(line).toHaveAttribute('aria-expanded', 'false')
  // Nothing in it wants the user: no color.
  await expect(page.getByTestId('overview').locator('[data-tone]')).toHaveCount(0)
  await line.click()
  await expect(page.getByTestId('board-changes').getByText('tools/export.py')).toBeVisible()
  // Opened, it is a card, and says in its head what was added and taken away in all.
  await expect(line).toContainText('+10')
  await line.click()
  await expect(page.getByTestId('board-changes').getByText('tools/export.py')).toHaveCount(0)
  await line.click()
  await page.getByTestId('board-changes-all').click()
  await page.getByTestId('overview-back').click()
  await expect(line).toHaveAttribute('aria-expanded', 'true')
})

test('what was handed over since the user last read there is marked until it is opened', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const row = mock.state.sessions.find(({ id }) => id === 's-xiaodi')!
  Object.assign(row, { unread: true, read_cursor: 0 })
  await open(page, session)
  const said = page.getByTestId('board-made').locator('.quiet__said')
  await expect(said).toHaveAttribute('data-tone', 'new')
  // To have read the conversation to its end is not to have looked at that.
  await expect.poll(() => row.read_cursor).toBe(row.cursor)
  await expect(said).toHaveAttribute('data-tone', 'new')
  // Nor to have gone elsewhere and come back.
  await page.locator('[data-session="s-zhencha"]').click()
  await expect(said).toHaveText('2 件')
  await page.goBack()
  await expect(said).toHaveText('1 件')
  await expect(said).toHaveAttribute('data-tone', 'new')
  await page.getByTestId('board-made').locator('.quiet__head').click()
  await expect(said).not.toHaveAttribute('data-tone')
  await page.reload()
  await expect(said).toBeVisible()
  await expect(said).not.toHaveAttribute('data-tone')
})

test('what is opened of another turn is that turn\'s: what is new stays marked, and a picture lost there is not lost here', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const row = mock.state.sessions.find(({ id }) => id === 's-xiaodi')!
  Object.assign(row, { unread: true, read_cursor: 0 })
  // Two commissions may have the same picture in the same place: it goes by the same id then.
  const picture = (id: string, name: string) => ({ id, name, mime: 'image/png', bytes: 2048 })
  const add = (entry: Record<string, unknown>) => { mock.state.cursor += 1; mock.state.journals.get('s-xiaodi')!.push({ at: Date.now() / 1000, ...entry, cursor: mock.state.cursor, rev: mock.state.cursor }) }
  for (const [commission, artifacts] of [['c-old', [picture('a-1', '旧图.png'), picture('a-2', '动线.png')]], ['c-next', [picture('a-1', '新图.png')]]] as const) {
    const turn = `${commission}/1`
    add({ type: 'turn', id: turn, turn, commission, ended_at: Date.now() / 1000, end: 'done', usage: { requests: 1, tokens: 9 } })
    add({ type: 'report', id: `${commission}:2`, turn, commission, status: 'done', text: '画好了', artifacts })
  }
  await page.route('**/commissions/c-old/artifacts/a-1/content', (route) => route.fulfill({ status: 404 }))
  await open(page, session)
  const said = page.getByTestId('board-made').locator('.quiet__said')
  await expect(said).toHaveAttribute('data-tone', 'new')
  const beside = page.getByTestId('overview')
  await page.locator('.turn[data-turn="c-old/1"] [data-made="a-2"] button').click()
  await expect(beside.locator('[data-made="a-1"]')).toContainText('PNG · 2.0 KB')
  await page.keyboard.press('Escape')
  await expect(said).toHaveAttribute('data-tone', 'new')
  await page.locator('.turn[data-turn="c-old/1"] [data-made="a-2"] button').click()
  await expect(beside.locator('[data-made="a-1"]')).toContainText('PNG · 2.0 KB')
  // Another turn's, without going back first.
  await page.locator('.turn[data-turn="c-next/1"] [data-made="a-1"] button').click()
  await expect(beside.locator('[data-made="a-1"] img')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(said).toHaveAttribute('data-tone', 'new')
  // From its card as well the keys go along, and lead back.
  await page.getByTestId('board-made').locator('.quiet__head').click()
  await expect(said).not.toHaveAttribute('data-tone')
  await page.getByTestId('board-made').locator('[data-made="a-1"] button').click()
  await expect(page.getByTestId('overview-back')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('board-made')).toBeVisible()
})

test('the star stands on the edge of the list, wide or narrow, and does not keep the edge from being moved', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await open(page, session)
  const off = () => page.evaluate(() => {
    const star = document.querySelector('.agency__star')!.getBoundingClientRect()
    return Math.abs(star.x + star.width / 2 - document.querySelector('.rail')!.getBoundingClientRect().right)
  })
  await expect(page.locator('.agency__star')).toBeVisible()
  await expect(page.locator('.rail')).toBeVisible()
  await expect.poll(off).toBeLessThanOrEqual(1)
  await page.mouse.move(300, 450)
  await page.mouse.down()
  await page.mouse.move(340, 450, { steps: 4 })
  await page.mouse.up()
  await expect.poll(() => page.locator('.rail').evaluate((el) => el.clientWidth)).toBe(340)
  await expect.poll(off).toBeLessThanOrEqual(1)
  await page.setViewportSize({ width: 1000, height: 900 })
  await expect(page.locator('.rail--strip')).toBeVisible()
  await expect.poll(off).toBeLessThanOrEqual(1)
})

test('narrow, the overview lies over the conversation, but not over the input nor the numbers under it', async ({ page }) => {
  await page.setViewportSize({ width: 1240, height: 900 })
  await open(page, session)
  await page.getByTestId('overview-toggle').click()
  await expect(page.getByTestId('board-task')).toBeVisible()
  for (const id of ['composer-send', 'number-allowance']) {
    // Whatever lies on top of its middle belongs to it.
    await expect.poll(() => page.getByTestId(id).evaluate((el) => {
      const { x, y, width, height } = el.getBoundingClientRect()
      return el.contains(document.elementFromPoint(x + width / 2, y + height / 2))
    }), id).toBe(true)
  }
})

test('the usage page answers one question, and what is behind it is one step on and back', async ({ page }) => {
  await open(page, session)
  await page.getByTestId('agency-usage-entry').click()
  await expect(page.getByTestId('usage-pill')).toBeVisible()
  await page.getByTestId('usage-more').click()
  await expect(page.locator('.kcard').first()).toBeVisible()
  // By the name it goes by, never by the one the code has for it.
  await expect(page.locator('.kcard[data-kind="codex"] h4')).toHaveText('Codex')
  await page.goBack()
  await expect(page.getByTestId('hour-grid')).toBeVisible()
})

for (const locale of ['ja', 'pt']) {
  test(`${locale}: the three ways at the foot of the list stand side by side, whole`, async ({ page }) => {
    await open(page, '/usage', locale)
    await expect(page.getByTestId('usage-pill')).toBeVisible()
    const labels = await page.locator('.rail__link > span').evaluateAll((all) => all.map((el) => ({ cut: el.scrollWidth > el.clientWidth + 1, lines: Math.round(el.getBoundingClientRect().height / parseFloat(getComputedStyle(el).lineHeight)) })))
    expect(labels).toEqual(Array(3).fill({ cut: false, lines: 1 }))
  })
}

test('that little is left of its account is said over the input until it is put away, and the number under it stays', async ({ page }) => {
  const work = { id: 'acc_work', name: '公司那个号' }
  for (const id of ['s-xiaodi', 's-dagong']) Object.assign(mock.state.sessions.find((row) => row.id === id)!, { runtime: 'codex', account: { id: work.id, name: work.name } })
  await open(page, session)
  const note = page.getByTestId('quota-note')
  await expect(note).toContainText('公司那个号这一周只剩 9%')
  await expect(page.getByTestId('number-allowance')).toHaveText('还剩 9%')
  await page.getByTestId('number-allowance').click()
  await expect(page.getByTestId('own-quota')).toContainText('7 天')
  await expect(page.getByTestId('allowance-card')).toContainText('不会自己换号')
  await page.keyboard.press('Escape')
  await page.getByTestId('quota-seen').click()
  await expect(note).toHaveCount(0)
  await expect(page.getByTestId('number-allowance')).toHaveText('还剩 9%')
  // Of the account: another that works with it says nothing of it either.
  await page.goto(`${origin}/ui/agency/s/s-dagong`)
  await expect(page.getByTestId('number-allowance')).toHaveText('还剩 9%')
  await expect(note).toHaveCount(0)
})
test('from there another is summoned, of the same kind and with an account that has more left', async ({ page }) => {
  Object.assign(mock.state.sessions.find((row) => row.id === 's-xiaodi')!, { runtime: 'codex', account: { id: 'acc_work', name: '公司那个号' } })
  await open(page, session)
  await page.getByTestId('quota-another').click()
  await expect(page).toHaveURL(/\/agency\/summon\?kind=codex$/)
})
