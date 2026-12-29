# -- coding: utf-8 --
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

from ._shared import (  # noqa: F401 - preserve the legacy module namespace
    RESPONSE_DONE_SID_ROTATION,
    Any,
    AudioProcessor,
    Awaitable,
    Callable,
    Dict,
    Enum,
    IMAGE_IDLE_RATE_MULTIPLIER,
    ImageStageResult,
    List,
    NATIVE_IMAGE_MIN_INTERVAL,
    OMNI_RECENT_RESPONSES_MAX,
    OMNI_WS_FRAME_LIMIT_BYTES,
    OnToolCallCallback,
    Optional,
    Path,
    ToolCall,
    ToolDefinition,
    ToolResult,
    TranscriptRotation,
    TurnDetectionMode,
    VisualDeliveryMode,
    VISION_ANALYSIS_MAX_TOKENS,
    _IMAGE_ANALYSIS_PENDING_DESCRIPTION,
    CLIENT_ITEM_ID_MAX_LENGTH,
    asyncio,
    atomic_write_json,
    base64,
    calculate_text_similarity,
    get_config_manager,
    get_module_logger,
    get_stepfun_tts_default_voice,
    json,
    logger,
    new_client_item_id,
    normalize_gemini_tts_voice,
    np,
    parse_arguments_json,
    soxr,
    time,
    uuid,
    wave,
    websockets,
    write_ssl_diagnostic,
)

from ._gemini_support import (  # noqa: F401 - preserve the legacy module namespace
    GEMINI_AVAILABLE,
    _GEMINI_IMPORT_ERROR,
    _config_manager,
    _emit_gemini_import_diagnostic,
    _ensure_gemini_sdk,
    genai,
    types,
)

from ._transport import RealtimeImagePayloadTooLargeError  # noqa: F401
from ._transport_contract import (  # noqa: F401
    RealtimeTransportCapabilities,
    RealtimeTransportKind,
)
from ._protocol_capabilities import MultimodalTurnDelivery  # noqa: F401
from ._client import OmniRealtimeClient  # noqa: F401

__import__(
    "main_logic._module_state_proxy",
    fromlist=["install_state_proxy"],
).install_state_proxy(
    __name__,
    {
        "GEMINI_AVAILABLE": "_gemini_support",
        "_GEMINI_IMPORT_ERROR": "_gemini_support",
        "_config_manager": "_gemini_support",
        "genai": "_gemini_support",
        "types": "_gemini_support",
    },
)
