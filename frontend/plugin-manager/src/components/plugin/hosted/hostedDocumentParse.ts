// Limits shared by every hosted surface's api.parseDocument().

// parseDocument calls that reach the host within this window after the first
// one (one call per file from the same drop or onChange handler) share one
// confirmation. The dialog is shown only after the window closes, so the list
// the user sees is the full list the confirm button will allow.
export const PARSE_DOCUMENT_COLLECT_MS = 100

// Documents one surface may have in flight at once: waiting for confirmation,
// queued, or being parsed.
export const MAX_HOSTED_DOCUMENT_PARSES_PER_SURFACE = 20

// Uploads to the local parser that run at the same time across all surfaces
// of this page. The parser has no queue of its own, so the rest wait here in
// arrival order. This only limits what the page sends.
export const MAX_CONCURRENT_HOSTED_DOCUMENT_PARSES = 2

let runningParses = 0
const waitingParses: Array<() => void> = []

function startWaitingParses() {
  while (runningParses < MAX_CONCURRENT_HOSTED_DOCUMENT_PARSES && waitingParses.length) {
    waitingParses.shift()!()
  }
}

// Resolves with a release function once a parse slot is free, or with null if
// the signal aborts first. The slot is also released when the signal aborts
// after it was granted, so an abandoned upload never holds it.
export function acquireHostedDocumentParseSlot(signal: AbortSignal): Promise<(() => void) | null> {
  if (signal.aborted) return Promise.resolve(null)
  return new Promise((resolve) => {
    const grant = () => {
      signal.removeEventListener('abort', abandonWait)
      if (signal.aborted) {
        // Aborted while another abort listener was freeing this slot.
        resolve(null)
        return
      }
      runningParses += 1
      let released = false
      const release = () => {
        if (released) return
        released = true
        signal.removeEventListener('abort', release)
        runningParses -= 1
        startWaitingParses()
      }
      signal.addEventListener('abort', release, { once: true })
      resolve(release)
    }
    const abandonWait = () => {
      const index = waitingParses.indexOf(grant)
      if (index >= 0) waitingParses.splice(index, 1)
      resolve(null)
    }
    if (runningParses < MAX_CONCURRENT_HOSTED_DOCUMENT_PARSES && !waitingParses.length) {
      grant()
      return
    }
    waitingParses.push(grant)
    signal.addEventListener('abort', abandonWait, { once: true })
  })
}

// For tests: how many parses hold a slot and how many are waiting.
export function hostedDocumentParseQueueState() {
  return { running: runningParses, waiting: waitingParses.length }
}
