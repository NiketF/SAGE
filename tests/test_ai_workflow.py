"""Shared AI contracts; live language quality still needs the local-model checks."""
import json
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from test_drive_conversation import scan
from sage.services.conversation import DriveAssistant, compact
from sage.services.local_ai import OllamaClient
from sage.services.local_database import DriveIndex
from sage.services.retrieval import ScanEvidence
from sage.services.tool_registry import ToolRegistry, size_bound


class AIWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.index = DriveIndex(str(Path(self.temp.name) / 'index.sqlite3'))
        self.result = scan({'Work/clip.mp4':30, 'Work/film.mkv':50,
                            'Work/photo.JPG':10, 'Work/voice.wav':20,
                            'Work/report.pdf':40, 'Other/clip.mp4':60, 'Other/music.flac':60,
                            'Deep/Project/notes.txt':15, 'Deep/Project/model.bin':100,
                            'Work/unknown.mp4':70, 'Work/folder.mp4/child.bin':1})
        unknown = next(record for record in self.result.records.values() if record.name == 'unknown.mp4')
        unknown.size_ready = False
        self.index.update_scan(self.result, index_content=False)

    def assistant(self, replies):
        replies = iter(replies)
        def respond(payload):
            return {'message':{'content':json.dumps(next(replies))}}
        return DriveAssistant(self.result, OllamaClient(transport=respond), self.index)

    def plan(self, **changes):
        return {'lookup':None, 'intent':'assessment', 'scope':None, 'subject':None, 'args':{}, **changes}

    def answer(self, **changes):
        return {'intent':'assessment', 'scope':None, 'subject':r'E:\Deep\Project',
                'purpose':'This folder contains notes and a model file.',
                'answer':'Removing it removes those files. Confirm their use before removal.', **changes}

    def test_media_and_size_filters_match_index_and_tree(self):
        for filters in ({'media_type':'video/*'}, {'media_type':'image/*'},
                        {'media_type':'audio/*'}, {'extensions':['.pdf','.WAV'], 'kind':'file'},
                        {'maximum_bytes':35, 'kind':'file'},
                        {'minimum_bytes':20, 'maximum_bytes':50, 'sort':'smallest'},
                        {'media_type':'video/*', 'sort':'smallest'},
                        {'media_type':'application/x-no-such-format'}):
            with self.subTest(filters=filters):
                args = {'scope':r'E:\Work', **filters}
                tree = ToolRegistry(ScanEvidence(self.result),None).call('search_files',args)
                sql = ToolRegistry(ScanEvidence(self.result),self.index).call('search_files',args)
                self.assertEqual([r['path'] for r in tree['items']], [r['path'] for r in sql['items']])
        videos = ToolRegistry(ScanEvidence(self.result),self.index).call('search_files',
                    {'scope':r'E:\Work','media_type':'video/*'})['items']
        self.assertEqual({Path(r['path']).name for r in videos}, {'clip.mp4','film.mkv','unknown.mp4'})

    def test_unknown_sizes_do_not_pass_maximum_or_smallest(self):
        for index in (None,self.index):
            registry = ToolRegistry(ScanEvidence(self.result),index)
            for args in ({'maximum_bytes':1000}, {'sort':'smallest'}):
                rows = registry.call('search_files',{'scope':r'E:\Work','media_type':'video/*',**args})['items']
                self.assertNotIn('unknown.mp4',[Path(r['path']).name for r in rows])

    def test_unresolved_purpose_and_verification_limits_reach_the_model(self):
        evidence = ToolRegistry(ScanEvidence(self.result),None).call('inspect_path',{'path':r'E:\Deep\Project'})
        purpose = compact(evidence)['purpose_evidence']
        self.assertEqual(purpose['role'],'Unresolved')
        self.assertFalse(purpose['owner_verified'])
        self.assertFalse(purpose['dependencies_verified'])

    def test_size_units_and_strict_comparisons_are_exact(self):
        for text,lower,expected in [('25 KB',True,25600),('>25 KB',True,25601),
                                    ('<10 KB',False,10239),('<=10 KiB',False,10240),
                                    ('0.5 B',True,1),('0.5 B',False,0)]:
            self.assertEqual(size_bound(text,lower=lower),expected)
        for text in ('25 frogs','1e100 GB','<25 KB'):
            with self.assertRaises(ValueError): size_bound(text,lower=True)
        for index in (None,self.index):
            registry=ToolRegistry(ScanEvidence(self.result),index)
            rows=registry.call('search_files',{'scope':r'E:\Work','maximum_size':'<30 B','kind':'file'})['items']
            self.assertEqual({Path(row['path']).name for row in rows},{'photo.JPG','voice.wav','child.bin'})

    def test_filters_reject_invalid_values(self):
        registry = ToolRegistry(ScanEvidence(self.result),self.index)
        for args in ({'extensions':[]}, {'extensions':['mp4']}, {'media_type':'video'},
                     {'maximum_bytes':-1}, {'minimum_bytes':20,'maximum_bytes':10},
                     {'extension':''}, {'extensions':'.mp4'}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                registry.call('search_files',{'scope':r'E:\Work',**args})

    def test_valid_media_plan_returns_evidence_with_one_model_call(self):
        a = self.assistant([self.plan(lookup='search_files',intent='fact',scope='Work',
                                    args={'media_type':'video/*'})])
        a.tools.index = self.index
        reply = a.ask('Locate the recordings in Work')
        self.assertIn('clip.mp4',reply)
        self.assertIn('film.mkv',reply)
        self.assertNotIn(r'E:\Other',reply)
        self.assertEqual(a.last_timings['model_calls'],1)
        self.assertEqual(a.last_search['args']['media_type'],'video/*')

    def test_invalid_plan_recovers_to_verified_explanation(self):
        for invalid in ({'wrong':'shape'}, self.plan(lookup='search_files',intent='fact',
                                                   scope='Work',args={'extension':''})):
            with self.subTest(invalid=invalid):
                a = self.assistant([invalid,self.answer(),self.answer()])
                reply = a.ask('Explain Project and the effect of removing it')
                self.assertIn('notes and a model file',reply)
                self.assertEqual(a.focus,[r'E:\Deep\Project'])
                self.assertIn('interpretation_error',a.last_timings)
                self.assertEqual(a.last_timings['status'],'model_answer')
                self.assertIsNone(a.scope)

    def test_explanation_and_followup_keep_verified_target(self):
        a = self.assistant([self.plan(subject='Project'), self.answer(),
                            self.plan(), self.answer(purpose='These are the same project files.')])
        a.ask('What does Project contain?')
        reply = a.ask('What would I lose if I remove it?')
        self.assertIn('Removing it removes those files',reply)
        self.assertEqual(a.focus,[r'E:\Deep\Project'])
        self.assertEqual(a.last_timings['status'],'model_answer')

    def test_whole_drive_request_overrides_wrong_model_scope(self):
        a = self.assistant([self.plan(lookup='search_files',intent='fact',scope='Work',
                                    args={'extension':'.mp4'})])
        a.scope = r'E:\Work'
        reply = a.ask('Find MP4 files on the entire drive')
        self.assertIn(r'E:\Other\clip.mp4',reply)
        self.assertEqual(a.scope,'E:\\')

    def test_single_filename_search_becomes_explanation_focus(self):
        a = self.assistant([self.plan(lookup='search_files',intent='fact',
                                    args={'query':'model.bin'}), self.plan(),
                            self.answer(subject=r'E:\Deep\Project\model.bin',purpose='This is the model file.')])
        a.tools.index = self.index
        a.ask('Locate model.bin')
        self.assertEqual(a.focus,[r'E:\Deep\Project\model.bin'])
        self.assertIn('model file',a.ask('Explain it'))

    def test_refinement_keeps_filters_and_new_search_resets_them(self):
        a=self.assistant([self.plan(operation='new',lookup='search_files',intent='fact',args={'media_type':'audio/*'}),
                          self.plan(operation='refine',lookup='search_files',intent='fact',args={'minimum_size':'>25 B'}),
                          self.plan(operation='new',lookup='search_files',intent='fact',args={'media_type':'image/*'})])
        a.tools.index=self.index
        a.ask('Locate audio')
        reply=a.ask('Only those above 25 B')
        self.assertIn('music.flac',reply)
        self.assertNotIn('voice.wav',reply)
        self.assertNotIn('film.mkv',reply)
        self.assertEqual(a.last_search['args']['media_type'],'audio/*')
        reply=a.ask('Locate pictures instead')
        self.assertIn('photo.JPG',reply)
        self.assertNotIn('minimum_size',a.last_search['args'])

    def test_next_page_keeps_saved_filters_without_model_repetition(self):
        a=self.assistant([self.plan(operation='new',lookup='search_files',intent='fact',scope='Work',args={'kind':'file','limit':2}),
                          self.plan(operation='next',lookup='search_files',intent='fact')])
        a.tools.index=self.index
        a.ask('List two files in Work')
        first={row['path'] for row in a.last_context['lookups'][0]['result']['items']}
        a.ask('Continue the list')
        args=a.last_context['lookups'][0]['arguments']
        second={row['path'] for row in a.last_context['lookups'][0]['result']['items']}
        self.assertFalse(first & second)
        self.assertEqual(args['offset'],2)
        self.assertEqual(args['kind'],'file')
        self.assertEqual(args['scope'],r'E:\Work')

    def test_search_root_parity_and_stale_context(self):
        rows=[]
        for index in (None,self.index):
            result=ToolRegistry(ScanEvidence(self.result),index).call('search_files',{'scope':'E:\\','limit':20})
            rows.append([row['path'] for row in result['items']])
        self.assertEqual(rows[0],rows[1])
        self.assertNotIn('E:\\',rows[0])
        a=self.assistant([]);seen=[]
        a.last_search={'lookup':'search_files','args':{'query':'old'}}
        a.tools.scan_changes=SimpleNamespace(stale=True)
        def respond(payload):
            seen.append(json.loads(payload['messages'][-1 if payload['format'].get('type')=='string' else -2]['content']))
            return {'message':{'content':json.dumps(self.plan())}}
        a.client.transport=respond
        a._interpret_question('Explain storage',(),'',20)
        self.assertFalse(seen[0]['has_active_search'])

    def test_content_search_never_claims_whole_drive_absence(self):
        a = self.assistant([self.plan(lookup='search_content',intent='fact',args={'query':'missing phrase'})])
        reply = a.ask('Find text mentioning a missing phrase')
        self.assertIn('available text excerpts',reply)
        self.assertNotIn('scan returned no matching items',reply)

    def test_assessment_lookup_still_produces_an_explanation(self):
        a = self.assistant([self.plan(lookup='search_files',scope=r'E:\Deep\Project',
                                    args={'query':'model.bin'}),self.answer()])
        reply = a.ask('Explain the project and the effect of removing it')
        self.assertIn('Removing it removes those files',reply)
        self.assertEqual(a.last_timings['status'],'model_answer')

    def test_verified_repeated_scope_can_stream_before_completion(self):
        a = self.assistant([])
        a.scope = r'E:\Deep\Project'
        a.client.transport = None
        received=[]
        def chat(messages,on_token,**kwargs):
            data=self.answer(scope=a.scope)
            raw=json.dumps({key:data[key] for key in ('intent','subject','scope','purpose','answer')})
            for character in raw:
                on_token(character)
            self.assertTrue(received, 'The verified explanation should stream before chat returns.')
            return {'content':raw}
        with patch.object(a.client,'chat',side_effect=chat):
            reply = a.ask(r'Explain E:\Deep\Project',on_token=received.append)
        self.assertEqual(''.join(received),reply)

    def test_schema_reuses_tool_contracts(self):
        seen=[]
        a = self.assistant([])
        def respond(payload):
            seen.append(payload)
            value='retrieve' if payload['format'].get('type')=='string' else self.plan(intent='fact',lookup='search_files')
            return {'message':{'content':json.dumps(value)}}
        a.client.transport = respond
        a._interpret_question('Find files',(),'',20)
        search = seen[-1]['format']['oneOf'][0]['properties']
        self.assertEqual(next(iter(search)), 'lookup')
        self.assertEqual(next(iter(a.final_response_format['properties'])), 'intent')
        self.assertEqual(search['subject']['type'],'null')
        self.assertFalse(search['args']['additionalProperties'])
        self.assertEqual(search['args']['properties']['extension']['minLength'],1)

    def test_unavailable_model_does_not_trigger_repeated_calls(self):
        a = self.assistant([])
        with patch.object(a.client,'chat',side_effect=RuntimeError('Local Ollama is unavailable')) as chat:
            reply = a.ask('Explain Project')
        self.assertEqual(chat.call_count,1)
        self.assertEqual(a.last_timings['status'],'fallback')
        self.assertTrue(reply)


if __name__ == '__main__':
    unittest.main()
