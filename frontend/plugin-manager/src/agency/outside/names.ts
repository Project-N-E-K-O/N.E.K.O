/** The programs whose sessions there may be, in the order their tags take their colors. The two letters are ours. */
import { registerKinds } from '../kinds'

registerKinds([
  { name: 'codex', full: 'Codex', short: 'Codex', tag: 'CX' },
  { name: 'claude-code', full: 'Claude Code', short: 'Claude Code', tag: 'CC' },
  { name: 'opencode', full: 'OpenCode', short: 'OpenCode', tag: 'OC' },
  { name: 'codebuddy', full: 'CodeBuddy', short: 'CodeBuddy', tag: 'CB' },
  { name: 'qwen-code', full: 'Qwen Code', short: 'Qwen Code', tag: 'QW' },
  { name: 'kimi-code', full: 'Kimi Code', short: 'Kimi Code', tag: 'KM' },
  { name: 'zcode', full: 'ZCode', short: 'ZCode', tag: 'ZC' },
  { name: 'qoder', full: 'Qoder', short: 'Qoder', tag: 'QD' },
  { name: 'qoder-cn', full: 'Qoder CN', short: 'Qoder CN', tag: 'QC' },
  { name: 'antigravity', full: 'Antigravity', short: 'Antigravity', tag: 'AG' },
])
