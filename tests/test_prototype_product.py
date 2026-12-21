"""Product checks using local fixtures. No real drive or cleanup is used."""

import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import unittest
from unittest.mock import patch

from sage.services.conversation import DriveAssistant
from sage.services.local_ai import OllamaClient, _ReplySocket
from test_removal_inventory import scan


class PrototypeProductTests(unittest.TestCase):
    def assistant(self, names, *, drive='C:'):
        result = scan(names, drive=drive)
        assistant = DriveAssistant(result, OllamaClient(transport=lambda _: self.fail('Unexpected AI call')))
        self.enterContext(patch.object(assistant.evidence, '_installed_applications', return_value=[]))
        self.enterContext(patch('sage.services.deletion_review.registered_service_images', return_value=([], True)))
        self.enterContext(patch.dict('os.environ', {'SystemRoot': r'C:\Windows', 'SystemDrive': 'C:'}))
        return assistant

    def test_cleanup_questions_use_prototype_ai_interpretation_and_explanation(self):
        assistant = self.assistant({'Projects/Tools/Archive.zip': 600, 'Projects/Tools/helper.exe': 300})
        expected = 'Removing this archive loses the packaged files it contains.'
        for question in ('What can I delete in "C:\Projects"?',
                         'Which items in "C:\Projects" can I safely remove?'):
            with self.subTest(question=question):
                calls = []

                def model(payload):
                    schema = payload['format']
                    calls.append(payload['messages'][-1]['content'])
                    if schema['required'] == ['goal']:
                        result = {'goal': 'cleanup_inventory', 'scope': 'Projects', 'investigate': True}
                    else:
                        result = {key: expected for key in schema['properties']}
                    return {'message': {'content': json.dumps(result)}}

                assistant.client.transport = model
                reply = assistant.ask(question)
                self.assertGreaterEqual(len(calls), 2)
                self.assertIn(question, calls[0])
                self.assertIn(expected, reply)

    def test_explicit_driver_overrides_search_pagination(self):
        assistant = self.assistant({'Users/A/Documents/driver.sys': 900})
        path = r'C:\Users\A\Documents\driver.sys'
        def model(payload):
            data = {'goal': 'remove_item', 'subject': path, 'scope_kind': 'drive', 'operation': 'next',
                    'query': 'driver.sys', 'options': {'reference_path': 'path:1'}}
            if payload['format']['required'] != ['goal']:
                data = {k: 'Device features may stop working.' for k in payload['format']['properties']}
            return {'message': {'content': json.dumps(data)}}
        assistant.client.transport = model
        reply = assistant.ask(f'Can I delete "{path}"?')
        self.assertIn('You should not delete', reply)
        self.assertFalse(assistant.last_suggestions)

    def test_personal_review(self):
        assistant = self.assistant({'Users/A/Documents/deep/photo.jpg': 300,
                                    'Users/A/Documents/work/report.docx': 600,
                                    'Users/A/Documents/driver.sys': 700})
        assistant._removal_report(r'C:\Users', contents=True)
        report = assistant._contents_review[2]
        rows = assistant._deletion_rows(report, contents=True, include_protected=False)
        files = [r for r in rows if r.get('personal_review')]
        self.assertEqual([r['name'] for r in files], ['report.docx', 'photo.jpg'])
        self.assertFalse(any(r.get('direct_cleanup') or r.get('app_review') for r in files))

    def test_nonstandard_storage_is_review_only(self):
        assistant = self.assistant({'Studio/clients/2026/clip.mp4': 900,
                                    'Studio/clients/2026/report.pdf': 500,
                                    'Studio/clients/2026/.env': 200})
        status = []
        assistant._removal_report(r'C:\Studio', contents=True, on_status=status.append)
        report = assistant._contents_review[2]
        files = report['personal_reviews']
        self.assertEqual({r['name'] for r in files}, {'clip.mp4', 'report.pdf'})
        self.assertTrue(all(r['verdict'] == 'Needs review' for r in files))
        self.assertTrue(any('nested' in line for line in status))

    def test_nested_directory_review_without_registration(self):
        assistant = self.assistant({
            'Users/A/AppData/Local/Studio/models/model.bin': 4200,
            'Users/A/AppData/Local/Temp/data.tmp': 2400,
            'Users/A/AppData/Local/Programs/Editor/editor.exe': 1900,
            'Users/A/AppData/Local/Device/driver.sys': 5000,
            'Users/A/AppData/Local/Mixed/private/.env': 8000,
            'Users/A/AppData/Local/Mixed/Output/data.bin': 800,
            'Users/B/OtherFolder/data.bin': 9000,
        })
        assistant._removal_report(r'C:\Users\A', contents=True)
        report = assistant._contents_review[2]
        rows = assistant._deletion_rows(report, contents=True)
        names = {row['name'] for row in rows}
        self.assertTrue({'Studio', 'models', 'Editor', 'Output', 'Temp'} <= names)
        self.assertFalse(names & {'Device', 'Mixed', 'private', 'OtherFolder'})
        self.assertEqual([r['allocated'] for r in rows], sorted((r['allocated'] for r in rows), reverse=True))
        self.assertFalse(any(row.get('app_review') or row.get('direct_cleanup') for row in rows))

    def test_metadata_search_never_falls_back_to_file_contents(self):
        assistant = self.assistant({'Projects/Design notes.txt': 300})
        reply = assistant.tools.call('search_content', {'query': 'secret'})
        self.assertEqual(reply['items'], [])
        self.assertIn('without reading file contents', reply['warning'])
        context = assistant.tools.call('inspect_path', {'path': r'C:\Projects\Design notes.txt'})
        self.assertNotIn('file_content', context)
        self.assertNotIn('text_excerpt', context)

    def test_regular_reply_can_complete_after_slow_routing_and_streaming(self):
        assistant = self.assistant({'Projects/Design notes.txt': 300})
        elapsed = [100.0]
        calls = []

        def chat(_messages, on_token=None, *, timeout_seconds, **_kwargs):
            self.assertEqual(timeout_seconds, float('inf'))
            calls.append(len(calls))
            elapsed[0] += 31
            if len(calls) == 1:
                return {'content': '{"goal":"general"}'}
            if len(calls) == 2:
                return {'content': '{"goal":"drive_topic"}'}
            first = '{"answer":"A shortcut points to an item.'
            last = ' Windows opens the target when you use it."}'
            on_token(first)
            elapsed[0] += 31
            on_token(last)
            return {'content': first + last}

        with patch('sage.services.conversation.time.monotonic', side_effect=lambda: elapsed[0]), \
             patch.object(assistant.client, 'chat', side_effect=chat):
            reply = assistant.ask('How do Windows shortcuts work?')
        self.assertEqual(reply, 'A shortcut points to an item. Windows opens the target when you use it.')
        self.assertEqual(len(calls), 3)

    def test_unbounded_reply_can_stream_after_a_pause(self):
        for first_token_before_pause in (False, True):
            with self.subTest(first_token_before_pause=first_token_before_pause):
                elapsed = [100.0]

                class Handler(BaseHTTPRequestHandler):
                    def do_POST(self):
                        if first_token_before_pause:
                            self.send_response(200)
                            self.end_headers()
                            self.wfile.write(b'{"message":{"content":"partial "},"done":false}\n')
                            self.wfile.flush()
                        elapsed[0] += 180
                        if not first_token_before_pause:
                            self.send_response(200)
                            self.end_headers()
                        self.wfile.write(b'{"message":{"content":"complete"},"done":true}\n')

                    def log_message(self, *_args):
                        pass

                with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
                    worker = threading.Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    endpoint = f'http://127.0.0.1:{server.server_port}/api/chat'
                    received = []
                    try:
                        with patch('sage.services.local_ai.OLLAMA_CHAT_URL', endpoint), \
                             patch('sage.services.local_ai.time.monotonic', side_effect=lambda: elapsed[0]):
                            reply = OllamaClient._request({'stream': True}, received.append,
                                                          timeout_seconds=float('inf'))
                        self.assertEqual(reply['message']['content'], ''.join(received))
                        self.assertEqual(received, ['partial ', 'complete'] if first_token_before_pause else ['complete'])
                    finally:
                        server.shutdown()
                        worker.join(1)

    def test_stop_wakes_an_idle_reply_reader(self):
        cancelled = threading.Event()
        with contextlib.ExitStack() as stack:
            sender, receiver = socket.socketpair()
            stack.enter_context(sender)
            stack.enter_context(receiver)
            response = stack.enter_context(_ReplySocket(receiver, cancelled.is_set).makefile('rb'))
            sender.sendall(b'first token\n')
            self.assertEqual(response.readline(), b'first token\n')
            errors = []

            def wait_for_next_token():
                try:
                    response.readline()
                except OSError as exc:
                    errors.append(str(exc))

            reader = threading.Thread(target=wait_for_next_token, daemon=True)
            reader.start()
            cancelled.set()
            reader.join(1)
            self.assertFalse(reader.is_alive())
            self.assertEqual(errors, ['The local AI reply was stopped.'])


if __name__ == '__main__':
    unittest.main()
