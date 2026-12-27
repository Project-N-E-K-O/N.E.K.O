import { describe, expect, it } from 'vitest'
import fixture from '../fixtures/sessions.json'
import type { SessionRow } from '../journal/types'
import { kindOf, registerKinds, tagClass } from '../kinds'
import { groupSessions, SHOWN_PRESSING } from './groups'
import { accountStop, poseOf, standingOf, statusOf } from './status'
import { markOf } from '../marks'

const rows = fixture.sessions as unknown as SessionRow[]
const row = (id: string, more: Partial<SessionRow> = {}): SessionRow => ({ ...rows[5]!, id, name: id, last_active_at: 0, ...more })
const ids = (groups: ReturnType<typeof groupSessions>) => groups.map((group) => [group.key, ...group.rows.map((each) => each.id)])

describe('what a line shows', () => {
  it('shows the most pressing of several things', () => {
    const facts = { state: 'waiting_user' as const, last_failed: true, subagents_running: 1, unread: true, unlanded: true }
    expect(statusOf(facts)).toBe('waiting')
    expect(statusOf({ ...facts, state: 'idle' })).toBe('failed')
    expect(statusOf({ ...facts, state: 'working', last_failed: false })).toBe('working')
    expect(statusOf({ ...facts, state: 'idle', last_failed: false })).toBe('helpers')
    expect(statusOf({ ...facts, state: 'idle', last_failed: false, subagents_running: 0 })).toBe('unread')
    expect(statusOf({ ...facts, state: 'asleep', last_failed: false, subagents_running: 0, unread: false })).toBe('asleep')
  })
  it('goes on saying that one is stuck after it was looked at', () => {
    const commission = { ...rows[0]!.commission!, status: 'blocked', stuck_on_runtime: { wanted: 'dsh', reason: 'gone' } }
    expect(statusOf(row('a', { commission }))).toBe('failed')
    // (As the host has them: `ACCOUNT_REFUSALS` in nekopower/host/runtimes.py.)
    expect(['account_needs_login', 'account_or_network', 'account_gone', 'account_quota', 'gone'].map((code) => accountStop(code, null))).toEqual(['login', 'either', 'gone', 'quota', null])
    // Of the model set up with us, whatever is amiss with it (`HOST_MODEL_REFUSALS`).
    expect(['host_model_none', 'host_model_free', 'host_model_chatgpt', 'host_model_interface', 'host_model_gemini', 'host_model_unsupported'].map((code) => accountStop(code, null))).toEqual(Array(6).fill('model'))
    expect(statusOf(row('a', { commission, state: 'waiting_user' }))).toBe('waiting')
  })
  it('says of a sign-in that was taken away since that it is gone, whatever was the matter with it', () => {
    const [key, gone] = [{ id: 'acc_1', name: '公司那个号', key: true }, { id: 'acc_1', name: '', gone: true }]
    expect(accountStop('account_needs_login', key)).toBe('key')
    expect(['account_needs_login', 'account_or_network', 'account_quota', 'account_gone'].map((code) => accountStop(code, gone))).toEqual(Array(4).fill('gone'))
    // Nothing else has to do with it.
    expect([accountStop('host_model_free', gone), accountStop('runtime_not_started', gone), accountStop(null, gone)]).toEqual(['model', null, null])
  })
  it('says above its conversation what did not get done, also once the user has seen it, until something else is in hand', () => {
    const ended = (status: string, more: Partial<SessionRow> = {}) => standingOf(row('a', { commission: { ...rows[0]!.commission!, status }, ...more }))
    expect(['done', 'cancelled', 'failed', 'blocked'].map((status) => ended(status))).toEqual(['idle', 'idle', 'failed', 'stuck'])
    // It did what it was asked, and left what it changed to be decided on: that is no trouble.
    expect(ended('blocked', { tree: 'held' })).toBe('idle')
    // As the host has nearly all of them that are over: nothing has them open.
    expect(['done', 'failed', 'blocked', 'resting'].map((status) => ended(status, { state: 'asleep' }))).toEqual(['asleep', 'failed', 'stuck', 'asleep'])
    expect(ended('failed', { state: 'working' })).toBe('working')
    expect(ended('failed', { subagents_running: 1 })).toBe('helpers')
    const commission = { ...rows[0]!.commission!, status: 'blocked', stuck_on_runtime: { wanted: 'dsh', reason: 'gone' } }
    expect([standingOf(row('a', { commission })), standingOf(row('a', { commission, state: 'waiting_user' }))]).toEqual(['stuck', 'waiting'])
  })
  it('draws one whose changes wait to be merged as such, but not over a question', () => {
    expect(poseOf(row('a', { unlanded: true }))).toBe('unlanded')
    expect(poseOf(row('a', { unlanded: true, state: 'waiting_user' }))).toBe('waiting')
  })
})

