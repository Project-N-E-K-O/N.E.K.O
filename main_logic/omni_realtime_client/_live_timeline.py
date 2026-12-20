"""Connection-local speech boundaries for the continuous GPT-Live audio clock."""

from collections import deque
from dataclasses import dataclass


@dataclass(slots=True)
class VoicedSpan:
    start: int
    end: int
    sequence: int
    first_sequence: int
    voiced_ms: int
    route: tuple[str, str, str] | None
    verified: bool = False


class SpeechTimeline:
    """Track admitted voiced spans in milliseconds. Never retain audio or transcript text."""

    def __init__(self, quiet_s):
        self.quiet_ms = round(quiet_s * 1000)
        self.spans = deque(maxlen=32)
        self.claimed_through = 0
        self.disputed_through = 0
        self.output_samples = 0
        self.caption_sample = 0

    def sent(self, start, end, sequence, route):
        if not self.spans or start - self.spans[-1].end >= self.quiet_ms:
            self.spans.append(VoicedSpan(start, end, sequence, sequence, end - start, route))
        else:
            self.spans[-1].end = end
            self.spans[-1].sequence = sequence
            self.spans[-1].voiced_ms += end - start

    @property
    def voiced_ms(self):
        return self.spans[-1].voiced_ms if self.spans else 0

    def newer_speech(self, sequence, voiced_ms, sustain_s):
        # The committed turn can end mid-span. Only subtract its prefix in
        # that same span. Gaps and earlier bursts do not count as new speech.
        for span in reversed(self.spans):
            if span.sequence <= sequence:
                break
            prefix = voiced_ms if span.first_sequence <= sequence else 0
            if span.voiced_ms - prefix >= sustain_s * 1000:
                return True
        return False

    def at(self, start, end):
        # Prefer the most recent local burst overlapping this caption range.
        for span in reversed(self.spans):
            if span.end < start:
                break
            if span.start <= end:
                return span
        return None

    def claim_route(self, span, captured):
        """Keep source evidence in upload order. Timing can veto but never grant a route."""
        if span is None:
            return True, None if captured is Ellipsis else captured
        if span.first_sequence <= self.disputed_through:
            return False, None
        if captured is Ellipsis:
            # Verification belongs to this recording, not to the latest
            # sequence number. More PCM or a later span can move that cursor.
            if span.verified:
                return True, span.route
            # A split consumed the shared ingress snapshot. Only the next
            # unused recorded onset can supply another independent owner.
            pending = next((s for s in self.spans if s.first_sequence > self.claimed_through), None)
            if pending is not span:
                return False, None
            captured = pending.route
        if captured != span.route:
            # Consuming the ingress snapshot must not erase a conflict. No
            # remaining fragment of this batch can prove a successor route.
            self.disputed_through = self.claimed_through = self.spans[-1].sequence
            return False, None
        span.verified = True
        self.claimed_through = max(self.claimed_through, span.sequence)
        return True, captured

    def separates(self, parts, start, end):
        # Overlap is an estimate, not clock synchronization. Require distinct
        # matching uplink spans for both captions; arrival gaps alone never split.
        if not parts or type(start) is not int or type(end) is not int or start > end:
            return False
        previous_end = max(t for _, t, _ in parts)
        if start <= previous_end:
            return False
        previous = self.at(min(t for t, _, _ in parts), previous_end)
        current = self.at(start, end)
        return previous is not None and current is not None and current.start > previous.end

    def waiting_for_media(self, parts):
        if not parts:
            return False
        end = max(t for _, t, _ in parts)
        start = min(t for t, _, _ in parts)
        span = self.at(start, end)
        # A caption timestamp is on the server clock, which can be ahead
        # of the locally sent speech (model startup, queued uplink). Do not
        # infer silence until the continuous output has caught up to it.
        # Only use that clock after seeing at least a full audio frame.
        if self.output_samples >= 2400:
            # Compare durations, not absolute origins. Startup can put the
            # first provider caption well after the local onset.
            boundary = max(end, start + span.end - span.start) if span else end
            # Captions can trail the audio that has already arrived. Count
            # quiet media only after the latest of those two positions.
            cursor = max(boundary * 24, self.caption_sample)
            return self.output_samples - cursor < self.quiet_ms * 24
        # No usable downlink yet. An unfinished local span is still evidence
        # that more words can be coming. Allow one frame of resampler slack.
        return span is not None and end + 100 < span.end
