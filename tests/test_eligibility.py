import unittest
from test_removal_inventory import scan
from sage.services.eligibility import descendants


class EligibilityTests(unittest.TestCase):
    def test_nested_scan(self):
        result = scan({"a/b/c/file.txt": 100, "link/private.txt": 20})
        next(r for r in result.records.values() if r.name == "link").attributes |= 0x400
        self.assertEqual([r.name for r in descendants(result, 5, lambda: False)], ["file.txt"])
        with self.assertRaises(InterruptedError):
            list(descendants(result, 5, lambda: True))

    def test_review_files(self):
        from sage.services.eligibility import review_files
        from sage.services.retrieval import ScanEvidence
        result = scan({"Users/A/Documents/deep/photo.jpg": 20, "work/package.json": 4,
                       "work/src/main.js": 50, "other/unknown": 3})
        rows = list(review_files(ScanEvidence(result), 5, {"package.json"}, (), lambda: False))
        self.assertEqual({r.name for r, _ in rows}, {"photo.jpg", "main.js", "package.json"})

    def test_restrictions_override_every_operation(self):
        from sage.services.eligibility import operation_for
        facts = dict(protected=False, linked=False, personal=False, has_services=False,
                     service_app=False, registered=True, owned=True, cache=True,
                     managed_cleanup=True, container=False)
        for field in ('protected', 'linked', 'personal', 'has_services'):
            with self.subTest(field=field):
                self.assertIn(operation_for(**{**facts, field: True}), ('keep', 'review'))
