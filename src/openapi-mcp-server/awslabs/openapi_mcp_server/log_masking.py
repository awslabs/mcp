# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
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
"""Masking of credentials in log messages."""

import re
from typing import Dict, Mapping


MASK = '[MASKED]'

# The name of an API key header is chosen by the user, so a list of secret names would never be
# complete. Only these headers are logged with their value.
_PLAIN_HEADERS = frozenset(
    {'accept', 'accept-encoding', 'accept-language', 'content-length', 'content-type', 'user-agent'}
)

_URL_USERINFO = re.compile(r'(://)[^\s/?#]*@')
_URL_QUERY_VALUE = re.compile(r'([?&][^\s?&=#]+=)[^\s&#]+')


def mask_headers(headers: Mapping[str, str]) -> Dict[str, str]:
    """Return the headers with the value of every header that may carry a credential masked."""
    return {
        name: value if not value or name.lower() in _PLAIN_HEADERS else MASK
        for name, value in headers.items()
    }


def mask_urls(text: str) -> str:
    """Mask the user info and the query values of the URLs in a text, keep the query names."""
    text = _URL_USERINFO.sub(rf'\1{MASK}@', text)
    return _URL_QUERY_VALUE.sub(rf'\1{MASK}', text)
