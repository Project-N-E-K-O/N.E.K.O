/** What a familiar handed over with a commission, as the host has it on record. The journal does not tell: its reports name nothing of it. */
import { shallowRef, watch } from 'vue'
import type { ShallowRef } from 'vue'
import { getCommissionArtifacts } from '@/api/console'
import type { Artifact, SessionRow } from '../journal/types'

/** Read with every change of how the commission stands: it is put on record as that ends. What could not be read is left as it was. */
export function useMade(row: () => SessionRow | null, shown: () => boolean): ShallowRef<readonly Artifact[]> {
  const made = shallowRef<readonly Artifact[]>([])
  let of = ''
  let asked = 0
  watch(() => (shown() ? [row()?.commission?.id ?? '', row()?.commission?.status].join('|') : ''), async () => {
    const mine = ++asked
    const commission = row()?.commission?.id ?? ''
    if (commission !== of) made.value = []
    of = commission
    if (!commission || !shown()) return
    try {
      const { items } = await getCommissionArtifacts(commission)
      if (mine !== asked) return
      made.value = items.filter((item) => item.exists).map((item) => ({ id: item.artifact_id, name: item.name, mime: item.mime, bytes: item.size_bytes ?? 0 }))
    } catch {
      // The conversation itself says that the host cannot be reached.
    }
  }, { immediate: true })
  return made
}
