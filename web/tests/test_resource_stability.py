import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZipFile

import isolated_web
from isolated_web import isolated_app
from routes import api_cover

REAL_CLEANUP = isolated_web.entry._cleanup_cover_cache


class ResourceStabilityTest(unittest.TestCase):
    def setUp(self):
        self.fixture = self.enterContext(isolated_app())

    def test_replacement_archive_with_same_timestamp_is_read_without_stale_handle(self):
        archive = Path(self.fixture.library.get_album('202')['zip_path'])
        path = '/api/local/zip-image?album_id=202&file=001_00001.png'
        self.assertEqual(self.fixture.client.get(path).data, self.fixture.image)
        stat = archive.stat()
        replacement = archive.with_suffix('.new')
        with ZipFile(replacement, 'w') as file:
            file.writestr('001_00001.png', b'replacement')
        os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        replacement.replace(archive)
        self.assertEqual(self.fixture.client.get(path).data, b'replacement')

    def test_expiry_checks_stale_files_in_active_cache_directories(self):
        root = self.fixture.root
        cover = root / 'cover_cache'
        online = cover / 'online'
        online.mkdir(parents=True)
        old = online / 'expired.png'
        old.write_bytes(b'old')
        fresh = online / 'fresh.png'
        fresh.write_bytes(b'new')
        yesterday = time.time() - 8 * 86400
        os.utime(old, (yesterday, yesterday))
        with patch.object(isolated_web.entry, '__file__', str(root / 'app.py')):
            REAL_CLEANUP()
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def test_request_and_tag_worker_close_their_database_handle(self):
        library = self.fixture.library
        self.fixture.client.get('/api/local/albums')
        self.assertIsNone(getattr(library._local, 'conn', None))
        from routes.api_local import _tag_sync_worker
        library._get_conn()
        _tag_sync_worker([], library)
        self.assertIsNone(getattr(library._local, 'conn', None))

    def test_session_eviction_closes_idle_sessions_without_closing_a_borrowed_one(self):
        from jmcomic import JmModuleConfig

        sessions = []
        def new_session(**kwargs):
            session = Mock()
            sessions.append(session)
            return SimpleNamespace(session=session)

        with patch.object(JmModuleConfig, 'new_postman', side_effect=new_session), \
             patch.object(api_cover, '_idle_img_postmen', []), patch.object(api_cover, '_MAX_IDLE_IMAGE_SESSIONS', 2):
            with api_cover._borrow_img_postman('http://one.invalid') as older:
                for name in ('two', 'three', 'four'):
                    with api_cover._borrow_img_postman(f'http://{name}.invalid'):
                        pass
                older.session.close.assert_not_called()
                self.assertEqual(len(api_cover._idle_img_postmen), 2)
                sessions[1].close.assert_called_once()
            self.assertEqual(len(api_cover._idle_img_postmen), 2)
            with api_cover._borrow_img_postman('http://one.invalid') as returned:
                self.assertIs(returned, older)

    def test_zip_eviction_never_closes_an_in_use_archive(self):
        import zip_cache
        paths = [self.fixture.root / f'book-{index}.zip' for index in range(3)]
        for path in paths:
            with ZipFile(path, 'w') as archive:
                archive.writestr('page.png', self.fixture.image)
        with patch.object(zip_cache, '_MAX_IDLE_ARCHIVES', 1):
            with zip_cache.borrow_archive(paths[0]) as borrowed:
                for path in paths[1:]:
                    with zip_cache.borrow_archive(path) as archive:
                        self.assertEqual(archive.read('page.png'), self.fixture.image)
                self.assertEqual(borrowed.read('page.png'), self.fixture.image)
            with zip_cache.borrow_archive(paths[2]) as latest:
                self.assertEqual(latest.read('page.png'), self.fixture.image)
