"""Exercise model plans through the desktop assistant with synthetic metadata."""
import json
import unittest
from unittest.mock import patch

from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient
from test_removal_inventory import scan


class ItemRequestTests(unittest.TestCase):
    def assistant(self, *plans):
        responses = iter(plans)
        client = OllamaClient(transport=lambda _: {'message': {'content': json.dumps(next(responses))}})
        return DriveAssistant(scan({'Inbox/bundle.7z': 80, 'Inbox/Docs/inner.txt': 15,
                                    **{f'Batch/{n:02}.txt': n for n in range(24)}}, drive='C:'), client)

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
        self.assertIn('free up', first)
        self.assertFalse(assistant.last_suggestions)
        reply = assistant.ask('Move it to D:\\')
        self.assertIn('bundle.7z', reply)
        self.assertIn('D:\\', reply)
        self.assertEqual([r'C:\Inbox\bundle.7z'], assistant.focus)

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
