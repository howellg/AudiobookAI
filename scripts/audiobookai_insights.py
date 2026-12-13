"""Local narration measurements. No Qt, model, or audio dependencies."""
from dataclasses import asdict, dataclass
from datetime import datetime
import csv
import json
import math
from pathlib import Path
import re
from uuid import uuid4


@dataclass
class Totals:
    fresh: int = 0
    cached: int = 0
    edited: int = 0
    recovered: int = 0
    unknown: int = 0
    retries: int = 0
    audio: float = 0.0
    wall: float = 0.0

    @property
    def speed(self):
        return self.audio / self.wall if self.wall else None

    @property
    def reuse(self):
        known = self.fresh + self.cached
        return self.cached / known if known else None

    def add(self, source, audio, wall, retries):
        setattr(self, source, getattr(self, source) + 1)
        self.retries += retries
        if source == 'fresh':
            self.audio += audio
            self.wall += wall


def speed_text(value):
    return f'{value:.3f}×' if value is not None else '—'


def reuse_text(value):
    return f'{value:.1%}' if value is not None else '—'


class Run:
    def __init__(self, label):
        self.label = label
        self.started = datetime.now().astimezone().isoformat(timespec='seconds')
        self.key = datetime.now().strftime('%Y%m%d-%H%M%S-%f-') + uuid4().hex[:8]
        self.status = 'Running'
        self.sections = {}
        self.total = Totals()
        self.last = {}
        self.skipped = set()

    def record(self, event):
        section = int(event['index'])
        if event['event'] == 'chapter_done' and event.get('cached'):
            self.skipped.add(section)
        if event['event'] != 'chunk_done':
            return
        chunk = int(event['chunk'])
        if chunk <= self.last.get(section, 0):
            return
        source = 'edited' if event.get('edited') else event.get('source')
        audio = float(event.get('audio_seconds') or 0)
        wall = float(event.get('seconds') or 0)
        if source not in ('fresh', 'cached', 'edited', 'recovered'):
            source = 'unknown'
        if source == 'fresh' and not all(math.isfinite(x) and x > 0 for x in (audio, wall)):
            source = 'unknown'
        retries = max(0, int(event.get('retries', 0)))
        self.last[section] = chunk
        for row in (self.total, self.sections.setdefault(section, Totals())):
            row.add(source, audio, wall, retries)

    def save(self, folder):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (self.key + '.json')
        data = dict(label=self.label, started=self.started, status=self.status,
                    skipped=sorted(self.skipped),
                    sections={i: asdict(t) for i, t in self.sections.items()})
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps(data, allow_nan=False), encoding='utf8')
        temp.replace(path)

    @classmethod
    def load(cls, path):
        data = json.loads(path.read_text(encoding='utf8'))
        run = cls(str(data['label']))
        run.key = path.stem
        run.started = str(data['started'])
        run.status = str(data['status'])
        run.skipped = set(data['skipped'])
        for index, values in data['sections'].items():
            row = Totals(**values)
            for name, value in asdict(row).items():
                if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    raise ValueError('Invalid metric')
                setattr(run.total, name, getattr(run.total, name) + value)
            run.sections[int(index)] = row
        return run

    def export(self, path):
        with open(path, 'w', newline='', encoding='utf8') as output:
            writer = csv.writer(output)
            writer.writerow(['section', *asdict(self.total), 'speed_x', 'cache_fraction', 'whole_section_reused'])
            for key, row in [('All', self.total), *sorted(self.sections.items())]:
                writer.writerow([key, *asdict(row).values(), row.speed, row.reuse, False])
            for section in sorted(self.skipped):
                writer.writerow([section, *([''] * 10), True])


GENERATED = re.compile(r'Generated ([0-9.]+)s in ([0-9.]+)s')
DONE = re.compile(r'Section (\d+): chunk (\d+)/\d+ complete')
STAMP = re.compile(r'^\d{4}-\d\d-\d\dT\S+\s+')


def read_log(lines, label):
    """Read one historical excerpt, pairing outcomes with their completion markers."""
    run = Run(label)
    run.status = 'Log excerpt'
    outcomes = []
    retries = 0
    for raw in lines:
        line = STAMP.sub('', raw.strip())
        match = GENERATED.fullmatch(line)
        done = DONE.match(line)
        if match:
            outcomes.append(('fresh', *map(float, match.groups())))
        elif line == 'Using cached audio.':
            outcomes.append(('cached', 0, 0))
        elif line.startswith('Using edited take #'):
            outcomes.append(('edited', 0, 0))
        elif re.search(r': attempt \d+/\d+ failed:', line):
            retries += 1
        elif done:
            section, chunk = map(int, done.groups())
            if chunk <= run.last.get(section, 0):
                raise ValueError('Overlapping chunks or multiple attempts. Select one excerpt.')
            source, audio, wall = (outcomes[0] if len(outcomes) == 1 else
                                   ('recovered' if outcomes else 'unknown', 0, 0))
            run.record(dict(event='chunk_done', index=section, chunk=chunk, source=source,
                            seconds=wall, audio_seconds=audio, retries=retries))
            outcomes.clear()
            retries = 0
        elif re.match(r'^\d+/\d+: ', line):
            outcomes.clear()
            retries = 0
    if not run.sections:
        raise ValueError('No Studio chunk completion lines found.')
    return run
