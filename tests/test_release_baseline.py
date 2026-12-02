"""Characterize release workflows against synthetic retained metadata."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sage.services.conversation import DriveAssistant
from sage.services.deletion_review import review_text
from sage.services.local_ai import OllamaClient
from sage.services.local_database import DriveIndex
from sage.services.retrieval import ScanEvidence
from sage.services.sensitive_store import SensitiveStore
from test_removal_inventory import scan


MIB = 1024 ** 2
PROJECT = r'C:\Work\Editor'
FIXTURE_DIR = Path(__file__).with_name('fixtures') / 'release_baseline'


class ReleaseBaselineTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(self.enterContext(TemporaryDirectory(prefix='sage-release-baseline-')))
        self.enterContext(patch.dict(os.environ, {
            'SystemDrive': 'C:',
            'SystemRoot': r'C:\Windows',
            'ProgramFiles': r'C:\Program Files',
            'ProgramFiles(x86)': r'C:\Program Files (x86)',
            'ProgramData': r'C:\ProgramData',
            'USERPROFILE': r'C:\Users\Ada',
            'APPDATA': r'C:\Users\Ada\AppData\Roaming',
            'LOCALAPPDATA': str(scratch),
        }))
        for module in ('cleanup', 'deletion_review', 'tool_registry'):
            self.enterContext(patch(f'sage.services.{module}.personal_folders', return_value=()))
        self.enterContext(patch('sage.services.deletion_review.registered_service_images', return_value=([], True)))
        self.enterContext(patch('sage.services.tool_registry.registered_service_images', return_value=([], True)))
        self.enterContext(patch.object(ScanEvidence, '_installed_applications', return_value=[]))
        self.enterContext(patch('sage.platform.windows.drives.get_disk_space', return_value=(1024 * MIB, 512 * MIB, 512 * MIB)))
        self.enterContext(patch.object(ScanEvidence, '_read_excerpt', return_value={'status': 'not_read'}))

        result = scan({
            'Windows/SoftwareDistribution/Download/update.bin': 100 * MIB,
            'Windows/System32/device.sys': 10 * MIB,
            'Users/Ada/AppData/Local/Google/Chrome/User Data/Default/Cache/data.bin': 80 * MIB,
            'Users/Ada/.ssh/id_ed25519': MIB,
            'Work/Editor/node_modules/library/index.js': 60 * MIB,
            'Work/Editor/package.json': MIB,
            'Work/Editor/notes.txt': 2 * MIB,
            'Work/Editor/.git/config': MIB,
        }, drive='C:')
        db_path = str(scratch / 'retained.sqlite3')
        DriveIndex(db_path).update_scan(result, index_content=False)
        index = DriveIndex(db_path)
        self.assertEqual(index.exact_names('package.json', 'C:')[0]['path'], PROJECT + r'\package.json')

        store = SensitiveStore()
        store.record(PROJECT + r'\.git', reason='Fixture restriction for repository metadata.', source='access_denied')
        client = OllamaClient()
        self.enterContext(patch.object(client, 'runtime_state', return_value='Offline'))
        self.enterContext(patch.object(client, 'chat', side_effect=AssertionError('Unexpected model call')))
        self.assistant = DriveAssistant(result, client, index=index)
        self.assistant.tools.index = index

    def explain(self):
        with patch.object(self.assistant.client, 'chat', side_effect=[
            {'content': json.dumps({'goal': 'overview', 'subject': PROJECT})},
            {'content': json.dumps({
                'calls': None,
                'description': 'This is a JavaScript project folder with a package manifest and installed dependencies.',
            })},
        ]) as chat:
            reply = self.assistant.ask(f'What is "{PROJECT}" for?', workflow='explain')
        self.assertEqual(chat.call_count, 2)
        return {'reply': reply, 'links': self.assistant.last_links}

    def contents(self):
        report = self.assistant.tools.deletion_contents_review(PROJECT)
        return {
            'reply': review_text(report),
            'target_verdict': report['target']['verdict'],
            'items': [
                {key: item[key] for key in ('path', 'verdict', 'removal_route')}
                for item in report['items']
            ],
        }

    def assess(self):
        reply = self.assistant.ask('Assess the scanned drive', workflow='assess')
        return {'reply': reply, 'actions': self.assistant.reply_actions}

    def assert_baseline(self, name, result):
        self.maxDiff = None
        expected = json.loads((FIXTURE_DIR / f'{name}.json').read_text(encoding='utf-8'))
        self.assertEqual(result, expected)
        self.assistant.client.chat.assert_not_called()

    def test_explain(self):
        self.assert_baseline('explain', self.explain())

    def test_review_contents(self):
        self.assert_baseline('review_contents', self.contents())

    def test_assess_drive(self):
        self.assert_baseline('assess_drive', self.assess())
