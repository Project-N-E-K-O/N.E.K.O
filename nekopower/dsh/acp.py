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

"""Where the ACP connection used to be: the same module, under its old name.

It moved to ``nekopower.acp.connection`` when the driver was made to serve
any agent that speaks ACP. The old name is that very module, and not a copy
of its names, so that what is set on one (a test that shortens a wait, say)
is set on the other.
"""

import sys

from nekopower.acp import connection as _connection

sys.modules[__name__] = _connection
