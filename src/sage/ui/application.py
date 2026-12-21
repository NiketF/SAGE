"""Toolkit-independent SAGE desktop job controller."""

from __future__ import annotations

import queue
import os
import subprocess
import re
import json
import sys
from pathlib import Path
import threading
import time
from collections.abc import Callable
from dataclasses import replace

from ..config import APP_NAME
from ..models import ScanResult, VolumeInfo
from ..platform.windows import lower_current_thread_priority
from ..platform.windows.drives import get_disk_space, list_ntfs_volumes
from ..platform.windows.file_operations import delete_permanently, empty_recycle_bin, shell_file_operation, show_properties
from ..services.scan_changes import observe_paths, ScanChanges
from ..services.cleanup import CleanupSuggestion, check_live_cache, direct_cache_allowed
from ..services.evidence import EvidenceAssistant, format_bytes
from ..services.local_ai import OllamaClient
from ..services.conversation import DriveAssistant as ConversationAssistant
from ..services.scanner import analyze_sizes, scan_ntfs
from ..services.scan_facts import build_scan_facts
from ..services.scan_timing import write_ai_timings, write_scan_timings
from ..services.suggestions import suggest, warm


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
        self._events = self._new_event_queue()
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
        self._scan_fact_snapshot = None
        self._drive_capacity = {}
        self._drive_refresh_job = None
        self._drive_refresh_active = False
        self._drive_refresh_closed = False

        self._ai_status_job = None
        self._ai_warming = False
        self._ai_runtime = OllamaClient()
        self._ai_recovery_delay = 5
        self._ai_recovery_at = 0.0
        self._ai_missing = False
        self._ai_timings = None
        self._build_ui()
        if not hasattr(self._events, 'resume'):
            self.after(50, self._drain_events)
        self.after(200, self._bring_to_front)
        self._warm_ai()
        self._load_volumes()
        self._drive_refresh_job = self.after(400, self._refresh_drive_space)

    def _new_event_queue(self):
        return queue.SimpleQueue()


    def _warm_ai(self) -> None:
        if self._drive_refresh_closed or self._ai_warming:
            return
        self._ai_warming = True
        if self._ai_status_job is not None:
            self.after_cancel(self._ai_status_job)
            self._ai_status_job = None
        self.assistant_panel.model_status.set("Local AI: Loading")
        if not self._assistant_busy:
            self.assistant_panel.set_status("Loading local AI…")

        started = time.monotonic()
        timings = None
        if os.environ.get("SAGE_AI_TIMINGS") == "1":
            timings = {"status": "loading", "started_unix_seconds": time.time()}
            if self._ai_timings is None:
                self._ai_timings = {"startup": dict(timings), "replies": []}
                write_ai_timings(self._ai_timings)

        def worker() -> None:
            client = self._ai_runtime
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
                status = f"Local AI unavailable: {exc}"
            state = client.runtime_state()
            if state != "Online" and status == "Ready for your question.":
                status = "Local AI unavailable: Ollama responded, but the model did not stay loaded."
                if timings is not None:
                    timings["status"] = "not_resident"
            if timings is None:
                self._events.put(("ai_warmup_done", state, status))
                return
            running = client.running_model()
            timings.update(model=client.model, online=running is not None,
                           warmup_seconds=round(time.monotonic()-started, 3))
            if running is not None:
                for key in ("size", "size_vram", "context_length"):
                    if type(running.get(key)) is int:
                        timings[key] = running[key]
            self._events.put(("ai_warmup_done", state, status, timings, started))

        threading.Thread(target=worker, daemon=True, name="sage-ai-warmup").start()


    def _refresh_ai_status(self) -> None:
        self._ai_status_job = None

        if self._drive_refresh_closed:
            return

        def worker() -> None:
            self._events.put(("ai_status", self._ai_runtime.runtime_state(), None))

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
        cleanup_client = getattr(self, '_cleanup_explanation_client', None)
        if cleanup_client is not None:
            cleanup_client.cancel()
            self._cleanup_explanation_client = None
        self._scan_cancel.set()
        self._size_cancel.set()
        self._scan_cancel = threading.Event()
        self._size_cancel = threading.Event()
        self._generation += 1
        generation = self._generation
        self._scan_started_at = time.monotonic()
        self._result = None
        self._scan_fact_snapshot = None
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
        resume = getattr(self._events, 'resume', None)
        deadline = time.monotonic() + 0.008 if resume else None
        try:
            while deadline is None or time.monotonic() < deadline:
                event = self._events.get_nowait()
                if event[0] in {"ai_status", "ai_warmup_done"}:
                    if event[0] == "ai_warmup_done":
                        self._ai_warming = False
                    elif self._ai_warming:
                        continue
                    _, state, startup_status = event[:3]
                    self.assistant_panel.model_status.set(f"Local AI: {state}")
                    if state == "Online":
                        self._ai_missing = False
                        self._ai_recovery_delay = 5
                        self._ai_recovery_at = 0.0
                    elif event[0] == "ai_warmup_done":
                        self._ai_recovery_at = time.monotonic() + self._ai_recovery_delay
                        self._ai_recovery_delay = min(60, self._ai_recovery_delay * 2)
                    elif state in {"Unloaded", "Offline"}:
                        # A single slow health probe should not compete with an active reply.
                        if (self._ai_missing and not self._assistant_busy
                                and time.monotonic() >= self._ai_recovery_at):
                            self._warm_ai()
                            continue
                        self._ai_missing = True
                    if len(event) > 3:
                        self._ai_timings["startup"] = event[3]
                        event[3]["status_handoff_seconds"] = round(time.monotonic()-event[4], 3)
                        write_ai_timings(self._ai_timings)
                    if startup_status and not self._assistant_busy:
                        self.assistant_panel.set_status(startup_status)
                    if self._ai_status_job is not None:
                        self.after_cancel(self._ai_status_job)
                    self._ai_status_job = self.after(5000, self._refresh_ai_status)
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
                elif kind == 'scan_facts_ready':
                    _, _, result, facts = event
                    if result is self._result:
                        self._scan_fact_snapshot = (result, facts)
                elif kind == 'cleanup_done':
                    self._cleanup_finished(*event[2:])
                elif kind == 'cleanup_explanation':
                    _, _, path, explanation = event
                    changes = self.tree_panel.changes
                    if not self._assistant_busy and not changes.affected(path):
                        self.assistant_panel.show_cleanup_explanation(path, explanation)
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
                        inventory = self._conversation.last_timings.get("status") == "removal_inventory"
                        if inventory:
                            self.assistant_panel.add_cleanup_actions(suggestions, self._delete_suggestion, show_details=False)
                        else:
                            self.assistant_panel.add_cleanup_actions(suggestions, self._delete_suggestion)
                        if not inventory:
                            self._conversation.remember_suggestions(suggestions)
                    if len(event) > 5 and event[5]:
                        self.assistant_panel.add_open_buttons(event[5], self._open_settings)
                    self.assistant_panel.set_reply_context(self._conversation.active_target,self._conversation.reply_actions)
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
        finally:
            if self.winfo_exists():
                if resume:
                    resume()
                else:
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
        self._fresh_selection = None
        self.assistant_panel.set_selected_item(None)
        if hasattr(self.assistant_panel, "set_scan_prompts"):
            self.assistant_panel.set_scan_prompts(conversation=None)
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
        last_progress = 0.0

        def publish_progress(current, total):
            nonlocal last_progress
            now = time.monotonic()
            if current >= total or now - last_progress >= 0.125:
                last_progress = now
                self._events.put(("index_progress", generation, current, total))

        self._conversation.start_indexing(
            on_progress=publish_progress,
            on_semantic_progress=lambda state: self._events.put(("semantic_progress", generation, state)),
            sizes_ready=sizes_ready,
            build_similarity=True,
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
        cancel = getattr(self, '_size_cancel', None)
        if cancel is not None and getattr(type(self.assistant_panel), 'shows_wait_facts', True):

            def collect_facts():
                facts = build_scan_facts(result, cancel.is_set)
                if not cancel.is_set():
                    self._events.put(('scan_facts_ready', generation, result, facts))

            threading.Thread(target=collect_facts, daemon=True, name='sage-scan-facts').start()
        self.tree_panel.refresh_loaded_rows()
        self.progress_bar.configure(mode="indeterminate")
        self.progress_bar.start(12)
        self.progress_phase.set("Finishing file search")
        self.progress_detail.set("Saving scan measurements…")
        self.assistant_panel.semantic_text.set("Preparing similarity search from scan metadata…")
        if hasattr(self.assistant_panel, "set_scan_prompts"):
            self.assistant_panel.set_scan_prompts(conversation=self._conversation)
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
            # The worker posts its results back to the UI thread.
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
            suggestions = conversation.verified_scan_caches()
            if callable(getattr(type(getattr(self, "assistant_panel", None)), "show_scan_caches", None)):
                # Restore the scan's complete cleanup list with separate review
                # actions for entries that cannot be cleared directly.
                direct = {item.path.casefold(): item for item in suggestions}
                candidates = conversation.tools.cleanup_suggestions(limit=None)
                suggestions = [direct.get(item.path.casefold()) or replace(item, action="review_cache")
                               for item in candidates]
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
        if callable(getattr(type(self.assistant_panel), "show_scan_caches", None)):
            self.assistant_panel.show_scan_caches(suggestions, self._delete_suggestion)
        elif suggestions:
            self.assistant_panel.write('SAGE', 'Verified caches, largest first. Clearing a cache permanently removes its temporary files. The owning app may download or rebuild them.')
            self.assistant_panel.add_cleanup_actions(suggestions, self._delete_suggestion)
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


    def _current_wait_facts(self, result, question):
        snapshot = self._scan_fact_snapshot
        if (result is None or result is not self._result or not snapshot or snapshot[0] is not result
                or self.tree_panel.changes.stale):
            return ()
        terms = set(re.findall(r'\b\w{3,}\b', question.casefold()))
        ignored = {'the', 'and', 'for', 'this', 'what', 'where', 'files', 'file', 'drive', 'can', 'show', 'find'}
        return tuple(sorted(snapshot[1], key=lambda fact: -len(
            (terms - ignored).intersection(re.findall(r'\b\w{3,}\b', fact.casefold())))))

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


    def _answer(self, question: str, quoted: str = "", *, use_selection=True) -> str | None:
        conversation = self._conversation
        if self._file_operation_running:
            return "Wait for the current Windows operation to finish, then ask again."
        if self._assistant_busy:
            return "I am still answering the previous question. Please try again shortly."
        cleanup_client = getattr(self, '_cleanup_explanation_client', None)
        if cleanup_client is not None:
            cleanup_client.cancel()
            self._cleanup_explanation_client = None
        self._assistant_busy = True
        self._assistant_request_id += 1
        request_id = self._assistant_request_id
        generation = self._generation
        workflow=self.assistant_panel.request_workflow
        active_item = self.assistant_panel.get_selected_item() if use_selection else None
        selected_paths = (active_item,) if active_item else ()
        fresh_selection = bool(active_item and active_item == getattr(self, '_fresh_selection', None))
        if use_selection:
            self._fresh_selection = None
        result = self._result
        self.assistant_panel.begin_reply(facts_provider=lambda: self._current_wait_facts(result, question))
        started = time.monotonic()
        report = None
        if self._ai_timings is not None:
            report = {"request_id": request_id, "submitted_unix_seconds": time.time(),
                      "has_scan": conversation.result is not None}

        def emit_token(token):
            self._events.put(("assistant_token", generation, request_id, token, report, started))

        def worker() -> None:
            lower_current_thread_priority()
            suggestions: list[CleanupSuggestion] = []
            links: list[dict] = []
            try:
                answer = conversation.ask(
                    question, selected_paths, quoted=quoted, workflow=workflow,
                    **({'fresh_selection': True} if fresh_selection else {}),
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
                    {**{key.replace("_duration", "_seconds"): round(call[key]/1e9, 3) for key in
                        ("load_duration", "prompt_eval_duration", "eval_duration") if type(call.get(key)) is int},
                     **{key: call[key] for key in ("request_seconds", "first_output_seconds") if key in call}}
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
        self._fresh_selection = path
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
            self._reveal_path(paths[0])


    def _reveal_path(self, path: str) -> None:
        try:
            subprocess.Popen(["explorer.exe", "/select,", path])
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


    def _permanent_delete_selection(self) -> None:
        paths = self._selected_paths()
        if not paths or self._file_operation_running:
            return
        result = self._result
        generation = self._generation
        before = observe_paths(paths)
        if any(not identity for identity in before.values()):
            self._messages.showerror(APP_NAME, "Windows could not verify every selected item. Refresh and try again.")
            return
        preview = "\n".join(paths[:5])
        if len(paths) > 5:
            preview += f"\n… and {len(paths) - 5} more"
        if not self._messages.askyesno(
            "Delete permanently",
            f"Delete {len(paths)} selected item(s)?\n\n{preview}\n\n"
            "Folders are deleted with their contents. This skips the Recycle Bin.",
            icon="warning", parent=self,
        ):
            return
        if generation != self._generation or result is not self._result:
            return

        owner = self.winfo_id()

        def delete_selected():
            if observe_paths(paths) != before:
                raise PermissionError("The selected items changed. Select them again before deleting.")
            return shell_file_operation("permanent delete", paths, owner_hwnd=owner)

        self._run_file_operation("permanent delete", paths, operation=delete_selected)


    def _delete_suggestion(self, suggestion: CleanupSuggestion) -> None:
        result = self._result
        conversation = self._conversation
        if result is None or self._file_operation_running:
            return
        if self.tree_panel.changes.affected(suggestion.path):
            self._messages.showinfo(APP_NAME, "This cleanup item has changed. Refresh before using this old suggestion.")
            return
        if suggestion.action == 'review_app' or suggestion.action.startswith('uninstall:'):
            try:
                self._open_settings('ms-settings:appsfeatures')
            except OSError as exc:
                self._messages.showerror(APP_NAME, f"Could not open Installed apps. {exc}")
            return
        if (not direct_cache_allowed(suggestion) and
                (suggestion.action != 'empty_recycle_bin' or suggestion not in conversation.cleanup_suggestions())):
            self._messages.showinfo(APP_NAME, "This item has no verified cleanup action.")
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
            if self._result is not result or self._conversation is not conversation:
                raise PermissionError('The scan changed. Refresh the cleanup list before using this action.')
            if suggestion.action == "empty_recycle_bin":
                empty_recycle_bin(result.volume.drive)
                return True
            current = conversation.confirm_removable(suggestion.path)
            if current is None:
                raise PermissionError('This cache could not be verified again. Refresh the scan.')
            return delete_permanently(current.path, current.contents_only, rejected,
                                      validate=lambda: check_live_cache(result, current)) == 0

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
                messages = getattr(self, "_messages", None)
                if messages is None:
                    from tkinter import messagebox as messages
                messages.showerror(APP_NAME, f"File operation failed. Some items may have changed.\n\n{error}")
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
        cleanup_client = getattr(self, '_cleanup_explanation_client', None)
        if cleanup_client is not None:
            cleanup_client.cancel()
        self._conversation.cancel()
        self._ai_runtime.shutdown()
        if self._drive_refresh_job is not None:
            self.after_cancel(self._drive_refresh_job)
        if self._ai_status_job is not None:
            self.after_cancel(self._ai_status_job)
        self._destroy_view()

    def _destroy_view(self):
        self.destroy()


def __getattr__(name):
    """Support old developer tools without importing Tk for the Qt app."""
    if name == "SageApplication":
        from .legacy_application import SageApplication
        return SageApplication
    if name == "messagebox":
        from tkinter import messagebox
        return messagebox
    raise AttributeError(name)
