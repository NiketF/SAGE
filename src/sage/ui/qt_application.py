"""Qt view of SAGE's existing scan, conversation and Windows actions."""

from __future__ import annotations

from contextlib import closing
from html import escape
import ntpath
from pathlib import Path
from queue import SimpleQueue
import sqlite3
import threading
from types import SimpleNamespace

from shiboken6 import delete, isValid

from PySide6.QtCore import QAbstractItemModel, QModelIndex, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QGuiApplication, QKeySequence, QPainter, QPalette, QPen, QShortcut, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSplitter, QStackedWidget,
    QSizePolicy, QStyle, QTextBrowser, QTextEdit, QTreeView, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .. import __version__
from ..config import APP_NAME, APP_SUBTITLE, MIN_WINDOW_SIZE, TREE_BATCH_SIZE, WINDOW_SIZE
from ..platform.windows.delete_access import windows_system_path
from ..platform.windows.drives import list_ntfs_volumes
from ..services.evidence import format_bytes
from ..services.cleanup import direct_cache_allowed
from ..services.local_ai import settings_links
from ..services.suggestions import apply_suggestion
from ..services.local_database import DriveIndex
from ..services.scan_changes import ScanChanges
from .application import SORT_MODES, SageController
from .markdown import markdown_spans
from .tree_data import TreeData


class WorkerEvents(SimpleQueue):
    """Wake the Qt event loop once for a burst of worker results."""

    def __init__(self, wake):
        super().__init__()
        self._lock = threading.Lock()
        self._wake = wake
        self._scheduled = False

    def put(self, event):
        with self._lock:
            if self._wake is None:
                return
            super().put(event)
            if not self._scheduled:
                self._scheduled = True
                self._wake()

    def resume(self):
        with self._lock:
            self._scheduled = not self.empty()
            if self._scheduled and self._wake is not None:
                self._wake()

    def stop(self):
        with self._lock:
            self._wake = None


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
        return self._visible.get(parent.internalPointer().frn, 0)

    def canFetchMore(self, parent):
        if self.result is None or not parent.isValid() or parent.column() != 0:
            return False
        frn = parent.internalPointer().frn
        count = len(self.result.children.get(frn, ()))
        if count and (self.name_filter):
            count = len(self._rows(frn))
        return self._visible.get(frn, 0) < count

    def fetchMore(self, parent):
        if self.canFetchMore(parent):
            self._load_to(parent, self._visible.get(parent.internalPointer().frn, 0) + TREE_BATCH_SIZE)

    def _load_to(self, parent, desired):
        frn = parent.internalPointer().frn
        first = self._visible.get(frn, 0)
        last = min(desired, len(self._rows(frn)))
        if last > first:
            self.beginInsertRows(parent, first, last - 1)
            self._visible[frn] = last
            self.endInsertRows()

    def hasChildren(self, parent=QModelIndex()):
        if self.result is None or parent.column() > 0:
            return False
        return not parent.isValid() or bool(self.result.children.get(parent.internalPointer().frn))

    def index(self, row, column, parent=QModelIndex()):
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        frn = self._rows(parent.internalPointer().frn)[row] if parent.isValid() else self.result.root_frn
        return self.createIndex(row, column, self.result.records[frn])

    def parent(self, index):
        if not index.isValid() or self.result is None or index.internalPointer().frn == self.result.root_frn:
            return QModelIndex()
        return self.for_frn(self.result.records[index.internalPointer().frn].parent_frn)

    def for_frn(self, frn, *, load=False):
        if self.result is None or frn not in self.result.records:
            return QModelIndex()
        if frn == self.result.root_frn:
            return self.createIndex(0, 0, self.result.records[frn])
        parent = self.result.records[frn].parent_frn
        self._rows(parent)
        row = self._positions[parent].get(frn)
        if row is None:
            return QModelIndex()
        if load and row >= self._visible.get(parent, 0):
            parent_index = self.for_frn(parent, load=True)
            if parent_index.isValid():
                self._load_to(parent_index, max(row + 1, TREE_BATCH_SIZE))
        return self.createIndex(row, 0, self.result.records[frn]) if row < self._visible.get(parent, 0) else QModelIndex()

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
        record = self.result.records[index.internalPointer().frn]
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
        self.expanded.connect(lambda index: self._expanded.add(index.internalPointer().frn))
        self.collapsed.connect(lambda index: self._expanded.discard(index.internalPointer().frn))

    @property
    def result(self):
        return self.files.result

    @property
    def changes(self):
        return self.files.changes

    def selected_frns(self):
        return [index.internalPointer().frn for index in self.selectionModel().selectedRows()]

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
    """Question box with Alt-triggered path suggestions."""

    def __init__(self, parent, submit, suggest=None):
        super().__init__(parent)
        self.submit = submit
        self._suggest = suggest
        self._fragment = None
        self._armed = False
        self._applying = False
        self._alt_completion = False
        self.setAcceptRichText(False)
        self.setObjectName("chatComposer")
        self.setPlaceholderText("Press Alt to mention a file or folder…")
        self.setToolTip("Type part of a name, then press Alt for file and folder suggestions.")
        self.setAccessibleName("Ask SAGE")
        self.setFixedHeight(48)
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
        if not self._alt_completion:
            self._timer.stop()
            self._popup.hide()
            self._armed = False
            return
        self._timer.start()

    def _refresh_suggestions(self):
        if self._applying or self._suggest is None or not self._alt_completion:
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
        parent = self._popup.parentWidget()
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
        self._alt_completion = False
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

    def keyPressEvent(self, event):
        enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self._popup.isVisible() and self._popup.count():
            if event.key() == Qt.Key.Key_Escape:
                self._alt_completion = False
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
            self._alt_completion = False
            self._popup.hide()
            self._armed = False
            self.submit()
            return
        alt = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        other_modifiers = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier
        if event.key() == Qt.Key.Key_Alt and not event.modifiers() & other_modifiers:
            self._alt_completion = True
            self._refresh_suggestions()
            event.accept()
            return
        if event.text() or event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self._alt_completion = alt and not bool(event.modifiers() & other_modifiers)
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key.Key_Alt:
            event.accept()
            return
        super().keyReleaseEvent(event)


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


