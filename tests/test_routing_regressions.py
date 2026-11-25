"""Conversation boundary regressions; semantic accuracy is also checked live."""
import json
import tkinter as tk
import unittest
from unittest.mock import patch
from test_drive_conversation import scan
from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient
from sage.services.tool_registry import ToolRegistry
from sage.services.retrieval import ScanEvidence
from sage.ui.assistant_panel import AssistantPanel

class RoutingBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.result=scan({'ProgramData/App/settings.json':100,'ProjectFiles/notes.txt':60,
                          'ProjectFiles/report.pdf':50,'Other/report.pdf':70,
                          'WorkCache/a.bin':20,'Other/WorkCache/b.bin':30,
                          **{f'Pages/{i}.pdf':i+1 for i in range(12)}})

    def plan(self,**kw):
        return dict(intent='assessment',subject=None,scope=None,lookup=None,
                    operation='new',result_number=None,args={},**kw) if not kw else {
                    **self.plan(),**kw}

    def prose(self,path):
        return dict(intent='assessment',subject=path,scope=None,purpose='Observed folder contents.',
                    answer='Its actual use depends on the owning application.')

    def assistant(self,*responses):
        iterator=iter(responses)
        a=DriveAssistant(self.result,OllamaClient(transport=lambda _: {'message':{'content':json.dumps(next(iterator))}}))
        return a

    def test_search_then_folder_explanation_and_page_resume_are_separate(self):
        a=self.assistant(self.plan(intent='fact',lookup='search_files',args={'extension':'.pdf'}),
                         self.plan(subject='program data'),self.prose(r'E:\ProgramData'),
                         self.plan(intent='fact',lookup='search_files',operation='next'))
        a.ask('Find PDFs')
        search=dict(a.last_search['args'])
        reply=a.ask('What does program data contain?')
        self.assertIn('Observed folder contents',reply)
        self.assertEqual(a.last_timings['status'],'model_answer')
        self.assertEqual(a.focus,[r'E:\ProgramData'])
        self.assertEqual(a.last_search['args'],search)
        self.assertFalse(a.reply_actions)
        self.assertEqual(a.active_target,r'Explaining E:\ProgramData')
        a.ask('Show more of the PDF search')
        self.assertEqual(a.last_search['args']['offset'],8)
        self.assertEqual(a.last_search['args']['extension'],'.pdf')

    def test_bare_names_with_spacing_case_and_tree_selection_bind_the_item(self):
        for name,path in [('PROGRAM DATA',r'E:\ProgramData'),('project files',r'E:\ProjectFiles')]:
            for selection in [(),(r'E:\Other',)]:
                with self.subTest(name=name,selection=selection):
                    a=self.assistant(self.prose(path))
                    reply=a.ask(name,selection)
                    self.assertEqual(a.focus,[path]);self.assertIn('Observed folder',reply)
                    self.assertEqual(a.last_context['question_paths'],[path])
                    self.assertEqual(a.last_timings['model_calls'],1)

    def test_normalized_resolution_is_shared_with_legacy_explanations(self):
        a=self.assistant(self.prose('program data'),self.prose(r'E:\ProgramData'))
        a.answer('Explain program data')
        self.assertEqual(a.focus,[r'E:\ProgramData'])
        self.assertEqual(a.last_timings['status'],'model_answer')

    def test_shared_names_remain_numbered_even_with_another_selection(self):
        a=self.assistant(self.prose(r'E:\Other\WorkCache'))
        reply=a.ask('work cache',(r'E:\ProjectFiles',))
        self.assertIn('1. `',reply);self.assertIn('2. `',reply)
        self.assertEqual(len(a.reply_actions),2)
        chosen=a._subject_choice[1][1]
        a.ask('2');self.assertEqual(a.focus,[chosen])

    def test_typos_are_suggestions_and_never_silent_identity_changes(self):
        registry=ToolRegistry(ScanEvidence(self.result),None)
        for query in ['prorgam data','projec files']:
            resolved=registry.resolve_subject(query,limit=None)
            self.assertEqual(resolved['items'],[])
            self.assertTrue(resolved['candidates'])
        a=self.assistant(self.plan(subject='prorgam data'),self.prose(r'E:\ProgramData'))
        reply=a.ask('What does prorgam data contain?')
        self.assertIn('Did you mean',reply);self.assertEqual(a.focus,[])
        self.assertIn('1. `E:\\ProgramData`',reply)
        a.ask('1');self.assertEqual(a.focus,[r'E:\ProgramData'])

    def test_spelling_correction_after_missing_subject_resumes_original_request(self):
        a=self.assistant(self.plan(subject='missingname'),self.prose(r'E:\ProjectFiles'))
        a.ask('Describe missingname and its contents')
        a.ask('ProjectFiles')
        self.assertEqual(a.last_context['current_question'],'Describe missingname and its contents')
        self.assertEqual(a.focus,[r'E:\ProjectFiles'])

    def test_unknown_subject_has_no_invented_or_unrelated_candidate(self):
        resolved=ToolRegistry(ScanEvidence(self.result),None).resolve_subject('xyzqabcdef')
        self.assertEqual(resolved['items'],[]);self.assertEqual(resolved['candidates'],[])

    def test_removed_paths_are_not_spelling_suggestions(self):
        from types import SimpleNamespace
        registry=ToolRegistry(ScanEvidence(self.result),None)
        registry.scan_changes=SimpleNamespace(stale=True,is_removed=lambda _:True)
        self.assertFalse(registry.resolve_subject('prorgam data')['candidates'])

    def test_skip_accounting_is_retained_without_an_automatic_finder_message(self):
        self.result.skipped_records=19
        a=self.assistant(self.plan(intent='fact',lookup='search_files',args={'extension':'.pdf'}))
        reply=a.ask('Find PDFs')
        self.assertNotIn('skipped',reply);self.assertEqual(self.result.skipped_records,19)
        self.assertEqual(a.reply_actions,[{'label':'Show more','question':'show more'}])

    def test_measurement_choice_resumes_measurement_without_another_plan_call(self):
        a=self.assistant(self.plan(intent='fact',lookup='report_fact',subject='work cache',args={'field':'files'}))
        reply=a.ask('How many files are in work cache?')
        self.assertIn('Which item',reply)
        chosen=a._subject_choice[1][1]
        reply=a.ask('2')
        self.assertEqual(a.last_timings['status'],'verified_fact')
        self.assertEqual(a.last_timings['model_calls'],0)
        self.assertEqual(a.focus,[chosen]);self.assertIn('1 files',reply)

    def test_search_scope_choice_resumes_its_original_filters(self):
        a=self.assistant(self.plan(intent='fact',lookup='search_files',scope='work cache',args={'extension':'.bin'}))
        self.assertIn('Which item',a.ask('Find BIN files in work cache'))
        chosen=a._subject_choice[1][1]
        reply=a.ask('2')
        self.assertEqual(a.scope,chosen);self.assertIn('b.bin',reply)
        self.assertEqual(a.last_search['args']['extension'],'.bin')
        self.assertEqual(a.last_timings['model_calls'],0)

    def test_overview_contract_rejects_a_search_even_when_its_args_are_valid(self):
        wrong=self.plan(response_kind='overview',intent='assessment',lookup='search_files',args={'category':'documents'})
        a=self.assistant(wrong,self.plan(response_kind='overview',subject='ProjectFiles'),self.prose(r'E:\ProjectFiles'))
        reply=a.ask('What does ProjectFiles contain?')
        self.assertEqual(a.last_timings['interpretation_repairs'],1)
        self.assertIn('Observed folder contents',reply)
        self.assertIsNone(a.last_search)

    def test_model_spelling_correction_becomes_a_choice_even_for_existing_focus(self):
        for subject in ('ProgramData','program data',r'E:\ProgramData'):
            with self.subTest(subject=subject):
                a=self.assistant(self.plan(subject=subject,response_kind='overview'))
                a.focus=[r'E:\ProgramData']
                reply=a.ask('What does prorgam data have?')
                self.assertIn('Did you mean',reply)
                self.assertEqual(a._interpretation_plan['subject'],'prorgam data')
                self.assertEqual(a.last_timings['status'],'subject_clarification')

    def test_followup_allows_verified_focus_name_with_different_spacing(self):
        a=self.assistant(self.plan(subject='project files',response_kind='advice'),self.prose(r'E:\ProjectFiles'))
        a.focus=[r'E:\ProjectFiles']
        a.ask('What would moving it affect?')
        self.assertEqual(a.last_timings['status'],'model_answer')
        self.assertEqual(a.focus,[r'E:\ProjectFiles'])

    def test_scope_names_exclude_files_and_keep_all_duplicate_folders(self):
        result=scan({'work cache':1,**{f'Folders/{i}/WorkCache/a.bin':1 for i in range(24)}})
        a=DriveAssistant(result,OllamaClient(transport=lambda _:{}))
        self.assertEqual(len(a._scope_matches('work cache')),24)
        self.assertTrue(all(path.endswith('WorkCache') for path in a._scope_matches('work cache')))

    def test_misspelled_search_scope_is_confirmed_then_keeps_filters(self):
        a=self.assistant(self.plan(intent='fact',response_kind='search',lookup='search_files',scope='projec files',args={'extension':'.pdf'}))
        self.assertIn('Did you mean',a.ask('Find PDFs inside projec files'))
        reply=a.ask('1')
        self.assertIn('report.pdf',reply);self.assertNotIn(r'E:\Other',reply)
        self.assertEqual(a.last_search['args']['extension'],'.pdf')
        self.assertEqual(a.scope,r'E:\ProjectFiles')

    def test_cancelled_reply_clears_new_context_controls(self):
        a=self.assistant(self.plan(subject='ProjectFiles'),self.prose(r'E:\ProjectFiles'))
        def status(value):
            if value.startswith('Explaining '):a._reply_cancelled.set()
        a.ask('Describe ProjectFiles',on_status=status)
        self.assertEqual(a.last_timings['status'],'cancelled')
        self.assertEqual(a.reply_actions,[]);self.assertIsNone(a.active_target)
        self.assertEqual(a.focus,[])

    def test_malformed_suffixes_cannot_turn_into_silent_empty_results(self):
        registry=ToolRegistry(ScanEvidence(self.result),None)
        for suffix in ('pdf','[.jpg,.mp4]','.pdf,.docx','*.pdf'):
            with self.subTest(suffix=suffix),self.assertRaises(ValueError):
                registry.validate('search_files',{'extension':suffix})

    def test_full_path_selects_a_duplicate_without_another_interpretation(self):
        a=self.assistant(self.plan(subject='WorkCache'),self.prose(r'E:\Other\WorkCache'))
        a.ask('Explain WorkCache')
        reply=a.ask(r'E:\Other\WorkCache')
        self.assertIn('Observed folder contents',reply)
        self.assertEqual(a.last_timings['model_calls'],1)
        self.assertEqual(a.last_context['current_question'],'Explain WorkCache')

    def test_full_path_correction_preserves_a_missing_subject_measurement(self):
        a=self.assistant(self.plan(intent='fact',lookup='report_fact',subject='missingname',args={'field':'files'}))
        a.ask('How many files are in missingname?')
        reply=a.ask(r'E:\ProjectFiles')
        self.assertEqual(a.last_timings['status'],'verified_fact')
        self.assertEqual(a.last_timings['model_calls'],0)
        self.assertIn('2 files',reply)

    def test_bare_scope_correction_preserves_its_search_instead_of_explaining(self):
        a=self.assistant(self.plan(intent='fact',lookup='search_files',scope='projec files',args={'extension':'.pdf'}))
        a.ask('Find PDFs in projec files')
        reply=a.ask('ProjectFiles')
        self.assertIn('Found 1',reply)
        self.assertEqual(a.last_search['args']['scope'],r'E:\ProjectFiles')
        self.assertEqual(a.last_timings['model_calls'],0)

    def test_search_scope_cannot_copy_an_unmentioned_explanation_target(self):
        a=self.assistant(self.plan(intent='fact',lookup='search_files',scope=r'E:\ProgramData',args={'extension':'.pdf'}),
                         self.plan(intent='fact',lookup='search_files',args={'extension':'.pdf'}))
        a.focus=[r'E:\ProgramData']
        reply=a.ask('Find PDFs')
        self.assertIn(r'E:\Other\report.pdf',reply)
        self.assertEqual(a.last_timings['interpretation_repairs'],1)
        self.assertEqual(a.last_search['args']['scope'],'E:\\')

    def test_next_page_ignores_model_copied_focus_and_repeated_saved_filters(self):
        a=self.assistant(self.plan(intent='fact',lookup='search_files',args={'extension':'.pdf'}),
                         self.plan(intent='fact',lookup='search_files',operation='next',scope=r'E:\ProgramData',args={'extension':'.pdf'}))
        a.ask('Find PDFs');a.focus=[r'E:\ProgramData']
        reply=a.ask('Show the next page')
        self.assertIn('Showing 9',reply)
        self.assertEqual(a.last_search['args']['scope'],'E:\\')
        self.assertEqual(a.last_timings['model_calls'],1)

    def test_model_inferred_scope_path_does_not_choose_among_namesakes(self):
        result=scan({'Work/a.pdf':1,'Other/Work/b.pdf':2})
        plan=self.plan(intent='fact',lookup='search_files',scope=r'E:\Work',args={'extension':'.pdf'})
        a=DriveAssistant(result,OllamaClient(transport=lambda _: {'message':{'content':json.dumps(plan)}}))
        reply=a.ask('Find PDFs in Work')
        self.assertIn('1. `',reply);self.assertIn('2. `',reply)
        self.assertEqual(len(a._subject_choice[1]),2)
        self.assertIsNone(a.last_search)

    def test_separate_gate_prevents_finder_arguments_in_an_explanation_plan(self):
        a=self.assistant('explain',self.plan(response_kind='overview',subject='ProjectFiles'),self.prose(r'E:\ProjectFiles'))
        seen=[];transport=a.client.transport
        a.client.transport=lambda payload:(seen.append(payload),transport(payload))[1]
        a.history=[{'role':'user','content':'Find PDFs'}, {'role':'assistant','content':'A previous PDF result.'}]
        reply=a.ask('What does ProjectFiles contain?')
        self.assertIn('Observed folder',reply)
        self.assertEqual(a.last_timings['routing_calls'],1)
        self.assertEqual(a.last_timings['model_calls'],3)
        self.assertEqual(seen[1]['format']['properties']['lookup']['enum'],[None])
        self.assertEqual(seen[1]['format']['properties']['args']['properties'],{})
        context=json.loads(seen[1]['messages'][-2]['content'])
        self.assertEqual(context['history'][1]['content'],'A previous PDF result.')

    def test_separate_retrieval_gate_uses_verified_results_and_reports_both_calls(self):
        a=self.assistant('retrieve',self.plan(intent='fact',response_kind='search',lookup='search_files',scope='ProjectFiles',args={'extension':'.pdf'}))
        reply=a.ask('Find PDFs in ProjectFiles')
        self.assertIn('Found 1',reply)
        self.assertEqual(a.last_timings['routing_calls'],1)
        self.assertEqual(a.last_timings['model_calls'],2)
        self.assertEqual(a.last_timings['routing_kind'],'retrieve')

    def test_plan_repair_reuses_the_same_semantic_route(self):
        a=self.assistant('explain',self.plan(response_kind='overview',lookup='search_files',args={'category':'documents'}),
                         self.plan(response_kind='overview',subject='ProjectFiles'),self.prose(r'E:\ProjectFiles'))
        reply=a.ask('Explain ProjectFiles')
        self.assertIn('Observed folder',reply)
        self.assertEqual(a.last_timings['routing_calls'],1)
        self.assertEqual(a.last_timings['interpretation_repairs'],1)
        self.assertEqual(a.last_timings['model_calls'],4)

    def test_mixed_all_files_keeps_the_list_and_finishes_with_explanation(self):
        a=self.assistant('mixed',self.plan(intent='assessment',response_kind='mixed',lookup='search_files',scope='ProjectFiles'),self.prose(r'E:\ProjectFiles'))
        reply=a.ask('List all files in ProjectFiles and explain their role')
        self.assertIn('Found 2',reply)
        self.assertIn('Observed folder contents',reply)
        self.assertEqual(a.last_timings['status'],'model_answer')
        self.assertIn('finder_results',a.last_context)

    def test_mixed_text_search_reuses_the_same_explanation_handoff(self):
        a=self.assistant('mixed',self.plan(intent='assessment',response_kind='mixed',lookup='search_content',scope='ProjectFiles',args={'query':'quarterly'}),self.prose(r'E:\ProjectFiles'))
        call=a.tools.call
        def lookup(name,args):
            if name=='search_content':return {'items':[{'path':r'E:\ProjectFiles\report.pdf','snippet':'quarterly report'}], 'coverage':'Only retained excerpts.'}
            return call(name,args)
        with patch.object(a.tools,'call',side_effect=lookup):
            reply=a.ask('Find text mentioning quarterly in ProjectFiles and explain the matches')
        self.assertIn('quarterly report',reply)
        self.assertIn('Observed folder contents',reply)
        self.assertEqual(a.last_timings['status'],'model_answer')
        self.assertEqual(a.last_context['finder_results']['arguments']['query'],'quarterly')

    def test_planner_contracts_are_specific_to_the_selected_tool(self):
        a=self.assistant('retrieve',self.plan(intent='fact',response_kind='measurement',subject='ProjectFiles',lookup='report_fact',args={'field':'files'}))
        seen=[];transport=a.client.transport
        a.client.transport=lambda payload:(seen.append(payload),transport(payload))[1]
        a.ask('How many files does ProjectFiles contain?')
        variants=seen[1]['format']['oneOf']
        measurement=next(row['properties'] for row in variants if row['properties']['lookup']['const']=='report_fact')
        self.assertEqual(measurement['args']['required'],['field'])
        self.assertNotIn('kind',measurement['args']['properties'])
        self.assertNotIn('category',measurement['args']['properties'])
        self.assertIn('"field"',seen[1]['messages'][0]['content'])
        self.assertIn('"category"',seen[1]['messages'][0]['content'])
        self.assertEqual(a.last_timings['status'],'verified_fact')

    def test_invalid_real_search_never_falls_through_to_an_unrelated_fact(self):
        wrong=self.plan(intent='fact',response_kind='search',lookup='search_files',args={'extensions':['.']})
        a=self.assistant('retrieve',wrong,wrong)
        reply=a.ask('Find files with no extension')
        self.assertEqual(a.last_timings['status'],'search_clarification')
        self.assertNotIn('There are',reply);self.assertNotIn('capacity:',reply)
        self.assertIsNone(a.last_search)
        self.assertEqual(a.last_timings['model_calls'],3)

    def test_explicit_selected_folder_reference_is_not_a_drive_wide_search(self):
        a=self.assistant('retrieve',self.plan(intent='fact',response_kind='search',lookup='search_files',args={'extension':'.pdf'}))
        a.focus=[r'E:\ProgramData']
        reply=a.ask('Are there PDFs in this folder?',(r'E:\ProgramData',))
        self.assertIn('No matching files',reply)
        self.assertEqual(a.last_search['args']['scope'],r'E:\ProgramData')

    def test_unrequested_preferences_do_not_change_finder_defaults(self):
        a=self.assistant('retrieve',self.plan(intent='fact',response_kind='search',lookup='search_files',args={'extension':'.pdf','sort':'recent','limit':20}))
        reply=a.ask('Find PDFs I created somewhere')
        self.assertIn('largest first',reply)
        self.assertEqual(a.last_search['args']['sort'],'largest');self.assertEqual(a.last_search['args']['limit'],8)

    def test_explicit_page_count_and_order_are_preserved(self):
        a=self.assistant('retrieve',self.plan(intent='fact',response_kind='search',lookup='search_files',args={'sort':'oldest','limit':2}))
        a.ask('Show the two oldest files')
        self.assertEqual(a.last_search['args']['sort'],'oldest');self.assertEqual(a.last_search['args']['limit'],2)

    def test_size_quantity_is_not_an_explicit_page_count(self):
        a=self.assistant('retrieve',self.plan(intent='fact',response_kind='search',lookup='search_files',args={'extension':'.pdf','minimum_size':'>20 KB','limit':20}))
        a.ask('Find PDFs above 20 KB')
        self.assertEqual(a.last_search['args']['limit'],8)

    def test_next_page_accepts_explicit_backend_defaults_from_the_model(self):
        a=self.assistant('retrieve',self.plan(intent='fact',response_kind='search',lookup='search_files',args={'extension':'.pdf'}),
                         'retrieve',self.plan(intent='fact',response_kind='search',lookup='search_files',operation='next',args={'extension':'.pdf','sort':'largest','limit':8,'offset':8}))
        a.ask('Find PDFs');reply=a.ask('Show more')
        self.assertIn('Showing 9',reply)
        self.assertEqual(a.last_search['args']['limit'],8)
        self.assertEqual(a.last_search['args']['offset'],8)


    def test_new_verified_folder_allows_analysis_without_replacing_search_scope(self):
        for target,allowed in [(r'E:\ProjectFiles',True),(r'E:\Other',False)]:
            with self.subTest(target=target):
                call={'intent':'assessment','subject':None,'calls':[{'name':'search_content','args':{'scope':target,'query':'reference'}}]}
                a=self.assistant(self.plan(subject='ProjectFiles'),call,self.prose(r'E:\ProjectFiles'))
                a.scope=r'E:\ProgramData'
                saved={'lookup':'search_files','args':{'scope':a.scope,'extension':'.pdf'}}
                a.last_search=saved
                a.ask('Explain ProjectFiles and check references inside it')
                lookup=next(row for row in a.last_context['lookups'] if row['name']=='search_content')
                self.assertEqual('outside the active scope' in lookup['result'].get('error',''),not allowed)
                self.assertEqual(a.scope,r'E:\ProgramData')
                self.assertIs(a.last_search,saved)
                self.assertEqual(a.tools.subject_scope,[r'E:\ProjectFiles'])

    def test_normalized_identity_preserves_filename_punctuation(self):
        result=scan({'Project/.env':1,'Project/a-b.txt':2,'Project/plain.txt':1,'ProgramData/config.json':3})
        registry=ToolRegistry(ScanEvidence(result),None)
        for query in ('env','ab.txt','p-lain.txt'):
            self.assertFalse(registry.resolve_subject(query)['items'])
        self.assertEqual(registry.resolve_subject('.env')['items'][0]['path'],r'E:\Project\.env')
        self.assertEqual(registry.resolve_subject('program data')['items'][0]['path'],r'E:\ProgramData')

    def test_full_question_is_not_resolved_as_a_scan_wide_literal_name(self):
        a=self.assistant(self.plan(subject='ProjectFiles'),self.prose(r'E:\ProjectFiles'))
        with patch.object(a.tools,'resolve_subject',wraps=a.tools.resolve_subject) as resolve:
            a.ask('Explain ProjectFiles and its contents')
        self.assertTrue(resolve.call_args_list)
        self.assertTrue(all(call.args[0]=='ProjectFiles' for call in resolve.call_args_list))


    def test_current_overview_contract_and_hierarchy_reach_explanation(self):
        a=self.assistant(self.plan(subject='ProjectFiles',response_kind='overview'),self.prose(r'E:\ProjectFiles'))
        seen=[];transport=a.client.transport
        a.client.transport=lambda payload:(seen.append(payload),transport(payload))[1]
        a.ask('What does ProjectFiles contain?')
        system=seen[-1]['messages'][0]['content']
        self.assertIn('Current response contract:',system)
        self.assertIn('direct children differ from nested descendants',system)
        self.assertEqual(seen[-1]['messages'][-1]['content'],'CURRENT question to answer: What does ProjectFiles contain?')
        self.assertTrue(any('Drive evidence:' in row['content'] for row in seen[-1]['messages']))
        item=a.last_context['selected_items'][0]
        self.assertEqual(item['path'],r'E:\ProjectFiles')
        self.assertIn('tree_evidence',item)
        self.assertIn('direct_contents',item)


    def test_general_context_omits_local_payload_without_erasing_engine_state(self):
        general=self.plan(intent='conversation',response_kind='conversation')
        answer=dict(intent='conversation',subject=None,scope=None,purpose='',answer='PDF preserves document layout.')
        a=self.assistant(general,answer)
        prior=[{'role':'user','content':'local request sentinel'},{'role':'assistant','content':'local answer sentinel'}]
        a.history=list(prior);a.focus=[r'E:\ProgramData'];a.tools.focus=list(a.focus)
        a.scope=r'E:\ProjectFiles';saved={'lookup':'search_files','args':{'scope':a.scope},'next_offset':8};a.last_search=saved
        seen=[];transport=a.client.transport
        a.client.transport=lambda payload:(seen.append(payload),transport(payload))[1]
        with patch.object(a.tools,'call',wraps=a.tools.call) as tools:
            a.ask('What is a PDF file in general?')
        payload=json.dumps(seen[-1]['messages'])
        for unwanted in ('ProgramData','ProjectFiles','local request sentinel','local answer sentinel','Drive evidence:'):
            self.assertNotIn(unwanted,payload)
        self.assertFalse(tools.call_args_list)
        self.assertEqual(a.history[:2],prior)
        self.assertEqual(a.focus,[r'E:\ProgramData']);self.assertEqual(a.tools.focus,a.focus)
        self.assertEqual(a.scope,r'E:\ProjectFiles');self.assertIs(a.last_search,saved)
        self.assertEqual(a.last_timings['context_mode'],'general')

    def test_general_followup_keeps_general_history_and_local_followup_keeps_focus(self):
        general=self.plan(intent='conversation',response_kind='conversation')
        answer=dict(intent='conversation',subject=None,scope=None,purpose='',answer='PDF preserves document layout.')
        a=self.assistant(general,answer,general,dict(answer,answer='It keeps the page layout consistent.'),
                         self.plan(subject=None,response_kind='advice'),self.prose(r'E:\ProgramData'))
        a.focus=[r'E:\ProgramData'];a.tools.focus=list(a.focus)
        seen=[];transport=a.client.transport
        a.client.transport=lambda payload:(seen.append(payload),transport(payload))[1]
        a.ask('What is a PDF file in general?')
        a.ask('Explain that more simply')
        messages=seen[-1]['messages']
        self.assertTrue(any(row['content']=='PDF preserves document layout.' for row in messages))
        self.assertFalse(any('Drive evidence:' in row['content'] for row in messages))
        a.ask('What would deleting that folder affect?')
        self.assertEqual(a.focus,[r'E:\ProgramData'])
        self.assertEqual(a.last_timings['context_mode'],'local')
        self.assertTrue(any('Drive evidence:' in row['content'] for row in seen[-1]['messages']))
        self.assertIn('tree_evidence',a.last_context['selected_items'][0])

    def test_general_question_includes_only_its_explicit_quote(self):
        answer=dict(intent='conversation',subject=None,scope=None,purpose='',answer='It describes stored document layout.')
        a=self.assistant(self.plan(intent='conversation',response_kind='conversation'),answer)
        seen=[];transport=a.client.transport
        a.client.transport=lambda payload:(seen.append(payload),transport(payload))[1]
        a.ask('Explain this computing term',quoted='portable document format')
        self.assertIn('Quoted text: portable document format',seen[-1]['messages'][-1]['content'])

    def test_general_plan_cannot_execute_a_local_tool_from_an_invalid_reply(self):
        wrong={'intent':'conversation','subject':None,'scope':None,'calls':[{'name':'inspect_path','args':{'path':r'E:\ProgramData'}}]}
        a=self.assistant(self.plan(intent='conversation',response_kind='conversation'),wrong)
        with patch.object(a.tools,'call',wraps=a.tools.call) as tools:
            a.ask('What is a PDF file in general?')
        self.assertFalse(tools.call_args_list)
        self.assertEqual(a.last_timings['status'],'fallback')


    def test_general_path_examples_do_not_claim_to_be_scanned_items(self):
        answer=dict(intent='conversation',subject=None,scope=None,purpose='',
                    answer=r'An absolute path includes its drive and folders, for example `C:\Example\notes.txt`. This is an illustrative path.')
        a=self.assistant(self.plan(intent='conversation',response_kind='conversation'),answer)
        a.ask('What is an absolute Windows path?')
        self.assertEqual(a.last_timings['status'],'model_answer')
        self.assertFalse(a.focus)
        self.assertIn('illustrative path',a.history[-1]['content'])

class RoutingUITests(unittest.TestCase):
    def test_buttons_use_normal_submission_and_preserve_draft_and_busy_guard(self):
        try:root=tk.Tk()
        except tk.TclError as exc:self.skipTest(str(exc))
        root.withdraw()
        try:
            calls=[]
            panel=AssistantPanel(root,lambda q,quote:calls.append((q,quote)))
            panel.question.insert('1.0','unfinished draft')
            panel.set_reply_context('Finding files in E:\\', [{'label':'Show more','question':'show more'}])
            panel.reply_actions.winfo_children()[0].invoke()
            self.assertEqual(calls,[('show more','')])
            self.assertEqual(panel.question.get('1.0','end-1c'),'unfinished draft')
            panel._busy=True;panel._submit_action('2');self.assertEqual(len(calls),1)
            panel._busy=False;panel.begin_reply();self.assertFalse(panel.reply_actions.winfo_children())
            panel.set_status(r'Explaining E:\ProjectFiles')
            self.assertEqual(panel.target_text.get(),r'Explaining E:\ProjectFiles')
            panel.finish_reply('Complete.')
        finally:root.destroy()
