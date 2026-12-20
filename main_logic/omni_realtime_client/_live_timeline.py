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
    source_generation: int
    source_state: Literal["pending", "verified", "disputed"] = "pending"


class SpeechTimeline:
    """Track admitted voiced spans in milliseconds. Never retain audio or transcript text."""

    def __init__(self, quiet_s):
        self.quiet_ms = round(quiet_s * 1000)
        self.spans = deque(maxlen=32)
        self._source = Ellipsis
        self._source_generation = 0
        self.output_samples = 0
        self.caption_sample = 0

    def sent(self, start, end, sequence, route, *, loud=True):
        # None (ordinary chat) may occur both before and after a game.
        # Observe even quiet frames so returning to it cannot revive old proof.
        if self._source is not Ellipsis and self._source != route:
            self._source_generation += 1
        self._source = route
        if not loud:
            return
        if not self.spans or start - self.spans[-1].end >= self.quiet_ms:
            self.spans.append(VoicedSpan(
                start, end, sequence, sequence, end - start, route, self._source_generation
            ))
        else:
            span = self.spans[-1]
            if span.source_generation != self._source_generation:
                # A single continuous burst contains more than one source.
                span.source_state = "disputed"
            span.end = end
            span.sequence = sequence
            span.voiced_ms += end - start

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

    def _dispute_pending(self):
        self._source_generation += 1
        for item in self.spans:
            if item.source_state == "pending":
                item.source_state = "disputed"
        return False, None

    def claim_route(self, span, captured):
        """A time estimate cannot override the sources recorded at upload."""
        if span is None:
            if self._source_generation:
                return False, None
            # Before the first upload, preserve the ingress-only path. After
            # upload even quiet audio identifies the sole recorded source.
            if self._source is Ellipsis:
                return True, None if captured is Ellipsis else captured
            if captured is not Ellipsis and captured != self._source:
                # The next route may already be at ingress but not on the wire.
                return self._dispute_pending()
            return True, self._source

        if span.source_state == "disputed":
            return False, None
        stale = span.source_generation != self._source_generation
        conflict = captured is not Ellipsis and captured != span.route
        if span.source_state == "verified":
            # A conflicting tail does not invalidate the newer recording.
            if stale:
                return False, None
            if conflict:
                span.source_state = "disputed"
                return self._dispute_pending()
            return True, span.route

        # A quiet game can separate two ordinary-chat spans without adding a
        # span of its own. Compare the recorded generations, not just routes.
        prefix = [
            item for item in self.spans
            if item.source_state == "pending" and item.first_sequence <= span.first_sequence
        ]
        conflict = conflict or any(item.source_generation != span.source_generation for item in prefix)
        if stale:
            # A distinct game instance has its own ID for the host to check.
            # Ordinary chat (None) and a repeated owner cannot identify an old
            # occurrence. Retire only its prefix, preserving newer recordings.
            if conflict or span.route is None or span.route == self._source:
                for item in prefix:
                    item.source_state = "disputed"
                return False, None
        elif conflict:
            return self._dispute_pending()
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
