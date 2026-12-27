"""Explicit user-initiated, source-only release upgrades; no LINE access."""
from __future__ import annotations
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

REPO = "Naos2w/LINE-Access-Dock"
ROOT = Path(__file__).resolve().parent
API = f"https://api.github.com/repos/{REPO}/releases/latest"
MAX_BYTES = 2 * 1024 * 1024
FILES = frozenset((
    "VERSION", "LICENSE", "LICENSE-UPSTREAM", "README.md", "README.en.md",
    "Install.ps1", "Uninstall.ps1", "LineDockWatcher.cs", "access_dock.py",
    "access_manager.py", "readonly_server.py", "readonly-config.example.json",
    "requirements.txt", "constraints.txt", "tests/test_policy.py",
    "tests/test_mcp_surface.py", "updater.py", "tests/test_updater.py", "photo_reader.py", "tests/test_photo_reader.py",
))
MANUAL_IF_CHANGED = ("LineDockWatcher.cs", "requirements.txt", "constraints.txt")


def version(value):
    if not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", value):
        raise ValueError("Invalid release version")
    return tuple(map(int, value.split(".")))


def get_bytes(url, limit):
    request = urllib.request.Request(url, headers={"User-Agent": "LINE-Access-Dock-updater",
                                                   "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Response exceeds limit")
    return data


def release_info(data, current):
    tag = data.get("tag_name", "")
    if not tag.startswith("v") or data.get("draft") or data.get("prerelease"):
        raise ValueError("Not a stable release")
    target = tag[1:]
    if version(target) <= version(current):
        return None
    name = f"LINE-Access-Dock-{tag}-windows-x64.zip"
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    assets = [a for a in data.get("assets", []) if a.get("name") == name]
    if len(assets) != 1:
        raise ValueError("Expected exactly one release ZIP")
    asset = assets[0]
    digest = asset.get("digest", "")
    if asset.get("browser_download_url") != url or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("Release integrity metadata unavailable")
    if not isinstance(asset.get("size"), int) or not 0 < asset["size"] <= MAX_BYTES:
        raise ValueError("Unexpected asset size")
    return target, digest[7:], url


def check_latest(current):
    return release_info(json.loads(get_bytes(API, MAX_BYTES)), current)


def package_files(raw, target, digest):
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Release SHA-256 mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        items = z.infolist()
        if len(items) != len(FILES) or {i.filename for i in items} != FILES:
            raise ValueError("Unexpected package contents; use manual installer")
        if sum(i.file_size for i in items) > MAX_BYTES:
            raise ValueError("Package too large")
        for item in items:
            mode = item.external_attr >> 16
            if item.is_dir() or stat.S_ISLNK(mode) or item.flag_bits & 1:
                raise ValueError("Unsafe ZIP member")
        data = {i.filename: z.read(i) for i in items}
    if data["VERSION"].decode("ascii").strip() != target:
        raise ValueError("Package version mismatch")
    return data


def safe_path(root, name):
    if name not in FILES:
        raise ValueError("Unexpected file")
    path = root / name
    for p in (root, *path.parents):
        if p == root.parent:
            break
        if p.exists() and (p.is_symlink() or getattr(p, "is_junction", lambda: False)()):
            raise ValueError("Reparse point in installation")
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError("Reparse point in installation")
    return path


def apply_files(root, data):
    """All payload writes are restricted to known source files. Roll back on failure."""
    root = Path(root)
    if (root / ".git").exists() or not (root / "readonly-config.json").is_file():
        raise ValueError("Use manual upgrade for Git checkout or incomplete installation")
    if set(data) != FILES:
        raise ValueError("Unexpected package contents")
    for name in MANUAL_IF_CHANGED:
        if safe_path(root, name).read_bytes() != data[name]:
            raise ValueError("Core dependency or watcher changed; use manual installer")
    old = {}
    for name in data:
        p = safe_path(root, name)
        old[name] = p.read_bytes() if p.exists() else None
    def write(name, value):
        dst = safe_path(root, name)
        dst.parent.mkdir(exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".update-", suffix=".tmp", dir=dst.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(value)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, dst)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    changed = []
    try:
        for name in sorted(data, key=lambda n: (n == "VERSION", n)):
            if old[name] != data[name]:
                write(name, data[name])
                changed.append(name)
    except Exception:
        for name in reversed(changed):
            if old[name] is None:
                safe_path(root, name).unlink()
            else:
                write(name, old[name])
        raise


def powershell(script):
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, timeout=30, creationflags=0x08000000)
    if result.returncode:
        raise RuntimeError("Could not inspect local processes")
    return result.stdout.strip()


