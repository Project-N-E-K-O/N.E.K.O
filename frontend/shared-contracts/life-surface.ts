/** One role's view of the ledger. All changes use the revision rendered by the caller. */
export type LifeAction =
  | { op: 'sync' | 'show_work' | 'show_book' | 'show_reserved' | 'show_named' | 'displayed' | 'enable' | 'disable'
      | 'leisure' | 'choose_cover' | 'choose_journal' | 'postpone'
      | 'reserve' | 'reschedule' | 'cancel' | 'compare' | 'review' | 'restore' }
  | { op: 'work'; work_request?: string }
  | { op: 'opened'; request_id: string }
  | { op: 'feedback'; work_key: string; value: Direction | 'clear' }
  | ({ op: 'show_source'; memory_request: string } & (
      | { album?: never; work_key?: string; article_key?: never }
      | { album: 'first' | 'last'; work_key?: never; article_key?: never }
      | { album: 'prev' | 'next' | 'related'; article_key: string; work_key?: never }
    ))
  | { op: 'archive'; archive_request: string }
  | { op: 'archive'; archive_request: string; archive_key: string; direction: 'older' | 'newer' }
  | { op: 'show_archive'; archive_request: string; archive_key: string }
  | { op: 'choose'; choice: 0 | 1 };

type Direction = 'encourage' | 'redirect';
type WorkKind = 'cover' | 'journal';

/** Sent once to the open panel, never part of the cached studio snapshot. */
export type LifeMemoryArticle = {
  /** A located but unreadable page carries navigation information only. */
  kind: 'unavailable';
  key: string;
  position: number;
  total: number;
} | {
  title: string;
  created: string;
  /** Older servers only send the linked story and its original cover. */
  kind?: WorkKind;
  text?: string;
  image?: string;
  source_title?: string;
  original_title?: string;
  source_image?: string;
  /** A page handle, never a persistent work ID. Position 1 is the earliest entry. */
  key?: string;
  position?: number;
  total?: number;
  related_title?: string;
};

export interface LifePlan {
  next: 'cover_layout' | 'journal' | 'name_together';
  naming_day: string;
  status: 'local' | 'available' | 'pending' | 'ready';
  cover_needed_s: number;
  journal_needed_s: number;
  advice?: {
    judgment: string;
    suggestion: string;
    tradeoff: string;
    conditions: string;
    uncertainty: string;
    ask_user: string;
  } | null;
}

export interface LifeSnapshot {
  type: 'life_surface';
  lanlan_name: string;
  revision: string;
  mode: 'work' | 'leisure' | 'game' | null;
  working: boolean;
  /** Opening a draft can outlive the mode change. A settled snapshot stands on its own. */
  opening?: 'pending' | 'failed';
  work: {
    key: string;
    kind: WorkKind;
    stage: number;
    complete: boolean;
    title: string;
    /** Absent when feedback is unavailable. Null means no direction was chosen. */
    feedback?: Direction | null;
    /** The confirmed cover title when this story was started. */
    source_title?: string;
  } | null;
  activity?: {
    state: 'creating' | 'resting' | 'switched' | 'shelved' | null;
    next: WorkKind | 'rest' | null;
    resumable: WorkKind[];
    mood?: 'steady' | 'hopeful' | 'discouraged' | 'tired' | null;
    reason?: 'requested' | 'commitment' | 'continue' | 'interest' | 'practice' | 'feedback' | 'disposition'
      | 'variety' | 'fatigue' | 'try_another' | 'set_aside' | 'fresh_start' | 'checkpoint' | 'naming_due' | 'finished' | null;
  } | null;
  discover: boolean;
  creation_enabled?: boolean | null;
  creation_locked?: boolean;
  reserved_title: string | null;
  reserved_for: string | null;
  can_reserve: boolean;
  can_reschedule: boolean;
  can_postpone: boolean;
  can_compare: boolean;
  can_browse_archive?: boolean;
  can_read_memory?: boolean;
  can_browse_album?: boolean;
  /** An open album may keep its current page across this progress update only. */
  album_continues?: boolean;
  memory_request?: string;
  archive_request?: string;
  /** Only returned on an explicit page read, independent of the active work. */
  archive?: {
    key: string;
    title: string;
    kind: WorkKind;
    stage: number;
    created: string;
    seconds: number;
    position: number;
    has_prev: boolean;
    has_next: boolean;
  } | null;
  choices: [string, string] | null;
  latest_alias: string | null;
  latest_title: string | null;
  plan: LifePlan | null;
  op?: LifeAction['op'];
  work_request?: string;
  result?: 'ok' | 'stale' | 'unavailable';
  request_id?: string;
}
