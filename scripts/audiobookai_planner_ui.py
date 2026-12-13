"""Section selection, source inspection and M4B preview for one narrator edition."""
from collections import Counter
import json
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from audiobookai_planner import balanced, coverage, fingerprint, measured_pace, ranges, reserve, submit
from audiobookai_pronunciation import apply_rules, effective_rules, rules_digest


def duration(seconds):
    minutes = round(seconds / 60)
    return f'{minutes // 60}h {minutes % 60:02d}m' if minutes >= 60 else f'{minutes}m' if minutes else '<1m'


def line(layout):
    bar = QHBoxLayout()
    layout.addLayout(bar)
    return bar


def button(bar, text, handler):
    control = QPushButton(text)
    control.setAutoDefault(False)
    control.clicked.connect(handler)
    bar.addWidget(control)
    return control


def plain(text=''):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


class Planner(QDialog):
    def __init__(self, studio, voice, mode, story):
        super().__init__(studio)
        self.studio = studio
        self.voice, self.mode = voice, mode
        self.store = studio.store
        self.book = self.store.book(studio.current_book_id)
        self.path = Path(self.book['path'])
        self.folder = studio.converter.book_folder(self.path, voice, mode)
        self.sections = list(studio.sections)
        self.words = {s.index: len(s.text.split()) for s in self.sections}
        self.hashes = {s.index: fingerprint(s) for s in self.sections}
        self.rules = effective_rules(self.path)
        self.states = coverage(self.store, self.book['id'], voice, mode, self.hashes)
        self.claimed = self.store.claimed_sections(self.book['id'], voice_path=str(voice or ''), acting_mode=mode)
        self.story = {s.index for s in self.sections if story.match(s.title)} or set(self.words)
        self.initial = set(studio.selected_indices())
        from hashlib import sha256
        identity = sha256(str(self.path.resolve()).encode()).hexdigest()[:24]
        self.key = f"planner/{identity}/{mode}/{Path(voice).stem if voice else 'default'}"
        self.setWindowTitle('Book Planner')
        self.resize(1110, 720)
        layout = QVBoxLayout(self)
        title = plain(f"{self.book['title']}   ·   {studio.selected_narrator().name}   ·   {mode}")
        font = title.font()
        font.setPointSize(14)
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        counts = Counter(self.states.get(i, 'Unplanned') for i in self.words)
        layout.addWidget(plain('    ·    '.join(f'{v} {k.lower()}' for k, v in counts.items())))
        controls = line(layout)
        self.minutes = self.spin(controls, 'Max minutes per part', 5, 1440, 'minutes', 120)
        self.wpm = self.spin(controls, 'Words/min', 60, 300, 'wpm', 130)
        pace = measured_pace(self.folder, self.words, self.hashes)
        if pace:
            rate, count = pace
            button(controls, f'Use {rate} wpm ({count} rendered)', lambda: self.wpm.setValue(rate))
        controls.addStretch()
        button(controls, 'Save plan', self.save)
        button(controls, 'Restore plan', self.restore)
        bar = line(layout)
        button(bar, 'Remaining story', self.remaining)
        button(bar, 'Generate selection', lambda: self.select(self.initial))
        button(bar, 'All', lambda: self.select(set(self.words)))
        button(bar, 'None', lambda: self.select(set()))
        self.search = QLineEdit()
        self.search.setPlaceholderText('Filter by section, title or status…')
        self.search.setClearButtonEnabled(True)
        bar.addWidget(self.search, 1)
        splitter = QSplitter()
        layout.addWidget(splitter, 1)
        self.source = QTableWidget(len(self.sections), 5)
        self.source.setHorizontalHeaderLabels(['Use', 'Section', 'Words', 'Status', 'Start part'])
        studio.setup_table(self.source)
        self.source.horizontalHeader().setStretchLastSection(False)
        self.source.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        splitter.addWidget(self.source)
        for row, s in enumerate(self.sections):
            for col, value in enumerate(('', f'{s.index}  {s.title}', f'{self.words[s.index]:,}',
                                         self.states.get(s.index, 'Unplanned'), '')):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if col in (0, 4):
                    item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                    item.setCheckState(Qt.Unchecked)
                    item.setToolTip('Include this section' if not col else 'Begin a new part here if included')
                self.source.setItem(row, col, item)
        for col, width in [(0, 46), (2, 76), (3, 125), (4, 88)]:
            self.source.setColumnWidth(col, width)
        tabs = QTabWidget()
        splitter.addWidget(tabs)
        splitter.setSizes([620, 460])
        self.preview = QTableWidget(0, 4)
        self.preview.setHorizontalHeaderLabels(['Part', 'Sections', 'Words', 'Audio ≈'])
        studio.setup_table(self.preview)
        self.preview.horizontalHeader().setStretchLastSection(False)
        self.preview.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.preview.setColumnWidth(0, 60)
        self.preview.setColumnWidth(2, 78)
        self.preview.setColumnWidth(3, 96)
        tabs.addTab(self.preview, 'M4B parts')
        reader = QWidget()
        pane = QVBoxLayout(reader)
        self.apply = QCheckBox(f'Preview pronunciation substitutions ({len(self.rules)} rules)')
        pane.addWidget(self.apply)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        pane.addWidget(self.text)
        pane.addWidget(plain('Text preview only. Actual substitutions run after speech chunking.'))
        tabs.addTab(reader, 'Section text')
        self.summary = plain()
        layout.addWidget(self.summary)
        self.warning = plain()
        layout.addWidget(self.warning)
        layout.addWidget(plain('Remaining story skips active, queued and existing exports. Legacy exports lack '
                               'text fingerprints. Filters only hide rows. Hover over a part to see its filename.'))
        footer = line(layout)
        self.start = QCheckBox('Start queue after adding')
        self.start.setChecked(studio.autorun.isChecked())
        footer.addWidget(self.start)
        footer.addStretch()
        button(footer, 'Cancel', self.reject)
        self.queue = button(footer, 'Add planned parts', self.commit)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.rebuild)
        for signal in (self.source.itemChanged, self.minutes.valueChanged, self.wpm.valueChanged):
            signal.connect(self.schedule)
        self.source.currentCellChanged.connect(self.read)
        self.apply.toggled.connect(self.read)
        self.search.textChanged.connect(self.filter)
        self.source.setCurrentCell(0, 1)
        self.remaining()

    def spin(self, bar, label, lo, hi, name, default):
        bar.addWidget(QLabel(label))
        box = QSpinBox()
        box.setRange(lo, hi)
        box.setValue(self.studio.prefs.value(self.key + '/' + name, default, type=int))
        bar.addWidget(box)
        return box

    def filter(self, query):
        for row in range(len(self.sections)):
            value = ' '.join(self.source.item(row, col).text() for col in (1, 3))
            self.source.setRowHidden(row, query.casefold() not in value.casefold())

    def read(self, *_):
        row = self.source.currentRow()
        if row >= 0:
            text = self.sections[row].text
            self.text.setPlainText(apply_rules(text, self.rules) if self.apply.isChecked() else text)

    def remaining(self):
        self.select({i for i in self.story if self.states.get(i) not in
                     ('Running', 'Queued', 'Exported', 'Legacy export')})

    def select(self, selected, starts=None):
        self.source.blockSignals(True)
        for row, s in enumerate(self.sections):
            self.source.item(row, 0).setCheckState(Qt.Checked if s.index in selected else Qt.Unchecked)
            if starts is not None:
                self.source.item(row, 4).setCheckState(Qt.Checked if s.index in starts else Qt.Unchecked)
        self.source.blockSignals(False)
        self.rebuild()

    def checked(self, col):
        return [s.index for row, s in enumerate(self.sections)
                if self.source.item(row, col).checkState() == Qt.Checked]

    def save(self):
        prefs = self.studio.prefs
        for key, box in [('minutes', self.minutes), ('wpm', self.wpm)]:
            prefs.setValue(self.key + '/' + key, box.value())
        data = {'use': self.checked(0), 'starts': self.checked(4), 'hashes': self.hashes}
        prefs.setValue(self.key + '/plan', json.dumps(data))
        prefs.sync()
        QMessageBox.information(self, 'Plan saved', 'Saved this selection, part starts and timing for this edition.')

    def restore(self):
        try:
            data = json.loads(self.studio.prefs.value(self.key + '/plan', 'null'))
            if not data:
                raise ValueError('No plan saved for this edition.')
            chosen = set(data['use'])
            starts = set(data['starts'])
            if any(i not in self.hashes or data['hashes'].get(str(i)) != self.hashes[i]
                   for i in chosen | starts):
                raise ValueError('Saved sections changed or moved. Review the current text and save a new plan.')
            for name, box in [('minutes', self.minutes), ('wpm', self.wpm)]:
                box.setValue(self.studio.prefs.value(self.key + '/' + name, box.value(), type=int))
            self.select(chosen, starts)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            QMessageBox.warning(self, 'Cannot restore plan', str(exc))

    def schedule(self, *_):
        self.queue.setEnabled(False)
        self.timer.start(150)

    def rebuild(self):
        self.timer.stop()
        selected = self.checked(0)
        limit = self.minutes.value() * self.wpm.value()
        groups = balanced(selected, self.words, limit, self.checked(4))
        try:
            self.parts = reserve(self.store, self.book, self.voice, self.mode, self.folder, groups)
        except Exception as exc:
            self.queue.setEnabled(False)
            self.warning.setText(str(exc))
            return
        self.preview.setRowCount(len(groups))
        total = 0
        for row, part in enumerate(self.parts):
            words = sum(self.words[i] for i in part.indices)
            total += words
            time = duration(60 * words / self.wpm.value())
            values = (part.number, ranges(part.indices), f'{words:,}', time + (' ⚠' if words > limit else ''))
            for col, val in enumerate(values):
                item = QTableWidgetItem(str(val))
                item.setToolTip(part.output + '.m4b' + '\n' + ranges(part.indices))
                self.preview.setItem(row, col, item)
        self.summary.setText(f'{len(selected)} sections   ·   {total:,} words   ·   {len(groups)} M4B parts'
                             f'   ·   Estimated audio {duration(60 * total / self.wpm.value()) if total else "—"}')
        warnings = []
        long = [i for i in selected if self.words[i] > limit]
        if long:
            warnings.append('Over target, kept intact: ' + ranges(long))
        overlap = sorted(self.claimed.intersection(selected))
        if overlap:
            warnings.append(f'{len(overlap)} sections already have jobs or export history.')
        self.warning.setText('   ·   '.join(warnings))
        self.queue.setEnabled(bool(total))

    def commit(self):
        if self.timer.isActive() or not self.parts:
            return
        overlap = self.claimed.intersection(self.checked(0))
        if overlap and QMessageBox.question(self, 'Existing jobs or history',
                'Queue another copy of sections ' + ranges(sorted(overlap)) + '?',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            if rules_digest(effective_rules(self.path)) != rules_digest(self.rules):
                raise ValueError('Pronunciation rules changed. Reopen Book Planner.')
            if not self.path.is_file():
                raise ValueError('Restore the source EPUB before queueing.')
            submit(self.store, self.book, self.voice, self.mode, self.folder, self.parts,
                   self.hashes, expected_claims=overlap)
        except Exception as exc:
            QMessageBox.warning(self, 'Could not queue plan', str(exc))
            return
        self.accept()
