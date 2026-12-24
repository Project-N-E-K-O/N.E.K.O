/** What a familiar handed over with a commission, as the host has it on record. The journal does not tell: its reports name nothing of it. */
import { shallowRef, watch } from 'vue'
import type { ShallowRef } from 'vue'
import { getCommissionArtifacts } from '@/api/console'
import { useReread } from './reread'
import type { Artifact, SessionRow } from '../journal/types'

/** Read with every change of how the commission stands: it is put on record as that ends. */
export function useMade(row: () => SessionRow | null, shown: () => boolean): ShallowRef<readonly Artifact[]> {
  const made = shallowRef<readonly Artifact[]>([])
  const commission = () => row()?.commission?.id ?? ''
  watch(commission, () => { made.value = [] }, { flush: 'sync' })
  useReread(
    () => (shown() ? `${commission()}|${row()?.commission?.status}` : ''),
    () => (shown() && commission() ? getCommissionArtifacts(commission()) : null),
    ({ items }) => { made.value = items.filter((item) => item.exists).map((item) => ({ id: item.artifact_id, name: item.name, mime: item.mime, bytes: item.size_bytes ?? 0 })) },
  )
  return made
}
