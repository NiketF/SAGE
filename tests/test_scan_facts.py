import unittest

from sage.services.scan_facts import build_scan_facts
from test_removal_inventory import scan


class ScanFactsTests(unittest.TestCase):
    def test_facts_use_the_files_and_sizes_from_each_drive(self):
        work = scan({'Projects/first.pdf': 4096, 'Projects/second.pdf': 8192}, drive='C:')
        backup = scan({'Backups/photos.zip': 4 * 1024 ** 3}, drive='E:')
        work_facts = build_scan_facts(work)
        backup_facts = build_scan_facts(backup)
        self.assertIn('Did you know? 2 of your 2 PDFs are directly in Projects.', work_facts)
        self.assertIn('Largest measured ZIP file: 4.0 GB in Backups.', backup_facts)
        self.assertFalse(any('ZIP' in fact for fact in work_facts))
        self.assertFalse(any('PDF' in fact for fact in backup_facts))
        self.assertEqual(sum(fact.startswith('Did you know?') for fact in work_facts), 1)

    def test_pool_is_unique_and_bounded_and_can_be_cancelled(self):
        result = scan({f'Files/{i}.{ext}': 4096 for i in range(2)
                       for ext in ('pdf', 'zip', 'png', 'mp4', 'mp3', 'xlsx', 'pptx')})
        facts = build_scan_facts(result)
        self.assertGreaterEqual(len(facts), 10)
        self.assertEqual(len(facts), len(set(facts)))
        self.assertLessEqual(len(facts), 15)
        self.assertEqual(build_scan_facts(result, cancelled=lambda: True), ())
