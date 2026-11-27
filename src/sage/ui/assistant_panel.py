"""Evidence assistant pane."""

from __future__ import annotations

import tkinter as tk
import time
from collections.abc import Callable
from tkinter import ttk

from ..services.evidence import format_bytes
from ..services.suggestions import apply_suggestion
from .floating_button import FloatingAskButton
from .markdown import markdown_spans
from .styles import (
    ACCENT, CONTROL_BORDER, FONT, FONT_CODE, FONT_SEMIBOLD,
    SELECTION, SURFACE, TEXT, TEXT_SECONDARY,
)

# Cycling status messages shown while the AI is processing.
# These are illustrative progress stages — not claims about actual model internals.
_THINKING_PHASES = (
    "Thinking through your question\u2026",
    "Pondering the details\u2026",
    "Finding relevant information\u2026",
    "Analyzing the results\u2026",
    "Preparing your response\u2026",
)
_PHASE_INTERVAL_MS = 3400  # time between automatic phase transitions
_DOTS_FRAMES = ("\u2009\u2009\u2009", "\u00b7\u2009\u2009", "\u00b7\u00b7\u2009", "\u00b7\u00b7\u00b7")  # pulsing dots


class AssistantPanel(ttk.Frame):
    def __init__(self, parent: tk.Misc, on_question: Callable[[str, str], str | None], *, on_cancel=None, suggest=None) -> None:
        super().__init__(parent, style="Surface.TFrame")
        self.on_question = on_question
        self.on_cancel=on_cancel
        self._suggest = suggest
        self.request_workflow="auto"
        self._workflow_override=None
        self._busy = False
        self._cleanup_buttons = []
        self._reply_mark: str | None = None
        self._reply_buffer = ""
        self._render_job: str | None = None
        self._spinner_job: str | None = None
        self._phase_job: str | None = None
        self._check_sel_job: str | None = None
        self._started = 0.0
        self._phase = "Ready"
        self._phase_index = 0
        self._dot_index = 0
        self._got_backend_status = False
        self._facts_provider = None
        self._facts_active = False
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        # ── Section header ────────────────────────────────────────────
        header = ttk.Frame(self, style="Surface.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(header, text="Assistant", style="Section.TLabel", padding=(16, 12, 8, 10)).pack(side="left")
        self.model_status = tk.StringVar(value="Local AI: Loading")
        self._model_status_label = ttk.Label(header, textvariable=self.model_status, style="SurfaceMuted.TLabel",
                  padding=(0, 12, 16, 10), cursor="hand2")
        self._model_status_label.pack(side="right")
        ttk.Separator(self, orient="horizontal").grid(row=1, column=0, columnspan=2, sticky="ew")

        # ── Transcript ────────────────────────────────────────────────
        self.transcript = tk.Text(
            self,
            wrap="word",
            state="disabled",
            borderwidth=0,
            highlightthickness=0,
            relief="flat",
            padx=16,
            pady=12,
            font=FONT,
            background=SURFACE,
            foreground=TEXT,
            selectbackground=SELECTION,
            selectforeground=TEXT,
            inactiveselectbackground=SELECTION,
            spacing1=2,
            spacing3=2,
            exportselection=False,
        )
        self.transcript.grid(row=2, column=0, sticky="nsew")
        self._quote = ""
        self._pending_quote = ""
        self._mouse_pressed = False
        self._hover_button = FloatingAskButton(
            self.transcript, command=self._on_ask_selection_clicked, text="Ask SAGE"
        )
        self.transcript.bind("<ButtonPress-1>", self._on_transcript_press)
        self.transcript.bind("<ButtonRelease-1>", self._on_transcript_release)
        self.transcript.bind("<<Selection>>", self._on_transcript_selection)
        self.transcript.bind("<Button-3>", self._show_transcript_menu)
        self.transcript.bind("<MouseWheel>", lambda _e: self._hover_button.hide())
        self.transcript.bind("<Escape>", lambda _e: self._hover_button.hide())
        self.transcript.bind("<Configure>", lambda _e: self._hover_button.hide())

        def _on_transcript_scroll(*args):
            self._hover_button.hide()
            return self.transcript.yview(*args)

        scrollbar = ttk.Scrollbar(self, orient="vertical", command=_on_transcript_scroll)
        scrollbar.grid(row=2, column=1, sticky="ns")
        self.transcript.configure(yscrollcommand=scrollbar.set)
        self.transcript.tag_configure("speaker", font=("Segoe UI Semibold", 9), spacing3=4)
        self.transcript.tag_configure("speaker_sage", foreground=ACCENT)
        self.transcript.tag_configure("speaker_you", foreground=TEXT_SECONDARY)
        self.transcript.tag_configure("bold", font=FONT_SEMIBOLD)
        self.transcript.tag_configure("heading", font=FONT_SEMIBOLD, spacing1=10, spacing3=2)
        self.transcript.tag_configure("italic", font=("Segoe UI", 10, "italic"))
        self.transcript.tag_configure("code", font=FONT_CODE, background="#F5F5F5")

        # Context menu for transcript (read-only)
        self._transcript_menu = tk.Menu(self, tearoff=False)
        self._transcript_menu.add_command(label="Copy", command=self._copy_transcript)
        self._transcript_menu.add_command(label="Select All", command=self._select_all_transcript)

        # ── Footer: activity + quote + composer ───────────────────────
        ttk.Separator(self, orient="horizontal").grid(row=3, column=0, columnspan=2, sticky="ew")
        footer = ttk.Frame(self, style="Surface.TFrame", padding=(16, 10, 16, 14))
        footer.grid(row=4, column=0, columnspan=2, sticky="ew")
        footer.columnconfigure(0, weight=1)

        workflow_bar=ttk.Frame(footer,style="Surface.TFrame")
        workflow_bar.grid(row=6,column=0,sticky="ew",pady=(8,0))
        workflow_bar.columnconfigure(0,weight=1)
        self.semantic_text=tk.StringVar(value="Similarity search uses filenames, hierarchy and approved text only.")
        self.semantic_label=ttk.Label(footer,textvariable=self.semantic_text,style="SurfaceMuted.TLabel",width=1,cursor="hand2")
        self.semantic_label.grid(row=8,column=0,sticky="ew",pady=(4,0))
        self.semantic_label.bind('<Configure>',lambda event:self.semantic_label.configure(wraplength=max(80,event.width)))
        self.assess_button=ttk.Button(workflow_bar,text="Assess drive",command=lambda:
            self._submit_action("Assess the scanned drive: space distribution, supported cleanup options, impact and conclusion.",workflow="assess"))
        self.assess_button.grid(row=0,column=1,padx=(6,0))
        self.stage_text=tk.StringVar(value="Ask naturally. SAGE resolves the target and scope automatically.")
        self.stage_label=ttk.Label(footer,textvariable=self.stage_text,style="SurfaceMuted.TLabel",width=1,cursor="hand2")
        self.stage_label.grid(row=7,column=0,sticky="ew",pady=(4,0))
        self.stage_label.bind('<Configure>',lambda event:self.stage_label.configure(wraplength=max(80,event.width)))

        # Activity indicator
        self.activity = ttk.Frame(footer, style="Surface.TFrame")
        self.activity.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        self._dots_var = tk.StringVar(value="")
        self._dots_label = ttk.Label(self.activity, textvariable=self._dots_var,
                                     style="AccentMuted.TLabel", width=4)
        self._dots_label.pack(side="left")
        self.activity_text = tk.StringVar(value="Ready for your question.")
        self._activity_label = ttk.Label(self.activity, textvariable=self.activity_text,
                                         style="SurfaceMuted.TLabel", width=1, anchor="w", justify="left", cursor="hand2")
        self._activity_label.pack(side="left", padx=(0, 8), fill="x", expand=True)
        self.activity.bind("<Configure>", lambda event:
                           self._activity_label.configure(wraplength=max(80,event.width-48)))

        self._selected_item: str | None = None
        self.selected_bar = ttk.Frame(footer, style="Surface.TFrame")
        self.selected_bar.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        self.selected_bar.columnconfigure(0, weight=1)
        self.selected_text = tk.StringVar()
        self.selected_label = ttk.Label(self.selected_bar, textvariable=self.selected_text, style="SurfaceMuted.TLabel")
        self.selected_label.grid(row=0, column=0, sticky="ew")
        self.selected_clear_btn = ttk.Button(self.selected_bar, text="Clear", style="Quote.TButton", command=self.clear_selected_item)
        self.selected_clear_btn.grid(row=0, column=1, padx=(8, 0))
        self.selected_bar.grid_remove()

        # Quote bar
        self.quote_bar = ttk.Frame(footer, style="Quote.TFrame", padding=(10, 5, 6, 5))
        self.quote_bar.grid(row=2, column=0, sticky="ew", pady=(0, 6))
        self.quote_bar.columnconfigure(0, weight=1)
        self.quote_text = tk.StringVar()
        ttk.Label(self.quote_bar, textvariable=self.quote_text, style="Quote.TLabel", width=1).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(self.quote_bar, text="Clear", style="Quote.TButton", command=self.clear_quote).grid(
            row=0, column=1, padx=(8, 0)
        )
        self.quote_bar.grid_remove()

        self.target_text=tk.StringVar(value='')
        self.target_label=ttk.Label(footer,textvariable=self.target_text,style="SurfaceMuted.TLabel",width=1)
        self.target_label.grid(row=4,column=0,sticky='ew',pady=(6,0))
        self.target_label.bind('<Configure>',lambda event:self.target_label.configure(wraplength=max(80,event.width)))
        self.reply_actions=ttk.Frame(footer,style="Surface.TFrame")
        self.reply_actions.grid(row=5,column=0,sticky='ew',pady=(4,0))

        # Composer
        composer = ttk.Frame(footer, style="Surface.TFrame")
        composer.grid(row=3, column=0, sticky="ew")
        composer.columnconfigure(0, weight=1)
        composer.rowconfigure(0, weight=1)

        self.question = tk.Text(
            composer,
            wrap="word",
            height=3,
            font=FONT,
            background=SURFACE,
            foreground=TEXT,
            borderwidth=0,
            relief="flat",
            highlightthickness=1,
            highlightcolor=ACCENT,
            highlightbackground=CONTROL_BORDER,
            padx=10,
            pady=8,
            undo=True,
            insertbackground=TEXT,
            selectbackground=SELECTION,
            selectforeground=TEXT,
        )
        self.question.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self.question.bind("<Return>", self._submit)
        self.question.bind("<KP_Enter>", self._submit)
        self.question.bind("<Shift-Return>", self._newline)
        self.question.bind("<Shift-KP_Enter>", self._newline)
        self.question.bind("<Control-Return>", self._submit)
        self.question.bind("<Button-3>", self._show_prompt_menu)
        self._suggestion_fragment = None
        self._suggestion_paths: list[str] = []
        self._suggestion_armed = False
        self._suggestion_text = None
        self._suggestion_job = None
        self._suggestion_popup = None
        self._left_ctrl = False
        self._ctrl_completion = False
        if suggest is not None:
            self.question.bind("<KeyPress>", self._suggestion_key, add="+")
            self.question.bind("<KeyRelease-Control_L>", self._left_ctrl_up, add="+")
            self.question.bind("<KeyRelease>", self._schedule_suggestions, add="+")
            self.question.bind("<Down>", self._move_suggestion)
            self.question.bind("<Up>", self._move_suggestion)
            self.question.bind("<Escape>", self._escape_suggestions)
            self.question.bind("<Tab>", self._accept_armed_suggestion)
            self.question.bind("<FocusOut>", self._hide_suggestions_later, add="+")
            self.bind("<Destroy>", self._destroy_suggestions, add="+")

        btn_frame = ttk.Frame(composer, style="Surface.TFrame")
        btn_frame.grid(row=0, column=1, sticky="ns")
        btn_frame.rowconfigure(1, weight=1)
        self.ask_button = ttk.Button(btn_frame, text="Ask", style="Accent.TButton",
                                     command=self._submit, width=6)
        self.ask_button.grid(row=0, column=0, sticky="ew")
        self.stop_button=ttk.Button(btn_frame,text="Stop",width=6,state="disabled",command=lambda:self.on_cancel() if self.on_cancel else None)
        self.stop_button.grid(row=1,column=0,sticky="ew",pady=(6,0))

        ttk.Label(composer, text="Enter to send   ·   Shift+Enter for a new line   ·   Hold Left Ctrl for suggestions", style="Hint.TLabel").grid(
            row=1, column=0, sticky="w", pady=(3, 0)
        )

        # Context menu for prompt (editable)
        self._prompt_menu = tk.Menu(self, tearoff=False)
        self._prompt_menu.add_command(label="Cut", command=self._cut_prompt)
        self._prompt_menu.add_command(label="Copy", command=self._copy_prompt)
        self._prompt_menu.add_command(label="Paste", command=self._paste_prompt)
        self._prompt_menu.add_separator()
        self._prompt_menu.add_command(label="Select All", command=self._select_all_prompt)

        self.write(
            "SAGE",
            "Hey! I\u2019m SAGE. Click a folder in the list and ask about it, "
            "or name a folder, and I will answer from the scan.",
        )

    # ── Transcript helpers ────────────────────────────────────────────

    def write(self, speaker: str, message: str) -> None:
        self._hover_button.hide()
        self.transcript.configure(state="normal")
        if self.transcript.index("end-1c") != "1.0":
            self.transcript.insert("end", "\n\n")
        self.transcript.insert("end", f"{speaker}\n", ("speaker", "speaker_sage" if speaker == "SAGE" else "speaker_you"))
        for text, tags in markdown_spans(message) if speaker == "SAGE" else [(message, ())]:
            self.transcript.insert("end", text, tags)
        self.transcript.see("end")
        self.transcript.configure(state="disabled")

    def _on_transcript_press(self, _event: tk.Event) -> None:
        self._mouse_pressed = True
        self._hover_button.hide()

    def _on_transcript_release(self, _event: tk.Event) -> None:
        self._mouse_pressed = False
        self._schedule_selection_check()

    def _on_transcript_selection(self, _event: object = None) -> None:
        if not self._mouse_pressed:
            self._schedule_selection_check()

    def _schedule_selection_check(self) -> None:
        if self._check_sel_job:
            self.after_cancel(self._check_sel_job)
        self._check_sel_job = self.after(20, self._check_transcript_selection)

    def _check_transcript_selection(self) -> None:
        self._check_sel_job = None
        ranges = self.transcript.tag_ranges("sel")
        if not ranges:
            self._pending_quote = ""
            self._hover_button.hide()
            return
        text = self.transcript.get(ranges[0], ranges[1]).strip()
        if not text:
            self._pending_quote = ""
            self._hover_button.hide()
            return
        self._pending_quote = text
        bbox = self.transcript.bbox(ranges[0])
        btn_w = self._hover_button.WIDTH
        btn_h = self._hover_button.HEIGHT
        t_w = self.transcript.winfo_width()
        if bbox:
            bx, by, bw, bh = bbox
            x = max(8, min(bx, t_w - btn_w - 24 if t_w > btn_w else 8))
            y = by - btn_h - 6
            if y < 2:
                y = by + bh + 6
        else:
            x, y = 8, 8
        self._hover_button.show(x, y)

    def _on_ask_selection_clicked(self) -> None:
        self._hover_button.hide()
        if self._pending_quote:
            self._apply_quote(self._pending_quote)
            self.question.focus_set()

    def _apply_quote(self, text: str) -> None:
        self._quote = text[:2000]
        preview = " ".join(text.split())
        suffix = "\u2026" if len(preview) > 200 else ""
        self.quote_text.set(f"Asking about: \u201c{preview[:200]}{suffix}\u201d")
        self.quote_bar.grid()

    def _capture_selection(self, _event: object = None) -> None:
        ranges = self.transcript.tag_ranges("sel")
        text = self.transcript.get(ranges[0], ranges[1]).strip() if ranges else ""
        if text:
            self._apply_quote(text)

    def set_selected_item(self, path: str | None) -> None:
        """Show the folder a click will use when the question does not name another one."""
        self._selected_item = path
        if not path:
            self.selected_bar.grid_remove()
            return
        self.selected_text.set(f"Selected: {path}")
        self.selected_bar.grid()

    def set_reply_context(self, target, actions):
        """Display engine-verified context; buttons reuse normal chat submission."""
        self.target_text.set(target or '')
        for child in self.reply_actions.winfo_children():child.destroy()
        for index,action in enumerate(actions[:8]):
            label=action['label'] if action['question']=='show more' else f"Choose {action['question']}"
            ttk.Button(self.reply_actions,text=label,command=lambda q=action['question']:self._submit_action(q,workflow='next' if q=='show more' else 'auto')).grid(
                row=index//4,column=index%4,padx=(0,4),pady=2,sticky='w')

    def _submit_action(self, question, *, workflow="auto"):
        if self._busy:return
        # Preserve any unsent draft, and use exactly the same callback, quoting,
        # request IDs and validation as a typed message.
        draft=self.question.get('1.0','end-1c')
        self.question.delete('1.0','end')
        self.question.insert('1.0',question)
        self._workflow_override=workflow
        try:self._submit()
        finally:self._workflow_override=None
        self.question.insert('1.0',draft)

    def get_selected_item(self) -> str | None:
        return self._selected_item

    def clear_selected_item(self) -> None:
        self.set_selected_item(None)

    def clear_quote(self) -> None:
        self._quote = ""
        self._pending_quote = ""
        self._hover_button.hide()
        self.quote_bar.grid_remove()

    def add_cleanup_actions(self, suggestions: list, on_delete: Callable) -> None:
        """List verified cleanup items, each with its own delete button."""
        if not suggestions:
            return
        self.transcript.configure(state="normal")
        for index, suggestion in enumerate(suggestions, 1):
            self.transcript.insert("end", f"\n\n{index}. ")
            self.transcript.insert("end", format_bytes(suggestion.allocated), ("bold",))
            self.transcript.insert("end", "  ")
            self.transcript.insert("end", suggestion.path, ("code",))
            self.transcript.insert("end", f"\n{suggestion.title}. {suggestion.reason}\n")
            if suggestion.action.startswith("uninstall:"):
                label = "Uninstall app"
                btn_style = "Accent.TButton"
            elif suggestion.action == "empty_recycle_bin":
                label = "Empty Recycle Bin"
                btn_style = "Danger.TButton"
            else:
                label = "Delete contents permanently" if suggestion.contents_only else "Delete permanently"
                btn_style = "Danger.TButton"
            button = ttk.Button(self.transcript, text=label, style=btn_style, command=lambda item=suggestion: on_delete(item))
            self._cleanup_buttons.append((button, suggestion.path))
            self.transcript.window_create("end", window=button, pady=2)
        self.transcript.see("end")
        self.transcript.configure(state="disabled")

    def disable_changed_actions(self, changes):
        self._cleanup_buttons = [(button, path) for button, path in self._cleanup_buttons if button.winfo_exists()]
        for button, path in self._cleanup_buttons:
            if changes.affected(path):
                button.configure(state="disabled", text="Changed — refresh analysis")

    def add_open_buttons(self, links: list[dict], on_open: Callable[[str], None]) -> None:
        """Open the Windows Settings page the reply named."""
        if not links:
            return
        self.transcript.configure(state="normal")
        self.transcript.insert("end", "\n")
        for link in links:
            button = ttk.Button(
                self.transcript, text=link["label"], style="Accent.TButton",
                command=lambda target=link["target"]: on_open(target),
            )
            self.transcript.window_create("end", window=button, padx=6, pady=4)
        self.transcript.see("end")
        self.transcript.configure(state="disabled")

    # ── AI response lifecycle ─────────────────────────────────────────

    def begin_reply(self, facts_provider=None) -> None:
        self._hover_button.hide()
        self.set_reply_context(None,[])
        self.write("SAGE", "")
        self._reply_mark = "assistant_reply"
        self.transcript.mark_set(self._reply_mark, "end-1c")
        self.transcript.mark_gravity(self._reply_mark, "left")
        self.transcript.mark_set("assistant_reply_end", "end-1c")
        self.transcript.mark_gravity("assistant_reply_end", "left")
        self._reply_buffer = ""
        self._facts_provider = facts_provider
        self._facts_active = False
        self._busy = True
        self._got_backend_status = False
        self._phase_index = 0
        self._dot_index = 0
        self.ask_button.configure(state="disabled")
        self.stop_button.configure(state="normal" if self.on_cancel else "disabled")
        self.assess_button.configure(state="disabled")
        self.stage_text.set("Preparing your request…")
        self._started = time.monotonic()
        facts=self._facts_provider() if self._facts_provider else ()
        if facts:
            self._facts_active=True;self._phase_index=1
        self._set_thinking_phase(facts[0] if facts else _THINKING_PHASES[0])
        self._animate()
        self._schedule_next_phase()

    def bind_ai_download(self, callback) -> None:
        self._ai_download = callback
        for widget in (self._model_status_label, self._activity_label, self.semantic_label, self.stage_label):
            widget.bind("<Button-1>", self._click_ai_download)

    def _click_ai_download(self, _event=None) -> None:
        callback = getattr(self, "_ai_download", None)
        texts = (self.model_status.get(), self.activity_text.get(), self.semantic_text.get(), self.stage_text.get())
        if callback is not None and any("Click here to download" in text for text in texts):
            callback()

    def set_status(self, phase: str) -> None:
        """Called by the backend with a real stage update."""
        self._got_backend_status = True
        self.stage_text.set(phase)
        if phase.startswith(('Explaining ','Finding ')):
            self.target_text.set(phase)
        if not self._busy:
            self._phase = phase
            self.activity_text.set(phase)
        elif not self._facts_active:
            self._phase = phase
        # The existing status channel remains separate from scan-fact presentation.

    def _set_thinking_phase(self, text: str) -> None:
        """Set the current thinking phase text (from cycling or backend)."""
        self._phase = text
        self.activity_text.set(text)

    def _schedule_next_phase(self) -> None:
        """Auto-cycle through thinking phases while busy."""
        if self._phase_job:
            self.after_cancel(self._phase_job)
        if not self._busy:
            return
        self._phase_job = self.after(_PHASE_INTERVAL_MS, self._advance_phase)

    def _advance_phase(self) -> None:
        """Move to the next thinking phase message."""
        self._phase_job = None
        if not self._busy:
            return
        facts=self._facts_provider() if self._facts_provider else ()
        if facts:
            self._facts_active=True
            self._set_thinking_phase(facts[self._phase_index % len(facts)])
            self._phase_index+=1
        else:
            self._facts_active=False
            self._set_thinking_phase("Working on your request…")
        self._schedule_next_phase()

    def _animate(self) -> None:
        if not self._busy:
            return
        if self._facts_active and self._facts_provider:
            facts=self._facts_provider()
            if facts:self._phase=facts[(self._phase_index-1) % len(facts)]
        # Pulsing dots animation
        self._dots_var.set(_DOTS_FRAMES[self._dot_index % len(_DOTS_FRAMES)])
        self._dot_index += 1
        elapsed = int(time.monotonic() - self._started)
        # Show elapsed time alongside the current phase
        if elapsed > 0:
            self.activity_text.set(f"{self._phase}  {elapsed}s")
        else:
            self.activity_text.set(self._phase)
        self._spinner_job = self.after(300, self._animate)

    def reset_reply(self) -> None:
        """Replace a rejected generation within the current assistant message."""
        if self._render_job:
            self.after_cancel(self._render_job)
            self._render_job = None
        self._reply_buffer = ""
        self._render_reply()

    def append_reply(self, text: str) -> None:
        if self._reply_mark is None:
            return
        self._reply_buffer += text
        if self._render_job is None:
            self._render_job = self.after(80, self._render_reply)

    def _render_reply(self, final: bool = False) -> None:
        if self._render_job:
            self.after_cancel(self._render_job)
        self._render_job = None
        if self._reply_mark is None:
            return
        self.transcript.configure(state="normal")
        end = self.transcript.index("assistant_reply_end")
        self.transcript.delete(self._reply_mark, end)
        self.transcript.mark_set("assistant_reply_insert", self._reply_mark)
        self.transcript.mark_gravity("assistant_reply_insert", "right")
        for text, tags in markdown_spans(self._reply_buffer.replace("\\\\", "\\"), partial=not final):
            self.transcript.insert("assistant_reply_insert", text, tags)
        self.transcript.mark_set("assistant_reply_end", "assistant_reply_insert")
        self.transcript.mark_unset("assistant_reply_insert")
        self.transcript.see("end")
        self.transcript.configure(state="disabled")

    def finish_reply(self, message: str) -> None:
        if self._render_job:
            self.after_cancel(self._render_job)
            self._render_job = None
        if self._phase_job:
            self.after_cancel(self._phase_job)
            self._phase_job = None
        if self._reply_mark:
            self._reply_buffer = message
            self._render_reply(final=True)
            self.transcript.mark_unset(self._reply_mark, "assistant_reply_end")
            self._reply_mark = None
        if self._spinner_job:
            self.after_cancel(self._spinner_job)
            self._spinner_job = None
        self._busy = False
        self.clear_wait_facts()
        self._dots_var.set("")
        elapsed = time.monotonic() - self._started
        self.activity_text.set(f"Answered in {elapsed:.1f}s")
        self.ask_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.assess_button.configure(state="normal")
        self.stage_text.set("Ready for your next question.")

    def clear_wait_facts(self):
        self._facts_provider=None
        self._facts_active=False

    # ── Submit ────────────────────────────────────────────────────────

    def _newline(self, _event: object = None) -> str:
        self.question.insert("insert", "\n")
        return "break"

    def _left_ctrl_up(self, _event=None):
        self._left_ctrl = False

    def _suggestion_key(self, event):
        if event.keysym == "Control_L":
            self._left_ctrl = True
            return None
        if not self._left_ctrl:
            if event.char and event.char.isprintable() or event.keysym in {"BackSpace", "Delete"}:
                self._ctrl_completion = False
                self._close_suggestions()
            return None
        if event.keysym in {"BackSpace", "Delete"}:
            self._ctrl_completion = True
            return None
        plain = self._completion_char(event)
        if plain is None:
            return None
        self._ctrl_completion = True
        self.question.insert("insert", plain)
        self._schedule_suggestions()
        return "break"

    @staticmethod
    def _completion_char(event):
        symbol = event.keysym
        if len(symbol) == 1 and (symbol.isalnum() or symbol in "._-"):
            return symbol
        if event.char and event.char.isprintable() and ord(event.char) >= 32:
            return event.char
        return {
            "space": " ", "backslash": "\\", "slash": "/", "period": ".",
            "minus": "-", "underscore": "_", "colon": ":", "semicolon": ";",
        }.get(symbol)

    def _schedule_suggestions(self, _event=None):
        if not self._ctrl_completion:
            return
        text = self.question.get("1.0", "end-1c")
        if text == self._suggestion_text:
            return
        self._suggestion_text = text
        self._suggestion_armed = False
        if self._suggestion_job is not None:
            self.after_cancel(self._suggestion_job)
        self._suggestion_job = self.after(40, self._refresh_suggestions)

    def _refresh_suggestions(self):
        self._suggestion_job = None
        if not self.winfo_exists():
            return
        if not self._ctrl_completion or self._suggest is None or self._busy:
            self._close_suggestions()
            return
        cursor = len(self.question.get("1.0", "insert"))
        fragment, rows = self._suggest(self.question.get("1.0", "end-1c"), cursor)
        self._suggestion_fragment = fragment
        self._suggestion_paths = [row.path for row in rows]
        if not self._suggestion_paths:
            self._close_suggestions()
            return
        popup = self._suggestion_popup
        if popup is None or not popup.winfo_exists():
            popup = tk.Toplevel(self)
            popup.wm_overrideredirect(True)
            popup.transient(self.winfo_toplevel())
            listing = tk.Listbox(popup, activestyle="dotbox", exportselection=False, height=min(8, len(rows)), font=FONT_CODE)
            listing.pack(fill="both", expand=True)
            listing.bind("<ButtonRelease-1>", self._accept_clicked_suggestion)
            popup._listing = listing
            self._suggestion_popup = popup
        listing = popup._listing
        listing.delete(0, "end")
        for path in self._suggestion_paths:
            listing.insert("end", path)
        listing.configure(height=min(8, len(self._suggestion_paths)))
        listing.selection_clear(0, "end")
        bbox = self.question.bbox("insert")
        x = self.question.winfo_rootx()
        y = self.question.winfo_rooty() + (bbox[1] + bbox[3] if bbox else self.question.winfo_height())
        popup.geometry(f"{max(self.question.winfo_width(), 420)}x{min(8, len(self._suggestion_paths)) * 22 + 4}+{x}+{y}")
        popup.deiconify()
        popup.lift()

    def _close_suggestions(self):
        self._suggestion_armed = False
        popup = self._suggestion_popup
        if popup is not None and popup.winfo_exists():
            popup.withdraw()

    def _hide_suggestions_later(self, _event=None):
        popup = self._suggestion_popup
        if popup is not None and popup.winfo_exists() and popup.winfo_viewable():
            self.after(160, self._close_suggestions)

    def _escape_suggestions(self, _event=None):
        popup = self._suggestion_popup
        if popup is not None and popup.winfo_exists() and popup.winfo_viewable():
            self._close_suggestions()
            return "break"
        return None

    def _destroy_suggestions(self, event):
        if event.widget is not self:
            return
        popup = self._suggestion_popup
        if popup is not None and popup.winfo_exists():
            popup.destroy()

    def _move_suggestion(self, event):
        popup = self._suggestion_popup
        if popup is None or not popup.winfo_viewable() or not self._suggestion_paths:
            return None
        listing = popup._listing
        current = listing.curselection()
        row = current[0] if current and self._suggestion_armed else -1
        if event.keysym == "Down":
            row = 0 if row < 0 else min(len(self._suggestion_paths) - 1, row + 1)
        else:
            row = len(self._suggestion_paths) - 1 if row < 0 else max(0, row - 1)
        self._suggestion_armed = True
        listing.selection_clear(0, "end")
        listing.selection_set(row)
        listing.activate(row)
        listing.see(row)
        return "break"

    def _accept_armed_suggestion(self, _event=None):
        if not self._suggestion_armed:
            return None
        popup = self._suggestion_popup
        if popup is None or not popup.winfo_viewable():
            return None
        selected = popup._listing.curselection()
        if not selected:
            return None
        self._insert_suggestion(selected[0])
        return "break"

    def _accept_clicked_suggestion(self, _event=None):
        popup = self._suggestion_popup
        if popup is None:
            return
        selected = popup._listing.curselection()
        if selected:
            self._insert_suggestion(selected[0])

    def _insert_suggestion(self, index):
        fragment = self._suggestion_fragment
        if fragment is None or not 0 <= index < len(self._suggestion_paths):
            return
        text = self.question.get("1.0", "end-1c")
        updated, position = apply_suggestion(text, fragment, self._suggestion_paths[index])
        self._suggestion_text = updated
        self.question.delete("1.0", "end")
        self.question.insert("1.0", updated)
        self.question.mark_set("insert", f"1.0+{position}c")
        self._close_suggestions()
        self.question.focus_set()

    def _submit(self, _event: object = None) -> str | None:
        if self._suggestion_armed and self._suggestion_paths:
            popup = self._suggestion_popup
            selected = popup._listing.curselection() if popup is not None and popup.winfo_exists() else ()
            if selected:
                self._insert_suggestion(selected[0])
                return "break"
        self._close_suggestions()
        question = self.question.get("1.0", "end-1c").strip()
        if not question or self._busy:
            return "break"
        prepare = getattr(self, "prepare_question", None)
        if prepare is not None and prepare(question):
            return "break"
        self.question.delete("1.0", "end")
        quote = self._quote
        self.clear_quote()
        if quote:
            preview = " ".join(quote.split())
            suffix = "\u2026" if len(preview) > 200 else ""
            self.write("You", f"\u201c{preview[:200]}{suffix}\u201d\n{question}")
        else:
            self.write("You", question)
        self.request_workflow=self._workflow_override or "auto"
        try:
            answer = self.on_question(question, quote)
        except RuntimeError as exc:
            answer = str(exc)
        if answer is not None:
            self.write("SAGE", answer)
        return "break"

    # ── Context menu handlers ─────────────────────────────────────────

    def _show_transcript_menu(self, event: tk.Event) -> None:
        self._hover_button.hide()
        has_sel = bool(self.transcript.tag_ranges("sel"))
        self._transcript_menu.entryconfigure("Copy", state="normal" if has_sel else "disabled")
        try:
            self._transcript_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._transcript_menu.grab_release()

    def _copy_transcript(self) -> None:
        try:
            text = self.transcript.get("sel.first", "sel.last")
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError:
            pass

    def _select_all_transcript(self) -> None:
        self.transcript.tag_add("sel", "1.0", "end-1c")

    def _show_prompt_menu(self, event: tk.Event) -> None:
        has_sel = bool(self.question.tag_ranges("sel"))
        self._prompt_menu.entryconfigure("Cut", state="normal" if has_sel else "disabled")
        self._prompt_menu.entryconfigure("Copy", state="normal" if has_sel else "disabled")
        try:
            self._prompt_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._prompt_menu.grab_release()

    def _cut_prompt(self) -> None:
        try:
            text = self.question.get("sel.first", "sel.last")
            self.clipboard_clear()
            self.clipboard_append(text)
            self.question.delete("sel.first", "sel.last")
        except tk.TclError:
            pass

    def _copy_prompt(self) -> None:
        try:
            text = self.question.get("sel.first", "sel.last")
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError:
            pass

    def _paste_prompt(self) -> None:
        try:
            text = self.clipboard_get()
            try:
                self.question.delete("sel.first", "sel.last")
            except tk.TclError:
                pass
            self.question.insert("insert", text)
        except tk.TclError:
            pass

    def _select_all_prompt(self) -> None:
        self.question.tag_add("sel", "1.0", "end-1c")
        return "break"

    def destroy(self) -> None:
        self._busy=False
        self.clear_wait_facts()
        self._hover_button.hide()
        for name in ('_spinner_job','_render_job','_phase_job','_check_sel_job'):
            job=getattr(self,name,None)
            if job:
                try:self.after_cancel(job)
                except tk.TclError:pass
                setattr(self,name,None)
        super().destroy()
