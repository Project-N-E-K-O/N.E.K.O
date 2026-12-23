/**
 * How each kind of familiar is called and marked. Read from here and nowhere else; no component
 * goes by a kind's name. Once the host has a catalog of kinds these come from there
 * (docs/design/nekopower-agency/04-agency-ui.md, 3.4), and `registerKinds` takes them.
 *
 * Three names: the full one for a title, written as its maker writes it; the short one after a
 * familiar's name (the full one unless that is longer than twelve characters); two capital letters
 * on the tag, no two alike.
 */
import { shallowReactive } from 'vue'

export interface Kind {
  name: string
  /** Null: said in the user's language (`kind.house`). */
  full: string | null
  short: string | null
  /** Null: no tag. The ones of the house wear none. */
  tag: string | null
}
const known = shallowReactive<Kind[]>([
  { name: 'builtin', full: null, short: null, tag: null },
  { name: 'dsh', full: 'DeepSeek Harness', short: 'DSH', tag: 'DS' },
])
export function registerKinds(kinds: readonly Kind[]): void {
  for (const kind of kinds) {
    const at = known.findIndex((each) => each.name === kind.name)
    if (at >= 0) known[at] = kind
    else known.push(kind)
  }
}
const CATEGORIES = 5

/** `gemini-cli` as one writes a name: the bare mark of a kind is not for the eyes of the user. */
const written = (name: string) => name.split(/[-_\s]+/).filter(Boolean).map((word) => (word === 'cli' ? 'CLI' : word.charAt(0).toUpperCase() + word.slice(1))).join(' ')
/** A kind the page has no entry for is called after its mark, and tagged by the first two letters of that. */
export function kindOf(name: string): Kind {
  const said = written(name)
  return known.find((kind) => kind.name === name)
    ?? { name, full: said, short: said.length > 12 ? said.slice(0, 12).trimEnd() : said, tag: name.replace(/[^a-z0-9]/gi, '').slice(0, 2).toUpperCase() || '··' }
}
/** Which of the five colors its tag has, and whether it is the hollow one: in the order the kinds are registered. */
export function tagClass(name: string): string[] {
  const tagged = known.filter((kind) => kind.tag)
  const at = tagged.findIndex((kind) => kind.name === name)
  const place = at < 0 ? tagged.length : at
  return [`nk-ktag--${(place % CATEGORIES) + 1}`, ...(Math.floor(place / CATEGORIES) % 2 ? ['nk-ktag--hollow'] : [])]
}
export const kindColor = (name: string) => `var(--nk-cat-${Number(tagClass(name)[0]!.slice(-1))})`
