# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Compatibility exports for :mod:`services.visit.sanitize`.

The original import path and class identities are kept for existing callers.
"""

from services.visit.sanitize import (  # noqa: F401
    __all__,
    _AUTOLINK_EMAIL_RE,
    _AUTOLINK_URI_RE,
    _defang_inline_once,
    _DEFANG_MAX_ROUNDS,
    _defang_round,
    _DISPLAY_NAME_MAX_CHARS,
    _EMOTION_TAG_RE,
    _ENVELOPE_NAME_RE,
    _fold_char,
    _fold_with_map,
    _impersonation_key,
    _is_emotion_tag,
    _is_unspaced_script,
    _is_word_char,
    _KEEP_FORMAT,
    _LABEL_STRUCTURAL_RE,
    _LINE_BREAK_RE,
    _LINE_BREAKS,
    _match_pairs,
    _ngram_fold,
    _partial_name_tail,
    _precut,
    _PRECUT_BYTES,
    _prepare_names,
    _REF_DEF_RE,
    _RESERVED_LABELS,
    _strip_tag_openers,
    _TAG_BRACKETS,
    _truncate_tokens,
    assert_no_peer_ngram,
    clamp_peer_line,
    clamp_text_utf8,
    clean_relay_text,
    defang_markdown_media,
    drop_emotion_tags,
    ENVELOPE_TAG,
    escape_envelope,
    find_peer_ngram,
    fold_text,
    make_envelope_nonce,
    map_redacted_offset,
    neutralize_display_name,
    ngram_units,
    PeerNgramHit,
    redact_outbound,
    redact_outbound_boundary,
    redact_outbound_with_spans,
    RedactSpan,
    sanitize_display_name,
    sanitize_relay_text,
    strip_control_chars,
    strip_emotion_tags,
    VISIT_LINE_MAX_TOKENS,
    VISIT_PEER_LABEL_MAX_TOKENS,
    VISIT_PEER_NGRAM_N,
    VISIT_TEXT_MAX_BYTES,
    wrap_nonce_envelope,
)
