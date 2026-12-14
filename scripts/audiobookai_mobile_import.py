"""Two-step remote library imports. No caller-supplied destination paths."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import secrets
import stat
import tempfile
import time
from urllib.parse import unquote
import zipfile

from audiobookai_mobile import MAX_EPUB
from audiobookai_planner import fingerprint


def _folder(root):
    folder = root / 'books'
    if folder.is_symlink():
        raise ValueError('Remote import needs a regular books directory.')
    folder.mkdir(exist_ok=True)
    return folder


def _file(folder, name):
    if (not isinstance(name, str) or len(name) > 190 or name.startswith('.')
            or not name.lower().endswith('.epub') or any(c in name for c in '/\\\0')
            or any(ord(c) < 32 for c in name)):
        raise ValueError('Choose an EPUB directly inside books/.')
    path = folder / name
    if path.is_symlink():
        raise ValueError('Linked EPUBs are not supported for remote imports.')
    return path


def _read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_EPUB:
            raise ValueError('Select a regular EPUB up to 24 MiB.')
        data = stream.read(MAX_EPUB + 1)
        if not data or len(data) != info.st_size:
            raise ValueError('File changed during transfer. Finish copying and retry.')
        return data


def _parse(conv, data, name):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_EPUB:
        raise ValueError('Choose an EPUB up to 24 MiB.')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if (len(archive.infolist()) > 8000 or
                    sum(item.file_size for item in archive.infolist()) > 180 * 1024**2
                    or 'META-INF/container.xml' not in archive.namelist()):
                raise ValueError('Invalid or oversized EPUB.')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_bytes(data)
            title, author, sections = conv.load_epub(path)
    except Exception as exc:
        raise ValueError('Cannot read EPUB. Check the file and transfer size.') from exc
    if not sections:
        raise ValueError('No readable sections.')
    return title, author, sections


def _identity(title, author):
    return tuple(' '.join(x.split()).casefold() for x in (title, author))


def _stage(folder, data):
    with tempfile.NamedTemporaryFile(dir=folder, delete=False, suffix='.partial') as f:
        path = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except Exception:
            path.unlink(missing_ok=True)
            raise
    return path


def remote_import(studio, root, action, payload):
    folder = _folder(root)
    pending = getattr(studio, '_remote_review', None)
    if pending and pending['expires'] < time.monotonic():
        studio._remote_review = None
    if action == 'files':
        files = []
        for path in folder.iterdir():
            try:
                if (_file(folder, path.name).is_file() and path.stat().st_size <= MAX_EPUB):
                    files.append({'name': path.name, 'modified': path.stat().st_mtime})
            except (ValueError, OSError):
                continue
        return {'files': sorted(files, key=lambda f: -f['modified'])}
    if action == 'accept_import':
        pending = getattr(studio, '_remote_review', None)
        if (not pending or pending['expires'] < time.monotonic()
                or payload.get('token') != pending['token']):
            raise ValueError('Review expired. Select the EPUB again.')
        studio._remote_review = None
        return _accept(studio, folder, pending)

    uploaded = action == 'review_upload'
    name = unquote(payload['filename']) if uploaded else payload.get('name')
    source = _file(folder, name)
    data = payload.get('content') if uploaded else _read(source)
    title, author, sections = _parse(studio.converter, data, name)
    books = studio.store.books()
    match = next((b for b in books if b['path'] == str(source)), None)
    if match is None:
        matches = [b for b in books if _identity(b['title'], b['author']) == _identity(title, author)]
        if len(matches) > 1:
            raise ValueError('Multiple editions match. Use the original filename.')
        match = matches[0] if matches else None
    previous = None
    old = 0
    baseline = None
    if match:
        dest = _file(folder, Path(match['path']).name)
        if str(dest) != match['path']:
            raise ValueError('Only books inside books/ can be updated remotely.')
        if _identity(match['title'], match['author']) != _identity(title, author):
            raise ValueError('Title or author changed. Review the edition on your laptop.')
        previous = _read(dest)
        old = match['sections']
        baseline = studio.store.source_hashes(match['id'])
        if baseline is None:
            cached = studio.book_cache.get(match['id'])
            if cached and len(cached[2]) == old:
                baseline = [fingerprint(s) for s in cached[2]]
            elif previous != data:
                prior = _parse(studio.converter, previous, dest.name)[2]
                baseline = [fingerprint(s) for s in prior]
        if baseline is None or len(baseline) != old:
            raise ValueError('Missing original text for comparison. Review this legacy book in Studio first.')
        if [fingerprint(s) for s in sections[:old]] != baseline:
            raise ValueError('Earlier sections changed or disappeared. Review in Studio before replacing.')
        if len(sections) == old:
            raise ValueError('Already up to date. No new sections.')
        if previous != data:
            existing = _parse(studio.converter, previous, dest.name)[2]
            if [fingerprint(s) for s in existing] != baseline:
                raise ValueError('The original file also changed. Review the laptop copy first.')
    else:
        dest = source
        if dest.exists():
            previous = _read(dest)
            if previous != data:
                raise ValueError('A different file already uses this name. Rename the upload.')
    token = secrets.token_hex(24)
    studio._remote_review = dict(token=token, expires=time.monotonic()+600, data=data,
        previous=previous, name=dest.name, source=None if uploaded else name,
        book_id=match['id'] if match else None, title=title, author=author,
        sections=sections, old=old, baseline=baseline)
    return dict(token=token, title=title, author=author, name=dest.name, old=old,
                replacing=bool(match and previous != data),
                total=len(sections), added=[s.title for s in sections[old:old+10]])


def _accept(studio, folder, review):
    dest = _file(folder, review['name'])
    data, previous = review['data'], review['previous']
    if review['source'] and _read(_file(folder, review['source'])) != data:
        raise ValueError('Source changed. Review again.')
    match = next((b for b in studio.store.books() if b['path'] == str(dest)), None)
    if (match['id'] if match else None) != review['book_id']:
        raise ValueError('Library changed. Review again.')
    if match:
        hashes = studio.store.source_hashes(match['id'])
        if match['sections'] != review['old'] or (hashes and hashes != review['baseline']):
            raise ValueError('Book changed. Review again.')
        if any(j['book_id'] == match['id'] and j['status'] in ('running','stopping')
               for j in studio.store.jobs()):
            raise ValueError('Wait for the active part of this book to finish.')
    if (previous is None and dest.exists()) or (previous is not None and _read(dest) != previous):
        raise ValueError('Destination changed. Review again.')
    backup = None
    if previous != data:
        tmp = _stage(folder, data)
        try:
            if previous is None:
                os.link(tmp, dest)
            else:
                backup = folder / ('.previous-' + hashlib.sha256(previous).hexdigest() + '.bak')
                if not backup.exists():
                    copy = _stage(folder, previous)
                    try:
                        os.link(copy, backup)
                    finally:
                        copy.unlink()
                if _read(backup) != previous or _read(dest) != previous:
                    raise ValueError('Source or backup changed. Review again.')
                os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
    details = review['title'], review['author'], review['sections']
    try:
        book_id = studio.store.import_book(dest, *details)
    except Exception:
        studio.store.db.rollback()
        if previous != data and _read(dest) == data:
            if backup:
                os.replace(_stage(folder, previous), dest)
            else:
                dest.unlink()
        raise
    studio.book_cache[book_id] = details
    studio.refresh_books(select_id=book_id)
    return dict(book_id=book_id, first=review['old']+1, total=len(details[2]),
                message='Book updated.' if match else 'Book imported.')
