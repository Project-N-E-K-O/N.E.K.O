/**
 * The free space of the disks may have changed: what reads it (the notice under the titlebar) reads
 * it again at once instead of the next time round. Apart from what does the reading, so that a page
 * can say so without loading it.
 */
import { ref } from 'vue'

export const diskSpaceChanges = ref(0)

export function announceDiskSpaceChanged() {
  diskSpaceChanges.value += 1
}
