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

"""Error responses shared by the model import and delete endpoints.

``error`` keeps its original wording for existing clients. ``error_code`` and
``error_params`` are what the model manager translates: it looks up
``modelManager.fileError.<code without the prefix>`` in the locale files, so a
new code needs that key in all eight of them.
"""

from fastapi.responses import JSONResponse

MODEL_FILE_ERROR_PREFIX = "model_file_"


def model_file_error_body(code: str, error: str, **params) -> dict:
    """Build the JSON body for a failed model import, delete or listing."""
    body = {"success": False, "error": error, "error_code": MODEL_FILE_ERROR_PREFIX + code}
    if params:
        body["error_params"] = params
    return body


class ModelFileError(ValueError):
    """An import failure that already knows its code; the endpoint turns it into a body."""

    def __init__(self, code: str, message: str, **params):
        super().__init__(message)
        self.code = code
        self.params = params

    def body(self) -> dict:
        return model_file_error_body(self.code, str(self), **self.params)


def model_file_error(code: str, error: str, *, status_code: int = 400, **params) -> JSONResponse:
    """Build the HTTP response for a failed model import or delete."""
    return JSONResponse(status_code=status_code, content=model_file_error_body(code, error, **params))
