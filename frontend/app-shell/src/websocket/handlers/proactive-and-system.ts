import type { WebSocketServices } from '../services';
import type { WsHandlers } from '../types';

export function createProactiveAndSystemHandlers(services: WebSocketServices) {
    const { window } = services;
    const { handleStickerDeferred } = services.assistant;

    return {
        // -------- catgirl_switched --------
        catgirl_switched(response) {
                console.log(window.t('console.catgirlSwitchedReceived'), response);
            var newCatgirl = response.new_catgirl;
            var oldCatgirl = response.old_catgirl;
            console.log(window.t('console.catgirlSwitchNotification'), oldCatgirl, window.t('console.catgirlSwitchTo'), newCatgirl);
            console.log(window.t('console.currentFrontendCatgirl'), window.lanlan_config.lanlan_name);
            if (typeof window.handleCatgirlSwitch === 'function') {
                window.handleCatgirlSwitch(newCatgirl, oldCatgirl, {
                    switchRevision: Number.isSafeInteger(response.switch_revision)
                        ? response.switch_revision
                        : 0
                });
            }
        },

        // -------- focus_state (凝神 indicator) --------
        // Backend mirrors Focus enter/exit (LLMSessionManager
        // ._on_focus_transition). Re-dispatch as a CustomEvent the React
        // chat window listens for to toggle its subtle 思考微光 glow.
        // Inert by default — only emitted when FOCUS_MODE_ENABLED.
        focus_state(response) {
            window.dispatchEvent(new CustomEvent('neko-focus-state', {
                detail: { active: !!response.active },
            }));
        },

        // -------- focus_charge (凝神 edge-glow level) --------
        // Continuous Focus charge (0..1) + wall-clock stamp. The React
        // window scales its edge glow from this and extrapolates the
        // time decay locally between pushes for a smooth fade.
        focus_charge(response) {
            window.dispatchEvent(new CustomEvent('neko-focus-charge', {
                detail: { charge: Number(response.charge) || 0, atMs: Number(response.at_ms) || 0 },
            }));
        },

        // -------- focus_thinking (凝神 model-thinking pulse) --------
        // True while a Focus turn runs thinking-on but hasn't emitted
        // visible content yet; cleared once it speaks or the turn ends.
        // The React chat window shows a thinking-dots bubble at the tail
        // of the history while active. Inert unless Focus is engaged.
        focus_thinking(response) {
            window.dispatchEvent(new CustomEvent('neko-focus-thinking', {
                detail: { active: !!response.active },
            }));
        },

        // -------- topic_hint（深话题预告气泡，仅前端展示，不入上下文）--------
        topic_hint(response) {
            if (typeof window.appendReactTopicHint === 'function') {
                try {
                    window.appendReactTopicHint(response.author, response.turn_id);
                } catch (topicHintErr) {
                    console.warn('[topic_hint] append failed', topicHintErr);
                }
            }
        },

        // -------- cancel_topic_hint（开场白生成失败时撤回孤儿预告气泡）--------
        cancel_topic_hint(response) {
            if (typeof window.removeReactTopicHint === 'function') {
                try {
                    window.removeReactTopicHint(response.turn_id);
                } catch (cancelHintErr) {
                    console.warn('[cancel_topic_hint] remove failed', cancelHintErr);
                }
            }
        },

        // -------- sticker_queued / sticker_deferred --------
        sticker_queued() {
            // 后端已在当前发言结束后排队合并本批贴纸，无需弹窗打扰
        },

        sticker_deferred(response) {
            handleStickerDeferred(response.reason, response.request_id);
        },
    } satisfies WsHandlers;
}
