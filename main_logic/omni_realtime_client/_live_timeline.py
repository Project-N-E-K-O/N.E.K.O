"""Connection-local speech boundaries for the continuous GPT-Live audio clock."""

from collections import deque
from dataclasses import dataclass
from typing import Literal


@dataclass(slots=True)
class VoicedSpan:
    start: int
    end: int
    sequence: int
    first_sequence: int
    voiced_ms: int
    route: tuple[str, str, str] | None
    source_state: Literal["pending", "verified", "disputed"] = "pending"


class SpeechTimeline:
    """Track admitted voiced spans in milliseconds. Never retain audio or transcript text."""

    def __init__(self, quiet_s):
        self.quiet_ms = round(quiet_s * 1000)
        self.spans = deque(maxlen=32)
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
        """A time estimate cannot override the sources recorded at upload."""
        if span is None:
            # Silence can refresh the ingress snapshot, but only a new voiced
            # span can end a disputed batch. Do not consume pending evidence.
            if self.spans and self.spans[-1].source_state == "disputed":
                return False, None
            route = None if captured is Ellipsis else captured
            if any(s.source_state == "pending" and s.route != route for s in self.spans):
                return False, None
            return True, route

        if span.source_state == "disputed":
            return False, None
        if span.source_state == "verified":
            # The snapshot may already belong to the next game. Let the host
            # check the old tail against its original route independently.
            return True, span.route

        # A cough can produce a local span without producing a caption. Check
        # the entire unclaimed prefix even if fresh PCM supplied a snapshot.
        pending = [s for s in self.spans if s.source_state == "pending"]
        prefix = [s for s in pending if s.first_sequence <= span.first_sequence]
        if (captured is not Ellipsis and captured != span.route) or any(
            s.route != span.route for s in prefix
        ):
            for item in pending:
                item.source_state = "disputed"
            return False, None
        for item in prefix:
            item.source_state = "verified"
        return True, span.route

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
