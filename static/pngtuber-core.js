(function () {
    'use strict';

    const DEFAULT_PLACEHOLDER = '/static/icons/default_character_card.png';
    const IMAGE_KEYS = ['idle_image', 'talking_image', 'drag_image', 'click_image', 'happy_image', 'sad_image', 'angry_image', 'surprised_image'];
    const EMOTION_IMAGE_KEYS = {
        happy: 'happy_image',
        sad: 'sad_image',
        angry: 'angry_image',
        surprised: 'surprised_image'
    };
    const CLEAR_EMOTIONS = new Set(['neutral', 'idle', 'default', 'none', 'clear', '']);
    const DEFAULT_EMOTION_DURATION_MS = 5000;
    const DEFAULT_CLICK_DURATION_MS = 600;
    const SCALE_MIN = 0.1;
    const SCALE_MAX = 5;
    const REMIX_FRAME_SPEED_MULTIPLIER = 4;
    const REMIX_EYE_POINTER_FOLLOW_MULTIPLIER = 6.5;
    const REMIX_BLINK_POINTER_FOLLOW_MULTIPLIER = 3.0;
    const REMIX_EYE_POINTER_DELAY_MULTIPLIER = 0.55;
    const REMIX_BLINK_POINTER_DELAY_MULTIPLIER = 0.8;
    const REMIX_EYE_TARGET_FOLLOW_MULTIPLIER = 1.55;
    const REMIX_BLINK_TARGET_FOLLOW_MULTIPLIER = 1.15;
    const REMIX_LAYERED_CANVAS_PADDING_RATIO = 0.12;
    const REMIX_LAYERED_CANVAS_PADDING_MIN = 48;
    const REMIX_LAYERED_CANVAS_PADDING_MAX = 160;
    const PNGTUBER_LAYERED_CANVAS_MAX_RENDER_EDGE = 1024;
    const PNGTUBER_EDGE_SNAP_MIN_VISIBLE_PX = 200;
    const PNGTUBER_EDGE_SNAP_DURATION_MS = 260;
    const PNGTUBER_DISPLAY_RESIZE_SETTLE_MS = 120;
    const REMIX_MESH_DEFORM_STRENGTH = 0.28;
    const PNGTUBER_PLUS_VISIBLE_VALUES = new Set([0, 10, 20, 30, 1, 21, 12, 32, 3, 13, 4, 15, 26, 36, 27, 38]);
    // 空闲低频驱动（对齐 live2d-core.js round-2 模式）：呼吸是 0.32Hz 正弦、
    // 峰值速度 ~2.6px/s，20fps 与满帧视觉无差；动画循环空闲态压到 30fps
    // （弹簧物理 dt 33ms 在各处 0.05s clamp 之内），活动时仍走 rAF 满帧。
    const PNGTUBER_BREATHING_IDLE_FPS = 20;
    const PNGTUBER_ANIMATION_IDLE_FPS = 30;
    const PNGTUBER_FULL_RATE_HOLD_MS = 900;
    let pngtuberLoadSequence = 0;

    function clampNumber(value, min, max, fallback) {
        const parsed = Number(value);
        if (!Number.isFinite(parsed)) return fallback;
        return Math.max(min, Math.min(max, parsed));
    }

    function sanitizePath(value) {
        const raw = String(value || '').trim();
        if (!raw || raw === 'undefined' || raw === 'null') return '';
        return raw.replace(/\\/g, '/');
    }

    function normalizeImagePath(value) {
        const path = sanitizePath(value);
        if (!path) return '';
        if (/^https?:\/\//i.test(path) || path.startsWith('/')) return path;
        return path;
    }

    function normalizeAssetPath(value) {
        const path = sanitizePath(value);
        if (!path) return '';
        if (/^https?:\/\//i.test(path) || path.startsWith('/')) return path;
        return path;
    }

    function assignImageSource(image, src) {
        if (!image) return;
        if (/^(?:https?:)?\/\//i.test(String(src || ''))) {
            image.crossOrigin = 'anonymous';
        } else {
            image.removeAttribute?.('crossorigin');
        }
        image.src = src;
    }

    function isPNGTuberPlusLayerVisible(showTalk, showBlink, speaking, blinking) {
        const value = (Number(showTalk) || 0)
            + ((Number(showBlink) || 0) * 3)
            + (speaking ? 10 : 0)
            + (blinking ? 20 : 0);
        return PNGTUBER_PLUS_VISIBLE_VALUES.has(value);
    }

    function resolveSiblingAsset(baseUrl, value) {
        const path = sanitizePath(value);
        if (!path) return '';
        if (/^https?:\/\//i.test(path) || path.startsWith('/')) return path;
        const base = sanitizePath(baseUrl).split('/').slice(0, -1).join('/');
        return base ? `${base}/${path}` : path;
    }

    function loadImageElement(src) {
        return new Promise((resolve, reject) => {
            const img = new Image();
            img.onload = () => resolve(img);
            img.onerror = reject;
            assignImageSource(img, src);
        });
    }

    async function loadReviewedImageElement(src) {
        let timer;
        const timeout = new Promise((_, reject) => {
            timer = setTimeout(() => reject(new Error('reviewed image load/decode timed out')), 15000);
        });
        const decoded = loadImageElement(src).then(async image => {
            if (typeof image.decode === 'function') await image.decode();
            return image;
        });
        try { return await Promise.race([decoded, timeout]); }
        finally { clearTimeout(timer); }
    }

    function isModelManagerPage() {
        return window.location.pathname.includes('model_manager')
            || document.body?.classList.contains('model-manager-page')
            || document.getElementById('vrm-model-select') !== null;
    }

    function isPngtuberMobileWebPage() {
        if (isModelManagerPage()) return false;
        if (document.body?.classList.contains('electron-chat-window')) return false;
        if (window.__NEKO_IS_ELECTRON_PET__) return false;
        if (typeof window.isMobileWidth === 'function') return window.isMobileWidth();
        return window.innerWidth <= 768;
    }

    function canInteractWithAvatar() {
        if (isModelManagerPage()) return true;
        return (window.lanlan_config?.model_type || '').toLowerCase() === 'pngtuber';
    }

    function normalizeConfig(config) {
        const source = config && typeof config === 'object' ? config : {};
        const normalized = Object.assign({}, source);
        IMAGE_KEYS.forEach((key) => {
            normalized[key] = normalizeImagePath(source[key]);
        });
        normalized.idle_image = normalized.idle_image || DEFAULT_PLACEHOLDER;
        normalized.talking_image = normalized.talking_image || normalized.idle_image;
        normalized.drag_image = normalized.drag_image || normalized.idle_image;
        normalized.click_image = normalized.click_image || normalized.talking_image;
        normalized.scale = clampNumber(source.scale, SCALE_MIN, SCALE_MAX, 1);
        normalized.offset_x = Number.isFinite(Number(source.offset_x)) ? Number(source.offset_x) : 0;
        normalized.offset_y = Number.isFinite(Number(source.offset_y)) ? Number(source.offset_y) : 0;
        normalized.mobile_scale = clampNumber(source.mobile_scale, SCALE_MIN, SCALE_MAX, Math.min(normalized.scale, 1));
        normalized.mobile_offset_x = Number.isFinite(Number(source.mobile_offset_x)) ? Number(source.mobile_offset_x) : 0;
        normalized.mobile_offset_y = Number.isFinite(Number(source.mobile_offset_y)) ? Number(source.mobile_offset_y) : 0;
        const sourceAnchor = String(source.position_anchor || '').toLowerCase();
        normalized.position_anchor = (sourceAnchor === 'center' || sourceAnchor === 'bottom_right')
            ? sourceAnchor
            : ((normalized.offset_x || normalized.offset_y || normalized.mobile_offset_x || normalized.mobile_offset_y) ? 'bottom_right' : 'center');
        normalized.mirror = !!source.mirror;
        normalized.adapter = sanitizePath(source.adapter);
        const layeredMetadata = normalizeAssetPath(source.layered_metadata || source.metadata);
        normalized.layered_metadata = resolveSiblingAsset(normalized.idle_image, layeredMetadata);
        normalized.source_format = sanitizePath(source.source_format || source.source_type);
        return normalized;
    }

    class PNGTuberManager {
        constructor(containerId = 'pngtuber-container') {
            this.containerId = containerId;
            this.container = null;
            this.image = null;
            this.imageElement = null;
            this.canvasElement = null;
            this.config = normalizeConfig({});
            this.layeredMetadata = null;
            this.layeredImages = new Map();
            this._fallbackLayersBySpriteId = new Map();
            this._fallbackLayersBySpriteIdSource = null;
            this.layeredBlinking = false;
            this.layeredAssetVisibility = new Map();
            this.layeredAssetActionActive = false;
            this.layeredBlinkTimer = null;
            this.layeredBlinkEndTimer = null;
            this.layeredStateIndex = 0;
            // 说话优先时被延后的情绪：话说完再补上（不是丢弃，也不是插进来）
            this.pendingEmotion = null;
            this.activeLayeredEmotionIndex = null;
            // 瞬时状态槽（说话/拖动/点击）随包一起重来，别把上一个模型的槽带到新模型上
            this.resetLayeredTransientSlots();
            this.layeredStateReturnTimer = null;
            this.layeredToggleVisibility = new Map();
            this.layeredLayerById = new Map();
            this.layeredAnimationFrame = null;
            this.layeredAnimationStart = 0;
            this._idleTickMode = false;
            this._idleTickFps = null;
            this._layeredAnimationTick = null;
            this._layeredAnimationTickFps = null;
            this._layeredBreathingTick = null;
            this._layeredBreathingTickFps = null;
            this._lastLayeredRenderTime = 0;
            this._nextLayeredRenderTime = 0;
            this.layeredCanvasPadding = 0;
            this.layeredCanvasLogicalWidth = 1;
            this.layeredCanvasLogicalHeight = 1;
            this.layeredCanvasScaleX = 1;
            this.layeredCanvasScaleY = 1;
            this.layeredBreathingFrame = null;
            this.layeredBreathingStart = 0;
            this.layeredPhysicsByLayer = new Map();
            this.remixModelMotionState = null;
            this.layeredDragVelocity = { x: 0, y: 0, at: 0 };
            this.layeredPointer = { x: 0, y: 0, targetX: 0, targetY: 0, active: false, at: 0, lastTime: 0 };
            this._boundLayeredHotkey = (event) => this.handleLayeredHotkey(event);
            this._boundLayeredPlayEvent = (event) => this.handleLayeredPlayEvent(event);
            this._boundLayeredPointerMove = (event) => this.handleLayeredPointerMove(event);
            this._layeredHotkeysAttached = false;
            this._layeredPlayEventAttached = false;
            this._layeredPointerAttached = false;
            this.state = 'idle';
            this.currentEmotion = null;
            this.emotionImage = '';
            this.emotionTimer = null;
            this.returnIdleTimer = null;
            this.isSpeaking = false;
            this.speakingMouthTimer = null;
            this.speakingMouthOpen = false;
            this.speakingBounceFrame = null;
            this.speakingBounceStart = 0;
            this.speakingBounceDuration = 0;
            this.speakingBounceAmplitude = 0;
            this.speakingBounceSquish = 0;
            this.lastSpeakingBounceAt = 0;
            this.lipSyncFrame = null;
            this.lipSyncMouthOpen = 0;
            this.lipSyncMouthState = false;
            this.lipSyncLastStateChangeAt = 0;
            this.lipSyncNextPulseAt = 0;
            this.lipSyncPulseCloseAt = 0;
            this.talkingHopFrame = null;
            this.talkingHopStart = 0;
            this.talkingHopAmplitude = 0;
            this.talkingHopPeriodMs = 0;
            this.lastOverlayPositionUpdateAt = 0;
            this.lastAnimationTransformAt = 0;
            this.clickTimer = null;
            this._suppressNextClick = false;
            this._boundSpeechStart = () => this.setSpeaking(true);
            this._boundSpeechEnd = () => this.setSpeaking(false);
            this._listenersAttached = false;
            this._dragListenersAttached = false;
            this._dragState = null;
            this._dragSequence = 0;
            this._isDraggingModel = false;
            this.isDragging = false;
            this._edgeSnapAnimationFrame = null;
            this._edgeSnapResolve = null;
            this._saveInFlight = null;
            this._lastSavedPositionKey = '';
            this._saveTimer = null;
            this._touchZoomState = null;
            this.isLocked = false;
            this._lockIconElement = null;
            this._mouseTrackingEnabled = window.mouseTrackingEnabled !== false;
            this._pngtuberFloatingControlsVisible = true;
            this._pngtuberControlsHover = false;
            this._pngtuberHideButtonsTimer = null;
            this._pngtuberPointerEvaluateFrame = null;
            this._lastPngtuberPointerX = null;
            this._lastPngtuberPointerY = null;
            this._renderingPaused = false;
            this._loadGeneration = 0;
            this._latestLifecycleLoadToken = 0;
            this._inFlightLoadGeneration = 0;
        }

        setMouseTrackingEnabled(enabled) {
            this._mouseTrackingEnabled = enabled !== false;
            window.mouseTrackingEnabled = this._mouseTrackingEnabled;
            if (this._mouseTrackingEnabled) {
                this.attachLayeredPointerTracking();
            } else {
                this.detachLayeredPointerTracking();
                // Dragging clears active but leaves the last sampled gaze.
                const recenter = this.layeredPointer.active || this.layeredPointer.clientX != null;
                this.resetLayeredPointerTracking();
                this.refreshLayeredWorkPose(recenter);
            }
        }

        isMouseTrackingEnabled() {
            return this._mouseTrackingEnabled !== false;
        }

        resetLayeredPointerTracking() {
            this.layeredPointer = { x: 0, y: 0, targetX: 0, targetY: 0, active: false, at: 0, lastTime: 0 };
        }

        ensureContainer() {
            let container = document.getElementById(this.containerId);
            if (!container) {
                container = document.createElement('div');
                container.id = this.containerId;
                document.body.appendChild(container);
            }
            let image = container.querySelector('img.pngtuber-image');
            if (!image) {
                image = document.createElement('img');
                image.className = 'pngtuber-image';
                image.alt = 'PNGTuber avatar';
                image.draggable = false;
                container.appendChild(image);
            }
            let canvas = container.querySelector('canvas.pngtuber-layered-canvas');
            if (!canvas) {
                canvas = document.createElement('canvas');
                canvas.className = 'pngtuber-image pngtuber-layered-canvas';
                canvas.setAttribute('aria-label', 'PNGTuber layered avatar');
                container.appendChild(canvas);
            }
            this.container = container;
            this.imageElement = image;
            this.canvasElement = canvas;
            this.image = this.isLayeredActive() ? canvas : image;
            image.style.display = this.isLayeredActive() ? 'none' : '';
            canvas.style.display = this.isLayeredActive() ? '' : 'none';
            return container;
        }

        isLayeredConfigured() {
            return this.config.adapter === 'layered_canvas_v1' && !!this.config.layered_metadata;
        }

        isLayeredActive() {
            return this.isLayeredConfigured() && !!this.layeredMetadata && this.layeredImages.size > 0;
        }

        attachDragListeners() {
            this.ensureContainer();
            if (this._dragListenersAttached || !this.image) return;
            this._boundDragStart = (event) => this.startDrag(event);
            this._boundDragMove = (event) => this.moveDrag(event);
            this._boundDragEnd = (event) => this.endDrag(event);
            this._boundClick = (event) => this.handleClick(event);
            this._boundWheelZoom = (event) => this.handleWheelZoom(event);
            this._boundTouchStart = (event) => this.startTouchZoom(event);
            this._boundTouchMove = (event) => this.moveTouchZoom(event);
            this._boundTouchEnd = () => this.endTouchZoom();
            this.image.addEventListener('pointerdown', this._boundDragStart);
            this.image.addEventListener('click', this._boundClick);
            this.image.addEventListener('wheel', this._boundWheelZoom, { passive: false });
            this.image.addEventListener('touchstart', this._boundTouchStart, { passive: false });
            this.image.addEventListener('touchmove', this._boundTouchMove, { passive: false });
            this.image.addEventListener('touchend', this._boundTouchEnd, { passive: false });
            this.image.addEventListener('touchcancel', this._boundTouchEnd, { passive: false });
            window.addEventListener('pointermove', this._boundDragMove);
            window.addEventListener('pointerup', this._boundDragEnd);
            window.addEventListener('pointercancel', this._boundDragEnd);
            this._dragListenersAttached = true;
        }

        detachDragListeners() {
            if (!this._dragListenersAttached) return;
            if (this.image && this._boundDragStart) {
                this.image.removeEventListener('pointerdown', this._boundDragStart);
                this.image.removeEventListener('click', this._boundClick);
                this.image.removeEventListener('wheel', this._boundWheelZoom);
                this.image.removeEventListener('touchstart', this._boundTouchStart);
                this.image.removeEventListener('touchmove', this._boundTouchMove);
                this.image.removeEventListener('touchend', this._boundTouchEnd);
                this.image.removeEventListener('touchcancel', this._boundTouchEnd);
            }
            window.removeEventListener('pointermove', this._boundDragMove);
            window.removeEventListener('pointerup', this._boundDragEnd);
            window.removeEventListener('pointercancel', this._boundDragEnd);
            this._dragListenersAttached = false;
            this.releaseReviewedDrag(this._dragState);
            this.releaseReviewedDrag(this._touchZoomState);
            this._dragState = null;
            this._dragSequence += 1;
            this.cancelEdgeSnapAnimation();
            this._touchZoomState = null;
            this.setModelDraggingState(false);
        }

        attachSpeechListeners() {
            if (this._listenersAttached) return;
            [
                'neko-assistant-speech-start',
                'neko-tts-playback-start',
                'neko-audio-playback-start',
                'assistant-speech-start'
            ].forEach((name) => window.addEventListener(name, this._boundSpeechStart));
            [
                'neko-assistant-speech-end',
                'neko-assistant-speech-cancel',
                'neko-tts-playback-end',
                'neko-audio-playback-end',
                'assistant-speech-end'
            ].forEach((name) => window.addEventListener(name, this._boundSpeechEnd));
            this._listenersAttached = true;
        }

        detachSpeechListeners() {
            if (!this._listenersAttached) return;
            [
                'neko-assistant-speech-start',
                'neko-tts-playback-start',
                'neko-audio-playback-start',
                'assistant-speech-start'
            ].forEach((name) => window.removeEventListener(name, this._boundSpeechStart));
            [
                'neko-assistant-speech-end',
                'neko-assistant-speech-cancel',
                'neko-tts-playback-end',
                'neko-audio-playback-end',
                'assistant-speech-end'
            ].forEach((name) => window.removeEventListener(name, this._boundSpeechEnd));
            this._listenersAttached = false;
        }

        preloadImages() {
            const seen = new Set();
            IMAGE_KEYS.forEach((key) => {
                const src = this.config[key];
                if (!src || seen.has(src)) return;
                seen.add(src);
                const img = new Image();
                assignImageSource(img, src);
            });
        }

        clearLayeredTimers() {
            this.stopLayeredAnimationLoop();
            this.stopLayeredBreathingLoop();
            if (this.layeredBlinkTimer) {
                clearTimeout(this.layeredBlinkTimer);
                this.layeredBlinkTimer = null;
            }
            if (this.layeredBlinkEndTimer) {
                clearTimeout(this.layeredBlinkEndTimer);
                this.layeredBlinkEndTimer = null;
            }
            if (this.layeredStateReturnTimer) {
                clearTimeout(this.layeredStateReturnTimer);
                this.layeredStateReturnTimer = null;
            }
            this.layeredBlinking = false;
        }

        freezeReviewedBodyClock() {
            if (this.hasReviewedActions() && this.layeredAnimationStart && this._reviewedBodyFrozenAt == null) {
                this._reviewedBodyFrozenAt = performance.now();
            }
        }

        thawReviewedBodyClock() {
            if (this._reviewedBodyFrozenAt == null || this._renderingPaused || this._reviewedHidden) return;
            const frozenMs = Math.max(0, performance.now() - this._reviewedBodyFrozenAt);
            if (this.layeredAnimationStart) this.layeredAnimationStart += frozenMs;
            this._reviewedBodyFrozenAt = null;
        }

        settleReviewedHiddenTime() {
            const hiddenAt = this._reviewedHiddenAt;
            this._reviewedHiddenAt = null;
            if (hiddenAt == null || !this.hasReviewedActions()) return;
            const hiddenMs = Math.max(0, performance.now() - hiddenAt);
            if (this._reviewedReturnDeadline != null) this._reviewedReturnDeadline += hiddenMs;
            if (this._reviewedSlotHomePolicy?.metadata === this.layeredMetadata && this._reviewedSlotHomePolicy.deadline != null) this._reviewedSlotHomePolicy.deadline += hiddenMs;
        }

        pauseRendering() {
            this.freezeReviewedBodyClock();
            // Extend deadlines only for hidden time before rendering was paused.
            this.settleReviewedHiddenTime();
            this._renderingPaused = true;
            const queued = this.hasReviewedActions() ? this._reviewedQueued : null;
            const recovery = this.hasReviewedActions() ? this._reviewedRecovery : null;
            this.cancelReviewedRequests();
            // Keep accepted queued work and idle recovery; invalidate in-flight requests.
            this._reviewedQueued = queued;
            this._reviewedRecovery = recovery;
            this.clearLayeredTimers();
            if (this.speakingMouthTimer) {
                clearTimeout(this.speakingMouthTimer);
                this.speakingMouthTimer = null;
            }
            if (this.returnIdleTimer) {
                clearTimeout(this.returnIdleTimer);
                this.returnIdleTimer = null;
            }
            if (this.clickTimer) {
                clearTimeout(this.clickTimer);
                this.clickTimer = null;
            }
            this._interactiveBoostUntil = 0;
            if (this._interactiveBoostRestoreTimer) {
                clearTimeout(this._interactiveBoostRestoreTimer);
                this._interactiveBoostRestoreTimer = null;
            }
            this.clearLayeredTransientSlot('click');
            if (typeof this.lipSyncFrame === 'function') {
                try { this.lipSyncFrame(); } catch (_) {}
                this.lipSyncFrame = null;
            } else if (this.lipSyncFrame) {
                cancelAnimationFrame(this.lipSyncFrame);
                this.lipSyncFrame = null;
            }
            this.lipSyncMouthOpen = 0;
            this.lipSyncMouthState = false;
            this.lipSyncLastStateChangeAt = 0;
            this.lipSyncNextPulseAt = 0;
            this.lipSyncPulseCloseAt = 0;
            this.speakingMouthOpen = false;
            this.stopTalkingHopAnimation();
            this.stopSpeakingBounceAnimation();
        }

        resumeRendering() {
            if (!this._renderingPaused) return;
            this._renderingPaused = false;
            if (this._reviewedHidden && this.hasReviewedActions()) this._reviewedHiddenAt = performance.now();
            this.thawReviewedBodyClock();
            const container = this.container || document.getElementById(this.containerId);
            if (!container || container.style.display === 'none' ||
                (container.classList && container.classList.contains('hidden'))) {
                return;
            }
            // Static PNGs have no frame loop to flush motion cleared while paused.
            this.applyTransform();
            this.flushReviewedSlotSync();
            this.flushReviewedEmotionClear();
            if (this.pendingEmotion?.metadata && !this.isSpeaking) this.flushPendingEmotion();
            if (this.isLayeredActive()) {
                if (!this.layeredBlinkTimer && !this.layeredBlinkEndTimer) {
                    this.startLayeredBlinkLoop();
                }
                this.scheduleReviewedReturn();
                this.drawLayeredState(this.state || 'idle');
                this.startLayeredAnimationLoop({ preserveTimeline: true });
            }
            if (this.isSpeaking) {
                this.startSpeakingMouthAnimation();
            }
        }

        stopLayeredAnimationLoop() {
            if (this.layeredAnimationFrame) {
                if (this._layeredAnimationDriveMode === 'timer') {
                    clearTimeout(this.layeredAnimationFrame);
                } else {
                    cancelAnimationFrame(this.layeredAnimationFrame);
                }
                this.layeredAnimationFrame = null;
            }
            this._layeredAnimationDriveMode = null;
            this._layeredAnimationTick = null;
            this._layeredAnimationTickFps = null;
            this._lastLayeredRenderTime = 0;
            this._nextLayeredRenderTime = 0;
            this._syncIdleTickStateFromLoops();
        }

        attachLayeredHotkeys() {
            if (this._layeredHotkeysAttached || !this.isLayeredActive()) return;
            const toggles = this.layeredToggleEntries();
            if (toggles.length === 0
                && this.getLayeredStateCount() <= 1 && !this.hasLayeredAssetActions()) return;
            window.addEventListener('keydown', this._boundLayeredHotkey, true);
            this._layeredHotkeysAttached = true;
        }

        detachLayeredHotkeys() {
            if (!this._layeredHotkeysAttached) return;
            window.removeEventListener('keydown', this._boundLayeredHotkey, true);
            this._layeredHotkeysAttached = false;
        }

        attachLayeredPlayEvent() {
            if (this._layeredPlayEventAttached || !this.isLayeredActive()) return;
            window.addEventListener('pngtuber-play-animation', this._boundLayeredPlayEvent);
            this._layeredPlayEventAttached = true;
        }

        detachLayeredPlayEvent() {
            if (!this._layeredPlayEventAttached) return;
            window.removeEventListener('pngtuber-play-animation', this._boundLayeredPlayEvent);
            this._layeredPlayEventAttached = false;
        }

        attachLayeredPointerTracking() {
            if (this._layeredPointerAttached || !this.isMouseTrackingEnabled() || !this.isLayeredActive() || !this.hasLayeredPointerTracking()) return;
            const eventName = window.PointerEvent ? 'pointermove' : 'mousemove';
            window.addEventListener(eventName, this._boundLayeredPointerMove, { passive: true });
            this._layeredPointerAttached = true;
            this._layeredPointerEventName = eventName;
        }

        detachLayeredPointerTracking() {
            if (!this._layeredPointerAttached) return;
            window.removeEventListener(this._layeredPointerEventName || 'pointermove', this._boundLayeredPointerMove);
            this._layeredPointerAttached = false;
            this._layeredPointerEventName = '';
        }

        handleLayeredPointerMove(event) {
            if (!this.isMouseTrackingEnabled()) return;
            if (!this.isLayeredActive() || !this.canvasElement || typeof this.canvasElement.getBoundingClientRect !== 'function') return;
            if (this._dragState || this._touchZoomState) {
                this.layeredPointer.active = false;
                return;
            }
            const rect = this.canvasElement.getBoundingClientRect();
            if (!rect.width || !rect.height) return;
            const targetX = Math.max(-1, Math.min(1, ((event.clientX - (rect.left + rect.width / 2)) / (rect.width / 2))));
            const targetY = Math.max(-1, Math.min(1, ((event.clientY - (rect.top + rect.height / 2)) / (rect.height / 2))));
            // 桌面壳穿透态会定时派发坐标不变的合成 pointermove：只有坐标或归一化目标真的变了才续命升帧
            if (this.layeredPointer.active
                && this.layeredPointer.clientX === event.clientX
                && this.layeredPointer.clientY === event.clientY
                && Math.abs(targetX - (Number(this.layeredPointer.targetX) || 0)) < 0.0001
                && Math.abs(targetY - (Number(this.layeredPointer.targetY) || 0)) < 0.0001) {
                this.refreshLayeredWorkPose();
                return;
            }
            this.layeredPointer.targetX = targetX;
            this.layeredPointer.targetY = targetY;
            this.layeredPointer.clientX = event.clientX;
            this.layeredPointer.clientY = event.clientY;
            this.layeredPointer.active = true;
            this.layeredPointer.at = performance.now();
            // Distinct positions outside the canvas can clamp to the same
            // target, even though their distances from each layer differ.
            this.refreshLayeredWorkPose(true);
        }

        layeredWorkPoseChanged(pose) {
            return pose?.x !== this._layeredWorkPose?.x || pose?.y !== this._layeredWorkPose?.y;
        }

        refreshLayeredWorkPose(pointerChanged = false) {
            if (this._renderingPaused || this._reviewedHidden || this._trackedPlayback
                || (this.layeredPointer?.dirty && this._layeredAnimationTick)) return;
            const pose = window.AvatarRuntimeHost?.getWorkPose?.(this);
            if (!this.layeredWorkPoseChanged(pose) && (!pointerChanged || pose)) return;
            if (!this.isLayeredActive() || this.isLayeredPlusModel()) return;
            // An attached pointer listener already established this capability.
            if (!this._layeredPointerAttached && !this.hasLayeredPointerTracking()) return;
            // Wake the ordinary loop for one draw, then let interpolation
            // decide whether another frame is needed.
            this.layeredPointer.dirty = true;
            if (!this._layeredAnimationTick) this.startLayeredAnimationLoop({ preserveTimeline: true });
        }

        handleLayeredPlayEvent(event) {
            const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
            const target = detail.animation ?? detail.state ?? detail.index ?? detail.key;
            this.playLayeredAnimation(target, {
                returnToDefaultAfterMs: detail.returnToDefaultAfterMs,
                source: 'event'
            });
        }

        getLayeredStateCount() {
            if (!this.layeredMetadata) return 1;
            return Math.max(1, Number(this.layeredMetadata.state_count) || 1);
        }

        normalizeLayeredTargetName(value) {
            return String(value ?? '').trim().toLowerCase().replace(/[\s_-]+/g, '');
        }

        layeredStateCatalog() {
            const catalog = this.layeredMetadata && this.layeredMetadata.state_catalog;
            return Array.isArray(catalog) ? catalog : [];
        }

        resolveLayeredAnimationTarget(target) {
            const stateCount = this.getLayeredStateCount();
            if (typeof target === 'number' && Number.isFinite(target)) {
                const numeric = Math.trunc(target);
                return numeric >= 1 ? Math.min(stateCount - 1, numeric - 1) : 0;
            }
            const text = String(target ?? '').trim();
            if (!text) return 0;
            if (/^\d+$/.test(text)) {
                const numeric = Number(text);
                return numeric >= 1 ? Math.min(stateCount - 1, numeric - 1) : 0;
            }
            const normalized = this.normalizeLayeredTargetName(text);
            const catalogMatch = this.layeredStateCatalog().find((record) => {
                const aliases = Array.isArray(record.aliases) ? record.aliases : [];
                return [record.name, record.label, record.hotkey, ...aliases].some((value) => {
                    return this.normalizeLayeredTargetName(value) === normalized;
                });
            });
            if (catalogMatch) {
                return Math.max(0, Math.min(stateCount - 1, Number(catalogMatch.state_index) || 0));
            }
            const hotkeys = Array.isArray(this.layeredMetadata?.hotkeys) ? this.layeredMetadata.hotkeys : [];
            const matched = hotkeys.find((hotkey) => {
                return this.normalizeLayeredTargetName(hotkey.key) === normalized
                    || this.normalizeLayeredTargetName(hotkey.label) === normalized
                    || this.normalizeLayeredTargetName(hotkey.name) === normalized;
            });
            if (matched) {
                return Math.max(0, Math.min(stateCount - 1, Number(matched.state_index) || 0));
            }
            return 0;
        }

        setLayeredStateIndex(index, options = {}) {
            if (this.hasReviewedActions() && !options.reviewedCommit) return this.requestReviewedState(Math.max(0, Math.min(this.getLayeredStateCount() - 1, Number(index) || 0)), { ...options, reviewedIdleEntry: true, reviewedSupersededEmotion: this.pendingEmotion });
            if (!this.isLayeredActive()) return false;
            const stateCount = this.getLayeredStateCount();
            const nextIndex = Math.max(0, Math.min(stateCount - 1, Number(index) || 0));
            const previousIndex = this.layeredStateIndex;
            const isSlotChange = /^slot(:|-)/.test(String(options.source || ''));
            if (!isSlotChange && this.layeredStateReturnTimer) {
                clearTimeout(this.layeredStateReturnTimer);
                this.layeredStateReturnTimer = null;
            }
            const nextTrack = this.layeredMetadata?.tracked_animations?.[nextIndex] || this.layeredMetadata?.tracked_animation;
            if (nextTrack) this.validateTrackedAnimation(nextTrack);
            this.layeredStateIndex = nextIndex;
            if (previousIndex !== nextIndex || (!this._trackedPlayback && nextTrack)) {
                this.initializeTrackedPlayback(this.layeredMetadata, this._trackedPlayback?.baseUrl || this.config.layered_metadata);
            }
            if (options.reviewedCommit) {
                this.seedReviewedEntry(options.reviewedEntries);
                if (this._trackedPlayback) {
                    this._trackedPlayback.entryPending = false;
                    // Establish ownership before drawing or state-event listeners can reenter.
                    this._trackedPlayback.reviewedSlot = options.reviewedSlot || null;
                }
                this._reviewedSlotNeedsSync = null;
            }
            // 显式的状态切换（情绪、快捷键、外部 API）重定义"家"，并作废旧的瞬时槽：
            // 槽里的动作此刻已被盖掉，留着它只会在结束时把用户刚选中的状态抢走。
            // 槽自己发起的切换（source 以 slot 开头）不参与这个判断。
            if (!isSlotChange) {
                if (this.pendingEmotion && this.pendingEmotion === options.reviewedSupersededEmotion) this.clearPendingEmotion();
                this.layeredSlotHomeIndex = nextIndex;
                this.layeredTransientSlots = [];
                this._reviewedSlotHomePolicy = null;
            }
            // 状态切换后的 900ms 满帧余温：切换过渡（贴图换装/弹跳）以 rAF 满帧渲染
            this._layeredFullRateHoldUntil = performance.now() + PNGTUBER_FULL_RATE_HOLD_MS;
            this.restartLayeredAnimationLoop();
            if (options.reviewedCommit) this.applyReviewedPlaybackOptions(options, true);
            this.drawLayeredState();
            if ((options.source === 'hotkey' || options.source === 'alt-one-cycle-hotkey')
                && previousIndex !== nextIndex
                && this.isLayeredPlusModel()
                && this.layeredRuntimeFeatureEnabled('costume_change_bounce')) {
                this.startCostumeChangeHopAnimation();
            }
            window.dispatchEvent(new CustomEvent('pngtuber-layered-state-changed', {
                detail: {
                    stateIndex: this.layeredStateIndex,
                    stateNumber: this.layeredStateIndex + 1,
                    source: options.source || 'api'
                }
            }));
            const returnDelay = Number(options.returnToDefaultAfterMs) || 0;
            if (!this.hasReviewedActions() && returnDelay > 0 && this.layeredStateIndex !== 0) {
                this.layeredStateReturnTimer = setTimeout(() => {
                    this.layeredStateReturnTimer = null;
                    if (this.layeredSlotStack().length) this.layeredSlotHomeIndex = 0;
                    else this.setLayeredStateIndex(0, { source: 'return' });
                }, Math.max(80, returnDelay));
            }
            return true;
        }

        playLayeredAnimation(target, options = {}) {
            if (this._renderingPaused) return false;
            if (this.hasReviewedActions()) return this.requestReviewedState(this.resolveLayeredAnimationTarget(target), { ...options, reviewedIdleEntry: true, reviewedSupersededEmotion: this.pendingEmotion });
            if (!this.isLayeredActive()) return false;
            return this.setLayeredStateIndex(this.resolveLayeredAnimationTarget(target), {
                returnToDefaultAfterMs: options.returnToDefaultAfterMs ?? (() => {
                    const index = this.resolveLayeredAnimationTarget(target);
                    const clip = this.layeredMetadata?.tracked_animations?.[index];
                    return clip?.playback === 'once' ? clip.duration_ms : 0;
                })(),
                source: options.source || 'api'
            });
        }

        layeredEmotionTarget(emotionName) {
            const mappings = this.layeredMetadata && this.layeredMetadata.emotion_mappings;
            if (mappings && typeof mappings === 'object') {
                const mapping = mappings[emotionName];
                if (typeof mapping === 'number' && Number.isFinite(mapping)) return mapping;
                if (mapping && typeof mapping === 'object' && Number.isFinite(Number(mapping.state_index))) {
                    return Number(mapping.state_index);
                }
                // An explicit table defines all supported emotions, even when
                // empty. Its missing keys must not address unrelated states.
                return null;
            }
            const fallbackOrder = { happy: 1, sad: 2, angry: 3, surprised: 4 };
            const fallbackIndex = fallbackOrder[emotionName];
            // The state-count fallback targets Remix's neutral/happy/sad/angry/
            // surprised state ordering. Plus imports always expose 10 costume
            // states that are not emotions, so skip the fallback for them —
            // Plus models only drive emotions when they ship explicit
            // emotion_mappings.
            if (fallbackIndex !== undefined && !this.isLayeredPlusModel() && this.getLayeredStateCount() >= 5) return fallbackIndex;
            return null;
        }

        layeredEmotionSupported() {
            const mappings = this.layeredMetadata && this.layeredMetadata.emotion_mappings;
            if (mappings && typeof mappings === 'object') {
                return Object.keys(mappings).some((emotion) => !CLEAR_EMOTIONS.has(this.normalizeEmotionName(emotion)));
            }
            return !this.isLayeredPlusModel() && this.getLayeredStateCount() >= 5;
        }

        normalizedLayeredEventKey(event) {
            return String(event?.key || '').trim().toLowerCase();
        }

        normalizeLayeredToggleKey(key) {
            const text = String(key || '').trim();
            return text && !['null', 'none'].includes(text.toLowerCase()) ? text : '';
        }

        layeredToggleEntries() {
            const toggles = this.layeredMetadata && this.layeredMetadata.toggles;
            if (!toggles || typeof toggles !== 'object') return [];
            if (Array.isArray(toggles)) {
                return toggles
                    .map((entry) => {
                        const key = this.normalizeLayeredToggleKey(entry?.key);
                        const layerIds = Array.isArray(entry?.layer_ids) ? entry.layer_ids : [];
                        return key ? { key, layerIds: layerIds.map((id) => String(id)) } : null;
                    })
                    .filter(Boolean);
            }
            return Object.entries(toggles)
                .map(([key, layerIds]) => {
                    const normalizedKey = this.normalizeLayeredToggleKey(key);
                    const ids = Array.isArray(layerIds) ? layerIds : [layerIds];
                    return normalizedKey ? { key: normalizedKey, layerIds: ids.map((id) => String(id)) } : null;
                })
                .filter(Boolean);
        }

        layeredToggleEntriesForEvent(event) {
            // Imported toggle keys are bare keypresses (e.g. "1".."0"). Reserved
            // runtime shortcuts (Alt+1 cycle, Alt+2 asset action) share those base
            // keys, so ignore modified events here — otherwise a toggle bound to
            // "1"/"2" would swallow Alt+1/Alt+2 before the reserved checks run.
            if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return [];
            const eventKey = this.normalizedLayeredEventKey(event);
            if (!eventKey) return [];
            return this.layeredToggleEntries().filter((entry) => String(entry.key || '').toLowerCase() === eventKey);
        }

        initializeLayeredToggleState(layers) {
            this.layeredToggleVisibility = new Map();
            this.layeredLayerById = new Map();
            (Array.isArray(layers) ? layers : []).forEach((layer) => {
                this.layerIdentityKeys(layer).forEach((id) => {
                    this.layeredLayerById.set(id, layer);
                });
                const toggle = this.normalizeLayeredToggleKey(layer.toggle || layer.state?.toggle);
                if (toggle) {
                    const id = this.primaryLayerId(layer);
                    if (id) this.layeredToggleVisibility.set(id, true);
                }
            });
            this.layeredToggleEntries().forEach((entry) => {
                entry.layerIds.forEach((id) => this.layeredToggleVisibility.set(String(id), true));
            });
        }

        primaryLayerId(layer) {
            return this.layerIdentityKeys(layer)[0] || '';
        }

        layerIdentityKeys(layer) {
            return [
                layer?.identification,
                layer?.sprite_id,
                layer?.id,
                layer?.key,
                layer?.order
            ]
                .filter((value) => value !== undefined && value !== null && String(value).trim() !== '')
                .map((value) => String(value));
        }

        isLayerToggleVisible(layer) {
            const ids = this.layerIdentityKeys(layer);
            return !ids.some((id) => this.layeredToggleVisibility.get(id) === false);
        }

        layerToggleAncestors(layer) {
            if (Array.isArray(layer?.parent_chain)) {
                return layer.parent_chain.map((id) => String(id)).filter(Boolean);
            }
            const chain = [];
            const visited = new Set(this.layerIdentityKeys(layer));
            let parentId = layer?.parent_id ?? layer?.parentId;
            while (parentId !== undefined && parentId !== null && String(parentId).trim() !== '') {
                const id = String(parentId);
                if (visited.has(id)) break;
                visited.add(id);
                chain.push(id);
                const parent = this.layeredLayerById.get(id);
                if (!parent) break;
                parentId = parent.parent_id ?? parent.parentId;
            }
            return chain;
        }

        hasHiddenLayeredToggleAncestor(layer) {
            return this.layerToggleAncestors(layer).some((id) => this.layeredToggleVisibility.get(id) === false);
        }

        toggleLayeredVisibilityForEvent(event) {
            const entries = this.layeredToggleEntriesForEvent(event);
            if (entries.length === 0) return false;
            entries.forEach((entry) => {
                entry.layerIds.forEach((id) => {
                    const key = String(id);
                    const current = this.layeredToggleVisibility.get(key);
                    this.layeredToggleVisibility.set(key, current === false);
                });
            });
            return true;
        }

        isLayeredCycleHotkey(event) {
            return !!(
                event
                && event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey
                && (event.key === '1' || event.code === 'Digit1' || event.keyCode === 49)
            );
        }

        cycleLayeredState() {
            if (!this.isLayeredActive() || this.getLayeredStateCount() <= 1) return false;
            const stateCount = this.getLayeredStateCount();
            let next = this.layeredStateIndex;
            for (let step = 0; step < stateCount; step++) {
                next = (next + 1) % stateCount;
                const group = this.hasReviewedActions() ? this.layeredStateCatalog().find(row => row.state_index === next)?.group : null;
                if (group !== 'visit-leave' && group !== 'visit-return') break;
            }
            return this.setLayeredStateIndex(next, { source: 'alt-one-cycle-hotkey', force: this.hasReviewedActions() });
        }

        isLayeredAssetActionHotkey(event) {
            return !!(
                event
                && event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey
                && (event.key === '2' || event.code === 'Digit2' || event.keyCode === 50)
            );
        }

        hasLayeredAssetActions() {
            return Array.isArray(this.layeredMetadata?.asset_actions) && this.layeredMetadata.asset_actions.length > 0;
        }

        primaryLayeredAssetAction() {
            if (!this.hasLayeredAssetActions()) return null;
            return this.layeredMetadata.asset_actions.find((action) => {
                return Array.isArray(action.show_sprite_ids) && action.show_sprite_ids.length > 0;
            }) || this.layeredMetadata.asset_actions[0];
        }

        togglePrimaryLayeredAssetAction() {
            if (!this.isLayeredActive()) return false;
            const action = this.primaryLayeredAssetAction();
            if (!action) return false;
            this.layeredAssetActionActive = !this.layeredAssetActionActive;
            this.layeredAssetVisibility.clear();
            if (this.layeredAssetActionActive) {
                (action.show_sprite_ids || []).forEach((spriteId) => {
                    this.layeredAssetVisibility.set(String(spriteId), true);
                });
                (action.hide_sprite_ids || []).forEach((spriteId) => {
                    this.layeredAssetVisibility.set(String(spriteId), false);
                });
            }
            this.drawLayeredState();
            this.restartLayeredAnimationLoop();
            window.dispatchEvent(new CustomEvent('pngtuber-layered-asset-action-changed', {
                detail: {
                    active: this.layeredAssetActionActive,
                    action: action.key || action.label || '',
                    source: 'alt-two-asset-hotkey'
                }
            }));
            return true;
        }

        handleLayeredHotkey(event) {
            if (!this.isLayeredActive()) return;
            const target = event.target;
            if (target && (
                target.tagName === 'INPUT'
                || target.tagName === 'TEXTAREA'
                || target.tagName === 'SELECT'
                || target.isContentEditable
            )) {
                return;
            }
            const hasToggleMatch = this.layeredToggleEntriesForEvent(event).length > 0;
            if (hasToggleMatch) {
                event.preventDefault();
                event.stopPropagation();
                if (this.toggleLayeredVisibilityForEvent(event)) {
                    this.drawLayeredState();
                    this.restartLayeredAnimationLoop();
                }
                return;
            }
            if (this.isLayeredCycleHotkey(event)) {
                event.preventDefault();
                event.stopPropagation();
                this.cycleLayeredState();
                return;
            }
            if (this.isLayeredAssetActionHotkey(event)) {
                event.preventDefault();
                event.stopPropagation();
                this.togglePrimaryLayeredAssetAction();
            }
        }

        async setupLayeredAdapter(options = {}) {
            const config = options.config || this.config;
            const isCurrentLoad = typeof options.isCurrentLoad === 'function'
                ? options.isCurrentLoad
                : () => true;
            if (!isCurrentLoad()) return false;
            this.cancelReviewedRequests(true);
            this.clearLayeredTimers();
            // A new model owns a new timeline. Leave it unstarted until its
            // entry is ready; an action committed during preparation sets its own clock.
            this.layeredAnimationStart = 0;
            this.detachLayeredHotkeys();
            this.detachLayeredPlayEvent();
            this.detachLayeredPointerTracking();
            this.layeredMetadata = null;
            this.layeredImages = new Map();
            this._fallbackLayersBySpriteId = new Map();
            this._fallbackLayersBySpriteIdSource = null;
            this.layeredStateIndex = 0;
            // 说话优先时被延后的情绪：话说完再补上（不是丢弃，也不是插进来）
            this.pendingEmotion = null;
            this.activeLayeredEmotionIndex = null;
            // 瞬时状态槽（说话/拖动/点击）随包一起重来，别把上一个模型的槽带到新模型上
            this.resetLayeredTransientSlots();
            this.layeredToggleVisibility = new Map();
            this.layeredLayerById = new Map();
            this.layeredCanvasPadding = 0;
            this.layeredCanvasLogicalWidth = 1;
            this.layeredCanvasLogicalHeight = 1;
            this.layeredCanvasScaleX = 1;
            this.layeredCanvasScaleY = 1;
            this.layeredPhysicsByLayer = new Map();
            this.remixModelMotionState = null;
            this.layeredDragVelocity = { x: 0, y: 0, at: 0 };
            this.layeredPointer = { x: 0, y: 0, targetX: 0, targetY: 0, active: false, at: 0, lastTime: 0 };
            this.layeredAssetVisibility = new Map();
            this.layeredAssetActionActive = false;
            this._trackedPlayback = null;
            this._reviewedIdleMetadata = null;
            this._reviewedIdleResources = null;
            if (config.adapter !== 'layered_canvas_v1' || !config.layered_metadata) return false;
            try {
                const response = await fetch(config.layered_metadata, { cache: 'no-cache' });
                if (!isCurrentLoad()) return false;
                if (!response.ok) throw new Error(`metadata ${response.status}`);
                const metadata = await response.json();
                if (!isCurrentLoad()) return false;
                const layers = Array.isArray(metadata.layers) ? metadata.layers : [];
                if (metadata.runtime !== 'layered_canvas' || layers.length === 0) {
                    throw new Error('metadata is not layered_canvas');
                }
                const layeredImages = new Map();
                await Promise.all(layers.map(async (layer, index) => {
                    const src = resolveSiblingAsset(config.layered_metadata, layer.image);
                    if (!src) return;
                    let img;
                    const loadLayer = metadata.reviewed_actions?.version === 1 ? loadReviewedImageElement : loadImageElement;
                    try { img = await loadLayer(src); }
                    catch (error) {
                        if (index !== 0 || metadata.reviewed_actions?.version !== 1 || !config.idle_image) throw error;
                        img = await loadLayer(config.idle_image);
                    }
                    if (!isCurrentLoad()) return;
                    layeredImages.set(index, img);
                    layer._imageIndex = index;
                }));
                if (!isCurrentLoad()) return false;
                if (layeredImages.size === 0) throw new Error('no layer images loaded');
                this.layeredImages = layeredImages;
                this.validateReviewedMetadata(metadata);
                this.layeredMetadata = metadata;
                this.layeredStateIndex = this.hasReviewedActions() ? this.reviewedChooseIdle() : 0;
                this.initializeTrackedPlayback(metadata, config.layered_metadata);
                if (this.hasReviewedActions()) {
                    const initialIndex = this.layeredStateIndex;
                    const initialPlayback = this._trackedPlayback;
                    initialPlayback.entryPending = true;
                    let entries;
                    try { entries = await this.prepareReviewedEntry(initialIndex); }
                    catch (error) {
                        if (isCurrentLoad() && this.layeredMetadata === metadata && this._trackedPlayback === initialPlayback) {
                            this._reviewedIdleEntryFailures ??= new Map();
                            this._reviewedIdleEntryFailures.set(initialIndex, { metadata, expires: performance.now() + 30000 });
                            this._reviewedRecovery = { at: performance.now() + (this.reviewedIdleChoices(true).length ? 250 : 5000) };
                        }
                        console.warn('[PNGTuber] reviewed idle entry deferred; continuing layered playback', error);
                    }
                    if (!isCurrentLoad()) return false;
                    if (entries && this._trackedPlayback === initialPlayback && initialPlayback.entryPending) {
                        this.seedReviewedEntry(entries);
                    }
                    initialPlayback.entryPending = false;
                }
                this.initializeLayeredToggleState(layers);
                this.ensureContainer();
                const canvas = this.canvasElement;
                const canvasInfo = metadata.canvas || {};
                const baseCanvasWidth = Math.max(1, Number(canvasInfo.width) || 1);
                const baseCanvasHeight = Math.max(1, Number(canvasInfo.height) || 1);
                this.layeredCanvasPadding = Math.max(
                    REMIX_LAYERED_CANVAS_PADDING_MIN,
                    Math.min(
                        REMIX_LAYERED_CANVAS_PADDING_MAX,
                        Math.ceil(Math.max(baseCanvasWidth, baseCanvasHeight) * REMIX_LAYERED_CANVAS_PADDING_RATIO)
                    )
                );
                const logicalWidth = baseCanvasWidth + this.layeredCanvasPadding * 2;
                const logicalHeight = baseCanvasHeight + this.layeredCanvasPadding * 2;
                const renderScale = Math.min(
                    1,
                    PNGTUBER_LAYERED_CANVAS_MAX_RENDER_EDGE / Math.max(logicalWidth, logicalHeight)
                );
                const renderWidth = Math.max(1, Math.round(logicalWidth * renderScale));
                const renderHeight = Math.max(1, Math.round(logicalHeight * renderScale));
                this.layeredCanvasLogicalWidth = logicalWidth;
                this.layeredCanvasLogicalHeight = logicalHeight;
                this.layeredCanvasScaleX = renderWidth / logicalWidth;
                this.layeredCanvasScaleY = renderHeight / logicalHeight;
                canvas.width = renderWidth;
                canvas.height = renderHeight;
                const maxHeightVh = isModelManagerPage() ? 92 : 82;
                const heightLimitedWidthVh = (maxHeightVh * logicalWidth) / logicalHeight;
                const viewportWidthLimits = isModelManagerPage()
                    ? `80vw, ${heightLimitedWidthVh}vh`
                    : `56vw, 560px, ${heightLimitedWidthVh}vh`;
                canvas.style.width = `min(${logicalWidth}px, ${viewportWidthLimits})`;
                canvas.style.height = 'auto';
                canvas.style.aspectRatio = `${logicalWidth} / ${logicalHeight}`;
                this.startLayeredBlinkLoop();
                // Entry preloading may have yielded to a newer committed action.
                // Starting the renderer must not rewind its clock or lose its return timer.
                this.restartLayeredAnimationLoop({ preserveTimeline: true });
                this.scheduleReviewedReturn();
                this.attachLayeredHotkeys();
                this.attachLayeredPlayEvent();
                this.attachLayeredPointerTracking();
                return true;
            } catch (error) {
                if (!isCurrentLoad()) return false;
                console.warn('[PNGTuber] layered adapter disabled, falling back to image mode:', error);
                this.cancelReviewedRequests(true);
                this.layeredMetadata = null;
                this._trackedPlayback = null;
                this._reviewedIdleMetadata = null;
                this._reviewedIdleResources = null;
                this.layeredImages = new Map();
                this.layeredCanvasPadding = 0;
                this.layeredCanvasLogicalWidth = 1;
                this.layeredCanvasLogicalHeight = 1;
                this.layeredCanvasScaleX = 1;
                this.layeredCanvasScaleY = 1;
                this.layeredToggleVisibility = new Map();
                this.layeredLayerById = new Map();
                this.detachLayeredPointerTracking();
                this._fallbackLayersBySpriteId = new Map();
                this._fallbackLayersBySpriteIdSource = null;
                return false;
            }
        }

        hasBlinkLayers() {
            const layers = this.layeredMetadata && Array.isArray(this.layeredMetadata.layers)
                ? this.layeredMetadata.layers
                : [];
            return layers.some((layer) => {
                if (Number(layer.showBlink || 0) !== 0) return true;
                // Scan every state, not just the default one: a model may only
                // blink in a non-default state reached via Alt+1/emotion, and
                // checking layer.state alone would leave its blink loop disabled.
                const states = Array.isArray(layer.states) ? layer.states : [];
                if (states.some((state) => !!(state && state.should_blink))) return true;
                return !!(layer.state && layer.state.should_blink);
            });
        }

        startLayeredBlinkLoop() {
            this.clearLayeredTimers();
            if (!this.isLayeredActive() || !this.hasBlinkLayers()) return;
            const blinkConfig = this.layeredMetadata.blink || {};
            if (blinkConfig.enabled === false) return;
            const minMs = Math.max(500, Number(blinkConfig.interval_min_ms) || 2800);
            const maxMs = Math.max(minMs, Number(blinkConfig.interval_max_ms) || 5200);
            const durationMs = Math.max(60, Number(blinkConfig.duration_ms) || 140);
            const schedule = () => {
                const delay = minMs + Math.random() * (maxMs - minMs);
                this.layeredBlinkTimer = setTimeout(() => {
                    this.layeredBlinking = true;
                    this.drawLayeredState();
                    this.layeredBlinkEndTimer = setTimeout(() => {
                        this.layeredBlinking = false;
                        this.drawLayeredState();
                        schedule();
                    }, durationMs);
                }, delay);
            };
            schedule();
        }

        shouldRenderLayer(layer, stateName) {
            const assetVisibility = this.layeredAssetVisibility.get(String(layer.sprite_id));
            const assetForcedVisible = assetVisibility === true;
            if (assetVisibility === false) return false;
            if (layer.inactive_asset_ancestor && !assetForcedVisible) return false;
            const mode = stateName === 'talking' ? 'talking' : 'idle';
            const layerState = this.layerStateForRender(layer, stateName);
            if (layerState.folder) return false;
            if (layerState.visible === false && !assetForcedVisible) return false;
            if (layerState.ancestor_visible === false && !assetForcedVisible) return false;
            if (layerState.ancestor_visible === undefined && layer.ancestor_visible === false && !assetForcedVisible) return false;
            if (!this.isLayerToggleVisible(layer)) return false;
            if (this.hasHiddenLayeredToggleAncestor(layer)) return false;
            if (!isPNGTuberPlusLayerVisible(layer.showTalk, layer.showBlink, mode === 'talking', this.layeredBlinking)) return false;

            const shouldTalk = !!(layerState.effective_should_talk ?? layerState.should_talk);
            if (shouldTalk) {
                const openMouth = !!(layerState.effective_open_mouth ?? layerState.open_mouth);
                if (mode === 'idle' && openMouth) return false;
                if (mode === 'talking' && !openMouth) return false;
            }
            const shouldBlink = !!(layerState.effective_should_blink ?? layerState.should_blink);
            if (shouldBlink) {
                const openEyes = (layerState.effective_open_eyes ?? layerState.open_eyes) !== false;
                if (!this.layeredBlinking && !openEyes) return false;
                if (this.layeredBlinking && openEyes) return false;
            }
            return true;
        }

        layerStateForCurrentIndex(layer) {
            const states = Array.isArray(layer.states) ? layer.states : [];
            return states[this.layeredStateIndex] || layer.state || {};
        }

        layerStateHasTalkingMouth(layerState) {
            return !!(layerState && (layerState.effective_should_talk ?? layerState.should_talk));
        }

        layerStateForRender(layer, stateName = this.state || 'idle') {
            const currentState = this.layerStateForCurrentIndex(layer);
            if (this.isLayeredPlusModel() || this.layerStateHasTalkingMouth(currentState)) {
                return currentState;
            }
            const states = Array.isArray(layer.states) ? layer.states : [];
            const defaultState = states[0] || layer.state || {};
            return this.layerStateHasTalkingMouth(defaultState) ? defaultState : currentState;
        }

        isLayeredRemixModel() {
            return this.isLayeredActive()
                && (this.config.source_format === 'pngtube_remix_pngremix'
                    || this.layeredMetadata?.source_format === 'pngtube_remix_pngremix');
        }

        isLayeredPlusModel() {
            return this.isLayeredActive()
                && (this.config.source_format === 'pngtuber_plus_save'
                    || this.layeredMetadata?.source_format === 'pngtuber_plus_save'
                    || this.layeredMetadata?.source_format === 'pngtuber-plus');
        }

        layeredRuntimeFeatureEnabled(featureName) {
            const features = this.layeredMetadata && this.layeredMetadata.runtime_features;
            if (!features || typeof features !== 'object') return false;
            return features[featureName] === true;
        }

        stateHasMotion(layerState) {
            const layerMotionEnabled = this.layeredRuntimeFeatureEnabled('layer_motion');
            const spriteSheetEnabled = this.layeredRuntimeFeatureEnabled('sprite_sheet_animation');
            const hasXMotion = layerMotionEnabled
                && Math.abs(Number(layerState.xAmp) || 0) > 0.0001
                && Math.abs(Number(layerState.xFrq) || 0) > 0.0001;
            const hasYMotion = layerMotionEnabled
                && Math.abs(Number(layerState.yAmp) || 0) > 0.0001
                && Math.abs(Number(layerState.yFrq) || 0) > 0.0001;
            const hasWiggleMotion = layerMotionEnabled
                && Math.abs(Number(layerState.wiggle_amp) || 0) > 0.0001
                && Math.abs(Number(layerState.wiggle_freq || layerState.rot_frq) || 0) > 0.0001;
            // Mouse-selected sheets advance towards a target, not with time.
            const hasFrameAnimation = spriteSheetEnabled && !this.stateHasAnimateToMouseSheet(layerState)
                && this.stateHasFrameAnimation(layerState);
            return hasXMotion || hasYMotion || hasWiggleMotion || this.stateHasRemixLayerOscillation(layerState) || hasFrameAnimation;
        }

        stateHasRemixLayerOscillation(layerState) {
            if (!layerState || !layerState.physics) return false;
            return (Math.abs(Number(layerState.rot_frq) || 0) > 0.0001
                    && Math.abs(Number(layerState.rdragStr) || 0) > 0.0001)
                || (!!layerState.should_rotate && Math.abs(Number(layerState.should_rot_speed) || 0) > 0.0001);
        }

        stateHasRemixPhysics(layerState) {
            if (!layerState) return false;
            if (this.stateHasRemixMouseFollow(layerState)) return true;
            if (this.layeredRuntimeFeatureEnabled('physics_v2')
                && (this.remixValue(layerState, 'tip_point', null) !== null
                    || Math.abs(this.remixNumber(layerState, 'mesh_phys_x', 0)) > 0.0001
                    || Math.abs(this.remixNumber(layerState, 'mesh_phys_y', 0)) > 0.0001
                    || Math.abs(this.remixNumber(layerState, 'chain_rot_min', 0)) > 0.0001
                    || Math.abs(this.remixNumber(layerState, 'chain_rot_max', 0)) > 0.0001
                    || this.remixBool(layerState, 'drag_snap'))) return true;
            if (!layerState.physics && !layerState.wiggle && !layerState.wiggle_physics) return false;
            return Math.abs(Number(layerState.rdragStr) || 0) > 0.0001
                || Math.abs(Number(layerState.dragSpeed) || 0) > 0.0001
                || Math.abs(Number(layerState.stretchAmount) || 0) > 0.0001
                || Math.abs(Number(layerState.rot_frq) || 0) > 0.0001;
        }

        plusStateHasPhysics(layerState) {
            if (!layerState || !this.isLayeredPlusModel()) return false;
            return Math.abs(Number(layerState.xAmp) || 0) > 0.0001
                || Math.abs(Number(layerState.yAmp) || 0) > 0.0001
                || Math.abs(Number(layerState.rdragStr) || 0) > 0.0001
                || Math.abs(Number(layerState.dragSpeed) || 0) > 0.0001
                || Math.abs(Number(layerState.stretchAmount) || 0) > 0.0001
                || this.stateHasFrameAnimation(layerState);
        }

        remixStatePrefix() {
            if ((this.state || 'idle') === 'scream') return 'scream_';
            if ((this.state || 'idle') === 'talking') return 'mo_';
            return '';
        }

        remixDirectValue(layerState, key) {
            if (!layerState) return undefined;
            const prefix = layerState.shared_movement ? '' : this.remixStatePrefix();
            const prefixedKey = `${prefix}${key}`;
            return prefix && Object.prototype.hasOwnProperty.call(layerState, prefixedKey)
                ? layerState[prefixedKey]
                : layerState[key];
        }

        remixLegacyFollowValue(layerState, key) {
            if (!layerState || layerState.updated_follow_movement === true) return undefined;
            const legacyNumber = (legacyKey) => {
                const value = Number(this.remixDirectValue(layerState, legacyKey));
                return Number.isFinite(value) ? value : 0;
            };
            const hasLegacyMotion = (legacyKeys) => legacyKeys
                .some((legacyKey) => Math.abs(legacyNumber(legacyKey)) > 0.0001);

            if ((key === 'pos_x_min' || key === 'pos_x_max') && hasLegacyMotion(['look_at_mouse_pos'])) {
                const value = Math.abs(legacyNumber('look_at_mouse_pos'));
                return key === 'pos_x_min' ? -value : value;
            }
            if ((key === 'pos_y_min' || key === 'pos_y_max') && hasLegacyMotion(['look_at_mouse_pos_y'])) {
                const value = Math.abs(legacyNumber('look_at_mouse_pos_y'));
                return key === 'pos_y_min' ? -value : value;
            }
            if (key === 'pos_invert_x' && hasLegacyMotion(['look_at_mouse_pos'])) {
                return legacyNumber('look_at_mouse_pos') < 0;
            }
            if (key === 'pos_invert_y' && hasLegacyMotion(['look_at_mouse_pos_y'])) {
                return legacyNumber('look_at_mouse_pos_y') < 0;
            }
            if ((key === 'rot_min' || key === 'rot_max') && hasLegacyMotion(['mouse_rotation', 'mouse_rotation_max'])) {
                return key === 'rot_min' ? legacyNumber('mouse_rotation') : legacyNumber('mouse_rotation_max');
            }
            if ((key === 'scale_x_min' || key === 'scale_x_max') && hasLegacyMotion(['mouse_scale_x', 'mouse_scale_x_max'])) {
                return key === 'scale_x_min' ? legacyNumber('mouse_scale_x') : legacyNumber('mouse_scale_x_max');
            }
            if ((key === 'scale_y_min' || key === 'scale_y_max') && hasLegacyMotion(['mouse_scale_y', 'mouse_scale_y_max'])) {
                return key === 'scale_y_min' ? legacyNumber('mouse_scale_y') : legacyNumber('mouse_scale_y_max');
            }
            return undefined;
        }

        remixValue(layerState, key, fallback = 0) {
            if (!layerState) return fallback;
            const legacyValue = this.remixLegacyFollowValue(layerState, key);
            if (legacyValue !== undefined) return legacyValue;
            const value = this.remixDirectValue(layerState, key);
            if (value !== undefined && value !== null) return value;
            return fallback;
        }

        remixNumber(layerState, key, fallback = 0) {
            const value = Number(this.remixValue(layerState, key, fallback));
            return Number.isFinite(value) ? value : fallback;
        }

        remixBool(layerState, key) {
            return !!this.remixValue(layerState, key, false);
        }

        remixIgnoresModelBounce(layerState) {
            return this.remixBool(layerState, 'ignore_bounce') && !this.remixBool(layerState, 'static_obj');
        }

        remixFollowType(layerState, key) {
            const value = Number(this.remixValue(layerState, key, 15));
            return Number.isFinite(value) ? value : 15;
        }

        remixHasLegacyFollowMotion(layerState, keys) {
            if (!layerState || layerState.updated_follow_movement === true) return false;
            return keys.some((key) => Math.abs(Number(this.remixDirectValue(layerState, key)) || 0) > 0.0001);
        }

        remixPositionFollowsMouse(layerState) {
            return this.remixFollowType(layerState, 'follow_type') === 0
                || this.remixHasLegacyFollowMotion(layerState, ['look_at_mouse_pos', 'look_at_mouse_pos_y']);
        }

        remixRotationFollowsMouse(layerState) {
            return this.remixFollowType(layerState, 'follow_type2') === 0
                || this.remixHasLegacyFollowMotion(layerState, ['mouse_rotation', 'mouse_rotation_max']);
        }

        remixScaleFollowsMouse(layerState) {
            return this.remixFollowType(layerState, 'follow_type3') === 0
                || this.remixHasLegacyFollowMotion(layerState, ['mouse_scale_x', 'mouse_scale_x_max', 'mouse_scale_y', 'mouse_scale_y_max']);
        }

        stateHasRemixMouseFollow(layerState) {
            if (!layerState) return false;
            return this.remixPositionFollowsMouse(layerState)
                || this.remixRotationFollowsMouse(layerState)
                || this.remixScaleFollowsMouse(layerState);
        }

        stateHasAnimateToMouseSheet(layerState) {
            if (!layerState) return false;
            return layerState.non_animated_sheet === true
                && this.remixBool(layerState, 'animate_to_mouse')
                && (Math.max(1, Math.floor(Number(layerState.hframes) || 1)) > 1
                    || Math.max(1, Math.floor(Number(layerState.vframes) || 1)) > 1);
        }

        stateHasPointerTracking(layerState) {
            return this.stateHasRemixMouseFollow(layerState) || this.stateHasAnimateToMouseSheet(layerState);
        }

        hasLayeredPointerTracking() {
            if (!this.layeredMetadata || !Array.isArray(this.layeredMetadata.layers)) return false;
            return this.layeredMetadata.layers.some((layer) => {
                const states = Array.isArray(layer.states) ? layer.states : [];
                if (states.some((state) => this.stateHasPointerTracking(state))) return true;
                return this.stateHasPointerTracking(layer.state || {});
            });
        }

        stateFrameInfo(layer, layerState, img, timestamp = performance.now(), overrideFrame = null) {
            const imageWidth = Number(layer.image_width || img.width) || img.width;
            const imageHeight = Number(layer.image_height || img.height) || img.height;
            const hframes = Math.max(1, Math.floor(Number(layerState.hframes) || Number(layer.hframes) || 1));
            const vframes = Math.max(1, Math.floor(Number(layerState.vframes) || Number(layer.vframes) || 1));
            const declaredFrames = Math.floor(Number(layerState.frames) || Number(layer.frames) || hframes * vframes);
            const frames = Math.max(1, declaredFrames);
            const rows = Math.max(vframes, Math.ceil(frames / hframes));
            const hasSheet = hframes > 1 || rows > 1;
            const computedFrameWidth = imageWidth / hframes;
            const computedFrameHeight = imageHeight / rows;
            const explicitFrameWidth = Number(layerState.frame_width) || Number(layer.frame_width);
            const explicitFrameHeight = Number(layerState.frame_height) || Number(layer.frame_height);
            const layerWidth = Number(layer.width) || 0;
            const layerHeight = Number(layer.height) || 0;
            const frameWidth = Math.max(1, Math.floor(
                explicitFrameWidth
                || (hasSheet ? computedFrameWidth : layerWidth)
                || computedFrameWidth
            ));
            const frameHeight = Math.max(1, Math.floor(
                explicitFrameHeight
                || (hasSheet ? computedFrameHeight : layerHeight)
                || computedFrameHeight
            ));
            const legacyFullSheetX = hasSheet && !explicitFrameWidth && layerWidth >= imageWidth;
            const legacyFullSheetY = hasSheet && !explicitFrameHeight && layerHeight >= imageHeight;
            let frame = overrideFrame === null || overrideFrame === undefined
                ? Math.max(0, Math.floor(Number(layerState.frame) || 0))
                : Math.max(0, Math.floor(Number(overrideFrame) || 0));
            const speed = Math.max(0, Number(layerState.animation_speed) || Number(layer.animation_speed) || 0);
            const fps = speed * REMIX_FRAME_SPEED_MULTIPLIER;
            const canAnimate = this.layeredRuntimeFeatureEnabled('sprite_sheet_animation')
                && frames > 1
                && speed > 0
                && hasSheet
                && layerState.non_animated_sheet !== true;
            if (overrideFrame === null && canAnimate) {
                const elapsedSeconds = Math.max(0, (timestamp - (this.layeredAnimationStart || timestamp)) / 1000);
                const elapsedFrames = Math.floor(elapsedSeconds * fps);
                frame = this.layeredTransientSlots?.at(-1)?.kind === 'click' ? elapsedFrames : elapsedFrames % frames;
            }
            frame = Math.min(frames - 1, frame);
            return {
                sx: (frame % hframes) * frameWidth,
                sy: Math.floor(frame / hframes) * frameHeight,
                sw: frameWidth,
                sh: frameHeight,
                dw: frameWidth,
                dh: frameHeight,
                frame,
                frames,
                hframes,
                vframes,
                animated: canAnimate,
                durationMs: canAnimate ? frames * 1000 / fps : 0,
                legacyOffsetX: legacyFullSheetX ? (imageWidth - frameWidth) / 2 : 0,
                legacyOffsetY: legacyFullSheetY ? (imageHeight - frameHeight) / 2 : 0
            };
        }

        stateHasFrameAnimation(layerState) {
            if (this.stateHasAnimateToMouseSheet(layerState)) return true;
            const hframes = Math.max(1, Math.floor(Number(layerState.hframes) || 1));
            const vframes = Math.max(1, Math.floor(Number(layerState.vframes) || 1));
            const frames = Math.max(1, Math.floor(Number(layerState.frames) || hframes * vframes));
            const speed = Math.max(0, Number(layerState.animation_speed) || 0);
            return frames > 1
                && speed > 0
                && (hframes > 1 || vframes > 1 || Math.ceil(frames / hframes) > 1)
                && layerState.non_animated_sheet !== true;
        }

        hasReviewedActions() {
            return this.isLayeredActive() && this.layeredMetadata?.reviewed_actions?.version === 1;
        }

        reviewedPick(group) {
            const list = this.layeredMetadata?.reviewed_actions?.groups?.[group] || [];
            const choices = list.filter(index => index !== this._reviewedLast?.[group]);
            const pool = choices.length ? choices : list;
            if (!pool.length) return null;
            const index = pool[Math.floor(Math.random() * pool.length)];
            (this._reviewedLast ||= {})[group] = index;
            return index;
        }

        reviewedIdleFailure(resource, index) {
            const failure = resource?.failures.get(index);
            if (failure && performance.now() >= failure.expires) {
                resource.failures.delete(index);
                return null;
            }
            return failure;
        }

        reviewedEntryIndices(data) {
            const initial = this.trackedLoopSelection(data, 0).index;
            const limit = Math.min(6, data.frames.length);
            if (data.playback === 'once') return Array.from({ length: limit }, (_, i) => (initial + i) % data.frames.length);
            const loop = data.loop || {};
            const end = Math.max(1, Math.min(data.duration_ms, Number(loop.end_ms) || data.duration_ms));
            const start = Math.max(0, Math.min(end - 1, Number(loop.start_ms) || 0));
            const overlap = Math.max(0, Math.min((end - start) / 3, Number(loop.crossfade_ms) || 0));
            const firstTime = start + overlap, cycle = end - firstTime, fadeAt = cycle - overlap;
            const indices = new Set();
            let elapsed = 0;
            // Visit actual sample boundaries, including both sides of a crossfade.
            for (let step = 0; step < limit * 2 + 2 && indices.size < limit; step++) {
                const selection = this.trackedLoopSelection(data, elapsed);
                for (const index of [selection.index, selection.blendIndex]) {
                    if (index != null && indices.size < limit) indices.add(index);
                }
                const frame = data.frames[selection.index];
                let next = frame.time_ms + frame.duration_ms - firstTime;
                if (overlap && elapsed < fadeAt) next = Math.min(next, fadeAt);
                if (selection.blendIndex != null) {
                    const head = data.frames[selection.blendIndex];
                    next = Math.min(next, fadeAt + head.time_ms + head.duration_ms - start);
                }
                if (next <= elapsed || next >= cycle) break;
                elapsed = next + Number.EPSILON * Math.max(1, end) * 4;
            }
            return Array.from(indices);
        }

        reviewedIdleChoices(healthyOnly = false) {
            const metadata = this.layeredMetadata;
            const list = metadata?.reviewed_actions?.groups?.idle || [];
            return list.filter(index => {
                if (metadata.tracked_animations?.[index]?.playback !== 'loop') return false;
                if (!healthyOnly) return true;
                const entry = this._reviewedIdleEntryFailures?.get(index);
                if (entry?.metadata === metadata && performance.now() < entry.expires) return false;
                const resource = this._reviewedIdleMetadata === metadata ? this._reviewedIdleResources?.get(index) : null;
                return !this.reviewedEntryIndices(metadata.tracked_animations[index]).some(frame => {
                    const failure = this.reviewedIdleFailure(resource, frame);
                    return failure && (failure.count >= 3 || performance.now() < failure.at);
                });
            });
        }

        reviewedChooseIdle() {
            const healthy = this.reviewedIdleChoices(true);
            const choices = healthy.length ? healthy : this.reviewedIdleChoices();
            // Independent entry choice: repetition is allowed, no forced alternation.
            return choices.length ? choices[Math.floor(Math.random() * choices.length)] : 0;
        }

        cancelReviewedRequests(release = false) {
            // A released slot may still own playback while its home entry is decoding.
            if (!release && (this._reviewedPreparing || this._reviewedRetry) && this._trackedPlayback?.reviewedSlot
                && !this.layeredSlotStack().includes(this._trackedPlayback.reviewedSlot)) {
                this._reviewedSlotNeedsSync = this.layeredMetadata;
            }
            this._reviewedRequest = (this._reviewedRequest || 0) + 1;
            this._reviewedWarmGeneration = (this._reviewedWarmGeneration || 0) + 1;
            this._reviewedPreparing = false; this._reviewedPreparingSlot = null; this._reviewedPreparingEmotion = null;
            this._reviewedPreparingRequest = null;
            this._reviewedPreparingDrag = null;
            this._reviewedQueued = null;
            this._reviewedRetry = null;
            this._reviewedRecovery = null;
            this._reviewedIdleSince = null;
            if (release) {
                this._reviewedEntries?.clear();
                this._reviewedIdleResources?.clear();
                this._reviewedRetainedIdleIndex = null;
                this._reviewedEntryMetadata = this._reviewedIdleMetadata = null;
                this._reviewedSessionMetadata = null;
                this._reviewedTransition = null;
                this._reviewedVisit = null;
                this._reviewedVisitPermit = null;
                this._reviewedHoldLast = false;
                this._reviewedReturnDeadline = null;
                this._reviewedIdleEntryFailures = null;
                this._reviewedClearEmotionMetadata = null;
                this._reviewedSlotNeedsSync = null;
                this._reviewedSlotHomePolicy = null;
                this._reviewedLast = null;
                this._reviewedHiddenAt = null;
                this._reviewedBodyFrozenAt = null;
            }
        }

        reviewedActivity() {
            try { return window.getReviewedPNGTuberActivity?.() || null; } catch (_) { return null; }
        }

        reviewedLeisureEligible(activity = this.reviewedActivity()) {
            return activity?.proactiveEnabled === false && activity?.owner === true && !activity.busy
                && !this.isSpeaking && !this._dragState && !this._touchZoomState
                && !this._reviewedVisit && !this.currentEmotion;
        }

        reviewedDragEligible(options) {
            const gesture = options.dragGesture;
            return Boolean(gesture && ((gesture === this._dragState && gesture.moved)
                || (gesture === this._touchZoomState && gesture.changed)));
        }

        releaseReviewedDrag(gesture) {
            if (!gesture) return;
            let cancelled = false;
            if (this._reviewedPreparingDrag?.gesture === gesture) {
                cancelled = true;
                this._reviewedEntries?.delete(this._reviewedPreparingDrag.index);
                this._reviewedRequest = (this._reviewedRequest || 0) + 1;
                this._reviewedPreparing = false; this._reviewedPreparingSlot = null; this._reviewedPreparingEmotion = null;
                this._reviewedPreparingRequest = null;
                this._reviewedPreparingDrag = null;
            }
            if (this._reviewedQueued?.options.source === 'reviewed-drag'
                && this._reviewedQueued.options.dragGesture === gesture) { this._reviewedQueued = null; cancelled = true; }
            if (this._reviewedRetry?.options?.source === 'reviewed-drag'
                && this._reviewedRetry.options.dragGesture === gesture) { this._reviewedRetry = null; cancelled = true; }
            if (cancelled) this.flushReviewedSlotSync();
        }

        reviewedLeisureDelay() {
            const delay = this.layeredMetadata?.reviewed_actions?.leisure_idle_ms;
            return Number.isFinite(delay) && delay >= 0 ? delay : 30000;
        }

        reviewedActionComplete(playback, elapsed) {
            const last = playback.data.frames.length - 1;
            return elapsed >= playback.data.duration_ms
                && (playback.lastIndex === last || playback.failed.has(last));
        }

        requestReviewedState(index, options = {}) {
            if (this._renderingPaused || this._reviewedHidden || !this.hasReviewedActions()) return false;
            if (options.reviewedSlot && this.layeredSlotStack().at(-1) !== options.reviewedSlot) return false;
            const idleIndices = this.layeredMetadata.reviewed_actions.groups.idle || [];
            if (options.returnToIdle) {
                if (idleIndices.includes(this.layeredStateIndex)) {
                    this.currentEmotion = null;
                    this.activeLayeredEmotionIndex = null;
                    this.layeredSlotHomeIndex = this.layeredStateIndex;
                    this._reviewedSlotHomePolicy = null;
                    this.cancelReviewedRequests();
                    this.applyReviewedPlaybackOptions(options, true);
                    if (this.isSpeaking && !this.layeredSlotStack().includes(this._trackedPlayback?.reviewedSlot)) {
                        const home = this.layeredSlotHomeIndex;
                        this.syncLayeredSpeechSlot();
                        this.layeredSlotHomeIndex = home;
                        this._reviewedSlotHomePolicy = null;
                    }
                    return true;
                }
                index = this.reviewedChooseIdle();
                options = { ...options, returnToIdle: false, reviewedIdleEntry: true };
            }
            const metadata = this.layeredMetadata, data = metadata.tracked_animations?.[index];
            if (!data) return false;
            const visitOnly = ['visit-leave', 'visit-return'].includes(this.layeredStateCatalog().find(row => row.state_index === index)?.group);
            if (visitOnly && (!options.visitPermit || options.visitPermit !== this._reviewedVisitPermit)) return false;
            if (options.source === 'reviewed-leisure') {
                const inputAt = this.reviewedActivity()?.inputAt || 0;
                options = { ...options, leisureInputAt: options.leisureInputAt ?? inputAt };
                if (options.leisureInputAt !== inputAt || !this.reviewedLeisureEligible()) return false;
            }
            if (options.source === 'reviewed-drag') {
                options = { reviewedSupersededEmotion: this.pendingEmotion, ...options, dragGesture: options.dragGesture || (this._dragState?.moved ? this._dragState : this._touchZoomState) };
                if (!this.reviewedDragEligible(options)) return false;
            }
            const current = this._trackedPlayback;
            if (!options.force && index === this.layeredStateIndex && current?.data === data) {
                if ((options.reviewedIdleEntry || idleIndices.includes(index) || options.emotion || options.returnToDefaultAfterMs !== undefined)
                    && (this._reviewedPreparing || this._reviewedRetry || this._reviewedRecovery || this._reviewedQueued)) this.cancelReviewedRequests();
                if (!/^slot(:|-)/.test(String(options.source || ''))) {
                    if (this.pendingEmotion && this.pendingEmotion === options.reviewedSupersededEmotion) this.clearPendingEmotion();
                    this.layeredSlotHomeIndex = index;
                    this.layeredTransientSlots = [];
                    current.reviewedSlot = null;
                    this._reviewedSlotHomePolicy = null;
                    this._reviewedSlotNeedsSync = null;
                }
                this.applyReviewedPlaybackOptions(options);
                return true;
            }
            const elapsed = performance.now() - this.layeredAnimationStart;
            if (!options.force && current?.data.playback === 'once' && !this.reviewedActionComplete(current, elapsed)) {
                this._reviewedQueued = { index, options, metadata };
                if (this._reviewedRecovery) this._reviewedRecovery = null;
                return true;
            }
            // Keep the identity across retries: a newer queue item can target the same clip.
            if (!Object.prototype.hasOwnProperty.call(options, 'reviewedQueueEntry')) {
                options = { ...options, reviewedQueueEntry: this._reviewedQueued || null };
            }
            const token = (this._reviewedRequest || 0) + 1;
            this._reviewedRequest = token;
            this._reviewedRetry = null;
            this._reviewedRecovery = null;
            this._reviewedPreparing = true;
            this._reviewedPreparingRequest = { index, options, metadata };
            this._reviewedPreparingSlot = options.reviewedSlot || null;
            this._reviewedPreparingEmotion = options.emotion
                ? { name: options.emotion, options: options.emotionOptions ?? { durationMs: options.returnToDefaultAfterMs }, metadata }
                : (options.source === 'slot-home' && index === this.activeLayeredEmotionIndex);
            this._reviewedPreparingDrag = options.source === 'reviewed-drag' ? { gesture: options.dragGesture, index } : null;
            const inputAt = options.leisureInputAt ?? (this.reviewedActivity()?.inputAt || 0);
            const ownerIsCurrent = () => (!options.reviewedSlot || this.layeredSlotStack().at(-1) === options.reviewedSlot)
                && (options.source !== 'slot-home' || !this.layeredSlotStack().length)
                && (options.source !== 'reviewed-drag' || this.reviewedDragEligible(options))
                && (!visitOnly || options.visitPermit === this._reviewedVisitPermit)
                && (options.source !== 'reviewed-leisure' || (this.reviewedLeisureEligible() && (this.reviewedActivity()?.inputAt || 0) === inputAt));
            this.prepareReviewedEntry(index).then(entries => {
                if (this.layeredMetadata !== metadata || this._reviewedRequest !== token || !this.hasReviewedActions()) return;
                if (this._renderingPaused || this._reviewedHidden || !ownerIsCurrent()) {
                    this._reviewedPreparing = false; this._reviewedPreparingSlot = null; this._reviewedPreparingEmotion = null;
                    this._reviewedPreparingRequest = null;
                    this._reviewedPreparingDrag = null;
                    if (options.source === 'slot-home' && this._reviewedQueued === options.reviewedQueueEntry) this._reviewedQueued = null;
                    this.flushReviewedSlotSync();
                    return;
                }
                if (options.emotion && this.emotionBlockedBySpeech()) {
                    // Speech may take the current track while this emotion decodes.
                    this.setEmotion(options.emotion, options.emotionOptions ?? { durationMs: options.returnToDefaultAfterMs });
                    return;
                }
                if (options.reviewedHomePolicy?.deadline != null && performance.now() >= options.reviewedHomePolicy.deadline) {
                    this._reviewedPreparing = false; this._reviewedPreparingSlot = null; this._reviewedPreparingEmotion = null;
                    this._reviewedPreparingRequest = null;
                    this._reviewedPreparingDrag = null;
                    this._reviewedSlotHomePolicy = null;
                    this.layeredSlotHomeIndex = this.reviewedChooseIdle();
                    this.requestReviewedState(this.layeredSlotHomeIndex, { force: true, reviewedIdleEntry: true, source: 'slot-home' });
                    return;
                }
                // Validate before changing the visible state or publishing its event.
                this.validateTrackedAnimation(data);
                // Initial-entry failure may schedule recovery while this request decodes.
                this._reviewedRecovery = null;
                const canvas = this.canvasElement;
                if (canvas) {
                    const snapshot = document.createElement('canvas');
                    snapshot.width = canvas.width; snapshot.height = canvas.height;
                    snapshot.getContext('2d').drawImage(canvas, 0, 0);
                    this._reviewedTransition = { snapshot, at: performance.now() };
                }
                this._reviewedPreparing = false; this._reviewedPreparingSlot = null; this._reviewedPreparingEmotion = null;
                this._reviewedPreparingRequest = null;
                this._reviewedPreparingDrag = null;
                if (this._reviewedQueued === options.reviewedQueueEntry) this._reviewedQueued = null;
                this._reviewedLeisureInputAt = inputAt;
                if (idleIndices.includes(index)) {
                    this._reviewedIdleEntryFailures?.delete(index);
                }
                const homePolicy = options.reviewedHomePolicy;
                const restoresEmotion = homePolicy?.metadata === metadata && homePolicy.index === index
                    && this.currentEmotion && this.activeLayeredEmotionIndex === index;
                const slotHome = this.layeredSlotStack().includes(options.reviewedSlot) ? this._reviewedSlotHomePolicy : null;
                const homeFinished = slotHome && !slotHome.holdLast && slotHome.deadline == null
                    && this._trackedPlayback?.data === metadata.tracked_animations[slotHome.index]
                    && this._trackedPlayback.data.playback === 'once'
                    && this.reviewedActionComplete(this._trackedPlayback, performance.now() - this.layeredAnimationStart);
                const homeEmotion = slotHome?.metadata === metadata && slotHome.index === this.activeLayeredEmotionIndex && this.currentEmotion;
                const homeExpired = homeEmotion && (homeFinished || (slotHome.deadline != null && performance.now() >= slotHome.deadline));
                if (homeExpired) {
                    this.currentEmotion = null; this.activeLayeredEmotionIndex = null;
                    this.layeredSlotHomeIndex = this.reviewedChooseIdle();
                    this._reviewedSlotHomePolicy = null;
                }
                const preservesHomeEmotion = homeEmotion && !homeExpired;
                if (options.emotion) { this.currentEmotion = options.emotion; this.activeLayeredEmotionIndex = index; }
                else if (idleIndices.includes(index) && !restoresEmotion && !preservesHomeEmotion) {
                    this.currentEmotion = null; this.activeLayeredEmotionIndex = null;
                }
                this.setLayeredStateIndex(index, {
                    source: options.source || 'reviewed', reviewedCommit: true,
                    emotion: options.emotion, returnToDefaultAfterMs: options.returnToDefaultAfterMs,
                    reviewedEntries: entries, reviewedHomePolicy: options.reviewedHomePolicy, reviewedSlot: options.reviewedSlot,
                    reviewedSupersededEmotion: options.reviewedSupersededEmotion
                });
                // A state-event listener may have accepted a newer direct request synchronously.
                if (this._reviewedRequest !== token || this.layeredMetadata !== metadata) return;
                this._reviewedIdleSince = null;
                this._reviewedPreserveIdleSince = null;
                this._reviewedIdleCycle = 0;
                if (idleIndices.includes(index) && !restoresEmotion && this.isSpeaking && !this.hasPendingReviewedAction()
                    && !this.layeredSlotStack().includes(this._trackedPlayback?.reviewedSlot)) {
                    const home = this.layeredSlotHomeIndex;
                    this.syncLayeredSpeechSlot();
                    this.layeredSlotHomeIndex = home;
                    this._reviewedSlotHomePolicy = null;
                    if (this._reviewedRequest !== token || this.layeredMetadata !== metadata) return;
                }
                // A fallback loop cannot wait for a one-shot completion to hand off newer work.
                if (this._reviewedQueued && (idleIndices.includes(index)
                    || (data.playback === 'loop' && this._reviewedReturnDeadline == null))) this.finishReviewedAction();
            }).catch(error => {
                if (this._reviewedRequest !== token || this.layeredMetadata !== metadata) return;
                this._reviewedPreparing = false; this._reviewedPreparingSlot = null; this._reviewedPreparingEmotion = null;
                this._reviewedPreparingRequest = null;
                this._reviewedPreparingDrag = null;
                if (this._renderingPaused || this._reviewedHidden || !ownerIsCurrent()) {
                    if (options.source === 'slot-home' && this._reviewedQueued === options.reviewedQueueEntry) this._reviewedQueued = null;
                    this.flushReviewedSlotSync();
                    return;
                }
                const attempts = (options.retryAttempt || 0) + 1;
                if (attempts < 3) {
                    this._reviewedRetry = { index, metadata, options: { ...options, force: true, retryAttempt: attempts },
                        at: performance.now() + 250 * 2 ** (attempts - 1) };
                } else {
                    // A failed fallback must settle, not create an every-frame request loop.
                    if (this._reviewedQueued === options.reviewedQueueEntry) this._reviewedQueued = null;
                    if (options.reviewedSlot?.kind === 'click' && this._trackedPlayback?.reviewedSlot !== options.reviewedSlot) {
                        // An entry that never took ownership must not dismiss the visible emotion.
                        this.clearLayeredTransientSlot('click');
                    } else if (this._reviewedQueued) {
                        this._reviewedRetry = { handoff: true, at: performance.now() + 1000 };
                    } else if (this._reviewedSlotNeedsSync === metadata) {
                        this.flushReviewedSlotSync();
                    } else if (!idleIndices.includes(index) && !options.failureFallback) {
                        this._reviewedRetry = { index: this.reviewedChooseIdle(), options: { force: true, reviewedIdleEntry: true, failureFallback: true }, at: performance.now() + 1000 };
                    } else {
                        this._reviewedIdleEntryFailures ??= new Map();
                        this._reviewedIdleEntryFailures.set(index, { metadata, expires: performance.now() + 30000 });
                        this._reviewedRecovery = { at: performance.now() + (this.reviewedIdleChoices(true).length ? 250 : 5000) };
                    }
                    if (!this.isSpeaking) this.flushPendingEmotion();
                }
                console.warn('[PNGTuber] reviewed entry unavailable; retaining current pose', error);
            });
            return true;
        }

        applyReviewedPlaybackOptions(options, newPlayback = false) {
            if (options.emotion) {
                this.currentEmotion = options.emotion;
                this.activeLayeredEmotionIndex = this.layeredStateIndex;
            }
            if (!newPlayback && !options.emotion && options.returnToDefaultAfterMs === undefined && !options.reviewedHomePolicy) return;
            if (this.layeredStateReturnTimer) clearTimeout(this.layeredStateReturnTimer);
            this.layeredStateReturnTimer = null;
            const policy = options.reviewedHomePolicy;
            this._reviewedHoldLast = policy ? policy.holdLast : options.returnToDefaultAfterMs === 0;
            const delay = Number(options.returnToDefaultAfterMs);
            this._reviewedReturnDeadline = policy ? policy.deadline : Number.isFinite(delay) && delay > 0 ? performance.now() + delay : null;
            this.scheduleReviewedReturn();
        }

        scheduleReviewedReturn() {
            if (!this.hasReviewedActions()) return;
            if (this.layeredStateReturnTimer) clearTimeout(this.layeredStateReturnTimer);
            this.layeredStateReturnTimer = null;
            const deadline = this._reviewedReturnDeadline, playback = this._trackedPlayback;
            if (deadline == null || this._renderingPaused || this._reviewedHidden) return;
            const remaining = deadline - performance.now();
            if (remaining <= 0) { this.tryReviewedDeadline(); return; }
            this.layeredStateReturnTimer = setTimeout(() => {
                this.layeredStateReturnTimer = null;
                if (this._trackedPlayback !== playback || this._reviewedReturnDeadline !== deadline
                    || this._renderingPaused || this._reviewedHidden) return;
                this.tryReviewedDeadline();
            }, remaining);
        }

        tryReviewedDeadline(timestamp = performance.now()) {
            if (!this.hasReviewedActions() || this._renderingPaused || this._reviewedHidden
                || this._reviewedPreparing || this._reviewedRetry || this._reviewedRecovery || this._reviewedReturnDeadline == null
                || timestamp < this._reviewedReturnDeadline) return false;
            // Timer and render-clock expiry share precedence: accepted newer work wins.
            return this.finishReviewedAction();
        }

        seedReviewedEntry(entries = []) {
            const playback = this._trackedPlayback;
            for (const [offset, item] of entries.entries()) {
                const i = item.index ?? offset;
                playback.cache.set(i, item.image);
                if (item.patch) playback.mouthPatches.set(playback.data.frames[i].mouth_patch.image, item.patch);
            }
        }

        finishReviewedAction() {
            const next = this._reviewedQueued;
            if (next && this.requestReviewedState(next.index, { ...next.options, force: true })) return true;
            // A recovered visit can invalidate a queued visit-only request. Do not strand the old action.
            return this.requestReviewedState(0, { force: true, returnToIdle: true });
        }

        retainReviewedIdle(index) {
            if (this._reviewedRetainedIdleIndex === index) return;
            this._reviewedRetainedIdleIndex = index;
            for (const [other, resource] of this._reviewedIdleResources || []) {
                if (other === index) continue;
                const entries = new Set(this.reviewedEntryIndices(resource.data));
                for (const frame of resource.cache.keys()) if (!entries.has(frame)) resource.cache.delete(frame);
                const used = new Set([...entries].map(index => resource.data.frames[index].mouth_patch?.image));
                for (const patch of resource.patches.keys()) if (!used.has(patch)) resource.patches.delete(patch);
                resource.bytes = Math.min(6, resource.data.frames.length) * ((resource.data.width || 720) * (resource.data.height || 960) * 4 + 16384);
            }
        }

        reviewedIdleResources(index) {
            const metadata = this.layeredMetadata;
            if (!this.hasReviewedActions() || !metadata.reviewed_actions.groups.idle?.includes(index)) return null;
            const data = metadata.tracked_animations[index];
            if (!data || data.playback !== 'loop') return null;
            // Only the opted-in idle clips share decoded frames across state changes.
            // Reserve conservatively for RGBA bodies and their small speech plates.
            const frames = index === this._reviewedRetainedIdleIndex ? data.frames.length : Math.min(6, data.frames.length);
            const bytes = frames * ((data.width || 720) * (data.height || 960) * 4 + 16384);
            const budget = 512 * 1024 * 1024 - 80 * 1024 * 1024;
            if (this._reviewedIdleMetadata !== metadata) {
                this._reviewedIdleMetadata = metadata;
                this._reviewedIdleResources = new Map();
            }
            const resources = this._reviewedIdleResources;
            const reserved = [...resources.entries()].reduce((sum, [key, item]) => sum + (key === index ? 0 : item.bytes), 0);
            if (bytes + reserved > budget) {
                resources.delete(index);
                return null;
            }
            if (resources.has(index)) { resources.get(index).bytes = bytes; return resources.get(index); }
            const item = { metadata, index, data, bytes, cache: new Map(), patches: new Map(), pending: new Map(), failures: new Map() };
            resources.set(index, item);
            return item;
        }

        loadReviewedIdleFrame(resource, index, base) {
            if (resource.cache.has(index)) return Promise.resolve({ image: resource.cache.get(index),
                patch: resource.patches.get(resource.data.frames[index].mouth_patch?.image) });
            if (resource.pending.has(index)) return resource.pending.get(index);
            const failure = this.reviewedIdleFailure(resource, index);
            if (failure && (failure.count >= 3 || performance.now() < failure.at)) return Promise.reject(new Error('idle frame retry deferred'));
            const generation = this._reviewedWarmGeneration;
            const frame = resource.data.frames[index];
            const patch = resource.data.speech_mouth_patches && frame.mouth_patch;
            const ready = Promise.all([loadReviewedImageElement(resolveSiblingAsset(base, frame.image)),
                patch ? loadReviewedImageElement(resolveSiblingAsset(base, patch.image)) : Promise.resolve(null)
            ]).then(([image, mouthPatch]) => {
                if (!this._renderingPaused && !this._reviewedHidden && generation === this._reviewedWarmGeneration
                    && this.layeredMetadata === resource.metadata && this._reviewedIdleMetadata === resource.metadata
                    && (resource.index === this._reviewedRetainedIdleIndex || this.reviewedEntryIndices(resource.data).includes(index))) {
                    resource.failures.delete(index);
                    resource.cache.set(index, image);
                    if (mouthPatch) resource.patches.set(patch.image, mouthPatch);
                }
                return { image, patch: mouthPatch };
            }).catch(error => {
                const count = (resource.failures.get(index)?.count || 0) + 1;
                resource.failures.set(index, { count, at: performance.now() + 250 * 2 ** (count - 1), expires: performance.now() + 30000 });
                throw error;
            }).finally(() => resource.pending.delete(index));
            resource.pending.set(index, ready);
            return ready;
        }

        warmReviewedIdle(index) {
            const resource = this.reviewedIdleResources(index);
            if (!resource || resource.warming || this._renderingPaused || this._reviewedHidden
                || performance.now() < (resource.retryAt || 0)) return;
            const frames = this.reviewedEntryIndices(resource.data);
            if (frames.every(frame => resource.cache.has(frame))) return;
            const base = this._trackedPlayback?.baseUrl || this.config.layered_metadata;
            const generation = this._reviewedWarmGeneration;
            let cursor = 0;
            const worker = async () => {
                while (cursor < frames.length && this.layeredMetadata === resource.metadata
                    && this._reviewedIdleMetadata === resource.metadata && this.hasReviewedActions()
                    && generation === this._reviewedWarmGeneration && !this._renderingPaused && !this._reviewedHidden) {
                    const frame = frames[cursor++];
                    if (this.reviewedIdleFailure(resource, frame)?.count >= 3) continue;
                    await this.loadReviewedIdleFrame(resource, frame, base);
                    // Yield between decodes; never enqueue a whole clip on the main thread.
                    await new Promise(resolve => setTimeout(resolve, 0));
                }
            };
            resource.warming = Promise.allSettled([worker(), worker()]).then(results => {
                const failure = results.find(result => result.status === 'rejected');
                if (failure) console.warn('[PNGTuber] idle prewarm deferred', failure.reason);
            }).finally(() => { resource.retryAt = performance.now() + 1000; resource.warming = null; });
        }

        prepareReviewedEntry(index) {
            const metadata = this.layeredMetadata, data = metadata.tracked_animations[index];
            if (this._reviewedEntryMetadata !== metadata) { this._reviewedEntryMetadata = metadata; this._reviewedEntries = new Map(); }
            const cache = this._reviewedEntries;
            if (cache.has(index)) return cache.get(index);
            const base = this._trackedPlayback?.baseUrl || this.config.layered_metadata;
            const idleResource = this.reviewedIdleResources(index);
            const indices = this.reviewedEntryIndices(data);
            const ready = idleResource
                ? Promise.all(indices.map(async index => ({ ...await this.loadReviewedIdleFrame(idleResource, index, base), index })))
                : Promise.all(indices.map(async index => {
                const frame = data.frames[index];
                const [image, patch] = await Promise.all([loadReviewedImageElement(resolveSiblingAsset(base, frame.image)),
                    data.speech_mouth_patches && frame.mouth_patch
                        ? loadReviewedImageElement(resolveSiblingAsset(base, frame.mouth_patch.image)) : null]);
                return { image, patch, index };
            }));
            cache.set(index, ready);
            ready.catch(() => { if (cache.get(index) === ready) cache.delete(index); });
            while (cache.size > 2) cache.delete(cache.keys().next().value);
            return ready;
        }

        reviewedPlaybackTick(timestamp) {
            if (!this.hasReviewedActions() || this._reviewedPreparing || this._renderingPaused || this._reviewedHidden) return;
            const playback = this._trackedPlayback;
            if (!playback) return;
            // Settle an emotion stranded by a replaced request only after transient work releases ownership.
            if (!this.isSpeaking && !this.returnIdleTimer && this.pendingEmotion?.metadata === this.layeredMetadata
                && !this.hasPendingReviewedAction() && !this.layeredSlotStack().length && !this._dragState && !this._touchZoomState
                && this.flushPendingEmotion()) return;
            if (this._reviewedRecovery && timestamp >= this._reviewedRecovery.at && !this._reviewedRetry) {
                if (this._reviewedQueued) { this.finishReviewedAction(); return; }
                if (this.reviewedIdleChoices(true).length) {
                    const index = this.reviewedChooseIdle();
                    this.requestReviewedState(index, { force: true, reviewedIdleEntry: true, failureFallback: true });
                    return;
                }
                this._reviewedRecovery.at = timestamp + 5000;
            }
            if (this._reviewedRetry) {
                const retry = this._reviewedRetry;
                if (timestamp >= retry.at) {
                    this._reviewedRetry = null;
                    if (retry.handoff) this.finishReviewedAction();
                    else if (!this.requestReviewedState(retry.index, retry.options)) this.flushReviewedSlotSync();
                }
                return;
            }
            if (this.tryReviewedDeadline(timestamp)) return;
            const elapsed = timestamp - this.layeredAnimationStart;
            const slot = playback.reviewedSlot;
            if (slot?.kind === 'click' && this.layeredSlotStack().at(-1) === slot
                && (playback.data.playback === 'once' ? this.reviewedActionComplete(playback, elapsed) : elapsed >= playback.data.duration_ms)) {
                if (this._reviewedQueued) {
                    this.layeredTransientSlots = this.layeredSlotStack().filter(item => item !== slot);
                    this.finishReviewedAction();
                } else this.clearLayeredTransientSlot('click');
                return;
            }
            const queued = this._reviewedQueued;
            if (queued && playback.data.playback === 'once' && !queued.warming
                && elapsed >= playback.data.duration_ms - 500 && elapsed < playback.data.duration_ms) {
                // Decode the next entry before the current one-shot reaches its last frame.
                // This prepares resources only; normal request guards still own the handoff.
                queued.warming = true;
                this.prepareReviewedEntry(queued.index).catch(() => {});
            }
            const group = this.layeredStateCatalog().find(x => x.state_index === this.layeredStateIndex)?.group;
            const activity = this.reviewedActivity();
            if (!this._reviewedRecovery && group === 'leisure' && (this.isSpeaking || activity?.proactiveEnabled || activity?.busy
                || (activity?.inputAt || 0) > (this._reviewedLeisureInputAt || 0))) {
                if (this._reviewedQueued) this.finishReviewedAction();
                else this.requestReviewedState(0, { force: true, source: 'reviewed-interrupt', returnToIdle: true });
                return;
            }
            const speakingOwnsPlayback = slot?.kind === 'talking' && this.isSpeaking && this.layeredSlotStack().at(-1) === slot;
            if (!this._reviewedRecovery && playback.data.playback === 'once' && this.reviewedActionComplete(playback, elapsed)
                && (!speakingOwnsPlayback || this._reviewedQueued)
                && (!this._reviewedHoldLast || this._reviewedQueued)
                && this._reviewedReturnDeadline == null) {
                this.finishReviewedAction(); return;
            }
            const idle = group === 'idle';
            if (idle) this._reviewedIdleSince ??= timestamp;
            if (idle && activity?.inputAt && activity.inputAt !== this._reviewedInputAt) {
                this._reviewedInputAt = activity.inputAt;
                this._reviewedIdleSince = Math.max(this._reviewedIdleSince, timestamp - Math.max(0, Date.now() - activity.inputAt));
            }
            const eligible = idle && this.reviewedLeisureEligible(activity);
            if (!eligible) this._reviewedIdleSince = null;
            else {
                this._reviewedIdleSince ??= timestamp;
                if (timestamp - this._reviewedIdleSince >= this.reviewedLeisureDelay()) {
                    const index = this.reviewedPick('leisure');
                    this._reviewedIdleSince = null;
                    if (index !== null) this.requestReviewedState(index, { source: 'reviewed-leisure' });
                    return;
                }
            }
            if (idle && !this._dragState && !this._touchZoomState) {
                const list = this.layeredMetadata.reviewed_actions.groups.idle || [];
                // Warm the other variant only after the active loop is fully resident.
                const data = playback.data, loop = data.loop || {};
                const end = Math.max(1, Math.min(data.duration_ms, Number(loop.end_ms) || data.duration_ms));
                const start = Math.max(0, Math.min(end - 1, Number(loop.start_ms) || 0));
                // Include the head samples used by crossfade, excluding trimmed tails.
                if (data.frames.every((frame, index) => frame.time_ms >= end
                    || frame.time_ms + frame.duration_ms <= start || playback.cache.has(index))) {
                    for (const index of list) if (index !== this.layeredStateIndex) this.warmReviewedIdle(index);
                }
                // The selected idle loops until an actual action/model change.
                // Prewarming prepares a later return; it never schedules a variant switch.
            }
        }

        drawReviewedTransition(ctx, timestamp, snapshot = false) {
            const transition = this._reviewedTransition;
            if (!transition || !this.hasReviewedActions()) return;
            const mix = (timestamp - transition.at) / 80;
            if (mix >= 1) { if (!snapshot) this._reviewedTransition = null; return; }
            ctx.save(); ctx.globalAlpha = Math.max(0, 1 - mix);
            ctx.drawImage(transition.snapshot, 0, 0,
                this.layeredCanvasLogicalWidth, this.layeredCanvasLogicalHeight);
            ctx.restore();
        }

        handleReviewedVisit(msg) {
            if (!this.hasReviewedActions() || !msg?.visit_id || msg.side !== 'guest') return false;
            if (msg.recovery) {
                if (msg.action === 'restored') {
                    // A same-visit snapshot must preserve an accepted departure in flight.
                    if (this._reviewedVisit !== msg.visit_id) this._reviewedVisitPermit = null;
                    this._reviewedVisit = msg.visit_id;
                }
                if (msg.action === 'ended' && this._reviewedVisit === msg.visit_id) {
                    this._reviewedVisit = null; this._reviewedVisitPermit = null;
                }
                return false;
            }
            if (msg.action === 'departed' && this._reviewedVisit !== msg.visit_id) {
                this._reviewedVisit = msg.visit_id;
                const index = this.reviewedPick('visit-leave');
                this._reviewedVisitPermit = {};
                return index !== null && this.requestReviewedState(index, { source: 'reviewed-visit', visitPermit: this._reviewedVisitPermit });
            }
            if (msg.action === 'ended' && this._reviewedVisit === msg.visit_id) {
                this._reviewedVisit = null;
                const index = this.reviewedPick('visit-return');
                this._reviewedVisitPermit = {};
                return index !== null && this.requestReviewedState(index, { source: 'reviewed-visit', visitPermit: this._reviewedVisitPermit });
            }
            return false;
        }

        validateTrackedAnimation(data) {
            if (!data || typeof data !== 'object') throw new Error('invalid tracked animation');
            const frames = data.frames;
            if (!Array.isArray(frames) || !frames.length || frames.length > 2000
                || !Number.isFinite(data.duration_ms) || data.duration_ms <= 0) {
                throw new Error('invalid tracked animation timeline');
            }
            let end = 0;
            for (const frame of frames) {
                if (!Number.isFinite(frame.time_ms) || frame.time_ms < 0 || Math.abs(frame.time_ms - end) > 1e-6
                    || !Number.isFinite(frame.duration_ms) || frame.duration_ms <= 0
                    || !Number.isFinite(frame.x) || !Number.isFinite(frame.y)
                    || typeof frame.image !== 'string' || !frame.image) {
                    throw new Error('invalid tracked animation frame');
                }
                end += frame.duration_ms;
            }
            if (Math.abs(end - data.duration_ms) > 1e-6) throw new Error('tracked animation duration mismatch');
            const crop = data.mouth_crop;
            if (data.lipsync !== false && (!Array.isArray(crop) || crop.length !== 4
                || !crop.every(Number.isFinite) || crop[0] < 0 || crop[1] < 0
                || crop[2] <= 0 || crop[3] <= 0)) throw new Error('invalid mouth crop');
            if ((data.width !== undefined && !(Number.isFinite(data.width) && data.width > 0))
                || (data.height !== undefined && !(Number.isFinite(data.height) && data.height > 0))) {
                throw new Error('invalid tracked animation dimensions');
            }
        }

        validateReviewedMetadata(metadata) {
            if (metadata.reviewed_actions?.version !== 1) return;
            const tracks = metadata.tracked_animations;
            const count = metadata.state_count;
            if (!tracks || !Number.isInteger(count) || count < 1 || !metadata.reviewed_actions.groups
                || !Array.isArray(metadata.state_catalog) || metadata.state_catalog.length !== count) throw new Error('invalid reviewed metadata');
            for (let index = 0; index < count; index++) {
                if (!tracks[index]) throw new Error('missing reviewed track');
                this.validateTrackedAnimation(tracks[index]);
                if (!['once', 'loop'].includes(tracks[index].playback)) throw new Error('invalid reviewed playback');
            }
            const catalog = metadata.state_catalog.map(row => row.state_index);
            if (new Set(catalog).size !== count || catalog.some(index => !Number.isInteger(index) || index < 0 || index >= count)) throw new Error('invalid reviewed catalog');
            for (const list of Object.values(metadata.reviewed_actions.groups)) {
                if (!Array.isArray(list) || new Set(list).size !== list.length
                    || list.some(index => !Number.isInteger(index) || index < 0 || index >= count)) throw new Error('invalid reviewed group');
            }
            const idle = metadata.reviewed_actions.groups.idle;
            if (!Array.isArray(idle) || !idle.length || idle.some(index => tracks[index].playback !== 'loop')) throw new Error('invalid reviewed idle group');
        }

        initializeTrackedPlayback(metadata, baseUrl) {
            if (this._reviewedSessionMetadata !== metadata) {
                this.cancelReviewedRequests(true);
                this._reviewedSessionMetadata = metadata;
                this._reviewedEntries = new Map();
            }
            const data = metadata.tracked_animations?.[this.layeredStateIndex]
                || metadata.tracked_animation;
            if (!data) { this._trackedPlayback = null; return; }
            this.validateTrackedAnimation(data);
            const initialIndex = this.trackedLoopSelection(data, 0).index;
            if (this.hasReviewedActions() && metadata.reviewed_actions.groups.idle.includes(this.layeredStateIndex)) {
                this.retainReviewedIdle(this.layeredStateIndex);
            }
            const idleResource = this.reviewedIdleResources(this.layeredStateIndex);
            this._trackedPlayback = {
                data, baseUrl, cache: data === metadata.tracked_animation && !data.speech_mouth_patches
                    ? new Map([[initialIndex, this.layeredImages.get(0)]]) : new Map(),
                mouthPatches: new Map(),
                pending: new Set(), failed: new Set(), retries: new Map(), lastIndex: initialIndex, initialIndex,
                openness: 0, lastDraw: 0, idleResource
            };
            if (idleResource) {
                this._trackedPlayback.cache = idleResource.cache;
                this._trackedPlayback.mouthPatches = idleResource.patches;
            }
        }

        requestTrackedFrame(index) {
            const playback = this._trackedPlayback;
            if (!playback || playback.cache.has(index) || playback.pending.has(index) || playback.pending.size >= 6) return;
            if (playback.failed.has(index)) {
                if (!playback.idleResource || performance.now() < (playback.retries.get(index)?.expires ?? Infinity)) return;
                playback.failed.delete(index);
                playback.retries.delete(index);
            }
            const retry = playback.retries.get(index);
            if (retry && performance.now() < retry.at) return;
            const onFailure = error => {
                if (this._trackedPlayback !== playback) return;
                const count = (playback.retries.get(index)?.count || 0) + 1;
                playback.retries.set(index, { count, at: performance.now() + 250 * 2 ** (count - 1), expires: performance.now() + 30000 });
                if (count >= 3) playback.failed.add(index);
                console.warn('[PNGTuber] tracked frame unavailable:', index, error);
            };
            playback.pending.add(index);
            const frame = playback.data.frames[index];
            if (playback.idleResource) {
                this.loadReviewedIdleFrame(playback.idleResource, index, playback.baseUrl).catch(onFailure).finally(() => playback.pending.delete(index));
                return;
            }
            const src = resolveSiblingAsset(playback.baseUrl, frame.image);
            const patch = playback.data.speech_mouth_patches && frame.mouth_patch;
            const reviewed = this.hasReviewedActions();
            const loadFrame = reviewed ? loadReviewedImageElement : loadImageElement;
            const patchLoad = patch ? loadFrame(resolveSiblingAsset(playback.baseUrl, patch.image)) : Promise.resolve(null);
            Promise.all([loadFrame(src), patchLoad]).then(async ([image, mouthPatch]) => {
                // Publish body and its matching speech plate together, after both decode.
                if (!reviewed) await Promise.all([image, mouthPatch].filter(Boolean).map(item =>
                    typeof item.decode === 'function' ? item.decode() : Promise.resolve()));
                if (this._trackedPlayback !== playback) return;
                playback.cache.set(index, image);
                if (mouthPatch) playback.mouthPatches.set(patch.image, mouthPatch);
                while (playback.cache.size > 12) {
                    const evicted = [...playback.cache.keys()].find(key => key !== playback.lastIndex && key !== playback.lastSelection?.blendIndex);
                    playback.cache.delete(evicted);
                    const oldPatch = playback.data.frames[evicted].mouth_patch;
                    if (oldPatch && ![...playback.cache.keys()].some(key => playback.data.frames[key].mouth_patch?.image === oldPatch.image)) {
                        playback.mouthPatches.delete(oldPatch.image);
                    }
                }
            }).catch(onFailure).finally(() => playback.pending.delete(index));
        }

        trackedLoopSelection(data, elapsed) {
            if (data.playback === 'once') {
                const time = Math.min(data.duration_ms - 0.001, Math.max(0, elapsed));
                const index = data.frames.findIndex(frame => time < frame.time_ms + frame.duration_ms);
                return { index: index < 0 ? data.frames.length - 1 : index, blendIndex: null, mix: 0 };
            }
            const loop = data.loop || {};
            const end = Math.max(1, Math.min(data.duration_ms, Number(loop.end_ms) || data.duration_ms));
            const start = Math.max(0, Math.min(end - 1, Number(loop.start_ms) || 0));
            const overlap = Math.max(0, Math.min((end - start) / 3, Number(loop.crossfade_ms) || 0));
            const time = start + overlap + Math.max(0, elapsed) % (end - start - overlap);
            const frameAt = (at) => {
                const index = data.frames.findIndex((frame) => at < frame.time_ms + frame.duration_ms);
                return index < 0 ? data.frames.length - 1 : index;
            };
            if (!overlap || time < end - overlap) {
                return { index: frameAt(time), blendIndex: null, mix: 0 };
            }
            const progress = (time - (end - overlap)) / overlap;
            return { index: frameAt(time), blendIndex: frameAt(start + time - (end - overlap)),
                mix: progress * progress * (3 - 2 * progress) };
        }

        classifyTrackedViseme(f1, f2) {
            if (!(Number.isFinite(f1) && Number.isFinite(f2) && f1 > 0 && f2 > f1)) return 'a';
            const vowels = { a: [800, 1400], e: [550, 2100], i: [300, 2600], o: [550, 1000], u: [350, 900] };
            return Object.keys(vowels).reduce((best, key) => {
                const distance = ([first, second]) => Math.log(f1 / first) ** 2 + 1.6 * Math.log(f2 / second) ** 2;
                return distance(vowels[key]) < distance(vowels[best]) ? key : best;
            }, 'a');
        }

        estimateTrackedFormants(bytes, sampleRate) {
            // LPC estimates broad vowel resonances. This is an audio approximation,
            // not phoneme recognition; timed visemes can override it when available.
            const step = Math.max(1, Math.round(sampleRate / 12000));
            const rate = sampleRate / step, count = Math.floor(bytes.length / step);
            if (count < 80) return null;
            const signal = new Float64Array(count);
            let previous = 0;
            for (let i = 0; i < count; i++) {
                const value = (bytes[i * step] - 128) / 128;
                signal[i] = (value - 0.96 * previous) * (0.54 - 0.46 * Math.cos(2 * Math.PI * i / (count - 1)));
                previous = value;
            }
            const order = 16, r = new Float64Array(order + 1);
            for (let lag = 0; lag <= order; lag++) {
                for (let i = lag; i < count; i++) r[lag] += signal[i] * signal[i - lag];
            }
            if (r[0] < 0.00001) return null;
            let a = new Float64Array(order + 1), error = r[0]; a[0] = 1;
            for (let n = 1; n <= order; n++) {
                let value = r[n];
                for (let j = 1; j < n; j++) value += a[j] * r[n - j];
                const reflection = Math.max(-0.98, Math.min(0.98, -value / Math.max(error, 1e-9)));
                const next = a.slice(); next[n] = reflection;
                for (let j = 1; j < n; j++) next[j] = a[j] + reflection * a[n - j];
                a = next; error *= 1 - reflection * reflection;
            }
            const spectrum = [];
            for (let frequency = 175; frequency <= 3200; frequency += 25) {
                let real = 1, imaginary = 0;
                for (let j = 1; j <= order; j++) {
                    const phase = -2 * Math.PI * frequency / rate * j;
                    real += a[j] * Math.cos(phase); imaginary += a[j] * Math.sin(phase);
                }
                spectrum.push({ frequency, power: 1 / Math.max(1e-8, real * real + imaginary * imaginary) });
            }
            const peaks = spectrum.filter((value, i) => i > 0 && i < spectrum.length - 1
                && value.power > spectrum[i - 1].power && value.power >= spectrum[i + 1].power);
            const strongest = values => values.sort((x, y) => y.power - x.power)[0];
            const first = peaks.filter(p => p.frequency >= 200 && p.frequency <= 1000).sort((x, y) => x.frequency - y.frequency)[0];
            if (!first) return null;
            const second = strongest(peaks.filter(p => p.frequency >= Math.max(850, first.frequency + 350) && p.frequency <= 3100));
            return second ? [first.frequency, second.frequency] : null;
        }

        setTrackedVisemeTimeline(cues, startMs = performance.now()) {
            const supported = new Set(['a', 'e', 'i', 'o', 'u', 'closed']);
            if (!Array.isArray(cues) || !Number.isFinite(startMs)) return false;
            let end = 0;
            for (const cue of cues) {
                if (!cue || !supported.has(cue.viseme) || !Number.isFinite(cue.start_ms)
                    || !Number.isFinite(cue.end_ms) || cue.start_ms < end || cue.end_ms <= cue.start_ms) return false;
                end = cue.end_ms;
            }
            this._trackedVisemeTimeline = { cues: cues.map(cue => ({ ...cue })), startMs };
            return true;
        }

        updateTrackedViseme(bytes, analyser, rms, timestamp) {
            const timeline = this._trackedVisemeTimeline;
            if (timeline) {
                const at = timestamp - timeline.startMs;
                const cue = timeline.cues.find(c => at >= c.start_ms && at < c.end_ms);
                this._trackedViseme = cue ? cue.viseme : 'closed';
                this._trackedVisemeSource = 'timed-cues';
                return;
            }
            if (rms < 0.012 || timestamp - (this._trackedVisemeAt || 0) < 65) return;
            this._trackedVisemeAt = timestamp;
            const formants = this.estimateTrackedFormants(bytes, Number(analyser.context?.sampleRate) || 48000);
            if (!formants) return;
            const candidate = this.classifyTrackedViseme(...formants);
            // Require two consecutive votes before switching to prevent vowel chatter.
            if (this._trackedVisemeVote === candidate) this._trackedViseme = candidate;
            else this._trackedVisemeVote = candidate;
            this._trackedVisemeSource = 'audio-estimate';
        }

        drawTrackedVectorMouth(ctx, frame, amount) {
            const rawAngle = Number(frame.mouth_rotation);
            const angle = Number.isFinite(rawAngle) ? Math.max(-0.35, Math.min(0.35, rawAngle)) : 0;
            const perspective = frame.mouth_perspective;
            const bounded = (value, fallback, low, high) => Number.isFinite(value) ? Math.max(low, Math.min(high, value)) : fallback;
            const sx = bounded(perspective?.scale_x, 1, 0.8, 1.12);
            const sy = bounded(perspective?.scale_y, 1, 0.8, 1.12);
            const shear = bounded(perspective?.shear, 0, -0.08, 0.08);
            if (!angle && sx === 1 && sy === 1 && shear === 0) return this.drawTrackedVectorMouthLocal(ctx, frame, amount);
            ctx.save();
            ctx.translate(frame.x, frame.y + 3);
            ctx.rotate(angle);
            if (sx !== 1 || sy !== 1 || shear !== 0) ctx.transform(sx, shear, shear, sy, 0, 0);
            try {
                return this.drawTrackedVectorMouthLocal(ctx, { ...frame, x: 0, y: -3 }, amount);
            } finally {
                ctx.restore();
            }
        }

        drawTrackedVectorMouthLocal(ctx, frame, amount) {
            const playback = this._trackedPlayback;
            if (playback.data.speech_mouth_patches && this.isSpeaking && amount < 0.04) {
                const frown = ['sad', 'angry'].includes(playback.data.mouth_emotion);
                ctx.save(); ctx.globalAlpha = 1; ctx.strokeStyle = '#4b333b'; ctx.lineWidth = 1.2;
                ctx.beginPath(); ctx.moveTo(frame.x - 10, frame.y + 3);
                ctx.quadraticCurveTo(frame.x, frame.y + (frown ? -1 : 7), frame.x + 10, frame.y + 3);
                ctx.stroke(); ctx.restore(); return;
            }
            const profiles = { a: [25, 21, 0.0], e: [30, 11, 0.5], i: [32, 6, 0.8], o: [16, 20, 0.0], u: [12, 12, 0.0], closed: [22, 0.5, 0] };
            const target = profiles[this._trackedViseme] || profiles.a;
            const shape = playback.visemeShape || (playback.visemeShape = target.slice());
            const now = playback.lastDraw || performance.now();
            const dt = Math.max(0, Math.min(80, now - (playback.visemeDrawAt ?? now - 16)));
            playback.visemeDrawAt = now;
            const blend = 1 - Math.exp(-dt / 45);
            for (let i = 0; i < shape.length; i++) shape[i] += (target[i] - shape[i]) * blend;
            const width = shape[0] * (0.88 + amount * 0.12), height = Math.max(0.7, shape[1] * amount);
            const x = frame.x, y = frame.y + 3;
            ctx.save(); ctx.globalAlpha = Math.min(1, amount / 0.12);
            ctx.beginPath(); ctx.ellipse(x, y, width / 2, height / 2, 0, 0, Math.PI * 2);
            ctx.fillStyle = '#69414b'; ctx.fill(); ctx.clip();
            if (height > 4) {
                ctx.fillStyle = '#cb8c96'; ctx.beginPath();
                ctx.ellipse(x, y + height * 0.42, width * 0.35, height * 0.28, 0, 0, Math.PI * 2);ctx.fill();
            }
            if (shape[2] > 0.1) {
                ctx.fillStyle = '#fff5ee';
                ctx.fillRect(x - width / 2, y - height / 2, width, Math.min(height * 0.4, 3.5) * shape[2]);
            }
            ctx.restore();ctx.save();ctx.globalAlpha = Math.min(1, amount / 0.12);
            ctx.strokeStyle = '#4b333b';ctx.lineWidth = 0.9;
            ctx.beginPath();ctx.ellipse(x, y, width / 2, height / 2, 0, 0, Math.PI * 2);ctx.stroke();ctx.restore();
        }

        drawTrackedMouth(ctx, image, frame, amount) {
            if (this._trackedPlayback.data.lipsync === false) return;
            const mouth = this.layeredImages.get(1);
            const playback = this._trackedPlayback;
            const speechPlate = playback.data.speech_mouth_patches === true;
            if ((!mouth && playback.data.mouth_renderer !== 'viseme_v1')
                || (amount < 0.008 && !(speechPlate && this.isSpeaking))) return;
            const patch = speechPlate && frame.mouth_patch;
            const patchImage = patch && playback.mouthPatches.get(patch.image);
            const coverAlpha = speechPlate && this.isSpeaking ? 1 : Math.min(1, amount / 0.18);
            if (patchImage) {
                ctx.save(); ctx.globalAlpha = coverAlpha;
                ctx.drawImage(patchImage, patch.x, patch.y, patch.width, patch.height);
                ctx.restore();
                this.drawTrackedVectorMouth(ctx, frame, amount);
                return;
            }
            ctx.save();
            ctx.globalAlpha = coverAlpha;
            ctx.beginPath();
            const coverWidth = Math.max(42, Math.min(speechPlate ? 96 : 68, (Number(frame.mouth_width) || 32) + 10));
            const coverHeight = Math.max(22, Math.min(speechPlate ? 80 : 40, (Number(frame.mouth_height) || 12) + 10));
            ctx.ellipse(frame.x, frame.y + 1, coverWidth / 2, coverHeight / 2, 0, 0, Math.PI * 2);
            ctx.clip();
            ctx.drawImage(image, frame.x - coverWidth / 2, frame.y - coverHeight / 2 - 7, coverWidth, 7,
                frame.x - coverWidth / 2, frame.y + 1 - coverHeight / 2, coverWidth, coverHeight);
            ctx.restore();
            ctx.save();
            ctx.globalAlpha = Math.min(1, amount / 0.12);
            if (this._trackedPlayback.data.mouth_renderer === 'viseme_v1') {
                ctx.restore();
                this.drawTrackedVectorMouth(ctx, frame, amount);
                return;
            }
            const width = 23 * (0.86 + 0.14 * amount);
            ctx.drawImage(mouth, ...this._trackedPlayback.data.mouth_crop,
                frame.x - width / 2, frame.y - 1.5, width, Math.max(0.8, 16 * amount));
            ctx.restore();
        }

        drawTrackedPlayback(ctx, timestamp, snapshot = false, playbackTicked = false) {
            if (!snapshot && !playbackTicked) this.reviewedPlaybackTick(timestamp);
            const playback = this._trackedPlayback;
            const data = playback.data;
            const bodyTimestamp = this._reviewedBodyFrozenAt ?? timestamp;
            const elapsed = Math.max(0, bodyTimestamp - (this.layeredAnimationStart || bodyTimestamp));
            const selection = snapshot ? (playback.lastSelection || { index: playback.lastIndex, blendIndex: null, mix: 0 })
                : this.trackedLoopSelection(data, elapsed);
            const index = selection.index;
            if (!snapshot) this.requestTrackedFrame(index);
            if (!snapshot && selection.blendIndex !== null) this.requestTrackedFrame(selection.blendIndex);
            // Decode contiguous upcoming samples. Fixed millisecond jumps can skip
            // the very next frame at 24 fps and repeatedly stall on an uncached frame.
            const loop = data.loop || {};
            const end = Math.max(1, Math.min(data.duration_ms, Number(loop.end_ms) || data.duration_ms));
            const start = Math.max(0, Math.min(end - 1, Number(loop.start_ms) || 0));
            const overlap = Math.max(0, Math.min((end - start) / 3, Number(loop.crossfade_ms) || 0));
            let aheadElapsed = elapsed, ahead = selection;
            for (let step = 0; !snapshot && step < 5; step++) {
                const once = data.playback === 'once';
                const phase = once ? Math.min(aheadElapsed, data.duration_ms - 0.001)
                    : start + overlap + aheadElapsed % (end - start - overlap);
                const frame = data.frames[ahead.index];
                let boundary = Math.min(frame.time_ms + frame.duration_ms, once ? data.duration_ms : end);
                if (!once && overlap && phase < end - overlap) boundary = Math.min(boundary, end - overlap);
                let delta = boundary - phase;
                if (ahead.blendIndex !== null) {
                    const head = data.frames[ahead.blendIndex];
                    const headPhase = start + phase - (end - overlap);
                    delta = Math.min(delta, head.time_ms + head.duration_ms - headPhase);
                }
                aheadElapsed += Math.max(0, delta) + 0.001;
                ahead = this.trackedLoopSelection(data, aheadElapsed);
                this.requestTrackedFrame(ahead.index);
                if (ahead.blendIndex !== null) this.requestTrackedFrame(ahead.blendIndex);
            }
            if (!snapshot && playback.cache.has(index)) playback.lastIndex = index;
            const image = playback.cache.get(playback.lastIndex) || this.layeredImages.get(0);
            const frame = data.frames[playback.cache.has(playback.lastIndex) ? playback.lastIndex : playback.initialIndex];
            if (!image) return false;
            // Keep the loaded idle body visible until the requested action has a decoded frame.
            if (!playback.cache.size) {
                ctx.save();
                const padding = Number(this.layeredCanvasPadding) || 0;
                ctx.translate(padding, padding);
                ctx.drawImage(image, 0, 0, this.layeredMetadata.canvas.width, this.layeredMetadata.canvas.height);
                ctx.restore();
                return true;
            }
            const dt = Math.min(80, Math.max(0, timestamp - (playback.lastDraw || timestamp)));
            if (!snapshot) playback.lastDraw = timestamp;
            const target = this.isSpeaking && !(data.mouth_renderer === 'viseme_v1' && this._trackedViseme === 'closed')
                ? (this.lipSyncFrame ? this.lipSyncMouthOpen : (this.speakingMouthOpen ? 0.7 : 0))
                : 0;
            const tau = target > playback.openness ? 42 : 78;
            if (!snapshot) {
                playback.openness += (Math.max(0, Math.min(1, target)) - playback.openness) * (1 - Math.exp(-dt / tau));
                // Below the existing quiet-render threshold no mouth is visible.
                if (this.hasReviewedActions() && !this.isSpeaking && playback.openness < 0.001) playback.openness = 0;
            }
            const amount = playback.openness;
            const padding = Number(this.layeredCanvasPadding) || 0;
            const blendImage = selection.blendIndex === null ? null : playback.cache.get(selection.blendIndex);
            const mix = blendImage ? selection.mix : 0;
            if (!snapshot) playback.lastSelection = { index: playback.lastIndex,
                blendIndex: mix ? selection.blendIndex : null, mix, timestamp };
            if (!mix) {
                ctx.save();
                ctx.translate(padding, padding);
                if (data.width && data.height) {
                    ctx.scale(this.layeredMetadata.canvas.width / data.width,
                        this.layeredMetadata.canvas.height / data.height);
                }
                ctx.drawImage(image, 0, 0);
                this.drawTrackedMouth(ctx, image, frame, amount);
                ctx.restore();
                this.drawReviewedTransition(ctx, snapshot ? (selection.timestamp ?? timestamp) : timestamp, snapshot);
                return true;
            }
            const scratch = snapshot ? document.createElement('canvas')
                : playback.mixCanvas || (playback.mixCanvas = document.createElement('canvas'));
            const hasTrackSize = data.width && data.height;
            const width = Number(hasTrackSize ? data.width : this.layeredMetadata.canvas.width);
            const height = Number(hasTrackSize ? data.height : this.layeredMetadata.canvas.height);
            if (scratch.width !== width) scratch.width = width;
            if (scratch.height !== height) scratch.height = height;
            const mixContext = scratch.getContext('2d');
            const drawSample = (body, sample, weight) => {
                mixContext.clearRect(0, 0, scratch.width, scratch.height);
                mixContext.drawImage(body, 0, 0);
                this.drawTrackedMouth(mixContext, body, sample, amount);
                ctx.globalAlpha = weight;
                ctx.drawImage(scratch, 0, 0);
            };
            ctx.save();
            ctx.translate(padding, padding);
            if (hasTrackSize) ctx.scale(this.layeredMetadata.canvas.width / data.width, this.layeredMetadata.canvas.height / data.height);
            drawSample(image, frame, 1 - mix);
            if (mix > 0) {
                ctx.globalCompositeOperation = 'lighter';
                drawSample(blendImage, data.frames[selection.blendIndex], mix);
            }
            ctx.restore();
            this.drawReviewedTransition(ctx, snapshot ? (selection.timestamp ?? timestamp) : timestamp, snapshot);
            return true;
        }

        hasMotionLayersForCurrentState(stateName = this.state || 'idle') {
            if (!this.isLayeredActive()) return false;
            if (this._trackedPlayback) return true;
            if (this.stateHasModelMotion(stateName) || this.layeredPointerNeedsFrame()) return true;
            const layers = Array.isArray(this.layeredMetadata.layers) ? this.layeredMetadata.layers : [];
            return layers.some((layer) => {
                if (!this.shouldRenderLayer(layer, stateName)) return false;
                const layerState = this.layerStateForRender(layer, stateName);
                return this.stateHasMotion(layerState)
                    || this.plusStateHasPhysics(layerState)
                    || (this.stateHasRemixPhysics(layerState)
                        && (this.layeredRuntimeFeatureEnabled('physics_v2') || this.layeredPhysicsNeedsFrame()));
            });
        }

        // 当前状态是否有"有效帧率超过空闲地板"的贴图动画：
        // sheet 帧率 = animation_speed × REMIX_FRAME_SPEED_MULTIPLIER，
        // 超过 PNGTUBER_ANIMATION_IDLE_FPS 时 30fps 采样会持续丢帧，需保持 rAF。
        _layeredStateHasFastSheetAnimation(stateName = this.state || 'idle') {
            if (!this.layeredRuntimeFeatureEnabled('sprite_sheet_animation')) return false;
            const layers = Array.isArray(this.layeredMetadata && this.layeredMetadata.layers)
                ? this.layeredMetadata.layers : [];
            return layers.some((layer) => {
                if (!this.shouldRenderLayer(layer, stateName)) return false;
                const layerState = this.layerStateForRender(layer, stateName);
                if (!layerState || !this.stateHasFrameAnimation(layerState)) return false;
                const speed = Math.max(0, Number(layerState.animation_speed) || 0);
                return speed * REMIX_FRAME_SPEED_MULTIPLIER > PNGTUBER_ANIMATION_IDLE_FPS;
            });
        }

        // 动画循环是否需要 rAF 满帧：拖拽/触摸缩放、说话相关帧、非 idle 状态、
        // 指针/物理仍需逐帧、弹簧未静定、高速贴图动画、或换装/拖拽释放后的
        // 满帧余温。否则以 PNGTUBER_ANIMATION_IDLE_FPS 定时器低频驱动（避免
        // rAF 请求把 Blink 主帧调度顶到显示器刷新率——live2d round-2 同款策略）。
        _layeredAnimationNeedsFullRate(timestamp) {
            const boostNow = Number.isFinite(timestamp)
                ? timestamp
                : ((typeof performance !== 'undefined' && typeof performance.now === 'function') ? performance.now() : Date.now());
            if (this._interactiveBoostUntil && boostNow < this._interactiveBoostUntil) return true;
            if (this.hasReviewedActions()) {
                if (this.isSpeaking || this._trackedPlayback?.openness > 0.001 || this.isDragging
                    || this._dragState || this._touchZoomState
                    || this._edgeSnapAnimationFrame || this._edgeSnapResolve
                    || this._reviewedTransition) return true;
                const playback = this._trackedPlayback;
                return !!playback && this.trackedLoopSelection(playback.data, timestamp - this.layeredAnimationStart).mix > 0;
            }
            try {
                // 页面级豁免（demo/模型管理器等）：与 VRM/MMD governor 的豁免对齐
                if (window.__NEKO_DISABLE_AVATAR_IDLE_THROTTLE__ === true) return true;
                if (this.isDragging || this._dragState || this._touchZoomState
                    || this._edgeSnapAnimationFrame || this._edgeSnapResolve) return true;
                if (this.isSpeaking || this.lipSyncFrame || this.talkingHopFrame || this.speakingBounceFrame) return true;
                if ((this.state || 'idle') !== 'idle') return true;
                if (typeof this.layeredPointerNeedsFrame === 'function' && this.layeredPointerNeedsFrame(timestamp)) return true;
                if (typeof this.layeredPhysicsNeedsFrame === 'function' && this.layeredPhysicsNeedsFrame(timestamp)) return true;
                const motion = this.remixModelMotionState;
                if (motion && (Math.abs(motion.x || 0) > 0.02 || Math.abs(motion.y || 0) > 0.02 || Math.abs(motion.yVel || 0) > 1)) return true;
                if (this._layeredFullRateHoldUntil && timestamp < this._layeredFullRateHoldUntil) return true;
                if (this._layeredStateHasFastSheetAnimation()) return true;
            } catch (_) { return true; }
            return false;
        }

        // ═══════ 帧率总闸与空闲低频 tick 模式（对齐 live2d-core / vrm-manager / mmd-core）═══════

        // 排一帧辅助动画：Electron Pet 走 frame-pacing.requestPacedFrame（返回取消函数），
        // 其它页面或未加载 frame-pacing 时退回原生 requestAnimationFrame（返回数字句柄）。
        _schedulePacedFrame(callback) {
            const pacing = window.nekoFramePacing;
            if (pacing && typeof pacing.requestPacedFrame === 'function') {
                return pacing.requestPacedFrame(callback);
            }
            return requestAnimationFrame(callback);
        }

        _cancelPacedFrame(handle) {
            if (!handle) return;
            if (typeof handle === 'function') {
                try { handle(); } catch (_) {}
                return;
            }
            cancelAnimationFrame(handle);
        }

        // 用户配置的目标帧率；负数/非法值一律按 60，0 = 不限帧（跟随 VSync）
        _resolveConfiguredTargetFps() {
            const raw = typeof window.targetFrameRate === 'number' ? Number(window.targetFrameRate) : 60;
            return Number.isFinite(raw) && raw >= 0 ? raw : 60;
        }

        // 静止地板帧率：不超过用户配置；配置为 0（不限帧）时仍压到地板省 CPU
        _resolveIdleFps() {
            const configured = this._resolveConfiguredTargetFps();
            return configured === 0 ? PNGTUBER_ANIMATION_IDLE_FPS : Math.min(PNGTUBER_ANIMATION_IDLE_FPS, configured);
        }

        // 活动态应改用定时器驱动的帧率（Pet 窗口且配置帧率明显低于显示器刷新率时由
        // frame-pacing.js 给出）；null = 留在 rAF 驱动
        _resolveActiveTimerTickFps() {
            const pacing = window.nekoFramePacing;
            if (!pacing || typeof pacing.activeTimerTickFps !== 'function') return null;
            const fps = Number(pacing.activeTimerTickFps(this._resolveConfiguredTargetFps()));
            return Number.isFinite(fps) && fps > 0 ? fps : null;
        }

        // rAF 驱动下实际执行的帧率上限（与 live2d / vrm / mmd 的同名方法对称）
        _resolveRafCapFps(fps) {
            const requested = Number(fps);
            const pacing = window.nekoFramePacing;
            if (!pacing || typeof pacing.rafCapFps !== 'function') return requested;
            const capped = Number(pacing.rafCapFps(requested));
            return Number.isFinite(capped) && capped >= 0 ? capped : requested;
        }

        _hasActiveInteractionForPacing() {
            const now = (typeof performance !== 'undefined' && typeof performance.now === 'function') ? performance.now() : Date.now();
            if (this._interactiveBoostUntil && now < this._interactiveBoostUntil) {
                return true;
            }
            return !!(
                this.isSpeaking
                || this.lipSyncFrame
                || this.speakingBounceFrame
                || this.speakingBounceStart
                || this.talkingHopFrame
                || this.talkingHopStart
                || this._edgeSnapAnimationFrame
                || this._edgeSnapResolve
                || this.isDragging
                || this._dragState
                || this._touchZoomState
            );
        }

        _syncIdleTickStateFromLoops() {
            const loopTimerFps = (this.layeredAnimationFrame && this._layeredAnimationDriveMode === 'timer' && this._layeredAnimationTickFps > 0)
                ? this._layeredAnimationTickFps
                : (!this.layeredAnimationFrame && this.layeredBreathingFrame && this._layeredBreathingDriveMode === 'timer' && this._layeredBreathingTickFps > 0)
                    ? this._layeredBreathingTickFps
                    : null;
            if (loopTimerFps != null) {
                // 无论是 30fps 空闲分层循环还是 20fps 呼吸循环，一旦进入说话/口型同步/弹跳/边缘回弹/拖拽等活跃交互，
                // 绝不把 _idleTickFps 压在空闲地板上，否则 60Hz 普通屏上的辅助动画会被 frame-pacing 降帧卡顿。
                // 高刷 Pet 屏上改报 activeTimerTickFps（配置帧率），60Hz 普通屏上置 false 放行原生 rAF。
                if (this._hasActiveInteractionForPacing()) {
                    const activeTimerFps = this._resolveActiveTimerTickFps();
                    if (activeTimerFps != null) {
                        this._idleTickMode = true;
                        this._idleTickFps = activeTimerFps;
                    } else {
                        this._idleTickMode = false;
                        this._idleTickFps = null;
                    }
                    return;
                }
                this._idleTickMode = true;
                this._idleTickFps = loopTimerFps;
                return;
            }
            this._idleTickMode = false;
            this._idleTickFps = null;
        }

        _scheduleLayeredAnimationTimer(tick, fps) {
            if (this.layeredAnimationFrame) {
                if (this._layeredAnimationDriveMode === 'timer') {
                    clearTimeout(this.layeredAnimationFrame);
                } else {
                    cancelAnimationFrame(this.layeredAnimationFrame);
                }
                this.layeredAnimationFrame = null;
            }
            const requested = Number(fps);
            const tickFps = Number.isFinite(requested) && requested > 0 ? requested : this._resolveIdleFps();
            this._layeredAnimationDriveMode = 'timer';
            this._layeredAnimationTickFps = tickFps;
            this._lastLayeredRenderTime = 0;
            this._nextLayeredRenderTime = 0;
            const intervalMs = Math.max(4, Math.round(1000 / Math.max(1, tickFps)));
            this.layeredAnimationFrame = setTimeout(() => tick(performance.now()), intervalMs);
            this._syncIdleTickStateFromLoops();
        }

        _enterIdleTickMode(fps) {
            const requested = Number(fps);
            const tickFps = Number.isFinite(requested) && requested > 0 ? requested : this._resolveIdleFps();
            if (this._layeredAnimationDriveMode === 'timer' && this.layeredAnimationFrame) {
                if (this._layeredAnimationTickFps === tickFps) {
                    this._syncIdleTickStateFromLoops();
                    return;
                }
                clearTimeout(this.layeredAnimationFrame);
                this.layeredAnimationFrame = null;
                if (this._layeredAnimationTick) {
                    this._scheduleLayeredAnimationTimer(this._layeredAnimationTick, tickFps);
                } else {
                    this._layeredAnimationDriveMode = null;
                    this._layeredAnimationTickFps = null;
                    this._syncIdleTickStateFromLoops();
                }
                return;
            }
            if (this._renderingPaused || this._reviewedHidden || !this.isLayeredActive()) return;
            if (!this.layeredAnimationFrame || !this._layeredAnimationTick) return;
            if (this._layeredAnimationDriveMode === 'timer') {
                clearTimeout(this.layeredAnimationFrame);
            } else {
                cancelAnimationFrame(this.layeredAnimationFrame);
            }
            this.layeredAnimationFrame = null;
            this._scheduleLayeredAnimationTimer(this._layeredAnimationTick, tickFps);
        }

        _exitIdleTickMode(restartRaf = true) {
            if (!this._idleTickMode && this._layeredAnimationDriveMode !== 'timer') return;
            if (this._layeredAnimationDriveMode === 'timer' && this.layeredAnimationFrame) {
                clearTimeout(this.layeredAnimationFrame);
                this.layeredAnimationFrame = null;
                this._layeredAnimationDriveMode = null;
                this._layeredAnimationTickFps = null;
            }
            this._lastLayeredRenderTime = 0;
            this._nextLayeredRenderTime = 0;
            if (restartRaf && !this._renderingPaused && !this._reviewedHidden &&
                this.isLayeredActive() && this._layeredAnimationTick &&
                !this.layeredAnimationFrame && this.hasMotionLayersForCurrentState()) {
                this._layeredAnimationDriveMode = 'raf';
                this._layeredAnimationTickFps = null;
                this._idleTickMode = false;
                this._idleTickFps = null;
                this.layeredAnimationFrame = requestAnimationFrame(this._layeredAnimationTick);
                return;
            }
            this._syncIdleTickStateFromLoops();
        }

        // 帧率设置变更：有活动按新配置（Pet 高刷屏可留在定时器驱动）重排；空闲按新地板换周期
        applyTargetFrameRate() {
            this._lastLayeredRenderTime = 0;
            this._nextLayeredRenderTime = 0;
            if (this._renderingPaused || this._reviewedHidden || !this.isLayeredActive()) return;
            if (this.layeredBreathingFrame && this._layeredBreathingDriveMode === 'timer') {
                const configured = this._resolveConfiguredTargetFps();
                this._layeredBreathingTickFps = configured === 0
                    ? PNGTUBER_BREATHING_IDLE_FPS
                    : Math.min(PNGTUBER_BREATHING_IDLE_FPS, configured);
            }
            if (!this.layeredAnimationFrame || !this._layeredAnimationTick) {
                this._syncIdleTickStateFromLoops();
                return;
            }
            if (this._layeredAnimationNeedsFullRate(performance.now())) {
                const timerFps = this._resolveActiveTimerTickFps();
                if (timerFps != null) {
                    this._enterIdleTickMode(timerFps);
                } else {
                    this._exitIdleTickMode(true);
                }
            } else {
                this._enterIdleTickMode(this._resolveIdleFps());
            }
        }

        startLayeredAnimationLoop(options = {}) {
            if (this._renderingPaused || this._reviewedHidden || this._trackedPlayback?.entryPending) return;
            this.startLayeredBreathingLoop();
            if (this.layeredAnimationFrame) {
                // 已在低频定时器驱动中且此刻需要满帧：立即升频（Pet 高刷屏改换配置帧率周期，否则切 rAF）
                if (this._layeredAnimationDriveMode === 'timer' && this._layeredAnimationTick &&
                    this._layeredAnimationNeedsFullRate(performance.now())) {
                    const activeTimerFps = this._resolveActiveTimerTickFps();
                    if (activeTimerFps != null) {
                        this._enterIdleTickMode(activeTimerFps);
                    } else {
                        this._exitIdleTickMode(true);
                    }
                }
                return;
            }
            if (!this.isLayeredActive() || !this.hasMotionLayersForCurrentState()) return;
            if (!options.preserveTimeline || !this.layeredAnimationStart) {
                this.layeredAnimationStart = performance.now();
            }
            this._lastLayeredRenderTime = 0;
            this._nextLayeredRenderTime = 0;
            const tick = (timestamp) => {
                if (this._layeredAnimationTick !== tick) return;
                this.layeredAnimationFrame = null;
                if (this._renderingPaused || this._reviewedHidden || !this.isLayeredActive()) {
                    this.stopLayeredAnimationLoop();
                    return;
                }
                // 隐藏标签页跳过 canvas 绘制但保持链条（timer 驱动路径专用；
                // rAF 路径在隐藏标签页本身就会被浏览器暂停）
                if (!(typeof document !== 'undefined' && document.hidden)) {
                    let shouldDraw = true;
                    if (this._layeredAnimationDriveMode === 'raf') {
                        const configuredFps = this._resolveConfiguredTargetFps();
                        const capFps = this._resolveRafCapFps(configuredFps);
                        const loosened = capFps !== configuredFps;
                        if (capFps > 0) {
                            const frameInterval = 1000 / capFps;
                            if (loosened) {
                                if (this._nextLayeredRenderTime <= 0 || timestamp - this._nextLayeredRenderTime > frameInterval * 4) {
                                    this._nextLayeredRenderTime = timestamp;
                                }
                                if (timestamp < this._nextLayeredRenderTime) {
                                    shouldDraw = false;
                                } else {
                                    this._nextLayeredRenderTime += frameInterval;
                                    this._lastLayeredRenderTime = timestamp;
                                }
                            } else {
                                this._nextLayeredRenderTime = 0;
                                if (this._lastLayeredRenderTime > 0 &&
                                    timestamp >= this._lastLayeredRenderTime &&
                                    timestamp - this._lastLayeredRenderTime < frameInterval * 0.9) {
                                    shouldDraw = false;
                                } else {
                                    this._lastLayeredRenderTime = timestamp;
                                }
                            }
                        } else {
                            this._nextLayeredRenderTime = 0;
                            this._lastLayeredRenderTime = timestamp;
                        }
                    }
                    if (shouldDraw) {
                        this.drawLayeredState(this.state || 'idle', timestamp);
                    }
                }
                if (this._layeredAnimationTick !== tick || this._renderingPaused || this._reviewedHidden || this.layeredAnimationFrame) {
                    return;
                }
                if (!this.hasMotionLayersForCurrentState()) {
                    this.stopLayeredAnimationLoop();
                    return;
                }
                if (this._layeredAnimationNeedsFullRate(timestamp)) {
                    const hiddenPointer = typeof document !== 'undefined' && document.hidden
                        && (this.layeredPointer?.dirty || this.layeredPointer?.settling);
                    const activeTimerFps = hiddenPointer ? null : this._resolveActiveTimerTickFps();
                    if (activeTimerFps != null) {
                        this._scheduleLayeredAnimationTimer(tick, activeTimerFps);
                    } else {
                        this._layeredAnimationDriveMode = 'raf';
                        this._layeredAnimationTickFps = null;
                        this._idleTickMode = false;
                        this._idleTickFps = null;
                        this.layeredAnimationFrame = requestAnimationFrame(tick);
                    }
                } else {
                    this._scheduleLayeredAnimationTimer(tick, this._resolveIdleFps());
                }
            };
            this._layeredAnimationTick = tick;
            const activeTimerFps = this._resolveActiveTimerTickFps();
            if (activeTimerFps != null) {
                this._scheduleLayeredAnimationTimer(tick, activeTimerFps);
            } else {
                this._layeredAnimationDriveMode = 'raf';
                this._layeredAnimationTickFps = null;
                this._idleTickMode = false;
                this._idleTickFps = null;
                this.layeredAnimationFrame = requestAnimationFrame(tick);
            }
        }

        restartLayeredAnimationLoop(options = {}) {
            this.stopLayeredAnimationLoop();
            this.startLayeredAnimationLoop(options);
        }

        layeredBreathingEnabled() {
            if (!this.isLayeredActive()) return false;
            const features = this.layeredMetadata && this.layeredMetadata.runtime_features;
            if (features && typeof features === 'object' && features.layered_breathing === false) return false;
            return this.isLayeredActive();
        }

        updateOverlayPositionsForAnimation(timestamp = performance.now()) {
            const minIntervalMs = 120;
            if (this.lastOverlayPositionUpdateAt && timestamp - this.lastOverlayPositionUpdateAt < minIntervalMs) return;
            this.lastOverlayPositionUpdateAt = timestamp;
            this.updateLockIconPosition();
        }

        applyAnimationTransform(timestamp = performance.now()) {
            if (this.lastAnimationTransformAt === timestamp) return;
            this.lastAnimationTransformAt = timestamp;
            this.applyTransform(timestamp);
        }

        currentLayeredBreathingTransform(timestamp = performance.now()) {
            if (!this.layeredBreathingEnabled()) return { y: 0, scaleX: 1, scaleY: 1 };
            if (!this.layeredBreathingStart) return { y: 0, scaleX: 1, scaleY: 1 };
            // A short inhale, longer exhale and a quiet rest. Vary the rate
            // continuously so a looping metronome isn't visible at rest.
            const t = Math.max(0, (timestamp - this.layeredBreathingStart) / 1000);
            const phase = (t / 5.6 + 0.06 * Math.sin(t * 0.31) + 0.025 * Math.sin(t * 0.79)) % 1;
            const breath = p => {
                if (p <= 0 || p >= 0.9) return 0;
                const lift = p < 0.36 ? p / 0.36 : (0.9 - p) / 0.54;
                return lift * lift * (3 - 2 * lift);
            };
            const depth = 0.82 + 0.18 * Math.cos(t * 0.43);
            return {
                y: 0,
                scaleX: 1 + 0.0016 * depth * breath(phase),
                scaleY: 1 + 0.0028 * depth * breath(phase - 0.035)
            };
        }

        startLayeredBreathingLoop() {
            if (this._renderingPaused) return;
            if (this.layeredBreathingFrame || !this.layeredBreathingEnabled()) return;
            this.layeredBreathingStart = this.layeredBreathingStart || performance.now();
            // 呼吸是 0.32Hz 正弦（峰值速度 ~2.6px/s），全程用 20fps 定时器驱动即可：
            // 视觉与满帧 rAF 无差，且不会让 Blink 以显示器刷新率空跑主帧。
            // 拖拽/说话等高频视觉各自的路径会直接调 applyTransform，不依赖本循环。
            const resolveBreathingFps = () => {
                const configured = this._resolveConfiguredTargetFps();
                return configured === 0
                    ? PNGTUBER_BREATHING_IDLE_FPS
                    : Math.min(PNGTUBER_BREATHING_IDLE_FPS, configured);
            };
            // 页面级豁免（demo/模型管理器等）：保持原 rAF 满帧驱动
            const breathingUsesTimer = window.__NEKO_DISABLE_AVATAR_IDLE_THROTTLE__ !== true;
            const tick = (timestamp) => {
                if (this._layeredBreathingTick !== tick) return;
                this.layeredBreathingFrame = null;
                if (this._renderingPaused || !this.layeredBreathingEnabled() || !this.container || this.container.style.display === 'none') {
                    this.stopLayeredBreathingLoop();
                    return;
                }
                // 纯浏览器隐藏标签页跳过绘制但保持链条（rAF 暂停语义的近似；
                // Electron 宠物窗禁用了节流，不受影响）
                if (!(typeof document !== 'undefined' && document.hidden)) {
                    this.applyAnimationTransform(timestamp);
                    this.updateOverlayPositionsForAnimation(timestamp);
                }
                if (this._layeredBreathingTick !== tick || this._renderingPaused || this.layeredBreathingFrame) {
                    return;
                }
                if (breathingUsesTimer) {
                    const breathingFps = resolveBreathingFps();
                    this._layeredBreathingDriveMode = 'timer';
                    this._layeredBreathingTickFps = breathingFps;
                    this.layeredBreathingFrame = setTimeout(
                        () => tick(performance.now()),
                        Math.max(4, Math.round(1000 / Math.max(1, breathingFps)))
                    );
                    this._syncIdleTickStateFromLoops();
                } else {
                    this._layeredBreathingDriveMode = 'raf';
                    this._layeredBreathingTickFps = null;
                    this.layeredBreathingFrame = this._schedulePacedFrame(tick);
                    this._syncIdleTickStateFromLoops();
                }
            };
            this._layeredBreathingTick = tick;
            if (breathingUsesTimer) {
                const breathingFps = resolveBreathingFps();
                this._layeredBreathingDriveMode = 'timer';
                this._layeredBreathingTickFps = breathingFps;
                this.layeredBreathingFrame = setTimeout(
                    () => tick(performance.now()),
                    Math.max(4, Math.round(1000 / Math.max(1, breathingFps)))
                );
                this._syncIdleTickStateFromLoops();
            } else {
                this._layeredBreathingDriveMode = 'raf';
                this._layeredBreathingTickFps = null;
                this.layeredBreathingFrame = this._schedulePacedFrame(tick);
                this._syncIdleTickStateFromLoops();
            }
        }

        stopLayeredBreathingLoop() {
            if (this.layeredBreathingFrame) {
                if (this._layeredBreathingDriveMode === 'timer') {
                    clearTimeout(this.layeredBreathingFrame);
                } else {
                    this._cancelPacedFrame(this.layeredBreathingFrame);
                }
                this.layeredBreathingFrame = null;
            }
            this._layeredBreathingDriveMode = null;
            this._layeredBreathingTick = null;
            this._layeredBreathingTickFps = null;
            this.layeredBreathingStart = 0;
            this._syncIdleTickStateFromLoops();
        }

        remixTick(timestamp = performance.now()) {
            return Math.max(0, (timestamp - (this.layeredAnimationStart || timestamp)) / 1000);
        }

        motionValue(amplitude, frequency, timestamp, phase = 0) {
            const amp = Number(amplitude) || 0;
            const freq = Number(frequency) || 0;
            if (!amp || !freq) return 0;
            return Math.sin(this.remixTick(timestamp) * freq + phase) * amp;
        }

        remixStateMotionParams(stateName = this.state || 'idle') {
            const settings = this.currentRemixStateSettings();
            const key = stateName === 'talking' ? 'state_param_mo' : 'state_param_mc';
            const params = settings && typeof settings[key] === 'object' ? settings[key] : null;
            return params || {};
        }

        stateHasModelMotion(stateName = this.state || 'idle') {
            const settings = this.currentRemixStateSettings();
            const animation = String(stateName === 'talking' ? settings.current_mo_anim : (settings.current_mc_anim || '')).toLowerCase();
            // An idle pack must not keep the canvas loop running just for
            // repeating hops. Allow any displacement from speech to settle.
            if (stateName === 'idle' && animation.includes('bouncy')) {
                const motion = this.remixModelMotionState;
                return !!motion && (Math.abs(motion.x) > 0.01 || Math.abs(motion.y) > 0.01);
            }
            if (animation.includes('bouncy') || animation.includes('bounce') || animation.includes('wobble') || animation.includes('float') || animation.includes('squish')) return true;
            const params = this.remixStateMotionParams(stateName);
            return (Math.abs(Number(params.xAmp) || 0) > 0.0001 && Math.abs(Number(params.xFrq) || 0) > 0.0001)
                || (Math.abs(Number(params.yAmp) || 0) > 0.0001 && Math.abs(Number(params.yFrq) || 0) > 0.0001);
        }

        modelMotionTransform(stateName = this.state || 'idle', timestamp = performance.now()) {
            if (!this.remixModelMotionState) {
                this.remixModelMotionState = { x: 0, y: 0, yVel: 0, lastTime: timestamp, lastState: '', oneBounceDone: false };
            }
            const state = this.remixModelMotionState;
            const previousState = state.lastState;
            if (previousState !== stateName) {
                state.lastState = stateName;
                state.oneBounceDone = false;
            }
            const dt = Math.max(0.001, Math.min(0.05, (timestamp - (state.lastTime || timestamp)) / 1000 || 1 / 60));
            state.lastTime = timestamp;
            const params = this.remixStateMotionParams(stateName);
            const settings = this.currentRemixStateSettings();
            const animation = String(stateName === 'talking' ? settings.current_mo_anim : (settings.current_mc_anim || '')).toLowerCase();
            const gravity = Number(params.bounce_gravity) || 575;
            const energy = Number(params.bounce_energy) || 250;
            const targetX = this.motionValue(params.xAmp, params.xFrq, timestamp, 0);
            const targetY = this.motionValue(params.yAmp, params.yFrq, timestamp, 0);

            if (animation.includes('wobble')) {
                state.x += (targetX - state.x) * 0.08;
                state.y += (targetY - state.y) * 0.08;
                state.yVel = 0;
            } else if (animation.includes('float')) {
                state.x += (0 - state.x) * 0.05;
                state.y += (targetY - state.y) * 0.08;
                state.yVel = 0;
            } else if (animation.includes('bouncy') && stateName !== 'idle') {
                if (state.y > -1) state.yVel = -energy;
                state.yVel = Math.max(-90000000, Math.min(90000000, state.yVel + gravity * dt));
                state.y = Math.min(0, state.y + state.yVel * dt);
                state.x += (0 - state.x) * 0.05;
            } else if (animation.includes('one bounce')) {
                if (!state.oneBounceDone && state.y > -16) {
                    state.yVel = -energy;
                    state.oneBounceDone = true;
                }
                state.yVel = Math.max(-90000000, Math.min(90000000, state.yVel + gravity * dt));
                state.y = Math.min(0, state.y + state.yVel * dt);
                state.x += (0 - state.x) * 0.05;
                if (state.y >= -0.01 && state.yVel > 0) {
                    state.y = 0;
                    state.yVel = 0;
                }
            } else if (animation.includes('squish')) {
                state.x += (0 - state.x) * 0.05;
                state.y += (targetY - state.y) * 0.08;
                state.yVel = 0;
            } else {
                state.x += (0 - state.x) * 0.05;
                state.y += (0 - state.y) * 0.05;
                state.yVel = 0;
            }
            return {
                x: state.x,
                y: state.y
            };
        }

        updateLayeredPointer(timestamp = performance.now(), delay = 0.1) {
            const pointer = this.layeredPointer || { x: 0, y: 0, targetX: 0, targetY: 0, active: false, at: 0, lastTime: 0 };
            if (!this.isMouseTrackingEnabled()) {
                pointer.targetX = 0;
                pointer.targetY = 0;
                pointer.clientX = undefined;
                pointer.clientY = undefined;
                pointer.active = false;
            }
            const lastTime = Number(pointer.lastTime) || timestamp;
            const dt = Math.max(0.001, Math.min(0.05, (timestamp - lastTime) / 1000 || 1 / 60));
            pointer.lastTime = timestamp;
            const speed = 1 / Math.max(0.025, Number(delay) || 0.1);
            const follow = 1 - Math.exp(-dt * speed);
            pointer.x += ((Number(pointer.targetX) || 0) - pointer.x) * follow;
            pointer.y += ((Number(pointer.targetY) || 0) - pointer.y) * follow;
            this.layeredPointer = pointer;
            return pointer;
        }

        remixPointerMaxPositionRange(layerState) {
            if (!layerState) return 0;
            return Math.max(
                Math.abs(this.remixNumber(layerState, 'pos_x_min', 0)),
                Math.abs(this.remixNumber(layerState, 'pos_x_max', 0)),
                Math.abs(this.remixNumber(layerState, 'pos_y_min', 0)),
                Math.abs(this.remixNumber(layerState, 'pos_y_max', 0))
            );
        }

        isRemixExplicitEyeLayer(layerState) {
            return !!layerState && (Number(layerState.follow_eye || 0) !== 0
                || Number(layerState.gaze_eye || 0) !== 0
                || Number(layerState.style_eye || 0) !== 0);
        }

        isRemixSmallRangeEyeLayer(layerState) {
            const maxPositionRange = this.remixPointerMaxPositionRange(layerState);
            return this.remixPositionFollowsMouse(layerState)
                && maxPositionRange > 0
                && maxPositionRange <= 6;
        }

        isRemixBlinkLayer(layerState) {
            return !!(layerState && (layerState.effective_should_blink ?? layerState.should_blink));
        }

        remixPointerFollowMultiplier(layerState) {
            if (this.isRemixExplicitEyeLayer(layerState) || this.isRemixSmallRangeEyeLayer(layerState)) {
                return REMIX_EYE_POINTER_FOLLOW_MULTIPLIER;
            }
            return this.isRemixBlinkLayer(layerState) ? REMIX_BLINK_POINTER_FOLLOW_MULTIPLIER : 1;
        }

        remixPointerDelay(layerState, delay) {
            const baseDelay = Math.max(0.025, Number(delay) || 0.1);
            if (this.isRemixExplicitEyeLayer(layerState) || this.isRemixSmallRangeEyeLayer(layerState)) {
                return Math.max(0.025, baseDelay * REMIX_EYE_POINTER_DELAY_MULTIPLIER);
            }
            if (this.isRemixBlinkLayer(layerState)) {
                return Math.max(0.025, baseDelay * REMIX_BLINK_POINTER_DELAY_MULTIPLIER);
            }
            return baseDelay;
        }

        remixTargetFollowMultiplier(layerState) {
            if (this.isRemixExplicitEyeLayer(layerState) || this.isRemixSmallRangeEyeLayer(layerState)) {
                return REMIX_EYE_TARGET_FOLLOW_MULTIPLIER;
            }
            return this.isRemixBlinkLayer(layerState) ? REMIX_BLINK_TARGET_FOLLOW_MULTIPLIER : 1;
        }

        layeredPointerForLayer(layer, layerState, frame, timestamp = performance.now(), delay = 0.1, snapshot = false) {
            const desk = window.AvatarRuntimeHost?.getWorkPose?.(this);
            if (desk) {
                // PNG Y points down. Mouse sheets use distances in the
                // layer's follow range, never the live cursor coordinates.
                const x = desk.x, y = -desk.y;
                return { x, y, active: true,
                    rawX: x * Math.abs(this.remixNumber(layerState, 'pos_x_max')) || 0,
                    rawY: y * Math.abs(this.remixNumber(layerState, 'pos_y_max')) || 0 };
            }
            const pointer = snapshot ? this.layeredPointer : this.updateLayeredPointer(timestamp, delay);
            const clientX = Number(pointer.clientX);
            const clientY = Number(pointer.clientY);
            if (!Number.isFinite(clientX) || !Number.isFinite(clientY) || !this.canvasElement) return pointer;
            const rect = typeof this.canvasElement.getBoundingClientRect === 'function'
                ? this.canvasElement.getBoundingClientRect()
                : null;
            if (!rect || !rect.width || !rect.height) return pointer;
            const canvasWidth = Math.max(1, Number(this.layeredCanvasLogicalWidth) || Number(this.layeredMetadata?.canvas?.width) || 1);
            const canvasHeight = Math.max(1, Number(this.layeredCanvasLogicalHeight) || Number(this.layeredMetadata?.canvas?.height) || 1);
            const padding = Number(this.layeredCanvasPadding) || 0;
            const frameWidth = Number(frame?.dw || layerState?.frame_width || layer?.width) || 1;
            const frameHeight = Number(frame?.dh || layerState?.frame_height || layer?.height) || 1;
            const baseX = (Number(layerState?.x ?? layer?.x) || 0) + (Number(frame?.legacyOffsetX) || 0) + padding;
            const baseY = (Number(layerState?.y ?? layer?.y) || 0) + (Number(frame?.legacyOffsetY) || 0) + padding;
            const layerCenterX = rect.left + ((baseX + frameWidth / 2) / canvasWidth) * rect.width;
            const layerCenterY = rect.top + ((baseY + frameHeight / 2) / canvasHeight) * rect.height;
            const followMultiplier = this.remixPointerFollowMultiplier(layerState);
            const normalizeAxis = (clientValue, centerValue, lowerEdge, upperEdge) => {
                const diff = clientValue - centerValue;
                if (Math.abs(diff) < 0.001) return 0;
                const space = diff >= 0
                    ? Math.max(1, upperEdge - centerValue)
                    : Math.max(1, centerValue - lowerEdge);
                return Math.max(-1, Math.min(1, (diff / space) * followMultiplier));
            };
            const rawX = clientX - layerCenterX;
            const rawY = clientY - layerCenterY;
            return {
                ...pointer,
                rawX,
                rawY,
                x: normalizeAxis(clientX, layerCenterX, 0, window.innerWidth || rect.right),
                y: normalizeAxis(clientY, layerCenterY, 0, window.innerHeight || rect.bottom)
            };
        }

        layeredPointerNeedsFrame(timestamp = performance.now()) {
            if (this.layeredPointer?.dirty || this.layeredPointer?.settling) return true;
            if (window.AvatarRuntimeHost?.getWorkPose?.(this)) return false;
            if (!this.isMouseTrackingEnabled()) return false;
            if (!this.hasLayeredPointerTracking()) return false;
            const pointer = this.layeredPointer || {};
            const age = Math.max(0, (timestamp - (Number(pointer.at) || timestamp)) / 1000);
            return !!pointer.active
                && age < 8
                && (Math.abs((Number(pointer.targetX) || 0) - (Number(pointer.x) || 0)) > 0.001
                    || Math.abs((Number(pointer.targetY) || 0) - (Number(pointer.y) || 0)) > 0.001);
        }

        updateLayeredDragVelocity(dx, dy, timestamp = performance.now()) {
            if (!this.isLayeredActive()) return;
            const lastAt = Number(this.layeredDragVelocity?.at) || timestamp;
            const dt = Math.max(0.008, Math.min(0.08, (timestamp - lastAt) / 1000 || 1 / 60));
            const invScale = 1 / Math.max(0.1, Number(this.config.scale) || 1);
            const nextX = Math.max(-1800, Math.min(1800, (Number(dx) || 0) * invScale / dt));
            const nextY = Math.max(-1800, Math.min(1800, (Number(dy) || 0) * invScale / dt));
            this.layeredDragVelocity = {
                x: Number.isFinite(nextX) ? nextX : 0,
                y: Number.isFinite(nextY) ? nextY : 0,
                at: timestamp
            };
            this.startLayeredAnimationLoop({ preserveTimeline: true });
        }

        resetLayeredDragVelocity(timestamp = performance.now()) {
            this.layeredDragVelocity = { x: 0, y: 0, at: timestamp };
        }

        currentLayeredDragVelocity(timestamp = performance.now()) {
            const velocity = this.layeredDragVelocity || { x: 0, y: 0, at: 0 };
            const age = Math.max(0, (timestamp - (Number(velocity.at) || timestamp)) / 1000);
            const decay = Math.exp(-age * 4.8);
            return {
                x: (Number(velocity.x) || 0) * decay,
                y: (Number(velocity.y) || 0) * decay
            };
        }

        layeredPhysicsNeedsFrame(timestamp = performance.now()) {
            if (this._dragState || this._touchZoomState) return true;
            const drag = this.currentLayeredDragVelocity(timestamp);
            if (Math.hypot(drag.x, drag.y) > 1) return true;
            for (const state of this.layeredPhysicsByLayer.values()) {
                // Pointer layers report remaining motion as they draw.
                // A layer hidden mid-transition mustn't keep the loop alive.
                if (state.pointerSettling != null) continue;
                if (Math.abs(Number(state.x) || 0) > 0.02
                    || Math.abs(Number(state.y) || 0) > 0.02
                    || Math.abs(Number(state.rotation) || 0) > 0.0005
                    || Math.abs(Number(state.stretch) || 0) > 0.0005
                    || Math.abs((Number(state.scaleX) || 1) - 1) > 0.0005
                    || Math.abs((Number(state.scaleY) || 1) - 1) > 0.0005) {
                    return true;
                }
            }
            return false;
        }

        layeredPhysicsKey(layer) {
            return `${layer.sprite_id ?? layer.order ?? 'layer'}:${layer.order ?? 0}`;
        }

        layeredPhysicsDepth(layer, layerState) {
            const chain = Array.isArray(layerState?.parent_chain)
                ? layerState.parent_chain
                : (Array.isArray(layer?.parent_chain) ? layer.parent_chain : []);
            return Math.max(0, chain.length - 1);
        }

        layeredPhysicsRelativePoint(layer, layerState, frame) {
            const canvas = this.layeredMetadata?.canvas || {};
            const canvasWidth = Math.max(1, Number(canvas.width) || this.canvasElement?.width || 1);
            const canvasHeight = Math.max(1, Number(canvas.height) || this.canvasElement?.height || 1);
            const width = Number(frame?.dw || layerState?.frame_width || layer?.width) || 1;
            const height = Number(frame?.dh || layerState?.frame_height || layer?.height) || 1;
            const x = (Number(layerState?.x ?? layer?.x) || 0) + width / 2;
            const y = (Number(layerState?.y ?? layer?.y) || 0) + height / 2;
            return {
                x: Math.max(-1, Math.min(1, (x - canvasWidth / 2) / (canvasWidth / 2))),
                y: Math.max(-1, Math.min(1, (y - canvasHeight / 2) / (canvasHeight / 2)))
            };
        }

        remixLayerOscillationRotation(layerState, timestamp = performance.now(), phase = 0) {
            if (!this.stateHasRemixLayerOscillation(layerState)) return 0;
            const rotFreq = this.remixNumber(layerState, 'rot_frq', 0);
            const rotationDegrees = this.motionValue(this.remixNumber(layerState, 'rdragStr', 0), rotFreq, timestamp, phase);
            const autoRotation = this.remixBool(layerState, 'should_rotate')
                ? this.remixTick(timestamp) * this.remixNumber(layerState, 'should_rot_speed', 0) * 60
                : 0;
            return (rotationDegrees + autoRotation) * Math.PI / 180;
        }

        moveToward(current, target, delta) {
            const step = Math.abs(Number(delta) || 0);
            if (Math.abs(target - current) <= step) return target;
            return current + Math.sign(target - current) * step;
        }

        updateAnimateToMouseFrame(layerState, frame, pointer, physicsState) {
            if (!this.stateHasAnimateToMouseSheet(layerState) || !frame || !pointer) return null;
            const hframes = Math.max(1, Math.floor(Number(frame.hframes) || Number(layerState.hframes) || 1));
            const vframes = Math.max(1, Math.floor(Number(frame.vframes) || Number(layerState.vframes) || 1));
            const rangeX = Math.abs(this.remixNumber(layerState, 'pos_x_max', 0));
            const rangeY = Math.abs(this.remixNumber(layerState, 'pos_y_max', 0));
            // One-dimensional sheets are valid: stateHasAnimateToMouseSheet()
            // enables sheets with only hframes > 1 or only vframes > 1 (e.g. a
            // horizontal look sheet with just pos_x_max). Bail only when neither
            // axis has a follow range; an axis with no range stays on frame 0.
            if (!rangeX && !rangeY) return null;
            const rawX = Number(pointer.rawX) || 0;
            const rawY = Number(pointer.rawY) || 0;
            const dist = Math.hypot(rawX, rawY);
            const dirX = dist > 0.0001 ? rawX / dist : 0;
            const dirY = dist > 0.0001 ? rawY / dist : 0;
            const normX = rangeX ? ((dirX * Math.min(dist, rangeX)) / (2 * rangeX)) + 0.5 : 0;
            const normY = rangeY ? ((dirY * Math.min(dist, rangeY)) / (2 * rangeY)) + 0.5 : 0;
            const targetFrameX = Math.max(0, Math.min(hframes - 1, Math.floor(normX * hframes)));
            const targetFrameY = Math.max(0, Math.min(vframes - 1, Math.floor(normY * vframes)));
            const speed = Math.max(0, this.remixNumber(layerState, 'animate_to_mouse_speed', 1));
            physicsState.frameH = this.moveToward(Number(physicsState.frameH ?? targetFrameX), targetFrameX, speed);
            physicsState.frameV = this.moveToward(Number(physicsState.frameV ?? targetFrameY), targetFrameY, speed);
            if (speed > 0 && (physicsState.frameH !== targetFrameX || physicsState.frameV !== targetFrameY)) {
                physicsState.pointerSettling = true;
            }
            return Math.max(0, Math.min(frame.frames - 1, Math.floor(physicsState.frameV) * hframes + Math.floor(physicsState.frameH)));
        }

        layeredPhysicsTransform(layer, layerState, timestamp = performance.now(), frame = null, snapshot = false, align = false) {
            const hasPhysics = this.stateHasRemixPhysics(layerState);
            const hasMouseSheet = this.stateHasAnimateToMouseSheet(layerState);
            if (!hasPhysics && !hasMouseSheet) {
                return { x: 0, y: 0, rotation: 0, scaleX: 1, scaleY: 1, meshX: 0, meshY: 0, frame: null };
            }
            const key = this.layeredPhysicsKey(layer);
            const tracksPointer = this.stateHasPointerTracking(layerState);
            let state = this.layeredPhysicsByLayer.get(key);
            // An export samples pointer motion without advancing the live
            // interpolation or its stop condition. Only exports copy state.
            if (snapshot && tracksPointer && state) state = { ...state };
            if (!state) {
                state = {
                    x: 0,
                    y: 0,
                    targetX: 0,
                    targetY: 0,
                    velocityDistX: 0,
                    velocityDistY: 0,
                    rotation: 0,
                    stretch: 0,
                    scaleX: 1,
                    scaleY: 1,
                    frameH: null,
                    frameV: null,
                    lastMouseX: null,
                    lastMouseY: null,
                    lastTime: timestamp
                };
                if (!snapshot || !tracksPointer) this.layeredPhysicsByLayer.set(key, state);
            }

            const dt = Math.max(0.001, Math.min(0.05, (timestamp - (state.lastTime || timestamp)) / 1000 || 1 / 60));
            state.lastTime = timestamp;

            const drag = this.currentLayeredDragVelocity(timestamp);
            const dragSpeed = Math.max(0, this.remixNumber(layerState, 'dragSpeed', 0));
            const rotationStrength = this.remixNumber(layerState, 'rdragStr', 0);
            const stretchAmount = this.remixNumber(layerState, 'stretchAmount', 0);
            const physEff = this.remixNumber(layerState, 'phys_eff', 25);
            const mouseDelay = this.remixNumber(layerState, 'mouse_delay', 0.1);
            const pointerDelay = this.remixPointerDelay(layerState, mouseDelay);
            const targetFollowMultiplier = this.remixTargetFollowMultiplier(layerState);
            const pointer = tracksPointer
                ? this.layeredPointerForLayer(layer, layerState, frame, timestamp, pointerDelay, snapshot)
                : { x: 0, y: 0 };
            const followsMouseVelocity = this.remixBool(layerState, 'follow_mouse_velocity');
            let velocity = { mouseDeltaX: 0, mouseDeltaY: 0, distanceX: 0, distanceY: 0, distanceLength: 0 };
            let velocityTargetX = 0, velocityTargetY = 0;
            const rawX = Number(pointer.rawX);
            const rawY = Number(pointer.rawY);
            if (Number.isFinite(rawX) && Number.isFinite(rawY)) {
                const lastMouseX = state.lastMouseX !== null && Number.isFinite(Number(state.lastMouseX)) ? Number(state.lastMouseX) : rawX;
                const lastMouseY = state.lastMouseY !== null && Number.isFinite(Number(state.lastMouseY)) ? Number(state.lastMouseY) : rawY;
                const mouseDeltaX = lastMouseX - rawX;
                const mouseDeltaY = lastMouseY - rawY;
                const distanceX = Math.tanh(mouseDeltaX);
                const distanceY = Math.tanh(mouseDeltaY);
                const distanceLength = Math.hypot(distanceX, distanceY);
                velocityTargetX = -Math.sign(mouseDeltaX) * distanceLength * this.remixNumber(layerState, 'pos_x_max', 0);
                velocityTargetY = -Math.sign(mouseDeltaY) * distanceLength * this.remixNumber(layerState, 'pos_y_max', 0);
                state.lastMouseX = rawX;
                state.lastMouseY = rawY;
                velocity = { mouseDeltaX, mouseDeltaY, distanceX, distanceY, distanceLength };
            }
            // Ending work or disabling tracking can remove raw samples mid-impulse.
            state.velocityDistX += (velocityTargetX - state.velocityDistX) * 0.5;
            state.velocityDistY += (velocityTargetY - state.velocityDistY) * 0.5;

            let desiredX = 0;
            let desiredY = 0;
            let followRotation = 0;
            let followScaleX = 1;
            let followScaleY = 1;
            // A blink can last less than the easing time. A newly shown
            // layer on a resting face must use the settled gaze immediately.
            const alignGaze = align && tracksPointer && !followsMouseVelocity;
            const follow = alignGaze ? 1 : dragSpeed > 0
                ? Math.max(0, Math.min(1, 1 / dragSpeed))
                : Math.max(0, Math.min(1, mouseDelay * targetFollowMultiplier * dt * 60));

            const snapPosition = followsMouseVelocity && this.remixBool(layerState, 'snap_pos');
            if (this.remixPositionFollowsMouse(layerState)) {
                if (followsMouseVelocity) {
                    desiredX = state.velocityDistX;
                    desiredY = state.velocityDistY;
                    if (snapPosition) {
                        if (Math.abs(velocity.distanceX) > 0.5) {
                            state.targetX += (desiredX - state.targetX) * follow;
                        }
                        if (Math.abs(velocity.distanceY) > 0.5) {
                            state.targetY += (desiredY - state.targetY) * follow;
                        }
                    } else {
                        state.targetX += (desiredX - state.targetX) * follow;
                        state.targetY += (desiredY - state.targetY) * follow;
                    }
                } else {
                    const pointerX = this.remixBool(layerState, 'pos_invert_x') ? -pointer.x : pointer.x;
                    const pointerY = this.remixBool(layerState, 'pos_invert_y') ? -pointer.y : pointer.y;
                    const sourceX = this.remixBool(layerState, 'pos_swap_x') ? pointerY : pointerX;
                    const sourceY = this.remixBool(layerState, 'pos_swap_y') ? pointerX : pointerY;
                    desiredX = sourceX < 0
                        ? Math.abs(sourceX) * this.remixNumber(layerState, 'pos_x_min', 0)
                        : sourceX * this.remixNumber(layerState, 'pos_x_max', 0);
                    desiredY = sourceY < 0
                        ? Math.abs(sourceY) * this.remixNumber(layerState, 'pos_y_min', 0)
                        : sourceY * this.remixNumber(layerState, 'pos_y_max', 0);
                    state.targetX += (desiredX - state.targetX) * follow;
                    state.targetY += (desiredY - state.targetY) * follow;
                }
            } else {
                state.targetX += (0 - state.targetX) * follow;
                state.targetY += (0 - state.targetY) * follow;
            }

            if (this.remixRotationFollowsMouse(layerState)) {
                if (followsMouseVelocity) {
                    const velocityDirection = -velocity.mouseDeltaX;
                    if (Math.abs(velocityDirection) > 0.0001) {
                        const minRot = this.remixNumber(layerState, 'rot_min', 0);
                        const maxRot = this.remixNumber(layerState, 'rot_max', 0);
                        const limitDeg = velocityDirection >= 0 ? maxRot : minRot;
                        followRotation = Math.abs(limitDeg) * Math.sign(limitDeg) * Math.PI / 180;
                    }
                } else {
                    const rotationPointer = this.remixBool(layerState, 'rot_invert_x') ? -pointer.x : pointer.x;
                    const minRot = this.remixNumber(layerState, 'rot_min', 0);
                    const maxRot = this.remixNumber(layerState, 'rot_max', 0);
                    const limitDeg = rotationPointer >= 0 ? maxRot : minRot;
                    const targetDeg = Math.abs(rotationPointer) * Math.abs(limitDeg) * Math.sign(limitDeg);
                    followRotation = targetDeg * Math.PI / 180;
                }
            }

            if (this.remixScaleFollowsMouse(layerState)) {
                if (followsMouseVelocity && Math.abs(velocity.mouseDeltaX) + Math.abs(velocity.mouseDeltaY) > 0.0001) {
                    const len = Math.max(0.0001, Math.hypot(velocity.mouseDeltaX, velocity.mouseDeltaY));
                    const sourceX = (velocity.mouseDeltaX / len) / 2;
                    const sourceY = (velocity.mouseDeltaY / len) / 2;
                    const limitX = sourceX >= 0
                        ? this.remixNumber(layerState, 'scale_x_max', 0)
                        : this.remixNumber(layerState, 'scale_x_min', 0);
                    const limitY = sourceY >= 0
                        ? this.remixNumber(layerState, 'scale_y_max', 0)
                        : this.remixNumber(layerState, 'scale_y_min', 0);
                    followScaleX = 1 + Math.abs(sourceX) * limitX;
                    followScaleY = 1 + Math.abs(sourceY) * limitY;
                } else if (!followsMouseVelocity) {
                    const scalePointerX = this.remixBool(layerState, 'scale_invert_x') ? -pointer.x : pointer.x;
                    const scalePointerY = this.remixBool(layerState, 'scale_invert_y') ? -pointer.y : pointer.y;
                    const sourceX = this.remixBool(layerState, 'scale_swap_x') ? scalePointerY : scalePointerX;
                    const sourceY = this.remixBool(layerState, 'scale_swap_y') ? scalePointerX : scalePointerY;
                    const limitX = sourceX >= 0
                        ? this.remixNumber(layerState, 'scale_x_max', 0)
                        : this.remixNumber(layerState, 'scale_x_min', 0);
                    const limitY = sourceY >= 0
                        ? this.remixNumber(layerState, 'scale_y_max', 0)
                        : this.remixNumber(layerState, 'scale_y_min', 0);
                    followScaleX = 1 + Math.abs(sourceX) * limitX;
                    followScaleY = 1 + Math.abs(sourceY) * limitY;
                }
            }

            let targetX = this.remixValue(layerState, 'animate_to_mouse_track_pos', true) === false ? 0 : state.targetX;
            let targetY = this.remixValue(layerState, 'animate_to_mouse_track_pos', true) === false ? 0 : state.targetY;
            targetX -= drag.x * dragSpeed * 0.011;
            targetY -= drag.y * dragSpeed * 0.011;
            if (this.layeredRuntimeFeatureEnabled('physics_v2') && this.remixBool(layerState, 'drag_snap')) {
                const pointerActive = tracksPointer ? !!pointer.active : !!this.layeredPointer?.active;
                if (!pointerActive && Math.hypot(drag.x, drag.y) < 1) {
                    targetX = 0;
                    targetY = 0;
                }
            }
            const previousX = alignGaze ? targetX : state.x;
            const previousY = alignGaze ? targetY : state.y;
            state.x += (targetX - state.x) * follow;
            state.y += (targetY - state.y) * follow;

            const depth = this.layeredPhysicsDepth(layer, layerState);
            const depthFactor = Math.min(2.4, 1 + depth * 0.18);
            const dragLength = ((targetX - previousX) + (targetY - previousY)) * depthFactor;
            const stretchVelocity = dragLength * stretchAmount * 0.01 * (physEff / 200);
            const targetStretch = Math.max(-0.35, Math.min(0.35, stretchVelocity));
            const physicsV2 = this.layeredRuntimeFeatureEnabled('physics_v2');
            const minLimit = this.remixNumber(layerState, physicsV2 ? 'chain_rot_min' : 'rLimitMin', this.remixNumber(layerState, 'rLimitMin', -180)) * Math.PI / 180;
            const maxLimit = this.remixNumber(layerState, physicsV2 ? 'chain_rot_max' : 'rLimitMax', this.remixNumber(layerState, 'rLimitMax', 180)) * Math.PI / 180;
            const chainSoftness = physicsV2
                ? Math.max(0.08, Math.min(1, this.remixNumber(layerState, 'chain_softness', 75) / 100))
                : 1;
            const dragRotationDegrees = dragLength * rotationStrength * (physEff / 200);
            const clampedDragRotation = Math.max(Math.min(minLimit, maxLimit), Math.min(Math.max(minLimit, maxLimit), dragRotationDegrees * Math.PI / 180));
            const targetRotation = followRotation + clampedDragRotation * chainSoftness;

            if (alignGaze) {
                state.rotation = targetRotation;
                state.scaleX = followScaleX;
                state.scaleY = followScaleY;
                if (hasMouseSheet && this.remixNumber(layerState, 'animate_to_mouse_speed', 1) > 0) {
                    state.frameH = state.frameV = null;
                }
            }
            state.rotation += (targetRotation - state.rotation) * 0.15;
            state.stretch += (targetStretch - state.stretch) * 0.15;
            state.scaleX += (followScaleX - state.scaleX) * Math.max(0, Math.min(1, mouseDelay * dt * 60));
            state.scaleY += (followScaleY - state.scaleY) * Math.max(0, Math.min(1, mouseDelay * dt * 60));
            // A velocity target keeps moving after the layer catches it.
            // Snapped layers deliberately hold the last target instead.
            const impulsePending = followsMouseVelocity && !snapPosition
                && (Math.abs(desiredX) > 0.02 || Math.abs(desiredY) > 0.02);
            state.pointerSettling = tracksPointer ? (
                (follow > 0 && (impulsePending || Math.abs(state.x - targetX) > 0.02 || Math.abs(state.y - targetY) > 0.02
                    || (!snapPosition && (Math.abs(state.targetX - desiredX) > 0.02
                        || Math.abs(state.targetY - desiredY) > 0.02))))
                || Math.abs(state.rotation - targetRotation) > 0.0005
                || Math.abs(state.stretch - targetStretch) > 0.0005
                || (mouseDelay > 0 && (Math.abs(state.scaleX - followScaleX) > 0.0005
                    || Math.abs(state.scaleY - followScaleY) > 0.0005))
            ) : null;
            const animatedFrame = this.updateAnimateToMouseFrame(layerState, frame, pointer, state);
            if (!snapshot && state.pointerSettling && this.layeredPointer) this.layeredPointer.settling = true;

            return {
                x: state.x,
                y: state.y,
                rotation: state.rotation,
                scaleX: Math.max(0.1, state.scaleX * (1 - state.stretch)),
                scaleY: Math.max(0.1, state.scaleY * (1 + state.stretch)),
                meshX: state.x * (this.remixNumber(layerState, 'mesh_phys_x', 0) / 100),
                meshY: state.y * (this.remixNumber(layerState, 'mesh_phys_y', 0) / 100),
                frame: animatedFrame
            };
        }

        plusLayerPhysicsTransform(layer, layerState, timestamp = performance.now()) {
            if (!this.plusStateHasPhysics(layerState)) {
                return { x: 0, y: 0, rotation: 0, scaleX: 1, scaleY: 1, meshX: 0, meshY: 0, frame: null };
            }
            const key = `plus:${this.layeredPhysicsKey(layer)}`;
            let state = this.layeredPhysicsByLayer.get(key);
            if (!state) {
                state = {
                    draggerX: 0,
                    draggerY: 0,
                    previousDraggerY: 0,
                    rotation: 0,
                    scaleX: 1,
                    scaleY: 1,
                    lastTime: timestamp
                };
                this.layeredPhysicsByLayer.set(key, state);
            }

            const tick = Math.max(0, (timestamp - (this.layeredAnimationStart || timestamp)) / 1000 * 60);
            const wobbleX = Math.sin(tick * (Number(layerState.xFrq) || 0)) * (Number(layerState.xAmp) || 0);
            const wobbleY = Math.sin(tick * (Number(layerState.yFrq) || 0)) * (Number(layerState.yAmp) || 0);
            const dragSpeed = Math.max(0, Number(layerState.dragSpeed) || 0);
            const follow = dragSpeed > 0 ? Math.max(0, Math.min(1, 1 / dragSpeed)) : 1;
            state.previousDraggerY = state.draggerY;
            state.draggerX += (wobbleX - state.draggerX) * follow;
            state.draggerY += (wobbleY - state.draggerY) * follow;

            const length = state.previousDraggerY - state.draggerY;
            const minLimit = Number(layerState.rLimitMin);
            const maxLimit = Number(layerState.rLimitMax);
            const minDeg = Number.isFinite(minLimit) ? minLimit : -180;
            const maxDeg = Number.isFinite(maxLimit) ? maxLimit : 180;
            const rawRot = length * (Number(layerState.rdragStr) || 0);
            const clampedRot = Math.max(Math.min(minDeg, maxDeg), Math.min(Math.max(minDeg, maxDeg), rawRot));
            const targetRotation = clampedRot * Math.PI / 180;
            let deltaRotation = targetRotation - state.rotation;
            while (deltaRotation > Math.PI) deltaRotation -= Math.PI * 2;
            while (deltaRotation < -Math.PI) deltaRotation += Math.PI * 2;
            state.rotation += deltaRotation * 0.25;

            const yvel = Math.max(-0.35, Math.min(0.35, length * (Number(layerState.stretchAmount) || 0) * 0.01));
            state.scaleX += ((1 - yvel) - state.scaleX) * 0.5;
            state.scaleY += ((1 + yvel) - state.scaleY) * 0.5;

            return {
                x: state.draggerX,
                y: state.draggerY,
                rotation: state.rotation,
                scaleX: Math.max(0.1, state.scaleX),
                scaleY: Math.max(0.1, state.scaleY),
                meshX: 0,
                meshY: 0,
                frame: null
            };
        }

        currentLayerMesh(layer, layerState) {
            if (layerState && layerState.mesh && typeof layerState.mesh === 'object') return layerState.mesh;
            if (layer && layer.mesh && typeof layer.mesh === 'object') return layer.mesh;
            return null;
        }

        layerMeshRuntimeEnabled(layer, layerState) {
            const mesh = this.currentLayerMesh(layer, layerState);
            return this.layeredRuntimeFeatureEnabled('mesh_deformation')
                && !!mesh
                && mesh.valid === true
                && Array.isArray(mesh.vertices)
                && Array.isArray(mesh.uvs)
                && Array.isArray(mesh.triangles)
                && mesh.vertices.length >= 3
                && mesh.uvs.length === mesh.vertices.length
                && mesh.triangles.length > 0;
        }

        meshPointToFrame(point, frame) {
            const x = Number(point?.[0]);
            const y = Number(point?.[1]);
            if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
            const normalized = Math.abs(x) <= 1.5 && Math.abs(y) <= 1.5;
            return {
                x: (normalized ? x * frame.dw : x) - frame.dw / 2,
                y: (normalized ? y * frame.dh : y) - frame.dh / 2
            };
        }

        meshUvToSource(point, frame) {
            const x = Number(point?.[0]);
            const y = Number(point?.[1]);
            if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
            const normalized = Math.abs(x) <= 1.5 && Math.abs(y) <= 1.5;
            return {
                x: frame.sx + (normalized ? x * frame.sw : x),
                y: frame.sy + (normalized ? y * frame.sh : y)
            };
        }

        meshTipPoint(layerState, frame) {
            const rawTip = this.remixValue(layerState, 'tip_point', null);
            const point = Array.isArray(rawTip) ? rawTip : [0.5, 0.5];
            const converted = this.meshPointToFrame(point, frame);
            return converted || { x: 0, y: -frame.dh / 2 };
        }

        deformedMeshDestinations(mesh, layerState, frame, physics) {
            const tip = this.meshTipPoint(layerState, frame);
            const maxDistance = Math.max(1, Math.hypot(frame.dw, frame.dh));
            const meshX = Number(physics?.meshX) || 0;
            const meshY = Number(physics?.meshY) || 0;
            const rotation = (Number(physics?.rotation) || 0) * 0.35;
            return mesh.vertices.map((point) => {
                const base = this.meshPointToFrame(point, frame);
                if (!base) return null;
                const dx = base.x - tip.x;
                const dy = base.y - tip.y;
                const influence = Math.max(0, Math.min(1, Math.hypot(dx, dy) / maxDistance));
                const angle = rotation * influence;
                const cos = Math.cos(angle);
                const sin = Math.sin(angle);
                return {
                    x: tip.x + dx * cos - dy * sin + meshX * influence * REMIX_MESH_DEFORM_STRENGTH,
                    y: tip.y + dx * sin + dy * cos + meshY * influence * REMIX_MESH_DEFORM_STRENGTH
                };
            });
        }

        drawAffineMeshTriangle(ctx, img, source, dest) {
            const denom = source[0].x * (source[1].y - source[2].y)
                + source[1].x * (source[2].y - source[0].y)
                + source[2].x * (source[0].y - source[1].y);
            if (Math.abs(denom) < 0.00001) return false;
            const a = (dest[0].x * (source[1].y - source[2].y)
                + dest[1].x * (source[2].y - source[0].y)
                + dest[2].x * (source[0].y - source[1].y)) / denom;
            const b = (dest[0].y * (source[1].y - source[2].y)
                + dest[1].y * (source[2].y - source[0].y)
                + dest[2].y * (source[0].y - source[1].y)) / denom;
            const c = (dest[0].x * (source[2].x - source[1].x)
                + dest[1].x * (source[0].x - source[2].x)
                + dest[2].x * (source[1].x - source[0].x)) / denom;
            const d = (dest[0].y * (source[2].x - source[1].x)
                + dest[1].y * (source[0].x - source[2].x)
                + dest[2].y * (source[1].x - source[0].x)) / denom;
            const e = (dest[0].x * (source[1].x * source[2].y - source[2].x * source[1].y)
                + dest[1].x * (source[2].x * source[0].y - source[0].x * source[2].y)
                + dest[2].x * (source[0].x * source[1].y - source[1].x * source[0].y)) / denom;
            const f = (dest[0].y * (source[1].x * source[2].y - source[2].x * source[1].y)
                + dest[1].y * (source[2].x * source[0].y - source[0].x * source[2].y)
                + dest[2].y * (source[0].x * source[1].y - source[1].x * source[0].y)) / denom;

            ctx.save();
            ctx.beginPath();
            ctx.moveTo(dest[0].x, dest[0].y);
            ctx.lineTo(dest[1].x, dest[1].y);
            ctx.lineTo(dest[2].x, dest[2].y);
            ctx.closePath();
            ctx.clip();
            ctx.transform(a, b, c, d, e, f);
            ctx.drawImage(img, 0, 0);
            ctx.restore();
            return true;
        }

        drawLayerMesh(ctx, img, layer, layerState, frame, physics) {
            const mesh = this.currentLayerMesh(layer, layerState);
            if (!mesh || !this.layerMeshRuntimeEnabled(layer, layerState)) return false;
            const destinations = this.deformedMeshDestinations(mesh, layerState, frame, physics);
            let drawn = 0;
            for (const triangle of mesh.triangles) {
                if (!Array.isArray(triangle) || triangle.length < 3) continue;
                const i0 = Number(triangle[0]);
                const i1 = Number(triangle[1]);
                const i2 = Number(triangle[2]);
                const dest = [destinations[i0], destinations[i1], destinations[i2]];
                const source = [
                    this.meshUvToSource(mesh.uvs[i0], frame),
                    this.meshUvToSource(mesh.uvs[i1], frame),
                    this.meshUvToSource(mesh.uvs[i2], frame)
                ];
                if (dest.some((point) => !point) || source.some((point) => !point)) continue;
                if (this.drawAffineMeshTriangle(ctx, img, source, dest)) drawn += 1;
            }
            return drawn > 0;
        }

        plusLayerSort(a, b) {
            const aState = this.layerStateForCurrentIndex(a);
            const bState = this.layerStateForCurrentIndex(b);
            return (Number(aState.z_index ?? a.zindex ?? 0) - Number(bState.z_index ?? b.zindex ?? 0))
                || (Number(a.order || 0) - Number(b.order || 0));
        }

        plusLayerParentId(layer) {
            const parentId = layer?.parent_id ?? layer?.parentId;
            return parentId === undefined || parentId === null || String(parentId).trim() === ''
                ? ''
                : String(parentId);
        }

        plusLayerTree(layers, stateName) {
            const allIds = new Set();
            layers.forEach((layer) => this.layerIdentityKeys(layer).forEach((id) => allIds.add(id)));
            const childrenByParent = new Map();
            const roots = [];
            layers
                .filter((layer) => this.shouldRenderLayer(layer, stateName))
                .forEach((layer) => {
                    const parentId = this.plusLayerParentId(layer);
                    if (parentId && allIds.has(parentId)) {
                        if (!childrenByParent.has(parentId)) childrenByParent.set(parentId, []);
                        childrenByParent.get(parentId).push(layer);
                    } else {
                        roots.push(layer);
                    }
                });
            roots.sort((a, b) => this.plusLayerSort(a, b));
            childrenByParent.forEach((items) => items.sort((a, b) => this.plusLayerSort(a, b)));
            return { roots, childrenByParent };
        }

        plusVector(value, fallbackX = 0, fallbackY = 0) {
            if (!Array.isArray(value) || value.length < 2) return [fallbackX, fallbackY];
            const x = Number(value[0]);
            const y = Number(value[1]);
            return [Number.isFinite(x) ? x : fallbackX, Number.isFinite(y) ? y : fallbackY];
        }

        plusLayerTransform(layer, layerState, drawFrame, isRoot = false) {
            const fallbackX = (Number(layerState.x ?? layer.x) || 0) + drawFrame.dw / 2;
            const fallbackY = (Number(layerState.y ?? layer.y) || 0) + drawFrame.dh / 2;
            const node = isRoot
                ? this.plusVector(layerState.node_origin || layer.node_origin, fallbackX, fallbackY)
                : this.plusVector(layerState.local_position || layer.local_position || layerState.position, 0, 0);
            const drawOffset = this.plusVector(
                layerState.draw_offset || layer.draw_offset,
                -drawFrame.dw / 2,
                -drawFrame.dh / 2
            );
            return {
                nodeX: node[0],
                nodeY: node[1],
                drawX: drawOffset[0] + drawFrame.legacyOffsetX,
                drawY: drawOffset[1] + drawFrame.legacyOffsetY
            };
        }

        drawPlusLayerTree(ctx, layers, stateName, timestamp = performance.now()) {
            const modelMotion = this.modelMotionTransform(stateName, timestamp);
            const canvasPadding = Number(this.layeredCanvasPadding) || 0;
            const tree = this.plusLayerTree(layers, stateName);
            tree.roots.forEach((layer) => {
                this.drawPlusLayerNode(ctx, layer, tree.childrenByParent, stateName, timestamp, modelMotion, canvasPadding, true, new Set());
            });
            return true;
        }

        drawPlusLayerNode(ctx, layer, childrenByParent, stateName, timestamp, modelMotion, canvasPadding, isRoot, visited) {
            const layerId = this.primaryLayerId(layer);
            if (!layerId || visited.has(layerId) || visited.size > 64) return;
            visited.add(layerId);
            const img = this.layeredImages.get(layer._imageIndex);
            const children = childrenByParent.get(layerId) || [];
            if (!img) {
                children.forEach((child) => this.drawPlusLayerNode(ctx, child, childrenByParent, stateName, timestamp, modelMotion, canvasPadding, false, visited));
                visited.delete(layerId);
                return;
            }
            const layerState = this.layerStateForCurrentIndex(layer);
            const frame = this.stateFrameInfo(layer, layerState, img, timestamp);
            const physics = this.plusLayerPhysicsTransform(layer, layerState, timestamp);
            const drawFrame = physics.frame === null || physics.frame === undefined
                ? frame
                : this.stateFrameInfo(layer, layerState, img, timestamp, physics.frame);
            const transform = this.plusLayerTransform(layer, layerState, drawFrame, isRoot);
            const layerModelMotion = isRoot && this.remixIgnoresModelBounce(layerState) ? { x: 0, y: 0 } : modelMotion;
            const rootX = isRoot ? canvasPadding + layerModelMotion.x : 0;
            const rootY = isRoot ? canvasPadding + layerModelMotion.y : 0;
            const rawScale = Array.isArray(layerState.scale) ? layerState.scale : [1, 1];
            const baseScale = Array.isArray(layer.base_scale) ? layer.base_scale : [1, 1];
            const baseScaleX = Number(baseScale[0]) || 1;
            const baseScaleY = Number(baseScale[1]) || 1;
            const relativeFlipX = !!layerState.flip_sprite_h !== !!layer.base_flip_h;
            const relativeFlipY = !!layerState.flip_sprite_v !== !!layer.base_flip_v;
            const scaleX = ((Number(rawScale[0]) || 1) / baseScaleX) * (relativeFlipX ? -1 : 1) * physics.scaleX;
            const scaleY = ((Number(rawScale[1]) || 1) / baseScaleY) * (relativeFlipY ? -1 : 1) * physics.scaleY;
            const rotation = (Number(layerState.rotation) || 0) + physics.rotation;

            ctx.save();
            ctx.translate(rootX + transform.nodeX + physics.x, rootY + transform.nodeY + physics.y);
            if (rotation) ctx.rotate(rotation);
            ctx.scale(scaleX, scaleY);
            ctx.drawImage(
                img,
                drawFrame.sx,
                drawFrame.sy,
                drawFrame.sw,
                drawFrame.sh,
                transform.drawX,
                transform.drawY,
                drawFrame.dw,
                drawFrame.dh
            );
            if (this.layeredRuntimeFeatureEnabled('clip_children_rect') && !!layerState.clipped) {
                ctx.save();
                ctx.beginPath();
                ctx.rect(transform.drawX, transform.drawY, drawFrame.dw, drawFrame.dh);
                ctx.clip();
                children.forEach((child) => this.drawPlusLayerNode(ctx, child, childrenByParent, stateName, timestamp, modelMotion, canvasPadding, false, visited));
                ctx.restore();
            } else {
                children.forEach((child) => this.drawPlusLayerNode(ctx, child, childrenByParent, stateName, timestamp, modelMotion, canvasPadding, false, visited));
            }
            ctx.restore();
            visited.delete(layerId);
        }

        layerDrawZIndex(layer, layerState = null) {
            layerState = layerState || this.layerStateForCurrentIndex(layer);
            const raw = layerState.effective_z_index ?? layer.effective_zindex;
            const value = Number(raw);
            if (Number.isFinite(value)) return value;
            return this.fallbackLayerDrawZIndex(layer, layerState);
        }

        layerLocalZIndex(layer, layerState = null) {
            layerState = layerState || this.layerStateForCurrentIndex(layer);
            const value = Number(layerState.z_index ?? layer.zindex ?? 0);
            return Number.isFinite(value) ? value : 0;
        }

        fallbackLayerDrawZIndex(layer, layerState = null) {
            const layers = Array.isArray(this.layeredMetadata?.layers) ? this.layeredMetadata.layers : null;
            if (this._fallbackLayersBySpriteIdSource !== layers) {
                this._fallbackLayersBySpriteId = new Map();
                this._fallbackLayersBySpriteIdSource = layers;
                (layers || []).forEach((candidate) => {
                    if (candidate && candidate.sprite_id !== undefined && candidate.sprite_id !== null) {
                        this._fallbackLayersBySpriteId.set(String(candidate.sprite_id), candidate);
                    }
                });
            }
            const layersBySpriteId = this._fallbackLayersBySpriteId;
            let total = 0;
            let current = layer;
            let currentState = layerState || this.layerStateForCurrentIndex(current);
            const visited = new Set();
            while (current) {
                const spriteId = current.sprite_id;
                const visitKey = spriteId !== undefined && spriteId !== null ? String(spriteId) : `order:${current.order}`;
                if (visited.has(visitKey)) break;
                visited.add(visitKey);
                total += this.layerLocalZIndex(current, currentState);
                const zAsRelative = currentState.z_as_relative ?? current.z_as_relative;
                if (zAsRelative === false) break;
                const parentId = current.parent_id;
                if (parentId === undefined || parentId === null) break;
                current = layersBySpriteId.get(String(parentId));
                currentState = current ? this.layerStateForCurrentIndex(current) : null;
            }
            return total;
        }

        compareLayerDrawOrder(a, b) {
            const aState = this.layerStateForCurrentIndex(a);
            const bState = this.layerStateForCurrentIndex(b);
            return (this.layerDrawZIndex(a, aState) - this.layerDrawZIndex(b, bState))
                || (Number(a.order || 0) - Number(b.order || 0));
        }

        compareLayerRenderOrder(a, b, stateName) {
            const aState = this.layerStateForRender(a, stateName);
            const bState = this.layerStateForRender(b, stateName);
            return (this.layerDrawZIndex(a, aState) - this.layerDrawZIndex(b, bState))
                || (Number(a.order || 0) - Number(b.order || 0));
        }

        renderLayeredSnapshotCanvas(
            stateName = this.state || 'idle',
            timestamp = performance.now(),
            options = {}
        ) {
            if (!this.isLayeredActive()) return null;
            const logicalWidth = Math.max(1, Math.round(Number(this.layeredCanvasLogicalWidth) || 1));
            const logicalHeight = Math.max(1, Math.round(Number(this.layeredCanvasLogicalHeight) || 1));
            const maxEdge = Math.max(0, Number(options.maxEdge) || 0);
            const snapshotScale = maxEdge > 0
                ? Math.min(1, maxEdge / Math.max(logicalWidth, logicalHeight))
                : 1;
            const canvas = document.createElement('canvas');
            canvas.width = Math.max(1, Math.round(logicalWidth * snapshotScale));
            canvas.height = Math.max(1, Math.round(logicalHeight * snapshotScale));
            const drawn = this.drawLayeredState(stateName, timestamp, {
                canvas,
                scaleX: canvas.width / logicalWidth,
                scaleY: canvas.height / logicalHeight
            });
            return drawn ? canvas : null;
        }

        drawLayeredState(stateName = this.state || 'idle', timestamp = performance.now(), renderTarget = null) {
            const standalone = !renderTarget && !this._renderingPaused && !this._reviewedHidden
                && (!this._layeredAnimationTick || this.layeredAnimationFrame != null);
            const settled = standalone && !this.layeredPointer?.dirty && !this.layeredPointer?.settling
                && !this._dragState && !this._touchZoomState;
            // Consume a requested draw even when the canvas is unavailable.
            if (!renderTarget && this.layeredPointer) {
                this.layeredPointer.dirty = false;
                this.layeredPointer.settling = false;
            }
            if (!this.isLayeredActive() || !this.canvasElement) return false;
            const canvas = renderTarget?.canvas || this.canvasElement;
            const ctx = canvas.getContext('2d');
            if (!ctx) return false;
            const renderScaleX = Math.max(
                0.0001,
                Number(renderTarget?.scaleX ?? this.layeredCanvasScaleX) || 1
            );
            const renderScaleY = Math.max(
                0.0001,
                Number(renderTarget?.scaleY ?? this.layeredCanvasScaleY) || 1
            );
            const playback = this._trackedPlayback;
            let playbackTicked = false;
            if (!renderTarget && this.hasReviewedActions() && playback?.idleResource
                && !this.isSpeaking && playback.openness === 0 && !this._reviewedTransition) {
                this.reviewedPlaybackTick(timestamp);
                playbackTicked = true;
                const selection = this.trackedLoopSelection(playback.data, Math.max(0, timestamp - this.layeredAnimationStart));
                const last = playback.lastCanvasDraw;
                if (this._trackedPlayback === playback && selection.mix === 0 && last
                    && playback.cache.has(selection.index) && last.speaking === false
                    && last.viseme === this._trackedViseme
                    && last.index === selection.index && last.image === playback.cache.get(selection.index)
                    && last.width === canvas.width && last.height === canvas.height
                    && last.scaleX === renderScaleX && last.scaleY === renderScaleY
                    && last.padding === this.layeredCanvasPadding) return true;
            }
            ctx.setTransform(1, 0, 0, 1, 0, 0);
            ctx.clearRect(0, 0, canvas.width, canvas.height);
            ctx.setTransform(renderScaleX, 0, 0, renderScaleY, 0, 0);
            if (this._trackedPlayback) {
                const drawn = this.drawTrackedPlayback(ctx, timestamp, Boolean(renderTarget), playbackTicked);
                const active = this._trackedPlayback;
                if (!renderTarget && drawn && active) active.lastCanvasDraw = {
                    index: active.lastSelection?.mix ? null : active.lastIndex,
                    image: active.cache.get(active.lastIndex), width: canvas.width, height: canvas.height,
                    scaleX: renderScaleX, scaleY: renderScaleY, padding: this.layeredCanvasPadding,
                    speaking: this.isSpeaking, viseme: this._trackedViseme
                };
                return drawn;
            }
            const layers = Array.isArray(this.layeredMetadata.layers) ? this.layeredMetadata.layers : [];
            if (this.isLayeredPlusModel()) {
                return this.drawPlusLayerTree(ctx, layers, stateName, timestamp);
            }
            // An action slot can change the effective gaze without a pointer
            // or life event. Snap a replacement layer only at the same target.
            const pose = !renderTarget && window.AvatarRuntimeHost?.getWorkPose?.(this);
            const align = settled && !this.layeredWorkPoseChanged(pose);
            if (!renderTarget) this._layeredWorkPose = pose;
            const modelMotion = this.modelMotionTransform(stateName, timestamp);
            const layerMotionEnabled = this.layeredRuntimeFeatureEnabled('layer_motion');
            const canvasPadding = Number(this.layeredCanvasPadding) || 0;
            layers
                .filter((layer) => this.shouldRenderLayer(layer, stateName))
                .sort((a, b) => this.compareLayerRenderOrder(a, b, stateName))
                .forEach((layer) => {
                    const img = this.layeredImages.get(layer._imageIndex);
                    if (!img) return;
                    const layerState = this.layerStateForRender(layer, stateName);
                    const frame = this.stateFrameInfo(layer, layerState, img, timestamp);
                    const physics = this.layeredPhysicsTransform(layer, layerState, timestamp, frame, !!renderTarget, align);
                    const drawFrame = physics.frame === null || physics.frame === undefined
                        ? frame
                        : this.stateFrameInfo(layer, layerState, img, timestamp, physics.frame);
                    const baseX = (Number(layerState.x ?? layer.x) || 0) + drawFrame.legacyOffsetX + canvasPadding;
                    const baseY = (Number(layerState.y ?? layer.y) || 0) + drawFrame.legacyOffsetY + canvasPadding;
                    const layerModelMotion = this.remixIgnoresModelBounce(layerState) ? { x: 0, y: 0 } : modelMotion;
                    const x = baseX
                        + layerModelMotion.x
                        + (layerMotionEnabled ? this.motionValue(layerState.xAmp, layerState.xFrq, timestamp, Number(layer.order || 0) * 0.17) : 0)
                        + physics.x;
                    const y = baseY
                        + layerModelMotion.y
                        + (layerMotionEnabled ? this.motionValue(layerState.yAmp, layerState.yFrq, timestamp, Number(layer.order || 0) * 0.23) : 0)
                        + physics.y;
                    const wiggleDegrees = layerMotionEnabled
                        ? this.motionValue(layerState.wiggle_amp, layerState.wiggle_freq || layerState.rot_frq, timestamp, Number(layer.order || 0) * 0.11)
                        : 0;
                    const remixRotation = this.remixLayerOscillationRotation(layerState, timestamp, Number(layer.order || 0) * 0.13);
                    const rotation = (Number(layerState.rotation) || 0) + wiggleDegrees * Math.PI / 180 + remixRotation + physics.rotation;
                    const rawScale = Array.isArray(layerState.scale) ? layerState.scale : [1, 1];
                    const baseScale = Array.isArray(layer.base_scale) ? layer.base_scale : [1, 1];
                    const baseScaleX = Number(baseScale[0]) || 1;
                    const baseScaleY = Number(baseScale[1]) || 1;
                    const relativeFlipX = !!layerState.flip_sprite_h !== !!layer.base_flip_h;
                    const relativeFlipY = !!layerState.flip_sprite_v !== !!layer.base_flip_v;
                    const scaleX = ((Number(rawScale[0]) || 1) / baseScaleX) * (relativeFlipX ? -1 : 1) * physics.scaleX;
                    const scaleY = ((Number(rawScale[1]) || 1) / baseScaleY) * (relativeFlipY ? -1 : 1) * physics.scaleY;
                    ctx.save();
                    ctx.translate(x + drawFrame.dw / 2, y + drawFrame.dh / 2);
                    if (rotation) ctx.rotate(rotation);
                    ctx.scale(scaleX, scaleY);
                    const drewMesh = this.drawLayerMesh(ctx, img, layer, layerState, drawFrame, physics);
                    if (!drewMesh) {
                        ctx.drawImage(
                            img,
                            drawFrame.sx,
                            drawFrame.sy,
                            drawFrame.sw,
                            drawFrame.sh,
                            -drawFrame.dw / 2,
                            -drawFrame.dh / 2,
                            drawFrame.dw,
                            drawFrame.dh
                        );
                    }
                    ctx.restore();
                });
            // Single draws (state changes, blink, resize) may start an
            // interpolation. An existing tick already owns its continuation.
            if (standalone && !this._layeredAnimationTick && this.layeredPointer?.settling) {
                this.startLayeredAnimationLoop({ preserveTimeline: true });
            }
            return true;
        }

        showTransientImage(src) {
            this.ensureContainer();
            if (this.isLayeredActive()) {
                const transientState = (src && (src === this.config.talking_image || src === this.config.click_image))
                    ? 'talking'
                    : (this.state || 'idle');
                this.drawLayeredState(transientState);
                this.applyTransform();
                this.updateLockIconPosition();
                return;
            }
            const nextSrc = src || this.config.drag_image || this.config.idle_image || DEFAULT_PLACEHOLDER;
            if (this.image && nextSrc && this.image.getAttribute('src') !== nextSrc) {
                assignImageSource(this.image, nextSrc);
            }
            this.applyTransform();
            this.updateLockIconPosition();
        }

        showDragImage() {
            if (this.hasReviewedActions()) {
                const index = this.reviewedPick('drag');
                if (index !== null) this.requestReviewedState(index, { source: 'reviewed-drag' });
                return;
            }
            // 分层：拖动是"用这个动作演一演"，只有状态目录里真有 drag 这一格才接管
            if (this.setLayeredTransientSlot('drag')) {
                this.applyTransform();
                this.updateLockIconPosition();
                return;
            }
            // Position-only dragging does not replace a tracked body's pose.
            if (this._trackedPlayback && this.isLayeredActive()) return;
            this.showTransientImage(this.config.drag_image || this.config.idle_image);
        }

        showClickImage() {
            const restarting = this.layeredTransientSlots?.at(-1)?.kind === 'click';
            if (this.setLayeredTransientSlot('click')) {
                if (restarting && !this.hasReviewedActions()) {
                    this.restartLayeredAnimationLoop();
                    this.drawLayeredState();
                }
                this.applyTransform();
                this.updateLockIconPosition();
                const stateName = this.state || 'idle';
                let durationMs = 0;
                for (const layer of this.layeredMetadata.layers || []) {
                    const image = this.layeredImages.get(layer._imageIndex);
                    if (!image || !this.shouldRenderLayer(layer, stateName)) continue;
                    const layerState = this.layerStateForRender(layer, stateName);
                    durationMs = Math.max(durationMs, this.stateFrameInfo(layer, layerState, image).durationMs);
                }
                return durationMs || DEFAULT_CLICK_DURATION_MS;
            }
            this.showTransientImage(this.config.click_image || this.config.talking_image || this.config.idle_image);
            return null;
        }

        restoreStateImage() {
            this.clearLayeredTransientSlot('drag');
            this.clearLayeredTransientSlot('click');
            this.setState(this.state || 'idle');
        }

        setAmbientMotion(x, y) {
            if (this._ambientX === x && this._ambientY === y) return;
            this._ambientX = x;
            this._ambientY = y;
            if (!this._renderingPaused) this.applyTransform();
        }

        applyTransform(timestamp = performance.now()) {
            if (!this.image) return;
            const bounce = this.currentSpeakingBounceTransform();
            const breathing = this.currentLayeredBreathingTransform(timestamp);
            const talkingHop = this.currentTalkingHopTransform(timestamp);
            // 记录本帧动画位移/缩放，供 getStableAnchorRect() 还原静止锚点，
            // 让悬浮按钮等 UI 不跟随模型自主上下运动漂移。
            this._appliedAnimOffsetX = this._ambientX || 0;
            this._appliedAnimOffsetY = bounce.y + breathing.y + talkingHop.y + (this._ambientY || 0);
            this._appliedAnimScaleX = bounce.scaleX * breathing.scaleX * talkingHop.scaleX;
            this._appliedAnimScaleY = bounce.scaleY * breathing.scaleY * talkingHop.scaleY;
            const placement = this.getActivePlacement();
            const renderPlacement = this.getRenderPlacement(placement);
            const scaleX = this.config.mirror ? -renderPlacement.scale : renderPlacement.scale;
            const finalScaleX = scaleX * bounce.scaleX * breathing.scaleX * talkingHop.scaleX;
            const finalScaleY = renderPlacement.scale * bounce.scaleY * breathing.scaleY * talkingHop.scaleY;
            const modelManagerPage = isModelManagerPage();
            const pointerEvents = this.isLocked ? 'none' : 'auto';
            if (this.container) {
                this.container.style.pointerEvents = modelManagerPage ? 'auto' : 'none';
            }
            const centerAnchored = modelManagerPage || this.config.position_anchor === 'center';
            // Scaling around the center would move the feet down on inhale.
            // Compensate for breathing alone, keeping speech and impacts intact.
            if (centerAnchored && breathing.scaleY !== 1) {
                const height = (this.image.clientHeight || 0) * renderPlacement.scale;
                this._appliedAnimOffsetY -= height * (breathing.scaleY - 1) * bounce.scaleY * talkingHop.scaleY / 2;
            }
            this._appliedAnimCenterAnchored = centerAnchored;
            // 镜像时 finalScaleX 为负:right bottom 原点固定的是可见矩形的左边界,
            // getStableAnchorRect 需要据此选择保持不动的水平边
            this._appliedAnimMirrored = finalScaleX < 0;
            if (centerAnchored) {
                Object.assign(this.image.style, {
                    position: 'absolute',
                    left: '50%',
                    top: '50%',
                    right: 'auto',
                    bottom: 'auto',
                    transformOrigin: 'center center',
                    pointerEvents
                });
            }
            if (!centerAnchored) {
                Object.assign(this.image.style, {
                    position: 'absolute',
                    left: 'calc(100% - 48px)',
                    top: 'calc(100% - 18px)',
                    right: 'auto',
                    bottom: 'auto',
                    transformOrigin: 'right bottom'
                });
                this.image.style.pointerEvents = pointerEvents;
            }
            if (!modelManagerPage) {
                this.image.style.pointerEvents = pointerEvents;
            }
            const anchorTranslate = centerAnchored
                ? 'translate(-50%, -50%)'
                : 'translate(-100%, -100%)';
            this.image.style.transform = `${anchorTranslate} translate(${renderPlacement.offsetX + this._appliedAnimOffsetX}px, ${renderPlacement.offsetY + this._appliedAnimOffsetY}px) scale(${finalScaleX}, ${finalScaleY})`;
        }

        getActiveLayoutFields() {
            return isPngtuberMobileWebPage()
                ? { scale: 'mobile_scale', offsetX: 'mobile_offset_x', offsetY: 'mobile_offset_y' }
                : { scale: 'scale', offsetX: 'offset_x', offsetY: 'offset_y' };
        }

        readConfigNumber(key, fallback) {
            const value = Number(this.config[key]);
            return Number.isFinite(value) ? value : fallback;
        }

        getModelScaleLimits() {
            // Optional per-model policy; absent/invalid metadata keeps existing limits.
            const limits = this.layeredMetadata?.scale_limits;
            if (!limits || typeof limits !== 'object') return { min: SCALE_MIN, max: SCALE_MAX };
            const valid = value => typeof value === 'number' && Number.isFinite(value) && value > 0;
            if (valid(limits.min) && valid(limits.max) && limits.min > limits.max) return { min: SCALE_MIN, max: SCALE_MAX };
            const min = valid(limits.min) ? clampNumber(limits.min, SCALE_MIN, SCALE_MAX, SCALE_MIN) : SCALE_MIN;
            const max = valid(limits.max) ? clampNumber(limits.max, SCALE_MIN, SCALE_MAX, SCALE_MAX) : SCALE_MAX;
            return min <= max ? { min, max } : { min: SCALE_MIN, max: SCALE_MAX };
        }

        clampModelScale(value, fallback = 1) {
            const limits = this.getModelScaleLimits();
            return clampNumber(value, limits.min, limits.max,
                clampNumber(fallback, limits.min, limits.max, 1));
        }

        getActivePlacement() {
            const fields = this.getActiveLayoutFields();
            const desktopScale = this.readConfigNumber('scale', 1);
            const scaleFallback = fields.scale === 'mobile_scale' ? Math.min(desktopScale, 1) : 1;
            return {
                fields,
                scale: this.clampModelScale(this.config[fields.scale], scaleFallback),
                offsetX: this.readConfigNumber(fields.offsetX, 0),
                offsetY: this.readConfigNumber(fields.offsetY, 0)
            };
        }

        getRenderPlacement(placement) {
            if (isModelManagerPage()
                && !this.config.preserve_model_manager_position
                && !this._modelManagerUseCurrentPlacement) {
                return Object.assign({}, placement, {
                    offsetX: 0,
                    offsetY: 0
                });
            }
            return placement;
        }

        beginModelManagerPositionEditing() {
            if (!isModelManagerPage()) return false;
            if (!this._modelManagerUseCurrentPlacement) {
                const renderPlacement = this.getRenderPlacement(this.getActivePlacement());
                this.setActiveOffsets(renderPlacement.offsetX, renderPlacement.offsetY);
            }
            this._modelManagerUseCurrentPlacement = true;
            return true;
        }

        setActiveScale(nextScale) {
            const placement = this.getActivePlacement();
            this.config[placement.fields.scale] = this.clampModelScale(nextScale, placement.scale);
        }

        setActiveOffsets(offsetX, offsetY) {
            const fields = this.getActiveLayoutFields();
            this.config[fields.offsetX] = Math.max(-5000, Math.min(5000, offsetX));
            this.config[fields.offsetY] = Math.max(-5000, Math.min(5000, offsetY));
        }

        applyScale(nextScale) {
            this.setActiveScale(nextScale);
            this.applyTransform();
            this.syncGlobalConfig();
            if (typeof this.updateFloatingButtonsPosition === 'function') {
                this.updateFloatingButtonsPosition();
            }
            this.updateLockIconPosition();
        }

        syncGlobalConfig() {
            if (isModelManagerPage()) return;
            if (window.lanlan_config && typeof window.lanlan_config === 'object') {
                const modelType = (window.lanlan_config.model_type || '').toLowerCase();
                if (modelType === 'pngtuber') {
                    window.lanlan_config.pngtuber = Object.assign({}, this.config);
                }
            }
        }

        setLocked(locked, options = {}) {
            const { updateFloatingButtons = true } = options;
            this.isLocked = !!locked;
            // 锁图标：状态写在 data-nk-locked 上，图形跟着换（见下面 setupHTMLLockIcon 建锁的那一段）
            if (this._lockIconElement) {
                this._lockIconElement.dataset.nkLocked = this.isLocked ? 'true' : 'false';
            }
            if (this.image) {
                this.image.style.pointerEvents = this.isLocked ? 'none' : 'auto';
                this.image.classList.toggle('is-locked', this.isLocked);
            }
            if (!this.isLocked && this.container) {
                this.container.classList.remove('locked-hover-fade');
                // 同步清掉淡化闭包状态（静止定时器/已淡化标志），否则下次上锁后
                // 第一次指针评估会用残留的 stationaryFadeActive 立即淡化，跳过 1s 等待
                if (typeof this._resetPngtuberLockedHoverFade === 'function') {
                    this._resetPngtuberLockedHoverFade();
                }
            }
            if (updateFloatingButtons && this._floatingButtonsContainer) {
                const inTutorial = this._floatingButtonsContainer.dataset.inTutorial === 'true';
                const shouldHideButtons = isYuiGuideFloatingToolbarSuppressed()
                    || (!inTutorial && (this.isLocked || this._pngtuberFloatingControlsVisible === false));
                this._floatingButtonsContainer.style.display = shouldHideButtons ? 'none' : 'flex';
            }
            if (typeof this.updateLockIconPosition === 'function') {
                this.updateLockIconPosition();
            }
            if (!this.isLocked && typeof this.updateFloatingButtonsPosition === 'function') {
                this.updateFloatingButtonsPosition();
            }
        }

        // 锁定后悬停淡化（与 Live2D/VRM/MMD 对齐）：上锁后模型点击穿透,
        // 指针在模型附近静止 1 秒或按住 Ctrl 悬停时,容器加 locked-hover-fade
        // 类淡到 0.12(index.css),提示可以直接操作模型身后的内容。
        // pngtuber 此前只接了消费端(CSS 规则/解锁清类/锁图标随类同步透明度),
        // 触发端从未实现,锁定态永远不淡化。
        // 实现参照 vrm-interaction.js setupFloatingButtonsMouseTracking 的淡化段:
        // 事件驱动 + rAF 节流(不挂常驻帧循环);pointermove/mousemove 都监听 window,
        // 锁定穿透模式下 Electron preload 轮询派发的合成事件才能到达 renderer。
        setupLockedHoverFade() {
            if (this._lockedHoverFadeInstalled) return;
            this._lockedHoverFadeInstalled = true;

            const HOVER_FADE_THRESHOLD = 60;    // 与 vrm/mmd 的 hoverFadeThreshold 一致
            const STATIONARY_FADE_DELAY = 1000; // 静止 1 秒触发,三家一致
            let ctrlFadeActive = false;
            let stationaryFadeActive = false;
            let isCtrlPressed = false;
            let hasEnteredHoverRange = false;
            let stationaryFadeTimer = null;
            let pendingFrame = null;
            let pendingFrameCancel = null;

            const getContainer = () => this.container
                || document.getElementById(this.containerId || 'pngtuber-container');

            const clearStationaryFadeTimer = () => {
                if (stationaryFadeTimer !== null) {
                    clearTimeout(stationaryFadeTimer);
                    stationaryFadeTimer = null;
                }
            };

            const applyFade = (forceFade) => {
                const container = getContainer();
                if (!container) return;
                let shouldFade = forceFade !== undefined ? forceFade : (ctrlFadeActive || stationaryFadeActive);
                if (window.lockedHoverFadeEnabled === false) shouldFade = false;
                const changed = container.classList.contains('locked-hover-fade') !== shouldFade;
                container.classList.toggle('locked-hover-fade', shouldFade);
                // 锁图标透明度随容器淡化态同步(updateLockIconPosition 读取该类)
                if (changed && typeof this.updateLockIconPosition === 'function') {
                    this.updateLockIconPosition();
                }
            };
            this._setPngtuberLockedHoverFade = applyFade;

            const clearFadeActiveState = () => {
                clearStationaryFadeTimer();
                ctrlFadeActive = false;
                stationaryFadeActive = false;
                hasEnteredHoverRange = false;
                applyFade(false);
            };
            this._resetPngtuberLockedHoverFade = () => {
                clearFadeActiveState();
                isCtrlPressed = false;
                if (pendingFrameCancel) {
                    try { pendingFrameCancel(); } catch (_) {}
                    pendingFrameCancel = null;
                }
                if (pendingFrame !== null) {
                    cancelAnimationFrame(pendingFrame);
                    pendingFrame = null;
                }
            };

            const fadeEligible = () => {
                if (window.lockedHoverFadeEnabled === false) return false;
                if (!this.isLocked) return false;
                if (this._goodbyeClicked || this._isInReturnState) return false;
                if (this._isDraggingModel || this.isDragging) return false;
                if (isModelManagerPage()) return false;
                if (window.isMobileWidth && window.isMobileWidth()) return false;
                const modelType = ((window.lanlan_config && window.lanlan_config.model_type) || '').toLowerCase();
                if (modelType !== 'pngtuber') return false;
                const container = getContainer();
                if (!container) return false;
                if (container.style.display === 'none' || container.classList.contains('hidden')) return false;
                return true;
            };

            // 指针到模型稳定锚点矩形的距离(矩形内为 0),剥离呼吸/说话弹跳位移
            const distanceToModel = (x, y) => {
                const rect = typeof this.getStableAnchorRect === 'function' ? this.getStableAnchorRect() : null;
                if (!rect || !(rect.width > 0) || !(rect.height > 0)) return Infinity;
                const dx = Math.max(rect.left - x, 0, x - rect.right);
                const dy = Math.max(rect.top - y, 0, y - rect.bottom);
                return Math.hypot(dx, dy);
            };

            // 指针在锁图标上时不淡化——用户正要去点它解锁
            const isOverLockIcon = (x, y) => {
                const lockIcon = this._lockIconElement || document.getElementById('pngtuber-lock-icon');
                if (!lockIcon || lockIcon.style.display === 'none') return false;
                const rect = lockIcon.getBoundingClientRect();
                const expand = 8;
                return x >= rect.left - expand && x <= rect.right + expand &&
                    y >= rect.top - expand && y <= rect.bottom + expand;
            };

            const evaluate = () => {
                pendingFrame = null;
                pendingFrameCancel = null;
                const x = this._fadePointerX;
                const y = this._fadePointerY;
                if (!Number.isFinite(x) || !Number.isFinite(y)) return;
                if (!fadeEligible() || isOverLockIcon(x, y)) {
                    clearFadeActiveState();
                    return;
                }
                const isNearModel = distanceToModel(x, y) < HOVER_FADE_THRESHOLD;
                if (isNearModel) {
                    // 首次进入范围:启动 1s 定时器;已在范围内移动不重启(与 VRM 语义一致)
                    if (!hasEnteredHoverRange) {
                        hasEnteredHoverRange = true;
                        if (stationaryFadeTimer === null && !stationaryFadeActive) {
                            stationaryFadeTimer = setTimeout(() => {
                                stationaryFadeTimer = null;
                                stationaryFadeActive = true;
                                // 定时期间视口可能已变(窗口最大化挪走模型、平板转到移动宽度),
                                // 按最后指针位置重判一次;不再满足条件时 evaluate 会撤掉刚置上的静止淡化
                                if (pendingFrameCancel) {
                                    try { pendingFrameCancel(); } catch (_) {}
                                    pendingFrameCancel = null;
                                }
                                if (pendingFrame !== null) {
                                    cancelAnimationFrame(pendingFrame);
                                }
                                evaluate();
                            }, STATIONARY_FADE_DELAY);
                        }
                    }
                } else {
                    if (stationaryFadeTimer !== null || stationaryFadeActive) {
                        clearStationaryFadeTimer();
                        stationaryFadeActive = false;
                    }
                    hasEnteredHoverRange = false;
                }
                ctrlFadeActive = isCtrlPressed && isNearModel;
                applyFade();
            };

            const onPointerMove = (event) => {
                // 触摸没有悬停语义：手指抬起后既没有后续 move 也没有 pointerup 监听来撤销,
                // 1s 静止定时器会让模型一直停在淡化态。跳过触摸 pointermove;可信 mousemove
                // 也一律跳过——真实鼠标移动已由 pointermove 处理,而轻点后浏览器补发的兼容
                // mousemove 同样可信,只能这样跨浏览器挡住。Electron 合成的 mousemove 不可信,
                // 合成 pointermove 的 pointerType 为 mouse,都不受影响
                if (event.pointerType === 'touch' || (event.type === 'mousemove' && event.isTrusted)) {
                    return;
                }
                if (event.isTrusted) {
                    isCtrlPressed = event.ctrlKey || event.metaKey;
                } else if (event.ctrlKey || event.metaKey) {
                    // 合成事件不携带可信按键态,只做增量更新(与 VRM 一致)
                    isCtrlPressed = true;
                }
                this._fadePointerX = event.clientX;
                this._fadePointerY = event.clientY;
                if (pendingFrame === null && !pendingFrameCancel) {
                    const pacing = window.nekoFramePacing;
                    if (pacing && typeof pacing.requestPacedFrame === 'function') {
                        pendingFrameCancel = pacing.requestPacedFrame(evaluate);
                    } else {
                        pendingFrame = requestAnimationFrame(evaluate);
                    }
                }
            };
            const onKeyDown = (event) => {
                if (!(event.ctrlKey || event.metaKey)) return;
                const wasPressed = isCtrlPressed;
                isCtrlPressed = true;
                // 指针静止时按下 Ctrl 也要立即重算淡化,否则 ctrlFadeActive
                // 要等下一次 pointermove 或 1s 静止定时器才生效,与 onKeyUp
                // 的即时 applyFade 不对称(wasPressed 挡掉按住时的自动重复)
                if (!wasPressed && pendingFrame === null && !pendingFrameCancel) {
                    const pacing = window.nekoFramePacing;
                    if (pacing && typeof pacing.requestPacedFrame === 'function') {
                        pendingFrameCancel = pacing.requestPacedFrame(evaluate);
                    } else {
                        pendingFrame = requestAnimationFrame(evaluate);
                    }
                }
            };
            const onKeyUp = (event) => {
                if (!event.ctrlKey && !event.metaKey) {
                    isCtrlPressed = false;
                    // Ctrl 释放时重算,让 stationaryFadeActive 有机会生效(与 VRM 一致)
                    ctrlFadeActive = false;
                    applyFade();
                }
            };
            const onBlur = () => {
                // blur 时 Ctrl 键事件无法到达,必须主动清除避免卡死
                isCtrlPressed = false;
                ctrlFadeActive = false;
                // 锁定状态下 blur 通常由鼠标穿透点击引起,保留静止淡化避免闪烁(与 VRM 一致)
                if (this.isLocked) {
                    applyFade();
                    return;
                }
                clearFadeActiveState();
            };
            const onLockedHoverFadeChanged = () => {
                if (window.lockedHoverFadeEnabled === false) {
                    clearFadeActiveState();
                }
            };
            const onResize = () => {
                // 视口变化会挪动模型,指针不动也要按最后位置重判(含已经淡化的情况)
                if (pendingFrame === null && !pendingFrameCancel) {
                    const pacing = window.nekoFramePacing;
                    if (pacing && typeof pacing.requestPacedFrame === 'function') {
                        pendingFrameCancel = pacing.requestPacedFrame(evaluate);
                    } else {
                        pendingFrame = requestAnimationFrame(evaluate);
                    }
                }
            };
            const onPointerOut = (event) => {
                // relatedTarget 为空 = 指针离开窗口,或不支持悬停的笔抬起:之后不会再有 move
                // 来撤销淡化,这里清掉状态并作废最后坐标(防止挂起帧/resize 用旧坐标重新淡化)。
                // Electron Pet 窗口不处理:锁定时窗口点击穿透、指针由 preload 轮询驱动,真实
                // 进出事件和穿透切换的关系没有保证(onBlur 同样保留淡化);Pet 窗口通常铺满
                // 屏幕,离开视口的情况也少。触摸与 onPointerMove 对称地忽略:混合输入设备上
                // 手指抬起同样产生 relatedTarget 为空的 pointerout,不能清掉鼠标造成的淡化
                if (event.pointerType === 'touch'
                    || event.relatedTarget
                    || window.__NEKO_IS_ELECTRON_PET__) return;
                this._fadePointerX = NaN;
                this._fadePointerY = NaN;
                if (pendingFrameCancel) {
                    try { pendingFrameCancel(); } catch (_) {}
                    pendingFrameCancel = null;
                }
                if (pendingFrame !== null) {
                    cancelAnimationFrame(pendingFrame);
                    pendingFrame = null;
                }
                clearFadeActiveState();
            };

            this._pngtuberFadeListeners = [
                { target: window, event: 'pointermove', handler: onPointerMove },
                { target: window, event: 'mousemove', handler: onPointerMove },
                { target: window, event: 'pointerout', handler: onPointerOut },
                { target: window, event: 'resize', handler: onResize },
                { target: window, event: 'keydown', handler: onKeyDown },
                { target: window, event: 'keyup', handler: onKeyUp },
                { target: window, event: 'blur', handler: onBlur },
                { target: window, event: 'neko-locked-hover-fade-changed', handler: onLockedHoverFadeChanged },
            ];
            this._pngtuberFadeListeners.forEach((entry) => entry.target.addEventListener(entry.event, entry.handler));
            this._teardownLockedHoverFade = () => {
                if (this._pngtuberFadeListeners) {
                    this._pngtuberFadeListeners.forEach((entry) => entry.target.removeEventListener(entry.event, entry.handler));
                    this._pngtuberFadeListeners = null;
                }
                if (typeof this._resetPngtuberLockedHoverFade === 'function') {
                    this._resetPngtuberLockedHoverFade();
                }
                this._lockedHoverFadeInstalled = false;
            };
        }

        setModelDraggingState(active, moved = false) {
            const dragging = !!active;
            this._isDraggingModel = dragging;
            this.isDragging = dragging;
            this._syncIdleTickStateFromLoops();
            // 与 Live2D/VRM/MMD 对齐：拖动开始经共享工具收起已展开的悬浮菜单弹窗，
            // 并屏蔽工具栏/按钮的命中（防拖动“粘手”）；DragHelpers 未加载的页面
            // （模型管理页等）退回直接切 body class
            if (typeof window.DragHelpers?.disableButtonPointerEvents === 'function'
                && typeof window.DragHelpers?.restoreButtonPointerEvents === 'function') {
                if (dragging) {
                    window.DragHelpers.disableButtonPointerEvents();
                } else {
                    window.DragHelpers.restoreButtonPointerEvents();
                }
            } else if (window.NekoPointerGate && typeof window.NekoPointerGate.acquireScope === 'function') {
                if (dragging) {
                    window.NekoPointerGate.acquireScope('neko-model-dragging', 'pngtuber-drag');
                } else {
                    window.NekoPointerGate.releaseScope('neko-model-dragging', 'pngtuber-drag');
                }
            } else {
                document.body?.classList.toggle('neko-model-dragging', dragging);
            }
            if (!this.image) return;

            this.image.dragging = dragging;
            this.image.isDragging = dragging;
            this.image._isDraggingModel = dragging;
            this.image.classList.toggle('is-dragging', dragging);
            if (dragging) {
                this.image.setAttribute('data-dragging', moved ? 'true' : 'pending');
            } else {
                this.image.removeAttribute('data-dragging');
            }
        }

        getModelCenterInWindow() {
            if (!this.image || typeof this.image.getBoundingClientRect !== 'function') return null;
            const rect = this.image.getBoundingClientRect();
            const left = Number(rect?.left);
            const top = Number(rect?.top);
            const width = Number(rect?.width);
            const height = Number(rect?.height);
            if (![left, top, width, height].every(Number.isFinite) || width <= 0 || height <= 0) {
                return null;
            }
            return {
                x: left + width / 2,
                y: top + height / 2
            };
        }

        captureDragScreenPoint(event) {
            const screenX = Number(event?.screenX);
            const screenY = Number(event?.screenY);
            if (!Number.isFinite(screenX) || !Number.isFinite(screenY)) return null;
            return { x: screenX, y: screenY };
        }

        rememberModelCenterPointerOffset(state, event) {
            if (!state) return false;
            const center = this.getModelCenterInWindow();
            const clientX = Number(event?.clientX);
            const clientY = Number(event?.clientY);
            state.modelCenterPointerOffset = center && Number.isFinite(clientX) && Number.isFinite(clientY)
                ? { x: center.x - clientX, y: center.y - clientY }
                : { x: 0, y: 0 };
            return !!center && Number.isFinite(clientX) && Number.isFinite(clientY);
        }

        rememberDragScreenPoint(state, event, { start = false } = {}) {
            if (!state) return null;
            const point = this.captureDragScreenPoint(event);
            if (!point) return null;
            state.lastScreenPoint = point;
            state.dragHintLastPointer = point;
            if (!start) return point;

            this.rememberModelCenterPointerOffset(state, event);
            state.dragHintStartPointer = Object.assign({ startedAt: Date.now() }, point);
            return point;
        }

        isDragCompletionCurrent(state) {
            const activeDrag = this._dragState;
            return !!state
                && state.dragSequence === this._dragSequence
                && (!activeDrag || activeDrag.dragSequence === null);
        }

        async recordDragHintPointerEdgeApproach(state) {
            const helper = window.NekoAvatarMultiScreenDragHint;
            const start = state?.dragHintStartPointer;
            const pointer = state?.dragHintLastPointer;
            if (!helper || typeof helper.recordPointerEdgeApproach !== 'function'
                || state?.dragHintApproachShown || state?.dragHintApproachPending
                || !start || !pointer) return false;
            state.dragHintApproachPending = true;
            try {
                const shown = await helper.recordPointerEdgeApproach('pngtuber', {
                    startedAt: start.startedAt,
                    startScreenX: start.x,
                    startScreenY: start.y,
                    screenX: pointer.x,
                    screenY: pointer.y
                });
                if (shown) state.dragHintApproachShown = true;
                return shown;
            } finally {
                state.dragHintApproachPending = false;
            }
        }

        async recordDragHintPointerEdgeRelease(state) {
            const helper = window.NekoAvatarMultiScreenDragHint;
            const start = state?.dragHintStartPointer;
            const pointer = state?.dragHintLastPointer;
            if (!helper || typeof helper.recordPointerEdgeRelease !== 'function' || !start || !pointer) {
                return false;
            }
            return await helper.recordPointerEdgeRelease('pngtuber', {
                startedAt: start.startedAt,
                startScreenX: start.x,
                startScreenY: start.y,
                screenX: pointer.x,
                screenY: pointer.y
            });
        }

        normalizeDisplayBounds(display) {
            if (!display || typeof display !== 'object') return null;
            const x = Number.isFinite(Number(display.screenX))
                ? Number(display.screenX)
                : Number(display.bounds?.x);
            const y = Number.isFinite(Number(display.screenY))
                ? Number(display.screenY)
                : Number(display.bounds?.y);
            const width = Number.isFinite(Number(display.width))
                ? Number(display.width)
                : Number(display.bounds?.width);
            const height = Number.isFinite(Number(display.height))
                ? Number(display.height)
                : Number(display.bounds?.height);
            if (![x, y, width, height].every(Number.isFinite) || width <= 0 || height <= 0) {
                return null;
            }
            return { id: display.id, x, y, width, height };
        }

        moveModelCenterToWindowPoint(targetX, targetY) {
            const x = Number(targetX);
            const y = Number(targetY);
            const center = this.getModelCenterInWindow();
            if (!center || !Number.isFinite(x) || !Number.isFinite(y)) return false;

            const placement = this.getActivePlacement();
            this.setActiveOffsets(
                placement.offsetX + x - center.x,
                placement.offsetY + y - center.y
            );
            this.applyTransform();
            if (this.isLayeredActive()) this.drawLayeredState();
            this.syncGlobalConfig();
            if (typeof this.updateFloatingButtonsPosition === 'function') {
                this.updateFloatingButtonsPosition();
            }
            this.updateLockIconPosition();
            return true;
        }

        setupViewportRecovery() {
            if (this._teardownViewportRecovery || window.pngtuberManager !== this || isModelManagerPage()) return;

            let timer = null;
            let recoveryPending = false;
            const recoverPlacement = () => {
                timer = null;
                if (this._dragState || this._touchZoomState || this._viewportRecoveryLoadGeneration
                    || this._goodbyeClicked || this._isInReturnState
                    || window.isNekoModelCatTransitionActive?.() || window._nekoModelReturnEnterPromise) return;
                recoveryPending = false;
                if (window.pngtuberManager !== this || !canInteractWithAvatar() || !this.image
                    || this.container?.style.display === 'none' || this._edgeSnapAnimationFrame !== null) return;

                this.applyTransform();
                const target = this.getEdgeSnapTarget({ rect: this.getStableAnchorRect() });
                if (target) this.applyEdgeSnapOffsets(target.offsetX, target.offsetY);
            };
            const scheduleRecovery = () => {
                recoveryPending = true;
                clearTimeout(timer);
                timer = setTimeout(recoverPlacement, PNGTUBER_DISPLAY_RESIZE_SETTLE_MS);
            };
            const retryRecovery = () => {
                if (recoveryPending && timer === null) scheduleRecovery();
            };
            this._retryViewportRecovery = retryRecovery;
            const onResize = () => {
                // Electron 也会为宠物裁剪或回归球调整窗口大小。只有显示器变化时才检查整屏摆放。
                if (!window.electronScreen || timer !== null) scheduleRecovery();
            };
            const onDisplayChanged = (event) => {
                // 主进程仅在拖拽主动换屏时传 previousScaleFactor，落点由拖拽链路结算。
                if (event.detail?.previousScaleFactor != null) {
                    recoveryPending = false;
                    clearTimeout(timer);
                    timer = null;
                    return;
                }
                scheduleRecovery();
            };

            window.addEventListener('resize', onResize);
            window.addEventListener('electron-display-changed', onDisplayChanged);
            // 回归完成和动画收尾可以先后到达，等两边的守卫均解除再量模型。
            window.addEventListener('neko:cat-return-complete', retryRecovery);
            window.addEventListener('neko:model-transition-end', retryRecovery);
            // 首次显示时也检查已有摆放。图片尚未加载时，在尺寸可读后再检查一次。
            const pendingImage = this.image && this.image === this.imageElement && !this.imageElement.complete
                ? this.imageElement : null;
            pendingImage?.addEventListener('load', scheduleRecovery, { once: true });
            scheduleRecovery();

            this._teardownViewportRecovery = () => {
                clearTimeout(timer);
                pendingImage?.removeEventListener('load', scheduleRecovery);
                window.removeEventListener('resize', onResize);
                window.removeEventListener('electron-display-changed', onDisplayChanged);
                window.removeEventListener('neko:cat-return-complete', retryRecovery);
                window.removeEventListener('neko:model-transition-end', retryRecovery);
                this._retryViewportRecovery = null;
                this._teardownViewportRecovery = null;
            };
        }

        getEdgeSnapTarget({
            rect = this.image?.getBoundingClientRect?.(),
            minVisiblePixels = PNGTUBER_EDGE_SNAP_MIN_VISIBLE_PX,
            horizontalDirection = 0,
            verticalDirection = 0
        } = {}) {
            const left = Number(rect?.left);
            const top = Number(rect?.top);
            const width = Number(rect?.width);
            const height = Number(rect?.height);
            const viewportWidth = Number(window.innerWidth);
            const viewportHeight = Number(window.innerHeight);
            if (![left, top, width, height, viewportWidth, viewportHeight].every(Number.isFinite)
                || width <= 0 || height <= 0 || viewportWidth <= 0 || viewportHeight <= 0) {
                return null;
            }

            let contentLeft = left;
            let contentTop = top;
            let contentWidth = width;
            let contentHeight = height;
            if (this.isLayeredActive()) {
                const padding = Math.max(0, Number(this.layeredCanvasPadding) || 0);
                const logicalWidth = Math.max(1, Number(this.layeredCanvasLogicalWidth) || width);
                const logicalHeight = Math.max(1, Number(this.layeredCanvasLogicalHeight) || height);
                const paddingX = Math.min(width / 2, (padding / logicalWidth) * width);
                const paddingY = Math.min(height / 2, (padding / logicalHeight) * height);
                contentLeft += paddingX;
                contentTop += paddingY;
                contentWidth -= paddingX * 2;
                contentHeight -= paddingY * 2;
            }
            const right = contentLeft + contentWidth;
            const bottom = contentTop + contentHeight;
            const requestedMin = Math.max(0, Number(minVisiblePixels) || 0);
            const effectiveMinX = Math.min(requestedMin, contentWidth, viewportWidth);
            const effectiveMinY = Math.min(requestedMin, contentHeight, viewportHeight);
            const visibleWidth = Math.max(0, Math.min(viewportWidth, right) - Math.max(0, contentLeft));
            const visibleHeight = Math.max(0, Math.min(viewportHeight, bottom) - Math.max(0, contentTop));
            const needsClampH = horizontalDirection !== 0
                || ((contentLeft < 0 || right > viewportWidth) && visibleWidth < effectiveMinX);
            const needsClampV = verticalDirection !== 0
                || ((contentTop < 0 || bottom > viewportHeight) && visibleHeight < effectiveMinY);
            if (!needsClampH && !needsClampV) return null;

            let moveX = 0;
            let moveY = 0;
            if (needsClampH) {
                if (horizontalDirection > 0 || (!horizontalDirection && right < effectiveMinX)) {
                    moveX = effectiveMinX - right;
                } else if (horizontalDirection < 0 || contentLeft > viewportWidth - effectiveMinX) {
                    moveX = (viewportWidth - effectiveMinX) - contentLeft;
                }
            }
            if (needsClampV) {
                if (verticalDirection > 0 || (!verticalDirection && bottom < effectiveMinY)) {
                    moveY = effectiveMinY - bottom;
                } else if (verticalDirection < 0 || contentTop > viewportHeight - effectiveMinY) {
                    moveY = (viewportHeight - effectiveMinY) - contentTop;
                }
            }
            if (!moveX && !moveY) return null;

            const placement = this.getActivePlacement();
            return {
                offsetX: placement.offsetX + moveX,
                offsetY: placement.offsetY + moveY
            };
        }

        cancelEdgeSnapAnimation() {
            if (this._edgeSnapAnimationFrame !== null) {
                this._cancelPacedFrame(this._edgeSnapAnimationFrame);
                this._edgeSnapAnimationFrame = null;
            }
            if (this._edgeSnapResolve) {
                const resolve = this._edgeSnapResolve;
                this._edgeSnapResolve = null;
                this._syncIdleTickStateFromLoops();
                resolve(false);
                return;
            }
            this._syncIdleTickStateFromLoops();
        }

        beginExternalPositionDrag() {
            this._dragSequence += 1;
            this.cancelEdgeSnapAnimation();
            return this._dragSequence;
        }

        isExternalPositionDragCurrent(dragSequence) {
            return dragSequence === this._dragSequence;
        }

        applyEdgeSnapOffsets(offsetX, offsetY) {
            this.setActiveOffsets(offsetX, offsetY);
            this.applyTransform();
            if (this.isLayeredActive()) this.drawLayeredState();
            this.syncGlobalConfig();
            if (typeof this.updateFloatingButtonsPosition === 'function') {
                this.updateFloatingButtonsPosition();
            }
            this.updateLockIconPosition();
        }

        snapModelIntoScreen({ animate = true, durationMs = PNGTUBER_EDGE_SNAP_DURATION_MS } = {}) {
            this.cancelEdgeSnapAnimation();
            let target = this.getEdgeSnapTarget();
            if (!target) return Promise.resolve(false);

            const placement = this.getActivePlacement();
            const layoutFields = placement.fields;
            const startOffsetX = placement.offsetX;
            const startOffsetY = placement.offsetY;
            const horizontalDirection = Math.sign(target.offsetX - startOffsetX);
            const verticalDirection = Math.sign(target.offsetY - startOffsetY);
            const duration = Math.max(0, Number(durationMs) || 0);
            if (!animate || duration === 0) {
                this.applyEdgeSnapOffsets(target.offsetX, target.offsetY);
                return Promise.resolve(true);
            }

            const startedAt = performance.now();
            return new Promise((resolve) => {
                this._edgeSnapResolve = resolve;
                this._syncIdleTickStateFromLoops();
                const step = (timestamp) => {
                    const activeLayoutFields = this.getActiveLayoutFields();
                    if (activeLayoutFields.scale !== layoutFields.scale
                        || activeLayoutFields.offsetX !== layoutFields.offsetX
                        || activeLayoutFields.offsetY !== layoutFields.offsetY) {
                        this._edgeSnapAnimationFrame = null;
                        this._edgeSnapResolve = null;
                        this._syncIdleTickStateFromLoops();
                        this.applyTransform();
                        if (this.isLayeredActive()) this.drawLayeredState();
                        this.snapModelIntoScreen({ animate: true, durationMs: duration }).then(resolve);
                        return;
                    }
                    const refreshedTarget = this.getEdgeSnapTarget({ horizontalDirection, verticalDirection });
                    if (refreshedTarget) {
                        const reversesHorizontalDirection = horizontalDirection > 0
                            ? refreshedTarget.offsetX < startOffsetX
                            : horizontalDirection < 0 && refreshedTarget.offsetX > startOffsetX;
                        const reversesVerticalDirection = verticalDirection > 0
                            ? refreshedTarget.offsetY < startOffsetY
                            : verticalDirection < 0 && refreshedTarget.offsetY > startOffsetY;
                        target = {
                            offsetX: reversesHorizontalDirection ? target.offsetX : refreshedTarget.offsetX,
                            offsetY: reversesVerticalDirection ? target.offsetY : refreshedTarget.offsetY
                        };
                    }
                    const elapsed = Math.max(0, Number(timestamp) - startedAt);
                    const progress = Math.min(1, elapsed / duration);
                    const c1 = 1.70158;
                    const c3 = c1 + 1;
                    const eased = 1 + c3 * Math.pow(progress - 1, 3) + c1 * Math.pow(progress - 1, 2);
                    this.applyEdgeSnapOffsets(
                        startOffsetX + (target.offsetX - startOffsetX) * eased,
                        startOffsetY + (target.offsetY - startOffsetY) * eased
                    );
                    if (progress < 1) {
                        this._edgeSnapAnimationFrame = this._schedulePacedFrame(step);
                        return;
                    }
                    this._edgeSnapAnimationFrame = null;
                    this._edgeSnapResolve = null;
                    this._syncIdleTickStateFromLoops();
                    this.applyEdgeSnapOffsets(target.offsetX, target.offsetY);
                    resolve(true);
                };
                this._edgeSnapAnimationFrame = this._schedulePacedFrame(step);
            });
        }

        // 托盘“重置角色位置”入口。与 Live2D/VRM/MMD 的同名方法对齐：
        // 位置和缩放一起回默认值；position_anchor 是摆放偏好（居中/右下），
        // 不属于被拖走的位置，复位时不改动。
        // 转场守卫的共享谓词：复位入口与保存出请求前用同一套判定。已知的
        // 转场（角色切换 / 同角色重载 / 模型管理页持有 UI）都有同步可读的
        // 状态信号；已完成的重载由世代号兜底（load 永久推进不回落）
        isTransitionBlockingPlacementSave() {
            if (window.appState && window.appState.isSwitchingCatgirl) return true;
            if (window._modelReloadInFlight) return true;
            if (typeof window.isMainUIHiddenByModelManager === 'function'
                && window.isMainUIHiddenByModelManager()) return true;
            return false;
        }

        async resetModelPosition() {
            // 转场进行中不复位：窗口内复位会带着旧配置通过类型/名字/世代
            // 三道检查，整对象 PUT 覆盖新角色记录或刚保存的新包。拖拽/缩放
            // 不可达（模型已 hide），托盘是唯一入口
            if (this.isTransitionBlockingPlacementSave()) return;
            // 拖拽/双指缩放进行中不复位：活写入者会用复位前状态继续覆盖，
            // 且世代号作废会让该次交互跳过保存，可见摆放与已存摆放分叉
            // （与 handleWheelZoom 的入口守卫同模式）。
            if (this._dragState || this._touchZoomState) return;
            this._dragSequence += 1;
            this.cancelEdgeSnapAnimation();
            this.setActiveOffsets(0, 0);
            this.setActiveScale(1);
            this.applyTransform();
            if (this.isLayeredActive()) this.drawLayeredState();
            this.syncGlobalConfig();
            if (typeof this.updateFloatingButtonsPosition === 'function') {
                this.updateFloatingButtonsPosition();
            }
            this.updateLockIconPosition();
            // 复位是显式动作，强制持久化：默认摆放若恰好等于上次已完成的保存键，
            // 去重早退会让在途的拖拽 PUT 成为最终持久值——UI 看似已复位，
            // 重载后弹回拖拽位置
            this._lastSavedPositionKey = '';
            await this.saveOrStageCurrentConfig();
        }

        async checkAndSwitchDisplayAfterDrag(state) {
            const bridge = window.electronScreen;
            if (isModelManagerPage() || !bridge
                || typeof bridge.getAllDisplays !== 'function'
                || typeof bridge.getCurrentDisplay !== 'function'
                || typeof bridge.moveWindowToDisplay !== 'function') return false;

            const center = this.getModelCenterInWindow();
            if (!center) return false;
            const pointer = state?.lastScreenPoint;
            const hasPointer = pointer && Number.isFinite(pointer.x) && Number.isFinite(pointer.y);

            try {
                const coordinateSnapshotRequest = typeof bridge.getDesktopCoordinateSnapshot === 'function'
                    ? Promise.resolve().then(() => bridge.getDesktopCoordinateSnapshot()).catch(() => null)
                    : Promise.resolve(null);
                const [rawDisplays, rawCurrentDisplay, coordinateSnapshot] = await Promise.all([
                    bridge.getAllDisplays(),
                    bridge.getCurrentDisplay(),
                    coordinateSnapshotRequest
                ]);
                const displays = Array.isArray(rawDisplays)
                    ? rawDisplays.map((display) => this.normalizeDisplayBounds(display)).filter(Boolean)
                    : [];
                const currentDisplay = this.normalizeDisplayBounds(rawCurrentDisplay);
                if (displays.length <= 1 || !currentDisplay) return false;

                const windowWidth = Number(window.innerWidth);
                const windowHeight = Number(window.innerHeight);
                if (!Number.isFinite(windowWidth) || !Number.isFinite(windowHeight)
                    || windowWidth <= 0 || windowHeight <= 0) return false;

                // screenOrigin matches renderer-local coordinates. It is the actual BrowserWindow
                // origin normally and the virtual origin when physical crop mode remaps the renderer.
                const rendererOrigin = coordinateSnapshot?.renderer?.screenOrigin;
                const actualWindowBounds = coordinateSnapshot?.window?.actualBounds;
                const rendererOriginX = Number(rendererOrigin?.x);
                const rendererOriginY = Number(rendererOrigin?.y);
                const actualWindowX = Number(actualWindowBounds?.x);
                const actualWindowY = Number(actualWindowBounds?.y);
                const currentWindowOriginX = Number.isFinite(rendererOriginX)
                    ? rendererOriginX
                    : (Number.isFinite(actualWindowX) ? actualWindowX : currentDisplay.x);
                const currentWindowOriginY = Number.isFinite(rendererOriginY)
                    ? rendererOriginY
                    : (Number.isFinite(actualWindowY) ? actualWindowY : currentDisplay.y);
                const modelCenterInsideWindow = center.x >= 0 && center.x < windowWidth
                    && center.y >= 0 && center.y < windowHeight;
                const pointerWindowX = hasPointer ? pointer.x - currentWindowOriginX : null;
                const pointerWindowY = hasPointer ? pointer.y - currentWindowOriginY : null;
                const pointerOutsideCurrentWindow = hasPointer && !(
                    pointerWindowX >= 0 && pointerWindowX < windowWidth
                    && pointerWindowY >= 0 && pointerWindowY < windowHeight
                );
                if ((!hasPointer && modelCenterInsideWindow)
                    || (hasPointer && !pointerOutsideCurrentWindow && modelCenterInsideWindow)) {
                    return false;
                }

                const modelScreenX = currentWindowOriginX + center.x;
                const modelScreenY = currentWindowOriginY + center.y;
                const usePointer = hasPointer && pointerOutsideCurrentWindow;
                const switchScreenX = usePointer ? pointer.x : modelScreenX;
                const switchScreenY = usePointer ? pointer.y : modelScreenY;
                const targetDisplay = displays.find((display) => (
                    switchScreenX >= display.x && switchScreenX < display.x + display.width
                    && switchScreenY >= display.y && switchScreenY < display.y + display.height
                ));
                if (!targetDisplay) return false;
                if (currentDisplay.id !== undefined && targetDisplay.id !== undefined
                    && String(currentDisplay.id) === String(targetDisplay.id)) return false;
                if (!this.isDragCompletionCurrent(state)) return false;

                const result = await bridge.moveWindowToDisplay(switchScreenX, switchScreenY);
                if (!(result && result.success && !result.sameDisplay)) return false;

                const resultWindowBounds = result.windowBounds && typeof result.windowBounds === 'object'
                    ? result.windowBounds
                    : null;
                const targetOriginX = Number.isFinite(Number(resultWindowBounds?.x))
                    ? Number(resultWindowBounds.x)
                    : targetDisplay.x;
                const targetOriginY = Number.isFinite(Number(resultWindowBounds?.y))
                    ? Number(resultWindowBounds.y)
                    : targetDisplay.y;
                const pointerOffset = state?.modelCenterPointerOffset || { x: 0, y: 0 };
                const desiredCenterX = usePointer
                    ? switchScreenX - targetOriginX + (Number(pointerOffset.x) || 0)
                    : modelScreenX - targetOriginX;
                const desiredCenterY = usePointer
                    ? switchScreenY - targetOriginY + (Number(pointerOffset.y) || 0)
                    : modelScreenY - targetOriginY;

                await new Promise((resolve) => this._schedulePacedFrame(resolve));
                await new Promise((resolve) => this._schedulePacedFrame(resolve));
                if (this.isDragCompletionCurrent(state)) {
                    this.moveModelCenterToWindowPoint(desiredCenterX, desiredCenterY);
                }

                const helper = window.NekoAvatarMultiScreenDragHint;
                if (helper && typeof helper.markDisplaySwitchSuccess === 'function') {
                    helper.markDisplaySwitchSuccess('pngtuber');
                }
                return true;
            } catch (error) {
                console.error('[PNGTuber] Failed to switch display after drag:', error);
                return false;
            }
        }

        startDrag(event) {
            if (!canInteractWithAvatar()) return;
            if (this.isLocked) return;
            if (event.button !== undefined && event.button !== 0) return;
            if (event.target && event.target.closest && event.target.closest('[id$="-floating-buttons"], [id$="-lock-icon"], [id$="-return-button-container"]')) return;
            event.preventDefault();
            event.stopPropagation();
            const placement = this.getActivePlacement();
            this.releaseReviewedDrag(this._dragState);
            this._dragState = {
                dragSequence: null,
                pointerId: event.pointerId,
                startX: event.clientX,
                startY: event.clientY,
                startOffsetX: placement.offsetX,
                startOffsetY: placement.offsetY,
                lastX: event.clientX,
                lastY: event.clientY,
                lastAt: performance.now(),
                moved: false,
                lastScreenPoint: null,
                modelCenterPointerOffset: { x: 0, y: 0 },
                dragHintStartPointer: null,
                dragHintLastPointer: null,
                dragHintApproachShown: false,
                dragHintApproachPending: false
            };
            this.rememberDragScreenPoint(this._dragState, event, { start: true });
            this.resetLayeredDragVelocity();
            if (this.layeredPointer) this.layeredPointer.active = false;
            if (this.image && typeof this.image.setPointerCapture === 'function') {
                try { this.image.setPointerCapture(event.pointerId); } catch (_) {}
            }
            this.setModelDraggingState(true, false);
        }

        moveDrag(event) {
            const state = this._dragState;
            if (!state || (state.pointerId !== undefined && event.pointerId !== state.pointerId)) return;
            event.preventDefault();
            const dx = event.clientX - state.startX;
            const dy = event.clientY - state.startY;
            const now = performance.now();
            state.lastX = event.clientX;
            state.lastY = event.clientY;
            state.lastAt = now;
            this.rememberDragScreenPoint(state, event);
            let startedMoving = false;
            if (Math.hypot(dx, dy) > 4 && !state.moved) {
                this.cancelEdgeSnapAnimation();
                this._dragSequence += 1;
                state.dragSequence = this._dragSequence;
                this.beginModelManagerPositionEditing();
                const placement = this.getActivePlacement();
                state.startOffsetX = placement.offsetX;
                state.startOffsetY = placement.offsetY;
                state.moved = true;
                startedMoving = true;
                this.setModelDraggingState(true, true);
                this.showDragImage();
            }
            if (!state.moved) return;
            this.setActiveOffsets(state.startOffsetX + dx, state.startOffsetY + dy);
            this.applyTransform();
            // Keep motion/physics on the animation clock, even when pointer
            // events arrive faster than the display can present frames.
            if (this.isLayeredActive()) this.startLayeredAnimationLoop({ preserveTimeline: true });
            this.syncGlobalConfig();
            if (typeof this.updateFloatingButtonsPosition === 'function') {
                this.updateFloatingButtonsPosition();
            }
            this.updateLockIconPosition();
            if (startedMoving) this.rememberModelCenterPointerOffset(state, event);
            void this.recordDragHintPointerEdgeApproach(state);
        }

        async endDrag(event) {
            const state = this._dragState;
            if (!state || (state.pointerId !== undefined && event.pointerId !== state.pointerId)) return;
            this.rememberDragScreenPoint(state, event);
            this._dragState = null;
            this.releaseReviewedDrag(state);
            // 拖拽释放后的物理回摆窗口保持满帧：Plus 模型物理状态的内部字段
            // （draggerX/Y）不走 remix 形状探测，用时间窗兜底两种物理形态
            this._layeredFullRateHoldUntil = performance.now() + 2000;
            this.resetLayeredDragVelocity();
            if (this.image && typeof this.image.releasePointerCapture === 'function') {
                try { this.image.releasePointerCapture(event.pointerId); } catch (_) {}
            }
            this.setModelDraggingState(false);
            // Pointer capture starts on every press, even a stationary click.
            // Without a drag performance there is nothing to restore or rewind.
            const hasDragPerformance = this.layeredTransientSlots?.some(slot => slot.kind === 'drag');
            if (!this._trackedPlayback || (state.moved && hasDragPerformance)) {
                this.restoreStateImage();
                this.restartLayeredAnimationLoop();
            }
            if (typeof this.updateFloatingButtonsPosition === 'function') {
                this.updateFloatingButtonsPosition();
            }
            this.updateLockIconPosition();
            if (state.moved) {
                this._suppressNextClick = true;
                const displaySwitched = await this.checkAndSwitchDisplayAfterDrag(state);
                if (!this.isDragCompletionCurrent(state)) return;
                if (!displaySwitched) {
                    await this.recordDragHintPointerEdgeRelease(state);
                }
                if (!this.isDragCompletionCurrent(state)) return;
                if (!displaySwitched) {
                    await this.snapModelIntoScreen({ animate: true });
                }
                if (!this.isDragCompletionCurrent(state)) return;
                await this.saveOrStageCurrentConfig();
            }
            this._retryViewportRecovery?.();
        }

        handleClick(event) {
            if (!canInteractWithAvatar()) return;
            if (this.isLocked) return;
            if (this._suppressNextClick) {
                this._suppressNextClick = false;
                event.preventDefault();
                event.stopPropagation();
                return;
            }
            if (event.target && event.target.closest && event.target.closest('[id$="-floating-buttons"], [id$="-lock-icon"], [id$="-return-button-container"]')) return;
            event.preventDefault();
            event.stopPropagation();
            if (this.clickTimer) clearTimeout(this.clickTimer);
            this.clickTimer = null;
            // A tracked body without a click state has no click performance to
            // restore. Keep its clock (and active emotion) running untouched.
            if (this.isLayeredActive() && this._trackedPlayback
                && this.layeredSlotStateIndex('click') === null) return;
            const layeredDuration = this.showClickImage();
            // Reviewed slots release from their committed playback clock, after decoding/queueing.
            if (layeredDuration !== null && this.hasReviewedActions()) return;
            this.clickTimer = setTimeout(() => {
                this.clickTimer = null;
                if (layeredDuration === null) {
                    if (!this._dragState && !this._touchZoomState) this.setState(this.state || 'idle');
                } else if (this.clearLayeredTransientSlot('click')) {
                    this.applyTransform();
                    this.updateLockIconPosition();
                }
            }, layeredDuration ?? DEFAULT_CLICK_DURATION_MS);
        }

        handleWheelZoom(event) {
            if (!canInteractWithAvatar()) return;
            if (this.isLocked) return;
            if (this._dragState || this._touchZoomState) return;
            event.preventDefault();
            event.stopPropagation();
            const absDelta = Math.abs(event.deltaY);
            const zoomStep = Math.min(absDelta / 1000, 0.08);
            const scaleFactor = 1 + zoomStep;
            const currentScale = this.getActivePlacement().scale;
            const requestedScale = event.deltaY < 0 ? currentScale * scaleFactor : currentScale / scaleFactor;
            const nextScale = this.clampModelScale(requestedScale, currentScale);
            if (nextScale === currentScale) return;

            this._dragSequence += 1;
            const zoomSequence = this._dragSequence;
            this.cancelEdgeSnapAnimation();
            this.beginModelManagerPositionEditing();
            this.applyScale(nextScale);
            this.snapModelIntoScreen({ animate: true }).then(() => {
                if (zoomSequence === this._dragSequence) {
                    if (isModelManagerPage() &&
                        typeof window.stageModelManagerPNGTuberPlacement === 'function') {
                        window.stageModelManagerPNGTuberPlacement(this.config);
                    } else {
                        this.scheduleSaveCurrentConfig();
                    }
                }
            });
        }

        getTouchDistance(touch1, touch2) {
            const dx = touch2.clientX - touch1.clientX;
            const dy = touch2.clientY - touch1.clientY;
            return Math.sqrt(dx * dx + dy * dy);
        }

        getTouchCenter(touch1, touch2) {
            return {
                x: (touch1.clientX + touch2.clientX) / 2,
                y: (touch1.clientY + touch2.clientY) / 2
            };
        }

        startTouchZoom(event) {
            if (!canInteractWithAvatar()) return;
            if (this.isLocked) return;
            if (!event.touches || event.touches.length !== 2) return;
            event.preventDefault();
            event.stopPropagation();
            const center = this.getTouchCenter(event.touches[0], event.touches[1]);
            const placement = this.getActivePlacement();
            this.releaseReviewedDrag(this._dragState);
            this.releaseReviewedDrag(this._touchZoomState);
            this._dragState = null;
            this._touchZoomState = {
                dragSequence: null,
                initialDistance: this.getTouchDistance(event.touches[0], event.touches[1]),
                initialScale: placement.scale,
                startCenterX: center.x,
                startCenterY: center.y,
                startOffsetX: placement.offsetX,
                startOffsetY: placement.offsetY,
                lastCenterX: center.x,
                lastCenterY: center.y,
                lastAt: performance.now(),
                changed: false
            };
            this.resetLayeredDragVelocity();
            if (this.layeredPointer) this.layeredPointer.active = false;
            this.setModelDraggingState(true, false);
        }

        moveTouchZoom(event) {
            const state = this._touchZoomState;
            if (!state || !event.touches || event.touches.length !== 2 || state.initialDistance <= 0) return;
            event.preventDefault();
            event.stopPropagation();
            const currentDistance = this.getTouchDistance(event.touches[0], event.touches[1]);
            const center = this.getTouchCenter(event.touches[0], event.touches[1]);
            const scaleChange = currentDistance / state.initialDistance;
            const dx = center.x - state.startCenterX;
            const dy = center.y - state.startCenterY;
            const now = performance.now();
            state.lastCenterX = center.x;
            state.lastCenterY = center.y;
            state.lastAt = now;
            const changed = Math.abs(scaleChange - 1) > 0.01 || Math.hypot(dx, dy) > 4;
            if (changed && !state.changed) {
                const candidatePlacement = this.getRenderPlacement(this.getActivePlacement());
                const nextScale = this.clampModelScale(
                    candidatePlacement.scale * scaleChange,
                    candidatePlacement.scale
                );
                const nextOffsetX = Math.max(-5000, Math.min(5000, candidatePlacement.offsetX + dx));
                const nextOffsetY = Math.max(-5000, Math.min(5000, candidatePlacement.offsetY + dy));
                if (nextScale === candidatePlacement.scale
                    && nextOffsetX === candidatePlacement.offsetX
                    && nextOffsetY === candidatePlacement.offsetY) return;

                this.cancelEdgeSnapAnimation();
                this._dragSequence += 1;
                state.dragSequence = this._dragSequence;
                this.beginModelManagerPositionEditing();
                const placement = this.getActivePlacement();
                state.initialScale = placement.scale;
                state.startOffsetX = placement.offsetX;
                state.startOffsetY = placement.offsetY;
                state.changed = true;
                this.setModelDraggingState(true, true);
                this.showDragImage();
            }
            if (!state.changed) return;
            this.setActiveOffsets(state.startOffsetX + dx, state.startOffsetY + dy);
            this.applyScale(state.initialScale * scaleChange);
            if (this.isLayeredActive()) this.startLayeredAnimationLoop({ preserveTimeline: true });
        }

        async endTouchZoom() {
            const state = this._touchZoomState;
            if (!state) return;
            this._touchZoomState = null;
            this.releaseReviewedDrag(state);
            this.resetLayeredDragVelocity();
            this.setModelDraggingState(false);
            const hasDragPerformance = this.layeredTransientSlots?.some(slot => slot.kind === 'drag');
            if (!this._trackedPlayback || (state.changed && hasDragPerformance)) {
                this.restoreStateImage();
                this.restartLayeredAnimationLoop();
            }
            if (typeof this.updateFloatingButtonsPosition === 'function') {
                this.updateFloatingButtonsPosition();
            }
            this.updateLockIconPosition();
            if (state.changed) {
                if (!this.isDragCompletionCurrent(state)) return;
                await this.snapModelIntoScreen({ animate: true });
                if (!this.isDragCompletionCurrent(state)) return;
                await this.saveOrStageCurrentConfig();
            }
            this._retryViewportRecovery?.();
        }

        setupHTMLLockIcon() {
            if (isModelManagerPage()) return;
            const cfgType = (window.lanlan_config && window.lanlan_config.model_type || '').toLowerCase();
            if (cfgType !== 'pngtuber') return;
            if (!document.getElementById('react-chat-window-root') || window.isViewerMode) {
                this.isLocked = false;
                if (this.image) this.image.style.pointerEvents = 'auto';
                return;
            }

            const existingLockIcon = document.getElementById('pngtuber-lock-icon');
            if (existingLockIcon) existingLockIcon.remove();

            const lockIcon = document.createElement('div');
            lockIcon.id = 'pngtuber-lock-icon';
            Object.assign(lockIcon.style, {
                position: 'fixed',
                zIndex: '99999',
                width: '32px',
                height: '32px',
                cursor: 'pointer',
                userSelect: 'none',
                transition: 'opacity 0.3s ease',
                display: 'none'
            });

            // 锁的状态写在 data-nk-locked 上（样式表按它认「锁上」的样子），图标是登记表的 lock / unlock，跟着这个属性原地换。
            // 四种形象（Live2D、VRM、MMD、PNGTuber）是同一套写法；改状态的地方只写属性
            lockIcon.dataset.nkLocked = this.isLocked ? 'true' : 'false';
            if (window.NekoIcons) {
                const lockGlyph = window.NekoIcons.create(this.isLocked ? 'lock' : 'unlock', { className: 'nk-lock__icon' });
                lockIcon.appendChild(lockGlyph);
                if (typeof MutationObserver === 'function') {
                    new MutationObserver(() => {
                        const name = lockIcon.dataset.nkLocked === 'true' ? 'lock' : 'unlock';
                        if (lockGlyph.getAttribute('data-nk-icon') !== name) window.NekoIcons.set(lockGlyph, name);
                    }).observe(lockIcon, { attributes: true, attributeFilter: ['data-nk-locked'] });
                }
            }
            document.body.appendChild(lockIcon);

            this._lockIconElement = lockIcon;

            lockIcon.addEventListener('click', (event) => {
                event.stopPropagation();
                event.preventDefault();
                this.setLocked(!this.isLocked);
            });

            this.updateLockIconPosition();
        }

        // 固定锚点：从当前 image rect 中剥离呼吸/说话弹跳/talkingHop 的动画位移与缩放，
        // 返回模型静止布局下的矩形。悬浮按钮、锁图标等 UI 用它定位，
        // 避免跟随模型自主上下运动而漂移、难以点击。
        getStableAnchorRect() {
            const image = this.image || (this.ensureContainer() && this.image);
            if (!image) return null;
            const rect = image.getBoundingClientRect();
            if (!rect || rect.width <= 0 || rect.height <= 0) return null;
            const rectRight = Number.isFinite(rect.right) ? rect.right : rect.left + rect.width;
            const rectBottom = Number.isFinite(rect.bottom) ? rect.bottom : rect.top + rect.height;
            const animX = Number(this._appliedAnimOffsetX) || 0;
            const animY = Number(this._appliedAnimOffsetY) || 0;
            const animScaleX = Number(this._appliedAnimScaleX) || 1;
            const animScaleY = Number(this._appliedAnimScaleY) || 1;
            const stableWidth = rect.width / animScaleX;
            const stableHeight = rect.height / animScaleY;
            if (this._appliedAnimCenterAnchored === false) {
                // transform-origin: right bottom —— Y 向缩放围绕底边不动,剥离 Y 向平移即可。
                // 水平方向:非镜像(finalScaleX>0)时右边界固定;镜像时 scale 为负,
                // 变换后矩形从原点向右展开,固定的是左边界 rect.left。
                const bottom = rectBottom - animY;
                const left = (this._appliedAnimMirrored ? rect.left : rectRight - stableWidth) - animX;
                return {
                    left,
                    top: bottom - stableHeight,
                    right: left + stableWidth,
                    bottom,
                    width: stableWidth,
                    height: stableHeight
                };
            }
            // transform-origin: center center —— 缩放围绕中心不动，中心点剥离 Y 向平移
            const centerX = rect.left + rect.width / 2 - animX;
            const centerY = rect.top + rect.height / 2 - animY;
            return {
                left: centerX - stableWidth / 2,
                top: centerY - stableHeight / 2,
                right: centerX + stableWidth / 2,
                bottom: centerY + stableHeight / 2,
                width: stableWidth,
                height: stableHeight
            };
        }

        _setLockIconPointerBlocked(lockIcon, reason, blocked, options) {
            if (!lockIcon) return;
            if (window.NekoPointerGate && typeof window.NekoPointerGate.setElementBlocked === 'function') {
                window.NekoPointerGate.setElementBlocked(lockIcon, reason, blocked, options);
                return;
            }
            if (blocked) {
                if (typeof lockIcon.setAttribute === 'function') lockIcon.setAttribute('data-neko-pe-blocked', 'true');
                if (lockIcon.style) lockIcon.style.pointerEvents = 'none';
            } else {
                if (typeof lockIcon.removeAttribute === 'function') lockIcon.removeAttribute('data-neko-pe-blocked');
                if (lockIcon.style && typeof lockIcon.style.getPropertyValue === 'function' &&
                    typeof lockIcon.style.removeProperty === 'function' &&
                    lockIcon.style.getPropertyValue('pointer-events') === 'none') {
                    lockIcon.style.removeProperty('pointer-events');
                }
            }
        }

        updateLockIconPosition() {
            const lockIcon = this._lockIconElement || document.getElementById('pngtuber-lock-icon');
            if (!lockIcon) return;
            // 告别/猫咪态期间锁图标必须保持隐藏。setLocked、scheduleLayout（原生
            // 窗口收缩触发 resize）、setupHTMLLockIcon 重建、updateFloatingButtonsPosition
            // 的 isLocked 分支等回写路径都汇聚到本方法，末尾非 important 的
            // display:block 会直接覆盖中央 goodbye handler 刚写上的
            // display:none!important，让锁图标在离开瞬间重新冒出。
            // 与 live2d showButtons 的 _goodbyeClicked 守卫对称。
            if (this._goodbyeClicked || this._isInReturnState) {
                lockIcon.style.setProperty('display', 'none', 'important');
                lockIcon.style.setProperty('visibility', 'hidden', 'important');
                lockIcon.style.setProperty('opacity', '0', 'important');
                this._setLockIconPointerBlocked(lockIcon, 'overlap', false);
                this._setLockIconPointerBlocked(lockIcon, 'hidden', true);
                return;
            }
            if (isYuiGuideFloatingToolbarSuppressed()) {
                lockIcon.style.display = 'none';
                lockIcon.style.visibility = 'hidden';
                lockIcon.style.opacity = '0';
                this._setLockIconPointerBlocked(lockIcon, 'overlap', false);
                this._setLockIconPointerBlocked(lockIcon, 'hidden', true);
                return;
            }
            // 用固定锚点定位，锁图标不随模型呼吸/弹跳上下漂移
            const rect = typeof this.getStableAnchorRect === 'function'
                ? this.getStableAnchorRect()
                : (this.image ? this.image.getBoundingClientRect() : null);
            if (!rect || rect.width <= 0 || rect.height <= 0) {
                if (!window.isInTutorial) {
                    lockIcon.style.display = 'none';
                    this._setLockIconPointerBlocked(lockIcon, 'overlap', false);
                    this._setLockIconPointerBlocked(lockIcon, 'hidden', true);
                }
                return;
            }
            if (this._pngtuberFloatingControlsVisible === false) {
                lockIcon.style.display = 'none';
                lockIcon.style.visibility = 'hidden';
                lockIcon.style.opacity = '0';
                this._setLockIconPointerBlocked(lockIcon, 'overlap', false);
                this._setLockIconPointerBlocked(lockIcon, 'hidden', true);
                return;
            }
            const lockGap = 28;
            const lockVerticalGap = 80;
            // 锁挂在圆钮栏正下方（公共函数给位置）；栏的位置还没定时用原来的位置兜底
            const lockAnchorUi = window.AvatarPopupUI;
            const lockAnchor = lockAnchorUi && typeof lockAnchorUi.resolveLockIconPosition === 'function'
                ? lockAnchorUi.resolveLockIconPosition('pngtuber', 32)
                : null;
            const targetX = lockAnchor ? lockAnchor.left : rect.right * 0.7 + rect.left * 0.3 + lockGap;
            const targetY = lockAnchor ? lockAnchor.top : rect.top * 0.3 + rect.bottom * 0.7 + lockVerticalGap;
            const defaultMaxTop = window.innerHeight - 40;
            const maxTop = typeof window.getNekoYuiGuideLockIconMaxTop === 'function'
                ? window.getNekoYuiGuideLockIconMaxTop(defaultMaxTop, 40)
                : defaultMaxTop;
            lockIcon.style.left = `${Math.max(0, Math.min(targetX, window.innerWidth - 40))}px`;
            lockIcon.style.top = `${Math.max(0, Math.min(targetY, maxTop))}px`;
            lockIcon.style.display = 'block';
            lockIcon.style.visibility = 'visible';

            const lockRect = lockIcon.getBoundingClientRect();
            const popupUi = window.AvatarPopupUI || null;
            const isOverlapped = popupUi && typeof popupUi.isRectOverlappedByVisibleOverlay === 'function'
                ? popupUi.isRectOverlappedByVisibleOverlay(lockRect, 'pngtuber')
                : Array.from(document.querySelectorAll('[id^="pngtuber-popup-"], [data-neko-sidepanel-owner^="pngtuber-popup-"]')).some(element => {
                    const style = window.getComputedStyle(element);
                    const computedOpacity = Number.parseFloat(style.opacity || '1');
                    const targetOpacity = Number.parseFloat(element.style.opacity || style.opacity || '1');
                    if (style.display === 'none' || style.visibility === 'hidden' ||
                        (computedOpacity <= 0 && targetOpacity <= 0)) return false;
                    const overlayRect = element.getBoundingClientRect();
                    return lockRect.right > overlayRect.left && lockRect.left < overlayRect.right &&
                        lockRect.bottom > overlayRect.top && lockRect.top < overlayRect.bottom;
                });
            const shouldFade = this.container && this.container.classList.contains('locked-hover-fade');
            lockIcon.style.opacity = shouldFade ? '0.12' : (isOverlapped ? '0.3' : '');
            this._setLockIconPointerBlocked(lockIcon, 'hidden', false, { clearLegacyInlineNone: true });
            this._setLockIconPointerBlocked(lockIcon, 'overlap', isOverlapped, { clearLegacyInlineNone: true });
        }

        resolveDirectCharacterName() {
            const direct = window.lanlan_config?.lanlan_name
                || window.lanlan_config?.name
                || window.current_lanlan_name
                || window.currentCharacterName
                || window.lanlanName;
            return direct ? String(direct) : '';
        }

        async resolveCurrentCharacterName() {
            const direct = this.resolveDirectCharacterName();
            if (direct) return direct;
            try {
                const response = await fetch('/api/config');
                if (!response.ok) return '';
                const data = await response.json();
                return String(data.lanlan_name || data.current_lanlan || data.current_catgirl || data.name || '');
            } catch (_) {
                return '';
            }
        }

        async saveOrStageCurrentConfig() {
            if (isModelManagerPage()) {
                if (typeof window.stageModelManagerPNGTuberPlacement === 'function') {
                    window.stageModelManagerPNGTuberPlacement(this.config);
                    return true;
                }
                return false;
            }
            return this.saveCurrentConfig();
        }

        async saveCurrentConfig() {
            if (isModelManagerPage()) return false;
            if ((window.lanlan_config?.model_type || '').toLowerCase() !== 'pngtuber') {
                return false;
            }
            const saveKey = [
                this.config.offset_x,
                this.config.offset_y,
                this.config.scale,
                this.config.mobile_offset_x,
                this.config.mobile_offset_y,
                this.config.mobile_scale,
                this.config.position_anchor,
                this.config.mirror
            ].join(':');
            if (saveKey === this._lastSavedPositionKey) return true;
            // 保存绑定加载世代：在途保存横跨 load()（_saveInFlight 链不清）。
            // runSave 开头先拒过期世代——同角色重载后旧快照整对象替换会还原
            // 刚选的新配置；成功后的键写回也校验世代，防止旧保存恢复已被
            // load() 清空的键（否则新模型摆放相同的保存会被去重跳过）
            const saveGeneration = this._loadGeneration;
            // 身份与载荷入队时同步捕获、执行时复审：保存排队期间可能已热切走
            // （切换只 hide()，不清链也不推进世代号），惰性读名会把隐藏中
            // 管理器的旧配置 PUT 到当前角色的记录上，后端照写 model_type
            // 保留字段，目标角色整个被换掉。直读名不可用（需 /api/config
            // 兜底）的配置里客户端无法在入队时刻绑定角色身份——解析窗口内
            // 的角色变更会让旧快照写到新角色记录，因此直接不入队：无法安全
            // 绑定就不发送。链槽位同步预留（append 先于任何 await），runSave
            // 从检查到出请求全程无 await，不存在重排与检查后漂移窗口
            const queuedPayload = {
                model_type: 'pngtuber',
                pngtuber: Object.assign({}, this.config),
                apply_runtime: false
            };
            const queuedName = this.resolveDirectCharacterName();
            if (!queuedName) {
                console.warn('[PNGTuber] 无法从直读字段解析当前角色名，跳过位置保存');
                return false;
            }
            const runSave = async () => {
                if (this._loadGeneration !== saveGeneration) {
                    return false;
                }
                if ((window.lanlan_config?.model_type || '').toLowerCase() !== 'pngtuber') {
                    return false;
                }
                if (this.resolveDirectCharacterName() !== queuedName) {
                    return false;
                }
                // 入队到执行之间也可能进入转场（切换 / 同角色重载未完成 /
                // 模型管理页取得界面——卡面弹窗期间 _modelReloadInFlight 未
                // 置位）：出请求前复核，入队时捕获的旧快照不得越过刚保存的
                // 新配置
                if (this.isTransitionBlockingPlacementSave()) {
                    return false;
                }
                const response = await fetch(`/api/characters/catgirl/l2d/${encodeURIComponent(queuedName)}`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(queuedPayload)
                });
                const result = await response.json().catch(() => ({}));
                if (!response.ok || !result.success) {
                    console.warn('[PNGTuber] 保存位置失败:', result.error || response.statusText);
                    return false;
                }
                if (this._loadGeneration === saveGeneration) {
                    this._lastSavedPositionKey = saveKey;
                }
                return true;
            };
            this._saveInFlight = (this._saveInFlight || Promise.resolve()).then(runSave, runSave);
            return this._saveInFlight;
        }

        scheduleSaveCurrentConfig(delayMs = 250) {
            if (this._saveTimer) clearTimeout(this._saveTimer);
            this._saveTimer = setTimeout(() => {
                this._saveTimer = null;
                this.saveCurrentConfig();
            }, delayMs);
        }

        // 取消在途 load()：推进内部世代号与生命周期 token，让 isCurrentLoad 不再通过——
        // 挂起的 setupLayeredAdapter 解析后不会再 setState('idle') 把旧图片写进已可见的
        // 容器，也不会挂拖拽监听/悬浮按钮/锁标。
        // config 只在确有在途加载（含抛错未清标记的）时才丢弃：保存流程读
        // pngtuberManager.config 作最高优先级 runtime 配置，被取消模型的路径不能再被
        // 合并进 Save；空对象走 stateToSrc / getActivePlacement 等既有兜底链，不会抛错。
        // 已完成加载写入的 config 则是切回 pngtuber 后拖拽/状态/保存的数据来源——
        // 无条件清空会让「切回 + 列表接口慢/失败」的窗口（PNG 分支先显示容器再
        // await 列表与重新预览）退回默认摆放与占位图。
        cancelInFlightLoad() {
            this._loadGeneration = (Number(this._loadGeneration) || 0) + 1;
            window.appMutedLipSync?.stopForPNGTuber(this);
            this._latestLifecycleLoadToken = Math.max(
                Number(this._latestLifecycleLoadToken) || 0,
                pngtuberLoadSequence
            );
            if (this._inFlightLoadGeneration) {
                this.config = {};
                this._inFlightLoadGeneration = 0;
            }
            this._viewportRecoveryLoadGeneration = 0;
            this._retryViewportRecovery?.();
        }

        async load(config, options = {}) {
            const loadToken = Number(options.loadToken) || 0;
            if (loadToken && loadToken < this._latestLifecycleLoadToken) return false;
            if (loadToken) this._latestLifecycleLoadToken = loadToken;
            const loadGeneration = ++this._loadGeneration;
            window.appMutedLipSync?.stopForPNGTuber(this);
            this._inFlightLoadGeneration = loadGeneration;
            const isCurrentLoad = () => (
                loadGeneration === this._loadGeneration
                && (!loadToken || loadToken === this._latestLifecycleLoadToken)
                && (typeof options.isCurrent !== 'function' || options.isCurrent())
            );
            this.detachDragListeners();
            this.clearEmotion({ render: false });
            this._modelManagerUseCurrentPlacement = false;
            // 去重键只记摆放字段不记角色，管理器单例跨角色复用：不清会让上个
            // 角色的末次保存键挡掉新角色摆放相同的保存（复位恰是规范化摆放）
            this._lastSavedPositionKey = '';
            const normalizedConfig = normalizeConfig(config || {});
            this.config = normalizedConfig;
            // 保留已显示模型的监听，加载期间等摆放稳定后再检查。
            this._viewportRecoveryLoadGeneration = loadGeneration;
            try {
                window.dispatchEvent(new CustomEvent('pngtuber-model-loading', {
                    detail: { loadToken }
                }));
                await this.setupLayeredAdapter({ config: normalizedConfig, isCurrentLoad });
            } finally {
                if (this._viewportRecoveryLoadGeneration === loadGeneration) {
                    this._viewportRecoveryLoadGeneration = 0;
                    this._retryViewportRecovery?.();
                }
            }
            // 唯一挂起点已过，本次加载不再「在途」。抛错的加载保留标记：其半写状态
            // 的 config 应随下一次取消一并丢弃。
            if (this._inFlightLoadGeneration === loadGeneration) this._inFlightLoadGeneration = 0;
            if (!isCurrentLoad()) return false;
            this._teardownViewportRecovery?.();
            this.ensureContainer();
            this.preloadImages();
            this.attachSpeechListeners();
            this.attachDragListeners();
            this.syncLayeredSpeechSlot();
            this.setState('idle', { restartLayeredAnimation: !this.hasReviewedActions() });
            this.applyTransform();
            this.syncGlobalConfig();
            if (typeof this.setupFloatingButtons === 'function') {
                this.setupFloatingButtons();
            }
            this.setupHTMLLockIcon();
            return true;
        }

        /**
         * model.json 的 state_priority：'talking'（默认）说话压住情绪，
         * 'emotion' 情绪压住说话。只认这两个值，其余按默认走。
         */
        statePriority() {
            return String((this.config && this.config.state_priority) || '')
                .trim().toLowerCase() === 'emotion' ? 'emotion' : 'talking';
        }

        // 当前是否真有情绪在显示（平铺看 emotionImage，分层看那个情绪占用的状态号）。
        // 说话优先且正在说话时情绪被压住了，这里要如实说"没有"。
        emotionIsActive() {
            if (this.emotionBlockedBySpeech()) return false;
            if (Boolean(this.emotionImage)) return true;
            return this.isLayeredActive()
                && Number.isFinite(this.activeLayeredEmotionIndex)
                && (this.hasReviewedActions() || this.activeLayeredEmotionIndex !== 0)
                && this.layeredStateIndex === this.activeLayeredEmotionIndex;
        }

        // 拖动等瞬时动作可以盖住情绪，但不会结束它；说话仲裁还要看被盖住的"家"。
        layeredEmotionHeld() {
            if (!this.isLayeredActive() || this.emotionBlockedBySpeech()) return false;
            const index = this.activeLayeredEmotionIndex;
            return Number.isFinite(index)
                && (this.hasReviewedActions() || index !== 0)
                && (this.layeredStateIndex === index || this.layeredHomeStateIndex() === index);
        }

        clearPendingEmotion() {
            this.pendingEmotion = null;
        }

        /**
         * 说话优先（默认）＋正在说话：这一整段话期间情绪不得上画面，新的情绪攒到话说完。
         * 平铺和分层共用这一条 —— 平铺以前漏在 `stateToSrc('idle')` 上：口型节拍每
         * 150ms 切一次 talking/idle，而 idle 那一支会返回 emotionImage，于是说话中间
         * 一闪一闪地插进情绪动作。
         */
        emotionBlockedBySpeech() {
            return Boolean(this.isSpeaking) && this.statePriority() === 'talking'
                && (!this.isLayeredActive() || this.layeredSlotStateIndex('talking') !== null);
        }

        /** 话说完了：补上说话期间攒下的情绪，持续时间从实际开始播放时计算。 */
        flushPendingEmotion() {
            const pending = this.pendingEmotion;
            if (!pending) return false;
            if (pending.metadata === this.layeredMetadata && (this._renderingPaused || this._reviewedHidden || this.isSpeaking)) return false;
            if (this.hasReviewedActions() && this.layeredSlotStack().includes(this._trackedPlayback?.reviewedSlot)) return false;
            // An accepted independent action owns the handoff until commit or terminal failure.
            // Transient entries also retain priority; flushing on commit would replace an owned loop slot.
            const request = this.hasReviewedActions() ? this.reviewedPendingRequest() : null;
            if (request?.options?.reviewedSupersededEmotion === pending && !request.options.emotion
                && request.options.source !== 'slot-home') return false;
            this.pendingEmotion = null;
            if (pending.metadata ? pending.metadata !== this.layeredMetadata : pending.name !== this.currentEmotion) return false;
            // 从 setEmotion 走回去：平铺/分层各自的落地与定时器只有一份实现
            return this.setEmotion(pending.name, pending.options || {});
        }

        // ── 分层包的瞬时状态槽：说话 / 拖动 / 点击 ──────────────────────────────
        // 平铺包里这三个动作靠换 <img> 的 src 表现；分层模式没有 src 可换 —— 渲染只认
        // layeredStateIndex（layerStateForRender 完全不看名字，见 :1078），所以它们必须
        // 去占状态槽才可能看得见。只有状态目录里真有同名状态才会占槽：PNGTuber Plus /
        // Remix 那类换装模型的目录里没有 talking/drag/click，行为与改动前完全一致。
        layeredSlotStateIndex(kind) {
            if (!this.isLayeredActive()) return null;
            const wanted = this.normalizeLayeredTargetName(kind);
            if (!wanted) return null;
            // 目录里的名字写作 talking_image，运行时传的是状态名 talking；normalize 会
            // 去掉下划线，所以两者要能对上。
            const match = this.layeredStateCatalog().find((record) => {
                const aliases = Array.isArray(record.aliases) ? record.aliases : [];
                return [record.name, record.label, record.hotkey, ...aliases]
                    .map((value) => this.normalizeLayeredTargetName(value))
                    .some((value) => value === wanted || value === `${wanted}image`);
            });
            if (!match) return null;
            const index = Number(match.state_index);
            if (!Number.isFinite(index)) return null;
            return Math.max(0, Math.min(this.getLayeredStateCount() - 1, Math.trunc(index)));
        }

        layeredSlotStack() {
            if (!Array.isArray(this.layeredTransientSlots)) this.layeredTransientSlots = [];
            return this.layeredTransientSlots;
        }

        // 被瞬时动作盖住的那一格：情绪或用户用快捷键挑中的状态都算"家"，由
        // setLayeredStateIndex 在非槽来源时更新，所以瞬时动作结束时回到原处。
        layeredHomeStateIndex() {
            if (Number.isFinite(this.layeredSlotHomeIndex)) return this.layeredSlotHomeIndex;
            if (Number.isFinite(this.activeLayeredEmotionIndex)) return this.activeLayeredEmotionIndex;
            return 0;
        }

        flushReviewedSlotSync() {
            if (!this._reviewedSlotNeedsSync || this._renderingPaused || this._reviewedHidden) return;
            const current = this._reviewedSlotNeedsSync === this.layeredMetadata;
            this._reviewedSlotNeedsSync = null;
            if (current) {
                if (this.hasReviewedActions() && this._reviewedQueued) this.finishReviewedAction();
                else {
                    // Clearing an emotion can defer speech arbitration behind an independent entry.
                    if (this.isSpeaking && !this.hasPendingReviewedAction() && !this.layeredSlotStack().length) {
                        const home = this.layeredHomeStateIndex(), policy = this._reviewedSlotHomePolicy;
                        const speech = this.syncLayeredSpeechSlot();
                        this.layeredSlotHomeIndex = home;
                        this._reviewedSlotHomePolicy = policy;
                        if (speech) return;
                    }
                    this.applyLayeredSlotStack();
                }
            }
        }

        hasPendingReviewedAction() {
            return Boolean(this._reviewedQueued || this._reviewedPreparing || this._reviewedRetry);
        }

        reviewedPendingRequest() {
            let active = this._reviewedPreparing ? this._reviewedPreparingRequest : this._reviewedRetry;
            if (active?.metadata !== this.layeredMetadata) active = null;
            const queued = this._reviewedQueued?.metadata === this.layeredMetadata ? this._reviewedQueued : null;
            // A captured queue is older than its preparation; a replacement is newer.
            return queued && queued !== active?.options?.reviewedQueueEntry ? queued : active;
        }

        applyLayeredSlotStack({ restartClick = false } = {}) {
            if (!this.isLayeredActive()) return false;
            const stack = this.layeredSlotStack();
            const top = stack.length ? stack[stack.length - 1] : null;
            let target = top ? top.index : this.layeredHomeStateIndex();
            let homePolicy = !top && this._reviewedSlotHomePolicy?.metadata === this.layeredMetadata
                && target === this._reviewedSlotHomePolicy.index ? this._reviewedSlotHomePolicy : null;
            const expiredHome = homePolicy?.deadline != null && performance.now() >= homePolicy.deadline;
            if (expiredHome) {
                target = this.reviewedChooseIdle();
                this.layeredSlotHomeIndex = target;
                this._reviewedSlotHomePolicy = homePolicy = null;
            }
            const repeatClick = restartClick && this.hasReviewedActions() && top?.kind === 'click'
                && (target === this.layeredStateIndex || this._trackedPlayback?.reviewedSlot?.kind === 'click');
            if (!Number.isFinite(target)) return false;
            if (top?.kind === 'talking' && this.emotionBlockedBySpeech()
                && !this._renderingPaused && !this._reviewedHidden) {
                const active = this._reviewedPreparing ? this._reviewedPreparingRequest : this._reviewedRetry;
                const request = this.reviewedPendingRequest();
                if (request?.options?.emotion) {
                    this.setEmotion(request.options.emotion, request.options.emotionOptions
                        ?? { durationMs: request.options.returnToDefaultAfterMs });
                } else if (active?.metadata === this.layeredMetadata && active.options?.emotion && request !== active) {
                    // Retire the superseded decode without clearing the visible emotion or home policy.
                    this._reviewedRequest = (this._reviewedRequest || 0) + 1;
                    this._reviewedPreparing = false; this._reviewedPreparingSlot = null; this._reviewedPreparingEmotion = null;
                    this._reviewedPreparingRequest = null; this._reviewedPreparingDrag = null;
                    this._reviewedRetry = null;
                }
            }
            if (target === this.layeredStateIndex && !repeatClick) {
                if (top?.kind === 'talking' && this.hasReviewedActions()
                    && this._trackedPlayback?.data === this.layeredMetadata.tracked_animations[target]) {
                    if (this._trackedPlayback.reviewedSlot !== top) {
                        this._trackedPlayback.reviewedSlot = top;
                        // The home policy was captured before speech took ownership.
                        this.applyReviewedPlaybackOptions({}, true);
                    }
                }
                if (!top && this.hasReviewedActions() && !this.hasPendingReviewedAction()
                    && this._trackedPlayback?.reviewedSlot) {
                    this._trackedPlayback.reviewedSlot = null;
                    if (expiredHome) {
                        this.currentEmotion = null; this.activeLayeredEmotionIndex = null;
                        this.applyReviewedPlaybackOptions({}, true);
                    }
                    if (homePolicy) this.applyReviewedPlaybackOptions({ reviewedHomePolicy: homePolicy });
                    this._reviewedSlotHomePolicy = null;
                    if (this.isSpeaking && !this.layeredEmotionHeld()) {
                        const home = this.layeredSlotHomeIndex;
                        const speech = this.syncLayeredSpeechSlot();
                        this.layeredSlotHomeIndex = home;
                        // Speech captured the restored home deadline and hold policy.
                        if (speech) return true;
                    }
                }
                if (!top && this.hasReviewedActions() && this.hasPendingReviewedAction()
                    && this._trackedPlayback?.reviewedSlot) this._reviewedSlotNeedsSync = this.layeredMetadata;
                return false;
            }
            if (this.hasReviewedActions() && (this._renderingPaused || this._reviewedHidden)) {
                this._reviewedSlotNeedsSync = this.layeredMetadata;
                return false;
            }
            // Releasing the last slot must not replace an already accepted handoff with home.
            if (!top && this.hasReviewedActions() && this.hasPendingReviewedAction()) {
                this._reviewedSlotNeedsSync = this.layeredMetadata;
                return false;
            }
            return this.setLayeredStateIndex(target, {
                source: top ? `slot:${top.kind}` : 'slot-home',
                reviewedSlot: top,
                force: repeatClick || (top?.kind === 'talking' && this.statePriority() === 'talking'),
                reviewedHomePolicy: homePolicy,
            });
        }

        // 返回的是"这一格存在、由槽管着"，不是"画面变了没有"：调用方用它决定要不要
        // 再走平铺那套换 src 的逻辑，两件事不能混在一起判断。
        setLayeredTransientSlot(kind) {
            const index = this.layeredSlotStateIndex(kind);
            if (index === null) return false;
            const stack = this.layeredSlotStack();
            const hadSlots = stack.length > 0;
            if (kind === 'talking' && this.hasReviewedActions()) this.clearLayeredTransientSlot('click', { apply: false });
            // A pending return still owns the original home, not the visible outgoing clip.
            const returningHome = this.hasReviewedActions() && this.reviewedPendingRequest()?.options?.source === 'slot-home';
            if (!stack.length && !hadSlots && !returningHome) {
                this.layeredSlotHomeIndex = this.layeredStateIndex;
                if (this.hasReviewedActions()) this._reviewedSlotHomePolicy = { metadata: this.layeredMetadata, index: this.layeredStateIndex, deadline: this._reviewedReturnDeadline, holdLast: this._reviewedHoldLast };
            }
            const existing = stack.findIndex((slot) => slot.kind === kind);
            if (existing >= 0) stack.splice(existing, 1);
            // Speech stays below a drag regardless of which started first.
            const drag = kind === 'talking' ? stack.findIndex((slot) => slot.kind === 'drag') : -1;
            if (drag >= 0) stack.splice(drag, 0, { kind, index });
            else stack.push({ kind, index });
            this.applyLayeredSlotStack({ restartClick: kind === 'click' });
            return true;
        }

        clearLayeredTransientSlot(kind, { apply = true } = {}) {
            const stack = this.layeredSlotStack();
            const before = stack.length;
            for (let i = stack.length - 1; i >= 0; i -= 1) {
                if (stack[i].kind === kind) stack.splice(i, 1);
            }
            if (stack.length === before) return false;
            if (this._reviewedPreparingSlot && !stack.includes(this._reviewedPreparingSlot)) {
                this._reviewedRequest = (this._reviewedRequest || 0) + 1;
                this._reviewedPreparing = false;
                this._reviewedPreparingSlot = null;
                this._reviewedPreparingRequest = null;
                this._reviewedPreparingDrag = null;
            }
            if (this._reviewedQueued?.options.reviewedSlot && !stack.includes(this._reviewedQueued.options.reviewedSlot)) this._reviewedQueued = null;
            if (this._reviewedRetry?.options?.reviewedSlot && !stack.includes(this._reviewedRetry.options.reviewedSlot)) this._reviewedRetry = null;
            return apply ? this.applyLayeredSlotStack() : true;
        }

        resetLayeredTransientSlots() {
            this.layeredTransientSlots = [];
            this.layeredSlotHomeIndex = null;
            this._reviewedSlotHomePolicy = null;
        }

        // 情绪优先时，被瞬时动作盖住的情绪也保留优先级（与平铺的仲裁同一条规则）。
        syncLayeredSpeechSlot() {
            if (!this.isLayeredActive()) return false;
            if (!this.isSpeaking) return this.clearLayeredTransientSlot('talking');
            if (this.statePriority() === 'emotion' && (this.emotionImage || this.layeredEmotionHeld())) {
                return this.clearLayeredTransientSlot('talking');
            }
            return this.setLayeredTransientSlot('talking');
        }

        stateToSrc(state) {
            // 说话优先时，整段话期间情绪不进画面 —— 注意 'idle' 那一支：口型节拍每
            // 150ms 就把 talking/idle 切一次，这里漏了 emotionImage 就会在说话中间
            // 一闪一闪插进情绪动作（就是"说话优先没用"的成因）。
            const shown = this.emotionBlockedBySpeech() ? '' : this.emotionImage;
            if (state === 'talking') {
                // 情绪优先：有情绪在显示时，说话不得覆盖它
                if (this.statePriority() === 'emotion' && shown) return shown;
                if (!this.hasIndependentTalkingImage() && shown) return shown;
                return this.config.talking_image || shown || this.config.idle_image || DEFAULT_PLACEHOLDER;
            }
            if (state === 'idle') return shown || this.config.idle_image || DEFAULT_PLACEHOLDER;
            const emotionKey = `${state}_image`;
            return this.config[emotionKey] || this.config.idle_image || DEFAULT_PLACEHOLDER;
        }

        normalizeEmotionName(emotion) {
            return String(emotion || '').trim().toLowerCase().replace(/[^a-z0-9_-]/g, '');
        }

        emotionImageFor(emotion) {
            const key = EMOTION_IMAGE_KEYS[this.normalizeEmotionName(emotion)];
            return key ? this.config[key] || '' : '';
        }

        hasIndependentTalkingImage() {
            const talking = this.config.talking_image || '';
            return !!(talking && talking !== this.config.idle_image);
        }

        flushReviewedEmotionClear() {
            if (!this._reviewedClearEmotionMetadata || this._renderingPaused || this._reviewedHidden) return;
            const current = this._reviewedClearEmotionMetadata === this.layeredMetadata;
            this._reviewedClearEmotionMetadata = null;
            if (current && this.hasReviewedActions()) this.clearEmotion({ preservePending: true });
        }

        clearEmotion(options = {}) {
            if (this.hasReviewedActions()) {
                if (this.emotionTimer) { clearTimeout(this.emotionTimer); this.emotionTimer = null; }
                // Retire only emotion work: independent queued slots/actions remain valid.
                if (this._reviewedPreparingEmotion) {
                    this._reviewedRequest = (this._reviewedRequest || 0) + 1;
                    this._reviewedPreparing = false;
                    this._reviewedPreparingEmotion = null;
                    this._reviewedPreparingRequest = null;
                }
                const belongsToEmotion = request => request?.options?.emotion
                    || (Number.isFinite(this.activeLayeredEmotionIndex) && request?.index === this.activeLayeredEmotionIndex
                        && request?.options?.source === 'slot-home');
                if (belongsToEmotion(this._reviewedQueued)) this._reviewedQueued = null;
                if (belongsToEmotion(this._reviewedRetry)) this._reviewedRetry = null;
                if (Number.isFinite(this.activeLayeredEmotionIndex) && this.layeredSlotHomeIndex === this.activeLayeredEmotionIndex) {
                    this.layeredSlotHomeIndex = this.reviewedChooseIdle();
                }
                this.currentEmotion = null; this.activeLayeredEmotionIndex = null;
                if (!options.preservePending) this.clearPendingEmotion();
                this._reviewedSlotHomePolicy = null;
                if (options.render !== false) {
                    if (this._renderingPaused || this._reviewedHidden) {
                        this._reviewedClearEmotionMetadata = this.layeredMetadata;
                        return true;
                    }
                    // Accepted independent work owns the next handoff; do not replace it with idle.
                    if (this.hasPendingReviewedAction()) {
                        this._reviewedSlotNeedsSync = this.layeredMetadata;
                        return true;
                    }
                    if (this.layeredSlotStack().includes(this._trackedPlayback?.reviewedSlot)) return true;
                    if (this.isSpeaking) {
                        const idle = this.reviewedChooseIdle();
                        const speech = this.syncLayeredSpeechSlot();
                        this.layeredSlotHomeIndex = idle;
                        this._reviewedSlotHomePolicy = null;
                        if (speech) return true;
                    }
                    // A committed transient action releases itself on its own playback clock.
                    if (this.layeredSlotStack().length) return true;
                    return this.requestReviewedState(0, { source: 'emotion-clear', returnToIdle: true });
                }
                return true;
            }
            if (this.emotionTimer) {
                clearTimeout(this.emotionTimer);
                this.emotionTimer = null;
            }
            this.currentEmotion = null;
            this.emotionImage = '';
            if (options.render !== false && this.isLayeredActive()) {
                this.activeLayeredEmotionIndex = null;
                this.clearPendingEmotion();
                // 情绪退出后"家"回到默认状态；但若说话/拖动正占着状态槽，画面归槽管，
                // 不能在这里抢回待机（那样说话会看着像被情绪打断后再也没回来）。
                this.layeredSlotHomeIndex = 0;
                if (!this.layeredSlotStack().length) {
                    this.setLayeredStateIndex(0, { source: 'emotion-clear' });
                }
                // 情绪让位给说话时，情绪一结束就该把口型接回来
                if (this.isSpeaking) {
                    this.setState('talking', { restartLayeredAnimation: false });
                    this.syncLayeredSpeechSlot();
                }
            } else if (options.render !== false) {
                const nextState = this.isSpeaking && this.speakingMouthOpen && this.hasIndependentTalkingImage()
                    ? 'talking'
                    : 'idle';
                this.setState(nextState, { restartLayeredAnimation: false });
            }
            return true;
        }

        setLayeredEmotion(emotionName, options = {}) {
            if (this.hasReviewedActions()) {
                const index = this.reviewedPick(emotionName);
                if (index === null) return false;
                if (this.emotionTimer) { clearTimeout(this.emotionTimer); this.emotionTimer = null; }
                this.clearPendingEmotion();
                return this.requestReviewedState(index, {
                    source: 'emotion', emotion: emotionName,
                    // Default duration is chosen again if speech defers to another variant.
                    emotionOptions: { durationMs: options.durationMs },
                    ...(options.durationMs === undefined
                        ? (this.layeredMetadata.tracked_animations[index]?.playback === 'once'
                            ? {} : { returnToDefaultAfterMs: DEFAULT_EMOTION_DURATION_MS })
                        : { returnToDefaultAfterMs: Number(options.durationMs) })
                });
            }
            if (!this.isLayeredActive()) return false;
            const stateIndex = this.layeredEmotionTarget(emotionName);
            if (stateIndex === null) return false;
            this.clearPendingEmotion();
            if (this.emotionTimer) {
                clearTimeout(this.emotionTimer);
                this.emotionTimer = null;
            }
            this.currentEmotion = emotionName;
            this.emotionImage = '';
            this.activeLayeredEmotionIndex = stateIndex;
            const durationMs = Number(options.durationMs);
            const shouldAutoClear = options.durationMs === undefined
                ? true
                : Number.isFinite(durationMs) && durationMs > 0;
            if (shouldAutoClear) {
                this.emotionTimer = setTimeout(() => {
                    this.emotionTimer = null;
                    this.clearEmotion();
                }, options.durationMs === undefined
                    ? (this.layeredMetadata?.tracked_animations?.[stateIndex]?.playback === 'once'
                        ? this.layeredMetadata.tracked_animations[stateIndex].duration_ms : DEFAULT_EMOTION_DURATION_MS)
                    : durationMs);
            }
            return this.setLayeredStateIndex(stateIndex, { source: 'emotion' });
        }

        setEmotion(emotion, options = {}) {
            options = options && typeof options === 'object' ? options : {};
            const emotionName = this.normalizeEmotionName(emotion);
            if (CLEAR_EMOTIONS.has(emotionName)) {
                return this.clearEmotion();
            }
            // 说话优先 + 正在说话：这一条情绪不进画面，攒到话说完再补（平铺和分层同一套）。
            // 先作废当前正在显示的那条，否则它的定时器会在说话中途把情绪插回画面。
            if (this.emotionBlockedBySpeech()) {
                const hasTarget = this.hasReviewedActions()
                    ? (this.layeredMetadata.reviewed_actions.groups[emotionName]?.length || 0) > 0
                    : this.isLayeredActive() ? this.layeredEmotionTarget(emotionName) !== null : Boolean(this.emotionImageFor(emotionName));
                if (!hasTarget) return false;
                if (this.hasReviewedActions()) {
                    this.clearEmotion({ render: false });
                    this.layeredSlotHomeIndex = this.reviewedChooseIdle();
                    this.pendingEmotion = { name: emotionName, options, metadata: this.layeredMetadata };
                } else {
                    this.clearEmotion();
                    this.currentEmotion = emotionName;
                    this.pendingEmotion = { name: emotionName, options };
                }
                return true;
            }
            if (this.isLayeredActive()) return this.setLayeredEmotion(emotionName, options);
            const nextImage = this.emotionImageFor(emotionName);
            if (!nextImage) return false;
            this.clearPendingEmotion();

            if (this.emotionTimer) {
                clearTimeout(this.emotionTimer);
                this.emotionTimer = null;
            }
            this.currentEmotion = emotionName;
            this.emotionImage = nextImage;
            const durationMs = Number(options.durationMs);
            const shouldAutoClear = options.durationMs === undefined
                ? true
                : Number.isFinite(durationMs) && durationMs > 0;
            if (shouldAutoClear) {
                this.emotionTimer = setTimeout(() => {
                    this.emotionTimer = null;
                    this.clearEmotion();
                }, options.durationMs === undefined ? DEFAULT_EMOTION_DURATION_MS : durationMs);
            }
            const nextState = this.isSpeaking && this.speakingMouthOpen && this.hasIndependentTalkingImage()
                ? 'talking'
                : 'idle';
            this.setState(nextState, { restartLayeredAnimation: false });
            return true;
        }

        setState(state, options = {}) {
            this.state = state || 'idle';
            this.ensureContainer();
            if (this.isLayeredActive()) {
                this.drawLayeredState(this.state);
                if (options.restartLayeredAnimation !== false) {
                    this.restartLayeredAnimationLoop();
                } else if (!this.layeredAnimationFrame && this.hasMotionLayersForCurrentState()) {
                    this.startLayeredAnimationLoop({ preserveTimeline: true });
                }
                this.applyTransform();
                this.updateLockIconPosition();
                return;
            }
            const nextSrc = this.stateToSrc(this.state);
            if (this.image && this.image.getAttribute('src') !== nextSrc) {
                assignImageSource(this.image, nextSrc);
            }
            this.applyTransform();
            this.updateLockIconPosition();
        }

        currentRemixStateSettings() {
            const settings = this.layeredMetadata && this.layeredMetadata.settings;
            const states = settings && Array.isArray(settings.states) ? settings.states : [];
            return states[this.layeredStateIndex] || states[0] || {};
        }

        speakingBounceConfig() {
            if (this._trackedPlayback) return null;
            if (this.isLayeredRemixModel()) return null;
            if (this.isLayeredActive()) return null;
            const settings = this.layeredMetadata && this.layeredMetadata.settings;
            const stateSettings = this.currentRemixStateSettings();
            const mouthAnimation = String(stateSettings.current_mo_anim || '').toLowerCase();
            if (!mouthAnimation.includes('bounce')) return null;
            const gravity = Math.max(100, Number(settings?.bounceGravity) || 575);
            const slider = Math.max(0, Number(settings?.bounceSlider) || 250);
            const squishAmount = Number(stateSettings.squish_amount) || 1;
            return {
                amplitude: Math.max(4, Math.min(22, slider / 18)),
                duration: Math.max(180, Math.min(520, 90000 / gravity + 170)),
                squish: Math.max(0, Math.min(0.08, Math.abs(squishAmount - 1) * 1.8 || 0.025))
            };
        }

        currentSpeakingBounceTransform(now = performance.now()) {
            if (!this.speakingBounceStart || !this.speakingBounceDuration) {
                return { y: 0, scaleX: 1, scaleY: 1 };
            }
            const progress = (now - this.speakingBounceStart) / this.speakingBounceDuration;
            if (progress >= 1) {
                return { y: 0, scaleX: 1, scaleY: 1 };
            }
            const clamped = Math.max(0, progress);
            const peakAt = 0.28;
            const lift = clamped < peakAt
                ? Math.sin((clamped / peakAt) * Math.PI / 2)
                : (1 + Math.cos(((clamped - peakAt) / (1 - peakAt)) * Math.PI)) / 2;
            const landing = clamped > 0.68 ? Math.sin(Math.PI * Math.min(1, (clamped - 0.68) / 0.32)) : 0;
            return {
                y: -this.speakingBounceAmplitude * lift,
                scaleX: 1 + this.speakingBounceSquish * landing,
                scaleY: 1 - this.speakingBounceSquish * landing
            };
        }

        stopSpeakingBounceAnimation() {
            if (this.speakingBounceFrame) {
                this._cancelPacedFrame(this.speakingBounceFrame);
                this.speakingBounceFrame = null;
            }
            this.speakingBounceStart = 0;
            this.speakingBounceDuration = 0;
            this.speakingBounceAmplitude = 0;
            this.speakingBounceSquish = 0;
            this._syncIdleTickStateFromLoops();
            this.applyTransform();
        }

        startSpeakingBounceAnimation() {
            if (this._renderingPaused) return;
            const config = this.speakingBounceConfig();
            if (!config) return;
            const now = performance.now();
            if (now - this.lastSpeakingBounceAt < 220) return;
            this.lastSpeakingBounceAt = now;
            this.speakingBounceStart = now;
            this.speakingBounceDuration = config.duration;
            this.speakingBounceAmplitude = config.amplitude;
            this.speakingBounceSquish = config.squish;
            if (this.speakingBounceFrame) {
                this._cancelPacedFrame(this.speakingBounceFrame);
                this.speakingBounceFrame = null;
            }
            this._syncIdleTickStateFromLoops();
            const tick = (timestamp = performance.now()) => {
                const progress = (timestamp - this.speakingBounceStart) / this.speakingBounceDuration;
                if (progress >= 1 || !this.container || this.container.style.display === 'none') {
                    this.speakingBounceFrame = null;
                    this.speakingBounceStart = 0;
                    this._syncIdleTickStateFromLoops();
                    this.applyTransform();
                    return;
                }
                this.applyAnimationTransform(timestamp);
                this.updateOverlayPositionsForAnimation(timestamp);
                this.speakingBounceFrame = this._schedulePacedFrame(tick);
            };
            this.speakingBounceFrame = this._schedulePacedFrame(tick);
        }

        currentTalkingHopTransform(timestamp = performance.now()) {
            if (!this.talkingHopStart || !this.talkingHopAmplitude || !this.talkingHopPeriodMs) {
                return { y: 0, scaleX: 1, scaleY: 1 };
            }
            const elapsed = Math.max(0, timestamp - this.talkingHopStart);
            const progress = (elapsed % this.talkingHopPeriodMs) / this.talkingHopPeriodMs;
            const wave = Math.sin(progress * Math.PI);
            return {
                y: -this.talkingHopAmplitude * wave,
                scaleX: 1,
                scaleY: 1 + 0.004 * wave
            };
        }

        startTalkingHopAnimation() {
            if (this._trackedPlayback) return;
            if (this._renderingPaused) return;
            if (this.talkingHopFrame || !this.isSpeaking || !this.isLayeredActive()) return;
            this.talkingHopStart = performance.now();
            this.talkingHopAmplitude = 4.5;
            this.talkingHopPeriodMs = 260;
            this._syncIdleTickStateFromLoops();
            const scheduleNext = () => {
                const pacing = window.nekoFramePacing;
                if (pacing && typeof pacing.requestPacedFrame === 'function') {
                    this.talkingHopFrame = pacing.requestPacedFrame(tick);
                    return;
                }
                this.talkingHopFrame = requestAnimationFrame(tick);
            };
            const tick = (timestamp = performance.now()) => {
                if (!this.isSpeaking || !this.container || this.container.style.display === 'none') {
                    this.stopTalkingHopAnimation();
                    return;
                }
                this.applyAnimationTransform(timestamp);
                this.updateOverlayPositionsForAnimation(timestamp);
                scheduleNext();
            };
            scheduleNext();
        }

        startCostumeChangeHopAnimation() {
            if (this.talkingHopFrame || !this.isLayeredActive()) return;
            // 弹跳期间保持动画循环满帧
            this._layeredFullRateHoldUntil = performance.now() + PNGTUBER_FULL_RATE_HOLD_MS;
            this.talkingHopStart = performance.now();
            this.talkingHopAmplitude = 4.5;
            this.talkingHopPeriodMs = 260;
            this._syncIdleTickStateFromLoops();
            const tick = (timestamp = performance.now()) => {
                const elapsed = timestamp - this.talkingHopStart;
                if (elapsed >= this.talkingHopPeriodMs || !this.container || this.container.style.display === 'none') {
                    this.stopTalkingHopAnimation();
                    return;
                }
                this.applyAnimationTransform(timestamp);
                this.updateOverlayPositionsForAnimation(timestamp);
                this.talkingHopFrame = this._schedulePacedFrame(tick);
            };
            this.talkingHopFrame = this._schedulePacedFrame(tick);
        }

        stopTalkingHopAnimation() {
            if (typeof this.talkingHopFrame === 'function') {
                try { this.talkingHopFrame(); } catch (_) {}
                this.talkingHopFrame = null;
            } else if (this.talkingHopFrame) {
                cancelAnimationFrame(this.talkingHopFrame);
                this.talkingHopFrame = null;
            }
            this.talkingHopStart = 0;
            this.talkingHopAmplitude = 0;
            this.talkingHopPeriodMs = 0;
            this._syncIdleTickStateFromLoops();
            this.applyTransform();
        }

        applyLipSyncMouthState(open) {
            if (this.lipSyncMouthState === open && this.speakingMouthOpen === open) return;
            this.lipSyncMouthState = open;
            this.speakingMouthOpen = open;
            if (open) {
                this.startSpeakingBounceAnimation();
            }
            this.setState(open ? 'talking' : 'idle', { restartLayeredAnimation: false });
        }

        startLipSync(analyser) {
            if (this._renderingPaused) return false;
            if (!analyser || typeof analyser.getByteTimeDomainData !== 'function') {
                this.startSpeakingMouthAnimation();
                return false;
            }
            if (typeof this.lipSyncFrame === 'function') {
                try { this.lipSyncFrame(); } catch (_) {}
                this.lipSyncFrame = null;
            } else if (this.lipSyncFrame) {
                cancelAnimationFrame(this.lipSyncFrame);
                this.lipSyncFrame = null;
            }
            if (this.speakingMouthTimer) {
                clearTimeout(this.speakingMouthTimer);
                this.speakingMouthTimer = null;
            }
            this.isSpeaking = true;
            this._syncIdleTickStateFromLoops();
            this.startTalkingHopAnimation();
            this.syncLayeredSpeechSlot();
            this.lipSyncMouthOpen = 0;
            this._trackedViseme = 'a';
            this._trackedVisemeAt = 0;
            this._trackedVisemeVote = null;
            this.lipSyncMouthState = !!this.speakingMouthOpen;
            this.lipSyncLastStateChangeAt = performance.now();
            this.lipSyncNextPulseAt = this.lipSyncLastStateChangeAt;
            this.lipSyncPulseCloseAt = 0;
            const sampleSize = Math.max(32, Number(analyser.fftSize) || 2048);
            const dataArray = new Uint8Array(sampleSize);
            const scheduleNext = () => {
                const pacing = window.nekoFramePacing;
                const pacedByTimer = !!(
                    pacing
                    && typeof pacing.requestPacedFrame === 'function'
                    && (
                        (typeof pacing.currentTimerTickFps === 'function' && pacing.currentTimerTickFps() != null)
                        || (typeof pacing.activeTimerTickFps === 'function' && pacing.activeTimerTickFps() != null)
                    )
                );
                if (pacedByTimer) {
                    this.lipSyncFrame = pacing.requestPacedFrame(tick);
                    return;
                }
                this.lipSyncFrame = requestAnimationFrame(tick);
            };
            const tick = (timestamp = performance.now()) => {
                if (!this.isSpeaking || !analyser || typeof analyser.getByteTimeDomainData !== 'function') {
                    this.stopLipSync();
                    return;
                }
                analyser.getByteTimeDomainData(dataArray);
                let sum = 0;
                for (let i = 0; i < dataArray.length; i += 1) {
                    const value = (dataArray[i] - 128) / 128;
                    sum += value * value;
                }
                const rms = Math.sqrt(sum / dataArray.length);
                if (this._trackedPlayback?.data.mouth_renderer === 'viseme_v1') {
                    this.updateTrackedViseme(dataArray, analyser, rms, timestamp);
                }
                const targetOpen = Math.min(1, rms * 10);
                this.lipSyncMouthOpen = this.lipSyncMouthOpen * 0.55 + targetOpen * 0.45;
                if (this._trackedPlayback) {
                    // Continuous amplitude is rendered separately from the legacy binary pulse.
                    this.speakingMouthOpen = this.lipSyncMouthOpen >= 0.07;
                    scheduleNext();
                    return;
                }
                const activeThreshold = 0.16;
                const quietThreshold = 0.07;
                const pulseOpenMs = Math.max(42, Math.min(72, 42 + this.lipSyncMouthOpen * 34));
                const pulseGapMs = Math.max(45, Math.min(135, 135 - this.lipSyncMouthOpen * 90));
                if (this.lipSyncMouthState && timestamp >= this.lipSyncPulseCloseAt) {
                    this.applyLipSyncMouthState(false);
                    this.lipSyncNextPulseAt = timestamp + pulseGapMs;
                } else if (!this.lipSyncMouthState && this.lipSyncMouthOpen >= activeThreshold && timestamp >= this.lipSyncNextPulseAt) {
                    this.applyLipSyncMouthState(true);
                    this.lipSyncPulseCloseAt = timestamp + pulseOpenMs;
                } else if (this.lipSyncMouthState && this.lipSyncMouthOpen <= quietThreshold) {
                    this.applyLipSyncMouthState(false);
                    this.lipSyncNextPulseAt = timestamp + pulseGapMs;
                }
                scheduleNext();
            };
            scheduleNext();
            return true;
        }

        stopLipSync() {
            this._trackedVisemeTimeline = null;
            this._trackedViseme = 'closed';
            this._trackedVisemeVote = null;
            if (typeof this.lipSyncFrame === 'function') {
                try { this.lipSyncFrame(); } catch (_) {}
                this.lipSyncFrame = null;
            } else if (this.lipSyncFrame) {
                cancelAnimationFrame(this.lipSyncFrame);
                this.lipSyncFrame = null;
            }
            this.lipSyncMouthOpen = 0;
            this.lipSyncMouthState = false;
            this.lipSyncLastStateChangeAt = 0;
            this.lipSyncNextPulseAt = 0;
            this.lipSyncPulseCloseAt = 0;
            this.stopTalkingHopAnimation();
            this._syncIdleTickStateFromLoops();
            if (this.speakingMouthOpen) {
                this.speakingMouthOpen = false;
                this.setState('idle', { restartLayeredAnimation: false });
            }
        }

        scheduleSpeakingMouthFrame() {
            if (this._renderingPaused) return;
            if (!this.isSpeaking) return;
            if (this.lipSyncFrame) return;
            const nextDelay = this.speakingMouthOpen
                ? 80 + Math.random() * 90
                : 55 + Math.random() * 95;
            this.speakingMouthTimer = setTimeout(() => {
                this.speakingMouthTimer = null;
                if (!this.isSpeaking || this.lipSyncFrame) return;
                this.speakingMouthOpen = !this.speakingMouthOpen;
                if (this.speakingMouthOpen) {
                    this.startSpeakingBounceAnimation();
                }
                this.setState(this.speakingMouthOpen ? 'talking' : 'idle', { restartLayeredAnimation: false });
                this.scheduleSpeakingMouthFrame();
            }, nextDelay);
        }

        startSpeakingMouthAnimation() {
            if (this._renderingPaused) return;
            this.isSpeaking = true;
            this._syncIdleTickStateFromLoops();
            this.startTalkingHopAnimation();
            // 分层包：说话在状态目录里有自己的那一格时，由它占住状态槽。
            // 必须放在下面两个 return 之前 —— 口型节拍会反复调用这里，
            // 早退的那几次同样要保证槽是占着的。
            this.syncLayeredSpeechSlot();
            if (this.lipSyncFrame) return;
            if (this.speakingMouthTimer) return;
            // stopLipSync closes the previous utterance; fallback speech starts a new vowel.
            if (this._trackedPlayback?.data.mouth_renderer === 'viseme_v1') {
                this._trackedViseme = 'a';
                this._trackedVisemeAt = 0;
                this._trackedVisemeVote = null;
            }
            this.speakingMouthOpen = true;
            this.startSpeakingBounceAnimation();
            if (!(this.statePriority() === 'emotion' && this.emotionIsActive())) {
                this.setState('talking', { restartLayeredAnimation: false });
            }
            this.scheduleSpeakingMouthFrame();
        }

        stopSpeakingMouthAnimation() {
            this.isSpeaking = false;
            this.speakingMouthOpen = false;
            // 话说完了：状态槽要还给情绪或待机（isSpeaking 已置否，这里走的是释放分支）
            this.syncLayeredSpeechSlot();
            if (this.speakingMouthTimer) {
                clearTimeout(this.speakingMouthTimer);
                this.speakingMouthTimer = null;
            }
            this.stopLipSync();
            this.stopTalkingHopAnimation();
            this.stopSpeakingBounceAnimation();
            this._syncIdleTickStateFromLoops();
        }

        renderedLayerCountForState(stateName) {
            if (!this.isLayeredActive()) return 0;
            const layers = Array.isArray(this.layeredMetadata.layers) ? this.layeredMetadata.layers : [];
            return layers.filter((layer) => this.shouldRenderLayer(layer, stateName)).length;
        }

        renderedLayerDebugInfo(stateName) {
            if (!this.isLayeredActive()) return [];
            const layers = Array.isArray(this.layeredMetadata.layers) ? this.layeredMetadata.layers : [];
            return layers
                .filter((layer) => this.shouldRenderLayer(layer, stateName))
                .sort((a, b) => this.compareLayerRenderOrder(a, b, stateName))
                .map((layer) => {
                    const layerState = this.layerStateForRender(layer, stateName);
                    const img = this.layeredImages.get(layer._imageIndex);
                    const frame = img ? this.stateFrameInfo(layer, layerState, img) : null;
                    const mesh = this.currentLayerMesh(layer, layerState);
                    const meshRuntime = this.layerMeshRuntimeEnabled(layer, layerState);
                    const physicsRuntime = this.stateHasRemixPhysics(layerState);
                    return {
                        name: layer.name || '',
                        order: Number(layer.order || 0),
                        sprite_id: layer.sprite_id ?? null,
                        parent_id: layer.parent_id ?? null,
                        x: Number(layerState.x ?? layer.x ?? 0),
                        y: Number(layerState.y ?? layer.y ?? 0),
                        width: Number(layerState.frame_width ?? layer.width ?? 0),
                        height: Number(layerState.frame_height ?? layer.height ?? 0),
                        image_width: Number(layer.image_width ?? 0),
                        image_height: Number(layer.image_height ?? 0),
                        frame: frame ? frame.frame : Number(layerState.frame || 0),
                        frames: frame ? frame.frames : Number(layerState.frames || layerState.hframes || 1),
                        hframes: frame ? frame.hframes : Number(layerState.hframes || 1),
                        frame_animated: !!(frame && frame.animated),
                        visible: layerState.visible !== false,
                        ancestor_visible: layerState.ancestor_visible ?? layer.ancestor_visible ?? true,
                        should_talk: !!(layerState.effective_should_talk ?? layerState.should_talk),
                        open_mouth: !!(layerState.effective_open_mouth ?? layerState.open_mouth),
                        should_blink: !!(layerState.effective_should_blink ?? layerState.should_blink),
                        open_eyes: (layerState.effective_open_eyes ?? layerState.open_eyes) !== false,
                        meshMetadata: !!mesh,
                        meshRuntime,
                        meshReason: meshRuntime ? '' : (mesh?.degrade_reason || (mesh ? 'mesh runtime feature disabled' : 'mesh metadata absent')),
                        physicsRuntime,
                        physicsVersion: this.layeredRuntimeFeatureEnabled('physics_v2') ? 2 : 1
                    };
                });
        }

        getDebugState() {
            const container = this.container || document.getElementById(this.containerId);
            const image = this.image || this.imageElement || this.canvasElement;
            const stateSettings = this.currentRemixStateSettings();
            const now = performance.now();
            const bounceProgress = this.speakingBounceStart && this.speakingBounceDuration
                ? Math.max(0, Math.min(1, (now - this.speakingBounceStart) / this.speakingBounceDuration))
                : 0;
            const layers = this.layeredMetadata && Array.isArray(this.layeredMetadata.layers)
                ? this.layeredMetadata.layers
                : [];
            const metadataCapabilities = Object.assign({}, this.layeredMetadata?.capabilities || {});
            const runtimeFeatures = Object.assign({}, this.layeredMetadata?.runtime_features || {});
            const unsupportedFeatures = Array.isArray(runtimeFeatures.unsupported_features)
                ? runtimeFeatures.unsupported_features.slice()
                : [];
            const enabledRuntimeFeatures = Object.keys(runtimeFeatures)
                .filter((key) => key !== 'unsupported_features' && runtimeFeatures[key] === true);
            const meshLayers = layers.filter((layer) => {
                const state = this.layerStateForRender(layer, this.state || 'idle');
                return this.layerMeshRuntimeEnabled(layer, state);
            }).length;
            const emotionSupported = this.isLayeredActive()
                ? this.layeredEmotionSupported()
                : Object.keys(EMOTION_IMAGE_KEYS).some((emotion) => !!this.emotionImageFor(emotion));
            const imageRect = image && typeof image.getBoundingClientRect === 'function'
                ? image.getBoundingClientRect()
                : null;
            return {
                active: !!(container && container.style.display !== 'none' && !container.classList.contains('hidden')),
                modelType: (window.lanlan_config?.model_type || '').toLowerCase() || null,
                state: this.state,
                currentEmotion: this.currentEmotion,
                emotionImage: this.emotionImage || null,
                emotionSupported,
                emotionTimer: !!this.emotionTimer,
                isSpeaking: !!this.isSpeaking,
                speakingMouthOpen: !!this.speakingMouthOpen,
                layered: this.isLayeredActive(),
                layeredConfigured: this.isLayeredConfigured(),
                layeredStateIndex: this.layeredStateIndex,
                layeredToggles: Object.fromEntries(this.layeredToggleVisibility || new Map()),
                sourceFormat: this.layeredMetadata?.source_format || this.config.source_format || null,
                adapterVersion: Number(this.layeredMetadata?.adapter_version || 1),
                metadataCapabilities,
                runtimeFeatures,
                enabledRuntimeFeatures,
                unsupportedFeatures,
                meshMetadata: metadataCapabilities.mesh_metadata === true || metadataCapabilities.mesh === true,
                meshRuntime: metadataCapabilities.mesh_runtime === true || runtimeFeatures.mesh_deformation === true,
                meshLayers,
                physicsVersion: runtimeFeatures.physics_v2 === true ? 2 : 1,
                layerCount: layers.length,
                renderedIdleLayerCount: this.renderedLayerCountForState('idle'),
                renderedTalkingLayerCount: this.renderedLayerCountForState('talking'),
                renderedLayers: this.renderedLayerDebugInfo(this.state || 'idle'),
                currentMoAnim: stateSettings.current_mo_anim || null,
                currentMcAnim: stateSettings.current_mc_anim || null,
                bounceActive: !!(this.speakingBounceFrame || (bounceProgress > 0 && bounceProgress < 1)),
                bounceProgress,
                timers: {
                    mouthTimer: !!this.speakingMouthTimer,
                    bounceFrame: !!this.speakingBounceFrame,
                    lipSyncFrame: !!this.lipSyncFrame,
                    talkingHopFrame: !!this.talkingHopFrame,
                    emotionTimer: !!this.emotionTimer,
                    blinkTimer: !!this.layeredBlinkTimer,
                    blinkEndTimer: !!this.layeredBlinkEndTimer,
                    returnIdleTimer: !!this.returnIdleTimer,
                    layeredAnimationFrame: !!this.layeredAnimationFrame,
                    layeredBreathingFrame: !!this.layeredBreathingFrame
                },
                container: {
                    id: this.containerId,
                    exists: !!container,
                    display: container ? container.style.display || '' : '',
                    visibility: container ? container.style.visibility || '' : '',
                    hiddenClass: !!(container && container.classList.contains('hidden'))
                },
                image: {
                    tag: image ? image.tagName : null,
                    src: image && image.getAttribute ? image.getAttribute('src') : null,
                    width: imageRect ? Math.round(imageRect.width) : 0,
                    height: imageRect ? Math.round(imageRect.height) : 0,
                    transform: image && image.style ? image.style.transform || '' : ''
                }
            };
        }

        setSpeaking(isSpeaking) {
            if (this._renderingPaused) {
                this.isSpeaking = !!isSpeaking;
                this.syncLayeredSpeechSlot();
                if (!this.isSpeaking) this.flushPendingEmotion();
                return;
            }
            if (this.returnIdleTimer) {
                clearTimeout(this.returnIdleTimer);
                this.returnIdleTimer = null;
            }
            if (this.clickTimer) {
                clearTimeout(this.clickTimer);
                this.clickTimer = null;
                // 点击闪动的复位定时器被取消：分层那一格"点击"占的槽要一起放开，
                // 否则说话一插进来，点击那一格会一直挂在画面上。
                this.clearLayeredTransientSlot('click');
            }
            if (isSpeaking) {
                this.startSpeakingMouthAnimation();
                return;
            }
            this.stopSpeakingMouthAnimation();
            const returnLoadGeneration = this._loadGeneration;
            this.returnIdleTimer = setTimeout(() => {
                this.returnIdleTimer = null;
                if (this._loadGeneration !== returnLoadGeneration) return;
                // Speech cleanup must not rewind an active tracked emotion while
                // its independent expiry timer keeps counting from the first play.
                const preserveEmotionTimeline = Boolean(this._trackedPlayback && (this.hasReviewedActions() || this.layeredEmotionHeld()));
                this.setState('idle', { restartLayeredAnimation: !preserveEmotionTimeline });
                // 说话期间被压住的情绪，在这里回到画面（若它还没过期）
                this.flushPendingEmotion();
            }, 160);
        }

        show() {
            this.settleReviewedHiddenTime();
            this._reviewedHidden = false;
            this.thawReviewedBodyClock();
            this.ensureContainer();
            this.container.classList.remove('hidden');
            this.container.style.display = 'block';
            this.container.style.visibility = 'visible';
            this.flushReviewedSlotSync();
            this.flushReviewedEmotionClear();
            if (this.pendingEmotion?.metadata && !this.isSpeaking) this.flushPendingEmotion();
            this.container.style.pointerEvents = isModelManagerPage() ? 'auto' : 'none';
            if (this.image) {
                this.image.style.visibility = 'visible';
                this.image.style.pointerEvents = this.isLocked ? 'none' : 'auto';
                this.applyTransform();
            }
            if (this.isLayeredActive()) {
                if (!this.layeredBlinkTimer && !this.layeredBlinkEndTimer) {
                    this.startLayeredBlinkLoop();
                }
                this.scheduleReviewedReturn();
                this.drawLayeredState();
                if (this.hasReviewedActions()) this.startLayeredAnimationLoop({ preserveTimeline: true });
                else this.restartLayeredAnimationLoop();
                this.attachLayeredHotkeys();
                this.attachLayeredPlayEvent();
                this.attachLayeredPointerTracking();
            }
            this.setupViewportRecovery();
        }

        hide() {
            this._teardownViewportRecovery?.();
            this.freezeReviewedBodyClock();
            if (!this._reviewedHidden && !this._renderingPaused && this.hasReviewedActions()) this._reviewedHiddenAt = performance.now();
            this._reviewedHidden = true;
            const recovery = this.hasReviewedActions() ? this._reviewedRecovery : null;
            this.cancelReviewedRequests();
            this._reviewedRecovery = recovery;
            if (this.pendingEmotion && this.pendingEmotion.metadata !== this.layeredMetadata) {
                if (this.currentEmotion === this.pendingEmotion.name) this.currentEmotion = '';
                this.clearPendingEmotion();
            }
            this.clearLayeredTimers();
            this.detachLayeredHotkeys();
            this.detachLayeredPlayEvent();
            this.detachLayeredPointerTracking();
            if (this.returnIdleTimer) {
                clearTimeout(this.returnIdleTimer);
                this.returnIdleTimer = null;
            }
            if (this.clickTimer) {
                clearTimeout(this.clickTimer);
                this.clickTimer = null;
            }
            this._interactiveBoostUntil = 0;
            if (this._interactiveBoostRestoreTimer) {
                clearTimeout(this._interactiveBoostRestoreTimer);
                this._interactiveBoostRestoreTimer = null;
            }
            this.stopSpeakingMouthAnimation();
            this.clearLayeredTransientSlot('click');
            this.clearLayeredTimers();
            // 隐藏前清掉锁定悬停淡化,避免换模型类型等不走解锁的路径把
            // locked-hover-fade 类留在容器上,下次 show() 时模型以 0.12 透明度出现
            if (typeof this._resetPngtuberLockedHoverFade === 'function') {
                this._resetPngtuberLockedHoverFade();
            }
            const container = this.container || document.getElementById(this.containerId);
            if (container) {
                container.style.display = 'none';
                container.classList.add('hidden');
            }
        }

        _hasRenderActivity() {
            if (this._renderingPaused || this._reviewedHidden) return false;
            const now = (typeof performance !== 'undefined' && typeof performance.now === 'function') ? performance.now() : Date.now();
            if (this._interactiveBoostUntil && now < this._interactiveBoostUntil) {
                return true;
            }
            if (typeof this._hasActiveInteractionForPacing === 'function' && this._hasActiveInteractionForPacing()) {
                return true;
            }
            if (typeof this._layeredAnimationNeedsFullRate === 'function') {
                return Boolean(this._layeredAnimationNeedsFullRate(now));
            }
            return false;
        }

        boostInteractiveFPS(durationMs) {
            if (this._renderingPaused || this._reviewedHidden) return;
            const holdMs = Math.max(100, Number(durationMs) || 3000);
            const now = (typeof performance !== 'undefined' && typeof performance.now === 'function') ? performance.now() : Date.now();
            const targetUntil = Math.max(this._interactiveBoostUntil || 0, now + holdMs);
            this._interactiveBoostUntil = targetUntil;
            if (this.isLayeredActive() && typeof this.hasMotionLayersForCurrentState === 'function' && this.hasMotionLayersForCurrentState()) {
                if (this.layeredAnimationFrame && this._layeredAnimationTick) {
                    const activeTimerFps = this._resolveActiveTimerTickFps();
                    if (activeTimerFps != null) {
                        this._enterIdleTickMode(activeTimerFps);
                    } else {
                        this._exitIdleTickMode(true);
                    }
                } else {
                    this.startLayeredAnimationLoop({ preserveTimeline: true });
                }
            } else {
                this._syncIdleTickStateFromLoops();
            }
            if (this._interactiveBoostRestoreTimer) {
                clearTimeout(this._interactiveBoostRestoreTimer);
                this._interactiveBoostRestoreTimer = null;
            }
            if (window.__NEKO_DISABLE_AVATAR_IDLE_THROTTLE__ === true) return;
            const scheduleRestore = (delayMs) => {
                if (this._interactiveBoostRestoreTimer) {
                    clearTimeout(this._interactiveBoostRestoreTimer);
                    this._interactiveBoostRestoreTimer = null;
                }
                this._interactiveBoostRestoreTimer = setTimeout(() => {
                    this._interactiveBoostRestoreTimer = null;
                    const currentNow = (typeof performance !== 'undefined' && typeof performance.now === 'function')
                        ? performance.now()
                        : Date.now();
                    if (this._interactiveBoostUntil && currentNow < this._interactiveBoostUntil) {
                        if (!this._renderingPaused && !this._reviewedHidden) {
                            scheduleRestore(Math.max(1, Math.ceil(this._interactiveBoostUntil - currentNow)));
                        }
                        return;
                    }
                    this._interactiveBoostUntil = 0;
                    if (this._renderingPaused || this._reviewedHidden) return;
                    if (!this._hasRenderActivity()) {
                        if (this.isLayeredActive() && this.layeredAnimationFrame) {
                            this._enterIdleTickMode(this._resolveIdleFps());
                        } else {
                            this._syncIdleTickStateFromLoops();
                        }
                    }
                }, Math.max(1, Math.ceil(delayMs)));
            };
            scheduleRestore(targetUntil - now);
        }

        cleanupUI() {
            if (this._pngtuberHideButtonsTimer) {
                clearTimeout(this._pngtuberHideButtonsTimer);
                this._pngtuberHideButtonsTimer = null;
            }
            if (this._pngtuberPointerEvaluateFrame) {
                this._cancelPacedFrame(this._pngtuberPointerEvaluateFrame);
                this._pngtuberPointerEvaluateFrame = null;
            }
            if (this._outsideClickHandler && typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
                document.removeEventListener('click', this._outsideClickHandler);
                this._outsideClickHandler = null;
            }
            if (typeof this.closeAllPopups === 'function') {
                try { this.closeAllPopups(); } catch (_) {}
            }
            if (typeof this.cleanupFloatingButtons === 'function') {
                this.cleanupFloatingButtons();
            } else if (typeof document !== 'undefined' && typeof document.querySelectorAll === 'function') {
                document.querySelectorAll('#pngtuber-floating-buttons, #pngtuber-lock-icon, #pngtuber-return-button-container, [data-neko-sidepanel-owner^="pngtuber-popup-"]')
                    .forEach((el) => {
                        if (typeof window._removeNekoFloatingButtonsElement === 'function') {
                            window._removeNekoFloatingButtonsElement(el);
                        } else {
                            el.remove();
                        }
                    });
            }
            this._lockIconElement = null;
        }

        getCaptureDrawable() {
            if (this._reviewedHidden) return null;
            const container = this.container || document.getElementById(this.containerId);
            if (container && (container.classList?.contains('hidden') || container.style?.display === 'none')) {
                return null;
            }
            if (this.isLayeredActive() && this.canvasElement) {
                return this.canvasElement;
            }
            return this.image || this.imageElement || this.canvasElement || null;
        }

        getFloatingAnchor() {
            const target = this.image || this.canvasElement || this.imageElement;
            if (!target || typeof target.getBoundingClientRect !== 'function') return null;
            const rect = target.getBoundingClientRect();
            const left = Number(rect?.left);
            const top = Number(rect?.top);
            const width = Number(rect?.width);
            const height = Number(rect?.height);
            if (![left, top, width, height].every(Number.isFinite) || width <= 0 || height <= 0) {
                return null;
            }
            return {
                left,
                right: left + width,
                top,
                bottom: top + height,
                width,
                height,
                centerX: left + width / 2,
                centerY: top + height / 2
            };
        }

        dispose() {
            this.cancelInFlightLoad();
            this.cancelReviewedRequests(true);
            this.detachSpeechListeners();
            this.detachDragListeners();
            if (typeof this._teardownLockedHoverFade === 'function') {
                this._teardownLockedHoverFade();
            }
            if (this._saveTimer) {
                clearTimeout(this._saveTimer);
                this._saveTimer = null;
            }
            if (this.returnIdleTimer) {
                clearTimeout(this.returnIdleTimer);
                this.returnIdleTimer = null;
            }
            if (this.clickTimer) {
                clearTimeout(this.clickTimer);
                this.clickTimer = null;
            }
            this._interactiveBoostUntil = 0;
            if (this._interactiveBoostRestoreTimer) {
                clearTimeout(this._interactiveBoostRestoreTimer);
                this._interactiveBoostRestoreTimer = null;
            }
            this.cleanupUI();
            this.clearLayeredTimers();
            this.detachLayeredHotkeys();
            this.detachLayeredPlayEvent();
            this.detachLayeredPointerTracking();
            this.layeredMetadata = null;
            this._trackedPlayback = null;
            this._reviewedIdleMetadata = null;
            this._reviewedIdleResources = null;
            this.layeredImages = new Map();
            this.layeredToggleVisibility = new Map();
            this.layeredLayerById = new Map();
            if (this.image) {
                if (this.image.removeAttribute) this.image.removeAttribute('src');
            }
            this.hide();
        }
    }

    let pngtuberSettingsPopupShowSync = null;
    let pngtuberSettingsPopupSyncWarned = false;

    function applyPNGTuberAvatarUiMixins() {
        if (PNGTuberManager.prototype._pngtuberAvatarUiApplied) return;
        if (typeof AvatarPopupMixin !== 'undefined') {
            AvatarPopupMixin.apply(PNGTuberManager.prototype, 'pngtuber', {
                animationDurationMs: typeof AVATAR_POPUP_ANIMATION_DURATION_MS !== 'undefined'
                    ? AVATAR_POPUP_ANIMATION_DURATION_MS
                    : 200,
                characterMenuItems: [
                    { id: 'general', label: '通用设置', labelKey: 'settings.menu.general', icon: '/static/icons/live2d_settings_icon.png', action: 'navigate', url: '/character_card_manager' },
                    { id: 'emote-maker', label: '表情包制作', labelKey: 'settings.menu.emoteMaker', icon: '/static/icons/emoji_icon.png', action: 'navigate', url: '/emote_maker' },
                    { id: 'pngtuber-manage', label: '模型管理', labelKey: 'settings.menu.modelSettings', icon: '/static/icons/character_icon.png', action: 'navigate', urlBase: '/model_manager' },
                    { id: 'voice-clone', label: '声音克隆', labelKey: 'settings.menu.voiceClone', icon: '/static/icons/voice_clone_icon.png', action: 'navigate', url: '/voice_clone' }
                ],
                onMouseTrackingToggle: function(enabled) {
                    if (typeof this.setMouseTrackingEnabled === 'function') {
                        this.setMouseTrackingEnabled(enabled);
                    } else {
                        window.mouseTrackingEnabled = enabled;
                    }
                },
                getMouseTrackingState: function() {
                    return typeof this.isMouseTrackingEnabled === 'function'
                        ? this.isMouseTrackingEnabled()
                        : window.mouseTrackingEnabled !== false;
                },
                // Same show-time refresh as Live2D / VRM / MMD, so a switch
                // changed elsewhere (another window, or "Don't remind me" in a
                // dialog) is not shown stale. Created on first show because
                // avatar-ui-popup-config.js can load after this file.
                overrides: {
                    _onPopupShow: function(popup, buttonId) {
                        if (!pngtuberSettingsPopupShowSync
                            && typeof createSettingsPopupShowSync === 'function') {
                            pngtuberSettingsPopupShowSync = createSettingsPopupShowSync('pngtuber');
                        }
                        if (pngtuberSettingsPopupShowSync) {
                            pngtuberSettingsPopupShowSync.call(this, popup, buttonId);
                        } else if (buttonId === 'settings' && !pngtuberSettingsPopupSyncWarned) {
                            pngtuberSettingsPopupSyncWarned = true;
                            console.warn('[PNGTuber] avatar-ui-popup-config.js is not loaded; settings switches will not refresh when the popup opens.');
                        }
                    }
                }
            });
        }
        if (typeof AvatarButtonMixin !== 'undefined') {
            AvatarButtonMixin.apply(PNGTuberManager.prototype, 'pngtuber', {
                containerElementId: 'pngtuber-floating-buttons',
                returnContainerId: 'pngtuber-return-button-container',
                returnBtnId: 'pngtuber-btn-return',
                lockIconId: 'pngtuber-lock-icon',
                popupPrefix: 'pngtuber',
                buttonClassPrefix: 'pngtuber-floating-btn',
                triggerBtnClass: 'pngtuber-trigger-btn',
                triggerIconClass: 'pngtuber-trigger-icon',
                returnBtnClass: 'pngtuber-return-btn',
                returnBreathingStyleId: 'pngtuber-return-button-breathing-styles'
            });
        }
        PNGTuberManager.prototype._pngtuberAvatarUiApplied = true;
    }

    function isYuiGuideFloatingToolbarSuppressed() {
        return !!(
            window.isNekoYuiGuideFloatingToolbarSuppressed
            && window.isNekoYuiGuideFloatingToolbarSuppressed()
        );
    }

    function installPNGTuberFloatingButtons() {
        applyPNGTuberAvatarUiMixins();
        if (typeof PNGTuberManager.prototype.setupFloatingButtonsBase !== 'function') return;

        PNGTuberManager.prototype.setupFloatingButtons = function() {
            if (isModelManagerPage()) return;
            const cfgType = (window.lanlan_config && window.lanlan_config.model_type || '').toLowerCase();
            if (cfgType && cfgType !== 'pngtuber') return;

            const buttonsContainer = this.setupFloatingButtonsBase();
            const prefix = this._avatarPrefix || 'pngtuber';
            this._floatingButtons = this._floatingButtons || {};
            this._buttonConfigs = this.getDefaultButtonConfigs();
            if (this._pngtuberHideButtonsTimer) {
                clearTimeout(this._pngtuberHideButtonsTimer);
                this._pngtuberHideButtonsTimer = null;
            }
            if (this._pngtuberPointerEvaluateFrame) {
                this._cancelPacedFrame(this._pngtuberPointerEvaluateFrame);
                this._pngtuberPointerEvaluateFrame = null;
            }
            this._pngtuberFloatingControlsVisible = true;
            this._pngtuberControlsHover = false;
            const baseButtonSize = 48;
            const baseGap = 12;
            const baseButtonWidth = 82;

            this.updateFloatingButtonsPosition = () => {
                this.syncResponsiveButtonVisibility(buttonsContainer);
                if (isYuiGuideFloatingToolbarSuppressed()) {
                    buttonsContainer.style.display = 'none';
                    buttonsContainer.style.visibility = 'hidden';
                    buttonsContainer.style.opacity = '0';
                    this.updateLockIconPosition();
                    return;
                }
                if (this._isInReturnState) {
                    buttonsContainer.style.display = 'none';
                    return;
                }
                if (this.isLocked && buttonsContainer.dataset.inTutorial !== 'true') {
                    buttonsContainer.style.display = 'none';
                    this.updateLockIconPosition();
                    return;
                }
                if (this._pngtuberFloatingControlsVisible === false && buttonsContainer.dataset.inTutorial !== 'true') {
                    buttonsContainer.style.display = 'none';
                    this.updateLockIconPosition();
                    return;
                }
                const isMobile = window.isMobileWidth && window.isMobileWidth();
                if (isMobile) {
                    buttonsContainer.style.flexDirection = 'column';
                    buttonsContainer.style.transformOrigin = 'right bottom';
                    buttonsContainer.style.transform = 'scale(1)';
                    buttonsContainer.style.bottom = '116px';
                    buttonsContainer.style.right = '16px';
                    buttonsContainer.style.left = '';
                    buttonsContainer.style.top = '';
                    buttonsContainer.style.display = 'flex';
                    buttonsContainer.style.visibility = 'visible';
                    buttonsContainer.style.opacity = '1';
                    return;
                }

                // 固定锚点：剥离呼吸/说话弹跳的动画位移，工具栏不随模型自主上下运动漂移
                const rect = typeof this.getStableAnchorRect === 'function'
                    ? this.getStableAnchorRect()
                    : (this.image ? this.image.getBoundingClientRect() : null);
                if (!rect || rect.width <= 0 || rect.height <= 0) {
                    buttonsContainer.style.display = 'none';
                    return;
                }
                const visibleButtons = Array.from(buttonsContainer.children).filter((child) => {
                    const style = window.getComputedStyle(child);
                    return style.display !== 'none' && style.visibility !== 'hidden';
                });
                const baseToolbarHeight = Math.max(
                    baseButtonSize,
                    visibleButtons.length * baseButtonSize + Math.max(0, visibleButtons.length - 1) * baseGap
                );
                const targetToolbarHeight = rect.height / 2;
                // 圆钮固定大小、站在她外侧（四种形象共用 AvatarPopupUI 里的站位函数）
                const toolbarUi = window.AvatarPopupUI;
                const scale = toolbarUi && typeof toolbarUi.getToolbarScale === 'function'
                    ? toolbarUi.getToolbarScale(rect.height, baseToolbarHeight)
                    : Math.max(0.5, Math.min(1, targetToolbarHeight / baseToolbarHeight));
                const actualToolbarHeight = baseToolbarHeight * scale;
                const actualToolbarWidth = baseButtonWidth * scale;
                const targetX = toolbarUi && typeof toolbarUi.resolveToolbarLeft === 'function'
                    ? toolbarUi.resolveToolbarLeft(buttonsContainer, rect, window.innerWidth, scale)
                    : rect.right * 0.8 + rect.left * 0.2;
                const maxX = Math.max(12, window.innerWidth - actualToolbarWidth - 12);
                const left = Math.max(12, Math.min(targetX, maxX));
                // 下边界要给挂在栏下面的锁留位置
                const lockReserve = toolbarUi && typeof toolbarUi.getToolbarLockReserve === 'function'
                    ? toolbarUi.getToolbarLockReserve(scale)
                    : 0;
                const maxTop = Math.max(12, window.innerHeight - actualToolbarHeight - 12 - lockReserve);
                // 居中时按「圆钮加锁」整列的高度算，整列的中线对在她的中线上
                let top = rect.top + (rect.height - actualToolbarHeight - lockReserve) / 2;
                top = Math.max(12, Math.min(maxTop, top));
                buttonsContainer.style.flexDirection = 'column';
                buttonsContainer.style.transformOrigin = 'left top';
                buttonsContainer.style.transform = `scale(${scale})`;
                buttonsContainer.style.left = `${left}px`;
                buttonsContainer.style.top = `${top}px`;
                buttonsContainer.style.right = '';
                buttonsContainer.style.bottom = '';
                buttonsContainer.style.display = 'flex';
                buttonsContainer.style.visibility = 'visible';
                buttonsContainer.style.opacity = '1';
            };
            const applyResponsiveFloatingLayout = this.updateFloatingButtonsPosition;
            const pointInRect = (x, y, rect, expand = 0) => {
                if (!rect || !Number.isFinite(x) || !Number.isFinite(y)) return false;
                return x >= rect.left - expand && x <= rect.right + expand
                    && y >= rect.top - expand && y <= rect.bottom + expand;
            };
            const getImageRect = () => {
                const image = this.image || (this.ensureContainer() && this.image);
                if (!image) return null;
                const rect = image.getBoundingClientRect();
                if (!rect || rect.width <= 0 || rect.height <= 0) return null;
                return rect;
            };
            const hasOpenPngtuberOverlay = () => {
                const popupUi = window.AvatarPopupUI || null;
                if (popupUi && typeof popupUi.hasVisibleOverlay === 'function' && popupUi.hasVisibleOverlay('pngtuber')) {
                    return true;
                }
                return Array.from(document.querySelectorAll('[id^="pngtuber-popup-"], [data-neko-sidepanel]')).some((el) => {
                    const style = window.getComputedStyle ? window.getComputedStyle(el) : el.style;
                    return style && style.display !== 'none' && style.visibility !== 'hidden' && Number(style.opacity || 1) > 0;
                });
            };
            const shouldKeepFloatingControlsVisible = () => {
                if (this._pngtuberControlsHover || hasOpenPngtuberOverlay()) return true;
                const x = this._lastPngtuberPointerX;
                const y = this._lastPngtuberPointerY;
                if (!Number.isFinite(x) || !Number.isFinite(y)) return false;
                const imageRect = getImageRect();
                if (pointInRect(x, y, imageRect, 24)) return true;
                const lockIcon = this._lockIconElement || document.getElementById('pngtuber-lock-icon');
                if (lockIcon && lockIcon.style.display !== 'none' && pointInRect(x, y, lockIcon.getBoundingClientRect(), 8)) return true;
                if (buttonsContainer && buttonsContainer.style.display !== 'none' && pointInRect(x, y, buttonsContainer.getBoundingClientRect(), 8)) return true;
                return false;
            };
            const clearHideTimer = () => {
                if (this._pngtuberHideButtonsTimer) {
                    clearTimeout(this._pngtuberHideButtonsTimer);
                    this._pngtuberHideButtonsTimer = null;
                }
            };
            const hideFloatingControls = () => {
                this._pngtuberFloatingControlsVisible = false;
                buttonsContainer.style.display = 'none';
                const lockIcon = this._lockIconElement || document.getElementById('pngtuber-lock-icon');
                if (lockIcon) {
                    lockIcon.style.display = 'none';
                    lockIcon.style.visibility = 'hidden';
                    lockIcon.style.opacity = '0';
                }
            };
            const showFloatingControls = () => {
                this._pngtuberFloatingControlsVisible = true;
                clearHideTimer();
                applyResponsiveFloatingLayout();
                this.updateLockIconPosition();
            };
            const startHideTimer = (delay = 1000) => {
                if (window.isInTutorial === true) return;
                if (this._pngtuberHideButtonsTimer) return;
                this._pngtuberHideButtonsTimer = setTimeout(() => {
                    this._pngtuberHideButtonsTimer = null;
                    if (window.isInTutorial === true || shouldKeepFloatingControlsVisible()) {
                        startHideTimer(delay);
                        return;
                    }
                    hideFloatingControls();
                }, delay);
            };
            const markControlsHover = () => {
                this._pngtuberControlsHover = true;
                showFloatingControls();
            };
            const unmarkControlsHover = (event) => {
                // 在相邻按钮边缘移动时,mouseleave 可能因目标切换而触发;
                // 若 relatedTarget 仍在控件区域内,说明指针没有真正离开,不取消悬停标记
                const related = event && event.relatedTarget;
                if (related && related !== document && related !== document.documentElement
                    && (buttonsContainer.contains(related)
                        || (this._lockIconElement && this._lockIconElement.contains && this._lockIconElement.contains(related)))) {
                    return;
                }
                this._pngtuberControlsHover = false;
                startHideTimer();
            };
            const evaluatePointerForFloatingControls = () => {
                if (shouldKeepFloatingControlsVisible()) {
                    showFloatingControls();
                } else {
                    startHideTimer();
                }
            };
            const schedulePointerEvaluation = () => {
                if (this._pngtuberPointerEvaluateFrame) return;
                const pacing = window.nekoFramePacing;
                if (pacing && typeof pacing.requestPacedFrame === 'function') {
                    this._pngtuberPointerEvaluateFrame = pacing.requestPacedFrame(() => {
                        this._pngtuberPointerEvaluateFrame = null;
                        evaluatePointerForFloatingControls();
                    });
                    return;
                }
                this._pngtuberPointerEvaluateFrame = requestAnimationFrame(() => {
                    this._pngtuberPointerEvaluateFrame = null;
                    evaluatePointerForFloatingControls();
                });
            };
            const bindLockHoverHandlers = () => {
                const lockIcon = this._lockIconElement || document.getElementById('pngtuber-lock-icon');
                if (!lockIcon || lockIcon._pngtuberFloatingAutoHideBound) return;
                lockIcon._pngtuberFloatingAutoHideBound = true;
                lockIcon.addEventListener('mouseenter', markControlsHover);
                lockIcon.addEventListener('mouseleave', unmarkControlsHover);
            };
            const handlePointerMove = (event) => {
                this._lastPngtuberPointerX = event.clientX;
                this._lastPngtuberPointerY = event.clientY;
                schedulePointerEvaluation();
            };
            const handleImagePointerEnter = () => showFloatingControls();
            const handleImagePointerLeave = () => startHideTimer();
            const clearPointerAndHideSoon = () => {
                this._lastPngtuberPointerX = null;
                this._lastPngtuberPointerY = null;
                this._pngtuberControlsHover = false;
                startHideTimer(250);
            };
            const handleWindowFocus = () => {
                if (shouldKeepFloatingControlsVisible()) {
                    showFloatingControls();
                }
            };
            const handleWindowBlur = () => clearPointerAndHideSoon();
            // document 上 capture=true 的 mouseenter/mouseleave 会收到页面内所有元素的
            // 进出事件;只有 target 为 document/documentElement 且 relatedTarget 为空
            // 才是真正进出浏览器窗口,否则(如相邻按钮之间跨越边缘)忽略,避免按钮
            // 在边缘移动时被反复判定隐藏/显示
            const isWindowBoundaryMouseEvent = (event) => {
                if (!event) return false;
                const target = event.target;
                const isDocTarget = !target || target === document || target === document.documentElement;
                return isDocTarget && !event.relatedTarget;
            };
            const handleDocumentMouseEnter = (event) => {
                if (event && Number.isFinite(event.clientX) && Number.isFinite(event.clientY)) {
                    if (isWindowBoundaryMouseEvent(event)) {
                        handlePointerMove(event);
                    } else {
                        // 元素级 enter 仅刷新指针坐标,不做显示/隐藏判定
                        this._lastPngtuberPointerX = event.clientX;
                        this._lastPngtuberPointerY = event.clientY;
                    }
                    return;
                }
                if (isWindowBoundaryMouseEvent(event) && shouldKeepFloatingControlsVisible()) {
                    showFloatingControls();
                }
            };
            const handleDocumentMouseLeave = (event) => {
                if (!isWindowBoundaryMouseEvent(event)) return;
                clearPointerAndHideSoon();
            };

            const buttonConfigs = this._buttonConfigs;
            buttonConfigs.forEach((config) => {
                if (window.isMobileWidth && window.isMobileWidth() && (config.id === 'agent' || config.id === 'goodbye')) return;
                const { btnWrapper, btn } = this.createButtonElement(config, buttonsContainer);

                btn.addEventListener('click', (e) => {
                    e.stopPropagation();
                    e.preventDefault();
                    if (config.id === 'mic') {
                        const isMicStarting = window.isMicStarting || false;
                        if (isMicStarting) {
                            if (btn.dataset.active !== 'true') {
                                this.setButtonActive(config.id, true);
                            }
                            return;
                        }
                    }
                    if (config.id === 'screen') {
                        const isRecording = window.isRecording || false;
                        const wantToActivate = btn.dataset.active !== 'true';
                        if (wantToActivate && !isRecording) {
                            if (typeof window.showStatusToast === 'function') {
                                window.showStatusToast(window.t ? window.t('app.screenShareRequiresVoice') : '屏幕分享仅用于音视频通话', 3000);
                            }
                            return;
                        }
                    }
                    if (config.popupToggle) return;
                    const targetActive = btn.dataset.active !== 'true';
                    if (config.id === 'mic' || config.id === 'screen') {
                        window.dispatchEvent(new CustomEvent(`live2d-${config.id}-toggle`, { detail: { active: targetActive } }));
                        this.setButtonActive(config.id, targetActive);
                    } else if (config.id === 'goodbye') {
                        this._isInReturnState = true;
                        window.dispatchEvent(new CustomEvent('live2d-goodbye-click'));
                    } else if (config.id === 'social') {
                        window.dispatchEvent(new CustomEvent('live2d-social-click'));
                    }
                });

                btnWrapper.appendChild(btn);
                if (config.id === 'mic' && config.hasPopup && config.separatePopupTrigger && !(window.isMobileWidth && window.isMobileWidth())) {
                    this.createVoiceSessionQuickControls(btnWrapper);
                }

                let triggerBtn = null;
                let triggerImg = null;
                if (config.hasPopup && config.separatePopupTrigger) {
                    if (window.isMobileWidth && window.isMobileWidth() && config.id === 'mic') {
                        buttonsContainer.appendChild(btnWrapper);
                        this._floatingButtons[config.id] = { button: btn, triggerButton: null, triggerImg: null };
                        return;
                    }
                    const popup = this.createPopup(config.id);
                    triggerBtn = document.createElement('button');
                    triggerBtn.type = 'button';
                    triggerBtn.className = 'pngtuber-trigger-btn';
                    triggerBtn.setAttribute('aria-label', 'Open popup');
                    // 展开小钮的图标：登记表的 chev-right（尺寸由 neko-avatar-menu.css 定成 14px）
                    triggerImg = document.createElement('span');
                    if (window.NekoIcons) triggerImg.appendChild(window.NekoIcons.create('chev-right'));
                    triggerImg.className = `pngtuber-trigger-icon-${config.id}`;
                    Object.assign(triggerImg.style, {
                        pointerEvents: 'none',
                        transition: 'transform 0.3s cubic-bezier(0.1, 0.9, 0.2, 1)'
                    });
                    Object.assign(triggerBtn.style, {
                        width: '24px', height: '24px', borderRadius: '50%',
                        background: 'var(--neko-btn-bg, rgba(255,255,255,0.65))',
                        backdropFilter: 'saturate(180%) blur(20px)',
                        border: 'var(--neko-btn-border, 1px solid rgba(255,255,255,0.18))',
                        display: 'flex', alignItems: 'center', justifyContent: 'center', cursor: 'pointer',
                        userSelect: 'none', boxShadow: 'var(--neko-btn-shadow, 0 2px 4px rgba(0,0,0,0.04), 0 4px 8px rgba(0,0,0,0.08))',
                        transition: 'all 0.1s ease', marginLeft: '-10px'
                    });
                    triggerBtn.appendChild(triggerImg);
                    triggerBtn.addEventListener('click', async (e) => {
                        e.stopPropagation();
                        const isVisible = popup.style.display === 'flex' && popup.style.opacity === '1';
                        this.showPopup(config.id, popup);
                        if (isVisible) return;
                        await new Promise((resolve) => this._schedulePacedFrame(() => this._schedulePacedFrame(resolve)));
                        if (config.id === 'mic' && typeof window.renderFloatingMicList === 'function') {
                            await window.renderFloatingMicList(popup);
                        } else if (config.id === 'screen') {
                            await this.renderScreenSourceList(popup);
                        }
                    });
                    const triggerWrapper = document.createElement('div');
                    triggerWrapper.style.position = 'relative';
                    triggerWrapper.appendChild(triggerBtn);
                    triggerWrapper.appendChild(popup);
                    btnWrapper.appendChild(triggerWrapper);
                } else if (config.popupToggle) {
                    const popup = this.createPopup(config.id);
                    btnWrapper.appendChild(popup);
                    btn.addEventListener('click', (e) => {
                        e.stopPropagation();
                        if (config.exclusive) this.closePopupById(config.exclusive);
                        this.showPopup(config.id, popup);
                    });
                }

                buttonsContainer.appendChild(btnWrapper);
                this._floatingButtons[config.id] = { button: btn, triggerButton: triggerBtn, triggerImg };
            });
            applyResponsiveFloatingLayout();

            const returnHandler = () => {
                this._isInReturnState = false;
                if (this._returnButtonContainer) this._returnButtonContainer.style.display = 'none';
                applyResponsiveFloatingLayout();
            };
            this._uiWindowHandlers.push({ event: 'pngtuber-return-click', handler: returnHandler, target: window });
            this._uiWindowHandlers.push({ event: 'live2d-return-click', handler: returnHandler, target: window });
            window.addEventListener('pngtuber-return-click', returnHandler);
            window.addEventListener('live2d-return-click', returnHandler);
            this.createReturnButton();
            // 锁定悬停淡化的触发端(幂等安装,监听器挂在 manager 实例上不随工具栏重建)
            if (typeof this.setupLockedHoverFade === 'function') {
                this.setupLockedHoverFade();
            }

            const scheduleLayout = () => this._schedulePacedFrame(() => {
                this.applyTransform();
                applyResponsiveFloatingLayout();
                this.updateLockIconPosition();
            });
            const refreshLockForOverlayVisibility = (event) => {
                const eventPrefix = event && event.detail ? event.detail.prefix : '';
                if (eventPrefix && eventPrefix !== prefix) return;
                this.updateLockIconPosition();
            };
            this._uiWindowHandlers.push({ event: 'resize', handler: scheduleLayout, target: window });
            this._uiWindowHandlers.push({ event: 'orientationchange', handler: scheduleLayout, target: window });
            this._uiWindowHandlers.push({ event: 'neko:yui-guide-floating-toolbar-suppression-change', handler: scheduleLayout, target: window });
            this._uiWindowHandlers.push({ event: 'neko-avatar-overlay-visibility-changed', handler: refreshLockForOverlayVisibility, target: window });
            window.addEventListener('resize', scheduleLayout);
            window.addEventListener('orientationchange', scheduleLayout);
            window.addEventListener('neko:yui-guide-floating-toolbar-suppression-change', scheduleLayout);
            window.addEventListener('neko-avatar-overlay-visibility-changed', refreshLockForOverlayVisibility);
            if (this.image) {
                this.image.addEventListener('load', scheduleLayout);
                this.image.addEventListener('pointerenter', handleImagePointerEnter);
                this.image.addEventListener('pointerleave', handleImagePointerLeave);
                this.image.addEventListener('mouseover', handleImagePointerEnter);
                this._uiWindowHandlers.push({ event: 'load', handler: scheduleLayout, target: this.image });
                this._uiWindowHandlers.push({ event: 'pointerenter', handler: handleImagePointerEnter, target: this.image });
                this._uiWindowHandlers.push({ event: 'pointerleave', handler: handleImagePointerLeave, target: this.image });
                this._uiWindowHandlers.push({ event: 'mouseover', handler: handleImagePointerEnter, target: this.image });
            }
            buttonsContainer.addEventListener('mouseenter', markControlsHover);
            buttonsContainer.addEventListener('mouseleave', unmarkControlsHover);
            window.addEventListener('pointermove', handlePointerMove, { passive: true });
            window.addEventListener('focus', handleWindowFocus);
            window.addEventListener('blur', handleWindowBlur);
            document.addEventListener('mouseenter', handleDocumentMouseEnter, true);
            document.addEventListener('mouseleave', handleDocumentMouseLeave, true);
            this._uiWindowHandlers.push({ event: 'pointermove', handler: handlePointerMove, target: window, options: { passive: true } });
            this._uiWindowHandlers.push({ event: 'focus', handler: handleWindowFocus, target: window });
            this._uiWindowHandlers.push({ event: 'blur', handler: handleWindowBlur, target: window });
            this._uiWindowHandlers.push({ event: 'mouseenter', handler: handleDocumentMouseEnter, target: document, options: true });
            this._uiWindowHandlers.push({ event: 'mouseleave', handler: handleDocumentMouseLeave, target: document, options: true });
            bindLockHoverHandlers();
            setTimeout(bindLockHoverHandlers, 0);

            setTimeout(applyResponsiveFloatingLayout, 0);
            setTimeout(applyResponsiveFloatingLayout, 120);
            this._syncButtonStatesWithGlobalState();

            if (this._outsideClickHandler) document.removeEventListener('click', this._outsideClickHandler);
            this._outsideClickHandler = (e) => {
                const path = e.composedPath ? e.composedPath() : (e.path || []);
                if (path.includes(buttonsContainer)) return;
                if (path.some(n => n && n.id && n.id.startsWith('pngtuber-popup-'))) return;
                if (path.some(n => n && typeof n.hasAttribute === 'function' && n.hasAttribute('data-neko-sidepanel'))) return;
                this.closeAllPopups();
            };
            document.addEventListener('click', this._outsideClickHandler);
            this._uiWindowHandlers.push({ event: 'click', handler: this._outsideClickHandler, target: document });

            if (window.AvatarRuntimeHost && typeof window.AvatarRuntimeHost.notifyFloatingButtonsReady === 'function') {
                window.AvatarRuntimeHost.notifyFloatingButtonsReady('pngtuber', this, { expectLegacyEvent: true });
            } else {
                window.dispatchEvent(new CustomEvent('neko:avatar-floating-buttons-ready', {
                    detail: { kind: 'pngtuber', manager: this }
                }));
            }
            window.dispatchEvent(new CustomEvent('live2d-floating-buttons-ready'));
            window.dispatchEvent(new CustomEvent('pngtuber-floating-buttons-ready'));
        };
    }

    installPNGTuberFloatingButtons();

    async function hideOtherAvatarRuntimesForPNGTuber(options = {}) {
        const loadToken = Number(options.loadToken) || 0;
        const startedDuringCatgirlSwitch = options.startedDuringCatgirlSwitch !== undefined
            ? Boolean(options.startedDuringCatgirlSwitch)
            : Boolean(window.appState?.isSwitchingCatgirl);
        const capturedSwitchAttemptId = options.capturedSwitchAttemptId !== undefined
            ? options.capturedSwitchAttemptId
            : (startedDuringCatgirlSwitch ? window.appState?._currentSwitchAttemptId : null);
        // 过期判定：本次加载已被更新的序列号/取消作废、原角色切换尝试已超时或被新切换取代，
        // 或模型管理页已切走类型。removeModel / unmountOthers 的 await 之后必须复查，
        // 防止过期调用误隐藏/退役后继形象。
        const isStaleCall = () => {
            if (typeof options.isCurrent === 'function' && !options.isCurrent()) return true;
            if (startedDuringCatgirlSwitch) {
                if (!window.appState?.isSwitchingCatgirl) return true;
                if (capturedSwitchAttemptId !== null && capturedSwitchAttemptId !== undefined
                    && window.appState?._currentSwitchAttemptId !== capturedSwitchAttemptId) {
                    return true;
                }
            } else if (window.appState?.isSwitchingCatgirl) {
                return true;
            }
            if (loadToken && loadToken !== pngtuberLoadSequence) return true;
            return !!(document.body?.classList.contains('model-manager-page')
                && window._modelManagerCurrentAvatarType
                && window._modelManagerCurrentAvatarType !== 'pngtuber');
        };
        if (isStaleCall()) {
            return;
        }

        if (window.AvatarRuntimeHost && typeof window.AvatarRuntimeHost.unmountOthers === 'function') {
            const unmountReason = (options.pendingCommit === true || startedDuringCatgirlSwitch || window.appState?.isSwitchingCatgirl)
                ? 'switch-pending-commit'
                : 'switch';
            await window.AvatarRuntimeHost.unmountOthers('pngtuber', unmountReason, {
                isStale: isStaleCall,
                forceAllOthers: options.forceAllOthers !== false,
                onBeforeAdapterUnmount: options.onBeforeAdapterUnmount,
                onAfterAdapterUnmount: options.onAfterAdapterUnmount
            });
            return;
        }

        if (window.live2dManager) {
            try {
                window.live2dManager._activeLoadToken = (window.live2dManager._activeLoadToken || 0) + 1;
                window.live2dManager._isLoadingModel = false;
                if (typeof window.live2dManager.removeModel === 'function') {
                    await window.live2dManager.removeModel({ skipCloseWindows: true });
                } else {
                    window.live2dManager.currentModel = null;
                }
            } catch (error) {
                console.warn('[PNGTuber] 清理 Live2D runtime 失败:', error);
            }
        }

        // await 归来复查（下方全部是同步 DOM 写入，复查一次即可覆盖）
        if (isStaleCall()) {
            return;
        }

        const live2dContainer = document.getElementById('live2d-container');
        if (live2dContainer) {
            live2dContainer.style.display = 'none';
            live2dContainer.classList.add('hidden');
        }
        const vrmContainer = document.getElementById('vrm-container');
        if (vrmContainer) {
            vrmContainer.style.display = 'none';
            vrmContainer.classList.add('hidden');
        }
        const mmdContainer = document.getElementById('mmd-container');
        if (mmdContainer) {
            mmdContainer.style.display = 'none';
            mmdContainer.classList.add('hidden');
        }
        document.querySelectorAll('#live2d-floating-buttons, #live2d-lock-icon, #live2d-return-button-container, #vrm-floating-buttons, #vrm-lock-icon, #vrm-return-button-container, #mmd-floating-buttons, #mmd-lock-icon, #mmd-return-button-container')
            .forEach((el) => {
                if (window._removeNekoFloatingButtonsElement) {
                    window._removeNekoFloatingButtonsElement(el);
                } else {
                    el.remove();
                }
            });
    }

    async function loadPNGTuberAvatar(config, options = {}) {
        const loadToken = ++pngtuberLoadSequence;
        const resultTarget = options && typeof options.resultTarget === 'object' ? options.resultTarget : null;
        if (resultTarget) {
            resultTarget.loadToken = loadToken;
        }
        // 双向切换优先（switch-wins）与旧 VRM 生命周期归属契约：
        // 1) 若启动于角色切换进行中（isSwitchingCatgirl === true），一旦切换结束或尝试号变更即静默放弃，
        //    旧 VRM 归属 app-character.js（提交/前滚时 retireAfterNonVrmCommit，失败时 _restoreDeferredVrmUi）。
        // 2) 若非切换加载途中开启/完成了角色切换、切换了角色名、或宿主 switchToken 被后继形象推进，
        //    本次加载立即失权停止（不降级为破坏性 switch 卸载、不 show、不 commit），旧 VRM 归属后继胜出者
        //    （新 PNGTuber 经 window._nekoPendingHotSwitchVrm 接力、角色切换提交、或非 VRM 提交触发宿主 retirePendingCommit）。
        const startedDuringCatgirlSwitch = Boolean(window.appState?.isSwitchingCatgirl);
        const capturedSwitchAttemptId = startedDuringCatgirlSwitch
            ? window.appState?._currentSwitchAttemptId
            : null;
        const capturedSwitchAttemptCounter = window.appState?._switchAttemptCounter || 0;
        const capturedCharacterName = window.lanlan_config?.lanlan_name || '';
        const host = window.AvatarRuntimeHost || null;
        const expectedHostToken = (host && typeof host.getSwitchToken === 'function') ? host.getSwitchToken() : null;
        const initialVrmManagerAtStart = window.vrmManager || null;
        let initialVrmLoadTokenAtStart = initialVrmManagerAtStart ? (initialVrmManagerAtStart._activeLoadToken ?? 0) : 0;
        let preservedVrmManagerRef = null;
        let preservedVrmModelRef = null;
        let expectedVrmToken = null;
        const hasCompetingVrmLoadStarted = () => {
            if (startedDuringCatgirlSwitch) return false;
            const curVrm = window.vrmManager || null;
            if (!curVrm || curVrm._isDisposed) return false;
            if (preservedVrmManagerRef) {
                if (curVrm !== preservedVrmManagerRef) {
                    return Boolean(curVrm._isLoadingModel || curVrm.currentModel?.vrm);
                }
                if ((curVrm._activeLoadToken ?? null) !== expectedVrmToken) {
                    return Boolean(
                        curVrm._isLoadingModel
                        || (curVrm.currentModel?.vrm && curVrm.currentModel !== preservedVrmModelRef)
                    );
                }
                return false;
            }
            if (curVrm !== initialVrmManagerAtStart) {
                return Boolean(curVrm._isLoadingModel || curVrm.currentModel?.vrm);
            }
            return Boolean(
                (curVrm._activeLoadToken ?? 0) !== initialVrmLoadTokenAtStart
                && (curVrm._isLoadingModel || curVrm.currentModel?.vrm)
            );
        };
        const isSwitchScopeStillActive = () => {
            if (!startedDuringCatgirlSwitch) {
                if (window.appState?.isSwitchingCatgirl) return false;
                if ((window.appState?._switchAttemptCounter || 0) !== capturedSwitchAttemptCounter) return false;
                if (capturedCharacterName && (window.lanlan_config?.lanlan_name || '') !== capturedCharacterName) return false;
                return true;
            }
            if (!window.appState?.isSwitchingCatgirl) return false;
            if (capturedSwitchAttemptId !== null && capturedSwitchAttemptId !== undefined) {
                return window.appState?._currentSwitchAttemptId === capturedSwitchAttemptId;
            }
            return true;
        };
        const isHostTokenStillCurrent = () => {
            if (options.skipHostUnmount === true) return true;
            if (expectedHostToken === null || !host || typeof host.getSwitchToken !== 'function') return true;
            return host.getSwitchToken() === expectedHostToken;
        };
        const isCurrentLoad = () => loadToken === pngtuberLoadSequence
            && isSwitchScopeStillActive()
            && isHostTokenStillCurrent()
            && !hasCompetingVrmLoadStarted()
            && (typeof options.isCurrent !== 'function' || options.isCurrent());
        if (!isCurrentLoad()) {
            if (resultTarget) {
                resultTarget.stale = true;
                resultTarget.mounted = false;
            }
            return window.pngtuberManager || null;
        }
        const isModelManagerPage = Boolean(document.body?.classList?.contains('model-manager-page'));
        const preserveHostPendingVrm = options.preserveHostPendingVrm === true;
        const shouldPreserveVrmDuringLoad = !startedDuringCatgirlSwitch
            && !window.appState?.isSwitchingCatgirl
            && !isModelManagerPage
            && (options.skipHostUnmount !== true || preserveHostPendingVrm);
        const hostActiveKind = (host && typeof host.getActiveKind === 'function') ? host.getActiveKind() : null;
        const hostLatestRequestedKind = (host && typeof host.getLatestRequestedKind === 'function') ? host.getLatestRequestedKind() : null;
        const cfgModelType = String(window.lanlan_config?.model_type || '').trim().toLowerCase();
        const cfgLive3dSub = String(window.lanlan_config?.live3d_sub_type || '').trim().toLowerCase();
        const isConfigExplicitlyOtherNonVrm = Boolean(
            cfgModelType === 'live2d'
            || (cfgModelType === 'live3d' && cfgLive3dSub === 'mmd')
            || cfgModelType === 'mmd'
        );
        const getElById = (id) => (typeof document !== 'undefined' && document && typeof document.getElementById === 'function'
            ? document.getElementById(id)
            : null);
        const vrmCanvasEl = getElById('vrm-canvas');
        const isVrmCanvasHidden = Boolean(vrmCanvasEl && vrmCanvasEl.style?.visibility === 'hidden');
        const vrmContainerEl = getElById('vrm-container');
        const isVrmContainerVisible = Boolean(
            vrmContainerEl
            && vrmContainerEl.style?.display !== 'none'
            && !vrmContainerEl.classList?.contains('hidden')
        );
        const liveVrmManager = (shouldPreserveVrmDuringLoad
            && !isVrmCanvasHidden
            && window.vrmManager
            && !window.vrmManager._isDisposed
            && window.vrmManager.currentModel?.vrm)
            ? window.vrmManager
            : null;
        // 先按宿主令牌、VRM 加载令牌与模型身份校验未提交的回滚接力记录，
        // 区分“上一轮未提交 PNGTuber 已调用 show() 导致 getActiveKind() 临时推断为 pngtuber”与“真实宿主切换”。
        const hostSwitchedToOtherNonPngtuber = Boolean(
            (hostActiveKind && hostActiveKind !== 'vrm' && hostActiveKind !== 'pngtuber')
            || (hostLatestRequestedKind && hostLatestRequestedKind !== 'vrm' && hostLatestRequestedKind !== 'pngtuber')
        );
        const existingPendingRelay = window._nekoPendingHotSwitchVrm || null;
        const hostTokenChangedSinceRelay = Boolean(
            existingPendingRelay
            && existingPendingRelay.expectedHostToken !== null
            && expectedHostToken !== null
            && existingPendingRelay.expectedHostToken !== expectedHostToken
        );
        const validPendingHotSwitchRelay = (liveVrmManager
            && existingPendingRelay
            && existingPendingRelay.manager === liveVrmManager
            && existingPendingRelay.model === liveVrmManager.currentModel
            && (liveVrmManager._activeLoadToken ?? null) === existingPendingRelay.expectedVrmToken
            && !hostTokenChangedSinceRelay
            && !hostSwitchedToOtherNonPngtuber)
            ? existingPendingRelay
            : null;
        if (!validPendingHotSwitchRelay) {
            window._nekoPendingHotSwitchVrm = null;
        }
        const isOtherKindOnHost = Boolean(
            (hostActiveKind && hostActiveKind !== 'vrm')
            || (hostLatestRequestedKind && hostLatestRequestedKind !== 'vrm')
        );
        const candidateVrmManager = (liveVrmManager && (
            validPendingHotSwitchRelay
            || preserveHostPendingVrm
            || !isOtherKindOnHost
        ))
            ? liveVrmManager
            : null;
        const isVrmActiveWithoutContainer = Boolean(
            !vrmContainerEl
            && hostActiveKind === 'vrm'
        );
        const vrmToPreserveDuringLoad = (candidateVrmManager && (
            preserveHostPendingVrm
            || validPendingHotSwitchRelay
            || isVrmContainerVisible
            || isVrmActiveWithoutContainer
            || (window._modelReloadInFlight === true && !isConfigExplicitlyOtherNonVrm)
        ))
            ? candidateVrmManager
            : null;
        const preservedVrmModel = vrmToPreserveDuringLoad ? vrmToPreserveDuringLoad.currentModel : null;
        const canRestorePreservedVrmUi = Boolean(
            vrmToPreserveDuringLoad
            && !vrmToPreserveDuringLoad._goodbyeClicked
            && !vrmToPreserveDuringLoad._isInReturnState
        );
        const inheritedProvisionalPngtuber = Boolean(
            validPendingHotSwitchRelay?.provisionalShown || options.inheritedProvisionalPngtuber
        );
        const preservedVrmConfig = options.prevVrmConfig
            || validPendingHotSwitchRelay?.prevVrmConfig
            || ((cfgModelType === 'live3d' && cfgLive3dSub === 'vrm')
                ? { modelType: 'live3d', live3dSubType: 'vrm', vrmModel: preservedVrmModel?.url || '' }
                : { modelType: 'vrm', live3dSubType: '', vrmModel: preservedVrmModel?.url || '' });
        preservedVrmManagerRef = vrmToPreserveDuringLoad;
        preservedVrmModelRef = preservedVrmModel;
        expectedVrmToken = vrmToPreserveDuringLoad
            ? (vrmToPreserveDuringLoad._activeLoadToken ?? null)
            : null;
        let preservedVrmRetired = false;
        let preservedVrmRestored = false;
        let didShowPngtuber = false;
        const myPendingRelay = vrmToPreserveDuringLoad ? {
            manager: vrmToPreserveDuringLoad,
            model: preservedVrmModel,
            expectedVrmToken,
            expectedHostToken,
            provisionalShown: inheritedProvisionalPngtuber,
            prevVrmConfig: preservedVrmConfig
        } : null;
        if (myPendingRelay) {
            window._nekoPendingHotSwitchVrm = myPendingRelay;
        } else {
            window._nekoPendingHotSwitchVrm = null;
        }
        const isPreservedVrmStillUntouched = () => {
            if (!vrmToPreserveDuringLoad
                || preservedVrmRetired
                || window.vrmManager !== vrmToPreserveDuringLoad
                || vrmToPreserveDuringLoad._isDisposed
                || vrmToPreserveDuringLoad.currentModel !== preservedVrmModel) {
                return false;
            }
            if (expectedHostToken !== null
                && host
                && typeof host.getSwitchToken === 'function'
                && host.getSwitchToken() !== expectedHostToken) {
                return false;
            }
            const currentVrmToken = vrmToPreserveDuringLoad._activeLoadToken ?? null;
            return currentVrmToken === expectedVrmToken;
        };
        const makeVrmUnmountHooks = () => {
            let trackedUntouchedBefore = false;
            let trackedTokenBefore = null;
            let trackedNoCompetingBefore = false;
            let trackedNonPreserveTokenBefore = null;
            let trackedNonPreserveExpectedBump = false;
            return {
                onBeforeAdapterUnmount(kind, reason) {
                    if (kind !== 'vrm') return;
                    if (reason === 'switch-pending-commit') {
                        trackedUntouchedBefore = isPreservedVrmStillUntouched();
                        trackedTokenBefore = vrmToPreserveDuringLoad ? vrmToPreserveDuringLoad._activeLoadToken : null;
                        return;
                    }
                    const curVrm = window.vrmManager || null;
                    trackedNoCompetingBefore = !hasCompetingVrmLoadStarted();
                    trackedNonPreserveTokenBefore = curVrm ? (curVrm._activeLoadToken ?? 0) : null;
                    trackedNonPreserveExpectedBump = Boolean(
                        curVrm
                        && !curVrm._isDisposed
                        && (
                            typeof curVrm.retireAfterNonVrmCommit !== 'function'
                            || curVrm._isLoadingModel
                            || curVrm.currentModel?.vrm
                        )
                    );
                },
                onAfterAdapterUnmount(kind, reason) {
                    if (kind !== 'vrm') return;
                    if (reason === 'switch-pending-commit') {
                        const expectedAfter = (trackedTokenBefore || 0) + 1;
                        if (trackedUntouchedBefore
                            && vrmToPreserveDuringLoad
                            && window.vrmManager === vrmToPreserveDuringLoad
                            && !vrmToPreserveDuringLoad._isDisposed
                            && vrmToPreserveDuringLoad.currentModel === preservedVrmModel
                            && vrmToPreserveDuringLoad._activeLoadToken === expectedAfter) {
                            expectedVrmToken = expectedAfter;
                            if (myPendingRelay) {
                                myPendingRelay.expectedVrmToken = expectedAfter;
                            }
                        }
                        trackedUntouchedBefore = false;
                        trackedTokenBefore = null;
                        return;
                    }
                    const curVrm = window.vrmManager || null;
                    const expectedAfter = (trackedNonPreserveTokenBefore || 0) + 1;
                    if (trackedNoCompetingBefore
                        && trackedNonPreserveExpectedBump
                        && !preservedVrmManagerRef
                        && curVrm
                        && curVrm === initialVrmManagerAtStart
                        && !curVrm._isDisposed
                        && (curVrm._activeLoadToken ?? 0) === expectedAfter
                        && !curVrm.currentModel?.vrm
                        && (!curVrm._loadState || curVrm._loadState === 'idle')) {
                        initialVrmLoadTokenAtStart = expectedAfter;
                    }
                    trackedNoCompetingBefore = false;
                    trackedNonPreserveTokenBefore = null;
                    trackedNonPreserveExpectedBump = false;
                }
            };
        };
        const restorePreservedVrmOnFailure = () => {
            if (preservedVrmRestored || !canRestorePreservedVrmUi || !isCurrentLoad() || !isPreservedVrmStillUntouched()) {
                return false;
            }
            if (vrmToPreserveDuringLoad._goodbyeClicked || vrmToPreserveDuringLoad._isInReturnState) {
                return false;
            }
            if (window.lanlan_config && !isConfigExplicitlyOtherNonVrm) {
                const curCfgType = String(window.lanlan_config.model_type || '').trim().toLowerCase();
                const curCfgSub = String(window.lanlan_config.live3d_sub_type || '').trim().toLowerCase();
                const isCurOtherNonVrm = Boolean(
                    curCfgType === 'live2d'
                    || (curCfgType === 'live3d' && curCfgSub === 'mmd')
                    || curCfgType === 'mmd'
                );
                if (isCurOtherNonVrm) {
                    return false;
                }
            }
            preservedVrmRestored = true;
            if (window._nekoPendingHotSwitchVrm === myPendingRelay) {
                window._nekoPendingHotSwitchVrm = null;
            }
            // 先恢复 VRM 配置与路径，再调用 setupFloatingButtons()，确保真实类型守卫放行重建工具栏与锁图标。
            if (window.lanlan_config) {
                const curCfgType = String(window.lanlan_config.model_type || '').trim().toLowerCase();
                if (curCfgType === 'pngtuber') {
                    window.lanlan_config.model_type = preservedVrmConfig.modelType || 'vrm';
                    window.lanlan_config.live3d_sub_type = preservedVrmConfig.live3dSubType || '';
                }
            }
            const restoredVrmUrl = preservedVrmConfig.vrmModel || preservedVrmModel?.url || '';
            if (!window.vrmModel && restoredVrmUrl) {
                window.vrmModel = restoredVrmUrl;
            }
            if ((didShowPngtuber || inheritedProvisionalPngtuber)
                && window.pngtuberManager
                && typeof window.pngtuberManager.hide === 'function') {
                try { window.pngtuberManager.hide(); } catch (_) { /* ignore */ }
            }
            const vrmContainer = getElById('vrm-container');
            if (vrmContainer) {
                vrmContainer.classList.remove('hidden');
                vrmContainer.style.display = 'block';
            }
            const domEl = vrmToPreserveDuringLoad.renderer?.domElement;
            if (domEl && domEl.style && domEl.style.display === 'none') {
                domEl.style.display = 'block';
            }
            if (typeof vrmToPreserveDuringLoad.resumeRendering === 'function') {
                try { vrmToPreserveDuringLoad.resumeRendering(); } catch (_) { /* ignore */ }
            }
            if (typeof window._restorePausedVrmIdleRotation === 'function') {
                try { window._restorePausedVrmIdleRotation(vrmToPreserveDuringLoad); } catch (_) { /* ignore */ }
            }
            if (!getElById('vrm-floating-buttons')
                && !window.nekoYuiGuideSuppressFloatingToolbar
                && typeof vrmToPreserveDuringLoad.setupFloatingButtons === 'function') {
                try { vrmToPreserveDuringLoad.setupFloatingButtons(); } catch (_) { /* ignore */ }
            }
            if (options.skipMarkActive !== true) {
                host?.markActive?.('vrm', { source: 'pngtuber-load-rollback' });
            }
            return true;
        };
        const unmountConcurrentOthers = async () => {
            const preserveDuringConcurrent = Boolean(vrmToPreserveDuringLoad && isPreservedVrmStillUntouched());
            const vrmUnmountHooks = makeVrmUnmountHooks();
            if (options.skipHostUnmount !== true) {
                await hideOtherAvatarRuntimesForPNGTuber({
                    loadToken,
                    isCurrent: isCurrentLoad,
                    startedDuringCatgirlSwitch,
                    capturedSwitchAttemptId,
                    pendingCommit: preserveDuringConcurrent,
                    forceAllOthers: false,
                    onBeforeAdapterUnmount: vrmUnmountHooks?.onBeforeAdapterUnmount,
                    onAfterAdapterUnmount: vrmUnmountHooks?.onAfterAdapterUnmount
                });
                return;
            }
            const activeHost = window.AvatarRuntimeHost;
            if (activeHost && typeof activeHost.unmountOthers === 'function') {
                const unmountReason = (preserveDuringConcurrent || startedDuringCatgirlSwitch || window.appState?.isSwitchingCatgirl)
                    ? 'switch-pending-commit'
                    : 'switch';
                await activeHost.unmountOthers('pngtuber', unmountReason, {
                    guard: options.hostGuard || null,
                    isStale: () => !isCurrentLoad(),
                    forceAllOthers: false,
                    onBeforeAdapterUnmount: vrmUnmountHooks?.onBeforeAdapterUnmount,
                    onAfterAdapterUnmount: vrmUnmountHooks?.onAfterAdapterUnmount
                });
            }
        };
        window.dispatchEvent(new CustomEvent('pngtuber-model-loading', {
            detail: { loadToken }
        }));
        try {
            if (options.skipHostUnmount !== true) {
                const vrmUnmountHooks = makeVrmUnmountHooks();
                await hideOtherAvatarRuntimesForPNGTuber({
                    loadToken,
                    isCurrent: isCurrentLoad,
                    startedDuringCatgirlSwitch,
                    capturedSwitchAttemptId,
                    pendingCommit: Boolean(vrmToPreserveDuringLoad),
                    onBeforeAdapterUnmount: vrmUnmountHooks?.onBeforeAdapterUnmount,
                    onAfterAdapterUnmount: vrmUnmountHooks?.onAfterAdapterUnmount
                });
                if (!isCurrentLoad()) {
                    if (resultTarget) {
                        resultTarget.stale = true;
                        resultTarget.mounted = false;
                    }
                    return window.pngtuberManager || null;
                }
            }
            if (!window.pngtuberManager) {
                window.pngtuberManager = new PNGTuberManager();
            }
            const loaded = await window.pngtuberManager.load(config || {}, { loadToken, isCurrent: isCurrentLoad });
            if (!loaded || !isCurrentLoad()) {
                const current = isCurrentLoad();
                if (resultTarget) {
                    resultTarget.stale = !current;
                    resultTarget.mounted = false;
                    if (!loaded && current) {
                        resultTarget.reason = 'load-failed';
                    }
                }
                if (!loaded && current) {
                    const restoredVrm = restorePreservedVrmOnFailure();
                    if (!restoredVrm
                        && inheritedProvisionalPngtuber
                        && loadToken === pngtuberLoadSequence
                        && window.pngtuberManager
                        && typeof window.pngtuberManager.hide === 'function') {
                        try { window.pngtuberManager.hide(); } catch (_) { /* ignore */ }
                    }
                    if (restoredVrm && window._modelReloadInFlight === true && !resultTarget) {
                        throw new Error('PNGTuber model load failed');
                    }
                }
                return window.pngtuberManager;
            }
            if (document.body?.classList.contains('model-manager-page')
                && window._modelManagerCurrentAvatarType
                && window._modelManagerCurrentAvatarType !== 'pngtuber') {
                window.pngtuberManager.hide();
                if (resultTarget) {
                    resultTarget.aborted = true;
                    resultTarget.mounted = false;
                    resultTarget.reason = 'model-manager-type-mismatch';
                }
                return window.pngtuberManager;
            }
            await unmountConcurrentOthers();
            if (!isCurrentLoad()) {
                if (resultTarget) {
                    resultTarget.stale = true;
                    resultTarget.mounted = false;
                }
                return window.pngtuberManager;
            }
            window.pngtuberManager.show();
            didShowPngtuber = true;
            if (myPendingRelay) {
                myPendingRelay.provisionalShown = true;
            }
            await unmountConcurrentOthers();
            if (!isCurrentLoad()) {
                if (loadToken === pngtuberLoadSequence
                    && window.pngtuberManager
                    && typeof window.pngtuberManager.hide === 'function') {
                    try { window.pngtuberManager.hide(); } catch (_) { /* ignore */ }
                }
                if (resultTarget) {
                    resultTarget.stale = true;
                    resultTarget.mounted = false;
                }
                return window.pngtuberManager;
            }
            if (!startedDuringCatgirlSwitch
                && !window.appState?.isSwitchingCatgirl
                && isPreservedVrmStillUntouched()) {
                preservedVrmRetired = true;
                if (window._nekoPendingHotSwitchVrm === myPendingRelay) {
                    window._nekoPendingHotSwitchVrm = null;
                }
                if (typeof vrmToPreserveDuringLoad.retireAfterNonVrmCommit === 'function') {
                    try { vrmToPreserveDuringLoad.retireAfterNonVrmCommit(); } catch (err) {
                        console.warn('[PNGTuber] 退役旧 VRM 模型失败:', err);
                    }
                }
            } else if (window._nekoPendingHotSwitchVrm === myPendingRelay) {
                window._nekoPendingHotSwitchVrm = null;
            }
            if (options.skipMarkActive !== true) {
                const marked = window.AvatarRuntimeHost?.markActive?.('pngtuber', { source: 'pngtuber-load' });
                if (marked && resultTarget && typeof window.AvatarRuntimeHost?.getSwitchToken === 'function') {
                    resultTarget.hostToken = window.AvatarRuntimeHost.getSwitchToken();
                }
            }
            if (resultTarget) {
                resultTarget.mounted = true;
                resultTarget.stale = false;
                resultTarget.manager = window.pngtuberManager;
            }
            window.dispatchEvent(new CustomEvent('pngtuber-model-loaded', {
                detail: { loadToken }
            }));
            return window.pngtuberManager;
        } catch (err) {
            const currentAtCatch = isCurrentLoad();
            if (!currentAtCatch && resultTarget) {
                resultTarget.stale = true;
                resultTarget.mounted = false;
            }
            const restoredVrm = restorePreservedVrmOnFailure();
            if (!restoredVrm
                && (didShowPngtuber || inheritedProvisionalPngtuber)
                && loadToken === pngtuberLoadSequence
                && window.pngtuberManager
                && typeof window.pngtuberManager.hide === 'function') {
                try { window.pngtuberManager.hide(); } catch (_) { /* ignore */ }
            }
            throw err;
        } finally {
            if (window._nekoPendingHotSwitchVrm === myPendingRelay) {
                window._nekoPendingHotSwitchVrm = null;
            }
            window.dispatchEvent(new CustomEvent('pngtuber-model-load-finished', {
                detail: { loadToken }
            }));
        }
    }

    function playPNGTuberAnimation(target, options = {}) {
        if (!window.pngtuberManager || typeof window.pngtuberManager.playLayeredAnimation !== 'function') {
            return false;
        }
        return window.pngtuberManager.playLayeredAnimation(target, options);
    }

    // 作废所有在途的 loadPNGTuberAvatar：自增序列号，让在途调用完成时因 loadToken
    // 过期而不再 show()、不再派发 pngtuber-model-loaded（网络请求本身不中断，
    // 完成即丢弃）。同时穿透到 PNGTuberManager.load() 的内部有效性判定
    // （isCurrentLoad 只看 _loadGeneration/_latestLifecycleLoadToken，外层序列号
    // 对它不可见），否则挂起的内部加载解析后仍会 setState 把旧图片写进已可见容器、
    // 并把被取消模型的 config 留给保存流程。模型管理页离开 pngtuber 类型时调用，
    // 配合页面层的预览世代号一起丢弃在途预览，之后才能安全释放删除防护。
    function cancelPNGTuberAvatarLoads() {
        pngtuberLoadSequence += 1;
        window._nekoPendingHotSwitchVrm = null;
        const manager = window.pngtuberManager;
        if (manager && typeof manager.cancelInFlightLoad === 'function') {
            try { manager.cancelInFlightLoad(); } catch (_) { /* ignore */ }
        }
    }

    window.PNGTuberManager = PNGTuberManager;
    window.hideOtherAvatarRuntimesForPNGTuber = hideOtherAvatarRuntimesForPNGTuber;
    window.loadPNGTuberAvatar = loadPNGTuberAvatar;
    window.playPNGTuberAnimation = playPNGTuberAnimation;
    window.cancelPNGTuberAvatarLoads = cancelPNGTuberAvatarLoads;

    // 监听帧率变更事件（与 live2d-core.js / vrm-manager.js / mmd-core.js 同名事件对齐）
    if (typeof window.addEventListener === 'function') {
        const refreshPose = () => window.pngtuberManager?.refreshLayeredWorkPose?.();
        window.addEventListener('neko:life-surface', refreshPose);
        // Game and tutorial handlers may update visibility later in this
        // same dispatch. Read the current manager and effective pose after it.
        const refreshAfterDispatch = () => Promise.resolve().then(refreshPose);
        for (const event of ['neko-character-switch-settled', 'neko:home-tutorial-lock-changed',
            'neko:yui-guide:tutorial-input-restored', 'neko-game-window-state-change']) {
            window.addEventListener(event, refreshAfterDispatch);
        }
        window.addEventListener('neko:gal-stage', (event) => {
            if (event.detail?.kind === 'begin' || event.detail?.kind === 'end') refreshAfterDispatch();
        });
        window.addEventListener('neko-frame-rate-changed', () => {
            const manager = window.pngtuberManager;
            if (manager && typeof manager.applyTargetFrameRate === 'function') {
                try { manager.applyTargetFrameRate(); } catch (_) {}
            }
        });
    }

    function createPNGTuberAvatarAdapter() {
        const getManager = () => window.pngtuberManager || null;
        const hideContainer = () => {
            const container = document.getElementById('pngtuber-container');
            if (container) {
                container.style.display = 'none';
                container.classList.add('hidden');
            }
        };

        const isPNGTuberMounted = () => {
            const mgr = getManager();
            if (!mgr || mgr._reviewedHidden) return false;
            const container = mgr.container || document.getElementById('pngtuber-container');
            if (!container || container.style?.display === 'none' || container.classList?.contains('hidden')) {
                return false;
            }
            const hasLayered = Boolean(typeof mgr.isLayeredActive === 'function' && mgr.isLayeredActive());
            const img = mgr.image || mgr.imageElement;
            const hasImage = Boolean(img && ((typeof img.getAttribute === 'function' && img.getAttribute('src')) || img.src));
            return hasLayered || hasImage;
        };

        return {
            kind: 'pngtuber',
            containerId: 'pngtuber-container',
            prefix: 'pngtuber',
            getManager,
            get _idleTickMode() {
                const mgr = getManager();
                return Boolean(mgr && mgr._idleTickMode);
            },
            get _idleTickFps() {
                const mgr = getManager();
                return mgr ? (mgr._idleTickFps ?? null) : null;
            },
            _enterIdleTickMode(fps) {
                const mgr = getManager();
                if (mgr && typeof mgr._enterIdleTickMode === 'function') {
                    return mgr._enterIdleTickMode(fps);
                }
            },
            _exitIdleTickMode(restartRaf) {
                const mgr = getManager();
                if (mgr && typeof mgr._exitIdleTickMode === 'function') {
                    return mgr._exitIdleTickMode(restartRaf);
                }
            },
            _hasRenderActivity() {
                const mgr = getManager();
                return Boolean(mgr && typeof mgr._hasRenderActivity === 'function' && mgr._hasRenderActivity());
            },
            boostInteractiveFPS(durationMs) {
                const mgr = getManager();
                if (mgr && typeof mgr.boostInteractiveFPS === 'function') {
                    return mgr.boostInteractiveFPS(durationMs);
                }
            },
            isMounted() {
                return isPNGTuberMounted();
            },
            mount(spec = {}, guard = null) {
                if (guard && typeof guard.isStale === 'function' && guard.isStale()) {
                    return { stale: true };
                }
                if (spec && (spec.skipLoad === true || spec.prepareOnly === true)) {
                    return { prepared: true, skipped: Boolean(spec.skipLoad), manager: getManager() };
                }
                const config = spec.config
                    || (window.lanlan_config && window.lanlan_config.pngtuber)
                    || (spec.modelPath ? { idle_image: spec.modelPath } : {});
                const resultTarget = { mounted: false, stale: false, aborted: false, loadToken: null };
                const startSeq = pngtuberLoadSequence;
                return loadPNGTuberAvatar(config, {
                    skipHostUnmount: true,
                    skipMarkActive: true,
                    hostGuard: guard,
                    preserveHostPendingVrm: Boolean(spec && spec.preserveVrmForHostSwitch),
                    prevVrmConfig: spec && spec.prevVrmConfig ? spec.prevVrmConfig : null,
                    inheritedProvisionalPngtuber: Boolean(spec && spec.inheritedProvisionalPngtuber),
                    resultTarget,
                    isCurrent: () => !(guard && typeof guard.isStale === 'function' && guard.isStale())
                }).then((manager) => {
                    if ((guard && typeof guard.isStale === 'function' && guard.isStale()) || resultTarget.stale) {
                        return { stale: true };
                    }
                    if (resultTarget.aborted) {
                        return {
                            aborted: true,
                            reason: resultTarget.reason || 'aborted',
                            manager: manager || getManager()
                        };
                    }
                    const mounted = Boolean(resultTarget.mounted && isPNGTuberMounted());
                    return {
                        mounted,
                        reason: resultTarget.reason || (mounted ? undefined : 'load-failed'),
                        manager: manager || getManager()
                    };
                }, (err) => {
                    const expectedLoadToken = resultTarget.loadToken;
                    const supersededByDirectLoad = expectedLoadToken != null
                        ? expectedLoadToken !== pngtuberLoadSequence
                        : pngtuberLoadSequence > startSeq + 1;
                    if ((guard && typeof guard.isStale === 'function' && guard.isStale())
                        || resultTarget.stale
                        || supersededByDirectLoad) {
                        return { stale: true };
                    }
                    throw err;
                });
            },
            unmount(reason = 'switch') {
                cancelPNGTuberAvatarLoads();
                const mgr = getManager();
                if (mgr) {
                    if (reason === 'dispose') {
                        if (typeof mgr.dispose === 'function') {
                            mgr.dispose();
                        }
                    } else {
                        if (typeof mgr.hide === 'function') {
                            mgr.hide();
                        }
                        if (typeof mgr.cleanupUI === 'function') {
                            mgr.cleanupUI();
                        }
                    }
                }
                if (typeof window.cleanupPNGTuberOverlayUI === 'function') {
                    window.cleanupPNGTuberOverlayUI();
                }
                hideContainer();
            },
            pauseRendering() {
                const mgr = getManager();
                if (mgr && typeof mgr.pauseRendering === 'function') {
                    mgr.pauseRendering();
                }
            },
            resumeRendering() {
                const mgr = getManager();
                if (mgr && typeof mgr.resumeRendering === 'function') {
                    mgr.resumeRendering();
                }
            },
            cleanupUI() {
                const mgr = getManager();
                if (mgr && typeof mgr.cleanupUI === 'function') {
                    mgr.cleanupUI();
                } else if (typeof window.cleanupPNGTuberOverlayUI === 'function') {
                    window.cleanupPNGTuberOverlayUI();
                }
            },
            setLocked(locked) {
                const mgr = getManager();
                if (!mgr) return;
                if (typeof mgr.setLocked === 'function') {
                    mgr.setLocked(Boolean(locked));
                } else {
                    mgr.isLocked = Boolean(locked);
                }
            },
            isLocked() {
                const mgr = getManager();
                return Boolean(mgr && mgr.isLocked);
            },
            getCaptureDrawable() {
                const mgr = getManager();
                return mgr && typeof mgr.getCaptureDrawable === 'function' ? mgr.getCaptureDrawable() : null;
            },
            getFloatingAnchor() {
                const mgr = getManager();
                return mgr && typeof mgr.getFloatingAnchor === 'function' ? mgr.getFloatingAnchor() : null;
            }
        };
    }

    if (window.AvatarRuntimeHost && typeof window.AvatarRuntimeHost.registerAdapter === 'function') {
        window.AvatarRuntimeHost.registerAdapter(createPNGTuberAvatarAdapter());
    }
})();
