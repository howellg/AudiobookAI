#!/usr/bin/env python3
"""AudiobookAI Studio V3 — local desktop frontend for V7 Smooth Chatterbox.

Place this file, epub_to_audiobook_v7_studio.py and
 test_five_minutes_v7_smooth.py in ~/AudiobookAI/scripts/.

Dependencies (in the existing Chatterbox venv):
    uv pip install PySide6 ebooklib beautifulsoup4 lxml mysql-connector-python
    uv pip install keyring  # optional: secure KDE Wallet credential storage

SQLite stays the crash-safe source of truth. A dedicated MySQL schema is a
queryable mirror, so MySQL outages do not interrupt narration or the queue.
"""

# MAINTAINER NOTE: Current PySide6 desktop application for importing EPUBs, queueing narration, reviewing audio, and managing optional sync.
from __future__ import annotations

from audiobookai_insights import Run

import importlib.util
import hashlib
import io
import os
import secrets
import urllib.parse
import zipfile
import json
import fcntl
import re
import sys
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import Qt, QProcess, QTimer, QUrl, QSettings, Signal
from PySide6.QtGui import QDesktopServices, QFont, QKeySequence, QShortcut, QPalette
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QMainWindow, QMessageBox, QFileDialog, QInputDialog, QPlainTextEdit,
    QProgressBar, QPushButton, QSlider, QSpinBox, QSplitter, QStackedWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget, QAbstractItemView, QLineEdit, QScrollArea,
)

from audiobookai_storage import (Store, read_config, write_config,
                                  lookup_password, save_password)
from audiobookai_mysql_proxy import MySQLMirror
from audiobookai_convenience import (parse_section_ranges, job_category,
                                     estimate_audio_duration, part_export_basename)
from audiobookai_voices import (DEFAULT_VOICE, VOICE_DIR, SNAPSHOT_DIR, voice_choices,
                                import_voice, freeze_voice, voice_name)
from audiobookai_acting import recorded_folders, delivery_label
from audiobookai_cache_manager import (
    operation_busy as cache_manager_busy, EVENT_PREFIX as CACHE_EVENT_PREFIX,
    SUMMARY as CACHE_MANAGER_SUMMARY,
)
from audiobookai_editor import ChunkEditor
from audiobookai_fullbook import (collect_export_groups, verify_export_group,
                                  recorded_export_indices,
                                  export_coverage, export_coverage_message,
                                  compact_section_ranges)
from audiobookai_archive import edition_info, save_edition, audio_duration
from audiobookai_integrity import inspect_book, inspect_complete_m4b
from audiobookai_readalong import read_chapter, chunk_at, clamp_resume_ms
from audiobookai_gui_throttle import (progress_snapshot, routine_speech_log,
                                      chunk_source_log, BufferedGenerationLog)
from audiobookai_headless import headless_runner_active
from audiobookai_cache import cache_preflight
from audiobookai_mobile import MobileBridge, MobileHTTPServer, DEFAULT_PORT
from audiobookai_queue_activity import QueueActivity
from audiobookai_ntfy import NtfyPublisher, CONFIG_PATH as NTFY_CONFIG_PATH
from audiobookai_reliability import (
    append_diagnostic, check_resume_job, create_metadata_backup,
    diagnostic_hint, job_log_path, latest_backup, verify_metadata_backup,
)
from audiobookai_quality import quality_preflight, EVENT_PREFIX as QC_EVENT_PREFIX
from audiobookai_quality_review import (load_states as load_quality_states,
    status_of as quality_issue_status, set_status as set_quality_status,
    counts as quality_review_counts)
from audiobookai_pronunciation import (
    scoped_rules, effective_rules, save_rule, delete_rule, apply_rules,
    snapshot_for_job, snapshot_path_for_job,
)

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
CONVERTER_FILE = SCRIPTS / 'epub_to_audiobook_v7_studio.py'
DB_FILE = ROOT / 'output' / 'audiobookai_studio.sqlite3'
CACHE_DIR = ROOT / 'output' / 'narration_cache_v2'
STORY_RE = re.compile(r'^\s*(?:chapter|chap\.?|book|part)\s+(?:\d+|[IVXLCDM]+)(?:\b|[.:—–-])', re.I)
EVENT_PREFIX = 'AUDIOBOOKAI_EVENT '


class QueueTableWidget(QTableWidget):
    """Request a queue reorder without letting Qt move or delete table items.

    The table represents SQLite rows and is not its own authoritative model.
    QTableWidget's native InternalMove implementation removes source cells
    *after* dropEvent returns on a successful MoveAction. A manual refresh made
    during dropEvent is therefore too early, causing phantom blank rows.
    """

    reorder_requested = Signal(int, int)  # job ID, zero-based destination row
    drag_finished = Signal()

    def __init__(self, parent=None):
        super().__init__(0, 8, parent)
        self._dragged_job_id = None
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        # A copy-only drag signals an intended reorder, never a native row
        # removal or duplication. SQLite and refresh_jobs own actual changes.
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(True)

    def startDrag(self, supported_actions):
        """Freeze the source ID and prohibit Qt's destructive MoveAction."""
        row = self.currentRow()
        first = self.item(row, 0) if row >= 0 else None
        status = self.item(row, 4) if row >= 0 else None
        if (first is None or status is None or
                status.text().casefold() != 'queued' or not self.dragEnabled()):
            return
        self._dragged_job_id = first.data(Qt.UserRole)
        if self._dragged_job_id is None:
            return
        try:
            # Never pass Qt.MoveAction: QAbstractItemView::startDrag removes
            # source cells after a successful move, *after* dropEvent returns.
            super().startDrag(Qt.CopyAction)
        finally:
            self._dragged_job_id = None
            # Also heal the view after Qt's nested drag loop has exited.
            self.drag_finished.emit()

    def dropEvent(self, event):
        """Interpret where the queued ID was dropped; do not mutate items."""
        job_id = self._dragged_job_id
        if event.source() is not self or job_id is None or not self.dragEnabled():
            event.ignore()
            return
        source = next((r for r in range(self.rowCount())
                       if (self.item(r, 0) is not None and
                           self.item(r, 0).data(Qt.UserRole) == job_id)), -1)
        if source < 0 or self.isRowHidden(source):
            event.ignore()
            return

        point = event.position().toPoint()
        row = self.rowAt(point.y())
        if row < 0:
            # Dropping in empty viewport space below the last visible item
            # appends the row, while an above-viewport drop prepends it.
            destination = 0 if point.y() < 0 else self.rowCount()
        else:
            rect = self.visualRect(self.model().index(row, 0))
            destination = row + int(point.y() > rect.center().y())
        # Drop coordinates indicate an insertion slot, before the source row
        # would be removed; Store.move_job expects its final zero-based index.
        if destination > source:
            destination -= 1
        destination = max(0, min(destination, self.rowCount() - 1))
        if destination != source:
            self.reorder_requested.emit(int(job_id), destination)
        # Never accept a MoveAction: Qt would erase source cells after this
        # handler, even though SQLite already saved and redrew the new order.
        event.setDropAction(Qt.CopyAction)
        event.accept()


def post_optional_alert(controller, event):
    """Optional notifications must not affect isolated queue controllers or GUI tests."""
    notify = getattr(controller, 'notify_ntfy', None)
    if notify is not None:
        notify(event)


def queue_progress_text(done, total, *, complete=False):
    """Format the whole percentage of narration chunks completed."""
    if complete:
        return '100%'
    return f'{min(100, 100 * done // total)}%' if total else '—'


def fmt_seconds(seconds):
    """Format a number of elapsed or estimated seconds for progress labels."""
    if seconds is None:
        return '—'
    secs = max(0, int(seconds))
    hours, rem = divmod(secs, 3600)
    mins, sec = divmod(rem, 60)
    return f'{hours}h {mins:02}m' if hours else f'{mins}m {sec:02}s'


def fmt_size(n):
    """Render a byte count in human-readable binary units."""
    n = float(n)
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if n < 1024 or unit == 'TiB':
            return f'{n:.1f} {unit}'
        n /= 1024


def size_on_disk(folder):
    """Sum sizes of files below a folder for the storage display."""
    if not folder.is_dir():
        return 0
    return sum(p.stat().st_size for p in folder.rglob('*') if p.is_file())


