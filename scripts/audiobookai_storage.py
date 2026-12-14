#!/usr/bin/env python3
"""AudiobookAI's resilient local job store and optional MySQL read replica.

SQLite is the single source of truth for queue and job progress. MySQL is a
transactional, queryable mirror updated at connection time and after changes.
Generation can continue safely if MySQL is temporarily unavailable, and the
next successful sync restores the database from the local journal of record.
The mirror is intentionally one-way: edit books/jobs through the application.
"""

# MAINTAINER NOTE: Canonical SQLite books/jobs store with optional one-way MySQL catalogue mirroring. SQLite remains usable without MySQL.
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

CONFIG_PATH = Path.home() / '.config' / 'audiobookai' / 'studio_config.json'
KEYRING_SERVICE = 'AudiobookAI Studio MySQL'


def now():
    """Return a human-readable local timestamp for catalogue metadata."""
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def default_config():
    """Provide nonsecret connection defaults; MySQL starts disabled."""
    return {'mysql': {'enabled': False, 'host': '127.0.0.1', 'port': 3306,
                      'database': 'audiobookai', 'user': 'audiobookai',
                      'use_keyring': False}}


def read_config(path=CONFIG_PATH):
    """Merge whitelisted stored settings into safe defaults."""
    cfg = default_config()
    if path.is_file():
        try:
            parsed = json.loads(path.read_text(encoding='utf-8'))
            mysql = parsed.get('mysql') if isinstance(parsed, dict) else None
            if isinstance(mysql, dict):
                for k in ('enabled', 'host', 'port', 'database', 'user', 'use_keyring'):
                    if k in mysql:
                        cfg['mysql'][k] = mysql[k]
        except (ValueError, OSError, AttributeError):
            pass
    return cfg


