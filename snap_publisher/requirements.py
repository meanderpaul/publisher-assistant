"""Check a snap project, package or listing against Snap Store requirements.

Each finding is {"level": "error"|"warning"|"tip", "field": str, "message": str}.
Errors block publishing, warnings are likely problems, tips improve the listing.
"""

from __future__ import annotations

import os
import re

from . import builder
from .listing import (DESCRIPTION_MAX, SUMMARY_MAX, TITLE_MAX, Listing, check_image, check_snap_name)

VALID_BASES = {"core18", "core20", "core22", "core24", "core26", "bare"}
OLD_BASES = {"core18": "ended standard support", "core20": "is near the end of standard support"}


def _f(level, field, message):
    return {"level": level, "field": field, "message": message}


def _load_yaml(path: str) -> dict:
    text = open(path, encoding="utf-8").read()
    try:
        import yaml  # python3-yaml is on every Ubuntu desktop
        data = yaml.safe_load(text)
        return data if isinstance(data, dict) else {}
    except ImportError:  # minimal fallback: top-level scalar keys only
        out = {}
        for line in text.splitlines():
            m = re.match(r"^([a-z][a-z0-9-]*):\s*(.*)$", line)
            if m:
                out[m.group(1)] = m.group(2).strip().strip("'\"") or None
        return out


def check_project(folder: str) -> dict:
    path = builder.find_project_file(folder)
    if not path:
        return {"file": None, "findings": [_f("error", "snapcraft.yaml",
                                              "No snap/snapcraft.yaml found in this folder.")]}
    try:
        y = _load_yaml(path)
    except Exception as exc:
        return {"file": path, "findings": [_f("error", "snapcraft.yaml", f"Can't read snapcraft.yaml: {exc}")]}
    f = []
    name = str(y.get("name") or "")
    problem = check_snap_name(name)
    if problem:
        f.append(_f("error", "name", problem))
    if not y.get("version") and not y.get("adopt-info"):
        f.append(_f("error", "version", "Set version (or adopt-info to take it from a part)."))
    summary = str(y.get("summary") or "")
    if not summary and not y.get("adopt-info"):
        f.append(_f("error", "summary", "Add a summary (one line)."))
    elif len(summary) > SUMMARY_MAX:
        f.append(_f("error", "summary", f"The summary is {len(summary)} characters; the limit is {SUMMARY_MAX}."))
    desc = str(y.get("description") or "")
    if not desc and not y.get("adopt-info"):
        f.append(_f("error", "description", "Add a description."))
    elif len(desc) > DESCRIPTION_MAX:
        f.append(_f("error", "description", f"The description is over {DESCRIPTION_MAX} characters."))
    base = y.get("base") or y.get("build-base")
    if not base and y.get("type") not in ("base", "kernel", "gadget", "snapd"):
        f.append(_f("error", "base", "Set base, e.g. base: core24."))
    elif base in OLD_BASES:
        f.append(_f("warning", "base", f"{base} {OLD_BASES[base]}. Move to core24 if you can."))
    elif base and base not in VALID_BASES:
        f.append(_f("warning", "base", f"Unknown base '{base}'."))
    conf = y.get("confinement") or "strict"
    if conf == "classic":
        f.append(_f("warning", "confinement",
                    "Classic confinement needs approval from the store team before it can be released. "
                    "Ask on forum.snapcraft.io (store-requests) and explain why strict won't work."))
    elif conf == "devmode":
        f.append(_f("warning", "confinement", "devmode snaps can only go to Beta or Edge, and aren't shown in search."))
    if y.get("grade") == "devel":
        f.append(_f("warning", "grade", "grade: devel can't be released to Candidate or Stable. Use grade: stable."))
    if not y.get("license"):
        f.append(_f("tip", "license", "Add license (SPDX, e.g. GPL-3.0-or-later)."))
    if not y.get("title"):
        f.append(_f("tip", "title", "Add a title, the friendly name shown in the store."))
    icon = y.get("icon")
    if icon:
        ip = os.path.join(folder, icon)
        if not os.path.exists(ip):
            f.append(_f("error", "icon", f"The icon file '{icon}' doesn't exist."))
        else:
            for w in check_image("icon", ip):
                f.append(_f("tip" if w.startswith("Tip") else "warning", "icon", w))
    elif not os.path.isdir(os.path.join(folder, "snap", "gui")):
        f.append(_f("tip", "icon", "Add an icon (icon: path/to/icon.png, 256×256)."))
    apps = y.get("apps") if isinstance(y.get("apps"), dict) else {}
    if not apps and y.get("type") in (None, "app"):
        f.append(_f("warning", "apps", "No apps defined, so the snap won't have any commands to run."))
    for app, spec in apps.items():
        if isinstance(spec, dict) and not spec.get("command"):
            f.append(_f("error", f"apps.{app}", f"App '{app}' has no command."))
        if isinstance(spec, dict) and conf == "strict":
            plugs = spec.get("plugs") or []
            exts = spec.get("extensions") or []
            if spec.get("desktop") and not exts and not any(p in plugs for p in ("wayland", "x11", "desktop")):
                f.append(_f("warning", f"apps.{app}.plugs",
                            "This looks like a desktop app but has no desktop plugs or extension "
                            "(e.g. extensions: [gnome]); it may not open a window."))
    links = y.get("links") if isinstance(y.get("links"), dict) else {}
    if not (links.get("source-code") or y.get("source-code")):
        f.append(_f("tip", "links.source-code", "Add links: source-code so people can find the code."))
    if not (links.get("issues") or y.get("issues")):
        f.append(_f("tip", "links.issues", "Add links: issues so people know where to report problems."))
    return {"file": path, "name": name or None, "findings": f}


def check_snap_file(path: str) -> dict:
    try:
        info = builder.inspect_snap(path)
    except (OSError, ValueError) as exc:
        return {"file": path, "findings": [_f("error", "file", str(exc))]}
    f = []
    if info.confinement == "classic":
        f.append(_f("warning", "confinement", "Classic snaps need store approval before release."))
    if info.grade == "devel":
        f.append(_f("warning", "grade", "grade: devel can only go to Beta or Edge."))
    if info.size > 2 * 1024 ** 3:
        f.append(_f("warning", "size", "This snap is very large; uploads may be slow or time out."))
    return {"file": path, "name": info.name, "version": info.version, "architecture": info.arch,
            "size_mb": round(info.size / 1e6, 1), "confinement": info.confinement or None,
            "grade": info.grade or None, "base": info.base or None, "findings": f}


def check_listing(lst: Listing) -> list[dict]:
    out = [_f("error", fld, msg) for fld, msg in lst.problems()]
    out += [_f("tip", "", s) for s in lst.suggestions()]
    for m in lst.media_items():
        if m.path:
            if not os.path.exists(m.path):
                out.append(_f("error", m.type, f"The file {m.path} doesn't exist."))
            else:
                for w in check_image(m.type, m.path):
                    out.append(_f("tip" if w.startswith("Tip") else "warning", m.type, w))
    return out


LIMITS = {"title_max": TITLE_MAX, "summary_max": SUMMARY_MAX, "description_max": DESCRIPTION_MAX,
          "screenshots_max": 5}