describe('the groups', () => {
  it('puts those that wait on top, then the projects by when they last moved, then the rest', () => {
    expect(ids(groupSessions(rows))).toEqual([
      ['waiting', 's-junshi'], ['project:搬家清单', 's-xiaodi', 's-dagong'], ['project:周报', 's-zhencha', 's-xinshi'], ['loose', 's-sanhuo'],
    ])
  })
  it('keeps one that was just answered where it is for a moment', () => {
    const [first] = groupSessions(rows, { held: new Set(['s-xiaodi']) })
    // The one that has waited longest is first.
    expect(first!.rows.map((each) => each.id)).toEqual(['s-junshi', 's-xiaodi'])
  })
  it('has no group for those that wait when nobody does', () => {
    expect(groupSessions([row('a')]).map((group) => group.key)).toEqual(['loose'])
  })
  it('shows five of a group and says how many more there are', () => {
    const many = Array.from({ length: 9 }, (_, at) => row(`r${at}`, { last_active_at: 100 - at }))
    const [group] = groupSessions(many)
    expect(group!.rows.map((each) => each.id)).toEqual(['r0', 'r1', 'r2', 'r3', 'r4'])
    expect(group!.hidden).toBe(4)
    expect(groupSessions(many, { open: new Set(['loose']) })[0]!.rows).toHaveLength(9)
  })
  it('never hides one that is at work, up to twelve, nor the one that is shown', () => {
    const many = Array.from({ length: 20 }, (_, at) => row(`r${String(at).padStart(2, '0')}`, { last_active_at: 100 - at, state: at >= 6 ? 'working' : 'idle' }))
    const [group] = groupSessions(many)
    expect(group!.rows).toHaveLength(SHOWN_PRESSING)
    expect(group!.rows.every((each) => each.state === 'working')).toBe(true)
    // The one that is looked at comes on top of those, wherever it stands.
    expect(groupSessions(many, { current: 'r19' })[0]!.rows.map((each) => each.id).slice(-2)).toEqual(['r17', 'r19'])
    expect(groupSessions(many, { current: 'r19' })[0]!.rows).toHaveLength(SHOWN_PRESSING + 1)
    const quiet = Array.from({ length: 9 }, (_, at) => row(`r${at}`, { last_active_at: 100 - at }))
    expect(groupSessions(quiet, { current: 'r8' })[0]!.rows.map((each) => each.id)).toEqual(['r0', 'r1', 'r2', 'r3', 'r8'])
  })
  it('keeps those that were pinned at the top in the order they were, with whom they sent out, wherever they belong', () => {
    const [first, second] = [row('a', { pinned_at: 20, project: '搬家清单' }), row('b', { pinned_at: 10, last_active_at: 50 })]
    const sent = row('c', { parent_id: 'a', project: '搬家清单', state: 'working', lasts: false })
    const away = row('d', { pinned_at: 30, archived: true, state: 'asleep' })
    const rest = [row('e'), row('f', { archived: true })]
    expect(ids(groupSessions([first, second, sent, away, ...rest]))).toEqual([['pinned', 'b', 'a', 'c', 'd'], ['loose', 'e']])
    // One that waits for the user is where all such are, and folded they are there still.
    expect(ids(groupSessions([{ ...first, state: 'waiting_user' }, second, ...rest]))).toEqual([['waiting', 'a'], ['pinned', 'b'], ['loose', 'e']])
    expect(groupSessions([second], { folded: new Set(['pinned']) })[0]).toMatchObject({ rows: [], total: 1 })
    // One that lasts goes by its own pin, though another made it; and whom it sent out goes with it.
    const [made, its] = [row('m', { parent_id: 'a', project: '搬家清单' }), row('n', { parent_id: 'm', project: '搬家清单', lasts: false })]
    expect(ids(groupSessions([first, second, made, its]))).toEqual([['pinned', 'b', 'a'], ['project:搬家清单', 'm', 'n']])
    expect(ids(groupSessions([first, second, { ...made, pinned_at: 5 }, its]))).toEqual([['pinned', 'm', 'n', 'b', 'a']])
  })
  it('finds by name or project, whatever is folded', () => {
    expect(ids(groupSessions(rows, { find: '周报', folded: new Set(['project:周报']) }))).toEqual([['project:周报', 's-zhencha', 's-xinshi']])
  })
})

describe('kinds', () => {
  it('goes by the registry: the house wears no tag, a long name is shortened', () => {
    expect(kindOf('builtin').tag).toBeNull()
    expect(kindOf('dsh')).toMatchObject({ full: 'DeepSeek Harness', short: 'DSH', tag: 'DS' })
    expect(tagClass('dsh')).toEqual(['nk-ktag--1'])
  })
  it('gives the sixth kind the first color again, hollow', () => {
    registerKinds(['two', 'three', 'four', 'five', 'six'].map((name, at) => ({ name, full: name, short: name, tag: `K${at}` })))
    expect(tagClass('five')).toEqual(['nk-ktag--5'])
    expect(tagClass('six')).toEqual(['nk-ktag--1', 'nk-ktag--hollow'])
  })
  it('has the marks of their makers for the kinds there are, and none of its own for the house or one it does not know', () => {
    for (const kind of ['dsh', 'codex', 'claude-code', 'opencode', 'kimi-code', 'qwen-code', 'codebuddy', 'qoder', 'zcode', 'antigravity']) {
      expect(markOf(kind)).toMatch(new RegExp(`/${kind}[^/]*\\.(svg|png)`))
    }
    expect(['builtin', 'gemini-cli'].map(markOf)).toEqual(['', ''])
    expect(markOf('qoder-cn')).toBe(markOf('qoder'))
  })
  it('marks one it does not know by its first letters', () => {
    expect(kindOf('zcode')).toMatchObject({ full: 'Zcode', short: 'Zcode', tag: 'ZC' })
    expect(kindOf('gemini-cli')).toMatchObject({ full: 'Gemini CLI', tag: 'GE' })
  })
})
