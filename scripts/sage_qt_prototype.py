"""Optional PySide6 SAGE prototype. Run with --help for live and replay modes."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import threading
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sage.models import FileRecord, ScanResult, VolumeInfo
from sage.services.conversation import DriveAssistant
from sage.services.evidence import format_bytes
from sage.services.local_database import DriveIndex

PAGE_SIZE = 250


def read_only(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def load_snapshot(path, drive):
    """Restore the retained evidence without substituting current disk metadata."""
    with closing(read_only(path)) as db, db:
        db.execute("BEGIN")
        scan = db.execute(
            "SELECT scanned_at,label,filesystem,root_frn,size_errors FROM scans WHERE drive=?",
            (drive,),
        ).fetchone()
        if scan is None:
            raise ValueError(f"No retained snapshot for {drive}.")
        scanned_at, label, filesystem, root, errors = scan
        records, children = {}, defaultdict(list)
        for frn, parent, name, attrs, logical, allocated, ready, error in db.execute(
            "SELECT frn,parent_frn,name,attributes,logical_size,allocated_size,size_ready,size_error "
            "FROM records WHERE drive=?", (drive,),
        ):
            record = FileRecord(int(frn), int(parent), name, attrs, logical, allocated, error, bool(ready))
            records[record.frn] = record
            if record.frn != int(root):
                children[record.parent_frn].append(record.frn)
        stats, sizes = {}, {}
        for frn, items, files, folders, logical, allocated in db.execute(
            "SELECT frn,items,files,folders,logical_size,allocated_size FROM directories WHERE drive=?",
            (drive,),
        ):
            stats[int(frn)] = (items, files, folders)
            sizes[int(frn)] = (logical, allocated)
    return ScanResult(
        VolumeInfo(drive, label, filesystem), records, dict(children), int(root),
        stats=stats, directory_sizes=sizes, scanned_at=datetime.fromisoformat(scanned_at),
        size_errors=errors, sizes_complete=int(root) in sizes,
    )


def play_recording(events, schedule, handle, active):
    started = monotonic()
    iterator = iter(events)

    def next_event():
        event = next(iterator, None)
        if event is None or not active():
            return
        delay, kind, value = event
        def deliver():
            if active():
                handle(kind, value)
                next_event()
        schedule(max(0, round((started + delay - monotonic()) * 1000)), deliver)

    next_event()


def tk_replay(recording):
    import tkinter as tk
    from sage.ui.assistant_panel import AssistantPanel

    root = tk.Tk()
    root.title("SAGE · Tk reply replay")
    root.geometry("760x660")
    generation = 0
    first_received = None

    def stop():
        nonlocal generation
        generation += 1
        panel.finish_reply("Answer stopped.")

    def replay(question, _quote):
        nonlocal generation, first_received
        generation += 1
        first_received = None
        current = generation
        panel.begin_reply()
        def token(value):
            nonlocal first_received
            if first_received is None:
                first_received = monotonic()
            panel.append_reply(value)

        handlers = {"token": token, "reset": lambda _: panel.reset_reply(),
                    "final": panel.finish_reply, "status": panel.set_status}
        play_recording(recording["events"], root.after,
                       lambda kind, value: handlers.get(kind, lambda _: None)(value),
                       lambda: generation == current)
        return None

    panel = AssistantPanel(root, replay, on_cancel=stop)
    panel.pack(fill="both", expand=True)
    render = panel._render_reply
    reported_generation = None

    def measured_render(*args, **kwargs):
        nonlocal reported_generation
        render(*args, **kwargs)
        if first_received is not None and reported_generation != generation:
            reported_generation = generation
            print(f"Tk first chunk to widget: {(monotonic() - first_received) * 1000:.1f} ms", flush=True)

    panel._render_reply = measured_render
    panel.question.insert("1.0", recording["question"])
    root.mainloop()


def qt_window(options, recording):
    from PySide6.QtCore import QObject, Qt, QTimer, Signal
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import (
        QApplication, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton,
        QSplitter, QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
    )

    class Updates(QObject):
        event = Signal(int, str, str)

    app = QApplication(sys.argv[:1])
    window = QWidget()
    window.setWindowTitle("SAGE · Qt prototype")
    window.resize(1120, 700)
    layout = QVBoxLayout(window)
    split = QSplitter()
    layout.addWidget(split)
    browser, conversation = QWidget(), QWidget()
    split.addWidget(browser)
    split.addWidget(conversation)
    split.setSizes([410, 710])
    left, right = QVBoxLayout(browser), QVBoxLayout(conversation)
    drives = QComboBox()
    left.addWidget(QLabel("Retained file index"))
    left.addWidget(drives)
    tree = QTreeWidget()
    tree.setHeaderLabels(["Name", "Size on disk"])
    tree.header().resizeSection(0, 250)
    left.addWidget(tree)
    transcript = QTextEdit(readOnly=True)
    right.addWidget(transcript)
    status = QLabel("Ready")
    right.addWidget(status)
    row = QHBoxLayout()
    right.addLayout(row)
    question = QLineEdit(placeholderText="Ask SAGE")
    send, stop, latest = QPushButton("Send"), QPushButton("Stop"), QPushButton("Jump to latest")
    row.addWidget(question, 1)
    row.addWidget(send)
    row.addWidget(stop)
    row.addWidget(latest)
    stop.setEnabled(False)
    latest.clicked.connect(lambda: transcript.verticalScrollBar().setValue(transcript.verticalScrollBar().maximum()))
    updates = Updates()
    buffer = []
    first_received = None
    reported = False
    reply_start = 0
    generation = 0
    stopping = False
    assistant = None
    live_worker = None
    private = TemporaryDirectory(prefix="sage-qt-")
    db = None

    def add_rows(item, parent, offset=0):
        # ponytail: page by row ID to bound widget work. A full migration can use
        # a model-backed tree for background queries and richer sorting.
        rows = db.execute(
            "SELECT rowid,path,name,is_directory,allocated_bytes FROM files "
            "WHERE parent_path=? AND rowid>? ORDER BY rowid LIMIT ?",
            (parent, offset, PAGE_SIZE + 1),
        ).fetchall()
        for _, path, name, directory, size in rows[:PAGE_SIZE]:
            child = QTreeWidgetItem(item, [name, format_bytes(size) if size is not None else ""])
            if directory:
                child.setData(0, Qt.ItemDataRole.UserRole, (path, 0))
                child.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        if len(rows) > PAGE_SIZE:
            more = QTreeWidgetItem(item, ["Show more"])
            more.setData(0, Qt.ItemDataRole.UserRole, (parent, rows[PAGE_SIZE - 1][0]))

    def expand(item):
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if entry and not entry[1]:
            item.setData(0, Qt.ItemDataRole.UserRole, None)
            add_rows(item, entry[0])
            item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicatorWhenChildless)

    def activate(item, _column):
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if entry and entry[1]:
            parent = item.parent()
            parent.removeChild(item)
            add_rows(parent, *entry)

    def show_drive(drive):
        tree.clear()
        if drive:
            root = QTreeWidgetItem(tree, [drive + "\\"])
            root.setData(0, Qt.ItemDataRole.UserRole, (drive + "\\", 0))
            root.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            root.setExpanded(True)

    try:
        db = read_only(options.index)
        db.create_function("casefold", 1, lambda s: (s or "").casefold(), deterministic=True)
        drives.addItems([row[0] for row in db.execute(
            "SELECT DISTINCT scan_drive FROM files WHERE scan_drive IS NOT NULL ORDER BY scan_drive"
        )])
        if options.drive:
            drives.setCurrentText(options.drive)
        tree.itemExpanded.connect(expand)
        tree.itemActivated.connect(activate)
        drives.currentTextChanged.connect(show_drive)
        show_drive(drives.currentText())
    except sqlite3.Error as exc:
        left.addWidget(QLabel(f"Retained tree unavailable: {exc}"))

    def insert(text, replace=False):
        bar = transcript.verticalScrollBar()
        position = bar.value()
        follow = position >= bar.maximum() - 2
        cursor = QTextCursor(transcript.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if replace:
            cursor.setPosition(reply_start, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(text)
        bar.setValue(bar.maximum() if follow else position)

    def flush():
        nonlocal reported
        if buffer:
            insert("".join(buffer))
            buffer.clear()
            if not reported:
                reported = True
                print(f"Qt first chunk to widget: {(monotonic() - first_received) * 1000:.1f} ms", flush=True)

    batch = QTimer(window)
    batch.setInterval(32)
    batch.timeout.connect(flush)

    def receive(request, kind, value):
        nonlocal first_received
        if request != generation or (stopping and kind != "final"):
            return
        if kind == "token":
            if first_received is None:
                first_received = monotonic()
            buffer.append(value)
        elif kind == "reset":
            buffer.clear()
            insert("", replace=True)
        elif kind == "status":
            status.setText(value)
        elif kind == "final":
            batch.stop()
            if not stopping:
                flush()
            buffer.clear()
            insert("Answer stopped." if stopping else value, replace=True)
            status.setText("Ready")
            send.setEnabled(True)
            stop.setEnabled(False)

    updates.event.connect(receive, Qt.ConnectionType.QueuedConnection)

    def submit():
        nonlocal generation, stopping, live_worker, reply_start, first_received, reported
        prompt = question.text().strip()
        if not send.isEnabled() or not prompt:
            return
        generation += 1
        request = generation
        stopping = False
        first_received = None
        reported = False
        send.setEnabled(False)
        stop.setEnabled(True)
        if not recording:
            question.clear()
        insert(f"\n\nYou\n{prompt}\n\nSAGE\n")
        reply_start = transcript.document().characterCount() - 1
        transcript.verticalScrollBar().setValue(transcript.verticalScrollBar().maximum())
        status.setText("Preparing your reply…")
        batch.start()
        if recording:
            play_recording(recording["events"], QTimer.singleShot,
                           lambda kind, value: receive(request, kind, value),
                           lambda: request == generation and not stopping)
            return

        def work():
            nonlocal assistant
            started = monotonic()
            events = []

            def emit(kind, text):
                if options.record:
                    events.append([monotonic() - started, kind, text])
                updates.event.emit(request, kind, text)

            try:
                if assistant is None:
                    result = None
                    if options.drive:
                        emit("status", "Loading the retained scan…")
                        result = load_snapshot(options.snapshot, options.drive)
                    candidate = DriveAssistant(result, index=DriveIndex(str(Path(private.name) / "index.sqlite3")))
                    if not stopping:
                        emit("status", "Warming the local model…")
                        candidate.client.warm()
                        assistant = candidate
                if stopping:
                    updates.event.emit(request, "final", "")
                    return
                answer = assistant.ask(
                    prompt, on_token=lambda text: emit("token", text),
                    on_status=lambda text: emit("status", text), on_reset=lambda: emit("reset", ""),
                )
            except Exception as exc:
                answer = f"Could not answer: {exc}"
            if options.record and not stopping:
                events.append([monotonic() - started, "final", answer])
                try:
                    with options.record.open("x", encoding="utf-8") as output:
                        json.dump({"question": prompt, "events": events}, output, ensure_ascii=False)
                    options.record = None
                except OSError as exc:
                    emit("status", f"Could not save the recording: {exc}")
            updates.event.emit(request, "final", answer)

        live_worker = threading.Thread(target=work, daemon=True)
        live_worker.start()

    def cancel():
        nonlocal stopping
        stopping = True
        stop.setEnabled(False)
        if recording:
            receive(generation, "final", "")
        else:
            status.setText("Stopping…")
            if assistant is not None:
                assistant.cancel_reply()

    if recording:
        question.setText(recording["question"])
        question.setReadOnly(True)
        send.setText("Replay")
    elif options.drive:
        drives.setEnabled(False)
    send.clicked.connect(submit)
    question.returnPressed.connect(submit)
    stop.clicked.connect(cancel)
    window.show()
    app.exec()
    if live_worker is not None and live_worker.is_alive():
        cancel()
        live_worker.join()
    if db is not None:
        db.close()
    private.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, default=Path(DriveIndex.default_path()), help="retained tree index")
    parser.add_argument("--snapshot", type=Path, help="retained full scan used for live drive questions")
    parser.add_argument("--drive", type=lambda value: value.upper().rstrip(":\\") + ":", help="drive to use for live evidence")
    parser.add_argument("--record", type=Path, help="record the first live reply to a new JSON file")
    parser.add_argument("--replay", type=Path, help="replay a previously recorded reply")
    parser.add_argument("--tk", action="store_true", help="replay using SAGE's existing Tk reply widget")
    options = parser.parse_args()
    options.snapshot = options.snapshot or options.index.with_name("scans.sqlite3")
    if options.tk and not options.replay or options.record and options.replay:
        parser.error("--tk needs --replay; --record captures live replies only")
    recording = json.loads(options.replay.read_text(encoding="utf-8")) if options.replay else None
    if options.tk:
        tk_replay(recording)
    else:
        qt_window(options, recording)


if __name__ == "__main__":
    main()
