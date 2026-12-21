// Wire shapes shared by the proactive response, recommendation UI and music dispatcher.
// Bindings are optional for legacy backends and for evidence captured before registration.
export interface FeedbackBinding {
    owner_key: string;
    account_incarnation?: string;
    clear_generation?: number;
    registration_id?: string;
    registration_version?: number;
    binding_revision?: number;
}

export interface OfferContext {
    owner_key: string;
    offer_id: string;
    origin_context?: Partial<FeedbackBinding>;
}

export interface CaptureContext extends Partial<FeedbackBinding> {
    version: 'desktop-feedback-capture-v2';
    capture: { clock_session_id: string; tick_ms?: number; anchor_id?: string };
    time_proof?: { anchor_token: string; send_tick_ms: number; receive_tick_ms: number };
}

export type PlaybackState = 'playing' | 'paused' | 'stopped' | 'ended' | 'failed';
export type CardDecision = 'accepted' | 'skipped';
export type CardState = 'pending' | 'saving' | 'unavailable' | CardDecision | PlaybackState;
export interface PlaybackEvidence {
    playback_id?: string;
    listened_seconds?: number;
    position_seconds?: number;
    reason?: string;
    offer_context?: OfferContext;
    measurement?: {
        version: 'playback_elapsed_observed_v2';
        epoch_id: string;
        range_start_ms: number;
        range_end_ms: number;
        origin_context: CaptureContext;
    };
}

interface Offer {
    id: string;
    state?: CardState;
    expires_at?: number;
    offer_context?: OfferContext;
}

export interface MusicOffer extends Offer {
    track: { name: string; artist: string; url: string; cover: string };
}
export interface ContentOffer extends Offer {
    category: 'news' | 'community' | 'video' | 'personal' | 'meme' | 'vision'
        | 'window' | 'web' | 'work_break' | 'anti_slack';
    content: { title: string; source: string; url: string };
}

export interface MusicRecommendations {
    offer(recommendation: MusicOffer, turnId?: string): boolean;
    hasPending(): boolean;
    recordPlayback(id: string, state: PlaybackState | 'measurement', fields: PlaybackEvidence): void;
}
export interface ContentRecommendations {
    offer(recommendation: ContentOffer, turnId?: string): boolean;
    captureOfferContext(): (kind?: 'music') => boolean;
}
