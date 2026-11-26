"""Build snaps with snapcraft and read basic info from .snap files.

Building wraps the trusted CLI (`snapcraft pack`) rather than reimplementing
it, and turns its output into progress messages.
"""

from __future__ import annotations

import glob
import os
import re
import shlex
import shutil
import subprocess
import threading
from dataclasses import dataclass
from typing import Callable

SNAP_FILE_RE = re.compile(r"^(?P<name>[a-z0-9-]+)_(?P<version>[^_]+)_(?P<arch>[a-z0-9]+)\.snap$")


@dataclass
class SnapFile:
    path: str
    name: str
    version: str
    arch: str
    size: int
    confinement: str = ""
    grade: str = ""
    base: str = ""


def _snap_yaml(path: str) -> dict:
    """Read meta/snap.yaml from inside the .snap if unsquashfs is available."""
    if not shutil.which("unsquashfs"):
        return {}
    try:
        out = subprocess.run(["unsquashfs", "-cat", path, "meta/snap.yaml"],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if out.returncode != 0:
        return {}
    info = {}
    for line in out.stdout.splitlines():
        m = re.match(r"^([a-z-]+):\s*(.*)$", line)
        if m and not line.startswith(" "):
            info[m.group(1)] = m.group(2).strip().strip("'\"")
    return info


def inspect_snap(path: str) -> SnapFile:
    base = os.path.basename(path)
    m = SNAP_FILE_RE.match(base)
    meta = _snap_yaml(path)
    name = meta.get("name") or (m.group("name") if m else "")
    if not name:
        raise ValueError("Couldn't tell which snap this file is. Name it like myapp_1.0_amd64.snap.")
    return SnapFile(
        path=path, name=name,
        version=meta.get("version") or (m.group("version") if m else "?"),
        arch=meta.get("architectures", "").strip("[] ") or (m.group("arch") if m else "?"),
        size=os.path.getsize(path),
        confinement=meta.get("confinement", ""), grade=meta.get("grade", ""), base=meta.get("base", ""))


def find_project_file(folder: str) -> str | None:
    for rel in ("snap/snapcraft.yaml", "snapcraft.yaml", ".snapcraft.yaml", "build-aux/snap/snapcraft.yaml"):
        p = os.path.join(folder, rel)
        if os.path.isfile(p):
            return p
    return None


def project_name(folder: str) -> str | None:
    p = find_project_file(folder)
    if not p:
        return None
    with open(p) as fh:
        for line in fh:
            m = re.match(r"^name:\s*['\"]?([a-z0-9-]+)", line)
            if m:
                return m.group(1)
    return None


def snapcraft_available() -> bool:
    return shutil.which("snapcraft") is not None


def pack_command(use_destructive: bool = False) -> list[str]:
    cmd = ["snapcraft", "pack"]
    if use_destructive:
        cmd.append("--destructive-mode")
    return cmd


def command_text(cmd: list[str], cwd: str | None = None) -> str:
    text = shlex.join(cmd)
    return f"cd {shlex.quote(cwd)} && {text}" if cwd else text


class Build:
    """Run `snapcraft pack` in a thread, streaming lines to callbacks."""

    STEP_RE = re.compile(r"^(Pulling|Building|Staging|Priming|Packing|Launching|Creating|Starting|Installing)\b\s*(.*)")
    WEIGHTS = {"Launching": 5, "Creating": 5, "Starting": 8, "Installing": 10, "Pulling": 20,
               "Building": 45, "Staging": 75, "Priming": 85, "Packing": 95}

    def __init__(self, folder: str, on_line: Callable[[str], None], on_progress: Callable[[float, str], None],
                 on_done: Callable[[str | None, str | None], None], destructive: bool = False):
        self.folder = folder
        self.on_line = on_line
        self.on_progress = on_progress
        self.on_done = on_done
        self.cmd = pack_command(destructive)
        self.proc: subprocess.Popen | None = None
        self.cancelled = False

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def cancel(self) -> None:
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def _run(self) -> None:
        before = set(glob.glob(os.path.join(self.folder, "*.snap")))
        try:
            self.proc = subprocess.Popen(self.cmd, cwd=self.folder, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True, bufsize=1,
                                         env={**os.environ, "SNAPCRAFT_ENABLE_DEVELOPER_DEBUG": "0"})
        except FileNotFoundError:
            self.on_done(None, "snapcraft isn't installed. Install it with: sudo snap install snapcraft --classic")
            return
        last = ""
        for line in self.proc.stdout:  # type: ignore[union-attr]
            line = line.rstrip()
            if not line:
                continue
            last = line
            self.on_line(line)
            m = self.STEP_RE.match(line)
            if m:
                self.on_progress(self.WEIGHTS.get(m.group(1), 50) / 100, line)
        code = self.proc.wait()
        if self.cancelled:
            self.on_done(None, "The build was cancelled.")
            return
        after = set(glob.glob(os.path.join(self.folder, "*.snap")))
        new = sorted(after - before, key=os.path.getmtime) or sorted(after, key=os.path.getmtime)
        m = re.search(r"Created snap package (\S+\.snap)|Packed (\S+\.snap)", last)
        if code == 0:
            path = None
            if m:
                path = os.path.join(self.folder, m.group(1) or m.group(2))
            elif new:
                path = new[-1]
            if path and os.path.exists(path):
                self.on_done(path, None)
                return
            self.on_done(None, "The build finished but no .snap file was found in the project folder.")
        else:
            self.on_done(None, "The build failed. Open “Show details” to see snapcraft's output. "
                               f"Last message: {last}")
