# AudiobookAI code walkthrough

This guide follows **AudiobookAI Studio 3.2** from installation through queueing,
synthesis and export. For the user workflow, see [first audiobook](../README.md#first-audiobook).
For runtime requirements, see [installation](../INSTALL.md).

## Entry points and modules

| File | Responsibility |
| --- | --- |
| `install.sh`, `installer/install.py` | Check system requirements, choose a CPU or CUDA environment and register the desktop launcher |
| `installer/check.py` | Verify the selected runtime offline during setup and on `./audiobookai doctor` |
| `audiobookai` | Resolve the selected environment and start Studio or the diagnostic check |
| `scripts/audiobookai_planner.py`, `scripts/audiobookai_planner_ui.py` | Balance parts, preview coverage, compare revisions and submit a batch |
| `scripts/audiobookai_insights.py`, `scripts/audiobookai_insights_ui.py` | Aggregate chunk events, compare attempts and export CSV reports |
| `scripts/audiobookai_timing.py`, `scripts/audiobookai_benchmark.py` | Measure converter stages and compare chunk limits on fresh samples |
| `scripts/audiobook_gui_v2.py` | PySide6 Studio window with Library, Generate, Book Planner, Queue, Narration Insights, Review audio, Settings, Quality Control, Pronunciation, Archive, Read Along, and Finish Book |
| `scripts/epub_to_audiobook_v7_studio.py` | Current command-line backend invoked by Studio: EPUB extraction, chapter WAVs, JSON progress events, verified M4B exports |
| `scripts/test_five_minutes_v7_smooth.py` | Active Chatterbox V7 Smooth engine (retains legacy filename): chunking, audio generation/retry, cache, silence handling, audio assembly |
| `scripts/audiobookai_storage.py` | Persistent SQLite book/job/section/receipt records, migration, optional direct MySQL mirror implementation |
| `scripts/audiobookai_mysql_proxy.py` | GUI-side MySQL proxy that sends a metadata snapshot to a separate worker process |
| `scripts/audiobookai_mysql_worker.py` | Isolated MySQL synchronization process (loads the MySQL connector outside Qt) |
| `scripts/audiobookai_voices.py` | WAV validation, narrator import, immutable per-job narrator snapshots |
| `scripts/audiobookai_acting.py` | Optional single-narrator expressive dialogue settings (pure Python; no Qt or PyTorch) |
| `scripts/audiobookai_models.py` | Offline-first Hugging Face model checks (`HF_HUB_OFFLINE=1` default) and explicit online download/refresh maintenance |
| `scripts/audiobookai_cache.py` | Non-destructive narration cache and external SSD symlink preflight checks |
| `scripts/audiobookai_cache_manager.py` | Verified raw-speech cache inventory, provenance profiles, and confirmation-only guarded cleanup |
| `scripts/audiobookai_production.py` | Chunk indexes, original/replacement takes, quality checks, and guarded cache cleanup |
| `scripts/audiobookai_editor.py` | Chapter chunk editor; sends regeneration and offline rebuild requests to the converter |
| `scripts/audiobookai_convenience.py` | Pure helpers for section selection and audio duration estimates |
| `scripts/audiobookai_gui_throttle.py` | Pure-Python helpers to throttle high-frequency TTS events before Qt repaints |
| `scripts/audiobookai_reliability.py` | Diagnostic job logs, metadata backups, and interrupted-job resume preflight |
| `scripts/audiobookai_queue_activity.py` | Recent Studio queue phase transitions, FFmpeg export progress tracking, and stall watchdog |
| `scripts/audiobookai_queue_preflight.py` | Read-only queue-wide preflight checker for EPUBs, selections, narrator WAVs, pronunciation snapshots, and filesystem space estimates |
| `scripts/audiobookai_export_progress.py` | Lightweight FFmpeg `-progress` parser for part and full-book M4B exports |
| `scripts/audiobookai_fullbook.py` | Narrator-isolated complete-book export planning from saved queue and receipt history |
| `scripts/audiobookai_integrity.py` | Read-only per-book/per-narrator completion inventory and FFprobe container verification backing Finish Book |
| `scripts/audiobookai_quality.py`, `scripts/audiobookai_quality_review.py` | Read-only offline WAV quality audit and persistent revision-aware review/dismiss state |
| `scripts/audiobookai_archive.py`, `scripts/audiobookai_pronunciation.py` | Mode-aware archival M4B packaging (with metadata/cover) and frozen per-job pronunciation rules |
| `scripts/audiobookai_readalong.py` | Read-only synchronized narration transcript for Read Along |
| `scripts/audiobookai_headless.py` | Headless queue runner and non-mutating `--list` inspection without Qt/PySide6 |
| `scripts/audiobookai_mobile_import.py` | Review uploaded or local EPUBs, compare section fingerprints and apply confirmed updates |
| `scripts/audiobookai_mobile.py`, `scripts/mobile/` | Loopback-only authenticated HTTP API and responsive mobile dashboard UI |
| `scripts/audiobookai_ntfy.py` | Optional background-thread `ntfy.sh` Android push alerts (queue/chapter completion, failures, stalls, SSD waits, QC attention) |
| `tests/` | Automated offline regression suite covering engine recovery, storage, queue activity/preflight/reordering, exports, integrity, mobile, ntfy, cache manager, and offscreen GUI stability |

## Planning and source revisions

`balanced()` uses the target minutes and reading pace converted to a word limit.
It respects manual breaks, minimizes the number of parts in each group and
then minimizes the largest part by word count. A chapter over the limit stays
intact. `coverage()` combines queue rows and completed-part receipts for the
same book, narrator and delivery mode. A legacy export can prove file presence
without proving that its text matches the current EPUB.

`reserve()` previews names. Inside `Store.atomic('book_plan')`, `submit()` checks
the preview again, verifies queue claims when supplied and inserts the jobs.
A failure rolls back the batch. Snapshot files already written keep those job
IDs reserved. Preserve this behavior when changing the queue schema.

**Generate → Check for updates** compares the loaded EPUB with the file on disk
by section position. New desktop and mobile jobs also save `section_hashes` for selected
titles and text in `output/pronunciation/jobs/job_<id>.json`. The converter calls
`verify_source()` before conversion or resume. Appending a chapter leaves earlier
selections valid. Inserting one near the beginning can invalidate later positions.
Older snapshots and mobile jobs without hashes skip this comparison.

## Narration pipeline

1. The converter reads sections in EPUB spine order and applies the job's pronunciation rules.
2. V7 Smooth splits spoken text at phrase and sentence boundaries with a 22-word target.
3. For each chunk, reuse a valid cached recording or synthesize speech with Chatterbox.
   Generation uses a 350-token cap. Failed attempts can trigger retries or shorter chunks.
4. Assemble the chapter WAV from recordings and selected edits, applying pauses and peak attenuation.
5. FFmpeg packages the chapters and markers into an M4B part.

### Converter process and progress events

The Qt window launches the converter in a `QProcess`. The converter loads
Chatterbox when needed and can reuse narrator conditioning within the process.
Follow `emit_event()` in the backend and `consume_output()` and `progress_event()`
in the GUI. The `AUDIOBOOKAI_EVENT ` prefix distinguishes JSON events from log lines.

### Narration Insights

The `chunk_done` event carries `source`, `seconds`, `audio_seconds` and `retries`.
Speed divides total fresh audio seconds by total elapsed seconds for those
chunks, including retries. Cache reuse divides cached chunks by fresh plus
cached chunks. Keep edited takes, split recoveries and whole-chapter reuse
visible separately. Older log excerpts may only contain successful attempt times.
Studio writes summaries to `output/diagnostics/insights/`. See
[comparing attempts](../README.md#narration-insights) for the user workflow.

### Cache identity and narrator isolation

Raw audio caches are **per chunk**, not per chapter. The key is derived from text and narration configuration, including narrator identity. A repeated compatible sentence can be loaded without another GPU call. The default British narrator deliberately retains legacy paths for compatibility; alternate narrators receive content-addressed identities and output folders. Queue jobs hold an immutable snapshot of the narrator sample, so editing an imported WAV doesn't silently change a waiting job.

**Important:** raw chunk WAVs and edited takes are not interchangeable. Editor takes live beside audiobook chapter outputs. The editor never overwrites the global shared cache when creating a replacement take.

### Engine filename and V7 Smooth structure

Despite its legacy filename, `scripts/test_five_minutes_v7_smooth.py` is the active V7 Smooth TTS engine imported at runtime by `epub_to_audiobook_v7_studio.py`. The unreachable earlier V6 chunking and assembly definitions that once preceded the V7 Smooth implementations were removed in V2.14.2, leaving single active definitions of `split_long()`, `make_chunks()`, `target_pause()`, and `assemble()`.

## Persistence, queue tracking, and recovery

`Store` in `audiobookai_storage.py` owns the SQLite database (`output/audiobookai_studio.sqlite3`). Jobs move between queued, running, stopping, interrupted, failed, and complete in user-defined execution order (with drag-and-drop and Move up/down/top/end controls). On launch, jobs left running by a prior crash are marked interrupted. Chunk progress is checkpointed periodically, while live queue percentages and stored section word counts display in the Queue table. `QueueActivity` tracks phase transitions, FFmpeg export progress, and stall watchdogs, and `audiobookai_queue_preflight.py` inspects pending parts and filesystem headroom in an isolated read-only subprocess before a run.

**Finish Book and verification:** `audiobookai_integrity.py` audits recorded chapter WAVs, sample-rate compatibility, and quality review state per narrator edition. Complete exports run with `--verify-complete` to check the audio stream, chapter-marker count, and duration via FFprobe before atomically replacing an existing `_COMPLETE.m4b`.

MySQL is **optional and one-way**: SQLite is authoritative, and the MySQL schema is a read/query mirror. The GUI's current proxy uses a separate interpreter so loading MySQL's native dependencies doesn't happen in the Qt process. Metadata moves through child-process stdin; no EPUB text, raw speech, or audiobook exports need to be sent to MySQL.

## Editing and audio-quality review

Each generated chapter can have a JSON chunk index mapping original text to cached WAV paths. Replacements are kept in an append-only history of takes; choosing an active take doesn't delete older recordings. The original text is checked when loading edits so a changed EPUB or changed chunk layout doesn't apply a stale replacement to the wrong sentence.

`quality_report()` flags possible clipping, silence, abnormal length, and nonfinite samples. Review-only flags are not automatically removed from the audiobook; unusable audio triggers regeneration. Offline rebuilding reassembles cached WAVs and selected takes without rerunning Chatterbox.

## Safety boundaries

- Never commit `books/`, `output/`, voice `.wav` files, credentials, or virtual environments.
- Preserve atomic manifest updates: incomplete JSON can lose the mapping between text and audio.
- Keep output paths narrator-specific so mixed-voice chapters don't silently reuse one another.
- Do not remove raw speech during a conversion or before finishing editing; later offline rebuilds may need it.
- Keep cache deletion limited to the app's raw cache directory. The cleanup API intentionally refuses arbitrary directories and symlinks.
- Do not hardcode user credentials. Config stores nonsecret fields; passwords are read from the environment or optional system keyring.
- Avoid changing CUDA/TTS settings in a GUI-only patch: audio generation stability depends on the existing token and chunk limits.

## Tests and suggested workflow

After running `./install.sh`, use the selected interpreter from the repository root.
For manual setups, substitute the Python executable that runs Studio.

```sh
./audiobookai doctor
.venv-studio/current/bin/python -m compileall -q scripts installer tests
QT_QPA_PLATFORM=offscreen .venv-studio/current/bin/python -m unittest discover -s tests -v
```

The offline tests use PyTorch, SoundFile, TorchAudio and FFmpeg. They can run
without a GPU. The [installer workflow](../.github/workflows/installer.yml)
also creates a clean Ubuntu CPU environment, validates the desktop entry and
repeats setup offline. See [lock maintenance](../installer/README.md) before
changing runtime dependencies.

Add a regression test for the affected component and run the full suite.
For GUI changes, exercise the affected workflow on a desktop. For narration
changes, compare short audio samples by ear as well as checking test results.
