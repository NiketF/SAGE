"""Deletion explanations must not grant safety or hide uncatalogued contents."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_removal_inventory import scan
from sage.services.deletion_review import review_contents, review_text
from sage.services.retrieval import ScanEvidence
from sage.services.sensitive_store import SensitiveStore
from sage.services.scan_changes import ScanChanges
from sage.services.tool_registry import ToolRegistry
from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient


class DeletionReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SensitiveStore(str(Path(self.tmp.name) / 'catalog.sqlite3'))

    def tearDown(self):
        self.tmp.cleanup()

    def review(self, names, scope=r'E:\Mixed', **kwargs):
        evidence = ScanEvidence(scan(names, drive=kwargs.pop('drive', 'E:')))
        return review_contents(evidence, scope, ToolRegistry._removal_assessment,
                               store=self.store, apps=kwargs.pop('apps', []),
                               services=kwargs.pop('services', ([], True)), **kwargs)

    def test_sensitive_parent_does_not_hide_ordinary_children(self):
        self.store.record(r'E:\Mixed', reason='Parent restriction', source='access_denied')
        self.store.record(r'E:\Mixed\driver.sys', reason='Protected driver', source='service')
        report = self.review({'Mixed/driver.sys': 30, 'Mixed/notes.txt': 20, 'Mixed/archive.zip': 10})
        self.assertEqual(len(report['items']), 3)
        self.assertIn('Catalogued sensitive', report['target']['status'])
        self.assertIn('Not listed as sensitive', next(row for row in report['items'] if row['path'].endswith('notes.txt'))['status'])
        self.assertIn('Protected driver', review_text(report))

    def test_sensitive_descendant_blocks_whole_folder_without_hiding_sibling(self):
        self.store.record(r'E:\Mixed\Nested\important.db', reason='Required data', source='policy')
        report = self.review({'Mixed/Nested/important.db': 30, 'Mixed/photo.jpeg': 20})
        self.assertEqual(report['target']['sensitive_descendants'], 1)
        self.assertIn('Do not delete the whole folder', report['target']['impact'])
        self.assertIn('photo.jpeg', review_text(report))

    def test_parent_catalog_context_for_nested_request(self):
        self.store.record(r'E:\Mixed', reason='Parent is restricted', source='access_denied')
        report = self.review({'Mixed/Nested/item.txt': 10}, r'E:\Mixed\Nested')
        self.assertEqual(report['ancestors'][0]['path'], r'E:\Mixed')
        self.assertIn('Not listed as sensitive', report['items'][0]['status'])

    def test_app_ancestor_is_explained_on_other_drive(self):
        report = self.review({'Mixed/App/bin/main.dll': 10}, r'E:\Mixed\App\bin',
                             apps=[{'name': 'Editor', 'location': r'E:\Mixed\App', 'location_verified': True}])
        self.assertIn('registered installation of Editor', report['items'][0]['role'])
        self.assertIn('uninstaller', report['items'][0]['impact'])

    def test_nested_registered_service_blocks_whole_target(self):
        report = self.review({'Mixed/App/driver.sys': 10, 'Mixed/notes.txt': 5},
                             services=([(r'E:\Mixed\App\driver.sys', 'DeviceService')], False))
        self.assertIn('DeviceService', report['target']['impact'])
        self.assertIn('coverage is incomplete', review_text(report))

    def test_all_direct_entries_reachable_in_nonoverlapping_pages(self):
        names = {f'Mixed/file{i:02}.txt': i for i in range(53)}
        offset = 0
        paths = []
        while True:
            report = self.review(names, offset=offset)
            paths.extend(row['path'] for row in report['items'])
            offset = report['next_offset']
            if offset is None:
                break
        self.assertEqual(len(paths), 53)
        self.assertEqual(len(set(paths)), 53)
        self.assertEqual(report['direct_count'], 53)

    def test_links_are_not_followed_and_hardlinks_are_not_hidden(self):
        evidence = ScanEvidence(scan({'Mixed/link/hidden.txt': 10, 'Mixed/alias.txt': 5}))
        link = evidence.inspect(r'E:\Mixed\link')
        evidence.result.records[link['frn']].attributes |= 0x400
        alias = evidence.inspect(r'E:\Mixed\alias.txt')
        evidence.result.records[alias['frn']].hardlink_to = link['frn']
        evidence.result.records[alias['frn']].link_count = 2
        args = dict(store=self.store, apps=[], services=([], True))
        report = review_contents(evidence, r'E:\Mixed', ToolRegistry._removal_assessment, **args)
        self.assertEqual(len(report['items']), 2)
        self.assertIn('hard links', next(row for row in report['items'] if row['path'].endswith('alias.txt'))['impact'])
        linked = review_contents(evidence, link['path'], ToolRegistry._removal_assessment, **args)
        self.assertFalse(linked['items'])

    def test_missing_catalog_does_not_create_it(self):
        report = self.review({'Mixed/item.txt': 10})
        self.assertFalse(Path(self.store.db_path).exists())
        self.assertFalse(report['catalog_available'])
        self.assertIn('does not establish safety', review_text(report))

    def test_catalog_bytes_and_records_unchanged(self):
        self.store.record(r'E:\Mixed', reason='Keep', source='policy')
        before = hashlib.sha256(Path(self.store.db_path).read_bytes()).digest()
        with patch.object(self.store, 'record', side_effect=AssertionError('Catalog write')), \
             patch.object(self.store, 'forget', side_effect=AssertionError('Catalog removal')):
            self.review({'Mixed/item.txt': 10})
        self.assertEqual(before, hashlib.sha256(Path(self.store.db_path).read_bytes()).digest())

    def test_stale_scan_is_not_offered_as_current_review(self):
        changes = ScanChanges()
        changes.changed.add(r'E:\Mixed\item.txt')
        changes.stale = True
        report = self.review({'Mixed/item.txt': 10}, changes=changes)
        self.assertIn('Refresh', report['error'])

    def test_development_state_and_personal_data_have_specific_impacts(self):
        report = self.review({'Mixed/.git/config': 20, 'Mixed/.venv/lib.py': 10,
                              'Mixed/save.db': 8, 'Mixed/report.pdf': 5})
        text = review_text(report)
        for expected in ('local history', 'break imports', 'saved state', 'backup'):
            self.assertIn(expected, text)

    def test_system_parent_still_lists_each_child_with_impact(self):
        report = self.review({'Windows/System32/main.dll': 10, 'Windows/notes.txt': 5},
                             r'C:\Windows', drive='C:')
        text = review_text(report)
        self.assertIn(r'C:\Windows\System32', text)
        self.assertIn(r'C:\Windows\notes.txt', text)
        self.assertEqual(len(report['items']), 2)

    def test_chat_paging_uses_same_scan_without_model_calls(self):
        assistant = DriveAssistant(scan({f'Mixed/file{i}.txt': i for i in range(30)}))
        with patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant, '_removal_summary', return_value='Review folder'), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            first = assistant._removal_report(r'E:\Mixed', contents=False)
            second = assistant.answer('show more review items')
        self.assertIn('1–24 of 30', first)
        self.assertIn('25–30 of 30', second)
        self.assertEqual(assistant.last_timings['model_calls'], 0)

    def test_native_review_tool_pages_without_granting_actions(self):
        evidence = ScanEvidence(scan({f'Mixed/item{i}.txt': i for i in range(29)}))
        tools = ToolRegistry(evidence, None)
        with patch.object(evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            first = tools.call('review_deletion', {'path': r'E:\Mixed', 'limit': 20})
            second = tools.call('review_deletion', {'path': r'E:\Mixed', 'offset': first['next_offset'], 'limit': 20})
        self.assertEqual(first['next_offset'], 20)
        self.assertEqual(len(second['items']), 9)
        self.assertIn('1–20 of 29', review_text(first))
        self.assertTrue(all(row['read_only'] and 'action' not in row for row in first['items']))

    def test_review_tool_rejects_unscanned_path_and_invalid_offset(self):
        tools = ToolRegistry(ScanEvidence(scan({'Mixed/item.txt': 10})), None)
        for arguments in ({'path': r'F:\Missing'}, {'path': r'E:\Mixed', 'offset': -1}):
            with self.assertRaises(ValueError):
                tools.call('review_deletion', arguments)

    def test_catalogued_descendant_suppresses_whole_folder_verdict(self):
        self.store.record(r'E:\Mixed\Nested\important.db', reason='Required data', source='policy')
        assistant = DriveAssistant(scan({'Mixed/Nested/important.db': 10, 'Mixed/photo.jpeg': 5}))
        with patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant, '_removal_summary', side_effect=AssertionError('Whole-folder verdict must not run')), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            text = assistant._removal_report(r'E:\Mixed', contents=False)
        self.assertIn('Keep the whole folder', text)
        self.assertIn('photo.jpeg', text)
        self.assertFalse(assistant.last_suggestions)

    def test_project_markers_explain_workflow_and_skipped_scan_is_disclosed(self):
        evidence = ScanEvidence(scan({'Mixed/pyproject.toml': 10, 'Mixed/main.py': 5}))
        evidence.result.skipped_records = 3
        report = review_contents(evidence, r'E:\Mixed', ToolRegistry._removal_assessment,
                                 store=self.store, apps=[], services=([], True))
        self.assertIn('Python project', report['target']['role'])
        self.assertIn('skipped 3 records', review_text(report))

    def test_removal_pages_rank_apps_and_skip_driver_registrations_and_packages(self):
        names = {f'Mixed/Tool{i}/run.exe': 10 + i for i in range(20)}
        names.update({'Mixed/Display/runtime.exe': 900, 'Mixed/Vendor/Extras/device.sys': 100})
        apps = [{'location': fr'E:\Mixed\Tool{i}', 'name': f'Tool{i}', 'location_verified': True,
                 'uninstall_available': True, 'uninstall_string': 'unused'} for i in range(20)]
        apps += [dict(apps[0], location=fr'E:\Mixed\{folder}', name=name) for folder, name in
                 [('Display', 'NVIDIA Graphics Driver'), ('Vendor', 'Device Utilities')]]
        assistant = DriveAssistant(scan(names))
        with patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=apps), \
             patch('sage.services.tool_registry.registered_service_images', return_value=([], True)), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            first = assistant._removal_report(r'E:\Mixed', contents=True)
            self.assertEqual(assistant.reply_actions[0]['label'], 'Show more review items')
            second = assistant.answer('show more review items')
        self.assertIn('1–16 of 20', first)
        self.assertIn('17–20 of 20', second)
        self.assertLess(first.index('**Tool19**'), first.index('**Tool18**'))
        self.assertLess(second.index('**Tool3**'), second.index('**Tool0**'))
        self.assertNotIn('**NVIDIA Graphics Driver**', first + second)
        self.assertNotIn('**Device Utilities**', first + second)

    def test_description_prompt_uses_all_retained_children_and_parent_context(self):
        names = {f'Projects/Editor/Logs/history{i}.log': i for i in range(130)}
        names.update({'Projects/Editor/Logs/Nested/config.json': 1,
                      'Projects/Editor/Logs/Nested/pyproject.toml': 1})
        result = scan(names)
        target = r'E:\Projects\Editor\Logs'
        seen = []

        def respond(payload):
            if payload['format']['required'] == ['goal']:
                data = {'goal': 'overview'}
            else:
                seen.append(payload)
                rules = payload['messages'][0]['content']
                self.assertIn('Do not discuss deleting', rules)
                self.assertIn('why this location makes sense', rules)
                evidence = json.loads(payload['messages'][-1]['content'].split('Verified evidence: ', 1)[1])
                tree = evidence['selected_items'][0]['explanation_hierarchy']
                self.assertEqual(tree['files_observed'], 132)
                self.assertEqual(tree['parent_count'], 3)
                self.assertEqual(tree['parents'][0]['path'], r'E:\Projects\Editor')
                self.assertIn(target + r'\Nested\pyproject.toml', tree['role_markers'])
                data = {'calls': None, 'description': 'This storage area likely keeps Editor activity logs with the project.'}
            return {'message': {'content': json.dumps(data)}}

        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        reply = assistant.ask(f'Why does "{target}" exist on this drive?')
        self.assertIn('keeps Editor activity logs', reply)
        self.assertEqual(assistant.last_links, [])
        self.assertEqual(len(seen), 1)

    def test_complete_hierarchy_does_not_walk_junction_children(self):
        evidence = ScanEvidence(scan({'Mixed/logs.txt': 5, 'Mixed/link/hidden.txt': 1}))
        link = evidence.inspect(r'E:\Mixed\link')
        evidence.result.records[link['frn']].attributes |= 0x400
        tree = evidence.explanation_hierarchy(r'E:\Mixed')
        self.assertEqual(tree['files_observed'], 1)
        self.assertEqual(tree['unfollowed_links'], 1)
        self.assertIn('could not be included', tree['coverage'])

    def test_old_catalog_paths_are_not_invented_as_scanned_descendants(self):
        self.store.record(r'E:\Mixed\OldApp\missing.sys', reason='Old restriction', source='service')
        report = self.review({'Mixed/report.pdf': 10})
        self.assertEqual(report['target']['sensitive_descendants'], 0)
        self.assertEqual(report['unverified_catalog_paths'], 1)
        self.assertNotIn('Contains 1 catalogued', report['target']['impact'])

    def test_reparse_ancestor_does_not_expose_nested_contents(self):
        evidence = ScanEvidence(scan({'Mixed/link/nested/file.txt': 10}))
        link = evidence.inspect(r'E:\Mixed\link')
        evidence.result.records[link['frn']].attributes |= 0x400
        report = review_contents(evidence, r'E:\Mixed\link\nested', ToolRegistry._removal_assessment,
                                 store=self.store, apps=[], services=([], True))
        self.assertIn('inside a link', report['error'])


if __name__ == '__main__':
    unittest.main()
