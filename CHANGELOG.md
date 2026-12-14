# Changelog

[Installation and upgrades](INSTALL.md) · [Book Planner](README.md#plan-a-book-in-studio-3) · [Narration Insights](README.md#narration-insights)

## Unreleased

- Move Remote Studio to loopback port 8767. Update the Tailscale Serve target when upgrading.

## 3.2.0 — Remote Studio

- Rebuild the authenticated mobile controller with a live dashboard, library, queue controls, storage status and activity log.
- Review phone uploads or EPUBs in `books/`. Preserve the original path and compare section fingerprints before appending to a serial.
- Preselect new sections and reuse the previous narrator and delivery. Queue mobile batches atomically with frozen source fingerprints.


- Show the actual cache folder in Settings, queue storage reports and cleanup confirmations when the cache is a symbolic link.
- Fix `[Errno 20] Not a directory` during confirmed cleanup on linked drives. Require a fresh audit if the target directory changes.

## 3.1.0 — Linux installer and desktop launcher

- Set up CPU or NVIDIA CUDA 12.4 environments with Python 3.11 and hash-locked wheels.
- Reuse working legacy environments, check new installs before switching, and support offline reruns.
- Add a desktop menu entry, the `./audiobookai` launcher and `./audiobookai doctor` checks.
- Preview setup with `./install.sh --dry-run`. Add `--models` during online setup to download missing Chatterbox files.
- Pin PySide6 and Qt to 6.11.2 and include `setuptools==80.9.0` for Perth watermark support.
- Verify clean CPU setup, desktop entry creation and offline reruns on Ubuntu CI.
  Arch testing covered a short CPU speech sample and CUDA detection on a GTX 1650.
  Live synthesis on the clean CUDA installation remains untested.

## 3.0.0 — Book Planner and revised EPUBs

- Plan duration-balanced parts with manual chapter boundaries, edition-specific
  coverage, saved plans, text previews and measured reading pace.
- Compare an updated EPUB with the loaded edition and identify affected jobs.
- Capture section fingerprints for desktop jobs and verify them before narration.
- Submit desktop batches in a single SQLite transaction and recheck output names.
- Scope Next unqueued and desktop duplicate checks to the chosen narrator and delivery.
- Keep V2 snapshots, queue rows, recordings, cache keys and launcher compatible.

## 2.19.0 — Narration Insights

- Compare live and saved queue attempts by section, including speed, cache reuse, retries, split recoveries and edited takes.
- Read older detailed Studio logs and export measurements to CSV.
- Report actual audio source and duration in converter events.

## 2.18.2 — Default to 22-word chunks

- Raise the default chunk maximum and short-sentence merge target to 22 words.
  The 350-token ceiling and retry/split recovery continue to apply.

## 2.18.1 — Chapter edit lookup and chunk benchmark

- Read chapter edit metadata once for planning and generation.
- Add an isolated 18/22/26-word comparison with fresh narration samples,
  timings, failure counts, and peak allocated CUDA memory.

## 2.18.0 — Reuse narrator preparation

- Reuse Chatterbox narrator conditioning across chunks in each converter process.
  Rebuild it when the reference changes, conditioning is replaced, or inference fails.
- Print stage wall times in converter diagnostic logs, including reference preparation,
  model loading, speech generation, quality checks, cache reads/writes, assembly, and export.

## 2.17.2 — Queue word counts

- Show the word count of each queued part, with a per-section breakdown on hover.

## 2.17.1 — Live queue progress and Move to top

- Update the active queue row when its whole narration percentage changes.
- Move a queued part to the top of the saved execution order.

## 2.17.0 — Finish Book

- Use Finish Book to review gaps and quality findings, run a chapter scan,
  and export the selected narrator edition from its saved chapter WAVs.
- Verify the audio stream, chapter count, and duration before replacing a
  complete M4B. Open Archive for metadata and cover options.

## 2.16.0 — Entire queue preflight

- Check every queued part for unreadable EPUBs, invalid section selections,
  unusable narrator WAVs, and missing or invalid pronunciation snapshots.
- Report cache SSD readiness and estimate chapter WAV, raw cache, and M4B
  storage by filesystem. The read-only check runs separately from Studio.

## 2.15.1 — Chapter completion notifications

- Add an opt-in ntfy alert for each newly saved chapter WAV in Studio.
  A resumed conversion skips alerts for already completed chapters.
- Show the finished chapter in the private queue activity timeline.

## 2.15.0 — Queue activity and stall alerts

- Show recent converter launches, narration, M4B export, verified completion,
  and automatic handoffs in the desktop queue and private mobile dashboard.
- Track FFmpeg encoding progress separately from narration. Report stalled
  phases and optionally notify through ntfy once per stall until progress
  resumes. Intentional pauses, safe stops, and SSD waits have their own status.
- Report setup and process-launch failures with the affected part and reason.
  Cover the real launch path with offscreen regression tests.

## 2.14.2 — Independent model-audit bug fixes

- Restore the full **Metadata backups** Settings UI accidentally removed
  in 2.14.0. Guard automatic backup status labels so backup UI changes
  cannot abort a queued converter launch.
- Archive expressive narrator editions using their recorded acting mode.
  Include durable completed-parts receipts when rebuilding a chapter
  after its original queue rows were cleared.
- Add a GUI instance lock before SQLite startup migration; make headless
  **--list** non-recovering and display actual SQLite execution order.
  Guard background cache audits against false process matches.
- Use nested SQLite savepoints for job allocation, moving, clearing and
  verifying exports, so a failed operation does not undo a caller's
  pending transaction. Make metadata snapshots transaction-safe,
  commit pending writes on close, validate MySQL config structures,
  handle retried job receipts with updated output paths and scale
  legacy FFprobe timeouts for very large archives.
- Respect separate narrator and acting-mode identities for part
  numbering and mobile queue claims.
- Apply Reviewed/Dismissed QC states to Integrity/complete-export
  preflight, avoid invalid-report errors for missing chapter WAVs,
  and support starting selected narration while automatic QC ends.
- Preserve stored chapter-index dialogue flags and combined narrator
  modes during cache backfill. Correct Unicode-whitespace
  pronunciation matching, imported hidden voice snapshots and
  mobile narrator dropdown refresh behavior.
- Harden mobile request cancellation, shutdown and reverse-proxy
  origin checks without changing authentication of private APIs.
  Preserve the public login page; reject hostile upload filenames
  at the HTTP boundary in addition to Studio validation.
- Correct editor chapter switching, Read Along selection/click
  highlighting, review folder location, Alt+0 sidebar shortcut,
  GUI/mobile/package version metadata, and developer code guide.
- Remove four unreachable duplicate V6 chunking/audio-assembly
  functions; the existing V7 live algorithms and cache keys are
  unchanged. Add targeted unit and offscreen GUI regression tests.
- No existing audio/cache/queue records are modified by migration.


## 2.14.1 — Continuous queue controls clarified

- Desktop **Start queue** continues through all queued parts in SQLite
  order, while **From selected** now starts at the selected queued part
  and continues automatically after its verified M4B completion.
- Move the former selected-one-off action into clearly labeled
  **Run ONE part only**. Retain explicit **Pause after part**, safe Stop,
  and mobile dashboard's intentional one-part action.
- Add a prominent continuous/single/paused queue-mode indicator and
  transition diagnostics, making it clear why a completed part will or
  will not launch another. The Generate **Start queue immediately**
  preference is independent of post-part continuation.
- Test three sequential verified outputs through a real isolated
  SQLite queue, plus from-selected, one-part-only, pause and
  mid-part continuation enablement. Narration, caches, generated
  M4Bs, historical receipts and model settings are unchanged.


## 2.14.0 — Intelligent Cache Manager

- Record a lightweight SQLite catalog entry after successful new raw-chunk
  writes and validated cache hits, including narrator reference identity,
  Chatterbox settings, dialogue/prose, generation mode and last usage.
  Store SHA-256 text hashes rather than actual EPUB/chunk text.
- Read historic chapter indexes for protected cache references; backfill
  old voice/setting identities only when the exact cache hash can be
  reconstructed from the existing narrator reference. Unknown legacy
  WAVs stay unclassified and protected by default.
- Replace Studio's age-only raw-cache deletion UI with an asynchronous
  verified inventory, narrator/settings profiles, protection counts,
  conservative/advanced cleanup scopes, age filters, and exact-size
  previews. No background or automatic deletion.
- Require explicit confirmation and revalidate all candidate names,
  sizes, device/inode, modified times, last-used settings and indexed
  references before removing a file. Reject expired/mismatched previews,
  mounted-SSD interruptions, and concurrent conversion.
- Share an advisory cache-operation lock between the GUI, standalone
  V7 engine, and headless runner. Preserve the existing cache symlink,
  chapter WAVs, edited takes, M4Bs, voice samples and queue metadata.
- Add offline synthetic regression tests for catalog identity, index
  protection, stale previews, concurrent locks, unknown files and
  all-or-nothing preflight failures.


## 2.13.0 — Automatic post-queue audio quality checks

- Automatically scan saved chapter WAVs after the full queue's verified
  M4B exports complete; no CPU scanning while Chatterbox is running.
- Scan only narrator editions completed in the current session, verify
  required sections and report errors and review-level warnings using
  the existing read-only QC worker. Optional deep scans inspect cached
  chunk WAVs, without treating deleted raw cache as failed chapters.
- Persist Reviewed/Dismissed/Needs-review states in per-edition
  quality_reports/review_state.json. Reset decisions when relevant audio
  changes and prioritize unreviewed errors in the QC table.
- Open flagged chapters and focus flagged chunks in the existing
  audio editor. Stop/cancel independent background QC without affecting
  generated audio or the queue.
- Send one generic ntfy alert per completed auto-QC batch when findings
  require attention. Preserve all V2.12.0 topics and alert preferences
  through a backwards-compatible settings migration.
- Add offline regression tests for QC state, audio revisions,
  automatic scan scheduling, and ntfy settings migration.


## 2.12.0 — Optional ntfy.sh phone notifications

- Add a private 192-bit random ntfy topic in ignored `output/ntfy.json`,
  atomically saved with file mode 0600, and Settings toggles for alerts.
- Send privacy-minded generic queue-finished, generation-failed and
  missing-cache-SSD alerts via outgoing HTTPS to ntfy.sh; no Tailscale
  is needed on Android for these push notifications.
- Send only when a queued M4B is verified and its permanent completed-part
  receipt is recorded. No per-chunk or routine part-complete notification.
  Manual stops do not count as failures.
- Notifications run in best-effort short-lived background threads with
  an 8-second timeout, bounded in-flight delivery, and sanitized error
  feedback; no blocking Qt, Chatterbox, or SQLite.
- Add **Copy ntfy topic** and **Send test notification** Settings controls
  and an Android subscription guide.
- Keep model, queue, raw cache, and narration format unchanged.


## 2.11.0 — Private mobile control dashboard

- Add opt-in authenticated, localhost-only HTTP dashboard for Android/iOS browsers, reachable securely through private Tailscale Serve (not public Funnel).
- Run all mobile requests on Qt GUI thread using a bounded transport queue; avoid concurrent SQLite writers and competing converters.
- Live progress/ETA, saved queue ordering, logs and storage status. Start, pause after part, stop gracefully, retry, move and clear queue entries remotely.
- Upload a new EPUB with size and archive limits; queue section ranges with part size, narrator and expressive mode, preserving immutable pronunciation snapshots.
- Add secret-key rotation, explicit enable/disable controls, Content Security Policy, bearer access checks and origin validation.
- Studio must remain open and awake; this initial version has no standalone background daemon or closed-browser push notifications.


## 2.10.5 — Clear entire conversion queue

- Add **Clear entire queue…** alongside **Clear finished jobs** on Queue. Remove queued, interrupted, failed, and completed transient records in one confirmation-guided operation, independent of queue filtering.
- Show the total affected jobs and per-status counts in the confirmation, defaulting to cancel.
- Use one atomic SQLite transaction, refuse if any job is running or stopping, and block while Qt/headless generation is active.
- Keep imported EPUBs, generated M4B/WAV files, raw cache, frozen pronunciation snapshots, verified completion receipts, and the never-reused job sequence intact.
- Cancel any deferred SSD-based auto-resume after clearing; refresh Queue, Review and completed-part history.
- Add offline GUI/storage regression tests for cancellation, complete deletion, running-job guards, durable receipts, surviving audio, requeueability and persistent high-water job IDs.


## 2.10.3 — Fix vanishing rows after dragging queued parts

- Prevent native Qt MoveAction from removing QTableWidgetItem cells after SQLite has already saved a queue reorder.
- Use a copy-only drag signal and explicitly accept CopyAction on drop, with a defensive final view refresh after the drag loop exits.
- Freeze the job ID at drag start so hover selection changes cannot reorder the wrong part; only pending jobs are draggable.
- Add real-PySide6/SQLite UI regression coverage for non-destructive drop actions, actual reordered dispatch, complete row rendering and Move up behavior.
- No changes to generation, cache, M4B output, or saved job metadata.

## 2.10.2 — Persistent drag-and-drop queue ordering

- Display pending parts in their real execution order (top to bottom) instead of reversed job ID order.
- Drag queued rows or use **Move up**, **Move down** and **Move to end** to reschedule work without stopping an active narrator process.
- Add SQLite queue-position migration, durable ordering across app restarts, and consistent next-job selection. Existing jobs and per-part caches are preserved.
- Mirror queue position to MySQL with backwards-compatible schema migration; keep SQLite authoritative.
- Disable manual reorder controls when search/status filters hide rows; prevent moving active and completed jobs.
- Add tests for drag intent, storage migration, persistence, pending-job dispatch, active-job safety and MySQL argument counts.


## 2.8.8 — Cache cleanup path safety and MySQL snapshot validation

- Enforce raw-cache deletion containment against the configured AudiobookAI cache path; no longer accept arbitrary directories merely because their names begin with `test_`.
- Continue supporting raw-cache symlinks to mounted external SSDs through safe resolved-path comparison.
- Reject incomplete MySQL sync payloads that omit the permanent `completed_parts` ledger before the worker creates a database connection.
- Add tests for arbitrary test-named directory rejection, external symlink cleanup support, and valid/invalid MySQL worker requests.
- Keep narration splitting, pauses, GPU inference, output formats, cache contents and PySide6 6.11.2 unchanged.


## 2.8.7 — Third-party review fixes and export completeness warnings

- Clear Generate's selected EPUB/chapter state on a missing or unloadable source file, even if the previous sections are cached in memory.
- Calculate a labeled **recent-pace ETA** from all observed chunk durations, including very fast cache hits and edited takes, rather than only chunks taking more than a second.
- Warn explicitly about skipped EPUB section ranges inside the selected story span and skipped front/back sections before the regular or metadata-rich archival M4B export.
- Include permanently recorded completed parts in the Archive page even after users clear their finished queue rows.
- Keep both export paths advisory about deliberate chapter omissions; retain strict checks for all selected finished chapters and preserve existing WAV/M4B files.
- Improve CRLF normalization for converter logs and correct a copy-pasted MySQL mirror docstring.
- Add offline tests for missing EPUB state, fully cached/mixed ETAs and full-book gap detection. No database schema, speech engine, cache paths, M4B naming or pinned dependency changes.


## 2.8.6 — Faster queue refresh and selectable log detail

- Increase Queue progress repaint cadence from 2.0 to **0.5 seconds** for active jobs, while preserving native setter deduplication and throttled SQLite checkpoints.
- Tick the elapsed clock every 500 ms; display remains formatted in whole seconds to avoid redundant native updates.
- Add a Compact/Detailed log toggle with remembered preference and bounded history so users can inspect chunk text, cache reuse, duration and explicit completion events while a conversion runs.
- Batch GUI log output every 500 ms and append it in one Qt call; capture formerly skipped spoken-text chunk lines to persistent per-job diagnostic logs.
- Preserve original PySide6 6.11.2 workaround, lazy multimedia loading, narration settings, caches, queue state and completed-part receipts.
- Add pure helper and GUI-method regression tests for buffering, burst behavior, log modes and stdout parsing.


## 2.8.5 — Elapsed conversion clock hotfix

- Restore the elapsed readout beside ETA using a dedicated one-second Qt timer active only during generation.
- Stop the timer when generation finishes or launch fails and skip redundant label updates.
- Correct the sidebar version and add an elapsed-clock regression test.


## 2.8.4 — Compact part filenames and durable completion history

- New exports from Studio's queue use `Book Name - Part(n).m4b`,
  without EPUB ranges in the actual filename.
- Save verified successful exports to an independent SQLite `completed_parts`
  ledger, atomically with job completion, from both GUI and headless conversion.
- Preserve EPUB section list, part number, narrator, output path, completion
  date and file size after the queue job is deleted. Never record interrupted
  or failed parts.
- Next unqueued skips permanently recorded sections; subsequent part numbers
  include history and existing on-disk exports even if older jobs were removed.
- Review audio and complete-book export can access saved parts without
  retaining dozens of completed queue rows.
- Recover verified older, unambiguous M4Bs from filenames after an older queue
  record was removed; require valid audio and chapter count.
- Include completed-parts metadata in consistent SQLite backups and the
  optional MySQL mirror. Preserve existing queue names, pronunciation
  snapshots, narrated WAVs and generated M4Bs.


## 2.8.3 — Readable part M4B filenames

- Name new part exports like `A New Player in the Game - Part 09 (Sections 123-137).m4b`
  instead of using underscores and a random hash.
- Continue part numbering for each book/narrator across separate queue batches.
- Show explicit EPUB section numbers rather than assuming the EPUB section
  indices equal printed chapter numbers. Note discontiguous selections.
- Avoid replacing an existing export by using readable `(2)`, `(3)`, etc.
  suffixes; check both queued names and previously exported files.
- Keep existing job output names, completed audio, narration caches, and frozen
  pronunciation snapshots unchanged for safe interrupted-job recovery.
- Add naming, collision, legacy-compatibility and FFmpeg integration tests.


## 2.8.2 — Qt stability improvements and headless conversion

- Reduce native PySide6 progress widget setter calls during multi-hour TTS jobs.
- Throttle routine chunk repainting to two seconds while preserving every durable
  SQLite checkpoint and all converter operations.
- Retain per-chunk diagnostic messages in job logs, but omit routine cache/generation
  chatter from the Qt log viewer; warnings/errors remain visible.
- Initialize QtMultimedia only when opening Read Along instead of on app startup,
  keeping the FFmpeg/NVIDIA multimedia backend out of ordinary generation sessions.
- Add a Qt-free headless converter runner for existing queued jobs, including
  frozen pronunciation snapshot, saved voice, SQLite progress checkpoints,
  diagnostic logs, and verified M4B completion.
- Prevent the GUI from being opened while a headless runner owns the lock,
  avoiding concurrent writers and accidental recovery-status migration.
- Add focused regression tests for bursty events, unchanged widgets,
  diagnostics and headless resume validation.
- Pin the GUI dependency and installation instructions to **PySide6==6.11.2**.
  The 6.12.0/6.12.0 Shiboken stack had reproducible native `none_dealloc`
  failures in multi-hour Arch/KDE sessions; downgrading to 6.11.2 substantially
  improved observed long-run stability.
- Note that optional `pyside6-pdf` and `pyside6-webengine` 6.12-era packages
  may require removal if they conflict with the pinned runtime. Neither is
  needed by AudiobookAI.
- Repaint throttling alone did not fix the crashes. Headless conversion remains
  available as a Qt-free option for very long unattended jobs.
- The PySide6 version change is an empirical workaround, not proof of the
  underlying native reference-count defect's root cause.


## 2.8.1 — Pronunciation snapshot ID hotfix

- Preserve immutable pronunciation snapshots when older queue entries have been deleted.
- Allocate new queue job IDs above active rows, historical snapshot filenames, and a persistent sequence.
- Prevent new EPUB sections from failing to queue due to reused `job_1.json` or similar names.
- Add regression tests for deleted jobs, existing snapshots, and restarting SQLite.


## 2.8.0 — Reliability & Recovery

- Safely requeue only validated interrupted jobs, retaining cached generation progress.
- Save bounded per-job converter logs with diagnostic failure hints.
- Make consistent SQLite and pronunciation metadata ZIP backups on startup/periodically.
- Add manual backup and SHA256 verification controls; keep 10 rolling auto backups.
- Backups are metadata-only and never overwrite a live library.
- Add regression tests for recovery checks, crash state migration and backups.


## 2.7.0 — Read Along

- Read-only chapter transcript synchronized approximately to saved WAV playback.
- Save and restore the last book, narrator, chapter, and playback position between sessions.
- Click chunks to seek, scrub chapter audio and open the existing audio editor.
- Reload repaired chapter WAVs and applied replacement-take text on editor close.
- Narrator and completed-chapter selection without TTS or database writes.
- Seven offline tests for timeline mapping, missing caches, invalid manifests, rebuild text and persisted seek positions.
- Exact chunk timestamps and original EPUB text fidelity remain follow-up work.


## 2.6.0 (unreleased) — Archive Manager preview

- New Archive page for narrator-specific completed editions.
- Editable title, author, series, volume, narrator and optional artwork metadata.
- Atomic M4B archival packaging with chapter markers and AAC stream copy.
- Regenerate stale complete editions from existing chapter WAVs, never TTS.
- Export to user-selected destinations, including mounted external drives.
- EPUB2/EPUB3 cover lookup and six new regression tests with real FFmpeg.


## 2.5.0 — Pronunciation dictionary

- Added global and EPUB-specific written-to-spoken text rules in a GUI page.
- Pronunciation rules are saved locally and frozen for each new queued part.
- Existing jobs and chapter audio retain their original text and cache keys.
- Preserved per-chapter rule provenance for chunk editing and offline rebuilding.
- Added text-only preview, validation, and automated regression tests.
- No new CUDA or Python dependencies.

## 2.4.x — Production features

- Chunk editing, narrator selection, queue recovery, complete M4B export,
  quality-control scanning, and GUI stability mitigations.
