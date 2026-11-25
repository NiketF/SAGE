"""Finder behavior through the app's ask path, with deterministic scan evidence."""
import json
import ntpath
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_drive_conversation import scan
from sage.services.conversation import DriveAssistant, INSTRUCTIONS, PROTOCOL
from sage.services.local_ai import OllamaClient
from sage.services.local_database import DriveIndex, FILE_CATEGORIES, category_extensions
from sage.services.retrieval import ScanEvidence
from sage.services.scan_changes import ScanChanges
from sage.services.tool_registry import ToolRegistry, size_bound


class FinderTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.result=scan({
            'Work/a.docx':100,'Work/b.pdf':200,'Work/c.pptx':300,'Work/d.xlsx':400,
            'Work/e.txt':500,'Work/f.epub':600,'Work/g.odt':700,'Work/h.odp':800,
            'Work/i.JPG':900,'Work/j.mp4':1000,'Work/k.wav':1100,'Work/l.7z':1200,
            'Work/m.blend':1300,'Work/README':1400,'Work/folder.pdf/child.bin':1,
            'Work/unknown.pdf':1500,'Other/outside.pdf':9999,
            'Runner/one.bin':22,'Other/Runner/two.bin':33,'ProgramData/App/settings.json':1})
        next(r for r in self.result.records.values() if r.name=='unknown.pdf').size_ready=False
        self.index=DriveIndex(str(Path(self.temp.name)/'index.sqlite3'))
        self.index.update_scan(self.result,index_content=False)

    def assistant(self, *plans):
        replies=iter(plans)
        a=DriveAssistant(self.result,OllamaClient(transport=lambda _: {'message':{'content':json.dumps(next(replies))}}),self.index)
        a.tools.index=self.index
        # These execution fixtures start in Work; scope grounding now requires
        # either an established area or an area named by the question.
        if plans and plans[0].get('scope')=='Work':a.scope=r'E:\Work'
        return a

    def plan(self, **changes):
        return {'intent':'fact','scope':'Work','subject':None,'lookup':'search_files',
                'operation':'new','result_number':None,'args':{},**changes}

    def answer(self, path=r'E:\Work\c.pptx', **changes):
        return {'intent':'assessment','scope':None,'subject':path,'purpose':'This is a retained presentation file.',
                'answer':'Its contents and dependencies have not been verified.',**changes}

    def both(self, **args):
        results=[ToolRegistry(ScanEvidence(self.result),index).call('search_files',{'scope':r'E:\Work',**args}) for index in (None,self.index)]
        self.assertEqual([r['path'] for r in results[0]['items']],[r['path'] for r in results[1]['items']])
        self.assertEqual(results[0].get('total_matches'),results[1].get('total_matches'))
        return results[0]

    def test_documents_include_every_document_family(self):
        r=self.both(category='documents',limit=20)
        self.assertEqual({ntpath.basename(x['path']) for x in r['items']},
                         {'a.docx','b.pdf','c.pptx','d.xlsx','e.txt','f.epub','g.odt','h.odp','unknown.pdf'})

    def test_media_families_cover_common_unregistered_camera_and_audio_formats(self):
        result=scan({'Photos/pic.heic':10,'Photos/raw.nef':20,'Photos/raw.arw':30,'Audio/voice.amr':40})
        index=DriveIndex(str(Path(self.temp.name)/'media.sqlite3'));index.update_scan(result,index_content=False)
        for backend in (None,index):
            tools=ToolRegistry(ScanEvidence(result),backend)
            self.assertEqual(tools.call('search_files',{'scope':'E:\\','category':'images'})['total_matches'],3)
            self.assertEqual(tools.call('search_files',{'scope':'E:\\','media_type':'audio/*'})['total_matches'],1)

    def test_specific_office_families_do_not_include_unrelated_documents(self):
        self.assertEqual(self.both(category='word_documents')['total_matches'],1)
        self.assertEqual(self.both(category='powerpoint')['total_matches'],1)

    def test_every_category_has_index_tree_parity(self):
        for category in FILE_CATEGORIES:
            with self.subTest(category=category): self.both(category=category)

    def test_explicit_unregistered_extension_is_supported(self):
        self.assertEqual(self.both(extension='.BLEND')['total_matches'],1)

    def test_union_selector_and_explicit_extension_intersect(self):
        self.assertEqual(self.both(file_types=['documents','videos'],extensions=['.pdf'])['total_matches'],2)

    def test_category_and_extensions_intersect(self):
        r=self.both(category='documents',extensions=['.PDF','.docx'])
        self.assertEqual(r['total_matches'],3)

    def test_conflicting_type_filters_produce_no_matches(self):
        self.assertEqual(self.both(category='images',extensions=['.pdf'])['total_matches'],0)

    def test_extensionless_files_exclude_directories(self):
        self.assertEqual(self.both(category='extensionless')['total_matches'],1)

    def test_total_counts_all_pages_and_numbers_are_stable(self):
        a=self.assistant(self.plan(args={'category':'documents','limit':2}),
                         self.plan(scope=None,operation='next'))
        first=a.ask('Find two documents')
        self.assertIn('Found 9',first);self.assertIn('Showing 1–2',first)
        second=a.ask('Show more')
        self.assertIn('Showing 3–4',second)
        self.assertTrue(any(line.startswith('3. ') for line in second.splitlines()))
        self.assertNotIn('may be incomplete',first+second)
        self.assertNotIn('More matches are available',first+second)

    def test_offset_past_end_still_has_correct_total(self):
        self.assertEqual(self.both(category='documents',offset=100)['total_matches'],9)

    def test_size_errors_and_pending_folder_sizes_match_both_backends(self):
        record=next(r for r in self.result.records.values() if r.name=='b.pdf')
        record.size_error='Permission denied'
        self.result.sizes_complete=False
        self.index.update_scan(self.result,index_content=False)
        self.assertEqual(self.both(extension='.pdf',maximum_size='1000 B')['total_matches'],0)
        self.assertEqual(self.both(kind='folder',sort='smallest')['total_matches'],0)

    def test_unused_null_filters_are_normalized_before_tool_validation(self):
        a=self.assistant(self.plan(args={'category':'images','minimum_size':None,'query':None}))
        reply=a.ask('Find pictures')
        self.assertIn('i.JPG',reply);self.assertNotIn('minimum_size',a.last_search['args'])

    def test_largest_order_puts_unknown_sizes_last(self):
        result=self.both(category='documents',limit=20)
        self.assertTrue(result['items'][-1]['path'].endswith('unknown.pdf'))
        measured=[x['allocated_bytes'] for x in result['items'] if x['allocated_bytes'] is not None]
        self.assertEqual(measured,sorted(measured,reverse=True))

    def test_zero_lower_bound_excludes_unknown_size(self):
        self.assertEqual(self.both(extension='.pdf',kind='file',minimum_size='0 B')['total_matches'],1)

    def test_removed_subtree_excluded_from_counts_and_pages(self):
        changes=ScanChanges();changes.stale=True;changes.removed[r'e:\work\b.pdf']=r'E:\Work\b.pdf'
        for index in (None,self.index):
            tools=ToolRegistry(ScanEvidence(self.result),index);tools.scan_changes=changes
            self.assertEqual(tools.call('search_files',{'scope':r'E:\Work','category':'documents'})['total_matches'],8)

    def test_size_representation_changes_replace_old_bound(self):
        a=self.assistant(self.plan(args={'category':'documents','maximum_size':'500 B'}),
                         self.plan(scope=None,operation='refine',args={'maximum_size':'200 B'}))
        a.ask('Find documents below 500 B');a.ask('Only below 200 B')
        self.assertEqual(a.last_search['args']['category'],'documents')
        self.assertEqual(a.last_search['args']['maximum_size'],'200 B')

    def test_new_category_discards_old_size_and_type(self):
        a=self.assistant(self.plan(args={'category':'documents','maximum_size':'500 B'}),
                         self.plan(scope=None,args={'category':'videos'}))
        a.ask('Find documents below 500 B');reply=a.ask('Find videos instead')
        self.assertIn('j.mp4',reply);self.assertNotIn('maximum_size',a.last_search['args'])

    def test_new_search_preserves_explanation_focus(self):
        a=self.assistant(self.plan(args={'category':'documents'}))
        a.focus=[r'E:\Runner'];a.ask('Find documents in Work')
        self.assertEqual(a.focus,[r'E:\Runner'])

    def test_numbered_result_enters_existing_explanation_path(self):
        a=self.assistant(self.plan(args={'extension':'.pptx'}),
                         self.plan(intent='assessment',scope=None,lookup=None,result_number=1),self.answer())
        a.ask('Find PPTX files');reply=a.ask('Explain the first one')
        self.assertIn('dependencies have not been verified',reply)
        self.assertEqual(a.last_context['question_paths'],[r'E:\Work\c.pptx'])

    def test_previous_page_number_remains_resolvable(self):
        a=self.assistant(self.plan(args={'category':'documents','limit':2}),
                         self.plan(scope=None,operation='next'),
                         self.plan(scope=None,lookup=None,intent='assessment',result_number=1),
                         self.answer(path=r'E:\Work\h.odp'))
        a.ask('Find documents');first=a._numbered_results[1];a.ask('Show more')
        a.ask('Explain number 1 from the previous page')
        self.assertEqual(a.last_context['question_paths'],[first])

    def test_content_search_does_not_corrupt_saved_file_page_numbers(self):
        a=self.assistant(self.plan(args={'category':'documents','limit':2}),
                         self.plan(scope=None,lookup='search_content',args={'query':'missing phrase'}),
                         self.plan(scope=None,operation='next'))
        a.ask('Find documents');first=a._numbered_results[1]
        a.ask('Find text containing a missing phrase');self.assertEqual(a._numbered_results,{})
        a.ask('Show more of the document search')
        self.assertEqual(a._numbered_results[1],first)

    def test_verified_results_survive_a_mixed_explanation_failure(self):
        a=self.assistant(self.plan(intent='assessment',args={'category':'presentations'}))
        original=a.client.chat;calls=[]
        def chat(*args,**kwargs):
            calls.append(1)
            if len(calls)>1: raise RuntimeError('Local Ollama stopped responding')
            return original(*args,**kwargs)
        with patch.object(a.client,'chat',side_effect=chat):
            reply=a.ask('Find presentations in Work and explain removal')
        self.assertIn('Found 2',reply);self.assertIn('c.pptx',reply)
        self.assertEqual(a._numbered_results[1],r'E:\Work\h.odp')

    def test_invalid_result_number_clarifies_without_changing_focus(self):
        a=self.assistant(self.plan(result_number=55,lookup=None,intent='assessment'))
        a.focus=[r'E:\Runner'];reply=a.ask('Explain number 55')
        self.assertIn('Choose a number',reply);self.assertEqual(a.focus,[r'E:\Runner'])

    def test_same_name_assessments_keep_numbered_choice(self):
        a=self.assistant(self.plan(scope=None,subject='Runner',lookup=None,intent='assessment'),
                         self.answer(path=r'E:\Other\Runner'))
        reply=a.ask('Explain Runner')
        self.assertIn('1. `',reply);self.assertIn('2. `',reply)
        self.assertIn('dependencies have not been verified',a.ask('2'))

    def test_normalized_duplicate_names_keep_every_clarification_path(self):
        result=scan({f'Folders/{i}/ProgramData/a.bin':1 for i in range(102)})
        plan=self.plan(scope=None,subject='program data',lookup=None,intent='assessment')
        a=DriveAssistant(result,OllamaClient(transport=lambda _: {'message':{'content':json.dumps(plan)}}),self.index)
        reply=a.ask('Explain program data')
        self.assertEqual(len(a._subject_choice[1]),102)
        self.assertIn('102. `',reply)

    def test_normalized_folder_subject_is_resolved_before_explanation(self):
        a=self.assistant(self.plan(scope=None,subject='program data',lookup=None,intent='assessment'),
                         self.answer(path=r'E:\ProgramData'))
        a.ask('Explain program data')
        self.assertEqual(a.last_context['question_paths'],[r'E:\ProgramData'])
        self.assertEqual(a.last_timings['status'],'model_answer')

    def test_literal_path_reference_uses_the_supplied_scope_without_copying(self):
        a=self.assistant(self.plan(scope='path:1',args={'extension':'.pdf'}))
        reply=a.ask(r'Find PDFs inside E:\Work.')
        self.assertIn('b.pdf',reply);self.assertEqual(a.scope,r'E:\Work')
        self.assertEqual(a.last_timings['model_calls'],1)

    def test_literal_subject_reference_uses_the_exact_supplied_path(self):
        a=self.assistant(self.plan(scope=None,subject='path:1',lookup=None,intent='assessment'),self.answer(path=r'E:\ProgramData'))
        a.ask(r'Explain E:\ProgramData')
        self.assertEqual(a.last_context['question_paths'],[r'E:\ProgramData'])

    def test_corrupted_full_path_scope_is_corrected_before_search(self):
        for corrupted in ('E:\\",', 'E:",'):
            with self.subTest(scope=corrupted):
                a=self.assistant(self.plan(scope=corrupted,args={'extension':'.pdf'}),
                                 self.plan(scope=r'E:\Work',args={'extension':'.pdf'}))
                reply=a.ask(r'Find PDFs inside E:\Work.')
                self.assertIn('b.pdf',reply);self.assertNotIn('outside.pdf',reply)
                self.assertEqual(a.last_timings['interpretation_repairs'],1)

    def test_full_path_scope_is_interpreted_as_search(self):
        a=self.assistant(self.plan(scope=r'E:\Work',args={'extension':'.pdf'}))
        reply=a.ask(r'Find PDFs in E:\Work')
        self.assertIn('b.pdf',reply);self.assertNotIn('outside.pdf',reply)

    def test_mixed_question_returns_numbered_results_and_explanation(self):
        a=self.assistant(self.plan(intent='assessment',args={'category':'presentations'}),
                         self.answer(path=r'E:\Work',purpose='Presentations store slides.',answer='Removing them loses those files.'))
        reply=a.ask('Find presentations in Work and explain the consequences of deleting them')
        self.assertIn('Found 2',reply);self.assertIn('1. `',reply)
        self.assertIn('Removing them loses those files',reply)

    def test_followup_cannot_be_redirected_to_an_unmentioned_child(self):
        a=self.assistant(self.plan(intent='assessment',lookup=None,scope=None,subject='settings.json'),
                         self.plan(intent='assessment',lookup=None,scope=None,subject=None),
                         self.answer(path=r'E:\ProgramData'))
        a.focus=[r'E:\ProgramData']
        a.ask('What would removing it affect?')
        self.assertEqual(a.focus,[r'E:\ProgramData'])
        self.assertEqual(a.last_timings['interpretation_repairs'],1)

    def test_interpreter_retains_both_roles_and_full_shown_paths(self):
        a=self.assistant(self.plan())
        a.history=[{'role':'user','content':'Find slides'},{'role':'assistant','content':'Here are the slides.'}]
        a.listed=[{'number':1,'path':r'E:\Work\c.pptx'}]
        seen=[]
        def respond(payload):
            seen.append(json.loads(payload['messages'][-1 if payload['format'].get('type')=='string' else -2]['content']))
            value='retrieve' if payload['format'].get('type')=='string' else self.plan()
            return {'message':{'content':json.dumps(value)}}
        a.client.transport=respond;a._interpret_question('Explain the first',(),'',20)
        self.assertEqual([x['role'] for x in seen[-1]['history']],['user','assistant'])
        self.assertEqual(seen[-1]['displayed_results'],a.listed)

    def test_cancelled_reply_does_not_advance_search_state(self):
        a=self.assistant(self.plan(args={'category':'documents'}))
        def respond(payload):
            a._reply_cancelled.set()
            return {'message':{'content':json.dumps(self.plan())}}
        a.client.transport=respond
        self.assertIn('Files changed during this answer',a.ask('Find documents'));self.assertIsNone(a.last_search)

    def test_paging_uses_saved_search_area_after_an_explanation_scope_change(self):
        a=self.assistant(self.plan(args={'category':'documents','limit':2}),self.plan(scope=None,operation='next'))
        a.ask('Find two documents');a.scope=r'E:\Other'
        reply=a.ask('Show more')
        self.assertIn('Showing 3–4',reply);self.assertEqual(a.scope,r'E:\Work')

    def test_existing_folder_suffix_filter_remains_available(self):
        self.assertEqual(self.both(kind='folder',extension='.pdf')['total_matches'],1)

    def test_size_updates_require_a_fresh_page_sequence(self):
        a=self.assistant(self.plan(args={'limit':2}),self.plan(scope=None,operation='next'))
        a.ask('Find files');a.result.sized_files+=1
        self.assertIn('Start a new search',a.ask('More'))

    def test_number_schema_cannot_invent_a_choice_without_displayed_numbers(self):
        a=self.assistant(self.plan(lookup=None,intent='assessment',scope=None))
        seen=[]
        def respond(payload):
            seen.append(payload['format'])
            value='explain' if payload['format'].get('type')=='string' else self.plan(lookup=None,intent='assessment',scope=None)
            return {'message':{'content':json.dumps(value)}}
        a.client.transport=respond;a._interpret_question('What would removing it affect?',(),'',20)
        self.assertEqual(seen[-1]['properties']['result_number']['enum'],[None])

    def test_stale_search_cannot_page(self):
        a=self.assistant(self.plan(args={'limit':2}),self.plan(scope=None,operation='next'))
        a.ask('Find files');a.tools.scan_changes=ScanChanges();a.tools.scan_changes.stale=True
        self.assertIn('Start a new search',a.ask('Show more'))

    def test_page_cannot_change_scope_or_filters(self):
        for changed in ({'scope':'Other'},{'args':{'extension':'.pdf'}}):
            a=self.assistant(self.plan(args={'limit':2}),self.plan(scope=None,operation='next',**changed) if 'scope' not in changed else self.plan(operation='next',**changed))
            a.ask('Find files');self.assertIn('changes the search',a.ask('Show more in Other, only PDFs'))

    def test_refinement_cannot_silently_repeat_unchanged_filters(self):
        a=self.assistant(self.plan(args={'category':'documents','limit':2}),
                         self.plan(scope=None,operation='refine',args={'category':'documents','limit':2,'offset':2}),
                         self.plan(scope=None,operation='refine',args={'maximum_size':'200 B'}))
        a.ask('Find documents');reply=a.ask('Only files below 200 B')
        self.assertEqual(a.last_timings['interpretation_repairs'],1)
        self.assertEqual(a.last_search['args']['maximum_size'],'200 B')

    def test_complete_page_says_all_results_shown(self):
        a=self.assistant(self.plan(args={'extension':'.pptx'}),self.plan(scope=None,operation='next'))
        a.ask('Find PPTX files');self.assertIn('All results',a.ask('More'))

    def test_size_precision_and_conflicting_literals(self):
        self.assertEqual(size_bound('<1.000000000000000000000000000000000001 B',lower=False),1)
        self.assertEqual(size_bound('0.999999999999999999999999999999999999 B',lower=False),0)
        with self.assertRaises(ValueError): self.both(minimum_size='>1 KB',maximum_size='1 KB')

    def test_invalid_plan_is_corrected_once_before_retrieval(self):
        a=self.assistant(self.plan(args={'minimum_size':'0'}),self.plan(args={'category':'images'}))
        reply=a.ask('Find images')
        self.assertIn('i.JPG',reply);self.assertEqual(a.last_timings['interpretation_repairs'],1)
        self.assertEqual(a.last_timings['model_calls'],2)

    def test_invalid_dates_are_rejected_before_lookup(self):
        with self.assertRaises(ValueError): self.both(after_date='tomorrow')

    def test_broad_category_cannot_be_narrowed_to_an_unmentioned_suffix(self):
        a=self.assistant(self.plan(args={'extension':'.docx'}),self.plan(args={'category':'documents'}))
        reply=a.ask('Find all documents in Work')
        self.assertIn('b.pdf',reply);self.assertIn('c.pptx',reply)
        self.assertEqual(a.last_timings['interpretation_repairs'],1)

    def test_unrequested_size_bound_is_rejected(self):
        a=self.assistant(self.plan(args={'category':'images','minimum_size':'0 B'}),self.plan(args={'category':'images'}))
        a.ask('Find pictures in Work')
        self.assertNotIn('minimum_size',a.last_search['args'])

    def test_unknown_category_is_rejected_at_tool_boundary(self):
        with self.assertRaises(ValueError): self.both(category='invented')

    def test_sql_looking_name_is_a_literal_filter(self):
        self.assertEqual(self.both(query="' OR 1=1 --")['total_matches'],0)

    def test_combined_categories_and_custom_formats_are_a_union(self):
        self.assertEqual(self.both(file_types=['documents','video/*','.blend'])['total_matches'],11)

    def test_cancellation_during_lookup_restores_saved_search(self):
        a=self.assistant(self.plan(args={'category':'documents'}),self.plan(scope=None,operation='next'))
        a.ask('Find documents');previous=a.last_search;listed=list(a.listed)
        original=a.tools.call
        def lookup(*args,**kwargs):
            result=original(*args,**kwargs);a._reply_cancelled.set();return result
        with patch.object(a.tools,'call',side_effect=lookup): a.ask('Show more')
        self.assertIs(a.last_search,previous);self.assertEqual(a.listed,listed)

    def test_explicit_extension_union_is_a_union(self):
        self.assertEqual(self.both(extensions=['.docx','.pptx'])['total_matches'],2)


if __name__=='__main__': unittest.main()
