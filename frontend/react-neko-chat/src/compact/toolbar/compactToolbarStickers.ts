// 紧凑聊天条表情包接口与共享状态工具：统一对接 /api/stickers（无末尾斜杠），
// 提供 8 语错误映射、标签长度规则（< 7 字，上限 6 字）以及跨窗口/跨标签页入库刷新通知。
import { i18n } from '../../i18n';
import { toolbarMutationFetch } from './compactToolbarMutation';

export const STICKER_LABEL_MAX_CHARS = 6;
export const STICKER_DESCRIPTION_MAX_CHARS = 200;
export const STICKER_MAX_IMAGE_BYTES = 4 * 1024 * 1024;
export const STICKER_MAX_CLIENT_BATCH = 16;
export const STICKER_BURST_MERGE_MS = 1200;
export const STICKER_ACCEPTED_MIME = 'image/png,image/gif,image/webp,image/jpeg';

const STICKER_SYNC_CHANNEL = 'neko-user-stickers-sync';
const STICKER_SYNC_STORAGE_KEY = 'neko.userStickers.updatedAt';
const STICKER_SYNC_EVENT = 'neko:stickers-updated';
// The local CustomEvent already delivered the update to this window.
const STICKER_SYNC_SOURCE = Math.random().toString(36).slice(2);

export type UserStickerKind = 'builtin' | 'custom';

export type UserStickerItem = {
  id: string;
  kind: UserStickerKind;
  label: string;
  labelKey?: string;
  description: string;
  url: string;
  mime: string;
  width: number;
  height: number;
  animated: boolean;
  hidden: boolean;
  visionStatus?: string;
  createdAt: number;
  updatedAt: number;
};

export type UserStickerLimits = {
  maxStickers: number;
  maxImageBytes: number;
  maxTotalBytes: number;
  maxLabelChars: number;
  maxDescriptionChars: number;
};

export type UserStickerCatalog = {
  degraded: boolean;
  orderAvailable: boolean;
  hiddenBuiltinsAvailable: boolean;
  items: UserStickerItem[];
  order: string[];
  hiddenBuiltins: string[];
  visionAvailable: boolean;
  limits: UserStickerLimits;
};

export type StickerSendDescriptor = {
  id: string;
  url: string;
  label: string;
  description: string;
  animated?: boolean;
};

export const DEFAULT_STICKER_LIMITS: UserStickerLimits = {
  maxStickers: 64,
  maxImageBytes: STICKER_MAX_IMAGE_BYTES,
  maxTotalBytes: 128 * 1024 * 1024,
  maxLabelChars: STICKER_LABEL_MAX_CHARS,
  maxDescriptionChars: STICKER_DESCRIPTION_MAX_CHARS,
};

export class StickerApiError extends Error {
  code: string;
  status: number;

  constructor(code: string, message: string, status = 400) {
    super(message);
    this.name = 'StickerApiError';
    this.code = code;
    this.status = status;
  }
}

export function isUnconfirmedStickerWrite(error: unknown): boolean {
  if (!(error instanceof StickerApiError)) return true;
  if (error.code === 'manifest_corrupted') return false;
  return error.status < 400 || error.status === 408 || error.status >= 500;
}

export function getCurrentUiLanguage(): string {
  if (typeof window === 'undefined') return 'zh-CN';
  const win = window as typeof window & { i18next?: { language?: string } };
  const lang = win.i18next?.language || document.documentElement?.lang || 'zh-CN';
  return String(lang).trim() || 'zh-CN';
}

export function resolveStickerDisplayLabel(item: Pick<UserStickerItem, 'label' | 'labelKey'>): string {
  if (item.labelKey) {
    return i18n(item.labelKey, item.label || '');
  }
  return item.label || '';
}

export function clampStickerLabelDraft(raw: string, maxChars = STICKER_LABEL_MAX_CHARS): string {
  return Array.from(String(raw || '').replace(/[\r\n\t]+/g, ' ')).slice(0, maxChars).join('');
}

