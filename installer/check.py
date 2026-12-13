"""Offline smoke check. Never open the production database or load model weights."""
from pathlib import Path
import os
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def check(profile):
    if sys.version_info[:2] != (3, 11):
        raise RuntimeError('Studio requires Python 3.11.')
    print(f'Python {sys.version.split()[0]} · {sys.executable}', flush=True)
    for tool in ('ffmpeg', 'ffprobe'):
        if not shutil.which(tool):
            raise RuntimeError(f'{tool} missing. Install FFmpeg with FFprobe.')
        subprocess.run([tool, '-version'], stdout=subprocess.DEVNULL, check=True)
    encoders = subprocess.check_output(['ffmpeg', '-hide_banner', '-encoders'], text=True)
    if not any(row.split()[1:2] == ['aac'] for row in encoders.splitlines()):
        raise RuntimeError('This FFmpeg build lacks the AAC encoder needed for M4B.')
    os.environ.update(HF_HUB_OFFLINE='1', QT_QPA_PLATFORM='offscreen',
                      PYTHONDONTWRITEBYTECODE='1', DO_NOT_TRACK='1')
    sys.path.insert(0, str(ROOT / 'scripts'))
    from PySide6.QtCore import __version__ as binding_version, qVersion
    if binding_version != '6.11.2' or qVersion() != '6.11.2':
        raise RuntimeError(f'Expected PySide6 and Qt 6.11.2, found {binding_version} and {qVersion()}.')
    from PySide6.QtWidgets import QApplication
    from PySide6.QtMultimedia import QMediaPlayer
    import audiobook_gui_v2
    import audiobookai_planner_ui
    import ebooklib.epub
    import bs4
    import lxml.etree
    import soundfile
    app = QApplication([])
    app.processEvents()
    print('Studio, Qt, EPUB, FFmpeg and audio imports passed.', flush=True)
    import torch
    import torchaudio
    from chatterbox.tts import ChatterboxTTS
    from perth import PerthImplicitWatermarker
    if not callable(PerthImplicitWatermarker):
        raise RuntimeError('Chatterbox watermark support failed to load. Check Perth and setuptools.')
    from audiobookai_cache import cache_preflight
    from audiobookai_models import check_local_models
    if profile == 'cpu' and torch.version.cuda is not None:
        raise RuntimeError('Expected a CPU build of PyTorch.')
    if profile == 'cu124' and (torch.version.cuda != '12.4' or not torch.cuda.is_available()):
        raise RuntimeError('CUDA 12.4 is unavailable. Check NVIDIA drivers or use --backend cpu.')
    # No model or tensor allocation on a GPU that may be narrating another book.
    device = torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU'
    print(f'Torch {torch.__version__} · TorchAudio {torchaudio.__version__} · {device}')
    report = cache_preflight(ROOT / 'output' / 'narration_cache_v2')
    print(('' if report.ready else 'Storage warning: ') + report.detail)
    _, missing = check_local_models()
    if missing:
        print(f'{len(missing)} model files missing. Use Settings → Chatterbox models → Download missing files.')
    else:
        print('All Chatterbox model files found locally.')
    if not any((ROOT / 'voices').glob('*.wav')):
        print('Before narrating, use Generate → Import WAV to choose a narrator.')
    print('Studio software checks passed.')


if __name__ == '__main__':
    try:
        check(sys.argv[1])
    except Exception as exc:
        sys.exit(f'Check failed: {type(exc).__name__}: {exc}')
