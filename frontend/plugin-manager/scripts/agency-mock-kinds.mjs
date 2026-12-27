/**
 * The kinds of familiar for `agency-mock.mjs`: what there are, the sign-ins in each, whom a
 * familiar may call in. Out of `src/agency/fixtures/kinds.json`; what is changed is kept until the scene is.
 */
const MOMENTS = new Set(['read_at', 'resets_at', 'last_used_at', 'created_at'])
/** `houses`: the two that come with the host, as `runtimes.json` has them. `by`: how far every moment is moved. */
export function kindsOf(read, by) {
  const kinds = JSON.parse(JSON.stringify(read('kinds')), (key, value) => (MOMENTS.has(key) && typeof value === 'number' ? value + by : value))
  const listed = read('runtimes')
  return {
    default: listed.default, rows: [...listed.runtimes, ...kinds.runtimes], installation: kinds.installation, accounts: kinds.accounts, partners: kinds.partners,
    dsh: { version: '0.0.9', supported: true, downloading: false, download_bytes: 98_500_000, downloaded_bytes: null, last_error: null, last_error_code: null },
    limit: { seconds: { value: 14_400, set: null, default: 14_400, min: 1800, max: 144_000 }, messages: { value: 60, set: null, default: 60, min: 10, max: 600 } },
  }
}

/** The other programs whose sessions there are: not here to be summoned, those that are not among them yet. `tried`: it was seen at work on a real computer. */
export function addKinds(kinds, others) {
  const like = kinds.rows.find((row) => row.name === 'opencode')
  for (const { runtime: name, display, tried } of others) {
    let row = kinds.rows.find((each) => each.name === name)
    if (!row) kinds.rows.push(row = { ...structuredClone(like), name, display, installed: false, version: null, sessions: 0, problem: { code: 'runtime_not_installed', program: name, have: null, need: null } })
    row.capabilities.tried = tried
  }
  // The sign-in of the computer's own is there with every one of them, asked about or not.
  for (const { name, accounts } of kinds.rows) if (accounts) kinds.accounts[name] ??= [{ ...structuredClone(kinds.accounts.codex[0]), runtime: name, name: '', state: 'unknown', identity: null, quota: null, used_by: [] }]
}

/**
 * What is done about the sign-ins of a kind. `kinds.window` false: no window can be opened, as on a computer without one.
 * One that is being signed in to stays so until `kinds.signedIn(id)` is called, as the user does it in another window.
 */
