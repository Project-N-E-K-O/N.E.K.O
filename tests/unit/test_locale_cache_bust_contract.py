"""Cache-bust contract for static/i18n-i18next.js.

New locale keys only reach an already-running client if the locale request URL
changes, because the bootstrap fetches static/locales/<lng>.json through a
long-lived cache (Electron and the packaged Docker image both hold on to it).
The single lever is LOCALE_VERSION, which both load sites append as ?v=. Ship
new keys without touching it and the cached client keeps serving the previous
file, so i18next finds no entry and renders the raw token - "errors.SOMETHING"
straight into the UI, which is exactly the class of bug the new keys were added
to fix.

What this module can and cannot enforce, stated plainly so nobody mistakes it
for more than it is. A static test reads the working tree, and the working tree
is entirely under the author's control, so no assertion here can force a human
to bump a version they have decided not to bump. What it can do is remove every
*silent* path to the bug:

  * change the locale key set and LOCALE_KEY_SIGNATURE goes red, which drags the
    author into this file and in front of the instruction to bump;
  * follow only half of that instruction - retire the current value without
    picking a new one - and RETIRED_LOCALE_VERSIONS goes red;
  * reuse or revert to any value that has already shipped and the same set goes
    red;
  * drop the ?v= from a load site, or add a third load site without it, and the
    load-site assertion goes red.

The hole left is an author who reads the failure message, refreshes the
signature, and deliberately leaves the version alone. That is a decision rather
than an oversight, and it is visible in the diff.

A git-based ratchet ("locales changed versus merge-base, therefore
LOCALE_VERSION must differ from merge-base") would close that hole, and it was
the first thing tried here. It cannot run: .github/workflows/unit-tests.yml
checks out with actions/checkout@v5 at its default depth of 1 and never fetches
origin/main, so the ratchet would have no base to diff against and would
degrade to a skip - a guard that always passes in the one environment that
matters.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from pathlib import Path

import pytest
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = ROOT / "static" / "i18n-i18next.js"
LOCALES_DIR = ROOT / "static" / "locales"

# Version shape: date prefix + slug explaining increment. Historical
# `2026-01-31-1` numeric suffixes and underscore-containing `guide1_7-upstream-main-merge`
# require digits/underscores allowed; fix date prefix only, used elsewhere (e.g.
# static/yui-guide-day1-systray-intro.test.cjs) for no-earlier-than-increment checks.
LOCALE_VERSION_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9._-]*$")

# Enumerate every LOCALE_VERSION in Git history, including branch-only values
# such as `2026-08-14-language-preference-superseded`. Prevent increments reusing
# previously released values and rebase/revert restoring old ones: either leaves
# client cache keys unchanged and new locale keys unavailable.
#
# When incrementing LOCALE_VERSION, append old value here.
RETIRED_LOCALE_VERSIONS = frozenset(
    {
        "2026-12-20-role-actions-card-panel-merge",
        "2026-12-20-role-action-confirmations",
        "2026-12-20-card-panel-follows-stored",
        "2026-12-20-avatar-code-live-notices-merge",
        "2026-12-20-task-hud-live-notices",
        "2026-12-20-my-profile-avatar-long-code-merge",
        "2026-12-20-live-plaintext-notice",
        "2026-12-20-chat-sync-live-notice-merge",
        "2026-12-20-bubble-live-notice-merge",
        "2026-12-20-written-in-chat-task-hud-merge",
        "2026-12-20-my-profile-avatar-hud-notices-merge",
        "2026-12-20-task-hud-notices",
        "2026-12-20-my-profile-avatar-one-style",
        "2026-12-20-my-profile-avatar-chat-sync-merge",
        "2026-12-20-my-profile-avatar",
        "2026-12-20-head-words-code-and-tables",
        "2026-12-20-chat-sync-delete-bubble-text-merge",
        "2026-12-20-bubble-text-workshop-memory-merge",
        "2026-12-19-status-text-icons-merge",
        "2026-12-19-character-publication",
        "2026-12-19-locale-icon-symbols",
        "2026-12-18-browser-pairing-refresh",
        "2026-12-14-memory-summary-failure-alerts",
        "2026-12-14-chat-stickers",
        "2026-12-14-chat-toolbar-memory-recovery-merge",
        "2026-12-14-chat-toolbar-plugins",
        "2026-12-14-watch-together-memory-recovery-merge",
        "2026-12-14-watch-together-tts-clone-merge",
        "2026-12-14-memory-recovery-tts-clone-merge",
        "2026-12-14-watch-together-qingchuang",
        "2026-12-13-tts-clone-provider-guidance",
        "2026-12-13-retry-recent-backup-clear",
        "2026-12-13-recent-clear-validation",
        "2026-12-13-language-backup-retry",
        "2026-12-13-recovery-warning-affected-voices",
        "2026-12-13-recovery-backup-warning",
        "2026-12-13-affected-voices-no-minigame-toggle-merge",
        "2026-12-13-memory-proactive-merge",
        "2026-12-13-memory-recovery-cleanup",
        "2026-12-13-chat-bar-memory-recovery",
        "2026-12-13-memory-browser-write-merge",
        "2026-12-13-remove-minigame-proactive-toggle",
        "2026-12-13-affected-voices-play-watch-merge",
        "2026-12-13-affected-voices-memory-browser-merge",
        "2026-12-13-chat-bar-play-watch",
        "2026-12-13-memory-browser-rest-chat-bar-merge",
        "2026-12-13-chat-buttons-memory-merge",
        "2026-12-13-chat-bar-hanging-buttons",
        "2026-12-13-memory-write-unknown",
        "2026-12-13-memory-browser-rest",
        "2026-12-13-ai-service-affected-voices",
        "2026-12-13-memory-browser-profile-stage",
        "2026-12-13-memory-browser-settlement-merge",
        "2026-12-13-memory-browser-spread-ai-service-merge",
        "2026-12-12-ai-service-memory-merge",
        "2026-12-12-nodecode-quick-panel-memory-merge",
        "2026-12-12-memory-write-pending",
        "2026-12-12-chat-inspiration-memory-merge",
        "2026-12-12-ambient-memory-merge",
        "2026-12-12-chat-drawer-memory-merge",
        "2026-12-12-storage-accept-paused-target",
        "2026-12-12-background-memory-write-error",
        "2026-12-12-ai-service-subscription-status",
        "2026-12-12-memory-browser-spread-nodecode-merge",
        "2026-12-12-nodecode-quick-panel-merge",
        "2026-12-12-memory-browser-spread-quick-panel-merge",
        "2026-12-12-quick-panel-power-inspiration-merge",
        "2026-12-12-memory-browser-spread-chat-drawer-merge",
        "2026-12-12-memory-browser-spread",
        "2026-12-12-ai-service-nodecode-merge",
        "2026-12-12-ai-service-quick-panel-merge",
        "2026-12-12-chat-drawer-inspiration-name",
        "2026-12-12-ai-service-inspiration-merge",
        "2026-12-12-ai-service-ambient-chat-merge",
        "2026-12-12-nodecode-assist-provider-merge",
        "2026-12-10-nodecode-assist-provider",
        "2026-12-12-ambient-reactions-chat-merge",
        "2026-12-12-ai-service-home",
        "2026-12-12-ambient-reactions",
        "2026-12-11-chat-drawer-short-names",
        "2026-12-11-nekopower-low-disk-merge",
        "2026-12-11-console-settings-memory-merge",
        "2026-12-11-memory-browser-chat-history",
        "2026-12-11-nekopower-low-disk",
        "2026-12-11-chara-card-stellar-overhaul",
        "2026-11-29-memory-browser",
        "2026-12-11-console-settings-places",
        "2026-12-11-memory-browser-takeover",
        "2026-12-10-live2d-params-emotion-mgrs-merge",
        "2026-12-10-live2d-params-main-merge",
        "2026-12-10-stellar-emotion-mgrs-main-merge",
        "2026-12-10-live2d-params-all-groups",
        "2026-12-10-stellar-emotion-mgrs-i18n",
        "2026-12-10-remove-monitor-viewer",
        "2026-12-10-terminal-control-i18n-audit-merge",
        "2026-12-10-emotion-mgrs-i18n-localization",
        # Both sides of the second 2026-12-10 terminal-control main merge.
        "2026-12-10-terminal-control-visit-denied",
        "2026-12-10-i18n-audit-missing-keys-and-aria",
        "2026-12-10-terminal-control-compact-composer-merge",
        # Both sides of the 2026-12-10 terminal-control main merge, and the
        # terminal-control values before it.
        "2026-12-09-terminal-control-pr-ci-repair-merge",
        "2026-12-10-compact-composer-hide-cat-option-merge",
        "2026-12-08-terminal-control-peek-power-save-merge",
        "2026-12-10-compact-composer-drawer-task-hud-merge",
        "2026-12-09-hide-cat-appearance-option",
        "2026-12-09-compact-composer-tool-drawer",
        "2026-12-09-agent-task-hud-redesign",
        "2026-12-09-project-pr-ci-repair",
        "2026-12-09-voice-identity-flow-rework",
        "2026-12-09-project-pr-delivery-main-merge",
        "2026-12-08-standalone-copy-doubao-guide",
        "2026-12-08-project-pr-delivery",
        "2026-12-08-standalone-ui-motion-guidance",
        "2026-12-08-standalone-ui-polish-main-merge",
        "2026-12-08-standalone-ui-copy-polish",
        "2026-12-08-terminal-control-child-window-refused",
        "2026-12-08-peek-power-save",
        "2026-12-07-terminal-control-pet-click-again",
        "2026-12-07-terminal-control-persona-v2-merge",
        "2026-12-07-terminal-control-locked-hint",
        "2026-12-07-qingchuang-xinghui-ui",
        "2026-12-07-persona-v2-upgrade-main-merge",
        "2026-12-06-terminal-control-api-protocol-merge",
        "2026-12-04-terminal-control-activity-context-merge",
        "2026-12-07-persona-v2-upgrade",
        "2026-12-07-content-filter-notice",
        "2026-12-06-api-protocol-dialects-worldrouter-merge",
        "2026-12-06-api-protocol-plan-notice",
        "2026-12-06-api-protocol-worldrouter-merge",
        "2026-12-06-api-protocol-dialects",
        "2026-12-06-worldrouter-assist-provider-main-merge",
        "2026-12-05-api-protocol-chat-template",
        "2026-12-05-api-external-link-error",
        "2026-12-04-worldrouter-assist-provider",
        "2026-12-05-bailian-workspace-guide",
        "2026-12-05-api-quick-start-merge",
        "2026-12-05-api-quick-start-cn-example",
        "2026-12-05-api-quick-start-layout",
        "2026-12-05-martllm-assist-provider-main-merge",
        "2026-12-04-gal-curtain-consent-governance-cards-merge",
        "2026-11-28-martllm-assist-provider",
        "2026-11-12-martllm-assist-provider-main-merge",
        "2026-11-12-uberllm-assist-provider-main-merge",
        # Both sides of the second #4318 main merge; keep each.
        "2026-12-04-gal-curtain-consent-cheaper-inference-merge",
        "2026-12-04-messenger-governance-cards-main-merge-4",
        "2026-12-04-messenger-governance-cards-main-merge-3",
        "2026-12-04-messenger-governance-cards-main-merge-2",
        "2026-12-03-terminal-control-i18n-boundary-merge",
        "2026-12-03-terminal-control-main-merge",
        "2026-12-03-terminal-control",
        "2026-12-04-cheaperinference-assist-provider-main-merge",
        "2026-12-04-messenger-governance-cards-main-merge",
        "2026-12-04-standardcompute-assist-provider-main-merge",
        "2026-12-04-messenger-governance-cards",
        "2026-12-04-activity-context-prompt-standardcompute-merge",
        "2026-12-04-activity-context-prompt-takeover",
        "2026-12-04-cheaperinference-assist-provider",
        "2026-10-22-cheaperinference-assist-provider",
        "2026-10-21-cheaperinference-assist-provider-2",
        "2026-11-17-standardcompute-assist-provider-main-merge",
        "2026-12-04-gravity-cat-yarn-mass",
        "2026-11-17-activity-context-main-merge",
        "2026-11-09-standardcompute-assist-provider",
        # Both sides of the #4318 main merge shipped their own version; keep every one of them.
        "2026-12-04-gal-curtain-consent-i18n-main-merge",
        "2026-12-04-activity-context-prompt-cheaper-inference-merge",
        "2026-12-03-gal-curtain-consent",
        "2026-12-03-i18n-boundary-cleanup-main-merge",
        "2026-12-03-i18n-boundary-cleanup",
        "2026-12-03-theme-packages-self-settings-merge",
        "2026-12-03-theme-package-quad-surface-merge",
        "2026-12-03-self-settings-ui-main-merge",
        "2026-12-03-messenger-quad-surface-merge",
        "2026-12-03-self-settings-ui",
        "2026-12-02-messenger-cat-role",
        "2026-12-03-theme-package-preview",
        "2026-12-02-quad-surface-hud-ball-chat",
        "2026-12-03-theme-package-settings",
        "2026-12-02-theme-package-effects",
        "2026-12-02-theme-package-compatibility",
        "2026-12-02-private-appearance-shared-experience-merge",
        "2026-12-02-theme-packages",
        "2026-12-02-private-appearance-chat-preview-merge",
        "2026-12-02-shared-experience-copy-main-merge",
        "2026-12-02-shared-experience-copy",
        "2026-12-02-chat-message-preview-privacy-merge",
        "2026-12-01-private-appearance-screenshot-merge",
        "2026-12-01-appearance-sdk",
        "2026-12-01-chat-message-preview-quota-merge",
        "2026-12-01-screenshot-save-privacy-settings",
        "2026-12-01-screenshot-local-save",
        "2026-12-01-asr-slot-main-merge",
        "2026-12-01-chat-message-preview-main-merge",
        "2026-12-01-theme-studio-device-motion",
        "2026-12-01-theme-studio-panel-layout",
        "2026-12-01-theme-studio-panel-v2",
        "2026-12-01-theme-studio-picker",
        "2026-12-01-merge-free-agent-quota-pngtuber",
        "2026-12-01-merge-free-agent-quota-i18n",
        "2026-12-01-pngtuber-frontend-ui-copy-merge",
        "2026-11-30-asr-slot-main-merge",
        "2026-11-30-chat-message-preview-merge",
        "2026-11-30-chat-message-preview",
        "2026-11-30-frontend-ui-copy-i18n",
        "2026-11-30-free-agent-quota-unified-copy",
        "2026-11-30-free-agent-token-quota-main-merge",
        "2026-11-30-free-agent-token-quota",
        "2026-11-30-pngtuber-official-main-merge",
        "2026-11-29-asr-slot-hint-trim",
        "2026-11-29-asr-slot-tone-hint",
        "2026-11-29-pngtuber-downloads",
        "2026-11-29-pngtuber-downloads-main-merge",
        "2026-11-29-pngtuber-review-fixes",
        "2026-11-30-pngtuber-builtin-label",
        "2026-11-30-pngtuber-familiar-main-merge",
        "2026-11-30-pngtuber-workshop-main-merge",
        "2026-11-30-theme-studio-familiar-levels-merge",
        "2026-11-30-theme-studio-main-merge",
        "2026-11-30-familiar-levels",
        "2026-11-29-theme-studio-audit-gradient-toast",
        "2026-11-28-asr-slot-settings",
        "2026-11-28-workshop-nekopower-locales-merge",
        "2026-11-28-theme-studio-main-merge",
        "2026-11-28-nekopower-no-capability-removed",
        "2026-11-27-workshop-knowledge-merge",
        "2026-11-27-model-workshop-main-merge",
        "2026-11-26-theme-studio-ask-badge-merge",
        "2026-11-27-knowledge-nekopower-hints-merge",
        "2026-11-26-knowledge-audio-message-merge",
        "2026-11-26-nekopower-half-on-hints",
        "2026-11-26-sync-status-ask-badge-merge",
        "2026-11-26-model-workshop-main-merge",
        "2026-11-20-model-workshop-market-entry",
        "2026-11-26-sync-status-ask-cards-merge",
        "2026-11-26-compact-ball-ask-badge",
        "2026-11-26-sync-review-main-merge",
        "2026-11-26-nekopower-ask-cards",
        "2026-11-25-sync-channel-status",
        "2026-11-25-chat-audio-message-glue",
        "2026-11-25-chat-audio-ui-main-merge",
        "2026-11-25-theme-studio-bailian-merge",
        "2026-11-25-theme-studio-backup-skipped-images",
        "2026-11-25-theme-studio-panel-i18n",
        "2026-11-25-theme-studio-subscriptions-merge",
        "2026-11-25-theme-studio-chat-audio-merge",
        "2026-11-26-theme-studio-audio-glue-merge",
        "2026-11-26-theme-studio-devkit-port",
        "2026-11-25-chat-audio-ui-only",
        "2026-11-25-bailian-api-host",
        "2026-11-25-chat-audio-main-merge-2",
        "2026-11-25-chat-audio-main-merge",
        "2026-11-16-chat-audio-expired",
        "2026-11-15-chat-audio-independent-asr",
        "2026-11-15-chat-audio-main-rebase-4",
        "2026-11-15-chat-audio-main-rebase-3",
        "2026-11-14-chat-audio-theater-nekoclaw-merge",
        "2026-11-15-chat-audio-main-rebase-2",
        "2026-11-14-chat-audio-theater-nekoclaw-manual-unavailable",
        "2026-11-15-chat-audio-main-rebase-1",
        "2026-11-14-chat-audio-theater-nekoclaw-close-preview",
        "2026-11-25-subscriptions-panel",
        "2026-11-25-theme-studio-main-merge",
        "2026-11-25-qwen-token-plan-tts-main-merge",
        "2026-11-24-theme-studio-menu",
        "2026-11-25-knowledge-subscriptions-merge",
        "2026-11-25-knowledge-qwen-main-merge",
        "2026-11-24-knowledge-emote-theater-merge",
        "2026-11-23-theater-market-recovery-main-merge",
        "2026-11-23-knowledge-frontend-i18n-merge",
        "2026-11-24-qwen-token-plan-tts",
        "2026-11-24-chatgpt-account-panel",
        "2026-11-24-agent-model-probe-removed-main-merge",
        "2026-11-24-chatgpt-subscription-emote-license-merge",
        "2026-11-24-chatgpt-subscription-reload-failed",
        "2026-11-24-chatgpt-subscription-main-merge",
        "2026-11-19-chatgpt-review-feedback",
        "2026-11-17-chatgpt-independent-settings",
        "2026-11-16-chatgpt-subscription-toggle",
        "2026-11-13-chatgpt-review-main-merge",
        "2026-11-10-chatgpt-subscription",
        "2026-11-10-provider-cat-visit-merge",
        "2026-11-24-chatgpt-subscription-agent-probe-merge",
        "2026-11-24-agent-model-probe-removed",
        "2026-11-24-emote-template-license-main-sync",
        "2026-11-23-emote-maker-frontend-sync",
        "2026-11-24-emote-template-license",
        "2026-11-19-theater-market-recovery",
        "2026-11-22-emote-maker-model-memory-sync",
        "2026-11-22-star-map-cooldown-after-key-cleanup",
        "2026-11-22-emote-maker-bailian-sync",
        "2026-11-23-agent-advanced-game-recognition-merge",
        "2026-11-22-knowledge-star-map-merge",
        "2026-11-22-knowledge-locale-prune-merge",
        "2026-11-22-knowledge-chat-settings-merge",
        "2026-11-22-capture-mask-toggle-after-star-map-cooldown",
        "2026-11-23-agent-advanced-game-recognition",
        "2026-11-23-frontend-i18n-after-capture-mask-merge",
        "2026-11-22-pr03-i18n-rebase",
        "2026-11-22-frontend-i18n-sync",
        "2026-11-22-emote-maker-star-map-sync",
        "2026-11-23-frontend-i18n-after-agent-advanced-merge",
        "2026-11-22-star-map-label-cooldown-hint",
        "2026-11-22-drop-dead-api-keys",
        "2026-11-22-knowledge-legacy-vision-merge",
        "2026-11-22-chat-model-rename-after-vision",
        "2026-11-22-chat-model-rename",
        "2026-11-22-knowledge-task-order-merge",
        "2026-11-22-legacy-vision-chat-model",
        "2026-11-22-knowledge-memory-tier-merge",
        "2026-11-22-agent-small-tier-memory-browser",
        "2026-11-22-merge-memory-tier",
        "2026-11-21-bailian-knowledge-manager-merge",
        "2026-11-22-agent-small-tier",
        "2026-11-22-memory-browser-imprint-merge",
        "2026-11-21-memory-browser-imprint",
        "2026-11-21-bailian-workspace-id",
        "2026-11-21-decision-model-slot",
        "2026-11-21-unified-knowledge-manager-merge",
        "2026-11-20-unified-knowledge-manager-merge",
        "2026-11-19-unified-knowledge-manager-merge",
        "2026-11-21-emote-maker-review-main-sync",
        "2026-11-19-eight-locale-gap-fill",
        "2026-11-18-unified-knowledge-manager",
        "2026-11-21-emote-maker-upstream-sync",
        "2026-11-18-emote-maker-restore-confirmations",
        "2026-11-18-emote-maker-upstream-sync",
        "2026-10-11-emote-group-export",
        "2026-10-19-emote-dead-cleanup",
        "2026-10-19-emote-stage-rename",
        "2026-10-19-emote-copy-cleanup",
        "2026-10-18-emote-stage-image-missing",
        "2026-11-18-emote-maker-main-merge",
        "2026-11-14-emote-wardrobe-dismissible-padding",
        "2026-10-20-emote-copy-trim",
        "2026-11-17-remote-pairing-key-help",
        "2026-11-17-knowledge-source-labels",
        "2026-11-17-knowledge-package-scope",
        "2026-11-16-personal-knowledge-library",
        "2026-11-12-activity-context-prompt-setting",
        "2026-11-15-nekoclaw-browser-custom-tts-merge",
        "2026-11-15-nekoclaw-browser-deepseek-tts-merge",
        "2026-11-15-custom-tts-voice-fallback-hint",
        "2026-11-14-nekoclaw-browser-theater-market-merge",
        "2026-11-14-deepseek-tts-voice-placeholder",
        "2026-11-13-nekoclaw-browser-not-found",
        "2026-11-14-theater-handoff-nekoclaw-merge",
        "2026-11-13-theater-safe-delivery",
        "2026-11-14-theater-handoff-feedback",
        "2026-11-14-theater-nekoclaw-main-merge",
        "2026-11-12-nekoclaw-task-hud-statuses",
        "2026-11-13-theater-invite-card",
        "2026-11-13-theater-main-merge",
        "2026-11-11-theater-sync-evidence-merge",
        "2026-11-11-atlascloud-assist-provider-main-merge",
        "2026-11-03-theater-market-community-invite-merge",
        "2026-11-11-sync-evidence-notices",
        "2026-11-03-theater-market-news-overseas-merge",
        "2026-11-03-theater-market-systray-labels-merge",
        "2026-11-03-news-overseas-systray-labels-main-merge",
        "2026-11-03-theater-market-chat-sync-merge",
        "2026-11-11-air-basketball-main-merge",
        "2026-11-02-atlascloud-assist-provider-main-merge",
        "2026-11-10-air-basketball-shared-court",
        "2026-11-10-cat-visit-sync-main-merge",
        "2026-11-09-sync-recent-file-unreadable",
        "2026-11-05-cat-visit-exit-confirmation",
        "2026-11-05-cat-visit-opper-main-merge",
        "2026-11-09-sync-recent-write-unconfirmed",
        "2026-11-08-sync-main-merge-habitual-phrases",
        "2026-11-05-sync-main-merge-pinned-facts",
        "2026-11-08-habitual-phrase-panel-main-merge",
        "2026-11-03-sync-memory-waiting",
        "2026-11-03-sync-invitation-main-merge",
        "2026-11-03-sync-capacity-feedback",
        "2026-11-03-sync-cache-main-merge",
        "2026-11-03-sync-recovery-memory-merge",
        "2026-11-03-sync-model-main-merge",
        "2026-10-30-sync-model-main-merge",
        "2026-10-29-sync-review-main-merge",
        "2026-10-23-media-memory-sync",
        "2026-11-08-habitual-phrase-panel",
        "2026-11-07-connectivity-output-limit",
        "2026-11-06-chat-clear-screen",
        "2026-11-05-opper-assist-provider-main-merge",
        "2026-11-04-visit-invitation-capacity",
        "2026-11-04-cat-visit-invitation-capacity-main-merge",
        "2026-11-03-cat-visit-invitation-capacity-main-merge",
        "2026-11-03-cat-visit-overseas-news-main-merge",
        "2026-11-03-cat-visit-main-merge",
        "2026-10-22-pr3353-opper-assist-provider-main-rebase",
        "2026-11-03-sync-archive-subject-recovery",
        "2026-11-03-news-overseas-chat-sync-main-merge",
        "2026-11-03-systray-intro-es-pt-labels",
        "2026-11-03-theater-market-model-shake-merge",
        "2026-10-28-theater-entry-social-realtime-merge",
        "2026-10-28-theater-entry-nekoverse-merge",
        "2026-10-28-theater-entry-social-hub-merge",
        "2026-10-27-theater-entry-watch-together-merge",
        "2026-10-27-theater-entry-visit-hub-merge",
        "2026-10-27-theater-entry-stories",
        "2026-10-27-theater-market-feedback-merge",
        "2026-10-27-theater-market-main-merge",
        "2026-10-26-theater-market-main-sync",
        "2026-10-26-theater-review-fixes",
        "2026-11-02-model-click-shake",
        "2026-10-30-news-overseas-trends-steam",
        "2026-10-30-edge-peek-first-notice",
        "2026-11-03-news-overseas-sources-main-merge",
        "2026-11-03-chat-sync-residue-main-merge",
        "2026-10-30-news-source-tooltip",
        "2026-10-30-chat-sync-residue-main-merge",
        "2026-10-30-chat-sync-recovery-cloud-copies-kept",
        "2026-10-30-chat-sync-profile-upload-key",
        "2026-10-30-chat-sync-retired-keys",
        "2026-10-28-cat-visit-mode-mismatch",
        "2026-10-29-visit-invitation-input",
        "2026-10-30-voice-processing-host",
        "2026-10-30-voice-repair-recovery",
        "2026-10-30-local-audio-copy",
        "2026-10-28-pr3507-resource-setup-main-sync",
        "2026-10-28-social-hub-realtime-main-merge",
        "2026-10-28-cat-visits",
        "2026-10-28-hide-nekoverse-entry",
        "2026-10-28-voice-resource-setup-ci-fix",
        "2026-10-27-voice-input-setup-main-rebase",
        "2026-10-28-voice-input-setup-main-rebase",
        "2026-10-28-voice-resource-feedback",
        "2026-10-28-voice-resource-complete",
        "2026-10-28-voice-resource-result",
        "2026-10-28-voice-resource-repair",
        "2026-10-28-voice-resource-repair-errors",
        "2026-10-28-microphone-short-trial",
        "2026-10-28-pr3507-ci-main-sync",
        "2026-10-28-social-hub-recommendation-dismiss",
        "2026-10-28-social-hub-recommendations",
        "2026-10-28-social-hub-empty-states",
        "2026-10-28-pr3507-main-rebase",
        "2026-10-27-pr3507-conflict-rebase",
        "2026-10-27-watch-together-stop-notice",
        "2026-10-27-watch-together-redesign",
        "2026-10-27-visit-social-hub-feedback-information",
        "2026-10-27-visit-social-hub",
        "2026-10-27-voice-input-setup",
        "2026-10-27-pr3507-main-rebase",
        "2026-10-27-feedback-information",
        "2026-10-27-feedback-entry-hidden",
        "2026-10-27-feedback-disclosure",
        "2026-10-27-feedback-account-entry-main-rebase",
        "2026-10-26-feedback-coming-soon",
        "2026-10-26-feedback-upload-entry",
        "2026-10-26-voice-identity-guide-sections",
        "2026-10-25-pr3496-memory-sync-merge",
        "2026-10-25-pr3496-main-merge",
        "2026-10-25-recent-memory-sync-main-merge",
        "2026-10-22-recent-memory-sync",
        "2026-10-23-pr3482-feedback-devices",
        "2026-10-22-memory-browser-local-only",
        "2026-10-20-pr3353-opper-assist-provider-main-rebase",
        "2026-10-11-pr3353-opper-assist-provider-main-rebase",
        "2026-10-09-opper-assist-provider",
        "2026-10-22-pr3477-visit-main-merge",
        "2026-10-22-pr3467-rebase-main",
        "2026-10-21-pr3467-music-countdown",
        "2026-10-19-screen-observation-card",
        "2026-10-21-visit-v1-initial",
        "2026-10-21-pr3467-invite-options-label",
        "2026-10-21-pr3467-recommendation-card-main-merge",
        "2026-10-21-pr3461-import-chooser-main-merge",
        "2026-10-21-pr3462-cat-settings-main-merge",
        "2026-10-19-pr-import-note-molili-zip",
        "2026-10-20-all-chat-text",
        "2026-10-19-cat-settings-panel",
        "2026-10-18-pr3447-partial-day-notes",
        "2026-10-18-pr3447-owned-items",
        "2026-10-18-pr3447-name-length",
        "2026-10-18-pr3447-resume-import",
        "2026-10-18-pr3447-main-merge",
        "2026-10-17-pr3447-molili-reentry-guard",
        "2026-10-17-chat-sync-main-merge-2",
        "2026-10-17-pr3447-molili-import",
        "2026-10-17-pr3447-molili-chats-note",
        "2026-10-17-pr3447-molili-origin-badge",
        "2026-10-18-pr-molili-import-type-chooser",
        "2026-10-19-pr-import-note-molili",
        "2026-10-17-pr3441-main-rebase",
        "2026-10-16-voice-activation-feedback",
        "2026-10-17-chat-sync-quota-split-oversized",
        "2026-10-17-chat-sync-quota-split",
        "2026-10-17-chat-sync-oversized-local-only",
        "2026-10-17-chat-sync-main-merge",
        "2026-10-16-chat-sync-cloud-delete-confirm",
        "2026-10-15-passive-turn-context",
        "2026-10-16-chat-sync-character-quota",
        "2026-10-13-visit-pr12-main-merge-pr3415",
        "2026-10-13-visit-pr12-main-merge-day1-systray",
        "2026-10-13-pr3415-screen-source-main-merge-2",
        "2026-10-13-visit-pr12-input-source-refusal",
        "2026-10-13-day1-platform-systray-main-merge",
        "2026-10-13-visit-pr12-main-merge-pr3403",
        "2026-10-13-visit-pr12-review-round1",
        "2026-10-13-visit-frame-badges-main-merge-5",
        "2026-10-13-visit-pr12-chat-consent-main-merge",
        "2026-10-12-visit-pr12-chat-consent",
        "2026-10-13-day1-platform-systray",
        "2026-10-13-pr3415-screen-source-main-merge",
        "2026-10-13-pr3415-screen-source-closed",
        "2026-10-12-pr3140-gravity-main-merge",
        "2026-10-12-visit-frame-badges-main-merge-4",
        "2026-10-12-visit-frame-badges-main-merge-3",
        "2026-10-12-visit-ambiguous-names-pr13-pr15-merge",
        "2026-10-12-gravity-cat-settings",
        "2026-10-12-pr14a-debrief-pr3398-merge",
        "2026-10-12-visit-frame-badges-main-merge-2",
        "2026-10-12-pr3398-main-merge",
        "2026-10-12-visit-frame-badges-merge",
        "2026-10-12-pr14a-debrief-ambiguous-names-merge",
        "2026-10-12-pr14a-debrief-main-merge",
        "2026-10-11-vrm-emotion-recovery",
        "2026-10-11-vrm-emotion-load-state-main-rebase",
        "2026-10-11-pr3385-cloudsave-visit-data-busy",
        "2026-10-11-vrm-emotion-load-state",
        "2026-10-11-visit-data-ambiguous-names",
        "2026-10-11-visit-pr13-pr15-report-queued-login",
        "2026-10-11-visit-data-ambiguous",
        "2026-10-11-visit-data-busy-rename-text",
        "2026-10-11-pr14a-visit-debrief",
        "2026-10-11-visit-pr13-pr15-settings-memory-panel",
        "2026-10-11-visit-pr13-pr15-forget-record-discard",
        "2026-10-12-visit-frame-badges",
        "2026-10-11-pngtuber-skipped-bound-memory-toggle-main-merge",
        "2026-10-10-pngtuber-delete-skipped-bound",
        "2026-10-09-memory-toggle-repair",
        "2026-10-09-pr3340-avatar-wake-hints-rebase",
        "2026-10-09-pr3345-wake-repair-hints",
        "2026-10-09-chat-avatar-storage-hardening-rebase",
        "2026-10-09-custom-chat-avatar-main-rebase",
        "2026-10-07-custom-chat-avatar",
        "2026-10-09-storage-hardening-prepared-recovery",
        "2026-10-09-pr3349-main-rebase",
        "2026-10-08-voice-enrollment-duration",
        "2026-10-09-pr3349-rebase-storage-hardening",
        "2026-10-09-pr3345-rebase-storage-hardening",
        "2026-10-09-pr3345-main-rebase",
        "2026-10-09-pr3345-resource-repair-hints",
        "2026-10-09-pr3345-resource-first-retest",
        "2026-10-09-pr3345-resource-location-copy",
        "2026-10-09-pr3345-duration-layout-rebase",
        "2026-10-08-voice-identity-resource-help",
        "2026-10-08-voice-identity-input-guidance",
        "2026-10-08-voice-identity-input-layout",
        "2026-10-09-storage-hardening-main-merge",
        "2026-10-08-storage-v1-catch-up-skipped",
        "2026-10-08-unknown-unlock-prepared-recovery",
        "2026-10-08-storage-stage-unreadable",
        "2026-10-08-storage-commit-ambiguous",
        "2026-10-07-storage-publish-conflict",
        "2026-10-07-storage-source-missing",
        "2026-10-07-storage-cleanup-incomplete",
        "2026-10-07-message-reactions-voice-import-merge-prepared-recovery",
        "2026-10-07-message-reactions-voice-import-merge",
        "2026-10-07-message-reactions-image-save-merge",
        "2026-10-07-pr3305-image-save-rebase",
        "2026-10-07-message-reactions-main-merge",
        "2026-10-07-chat-image-save-main-merge",
        "2026-10-06-message-reactions",
        "2026-10-07-pr3305-main-rebase",
        "2026-10-06-remote-voice-claim-conflict",
        "2026-10-05-remote-voice-manual-id-label",
        "2026-10-05-remote-voice-import-2165",
        "2026-10-05-chat-image-save-http-main-merge",
        "2026-10-05-pr3149-http-pairing-rebase",
        "2026-10-05-chat-image-save-main-merge",
        "2026-10-05-pr3149-theater-rebase",
        "2026-10-05-pr3149-instance-access-rebase",
        "2026-10-05-instance-access-plain-http-main-merge",
        "2026-10-04-pr3149-rebase",
        "2026-10-03-pr3149-rebase",
        "2026-09-29-pr3149-recent-voice-prs",
        "2026-09-28-voice-integration-main-merge",
        "2026-09-28-voice-identity-activation-recovery-v2",
        "2026-09-28-pr3149-voice-identity-merge",
        "2026-09-27-pr3172-privacy-and-lifecycle",
        "2026-10-05-instance-access-plain-http",
        "2026-10-05-chat-image-save",
        "2026-10-05-theater-reinvitation-refresh",
        "2026-10-05-theater-reinvitation",
        "2026-10-05-theater-instance-access-main-merge",
        "2026-10-04-theater-final-review-feedback",
        "2026-10-04-instance-access-authorization",
        "2026-10-04-theater-voice-readiness-main-merge",
        "2026-10-04-theater-external-route-main-merge",
        "2026-10-04-voice-readiness-route-registry-merge",
        "2026-10-04-theater-storage-requesty-main-merge",
        "2026-10-04-external-route-registry-main-merge-round4",
        "2026-10-03-theater-air-basketball-main-merge",
        "2026-10-04-voice-readiness-review-main-merge",
        "2026-10-03-voice-readiness-model-picker-merge",
        "2026-10-04-storage-requesty-main-merge",
        "2026-10-03-voice-readiness-recovery",
        "2026-10-03-model-picker-main-merge-round5",
        "2026-10-03-voice-readiness-main-merge",
        "2026-10-03-voice-readiness",
        "2026-10-03-storage-rollback-errors",
        "2026-10-04-external-route-registry-main-merge-round3",
        "2026-10-01-theater-ordinary-chat-unavailable",
        "2026-10-01-click-guide-memory-reactivation",
        "2026-10-01-theater-screen-share-avatar-tools-main-merge",
        "2026-09-30-theater-suggestion-fill-copy",
        "2026-09-30-avatar-tool-pending-recovery-social-login-merge",
        "2026-09-30-theater-avatar-tools-main-merge",
        "2026-10-03-external-route-registry-main-merge-round2",
        "2026-10-03-requesty-model-picker-main-merge",
        "2026-10-03-external-route-registry-main-merge",
        "2026-10-02-external-route-registry",
        "2026-10-03-assist-key-tutorial-clarified",
        "2026-10-03-requesty-key-tutorial",
        "2026-10-03-requesty-main-merge",
        "2026-09-25-requesty-assist-provider",
        "2026-10-03-core-key-picker-hint",
        "2026-10-03-air-basketball-review-round3",
        "2026-10-03-assist-model-id-removal",
        "2026-10-03-model-picker-url-hint",
        "2026-10-03-assist-model-picker",
        "2026-10-03-requesty-air-basketball-main-merge",
        "2026-10-01-click-guide-review-main-merge",
        "2026-09-28-click-guide-review",
        "2026-09-28-click-guide-main-merge",
        "2026-09-28-pr3172-glm-voice-clone-main-merge",
        "2026-09-30-avatar-tool-pending-recovery-notices",
        "2026-09-30-social-login-prompt-avatar-tool-v3-merge",
        "2026-09-30-theater-performance-failed-key",
        "2026-09-29-avatar-tool-v3-voice-identity-merge",
        "2026-09-30-theater-local-asr-main-merge",
        "2026-09-30-voice-identity-off-mode-main-merge",
        "2026-09-29-theater-voice-unavailable-main-merge",
        "2026-09-30-local-asr-queue-timeout",
        "2026-09-28-theater-voiceprint-plugin-config-main-merge",
        "2026-09-29-theater-plugin-schema-screen-share-main-merge",
        "2026-09-28-theater-voice-unavailable",
        "2026-09-29-social-login-prompt-screen-source-merge",
        "2026-09-29-avatar-tool-v3-faster-whisper-merge",
        "2026-09-29-avatar-tool-v3-main-merge",
        "2026-09-28-avatar-tool-v3-review-fixes-main-merge",
        "2026-09-29-screen-source-current-summary",
        "2026-09-28-theater-glm-voice-clone-main-merge",
        "2026-09-28-theater-screen-share-hover-main-merge",
        "2026-09-28-glm-voice-clone-free-tts-merge",
        "2026-09-28-locale-key-sync",
        "2026-09-28-theater-free-tts-quota-main-merge",
        "2026-09-28-screen-share-hover-hints-free-tts-merge",
        "2026-09-28-pr3172-screen-share-hover-main-merge",
        "2026-09-28-pr3172-free-tts-main-merge",
        "2026-09-28-screen-share-hover-hints-main-merge",
        "2026-09-28-free-tts-quota-codes",
        "2026-09-28-theater-locale-key-sync-main-merge",
        "2026-09-26-theater-voice-plugin-main-merge",
        "2026-09-28-avatar-tool-v3-review-fixes",
        "2026-09-28-avatar-tool-v3-glm-voice-clone-merge",
        "2026-09-28-avatar-tool-v3-screen-share-merge",
        "2026-09-28-avatar-tool-v3-free-tts-merge",
        "2026-09-28-avatar-tool-v3-main-merge",
        "2026-09-29-local-asr-prepare-screen-source-merge",
        "2026-09-29-local-asr-prepare-notices",
        "2026-09-29-local-asr-model-status",
        "2026-09-28-local-asr-voiceprint-main-merge",
        "2026-09-28-local-asr-glm-voice-clone-merge",
        "2026-09-28-local-asr-screen-share-merge",
        "2026-09-28-social-settings-login-prompt-pr3172-merge",
        "2026-09-28-social-settings-login-prompt-glm-merge",
        "2026-09-28-local-asr-and-quota-codes",
        "2026-09-28-local-asr-toggle",
        "2026-09-28-social-settings-login-prompt-main-merge",
        "2026-09-27-social-settings-login-prompt",
        "2026-09-26-screen-share-hover-hints",
        "2026-09-28-voice-identity-short-capture-v1",
        "2026-09-28-pr3172-enrollment-copy",
        "2026-09-27-asr-recovery-main-merge",
        "2026-09-27-pr3172-review-comments",
        "2026-09-27-pr3172-review-comments-2",
        "2026-09-27-pr3172-review-comments-3",
        "2026-09-27-pr3172-review-comments-4",
        "2026-09-27-pr3172-review-comments-5",
        "2026-09-27-pr3172-review-comments-6",
        "2026-09-26-pr3172-voice-enrollment",
        "2026-09-27-agent-screen-share-main-merge",
        "2026-09-25-asr-recovery",
        "2026-09-24-agent-screen-share-pending-reload",
        "2026-09-23-voice-wake-word-plugin-html-main",
        "2026-09-24-agent-screen-share-required",
        "2026-09-23-theater-upstream-merge",
        "2026-09-22-theater-settings-page",
        "2026-09-14-plugin-model-api-proactive-community",
        "2026-09-18-theater-module-switches",
        "2026-09-12-theater-image-generation-merge",
        "2026-09-12-theater-upstream-merge",
        "2026-09-11-theater-memory-management",
        "2026-09-11-theater-session-lifecycle",
        "2026-09-23-plugin-html-content-main-merge",
        "2026-09-23-voice-wake-word-main",
        "2026-09-22-voice-session-activation",
        "2026-09-12-voice-wake-word-kws2-main",
        "2026-09-11-voice-session-activation-main",
        "2026-09-12-watch-together-image-generation",
        "2026-09-13-plugin-model-api-watch-together",
        "2026-09-14-proactive-community-chat",
        "2026-09-12-watch-together-automatic",
        "2026-09-12-core-image-generation",
        "2026-09-12-watch-together-history-pages",
        "2026-09-11-watch-together-next-video",
        "2026-09-11-voice-wake-word-activation",
        "2026-09-11-voice-wake-word-activation-main",
        "2026-09-12-voice-session-activation-main",
        "2026-09-10-drawing-guess-pngtuber-import-status",
        "2026-09-09-voice-session-activation-pngtuber",
        "2026-01-31-1",
        "2026-02-04-1",
        "2026-02-23-1",
        "2026-03-16-1",
        "2026-03-18-1",
        "2026-04-09-1",
        "2026-04-20-1",
        "2026-04-22-1",
        "2026-04-28-1",
        "2026-05-03-1",
        "2026-06-06-1",
        "2026-06-09-basketball-2",
        "2026-06-12-1",
        "2026-06-13-pr1719-merge",
        "2026-06-14-guide1_7-upstream-main-merge",
        "2026-06-16-pr1852-gsv-tutorial",
        "2026-06-17-guide-split-main-merge",
        "2026-06-18-drawing-guess-polish",
        "2026-06-19-drawing-guess-demo",
        "2026-06-21-drawing-guess-model-loading-preview",
        "2026-06-22-drawing-guess-tutorial-i18n",
        "2026-06-22-tutorial-i18n-bubblemeta",
        "2026-06-22-vllm-omni-clone",
        "2026-06-23-drawing-guess-memory-two-options-i18n",
        "2026-06-23-drawing-guess-voice-takeover-only-i18n",
        "2026-06-27-drawing-guess-vllm-omni-i18n",
        "2026-06-28-drawing-guess-ai-feedback-i18n",
        "2026-06-29-drawing-guess-save-art-copy-i18n",
        "2026-06-29-drawing-guess-save-art-copy-i18n-topic-hint",
        "2026-06-29-drawing-guess-save-art-copy-i18n-topic-hint-voice-profile-i18n",
        "2026-06-29-drawing-guess-save-art-copy-i18n-topic-hint-voice-profile-i18n-review-fixes",
        "2026-06-29-drawing-guess-save-art-i18n",
        "2026-06-29-drawing-guess-tutorial-voice-i18n",
        "2026-06-29-topic-hint",
        "2026-06-29-topic-hint-voice-profile-i18n",
        "2026-06-29-voice-profile-i18n",
        "2026-07-06-day1-systray-intro-i18n",
        "2026-07-08-doubao-speaker-id-model-type-3d-label-i18n",
        "2026-07-08-model-type-3d-label-i18n",
        "2026-07-11-drawing-guess-merge-doubao-speaker-id-model-type-3d-label-i18n",
        "2026-07-13-screenshot-pin-remote-i18n",
        "2026-07-13-social-status-messages",
        "2026-07-15-social-status-screenshot-pin-remote-i18n",
        "2026-07-16-external-memory-import-i18n",
        "2026-07-17-external-import-daily-i18n",
        "2026-07-17-external-import-eta-i18n",
        "2026-07-19-social-oauth-prompt",
        "2026-07-20-external-import-social-oauth-prompt",
        "2026-07-22-window-pin-controls-i18n",
        "2026-07-24-credential-management-i18n",
        "2026-07-24-memory-browser-ui-refactor",
        "2026-07-24-social-controls-i18n",
        "2026-07-27-merged-main-i18n",
        "2026-07-27-youtube-instruction-format-i18n",
        "2026-08-04-social-unlock",
        "2026-08-05-voice-identity-a11y",
        "2026-08-07-credentials-console-guide",
        "2026-08-07-voice-identity-page-title",
        "2026-08-10-language-preferences-v6",
        "2026-08-14-language-preference-freshness",
        "2026-08-14-language-preference-superseded",
        "2026-08-16-voice-identity-one-click",
        "2026-08-29-turn-image-budget-notices",
        "2026-08-29-repetition-insights",
        "2026-08-31-openfang-removal",
        "2026-09-01-day2-tool-wheel-rotation",
        "2026-09-01-day1-avatar-zoom-hint",
        "2026-09-01-add-guide-main-merge",
        "2026-09-01-vllm-omni-clone-preflight",
        "2026-09-02-vllm-omni-clone-preflight",
        "2026-09-02-vllm-omni-clone-tts-state",
        "2026-09-07-plugin-html-content",
        "2026-09-08-drawing-guess",
        "2026-09-09-pngtuber-import-status",
        "2026-09-11-watch-together-preparation-i18n",
        "2026-09-11-soccer-sdk-migration",
        "2026-09-11-watch-together-soccer-sdk",
        "2026-09-11-watch-together",
        "2026-09-11-watch-together-discovery",
        "2026-09-12-air-basketball",
        "2026-09-13-watch-together-air-basketball",
        "2026-09-03-avatar-tool-image-details",
        "2026-09-03-avatar-tool-initial-connections",
        "2026-09-03-avatar-tool-stage2-structure",
        "2026-09-03-avatar-tool-stage3-interactions",
        "2026-09-03-avatar-tool-delay-switch",
        "2026-09-04-avatar-tool-initial-flow-copy",
        "2026-09-04-avatar-tool-edge-styles",
        "2026-09-04-avatar-tool-custom-names",
        "2026-09-10-avatar-tool-stage3-accessibility",
        "2026-09-10-avatar-tool-stage4-contract-fixes",
        "2026-09-10-avatar-tool-unique-names",
        "2026-09-10-avatar-tool-v3-management",
        "2026-09-16-avatar-tool-preset-guides",
        "2026-09-16-avatar-tool-preset-guides-v2",
        "2026-09-16-avatar-tool-preset-guides-v3",
        "2026-09-16-avatar-tool-name-uniqueness",
        "2026-09-16-avatar-tool-domain-names",
        "2026-09-06-plugin-model-api",
        "2026-09-03-voice-identity-five-second-verification",
        "2026-09-08-voice-session-activation",
        "2026-09-13-plugin-html-content-main-merge",
        "2026-09-13-plugin-html-content-proactive-community",
        "2026-09-14-plugin-html-content-main-merge",
        "2026-09-22-plugin-html-content-main-merge",
        "2026-09-14-proactive-community-air-basketball",
        "2026-09-27-glm-voice-clone",
        "2026-09-28-glm-voice-clone-main-merge",
        "2026-09-28-glm-voice-clone-locale-key-sync",
        "2026-09-28-screen-source-click-to-choose",
        "2026-09-28-screen-source-choose-again",
        "2026-09-29-screen-source-choose-again-main-merge",
        "2026-09-29-screen-source-generic-labels",
        "2026-09-29-social-login-prompt-tray-hint",
        "2026-09-29-voice-identity-feature-disabled",
        "2026-09-30-theater-voice-identity-main-merge",
        "2026-09-30-social-login-prompt-local-asr-merge",
        "2026-09-30-social-login-prompt-voice-identity-merge",
        "2026-09-30-theater-social-settings-main-merge",
        "2026-09-29-click-guide-screen-source-merge",
        "2026-09-27-air-basketball-main-merge",
        "2026-10-02-air-basketball-main-merge",
        "2026-10-03-air-basketball-review-fixes",
        "2026-10-03-air-basketball-review-round2",
        "2026-10-01-theater-click-guide-memory-reactivation",
        "2026-11-23-knowledge-model-tiers-merge",
        "2026-11-11-chat-audio-messages",
        "2026-11-11-chat-audio-main-merge",
        "2026-11-12-chat-audio-atlascloud-main-merge",
        "2026-11-14-chat-audio-manual-unavailable",
        "2026-11-13-chat-audio-close-preview",
        "2026-12-12-quick-panel-power-row",
        "2026-12-13-memory-profile-settlement-merge",
        "2026-12-15-summary-alerts-chat-stickers-merge",
        "2026-12-16-pinned-character-window",
        "2026-12-16-work-timer-bookmarks",
        "2026-12-17-hobby-migration-recovery",
        "2026-12-17-hobby-stage-review",
        "2026-12-17-retained-hobby-paths",
        "2026-12-16-life-album-cards",
        "2026-12-17-note-hobby-paths-before-confirm",
        "2026-12-17-album-paths-before-confirm",
        "2026-12-17-retained-work-receipt",
        "2026-12-17-unverified-retained-work",
        "2026-12-17-game-handbook",
        "2026-12-17-game-handbook-route",
        "2026-12-17-game-hint-feedback",
        "2026-12-17-game-command-status",
        "2026-12-17-album-work-handoff",
        "2026-12-18-browser-pairing",
        "2026-12-18-game-handbook-and-album",
        "2026-12-18-browser-pairing-merge",
        "2026-12-18-browser-pairing-retry",
        "2026-12-18-browser-pairing-confirmation",
        "2026-12-18-chat-sync-cloud-delete",
        "2026-12-18-chat-sync-cloud-delete-merge",
        "2026-12-19-publication-icon-merge",
        "2026-12-19-status-text-without-icons",
        "2026-12-19-chat-sync-cloud-delete-merge",
        "2026-12-19-chat-sync-delete-and-icons-merge",
        "2026-12-19-avatar-crop-workshop-memory",
        "2026-12-20-bubble-text-setting",
        "2026-12-20-chat-sync-delete-avatar-crop-merge",
        "2026-12-21-male-persona-copy",
        "2026-12-21-legacy-lanlan-terms",
    }
)

# Current eight locale key-structure fingerprints (key paths only, excluding translation values).
#
# Why keys, not whole-file content: stale literal edits show old wording for days,
# while new/renamed keys render raw keys. Sensitivity only to latter targets
# genuinely version-requiring changes without burdening wording-only PRs;
# a guard requiring edits every PR soon becomes noise mechanically made green.
#
# Arrays expand by index too, so appending badminton.lines.* dialogue also fails:
# stale caches yield undefined, equivalent to missing keys.
LOCALE_KEY_SIGNATURE = "39b7eb444d70c3a73eb4fafe243e777af5722efcc4aaf5d02d9eaeade18445ef"


_BUMP_INSTRUCTIONS = (
    "static/locales 的 key 结构变了。请在 static/i18n-i18next.js 里把 LOCALE_VERSION "
    "递增成一个新的 YYYY-MM-DD-slug（旧值追加进本文件的 RETIRED_LOCALE_VERSIONS），"
    "再把这里的 LOCALE_KEY_SIGNATURE 更新成新指纹。只改指纹不递增版本的话，缓存住旧"
    "语言包的客户端会继续把新 key 当字面量渲染出来。"
)


def _read_bootstrap() -> str:
    return BOOTSTRAP.read_text(encoding="utf-8")


def _declared_locale_version(bootstrap: str) -> str:
    match = re.search(r"const\s+LOCALE_VERSION\s*=\s*'([^']*)'", bootstrap)
    assert match, "static/i18n-i18next.js must declare a LOCALE_VERSION constant"
    return match.group(1)


def _supported_languages(bootstrap: str) -> tuple[str, ...]:
    match = re.search(r"const\s+SUPPORTED_LANGUAGES\s*=\s*\[([^\]]*)\]", bootstrap)
    assert match, "static/i18n-i18next.js must declare SUPPORTED_LANGUAGES"
    languages = tuple(re.findall(r"'([^']+)'", match.group(1)))
    assert languages, "SUPPORTED_LANGUAGES must not be empty"
    return languages


def _key_paths(node: object, prefix: str = "") -> list[str]:
    # Expand leaves as dotted paths, arrays as [i], yielding pure structure independent of translations.
    if isinstance(node, dict):
        collected: list[str] = []
        for key, value in node.items():
            collected.extend(_key_paths(value, f"{prefix}{key}."))
        return collected
    if isinstance(node, list):
        indexed: list[str] = []
        for index, value in enumerate(node):
            indexed.extend(_key_paths(value, f"{prefix}[{index}]."))
        return indexed
    return [prefix.rstrip(".")]


def _locale_key_signature(languages: tuple[str, ...]) -> str:
    # Fingerprints cover SUPPORTED_LANGUAGES, not every JSON in directory:
    # bootstrap loads only that set, so adding a language also requires version increment for existing clients.
    digest = hashlib.sha256()
    for language in sorted(languages):
        path = LOCALES_DIR / f"{language}.json"
        assert path.exists(), (
            f"SUPPORTED_LANGUAGES lists {language} but {path} is missing"
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        digest.update(language.encode("utf-8"))
        digest.update(b"\0")
        digest.update("\n".join(sorted(_key_paths(payload))).encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def test_locale_version_is_shaped_like_a_dated_slug() -> None:
    version = _declared_locale_version(_read_bootstrap())
    assert version.strip(), "LOCALE_VERSION must not be empty"
    assert LOCALE_VERSION_PATTERN.match(version), (
        f"LOCALE_VERSION {version!r} must look like YYYY-MM-DD-slug"
    )


def test_locale_version_is_not_a_value_that_already_shipped() -> None:
    version = _declared_locale_version(_read_bootstrap())
    assert version not in RETIRED_LOCALE_VERSIONS, (
        f"LOCALE_VERSION {version!r} has already shipped. Reusing or reverting to an "
        "old value leaves the cache key unchanged, so clients keep the stale locale "
        "file and render new keys as raw tokens. Pick a fresh YYYY-MM-DD-slug."
    )


def test_every_locale_load_site_carries_the_cache_bust_query() -> None:
    # Both loaders (manual fetch and i18next backend loadPath) need ?v=. Scan every
    # /static/locales/ reference then check individually, rather than assert two known strings;
    # the latter misses a third loader forgetting ?v=, the most likely omission.
    bootstrap = _read_bootstrap()
    references = re.findall(r"/static/locales/[^\s'\"`]*", bootstrap)
    assert len(references) >= 2, (
        f"expected at least the two known locale load sites, found {references!r}"
    )
    for reference in references:
        assert "?v=${encodeURIComponent(LOCALE_VERSION)}" in reference, (
            f"locale load site {reference!r} does not carry the LOCALE_VERSION "
            "cache-bust query, so clients would serve it from cache forever"
        )


def test_locale_key_signature_pins_the_shipped_key_set() -> None:
    bootstrap = _read_bootstrap()
    signature = _locale_key_signature(_supported_languages(bootstrap))
    assert signature == LOCALE_KEY_SIGNATURE, _BUMP_INSTRUCTIONS


@pytest.mark.parametrize("template_name", ["model_manager.html", "vrm_emotion_manager.html"])
def test_vrm_pages_refresh_the_locale_bootstrap_with_static_assets(template_name: str) -> None:
    from config import DEFAULT_VRM_LIGHTING

    template = Environment().from_string(
        (ROOT / "templates" / template_name).read_text(encoding="utf-8")
    )
    urls = []
    for version in ("before-locale-update", "after-locale-update"):
        rendered = template.render(
            static_asset_version=version,
            vrm_defaults=dict(DEFAULT_VRM_LIGHTING),
        )
        scripts = re.findall(r'<script\b[^>]*\bsrc="([^"]+)"', rendered)
        bootstrap_urls = [url for url in scripts if url.startswith("/static/i18n-i18next.js")]
        assert bootstrap_urls == [f"/static/i18n-i18next.js?v={version}"]
        urls.extend(bootstrap_urls)
    assert urls[0] != urls[1], "a locale bootstrap update must change its browser cache key"


def test_bump_instructions_name_every_step_of_the_fix() -> None:
    # Previous test's failure message is this guard's sole instructional surface, guiding authors from mismatched
    # fingerprints to incrementing version. Missing any step reduces it to change-fingerprint-to-pass.
    #
    # Also assert message actually attaches to that assertion: content-only checks would still pass
    # if someone replaced the fingerprint failure message with a short inline hint.
    signature_test_source = inspect.getsource(
        test_locale_key_signature_pins_the_shipped_key_set
    )
    assert "_BUMP_INSTRUCTIONS" in signature_test_source, (
        "the signature assertion must fail with _BUMP_INSTRUCTIONS as its message"
    )
    assert "LOCALE_VERSION" in _BUMP_INSTRUCTIONS
    assert "RETIRED_LOCALE_VERSIONS" in _BUMP_INSTRUCTIONS
    assert "LOCALE_KEY_SIGNATURE" in _BUMP_INSTRUCTIONS

pytestmark = pytest.mark.frontend_contract
