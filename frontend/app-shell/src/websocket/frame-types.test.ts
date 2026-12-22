import { expectTypeOf, test } from 'vitest';
import type { WsEventType, WsFrame as WireFrame } from '@neko/shared-contracts/ws-events';
import type { createAgentTasksHandlers } from './handlers/agent-tasks';
import type { createChatStreamHandlers } from './handlers/chat-stream';
import type { createVoiceAndAudioHandlers } from './handlers/voice-and-audio';
import type { createSystemTurnHandlers } from './handlers/system-turn';
import type { WsFrame, WsHandlers } from './types';
import type { AvatarRecord } from '../chat/avatar-contracts';

test('avatar tokens and numeric settings revisions stay distinct on the wire', () => {
    type Avatar = WsFrame<'chat_avatar_changed'>;
    type Settings = WsFrame<'conversation_settings_changed'>;
    expectTypeOf<Avatar['revision']>().toEqualTypeOf<AvatarRecord['revision']>();
    expectTypeOf<Settings['revision']>().toEqualTypeOf<number>();
    const avatar: Avatar = { type: 'chat_avatar_changed', character_uid: 'u', revision: 'f6b3' };
    const settings: Settings = { type: 'conversation_settings_changed', changed_keys: [], revision: 7 };
    // @ts-expect-error Avatar revisions are opaque tokens, not counters.
    avatar.revision = settings.revision;
    // @ts-expect-error A chat avatar token cannot order settings changes.
    settings.revision = avatar.revision;
});

// Inspect the actual factory methods inferred by "satisfies WsHandlers".
// Testing the generated protocol alone would miss an untyped consumer.
type Notification = Parameters<ReturnType<typeof createAgentTasksHandlers>['agent_notification']>[0];
type Audio = Parameters<ReturnType<typeof createVoiceAndAudioHandlers>['audio_chunk']>[0];
type Chat = Parameters<ReturnType<typeof createChatStreamHandlers>['assistant_response']>[0];
type Turn = Parameters<ReturnType<typeof createSystemTurnHandlers>['system']>[0];

test('known handlers accept their own wire keys and type their optional extensions', () => {
    expectTypeOf<keyof WsHandlers>().toEqualTypeOf<WsEventType>();
    expectTypeOf<WsFrame['type']>().toEqualTypeOf<WsEventType>();
    expectTypeOf<Notification['hud_notice']>().toEqualTypeOf<
        { kind: 'plugin' | 'system'; id: string; name: string } | undefined
    >();
    expectTypeOf<'hud_notice'>().not.toExtend<keyof Chat>();
    expectTypeOf<Audio['type']>().toEqualTypeOf<'audio_chunk'>();
    expectTypeOf<Audio['speech_id']>().toEqualTypeOf<string | null>();
    expectTypeOf<Audio['playback_gain']>().toEqualTypeOf<number | undefined>();
    expectTypeOf<Chat['text']>().toEqualTypeOf<string>();
    expectTypeOf<Chat['isNewMessage']>().toEqualTypeOf<boolean>();
    expectTypeOf<Turn['data']>().toEqualTypeOf<string>();
    expectTypeOf<{ type: 'audio_chunk' }>().not.toExtend<Audio>();
    expectTypeOf<'speech_id_misspelling'>().not.toExtend<keyof Audio>();
    expectTypeOf<'playback_gain'>().not.toExtend<keyof Chat>();
    expectTypeOf<'isNewMessage'>().not.toExtend<keyof Turn>();
    expectTypeOf<Audio>().toExtend<WireFrame<'audio_chunk'>>();
});
