# Maintaining the Linux locks

The installer runs on glibc x86-64 with Python 3.11 inside the managed environment.
Both profiles include the TTS and optional MySQL client extras from pyproject.toml.
PyPI Torch 2.6.0 for Linux x86-64 uses CUDA 12.4. The CPU profile routes only the
PyTorch ecosystem through uv's CPU backend. Do not mix the two lockfiles.

To refresh, use uv 0.13.9 and a clean checkout on this target platform.
The existing output files act as version preferences. For intentional upgrades,
change the corresponding constraints and use uv's upgrade-package option.

```bash
uv pip compile pyproject.toml --extra tts --extra mysql --python 3.11 --generate-hashes --no-header --no-annotate -o installer/linux-cu124.txt
uv pip compile pyproject.toml --extra tts --extra mysql --python 3.11 --generate-hashes --no-header --no-annotate --torch-backend cpu -o installer/linux-cpu.txt
```

Review the resulting diff for unexpected sources or version changes. Test each
profile using `./install.sh --backend cpu --no-launch --no-desktop` or
`./install.sh --backend cuda --no-launch --no-desktop` in a disposable checkout.
Then run `./audiobookai doctor` and the offline regression suite with the selected
Python. For runtime changes, verify a short real sample with locally cached models.
Perth 1.0 imports pkg_resources and can silently disable its watermark class when
setuptools is missing. The smoke check explicitly checks that class.

The bootstrap URL and digest in install.py identify the uv wheel for Linux x86-64.
When changing uv versions, update both together and exercise the download path
without uv on PATH. System packages, Python patch versions and external model
weights are outside the wheel locks.
