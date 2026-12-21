"""Exercise model plans through the desktop assistant with synthetic metadata."""
import json
import unittest
from unittest.mock import patch

from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient
from test_removal_inventory import scan


class ItemRequestTests(unittest.TestCase):
    def assistant(self, *plans, rows=None):
        responses = iter(plans)
        client = OllamaClient(transport=lambda _: {'message': {'content': json.dumps(next(responses))}})
        return DriveAssistant(scan(rows or {'Inbox/bundle.7z': 80, 'Inbox/Docs/inner.txt': 15,
                                    **{f'Batch/{n:02}.txt': n for n in range(24)}}, drive='C:'), client)

    def test_unrelated_request_never_invokes_the_answer_model(self):
        for scanned in (True, False):
            with self.subTest(scanned=scanned):
                assistant = self.assistant({'goal': 'out_of_scope'})
                if not scanned:
                    assistant = DriveAssistant(client=assistant.client)
                else:
                    assistant.focus = [r'C:\Inbox\bundle.7z']
                focus = list(assistant.focus)
                question = 'Explain why flowers face the sun.'
                self.assertIn('review files and folders', assistant.ask(question))
                self.assertEqual('out_of_scope', assistant.last_timings['status'])
                self.assertEqual(1, assistant.last_timings['model_calls'])
                self.assertEqual(0, assistant.last_timings['tool_calls'])
                self.assertEqual(focus, assistant.focus)
                self.assertEqual([], assistant.history)
                self.assertFalse(assistant.last_suggestions)

    def test_general_routing_cannot_bypass_drive_scope(self):
        assistant = self.assistant({'goal': 'general'}, {'goal': 'out_of_scope'})
        reply = assistant.ask('Explain why flowers face the sun.')
        self.assertIn('review files and folders', reply)
        self.assertEqual('out_of_scope', assistant.last_timings['status'])
        self.assertEqual(2, assistant.last_timings['model_calls'])
        self.assertFalse(assistant.history)

    def test_cleanup_accepts_exact_active_scope_echo_without_accepting_a_namesake(self):
        target = r'C:\Left\Area'
        namesake = r'C:\Right\Area'
        scan_result = scan({'Left/Area/project.zip': 30, 'Right/Area/other.zip': 60}, drive='C:')
        plans = iter(({'goal': 'cleanup_inventory', 'scope': target},
                      {'goal': 'cleanup_inventory', 'scope': namesake}))
        client = OllamaClient(transport=lambda _: {'message': {'content': json.dumps(next(plans))}})
        assistant = DriveAssistant(scan_result, client)
        first = assistant._interpret_question('Which entries could go from here?', (target,), '', 5)
        self.assertEqual(target, first['scope'])
        with self.assertRaises(ValueError):
            assistant._interpret_question('Which entries could go from here?', (target,), '', 5)

    def test_file_overview_distinguishes_logical_length_from_disk_allocation(self):
        assistant = self.assistant()
        evidence = {'path': r'C:\Inbox\bundle.7z', 'kind': 'file',
                    'logical_display': '80 B', 'allocated_display': '0 B', 'is_reparse_point': False}
        display = assistant.tools.hierarchy_brief(evidence)['text']
        self.assertIn('File size: 80 B', display)
        self.assertNotIn('reparse point', display)
        evidence['is_reparse_point'] = True
        for attributes, note in ((0x400, 'Windows marks this entry'), (0x20, 'current Windows attributes do not show one')):
            with patch('sage.services.tool_registry.os.lstat') as lstat:
                lstat.return_value.st_file_attributes = attributes
                display = assistant.tools.hierarchy_brief(evidence)['text']
            self.assertIn(note, display)

    def test_verified_type_survives_a_typo_and_an_omitted_model_filter(self):
        plans = iter([{'goal': 'search', 'match': 'all', 'operation': 'next', 'options': {'kind':'file'}},
                      {'goal': 'extension_usage'},
                      {'goal': 'search', 'match': 'all', 'options': {'kind':'file'}}])
        client = OllamaClient(transport=lambda _: {'message': {'content': json.dumps(next(plans))}})
        assistant = DriveAssistant(scan({'Inbox/right.dll': 80, 'Inbox/right.pdf': 20, 'Inbox/notes.txt': 40,
                                        'Other/outside.dll': 30}, drive='C:'), client)
        folder = r'C:\Inbox'
        for question, wanted, excluded in (
            ('Can you turn up the DLL fliles under this folder?', 'right.dll', 'right.pdf'),
            ('Round up the PDF fiels in here.', 'right.pdf', 'right.dll'),
        ):
            with self.subTest(question=question):
                reply = assistant.ask(question, [folder], fresh_selection=True)
                self.assertIn(wanted, reply)
                self.assertNotIn(excluded, reply)
                self.assertNotIn('notes.txt', reply)
                self.assertNotIn('outside.dll', reply)

    def test_named_search_repairs_a_dropped_target_without_broadening(self):
        assistant = self.assistant(
            {'goal':'search', 'match':'all', 'options': {'kind':'file'}},
            {'goal':'search', 'match':'name', 'subject':'Docs Archive'},
            rows={'Docs Archive/report.txt': 10, 'unrelated.bin': 500},
        )
        reply = assistant.ask('Where can I find Docs Archive?')
        self.assertIn(r'C:\Docs Archive', reply)
        self.assertNotIn('unrelated.bin', reply)
        self.assertEqual(1, assistant.last_timings['interpretation_repairs'])

    def test_verified_folder_name_is_not_a_file_category(self):
        assistant = self.assistant({'goal':'search', 'match':'name', 'query':'Design Files',
                                    'options':{'kind':'file'}, 'types':['.dll', '.exe']},
                                   rows={'Design Files/layout.txt': 2, 'Design Files Old/archive.exe': 9,
                                         'tool.exe': 200})
        reply = assistant.ask('Can you find Design Files?')
        self.assertEqual(r'C:\Design Files', assistant.focus[0])
        self.assertNotIn('Design Files Old', reply)
        self.assertNotIn('tool.exe', reply)
        self.assertEqual(1, assistant.last_timings['model_calls'])

    def test_type_search_drops_a_model_generated_wildcard_not_the_type(self):
        assistant = self.assistant({'goal':'search', 'match':'all', 'query':'*', 'types':['.7z'],
                                    'scope':'Inbox', 'scope_kind':'folder'})
        reply = assistant.ask('Find 7z files in Inbox')
        self.assertIn('bundle.7z', reply)
        self.assertNotIn('inner.txt', reply)

    def test_type_search_keeps_a_named_scope_not_a_scope_echo(self):
        assistant = self.assistant({'goal':'search', 'match':'all', 'query':'Inbox', 'types':['.7z'],
                                    'scope':'Inbox', 'scope_kind':'folder'})
        reply = assistant.ask('Find 7z files in Inbox')
        self.assertIn('bundle.7z', reply)
        self.assertNotIn('inner.txt', reply)

    def test_missing_filter_never_lists_everything_but_explicit_inventory_can(self):
        assistant = self.assistant({'goal':'search', 'match':'all'}, {'goal':'search', 'match':'all'},
                                   {'goal':'search', 'match':'inventory', 'options':{'kind':'file'}})
        self.assertIn('could not verify', assistant.ask('Locate unknown archive name').lower())
        self.assertFalse(assistant.last_search)
        self.assertIn('matching file', assistant.ask('Show every file on this drive'))

    def test_listing_keeps_direct_children_and_supports_numbered_measurement(self):
        assistant = self.assistant({'goal':'list_contents', 'subject':'path:1'},
                                   {'goal':'measure', 'measure':'size', 'result_number':1})
        answer = assistant.ask(r'What is inside "C:\Inbox"?')
        self.assertIn('bundle.7z', answer)
        self.assertIn('Docs', answer)
        self.assertNotIn('inner.txt', answer)
        self.assertNotIn('delet', answer.lower())
        self.assertFalse(assistant.last_suggestions)
        self.assertIn('80 B', assistant.ask('Size of the first item?'))

    def test_exact_path_alone_skips_intent_inference_and_explains_the_item(self):
        assistant = self.assistant(
            {'answer': 'The extension identifies an archive format, not the contents.'},
            {'answer': 'The extension identifies an archive format, not the contents.'})
        path = r'C:\Inbox\bundle.7z'
        assistant.focus = [r'C:\Inbox\Docs']
        for spelling in (path, '"' + path.replace('\\', '/') + '"'):
            reply = assistant.ask(spelling, [r'C:\Inbox\Docs'])
            self.assertIn(path, reply)
            self.assertNotIn('search area', reply)
            self.assertFalse(assistant.last_suggestions)
            self.assertEqual(assistant.last_timings['routing_calls'], 0)
            self.assertEqual(assistant.last_timings['model_calls'], 1)
            self.assertEqual(assistant.focus, [path])

    def test_current_item_protection_challenge_uses_evidence_not_a_removal_response(self):
        assistant = self.assistant({'goal': 'check_protection', 'subject': 'bundle.7z'})
        path = r'C:\Inbox\bundle.7z'
        assistant.focus = [path]
        reply = assistant.ask('No, I think it is sensitive. Can you check bout it?')
        self.assertIn(f'Protection check: {chr(96)}{path}{chr(96)}', reply)
        self.assertIn('does not establish that it is safe to delete', reply)
        self.assertNotIn("can't recommend deleting", reply)
        self.assertFalse(assistant.last_suggestions)
        self.assertEqual(assistant.last_timings['model_calls'], 1)
        self.assertEqual(assistant.last_timings['tool_calls'], 1)

    def test_protection_check_preserves_positive_and_incomplete_evidence(self):
        from sage.services.deletion_review import protection_check_text

        result = protection_check_text({
            'target': {'path': r'C:\Windows\System32\test.sys', 'status': 'Keep for device support',
                       'impact': 'Removing it can stop the device from working.'},
            'protection_evidence': [{'reason': 'Windows linked a device registration to this file.'}],
            'wrp_coverage': {'state': 'unavailable'}, 'catalog_available': False,
            'services_complete': False, 'skipped_scan_records': 1,
        })
        self.assertIn('Keep for device support', result)
        self.assertIn('Windows linked a device registration', result)
        self.assertIn('If removed: Removing it can stop the device from working.', result)
        self.assertIn('could not be checked', result)
        self.assertIn('could not be read', result)
        self.assertNotIn('found no system protection', result)

    def test_reselecting_the_same_path_overrides_intervening_focus_once(self):
        left, right = r'C:\Left\Work', r'C:\Right\Work'
        plans = iter(({'goal': 'list_contents'}, {'goal': 'list_contents', 'subject': 'path:1'},
                      {'goal': 'list_contents'}, {'goal': 'list_contents'}))
        client = OllamaClient(transport=lambda _: {'message': {'content': json.dumps(next(plans))}})
        assistant = DriveAssistant(scan({'Left/Work/left.txt': 30, 'Right/Work/right.txt': 60}, drive='C:'), client)
        self.assertIn('left.txt', assistant.ask('What is inside this folder?', [left], fresh_selection=True))
        self.assertIn('right.txt', assistant.ask(f'What is inside "{right}"?', [left], fresh_selection=True))
        self.assertIn('right.txt', assistant.ask('What is inside it?', [left]))
        self.assertIn('left.txt', assistant.ask('What is inside this folder?', [left], fresh_selection=True))
        self.assertEqual(assistant.focus, [left])

    def test_model_can_scope_filtered_search_to_verified_current_folder(self):
        target = r'C:\Reports\Work'
        other = r'C:\Other\Work'
        calls = []
        def respond(payload):
            calls.append(json.loads(payload['messages'][-1]['content'].split('\nCurrent request:', 1)[0]))
            frame = {'goal': 'search', 'match': 'all', 'types': ['.pdf'], 'scope': 'active:area'}
            return {'message': {'content': json.dumps(frame)}}
        assistant = DriveAssistant(scan({'Reports/Work/inside.pdf': 10, 'Other/Work/outside.pdf': 12},
                                        drive='C:'), OllamaClient(transport=respond))
        assistant.focus = [other]
        reply = assistant.ask('Bring up the PDFs we have here.', [target], fresh_selection=True)
        self.assertEqual(calls[0]['active_area'], {'ref': 'active:area', 'path': target})
        self.assertIn('inside.pdf', reply)
        self.assertNotIn('outside.pdf', reply)

    def test_fresh_folder_pin_bounds_an_omitted_search_scope(self):
        frames = iter([{'goal': 'search', 'match': 'all', 'types': ['.pdf']},
                       {'goal': 'search', 'match': 'all', 'types': ['.pdf'], 'scope': 'path:1'}])
        client = OllamaClient(transport=lambda _: {'message': {'content': json.dumps(next(frames))}})
        assistant = DriveAssistant(scan({'Reports/inside.pdf': 10, 'Other/outside.pdf': 12},
                                        drive='C:'), client)
        target = r'C:\Reports'
        reply = assistant.ask('Bring up the PDFs here.', [target], fresh_selection=True)
        self.assertIn('inside.pdf', reply)
        self.assertNotIn('outside.pdf', reply)
        reply = assistant.ask(r'Find PDF files in "C:\Other".', [target], fresh_selection=True)
        self.assertIn('outside.pdf', reply)
        self.assertNotIn('inside.pdf', reply)

    def test_current_area_reference_cannot_override_an_explicit_path(self):
        assistant = self.assistant({'goal': 'search', 'match': 'all',
                                    'types': ['.txt'], 'scope': 'active:area'})
        assistant.focus = [r'C:\Inbox']
        reply = assistant.ask(r'Find .txt files under "C:\Batch".')
        self.assertIn('could not verify', reply.lower())
        self.assertIsNone(assistant.last_search)

    def test_incomplete_model_route_gets_one_retry_with_feedback(self):
        frames = iter(({'goal': 'search', 'match': 'meaning'},
                       {'goal': 'list_contents'}))
        captures = []
        def respond(payload):
            captures.append(json.loads(payload['messages'][-1]['content'].split('\nCurrent request:', 1)[0]))
            return {'message': {'content': json.dumps(next(frames))}}
        assistant = DriveAssistant(scan({'Inbox/note.txt': 5}, drive='C:'), OllamaClient(transport=respond))
        reply = assistant.ask('Show the contents here.', [r'C:\Inbox'], fresh_selection=True)
        self.assertIn('note.txt', reply)
        self.assertIn('requires a topic', captures[1]['validation_feedback'])
        self.assertEqual(assistant.last_timings.get('routing_kind'), 'list_contents')
        self.assertEqual(assistant.last_timings['routing_calls'], 2)

    def test_two_incomplete_model_routes_stop_without_guessing(self):
        assistant = self.assistant({'goal': 'format'}, {'goal': 'format'})
        reply = assistant.ask('What is a file format in general?')
        self.assertIn('could not verify', reply.lower())
        self.assertEqual(assistant.last_timings['routing_calls'], 2)
        self.assertFalse(assistant.last_suggestions)

    def test_independent_folder_pages(self):
        assistant = self.assistant({'goal':'list_contents'})
        first = assistant.ask(r'Enumerate C:\Batch')
        self.assertIn('19.txt', first)
        self.assertNotIn('20.txt', first)
        second = assistant.ask(assistant.reply_actions[0]['question'])
        self.assertIn('23.txt', second)
        self.assertNotIn('19.txt', second)
        self.assertFalse(assistant.reply_actions)

    def test_move_does_not_inspect_destination_as_source(self):
        for destination in ('D:', 'D:\\', 'D:\\New Folder'):
            with self.subTest(destination=destination):
                assistant = self.assistant({'goal':'relocate','subject':'path:1',
                                            'destination':destination}, {'answer':'Verify access to the destination and check references to the old path.'})
                reply = assistant.ask(f'Can I transfer "C:\\Inbox\\bundle.7z" to "{destination}"?')
                self.assertIn(destination, reply)
                self.assertIn('old path', reply)
                self.assertEqual([r'C:\Inbox\bundle.7z'], assistant.focus)
                self.assertFalse(assistant.last_suggestions)

    def test_unclear_change_retains_source_for_followup(self):
        assistant = self.assistant({'goal':'clarify_change'},
                                   {'goal':'relocate', 'destination':'path:1'},
                                   {'answer':'Check whether anything still uses the old path.'})
        first = assistant.ask(r'Can I redistribute "C:\Inbox\bundle.7z"?')
        self.assertIn('What change are you considering', first)
        self.assertNotIn('free up disk space', first)
        self.assertFalse(assistant.last_suggestions)
        reply = assistant.ask('Move it to D:\\')
        self.assertIn('bundle.7z', reply)
        self.assertIn('D:\\', reply)
        self.assertEqual([r'C:\Inbox\bundle.7z'], assistant.focus)

    def test_alt_mention_and_impact_followup_keep_source_and_destination(self):
        source = r'C:\Left\Work'
        namesake = r'C:\Right\Work'
        destination = r'D:\Archive'
        answers = iter((
            {'goal': 'relocate', 'subject': 'path:1'},
            {'answer': 'Shortcuts using the old path could fail.'},
            {'goal': 'relocation_impact'},
            {'answer': 'Tools configured with the old path could fail.'},
            {'goal': 'relocate'},
            {'answer': 'Links to the old path could fail.'},
        ))
        calls = []

        def respond(payload):
            calls.append(payload['messages'][-1]['content'])
            return {'message': {'content': json.dumps(next(answers))}}

        assistant = DriveAssistant(scan({'Left/Work/note.txt': 30, 'Right/Work/note.txt': 60}, drive='C:'),
                                   OllamaClient(transport=respond))
        assistant.focus = [namesake]
        first = assistant.ask(f'Could I put this folder in a different place, into "{destination}"?', [source])
        self.assertIn(source, first)
        self.assertIn(destination, first)
        self.assertNotIn(namesake, first)
        followup = assistant.ask('Would old shortcuts still open it?', [source])
        self.assertIn(source, followup)
        self.assertIn(destination, followup)
        self.assertIn('configured with the old path', followup)
        self.assertEqual(json.loads(calls[2].split('\nCurrent request:', 1)[0])['active_relocation'],
                         {'source': source, 'destination': destination})
        self.assertEqual(json.loads(calls[3])['evidence']['source'], source)

        changed = assistant.ask('What would be affected if I moved this one instead?', [namesake])
        self.assertIn(namesake, changed)
        self.assertNotIn(destination, changed)
        self.assertNotIn('active_relocation', json.loads(calls[4].split('\nCurrent request:', 1)[0]))
        self.assertEqual(assistant.focus, [namesake])
        self.assertFalse(assistant.last_suggestions)

    def test_explicit_source_takes_priority_over_alt_mention(self):
        active = r'C:\Inbox\bundle.7z'
        source = r'C:\Inbox\Docs'
        assistant = self.assistant({'goal':'relocate','subject':active},
                                   {'answer':'Links to the old path could stop working.'})
        reply = assistant.ask(f'Can I relocate {source} to D:?', [active])
        self.assertIn(source, reply)
        self.assertIn('D:', reply)
        self.assertNotIn(active, reply)
        self.assertEqual(assistant.focus, [source])
        self.assertFalse(assistant.last_suggestions)

    def test_destination_only_does_not_inspect_destination_when_source_is_missing(self):
        assistant = self.assistant({'goal':'relocate', 'subject':'path:1'})
        reply = assistant.ask(r'Can it be transferred into "C:\Inbox"?', [])
        self.assertIn('Which item', reply)
        self.assertFalse(assistant.focus)
        self.assertEqual(assistant.last_timings['model_calls'], 1)

    def test_fabricated_destination_is_rejected(self):
        assistant = self.assistant({'goal':'relocate','destination':'F:\\made-up'})
        answer = assistant.ask(r'Can I relocate C:\Inbox?')
        self.assertNotIn('made-up', answer)
        self.assertFalse(assistant.last_suggestions)

    def test_unverified_impact_uses_scan_review(self):
        assistant = self.assistant({'goal':'cleanup_inventory', 'scope':'path:1'},
                                   {'1':'An unrelated backup will disappear.', '2':'impact'})
        reply = assistant.ask(r'What could be removed from C:\Inbox?')
        self.assertIn('bundle.7z', reply)
        self.assertIn('Review this item', reply)
        self.assertFalse(assistant.last_suggestions)
        self.assertNotIn('unrelated backup', reply)
        self.assertIn('inner.txt', reply)
        self.assertEqual(assistant.last_timings['model_calls'], 2)


    def test_general_advice_uses_the_source_when_destination_is_unscanned(self):
        assistant = self.assistant({'goal':'advice', 'scope':r'C:\Inbox\bundle.7z', 'scope_kind':'folder'},
                                   {'answer':'A shortcut to the old path could stop opening the archive.'})
        reply = assistant.ask(r'Would transferring "C:\Inbox\bundle.7z" to "D:\Data" affect shortcuts?')
        self.assertIn('old path', reply)
        self.assertEqual(assistant.focus, [r'C:\Inbox\bundle.7z'])
        self.assertFalse(assistant.last_suggestions)

    def test_relocation_rejects_invented_paths_in_model_prose(self):
        assistant = self.assistant({'goal':'relocate', 'destination':'D:\\'},
                                   {'answer':'Your shortcuts link to E:\\invented.txt.'})
        reply = assistant.ask(r'What breaks if I move "C:\Inbox\bundle.7z" to D:\?')
        self.assertNotIn('invented', reply)
        self.assertIn('old path', reply)
        self.assertIn('D:\\', reply)

    def test_protected_advice_does_not_collect_cleanup_candidates(self):
        path = r'C:\Windows\System32\drivers'
        model = iter([
            {'goal':'advice', 'subject':'path:1', 'scope':'C:', 'scope_kind':'drive'},
            {'calls':None, 'description':'Windows uses this folder for hardware drivers.',
             'consequence':'Removing a driver can disable a device or disrupt Windows.',
             'guidance':'Keep this folder in place.', 'alternative':None},
        ])
        assistant = DriveAssistant(
            scan({'Windows/System32/drivers/example.sys': 1024}, drive='C:'),
            OllamaClient(transport=lambda _: {'message': {'content': json.dumps(next(model))}}))
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows', 'SystemDrive': 'C:'}), \
             patch.object(assistant.tools, 'call', wraps=assistant.tools.call) as tool:
            reply = assistant.ask(f'Is "{path}" removable?')
        self.assertIn('disable a device', reply)
        self.assertIn('Keep this folder', reply)
        self.assertNotIn('cleanup_candidates', {call.args[0] for call in tool.call_args_list})
        self.assertFalse(assistant.last_suggestions)

    def test_search_preserves_explicit_format_when_the_plan_omits_it(self):
        assistant = self.assistant(
            {'goal':'search','scope':'path:1','options':{'kind':'file'}},
        )
        reply = assistant.ask(r'Find all 7z files inside "C:\Inbox".')
        self.assertIn('bundle.7z', reply)
        self.assertNotIn('inner.txt', reply)
        self.assertEqual(assistant.last_timings['model_calls'], 1)

    def test_a_type_filtered_search_scope_is_not_a_similarity_example(self):
        assistant = self.assistant(
            {'goal':'search','scope':'path:1','match':'similar','types':['.7z']},
        )
        reply = assistant.ask(r'Find all 7z files inside "C:\Inbox".')
        self.assertIn('matching file', reply)
        self.assertIn('bundle.7z', reply)
        self.assertNotIn('inner.txt', reply)
        self.assertNotIn('similarity', reply.lower())
