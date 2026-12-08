"""Compare 18-, 22-, and 26-word chunks with fresh speech and isolated outputs."""
import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import random
import time
from unittest.mock import patch

from audiobookai_cache_manager import operation_lock
from audiobookai_headless import active_converter_pids
from audiobookai_models import load_chatterbox
import epub_to_audiobook_v7_studio as converter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--text', type=Path, required=True, help='UTF-8 sample passage, 50–400 words')
    parser.add_argument('--voice', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='New directory for samples and results')
    parser.add_argument('--repeats', type=int, default=2, choices=range(1, 6))
    args = parser.parse_args()
    text = args.text.read_text(encoding='utf-8').strip()
    if not 50 <= len(text.split()) <= 400:
        parser.error('Use a sample of 50–400 words')
    if active_converter_pids():
        parser.error('Pause generation and wait for the converter to exit before benchmarking')
    converter.ACTIVE_VOICE = args.voice.resolve()
    engine = converter.load_engine()
    import torch
    import torchaudio
    args.output.mkdir(parents=True, exist_ok=False)
    results = []
    with operation_lock(), patch.object(engine, 'operation_busy', return_value=False):
        model = load_chatterbox(engine.DEVICE)
        # Exclude one-time model/voice preparation and warm-up from comparisons.
        engine.capped_generate(model, 'The traveller paused beside the open gate.')
        for repeat in range(args.repeats):
            limits = [18, 22, 26]
            random.Random(repeat).shuffle(limits)
            for limit in limits:
                chunks = engine.make_chunks(text, max_words=limit)
                torch.manual_seed(1234 + repeat)
                if torch.cuda.is_available():
                    torch.cuda.synchronize()
                    torch.cuda.reset_peak_memory_stats()
                clips = []
                log = io.StringIO()
                started = time.perf_counter()
                with redirect_stdout(log):
                    for chunk in chunks:
                        clips.append(engine.generate_cached(model, chunk.text, model.sr,
                                                           force=True, cache_write=False))
                    audio, _ = engine.assemble(chunks, clips, model.sr)
                seconds = time.perf_counter() - started
                audio_seconds = audio.shape[-1] / model.sr
                filename = f'limit_{limit}_trial_{repeat + 1}.wav'
                torchaudio.save(str(args.output / filename), audio, model.sr)
                (args.output / filename.replace('.wav', '.log')).write_text(log.getvalue())
                result = {'word_limit': limit, 'trial': repeat + 1, 'chunks': len(chunks),
                          'generation_seconds': seconds, 'audio_seconds': audio_seconds,
                          'words_per_second': len(text.split()) / seconds,
                          'realtime_speed': audio_seconds / seconds,
                          'failed_attempts': log.getvalue().count(' failed:'),
                          'peak_allocated_MiB': (torch.cuda.max_memory_allocated() / 1024**2
                                                 if torch.cuda.is_available() else None)}
                results.append(result)
                (args.output / 'results.json').write_text(json.dumps(results, indent=2))
                print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
