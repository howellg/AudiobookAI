# Maintaining the Linux locks

For normal installation or upgrades, follow [INSTALL.md](../INSTALL.md).
This guide covers dependency changes for Studio 3.1 on glibc 2.34+ Linux x86-64.

## Runtime profiles

Both locks use Python 3.11 and include the `tts` and `mysql` extras from
[pyproject.toml](../pyproject.toml). Both pin Chatterbox TTS 0.1.7 and
PySide6 6.11.2. Keep the two Torch distributions separate.

| Installer option | Lock | Torch and TorchAudio | Packages |
| --- | --- | --- | --- |
| `--backend cpu` | [linux-cpu.txt](linux-cpu.txt) | 2.6.0+cpu from uv's CPU backend | 128 |
| `--backend cuda` | [linux-cu124.txt](linux-cu124.txt) | 2.6.0 from PyPI with CUDA 12.4 | 142 |

[install.py](install.py) selects a separate directory under `.venv-studio/`
based on the profile and lock digest. It checks the candidate before replacing
the `current` symlink. Auto mode can also select an existing legacy environment.
Use explicit profiles in clean checkouts to exercise the locks.

## Refresh the locks

To refresh, use uv 0.13.9 and a clean checkout on this target platform.
The existing output files act as version preferences. For intentional upgrades,
change the corresponding constraints and use uv's upgrade-package option.

```bash
uv pip compile pyproject.toml --extra tts --extra mysql --python 3.11 --generate-hashes --no-header --no-annotate -o installer/linux-cu124.txt
uv pip compile pyproject.toml --extra tts --extra mysql --python 3.11 --generate-hashes --no-header --no-annotate --torch-backend cpu -o installer/linux-cpu.txt
```

Review the diff for unexpected sources or version changes. When changing uv,
update the bootstrap wheel URL and digest in `install.py` together. Exercise the
download path without uv on `PATH`. System packages, drivers, Python patch
versions and model weights are outside the wheel locks.

## Verify a change

In a disposable checkout with system prerequisites installed, run the following.
Repeat in a separate checkout with `--backend cuda` on an NVIDIA machine.

```bash
./install.sh --backend cpu --no-system --no-launch --no-desktop
./install.sh --offline --no-launch --no-desktop
./audiobookai doctor
```

[check.py](check.py) checks `PySide6.QtCore.__version__` and `qVersion()` against
6.11.2, starts Qt offscreen and checks FFmpeg, AAC, imports and the selected
backend during setup. Perth imports `pkg_resources`, so both locks include
`setuptools==80.9.0`. Keep the check that `PerthImplicitWatermarker` is callable.
An import alone can succeed when the class is unavailable.

The standalone `doctor` reports the detected device. Missing model files,
narrator WAVs and cache storage warnings can appear alongside a successful
software check. Run the [offline suite](../docs/CODE_GUIDE.md#tests-and-suggested-workflow)
and generate a short real sample with cached weights to check synthesis.
The [Ubuntu CPU workflow](../.github/workflows/installer.yml) also validates
the desktop entry with `desktop-file-validate`.
