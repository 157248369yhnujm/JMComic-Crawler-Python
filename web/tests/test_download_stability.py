import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event, current_thread, main_thread
from unittest.mock import patch
from zipfile import ZipFile

from isolated_web import isolated_app


class DownloadStabilityTest(unittest.TestCase):
    def setUp(self):
        self.fixture = self.enterContext(isolated_app())
        self.manager = self.fixture.app.config['download_manager']

    def finish(self, task_id):
        task = self.manager.get_task(task_id)
        limit = time.monotonic() + 5
        while task.status in {'pending', 'queued', 'running'} and time.monotonic() < limit:
            time.sleep(.01)
        if task._thread:
            task._thread.join(5)
        self.assertIn(task.status, {'completed', 'failed', 'cancelled'}, task.to_dict())
        return task

    def test_cross_publisher_dedup_through_batch_endpoint(self):
        raw = '山间图书馆借住一晚的旅行者 第３话'
        translation = '山间图书馆住一晚的旅行者 第3話 [中国翻译]'
        meta = [{'id': '123', 'name': raw}, {'id': '124', 'name': translation}]
        with patch.object(self.manager, '_try_start_next'):
            result = self.fixture.client.post('/api/download/batch', json={
                'ids': ['123', '124'], 'meta': meta, 'dedup': True,
            }).json['data']
        self.assertEqual(result['count'], 1)
        self.assertEqual(result['skipped_similar'][0]['album_id'], '123')
        self.assertIn('JM124', result['skipped_similar'][0]['reason'])
        self.assertEqual(self.manager.get_task(result['task_ids'][0]).jm_id, '124')

    def test_local_edition_requires_available_full_book_and_matching_creator(self):
        local = self.fixture.downloads / 'Directory Fixture'
        title = '山间图书馆借住一晚的旅行者'
        self.fixture.library.upsert_album('201', title, str(local), image_count=1)
        self.fixture.library.set_album_metadata('201', {'authors': ['Fixture']})
        meta = [{'id': '124', 'name': '山间图书馆住一晚的旅行者', 'author': 'Fixture'}]
        def submit(enabled=True):
            with patch.object(self.manager, '_try_start_next'):
                return self.fixture.client.post('/api/download/batch', json={
                    'ids': ['124'], 'meta': meta, 'dedup': enabled,
                }).json['data']
        result = submit()
        self.assertEqual(result['count'], 0)
        self.assertIn('JM201', result['skipped_similar'][0]['reason'])
        self.assertEqual(submit(False)['count'], 1)
        meta[0]['author'] = 'Another Artist'
        self.assertEqual(submit()['skipped_similar'], [])
        meta[0]['author'] = 'Fixture'
        meta[0]['tags'] = ['中文']
        self.assertEqual(submit()['skipped_similar'], [])
        self.fixture.library.set_album_tags('201', ['中文'], 'site')
        self.assertEqual(submit()['skipped_similar_count'], 1)
        self.fixture.library.set_download_coverage('201', False)
        self.assertEqual(submit()['skipped_similar'], [])
        self.fixture.library.set_download_coverage('201', True)
        local.rename(self.fixture.downloads / 'moved')
        self.assertEqual(submit()['skipped_similar'], [])

    def test_concurrent_duplicate_submissions_reuse_one_task(self):
        def enqueue(_):
            try:
                return self.manager.start_album_download('123')
            finally:
                self.fixture.library.close()

        with patch.object(self.manager, '_try_start_next'), ThreadPoolExecutor(8) as pool:
            records = list(pool.map(enqueue, range(16)))
        self.assertEqual(len(set(records)), 1)
        self.assertEqual(len(self.manager.list_tasks()), 1)

    def test_cancelled_chapter_keeps_existing_directory_and_queue_moves(self):
        original_dir = self.fixture.downloads / 'Online Fixture'
        original_dir.mkdir()
        original_file = original_dir / '001_00001.png'
        original_file.write_bytes(b'original')
        entered_second = Event()
        continue_second = Event()
        original_download = self.fixture.upstream.download_by_image_detail

        def block_second(image, path, **kwargs):
            if image.from_photo.photo_id == '1232' and image.filename_without_suffix == '00002':
                entered_second.set()
                if not continue_second.wait(5):
                    raise TimeoutError('test did not release image')
            original_download(image, path, **kwargs)

        with patch.object(self.fixture.upstream, 'download_by_image_detail', side_effect=block_second):
            task_id = self.manager.start_photo_download('1232')
            try:
                self.assertTrue(entered_second.wait(5))
                self.assertTrue(self.manager.cancel_task(task_id))
            finally:
                continue_second.set()
            self.assertEqual(self.finish(task_id).status, 'cancelled')
        self.assertEqual(original_file.read_bytes(), b'original')
        self.assertEqual(list(original_dir.iterdir()), [original_file])
        self.assertEqual(self.finish(self.manager.start_album_download('124')).status, 'completed')

    def test_exhausted_image_failure_does_not_publish_or_mark_completed(self):
        original_download = self.fixture.upstream.download_by_image_detail

        def fail_second(image, path, **kwargs):
            if image.filename_without_suffix == '00002':
                raise TimeoutError('fixture CDN timeout')
            original_download(image, path, **kwargs)

        with patch.object(self.fixture.upstream, 'download_by_image_detail', side_effect=fail_second):
            task = self.finish(self.manager.start_album_download('123'))
        self.assertEqual(task.status, 'failed', task.to_dict())
        self.assertLess(task.progress.percentage, 100)
        self.assertIsNone(self.fixture.library.get_album('123'))
        self.assertFalse((self.fixture.downloads / 'Online Fixture').exists())
        self.assertEqual(self.finish(self.manager.start_album_download('123')).status, 'completed')

    def test_single_chapter_merges_with_an_existing_zip_only_book(self):
        response = self.fixture.client.put('/api/settings', json={'zip_delete_after': True})
        self.assertTrue(response.json['success'])
        first = self.finish(self.manager.start_photo_download('1231'))
        self.assertEqual(first.status, 'completed', first.to_dict())
        second = self.finish(self.manager.start_photo_download('1232'))
        self.assertEqual(second.status, 'completed', second.to_dict())
        self.assertFalse((self.fixture.downloads / 'Online Fixture').exists())
        with ZipFile(self.fixture.downloads / 'zip' / '[JM123] Online Fixture.zip') as archive:
            self.assertEqual(sorted(archive.namelist()), [
                '001_00001.png', '001_00002.png', '002_00001.png', '002_00002.png',
            ])

    def test_title_length_and_special_characters_are_scoped_to_filename(self):
        title = '标题' * 120 + '/\\:*?"<>|'
        with patch.dict(self.fixture.upstream.names, {'123': title}):
            task = self.finish(self.manager.start_album_download('123'))
        self.assertEqual(task.status, 'completed', task.to_dict())
        album = self.fixture.library.get_album('123')
        self.assertEqual(album['title'], title)
        self.assertTrue(album['album_dir'].startswith(str(self.fixture.downloads) + '/'))
        for value in ('album_dir', 'zip_path'):
            basename = album[value].rsplit('/', 1)[1]
            self.assertLessEqual(len(basename.encode()), 255)
            self.assertTrue(set(basename).isdisjoint('/\\:*?"<>|'))

    @unittest.skipUnless(__import__('sys').platform == 'linux', 'process interruption fixture uses fork')
    def test_process_interruption_requeues_with_original_id_and_resumes_publication(self):
        import multiprocessing
        import os
        from download_manager import DownloadManager

        for aid, phase in [('123', 'running'), ('124', 'publishing')]:
            with self.subTest(phase=phase):
                self.fixture.library.close()

                def crash():
                    from download_manager import publish_download
                    original_image = self.fixture.upstream.download_by_image_detail

                    def interrupt_download(image, path, **kwargs):
                        original_image(image, path, **kwargs)
                        os._exit(71)

                    def interrupt_publish(*args):
                        publish_download(*args)
                        os._exit(71)

                    child = DownloadManager(self.manager._settings)
                    child.set_db(self.fixture.library)
                    with patch.object(self.fixture.upstream, 'download_by_image_detail',
                                      side_effect=interrupt_download if phase == 'running' else original_image), \
                         patch('download_manager.publish_download',
                               side_effect=interrupt_publish if phase == 'publishing' else publish_download):
                        child.start_album_download(aid)
                        Event().wait(5)

                process = multiprocessing.get_context('fork').Process(target=crash)
                process.start()
                process.join(8)
                if process.is_alive():
                    process.kill()
                    process.join(3)
                self.assertEqual(process.exitcode, 71)
                active = [(task_id, r) for task_id, r in self.fixture.library.load_download_tasks()
                          if r['status'] == phase]
                self.assertEqual(len(active), 1)
                task_id = active[0][0]
                self.assertIsNone(self.fixture.library.get_album(aid))
                recovered = DownloadManager(self.manager._settings)
                recovered.set_db(self.fixture.library)
                self.manager = recovered
                with patch.object(self.fixture.upstream, 'download_by_image_detail',
                                  wraps=self.fixture.upstream.download_by_image_detail) as download:
                    recovered.restore_tasks()
                    self.assertEqual(self.finish(task_id).status, 'completed')
                    self.assertEqual(download.call_count, 4 if phase == 'running' else 0)
                self.assertEqual(self.fixture.library.get_album(aid)['image_count'], 4)

    def test_second_interruption_is_terminal_and_keeps_unknown_files(self):
        from download_manager import DownloadManager
        root = self.fixture.downloads
        unknown = root / 'unmanaged partial'
        unknown.mkdir()
        self.fixture.library.save_download_task('0123abcd', {
            'type': 'album', 'jm_id': '123', 'extras': {}, 'status': 'running',
            'root': str(root), 'attempts': 2, 'format_options': {}, 'manifest': None,
            'cancel_requested': False,
        })
        recovered = DownloadManager(self.manager._settings)
        recovered.set_db(self.fixture.library)
        recovered.restore_tasks()
        self.assertEqual(recovered.get_task('0123abcd').status, 'failed')
        self.assertTrue(unknown.exists())

    def test_archive_with_new_chapters_is_preferred_without_deleting_existing_pages(self):
        first = self.finish(self.manager.start_photo_download('1231'))
        self.assertEqual(first.status, 'completed')
        folder = self.fixture.downloads / 'Online Fixture'
        prior_bytes = (folder / '001_00001.png').read_bytes()
        self.assertTrue(self.fixture.client.put('/api/settings', json={'zip_delete_after': True}).json['success'])
        self.assertEqual(self.finish(self.manager.start_photo_download('1232')).status, 'completed')
        cards = self.fixture.client.get('/api/local/albums').json['data']['albums']
        album = next(card for card in cards if card['album_id'] == '123')
        self.assertTrue(album['prefer_zip'])
        self.assertFalse(album['zip_only'])
        self.assertEqual((folder / '001_00001.png').read_bytes(), prior_bytes)
        self.assertFalse((folder / '002_00001.png').exists())

    def test_concurrent_downloads_obey_the_configured_queue_limit(self):
        self.assertTrue(self.fixture.client.put('/api/settings', json={'max_parallel_downloads': 2}).json['success'])
        release, two_started = Event(), Event()
        original_download = self.fixture.upstream.download_by_image_detail

        def wait_for_release(image, path, **kwargs):
            if image.from_photo.photo_id in {'1231', '1241'}:
                if self.manager._active_count == 2:
                    two_started.set()
                if not release.wait(5):
                    raise TimeoutError('test did not release workers')
            original_download(image, path, **kwargs)

        worker_connections = set()
        get_connection = self.fixture.library._get_conn
        def track_worker_connection():
            connection = get_connection()
            if current_thread() is not main_thread():
                worker_connections.add(connection)
            return connection

        with (patch.object(self.fixture.upstream, 'download_by_image_detail', side_effect=wait_for_release),
              patch.object(self.fixture.library, '_get_conn', side_effect=track_worker_connection)):
            try:
                records = [self.manager.start_album_download(aid) for aid in ('123', '124', '125')]
                self.assertTrue(two_started.wait(5))
                self.assertEqual([self.manager.get_task(task_id).status for task_id in records],
                                 ['running', 'running', 'queued'])
            finally:
                release.set()
            for task_id in records:
                self.assertEqual(self.finish(task_id).status, 'completed')

        self.assertTrue(worker_connections)
        for connection in worker_connections:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute('SELECT 1')
