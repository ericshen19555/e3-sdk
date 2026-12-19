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
#   - src/lib/moodle/sites.ts
# Modifications:
#   - Ported to a zero-dependency frozen dataclass registry for Python.
#   - Mapped upstream mailPlugin "mail" to "local_mail".
#   - Added get_site_preset() and find_site_by_url() lookup helpers.

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlparse

MailPlugin = Literal["dcpcmail", "local_mail"]

DEFAULT_MOODLE_URL = "https://e3p.nycu.edu.tw"


@dataclass(frozen=True)
class SitePreset:
    """Built-in configuration preset for a compatible Moodle institution."""

    id: str
    label: str
    origin: str
    sso_only: bool = False
    mail_plugin: MailPlugin | None = None
    email_domain: str | None = None
    host_aliases: tuple[str, ...] = ()
    name_zh: str | None = None
    sso_provider: int | None = None
    sso_page_name: str | None = None


BUILTIN_SITES: tuple[SitePreset, ...] = (
    SitePreset(
        id="nycu",
        label="National Yang Ming Chiao Tung University",
        name_zh="國立陽明交通大學",
        origin="https://e3p.nycu.edu.tw",
        mail_plugin="dcpcmail",
        email_domain="nycu.edu.tw",
    ),
    SitePreset(
        id="ccu",
        label="National Chung Cheng University",
        name_zh="國立中正大學",
        origin="https://ecourse2.ccu.edu.tw",
        sso_only=True,
        mail_plugin="local_mail",
        sso_provider=1,
        sso_page_name="eCourse2",
    ),
    SitePreset(
        id="ntnu",
        label="National Taiwan Normal University",
        name_zh="國立臺灣師範大學",
        origin="https://moodle3.ntnu.edu.tw",
    ),
    SitePreset(
        id="nccu",
        label="National Chengchi University",
        name_zh="國立政治大學",
        origin="https://moodle45.nccu.edu.tw",
    ),
    SitePreset(
        id="ncku",
        label="National Cheng Kung University",
        name_zh="國立成功大學",
        origin="https://moodle.ncku.edu.tw",
    ),
    SitePreset(
        id="mcu",
        label="Ming Chuan University",
        name_zh="銘傳大學",
        origin="https://moodle.mcu.edu.tw",
    ),
    SitePreset(
        id="ncnu",
        label="National Chi Nan University",
        name_zh="國立暨南國際大學",
        origin="https://moodle.ncnu.edu.tw",
    ),
    SitePreset(
        id="nuk",
        label="National University of Kaohsiung",
        name_zh="國立高雄大學",
        origin="https://elearningv4.nuk.edu.tw",
    ),
    SitePreset(
        id="nutn",
        label="National University of Tainan",
        name_zh="國立臺南大學",
        origin="https://moodle.nutn.edu.tw/moodle",
    ),
)

_SITES_BY_ID: dict[str, SitePreset] = {site.id: site for site in BUILTIN_SITES}


def get_site_preset(site_id: str) -> SitePreset | None:
    """Return the built-in preset matching ``site_id`` (case-insensitive), or None."""
    return _SITES_BY_ID.get(site_id.strip().lower())


def find_site_by_url(url: str) -> SitePreset | None:
    """Return the built-in preset whose host (or alias) and base path match ``url``."""
    raw = url.strip()
    if not raw:
        return None
    candidate = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    path = parsed.path.rstrip("/")

    # Prefer exact host + base-path prefix matches (longest path wins for subdirectory installs).
    best_match: SitePreset | None = None
    best_path_len = -1
    for site in BUILTIN_SITES:
        site_parsed = urlparse(site.origin)
        site_host = (site_parsed.hostname or "").lower()
        site_path = site_parsed.path.rstrip("/")
        aliases = tuple(alias.lower() for alias in site.host_aliases)
        if host != site_host and host not in aliases:
            continue
        if site_path and not (path == site_path or path.startswith(f"{site_path}/")):
            continue
        if len(site_path) > best_path_len:
            best_match = site
            best_path_len = len(site_path)
    return best_match
