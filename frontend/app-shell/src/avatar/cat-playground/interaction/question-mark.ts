/** Manage the question mark, keyboard interaction and clone hand-off. */

import {
    _getNekoCatAppearanceUrl,
    _nekoIdleCat1QuestionMarkKeyboardState,
} from '../../floating-controls/cat-resources';
import {
    _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_CLICK_EVENT,
    _NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE,
    _NEKO_IDLE_CAT1_QUESTION_MARK_VISIBLE_MS,
    _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX,
    _NEKO_IDLE_TIER_CAT1,
} from '../../floating-controls/constants';
import {
    _getNekoIdleReturnButtonFromArt,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleReturnDragActionActive,
} from '../drag/return-controls';
import { _normalizeNekoIdleScreenRect } from '../idle-journey-and-presentation';
import { _setNekoIdleCat1PlaygroundBodyPosition } from '../playground/physics';
import {
    _createNekoIdleCat1PlaygroundQuestionBlockClone,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
} from '../playground/scene';
import {
    _NEKO_IDLE_CAT1_HOVER_ASSET_SLOTS,
    _getNekoIdleCat1QuestionMarkAssetUrl,
    _normalizeNekoIdleReturnTier,
} from './assets-and-sound';
import { _isNekoIdleCat1IndependentActionActive } from './runtime-gates';

export function _getNekoIdleCat1QuestionMarkLayerAssetUrl() {
    try {
        return new URL(_getNekoIdleCat1QuestionMarkAssetUrl(), window.location.href).href;
    } catch (_: any) {
        return _getNekoIdleCat1QuestionMarkAssetUrl();
    }
}

export function _getNekoIdleCat1QuestionMarkState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1QuestionMarkState) {
        button.__nekoIdleCat1QuestionMarkState = {
            active: false,
            token: 0,
            timer: 0,
            mark: null
        };
    }
    return button.__nekoIdleCat1QuestionMarkState;
}

export function _ensureNekoIdleCat1QuestionMarkElement(button?: any) {
    if (!button) return null;
    const state = _getNekoIdleCat1QuestionMarkState(button);
    if (!state) return null;
    let mark = state.mark && state.mark.isConnected ? state.mark : null;
    if (!mark) {
        mark = document.createElement('span');
        mark.className = 'neko-idle-cat1-question-mark';
        mark.setAttribute('aria-hidden', 'true');
        Object.assign(mark.style, {
            position: 'fixed',
            left: '0',
            top: '0',
            width: '72px',
            height: '72px',
            minWidth: '38px',
            minHeight: '38px',
            transform: 'translate(-50%, -100%) scale(0.96)',
            opacity: '0',
            visibility: 'hidden',
            pointerEvents: 'auto',
            cursor: 'pointer',
            zIndex: _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX,
            transition: 'opacity 180ms ease, transform 180ms ease, visibility 0s linear 180ms'
        });
        mark.addEventListener('click', (event?: any) => {
            _handleNekoIdleCat1QuestionMarkClick(button, event);
        });
        const img = document.createElement('img');
        img.className = 'neko-idle-cat1-question-mark-art';
        img.alt = '';
        img.draggable = false;
        img.src = _getNekoIdleCat1QuestionMarkAssetUrl();
        Object.assign(img.style, {
            width: '100%',
            height: '100%',
            display: 'block',
            objectFit: 'contain',
            pointerEvents: 'none',
            userSelect: 'none'
        });
        mark.appendChild(img);
        document.body.appendChild(mark);
        state.mark = mark;
    }
    const img = mark.querySelector('.neko-idle-cat1-question-mark-art');
    if (img) {
        const src = _getNekoIdleCat1QuestionMarkAssetUrl();
        if (img.getAttribute('src') !== src) img.setAttribute('src', src);
    }
    return mark;
}

export function _positionNekoIdleCat1QuestionMark(mark?: any, button?: any) {
    if (!mark || !button || typeof button.getBoundingClientRect !== 'function') return false;
    const rect = button.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return false;
    const size = Math.round(Math.max(38, Math.min(96, Math.max(rect.width, rect.height) * 0.42)));
    const left = Math.round(rect.left + rect.width * 0.52);
    const top = Math.round(rect.top + rect.height * 0.08);
    mark.style.width = `${size}px`;
    mark.style.height = `${size}px`;
    mark.style.left = `${left}px`;
    mark.style.top = `${top}px`;
    return true;
}

