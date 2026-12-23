"""Qt view of SAGE's existing scan, conversation and Windows actions."""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from html import escape
import ntpath
from queue import SimpleQueue
import threading
from types import SimpleNamespace

from shiboken6 import delete, isValid

from PySide6.QtCore import QAbstractItemModel, QModelIndex, QPoint, QRectF, QSettings, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QKeySequence, QPainter, QPalette, QShortcut, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSplitter, QStackedWidget,
    QSizePolicy, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTextBrowser, QTextEdit, QTreeView, QVBoxLayout, QWidget,
)

from ..config import APP_NAME, APP_SUBTITLE, MIN_WINDOW_SIZE, TREE_BATCH_SIZE, WINDOW_SIZE
from ..platform.windows.delete_access import windows_system_path
from ..platform.windows.drives import list_ntfs_volumes
from ..services.evidence import format_bytes
from ..services.cleanup import direct_cache_allowed
from ..services.conversation import DELETION_PAGE_SIZE
from ..services.local_ai import settings_links
from ..services.suggestions import apply_suggestion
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


class PromptButton(Button):
    def __init__(self, label):
        super().__init__(label)
        self._label = label
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        visible = self.fontMetrics().elidedText(
            self._label, Qt.TextElideMode.ElideRight, max(0, event.size().width() - 26),
        )
        self.setText(visible)


class ThemedComboBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(self.palette().color(QPalette.ColorRole.Text))
        x, y = self.width() - 10, self.height() // 2
        painter.drawLine(x - 3, y - 2, x, y + 1)
        painter.drawLine(x, y + 1, x + 3, y - 2)


class DriveBox(ThemedComboBox):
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
    rows_prepared = Signal(int, object, object)
    ASYNC_FOLDER_SIZE = 4096
    DISPLAY_CACHE_SIZE = 4096
    CHANGE_ROLE = Qt.ItemDataRole.UserRole + 1
    HEADERS = ("Name", "Space used", "File size", "Items", "Files", "Folders", "Attributes")

    def __init__(self, view):
        super().__init__(view)
        self.result = None
        self.changes = ScanChanges()
        self._sort_mode = "allocated_desc"
        self._children = {}
        self._positions = {}
        self._visible = {}
        self._display_cache = OrderedDict()
        self._row_jobs = {}
        self._row_revision = 0
        self._row_pool = None
        self.rows_prepared.connect(self._accept_rows, Qt.ConnectionType.QueuedConnection)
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
        self._display_cache.clear()
        self._discard_row_jobs()
        self._children.clear()
        self._positions.clear()
        self._visible.clear()
        self.endResetModel()

    @staticmethod
    def _prepare_rows(result, parent_id, name_filter, sort_mode):
        entries = result.children.get(parent_id, ())
        if parent_id == result.root_frn and result.volume.drive.upper() == "C:":
            entries = [frn for frn in entries if frn in result.records
                       and result.records[frn].name.split(":", 1)[0].casefold() != "$badclus"]
        if name_filter:
            records = result.records
            entries = [frn for frn in entries if frn in records
                       and (records[frn].is_directory or name_filter in records[frn].name.casefold())]
        rows = TreeData.sort_records(result, sort_mode, entries)
        return rows, {frn: row for row, frn in enumerate(rows)}

    def _rows(self, parent_id):
        if parent_id not in self._children:
            self._children[parent_id], self._positions[parent_id] = self._prepare_rows(
                self.result, parent_id, self.name_filter, self._sort_mode
            )
        return self._children[parent_id]

    def _request_rows(self, parent_id):
        if parent_id in self._row_jobs:
            return
        if self._row_pool is None:
            self._row_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sage-tree-order")
        revision = self._row_revision
        job = self._row_pool.submit(self._prepare_rows, self.result, parent_id, self.name_filter, self._sort_mode)
        self._row_jobs[parent_id] = job

        def deliver(done):
            if not done.cancelled():
                try:
                    self.rows_prepared.emit(revision, parent_id, done.result())
                except (RuntimeError, ValueError, KeyError):
                    # A closing model or replaced scan can discard this result.
                    return

        job.add_done_callback(deliver)

    def _accept_rows(self, revision, parent_id, prepared):
        if revision != self._row_revision or self.result is None:
            return
        self._row_jobs.pop(parent_id, None)
        if parent_id not in self._children:
            self._children[parent_id], self._positions[parent_id] = prepared
        parent = self.for_frn(parent_id)
        if parent.isValid() and not self._visible.get(parent_id):
            self._load_to(parent, TREE_BATCH_SIZE)

    def _discard_row_jobs(self):
        self._row_revision += 1
        for job in self._row_jobs.values():
            job.cancel()
        self._row_jobs.clear()

    def stop_row_workers(self):
        self._discard_row_jobs()
        if self._row_pool is not None:
            self._row_pool.shutdown(wait=False, cancel_futures=True)
            self._row_pool = None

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
        if frn in self._row_jobs:
            return False
        count = len(self._children.get(frn, self.result.children.get(frn, ())))
        return self._visible.get(frn, 0) < count

    def fetchMore(self, parent):
        if self.canFetchMore(parent):
            frn = parent.internalPointer().frn
            if frn not in self._children and len(self.result.children.get(frn, ())) >= self.ASYNC_FOLDER_SIZE:
                self._request_rows(frn)
                return
            self._load_to(parent, self._visible.get(frn, 0) + TREE_BATCH_SIZE)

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
                    return f"{caption} {'↑' if direction == 'asc' else '↓'}" if mode == field else caption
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
                if root:
                    return self.result.volume.display_name
                if not self.changes.stale and record.frn not in self.result.unresolved_frns:
                    return record.name
                return self._row_state(record)["text"]
            if not self.result.sizes_complete:
                return self._values(record)[index.column() - 1]
            values = self._display_cache.get(record.frn)
            if values is None:
                values = self._values(record)
                self._display_cache[record.frn] = values
                if len(self._display_cache) > self.DISPLAY_CACHE_SIZE:
                    self._display_cache.popitem(last=False)
            else:
                self._display_cache.move_to_end(record.frn)
            return values[index.column() - 1]
        if role == self.CHANGE_ROLE and index.column() == 0 and not root:
            if not self.changes.stale and record.frn not in self.result.unresolved_frns:
                return None
            return next(iter(self._row_state(record)["tags"]), None)
        if role == Qt.ItemDataRole.DecorationRole and index.column() == 0:
            return self.icons["drive" if root else "folder" if record.is_directory else "file"]
        if role == Qt.ItemDataRole.ToolTipRole:
            path = self.result.path_for(record.frn)
            return f"<qt>{escape(path)}</qt>" if path else None
        return None

    def sort_mode(self, mode):
        self.beginResetModel()
        self._sort_mode = mode
        self._discard_row_jobs()
        self._children.clear()
        self._positions.clear()
        self._visible.clear()
        self.endResetModel()


