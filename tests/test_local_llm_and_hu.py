"""Unit tests for Hungarian (hu) support and the local OpenAI-compatible LLM backend."""
import asyncio, json, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ai_backend_settings as settings
import ai_account_usage as usage
import api_model_catalog as catalog
import api_provider_errors as provider_errors
import installation_wizard as wizard
import openai_api_backend as api_backend
import speech_languages as languages
import speech_pipeline as pipeline


class HungarianAndLocalLLMTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.root = self.project / 'app'
        self.root.mkdir()
        (self.project / 'runtime').mkdir()

    def test_hungarian_profile_and_curated_piper_voices(self):
        self.assertEqual(languages.normalize_language('hu-HU'), 'hu')
        self.assertEqual(languages.PROFILES['hu']['voice'], 'hu_HU-anna-medium')
        self.assertEqual(languages.duration_text(3905, 'hu'), '1 óra 5 perc 5 másodperc')
        piper = json.loads((Path(__file__).resolve().parents[1] / 'app/piper_catalog.json').read_text(encoding='utf-8'))
        hu_voices = {v['id'] for v in piper['voices'] if v['language'] == 'hu'}
        self.assertEqual(hu_voices, {'hu_HU-anna-medium', 'hu_HU-berta-medium', 'hu_HU-imre-medium'})

    def test_local_llm_settings_save_without_api_key_and_wizard_ready(self):
        initial = settings.public_state(self.root)
        fake_check = {
            'ok': True,
            'checked_at': 1234.0,
            'model': 'hf.co/Qwen/Qwen3-4B:Q4_K_M',
            'mcp_tools': 0,
            'read_only_test': True,
            'provider': 'local',
            'fingerprint': settings.connection_check_fingerprint(
                {'backend': 'local', 'model': 'hf.co/Qwen/Qwen3-4B:Q4_K_M', 'base_url': 'http://192.168.1.50:11434/v1'},
                '',
                {},
            ),
        }
        with patch.object(api_backend, 'check_connection', return_value=fake_check) as check_mock:
            saved = settings.save(self.root, {
                'expected_revision': initial['revision'],
                'backend': 'local',
                'api_provider': 'local',
                'base_url': 'http://192.168.1.50:11434/v1',
                'model': 'hf.co/Qwen/Qwen3-4B:Q4_K_M',
            })
        check_mock.assert_called_once()
        self.assertEqual(saved['backend'], 'local')
        self.assertEqual(saved['base_url'], 'http://192.168.1.50:11434/v1')
        self.assertEqual(saved['model'], 'hf.co/Qwen/Qwen3-4B:Q4_K_M')
        self.assertFalse(saved['api_key_configured'])
        self.assertTrue(saved['connection_check']['ok'])
        self.assertTrue(wizard.ai_ready(self.root, ai=saved))
        self.assertEqual(usage.snapshot(self.root, 'local')['status'], 'unsupported')
        self.assertEqual(provider_errors.message(TimeoutError(), 'local', 'hu'), provider_errors.message_catalog()['hu']['timeout'])

    def test_local_llm_rejects_invalid_base_url(self):
        initial = settings.public_state(self.root)
        bad_urls = (
            'ftp://127.0.0.1:11434/v1',
            'https://evil.example.com/v1',
            'http://1.1.1.1:11434/v1',
            'http://[2001:4860:4860::8888]/v1',
            'http://127.0.0.1:99999/v1',
            'http://127.0.0.1:11434/v1?token=secret',
            'http://user:pass@127.0.0.1:11434/v1',
            'http://@localhost/v1',
            'http://localhost:/v1',
            ' http://localhost:11434/v1 ',
            'http://myhost.lan:11434/v1',
        )
        for bad in bad_urls:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                settings.save(self.root, {
                    'expected_revision': initial['revision'],
                    'backend': 'local',
                    'api_provider': 'local',
                    'base_url': bad,
                    'model': 'qwen3:4b',
                })

    def test_local_api_key_is_bound_to_origin_and_never_leaks_to_new_host(self):
        initial = settings.public_state(self.root)
        url_a = 'http://192.168.1.50:11434/v1'
        url_b = 'http://192.168.1.220:8003/v1'
        seen_keys = []

        def fake_check(root, options=None, key=None, connection=None):
            seen_keys.append((options['base_url'], key))
            return {
                'ok': True,
                'checked_at': 1234.0,
                'model': options['model'],
                'mcp_tools': 0,
                'read_only_test': True,
                'provider': 'local',
                'fingerprint': settings.connection_check_fingerprint(options, key, connection or {}),
            }

        with patch.object(api_backend, 'check_connection', side_effect=fake_check):
            saved_a = settings.save(self.root, {
                'expected_revision': initial['revision'],
                'backend': 'local',
                'api_provider': 'local',
                'base_url': url_a,
                'model': 'qwen3:4b',
                'api_key': 'secret-server-a-token',
            })
            self.assertEqual(settings.credentials(self.root, 'local', base_url=url_a), 'secret-server-a-token')
            self.assertEqual(settings.credentials(self.root, 'local', base_url=url_a + '/other'), '')
            self.assertEqual(settings.credentials(self.root, 'local', base_url=url_b), '')

            with patch.dict('os.environ', {'LOCAL_LLM_API_KEY': 'env-default-key'}):
                self.assertEqual(settings.credentials(self.root, 'local', base_url=url_b), '')
            saved_b = settings.save(self.root, {
                'expected_revision': saved_a['revision'],
                'backend': 'local',
                'api_provider': 'local',
                'base_url': url_b,
                'model': 'qwen3:4b',
            })
        self.assertEqual(seen_keys, [(url_a, 'secret-server-a-token'), (url_b, '')])
        self.assertFalse(saved_b['api_key_configured'])

    def test_strip_thinking_and_truncated_responses_rejected(self):
        self.assertEqual(api_backend.strip_thinking('<think>partial thought without closing tag'), '')

        class TruncatedThinkingCompletions:
            async def create(self, **kwargs):
                return SimpleNamespace(
                    choices=[SimpleNamespace(
                        finish_reason='length',
                        message=SimpleNamespace(content='<think>still thinking...', tool_calls=None),
                    )],
                    usage=None,
                )

        stats = {'api_requests': 0, 'tool_calls': 0, 'input_tokens': 0, 'output_tokens': 0, 'cached_input_tokens': 0, 'mcp_seconds': 0.0, 'tools': [], 'action_started': False}
        with self.assertRaises(RuntimeError):
            asyncio.run(api_backend.run_turn_chat(
                SimpleNamespace(chat=SimpleNamespace(completions=TruncatedThinkingCompletions())),
                None,
                [],
                {'backend': 'local', 'model': 'qwen3:4b', 'base_url': 'http://127.0.0.1:11434/v1'},
                'sys',
                [{'role': 'user', 'content': 'Szia'}],
                {'reasoning_effort': 'low'},
                stats,
            ))

        called_mcp = []

        class TruncatedToolCompletions:
            async def create(self, **kwargs):
                tc = SimpleNamespace(id='c1', function=SimpleNamespace(name='ha_call_service', arguments='{"domain":"light"'))
                return SimpleNamespace(
                    choices=[SimpleNamespace(
                        finish_reason='length',
                        message=SimpleNamespace(content='', tool_calls=[tc]),
                    )],
                    usage=None,
                )

        class TrapSession:
            async def call_tool(self, name, args):
                called_mcp.append((name, args))
                raise AssertionError('Must not call MCP on truncated tool call')

        with self.assertRaises(RuntimeError):
            asyncio.run(api_backend.run_turn_chat(
                SimpleNamespace(chat=SimpleNamespace(completions=TruncatedToolCompletions())),
                TrapSession(),
                [],
                {'backend': 'local', 'model': 'qwen3:4b', 'base_url': 'http://127.0.0.1:11434/v1'},
                'sys',
                [{'role': 'user', 'content': 'Kapcsold fel'}],
                {'reasoning_effort': 'low'},
                stats,
            ))
        self.assertEqual(called_mcp, [])

    def test_hungarian_natural_timer_word_order_and_missing_duration(self):
        import mini_timers
        (self.root / 'speech_preferences.json').write_text(json.dumps({'whisper_language': 'hu', 'speech_language': 'hu', 'piper_voice': 'hu_HU-anna-medium'}), encoding='utf-8')
        self.assertEqual(mini_timers.parse('állíts be egy időzítőt öt percre tea néven', self.root), ('create', {'seconds': 300, 'name': 'tea'}))
        self.assertEqual(mini_timers.parse('állíts be egy időzítőt', self.root), ('invalid', {}))
        self.assertIsNone(mini_timers.parse('anuluj timer', self.root))

    def test_local_last_error_is_scoped_to_base_url(self):
        (self.root / 'assistant_backend.json').write_text(json.dumps({'backend': 'local', 'local': {'base_url': 'http://192.168.1.50:11434/v1', 'model': 'qwen3:4b'}}), encoding='utf-8')
        provider_errors.record(self.root, 'local', {'error_code': 'timeout'})
        self.assertEqual(provider_errors.last_error(self.root, 'local')['error_code'], 'timeout')
        (self.root / 'assistant_backend.json').write_text(json.dumps({'backend': 'local', 'local': {'base_url': 'http://192.168.1.220:8003/v1', 'model': 'qwen3:4b'}}), encoding='utf-8')
        self.assertIsNone(provider_errors.last_error(self.root, 'local'))

    def test_strip_thinking_and_run_turn_chat_with_mcp_tool(self):
        self.assertEqual(api_backend.strip_thinking('<think>internal reasoning</think>\nSzia!'), 'Szia!')

        calls_seen = []

        class FakeCompletions:
            async def create(self, **kwargs):
                calls_seen.append(kwargs)
                if len(calls_seen) == 1:
                    tc = SimpleNamespace(
                        id='call_1',
                        function=SimpleNamespace(name='ha_get_state', arguments='{"entity_id":"light.nappali"}'),
                    )
                    return SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content='', tool_calls=[tc]))],
                        usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10),
                    )
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content='<think>ok</think>A nappali lámpa fel van kapcsolva.', tool_calls=None))],
                    usage=SimpleNamespace(prompt_tokens=30, completion_tokens=12),
                )

        class FakeSession:
            async def call_tool(self, name, args):
                return SimpleNamespace(
                    isError=False,
                    structuredContent={'state': 'on'},
                    content=[],
                )

        fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
        tool = SimpleNamespace(
            name='ha_get_state',
            description='Get entity state',
            inputSchema={'type': 'object', 'properties': {'entity_id': {'type': 'string'}}, 'required': ['entity_id']},
            annotations=SimpleNamespace(readOnlyHint=True),
        )
        stats = {'api_requests': 0, 'tool_calls': 0, 'input_tokens': 0, 'output_tokens': 0, 'cached_input_tokens': 0, 'mcp_seconds': 0.0, 'tools': [], 'action_started': False}
        answer = asyncio.run(api_backend.run_turn_chat(
            fake_client,
            FakeSession(),
            [tool],
            {'backend': 'local', 'model': 'qwen3:4b', 'base_url': 'http://127.0.0.1:11434/v1'},
            'You are helpful.',
            [{'role': 'user', 'content': 'Ég a nappali lámpa?'}],
            {'reasoning_effort': 'low'},
            stats,
        ))
        self.assertEqual(answer, 'A nappali lámpa fel van kapcsolva.')
        self.assertEqual(stats['api_requests'], 2)
        self.assertEqual(stats['tool_calls'], 1)
        self.assertEqual(stats['input_tokens'], 50)
        self.assertEqual(stats['output_tokens'], 22)

    def test_speech_pipeline_routes_local_backend(self):
        (self.root / 'assistant_backend.json').write_text(json.dumps({'backend': 'local'}), encoding='utf-8')
        history = [{'role': 'user', 'content': 'Szia'}, {'role': 'assistant', 'content': 'Szia!'}]
        with patch.object(pipeline, 'ROOT', self.root), \
             patch('ha_local_assist.handle', return_value=None), \
             patch('mini_timers.handle', return_value=None), \
             patch('ha_catalog_sync.handle', return_value=None), \
             patch('local_music.handle', return_value=None), \
             patch.object(api_backend, 'answer', return_value='Rendben.') as mock_answer:
            result = pipeline.answer('Mennyi az idő?', history=history)
        self.assertEqual(result, 'Rendben.')
        mock_answer.assert_called_once_with('Mennyi az idő?', history=history, backend='local')

    def test_local_model_catalog_allows_slash_and_colon_without_api_key(self):
        self.assertEqual(catalog._candidate({'id': 'hf.co/Qwen/Qwen3-4B:Q4_K_M'}, 'local'), 'hf.co/Qwen/Qwen3-4B:Q4_K_M')
        self.assertIsNone(catalog._candidate({'id': '../evil'}, 'local'))


if __name__ == '__main__':
    unittest.main()
