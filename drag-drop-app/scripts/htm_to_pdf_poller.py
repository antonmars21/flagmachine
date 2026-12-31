#!/usr/bin/env python3
"""Background poller: watch the Sailwave Results folder for new .htm files
and make a .pdf copy of each one next to it, so race results can be uploaded
to the club website (the CMS only accepts images and PDF).

Started by START.bat (with pythonw, no console window) while the Flag
Machine app runs. It exits by itself a few minutes after the app stops.

Configuration is via environment variables (set in START.bat):
  SAILWAVE_RESULTS_DIR     Root Results folder to watch (required).
  SAILWAVE_SEASON_FILTER   Only scan season folders whose name contains this
                           text, to keep scanning cheap. Default: the current
                           season derived from today's date (e.g. "2026-2027"
                           for Oct 2026 - Sep 2027).
  HTM_PDF_POLL_SECONDS     Seconds between scans (default 30).
  HTM_PDF_REQUIRE_APP      "1" (default) = exit when the Flag Machine app
                           (HTM_PDF_APP_URL) has been unreachable continuously
                           for HTM_PDF_APP_GRACE_SECONDS. "0" = never exit
                           (used for manual testing).
  HTM_PDF_APP_URL          App URL to watch (default http://localhost:5000/).
  HTM_PDF_APP_GRACE_SECONDS  How long the app may be down before exiting
                           (default 180, so restart_flask.bat does not
                           kill the poller).
  HTM_PDF_RUN_ONCE        "1" = scan once, convert the backlog, then exit.
  HTM_PDF_LOG             Log file path (default htm_to_pdf_poller.log in
                           the app folder).
  HTM_PDF_BROWSER         Force a specific browser exe for conversion
                           (default: auto-detect Edge, then Brave, then
                           Chrome; each is tried with a timeout until one
                           produces the PDF).

Conversion uses a headless browser's --print-to-pdf (Chromium, open source).
A .htm is (re)converted when its .pdf is missing or older than the .htm.
Files still being written (modified in the last SETTLE_SECONDS) are left
for the next scan.
"""

import ctypes
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

POLL_SECONDS = int(os.environ.get("HTM_PDF_POLL_SECONDS", "30"))
REQUIRE_APP = os.environ.get("HTM_PDF_REQUIRE_APP", "1") == "1"
APP_URL = os.environ.get("HTM_PDF_APP_URL", "http://localhost:5000/")
APP_GRACE_SECONDS = int(os.environ.get("HTM_PDF_APP_GRACE_SECONDS", "180"))
RUN_ONCE = os.environ.get("HTM_PDF_RUN_ONCE", "0") == "1"
SETTLE_SECONDS = 10          # ignore .htm files modified this recently
CONVERT_TIMEOUT_SECONDS = 90  # per browser attempt

APP_DIR = Path(__file__).resolve().parent.parent
LOG_PATH = Path(os.environ.get("HTM_PDF_LOG", str(APP_DIR / "htm_to_pdf_poller.log")))
LOCK_PATH = Path(tempfile.gettempdir()) / "htm_to_pdf_poller.lock"


def log(msg):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def pid_alive(pid):
    """True if a process with this PID exists (Windows)."""
    if pid <= 0:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION, False, pid
    )
    if handle:
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    return False


def take_lock():
    """Single-instance guard. Returns True if this process owns the lock."""
    if LOCK_PATH.exists():
        try:
            old_pid = int(LOCK_PATH.read_text().strip())
        except (ValueError, OSError):
            old_pid = 0
        if old_pid and pid_alive(old_pid):
            log(f"Poller already running (PID {old_pid}) - not starting a second one.")
            return False
    LOCK_PATH.write_text(str(os.getpid()))
    return True


def release_lock():
    try:
        if LOCK_PATH.exists() and LOCK_PATH.read_text().strip() == str(os.getpid()):
            LOCK_PATH.unlink()
    except OSError:
        pass


def current_season_filter():
    """Season folders are named like 2026-2027_Season. The season that
    contains today: Oct-Dec -> YYYY-(YYYY+1), Jan-Sep -> (YYYY-1)-YYYY."""
    now = datetime.now()
    if now.month >= 10:
        return f"{now.year}-{now.year + 1}"
    return f"{now.year - 1}-{now.year}"


