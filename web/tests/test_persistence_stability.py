from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, BrokenBarrierError
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from isolated_web import isolated_app
import option_builder


class PersistenceStabilityTest(TestCase):
    def setUp(self):
        self.fixture = self.enterContext(isolated_app())

    def test_concurrent_partial_updates_keep_both_changes(self):
        barrier = Barrier(2)
        load = option_builder.load_settings

        def simultaneous_load(path):
            value = load(path)
            try:
                barrier.wait(.25)
            except BrokenBarrierError:
                pass
            return value

        def update(document):
            with self.fixture.app.test_client() as client:
                return client.put('/api/settings', json=document).json['success']

        with patch.object(option_builder, 'load_settings', side_effect=simultaneous_load), \
             patch('services.jm_client_manager.invalidate'), ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(update, [{'thread_count_image': 9}, {'max_parallel_downloads': 2}])),
                             [True, True])
        settings = self.fixture.client.get('/api/settings').json['data']
        self.assertEqual((settings['thread_count_image'], settings['max_parallel_downloads']), (9, 2))

    def test_write_failure_keeps_previous_settings_file(self):
        path = self.fixture.root / 'settings.json'
        before = path.read_bytes()
        with patch('option_builder.json.dump', side_effect=OSError('fixture disk full')):
            result = self.fixture.client.put('/api/settings', json={'max_parallel_downloads': 2})
        self.assertFalse(result.json['success'])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.glob('.settings-*.tmp')), [])

    def test_failed_replacement_of_chapters_leaves_original_rows(self):
        library = self.fixture.library
        original = library.list_chapters('201')
        with self.assertRaises(Exception):
            library.add_chapters_batch('201', [
                {'photo_id': 'changed', 'sort': '009'}, {'photo_id': None, 'sort': '010'},
            ])
        self.assertEqual(library.list_chapters('201'), original)

    def test_missing_directory_keeps_metadata_and_reports_unavailable(self):
        library = self.fixture.library
        library.replace_manual_tags('201', ['Keep me'])
        library.mark_album_read('201', 25)
        old = Path(library.get_album('201')['album_dir'])
        old.rename(self.fixture.root / 'external-directory')
        cards = self.fixture.client.get('/api/local/albums?force=1').json['data']['albums']
        card = next(album for album in cards if album['album_id'] == '201')
        self.assertFalse(card['local_available'])
        self.assertEqual(card['image_count'], 0)
        self.assertEqual(card['last_read_at'], 25)
        self.assertEqual(library.get_album_tags('201', 'manual'), ['Keep me'])
        result = self.fixture.client.get('/api/local/album/201')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json['data']['total_local_images'], 0)

    def test_broken_archive_falls_back_to_online_preflight(self):
        path = Path(self.fixture.library.get_album('202')['zip_path'])
        path.write_bytes(b'broken archive')
        result = self.fixture.client.get('/api/local/check/202')
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.json['data']['has_local'])

    def test_rescan_tracks_renamed_zip_without_losing_real_chapter_ids(self):
        library = self.fixture.library
        library.add_chapters_batch('202', [{'photo_id': '90201', 'sort': '001', 'local_image_count': 1}])
        library.replace_manual_tags('202', ['Keep me'])
        original = Path(library.get_album('202')['zip_path'])
        renamed = original.with_name('[JM202] Renamed archive.zip')
        original.rename(renamed)
        self.assertTrue(self.fixture.client.get('/api/local/albums?force=1').json['success'])
        self.assertEqual(library.get_album('202')['zip_path'], str(renamed))
        self.assertEqual(library.get_album('202')['title'], 'ZIP Fixture')
        self.assertEqual(library.list_chapters('202')[0]['photo_id'], '90201')
        self.assertEqual(library.get_album_tags('202', 'manual'), ['Keep me'])

    def test_rescan_refreshes_untagged_title_directory_with_existing_metadata(self):
        library = self.fixture.library
        library.add_chapters_batch('201', [{'photo_id': '90101', 'sort': '001', 'local_image_count': 1}])
        folder = Path(library.get_album('201')['album_dir'])
        (folder / '001_00002.png').write_bytes(self.fixture.image)
        self.assertTrue(self.fixture.client.get('/api/local/albums?force=1').json['success'])
        self.assertEqual(library.get_album('201')['image_count'], 2)
        self.assertEqual(library.list_chapters('201')[0]['photo_id'], '90101')

    def test_delete_zip_by_id_keeps_other_books_and_download_root(self):
        library = self.fixture.library
        unrelated = Path(library.get_album('201')['album_dir']) / '001_00001.png'
        result = self.fixture.client.post('/api/local/delete', json={'albums': [{'album_id': '202'}]})
        self.assertEqual(result.json['data']['deleted_count'], 1)
        self.assertTrue(unrelated.is_file())
        self.assertTrue(self.fixture.downloads.is_dir())
        self.assertIsNone(library.get_album('202'))

    def test_targetless_deletion_is_rejected(self):
        library = self.fixture.library
        unrelated = Path(library.get_album('201')['album_dir']) / '001_00001.png'
        result = self.fixture.client.post('/api/local/delete', json={'albums': [{}]})
        self.assertEqual(result.json['data']['deleted_count'], 0)
        self.assertTrue(unrelated.is_file())

    def test_unreadable_database_preserves_file_and_serves_offline_reader(self):
        from isolated_web import entry

        original = self.fixture.root / 'corrupt.db'
        original.write_bytes(b'invalid sqlite data fixture')
        before = original.read_bytes()

        def open_corrupt():
            from db import LibraryDB
            return LibraryDB(str(original))

        connections = []
        connect = sqlite3.connect
        def track_connection(path, **options):
            connection = connect(path, **options)
            connections.append(connection)
            return connection

        with (patch.object(entry, 'get_db', side_effect=open_corrupt),
              patch('db.sqlite3.connect', side_effect=track_connection),
              self.assertLogs('web', 'ERROR')):
            app = entry.create_app()
        self.assertEqual(len(connections), 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            connections[0].execute('SELECT 1')
        app.testing = True
        with app.test_client() as client:
            with client.get('/') as page:
                self.assertEqual(page.status_code, 200)
            self.assertEqual(client.get('/api/album/123').status_code, 200)
            self.assertEqual(client.get('/api/local/dir-images?name=Directory%20Fixture&chapter=001').status_code, 200)
            self.assertEqual(client.get('/api/local/albums').status_code, 503)
            self.assertEqual(client.post('/api/download/album/123', json={}).status_code, 503)
        self.assertEqual(original.read_bytes(), before)