// Match the server's control-character cleanup before deciding which fields need vision.
export function trimStickerText(raw: string): string {
  return String(raw || '').replace(/\p{Cc}+/gu, ' ').trim();
}

export function clampStickerLabel(raw: string, maxChars = STICKER_LABEL_MAX_CHARS): string {
  return Array.from(trimStickerText(raw)).slice(0, maxChars).join('');
}

export function clampStickerDescription(raw: string, maxChars = STICKER_DESCRIPTION_MAX_CHARS): string {
  return Array.from(String(raw || '')).slice(0, maxChars).join('');
}

function normalizeStickerWhitespace(raw: string): string {
  return raw.replace(/\p{Cs}/gu, '').replace(/[\p{Cc}\p{White_Space}]+/gu, ' ').replace(/^ | $/g, '');
}

// Mirror prompts_sticker.py for comparisons without rewriting the text while typing.
export function normalizeStickerField(field: 'label' | 'description', raw: string): string {
  const limit = field === 'label' ? STICKER_LABEL_MAX_CHARS : STICKER_DESCRIPTION_MAX_CHARS;
  let text = normalizeStickerWhitespace(raw);
  if (field === 'label') {
    text = text.replace(/^["'“”‘’「」【】\[\]()]+|["'“”‘’「」【】\[\]()]+$/gu, '');
  }
  return Array.from(text).slice(0, limit).join('').replace(/^ +| +$/g, '');
}

export function matchesStickerField(field: 'label' | 'description', draft: string, stored: string): boolean {
  // Removing wrappers twice can strip a literal bracket from a catalog label.
  // Check whitespace-only edits first, then apply the write rules to the draft alone.
  return normalizeStickerWhitespace(draft) === stored || normalizeStickerField(field, draft) === stored;
}

export function formatStickerErrorMessage(code?: string, fallback?: string): string {
  switch (code) {
    case 'image_too_large':
      return i18n('chat.stickerErrImageTooLarge', 'Image exceeds the 4 MB limit');
    case 'unsupported_image_format':
    case 'image_invalid':
    case 'image_empty':
      return i18n('chat.stickerErrUnsupportedFormat', 'Please choose a PNG, GIF, WebP, or JPEG image');
    case 'image_too_large_dimensions':
    case 'image_too_large_pixels':
    case 'animation_too_many_pixels':
      return i18n('chat.stickerErrDimensions', 'Image dimensions are too large');
    case 'gif_too_many_frames':
    case 'animation_too_many_frames':
      return i18n('chat.stickerErrGifTooLong', 'Animated GIF has too many frames');
    case 'sticker_limit_reached':
    case 'too_many_stickers':
      return i18n('chat.stickerErrTooMany', 'Custom sticker limit reached (64)');
    case 'sticker_quota_exceeded':
    case 'storage_quota_exceeded':
      return i18n('chat.stickerErrQuotaExceeded', 'Sticker storage space is full');
    case 'label_empty':
      return i18n('chat.stickerErrLabelEmpty', 'Sticker label cannot be empty');
    case 'sticker_not_found':
      return i18n('chat.stickerErrNotFound', 'Sticker no longer exists');
    case 'manifest_corrupted':
      return i18n('chat.stickerErrManifestCorrupted', 'Sticker library needs recovery before saving');
    case 'maintenance_mode':
      return i18n('chat.stickerErrMaintenance', 'Cloud backup is busy; please try again shortly');
    case 'csrf_validation_failed':
      return i18n('chat.stickerErrVerification', 'Could not verify this request. Please try again.');
    case 'upload_unconfirmed':
      return i18n('chat.stickerSaveUnconfirmed',
        'Could not confirm the save. Check your stickers before retrying to avoid duplicate uploads or image analysis.');
    default:
      return fallback || i18n('chat.stickerErrGeneric', 'Sticker request failed. Please try again');
  }
}

function normalizeStickerItem(raw: unknown): UserStickerItem | null {
  if (!raw || typeof raw !== 'object') return null;
  const rec = raw as Record<string, unknown>;
  const id = typeof rec.id === 'string' ? rec.id.trim() : '';
  const url = typeof rec.url === 'string' ? rec.url.trim() : '';
  if (!id || !url) return null;
  const kind: UserStickerKind = rec.kind === 'builtin' ? 'builtin' : 'custom';
  return {
    id,
    kind,
    label: typeof rec.label === 'string' ? rec.label : '',
    labelKey: typeof rec.labelKey === 'string' && rec.labelKey ? rec.labelKey : undefined,
    description: typeof rec.description === 'string' ? rec.description : '',
    url,
    mime: typeof rec.mime === 'string' ? rec.mime : 'image/png',
    width: typeof rec.width === 'number' && Number.isFinite(rec.width) ? rec.width : 0,
    height: typeof rec.height === 'number' && Number.isFinite(rec.height) ? rec.height : 0,
    animated: Boolean(rec.animated),
    hidden: Boolean(rec.hidden),
    visionStatus: typeof rec.visionStatus === 'string' ? rec.visionStatus : undefined,
    createdAt: typeof rec.createdAt === 'number' && Number.isFinite(rec.createdAt) ? rec.createdAt : 0,
    updatedAt: typeof rec.updatedAt === 'number' && Number.isFinite(rec.updatedAt) ? rec.updatedAt : 0,
  };
}

function normalizeLimits(raw: unknown): UserStickerLimits {
  if (!raw || typeof raw !== 'object') return { ...DEFAULT_STICKER_LIMITS };
  const rec = raw as Record<string, unknown>;
  const pickPos = (key: string, fallback: number) => (
    typeof rec[key] === 'number' && Number.isFinite(rec[key]) && rec[key] > 0 ? rec[key] as number : fallback
  );
  return {
    maxStickers: pickPos('maxStickers', DEFAULT_STICKER_LIMITS.maxStickers),
    maxImageBytes: pickPos('maxImageBytes', DEFAULT_STICKER_LIMITS.maxImageBytes),
    maxTotalBytes: pickPos('maxTotalBytes', DEFAULT_STICKER_LIMITS.maxTotalBytes),
    maxLabelChars: pickPos('maxLabelChars', DEFAULT_STICKER_LIMITS.maxLabelChars),
    maxDescriptionChars: pickPos('maxDescriptionChars', DEFAULT_STICKER_LIMITS.maxDescriptionChars),
  };
}

export function orderStickerItems(parsedItems: UserStickerItem[], order: string[]): UserStickerItem[] {
  const byId = new Map(parsedItems.map(item => [item.id, item] as const));
  const items: UserStickerItem[] = [];
  const seen = new Set<string>();
  for (const sid of order) {
    const found = byId.get(sid);
    if (found && !seen.has(sid)) {
      items.push(found);
      seen.add(sid);
    }
  }
  for (const item of parsedItems) {
    if (!seen.has(item.id)) {
      items.push(item);
      seen.add(item.id);
    }
  }
  return items;
}

function normalizeCatalogPayload(data: Record<string, unknown>): UserStickerCatalog {
  const rawItems = Array.isArray(data.items) ? data.items : [];
  const parsedItems = rawItems.map(normalizeStickerItem).filter((item): item is UserStickerItem => item !== null);
  const order = Array.isArray(data.order)
    ? data.order.filter((sid): sid is string => typeof sid === 'string' && sid.length > 0)
    : parsedItems.map(item => item.id);
  const hiddenBuiltins = Array.isArray(data.hiddenBuiltins)
    ? data.hiddenBuiltins.filter((sid): sid is string => typeof sid === 'string' && sid.length > 0)
    : parsedItems.filter(item => item.kind === 'builtin' && item.hidden).map(item => item.id);
  const degraded = data.degraded === true;
  const items = orderStickerItems(parsedItems, order);
  for (const item of items) {
    if (item.kind === 'builtin') item.hidden = hiddenBuiltins.includes(item.id);
  }
  return {
    degraded,
    // Older servers do not distinguish partial reads from default preferences.
    orderAvailable: !degraded || (data.orderAvailable === true && Array.isArray(data.order)),
    hiddenBuiltinsAvailable: !degraded || (data.hiddenBuiltinsAvailable === true && Array.isArray(data.hiddenBuiltins)),
    items,
    order,
    hiddenBuiltins,
    visionAvailable: Boolean(data.visionAvailable),
    limits: normalizeLimits(data.limits),
  };
}

async function parseJsonResponse(response: Response): Promise<Record<string, unknown>> {
  let payload: Record<string, unknown> | null = null;
  try {
    const parsed = await response.json();
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      payload = parsed as Record<string, unknown>;
    }
  } catch {
    payload = null;
  }
  if (!response.ok) {
    const code = typeof payload?.error_code === 'string'
      ? payload.error_code
      : (response.status === 413 ? 'image_too_large' : (response.status === 409 ? 'maintenance_mode' : 'request_failed'));
    const fallback = typeof payload?.error === 'string' ? payload.error : undefined;
    throw new StickerApiError(code, formatStickerErrorMessage(code, fallback), response.status);
  }
  if (!payload || payload.ok === false) {
    const code = typeof payload?.error_code === 'string' ? payload.error_code : 'invalid_response';
    const fallback = typeof payload?.error === 'string' ? payload.error : undefined;
    throw new StickerApiError(code, formatStickerErrorMessage(code, fallback), response.status);
  }
  return payload;
}

export async function fetchStickerCatalog(language?: string, signal?: AbortSignal): Promise<UserStickerCatalog> {
  const lang = language || getCurrentUiLanguage();
  const query = lang ? `?language=${encodeURIComponent(lang)}` : '';
  const response = await fetch(`/api/stickers${query}`, {
    method: 'GET',
    credentials: 'same-origin',
    signal,
  });
  const payload = await parseJsonResponse(response);
  if (!Array.isArray(payload.items)) {
    throw new StickerApiError('invalid_response', formatStickerErrorMessage('invalid_response'), response.status);
  }
  return normalizeCatalogPayload(payload);
}

export async function uploadUserSticker(
  file: Blob,
  options: {
    filename?: string;
    label?: string;
    description?: string;
    autoDescribe?: boolean;
    language?: string;
  } = {},
): Promise<{ item: UserStickerItem; visionStatus: string }> {
  const form = new FormData();
  const name = options.filename || (file instanceof File && file.name ? file.name : 'sticker.png');
  form.append('file', file, name);
  const cleanLabel = options.label ? clampStickerLabel(options.label) : '';
  const cleanDesc = options.description ? trimStickerText(options.description) : '';
  if (cleanLabel) form.append('label', cleanLabel);
  if (cleanDesc) form.append('description', cleanDesc);
  form.append('auto_describe', options.autoDescribe === false ? 'false' : 'true');
  form.append('language', options.language || getCurrentUiLanguage());

  try {
    const response = await toolbarMutationFetch('/api/stickers', {
      method: 'POST',
      timeoutMs: 45_000,
      credentials: 'same-origin',
      body: form,
    });
    const payload = await parseJsonResponse(response);
    const item = normalizeStickerItem(payload.item);
    if (payload.ok !== true || !item) {
      throw new StickerApiError('invalid_response', formatStickerErrorMessage('invalid_response'), response.status);
    }
    notifyStickersCatalogUpdated();
    return {
      item,
      visionStatus: typeof payload.visionStatus === 'string' ? payload.visionStatus : (item.visionStatus || 'manual'),
    };
  } catch (error) {
    if (!isUnconfirmedStickerWrite(error)) throw error;
    // Creating another sticker could repeat external analysis. Only refresh the list.
    notifyStickersCatalogUpdated();
    throw new StickerApiError('upload_unconfirmed', formatStickerErrorMessage('upload_unconfirmed'),
      error instanceof StickerApiError ? error.status : 0);
  }
}

export async function updateUserSticker(
  stickerId: string,
  patch: { label?: string; description?: string },
  beforeSend?: () => void,
): Promise<UserStickerItem> {
  const body: Record<string, string> = {};
  if (typeof patch.label === 'string') body.label = clampStickerLabel(patch.label);
  if (typeof patch.description === 'string') body.description = trimStickerText(patch.description);
  const response = await toolbarMutationFetch(`/api/stickers/${encodeURIComponent(stickerId)}`, {
    method: 'PATCH',
    beforeSend,
    // Another window may have changed the same field while the token expired.
    onCsrfFailure: 'refresh-only',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const payload = await parseJsonResponse(response);
  const item = normalizeStickerItem(payload.item);
  if (!item) {
    throw new StickerApiError('invalid_response', formatStickerErrorMessage('invalid_response'), response.status);
  }
  notifyStickersCatalogUpdated();
  return item;
}

export async function deleteUserSticker(stickerId: string, beforeSend?: () => void): Promise<string> {
  const response = await toolbarMutationFetch(`/api/stickers/${encodeURIComponent(stickerId)}`, {
    method: 'DELETE',
    beforeSend,
    credentials: 'same-origin',
  });
  const payload = await parseJsonResponse(response);
  if (payload.ok !== true || payload.deletedId !== stickerId) {
    throw new StickerApiError('invalid_response', formatStickerErrorMessage('invalid_response'), response.status);
  }
  notifyStickersCatalogUpdated();
  return stickerId;
}

export async function updateUserStickerPreferences(patch: {
  order?: string[];
  hiddenBuiltins?: string[];
  language?: string;
}, beforeSend?: () => void): Promise<UserStickerCatalog> {
  const body: Record<string, unknown> = {
    language: patch.language || getCurrentUiLanguage(),
  };
  if (Array.isArray(patch.order)) body.order = patch.order;
  if (Array.isArray(patch.hiddenBuiltins)) body.hiddenBuiltins = patch.hiddenBuiltins;
  const response = await toolbarMutationFetch('/api/stickers/order', {
    method: 'PUT',
    beforeSend,
    // A full list can go stale while another window updates its preferences.
    onCsrfFailure: 'refresh-only',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const payload = await parseJsonResponse(response);
  if (!Array.isArray(payload.items)) {
    throw new StickerApiError('invalid_response', formatStickerErrorMessage('invalid_response'), response.status);
  }
  notifyStickersCatalogUpdated();
  return normalizeCatalogPayload(payload);
}

export function notifyStickersCatalogUpdated(): void {
  if (typeof window === 'undefined') return;
  try {
    window.dispatchEvent(new CustomEvent(STICKER_SYNC_EVENT));
  } catch {
    // ignore
  }
  try {
    if (typeof BroadcastChannel !== 'undefined') {
      const channel = new BroadcastChannel(STICKER_SYNC_CHANNEL);
      channel.postMessage({ type: 'updated', ts: Date.now(), source: STICKER_SYNC_SOURCE });
      channel.close();
    }
  } catch {
    // ignore
  }
  try {
    window.localStorage?.setItem(STICKER_SYNC_STORAGE_KEY, String(Date.now()));
  } catch {
    // ignore
  }
}

export function subscribeStickersCatalogUpdated(onUpdate: () => void): () => void {
  if (typeof window === 'undefined') return () => undefined;
  const handleEvent = () => onUpdate();
  const handleStorage = (event: StorageEvent) => {
    if (event.key === STICKER_SYNC_STORAGE_KEY) onUpdate();
  };
  window.addEventListener(STICKER_SYNC_EVENT, handleEvent);
  window.addEventListener('storage', handleStorage);
  let channel: BroadcastChannel | null = null;
  try {
    if (typeof BroadcastChannel !== 'undefined') {
      channel = new BroadcastChannel(STICKER_SYNC_CHANNEL);
      channel.onmessage = event => {
        if (event.data?.source !== STICKER_SYNC_SOURCE) onUpdate();
      };
    }
  } catch {
    channel = null;
  }
  return () => {
    window.removeEventListener(STICKER_SYNC_EVENT, handleEvent);
    window.removeEventListener('storage', handleStorage);
    try {
      channel?.close();
    } catch {
      // ignore
    }
  };
}
