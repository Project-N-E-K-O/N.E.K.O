// Part responsibility: the small dialog that crops a picture into the user's own square avatar.

/**
 * 把一张图裁成方形头像。返回 PNG Blob；取消、按 Esc 返回 null；图打不开时抛错，
 * 像素超过 maxPixels 时抛出的错误带 code 'too-many-pixels'。
 * 图永远盖满圆框：只能在盖得住的范围里拖，所以裁出来不会有空边。
 */
async function openMyAvatarCropper(file, outputSize, maxPixels = Infinity) {
    const STAGE = 240;
    const MAX_ZOOM = 4;
    const KEY_STEP = 8;
    const text = (key, fallback) => (window.t ? window.t(key) : fallback);
    const sourceUrl = URL.createObjectURL(file);
    const image = new Image();
    image.alt = '';
    image.draggable = false;
    try {
        // 载入时只读了宽高，还没解码。文件很小也可能声明几十亿像素，一解码就把页面撑崩，所以先看尺寸
        await new Promise((resolve, reject) => {
            image.onload = resolve;
            image.onerror = () => reject(new Error('unreadable image'));
            image.src = sourceUrl;
        });
        if (!image.naturalWidth || !image.naturalHeight) throw new Error('empty image');
        if (image.naturalWidth * image.naturalHeight > maxPixels) {
            throw Object.assign(new Error('too many pixels'), { code: 'too-many-pixels' });
        }
        await image.decode();
    } catch (error) {
        URL.revokeObjectURL(sourceUrl);
        throw error;
    }

    const fit = STAGE / Math.min(image.naturalWidth, image.naturalHeight);
    let zoom = 1;
    // 框中心对着原图的哪一点（原图像素）。竖着的照片脸多半在上半截，先往上靠一点。
    let centerX = image.naturalWidth / 2;
    let centerY = image.naturalHeight > image.naturalWidth ? image.naturalHeight * 0.4 : image.naturalHeight / 2;

    return new Promise(resolve => {
        const previousFocus = document.activeElement;
        const overlay = document.createElement('div');
        overlay.className = 'ccm-modal-overlay';
        const dialog = document.createElement('div');
        dialog.className = 'ccm-modal-dialog ccm-modal-narrow avatar-cropper';
        dialog.setAttribute('role', 'dialog');
        dialog.setAttribute('aria-modal', 'true');
        dialog.setAttribute('aria-labelledby', 'my-avatar-cropper-title');

        const title = document.createElement('h3');
        title.className = 'ccm-modal-title';
        title.id = 'my-avatar-cropper-title';
        title.textContent = text('character.avatarCropTitle', '调整头像');

        const stage = document.createElement('div');
        stage.className = 'avatar-cropper-stage';
        stage.tabIndex = 0;
        stage.setAttribute('role', 'group');
        stage.setAttribute('aria-label', text('character.avatarCropStage', '拖动图片，把脸放进圆里，也可以用方向键'));
        stage.title = text('character.avatarCropStage', '拖动图片，把脸放进圆里，也可以用方向键');
        stage.append(image);

        function clamp(value, size) {
            const half = STAGE / (2 * fit * zoom);
            return Math.min(Math.max(value, half), size - half);
        }

        function layout() {
            const scale = fit * zoom;
            centerX = clamp(centerX, image.naturalWidth);
            centerY = clamp(centerY, image.naturalHeight);
            image.style.width = `${image.naturalWidth * scale}px`;
            image.style.height = `${image.naturalHeight * scale}px`;
            image.style.transform = `translate(${STAGE / 2 - centerX * scale}px, ${STAGE / 2 - centerY * scale}px)`;
        }

        function pan(dx, dy) {
            centerX -= dx / (fit * zoom);
            centerY -= dy / (fit * zoom);
            layout();
        }

        const slider = NekoUI.createSlider({
            min: 1, max: MAX_ZOOM, step: 0.01, value: 1,
            ariaLabelKey: 'character.avatarCropZoom', ariaLabel: '图片大小',
            onInput: value => { zoom = value; layout(); }
        });
        function setZoom(value) {
            zoom = Math.min(Math.max(value, 1), MAX_ZOOM);
            slider.setValue(zoom);
            slider.refresh();
            layout();
        }

        let drag = null;
        stage.addEventListener('pointerdown', event => {
            if (event.button !== 0 || drag) return;
            drag = { id: event.pointerId, x: event.clientX, y: event.clientY };
            stage.setPointerCapture(event.pointerId);
        });
        stage.addEventListener('pointermove', event => {
            if (!drag || event.pointerId !== drag.id) return;
            pan(event.clientX - drag.x, event.clientY - drag.y);
            drag.x = event.clientX;
            drag.y = event.clientY;
        });
        ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(type => stage.addEventListener(type, event => {
            if (drag && event.pointerId === drag.id) drag = null;
        }));
        stage.addEventListener('wheel', event => {
            event.preventDefault();
            setZoom(zoom * (event.deltaY < 0 ? 1.08 : 1 / 1.08));
        }, { passive: false });
        stage.addEventListener('keydown', event => {
            const move = {
                ArrowLeft: [-KEY_STEP, 0], ArrowRight: [KEY_STEP, 0],
                ArrowUp: [0, -KEY_STEP], ArrowDown: [0, KEY_STEP]
            }[event.key];
            if (!move) return;
            event.preventDefault();
            pan(move[0], move[1]);
        });

        function render() {
            const canvas = document.createElement('canvas');
            canvas.width = canvas.height = outputSize;
            const side = STAGE / (fit * zoom);
            const context = canvas.getContext('2d');
            context.imageSmoothingQuality = 'high';
            context.drawImage(image, centerX - side / 2, centerY - side / 2, side, side, 0, 0, outputSize, outputSize);
            return new Promise(done => canvas.toBlob(done, 'image/png'));
        }

        let settled = false;
        function close(result) {
            if (settled) return;
            settled = true;
            document.removeEventListener('keydown', onKeydown, true);
            overlay.remove();
            URL.revokeObjectURL(sourceUrl);
            if (previousFocus && typeof previousFocus.focus === 'function') previousFocus.focus({ preventScroll: true });
            resolve(result);
        }
        function onKeydown(event) {
            if (event.key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                close(null);
            } else if (event.key === 'Tab') {
                const stops = [stage, slider.element, cancel, save];
                const index = stops.indexOf(document.activeElement);
                const step = event.shiftKey ? -1 : 1;
                const next = index < 0 ? (event.shiftKey ? stops.length - 1 : 0) : (index + step + stops.length) % stops.length;
                event.preventDefault();
                stops[next].focus({ preventScroll: true });
            }
        }

        const cancel = NekoUI.createButton({ label: text('character.cancel', '取消'), variant: 'ghost', onClick: () => close(null) });
        const save = NekoUI.createButton({
            label: text('common.save', '保存'), variant: 'primary',
            onClick: async () => {
                save.disabled = true;
                close(await render());
            }
        });
        const actions = document.createElement('div');
        actions.className = 'avatar-cropper-actions';
        actions.append(cancel, save);

        dialog.append(title, stage, slider.element, actions);
        overlay.append(dialog);
        document.body.append(overlay);
        document.addEventListener('keydown', onKeydown, true);
        layout();
        stage.focus({ preventScroll: true });
    });
}
