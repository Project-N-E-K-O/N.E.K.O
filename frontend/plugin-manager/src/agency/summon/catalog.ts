/** What the pages say of each kind there may be, beside its name and its tag. */
import '../outside/names'

/** What it is, in one line: whose sign-in it works with. */
const ABOUT: Record<string, 'house' | 'plugins' | 'own' | 'models'> = {
  builtin: 'house', dsh: 'plugins', codex: 'own', 'claude-code': 'own', opencode: 'models', codebuddy: 'own', 'qwen-code': 'models', 'kimi-code': 'own', zcode: 'models', qoder: 'own',
}
export const aboutOf = (name: string) => ABOUT[name] ?? 'own'
