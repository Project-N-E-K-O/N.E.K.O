"""Connection-local speech boundaries for the continuous GPT-Live audio clock."""

from collections import deque
from dataclasses import dataclass


@dataclass(slots=True)
class VoicedSpan:
    start: int
    end: int
    sequence: int


class SpeechTimeline:
    """Track admitted voiced spans in milliseconds. Never retain audio or text."""

    def __init__(self, quiet_s):
        self.quiet_ms = round(quiet_s * 1000)
        self.spans = deque(maxlen=32)
        self.output_samples = 0
        self.caption_sample = 0

    def sent(self, start, end, sequence):
        if not self.spans or start - self.spans[-1].end >= self.quiet_ms:
            self.spans.append(VoicedSpan(start, end, sequence))
        else:
            self.spans[-1].end = end
            self.spans[-1].sequence = sequence

    def at(self, start, end):
        # Prefer the most recent local burst overlapping this caption range.
        for span in reversed(self.spans):
            if span.end < start:
                break
            if span.start <= end:
                return span
        return None

    def separates(self, parts, start, end):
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
