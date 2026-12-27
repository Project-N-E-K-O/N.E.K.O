import type { Page } from '@playwright/test'

/** Answers everything the settings' two pages ask the host, with what `over` has in its place. */
export async function installSettingsFixture(page: Page, over: Record<string, unknown> = {}) {
  const answers: Record<string, unknown> = {
    '/console/switches': { switches: {
      enabled: true, flags: { computer_use_enabled: false, browser_use_enabled: true, headless_browser_enabled: false },
      gate: { ready: true }, capabilities: {}, model_images: { sees: true }, task_hud_visible: true,
    } },
    '/console/browser': {
      settings: { mode: 'own_profile', executable: null, headless: false }, modes: ['own_profile', 'attach'], browsers: [],
      status: { open: false, connected: false, owned: false, attached: false, mode: null, pages: 0 },
    },
    '/console/permissions': {
      version: 1, unreadable: false, modes: ['auto', 'first_ask', 'always_ask', 'allow', 'deny'],
      categories: [
        'workdir_files', 'outside_read', 'outside_write', 'run_command', 'keyboard_mouse', 'browser', 'headless_browser',
        'plugin_entry', 'managed_delivery', 'github_pr', 'other', 'open_session', 'open_beside', 'plugin_run',
      ].map((category) => ({ category, mode: 'auto', auto: 'first_ask' })),
    },
    '/plugins': { plugins: [
      { id: 'memo_reminder', name: 'Memo reminder', description: '', version: '1.0.0', type: 'plugin', entries: [] },
      { id: 'mood_diary', name: 'Mood diary', description: '', version: '1.0.0', type: 'plugin', entries: [] },
    ], message: '' },
    '/plugin-push/tool-scope': { own_tools_only: true, exempt: ['memo_reminder'] },
    '/console/usage-limit': { tokens: 500_000, set: null, default: 500_000, min: 100_000, max: 5_000_000 },
    '/console/storage': {
      disk: null, total_bytes: 1024, total_whole: true, reclaimable_bytes: 0, categories: [], places: [],
      worktrees: [], worktrees_more: 0, work_dirs: [], work_dirs_more: 0,
      transcripts: { bytes: 0, bytes_whole: true, sessions: 0, expired_count: 0, expired_bytes: 0, outputs_count: 0, outputs_bytes: 0 },
      handed: { count: 0, bytes: 0, upto: 0, files: [] },
      settings: {
        auto_clean_work_dirs: true, work_dir_kept_days: 30, auto_clean_worktrees: true, worktree_kept_days: 14,
        transcript_kept_days: 90, min_days: 1, max_days: 365,
        defaults: { auto_clean_work_dirs: true, work_dir_kept_days: 30, auto_clean_worktrees: true, worktree_kept_days: 14 },
      },
    },
    '/console/self-settings/changes': { success: true, changes: Array.from({ length: 5 }, (_, index) => ({
      change_id: `c${index}`, lanlan_name: 'Mochi', setting_key: 'subtitleEnabled', target_scope: 'global', risk: 'low', via: 'tool',
      old_value: false, new_value: true, restarts_session: false, clears_recent_history: false, status: 'applied',
      reverted_by_change_id: null, created_at: 1_790_000_000,
    })) },
    '/console/questions': { questions: [] },
    '/console/role-models': { presets: ['boss', 'worker', 'scout', 'inspector', 'planner', 'general', 'messenger'].map((preset) => ({
      preset, label: '', source: 'builtin', valid: true, setting: null, default: 'agent', can_inherit: true,
      in_effect: { follows: null, model: 'mochi-1', agent: true, free: false, fallback: null },
    })), slots: [], slots_error: null },
    '/console/space/projects': { projects: [] },
    '/console/window': { window: {
      model: 'mochi-1', id: 'm1', window: 200_000, default: 200_000, set: null, compact_at: 160_000, compact_at_set: null,
      idle_compact_after: 900, idle_compact_after_set: null, idle_compact_on: true,
    } },
    '/console/messenger/overview': {
      owner: { loaded: true, owner_entity_id: null, accounts: [] }, plugin_bindings: [], channels: [], rejections: [], pairing_codes: [],
      share_no: [], outbox: { pending: 0, delivered: 0, failed: 0, unknown_delivery: 0, expired: 0 },
    },
    '/console/messenger/remote-unlocks': { unlocks: [] },
    '/console/mcp': { version: 1, adapter: 'running', plugins_on: true, category: { mode: 'auto', auto: 'first_ask' }, servers: [], unreadable: false },
    '/console/landing': { mode: 'ask', inspect: false, beside: 'ask' },
    '/market/download-preferences': { mode: 'auto', specified_source_id: 'gh-proxy-com', specified_pypi_source_id: null, configured: true },
    ...over,
  }
  for (const [path, answer] of Object.entries(answers)) {
    await page.route((url) => url.pathname === path, (route) => route.fulfill({ json: answer }))
  }
}
