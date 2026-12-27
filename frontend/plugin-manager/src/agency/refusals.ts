/** Why the host would not, for whoever said something to a familiar: in the agency's own words where it has some for the code, in the console's otherwise. */
import { useI18n } from 'vue-i18n'
import { consoleErrorCode } from '@/api/console'
import { describeConsoleError } from '@/components/power/powerFormat'
import { useOutsideWords } from './outside/words'
import { useWords } from './words'

export function useRefusals(): (failure: unknown) => string {
  const { t, has } = useWords()
  const { t: tt, te } = useI18n()
  const notTakenUp = useOutsideWords()
  return (failure) => {
    const code = consoleErrorCode(failure)
    return notTakenUp(code) || (code && has(`composer.refused.${code}`) ? t(`composer.refused.${code}`) : describeConsoleError(failure, tt, te))
  }
}
