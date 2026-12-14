# Installing AudiobookAI Studio 3.2

[Studio guide](README.md) · [Upgrade](#existing-installations-and-upgrades) · [Troubleshooting](#troubleshooting)

## Automated Linux setup

Use an x86-64 Linux desktop with glibc 2.34 or newer, Bash, Git and system
Python 3.9 or newer. Run as your desktop user. The installer provisions Python
3.11 for Studio and can download a checksum-verified copy of uv into this checkout.

```bash
git clone https://github.com/howellg/AudiobookAI.git
cd AudiobookAI
./install.sh
```

If already cloned, use the last command in that folder. You can start from
Fish, Bash or Zsh. Activation is unnecessary. The installer checks FFmpeg,
FFprobe and Qt libraries, shows missing package commands and asks before using
sudo. Package mappings cover Arch, Debian, Ubuntu, Linux Mint and Fedora.
Both profiles were checked on Arch Linux. The CPU installer also passed Ubuntu
CI with system prerequisites already installed. Install GPU drivers separately. Use a current
NVIDIA driver compatible with CUDA 12.4, or choose CPU explicitly. Allow at
least 3 GiB for CPU or 9 GiB for CUDA, plus the package cache, models and audio.

| Option | Behavior |
| --- | --- |
| `--backend auto` | Default. Reuse the selected setup, or choose CUDA on a fresh install when `nvidia-smi` reports a device. Otherwise use CPU. |
| `--dry-run` | Report hardware, missing packages and install plan without writing. |
| `--backend cpu` | Choose the CPU-only environment, including on NVIDIA machines. |
| `--backend cuda` | Choose CUDA 12.4 and require a working CUDA device. |
| `--models` | Also fetch missing Chatterbox weights (about 3 GB). |
| `--no-system` | Report missing system requirements without invoking sudo. |
| `--yes` | Approve installation of missing operating system packages. |
| `--no-desktop` | Skip the application menu entry. |
| `--no-launch` | Set up without opening Studio. |
| `--offline` | Use locally available Python, uv and cached wheels only. |

For a new installation with model downloads and no automatic launch, run
`./install.sh --models --no-launch`. The `--offline` and `--models` options
cannot be combined. Offline installation needs a local Python 3.11 runtime,
the expected uv version and any missing wheels in the local cache.

## First launch

After setup, open **AudiobookAI Studio** from the application menu or run
`./audiobookai`. Unless you used `--models`, visit **Settings → Chatterbox models →
Download missing files**. Import a narrator using **Generate → Import WAV**, then
try one short section of a DRM-free EPUB. Run `./audiobookai doctor` for offline
checks. This tests imports, FFmpeg/AAC, Qt offscreen and GPU visibility. Missing
weights, narrator files and an unavailable cache drive are reported separately.
The check does not generate speech, open the queue or test audio playback.

1. Import an EPUB in **Library**. Check its reading order in **Generate**.
2. Choose your narrator and turn off **Start queue immediately**. Select one
   short section and click **Add selection to queue**.
3. In **Queue**, select that job and click **Run ONE part only**. This avoids
   starting any earlier pending books. Open **Narration Insights** above the log
   to see fresh generation speed and cache reuse.
4. Choose **Review audio → Play selected M4B** to listen. Then use
   [Book Planner](README.md#plan-a-book-in-studio-3) to split longer books by
   estimated listening time. Check the queue before starting an overnight run.

## Existing installations and upgrades

Finish active conversions and close Studio before updating. Back up the
[local files](#files-to-keep) you need. In your checkout, run `git status --short`
and review any local edits. When the working tree is clean and you are on
`main`, run the following commands from the repository root.

```bash
git pull --ff-only
./install.sh --no-launch
./audiobookai doctor
./audiobookai
```

For a source archive without Git, the pull command does not apply. **Generate → Check for updates**
compares the loaded EPUB with the file on disk. It does not update Studio.

Auto mode reuses the last managed profile, or checks `.venv-chatterbox` and then
`.venv` in that order. A failed legacy check stops setup. Explicitly choose
`--backend cpu` or `--backend cuda` to build a separate environment. A managed
profile lives under `.venv-studio/` with a directory per lock digest. Reruns check
the selected environment. The launcher switches only after verification. Failed
downloads can be retried by rerunning the command. Existing launchers created
manually at `~/.local/share/applications/audiobookai-studio.desktop` are backed up
with a `.pre-studio` suffix before replacement. The data directory follows
`XDG_DATA_HOME` when set. Setup leaves your books, cache links and voice files in place.

If you pulled V3.1 into an existing checkout, `./audiobookai` can launch
from `.venv-chatterbox` or `.venv` even before running setup. The desktop
shortcut and `.venv-studio/current` link are created by setup. Keep the
checkout in place because shortcuts and environments use absolute paths.

## Files to keep

| Location | What it holds |
| --- | --- |
| `books/` or the original EPUB location | Source files referenced by queued jobs |
| `voices/` | Narrator WAVs and hidden alternate voice snapshots |
| `output/audiobookai_studio.sqlite3` | Library, queue, progress and completed-part receipts |
| `output/pronunciation/` | Dictionary, frozen job rules and desktop and remote section fingerprints |
| `output/audiobooks/` | Chapter audio, manifests, edited takes and exports |
| `output/narration_cache_v2/` | Raw speech chunks for reuse and offline rebuilds. Back up the target of an external link. |
| `output/diagnostics/` | Job logs and local Narration Insights summaries |
| `~/.cache/huggingface/hub/` | Default model cache, unless redirected by Hugging Face settings |

The installer keeps environments in `.venv-studio/`. They can be recreated.
The queue and recordings live separately. Deleting the queue database loses
the permanent completion history, even if the M4B files remain.

## Command-line checks

After automated setup, run these from the repository root. No shell activation
is needed. Substitute your own filename and choose sections after inspection.

```bash
.venv-studio/current/bin/python scripts/audiobookai_models.py check
.venv-studio/current/bin/python scripts/epub_to_audiobook_v7_studio.py inspect books/novel.epub
.venv-studio/current/bin/python scripts/audiobookai_headless.py --list
```

See [model management](README.md#model-downloads-and-offline-use) for online
downloads and [the converter guide](README.md#command-line-converter) for export
examples. To run tests, follow the [developer guide](docs/CODE_GUIDE.md#tests-and-suggested-workflow).

## Manual setup (alternative)

Skip this section if automated setup worked. For a custom installation, supply
FFmpeg with AAC and FFprobe, the required Qt libraries, Python 3.11 and uv
0.13.9. See [the package mappings](installer/install.py) for platform-specific
libraries. Use a fresh checkout without an existing environment. The examples
below use the same locked dependencies as the installer.

```bash
mkdir -p books voices output
uv venv --python 3.11 .venv-chatterbox
```

Choose **one** command for the new environment. `uv pip sync` removes packages
outside the lock. Do not run these commands against an existing setup.

```bash
# CPU
uv pip sync --python .venv-chatterbox/bin/python --strict --require-hashes --no-build --torch-backend cpu installer/linux-cpu.txt
```

```bash
# NVIDIA CUDA 12.4
uv pip sync --python .venv-chatterbox/bin/python --strict --require-hashes --no-build installer/linux-cu124.txt
```

Run `./audiobookai doctor`, check the reported device and start with
`./audiobookai`. Use `.venv-chatterbox/bin/python` in place of
`.venv-studio/current/bin/python` for manual installs. To add the desktop
shortcut later, run `./install.sh --no-launch`. Setup verifies this environment
before selecting it.

### Dependency manifest and locking

[pyproject.toml](pyproject.toml) declares the direct dependencies. The
[CPU](installer/linux-cpu.txt) and [CUDA](installer/linux-cu124.txt) locks
include transitive dependencies, the TTS engine, MySQL client and keyring.
MySQL remains disabled by default. The locks cover Python packages, while the
Python patch version, graphics driver and model weights are managed separately.
See [maintaining the locks](installer/README.md) for regeneration instructions.

## Optional MySQL synchronization

**MySQL is not required.** The local SQLite database controls the queue, even if MySQL is offline. MySQL is a **one-way mirror** for querying metadata, not a second writeable source of truth.

If you have a local MySQL server, the repository contains `sql/setup_mysql.sql`. Before running it:

1. Open a private copy of the script in your SQL client.
2. **Replace the placeholder password.** The script creates the database `audiobookai` and a dedicated user at `127.0.0.1`.
3. Execute the SQL using an account with permission to create the database and user.
4. In **Settings → MySQL**, enter the matching host (`127.0.0.1`), port (normally `3306`), database (`audiobookai`), username, and password.
5. Click **Connect & sync**.

For an existing MySQL deployment you may instead use credentials for an account that already has access to the `audiobookai` schema. The application's config deliberately **does not store the password in JSON**. You can enter it on launch, use an optional keyring, or set `AUDIOBOOKAI_MYSQL_PASSWORD` in the application's environment.

The GUI's MySQL sync uses a separate worker process. A working connection and stable operation should still be tested on your own machine; integration tests do not replace that test.

Never put real passwords in `sql/setup_mysql.sql`, source files, or a Git commit.

## Troubleshooting

Run `./audiobookai doctor` first. A passing software check can still report
missing model files, a missing narrator or an unavailable cache volume.

| Symptom | Next step |
| --- | --- |
| The installer reports missing system libraries | Review `./install.sh --dry-run`. Install the listed packages or allow the installer to request them. Drivers are separate. |
| Studio cannot find Python or a dependency | Run `./install.sh --no-launch`. If legacy verification fails, choose `--backend cpu` or `--backend cuda` to build an isolated environment. |
| The installer reports a hash mismatch | Stop and verify the checkout and package source. Keep hash checking enabled. |
| Studio runs on CPU unexpectedly | Check `nvidia-smi` and the device reported by `./audiobookai doctor`. After fixing the driver, run `./install.sh --backend cuda --no-launch`. |
| Chatterbox fails to load Perth | Both locks include `setuptools==80.9.0` for `pkg_resources`. Use a managed profile to avoid a missing watermarker. |
| Qt aborts with `none_dealloc` | The installer pins PySide6 and Qt 6.11.2 after long-run crashes with 6.12.0. Check for a surviving converter before restarting. |
| Models are missing offline | While connected, use **Settings → Chatterbox models → Download missing files**. Confirm with **Check local models**. |
| No narrator is available | Import a WAV through **Generate → Import WAV**, or supply `voices/british_narrator.wav` for the default voice. |
| An EPUB changed after queueing | Review [EPUB revisions](README.md#updating-an-ongoing-serial). Restore the source or queue the reviewed replacement. |
| The external cache is unavailable | Mount the original drive and use **Queue → Check storage & resume**. Keep the cache link intact. |
| The application menu entry is missing | Run `./install.sh --no-launch` without `--no-desktop`. Check the applications directory under `XDG_DATA_HOME` or `~/.local/share`. |
| MySQL is offline | Check server credentials and connectivity. SQLite remains authoritative. |

For bug reports, include your OS, the failing command and redacted diagnostic
output. Leave out credentials, private paths, book text and voice recordings.
