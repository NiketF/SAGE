import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sage.models import VolumeInfo
from sage.services import index_location as locations
from sage.services.local_database import DriveIndex
from sage.services.conversation import DriveAssistant
from sage.services.sensitive_store import SensitiveStore
from test_removal_inventory import scan


@unittest.skipUnless(os.name == "nt", "Windows index placement")
class IndexLocationTests(unittest.TestCase):
    def test_largest_writable_drive_is_pinned_and_old_database_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            original = profile / "index.sqlite3"
            original.write_bytes(b"old database")
            volumes = [VolumeInfo("E:", "Data", "NTFS", "volume-e"),
                       VolumeInfo("F:", "Other", "NTFS", "volume-f"),
                       VolumeInfo("G:", "Spare", "NTFS", "volume-g")]
            spaces = {profile.anchor: 5, "E:\\": 50, "F:\\": 25, "G:\\": 100}

            def create(path):
                if path.drive == "G:":
                    raise PermissionError("Not writable")

            with patch.object(locations, "list_ntfs_volumes", return_value=volumes) as discover, \
                    patch.object(locations, "_free_for_user", side_effect=spaces.__getitem__), \
                    patch.object(locations, "_create_private_directory", side_effect=create), \
                    patch.object(locations, "_directory_id", return_value=246):
                first = locations.choose_index_location(profile)
                spaces["F:\\"] = 200
                second = locations.choose_index_location(profile)
            self.assertEqual("E:", first.folder.drive)
            self.assertEqual(first, second)
            discover.assert_called_once()
            self.assertEqual(b"old database", original.read_bytes())
            with patch.object(locations, "current", first), \
                    patch.object(locations, "volume_guid", return_value="replacement-volume"):
                self.assertIn("Reconnect", locations.startup_message(first))
                with self.assertRaises(OSError):
                    DriveIndex().ensure_schema()
            self.assertEqual(b"old database", original.read_bytes())

    def test_no_better_drive_uses_already_private_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            with patch.object(locations, "list_ntfs_volumes", return_value=[]), \
                    patch.object(locations, "_free_for_user", return_value=45):
                location = locations.choose_index_location(profile)
            self.assertEqual(str(profile / "index.sqlite3"), location.db_path)
            self.assertEqual({"profile": True}, json.loads((profile / "index-location.json").read_text()))

    def test_database_folder_and_its_children_are_not_cleanup_candidates(self):
        dirname = "SAGE Index-123abc456def"
        result = scan({f"{dirname}/index.sqlite3": 1000, "Example/file.txt": 100}, drive="E:")
        result.volume = VolumeInfo("E:", "Test", "NTFS", "same-volume")
        location = locations.IndexLocation(Path("E:/") / dirname, "same-volume", 1)
        with tempfile.TemporaryDirectory() as tmp, patch.object(locations, "current", location), \
                patch("sage.platform.windows.volume_identity.volume_guid", return_value="same-volume"), \
                patch("sage.services.sensitive_store.volume_guid", return_value="same-volume"), \
                patch("sage.services.deletion_review.wrp_file_probe", return_value=lambda _: False):
            assistant = DriveAssistant(result, index=DriveIndex(":memory:"))
            store = SensitiveStore(str(Path(tmp) / "catalog.sqlite3"))
            review = assistant.tools.deletion_contents_review(
                f"E:\\{dirname}\\index.sqlite3", apps=[], services=([], True), store=store)
            self.assertEqual("Keep", review["target"]["verdict"])
            self.assertIn("SAGE uses this folder", str(review))
            parent = assistant.tools.deletion_contents_review(
                "E:\\", apps=[], services=([], True), store=store, include_ranked=True,
                all_entries=True, shortlist=True, exclude_kept=True)
            self.assertNotIn("error", parent, parent)
            self.assertIn(dirname.casefold(), str(parent["ranked_protected_paths"]).casefold())
            assistant._removal_summary("E:\\", contents=True, review=parent)
            self.assertNotIn(dirname, str(parent["removal_options"]))

    def test_corrupt_setting_stops_persistent_index_without_falling_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp)
            (profile / "index-location.json").write_text("not json", encoding="utf-8")
            location = locations.choose_index_location(profile)
            with patch.object(locations, "current", location), self.assertRaises(OSError):
                DriveIndex().ensure_schema()
            self.assertFalse((profile / "index.sqlite3").exists())
