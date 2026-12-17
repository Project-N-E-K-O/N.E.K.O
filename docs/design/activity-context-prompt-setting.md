# Screen-sharing context prompt preference

The proactive chat settings expose **Screen-sharing suggestions** independently
of the screen-sharing source. `activityContextPromptEnabled` is a global boolean,
with an absent value treated as `true` for existing installations. Turning it off
suppresses both work and entertainment dialogs without changing screen sharing,
privacy mode, proactive sources, or chat scheduling.

The existing `/api/config/conversation-settings` GET/POST contract validates and
persists the boolean. It retains revision/ETag conflict handling and partial-write
semantics. The frontend includes the key in boot hydration, reset defaults, local
storage, server writes, and cross-window synchronization.

Both dialogs also offer **Don't remind me**. It turns the same switch off and
saves it, so it behaves exactly like turning the switch off in settings: screen
sharing and proactive chat stay unchanged, and a dialog of the other kind that is
waiting behind it is dropped.

The suppression lives in the frontend. The backend pushes the one-shot signal only
to the current session's WebSocket, and that page is the only consumer, so the
tracker does not read settings on the heartbeat path. The frontend checks the
current preference before enqueue, on actual display, and before applying an
acceptance. Signals that arrive before settings are hydrated wait for the merged
value. Disabling clears deferred signals and dismisses a visible prompt; a queued
dialog is cancelled when its queue slot opens. Enabling permits future signals,
without replaying stale ones or resetting the existing once-per-session limit. A
generation counter also invalidates replay batches already copied out of the
deferred queue. Settings popups refresh the separate checkbox when reopened, and
prompt-only synchronization does not restart proactive chat timers.

Tests cover API round trips and malformed values, revision conflicts, partial
writes, local reload/server hydration, cross-window changes, deferred/visible
dialogs, the in-dialog opt-out, and disable/accept races.
