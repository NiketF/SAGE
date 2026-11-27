"""Qt view of SAGE's existing scan, conversation and Windows actions."""

from __future__ import annotations

from contextlib import closing
from html import escape
import ntpath
from pathlib import Path
import sqlite3
import threading
from types import SimpleNamespace

from shiboken6 import delete, isValid

from PySide6.QtCore import QAbstractItemModel, QEvent, QModelIndex, QObject, QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QFont, QGuiApplication, QKeySequence, QPainter, QPalette, QPen, QShortcut, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSplitter, QStackedWidget,
    QStyle, QTextBrowser, QTextEdit, QTreeView, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .. import __version__
from ..config import APP_NAME, APP_SUBTITLE, MIN_WINDOW_SIZE, TREE_BATCH_SIZE, WINDOW_SIZE
from ..platform.windows.drives import list_ntfs_volumes
from ..services.evidence import format_bytes
from ..services.ai_setup import DOWNLOAD_STATUS, OFFER_TEXT, OFFER_TITLE
from ..services.suggestions import apply_suggestion
from ..services.local_database import DriveIndex
from ..services.scan_changes import ScanChanges
from .application import SORT_MODES, SageController
from .markdown import markdown_spans
from .tree_panel import TreeData


class Field:
    """The controller's get/set field backed by a Qt widget."""

    def __init__(self, widget, on_change=None):
        self.widget = widget
        self._on_change = on_change

    def get(self):
        return self.widget.currentText() if isinstance(self.widget, QComboBox) else self.widget.text()

    def set(self, value):
        if isinstance(self.widget, QComboBox):
            self.widget.setCurrentText(value)
        else:
            self.widget.setText(value)
        if self._on_change is not None:
            self._on_change(value)


class Button(QPushButton):
    def configure(self, *, state=None, text=None):
        if state is not None:
            self.setEnabled(state != "disabled")
        if text is not None:
            self.setText(text)


class DriveBox(QComboBox):
    def configure(self, *, state=None, values=None):
        if state is not None:
            self.setEnabled(state != "disabled")
        if values is not None:
            self.clear()
            self.addItems(values)


class Progress(QProgressBar):
    def configure(self, *, mode, value=None):
        self.setRange(0, 0 if mode == "indeterminate" else 100)
        if value is not None:
            self.setValue(round(value))

    def start(self, _interval):
        pass  # Qt animates the indeterminate state.

    def stop(self):
        pass


class ChangeBanner(QWidget):
    def grid(self, **_geometry):
        self.show()

    def grid_remove(self):
        self.hide()


class Dialogs:
    def __init__(self, window):
        self.window = window

    def _show(self, title, text, icon, *, confirm=False):
        dialog = QMessageBox(self.window)
        dialog.setWindowTitle(title)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(text)
        dialog.setIcon(icon)
        if confirm:
            dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            dialog.setDefaultButton(QMessageBox.StandardButton.No)
        else:
            dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        return dialog.exec()

    def showerror(self, title, text):
        self._show(title, text, QMessageBox.Icon.Critical)

    def showinfo(self, title, text):
        self._show(title, text, QMessageBox.Icon.Information)

    def askyesno(self, title, text, *, icon=None, **_options):
        symbol = QMessageBox.Icon.Warning if icon == "warning" else QMessageBox.Icon.Question
        return self._show(title, text, symbol, confirm=True) == QMessageBox.StandardButton.Yes

    def askdirectory(self, *, parent, title):
        return QFileDialog.getExistingDirectory(parent, title)

    def askstring(self, title, prompt, *, initialvalue, parent):
        value, accepted = QInputDialog.getText(parent, title, prompt, text=initialvalue)
        return value if accepted else None


def plain_label(text=""):
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    return label


class FileModel(QAbstractItemModel, TreeData):
    HEADERS = ("Name", "Space used", "File size", "Items", "Files", "Folders", "Attributes")

    def __init__(self, view):
        super().__init__(view)
        self.result = None
        self.changes = ScanChanges()
        self._sort_mode = "name_asc"
        self._children = {}
        self._positions = {}
        self._visible = {}
        self.name_filter = ""
        self.icons = {
            name: view.style().standardIcon(icon)
            for name, icon in (
                ("drive", QStyle.StandardPixmap.SP_DriveHDIcon),
                ("folder", QStyle.StandardPixmap.SP_DirIcon),
                ("file", QStyle.StandardPixmap.SP_FileIcon),
            )
        }

    def use_result(self, result):
        self.beginResetModel()
        self.result = result
        self.changes = ScanChanges()
        self._children.clear()
        self._positions.clear()
        self._visible.clear()
        self.endResetModel()

    def _rows(self, parent_id):
        if parent_id not in self._children:
            # ponytail: sort siblings once when opened. Move the sort to a
            # worker if first expansion of a single very large folder stalls.
            entries = self.result.children.get(parent_id, [])
            if self.name_filter:
                entries = self._filtered(entries)
            rows = self._sort_children(entries)
            self._children[parent_id] = rows
            self._positions[parent_id] = {frn: row for row, frn in enumerate(rows)}
        return self._children[parent_id]

    def _filtered(self, entries):
        records = self.result.records
        return [frn for frn in entries if frn in records and self._matches(records[frn])]

    def _matches(self, record):
        if record.is_directory:
            return True
        return self.name_filter in record.name.casefold()

    def columnCount(self, _parent=QModelIndex()):
        return len(self.HEADERS)

    def rowCount(self, parent=QModelIndex()):
        if self.result is None or parent.column() > 0:
            return 0
        if not parent.isValid():
            return 1
        return self._visible.get(parent.internalId(), 0)

    def canFetchMore(self, parent):
        if self.result is None or not parent.isValid() or parent.column() != 0:
            return False
        frn = parent.internalId()
        count = len(self.result.children.get(frn, ()))
        if count and (self.name_filter):
            count = len(self._rows(frn))
        return self._visible.get(frn, 0) < count

    def fetchMore(self, parent):
        if self.canFetchMore(parent):
            self._load_to(parent, self._visible.get(parent.internalId(), 0) + TREE_BATCH_SIZE)

    def _load_to(self, parent, desired):
        frn = parent.internalId()
        first = self._visible.get(frn, 0)
        last = min(desired, len(self._rows(frn)))
        if last > first:
            self.beginInsertRows(parent, first, last - 1)
            self._visible[frn] = last
            self.endInsertRows()

    def hasChildren(self, parent=QModelIndex()):
        if self.result is None or parent.column() > 0:
            return False
        return not parent.isValid() or bool(self.result.children.get(parent.internalId()))

    def index(self, row, column, parent=QModelIndex()):
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        frn = self._rows(parent.internalId())[row] if parent.isValid() else self.result.root_frn
        return self.createIndex(row, column, frn)

    def parent(self, index):
        if not index.isValid() or self.result is None or index.internalId() == self.result.root_frn:
            return QModelIndex()
        return self.for_frn(self.result.records[index.internalId()].parent_frn)

    def for_frn(self, frn, *, load=False):
        if self.result is None or frn not in self.result.records:
            return QModelIndex()
        if frn == self.result.root_frn:
            return self.createIndex(0, 0, frn)
        parent = self.result.records[frn].parent_frn
        self._rows(parent)
        row = self._positions[parent].get(frn)
        if row is None:
            return QModelIndex()
        if load and row >= self._visible.get(parent, 0):
            parent_index = self.for_frn(parent, load=True)
            if parent_index.isValid():
                self._load_to(parent_index, max(row + 1, TREE_BATCH_SIZE))
        return self.createIndex(row, 0, frn) if row < self._visible.get(parent, 0) else QModelIndex()

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                caption = self.HEADERS[section]
                field = {0: "name", 1: "allocated", 2: "logical"}.get(section)
                if field:
                    mode, direction = self._sort_mode.rsplit("_", 1)
                    return f"{caption} {'↑' if direction == 'asc' else '↓'}" if mode == field else f"{caption} ↕"
                if section == len(self.HEADERS) - 1:
                    return f"{caption} ⓘ"
                return caption
            if role == Qt.ItemDataRole.ToolTipRole and section == len(self.HEADERS) - 1:
                return self.ATTRIBUTE_HELP
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or self.result is None:
            return None
        record = self.result.records[index.internalId()]
        root = record.frn == self.result.root_frn
        if role == Qt.ItemDataRole.DisplayRole:
            if index.column() == 0:
                return self.result.volume.display_name if root else self._row_state(record)["text"]
            return self._values(record)[index.column() - 1]
        if role == Qt.ItemDataRole.DecorationRole and index.column() == 0:
            return self.icons["drive" if root else "folder" if record.is_directory else "file"]
        if role == Qt.ItemDataRole.ToolTipRole:
            path = self.result.path_for(record.frn)
            return f"<qt>{escape(path)}</qt>" if path else None
        return None

    def sort_mode(self, mode):
        self.beginResetModel()
        self._sort_mode = mode
        self._children.clear()
        self._positions.clear()
        self._visible.clear()
        self.endResetModel()


