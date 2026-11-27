"""Main two-pane application and background job coordination."""

from __future__ import annotations

import queue
import os
import subprocess
import json
import sys
from pathlib import Path
import threading
import time
import tkinter as tk
from collections.abc import Callable
from tkinter import filedialog, messagebox, simpledialog, ttk

from .. import __version__
from ..config import APP_NAME, APP_SUBTITLE, MIN_WINDOW_SIZE, WINDOW_SIZE
from ..models import ScanResult, VolumeInfo
from ..platform.windows.drives import get_disk_space, list_ntfs_volumes
from ..platform.windows.file_operations import delete_permanently, empty_recycle_bin, shell_file_operation, show_properties
from ..services.scan_changes import observe_paths, ScanChanges
from ..services.cleanup import CleanupSuggestion, cleanup_report
from ..services.evidence import EvidenceAssistant, format_bytes
from ..services.local_ai import OllamaClient
from ..services.conversation import DriveAssistant as ConversationAssistant
from ..services.scanner import analyze_sizes, scan_ntfs
from ..services.scan_timing import write_ai_timings, write_scan_timings
from ..services.ai_setup import (
    DOWNLOAD_STATUS, OFFER_TEXT, OFFER_TITLE, ignore_for_today, install_local_ai, prompt_due, remind_in_days, setup_required,
)
from ..services.removal_inventory import requests_removal_inventory
from ..services.suggestions import suggest, warm
from .assistant_panel import AssistantPanel
from .styles import ACCENT, SURFACE, TEXT, TEXT_SECONDARY, configure_styles
from .tree_panel import TreePanel


SORT_MODES = {
    "Name: A to Z": "name_asc", "Name: Z to A": "name_desc",
    "File Size: Largest first": "logical_desc", "File Size: Smallest first": "logical_asc",
    "Space Used: Largest first": "allocated_desc", "Space Used: Smallest first": "allocated_asc",
}


class _ScanProgress:
    """Keep the established count callback while exposing optional detail."""

    def __init__(self, events: queue.SimpleQueue[tuple], generation: int) -> None:
        self.events = events
        self.generation = generation

    def __call__(self, count: int, fraction: float | None = None) -> None:
        self.events.put(("mft_progress", self.generation, count, fraction))

    def on_details(self, count: int, fraction: float | None) -> None:
        self.events.put(("mft_progress", self.generation, count, fraction))

    def on_stage(self, label: str) -> None:
        self.events.put(("mft_stage", self.generation, label))


