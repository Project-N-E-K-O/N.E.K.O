import { expectTypeOf, test } from 'vitest';
import type { WsEventType, WsFrame as WireFrame } from '@neko/shared-contracts/ws-events';
import type { createChatStreamHandlers } from './handlers/chat-stream';
import type { createVoiceAndAudioHandlers } from './handlers/voice-and-audio';
import type { createSystemTurnHandlers } from './handlers/system-turn';
import type { WsFrame, WsHandlers } from './types';

// Inspect the actual factory methods inferred by "satisfies WsHandlers".
// Testing the generated protocol alone would miss an untyped consumer.
type Audio = Parameters<ReturnType<typeof createVoiceAndAudioHandlers>['audio_chunk']>[0];
type Chat = Parameters<ReturnType<typeof createChatStreamHandlers>['gemini_response']>[0];
type Turn = Parameters<ReturnType<typeof createSystemTurnHandlers>['system']>[0];

test('known handlers accept their own wire keys and type their optional extensions', () => {
    expectTypeOf<keyof WsHandlers>().toEqualTypeOf<WsEventType>();
    expectTypeOf<WsFrame['type']>().toEqualTypeOf<WsEventType>();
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