def browser_candidates():
    """Headless-browser exes to try, in order, for --print-to-pdf."""
    override = os.environ.get("HTM_PDF_BROWSER")
    if override:
        return [override]
    candidates = []
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", r"C:\Users\Default\AppData\Local")
    # Edge first: proven to work headless on the club PC (Brave headless
    # hangs while the full browser is running).
    candidates += [
        os.path.join(pfx86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"),
    ]
    candidates += [
        os.path.join(local, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
        os.path.join(pf, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
        os.path.join(pfx86, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
    ]
    candidates += [
        os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(pfx86, "Google", "Chrome", "Application", "chrome.exe"),
    ]
    seen = set()
    return [c for c in candidates if c not in seen and not seen.add(c) and os.path.exists(c)]


def convert_htm_to_pdf(htm_path, pdf_path, browsers):
    """Try each browser until one produces a non-trivial PDF. Returns the
    browser exe used, or None on failure."""
    profile_root = Path(tempfile.gettempdir()) / "htm_to_pdf_profiles"
    uri = Path(htm_path).as_uri()
    for exe in browsers:
        name = Path(exe).stem
        profile = profile_root / name
        profile.mkdir(parents=True, exist_ok=True)
        cmd = [
            exe,
            "--headless",
            "--disable-gpu",
            "--no-first-run",
            "--disable-extensions",
            "--no-pdf-header-footer",
            f"--user-data-dir={profile}",
            f"--print-to-pdf={pdf_path}",
            uri,
        ]
        try:
            subprocess.run(
                cmd,
                timeout=CONVERT_TIMEOUT_SECONDS,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            log(f"  {name} timed out after {CONVERT_TIMEOUT_SECONDS}s - trying next browser")
            continue
        except OSError as e:
            log(f"  {name} failed to start: {e} - trying next browser")
            continue
        if pdf_path.exists() and pdf_path.stat().st_size > 1000:
            return exe
        log(f"  {name} produced no PDF - trying next browser")
    return None


def scan_and_convert(results_dir, season_filter, browsers):
    """One scan pass over the matching season folders. Returns number of
    PDFs created/updated."""
    converted = 0
    if not results_dir.is_dir():
        log(f"Watch folder not found: {results_dir}")
        return 0
    season_dirs = [
        d for d in results_dir.iterdir()
        if d.is_dir() and season_filter.lower() in d.name.lower()
    ]
    if not season_dirs:
        log(f"No season folder matching '{season_filter}' under {results_dir}")
        return 0
    now = time.time()
    for season_dir in season_dirs:
        for root, _dirs, files in os.walk(season_dir):
            for fname in files:
                if not fname.lower().endswith((".htm", ".html")):
                    continue
                if fname.startswith(("~", ".")):
                    continue
                htm = Path(root) / fname
                pdf = htm.with_suffix(".pdf")
                try:
                    mtime = htm.stat().st_mtime
                except OSError:
                    continue
                if now - mtime < SETTLE_SECONDS:
                    continue  # still being written; catch it next scan
                if pdf.exists() and pdf.stat().st_mtime >= mtime:
                    continue  # PDF already up to date
                log(f"Converting: {htm}")
                used = convert_htm_to_pdf(htm, pdf, browsers)
                if used:
                    log(f"  -> {pdf.name} ({pdf.stat().st_size} bytes) via {Path(used).name}")
                    converted += 1
                else:
                    log(f"  FAILED: no browser could convert {htm.name}")
    return converted


def app_alive():
    try:
        urllib.request.urlopen(APP_URL, timeout=3)
        return True
    except Exception:
        return False


def main():
    results_dir = Path(os.environ.get(
        "SAILWAVE_RESULTS_DIR", r"C:\Users\Public\Documents\Sailwave\Results"))
    season_filter = os.environ.get("SAILWAVE_SEASON_FILTER") or current_season_filter()

    if not take_lock():
        return 0
    try:
        browsers = browser_candidates()
        if not browsers:
            log("ERROR: no Edge/Brave/Chrome browser found - cannot convert to PDF.")
            return 1
        log(f"Poller started (PID {os.getpid()}). Watching: {results_dir}")
        log(f"Season filter: '{season_filter}' | poll every {POLL_SECONDS}s | "
            f"browsers: {[Path(b).name for b in browsers]}")
        down_since = None
        while True:
            try:
                n = scan_and_convert(results_dir, season_filter, browsers)
                if n:
                    log(f"Scan complete: {n} PDF(s) created/updated.")
            except Exception as e:
                log(f"Scan error: {e}")
            if RUN_ONCE:
                log("RUN_ONCE set - exiting.")
                return 0
            time.sleep(POLL_SECONDS)
            if REQUIRE_APP:
                if app_alive():
                    down_since = None
                else:
                    if down_since is None:
                        down_since = time.time()
                        log(f"Flag Machine app not answering on {APP_URL} - "
                            f"will exit if down for {APP_GRACE_SECONDS}s.")
                    elif time.time() - down_since > APP_GRACE_SECONDS:
                        log("Flag Machine app has been down too long - poller exiting.")
                        return 0
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main())