class ChangeStatusDelegate(QStyledItemDelegate):
    """Paint the change marker without changing the filename's normal color."""

    def paint(self, painter, option, index):
        if index.data(FileModel.CHANGE_ROLE) not in {"changed", "removed"}:
            super().paint(painter, option, index)
            return
        text = index.data()
        name, marker = (text or "").rsplit("  [", 1) if "  [" in (text or "") else ("", "")
        if marker not in {"Changed]", "Removed]"} or option.widget is None:
            super().paint(painter, option, index)
            return
        row = QStyleOptionViewItem(option)
        self.initStyleOption(row, index)
        style = row.widget.style()
        space = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, row, row.widget)
        row.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, row, painter, row.widget)
        painter.save()
        painter.setFont(row.font)
        metrics = row.fontMetrics
        suffix = "  [" + marker
        name = metrics.elidedText(name, Qt.TextElideMode.ElideRight,
                                  max(0, space.width() - metrics.horizontalAdvance(suffix) - 6))
        baseline = space.center().y() + (metrics.ascent() - metrics.descent()) // 2
        selected = bool(row.state & QStyle.StateFlag.State_Selected)
        painter.setClipRect(space)
        painter.setPen(row.palette.color(QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text))
        painter.drawText(space.left() + 3, baseline, name)
        background = row.palette.color(QPalette.ColorRole.Highlight if selected else QPalette.ColorRole.Base)
        painter.setPen(QColor("#ffd18a" if background.lightness() < 128 else "#794600"))
        painter.drawText(space.left() + 3 + metrics.horizontalAdvance(name), baseline, suffix)
        painter.restore()


class AllocationDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        model = index.model()
        parent = index.parent()
        result = model.result
        if not parent.isValid() or result is None or not result.sizes_complete:
            return
        record = index.internalPointer()
        total = result.directory_sizes.get(parent.internalPointer().frn, (0, 0))[1]
        size = (result.directory_sizes.get(record.frn, (0, 0))[1]
                if record.is_directory else record.allocated_size)
        if not total or not size:
            return
        width = max(0, option.rect.width() - 14)
        track = QRectF(option.rect.left() + 7, option.rect.bottom() - 4, width, 2)
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(option.palette.midlight())
        painter.drawRoundedRect(track, 1, 1)
        track.setWidth(min(1, size / total) * width)
        painter.setBrush(option.palette.highlight())
        painter.drawRoundedRect(track, 1, 1)
        painter.restore()


class FileTree(QTreeView):
    def __init__(self, parent):
        super().__init__(parent)
        self.files = FileModel(self)
        self.setModel(self.files)
        self.setItemDelegateForColumn(0, ChangeStatusDelegate(self))
        self.setItemDelegateForColumn(1, AllocationDelegate(self))
        self.setUniformRowHeights(True)
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QTreeView.SelectionMode.ExtendedSelection)
        self.setColumnWidth(0, 245)
        self._expanded = set()
        self._sorted_with_complete_sizes = False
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
        self._sorted_with_complete_sizes = False
        self.files.use_result(None)

    def show_result(self, result):
        self._expanded.clear()
        self._sorted_with_complete_sizes = result.sizes_complete
        self.files.use_result(result)
        self.expand(self.files.for_frn(result.root_frn))

    def refresh_loaded_rows(self):
        if (self.result and self.result.sizes_complete and not self._sorted_with_complete_sizes
                and not self.files._sort_mode.startswith("name")):
            self.apply_sort(self.files._sort_mode)
        else:
            self.viewport().update()

    def refresh_changes(self):
        self.viewport().update()

    def set_filter(self, name):
        self.files.name_filter = name
        self.apply_sort(self.files._sort_mode)

    def apply_sort(self, mode):
        from PySide6.QtCore import QItemSelectionModel

        selected = self.selected_frns()
        expanded = tuple(self._expanded)
        self.files.sort_mode(mode)
        self._sorted_with_complete_sizes = bool(self.result and self.result.sizes_complete)
        for frn in expanded:
            self.expand(self.files.for_frn(frn, load=True))
        for frn in selected:
            self.selectionModel().select(
                self.files.for_frn(frn, load=True), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
            )