export function _getNekoIdleCat1QuestionMarkScreenRect(mark?: any) {
    if (!mark) return null;
    const styleLeft = parseFloat(mark.style.left);
    const styleTop = parseFloat(mark.style.top);
    const styleWidth = parseFloat(mark.style.width);
    const styleHeight = parseFloat(mark.style.height);
    if (![styleLeft, styleTop, styleWidth, styleHeight].every(Number.isFinite) ||
        styleWidth <= 0 || styleHeight <= 0) {
        return null;
    }
    const screenX = Number(window.screenX);
    const screenY = Number(window.screenY);
    const offsetX = Number.isFinite(screenX) ? screenX : 0;
    const offsetY = Number.isFinite(screenY) ? screenY : 0;
    return {
        left: Math.round(offsetX + styleLeft - styleWidth / 2),
        top: Math.round(offsetY + styleTop - styleHeight),
        width: Math.round(styleWidth),
        height: Math.round(styleHeight)
    };
}

export function _dispatchNekoIdleCat1QuestionMarkLayer(button?: any, active?: any, reason?: any) {
    const state = button && button.__nekoIdleCat1QuestionMarkState;
    const mark = state && state.mark && state.mark.isConnected ? state.mark : null;
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-question-mark-layer', {
            detail: {
                active: !!active,
                reason: reason || '',
                assetUrl: _getNekoIdleCat1QuestionMarkLayerAssetUrl(),
                screenRect: active ? _getNekoIdleCat1QuestionMarkScreenRect(mark) : null,
                visibleMs: _NEKO_IDLE_CAT1_QUESTION_MARK_VISIBLE_MS
            }
        }));
    } catch (_: any) {}
}

export function _dispatchNekoIdleCat1PlaygroundEntryRequest(_button?: any, source?: any) {
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-entry-request', {
            detail: {
                source: source || 'question-mark',
                trigger: 'cat1-question-mark',
                timestamp: Date.now()
            }
        }));
    } catch (_: any) {}
}

export function _dispatchNekoIdleCat1PlaygroundQuestionBlockClick(element?: any) {
    const rect = element && typeof element.getBoundingClientRect === 'function'
        ? element.getBoundingClientRect()
        : null;
    try {
        window.dispatchEvent(new CustomEvent(_NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_CLICK_EVENT, {
            detail: {
                source: 'cat1-playground',
                bodyId: 'question-block',
                timestamp: Date.now(),
                rect: rect ? {
                    left: rect.left,
                    top: rect.top,
                    width: rect.width,
                    height: rect.height
                } : null
            }
        }));
    } catch (_: any) {}
}

export function _restoreNekoIdleCat1PlaygroundStartPositions(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    const starts = state && state.start && state.start.bodies ? state.start.bodies : null;
    if (!state || !state.bodies || !starts) return false;
    let restored = false;
    ['cat', 'yarn', 'desktop-yarn'].forEach((id?: any) => {
        const body = state.bodies.get(id);
        const start = starts[id];
        if (!body || !start) return;
        body.vx = 0;
        body.vy = 0;
        body.dragging = false;
        body.grounded = false;
        _setNekoIdleCat1PlaygroundBodyPosition(body, start.x, start.y, { force: true });
        restored = true;
    });
    return restored;
}

export function _storeNekoIdleCat1PlaygroundQuestionBlockClone(button?: any, element?: any) {
    if (!button) return null;
    const previous = button.__nekoIdleCat1PlaygroundQuestionBlockClone;
    if (previous && previous !== element && previous.parentNode) {
        try { previous.parentNode.removeChild(previous); } catch (_: any) {}
    }
    button.__nekoIdleCat1PlaygroundQuestionBlockClone = element && element.isConnected ? element : null;
    return button.__nekoIdleCat1PlaygroundQuestionBlockClone;
}

export function _clearNekoIdleCat1PlaygroundQuestionBlockClone(button?: any) {
    _storeNekoIdleCat1PlaygroundQuestionBlockClone(button, null);
}

export function _consumeNekoIdleCat1PlaygroundQuestionBlockClone(button?: any) {
    const element = button && button.__nekoIdleCat1PlaygroundQuestionBlockClone;
    if (button) button.__nekoIdleCat1PlaygroundQuestionBlockClone = null;
    return element && element.isConnected ? element : null;
}

export function _createNekoIdleCat1PlaygroundQuestionBlockCloneFromMark(button?: any) {
    const state = button && button.__nekoIdleCat1QuestionMarkState;
    const mark = state && state.mark && state.mark.isConnected ? state.mark : null;
    if (!mark || typeof mark.getBoundingClientRect !== 'function') return null;
    return _createNekoIdleCat1PlaygroundQuestionBlockClone(mark.getBoundingClientRect(), button);
}

