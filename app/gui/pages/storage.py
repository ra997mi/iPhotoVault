"""Storage: backup destination, space, changing the folder, duplicates, quarantine."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

from app.gui.widgets import Card, Page, StatCard, human_bytes, label, open_path, primary
from app.services.relocation import RelocationError, relocate
from app.storage.disk import check_destination


class _RelocateThread(QThread):
    progress = Signal(int, int, str)
    finished_ok = Signal(object)
    failed = Signal(str)

    def __init__(self, win, target: str, copy: bool) -> None:
        super().__init__()
        self.win, self.target, self.copy = win, target, copy
        self.cancel = threading.Event()

    def run(self) -> None:
        ctx = self.win.ctx.clone_for_thread()
        try:
            res = relocate(ctx, self.target, copy_existing=self.copy, cancel=self.cancel,
                           progress=lambda i, n, rel: self.progress.emit(i, n, rel))
            self.finished_ok.emit(res)
        except RelocationError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            ctx.close()


class ChangeFolderDialog(QDialog):
    def __init__(self, win, parent=None) -> None:
        super().__init__(parent)
        self.win = win
        self.setWindowTitle("Change backup folder")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.addWidget(label("Choose where iPhotoVault keeps your photos and videos. Any local disk, "
                            "external USB drive or mapped network drive works."))
        row = QHBoxLayout()
        self.path = QLineEdit(win.ctx.settings.backup_folder or "E:\\PhotoVault")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row.addWidget(self.path)
        row.addWidget(browse)
        lay.addLayout(row)
        has_backup = bool(win.ctx.settings.backup_folder and win.ctx.media.total_bytes_stored())
        self.copy = QCheckBox("Copy my existing backup to the new folder (recommended)")
        self.copy.setChecked(has_backup)
        self.copy.setEnabled(has_backup)
        lay.addWidget(self.copy)
        lay.addWidget(label("Files are verified with their SHA-256 checksum after copying. The old "
                            "folder is left untouched - delete it yourself once you're happy. "
                            "Without copying, the next backup downloads your whole library again.",
                            sub=True))
        self.bar = QProgressBar()
        self.bar.hide()
        self.status = label("", sub=True)
        lay.addWidget(self.bar)
        lay.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                        QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Change folder")
        self.buttons.accepted.connect(self._start)
        self.buttons.rejected.connect(self._cancel)
        lay.addWidget(self.buttons)
        self.thread: _RelocateThread | None = None

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Backup folder", self.path.text())
        if d:
            self.path.setText(str(Path(d)))

    def _start(self) -> None:
        target = self.path.text().strip()
        if not target:
            return
        self._account_id = self.win.ctx.account_id
        self._was_paused = bool(self.win.client.state().get("paused"))
        self.win.client.send("pause")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.bar.show()
        self.bar.setRange(0, 0)
        self.thread = _RelocateThread(self.win, target, self.copy.isChecked())
        self.thread.progress.connect(self._progress)
        self.thread.finished_ok.connect(self._done)
        self.thread.failed.connect(self._failed)
        self.thread.start()

    def _progress(self, i: int, n: int, rel: str) -> None:
        self.bar.setRange(0, n)
        self.bar.setValue(i)
        self.status.setText(f"Copying {i:,} of {n:,}: {rel}")

    def _resume(self) -> None:
        if not getattr(self, "_was_paused", False):     # keep a pause the user chose
            self.win.client.send("resume")

    def _done(self, res) -> None:
        self._resume()
        if res.cancelled:
            self.status.setText("Cancelled. The backup folder was not changed.")
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
            return
        if not res.switched:
            QMessageBox.warning(self, "Folder not changed",
                                f"{len(res.failures)} file(s) could not be copied and verified, so "
                                "iPhotoVault kept using the current folder.\n\n" + "\n".join(res.failures[:10]))
            self.reject()
            return
        self.win.client.send("reload_settings")
        account_id = self._account_id
        self.win.accounts_changed()        # Photos and Videos open files from the new folder
        self.win.client.send("full_scan", {"account_id": account_id} if account_id else None)
        QMessageBox.information(self, "Backup folder changed",
                                f"Copied {res.copied:,} file(s) ({human_bytes(res.bytes_copied)}), "
                                f"{res.skipped:,} were already there.")
        self.accept()

    def _failed(self, msg: str) -> None:
        self._resume()
        self.bar.hide()
        self.status.setText(msg)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)

    def _cancel(self) -> None:
        self.reject()

    def reject(self) -> None:
        """Cancel, Esc and the X: a running copy is stopped first (_done reports it)."""
        if self.thread and self.thread.isRunning():
            self.thread.cancel.set()
            self.status.setText("Stopping…")
            return
        super().reject()


class StoragePage(Page):
    def __init__(self, win) -> None:
        super().__init__("Storage", "Where your backup lives and how much space it uses.")
        self.win = win
        dest = Card()
        self.dest_path = QLabel()
        self.dest_path.setObjectName("BannerTitle")
        self.dest_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.dest_state = label("", sub=True)
        self.space = QProgressBar()
        self.space.setTextVisible(False)
        self.space_text = label("", sub=True)
        b_change = primary(QPushButton("Change folder…"))
        b_open = QPushButton("Open folder")
        b_change.clicked.connect(self._change)
        b_open.clicked.connect(lambda: open_path(self.win.ctx.settings.backup_folder)
                               if self.win.ctx.settings.backup_folder else None)
        for w in (self.dest_path, self.dest_state, self.space, self.space_text):
            dest.body.addWidget(w)
        r = QHBoxLayout()
        r.addWidget(b_change)
        r.addWidget(b_open)
        r.addStretch(1)
        dest.body.addLayout(r)
        self.content.addWidget(dest)

        cards = QHBoxLayout()
        self.c_photos, self.c_videos = StatCard("Photos"), StatCard("Videos")
        self.c_live, self.c_raw = StatCard("Live Photo videos"), StatCard("RAW")
        for c in (self.c_photos, self.c_videos, self.c_live, self.c_raw):
            cards.addWidget(c)
        self.content.addLayout(cards)

        self.dup_title = label("Duplicate report - identical content stored under more than "
                               "one name (nothing is deleted automatically)", wrap=True)
        self.content.addWidget(self.dup_title)
        self.dups = QTableWidget(0, 3)
        self.dups.setHorizontalHeaderLabels(["Size", "Copies", "Files"])
        self.dups.verticalHeader().setVisible(False)
        self.dups.horizontalHeader().setStretchLastSection(True)
        self.dups.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.dups.setMinimumHeight(200)
        self.content.addWidget(self.dups)
        self.quarantine = label("", sub=True)
        b_q = QPushButton("Open Quarantine folder")
        b_q.clicked.connect(self._open_quarantine)
        self.content.addLayout(self._hl(self.quarantine, b_q))
        self.content.addStretch(1)

    @staticmethod
    def _hl(first, *rest):
        lay = QHBoxLayout()
        lay.addWidget(first, 1)
        for x in rest:
            lay.addWidget(x)
        return lay

    def _change(self) -> None:
        if ChangeFolderDialog(self.win, self).exec():
            self.load()

    def _open_quarantine(self) -> None:
        folder = self.win.ctx.settings.backup_folder
        if folder:
            q = Path(folder) / "Quarantine"
            q.mkdir(parents=True, exist_ok=True)
            open_path(str(q))

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.load()

    def account_changed(self) -> None:
        if self.isVisible():
            self.load()

    def load(self) -> None:
        ctx = self.win.ctx
        s = ctx.settings
        st = check_destination(s.backup_folder, warn_percent=s.storage_warning_percent,
                               warn_min_bytes=s.storage_warning_min_gb * 1024 ** 3)
        self.dest_path.setText(s.backup_folder or "No backup folder chosen")
        self.dest_state.setText({"ok": "Available", "low_space": "Available - almost full",
                                 "missing": "Not available (drive disconnected?)",
                                 "not_writable": "iPhotoVault cannot write here",
                                 "not_configured": "Choose a folder to start backing up",
                                 "not_a_directory": "This is a file, not a folder"}[st.state.value]
                                + (f" · {st.message}" if st.message and st.state.value != "ok" else ""))
        if st.total_bytes:
            used = st.total_bytes - st.free_bytes
            self.space.setRange(0, 1000)
            self.space.setValue(int(used / st.total_bytes * 1000))
            self.space_text.setText(f"{human_bytes(st.free_bytes)} free of {human_bytes(st.total_bytes)} · "
                                    f"iPhotoVault uses {human_bytes(ctx.media.total_bytes_stored())}")
        else:                              # e.g. unplugged: no numbers of another account's drive
            self.space.setRange(0, 1000)
            self.space.setValue(0)
            self.space_text.setText("")
        by_bytes, by_count = ctx.media.bytes_by_type(), ctx.media.completed_counts_by_type()
        for card, key in ((self.c_photos, "photo"), (self.c_videos, "video"),
                          (self.c_live, "live_photo_video"), (self.c_raw, "raw")):
            card.set(human_bytes(by_bytes.get(key, 0)), f"{by_count.get(key, 0):,} files")
        self.dups.setVisible(s.duplicate_detection)
        self.dup_title.setVisible(s.duplicate_detection)
        groups = ctx.media.duplicate_groups() if s.duplicate_detection else []
        self.dups.setRowCount(len(groups))
        for i, g in enumerate(groups):
            paths = [ctx.media.get(m)["local_path"] or "(missing)" for m in g["media_ids"]]
            for k, v in enumerate([human_bytes(g["size"]), str(g["count"]), "\n".join(paths)]):
                self.dups.setItem(i, k, QTableWidgetItem(v))
        self.dups.resizeRowsToContents()
        mine, params = ("AND account_id=?", (ctx.account_id,)) if ctx.account_id else ("", ())
        q = ctx.db.query_one("SELECT COUNT(*) FROM media WHERE quarantined_path IS NOT NULL "
                             + mine, params)[0]
        self.quarantine.setText(f"Damaged copies moved to Quarantine: {q:,} (they are downloaded again "
                                "automatically; the damaged files are kept for you to inspect).")
