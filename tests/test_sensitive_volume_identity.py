"""Volume identity follows remounts without reinterpreting the old refusal DB."""
import ntpath
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sage.services.sensitive_store import SensitiveStore, VolumeIdentityMismatch, catalog_rows


class SensitiveVolumeIdentityTests(unittest.TestCase):
    A = "\\\\?\\volume{11111111-1111-1111-1111-111111111111}\\"
    B = "\\\\?\\volume{22222222-2222-2222-2222-222222222222}\\"
    ITEM = r"Status_100%\Config.bin"

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(tmp) / "sensitive.sqlite3"
        self.store = SensitiveStore(str(self.db))
        self.guid_by_letter = {}
        self.mount_at = {}
        self.enterContext(patch("sage.services.sensitive_store.volume_guid",
                                side_effect=self.guid_by_letter.get))
        self.enterContext(patch("sage.services.sensitive_store.volume_mount_point",
                                side_effect=lambda path: self.mount_at.get(
                                    path, ntpath.splitdrive(path)[0] + "\\")))

    def rows(self, letter, **kwargs):
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as conn:
            return catalog_rows(conn, letter, **kwargs)

    def test_remount_rebases_refusal_and_preserves_source_without_cross_volume_inheritance(self):
        self.guid_by_letter.update({"D:\\": self.A, "E:\\": self.B})
        original = "D:\\" + self.ITEM
        self.store.record(original, source="wrp", reason="Windows protects this file", metadata={"checked": True})
        self.store.record("E:\\" + self.ITEM, source="sharing", reason="File in use")
        self.assertEqual(self.store.get(original)["identity_status"], "volume_guid")

        self.guid_by_letter.update({"F:\\": self.A, "D:\\": self.B})
        self.assertEqual(self.rows("D:")[0]["reason"], "File in use")
        before = self.db.read_bytes()
        rebased = self.rows("F:", scan_guid=self.A)[0]
        self.assertEqual((rebased["path"], rebased["source"], rebased["reason"]),
                         ("F:\\" + self.ITEM, "wrp", "Windows protects this file"))
        self.assertEqual(self.store.get("F:\\" + self.ITEM)["path"], "F:\\" + self.ITEM)
        self.assertEqual(self.db.read_bytes(), before)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertIn((original,), conn.execute("SELECT path FROM sensitive_items").fetchall())
        self.store.forget("D:\\" + self.ITEM)
        self.assertEqual(self.rows("F:")[0]["source"], "wrp")

    def test_legacy_paths_are_read_but_not_bound_to_a_current_guid(self):
        original = "D:\\" + self.ITEM
        # Seed the legacy write format, which predates volume lookup.
        with patch("sage.services.sensitive_store.os", SimpleNamespace(name="posix")):
            self.store.record(original, source="access_denied", reason="Old path-only record")
        self.assertEqual(self.rows("D:")[0]["identity_status"], "legacy_path")
        self.guid_by_letter["D:\\"] = self.B
        self.assertEqual(self.rows("D:")[0]["identity_status"], "unbound_legacy")
        self.store.record(original, source="wrp", reason="New verified record")
        self.assertEqual(self.store.get(original)["reason"], "New verified record")
        self.assertEqual({row["identity_status"] for row in self.rows("D:")},
                         {"volume_guid", "unbound_legacy"})
        self.store.forget(original)
        self.assertEqual(self.rows("D:")[0]["reason"], "Old path-only record")
        self.assertFalse(self.rows("E:"))

    def test_unknown_or_replaced_mount_never_loads_verified_scan_evidence(self):
        self.guid_by_letter["D:\\"] = self.A
        self.store.record("D:\\" + self.ITEM, source="wrp", reason="Prior volume")
        for guid in (self.B, None):
            with self.subTest(guid=guid):
                self.guid_by_letter["D:\\"] = guid
                self.assertFalse(self.rows("D:"))
                self.assertIsNone(self.store.get("D:\\" + self.ITEM))
                with self.assertRaises(VolumeIdentityMismatch):
                    self.rows("D:", scan_guid=self.A)

    def test_failed_lookup_and_other_volume_mount_never_become_legacy_or_bound(self):
        self.guid_by_letter["D:\\"] = self.A
        item = "D:\\" + self.ITEM
        with patch("sage.services.sensitive_store.os", SimpleNamespace(name="nt")):
            for mount in (None, "E:\\", "D:\\Mount\\"):
                self.mount_at[item] = mount
                self.store.record(item, source="access_denied", reason="Path not bound safely")
                self.assertEqual(self.store.get(item)["identity_status"], "unverified_volume")
        self.assertEqual([row["identity_status"] for row in self.rows("D:")], ["unverified_volume"])

    def test_scope_and_wildcard_names_are_literal(self):
        self.guid_by_letter["D:\\"] = self.A
        self.store.record("D:\\" + self.ITEM, source="wrp", reason="Match")
        self.store.record(r"D:\StatusX100Y\Config.bin", source="wrp", reason="Do not match")
        self.assertEqual([row["reason"] for row in self.store.within(r"D:\Status_100%")], ["Match"])


if __name__ == "__main__":
    unittest.main()
