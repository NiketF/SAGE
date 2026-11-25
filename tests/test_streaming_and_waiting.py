"""Incremental delivery preserves final answers; wait facts never enter AI context."""
import json
import ntpath
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_drive_conversation import scan
from sage.services.conversation import DriveAssistant, stream_prefix, INSTRUCTIONS, PROTOCOL
from sage.services.local_ai import OllamaClient
from sage.services.local_database import DriveIndex
from sage.services.scan_changes import ScanChanges
from sage.ui.application import SageApplication
from sage.ui.assistant_panel import AssistantPanel


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.result=scan({'Work/notes.txt':20,'Work/deck.pptx':30000,'Other/b.pdf':100})
        self.index=DriveIndex(str(Path(self.temp.name)/'index.sqlite3'))
        self.index.update_scan(self.result,index_content=False)
        self.a=DriveAssistant(self.result,OllamaClient(),self.index)
        self.a.tools.index=self.index;self.a.scope=r'E:\Work';self.a.focus=[r'E:\Work']

    def response(self,**changes):
        return {'intent':'assessment','subject':r'E:\Work','scope':None,
                'purpose':'Observed notes and a presentation',
                'answer':'Their purpose and dependencies are unconfirmed.',**changes}

    def deliver(self,data,reset=True,before_return=None):
        visible=[];chunks=[];raw=json.dumps(data,ensure_ascii=True)
        def token(text):visible.append(text);chunks.append(text)
        def clear():visible.clear()
        def chat(messages,on_token=None,**kwargs):
            for character in raw:on_token(character)
            if before_return:before_return(visible,chunks,raw)
            return {'content':raw}
        with patch.object(self.a.client,'chat',side_effect=chat):
            reply=self.a.answer(r'Explain E:\Work',on_token=token,on_reset=clear if reset else None)
        self.assertEqual(''.join(visible),reply)
        self.assertEqual(self.a.history[-1]['content'],reply)
        return reply,chunks

    def test_tokens_are_released_before_a_sentence_or_reply_completes(self):
        visible=[];indices=[];raw=json.dumps(self.response())
        current=[0]
        def token(text):visible.append(text);indices.append(current[0])
        def chat(messages,on_token=None,**kwargs):
            for i,char in enumerate(raw):current[0]=i;on_token(char)
            return {'content':raw}
        with patch.object(self.a.client,'chat',side_effect=chat):
            reply=self.a.answer(r'Explain E:\Work',on_token=token,on_reset=visible.clear)
        self.assertEqual(''.join(visible),reply)
        self.assertLess(indices[0],raw.index('presentation'))
        self.assertGreater(len(indices),10)
        self.assertNotIn('"purpose"',''.join(visible))

    def test_known_focus_with_null_subject_can_stream(self):
        self.deliver(self.response(subject=None),before_return=lambda visible,*_:self.assertTrue(visible))

    def test_answer_layout_changes_preserve_exact_final_text(self):
        reply,_=self.deliver(self.response(purpose='  Observed notes.  ',answer='  First condition.\nSecond condition.  '))
        self.assertEqual(reply,'Observed notes.\n\nFirst condition.\nSecond condition.')

    def test_callback_without_reset_preserves_exact_paragraph_separator(self):
        self.deliver(self.response(answer='A first condition.\nA second condition.'),reset=False)

    def test_unicode_escapes_are_not_shown_as_surrogates(self):
        reply,chunks=self.deliver(self.response(purpose='Notes with café and 🗂 files'))
        self.assertIn('🗂',reply)
        self.assertFalse(any(0xD800<=ord(c)<=0xDFFF for chunk in chunks for c in chunk))

    def test_cleaned_footer_never_appears_in_stream(self):
        reply,chunks=self.deliver(self.response(answer='Review the notes. No files were changed.'),reset=False)
        self.assertNotIn('No files were changed',reply)
        self.assertNotIn('No files were changed',''.join(chunks))

    def test_quoted_paths_are_held_until_they_are_complete_and_verified(self):
        known={ntpath.normcase(r'E:\Work')}
        inspect=lambda path: {'path':path} if path==r'E:\Work\notes.txt' else {'error':'missing'}
        incomplete='Read `E:\\Work\\notes'
        self.assertEqual(stream_prefix(incomplete,known,inspect),'Read `')
        complete='Read `E:\\Work\\notes.txt` carefully'
        self.assertEqual(stream_prefix(complete,known,inspect),complete)
        self.assertEqual(stream_prefix('Read `E:\\Missing` carefully',known,inspect),'Read `')

    def test_unquoted_path_waits_for_a_clear_boundary(self):
        known={ntpath.normcase(r'E:\Work')}
        self.assertEqual(stream_prefix(r'Folder E:\Work',known,lambda _:{}),'Folder ')
        text='Folder E:\\Work contains notes. Next'
        self.assertEqual(stream_prefix(text,known,lambda _:{}),text)

    def test_raw_thought_markers_and_action_claims_are_not_released(self):
        known=set()
        for tail in ('<','<th','<think>internal'):
            self.assertEqual(stream_prefix('Notes '+tail,known),'Notes ')
        self.assertEqual(stream_prefix('Notes. I have deleted the files.',known),'Notes. ')

    def test_unverified_subject_body_is_not_streamed(self):
        visible=[];data=self.response(subject=r'E:\Missing',purpose='Unverified body')
        raw=json.dumps(data)
        def chat(messages,on_token=None,**kwargs):
            for c in raw:on_token(c)
            self.assertNotIn('Unverified body',''.join(visible))
            return {'content':raw}
        with patch.object(self.a.client,'chat',side_effect=chat):
            self.a.answer(r'Explain E:\Work',on_token=visible.append,on_reset=visible.clear)
        self.assertNotIn('Unverified body',''.join(visible))

    def test_proposed_scope_change_waits_for_validation(self):
        raw=json.dumps(self.response(scope=r'E:\Other'))
        visible=[]
        def chat(messages,on_token=None,**kwargs):
            for c in raw:on_token(c)
            self.assertFalse(visible)
            return {'content':raw}
        with patch.object(self.a.client,'chat',side_effect=chat):
            self.a.answer(r'Explain E:\Work',on_token=visible.append,on_reset=visible.clear)

    def test_mixed_results_are_visible_before_explanation_generation(self):
        visible=[];calls=[]
        plan={'intent':'assessment','subject':None,'scope':'Work','lookup':'search_files',
              'operation':'new','result_number':None,'args':{'category':'presentations'}}
        raw=json.dumps(self.response(purpose='Slides and notes',answer='Review their use before removal.'))
        def chat(messages,on_token=None,**kwargs):
            calls.append(1)
            if len(calls)==1:return {'content':json.dumps(plan)}
            self.assertIn('deck.pptx',''.join(visible))
            for c in raw:on_token(c)
            self.assertIn('Slides and notes',''.join(visible))
            return {'content':raw}
        with patch.object(self.a.client,'chat',side_effect=chat):
            reply=self.a.ask('Find presentations in Work and explain removal',on_token=visible.append,on_reset=visible.clear)
        self.assertEqual(''.join(visible),reply)
        self.assertEqual(reply.count('Found 1'),1)
        self.assertEqual(self.a.history[-1]['content'],reply)

    def test_streaming_preserves_question_and_full_evidence_payload(self):
        payloads=[]
        def chat(messages,on_token=None,**kwargs):
            payloads.append(messages[-1]['content'])
            return {'content':json.dumps(self.response())}
        question=r'Explain E:\Work'
        with patch.object(self.a.client,'chat',side_effect=chat):self.a.answer(question)
        self.assertEqual(self.a.last_context['current_question'],question)
        context=json.loads(payloads[0].split('Drive evidence: ',1)[1])
        self.assertEqual(context,self.a.last_context)
        self.assertTrue(payloads[0].startswith(question))
        self.assertEqual(context['selected_items'],self.a.last_context['selected_items'])

    def test_tool_rounds_preserve_original_instructions_and_contracts(self):
        prompts=[]
        def chat(messages,on_token=None,**kwargs):
            prompts.append(messages[0]['content'])
            data=self.response()
            if len(prompts)<3:
                data.pop('purpose');data.pop('answer');data['calls']=[{'name':'list_children','args':{'path':r'E:\Work'}}]
            return {'content':json.dumps(data)}
        with patch.object(self.a.client,'chat',side_effect=chat):self.a.answer(r'Explain E:\Work')
        self.assertEqual(len(prompts),3)
        self.assertIn('Read-only tools:',prompts[0])
        self.assertTrue(all(prompt==self.a.system_prompt() for prompt in prompts))