class FileTree(QTreeView):
    def __init__(self, parent):
        super().__init__(parent)
        self.files = FileModel(self)
        self.setModel(self.files)
        self.setUniformRowHeights(True)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QTreeView.SelectionMode.ExtendedSelection)
        self.setColumnWidth(0, 245)
        self._expanded = set()
        self.expanded.connect(lambda index: self._expanded.add(index.internalId()))
        self.collapsed.connect(lambda index: self._expanded.discard(index.internalId()))

    @property
    def result(self):
        return self.files.result

    @property
    def changes(self):
        return self.files.changes

    def selected_frns(self):
        return [index.internalId() for index in self.selectionModel().selectedRows()]

    def clear(self):
        self._expanded.clear()
        self.files.use_result(None)

    def show_result(self, result):
        self._expanded.clear()
        self.files.use_result(result)
        self.expand(self.files.for_frn(result.root_frn))

    def refresh_loaded_rows(self):
        if self.result and self.result.sizes_complete and not self.files._sort_mode.startswith("name"):
            self.apply_sort(self.files._sort_mode)
        else:
            self.viewport().update()

    def refresh_changes(self):
        self.refresh_loaded_rows()

    def set_filter(self, name):
        self.files.name_filter = name
        self.apply_sort(self.files._sort_mode)

    def apply_sort(self, mode):
        from PySide6.QtCore import QItemSelectionModel

        selected = self.selected_frns()
        expanded = tuple(self._expanded)
        self.files.sort_mode(mode)
        for frn in expanded:
            self.expand(self.files.for_frn(frn, load=True))
        for frn in selected:
            self.selectionModel().select(
                self.files.for_frn(frn, load=True), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
            )


