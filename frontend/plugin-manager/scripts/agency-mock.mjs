#!/usr/bin/env node
/**
 * A stand-in for the host, for building and testing the agency (`src/agency/`) without one. Never
 * part of the build: nothing under `src/` imports it.
 *
 * It answers the routes of docs/design/nekopower-agency/03-session-journal-and-stream.md out of the
 * fixtures in `src/agency/fixtures/`, and serves the built application beside them:
 *
 *   node scripts/agency-mock.mjs [--port 4191] [--scene working]     then open http://127.0.0.1:4191/ui/agency
 *   VITE_BACKEND_URL=http://127.0.0.1:4191 npm run dev                the same as the backend of the dev server
 *
 * Scenes: home, working, asking, idle, stuck, long, empty, board (a familiar of the house in the middle of a longer thing),
 * crowded (the same with more to it than there is room for). While it runs, another is chosen with
 * `POST /__mock/scene {"name": "asking"}`: load the page anew after that. A scene is another past, and not what came
 * of the last one; a page that knows newer rows keeps those. Anything can be pushed with
 * `POST /__mock/push {"event": "item", "data": {…}}`. What is sent to a familiar that has nothing
 * in hand is acted out: it thinks, does a few things, asks, writes, and is done.
 */
import { createReadStream, existsSync, readFileSync, statSync } from 'node:fs'
import { createServer } from 'node:http'
import { dirname, extname, join, normalize, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { contextOf, crowded, dailyAllowance, meterOf, requestsOf, usageOf } from './agency-mock-board.mjs'
import { addKinds, answerKinds, kindsOf } from './agency-mock-kinds.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const DIST = resolve(HERE, '../dist')
const FIXTURES = resolve(HERE, '../src/agency/fixtures')
/** The moment the fixtures are counted from (their "now"). */
const FIXTURES_NOW = 1_766_300_000

/** One page that has nothing on it. */
const PDF = '%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj 3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF'
const read = (name) => JSON.parse(readFileSync(join(FIXTURES, `${name}.json`), 'utf8'))
const clone = (value) => JSON.parse(JSON.stringify(value))
const TIMES = new Set(['at', 'ended_at', 'started_at', 'last_active_at', 'created_at', 'updated_at', 'asked_at'])
/** The same with every moment moved, so that "now" in it is now. */
function moved(value, by) {
  if (Array.isArray(value)) return value.map((each) => moved(each, by))
  if (!value || typeof value !== 'object') return value
  return Object.fromEntries(Object.entries(value).map(([key, each]) => [key, TIMES.has(key) && typeof each === 'number' ? each + by : moved(each, by)]))
}
const RM_ASK = read('stream').find((each) => each.event === 'ask' && each.data.state === 'open').data.ask

/** Ports from 1024 up that a browser opens no page on (https://fetch.spec.whatwg.org/#port-blocking). */
const REFUSED = new Set([1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080])

export function createMock({ scene = 'working', pace = 260 } = {}) {
  const state = { scene, sessions: [], archived: [], journals: new Map(), cursor: 1000, listeners: new Set(), calls: [], log: [], written: new Map(), timers: new Set(), waiting: new Map(), pace: 0.8, left: { trees: [], pullRequest: null }, files: new Map(), folders: [], pdf: PDF, searches: [], requests: new Map(), unstoppable: false }
  const nowSeconds = () => Date.now() / 1000

  function set(name) {
    for (const timer of state.timers) clearTimeout(timer)
    state.timers.clear()
    state.waiting.clear()
    state.log = []
    state.written.clear()
    state.scene = name
    const by = nowSeconds() - FIXTURES_NOW
    state.sessions = moved(read('sessions').sessions, by)
    state.kinds = kindsOf(read, by)
    state.archived = moved(read('sessions-archived').sessions, by)
    const file = { asking: 'journal-dsh-asking', idle: 'journal-dsh-idle', stuck: 'journal-dsh-stuck', board: 'journal-board', crowded: 'journal-board' }[name] ?? 'journal-dsh'
    state.journals = new Map([
      ['s-xiaodi', moved(read(file).entries, by)],
      ['s-zhencha', moved(read('journal-builtin').entries, by)],
    ])
    const others = moved(read('outside'), by)
    state.outside = others.list
    addKinds(state.kinds, others.list.abilities)
    state.journals.set('o-1', others.journal)
    const mine = state.sessions.find((row) => row.id === 's-xiaodi')
    if (name === 'home') state.sessions = state.sessions.filter((row) => row.id !== 's-nobody')
    if (name === 'asking' || name === 'home') {
      Object.assign(mine, { state: 'waiting_user', ask: clone(RM_ASK), asks_behind: name === 'asking' ? 1 : 0, doing: '', last_active_at: nowSeconds() - 20 })
      mine.commission.status = 'waiting_user'
    }
    if (name === 'idle') {
      Object.assign(mine, { state: 'idle', subagents_running: 0, doing: '厨房的 8 箱已经加进总表', last_active_at: nowSeconds() - 316 })
      mine.commission.status = 'done'
    }
    if (name === 'stuck') {
      Object.assign(mine, { state: 'idle', last_failed: true, subagents_running: 0, doing: '' })
      mine.commission = { id: 'c-7', title: '把总表按重量排一下', status: 'blocked', started_at: null, stuck_on_runtime: { wanted: 'dsh', code: 'runtime_not_installed', reason: 'dsh is not installed' } }
    }
    if (name === 'empty') state.sessions = []
    if (['board', 'crowded'].includes(name)) Object.assign(mine, { runtime: 'builtin', model: 'free-agent', doing: '在核对厨房那几箱' })
    state.left = name === 'crowded' ? crowded(state.sessions, state.journals.get('s-xiaodi')) : { trees: [], pullRequest: null }
    if (name === 'long') state.journals.set('s-xiaodi', longJournal(nowSeconds()))
    for (const { commission } of state.sessions) if (commission) commission.run ??= 1
    // A session is as far as the latest of its entries; what is new in it was not read.
    for (const row of state.sessions) {
      if (!state.journals.has(row.id)) continue
      row.cursor = revOf(row.id)
      row.rev = row.cursor
      row.read_cursor = row.unread || row.last_failed ? Math.min(row.read_cursor, row.cursor - 1) : row.cursor
    }
    state.cursor = 1000 + Math.max(0, ...[...state.journals.keys()].map(revOf))
  }

  // -- pushing ----------------------------------------------------------------------------------
  /** What is on record has a number, and is sent again to whoever comes back; what is only passing (`delta`, `gap`) has none. */
  function push(event, data) {
    const kept = !['delta', 'gap'].includes(event)
    const row = { id: kept ? ++state.cursor : null, event, data: clone(data) }
    // Each entry says how new it is, each piece of a text where it belongs.
    if (event === 'item') {
      row.data.entry.rev ??= row.id
      state.written.set(row.data.entry.id, (row.data.entry.type === 'tool' ? row.data.entry.result : row.data.entry.text ?? '').length)
    }
    if (event === 'delta') {
      row.data.offset ??= state.written.get(data.entry) ?? 0
      state.written.set(data.entry, row.data.offset + data.text.length)
    }
    if (kept) state.log.push(row)
    for (const listener of state.listeners) send(listener, row)
  }
  function send(listener, { id, event, data }) {
    if (['item', 'delta', 'usage', 'removed'].includes(event) && !listener.sessions.includes(data.session)) return
    listener.response.write(`${id === null ? '' : `id: ${id}\n`}event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
  }
  const rowOf = (id) => state.sessions.find((row) => row.id === id)
  const revOf = (id) => Math.max(0, ...(state.journals.get(id) ?? []).map((each) => each.rev))
  function change(id, changes) {
    const row = rowOf(id)
    if (!row) return
    const was = row.commission
    Object.assign(row, changes, { last_active_at: nowSeconds(), cursor: Math.max(row.cursor, revOf(id)), rev: ++state.cursor })
    if (row.commission && (row.commission.id !== was?.id || row.commission.status !== was.status)) row.commission = { ...row.commission, status_rev: row.rev }
    push('sessions', { sessions: [row] })
  }
  function put(session, entry) {
    const list = state.journals.get(session) ?? []
    state.journals.set(session, list)
    const at = list.findIndex((each) => each.id === entry.id)
    // Written down it has the next row; changed, it stands where it stood, and is as new as the row that changed it.
    state.cursor += 1
    const now = { ...entry, cursor: at >= 0 ? list[at].cursor : state.cursor, rev: state.cursor }
    if (at >= 0) list[at] = now
    else list.push(now)
    push('item', { session, entry: now })
    return now
  }
  const entry = (type, turn, commission, more) => ({ type, id: `${commission}:${++state.cursor}`, cursor: state.cursor, at: nowSeconds(), turn, commission, ...more })

  /** One thing done from beginning to end, a step every `pace` milliseconds. */
  function actOut(session, text, number) {
    const commission = `c-${++state.cursor}`
    const turnId = `${commission}/1`
    const turn = put(session, { type: 'turn', id: turnId, cursor: ++state.cursor, at: nowSeconds(), turn: turnId, commission, ended_at: null, end: null, usage: { requests: 0, tokens: 0 } })
    put(session, entry('brief', turnId, commission, { from: 'user', human: true, text, ...(number && { request: number }) }))
    change(session, { state: 'working', unread: false, last_failed: false, doing: '在想怎么办', commission: { id: commission, title: text.slice(0, 40), status: 'working', run: state.cursor, started_at: nowSeconds(), stuck_on_runtime: null } })
    const thought = entry('thinking', turnId, commission, { text: '', full: null, ended_at: null })
    const looked = entry('tool', turnId, commission, { call_id: 'a', tool: 'read', tool_kind: 'read', state: 'running', ended_at: null, subject: 'notes/todo.md', args: '{"path": "notes/todo.md"}', args_full: null, result: '', result_full: null })
    const ran = entry('tool', turnId, commission, { call_id: 'b', tool: 'bash', tool_kind: 'shell', state: 'running', ended_at: null, subject: 'python tidy.py', args: 'python tidy.py', args_full: null, result: '', result_full: null })
    const said = entry('reply', turnId, commission, { text: '' })
    const words = ['办好了：', '清单按重量排过一遍，', '最重的三箱在最前面。', '\n\n- 书，9 箱\n- 锅和碗，4 箱\n- 米和面，1 箱']
    const over = (end, doing = '') => {
      put(session, { ...turn, ended_at: nowSeconds(), end })
      change(session, { state: 'idle', unread: end === 'done', ask: null, doing, commission: { ...rowOf(session).commission, status: end === 'done' ? 'done' : 'cancelled' } })
      state.waiting.delete(commission)
    }
    const steps = [
      () => push('delta', { session, entry: thought.id, type: 'thinking', turn: turnId, commission, text: '先看看清单，' }),
      () => push('delta', { session, entry: thought.id, type: 'thinking', turn: turnId, commission, text: '再决定怎么排。' }),
      () => put(session, { ...thought, text: '先看看清单，再决定怎么排。', ended_at: nowSeconds() }),
      () => { put(session, looked); change(session, { doing: '在看 notes/todo.md' }) },
      () => put(session, { ...looked, state: 'ok', ended_at: nowSeconds(), result: '- 书\n- 锅和碗\n', count: 2 }),
      () => {
        const ask = { id: `q-${commission}`, kind: 'permission', category: 'run_command', options: ['once', 'session', 'always', 'deny'], detail: { command: 'python tidy.py --write', cwd: 'D:\\搬家', reason: '要把排好的顺序写回清单' } }
        put(session, entry('ask', turnId, commission, { question_id: ask.id, kind: 'permission', tool_kind: 'shell', summary: 'python tidy.py --write', state: 'open' }))
        change(session, { state: 'waiting_user', ask, commission: { ...rowOf(session).commission, status: 'waiting_user' } })
        push('ask', { session, commission, question_id: ask.id, state: 'open', ask })
        return 'wait'
      },
      () => { put(session, ran); change(session, { doing: '在跑 python tidy.py' }) },
      () => push('delta', { session, entry: ran.id, type: 'tool', turn: turnId, commission, text: '排好了 14 箱\n' }),
      () => put(session, { ...ran, state: 'ok', ended_at: nowSeconds() + 1.2, result: '排好了 14 箱\n', exit_code: 0, files: [{ path: 'notes/todo.md', status: 'modified', added: 3, deleted: 1, patch: '--- a/notes/todo.md\n+++ b/notes/todo.md\n@@ -1,2 +1,4 @@\n-- 书\n+- 书，9 箱\n+- 锅和碗，4 箱\n+- 米和面，1 箱\n - 锅和碗\n' }] }),
      ...words.map((text_) => () => push('delta', { session, entry: said.id, type: 'reply', turn: turnId, commission, text: text_ })),
      () => put(session, { ...said, text: words.join('') }),
      () => over('done', '办好了：清单按重量排过一遍'),
    ]
    /** Not allowed to run it, it leaves the list as it is. */
    const refused = [
      () => put(session, { ...said, text: '好，那就不写回清单，原来的顺序没动。' }),
      () => over('done', '清单没动'),
    ]
    let timer = null
    const cancel = () => { clearTimeout(timer); state.timers.delete(timer) }
    const go = (at, way = steps) => {
      if (at >= way.length) return
      timer = setTimeout(() => {
        state.timers.delete(timer)
        if (way[at]() === 'wait') state.waiting.set(commission, { session, turnId, over, cancel, next: (choice) => (choice === 'deny' ? go(0, refused) : go(at + 1)) })
        else go(at + 1, way)
      }, pace)
      state.timers.add(timer)
    }
    state.waiting.set(commission, { session, turnId, over, cancel, next: () => {} })
    go(0)
    return commission
  }

  // -- answering --------------------------------------------------------------------------------
  const holding = (commission) => state.sessions.find((row) => row.commission?.id === commission)
  function outlineOf(entries) {
    const turns = []
    for (const head of entries.filter((each) => each.type === 'turn')) {
      const mine = entries.filter((each) => each.turn === head.id)
      const brief = mine.find((each) => each.type === 'brief')
      const steps = mine.filter((each) => ['tool', 'thinking', 'plan', 'ask'].includes(each.type))
      const kinds = {}
      const subjects = new Set()
      for (const step of steps) {
        const kind = step.type === 'tool' ? step.tool_kind : step.type === 'plan' ? 'todo' : step.type
        if (['edit', 'write'].includes(kind) && ['failed', 'denied'].includes(step.state)) continue
        if (['read', 'edit', 'write'].includes(kind)) {
          if (subjects.has(`${kind}:${step.subject}`)) continue
          subjects.add(`${kind}:${step.subject}`)
        }
        kinds[kind] = (kinds[kind] ?? 0) + (kind === 'agent' ? Math.max(1, step.children?.length ?? 0) : 1)
      }
      turns.push({
        turn: head.id, commission: head.commission, first: head.cursor, last: Math.max(...mine.map((each) => each.cursor)), rev: Math.max(...mine.map((each) => each.rev)), at: head.at, ended_at: head.ended_at, end: head.end,
        from: brief?.from ?? 'host', human: brief?.human ?? false, brief: (brief?.text ?? '').slice(0, 200), steps: steps.length, kinds,
        failed: steps.filter((each) => each.state === 'failed').length, has_reply: mine.some((each) => each.type === 'reply'),
        files_changed: new Set(mine.flatMap((each) => (each.files ?? []).map((file) => file.path))).size,
      })
    }
    return { turns, between: entries.filter((each) => each.turn === null), cursor: state.cursor }
  }
  async function bodyOf(request) {
    let text = ''
    for await (const piece of request) text += piece
    try {
      return JSON.parse(text || '{}')
    } catch {
      return {}
    }
  }

  async function answer(request, response, url) {
    const path = decodeURIComponent(url.pathname)
    let body = {}
    const json = (value, status = 200) => {
      if (status === 200 && body?.request) state.requests.set(body.request, { ...value, state: 'taken' })
      response.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' })
      response.end(JSON.stringify(value))
    }
    const refuse = (code, status = 409) => json({ detail: { code } }, status)
    if (request.method !== 'GET') body = await bodyOf(request)
    const settling = /^\/console\/requests\/([^/]+)\/settle$/.exec(path)
    if (settling) state.calls.push({ method: request.method, path, body })
    if (settling) {
      // Not here yet, it is not taken any more.
      if (!state.requests.has(settling[1])) state.requests.set(settling[1], { state: 'not_taken' })
      return json({ success: true, ...state.requests.get(settling[1]) })
    }
    if (request.method !== 'GET') state.calls.push({ method: request.method, path, body })
    if (state.requests.get(body.request)?.state === 'not_taken') return refuse('not_taken')
    // Come again, it is not done again.
    if (state.requests.has(body.request)) return json(state.requests.get(body.request))

    if (path === '/__mock/scene') { set(body.name); return json({ scene: state.scene }) }
    if (path === '/__mock/push') { push(body.event, body.data); return json({ sent: state.listeners.size }) }
    if (path === '/__mock/calls') return json(state.calls)
    if (path === '/__mock/drop') { for (const each of state.listeners) each.response.destroy(); return json({}) }

    if (path === '/console/stream') {
      response.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store', connection: 'keep-alive' })
      response.write('retry: 300\n\n')
      const listener = { response, sessions: url.searchParams.getAll('session'), visible: url.searchParams.get('visible') === 'true' }
      // Come back after a break: the browser says in a header where it was, a connection made anew in its address. The header counts.
      const after = request.headers['last-event-id'] ?? url.searchParams.get('after')
      if (after) for (const row of state.log) if (row.id > Number(after)) send(listener, row)
      state.listeners.add(listener)
      const beat = setInterval(() => response.write(': still here\n\n'), 15_000)
      request.on('close', () => { clearInterval(beat); state.listeners.delete(listener) })
      return undefined
    }
    const ofKinds = answerKinds(state.kinds, request.method, path, body)
    if (ofKinds) return json(...ofKinds)
    // `state.pace`: how fast the day's allowance goes beside an even pace; null: it is gone, undefined: there is none.
    const daily = state.pace === undefined ? null : dailyAllowance(nowSeconds(), { pace: state.scene === 'empty' ? 0 : state.pace })
    if (path === '/console/usage') return json(usageOf(Number(url.searchParams.get('days') ?? 7), nowSeconds(), { daily, empty: state.scene === 'empty' }))
    if (path === '/console/usage/requests') return json(state.scene === 'empty' ? { requests: [], next: null } : requestsOf(url.searchParams, nowSeconds()))
    if (path === '/console/sessions') return json({ success: true, sessions: url.searchParams.get('archived') === 'true' ? state.archived : state.sessions, next: null, cursor: state.cursor })
    if (path === '/console/journal/search') {
      const words = (url.searchParams.get('q') ?? '').toLowerCase().split(/\s+/).filter(Boolean)
      const only = url.searchParams.get('session')
      const offset = Number(url.searchParams.get('offset') ?? 0)
      state.searches.push(url.searchParams.get('q'))
      const pieces = (text) => {
        const plain = text.toLowerCase()
        const first = Math.min(...words.map((word) => plain.indexOf(word)))
        const from = Math.max(0, first - 14)
        const part = text.slice(from, from + 120)
        const cut = part.split(new RegExp(`(${words.map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'gi')).filter(Boolean)
        return [...(from ? ['…'] : []), ...cut].map((piece) => ({ text: piece, found: words.includes(piece.toLowerCase()) }))
      }
      const found = [...state.journals].flatMap(([id, list]) => {
        const row = rowOf(id) ?? state.archived.find((each) => each.id === id)
        const theirs = row ? null : state.outside.sessions.find((each) => each.id === id) ?? null
        if ((!row && !theirs) || (only && only !== id)) return []
        const places = list.filter((each) => (each.type === 'brief' || each.type === 'reply') && !each.gone && words.every((word) => each.text.toLowerCase().includes(word)))
          .map((each) => ({ commission: each.commission, entry: each.id, turn: each.turn, cursor: each.cursor, at: each.at, what: each.type, from: each.from ?? '', pieces: pieces(each.text.replace(/`|\*\*/g, '').replace(/\s+/g, ' ')) })).reverse()
        const who = row && { id, name: row.name, preset: row.preset, avatar: row.avatar, runtime: row.runtime, project: row.project, archived: row.archived, outside: Boolean(row.outside) }
        return places.length ? [{ session: id, total: places.length, places: only ? places.slice(offset, offset + 100) : places.slice(0, 3), who, theirs }] : []
      }).sort((a, b) => b.places[0].at - a.places[0].at)
      return json({ success: true, found, next: null, whole: true })
    }
    if (path === '/console/outside') {
      const days = Number(url.searchParams.get('days') ?? 30)
      const wants = (name) => url.searchParams.get(name) === 'true'
      const find = (url.searchParams.get('find') ?? '').toLowerCase()
      const account = url.searchParams.get('account') ?? ''
      const sessions = state.outside.sessions.filter((row) => !row.continued && row.hidden === wants('hidden') && (wants('archived') || !row.archived)
        && (!days || row.updated_at > nowSeconds() - days * 86_400) && (!account || row.accounts.includes(account)) && (!find || `${row.title} ${row.workdir}`.toLowerCase().includes(find)))
      const kinds = {}
      for (const row of sessions) kinds[row.runtime] = (kinds[row.runtime] ?? 0) + 1
      const without = url.searchParams.getAll('without')
      const told = sessions.filter((row) => !without.includes(row.runtime))
      return json({ success: true, ...state.outside, sessions: told, total: told.length, kinds })
    }
    if (path === '/console/outside/refresh') return json({ success: true })
    if (path === '/console/outside/share') {
      const { runtime, on } = body
      state.outside.abilities.find((each) => each.runtime === runtime).shared = on
      return json({ success: true, kept: on ? [`D:\\neko\\accounts\\${runtime}\\work\\projects.before-sharing`] : [], differing: [], skipped: [], elsewhere: [] })
    }
    const theirs = /^\/console\/outside\/([^/]+)(\/open)?$/.exec(path)
    if (theirs) {
      const row = state.outside.sessions.find((each) => each.id === theirs[1])
      if (!row) return refuse('no_session', 404)
      if (request.method === 'DELETE') {
        state.outside.sessions = state.outside.sessions.filter((each) => each !== row)
        return json({ success: true })
      }
      if (request.method === 'PATCH') Object.assign(row, body)
      return json({ success: true, session: row, there: request.method === 'PATCH' && !('hidden' in body) })
    }
    const session = /^\/console\/sessions\/([^/]+)\/(.+)$/.exec(path)
    if (session) {
      const [, id, what] = session
      const entries = state.journals.get(id) ?? []
      if (what === 'journal/outline') return json(outlineOf(entries))
      if (what === 'journal/content') {
        const offset = Number(url.searchParams.get('offset') ?? 0)
        const whole = Array.from({ length: 400 }, (_, line) => `${String(line + 1).padStart(4)}  第 ${line + 1} 行`).join('\n')
        const text = whole.slice(offset, offset + 2000)
        return json({ text, next: offset + 2000 < whole.length ? offset + 2000 : null, size: whole.length })
      }
      if (what === 'journal') {
        const limit = Number(url.searchParams.get('limit') ?? 80)
        if (url.searchParams.has('since')) {
          // By their changes, the oldest first. What one row changed is not torn apart.
          const changed = entries.filter((each) => each.rev > Number(url.searchParams.get('since'))).sort((a, b) => a.rev - b.rev)
          const last = changed[limit - 1]?.rev ?? Infinity
          const page = changed.filter((each) => each.rev <= last)
          return json({ entries: page, next: changed.length > page.length ? last : null })
        }
        const before = Number(url.searchParams.get('before') ?? Infinity)
        const older = entries.filter((each) => each.cursor < before).sort((a, b) => a.cursor - b.cursor)
        const page = older.slice(-limit)
        return json({ entries: page, before: older.length > page.length ? page[0].cursor : null })
      }
      if (what === 'meter' || what === 'meter/context') {
        const row = rowOf(id)
        if (!row) return refuse('no_session', 404)
        return json(what === 'meter' ? meterOf(row, state.sessions, nowSeconds(), { daily: row.runtime === 'builtin' ? daily : null, accounts: state.kinds.accounts }) : contextOf(row))
      }
      if (what === 'pin') {
        if (!rowOf(id)) return refuse('no_familiar', 404)
        if (Boolean(rowOf(id).pinned_at) !== body.pinned) change(id, { pinned_at: body.pinned ? nowSeconds() : null })
        return json({ success: true, session: rowOf(id) })
      }
      if (what === 'read') {
        const row = rowOf(id)
        if (row) { Object.assign(row, { read_cursor: body.cursor, unread: false, last_failed: false }); push('sessions', { sessions: [row] }) }
        return json({ success: true })
      }
      if (what === 'commissions') {
        if (['working', 'waiting_user'].includes(rowOf(id)?.state)) return refuse('session_busy')
        const other = state.outside.sessions.find((each) => each.id === id)
        if (other && !rowOf(id)) {
          // Said something to, it is one of the house's own from here on.
          state.sessions.push({ ...clone(state.sessions[0] ?? moved(read('sessions').sessions[5], nowSeconds() - FIXTURES_NOW)), id, name: other.title, runtime: other.runtime, preset: 'general', avatar: 'general', title: other.title, leader: false, project: other.project || null, parent_id: null, workdir: other.workdir, ask: null, asks_behind: 0, unread: false, subagents_running: 0, cursor: revOf(id), read_cursor: revOf(id) })
          other.continued = true
        }
        const made = actOut(id, body.text, body.request)
        return json({ commission_id: made, run: holding(made)?.commission.run ?? null })
      }
    }
    // Something that was handed over, by itself: what is to be seen of a file is told first (`state.files`).
    const handed = /^\/console\/commissions\/[^/]+\/artifacts\/([^/]+)\/(view|content|open-folder)$/.exec(path)
    const file = handed ? state.files.get(handed[1]) : null
    if (handed?.[2] === 'open-folder') { state.folders.push(handed[1]); return json({ success: true }) }
    if (handed?.[2] === 'view') return file ? json({ success: true, ...file }) : json({ detail: { code: 'no_artifact' } }, 404)
    if (file?.kind === 'pdf') {
      response.writeHead(200, { 'content-type': 'application/pdf', 'x-content-type-options': 'nosniff', 'content-security-policy': "default-src 'none'; sandbox" })
      response.end(state.pdf)
      return undefined
    }
    const commission = /^\/console\/commissions\/([^/]+)\/(.+)$/.exec(path)
    if (commission && request.method === 'POST') {
      const [, id, what] = commission
      const row = holding(id)
      if (!row) return refuse('not_found', 404)
      const acting = state.waiting.get(id)
      const turn = acting?.turnId ?? state.journals.get(row.id)?.filter((each) => each.type === 'turn').pop()?.id
      // Over, it stays what it is: there was nothing to stop.
      const over = row.commission.status === 'done'
      const stop = () => {
        if (acting) { acting.cancel(); acting.over('stopped') } else {
          const head = state.journals.get(row.id)?.filter((each) => each.type === 'turn').pop()
          if (head) put(row.id, { ...head, ended_at: nowSeconds(), end: 'stopped' })
          change(row.id, { state: 'idle', ask: null, commission: { ...row.commission, status: 'cancelled' } })
        }
      }
      if (what === 'tell' || what === 'redirect') {
        // Not what the user saw when they said it: it is not taken for an answer.
        if ('question_id' in body && body.question_id !== (row.ask?.id ?? null)) return refuse('not_taken')
        put(row.id, entry('brief', turn, id, { from: 'user', human: true, text: body.text, ...(body.request && { request: body.request }) }))
        return json({ success: true })
      }
      if (what === 'ask_ephemeral') { setTimeout(() => json({ success: true, answer: '还剩 **12 箱**没核对，大概要五分钟。' }), pace); return undefined }
      if (what === 'answer') {
        const list = state.journals.get(row.id) ?? []
        const open = list.filter((each) => each.type === 'ask' && each.state === 'open').pop()
        const question = row.ask?.id
        if (!question || (body.question_id && body.question_id !== question)) return refuse('not_taken')
        if (open) put(row.id, { ...open, state: 'answered', choice: body.choice, answer: body.text ?? Object.values(body.selected ?? {}).flat().join('，') })
        push('ask', { session: row.id, commission: id, question_id: question, state: 'answered', choice: body.choice })
        change(row.id, { state: 'working', ask: null, asks_behind: 0, doing: '接着办', commission: { ...row.commission, status: 'working' } })
        if (body.then_stop && !state.unstoppable) stop()
        else acting?.next(body.choice)
        return json({ success: true, note_taken: body.note ? true : null, ...(body.then_stop && { stopped: !state.unstoppable }) })
      }
      if (what === 'stop') {
        // Another run of it than the page means is not stopped.
        if (body.run !== undefined && body.run !== row.commission.run) return refuse('not_taken')
        if (over) return json({ status: 'done', stopped: false })
        stop()
        return json({ status: 'cancelled', stopped: true })
      }
      if (what === 'take-back') {
        // One sentence of those that wait or are not heard yet, or all of what never began: nothing of it is left.
        const list = state.journals.get(row.id) ?? []
        const word = body.entry ? list.find((each) => each.id === body.entry && each.unheard) : null
        if (body.entry && !word) return refuse('begun')
        if (!word && body.run !== undefined && body.run !== row.commission.run) return refuse('not_taken')
        if (!word && over) return json({ status: 'done', stopped: false })
        if (word?.turn) {
          // In the midst of a turn: a page that has it is told that it is gone.
          const { unheard, ...gone } = word
          put(row.id, { ...gone, gone: true, text: '' })
          return json({ success: true })
        }
        const began = list.some((each) => each.type === 'turn' && each.commission === id)
        if (word || !began) {
          state.journals.set(row.id, list.filter((each) => (word ? each !== word : each.commission !== id)))
          state.cursor += 1
          push('removed', { session: row.id })
          if (word) return json({ success: true })
        }
        if (began) stop()
        else change(row.id, { state: 'idle', ask: null, commission: { ...row.commission, status: 'cancelled' } })
        return json({ status: 'cancelled', stopped: true })
      }
      if (what === 'use-builtin') {
        const text = state.journals.get(row.id)?.filter((each) => each.type === 'brief').pop()?.text ?? ''
        row.runtime = 'builtin'
        actOut(row.id, text)
        return json({ success: true })
      }
    }
    const asked = /^\/console\/commissions\/([^/]+)$/.exec(path)
    if (asked && request.method === 'GET') {
      const row = holding(asked[1])
      const unheard = (state.journals.get(row?.id) ?? []).filter((each) => each.unheard && each.commission === asked[1]).map((each) => Number(each.id.split(':').pop()))
      return row ? json({ success: true, ...row.commission, session_id: row.id, unheard }) : refuse('no_commission', 404)
    }
    if (commission && commission[2] === 'events') {
      if (!holding(commission[1])) return refuse('no_commission', 404)
      const from = Number(url.searchParams.get('after') ?? 0)
      const rows = [...state.journals.values()].flat().filter((each) => each.type === 'brief' && !each.gone && each.id.startsWith(`${commission[1]}:`)).map((each) => Number(each.id.split(':').pop()))
      return json({ items: rows.filter((seq) => seq > from).sort((a, b) => a - b).slice(0, Number(url.searchParams.get('limit') ?? 200)).map((seq) => ({ seq, kind: 'told', ts: 0, payload: {} })), next_after: null, has_more: false })
    }
    if (commission && commission[2] === 'plan') return json({ available: false, content: '' })
    if (commission && commission[2] === 'diff') return json({ available: false, reason: 'no_worktree_baseline', files: [] })
    if (commission && commission[2] === 'artifacts') {
      const told = state.journals.get(holding(commission[1])?.id) ?? []
      const items = told.filter((each) => each.type === 'report' && each.commission === commission[1]).flatMap((each) => each.artifacts)
      return json({ items: items.map((item) => ({ artifact_id: item.id, name: item.name, mime: item.mime, size_bytes: item.bytes, caption: '', exists: true, preview_url: null })) })
    }
    if (path.includes('/artifacts/')) {
      response.writeHead(200, { 'content-type': 'image/webp', 'cache-control': 'no-store' })
      createReadStream(resolve(HERE, '../src/assets/agency/yui-chibi.webp')).pipe(response)
      return undefined
    }
    if (path === '/console/worktrees') return json({ worktrees: state.left.trees })
    if (path.endsWith('/pull-request')) return json({ pull_request: path.includes('s-xiaodi') ? state.left.pullRequest : null })
    if (path === '/console/templates') return json({ templates: [] })
    if (path === '/console/familiars' && request.method === 'POST') {
      const id = `s-new-${state.sessions.length}`
      state.sessions.push({ ...clone(state.sessions[0] ?? moved(read('sessions').sessions[5], nowSeconds() - FIXTURES_NOW)), id, name: body.name, runtime: body.runtime || state.kinds.default, state: 'idle', project: body.name, commission: null, ask: null, doing: '', last_active_at: nowSeconds() })
      return json({ project: { name: body.name }, session_id: id })
    }
    if (path === '/plugin/status') return json({ plugins: {} })
    if (path === '/plugins') return json({ plugins: [], message: '' })
    if (path === '/security/csrf-token') return json({ token: 'mock' })
    if (path === '/health') return json({ status: 'ok' })
    return json({ success: true })
  }

  const KINDS = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.webp': 'image/webp', '.png': 'image/png', '.svg': 'image/svg+xml', '.ico': 'image/x-icon', '.json': 'application/json' }
  const server = createServer((request, response) => {
    const url = new URL(request.url ?? '/', 'http://mock')
    if (url.pathname.startsWith('/ui')) {
      const wanted = normalize(join(DIST, url.pathname.slice('/ui'.length)))
      const file = wanted.startsWith(DIST) && existsSync(wanted) && statSync(wanted).isFile() ? wanted : join(DIST, 'index.html')
      response.writeHead(200, { 'content-type': KINDS[extname(file)] ?? 'application/octet-stream', 'cache-control': 'no-store' })
      createReadStream(file).pipe(response)
      return
    }
    void answer(request, response, url).catch((error) => {
      if (!response.headersSent) response.writeHead(500)
      response.end(String(error))
    })
  })
  set(scene)
  return {
    state, server, set, push,
    async listen(port) {
      for (;;) {
        await new Promise((done) => { server.listen(port, '127.0.0.1', done) })
        const got = server.address().port
        // Of the ports there are to pick from, browsers refuse a few.
        if (port || !REFUSED.has(got)) return got
        await new Promise((done) => { server.close(done) })
      }
    },
    close: () => new Promise((done) => {
      for (const timer of state.timers) clearTimeout(timer)
      for (const each of state.listeners) each.response.destroy()
      server.close(() => done())
      server.closeAllConnections?.()
    }),
  }
}

/** Two hundred turns: enough that not all of them can be drawn, or read, at once. */
function longJournal(now) {
  const entries = []
  let cursor = 0
  for (let at = 0; at < 200; at += 1) {
    const commission = `c-l${at}`
    const turn = `${commission}/1`
    const when = now - (200 - at) * 600
    const base = (type, more) => ({ type, id: `${commission}:${++cursor}`, cursor, rev: cursor, at: when, turn, commission, ...more })
    const head = { ...base('turn', { ended_at: when + 60, end: 'done', usage: { requests: 2, tokens: 9000 } }), id: turn }
    entries.push(head)
    entries.push(base('brief', { from: 'user', human: true, text: `第 ${at + 1} 件事` }))
    for (let step = 0; step < 3; step += 1) {
      entries.push(base('tool', { call_id: `${at}-${step}`, tool: 'read', tool_kind: 'read', state: 'ok', ended_at: when + 5, subject: `docs/${at}-${step}.md`, args: '{}', args_full: null, result: '内容', result_full: null, count: 12 }))
    }
    entries.push(base('reply', { text: `第 ${at + 1} 件办好了。${'这一段有长有短，好让每一轮的高度都不一样。'.repeat(at % 5)}` }))
    head.rev = ++cursor
    // Between two turns, and in none of them.
    if (at % 7 === 3) entries.push({ ...base('compacted', { tokens_before: 90000, summary: `前 ${at} 件的摘要` }), turn: null, commission: null })
  }
  return entries
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const option = (name, fallback) => {
    const at = process.argv.indexOf(`--${name}`)
    return at > 0 ? process.argv[at + 1] : fallback
  }
  const mock = createMock({ scene: option('scene', 'working') })
  const port = await mock.listen(Number(option('port', 4191)))
  console.log(`agency mock (${mock.state.scene}): http://127.0.0.1:${port}/ui/agency`)
}
