// @vitest-environment happy-dom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import type { Component } from 'vue'
import { createI18n } from 'vue-i18n'
import ElementPlus from 'element-plus'
import words from '@/i18n/power/en-US'
import zh from '@/i18n/power/zh-CN'
import es from '@/i18n/power/es'
import type { BoardCard, FamiliarGrowth, FamiliarResume, ShelvedFamiliar } from '@/api/console'
import LevelBadge from './LevelBadge.vue'
import FamiliarCard from './home/FamiliarCard.vue'
import GrowthPane from './space/GrowthPane.vue'
import LibraryPane from './space/LibraryPane.vue'
import ResumePane from './space/ResumePane.vue'

const api = vi.hoisted(() => ({
  getLibrary: vi.fn(), getResume: vi.fn(), recallFamiliar: vi.fn(), listProjects: vi.fn(),
  consoleErrorCode: () => null,
}))
vi.mock('@/api/console', () => api)

let cleanup: (() => void) | undefined
async function flush() { for (let i = 0; i < 8; i++) { await Promise.resolve(); await nextTick() } }
async function mount(component: Component, props: Record<string, unknown>, locale = 'en-US') {
  const container = document.createElement('div')
  document.body.append(container)
  const app = createApp({ render: () => h(component, props) })
  app.use(ElementPlus)
  app.use(createI18n({
    legacy: false, locale,
    messages: {
      'en-US': { power: words, common: { cancel: 'Cancel' } }, 'zh-CN': { power: zh, common: { cancel: '取消' } },
      es: { power: es, common: { cancel: 'Cancelar' } },
    },
  }))
  app.mount(container)
  cleanup = () => { app.unmount(); container.remove() }
  await flush()
  return container
}
afterEach(() => { cleanup?.(); cleanup = undefined; vi.clearAllMocks() })
const byTest = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLElement | null
const text = (element: Element | null | undefined) => (element?.textContent ?? '').replace(/\s+/g, ' ').trim()

const growth = (over: Partial<FamiliarGrowth> = {}): FamiliarGrowth => ({
  level: { level: 5, done: 12, since: 10, next: 15 },
  stats: {
    reliable: { part: 12, of: 13, value: 92 },
    clean: { part: 10, of: 12, value: 83 },
    independent: { part: 9, of: 12, value: 75 },
    social: { part: 3, of: 12, value: 25 },
  },
  pace_seconds: 720, streak: 4, best_streak: 7, projects: 2, days: 12,
  mastery: [{ preset: 'scout', done: 9 }, { preset: 'worker', done: 3 }],
  badges: ['streak_5', 'comeback', 'first_job'], title: 'streak_5',
  ...over,
})
const card = (over: Partial<BoardCard> = {}): BoardCard => ({
  id: 's1', name: 'Shop/scout', kind: 'line', lanlan_name: 'Lan', runtime: 'builtin', workdir: 'D:/code/shop',
  preset: 'scout', avatar: 'scout', label: '', description: '', title: 'links', duty: 'Checks the links',
  duty_by: 'user', doing: '', summary: '', state: 'asleep', leader: false, parent: null, model: 'agent-model', commission: null, ...over,
})

describe('the level of a familiar', () => {
  it('is said with how many more it takes to reach the next one', async () => {
    await mount(LevelBadge, { level: { level: 5, done: 12, since: 10, next: 15 }, bar: true })
    const badge = byTest('familiar-level')!
    expect(text(badge)).toBe('Lv.5')
    expect(badge.getAttribute('title')).toBe('3 more done to reach level 6')
    // Two of the five this level takes are done.
    expect((badge.querySelector('.fill') as HTMLElement).style.width).toBe('40%')
    expect(badge.querySelector('[role="progressbar"]')!.getAttribute('aria-valuenow')).toBe('40')
  })

  it('shows no bar where none is asked for, and an empty one at the start of a level', async () => {
    await mount(LevelBadge, { level: { level: 1, done: 0, since: 0, next: 1 } })
    expect(byTest('familiar-level')!.querySelector('.bar')).toBeNull()
    cleanup?.()
    await mount(LevelBadge, { level: { level: 3, done: 3, since: 3, next: 6 }, bar: true })
    expect((byTest('familiar-level')!.querySelector('.fill') as HTMLElement).style.width).toBe('0%')
  })

  it('is on the card of a familiar that has one, and not on that of one another familiar started', async () => {
    await mount(FamiliarCard, { card: card({ level: { level: 3, done: 4, since: 3, next: 6 } }) })
    expect(byTest('familiar-level')!.getAttribute('data-level')).toBe('3')
    cleanup?.()
    await mount(FamiliarCard, { card: card({ kind: 'child', level: null }) })
    expect(byTest('familiar-level')).toBeNull()
  })
})