class WaitingFactsTests(unittest.TestCase):
    def setUp(self):
        self.result=scan({'Work/a.txt':20,'Work/b.pdf':40})
        self.changes=ScanChanges()
        self.app=SimpleNamespace(_result=self.result,tree_panel=SimpleNamespace(changes=self.changes))

    def facts(self):return SageApplication._waiting_scan_facts(self.app)

    def test_facts_use_retained_counts_and_measured_space(self):
        facts=' '.join(self.facts())
        self.assertIn('2 files',facts);self.assertIn('60 B',facts)
        self.assertIn('not live drive usage',facts)
        self.assertFalse(hasattr(self.app,'_conversation'))

    def test_no_scan_has_no_invented_facts(self):
        self.app._result=None;self.assertEqual(self.facts(),())

    def test_pending_sizes_are_not_reported_as_zero(self):
        self.result.sizes_complete=False
        facts=' '.join(self.facts())
        self.assertIn('not yet complete',facts);self.assertNotIn('60 B',facts)

    def test_missing_totals_are_unavailable_not_zero_or_active_work(self):
        self.result.directory_sizes.pop(self.result.root_frn)
        facts=' '.join(self.facts())
        self.assertIn('totals are unavailable',facts);self.assertNotIn('0 B',facts)

    def test_changed_scan_withholds_old_measurements(self):
        self.changes.stale=True
        facts=' '.join(self.facts())
        self.assertIn('Refresh',facts);self.assertNotIn('2 files',facts);self.assertNotIn('60 B',facts)

    def test_partial_measurements_are_labelled_without_skip_messages(self):
        self.result.size_errors=1;self.result.skipped_records=3
        facts=' '.join(self.facts())
        self.assertIn('known sizes only',facts);self.assertNotIn('skipped',facts)
        self.assertEqual(self.result.skipped_records,3)

    def test_rotating_facts_stay_out_of_transcript_and_stop_at_completion(self):
        try:root=tk.Tk()
        except tk.TclError as exc:self.skipTest(str(exc))
        root.withdraw()
        try:
            panel=AssistantPanel(root,lambda *_:None)
            panel.begin_reply(facts_provider=self.facts)
            self.assertTrue(panel.activity_text.get().startswith('Scan fact'))
            before=panel.transcript.get('1.0','end')
            for _ in range(3):
                panel.after_cancel(panel._phase_job);panel._advance_phase()
                self.assertTrue(panel.activity_text.get().startswith('Scan fact'))
            self.assertEqual(panel.transcript.get('1.0','end'),before)
            self.changes.stale=True
            panel.after_cancel(panel._spinner_job);panel._animate()
            self.assertIn('Refresh',panel.activity_text.get())
            panel.finish_reply('The actual answer.')
            self.assertIsNone(panel._facts_provider);self.assertIsNone(panel._phase_job)
            self.assertNotIn('Scan fact',panel.transcript.get('1.0','end'))
        finally:root.destroy()

    def test_status_wrap_and_destroy_cancel_widget_jobs(self):
        try:root=tk.Tk()
        except tk.TclError as exc:self.skipTest(str(exc))
        try:
            root.geometry('420x400')
            panel=AssistantPanel(root,lambda *_:None);panel.pack(fill='both',expand=True)
            panel.begin_reply(facts_provider=lambda:('Scan fact · '+'Long verified fact '*15,))
            panel.after_cancel(panel._phase_job);panel._advance_phase();root.update()
            self.assertLessEqual(panel._activity_label.winfo_width(),panel.activity.winfo_width())
            panel.append_reply('Partial answer')
            jobs=[panel._phase_job,panel._spinner_job,panel._render_job,panel._check_sel_job]
            panel.destroy()
            remaining=root.tk.splitlist(root.tk.call('after','info'))
            self.assertFalse(any(job in remaining for job in jobs if job))
        finally:root.destroy()


if __name__=='__main__':unittest.main()
