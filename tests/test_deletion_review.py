"""Deletion explanations must not grant safety or hide uncatalogued contents."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_removal_inventory import scan
from sage.services.deletion_review import deletion_item_text, review_contents, review_text, service_location_links
from sage.services.retrieval import ScanEvidence
from sage.services.sensitive_store import SensitiveStore
from sage.services.scan_changes import ScanChanges
from sage.services.tool_registry import ToolRegistry
from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient


class DeletionReviewTests(unittest.TestCase):
    def test_verified_removals_receive_individual_drawbacks_beyond_old_text_limit(self):
        result = scan({f'Apps/Editor{i}/main.exe': 100 for i in range(8)})
        assistant = DriveAssistant(result)
        rows = [
            {'path': fr'E:\Apps\Editor{i}', 'name': f'Editor{i}', 'verdict': 'Removable with conditions',
             'review_route': 'Uninstall it through Windows Installed apps.',
             'software_services': [{'name': f'Editor{i}Worker', 'description': 'Renders previews'}]}
            for i in range(8)
        ]
        batches = []
        suffix = ('The editor can open and change video projects, and its registered worker builds previews in the background. '
                  'After uninstalling the app, this editor and its preview feature would be unavailable. A project that '
                  'requires this editor would need another compatible editor or a reinstall. The scan did not verify where '
                  'your projects or custom settings are stored or which of those files the uninstaller preserves.')

        def respond(messages, on_token, *, response_format, max_tokens, **_options):
            items = json.loads(messages[-1]['content'])['items']
            batches.append(items)
            self.assertTrue(all(value['maxLength'] > 360 for value in response_format['properties'].values()))
            self.assertGreater(max_tokens, 400)
            return {'content': json.dumps({
                key: item['name'] + ' has a registered preview worker. ' + suffix for key, item in items.items()
            })}

        with patch.object(assistant.client, 'chat', side_effect=respond):
            descriptions = assistant.explain_suggestions(rows, impact_only=True)
        self.assertEqual([len(batch) for batch in batches], [4, 4])
        self.assertEqual(set(descriptions), {row['path'] for row in rows})
        self.assertTrue(all(len(value) > 360 for value in descriptions.values()))
        self.assertEqual(batches[1]['1']['registered_services'][0]['name'], 'Editor4Worker')

    def test_verified_methods_use_different_decision_text(self):
        row = {'path': r'E:\Apps\Editor', 'verdict': 'Removable with conditions',
               'review_route': 'Use Windows Installed apps to uninstall it.',
               'review_explanation': 'The editor will no longer be available.'}
        app = deletion_item_text(row)
        cache = deletion_item_text({
            **row, 'path': r'E:\Apps\Cache', 'contents_only': True,
            'review_route': 'Clear cached files through the app settings.',
            'review_explanation': 'Previews may take longer to load until the app rebuilds them.',
        })
        self.assertIn('You can uninstall this app', app)
        self.assertIn('The editor will no longer be available.', app)
        self.assertIn('You can remove eligible contents', cache)
        self.assertIn('Previews may take longer', cache)

    def test_app_explanation_uses_main_program_instead_of_uninstaller(self):
        path = r'C:\Program Files\Sample'
        names = {'Program Files/Sample/unins000.exe': 400,
                 'Program Files/Sample/sample.exe': 1200}
        app = {'name': 'Sample', 'location': path, 'location_verified': True,
               'uninstall_available': True, 'uninstall_string': 'fixture'}
        with patch('sage.services.deletion_review.version_info',
                   return_value={'ProductName': 'Sample', 'FileDescription': 'Disk space analyzer'}) as info:
            evidence = ScanEvidence(scan(names, drive='C:'))
            report = review_contents(evidence, r'C:\Program Files', ToolRegistry._removal_assessment,
                                     apps=[app], services=([], True), all_entries=True)
        info.assert_called_once_with(path + r'\sample.exe')
        row = report['items'][0]
        self.assertEqual(row['program_evidence']['name'], 'sample.exe')
        self.assertIn('Installed apps', row['removal_route'])

    def test_explanations_stream_for_each_valid_item_in_one_model_call(self):
        paths = [r'E:\Work\Cache', r'E:\Work\Other']
        assistant = DriveAssistant(scan({'Work/Cache/thumb.bin': 12, 'Work/Other/data.bin': 24}))
        rows = [{'path': path, 'name': 'Candidate', 'contents_only': True} for path in paths]
        seen = []

        def respond(messages, on_token, **kwargs):
            payload = json.loads(messages[-1]['content'])
            self.assertEqual(payload['items']['1']['inside'], ['thumb.bin'])
            self.assertEqual(payload['question'], 'I need offline copies')
            on_token('{"1":"This cache contains thumbnails. Offline previews may need to load again."')
            self.assertEqual(len(seen), 1)
            on_token(', "2":"Delete this folder."}')
            return {'content': ''}

        with patch.object(assistant.client, 'chat', side_effect=respond) as chat:
            result = assistant.explain_suggestions(
                rows, 'I need offline copies', on_explanation=lambda path, text: seen.append((path, text)))
        chat.assert_called_once()
        self.assertEqual(len(seen), 1)
        self.assertEqual(list(result), paths[:1])
        self.assertEqual(dict(seen), result)

    def test_unregistered_folder_explains_program_metadata_without_claiming_uninstall(self):
        path = r'C:\Program Files'
        names = {'Program Files/Unregistered/bin/worker.exe': 100}
        evidence = ScanEvidence(scan(names, drive='C:'))
        with patch('sage.services.deletion_review.version_info',
                   return_value={'FileDescription': 'Document conversion worker'}) as info:
            review = review_contents(evidence, path, ToolRegistry._removal_assessment,
                                     apps=[], services=([], True), all_entries=True)
        response = review_text(review)
        self.assertIn('Document conversion worker', response)
        self.assertIn('worker.exe', response)
        self.assertEqual(review['items'][0]['verdict'], 'Needs review')
        self.assertIsNone(review['items'][0]['removal_route'])
        info.assert_called_once()

    def test_verified_windows_purpose_is_available_when_live_routing_stalls(self):
        path = r'C:\Windows\SoftwareDistribution\Download'
        result = scan({'Windows/SoftwareDistribution/Download/update.bin': 10}, drive='C:')
        assistant = DriveAssistant(result, OllamaClient(
            transport=lambda _: (_ for _ in ()).throw(RuntimeError('Offline'))))
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}):
            reply = assistant.ask(f'What is "{path}" for?')
        self.assertIn('Windows Update stores downloaded update packages here', reply)
        self.assertNotIn('cleanup', reply.lower())
        self.assertEqual(assistant.focus, [path])

    def test_explicit_cleanup_can_answer_before_local_model_startup(self):
        result = scan({'Tools/Primary/item.dat': 10, 'Tools/Primary Archive/old.dat': 100}, drive='C:')
        assistant = DriveAssistant(result)
        assistant.scope = r'C:\Tools\Primary Archive'
        with patch.object(assistant.client, 'chat') as chat, \
             patch.object(assistant.client, 'runtime_state', return_value='Loading'), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            reply = assistant.ask(r'Help me clean "C:\Tools\Primary"')
        self.assertIn(r'C:\Tools\Primary\item.dat', reply)
        self.assertNotIn('old.dat', reply)
        self.assertEqual(assistant.last_timings['model_calls'], 0)
        chat.assert_not_called()

    def test_online_intent_handles_cleanup_wording_without_replacing_the_verified_path(self):
        path = r'E:\Work\Date'
        assistant = DriveAssistant(scan({'Work/Date/agenda.txt': 10, 'Work/Old/obsolete.txt': 20}))
        response = {'content': json.dumps({'goal': 'cleanup_inventory', 'scope': r'E:\Work\Old'})}
        with patch.object(assistant.client, 'runtime_state', return_value='Online'), \
             patch.object(assistant.client, 'chat', return_value=response) as chat, \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            reply = assistant.ask(r'Help me clean "E:\Work\Date"')
        self.assertEqual(chat.call_count, 2)
        self.assertIn(path, reply)
        self.assertNotIn('obsolete.txt', reply)

    def test_current_literal_scope_overrides_model_and_prior_scope_for_related_names(self):
        names = {
            'Program Files/Native/marker.dat': 10,
            'Program Files (x86)/Legacy/other.dat': 20,
            'Projects/Current/child.dat': 10,
            'Projects/Current Archive/old.dat': 20,
        }
        for requested, wrong, visible, hidden in (
            (r'C:\Program Files', r'C:\Program Files (x86)', 'Native', 'Legacy'),
            ('Program Files', r'C:\Program Files (x86)', 'Native', 'Legacy'),
            (r'C:\Projects\Current', r'C:\Projects\Current Archive', 'child.dat', 'old.dat'),
        ):
            with self.subTest(requested=requested):
                def transport(_):
                    return {'message': {'content': json.dumps({'goal': 'cleanup_inventory', 'scope': wrong})}}
                assistant = DriveAssistant(scan(names, drive='C:'), OllamaClient(transport=transport))
                assistant.scope = wrong
                assistant.focus = [wrong]
                with patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
                     patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
                    reply = assistant.ask(f'Help me clean {requested}')
                self.assertIn(visible, reply)
                self.assertNotIn(hidden, reply)
                self.assertEqual(assistant.last_timings['model_calls'], 2)
                self.assertIn('Review this item before deleting it.', reply)

    def test_meaningful_search_keeps_literal_folder_as_its_semantic_scope(self):
        names = {'Projects/Current/report.dat': 1, 'Projects/Current Archive/older.dat': 1}
        model = OllamaClient(transport=lambda _: {'message': {'content': json.dumps({
            'goal': 'search', 'match': 'meaning', 'query': 'budget planning',
            'scope': r'C:\Projects\Current Archive',
        })}})
        assistant = DriveAssistant(scan(names, drive='C:'), model)
        assistant._workflow = 'auto'
        plan = assistant._interpret_question(r'Find files for budget planning in "C:\Projects\Current"', (), '', 10)
        self.assertEqual(plan['lookup'], 'semantic_search')
        self.assertEqual(plan['scope'], r'C:\Projects\Current')

    def test_topic_preview_finds_folder_clues_without_crossing_scope(self):
        names = {'Projects/Current/Budget/forecast.xlsx': 10,
                 'Projects/Current/Planning/budget-notes.txt': 20,
                 'Projects/Current/holiday.jpg': 300,
                 'Projects/Current Archive/Budget/old.xlsx': 100}
        registry = ToolRegistry(ScanEvidence(scan(names, drive='E:')), None)
        result = registry.call('semantic_search', {
            'query': 'budget planning', 'scope': r'E:\Projects\Current', 'kind': 'file',
        })
        self.assertEqual([row['path'] for row in result['items']], [
            r'E:\Projects\Current\Planning\budget-notes.txt',
            r'E:\Projects\Current\Budget\forecast.xlsx',
        ])
        self.assertTrue(result['keyword_only'])
        self.assertIn('contents and relevance are unverified', result['coverage'])

        model = OllamaClient(transport=lambda _: {'message': {'content': json.dumps({
            'goal': 'search', 'match': 'meaning', 'query': 'budget planning',
            'scope': r'E:\Projects\Current',
        })}})
        assistant = DriveAssistant(scan(names, drive='E:'), model)
        assistant.tools.semantic = None
        original = assistant.ask(r'Find files for budget planning in "E:\Projects\Current"')
        self.assertIn('budget-notes.txt', original)
        with patch.object(model, 'chat', side_effect=AssertionError('Known result needs no model call')):
            reply = assistant.ask('What is the first result?')
        first = r'E:\Projects\Current\Planning\budget-notes.txt'
        self.assertIn(first, reply)
        self.assertEqual(assistant.last_links[0]['reveal_path'], first)
        self.assertEqual(assistant.reply_actions[0]['question'], f'What is "{first}" for?')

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
        self.assertNotIn('uninstaller', report['items'][0]['impact'])
        self.assertEqual(report['items'][0]['verdict'], 'Keep')

    def test_optional_service_app_requires_verified_uninstall_and_nonsensitive_dependencies(self):
        path = r'E:\Apps\Editor'
        image = path + r'\worker.exe'
        names = {'Apps/Editor/worker.exe': 100}
        app = {'name': 'Editor', 'location': path, 'location_verified': True,
               'publisher': 'Example Publisher', 'uninstall_available': True,
               'uninstall_string': 'registered uninstaller'}
        for publisher, complete, verdict in (
            ('Example Publisher', True, 'Removable with conditions'),
            ('Microsoft Corporation', True, 'Keep'),
            ('NVIDIA Corporation', True, 'Keep'),
            ('Example Publisher', False, 'Keep'),
        ):
            with self.subTest(publisher=publisher, complete=complete), patch(
                    'sage.services.deletion_review.version_info',
                    return_value={'ProductName': 'Editor', 'CompanyName': publisher}):
                report = self.review(names, path, apps=[app], services=([(image, 'EditorWorker')], complete))
                row = report['target']
                self.assertEqual(row['verdict'], verdict)
                self.assertIn('EditorWorker', row['impact'])
                if verdict == 'Keep':
                    self.assertIsNone(row['removal_route'])
                else:
                    self.assertIn('Windows Installed apps', row['removal_route'])

    def test_nested_registered_service_blocks_whole_target(self):
        report = self.review({'Mixed/App/driver.sys': 10, 'Mixed/notes.txt': 5},
                             services=([(r'E:\Mixed\App\driver.sys', 'DeviceService')], False))
        self.assertIn('DeviceService', report['target']['impact'])
        self.assertIn('coverage is incomplete', review_text(report))

    def test_verified_software_service_is_visible_but_hardware_and_personal_data_are_filtered(self):
        root = r'C:\Program Files'
        names = {'Program Files/Optional/worker.exe': 500,
                 'Program Files/Device/worker.exe': 100, 'Program Files/Device/component.sys': 50,
                 'Program Files/Personal/report.zip': 80}
        services = [(root + r'\Optional\worker.exe', 'FixtureService'),
                    (root + r'\Device\worker.exe', 'FixtureDeviceService')]
        with patch('sage.services.deletion_review.version_info',
                   return_value={'ProductName': 'Fixture App', 'CompanyName': 'Fixture Publisher'}), \
             patch('sage.services.deletion_review.personal_folders', return_value=(root + r'\Personal',)):
            report = self.review(names, root, drive='C:', services=(services, True), exclude_kept=True)
        self.assertEqual([row['path'] for row in report['items']], [root + r'\Optional'])
        row = report['items'][0]
        self.assertEqual(row['verdict'], 'Needs review')
        self.assertTrue(row['software_review'])
        self.assertIsNone(row['removal_route'])
        self.assertIn('Fixture App', row['role'])
        self.assertIn('leave the service registered', row['impact'])
        self.assertIn(root + r'\Optional\worker.exe', row['impact'])
        self.assertEqual(service_location_links(report['items']), [
            {'label': 'Show FixtureService in Explorer', 'reveal_path': root + r'\Optional\worker.exe'},
        ])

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
        self.assertIn('1–10 of 30', first)
        self.assertIn('11–20 of 30', second)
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
        names.update({'Mixed/Display/runtime.exe': 900, 'Mixed/Vendor/Extras/device.sys': 100,
                      'Mixed/Processor Graphics/helper.dll': 200})
        apps = [{'location': fr'C:\Mixed\Tool{i}', 'name': f'Tool{i}', 'location_verified': True,
                 'uninstall_available': True, 'uninstall_string': 'unused'} for i in range(20)]
        apps += [dict(apps[0], location=fr'C:\Mixed\{folder}', name=name) for folder, name in
                 [('Display', 'NVIDIA Graphics Driver'), ('Vendor', 'Device Utilities'),
                  ('Processor Graphics', 'Example Processor Graphics')]]
        assistant = DriveAssistant(scan(names, drive='C:'))
        with patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=apps), \
             patch('sage.services.tool_registry.registered_service_images', return_value=([], True)), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            first = assistant._removal_report(r'C:\Mixed', contents=True)
            self.assertEqual(assistant.reply_actions[0]['label'], 'Show more review items')
            second = assistant.answer('show more review items')
        self.assertIn('1–10 of 20', first)
        self.assertIn('11–20 of 20', second)
        self.assertLess(first.index('**Tool19**'), first.index('**Tool18**'))
        self.assertLess(second.index('**Tool3**'), second.index('**Tool0**'))
        self.assertNotIn('**NVIDIA Graphics Driver**', first + second)
        self.assertNotIn('**Device Utilities**', first + second)
        self.assertNotIn('**Example Processor Graphics**', first + second)
        self.assertIn('Contains program files such as `run.exe`', first)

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
                self.assertIn('about 70 percent of the way', rules)
                self.assertIn('actual parent_path', rules)
                self.assertIn('why this location makes sense', rules)
                evidence = json.loads(payload['messages'][-1]['content'].split('Verified evidence: ', 1)[1])
                tree = evidence['selected_items'][0]['explanation_hierarchy']
                self.assertEqual(tree['files_observed'], 132)
                self.assertEqual(tree['parent_count'], 3)
                self.assertEqual(tree['parents'][0]['path'], r'E:\Projects\Editor')
                self.assertIn(target + r'\Nested\pyproject.toml', tree['role_markers'])
                nested = next(row for row in tree['file_types'] if row['extension'] == '.toml')
                self.assertEqual(nested['parent_path'], target + r'\Nested')
                data = {'calls': None, 'description': 'This storage area likely keeps Editor activity logs with the project. '
                        'You can delete this folder to free space.'}
            return {'message': {'content': json.dumps(data)}}

        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        streamed = []
        reply = assistant.ask(f'Why does "{target}" exist on this drive?', on_token=streamed.append)
        self.assertIn('keeps Editor activity logs', reply)
        self.assertNotIn('You can delete', reply)
        self.assertNotIn('You can delete', ''.join(streamed))
        self.assertEqual(assistant.last_links, [])
        self.assertEqual(len(seen), 1)

    def test_offline_purpose_uses_scan_without_advice_or_model_wait(self):
        path = r'E:\Projects\Editor'
        assistant = DriveAssistant(scan({'Projects/Editor/pyproject.toml': 10}))
        with patch.object(assistant.client, 'runtime_state', return_value='Unloaded'), \
             patch.object(assistant.client, 'chat') as chat:
            reply = assistant.ask(f'What is "{path}" for?')
        self.assertIn('Python project', reply)
        self.assertNotIn('delete', reply.lower())
        self.assertEqual(assistant.last_links, [])
        chat.assert_not_called()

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



    def test_chat_impact_keeps_the_named_folder_for_followups(self):
        path = r'C:\Users\Ada\AppData\Local\Ollama'
        child = path + r'\models'
        plans = iter([{'goal': 'remove_item', 'subject': 'Ollama'}, {'goal': 'remove_item'}])
        prompts = []

        def respond(payload):
            if payload['format']['required'] == ['goal']:
                data = next(plans)
            else:
                prompts.append(json.loads(payload['messages'][-1]['content']))
                data = {'purpose': f'The scan found model data under `{child}`.',
                        'impact': 'If these are downloaded models, tools using them may need a new download.'}
            return {'message': {'content': json.dumps(data)}}

        result = scan({'Users/Ada/AppData/Local/Ollama/models/file.blob': 1024}, drive='C:')
        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        with patch.object(assistant, '_sensitive_store', return_value=self.store):
            first = assistant.ask('Can I delete Ollama?')
            second = assistant.ask('What would stop working if it were gone?')
        self.assertEqual([item['scan_evidence']['target']['path'] for item in prompts], [path, path])
        self.assertEqual(prompts[0]['scan_evidence']['examples'][0]['path'], child)
        for reply in (first, second):
            self.assertIn('may need a new download', reply)
            self.assertIn('Review this item before deleting it', reply)
            self.assertNotIn('Contents and deletion impact review', reply)
        self.assertEqual(assistant.focus, [path])
        self.assertEqual(assistant.reply_actions[0]['label'], 'Show deletion details')
        self.assertIn('Contents and deletion impact review', assistant.ask('show deletion details'))
        self.assertEqual(assistant.last_timings['model_calls'], 0)

    def test_protected_items_receive_ai_explanations_without_changing_verdicts(self):
        cases = (
            (r'C:\Users\Ada\AppData\Local\Temp',
             {'Users/Ada/AppData/Local/Temp/work.tmp': 1024,
              'Users/Ada/AppData/Local/Temp/.env': 32},
             'descendant', 'Temporary working files may be needed by an unfinished task.'),
            (r'C:\Windows\System32\kernel32.dll',
             {'Windows/System32/kernel32.dll': 1024},
             None, 'Windows programs depend on core system libraries.'),
        )
        for path, names, hint, prose in cases:
            with self.subTest(path=path):
                prompts = []
                def respond(payload):
                    if payload['format']['required'] == ['goal']:
                        data = {'goal': 'remove_item', 'subject': path}
                    else:
                        prompts.append(json.loads(payload['messages'][-1]['content']))
                        data = {'purpose': prose,
                                'impact': 'The supplied scan does not establish the current use of each file.'}
                    return {'message': {'content': json.dumps(data)}}
                assistant = DriveAssistant(scan(names, drive='C:'), OllamaClient(transport=respond))
                with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}), \
                     patch.object(assistant, '_sensitive_store', return_value=self.store), \
                     patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
                     patch('sage.services.deletion_review.registered_service_images', return_value=([], True)), \
                     patch('sage.services.deletion_review.wrp_file_probe', return_value=lambda path: False):
                    reply = assistant.ask(f'Can I remove "{path}"?')
                    self.assertEqual(len(prompts), 1)
                    evidence = prompts[0]['scan_evidence']['target']
                    self.assertEqual(evidence['path'], path)
                    self.assertEqual(evidence['verdict'], 'Keep')
                    self.assertEqual(evidence.get('credential_name_evidence'), hint)
                    self.assertIn('You should not delete this item', reply)
                    self.assertIn(prose, reply)
                    self.assertFalse(assistant.last_suggestions)
                    self.assertIsNone(assistant.confirm_removable(path))

    def test_unavailable_or_unsafe_ai_falls_back_to_name_evidence_not_account_loss(self):
        path = r'C:\Users\Ada\AppData\Local\Temp'
        result = scan({'Users/Ada/AppData/Local/Temp/work.tmp': 1024,
                       'Users/Ada/AppData/Local/Temp/.env': 32}, drive='C:')
        def respond(payload):
            if payload['format']['required'] == ['goal']:
                data = {'goal': 'remove_item', 'subject': path}
            else:
                data = {'purpose': 'Working files.', 'impact': 'You can safely delete this folder.'}
            return {'message': {'content': json.dumps(data)}}
        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}), \
             patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)), \
             patch('sage.services.deletion_review.wrp_file_probe', return_value=lambda path: False):
            reply = assistant.ask(f'Can I remove "{path}"?')
            self.assertIn('You should not delete this item', reply)
            self.assertIn('match credential or configuration patterns', reply)
            self.assertIn('did not verify active credentials', reply)
            self.assertNotIn('safely delete', reply)
            self.assertFalse(assistant.last_suggestions)

    def test_drive_cleanup_only_lists_reviewable_files(self):
        def respond(payload):
            self.assertEqual(payload['format']['required'], ['goal'])
            data = {'goal': 'cleanup_inventory', 'scope': 'C drive', 'investigate': True}
            return {'message': {'content': json.dumps(data)}}

        result = scan({'Windows/System32/main.dll': 20, 'Users/Ada/Downloads/report.pdf': 5}, drive='C:')
        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        with patch.object(assistant, '_sensitive_store', return_value=self.store):
            reply = assistant.ask('What can I remove inside C drive and what could it affect?')
        self.assertIn('report.pdf', reply)
        self.assertIn('local copy', reply)
        self.assertNotIn('Windows', reply)
        self.assertFalse(assistant.last_suggestions)

    def test_chat_drive_root_impact_is_available_without_a_generation_call(self):
        def respond(payload):
            self.assertEqual(payload['format']['required'], ['goal'])
            return {'message': {'content': '{"goal":"remove_item","subject":"C:"}'}}

        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}):
            result = scan({'Windows/System32/main.dll': 20}, drive='C:')
            assistant = DriveAssistant(result, OllamaClient(transport=respond))
            with patch.object(assistant, '_sensitive_store', return_value=self.store):
                reply = assistant.ask('What happens if I delete the C drive itself?')
        self.assertIn('prevent Windows from starting', reply)
        self.assertEqual(assistant.last_timings['model_calls'], 1)

    def test_chat_unknown_explanation_path_falls_back_to_verified_file_impact(self):
        path = r'E:\Mixed\settings.json'

        def respond(payload):
            if payload['format']['required'] == ['goal']:
                data = {'goal': 'remove_item'}
            else:
                data = {'purpose': 'See `E:\\Other\\backup.json`.',
                        'impact': 'The backup can restore it.'}
            return {'message': {'content': json.dumps(data)}}

        result = scan({'Mixed/settings.json': 4, 'Other/backup.json': 2})
        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        with patch.object(assistant, '_sensitive_store', return_value=self.store):
            reply = assistant.ask(f'What happens if I delete "{path}"?')
        self.assertIn('lose settings or data', reply)
        self.assertNotIn('backup.json', reply)

    def test_vendor_container_reviews_optional_app_and_driver_independently(self):
        vendor = r'C:\Program Files (x86)\NVIDIA Corporation'
        apps = [
            {'name': name, 'location': vendor + '\\' + child, 'location_verified': True,
             'uninstall_available': True, 'uninstall_string': 'test'}
            for name, child in [('Vendor Control Center', 'Control Center'), ('Vendor Driver', 'Device Driver')]
        ]
        names = {'Program Files (x86)/NVIDIA Corporation/Control Center/control.exe': 30,
                 'Program Files (x86)/NVIDIA Corporation/Device Driver/device.sys': 20}
        report = self.review(names, vendor, drive='C:', apps=apps)
        self.assertEqual(report['target']['verdict'], 'Keep')
        by_path = {row['path']: row for row in report['items']}
        optional = by_path[vendor + r'\Control Center']
        driver = by_path[vendor + r'\Device Driver']
        self.assertEqual(optional['verdict'], 'Removable with conditions')
        self.assertIn('Installed apps', optional['removal_route'])
        self.assertIn('may stop working', optional['impact'])
        self.assertEqual(driver['verdict'], 'Keep')
        self.assertIsNone(driver['removal_route'])

        tools = ToolRegistry(ScanEvidence(scan(names, drive='C:')), None)
        with patch('sage.services.tool_registry.registered_service_images', return_value=([], True)):
            options = tools._optional_applications(vendor, None, applications=apps)
        self.assertEqual([option['name'] for option in options], ['Vendor Control Center'])
        self.assertFalse(tools._uninstall_actions)

    def test_graphics_suite_root_is_not_a_cleanup_candidate_even_when_registered(self):
        root = r'C:\ProgramData\Packages\NVIDIA App'
        cache = root + r'\Downloads'
        names = {'ProgramData/Packages/NVIDIA App/Downloads/archive.zip': 40,
                 'ProgramData/Packages/NVIDIA App/notes.txt': 10,
                 'Users/Ada/Documents/NVIDIA App/notes.txt': 20}
        app = {'name': 'NVIDIA App', 'location': root, 'location_verified': True,
               'uninstall_available': True, 'uninstall_string': 'fixture'}
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows', 'ProgramData': r'C:\ProgramData'}):
            for apps in ([app], []):
                report = self.review(names, r'C:\ProgramData', drive='C:', apps=apps, shortlist=True,
                                     all_entries=True, include_ranked=True)
                paths = {row['path'] for row in report['directory_reviews'] + report['ranked_cleanup']}
                self.assertNotIn(root, paths)
                self.assertNotIn(r'C:\ProgramData\Packages', paths)
                self.assertIn(cache, paths)
            specific = self.review(names, root, drive='C:', apps=[app])
            self.assertEqual(specific['target']['verdict'], 'Keep')
            self.assertFalse(specific['target']['app_review'])
            self.assertNotEqual(ToolRegistry._removal_assessment(
                r'C:\Users\Ada\Documents\NVIDIA App')['category'], 'container_review_children')

    def test_shared_install_root_and_registered_service_do_not_offer_uninstall(self):
        path = r'E:\Mixed\Editor'
        install = {'location': path, 'location_verified': True, 'uninstall_available': True,
                   'uninstall_string': 'test'}
        apps = [{**install, 'name': name} for name in ('Editor', 'Add-on')]
        names = {'Mixed/Editor/editor.exe': 20}
        shared = self.review(names, path, apps=apps)
        self.assertEqual(shared['target']['verdict'], 'Keep')
        self.assertIsNone(shared['target']['removal_route'])
        service = self.review(names, path, apps=apps[:1], services=([(path + r'\editor.exe', 'EditorSvc')], True))
        self.assertEqual(service['target']['verdict'], 'Keep')
        self.assertIn('EditorSvc', service['target']['impact'])

    def test_review_distinguishes_launcher_game_from_an_unverified_folder(self):
        path = r'E:\Games\steamapps\common\Racer'
        names = {'Games/steamapps/common/Racer/game.exe': 30}
        self.assertEqual(self.review(names, path)['target']['verdict'], 'Needs review')
        names['Games/steamapps/appmanifest_123.acf'] = 1
        game = self.review(names, path)['target']
        self.assertEqual(game['verdict'], 'Keep')
        self.assertIsNone(game['removal_route'])
        game = self.review(names, path.replace('E:', 'C:', 1), drive='C:')['target']
        self.assertEqual(game['verdict'], 'Removable with conditions')
        self.assertIn('If Steam lists this exact game', game['removal_route'])
        self.assertIn('Check local saves and mods', game['impact'])

    def test_windows_cleanup_and_cloud_files_get_different_verdicts(self):
        names = {'Windows/Temp/cache.tmp': 10, 'Windows/System32/main.dll': 20,
                 'Users/Ada/OneDrive/Downloads/archive.zip': 50, 'Users/Ada/Downloads/setup.msi': 40}
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}):
            expected = [
                (r'C:\Windows\Temp', 'Removable with conditions', 'Temporary files'),
                (r'C:\Windows\System32', 'Keep', None),
                (r'C:\Users\Ada\OneDrive\Downloads\archive.zip', 'Needs review', None),
                (r'C:\Users\Ada\Downloads\setup.msi', 'Needs review', None),
            ]
            for path, verdict, route in expected:
                with self.subTest(path=path):
                    row = self.review(names, path, drive='C:')['target']
                    self.assertEqual(row['verdict'], verdict)
                    if route:
                        self.assertIn(route, row['removal_route'])
                    else:
                        self.assertIsNone(row['removal_route'])

    def test_app_managed_downloads_and_private_profile_get_separate_verdicts(self):
        names = {
            'Users/Ada/.ollama/models/blobs/data': 10,
            'Users/Ada/AppData/Local/Google/Chrome/User Data/Default/Cache/data': 8,
            'Users/Ada/AppData/Roaming/Mozilla/Firefox/Profiles/default/logins.json': 3,
            'Users/Ada/.ssh/id_ed25519': 1,
        }
        for path, verdict, detail in (
            (r'E:\Users\Ada\.ollama\models', 'Removable with conditions', 'installed model list'),
            (r'E:\Users\Ada\AppData\Local\Google\Chrome\User Data\Default\Cache',
             'Removable with conditions', 'browser settings'),
            (r'E:\Users\Ada\AppData\Roaming\Mozilla\Firefox\Profiles\default\logins.json',
             'Keep', 'saved Firefox passwords'),
            (r'E:\Users\Ada\.ssh\id_ed25519', 'Keep', 'lose access'),
        ):
            with self.subTest(path=path):
                row = self.review(names, path)['target']
                self.assertEqual(row['verdict'], verdict)
                self.assertIn(detail, row['impact'] + (row['removal_route'] or ''))

    def test_ranked_drive_pages_merge_review_entries_and_deep_routes(self):
        names = {'Windows/SoftwareDistribution/Download/payload.bin': 1000,
                 'Users/Ada/.ollama/models/blobs/model': 1500}
        names.update({f'Apps/Tool{i}/app.exe': 300 - i for i in range(11)})
        apps = [{'name': f'Tool{i}', 'location': fr'C:\Apps\Tool{i}', 'location_verified': True,
                 'uninstall_available': True, 'uninstall_string': 'fixture'} for i in range(11)]
        def unavailable(_):
            raise RuntimeError('Controlled model failure')

        assistant = DriveAssistant(scan(names, drive='C:'), OllamaClient(transport=unavailable))
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}), \
             patch.object(assistant.evidence, '_installed_applications', return_value=apps), \
             patch('sage.platform.windows.drives.get_disk_space', return_value=(100000, 20000, 80000)), \
             patch('sage.services.tool_registry.registered_service_images', return_value=([], True)), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            first = assistant.ask('Assess the scanned drive', workflow='assess')
            self.assertIn('1–10 of 14', first)
            self.assertEqual(first.count('Verified findings for'), 1)
            self.assertEqual(assistant.last_timings['model_calls'], 0)
            self.assertIn(r'C:\Users\Ada\.ollama\models', first)
            self.assertIn('Windows Update stores downloaded update packages', first)
            self.assertNotIn('Direct entries reviewed', first)
            self.assertEqual(assistant.reply_actions[0]['label'], 'Show more')
            self.assertNotIn('Show folder review', [action['label'] for action in assistant.reply_actions])
            cleanup = first.split('**Cleanup review by disk space', 1)[1]
            self.assertLess(cleanup.index('**Needs review.**'), cleanup.index(r'C:\Users\Ada\.ollama\models'))
            self.assertNotIn('`C:\\Windows`', cleanup)
            second = assistant.ask('show more cleanup candidates')
            self.assertIn('11–14 of 14', second)
            self.assertNotIn(r'C:\Users\Ada\.ollama\models', second)
            self.assertEqual(assistant.reply_actions, [
                {'label': 'Explain findings with AI', 'question': 'show AI assessment explanation'},
            ])
            self.assertEqual(assistant.last_timings['model_calls'], 0)

    def test_assessment_explanation_uses_only_ranked_options_from_saved_findings(self):
        target = r'C:\Windows\SoftwareDistribution\Download'
        evidence = []

        def respond(payload):
            data = json.loads(payload['messages'][-1]['content'])
            evidence.append(data)
            return {'message': {'content': json.dumps({
                'purposes': (['Windows Update stores downloaded packages here before it installs them.']
                             if len(evidence) == 1 else ['Deleting the entire folder is safe.']),
            })}}

        assistant = DriveAssistant(scan({'Windows/SoftwareDistribution/Download/update.bin': 1000}, drive='C:'),
                                   OllamaClient(transport=respond))
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.platform.windows.drives.get_disk_space', return_value=(100000, 20000, 80000)), \
             patch('sage.services.tool_registry.registered_service_images', return_value=([], True)), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            offline = assistant.ask('Assess the scanned drive', workflow='assess')
            self.assertIn(target, offline)
            self.assertFalse(evidence)
            with patch.object(assistant.tools, 'drive_assessment', side_effect=AssertionError('repeated assessment')):
                answer = assistant.ask('show AI assessment explanation')
                streamed = []
                rejected = assistant.ask('show AI assessment explanation', on_token=streamed.append)
        self.assertIn('before it installs them', answer)
        self.assertIn('download update files again', answer)
        self.assertNotIn('Verified findings for', answer)
        self.assertEqual(assistant.last_timings['model_calls'], 1)
        self.assertNotIn('Deleting the entire folder', rejected + ''.join(streamed))
        self.assertIn('download update files again', rejected)
        rows = evidence[0]
        self.assertEqual([row['path'] for row in rows], [target])
        self.assertTrue(rows[0]['impact'])

    def test_protected_target_uses_verified_purpose_and_impact(self):
        path = r'C:\Windows\System32\config\SYSTEM'
        self.store.record(path, reason='Required Windows system settings', source='policy')

        def respond(payload):
            if payload['format']['required'] != ['goal']:
                raise RuntimeError('Use the verified fallback in this test.')
            return {'message': {'content': '{"goal":"remove_item","subject":"path:1"}'}}

        assistant = DriveAssistant(scan({'Windows/System32/config/SYSTEM': 100}, drive='C:'),
                                   OllamaClient(transport=respond))
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}), \
             patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            reply = assistant.ask(f'Can I remove "{path}"?')
        self.assertIn('You should not delete this item.', reply)
        self.assertIn('registry file', reply)
        self.assertFalse(assistant.last_suggestions)

    def test_conversational_cleanup_binds_ranked_and_explicit_items(self):
        cache = r'C:\Users\Ada\AppData\Local\Google\Chrome\User Data\Profile 2\Cache'
        result = scan({'$BadClus': 10_000, 'Windows/SoftwareDistribution/Download/update.bin': 1000,
                       'Users/Ada/AppData/Local/Google/Chrome/User Data/Profile 2/Cache/data': 100}, drive='C:')
        plans = iter([{'goal': 'rank_space'}, {'goal': 'rank_space', 'scope': 'D:', 'options': {'kind': 'folder'}},
                      {'goal': 'remove_item', 'subject': 'cleanup:largest'},
                      {'goal': 'remove_item', 'subject': 'path:1'}, {'goal': 'remove_item'}])

        def respond(payload):
            if payload['format']['required'] != ['goal']:
                raise RuntimeError('Use the verified fallback in this test.')
            return {'message': {'content': json.dumps(next(plans))}}

        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}), \
             patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.platform.windows.drives.get_disk_space', return_value=(100000, 20000, 80000)), \
             patch('sage.services.tool_registry.registered_service_images', return_value=([], True)), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            ranking = assistant.ask('What’s taking up the most space on my C: drive?')
            self.assertIn('Largest items directly inside', ranking)
            self.assertNotIn('$BadClus', ranking)
            self.assertIn('Scan D:', assistant.ask('Which folders use the most space on D: drive?'))
            assistant.ask('Assess this drive', workflow='assess')
            report = assistant._contents_review[2]
            expected = report['removal_options'][0]['path']
            self.assertEqual(assistant._numbered_results[1], expected)
            reply = assistant.ask('What would break if I removed the largest item you suggested?')
            self.assertIn(expected, reply)
            self.assertEqual(assistant.focus, [expected])
            first = assistant.ask(f'Is {cache} removable?')
            followup = assistant.ask('Can I delete that same folder?')
            for reply in (first, followup):
                self.assertIn(cache, reply)
                self.assertIn('Keep the folder itself', reply)
                self.assertIn('Cached images and files', reply)

    def test_ambiguous_removal_offers_only_visible_choices(self):
        result = scan({f'Apps/App{index}/Cache/data': 10 for index in range(12)}, drive='C:')
        plans = iter([{'goal': 'remove_item', 'subject': 'Cache'}, {'goal': 'remove_item'}])
        def respond(_):
            return {'message': {'content': json.dumps(next(plans))}}
        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        reply = assistant.ask('Is the Cache folder on C: safe to remove?')
        self.assertIn('Showing 8 of 12 matches', reply)
        self.assertEqual(len(assistant.reply_actions), 8)
        self.assertIn('Give me the folder or file', assistant.ask('Can I delete that same folder?'))

    def test_largest_review_only_folder_is_not_presented_as_removable(self):
        path = r'C:\ProgramData\Example'
        result = scan({'ProgramData/Example/settings.json': 100, 'ProgramData/Other/data': 20}, drive='C:')
        def respond(payload):
            if payload['format']['required'] != ['goal']:
                raise RuntimeError('Use the verified fallback in this test.')
            context = json.loads(payload['messages'][-1]['content'].split('\nCurrent request: ', 1)[0])
            last = context.get('ranked_cleanup_reference')
            if last:
                self.assertEqual(last['path'], path)
                self.assertTrue(last['needs_review'])
            data = ({'goal': 'remove_item', 'subject': last['ref']} if last else
                    {'goal': 'cleanup_inventory', 'scope': r'C:\ProgramData'})
            return {'message': {'content': json.dumps(data)}}
        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        with patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.tool_registry.registered_service_images', return_value=([], True)), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            assistant.ask(r'What can I clean up inside C:\ProgramData?')
            reply = assistant.ask('What would break if I removed the largest item you suggested?')
        self.assertIn(path, reply)
        self.assertIn('no verified removal option', reply)
        self.assertEqual(assistant.last_timings['model_calls'], 1)

    def test_cleanup_pages_eight_items_and_excludes_protected_entries(self):
        scope = r'E:\Projects'
        names = {f'Projects/Work{i:02d}/data.txt': 500 - i for i in range(21)}
        names.update({'Projects/Catalogued/needed.dat': 1000,
                      'Projects/ServiceOwner/worker.exe': 900})
        service = (scope + r'\ServiceOwner\worker.exe', 'FixtureService')
        self.store.record(scope + r'\Catalogued\needed.dat', reason='Required data', source='policy')
        batches = []

        def respond(payload):
            if payload['format']['required'] == ['goal']:
                data = {'goal': 'cleanup_inventory'}
            else:
                items = json.loads(payload['messages'][-1]['content'])['items']
                batches.append(items)
                data = {key: 'FixtureService could stop running.' if 'ServiceOwner' in item['path']
                        else 'The files in this folder could be lost.' for key, item in items.items()}
            return {'message': {'content': json.dumps(data)}}

        assistant = DriveAssistant(scan(names, drive='E:'), OllamaClient(transport=respond))
        with patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([service], True)):
            first = assistant.ask(fr'What can I delete in "{scope}"?')
            self.assertRegex(first, r'1[–-]8 of 21')
            self.assertNotIn('FixtureService', first)
            self.assertNotIn('Catalogued', first)
            self.assertIn('Review this item before deleting it.', first)
            self.assertNotIn('Work08', first)
            self.assertEqual(assistant.reply_actions[0]['label'], 'View more')
            second = assistant.ask('show more deletion items')
            third = assistant.ask('show more deletion items')
        self.assertRegex(second, r'9[–-]16 of 21')
        self.assertRegex(third, r'17[–-]21 of 21')
        self.assertNotIn('Work05', second)
        self.assertEqual([len(batch) for batch in batches], [8, 8, 5])
        self.assertEqual(assistant.reply_actions, [])

    def test_cleanup_shows_deep_app_under_sensitive_parent_and_excludes_driver(self):
        scope = r'C:\Program Files'
        app = scope + r'\Suite\Optional Tool'
        driver = scope + r'\Suite\Hardware Worker'
        apps = [{'name': name, 'location': path, 'location_verified': True, 'uninstall_available': True,
                 'uninstall_string': 'fixture', 'publisher': 'Example Vendor'}
                for name, path in [('Optional Tool', app), ('Hardware Worker', driver)]]
        services = [(app + r'\helper.exe', 'PreviewWorker', 0x10),
                    (driver + r'\helper.exe', 'OtherWorker', 0x1)]
        assistant = DriveAssistant(scan({'Program Files/Suite/Optional Tool/helper.exe': 100,
                                         'Program Files/Suite/Hardware Worker/helper.exe': 1000}, drive='C:'))
        self.store.record(scope, reason='Protect the parent folder', source='fixture')
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}), \
             patch.object(assistant.client, 'runtime_state', return_value='Offline'), \
             patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=apps), \
             patch('sage.services.deletion_review.registered_service_images', return_value=(services, True)), \
             patch('sage.services.deletion_review.version_info', return_value={
                 'ProductName': 'Optional Tool', 'CompanyName': 'Example Vendor'}):
            reply = assistant.ask(fr'What can I delete inside "{scope}"?')
        self.assertIn(app, reply)
        self.assertNotIn(driver, reply)
        self.assertEqual([(row.path, row.action) for row in assistant.last_suggestions], [(app, 'review_app')])

    def test_ranked_cleanup_discovers_unregistered_service_and_projects_not_hardware(self):
        from sage.platform.windows.hardware import HardwareSnapshot

        scope = r'C:\ProgramData'
        service_folder = scope + r'\Mixed\Optional'
        hardware_folder = scope + r'\Mixed\Device'
        project = scope + r'\Mixed\Project'
        driver_folder = scope + r'\Mixed\Driver'
        device_image = hardware_folder + r'\helper.exe'
        services = [(service_folder + r'\worker.exe', 'FixtureUpdater', 0x10),
                    (device_image, 'FixtureHardware', 0x10),
                    (driver_folder + r'\bootstrap.exe', 'FixtureDriver', 1)]
        hardware = HardwareSnapshot(
            {device_image.casefold(): (device_image, 'FixtureHardware', 'fixture device', 'device service')},
            (device_image.casefold(),), True)
        assistant = DriveAssistant(scan({
            'ProgramData/Mixed/Optional/worker.exe': 800,
            'ProgramData/Mixed/Device/helper.exe': 2000,
            'ProgramData/Mixed/Driver/bootstrap.exe': 3000,
            'ProgramData/Mixed/Project/assets/work.dat': 600,
            'ProgramData/Mixed/Project/pyproject.toml': 20,
            'ProgramData/Mixed/Secret/run/needed.dat': 4000,
        }, drive='C:'))
        self.store.record(scope, reason='Review children separately', source='fixture')
        self.store.record(scope + r'\Mixed\Secret\run\needed.dat', reason='Required data', source='fixture')
        with patch.object(assistant.client, 'runtime_state', return_value='Offline'), \
             patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=(services, True)), \
             patch('sage.services.deletion_review.hardware_snapshot', return_value=hardware), \
             patch('sage.services.deletion_review.version_info', return_value={
                 'ProductName': 'Example Tool', 'CompanyName': 'Fixture Publisher',
                 'FileDescription': 'Checks for updates'}):
            reply = assistant.ask(fr'What can I delete inside "{scope}"?')
        self.assertIn(service_folder, reply)
        self.assertIn('may stop receiving updates', reply)
        self.assertIn('Review this item before deleting it', reply)
        self.assertIn(project, reply)
        self.assertLess(reply.index(service_folder), reply.index(project))
        self.assertNotIn(hardware_folder, reply)
        self.assertNotIn(driver_folder, reply)
        self.assertNotIn(scope + r'\Mixed\Secret', reply)
        self.assertNotIn(f'`{scope}\\Mixed` (', reply)
        self.assertFalse(assistant.last_suggestions)

    def test_mixed_c_tree_shows_whole_reviewable_branches_and_streams_after_listing(self):
        scope = r'C:\Projects'
        kept = scope + r'\Mixed\Nested\needed.dat'
        whole = scope + r'\Mixed\OpenProject'
        self.store.record(kept, reason='Required data', source='fixture')
        events = []

        def respond(payload):
            required = payload['format']['required']
            if required == ['goal']:
                data = {'goal': 'cleanup_inventory'}
            else:
                assert events[0][0] == 'list'
                items = json.loads(payload['messages'][-1]['content'])['items']
                self.assertEqual([item['path'] for item in items.values()], [whole])
                data = {key: 'You could lose your local project files.' for key in items}
            return {'message': {'content': json.dumps(data)}}

        result = scan({'Projects/Mixed/Nested/needed.dat': 500,
                       'Projects/Mixed/OpenProject/pyproject.toml': 10,
                       'Projects/Mixed/OpenProject/assets/image.png': 200}, drive='C:')
        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        with patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            reply = assistant.ask(fr'What can I delete inside "{scope}"?',
                                  on_token=lambda text: events.append(('list', text)),
                                  on_reset=lambda: events.append(('reset', '')),
                                  on_status=lambda text: events.append(('ai', text)) if text.startswith(('Local AI', 'AI explanations')) else None)
        self.assertEqual([row['path'] for row in assistant.listed], [whole])
        self.assertNotIn('needed.dat', reply)
        self.assertNotIn(f'`{scope}\\Mixed` (', reply)
        self.assertIn('Review before removal', reply)
        self.assertIn('could lose your local project files', reply)
        self.assertFalse(assistant.last_suggestions)
        self.assertNotIn('could lose your local project files', events[0][1])
        statuses = [text for kind, text in events if kind == 'ai']
        self.assertIn('0 of 1 ready', statuses[0])
        self.assertIn('1 of 1', statuses[-1])

    def test_cleanup_shortlist_includes_app_data_and_splits_protected_subtrees(self):
        scope = r'C:\Users'
        profile = scope + r'\Ada\AppData\Local'
        database_app = profile + r'\LocalSearch'
        project = profile + r'\Mixed\Work'
        keep = profile + r'\Mixed\Deep\Critical\bound.dat'
        optional = profile + r'\Programs\Optional'
        services = [(keep, 'FixtureDriver', 1),
                    (optional + r'\helper.exe', 'OptionalUpdater', 16)]
        assistant = DriveAssistant(scan({
            'Users/Ada/AppData/Local/LocalSearch/index.sqlite3': 2400,
            'Users/Ada/AppData/Local/LocalSearch/state/extra.sqlite3': 400,
            'Users/Ada/AppData/Local/Mixed/Work/pyproject.toml': 2,
            'Users/Ada/AppData/Local/Mixed/Work/assets/example.bin': 189,
            'Users/Ada/AppData/Local/Mixed/Deep/Critical/bound.dat': 5500,
            'Users/Ada/AppData/Local/Mixed/Deep/other.bin': 350,
            'Users/Ada/AppData/Local/Mixed/Deep/ServiceState/service.db': 6200,
            'Users/Ada/AppData/Local/Programs/Optional/helper.exe': 480,
            'Users/Ada/AppData/Local/Programs/Optional/tools/driver.js': 20,
        }, drive='C:'))
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}), \
             patch.object(assistant.client, 'runtime_state', return_value='Offline'), \
             patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=(services, True)), \
             patch('sage.services.deletion_review.windows_service_data_paths',
                   return_value=(profile + r'\Mixed\Deep\ServiceState',)), \
             patch('sage.services.deletion_review.version_info', return_value={}):
            reply = assistant.ask(fr'What can be removed from "{scope}"?')
        paths = [row['path'] for row in assistant.listed]
        self.assertEqual(paths, [database_app, optional, profile + r'\Mixed\Deep\other.bin', project])
        self.assertEqual(len(paths), len(set(paths)))
        self.assertIn('Review this item before deleting it.', reply)
        self.assertNotIn(keep, reply)
        self.assertNotIn("ServiceState", reply)
        self.assertFalse(assistant.last_suggestions)

    def test_cleanup_shortlist_omits_windows_service_data_and_its_parents(self):
        assistant = DriveAssistant(scan({
            'ProgramData/Microsoft/Search/Data/state.edb': 4000,
            'ProgramData/Microsoft/Windows/AppRepository/apps.db': 3000,
            'ProgramData/Microsoft/Windows Defender/Scans/state.db': 2000,
            'ProgramData/OptionalTool/settings.json': 100,
        }, drive='C:'))
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows', 'ProgramData': r'C:\ProgramData'}), \
             patch.object(assistant.client, 'runtime_state', return_value='Offline'), \
             patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)), \
             patch('sage.services.deletion_review.windows_service_data_paths',
                   return_value=(r'C:\ProgramData\Microsoft\Search\Data',)):
            reply = assistant.ask(r'What can be removed from C:\ProgramData?')
        self.assertEqual([row['path'] for row in assistant.listed], [r'C:\ProgramData\OptionalTool'])
        self.assertNotIn(r'C:\ProgramData\Microsoft', reply)
        self.assertFalse(assistant.last_suggestions)

    def test_scoped_chat_offers_only_verified_browser_cache_for_direct_clearing(self):
        scope = r'C:\Users\Ada\AppData\Local'
        cache = scope + r'\Google\Chrome\User Data\Default\Cache'
        tiny_cache = scope + r'\go-build'
        unsafe_cache = scope + r'\Google\Chrome\User Data\Other\Cache'
        possible_cache = scope + r'\ExampleEditor\Shared\Cache'
        assistant = DriveAssistant(scan({
            'Users/Ada/AppData/Local/Google/Chrome/User Data/Default/Cache/data_0': 50 * 1024**2,
            'Users/Ada/AppData/Local/go-build/compiled': 512,
            'Users/Ada/AppData/Local/ExampleEditor/Shared/Cache/data.bin': 75000,
            'Users/Ada/AppData/Local/Google/Chrome/User Data/Other/Cache/login data': 75 * 1024**2,
        }, drive='C:'))
        from dataclasses import replace

        guid = '\\\\?\\volume{99999999-9999-9999-9999-999999999999}\\'
        assistant.result.volume = replace(assistant.result.volume, volume_guid=guid)
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}), \
             patch('sage.platform.windows.volume_identity.volume_guid', return_value=guid), \
             patch('sage.services.sensitive_store.volume_guid', return_value=guid), \
             patch('sage.services.sensitive_store.volume_mount_point', return_value='C:\\'), \
             patch('sage.services.deletion_review.wrp_file_probe', return_value=lambda path: False), \
             patch.object(assistant.client, 'runtime_state', return_value='Offline'), \
             patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.platform.windows.delete_access.registered_service_images', return_value=([], True)), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)):
            reply = assistant.ask(fr'What can I delete inside "{scope}"?')
            self.assertIn(cache, reply)
            self.assertIn('permanently clear the cache contents', reply)
            self.assertNotIn(unsafe_cache, reply)
            self.assertEqual([item.path for item in assistant.last_suggestions], [cache])
            self.assertIsNotNone(assistant.confirm_removable(cache))
            scan_actions = assistant.scan_cache_options()
            self.assertEqual([row.path for row in scan_actions if row.action == 'delete'], [cache, tiny_cache])
            self.assertIsNotNone(assistant.confirm_removable(tiny_cache))
            self.assertNotIn(unsafe_cache, [row.path for row in scan_actions])
            self.assertEqual([row.action for row in scan_actions if row.path == possible_cache], ['review_cache'])
            self.assertIsNone(assistant.confirm_removable(possible_cache))
            self.store.record(cache + r'\data_0', reason='Required data', source='fixture')
            self.assertIsNone(assistant.confirm_removable(cache))

    def test_semantic_removal_request_uses_verified_file_verdicts(self):
        path = r'E:\Work\Budget\forecast.xlsx'
        credential = r'E:\Work\Budget\.env'
        result = scan({'Work/Budget/forecast.xlsx': 40, 'Work/Budget/.env': 20})
        def respond(payload):
            if payload['format']['required'] == ['goal']:
                data = {'goal': 'search', 'match': 'meaning', 'query': 'budget',
                        'scope': r'E:\Work', 'review_removal': True}
            else:
                data = {'1': 'This may be the only copy of a budget forecast.',
                        '2': 'Deleting stored settings may break a connection.'}
            return {'message': {'content': json.dumps(data)}}
        assistant = DriveAssistant(result, OllamaClient(transport=respond))
        assistant.tools.semantic = None
        with patch.object(assistant, '_sensitive_store', return_value=self.store):
            reply = assistant.ask('Find files related to budgeting in Work and tell me which I could remove.')
        self.assertIn(path, reply)
        self.assertIn(credential, reply)
        self.assertIn('You should not delete this item.', reply)
        self.assertIn('only copy of a budget forecast', reply)

    def test_cached_candidates_use_updated_sizes_and_protection(self):
        normal = r'C:\Users\Ada\.ollama\models'
        linked = r'C:\Users\Other'
        evidence = ScanEvidence(scan({
            'Users/Ada/.ollama/models/blobs/model': 1000,
            'Users/Other/.ollama/models/blobs/model': 2000,
        }, drive='C:'))
        evidence.result.records[evidence.inspect(linked)['frn']].attributes |= 0x400
        evidence.result.sizes_complete = False
        def ranked():
            return review_contents(evidence, 'C:\\', ToolRegistry._removal_assessment,
                                   store=self.store, apps=[], services=([], True),
                                   include_ranked=True)['ranked_cleanup']

        self.assertEqual([(row['path'], row['allocated']) for row in ranked()], [(normal, None)])
        locations = evidence.cleanup_route_locations
        evidence.result.sizes_complete = True
        self.assertEqual([(row['path'], row['allocated']) for row in ranked()], [(normal, 1000)])
        self.store.record(normal, reason='Required by this workstation', source='policy')
        self.assertEqual(ranked(), [])
        self.assertIs(evidence.cleanup_route_locations, locations)

    def test_ranked_inventory_cannot_restore_catalog_protected_legacy_candidate(self):
        cache = r'C:\Users\Ada\AppData\Local\Google\Chrome\User Data\Default\Cache'
        records = {
            'Users/Ada/AppData/Local/Google/Chrome/User Data/Default/Cache/data': 100 * 1024**2,
            'Users/Ada/AppData/Local/Google/Chrome/User Data/Profile 1/Cache/data': 50 * 1024**2,
        }
        self.store.record(cache + r'\data', reason='Required by policy', source='policy')
        assistant = DriveAssistant(scan(records, drive='C:'))
        with patch.object(assistant, '_sensitive_store', return_value=self.store), \
             patch('sage.services.sensitive_store.SensitiveStore', return_value=self.store), \
             patch('sage.platform.windows.drives.get_disk_space', return_value=(1000, 500, 500)):
            assistant._removal_report(r'C:\Users\Ada', contents=True)
            scoped = assistant._contents_review[2]
            drive = assistant.tools.drive_assessment()['evidence']['cleanup']['contents_review']
        for report in (scoped, drive):
            paths = [row['path'] for row in report['removal_options']]
            self.assertNotIn(cache, paths)
            self.assertTrue(any('Profile 1' in path for path in paths))

    def test_legacy_cleanup_excludes_candidates_below_junctions(self):
        from sage.services.cleanup import find_cleanup_suggestions

        result = scan({
            'Users/Ada/AppData/Local/Temp/junk.tmp': 100 * 1024**2,
            'Users/Ben/AppData/Local/Temp/junk.tmp': 100 * 1024**2,
        }, drive='C:')
        evidence = ScanEvidence(result)
        ancestor = evidence.inspect(r'C:\Users\Ada\AppData')
        result.records[ancestor['frn']].attributes |= 0x400
        paths = [item.path for item in find_cleanup_suggestions(result)]
        self.assertEqual(paths, [r'C:\Users\Ben\AppData\Local\Temp'])


if __name__ == '__main__':
    unittest.main()
