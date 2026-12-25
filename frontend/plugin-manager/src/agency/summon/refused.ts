/** Why the host would not: in the agency's own words where it has some for the code, in the console's otherwise. */
import { consoleErrorCode } from '@/api/console'
import { describeConsoleError } from '@/components/power/powerFormat'
import type { Words } from '../words'

export function refusedWords(error: unknown, { t, has }: Pick<Words, 't' | 'has'>, tt: (key: string, values?: Record<string, unknown>) => string, te: (key: string) => boolean): { code: string | null; said: string } {
  const code = consoleErrorCode(error)
  const key = [`kinds.refused.${code}`, `trouble.why.${code}`].find((each) => code && has(each))
  return { code, said: key ? t(key) : describeConsoleError(error, tt, te) }
}
