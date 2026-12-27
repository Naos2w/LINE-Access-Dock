"""Build a deterministic source installer ZIP from Git, never from runtime files."""
from pathlib import Path
import hashlib
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "VERSION", "LICENSE", "LICENSE-UPSTREAM", "README.md", "README.en.md",
    "Install.ps1", "Uninstall.ps1", "LineDockWatcher.cs",
    "access_dock.py", "access_manager.py", "readonly_server.py",
    "readonly-config.example.json", "requirements.txt", "constraints.txt",
    "tests/test_policy.py", "tests/test_mcp_surface.py", "updater.py", "tests/test_updater.py", "photo_reader.py", "tests/test_photo_reader.py",
)

def blob(name):
    return subprocess.check_output(["git", "show", f"HEAD:{name}"], cwd=ROOT)

def main():
    version = blob("VERSION").decode("ascii").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid version")
    import os
    if os.environ.get("GITHUB_REF_TYPE") == "tag" and os.environ["GITHUB_REF_NAME"] != f"v{version}":
        raise ValueError("Tag and VERSION differ")
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    name = f"LINE-Access-Dock-v{version}-windows-x64.zip"
    path = dist / name
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for member in sorted(FILES):
            info = zipfile.ZipInfo(member, (1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, blob(member), compresslevel=9)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    (dist / "SHA256SUMS.txt").write_text(f"{digest}  {name}\n", encoding="ascii", newline="\n")
    print(f"{name}: {len(FILES)} allowlisted files, SHA-256 {digest}")

if __name__ == "__main__":
    main()