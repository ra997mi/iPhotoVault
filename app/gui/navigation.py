"""Sidebar pieces: tabbed sections that hold several pages, and the account card."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QLabel, QMenu, QPushButton,
                               QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from app.gui.modern import Avatar, avatar_color, initials


class Section(QWidget):
    """A sidebar entry with tabs: one title, a row of tabs and the pages under it.
    The pages keep working on their own; their own titles are hidden here."""

    changed = Signal(str)          # the key of the tab now shown

    def __init__(self, title: str, tabs: list[tuple[str, str, QWidget]], parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QWidget()
        head.setObjectName("Page")
        # Never shorter than it needs: a page with wrapped text asks for its preferred height
        # as its minimum, and the title and tabs were squashed until the tab labels vanished.
        head.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        h = QVBoxLayout(head)
        h.setContentsMargins(32, 24, 32, 0)
        h.setSpacing(6)
        self.title = QLabel(title)
        self.title.setObjectName("PageTitle")
        h.addWidget(self.title)
        bar = QHBoxLayout()
        bar.setSpacing(22)
        self.group = QButtonGroup(self)
        self.stack = QStackedWidget()
        self.tab_buttons: dict[str, QPushButton] = {}
        self.pages: dict[str, QWidget] = {}
        for key, label, page in tabs:
            b = QPushButton(label)
            b.setObjectName("Tab")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._tab_clicked(k))
            self.group.addButton(b)
            bar.addWidget(b)
            self.tab_buttons[key] = b
            self.pages[key] = page
            if hasattr(page, "title_label"):
                page.title_label.hide()
                page.content.setContentsMargins(32, 12, 32, 24)
            self.stack.addWidget(page)
        bar.addStretch(1)
        h.addLayout(bar)
        line = QWidget()
        line.setObjectName("TabLine")
        line.setFixedHeight(1)
        h.addWidget(line)
        lay.addWidget(head)
        lay.addWidget(self.stack, 1)
        self.show_tab(tabs[0][0])

    def show_tab(self, key: str) -> None:
        self.stack.setCurrentWidget(self.pages[key])
        self.tab_buttons[key].setChecked(True)

    def current_key(self) -> str:
        page = self.stack.currentWidget()
        return next(k for k, p in self.pages.items() if p is page)

    def current_page(self) -> QWidget:
        return self.stack.currentWidget()

    def _tab_clicked(self, key: str) -> None:
        self.show_tab(key)
        self.changed.emit(key)


class AccountCard(QPushButton):
    """The person whose backup the window shows. A click opens a menu to switch,
    add an account or open the account's page."""

    chosen = Signal(int)
    add_requested = Signal()
    manage_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("AccountCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Switch account, or add one")
        self.setMinimumHeight(56)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 6, 10, 6)
        lay.setSpacing(8)
        self.avatar = Avatar("?", "#8A8A8A", "")
        self.avatar.setCheckable(False)
        self.avatar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self.avatar)
        text = QVBoxLayout()
        text.setSpacing(0)
        self.name = QLabel("")
        self.name.setObjectName("AccountName")
        self.apple_id = QLabel("")
        self.apple_id.setProperty("sub", True)
        self._full = {self.name: "", self.apple_id: ""}
        for w in (self.name, self.apple_id):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            text.addWidget(w)
        lay.addLayout(text, 1)
        self.chevron = QLabel("\u25BE")          # ▾
        self.chevron.setProperty("sub", True)
        self.chevron.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self.chevron)
        self.account_actions: dict[int, QAction] = {}
        self.setMenu(QMenu(self))

    def set_accounts(self, rows, selected_id: int | None, label) -> None:
        menu = QMenu(self)
        group = QActionGroup(menu)
        self.account_actions = {}
        for row in rows:
            a = QAction(label(row), menu)
            a.setCheckable(True)
            a.setChecked(row["id"] == selected_id)
            a.triggered.connect(lambda _=False, i=row["id"]: self.chosen.emit(i))
            group.addAction(a)
            menu.addAction(a)
            self.account_actions[row["id"]] = a
            if row["id"] == selected_id:
                self._show(row)
        menu.addSeparator()
        menu.addAction("Add account…", self.add_requested.emit)
        menu.addAction("Account details", self.manage_requested.emit)
        old = self.menu()
        self.setMenu(menu)
        if old is not None:
            old.deleteLater()

    def _show(self, row) -> None:
        apple_id = row["account_identifier"]
        name = (row["display_name"] or "").strip() or apple_id.split("@")[0]
        self.avatar.text_, self.avatar.color = initials(name), avatar_color(apple_id)
        self.avatar.setToolTip(name)
        self.avatar.update()
        self._full = {self.name: name, self.apple_id: apple_id}
        self._elide()
        self.setToolTip(f"{name} ({apple_id}). Click to switch account, or add one")
        self.setAccessibleName(f"Account: {name} ({apple_id})")

    def _elide(self) -> None:
        """Long names and Apple IDs are shortened in the middle to fit the card."""
        for label, text in self._full.items():
            width = max(label.width(), 40)
            label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, width))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()
