"""Offline checks for measurement, historical comparison and live refresh."""
import csv
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from audiobookai_insights import Run, read_log


def chunk(n, source='fresh', audio=2, wall=4):
    return dict(event='chunk_done', index=1, chunk=n, source=source,
                audio_seconds=audio, seconds=wall)


class InsightsTests(unittest.TestCase):
    def test_weighted_speed_and_replay(self):
        run = Run('Part')
        for event in [chunk(1), chunk(2, audio=10, wall=6), chunk(2), chunk(3, 'cached'),
                      chunk(4, 'edited'), chunk(5, 'recovered'), chunk(6, 'unknown')]:
            run.record(event)
        self.assertAlmostEqual(run.total.speed, 1.2)
        self.assertAlmostEqual(run.total.reuse, 1/3)
        self.assertEqual(run.total.fresh, 2)

    def test_history_and_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Run('Part')
            run.record(chunk(1, 'cached'))
            run.record(dict(event='chapter_done', index=2, cached=True))
            run.status = 'Interrupted'
            run.save(tmp)
            saved = Run.load(next(Path(tmp).glob('*.json')))
            self.assertEqual(saved.total, run.total)
            self.assertIsNone(saved.total.speed)
            self.assertEqual(saved.skipped, {2})
            path = Path(tmp) / 'report.csv'
            saved.export(path)
            with path.open() as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(rows[-1]['whole_section_reused'], 'True')
            self.assertEqual(rows[0]['cache_fraction'], '1.0')

    def test_legacy_logs(self):
        lines = ['2026-01-05T12:15:00+00:00 Generated 7.00s in 8.00s',
                 'Section 3: chunk 8/50 complete · 8.0s · generated/cache',
                 'Using cached audio.', 'Generated 3.00s in 4.00s',
                 'Section 3: chunk 9/50 complete', 'Using cached audio.']
        run = read_log(lines, 'example')
        self.assertEqual(run.total.speed, .875)
        self.assertEqual(run.total.recovered, 1)
        self.assertEqual(run.total.cached, 0)
        with self.assertRaises(ValueError):
            read_log(lines + lines, 'overlap')

    def test_live_transition(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QWidget
        from audiobookai_insights_ui import Insights
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            parent = QWidget()
            parent.diagnostic_dir = Path(tmp)
            parent.insights_run = first = Run('One')
            window = Insights(parent)
            first.record(chunk(1))
            window.refresh()
            self.assertEqual(window.table.item(0, 1).text(), '0.500×')
            first.status = 'Complete'
            parent.insights_run = Run('Two')
            parent.insights_run.record(chunk(1, audio=4))
            window.refresh()
            window.baseline.setCurrentIndex(1)
            self.assertIn('+100.0%', window.delta.text())
            window.close()
            app.processEvents()
