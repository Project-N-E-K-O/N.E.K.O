import { describe, expect, it } from 'vitest'
import enUS from '@/i18n/authoring/en-US'
import zhCN from '@/i18n/authoring/zh-CN'
import { publishGuide } from './publishGuide'

describe('the beginner guide', () => {
  // A desktop build has no source folder and does not use a uv on the PATH: the buttons do that work.
  it.each([
    ['en-US', enUS],
    ['zh-CN', zhCN],
  ])('names the buttons and problems as the page does (%s)', (locale, words) => {
    const { pages, tools } = publishGuide(locale)
    const required = pages.toolchain.sections[1]!.steps!.join()
    for (const text of [pages.toolchain.summary, required, tools.uv.purpose]) {
      expect(text).toContain(words.toolEnvironmentPrepare)
    }
    const problems = JSON.stringify(pages.repository)
    expect(problems).toContain(words.workflowPreview)
    expect(problems).toContain(words.workflowApply)
    expect(problems).toContain(words.publishActionsOutdated.split(/[:：]/)[0])
    // An outdated release.yml blocks publishing with a message of its own; the one above never names it.
    const blocker = words.publishRepoReleaseWorkflow.replace('.github/workflows/', '').split(/，|\. /)[0]
    expect(blocker).toContain('release.yml ')
    expect(problems).toContain(blocker)
  })
})
