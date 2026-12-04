import hashlib
import logging
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from .config import APP_VERSION, DATA_DIR
from .http_client import http as requests


UPDATES_DIR = DATA_DIR / "updates"
UPDATES_DIR.mkdir(parents=True, exist_ok=True)


def parse_version(v: str) -> tuple[int, ...]:
    parts = []
    for token in str(v or "0").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in token if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts or [0])


def is_newer_version(remote_version: str, current_version: str = APP_VERSION) -> bool:
    return parse_version(remote_version) > parse_version(current_version)


def check_latest_release(api_base_url: str, license_key: str = "") -> dict:
    """Queries Laravel `GET /api/agent/latest-release` and compares against APP_VERSION."""
    base = (api_base_url or "http://127.0.0.1:8000").strip().rstrip("/")
    try:
        r = requests.get(
            f"{base}/api/agent/latest-release",
            params={"license_key": license_key} if license_key else None,
            timeout=10,
        )
        if r.status_code != 200:
            return {"ok": False, "error": f"Server returned HTTP {r.status_code}"}
        body = r.json()
        rel = body.get("release")
        if not body.get("available") or not rel:
            return {"ok": True, "update_available": False, "current_version": APP_VERSION, "release": None}
        newer = is_newer_version(rel.get("version", "0"), APP_VERSION)
        return {
            "ok": True,
            "update_available": newer,
            "current_version": APP_VERSION,
            "release": rel,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _clean_relaunch_env() -> dict:
    """
    Returns a copy of the current environment WITHOUT the PyInstaller one-file runtime variables.

    Without this, the relaunched tracker inherits the OLD process's temp folder path (_MEIxxxxx),
    which is deleted when the old tracker exits — causing the
    'Failed to load Python DLL ...\\_MEIxxxxx\\python312.dll' alert after an update.
    """
    env = dict(os.environ)
    mei_dir = str(getattr(sys, "_MEIPASS", "") or "").lower()
    for key in list(env.keys()):
        upper = key.upper()
        if upper.startswith("_PYI_") or upper == "_MEIPASS2":
            env.pop(key, None)
            continue
        # Drop any variable pointing into the old (soon-deleted) _MEI temp folder (e.g. TCL_LIBRARY / TK_LIBRARY)
        if mei_dir and mei_dir in str(env.get(key, "")).lower() and upper != "PATH":
            env.pop(key, None)
    # Official PyInstaller (>= 6.9) switch: child PyInstaller apps start as a brand-new independent instance
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def stage_and_launch_safe_update(release: dict, on_status=None, on_progress=None) -> tuple[bool, str]:
    """
    5-Step Safe Update with Live Progress & Automatic Relaunch:
      1. Stream-download package (.zip or .exe) into data/updates/staging/ with live % progress
      2. Verify SHA-256 checksum (if provided in manifest)
      3. Back up current installation (ZIP mode) or prepare silent per-user installer (EXE mode)
      4. Spawn detached apply_update.bat that swaps files after current PID exits
      5. Automatically relaunch the updated tracker (or fall back to previous EXE on failure)
    """
    def _notify(msg: str, pct: int | None = None):
        logging.info(f"[SafeUpdater] {msg}")
        if on_status:
            try:
                on_status(msg)
            except Exception:
                pass
        if on_progress and pct is not None:
            try:
                on_progress(int(pct), msg)
            except Exception:
                pass

    version = str(release.get("version") or "").strip()
    url = str(release.get("download_url") or "").strip()
    pkg_type = str(release.get("package_type") or "zip").strip().lower()
    expected_sha = str(release.get("sha256") or "").strip().lower()

    if not version or not url:
        return False, "Invalid release manifest (missing version or download_url)."

    staging_dir = UPDATES_DIR / f"staging_{version}"
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    ext = ".exe" if pkg_type == "exe" else ".zip"
    pkg_path = staging_dir / f"update_{version}{ext}"

    # 1. Stream-download to staging with live progress
    _notify(f"Downloading v{version}...", 2)
    try:
        with requests.get(url, stream=True, timeout=180) as resp:
            if resp.status_code != 200:
                return False, f"Download failed with HTTP {resp.status_code}"
            total_bytes = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            last_pct = 0
            with open(pkg_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=131072):
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total_bytes > 0:
                            pct = min(92, max(2, int((downloaded * 92) / total_bytes)))
                            if pct != last_pct:
                                last_pct = pct
                                mb_done = downloaded / (1024 * 1024)
                                mb_tot = total_bytes / (1024 * 1024)
                                _notify(f"Downloading v{version} — {mb_done:.1f} / {mb_tot:.1f} MB ({pct}%)", pct)
    except Exception as e:
        return False, f"Download error: {e}"

    if not pkg_path.exists() or pkg_path.stat().st_size < 128:
        return False, "Downloaded update file is empty or incomplete."

    # 2. Verify SHA-256
    if expected_sha:
        _notify("Verifying SHA-256 integrity...", 95)
        actual_sha = _sha256_file(pkg_path)
        if actual_sha != expected_sha:
            return False, f"Checksum mismatch! Expected {expected_sha[:12]}..., got {actual_sha[:12]}..."

    # 3. Prepare extracted staging & backup paths
    is_frozen = getattr(sys, "frozen", False)
    app_root = Path(sys.executable).resolve().parent if is_frozen else Path(__file__).resolve().parent.parent
    backup_dir = UPDATES_DIR / f"backup_v{APP_VERSION}"
    pid = os.getpid()

    if pkg_type == "zip":
        extract_dir = staging_dir / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(pkg_path, "r") as zf:
                zf.extractall(extract_dir)
        except Exception as e:
            return False, f"Invalid ZIP package: {e}"

        # Support either top-level `src/` inside ZIP or direct files inside ZIP
        source_payload = extract_dir / "src" if (extract_dir / "src").is_dir() else extract_dir
        target_dir = app_root if is_frozen else (app_root / "src")

        _notify(f"Backing up current v{APP_VERSION}...", 97)
        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
        shutil.copytree(target_dir, backup_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

        relaunch_cmd = (
            f'start "" "{sys.executable}"'
            if is_frozen
            else f'start "" "{sys.executable}" -m src.ui_app'
        )
        process_img = Path(sys.executable).name

        bat_path = UPDATES_DIR / "apply_update.bat"
        bat_content = f"""@echo off
setlocal
set "PYINSTALLER_RESET_ENVIRONMENT=1"
echo [Bidwinners SafeUpdater] Waiting for tracker PID {pid} to exit...
:waitloop
tasklist /FI "PID eq {pid}" 2>NUL | find /I "{pid}" >NUL
if "%ERRORLEVEL%"=="0" (
    timeout /t 1 /nobreak >NUL
    goto waitloop
)
echo [Bidwinners SafeUpdater] Applying v{version}...
xcopy /E /Y /Q "{source_payload}\\*" "{target_dir}\\" >NUL
if errorlevel 1 (
    echo [Bidwinners SafeUpdater] Copy failed! Restoring backup v{APP_VERSION}...
    xcopy /E /Y /Q "{backup_dir}\\*" "{target_dir}\\" >NUL
)
cd /d "{app_root}"
{relaunch_cmd}
timeout /t 6 /nobreak >NUL
tasklist /FI "IMAGENAME eq {process_img}" 2>NUL | find /I "{process_img}" >NUL
if errorlevel 1 (
    echo [Bidwinners SafeUpdater] Health check failed! Rolling back to v{APP_VERSION}...
    xcopy /E /Y /Q "{backup_dir}\\*" "{target_dir}\\" >NUL
    {relaunch_cmd}
)
endlocal
"""
        bat_path.write_text(bat_content, encoding="utf-8")
    else:
        # EXE installer mode (per-user silent install — explicit /DIR, no UAC prompt, logged & guaranteed relaunch!)
        _notify(f"Installing v{version} & restarting automatically...", 98)
        user_install_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Bidwinners Tracker"
        user_install_exe = user_install_dir / "BidwinnersTrackerV2.exe"
        fallback_exe = str(sys.executable) if is_frozen else str(user_install_exe)
        apply_log = UPDATES_DIR / "apply_update.log"
        inno_log = UPDATES_DIR / f"inno_install_v{version}.log"
        bat_path = UPDATES_DIR / "apply_update.bat"
        bat_content = f"""@echo off
setlocal
set "PYINSTALLER_RESET_ENVIRONMENT=1"
echo [%date% %time%] Waiting for tracker PID {pid} to exit... > "{apply_log}"
set /a tries=0
:waitloop
tasklist /FI "PID eq {pid}" 2>NUL | find /I "{pid}" >NUL
if "%ERRORLEVEL%"=="0" (
    set /a tries+=1
    if %tries% GEQ 20 goto forcekill
    timeout /t 1 /nobreak >NUL
    goto waitloop
)
goto runinstaller
:forcekill
echo [%date% %time%] Force-closing PID {pid}... >> "{apply_log}"
taskkill /F /PID {pid} >NUL 2>&1
timeout /t 1 /nobreak >NUL
:runinstaller
echo [%date% %time%] Running silent installer v{version} into "{user_install_dir}"... >> "{apply_log}"
"{pkg_path}" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /DIR="{user_install_dir}" /LOG="{inno_log}"
echo [%date% %time%] Installer exited with code %ERRORLEVEL% >> "{apply_log}"
timeout /t 1 /nobreak >NUL
if exist "{user_install_exe}" (
    echo [%date% %time%] Relaunching "{user_install_exe}" >> "{apply_log}"
    start "" "{user_install_exe}"
) else if exist "{fallback_exe}" (
    echo [%date% %time%] Fallback relaunch "{fallback_exe}" >> "{apply_log}"
    start "" "{fallback_exe}"
)
endlocal
"""
        bat_path.write_text(bat_content, encoding="utf-8")

    # 4. Launch detached updater helper (use CREATE_NO_WINDOW only — combining with DETACHED_PROCESS can break cmd.exe!)
    _notify(f"Installing v{version} & restarting...", 100)
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        ["cmd.exe", "/c", str(bat_path)],
        creationflags=creation_flags,
        close_fds=True,
        env=_clean_relaunch_env(),
    )
    return True, f"Update v{version} staged and verified. Restarting tracker..."
