import { onBeforeUnmount, onMounted } from 'vue'

// Share only an invalidation signal across manager windows. Each receiver
// reads the authoritative state from its own store and server connection.
let channel: BroadcastChannel | undefined
function runtimeChannel() {
  if (typeof window === 'undefined' || !window.BroadcastChannel) return
  try {
    return channel ??= new window.BroadcastChannel('neko.plugin-runtime')
  } catch {
    // Sandboxed frames can still refresh on focus.
    return
  }
}

export function announcePluginRuntimeChange(id: string) {
  runtimeChannel()?.postMessage(id)
}

export function usePluginRuntimeChanges(refresh: (id?: string) => void) {
  const onMessage = (event: MessageEvent) => {
    if (typeof event.data === 'string' && event.data && !document.hidden) refresh(event.data)
  }
  const onFocus = () => { if (!document.hidden) refresh() }
  onMounted(() => {
    runtimeChannel()?.addEventListener('message', onMessage)
    window.addEventListener('focus', onFocus)
    document.addEventListener('visibilitychange', onFocus)
  })
  onBeforeUnmount(() => {
    channel?.removeEventListener('message', onMessage)
    window.removeEventListener('focus', onFocus)
    document.removeEventListener('visibilitychange', onFocus)
  })
}
