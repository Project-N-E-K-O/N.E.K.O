import { afterEach, describe, expect, it } from 'vitest';
import en from '../../../static/locales/en.json';
import es from '../../../static/locales/es.json';
import ja from '../../../static/locales/ja.json';
import ko from '../../../static/locales/ko.json';
import pt from '../../../static/locales/pt.json';
import ru from '../../../static/locales/ru.json';
import zhCN from '../../../static/locales/zh-CN.json';
import zhTW from '../../../static/locales/zh-TW.json';
import { i18n } from './i18n';

const LOCALES = {
  'zh-CN': zhCN,
  'zh-TW': zhTW,
  en,
  ja,
  ko,
  ru,
  es,
  pt,
} as const;

describe('react-neko-chat i18n locale keys (C12-001)', () => {
  const originalWindowT = (globalThis as { window?: { t?: (key: string) => string } }).window?.t;

  function setTestLocale(payload: (typeof LOCALES)[keyof typeof LOCALES]) {
    (window as unknown as { t: (key: string) => string }).t = (key) => {
      const resolved = key.split('.').reduce<unknown>(
        (acc, part) => (acc && typeof acc === 'object' ? (acc as Record<string, unknown>)[part] : undefined),
        payload,
      );
      return typeof resolved === 'string' ? resolved : key;
    };
  }

  afterEach(() => {
    if (typeof window !== 'undefined') {
      if (originalWindowT === undefined) {
        delete (window as { t?: unknown }).t;
      } else {
        (window as { t?: unknown }).t = originalWindowT;
      }
    }
  });

  it('defines chat.composerOverflowMenu and chat.exportActionFailed across all 8 locales and resolves via i18n()', () => {
    for (const [lang, payload] of Object.entries(LOCALES)) {
      const chat = (payload as { chat: Record<string, string> }).chat;
      expect(typeof chat.composerOverflowMenu, `${lang} chat.composerOverflowMenu`).toBe('string');
      expect(chat.composerOverflowMenu.trim().length, `${lang} chat.composerOverflowMenu`).toBeGreaterThan(0);
      expect(typeof chat.exportActionFailed, `${lang} chat.exportActionFailed`).toBe('string');
      expect(chat.exportActionFailed.trim().length, `${lang} chat.exportActionFailed`).toBeGreaterThan(0);

      setTestLocale(payload);
      expect(i18n('chat.composerOverflowMenu', '更多工具')).toBe(chat.composerOverflowMenu);
      expect(i18n('chat.exportActionFailed', 'Export failed. Please try again.')).toBe(chat.exportActionFailed);
    }
  });

  it.each(Object.entries(LOCALES))('%s distinguishes creative choices, moods and feedback', (lang, payload) => {
    setTestLocale(payload);
    for (const keys of [
      ['working', 'resting', 'switched', 'shelved'],
      ['nextCover', 'nextJournal', 'nextRest'],
      ['resumeCover', 'resumeJournal', 'viewDraft'],
      ['archivedDraft', 'archiveEmpty', 'viewOnly', 'ready'],
      ['archiveOlder', 'archiveNewer', 'backToDesk'],
      ['book', 'afternoonsLabel', 'afternoons', 'afternoonsEmpty', 'pageUnavailable', 'unavailable'],
      ['firstPage', 'previousPage', 'nextPage', 'lastPage', 'previousStory'],
      ['currentDraft', 'soloStory', 'continuation', 'sharedName'],
      ['inspiration', 'viewSource', 'backToStory', 'backToDesk'],
      ['feedback', 'encourage', 'redirect', 'undoFeedback'],
      ['moodSteady', 'moodHopeful', 'moodDiscouraged', 'moodTired'],
      ['reasonRequested', 'reasonCommitment', 'reasonContinue', 'reasonInterest', 'reasonPractice',
        'reasonFeedback', 'reasonDisposition', 'reasonVariety', 'reasonFatigue', 'reasonTryAnother',
        'reasonSetAside', 'reasonFreshStart', 'reasonCheckpoint', 'reasonNamingDue', 'reasonFinished'],
    ]) {
      const texts = keys.map(key => i18n(`lifeSurface.${key}`, '').trim());
      expect(texts, `${lang} ${keys.join(', ')}`).not.toContain('');
      expect(new Set(texts).size, `${lang} ${keys.join(', ')}`).toBe(keys.length);
    }
  });

  it.each(Object.entries(LOCALES))('%s renders both numbers in the album page label', (_, payload) => {
    setTestLocale(payload);
    const position = i18n('lifeSurface.readingPosition', '', { current: '3', total: '17' });
    expect(position).toContain('3');
    expect(position).toContain('17');
    expect(position).not.toMatch(/[{}]/);
  });

  it.each(Object.entries(LOCALES))('%s distinguishes drafts and finished work and renders progress', (lang, payload) => {
    setTestLocale(payload);
    const labels = payload.lifeSurface;
    for (const [key, label] of Object.entries(labels)) {
      expect(label.trim(), `${lang} lifeSurface.${key}`).not.toBe('');
    }
    const preparing = i18n('lifeSurface.preparing', '').trim();
    expect(preparing).not.toBe('');
    expect(new Set([preparing, labels.working, labels.paused, labels.ready]).size).toBe(4);
    expect(labels.originalName).not.toBe(labels.sharedName);
    expect(labels.postpone).not.toBe(labels.tomorrow);

    for (const [key, field, value] of [
      ['stage', 'stage', '2'], ['remaining', 'minutes', '15'], ['adviceTiming', 'seconds', '120'],
      ['archiveDate', 'date', '2026-12-29'], ['archiveTime', 'duration', '00:00:47'], ['archiveNumber', 'number', '3'],
    ] as const) {
      expect(labels[key]).toContain(`{{${field}}}`);
      const text = i18n(`lifeSurface.${key}`, '', { [field]: value });
      expect(text).toContain(value);
      expect(text).not.toMatch(/[{}]/);
    }
  });
});
