import re

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QCheckBox,
    QComboBox,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
)

from core.config import get_youtube_api_key
from core.youtube_api import parse_video_id
from core.filesystem import list_existing_projects
from core.youtube_download import (
    HEAVY_DOWNLOAD_BYTES,
    estimate_size,
    fetch_formats,
)
from pipeline.runner import run_youtube_pipeline


# Shown when the available qualities could not be fetched.
FALLBACK_HEIGHTS = [2160, 1440, 1080, 720, 480, 360, 240, 144]


class _FormatsThread(QThread):

    done = Signal(str, object)

    def __init__(self, video_id, parent=None):

        super().__init__(parent)

        self.video_id = video_id

    def run(self):

        try:
            formats = fetch_formats(self.video_id)
        except Exception:
            formats = None

        self.done.emit(self.video_id, formats)


def slugify(value: str) -> str:

    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)

    return value.strip("-") or "youtube-project"


class YoutubeTab(QWidget):

    def __init__(self, parent=None):

        super().__init__(parent)

        self.video_urls = []
        self.formats_cache = {}
        self._format_threads = []

        self._build_ui()

    # -----------------------------------------------------------
    # UI
    # -----------------------------------------------------------

    def _build_ui(self):

        layout = QVBoxLayout()
        layout.setSpacing(10)

        section = QLabel("Project")
        section.setProperty("role", "section")
        layout.addWidget(section)

        self.project_input = QComboBox()
        self.project_input.setEditable(True)
        self.project_input.lineEdit().setPlaceholderText(
            "New project name (e.g. elden-ring-youtube)"
        )
        layout.addWidget(self.project_input)

        project_hint = QLabel(
            "Pick an existing project to add more videos to it, or type a "
            "new name to start one. This only groups the raw/processed data "
            "internally — it's separate from the export folder below."
        )
        project_hint.setProperty("role", "subtitle")
        project_hint.setWordWrap(True)
        layout.addWidget(project_hint)

        self.refresh_project_list()

        section2 = QLabel("Cherry-picked videos")
        section2.setProperty("role", "section")
        layout.addWidget(section2)

        add_row = QHBoxLayout()

        self.video_input = QLineEdit()
        self.video_input.setPlaceholderText("Paste a YouTube URL or ID...")
        self.video_input.returnPressed.connect(self._add_video)

        add_button = QPushButton("Add")
        add_button.setProperty("role", "primary")
        add_button.clicked.connect(self._add_video)

        add_row.addWidget(self.video_input)
        add_row.addWidget(add_button)

        layout.addLayout(add_row)

        self.video_list = QListWidget()
        self.video_list.setMaximumHeight(150)
        layout.addWidget(self.video_list)

        remove_button = QPushButton("Remove selection")
        remove_button.clicked.connect(self._remove_selected)
        layout.addWidget(remove_button)

        section3 = QLabel("Operations")
        section3.setProperty("role", "section")
        layout.addWidget(section3)

        self.extract_comments = QCheckBox("Extract comments")
        self.process_comments = QCheckBox("Process comments")

        for checkbox in [self.extract_comments, self.process_comments]:
            checkbox.setChecked(True)
            layout.addWidget(checkbox)

        self.extract_transcripts = QCheckBox("Extract transcripts")
        self.process_transcripts = QCheckBox("Process transcripts")

        for checkbox in [self.extract_transcripts, self.process_transcripts]:
            checkbox.setChecked(False)
            layout.addWidget(checkbox)

        self.download_video = QCheckBox(
            "Download video (saved in the export folder)"
        )
        self.download_video.toggled.connect(self._on_download_toggled)
        layout.addWidget(self.download_video)

        quality_row = QHBoxLayout()

        quality_label = QLabel("Quality")

        self.quality_combo = QComboBox()
        self.quality_combo.setEnabled(False)

        self.quality_status = QLabel()
        self.quality_status.setProperty("role", "subtitle")

        quality_row.addWidget(quality_label)
        quality_row.addWidget(self.quality_combo)
        quality_row.addWidget(self.quality_status)
        quality_row.addStretch()

        layout.addLayout(quality_row)

        self._rebuild_quality_options()

        self.key_status = QLabel()
        self.key_status.setProperty("role", "subtitle")
        layout.addWidget(self.key_status)

        self.refresh_key_status()

        layout.addStretch()

        self.setLayout(layout)

    # -----------------------------------------------------------
    # Project selection
    # -----------------------------------------------------------

    def refresh_project_list(self):

        current = self.project_input.currentText()

        self.project_input.blockSignals(True)

        self.project_input.clear()
        self.project_input.addItems(list_existing_projects())

        self.project_input.setCurrentText(current)

        self.project_input.blockSignals(False)

    # -----------------------------------------------------------
    # Video list management
    # -----------------------------------------------------------

    def _add_video(self):

        text = self.video_input.text().strip()

        if not text:
            return

        video_id = parse_video_id(text)

        if not video_id:

            QMessageBox.warning(
                self,
                "Invalid URL",
                "Unrecognized YouTube URL or ID.",
            )

            return

        if text in self.video_urls:

            self.video_input.clear()

            return

        self.video_urls.append(text)

        item = QListWidgetItem(f"{text}  →  {video_id}")

        self.video_list.addItem(item)

        self.video_input.clear()

        self._ensure_formats(video_id)

    def _remove_selected(self):

        for item in self.video_list.selectedItems():

            row = self.video_list.row(item)

            self.video_list.takeItem(row)

            del self.video_urls[row]

        self._rebuild_quality_options()

    # -----------------------------------------------------------
    # Video download quality
    # -----------------------------------------------------------

    def _video_ids(self):

        return [
            video_id
            for video_id in (parse_video_id(url) for url in self.video_urls)
            if video_id
        ]

    def _on_download_toggled(self, checked):

        self.quality_combo.setEnabled(checked)

        if checked:

            for video_id in self._video_ids():
                self._ensure_formats(video_id)

        self._rebuild_quality_options()

    def _ensure_formats(self, video_id):

        if not self.download_video.isChecked():
            return

        if video_id in self.formats_cache:
            return

        self.formats_cache[video_id] = None

        thread = _FormatsThread(video_id, self)
        thread.done.connect(self._on_formats_ready)
        thread.finished.connect(
            lambda t=thread: self._format_threads.remove(t)
            if t in self._format_threads else None
        )

        self._format_threads.append(thread)

        thread.start()

        self._rebuild_quality_options()

    def _on_formats_ready(self, video_id, formats):

        # None = fetch failed; keep a marker so it is not retried endlessly.
        self.formats_cache[video_id] = formats or {"failed": True}

        self._rebuild_quality_options()

    def _rebuild_quality_options(self):

        ids = self._video_ids()

        pending = [v for v in ids if self.formats_cache.get(v) is None
                   and self.download_video.isChecked()]

        heights = set()
        failed = False

        for video_id in ids:

            formats = self.formats_cache.get(video_id)

            if not formats:
                continue

            if formats.get("failed"):
                failed = True
                continue

            heights.update(formats.get("heights", []))

        if failed and not heights:
            heights = set(FALLBACK_HEIGHTS)

        previous = self.quality_combo.currentData()

        self.quality_combo.blockSignals(True)

        self.quality_combo.clear()
        self.quality_combo.addItem("Best available", None)

        for height in sorted(heights, reverse=True):
            self.quality_combo.addItem(f"{height}p", height)

        index = self.quality_combo.findData(previous)
        self.quality_combo.setCurrentIndex(max(index, 0))

        self.quality_combo.blockSignals(False)

        if pending:
            self.quality_status.setText("checking available qualities...")
        elif failed:
            self.quality_status.setText(
                "could not read qualities for some videos"
            )
        else:
            self.quality_status.setText("")

    def _confirm_heavy_download(self, max_height):

        total = 0
        unknown = 0

        for video_id in self._video_ids():

            formats = self.formats_cache.get(video_id)

            size = estimate_size(formats, max_height) if (
                formats and not formats.get("failed")
            ) else None

            if size:
                total += size
            else:
                unknown += 1

        if total < HEAVY_DOWNLOAD_BYTES:
            return True

        note = (
            f"\n({unknown} video(s) with unknown size not counted.)"
            if unknown else ""
        )

        answer = QMessageBox.question(
            self,
            "Large download",
            f"The selected videos weigh about {total / 1024 ** 3:.1f} GB "
            f"in total.{note}\n\nContinue? You can pick a lower quality "
            "to reduce the size.",
        )

        return answer == QMessageBox.StandardButton.Yes

    # -----------------------------------------------------------
    # Settings
    # -----------------------------------------------------------

    def refresh_key_status(self):

        if get_youtube_api_key():
            self.key_status.setText("YouTube API key : configured")
        else:
            self.key_status.setText(
                "YouTube API key : not configured (see Settings ⚙)"
            )

    # -----------------------------------------------------------
    # Pipeline request
    # -----------------------------------------------------------

    def get_request(self, destination_folder):

        project = self.project_input.currentText().strip()

        if not project:

            QMessageBox.warning(
                self,
                "Missing project name",
                "Please enter a project name.",
            )

            return None

        if not self.video_urls:

            QMessageBox.warning(
                self,
                "No video",
                "Please add at least one YouTube video.",
            )

            return None

        api_key = get_youtube_api_key()

        if not api_key:

            QMessageBox.warning(
                self,
                "Missing API key",
                "Configure your YouTube API key in Settings ⚙.",
            )

            return None

        download = self.download_video.isChecked()
        quality = self.quality_combo.currentData() if download else None

        if download and not destination_folder:

            QMessageBox.warning(
                self,
                "No export folder",
                "Choose an export folder: videos are saved there.",
            )

            return None

        if download and not self._confirm_heavy_download(quality):
            return None

        game_slug = project if project in list_existing_projects() else slugify(project)

        kwargs = {
            "game": game_slug,
            "video_urls": list(self.video_urls),
            "api_key": api_key,
            "extract": self.extract_comments.isChecked(),
            "process": self.process_comments.isChecked(),
            "extract_transcripts": self.extract_transcripts.isChecked(),
            "process_transcripts": self.process_transcripts.isChecked(),
            "destination_folder": destination_folder,
            "download_video": download,
            "video_quality": quality,
        }

        return {"func": run_youtube_pipeline, "kwargs": kwargs, "game": game_slug}

    def set_running(self, running):

        self.project_input.setEnabled(not running)
        self.video_input.setEnabled(not running)
        self.video_list.setEnabled(not running)
        self.extract_comments.setEnabled(not running)
        self.process_comments.setEnabled(not running)
        self.extract_transcripts.setEnabled(not running)
        self.process_transcripts.setEnabled(not running)
        self.download_video.setEnabled(not running)
        self.quality_combo.setEnabled(
            not running and self.download_video.isChecked()
        )
