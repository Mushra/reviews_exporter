import shutil
import sys
from pathlib import Path

from core.paths import get_project_root


def get_ffmpeg_path() -> str | None:
    """
    Locate ffmpeg: the copy bundled in the PyInstaller exe first,
    then vendor/ in the repo, then the system PATH.
    """

    candidates = []

    if getattr(sys, "frozen", False):
        candidates.append(Path(getattr(sys, "_MEIPASS", "")) / "ffmpeg.exe")

    candidates.append(get_project_root() / "vendor" / "ffmpeg.exe")

    for candidate in candidates:

        if candidate.is_file():
            return str(candidate)

    return shutil.which("ffmpeg")