class Composer(QTextEdit):
    """Question box with Alt-triggered path suggestions."""

    def __init__(self, parent, submit, suggest=None):
        super().__init__(parent)
        self.submit = submit
        self._suggest = suggest
        self._fragment = None
        self._suggestion_limit = 8
        self._armed = False
        self._applying = False
        self._alt_completion = False
        self.setAcceptRichText(False)
        self.setObjectName("chatComposer")
        self.setPlaceholderText("Ask about storage…")
        self.setToolTip("Enter to send · Shift+Enter for a new line · Alt to mention a file or folder")
        self.setToolTip("Type part of a name, then press Alt for file and folder suggestions.")
        self.setAccessibleName("Ask SAGE")
        self.setMinimumHeight(62)
        self.setMaximumHeight(74)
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

    def _refresh_suggestions(self, *, more=False):
        if self._applying or self._suggest is None or not self._alt_completion:
            self._popup.hide()
            self._armed = False
            return
        cursor = self.textCursor()
        if cursor.hasSelection():
            self._popup.hide()
            return
        previous_limit = self._suggestion_limit
        self._suggestion_limit = previous_limit + 32 if more else 8
        fragment, rows = self._suggest(self.toPlainText(), cursor.position(),
                                       limit=self._suggestion_limit + 1)
        self._fragment = fragment
        self._armed = False
        self._popup.clear()
        if not rows:
            self._popup.hide()
            return
        for row in rows[:self._suggestion_limit]:
            item = QListWidgetItem(row.path)
            item.setData(Qt.ItemDataRole.UserRole, row.path)
            item.setToolTip(row.path)
            self._popup.addItem(item)
        if len(rows) > self._suggestion_limit:
            self._popup.addItem(QListWidgetItem("Show more matches…"))
        self._place_suggestions()
        self._popup.raise_()
        self._popup.show()
        if more:
            self._popup.setCurrentRow(min(previous_limit, self._popup.count() - 1))
            self._armed = True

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
        if self._fragment is None:
            return
        if not path:
            self._refresh_suggestions(more=True)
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


