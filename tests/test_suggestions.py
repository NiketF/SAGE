"""Path suggestions follow the scan, for any question the user is typing."""

import unittest

from sage.models import FileRecord
from sage.services.removal_inventory import removal_area_path
from sage.services.suggestions import apply_suggestion, suggest
from test_removal_inventory import scan


class SuggestionTests(unittest.TestCase):
    def setUp(self):
        self.result = scan({
            "Users/sagde/readme.txt": 30,
            "Users/Public/notes.txt": 8,
            "Other/users/readme.txt": 5,
            "Cache/users/deep.txt": 4,
            "Program Files/Editor/app.exe": 50,
            "ProgramData/cache.bin": 12,
            "DataBig/data.bin": 500,
            "DataSmall/data.bin": 10,
            "Alias.txt": 3,
            "Link/target.txt": 2,
        })
        alias = next(record for record in self.result.records.values() if record.name == "Alias.txt")
        alias.hardlink_to = self.result.root_frn
        link = next(record for record in self.result.records.values() if record.name == "Link")
        link.attributes |= 0x400

    def paths(self, text, cursor=None, removed=None):
        _fragment, rows = suggest(self.result, text, cursor, removed=removed)
        return [row.path for row in rows]

    def test_a_partial_name_in_any_question_prefers_the_shallow_folder(self):
        rows = self.paths("what can i delete in U")
        self.assertEqual(rows[0], r"E:\Users")
        self.assertNotIn(r"E:\Other\users", rows[:1])
        self.assertTrue(rows.index(r"E:\Users") < rows.index(r"E:\Other\users"))
        described = self.paths("please explain the folder named Us")
        self.assertEqual(described[0], r"E:\Users")

    def test_several_words_complete_one_folder_name(self):
        rows = self.paths("how large is Program Files")
        self.assertEqual(rows[0], r"E:\Program Files")
        self.assertNotIn(r"E:\ProgramData", rows)

    def test_a_typed_path_completes_the_next_component(self):
        self.assertEqual(self.paths(r"look in E:\U"), [r"E:\Users"])
        self.assertEqual(self.paths(r"look in E:\Users\s"), [r"E:\Users\sagde"])
        self.assertEqual(self.paths(r"Users\s"), [r"E:\Users\sagde"])
        self.assertEqual(suggest(self.result, r"look in C:\Users")[1], [])

    def test_the_fragment_is_replaced_without_touching_the_rest_of_the_question(self):
        text = "what can i delete in U please"
        cursor = text.index("U") + 1
        fragment, rows = suggest(self.result, text, cursor)
        updated, position = apply_suggestion(text, fragment, rows[0].path)
        self.assertEqual(updated, r"what can i delete in E:\Users please")
        self.assertEqual(position, len(r"what can i delete in E:\Users"))
        asked = "what can i delete in Users?"
        fragment, rows = suggest(self.result, asked)
        updated, _position = apply_suggestion(asked, fragment, rows[0].path)
        self.assertEqual(updated, r"what can i delete in E:\Users?")

    def test_no_suggestion_for_a_blank_caret_a_choice_number_or_an_unknown_name(self):
        self.assertEqual(suggest(self.result, "what can i delete in ")[1], [])
        self.assertEqual(suggest(self.result, "1")[1], [])
        self.assertEqual(suggest(self.result, "what can i delete in Zzzqqq")[1], [])

    def test_links_aliases_and_removed_paths_are_not_offered(self):
        self.assertEqual(self.paths("where is Alias"), [])
        self.assertEqual(self.paths("open Link"), [])
        remaining = self.paths("users", removed=lambda path: path.casefold() == r"e:\users")
        self.assertNotIn(r"E:\Users", remaining)
        self.assertIn(r"E:\Other\users", remaining)

    def test_larger_folder_wins_a_tie_and_a_contained_spelling_still_matches(self):
        self.assertEqual(self.paths("compare Data")[0], r"E:\DataBig")
        self.assertEqual(self.paths("find sers")[0], r"E:\Users")

    def test_only_a_lone_verified_path_is_the_removal_area(self):
        self.assertEqual(removal_area_path(r"What can I delete in E:\Users?", [r"E:\Users"]), r"E:\Users")
        self.assertIsNone(removal_area_path(r"Can I delete Notes in E:\Users?", [r"E:\Users"]))
        self.assertIsNone(removal_area_path(r"What would deleting E:\Users affect?", [r"E:\Users"]))
        self.assertIsNone(removal_area_path("What can I delete in Users?", []))


if __name__ == "__main__":
    unittest.main()