describe('how a familiar works', () => {
  it('tells each share with where it comes from', async () => {
    await mount(GrowthPane, { growth: growth() })
    const stat = (name: string) => document.querySelector(`[data-stat="${name}"]`) as HTMLElement
    expect(text(stat('reliable'))).toContain('Reliable')
    expect(text(stat('reliable'))).toContain('92%')
    expect(text(stat('reliable'))).toContain('12 done of the 13 it finished working on')
    expect((stat('clean').querySelector('.fill') as HTMLElement).style.width).toBe('83%')
    expect(text(stat('independent'))).toContain('9 of the 12 it did without stopping to ask you')
    expect(text(stat('social'))).toContain('3 of the 12 it did together with other familiars')
    expect(text(byTest('growth-next'))).toBe('3 more done to reach level 6')
    expect(text(byTest('growth-title'))).toBe('Five in a row')
    expect(text(byTest('growth-facts'))).toBe('Usually 12 min to get one done4 done in a rowBest run: 7Worked in 2 projectsHere for 12 days')
    expect(text(byTest('growth-mastery'))).toBe('Scout cat: 9Helper cat: 3')
  })

  it('says of a share of too few things that it is too early, and draws no bar for it', async () => {
    const few = { part: 2, of: 2, value: null }
    await mount(GrowthPane, {
      growth: growth({
        level: { level: 2, done: 2, since: 1, next: 3 },
        stats: { reliable: few, clean: few, independent: few, social: { part: 0, of: 2, value: null } },
        pace_seconds: null, streak: 2, best_streak: 2, projects: 0, days: 0, mastery: [], badges: [], title: null,
      }),
    })
    const stat = document.querySelector('[data-stat="clean"]') as HTMLElement
    expect(text(stat)).toContain('Too early to say')
    expect(text(stat)).toContain('Fewer than 3 things so far')
    expect(stat.querySelector('.fill')).toBeNull()
    expect(byTest('growth-title')).toBeNull()
    expect(byTest('growth-mastery')).toBeNull()
    // No pace with nothing done in time, no best run that is the run it is on, no projects with none.
    expect(text(byTest('growth-facts'))).toBe('2 done in a rowHere for 0 days')
  })

  it('lists everything there is to earn, with what it has earned marked', async () => {
    await mount(GrowthPane, { growth: growth() })
    const badges = [...document.querySelectorAll('[data-badge]')] as HTMLElement[]
    expect(badges.map(item => item.dataset.badge)).toEqual([
      'streak_10', 'veteran', 'team_player', 'flawless', 'versatile', 'traveler', 'marathon', 'streak_5', 'comeback', 'first_job',
    ])
    expect(badges.filter(item => item.dataset.earned === 'true').map(item => item.dataset.badge)).toEqual(['streak_5', 'comeback', 'first_job'])
    expect(text(badges[0])).toBe('Ten in a row10 done in a rowNot earned yet')
    expect(text(badges[7])).toBe('Five in a row5 done in a row')
  })

  it('says a length of time in the unit that fits it', async () => {
    for (const [seconds, said] of [[45, '45 s'], [89, '89 s'], [90, '2 min'], [5399, '90 min'], [5400, '1.5 h'], [9000, '2.5 h']] as const) {
      await mount(GrowthPane, { growth: growth({ pace_seconds: seconds }) })
      expect(text(byTest('growth-facts'))).toContain(`Usually ${said} to get one done`)
      cleanup?.()
    }
  })

  it('writes a fraction of an hour as the language does', async () => {
    await mount(GrowthPane, { growth: growth({ pace_seconds: 5400 }) }, 'es')
    expect(text(byTest('growth-facts'))).toContain('Suele tardar 1,5 h en terminar uno')
  })

  it('has every word in Chinese as well', async () => {
    await mount(GrowthPane, { growth: growth() }, 'zh-CN')
    expect(text(document.querySelector('[data-stat="reliable"]'))).toContain('靠谱')
    expect(text(byTest('growth-next'))).toBe('再办成 3 件升 6 级')
    expect(text(byTest('growth-mastery'))).toBe('侦察猫 9 件猫小弟 3 件')
    expect(text(document.querySelector('[data-badge="comeback"]'))).toBe('屡败屡战一件没办成的事，重办后办成了')
  })
})

describe('the record and the library', () => {
  const resume = (over: Partial<FamiliarResume> = {}): FamiliarResume => ({
    agent: {
      id: 'a1', name: 'Shop/scout', lanlan_name: 'Lan', created_at: 1, dismissed_at: null, recalled_at: null,
      session_id: 's1', kind: 'line', project: 'Shop', preset: 'scout', title: 'links', duty: '', summary: '', shelved: '',
    },
    sessions: [],
    counts: { all: 13, done: 12, failed: 1, cancelled: 0, blocked: 0, under_way: 0 },
    usage: { requests: 1, input: 1, output: 1, cache_read: 0, cache_write: 0, tokens: 2 },
    projects: [], jobs: [], next: null, more: false,
    events: [{ at: 100, kind: 'level_up', session_id: 's1', detail: { level: 5, was: 4, done: 10 } }],
    growth: growth(),
    ...over,
  })

  it('shows how far the familiar has come above what it did, and when it reached a level', async () => {
    api.getResume.mockResolvedValue(resume())
    await mount(ResumePane, { sessionId: 's1' })
    expect(byTest('growth-pane')).toBeTruthy()
    expect(byTest('familiar-level')!.getAttribute('data-level')).toBe('5')
    expect(text(document.querySelector('[data-event="level_up"]'))).toContain('Reached level 5')
  })

  it('shows the record of a host that tells no growth as before', async () => {
    api.getResume.mockResolvedValue(resume({ growth: undefined, events: [] }))
    await mount(ResumePane, { sessionId: 's1' })
    expect(byTest('resume-counts')).toBeTruthy()
    expect(byTest('growth-pane')).toBeNull()
  })

  it('tells the level of a shelved familiar', async () => {
    const shelved: ShelvedFamiliar = {
      session_id: 's9', agent_id: 'a9', name: 'Shop/old', kind: 'line', project: 'Shop', lanlan_name: 'Lan', preset: 'scout',
      avatar: 'scout', label: '', title: '', duty: '', summary: '', shelved: 'dismissed', since: 100, done: 7,
      level: { level: 4, done: 7, since: 6, next: 10 }, last_active_at: 90,
    }
    api.getLibrary.mockResolvedValue({ familiars: [shelved], total: 1 })
    api.listProjects.mockResolvedValue([])
    await mount(LibraryPane, { project: 'Shop' })
    const row = document.querySelector('[data-shelved="s9"]') as HTMLElement
    expect(row.querySelector('[data-testid="familiar-level"]')!.getAttribute('data-level')).toBe('4')
  })
})
