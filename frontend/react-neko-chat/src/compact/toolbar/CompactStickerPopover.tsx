// 紧凑聊天条表情包浮层内容：共用 CompactToolPopover 外壳，在「选择网格」「+ 添加」「管理」
// 三个子视图之间原地切换（不改动 popover spec.id，外框不重播入场动效、无空间跳变）。
import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent as ReactChangeEvent,
  type ClipboardEvent as ReactClipboardEvent,
  type DragEvent as ReactDragEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react';
import {
  STICKER_ACCEPTED_MIME,
  STICKER_DESCRIPTION_MAX_CHARS,
  STICKER_LABEL_MAX_CHARS,
  STICKER_MAX_IMAGE_BYTES,
  clampStickerDescription,
  clampStickerLabel,
  clampStickerLabelDraft,
  formatStickerErrorMessage,
  matchesStickerField,
  normalizeStickerField,
  resolveStickerDisplayLabel,
  trimStickerText,
  type UserStickerItem,
  type UserStickerLimits,
} from './compactToolbarStickers';
import { i18n } from '../../i18n';
import { NekoIcon } from '../../ui/NekoIcon';
import type { CompactStickerNotice } from './useCompactToolbarStickers';

export type CompactStickerPopoverView = 'grid' | 'add' | 'manage';

// Compare each keystroke with the visible value, but keep any unresolved warning for this field.
type StickerFieldDraft = { original: string; value: string; conflict: boolean };

function changeStickerField(current: string, value: string, conflict = false) {
  return value === current ? undefined : { original: current, value, conflict };
}

function resolveStickerDraft(
  field: 'label' | 'description', current: string, draft: StickerFieldDraft | undefined, maxChars: number,
) {
  if (!draft) return undefined;
  const value = field === 'label'
    ? clampStickerLabel(draft.value, maxChars)
    : clampStickerDescription(trimStickerText(draft.value), maxChars);
  const unchanged = matchesStickerField(field, value, draft.original) || matchesStickerField(field, value, current);
  // Preserve raw input while typing, but drop no-op edits as soon as the catalog changes.
  if (unchanged && draft.original !== current) return undefined;
  return {
    value: draft.value,
    patchValue: unchanged ? undefined : value,
    conflict: !unchanged && (draft.conflict || draft.original !== current),
  };
}

export type CompactStickerPopoverContentProps = {
  view: CompactStickerPopoverView;
  items: ReadonlyArray<UserStickerItem>;
  visibleItems: ReadonlyArray<UserStickerItem>;
  customCount: number;
  limits: UserStickerLimits;
  visionAvailable: boolean;
  loading: boolean;
  mutating: boolean;
  loadError: string | null;
  voiceActive: boolean;
  visitActive: boolean;
  pendingCount: number;
  pendingWaitingSpeech: boolean;
  notice: CompactStickerNotice | null;
  initialEditId?: string | null;
  onChangeView: (view: CompactStickerPopoverView, editId?: string | null) => void;
  onClearNotice: () => void;
  onRetryLoad: () => void;
  onSelectSticker: (item: UserStickerItem) => void;
  onFlushPendingNow: () => void;
  onUploadSticker: (
    file: Blob,
    options: { filename?: string; label?: string; description?: string; autoDescribe?: boolean },
  ) => Promise<{ item: UserStickerItem; visionStatus: string }>;
  onEditSticker: (stickerId: string, patch: { label?: string; description?: string }) => Promise<UserStickerItem>;
  onDeleteSticker: (stickerId: string) => Promise<void>;
  onMoveSticker: (stickerId: string, delta: -1 | 1) => Promise<void>;
  onToggleBuiltinHidden: (stickerId: string) => Promise<void>;
  onShowNotice: (tone: CompactStickerNotice['tone'], text: string, editStickerId?: string) => void;
  onFilePickerActiveChange?: (active: boolean) => void;
};

const SUPPORTED_IMAGE_TYPES = new Set(['image/png', 'image/gif', 'image/webp', 'image/jpeg']);

