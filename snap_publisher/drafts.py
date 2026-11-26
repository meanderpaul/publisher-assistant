"""Local listing drafts, shared by the app and the AI connector.

~/.config/snap-publisher/drafts/<snap>.json holds:
  - "source_code", "issues", "donation": extra links kept between sessions
  - "ai_draft": a listing filled in by an AI assistant, waiting for review
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .listing import Listing, Media

DRAFT_FIELDS = ("title", "summary", "description", "license", "website", "contact", "source_code",
                "issues", "donation", "keywords", "primary_category", "secondary_category",
                "private", "unlisted")
MEDIA_FIELDS = ("icon_path", "banner_path", "screenshot_paths")


def drafts_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    p = Path(base) / "snap-publisher" / "drafts"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _path(name: str) -> Path:
    return drafts_dir() / f"{name}.json"


def load(name: str) -> dict:
    try:
        data = json.loads(_path(name).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(name: str, data: dict) -> None:
    path = _path(name)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def get_ai_draft(name: str) -> dict | None:
    d = load(name).get("ai_draft")
    return d if isinstance(d, dict) else None


def set_ai_draft(name: str, fields: dict, author: str = "Claude") -> dict:
    data = load(name)
    draft = {k: v for k, v in fields.items() if k in DRAFT_FIELDS + MEDIA_FIELDS and v is not None}
    draft["_author"] = author
    draft["_updated"] = time.strftime("%Y-%m-%d %H:%M")
    data["ai_draft"] = draft
    save(name, data)
    return draft


def clear_ai_draft(name: str) -> None:
    data = load(name)
    if data.pop("ai_draft", None) is not None:
        save(name, data)


def save_links(name: str, listing: Listing) -> None:
    data = load(name)
    data.update(source_code=listing.source_code, issues=listing.issues, donation=listing.donation)
    save(name, data)


def apply_links(name: str, listing: Listing) -> None:
    data = load(name)
    for k in ("source_code", "issues", "donation"):
        if data.get(k):
            setattr(listing, k, data[k])


def apply_draft(listing: Listing, draft: dict) -> Listing:
    """Overlay a draft on a listing loaded from the store (in place)."""
    for k in DRAFT_FIELDS:
        if k in draft:
            v = draft[k]
            if k == "keywords" and isinstance(v, str):
                v = [x.strip() for x in v.split(",") if x.strip()]
            setattr(listing, k, v)
    if draft.get("icon_path"):
        listing.icon = Media("icon", path=draft["icon_path"], filename=os.path.basename(draft["icon_path"]))
    if draft.get("banner_path"):
        listing.banner = Media("banner", path=draft["banner_path"],
                               filename=os.path.basename(draft["banner_path"]))
    if draft.get("screenshot_paths"):  # added after the screenshots already in the store
        for p in draft["screenshot_paths"]:
            if len(listing.screenshots) < 5 and not any(m.path == p for m in listing.screenshots):
                listing.screenshots.append(Media("screenshot", path=p, filename=os.path.basename(p)))
    return listing
