"""The store listing page: model, validation and snapcraft.yaml export."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field

TITLE_MAX = 40
SUMMARY_MAX = 78
DESCRIPTION_MAX = 4096
SCREENSHOTS_MAX = 5

# Store categories (snapcraft.io). "featured" is set by the store team only.
CATEGORIES = [
    ("art-and-design", "Art and design"),
    ("books-and-reference", "Books and reference"),
    ("development", "Development"),
    ("devices-and-iot", "Devices and IoT"),
    ("education", "Education"),
    ("entertainment", "Entertainment"),
    ("finance", "Finance"),
    ("games", "Games"),
    ("health-and-fitness", "Health and fitness"),
    ("music-and-audio", "Music and audio"),
    ("news-and-weather", "News and weather"),
    ("personalisation", "Personalisation"),
    ("photo-and-video", "Photo and video"),
    ("productivity", "Productivity"),
    ("science", "Science"),
    ("security", "Security"),
    ("server-and-cloud", "Server and cloud"),
    ("social", "Social"),
    ("utilities", "Utilities"),
]
CATEGORY_LABELS = dict(CATEGORIES)

COMMON_LICENSES = [
    "GPL-3.0-or-later", "GPL-3.0-only", "GPL-2.0-or-later", "LGPL-3.0-or-later",
    "AGPL-3.0-or-later", "MIT", "Apache-2.0", "BSD-3-Clause", "BSD-2-Clause",
    "MPL-2.0", "ISC", "Unlicense", "Proprietary",
]

NAME_RE = re.compile(r"^(?=.*[a-z])[a-z0-9](?:-?[a-z0-9])*$")


def check_snap_name(name: str) -> str | None:
    """Return a plain-language problem with the name, or None if it's fine."""
    if not name:
        return "Enter a name."
    if len(name) > 40:
        return "Names can be at most 40 characters."
    if name != name.lower():
        return "Use lowercase letters only."
    if not NAME_RE.match(name):
        return ("Use lowercase letters, numbers and single hyphens. "
                "It must contain a letter and can't start or end with a hyphen.")
    return None


@dataclass
class Media:
    type: str  # icon | banner | screenshot
    path: str | None = None  # new local file
    url: str | None = None  # already in the store
    hash: str | None = None
    filename: str = ""

    @property
    def is_new(self) -> bool:
        return self.path is not None


@dataclass
class Listing:
    title: str = ""
    summary: str = ""
    description: str = ""
    license: str = ""
    website: str = ""
    contact: str = ""
    source_code: str = ""
    issues: str = ""
    donation: str = ""
    keywords: list[str] = field(default_factory=list)
    primary_category: str = ""
    secondary_category: str = ""
    private: bool = False
    unlisted: bool = False
    icon: Media | None = None
    banner: Media | None = None
    screenshots: list[Media] = field(default_factory=list)

    # ---------- store <-> model

    @classmethod
    def from_store(cls, meta: dict, media: list[dict]) -> "Listing":
        cats = meta.get("categories") or {}
        items = cats.get("items", cats) if isinstance(cats, dict) else cats
        names = [i.get("name") if isinstance(i, dict) else i for i in (items or [])]
        names = [n for n in names if n and n != "featured"]
        lst = cls(
            title=meta.get("title") or "", summary=meta.get("summary") or "",
            description=meta.get("description") or "", license=meta.get("license") or "",
            website=meta.get("website") or "", contact=meta.get("contact") or "",
            keywords=list(meta.get("keywords") or []),
            primary_category=names[0] if names else "",
            secondary_category=names[1] if len(names) > 1 else "",
            private=bool(meta.get("private")), unlisted=bool(meta.get("unlisted")),
        )
        for m in media:
            item = Media(type=m.get("type", ""), url=m.get("url"), hash=m.get("hash"),
                         filename=m.get("filename", ""))
            if item.type == "icon":
                lst.icon = item
            elif item.type == "banner":
                lst.banner = item
            elif item.type == "screenshot":
                lst.screenshots.append(item)
        return lst

    def metadata_payload(self) -> dict:
        cats = [c for c in (self.primary_category, self.secondary_category) if c]
        return {
            "title": self.title.strip(), "summary": self.summary.strip(),
            "description": self.description.strip(), "license": self.license.strip(),
            "website": self.website.strip(), "contact": self.contact.strip(),
            "keywords": [k.strip() for k in self.keywords if k.strip()],
            "categories": list(dict.fromkeys(cats)),
            "private": self.private, "unlisted": self.unlisted,
        }

    def media_items(self) -> list[Media]:
        out = []
        if self.icon:
            out.append(self.icon)
        if self.banner:
            out.append(self.banner)
        out.extend(self.screenshots)
        return out

    # ---------- validation

    def problems(self) -> list[tuple[str, str]]:
        """(field, message) pairs that block saving."""
        p = []
        if not self.title.strip():
            p.append(("title", "Add a title, the name people see in the store."))
        elif len(self.title) > TITLE_MAX:
            p.append(("title", f"The title can be at most {TITLE_MAX} characters."))
        if not self.summary.strip():
            p.append(("summary", "Add a one-line summary."))
        elif len(self.summary) > SUMMARY_MAX:
            p.append(("summary", f"The summary can be at most {SUMMARY_MAX} characters."))
        if not self.description.strip():
            p.append(("description", "Add a description of what your app does."))
        elif len(self.description) > DESCRIPTION_MAX:
            p.append(("description", f"The description can be at most {DESCRIPTION_MAX} characters."))
        for f in ("website", "source_code", "issues", "donation"):
            v = getattr(self, f).strip()
            if v and not re.match(r"^https?://\S+$", v):
                p.append((f, "Links must start with https:// or http://"))
        c = self.contact.strip()
        if c and not (re.match(r"^https?://\S+$", c) or re.match(r"^(mailto:)?[^@\s]+@[^@\s]+\.[^@\s]+$", c)):
            p.append(("contact", "Contact must be an email address or a web link."))
        if self.secondary_category and self.secondary_category == self.primary_category:
            p.append(("secondary_category", "Pick a different second category."))
        if len(self.screenshots) > SCREENSHOTS_MAX:
            p.append(("screenshots", f"The store shows at most {SCREENSHOTS_MAX} screenshots."))
        return p

    def suggestions(self) -> list[str]:
        """Non-blocking tips that make a better listing."""
        s = []
        if not self.icon:
            s.append("Add an icon. Listings without one look unfinished in App Center.")
        if not self.screenshots:
            s.append("Add at least one screenshot so people can see the app before installing.")
        if not self.primary_category:
            s.append("Pick a category so people can find your app when browsing.")
        if not self.license:
            s.append("Set a licence so people know how they can use the app.")
        if self.description and len(self.description) < 120:
            s.append("The description is short. Say what the app does and who it's for.")
        return s

    # ---------- snapcraft.yaml

    def to_snapcraft_yaml(self, name: str = "") -> str:
        """Top-level snapcraft.yaml keys for this listing (to paste into a project)."""
        lines = []
        if name:
            lines.append(f"name: {name}")
        lines.append(f"title: {_yaml_scalar(self.title)}")
        lines.append(f"summary: {_yaml_scalar(self.summary)}")
        lines.append("description: |")
        for line in (self.description.strip() or "").splitlines() or [""]:
            lines.append(f"  {line}" if line else "")
        if self.license:
            lines.append(f"license: {self.license}")
        if self.icon and self.icon.path:
            lines.append("icon: snap/gui/" + self.icon.path.rsplit("/", 1)[-1])
        links = [("website", self.website), ("contact", self.contact),
                 ("source-code", self.source_code), ("issues", self.issues), ("donation", self.donation)]
        links = [(k, v.strip()) for k, v in links if v.strip()]
        if links:
            lines.append("links:")
            for k, v in links:
                lines.append(f"  {k}:")
                lines.append(f"    - {v}")
        return "\n".join(lines) + "\n"