export function _createNekoIdleCat1PlaygroundQuestionBlockCloneFromScreenRect(screenRect?: any, button?: any) {
    const normalized = _normalizeNekoIdleScreenRect(screenRect);
    if (!normalized) return null;
    const screenLeft = Number.isFinite(Number(window.screenX)) ? Number(window.screenX) : 0;
    const screenTop = Number.isFinite(Number(window.screenY)) ? Number(window.screenY) : 0;
    return _createNekoIdleCat1PlaygroundQuestionBlockClone({
        left: normalized.left - screenLeft,
        top: normalized.top - screenTop,
        width: normalized.width,
        height: normalized.height
    }, button);
}

export function _handleNekoIdleCat1QuestionMarkClick(button?: any, event?: any) {
    if (event) {
        try { event.preventDefault(); } catch (_: any) {}
        try { event.stopPropagation(); } catch (_: any) {}
    }
    _storeNekoIdleCat1PlaygroundQuestionBlockClone(
        button,
        _createNekoIdleCat1PlaygroundQuestionBlockCloneFromMark(button)
    );
    _clearNekoIdleCat1QuestionMark(button);
    _dispatchNekoIdleCat1PlaygroundEntryRequest(button, 'question-mark');
}

export function _clearNekoIdleCat1QuestionMark(button?: any) {
    const state = button && button.__nekoIdleCat1QuestionMarkState;
    if (!state) return;
    state.token += 1;
    state.active = false;
    if (state.timer) {
        clearTimeout(state.timer);
        state.timer = 0;
    }
    const mark = state.mark;
    _dispatchNekoIdleCat1QuestionMarkLayer(button, false, 'clear');
    if (mark) {
        mark.style.opacity = '0';
        mark.style.visibility = 'hidden';
        mark.style.transform = 'translate(-50%, -100%) scale(0.96)';
        mark.style.transition = 'opacity 180ms ease, transform 180ms ease, visibility 0s linear 180ms';
        if (mark.parentNode) {
            mark.parentNode.removeChild(mark);
        }
    }
    state.mark = null;
}

export function _showNekoIdleCat1QuestionMark(button?: any) {
    if (!button) return false;
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return false;
    const state = _getNekoIdleCat1QuestionMarkState(button);
    const mark = _ensureNekoIdleCat1QuestionMarkElement(button);
    if (!state || !mark) return false;
    if (!_positionNekoIdleCat1QuestionMark(mark, button)) {
        state.token += 1;
        state.active = false;
        if (state.timer) {
            clearTimeout(state.timer);
            state.timer = 0;
        }
        if (mark.parentNode) {
            mark.parentNode.removeChild(mark);
        }
        state.mark = null;
        return false;
    }
    if (state.timer) {
        clearTimeout(state.timer);
        state.timer = 0;
    }
    state.active = true;
    state.token += 1;
    const token = state.token;
    mark.style.transition = 'opacity 180ms ease, transform 180ms ease, visibility 0s';
    mark.style.transform = 'translate(-50%, -100%) scale(1)';
    if (!window.__NEKO_MULTI_WINDOW__) {
        mark.style.visibility = 'visible';
        mark.style.opacity = '1';
    } else {
        mark.style.visibility = 'hidden';
        mark.style.opacity = '0';
    }
    _dispatchNekoIdleCat1QuestionMarkLayer(button, true, 'show');
    state.timer = setTimeout(() => {
        const latestState = button.__nekoIdleCat1QuestionMarkState;
        if (!latestState || !latestState.active || latestState.token !== token) return;
        _clearNekoIdleCat1QuestionMark(button);
    }, _NEKO_IDLE_CAT1_QUESTION_MARK_VISIBLE_MS);
    return true;
}

export function _resetNekoIdleCat1QuestionMarkKeyboardProgress() {
    _nekoIdleCat1QuestionMarkKeyboardState.progress = 0;
}

export function _isNekoIdleCat1QuestionMarkKeyboardEditableTarget(target?: any) {
    if (!target || typeof Element === 'undefined' || !(target instanceof Element)) return false;
    if ((target as HTMLElement).isContentEditable) return true;
    return !!(typeof target.closest === 'function' &&
        target.closest('input, textarea, select, [contenteditable="true"], [contenteditable="plaintext-only"]'));
}

