"""End-to-end EPUB import and revision tests in an isolated Studio library."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ebooklib import epub

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import audiobook_gui_v2 as gui
import epub_to_audiobook_v7_studio as converter
from audiobookai_storage import Store


def serial(path, count, first='Original'):
    book = epub.EpubBook()
    book.set_identifier('serial')
    book.set_title('Serial')
    book.set_language('en')
    book.add_author('Author')
    chapters = []
    for i in range(1, count + 1):
        chapter = epub.EpubHtml(title=f'Chapter {i}', file_name=f'{i}.xhtml')
        chapter.content = f'<h1>Chapter {i}</h1><p>{first if i == 1 else i} a story.</p>'
        book.add_item(chapter)
        chapters.append(chapter)
    book.spine = chapters
    book.toc = chapters
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    epub.write_epub(str(path), book)
    return path.read_bytes()


class Imports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / 'books'
        self.folder.mkdir()
        self.dest = self.folder / 'story.epub'
        self.source = self.root / 'new.epub'
        self.store = Store(self.root / 'db')
        self.addCleanup(self.store.close)
        self.studio = SimpleNamespace(store=self.store, converter=converter, book_cache={},
            refresh_books=lambda **kw: None, refresh_jobs=lambda: None)
        for name, value in [('ROOT', self.root), ('headless_runner_active', lambda: False)]:
            p = patch.object(gui, name, value)
            p.start()
            self.addCleanup(p.stop)

    def call(self, action, **args):
        return gui.Studio.handle_mobile_request(self.studio, action, args)

    def accept(self, review):
        return self.call('accept_import', token=review['token'])

    def original(self):
        self.before = serial(self.dest, 2)
        return self.accept(self.call('review_file', name=self.dest.name))['book_id']

    def test_phone_upload_then_append_preserves_identity_and_queue(self):
        original = serial(self.source, 2)
        review = self.call('review_upload', filename=self.dest.name, content=original)
        self.assertFalse(self.dest.exists())
        book = self.accept(review)['book_id']
        old = self.store.add_job(book, 'Part 1', [1, 2], 'one')
        update = serial(self.source, 3)
        review = self.call('review_upload', filename='download.epub', content=update)
        self.assertEqual(review['old'], 2)
        self.assertEqual(self.dest.read_bytes(), original)
        result = self.accept(review)
        self.assertEqual((result['book_id'], result['first'], result['total']), (book, 3, 3))
        self.assertEqual(len(self.store.books()), 1)
        self.assertEqual(self.store.job(old)['status'], 'queued')
        self.assertEqual(self.dest.read_bytes(), update)
        self.assertEqual(next(self.folder.glob('*.bak')).read_bytes(), original)
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.accept(review)
        with patch.object(gui, 'snapshot_for_job') as snapshot:
            result = gui.Studio.mobile_add_jobs(self.studio, {
                'book_id':book, 'ranges':'3', 'batch_size':1, 'acting_mode':'standard'})
        self.assertEqual(list(snapshot.call_args.kwargs['section_hashes']), ['3'])
        self.assertEqual(json.loads(self.store.job(result['job_ids'][0])['indices']), [3])

    def test_material_files_overwrite_with_saved_baseline(self):
        book = self.original()
        self.studio.book_cache.clear()
        serial(self.dest, 3)
        result = self.accept(self.call('review_file', name=self.dest.name))
        self.assertEqual(result['book_id'], book)
        self.assertEqual(self.store.book(book)['sections'], 3)
        with self.assertRaisesRegex(ValueError, 'up to date'):
            self.call('review_file', name=self.dest.name)

    def test_changed_or_missing_chapters_rejected(self):
        self.original()
        for count, first in [(3, 'Revised'), (1, 'Original')]:
            with self.assertRaisesRegex(ValueError, 'Earlier sections'):
                self.call('review_upload', filename='new.epub',
                          content=serial(self.source, count, first))
        self.assertEqual(self.dest.read_bytes(), self.before)

    def test_no_link_or_path_traversal_or_invalid_epub(self):
        (self.folder / 'link.epub').symlink_to(self.source)
        serial(self.source, 2)
        self.assertFalse(self.call('files')['files'])
        for name in ['../new.epub','link.epub','.hidden.epub','book.txt']:
            with self.assertRaises(ValueError):
                self.call('review_file', name=name)
        with self.assertRaises(ValueError):
            self.call('review_upload', filename='a.epub', content=b'bad')

    def test_rejects_mutated_source_and_destination(self):
        self.original()
        other = self.folder / 'second.epub'
        serial(other, 3)
        review = self.call('review_file', name=other.name)
        serial(other, 4)
        with self.assertRaisesRegex(ValueError, 'Source changed'):
            self.accept(review)
        review = self.call('review_file', name=other.name)
        serial(self.dest, 5)
        with self.assertRaisesRegex(ValueError, 'Destination changed'):
            self.accept(review)

    def test_database_error_restores_previous_file(self):
        self.original()
        review = self.call('review_upload', filename='new.epub', content=serial(self.source, 3))
        with patch.object(self.store, 'import_book', side_effect=RuntimeError('busy')):
            with self.assertRaisesRegex(RuntimeError, 'busy'):
                self.accept(review)
        self.assertEqual(self.dest.read_bytes(), self.before)

    def test_active_job_blocks_replacement(self):
        book = self.original()
        job = self.store.add_job(book, 'Part 1', [1], 'one')
        self.store.update_job(job,'running')
        review = self.call('review_upload', filename='story.epub', content=serial(self.source,3))
        with self.assertRaisesRegex(ValueError, 'active part'):
            self.accept(review)
        self.assertEqual(self.dest.read_bytes(), self.before)