def load_converter():
    """Load the current Studio EPUB converter without importing TTS at GUI startup."""
    if not CONVERTER_FILE.is_file():
        raise FileNotFoundError(f'Missing backend: {CONVERTER_FILE}')
    spec = importlib.util.spec_from_file_location('audiobookai_v7_studio_backend', CONVERTER_FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def title_label(text, size=20):
    """Create a consistent bold page heading with the requested font size."""
    label = QLabel(text)
    font = QFont()
    font.setPointSize(size)
    font.setBold(True)
    label.setFont(font)
    return label


def mk_button(label, handler, tooltip=None):
    """Build a button and connect its action to a Qt signal."""
    btn = QPushButton(label)
    btn.clicked.connect(handler)
    if tooltip:
        btn.setToolTip(tooltip)
    return btn


def item(text, data=None, checked=None):
    """Build a read-only table cell, optionally with stored data or a checkbox."""
    it = QTableWidgetItem(str(text))
    if data is not None:
        it.setData(Qt.UserRole, data)
    if checked is not None:
        it.setFlags((it.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsEditable)
        it.setCheckState(Qt.Checked if checked else Qt.Unchecked)
    else:
        it.setFlags(it.flags() & ~Qt.ItemIsEditable)
    return it


def mobile_previous(store, book_id):
    rows = [dict(row) for row in store.jobs() if row['book_id'] == book_id]
    for row in store.completed_parts(book_id):
        receipt = dict(row)
        receipt['id'] = receipt.get('source_job_id') or 0
        rows.append(receipt)
    return max(rows, key=lambda row: row['id'], default=None)


class Studio(QMainWindow):
    """Main Qt window coordinating the local library, queue, subprocesses, and review UI."""
    def __init__(self):
        """Create the window, restore saved preferences, open SQLite, and wire the pages and timers."""
        super().__init__()
        self.setWindowTitle('AudiobookAI Studio — V3.2.0')
        self.resize(1330, 900)
        self.prefs = QSettings('AudiobookAI', 'Studio')
        # Notification configuration is an ignored, mode-0600 local file.
        # A broken notification config must never prevent Studio from opening.
        self.notification_init_error = ''
        try:
            self.notifier = NtfyPublisher(path=NTFY_CONFIG_PATH)
        except (OSError, ValueError) as exc:
            self.notifier = None
            self.notification_init_error = str(exc)[:200]
        self.mobile_bridge = MobileBridge()
        self.mobile_http = None
        self.mobile_token = str(self.prefs.value('mobile/access_key', '') or '')
        if len(self.mobile_token) < 24:
            self.mobile_token = secrets.token_urlsafe(32)
            self.prefs.setValue('mobile/access_key', self.mobile_token)
        # SQLite owns queue state; MySQL is only a separately synchronized copy.
        self.store = Store(DB_FILE)
        self.store.on_change = self.mark_mysql_dirty
        self._history_scanned = set()
        self.mysql_cfg = read_config()['mysql']
        self.mysql_password = lookup_password(self.mysql_cfg)
        self.mysql_mirror = None
        self.mysql_retry_after = 0.0
        self.mysql_sync_pending = False
        self.last_progress_save = 0.0
        self._queue_progress_text = None
        self.last_progress_chunks = 0
        self.converter = None
        self.current_book_id = None
        self.sections = []
        self._remote_review = None
        self.book_cache = {}
        # The converter runs in another process; UI callbacks only consume its status.
        self.proc = None
        self.active_job_id = None
        self.stop_requested = False
        self.run_queue = False
        self.queue_activity = QueueActivity()
        # Storage waits never change the SQLite job status. No QProcess exists
        # while the required external cache volume is unavailable.
        self.storage_waiting = False
        self.storage_wait_queue = False
        self.storage_wait_job_id = None
        self.storage_last_warning = None
        self.buffer = ''
        self.plan = {}
        self.done_chunks = {}
        self.saved_chapters = set()
        self.total_chunks = 0
        self.chunk_durations = deque(maxlen=40)
        # Includes fast cache hits, unlike the legacy generated-only ETA sample.
        self.recent_chunk_durations = deque(maxlen=120)
        self.current_section = None
        self.current_chunk = 0
        self.current_total = 0
        self.started_at = None
        self.last_output_path = None
        self.exporting = False
        self.review_manifest = {}
        self.full_export_proc = None
        self.full_export_target = None
        self.full_export_confirmed_path = None
        self.full_export_buffer = ''
        self.full_export_started_at = None
        self.full_export_percent = 0
        self.full_export_encoded_seconds = 0.0
        self.full_export_total_seconds = 0.0
        self.full_export_speed = None
        self.archive_proc = None
        self.model_proc = None
        self.model_action = None
        self.cache_process = None
        self.cache_worker_action = None
        self.cache_worker_buffer = ''
        self.cache_worker_error = ''
        self.cache_worker_result = None
        self.cache_preview_id = None
        self.cache_preview_report = None
        self.archive_output = None
        self.archive_groups = []
        self._progress_last_values = {}
        self.active_job_log = None
        self.diagnostic_lines = deque(maxlen=40)
        self.generation_logs = BufferedGenerationLog()
        self.log_detailed = self.prefs.value('detailed_generation_log', False, type=bool)
        self.backup_dir = ROOT / 'output' / 'metadata_backups'
        self.diagnostic_dir = ROOT / 'output' / 'diagnostics'
        # Jobs recorded during this GUI session are scanned only after queue
        # generation has finished. Never scan while Chatterbox owns the GPU.
        self.auto_quality_completed = {}
        self.auto_quality_pending = []
        self.auto_quality_scanning = False
        self.auto_quality_attention = 0
        self.auto_quality_failed = 0
        self.auto_quality_cancelled = False
        self.auto_quality_restart_queue = False
        self.auto_quality_restart_selected = None

        main = QWidget()
        self.setCentralWidget(main)
        root = QHBoxLayout(main)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(205)
        nav = QVBoxLayout(sidebar)
        nav.setContentsMargins(16, 23, 16, 18)
        nav.setSpacing(7)
        nav.addWidget(title_label('AudiobookAI', 16))
        version = QLabel('STUDIO  /  V3.2.0 · V7 SMOOTH')
        version.setObjectName('muted')
        nav.addWidget(version)
        nav.addSpacing(20)
        self.nav = []
        for i, name in enumerate(['Library', 'Generate', 'Queue', 'Review audio', 'Settings', 'Quality Control', 'Pronunciation', 'Archive', 'Read Along', 'Finish Book']):
            btn = QPushButton(name)
            btn.setObjectName('navButton')
            btn.setCheckable(True)
            btn.clicked.connect(lambda _checked=False, index=i: self.change_page(index))
            nav.addWidget(btn)
            self.nav.append(btn)
        nav.addStretch(1)
        self.backend_status = QLabel('Engine: V7 Smooth')
        self.backend_status.setObjectName('muted')
        self.backend_status.setWordWrap(True)
        nav.addWidget(self.backend_status)
        self.mysql_sidebar_status = QLabel('MySQL: disabled')
        self.mysql_sidebar_status.setObjectName('muted')
        self.mysql_sidebar_status.setWordWrap(True)
        nav.addWidget(self.mysql_sidebar_status)
        root.addWidget(sidebar)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.make_library_page()
        self.make_generate_page()
        self.make_queue_page()
        self.make_review_page()
        self.make_settings_page()
        self.make_quality_page()
        self.make_pronunciation_page()
        self.make_archive_page()
        self.make_readalong_page()
        self.make_integrity_page()
        self.full_export_status_progress = QProgressBar()
        self.full_export_status_progress.setRange(0, 100)
        self.full_export_status_progress.setFormat('M4B %p%')
        self.full_export_status_progress.setFixedWidth(145)
        self.statusBar().addPermanentWidget(self.full_export_status_progress)
        self.full_export_status_progress.hide()
        self.statusBar().showMessage('Ready — existing V6 recordings and cache are untouched.')
        self.change_page(0)
        saved_book_id = self.prefs.value('last_book_id')
        self.current_book_id = int(saved_book_id) if saved_book_id is not None else None
        self.refresh_books()
        self.refresh_jobs()
        last_page = self.prefs.value('last_page', 0, type=int)
        self.change_page(last_page if 0 <= last_page < len(self.nav) else 0)
        saved_geometry = self.prefs.value('geometry')
        if saved_geometry is not None:
            self.restoreGeometry(saved_geometry)
        self.setAcceptDrops(True)
        self.shortcuts = []
        for key, callback in [('Ctrl+O', self.import_dialog),
                              ('Ctrl+F', self.focus_search),
                              ('Ctrl+Return', self.queue_from_shortcut)]:
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(callback)
            self.shortcuts.append(shortcut)
        for i in range(min(len(self.nav), 10)):
            shortcut = QShortcut(QKeySequence(f'Alt+{(i+1)%10}'), self)
            shortcut.activated.connect(lambda idx=i: self.change_page(idx))
            self.shortcuts.append(shortcut)
        # A single 500ms timer refreshes elapsed time and batch-renders logs.
        # It runs only during conversion; unchanged progress labels are skipped.
        # Only poll while waiting on an unavailable SSD, and only when the
        # user explicitly opted into automatic recovery.
        self.storage_timer = QTimer(self)
        self.storage_timer.setInterval(15000)
        self.storage_timer.timeout.connect(self.check_storage_and_resume)
        self.elapsed_timer = QTimer(self)
        self.elapsed_timer.setInterval(500)
        self.elapsed_timer.timeout.connect(self.tick)
        self.elapsed_timer.timeout.connect(self.flush_generation_logs)
        self.queue_watchdog = QTimer(self)
        self.queue_watchdog.setInterval(5000)
        self.queue_watchdog.timeout.connect(self.check_queue_stall)
        self.queue_watchdog.start()
        # Runs only during a complete-book export, not during narration.
        self.full_export_ui_timer = QTimer(self)
        self.full_export_ui_timer.setInterval(1000)
        self.full_export_ui_timer.timeout.connect(self.update_full_export_progress_display)
        # All mobile commands are executed on Qt's GUI thread; the HTTP
        # threads only enqueue requests. No extra SQLite writer or TTS process.
        self.ntfy_timer = QTimer(self)
        self.ntfy_timer.setInterval(700)
        self.ntfy_timer.timeout.connect(self.poll_ntfy)
        self.mobile_timer = QTimer(self)
        self.mobile_timer.setInterval(120)
        self.mobile_timer.timeout.connect(
            lambda: self.mobile_bridge.process(self.handle_mobile_request))
        # Don't add another always-on Qt event timer to 90-hour narration
        # sessions unless the mobile dashboard was explicitly enabled.
        QTimer.singleShot(1400, self.start_saved_mobile_dashboard)
        self.mirror_timer = QTimer(self)
        self.mirror_timer.setSingleShot(True)
        self.mirror_timer.timeout.connect(self.maybe_sync_mysql)
        self.reconnect_timer = QTimer(self)
        self.reconnect_timer.timeout.connect(self.maybe_sync_mysql)
        self.reconnect_timer.start(60000)
        QTimer.singleShot(500, self.connect_saved_mysql)
        self.backup_timer = QTimer(self)
        self.backup_timer.timeout.connect(self.maybe_auto_metadata_backup)
        self.backup_timer.start(30 * 60 * 1000)
        QTimer.singleShot(3500, self.maybe_auto_metadata_backup)
        # Read-only startup indicator; never launch or resume jobs on opening.
        QTimer.singleShot(1200, self.check_storage_and_resume)

    def page_base(self, heading, intro, scroll=False):
        """Create a page header and layout, optionally using a scrolling container."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(23, 18, 23, 21)
        layout.setSpacing(12)
        layout.addWidget(title_label(heading))
        sub = QLabel(intro)
        sub.setWordWrap(True)
        sub.setObjectName('muted')
        layout.addWidget(sub)
        if scroll:
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.NoFrame)
            area.setWidget(page)
            self.stack.addWidget(area)
        else:
            self.stack.addWidget(page)
        return layout

    def change_page(self, index):
        """Select the visible page, update sidebar selection, and remember navigation state."""
        self.stack.setCurrentIndex(index)
        self.prefs.setValue('last_page', index)
        for i, button in enumerate(self.nav):
            button.setChecked(i == index)
        if index == 2:
            self.refresh_jobs()
        if index == 3:
            self.refresh_review()
        if index == 4:
            self.refresh_settings()
        if index == 5 and self.quality_proc is None:
            self.quality_book_changed()
        if index == 6:
            self.pronunciation_refresh_books()
        if index == 7 and self.archive_proc is None:
            self.archive_refresh_books()
        if index == 9:
            self.integrity_refresh_books()
        if index == 8:
            self.reader_initialize_audio()
            self.reader_refresh_books()
        elif hasattr(self, 'reader_audio') and self.reader_audio is not None:
            self.reader_save_progress()
            self.reader_audio.pause()

    def make_library_page(self):
        """Build the imported-books table and library actions."""
        l = self.page_base('Your library', 'Import DRM-free EPUB books once. Your job history stays available across restarts.')
        bar = QHBoxLayout()
        bar.addWidget(mk_button('＋ Import EPUB', self.import_dialog))
        bar.addWidget(mk_button('Open in Generate', self.generate_selected_book))
        bar.addWidget(mk_button('Remove from library', self.remove_selected_book))
        bar.addStretch()
        l.addLayout(bar)
        self.library_search = QLineEdit()
        self.library_search.setClearButtonEnabled(True)
        self.library_search.setPlaceholderText('Search books by title or author…  (Ctrl+F)')
        self.library_search.textChanged.connect(self.filter_library)
        l.addWidget(self.library_search)
        self.library_table = QTableWidget(0, 5)
        self.library_table.setHorizontalHeaderLabels(['Book', 'Author', 'Sections', 'Words', 'Imported'])
        self.setup_table(self.library_table)
        self.library_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.library_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.library_table.doubleClicked.connect(self.generate_selected_book)
        l.addWidget(self.library_table, 1)
        self.library_foot = QLabel('')
        self.library_foot.setObjectName('muted')
        l.addWidget(self.library_foot)

    def reload_voices(self, preferred=None):
        """Refresh narrator choices and retain the requested selection where possible."""
        if not hasattr(self, 'voice_combo'):
            return
        old = str(preferred) if preferred else self.voice_combo.currentData()
        self.voice_combo.blockSignals(True)
        self.voice_combo.clear()
        self.voice_combo.addItem('British narrator (default)', None)
        for path in voice_choices():
            if path == DEFAULT_VOICE.resolve():
                continue
            self.voice_combo.addItem(path.stem.replace('_', ' '), str(path))
        if old:
            index = self.voice_combo.findData(str(old))
            if index >= 0:
                self.voice_combo.setCurrentIndex(index)
        self.voice_combo.blockSignals(False)
        self.voice_changed()

    def selected_narrator(self):
        """Return the WAV currently chosen in the Generate view."""
        selected = self.voice_combo.currentData()
        return Path(selected) if selected else DEFAULT_VOICE

    def voice_changed(self, *_):
        """Remember the narrator preference for the currently selected book."""
        if not hasattr(self, 'voice_hint'):
            return
        path = self.selected_narrator()
        if self.current_book_id is not None:
            self.prefs.setValue(f'voice_for_book/{self.current_book_id}',
                                str(path) if path != DEFAULT_VOICE else '')
        self.voice_hint.setText(f'New queued parts will use: {path.name}. '
                                'Previously queued and running parts are unaffected. '
                                '▶ Hear sample plays the reference WAV, not synthesized narration.')

    def restore_voice_for_book(self, book_id):
        """Load the book-specific narrator preference into the selector."""
        saved = self.prefs.value(f'voice_for_book/{book_id}', '')
        index = self.voice_combo.findData(str(saved)) if saved else 0
        self.voice_combo.blockSignals(True)
        self.voice_combo.setCurrentIndex(index if index >= 0 else 0)
        self.voice_combo.blockSignals(False)
        self.voice_changed()

    def import_narrator(self):
        """Prompt for a WAV and copy a validated reference into the local voice library."""
        selection, _ = QFileDialog.getOpenFileName(self, 'Choose narrator reference WAV',
                                                   str(Path.home()), 'WAV audio (*.wav *.WAV)')
        if not selection:
            return
        try:
            imported = import_voice(Path(selection))
            self.reload_voices(imported)
            self.statusBar().showMessage(f'Imported narrator WAV: {imported.name}')
        except Exception as exc:
            self.error('Narrator WAV import failed', exc)

    def play_narrator(self):
        """Open the chosen narrator sample in the desktop audio player."""
        voice = self.selected_narrator()
        if not voice.is_file():
            self.error('Narrator sample missing', f'File not found: {voice}')
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(voice)))

    def open_voices_folder(self):
        """Show the local narrator library in the file manager."""
        VOICE_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(VOICE_DIR)))

    def change_queued_narrator(self):
        """Apply a narrator to an unstarted job; reject changes to active jobs."""
        job_id = self.selected_job_id()
        if job_id is None:
            QMessageBox.information(self, 'Select a part', 'Select a queued part in the queue first.')
            return
        job = self.store.job(job_id)
        if job['status'] != 'queued':
            QMessageBox.information(self, 'Part already started',
                'Only jobs that have never started can switch narrators. '
                'Choose another voice on Generate and queue a new part instead.')
            return
        try:
            fixed_voice = freeze_voice(self.selected_narrator())
            self.store.set_job_voice(job_id, fixed_voice)
            self.refresh_jobs()
            self.statusBar().showMessage(f"Part #{job_id} now uses {voice_name(fixed_voice)}.")
        except Exception as exc:
            self.error('Unable to change queued narrator', exc)

    def make_generate_page(self):
        """Build chapter selection, narrator controls, and batch queue options."""
        l = self.page_base('Prepare a conversion', 'Select story chapters or EPUB sections. Export them as one M4B or as separate numbered parts.')
        row = QHBoxLayout()
        row.addWidget(QLabel('Book:'))
        self.gen_book = QComboBox()
        self.gen_book.currentIndexChanged.connect(self.book_combo_changed)
        row.addWidget(self.gen_book, 1)
        row.addWidget(mk_button('Import EPUB…', self.import_dialog))
        row.addWidget(mk_button('Check for updates…', self.check_epub_revision,
                                 'Compare the current EPUB on disk with the loaded chapters'))
        l.addLayout(row)
        self.gen_details = QLabel('Import a book to begin.')
        self.gen_details.setObjectName('muted')
        l.addWidget(self.gen_details)
        self.gen_saved_parts = QLabel('Completed parts: none yet')
        self.gen_saved_parts.setObjectName('muted')
        self.gen_saved_parts.setWordWrap(True)
        l.addWidget(self.gen_saved_parts)
        narrator = QHBoxLayout()
        narrator.addWidget(QLabel('Narrator WAV:'))
        self.voice_combo = QComboBox()
        self.voice_combo.setMinimumWidth(220)
        self.voice_combo.setToolTip('The narrator selected here is saved with each new queue part.')
        self.voice_combo.currentIndexChanged.connect(self.voice_changed)
        narrator.addWidget(self.voice_combo, 1)
        narrator.addWidget(mk_button('＋ Import WAV…', self.import_narrator))
        narrator.addWidget(mk_button('▶ Hear sample', self.play_narrator))
        narrator.addWidget(mk_button('Open voices folder', self.open_voices_folder))
        l.addLayout(narrator)
        self.voice_hint = QLabel('Choose a narrator for new jobs. Existing queued jobs keep their own voice.')
        self.voice_hint.setObjectName('muted')
        self.voice_hint.setWordWrap(True)
        l.addWidget(self.voice_hint)
        self.reload_voices()
        self.acting_checkbox = QCheckBox('Expressive dialogue · same narrator (experimental)')
        self.acting_checkbox.setChecked(self.prefs.value('expressive_dialogue', False, type=bool))
        self.acting_checkbox.setToolTip(
            'Act quoted dialogue a little more expressively with the SAME narrator WAV. '
            'Does not identify characters; saves separate chapter recordings and cache keys.')
        self.acting_checkbox.toggled.connect(
            lambda enabled: self.prefs.setValue('expressive_dialogue', enabled))
        l.addWidget(self.acting_checkbox)
        self.section_table = QTableWidget(0, 3)
        self.section_table.setHorizontalHeaderLabels(['✓ / #', 'Chapter or EPUB section', 'Words'])
        self.setup_table(self.section_table)
        self.section_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.section_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.section_table.setColumnWidth(0, 100)
        self.section_table.setColumnWidth(2, 110)
        self.section_table.itemChanged.connect(self.update_selected_count)
        l.addWidget(self.section_table, 1)
        self.chapter_search = QLineEdit()
        self.chapter_search.setClearButtonEnabled(True)
        self.chapter_search.setPlaceholderText('Filter chapters by title or section number…')
        self.chapter_search.textChanged.connect(self.filter_chapters)
        l.addWidget(self.chapter_search)
        actions = QHBoxLayout()
        actions.addWidget(mk_button('Story chapters', self.select_story))
        actions.addWidget(mk_button('All', lambda: self.set_checks(lambda _n: True)))
        actions.addWidget(mk_button('None', lambda: self.set_checks(lambda _n: False)))
        actions.addWidget(mk_button('Next unqueued', self.select_next_unqueued,
                                    'Select the next unqueued story chapters up to the batch size'))
        actions.addWidget(mk_button('Select visible', self.select_visible,
                                    'Select chapters currently shown by the title filter'))
        actions.addStretch()
        l.addLayout(actions)
        ranges = QHBoxLayout()
        ranges.addWidget(QLabel('Select EPUB #:'))
        self.range_input = QLineEdit()
        self.range_input.setPlaceholderText('e.g. 8-22, 25, 28-30')
        self.range_input.returnPressed.connect(self.select_range)
        ranges.addWidget(self.range_input, 1)
        ranges.addWidget(mk_button('Apply range', self.select_range,
            'Replace the selection with these EPUB section numbers, not literary chapter numbers'))
        l.addLayout(ranges)
        self.gen_selected = QLabel('0 selected')
        self.gen_selected.setObjectName('muted')
        l.addWidget(self.gen_selected)
        opts = QHBoxLayout()
        opts.addWidget(QLabel('Sections per part:'))
        self.batch_size = QSpinBox()
        self.batch_size.setRange(1, 100)
        self.batch_size.setValue(self.prefs.value('batch_size', 15, type=int))
        self.batch_size.valueChanged.connect(lambda value: self.prefs.setValue('batch_size', value))
        opts.addWidget(self.batch_size)
        self.split_parts = QCheckBox('Create separate M4B parts')
        self.split_parts.setChecked(self.prefs.value('split_parts', True, type=bool))
        self.split_parts.toggled.connect(lambda value: self.prefs.setValue('split_parts', value))
        opts.addWidget(self.split_parts)
        self.autorun = QCheckBox('Start queue immediately')
        self.autorun.setChecked(self.prefs.value('autorun', True, type=bool))
        self.autorun.toggled.connect(lambda value: self.prefs.setValue('autorun', value))
        opts.addWidget(self.autorun)
        opts.addStretch()
        l.addLayout(opts)
        lower = QHBoxLayout()
        lower.addWidget(mk_button('Book Planner…', self.open_book_planner,
                                  'Balance M4B parts by duration, inspect text and plan remaining chapters'))
        lower.addWidget(mk_button('＋ Add selection to queue', self.queue_selection))
        lower.addWidget(mk_button('View queue →', lambda: self.change_page(2)))
        lower.addStretch()
        l.addLayout(lower)

    def make_queue_page(self):
        """Build job controls, progress readouts, log viewer, and job table."""
        l = self.page_base('Conversion queue', 'Jobs and progress persist locally and sync to MySQL when connected. Interrupted jobs reuse V7 chunk caches.')
        bar = QHBoxLayout()
        bar.addWidget(mk_button('▶ Start queue', self.start_queue,
            'Start or resume automatic sequential processing of ALL queued parts'))
        bar.addWidget(mk_button('▶ From selected', self.run_selected_job,
            'Start with the selected part, then automatically continue queued parts'))
        bar.addWidget(mk_button('Pause after part', self.pause_after_part,
            'Finish the active M4B part without starting the next one'))
        bar.addWidget(mk_button('■ Stop safely', self.stop_job))
        bar.addWidget(mk_button('↻ Retry selected', self.retry_selected))
        bar.addWidget(mk_button('Recover interrupted', self.recover_interrupted,
            'Requeue interrupted parts only when their source files and snapshots still exist'))
        bar.addWidget(mk_button('Remove selected', self.remove_selected_job))
        bar.addStretch()
        l.addLayout(bar)
        moves = QHBoxLayout()
        self.queue_up = mk_button('↑ Move up', lambda: self.move_selected_job(-1),
            'Move a pending part one row earlier in the execution order')
        self.queue_down = mk_button('↓ Move down', lambda: self.move_selected_job(1),
            'Move a pending part one row later in the execution order')
        self.queue_top = mk_button('Move to top', self.move_selected_to_top,
            'Make the selected pending part the next part to run')
        self.queue_end = mk_button('Move to end', self.move_selected_to_end,
            'Place a pending part after the rest of the queue')
        for control in (self.queue_up, self.queue_down, self.queue_top, self.queue_end):
            moves.addWidget(control)
        moves.addStretch()
        l.addLayout(moves)
        self.queue_mode_status = QLabel(
            'Queue idle — Start queue runs all pending parts continuously. '
            'From selected also continues automatically.')
        self.queue_mode_status.setObjectName('muted')
        self.queue_mode_status.setWordWrap(True)
        l.addWidget(self.queue_mode_status)
        self.queue_activity_view = QPlainTextEdit()
        self.queue_activity_view.setReadOnly(True)
        self.queue_activity_view.setAccessibleName('Recent queue activity')
        self.queue_activity_view.setPlaceholderText('Queue activity will appear here.')
        self.queue_activity_view.setMaximumHeight(100)
        l.addWidget(self.queue_activity_view)
        additional = QHBoxLayout()
        additional.addWidget(mk_button('Run ONE part only', self.run_one_job,
            'Explicit single-part mode: stop after this selected part finishes'))
        additional.addWidget(mk_button('Use chosen narrator', self.change_queued_narrator,
            'Apply the voice selected on Generate to the selected QUEUED part'))
        additional.addWidget(mk_button('▶ Play M4B', self.open_selected_output,
            'Play the selected completed M4B in your default audiobook player'))
        additional.addWidget(mk_button('Open folder', self.open_selected_output_folder))
        additional.addWidget(mk_button('Copy path', self.copy_selected_output_path))
        additional.addWidget(mk_button('View job log', self.open_selected_diagnostic))
        additional.addWidget(mk_button('Clear finished jobs', self.clear_finished_jobs,
            'Remove verified completed entries from queue; keep files and permanent history'))
        additional.addWidget(mk_button('Clear entire queue…', self.clear_entire_queue,
            'Remove ALL queue entries, including unfinished parts; preserves books, audio and completed history'))
        additional.addStretch()
        l.addLayout(additional)
        storage_controls = QHBoxLayout()
        storage_controls.addWidget(mk_button('Check entire queue…',
            self.show_queue_preflight,
            'Inspect every queued part and estimate storage before starting a run'))
        storage_controls.addWidget(mk_button('Check storage & resume',
            self.check_storage_and_resume,
            'Check the cache SSD without writing files; resume only a queue paused by missing storage'))
        self.storage_auto_resume = QCheckBox('Auto-resume when SSD returns')
        self.storage_auto_resume.setToolTip(
            'Opt-in: while the queue is paused for missing storage, check every 15 seconds '
            'and restart only the waiting queued part when the SSD is mounted again. '
            'Does not auto-start work after reopening Studio.')
        self.storage_auto_resume.setChecked(
            self.prefs.value('storage/auto_resume', False, type=bool))
        self.storage_auto_resume.toggled.connect(self.toggle_storage_auto_resume)
        storage_controls.addWidget(self.storage_auto_resume)
        storage_controls.addStretch()
        l.addLayout(storage_controls)
        self.storage_status_label = QLabel('Cache storage: not checked')
        self.storage_status_label.setObjectName('muted')
        self.storage_status_label.setWordWrap(True)
        l.addWidget(self.storage_status_label)
        filters = QHBoxLayout()
        filters.addWidget(QLabel('Show:'))
        self.queue_filter = QComboBox()
        self.queue_filter.addItems(['All jobs', 'Pending / active', 'Completed', 'Needs attention'])
        self.queue_filter.currentTextChanged.connect(self.filter_queue)
        filters.addWidget(self.queue_filter)
        self.queue_search = QLineEdit()
        self.queue_search.setPlaceholderText('Filter by book, job name or status…')
        self.queue_search.setClearButtonEnabled(True)
        self.queue_search.textChanged.connect(self.filter_queue)
        filters.addWidget(self.queue_search, 1)
        self.queue_count = QLabel('')
        self.queue_count.setObjectName('muted')
        filters.addWidget(self.queue_count)
        l.addLayout(filters)
        self.job_table = QueueTableWidget()
        self.job_table.reorder_requested.connect(self.reorder_queue_job)
        self.job_table.drag_finished.connect(self.refresh_jobs)
        self.job_table.setSortingEnabled(False)  # Sorting would hide execution order.
        self.job_table.setHorizontalHeaderLabels(
            ['Job / part', 'Book', 'Sections', 'Narrator', 'Status', 'Progress', 'Word Count', 'Created'])
        self.setup_table(self.job_table)
        self.job_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.job_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.job_table.setColumnWidth(3, 165)
        self.job_table.resizeColumnToContents(6)
        self.job_table.setMinimumHeight(145)
        self.job_table.setMaximumHeight(255)
        self.job_table.doubleClicked.connect(self.open_selected_output)
        l.addWidget(self.job_table)
        queue_hint = QLabel('Execution order: top → bottom. Drag pending rows or use the Move buttons. Active parts cannot be moved.')
        queue_hint.setObjectName('muted')
        queue_hint.setWordWrap(True)
        l.addWidget(queue_hint)
        self.active_title = QLabel('No active generation')
        self.active_title.setFont(QFont('', 11, QFont.Bold))
        l.addWidget(self.active_title)
        self.chapter_text = QLabel('Current chapter: —')
        l.addWidget(self.chapter_text)
        self.chapter_progress = QProgressBar()
        self.chapter_progress.setRange(0, 1000)
        l.addWidget(self.chapter_progress)
        self.overall_text = QLabel('Overall conversion: —')
        l.addWidget(self.overall_text)
        self.overall_progress = QProgressBar()
        self.overall_progress.setRange(0, 1000)
        l.addWidget(self.overall_progress)
        stats = QHBoxLayout()
        self.stat_elapsed = QLabel('Elapsed: —')
        self.stat_eta = QLabel('ETA: —')
        self.stat_chunks = QLabel('Chunks: —')
        stats.addWidget(self.stat_elapsed)
        stats.addWidget(self.stat_eta)
        stats.addWidget(self.stat_chunks)
        stats.addStretch()
        l.addLayout(stats)
        logbar = QHBoxLayout()
        logbar.addWidget(QLabel('Recent generation messages'))
        logbar.addStretch()
        logbar.addWidget(mk_button('Narration Insights', self.open_insights,
                                   'Compare fresh narration speed and cache reuse'))
        self.log_mode_button = mk_button(
            'Compact view' if self.log_detailed else 'Detailed view',
            self.toggle_log_mode,
            'Switch between chapter/warning messages and full per-chunk output')
        logbar.addWidget(self.log_mode_button)
        logbar.addWidget(mk_button('Copy log', self.copy_log))
        logbar.addWidget(mk_button('Clear view', self.clear_log))
        l.addLayout(logbar)
        self.logs = QPlainTextEdit()
        self.logs.setReadOnly(True)
        self.logs.setMaximumBlockCount(1500)
        l.addWidget(self.logs, 1)

    def make_review_page(self):
        """Build finished-export playback and chapter review controls."""
        l = self.page_base('Review your audio', 'Review, regenerate or restore individual voice chunks, inspect audio, and rebuild M4Bs without re-running complete chapters.')
        row = QHBoxLayout()
        row.addWidget(QLabel('Book:'))
        self.review_book = QComboBox()
        self.review_book.currentIndexChanged.connect(self.refresh_review)
        row.addWidget(self.review_book, 1)
        l.addLayout(row)
        self.review_table = QTableWidget(0, 5)
        self.review_table.setHorizontalHeaderLabels(['EPUB #', 'Chapter', 'Narrator', 'Length', 'Audio'])
        self.setup_table(self.review_table)
        self.review_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        l.addWidget(self.review_table, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(mk_button('▶ Play chapter WAV', self.play_selected_chapter))
        buttons.addWidget(mk_button('✎ Edit spoken chunks…', self.open_chunk_editor))
        buttons.addWidget(mk_button('Open audio folder', self.open_current_folder))
        buttons.addStretch()
        l.addLayout(buttons)
        l.addWidget(title_label('Completed M4B parts', 14))
        self.export_table = QTableWidget(0, 3)
        self.export_table.setHorizontalHeaderLabels(['Part', 'Export status', 'Size'])
        self.setup_table(self.export_table)
        self.export_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.export_table.setMaximumHeight(180)
        self.export_table.doubleClicked.connect(self.play_selected_export)
        l.addWidget(self.export_table)
        export_actions = QHBoxLayout()
        export_actions.addWidget(mk_button('▶ Play selected M4B', self.play_selected_export))
        export_actions.addWidget(mk_button('Open M4B folder', self.open_selected_export_folder))
        export_actions.addWidget(mk_button('Export complete M4B', self.export_complete_book,
            'Combine all finished part WAVs for one narrator into a single chaptered M4B; no GPU required'))
        export_actions.addStretch()
        l.addLayout(export_actions)
        self.full_export_progress = QProgressBar()
        self.full_export_progress.setRange(0, 100)
        self.full_export_progress.setFormat('Encoding complete audiobook: %p%')
        self.full_export_progress.hide()
        l.addWidget(self.full_export_progress)
        self.full_export_progress_label = QLabel('')
        self.full_export_progress_label.setObjectName('muted')
        self.full_export_progress_label.setWordWrap(True)
        self.full_export_progress_label.hide()
        l.addWidget(self.full_export_progress_label)
        note = QLabel('Narration preset: V7 Smooth — 18-word ceiling, 350-token cap, exaggeration 0.35. Narrators have isolated chapter audio and cached speech.')
        note.setWordWrap(True)
        note.setObjectName('muted')
        l.addWidget(note)

    def make_integrity_page(self):
        """Create the read-only per-book, per-narrator production audit."""
        l = self.page_base('Finish Book',
            'Choose a narrator edition, review chapter coverage and audio quality, then export a complete M4B.')
        selectors = QHBoxLayout()
        selectors.addWidget(QLabel('Book:'))
        self.integrity_book = QComboBox()
        self.integrity_book.currentIndexChanged.connect(self.integrity_book_changed)
        selectors.addWidget(self.integrity_book, 2)
        selectors.addWidget(QLabel('Narrator:'))
        self.integrity_voice = QComboBox()
        self.integrity_voice.currentIndexChanged.connect(self.integrity_refresh)
        selectors.addWidget(self.integrity_voice, 2)
        l.addLayout(selectors)
        self.integrity_groups = []
        self.integrity_last_audit = None
        self.integrity_last_folder = None
        self.integrity_summary = QLabel('Select a book to inspect its narration.')
        self.integrity_summary.setWordWrap(True)
        l.addWidget(self.integrity_summary)
        self.integrity_progress = QProgressBar()
        self.integrity_progress.setRange(0, 100)
        l.addWidget(self.integrity_progress)
        self.integrity_counts = QLabel('')
        self.integrity_counts.setWordWrap(True)
        self.integrity_export_check = QLabel('Final M4B not yet checked with FFprobe.')
        self.integrity_export_check.setWordWrap(True)
        l.addWidget(self.integrity_counts)
        l.addWidget(self.integrity_export_check)
        l.addWidget(title_label('Production checklist', 14))
        self.integrity_checklist = QLabel('')
        self.integrity_checklist.setWordWrap(True)
        self.integrity_checklist.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.integrity_checklist.setTextFormat(Qt.PlainText)
        l.addWidget(self.integrity_checklist)
        actions = QHBoxLayout()
        actions.addWidget(mk_button('Refresh', self.integrity_book_changed))
        actions.addWidget(mk_button('Review chapters →', self.integrity_open_review))
        actions.addWidget(mk_button('Quality Control →', self.integrity_open_quality))
        actions.addWidget(mk_button('Scan chapter audio', self.integrity_scan_quality))
        actions.addStretch()
        l.addLayout(actions)
        actions = QHBoxLayout()
        self.finish_export_button = mk_button('Export verified M4B…', self.integrity_open_export)
        self.finish_export_button.setEnabled(False)
        actions.addWidget(self.finish_export_button)
        actions.addWidget(mk_button('Verify existing M4B', self.integrity_verify_export))
        actions.addWidget(mk_button('Archive metadata & cover →', self.integrity_open_archive))
        actions.addStretch()
        l.addLayout(actions)
        self.integrity_table = QTableWidget(0, 3)
        self.integrity_table.setHorizontalHeaderLabels(['EPUB #', 'Chapter title', 'Status'])
        self.setup_table(self.integrity_table)
        self.integrity_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        l.addWidget(self.integrity_table, 1)
        self.integrity_foot = QLabel('Audio integrity here checks file presence and manifest metadata. '
                                     'Use Quality Control for decoded-audio tests.')
        self.integrity_foot.setObjectName('muted')
        self.integrity_foot.setWordWrap(True)
        l.addWidget(self.integrity_foot)

    def integrity_refresh_books(self):
        """Keep dashboard book selection stable across Library refreshes."""
        if not hasattr(self, 'integrity_book'):
            return
        selected = self.integrity_book.currentData()
        self.integrity_book.blockSignals(True)
        self.integrity_book.clear()
        for book in self.store.books():
            self.integrity_book.addItem(book['title'], book['id'])
        desired = selected if selected is not None else self.current_book_id
        if desired is not None:
            index = self.integrity_book.findData(desired)
            if index >= 0:
                self.integrity_book.setCurrentIndex(index)
        self.integrity_book.blockSignals(False)
        self.integrity_book_changed()

    def integrity_book_changed(self, *_):
        """Discover each narrator folder, including orphaned manifest recordings."""
        previous_book = getattr(self, 'integrity_group_book', None)
        previous_index = self.integrity_voice.currentIndex()
        previous_folder = (self.integrity_groups[previous_index]['folder']
                           if 0 <= previous_index < len(self.integrity_groups) else None)
        self.integrity_groups = []
        self.integrity_voice.blockSignals(True)
        self.integrity_voice.clear()
        book_id = self.integrity_book.currentData()
        self.integrity_group_book = book_id
        book = self.store.book(book_id) if book_id is not None else None
        if book:
            try:
                conv = self.converter or load_converter()
                self.converter = conv
                base = conv.book_folder(Path(book['path']))
                editions = {folder.resolve(): {'folder': folder, 'voice_path': None,
                                               'acting_mode': 'standard'}
                            for folder in recorded_folders(base)
                            if (folder / 'manifest.json').is_file()}
                history = [row for row in self.store.jobs() if row['book_id'] == book_id]
                history.extend(self.store.completed_parts(book_id))
                for row in history:
                    voice = row['voice_path']
                    mode = row['acting_mode']
                    try:
                        folder = conv.book_folder(Path(book['path']), Path(voice) if voice else None, mode)
                    except (OSError, ValueError):
                        continue
                    editions[folder.resolve()] = {'folder': folder, 'voice_path': voice,
                                                  'acting_mode': mode}
                for edition in editions.values():
                    folder = edition['folder']
                    manifest_path = folder / 'manifest.json'
                    try:
                        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
                        voice = edition['voice_path'] or manifest.get('voice_path')
                        mode = manifest.get('acting_mode', edition['acting_mode'])
                    except (OSError, ValueError, TypeError, AttributeError):
                        voice = edition['voice_path']
                        mode = 'expressive' if folder.name == 'expressive' else 'standard'
                    self.integrity_groups.append({'folder': folder, 'voice_path': voice, 'acting_mode': mode})
                    self.integrity_voice.addItem(voice_name(voice) + delivery_label(mode),
                                                 len(self.integrity_groups) - 1)
                if not self.integrity_groups:
                    self.integrity_groups.append({'folder': base, 'voice_path': None})
                    self.integrity_voice.addItem('British narrator (default)', 0)
            except Exception as exc:
                self.integrity_summary.setText(f'Unable to discover narrator folders: {exc}')
        if previous_book == book_id:
            for index, edition in enumerate(self.integrity_groups):
                if edition['folder'] == previous_folder:
                    self.integrity_voice.setCurrentIndex(index)
                    break
        self.integrity_voice.blockSignals(False)
        self.integrity_refresh()

    def integrity_current(self):
        book_id = self.integrity_book.currentData()
        selected = self.integrity_voice.currentData()
        if book_id is None or selected is None or selected >= len(self.integrity_groups):
            return None, None
        return self.store.book(book_id), self.integrity_groups[selected]

    def integrity_refresh(self, *_):
        """Show section coverage without reading/decoding large WAV payloads."""
        book, narrator = self.integrity_current()
        self.integrity_last_audit = None
        self.integrity_last_folder = None
        self.finish_export_button.setEnabled(False)
        self.integrity_export_check.setText('Final M4B not yet checked with FFprobe.')
        if self.full_export_proc is not None and narrator and self.full_export_target.parent == narrator['folder']:
            self.integrity_export_check.setText(f'Encoding {self.full_export_target.name}…')
        if not book or not narrator:
            self.integrity_summary.setText('Select a book and narrator edition.')
            self.integrity_progress.setValue(0)
            self.integrity_table.setRowCount(0)
            self.integrity_counts.setText('')
            self.integrity_checklist.setText('')
            return
        try:
            conv = self.converter or load_converter()
            self.converter = conv
            folder = narrator['folder']
            active_jobs = []
            for row in self.store.jobs():
                if row['book_id'] != book['id']:
                    continue
                try:
                    actual = conv.book_folder(Path(row['book_path']),
                        Path(row['voice_path']) if row['voice_path'] else None, row['acting_mode'])
                    if Path(actual).resolve() == folder.resolve():
                        active_jobs.append(dict(row))
                except (OSError, ValueError):
                    continue
            receipts = []
            for row in self.store.completed_parts(book['id']):
                try:
                    actual = conv.book_folder(Path(row['book_path']),
                        Path(row['voice_path']) if row['voice_path'] else None, row['acting_mode'])
                    if Path(actual).resolve() == folder.resolve():
                        receipts.append(dict(row))
                except (OSError, ValueError):
                    continue
            audit = inspect_book(folder, book['sections'], active_jobs, receipts)
            self.integrity_last_audit = audit
            self.integrity_last_folder = folder
            expected = audit['expected']
            if not expected:
                self.integrity_summary.setText('No chapter recordings or planned sections for this narrator yet.')
                self.integrity_counts.setText('')
                self.integrity_checklist.setText('')
                self.integrity_table.setRowCount(0)
                self.integrity_progress.setValue(0)
                return
            titles = {row['section_index']: row['title'] for row in self.store.db.execute(
                'SELECT section_index,title FROM book_sections WHERE book_id=?', (book['id'],))}
            self.integrity_table.setRowCount(len(audit['rows']))
            for r, entry in enumerate(audit['rows']):
                index = entry['section']
                for c, value in enumerate((index, titles.get(index, f'Section {index}'), entry['state'])):
                    self.integrity_table.setItem(r, c, item(value))
            completed = len(audit['recorded'])
            count = len(expected)
            self.integrity_progress.setValue(round(completed * 100 / count))
            self.integrity_summary.setText(
                f"{book['title']} — {voice_name(narrator['voice_path'])}"
                f"{delivery_label(narrator.get('acting_mode', 'standard'))} | "
                f"Story range: sections {expected[0]}–{expected[-1]} ({count} selected of "
                f"{audit['total']} EPUB sections).")
            self.integrity_counts.setText(
                f"Recorded {completed}/{count} ({completed * 100 / count:.1f}%)  ·  "
                f"Queued/unfinished {len(audit['queued'])}  ·  Missing/damaged {len(audit['missing'])}  ·  "
                f"Not started {len(audit['not_started'])}  ·  "
                f"Completed queue parts {audit['finished_parts']}/{audit['queue_parts']}  ·  "
                f"Saved part receipts on disk {audit['verified_receipt_parts']}/{audit['receipt_parts']}")
            outside = compact_section_ranges(audit['outside']) if audit['outside'] else 'none'
            missing = compact_section_ranges(audit['missing'] + audit['not_started'] + audit['queued'])
            source_ready = Path(book['path']).is_file()
            exports = len(audit['full_exports'])
            self.finish_export_button.setEnabled(audit['wav_ready'] and source_ready
                                                and self.full_export_proc is None)
            checklist = [
                f"{'✓' if source_ready else '✗'} EPUB imported and source available",
                f"{'✓' if audit['receipt_parts'] else '—'} Completed part receipts: "
                f"{audit['verified_receipt_parts']}/{audit['receipt_parts']} outputs available "
                '(receipts are not required for re-recorded chapter WAVs)',
                f"{'✓' if audit['wav_ready'] else '✗'} All selected chapters recorded and "
                'compatible for complete export',
                f"{'✓' if audit['qc'] == 'Passed' else '—'} Audio quality: {audit['qc']}",
                f"{'✓' if exports else '—'} Complete M4B files on disk: {exports}",
                f"Excluded EPUB sections (review intentionally omitted front/back matter): {outside}",
                f"Sections still needing audio within the story range: {missing}",
            ]
            unresolved = audit['qc_unresolved']
            if unresolved and any(unresolved) and audit['qc'] in (
                    'Incomplete scan', 'Missing recorded audio', 'Stale scan'):
                errors, warnings = unresolved
                checklist.append(f'Findings in current scan coverage: {errors} errors, {warnings} warnings')
            if audit['manifest_error']:
                checklist.append('Manifest error: ' + audit['manifest_error'])
            self.integrity_checklist.setText('\n'.join(checklist))
        except Exception as exc:
            self.integrity_last_audit = None
            self.integrity_summary.setText(f'Integrity inspection failed: {exc}')
            self.integrity_progress.setValue(0)
            self.integrity_table.setRowCount(0)
            self.integrity_counts.clear()
            self.integrity_checklist.clear()
            self.finish_export_button.setEnabled(False)

    def integrity_verify_export(self):
        """Explicitly verify final container chapter count and duration."""
        self.integrity_refresh()
        audit = self.integrity_last_audit
        if not audit or not audit['expected']:
            self.integrity_export_check.setText('No story range is selected for verification.')
            return
        outputs = audit['full_exports']
        if not outputs:
            self.integrity_export_check.setText('No complete M4B found for this narrator.')
            return
        target = max(outputs, key=lambda p: p.stat().st_mtime)
        if not audit['wav_ready']:
            self.integrity_export_check.setText(
                'Chapter WAV inventory is incomplete. Repair chapters before confirming final export integrity.')
            return
        result = inspect_complete_m4b(
            target, audit['expected'], audit['expected_seconds'])
        self.integrity_export_check.setText(f'{target.name}: {result}')

    def integrity_open_review(self):
        book, _ = self.integrity_current()
        if book is None:
            return
        index = self.review_book.findData(book['id'])
        if index >= 0:
            self.review_book.setCurrentIndex(index)
        self.change_page(3)

    def integrity_open_quality(self):
        book, narrator = self.integrity_current()
        if book is None:
            return
        index = self.quality_book.findData(book['id'])
        if index >= 0:
            self.quality_book.setCurrentIndex(index)
        self.change_page(5)
        if narrator:
            for i, group in enumerate(self.quality_groups):
                if Path(group['folder']).resolve() == narrator['folder'].resolve():
                    self.quality_narrator.setCurrentIndex(i)
                    break

    def integrity_scan_quality(self):
        self.integrity_refresh()
        audit = self.integrity_last_audit
        if not audit or not audit['recorded']:
            QMessageBox.information(self, 'Quality Control', 'Generate chapter audio before scanning.')
            return
        editor = getattr(self, 'editor_dialog', None)
        if (self.proc is not None or self.full_export_proc is not None
                or self.archive_proc is not None or self.quality_proc is not None
                or (editor is not None and editor.isVisible() and editor.proc is not None)):
            QMessageBox.information(self, 'Audio is busy', 'Finish the active audio task before scanning.')
            return
        self.quality_launch(self.integrity_last_folder, audit['recorded'], audit['recorded'])
        self.integrity_export_check.setText('Scanning recorded chapter WAVs…')

    def integrity_open_export(self):
        # Refresh on click in case generation, edits or external file changes
        # made the previous coverage report stale.
        self.integrity_refresh()
        book, edition = self.integrity_current()
        audit = self.integrity_last_audit
        if not book or not edition or not audit or not self.finish_export_button.isEnabled():
            return
        self.export_complete_book(finish=(book, edition, audit))

    def integrity_open_archive(self):
        self.integrity_refresh()
        book, edition = self.integrity_current()
        if not book or not edition:
            return
        audit = self.integrity_last_audit
        if not audit or not audit['wav_ready']:
            QMessageBox.information(self, 'Edition incomplete',
                'Resolve missing chapters and unfinished parts before archiving this edition.')
            return
        if self.archive_proc is not None:
            QMessageBox.information(self, 'Archive busy', 'Wait for the active archive export.')
            return
        self.change_page(7)
        index = self.archive_book.findData(book['id'])
        if index >= 0:
            self.archive_book.setCurrentIndex(index)
        group = dict(edition, indices=audit['expected'], parts=[], unfinished=[], finish_book=True)
        self.archive_groups.append(group)
        self.archive_narrator.addItem(
            voice_name(edition['voice_path']) + delivery_label(edition.get('acting_mode', 'standard'))
            + ' · Finish Book coverage')
        self.archive_narrator.setCurrentIndex(len(self.archive_groups) - 1)

    def make_quality_page(self):
        """Create the read-only QC dashboard for existing chapter and chunk WAVs.

        The worker uses a separate Python process, keeping intensive WAV reads
        outside the Qt main thread and away from Chatterbox GPU allocations.
        """
        l = self.page_base('Quality Control',
            'Scan finished narration for missing audio, damaged WAVs, clipping, suspicious silence and short speech. '
            'The scan does not modify recordings or rerun the TTS model.')
        book_line = QHBoxLayout()
        book_line.addWidget(QLabel('Book:'))
        self.quality_book = QComboBox()
        self.quality_book.currentIndexChanged.connect(self.quality_book_changed)
        book_line.addWidget(self.quality_book, 2)
        book_line.addWidget(QLabel('Narrator:'))
        self.quality_narrator = QComboBox()
        self.quality_narrator.currentIndexChanged.connect(self.quality_load_report)
        book_line.addWidget(self.quality_narrator, 2)
        l.addLayout(book_line)
        self.quality_groups = []
        self.quality_proc = None
        self.quality_buffer = ''
        self.quality_target = None
        self.quality_report = None
        self.quality_visible_issues = []
        auto_row = QHBoxLayout()
        self.quality_auto = QCheckBox('Automatically inspect audio after the queue finishes')
        self.quality_auto.setChecked(self.prefs.value('quality/auto_scan', True, type=bool))
        self.quality_auto.toggled.connect(
            lambda checked: self.prefs.setValue('quality/auto_scan', checked))
        auto_row.addWidget(self.quality_auto)
        auto_row.addStretch()
        l.addLayout(auto_row)
        bar = QHBoxLayout()
        self.quality_deep = QCheckBox('Inspect available individual speech chunks (slower)')
        self.quality_deep.setToolTip('Checks the original/edited WAVs if they are still available. '
            'Removed raw caches are not treated as damaged finished narration.')
        self.quality_deep.setChecked(self.prefs.value('quality/deep', False, type=bool))
        self.quality_deep.toggled.connect(
            lambda checked: self.prefs.setValue('quality/deep', checked))
        bar.addWidget(self.quality_deep)
        bar.addStretch()
        self.quality_scan_button = mk_button('Scan audio', self.scan_quality)
        self.quality_stop_button = mk_button('Stop scan', self.stop_quality)
        self.quality_stop_button.setEnabled(False)
        bar.addWidget(self.quality_scan_button)
        bar.addWidget(self.quality_stop_button)
        l.addLayout(bar)
        self.quality_progress = QProgressBar()
        self.quality_progress.setRange(0, 100)
        self.quality_progress.setValue(0)
        l.addWidget(self.quality_progress)
        self.quality_status = QLabel('Select a completed book and narrator to scan its chapter WAVs.')
        self.quality_status.setWordWrap(True)
        l.addWidget(self.quality_status)
        results_bar = QHBoxLayout()
        results_bar.addWidget(title_label('Flagged audio', 14))
        results_bar.addStretch()
        results_bar.addWidget(QLabel('Show:'))
        self.quality_filter = QComboBox()
        self.quality_filter.addItems([
            'Needs review', 'All issues', 'Errors only',
            'Warnings only', 'Reviewed', 'Dismissed'])
        self.quality_filter.currentIndexChanged.connect(self.quality_show_issues)
        results_bar.addWidget(self.quality_filter)
        l.addLayout(results_bar)
        self.quality_table = QTableWidget(0, 6)
        self.quality_table.setHorizontalHeaderLabels([
            'Severity', 'EPUB #', 'Chunk', 'Issue', 'Time', 'Review status'])
        self.setup_table(self.quality_table)
        self.quality_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        l.addWidget(self.quality_table, 1)
        commands = QHBoxLayout()
        commands.addWidget(mk_button('Review selected chapter…', self.quality_open_editor))
        commands.addWidget(mk_button('Play flagged WAV', self.quality_play_audio))
        commands.addWidget(mk_button('Mark reviewed', lambda: self.quality_mark('reviewed')))
        commands.addWidget(mk_button('Dismiss', lambda: self.quality_mark('dismissed')))
        commands.addWidget(mk_button('Reopen', lambda: self.quality_mark('needs_review')))
        commands.addWidget(mk_button('Open report folder', self.quality_open_folder))
        commands.addStretch()
        l.addLayout(commands)
        note = QLabel('Auto-QC runs after the queue empties, in a separate CPU-only process. '
            'Deep chunk checks are optional and slower. Scan findings are advisory: '
            'no audio is regenerated or rejected automatically. '
            'Reviewed/dismissed decisions reset if their WAV changes. '
            'The chapter WAV is authoritative; deleted raw caches are not audio failures.')
        note.setWordWrap(True)
        note.setObjectName('muted')
        l.addWidget(note)

    def quality_refresh_books(self):
        """Mirror library selections without disturbing Generate/Review pickers."""
        selected = self.quality_book.currentData()
        self.quality_book.blockSignals(True)
        self.quality_book.clear()
        for book in self.store.books():
            self.quality_book.addItem(f"{book['title']} — {book['author']}", book['id'])
        position = self.quality_book.findData(selected if selected is not None else self.current_book_id)
        if position >= 0:
            self.quality_book.setCurrentIndex(position)
        self.quality_book.blockSignals(False)
        self.quality_book_changed()

    def quality_book_changed(self, *_):
        """Group a book's queue parts by exact narrator folder, not display name."""
        self.quality_narrator.blockSignals(True)
        self.quality_narrator.clear()
        self.quality_groups = []
        book_id = self.quality_book.currentData()
        if book_id is not None:
            try:
                self.converter = self.converter or load_converter()
                book = self.store.book(book_id)
                history = [dict(row) for row in self.store.jobs()]
                history.extend(self.store.recorded_jobs_for_export(book_id))
                self.quality_groups = collect_export_groups(
                    history, book_id, self.converter.book_folder)
                # A narrator may have completed chapter WAVs even if every
                # queue part was removed; those recordings still need QC.
                base = self.converter.book_folder(Path(book['path']))
                candidates = recorded_folders(base)
                known = {str(group['folder'].resolve()) for group in self.quality_groups}
                for folder in candidates:
                    if not (folder / 'manifest.json').is_file() or str(folder.resolve()) in known:
                        continue
                    try:
                        details = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
                        voice = details.get('voice_path')
                        mode = details.get('acting_mode', 'standard')
                    except (ValueError, OSError, TypeError, AttributeError):
                        voice = None
                        mode = 'expressive' if folder.name == 'expressive' else 'standard'
                    self.quality_groups.append({
                        'folder': folder, 'voice_path': voice, 'acting_mode': mode,
                        'parts': [], 'unfinished': [], 'indices': []})
                for n, group in enumerate(self.quality_groups):
                    self.quality_narrator.addItem(
                        f"{voice_name(group['voice_path'])}{delivery_label(group.get('acting_mode', 'standard'))} · {len(group['parts'])} part(s)", n)
            except Exception as exc:
                self.quality_status.setText(f'Cannot locate narrator audio: {exc}')
        self.quality_narrator.blockSignals(False)
        self.quality_load_report()

    def quality_selected_group(self):
        """Return the selected narrator's finished/unfinished queue group."""
        n = self.quality_narrator.currentData()
        return self.quality_groups[n] if isinstance(n, int) and 0 <= n < len(self.quality_groups) else None

    def quality_load_report(self, *_):
        """Display the previous scan when navigating back to Quality Control."""
        group = self.quality_selected_group()
        self.quality_report = None
        self.quality_progress.setValue(0)
        if not group:
            self.quality_status.setText('No queued audiobook parts were found for this book.')
            self.quality_show_issues()
            return
        path = group['folder'] / 'quality_reports' / 'summary.json'
        if path.is_file():
            try:
                self.quality_report = json.loads(path.read_text(encoding='utf-8'))
                r = self.quality_report
                m = r.get('metrics', {})
                reviewed = quality_review_counts(r, group['folder'])
                self.quality_status.setText(
                    f"Last scan: {m.get('chapters_scanned', 0)} chapters, "
                    f"{m.get('chunks_scanned', 0)} chunks; "
                    f"{r.get('errors', 0)} errors, {r.get('warnings', 0)} warnings. "
                    f"{reviewed['needs_review']} need review "
                    f"({reviewed['reviewed']} reviewed, {reviewed['dismissed']} dismissed). "
                    f"{m.get('raw_chunks_unavailable', 0)} missing raw chunks (not errors).")
                self.quality_progress.setValue(100)
            except (ValueError, OSError, TypeError):
                self.quality_status.setText('Saved scan report is unreadable. Run a fresh scan.')
        else:
            self.quality_status.setText('No QC scan yet. Scan chapters first; select deep scan to check saved chunks.')
        self.quality_show_issues()

    def quality_show_issues(self, *_):
        """Filter by severity and persistent audio-revision-aware review state."""
        group = self.quality_selected_group()
        folder = group['folder'] if group else None
        all_issues = (self.quality_report or {}).get('issues', [])
        states = load_quality_states(folder) if folder else {}
        visible = []
        for problem in all_issues:
            status = quality_issue_status(problem, folder, states) if folder else 'needs_review'
            selected = self.quality_filter.currentIndex()
            if selected == 0 and status != 'needs_review':
                continue
            if selected == 2 and problem.get('severity') != 'error':
                continue
            if selected == 3 and problem.get('severity') != 'warning':
                continue
            if selected == 4 and status != 'reviewed':
                continue
            if selected == 5 and status != 'dismissed':
                continue
            visible.append((problem, status))
        self.quality_visible_issues = [i for i, _ in visible[:1000]]
        self.quality_table.setRowCount(len(self.quality_visible_issues))
        for r, (entry, review) in enumerate(visible[:1000]):
            values = (entry.get('severity', '').upper(), str(entry.get('chapter', '')),
                      str(entry.get('chunk') or '—'), entry.get('message', ''),
                      fmt_seconds(entry['seconds']) if entry.get('seconds') is not None else '—',
                      review.replace('_', ' ').capitalize())
            for col, val in enumerate(values):
                existing = self.quality_table.item(r, col)
                if existing is None:
                    self.quality_table.setItem(r, col, item(val))
                elif existing.text() != val:
                    existing.setText(val)

    def quality_mark(self, new_status):
        """Keep manual review decisions independent of fresh scanner results."""
        issue = self.quality_current_issue()
        group = self.quality_selected_group()
        if not issue or not group:
            self.statusBar().showMessage('Select a flagged issue first.')
            return
        try:
            set_quality_status(issue, group['folder'], new_status)
            self.quality_load_report()
            self.statusBar().showMessage('Quality review state saved. Audio was not modified.')
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, 'Could not save QC review state', str(exc))

    def quality_chapters(self, folder, required):
        """Include all assembled chapters and any newly completed required sections."""
        present = set()
        manifest = Path(folder) / 'manifest.json'
        if manifest.is_file():
            try:
                records = json.loads(manifest.read_text(encoding='utf-8')).get('chapters', {})
                for key in records:
                    if str(key).isdecimal() and (Path(folder) / 'chapters' / f'{int(key):04d}.wav').is_file():
                        present.add(int(key))
            except (ValueError, OSError, TypeError, AttributeError):
                pass
        return sorted(set(required) | present)

    def quality_launch(self, folder, chapters, required, *, automatic=False, deep=False):
        """Start the same independent read-only scanner for manual and auto QC."""
        if self.quality_proc is not None or self.proc is not None:
            return False
        if not chapters:
            return False
        self.auto_quality_scanning = bool(automatic)
        self.quality_target = Path(folder)
        self.quality_buffer = ''
        self.quality_proc = QProcess(self)
        proc = self.quality_proc
        proc.setProgram(sys.executable)
        args = ['-u', str(SCRIPTS / 'audiobookai_quality.py'),
                '--folder', str(folder),
                '--chapters', ','.join(map(str, chapters)),
                '--required', ','.join(map(str, sorted(required)))]
        if deep:
            args.append('--deep')
        proc.setArguments(args)
        proc.setWorkingDirectory(str(ROOT))
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(self.quality_process_output)
        proc.finished.connect(self.quality_finished)
        proc.errorOccurred.connect(self.quality_process_error)
        self.quality_scan_button.setEnabled(False)
        self.quality_stop_button.setEnabled(True)
        self.quality_progress.setValue(0)
        label = 'Automatic QC' if automatic else 'QC'
        self.quality_status.setText(
            f'{label}: scanning {len(chapters)} chapters; unfinished sections are excluded.')
        proc.start()
        return True

    def scan_quality(self):
        """Manual scan requires completed audio and an idle converter."""
        if self.quality_proc is not None:
            return
        if self.proc is not None or self.full_export_proc is not None:
            QMessageBox.information(self, 'Audio is busy',
                'Finish conversion or complete-book export before scanning.')
            return
        editor = getattr(self, 'editor_dialog', None)
        if editor is not None and editor.isVisible() and editor.proc is not None:
            QMessageBox.information(self, 'Audio editor busy', 'Finish editing before scanning.')
            return
        group = self.quality_selected_group()
        if not group:
            QMessageBox.information(self, 'No audiobook parts',
                                    'Choose a book with saved narration first.')
            return
        required = set()
        for job in group.get('parts', []):
            if job.get('status') == 'complete':
                required.update(json.loads(job['indices']))
        chapters = self.quality_chapters(group['folder'], required)
        if not chapters:
            QMessageBox.information(self, 'No chapter WAVs yet',
                                    'Generate at least one chapter before scanning.')
            return
        self.quality_launch(group['folder'], chapters, required,
                            deep=self.quality_deep.isChecked())

    def quality_record_completion(self, job):
        """Note only verified completed parts; never queue an automatic scan mid-TTS."""
        if not self.quality_auto.isChecked() or not job:
            return
        try:
            self.converter = self.converter or load_converter()
            voice = Path(job['voice_path']) if job['voice_path'] else None
            folder = self.converter.book_folder(
                Path(job['book_path']), voice, job['acting_mode'])
            entries = self.auto_quality_completed.setdefault(str(folder), set())
            entries.update(int(i) for i in json.loads(job['indices']))
        except (OSError, ValueError, TypeError, KeyError):
            self.write_log('Auto-QC: could not identify completed part; manual scan is available.')

    def quality_queue_drained(self):
        """Schedule completed editions, but never scan while generation is running."""
        if not self.quality_auto.isChecked() or not self.auto_quality_completed:
            return
        for folder, required in self.auto_quality_completed.items():
            self.auto_quality_pending.append((Path(folder), set(required)))
        self.auto_quality_completed.clear()
        self.auto_quality_attention = 0
        self.auto_quality_failed = 0
        self.auto_quality_cancelled = False
        self.quality_next_automatic()

    def quality_next_automatic(self):
        if self.proc is not None or self.run_queue or self.full_export_proc is not None:
            return
        if self.quality_proc is not None:
            return
        if not self.quality_auto.isChecked():
            self.auto_quality_pending.clear()
            self.auto_quality_attention = 0
            return
        if not self.auto_quality_pending:
            if self.auto_quality_attention:
                post_optional_alert(self, 'quality_attention')
            self.statusBar().showMessage(
                f'Automatic QC finished: {self.auto_quality_attention} issues need review'
                f'; {self.auto_quality_failed} scan failures.')
            self.auto_quality_attention = 0
            self.auto_quality_failed = 0
            return
        folder, required = self.auto_quality_pending.pop(0)
        chapters = self.quality_chapters(folder, required)
        if not self.quality_launch(
                folder, chapters, required, automatic=True,
                deep=self.quality_deep.isChecked()):
            self.auto_quality_failed += 1
            QTimer.singleShot(50, self.quality_next_automatic)

    def quality_process_output(self):
        """Consume machine-readable worker progress without rebuilding issue rows."""
        if self.quality_proc is None:
            return
        self.quality_buffer += bytes(self.quality_proc.readAllStandardOutput()).decode('utf-8', 'replace')
        while '\n' in self.quality_buffer:
            line, self.quality_buffer = self.quality_buffer.split('\n', 1)
            if not line.startswith(QC_EVENT_PREFIX):
                if line.strip():
                    self.write_log('QC: ' + line.strip())
                continue
            try:
                event = json.loads(line[len(QC_EVENT_PREFIX):])
                if event.get('kind') == 'progress':
                    self.quality_progress.setValue(int(100 * event['current'] / max(1, event['total'])))
                    self.quality_status.setText(
                        f"Scanning EPUB section {event['chapter']} "
                        f"({event['current']}/{event['total']})… "
                        f"{event['issues']} potential issues found so far.")
            except (ValueError, KeyError, TypeError):
                self.write_log('QC: unrecognized progress event')

    def quality_process_error(self, _error):
        """Log failed subprocess launches; finished() releases the Qt wrapper."""
        if self.quality_proc is not None:
            self.quality_status.setText('Quality scan process failed: ' + self.quality_proc.errorString())
            if _error == QProcess.FailedToStart:
                p = self.quality_proc
                self.quality_proc = None
                self.quality_scan_button.setEnabled(True)
                self.quality_stop_button.setEnabled(False)
                p.deleteLater()
                if self.auto_quality_scanning:
                    self.auto_quality_scanning = False
                    self.auto_quality_failed += 1
                    QTimer.singleShot(100, self.quality_next_automatic)

    def quality_finished(self, exit_code, exit_status):
        """Release the worker, then load one atomic report into the issues table."""
        p = self.quality_proc
        if p is None:
            return
        self.quality_process_output()
        self.quality_proc = None
        self.quality_scan_button.setEnabled(True)
        self.quality_stop_button.setEnabled(False)
        successful = exit_code == 0 and exit_status == QProcess.NormalExit
        automatic = self.auto_quality_scanning
        self.auto_quality_scanning = False
        target = self.quality_target
        p.deleteLater()
        if successful:
            selected = self.quality_selected_group()
            if selected and Path(selected['folder']).resolve() == Path(target).resolve():
                self.quality_load_report()
            self.quality_progress.setValue(100)
            if automatic:
                try:
                    report = json.loads((Path(target) / 'quality_reports' / 'summary.json')
                                        .read_text(encoding='utf-8'))
                    tally = quality_review_counts(report, target)
                    self.auto_quality_attention += tally['needs_review']
                    self.quality_status.setText(
                        f"Automatic QC complete: {report['errors']} errors, "
                        f"{report['warnings']} warnings; {tally['needs_review']} need review.")
                    self.write_log(f"Automatic QC: {tally['needs_review']} findings need review "
                                   f"({report['errors']} errors, {report['warnings']} warnings).")
                except (OSError, ValueError, TypeError, KeyError):
                    self.auto_quality_failed += 1
            else:
                self.statusBar().showMessage('Quality Control scan complete.')
        else:
            self.quality_status.setText('QC scan stopped or failed; audio remains unchanged.')
            if automatic:
                self.auto_quality_failed += 1
        if automatic:
            if self.auto_quality_cancelled:
                self.auto_quality_cancelled = False
                self.quality_status.setText('Automatic QC cancelled; audio and reports preserved.')
            else:
                QTimer.singleShot(150, self.quality_next_automatic)
        elif self.auto_quality_pending:
            QTimer.singleShot(150, self.quality_next_automatic)
        if self.auto_quality_restart_selected is not None:
            job_id, single_part = self.auto_quality_restart_selected
            QTimer.singleShot(
                150, lambda: self.resume_selected_after_quality(job_id, single_part))
        elif self.auto_quality_restart_queue:
            self.auto_quality_restart_queue = False
            if self.run_queue:
                QTimer.singleShot(150, self.continue_queue_if_requested)

    def resume_selected_after_quality(self, job_id, single_part):
        # Pause/Stop during the timer gap must cancel the deferred launch.
        if self.auto_quality_restart_selected != (job_id, single_part):
            return
        self.auto_quality_restart_selected = None
        job = self.store.job(job_id)
        if job is not None and job['status'] == 'queued' and self.proc is None:
            self.run_queue = not single_part
            self.start_job(job_id)

    def stop_quality(self):
        """Stop only the independent scanner, leaving all audio and jobs intact."""
        if self.quality_proc is not None:
            if self.auto_quality_scanning:
                self.auto_quality_cancelled = True
                self.auto_quality_pending.clear()
                self.auto_quality_attention = 0
            self.quality_proc.kill()

    def quality_current_issue(self):
        """Find the selected issue independent of sorted/filtered table text."""
        row = self.quality_table.currentRow()
        if 0 <= row < len(self.quality_visible_issues):
            return self.quality_visible_issues[row]
        return None

    def quality_play_audio(self):
        """Play the flagged chunk WAV or assembled chapter using desktop audio."""
        problem = self.quality_current_issue()
        path = Path(problem.get('path') or '') if problem else None
        if path is not None and path.is_file() and path.suffix.lower() == '.wav':
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QMessageBox.information(self, 'Audio unavailable',
                'Choose an issue with an existing WAV file, or regenerate its missing chapter.')

    def quality_open_folder(self):
        """Open the narrator-local report directory without touching the WAVs."""
        group = self.quality_selected_group()
        if group:
            folder = group['folder'] / 'quality_reports'
            if folder.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
                return
        QMessageBox.information(self, 'No report yet', 'Run a Quality Control scan first.')

    def quality_open_editor(self):
        """Select the flagged chapter on Review Audio and open its chunk editor."""
        problem = self.quality_current_issue()
        group = self.quality_selected_group()
        book_id = self.quality_book.currentData()
        if not problem or not group or book_id is None:
            QMessageBox.information(self, 'Select an issue', 'Choose a flagged chapter first.')
            return
        self.review_book.setCurrentIndex(self.review_book.findData(book_id))
        self.change_page(3)
        target = (group['folder'] / 'chapters' / f"{int(problem['chapter']):04d}.wav").resolve()
        for r in range(self.review_table.rowCount()):
            cell = self.review_table.item(r, 0)
            if cell is not None and Path(str(cell.data(Qt.UserRole))).resolve() == target:
                self.review_table.selectRow(r)
                self.review_table.scrollToItem(cell)
                self.open_chunk_editor()
                editor = getattr(self, 'editor_dialog', None)
                number = problem.get('chunk')
                if editor is not None and isinstance(number, int) and number > 0:
                    def focus_chunk():
                        if editor.isVisible():
                            for i in range(editor.table.rowCount()):
                                cell = editor.table.item(i, 0)
                                if cell is not None and cell.text() == str(number):
                                    editor.table.selectRow(i)
                                    editor.table.scrollToItem(cell)
                                    return
                    QTimer.singleShot(150, focus_chunk)
                return
        QMessageBox.information(self, 'Chapter not ready',
            'This chapter has no assembled WAV to edit yet. Rebuild the missing chapter first.')

    def make_pronunciation_page(self):
        """Edit global/book-level text hints for NEW queued audio only.

        Chatterbox consumes ordinary text rather than an IPA lexicon. A spoken
        hint is a phonetic respelling and does not guarantee model compliance.
        """
        layout = self.page_base('Pronunciation dictionary',
            'Teach future narration how to read names and unusual words. '
            'Changes apply to NEW queued parts only. Existing jobs, WAVs and M4Bs stay unchanged.')
        selection = QHBoxLayout()
        selection.addWidget(QLabel('Dictionary:'))
        self.pron_scope = QComboBox()
        self.pron_scope.addItem('Global (all books)', 'global')
        self.pron_scope.addItem('Specific book', 'book')
        self.pron_scope.currentIndexChanged.connect(self.pronunciation_refresh)
        selection.addWidget(self.pron_scope)
        self.pron_book = QComboBox()
        self.pron_book.currentIndexChanged.connect(self.pronunciation_refresh)
        selection.addWidget(self.pron_book, 2)
        layout.addLayout(selection)
        self.pron_table = QTableWidget(0, 2)
        self.pron_table.setHorizontalHeaderLabels(['Written in EPUB', 'Spoken text for Chatterbox'])
        self.setup_table(self.pron_table)
        self.pron_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.pron_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.pron_table.itemSelectionChanged.connect(self.pronunciation_select)
        layout.addWidget(self.pron_table, 1)
        fields = QHBoxLayout()
        self.pron_term = QLineEdit()
        self.pron_term.setPlaceholderText('e.g. Nynaeve')
        self.pron_spoken = QLineEdit()
        self.pron_spoken.setPlaceholderText('e.g. Nigh-neev')
        fields.addWidget(QLabel('Written:'))
        fields.addWidget(self.pron_term, 2)
        fields.addWidget(QLabel('Say:'))
        fields.addWidget(self.pron_spoken, 2)
        layout.addLayout(fields)
        actions = QHBoxLayout()
        actions.addWidget(mk_button('Add / update rule', self.pronunciation_save))
        actions.addWidget(mk_button('Delete selected', self.pronunciation_delete))
        actions.addWidget(mk_button('Clear fields', self.pronunciation_clear))
        actions.addStretch()
        layout.addLayout(actions)
        preview = QHBoxLayout()
        self.pron_example = QLineEdit()
        self.pron_example.setPlaceholderText('Preview a sentence without generating audio…')
        self.pron_example.textChanged.connect(self.pronunciation_preview)
        preview.addWidget(self.pron_example, 1)
        layout.addLayout(preview)
        self.pron_preview_label = QLabel('Pronunciation preview appears here.')
        self.pron_preview_label.setWordWrap(True)
        layout.addWidget(self.pron_preview_label)
        note = QLabel('Rules replace text only in Chatterbox input; the source EPUB is never edited. '
            'Book-specific terms override global ones. Queued parts freeze their rules; '
            'audio review/rebuild uses the saved rules from each chapter. '
            'Use sound-alike words, not IPA or SSML; actual pronunciation varies by model.')
        note.setObjectName('muted')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.pronunciation_refresh_books()

    def pronunciation_scope_path(self):
        """Return the selected editable dictionary scope and EPUB path."""
        scope = self.pron_scope.currentData()
        book_id = self.pron_book.currentData()
        book = self.store.book(book_id) if book_id is not None else None
        return scope, book['path'] if book is not None else None

    def pronunciation_refresh_books(self):
        """Refresh the book picker independently from the library/queue selection."""
        selected = self.pron_book.currentData()
        self.pron_book.blockSignals(True)
        self.pron_book.clear()
        for book in self.store.books():
            self.pron_book.addItem(f"{book['title']} — {book['author']}", book['id'])
        index = self.pron_book.findData(selected if selected is not None else self.current_book_id)
        if index >= 0:
            self.pron_book.setCurrentIndex(index)
        self.pron_book.blockSignals(False)
        self.pronunciation_refresh()

    def pronunciation_refresh(self, *_):
        """Display only global OR current book rules without recreating other pages."""
        if not hasattr(self, 'pron_table'):
            return
        scope, path = self.pronunciation_scope_path()
        self.pron_book.setEnabled(scope == 'book')
        try:
            rules = sorted(scoped_rules(scope, path), key=lambda r: r['term'].casefold())
        except Exception as exc:
            self.statusBar().showMessage(f'Pronunciation dictionary could not be read: {exc}')
            rules = []
        table = self.pron_table
        table.blockSignals(True)
        table.setRowCount(len(rules))
        for row, rule in enumerate(rules):
            for column, value in enumerate((rule['term'], rule['spoken'])):
                existing = table.item(row, column)
                if existing is None:
                    table.setItem(row, column, item(value))
                elif existing.text() != value:
                    existing.setText(value)
        table.blockSignals(False)
        self.pronunciation_preview()

    def pronunciation_select(self):
        """Copy selected dictionary entry into editable fields."""
        row = self.pron_table.currentRow()
        if row >= 0:
            source = self.pron_table.item(row, 0)
            spoken = self.pron_table.item(row, 1)
            if source and spoken:
                self.pron_term.setText(source.text())
                self.pron_spoken.setText(spoken.text())

    def pronunciation_clear(self):
        """Clear entry fields without deleting anything from the dictionary."""
        self.pron_term.clear()
        self.pron_spoken.clear()
        self.pron_table.clearSelection()

    def pronunciation_save(self):
        """Save a single mapping for future jobs; existing snapshots remain frozen."""
        try:
            scope, path = self.pronunciation_scope_path()
            save_rule(scope, path, self.pron_term.text(), self.pron_spoken.text())
        except Exception as exc:
            self.error('Invalid pronunciation rule', exc)
            return
        self.pronunciation_refresh()
        self.statusBar().showMessage('Saved pronunciation rule for new queued parts.')

    def pronunciation_delete(self):
        """Remove the entry under the selected scope, not rules in other scopes."""
        row = self.pron_table.currentRow()
        entry = self.pron_table.item(row, 0) if row >= 0 else None
        if entry is None:
            return
        try:
            scope, path = self.pronunciation_scope_path()
            delete_rule(scope, path, entry.text())
        except Exception as exc:
            self.error('Unable to delete pronunciation rule', exc)
            return
        self.pronunciation_clear()
        self.pronunciation_refresh()
        self.statusBar().showMessage('Deleted dictionary rule for future queued parts.')

    def pronunciation_preview(self, *_):
        """Show a safe, text-only approximation of substitutions before synthesis."""
        example = self.pron_example.text()
        scope, path = self.pronunciation_scope_path()
        if not example:
            self.pron_preview_label.setText('Enter a sentence to preview spoken-text substitutions.')
            return
        try:
            if scope == 'global' or not path:
                rules = scoped_rules('global', None)
            else:
                rules = effective_rules(path)
            self.pron_preview_label.setText('Spoken text: ' + apply_rules(example, rules))
        except Exception as exc:
            self.pron_preview_label.setText(f'Preview unavailable: {exc}')

    def make_archive_page(self):
        """Build a single-purpose offline archive workflow for completed books.

        The UI never encodes audio itself. It verifies queue sections and
        launches an isolated worker to create a chapter-marked archival M4B.
        """
        l = self.page_base('Archive complete audiobooks',
            'Package finished parts as one M4B with chapter markers, cover art and library metadata. '
            'Export directly to an external drive without rerunning narration.', scroll=True)
        book_row = QHBoxLayout()
        book_row.addWidget(QLabel('Book:'))
        self.archive_book = QComboBox()
        self.archive_book.currentIndexChanged.connect(self.archive_book_changed)
        book_row.addWidget(self.archive_book, 1)
        book_row.addWidget(mk_button('Refresh', self.archive_refresh_books))
        l.addLayout(book_row)
        narrator_row = QHBoxLayout()
        narrator_row.addWidget(QLabel('Narrator / finished parts:'))
        self.archive_narrator = QComboBox()
        self.archive_narrator.currentIndexChanged.connect(self.archive_narrator_changed)
        narrator_row.addWidget(self.archive_narrator, 1)
        l.addLayout(narrator_row)
        self.archive_summary = QLabel('Select a book to see its completed parts.')
        self.archive_summary.setWordWrap(True)
        l.addWidget(self.archive_summary)
        l.addWidget(title_label('Archival metadata', 14))
        grid = QGridLayout()
        self.archive_title = QLineEdit()
        self.archive_author = QLineEdit()
        self.archive_series = QLineEdit()
        self.archive_volume = QLineEdit()
        self.archive_voice_name = QLineEdit()
        self.archive_cover = QLineEdit()
        self.archive_cover.setPlaceholderText('Leave blank to extract the cover from the EPUB automatically')
        for i, (label, widget) in enumerate([
            ('Title', self.archive_title), ('Author', self.archive_author),
            ('Series (optional)', self.archive_series), ('Series number (optional)', self.archive_volume),
            ('Narrator', self.archive_voice_name), ('Cover JPEG/PNG (optional)', self.archive_cover),
        ]):
            grid.addWidget(QLabel(label), i, 0)
            grid.addWidget(widget, i, 1)
        grid.addWidget(mk_button('Browse…', self.archive_browse_cover), 5, 2)
        l.addLayout(grid)
        row = QHBoxLayout()
        row.addWidget(mk_button('Save book metadata', self.archive_save_metadata))
        row.addWidget(mk_button('Export archival M4B…', self.archive_start_export))
        row.addWidget(mk_button('Open archived folder', self.archive_open_folder))
        row.addStretch()
        l.addLayout(row)
        self.archive_result = QLabel('No archive has been exported for this edition.')
        self.archive_result.setWordWrap(True)
        l.addWidget(self.archive_result)
        guidance = QLabel('An edition is ready only when every queued part for one narrator is finished. '
            'The worker uses existing WAVs to create or refresh the complete M4B, then copies AAC audio '
            'without re-encoding it. Archived files are separate from your working parts.')
        guidance.setWordWrap(True)
        guidance.setObjectName('muted')
        l.addWidget(guidance)
        l.addStretch()

    def archive_refresh_books(self, *_):
        """Reload archive choices without disturbing the currently selected book."""
        selected = self.archive_book.currentData()
        self.archive_book.blockSignals(True)
        self.archive_book.clear()
        for book in self.store.books():
            self.archive_book.addItem(f"{book['title']} — {book['author']}", book['id'])
        if selected is not None:
            found = self.archive_book.findData(selected)
            if found >= 0:
                self.archive_book.setCurrentIndex(found)
        self.archive_book.blockSignals(False)
        self.archive_book_changed()

    def archive_book_changed(self, *_):
        """List available narrator editions for the selected book."""
        book_id = self.archive_book.currentData()
        self.archive_groups = []
        self.archive_narrator.blockSignals(True)
        self.archive_narrator.clear()
        if book_id is not None:
            try:
                conv = self.converter or load_converter()
                self.converter = conv
                # Preserve cleared finished jobs via verified permanent receipts,
                # matching the regular complete-book export's selection.
                history = [dict(row) for row in self.store.jobs()]
                history.extend(self.store.recorded_jobs_for_export(book_id))
                self.archive_groups = collect_export_groups(history, book_id, conv.book_folder)
                for group in self.archive_groups:
                    self.archive_narrator.addItem(
                        f"{voice_name(group['voice_path'])}{delivery_label(group.get('acting_mode', 'standard'))} — {len(group['parts'])} parts, "
                        f"{len(group['unfinished'])} unfinished")
            except Exception as exc:
                self.archive_summary.setText(f'Unable to inspect editions: {exc}')
        self.archive_narrator.blockSignals(False)
        self.archive_narrator_changed()

    def archive_current(self):
        """Return the selected book and narrator-specific group, or empty values."""
        book_id = self.archive_book.currentData()
        idx = self.archive_narrator.currentIndex()
        if book_id is None or idx < 0 or idx >= len(self.archive_groups):
            return None, None
        return self.store.book(book_id), self.archive_groups[idx]

    def archive_narrator_changed(self, *_):
        """Show completion, duration and previously saved edition metadata."""
        book, group = self.archive_current()
        if not book or not group:
            self.archive_summary.setText('No queued parts for this book yet.')
            self.archive_result.setText('No archived edition.')
            return
        try:
            metadata = edition_info(Path(book['path']), group['folder'])
            self.archive_title.setText(metadata.get('title') or book['title'])
            self.archive_author.setText(metadata.get('author') or book['author'])
            self.archive_series.setText(metadata.get('series', ''))
            self.archive_volume.setText(metadata.get('volume', ''))
            self.archive_voice_name.setText(metadata.get('narrator') or voice_name(group['voice_path']))
            self.archive_cover.setText(metadata.get('cover', ''))
            ready = not group['unfinished']
            length = '—'
            coverage_note = ''
            if ready:
                indices = verify_export_group(group, int(book['sections']))
                length = fmt_seconds(audio_duration(group['folder'], indices))
                coverage = export_coverage(indices, int(book['sections']))
                if coverage['interior']:
                    coverage_note = (f" · WARNING: {len(coverage['interior'])} interior "
                                     f"EPUB section(s) missing: "
                                     f"{compact_section_ranges(coverage['interior'])}")
            coverage_source = ('Finish Book coverage' if group.get('finish_book') else
                               f"{len(group['parts'])-len(group['unfinished'])}/{len(group['parts'])} finished parts")
            self.archive_summary.setText(
                f"{'Ready for archive' if ready else 'Still generating'} · {coverage_source} · "
                f"{len(group['indices'])} selected sections · {length} audio{coverage_note}")
            exported = Path(metadata.get('last_export', '')) if metadata.get('last_export') else None
            self.archive_result.setText(f'Last archive: {exported}' if exported and exported.is_file()
                                        else 'No archived M4B currently found.')
        except Exception as exc:
            self.archive_summary.setText(f'Not ready: {exc}')
            self.archive_result.setText('Finish or repair the missing parts before archiving.')

    def archive_details(self):
        """Collect user-entered tags without modifying a source EPUB."""
        return {'title': self.archive_title.text().strip(),
                'author': self.archive_author.text().strip(),
                'series': self.archive_series.text().strip(),
                'volume': self.archive_volume.text().strip(),
                'narrator': self.archive_voice_name.text().strip(),
                'cover': self.archive_cover.text().strip()}

    def archive_browse_cover(self):
        """Select optional user-supplied artwork; otherwise use EPUB artwork."""
        filename, _ = QFileDialog.getOpenFileName(self, 'Choose cover art', str(Path.home()),
                                                  'Image files (*.jpg *.jpeg *.png)')
        if filename:
            self.archive_cover.setText(filename)

    def archive_save_metadata(self):
        """Persist local catalog information independently of an actual export."""
        book, group = self.archive_current()
        if not book or not group:
            return
        try:
            current = edition_info(Path(book['path']), group['folder'])
            current.update(self.archive_details())
            save_edition(Path(book['path']), group['folder'], current)
            self.statusBar().showMessage('Local archival metadata saved')
        except Exception as exc:
            self.error('Unable to save metadata', exc)

    def archive_start_export(self):
        """Validate completion and start an isolated offline metadata/export worker."""
        if self.complete_export_busy():
            QMessageBox.information(self, 'Export busy', 'Finish the active audio task first.')
            return
        editor = getattr(self, 'editor_dialog', None)
        if editor is not None and editor.isVisible() and editor.proc is not None:
            QMessageBox.information(self, 'Audio editor busy', 'Finish the active chapter rebuild first.')
            return
        book, group = self.archive_current()
        if not book or not group:
            QMessageBox.information(self, 'Select an edition', 'Choose a book and narrator first.')
            return
        try:
            indices = verify_export_group(group, int(book['sections']))
            details = self.archive_details()
            if not details['title'] or not details['author']:
                raise ValueError('Title and author are required for archival export.')
            if details['cover'] and not Path(details['cover']).is_file():
                raise ValueError('The selected cover image no longer exists.')
            coverage_note = export_coverage_message(indices, int(book['sections']))
            filename = re.sub(r'[^\w .-]', '_', details['title']).strip()[:100] or 'audiobook'
            destination, _ = QFileDialog.getSaveFileName(
                self, 'Save complete archival audiobook', str(Path.home() / f'{filename}.m4b'),
                'M4B audiobook (*.m4b)')
            if not destination:
                return
            target = Path(destination)
            if target.suffix.lower() != '.m4b':
                target = target.with_suffix('.m4b')
            if QMessageBox.question(
                    self, 'Confirm complete archival coverage',
                    f'Export {len(indices)} EPUB section(s) to:\n{target}\n\n'
                    f'{coverage_note}\n\n'
                    'Continue only if any skipped sections are intentional.',
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            if target.exists() and QMessageBox.question(
                    self, 'Overwrite existing archive', f'Replace the existing file?\n{target}',
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            if self.complete_export_busy():
                QMessageBox.information(self, 'Export busy',
                    'An audio task started while the archive confirmation was open.')
                return
            self.archive_save_metadata()
            args = ['-u', str(SCRIPTS / 'audiobookai_archive.py'),
                    '--epub', str(book['path']), '--folder', str(group['folder']),
                    '--indices', ','.join(map(str, indices)), '--destination', str(target)]
            if group['voice_path']:
                args += ['--voice', str(group['voice_path'])]
            if group.get('acting_mode', 'standard') != 'standard':
                args += ['--acting-mode', group['acting_mode']]
            for key in ('title', 'author', 'series', 'volume', 'narrator'):
                args += [f'--{key}', details[key]]
            if group.get('finish_book'):
                args += ['--fresh-source']
            if details['cover']:
                args += ['--cover', details['cover']]
        except Exception as exc:
            self.error('Cannot archive this edition', exc)
            return
        self.archive_output = target
        self.archive_proc = QProcess(self)
        proc = self.archive_proc
        proc.setProgram(sys.executable)
        proc.setArguments(args)
        proc.setWorkingDirectory(str(ROOT))
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(self.archive_read_output)
        proc.finished.connect(self.archive_finished)
        proc.errorOccurred.connect(self.archive_error)
        self.archive_result.setText(f'Exporting: {target}')
        self.statusBar().showMessage('Archiving complete audiobook in the background…')
        proc.start()

    def archive_read_output(self):
        """Consume only the available child output without rebuilding tables."""
        if self.archive_proc is not None:
            message = bytes(self.archive_proc.readAllStandardOutput()).decode('utf-8', errors='replace')
            if message.strip():
                self.write_log(message.rstrip())

    def archive_error(self, error):
        """Recover the UI state when a child fails before emitting finished."""
        if self.archive_proc is None:
            return
        self.write_log(f'Archive worker process error: {self.archive_proc.errorString()}')
        if error == QProcess.FailedToStart:
            self.archive_result.setText('Unable to launch archive worker')
            self.archive_proc = None
            self.archive_output = None

    def archive_finished(self, exit_code, exit_status):
        """Report archive outcome, preserving all existing source recordings."""
        self.archive_read_output()
        target = self.archive_output
        passed = (exit_code == 0 and exit_status == QProcess.NormalExit
                  and target is not None and target.is_file())
        self.archive_proc = None
        self.archive_output = None
        if passed:
            self.archive_result.setText(f'Archived successfully: {target} ({fmt_size(target.stat().st_size)})')
            self.statusBar().showMessage('Complete audiobook archived')
            self.archive_narrator_changed()
        else:
            self.archive_result.setText('Archive failed; existing M4B parts and WAVs are unchanged. See Queue log.')
            self.statusBar().showMessage('Archive export failed')

    def archive_open_folder(self):
        """Open the saved archive destination, if still available."""
        book, group = self.archive_current()
        if not book or not group:
            return
        saved = edition_info(Path(book['path']), group['folder']).get('last_export', '')
        if saved and Path(saved).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(saved).parent)))
        else:
            QMessageBox.information(self, 'No archive', 'Export a complete edition first.')


    def make_readalong_page(self):
        """Build read-only, chunk-synchronized playback of finished chapter WAVs.

        This page never generates speech. Older chunk indexes lack exact sample
        offsets, so the highlights intentionally describe approximate timing.
        """
        l = self.page_base('Read Along',
            'Read the saved spoken transcript alongside finished chapter audio. '
            'Chunk highlights are estimates; the original EPUB is unchanged.')
        pickers = QHBoxLayout()
        self.reader_book = QComboBox()
        self.reader_book.currentIndexChanged.connect(self.reader_book_changed)
        self.reader_voice = QComboBox()
        self.reader_voice.currentIndexChanged.connect(self.reader_voice_changed)
        self.reader_section = QComboBox()
        self.reader_section.currentIndexChanged.connect(self.reader_section_changed)
        for label, combo in (('Book', self.reader_book), ('Narrator', self.reader_voice),
                             ('Chapter', self.reader_section)):
            pickers.addWidget(QLabel(label))
            pickers.addWidget(combo, 1)
        l.addLayout(pickers)

        self.reader_summary = QLabel('Select a completed chapter to read along.')
        self.reader_summary.setWordWrap(True)
        l.addWidget(self.reader_summary)
        self.reader_text = QPlainTextEdit()
        self.reader_text.setReadOnly(True)
        self.reader_text.setPlaceholderText('Saved narration chunks will appear here.')
        self.reader_text.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.reader_text.viewport().installEventFilter(self)
        l.addWidget(self.reader_text, 1)

        controls = QHBoxLayout()
        controls.addWidget(mk_button('▶ Play / pause', self.reader_toggle))
        controls.addWidget(mk_button('■ Stop', self.reader_stop))
        controls.addWidget(mk_button('✎ Edit chapter', self.reader_open_editor))
        self.reader_position = QSlider(Qt.Horizontal)
        self.reader_position.setRange(0, 0)
        self.reader_position.sliderReleased.connect(self.reader_seek_slider)
        controls.addWidget(self.reader_position, 1)
        self.reader_clock = QLabel('0:00 / 0:00')
        controls.addWidget(self.reader_clock)
        l.addLayout(controls)

        self.reader_folder = None
        self.reader_timeline = []
        self.reader_current = -1
        self.reader_voice_manifest = None
        self.reader_wav_path = None
        self.reader_audio = None
        self.reader_active_identity = None
        self.reader_last_ms = 0
        self.reader_last_persist_ms = 0
        self.reader_pending_resume = None
        self.reader_switching = False
        # Keep FFmpeg/NVIDIA multimedia backend unloaded during long TTS jobs.

    def reader_initialize_audio(self):
        """Initialize QtMultimedia only when the Read Along page is requested."""
        if self.reader_audio is not None:
            return
        try:
            from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
            self.reader_audio = QMediaPlayer(self)
            self.reader_output = QAudioOutput(self)
            self.reader_output.setVolume(0.9)
            self.reader_audio.setAudioOutput(self.reader_output)
            self.reader_audio.positionChanged.connect(self.reader_position_changed)
            self.reader_audio.mediaStatusChanged.connect(self.reader_media_status_changed)
            self.reader_audio.durationChanged.connect(
                lambda ms: self.reader_position.setMaximum(max(0, ms)))
            self.reader_audio.errorOccurred.connect(self.reader_playback_error)
            if self.reader_wav_path:
                self.reader_audio.setSource(QUrl.fromLocalFile(self.reader_wav_path))
        except ImportError:
            self.reader_summary.setText(
                'Qt multimedia support is unavailable. Install the matching PySide6 QtMultimedia component.')

    def reader_refresh_books(self):
        """Restore last book on first use; keep an already loaded chapter untouched."""
        before = self.reader_book.currentData()
        wanted = before
        if wanted is None:
            wanted = self.prefs.value('reader/book_id', -1, type=int)
        self.reader_book.blockSignals(True)
        self.reader_book.clear()
        for book in self.store.books():
            self.reader_book.addItem(f"{book['title']} — {book['author']}", book['id'])
        idx = self.reader_book.findData(wanted)
        if idx >= 0:
            self.reader_book.setCurrentIndex(idx)
        self.reader_book.blockSignals(False)
        current = self.reader_book.currentData()
        if (current == before and self.reader_active_identity is not None
                and self.reader_active_identity[0] == current):
            return
        self.reader_book_changed()
    def reader_book_changed(self, *_):
        """Switch books without replacing the last saved playback position with zero."""
        self.reader_save_progress()
        self.reader_pause_for_transition()
        self.reader_voice.blockSignals(True)
        self.reader_voice.clear()
        book_id = self.reader_book.currentData()
        if book_id is not None:
            book = self.store.book(book_id)
            if book:
                try:
                    self.converter = self.converter or load_converter()
                    base = self.converter.book_folder(Path(book['path']))
                    manifest_paths = [folder / 'manifest.json' for folder in recorded_folders(base)]
                    for path in manifest_paths:
                        if path.is_file():
                            info = json.loads(path.read_text(encoding='utf-8'))
                            self.reader_voice.addItem(
                                voice_name(info.get('voice_path')) + delivery_label(info.get('acting_mode', 'standard')), str(path))
                    if book_id == self.prefs.value('reader/book_id', -1, type=int):
                        previous = self.prefs.value('reader/manifest', '', type=str)
                        idx = self.reader_voice.findData(previous)
                        if idx >= 0:
                            self.reader_voice.setCurrentIndex(idx)
                except (OSError, ValueError, TypeError) as exc:
                    self.reader_summary.setText('Cannot load narrator manifests: ' + str(exc))
        self.reader_voice.blockSignals(False)
        self.reader_voice_changed()
    def reader_voice_changed(self, *_):
        """Restore saved chapter only for the matching book and narrator."""
        self.reader_save_progress()
        self.reader_pause_for_transition()
        self.reader_section.blockSignals(True)
        self.reader_section.clear()
        self.reader_voice_manifest = None
        selected = self.reader_voice.currentData()
        if selected:
            try:
                self.reader_voice_manifest = Path(selected)
                manifest = json.loads(self.reader_voice_manifest.read_text(encoding='utf-8'))
                for key, chapter in sorted(manifest.get('chapters', {}).items(),
                                           key=lambda value: int(value[0])):
                    if isinstance(chapter, dict) and Path(chapter.get('wav', '')).is_file():
                        self.reader_section.addItem(
                            f"{int(key):03d} — {chapter.get('title', '')}", int(key))
                if (self.reader_book.currentData() ==
                        self.prefs.value('reader/book_id', -1, type=int)
                        and selected == self.prefs.value('reader/manifest', '', type=str)):
                    previous = self.prefs.value('reader/chapter', -1, type=int)
                    idx = self.reader_section.findData(previous)
                    if idx >= 0:
                        self.reader_section.setCurrentIndex(idx)
            except (OSError, ValueError, TypeError) as exc:
                self.reader_summary.setText('Cannot inspect chapters: ' + str(exc))
        self.reader_section.blockSignals(False)
        self.reader_section_changed()
    def reader_section_changed(self, *_, force=False):
        """Load a finished chapter and restore saved position only on an identity match."""
        chapter = self.reader_section.currentData()
        manifest = self.reader_voice.currentData()
        identity = (self.reader_book.currentData(), str(manifest or ''), chapter)
        if not force and identity == self.reader_active_identity and self.reader_wav_path:
            return
        self.reader_save_progress()
        self.reader_pause_for_transition()
        self.reader_switching = True
        self.reader_active_identity = None
        self.reader_current = -1
        self.reader_timeline = []
        self.reader_wav_path = None
        self.reader_pending_resume = None
        self.reader_text.clear()
        self.reader_text.setExtraSelections([])
        if chapter is None or not manifest:
            self.reader_summary.setText('No completed chapter selected.')
            self.reader_last_ms = 0
            self.reader_switching = False
            return
        try:
            self.reader_voice_manifest = Path(manifest)
            self.reader_folder = self.reader_voice_manifest.parent
            data = read_chapter(self.reader_folder, chapter)
            self.reader_timeline = data['chunks']
            self.reader_wav_path = data['wav']
            # One displayed QTextBlock per saved spoken chunk for click-to-seek.
            self.reader_text.setPlainText('\n'.join(c['text'] for c in self.reader_timeline))
            self.reader_summary.setText(
                f"{data['title']} · {len(self.reader_timeline)} chunks · "
                f"{data['timing']}. Text reflects saved narration and may contain "
                'pronunciation substitutions or rebuilt replacement takes.')
            self.reader_position.setMaximum(data['duration_ms'])
            saved_identity = (
                self.prefs.value('reader/book_id', -1, type=int),
                self.prefs.value('reader/manifest', '', type=str),
                self.prefs.value('reader/chapter', -1, type=int))
            resume = (clamp_resume_ms(self.prefs.value('reader/position_ms', 0),
                                      data['duration_ms'])
                      if saved_identity == identity else 0)
            self.reader_active_identity = identity
            self.reader_last_ms = resume
            self.reader_last_persist_ms = resume
            if self.reader_audio is not None:
                # Clearing first forces the media backend to re-open rebuilt WAVs.
                self.reader_pending_resume = resume if resume else None
                self.reader_audio.setSource(QUrl())
                self.reader_audio.setSource(QUrl.fromLocalFile(self.reader_wav_path))
            self.reader_position_changed(resume)
            self.reader_save_progress()
        except Exception as exc:
            self.reader_active_identity = None
            self.reader_summary.setText('Read Along cannot load this chapter: ' + str(exc))
        finally:
            self.reader_switching = False
    def reader_toggle(self):
        """Play or pause the assembled chapter WAV through QtMultimedia."""
        if self.reader_audio is None or not self.reader_wav_path:
            return
        from PySide6.QtMultimedia import QMediaPlayer
        if self.reader_audio.playbackState() == QMediaPlayer.PlayingState:
            self.reader_audio.pause()
        else:
            self.reader_audio.play()

    def reader_stop(self):
        """Stop the user-selected playback and intentionally reset this chapter to zero."""
        if self.reader_audio is not None:
            self.reader_audio.stop()
        self.reader_pending_resume = None
        self.reader_last_ms = 0
        self.reader_position_changed(0)
        self.reader_save_progress()

    def reader_pause_for_transition(self):
        """Pause playback without erasing the saved reading position."""
        if self.reader_audio is not None:
            self.reader_audio.pause()

    def reader_save_progress(self):
        """Save only an actually loaded chapter, not transient combobox changes."""
        identity = getattr(self, 'reader_active_identity', None)
        if identity is None or identity[0] is None or identity[2] is None:
            return
        self.prefs.setValue('reader/book_id', int(identity[0]))
        self.prefs.setValue('reader/manifest', identity[1])
        self.prefs.setValue('reader/chapter', int(identity[2]))
        self.prefs.setValue('reader/position_ms', max(0, int(self.reader_last_ms)))
        self.reader_last_persist_ms = self.reader_last_ms

    def reader_media_status_changed(self, status):
        """Wait for an audio source to load before restoring its previous seek offset."""
        if self.reader_audio is None or self.reader_pending_resume is None:
            return
        from PySide6.QtMultimedia import QMediaPlayer
        if status in (QMediaPlayer.LoadedMedia, QMediaPlayer.BufferedMedia):
            offset = self.reader_pending_resume
            self.reader_pending_resume = None
            self.reader_audio.setPosition(offset)
            self.reader_position_changed(offset)
    def reader_playback_error(self, *_):
        """Report backend playback errors without touching audio files."""
        if self.reader_audio is not None:
            self.reader_summary.setText('Audio playback problem: ' + self.reader_audio.errorString())

    def reader_seek_slider(self):
        """Seek after scrubbing and persist this explicit change immediately."""
        if self.reader_audio is not None and self.reader_wav_path:
            target = self.reader_position.value()
            self.reader_audio.setPosition(target)
            self.reader_last_ms = target
            self.reader_position_changed(target)
            self.reader_save_progress()
    def reader_position_changed(self, ms):
        """Update the clock, save progress periodically, and highlight the active chunk."""
        ms = max(0, int(ms))
        if not self.reader_position.isSliderDown():
            self.reader_position.setValue(ms)
        total = self.reader_position.maximum()
        self.reader_clock.setText(
            f"{ms//60000}:{(ms//1000)%60:02d} / {total//60000}:{(total//1000)%60:02d}")
        if (not self.reader_switching and self.reader_pending_resume is None
                and self.reader_active_identity is not None):
            self.reader_last_ms = ms
            if abs(ms - self.reader_last_persist_ms) >= 5000:
                self.reader_save_progress()
        idx = chunk_at(self.reader_timeline, ms)
        if idx == self.reader_current or idx < 0:
            return
        self.reader_current = idx
        from PySide6.QtWidgets import QTextEdit
        from PySide6.QtGui import QTextCursor, QColor
        highlight = QTextEdit.ExtraSelection()
        highlight.cursor = QTextCursor(self.reader_text.document().findBlockByNumber(idx))
        highlight.cursor.select(QTextCursor.BlockUnderCursor)
        highlight.format.setBackground(QColor(80, 145, 205, 90))
        self.reader_text.setExtraSelections([highlight])
        cursor = QTextCursor(highlight.cursor)
        cursor.clearSelection()
        self.reader_text.setTextCursor(cursor)
        self.reader_text.ensureCursorVisible()
    def reader_seek_chunk(self, block):
        """Click a narration chunk to seek to its approximate beginning."""
        if self.reader_audio is not None and 0 <= block < len(self.reader_timeline):
            target = self.reader_timeline[block]['start_ms']
            self.reader_audio.setPosition(target)
            self.reader_position_changed(target)
            self.reader_save_progress()
    def eventFilter(self, obj, event):
        """Capture only transcript clicks; defer every other event to Qt."""
        from PySide6.QtCore import QEvent
        if (hasattr(self, 'reader_text') and obj is self.reader_text.viewport()
                and event.type() == QEvent.MouseButtonRelease):
            block = self.reader_text.cursorForPosition(event.position().toPoint()).blockNumber()
            self.reader_seek_chunk(block)
            return True
        return super().eventFilter(obj, event)

    def reader_open_editor(self):
        """Open the existing editor, preserving playback position for its close callback."""
        if not self.reader_wav_path or self.reader_book.currentData() is None:
            return
        idx = self.review_book.findData(self.reader_book.currentData())
        if idx < 0:
            QMessageBox.information(self, 'Book not in Review',
                                    'Select the same book in Review audio first.')
            return
        self.reader_save_progress()
        self.reader_pause_for_transition()
        self.review_book.setCurrentIndex(idx)
        self.refresh_review()
        selected_path = str(Path(self.reader_wav_path).resolve())
        for row in range(self.review_table.rowCount()):
            cell = self.review_table.item(row, 0)
            if cell and str(Path(str(cell.data(Qt.UserRole))).resolve()) == selected_path:
                self.review_table.selectRow(row)
                self.open_chunk_editor()
                return
        QMessageBox.information(self, 'Chapter unavailable',
                                'The current chapter does not appear in Review audio.')

    def reader_after_editor(self, folder, chapter):
        """Refresh repaired WAV and applied-take text when the editor closes."""
        identity = getattr(self, 'reader_active_identity', None)
        if (identity is None or int(identity[2]) != int(chapter)
                or getattr(self, 'reader_folder', None) is None
                or Path(folder).resolve() != Path(self.reader_folder).resolve()):
            return
        self.reader_save_progress()
        self.reader_pause_for_transition()
        self.reader_active_identity = None
        self.reader_section_changed(force=True)
    def make_settings_page(self):
        """Build optional MySQL, cache, and application settings controls."""
        l = self.page_base('Settings & MySQL',
            'Your existing SQLite library remains the safe source of truth. Connect MySQL to keep '
            'a queryable, automatically refreshed copy of books, chapters, jobs and progress.', scroll=True)
        grid = QGridLayout()
        grid.setHorizontalSpacing(15)
        self.cache_location = QLabel()
        self.cache_location.setTextFormat(Qt.PlainText)
        rows = [
            ('Narration profile', 'V7 Smooth — selectable WAV narrator per queued part'),
            ('Generation settings', '18 words · max 350 tokens · exaggeration 0.35 · CFG 0.30'),
            ('Local library database', str(DB_FILE)),
            ('Output directory', str(ROOT / 'output' / 'audiobooks')),
            ('Raw chunk cache', self.cache_location),
        ]
        for i, (left, right) in enumerate(rows):
            label = QLabel(left)
            label.setObjectName('muted')
            grid.addWidget(label, i, 0)
            value = right if isinstance(right, QLabel) else QLabel(right)
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            value.setWordWrap(True)
            grid.addWidget(value, i, 1)
        grid.setColumnStretch(1, 1)
        l.addLayout(grid)

        l.addWidget(title_label('Mobile dashboard · private remote control', 14))
        mobile_info = QLabel(
            'Run the dashboard on 127.0.0.1 only, then share it privately to your '
            'phone using Tailscale Serve. Requires Studio to stay open and the laptop '
            'to stay awake. Never use Tailscale Funnel or router port forwarding.')
        mobile_info.setObjectName('muted')
        mobile_info.setWordWrap(True)
        l.addWidget(mobile_info)
        self.mobile_enabled = QCheckBox(f'Enable local mobile dashboard (port {DEFAULT_PORT})')
        self.mobile_enabled.setChecked(
            self.prefs.value('mobile/enabled', False, type=bool))
        self.mobile_enabled.toggled.connect(self.toggle_mobile_dashboard)
        l.addWidget(self.mobile_enabled)
        self.mobile_status = QLabel('Mobile dashboard disabled')
        self.mobile_status.setWordWrap(True)
        self.mobile_status.setObjectName('muted')
        l.addWidget(self.mobile_status)
        mobile_row = QHBoxLayout()
        mobile_row.addWidget(mk_button('Copy access key', self.copy_mobile_access_key))
        mobile_row.addWidget(mk_button('Regenerate access key', self.rotate_mobile_access_key,
            'Revokes access for phones using the old key; reconnect with the new one.'))
        mobile_row.addWidget(mk_button('Copy Tailscale command', self.copy_tailscale_command))
        mobile_row.addStretch()
        l.addLayout(mobile_row)
        mobile_tip = QLabel(
            f'On the laptop run: tailscale serve --bg {DEFAULT_PORT} '
            '(private HTTPS). Check tailscale serve status for the https:// URL. '
            'Your Android phone must also be signed in to Tailscale. '
            'Paste the copied access key when the dashboard asks for it.')
        mobile_tip.setObjectName('muted')
        mobile_tip.setWordWrap(True)
        mobile_tip.setTextInteractionFlags(Qt.TextSelectableByMouse)
        l.addWidget(mobile_tip)

        l.addWidget(title_label('Android notifications · ntfy.sh', 14))
        notify_intro = QLabel(
            'Send queue-finished, generation-failed and cache-SSD alerts over '
            'outgoing HTTPS. Your phone receives them without Tailscale. '
            'ntfy.sh topics are public to anyone who knows the topic: '
            'keep your random topic private. Alerts contain no book names, '
            'EPUB text, filesystem paths or logs.')
        notify_intro.setWordWrap(True)
        notify_intro.setObjectName('muted')
        l.addWidget(notify_intro)
        self.ntfy_enabled = QCheckBox('Enable Android notifications')
        self.ntfy_enabled.setChecked(bool(
            self.notifier and self.notifier.config['enabled']))
        self.ntfy_enabled.setEnabled(self.notifier is not None)
        self.ntfy_enabled.toggled.connect(self.toggle_ntfy)
        l.addWidget(self.ntfy_enabled)
        self.ntfy_checks = {}
        for key, title in (
            ('queue_complete', 'Notify when the automatic queue finishes'),
            ('generation_failed', 'Notify when a part fails'),
            ('storage_unavailable', 'Notify when the narration cache SSD is unavailable'),
            ('chapter_complete', 'Notify when a chapter finishes'),
            ('queue_stalled', 'Notify when the queue stops making progress'),
            ('quality_attention', 'Notify when automatic quality checks find issues'),
        ):
            control = QCheckBox(title)
            control.setChecked(bool(self.notifier and self.notifier.config['events'][key]))
            control.setEnabled(self.notifier is not None)
            control.toggled.connect(
                lambda enabled, which=key: self.change_ntfy_event(which, enabled))
            self.ntfy_checks[key] = control
            l.addWidget(control)
        ntfy_buttons = QHBoxLayout()
        self.ntfy_copy = mk_button('Copy ntfy topic', self.copy_ntfy_topic,
            'Copy the private topic name to subscribe in the ntfy Android app.')
        self.ntfy_test = mk_button('Send test notification', self.send_ntfy_test,
            'Send a single test message using HTTPS (requires notifications enabled).')
        self.ntfy_copy.setEnabled(self.notifier is not None)
        self.ntfy_test.setEnabled(self.notifier is not None)
        ntfy_buttons.addWidget(self.ntfy_copy)
        ntfy_buttons.addWidget(self.ntfy_test)
        ntfy_buttons.addStretch()
        l.addLayout(ntfy_buttons)
        self.ntfy_status = QLabel(
            'Notification config error: ' + self.notification_init_error
            if self.notifier is None else
            ('Notifications enabled; subscribe on ntfy.sh using Copy ntfy topic.'
             if self.notifier.config['enabled'] else
             'Notifications disabled. Enable them, then send a test.'))
        self.ntfy_status.setWordWrap(True)
        self.ntfy_status.setObjectName('muted')
        l.addWidget(self.ntfy_status)

        l.addWidget(title_label('Chatterbox models · offline-first', 14))
        self.model_status = QLabel(
            'Narration uses locally cached Chatterbox models by default; no '
            'Hugging Face connection is required once the model is downloaded.')
        self.model_status.setWordWrap(True)
        self.model_status.setObjectName('muted')
        l.addWidget(self.model_status)
        model_buttons = QHBoxLayout()
        self.model_check_btn = mk_button(
            'Check local models', lambda: self.start_model_action('check'))
        self.model_download_btn = mk_button(
            'Download missing files…', lambda: self.start_model_action('download'))
        self.model_refresh_btn = mk_button(
            'Refresh all model files…', lambda: self.start_model_action('refresh'))
        for control in (self.model_check_btn, self.model_download_btn,
                        self.model_refresh_btn):
            model_buttons.addWidget(control)
        model_buttons.addStretch()
        l.addLayout(model_buttons)
        model_tip = QLabel(
            'Checking uses only your local cache. Download/refresh explicitly '
            'contacts Hugging Face and may transfer approximately 3 GB of '
            'model weights. These actions do not delete your EPUBs, chapter WAVs, '
            'speech caches or existing queued jobs.')
        model_tip.setObjectName('muted')
        model_tip.setWordWrap(True)
        l.addWidget(model_tip)
        self.model_log = QPlainTextEdit()
        self.model_log.setReadOnly(True)
        self.model_log.setMaximumHeight(125)
        self.model_log.document().setMaximumBlockCount(60)
        self.model_log.hide()
        l.addWidget(self.model_log)

        l.addWidget(title_label('MySQL connection', 14))
        self.mysql_status_label = QLabel('MySQL not configured')
        self.mysql_status_label.setWordWrap(True)
        l.addWidget(self.mysql_status_label)
        fields = QGridLayout()
        self.mysql_host = QLineEdit(str(self.mysql_cfg.get('host', '127.0.0.1')))
        self.mysql_port = QSpinBox()
        self.mysql_port.setRange(1, 65535)
        self.mysql_port.setValue(int(self.mysql_cfg.get('port', 3306)))
        self.mysql_database = QLineEdit(str(self.mysql_cfg.get('database', 'audiobookai')))
        self.mysql_user = QLineEdit(str(self.mysql_cfg.get('user', 'audiobookai')))
        self.mysql_password_edit = QLineEdit()
        self.mysql_password_edit.setEchoMode(QLineEdit.Password)
        self.mysql_password_edit.setPlaceholderText('Password (not saved in the app settings)')
        self.mysql_remember = QCheckBox('Store password in system keyring (optional)')
        self.mysql_remember.setChecked(bool(self.mysql_cfg.get('use_keyring', False)))
        for r, (caption, widget) in enumerate((
                ('Host', self.mysql_host), ('Port', self.mysql_port),
                ('Database', self.mysql_database), ('User', self.mysql_user),
                ('Password', self.mysql_password_edit))):
            fields.addWidget(QLabel(caption), r, 0)
            fields.addWidget(widget, r, 1)
        fields.addWidget(self.mysql_remember, 5, 1)
        fields.setColumnStretch(1, 1)
        l.addLayout(fields)
        buttons = QHBoxLayout()
        buttons.addWidget(mk_button('Connect & sync', self.connect_mysql_from_settings))
        buttons.addWidget(mk_button('Sync now', lambda: self.maybe_sync_mysql(force=True)))
        buttons.addWidget(mk_button('Disconnect', self.disconnect_mysql))
        buttons.addStretch()
        l.addLayout(buttons)
        tip = QLabel('MySQL data is read-only from Workbench: the app copies local records into '
                     'a dedicated audiobookai schema. No audio or passwords are stored in MySQL. '
                     'When offline, conversion continues and the next sync catches up. '
                     'Alternatively, set AUDIOBOOKAI_MYSQL_PASSWORD in your environment.')
        tip.setObjectName('muted')
        tip.setWordWrap(True)
        l.addWidget(tip)

        storage = QHBoxLayout()
        self.space_info = QLabel('Cache size: not yet calculated')
        self.space_info.setWordWrap(True)
        self.space_info.setTextFormat(Qt.PlainText)
        self.space_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.refresh_cache_location()
        storage.addWidget(self.space_info, 1)
        storage.addWidget(mk_button('Calculate cache', self.calculate_cache_size))
        storage.addWidget(mk_button('Open cache folder', self.open_cache_folder))
        l.addLayout(storage)
        l.addWidget(title_label('Metadata backups · local recovery', 14))
        backup_intro = QLabel(
            'Back up SQLite queue/history, pronunciation rules, and other small '
            'metadata without copying generated audio. Automatic backups run '
            'before generation when the latest one is older than 30 minutes.')
        backup_intro.setWordWrap(True)
        backup_intro.setObjectName('muted')
        l.addWidget(backup_intro)
        self.backup_status = QLabel('No backup checked yet.')
        self.backup_status.setWordWrap(True)
        self.backup_status.setObjectName('muted')
        l.addWidget(self.backup_status)
        backup_actions = QHBoxLayout()
        backup_actions.addWidget(mk_button('Backup metadata now', self.backup_metadata_now))
        backup_actions.addWidget(mk_button('Verify latest backup', self.verify_latest_metadata_backup))
        backup_actions.addWidget(mk_button('Open backups folder', self.open_metadata_backup_folder))
        backup_actions.addStretch()
        l.addLayout(backup_actions)

        l.addWidget(title_label('Intelligent raw cache manager · safe preview first', 14))
        cache_tip = QLabel(
            'The cache catalog records narrator, voice settings, dialogue/prose and '
            'last usage for newly generated or reused chunks. Saved chapter indexes '
            'are checked for protected references. Old recordings without verifiable '
            'metadata stay UNIDENTIFIED and cannot be selected for cleanup.')
        cache_tip.setWordWrap(True)
        cache_tip.setObjectName('muted')
        l.addWidget(cache_tip)
        cache_filters = QHBoxLayout()
        cache_filters.addWidget(QLabel('Scope:'))
        self.cleanup_scope = QComboBox()
        self.cleanup_scope.addItem('Older standard dialogue before V2.10.0 (conservative)', 'legacy')
        self.cleanup_scope.addItem('All verified unreferenced dialogue (may be reused)', 'dialogue')
        self.cleanup_scope.addItem('Verified unreferenced WAVs, including prose (advanced)', 'all')
        self.cleanup_scope.currentIndexChanged.connect(self.invalidate_cache_preview)
        cache_filters.addWidget(self.cleanup_scope, 2)
        cache_filters.addWidget(QLabel('Minimum age:'))
        self.cleanup_age = QComboBox()
        for label, days in (('30 days', 30), ('90 days', 90), ('180 days', 180),
                            ('365 days', 365)):
            self.cleanup_age.addItem(label, days)
        self.cleanup_age.setCurrentIndex(1)
        self.cleanup_age.currentIndexChanged.connect(self.invalidate_cache_preview)
        cache_filters.addWidget(self.cleanup_age, 1)
        l.addLayout(cache_filters)
        actions = QHBoxLayout()
        self.cache_scan_button = mk_button('Audit and preview', self.preview_cache_cleanup)
        self.cache_delete_button = mk_button(
            'Delete verified candidates…', self.clean_cache,
            'No files are deleted until a recent preview is confirmed.')
        self.cache_delete_button.setEnabled(False)
        self.cache_stop_button = mk_button('Stop audit', self.stop_cache_audit)
        self.cache_stop_button.setEnabled(False)
        actions.addWidget(self.cache_scan_button)
        actions.addWidget(self.cache_delete_button)
        actions.addWidget(self.cache_stop_button)
        actions.addStretch()
        l.addLayout(actions)
        self.cleanup_info = QLabel(
            'No scan yet. All existing narration/cache files are retained. '
            'Select a scope and run Audit and preview while generation is idle.')
        self.cleanup_info.setWordWrap(True)
        l.addWidget(self.cleanup_info)
        self.cache_profiles = QTableWidget(0, 3)
        self.cache_profiles.setHorizontalHeaderLabels(
            ['Verified narrator / profile', 'Files', 'Size'])
        self.cache_profiles.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.cache_profiles.setMaximumHeight(190)
        self.cache_profiles.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.cache_profiles.setColumnWidth(1, 95)
        self.cache_profiles.setColumnWidth(2, 125)
        l.addWidget(self.cache_profiles)
        cache_warning = QLabel(
            'Review candidates carefully: even a verified unreferenced WAV can be '
            'reused by future standard-mode jobs or chapter rebuilding. The default '
            'scope is restricted to old standard-dialogue chunks. '
            'No unidentified WAVs, indexed chapter recordings, M4Bs, chapter WAVs, '
            'voice samples or edited takes are eligible. Cleanup requires explicit '
            'confirmation and verifies every file again before deletion.')
        cache_warning.setWordWrap(True)
        cache_warning.setObjectName('muted')
        l.addWidget(cache_warning)

    def start_model_action(self, action):
        """Run explicit model maintenance in a process separate from generation."""
        if self.model_proc is not None:
            self.statusBar().showMessage('A model check or download is already running.')
            return
        if self.proc is not None or headless_runner_active():
            QMessageBox.information(
                self, 'Generation in progress',
                'Safely finish or stop the current converter before changing '
                'Chatterbox model files. Your queued jobs will be preserved.')
            return
        editor = getattr(self, 'editor_dialog', None)
        if editor is not None and editor.isVisible() and editor.proc is not None:
            QMessageBox.information(self, 'Audio editor busy',
                                    'Finish generating the edited take first.')
            return
        if action == 'refresh':
            choice = QMessageBox.question(
                self, 'Refresh Chatterbox model files',
                'Redownload the latest Chatterbox model weights from Hugging Face? '
                'This requires internet and may transfer about 3 GB. Existing '
                'speech chunks and audiobooks will not be deleted.',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if choice != QMessageBox.Yes:
                return
        self.model_action = action
        self.model_log.clear()
        self.model_log.show()
        self.model_status.setText({
            'check': 'Checking locally cached Chatterbox model files (no network)…',
            'download': 'Downloading missing model files from Hugging Face…',
            'refresh': 'Refreshing Chatterbox model files from Hugging Face…',
        }[action])
        for button in (self.model_check_btn, self.model_download_btn,
                       self.model_refresh_btn):
            button.setEnabled(False)
        process = QProcess(self)
        self.model_proc = process
        process.setProgram(sys.executable)
        process.setArguments(['-u', str(SCRIPTS / 'audiobookai_models.py'), action])
        process.setWorkingDirectory(str(ROOT))
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.readyReadStandardOutput.connect(self.read_model_output)
        process.finished.connect(self.model_action_finished)
        process.errorOccurred.connect(self.model_action_error)
        process.start()

    def read_model_output(self):
        """Show bounded download feedback without blocking the desktop GUI."""
        if self.model_proc is None:
            return
        data = bytes(self.model_proc.readAllStandardOutput()).decode(
            'utf-8', errors='replace')
        if data.strip():
            self.model_log.appendPlainText(data.rstrip())

    def finish_model_process(self):
        """Release a completed worker and reactivate all maintenance buttons."""
        process = self.model_proc
        self.model_proc = None
        self.model_action = None
        for button in (self.model_check_btn, self.model_download_btn,
                       self.model_refresh_btn):
            button.setEnabled(True)
        if process is not None:
            process.deleteLater()

    def model_action_finished(self, exit_code, exit_status):
        """Report offline cache readiness or a genuine download failure."""
        if self.model_proc is None:
            return
        self.read_model_output()
        good = exit_code == 0 and exit_status == QProcess.NormalExit
        if good:
            self.model_status.setText(
                'Chatterbox model files verified locally. Generation can run offline.')
            self.statusBar().showMessage('Chatterbox model cache ready for offline narration.')
        else:
            self.model_status.setText(
                'Model check/download was unsuccessful. See details below. '
                'Existing audiobook data is unchanged.')
            self.statusBar().showMessage('Chatterbox model maintenance failed.')
        self.finish_model_process()

    def model_action_error(self, error):
        """Recover a model worker that failed to launch."""
        if self.model_proc is None or error != QProcess.FailedToStart:
            return
        self.model_log.appendPlainText(
            'Model helper failed to start: ' + self.model_proc.errorString())
        self.model_status.setText('Unable to start model helper. Check your installation.')
        self.finish_model_process()

    def mark_mysql_dirty(self):
        """Flag the optional SQL mirror for a later refresh after a SQLite write."""
        self.mysql_sync_pending = True
        if self.mysql_mirror is not None:
            self.mysql_mirror.dirty = True
        if hasattr(self, 'mirror_timer') and self.mysql_cfg.get('enabled'):
            self.mirror_timer.start(1800)

    def mysql_form_config(self):
        """Read nonsecret database connection fields from the Settings form."""
        return {'enabled': True, 'host': self.mysql_host.text().strip(),
                'port': self.mysql_port.value(),
                'database': self.mysql_database.text().strip(),
                'user': self.mysql_user.text().strip(),
                'use_keyring': self.mysql_remember.isChecked()}

    def update_mysql_status(self, explanation=None):
        """Render the current MySQL state without changing canonical SQLite data."""
        if self.mysql_mirror and self.mysql_mirror.last_error:
            text = 'MySQL sync failed — your local SQLite queue is safe'
            brief = 'MySQL: sync pending'
        elif self.mysql_mirror and self.mysql_mirror.connected():
            last = self.mysql_mirror.last_sync or 'not yet'
            text = f'MySQL connected — last synced {last}'
            brief = 'MySQL: connected'
        elif self.mysql_cfg.get('enabled'):
            text = 'MySQL offline — local SQLite queue is still available'
            brief = 'MySQL: offline (safe)'
            if self.mysql_password is None:
                text += '. Open Settings and enter the password.'
        else:
            text = 'MySQL disabled — local SQLite queue is active'
            brief = 'MySQL: disabled'
        if explanation:
            text += f' — {explanation}'
        self.mysql_sidebar_status.setText(brief)
        if hasattr(self, 'mysql_status_label'):
            self.mysql_status_label.setText(text)

    def connect_saved_mysql(self):
        """Attempt reconnect on launch when settings and credentials are available."""
        if self.mysql_cfg.get('enabled') and self.mysql_password is not None:
            self.maybe_sync_mysql(force=False)
        else:
            self.update_mysql_status()

    def connect_mysql_from_settings(self):
        """Validate the entered credentials and synchronize the local catalogue."""
        cfg = self.mysql_form_config()
        if not all((cfg['host'], cfg['user'], cfg['database'])):
            QMessageBox.warning(self, 'Missing connection details', 'Host, database, and user are required.')
            return
        password = self.mysql_password_edit.text()
        if not password:
            password = lookup_password(cfg)
        if password is None:
            QMessageBox.warning(self, 'Password required',
                                'Enter a MySQL password or supply AUDIOBOOKAI_MYSQL_PASSWORD.')
            return
        if self.mysql_mirror:
            self.mysql_mirror.disconnect()
        self.mysql_mirror = MySQLMirror(cfg, password)
        try:
            counts = self.mysql_mirror.sync(self.store)
        except Exception as exc:
            self.update_mysql_status(str(exc))
            QMessageBox.warning(self, 'MySQL connection failed',
                f'{exc}\n\nThe local library and conversion queue have not been affected.')
            return
        self.mysql_cfg = cfg
        self.mysql_password = password
        self.mysql_sync_pending = False
        self.mysql_password_edit.clear()
        if cfg['use_keyring']:
            try:
                save_password(cfg, password)
            except Exception as exc:
                self.mysql_cfg['use_keyring'] = False
                QMessageBox.information(self, 'Keyring unavailable',
                    f'Connected, but the password could not be saved to the OS keyring: {exc}\n'
                    'You can enter it on the next launch or use AUDIOBOOKAI_MYSQL_PASSWORD.')
        write_config({'mysql': self.mysql_cfg})
        self.update_mysql_status()
        self.statusBar().showMessage(f'MySQL synchronized: {counts[0]} books, {counts[1]} jobs.')

    def maybe_sync_mysql(self, force=False):
        """Perform a rate-limited mirror update when local metadata has changed."""
        if not self.mysql_cfg.get('enabled') or self.mysql_password is None:
            self.update_mysql_status()
            return
        if not force and time.monotonic() < self.mysql_retry_after:
            return
        if not force and not self.mysql_sync_pending and self.mysql_mirror and self.mysql_mirror.connected():
            return
        try:
            if self.mysql_mirror is None:
                self.mysql_mirror = MySQLMirror(self.mysql_cfg, self.mysql_password)
            counts = self.mysql_mirror.sync(self.store)
            self.mysql_retry_after = 0
            self.mysql_sync_pending = False
            self.update_mysql_status()
            if force:
                self.statusBar().showMessage(f'MySQL in sync: {counts[0]} books, {counts[1]} jobs.')
        except Exception as exc:
            self.mysql_retry_after = time.monotonic() + 60
            self.mysql_sync_pending = True
            if self.mysql_mirror:
                self.mysql_mirror.last_error = str(exc)
            self.update_mysql_status(str(exc)[:140])
            if force:
                QMessageBox.warning(self, 'MySQL unavailable',
                    f'{exc}\n\nAudiobook generation continues normally with local SQLite.')

    def disconnect_mysql(self):
        """Disable optional synchronization and release the mirror connection."""
        if self.mysql_mirror:
            self.mysql_mirror.disconnect()
        self.mysql_mirror = None
        self.mysql_cfg['enabled'] = False
        self.mysql_password = None
        self.mysql_password_edit.clear()
        write_config({'mysql': self.mysql_cfg})
        self.update_mysql_status()
        self.statusBar().showMessage('MySQL disconnected. Local SQLite library is unchanged.')

    @staticmethod
    def setup_table(table):
        """Apply consistent table selection, resizing, and edit restrictions."""
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setStretchLastSection(True)

    def error(self, title, message):
        """Display a modal error dialog with a useful title and explanation."""
        QMessageBox.critical(self, title, str(message))
        self.write_log(f'ERROR: {message}')

    def write_log(self, text, *, gui=True, detailed=False):
        """Queue GUI log text, then independently persist the diagnostic line."""
        if gui or detailed:
            self.generation_logs.append(text, detailed=detailed)
            # Outside a running conversion, keep user actions immediately visible.
            if self.proc is None:
                self.flush_generation_logs()
        if self.active_job_log is not None:
            try:
                append_diagnostic(self.active_job_log, text)
            except OSError:
                # Diagnostics are best effort, never an interruption to narration.
                self.active_job_log = None

    def flush_generation_logs(self):
        """Append pending lines in one Qt call, at most once per timer tick."""
        pending = self.generation_logs.drain(self.log_detailed)
        if pending:
            self.logs.appendPlainText(pending)

    def open_insights(self):
        from audiobookai_insights_ui import Insights
        dialog = self.findChild(Insights)
        if dialog is None:
            dialog = Insights(self)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def finish_insights(self, status):
        run = getattr(self, 'insights_run', None)
        if run is None or run.status != 'Running':
            return
        run.status = status
        try:
            run.save(self.diagnostic_dir / 'insights')
        except (OSError, ValueError) as exc:
            self.write_log(f'Could not save narration measurements: {exc}')

    def toggle_log_mode(self):
        """Switch detailed chunk output on/off without losing session history."""
        self.log_detailed = not self.log_detailed
        self.prefs.setValue('detailed_generation_log', self.log_detailed)
        self.log_mode_button.setText('Compact view' if self.log_detailed else 'Detailed view')
        self.logs.setPlainText(self.generation_logs.replay(self.log_detailed))

    def focus_search(self):
        """Focus the search field belonging to the currently visible page."""
        page = self.stack.currentIndex()
        if page == 0:
            self.library_search.setFocus()
        elif page == 1:
            self.chapter_search.setFocus()
        elif page == 2:
            self.queue_search.setFocus()

    def dragEnterEvent(self, event):
        """Allow dragged EPUB files to be accepted by the window."""
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        if any(url.isLocalFile() and url.toLocalFile().lower().endswith('.epub') for url in urls):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        """Import EPUB files dropped onto the application window."""
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls()
                 if url.isLocalFile() and url.toLocalFile().lower().endswith('.epub')]
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        # Prevent an accidental drag of hundreds of files from freezing the GUI.
        if len(paths) > 10:
            QMessageBox.information(self, 'Import limit',
                'Importing the first 10 EPUBs. You can drag more into the library afterward.')
        for path in paths[:10]:
            self.import_book(path)

    def filter_library(self, *_):
        """Hide library rows not matching the title or author search."""
        query = self.library_search.text().strip().casefold()
        shown = 0
        for row in range(self.library_table.rowCount()):
            title = self.library_table.item(row, 0).text().casefold()
            author = self.library_table.item(row, 1).text().casefold()
            visible = query in (title + ' ' + author)
            self.library_table.setRowHidden(row, not visible)
            shown += visible
        total = self.library_table.rowCount()
        self.library_foot.setText(f'{shown} of {total} books shown · drag EPUBs into this window to import')

    def filter_chapters(self, *_):
        """Filter visible chapter rows without changing their selected state."""
        query = self.chapter_search.text().strip().casefold()
        for row in range(self.section_table.rowCount()):
            index = self.section_table.item(row, 0).text()
            title = self.section_table.item(row, 1).text().casefold()
            visible = not query or query in title or query == index
            self.section_table.setRowHidden(row, not visible)

    def select_visible(self):
        """Check or uncheck chapters currently visible after filtering."""
        visible = {sec.index for row, sec in enumerate(self.sections)
                   if not self.section_table.isRowHidden(row)}
        self.set_checks(lambda index: index in visible)

    def select_range(self):
        """Parse and apply explicit section numbers from the range input."""
        try:
            selection = set(parse_section_ranges(self.range_input.text(),
                                                [section.index for section in self.sections]))
        except ValueError as exc:
            QMessageBox.warning(self, 'Invalid chapter range', str(exc))
            return
        self.set_checks(lambda index: index in selection)
        self.statusBar().showMessage(f'Selected {len(selection)} EPUB sections from your range.')

    def queue_from_shortcut(self):
        """Queue the current selection via the keyboard shortcut."""
        if self.stack.currentIndex() == 1:
            self.queue_selection()

    def filter_queue(self, *_):
        """Show only jobs matching the queue search and status filters."""
        wanted = self.queue_filter.currentText()
        term = self.queue_search.text().strip().casefold()
        shown = 0
        for row in range(self.job_table.rowCount()):
            fields = [self.job_table.item(row, col).text() for col in range(5)]
            matches_group = wanted == 'All jobs' or job_category(fields[4].lower()) == wanted
            matches_text = not term or term in ' '.join(fields).casefold()
            visible = matches_group and matches_text
            self.job_table.setRowHidden(row, not visible)
            shown += visible
        self.queue_count.setText(f'{shown} / {self.job_table.rowCount()} jobs')
        # Moving against a filtered/hidden set of rows is ambiguous: require
        # the complete execution order to be visible for drag and buttons.
        unfiltered = wanted == 'All jobs' and not term
        self.job_table.setDragEnabled(unfiltered)
        for control in (self.queue_up, self.queue_down, self.queue_top, self.queue_end):
            control.setEnabled(unfiltered)

    def copy_log(self):
        """Copy visible generation messages to the clipboard for debugging."""
        self.flush_generation_logs()
        text = self.logs.toPlainText()
        if text:
            QApplication.clipboard().setText(text)
            self.statusBar().showMessage('Conversion messages copied to clipboard.')

    def clear_log(self):
        """Clear the displayed log without deleting on-disk audio or job history."""
        self.generation_logs.clear()
        self.logs.clear()
        self.statusBar().showMessage('Log display cleared. Conversion progress and saved jobs are unchanged.')

    def import_dialog(self):
        """Open the file chooser for an EPUB to add to the local library."""
        start = ROOT / 'books'
        if not start.exists():
            start = Path.home()
        path, _ = QFileDialog.getOpenFileName(self, 'Import EPUB', str(start), 'EPUB books (*.epub)')
        if path:
            self.import_book(Path(path))

    def import_book(self, path):
        """Inspect an EPUB and store its section metadata in SQLite."""
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            conv = self.converter or load_converter()
            self.converter = conv
            title, author, sections = conv.load_epub(path)
            book_id = self.store.import_book(path, title, author, sections)
            self.book_cache[book_id] = (title, author, sections)
            self.refresh_books(select_id=book_id)
            self.select_book(book_id)
            self.change_page(1)
            self.statusBar().showMessage(f'Imported {title} — {len(sections)} sections')
        except Exception as exc:
            self.error('EPUB import failed', exc)
        finally:
            QApplication.restoreOverrideCursor()

    def refresh_books(self, select_id=None):
        """Reload library widgets and keep the current book selection when possible."""
        books = self.store.books()
        self.library_table.setRowCount(len(books))
        for r, b in enumerate(books):
            for c, text in enumerate((b['title'], b['author'], b['sections'], f"{b['words']:,}", b['added'])):
                self.library_table.setItem(r, c, item(text, b['id'] if c == 0 else None))
        self.filter_library()
        current = select_id or self.current_book_id
        self.gen_book.blockSignals(True)
        self.review_book.blockSignals(True)
        self.gen_book.clear()
        self.review_book.clear()
        for b in books:
            display = f"{b['title']}  —  {b['author']}"
            self.gen_book.addItem(display, b['id'])
            self.review_book.addItem(display, b['id'])
        if current:
            for combo in (self.gen_book, self.review_book):
                idx = combo.findData(current)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
        self.gen_book.blockSignals(False)
        self.review_book.blockSignals(False)
        self.quality_refresh_books()
        self.integrity_refresh_books()
        if books:
            self.book_combo_changed()
        else:
            self.section_table.setRowCount(0)
            self.gen_details.setText('Import an EPUB to begin.')

    def current_library_book(self):
        """Return the book record selected in the library table."""
        r = self.library_table.currentRow()
        first = self.library_table.item(r, 0) if r >= 0 else None
        return first.data(Qt.UserRole) if first else None

    def generate_selected_book(self, *_):
        """Open the Generate page for the selected library book."""
        book_id = self.current_library_book()
        if book_id is None:
            return
        self.select_book(book_id)
        self.change_page(1)

    def remove_selected_book(self):
        """Delete a book catalogue entry after enforcing job-history safeguards."""
        book_id = self.current_library_book()
        if book_id is None:
            return
        try:
            self.store.delete_book(book_id)
            self.book_cache.pop(book_id, None)
            if self.current_book_id == book_id:
                self.current_book_id = None
            self.refresh_books()
        except ValueError as exc:
            QMessageBox.warning(self, 'Cannot remove book', str(exc))

    def select_book(self, book_id):
        """Load an EPUB section list and update the book-specific Generate controls."""
        idx = self.gen_book.findData(book_id)
        if idx >= 0:
            self.gen_book.setCurrentIndex(idx)
        self.book_combo_changed()

    def clear_generation_selection(self):
        """Prevent stale EPUB chapters from being queued after a load failure."""
        self.current_book_id = None
        self.sections = []
        self.section_table.setRowCount(0)
        self.gen_details.setText('Source EPUB unavailable — choose another book or restore the file.')
        self.gen_selected.setText('0 selected')
        self.refresh_saved_parts()

    def book_combo_changed(self, *_):
        """React to selecting a different book in the Generate dropdown."""
        book_id = self.gen_book.currentData()
        if book_id is None:
            return
        book = self.store.book(book_id)
        # Recheck the source even if its sections were cached earlier this session.
        # Never show/queue the previous book's chapters under a missing EPUB.
        if book is None or not Path(book['path']).is_file():
            missing = book['path'] if book is not None else f'book #{book_id}'
            self.clear_generation_selection()
            self.error('Unable to open book', f'EPUB moved or missing: {missing}')
            return
        if book_id not in self.book_cache:
            try:
                self.converter = self.converter or load_converter()
                self.book_cache[book_id] = self.converter.load_epub(Path(book['path']))
            except Exception as exc:
                self.clear_generation_selection()
                self.error('Unable to open book', exc)
                return
        self.current_book_id = book_id
        self.prefs.setValue('last_book_id', book_id)
        title, author, self.sections = self.book_cache[book_id]
        self.store.populate_missing_sections(book_id, self.sections)
        if book_id not in self._history_scanned:
            # Older releases stored section ranges in M4B names, but deleting
            # a job erased that map. Import ONLY playable files whose chapter
            # count verifies their original range; never trust partial exports.
            book = self.store.book(book_id)
            base = self.converter.book_folder(Path(book['path']))
            imported = self.store.recover_legacy_exports(book_id, base)
            for voice_dir in sorted((base / 'voices').glob('voice_*')):
                try:
                    manifest = json.loads((voice_dir / 'manifest.json').read_text(encoding='utf-8'))
                    voice = manifest.get('voice_path')
                except (OSError, ValueError):
                    continue
                if voice:
                    imported += self.store.recover_legacy_exports(book_id, voice_dir, voice)
            self._history_scanned.add(book_id)
            if imported:
                self.statusBar().showMessage(
                    f'Recovered {imported} verified legacy part(s) into permanent history.')
        words = sum(len(s.text.split()) for s in self.sections)
        self.gen_details.setText(f'{title} · {author} · {len(self.sections)} sections · {words:,} words')
        self.refresh_saved_parts()
        self.section_table.blockSignals(True)
        self.section_table.setRowCount(len(self.sections))
        for r, sec in enumerate(self.sections):
            checked = bool(STORY_RE.match(sec.title))
            self.section_table.setItem(r, 0, item(str(sec.index), sec.index, checked))
            self.section_table.setItem(r, 1, item(sec.title))
            self.section_table.setItem(r, 2, item(f'{len(sec.text.split()):,}'))
        self.section_table.blockSignals(False)
        if not self.selected_indices():
            self.set_checks(lambda _n: True)
        self.update_selected_count()
        self.filter_chapters()
        self.restore_voice_for_book(book_id)

    def refresh_saved_parts(self):
        """Show durable verified exports even if their queue rows were deleted."""
        if self.current_book_id is None:
            self.gen_saved_parts.setText('Completed parts: none yet')
            return
        parts = self.store.completed_parts(self.current_book_id)
        if not parts:
            self.gen_saved_parts.setText('Completed parts: none yet')
            return
        available = sum(Path(part['output_path']).is_file() for part in parts)
        section_set = {int(index) for part in parts for index in json.loads(part['indices'])}
        numbers = ', '.join(str(part['part_number']) for part in parts[:18])
        if len(parts) > 18:
            numbers += ', …'
        missing = f' · {len(parts) - available} missing file(s)' if available != len(parts) else ''
        self.gen_saved_parts.setText(
            f'Completed parts: {len(parts)} (Parts {numbers}) · '
            f'{len(section_set)} recorded sections{missing}. '
            'History survives deleting queue rows.')

    def set_checks(self, predicate):
        """Apply a predicate to the chapter checkboxes in spine order."""
        self.section_table.blockSignals(True)
        for r, sec in enumerate(self.sections):
            self.section_table.item(r, 0).setCheckState(Qt.Checked if predicate(sec.index) else Qt.Unchecked)
        self.section_table.blockSignals(False)
        self.update_selected_count()

    def select_story(self):
        """Select sections that appear to contain numbered story chapters."""
        self.set_checks(lambda idx: bool(STORY_RE.match(self.sections[idx-1].title)))

    def select_next_unqueued(self):
        """Find the next contiguous batch not claimed by existing jobs."""
        if self.current_book_id is None:
            return
        try:
            voice = freeze_voice(self.selected_narrator())
            mode = 'expressive' if self.acting_checkbox.isChecked() else 'standard'
            claimed = self.store.claimed_sections(self.current_book_id, voice_path=str(voice or ''), acting_mode=mode)
        except Exception as exc:
            self.error('Cannot check narrator coverage', exc)
            return
        story = [s.index for s in self.sections if STORY_RE.match(s.title)]
        available = [i for i in (story or [s.index for s in self.sections]) if i not in claimed]
        next_ids = set(available[:self.batch_size.value()])
        self.set_checks(lambda idx: idx in next_ids)
        if not next_ids:
            QMessageBox.information(self, 'Nothing left', 'All matching sections are already queued or completed.')

    def selected_indices(self):
        """Return checked EPUB section indices in reading order."""
        return [self.section_table.item(r, 0).data(Qt.UserRole)
                for r in range(self.section_table.rowCount())
                if self.section_table.item(r, 0).checkState() == Qt.Checked]

    def update_selected_count(self, *_):
        """Show section count, word count, and rough finished-audio estimate."""
        if not self.sections:
            self.gen_selected.setText('0 selected')
            return
        nums = self.selected_indices()
        words = sum(len(self.sections[n-1].text.split()) for n in nums)
        hours = estimate_audio_duration(words) / 3600
        self.gen_selected.setText(f'{len(nums)} selected sections · {words:,} words · ~{hours:.1f} h finished audio (estimate, not GPU time)')

    def check_epub_revision(self):
        """Show the impact of refreshing a serial before replacing its loaded section list."""
        from audiobookai_planner import revision, ranges
        if self.current_book_id is None:
            return
        book = self.store.book(self.current_book_id)
        try:
            path = Path(book['path'])
            title, author, sections = self.converter.load_epub(path)
            added, changed, removed = revision(self.sections, sections)
            if not sections:
                raise ValueError('No readable sections in the updated EPUB.')
            if not (added or changed or removed) and (title, author) == (book['title'], book['author']):
                QMessageBox.information(self, 'EPUB comparison', 'The loaded edition matches the file on disk.')
                return
            affected = set(changed + removed)
            jobs = [row['id'] for row in self.store.jobs() if row['book_id'] == book['id']
                    and row['status'] != 'complete' and affected.intersection(json.loads(row['indices']))]
            report = [f'{len(self.sections)} → {len(sections)} sections in reading order.']
            for label, numbers in [('New positions', added), ('Changed positions', changed),
                                   ('Removed positions', removed), ('Affected job IDs', sorted(jobs))]:
                if numbers:
                    report.append(f'{label}: {ranges(numbers)}')
            report.append('Refresh the library and select new or changed positions? '
                          'Existing jobs and audio will be retained. Review affected jobs before starting them.')
            if QMessageBox.question(self, 'Review EPUB changes', chr(10).join(report),
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            self.store.import_book(path, title, author, sections)
            self.book_cache[book['id']] = (title, author, sections)
            self.refresh_books(select_id=book['id'])
            self.chapter_search.clear()
            self.set_checks(set(added + changed).__contains__)
        except Exception as exc:
            self.error('Cannot refresh EPUB', exc)

    def open_book_planner(self):
        from audiobookai_planner_ui import Planner
        if self.current_book_id is None or not self.sections:
            QMessageBox.information(self, 'Book Planner', 'Choose an EPUB first.')
            return
        try:
            voice = freeze_voice(self.selected_narrator())
            mode = 'expressive' if self.acting_checkbox.isChecked() else 'standard'
            planner = Planner(self, voice, mode, STORY_RE)
        except Exception as exc:
            self.error('Cannot open Book Planner', exc)
            return
        try:
            if planner.exec() == QDialog.Accepted:
                self.after_queue(len(planner.parts), len(planner.checked(0)), planner.start.isChecked())
        finally:
            planner.deleteLater()

    def after_queue(self, count, sections, start):
        self.refresh_jobs()
        self.change_page(2)
        self.write_log(f'Queued {count} part(s) covering {sections} sections.')
        if start and self.proc is None:
            self.start_queue()

    def queue_selection(self):
        """Quick queue uses the same atomic submission as Book Planner."""
        from audiobookai_planner import fingerprint, reserve, submit
        if self.current_book_id is None:
            return
        selected = self.selected_indices()
        if not selected:
            QMessageBox.information(self, 'Nothing selected', 'Check at least one chapter or EPUB section.')
            return
        try:
            voice = freeze_voice(self.selected_narrator())
            mode = 'expressive' if self.acting_checkbox.isChecked() else 'standard'
            book = self.store.book(self.current_book_id)
            claimed = set(selected) & self.store.claimed_sections(
                self.current_book_id, voice_path=str(voice or ''), acting_mode=mode)
            if claimed and QMessageBox.question(self, 'Sections already queued',
                    f'{len(claimed)} selected section(s) already have jobs or history in this edition. '
                    'Add another conversion?', QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No) != QMessageBox.Yes:
                return
            self.converter = self.converter or load_converter()
            folder = self.converter.book_folder(Path(book['path']), voice, mode)
            size = self.batch_size.value() if self.split_parts.isChecked() else len(selected)
            groups = [selected[i:i+size] for i in range(0, len(selected), size)]
            parts = reserve(self.store, book, voice, mode, folder, groups)
            hashes = {i: fingerprint(self.sections[i-1]) for i in selected}
            submit(self.store, book, voice, mode, folder, parts, hashes, expected_claims=claimed)
        except Exception as exc:
            self.error('Cannot queue selection', exc)
            return
        self.after_queue(len(parts), len(selected), self.autorun.isChecked())

    def refresh_jobs(self):
        """Refresh the queue table without repeatedly destroying QTableWidgetItems.

        Qt owns every QTableWidgetItem supplied with setItem(). Updating an
        existing item's text/data minimizes C++ wrapper churn during a long
        conversion, and blocking signals prevents partially filled row access.
        """
        jobs = self.store.jobs()
        word_counts = self.store.queue_section_word_counts()
        table = self.job_table
        selected_job = self.selected_job_id()
        was_sorted = table.isSortingEnabled()
        previous_signals = table.blockSignals(True)
        table.setUpdatesEnabled(False)
        try:
            table.setSortingEnabled(False)
            table.setRowCount(len(jobs))
            selected_row = None
            active_id = getattr(self, 'active_job_id', None)
            for r, job in enumerate(jobs):
                nums = json.loads(job['indices'])
                section_words = {n: word_counts.get((job['book_id'], n)) for n in nums}
                counts_available = all(count is not None for count in section_words.values())
                word_total = f'{sum(section_words.values()):,}' if counts_available else '—'
                done, total = job['completed_chunks'], job['total_chunks']
                if job['id'] == active_id and self.plan:
                    done, total = sum(self.done_chunks.values()), self.total_chunks
                values = (job['name'], job['book_title'], str(len(nums)),
                          voice_name(job['voice_path']), job['status'].title(),
                          queue_progress_text(done, total, complete=job['status'] == 'complete'),
                          word_total, job['added'])
                for c, value in enumerate(values):
                    cell = table.item(r, c)
                    if cell is None:
                        table.setItem(r, c, item(value, job['id'] if c == 0 else None))
                    else:
                        if cell.text() != str(value):
                            cell.setText(str(value))
                        if c == 0 and cell.data(Qt.UserRole) != job['id']:
                            cell.setData(Qt.UserRole, job['id'])
                lines = [f'Section {n}: {count:,}' if count is not None
                         else f'Section {n}: word count unavailable'
                         for n, count in section_words.items()]
                if not counts_available:
                    lines.append('Open the EPUB in Generate to refresh its section metadata.')
                word_cell = table.item(r, 6)
                tooltip = '\n'.join(lines)
                if word_cell.toolTip() != tooltip:
                    word_cell.setToolTip(tooltip)
                if job['id'] == selected_job:
                    selected_row = r
            if selected_row is not None:
                table.selectRow(selected_row)
            else:
                table.clearSelection()
                table.setCurrentCell(-1, -1)
        finally:
            table.setSortingEnabled(was_sorted)
            table.setUpdatesEnabled(True)
            table.blockSignals(previous_signals)
        self.filter_queue()

    def reorder_queue_job(self, job_id, destination):
        """Reorder pending work without stopping or replacing the active job."""
        if self.queue_filter.currentText() != 'All jobs' or self.queue_search.text().strip():
            self.statusBar().showMessage('Clear queue filters before changing execution order.')
            return
        try:
            changed = self.store.move_job(job_id, destination)
        except ValueError as exc:
            self.statusBar().showMessage(str(exc))
            return
        if changed:
            self.refresh_jobs()
            self.statusBar().showMessage(
                'Queue order saved. The next part will follow this order after the active job finishes.')

    def move_selected_job(self, direction):
        """Keyboard/button alternative to dragging a queued row."""
        job_id = self.selected_job_id()
        if job_id is None:
            self.statusBar().showMessage('Select a queued part to move.')
            return
        ordered = [row['id'] for row in self.store.jobs()]
        if job_id in ordered:
            self.reorder_queue_job(job_id, ordered.index(job_id) + direction)

    def move_selected_to_top(self):
        """Put the selected queued part first in the saved execution order."""
        job_id = self.selected_job_id()
        if job_id is None:
            self.statusBar().showMessage('Select a queued part to move.')
            return
        self.reorder_queue_job(job_id, 0)

    def move_selected_to_end(self):
        """Send a pending chapter behind a currently queued full book."""
        job_id = self.selected_job_id()
        if job_id is not None:
            self.reorder_queue_job(job_id, len(self.store.jobs()) - 1)
        else:
            self.statusBar().showMessage('Select a queued part to move.')

    def selected_job_id(self):
        """Look up the stable database identifier stored in the selected queue row."""
        r = self.job_table.currentRow()
        first = self.job_table.item(r, 0) if r >= 0 else None
        return first.data(Qt.UserRole) if first else None

    def recover_interrupted(self):
        """Requeue interrupted parts after non-destructive dependency checks."""
        if self.proc is not None:
            QMessageBox.information(self, 'Queue busy',
                                    'Stop the active conversion before recovering interrupted jobs.')
            return
        items = [j for j in self.store.jobs() if j['status'] == 'interrupted']
        if not items:
            QMessageBox.information(self, 'No interrupted parts', 'The queue has nothing to recover.')
            return
        ready, blocked = [], []
        for job in items:
            problem = check_resume_job(job)
            if problem:
                blocked.append(f"#{job['id']}: {problem}")
            else:
                ready.append(job['id'])
        if not ready:
            QMessageBox.warning(self, 'Recovery blocked',
                'No interrupted parts passed preflight:\n' + '\n'.join(blocked[:12]))
            return
        message = (f'Requeue {len(ready)} interrupted part(s)?\n'
                   'Cached narration and existing WAVs will be preserved. '
                   'The queue will NOT start automatically.')
        if blocked:
            message += '\n\nSkipped:\n' + '\n'.join(blocked[:10])
        if QMessageBox.question(self, 'Recover interrupted parts', message,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        count = self.store.requeue_interrupted(ready)
        self.refresh_jobs()
        self.write_log(f'Recovery: {count} interrupted part(s) requeued; {len(blocked)} skipped.')
        self.statusBar().showMessage(f'{count} parts ready. Click Start queue when ready.')

    def open_selected_diagnostic(self):
        """Open the last bounded diagnostic log associated with one queue job."""
        job_id = self.selected_job_id()
        if job_id is None:
            return
        files = list(self.diagnostic_dir.glob(f'job_{int(job_id)}_*.log'))
        if not files:
            QMessageBox.information(self, 'No diagnostic log',
                                    'No V2.8 diagnostic log has been saved for this part.')
            return
        latest = max(files, key=lambda p: p.stat().st_mtime)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(latest.resolve())))

    def maybe_auto_metadata_backup(self):
        """Save an incremental-time checkpoint; never block narration if it fails."""
        try:
            recent = latest_backup(self.backup_dir, automatic_only=True)
            if recent and time.time() - recent.stat().st_mtime < 30 * 60:
                return
            path = create_metadata_backup(
                self.store.db, ROOT / 'output', self.backup_dir,
                read_config(), automatic=True, keep=10)
            self.write_log(f'Automatic metadata backup verified: {path.name}')
            if hasattr(self, 'backup_status'):
                self.backup_status.setText(f'Latest automatic backup: {path.name}')
        except Exception as exc:
            self.write_log(f'Metadata backup failed (narration unaffected): {exc}')
            if hasattr(self, 'backup_status'):
                self.backup_status.setText(f'Backup error: {exc}')

    def backup_metadata_now(self):
        """Manually save a metadata backup excluded from automatic pruning."""
        try:
            path = create_metadata_backup(
                self.store.db, ROOT / 'output', self.backup_dir,
                read_config(), automatic=False)
            self.backup_status.setText(f'Manual backup verified: {path.name}')
            self.statusBar().showMessage(f'Metadata backup saved: {path}')
        except Exception as exc:
            self.error('Metadata backup failed', exc)

    def verify_latest_metadata_backup(self):
        """Verify every SHA256 member checksum; do not extract to live files."""
        path = latest_backup(self.backup_dir)
        if path is None:
            QMessageBox.information(self, 'No backups', 'Create a metadata backup first.')
            return
        try:
            manifest = verify_metadata_backup(path)
            self.backup_status.setText(
                f'Verified {path.name}: {len(manifest["sha256"])} metadata files')
        except Exception as exc:
            self.error('Backup verification failed', exc)

    def open_metadata_backup_folder(self):
        """Open local metadata archives for external-drive copying."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.backup_dir.resolve())))

    def toggle_ntfy(self, enabled):
        if self.notifier is None:
            return
        try:
            self.notifier.update(enabled=enabled)
            self.ntfy_status.setText(
                'Notifications enabled. Subscribe in the ntfy Android app.'
                if enabled else 'Notifications disabled.')
        except (OSError, ValueError):
            self.ntfy_enabled.blockSignals(True)
            self.ntfy_enabled.setChecked(not enabled)
            self.ntfy_enabled.blockSignals(False)
            self.ntfy_status.setText('Could not save notification settings.')

    def change_ntfy_event(self, which, enabled):
        if self.notifier is None:
            return
        try:
            self.notifier.update(event=which, checked=enabled)
        except (OSError, ValueError):
            control = self.ntfy_checks[which]
            control.blockSignals(True)
            control.setChecked(not enabled)
            control.blockSignals(False)
            self.ntfy_status.setText('Could not save notification settings.')

    def copy_ntfy_topic(self):
        if self.notifier is None:
            return
        QApplication.clipboard().setText(self.notifier.config['topic'])
        self.ntfy_status.setText(
            'Topic copied. In Android ntfy, subscribe on ntfy.sh to this topic. '
            'Anyone with this topic can read alerts; keep it private.')

    def send_ntfy_test(self):
        if self.notifier is None:
            return
        if self.notify_ntfy('test'):
            self.ntfy_status.setText('Sending ntfy test in background…')
        else:
            self.ntfy_status.setText(
                'Enable notifications first, then send a test.')

    def notify_ntfy(self, event):
        """Never block or fail audiobook conversion for an optional alert."""
        if self.notifier is None:
            return False
        try:
            queued = self.notifier.notify(event)
            if queued:
                self.ntfy_timer.start()
            return queued
        except Exception:
            # Notifications are best effort. Never leak topic or interrupt TTS.
            return False

    def poll_ntfy(self):
        if self.notifier is None:
            self.ntfy_timer.stop()
            return
        results, pending = self.notifier.drain()
        for result in results:
            if result.sent:
                self.ntfy_status.setText(
                    f'ntfy {result.event.replace("_", " ")} sent to ntfy.sh.')
            else:
                self.ntfy_status.setText(
                    f'ntfy {result.event.replace("_", " ")}: {result.detail}')
        if pending == 0:
            self.ntfy_timer.stop()

    def start_saved_mobile_dashboard(self):
        """Restore explicit opt-in after the GUI has fully initialized."""
        if self.mobile_enabled.isChecked():
            self.toggle_mobile_dashboard(True)

    def toggle_mobile_dashboard(self, enabled):
        """Start or stop a loopback HTTP listener, never a public network bind."""
        if not enabled:
            self.mobile_timer.stop()
            self._remote_review = None
            if self.mobile_http is not None:
                self.mobile_http.stop()
                self.mobile_http = None
            self.prefs.setValue('mobile/enabled', False)
            self.mobile_status.setText('Mobile dashboard disabled.')
            return
        if self.mobile_http is not None:
            return
        try:
            server = MobileHTTPServer(
                self.mobile_bridge, self.mobile_token, DEFAULT_PORT)
            server.start()
            self.mobile_http = server
            self.mobile_timer.start()
            self.prefs.setValue('mobile/enabled', True)
            self.mobile_status.setText(
                f'Mobile dashboard listening on http://127.0.0.1:{DEFAULT_PORT} '
                '(loopback only). Use private Tailscale Serve for HTTPS access.')
        except OSError as exc:
            self.prefs.setValue('mobile/enabled', False)
            self.mobile_enabled.blockSignals(True)
            self.mobile_enabled.setChecked(False)
            self.mobile_enabled.blockSignals(False)
            self.mobile_status.setText(f'Cannot start mobile dashboard: {exc}')

    def copy_mobile_access_key(self):
        QApplication.clipboard().setText(self.mobile_token)
        self.statusBar().showMessage('Access key copied. Paste it on your own phone only.')

    def copy_tailscale_command(self):
        QApplication.clipboard().setText(f'tailscale serve --bg {DEFAULT_PORT}')
        self.statusBar().showMessage(
            'Tailscale Serve command copied (private tailnet HTTPS; do not use Funnel).')

    def rotate_mobile_access_key(self):
        answer = QMessageBox.question(
            self, 'Regenerate mobile access key?',
            'Regenerate the secret access key? Previously authorized phones will '
            'be disconnected and must sign in with the new key.',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        was_running = self.mobile_http is not None
        if was_running:
            self.toggle_mobile_dashboard(False)
        self.mobile_token = secrets.token_urlsafe(32)
        self.prefs.setValue('mobile/access_key', self.mobile_token)
        if was_running:
            self.toggle_mobile_dashboard(True)
        self.statusBar().showMessage('Access key changed. Old mobile sessions are revoked.')

    def mobile_stop_safely(self):
        """Remote stop without blocking Qt on a desktop-only confirmation."""
        self.clear_storage_wait()
        self.run_queue = False
        if self.proc is None:
            Studio.set_queue_activity(self, 'paused', 'Queue paused')
            return {'message': 'Queue paused; no part currently running.'}
        if self.stop_requested:
            return {'message': 'Graceful stop is already in progress.'}
        self.stop_requested = True
        Studio.set_queue_activity(self, 'stopping', 'Stopping safely', self.active_job_id)
        self.store.update_job(self.active_job_id, 'stopping')
        self.refresh_jobs()
        self.write_log('Remote graceful stop requested. Already cached chunks are retained.')
        self.statusBar().showMessage('Stopping active conversion safely…')
        self.proc.terminate()
        # Deliberately do not offer the desktop force-kill dialog; nobody
        # may be present at the laptop. The app stays in stopping if needed.
        return {'message': 'Requested graceful stop. Previously cached chunks are safe.'}

    def mobile_status_snapshot(self):
        """Prepare dashboard data on the Qt thread using live queue metadata."""
        rows = self.store.jobs()
        active = self.store.job(self.active_job_id) if self.active_job_id else None
        total = active['total_chunks'] if active else 0
        done = active['completed_chunks'] if active else 0
        if active:
            # GUI's up-to-date estimates may lead persisted progress slightly.
            total = max(int(self.total_chunks or 0), int(total or 0))
            done = max(sum(self.done_chunks.values()), int(done or 0))
        cache_state = cache_preflight(CACHE_DIR)
        voices = [{'id': 'default', 'name': 'Default British narrator'}]
        voices.extend({'id': str(path.relative_to(VOICE_DIR.resolve())),
                       'name': path.stem} for path in voice_choices())
        activity = self.queue_activity
        return {
            'queue_activity': list(activity.events)[-12:],
            'queue_status': activity.status,
            'export_percent': activity.export_percent if activity.phase == 'exporting' else None,
            'version': '3.2.0', 'run_queue': bool(self.run_queue),
            'waiting_storage': bool(self.storage_waiting),
            'active': ({
                'id': active['id'], 'name': active['name'],
                'book': active['book_title'], 'status': active['status'],
                'section': self.current_section, 'total': total, 'done': done
            } if active else None),
            'eta': self.stat_eta.text(),
            'storage': cache_state.detail,
            'cache_ready': cache_state.ready,
            'cache_path': str(cache_state.cache_path),
            'free_bytes': cache_state.free_bytes,
            'host': os.uname().nodename,
            'log': list(self.diagnostic_lines)[-15:],
            'jobs': [{
                'id': row['id'], 'book': row['book_title'], 'name': row['name'],
                'book_id': row['book_id'], 'status': row['status'],
                'voice': voice_name(row['voice_path']), 'mode': row['acting_mode'],
                'error': (row['error'] or '')[:500],
                'progress': (
                    f"{row['completed_chunks']}/{row['total_chunks']} chunks"
                    if row['total_chunks'] else 'Not started')
            } for row in rows],
            'books': [{'id': book['id'], 'title': book['title'],
                       'author': book['author'], 'sections': book['sections']}
                      for book in self.store.books()],
            'voices': voices,
        }

    def mobile_book_snapshot(self, payload):
        book_id = int(payload.get('book_id', 0))
        book = self.store.book(book_id)
        if book is None:
            raise ValueError('Book not found')
        previous = mobile_previous(self.store, book_id)
        claimed = self.store.claimed_sections(book_id, voice_path=previous['voice_path'] or '',
            acting_mode=previous['acting_mode']) if previous else set()
        return {'previous': ({'voice': voice_name(previous['voice_path']),
                              'mode': previous['acting_mode'], 'id': previous['id'],
                              'saved': bool(previous['voice_path'])} if previous else None),
                'book': {'id': book_id, 'title': book['title']},
                'sections': [
                    {'index': r['section_index'], 'title': r['title'],
                     'words': r['words'], 'claimed': r['section_index'] in claimed}
                    for r in self.store.db.execute(
                        'SELECT section_index,title,words FROM book_sections '
                        'WHERE book_id=? ORDER BY section_index', (book_id,))]}

    def mobile_add_jobs(self, payload):
        """Queue selected sections, preserving immutable voice/dictionary rules."""
        book_id = int(payload.get('book_id', 0))
        book = self.store.book(book_id)
        if book is None or not Path(book['path']).is_file():
            raise ValueError('Book EPUB is missing. Import or restore it first.')
        size = payload.get('batch_size')
        if type(size) is not int or not 1 <= size <= 100:
            raise ValueError('Sections per part must be a whole number from 1 to 100.')
        mode = payload.get('acting_mode', 'expressive')
        if mode not in ('standard', 'expressive'):
            raise ValueError('Invalid narration mode.')
        voice_id = payload.get('voice', 'default')
        if voice_id == 'previous':
            previous = mobile_previous(self.store, book_id)
            if not previous or previous['id'] != payload.get('previous_id'):
                raise ValueError('Previous narrator changed. Reopen the book.')
            voice = Path(previous['voice_path']) if previous['voice_path'] else None
            if voice and (voice.parent != SNAPSHOT_DIR or voice.is_symlink() or not voice.is_file()):
                raise ValueError('Saved narrator unavailable. Select a recording from the library.')
        elif voice_id == 'default':
            voice = None
        else:
            allowed = {str(p.relative_to(VOICE_DIR.resolve())): p
                       for p in voice_choices()}
            if voice_id not in allowed:
                raise ValueError('Narrator is not in your approved narrator library.')
            voice = allowed[voice_id]
        sections = list(self.store.db.execute(
            'SELECT section_index,title FROM book_sections WHERE book_id=? '
            'ORDER BY section_index', (book_id,)))
        if not sections:
            raise ValueError('Book sections are missing; open it in Generate first.')
        available = [row['section_index'] for row in sections]
        fixed_voice = voice if voice_id == 'previous' else freeze_voice(voice)
        voice_identity = str(fixed_voice) if fixed_voice else ''
        already = self.store.claimed_sections(
            book_id, voice_path=voice_identity, acting_mode=mode)
        if payload.get('all_unqueued') is True:
            story = [row['section_index'] for row in sections
                     if STORY_RE.match(row['title'])]
            selected = [i for i in (story or available) if i not in already]
        else:
            expression = str(payload.get('ranges', '')).strip()
            if len(expression) > 500:
                raise ValueError('Section range is too long.')
            selected = parse_section_ranges(expression, available)
        if not selected:
            raise ValueError('No unqueued sections selected.')
        duplicate = set(selected) & already
        if duplicate:
            raise ValueError('Some sections already have jobs or permanent recordings: '
                             + ', '.join(str(i) for i in sorted(duplicate)[:12])
                             + '. Use unqueued chapters or select a different range.')
        parts = [selected[i:i + size] for i in range(0, len(selected), size)]
        if len(parts) > 75:
            raise ValueError('Too many parts in one request. Choose a shorter section range.')
        self.converter = self.converter or load_converter()
        folder = self.converter.book_folder(Path(book['path']), fixed_voice, mode)
        from audiobookai_planner import fingerprint, reserve, submit
        _, _, current = self.converter.load_epub(Path(book['path']))
        hashes = {section.index: fingerprint(section) for section in current}
        baseline = self.store.source_hashes(book_id)
        if len(current) != len(available) or (baseline and baseline != list(hashes.values())):
            raise ValueError('EPUB changed. Import or review the revision before queueing.')
        planned = reserve(self.store, book, fixed_voice, mode, folder, parts)
        created = submit(self.store, book, fixed_voice, mode, folder, planned, hashes,
                         snapshot=snapshot_for_job, expected_claims=set())
        self.refresh_jobs()
        return {'message': f'Added {len(created)} part(s) covering {len(selected)} sections.',
                'job_ids': created}

    def mobile_upload_epub(self, payload):
        """Import bytes from a phone into a unique filename, never overwrite."""
        data = payload.get('content')
        raw_name = urllib.parse.unquote(str(payload.get('filename', '')))
        if (not isinstance(data, bytes) or not 0 < len(data) <= 24 * 1024 * 1024
                or len(raw_name) > 190 or not raw_name.lower().endswith('.epub')
                or '/' in raw_name or chr(92) in raw_name or chr(0) in raw_name):
            raise ValueError('Choose a valid EPUB filename and upload (maximum 24 MiB).')
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 8000 or sum(i.file_size for i in entries) > 180 * 1024 * 1024:
                raise ValueError('EPUB archive expands beyond safe size limits.')
            if 'META-INF/container.xml' not in archive.namelist():
                raise ValueError('This file is not a standard EPUB archive.')
        safe = re.sub(r'[^a-zA-Z0-9_.-]', '_', Path(raw_name).stem)[:70] or 'uploaded_book'
        digest = hashlib.sha256(data).hexdigest()[:12]
        folder = ROOT / 'books'
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f'{safe}_{digest}.epub'
        if dest.is_symlink():
            raise ValueError('Upload destination must not be a symbolic link.')
        newly_created = not dest.exists()
        if not newly_created:
            if dest.read_bytes() != data:
                raise ValueError('Upload filename collision. Rename the EPUB and try again.')
        else:
            temporary = folder / f'.{safe}_{secrets.token_hex(8)}.partial'
            try:
                temporary.write_bytes(data)
                os.replace(temporary, dest)
            finally:
                temporary.unlink(missing_ok=True)
        try:
            conv = self.converter or load_converter()
            self.converter = conv
            title, author, sections = conv.load_epub(dest)
            if not sections:
                raise ValueError('EPUB contains no importable sections.')
            book_id = self.store.import_book(dest, title, author, sections)
            self.book_cache[book_id] = (title, author, sections)
            self.refresh_books(select_id=book_id)
        except Exception:
            # Do not leave a bad EPUB in the library folder when importing
            # fails. Never remove one that was present before this request.
            if newly_created:
                dest.unlink(missing_ok=True)
            raise
        return {'message': f'Imported {title} ({len(sections)} sections).',
                'book_id': book_id}

    def handle_mobile_request(self, action, payload):
        """Execute allowlisted commands only on Qt GUI thread."""
        if action == 'status':
            return self.mobile_status_snapshot()
        if action == 'book':
            return self.mobile_book_snapshot(payload)
        if action in ('files', 'review_upload', 'review_file', 'accept_import'):
            from audiobookai_mobile_import import remote_import
            if action == 'accept_import' and headless_runner_active():
                raise ValueError('Wait for the headless runner to finish.')
            self.converter = self.converter or load_converter()
            return remote_import(self, ROOT, action, payload)
        if action == 'remove':
            job_id = int(payload['job_id'])
            job = self.store.job(job_id)
            if (payload.get('confirmation') is not True or headless_runner_active()
                    or not job or job['status'] not in ('queued','interrupted','failed')):
                raise ValueError('Only confirmed, inactive queue rows can be removed.')
            self.store.remove_job(job_id)
            if self.storage_wait_job_id == job_id:
                self.clear_storage_wait()
            self.refresh_jobs()
            return {'message': 'Part removed. Audio preserved.'}
        if action == 'upload':
            return self.mobile_upload_epub(payload)
        if action == 'add':
            return self.mobile_add_jobs(payload)
        if action == 'start':
            self.start_queue()
            return {'message': 'Start queue requested.'}
        if action == 'pause':
            self.pause_after_part()
            return {'message': 'Automatic continuation disabled. Current part will finish.'}
        if action == 'stop_safely':
            if 'job_id' in payload and payload['job_id'] != self.active_job_id:
                raise ValueError('The active job changed. Check the queue before stopping.')
            return self.mobile_stop_safely()
        if action == 'storage_check':
            self.check_storage_and_resume()
            return {'message': 'SSD storage checked.'}
        if action == 'move':
            job_id = int(payload['job_id'])
            index = payload.get('index')
            if 'target_id' in payload:
                index = next((i for i, row in enumerate(self.store.jobs())
                              if row['id'] == payload['target_id'] and row['status'] == 'queued'), None)
            if type(index) is not int:
                raise ValueError('Invalid destination.')
            changed = self.store.move_job(job_id, index)
            if changed:
                self.refresh_jobs()
            return {'message': 'Queue order saved.' if changed else 'Already in that position.'}
        if action == 'retry':
            job_id = int(payload['job_id'])
            job = self.store.job(job_id)
            if job is None or job['status'] not in ('interrupted', 'failed'):
                raise ValueError('Only interrupted/failed jobs can be retried remotely.')
            self.store.update_job(job_id, 'queued')
            self.refresh_jobs()
            return {'message': 'Part requeued.'}
        if action == 'run_selected':
            job_id = int(payload['job_id'])
            job = self.store.job(job_id)
            if job is None or job['status'] != 'queued' or self.proc is not None:
                raise ValueError('Selected part must be queued and generator idle.')
            self.run_queue = False
            self.start_job(job_id)
            if self.storage_waiting:
                return {'message': 'Waiting for cache storage.'}
            return {'message': 'Single part requested. Check the queue for progress.'}
        if action == 'clear_completed':
            if payload.get('confirmation') is not True:
                raise ValueError('Confirmation is required.')
            if self.proc is not None or headless_runner_active():
                raise ValueError('Cannot clear completed queue entries during an active conversion.')
            count = self.store.prune_recorded_jobs()
            self.refresh_jobs()
            self.refresh_saved_parts()
            self.refresh_review()
            return {'message': f'Removed {count} verified completed queue entries.'}
        if action == 'clear_all':
            if payload.get('confirmation') != 'CLEAR QUEUE':
                raise ValueError('Type CLEAR QUEUE to confirm.')
            if self.proc is not None or headless_runner_active():
                raise ValueError('Stop generation safely before clearing all queue entries.')
            count = self.store.clear_all_jobs()
            self.clear_storage_wait()
            self.run_queue = False
            self.refresh_jobs()
            self.refresh_saved_parts()
            self.refresh_review()
            return {'message': f'Cleared {count} queue entries; audio and receipts preserved.'}
        raise ValueError('Unknown or disallowed mobile action.')

    def toggle_storage_auto_resume(self, enabled):
        """Persist the opt-in and adjust polling only while waiting."""
        self.prefs.setValue('storage/auto_resume', enabled)
        if enabled and self.storage_waiting and self.proc is None:
            self.storage_timer.start()
        else:
            self.storage_timer.stop()

    def clear_storage_wait(self):
        """Cancel any pending SSD-based restart without changing queued work."""
        self.storage_timer.stop()
        self.storage_waiting = False
        self.storage_wait_queue = False
        self.storage_wait_job_id = None

    def defer_for_storage(self, job_id, detail):
        """Keep the job queued and pause safely if its cache drive is offline."""
        first_warning = not self.storage_waiting
        self.storage_waiting = True
        self.storage_wait_queue = bool(self.run_queue)
        self.storage_wait_job_id = None if self.run_queue else job_id
        self.run_queue = False
        self.storage_status_label.setText('Storage unavailable — ' + detail)
        self.storage_status_label.setToolTip(detail)
        self.active_title.setText('Queue paused — cache SSD unavailable')
        self.statusBar().showMessage('Queue paused: cache drive unavailable. Mount it and check storage.')
        if detail != self.storage_last_warning:
            self.write_log('Queue paused before launching Chatterbox: ' + detail)
        self.storage_last_warning = detail
        Studio.set_queue_activity(self, 'waiting', 'Waiting for cache SSD', job_id)
        if first_warning:
            post_optional_alert(self, 'storage_unavailable')
        if self.storage_auto_resume.isChecked():
            self.storage_timer.start()

    def check_storage_and_resume(self):
        """Read-only manual/timed check; resume exactly the deferred operation."""
        report = cache_preflight(CACHE_DIR)
        if not report.ready:
            self.storage_status_label.setText('Storage unavailable — ' + report.detail)
            self.storage_status_label.setToolTip(report.detail)
            if not self.storage_waiting:
                self.statusBar().showMessage('Cache unavailable. Mount the SSD before starting a job.')
            return
        self.storage_status_label.setText(report.detail)
        self.storage_status_label.setToolTip(str(report.cache_path))
        if not self.storage_waiting:
            self.statusBar().showMessage('Cache storage ready. No paused storage-dependent job to resume.')
            return
        # User may have started different work, or explicitly paused the queue.
        # Neither case is permission to start another converter.
        if self.proc is not None:
            return
        queue_mode = self.storage_wait_queue
        selected_job = self.storage_wait_job_id
        self.clear_storage_wait()
        self.storage_last_warning = None
        self.write_log('Cache storage restored; resuming the waiting part.')
        if queue_mode:
            self.start_queue()  # follows latest SQLite execution order
        elif selected_job is not None:
            job = self.store.job(selected_job)
            if job is not None and job['status'] == 'queued':
                self.run_queue = False
                self.start_job(selected_job)
            else:
                self.statusBar().showMessage('Previously waiting part is no longer queued.')
        else:
            self.statusBar().showMessage('Cache storage ready. Click Start queue to continue.')

    def show_queue_preflight(self):
        """Display a read-only report using the current execution-order snapshot."""
        jobs = [job for job in self.store.jobs() if job['status'] == 'queued']
        if not jobs:
            QMessageBox.information(self, 'Queue preflight', 'No queued parts to check.')
            return
        fields = ('id', 'status', 'book_title', 'name', 'book_path', 'voice_path',
                  'pronunciation_required', 'indices', 'acting_mode')
        request = json.dumps({
            'jobs': [{key: job[key] for key in fields} for job in jobs],
            'cache_dir': str(CACHE_DIR),
        }).encode('utf-8')
        dialog = QDialog(self)
        dialog.setWindowTitle('Queue preflight')
        dialog.resize(780, 550)
        layout = QVBoxLayout(dialog)
        report = QPlainTextEdit('Checking queued parts…')
        report.setReadOnly(True)
        report.setAccessibleName('Queue preflight report')
        layout.addWidget(report)
        close_button = QPushButton('Close')
        close_button.clicked.connect(dialog.accept)
        layout.addWidget(close_button)

        worker = QProcess(dialog)
        worker.setProgram(sys.executable)
        worker.setArguments([str(SCRIPTS / 'audiobookai_queue_preflight.py')])
        worker.setWorkingDirectory(str(ROOT))

        def send_request():
            worker.write(request)
            worker.closeWriteChannel()

        def show_report(exit_code, exit_status):
            if exit_code or exit_status != QProcess.NormalExit:
                report.setPlainText('Queue preflight could not complete. Check the local installation.')
                return
            try:
                lines = json.loads(bytes(worker.readAllStandardOutput()))
                report.setPlainText('\n'.join(lines))
            except (ValueError, TypeError):
                report.setPlainText('Queue preflight returned an invalid report.')

        worker.started.connect(send_request)
        worker.finished.connect(show_report)
        worker.errorOccurred.connect(
            lambda error: report.setPlainText('Queue preflight could not start: ' + worker.errorString())
            if error == QProcess.FailedToStart else None)
        worker.start()
        dialog.exec()
        if worker.state() != QProcess.NotRunning:
            worker.kill()
            worker.waitForFinished(1000)
        dialog.deleteLater()

    def show_queue_mode(self, message):
        """Report queue behavior without changing the stored user preferences."""
        label = getattr(self, 'queue_mode_status', None)
        if label is not None:
            label.setText(message)

    def refresh_queue_activity(self):
        activity = self.queue_activity
        self.queue_activity_view.setPlainText('\n'.join(reversed(activity.events)))
        self.queue_activity_view.setToolTip(activity.status)

    def set_queue_activity(self, phase, message, job_id=None):
        activity = getattr(self, 'queue_activity', None)
        if activity is not None and activity.transition(phase, message, job_id):
            Studio.refresh_queue_activity(self)
            if phase in ('failed', 'waiting'):
                Studio.show_queue_mode(self, 'Queue paused · see recent activity for the reason.')

    def check_queue_stall(self):
        if self.queue_activity.check_stall():
            Studio.refresh_queue_activity(self)
            self.statusBar().showMessage(self.queue_activity.status)
            post_optional_alert(self, 'queue_stalled')

    def continue_queue_if_requested(self):
        """Respect a late remote/desktop Pause after part, even in the 350ms gap."""
        if self.run_queue and self.proc is None:
            self.start_queue()

    def start_queue(self):
        """Start the next pending job unless paused or already generating."""
        if getattr(self, 'auto_quality_scanning', False) and getattr(self, 'quality_proc', None) is not None:
            self.stop_quality()
            self.run_queue = True
            self.auto_quality_restart_queue = True
            Studio.set_queue_activity(self, 'waiting', 'Waiting for automatic quality scan to stop')
            # The worker's finished() callback will resume only if not paused.
            # Never run a converter concurrently with the CPU WAV audit.
            return
        if getattr(self, 'quality_proc', None) is not None:
            Studio.set_queue_activity(self, 'paused', 'Finish or stop the manual quality scan')
            self.statusBar().showMessage('Finish or stop the manual QC scan before starting narration.')
            return
        if self.proc is not None:
            self.run_queue = True
            Studio.show_queue_mode(self, 'Continuous queue ON — the next queued part will start automatically.')
            self.write_log('Continuous queue enabled for the active part.')
            return
        self.clear_storage_wait()
        self.run_queue = True
        nxt = self.store.next_job()
        if nxt is not None:
            Studio.show_queue_mode(self, 'Continuous queue ON — moving through queued parts automatically.')
            self.start_job(nxt['id'])
            if self.proc is not None:
                self.write_log('Continuous queue started; subsequent parts will run automatically.')
        else:
            self.run_queue = False
            Studio.show_queue_mode(self, 'Queue idle — no pending parts.')
            if getattr(getattr(self, 'queue_activity', None), 'phase', None) != 'complete':
                Studio.set_queue_activity(self, 'idle', 'Queue idle')
            self.statusBar().showMessage('Queue empty — no pending jobs.')

    def _run_selected_part(self, *, single_part):
        """Start a selected part with explicit continuous or one-part semantics."""
        job_id = self.selected_job_id()
        if job_id is None:
            QMessageBox.information(self, 'Select a part', 'Choose a queued part first.')
            return
        if self.proc is not None:
            QMessageBox.information(self, 'Generation in progress',
                'Finish or stop the active part before starting another one.')
            return
        job = self.store.job(job_id)
        if job is None or job['status'] != 'queued':
            QMessageBox.information(self, 'Job not queued',
                'Use Retry selected first if this part is interrupted or failed.')
            return
        self.clear_storage_wait()
        self.run_queue = not single_part
        if getattr(self, 'auto_quality_scanning', False) and self.quality_proc is not None:
            self.auto_quality_restart_selected = (job_id, single_part)
            self.stop_quality()
            Studio.show_queue_mode(self,
                'Ending automatic quality scan before starting selected narration.')
            return
        if self.quality_proc is not None:
            self.run_queue = False
            QMessageBox.information(self, 'Manual quality scan running',
                'Finish or stop the manual quality scan before starting a selected part.')
            return
        if single_part:
            Studio.show_queue_mode(self, 'ONE part only — automatic continuation is disabled.')
            self.write_log('Single-part generation selected. The queue will pause after this part.')
        else:
            Studio.show_queue_mode(self,
                'Continuous queue ON — selected part first, then remaining queued parts.')
            self.write_log('Continuous queue started from selected part.')
        self.start_job(job_id)

    def run_selected_job(self):
        """Generate from the selected entry, then continue remaining queued work."""
        self._run_selected_part(single_part=False)

    def run_one_job(self):
        """Explicit opt-in to generate just one selected part."""
        self._run_selected_part(single_part=True)

    def pause_after_part(self):
        """Stop automatic queue advancement after the active M4B finishes."""
        self.auto_quality_restart_selected = None
        self.clear_storage_wait()
        self.run_queue = False
        Studio.show_queue_mode(self, 'Queue paused — current part will finish; next part will not start.')
        if self.proc is not None:
            activity = getattr(self, 'queue_activity', None)
            if activity is not None:
                activity.record('Will pause after this part', self.active_job_id)
                Studio.refresh_queue_activity(self)
            self.statusBar().showMessage('Will finish this M4B part, then pause before the next one.')
            self.write_log('Queue set to pause after the current part finishes.')
        else:
            Studio.set_queue_activity(self, 'paused', 'Queue paused')
            self.statusBar().showMessage('Queue paused. No part is currently running.')

    def start_job(self, job_id):
        """Create a separate converter process with fixed sections, narrator, and output name."""
        if self.proc is not None:
            return
        if (getattr(self, 'full_export_proc', None) is not None
                or getattr(self, 'archive_proc', None) is not None):
            self.run_queue = False
            self.statusBar().showMessage('Finish the active audiobook export before starting narration.')
            Studio.set_queue_activity(self, 'paused', 'Waiting for audiobook export', job_id)
            return
        Studio.set_queue_activity(self, 'launching', 'Checking launch requirements', job_id)
        try:
            Studio.prepare_converter(self, job_id)
        except Exception as exc:
            activity = getattr(self, 'queue_activity', None)
            step = activity.message if activity is not None else 'Converter setup'
            message = f'{step} failed: {exc}'
            Studio.converter_launch_failed(self, job_id, message)

    def converter_launch_failed(self, job_id, message):
        """Release partial process setup and report the failure even if SQLite is unavailable."""
        process = self.proc
        self.proc = None
        self.active_job_id = None
        self.run_queue = False
        self.elapsed_timer.stop()
        if process is not None:
            process.deleteLater()
        self.write_log(message)
        detail = message
        if self.active_job_log is not None:
            detail += f' · Log: {self.active_job_log}'
        self.active_job_log = None
        Studio.set_queue_activity(self, 'failed', message, job_id)
        Studio.finish_insights(self, 'Launch failed')
        self.active_title.setText('Converter failed to start — see queue activity')
        self.statusBar().showMessage(message)
        post_optional_alert(self, 'generation_failed')
        try:
            if job_id is not None:
                self.store.update_job(job_id, 'failed', error=detail)
            self.refresh_jobs()
        except Exception as exc:
            self.write_log(f'Could not save launch failure: {exc}')

    def prepare_converter(self, job_id):
        """Check prerequisites, configure the process, and request its launch."""
        if cache_manager_busy():
            self.run_queue = False
            Studio.set_queue_activity(self, 'paused', 'Waiting for Cache Manager', job_id)
            self.statusBar().showMessage('Cache Manager busy. Wait for the audit or cleanup to finish.')
            return
        if getattr(self, 'quality_proc', None) is not None:
            self.run_queue = False
            Studio.set_queue_activity(self, 'paused', 'Finish or stop the quality scan', job_id)
            self.statusBar().showMessage('Finish or stop the QC scan before generating.')
            return
        if headless_runner_active():
            self.run_queue = False
            Studio.set_queue_activity(self, 'paused', 'Headless converter is active', job_id)
            self.statusBar().showMessage('Headless converter active; GUI generation paused.')
            self.error('Headless conversion running',
                       'A headless audiobook conversion is active. Do not start a second '
                       'converter for the same cache. Resume GUI generation only after it ends.')
            return
        if self.model_proc is not None:
            self.run_queue = False
            Studio.set_queue_activity(self, 'paused', 'Model maintenance is active', job_id)
            QMessageBox.information(self, 'Model maintenance in progress',
                'Finish checking or downloading the Chatterbox model before generating.')
            return
        editor = getattr(self, 'editor_dialog', None)
        if editor is not None and editor.isVisible():
            self.run_queue = False
            Studio.set_queue_activity(self, 'paused', 'Close the audio editor to resume', job_id)
            self.statusBar().showMessage('Close the audio editor before starting conversion to avoid simultaneous chapter changes.')
            return
        job = self.store.job(job_id)
        if job is None or job['status'] != 'queued':
            self.run_queue = False
            Studio.set_queue_activity(self, 'paused', 'Selected part is no longer queued', job_id)
            return
        # Strictly read-only check BEFORE logging, allocating QProcess, or
        # marking SQLite running. Never regenerate into a missing symlink.
        report = cache_preflight(CACHE_DIR)
        if not report.ready:
            self.defer_for_storage(job_id, report.detail)
            return
        self.clear_storage_wait()
        self.storage_last_warning = None
        self.storage_status_label.setText(report.detail)
        self.storage_status_label.setToolTip(str(report.cache_path))
        epub = Path(job['book_path'])
        if not epub.is_file():
            self.store.update_job(job_id, 'failed', error='EPUB file missing')
            Studio.set_queue_activity(self, 'failed', 'EPUB file missing', job_id)
            post_optional_alert(self, 'generation_failed')
            self.refresh_jobs()
            self.run_queue = False
            self.error('Cannot start conversion', f'EPUB not found: {epub}')
            return
        for needed in (CONVERTER_FILE, SCRIPTS / 'test_five_minutes_v7_smooth.py'):
            if not needed.is_file():
                self.run_queue = False
                Studio.set_queue_activity(self, 'failed', 'Converter files are missing', job_id)
                post_optional_alert(self, 'generation_failed')
                self.error('Missing component', f'Place the V7 scripts in {SCRIPTS}: {needed.name}')
                return
        nums = json.loads(job['indices'])
        arguments = ['-u', str(CONVERTER_FILE), 'convert', str(epub),
                     '--chapters', ','.join(map(str, nums)), '--output-name', job['output_name'],
                     '--studio-events', '--export-progress']
        snapshot = snapshot_path_for_job(job_id) if job['pronunciation_required'] else None
        if job['pronunciation_required'] and snapshot is None:
            self.store.update_job(job_id, 'failed', error='Queued pronunciation snapshot is missing')
            Studio.set_queue_activity(self, 'failed', 'Queued pronunciation snapshot is missing', job_id)
            post_optional_alert(self, 'generation_failed')
            self.refresh_jobs()
            self.run_queue = False
            self.error('Missing pronunciation snapshot',
                'The queued dictionary snapshot is missing. Restore output/pronunciation/jobs/ '
                'from your backup; this job will not run with different pronunciations.')
            return
        if snapshot is not None:
            arguments.extend(['--pronunciation-file', str(snapshot)])
        if job['acting_mode'] != 'standard':
            arguments.extend(['--acting-mode', job['acting_mode']])
        if job['voice_path']:
            voice = Path(job['voice_path'])
            if not voice.is_file():
                self.store.update_job(job_id, 'failed', error='Queued narrator WAV is missing')
                Studio.set_queue_activity(self, 'failed', 'Queued narrator WAV is missing', job_id)
                post_optional_alert(self, 'generation_failed')
                self.refresh_jobs()
                self.run_queue = False
                self.error('Missing narrator WAV', f'The saved narrator for this part is missing: {voice}')
                return
            arguments.extend(['--voice', str(voice)])
        self.insights_run = Run(job['output_name'])
        self.active_job_log = job_log_path(self.diagnostic_dir, job_id)
        self.diagnostic_lines.clear()
        Studio.set_queue_activity(self, 'launching', 'Preparing metadata backup', job_id)
        self.maybe_auto_metadata_backup()
        Studio.set_queue_activity(self, 'launching', 'Starting converter', job_id)
        self.proc = QProcess(self)
        self.proc.setProgram(sys.executable)
        self.proc.setArguments(arguments)
        self.proc.setWorkingDirectory(str(ROOT))
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.consume_output)
        self.proc.started.connect(lambda: Studio.converter_started(self, job_id))
        self.proc.finished.connect(self.process_finished)
        self.proc.errorOccurred.connect(self.process_error)
        self.stop_requested = False
        self.active_job_id = job_id
        self.started_at = time.monotonic()
        self.chunk_durations.clear()
        self.recent_chunk_durations.clear()
        self.plan.clear()
        self._queue_progress_text = None
        self.done_chunks.clear()
        self.saved_chapters.clear()
        self.total_chunks = 0
        self.current_section = None
        self.current_chunk = self.current_total = 0
        self.last_output_path = None
        self.exporting = False
        self.buffer = ''
        self.last_progress_save = 0.0
        self.last_progress_chunks = 0
        self._progress_last_values.clear()
        self.chapter_progress.setValue(0)
        self.overall_progress.setValue(0)
        self.active_title.setText(f"Generating: {job['book_title']} — {job['name']}")
        self.chapter_text.setText('Preparing chapter plan…')
        self.overall_text.setText('Overall: preparing…')
        self.stat_eta.setText('ETA: calculating')
        self.stat_elapsed.setText('Elapsed: 0m 00s')
        self.elapsed_timer.start()
        # Mark the job running before launching, so an unclean GUI exit is recoverable.
        self.store.update_job(job_id, 'running')
        self.refresh_jobs()
        self._progress_last_values.clear()
        self._last_paint = 0.0
        self.write_log(f"\n──── Starting job #{job_id}: {job['name']} · {voice_name(job['voice_path'])} ────")
        self.proc.start()

    def converter_started(self, job_id):
        if self.active_job_id == job_id and not self.stop_requested:
            Studio.set_queue_activity(self, 'preparing', 'Converter started · preparing narration', job_id)
            self.statusBar().showMessage('Chatterbox conversion running…')

    def consume_output(self):
        """Read incremental converter stdout and split control events from readable logs."""
        if self.proc is None:
            return
        incoming = bytes(self.proc.readAllStandardOutput()).decode('utf-8', errors='replace')
        # Normalize CRLF first; do not create a blank line per Windows newline.
        self.buffer += incoming.replace('\r\n', '\n').replace('\r', '\n')
        *lines, self.buffer = self.buffer.split('\n')
        for raw in lines:
            line = raw.strip()
            # Control events are JSON and must not be confused with human-readable logs.
            if line.startswith(EVENT_PREFIX):
                try:
                    self.progress_event(json.loads(line[len(EVENT_PREFIX):]))
                except (ValueError, TypeError, KeyError) as exc:
                    self.write_log(f'Invalid progress event: {exc}')
                continue
            if not line or line.startswith('Sampling:') or 'it/s]' in line:
                continue
            if 'FutureWarning:' in line or 'sdpa' in line or 'self.gen = func' in line:
                continue
            verbose = chunk_source_log(line) or routine_speech_log(line)
            if not verbose:
                self.diagnostic_lines.append(line)
            # Preserve every chunk's text/cache/timing detail in the on-disk
            # diagnostic log. Detailed view shows it via batched Qt updates.
            self.write_log(line, gui=not verbose, detailed=verbose)

    def progress_event(self, event):
        """Interpret JSON progress events and update chapter, total, and export state."""
        kind = event['event']
        activity = getattr(self, 'queue_activity', None)
        if kind == 'export_progress':
            if activity is not None and not self.stop_requested and activity.phase == 'exporting':
                if activity.export_progress(float(event['encoded_seconds']), int(event['percent'])):
                    Studio.refresh_queue_activity(self)
                text = f'Encoding M4B… {activity.export_percent}%'
                if self.chapter_text.text() != text:
                    self.chapter_text.setText(text)
            return
        run = getattr(self, 'insights_run', None)
        if run is not None and kind in ('chunk_done', 'chapter_done'):
            run.record(event)
        previous_chunk = None
        if kind == 'plan':
            self.plan = {int(s['index']): s for s in event['sections']}
            self.total_chunks = sum(int(s['chunks']) for s in self.plan.values())
            self.done_chunks = {idx: int(s['chunks']) if s['completed'] else 0 for idx, s in self.plan.items()}
        elif kind == 'chapter_started':
            self.current_section = int(event['index'])
            self.current_total = int(event['chunks'])
            self.current_chunk = 0
        elif kind == 'chunk_done':
            idx = int(event['index'])
            self.current_section = idx
            self.current_chunk = int(event['chunk'])
            self.current_total = int(event['total'])
            # Monotonic accounting prevents duplicate/replayed cache events reversing progress.
            previous_chunk = self.done_chunks.get(idx, 0)
            self.done_chunks[idx] = max(previous_chunk, self.current_chunk)
            if event.get('seconds') is not None:
                sample = max(0.001, float(event['seconds']))
                self.recent_chunk_durations.append(sample)
                # Retain the previous generated-only history for compatibility.
                if sample > 1.0:
                    self.chunk_durations.append(sample)
            duration = float(event.get('seconds') or 0)
            source = 'edited take' if event.get('edited') else event.get('source', 'generated/cache')
            self.write_log(f'Section {idx}: chunk {self.current_chunk}/{self.current_total} '
                           f'complete · {duration:.1f}s · {source}',
                           gui=False, detailed=True)
        elif kind == 'chapter_done':
            idx = int(event['index'])
            if idx in self.plan:
                self.done_chunks[idx] = int(self.plan[idx]['chunks'])
            self.current_section = idx
            self.current_chunk = self.current_total = int(event['chunks'])
            if (event.get('cached') is False and self.active_job_id is not None
                    and idx not in self.saved_chapters):
                self.saved_chapters.add(idx)
                if activity is not None:
                    title = self.plan.get(idx, {}).get('title')
                    label = f'Section {idx}: {title}' if title else f'Section {idx}'
                    activity.record(f'{label} · chapter audio saved', self.active_job_id)
                    Studio.refresh_queue_activity(self)
                post_optional_alert(self, 'chapter_complete')
        elif kind == 'export_started':
            self.exporting = True
            self.chapter_text.setText('Encoding M4B…')
            self.stat_eta.setText('ETA: exporting')
        elif kind == 'export_done':
            self.exporting = False
            self.last_output_path = event['path']
            self.write_log(f"Finished M4B: {self.last_output_path} ({fmt_size(event['size_bytes'])})")
        if activity is not None and not self.stop_requested:
            if kind == 'plan':
                Studio.set_queue_activity(self, 'narrating', 'Generating narration', self.active_job_id)
            elif kind == 'export_started':
                Studio.set_queue_activity(self, 'exporting', 'Encoding M4B', self.active_job_id)
            elif kind == 'export_done':
                Studio.set_queue_activity(self, 'verifying', 'M4B exported · recording completion', self.active_job_id)
            elif kind in ('chapter_started', 'chapter_done') or (
                    kind == 'chunk_done' and self.current_chunk > previous_chunk):
                if activity.progress():
                    Studio.refresh_queue_activity(self)
        # Coalesce cached chunk repaint bursts; always paint chapter/export boundaries.
        paint_time = time.monotonic()
        if kind != 'chunk_done' or paint_time - getattr(self, '_last_paint', 0.0) >= 0.5:
            self.paint_progress()
            self._last_paint = paint_time
        if kind in ('plan', 'chapter_started', 'chapter_done', 'export_started', 'export_done'):
            self.persist_progress(force=True)
        elif kind == 'chunk_done':
            self.persist_progress()

    def persist_progress(self, force=False):
        """Update the live queue row independently of the durable checkpoint."""
        if self.active_job_id is None or not self.plan:
            return
        done = sum(self.done_chunks.values())
        text = queue_progress_text(done, self.total_chunks)
        if text != self._queue_progress_text:
            self._queue_progress_text = text
            table = self.job_table
            for row in range(table.rowCount()):
                first = table.item(row, 0)
                if first is not None and first.data(Qt.UserRole) == self.active_job_id:
                    progress = table.item(row, 5)
                    if progress is not None and progress.text() != text:
                        progress.setText(text)
                    break
        current_time = time.monotonic()
        # SQLite writes and downstream MySQL updates are intentionally throttled.
        if not force and done-self.last_progress_chunks < 20 and current_time-self.last_progress_save < 15:
            return
        self.store.update_progress(self.active_job_id, self.total_chunks, done,
                                   self.current_section, self.current_chunk, self.current_total)
        self.last_progress_save = current_time
        self.last_progress_chunks = done

    def paint_progress(self):
        """Update changed labels sparingly while all SQLite checkpoints continue."""
        if not self.plan:
            return
        view, eta = progress_snapshot(
            self.plan, self.done_chunks, self.current_section, self.exporting,
            self.chunk_durations,
            recent_chunk_durations=self.recent_chunk_durations)
        if eta is not None:
            view['stat_eta'] = f'ETA: ~{fmt_seconds(eta)} (recent pace) + export'
        elif not self.exporting and sum(self.done_chunks.values()) >= self.total_chunks > 0:
            view['stat_eta'] = 'ETA: finishing chapters / export'
        # Avoid repeatedly entering PySide6 native setters during 90-hour jobs.
        for name, value in view.items():
            if self._progress_last_values.get(name) == value:
                continue
            widget = getattr(self, name)
            if name.endswith('_progress'):
                widget.setValue(value)
            else:
                widget.setText(value)
            self._progress_last_values[name] = value

    def tick(self):
        """Refresh the conversion clock once per second, skipping unchanged text."""
        if self.proc is not None and self.started_at is not None:
            value = f'Elapsed: {fmt_seconds(time.monotonic() - self.started_at)}'
            if self.stat_elapsed.text() != value:
                self.stat_elapsed.setText(value)

    def stop_job(self):
        """Request an orderly stop that retains previously completed chunk audio."""
        self.auto_quality_restart_selected = None
        self.clear_storage_wait()
        self.run_queue = False
        Studio.show_queue_mode(self, 'Queue stopped — click Start queue to resume remaining parts.')
        if self.proc is None:
            Studio.set_queue_activity(self, 'paused', 'Queue paused')
            self.statusBar().showMessage('Queue paused. Start queue when you are ready.')
            return
        if self.stop_requested:
            return
        self.stop_requested = True
        Studio.set_queue_activity(self, 'stopping', 'Stopping safely', self.active_job_id)
        self.store.update_job(self.active_job_id, 'stopping')
        self.refresh_jobs()
        self.write_log('Stop requested. The backend will stop after the current TTS chunk, preserving its cache.')
        self.statusBar().showMessage('Stopping after current chunk…')
        self.proc.terminate()
        QTimer.singleShot(15000, self.offer_force_stop)

    def offer_force_stop(self):
        """Offer process termination if a requested graceful stop is taking too long."""
        if self.proc is None or self.proc.state() == QProcess.NotRunning:
            return
        ask = QMessageBox.question(self, 'Conversion still stopping',
                                   'The current operation has not finished. Force stop the process?\n\n'
                                   'Previous chunk caches and completed WAVs will remain. The current chapter may need rebuilding.',
                                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ask == QMessageBox.Yes and self.proc is not None:
            self.proc.kill()

    def process_error(self, error):
        """Persist converter launch failures instead of leaving a phantom running job."""
        if self.proc is None:
            return
        message = self.proc.errorString()
        if error == QProcess.FailedToStart:
            Studio.converter_launch_failed(self, self.active_job_id, f'Converter could not start: {message}')
        else:
            self.diagnostic_lines.append(f'Process error: {message}')
            self.write_log(f'Process error: {message}')

    def process_finished(self, exit_code, exit_status):
        """Verify an export and transition the job to complete, interrupted, or failed."""
        if self.proc is None:
            return
        self.consume_output()
        if self.buffer.strip():
            self.diagnostic_lines.append(self.buffer.strip())
            self.write_log(self.buffer.strip())
        self.buffer = ''
        stopped = self.stop_requested or exit_code == 130
        good = exit_code == 0 and exit_status == QProcess.NormalExit and not stopped
        job_id = self.active_job_id
        job = self.store.job(job_id)
        if good:
            expected = Path(self.last_output_path) if self.last_output_path else None
            # A zero exit code alone is insufficient: the named output must exist.
            if not expected or not expected.is_file() or expected.stat().st_size < 1024 or expected.stem != job['output_name']:
                good = False
                self.write_log('Export verification failed: M4B missing, too small, or incorrect filename.')
        self.persist_progress(force=True)
        if good:
            try:
                self.store.complete_job(job_id, self.last_output_path)
            except Exception as exc:
                good = False
                self.write_log(f'Could not record verified export: {exc}')
        if good:
            record_quality = getattr(self, 'quality_record_completion', None)
            if record_quality is not None:
                record_quality(job)
            self.refresh_saved_parts()
            self.chapter_progress.setValue(1000)
            self.overall_progress.setValue(1000)
            self.overall_text.setText('Overall: 100% · Export verified')
            self.active_title.setText('Finished successfully')
            Studio.set_queue_activity(self, 'complete', 'Part complete · M4B verified', job_id)
            self.write_log('✓ Conversion and M4B export finished successfully.')
        elif stopped:
            self.store.update_job(job_id, 'interrupted', error='Stopped by user; press Retry selected to resume.')
            Studio.set_queue_activity(self, 'paused', 'Part interrupted · cached speech retained', job_id)
            self.active_title.setText('Stopped — cached speech retained')
            self.write_log('Job interrupted. Retry this part to continue using cached speech.')
        else:
            hint = diagnostic_hint(self.diagnostic_lines, exit_code)
            detail = hint + (f' · Log: {self.active_job_log}' if self.active_job_log else '')
            self.store.update_job(job_id, 'failed', error=detail)
            Studio.set_queue_activity(self, 'failed', f'Generation failed: {hint}', job_id)
            self.active_title.setText('Generation failed — see log')
            self.write_log(f'Generation failed (exit code {exit_code}).')
            self.run_queue = False
            post_optional_alert(self, 'generation_failed')
        Studio.finish_insights(self, 'Complete' if good else 'Interrupted' if stopped else 'Failed')
        self.write_log('Converter exited: ' + ('complete' if good else
            'interrupted' if stopped else f'failed (code {exit_code})'))
        self.active_job_log = None
        self.tick()
        self.flush_generation_logs()
        self.elapsed_timer.stop()
        self.proc.deleteLater()
        self.proc = None
        self.active_job_id = None
        self.stop_requested = False
        self.refresh_jobs()
        self.refresh_review()
        if good and self.store.next_job() is None and getattr(self, 'auto_quality_completed', None):
            # Defer scanning until converter QProcess has fully unwound.
            QTimer.singleShot(900, self.quality_queue_drained)
        if self.run_queue and good:
            next_part = self.store.next_job()
            if next_part is None:
                # Notify only when all queued M4Bs are verified.
                Studio.set_queue_activity(self, 'complete', 'Queue finished · all requested parts completed')
                post_optional_alert(self, 'queue_complete')
                Studio.show_queue_mode(self, 'Queue finished — all requested parts completed.')
            else:
                Studio.show_queue_mode(self,
                    f'Continuous queue ON — next queued part #{next_part["id"]}.')
                Studio.set_queue_activity(self, 'handoff', 'Next queued part selected', next_part['id'])
                self.write_log(f'Continuing automatically to queued part #{next_part["id"]}.')
            # Schedule the next job after this signal handler unwinds.
            QTimer.singleShot(350, self.continue_queue_if_requested)
        else:
            if good and self.store.next_job() is not None:
                Studio.set_queue_activity(self, 'paused', 'Queue paused after completed part', job_id)
                Studio.show_queue_mode(self,
                    'Queue paused after this part. Use Start queue for continuous generation.')
                self.write_log(
                    'Queue paused after completed part; choose Start queue for continuous mode.')
            elif not good:
                Studio.show_queue_mode(self,
                    'Queue stopped after interruption/failure. Review the job before retrying.')
            self.run_queue = False

    def retry_selected(self):
        """Put a failed or interrupted job back into the runnable queue."""
        job_id = self.selected_job_id()
        if job_id is None:
            return
        job = self.store.job(job_id)
        if job_id == self.active_job_id or job['status'] in ('running', 'stopping'):
            return
        if job['status'] == 'complete':
            answer = QMessageBox.question(self, 'Retry completed job?',
                'This job is already complete. Re-running can replace its existing M4B export. Continue?',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        self.store.update_job(job_id, 'queued')
        self.refresh_jobs()
        self.statusBar().showMessage(f'Job #{job_id} requeued. Click Start queue to run.')

    def remove_selected_job(self):
        """Remove the chosen queue record without deleting audiobook output."""
        job_id = self.selected_job_id()
        if job_id is None or job_id == self.active_job_id:
            return
        self.store.remove_job(job_id)
        self.refresh_jobs()
        self.refresh_saved_parts()
        self.refresh_review()
        self.statusBar().showMessage('Job removed from queue. Completed-part history and audio were retained.')

    def clear_finished_jobs(self):
        """Keep the queue compact without losing permanent verified-part metadata."""
        eligible = [row for row in self.store.jobs()
                    if row['status'] == 'complete' and
                    any(part['source_job_id'] == row['id']
                        for part in self.store.completed_parts(row['book_id']))]
        if not eligible:
            QMessageBox.information(self, 'No finished jobs to clear',
                'There are no verified, permanently recorded completed jobs to remove.')
            return
        answer = QMessageBox.question(self, 'Clear finished jobs?',
            f'Remove {len(eligible)} completed job(s) from Queue?\n\n'
            'Recorded part history, completed M4Bs, chapter WAVs, caches, '
            'and pronunciation snapshots will all be kept.',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        count = self.store.prune_recorded_jobs()
        self.refresh_jobs()
        self.refresh_review()
        self.refresh_saved_parts()
        self.statusBar().showMessage(
            f'Cleared {count} completed queue job(s); permanent history and audio retained.')

    def clear_entire_queue(self):
        """Remove all transient queue jobs after explicit confirmation.

        Never terminate, remove, or mark an active job as complete. Completed
        export receipts and audio/cache files are independent of queue rows.
        """
        if self.proc is not None or headless_runner_active():
            QMessageBox.information(self, 'Conversion in progress',
                'Finish the current part or use Stop safely first. '
                'You can clear the entire queue once generation has stopped.')
            return
        rows = self.store.jobs()
        if not rows:
            QMessageBox.information(self, 'Queue already empty',
                'There are no queued, interrupted, failed, or completed queue entries to remove.')
            return
        if any(job['status'] in ('running', 'stopping') for job in rows):
            QMessageBox.warning(self, 'Conversion still active',
                'One or more jobs are still marked running or stopping. '
                'Finish or stop the conversion safely before clearing the queue.')
            return
        counts = {status: sum(job['status'] == status for job in rows)
                  for status in ('queued', 'interrupted', 'failed', 'complete')}
        summary = ', '.join(
            f'{count} {status}' for status, count in counts.items() if count)
        answer = QMessageBox.question(
            self, 'Clear entire conversion queue?',
            f'Remove ALL {len(rows)} queue entries ({summary})?\n\n'
            'This includes unfinished parts across all books. '
            'You will need to add any unfinished sections to the queue again.\n\n'
            'This DOES NOT delete imported books, exported M4Bs, chapter WAVs, '
            'narration caches, pronunciation snapshots, or permanent completed-part history.\n\n'
            'This queue removal cannot be undone.',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            count = self.store.clear_all_jobs()
        except ValueError as exc:
            QMessageBox.warning(self, 'Queue not cleared', str(exc))
            return
        # Stop any deferred SSD-based recovery from restarting a removed job.
        self.clear_storage_wait()
        self.run_queue = False
        self.refresh_jobs()
        self.refresh_saved_parts()
        self.refresh_review()
        self.statusBar().showMessage(
            f'Cleared {count} queue entries. Saved audio and completed-part history remain intact.')

    def selected_job_output(self):
        """Locate the M4B path associated with the selected job."""
        job_id = self.selected_job_id()
        return self.store.job(job_id) if job_id is not None else None

    def open_selected_output(self, *_):
        """Open the selected job export with the default desktop player."""
        job = self.selected_job_output()
        if job is None:
            return
        if job['output_path'] and Path(job['output_path']).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(job['output_path'])))
        else:
            QMessageBox.information(self, 'M4B not available',
                'The selected job does not have an exported M4B yet. Use Open folder to find its work files.')

    def job_output_folder(self, job):
        """Determine a safe folder to open for a job and its voice-specific output."""
        if job['output_path'] and Path(job['output_path']).parent.is_dir():
            return Path(job['output_path']).parent
        self.converter = self.converter or load_converter()
        return self.converter.book_folder(
            Path(job['book_path']), Path(job['voice_path']) if job['voice_path'] else None,
            job['acting_mode'])

    def open_selected_output_folder(self):
        """Show the selected job output directory in the file manager."""
        job = self.selected_job_output()
        if job is None:
            return
        folder = self.job_output_folder(job)
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        else:
            QMessageBox.information(self, 'Folder unavailable',
                'This audiobook has not created an output directory yet.')

    def copy_selected_output_path(self):
        """Copy the export filename for external use."""
        job = self.selected_job_output()
        if job is not None:
            path = job['output_path'] or str(self.job_output_folder(job))
            QApplication.clipboard().setText(path)
            self.statusBar().showMessage('Output path copied to clipboard.')

    def review_selected_book_id(self):
        """Resolve the book selected for the Review Audio page."""
        return self.review_book.currentData()

    def refresh_review(self, *_):
        """Populate generated M4Bs and chapter WAVs available for review."""
        if not hasattr(self, 'review_book'):
            return
        book_id = self.review_selected_book_id()
        if book_id is None:
            self.review_table.setRowCount(0)
            self.export_table.setRowCount(0)
            return
        book = self.store.book(book_id)
        if not book:
            return
        manifest_paths = []
        try:
            self.converter = self.converter or load_converter()
            folder = self.converter.book_folder(Path(book['path']))
            manifest_paths = [edition / 'manifest.json' for edition in recorded_folders(folder)]
            rows = []
            for manifest_path in manifest_paths:
                if not manifest_path.is_file():
                    continue
                manifest = json.loads(manifest_path.read_text())
                label = voice_name(manifest.get('voice_path')) + delivery_label(manifest.get('acting_mode', 'standard'))
                for key, chapter in manifest.get('chapters', {}).items():
                    rows.append((key, label, chapter))
        except Exception:
            rows = []
        rows.sort(key=lambda entry: (int(entry[0]), entry[1]))
        self.review_chapter_rows = rows
        self.review_table.setRowCount(len(rows))
        for r, (key, narrator_label, chapter) in enumerate(rows):
            wav = Path(chapter.get('wav', ''))
            secs = chapter.get('samples', 0)/max(1, chapter.get('sample_rate', 1))
            fields = (key, chapter.get('title',''), narrator_label, fmt_seconds(secs), 'Ready' if wav.is_file() else 'Missing')
            for c, value in enumerate(fields):
                self.review_table.setItem(r, c, item(value, str(wav) if c == 0 else None))
        jobs = [job for job in self.store.jobs() if job['book_id'] == book_id
                and job['output_path']]
        exports = [(job['name'], Path(job['output_path'])) for job in jobs]
        known = {str(path.resolve()) for _label, path in exports}
        # Completed-parts ledger is independent of queue cleanup.
        for part in self.store.completed_parts(book_id):
            path = Path(part['output_path'])
            if str(path.resolve()) in known:
                continue
            exports.append((f"Part {part['part_number']} · archived", path))
            known.add(str(path.resolve()))
        # Complete exports are archival files, not queue jobs. Discover them
        # in the same narrator-specific directories as their original parts.
        for manifest_path in manifest_paths:
            if manifest_path.is_file():
                for path in sorted(manifest_path.parent.glob('*_COMPLETE.m4b')):
                    if str(path.resolve()) not in known:
                        exports.append(('Complete audiobook · ' + path.stem, path))
                        known.add(str(path.resolve()))
        self.export_table.setRowCount(len(exports))
        for r, (label, path) in enumerate(exports):
            exists = path.is_file()
            details = (label, 'Ready' if exists else 'Missing',
                       fmt_size(path.stat().st_size) if exists else '—')
            for c, value in enumerate(details):
                self.export_table.setItem(r, c, item(value, str(path) if c == 0 else None))

    def complete_export_busy(self):
        return (self.proc is not None or self.run_queue or self.full_export_proc is not None
                or self.archive_proc is not None or self.quality_proc is not None
                or headless_runner_active())

    def export_complete_book(self, *, finish=None):
        """Export saved parts or all verified chapter WAVs for one narrator.

        The chapter manifest can contain regenerated sections missing from
        completed-job history. Require explicit selection of those extra WAVs
        and retain the existing narrator isolation and preflight validation.
        The export runs in its own process to keep Qt responsive.
        """
        if self.complete_export_busy():
            QMessageBox.information(self, 'Export unavailable',
                'Finish or pause the active audio task before making a complete book.')
            return
        editor = getattr(self, 'editor_dialog', None)
        if editor is not None and editor.isVisible() and editor.proc is not None:
            QMessageBox.information(self, 'Audio editor busy',
                'Finish rebuilding audio in the editor before exporting a complete book.')
            return
        if finish is None:
            book_id = self.review_selected_book_id()
            if book_id is None:
                QMessageBox.information(self, 'Choose a book', 'Select a book in Review audio first.')
                return
            book = self.store.book(book_id)
        else:
            book, edition, audit = finish
            book_id = book['id']
        if not book:
            return
        epub = Path(book['path'])
        if not epub.is_file():
            self.error('EPUB unavailable', f'The source EPUB no longer exists: {epub}')
            return
        try:
            conv = self.converter or load_converter()
            self.converter = conv
            if finish is not None:
                if not audit['wav_ready']:
                    raise ValueError('Resolve missing audio and unfinished parts before exporting.')
                group = dict(edition, indices=audit['expected'], unfinished=[])
                voice = Path(group['voice_path']) if group['voice_path'] else None
                actual = conv.book_folder(epub, voice, group.get('acting_mode', 'standard'))
                if actual.resolve() != group['folder'].resolve():
                    raise ValueError('The saved narrator no longer matches this edition’s folder.')
                indices = verify_export_group(group, int(book['sections']))
                source_note = 'the selected chapter WAVs'
            else:
                # Each job keeps its original narrator snapshot. Resolve folders
                # with that path instead of the currently selected Generate voice.
                history = [dict(row) for row in self.store.jobs()]
                history.extend(self.store.recorded_jobs_for_export(book_id))
                groups = collect_export_groups(history, book_id, conv.book_folder)
                if not groups:
                    raise ValueError('No completed or queued parts exist for this book.')
                if len(groups) > 1:
                    choices = [f"{voice_name(g['voice_path'])}{delivery_label(g.get('acting_mode', 'standard'))} — "
                               f"{len(g['parts'])} part(s), {len(g['indices'])} sections, "
                               f"{len(g['unfinished'])} unfinished" for g in groups]
                    selected, accepted = QInputDialog.getItem(
                        self, 'Choose narrator', 'Combine parts recorded with:', choices, 0, False)
                    if not accepted:
                        return
                    group = groups[choices.index(selected)]
                else:
                    group = groups[0]
                total_sections = int(book['sections'])
                saved_indices = verify_export_group(group, total_sections)
                manifest_indices = recorded_export_indices(group, total_sections)
                extra_indices = sorted(set(manifest_indices) - set(saved_indices))
                indices = saved_indices
                using_manifest = False
                if extra_indices:
                    choices = [
                        (f"All recorded chapters — {len(manifest_indices)} sections "
                         f"({manifest_indices[0]}–{manifest_indices[-1]}); "
                         f"+{len(extra_indices)} beyond saved parts"),
                        (f"Saved parts only — {len(saved_indices)} sections "
                         f"({saved_indices[0]}–{saved_indices[-1]})"),
                    ]
                    selection, accepted = QInputDialog.getItem(
                        self, 'Choose chapters for complete audiobook',
                        (f"Found {len(extra_indices)} additional finished chapter WAV(s) "
                         f"in {voice_name(group['voice_path'])}'s manifest: "
                         f"{compact_section_ranges(extra_indices)}.\n"
                         'These recordings are not included in saved part history. '
                         'Which chapters should the full-book export include?'),
                        choices, 0, False)
                    if not accepted:
                        return
                    using_manifest = selection == choices[0]
                    if using_manifest:
                        indices = manifest_indices
                source_note = (f"{len(group['parts'])} saved part(s) plus "
                               f"{len(extra_indices)} independently recorded chapter WAV(s)"
                               if using_manifest else f"{len(group['parts'])} saved part(s)")
            # Reuse the converter's filename sanitization; put the final book
            # alongside its existing parts in the narrator-specific folder.
            output_name = conv.safe_name(book['title'], 100) + '_COMPLETE'
            output = group['folder'] / (output_name + '.m4b')
            coverage_note = export_coverage_message(indices, int(book['sections']))
            overwrite = '\nAn existing complete M4B will be replaced after verification.' if output.exists() else ''
            quality_note = quality_preflight(group['folder'], indices)
            prompt = (f"Combine {source_note} into one M4B?\n\n"
                      f"Narrator: {voice_name(group['voice_path'])}\n"
                      f"Chapters: {len(indices)} (EPUB sections {indices[0]}–{indices[-1]})\n"
                      f"{coverage_note}\n"
                      f"Encoding: AAC 64 kbps mono, with chapter markers\n\n"
                      f"Output: {output}\n\n"
                      f"Quality check: {quality_note}\n\n"
                      'All chapter WAVs and individual part M4Bs will remain unchanged.' + overwrite)
            if QMessageBox.question(self, 'Export complete audiobook', prompt,
                                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        except Exception as exc:
            self.error('Cannot export complete audiobook', exc)
            return

        if self.complete_export_busy():
            QMessageBox.information(self, 'Export unavailable',
                'An audio task started while the export confirmation was open.')
            return
        if finish is not None:
            self.integrity_refresh()
            current = self.integrity_last_audit
            if (not current or not current['wav_ready'] or current['expected'] != indices
                    or self.integrity_last_folder != group['folder']):
                QMessageBox.information(self, 'Coverage changed',
                    'Review the updated Finish Book checklist before exporting.')
                return

        arguments = ['-u', str(CONVERTER_FILE), 'export', str(epub),
                     '--chapters', ','.join(map(str, indices)),
                     '--output-name', output_name, '--studio-events', '--export-progress',
                     '--verify-complete']
        if group['voice_path']:
            arguments += ['--voice', str(group['voice_path'])]
        if group.get('acting_mode', 'standard') != 'standard':
            arguments += ['--acting-mode', group['acting_mode']]
        self.full_export_target = output
        self.full_export_confirmed_path = None
        if finish is not None:
            self.finish_export_button.setEnabled(False)
            self.integrity_export_check.setText(f'Encoding {output.name}…')
        self.full_export_buffer = ''
        self.full_export_started_at = time.monotonic()
        self.full_export_percent = 0
        self.full_export_encoded_seconds = 0.0
        self.full_export_total_seconds = 0.0
        self.full_export_speed = None
        self.full_export_progress.setValue(0)
        self.full_export_progress.show()
        self.full_export_progress_label.setText('Preparing FFmpeg encoding progress…')
        self.full_export_progress_label.show()
        self.full_export_status_progress.setValue(0)
        self.full_export_status_progress.show()
        self.full_export_ui_timer.start()
        self.full_export_proc = QProcess(self)
        proc = self.full_export_proc
        proc.setProgram(sys.executable)
        proc.setArguments(arguments)
        proc.setWorkingDirectory(str(ROOT))
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(self.read_complete_export_output)
        proc.finished.connect(self.complete_export_finished)
        proc.errorOccurred.connect(self.complete_export_error)
        self.statusBar().showMessage(f'Encoding complete audiobook: {output.name}')
        self.write_log(f'Complete audiobook export started: {output}')
        proc.start()


    def update_full_export_progress_display(self):
        """Refresh human-readable encoding progress without blocking Qt."""
        if self.full_export_started_at is None:
            return
        elapsed = max(0, time.monotonic() - self.full_export_started_at)
        parts = [f'{self.full_export_percent}% encoded',
                 f'{fmt_seconds(elapsed)} elapsed']
        if self.full_export_total_seconds > 0:
            parts.append(f'{fmt_seconds(self.full_export_encoded_seconds)} / '
                         f'{fmt_seconds(self.full_export_total_seconds)} audio')
            speed = self.full_export_speed
            if speed and speed > 0:
                remain = max(0.0, self.full_export_total_seconds -
                             self.full_export_encoded_seconds) / speed
                parts.append(f'≈ {fmt_seconds(remain)} remaining')
                parts.append(f'{speed:.2f}× speed')
        self.full_export_progress_label.setText(' · '.join(parts))
        self.statusBar().showMessage(f'Complete M4B encoding: {self.full_export_percent}%')

    def read_complete_export_output(self):
        """Parse bounded progress events while preserving converter errors."""
        if self.full_export_proc is None:
            return
        self.full_export_buffer += bytes(
            self.full_export_proc.readAllStandardOutput()).decode(
                'utf-8', errors='replace')
        while '\n' in self.full_export_buffer:
            line, self.full_export_buffer = self.full_export_buffer.split('\n', 1)
            if line.startswith(EVENT_PREFIX):
                kind = None
                try:
                    event = json.loads(line[len(EVENT_PREFIX):])
                    kind = event.get('event')
                    if kind == 'export_started':
                        self.full_export_total_seconds = max(
                            0.0, float(event.get('duration_seconds', 0)))
                    elif kind == 'export_progress':
                        percent = max(0, min(99, int(event['percent'])))
                        self.full_export_percent = max(self.full_export_percent, percent)
                        self.full_export_encoded_seconds = max(
                            self.full_export_encoded_seconds,
                            float(event['encoded_seconds']))
                        self.full_export_total_seconds = max(
                            self.full_export_total_seconds,
                            float(event['duration_seconds']))
                        self.full_export_speed = event.get('speed')
                        self.full_export_progress.setValue(self.full_export_percent)
                    elif kind == 'export_done':
                        self.full_export_confirmed_path = Path(event['path'])
                        self.full_export_progress_label.setText(
                            'Encoded; final M4B validation complete. Finishing…')
                except (ValueError, KeyError, TypeError, OverflowError, AttributeError):
                    self.write_log('Complete export: invalid progress event ignored')
                if kind != 'export_done':
                    self.update_full_export_progress_display()
            elif line.strip():
                self.write_log(line.strip())

    def complete_export_error(self, error):
        """Report process errors, including a child that never started."""
        proc = self.full_export_proc
        if proc is None:
            return
        self.statusBar().showMessage('Complete M4B export encountered a process error')
        self.write_log('Complete export process error: ' + proc.errorString())
        if error == QProcess.FailedToStart:
            self.full_export_ui_timer.stop()
            self.full_export_started_at = None
            self.full_export_status_progress.hide()
            self.full_export_progress_label.setText(
                'Export could not start: ' + proc.errorString())
            self.full_export_proc = None
            self.full_export_target = None
            proc.deleteLater()
            if self.stack.currentIndex() == 9:
                self.integrity_refresh()
                self.integrity_export_check.setText(self.full_export_progress_label.text())

    def complete_export_finished(self, exit_code, exit_status):
        """Finalize progress only after the verified complete M4B appears."""
        proc = self.full_export_proc
        if proc is None:
            return
        self.read_complete_export_output()
        if self.full_export_buffer.strip():
            self.write_log(self.full_export_buffer.strip())
        self.full_export_buffer = ''
        self.full_export_ui_timer.stop()
        target = self.full_export_target
        good = (exit_code == 0 and exit_status == QProcess.NormalExit
                and target is not None and target == self.full_export_confirmed_path
                and target.is_file())
        elapsed = (max(0, time.monotonic() - self.full_export_started_at)
                   if self.full_export_started_at is not None else 0)
        if good:
            self.full_export_percent = 100
            self.full_export_progress.setValue(100)
            self.full_export_progress_label.setText(
                f'Complete (100%) · {fmt_seconds(elapsed)} elapsed · '
                f'{target.name}')
            self.statusBar().showMessage(f'Complete audiobook ready: {target}')
            self.write_log(f'Complete M4B saved: {target}')
        else:
            self.full_export_progress_label.setText(
                f'Export failed at {self.full_export_percent}% after '
                f'{fmt_seconds(elapsed)}. Original chapter WAVs and M4B parts were preserved.')
            self.statusBar().showMessage('Complete audiobook export failed; original parts were preserved')
            self.write_log(f'Complete M4B export failed (exit code {exit_code}); see logs in Queue.')
            QMessageBox.warning(self, 'Complete export failed',
                'The complete audiobook could not be exported.\n'
                'Your chapter WAVs and existing M4B parts are unchanged.\n'
                'Open Queue to inspect the converter log.')
        self.full_export_started_at = None
        self.full_export_status_progress.hide()
        self.full_export_proc = None
        self.full_export_target = None
        proc.deleteLater()
        self.refresh_review()
        if self.stack.currentIndex() == 9:
            self.integrity_refresh()
            if target and self.integrity_last_folder == target.parent:
                self.integrity_export_check.setText(
                    f'Verified M4B: {target.name} · audio stream, chapter markers and duration passed.'
                    if good else 'Complete export failed. See the Queue log for details.')


    def selected_export_path(self):
        """Return the export path selected in the review table."""
        row = self.export_table.currentRow()
        obj = self.export_table.item(row, 0) if row >= 0 else None
        return Path(obj.data(Qt.UserRole)) if obj is not None else None

    def play_selected_export(self, *_):
        """Play the selected completed audiobook part."""
        path = self.selected_export_path()
        if path is not None and path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QMessageBox.information(self, 'M4B not available', 'Select an exported M4B that exists on disk.')

    def open_selected_export_folder(self):
        """Open the containing folder for the selected M4B."""
        path = self.selected_export_path()
        if path is not None and path.parent.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
        else:
            QMessageBox.information(self, 'Output folder unavailable', 'Select a completed export.')

    def play_selected_chapter(self):
        """Play a chapter WAV in the default desktop application."""
        row = self.review_table.currentRow()
        obj = self.review_table.item(row, 0) if row >= 0 else None
        if obj is None:
            return
        path = Path(obj.data(Qt.UserRole))
        if path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QMessageBox.information(self, 'Audio not available', 'The chapter WAV is not on disk.')

    def open_current_folder(self):
        """Open the current review book’s output folder."""
        book_id = self.review_selected_book_id()
        if book_id is None:
            return
        book = self.store.book(book_id)
        self.converter = self.converter or load_converter()
        row = self.review_table.currentRow()
        obj = self.review_table.item(row, 0) if row >= 0 else None
        wav = Path(obj.data(Qt.UserRole)) if obj is not None else None
        folder = (wav.parent.parent if wav is not None and wav.is_file()
                  and wav.parent.name == 'chapters'
                  else self.converter.book_folder(Path(book['path'])))
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def completed_jobs_for_editor(self, book_id, folder):
        """Include saved receipts after completed rows are cleared from the queue.

        Only exports belonging to this narrator and acting-mode folder can be
        re-encoded when its chapter WAV changes.
        """
        folder = Path(folder).resolve()
        result = {}
        for record in list(self.store.jobs()) + list(self.store.completed_parts(book_id)):
            job = dict(record)
            if job['book_id'] != book_id:
                continue
            if job.get('status', 'complete') != 'complete':
                continue
            raw = job.get('output_path')
            if not raw:
                continue
            path = Path(raw).resolve()
            if path.parent != folder or not path.is_file():
                continue
            job['output_name'] = job.get('output_name') or path.stem
            job['status'] = 'complete'
            result[str(path)] = job
        return list(result.values())

    def open_chunk_editor(self):
        """Open chunk-level take review for the selected completed chapter."""
        existing = getattr(self, 'editor_dialog', None)
        if self.proc is not None:
            QMessageBox.information(self, 'Conversion in progress',
                'Finish or pause the current conversion before editing chapter WAVs. '
                'This prevents overwriting audio that is still being generated.')
            return
        row = self.review_table.currentRow()
        record = self.review_table.item(row, 0) if row >= 0 else None
        if record is None:
            QMessageBox.information(self, 'Select a chapter', 'Choose a chapter from Review audio first.')
            return
        path = Path(str(record.data(Qt.UserRole)))
        if not path.is_file() or path.parent.name != 'chapters':
            QMessageBox.information(self, 'Audio not available',
                'Finish generating a chapter WAV before opening its chunk editor.')
            return
        book_id = self.review_selected_book_id()
        book = self.store.book(book_id)
        if not book:
            return
        folder = path.parent.parent
        chapter = int(path.stem)
        if existing is not None and existing.isVisible():
            if existing.folder.resolve() == folder.resolve() and existing.chapter == chapter:
                existing.raise_()
                existing.activateWindow()
                return
            if existing.proc is not None:
                QMessageBox.information(self, 'Chunk editor busy',
                    'Finish the current chapter edit before opening a different chapter.')
                return
            existing.close()
        manifest_path = folder / 'manifest.json'
        try:
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            self.error('No chapter manifest found', exc)
            return
        voice = manifest.get('voice_path')
        jobs = self.completed_jobs_for_editor(book_id, folder)
        self.editor_dialog = ChunkEditor(book['path'], folder, chapter, voice, jobs, self)
        if getattr(self, 'reader_active_identity', None) is not None:
            self.reader_save_progress()
            self.reader_pause_for_transition()
        self.editor_dialog.finished.connect(
            lambda _result: (self.refresh_review(), self.reader_after_editor(folder, chapter)))
        self.editor_dialog.show()

    def invalidate_cache_preview(self, *_):
        """Never reuse a preview if scope or age changed in the GUI."""
        self.cache_preview_id = None
        self.cache_preview_report = None
        self.cache_delete_button.setEnabled(False)

    def cache_manager_can_start(self):
        if self.proc is not None or self.quality_proc is not None or (
                self.full_export_proc is not None or self.model_proc is not None
                or self.archive_proc is not None or getattr(self, 'cache_process', None) is not None):
            QMessageBox.information(self, 'AudiobookAI busy',
                'Finish current audiobook generation, archive, quality scan, '
                'model download or cache operation before starting the cache manager.')
            return False
        editor = getattr(self, 'editor_dialog', None)
        if editor is not None and editor.isVisible():
            QMessageBox.information(self, 'Audio editor open',
                'Close the chunk editor before auditing or deleting cache files.')
            return False
        if headless_runner_active() or cache_manager_busy():
            QMessageBox.information(self, 'Cache in use',
                'Finish the external converter or cache operation before continuing.')
            return False
        ready = self.refresh_cache_location()
        if not ready.ready or not CACHE_DIR.is_dir():
            QMessageBox.warning(self, 'SSD unavailable', ready.detail)
            return False
        return True

    def start_cache_worker(self, action, *, token=None):
        """QProcess isolates the large index scan and safe deletion from Qt."""
        self.cache_worker_action = action
        self.cache_worker_result = None
        self.cache_worker_error = ''
        self.cache_worker_buffer = ''
        self.cache_process = QProcess(self)
        proc = self.cache_process
        proc.setProgram(sys.executable)
        args = ['-u', str(SCRIPTS / 'audiobookai_cache_manager.py'), action]
        if action == 'scan':
            args.extend(['--scope', str(self.cleanup_scope.currentData()),
                         '--days', str(self.cleanup_age.currentData())])
        else:
            args.extend(['--token', str(token)])
        proc.setArguments(args)
        proc.setWorkingDirectory(str(ROOT))
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(self.cache_worker_output)
        proc.finished.connect(self.cache_worker_finished)
        proc.errorOccurred.connect(self.cache_worker_error_event)
        self.cache_scan_button.setEnabled(False)
        self.cache_delete_button.setEnabled(False)
        self.cache_stop_button.setEnabled(action == 'scan')
        self.cleanup_info.setText(
            'Auditing cache and checking chapter references (read-only)…'
            if action == 'scan' else
            'Revalidating every candidate and applying confirmed deletion…')
        proc.start()

    def preview_cache_cleanup(self):
        """Scan verified identities; unknown and indexed WAVs remain protected."""
        if not self.cache_manager_can_start():
            return
        self.invalidate_cache_preview()
        self.start_cache_worker('scan')

    def clean_cache(self):
        """Explicit two-stage approval; subprocess revalidates before deleting."""
        result = self.cache_preview_report
        if (not result or not self.cache_preview_id
            or self.cleanup_scope.currentData() != result['scope']
            or self.cleanup_age.currentData() != result['age_days']):
            self.invalidate_cache_preview()
            self.cleanup_info.setText('Preview expired or filter changed. Run a new audit.')
            return
        if not self.cache_manager_can_start():
            return
        number, size = result['candidate_files'], result['candidate_bytes']
        if not number:
            return
        warning = (
            f'Permanently delete {number:,} VERIFIED, UNREFERENCED WAV files '
            f'({fmt_size(size)})?\n\n'
            f'Cache folder: {result["cache"]}\n\n'
            f'Scope: {result["scope_description"]}. '
            f'Minimum age: {result["age_days"]} days.\n\n'
            'These are no longer referenced by SAVED chunk indexes but could '
            'still be useful in future conversions or chapter rebuilding. '
            'All candidates will be reverified; changes cancel cleanup.\n\n'
            'Unknown recordings, indexed speech, exports, edited takes, '
            'voice samples and your SSD cache symlink are excluded. '
            'Deletion is permanent and cannot be undone.')
        answer = QMessageBox.warning(
            self, 'Confirm verified raw cache deletion', warning,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        self.start_cache_worker('delete', token=self.cache_preview_id)

    def cache_worker_output(self):
        if self.cache_process is None:
            return
        self.cache_worker_buffer += bytes(
            self.cache_process.readAllStandardOutput()).decode('utf-8', 'replace')
        while '\n' in self.cache_worker_buffer:
            line, self.cache_worker_buffer = self.cache_worker_buffer.split('\n', 1)
            if not line.startswith(CACHE_EVENT_PREFIX):
                continue
            try:
                payload = json.loads(line[len(CACHE_EVENT_PREFIX):])
                kind = payload.get('kind')
                if kind == 'complete':
                    self.cache_worker_result = payload.get('result')
                elif kind == 'error':
                    self.cache_worker_error = str(payload.get('error','Unknown error'))[:420]
                else:
                    self.cleanup_info.setText(str(payload.get('message','Auditing…'))[:200])
            except (ValueError, TypeError):
                self.cache_worker_error = 'Invalid cache-worker response.'

    def cache_worker_error_event(self, _error):
        if self.cache_process is not None:
            self.cache_worker_error = 'Unable to start cache worker: ' + self.cache_process.errorString()
            if _error == QProcess.FailedToStart:
                self.cache_worker_finished(1, QProcess.CrashExit)

    def cache_worker_finished(self, exit_code, exit_status):
        if self.cache_process is None:
            return
        self.cache_worker_output()
        action = self.cache_worker_action
        p = self.cache_process
        self.cache_process = None
        self.cache_worker_action = None
        self.cache_scan_button.setEnabled(True)
        self.cache_stop_button.setEnabled(False)
        success = (exit_code == 0 and exit_status == QProcess.NormalExit
                   and self.cache_worker_result is not None)
        p.deleteLater()
        if not success:
            self.invalidate_cache_preview()
            self.cleanup_info.setText(
                'Cache operation stopped or failed. If a confirmed deletion was '
                'interrupted, some eligible WAVs may already be gone; run a NEW '
                'audit to verify the current state. ' +
                (self.cache_worker_error or 'No completed result.'))
            return
        result = self.cache_worker_result
        if action == 'scan':
            self.cache_preview_report = result
            self.cache_preview_id = result['id']
            self.cache_delete_button.setEnabled(result['candidate_files'] > 0)
            protected = result['categories']['protected_index']
            unidentified = result['categories']['unknown']
            self.cleanup_info.setText(
                f"Cache at {result['cache']}: {result['total_files']:,} WAVs ({fmt_size(result['total_bytes'])}). "
                f"Indexed and protected: {protected['files']:,}; "
                f"unidentified and protected: {unidentified['files']:,}. "
                f"Verifiable unreferenced candidates under selected policy: "
                f"{result['candidate_files']:,} ({fmt_size(result['candidate_bytes'])}). "
                'Nothing has been deleted.')
            profiles = result.get('profiles', [])
            self.cache_profiles.setRowCount(len(profiles))
            for r, entry in enumerate(profiles):
                for c, value in enumerate(
                        (entry['name'], f"{entry['files']:,}",fmt_size(entry['bytes']))):
                    self.cache_profiles.setItem(r, c, item(value))
        else:
            self.invalidate_cache_preview()
            self.space_info.setText('Cache changed. Calculate cache to refresh the size.')
            self.cleanup_info.setText(
                f"Verified cleanup complete: {result['deleted_files']:,} "
                f"hash WAVs ({fmt_size(result['deleted_bytes'])}) removed. "
                'Finished M4Bs, chapter WAVs, saved metadata and unknown files preserved. '
                'Audit again for updated figures.')

    def stop_cache_audit(self):
        if self.cache_process is not None and self.cache_worker_action == 'scan':
            self.cache_process.kill()

    def refresh_settings(self):
        """Update settings summaries to reflect current on-disk state."""
        self.update_mysql_status()
        self.refresh_cache_location()

    def refresh_cache_location(self):
        """Show the current storage target and retain the configured link as a hint."""
        report = cache_preflight(CACHE_DIR)
        target = report.cache_path if report.ready else None
        self.cache_location.setText(str(target) if target else report.detail)
        self.cache_location.setToolTip(f'Configured path: {CACHE_DIR}')
        if not target:
            self.space_info.setText(f'Cache unavailable. {report.detail}')
        elif target != getattr(self, '_displayed_cache_path', None):
            self.space_info.setText('Cache size: not yet calculated')
        self._displayed_cache_path = target
        return report

    def calculate_cache_size(self):
        """Measure the raw narration cache size without deleting files."""
        report = self.refresh_cache_location()
        if not report.ready:
            return
        try:
            folder = report.cache_path
            size = size_on_disk(folder)
            self.space_info.setText(f'Raw chunk cache: {fmt_size(size)} · Stored in {folder}')
        except Exception as exc:
            self.error('Unable to calculate cache size', exc)

    def open_cache_folder(self):
        """Show available raw WAV cache without replacing missing SSD links."""
        report = self.refresh_cache_location()
        if not report.ready:
            QMessageBox.warning(self, 'Cache drive unavailable', report.detail)
            return
        try:
            if not CACHE_DIR.is_symlink():
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
            folder = CACHE_DIR.resolve(strict=True)
            if folder != report.cache_path or not folder.is_dir():
                raise RuntimeError('Cache location changed. Check storage again.')
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        except (OSError, RuntimeError) as exc:
            self.error('Unable to open cache folder', exc)

    def closeEvent(self, event):
        """Remember window state and ask for a safe shutdown if generation is active."""
        if getattr(self, 'cache_process', None) is not None:
            QMessageBox.information(self, 'Cache Manager is busy',
                'Stop the audit or finish confirmed cleanup before closing Studio.')
            event.ignore()
            return
        if self.quality_proc is not None:
            QMessageBox.information(self, 'Quality scan running',
                'Stop the quality scan before closing AudiobookAI.')
            event.ignore()
            return
        editor = getattr(self, 'editor_dialog', None)
        if editor is not None and editor.isVisible() and editor.proc is not None:
            QMessageBox.information(self, 'Audio editor busy',
                'Finish the chunk editing operation before closing AudiobookAI.')
            event.ignore()
            return
        if self.archive_proc is not None:
            QMessageBox.information(self, 'Archive export in progress',
                'Finish the archival M4B export before closing AudiobookAI.')
            event.ignore()
            return
        if self.model_proc is not None:
            QMessageBox.information(self, 'Model maintenance in progress',
                'Finish checking or downloading Chatterbox models before closing Studio.')
            event.ignore()
            return
        if self.full_export_proc is not None:
            QMessageBox.information(self, 'Complete audiobook export in progress',
                'Finish exporting the complete M4B before closing AudiobookAI.')
            event.ignore()
            return
        if self.proc is not None:
            QMessageBox.information(self, 'Conversion in progress',
                'Stop the current conversion first, then close the application. All completed cached chunks will remain.')
            event.ignore()
        else:
            self.clear_storage_wait()
            self.reader_save_progress()
            self.prefs.setValue('geometry', self.saveGeometry())
            self.prefs.setValue('batch_size', self.batch_size.value())
            self.prefs.setValue('split_parts', self.split_parts.isChecked())
            self.prefs.setValue('autorun', self.autorun.isChecked())
            if self.mobile_http is not None:
                self.mobile_http.stop()
                self.mobile_http = None
            self.mobile_timer.stop()
            self.queue_watchdog.stop()
            self.ntfy_timer.stop()
            if self.mysql_mirror:
                self.mysql_mirror.disconnect()
            self.store.close()
            event.accept()


STYLE = '''
QFrame#sidebar { background-color: palette(alternate-base); border-right: 1px solid palette(mid); }
QPushButton#navButton { text-align: left; padding: 11px 15px; border-radius: 7px; border: 0; }
QPushButton#navButton:checked { background: palette(highlight); color: palette(highlighted-text); font-weight: 600; }
QPushButton#navButton:hover:!checked { background: palette(midlight); }
QLabel#muted { color: %%MUTED_COLOR%%; }
QTableWidget { gridline-color: palette(midlight); }
QTableWidget::item { padding: 5px; }
QPushButton { padding: 6px 10px; }
QProgressBar { text-align: center; min-height: 17px; border-radius: 4px; }
'''


def main():
    """Construct the Qt application and run its event loop."""
    app = QApplication(sys.argv)
    app.setApplicationName('AudiobookAI Studio')
    if headless_runner_active():
        QMessageBox.warning(None, 'Headless audiobook conversion running',
            'An audiobook job is running without Qt. Do not open Studio until it finishes; '
            'opening the queue could mislabel its running job as interrupted.\n\n'
            'Check progress in your headless terminal or saved diagnostic log.')
        return 2
    # `palette(mid)` is nearly invisible on some KDE dark themes. Mix the
    # foreground with the window color for accessible secondary text.
    # Hold the singleton lock before Store() performs startup recovery.
    # Opening a second Studio must not rewrite a running job's status.
    lock_path = ROOT / 'output' / '.studio_instance.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    gui_lock = lock_path.open('a+')
    try:
        fcntl.flock(gui_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        gui_lock.close()
        QMessageBox.warning(None, 'AudiobookAI already running',
            'Another Studio instance owns the queue. Switch to its window '
            'instead of starting a second instance.')
        return 2
    from audiobookai_headless import active_converter_pids
    if active_converter_pids():
        gui_lock.close()
        QMessageBox.warning(None, 'Converter already active',
            'An external converter is running. Wait until it finishes '
            'before opening Studio; its queue state must stay unchanged.')
        return 2
    foreground = app.palette().color(QPalette.WindowText)
    background = app.palette().color(QPalette.Window)
    muted = [round(getattr(foreground, c)() * .80 + getattr(background, c)() * .20)
             for c in ('red', 'green', 'blue')]
    app.setStyleSheet(STYLE.replace('%%MUTED_COLOR%%', '#%02x%02x%02x' % tuple(muted)))
    window = Studio()
    window.show()
    if len(sys.argv) > 1:
        path = Path(sys.argv[1]).expanduser()
        if path.is_file() and path.suffix.lower() == '.epub':
            QTimer.singleShot(0, lambda: window.import_book(path))
    result = app.exec()
    fcntl.flock(gui_lock, fcntl.LOCK_UN)
    gui_lock.close()
    return result


if __name__ == '__main__':
    sys.exit(main())
