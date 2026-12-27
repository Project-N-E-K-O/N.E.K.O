import { useWords } from '../words'

/** Why a session of another program could not be gone on with, by the code the host gives; empty for a code that says something else. */
export function useOutsideWords() {
  const { t, has } = useWords()
  return (code: string | null | undefined) => {
    const why = code?.startsWith('outside_') ? `outside.why.${code.slice('outside_'.length)}` : ''
    return why && has(why) ? t('outside.talk.refused', { why: t(why) }) : ''
  }
}
