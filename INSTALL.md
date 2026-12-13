# Installing AudiobookAI Studio

[← Back to README](README.md)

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
Only Arch was tested locally. Install GPU drivers separately. Use a current
NVIDIA driver compatible with CUDA 12.4, or choose CPU explicitly. Allow at
least 3 GiB for CPU or 9 GiB for CUDA, plus the package cache, models and audio.

| Option | Behavior |
| --- | --- |
| `--dry-run` | Report hardware, missing packages and install plan without writing. |
| `--backend cpu` | Choose the CPU-only environment, including on NVIDIA machines. |
| `--backend cuda` | Choose CUDA 12.4 and require a working CUDA device. |
| `--models` | Also fetch missing Chatterbox weights (about 3 GB). |
| `--no-system` | Report missing system requirements without invoking sudo. |
| `--yes` | Approve installation of missing operating system packages. |
| `--no-desktop` | Skip the application menu entry. |
| `--no-launch` | Set up without opening Studio. |
| `--offline` | Use locally available Python, uv and cached wheels only. |

After setup, open **AudiobookAI Studio** from the application menu or run
`./audiobookai`. Unless you used `--models`, visit **Settings → Chatterbox models →
Download missing files**. Import a narrator using **Generate → Import WAV**, then
try one short section of a DRM-free EPUB. Run `./audiobookai doctor` for offline
checks. This tests imports, FFmpeg/AAC, Qt offscreen and GPU visibility. Missing
weights, narrator files and an unavailable cache drive are reported separately.
The check does not generate speech, open the queue or test audio playback.

### Existing installations and upgrades

Auto mode reuses the last managed profile, or checks `.venv-chatterbox` and then
`.venv` in that order. A failed legacy check stops setup. Explicitly choose
`--backend cpu` or `--backend cuda` to build a separate environment. A managed
profile lives under `.venv-studio/` with a directory per lock digest. Reruns check
the selected environment. The launcher switches only after verification. Failed
downloads can be retried by rerunning the command. Existing launchers created
manually at `~/.local/share/applications/audiobookai-studio.desktop` are backed up
with a `.pre-studio` suffix before replacement. The data directory follows
`XDG_DATA_HOME` when set. No user books, cache links or voice files are replaced.

To update, finish active jobs, close Studio, run `git pull --ff-only` and then
`./install.sh`. Keep the checkout in place. Virtual environments and shortcuts
contain absolute paths. For direct Python commands below use
`.venv-studio/current/bin/python` after automated setup.

## Manual setup (alternative)

Skip sections 0–4 if you used the installer.

## 0. Before you start

You will need:

- A Linux desktop and a terminal.
- Internet access to install Python packages and download Chatterbox model files on first use.
- A **DRM-free EPUB** you are permitted to convert.
- A **WAV reference recording** you are permitted to use as a narrator sample. This is not bundled in the repository.
- Sufficient storage for model dependencies, cached speech, chapter WAVs, and final M4Bs. Large books can create many intermediate files.

Studio runs on Python 3.11. **Use PySide6 6.11.2 rather than 6.12.0.** Long-running GUI sessions on the original developer machine repeatedly crashed with a native `none_dealloc` error under 6.12.0 and have shown substantially improved stability after downgrading to 6.11.2. This is a tested workaround, not a proven upstream root cause.

