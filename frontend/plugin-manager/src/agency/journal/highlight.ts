/**
 * Code in colors. `highlight.js` is loaded when there is the first code to color, with the dozen
 * languages the familiars write in. It answers with markup; that is taken apart again into pieces
 * of text with their class, so that nothing it returns is ever put into the page as markup.
 */
export interface CodePiece { text: string; class: string }

const ALIASES: Record<string, string> = {
  sh: 'bash', shell: 'bash', zsh: 'bash', console: 'bash', ps1: 'powershell', pwsh: 'powershell', py: 'python',
  js: 'javascript', mjs: 'javascript', cjs: 'javascript', jsx: 'javascript', ts: 'typescript', tsx: 'typescript', mts: 'typescript',
  html: 'xml', vue: 'xml', svg: 'xml', htm: 'xml', yml: 'yaml', md: 'markdown', patch: 'diff', jsonl: 'json', json5: 'json',
  c: 'cpp', h: 'cpp', hpp: 'cpp', cc: 'cpp', rs: 'rust', toml: 'ini', cfg: 'ini', conf: 'ini',
}
const LANGUAGES = {
  bash: () => import('highlight.js/lib/languages/bash'),
  powershell: () => import('highlight.js/lib/languages/powershell'),
  python: () => import('highlight.js/lib/languages/python'),
  javascript: () => import('highlight.js/lib/languages/javascript'),
  typescript: () => import('highlight.js/lib/languages/typescript'),
  json: () => import('highlight.js/lib/languages/json'),
  xml: () => import('highlight.js/lib/languages/xml'),
  css: () => import('highlight.js/lib/languages/css'),
  markdown: () => import('highlight.js/lib/languages/markdown'),
  yaml: () => import('highlight.js/lib/languages/yaml'),
  ini: () => import('highlight.js/lib/languages/ini'),
  sql: () => import('highlight.js/lib/languages/sql'),
  cpp: () => import('highlight.js/lib/languages/cpp'),
  rust: () => import('highlight.js/lib/languages/rust'),
  diff: () => import('highlight.js/lib/languages/diff'),
} as const
type Language = keyof typeof LANGUAGES

/** The language of a name, or of a file's name; null for one that is not colored. */
export function languageOf(name: string): Language | null {
  const word = name.trim().toLowerCase().split(/[\s,{]/)[0] ?? ''
  const last = word.slice(word.lastIndexOf('.') + 1)
  const found = ALIASES[last] ?? last
  return found in LANGUAGES ? (found as Language) : null
}

const loaded = new Map<Language, Promise<unknown>>()
const core = () => import('highlight.js/lib/core').then((module) => module.default)
/** Longer than this is shown plain: coloring it would hold the page up. */
const MOST = 60_000

export async function highlight(text: string, name: string): Promise<CodePiece[] | null> {
  const language = languageOf(name)
  if (!language || text.length > MOST) return null
  try {
    const hljs = await core()
    let ready = loaded.get(language)
    if (!ready) {
      ready = LANGUAGES[language]().then((module) => hljs.registerLanguage(language, module.default))
      loaded.set(language, ready)
    }
    await ready
    return piecesOf(hljs.highlight(text, { language, ignoreIllegals: true }).value)
  } catch {
    loaded.delete(language)
    return null
  }
}

const ENTITIES: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', '#x27': "'", '#39': "'" }
const unescape = (text: string) => text.replace(/&(amp|lt|gt|quot|#x27|#39);/g, (_, name: string) => ENTITIES[name] ?? '')

/** `<span class="hljs-x">…</span>`, one in another, as pieces of text; the inner class counts. */
export function piecesOf(markup: string): CodePiece[] {
  const pieces: CodePiece[] = []
  const open: string[] = []
  for (const [, name, close, text] of markup.matchAll(/<span class="([^"]*)">|(<\/span>)|([^<]+)/g)) {
    if (name !== undefined) open.push(name)
    else if (close) open.pop()
    else if (text) pieces.push({ text: unescape(text), class: open[open.length - 1] ?? '' })
  }
  return pieces
}
