/** A familiar of another program, from being picked to being given its first task, against the same stand-in for the host as `agency.e2e.ts`. */
import { expect, test } from '@playwright/test'
import { createMock } from '../../scripts/agency-mock.mjs'

let mock: ReturnType<typeof createMock>
let origin: string
test.beforeEach(async ({ page }) => {
  mock = createMock({ scene: 'idle', pace: 60 })
  origin = `http://127.0.0.1:${await mock.listen(0)}`
  await page.addInitScript(() => { localStorage.setItem('locale', 'zh-CN'); localStorage.setItem('neko-dark-mode', 'false') })
})
test.afterEach(async () => { await mock.close() })
const asked = (method: string, path: RegExp) => mock.state.calls.filter((call) => call.method === method && path.test(call.path)).map((call) => call.body)

test('one of another program is summoned with an account, given somebody to call in, and put to work', async ({ page }) => {
  await page.goto(`${origin}/ui/agency`)
  await expect(page.locator('.home')).toBeVisible()
  await page.keyboard.press('Control+n')
  await page.locator('.tile[data-kind="codex"]').click()
  // The one with room left that nobody works with; the one that is used up cannot be picked.
  await expect(page.locator('[data-account="acc_work"]')).toHaveAttribute('aria-checked', 'true')
  await expect(page.locator('[data-account="acc_spare"]')).toBeDisabled()
  await page.getByTestId('summon-take').click()
  await page.getByTestId('summon-about').fill('把搬家清单按重量排好')
  await page.locator('input[data-testid="summon-name"], [data-testid="summon-name"] input').fill('搬家')
  await page.getByTestId('summon-make').click()

  await expect(page).toHaveURL(/\/agency\/s\/s-new-/)
  expect(asked('POST', /familiars$/)).toEqual([expect.objectContaining({ name: '搬家', runtime: 'codex', account: 'acc_work', duty: '把搬家清单按重量排好' })])

  await page.getByTestId('session-more').click()
  await page.getByRole('menuitem', { name: '可以请谁帮忙' }).click()
  await page.locator('.mates li[data-kind="claude-code"] .el-checkbox').click()
  await expect.poll(() => asked('PUT', /partners$/)).toEqual([{ partners: [{ runtime: 'claude-code', note: '' }] }])
  await page.keyboard.press('Escape')

  await page.getByTestId('composer-field').fill('先排客厅的')
  await page.keyboard.press('Enter')
  await expect.poll(() => asked('POST', /commissions$/)).toEqual([{ text: '先排客厅的' }])
})