class Chat(QWidget):
    shows_wait_facts = False
    _START_AI_HINT = "Load the local language model. Drive assessment also works offline."

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.request_workflow = "auto"
        self._selected = None
        self._quote = ""
        self._reply_start = None
        self._reply_started = False
        self._follow_reply = False
        self._prompt_round = 0
        self._previous_prompts = set()
        self._inline_app_actions = False
        self._finished_reply_span = None
        self._prompt_conversation = None
        self._buffer = []
        self._chat_actions = {}
        self._cleanup_explanation_positions = {}
        self._next_action = 0
        self._pagination_action = None
        self._ai_ready = False
        self._local_ai_state = "Loading"
        self._batch = QTimer(self, interval=48)
        self._batch.timeout.connect(self._flush)
        self._progress_fade = QVariantAnimation(self, duration=180)
        self._progress_fade.valueChanged.connect(self._tint_progress)

        panel = QVBoxLayout(self)
        panel.setContentsMargins(8, 0, 0, 0)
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
        title = plain_label("Assistant")
        title.setFont(QFont("Segoe UI", 13, QFont.Weight.DemiBold))
        heading.addWidget(title, 1)
        self.model_status = Field(plain_label("Local AI: Loading"), self._model_status_changed)
        heading.addWidget(self.model_status.widget)
        self.start_ai = Button("Start AI")
        self.start_ai.setToolTip(self._START_AI_HINT)
        self.start_ai.clicked.connect(window._warm_ai)
        heading.addWidget(self.start_ai)
        self.start_ai.hide()
        self.assess = Button("Assess drive")
        self.assess.setToolTip("Review the scanned drive using local scan evidence. Ollama does not need to be online.")
        self.assess.clicked.connect(lambda: self.submit(
            "Assess the scanned drive: space distribution, supported cleanup options, impact and conclusion.", "assess",
        ))
        heading.addWidget(self.assess)
        self.latest = Button("Latest ↓")
        self.latest.setAccessibleName("Jump to latest")
        self.latest.setToolTip("Jump to latest")
        self.latest.clicked.connect(self.jump_latest)
        heading.addWidget(self.latest)
        self.cleanup_progress = plain_label()
        self.cleanup_progress.setContentsMargins(14, 0, 14, 6)
        self.cleanup_progress.setWordWrap(True)
        self.cleanup_progress.hide()
        conversation.addWidget(self.cleanup_progress)
        self.transcript = QTextBrowser()
        self.transcript.setObjectName("chatTranscript")
        self.transcript.setFont(QFont("Segoe UI", 11))
        self.transcript.document().setDocumentMargin(14)
        scroll = self.transcript.verticalScrollBar()
        scroll.actionTriggered.connect(self._update_reply_follow)
        scroll.sliderMoved.connect(self._update_reply_follow)
        scroll.rangeChanged.connect(self._follow_transcript_range)
        self.transcript.setOpenLinks(False)
        self.transcript.setOpenExternalLinks(False)
        self.transcript.anchorClicked.connect(self._activate_chat_action)
        self.transcript.setAccessibleName("SAGE conversation")
        self.transcript.setPlaceholderText("After a scan, choose a suggested question or ask about a file, folder or drive.")
        self.transcript.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.transcript.customContextMenuRequested.connect(self._transcript_menu)
        conversation.addWidget(self.transcript, 1)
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
        hint = plain_label("Hold Alt to mention path")
        hint.setObjectName("composerHint")
        composer.addWidget(hint, alignment=Qt.AlignmentFlag.AlignLeft)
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
        if conversation is not self._prompt_conversation:
            self._prompt_round = 0
        self._prompt_conversation = conversation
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
        topics = (
            (("What can I delete in {}?", "Clean up {}"),
             ("Where are the easiest cleanup wins in {}?", "Clear space in {}"),
             ("What should I review before clearing space in {}?", "Review cleanup in {}")),
            (("Which subfolders account for most of the space in {}?", "Biggest folders in {}"),
             ("Are a few folders taking up most of the space in {}?", "Big folders in {}"),
             ("Where should I look first inside {} for large items?", "Find large items in {}")),
            (("Which file types take up the most space in {}?", "Top file types in {}"),
             ("Are there many small files or a few large files in {}?", "File sizes in {}"),
             ("How much disk space are the files in {} actually using?", "Disk use in {}")),
        )
        displayed = set()
        for column, templates in enumerate(topics):
            if not folders:
                break
            # Keep the first set largest-first and vary the folder/topic
            # combination in subsequent sets.
            for shift in range(len(templates)):
                frn = folders[(self._prompt_round + column) % min(3, len(folders))]
                path = result.path_for(frn)
                if not path:
                    continue
                name = result.records[frn].name
                template, label = templates[(self._prompt_round + shift) % len(templates)]
                prompt = template.format(f'"{path}"')
                if prompt in self._previous_prompts or prompt in displayed:
                    continue
                display = name if len(name) <= 14 else name[:13] + "…"
                button = PromptButton(label.format(display))
                button.setProperty("prompt", True)
                button.setAccessibleName(template.format(name))
                button.setToolTip(f'{path} · {format_bytes(result.directory_sizes[frn][1])}\n{template.format(name)}')
                button.clicked.connect(lambda _checked=False, value=prompt: self.submit(value, use_selection=False))
                self._prompt_layout.addWidget(button, 0, column)
                displayed.add(prompt)
                break
        if displayed:
            self._previous_prompts = displayed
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

    def _update_reply_follow(self, _action):
        bar = self.transcript.verticalScrollBar()
        self._follow_reply = bar.sliderPosition() >= bar.maximum() - 2

    def _follow_transcript_range(self, _minimum, maximum):
        if self._follow_reply:
            self.transcript.verticalScrollBar().setValue(maximum)

    def jump_latest(self):
        self._follow_reply = True
        bar = self.transcript.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _insert(self, text, *, replace=False, formatted=False):
        bar = self.transcript.verticalScrollBar()
        position = bar.value()
        follow = self._follow_reply
        cursor = QTextCursor(self.transcript.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.beginEditBlock()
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
        cursor.endEditBlock()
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
        if self._reply_start is not None and phase.startswith(('Local AI is adding explanations:', 'AI explanations ready:')):
            self.cleanup_progress.setText(phase)
            self.cleanup_progress.show()
        if self._reply_start is None or self._reply_started:
            return
        if not self._check_history or phase != self._check_history[-1]:
            if phase in self._check_history:
                return
            self._check_history.append(phase)
            self._show_reply_progress()

    def _show_reply_progress(self):
        self._progress_fade.stop()
        steps = self._check_history[-5:]
        progress = "\n".join(f"{'Done ·' if i < len(steps) - 1 else '•'}  {step}"
                             for i, step in enumerate(steps))
        end = self._insert(progress, replace=True)
        self._progress_line = (end - len(("•  " + steps[-1]).encode("utf-16-le")) // 2, end)
        palette = self.transcript.palette()
        self._progress_fade.setStartValue(palette.color(QPalette.ColorRole.PlaceholderText))
        self._progress_fade.setEndValue(palette.color(QPalette.ColorRole.Text))
        self._progress_fade.start()

    def _tint_progress(self, color):
        if self._reply_start is None or self._reply_started:
            return
        start, end = self._progress_line
        cursor = QTextCursor(self.transcript.document())
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        style = QTextCharFormat()
        style.setForeground(color)
        cursor.mergeCharFormat(style)

    def clear_wait_facts(self):
        # Shared controller hook. Qt leaves the composer clear while answering.
        self._progress_fade.stop()

    def begin_reply(self, facts_provider=None):
        self.cleanup_progress.hide()
        self.set_reply_context(None, [])
        self._notices = []
        self._inline_app_actions = False
        self._finished_reply_span = None
        self._prompt_pills.hide()
        self._check_history.clear()
        self._reply_has_text = False
        self._reply_started = False
        self.jump_latest()
        self._reply_start = self._insert("\n\n**SAGE**\n", formatted=True)
        self._buffer.clear()
        self.set_status("Preparing your request…")
        self.send.setEnabled(False)
        self.assess.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.stop_button.show()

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
            self._progress_fade.stop()
            self._insert("".join(self._buffer), replace=not self._reply_has_text)
            self._reply_has_text = True
            self._reply_started = True
            self._buffer.clear()

    def reset_reply(self):
        self._buffer.clear()
        if self._reply_start is not None:
            self._reply_has_text = False
            self._progress_fade.stop()
            if self.cleanup_progress.isHidden():
                self._insert("", replace=True)

    def finish_reply(self, message):
        self._batch.stop()
        self._buffer.clear()
        self.clear_wait_facts()
        if self._reply_start is not None:
            keep_review = message == "Answer stopped." and self._reply_started and not self.cleanup_progress.isHidden()
            if keep_review:
                message = "\n\nAI explanations stopped. The cleanup review is still available."
            end = self._insert(message, replace=not keep_review, formatted=True)
            self._finished_reply_span = (self._reply_start, end)
            self._reply_start = None
            for speaker, text in self._notices:
                self.write(speaker, text)
        self.send.setEnabled(True)
        self.assess.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.stop_button.hide()
        self.cleanup_progress.hide()
        self._prompt_round += 1
        self.set_scan_prompts(conversation=self._prompt_conversation)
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
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        if self._pagination_action:
            self._invalidate_chat_actions(keys={self._pagination_action})
            self._pagination_action = None
        current = self.window._conversation
        for action in actions[:8]:
            question = action["question"]
            label = action["label"] if question.startswith("show ") else f"Choose {question}"

            def invoke(q=question):
                if current is self.window._conversation:
                    self.submit(q, "next" if q == "show more" else "auto")

            if label.casefold() == "view more" and self._finished_reply_span is not None:
                end = self._finished_reply_span[1]
                scrollbar = self.transcript.verticalScrollBar()
                at_end = scrollbar.value() >= scrollbar.maximum() - 2
                self._pagination_action = self._insert_action(label, invoke, position_in_reply=end,
                                                              inline=True, separator="\n\n")
                if at_end:
                    scrollbar.setValue(scrollbar.maximum())
            else:
                self._button(self.actions, label, invoke)
        if self.actions.count():
            self.actions.addStretch(1)
        self.actions_host.setVisible(bool(self.actions.count()))

    def _insert_action(self, label, callback, *, path=None, inline=False, position_in_reply=None,
                       separator="  ·  "):
        # Only actions created from engine descriptors receive a link.
        self._next_action += 1
        key = f"sage-action:{self._next_action}"
        self._chat_actions[key] = (self.window._conversation, path, callback)
        bar = self.transcript.verticalScrollBar()
        position = bar.value()
        follow = self._follow_reply
        cursor = QTextCursor(self.transcript.document())
        if position_in_reply is None:
            cursor.movePosition(QTextCursor.MoveOperation.End)
        else:
            cursor.setPosition(position_in_reply)
            cursor.insertText(separator, QTextCharFormat())
        if not inline:
            cursor.insertBlock()
        style = QTextCharFormat()
        style.setAnchor(True)
        style.setAnchorHref(key)
        style.setForeground(self.transcript.palette().link())
        style.setFontUnderline(True)
        cursor.insertText(label, style)
        if not inline:
            cursor.insertBlock()
        cursor.setCharFormat(QTextCharFormat())
        bar.setValue(bar.maximum() if follow else position)
        return key

    def apply_transcript_palette(self, palette):
        self._progress_fade.stop()
        browser = self.transcript
        text = palette.color(QPalette.ColorRole.Text)
        background = palette.color(QPalette.ColorRole.Base)
        browser.setPalette(palette)
        browser.setStyleSheet(f"color: {text.name()}; background: {background.name()}; border: 0;")
        document = browser.document()
        cursor = QTextCursor(document)
        cursor.select(QTextCursor.SelectionType.Document)
        style = QTextCharFormat()
        style.setForeground(text)
        cursor.mergeCharFormat(style)
        style.setForeground(palette.link())
        block = document.begin()
        while block.isValid():
            links = []
            fragment = block.begin()
            while not fragment.atEnd():
                value = fragment.fragment()
                if value.charFormat().anchorHref() in self._chat_actions:
                    links.append((value.position(), value.length()))
                fragment += 1
            for start, length in links:
                cursor.setPosition(start)
                cursor.setPosition(start + length, QTextCursor.MoveMode.KeepAnchor)
                cursor.mergeCharFormat(style)
            block = block.next()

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
                if not show_details and self._finished_reply_span is not None:
                    self._inline_app_actions = True
                    if self._place_app_action(suggestion, label, callback):
                        self._place_app_action(suggestion, "Show in tree",
                                               lambda path=suggestion.path: self.window._select_tree_path(path))
                        continue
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
            if suggestion.action == 'review_app' or suggestion.action.startswith("uninstall:"):
                self._insert_action("Show in tree", lambda path=suggestion.path: self.window._select_tree_path(path),
                                    path=suggestion.path)

    def _place_app_action(self, suggestion, label, callback):
        return self._place_result_action(f"{suggestion.title} · {suggestion.path}",
                                         suggestion.path, label, callback)

    def _place_result_action(self, heading, path, label, callback):
        if self._finished_reply_span is None:
            return False
        start, end = self._finished_reply_span
        document = self.transcript.document()
        match = document.find(heading, start)
        if match.isNull() or match.selectionEnd() > end:
            return False
        match.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        length = document.characterCount()
        self._insert_action(label, callback, path=path, inline=True, position_in_reply=match.position())
        self._finished_reply_span = (start, end + document.characterCount() - length)
        return True

    def show_cleanup_explanation(self, path, text):
        cursor = self._cleanup_explanation_positions.pop(path, None)
        if cursor is not None:
            cursor.clearSelection()
            cursor.insertBlock()
            cursor.insertText(text, QTextCharFormat())

    def show_scan_caches(self, suggestions, on_delete, *, offset=0):
        if not suggestions:
            self.write("SAGE", "The C: scan found no recognized caches with measured space.")
            return

        if offset == 0:
            suggestions = tuple(sorted(suggestions, key=lambda item: (-item.allocated, item.path.casefold())))
        end = min(offset + DELETION_PAGE_SIZE, len(suggestions))
        heading = f"C: cache cleanup | Largest first | Showing {offset + 1}-{end} of {len(suggestions)}"
        if offset == 0:
            browsers = sum(item.title in {"Browser cache", "Firefox cache"} for item in suggestions)
            heading += f"\nBrowser locations: {browsers} | Other cache and temporary locations: {len(suggestions) - browsers}"
        self.write("SAGE", heading)
        for item in suggestions[offset:end]:
            self._insert(f"\n\n{item.title} | {format_bytes(item.allocated)}\n{item.path}")
            if direct_cache_allowed(item):
                self._insert("  |  ")
                self._insert_action("Delete cache contents...", lambda candidate=item: on_delete(candidate),
                                    path=item.path, inline=True)
            elif item.action == "windows_cache":
                def open_storage():
                    try:
                        self.window._open_settings(settings_links("Storage settings")[0]["target"])
                    except OSError:
                        self.set_status("Could not open Windows Storage settings.")
                self._insert("  |  ")
                self._insert_action("Open Storage settings", open_storage, path=item.path, inline=True)
            else:
                self._insert(f"\nNo direct delete: {item.reason}")

        if end < len(suggestions):
            def next_page():
                if getattr(self.window, "_assistant_busy", False):
                    self.set_status("Wait for the current answer before showing more caches.")
                    return
                self._invalidate_chat_actions(keys={more})
                changes = self.window.tree_panel.changes
                remaining = suggestions[:end] + tuple(item for item in suggestions[end:]
                                                       if not changes.affected(item.path))
                if len(remaining) > end:
                    self.show_scan_caches(remaining, on_delete, offset=end)
                else:
                    self.set_status("No more unchanged caches in this scan.")
            self._insert("\n\n")
            more = self._insert_action("View more", next_page, inline=True)

    def clear_scan_actions(self):
        self._cleanup_explanation_positions.clear()
        self._invalidate_chat_actions()
        self.set_reply_context(None, [])

    def _invalidate_chat_actions(self, changes=None, *, keys=None):
        invalid = {key for key, (_, path, _) in self._chat_actions.items()
                   if (keys is None or key in keys)
                   and (changes is None or (path is not None and changes.affected(path)))}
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
            if self._inline_app_actions and link.get("target") == "ms-settings:appsfeatures":
                continue
            tree_path = link.get("tree_path")
            if tree_path:
                self._place_result_action(f"{tree_path} (", tree_path, link["label"],
                                          lambda location=tree_path: self.window._select_tree_path(location))
                continue
            path = link.get("reveal_path")
            if path:
                self._insert_action(link["label"], lambda location=path: self.window._reveal_path(location), path=path)
            else:
                self._insert_action(link["label"], lambda target=link["target"]: on_open(target))


class DriveCapacityStrip(QScrollArea):
    """Read-only, comparable space summaries for detected drives."""

    def __init__(self):
        super().__init__()
        self.setObjectName("driveCapacityStrip")
        self.setAccessibleName("Drive capacity summaries")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(57)
        content = QWidget()
        content.setObjectName("driveCapacityContent")
        self._row = QHBoxLayout(content)
        self._row.setContentsMargins(4, 2, 4, 2)
        self._row.setSpacing(6)
        self._row.addStretch(1)
        self._cards = {}
        self.setWidget(content)
        self.hide()

    def set_drives(self, volumes, capacities):
        names = tuple(volume.drive for volume in volumes)
        if tuple(self._cards) != names:
            for card, _, _ in self._cards.values():
                self._row.removeWidget(card)
                card.deleteLater()
            self._cards.clear()
            for volume in volumes:
                card = QFrame()
                card.setObjectName("driveCapacityCard")
                layout = QVBoxLayout(card)
                layout.setContentsMargins(8, 3, 8, 4)
                layout.setSpacing(3)
                label = plain_label()
                bar = QProgressBar()
                bar.setObjectName("capacityBar")
                bar.setTextVisible(False)
                bar.setRange(0, 1000)
                bar.setFixedHeight(5)
                layout.addWidget(label)
                layout.addWidget(bar)
                self._row.insertWidget(self._row.count() - 1, card)
                self._cards[volume.drive] = (card, label, bar)
        for volume in volumes:
            card, label, bar = self._cards[volume.drive]
            size = capacities.get(volume.drive)
            if size and size[0] > 0:
                total, used, free = size
                label.setText(f"{volume.drive}  {format_bytes(free)} free")
                bar.setValue(max(0, min(1000, round(used * 1000 / total))))
                details = f"{volume.display_name}\nFree: {format_bytes(free)}\nTotal: {format_bytes(total)}"
            else:
                label.setText(f"{volume.drive}  ·  —")
                bar.setValue(0)
                details = f"{volume.display_name}\nCapacity unavailable"
            card.setToolTip(details)
            card.setAccessibleName(details.replace("\n", ". "))
        self.setVisible(bool(names))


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
        self.setWindowTitle(f"{APP_NAME} · {APP_SUBTITLE}")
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
        self.tree_panel.files.stop_row_workers()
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
        header.addStretch(1)
        self._drive_capacity_strip = DriveCapacityStrip()
        header.addWidget(self._drive_capacity_strip, 3)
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
        self._theme_settings = QSettings("SAGE", "SAGE")
        self.theme_box = ThemedComboBox()
        self.theme_box.addItems(("System", "Light", "Dark"))
        self.theme_box.setAccessibleName("Color theme")
        stored_theme = self._theme_settings.value("appearance/theme", "System")
        self.theme_box.setCurrentText(stored_theme if stored_theme in {"System", "Light", "Dark"} else "System")
        self.theme_box.currentTextChanged.connect(self._select_theme)
        header.addWidget(self.theme_box)

        overview_host = QFrame()
        overview_host.setObjectName("driveOverview")
        overview = QVBoxLayout(overview_host)
        overview.setContentsMargins(14, 10, 14, 10)
        overview.setSpacing(6)
        self._drive_overview = overview_host
        overview_host.hide()
        self._drive_heading = plain_label()
        self._drive_heading.setFont(QFont("Segoe UI", 12, QFont.Weight.DemiBold))
        overview.addWidget(self._drive_heading)
        self._capacity_bar = QProgressBar()
        self._capacity_bar.setObjectName("capacityBar")
        self._capacity_bar.setAccessibleName("Drive space used")
        self._capacity_bar.setRange(0, 1000)
        self._capacity_bar.setTextVisible(False)
        self._capacity_bar.setFixedHeight(8)
        overview.addWidget(self._capacity_bar)
        self._capacity_summary = plain_label()
        self._capacity_summary.setWordWrap(True)
        overview.addWidget(self._capacity_summary)
        progress = QHBoxLayout()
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
        explorer.setContentsMargins(0, 0, 0, 0)
        explorer.setSpacing(8)
        explorer.addWidget(overview_host)
        explorer.addLayout(progress)
        explorer_header = QHBoxLayout()
        explorer.addLayout(explorer_header)
        explorer_title = plain_label("Drive contents")
        explorer_title.setFont(QFont("Segoe UI", 13, QFont.Weight.DemiBold))
        explorer_header.addWidget(explorer_title, 1)
        sort = ThemedComboBox()
        sort.addItems(SORT_MODES)
        sort.setCurrentText("Space Used: Largest first")
        sort.setAccessibleName("Sort drive contents")
        self._sort_var = Field(sort)
        explorer_header.addWidget(sort)
        sort.currentTextChanged.connect(self._on_sort_changed)
        filter_row = QHBoxLayout()
        self.name_filter = QLineEdit()
        self.name_filter.setPlaceholderText("Filter by file or folder name")
        self.name_filter.setAccessibleName("Filter file names")
        self.name_filter.setClearButtonEnabled(True)
        filter_row.addWidget(self.name_filter, 1)
        explorer.addLayout(filter_row)
        self._filter_timer = QTimer(self, interval=180, singleShot=True)
        self.name_filter.setEnabled(False)
        self._filter_timer.timeout.connect(self._apply_filters)
        self.name_filter.textChanged.connect(lambda _value: self._filter_timer.start())
        self.tree_panel = FileTree(left)
        self.tree_panel.setAccessibleName("Drive contents")
        for column in (3, 4, 5, 6):
            self.tree_panel.setColumnHidden(column, True)
        self.tree_panel.header().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree_panel.header().customContextMenuRequested.connect(self._show_columns)
        self.tree_panel.setToolTip("Space used is the size on disk. Right-click an item for file actions.")
        self.tree_stack = QStackedWidget()
        self.tree_stack.addWidget(self.tree_panel)
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_title = plain_label("Explore your drive")
        empty_title.setFont(QFont("Segoe UI", 15, QFont.Weight.DemiBold))
        empty_text = plain_label("Choose a drive and select Scan drive to see what takes up space.")
        empty_text.setWordWrap(True)
        for label in (empty_title, empty_text):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_layout.addWidget(label)
        self.tree_stack.addWidget(empty)
        self._empty_tree = empty
        self.tree_stack.setCurrentWidget(empty)
        explorer.addWidget(self.tree_stack, 1)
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
            ("Shift+Delete", self._permanent_delete_selection), ("F2", self._rename_selection),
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
        self.assistant_panel.assess.setEnabled(False)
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
        self._theme(self.theme_box.currentText())
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._system_scheme_changed, Qt.ConnectionType.QueuedConnection)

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
        self._drive_overview.setVisible(volume is not None)
        if volume is None:
            return
        self._drive_heading.setText(volume.display_name)
        capacity = self._drive_capacity.get(volume.drive)
        self._capacity_bar.setVisible(bool(capacity and capacity[0] > 0))
        if capacity and capacity[0] > 0:
            total, used, free = capacity
            self._capacity_bar.setValue(max(0, min(1000, round(1000 * used / total))))
            self._capacity_summary.setText(
                f"{format_bytes(used)} used   ·   {format_bytes(free)} free   ·   {format_bytes(total)} capacity"
            )
        else:
            self._capacity_summary.setText("Reading drive capacity…")

    def _clear_drive_info(self):
        self._update_drive_info()

    def _render_drive_space(self):
        self._drive_capacity_strip.set_drives(tuple(self._volumes.values()), self._drive_capacity)

    def _start_scan(self):
        if not self._file_operation_running and self.drive_var.get() in self._volumes:
            self.assistant_panel.clear_scan_actions()
            if self.assistant_panel._reply_start is None:
                self.assistant_panel.jump_latest()
        super()._start_scan()
        self._sync_browser()

    def _scan_finished(self, result):
        super()._scan_finished(result)
        self._sync_browser()

    def _apply_filters(self):
        name = self.name_filter.text().strip().casefold()
        self.tree_panel.set_filter(name)

    def _sync_browser(self):
        chosen = self._volumes.get(self.drive_var.get())
        active = self._result is not None and chosen is not None and self._result.volume.drive == chosen.drive
        self.tree_stack.setCurrentWidget(self.tree_panel if active else self._empty_tree)
        self.name_filter.setEnabled(active)
        self.assistant_panel.assess.setEnabled(self._result is not None)
        self._sort_var.widget.setEnabled(active)

    def _select_tree_path(self, path):
        result = self._result
        evidence = self._conversation.evidence
        if result is None or result is not self.tree_panel.result or evidence is None or evidence.result is not result:
            return
        entry = evidence.inspect(path)
        if entry.get("kind") != "folder" or self.tree_panel.changes.is_removed(path):
            self.status_var.set("This folder is unavailable in the current tree.")
            return
        if self.drive_var.get() != result.volume.display_name:
            self.drive_var.set(result.volume.display_name)
        index = self.tree_panel.files.for_frn(entry["frn"], load=True)
        if not index.isValid():
            self.status_var.set("This folder is unavailable in the current tree.")
            return
        parents = []
        parent = index.parent()
        while parent.isValid():
            parents.append(parent)
            parent = parent.parent()
        for parent in reversed(parents):
            self.tree_panel.expand(parent)
        self.tree_panel.setCurrentIndex(index)
        self.tree_panel.scrollTo(index, QTreeView.ScrollHint.PositionAtCenter)
        self.tree_panel.setFocus()

    def _rescan_after_operation(self):
        if self._result is not None:
            self.drive_var.set(self._result.volume.display_name)
        self._start_scan()

    def _on_drive_changed(self, *_args):
        # The picker chooses the next scan. The current tree and reply stay
        # tied to the scan that produced them.
        self._update_drive_info()
        self._sync_browser()

    def _select_theme(self, name):
        self._theme_settings.setValue("appearance/theme", name)
        self._theme(name)

    def _system_scheme_changed(self, _scheme):
        dark = QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
        if not self._closed and self._theme_mode == "System" and dark != self._dark_theme:
            self._theme("System")

    def _theme(self, name):
        scheme = {"System": Qt.ColorScheme.Unknown, "Light": Qt.ColorScheme.Light, "Dark": Qt.ColorScheme.Dark}[name]
        chat = self.assistant_panel
        browser = chat.transcript
        bar = browser.verticalScrollBar()
        top = browser.cursorForPosition(QPoint(0, 0))
        top_y = browser.cursorRect(top).top()
        at_latest = bar.value() >= bar.maximum() - 2
        hints = QGuiApplication.styleHints()
        # Set the explicit scheme first, then apply the same palette for
        # system dark and manually selected Dark.
        self._theme_mode = name
        self._dark_theme = name == "Dark" or (name == "System" and hints.colorScheme() == Qt.ColorScheme.Dark)
        hints.setColorScheme(scheme)
        dark = name == "Dark" or (name == "System" and hints.colorScheme() == Qt.ColorScheme.Dark)
        self._dark_theme = dark
        palette = QPalette()
        for role, light, night in (
            ("Window", "#f3f5f8", "#1c2026"),
            ("Base", "#ffffff", "#232932"),
            ("AlternateBase", "#f7f9fc", "#29303a"),
            ("Button", "#ffffff", "#29303a"),
            ("Text", "#182434", "#eef2f8"),
            ("WindowText", "#182434", "#eef2f8"),
            ("ButtonText", "#182434", "#eef2f8"),
            ("Mid", "#cbd3df", "#465263"),
            ("Midlight", "#e3eaf3", "#343f4e"),
            ("Highlight", "#175dc2", "#8bb9ff"),
            ("HighlightedText", "#ffffff", "#131e2b"),
            ("Link", "#1554ac", "#a2c7ff"),
            ("PlaceholderText", "#586676", "#a7b3c4"),
        ):
            palette.setColor(getattr(QPalette.ColorRole, role), QColor(night if dark else light))
        self.setStyleSheet("")
        QApplication.setPalette(palette)
        self.setStyleSheet(
            'QTreeView, QTextBrowser, QTextEdit, QLineEdit { border: 1px solid palette(mid); border-radius: 5px; }'
            'QFrame#chatSurface { background: palette(base); border: 1px solid palette(mid); border-radius: 9px; }'
            'QFrame#driveOverview { background: palette(base); border: 1px solid palette(mid); border-radius: 8px; }'
            'QProgressBar#capacityBar { background: palette(midlight); border: 0; border-radius: 4px; }'
            'QProgressBar#capacityBar::chunk { background: palette(highlight); border-radius: 4px; }'
            'QComboBox { padding: 4px 8px; color: palette(text); background: palette(base); border: 1px solid palette(mid); border-radius: 5px; }'
            'QComboBox::drop-down { border: 0; background: palette(alternate-base); width: 20px; }'
            'QComboBox::down-arrow { image: none; }'
            'QComboBox QAbstractItemView { color: palette(text); background: palette(base); selection-background-color: palette(highlight); selection-color: palette(highlighted-text); }'
            'QHeaderView { background: palette(alternate-base); }'
            'QHeaderView::section { padding: 5px 7px; color: palette(text); background: palette(alternate-base); border: 0; border-bottom: 1px solid palette(mid); border-right: 1px solid palette(mid); }'
            'QScrollBar:vertical { width: 11px; background: palette(base); }'
            'QScrollBar:horizontal { height: 8px; background: palette(base); }'
            'QScrollBar::handle { background: palette(mid); border-radius: 4px; min-height: 24px; min-width: 24px; }'
            'QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }'
            'QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }'
            'QProgressBar { background: palette(midlight); color: palette(text); border: 0; border-radius: 4px; }'
            'QProgressBar::chunk { background: palette(highlight); border-radius: 4px; }'
            'QLabel#composerHint { color: palette(text); background: palette(alternate-base); border: 1px solid palette(mid); border-radius: 4px; padding: 2px 5px; }'
            'QWidget#chatHeader { background: palette(alternate-base); border-bottom: 1px solid palette(mid); }'
            'QScrollArea#driveCapacityStrip, QWidget#driveCapacityContent { background: palette(window); }'
            'QFrame#driveCapacityCard { background: palette(base); border: 1px solid palette(mid); border-radius: 5px; }'
            'QPushButton[prompt="true"] { background: palette(base); border: 1px solid palette(mid); border-radius: 12px; }'
            'QPushButton[prompt="true"]:hover, QPushButton[prompt="true"]:focus { border-color: palette(highlight); }'
            'QLineEdit { padding: 4px 7px; }'
            'QTreeView::item { min-height: 23px; }'
            'QTextBrowser#chatTranscript { border: 0; background: palette(base); }'
            'QWidget#chatFooter { background: palette(window); border-top: 1px solid palette(mid); }'
            'QTextEdit#chatComposer { padding: 4px 6px; border-radius: 6px; }'
            'QTextEdit#chatComposer:focus { border-color: palette(highlight); }'
            'QPushButton[primary="true"]:enabled { background: palette(highlight); color: palette(highlighted-text);'
            '  border: 1px solid palette(highlight); border-radius: 5px; }'
            'QPushButton { padding: 6px 12px; border: 1px solid palette(mid); border-radius: 6px; background: palette(base); }'
            'QPushButton:hover:enabled, QPushButton:focus { border-color: palette(highlight); }'
            'QPushButton:pressed { background: palette(alternate-base); }'
            'QPushButton:disabled { color: palette(mid); background: palette(window); }'
            'QTreeView { background: palette(base); alternate-background-color: palette(alternate-base); }'
        )
        chat.apply_transcript_palette(QApplication.palette())
        if at_latest and chat._follow_reply:
            bar.setValue(bar.maximum())
        else:
            bar.setValue(bar.value() + browser.cursorRect(top).top() - top_y)

    def _show_columns(self, point):
        header = self.tree_panel.header()
        menu = QMenu(self)
        for column, name in enumerate(FileModel.HEADERS[1:], 1):
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(not header.isSectionHidden(column))
            action.toggled.connect(lambda shown, index=column: header.setSectionHidden(index, not shown))
        menu.exec(header.viewport().mapToGlobal(point))
        menu.deleteLater()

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
        self._fresh_selection = path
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
        command("Delete permanently…\tShift+Delete", self._permanent_delete_selection)
        command("Properties", self._properties_selection, one)
        if hasattr(event, "state"):
            command("More Windows options", lambda: self._show_native_menu(paths, event), same_folder)
        menu.exec(QPoint(event.x_root, event.y_root))
        menu.deleteLater()


def run():
    from ..services import index_location

    index_location.current = index_location.choose_index_location(index_location.profile_folder())
    app = QApplication([])
    app.setStyle("Fusion")
    window = QtApplication()
    window.assistant_panel.write("SAGE", index_location.startup_message(index_location.current))
    window.show()
    try:
        return app.exec()
    finally:
        if isValid(window):
            delete(window)
