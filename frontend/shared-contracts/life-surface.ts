/** One role's view of the ledger. All changes use the revision rendered by the caller. */
export type LifeAction =
  | { op: 'sync' | 'show_work' | 'show_book' | 'show_reserved' | 'show_named' | 'displayed' | 'enable' | 'disable'
      | 'leisure' | 'choose_cover' | 'choose_journal' | 'postpone'
      | 'reserve' | 'reschedule' | 'cancel' | 'compare' | 'review' | 'restore' }
  | { op: 'work'; work_request?: string }
  | { op: 'opened'; request_id: string }
  | { op: 'choose'; choice: 0 | 1 };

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
  work: { key: string; kind: 'cover' | 'journal'; stage: number; complete: boolean; title: string } | null;
  discover: boolean;
  creation_enabled?: boolean | null;
  creation_locked?: boolean;
  reserved_title: string | null;
  reserved_for: string | null;
  can_reserve: boolean;
  can_reschedule: boolean;
  can_postpone: boolean;
  can_compare: boolean;
  choices: [string, string] | null;
  latest_alias: string | null;
  latest_title: string | null;
  plan: LifePlan | null;
  op?: LifeAction['op'];
  work_request?: string;
  result?: 'ok' | 'stale' | 'unavailable';
  request_id?: string;
}