> **If AudiobookAI already runs on your computer:** Do **not** delete `.venv-chatterbox/`, `output/`, `books/`, or `voices/`, and do not blindly reinstall PyTorch. Skip to [Start the application](#5-start-the-application) using your existing virtual environment.

## 1. Install system tools

On **Arch Linux**:

```bash
sudo pacman -S --needed git uv ffmpeg
```

On other Linux distributions, install `git`, `ffmpeg` (including `ffprobe`), and a Python 3.11 environment manager such as `uv` using your distribution's instructions.

Confirm FFmpeg is available:

```bash
ffmpeg -version
ffprobe -version
```

For GPU generation, install and verify your graphics driver independently. On NVIDIA systems, `nvidia-smi` is a useful quick check. The appropriate PyTorch build depends on your driver and accelerator; see the [official PyTorch installation selector](https://pytorch.org/get-started/locally/).

## 2. Clone the repository

```bash
git clone https://github.com/howellg/AudiobookAI.git
cd AudiobookAI
```

Or, if you've already cloned it, just open the existing repository folder.

The project expects these folders at the repository root. They are local data folders and are intentionally Git-ignored:

```bash
mkdir -p books voices output
```

## 3. Create a Python 3.11 environment

The application works from the source checkout; no `pip install -e .` step is required. Its `pyproject.toml` is **dependency-only**, not a distributable Python wheel, because scripts rely on paths relative to this checkout.

```bash
uv python install 3.11
uv venv --python 3.11 .venv-chatterbox
```

Activate it using your shell.

**Fish (Arch/KDE users):**

```fish
source .venv-chatterbox/bin/activate.fish
```

**Bash/Zsh:**

```bash
source .venv-chatterbox/bin/activate
```

Confirm it is the correct environment:

```bash
python --version
python -c 'import sys; print(sys.executable)'
```

The executable should live inside the repository's `.venv-chatterbox/` directory.

## 4. Install Python dependencies

### Dependency manifest and locking

[`pyproject.toml`](pyproject.toml) declares the core GUI/EPUB/audio packages plus optional extras:

| Extra | Installs | Needed for |
| --- | --- | --- |
| Base | **PySide6==6.11.2**, EbookLib, Beautiful Soup, lxml, NumPy, SoundFile | Desktop application and EPUB processing |
| `tts` | `chatterbox-tts==0.1.7` and its upstream dependencies | Speech generation, Torch, TorchAudio |
| `mysql` | `mysql-connector-python`, `keyring` | Optional MySQL metadata mirror / credential storage |

The installer uses [CPU](installer/linux-cpu.txt) and [CUDA 12.4](installer/linux-cu124.txt)
requirements locks with SHA-256 hashes, including the optional MySQL client and
keyring. MySQL remains disabled by default. Python patch versions, drivers, OS
packages and model files are outside these locks. The following manual commands
are an alternative for custom environments and can resolve different dependencies.

### 4.1 Chatterbox, PyTorch, and audio generation

For a **fresh** environment, start with Chatterbox's upstream package, which installs its declared dependencies:

```bash
uv pip install chatterbox-tts
```

Chatterbox's upstream project recommends Python 3.11 and uses `from chatterbox.tts import ChatterboxTTS`. The local V7 engine uses that **original English Chatterbox class**, not the newer Turbo or Multilingual API.

**CUDA matters:** Installing a Python package does not guarantee you got a GPU-compatible PyTorch build. After installation, verify:

```bash
python -c 'import torch, torchaudio; print("torch:", torch.__version__); print("torch CUDA:", torch.version.cuda); print("GPU available:", torch.cuda.is_available())'
```

For an NVIDIA GPU, `GPU available: True` is what you want. If it is `False`, check the driver and follow the platform-specific instructions at https://pytorch.org/get-started/locally/ to install a **compatible pair** of PyTorch and TorchAudio packages. Avoid upgrading either independently without checking version compatibility.

**Important for existing users:** If you already have a functioning Chatterbox/CUDA setup, preserve it. The project contains some engine-specific memory and generation safeguards that should be regression-tested before upgrading its model stack.

### 4.2 Application dependencies

```bash
uv pip install 'PySide6==6.11.2' ebooklib beautifulsoup4 lxml numpy soundfile
```

**Why this version is pinned:** PySide6 6.12.0 and its matching Shiboken bindings were present during multiple long-running native `none_dealloc` / `SIGABRT` GUI crashes. PySide6 **6.11.2** has run materially longer without that failure on the development laptop. The cause is still unconfirmed, so avoid upgrading to 6.12.x until the issue is understood and retested.

For an **existing environment already using 6.12.0**, downgrade the Qt bindings without recreating the environment:

```bash
uv pip install 'PySide6==6.11.2'
uv pip check
```

The main `PySide6` package installs matching **PySide6-Addons**, **PySide6-Essentials**, and **shiboken6**. Some older environments also have optional `pyside6-pdf` or `pyside6-webengine` packages tied to PySide6 6.12.0. AudiobookAI does **not** use these extras. If `uv pip check` reports those specific version conflicts and you do not use these packages elsewhere in this environment, uninstall them:

```bash
uv pip uninstall pyside6-pdf pyside6-webengine
uv pip check
```

Check all installed Qt bindings match:

```bash
python -c 'import PySide6, shiboken6; print("PySide6:", PySide6.__version__, "Shiboken:", shiboken6.__version__)'
uv pip freeze | grep -iE 'pyside6|shiboken6'
```

**Optional MySQL mirror / credential storage:**

```bash
uv pip install mysql-connector-python keyring
```

You can omit both MySQL packages if you only want to generate audiobooks with SQLite. `keyring` enables optional desktop credential storage; otherwise enter the password in Settings or provide it through an environment variable.

Check the core imports:

```bash
python -c 'import PySide6, ebooklib, bs4, lxml, numpy, soundfile, torch, torchaudio; from chatterbox.tts import ChatterboxTTS; print("Core imports OK")'
```

### 4.3 Supply a narrator WAV

The default path expected by the V7 engine is:

```text
voices/british_narrator.wav
```

Place **your own** permitted WAV recording there if you want to use the default narrator. Alternatively, start the GUI and use **Generate → Import WAV** to add another narrator; choose that voice before queueing jobs.

A relatively clean sample with consistent narration, little background noise, and no music is a sensible starting point. WAV validation is performed during voice import. Reference audio is not included with the source checkout.

### 4.4 Add an EPUB

Place a DRM-free EPUB in `books/`, or import it from another local directory through the Library page. For example:

```text
books/novel.epub
```

There are no example copyrighted books in the repository.

## 5. Start the application

From the repository root:

```bash
./audiobookai
```

The application creates its local SQLite database under `output/audiobookai_studio.sqlite3` as needed.

The five primary pages are **Library**, **Generate**, **Queue**, **Review audio**, and **Settings**. For the first test:

1. Import a DRM-free EPUB through Library.
2. Inspect its section list in Generate; EPUB section numbers may include front matter and may not equal printed chapter numbers.
3. Choose a narrator WAV, then select a short section.
4. Queue and generate that section before processing a full book.
5. Check the completed chapter WAV and M4B in Review audio.

### Working in small batches and keeping completed parts

New parts are exported as `Book Name - Part(1).m4b`,
`Book Name - Part(2).m4b`, and so on. After the entire part is
**successfully exported and verified**, Studio saves a permanent receipt
in the local SQLite `completed_parts` metadata table. This receipt includes
the part number, exact EPUB sections, narrator snapshot, output location and
completion timestamp.

You can **delete a finished part from Queue** without deleting its audio
or losing its completed history. The Generate page lists saved parts; use
**Next unqueued** to move on without accidentally re-queueing completed
sections. The Review audio and full-book export pages also find completed
parts from these saved records after their queue rows are removed.

Failed or interrupted parts are **not** recorded as completed. Keep their
queue entries if you want to resume them using cached audio and their
frozen pronunciation snapshots. Old queue rows retain their original
filenames; files created before this feature are not renamed. For
older already-deleted parts, Studio attempts a one-time FFprobe validation of
old filenames with unambiguous EPUB section ranges; it does not assume a
missing or damaged M4B was completed.

`output/audiobookai_studio.sqlite3` is the permanent source of truth for
these receipts: include it in your metadata backups. You do not need to
keep dozens of **completed queue rows** to preserve part numbering.

**Do not use a 15-chapter overnight queue as your first installation test.** V2.10.1 does not download Chatterbox model weights implicitly. Download the model explicitly while connected, then test CUDA, voice-file parsing, and chapter boundaries with one short section.

### V2.14.2: Reliability and external bug-audit fixes

Metadata backup controls are restored to **Settings → Metadata backups**,
including Backup now, Verify latest, and Open backups folder. Automatic
backup remains best-effort before a conversion and no longer aborts a
job merely because a label was removed.

Studio is now single-instance per repository output folder. If a copy
is already open or a standalone converter is running, close or wait for
the existing process instead of launching a second one. The headless
runner's **--list** mode can inspect an active queue without marking
its running jobs interrupted. If Studio is presently generating audio,
wait until conversion is idle before restarting to load this release.

Expressive-mode narrator archives, persistent part receipts in the
chunk editor, per-mode part numbering/selection, read-along and
pronunciation handling, reviewed QC issues, mobile dashboard timeouts
and cache-index reconstruction have also been corrected. No cache
purge, automatic TTS regeneration or model reinstall is necessary.

### V2.14.1: Continue through all queued parts

On the desktop **Queue** page, choose **Start queue** to run through
every pending audiobook part automatically. The new **From selected**
control runs the selected queued part first and then continues through
the other queued parts. **Run ONE part only** is the explicit single-part
option. **Pause after part** ends continuous mode after the current M4B
finishes. The Queue page reports its current operating mode and logs
each automatic transition.

**Generate → Start queue immediately** only controls whether adding
parts launches generation immediately; disabling it does not prevent
continuous processing after you manually start the queue. Existing
queued parts and settings remain unchanged during the update, and
restarting Studio intentionally does not auto-resume GPU work.

### V2.14.0: Intelligent raw cache inventory and verified cleanup

In **Settings → Intelligent raw cache manager**, choose a verification
scope and minimum age, then select **Audit and preview**. The manager
identifies profiles by narrator/voice reference, effective Chatterbox
settings, dialogue/prose, saved chapter-index references and recent
usage. An older chunk is classified only when its exact cached key
can be verified; all unidentified and indexed files are protected.

The default cleanup scope only considers verifiable **pre-V2.10.0
standard-dialogue cache** with no saved index reference. There are
separate optional scopes for unreferenced dialogue or all verified
unreferenced WAVs (including reusable prose). Those files may still
be useful for future generation. No file is deleted until **Delete
verified candidates…** is confirmed, and every candidate is
revalidated in a separate process. Changing a filter invalidates
the preview. Never unplug MySSD during an audit or cleanup.

From V2.14.0 onward new recordings and reused cache chunks are
registered automatically in `output/cache_manager/catalog.sqlite3`,
which stores text hashes and acoustic settings, **not actual EPUB
content**. Existing chapter indexes are reconciled conservatively.
The indexed/unknown counts are not a measurement of obsolete
storage; old WAVs whose identity cannot be reconstructed are kept.

A cache operation lock prevents simultaneous conversion or another
cache operation, including standalone V7 and headless generation.
The cache manager never automatically deletes recordings; it does
not modify M4B files, assembled chapter WAVs, edited takes or
original EPUBs. The new metadata catalog is small enough to back
up separately if wanted, but is not part of the normal metadata
backup ZIP.

### V2.13.0: Automatic Quality Control after the queue

Automatic QC is enabled by default from the **Quality Control** page
and runs in a separate CPU subprocess after the last successful M4B
export of a queued session. It does not run during Chatterbox narration,
change files, or start on Studio launch. The existing WAV scanner uses
the installed `numpy` and `soundfile` dependencies.

The default pass checks chapter WAVs. Enable **Inspect available
individual speech chunks (slower)** for deeper per-chunk timing and
amplitude analysis, at the cost of extra SSD reads. Review and dismiss
issues from Quality Control; decisions live in the narrator's ignored
`quality_reports/review_state.json` file, separate from the scan
summary, and reset if underlying WAVs change.

The original ntfy.sh random topic and existing alert toggles are
preserved; an optional **automatic quality review needed** alert is
added to the Settings page. One generic alert is sent when an
automatic QC batch ends with unreviewed findings. Tailscale is not
required to receive this alert.

### V2.12.0: ntfy push alerts (no Tailscale needed on Android)

Studio can send outgoing HTTPS notifications to the hosted `ntfy.sh`
server for verified automatic-queue completion, conversion failures,
and missing external cache storage. This is optional and never affects
converter generation or the SQLite queue.

1. Install the **ntfy** Android app (Google Play or F-Droid).
2. Open **Settings → Android notifications** in Studio, and enable alerts.
3. Click **Copy ntfy topic** and subscribe to this name on **ntfy.sh**
   inside the Android ntfy app.
4. Click **Send test notification** once the phone is subscribed.
   A received test proves the push path works; the desktop status can
   separately confirm the server accepted the message.

You do **not** need Tailscale for notifications. Remote browser controls
still use the private Tailscale Serve address. The ntfy topic is a
high-entropy, randomly generated secret, saved with permissions 0600 in
ignored `output/ntfy.json`. Hosted ntfy.sh topics are accessible to
anyone who learns the topic name. Don't publish the topic, and avoid
using it for sensitive book titles, content or error logs; AudiobookAI
only sends generic status messages. No new Python dependencies,
systemd services, or incoming ports are required.

Notification errors, timeouts or an offline ntfy.sh service will not
pause or fail an audiobook conversion. Studio must be open for GUI
notifications. Existing audio and cache files are not modified.

### V2.11.0: Mobile dashboard over private Tailscale Serve

To control AudiobookAI remotely from Android, keep Studio running and open
**Settings → Mobile dashboard**. Enable the listener and copy the secret key.

On the laptop, while Tailscale is connected:

```fish
tailscale serve --bg 8765
tailscale serve status
```

Open the private HTTPS URL printed by the second command on your Android
phone, also signed into Tailscale. Paste the access key to connect. The
server listens only on **127.0.0.1:8765**, not your public IP.
**Never use Tailscale Funnel or public port forwarding.**

The dashboard can view current progress/ETA/logs, start, run only one part,
pause after a part, request a graceful stop, reorder/retry/clear jobs, and
add selected book sections with batch size/narrator/expressive delivery.
You can also upload EPUB files up to 24 MiB.

All calls are authenticated and executed on the Studio GUI thread. The
phone cannot run shell commands or open arbitrary files. No new pip packages
are required. Studio must remain open, and your laptop awake and on the
network. This version is not an always-on daemon and has no background push
notifications. To stop sharing use `tailscale serve off`; to revoke previous
phone sessions use **Regenerate access key** on the laptop.

### V2.10.5: Clear all conversion queue entries

Use **Queue → Clear entire queue…** to remove all pending, interrupted,
failed, and completed entries in one action instead of removing each
individual part. This is especially useful if you chose the wrong
**Sections per part** value when adding a book. The confirmation dialog
lists the number and status of affected parts and defaults to **No**.

Finish or safely stop any running conversion first. Bulk clearing refuses
to run while an active or stopping job exists, and the delete is performed
as a single SQLite transaction. This operation deletes **only queue
entries**, not the imported books, output M4Bs, chapter WAVs, cached TTS
audio, frozen pronunciation rules, permanent verified-completion ledger,
or the job-ID allocator. Unfinished sections can then be requeued with
the correct part size; verified finished sections remain in the
completed-parts history. Removed job definitions are not recoverable
from the Queue page without requeueing.

### V2.10.4: External SSD cache preflight and recovery

AudiobookAI checks `output/narration_cache_v2` **before** launching the
converter. If that directory is a symlink into an unmounted SSD, Studio
shows **Storage unavailable** and pauses the queue without marking the pending
part as failed or deleting any audio. Mount the original drive, verify the
symlink still points at the same cache, then click **Queue → Check storage
& resume**. The storage line also reports disk free space when mounted.
The headless queue runner makes this check before marking a job running.

You can enable **Auto-resume when SSD returns** on Queue to retry access
every 15 seconds while paused for an unavailable cache. This option is
**off by default** and does not start jobs merely because Studio opened.
**Pause after part** and **Stop safely** cancel a pending SSD-based restart.
Previously failed jobs still require **Retry selected**. The preflight
does not try to mount or repair drives and will never replace a dangling
cache symlink.

On Arch Linux, check the mount with:

```bash
findmnt /run/media/garret/MySSD
test -d /run/media/garret/MySSD/AudiobookAI/narration_cache_v2 && echo 'Cache ready'
```

### V2.10.3: Drag-and-drop queue display fix

V2.10.2's drag-and-drop could leave blank rows because Qt removed native
table cells after the application saved the reordered queue. V2.10.3 disables
the destructive native MoveAction and refreshes from SQLite when dragging
finishes. A blank row does **not** mean its queued job was deleted. Restart the
GUI after an active conversion finishes to load the fix. Do not interrupt
generation just to repair the display.

### V2.10.2: Persistent conversion queue order

The Queue page shows the execution order top to bottom. Drag a pending part below
the rest of a book, or use **Move up**, **Move down**, and **Move to end**. The
order is saved immediately to SQLite and mirrored to MySQL when connected.
Clear search and status filters before rearranging. The currently active job
cannot be moved or preempted; changes affect the next job selected after it
finishes. To continue with remaining queued parts after a manually selected
chapter, press **Start queue** while that chapter is running. Reordering does
not modify audio caches, frozen pronunciation rules, or output filenames.

### V2.10.1: Offline-first model setup

AudiobookAI's converter uses locally cached Chatterbox files by default and does not check the Hugging Face Hub when starting each queued part. You **must explicitly download the model before the first generation** on a fresh installation:

1. Connect to the internet and open **Studio → Settings → Chatterbox models**.
2. Click **Download missing files…** and wait for the "verified locally" message.
3. Click **Check local models** to verify the complete cache *without* accessing the internet.
4. You can then generate offline. **Refresh all model files…** deliberately redownloads approximately 3 GB from Hugging Face; use it only when needed.

The same maintenance operations are available from the repository root with your existing virtual environment active:

```bash
python scripts/audiobookai_models.py check       # Offline check, never downloads
python scripts/audiobookai_models.py download    # Explicit online fetch
python scripts/audiobookai_models.py refresh     # Explicit full online refresh
```

Generation sets `HF_HUB_OFFLINE=1` by default before importing Chatterbox/Hugging Face, including the headless queue runner. A missing model produces instructions to use the download action instead of hanging on network access. Your model cache usually lives under `~/.cache/huggingface/hub` unless you have configured Hugging Face cache environment variables. You can still override the default by explicitly launching with `HF_HUB_OFFLINE=0`; the Settings buttons are preferred for updates. Model downloads do not replace your EPUB files, speech cache, or completed M4Bs.

### Optional command-line check

Inspect a book's section numbers (does not synthesize speech):

```bash
python scripts/epub_to_audiobook_v7_studio.py inspect books/novel.epub
```

Convert only section 1 if it is a suitable test section (change the section number after inspecting):

```bash
python scripts/epub_to_audiobook_v7_studio.py convert books/novel.epub \
  --chapters 1 --output-name first_test
```

For an alternate narrator, add `--voice voices/my_narrator.wav`.

## 6. Optional: MySQL synchronization

**MySQL is not required.** The local SQLite database controls the queue, even if MySQL is offline. MySQL is a **one-way mirror** for querying metadata, not a second writeable source of truth.

If you have a local MySQL server, the repository contains `sql/setup_mysql.sql`. Before running it:

1. Open the script in your SQL client.
2. **Replace the placeholder password.** The script creates the database `audiobookai` and a dedicated user at `127.0.0.1`.
3. Execute the SQL using an account with permission to create the database and user.
4. In **Settings → MySQL**, enter the matching host (`127.0.0.1`), port (normally `3306`), database (`audiobookai`), username, and password.
5. Click **Connect & sync**.

For an existing MySQL deployment you may instead use credentials for an account that already has access to the `audiobookai` schema. The application's config deliberately **does not store the password in JSON**. You can enter it on launch, use an optional keyring, or set `AUDIOBOOKAI_MYSQL_PASSWORD` in the application's environment.

The GUI's MySQL sync uses a separate worker process. A working connection and stable operation should still be tested on your own machine; integration tests do not replace that test.

Never put real passwords in `sql/setup_mysql.sql`, source files, or a Git commit.

## 7. Optional: KDE Plasma application launcher

Automated setup already installs this shortcut. For manual setups only, create a desktop entry for your user. The following commands assume you cloned the repository to `~/AudiobookAI`:

```bash
mkdir -p ~/.local/share/applications
printf '%s\n' \
  '[Desktop Entry]' \
  'Version=1.0' \
  'Type=Application' \
  'Name=AudiobookAI Studio' \
  'Comment=Local EPUB-to-audiobook converter' \
  "Exec=$HOME/AudiobookAI/.venv-chatterbox/bin/python $HOME/AudiobookAI/scripts/audiobook_gui_v2.py" \
  "Path=$HOME/AudiobookAI" \
  'Icon=audio-headphones' \
  'Terminal=false' \
  'Categories=AudioVideo;Audio;' \
  'StartupNotify=true' \
  > ~/.local/share/applications/audiobookai-studio.desktop
```

Then refresh KDE's application database if the command is available:

```bash
kbuildsycoca6
```

Find **AudiobookAI Studio** in KDE's Application Launcher and pin it to the task manager if desired.

**Other checkout location?** Edit `Exec=` and `Path=` to your actual absolute paths. The `.desktop` file is a launcher for your existing Python environment, **not** a compiled standalone application.

## 8. Run tests

```bash
python -m unittest discover -s tests -v
```

The tests exercise the database, queue, voice paths, caching, quality checks, editing, and simulated recovery. They do not validate a live GPU conversion or a live MySQL server.

## 9. Files, storage, and upgrades

The following folders are created on your machine and ignored by Git:

```text
books/                          Local EPUBs
voices/                         Narrator WAVs and hidden queued-voice snapshots
output/audiobooks/              Chapter WAVs and finished M4B files
output/narration_cache_v2/      Raw WAV speech chunks
output/audiobookai_studio.sqlite3  SQLite queue, completed parts and library
```

To update a Git checkout **without changing the audio/cache folders**:

```bash
cd ~/AudiobookAI
git status
# Back up locally modified source files before merging updates.
git pull --ff-only
```

Before any significant upgrade, close active conversions and back up the SQLite database, your narrator WAVs, and edited-take metadata. Do not delete `output/` or `voices/` to fix a Git problem.

**Cache cleanup:** Settings now provides a verified catalog-based inventory and explicit confirmation-only deletion. Existing index references and unclassified WAVs are protected. Removing even verified unreferenced audio may require later GPU regeneration; review the profile and minimum-age filters carefully.

## 10. Troubleshooting

| Symptom | What to check |
| --- | --- |
| `ModuleNotFoundError` or "Install inside your venv" | Activate `.venv-chatterbox` and confirm `sys.executable`; install the missing library in that environment. |
| CUDA unavailable / CPU generation is extremely slow | Verify `nvidia-smi`, `torch.cuda.is_available()`, and matching Torch/TorchAudio installations. |
| Missing narrator sample | Place your WAV in `voices/` or import/select an alternate WAV through Generate. |
| EPUB chapters incorrectly grouped | Run `inspect` and check section numbering. EPUB structures vary; do not assume every XHTML file is one chapter. |
| Missing Chatterbox model files / cannot generate offline | In V2.10.1 open **Settings → Chatterbox models → Download missing files…** while connected. Use **Check local models** to verify offline readiness; normal conversion does not download automatically. |
| MySQL offline or sync pending | SQLite still holds the local queue. Check server availability, credentials, and `sql/setup_mysql.sql`; do not delete the SQLite database. |
| `none_dealloc` / `SIGABRT` native GUI crash | Check for **PySide6 / Shiboken 6.12.x**. Pin the matched stack to **6.11.2** as shown in §4.2. The downgrade improved long-run stability on the development machine but is not a confirmed root-cause fix. Check for a surviving converter process before resuming an existing job; the Qt-free headless runner is available for unattended work. Save the traceback and exact versions. |
| Reused audio has the wrong narrator | Confirm the job narrator and voice snapshot, and avoid changing reference WAVs mid-job. |
| Resume seems to skip chapters | The backend recognizes already completed chapter WAVs and compatible cached speech. Check the output folder and chapter index before deleting anything. |
| Disk usage grows | Raw chunk caches and chapter WAVs can be large; preview cleanup in Settings only after you no longer need to resume or rebuild. |

For useful debugging details:

```bash
python --version
python -c 'import torch, PySide6; print("PyTorch", torch.__version__, "PySide6", PySide6.__version__, "CUDA", torch.cuda.is_available())'
ffmpeg -version
```

When filing a bug report, **redact passwords, credentials, private filenames, and copyrighted content**. Do not upload voice samples or full audiobooks.

## 11. Current scope

The project's [MIT license](LICENSE) applies only to original source and documentation. It does not give permission to redistribute book content, reference narrator voices, generated audiobooks, or third-party models. The `pyproject.toml` is a dependency manifest, **not** a ready-to-distribute standalone package.

This repository presently documents a **Linux source install**, not a universal turnkey installer. AMD ROCm, Windows, macOS and distributable AppImage packaging are not yet validated or shipped in this source archive.

[← Back to README](README.md)

## V2.5 pronunciation dictionaries

Open the **Pronunciation** sidebar page after importing an EPUB. Add a global
rule or select **Specific book** to override a term for just that title.
For compatibility, no new Python dependencies are needed.

Each newly queued part saves its pronunciation snapshot under
`output/pronunciation/jobs/`. These files are deliberately not included in
public Git repositories, but **must be backed up** if you plan to rebuild
archival chapter audio later. Editing a rule does not alter existing jobs;
re-queue a new part if you want updated pronunciation, and keep a separate
backup before regenerating chapters that already exist.
