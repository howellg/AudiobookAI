"""GPU-free smoke tests for V7 recovery and editor non-cache-overwrite rules."""
from __future__ import annotations
import hashlib
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import torch
import torchaudio as ta

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))


class EngineRecoveryTests(unittest.TestCase):
    """Exercise V7 retry behavior without loading real model weights."""
    @classmethod
    def setUpClass(cls):
        """Install fake Chatterbox imports so recovery tests run without loading the real model."""
        cls.original = {key: sys.modules.get(key) for key in ('chatterbox', 'chatterbox.tts')}
        chatterbox = types.ModuleType('chatterbox')
        chatterbox.__path__ = []
        tts = types.ModuleType('chatterbox.tts')
        tts.ChatterboxTTS = type('ChatterboxTTS', (), {})
        sys.modules.setdefault('chatterbox', chatterbox)
        sys.modules.setdefault('chatterbox.tts', tts)
        spec = importlib.util.spec_from_file_location('v7_test_stub', str(Path(__file__).resolve().parents[1] / 'scripts' / 'test_five_minutes_v7_smooth.py'))
        cls.engine = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.engine
        spec.loader.exec_module(cls.engine)

    @classmethod
    def tearDownClass(cls):
        """Restore the Python import table after the engine test class completes."""
        sys.modules.pop('v7_test_stub', None)
        for key, value in cls.original.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value

    def test_prepared_voice_is_reused_and_invalidated_when_reference_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            voice = Path(directory) / 'voice.wav'
            voice.write_bytes(b'voice')
            inference = Mock()
            model = types.SimpleNamespace(t3=types.SimpleNamespace(inference=inference), conds=None)
            def prepare(*args, **kwargs):
                model.conds = object()
            model.prepare_conditionals = Mock(side_effect=prepare)
            model.generate = Mock(return_value=torch.zeros(1, 240))
            with patch.object(self.engine, 'VOICE_FILE', voice):
                self.engine.capped_generate(model, 'Narration.')
                self.engine.capped_generate(model, '"Dialogue."')
                self.assertEqual(model.prepare_conditionals.call_count, 1)
                self.assertIs(model.t3.inference, inference)
                self.assertIsNone(model.generate.call_args.kwargs['audio_prompt_path'])
                voice.write_bytes(b'changed reference')
                self.engine.capped_generate(model, 'Another sentence.')
                self.assertEqual(model.prepare_conditionals.call_count, 2)
                model.generate.side_effect = RuntimeError('simulated GPU failure')
                with self.assertRaises(RuntimeError):
                    self.engine.capped_generate(model, 'A failed attempt.')
                self.assertIs(model.t3.inference, inference)
                model.generate.side_effect = None
                self.engine.capped_generate(model, 'Retry.')
                self.assertEqual(model.prepare_conditionals.call_count, 3)

    def test_chunk_limits_preserve_text_and_apply_to_sentence_splitting(self):
        text = ' '.join(f'word{i}' for i in range(80)) + '.'
        for limit in (18, 22, 26):
            chunks = self.engine.make_chunks(text, max_words=limit)
            self.assertTrue(all(len(chunk.text.split()) <= limit for chunk in chunks))
            self.assertEqual(' '.join(chunk.text for chunk in chunks), text)
        self.assertEqual(self.engine.make_chunks(text), self.engine.make_chunks(text, max_words=22))

    def test_failed_short_phrase_is_retried_and_split_automatically(self):
        """Prove an overlong chunk is split and a forced editor take leaves the shared cache untouched."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            with patch.object(self.engine, 'CACHE_DIR', path):
                with patch.object(self.engine, 'cache_key', side_effect=lambda t: hashlib.sha256(t.encode()).hexdigest()[:24]):
                    calls = []
                    def pretend(_model, text):
                        """Simulate a model that rejects multiword chunks to exercise recursive fallback."""
                        calls.append(text)
                        if len(text.split()) > 1:
                            raise self.engine.OverlongGeneration('simulated limit')
                        return torch.full((1, 24000//2), .15)
                    with patch.object(self.engine, 'capped_generate', side_effect=pretend):
                        metrics = {}
                        audio = self.engine.generate_cached(object(), 'failing phrase', 24000, metrics=metrics)
                        self.assertEqual(metrics, {'source': 'recovered', 'retries': 2})
                        cached = {}
                        self.engine.generate_cached(object(), 'failing phrase', 24000, metrics=cached)
                        self.assertEqual(cached, {'source': 'cached'})
                        self.assertGreater(audio.shape[-1], 24000)
                        self.assertIn('failing', calls)
                        cache = path / (self.engine.cache_key('failing phrase') + '.wav')
                        self.assertTrue(cache.is_file())
                        before = cache.read_bytes()
                        # Editor take: force fresh audio but never overwrite the shared cache.
                        edited = self.engine.generate_cached(object(), 'failing phrase', 24000,
                                                             force=True, cache_write=False)
                        self.assertEqual(before, cache.read_bytes())
                        self.assertEqual(edited.shape, audio.shape)

if __name__ == '__main__':
    unittest.main()
