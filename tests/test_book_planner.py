"""V3 production planning and real SQLite / Qt integration checks."""
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import itertools
import json
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from audiobookai_planner import balanced, coverage, fingerprint, reserve, submit, verify_source
from audiobookai_pronunciation import snapshot_for_job, load_snapshot, save_rule
from audiobookai_storage import Store


class Grouping(unittest.TestCase):
    def test_balance_against_exhaustive_partitions(self):
        for lengths in itertools.product([1, 3, 5], repeat=5):
            words = dict(enumerate(lengths, 1))
            parts = balanced(list(words), words, 8)
            self.assertEqual(sum(parts, []), list(words))
            choices = []
            for mask in range(16):
                cuts = [0] + [i for i in range(1, 5) if mask & (1 << (i-1))] + [5]
                peak = max(sum(lengths[a:b]) for a, b in zip(cuts, cuts[1:]))
                if peak <= 8:
                    choices.append((len(cuts)-1, peak))
            self.assertEqual((len(parts), max(sum(words[i] for i in p) for p in parts)), min(choices))

    def test_breaks_gaps_and_oversize(self):
        self.assertEqual(balanced([1, 3, 4, 5, 7], {1: 2, 3: 1, 4: 11, 5: 2, 7: 2}, 10, [3]),
                         [[1], [3], [4], [5, 7]])
        self.assertEqual(balanced([], {}, 10), [])
        with self.assertRaises(ValueError):
            balanced([2, 2], {2: 3}, 10)


