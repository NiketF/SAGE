"""Check that protection uses the scanned path and evidence, not just a name."""
from unittest import TestCase
from unittest.mock import patch

from sage.services.deletion_review import review_contents
from sage.services.retrieval import ScanEvidence
from sage.services.tool_registry import ToolRegistry
from test_removal_inventory import scan


class ProtectionPathTests(TestCase):
    def test_system32_namesake_is_not_an_active_windows_folder(self):
        cases = [
            ('C:', 'Windows/System32', 'Keep'),
            ('E:', 'System32', 'Needs review'),
            ('E:', 'System 32', 'Needs review'),
            ('E:', 'Windows/System32', 'Keep'),  # Conservative offline Windows layout rule.
        ]
        with patch.dict('os.environ', {'SystemRoot': r'C:\Windows'}):
            for drive, folder, verdict in cases:
                with self.subTest(drive=drive, folder=folder):
                    scope = drive + '\\' + folder.replace('/', '\\')
                    report = review_contents(
                        ScanEvidence(scan({folder + '/sample.txt': 100}, drive=drive)),
                        scope, ToolRegistry._removal_assessment, apps=[], services=([], True),
                    )
                    self.assertEqual(report['target']['path'], scope)
                    self.assertEqual(report['target']['verdict'], verdict)
                    self.assertIsNone(report['target']['removal_route'])

    def test_ranked_chat_hides_native_wrp_match_and_its_mixed_ancestors(self):
        from sage.services.conversation import DriveAssistant

        scope = r'C:\ProgramData'
        keep = scope + r'\Mixed\Nested\component.dll'
        candidate = scope + r'\Mixed\Project'
        result = scan({
            'ProgramData/Mixed/Nested/component.dll': 1700,
            'ProgramData/Mixed/Project/pyproject.toml': 100,
            'ProgramData/Mixed/Project/file.dat': 100,
        }, drive='C:')
        assistant = DriveAssistant(result)
        checked = []

        def probe(path):
            checked.append(path)
            return path == keep

        with patch.object(assistant.client, 'runtime_state', return_value='Offline'), \
             patch.object(assistant.evidence, '_installed_applications', return_value=[]), \
             patch('sage.services.deletion_review.registered_service_images', return_value=([], True)), \
             patch('sage.services.deletion_review.wrp_file_probe', return_value=probe):
            answer = assistant.ask(fr'What can I delete in "{scope}"?')
        self.assertIn(keep, checked)
        self.assertIn(candidate, answer)
        self.assertNotIn(keep, answer)
        self.assertNotIn(scope + r'\Mixed\Nested', answer)
        self.assertNotIn(f'`{scope}\\Mixed` (', answer)
        report = assistant._contents_review[2]
        self.assertIn({'path': keep, 'source': 'wrp',
                       'reason': 'Windows Resource Protection covers this file.',
                       'volume_guid': None}, report['protection_evidence'])
        self.assertEqual(report['wrp_coverage'], {'state': 'complete', 'files_checked': 3})

    def test_wrp_probe_budget_and_reparse_children_are_not_treated_as_clearance(self):
        from sage.services.protection_review import collect_wrp

        paths = {f'Mixed/Ordinary/file{i}.dat': 30 for i in range(4)}
        paths['Mixed/Link/private.dat'] = 100
        result = scan(paths, drive='E:')
        link = next(record for record in result.records.values() if record.name == 'Link')
        link.attributes |= 0x400
        evidence = ScanEvidence(result)
        target = evidence.inspect(r'E:\Mixed')
        visited = []
        positives, covered, report = collect_wrp(
            evidence, target, [r'E:\Mixed\Link\private.dat'],
            lambda path: visited.append(path) or False, lambda: False, max_probes=2,
        )
        self.assertEqual(positives, [])
        self.assertNotIn(target['frn'], covered)
        self.assertEqual(report, {'state': 'partial', 'files_checked': 2})
        self.assertEqual(len(visited), 2)
        self.assertFalse(any('private.dat' in path for path in visited))

    def test_review_stops_when_drive_letter_no_longer_matches_scan(self):
        from dataclasses import replace

        result = scan({'Projects/work.txt': 100}, drive='E:')
        result.volume = replace(result.volume, volume_guid='fixture-volume-one')
        with patch('sage.platform.windows.volume_identity.volume_guid', return_value='fixture-volume-two'):
            answer = review_contents(ScanEvidence(result), r'E:\Projects',
                                     ToolRegistry._removal_assessment, apps=[], services=([], True))
        self.assertIn('Scan it again', answer['error'])
        self.assertNotIn('items', answer)

    def test_missing_native_result_never_grants_direct_cache_clear(self):
        from sage.services.cleanup import find_cleanup_suggestions

        folder = 'Users/A/AppData/Local/Google/Chrome/User Data/Default/Cache'
        result = scan({folder + '/cache.bin': 64 * 1024 * 1024}, drive='C:')
        path = 'C:\\' + folder.replace('/', '\\')
        candidates = find_cleanup_suggestions(result, scope=path, limit=None)
        self.assertTrue(candidates)
        report = review_contents(
            ScanEvidence(result), path, ToolRegistry._removal_assessment,
            apps=[], services=([], True), cleanup_candidates=candidates,
            wrp_probe=lambda _: None,
        )
        self.assertEqual(report['wrp_coverage']['state'], 'partial')
        self.assertFalse(report['target']['direct_cleanup'])
