/**
 * The kinds there may be, in the order their tags take their colors: the same color whichever of
 * them are on this computer. The two letters are ours; the names are their makers'.
 */
import { registerKinds } from '../kinds'

/** What it is, in one line: whose sign-in it works with. */
const ABOUT: Record<string, 'house' | 'plugins' | 'own' | 'models'> = {
  builtin: 'house', dsh: 'plugins', codex: 'own', 'claude-code': 'own', opencode: 'models', codebuddy: 'own', 'qwen-code': 'models', 'kimi-code': 'own', zcode: 'models', qoder: 'own',
}
registerKinds([
  { name: 'codex', full: 'Codex', short: 'Codex', tag: 'CX' },
  { name: 'claude-code', full: 'Claude Code', short: 'Claude Code', tag: 'CC' },
  { name: 'opencode', full: 'OpenCode', short: 'OpenCode', tag: 'OC' },
  { name: 'codebuddy', full: 'CodeBuddy', short: 'CodeBuddy', tag: 'CB' },
  { name: 'qwen-code', full: 'Qwen Code', short: 'Qwen Code', tag: 'QW' },
  { name: 'kimi-code', full: 'Kimi Code', short: 'Kimi Code', tag: 'KM' },
  { name: 'zcode', full: 'ZCode', short: 'ZCode', tag: 'ZC' },
  { name: 'qoder', full: 'Qoder', short: 'Qoder', tag: 'QD' },
])
export const aboutOf = (name: string) => ABOUT[name] ?? 'own'