function changeAccounts(kinds, name, id, does, method, body, refuse) {
  const accounts = (kinds.accounts[name] ??= [])
  const ways = kinds.rows.find((row) => row.name === name)?.accounts
  if (!ways) return refuse('accounts_none', 400)
  const can = (rest) => ({ rename: true, sign_in: true, delete: true, check: true, ...rest })
  const begun = (account) => {
    const window = kinds.window !== false
    Object.assign(account, { state: 'signing_in', code: null, can: window ? can({ sign_in: false, delete: false, check: false }) : can({}) })
    return [{ success: true, account, window, command: `$env:CODEX_HOME = 'C:\\Users\\me\\AppData\\Local\\N.E.K.O\\state\\familiar_accounts\\${account.id}'; & 'C:\\Program Files\\nodejs\\node.exe' 'C:\\Users\\me\\AppData\\Roaming\\npm\\codex-acp.js' 'login'`, then: kinds.then ?? null }]
  }
  const given = () => ways.key_fields.find((field) => field.required && !body[field.name])
  kinds.signedIn = (which) => { const account = Object.values(kinds.accounts).flat().find((each) => each.id === which); Object.assign(account, { state: 'ok', identity: { email: 'new@example.com', plan: 'Plus', organization: null, label: 'Plus' }, name: account.name || 'new@example.com', can: can({}) }) }
  if (!id) {
    const second = accounts.some((each) => (each.login === 'subscription' && each.state !== 'refused') || (each.login === 'own' && each.state === 'ok'))
    if (body.login === 'subscription' && second && !body.understood) return refuse('account_confirm', 409)
    if (body.login === 'key' && given()) return refuse('account_key_missing', 400)
    const account = { id: `acc_new_${(kinds.made = (kinds.made ?? 0) + 1)}`, runtime: name, name: body.name ?? '', login: body.login, state: 'unknown', code: null, same_as: null, identity: null, quota: null, used_by: [], last_used_at: null, created_at: null, can: can({ check: body.login !== 'key' }) }
    accounts.push(account)
    ways.count = accounts.length
    return body.login === 'key' ? [{ success: true, account }] : begun(account)
  }
  const account = accounts.find((each) => each.id === id)
  if (!account) return refuse('no_account', 404)
  if (method === 'DELETE' || does === 'login') {
    if (account.login === 'own') return refuse('account_own', 409)
    if (account.used_by.some((each) => each.state === 'working')) return refuse('account_in_use', 409)
  }
  if (method === 'DELETE') {
    kinds.accounts[name] = accounts.filter((each) => each !== account)
    ways.count = kinds.accounts[name].length
    return [{ success: true, accounts: kinds.accounts[name], default: 'own', kept: kinds.kept ?? [], undeleted: kinds.undeleted ?? null }]
  }
  if (method === 'PATCH') account.name = body.name || account.identity?.email || ''
  else if (does === 'login' && account.login !== 'key') return begun(account)
  else if (does === 'login') Object.assign(account, { state: 'unknown', code: null })
  else if (does === 'check' && account.state === 'unknown') Object.assign(account, kinds.answers === false ? {} : { state: 'ok', identity: { email: 'me@example.com', plan: 'Max', organization: null, label: 'Max' }, name: account.name || 'me@example.com' })
  return [{ success: true, account }]
}

/**
 * Having the host fetch the program of a kind, or remove it. What is begun stays so until the test says how far it is
 * (`installation[name].install.doing`), that it is there (`kinds.arrived(name)`), or why it is not (`kinds.failed(name, problem)`).
 */
function changeProgram(kinds, name, how, refuse) {
  const row = kinds.rows.find((each) => each.name === name)
  if (!row || name === 'builtin') return refuse('no_runtime', 404)
  const installation = kinds.installation[name]
  const install = installation?.install ?? null
  const ends = (which, rest) => { Object.assign(kinds.rows.find((each) => each.name === which), { installing: false, ...rest }); if (kinds.installation[which]?.install) kinds.installation[which].install.doing = null }
  kinds.failed = (which, problem) => ends(which, { install_error: problem.code, install_problem: problem })
  kinds.arrived = (which) => {
    const { install: made } = kinds.installation[which]
    ends(which, { installed: true, managed: true, version: made.version, problem: null })
    Object.assign(made, { installed: made.version, update: false })
    Object.assign(kinds.installation[which], { path: `C:\\Users\\me\\AppData\\Local\\N.E.K.O\\nekopower\\agents\\${which}\\${made.version}`, sign_in: { command: `& '${which}' 'login'`, then: null } })
  }
  if (how === 'install' && install?.can) {
    Object.assign(row, { installing: true, install_error: null, install_problem: null })
    install.doing ??= { done_bytes: 0, total_bytes: install.download_bytes, unpacking: false }
  }
  if (how === 'install/cancel') ends(name, {})
  if (how === 'uninstall') {
    if (row.sessions) return refuse('runtime_in_use', 409)
    Object.assign(row, { installed: false, managed: false, version: null, problem: { code: 'runtime_not_installed', program: name, have: null, need: null } })
    Object.assign(install, { installed: null, update: false })
    installation.path = null
  }
  return [{ success: true, name, installing: !!row.installing, install, install_error: row.install_error ?? null, install_problem: row.install_problem ?? null }]
}