def write_config(cfg, path=CONFIG_PATH):
    """Persist whitelisted settings atomically without storing passwords."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Explicitly whitelist public fields; never save a password to a JSON file.
    safe = default_config()
    for k in safe['mysql']:
        if k in cfg.get('mysql', {}):
            safe['mysql'][k] = cfg['mysql'][k]
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(safe, indent=2), encoding='utf-8')
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def credential_name(cfg):
    """Build a keyring identifier scoped to the configured MySQL endpoint."""
    return f"{cfg['user']}@{cfg['host']}:{cfg['port']}/{cfg['database']}"


def lookup_password(cfg):
    """Prefer an environment variable, then optionally query the OS keyring."""
    env = os.environ.get('AUDIOBOOKAI_MYSQL_PASSWORD')
    if env is not None:
        return env
    if not cfg.get('use_keyring'):
        return None
    try:
        import keyring
        return keyring.get_password(KEYRING_SERVICE, credential_name(cfg))
    except Exception:
        return None


def save_password(cfg, password):
    """Store the MySQL credential in the OS keyring when explicitly requested."""
    import keyring
    keyring.set_password(KEYRING_SERVICE, credential_name(cfg), password)


from audiobookai_convenience import part_number_from_name, legacy_part_selection
from audiobookai_acting import validate_acting_mode


class Store:
    """SQLite canonical store, backwards-compatible with V2's jobs/books."""

    def __init__(self, path, *, recover_stale=True):
        """Open SQLite and optionally mark abandoned jobs interrupted.

        Read-only inspection clients may open while the primary Studio is live;
        only the process that owns the queue should perform crash recovery.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        # Keep related books, sections, and jobs consistent across all upgrades.
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA busy_timeout=5000')
        self.on_change = None
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL, author TEXT NOT NULL,
            sections INTEGER NOT NULL, words INTEGER NOT NULL,
            added TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL REFERENCES books(id),
            name TEXT NOT NULL, indices TEXT NOT NULL, output_name TEXT NOT NULL,
            status TEXT NOT NULL, added TEXT NOT NULL, finished TEXT,
            output_path TEXT, error TEXT DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, id);
        -- Verified completed exports survive deletion of their transient queue rows.
        -- source_job_id deliberately has no FK to jobs.
        CREATE TABLE IF NOT EXISTS completed_parts (
            id INTEGER PRIMARY KEY,
            book_id INTEGER NOT NULL REFERENCES books(id),
            source_job_id INTEGER UNIQUE,
            part_number INTEGER NOT NULL,
            indices TEXT NOT NULL,
            output_name TEXT NOT NULL,
            output_path TEXT NOT NULL UNIQUE,
            voice_path TEXT,
            finished TEXT NOT NULL,
            size_bytes INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_completed_parts_book
            ON completed_parts(book_id, part_number);
        -- Unlike SQLite INTEGER PRIMARY KEY, this durable high-water mark
        -- survives removal of the last job (and restoration of older queues).
        CREATE TABLE IF NOT EXISTS job_id_sequence (
            name TEXT PRIMARY KEY, last_id INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS remote_sources (
            book_id INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
            hashes TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS book_sections (
            book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
            section_index INTEGER NOT NULL,
            title TEXT NOT NULL, words INTEGER NOT NULL, source TEXT NOT NULL,
            PRIMARY KEY(book_id, section_index)
        );
        ''')
        # Existing installations migrate in place; never drop their queued jobs.
        cols = {r['name'] for r in self.db.execute('PRAGMA table_info(jobs)').fetchall()}
        new_columns = {
            'total_chunks': 'INTEGER NOT NULL DEFAULT 0',
            'completed_chunks': 'INTEGER NOT NULL DEFAULT 0',
            'current_section': 'INTEGER',
            'current_chunk': 'INTEGER NOT NULL DEFAULT 0',
            'current_total': 'INTEGER NOT NULL DEFAULT 0',
            'updated': 'TEXT',
            'voice_path': 'TEXT',
            'pronunciation_required': 'INTEGER NOT NULL DEFAULT 0',
            'acting_mode': "TEXT NOT NULL DEFAULT 'standard'",
            'queue_position': 'INTEGER',
        }
        for field, column_sql in new_columns.items():
            if field not in cols:
                self.db.execute(f'ALTER TABLE jobs ADD COLUMN {field} {column_sql}')
        # Upgrade legacy FIFO order without changing job IDs, status or files.
        # Job IDs are monotonic, so their original ascending order is preserved.
        self.db.execute('UPDATE jobs SET queue_position=id WHERE queue_position IS NULL')
        self.db.execute('CREATE INDEX IF NOT EXISTS idx_jobs_queue_position ON jobs(queue_position,id)')
        receipt_cols = {r['name'] for r in self.db.execute('PRAGMA table_info(completed_parts)')}
        if 'acting_mode' not in receipt_cols:
            self.db.execute("ALTER TABLE completed_parts ADD COLUMN acting_mode TEXT NOT NULL DEFAULT 'standard'")
        # Preserve verified exports from earlier versions in the permanent ledger.
        # Missing outputs and partially completed rows are NOT promoted.
        for old in self.db.execute(
            "SELECT * FROM jobs WHERE status='complete' AND output_path IS NOT NULL"
        ).fetchall():
            # Don't rewrite the original completion timestamp on each launch.
            if self.db.execute('SELECT 1 FROM completed_parts WHERE source_job_id=?',
                               (old['id'],)).fetchone():
                continue
            output = Path(old['output_path'])
            if (output.is_file() and output.suffix.lower() == '.m4b'
                    and output.stem == old['output_name'] and output.stat().st_size > 1024):
                self._record_completed(old, output, recorded_at=old['finished'])
        # Only the primary runner is allowed to migrate abandoned jobs. Never
        # mark an active converter interrupted for a secondary inspection.
        if recover_stale:
            self.db.execute("UPDATE jobs SET status='interrupted', updated=? WHERE status IN ('running','stopping')", (now(),))
        self.db.commit()

    @contextmanager
    def atomic(self, name):
        """One logical mutation, with a savepoint inside a caller transaction.

        A failed job allocation must never roll back unrelated outer writes.
        Nested calls intentionally leave their outer transaction uncommitted.
        """
        nested = self.db.in_transaction
        if nested:
            self.db.execute(f'SAVEPOINT audiobookai_{name}')
        else:
            self.db.execute('BEGIN IMMEDIATE')
        state = {'changed': True}
        try:
            yield state
        except Exception:
            if nested:
                self.db.execute(f'ROLLBACK TO SAVEPOINT audiobookai_{name}')
                self.db.execute(f'RELEASE SAVEPOINT audiobookai_{name}')
            else:
                self.db.rollback()
            raise
        else:
            if nested:
                self.db.execute(f'RELEASE SAVEPOINT audiobookai_{name}')
            elif state['changed']:
                self.changed()
            else:
                self.db.rollback()

    def changed(self):
        """Commit the transaction and notify the GUI that its optional mirror is dirty."""
        self.db.commit()
        if self.on_change is not None:
            self.on_change()

    def books(self):
        """List imported books newest first."""
        return self.db.execute('SELECT * FROM books ORDER BY id DESC').fetchall()

    def book(self, book_id):
        """Retrieve one book by persistent SQLite ID."""
        return self.db.execute('SELECT * FROM books WHERE id=?', (book_id,)).fetchone()

    def import_book(self, path, title, author, sections):
        """Upsert an EPUB and replace its stored section metadata."""
        p = str(Path(path).resolve())
        words = sum(len(s.text.split()) for s in sections)
        existing = self.db.execute('SELECT id FROM books WHERE path=?', (p,)).fetchone()
        if existing:
            book_id = existing['id']
            self.db.execute('UPDATE books SET title=?,author=?,sections=?,words=? WHERE id=?',
                            (title, author, len(sections), words, book_id))
        else:
            book_id = self.db.execute('INSERT INTO books(path,title,author,sections,words,added) VALUES(?,?,?,?,?,?)',
                                     (p, title, author, len(sections), words, now())).lastrowid
        self.db.execute('DELETE FROM book_sections WHERE book_id=?', (book_id,))
        self.db.executemany('''INSERT INTO book_sections(book_id,section_index,title,words,source)
                               VALUES (?,?,?,?,?)''',
                            [(book_id, s.index, s.title, len(s.text.split()), s.source) for s in sections])
        self.record_source(book_id, sections)
        self.changed()
        return book_id

    def record_source(self, book_id, sections):
        from audiobookai_planner import fingerprint
        hashes = [fingerprint(section) for section in sections]
        self.db.execute('INSERT OR REPLACE INTO remote_sources VALUES (?,?)',
                        (book_id, json.dumps(hashes)))

    def source_hashes(self, book_id):
        row = self.db.execute('SELECT hashes FROM remote_sources WHERE book_id=?',
                              (book_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def populate_missing_sections(self, book_id, sections):
        """Backfill chapter metadata when upgrading an existing V2 library."""
        stored = self.db.execute('SELECT COUNT(*) FROM book_sections WHERE book_id=?',
                                 (book_id,)).fetchone()[0]
        if stored == len(sections):
            if self.source_hashes(book_id) is None:
                self.record_source(book_id, sections)
                self.changed()
            return
        if stored:
            # An externally appended file still needs revision review.
            return
        self.record_source(book_id, sections)
        self.db.execute('DELETE FROM book_sections WHERE book_id=?', (book_id,))
        self.db.executemany('''INSERT INTO book_sections(book_id,section_index,title,words,source)
                               VALUES(?,?,?,?,?)''',
                            [(book_id, sec.index, sec.title, len(sec.text.split()), sec.source)
                             for sec in sections])
        self.changed()

    def delete_book(self, book_id):
        """Remove an unused book while refusing to orphan queue records."""
        if self.db.execute('SELECT COUNT(*) FROM jobs WHERE book_id=?', (book_id,)).fetchone()[0]:
            raise ValueError('This book has queued or completed jobs. Remove its jobs first.')
        if self.db.execute('SELECT COUNT(*) FROM completed_parts WHERE book_id=?',
                           (book_id,)).fetchone()[0]:
            raise ValueError('This book has recorded completed parts. Keep its library entry to preserve their history.')
        self.db.execute('DELETE FROM books WHERE id=?', (book_id,))
        self.changed()

    def add_job(self, book_id, name, indices, output_name, voice_path=None, pronunciation_required=False,
                acting_mode='standard'):
        """Reserve a never-reused ID before freezing this queued part's pronunciation.

        Existing V2.5 snapshots are named job_<id>.json and are intentionally
        retained when a queue row is deleted. SQLite INTEGER PRIMARY KEY alone
        reuses the largest deleted ID, which would collide with that immutable
        snapshot and prevent the user from queueing more chapters. Allocate
        beyond active rows, all retained snapshots, and a durable high-water
        mark, without changing or deleting any existing audio or rule files.
        """
        validate_acting_mode(acting_mode)
        # Taking the write lock before reading max(id) avoids concurrent GUI
        # instances allocating the same row ID. Store mutations are committed
        # synchronously through changed() as in previous releases.
        with self.atomic('add_job'):
            highest_db = self.db.execute('SELECT COALESCE(MAX(id), 0) FROM jobs').fetchone()[0]
            sequence = self.db.execute(
                "SELECT last_id FROM job_id_sequence WHERE name='jobs'").fetchone()
            highest_recorded = int(sequence[0]) if sequence else 0

            # The SQLite DB and pronunciation snapshots both live under output/.
            # Read filenames only: snapshots are immutable, and their contents
            # need not be parsed or rewritten to reserve their historical IDs.
            snapshots = self.path.parent / 'pronunciation' / 'jobs'
            highest_snapshot = 0
            if snapshots.exists():
                if not snapshots.is_dir():
                    raise ValueError(f'Pronunciation snapshot directory is not a folder: {snapshots}')
                with os.scandir(snapshots) as files:
                    for item in files:
                        filename = item.name
                        if filename.startswith('job_') and filename.endswith('.json'):
                            digits = filename[4:-5]
                            if digits.isascii() and digits.isdecimal():
                                highest_snapshot = max(highest_snapshot, int(digits))
            new_id = max(highest_db, highest_recorded, highest_snapshot) + 1
            next_position = self.db.execute(
                'SELECT COALESCE(MAX(queue_position),0) + 1 FROM jobs').fetchone()[0]
            self.db.execute('''INSERT INTO jobs(
                id,book_id,name,indices,output_name,status,added,updated,voice_path,pronunciation_required,acting_mode,queue_position)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                (new_id, book_id, name, json.dumps(indices), output_name, 'queued', now(), now(),
                 str(voice_path) if voice_path else None,
                 1 if pronunciation_required else 0, acting_mode, next_position))
            self.db.execute('''INSERT INTO job_id_sequence(name,last_id) VALUES('jobs',?)
                ON CONFLICT(name) DO UPDATE SET last_id=excluded.last_id''', (new_id,))
        return new_id

    def set_job_voice(self, job_id, voice_path):
        """Change a narrator only before execution; reset stale progress counters."""
        job = self.job(job_id)
        if job is None or job['status'] != 'queued':
            raise ValueError('Narrator can be changed only before a queued job starts.')
        self.db.execute('''UPDATE jobs SET voice_path=?, total_chunks=0, completed_chunks=0,
                          current_section=NULL, current_chunk=0, current_total=0, updated=? WHERE id=?''',
                        (str(voice_path) if voice_path else None, now(), job_id))
        self.changed()

    def jobs(self):
        """Return queue rows joined to their book titles and source paths."""
        return self.db.execute('''SELECT jobs.*, books.title AS book_title, books.path AS book_path
                                  FROM jobs JOIN books ON jobs.book_id=books.id
                                  ORDER BY jobs.queue_position, jobs.id''').fetchall()

    def job(self, job_id):
        """Look up one queue row together with its book details."""
        return self.db.execute('''SELECT jobs.*, books.title AS book_title, books.path AS book_path
                                  FROM jobs JOIN books ON jobs.book_id=books.id WHERE jobs.id=?''', (job_id,)).fetchone()

    def queue_section_word_counts(self):
        """Return stored word counts for EPUBs represented in the queue."""
        rows = self.db.execute('''SELECT book_id, section_index, words FROM book_sections
                                  WHERE book_id IN (SELECT book_id FROM jobs)''')
        return {(row['book_id'], row['section_index']): row['words'] for row in rows}

    def next_job(self):
        """Return the next pending job in user-defined queue order."""
        return self.db.execute(
            "SELECT id FROM jobs WHERE status='queued' ORDER BY queue_position, id LIMIT 1"
        ).fetchone()

    def move_job(self, job_id, new_index):
        """Atomically move a pending job to a display/execution index (zero-based).

        Active, stopping, failed and completed jobs cannot be dragged. Their
        records and progress remain unchanged; only queue_position is changed.
        The dispatcher reads the updated order at the next part boundary.
        """
        if not isinstance(new_index, int) or isinstance(new_index, bool):
            raise ValueError('Queue destination must be a row index.')
        with self.atomic('move_job') as state:
            rows = self.db.execute(
                'SELECT id,status FROM jobs ORDER BY queue_position,id').fetchall()
            ids = [row['id'] for row in rows]
            if job_id not in ids:
                raise ValueError('Job no longer exists in the queue.')
            source = ids.index(job_id)
            if rows[source]['status'] != 'queued':
                raise ValueError('Only pending queued jobs can be moved; active parts stay running.')
            destination = max(0, min(new_index, len(ids) - 1))
            if source == destination:
                state['changed'] = False
                return False
            ids.pop(source)
            ids.insert(destination, job_id)
            self.db.executemany(
                'UPDATE jobs SET queue_position=? WHERE id=?',
                [(index, item_id) for index, item_id in enumerate(ids, start=1)])
        return True

    def update_job(self, job_id, status, output_path=None, error=''):
        """Persist status, finished time, last error, and export location."""
        self.db.execute('''UPDATE jobs SET status=?, output_path=COALESCE(?,output_path),
                           error=?, finished=?, updated=? WHERE id=?''',
                        (status, output_path, error, now() if status == 'complete' else None, now(), job_id))
        self.changed()

    def _record_completed(self, job, path, recorded_at=None):
        """Internal SQL-only insert, called in the same transaction as completion.

        A completed export is part of the library's metadata, not the queue.
        Existing jobs may be removed without erasing this receipt.
        """
        part = part_number_from_name(job['output_name'])
        if part is None:
            part = part_number_from_name(job['name'])
        if part is None:
            found = self.db.execute('''SELECT COALESCE(MAX(part_number),0) FROM completed_parts
                WHERE book_id=? AND COALESCE(voice_path,'')=? AND acting_mode=?''',
                (job['book_id'], job['voice_path'] or '',
                 job['acting_mode'] if 'acting_mode' in job.keys() else 'standard')).fetchone()[0]
            part = found + 1
        if job['id'] is not None:
            # Retrying the same source job may produce a new path; keep only
            # its newly verified receipt, without violating source_job_id UNIQUE.
            self.db.execute('DELETE FROM completed_parts WHERE source_job_id=? '
                            'AND output_path<>?', (job['id'], str(path)))
        self.db.execute('''INSERT INTO completed_parts
            (book_id,source_job_id,part_number,indices,output_name,output_path,
             voice_path,finished,size_bytes,acting_mode)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(output_path) DO UPDATE SET
                source_job_id=excluded.source_job_id,
                part_number=excluded.part_number,
                indices=excluded.indices, output_name=excluded.output_name,
                voice_path=excluded.voice_path, finished=excluded.finished,
                size_bytes=excluded.size_bytes, acting_mode=excluded.acting_mode''',
            (job['book_id'], job['id'], part, job['indices'], job['output_name'],
             str(path), job['voice_path'], recorded_at or now(), path.stat().st_size,
             job['acting_mode'] if 'acting_mode' in job.keys() else 'standard'))

    def complete_job(self, job_id, output_path):
        """Atomically mark verified M4B complete AND preserve its part metadata.

        The caller must already have checked the converter exited cleanly and
        reported the expected export. No receipt exists for failed/partial work.
        """
        job = self.job(job_id)
        if job is None:
            raise ValueError(f'Unknown job #{job_id}')
        path = Path(output_path)
        if (not path.is_file() or path.suffix.lower() != '.m4b'
                or path.name != job['output_name'] + '.m4b'
                or path.stat().st_size <= 1024):
            raise ValueError('Cannot archive a missing, partial or mismatched M4B')
        with self.atomic('complete_job'):
            self._record_completed(job, path)
            self.db.execute('''UPDATE jobs SET status='complete',output_path=?,
                error='',finished=?,updated=? WHERE id=?''',
                (str(path), now(), now(), job_id))

    def completed_parts(self, book_id=None):
        """Permanent export receipts, including parts removed from the queue."""
        sql = '''SELECT completed_parts.*,books.title AS book_title,
                 books.path AS book_path FROM completed_parts
                 JOIN books ON books.id=completed_parts.book_id'''
        if book_id is None:
            return self.db.execute(sql + ' ORDER BY completed_parts.id').fetchall()
        return self.db.execute(sql + '''
            WHERE completed_parts.book_id=? ORDER BY completed_parts.part_number,completed_parts.id''',
            (book_id,)).fetchall()

    def next_part_number(self, book_id, voice_path=None, folder=None, acting_mode=None):
        """Allocate after archived, queued and on-disk parts (including deleted jobs)."""
        voice = str(voice_path) if voice_path else ''
        where = "book_id=? AND COALESCE(voice_path,'')=?"
        params = [book_id, voice]
        if acting_mode is not None:
            validate_acting_mode(acting_mode)
            where += ' AND acting_mode=?'
            params.append(acting_mode)
        maximum = self.db.execute(
            f'SELECT COALESCE(MAX(part_number),0) FROM completed_parts WHERE {where}',
            params).fetchone()[0]
        for row in self.db.execute(
                f'SELECT output_name,name FROM jobs WHERE {where}', params):
            part = part_number_from_name(row['output_name']) or part_number_from_name(row['name'])
            if part:
                maximum = max(maximum, part)
        if folder is not None and Path(folder).is_dir():
            for output in Path(folder).glob('*.m4b'):
                part = part_number_from_name(output.stem)
                if part:
                    maximum = max(maximum, part)
        return maximum + 1

    def recover_legacy_exports(self, book_id, folder, voice_path=None, *, probe_timeout=30):
        """Import *verifiable* legacy completed files whose queue row was erased.

        Older versions encoded contiguous section ranges in their filenames.
        A valid duration/audio stream and one chapter marker per expected
        section are required before recording a finished part. Do not import
        ambiguous ranges, partial files or names reserved by current jobs.
        """
        import subprocess

        root = Path(folder)
        if not root.is_dir():
            return 0
        book = self.book(book_id)
        if book is None:
            return 0
        reserved = {row['output_name'] for row in self.db.execute(
            'SELECT output_name FROM jobs WHERE book_id=?', (book_id,))}
        recorded = {row['output_path'] for row in self.db.execute(
            'SELECT output_path FROM completed_parts WHERE book_id=?', (book_id,))}
        recovered = 0
        for output in sorted(root.glob('*.m4b')):
            selection = legacy_part_selection(output.stem)
            if not selection or output.stem in reserved or str(output) in recorded:
                continue
            number, indices = selection
            if indices[-1] > int(book['sections']) or output.stat().st_size <= 1024:
                continue
            try:
                probe = subprocess.run(
                    ['ffprobe', '-v', 'error', '-select_streams', 'a:0',
                     '-show_entries', 'stream=codec_name:format=duration:chapter=start_time,end_time',
                     '-of', 'json', str(output)],
                    capture_output=True, text=True, check=True,
                    timeout=max(float(probe_timeout),
                                min(240, 30 + output.stat().st_size // (256 * 1024 * 1024) * 20)))
                info = json.loads(probe.stdout)
                valid = (bool(info.get('streams'))
                         and float(info.get('format', {}).get('duration') or 0) > 0
                         and len(info.get('chapters', [])) == len(indices))
            except (OSError, ValueError, TypeError, subprocess.CalledProcessError,
                    subprocess.TimeoutExpired):
                valid = False
            if not valid:
                continue
            self._record_completed({
                'id': None, 'book_id': book_id, 'name': output.stem,
                'indices': json.dumps(indices), 'output_name': output.stem,
                'voice_path': str(voice_path) if voice_path else None,
                'acting_mode': 'standard',
            }, output)
            recorded.add(str(output))
            recovered += 1
        if recovered:
            self.changed()
        return recovered

    def recorded_jobs_for_export(self, book_id):
        """Synthetic complete jobs for parts whose transient queue row was deleted."""
        current = {row['id'] for row in self.db.execute(
            'SELECT id FROM jobs WHERE book_id=?', (book_id,))}
        result = []
        for receipt in self.completed_parts(book_id):
            if receipt['source_job_id'] in current:
                continue
            result.append({
                'id': f"saved-{receipt['id']}", 'book_id': book_id,
                'book_path': receipt['book_path'], 'voice_path': receipt['voice_path'],
                'status': 'complete', 'indices': receipt['indices'],
                'acting_mode': receipt['acting_mode'],
            })
        return result

    def requeue_interrupted(self, job_ids):
        """Requeue approved interrupted jobs only; retain progress and cached audio.

        This deliberately excludes failed, complete and already-running jobs.
        The GUI checks source files and pronunciation snapshots first.
        """
        ids = sorted({int(job_id) for job_id in job_ids})
        if not ids:
            return 0
        placeholders = ','.join('?' for _ in ids)
        cursor = self.db.execute(
            f"UPDATE jobs SET status='queued', error='', updated=? "
            f"WHERE status='interrupted' AND id IN ({placeholders})",
            (now(), *ids))
        count = cursor.rowcount
        if count:
            self.changed()
        return count

    def update_progress(self, job_id, total_chunks, completed_chunks,
                        current_section=None, current_chunk=0, current_total=0):
        """Store a checkpoint of chapter and overall chunk progress."""
        self.db.execute('''UPDATE jobs SET total_chunks=?,completed_chunks=?, current_section=?,
                           current_chunk=?,current_total=?,updated=? WHERE id=?''',
                        (total_chunks, completed_chunks, current_section, current_chunk, current_total, now(), job_id))
        self.changed()

    def remove_job(self, job_id):
        """Delete one job record without touching generated audio files."""
        self.db.execute('DELETE FROM jobs WHERE id=?', (job_id,))
        self.changed()

    def clear_all_jobs(self):
        """Atomically empty the transient queue, including unfinished parts.

        Deliberately preserve books, section metadata, completed_parts receipts,
        never-reused job IDs, pronunciation snapshots and all audio on disk.
        Refuse deletion while ANY job is running or stopping, even if the GUI
        missed a competing/headless process. SQLite remains authoritative.
        """
        with self.atomic('clear_all_jobs') as state:
            active = self.db.execute(
                "SELECT 1 FROM jobs WHERE status IN ('running','stopping') LIMIT 1"
            ).fetchone()
            if active is not None:
                raise ValueError(
                    'A conversion is still running or stopping. '
                    'Finish or stop it safely before clearing the entire queue.'
                )
            cursor = self.db.execute('DELETE FROM jobs')
            count = cursor.rowcount
            if not count:
                state['changed'] = False
        return count

    def prune_recorded_jobs(self):
        """Clear only completed queue rows already backed by permanent receipts.

        This never deletes historical rows, audio, cached WAVs, or pronunciation
        snapshots. An old completed job with no validated receipt is retained.
        """
        cur = self.db.execute('''DELETE FROM jobs WHERE status='complete' AND id IN (
            SELECT source_job_id FROM completed_parts WHERE source_job_id IS NOT NULL
        )''')
        count = cur.rowcount
        if count:
            self.changed()
        return count

    def claimed_sections(self, book_id, *, voice_path=None, acting_mode=None):
        """Find sections already covered by queued, running, or complete jobs."""
        where = 'book_id=?'
        params = [book_id]
        if voice_path is not None:
            where += " AND COALESCE(voice_path,'')=?"
            params.append(str(voice_path))
        if acting_mode is not None:
            validate_acting_mode(acting_mode)
            where += ' AND acting_mode=?'
            params.append(acting_mode)
        rows = list(self.db.execute(
            f"SELECT indices FROM jobs WHERE {where} AND status IN ('queued','running','complete')",
            params).fetchall())
        rows.extend(self.db.execute(f'SELECT indices FROM completed_parts WHERE {where}',
                                    params).fetchall())
        return {int(i) for row in rows for i in json.loads(row['indices'])}

    def snapshot(self):
        """Consistent, small metadata snapshot; no EPUB or audio data copied."""
        # Include the permanent receipts in the same consistent metadata snapshot.
        own_transaction = not self.db.in_transaction
        if own_transaction:
            self.db.execute('BEGIN')
        try:
            tables = ('books', 'book_sections', 'jobs', 'completed_parts')
            result = {table: [dict(r) for r in self.db.execute(f'SELECT * FROM {table}').fetchall()]
                      for table in tables}
            if own_transaction:
                self.db.commit()
            return result
        except Exception:
            if own_transaction:
                self.db.rollback()
            raise

    def close(self):
        """Commit pending local writes safely before closing; safe if already closed."""
        try:
            try:
                pending = self.db.in_transaction
            except sqlite3.ProgrammingError:
                return
            if pending:
                try:
                    self.db.commit()
                except Exception:
                    self.db.rollback()
                    raise
        finally:
            self.db.close()


class MySQLMirror:
    """Transactional one-way mirror of the local SQLite catalogue into MySQL.

    MySQL outages never interrupt generation. This uses the separate, dedicated
    audiobookai schema; don't make manual edits to mirrored tables.
    """

    def __init__(self, cfg, password):
        """Store MySQL mirror credentials and connection state; SQLite remains canonical."""
        self.cfg = dict(cfg)
        self.password = password
        self.connection = None
        self.last_sync = None
        self.last_error = None
        self.dirty = True

    def connect(self):
        """Open a MySQL connection and create missing tables for the mirror."""
        try:
            import mysql.connector
        except ImportError as exc:
            raise RuntimeError('MySQL driver missing. Install: uv pip install mysql-connector-python') from exc
        self.disconnect()
        # Explicit pure-Python mode reduces dependence on the connector C extension.
        self.connection = mysql.connector.connect(
            host=self.cfg['host'], port=int(self.cfg['port']),
            user=self.cfg['user'], password=self.password,
            database=self.cfg['database'], connection_timeout=4,
            charset='utf8mb4', use_pure=True,
            autocommit=False)
        try:
            cur = self.connection.cursor()
            ddl = [
                '''CREATE TABLE IF NOT EXISTS books (
                    id BIGINT PRIMARY KEY, path LONGTEXT NOT NULL,
                    path_sha256 CHAR(64) NOT NULL UNIQUE,
                    title TEXT NOT NULL, author TEXT NOT NULL,
                    sections INT NOT NULL, words BIGINT NOT NULL,
                    added DATETIME NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
                '''CREATE TABLE IF NOT EXISTS book_sections (
                    book_id BIGINT NOT NULL, section_index INT NOT NULL,
                    title TEXT NOT NULL, words BIGINT NOT NULL, source TEXT NOT NULL,
                    PRIMARY KEY(book_id,section_index),
                    FOREIGN KEY (book_id) REFERENCES books(id) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
                '''CREATE TABLE IF NOT EXISTS jobs (
                    id BIGINT PRIMARY KEY, book_id BIGINT NOT NULL,
                    name TEXT NOT NULL, indices_json JSON NOT NULL,
                    output_name TEXT NOT NULL, status VARCHAR(30) NOT NULL,
                    added DATETIME NOT NULL, finished DATETIME NULL,
                    output_path LONGTEXT NULL, error TEXT,
                    total_chunks BIGINT NOT NULL DEFAULT 0,
                    completed_chunks BIGINT NOT NULL DEFAULT 0,
                    current_section INT NULL,
                    current_chunk INT NOT NULL DEFAULT 0,
                    current_total INT NOT NULL DEFAULT 0,
                    updated DATETIME NULL,
                    voice_path LONGTEXT NULL,
                    acting_mode VARCHAR(20) NOT NULL DEFAULT 'standard',
                    queue_position BIGINT NOT NULL DEFAULT 0,
                    INDEX idx_jobs_status (status,id),
                    FOREIGN KEY(book_id) REFERENCES books(id) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
                '''CREATE TABLE IF NOT EXISTS completed_parts (
                    id BIGINT PRIMARY KEY,
                    book_id BIGINT NOT NULL,
                    source_job_id BIGINT NULL,
                    part_number INT NOT NULL,
                    indices_json JSON NOT NULL,
                    output_name TEXT NOT NULL,
                    output_path LONGTEXT NOT NULL,
                    voice_path LONGTEXT NULL,
                    acting_mode VARCHAR(20) NOT NULL DEFAULT 'standard',
                    finished DATETIME NOT NULL,
                    size_bytes BIGINT NOT NULL,
                    INDEX idx_completed_parts_book (book_id,part_number),
                    FOREIGN KEY(book_id) REFERENCES books(id) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4''',
                '''CREATE TABLE IF NOT EXISTS sync_state (
                    source_name VARCHAR(100) PRIMARY KEY,
                    synced_at DATETIME NOT NULL,
                    book_count INT NOT NULL, job_count INT NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4'''
            ]
            for statement in ddl:
                cur.execute(statement)
            # Existing MySQL installs require a non-destructive column migration.
            cur.execute("SHOW COLUMNS FROM jobs LIKE 'voice_path'")
            if cur.fetchone() is None:
                cur.execute('ALTER TABLE jobs ADD COLUMN voice_path LONGTEXT NULL')
            for table in ('jobs', 'completed_parts'):
                cur.execute(f"SHOW COLUMNS FROM {table} LIKE 'acting_mode'")
                if cur.fetchone() is None:
                    cur.execute(f"ALTER TABLE {table} ADD COLUMN acting_mode VARCHAR(20) NOT NULL DEFAULT 'standard'")
            cur.execute("SHOW COLUMNS FROM jobs LIKE 'queue_position'")
            if cur.fetchone() is None:
                cur.execute('ALTER TABLE jobs ADD COLUMN queue_position BIGINT NOT NULL DEFAULT 0')
            self.connection.commit()
            cur.close()
            self.last_error = None
        except Exception:
            self.disconnect()
            raise
        return True

    def connected(self):
        """Report whether the active MySQL connection can be used."""
        try:
            return bool(self.connection and self.connection.is_connected())
        except Exception:
            return False

    def sync(self, store):
        """Replace mirror metadata with a consistent SQLite snapshot in a transaction."""
        if not self.connected():
            self.connect()
        snapshot = store.snapshot()
        cur = self.connection.cursor()
        try:
            # Replace all rows in one transaction: readers see either the old
            # complete snapshot or the new one. All tables belong only to this
            # local application's MySQL mirror.
            cur.execute('DELETE FROM completed_parts')
            cur.execute('DELETE FROM jobs')
            cur.execute('DELETE FROM book_sections')
            cur.execute('DELETE FROM books')
            books = snapshot['books']
            sections = snapshot['book_sections']
            jobs = snapshot['jobs']
            completed_parts = snapshot['completed_parts']
            if books:
                cur.executemany('''INSERT INTO books
                    (id,path,path_sha256,title,author,sections,words,added)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)''',
                    [(b['id'], b['path'], hashlib.sha256(b['path'].encode('utf-8')).hexdigest(),
                      b['title'], b['author'], b['sections'], b['words'], b['added']) for b in books])
            if sections:
                cur.executemany('''INSERT INTO book_sections
                    (book_id,section_index,title,words,source)
                    VALUES (%s,%s,%s,%s,%s)''',
                    [(s['book_id'], s['section_index'], s['title'], s['words'], s['source']) for s in sections])
            if jobs:
                cur.executemany('''INSERT INTO jobs
                    (id,book_id,name,indices_json,output_name,status,added,finished,
                     output_path,error,total_chunks,completed_chunks,current_section,
                     current_chunk,current_total,updated,voice_path,acting_mode,queue_position)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                    [(j['id'],j['book_id'],j['name'],j['indices'],j['output_name'],j['status'],
                      j['added'],j['finished'],j['output_path'],j['error'],j['total_chunks'],
                      j['completed_chunks'],j['current_section'],j['current_chunk'],
                      j['current_total'],j['updated'],j.get('voice_path'),j.get('acting_mode','standard'),
                      j.get('queue_position',j['id'])) for j in jobs])
            if completed_parts:
                cur.executemany('''INSERT INTO completed_parts
                    (id,book_id,source_job_id,part_number,indices_json,output_name,
                     output_path,voice_path,finished,size_bytes,acting_mode)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                    [(p['id'],p['book_id'],p['source_job_id'],p['part_number'],
                      p['indices'],p['output_name'],p['output_path'],p['voice_path'],
                      p['finished'],p['size_bytes'],p.get('acting_mode','standard')) for p in completed_parts])
            cur.execute('''INSERT INTO sync_state(source_name,synced_at,book_count,job_count)
                           VALUES (%s, %s, %s, %s)
                           ON DUPLICATE KEY UPDATE synced_at=VALUES(synced_at),
                           book_count=VALUES(book_count),job_count=VALUES(job_count)''',
                        ('audiobookai-studio',now(),len(books),len(jobs)))
            self.connection.commit()
            self.dirty = False
            self.last_error = None
            self.last_sync = now()
            return len(books), len(jobs)
        except Exception as exc:
            try:
                self.connection.rollback()
            except Exception:
                pass
            self.dirty = True
            self.last_error = str(exc)
            raise
        finally:
            cur.close()

    def disconnect(self):
        """Close the MySQL connection and clear mirror state."""
        if self.connection is not None:
            try:
                self.connection.close()
            except Exception:
                pass
        self.connection = None
