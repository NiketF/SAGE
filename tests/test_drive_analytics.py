"""Read-only, synthetic coverage for grouped disk-space measurements."""
from contextlib import contextmanager
import sqlite3
import unittest
from unittest.mock import patch

from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient
from sage.services.local_database import DriveIndex
from sage.services.retrieval import ScanEvidence
from sage.services.tool_registry import ToolRegistry
from test_removal_inventory import scan


class MemoryIndex(DriveIndex):
    def __init__(self):
        super().__init__(':memory:')
        self.connection = sqlite3.connect(':memory:')
        self.connection.row_factory = sqlite3.Row
        self.connection.create_function('casefold', 1, lambda value: str(value or '').casefold(),
                                        deterministic=True)

    @contextmanager
    def _connect(self):
        with self.connection:
            yield self.connection


class DriveAnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.result = scan({'Work/A.one':10, 'Work/B.ONE':14, 'Work/C.two':19,
                            'Work/readme':2, 'WorkExtra/big.two':100}, drive='C:')
        self.result.sizes_complete = True
        self.index = MemoryIndex()
        self.addCleanup(self.index.connection.close)
        self.index.update_scan(self.result, index_content=False)
        self.registry = ToolRegistry(ScanEvidence(self.result), self.index)
        self.query = {'group_by': 'extension', 'aggregate': 'allocated_bytes', 'scope': r'C:\Work'}

    def test_groups_files_only_with_scope_and_case_normalization(self):
        reply = self.registry.call('query_drive', self.query)
        self.assertEqual([(row['extension'], row['allocated_bytes']) for row in reply['groups']],
                         [('.one', 24), ('.two', 19), ('', 2)])
        self.assertEqual(reply['groups'][0]['file_count'], 2)
        self.assertIn(r'C:\Work', reply['answer'])

    def test_defaults_to_the_entire_scanned_drive(self):
        query = {key: value for key, value in self.query.items() if key != 'scope'}
        reply = self.registry.call('query_drive', query)
        self.assertEqual(reply['scope'], 'C:\\')
        self.assertEqual(reply['groups'][0]['extension'], '.two')
        self.assertEqual(reply['groups'][0]['allocated_bytes'], 119)

    def test_limit_and_unknown_group(self):
        self.index.connection.execute("UPDATE files SET allocated_bytes=NULL WHERE name='C.two'")
        self.index.connection.commit()
        reply = self.registry.call('query_drive', dict(self.query, limit=1))
        self.assertEqual([row['extension'] for row in reply['groups']], ['.one'])
        self.assertEqual(reply['unknown_sizes'], 1)
        self.assertIn('unavailable', reply['answer'])

    def test_two_chat_phrasings_use_the_same_real_sqlite_result(self):
        assistant = DriveAssistant(self.result, OllamaClient(transport=lambda payload: {}), self.index)
        assistant.tools.index = self.index  # The GUI publishes this after indexing.
        assistant.scope = r'C:\Work'
        with patch.object(assistant.client, 'chat', return_value={'content':'{"goal":"extension_usage"}'}) as chat:
            first = assistant.ask('Break down the space used by each extension.')
            second = assistant.ask('Which filename extensions take up the most disk space?')
        self.assertEqual(first, second)
        self.assertIn('.one: 24 B', first)
        self.assertIn('.two: 19 B', first)
        self.assertNotIn('119 B', first)
        self.assertEqual(chat.call_count, 2)

    def test_rejects_wrong_scope_and_custom_sql(self):
        self.assertRaises(ValueError, self.registry.call, 'query_drive', dict(self.query, scope='D:\\'))
        self.assertRaises(ValueError, self.registry.call, 'query_drive', dict(self.query, group_by='name; DROP TABLE files'))

    def test_rejects_incomplete_or_different_scan(self):
        self.result.sizes_complete = False
        self.assertIn('error', self.registry.call('query_drive', self.query))
        self.result.sizes_complete = True
        second = scan({'Work/different.one':123}, drive='C:')
        second.sizes_complete = True
        old_index_registry = ToolRegistry(ScanEvidence(second), self.index)
        self.assertIn('error', old_index_registry.call('query_drive', self.query))


    def test_repeat_and_limit_changes_do_not_regroup_the_same_scope(self):
        statements = []
        self.index.connection.set_trace_callback(statements.append)
        try:
            first = self.registry.call('query_drive', dict(self.query, limit=1))
            first['groups'][0]['allocated_bytes'] = -1
            second = self.registry.call('query_drive', self.query)
        finally:
            self.index.connection.set_trace_callback(None)
        self.assertEqual(second['groups'][0]['allocated_bytes'], 24)
        self.assertEqual(len(second['groups']), 3)
        queries = [statement.upper() for statement in statements if 'SELECT' in statement.upper()]
        self.assertEqual(sum('GROUP BY' in statement for statement in queries), 1)
        self.assertFalse(any('SELECT COUNT(*)-COUNT' in statement for statement in queries))

    def test_warm_result_cannot_survive_a_new_published_or_external_revision(self):
        initial = self.registry.call('query_drive', self.query)
        self.assertEqual(initial['groups'][0]['allocated_bytes'], 24)
        replacement = scan({'Work/replacement.one': 71}, drive='C:')
        replacement.sizes_complete = True
        initial_stamp = self.index.connection.execute('SELECT indexed_at FROM files LIMIT 1').fetchone()[0]
        with patch('sage.services.local_database.time.time_ns', return_value=initial_stamp):
            self.index.update_scan(replacement, index_content=False)
        self.assertIn('error', self.registry.call('query_drive', self.query))
        registry = ToolRegistry(ScanEvidence(replacement), self.index)
        reply = registry.call('query_drive', self.query)
        self.assertEqual(reply['groups'][0]['allocated_bytes'], 71)
        self.index.connection.execute('UPDATE files SET indexed_at=indexed_at+1')
        self.index.connection.commit()
        self.assertIn('error', registry.call('query_drive', self.query))