/** As the host reckons it from the accounts there are. */
function signedIn(kinds, row) {
  const there = (kinds.accounts[row.name] ?? []).filter((each) => each.state !== 'refused')
  if (there.some((each) => each.state === 'ok' || (each.login === 'key' && each.state !== 'needs_login'))) return 'yes'
  return there.every((each) => each.state === 'needs_login') ? 'no' : 'unknown'
}

/** The answer to a request of theirs, `[body, status]`; undefined where it is none. */
export function answerKinds(kinds, method, path, body) {
  const list = () => ({ success: true, default: kinds.default, runtimes: kinds.rows.map((row) => ({ ...row, default: row.name === kinds.default, ...(row.accounts ? { accounts: { ...row.accounts, signed_in: signedIn(kinds, row) } } : {}) })) })
  const refuse = (code, status) => [{ detail: { code } }, status]
  if (path === '/console/runtimes') return [list()]
  if (path === '/console/runtimes/default') {
    if (!kinds.rows.some((row) => row.name === body.runtime)) return refuse('bad_preference', 400)
    kinds.default = body.runtime
    return [list()]
  }
  if (path.startsWith('/console/runtime/') || path === '/console/runtime') {
    const row = kinds.rows.find((each) => each.name === 'dsh')
    if (path.endsWith('/install')) kinds.dsh.downloading = true
    if (path.endsWith('/uninstall')) {
      if (row.sessions) return refuse('dsh_in_use', 409)
      row.installed = false
    }
    row.installing = kinds.dsh.downloading
    return [{ ...list(), dsh: { ...kinds.dsh, installed: row.installed, sessions: row.sessions, preference: kinds.default }, plugins: [] }]
  }
  if (path === '/console/work-limit') {
    if (method === 'POST') for (const [what, to] of Object.entries(body)) {
      const limit = kinds.limit[what]
      if (to < limit.min || to > limit.max) return refuse('out_of_range', 400)
      Object.assign(limit, { value: to ?? limit.default, set: to })
    }
    return [{ success: true, ...kinds.limit }]
  }
  const [, fetched, how] = /^\/console\/runtimes\/([^/]+)\/(install(?:\/cancel)?|uninstall)$/.exec(path) ?? []
  if (fetched) return changeProgram(kinds, fetched, method === 'GET' ? '' : how, refuse)
  const [, ofKind, id, does] = /^\/console\/runtimes\/([^/]+)\/accounts(?:\/([^/]+)(?:\/(check|login))?)?$/.exec(path) ?? []
  if (ofKind && method !== 'GET') return changeAccounts(kinds, ofKind, id, does, method, body, refuse)
  const [, name, what] = /^\/console\/runtimes\/([^/]+)(\/accounts)?$/.exec(path) ?? []
  if (name) {
    const row = list().runtimes.find((each) => each.name === name)
    if (!row || name === 'builtin') return refuse('no_runtime', 404)
    return what ? [{ success: true, accounts: kinds.accounts[name] ?? [], default: 'own' }] : [{ success: true, runtime: { ...row, installation: kinds.installation[name] ?? null } }]
  }
  const [, session] = /^\/console\/familiars\/([^/]+)\/partners$/.exec(path) ?? []
  if (!session) return undefined
  // One of the house: those of the house it may always call in.
  const mates = (kinds.partners[session] ??= { partners: [], always: ['builtin'], may_have: true, why_not: null, applies: 'next_commission' })
  if (method === 'PATCH') {
    if (body.changes.some((each) => each.does !== 'remove' && !kinds.rows.some((row) => row.name === each.runtime))) return refuse('partner_unknown', 400)
    for (const { runtime, does, note, was } of body.changes) {
      const there = mates.partners.find((each) => each.runtime === runtime)
      if (does === 'remove') mates.partners = mates.partners.filter((each) => each !== there)
      else if (there) there.note = does === 'note' && was && !was.includes(there.note) ? there.note : note
      else if (does === 'add') mates.partners.push({ runtime, note, available: true, code: null })
    }
  }
  return [{ success: true, ...mates }]
}