class BookPlan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / 'studio.sqlite3')
        self.addCleanup(self.store.close)
        self.path = self.root / 'demo.epub'
        self.path.touch()
        self.sections = [SimpleNamespace(index=i, title=f'Chapter {i}', text='Novel ' * 100,
                                        source=f'{i}.html') for i in range(1, 5)]
        self.book = self.store.book(self.store.import_book(self.path, 'Demo', 'Author', self.sections))
        self.hashes = {s.index: fingerprint(s) for s in self.sections}
        self.snaps = self.root / 'pronunciation/jobs'
        self.dictionary = self.root / 'dict.json'
        self.write = partial(snapshot_for_job, dictionary_path=self.dictionary, snapshot_dir=self.snaps)
        self.args = (self.store, self.book, None, 'standard', self.root)
        self.parts = reserve(*self.args, [[1, 2], [3, 4]])

    def lookup(self, jid):
        return self.snaps / f'job_{jid}.json'

    def test_snapshots_freeze_rules_and_allow_appends(self):
        save_rule('global', None, 'Novel', 'Novell', self.dictionary)
        ids = submit(*self.args, self.parts, self.hashes, snapshot=self.write)
        for jid in ids:
            self.assertTrue(load_snapshot(self.lookup(jid)))
            indices = json.loads(self.store.job(jid)['indices'])
            verify_source(self.lookup(jid), self.sections + [self.sections[-1]], indices)
        self.sections[0].text = 'Replacement'
        with self.assertRaisesRegex(ValueError, 'EPUB changed'):
            verify_source(self.lookup(ids[0]), self.sections, [1, 2])
        verify_source(self.lookup(ids[1]), self.sections, [3, 4])
        verify_source(self.write(90, self.path), self.sections, [1])

    def test_batch_failure_and_new_ids(self):
        def fail_second(job_id, *args, **kwargs):
            if job_id == 2:
                raise OSError('simulated full disk')
            return self.write(job_id, *args, **kwargs)
        with self.assertRaises(OSError):
            submit(*self.args, self.parts, self.hashes, snapshot=fail_second)
        self.assertFalse(self.store.jobs())
        self.assertFalse(self.store.db.in_transaction)
        ids = submit(*self.args, self.parts, self.hashes, snapshot=self.write)
        self.assertGreater(ids[0], 1)
        self.assertEqual(len(self.store.jobs()), 2)

    def test_stale_preview_cannot_overwrite(self):
        path = self.root / (self.parts[0].output + '.m4b')
        path.write_bytes(b'original')
        with self.assertRaisesRegex(ValueError, 'Part numbers'):
            submit(*self.args, self.parts, self.hashes, snapshot=self.write)
        self.assertFalse(self.store.jobs())
        self.assertEqual(path.read_bytes(), b'original')

    def test_edition_and_deleted_job_history(self):
        ids = submit(*self.args, self.parts, self.hashes, snapshot=self.write)
        path = self.root / (self.parts[0].output + '.m4b')
        path.write_bytes(bytes(2048))
        self.store.complete_job(ids[0], path)
        self.store.remove_job(ids[0])
        def states(voice=None, mode='standard'):
            return coverage(self.store, self.book['id'], voice, mode, self.hashes, self.lookup)
        self.assertEqual(states(), {1:'Exported', 2:'Exported', 3:'Queued', 4:'Queued'})
        self.assertEqual(states('other.wav'), {})
        self.assertEqual(states(mode='expressive'), {})
        self.hashes[1] = 'changed'
        self.assertEqual(states()[1], 'Changed')
        path.unlink()
        self.assertEqual(states()[2], 'Missing file')

    def test_planner_dialog(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QWidget, QCheckBox, QMessageBox
        from PySide6.QtCore import Qt, QSettings
        from audiobookai_planner_ui import Planner
        from audiobook_gui_v2 import Studio
        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        parent.store = self.store
        parent.current_book_id = self.book['id']
        parent.sections = self.sections
        parent.converter = SimpleNamespace(book_folder=lambda *_: self.root)
        parent.selected_narrator = lambda: Path('voice.wav')
        parent.selected_indices = lambda: [1]
        parent.prefs = QSettings(str(self.root / 'demo.ini'), QSettings.IniFormat)
        parent.setup_table = Studio.setup_table
        parent.autorun = QCheckBox()
        ui = Planner(parent, None, 'standard', re.compile('Chapter'))
        ui.show()
        app.processEvents()
        self.assertEqual(ui.checked(0), [1, 2, 3, 4])
        ui.source.item(2, 4).setCheckState(Qt.Checked)
        ui.rebuild()
        self.assertEqual([p.indices for p in ui.parts], [(1, 2), (3, 4)])
        with patch.object(QMessageBox, 'information'):
            ui.save()
        ui.select({1}, set())
        ui.restore()
        self.assertEqual(ui.checked(4), [3])
        ui.search.setText('Chapter 1')
        self.assertTrue(ui.source.isRowHidden(1))
        self.assertEqual(len(ui.checked(0)), 4)
        with patch('audiobookai_planner_ui.submit', partial(submit, snapshot=self.write)):
            ui.commit()
        self.assertEqual(len(self.store.jobs()), 2)
        parent.close()

    def test_refresh_compares_by_position(self):
        from audiobookai_planner import revision
        new = [*self.sections[:2], SimpleNamespace(index=3, title='Changed', text='new')]
        self.assertEqual(revision(self.sections, new), ([], [3], [4]))
        self.assertEqual(revision(new, self.sections), ([4], [3], []))

    def test_pace_uses_only_same_text_and_playable_paths(self):
        from audiobookai_planner import measured_pace
        ids = submit(*self.args, self.parts, self.hashes, snapshot=self.write)
        wav = self.root / 'chapter.wav'
        wav.touch()
        rows = {str(i): dict(samples=s * 24000, sample_rate=24000, wav=str(wav),
                             pronunciation_snapshot=str(self.lookup(ids[(i-1)//2])))
                for i, s in enumerate([40, 60, 30, 40], 1)}
        rows['4']['wav'] = str(self.root / 'absent.wav')
        self.hashes[3] = 'changed'
        (self.root / 'manifest.json').write_text(json.dumps({'chapters': rows}))
        self.assertEqual(measured_pace(self.root, {i:100 for i in self.hashes}, self.hashes), (120, 2))

    def test_actual_epub_through_converter_and_ffmpeg(self):
        from ebooklib import epub
        from test_rebuild_export import FakeEngine
        import epub_to_audiobook_v7_studio as backend
        import subprocess
        import torch
        book = epub.EpubBook()
        book.set_identifier('studio-planner-test')
        book.set_title('Offline Demo')
        book.set_language('en')
        chapters = []
        for i in (1, 2):
            chapter = epub.EpubHtml(title=f'Chapter {i}', file_name=f'ch{i}.xhtml')
            chapter.content = f'<h1>Chapter {i}</h1><p>Once upon a time there was a library.</p>'
            book.add_item(chapter)
            chapters.append(chapter)
        book.toc = chapters
        book.spine = chapters
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        epub.write_epub(str(self.path), book)
        title, author, sections = backend.load_epub(self.path)
        self.assertEqual(len(sections), 2)
        hashes = {s.index:fingerprint(s) for s in sections}
        parts = reserve(*self.args, [[1, 2]])
        jid, = submit(*self.args, parts, hashes, snapshot=self.write)
        engine = FakeEngine(self.root / 'cache')
        engine.DEVICE = 'cpu'
        def synth(model, text, sr, metrics):
            metrics['source'] = 'fresh'
            return torch.sin(torch.arange(sr) * .05).reshape(1, -1) * .1
        engine.generate_cached = synth
        args = ['studio', 'convert', str(self.path), '--chapters', '1,2',
                '--pronunciation-file', str(self.lookup(jid)), '--output-name', parts[0].output]
        with patch.object(sys, 'argv', args), patch.object(backend, 'load_engine', return_value=engine), \
             patch.object(backend, 'load_chatterbox', return_value=SimpleNamespace(sr=24000)), \
             patch.object(backend, 'book_folder', return_value=self.root), patch('signal.signal'), \
             patch.object(backend, 'PRONUNCIATION_SNAPSHOT', None), patch.object(backend, 'ACTIVE_PRONUNCIATIONS', []):
            backend.main()
            output = self.root / (parts[0].output + '.m4b')
            data = subprocess.check_output(['ffprobe', '-v', 'error', '-show_chapters', '-of', 'json', str(output)])
            self.assertEqual([r['tags']['title'] for r in json.loads(data)['chapters']], [s.title for s in sections])
            original = output.read_bytes()
            sections[0].paragraphs.append('Revised chapter.')
            with patch.object(backend, 'load_epub', return_value=(title, author, sections)), \
                 patch.object(backend, 'load_engine') as load:
                with self.assertRaisesRegex(ValueError, 'EPUB changed'):
                    backend.main()
                load.assert_not_called()
            self.assertEqual(output.read_bytes(), original)
