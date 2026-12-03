import { useRecommendationExposure } from './useRecommendationExposure';
import { isDirectScreenObservation, type ChatMessage, type MessageAction, type MessageBlock } from './message-schema';

export type ScreenObservation = { message: ChatMessage; block: Extract<MessageBlock, { type: 'proactive_recommendation' }> };

// A message list is re-rendered on every streamed token, and each anchored
// bubble used to rescan the entire list (``flatMap`` over every message and
// every block) to find its own turn's observations. One pass builds every turn
// at once, so a token costs O(messages) instead of O(anchors × messages).
export type ScreenObservationIndex = {
  // Turns that carry at least one direct screen observation.
  turns: Set<string>;
  // What each turn's markers show; only changes when the observations change.
  signatures: Map<string, string>;
  observationsByTurn: Map<string, ScreenObservation[]>;
};

function findScreenObservations(messages: ChatMessage[], turnId?: string): ScreenObservation[] {
  if (!turnId) return [];
  return messages.flatMap(message => message.turnId === turnId
    ? message.blocks.flatMap(block => block.type === 'proactive_recommendation' && isDirectScreenObservation(block)
      ? [{ message, block }] : [])
    : []);
}

export function indexScreenObservations(messages: ChatMessage[], turnIds?: ReadonlySet<string>): ScreenObservationIndex {
  const observationsByTurn = new Map<string, ScreenObservation[]>();
  if (turnIds?.size === 0) return { turns: new Set(), signatures: new Map(), observationsByTurn };
  for (const message of messages) {
    const turnId = message.turnId;
    if (!turnId || (turnIds && !turnIds.has(turnId))) continue;
    for (const block of message.blocks) {
      if (block.type !== 'proactive_recommendation' || !isDirectScreenObservation(block)) continue;
      const existing = observationsByTurn.get(turnId);
      if (existing) existing.push({ message, block });
      else observationsByTurn.set(turnId, [{ message, block }]);
    }
  }
  const signatures = new Map<string, string>();
  for (const [turnId, observations] of observationsByTurn) {
    signatures.set(turnId, observations
      .map(observation => `${observation.message.id}:${observation.block.recommendationId}`)
      .join('|'));
  }
  return { turns: new Set(observationsByTurn.keys()), signatures, observationsByTurn };
}

// The observation card used to sit right after its turn's spoken line, so the
// last visible assistant bubble of that turn is where it is now seen.
export function getScreenObservationAnchorIds(visibleMessages: ChatMessage[], allMessages: ChatMessage[]): Set<string> {
  return screenObservationAnchorIdsFromIndex(visibleMessages, indexScreenObservations(allMessages));
}

export function screenObservationAnchorIdsFromIndex(
  visibleMessages: ChatMessage[],
  index: ScreenObservationIndex,
): Set<string> {
  if (index.turns.size === 0) return new Set<string>();
  const anchors = new Map<string, string>();
  for (const message of visibleMessages) {
    if (message.role === 'assistant' && message.turnId && index.turns.has(message.turnId)) {
      anchors.set(message.turnId, message.id);
    }
  }
  return new Set(anchors.values());
}

// Identifies what a turn's exposure markers actually show, so the list can keep
// reusing the same element (and therefore the same bubble prop) while a reply
// streams without observations. Only changes when the observations change.
export function getScreenObservationSignature(messages: ChatMessage[], turnId?: string): string {
  return findScreenObservations(messages, turnId)
    .map(observation => `${observation.message.id}:${observation.block.recommendationId}`)
    .join('|');
}

function ExposureMarker({ observation, interactive, onAction }: {
  observation: ScreenObservation; interactive: boolean;
  onAction?: (message: ChatMessage, action: MessageAction) => void;
}) {
  const root = useRecommendationExposure<HTMLSpanElement>(observation.message, observation.block.recommendationId,
    interactive, 'proactive_recommendation_shown', onAction);
  return <span ref={root} className="screen-observation-exposure" aria-hidden="true"
    data-recommendation-id={observation.block.recommendationId} />;
}

export default function ScreenObservationExposure({ messages, turnId, observations: providedObservations, interactive = true, onAction }: {
  messages?: ChatMessage[]; turnId?: string; observations?: ScreenObservation[]; interactive?: boolean;
  onAction?: (message: ChatMessage, action: MessageAction) => void;
}) {
  // Callers that already indexed the list pass their slice in; the fallback
  // keeps the standalone usages (compact previews, export panel) unchanged.
  const observations = providedObservations ?? (messages && findScreenObservations(messages, turnId));
  if (!observations?.length) return null;
  return <>{observations.map(observation => <ExposureMarker key={observation.block.recommendationId}
    observation={observation} interactive={interactive} onAction={onAction} />)}</>;
}
