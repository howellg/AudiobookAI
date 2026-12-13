"""Book planning and protected queue submission. No Qt or speech engine imports."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from audiobookai_convenience import part_export_basename
from audiobookai_pronunciation import snapshot_for_job, snapshot_path_for_job


def fingerprint(section):
    data = json.dumps([section.title, section.text], ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()


def verify_source(snapshot, sections, selected):
    data = json.loads(Path(snapshot).read_text(encoding='utf8'))
    if 'section_hashes' not in data:
        return  # Pre-3.0 or external snapshot.
    hashes = data['section_hashes']
    changed = [i for i in selected if not isinstance(hashes, dict) or
               hashes.get(str(i)) != fingerprint(sections[i - 1])]
    if changed:
        raise ValueError('EPUB changed since queueing at section(s) ' + ranges(changed)
                         + '. Restore the original EPUB or reimport and plan these sections again.')


def ranges(indices):
    spans = []
    for i in indices:
        if spans and spans[-1][1] + 1 == i:
            spans[-1][1] = i
        else:
            spans.append([i, i])
    return ', '.join(str(a) if a == b else f'{a}–{b}' for a, b in spans)


def balanced(indices, words, limit, breaks=()):
    """Minimize number of parts, then minimize the largest normal part by binary search.

    An oversized chapter always occupies its own part. Forced starts split independent
    runs. All other parts stay within the requested word budget.
    """
    if limit <= 0 or any(words[i] < 0 for i in indices):
        raise ValueError('Invalid word budget or section length')
    if list(indices) != sorted(set(indices)):
        raise ValueError('Sections must be unique and in reading order')
    groups = []
    starts = set(breaks)
    for i in indices:
        if not groups or i in starts or words[i] > limit or words[groups[-1][-1]] > limit:
            groups.append([])
        groups[-1].append(i)

    def pack(group, cap):
        parts = []
        size = 0
        for i in group:
            if not parts or size + words[i] > cap:
                parts.append([])
                size = 0
            parts[-1].append(i)
            size += words[i]
        return parts

    result = []
    for group in groups:
        low, high = max(words[i] for i in group), limit
        count = len(pack(group, high))
        while low < high:
            mid = (low + high) // 2
            if len(pack(group, mid)) <= count:
                high = mid
            else:
                low = mid + 1
        result.extend(pack(group, low))
    return result


def coverage(store, book_id, voice, mode, hashes, lookup=snapshot_path_for_job):
    """Return strongest evidence per section, scoped to the exact performance."""
    priority = ['Unplanned', 'Needs retry', 'Missing file', 'Changed', 'Legacy export',
                'Exported', 'Queued', 'Running']
    result = {}
    snapshots = {}
    jobs = [r for r in store.jobs() if r['book_id'] == book_id]
    receipts = store.completed_parts(book_id)
    for raw in [*jobs, *receipts]:
        row = dict(raw)
        if (row['voice_path'] or '') != str(voice or '') or row['acting_mode'] != mode:
            continue
        status = row.get('status', 'complete')
        job_id = row.get('source_job_id', row['id'])
        if job_id not in snapshots:
            try:
                path = lookup(job_id) if job_id else None
                snapshots[job_id] = json.loads(path.read_text(encoding='utf8')).get('section_hashes') if path else None
            except (OSError, ValueError, AttributeError):
                snapshots[job_id] = {}
        saved = snapshots[job_id]
        if status == 'complete':
            try:
                path = Path(row['output_path'] or '')
                available = path.is_file() and path.stat().st_size >= 1024
            except OSError:
                available = False
            label = ('Exported' if saved is not None else 'Legacy export') if available else 'Missing file'
        else:
            label = {'running': 'Running', 'stopping': 'Running', 'queued': 'Queued'}.get(status, 'Needs retry')
        for i in map(int, json.loads(row['indices'])):
            state = label
            if label == 'Exported' and (not isinstance(saved, dict) or saved.get(str(i)) != hashes.get(i)):
                state = 'Changed'
            if priority.index(state) > priority.index(result.get(i, 'Unplanned')):
                result[i] = state
    return result


@dataclass(frozen=True)
class Part:
    number: int
    indices: tuple
    output: str


def reserve(store, book, voice, mode, folder, groups):
    occupied = {r['output_name'] for r in store.jobs() if r['book_id'] == book['id']}
    first = store.next_part_number(book['id'], voice, folder, acting_mode=mode)
    result = []
    for n, group in enumerate(groups, first):
        name = part_export_basename(book['title'], n, group, occupied, folder)
        occupied.add(name)
        result.append(Part(n, tuple(group), name))
    return result


def submit(store, book, voice, mode, folder, parts, hashes, *, snapshot=snapshot_for_job,
           expected_claims=None):
    """Commit all jobs together. Retained snapshots keep rolled-back IDs reserved."""
    selected = [i for part in parts for i in part.indices]
    if not selected or selected != sorted(set(selected)) or any(i not in hashes for i in selected):
        raise ValueError('Select unique sections in reading order.')
    ids = []
    with store.atomic('book_plan'):
        if expected_claims is not None:
            claimed = store.claimed_sections(book['id'], voice_path=str(voice or ''), acting_mode=mode)
            if claimed.intersection(selected) != expected_claims:
                raise ValueError('Queue coverage changed. Reopen the planner to review the new jobs.')
        if reserve(store, book, voice, mode, folder, [p.indices for p in parts]) != parts:
            raise ValueError('Part numbers or files changed. Reopen the planner to refresh the preview.')
        for part in parts:
            label = f'Part {part.number} · sections {ranges(part.indices)}'
            job_id = store.add_job(book['id'], label, list(part.indices), part.output,
                                   voice, pronunciation_required=True, acting_mode=mode)
            snapshot(job_id, book['path'], section_hashes={str(i): hashes[i] for i in part.indices})
            ids.append(job_id)
    return ids


def measured_pace(folder, words, hashes):
    """Use matching rendered chapters only, weighting by actual playback duration."""
    try:
        records = json.loads((folder / 'manifest.json').read_text(encoding='utf8'))['chapters']
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(records, dict):
        return None
    samples = {}
    seconds = count = total = 0
    for i, n in words.items():
        try:
            row = records[str(i)]
            path = Path(row['pronunciation_snapshot'])
            if path not in samples:
                samples[path] = json.loads(path.read_text(encoding='utf8'))['section_hashes']
            if samples[path][str(i)] != hashes[i] or not Path(row['wav']).is_file():
                continue
            duration = int(row['samples']) / int(row['sample_rate'])
            if duration <= 0 or not 60 <= n * 60 / duration <= 300:
                continue
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
            continue
        total += n
        seconds += duration
        count += 1
    return (round(total * 60 / seconds), count) if seconds else None


def revision(old, new):
    """Compare by EPUB position because that is what existing queue jobs reference."""
    previous = {s.index: fingerprint(s) for s in old}
    current = {s.index: fingerprint(s) for s in new}
    return (sorted(current.keys() - previous.keys()),
            sorted(i for i in previous.keys() & current.keys() if previous[i] != current[i]),
            sorted(previous.keys() - current.keys()))
