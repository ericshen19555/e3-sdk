# Copyright (c) EM3 Contributors (elvisdragonmao/EM3)
# Copyright (c) 2026 e3-sdk Contributors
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
#
# Adapted from EM3 commit bca683c05101d1ab11494aab4adf8e5e6ba99d2d:
#   - src/lib/moodle/params.ts
# Modifications:
#   - Ported recursive PHP-style parameter flattening to Python stdlib.
#   - Added urlencode_moodle_params() helper returning an encoded form string.

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode


def _flatten(value: Any, out: dict[str, str], prefix: str) -> None:
    if value is None:
        return
    if isinstance(value, bool):
        out[prefix] = "1" if value else "0"
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if item is None:
                continue
            name = f"{prefix}[{key}]" if prefix else str(key)
            _flatten(item, out, name)
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            if item is None:
                continue
            name = f"{prefix}[{index}]" if prefix else str(index)
            _flatten(item, out, name)
    else:
        out[prefix] = str(value)


def encode_moodle_params(params: Mapping[str, Any]) -> dict[str, str]:
    """Flatten nested mappings/sequences into PHP-style ``a[0][b]=c`` keys.

    Booleans are serialized as ``"1"``/``"0"``, and ``None`` values are skipped.
    """
    out: dict[str, str] = {}
    _flatten(params, out, "")
    return out


def urlencode_moodle_params(params: Mapping[str, Any]) -> str:
    """Flatten and URL-encode Moodle parameters as ``application/x-www-form-urlencoded``."""
    return urlencode(encode_moodle_params(params))