def processes():
    raw = powershell("$ErrorActionPreference='Stop'; @(Get-CimInstance Win32_Process | Where-Object {$_.Name -in @('python.exe','pythonw.exe','LineDockWatcher.exe')} | Select-Object ProcessId,ExecutablePath,CommandLine) | ConvertTo-Json -Compress")
    value = json.loads(raw or "[]")
    return [value] if isinstance(value, dict) else value


def owned(root, rows):
    watcher = str(root / "LineDockWatcher.exe").casefold()
    scripts = [str(root / name).casefold() for name in ("access_dock.py", "access_manager.py", "readonly_server.py")]
    watchers, busy = [], []
    for row in rows:
        exe = str(row.get("ExecutablePath") or "").casefold()
        cmd = str(row.get("CommandLine") or "").casefold()
        if exe == watcher:
            watchers.append(int(row["ProcessId"]))
        elif any(s in cmd for s in scripts) or (exe.startswith(str(root / ".venv").casefold() + os.sep) and any(Path(s).name in cmd for s in scripts)):
            busy.append(int(row["ProcessId"]))
    return watchers, busy


def run_confirmed(target, digest, parent):
    import tkinter as tk
    from tkinter import messagebox
    ui = tk.Tk()
    ui.withdraw()
    stopped = False
    lock = None
    lock_path = ROOT / ".update.lock"
    try:
        lock = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        current = (ROOT / "VERSION").read_text(encoding="ascii").strip()
        if version(target) <= version(current) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid upgrade target")
        if (ROOT / ".git").exists():
            raise ValueError("Git checkout: use git pull and Install.ps1")
        info = check_latest(current)
        if info is None or info[:2] != (target, digest):
            raise ValueError("Release changed; check again")
        data = package_files(get_bytes(info[2], MAX_BYTES), target, digest)
        for name in MANUAL_IF_CHANGED:
            if safe_path(ROOT, name).read_bytes() != data[name]:
                raise ValueError("Dependencies or watcher changed; manual install required")
        watchers, busy = owned(ROOT, processes())
        # Do not terminate the MCP server or another dock/manager process.
        if any(pid != parent for pid in busy):
            raise RuntimeError("Disconnect MCP and close other Dock windows before updating")
        for pid in watchers:
            # Recheck exact executable path immediately before stopping.
            quoted = str(ROOT / "LineDockWatcher.exe").replace("'", "''")
            powershell(f"$ErrorActionPreference='Stop'; $p=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; if($p -and $p.ExecutablePath -eq '{quoted}'){{Stop-Process -Id {pid} -ErrorAction Stop}}")
            stopped = True
        for _ in range(30):
            watchers, busy = owned(ROOT, processes())
            if not watchers and not busy:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("Dock or MCP still active; update cancelled")
        apply_files(ROOT, data)
        messagebox.showinfo("LINE Access Dock", f"Updated to v{target}. Local authorization data was preserved.", parent=ui)
    except Exception as exc:
        messagebox.showerror("LINE Access Dock", str(exc), parent=ui)
    finally:
        if lock is not None:
            os.close(lock)
            lock_path.unlink(missing_ok=True)
        # Resume only the original installation, not LINE itself.
        if lock is not None and stopped:
            subprocess.Popen([str(ROOT / "LineDockWatcher.exe")], cwd=ROOT)
        elif lock is not None:
            subprocess.Popen([str(ROOT / ".venv" / "Scripts" / "pythonw.exe"), str(ROOT / "access_dock.py")], cwd=ROOT)
        ui.destroy()


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--confirmed":
        run_confirmed(sys.argv[2], sys.argv[3], int(sys.argv[4]))