#!/usr/bin/env python3
"""Build the native Cutroom Windows installer with an embedded Python + CUDA Faster-Whisper runtime.

Run on Windows 10/11 x64 from a Windows build runner:
    python packaging/build_windows.py --work C:\\cutroom-build --out C:\\cutroom-out

The installer bundles Electron, Python 3.12, Faster-Whisper and CUDA/cuDNN runtime wheels.
Whisper Large-v3-Turbo model weights are downloaded once by the installed app on first use.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"
ENGINE = ROOT / "engine"
PYTHON_EMBED_VERSION = "3.12.8"
PYTHON_EMBED_URL = f"https://www.python.org/ftp/python/{PYTHON_EMBED_VERSION}/python-{PYTHON_EMBED_VERSION}-embed-amd64.zip"


def log(*parts: object) -> None:
    print("[cutroom-build]", *parts, flush=True)


def run(command: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    log("$", " ".join(str(x) for x in command))
    subprocess.run([str(x) for x in command], cwd=str(cwd) if cwd else None, env=env, check=True)


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 1_000_000:
        log("using cached download", dest.name)
        return
    log("downloading", url)
    req = urllib.request.Request(url, headers={"User-Agent": "Cutroom-Windows-Builder"})
    with urllib.request.urlopen(req, timeout=300) as response, dest.open("wb") as out:
        shutil.copyfileobj(response, out, 1 << 20)


def patch_embedded_python_path(pth: Path) -> None:
    lines = [line.strip() for line in pth.read_text(encoding="utf-8").splitlines() if line.strip()]
    lines = [line for line in lines if not line.startswith("#") and line != "import site"]
    for entry in ("python312.zip", ".", "Lib\\site-packages"):
        if entry not in lines:
            lines.append(entry)
    lines.append("import site")
    pth.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_embedded_engine(work: Path) -> Path:
    """Return a self-contained engine folder: server.py + embedded Python + site-packages."""
    stage = work / "stage" / "engine"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)

    archive = work / "downloads" / f"python-{PYTHON_EMBED_VERSION}-embed-amd64.zip"
    download(PYTHON_EMBED_URL, archive)
    python_dir = stage / "python"
    python_dir.mkdir(parents=True)
    with zipfile.ZipFile(archive) as zf:
        for member in zf.namelist():
            # Python's official archive has no user-controlled paths, but reject traversal anyway.
            member_path = Path(member)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise RuntimeError(f"Unsafe path in embedded Python archive: {member}")
        zf.extractall(python_dir)

    pth = next(python_dir.glob("python*._pth"), None)
    if pth is None:
        raise RuntimeError("The embedded Python archive did not contain its ._pth configuration file.")
    patch_embedded_python_path(pth)

    site_packages = python_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    pip = [
        sys.executable, "-m", "pip", "install",
        "--target", str(site_packages),
        "--only-binary=:all:",
        "--no-warn-script-location",
        "--platform", "win_amd64",
        "--python-version", "3.12",
        "--implementation", "cp",
        "--abi", "cp312",
        "--upgrade",
        "-r", str(ENGINE / "requirements.txt"),
    ]
    run(pip)

    shutil.copy2(ENGINE / "server.py", stage / "server.py")
    # The embedded runtime doesn't need pip or build tooling after wheels are staged.
    for folder_name in ("pip", "setuptools", "wheel", "_distutils_hack"):
        shutil.rmtree(site_packages / folder_name, ignore_errors=True)
    for folder in site_packages.rglob("__pycache__"):
        shutil.rmtree(folder, ignore_errors=True)
    for file in site_packages.rglob("*.pyc"):
        file.unlink(missing_ok=True)

    self_test = [
        str(python_dir / "python.exe"), str(stage / "server.py"),
        "--host", "127.0.0.1", "--port", "0", "--token", "build-smoke-test",
        "--model-dir", str(work / "smoke-models"),
        "--log-file", str(work / "smoke.log"), "--self-test",
    ]
    run(self_test, env={**os.environ, "HF_HUB_DISABLE_TELEMETRY": "1"})
    return stage


def build_electron_app(work: Path, engine_stage: Path) -> Path:
    app_source = work / "stage" / "app-source"
    shutil.rmtree(app_source, ignore_errors=True)
    shutil.copytree(DESKTOP, app_source, ignore=shutil.ignore_patterns("node_modules", "Cutroom-inline.js", "test", "*.log"))
    shutil.copytree(engine_stage, app_source / "engine")

    run(["npm", "install", "--no-audit", "--no-fund"], cwd=app_source)
    packaged_root = work / "stage" / "electron"
    shutil.rmtree(packaged_root, ignore_errors=True)
    run([
        "npx", "--no-install", "electron-packager", ".", "Cutroom",
        "--platform=win32", "--arch=x64", f"--out={packaged_root}",
        "--overwrite", "--prune=true",
        "--executable-name=Cutroom",
        "--win32metadata.CompanyName=Cutroom",
        "--win32metadata.ProductName=Cutroom",
        "--win32metadata.FileDescription=Cutroom local transcription studio",
        "--win32metadata.OriginalFilename=Cutroom.exe",
    ], cwd=app_source)
    app_dir = packaged_root / "Cutroom-win32-x64"
    if not (app_dir / "Cutroom.exe").is_file():
        raise RuntimeError("Electron Packager did not produce Cutroom.exe.")
    if not (app_dir / "resources" / "app" / "engine" / "python" / "python.exe").is_file():
        raise RuntimeError("Embedded Python runtime was not included in the packaged application.")
    return app_dir


def build_installer(work: Path, out: Path, app_dir: Path) -> None:
    iscc = shutil.which("iscc") or r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
    if not Path(iscc).is_file():
        raise RuntimeError("Inno Setup 6 compiler (ISCC.exe) is missing. Install it on the Windows build runner.")
    out.mkdir(parents=True, exist_ok=True)
    run([
        iscc,
        "/DAppVersion=1.0.0",
        f"/DAppDir={app_dir}",
        f"/DOutDir={out}",
        str(ROOT / "packaging" / "cutroom.iss"),
    ])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    if os.name != "nt" or sys.maxsize <= 2**32:
        raise SystemExit("This installer must be built on a 64-bit Windows runner.")
    if shutil.which("node") is None or shutil.which("npm") is None:
        raise SystemExit("Node.js and npm are required on the build runner.")

    work = args.work.resolve()
    out = args.out.resolve()
    shutil.rmtree(work / "stage", ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    log("building embedded Python + Faster-Whisper + CUDA/cuDNN")
    engine_stage = build_embedded_engine(work)
    log("packaging Cutroom desktop application")
    app_dir = build_electron_app(work, engine_stage)
    log("building multi-part Windows installer")
    build_installer(work, out, app_dir)

    setup_files = sorted(out.glob("Cutroom-Setup*"))
    if not setup_files or not any(p.suffix.lower() == ".exe" for p in setup_files):
        raise RuntimeError("The Cutroom installer output is missing.")
    manifest = {
        "app": "Cutroom",
        "version": "1.0.0",
        "engine": "Faster-Whisper",
        "model": "large-v3-turbo (downloaded on first use)",
        "gpu_runtime": "CUDA 12 / cuBLAS / cuDNN 9",
        "files": [{"name": p.name, "bytes": p.stat().st_size} for p in setup_files],
    }
    (out / "build-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log("installer created:", *(f"{p.name} ({p.stat().st_size / 1e9:.2f} GB)" for p in setup_files))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
