/** Looking for what was said and being taken there, keeping one at the top, and being told that something is over: against the stand-in for the host. */
import { expect, test, type Page } from '@playwright/test'
import { createMock } from '../../scripts/agency-mock.mjs'

let mock: ReturnType<typeof createMock>
let origin: string
test.beforeEach(async ({ page }) => {
  mock = createMock({ scene: 'long', pace: 120 })
  origin = `http://127.0.0.1:${await mock.listen(0)}`
  await page.addInitScript(() => {
    localStorage.setItem('locale', 'zh-CN')
    localStorage.setItem('neko-dark-mode', 'false')
  })
})
test.afterEach(async () => { await mock.close() })

const rowOf = (id: string) => mock.state.sessions.find((each) => each.id === id)!
async function open(page: Page, session = 's-xiaodi') {
  await page.goto(`${origin}/ui/agency/s/${session}`)
  await expect(page.locator('.stream__inner.is-drawn')).toBeVisible()
}
async function find(page: Page, words: string) {
  await page.keyboard.press('Control+k')
  await page.locator('.rail__field input').fill(words)
}

test('what was said is found, and leads to where it was said: in the conversation that is shown, and in another', async ({ page }) => {
  await open(page)
  // What is typed takes the place of the name: nothing below moves for it.
  const top = () => page.locator('.rail__rows').evaluate((el) => el.getBoundingClientRect().top)
  const before = await top()
  await page.getByTestId('agency-find').click()
  await expect(page.locator('.rail__field input')).toBeFocused()
  expect(await top()).toBe(before)
  await page.keyboard.press('Escape')
  await expect(page.locator('.rail__field')).toBeHidden()
  const said = page.locator('[data-entry]', { hasText: '第 121 件事' })
  await expect(said).toHaveCount(0)
  await find(page, '第 121 件事')
  const found = page.getByTestId('found')
  await expect(found.locator('mark')).toHaveText(['第', '121', '件事'])
  await found.locator('.found__place').click()
  await expect(said).toBeInViewport()
  // From elsewhere: it is opened there at once, not at its end first.
  // (Of the way back the star is left while something is typed over the name.)
  await page.locator('.rail__star').click()
  await expect(page.getByTestId('agency-home')).toBeVisible()
  await found.locator('.found__place').click()
  await expect(said).toBeInViewport()
  await expect(page.getByTestId('to-latest')).toBeVisible()
  // Down with the keys: from the names to the places, and in.
  await page.locator('.rail__field input').fill('周六')
  // (What was found for the words before stays until something is known of these.)
  await expect(found.locator('[data-found]').first()).toHaveAttribute('data-found', 's-zhencha')
  await page.locator('[data-line]').first().focus()
  await page.keyboard.press('ArrowDown')
  await expect(found.locator('.found__place').first()).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/s-zhencha$/)
  // Nothing of the kind, neither a name nor a word.
  await page.locator('.rail__field input').fill('没有这样的话')
  await expect(page.locator('.rail__said')).toBeVisible()
  await expect(found).toHaveCount(0)
})

test('the place that was asked for last is the one that is gone to, and one that could not be read once it can', async ({ page }) => {
  await open(page)
  const place = (words: string) => page.getByTestId('found').locator('.found__place', { hasText: words })
  const said = (words: string) => page.locator('[data-entry]', { hasText: words })
  // What is far up is read when it is gone to: held back for the first, and refused for the third.
  let let_go = () => {}
  let how: 'hold' | 'refuse' | '' = 'hold'
  await page.route(/\/journal\?.*before=/, async (route) => {
    const now = how
    if (now === 'hold') { how = ''; await new Promise<void>((done) => { let_go = done }) }
    if (now === 'refuse') return route.fulfill({ status: 500, body: '{}' })
    return route.continue()
  })
  await find(page, '第 121 件事')
  await place('第 121 件事').click()
  await page.locator('.rail__field input').fill('第 180 件事')
  await place('第 180 件事').click()
  await expect(said('第 180 件事').first()).toBeInViewport()
  let_go()
  await page.waitForTimeout(700)
  await expect(said('第 180 件事').first()).toBeInViewport()

  how = 'refuse'
  await page.locator('.rail__field input').fill('第 60 件事')
  await place('第 60 件事').click()
  // (Those around it could not be read either.)
  const again = page.locator('.stream__turns > *').filter({ has: said('第 60 件事') }).locator('.turn__failed .textlink')
  await expect(again).toBeInViewport()
  how = ''
  await again.click()
  // As one that is gone to stands: a third of the way down, and not where its turn begins.
  const there = page.locator('[data-entry]:not([data-entry^="outline:"])', { hasText: '第 60 件事' }).first()
  await expect.poll(() => there.evaluate((el) => {
    const talk = document.querySelector('.stream__scroll')!
    return Math.round((el.getBoundingClientRect().top - talk.getBoundingClientRect().top) / talk.clientHeight * 10)
  })).toBe(3)
})

