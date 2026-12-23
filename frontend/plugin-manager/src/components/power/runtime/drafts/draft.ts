import { ref } from 'vue'
import '@/agency/summon/catalog'
import 'virtual:neko-ui-agency.css'
import type { KindRow, KindState } from '@/agency/summon/kindRow'
import { stateOf } from '@/agency/summon/kindRow'
import { kindOf } from '@/agency/kinds'

export const query = new URLSearchParams(location.search)
export function useKinds() {
  const rows = ref<KindRow[]>([])
  const at = ref('builtin')
  void fetch('/console/runtimes').then((r) => r.json()).then((v) => { rows.value = v.runtimes; at.value = v.default })
  return { rows, at }
}
export const nameOf = (row: KindRow) => kindOf(row.name).full ?? '家里的'
export const isOurs = (row: KindRow) => row.name === 'builtin' || row.name === 'dsh'
export function stateWords(row: KindRow, long = true): string {
  const words: Record<KindState, string> = {
    house: '随时能来', ready: '能用', tripped: '能用', signin: '要先登录', broken: '起不来', old: long ? `版本太旧，要 ${row.problem?.need} 以上` : '版本太旧', unread: '读不出版本', node: '要先更新 Node', away: '没装', coming: '正在下载',
  }
  return words[stateOf(row)]
}
export const mb = (bytes?: number | null) => `${((bytes ?? 0) / 1048576).toFixed(1)} MB`
export function factOf(row: KindRow): string {
  const at = row.sessions ? `${row.sessions} 只使魔在用` : ''
  const has = row.version ?? row.problem?.have
  const version = has ? `版本 ${has}` : ''
  if (row.name === 'builtin') return ['随喵能力自带', at].filter(Boolean).join(' · ')
  return [version, at].filter(Boolean).join(' · ') || { own: '用你自己登录的那份', models: '模型可以自己配' }[row.name === 'opencode' || row.name === 'qwen-code' || row.name === 'zcode' ? 'models' : 'own']!
}
