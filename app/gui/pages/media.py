"""Photos, Videos and Albums: a local browser of the backed-up library."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QAbstractListModel, QDate, QEvent, QModelIndex, QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateEdit, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QPushButton, QScrollArea,
                               QSplitter, QToolButton, QVBoxLayout, QWidget)

from app.gui.tiles import HEADER_ROLE, SizeSlider, make_grid, month_title
from app.gui.widgets import (Card, Page, breakable, human_bytes, human_time, open_path,
                             show_in_folder, utc_midnight)
from app.storage.layout import is_hidden_path

PAGE_SIZE = 400
REFRESH_SECONDS = 2.0   # how often a visible page checks for newly backed-up items
TILE = 156               # placeholder size while a thumbnail is made

PHOTO_FILTERS = [("All photos", ("photo", "raw"), ()), ("HEIC / HEIF", ("photo",), (".heic", ".heif")),
                 ("JPEG", ("photo",), (".jpg", ".jpeg")), ("PNG", ("photo",), (".png",)),
                 ("TIFF", ("photo",), (".tif", ".tiff")), ("RAW / DNG", ("raw",), ()),
                 ("Edited versions", ("photo",), ()), ("Live Photo videos", ("live_photo_video",), ())]
VIDEO_FILTERS = [("All videos", ("video",), ()), ("MOV", ("video",), (".mov",)),
                 ("MP4", ("video",), (".mp4", ".m4v")), ("Live Photo videos", ("live_photo_video",), ())]


class MediaModel(QAbstractListModel):
    """Backed-up items, grouped by month: a heading row starts each month. `rows` holds the
    items only; `count()` and `index_of(n)` work on items, `rowCount()` on items + headings."""

    def __init__(self, win, parent=None) -> None:
        super().__init__(parent)
        self.win = win
        self.rows: list = []
        self.entries: list[int | str] = []    # an item's position in `rows`, or a heading
        self._pos: list[int] = []             # item n -> its row in the view
        self.query: dict = {}
        self.exhausted = False
        win.thumbs.ready.connect(self._thumb_ready)
        self._index_by_sha: dict[str, int] = {}
        self.root = Path(".")

    def set_query(self, **query) -> None:
        self.requery(query, PAGE_SIZE)

    def requery(self, query: dict, limit: int) -> None:
        """Run the query again, loading the first `limit` rows at once."""
        self.beginResetModel()
        self.root = Path(self.win.ctx.settings.backup_folder or ".")
        self.query = query
        self.rows = []
        self.entries, self._pos = [], []
        self._index_by_sha = {}
        self.exhausted = False
        self.endResetModel()
        self._fetch(limit)

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.entries)

    def count(self) -> int:
        """How many items are loaded (headings not counted)."""
        return len(self.rows)

    def index_of(self, n: int) -> QModelIndex:
        """The view index of item `n`."""
        return self.index(self._pos[n])

    def flags(self, index):
        if index.isValid() and isinstance(self.entries[index.row()], str):
            return Qt.ItemFlag.ItemIsEnabled            # a heading: not selectable
        return super().flags(index)

    def canFetchMore(self, parent=QModelIndex()) -> bool:
        return not self.exhausted

    def fetchMore(self, parent=QModelIndex()) -> None:
        self._fetch(PAGE_SIZE)

    def _fetch(self, limit: int) -> None:
        more = self.win.ctx.media.search(**self.query, limit=limit, offset=len(self.rows))
        if len(more) < limit:
            self.exhausted = True
        if not more:
            return
        last = month_title(self.rows[-1]["capture_date"]) if self.rows else None
        new: list[int | str] = []
        for i, r in enumerate(more, start=len(self.rows)):
            month = month_title(r["capture_date"])
            if month != last:
                new.append(month)
                last = month
            new.append(i)
        start = len(self.entries)
        self.beginInsertRows(QModelIndex(), start, start + len(new) - 1)
        for k, e in enumerate(new, start=start):
            if isinstance(e, int):
                self._index_by_sha[more[e - len(self.rows)]["sha256"]] = k
                self._pos.append(k)
        self.entries.extend(new)
        self.rows.extend(more)
        self.endInsertRows()

    def path_of(self, row) -> Path:
        return self.root / row["local_path"].replace("\\", "/")

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        e = self.entries[index.row()]
        if isinstance(e, str):
            return e if role == Qt.ItemDataRole.DisplayRole else (True if role == HEADER_ROLE else None)
        r = self.rows[e]
        if role == HEADER_ROLE:
            return False
        if role == Qt.ItemDataRole.DisplayRole:
            return r["filename"]
        if role == Qt.ItemDataRole.DecorationRole:
            return self.win.thumbs.get(r["sha256"], self.path_of(r), r["media_type"],
                                       QSize(TILE, TILE))
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{r['filename']}\n{human_time(r['capture_date'], relative=False)}\n{human_bytes(r['file_size'])}"
        if role == Qt.ItemDataRole.UserRole:
            return r
        return None

    def _thumb_ready(self, sha: str) -> None:
        i = self._index_by_sha.get(sha)
        if i is not None:
            idx = self.index(i)
            self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])


BADGES = {"video": "▶", "live_photo_video": "◎"}


class MediaBrowser(QWidget):
    """Grid + filters + details. Reused by Photos, Videos and Albums."""

    def __init__(self, win, filters, album: str | None = None) -> None:
        super().__init__()
        self.win = win
        self.filters = filters
        self.album = album
        self.hidden: bool | None = None   # True: only items of iCloud's Hidden album
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search file names")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(170)
        self.kind = QComboBox()
        for name, _, _ in filters:
            self.kind.addItem(name)
        self.use_from = QCheckBox("From")
        self.date_from = QDateEdit(QDate.currentDate().addYears(-1))
        self.use_to = QCheckBox("To")
        self.date_to = QDateEdit(QDate.currentDate())
        for d in (self.date_from, self.date_to):
            d.setCalendarPopup(True)
            d.setDisplayFormat("dd MMM yyyy")
        self.sort = QComboBox()
        self.sort.addItems(["Newest first", "Oldest first"])
        self.count = QLabel("")
        self.count.setProperty("sub", True)
        for w in (self.search, self.kind, self.use_from, self.date_from, self.use_to, self.date_to,
                  self.sort):
            bar.addWidget(w)
        self.view = make_grid(lambda: win.palette_, self._describe, headers=True)
        self.size_slider = SizeSlider(self.view)
        bar.addStretch(1)
        bar.addWidget(self.count)
        bar.addSpacing(8)
        bar.addWidget(self.size_slider)
        lay.addLayout(bar)

        split = QSplitter()
        self.model = MediaModel(win, self)
        self.view.setModel(self.model)
        self.view.installEventFilter(self)
        grid = QWidget()
        g = QVBoxLayout(grid)
        g.setContentsMargins(0, 0, 0, 0)
        g.addWidget(self.view, 1)
        self.empty = QWidget()                 # shown instead of an empty grid
        e = QVBoxLayout(self.empty)
        e.addStretch(1)
        self.empty_text = QLabel("")
        self.empty_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_text.setWordWrap(True)
        self.empty_text.setProperty("sub", True)
        self.empty_button = QPushButton("")
        self.empty_button.clicked.connect(self._empty_action)
        e.addWidget(self.empty_text)
        e.addWidget(self.empty_button, 0, Qt.AlignmentFlag.AlignHCenter)
        e.addStretch(2)
        self.empty.hide()
        g.addWidget(self.empty, 1)
        split.addWidget(grid)
        self.find_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Find), self)
        self.find_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.find_shortcut.activated.connect(lambda: (self.search.setFocus(), self.search.selectAll()))

        side = Card()
        side.setMinimumWidth(280)
        side.setMaximumWidth(380)
        self.details = side
        head = QHBoxLayout()
        head.addWidget(QLabel("<b>Details</b>"))
        head.addStretch(1)
        self.close_details = QToolButton()
        self.close_details.setText("✕")
        self.close_details.setAutoRaise(True)
        self.close_details.setToolTip("Close (Esc)")
        self.close_details.clicked.connect(self.clear_selection)
        head.addWidget(self.close_details)
        side.body.addLayout(head)
        # Preview and facts scroll inside the card: unscrolled, their height (a long path
        # wraps over many lines) became the page's minimum and squashed the tabs above.
        self.details_scroll = QScrollArea()
        self.details_scroll.setWidgetResizable(True)
        self.details_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        facts = QWidget()
        facts.setObjectName("DetailsFacts")          # transparent: the card shows through
        self.details_scroll.viewport().setAutoFillBackground(False)
        body = QVBoxLayout(facts)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumHeight(220)
        body.addWidget(self.preview)
        info = QFormLayout()
        info.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.f_name, self.f_type, self.f_size, self.f_res = QLabel(), QLabel(), QLabel(), QLabel()
        self.f_date, self.f_path, self.f_albums, self.f_hash = QLabel(), QLabel(), QLabel(), QLabel()
        self.f_hidden = QLabel()
        for lbl in (self.f_name, self.f_path, self.f_albums, self.f_hash):
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        for title, w in (("Original filename", self.f_name), ("Type", self.f_type),
                         ("File size", self.f_size), ("Resolution", self.f_res),
                         ("Captured", self.f_date), ("Location", self.f_path),
                         ("Albums", self.f_albums), ("Hidden in iCloud", self.f_hidden),
                         ("SHA-256", self.f_hash)):
            info.addRow(title, w)
        body.addLayout(info)
        body.addStretch(1)
        self.details_scroll.setWidget(facts)
        side.body.addWidget(self.details_scroll, 1)
        buttons = QHBoxLayout()            # stays in view below the scrolling facts
        self.b_open = QPushButton("Open")
        self.b_folder = QPushButton("Show in folder")
        buttons.addWidget(self.b_open)
        buttons.addWidget(self.b_folder)
        side.body.addLayout(buttons)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        lay.addWidget(split, 1)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(300)
        self._debounce.timeout.connect(self.reload)
        self.search.textChanged.connect(lambda: self._debounce.start())
        for sig in (self.kind.currentIndexChanged, self.sort.currentIndexChanged,
                    self.use_from.toggled, self.use_to.toggled, self.date_from.dateChanged,
                    self.date_to.dateChanged):
            sig.connect(lambda *_: self._debounce.start())
        self.view.selectionModel().currentChanged.connect(self._show_details)
        self.view.doubleClicked.connect(self._double_clicked)
        self.b_open.clicked.connect(self._open)
        self.b_folder.clicked.connect(self._reveal)
        self._current = None
        self._marker = None
        self._show_details(QModelIndex())

    def set_album(self, album: str | None, *, hidden: bool | None = None) -> None:
        self.album = album
        self.hidden = hidden
        self.reload()

    def refresh_if_changed(self) -> bool:
        """Reload when items were backed up since the last load, keeping the selected item
        and the scroll position. Returns True when it reloaded."""
        try:
            marker = self.win.ctx.media.change_marker()
        except Exception:   # database closed: the application is shutting down
            return False
        if marker == self._marker or not self.model.query:
            return False
        self._marker = marker
        current = self._current["id"] if self._current else None
        scroll = self.view.verticalScrollBar().value()
        self.model.requery(self.model.query, max(PAGE_SIZE, len(self.model.rows)))
        if current is not None:
            for i, r in enumerate(self.model.rows):
                if r["id"] == current:
                    self.view.setCurrentIndex(self.model.index_of(i))
                    break
        self.view.verticalScrollBar().setValue(scroll)
        self._show_count()
        return True

    def _show_count(self) -> None:
        n = self.model.count()
        more = "+" if not self.model.exhausted else ""
        self.count.setText(f"{n:,}{more} item{'' if n == 1 and not more else 's'}")
        self._update_empty()

    def _filtered(self) -> bool:
        return bool(self.search.text().strip() or self.kind.currentIndex() or
                    self.use_from.isChecked() or self.use_to.isChecked())

    def _update_empty(self) -> None:
        empty = self.model.count() == 0
        self.view.setVisible(not empty)
        self.empty.setVisible(empty)
        if not empty:
            return
        noun = self.filters[0][0].split()[-1]          # "photos" or "videos"
        if self._filtered():
            text, button = "Nothing matches these filters.", "Clear filters"
        elif self.album is not None or self.hidden:
            text, button = "Nothing from this album is backed up yet.", ""
        else:
            text = f"No {noun} backed up yet. They appear here as soon as a backup brings them in."
            button = "Back up now"
        self.empty_text.setText(text)
        self.empty_button.setText(button)
        self.empty_button.setVisible(bool(button))

    def _empty_action(self) -> None:
        if self.empty_button.text() == "Clear filters":
            for w in (self.search, self.kind, self.use_from, self.use_to):
                w.blockSignals(True)
            self.search.clear()
            self.kind.setCurrentIndex(0)
            self.use_from.setChecked(False)
            self.use_to.setChecked(False)
            for w in (self.search, self.kind, self.use_from, self.use_to):
                w.blockSignals(False)
            self.reload()
        else:
            self.win.back_up_now()

    def reload(self) -> None:
        self._marker = self.win.ctx.media.change_marker()
        _, types, exts = self.filters[self.kind.currentIndex()]
        name = self.filters[self.kind.currentIndex()][0]
        first, last = self.date_from.date(), self.date_to.date().addDays(1)
        self._show_details(None)      # the item shown may belong to another account or filter
        self.model.set_query(
            text=self.search.text().strip(), version="adjusted" if name == "Edited versions" else None,
            media_types=types, extensions=exts, album=self.album, hidden=self.hidden,
            newest_first=self.sort.currentIndex() == 0,
            date_from=utc_midnight(first.year(), first.month(), first.day()) if self.use_from.isChecked() else None,
            date_to=utc_midnight(last.year(), last.month(), last.day()) if self.use_to.isChecked() else None)
        self._show_count()

    def _show_details(self, idx) -> None:
        r = idx.data(Qt.ItemDataRole.UserRole) if idx and idx.isValid() else None
        self._current = r
        for b in (self.b_open, self.b_folder):
            b.setEnabled(r is not None)
        self.details.setVisible(r is not None)
        if r is None:
            return
        pm = idx.data(Qt.ItemDataRole.DecorationRole)
        if pm is not None:
            # 230: fits the narrowest card (280 less margins and scroll bar), nothing cut off
            self.preview.setPixmap(pm.scaled(230, 230, Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation))
        info = self.win.thumbs.info(r["sha256"])
        self.f_name.setText(r["filename"])
        self.f_type.setText({"photo": "Photo", "raw": "RAW photo", "video": "Video",
                             "live_photo_video": "Live Photo video"}.get(r["media_type"], r["media_type"])
                            + f" ({Path(r['filename']).suffix.upper().lstrip('.')})")
        self.f_size.setText(human_bytes(r["file_size"]))
        self.f_res.setText(f"{info['width']} × {info['height']}" if info.get("width") else "—")
        self.f_date.setText(human_time(r["capture_date"], relative=False))
        self.f_path.setText(breakable(r["local_path"]))
        self.f_albums.setText(", ".join(self.win.ctx.media.albums_for(r["id"])) or "—")
        self.f_hidden.setText("Yes" if is_hidden_path(r["local_path"]) else "No")
        self.f_hash.setText(r["sha256"][:12] + "…")
        self.f_hash.setToolTip(r["sha256"])

    def _describe(self, index) -> tuple[str, str | None, bool]:
        r = index.data(Qt.ItemDataRole.UserRole)
        return r["filename"], BADGES.get(r["media_type"]), False

    def _double_clicked(self, index) -> None:
        r = index.data(Qt.ItemDataRole.UserRole)
        if r is not None:
            open_path(str(self.model.path_of(r)))

    def clear_selection(self) -> None:
        self.view.selectionModel().clearSelection()
        self.view.setCurrentIndex(QModelIndex())

    def eventFilter(self, obj, event) -> bool:
        if obj is self.view and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape and self._current is not None:
                self.clear_selection()
                return True
            if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._current:
                self._open()
                return True
        return super().eventFilter(obj, event)

    def _open(self) -> None:
        if self._current:
            open_path(str(self.model.path_of(self._current)))

    def _reveal(self) -> None:
        if self._current:
            show_in_folder(str(self.model.path_of(self._current)))


class MediaPage(Page):
    def __init__(self, win, title: str, subtitle: str, filters) -> None:
        super().__init__(title, subtitle, scroll=False)
        self.browser = MediaBrowser(win, filters)
        self.content.addWidget(self.browser, 1)
        self._loaded = False
        self._checked = 0.0

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if not self._loaded:
            self._loaded = True
            self.browser.reload()
        else:
            self.browser.refresh_if_changed()

    def account_changed(self) -> None:
        if self._loaded:
            self.browser.reload()

    def refresh(self, state=None) -> None:
        """Called every second by the main window while this page is visible."""
        if self._loaded and time.monotonic() - self._checked >= REFRESH_SECONDS:
            self._checked = time.monotonic()
            self.browser.refresh_if_changed()


class AlbumsPage(Page):
    def __init__(self, win) -> None:
        super().__init__("Albums", "Albums from iCloud. Membership is refreshed during each full scan. "
                                   "A photo in several albums is stored only once.", scroll=False)
        self.win = win
        split = QSplitter()
        self.list = QListWidget()
        self.list.setMinimumWidth(190)
        self.list.setMaximumWidth(300)
        split.addWidget(self.list)
        self.browser = MediaBrowser(win, PHOTO_FILTERS[:1] + VIDEO_FILTERS[:1])
        self.browser.kind.clear()
        self.browser.filters = [("All items", (), ())]
        self.browser.kind.addItem("All items")
        split.addWidget(self.browser)
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)
        self.content.addWidget(split, 1)
        self.list.currentItemChanged.connect(self._select)
        self._checked = 0.0
        self._marker = None

    def _select(self, cur, _prev=None) -> None:
        # UserRole holds "hidden:" or "album:<name>", so an iCloud album called "Hidden"
        # stays distinct from the Hidden view
        key = (cur.data(Qt.ItemDataRole.UserRole) if cur else None) or ""
        kind, _, name = key.partition(":")
        if kind == "hidden":
            self.browser.set_album(None, hidden=True)
        else:
            self.browser.set_album(name or None)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load()

    def account_changed(self) -> None:
        """Another account's albums: start again from no album chosen."""
        self.list.blockSignals(True)
        self.list.clear()
        self.list.blockSignals(False)
        self.browser.album, self.browser.hidden = None, None
        if self.browser.model.query:
            self.browser.reload()
        if self.isVisible():
            self.load()

    def refresh(self, state=None) -> None:
        """Called every second by the main window: new album counts (e.g. Hidden) and items."""
        if time.monotonic() - self._checked < REFRESH_SECONDS:
            return
        self._checked = time.monotonic()
        try:
            marker = self.win.ctx.media.change_marker()
        except Exception:   # database closed: the application is shutting down
            return
        if marker != self._marker:
            self.load()
            self.browser.refresh_if_changed()

    def load(self) -> None:
        self._marker = self.win.ctx.media.change_marker()
        current = self.list.currentItem().data(Qt.ItemDataRole.UserRole) if self.list.currentItem() else None
        # Rebuild quietly: clearing and re-selecting would otherwise reload the browser twice
        # and lose its selection and scroll position on every refresh.
        self.list.blockSignals(True)
        self.list.clear()
        entries = []
        hidden = self.win.ctx.media.count_hidden()
        if hidden:
            entries.append((f"Hidden  ({hidden:,})", "hidden:",
                            "iCloud's Hidden album, stored in the Hidden folder of your backup"))
        for r in self.win.ctx.media.albums_with_counts():
            entries.append((f"{r['name']}  ({r['n']:,})", "album:" + r["name"], None))
        for text, key, tip in entries:
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, key)
            if tip:
                item.setToolTip(tip)
            self.list.addItem(item)
            if key == current:
                self.list.setCurrentItem(item)
        if self.list.count() == 0:
            self.list.addItem(QListWidgetItem("No albums yet"))
        self.list.blockSignals(False)
        if current is not None and self.list.currentItem() is None:
            self._select(None)   # the chosen album is gone