export function _normalizeNekoIdleCat1QuestionMarkKeyboardKey(event?: any) {
    if (!event) return '';
    const code = typeof event.code === 'string' ? event.code : '';
    if (code === 'ArrowUp' ||
        code === 'ArrowDown' ||
        code === 'ArrowLeft' ||
        code === 'ArrowRight' ||
        code === 'KeyA' ||
        code === 'KeyB') {
        return code;
    }

    const key = typeof event.key === 'string' ? event.key : '';
    if (key === 'ArrowUp' || key === 'Up') return 'ArrowUp';
    if (key === 'ArrowDown' || key === 'Down') return 'ArrowDown';
    if (key === 'ArrowLeft' || key === 'Left') return 'ArrowLeft';
    if (key === 'ArrowRight' || key === 'Right') return 'ArrowRight';
    const lowerKey = key.toLowerCase();
    if (lowerKey === 'a') return 'KeyA';
    if (lowerKey === 'b') return 'KeyB';
    return '';
}

export function _handleNekoIdleCat1QuestionMarkKeyboardEvent(event?: any) {
    const state = _nekoIdleCat1QuestionMarkKeyboardState;
    if (!state.button) return false;
    if (_isNekoIdleCat1QuestionMarkKeyboardEditableTarget(event && event.target)) return false;

    const normalizedKey = _normalizeNekoIdleCat1QuestionMarkKeyboardKey(event);
    if (!normalizedKey) return false;

    const expectedKey = _NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE[state.progress];
    if (normalizedKey !== expectedKey) {
        state.progress = normalizedKey === _NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE[0] ? 1 : 0;
        return false;
    }

    state.progress += 1;
    if (state.progress < _NEKO_IDLE_CAT1_QUESTION_MARK_KEY_SEQUENCE.length) return false;

    _resetNekoIdleCat1QuestionMarkKeyboardProgress();
    return _showNekoIdleCat1QuestionMark(state.button);
}

export function _setNekoIdleCat1QuestionMarkKeyboardTarget(button?: any) {
    const state = _nekoIdleCat1QuestionMarkKeyboardState;
    if (button && state.button === button && state.listening) return;

    state.button = button || null;
    _resetNekoIdleCat1QuestionMarkKeyboardProgress();

    if (state.button) {
        if (!state.listening) {
            document.addEventListener('keydown', _handleNekoIdleCat1QuestionMarkKeyboardEvent, true);
            state.listening = true;
        }
        return;
    }

    if (state.listening) {
        document.removeEventListener('keydown', _handleNekoIdleCat1QuestionMarkKeyboardEvent, true);
        state.listening = false;
    }
}

export function _normalizeNekoIdleCat1QuestionMarkKeyboardAssetPath(src?: any) {
    if (!src) return '';
    try {
        return new URL(src, window.location.href).pathname;
    } catch (_: any) {
        return String(src).split(/[?#]/)[0];
    }
}

export function _isNekoIdleCat1QuestionMarkKeyboardDefaultAsset(src?: any) {
    const base = window.NekoCatResourceRegistry?.getStatePoseBaseUrl?.(src);
    const normalizedPath = _normalizeNekoIdleCat1QuestionMarkKeyboardAssetPath(base || src);
    if (!normalizedPath) return false;
    return normalizedPath === _normalizeNekoIdleCat1QuestionMarkKeyboardAssetPath(_getNekoCatAppearanceUrl('idle.cat1', { random: false })) ||
        _NEKO_IDLE_CAT1_HOVER_ASSET_SLOTS.some((slot?: any) => normalizedPath ===
            _normalizeNekoIdleCat1QuestionMarkKeyboardAssetPath(_getNekoCatAppearanceUrl(slot, { random: false })));
}

export function _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button?: any) {
    if (!button) {
        _setNekoIdleCat1QuestionMarkKeyboardTarget(null);
        return;
    }
    const art = button.querySelector('.neko-idle-return-art');
    if (!art) {
        if (_nekoIdleCat1QuestionMarkKeyboardState.button === button) {
            _setNekoIdleCat1QuestionMarkKeyboardTarget(null);
        }
        return;
    }
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    const src = art.getAttribute('src') || '';
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt(art, tier, src);
}

export function _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt(art?: any, tier?: any, src?: any) {
    const button = _getNekoIdleReturnButtonFromArt(art);
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const enabled = !!(button &&
        normalizedTier === _NEKO_IDLE_TIER_CAT1 &&
        _isNekoIdleCat1QuestionMarkKeyboardDefaultAsset(src) &&
        !_isNekoIdleReturnDragActionActive(button) &&
        !_isNekoIdleCat1IndependentActionActive(button) &&
        !_isNekoIdleCat1PlaygroundEntryOrDropActive(button) &&
        !_isNekoIdleCat1EdgePeekActive(button));

    if (enabled) {
        _setNekoIdleCat1QuestionMarkKeyboardTarget(button);
        return;
    }
    if (_nekoIdleCat1QuestionMarkKeyboardState.button === button || !button) {
        _setNekoIdleCat1QuestionMarkKeyboardTarget(null);
    }
}
