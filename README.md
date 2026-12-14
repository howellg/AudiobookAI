# AudiobookAI Studio 3.2.0

Turn a DRM-free EPUB into chapter-marked M4B audiobooks on your Linux desktop.
Studio uses Chatterbox TTS with the V7 Smooth narration engine. You can queue
a book in parts, resume from saved audio and repair individual passages.

[Install or upgrade](INSTALL.md) · [Book Planner](#plan-a-book-in-studio-3) · [Narration Insights](#narration-insights) · [Troubleshooting](INSTALL.md#troubleshooting) · [Changelog](CHANGELOG.md) · [Code guide](docs/CODE_GUIDE.md)

## Getting started on Linux

On an x86-64 Linux desktop with glibc 2.34+, Bash, Git and Python 3.9 or newer, run as your normal user:

```bash
git clone https://github.com/howellg/AudiobookAI.git
cd AudiobookAI
./install.sh
```

Already have a checkout? Follow [the upgrade steps](INSTALL.md#existing-installations-and-upgrades). Setup checks an existing
environment first. New installations use Python 3.11, select NVIDIA CUDA 12.4 or CPU,
verify package hashes and create an application menu entry. To preview without changes,
run `./install.sh --dry-run`. See [installation options](INSTALL.md#automated-linux-setup).

Open **AudiobookAI Studio** from your application menu or run `./audiobookai`.
Use **Settings → Chatterbox models → Download missing files** and **Generate → Import WAV**
before your first book. Use `./audiobookai doctor` to check software and model availability offline.

## First audiobook

1. In **Library**, import an EPUB. Check the section numbers in **Generate**.
   EPUB sections can include front matter and differ from printed chapter numbers.
2. Select a narrator and optionally enable expressive dialogue. **Hear sample**
   plays the reference WAV. Queue one short section to hear the synthesized voice.
3. For a longer run, choose **Book Planner** for duration-based parts, or
   **Add selection to queue** for a fixed number of sections per part.
4. Open **Queue → Check entire queue** to review source files, narrator WAVs,
   snapshots and storage estimates. Use **Start queue** for continuous processing.
5. Check the finished audio in **Review audio** and investigate flags in
   **Quality Control**. **Finish Book** shows gaps and verifies the combined M4B.
   Use **Archive** for a separate copy with metadata or cover art.

## Plan a book in Studio 3

1. Choose an EPUB, narrator and delivery mode on **Generate**. Open **Book Planner**.
2. **Remaining story** starts with numbered story chapters, falling back to all sections
   if none match. It skips jobs in progress and available exports for this edition.
   Review prologues, epilogues and unnumbered chapters with **All** or bring in
   the checked rows with **Generate selection**. Search hides rows without unchecking them.
3. Set the maximum estimated minutes per part and the reading pace. For example,
   120 minutes at 130 words/minute allows 15,600 words. When matching V3 chapter
   recordings are available, use the measured pace button to calibrate the estimate.
   Reading speed predicts listening time. GPU throughput is shown in Narration Insights.
4. Mark **Start part** to force a break before an included chapter. Within each
   group Studio minimizes the number of parts and then the longest part by word
   count. Oversized chapters stay intact and get a warning. Pauses and delivery
   can push real audio over the estimate.
5. Check section text, pronunciation substitutions and output names. **Save plan**
   remembers the selection, breaks and timing locally for this book and performance.
   **Restore plan** checks saved positions against the loaded text. Review coverage
   again after restoring. Use **Add planned parts** to submit the entire batch.
   Starting the queue also runs earlier pending jobs in order.

### Updating an ongoing serial

After replacing the EPUB at the same path while Studio is open, choose
**Generate → Check for updates**. Compare the file against the currently loaded
edition, review affected job IDs and refresh to select added and changed positions.
Inserting or moving a chapter can change every subsequent position. The comparison
uses reading order. It does not automatically move recordings or edit queued jobs.

New desktop and remote jobs store SHA-256 fingerprints of selected titles and text alongside
the frozen pronunciation rules. Before convert or resume, the converter checks
those sections. Appending unrelated chapters is fine. For a mismatch, restore
the old file or refresh the book and queue a reviewed replacement. Older and
mobile-created jobs without fingerprints retain their existing behavior. Legacy
export receipts show file presence, not a text match. Use Finish Book for full
coverage and audio checks.

A failed multi-part submission rolls back queue rows together. Immutable snapshot
files already written stay reserved so later jobs cannot reuse their IDs.

## Narration Insights

Find it on **Queue → Narration Insights**, above **Recent generation messages**.

Leave the window open to follow the next job automatically. Select a saved attempt under
**Compare with** to see the change in speed and cache percentage points.
**Open Studio log** loads a detailed .txt or .log excerpt into either selector
for this session. Load each excerpt separately. Overlapping excerpts can share
most of their data, and changing chunk size can change which text hits cache.

Cache reuse is the percentage of fresh and cached chunks served from cache.
Speed is total fresh speech duration divided by total elapsed time for fresh
chunks. At 0.92×, an hour of fresh speech takes about 65 minutes before assembly
and export. Older logs only report successful attempt times. The live measurement
includes failed attempts preceding a successful chunk. Retry counts include
failed attempts on completed chunks. Split recoveries, edited takes, unknown
outcomes and fully reused chapters are separate. A dash means no eligible data.

Studio saves one local JSON summary per ended attempt in
`output/diagnostics/insights/`, including the output name, time, status and
section totals. The picker loads the latest 100 on opening. Delete old summaries
from this directory to remove them. Imported logs stay in memory. **Export CSV**
writes the selected run with a totals row followed by section rows. No book text
or voice samples are copied into these reports.

## Features

| Task | Where to go |
| --- | --- |
| Plan an ongoing book | **Generate → Check for updates** compares EPUB revisions. [Book Planner](#plan-a-book-in-studio-3) tracks coverage by narrator and delivery mode. |
| Fix names and dialogue | **Pronunciation** supports global and book-specific rules. Expressive dialogue changes delivery with the same narrator. |
| Manage a long run | [Queue controls](#queue-controls) cover reordering, pausing and single-part generation. [Narration Insights](#narration-insights) compares speed and cache reuse. |
| Check finished work | [Quality Control](#quality-control) flags audio for review. [Read Along](#read-along) follows saved chunks with approximate timing. |
| Recover from interruptions | [Recovery and backups](#recovery-and-backups) and the [headless runner](#headless-runner) use the same local queue. |
| Control storage | [Cache management](#cache-management) previews safe cleanup. [External SSD recovery](#external-ssd-cache) preserves the cache link. |
| Monitor remotely | [Phone notifications](#phone-notifications) and the [private dashboard](#private-mobile-dashboard) are optional. |
| Query library metadata | [MySQL](INSTALL.md#optional-mysql-synchronization) mirrors SQLite in one direction. Generation works without it. |

## Model downloads and offline use

On a new installation, connect to the internet and use **Settings → Chatterbox models → Download missing files…** before generating for the first time. Once all five model files are cached, the normal converter works without internet access. The initial model download is approximately 3 GB. Skip this step if you ran `./install.sh --models` and `./audiobookai doctor` found all five files.

Check the model cache offline from the repository root after automated setup:

```fish
.venv-studio/current/bin/python scripts/audiobookai_models.py check
```

Explicit online maintenance is also available without starting the GUI:

```fish
.venv-studio/current/bin/python scripts/audiobookai_models.py download  # Fetch missing/latest required files
.venv-studio/current/bin/python scripts/audiobookai_models.py refresh   # Force a fresh download of all model files
```

These are optional maintenance commands: generation, EPUB import, and normal M4B export do not run them automatically. The application sets `HF_HUB_OFFLINE=1` as its default for generation; you can intentionally override this with `HF_HUB_OFFLINE=0`, but using the separate maintenance action is recommended.

## Part filenames and completion history

**Newly queued GUI parts** use names such as `A New Player in the Game - Part(9).m4b`.
The book title and part number are all that appear in the filename. The exact
EPUB section selection, narrator snapshot, export path, output size and finish
timestamp are preserved in **`completed_parts`** in
`output/audiobookai_studio.sqlite3`, independently of the queue.

A part is recorded **only after** the converter exits successfully and the
reported output filename and M4B size pass verification. Failed, cancelled,
partially generated or WAV-only jobs are not marked as completed. The GUI and
the Qt-free headless runner use the same atomic database operation.

**After a part finishes, use Queue → Clear finished jobs** to remove all
verified completed entries, or delete individual entries to keep the
queue short. The completed-part record remains, and Generate's **Next unqueued**
selection skips its EPUB sections. Part numbers continue per book and narrator
even after completed jobs have been removed. **Review audio** lists completed
M4Bs from history, and **Export complete audiobook** can still combine the
original parts after their queue entries have been deleted, provided required
chapter WAVs and narrator snapshots remain accessible. The Generate page
also displays the part numbers and saved section count.

The first time an existing book is selected in a session, Studio attempts to recover
older completed M4Bs whose queue entries were previously removed. It only
imports unambiguous contiguous section ranges from **old-style filenames**
and checks FFprobe audio, duration, and one chapter marker per section.
Ambiguous filenames and incomplete files are **not** silently marked complete.

If a name is already in use, an optional `(2)` suffix prevents overwrites.
**Existing queued jobs and files keep their old names**, so resume and
pronunciation snapshots remain stable. A raw command-line conversion not
started from a saved Studio queue job does not create a completed-part receipt.

Back up the SQLite database alongside pronunciation snapshots when archiving
work. Deleting queue entries does **not** remove M4Bs, WAVs or caches; deleting
the SQLite database **does** lose the completion history.

## Queue controls

Reorder queued parts by dragging or using the move controls. Clear filters
before rearranging. Studio saves the order in SQLite. Moving a job cannot
preempt an active conversion or change its frozen narrator and rules.

Open **Queue → Start queue** to process all remaining queued parts in
SQLite execution order, including when you have split a book into
one-section M4Bs. The **From selected** button begins with the
selected queued job and then continues through the remaining queue.
The **Run ONE part only** button is the explicit manual single-part
option, and **Pause after part** finishes the current M4B without
starting the next one. Studio displays a queue-mode indicator during
the run and logs each automatic transition.

The checkbox **Generate → Start queue immediately** is independent:
when unchecked, adding parts does not start the queue until you press
Start queue (or From selected). It does not turn continuous mode off
once a continuous run starts. As before, reopening Studio does **not**
automatically begin generation, so you can inspect the queue first.
A mobile dashboard's **Run selected** action remains intentionally
single-part; **Start queue** continues automatically on both interfaces.

## Cache management

**Settings → Intelligent raw cache manager** replaces the previous
age-only Delete All/Old Raw WAVs control. The cache manager never
removes anything on its own.

1. Wait until narration, chapter editing, full-book export and any
   existing cache operation have finished.
2. Select a scope. The conservative default is **standard-mode dialogue
   recorded before October 21, 2026**. Other options allow reviewing
   verified but unreferenced dialogue, or **advanced** verification of
   all unreferenced chunks including reusable prose.
3. Choose a minimum age (30/90/180/365 days), then **Audit and preview**.
   The GUI stays responsive while a separate Python process reads
   filenames/stats, index manifests and the local cache catalog. It
   does **not** read the audio payloads or load Chatterbox.
4. Review the total, per-voice/settings profiles, protected indexed
   files, **unidentified** files and the exact count/size of candidates.
5. Only if you genuinely want to discard those cached recordings,
   choose **Delete verified candidates…** and explicitly confirm.
   The worker rechecks every filename, inode, size, modification time,
   catalog last-use time and chapter reference **before deleting any
   file**. The preview expires after an hour and automatically becomes
   invalid if scope or age changes.

**Safety rules:** Every chapter index is protected, including
indexes whose narrator fingerprints are too old to reconstruct.
Unknown WAVs and symlinks are never candidates. A missing/unmounted
external SSD aborts both actions without altering its cache symlink.
Generation, including direct V7 engine use and headless jobs, refuses
to start while a cache operation holds the lock; the manager in turn
refuses to start during conversion. No raw cache is ever cleared
automatically.

**Catalog migration:** New cached/generated speech records a
text *hash*, narrator reference identity, effective exaggeration and
CFG, dialogue status, selected mode, file identity and last-use
timestamp in ignored `output/cache_manager/catalog.sqlite3`.
Existing `chunk_indexes/*.json` are checked; an old entry is
backfilled only when its cache key can be independently reproduced.
Historical WAVs without trustworthy metadata remain **unidentified**
and are deliberately retained. Thus the first audit can have a large
unidentified category even if old WAVs are valid. The catalog will
become more complete as compatible chunks are reused or generated.

**Caution:** "Unreferenced" does not prove that a cache recording
will never be useful. Even older standard-mode dialogue might be
needed when changing narration mode or rebuilding chapters. The
advanced scopes are for informed manual cleanup, not automatic
garbage collection. This does not delete saved chapter WAVs, edited
takes, finished M4Bs, EPUBs or narrator samples.

## Quality Control

In **Quality Control**, the **Automatically inspect audio after the queue
finishes** checkbox is enabled by default and remembered across restarts.
After the last M4B is verified and the queue has no pending parts, Studio
starts its existing read-only WAV scanner in a separate CPU process for
the narrator editions completed during that session. It scans recorded
chapters, with all sections from the new verified parts treated as
required; ungenerated portions of the book are never flagged as missing.
Each edition's results are saved to its usual
`quality_reports/summary.json`.

- The default automatic pass inspects assembled chapter WAVs for damage,
  missing/too-short recordings, significant internal silence, clipping,
  and manifest sample-rate/duration mismatches. Tick **Inspect available
  individual speech chunks (slower)** to add deep raw/edited chunk checks
  for short or unusually long speech; this reads many files and may take
  longer for large novels. Removed raw-cache chunks are not failures.
- Issues are sorted with **errors first**, warnings second. Quality
  Control defaults to **Needs review**; you can filter All, Errors,
  Warnings, Reviewed or Dismissed. Use **Play flagged WAV** or
  **Review selected chapter** to open the chunk editor and focus the
  flagged chunk. **Mark reviewed**, **Dismiss**, and **Reopen** are
  non-destructive.
- Review decisions are stored in
  `quality_reports/review_state.json` beside the report. They survive
  rescans/restarts but expire if the relevant chapter or chunk WAV
  changes; repaired audio should be reviewed again.
- If any findings still need review after automatic checks on all
  completed narrator editions, AudiobookAI sends **one generic ntfy
  notification** (if enabled), without book titles or private paths.
  The older ntfy topic and the three existing alert choices are retained.
- Automatic QC starts **only after queue completion**, not on every
  chapter or part. Manually stopping the scanner cancels remaining auto
  scans. Starting a new queue takes priority over an automatic scan.
  Audio is never automatically regenerated, changed, or deleted.

Waveform QC cannot reliably identify mispronunciations, incorrect words
that sound natural, or every cut-off sentence. Always listen when
deciding whether a warning needs repair.

## Phone notifications

The desktop GUI can send **outgoing** notifications to the hosted ntfy.sh
service over HTTPS. Your phone can receive them on Wi-Fi or mobile data
**without Tailscale** (Tailscale is only required to open the private
remote-control dashboard). Nothing needs to listen on a public port.

1. On Android, install the official **ntfy** app from Google Play or F-Droid.
2. After updating and reopening Studio, go to **Settings → Android
   notifications**. Turn on **Enable Android notifications**.
3. Click **Copy ntfy topic**. In the Android ntfy app, tap **+**, choose
   server `ntfy.sh`, and paste the topic name. Subscribe.
   (You can also use the special `ntfy://ntfy.sh/<topic>` link on Android.)
4. After subscribing, click **Send test notification** in Studio. The
   Settings status reports whether ntfy.sh accepted it; the phone should
   display the message with ordinary Android notification permissions.

Defaults: one notification when the automatically running queue empties
after its last verified M4B export, when generation fails, or when a job
cannot start because the cache SSD is unavailable. Failed/stopped partial
exports never trigger a queue-complete notification. User-requested stops
are not generation failures. Individual checkboxes can disable any alert.
No alerts are sent for routine chunk/part completion. Notification delivery
has an 8-second HTTP timeout, happens off the Qt thread, and cannot prevent
a conversion from running.

**Privacy:** The hosted `ntfy.sh` service treats topics as public unless
separately protected; the secret topic is the access barrier. AudiobookAI
generates a random 192-bit topic and stores it locally, with file mode 0600
under ignored `output/ntfy.json`. Do not share your topic URL. Messages
are deliberately generic, with no book/author names or log snippets.
If the topic leaks, remove `output/ntfy.json` **only while Studio is closed**
and restart to generate a new topic, then resubscribe the phone. Existing
audio, queue and Tailscale configuration are unaffected. If the laptop has
no internet, the alert is best-effort and the audiobook continues.

## Private mobile dashboard

The Android/iOS phone dashboard works while the desktop GUI is open. It
is not a separate server-side converter, and requires no Flask installation.

1. Open **Settings → Mobile dashboard** and enable the local listener.
   It binds only to localhost port 8767. Use **Copy access key**.
   On the same laptop, open [Remote Studio](http://127.0.0.1:8767/) directly.
   If upgrading from port 8765, rerun the Serve command below to update the route.
2. With Tailscale connected on the laptop, run:

   ```fish
   tailscale serve --bg 8767
   tailscale serve status
   ```

   This makes the dashboard available only to your **private tailnet**
   with HTTPS. Tailscale may require HTTPS certificates to be enabled.
   Do not use Tailscale Funnel or router port forwarding.
3. Connect the phone to the same Tailscale network, open the HTTPS URL
   shown by Serve and enter the access key. You can optionally remember
   it on a trusted phone, or keep it only until the browser session ends.
4. Use the dashboard to monitor progress and manage queued work.
   You can upload EPUBs (up to 24 MiB) and create parts with frozen
   pronunciation/voice settings. Add the link to your phone home screen.

### Remote Studio 3.2

Open **Dashboard** for current section, chunk progress, export progress, ETA,
queue order and actual cache storage. **Activity** shows recent events and
generation messages. **Connected** opens refresh and sign-out controls.
When disconnected the phone shows the last known status. Check the queue
after reconnecting before repeating a command. The laptop keeps working.

#### Add a new chapter from your phone

1. Keep Studio open on the laptop. Open **Library → Import EPUB** on the
   phone and choose an EPUB up to 24 MiB, or finish copying a file with
   Material Files into the checkout's `books/` folder and tap **Refresh**.
   Only regular top-level EPUB files appear.
2. Review the author, destination, unchanged section count and new titles.
   Studio first matches the filename, then a unique title and author.
   Updates keep the original path, library ID, queue and completed audio.
   Earlier section titles and spoken text must match. If chapters moved,
   changed or disappeared, use desktop revision review instead.
3. Tap **Update existing book** within ten minutes. If Studio replaces an
   existing file it first saves a hidden `.previous-*.bak` copy in `books/`.
   An external overwrite cannot be backed up after the fact. For older books
   without saved fingerprints, upload from the phone or copy under a **new**
   filename so Studio can compare against the original. A separate copy
   placed in `books/` is left in place.
4. Tap **Queue new chapters**. Verify the previous narrator and delivery,
   adjust the selected sections or part size and add to the queue. Use
   **Start queue** when idle, or **Run this part only** in a queued row's
   options. Continuous mode can pick up new parts automatically.

A new review supersedes the previous one. Studio rejects a stale confirmation,
a changed source and replacement during narration of the same book. The
controller does not mount drives. After reconnecting the SSD use **Check
storage & resume** for a part already waiting on storage.

**Pause after part** completes the active M4B and disables automatic
continuation. **Stop safely** asks the backend to terminate gracefully,
preserving previously cached chunks, but does not open an unattended
desktop force-stop dialog. Clearing the whole queue requires a second
typed confirmation. No phone action can force-delete active conversions.

The dashboard requires an authenticated access key for every API call,
refuses cross-origin writes, limits upload size, and runs only on
localhost. All queue/database updates occur on the Qt main thread.
Rotate the access key in Settings to revoke previous phone sessions.

Studio must stay open with the laptop awake and storage mounted. For alerts
while the phone browser is closed, configure [ntfy](#phone-notifications).
`tailscale serve off` also affects other services shared by Tailscale.

## Clearing the entire queue

The **Clear finished jobs** button keeps unfinished parts and removes only
verified finished queue rows. The separate **Clear entire queue…** button
removes **every** queue row, including queued, interrupted, failed, and
completed jobs, regardless of filters. It first displays a summary and asks
for confirmation; **No** is selected by default.

Finish the running conversion or select **Stop safely** before clearing.
No running or stopping job can be removed by bulk clear. Clearing does not
delete any audiobooks, cached WAVs, source EPUBs, pronunciation snapshots,
or the durable completed-part ledger. Previously unfinished chapters are no
longer reserved in the queue, making it easy to choose a new
**Sections per part** value on Generate and requeue correctly.

This operation removes your stored unfinished-job checkpoints and queued
job definitions, although the previously generated audio remains on disk;
you will need to add those chapters to the queue again. Permanent completed
part receipts and monotonically increasing job IDs survive.

## External SSD cache

If `output/narration_cache_v2` is a symlink to a removable SSD, keep it intact.
**Do not remove or recreate the symlink when the drive is unmounted.**
Settings shows the resolved folder under **Raw chunk cache**. Hover over the
path to see the configured link. **Calculate cache**, **Open cache folder**
and the queue space report use the resolved location.

If a cleanup attempt previously stopped with `[Errno 20] Not a directory`,
restart Studio after updating and run **Audit and preview** again. Check the
drive shown in the preview before confirming any deletion. A changed target
or replaced directory invalidates the preview.

Studio checks the link and mount before starting each part; an unavailable
drive leaves the job **Queued** and stops further automatic dispatch. Mount
the same SSD and click **Queue → Check storage & resume**. If you enable
**Auto-resume when SSD returns** on the Queue page, Studio checks at
15-second intervals and resumes that specific waiting operation after the
drive is available. This is opt-in: it is **off by default**. Pausing/stopping
the queue cancels a pending restart. Automatic recovery applies only to an
in-session storage wait, not to an old interrupted/failed job or a relaunch
of the app. To retry an earlier failed part, select it, click **Retry selected**,
then **Start queue**.

Queue's storage line reports whether the cache is accessible and available
free space (for an existing directory). This is advisory, not a disk-space
guarantee. Preflight is read-only and does not mount drives; sudden device
loss while actively generating may still interrupt the converter. The engine
continues to validate the cache when it actually begins work, and the
headless runner performs the same preflight before changing the queued
job's status.

## Queue display modes

The Queue page offers a **Detailed view** button above Recent generation messages. In compact mode, the log contains chapter milestones, warnings, errors and export results while chapter/overall progress still updates every **0.5 seconds** when events arrive. Select Detailed view for the individual spoken-text chunks, `Generated … in …` timings, cache reuse lines and chunk-completion notifications. Click **Compact view** to return to a concise log. This display preference is remembered on restart.

Both views buffer incoming messages and append a single batch to the GUI at most every 500 ms, rather than repainting for every chunk. The live log/history is bounded; persistent `output/diagnostics/` job logs retain chunk text and timing details. The **View job log** control opens those diagnostics. The separate SQLite checkpoint cadence remains unchanged. The elapsed clock is still shown in whole seconds but is checked twice a second without redundant label writes.

After updating, finish the current conversion and restart Studio to load new Python code. Pulling a branch while Studio is already running does not reload the GUI.

## Cache cleanup and mirror safety

Manual raw-cache cleanup is limited to AudiobookAI's configured narration cache, including a symbolic link to an external SSD. A directory called `test_*` elsewhere cannot bypass this check. The tests explicitly substitute an isolated cache root; the actual cache files and current narration settings are not changed. The MySQL worker now validates the complete metadata snapshot (including finished-part receipts) before attempting a mirror update. These changes do not modify Chatterbox, text chunking, audio trimming, or existing WAV/M4B files.

## Full-book coverage checks

The regular **Review audio → Export complete audiobook** dialog and the **Archive → Export archival M4B** dialog now list skipped EPUB section ranges. Missing indices **between** the first and last selected sections receive a strong warning; omitted front/back matter is listed separately. The user must confirm the choice and may continue when those omissions are deliberate. The application still requires every *selected* section to be represented by a completed, verified chapter WAV. This coverage warning does not automatically mark an unqueued chapter complete or alter any files.

If you move the source EPUB, **Generate** now clears its previous chapter selection instead of silently displaying stale rows for a different book. Restore the EPUB to its stored path (or re-import it) before queueing from that book.

**Queue ETA** now estimates from the last 120 observed chunk times, including fast cache hits and edited takes. It is explicitly marked **recent pace**; if the next sections require fresh TTS, the estimate may rise as the workload changes. Export time is not included. SQLite writes remain rate-limited and PySide6 stays pinned to 6.11.2.

## Command-line converter

Run these examples from the repository root after automated setup. For a
manual install, replace `.venv-studio/current/bin/python` with the Python
executable from your environment. Use the headless runner to resume a saved
Studio job with its frozen rules and completion history.

```bash
# Inspect EPUB reading-order section numbers; no TTS generation
.venv-studio/current/bin/python scripts/epub_to_audiobook_v7_studio.py inspect books/novel.epub

# Generate only EPUB sections 3 through 5, with a distinct export name
.venv-studio/current/bin/python scripts/epub_to_audiobook_v7_studio.py convert books/novel.epub \
  --chapters 3-5 --output-name novel_part_01

# Use a different narrator WAV for a conversion
.venv-studio/current/bin/python scripts/epub_to_audiobook_v7_studio.py convert books/novel.epub \
  --chapters 6-10 --voice voices/my_narrator.wav --output-name novel_part_02

# Resume existing speech-generation work (reuses compatible cached chunks)
.venv-studio/current/bin/python scripts/epub_to_audiobook_v7_studio.py resume books/novel.epub \
  --chapters 3-5 --output-name novel_part_01

# Re-export already completed chapter WAVs without generating narration
.venv-studio/current/bin/python scripts/epub_to_audiobook_v7_studio.py export books/novel.epub \
  --chapters 3-5 --output-name novel_part_01
```

The backend also provides `index`, `audit`, `rebuild`, and `render-chunk` commands for production and editing workflows. Use `--help` for the argument list; the graphical editor is recommended for normal chunk repair.

## Project layout

| Entry point | Purpose |
| --- | --- |
| [install.sh](install.sh) | Linux setup, system checks and environment selection |
| [audiobookai](audiobookai) | Launch Studio or run `doctor` |
| [installer](installer/README.md) | CPU and CUDA locks, setup code and offline checks |
| [scripts](scripts/) | Desktop GUI, converter, V7 engine and helper modules |
| [tests](tests/) | Regression suite |

See the [code guide](docs/CODE_GUIDE.md) for module responsibilities and data flow.

The following are **runtime directories**, not part of the GitHub source distribution:

| Location | Purpose |
| --- | --- |
| `.venv-studio/current` | Selected Python environment after installer setup |
| `books/` | Your local EPUBs |
| `voices/` | Your narrator WAVs and hidden voice snapshots |
| `output/audiobooks/` | Chapter WAVs, edited takes, manifests and finished M4B files |
| `output/diagnostics/insights/` | Per-attempt narration reports |
| `output/pronunciation/jobs/` | Frozen rules and source fingerprints for new desktop jobs |
| `output/narration_cache_v2/` | Reusable raw speech WAVs |
| `output/audiobookai_studio.sqlite3` | Local library, queue, permanent completed-parts ledger, and progress |
| `~/.config/audiobookai/studio_config.json` | Non-secret MySQL configuration |

The default narrator path is `voices/british_narrator.wav`. Other narrator WAVs can be imported through the GUI. Voice recordings and generated audiobooks are deliberately excluded from Git.

## Narration and cache behavior

The current V7 engine uses an approximately **22-word maximum chunk target**, a protective **350-token** generation cap, and baseline Chatterbox settings of **exaggeration 0.35** and **CFG 0.30**. These are implementation settings, not guarantees of pronunciation or seamless speech.

The raw cache is keyed using the exact text and relevant voice identity. Compatible text may therefore reuse existing audio even when it appears in a different chapter or book. Reuse is deterministic caching—not retraining the model. Alternate narrators are kept separate from the default narrator's output paths.

**Do not clear raw caches during an unfinished book.** Deleting them can force fresh GPU generation when resuming or rebuilding chapters. The Settings page offers a manual, confirmation-based cleanup tool when you're ready.

## Pronunciation dictionary

Open **Pronunciation** in the sidebar to add global or book-specific text
substitutions (for example `Nynaeve` → `Nigh-neev`). Book rules override global
rules. Use **Preview** to inspect the text that Chatterbox receives; this is
ordinary respelling, not IPA or guaranteed phoneme control. The original EPUB
is never edited.

Rules are frozen **when you queue a new part**. Old jobs, chapter WAVs, cached
speech, and M4Bs are not automatically regenerated. In the audio editor, each
chapter's saved pronunciation snapshot is used for indexing and rebuilding.
The editable dictionary and per-job snapshots are stored in the ignored
`output/pronunciation/` directory. **Back up this directory together with
`output/audiobooks/` and your SQLite database** if you migrate computers or
want to rebuild chapters years later.

## Archive Manager

Choose **Archive** in the sidebar, select a book and narrator, and inspect its
finished queued parts. When all planned sections are complete and chapter WAVs
are present, edit title, author, series, volume, narrator, and optional cover.
An EPUB cover is used automatically when available; a JPEG/PNG can be selected.

Choose **Export archival M4B…** and select a destination. The worker refreshes
a stale complete M4B from existing chapter WAVs if needed, then copies its
AAC audio with chapter markers into a metadata-rich archival file. Individual
parts, chapter WAVs and raw caches remain untouched. The local archive catalog
is saved under ignored `output/archive/catalog.json`; back it up along with
your audio if moving computers.

This is a development preview: the Archive GUI should be tested on the target
Linux machine before relying on it for valuable recordings. Ensure your external
drive has enough free space and supports large files.

## Read Along

Select **Read Along** in the sidebar, then a book, narrator, and completed
chapter. Click **Play / pause** to listen to its assembled WAV. The matching
saved narration chunk is highlighted, and clicking a text chunk seeks near its
beginning. **Edit chapter** jumps into the existing non-destructive audio editor.
After you close the editor, the reader reloads rebuilt chapter audio and the
text of any replacement takes actually included in the saved chapter. The
selected book, narrator, chapter and playback position are restored on restart.
No Chatterbox or GPU generation is involved.

**Timing precision.** Chapter chunk indexes contain original
chunk sequence and cache references but not exact sample offsets. Highlight
boundaries are estimated from recorded speech-chunk durations and normalized to
the assembled chapter WAV; they can drift around inserted pauses and edits. If
raw chunk recordings were cleaned, timing is estimated using word counts. The
reader displays the saved *spoken* chunk text, which may contain pronunciation
dictionary substitutions rather than the EPUB's original text/formatting.
The next step toward exact sync is to persist assembly sample offsets plus both
original and synthesized text in future chapter indexes.

QtMultimedia must be provided by the same PySide6 installation as the GUI.
Use the existing virtual environment and confirm WAV playback on your Linux
machine; this preview has not yet been validated across audio backends.

## Recovery and backups

The Queue page provides **Recover interrupted**, which checks interrupted jobs'
EPUB, saved narrator WAV, section selection and frozen pronunciation snapshot
before putting them back into the queue. Nothing starts automatically; click
**Start queue** when ready. Failed jobs are not silently retried. The converter
still resumes from compatible cached speech rather than restarting finished work.

Each attempted conversion creates a bounded, timestamped log under
`output/diagnostics/`. Select a queue part and click **View job log**. The
failure reason is retained on the queue record, and logs are kept locally.

Settings now offers **Backup metadata now**, **Verify latest backup**, and
**Open backups folder**. An automatic backup runs on startup if stale and
approximately every 30 minutes while the desktop app is open. The newest ten
automatic archives are retained; manually requested archives are never pruned.
Backups use SQLite's consistent backup API, include the pronunciation dictionary
and immutable job snapshots plus the archive metadata catalog, and are SHA256
verified before being committed to disk. No automatic restore or replacement
of your live data is performed.

**Important:** these metadata archives do **not** contain source EPUBs,
narrator WAVs, finished M4Bs, chapter WAVs, raw generation caches, AI models,
or private MySQL passwords. They are stored on the same disk by default, so
copy the archives **and your separate media folders** to external storage
to protect against drive failure. Restoring paths and snapshots onto a new
machine may require adjusting paths; there is no one-click restore yet.

### Qt compatibility

Studio pins PySide6 and Qt 6.11.2 after native `none_dealloc` crashes during
long sessions with 6.12.0. Run `./audiobookai doctor` to check the versions.
If the GUI exits unexpectedly, check for a surviving converter before restarting.
See [troubleshooting](INSTALL.md#troubleshooting).

## Headless runner

Run one saved job without a Qt event loop. The runner uses the same SQLite
queue, selected sections, narrator, pronunciation snapshot and V7 cache.

1. Close Studio; use `pgrep -af 'epub_to_audiobook_v7_studio.py'` to
   confirm a crashed GUI did not leave a converter running.
2. From the checkout after automated setup, list the saved jobs:
   `.venv-studio/current/bin/python scripts/audiobookai_headless.py --list`
3. Choose the interrupted/failed existing job ID, then run:
   `.venv-studio/current/bin/python scripts/audiobookai_headless.py --job ID`
4. The console prints completed chapter/export milestones. Per-job diagnostics
   remain in `output/diagnostics`, and chunk progress remains in SQLite.
   Run it in `tmux` (if installed) for an overnight conversion that continues
   when a terminal window is closed. Detach with Ctrl+B then D, reattach with
   `tmux attach -t audiobookai`.
5. Do not open Studio during headless conversion or launch another writer for
   the same book. Studio refuses to open when the
   headless runner is holding its process lock.

Completed WAVs and raw speech chunks are reused by the unchanged converter.
Each invocation starts **one** selected job. It marks the job complete only when a
matching M4B file is verified, or records an error/interrupted status.

## Chunk size benchmark

Wait for the converter to exit, then compare limits of 18, 22, and 26 words using a UTF-8 passage of 50–400 words.

```sh
.venv-studio/current/bin/python scripts/audiobookai_benchmark.py --text /path/to/sample.txt --voice /path/to/narrator.wav --output output/benchmarks/chunk-test
```

Use a new output directory for each run. It contains fresh narration samples,
per-trial logs, and results.json with elapsed generation time, words per second,
audio duration, failed attempts, and peak allocated CUDA memory. Listen to the
samples before selecting a larger chunk limit. Normal generation uses 22 words.

## Tests

After automated setup, run the offline suite from the repository root:

```bash
QT_QPA_PLATFORM=offscreen .venv-studio/current/bin/python -m unittest discover -s tests -v
```

The tests cover planning, EPUB revision checks, Insights, storage migration, narrator isolation, queue selection, cache safeguards, audio rebuilding and simulated generation recovery. **Passing tests does not prove GPU generation, MySQL connectivity, or Qt behavior is working on every machine.** A real end-to-end conversion should be tested after a fresh installation.

## Requirements and compatibility

- Linux desktop with Qt/PySide6 (developed on KDE Plasma / Wayland).
- **Python 3.11** for Studio, provisioned by the installer.
- FFmpeg and FFprobe installed and on `PATH`.
- Chatterbox TTS, PyTorch, TorchAudio, **PySide6 6.11.2**, EbookLib, Beautiful Soup, lxml, NumPy, and SoundFile.
- An NVIDIA GPU is recommended for long books. Studio has run with CUDA on a **4 GB GTX 1650**.
- The 3.1 installer passed Ubuntu CPU checks and produced a short CPU speech sample on Arch.
  A fresh CUDA install detected the GTX 1650. Live narration on that fresh CUDA setup
  and long CPU runs remain untested.
- The installer does not support Windows, macOS or AMD ROCm.
- MySQL is optional; it is **not** required for importing, converting, or playing audiobooks.

See [installation details](INSTALL.md), the [Chatterbox project](https://github.com/resemble-ai/chatterbox) and the [PyTorch platform selector](https://pytorch.org/get-started/locally/).

## Copyright, voice rights, and privacy

Use EPUBs you are authorized to access and convert, and narrator samples you have permission to use. **No books, third-party recordings, generated audiobooks, or model weights are included.** Do not commit runtime data or credentials to GitHub. The app runs locally, although dependencies/model weights may be downloaded from external services during setup and first use.

This project is not affiliated with Resemble AI or the authors, publishers, and narrators of any books you choose to process. Respect relevant copyrights and voice/likeness rights, particularly before distributing generated recordings.

## License and contributions

AudiobookAI's original source code and documentation are available under the **[MIT License](LICENSE)**. This permission applies to the original project code, **not** to third-party EPUBs, narrator recordings, generated audio, downloaded model weights, or dependencies. Those materials retain their own licenses and rights. The Chatterbox TTS dependency is maintained separately by Resemble AI.

Dependency requirements are declared in [`pyproject.toml`](pyproject.toml). Linux installations use [two hash-locked dependency sets](installer/) for CPU and CUDA. See [INSTALL.md](INSTALL.md#dependency-manifest-and-locking).

Bug reports should include the OS, Python/PyTorch versions, GPU, relevant (redacted) logs, and a small reproducible test case. Never attach copyrighted EPUBs, narrator recordings, credentials, or full audiobook outputs to issues.
