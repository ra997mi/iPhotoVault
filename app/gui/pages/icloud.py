"""iCloud: browse the selected account's iCloud library (look only).

All iCloud work runs on background threads; one lock keeps library calls one at a time.
Thumbnails live in memory only. Nothing here downloads into the backup or counts as backed up.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict

import shiboken6
from PySide6.QtCore import (QAbstractListModel, QEvent, QModelIndex, QObject, QRunnable, Qt,
                            QThreadPool, QUrl, Signal)
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton,
                               QSlider, QVBoxLayout, QWidget)

from app.gui.thumbnails import placeholder
from app.gui.tiles import SizeSlider, make_grid
from app.gui.widgets import Page, human_bytes, label, primary
from app.icloud.viewer import MAX_THUMB, ICloudLibrary, SessionExpired, ViewerBusy
from app.services.badges import BackupIndex

log = logging.getLogger(__name__)
LIBRARY_FACTORY = ICloudLibrary     # tests swap in a fake library
PAGE_SIZE = 100
THUMB_CACHE = 500
TILE = 150


class _Signals(QObject):
    done = Signal(int, object, object)      # generation, callback, result
    failed = Signal(int, object, object)    # generation, error callback, exception


class _Job(QRunnable):
    def __init__(self, fn, signals, generation, on_done, on_error) -> None:
        super().__init__()
        self.fn, self.signals, self.generation = fn, signals, generation
        self.on_done, self.on_error = on_done, on_error

    def run(self) -> None:
        try:
            result = self.fn()
        except Exception as exc:   # reported to the page, never raised in a pool thread
            self.signals.failed.emit(self.generation, self.on_error, exc)
        else:
            self.signals.done.emit(self.generation, self.on_done, result)


MIN_VISIBLE = 40          # "only items not in backup": look further until this many are found
MAX_AUTO_PAGES = 20


class CloudModel(QAbstractListModel):
    def __init__(self, page) -> None:
        super().__init__()
        self.page = page
        self.items: list = []
        self.total = 0
        self.loading = False
        self.index_ = BackupIndex(set())

    def reset(self, total: int = 0) -> None:
        self.beginResetModel()
        self.items, self.total, self.loading = [], total, False
        self.endResetModel()

    def add(self, items: list) -> None:
        if items:
            start = len(self.items)
            self.beginInsertRows(QModelIndex(), start, start + len(items) - 1)
            self.items.extend(items)
            self.endInsertRows()
        self.loading = False

    def item(self, row: int):
        return self.items[row]

    def in_backup(self, row: int) -> bool:
        return self.index_.has(self.items[row])

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.items)

    def canFetchMore(self, parent=QModelIndex()) -> bool:
        return not parent.isValid() and not self.loading and len(self.items) < self.total

    def fetchMore(self, parent=QModelIndex()) -> None:
        if self.canFetchMore(parent):
            self.loading = True
            self.page.load_page(len(self.items))

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        it = self.items[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return it.filename
        if role == Qt.ItemDataRole.DecorationRole:
            return self.page.thumb(it)
        if role == Qt.ItemDataRole.ToolTipRole:
            when = it.created.strftime("%d %b %Y") if it.created else ""
            return f"{it.filename}\n{when}  {human_bytes(it.size)}"
        if role == Qt.ItemDataRole.UserRole:
            return it
        return None


def clock(ms: int) -> str:
    s = max(int(ms), 0) // 1000
    return f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60}:{s % 60:02}"


class CloudItemDialog(QDialog):
    """One item: its preview and details. A video plays here, streamed from iCloud (Apple's
    H.264 copy); nothing is saved. The signed link is never shown or logged."""

    def __init__(self, page, item, album=None, row=-1) -> None:
        super().__init__(page)
        self.page, self.item, self.album, self.row = page, item, album, row
        self.player = self.video = self.audio = None
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(item.filename)
        self.resize(900, 700)
        lay = QVBoxLayout(self)
        self.image = QLabel("Loading preview…")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumSize(400, 300)
        lay.addWidget(self.image, 1)
        when = item.created.strftime("%d %b %Y, %H:%M") if item.created else "unknown date"
        found = "Found in your backup" if page.model.index_.has(item) else "Not found in your backup"
        lines = [f"<b>{item.filename}</b>", f"{when} · {human_bytes(item.size)} · "
                 f"{item.width} × {item.height}", found]
        self.details = QLabel("<br>".join(lines))
        self.details.setWordWrap(True)
        self._build_player_row(lay)
        lay.addWidget(self.details)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)
        self._pm: QPixmap | None = None
        page.run(lambda: page.library.fetch(item.medium_url) if item.medium_url else b"",
                 self._show, self._show_failed)

    # ------------------------------------------------------------- video
    def _build_player_row(self, lay) -> None:
        self.play_button = primary(QPushButton("▶  Play video"))
        self.play_button.clicked.connect(self.play)
        self.play_pause = QPushButton("Pause")
        self.play_pause.clicked.connect(self._toggle)
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.sliderMoved.connect(lambda ms: self.player and self.player.setPosition(ms))
        self.time_label = QLabel("0:00 / 0:00")
        self.mute = QPushButton("Mute")
        self.mute.setCheckable(True)
        self.mute.toggled.connect(self._set_muted)
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(80)
        self.volume.setFixedWidth(90)
        self.volume.valueChanged.connect(lambda v: self.audio and self.audio.setVolume(v / 100))
        self.controls = QWidget()
        row = QHBoxLayout(self.controls)
        row.setContentsMargins(0, 0, 0, 0)
        for w in (self.play_pause, self.seek, self.time_label, self.mute, self.volume):
            row.addWidget(w, 1 if w is self.seek else 0)
        self.controls.hide()
        self.message = QLabel("")
        self.message.setWordWrap(True)
        self.retry_button = QPushButton("Try again")
        self.retry_button.clicked.connect(self._retry)
        self.trouble = QWidget()
        t = QHBoxLayout(self.trouble)
        t.setContentsMargins(0, 0, 0, 0)
        t.addWidget(self.message, 1)
        t.addWidget(self.retry_button)
        self.trouble.hide()
        top = QHBoxLayout()
        top.addWidget(self.play_button)
        top.addStretch(1)
        lay.addLayout(top)
        lay.addWidget(self.controls)
        lay.addWidget(self.trouble)
        self.play_button.setVisible(self.item.kind == "video")

    def play(self) -> None:
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PySide6.QtMultimediaWidgets import QVideoWidget
        except ImportError:
            self._trouble("Video playback is not available in this copy of iPhotoVault.", retry=False)
            return
        if self.player is None:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.audio.setVolume(self.volume.value() / 100)
            self.player.setAudioOutput(self.audio)
            self.video = QVideoWidget(self)
            self.video.setMinimumSize(400, 300)
            self.player.setVideoOutput(self.video)
            self.layout().replaceWidget(self.image, self.video)
            self.image.hide()
            self.video.show()
            self.player.durationChanged.connect(lambda ms: (self.seek.setRange(0, ms), self._tick()))
            self.player.positionChanged.connect(self._position)
            self.player.playbackStateChanged.connect(self._state)
            self.player.errorOccurred.connect(self._error)
        self.play_button.hide()
        self.trouble.hide()
        self.controls.show()
        self.player.setSource(QUrl(self.item.video_url))
        self.player.play()

    def _toggle(self) -> None:
        from PySide6.QtMultimedia import QMediaPlayer
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _set_muted(self, muted: bool) -> None:
        self.mute.setText("Unmute" if muted else "Mute")
        if self.audio is not None:
            self.audio.setMuted(muted)

    def _state(self, state) -> None:
        from PySide6.QtMultimedia import QMediaPlayer
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_pause.setText("Pause" if playing else "Play")

    def _position(self, ms: int) -> None:
        if not self.seek.isSliderDown():
            self.seek.setValue(ms)
        self._tick()

    def _tick(self) -> None:
        self.time_label.setText(f"{clock(self.player.position())} / {clock(self.player.duration())}")

    def _error(self, error, _text) -> None:
        # Qt's text can contain the signed link: never shown or logged.
        log.info("A video could not be played (%s)", getattr(error, "name", error))
        self._trouble("The video could not be played. Check your internet connection, then try "
                      "again.", retry=True)

    def _trouble(self, text: str, *, retry: bool) -> None:
        self.message.setText(text)
        self.retry_button.setVisible(retry)
        self.trouble.show()

    def _retry(self) -> None:
        """Signed links expire: read the item again from iCloud for a fresh one."""
        self.retry_button.setEnabled(False)
        self.message.setText("Getting a fresh link from iCloud…")
        lib, album, row, item_id = self.page.library, self.album, self.row, self.item.id
        self.page.run(lambda: lib.fresh_item(album, row, item_id), self._fresh,
                      lambda exc: self._fresh(None, failed=True))

    def _fresh(self, item, failed: bool = False) -> None:
        if not self._alive():
            return
        self.retry_button.setEnabled(True)
        if item is None:
            self._trouble("iCloud could not be reached. Try again later." if failed else
                          "This video has moved in iCloud. Press Refresh on the iCloud page.",
                          retry=failed)
            return
        self.item = item
        self.play()

    def _stop(self) -> None:
        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl())

    def closeEvent(self, event) -> None:
        self._stop()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        self._stop()
        super().done(result)

    def _alive(self) -> bool:            # the preview may arrive after the window was closed
        return shiboken6.isValid(self) and shiboken6.isValid(self.image)

    def _show_failed(self, _exc) -> None:
        if self._alive():
            self.image.setText("The preview could not be loaded.")

    def _show(self, data: bytes) -> None:
        if not self._alive():
            return
        pm = QPixmap()
        if not data or not pm.loadFromData(data):
            self.image.setText("No preview available.")
            return
        self._pm = pm
        self._fit()

    def _fit(self) -> None:
        if self._pm is not None:
            self.image.setPixmap(self._pm.scaled(self.image.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                 Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()


class ICloudPage(Page):
    def __init__(self, win) -> None:
        super().__init__("iCloud", "Look through your iCloud library before backing up. "
                         "Nothing here is downloaded into the backup.", scroll=False)
        self.win = win
        self.library = None
        self.generation = 0
        self.started = False
        self._lib_lock = threading.Lock()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(4)
        self.signals = _Signals()
        self.signals.done.connect(self._done)
        self.signals.failed.connect(self._failed)
        self._thumbs: OrderedDict[str, QPixmap] = OrderedDict()
        self._pending: set[str] = set()
        self._failed_thumbs: set[str] = set()     # not fetched again until Refresh

        top = QHBoxLayout()
        self.album_box = QComboBox()
        self.album_box.setMinimumWidth(180)
        self.album_box.currentIndexChanged.connect(lambda _i: self._open_album())
        self.only_missing = QCheckBox("Show only items not in backup")
        self.only_missing.toggled.connect(self._filter_toggled)
        self._auto_pages = 0
        self._marker = self._signed_in_at = None
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.restart)
        self.status = label("", sub=True, wrap=False)
        for w in (self.album_box, self.only_missing, self.refresh_button):
            top.addWidget(w)
        self.view = make_grid(lambda: self.win.palette_, self._describe)
        self.size_slider = SizeSlider(self.view)
        top.addStretch(1)
        top.addWidget(self.status)
        top.addSpacing(8)
        top.addWidget(self.size_slider)
        self.content.addLayout(top)

        self.notice = QWidget()
        n = QHBoxLayout(self.notice)
        n.setContentsMargins(0, 0, 0, 0)
        self.notice_text = label("")
        self.sign_in_button = primary(QPushButton("Sign in…"))
        self.sign_in_button.clicked.connect(lambda: self.win.go("account"))
        self.retry_button = QPushButton("Try again")
        self.retry_button.clicked.connect(self.restart)
        n.addWidget(self.notice_text, 1)
        n.addWidget(self.sign_in_button)
        n.addWidget(self.retry_button)
        self.notice.hide()
        self.content.addWidget(self.notice)

        self.model = CloudModel(self)
        self.view.setModel(self.model)
        self.view.installEventFilter(self)
        self.view.doubleClicked.connect(lambda idx: self.open_item(idx.row()))
        self.content.addWidget(self.view, 1)

    def _describe(self, index) -> tuple[str, str | None, bool]:
        it = index.data(Qt.ItemDataRole.UserRole)
        return it.filename, ("▶" if it.kind == "video" else None), self.model.index_.has(it)

    # ------------------------------------------------------------- background work
    def run(self, fn, on_done, on_error=None) -> None:
        def locked():
            with self._lib_lock:
                return fn()
        self.pool.start(_Job(locked, self.signals, self.generation, on_done, on_error))

    def _done(self, generation, callback, result) -> None:
        if generation == self.generation and callback is not None:
            callback(result)

    def _failed(self, generation, callback, exc) -> None:
        if generation != self.generation:
            return
        if callback is not None:
            callback(exc)
        else:
            self._show_error(exc)

    def _show_error(self, exc) -> None:
        self.model.loading = False
        expired = isinstance(exc, SessionExpired)
        if expired:
            text = "The iCloud sign-in for this account has expired or is missing. Sign in again, then come back."
        elif isinstance(exc, ViewerBusy):
            text = str(exc)
        elif self.win.ctx.settings.advanced_data_protection:
            text = ("iCloud could not be read. Advanced Data Protection is on for this account: "
                    "Apple allows this only while \"Access iCloud Data on the Web\" is turned on "
                    "(iPhone: Settings > your name > iCloud).")
        else:
            text = f"iCloud could not be read right now ({type(exc).__name__}). Check your internet connection."
        self.notice_text.setText(text)
        self.sign_in_button.setVisible(expired)
        self.retry_button.setVisible(not expired)
        self.notice.show()
        self.status.setText("")

    # ------------------------------------------------------------- lifecycle
    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self.started or (self.notice.isVisibleTo(self) and self._sign_in_time() != self._signed_in_at):
            self.restart()          # also after signing in again on the Account page
        elif self.win.ctx.media.change_marker() != self._marker:
            self._read_backup()     # a backup ran meanwhile: new ticks
            self._apply_filter()
            self._show_count()
            self.view.viewport().update()

    def _sign_in_time(self) -> str | None:
        ctx = self.win.ctx
        row = ctx.accounts.get(ctx.account_id) if ctx.account_id is not None else None
        return row["last_authenticated"] if row and row["auth_status"] == "authenticated" else None

    def _read_backup(self) -> None:
        media = self.win.ctx.media
        self._marker = media.change_marker()
        self.model.index_ = BackupIndex.for_account(media)

    def account_changed(self) -> None:
        self.started = False
        self.generation += 1
        self.model.reset()
        self.album_box.blockSignals(True)
        self.album_box.clear()
        self.album_box.blockSignals(False)
        if self.isVisible():
            self.restart()

    def restart(self) -> None:
        self.started = True
        self.generation += 1
        self.notice.hide()
        self.model.reset()
        self._thumbs.clear()
        self._pending.clear()
        self._failed_thumbs.clear()
        self._signed_in_at = self._sign_in_time()
        self._read_backup()
        self.status.setText("Connecting to iCloud…")
        self.library = LIBRARY_FACTORY(self.win.ctx)
        lib = self.library

        def open_and_list():
            lib.open()
            return lib.albums()
        self.run(open_and_list, self._albums_ready)

    def _albums_ready(self, albums) -> None:
        current = self.album_box.currentData()
        self.album_box.blockSignals(True)
        self.album_box.clear()
        for key, name in albums:
            self.album_box.addItem("Hidden  🔒" if key == "hidden" else name, key)
        i = self.album_box.findData(current)
        self.album_box.setCurrentIndex(max(0, i))
        self.album_box.blockSignals(False)
        self._open_album()

    def _open_album(self) -> None:
        album = self.album_box.currentData()
        if album is None:
            return
        self.generation += 1
        self._pending.clear()             # replies for the old album are ignored by generation
        self.model.reset()
        self.model.loading = True
        self.status.setText("Loading…")
        lib = self.library
        self.run(lambda: (lib.count(album), lib.page(album, 0, PAGE_SIZE)), self._first_page)

    def _first_page(self, result) -> None:
        total, items = result
        self.model.reset(total)
        self._add(items)

    def load_page(self, offset: int) -> None:
        album, lib = self.album_box.currentData(), self.library
        self.status.setText("Loading…")
        self.run(lambda: lib.page(album, offset, PAGE_SIZE), self._add)

    def _add(self, items) -> None:
        self.model.add(items)
        self._apply_filter()
        if not self.model.loading:
            self._show_count()

    def _show_count(self) -> None:
        shown = len(self.model.items)
        found = sum(self.model.index_.has(i) for i in self.model.items)
        self.status.setText(f"{shown:,} of {self.model.total:,} shown · {found:,} found in backup")

    def _filter_toggled(self) -> None:
        self._auto_pages = 0
        self._apply_filter()

    def _apply_filter(self) -> None:
        hide = self.only_missing.isChecked()
        visible = 0
        for row in range(self.model.rowCount()):
            hidden = hide and self.model.in_backup(row)
            self.view.setRowHidden(row, hidden)
            visible += not hidden
        # The view asks for more only when it is scrolled, which an (almost) empty one cannot be.
        # Every page is a request to Apple, so this stops after a while; ticking again goes on.
        if hide and visible < MIN_VISIBLE and self._auto_pages < MAX_AUTO_PAGES \
                and self.model.canFetchMore():
            self._auto_pages += 1
            self.model.fetchMore()

    # ------------------------------------------------------------- thumbnails and view
    def thumb(self, item) -> QPixmap:
        pm = self._thumbs.get(item.id)
        if pm is not None:
            self._thumbs.move_to_end(item.id)
            return pm
        if item.id not in self._pending and item.id not in self._failed_thumbs and item.thumb_url:
            self._pending.add(item.id)
            lib, url, key = self.library, item.thumb_url, item.id
            self.pool.start(_Job(lambda: lib.fetch(url, MAX_THUMB), self.signals, self.generation,
                                 lambda data, k=key: self._thumb_ready(k, data),
                                 lambda exc, k=key: self._thumb_failed(k)))
        return placeholder(item.kind, TILE, self.win.palette_.name == "dark")

    def _thumb_ready(self, key: str, data: bytes) -> None:
        self._pending.discard(key)
        pm = QPixmap()
        if data and pm.loadFromData(data):
            self._thumbs[key] = pm
            while len(self._thumbs) > THUMB_CACHE:
                self._thumbs.popitem(last=False)
            self.view.viewport().update()
        else:
            self._failed_thumbs.add(key)

    def _thumb_failed(self, key: str) -> None:
        self._pending.discard(key)
        self._failed_thumbs.add(key)

    def eventFilter(self, obj, event) -> bool:
        if (obj is self.view and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and self.view.currentIndex().isValid()):
            self.open_item(self.view.currentIndex().row())
            return True
        return super().eventFilter(obj, event)

    def open_item(self, row: int) -> CloudItemDialog:
        dialog = CloudItemDialog(self, self.model.item(row), self.album_box.currentData(), row)
        dialog.show()
        return dialog
