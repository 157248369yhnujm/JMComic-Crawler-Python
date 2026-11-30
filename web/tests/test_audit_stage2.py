"""Local storage, task recovery, and reader regressions with synthetic fixtures."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import sqlite3
from threading import Event, Thread
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile
from zlib import error as ZlibError

from PIL import Image

from isolated_web import isolated_app
from download_manager import DownloadManager
from download_storage import prepare_download, staging_path
from routes import api_local


class AuditStage2Tests(unittest.TestCase):
    def setUp(self):
        self.fixture = self.enterContext(isolated_app())
        self.db = self.fixture.library
        self.client = self.fixture.client
        self.manager = self.fixture.app.config['download_manager']

    def test_tag_projection_and_batch_rollback_preserve_manual_sources(self):
        self.db.replace_manual_tags('201', ['demo', '作者：Alice', '類型：单行本'])
        self.db.update_tag_rule({'action': 'rename', 'name': 'demo', 'target': 'DEMO'})
        self.assertIn('DEMO', self.db.album_tag_info('201')['manual_tags_canonical'])
        self.db.update_tag_rule({'action': 'rename', 'name': 'DEMO', 'target': 'demo'})
        self.db.update_tag_rule({'action': 'merge', 'name': 'demo', 'target': '作者：Alice'})
        self.db.remove_tag_batch(['201'], ['作品类型：单行本'])
        self.db.add_tag_batch(['201'], ['other'])
        self.assertNotIn('作品类型：单行本', self.db.get_album_tags('201'))
        self.db.add_tag_batch(['201'], ['类型：单行本'])
        self.assertIn('類型：单行本', self.db.get_album_tags('201', 'manual'))
        conn = self.db._get_conn()
        conn.executescript("""
            CREATE TRIGGER test_batch_fail BEFORE INSERT ON album_tags
            WHEN new.album_id = '202' BEGIN SELECT RAISE(ABORT, 'fixture failure'); END;
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.add_tag_batch(['201', '202'], ['atomic'])
        self.assertNotIn('atomic', self.db.get_album_tags('201', 'manual'))

    def test_parallel_manual_additions_do_not_lose_updates(self):
        def add(index):
            try:
                self.db.add_tag_batch(['201'], [f'fixture {index}'])
            finally:
                self.db.close()
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(add, range(24)))
        self.assertEqual(len(self.db.get_album_tags('201', 'manual')), 24)

    def test_rescan_keeps_archive_coverage_chapter_ids_and_read_history(self):
        folder = Path(self.db.get_album('201')['album_dir'])
        zip_path = self.fixture.downloads / 'zip' / '[JM201] Mixed.zip'
        with ZipFile(zip_path, 'w') as archive:
            archive.writestr('001_00001.png', self.fixture.image)
            archive.writestr('1000_00001.PNG', self.fixture.image)
            archive.writestr('1000_notes.txt', 'fixture')
            archive.writestr('loose.png', self.fixture.image)
        self.db.add_chapter('201', '2011', '001', 1)
        self.db.set_download_coverage('201', True, prefers_archive=True)
        self.db.mark_album_read('201', 123)
        self.assertTrue(self.db.resync_album('201', str(self.fixture.downloads)))
        self.assertEqual(self.db.get_album('201')['image_count'], 3)
        self.assertEqual(self.db.get_album('201')['album_dir'], str(folder))
        (folder / '001_00001.png').unlink()
        folder.rmdir()
        self.db.resync_from_filesystem(str(self.fixture.downloads))
        self.assertEqual(self.db.get_album('201')['album_dir'], '')
        self.assertEqual(self.db.get_album('201')['last_read_at'], 123)
        self.assertEqual({c['photo_id'] for c in self.db.list_chapters('201')}, {'2011', '1000'})
        other = self.fixture.downloads / '[JM56789] Unrelated'
        other.mkdir()
        (other / '001_00000.png').write_bytes(self.fixture.image)
        self.assertFalse(self.db.resync_album('567', str(self.fixture.downloads)))

    def test_cache_expiry_and_explicit_album_refresh(self):
        self.db.set_album_cache('123', {'name': 'Cached'})
        self.db.set_photo_cache('1231', '123', 17)
        self.assertEqual(self.client.get('/api/album/123').json['data']['name'], 'Cached')
        self.assertEqual(self.client.get('/api/album/123?refresh=1').json['data']['name'], 'Online Fixture')
        with patch.object(self.db, '_now', return_value=self.db._now() + 86401):
            self.assertIsNone(self.db.get_album_cache('123'))
            self.assertIsNone(self.db.get_photo_cache('1231'))

    def test_local_reading_with_numbering_gaps_mixed_suffixes_and_hybrid_storage(self):
        folder = Path(self.db.get_album('201')['album_dir'])
        (folder / '001_00001.png').rename(folder / '001_0.png')
        with Image.new('RGB', (12, 16), 'blue') as image, BytesIO() as buf:
            image.save(buf, 'JPEG')
            jpg = buf.getvalue()
        (folder / '001_10.JPG').write_bytes(jpg)
        self.db.add_chapter('201', '2011', '001', 2)
        self.db.add_chapter('201', '2012', '002', 0)
        check = self.client.get('/api/local/check/JM201').json['data']
        self.assertEqual((check['mode'], check['chapters']), ('dir', ['001']))
        response = self.client.get('/api/local/image/201/2011/1')
        self.addCleanup(response.close)
        self.assertEqual(response.data, jpg)
        zip_path = self.fixture.downloads / 'zip' / '[JM201] Mixed.zip'
        with ZipFile(zip_path, 'w') as archive:
            archive.writestr('002_0.png', self.fixture.image)
            archive.writestr('002_4.JPEG', jpg)
            archive.writestr('002_notes.txt', 'fixture')
        self.assertEqual(self.client.get('/api/local/album/201').json['data']['total_local_images'], 4)
        self.assertEqual(self.client.get('/api/local/photo/201/2012').json['data']['local_image_count'], 2)
        self.assertEqual(self.client.get('/api/local/zip-images?album_id=JM201').json['data']['total_images'], 2)
        response = self.client.get('/api/local/image/201/2012/1')
        self.addCleanup(response.close)
        self.assertEqual(response.data, jpg)
        self.assertEqual(self.client.get('/api/local/zip-image?album_id=201&file=002_notes.txt').status_code, 400)

    def test_local_cover_cold_start_and_conditional_requests(self):
        path = self.fixture.root / 'cache/local/201.png'
        path.unlink()
        response = self.client.get('/api/local/cover/JM201')
        self.addCleanup(response.close)
        self.assertEqual(response.data, self.fixture.image)
        etag, mtime = response.headers['ETag'], path.stat().st_mtime_ns
        repeat = self.client.get('/api/local/cover/201', headers={'If-None-Match': etag})
        self.addCleanup(repeat.close)
        self.assertEqual(repeat.status_code, 304)
        self.assertEqual(path.stat().st_mtime_ns, mtime)

    def test_tag_sync_missing_album_and_start_failure_remain_retryable(self):
        self.db.set_album_tags('201', ['Retain'], 'site')
        response = self.client.post('/api/local/tags/sync', json={'album_ids': '201'})
        self.assertEqual(response.status_code, 400)
        with patch.object(Thread, 'start', side_effect=RuntimeError):
            response = self.client.post('/api/local/tags/sync', json={'album_ids': ['201']})
            self.assertEqual(response.status_code, 503)
        self.assertFalse(self.client.get('/api/local/tags/sync/status').json['data']['running'])
        with patch.object(self.fixture.upstream, 'get_album_detail', return_value=None):
            api_local._tag_sync_worker(['201'], self.db)
        state = self.client.get('/api/local/tags/sync/status').json['data']
        self.assertEqual((state['done'], state['failed'], state['running']), (1, 1, False))
        self.assertEqual(self.db.get_album_tags('201', 'site'), ['Retain'])

    def test_delete_count_and_publication_guard(self):
        payload = {'albums': [{'album_id': '202'}, {'album_id': '999'}]}
        self.assertEqual(self.client.post('/api/local/delete', json=[1]).status_code, 400)
        with patch.dict(self.fixture.app.config, library_unavailable=True):
            self.assertEqual(self.client.post('/api/local/delete', json=payload).status_code, 503)

        entered, finished = Event(), Event()
        results = []
        def delete():
            with self.fixture.app.test_client() as client:
                entered.set()
                results.append(client.post('/api/local/delete', json=payload))
                finished.set()

        worker = Thread(target=delete)
        with self.manager.publication_guard():
            worker.start()
            self.assertTrue(entered.wait(2))
            self.assertFalse(finished.wait(.05))
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results[0].json['data']['deleted_count'], 1)
        self.assertEqual(self.client.post('/api/local/delete', json=payload).json['data']['deleted_count'], 0)

    def test_archive_rebuild_keeps_healthy_members_without_empty_corrupt_entries(self):
        root = self.fixture.downloads
        stage = staging_path(root, 'abcde010')
        pages = stage / 'images'
        pages.mkdir(parents=True)
        (pages / '002_00001.png').write_bytes(self.fixture.image)
        previous = root / 'zip' / '[JM123] Online Fixture.zip'
        with ZipFile(previous, 'w', ZIP_DEFLATED) as archive:
            archive.writestr('001_00001.png', self.fixture.image)
            archive.writestr('001_00002.png', self.fixture.image)
        original_open = ZipFile.open

        def open_entry(archive, member, mode='r', *args, **kwargs):
            if mode == 'r' and getattr(member, 'filename', None) == '001_00002.png':
                raise ZlibError('fixture decode error')
            return original_open(archive, member, mode, *args, **kwargs)

        with patch.object(ZipFile, 'open', open_entry):
            prepare_download(stage, root, self.fixture.upstream.get_album_detail('123'),
                             {'zip_delete_after': True}, self.db, 'photo')
        with ZipFile(stage / 'archive.zip') as rebuilt:
            self.assertEqual(set(rebuilt.namelist()), {'001_00001.png', '002_00001.png'})
            self.assertIsNone(rebuilt.testzip())

    def test_exports_and_stale_publication_are_handled_by_real_worker(self):
        self.client.put('/api/settings', json={'zip_enabled': False})
        response = self.client.post('/api/download/album/123', json={
            'export_zip': True, 'export_pdf': True, 'export_long_img': True,
        })
        task = self.manager.get_task(response.json['data']['task_id'])
        task._thread.join(5)
        self.assertEqual(task.status, 'completed', task.to_dict())
        self.assertGreater(task._total_bytes, 0)
        root = self.fixture.downloads
        name = '[JM123] Online Fixture'
        self.assertTrue((root / 'zip' / f'{name}.zip').exists())
        self.assertTrue((root / f'{name}.pdf').read_bytes().startswith(b'%PDF'))
        with Image.open(root / f'{name}.png') as image:
            self.assertEqual(image.size, (48, 256))

        previous = staging_path(root, 'abcde011')
        previous.mkdir()
        self.db.save_download_task('abcde011', {
            'type': 'album', 'jm_id': '123', 'status': 'publishing',
            'root': str(root), 'manifest': task._manifest,
        })
        retry = self.manager.get_task(self.manager.start_album_download('123', force=True))
        retry._thread.join(5)
        self.assertEqual(retry.status, 'completed', retry.to_dict())
        self.assertFalse(previous.exists())
        self.assertNotIn('abcde011', dict(self.db.load_download_tasks()))

    def test_corrupt_journal_and_queue_snapshot(self):
        conn = self.db._get_conn()
        conn.execute("INSERT INTO web_download_tasks VALUES ('abcde020', '{')")
        self.db.save_download_task('abcde021', [])
        self.db.save_download_task('abcde022', {'status': 'publishing'})
        recovered = DownloadManager(self.manager._settings)
        recovered.set_db(self.db)
        recovered.restore_tasks()
        self.assertEqual(list(self.db.load_download_tasks()), [])

        from routes.api_stream import _generate_events
        stream = _generate_events(lambda: [task.to_dict() for task in self.manager.list_tasks()])
        self.addCleanup(stream.close)
        self.assertIn('"tasks": []', next(stream))
        with patch.object(self.manager, '_try_start_next'):
            first, second = [self.manager.start_album_download(aid) for aid in ('123', '124')]
        self.assertIn(first, next(stream))
        self.assertIn(second, next(stream))
        result = self.client.get('/api/download/list').json['data']['tasks']
        self.assertEqual([task['task_id'] for task in result], [second, first])
        for task in self.manager.list_tasks():
            task.status = 'failed'
        self.assertEqual(self.manager.clear_history(), 2)
        self.assertIn('"tasks": []', next(stream))
        self.assertEqual(self.client.post('/api/download/batch', json={'ids': '123'}).status_code, 400)
        self.assertEqual(self.client.get('/api/download/status/missing').status_code, 404)