class RetainedTree(QTreeWidget):
    """Browse indexed metadata while the active scan remains with the assistant."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setHeaderLabels(FileModel.HEADERS[:3])
        self.setColumnWidth(0, 245)
        self._drive = None
        self._filter = ""
        self._index = Path(DriveIndex.default_path())
        self.itemExpanded.connect(self._expand)
        self.itemActivated.connect(self._next_page)

    def set_filter(self, name):
        self._filter = name
        self.show_drive(self._drive, refresh=True)

    def show_drive(self, drive, *, refresh=False):
        if drive == self._drive and not refresh:
            return
        self._drive = drive
        self.clear()
        if not drive:
            return
        root = QTreeWidgetItem(self, [drive + "\\"])
        try:
            rows = self._page(root, drive + "\\", 0)
        except sqlite3.Error:
            rows = False
        if not rows:
            label = "No matching files in this folder" if self._filter else "Scan this drive to see its files"
            QTreeWidgetItem(root, [label])
        root.setExpanded(True)

    def _page(self, parent, path, offset):
        # ponytail: the retained view is metadata only. Use the indexed parent
        # and rowid for paging, avoiding a full folder or drive read.
        uri = self._index.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as db:
            db.create_function("casefold", 1, lambda text: (text or "").casefold(), deterministic=True)
            clause = " AND (is_directory = 1 OR instr(casefold(name), ?) > 0)" if self._filter else ""
            args = (path, offset, self._filter) if self._filter else (path, offset)
            rows = db.execute(
                "SELECT rowid,path,name,is_directory,allocated_bytes,logical_bytes FROM files "
                "WHERE parent_path=? AND rowid>?" + clause + " ORDER BY rowid LIMIT ?",
                (*args, TREE_BATCH_SIZE + 1),
            ).fetchall()
        for _, file_path, name, directory, allocated, logical in rows[:TREE_BATCH_SIZE]:
            child = QTreeWidgetItem(parent, [name, self._size(allocated), self._size(logical)])
            if directory:
                child.setData(0, Qt.ItemDataRole.UserRole, (file_path, 0))
                child.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        if len(rows) > TREE_BATCH_SIZE:
            more = QTreeWidgetItem(parent, ["Show more"])
            more.setData(0, Qt.ItemDataRole.UserRole, (path, rows[TREE_BATCH_SIZE - 1][0]))
        return bool(rows)

    @staticmethod
    def _size(value):
        return format_bytes(value) if value is not None else "Unavailable"

    def _expand(self, item):
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if entry is None or entry[1]:
            return
        try:
            self._page(item, *entry)
        except sqlite3.Error:
            return
        item.setData(0, Qt.ItemDataRole.UserRole, None)
        item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless)

    def _next_page(self, item, _column):
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if entry is None or not entry[1]:
            return
        parent = item.parent()
        try:
            self._page(parent, *entry)
        except sqlite3.Error:
            return
        parent.removeChild(item)


class Composer(QTextEdit):
    """Question box. Path suggestions appear only while Left Ctrl is held."""

    # Qt on Windows reports both Ctrl keys as virtual key 0x11. The side is this bit
    # on nativeModifiers (WindowsNativeModifiers::ControlLeft). 0xA2 is the rare raw code.
    _CONTROL_LEFT = 0x00000002
    _VK_LCONTROL = 0xA2

    def __init__(self, parent, submit, suggest=None):
        super().__init__(parent)
        self.submit = submit
        self._suggest = suggest
        self._fragment = None
        self._armed = False
        self._applying = False
        self._ctrl_completion = False
        self.setAcceptRichText(False)
        self.setPlaceholderText("Hold Left Ctrl while typing a file or folder name")
        self.setAccessibleName("Ask SAGE")
        self.setFixedHeight(76)
        self._popup = QListWidget(parent)
        self._popup.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._popup.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._popup.setAccessibleName("Path suggestions")
        self._popup.itemClicked.connect(self._accept_item)
        self._popup.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._refresh_suggestions)
        self.textChanged.connect(self._schedule_suggestions)

    def _schedule_suggestions(self):
        if self._applying:
            return
        if not self._ctrl_completion:
            self._timer.stop()
            self._popup.hide()
            self._armed = False
            return
        self._timer.start()

    def _refresh_suggestions(self):
        if self._applying or self._suggest is None or not self._ctrl_completion:
            self._popup.hide()
            self._armed = False
            return
        cursor = self.textCursor()
        if cursor.hasSelection():
            self._popup.hide()
            return
        fragment, rows = self._suggest(self.toPlainText(), cursor.position())
        self._fragment = fragment
        self._armed = False
        self._popup.clear()
        if not rows:
            self._popup.hide()
            return
        for row in rows:
            item = QListWidgetItem(row.path)
            item.setData(Qt.ItemDataRole.UserRole, row.path)
            item.setToolTip(row.path)
            self._popup.addItem(item)
        self._place_suggestions()
        self._popup.raise_()
        self._popup.show()

    def _place_suggestions(self):
        parent = self.parentWidget()
        if parent is None:
            return
        height = min(240, max(28, self._popup.count() * 24 + 8))
        width = max(self.width(), 420)
        origin = self.mapTo(parent, QPoint(0, 0))
        self._popup.setGeometry(origin.x(), max(0, origin.y() - height), width, height)

    def _accept_item(self, item):
        path = item.data(Qt.ItemDataRole.UserRole)
        if not path or self._fragment is None:
            return
        updated, position = apply_suggestion(self.toPlainText(), self._fragment, path)
        self._ctrl_completion = False
        self._applying = True
        self.setPlainText(updated)
        cursor = self.textCursor()
        cursor.setPosition(min(position, len(updated)))
        self.setTextCursor(cursor)
        self._applying = False
        self._armed = False
        self._popup.hide()
        self.setFocus()

    def _accept_current(self):
        item = self._popup.currentItem()
        if item is not None:
            self._accept_item(item)

    def _move_suggestion(self, key):
        count = self._popup.count()
        if not count:
            return
        row = self._popup.currentRow() if self._armed else -1
        if key == Qt.Key.Key_Down:
            row = 0 if row < 0 else min(count - 1, row + 1)
        else:
            row = count - 1 if row < 0 else max(0, row - 1)
        self._armed = True
        self._popup.setCurrentRow(row)

    def _hide_if_inactive(self):
        if self._applying or QApplication.focusWidget() is self:
            return
        self._popup.hide()
        self._armed = False

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        QTimer.singleShot(180, self._hide_if_inactive)

    @classmethod
    def _left_control_held(cls, event):
        """True only for the left Ctrl key. Right Ctrl keeps copy, paste, and undo."""
        return bool(event.nativeModifiers() & cls._CONTROL_LEFT) or event.nativeVirtualKey() == cls._VK_LCONTROL

    def _completion_text(self, event):
        """The character Left Ctrl would otherwise swallow, so the name can be typed."""
        if event.modifiers() & (Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier):
            return None
        text = event.text()
        if len(text) == 1 and text.isprintable() and ord(text) >= 32:
            return text
        key = event.key()
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        virtual = event.nativeVirtualKey()
        if 0x41 <= virtual <= 0x5A:
            return chr(ord("A" if shift else "a") + virtual - 0x41)
        if 0x30 <= virtual <= 0x39 and not shift:
            return chr(virtual)
        # OEM virtual keys stay stable when Ctrl would otherwise hide the character.
        symbol = {
            0x20: " ", 0xBA: ";", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xDC: "\\", 0xE2: "\\",
        }.get(virtual)
        if symbol is not None and not shift:
            return symbol
        if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            return chr(ord("A" if shift else "a") + key - Qt.Key.Key_A)
        if Qt.Key.Key_0 <= key <= Qt.Key.Key_9 and not shift:
            return chr(ord("0") + key - Qt.Key.Key_0)
        punctuation = {
            Qt.Key.Key_Space: " ", Qt.Key.Key_Backslash: "\\", Qt.Key.Key_Slash: "/",
            Qt.Key.Key_Period: ".", Qt.Key.Key_Minus: "-", Qt.Key.Key_Underscore: "_",
            Qt.Key.Key_Colon: ":", Qt.Key.Key_Semicolon: ";",
        }
        return punctuation.get(key)

    def keyPressEvent(self, event):
        left_ctrl = self._left_control_held(event)
        enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self._popup.isVisible() and self._popup.count():
            if event.key() == Qt.Key.Key_Escape:
                self._ctrl_completion = False
                self._popup.hide()
                self._armed = False
                return
            if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                self._move_suggestion(event.key())
                return
            if self._armed and (event.key() == Qt.Key.Key_Tab or (enter and not shift)):
                self._accept_current()
                return
        if enter and not shift:
            self._ctrl_completion = False
            self._popup.hide()
            self._armed = False
            self.submit()
            return
        if left_ctrl:
            plain = self._completion_text(event)
            if plain is not None:
                self._ctrl_completion = True
                self.textCursor().insertText(plain)
                return
            if event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
                self._ctrl_completion = True
                super().keyPressEvent(event)
                return
        elif (event.text() and event.text().isprintable()) or event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self._ctrl_completion = False
        super().keyPressEvent(event)


class DriveChart(QWidget):
    """A compact used/free ring for one Windows volume."""

    def __init__(self, capacity):
        super().__init__()
        self.setFixedSize(97, 97)
        self.capacity = capacity
        if capacity and capacity[0] > 0:
            total, used, free = capacity
            self.setAccessibleName(f"{format_bytes(used)} used, {format_bytes(free)} free")
            self.setToolTip(f"{format_bytes(used)} used · {format_bytes(free)} free of {format_bytes(total)}")
        else:
            self.setAccessibleName("Capacity unavailable")

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ring = QRectF(8, 8, self.width() - 16, self.height() - 16)
        painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Mid), 10))
        painter.drawEllipse(ring)
        if self.capacity and self.capacity[0] > 0:
            total, used, _ = self.capacity
            fraction = min(1, max(0, used / total))
            painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Highlight), 10))
            painter.drawArc(ring, 90 * 16, -round(360 * 16 * fraction))
            painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, f"{fraction:.0%}")


class _DownloadClick(QObject):
    def __init__(self, window, label):
        super().__init__(label)
        self._window = window
        self._label = label

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress and "Click here to download" in self._label.text():
            self._window._start_local_ai_download()
            return True
        return False


class Chat(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.request_workflow = "auto"
        self._selected = None
        self._quote = ""
        self._reply_start = None
        self._buffer = []
        self._chat_actions = {}
        self._next_action = 0
        self._ai_ready = False
        self._facts = iter(())
        self._batch = QTimer(self, interval=32)
        self._batch.timeout.connect(self._flush)
        self._waiting = QTimer(self, interval=4500)
        self._waiting.timeout.connect(self._advance_fact)

        panel = QVBoxLayout(self)
        heading = QHBoxLayout()
        title = plain_label("Ask SAGE AI Assistant")
        title.setFont(QFont("Segoe UI", 13, QFont.Weight.DemiBold))
        heading.addWidget(title, 1)
        self.model_status = Field(plain_label("Local AI: Loading"), self._model_status_changed)
        heading.addWidget(self.model_status.widget)
        self._arm_download_label(self.model_status.widget)
        panel.addLayout(heading)
        self.transcript = QTextBrowser()
        self.transcript.setOpenLinks(False)
        self.transcript.setOpenExternalLinks(False)
        self.transcript.anchorClicked.connect(self._activate_chat_action)
        self.transcript.setAccessibleName("SAGE conversation")
        self.transcript.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.transcript.customContextMenuRequested.connect(self._transcript_menu)
        panel.addWidget(self.transcript, 1)
        self.target = plain_label()
        self.target.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.target.setWordWrap(True)
        panel.addWidget(self.target)
        self.target.hide()
        self.actions_host = QWidget()
        self.actions = QHBoxLayout(self.actions_host)
        self.actions.setContentsMargins(0, 0, 0, 0)
        panel.addWidget(self.actions_host)
        self.actions_host.hide()
        self.selected = self._context_row(panel, self.clear_selected_item)
        self.quote = self._context_row(panel, self.clear_quote)
        self.question = Composer(self, self.submit, self.window._path_suggestions)
        panel.addWidget(self.question)
        controls = QHBoxLayout()
        panel.addLayout(controls)
        self.assess = Button("Assess drive")
        self.assess.clicked.connect(lambda: self.submit(
            "Assess the scanned drive: space distribution, supported cleanup options, impact and conclusion.", "assess",
        ))
        controls.addWidget(self.assess)
        controls.addStretch()
        self.latest = Button("Jump to latest")
        self.latest.clicked.connect(self.jump_latest)
        controls.addWidget(self.latest)
        self.stop_button = Button("Stop")
        self.stop_button.clicked.connect(window._cancel_answer)
        self.stop_button.setEnabled(False)
        controls.addWidget(self.stop_button)
        self.send = Button("Send")
        self.send.setProperty("primary", True)
        self.send.clicked.connect(lambda: self.submit())
        controls.addWidget(self.send)
        self.status = plain_label("Loading local AI…")
        self.status.setWordWrap(True)
        self.semantic_text = Field(plain_label("Similarity search uses filenames, hierarchy and approved text only."))
        self.semantic_text.widget.setWordWrap(True)
        self._arm_download_label(self.status)
        self._arm_download_label(self.semantic_text.widget)
        panel.addWidget(self.status)
        panel.addWidget(self.semantic_text.widget)

    def _context_row(self, layout, clear):
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        label = plain_label()
        label.setWordWrap(True)
        row.addWidget(label, 1)
        button = Button("Clear")
        button.clicked.connect(clear)
        row.addWidget(button)
        layout.addWidget(host)
        host.hide()
        return host, label

    def _transcript_menu(self, point):
        menu = self.transcript.createStandardContextMenu()
        selected = self.transcript.textCursor().selectedText().replace("\u2029", "\n")
        if selected:
            action = menu.addAction("Ask about selected text")
            action.triggered.connect(lambda: self._apply_quote(selected))
        menu.exec(self.transcript.viewport().mapToGlobal(point))
        menu.deleteLater()

    def _apply_quote(self, text):
        self._quote = text[:2000]
        preview = " ".join(text.split())
        self.quote[1].setText("Quote: " + preview[:200] + ("…" if len(preview) > 200 else ""))
        self.quote[0].show()
        self.question.setFocus()

    def clear_quote(self):
        self._quote = ""
        self.quote[0].hide()

    def get_selected_item(self):
        return self._selected

    def set_selected_item(self, path):
        self._selected = path
        self.selected[1].setText("Selected: " + (path or ""))
        self.selected[0].setVisible(bool(path))

    def clear_selected_item(self):
        self.set_selected_item(None)

    def submit(self, prompt=None, workflow="auto"):
        if not self.send.isEnabled():
            return
        typed = prompt is None
        prompt = (self.question.toPlainText() if typed else prompt).strip()
        self.question._popup.hide()
        self.question._armed = False
        if not prompt:
            return
        prepare = getattr(self, "prepare_question", None)
        if prepare is not None and prepare(prompt):
            return
        quote = self._quote
        self.clear_quote()
        if typed:
            self.question.clear()
        self.request_workflow = workflow
        self.jump_latest()
        self.write("You", f"> {quote}\n\n{prompt}" if quote else prompt)
        response = self.window._answer(prompt, quote)
        if response:
            self.write("SAGE", response)

    def jump_latest(self):
        bar = self.transcript.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _insert(self, text, *, replace=False, formatted=False):
        bar = self.transcript.verticalScrollBar()
        position = bar.value()
        follow = position >= bar.maximum() - 2
        cursor = QTextCursor(self.transcript.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if replace:
            cursor.setPosition(self._reply_start, QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
        if formatted:
            for value, tags in markdown_spans(text):
                style = QTextCharFormat()
                if "bold" in tags:
                    style.setFontWeight(QFont.Weight.Bold)
                if "italic" in tags:
                    style.setFontItalic(True)
                if "code" in tags:
                    style.setFontFamilies(["Consolas"])
                cursor.insertText(value, style)
        else:
            cursor.insertText(text, QTextCharFormat())
        bar.setValue(bar.maximum() if follow else position)
        return cursor.position()

    def write(self, speaker, text):
        # Scan completion and other events may write while a reply is streaming.
        # Keep those notices outside the reply so replacing it cannot erase them.
        if self._reply_start is not None:
            self._notices.append((speaker, text))
        else:
            self._insert(f"\n\n{speaker}\n")
            self._insert(text, formatted=speaker == "SAGE")

    def _arm_download_label(self, label):
        label.setCursor(Qt.CursorShape.PointingHandCursor)
        watcher = _DownloadClick(self.window, label)
        label.installEventFilter(watcher)
        label._download_filter = watcher

    def _model_status_changed(self, value):
        self._ai_ready = value == "Local AI: Online"
        if self._reply_start is None:
            if self._ai_ready:
                self.set_status("Ready for your question.")
            elif "Click here to download" in value:
                self.set_status(value)
            elif str(value).endswith("Loading"):
                self.set_status("Loading local AI…")

    def set_status(self, phase):
        if not self._ai_ready and phase in {"Ready", "Ready for your question."}:
            current = self.model_status.get()
            if "Click here to download" in current:
                phase = current
            elif str(current).endswith("Loading"):
                phase = "Loading local AI…"
            else:
                phase = DOWNLOAD_STATUS
        self._phase = phase
        self.status.setText(phase)

    def _advance_fact(self):
        fact = next(self._facts, None)
        if fact is None:
            self._waiting.stop()
        else:
            self.status.setText(f"{self._phase} · {fact}")

    def clear_wait_facts(self):
        self._waiting.stop()

    def begin_reply(self, facts_provider=None):
        self.set_reply_context(None, [])
        self._notices = []
        self._reply_start = self._insert("\n\nSAGE\n")
        self._buffer.clear()
        self.set_status("Preparing your request…")
        self._facts = iter(facts_provider() if facts_provider else ())
        self._waiting.start()
        self.send.setEnabled(False)
        self.assess.setEnabled(False)
        self.stop_button.setEnabled(True)

    def append_reply(self, text):
        if self._reply_start is not None:
            self._buffer.append(text)
            if not self._batch.isActive():
                self._batch.start()

    def _flush(self):
        self._batch.stop()
        if self._buffer:
            self._insert("".join(self._buffer))
            self._buffer.clear()

    def reset_reply(self):
        self._buffer.clear()
        if self._reply_start is not None:
            self._insert("", replace=True)

    def finish_reply(self, message):
        self._batch.stop()
        self._buffer.clear()
        self.clear_wait_facts()
        if self._reply_start is not None:
            self._insert(message, replace=True, formatted=True)
            self._reply_start = None
            for speaker, text in self._notices:
                self.write(speaker, text)
        self.send.setEnabled(True)
        self.assess.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.set_status("Ready for your question.")

    def _button(self, layout, label, callback):
        button = Button(label)
        button.clicked.connect(lambda: callback())
        layout.addWidget(button)
        return button

    def set_reply_context(self, target, actions):
        self.target.setText(target or "")
        self.target.setVisible(bool(target))
        while self.actions.count():
            widget = self.actions.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        current = self.window._conversation
        for action in actions[:8]:
            question = action["question"]
            label = action["label"] if question == "show more" else f"Choose {question}"
            self._button(self.actions, label, lambda q=question: self.submit(q, "next" if q == "show more" else "auto")
                         if current is self.window._conversation else None)
        self.actions_host.setVisible(bool(self.actions.count()))

    def _insert_action(self, label, callback, *, path=None):
        # Only actions created from engine descriptors receive a link.
        self._next_action += 1
        key = f"sage-action:{self._next_action}"
        self._chat_actions[key] = (self.window._conversation, path, callback)
        bar = self.transcript.verticalScrollBar()
        position = bar.value()
        follow = position >= bar.maximum() - 2
        cursor = QTextCursor(self.transcript.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertBlock()
        style = QTextCharFormat()
        style.setAnchor(True)
        style.setAnchorHref(key)
        style.setForeground(self.transcript.palette().link())
        style.setFontUnderline(True)
        cursor.insertText(label, style)
        cursor.insertBlock()
        cursor.setCharFormat(QTextCharFormat())
        bar.setValue(bar.maximum() if follow else position)

    def _activate_chat_action(self, url):
        action = self._chat_actions.get(url.toString())
        if action is None:
            return
        conversation, path, callback = action
        if conversation is self.window._conversation and (
            path is None or not self.window.tree_panel.changes.affected(path)
        ):
            callback()
        else:
            self.set_status("This action is out of date. Refresh the drive analysis.")

    def add_cleanup_actions(self, suggestions, on_delete):
        for number, suggestion in enumerate(suggestions, 1):
            self.write("SAGE", f"{number}. {format_bytes(suggestion.allocated)}  {suggestion.path}\n"
                       f"{suggestion.title}. {suggestion.reason}")
            if suggestion.action.startswith("uninstall:"):
                label = "Uninstall app"
            elif suggestion.action == "empty_recycle_bin":
                label = "Empty Recycle Bin"
            else:
                label = "Delete contents permanently" if suggestion.contents_only else "Delete permanently"
            self._insert_action(label, lambda item=suggestion: on_delete(item), path=suggestion.path)

    def clear_scan_actions(self):
        self._invalidate_chat_actions()
        self.set_reply_context(None, [])

    def _invalidate_chat_actions(self, changes=None):
        invalid = {key for key, (_, path, _) in self._chat_actions.items()
                   if changes is None or (path is not None and changes.affected(path))}
        if not invalid:
            return
        block = self.transcript.document().begin()
        while block.isValid():
            fragment = block.begin()
            while not fragment.atEnd():
                value = fragment.fragment()
                style = value.charFormat()
                if style.anchorHref() in invalid:
                    cursor = QTextCursor(self.transcript.document())
                    cursor.setPosition(value.position())
                    cursor.setPosition(value.position() + value.length(), QTextCursor.MoveMode.KeepAnchor)
                    cursor.setCharFormat(QTextCharFormat())
                    break  # Each app action occupies its own paragraph.
                fragment += 1
            block = block.next()
        for key in invalid:
            del self._chat_actions[key]

    def disable_changed_actions(self, changes):
        self._invalidate_chat_actions(changes)

    def add_open_buttons(self, links, on_open):
        for link in links:
            self._insert_action(link["label"], lambda target=link["target"]: on_open(target))


class QtApplication(QWidget, SageController):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {__version__} · {APP_SUBTITLE}")
        width, height = map(int, WINDOW_SIZE.split("x"))
        minimum_width, minimum_height = MIN_WINDOW_SIZE
        screen = QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            width, height = min(width, available.width()), min(height, available.height())
            minimum_width = min(minimum_width, width)
            minimum_height = min(minimum_height, height)
        self.setMinimumSize(minimum_width, minimum_height)
        self.resize(width, height)
        self.setFont(QFont("Segoe UI", 10))
        self._closed = False
        self._messages = self._folders = self._input = Dialogs(self)
        self._initialize_controller()

    def after(self, milliseconds, callback):
        timer = QTimer(self)
        timer.setSingleShot(True)

        def run():
            timer.deleteLater()
            if not self._closed:
                callback()

        timer.timeout.connect(run)
        timer.start(milliseconds)
        return timer

    def after_idle(self, callback):
        return self.after(0, callback)

    def after_cancel(self, timer):
        if isValid(timer):
            timer.stop()
            timer.deleteLater()

    def winfo_exists(self):
        return not self._closed

    def winfo_id(self):
        return int(self.winId())

    def clipboard_clear(self):
        QGuiApplication.clipboard().clear()

    def clipboard_append(self, text):
        QGuiApplication.clipboard().setText(text)

    def _bring_to_front(self):
        self.raise_()
        self.activateWindow()

    def _choose_ai_offer(self) -> str:
        box = QMessageBox(self)
        box.setWindowTitle(OFFER_TITLE)
        box.setText(OFFER_TEXT)
        download = box.addButton("Download local AI", QMessageBox.ButtonRole.AcceptRole)
        today = box.addButton("Ignore for today", QMessageBox.ButtonRole.ActionRole)
        later = box.addButton("Remind me in 3 days", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is download:
            return "download"
        if clicked is today:
            return "today"
        if clicked is later:
            return "later"
        return "dismiss"

    def _open_ai_progress(self, message: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(OFFER_TITLE)
        dialog.setModal(False)
        layout = QVBoxLayout(dialog)
        label = QLabel(message)
        label.setWordWrap(True)
        label.setMinimumWidth(420)
        layout.addWidget(label)
        bar = QProgressBar()
        bar.setRange(0, 0)
        layout.addWidget(bar)
        dialog.show()
        self._ai_progress = dialog

    def _set_ai_progress(self, message: str) -> None:
        dialog = self._ai_progress
        if dialog is None or not isValid(dialog):
            return
        label = dialog.findChild(QLabel)
        if label is not None:
            label.setText(message)

    def _close_ai_progress(self) -> None:
        dialog = self._ai_progress
        self._ai_progress = None
        if dialog is not None and isValid(dialog):
            dialog.close()
            dialog.deleteLater()

    def _destroy_view(self):
        self._closed = True
        self.assistant_panel.clear_wait_facts()
        self.assistant_panel._batch.stop()
        self._filter_timer.stop()
        # Detach before native widget teardown can request virtual model
        # methods while Python is releasing the model wrapper.
        self.tree_panel.setModel(None)

    def closeEvent(self, event):
        if not self._closed:
            self._close()
        event.setAccepted(self._closed)

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 12)
        layout.setSpacing(10)
        header = QHBoxLayout()
        layout.addLayout(header)
        title = plain_label(APP_NAME)
        title.setFont(QFont("Segoe UI", 20, QFont.Weight.DemiBold))
        header.addWidget(title)
        header.addWidget(plain_label(APP_SUBTITLE))
        header.addStretch()
        self.drive_box = DriveBox()
        self.drive_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.drive_box.setAccessibleName("Drive to scan")
        self.drive_var = Field(self.drive_box)
        self.drive_box.currentTextChanged.connect(self._on_drive_changed)
        header.addWidget(self.drive_box)
        self.scan_button = Button("Scan drive")
        self.scan_button.setProperty("primary", True)
        self.scan_button.clicked.connect(self._start_scan)
        header.addWidget(self.scan_button)
        theme = QComboBox()
        theme.addItems(("System", "Light", "Dark"))
        theme.setAccessibleName("Color theme")
        theme.currentTextChanged.connect(self._theme)
        header.addWidget(theme)

        overview_host = QWidget()
        overview = QHBoxLayout(overview_host)
        overview.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(overview_host)
        self.drive_charts = QScrollArea()
        self.drive_charts.setWidgetResizable(True)
        self.drive_charts.setFrameShape(QFrame.Shape.NoFrame)
        self.drive_charts.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.drive_charts.setFixedHeight(153)
        chart_column = QVBoxLayout()
        chart_column.setSpacing(2)
        legend = QHBoxLayout()
        legend.addWidget(plain_label("Drive space"))
        for label, color in (("Used", "highlight"), ("Free", "mid")):
            swatch = QFrame()
            swatch.setFixedSize(9, 9)
            swatch.setStyleSheet(f"background: palette({color}); border-radius: 4px;")
            legend.addWidget(swatch)
            legend.addWidget(plain_label(label))
        legend.addStretch()
        chart_column.addLayout(legend)
        chart_column.addWidget(self.drive_charts)
        overview.addLayout(chart_column, 3)
        metrics = QFormLayout()
        metrics.setContentsMargins(20, 0, 0, 0)
        metrics.setVerticalSpacing(4)
        overview.addLayout(metrics, 1)
        self._info_drive_var = Field(plain_label("Drive analytics"))
        self._info_drive_var.widget.setFont(QFont("Segoe UI", 13, QFont.Weight.DemiBold))
        metrics.addRow(self._info_drive_var.widget)
        self._metric_vars = {}
        for key, label in (("capacity", "Capacity"), ("used", "Used"), ("free", "Free"),
                           ("logical", "File size (scan)"), ("allocated", "Space used (scan)")):
            field = Field(plain_label("—"))
            field.widget.setFont(QFont("Segoe UI", 11, QFont.Weight.DemiBold))
            metrics.addRow(label, field.widget)
            self._metric_vars[key] = field
        progress = QHBoxLayout()
        layout.addLayout(progress)
        self.progress_phase = Field(plain_label("Ready to scan"))
        self.progress_detail = Field(plain_label())
        self.progress_bar = Progress()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        progress.addWidget(self.progress_phase.widget)
        progress.addWidget(self.progress_bar, 1)
        progress.addWidget(self.progress_detail.widget)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)
        left = QWidget()
        explorer = QVBoxLayout(left)
        explorer_header = QHBoxLayout()
        explorer.addLayout(explorer_header)
        explorer_header.addWidget(plain_label("Drive contents"), 1)
        sort = QComboBox()
        sort.addItems(SORT_MODES)
        sort.setAccessibleName("Sort drive contents")
        self._sort_var = Field(sort)
        explorer_header.addWidget(sort)
        sort.currentTextChanged.connect(self._on_sort_changed)
        filter_row = QHBoxLayout()
        self.name_filter = QLineEdit()
        self.name_filter.setPlaceholderText("Filter file names")
        self.name_filter.setAccessibleName("Filter file names")
        self.name_filter.setClearButtonEnabled(True)
        filter_row.addWidget(self.name_filter, 1)
        explorer.addLayout(filter_row)
        self._filter_timer = QTimer(self, interval=180, singleShot=True)
        self._filter_timer.timeout.connect(self._apply_filters)
        self.name_filter.textChanged.connect(lambda _value: self._filter_timer.start())
        self.tree_panel = FileTree(left)
        self.tree_panel.setAccessibleName("Drive contents")
        self.tree_stack = QStackedWidget()
        self.tree_stack.addWidget(self.tree_panel)
        self.retained_tree = RetainedTree(self.tree_stack)
        self.retained_tree.setAccessibleName("Retained drive contents")
        self.tree_stack.addWidget(self.retained_tree)
        explorer.addWidget(self.tree_stack, 1)
        self.browse_status = plain_label()
        self.browse_status.setWordWrap(True)
        explorer.addWidget(self.browse_status)
        sort.setEnabled(False)
        self.tree_panel.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree_panel.customContextMenuRequested.connect(self._show_tree_menu)
        self.tree_panel.doubleClicked.connect(self._open_on_double_click)
        header_view = self.tree_panel.header()
        header_view.setSectionsClickable(True)
        header_view.sectionClicked.connect(self._sort_header)
        for sequence, callback in (
            (QKeySequence.StandardKey.Copy, self._copy_selection), (QKeySequence.StandardKey.Cut, self._cut_selection),
            (QKeySequence.StandardKey.Paste, self._paste_selection), ("Delete", self._recycle_selection),
            ("F2", self._rename_selection),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self.tree_panel)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(callback)
        self._changes_banner = ChangeBanner()
        changed = QHBoxLayout(self._changes_banner)
        self._changes_var = Field(plain_label())
        self._changes_var.widget.setWordWrap(True)
        changed.addWidget(self._changes_var.widget, 1)
        refresh = Button("Refresh analysis")
        refresh.clicked.connect(self._start_scan)
        changed.addWidget(refresh)
        explorer.addWidget(self._changes_banner)
        self._changes_banner.hide()
        split.addWidget(left)

        self.assistant_panel = Chat(self)
        split.addWidget(self.assistant_panel)
        split.setSizes([690, 750])
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        self.status_var = Field(plain_label("Discovering drives…"))
        layout.addWidget(self.status_var.widget)
        self._theme("System")

    def _load_volumes(self):
        self.scan_button.setEnabled(False)
        self.after(0, self._discover_volumes)

    def _discover_volumes(self):
        def worker():
            try:
                self._events.put(("volumes_loaded", list_ntfs_volumes(), None))
            except Exception as exc:
                self._events.put(("volumes_loaded", [], str(exc)))

        threading.Thread(target=worker, daemon=True, name="sage-drive-discovery").start()

    def _on_volumes_loaded(self, volumes, error):
        if self._closed:
            return
        self._set_volumes(volumes)
        self.scan_button.setEnabled(bool(volumes))
        self._render_drive_space()
        if self._drive_refresh_job is not None:
            self.after_cancel(self._drive_refresh_job)
            self._drive_refresh_job = None
        self._refresh_drive_space()
        if error:
            self.status_var.set("Could not enumerate NTFS drives.")
        elif volumes and self._result is None:
            self.status_var.set("Drive browser ready.")

    def _update_drive_info(self):
        volume = self._volumes.get(self.drive_var.get())
        if volume is None:
            self._clear_drive_info()
            return
        if self._result is not None and self._result.volume.drive == volume.drive:
            super()._update_drive_info()
            return
        self._info_drive_var.set(f"{volume.drive} drive analytics")
        capacity = self._drive_capacity.get(volume.drive)
        for index, key in enumerate(("capacity", "used", "free")):
            self._metric_vars[key].set(format_bytes(capacity[index]) if capacity else "Unavailable")
        for key in ("logical", "allocated"):
            self._metric_vars[key].set("—")

    def _render_drive_space(self):
        content = QWidget()
        charts = QHBoxLayout(content)
        charts.setContentsMargins(0, 0, 2, 0)
        charts.setSpacing(16)
        for volume in self._volumes.values():
            column = QVBoxLayout()
            column.setSpacing(3)
            capacity = self._drive_capacity.get(volume.drive)
            column.addWidget(DriveChart(capacity), 0, Qt.AlignmentFlag.AlignHCenter)
            select = Button(volume.drive)
            select.setAccessibleName(volume.display_name)
            select.setCheckable(True)
            select.setFlat(True)
            select.setChecked(self.drive_var.get() == volume.display_name)
            select.clicked.connect(lambda _checked=False, name=volume.display_name: self._select_drive_card(name))
            column.addWidget(select, 0, Qt.AlignmentFlag.AlignHCenter)
            free = f"{format_bytes(capacity[2])} free" if capacity and capacity[0] > 0 else "Unavailable"
            column.addWidget(plain_label(free), 0, Qt.AlignmentFlag.AlignHCenter)
            charts.addLayout(column, 1)
        if not self._volumes:
            charts.addWidget(plain_label("No drives available"))
        scroll = self.drive_charts.horizontalScrollBar().value()
        self.drive_charts.setWidget(content)
        self.drive_charts.horizontalScrollBar().setValue(scroll)
        self._drive_chart_content = content

    def _select_drive_card(self, name):
        if self.drive_box.isEnabled() and not self._file_operation_running:
            self.drive_var.set(name)
        self._on_drive_changed()

    def _start_scan(self):
        if not self._file_operation_running and self.drive_var.get() in self._volumes:
            self.assistant_panel.clear_scan_actions()
        super()._start_scan()
        self._sync_browser()

    def _scan_finished(self, result):
        super()._scan_finished(result)
        self._sync_browser()

    def _apply_filters(self):
        name = self.name_filter.text().strip().casefold()
        self.tree_panel.set_filter(name)
        self.retained_tree.set_filter(name)

    def _sync_browser(self):
        chosen = self._volumes.get(self.drive_var.get())
        active = self._result is not None and chosen is not None and self._result.volume.drive == chosen.drive
        self.tree_stack.setCurrentWidget(self.tree_panel if active else self.retained_tree)
        self._sort_var.widget.setEnabled(active)
        if active:
            self.browse_status.hide()
        else:
            self.retained_tree.show_drive(chosen.drive if chosen else None)
            scan = f" · Chat is using {self._result.volume.drive}" if self._result is not None else ""
            self.browse_status.setText(f"Retained index view{scan}")
            self.browse_status.setVisible(chosen is not None)

    def _rescan_after_operation(self):
        if self._result is not None:
            self.drive_var.set(self._result.volume.display_name)
        self._start_scan()

    def _on_drive_changed(self, *_args):
        if hasattr(self, "_drive_chart_content"):
            for button in self._drive_chart_content.findChildren(Button):
                button.setChecked(button.accessibleName() == self.drive_var.get())
        # The picker chooses the next scan. The current tree and reply stay
        # tied to the scan that produced them.
        self._update_drive_info()
        self._sync_browser()

    def _theme(self, name):
        scheme = {"System": Qt.ColorScheme.Unknown, "Light": Qt.ColorScheme.Light, "Dark": Qt.ColorScheme.Dark}[name]
        QGuiApplication.styleHints().setColorScheme(scheme)
        self.setStyleSheet(
            'QTreeView, QTextBrowser, QTextEdit, QLineEdit { border: 1px solid palette(mid); border-radius: 5px; }'
            'QPushButton[primary="true"]:enabled { background: palette(highlight); color: palette(highlighted-text);'
            '  border: 1px solid palette(highlight); border-radius: 5px; }'
            'QPushButton { padding: 5px 10px; }'
        )

    def _sort_header(self, column):
        if column == len(FileModel.HEADERS) - 1:
            self._messages.showinfo("File attributes", FileModel.ATTRIBUTE_HELP)
            return
        field = {0: "name", 1: "allocated", 2: "logical"}.get(column)
        if field:
            current = SORT_MODES[self._sort_var.get()]
            direction = "desc" if current == f"{field}_asc" else "asc"
            self._sync_sort(f"{field}_{direction}")

    def _on_tree_ask_sage(self, path):
        self.assistant_panel.set_selected_item(path)
        self.assistant_panel.question.setFocus()

    def _open_on_double_click(self, index):
        result = self.tree_panel.result
        if result and not result.records[index.internalId()].is_directory:
            self.tree_panel.clearSelection()
            self.tree_panel.setCurrentIndex(index.siblingAtColumn(0))
            self._open_selection()

    def _show_tree_menu(self, point):
        index = self.tree_panel.indexAt(point)
        if not index.isValid():
            return
        selection = self.tree_panel.selectionModel()
        if not selection.isRowSelected(index.row(), index.parent()):
            self.tree_panel.clearSelection()
            self.tree_panel.setCurrentIndex(index.siblingAtColumn(0))
        paths = self._selected_paths()
        global_point = self.tree_panel.viewport().mapToGlobal(point)
        event = SimpleNamespace(x_root=global_point.x(), y_root=global_point.y(),
                                state=int(bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)))
        self._show_sage_menu(event, paths, bool(paths) and not self._file_operation_running)

    def _show_sage_menu(self, event, paths, selected):
        menu = QMenu(self)
        generation = self._generation
        one = selected and len(paths) == 1
        same_folder = selected and len({ntpath.normcase(ntpath.dirname(path)) for path in paths}) == 1

        def command(label, callback, enabled=selected):
            action = menu.addAction(label)
            action.setEnabled(enabled)
            def invoke():
                if generation == self._generation and self._selected_paths() == paths:
                    callback()
            action.triggered.connect(invoke)

        command("Ask about this item", lambda: self._on_tree_ask_sage(paths[0]), one)
        menu.addSeparator()
        command("Open", self._open_selection)
        command("Show in Explorer", self._reveal_selection)
        command("Copy path", self._copy_path)
        menu.addSeparator()
        command("Copy", self._copy_selection)
        command("Cut", self._cut_selection)
        command("Paste", self._paste_selection, bool(self._clipboard_paths) and not self._file_operation_running)
        command("Copy to…", self._copy_to)
        command("Move to…", self._move_to)
        menu.addSeparator()
        command("Rename…", self._rename_selection, one)
        command("Send to Recycle Bin…", self._recycle_selection)
        command("Properties", self._properties_selection, one)
        if hasattr(event, "state"):
            command("More Windows options", lambda: self._show_native_menu(paths, event), same_folder)
        menu.exec(QPoint(event.x_root, event.y_root))
        menu.deleteLater()


def run():
    app = QApplication([])
    window = QtApplication()
    window.show()
    try:
        return app.exec()
    finally:
        if isValid(window):
            delete(window)