export function CompactStickerPopoverContent({
  view,
  items,
  visibleItems,
  customCount,
  limits,
  visionAvailable,
  loading,
  mutating,
  loadError,
  voiceActive,
  visitActive,
  pendingCount,
  pendingWaitingSpeech,
  notice,
  initialEditId = null,
  onChangeView,
  onClearNotice,
  onRetryLoad,
  onSelectSticker,
  onFlushPendingNow,
  onUploadSticker,
  onEditSticker,
  onDeleteSticker,
  onMoveSticker,
  onToggleBuiltinHidden,
  onShowNotice,
  onFilePickerActiveChange,
}: CompactStickerPopoverContentProps) {
  const tileButtonsRef = useRef<Array<HTMLButtonElement | null>>([]);
  const gridRef = useRef<HTMLDivElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const manageListRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef(view);
  viewRef.current = view;
  const appliedInitialEditIdRef = useRef<string | null>(null);
  const onFilePickerActiveChangeRef = useRef(onFilePickerActiveChange);
  onFilePickerActiveChangeRef.current = onFilePickerActiveChange;
  const filePickerCleanupRef = useRef<(() => void) | null>(null);

  const releaseFilePickerSuppression = () => {
    filePickerCleanupRef.current?.();
    filePickerCleanupRef.current = null;
    onFilePickerActiveChangeRef.current?.(false);
  };

  const openNativeFileChooser = () => {
    const input = fileInputRef.current;
    if (!input) return;
    filePickerCleanupRef.current?.();
    onFilePickerActiveChangeRef.current?.(true);
    let releaseTimer: number | null = null;
    const handleWindowFocus = () => {
      if (releaseTimer !== null) window.clearTimeout(releaseTimer);
      releaseTimer = window.setTimeout(() => {
        releaseTimer = null;
        releaseFilePickerSuppression();
      }, 350);
    };
    const handleCancel = () => {
      releaseFilePickerSuppression();
    };
    window.addEventListener('focus', handleWindowFocus, { once: true });
    input.addEventListener('cancel', handleCancel, { once: true });
    filePickerCleanupRef.current = () => {
      window.removeEventListener('focus', handleWindowFocus);
      input.removeEventListener('cancel', handleCancel);
      if (releaseTimer !== null) {
        window.clearTimeout(releaseTimer);
        releaseTimer = null;
      }
    };
    input.click();
  };

  useEffect(() => () => {
    filePickerCleanupRef.current?.();
    filePickerCleanupRef.current = null;
    onFilePickerActiveChangeRef.current?.(false);
  }, []);

  useEffect(() => {
    if (view !== 'add') {
      filePickerCleanupRef.current?.();
      filePickerCleanupRef.current = null;
      onFilePickerActiveChangeRef.current?.(false);
    }
  }, [view]);

  // Add view draft state
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string>('');
  const [draftLabel, setDraftLabel] = useState('');
  const [draftDescription, setDraftDescription] = useState('');
  const [addError, setAddError] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);

  // Manage view inline edit & 2-click delete confirm state
  const [editingId, setEditingId] = useState<string | null>(initialEditId);
  const [editLabelDraft, setEditLabelDraft] = useState<StickerFieldDraft>();
  const [editDescriptionDraft, setEditDescriptionDraft] = useState<StickerFieldDraft>();
  const [editError, setEditError] = useState<string | null>(null);
  const [manageError, setManageError] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const maxLabelChars = limits.maxLabelChars || STICKER_LABEL_MAX_CHARS;
  const maxDescChars = limits.maxDescriptionChars || STICKER_DESCRIPTION_MAX_CHARS;
  const editingItem = editingId ? items.find(item => item.id === editingId) : undefined;
  const editLabel = editingItem && resolveStickerDraft('label', editingItem.label, editLabelDraft, maxLabelChars);
  const editDescription = editingItem && resolveStickerDraft(
    'description', editingItem.description, editDescriptionDraft, maxDescChars,
  );
  const editConflict = editLabel?.conflict || editDescription?.conflict;

  // Only clear the draft reconciled by this render, never input queued after it.
  const syncedLabel = editingItem && !editLabel ? editLabelDraft : undefined;
  const syncedDescription = editingItem && !editDescription ? editDescriptionDraft : undefined;
  useEffect(() => {
    if (syncedLabel) setEditLabelDraft(prev => prev === syncedLabel ? undefined : prev);
    if (syncedDescription) setEditDescriptionDraft(prev => prev === syncedDescription ? undefined : prev);
  }, [syncedLabel, syncedDescription]);

  useEffect(() => {
    if (!selectedFile) {
      setPreviewUrl('');
      return undefined;
    }
    const url = URL.createObjectURL(selectedFile);
    setPreviewUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [selectedFile]);

  // 跳转至管理视图并直达刚添加的贴纸编辑态（同一跳转请求仅首次命中时初始化，后续后台目录刷新不覆盖用户未保存草稿）
  useEffect(() => {
    if (view !== 'manage' || !initialEditId) {
      appliedInitialEditIdRef.current = null;
      return;
    }
    if (appliedInitialEditIdRef.current === initialEditId) return;
    const target = items.find(entry => entry.id === initialEditId && entry.kind === 'custom');
    if (target) {
      appliedInitialEditIdRef.current = initialEditId;
      setEditingId(target.id);
      setEditLabelDraft(undefined);
      setEditDescriptionDraft(undefined);
      setEditError(null);
      setManageError(null);
      setConfirmDeleteId(null);
    }
  }, [initialEditId, items, view]);

  // 切回网格时清理临时草稿与管理页报错
  useEffect(() => {
    if (view === 'grid') {
      setAddError(null);
      setEditError(null);
      setManageError(null);
      setConfirmDeleteId(null);
      setEditingId(null);
    }
  }, [view]);

  // 管理视图展开行内编辑时把目标行滚入可见区域
  useEffect(() => {
    if (view !== 'manage' || !editingId) return;
    const list = manageListRef.current;
    if (!list) return;
    const rows = list.querySelectorAll<HTMLElement>('[data-sticker-manage-id]');
    for (const row of rows) {
      if (row.dataset.stickerManageId === editingId) {
        row.scrollIntoView?.({ block: 'nearest' });
        break;
      }
    }
  }, [editingId, view]);

  const acceptCandidateFile = (file: File | null | undefined) => {
    if (!file || mutating) return;
    setAddError(null);
    if (file.type && !SUPPORTED_IMAGE_TYPES.has(file.type.toLowerCase())) {
      setAddError(formatStickerErrorMessage('unsupported_image_format'));
      return;
    }
    const maxBytes = limits.maxImageBytes || STICKER_MAX_IMAGE_BYTES;
    if (file.size > maxBytes) {
      setAddError(formatStickerErrorMessage('image_too_large'));
      return;
    }
    setSelectedFile(file);
  };

  const handleFileInputChange = (event: ReactChangeEvent<HTMLInputElement>) => {
    releaseFilePickerSuppression();
    acceptCandidateFile(event.target.files?.[0]);
    event.target.value = '';
  };

  const handleDrop = (event: ReactDragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragOver(false);
    acceptCandidateFile(event.dataTransfer?.files?.[0]);
  };

  const handlePaste = (event: ReactClipboardEvent<HTMLDivElement>) => {
    const pastedFiles = Array.from(event.clipboardData?.files ?? []);
    const img = pastedFiles.find(file => !file.type || SUPPORTED_IMAGE_TYPES.has(file.type.toLowerCase()));
    if (img) {
      event.preventDefault();
      acceptCandidateFile(img);
    }
  };

  const handleUploadSubmit = async () => {
    if (!selectedFile || mutating) return;
    setAddError(null);
    const trimmedLabel = clampStickerLabel(draftLabel, limits.maxLabelChars || STICKER_LABEL_MAX_CHARS);
    const trimmedDesc = clampStickerDescription(
      trimStickerText(draftDescription),
      limits.maxDescriptionChars || STICKER_DESCRIPTION_MAX_CHARS,
    );
    try {
      const result = await onUploadSticker(selectedFile, {
        filename: selectedFile.name,
        label: trimmedLabel || undefined,
        description: trimmedDesc || undefined,
        autoDescribe: true,
      });
      setSelectedFile(null);
      setDraftLabel('');
      setDraftDescription('');
      const createdLabel = result.item.label || i18n('chat.stickerFallbackLabel', 'Sticker');
      if (trimmedDesc || result.visionStatus === 'manual') {
        onShowNotice('ok', i18n('chat.stickerAddedManual', 'Added "{{label}}"', { label: createdLabel }), result.item.id);
      } else if (result.visionStatus === 'ok') {
        onShowNotice('ok', i18n('chat.stickerAddedAutoVision',
          'Added "{{label}}" (auto-captioned)', { label: createdLabel }), result.item.id);
      } else {
        onShowNotice('warn', i18n('chat.stickerAddedWithoutVision',
          'Sticker saved, but auto-captioning was incomplete. You can edit the meaning in Manage stickers.'), result.item.id);
      }
      if (viewRef.current === 'add') {
        onChangeView('grid');
      }
    } catch (err) {
      setAddError(err instanceof Error ? err.message : formatStickerErrorMessage());
    }
  };

  const handleCancelAdd = () => {
    setSelectedFile(null);
    setDraftLabel('');
    setDraftDescription('');
    setAddError(null);
    onChangeView('grid');
  };

  const runManageAction = async (action: () => Promise<void>, onSuccess?: () => void) => {
    setManageError(null);
    try {
      await action();
      onSuccess?.();
    } catch (err) {
      setManageError(err instanceof Error ? err.message : formatStickerErrorMessage());
    }
  };

  const beginEdit = (item: UserStickerItem) => {
    setConfirmDeleteId(null);
    setEditError(null);
    setManageError(null);
    setEditingId(item.id);
    setEditLabelDraft(undefined);
    setEditDescriptionDraft(undefined);
  };

  const saveEdit = async (item: UserStickerItem) => {
    setEditError(null);
    setManageError(null);
    const patch: { label?: string; description?: string } = {};
    if (editLabel?.patchValue !== undefined) {
      if (!normalizeStickerField('label', editLabel.patchValue)) {
        setEditError(formatStickerErrorMessage('label_empty'));
        return;
      }
      patch.label = editLabel.patchValue;
    }
    if (editDescription?.patchValue !== undefined) patch.description = editDescription.patchValue;
    try {
      if (Object.keys(patch).length) await onEditSticker(item.id, patch);
      setEditingId(null);
    } catch (err) {
      setEditError(err instanceof Error ? err.message : formatStickerErrorMessage());
    }
  };

  const resolveGridColumns = (): number => {
    const gridEl = gridRef.current;
    if (!gridEl || typeof window === 'undefined') return 4;
    const raw = window.getComputedStyle(gridEl).gridTemplateColumns || '';
    const count = raw.trim().split(/\s+/).filter(Boolean).length;
    return count > 0 ? count : 4;
  };

  const focusNextEnabledTile = (start: number, step: number, total: number, wrap: boolean) => {
    if (total <= 0) return;
    let cursor = start + step;
    let guard = 0;
    while (guard < total) {
      guard += 1;
      if (wrap) {
        cursor = ((cursor % total) + total) % total;
      } else if (cursor < 0 || cursor >= total) {
        return;
      }
      const candidate = tileButtonsRef.current[cursor];
      if (candidate && !candidate.disabled) {
        candidate.focus();
        return;
      }
      cursor += step;
    }
  };

  const handleGridKeyDown = (index: number, total: number, event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (total <= 1) return;
    if (event.key === 'ArrowRight') {
      event.preventDefault();
      focusNextEnabledTile(index, 1, total, true);
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      focusNextEnabledTile(index, -1, total, true);
    } else if (event.key === 'ArrowDown') {
      event.preventDefault();
      focusNextEnabledTile(index, resolveGridColumns(), total, false);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      focusNextEnabledTile(index, -resolveGridColumns(), total, false);
    }
  };

  // ── 视图 2：原地添加 ──
  if (view === 'add') {
    const atLimit = customCount >= limits.maxStickers;
    return (
      <div
        className="compact-sticker-view compact-sticker-view--add"
        data-sticker-popover-view="add"
        onPaste={handlePaste}
      >
        <input
          ref={fileInputRef}
          type="file"
          accept={STICKER_ACCEPTED_MIME}
          hidden
          onChange={handleFileInputChange}
        />
        <div
          className={`compact-sticker-dropzone${dragOver ? ' is-drag-over' : ''}${selectedFile ? ' has-file' : ''}`}
          onDragOver={(event) => {
            event.preventDefault();
            if (!mutating) setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={handleDrop}
        >
          {selectedFile && previewUrl ? (
            <div className="compact-sticker-preview-row">
              <img className="compact-sticker-preview-img" src={previewUrl} alt="" />
              <div className="compact-sticker-preview-meta">
                <span className="compact-sticker-preview-name">{selectedFile.name}</span>
                <span className="compact-sticker-preview-size">
                  {Math.max(1, Math.round(selectedFile.size / 1024))} KB
                </span>
                <button
                  type="button"
                  className="nk-btn nk-btn--ghost nk-btn--sm compact-sticker-change-btn"
                  data-compact-hit-region="true"
                  disabled={mutating}
                  onClick={openNativeFileChooser}
                >
                  {i18n('chat.stickerChangeImage', 'Change image')}
                </button>
              </div>
            </div>
          ) : (
            <button
              type="button"
              className="compact-sticker-pick-btn"
              data-compact-hit-region="true"
              data-sticker-action="pick-file"
              disabled={mutating || atLimit}
              onClick={openNativeFileChooser}
            >
              <NekoIcon name="image-add" entry className="compact-sticker-pick-icon" />
              <span className="compact-sticker-pick-title">
                {i18n('chat.stickerPickPrompt', 'Choose, drop, or paste an image')}
              </span>
              <span className="compact-sticker-pick-sub">
                {i18n('chat.stickerPickHint', 'PNG / GIF / WebP / JPEG, up to 4 MB')}
              </span>
            </button>
          )}
        </div>

        <label className="compact-sticker-field">
          <span className="compact-sticker-field-head">
            <span className="compact-sticker-field-label">
              {i18n('chat.stickerLabelInput', 'Short tag (optional)')}
            </span>
            <span className="compact-sticker-field-count">
              {Array.from(draftLabel).length}/{maxLabelChars}
            </span>
          </span>
          <input
            type="text"
            className="compact-sticker-input"
            data-compact-no-drag="true"
            data-compact-hit-region="true"
            data-sticker-input="label"
            value={draftLabel}
            disabled={mutating}
            placeholder={i18n('chat.stickerLabelPlaceholder', 'Auto-generated if empty (max 6 chars)')}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                event.preventDefault();
                event.stopPropagation();
              }
            }}
            onChange={event => setDraftLabel(clampStickerLabelDraft(event.target.value, maxLabelChars))}
          />
        </label>

        <label className="compact-sticker-field">
          <span className="compact-sticker-field-head">
            <span className="compact-sticker-field-label">
              {i18n('chat.stickerDescInput', 'Meaning for her (optional)')}
            </span>
            <span className="compact-sticker-field-count">
              {Array.from(draftDescription).length}/{maxDescChars}
            </span>
          </span>
          <textarea
            className="compact-sticker-textarea"
            rows={2}
            data-compact-no-drag="true"
            data-compact-hit-region="true"
            data-sticker-input="description"
            value={draftDescription}
            disabled={mutating}
            placeholder={
              visionAvailable
                ? i18n('chat.stickerDescPlaceholderVision', 'Leave blank to auto-caption with vision')
                : i18n('chat.stickerDescPlaceholderManual', 'Describe the vibe or expression so she gets it')
            }
            onChange={event => setDraftDescription(clampStickerDescription(event.target.value, maxDescChars))}
          />
        </label>

        <p className="compact-sticker-vision-note">
          {visionAvailable
            ? i18n('chat.stickerVisionAutoHint',
              'If the tag or meaning is missing, the image may be sent to an external vision service to fill it in. Fill in both fields to skip analysis.')
            : i18n('chat.stickerVisionUnavailableHint', 'Vision model is not configured; you can add a short tag now or edit it later.')}
        </p>

        {addError ? (
          <div className="compact-sticker-banner is-warn" role="alert">
            <span>{addError}</span>
          </div>
        ) : null}

        {atLimit ? (
          <div className="compact-sticker-banner is-warn" role="status">
            <span>{formatStickerErrorMessage('too_many_stickers')}</span>
          </div>
        ) : null}

        <div className="compact-sticker-actions">
          <button
            type="button"
            className="nk-btn nk-btn--secondary nk-btn--sm"
            data-compact-hit-region="true"
            disabled={mutating}
            onClick={handleCancelAdd}
          >
            {i18n('chat.stickerCancel', 'Cancel')}
          </button>
          <button
            type="button"
            className="nk-btn nk-btn--primary nk-btn--sm"
            data-compact-hit-region="true"
            data-sticker-action="submit-upload"
            disabled={!selectedFile || mutating || atLimit}
            aria-busy={mutating || undefined}
            onClick={() => void handleUploadSubmit()}
          >
            {mutating
              ? i18n('chat.stickerUploadingVision', 'Captioning & saving…')
              : i18n('chat.stickerAddSubmit', 'Add sticker')}
          </button>
        </div>
      </div>
    );
  }

  // ── 视图 3：原地管理 ──
  if (view === 'manage') {
    return (
      <div className="compact-sticker-view compact-sticker-view--manage" data-sticker-popover-view="manage">
        {manageError ? (
          <div className="compact-sticker-banner is-warn" role="alert">
            <span className="compact-sticker-banner-text">{manageError}</span>
          </div>
        ) : null}
        <div ref={manageListRef} className="compact-sticker-manage-list" role="list">
          {items.map((item, index) => {
            const displayLabel = resolveStickerDisplayLabel(item);
            const isEditing = editingId === item.id;
            const isConfirmingDelete = confirmDeleteId === item.id;
            return (
              <div
                key={item.id}
                role="listitem"
                data-sticker-manage-id={item.id}
                className={`compact-sticker-manage-row${item.hidden ? ' is-hidden' : ''}${isEditing ? ' is-editing' : ''}`}
              >
                <div className="compact-sticker-manage-main">
                  <span className="compact-sticker-manage-thumb-wrap">
                    <img
                      className="compact-sticker-manage-thumb"
                      src={item.url}
                      alt=""
                      loading="lazy"
                    />
                  </span>
                  <div className="compact-sticker-manage-info">
                    <span className="compact-sticker-manage-label">
                      {displayLabel}
                      {item.kind === 'builtin' ? (
                        <span className="compact-sticker-badge">
                          {i18n('chat.stickerBuiltinBadge', 'Built-in')}
                        </span>
                      ) : null}
                    </span>
                    <span className="compact-sticker-manage-desc" title={item.description}>
                      {item.description || displayLabel}
                    </span>
                  </div>
                  <div className="compact-sticker-manage-controls">
                    <button
                      type="button"
                      className="compact-sticker-icon-btn"
                      data-compact-hit-region="true"
                      data-sticker-manage-action="move-up"
                      aria-label={i18n('chat.stickerMoveUp', 'Move up')}
                      title={i18n('chat.stickerMoveUp', 'Move up')}
                      disabled={mutating || index === 0}
                      onClick={() => void runManageAction(() => onMoveSticker(item.id, -1))}
                    >
                      <NekoIcon name="arrow-up" className="compact-sticker-ctrl-icon" />
                    </button>
                    <button
                      type="button"
                      className="compact-sticker-icon-btn"
                      data-compact-hit-region="true"
                      data-sticker-manage-action="move-down"
                      aria-label={i18n('chat.stickerMoveDown', 'Move down')}
                      title={i18n('chat.stickerMoveDown', 'Move down')}
                      disabled={mutating || index === items.length - 1}
                      onClick={() => void runManageAction(() => onMoveSticker(item.id, 1))}
                    >
                      <NekoIcon name="arrow-down" className="compact-sticker-ctrl-icon" />
                    </button>
                    {item.kind === 'custom' ? (
                      <>
                        <button
                          type="button"
                          className="compact-sticker-icon-btn"
                          data-compact-hit-region="true"
                          data-sticker-manage-action="edit"
                          aria-label={i18n('chat.stickerEdit', 'Edit tag & meaning')}
                          title={i18n('chat.stickerEdit', 'Edit tag & meaning')}
                          disabled={mutating}
                          onClick={() => (isEditing ? setEditingId(null) : beginEdit(item))}
                        >
                          <NekoIcon name="edit" className="compact-sticker-ctrl-icon" />
                        </button>
                        <button
                          type="button"
                          className={`compact-sticker-icon-btn${isConfirmingDelete ? ' is-danger' : ''}`}
                          data-compact-hit-region="true"
                          data-sticker-manage-action="delete"
                          aria-label={
                            isConfirmingDelete
                              ? i18n('chat.stickerDeleteConfirm', 'Click again to delete')
                              : i18n('chat.stickerDelete', 'Delete sticker')
                          }
                          title={
                            isConfirmingDelete
                              ? i18n('chat.stickerDeleteConfirm', 'Click again to delete')
                              : i18n('chat.stickerDelete', 'Delete sticker')
                          }
                          disabled={mutating}
                          onClick={() => {
                            if (isConfirmingDelete) {
                              void runManageAction(
                                () => onDeleteSticker(item.id),
                                () => setConfirmDeleteId(null),
                              );
                            } else {
                              setEditingId(null);
                              setManageError(null);
                              setConfirmDeleteId(item.id);
                            }
                          }}
                        >
                          <NekoIcon name="trash" className="compact-sticker-ctrl-icon" />
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="compact-sticker-icon-btn"
                        data-compact-hit-region="true"
                        data-sticker-manage-action="toggle-hidden"
                        aria-label={
                          item.hidden
                            ? i18n('chat.stickerShowBuiltin', 'Show in picker')
                            : i18n('chat.stickerHideBuiltin', 'Hide from picker')
                        }
                        title={
                          item.hidden
                            ? i18n('chat.stickerShowBuiltin', 'Show in picker')
                            : i18n('chat.stickerHideBuiltin', 'Hide from picker')
                        }
                        disabled={mutating}
                        onClick={() => void runManageAction(() => onToggleBuiltinHidden(item.id))}
                      >
                        <NekoIcon name={item.hidden ? 'eye-off' : 'eye'} className="compact-sticker-ctrl-icon" />
                      </button>
                    )}
                  </div>
                </div>

                {isEditing ? (
                  <div className="compact-sticker-inline-edit">
                    <input
                      type="text"
                      className="compact-sticker-input"
                      data-compact-no-drag="true"
                      data-compact-hit-region="true"
                      data-sticker-edit-input="label"
                      value={editLabel?.value ?? item.label}
                      disabled={mutating}
                      aria-label={i18n('chat.stickerLabelInput', 'Short tag (optional)')}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                          event.preventDefault();
                          event.stopPropagation();
                          void saveEdit(item);
                        }
                      }}
                      onChange={event => setEditLabelDraft(changeStickerField(
                        item.label, clampStickerLabelDraft(event.target.value, maxLabelChars), editLabel?.conflict,
                      ))}
                    />
                    <textarea
                      className="compact-sticker-textarea"
                      rows={2}
                      data-compact-no-drag="true"
                      data-compact-hit-region="true"
                      data-sticker-edit-input="description"
                      value={editDescription?.value ?? item.description}
                      disabled={mutating}
                      aria-label={i18n('chat.stickerDescInput', 'Meaning for her (optional)')}
                      onChange={event => setEditDescriptionDraft(changeStickerField(
                        item.description, clampStickerDescription(event.target.value, maxDescChars), editDescription?.conflict,
                      ))}
                    />
                    {editConflict ? (
                      <div className="compact-sticker-inline-err" role="alert">
                        {i18n('chat.stickerEditConflict', 'This sticker changed in another window. Check the latest version below. Saving will overwrite the fields you edited.')}
                        <div>{item.label} · {item.description}</div>
                      </div>
                    ) : null}
                    {editError ? <div className="compact-sticker-inline-err">{editError}</div> : null}
                    <div className="compact-sticker-inline-actions">
                      <button
                        type="button"
                        className="nk-btn nk-btn--ghost nk-btn--sm"
                        data-compact-hit-region="true"
                        disabled={mutating}
                        onClick={() => setEditingId(null)}
                      >
                        {i18n('chat.stickerCancel', 'Cancel')}
                      </button>
                      <button
                        type="button"
                        className="nk-btn nk-btn--primary nk-btn--sm"
                        data-compact-hit-region="true"
                        data-sticker-manage-action="save-edit"
                        disabled={mutating}
                        onClick={() => void saveEdit(item)}
                      >
                        {i18n('chat.stickerSave', 'Save')}
                      </button>
                    </div>
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
        <div className="compact-sticker-foot">
          <span className="compact-sticker-foot-meta">
            {i18n('chat.stickerQuotaCount', 'Custom {{count}} / {{max}}', {
              count: String(customCount),
              max: String(limits.maxStickers),
            })}
          </span>
          <button
            type="button"
            className="nk-btn nk-btn--tonal nk-btn--sm"
            data-compact-hit-region="true"
            data-sticker-action="open-add"
            disabled={mutating || customCount >= limits.maxStickers}
            onClick={() => onChangeView('add')}
          >
            <NekoIcon name="plus" className="compact-sticker-ctrl-icon" />
            <span>{i18n('chat.stickerAddBtn', 'Add')}</span>
          </button>
        </div>
      </div>
    );
  }

  // ── 视图 1：贴纸网格 ──
  const gridTotal = visibleItems.length + 1;
  return (
    <div className="compact-sticker-view compact-sticker-view--grid" data-sticker-popover-view="grid">
      {voiceActive ? (
        <div className="compact-sticker-banner is-warn" role="status">
          <span>{i18n('chat.stickerDisabledInVoice', 'Stickers are paused during voice calls')}</span>
        </div>
      ) : null}

      {notice ? (
        <div className={`compact-sticker-banner is-${notice.tone}`} role="status" aria-live="polite">
          <span className="compact-sticker-banner-text">{notice.text}</span>
          {notice.editStickerId ? (
            <button
              type="button"
              className="nk-btn nk-btn--ghost nk-btn--sm compact-sticker-banner-btn"
              data-compact-hit-region="true"
              onClick={() => {
                const targetId = notice.editStickerId;
                onClearNotice();
                onChangeView('manage', targetId);
              }}
            >
              {notice.tone === 'warn'
                ? i18n('chat.stickerEdit', 'Edit tag & meaning')
                : i18n('chat.stickerEditTagShortcut', 'Edit tag')}
            </button>
          ) : null}
        </div>
      ) : null}

      {loadError && visibleItems.length === 0 ? (
        <div className="compact-sticker-empty">
          <p>{loadError}</p>
          <button
            type="button"
            className="nk-btn nk-btn--secondary nk-btn--sm"
            data-compact-hit-region="true"
            onClick={onRetryLoad}
          >
            {i18n('chat.stickerRetry', 'Retry')}
          </button>
        </div>
      ) : loading && visibleItems.length === 0 ? (
        <div className="compact-sticker-empty" role="status">
          {i18n('chat.stickerLoading', 'Loading stickers…')}
        </div>
      ) : (
        <div
          ref={gridRef}
          className="compact-sticker-grid"
          role="group"
          aria-label={i18n('chat.toolDrawerSticker', 'Stickers')}
        >
          {visibleItems.map((item, index) => {
            const label = resolveStickerDisplayLabel(item);
            return (
              <button
                key={item.id}
                ref={(node) => { tileButtonsRef.current[index] = node; }}
                type="button"
                className="compact-sticker-tile"
                data-sticker-id={item.id}
                data-compact-hit-region="true"
                disabled={voiceActive}
                title={label}
                aria-label={i18n('chat.stickerSendAria', 'Send sticker: {{label}}', { label })}
                onMouseDown={event => event.preventDefault()}
                onClick={() => onSelectSticker(item)}
                onKeyDown={event => handleGridKeyDown(index, gridTotal, event)}
              >
                <span className="compact-sticker-thumb-wrap">
                  <img
                    className="compact-sticker-thumb"
                    src={item.url}
                    alt=""
                    draggable={false}
                    loading="lazy"
                  />
                </span>
                <span className="compact-sticker-tile-label">{label}</span>
              </button>
            );
          })}
          <button
            ref={(node) => { tileButtonsRef.current[visibleItems.length] = node; }}
            type="button"
            className="compact-sticker-tile compact-sticker-tile--add"
            data-sticker-action="open-add"
            data-compact-hit-region="true"
            disabled={customCount >= limits.maxStickers}
            aria-label={i18n('chat.stickerAddNewAria', 'Add custom sticker')}
            title={i18n('chat.stickerAddNewAria', 'Add custom sticker')}
            onMouseDown={event => event.preventDefault()}
            onClick={() => onChangeView('add')}
            onKeyDown={event => handleGridKeyDown(visibleItems.length, gridTotal, event)}
          >
            <span className="compact-sticker-add-plus">
              <NekoIcon name="plus" className="compact-sticker-add-icon" />
            </span>
            <span className="compact-sticker-tile-label">{i18n('chat.stickerAddBtn', 'Add')}</span>
          </button>
        </div>
      )}

      {pendingCount > 0 ? (
        <div className="compact-sticker-foot compact-sticker-foot--pending" role="status" aria-live="polite">
          <span className="compact-sticker-pending-text">
            {pendingWaitingSpeech
              ? i18n('chat.stickerQueuedWhileSpeaking', 'Queued until she finishes ({{count}})', {
                count: String(pendingCount),
              })
              : i18n('chat.stickerBurstMerging', 'Merging {{count}} sticker(s)…', {
                count: String(pendingCount),
              })}
          </span>
          {!pendingWaitingSpeech ? (
            <button
              type="button"
              className="nk-btn nk-btn--ghost nk-btn--sm compact-sticker-flush-btn"
              data-compact-hit-region="true"
              data-sticker-action="flush-now"
              onClick={onFlushPendingNow}
            >
              {i18n('chat.stickerSendNow', 'Send now')}
            </button>
          ) : null}
        </div>
      ) : visitActive ? (
        <div className="compact-sticker-foot">
          <span className="compact-sticker-foot-meta">
            {i18n('chat.stickerVisitModeHint', 'Stickers sent here join the visit chat')}
          </span>
        </div>
      ) : null}
    </div>
  );
}
