/**
 * The kinds of familiar for `agency-mock.mjs`: what there are, the sign-ins in each, whom a
 * familiar may call in. Out of `src/agency/fixtures/kinds.json`; what is changed is kept until the scene is.
 */
const MOMENTS = new Set(['read_at', 'resets_at', 'last_used_at', 'created_at'])
/** `houses`: the two that come with the host, as `runtimes.json` has them. `by`: how far every moment is moved. */
export function kindsOf(read, by) {
  const kinds = JSON.parse(JSON.stringify(read('kinds')), (key, value) => (MOMENTS.has(key) && typeof value === 'number' ? value + by : value))
  const listed = read('runtimes')
  return { default: listed.default, rows: [...listed.runtimes, ...kinds.runtimes], installation: kinds.installation, accounts: kinds.accounts, partners: kinds.partners }
}

/** The answer to a request of theirs, `[body, status]`; undefined where it is none. */
export function answerKinds(kinds, method, path, body) {
  const list = () => ({ success: true, default: kinds.default, runtimes: kinds.rows.map((row) => ({ ...row, default: row.name === kinds.default })) })
  const refuse = (code, status) => [{ detail: { code } }, status]
  if (path === '/console/runtimes') return [list()]
  if (path === '/console/runtimes/default') {
    if (!kinds.rows.some((row) => row.name === body.runtime)) return refuse('bad_preference', 400)
    kinds.default = body.runtime
    return [list()]
  }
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
  if (method === 'PUT') {
    if (body.partners.some((each) => !kinds.rows.some((row) => row.name === each.runtime))) return refuse('partner_unknown', 400)
    mates.partners = body.partners.map((each) => ({ ...each, available: true, code: null }))
  }
  return [{ success: true, ...mates }]
}