test('one that is pinned goes to the top and stays there, and back', async ({ page }) => {
  await open(page)
  const line = page.locator('[data-session="s-sanhuo"]')
  const head = page.locator('.rail__title', { hasText: '置顶' })
  await expect(head).toHaveCount(0)
  // Refused, it says why, and stays where it is; what goes on in the list meanwhile does not take that away.
  await page.route('**/pin', (route) => route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":{"code":"boom"}}' }), { times: 1 })
  await page.getByTestId('session-more').click()
  await page.getByRole('menuitem', { name: '置顶' }).click()
  await expect(page.getByTestId('agency-unpinned')).toBeVisible()
  await expect(head).toHaveCount(0)
  // One that was sent out by another is there for a while only: it goes with that one, and has no pin.
  await expect(page.locator('[data-session="s-dagong"]')).toBeVisible()
  await expect(page.locator('[data-pin="s-dagong"]')).toHaveCount(0)
  await line.hover()
  await page.locator('[data-pin="s-sanhuo"]').click()
  await expect(head).toBeVisible()
  await expect.poll(() => mock.state.calls.filter((each) => each.path.endsWith('/pin')).map((each) => each.body)).toEqual([{ pinned: true }])
  const tops = () => page.evaluate(() => ['s-sanhuo', 's-xiaodi'].map((id) => document.querySelector(`[data-session="${id}"]`)!.getBoundingClientRect().top))
  await expect.poll(async () => { const [mine, other] = await tops(); return mine! < other! }).toBe(true)
  await page.reload()
  await expect(head).toBeVisible()
  // The same from the menu of the conversation.
  await line.click()
  await expect(page.locator('.head__title')).toHaveText(rowOf('s-sanhuo').name)
  await page.getByTestId('session-more').click()
  await page.getByRole('menuitem', { name: '取消置顶' }).click()
  await expect(head).toHaveCount(0)
  // A member its leader has made is under that one as well, and lasts.
  rowOf('s-dagong').lasts = true
  await page.reload()
  await expect(page.locator('[data-pin="s-dagong"]')).toHaveCount(1)
  // The pin takes the place of the time. Where there is none, among those put away, the time stays.
  const time = line.locator('.line__end')
  await line.hover()
  await expect(time).toHaveCSS('opacity', '0')
  mock.state.archived = [{ ...rowOf('s-sanhuo'), archived: true }]
  await page.getByTestId('agency-archived').click()
  await expect(page.locator('[data-pin]')).toHaveCount(0)
  await line.hover()
  await page.waitForTimeout(300)
  await expect(time).toHaveCSS('opacity', '1')
})

test('that something handed over here is over is told while the window is not in front, once the user agreed', async ({ page }) => {
  await page.addInitScript(() => {
    const told: { title: string; body: string }[] = []
    class Told {
      static permission = 'default'
      static requestPermission = async () => { Told.permission = 'granted'; return 'granted' }
      onclick: (() => void) | null = null
      constructor(title: string, { body }: { body: string }) { told.push({ title, body }); Object.assign(window, { last: this }) }
      close() {}
    }
    Object.assign(window, { Notification: Told, told, away: false, brought: 0, nekoWindowControl: { restore: () => { (window as any).brought += 1 } } })
    document.hasFocus = () => !(window as any).away
  })
  const row = rowOf('s-xiaodi')
  const stands = (status: string, state: string) => {
    Object.assign(row, { state, ask: null, subagents_running: 0, last_active_at: Date.now() / 1000, commission: { ...row.commission, id: 'c-mine', title: '厨房那几箱', status, by_user: true }, rev: mock.state.cursor += 1 })
    mock.push('sessions', { sessions: [row] })
  }
  stands('working', 'working')
  await open(page)
  await page.getByTestId('notice-yes').click()
  await expect(page.getByTestId('notice-ask')).toHaveCount(0)
  const told = () => page.evaluate(() => (window as any).told)
  // In front, they see it.
  stands('done', 'idle')
  await expect(page.locator('.head__state')).toContainText('闲着')
  stands('working', 'working')
  await expect(page.locator('.head__state')).toContainText('在忙')
  expect(await told()).toEqual([])
  await page.evaluate(() => { (window as any).away = true })
  await page.getByTestId('to-colony').click()
  stands('done', 'idle')
  await expect.poll(told).toEqual([{ title: `${row.name}办完了`, body: '厨房那几箱' }])
  await page.evaluate(() => (window as any).last.onclick())
  await expect(page).toHaveURL(/s-xiaodi$/)
  expect(await page.evaluate(() => (window as any).brought)).toBe(1)
  // Not any more, once they say so.
  await page.getByTestId('session-more').click()
  // It says how it stands, and that it is of all of them.
  await expect(page.getByRole('menuitem', { name: '谁办完了都叫我' })).toContainText('开着')
  await page.getByRole('menuitem', { name: '谁办完了都叫我' }).click()
  stands('working', 'working')
  await expect(page.locator('.head__state')).toContainText('在忙')
  stands('failed', 'idle')
  await expect(page.locator('.head__state')).not.toContainText('在忙')
  expect(await told()).toHaveLength(1)
})