def _yaml_scalar(text: str) -> str:
    text = text.strip()
    if not text or re.search(r"[:#\[\]{}&*!|>'\"%@`,]|^[-?]", text):
        return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return text


# --------------------------------------------------------------- images

IMAGE_RULES = {
    # type: (min_w, min_h, max_w, max_h, max_bytes, ratio or None)
    "icon": (40, 40, 512, 512, 256 * 1024, 1.0),
    "banner": (720, 240, 4320, 1440, 2 * 1024 * 1024, 3.0),
    "screenshot": (480, 480, 3840, 2160, 2 * 1024 * 1024, None),
}


def image_size(path: str) -> tuple[int, int] | None:
    """Width/height for PNG, JPEG and GIF without extra libraries."""
    with open(path, "rb") as fh:
        head = fh.read(26)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", head[16:24])
        if head[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", head[6:10])
        if head[:2] == b"\xff\xd8":
            fh.seek(2)
            while True:
                b = fh.read(1)
                while b and b != b"\xff":
                    b = fh.read(1)
                while b == b"\xff":
                    b = fh.read(1)
                if not b:
                    return None
                marker = b[0]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    continue
                seg = fh.read(2)
                if len(seg) < 2:
                    return None
                length = struct.unpack(">H", seg)[0]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    data = fh.read(5)
                    h, w = struct.unpack(">HH", data[1:5])
                    return w, h
                fh.seek(length - 2, 1)
    return None


def check_image(kind: str, path: str) -> list[str]:
    """Plain-language warnings for an image. The store does the final check."""
    import os
    rules = IMAGE_RULES[kind]
    min_w, min_h, max_w, max_h, max_bytes, ratio = rules
    warnings = []
    size = os.path.getsize(path)
    if size > max_bytes:
        warnings.append(f"This file is {size // 1024} KB; the store accepts up to {max_bytes // 1024} KB.")
    if path.lower().endswith(".svg"):
        if kind != "icon":
            warnings.append("Use PNG or JPEG here; SVG is only accepted for icons.")
        return warnings
    dims = image_size(path)
    if dims is None:
        warnings.append("Use a PNG, JPEG or GIF image.")
        return warnings
    w, h = dims
    if w < min_w or h < min_h:
        warnings.append(f"This image is {w}×{h}; it should be at least {min_w}×{min_h}.")
    if w > max_w or h > max_h:
        warnings.append(f"This image is {w}×{h}; it should be at most {max_w}×{max_h}.")
    if ratio and h and abs(w / h - ratio) > 0.02:
        shape = "square" if ratio == 1.0 else "3:1 (for example 1440×480)"
        warnings.append(f"This image should be {shape}; it is {w}×{h}.")
    if kind == "icon" and (w, h) != (256, 256) and not warnings:
        warnings.append("Tip: 256×256 looks sharpest in App Center.")
    return warnings
