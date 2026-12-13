"""On-demand, non-modal performance report for Studio."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from pathlib import Path
from audiobookai_insights import Run, read_log, reuse_text, speed_text


def compare(current, baseline):
    if not baseline:
        return 'Choose a baseline to compare fresh narration speed and cache reuse.'
    a, b = current.total, baseline.total
    parts = []
    if a.speed and b.speed:
        parts.append(f'Speed {a.speed / b.speed - 1:+.1%}')
        if min(a.fresh, b.fresh) < 20:
            parts.append('Small sample (under 20 fresh chunks)')
    if a.reuse is not None and b.reuse is not None:
        parts.append(f'Cache {(a.reuse - b.reuse) * 100:+.1f} percentage points')
    if current.status == 'Log excerpt' or baseline.status == 'Log excerpt':
        parts.append('Excerpts may overlap and use successful attempt timings.')
    return '   ·   '.join(parts) or 'No comparable measurements yet.'


class Insights(QDialog):
    def __init__(self, studio):
        super().__init__(studio)
        self.studio = studio
        self.folder = studio.diagnostic_dir / 'insights'
        self.setWindowTitle('Narration Insights')
        self.resize(980, 540)
        self.setAttribute(Qt.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        self.current, self.baseline = QComboBox(), QComboBox()
        for label, box in [('Run', self.current), ('Compare with', self.baseline)]:
            line = QHBoxLayout()
            line.addWidget(QLabel(label))
            line.addWidget(box, 1)
            layout.addLayout(line)
        self.current.addItem('Live / latest queue job', None)
        self.baseline.addItem('No comparison', None)
        self.summary = QLabel()
        self.delta = QLabel()
        for widget in (self.summary, self.delta):
            widget.setWordWrap(True)
            layout.addWidget(widget)
        columns = ['Section', 'Speed', 'Reuse', 'Fresh', 'Cached', 'Edited', 'Split',
                   'Unknown', 'Retries', 'Fresh audio (s)', 'Fresh time (s)']
        self.table = QTableWidget(0, len(columns))
        self.table.setHorizontalHeaderLabels(columns)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        layout.addWidget(self.table)
        note = QLabel('Speed = fresh audio ÷ fresh chunk time, including retries. '
                      'Reuse = cached ÷ (cached + fresh). Edited takes, split recoveries and '
                      'whole chapters reused from disk are excluded from both. '
                      'Model loading, assembly and M4B export are excluded.')
        note.setWordWrap(True)
        layout.addWidget(note)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        for title, action in [('Open Studio log…', self.open_log), ('Export CSV…', self.export),
                              ('Close', self.close)]:
            button = QPushButton(title)
            button.clicked.connect(action)
            bar.addWidget(button)
        self.known = set()
        self.last_view = None
        self.previous_live = None
        self.history()
        self.current.currentIndexChanged.connect(self.refresh)
        self.baseline.currentIndexChanged.connect(self.refresh)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1500)
        self.refresh()

    def add(self, run):
        title = f'{run.started}  ·  {run.label}  ·  {run.status}'
        for box in (self.current, self.baseline):
            box.addItem(title, run)
        self.known.add(run.key)

    def history(self):
        for path in sorted(self.folder.glob('*.json'), reverse=True)[:100]:
            if path.stem in self.known:
                continue
            try:
                self.add(Run.load(path))
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
                continue

    def selected(self):
        return self.current.currentData() or getattr(self.studio, 'insights_run', None)

    def refresh(self, *_):
        latest = getattr(self.studio, 'insights_run', None)
        for candidate in (self.previous_live, latest):
            if candidate and candidate.status != 'Running' and candidate.key not in self.known:
                self.add(candidate)
        self.previous_live = latest
        run = self.selected()
        baseline = self.baseline.currentData()
        state = (run, baseline, run.status if run else None,
                 tuple(run.last.items()) if run else (), len(run.skipped) if run else 0)
        if state == self.last_view:
            return
        self.last_view = state
        if not run:
            self.table.setRowCount(0)
            self.summary.setText('Start a job, choose a saved run or open a detailed Studio log.')
            self.delta.clear()
            return
        total = run.total
        self.summary.setTextFormat(Qt.PlainText)
        self.summary.setText(f'{run.label}  ·  {run.status}  ·  {speed_text(total.speed)} real time'
                             f'  ·  {reuse_text(total.reuse)} cache reuse  ·  '
                             f'{len(run.skipped)} whole sections reused')
        self.delta.setText(compare(run, baseline))
        rows = [('All', total)]
        if baseline:
            rows.append(('Baseline', baseline.total))
        rows.extend(sorted(run.sections.items()))
        self.table.setRowCount(len(rows))
        for i, (name, t) in enumerate(rows):
            values = [name, speed_text(t.speed), reuse_text(t.reuse), t.fresh, t.cached,
                      t.edited, t.recovered, t.unknown, t.retries, f'{t.audio:.2f}', f'{t.wall:.2f}']
            for j, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if i == 0:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.table.setItem(i, j, item)
        self.table.resizeColumnsToContents()

    def open_log(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Open one Studio attempt',
                    str(self.studio.diagnostic_dir), 'Studio logs (*.log *.txt);;All files (*)')
        if path:
            try:
                with open(path, encoding='utf8', errors='replace') as lines:
                    self.add(read_log(lines, Path(path).name))
                self.current.setCurrentIndex(self.current.count() - 1)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, 'Cannot read report', str(exc))

    def export(self):
        run = self.selected()
        if not run:
            return
        path, _ = QFileDialog.getSaveFileName(self, 'Export measurements',
                                              'narration-insights.csv', 'CSV (*.csv)')
        if path:
            try:
                run.export(path)
            except OSError as exc:
                QMessageBox.warning(self, 'Cannot save report', str(exc))
