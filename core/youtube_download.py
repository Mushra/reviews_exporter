import threading
from pathlib import Path

import yt_dlp
from yt_dlp.utils import DownloadError

from core.cancellation import PipelineCancelled, check_cancelled
from core.ffmpeg import get_ffmpeg_path
from core.filesystem import slugify_segment
from core.logger import Logger
from core.youtube_api import parse_video_id


logger = Logger(__name__)


# Above this estimated total size the UI asks for confirmation.
HEAVY_DOWNLOAD_BYTES = 2 * 1024 ** 3

WATCH_URL = "https://www.youtube.com/watch?v={video_id}"


class VideoDownloadError(Exception):
    pass


def _base_options() -> dict:

    options = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
    }

    ffmpeg = get_ffmpeg_path()

    if ffmpeg:
        options["ffmpeg_location"] = ffmpeg

    return options


# =============================================================
# Available qualities
# =============================================================

def _format_size(fmt: dict):

    return fmt.get("filesize") or fmt.get("filesize_approx")


def fetch_formats(video_id: str) -> dict:
    """
    Return {"heights": [2160, 1080, ...], "videos": {height: size}, "audio": size}
    sizes are bytes (None when unknown).
    """

    try:

        with yt_dlp.YoutubeDL(
            {**_base_options(), "skip_download": True}
        ) as ydl:

            info = ydl.extract_info(
                WATCH_URL.format(video_id=video_id),
                download=False,
            )

    except DownloadError as error:

        raise VideoDownloadError(str(error)) from error

    videos = {}
    audio_size = None

    for fmt in info.get("formats", []):

        height = fmt.get("height")
        size = _format_size(fmt)

        if fmt.get("vcodec") not in (None, "none") and height:

            if height not in videos or (size or 0) > (videos[height] or 0):
                videos[height] = size

        elif fmt.get("acodec") not in (None, "none") and fmt.get("vcodec") in (None, "none"):

            if size and (audio_size is None or size > audio_size):
                audio_size = size

    return {
        "heights": sorted(videos, reverse=True),
        "videos": videos,
        "audio": audio_size,
    }


def estimate_size(formats: dict, max_height: int | None):
    """Estimated download size (bytes) at the given cap, None if unknown."""

    videos = formats.get("videos") or {}

    eligible = [
        height for height in videos
        if max_height is None or height <= max_height
    ]

    if not eligible:
        return None

    video_size = videos[max(eligible)]

    if not video_size:
        return None

    return video_size + (formats.get("audio") or 0)


# =============================================================
# Download
# =============================================================

def _format_selector(max_height: int | None) -> str:

    if max_height is None:
        return "bv*+ba/b"

    return f"bv*[height<={max_height}]+ba/b[height<={max_height}]"


def download_video(
    game: str,
    video_url_or_id: str,
    destination_folder: str,
    max_height: int | None = None,
    channel_title: str | None = None,
    video_title: str | None = None,
    progress_callback=None,
    cancel_event: threading.Event | None = None,
) -> str:
    """
    Download one video (best quality up to max_height, merged to mp4)
    into destination_folder/<game>/. Returns the output file path.
    """

    def report(message, ratio=None):

        if progress_callback:
            progress_callback(message, ratio=ratio)

    video_id = parse_video_id(video_url_or_id)

    if not video_id:
        raise VideoDownloadError(f"Invalid YouTube URL/ID : {video_url_or_id}")

    if not get_ffmpeg_path():
        raise VideoDownloadError(
            "ffmpeg not found - required to merge video and audio streams"
        )

    destination = Path(destination_folder) / game
    destination.mkdir(parents=True, exist_ok=True)

    channel_slug = slugify_segment(channel_title) or "unknown-channel"
    title_slug = slugify_segment(video_title) or video_id

    stem = f"{game}_youtube_{channel_slug}_{title_slug}_video"

    template = str(destination / f"{stem}_%(height)sp.%(ext)s")

    # '%' in the folder path must not be read as a template field.
    template = template.replace(
        str(destination), str(destination).replace("%", "%%")
    )

    state = {"finished": 0}

    def hook(data):

        check_cancelled(cancel_event)

        streams = len(
            (data.get("info_dict") or {}).get("requested_formats") or [1]
        )

        if data.get("status") == "finished":

            state["finished"] += 1

            return

        if data.get("status") != "downloading":
            return

        total = data.get("total_bytes") or data.get("total_bytes_estimate")

        if not total:
            return

        fraction = (data.get("downloaded_bytes") or 0) / total

        ratio = min((state["finished"] + fraction) / streams, 0.99)

        report(f"Video {video_id} : downloading {ratio:.0%}", ratio=ratio)

    options = {
        **_base_options(),
        "format": _format_selector(max_height),
        "format_sort": ["res", "ext:mp4:m4a"],
        "merge_output_format": "mp4",
        "outtmpl": template,
        "progress_hooks": [hook],
        "overwrites": False,
    }

    label = "best quality" if max_height is None else f"up to {max_height}p"

    logger.info(f"Downloading video {video_id} ({label}) -> {destination}")

    report(f"Video {video_id} : starting download ({label})...", ratio=0.0)

    try:

        with yt_dlp.YoutubeDL(options) as ydl:

            info = ydl.extract_info(
                WATCH_URL.format(video_id=video_id),
                download=True,
            )

            output = ydl.prepare_filename(info)

    except PipelineCancelled:

        raise

    except DownloadError as error:

        if cancel_event is not None and cancel_event.is_set():
            raise PipelineCancelled("Cancelled by user") from error

        raise VideoDownloadError(str(error)) from error

    if not output.lower().endswith(".mp4"):
        output = str(Path(output).with_suffix(".mp4"))

    logger.info(f"Saved video : {output}")

    report(f"Video {video_id} : download complete", ratio=1.0)

    return output