class Chat(QWidget):
    _START_AI_HINT = "Load the local language model. Drive assessment also works offline."

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.request_workflow = "auto"
        self._selected = None
        self._quote = ""
        self._reply_start = None
        self._buffer = []
        self._chat_actions = {}
        self._cleanup_explanation_positions = {}
        self._next_action = 0
        self._ai_ready = False
        self._local_ai_state = "Loading"
        self._batch = QTimer(self, interval=32)
        self._batch.timeout.connect(self._flush)
        self._fact_timer = QTimer(self, interval=5000)
        self._fact_timer.timeout.connect(self._show_next_fact)
        self._facts_provider = None
        self._fact_index = 0

        panel = QVBoxLayout(self)
        panel.setContentsMargins(6, 0, 0, 0)
        surface = QFrame(self)
        surface.setObjectName("chatSurface")
        panel.addWidget(surface, 1)
        conversation = QVBoxLayout(surface)
        conversation.setContentsMargins(1, 1, 1, 1)
        conversation.setSpacing(0)
        header = QWidget(surface)
        header.setObjectName("chatHeader")
        conversation.addWidget(header)
        heading = QHBoxLayout(header)
        heading.setContentsMargins(14, 10, 14, 10)
        title = plain_label("SAGE Assistant")
        title.setFont(QFont("Segoe UI", 13, QFont.Weight.DemiBold))
        heading.addWidget(title, 1)
        self.model_status = Field(plain_label("Local AI: Loading"), self._model_status_changed)
        heading.addWidget(self.model_status.widget)
        self.start_ai = Button("Start AI")
        self.start_ai.setToolTip(self._START_AI_HINT)
        self.start_ai.clicked.connect(window._warm_ai)
        heading.addWidget(self.start_ai)
        self.start_ai.hide()
        self.assess = Button("Assess drive offline")
        self.assess.setToolTip("Review the scanned drive using local scan evidence. Ollama does not need to be online.")
        self.assess.clicked.connect(lambda: self.submit(
            "Assess the scanned drive: space distribution, supported cleanup options, impact and conclusion.", "assess",
        ))
        heading.addWidget(self.assess)
        self.latest = Button("↓")
        self.latest.setAccessibleName("Jump to latest")
        self.latest.setToolTip("Jump to latest")
        self.latest.clicked.connect(self.jump_latest)
        heading.addWidget(self.latest)
        self.transcript = QTextBrowser()
        self.transcript.setObjectName("chatTranscript")
        self.transcript.document().setDocumentMargin(14)
        self.transcript.setOpenLinks(False)
        self.transcript.setOpenExternalLinks(False)
        self.transcript.anchorClicked.connect(self._activate_chat_action)
        self.transcript.setAccessibleName("SAGE conversation")
        self.transcript.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.transcript.customContextMenuRequested.connect(self._transcript_menu)
        conversation.addWidget(self.transcript, 1)
        self._checks = Button("Checks")
        self._checks.setCheckable(True)
        self._checks.hide()
        self._check_labels = plain_label()
        self._check_labels.setWordWrap(True)
        self._check_labels.hide()
        self._checks.toggled.connect(self._check_labels.setVisible)
        conversation.addWidget(self._checks)
        conversation.addWidget(self._check_labels)
        self._check_history = []
        self._prompt_pills = QWidget(surface)
        self._prompt_layout = QGridLayout(self._prompt_pills)
        self._prompt_layout.setContentsMargins(12, 4, 12, 4)
        self._prompt_layout.setSpacing(4)
        conversation.addWidget(self._prompt_pills)
        self._prompt_pills.hide()
        footer = QWidget(surface)
        footer.setObjectName("chatFooter")
        conversation.addWidget(footer)
        composer = QVBoxLayout(footer)
        composer.setContentsMargins(12, 8, 12, 9)
        composer.setSpacing(6)
        self._fact_row = QFrame()
        self._fact_row.setObjectName("driveFacts")
        fact_layout = QHBoxLayout(self._fact_row)
        self._fact_text = plain_label()
        self._fact_text.setWordWrap(True)
        self._fact_text.setAccessibleName("Facts from the current drive scan")
        fact_layout.addWidget(self._fact_text, 1)
        self._next_fact = Button("Next fact")
        self._next_fact.clicked.connect(self._show_next_fact)
        fact_layout.addWidget(self._next_fact)
        composer.addWidget(self._fact_row)
        self._fact_row.hide()
        self.target = plain_label()
        self.target.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.target.setWordWrap(True)
        composer.addWidget(self.target)
        self.target.hide()
        self.actions_host = QWidget()
        self.actions = QHBoxLayout(self.actions_host)
        self.actions.setContentsMargins(0, 0, 0, 0)
        composer.addWidget(self.actions_host)
        self.actions_host.hide()
        self.selected = self._context_row(composer, self.clear_selected_item)
        self.quote = self._context_row(composer, self.clear_quote)
        input_row = QHBoxLayout()
        composer.addLayout(input_row)
        self.question = Composer(self, self.submit, self.window._path_suggestions)
        input_row.addWidget(self.question, 1)
        self.send = Button("Send")
        self.send.setProperty("primary", True)
        self.send.setMinimumHeight(36)
        self.send.clicked.connect(lambda: self.submit())
        input_row.addWidget(self.send, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.stop_button = Button("Stop")
        self.stop_button.clicked.connect(window._cancel_answer)
        self.stop_button.setEnabled(False)
        input_row.addWidget(self.stop_button, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.stop_button.hide()
        self.semantic_text = Field(plain_label(), self.model_status.widget.setToolTip)
        self.semantic_text.widget.hide()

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

    def set_scan_prompts(self, *, conversation):
        while self._prompt_layout.count():
            self._prompt_layout.takeAt(0).widget().deleteLater()
        self._prompt_pills.hide()
        if conversation is None or conversation.evidence is None:
            return
        result = conversation.result
        folders = [frn for frn in result.children.get(result.root_frn, ())
                   if frn in result.directory_sizes and result.directory_sizes[frn][1] > 0
                   and frn not in result.unresolved_frns and frn in result.records
                   and not result.records[frn].attributes & 0x400]
        folders.sort(key=lambda frn: (-result.directory_sizes[frn][1], result.records[frn].name.casefold()))
        templates = ('What can I delete in {}?', 'Which items in {} can I safely remove?')
        for row, frn in enumerate(folders[:3]):
            path = result.path_for(frn)
            if path is None:
                continue
            name = result.records[frn].name
            for column, template in enumerate(templates):
                prompt = template.format(f'"{path}"')
                display_name = name if len(name) < 19 else name[:16] + '…'
                button = Button(template.format(display_name))
                button.setAccessibleName(template.format(name))
                button.clicked.connect(lambda _checked=False, value=prompt:
                                       self.submit(value, use_selection=False))
                self._prompt_layout.addWidget(button, row, column)
                button.setToolTip(f'{path} · {format_bytes(result.directory_sizes[frn][1])}')
        self._prompt_pills.setVisible(self._prompt_layout.count() > 0 and self._reply_start is None)

    def submit(self, prompt=None, workflow="auto", *, use_selection=True):
        if not self.send.isEnabled():
            return
        typed = prompt is None
        prompt = (self.question.toPlainText() if typed else prompt).strip()
        self.question._popup.hide()
        self.question._armed = False
        if not prompt:
            return
        quote = self._quote
        self.clear_quote()
        if typed:
            self.question.clear()
        self.request_workflow = workflow
        self.jump_latest()
        self.write("You", f"> {quote}\n\n{prompt}" if quote else prompt)
        if use_selection:
            response = self.window._answer(prompt, quote)
        else:
            response = self.window._answer(prompt, quote, use_selection=False)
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
            gap = "" if self.transcript.document().isEmpty() else "\n\n"
            self._insert(f"{gap}**{speaker}**\n", formatted=True)
            self._insert(text, formatted=speaker == "SAGE")

    def _model_status_changed(self, value):
        self._local_ai_state = value.rsplit(": ", 1)[-1]
        self._ai_ready = self._local_ai_state == "Online"
        label = {"Online": "Ready", "Loading": "Starting…", "Unloaded": "Standing by", "Offline": "Offline"}
        self.model_status.widget.setText(f"Local AI: {label.get(self._local_ai_state, self._local_ai_state)}")
        self.start_ai.setText("Retry AI" if self._local_ai_state == "Offline" else "Start AI")
        self.start_ai.setVisible(self._local_ai_state in {"Unloaded", "Offline"})
        if self._local_ai_state in {"Loading", "Online"}:
            self.start_ai.setToolTip(self._START_AI_HINT)
        if self._reply_start is None:
            self.set_status("Ready for your question." if self._ai_ready else
                            "Select Start AI to load the model." if self._local_ai_state == "Unloaded" else
                            "Local AI is unavailable." if self._local_ai_state == "Offline" else "Loading local AI.")

    def set_status(self, phase):
        if phase.startswith("Local AI unavailable:"):
            self.start_ai.setToolTip(phase)
            if self._local_ai_state in {"Unloaded", "Offline"}:
                self.start_ai.setText("Retry AI")
        if not self._ai_ready and phase in {"Ready", "Ready for your question."}:
            state = self._local_ai_state
            phase = ("Loading local AI." if state == "Loading" else
                     "Select Start AI to load the model." if state == "Unloaded" else
                     "Local AI is unavailable.")
        self._phase = phase
        if self._reply_start is not None and (not self._check_history or phase != self._check_history[-1]):
            self._check_history.append(phase)
            self._checks.setText(phase if not self._checks.isChecked() else 'Hide checks')
            self._check_labels.setText('\n'.join(self._check_history))
            self._checks.show()
        if self._reply_start is not None and not self._reply_has_text:
            self._insert(f"*{phase}*", replace=True, formatted=True)

    def clear_wait_facts(self):
        self._fact_timer.stop()
        self._facts_provider = None
        self._fact_row.hide()

    def _show_next_fact(self):
        facts = self._facts_provider() if self._facts_provider else ()
        if not facts:
            self._fact_row.hide()
            return
        index = self._fact_index % len(facts)
        result = self.window._result
        if result is None:
            self._fact_row.hide()
            return
        self._fact_text.setText(f"{result.volume.drive} scan · {index + 1}/{len(facts)}\n{facts[index]}")
        self._next_fact.setVisible(len(facts) > 1)
        self._fact_row.show()
        self._fact_index += 1

    def begin_reply(self, facts_provider=None):
        self.set_reply_context(None, [])
        self._notices = []
        self._prompt_pills.hide()
        self._check_history.clear()
        self._checks.setChecked(False)
        self._reply_has_text = False
        self._reply_start = self._insert("\n\n**SAGE**\n", formatted=True)
        self._buffer.clear()
        self.set_status("Preparing your request…")
        self.send.setEnabled(False)
        self.assess.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.stop_button.show()
        self.clear_wait_facts()
        if facts_provider:
            self._facts_provider = facts_provider
            self._fact_index = 0
            self._fact_timer.start()

    def append_reply(self, text):
        if self._reply_start is not None:
            self._buffer.append(text)
            if not self._reply_has_text:
                if text.strip():
                    self._flush()
            elif not self._batch.isActive():
                self._batch.start()

    def _flush(self):
        self._batch.stop()
        if self._buffer:
            self._insert("".join(self._buffer), replace=not self._reply_has_text)
            self._reply_has_text = True
            self._buffer.clear()

    def reset_reply(self):
        self._buffer.clear()
        if self._reply_start is not None:
            self._reply_has_text = False
            self._insert(f"*{self._phase}*", replace=True, formatted=True)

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
        self.stop_button.hide()
        self._prompt_pills.setVisible(self._prompt_layout.count() > 0)
        self._checks.setText('Reply checks')
        self._checks.setChecked(False)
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
            label = action["label"] if question.startswith("show ") else f"Choose {question}"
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

    def add_cleanup_actions(self, suggestions, on_delete, *, show_details=True, track_explanations=False):
        def open_review(target):
            try:
                self.window._open_settings(target)
            except OSError:
                self.set_status("The review location could not be opened. Refresh the drive analysis.")

        for number, suggestion in enumerate(suggestions, 1):
            if show_details:
                self.write("SAGE", f"{number}. {format_bytes(suggestion.allocated)}  {suggestion.path}\n"
                           f"{suggestion.title}. {suggestion.reason}")
                if track_explanations:
                    cursor = QTextCursor(self.transcript.document())
                    cursor.movePosition(QTextCursor.MoveOperation.End)
                    cursor.setKeepPositionOnInsert(True)
                    self._cleanup_explanation_positions[suggestion.path] = cursor
            if suggestion.action == 'review_app' or suggestion.action.startswith("uninstall:"):
                link = settings_links("Installed apps")[0]
                label = link["label"]
                callback = lambda target=link["target"]: open_review(target)
            elif direct_cache_allowed(suggestion):
                label = "Permanently clear cache…"
                callback = lambda item=suggestion: on_delete(item)
            elif windows_system_path(suggestion.path):
                link = settings_links("Storage settings")[0]
                label = link["label"]
                callback = lambda target=link["target"]: open_review(target)
            else:
                label = "Show in Explorer"
                callback = lambda path=suggestion.path: self.window._reveal_path(path)
            if not show_details and len(suggestions) > 1:
                label = f"{number}. {label}"
            self._insert_action(label, callback, path=suggestion.path)

    def show_cleanup_explanation(self, path, text):
        cursor = self._cleanup_explanation_positions.pop(path, None)
        if cursor is not None:
            cursor.clearSelection()
            cursor.insertBlock()
            cursor.insertText(text, QTextCharFormat())

    def clear_scan_actions(self):
        self._cleanup_explanation_positions.clear()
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
            path = link.get("reveal_path")
            if path:
                self._insert_action(link["label"], lambda location=path: self.window._reveal_path(location), path=path)
            else:
                self._insert_action(link["label"], lambda target=link["target"]: on_open(target))


class QtApplication(QWidget, SageController):
    _worker_ready = Signal()

    def _new_event_queue(self):
        self._worker_ready.connect(self._consume_worker_events, Qt.ConnectionType.QueuedConnection)
        return WorkerEvents(self._worker_ready.emit)

    def _consume_worker_events(self):
        if self.winfo_exists():
            self._drain_events()

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {__version__} · {APP_SUBTITLE}")
        width, height = map(int, WINDOW_SIZE.split("x"))
        height += 120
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

    def _destroy_view(self):
        self._events.stop()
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
        for pane in (left, self.assistant_panel):
            policy = pane.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
            pane.setSizePolicy(policy)
            pane.setMinimumWidth(MIN_WINDOW_SIZE[0] // 3)
        split.setSizes([720, 720])
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        QTimer.singleShot(0, split, lambda: split.setSizes([split.width() // 2] * 2))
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
            'QFrame#chatSurface { background: palette(base); border: 1px solid palette(mid); border-radius: 9px; }'
            'QWidget#chatHeader { border-bottom: 1px solid palette(mid); }'
            'QTextBrowser#chatTranscript { border: 0; background: palette(base); }'
            'QFrame#driveFacts { background: palette(alternate-base); border: 1px solid palette(mid); border-radius: 6px; }'
            'QWidget#chatFooter { background: palette(window); border-top: 1px solid palette(mid); }'
            'QTextEdit#chatComposer { padding: 4px 6px; border-radius: 6px; }'
            'QTextEdit#chatComposer:focus { border-color: palette(highlight); }'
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
        if result and not result.records[index.internalPointer().frn].is_directory:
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
