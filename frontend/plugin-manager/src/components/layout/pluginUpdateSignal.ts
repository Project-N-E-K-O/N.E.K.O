/**
 * How many installed plugins have a newer version, as the last update check found. The check and
 * its store load after the first screen (AppLayout); the sidebar, which is on the first screen,
 * only reads this number to put a small dot on the plugins entry.
 */
import { ref } from 'vue'

export const pendingPluginUpdates = ref(0)
