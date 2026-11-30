"""Regressions for cross-stage findings from the independent audit review."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from PIL import Image
from PIL.PdfParser import PdfParser
from jmcomic import JmDownloader
from jmcomic.jm_exception import ResponseUnexpectedException

from isolated_web import isolated_app
from download_manager import DownloadTask, _make_progress_downloader
from download_storage import _write_pdf, prepare_download, publish_download, staging_path
from routes import api_local


def solid_png(color, size=(48, 64)):
    with Image.new('RGB', size, color) as image, BytesIO() as buffer:
        image.save(buffer, 'PNG')
        return buffer.getvalue()


class ReviewRegressions(unittest.TestCase):
    def setUp(self):
        self.fixture = self.enterContext(isolated_app())
        self.library = self.fixture.library
        self.client = self.fixture.client
        self.root = self.fixture.downloads

    def test_root_change_reenables_download_without_damaging_the_old_directory(self):
        manager = self.fixture.app.config['download_manager']
        old = self.root / 'Directory Fixture' / '001_00001.png'
        self.assertTrue(manager._album_local_exists('201'))
        new = self.fixture.root / 'new-downloads'
        self.client.put('/api/settings', json={'download_dir': str(new)})
        self.assertFalse(manager._album_local_exists('201'))
        albums = self.client.get('/api/local/albums?force=1').json['data']['albums']
        self.assertFalse(next(album for album in albums if album['album_id'] == '201')['local_available'])
        self.assertEqual(old.read_bytes(), self.fixture.image)

    def test_hybrid_preference_archive_identity_and_rescans_agree(self):
        directory = self.root / 'Directory Fixture'
        fresh = solid_png('blue')
        primary = self.root / 'zip' / '[JM201] Preferred archive.zip'
        alternate = self.root / 'zip' / '[JM201] Earlier name.zip'
        for path, payload in [(primary, fresh), (alternate, self.fixture.image)]:
            with ZipFile(path, 'w') as archive:
                archive.writestr('001_00001.png', payload)
                archive.writestr('002_00001.png', payload)
        self.library.upsert_album('201', 'Directory Fixture', str(directory), zip_path=str(primary), image_count=2)
        self.library.add_chapters_batch('201', [
            {'photo_id': '2011', 'sort': '001'}, {'photo_id': '2012', 'sort': '002'},
        ])
        for archive_first, expected in [(False, self.fixture.image), (True, fresh)]:
            self.library.set_download_coverage('201', True, prefers_archive=archive_first)
            self.library.resync_from_filesystem(str(self.root))
            self.assertEqual(self.library.get_album('201')['zip_path'], str(primary))
            self.assertEqual(self.library.get_album('201')['image_count'], 2)
            local = self.client.get('/api/local/check/201').json['data']
            self.assertEqual(local['directory_chapters'], ['001'])
            self.assertEqual(local['chapters'], ['001', '002'])
            self.assertEqual(local['prefer_zip'], archive_first)
            with self.client.get('/api/local/image/201/2011/0') as response:
                self.assertEqual(response.data, expected)
            with self.client.get('/api/local/image/201/2012/0') as response:
                self.assertEqual(response.data, fresh)

    def test_incremental_archive_preserves_newer_pages_for_an_unmodified_chapter(self):
        directory = self.root / 'Directory Fixture'
        newer = solid_png('blue')
        archive = self.root / 'zip' / '[JM201] Preferred.zip'
        with ZipFile(archive, 'w') as old:
            old.writestr('001_00001.png', newer)
        self.library.upsert_album('201', 'Directory Fixture', str(directory), zip_path=str(archive))
        self.library.set_download_coverage('201', True, prefers_archive=True)
        self.fixture.upstream.names['201'] = 'Directory Fixture'
        album = self.fixture.upstream.get_album_detail('201')
        stage = staging_path(self.root, 'abcd0021')
        (stage / 'images').mkdir(parents=True)
        (stage / 'images/002_00001.png').write_bytes(self.fixture.image)
        manifest = prepare_download(stage, self.root, album, {'zip_enabled': True}, self.library, 'photo')
        self.assertTrue(manifest['prefer_archive'])
        publish_download(stage, self.root, manifest)
        with ZipFile(archive) as result:
            self.assertEqual(result.read('001_00001.png'), newer)
            self.assertEqual(result.read('002_00001.png'), self.fixture.image)

    def test_directory_chapter_refresh_keeps_other_archive_chapters_and_replaces_old_suffix(self):
        directory = self.root / 'Directory Fixture'
        (directory / '002_00001.png').write_bytes(self.fixture.image)
        newer = solid_png('blue')
        archive = self.root / 'zip' / '[JM201] Preferred.zip'
        with ZipFile(archive, 'w') as old:
            for chapter in ('001', '002'):
                old.writestr(f'{chapter}_00001.png', newer)
        self.library.upsert_album('201', 'Directory Fixture', str(directory), zip_path=str(archive))
        self.library.set_download_coverage('201', True, prefers_archive=True)
        self.fixture.upstream.names['201'] = 'Directory Fixture'
        album = self.fixture.upstream.get_album_detail('201')
        task = DownloadTask('abcd0025', 'photo', '2012')
        task._root = str(self.root)
        stage = staging_path(self.root, task.task_id)
        (stage / 'images').mkdir(parents=True)
        with Image.new('RGB', (48, 64), 'green') as image, BytesIO() as buffer:
            image.save(buffer, 'JPEG')
            replacement = buffer.getvalue()
        (stage / 'images/002_00001.jpg').write_bytes(replacement)
        task._manifest = prepare_download(stage, self.root, album, {'zip_enabled': False},
                                         self.library, 'photo', photo_id='2012')
        manager = self.fixture.app.config['download_manager']
        with manager.publication_guard():
            manager._publish(task, stage, self.root)
        self.assertFalse((directory / '002_00001.png').exists())
        self.assertEqual((directory / '002_00001.jpg').read_bytes(), replacement)

        self.library.resync_from_filesystem(str(self.root))
        self.assertEqual(self.library.get_album('201')['image_count'], 2)
        result = self.client.get('/api/local/check/201').json['data']
        self.assertEqual(result['zip_preferred_chapters'], ['001'])
        with self.client.get('/api/local/image/201/2011/0') as response:
            self.assertEqual(response.data, newer)
        with self.client.get('/api/local/image/201/2012/0') as response:
            self.assertEqual(response.data, replacement)
        with ZipFile(archive) as preserved:
            self.assertEqual(preserved.read('002_00001.png'), newer)

    def test_long_export_cleanup_preserves_a_user_replaced_part(self):
        settings = {'zip_enabled': False, 'export_long_img': True}
        album = self.fixture.upstream.get_album_detail('123')
        long_page = solid_png('orange', (1, 40000))
        path = self.root / '[JM123] Online Fixture.part-000002.png'
        for task_id, count in [('abcd0026', 2), ('abcd0027', 1)]:
            stage = staging_path(self.root, task_id)
            (stage / 'images').mkdir(parents=True)
            for index in range(count):
                (stage / f'images/001_{index:05}.png').write_bytes(long_page)
            manifest = prepare_download(stage, self.root, album, settings, self.library, 'album')
            publish_download(stage, self.root, manifest)
            if count == 2:
                path.write_bytes(self.fixture.image)
        self.assertEqual(path.read_bytes(), self.fixture.image)

    def test_empty_rescan_preserves_metadata_and_cached_online_image_skips_upstream(self):
        (self.root / 'Directory Fixture/001_00001.png').unlink()
        self.library.replace_manual_tags('201', ['fixture'])
        self.library.mark_album_read('201', 77)
        result = self.client.get('/api/local/albums?force=1').json['data']['albums']
        album = next(item for item in result if item['album_id'] == '201')
        self.assertEqual((album['last_read_at'], album['image_count'], album['local_available']), (77, 0, False))
        self.assertEqual(self.library.get_album_tags('201', 'manual'), ['fixture'])
        path = Path(api_local._get_online_image_cache_path('1231', 0))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.fixture.image)
        with patch.object(self.fixture.upstream, 'get_album_detail') as upstream:
            with self.client.get('/api/local/image/123/1231/0') as response:
                self.assertEqual(response.data, self.fixture.image)
            upstream.assert_not_called()

    def test_multipart_exports_retire_registered_stale_parts_and_pdf_appends(self):
        album = self.fixture.upstream.get_album_detail('123')
        settings = {'zip_enabled': False, 'export_long_img': True}
        long_page = solid_png('orange', (1, 40000))
        for task_id, count in [('abcd0022', 2), ('abcd0023', 1)]:
            stage = staging_path(self.root, task_id)
            (stage / 'images').mkdir(parents=True)
            for index in range(count):
                (stage / f'images/001_{index:05}.png').write_bytes(long_page)
            manifest = prepare_download(stage, self.root, album, settings, self.library, 'album')
            publish_download(stage, self.root, manifest)
            name = '[JM123] Online Fixture'
            self.assertTrue((self.root / f'{name}.png').exists())
            self.assertEqual((self.root / f'{name}.part-000002.png').exists(), count == 2)
        source = self.fixture.root / 'source.png'
        source.write_bytes(self.fixture.image)
        pdf = self.fixture.root / 'multi-batch.pdf'
        _write_pdf([source] * 28, pdf)
        with pdf.open('rb') as input_file, PdfParser(f=input_file) as parsed:
            self.assertEqual(len(parsed.pages), 28)

    def test_download_progress_bytes_accumulate_across_speed_windows_and_threads(self):
        task = DownloadTask('abcd0024', 'album', '123')
        photo = self.fixture.upstream.get_photo_detail('1231')
        image = SimpleNamespace(from_photo=photo)
        downloader_class = _make_progress_downloader(task)
        downloader = downloader_class.__new__(downloader_class)
        paths = []
        for index in range(12):
            path = self.fixture.root / f'{index}.png'
            path.write_bytes(self.fixture.image)
            paths.append(path)
        with patch.object(JmDownloader, 'before_photo'), patch.object(JmDownloader, 'after_image'):
            downloader.before_photo(photo)
            task._last_time -= 2
            downloader.after_image(image, paths[0])
            self.assertEqual(task._last_bytes, 0)
            with ThreadPoolExecutor(6) as pool:
                list(pool.map(lambda path: downloader.after_image(image, path), paths[1:]))
        self.assertEqual(task._total_bytes, sum(path.stat().st_size for path in paths))
        self.assertEqual(task.progress.current_image, len(paths))

    def test_favorite_write_refreshes_on_auth_rejection_and_rechecks_target(self):
        self.client.post('/api/login', json={'username': 'fixture', 'password': 'fixture'})
        error = ResponseUnexpectedException('session expired', {'resp': SimpleNamespace(status_code=401)})
        renewed = Mock(spec=['is_album_favorited', 'add_favorite_album'])
        renewed.is_album_favorited.return_value = False
        with patch.object(self.fixture.upstream, 'add_favorite_album', side_effect=error):
            with patch('services.jm_client_manager.refresh_auth_client', return_value=renewed) as refresh:
                result = self.client.post('/api/favorites/add/125', json={'folder_id': '7'}).json
        self.assertTrue(result['success'], result)
        refresh.assert_called_once()
        renewed.is_album_favorited.assert_called_once_with('125')
        renewed.add_favorite_album.assert_called_once_with('125', folder_id='7')

    def test_proxy_requires_an_address_and_only_successful_jm_probes_count(self):
        with patch('requests.get', return_value=SimpleNamespace(status_code=403)) as transport:
            for path, method in [('/api/settings', self.client.put), ('/api/settings/test-proxy', self.client.post)]:
                self.assertEqual(method(path, json={'proxy': 'http://'}).status_code, 400)
            transport.assert_not_called()
            response = self.client.post('/api/settings/test-proxy', json={'proxy': 'http://localhost:3128'})
            self.assertFalse(response.json['data']['jm_accessible'])
