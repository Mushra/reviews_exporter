import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

from core.logger import Logger
from core.version import __version__


logger = Logger(__name__)


REPO = "Mushra/reviews_exporter"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
ASSET_NAME = "MetacriticReviewExporter.exe"


class UpdateError(Exception):
    pass


def parse_version(value: str) -> tuple:

    return tuple(int(part) for part in re.findall(r"\d+", value or "")[:3])


def is_frozen() -> bool:

    return bool(getattr(sys, "frozen", False))


def check_for_update(timeout: int = 10) -> dict | None:
    """
    Return {"version", "notes", "asset_url", "page"} when a newer release
    exists, None when up to date. Raises UpdateError when the check fails.
    """

    try:

        response = requests.get(
            RELEASES_URL,
            headers={"Accept": "application/vnd.github+json"},
            timeout=timeout,
        )

        response.raise_for_status()

        release = response.json()

    except Exception as error:

        raise UpdateError(f"Update check failed : {error}") from error

    latest = release.get("tag_name", "")

    if parse_version(latest) <= parse_version(__version__):
        return None

    asset_url = next(
        (
            asset.get("browser_download_url")
            for asset in release.get("assets", [])
            if asset.get("name") == ASSET_NAME
        ),
        None,
    )

    return {
        "version": latest.lstrip("v"),
        "notes": release.get("body") or "",
        "asset_url": asset_url,
        "page": release.get("html_url") or RELEASES_PAGE,
    }


def download_and_install(asset_url: str, progress_callback=None) -> None:
    """
    Download the new exe, then launch a helper script that swaps it in
    once this process has exited and restarts the app.
    The caller must quit the application right after this returns.
    """

    if not is_frozen():
        raise UpdateError("Automatic install only works for the packaged exe")

    current = Path(sys.executable)

    folder = Path(tempfile.mkdtemp(prefix="reviews_exporter_update_"))
    new_exe = folder / ASSET_NAME

    try:

        with requests.get(asset_url, stream=True, timeout=30) as response:

            response.raise_for_status()

            total = int(response.headers.get("Content-Length") or 0)
            done = 0

            with open(new_exe, "wb") as file:

                for chunk in response.iter_content(chunk_size=1024 * 256):

                    file.write(chunk)
                    done += len(chunk)

                    if progress_callback and total:
                        progress_callback(done / total)

    except Exception as error:

        raise UpdateError(f"Download failed : {error}") from error

    script = folder / "apply_update.bat"

    script.write_text(
        "@echo off\r\n"
        "set /a tries=0\r\n"
        ":retry\r\n"
        "ping 127.0.0.1 -n 3 >nul\r\n"
        f'move /Y "{new_exe}" "{current}" >nul 2>&1\r\n'
        "if errorlevel 1 (\r\n"
        "  set /a tries+=1\r\n"
        "  if %tries% LSS 30 goto retry\r\n"
        "  exit /b 1\r\n"
        ")\r\n"
        f'start "" "{current}"\r\n'
        'del "%~f0"\r\n',
        encoding="utf-8",
    )

    environment = dict(os.environ)
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"

    subprocess.Popen(
        ["cmd", "/c", str(script)],
        env=environment,
        creationflags=(
            subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
        ),
        close_fds=True,
    )

    logger.info("Update downloaded - restarting to apply it")