class SageController:
    """Coordinate SAGE jobs for the desktop view."""

    def _initialize_controller(self) -> None:
        self._events: queue.SimpleQueue[tuple] = queue.SimpleQueue()
        self._generation = 0
        self._scan_cancel = threading.Event()
        self._size_cancel = threading.Event()
        self._index_sizes_ready = threading.Event()
        self._result: ScanResult | None = None
        self._assistant = EvidenceAssistant()
        self._conversation = ConversationAssistant()
        self._assistant_busy = False
        self._assistant_stopping = False
        self._assistant_request_id = 0
        self._volumes: dict[str, VolumeInfo] = {}
        self._clipboard_paths: list[str] = []
        self._clipboard_action = "copy"
        self._file_operation_running = False
        self._last_tree_refresh = 0.0
        self._pending_size_completion: ScanResult | None = None
        self._scan_started_at = 0.0
        self._size_started_at = 0.0
        self._mft_elapsed = 0.0
        self._drive_capacity = {}
        self._drive_refresh_job = None
        self._drive_refresh_active = False
        self._drive_refresh_closed = False

        self._ai_status_job = None
        self._ai_timings = None
        self._ai_needs_setup = False
        self._ai_download_running = False
        self._ai_offer_shown = False
        self._ai_progress = None
        self._build_ui()
        self._wire_ai_download()
        self.after(50, self._drain_events)
        self.after(200, self._bring_to_front)
        self._warm_ai()
        self._load_volumes()
        self._drive_refresh_job = self.after(400, self._refresh_drive_space)


    def _warm_ai(self) -> None:
        self.assistant_panel.set_status("Loading local AI…")

        started = time.monotonic()
        timings = None
        if os.environ.get("SAGE_AI_TIMINGS") == "1":
            timings = {"status": "loading", "started_unix_seconds": time.time()}
            self._ai_timings = {"startup": dict(timings), "replies": []}
            write_ai_timings(self._ai_timings)

        def worker() -> None:
            client = OllamaClient()
            try:
                if timings is None:
                    client.warm()
                else:
                    client.warm(timings=timings)
                    timings["status"] = "complete"
                status = "Ready for your question."
            except RuntimeError as exc:
                if timings is not None:
                    timings.update(status="failed", error_type=type(exc).__name__)
                status = DOWNLOAD_STATUS if setup_required() else f"Local AI could not start: {exc}"
            if timings is None:
                self._events.put(("ai_status", client.ready(), status))
                return
            running = client.running_model()
            timings.update(model=client.model, online=running is not None,
                           warmup_seconds=round(time.monotonic()-started, 3))
            if running is not None:
                for key in ("size", "size_vram", "context_length"):
                    if type(running.get(key)) is int:
                        timings[key] = running[key]
            self._events.put(("ai_status", running is not None, status, timings, started))

        threading.Thread(target=worker, daemon=True, name="sage-ai-warmup").start()


    def _refresh_ai_status(self) -> None:
        self._ai_status_job = None

        def worker() -> None:
            self._events.put(("ai_status", OllamaClient().ready(), None))

        threading.Thread(target=worker, daemon=True, name="sage-ai-status").start()


    def _load_volumes(self) -> None:
        try:
            volumes = list_ntfs_volumes()
        except Exception as exc:
            self._messages.showerror(APP_NAME, f"Could not enumerate NTFS drives.\n\n{exc}")
            return
        self._set_volumes(volumes)

    def _set_volumes(self, volumes) -> None:
        self._volumes = {volume.display_name: volume for volume in volumes}
        self.drive_box.configure(values=list(self._volumes))
        if volumes:
            self.drive_var.set(volumes[0].display_name)
        else:
            self.status_var.set("No fixed NTFS drives were found.")
            self.scan_button.configure(state="disabled")


    def _start_scan(self) -> None:
        if self._file_operation_running:
            return
        volume = self._volumes.get(self.drive_var.get())
        if volume is None:
            return
        self._scan_cancel.set()
        self._size_cancel.set()
        self._scan_cancel = threading.Event()
        self._size_cancel = threading.Event()
        self._generation += 1
        generation = self._generation
        self._scan_started_at = time.monotonic()
        self._result = None
        self._pending_size_completion = None
        self._assistant = EvidenceAssistant()
        self._conversation.cancel()
        self._conversation = ConversationAssistant()
        if self._assistant_busy:
            self.assistant_panel.finish_reply("The drive scan changed. Ask again once the new tree is ready.")
        self._assistant_busy = False
        self.tree_panel.clear()
        self._clear_drive_info()
        self.progress_bar.stop()
        self.progress_bar.configure(mode="indeterminate")
        self.progress_bar.start(12)
        self.progress_phase.set(f"Scanning {volume.drive} MFT")
        self.progress_detail.set("Starting…")
        self.status_var.set(f"Scanning {volume.drive} MFT…")
        self.scan_button.configure(text="Restart scan")
        threading.Thread(
            target=self._scan_worker,
            args=(generation, volume.drive, self._scan_cancel),
            daemon=True,
        ).start()


    def _scan_worker(self, generation: int, drive: str, cancel: threading.Event) -> None:
        try:
            progress = _ScanProgress(self._events, generation)
            result = scan_ntfs(
                drive,
                progress=progress,
                cancelled=cancel.is_set,
            )
            if hasattr(progress, 'scan_timings') and generation == self._generation:
                self._scan_timings = (generation, progress.scan_timings)
            self._events.put(("scan_done", generation, result))
        except InterruptedError:
            self._events.put(("cancelled", generation))
        except Exception as exc:
            self._events.put(("error", generation, "MFT scan", exc))


    def _size_worker(
        self, generation: int, result: ScanResult, cancel: threading.Event
    ) -> None:
        try:
            analyze_sizes(
                result,
                progress=lambda current, total, errors: self._events.put(
                    ("size_progress", generation, current, total, errors)
                ),
                cancelled=cancel.is_set,
            )
            self._events.put(("size_done", generation, result))
        except InterruptedError:
            self._events.put(("cancelled", generation))
        except Exception as exc:
            self._events.put(("error", generation, "Size analysis", exc))


    def _drain_events(self) -> None:
        try:
            while True:
                event = self._events.get_nowait()
                if event[0] == "ai_status":
                    _, ready, startup_status = event[:3]
                    self._apply_ai_status(ready, startup_status)
                    if len(event) > 3:
                        self._ai_timings["startup"] = event[3]
                        event[3]["status_handoff_seconds"] = round(time.monotonic()-event[4], 3)
                        write_ai_timings(self._ai_timings)
                    self._ai_status_job = self.after(5000, self._refresh_ai_status)
                    continue
                if event[0] == "ai_progress":
                    self._set_ai_progress(event[1])
                    continue
                if event[0] == "ai_progress_done":
                    self._finish_ai_download(event[1])
                    continue
                if event[0] == "volumes_loaded":
                    self._on_volumes_loaded(*event[1:])
                    continue
                if event[0] == "drive_space":
                    self._drive_capacity = event[1]
                    self._drive_refresh_active = False
                    self._update_drive_info()
                    self._render_drive_space()
                    if not self._drive_refresh_closed:
                        self._drive_refresh_job = self.after(15000, self._refresh_drive_space)
                    continue
                if len(event) > 1 and event[1] != self._generation:
                    continue
                kind = event[0]
                if kind.startswith("assistant_") and event[2] != self._assistant_request_id:
                    continue
                if kind in {"assistant_token", "assistant_status", "assistant_reset"} and self._conversation._reply_cancelled.is_set():
                    continue
                if kind == "mft_progress":
                    _, _, count, fraction = event
                    if fraction is None:
                        self.progress_bar.configure(mode="indeterminate")
                        self.progress_bar.start(12)
                        self.progress_detail.set(f"{count:,} records")
                        self.status_var.set(f"Scanning MFT\u2026 {count:,} records")
                    else:
                        self.progress_bar.stop()
                        self.progress_bar.configure(mode="determinate", value=fraction * 100)
                        elapsed = time.monotonic() - self._scan_started_at
                        eta = ""
                        if fraction > 0.05 and elapsed > 2:
                            remaining = elapsed / fraction * (1 - fraction)
                            if remaining >= 90:
                                eta = f" \u00b7 About {remaining / 60:.0f} min remaining"
                            elif remaining >= 5:
                                eta = f" \u00b7 About {remaining:.0f} sec remaining"
                        self.progress_detail.set(f"{fraction * 100:.0f}%{eta} \u00b7 {count:,} records")
                        self.status_var.set(
                            f"Scanning MFT\u2026 {fraction * 100:.0f}%, {count:,} records"
                        )
                elif kind == "mft_stage":
                    self.progress_bar.configure(mode="indeterminate")
                    self.progress_bar.start(12)
                    self.progress_phase.set("Building drive tree")
                    self.progress_detail.set("Please wait…")
                    self.status_var.set(f"{event[2]}…")
                elif kind == "scan_done":
                    self._scan_finished(event[2])
                elif kind == "size_progress":
                    if self._file_operation_running:
                        continue
                    _, _, current, total, errors = event
                    percent = current / total * 100 if total else 100
                    self.progress_bar.configure(mode="determinate", value=percent)
                    self.progress_detail.set(f"{percent:.1f}% · {current:,}/{total:,}")
                    self.status_var.set(
                        f"Tree ready — measuring sizes… {current:,}/{total:,} "
                        f"({percent:.1f}%), unreadable: {errors:,}"
                    )
                    if time.monotonic() - self._last_tree_refresh >= 0.4:
                        self.tree_panel.refresh_loaded_rows()
                        self._last_tree_refresh = time.monotonic()
                elif kind == "size_done":
                    if self._file_operation_running:
                        self._pending_size_completion = event[2]
                    else:
                        self._size_finished(event[2])
                elif kind == 'cleanup_done':
                    self._cleanup_finished(*event[2:])
                elif kind == 'cleanup_error':
                    _, _, result, conversation, error = event
                    if result is self._result and conversation is self._conversation:
                        self.status_var.set('Tree ready — cleanup suggestions could not be prepared.')
                        pending = getattr(self, '_scan_timings', None)
                        if pending and pending[0] == self._generation:
                            pending[1].update(cleanup_status='failed', cleanup_error_type=type(error).__name__)
                            write_scan_timings(pending[1])
                elif kind == "assistant_answer":
                    self._assistant_busy = False
                    if getattr(self,'_assistant_stopping',False):
                        self._assistant_stopping=False
                        self.assistant_panel.finish_reply("Answer stopped.")
                        self.assistant_panel.set_reply_context(None,[])
                        continue
                    self.assistant_panel.finish_reply(event[3])
                    self.assistant_panel.set_reply_context(self._conversation.active_target,self._conversation.reply_actions)
                    if len(event) > 7 and event[7] is not None:
                        report, started = event[7]
                        elapsed = round(time.monotonic()-started, 3)
                        report.setdefault("first_ui_text_seconds", elapsed)
                        report["ui_complete_seconds"] = elapsed
                        replies = self._ai_timings["replies"]
                        replies.append(report)
                        del replies[:-8]
                        write_ai_timings(self._ai_timings)
                    if len(event) > 4 and event[4]:
                        suggestions = [s for s in event[4] if not self.tree_panel.changes.affected(s.path)]
                        self.assistant_panel.add_cleanup_actions(suggestions, self._delete_suggestion)
                        self._conversation.remember_suggestions(event[4])
                    if len(event) > 5 and event[5]:
                        self.assistant_panel.add_open_buttons(event[5], self._open_settings)
                elif kind == "assistant_token":
                    self.assistant_panel.append_reply(event[3])
                    if len(event) > 4 and event[4] is not None and event[3].strip():
                        event[4].setdefault("first_ui_text_seconds", round(time.monotonic()-event[5], 3))
                elif kind == "assistant_reset":
                    self.assistant_panel.reset_reply()
                elif kind == "assistant_status":
                    self.assistant_panel.set_status(event[3])
                elif kind == "semantic_progress":
                    state=event[2]
                    self.assistant_panel.semantic_text.set(state['message'])
                elif kind == "index_progress":
                    if event[2]>=event[3]:
                        self._file_index_finished()
                    elif self._result is not None and self._result.sizes_complete:
                        self.progress_detail.set(f"{event[2]:,}/{event[3]:,} records")
                elif kind == "index_error":
                    self.progress_bar.stop()
                    self.progress_phase.set("Scan measured")
                    self.progress_detail.set("File index unavailable")
                    self.status_var.set(f"File index could not be saved: {event[2]}")
                    self.assistant_panel.semantic_text.set("Similarity search is unavailable for this scan.")
                elif kind == "error":
                    self._job_failed(event[2], event[3])
                elif kind == "native_menu_done":
                    self._native_menu_finished(*event[2:])
                elif kind == "operation_done":
                    self._operation_finished(*event[2:])
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(50, self._drain_events)


    def _scan_finished(self, result: ScanResult) -> None:
        handler_started = time.monotonic()
        pending = getattr(self, '_scan_timings', None)
        timings = pending[1] if pending and pending[0] == self._generation else None
        self._mft_elapsed = time.monotonic() - self._scan_started_at
        if timings is not None:
            timings['scan_to_ui_handler_seconds'] = self._mft_elapsed
        self._size_started_at = time.monotonic()
        self._changes_banner.grid_remove()
        self._result = result
        warm(result)
        self._assistant.set_result(result)
        if self._assistant_busy:
            self._assistant_request_id += 1
            self.assistant_panel.finish_reply("The new drive tree is ready. Please ask your question again.")
            self._assistant_busy = False
        self._assistant_stopping = False
        self._conversation = ConversationAssistant(result)
        tree_started = time.monotonic()
        self.tree_panel.show_result(result)
        self._conversation.tools.scan_changes = self.tree_panel.changes
        if timings is not None:
            timings['tree_insert_seconds'] = time.monotonic() - tree_started
        self.assistant_panel.set_selected_item(None)
        self._update_drive_info()
        self.assistant_panel.write("SAGE", self._assistant.scan_summary())
        self.progress_bar.stop()
        self.scan_button.configure(text="Scan drive")
        if result.sizes_complete:
            self._size_finished(result)
            if timings is not None:
                timings['ui_completion_handler_seconds'] = time.monotonic() - handler_started
                scan_started = self._scan_started_at
                generation = self._generation
                def save_idle_timing():
                    if generation == self._generation:
                        timings.update(status='tree_ready' if timings.get('cleanup_status') == 'running' else 'complete',
                                       scan_to_first_idle_seconds=time.monotonic() - scan_started)
                        write_scan_timings(timings)
                self.after_idle(save_idle_timing)
            return
        self._index_sizes_ready = threading.Event()
        self._begin_file_index(sizes_ready=self._index_sizes_ready)
        self.progress_bar.configure(mode="determinate", value=0)
        self.progress_phase.set("Measuring file sizes")
        self.progress_detail.set("0%")
        self.status_var.set(
            f"MFT tree ready in {self._mft_elapsed:.1f}s — measuring file sizes…"
        )
        threading.Thread(
            target=self._size_worker,
            args=(self._generation, result, self._size_cancel),
            daemon=True,
        ).start()


    def _begin_file_index(self, *, sizes_ready=None):
        generation = self._generation
        self._conversation.start_indexing(
            on_progress=lambda current,total: self._events.put(("index_progress",generation,current,total)),
            sizes_ready=sizes_ready,
            on_error=lambda error: self._events.put(("index_error",generation,error)),
        )

    def _file_index_finished(self):
        self.progress_bar.stop()
        self.progress_bar.configure(mode="determinate", value=100)
        self.progress_phase.set("Drive scan complete")
        self.progress_detail.set("100%")
        if not self._file_operation_running:
            self.status_var.set("Drive scan and file search ready.")
        if not self._assistant_busy and not OllamaClient.loading.is_set():
            self.assistant_panel.set_status("File search is ready.")
        pending = getattr(self, '_scan_timings', None)
        if pending and pending[0] == self._generation:
            pending[1]['scan_to_file_index_ready_seconds'] = time.monotonic() - self._scan_started_at
            write_scan_timings(pending[1])

    def _size_finished(self, result: ScanResult) -> None:
        if result is not self._result:
            return
        generation = self._generation
        self.tree_panel.refresh_loaded_rows()
        self.progress_bar.configure(mode="indeterminate")
        self.progress_bar.start(12)
        self.progress_phase.set("Finishing file search")
        self.progress_detail.set("Saving scan measurements…")
        self.assistant_panel.semantic_text.set("Similarity search runs when requested.")
        self._update_drive_info()
        self.assistant_panel.write("SAGE", self._assistant.size_summary())
        if self._conversation.index_status == 'not started':
            self._begin_file_index()
        elif self._conversation.index_status == 'building':
            self._index_sizes_ready.set()
        elif self._conversation.index_status == 'unavailable':
            self.progress_bar.stop()
            self.progress_phase.set("Scan measured")
            self.progress_detail.set("File index unavailable")
            self.assistant_panel.semantic_text.set("Similarity search is unavailable for this scan.")
        if result.volume.drive.upper() == "C:":
            pending = getattr(self, '_scan_timings', None)
            if pending and pending[0] == self._generation:
                pending[1]['cleanup_status'] = 'running'
            # Same immutable scan and assistant snapshot; Tk is touched only on completion.
            threading.Thread(target=self._cleanup_worker,
                args=(generation, result, self._conversation), daemon=True, name='sage-cleanup').start()
        self.status_var.set(
            f"Measurements ready — MFT {self._mft_elapsed:.1f}s, "
            f"sizes {time.monotonic() - self._size_started_at:.1f}s, "
            f"{len(result.records):,} records, "
            f"{result.size_errors:,} unreadable files"
        )


    def _cleanup_worker(self, generation, result, conversation):
        started = time.monotonic()
        try:
            suggestions = conversation.cleanup_suggestions()
            self._events.put(('cleanup_done', generation, result, conversation, suggestions,
                              time.monotonic() - started))
        except Exception as exc:
            self._events.put(('cleanup_error', generation, result, conversation, exc))


    def _cleanup_finished(self, result, conversation, suggestions, compute_seconds):
        if result is not self._result or conversation is not self._conversation:
            return
        if getattr(self, '_assistant_busy', False) or getattr(self, '_file_operation_running', False):
            self.after(100, lambda: self._cleanup_finished(result, conversation, suggestions, compute_seconds))
            return
        changes = getattr(getattr(self, 'tree_panel', None), 'changes', None)
        if isinstance(changes, ScanChanges):
            suggestions = [s for s in suggestions if not changes.affected(s.path)]
        buttons_started = time.monotonic()
        self.assistant_panel.write('SAGE', cleanup_report(result, suggestions))
        self.assistant_panel.add_cleanup_actions(suggestions, self._delete_suggestion)
        conversation.remember_suggestions(suggestions)
        pending = getattr(self, '_scan_timings', None)
        if pending and pending[0] == self._generation:
            button_seconds = time.monotonic() - buttons_started
            pending[1].update(status='complete', cleanup_status='complete',
                cleanup_compute_seconds=compute_seconds, cleanup_buttons_seconds=button_seconds,
                cleanup_and_buttons_seconds=compute_seconds + button_seconds,
                scan_to_cleanup_ready_seconds=time.monotonic() - self._scan_started_at)
            write_scan_timings(pending[1])


    def _job_failed(self, phase: str, exc: Exception) -> None:
        if phase == "Size analysis":
            self._conversation.cancel_indexing()
        self.progress_bar.stop()
        self.progress_bar.configure(mode="determinate", value=0)
        self.progress_phase.set(f"{phase} failed")
        self.progress_detail.set("—")
        self.scan_button.configure(text="Scan drive")
        self.status_var.set(f"{phase} failed.")
        self.assistant_panel.write("SAGE", f"{phase} failed:\n{exc}")
        self._messages.showerror(APP_NAME, f"{phase} failed.\n\n{exc}")


    def _waiting_scan_facts(self):
        """Presentation only: O(1) retained totals, no model/index/drive work."""
        result=self._result
        if result is None:return ()
        drive=result.volume.drive
        changes=getattr(getattr(self,'tree_panel',None),'changes',None)
        if changes and changes.stale:
            return (f'{drive}: files changed after this scan. Refresh for current totals.',)
        facts=[]
        counts=result.stats.get(result.root_frn)
        if counts:
            _,files,folders=counts
            facts.extend((f'Scan fact · {drive}: {files:,} files recorded in the retained scan.',
                          f'Scan fact · {drive}: {folders:,} folders recorded in the retained scan.'))
        sizes=result.directory_sizes.get(result.root_frn)
        if result.sizes_complete and sizes is not None and all(type(value) is int and value>=0 for value in sizes):
            logical,allocated=sizes
            qualifier=' (known sizes only)' if result.size_errors else ''
            facts.extend((f'Scan fact · {drive}: measured logical data is {format_bytes(logical)}{qualifier}.',
                          f'Scan fact · {drive}: measured disk allocation is {format_bytes(allocated)}{qualifier}; this is not live drive usage.'))
        else:
            facts.append(f'Scan fact · {drive}: '+('size totals are unavailable in this retained scan.' if result.sizes_complete else 'file size measurements are not yet complete in this retained scan.'))
        if result.size_errors:
            facts.append(f'Scan fact · {drive}: {result.size_errors:,} file sizes could not be measured.')
        return tuple(facts)


    def _path_suggestions(self, text, cursor):
        result = self._result
        if result is None:
            return None, []
        changes = getattr(self.tree_panel, "changes", None)
        removed = changes.is_removed if changes is not None else None
        return suggest(result, text, cursor, removed=removed)

    def _cancel_answer(self):
        if not self._assistant_busy:return
        self._assistant_stopping=True
        self.assistant_panel.stop_button.configure(state="disabled")
        self.assistant_panel.set_status("Stopping the answer…")
        self._conversation.cancel_reply()


    def _wire_ai_download(self) -> None:
        panel = getattr(self, "assistant_panel", None)
        if panel is None:
            return
        panel.prepare_question = self.prepare_question
        if hasattr(panel, "bind_ai_download"):
            panel.bind_ai_download(self._start_local_ai_download)

    def _runs_without_model(self, question: str) -> bool:
        """Removal checks and numbered choices stay available before the model is installed."""
        if requests_removal_inventory(question):
            return True
        pending = getattr(self._conversation, "_subject_choice", None)
        return bool(pending) and question.strip().isdigit()

    def prepare_question(self, question: str) -> bool:
        """Start the local AI download instead of sending a question that needs it."""
        if not self._ai_needs_setup or self._runs_without_model(question):
            return False
        self._start_local_ai_download()
        return True

    def _apply_ai_status(self, ready: bool, startup_status: str | None) -> None:
        panel = self.assistant_panel
        if ready:
            self._ai_needs_setup = False
            panel.model_status.set("Local AI: Online")
            if startup_status and not self._assistant_busy:
                panel.set_status(startup_status)
            if panel.semantic_text.get() == DOWNLOAD_STATUS:
                panel.semantic_text.set("Similarity search uses filenames, hierarchy and approved text only.")
            return
        self._ai_needs_setup = setup_required()
        if OllamaClient.loading.is_set() and not self._ai_needs_setup:
            panel.model_status.set("Local AI: Loading")
            return
        if self._ai_needs_setup:
            panel.model_status.set(DOWNLOAD_STATUS)
            panel.semantic_text.set(DOWNLOAD_STATUS)
            if not self._assistant_busy:
                panel.set_status(DOWNLOAD_STATUS)
            if prompt_due() and not self._ai_offer_shown and not self._ai_download_running:
                self._ai_offer_shown = True
                self.after(300, self._present_ai_offer)
            return
        panel.model_status.set("Local AI: Offline")
        if startup_status and not self._assistant_busy:
            panel.set_status(startup_status)

    def _present_ai_offer(self) -> None:
        choice = self._choose_ai_offer()
        if choice == "download":
            self._start_local_ai_download()
        elif choice == "today":
            ignore_for_today()
        elif choice == "later":
            remind_in_days(3)

    def _choose_ai_offer(self) -> str:
        return "dismiss"

    def _open_ai_progress(self, message: str) -> None:
        return None

    def _set_ai_progress(self, message: str) -> None:
        return None

    def _close_ai_progress(self) -> None:
        return None

    def _start_local_ai_download(self) -> None:
        if self._ai_download_running:
            return
        self._ai_download_running = True
        self._open_ai_progress("Preparing the local AI…")

        def worker() -> None:
            try:
                install_local_ai(lambda message: self._events.put(("ai_progress", message)))
                self._events.put(("ai_progress_done", None))
            except Exception as exc:
                self._events.put(("ai_progress_done", str(exc)))

        threading.Thread(target=worker, daemon=True, name="sage-ai-setup").start()

    def _finish_ai_download(self, error: str | None) -> None:
        self._ai_download_running = False
        self._close_ai_progress()
        if error:
            self._messages.showerror(APP_NAME, error)
            return
        self._ai_needs_setup = False
        self.assistant_panel.model_status.set("Local AI: Loading")
        self._warm_ai()

    def _answer(self, question: str, quoted: str = "") -> str | None:
        conversation = self._conversation
        if self.prepare_question(question):
            return None
        if self._file_operation_running:
            return "Wait for the current Windows operation to finish, then ask again."
        if self._assistant_busy:
            return "I am still answering the previous question. Please try again shortly."
        self._assistant_busy = True
        self._assistant_request_id += 1
        request_id = self._assistant_request_id
        generation = self._generation
        workflow=self.assistant_panel.request_workflow
        active_item = self.assistant_panel.get_selected_item()
        selected_paths = (active_item,) if active_item else ()
        self.assistant_panel.begin_reply(facts_provider=self._waiting_scan_facts)
        started = time.monotonic()
        report = None
        if self._ai_timings is not None:
            report = {"request_id": request_id, "submitted_unix_seconds": time.time(),
                      "has_scan": conversation.result is not None}

        def emit_token(token):
            self._events.put(("assistant_token", generation, request_id, token, report, started))

        def worker() -> None:
            suggestions: list[CleanupSuggestion] = []
            links: list[dict] = []
            try:
                answer = conversation.ask(
                    question, selected_paths, quoted=quoted, workflow=workflow,
                    on_token=emit_token,
                    on_status=lambda status: self._events.put(("assistant_status", generation, request_id, status)),
                    on_reset=lambda: self._events.put(("assistant_reset", generation, request_id)),
                )
                suggestions = list(conversation.last_suggestions)
                links = list(conversation.last_links)
            except Exception as exc:
                answer = f"Could not answer from the current scan: {exc}"
                if report is not None:
                    report.update(status="exception", error_type=type(exc).__name__)
            if report is not None and "status" not in report:
                metrics = conversation.last_timings
                report["status"] = metrics.get("status", "unknown")
                for key in ("model_calls", "tool_calls", "total_seconds", "startup_wait_seconds",
                            "interpretation_seconds", "routing_seconds", "routing_calls", "evidence_setup_seconds", "lookup_seconds",
                            "subject_lookup_seconds", "first_token_seconds", "first_display_seconds"):
                    if type(metrics.get(key)) in (int, float):
                        report[key] = round(metrics[key], 3)
                report["model_calls_detail"] = [
                    {key.replace("_duration", "_seconds"): round(call[key]/1e9, 3) for key in
                     ("load_duration", "prompt_eval_duration", "eval_duration") if type(call.get(key)) is int}
                    for call in metrics.get("model_metrics", [])
                ]
            timing_event = (report, started) if report is not None else None
            self._events.put(("assistant_answer", generation, request_id, answer, suggestions, links, None, timing_event))

        threading.Thread(target=worker, daemon=True, name="sage-local-ai").start()
        return None


    def _on_tree_selected(self, _event: object = None) -> None:
        pass


    def _on_tree_ask_sage(self, path: str) -> None:
        self.assistant_panel._hover_button.hide()
        self.assistant_panel.set_selected_item(path)
        self.assistant_panel.question.focus_set()


    def _selected_paths(self) -> list[str]:
        result = self._result
        if result is None or self.tree_panel.result is not result:
            return []
        paths = [
            result.path_for(frn)
            for frn in self.tree_panel.selected_frns()
            if frn != result.root_frn
        ]
        unique = list(dict.fromkeys(path for path in paths if path and not self.tree_panel.changes.is_removed(path)))
        return [
            path for path in unique
            if not any(
                path != other and os.path.normcase(path).startswith(
                    os.path.normcase(other.rstrip("\\/") + os.sep)
                )
                for other in unique
            )
        ]


    def _show_native_menu(self, paths, event):
        if self._file_operation_running or not paths or self._selected_paths() != paths:
            return False
        if len({os.path.normcase(os.path.dirname(p)) for p in paths}) != 1:
            return False
        generation = self._generation
        request = {'paths': paths, 'x': event.x_root, 'y': event.y_root,
                   'shift': bool(event.state & 1), 'paste': bool(self._clipboard_paths)}
        self._file_operation_running = True
        self.scan_button.configure(state="disabled")
        self.drive_box.configure(state="disabled")
        helper = Path(__file__).resolve().parents[1] / 'platform/windows/shell_menu.py'
        def worker():
            before = observe_paths(paths)
            try:
                result = subprocess.run([sys.executable, '-B', str(helper)],
                    input=json.dumps(request), capture_output=True, text=True,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                response = json.loads(result.stdout) if result.returncode == 0 else {'fallback': True}
            except (OSError, ValueError):
                response = {'fallback': True}
            self._events.put(('native_menu_done', generation, paths, request, response,
                              before, observe_paths(paths)))
        threading.Thread(target=worker, daemon=True, name='sage-shell-menu').start()
        return True


    def _native_menu_finished(self, paths, request, response, before, after):
        self._file_operation_running = False
        self.scan_button.configure(state="normal")
        self.drive_box.configure(state="readonly")
        if response.get('fallback'):
            if self._selected_paths() == paths:
                from types import SimpleNamespace
                self._show_sage_menu(SimpleNamespace(x_root=request['x'], y_root=request['y']), paths, True)
            else:
                self.status_var.set("Selection changed. Open the menu again for the intended items.")
        elif response.get('action'):
            action = response['action']
            handlers = {'ask': lambda: self._on_tree_ask_sage(paths[0]),
                        'reveal': self._reveal_selection, 'copy_path': self._copy_path,
                        'copy_to': self._copy_to, 'move_to': self._move_to,
                        'paste': self._paste_selection, 'rename': self._rename_selection,
                        'recycle': self._recycle_selection, 'copy': self._copy_selection,
                        'cut': self._cut_selection, 'properties': self._properties_selection}
            # The selection may change while the isolated menu is open.
            if self._selected_paths() != paths:
                self.status_var.set("Selection changed. Open the menu again for the intended items.")
            elif action in handlers:
                handlers[action]()
        elif response.get('invoked'):
            if before != after or response.get('verb') not in {'open', 'explore', 'properties', 'edit', 'print'}:
                self.tree_panel.changes.record(before, after, deletion=False)
                self._publish_changes()
            if response.get('error'):
                self._messages.showerror(APP_NAME, response['error'])
        if self._pending_size_completion is not None and not self._file_operation_running:
            self._size_finished(self._pending_size_completion)
            self._pending_size_completion = None


    def _properties_selection(self) -> None:
        paths = self._selected_paths()
        if len(paths) == 1 and not self._file_operation_running:
            try:
                # Keep the owner process alive; the transient menu helper exits.
                show_properties(paths[0], self.winfo_id())
            except OSError as exc:
                self._messages.showerror(APP_NAME, f"Could not open Properties.\n\n{exc}")


    def _open_settings(self, target: str) -> None:
        os.startfile(target)


    def _open_selection(self) -> None:
        paths = self._selected_paths()
        if paths:
            try:
                os.startfile(paths[0])
            except OSError as exc:
                self._messages.showerror(APP_NAME, f"Could not open the item.\n\n{exc}")


    def _reveal_selection(self) -> None:
        paths = self._selected_paths()
        if paths:
            try:
                subprocess.Popen(["explorer.exe", "/select,", paths[0]])
            except OSError as exc:
                self._messages.showerror(APP_NAME, f"Could not open Explorer.\n\n{exc}")


    def _copy_path(self) -> None:
        paths = self._selected_paths()
        if paths:
            self.clipboard_clear()
            self.clipboard_append("\n".join(paths))
            self.status_var.set(f"Copied {len(paths)} path(s) to the clipboard.")


    def _copy_selection(self, _event: object = None) -> str:
        self._set_file_clipboard("copy")
        return "break"


    def _cut_selection(self, _event: object = None) -> str:
        self._set_file_clipboard("move")
        return "break"


    def _set_file_clipboard(self, action: str) -> None:
        paths = self._selected_paths()
        if paths:
            self._clipboard_paths = paths
            self._clipboard_action = action
            self.status_var.set(f"{len(paths)} item(s) ready to {'copy' if action == 'copy' else 'move'}.")


    def _paste_selection(self, _event: object = None) -> str:
        result = self._result
        selected = self.tree_panel.selected_frns()
        if not self._clipboard_paths or result is None or len(selected) != 1:
            return "break"
        frn = selected[0]
        if self.tree_panel.changes.is_removed(result.path_for(frn) or ""):
            return "break"
        record = result.records.get(frn)
        if record is None:
            return "break"
        destination = result.path_for(frn if record.is_directory else record.parent_frn)
        if destination:
            self._run_file_operation(self._clipboard_action, self._clipboard_paths, destination)
        return "break"


    def _copy_to(self) -> None:
        self._choose_destination("copy")


    def _move_to(self) -> None:
        self._choose_destination("move")


    def _choose_destination(self, action: str) -> None:
        paths = self._selected_paths()
        if not paths:
            return
        destination = self._folders.askdirectory(parent=self, title=f"{action.title()} to folder")
        if destination:
            self._run_file_operation(action, paths, destination)


    def _rename_selection(self, _event: object = None) -> str:
        paths = self._selected_paths()
        if len(paths) != 1:
            return "break"
        path = paths[0]
        name = self._input.askstring(
            "Rename", "New name:", initialvalue=os.path.basename(path), parent=self
        )
        if not name or name == os.path.basename(path):
            return "break"
        if name in {".", ".."} or any(char in name for char in '<>:"/\\|?*') or name.endswith((".", " ")):
            self._messages.showerror(APP_NAME, "That name is not valid for a Windows file.")
            return "break"
        self._run_file_operation("rename", paths, os.path.join(os.path.dirname(path), name))
        return "break"


    def _recycle_selection(self, _event: object = None) -> str:
        paths = self._selected_paths()
        if paths and self._messages.askyesno(
            "Send to Recycle Bin",
            f"Send {len(paths)} selected item(s) to the Recycle Bin?",
            parent=self,
        ):
            self._run_file_operation("recycle", paths)
        return "break"


    def _delete_suggestion(self, suggestion: CleanupSuggestion) -> None:
        result = self._result
        if result is None or self._file_operation_running:
            return
        if self.tree_panel.changes.affected(suggestion.path):
            self._messages.showinfo(APP_NAME, "This cleanup item has changed. Refresh before using this old suggestion.")
            return
        if suggestion.action == "delete_allowed":
            current = self._conversation.confirm_removable(suggestion.path)
            if current is None:
                self._messages.showinfo(
                    APP_NAME,
                    "Windows did not allow deleting this item, or it is no longer a registered installation. "
                    "A refusal is stored in the sensitive-item database.",
                )
                return
            suggestion = current
        elif suggestion.action.startswith("uninstall:"):
            current=self._conversation.uninstall_suggestions([suggestion.path])
            if not any(item.path==suggestion.path and item.action==suggestion.action for item in current):
                self._messages.showinfo(APP_NAME,"This uninstall suggestion could not be verified again. Ask SAGE for current application evidence.")
                return
            uninstaller = suggestion.action[len("uninstall:"):].strip()
            prompt = (
                f"Launch uninstaller for {suggestion.title}?\n\n"
                f"Location: {suggestion.path}\n\n"
                "Windows will launch the official uninstaller for this program."
            )
            if self._messages.askyesno("Uninstall Application", prompt, parent=self):
                try:
                    subprocess.Popen(uninstaller, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                    self.assistant_panel.write("SAGE", f"Started uninstaller for {suggestion.title}. Rescan when done to see updated space.")
                except Exception as exc:
                    self._messages.showerror(APP_NAME, f"Could not launch uninstaller:\n{exc}")
            return
        if suggestion.action != "delete_allowed" and not any(
            s.path == suggestion.path for s in self._conversation.cleanup_suggestions()
        ):
            self._messages.showinfo(APP_NAME, "That item is not in the current scan's cleanup list. Scan again for fresh suggestions.")
            return
        size = format_bytes(suggestion.allocated)
        if suggestion.action == "empty_recycle_bin":
            prompt = f"Empty the Recycle Bin on {result.volume.drive} ({size})?\n\nThis cannot be undone."
        else:
            target = "everything inside" if suggestion.contents_only else ""
            prompt = (
                f"Permanently delete {target}\n{suggestion.path}\n({size})?\n\n{suggestion.reason}\n\n"
                "This skips the Recycle Bin and cannot be undone. Files in use are skipped."
            )

        rejected: list[tuple[str, int | None]] = []

        def operation() -> bool:
            if suggestion.action == "empty_recycle_bin":
                empty_recycle_bin(result.volume.drive)
                return True
            return delete_permanently(suggestion.path, suggestion.contents_only, rejected) == 0

        if self._messages.askyesno("Delete permanently", prompt, icon="warning", parent=self):
            self._run_file_operation("permanent delete", [suggestion.path], operation=operation,
                                     contents_only=suggestion.contents_only or suggestion.action == "empty_recycle_bin",
                                     rejected=rejected)


    def _run_file_operation(
        self,
        action: str,
        paths: list[str],
        destination: str | None = None,
        operation: Callable[[], bool] | None = None,
        contents_only: bool = False,
        rejected: list | None = None,
    ) -> None:
        if self._file_operation_running or not paths:
            return
        if destination and action in {"copy", "move"}:
            target = os.path.normcase(os.path.abspath(destination))
            if any(
                os.path.isdir(source) and (
                    target == os.path.normcase(source)
                    or target.startswith(os.path.normcase(source.rstrip("\\/") + os.sep))
                )
                for source in paths
            ):
                self._messages.showerror(APP_NAME, "Choose a folder outside the selected source folder.")
                return
        result = self._result
        requires_rescan = (
            action != "copy"
            or result is None
            or os.path.normcase(os.path.splitdrive(os.path.abspath(destination or ""))[0])
            == os.path.normcase(result.volume.drive)
        )
        self._file_operation_running = True
        deletion = action in {"recycle", "permanent delete"}
        if requires_rescan and not deletion:
            self._size_cancel.set()
        self.scan_button.configure(state="disabled")
        self.drive_box.configure(state="disabled")
        self.progress_bar.configure(mode="indeterminate")
        self.progress_bar.start(12)
        self.progress_phase.set(f"Windows: {action}")
        self.progress_detail.set("Working…")
        self.status_var.set(f"Windows is performing: {action}…")
        generation = self._generation
        owner_hwnd = self.winfo_id()

        def worker() -> None:
            # Observe only selected targets (or direct contents), never walk the drive.
            targets = paths
            if contents_only:
                try:
                    targets = [entry.path for path in paths for entry in os.scandir(path)]
                except OSError:
                    targets = []
            before = observe_paths(targets) if deletion else {}
            error = None
            completed = False
            try:
                completed = operation() if operation else shell_file_operation(action, paths, destination, owner_hwnd)
            except Exception as exc:
                error = exc
            if rejected:
                try:
                    from ..services.sensitive_store import SensitiveStore
                    SensitiveStore().record_rejections(rejected)
                except OSError:
                    pass
            after = observe_paths(targets) if deletion else {}
            self._events.put(("operation_done", generation, action, completed, requires_rescan,
                              before, after, paths if contents_only else [], error))

        threading.Thread(target=worker, daemon=True, name="sage-file-operation").start()


    def _operation_finished(self, action: str, completed: bool, requires_rescan: bool,
                            before=None, after=None, changed_paths=(), error=None) -> None:
        self._file_operation_running = False
        self.scan_button.configure(state="normal")
        self.drive_box.configure(state="readonly")
        self.progress_bar.stop()
        self.progress_bar.configure(mode="determinate", value=0)
        self.progress_phase.set("File operation finished")
        self.progress_detail.set("Ready")
        if action == "move":
            self._clipboard_paths = []
        outcome = "completed" if completed else (
            "finished, but some files were in use and were skipped"
            if action == "permanent delete" else "cancelled or only partly completed"
        )
        if action in {"recycle", "permanent delete"}:
            changes = self.tree_panel.changes
            changes.record(before or {}, after or {})
            changes.changed.update(changed_paths)
            self._publish_changes()
            self.assistant_panel.write("SAGE", f"File operation {outcome}: {action}. {changes.notice()}")
            if self._pending_size_completion is not None:
                self._size_finished(self._pending_size_completion)
                self._pending_size_completion = None
            if error:
                getattr(self, "_messages", messagebox).showerror(APP_NAME, f"File operation failed. Some items may have changed.\n\n{error}")
            return
        if error:
            self._job_failed("File operation", error)
        if requires_rescan:
            self._pending_size_completion = None
            self.assistant_panel.write("SAGE", f"File operation {outcome}: {action}. Refreshing the drive tree.")
            self._rescan_after_operation()
        else:
            self.assistant_panel.write("SAGE", f"File operation {outcome}: {action}.")
            if self._pending_size_completion is not None:
                self._size_finished(self._pending_size_completion)
                self._pending_size_completion = None
            elif self._result is not None and not self._result.sizes_complete:
                self.status_var.set("Copy finished — background size analysis continues.")


    def _rescan_after_operation(self):
        self._start_scan()

    def _publish_changes(self):
        self.tree_panel.refresh_changes()
        self.assistant_panel.disable_changed_actions(self.tree_panel.changes)
        self._changes_var.set(self.tree_panel.changes.notice())
        self._changes_banner.grid(row=3, column=0, sticky="ew")
        self.status_var.set("Scan changed — refresh for current totals.")
        # Invalidate an in-flight answer built before this operation.
        if self._assistant_busy:
            self._conversation.cancel_reply()
            self.assistant_panel.clear_wait_facts()
            self.assistant_panel.reset_reply()
            self.assistant_panel.set_status("Stopping the answer after file changes…")


    def _on_sort_changed(self, _event: object = None) -> None:
        self.tree_panel.apply_sort(SORT_MODES.get(self._sort_var.get(), "name_asc"))


    def _on_drive_changed(self, _event: object = None) -> None:
        self._clear_drive_info()


    def _update_drive_info(self) -> None:
        result = self._result
        if result is None:
            self._clear_drive_info()
            return
        self._info_drive_var.set(f"Scanned drive: {result.volume.display_name}")
        for key in ("capacity", "used", "free"):
            self._metric_vars[key].set("Unavailable")
        capacity = self._drive_capacity.get(result.volume.drive)
        if capacity is not None:
            for key, value in zip(("capacity", "used", "free"), capacity):
                self._metric_vars[key].set(format_bytes(value))
        if result.sizes_complete:
            logical, allocated = result.directory_sizes.get(result.root_frn, (0, 0))
            self._metric_vars["logical"].set(format_bytes(logical))
            self._metric_vars["allocated"].set(format_bytes(allocated))
        else:
            self._metric_vars["logical"].set('Measuring...')
            self._metric_vars["allocated"].set('Measuring...')


    def _clear_drive_info(self) -> None:
        self._info_drive_var.set("Scan a drive to see its totals")
        for variable in self._metric_vars.values():
            variable.set('-')


    def _sync_sort(self, mode: str) -> None:
        self._sort_var.set(next(label for label, value in SORT_MODES.items() if value == mode))


    def _refresh_drive_space(self) -> None:
        """Read volume capacity off the UI thread for the display only."""
        if self._drive_refresh_closed or self._drive_refresh_active:
            return
        self._drive_refresh_job = None
        self._drive_refresh_active = True
        volumes = tuple(self._volumes.values())
        def worker():
            capacities = {}
            for volume in volumes:
                try:
                    capacities[volume.drive] = get_disk_space(volume.drive)
                except OSError:
                    pass
            self._events.put(("drive_space", capacities))
        threading.Thread(target=worker, daemon=True, name="sage-drive-graphics").start()


    def _close(self) -> None:
        if self._file_operation_running:
            self._messages.showinfo(APP_NAME, "Wait for the current Windows file operation to finish.")
            return
        self._scan_cancel.set()
        self._size_cancel.set()
        self._drive_refresh_closed = True
        self._conversation.cancel()
        if self._drive_refresh_job is not None:
            self.after_cancel(self._drive_refresh_job)
        if self._ai_status_job is not None:
            self.after_cancel(self._ai_status_job)
        self._destroy_view()

    def _destroy_view(self):
        self.destroy()


class SageApplication(SageController, tk.Tk):
    _messages = messagebox
    _folders = filedialog
    _input = simpledialog

    def __init__(self) -> None:
        super().__init__()
        self.title(f"{APP_NAME} {__version__} — {APP_SUBTITLE}")
        self.geometry(WINDOW_SIZE)
        self.minsize(*MIN_WINDOW_SIZE)
        configure_styles(ttk.Style(self))

        self._initialize_controller()
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _choose_ai_offer(self) -> str:
        dialog = tk.Toplevel(self)
        dialog.title(OFFER_TITLE)
        dialog.transient(self)
        dialog.resizable(False, False)
        dialog.grab_set()
        choice = {"value": "dismiss"}
        ttk.Label(dialog, text=OFFER_TEXT, wraplength=440, justify="left").pack(padx=18, pady=(16, 12))
        row = ttk.Frame(dialog)
        row.pack(padx=18, pady=(0, 16))

        def pick(value: str) -> None:
            choice["value"] = value
            dialog.destroy()

        ttk.Button(row, text="Download local AI", command=lambda: pick("download")).pack(side="left")
        ttk.Button(row, text="Ignore for today", command=lambda: pick("today")).pack(side="left", padx=(8, 0))
        ttk.Button(row, text="Remind me in 3 days", command=lambda: pick("later")).pack(side="left", padx=(8, 0))
        dialog.protocol("WM_DELETE_WINDOW", lambda: pick("dismiss"))
        dialog.update_idletasks()
        dialog.geometry(f"+{self.winfo_rootx() + 80}+{self.winfo_rooty() + 80}")
        self.wait_window(dialog)
        return choice["value"]

    def _open_ai_progress(self, message: str) -> None:
        dialog = tk.Toplevel(self)
        dialog.title(OFFER_TITLE)
        dialog.transient(self)
        dialog.resizable(False, False)
        ttk.Label(dialog, text=message, wraplength=440, justify="left").pack(padx=18, pady=(16, 8))
        bar = ttk.Progressbar(dialog, mode="indeterminate", length=440)
        bar.pack(padx=18, pady=(0, 16))
        bar.start(12)
        dialog.update_idletasks()
        dialog.geometry(f"+{self.winfo_rootx() + 80}+{self.winfo_rooty() + 120}")
        self._ai_progress = dialog

    def _set_ai_progress(self, message: str) -> None:
        dialog = self._ai_progress
        if dialog is None or not dialog.winfo_exists():
            return
        label = dialog.winfo_children()[0]
        label.configure(text=message)

    def _close_ai_progress(self) -> None:
        dialog = self._ai_progress
        self._ai_progress = None
        if dialog is not None and dialog.winfo_exists():
            dialog.destroy()

    def _bring_to_front(self) -> None:
        """Make the post-UAC window visible instead of leaving it behind the caller."""
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()


    def _build_ui(self) -> None:
        header = ttk.Frame(self, style="Header.TFrame", padding=(18, 12))
        header.pack(fill="x")
        ttk.Label(header, text=APP_NAME, style="App.TLabel").pack(side="left")
        ttk.Label(header, text=APP_SUBTITLE, style="Subtitle.TLabel").pack(
            side="left", padx=(12, 0), pady=(4, 0)
        )
        self.scan_button = ttk.Button(header, text="Scan drive", style="Accent.TButton", command=self._start_scan)
        self.scan_button.pack(side="right")
        self.drive_var = tk.StringVar()
        self.drive_box = ttk.Combobox(
            header, textvariable=self.drive_var, state="readonly", width=26
        )
        self.drive_box.pack(side="right", padx=(8, 10))
        self.drive_box.bind("<<ComboboxSelected>>", self._on_drive_changed)
        ttk.Label(header, text="Drive", style="HeaderField.TLabel").pack(side="right")

        self._info_frame = ttk.Frame(self, style="Header.TFrame", padding=(18, 2, 18, 8))
        self._info_frame.pack(fill="x")
        self._info_frame.columnconfigure(0, weight=1)
        self._info_drive_var = tk.StringVar(value="Scan a drive to see its totals")
        metrics = ttk.Frame(self._info_frame, style="Header.TFrame")
        metrics.grid(row=0, column=0, sticky="nsew", padx=(0, 16))
        ttk.Label(metrics, textvariable=self._info_drive_var,
                  style="HeaderInfo.TLabel", anchor="center").grid(
            row=0, column=0, columnspan=5, sticky="ew", pady=(0, 6))
        self._metric_vars = {key: tk.StringVar(value='-') for key in
                             ("capacity", "used", "free", "logical", "allocated")}
        for column, (key, label) in enumerate((
            ("capacity", "Drive Capacity"), ("used", "Used on Drive"), ("free", "Free on Drive"),
            ("logical", "File Size (scan)"), ("allocated", "Space Used (scan)"),
        )):
            metrics.columnconfigure(column, weight=1, uniform="metrics")
            ttk.Label(metrics, text=label, style="HeaderInfo.TLabel", anchor="center").grid(
                row=1, column=column, sticky="ew")
            ttk.Label(metrics, textvariable=self._metric_vars[key],
                      style="HeaderField.TLabel", font=("Segoe UI Semibold", 18),
                      width=1, anchor="center").grid(
                row=2, column=column, sticky="ew", pady=(2, 0))
        charts = ttk.Frame(self._info_frame, style="Header.TFrame")
        charts.grid(row=0, column=1, sticky="nsew")
        ttk.Label(charts, text='Drives: blue = used | green = free',
                  style="HeaderInfo.TLabel").pack(anchor="center")
        self._space_canvas = tk.Canvas(charts, width=306, height=68,
                                       highlightthickness=0, background=SURFACE)
        self._space_canvas.pack(fill="x")
        self._space_scrollbar = ttk.Scrollbar(charts, orient="horizontal",
                                              command=self._space_canvas.xview)
        self._space_canvas.configure(xscrollcommand=self._space_scrollbar.set)
        self._space_canvas.bind("<Configure>", lambda event: self._render_drive_space())

        ttk.Separator(self, orient="horizontal").pack(fill="x")

        progress_row = ttk.Frame(self, padding=(18, 8, 18, 8))
        progress_row.pack(fill="x")
        self.progress_phase = tk.StringVar(value="Ready to scan")
        self.progress_detail = tk.StringVar(value="")
        ttk.Label(progress_row, textvariable=self.progress_phase, style="Muted.TLabel", width=26).pack(side="left")
        ttk.Label(progress_row, textvariable=self.progress_detail, style="Muted.TLabel", width=24, anchor="e").pack(side="right")
        self.progress_bar = ttk.Progressbar(progress_row, mode="determinate", maximum=100)
        self.progress_bar.pack(side="left", fill="x", expand=True, padx=(8, 12))

        panes = ttk.Panedwindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=14, pady=(0, 4))
        left = ttk.Frame(panes, style="Card.TFrame", padding=1)
        right = ttk.Frame(panes, style="Card.TFrame", padding=1)
        panes.add(left, weight=3)
        panes.add(right, weight=2)
        left.rowconfigure(2, weight=1)
        left.columnconfigure(0, weight=1)
        left_header = ttk.Frame(left, style="Surface.TFrame")
        left_header.grid(row=0, column=0, sticky="ew")
        left_header.columnconfigure(0, weight=1)
        ttk.Label(left_header, text="Drive contents", style="Section.TLabel", padding=(16, 12, 16, 10)).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(left_header, text="Sort by", style="SurfaceMuted.TLabel").grid(
            row=0, column=1, padx=(0, 6))
        self._sort_var = tk.StringVar(value="Name: A to Z")
        self._sort_box = ttk.Combobox(
            left_header, textvariable=self._sort_var, state="readonly", width=25,
            values=list(SORT_MODES),
        )
        self._sort_box.grid(row=0, column=2, padx=(0, 8), pady=(4, 4))
        self._sort_box.bind("<<ComboboxSelected>>", self._on_sort_changed)
        ttk.Separator(left, orient="horizontal").grid(row=1, column=0, sticky="ew")
        self.tree_panel = TreePanel(left, on_sort=self._sync_sort)
        self.tree_panel.grid(row=2, column=0, sticky="nsew")
        self.tree_panel.tree.bind("<<TreeviewSelect>>", self._on_tree_selected)
        self.tree_panel.tree.bind("<Button-3>", self._show_tree_menu)
        self.tree_panel.tree.bind("<Double-1>", self._open_on_double_click)
        self.tree_panel.tree.bind("<Control-c>", self._copy_selection)
        self.tree_panel.tree.bind("<Control-x>", self._cut_selection)
        self.tree_panel.tree.bind("<Control-v>", self._paste_selection)
        self.tree_panel.tree.bind("<Delete>", self._recycle_selection)
        self.tree_panel.tree.bind("<F2>", self._rename_selection)
        self._tree_menu = tk.Menu(self, tearoff=False)
        self._changes_banner = ttk.Frame(left, padding=(12, 6))
        self._changes_var = tk.StringVar()
        ttk.Label(self._changes_banner, textvariable=self._changes_var, wraplength=650).pack(side="left", fill="x", expand=True)
        ttk.Button(self._changes_banner, text="Refresh analysis", command=self._start_scan).pack(side="right")
        self.assistant_panel = AssistantPanel(right, self._answer, on_cancel=self._cancel_answer, suggest=self._path_suggestions)
        self.assistant_panel.pack(fill="both", expand=True)

        self.status_var = tk.StringVar(value="Ready")
        footer = ttk.Frame(self)
        footer.pack(fill="x", padx=18, pady=(2, 6))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status_var, style="Status.TLabel").grid(
            row=0, column=0, sticky="ew"
        )


    def _show_tree_menu(self, event: tk.Event) -> None:
        iid = self.tree_panel.tree.identify_row(event.y)
        if not iid:
            return
        if iid not in self.tree_panel.tree.selection():
            self.tree_panel.tree.selection_set(iid)
        paths = self._selected_paths()
        selected = bool(paths) and not self._file_operation_running
        self._show_sage_menu(event, paths, selected)


    def _show_sage_menu(self, event, paths, selected):
        menu = self._tree_menu
        menu.delete(0, "end")
        menu.add_command(label="Ask SAGE", command=lambda: self._on_tree_ask_sage(paths[0]), state="normal" if len(paths) == 1 and selected else "disabled")
        menu.add_separator()
        menu.add_command(label="Open", command=self._open_selection, state="normal" if selected else "disabled")
        menu.add_command(label="Show in Explorer", command=self._reveal_selection, state="normal" if selected else "disabled")
        menu.add_command(label="Copy path", command=self._copy_path, state="normal" if selected else "disabled")
        menu.add_separator()
        menu.add_command(label="Copy", command=self._copy_selection, state="normal" if selected else "disabled")
        menu.add_command(label="Cut", command=self._cut_selection, state="normal" if selected else "disabled")
        menu.add_command(label="Paste", command=self._paste_selection,
                         state="normal" if self._clipboard_paths and not self._file_operation_running else "disabled")
        menu.add_command(label="Copy to…", command=self._copy_to, state="normal" if selected else "disabled")
        menu.add_command(label="Move to…", command=self._move_to, state="normal" if selected else "disabled")
        menu.add_separator()
        menu.add_command(label="Rename…", command=self._rename_selection,
                         state="normal" if len(paths) == 1 and selected else "disabled")
        menu.add_command(label="Send to Recycle Bin…", command=self._recycle_selection,
                         state="normal" if selected else "disabled")
        menu.add_separator()
        menu.add_command(label="Properties", command=self._properties_selection,
                         state="normal" if len(paths) == 1 and selected else "disabled")
        menu.add_separator()
        native_available = selected and len({os.path.normcase(os.path.dirname(p)) for p in paths}) == 1
        menu.add_command(label="More Windows options", command=lambda: self._show_native_menu(paths, event),
                         state="normal" if native_available else "disabled")
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()


    def _open_on_double_click(self, event: tk.Event) -> None:
        iid = self.tree_panel.tree.identify_row(event.y)
        result = self._result
        if not iid.startswith("frn:") or result is None:
            return
        record = result.records.get(int(iid.split(":", 1)[1]))
        if record and not record.is_directory:
            self.tree_panel.tree.selection_set(iid)
            self._open_selection()


    def _render_drive_space(self) -> None:
        """Draw read-only used/free pies using the existing background capacity data."""
        canvas = self._space_canvas
        canvas.delete("all")
        width = max(306, len(self._volumes) * 102)
        canvas.configure(scrollregion=(0, 0, width, 68))
        if width > canvas.winfo_width():
            self._space_scrollbar.pack(fill="x")
        else:
            self._space_scrollbar.pack_forget()
        if not self._volumes:
            canvas.create_text(153, 38, text="No fixed NTFS drives found", fill=TEXT_SECONDARY)
        for index, volume in enumerate(self._volumes.values()):
            x = index * 102 + 51
            capacity = self._drive_capacity.get(volume.drive)
            tag = f"drive:{volume.drive}"
            if capacity is None or capacity[0] <= 0:
                canvas.create_text(x, 10, text=volume.drive, fill=TEXT, tags=tag)
                canvas.create_oval(x - 36, 20, x + 36, 48, fill="#E0E0E0", outline="", tags=tag)
                canvas.create_text(x, 62, text="Unavailable", fill=TEXT_SECONDARY,
                                   font=("Segoe UI", 9), tags=tag)
                continue
            total, used, free = capacity
            fraction = max(0, min(1, free / total))
            canvas.create_text(x, 10, text=f"{volume.drive} | {fraction * 100:.1f}% free",
                               fill=TEXT, font=("Segoe UI", 8), tags=tag)
            # Two ellipse layers give a shallow 3D appearance without a plotting dependency.
            for offset, blue, green in ((6, "#084B86", "#176841"), (0, ACCENT, "#26945D")):
                box = (x - 36, 20 + offset, x + 36, 48 + offset)
                canvas.create_oval(*box, fill=blue, outline="", tags=(tag, "used"))
                if fraction == 1:
                    canvas.create_oval(*box, fill=green, outline="", tags=(tag, "free"))
                elif fraction > 0:
                    canvas.create_arc(*box, start=90, extent=fraction * 360, style="pieslice",
                                      fill=green, outline="", tags=(tag, "free"))
            canvas.create_text(x, 62, text=f"{format_bytes(free)} free", fill=TEXT_SECONDARY,
                               font=("Segoe UI Semibold", 9), tags=tag)
