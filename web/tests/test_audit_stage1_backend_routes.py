"""Regression tests for Stage 1 audit fixes (security, settings, client lifecycle, routes)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

WEB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(WEB / 'tests'), str(WEB), str(WEB.parent / 'src')]

from isolated_web import isolated_app, fixture_png
from jmcomic import JmFavoritePage
from jmcomic.jm_exception import ResponseUnexpectedException
from option_builder import build_option, build_option_with_extras, load_settings
from routes import api_cover
from services import jm_client_manager
from utils.security import safe_join, UnsafePathError
import cache_files
import config


class Stage1BackendRoutesTest(unittest.TestCase):
    def test_p0_1_batch_covers_blocks_path_traversal_and_oracle(self):
        with isolated_app() as fx, tempfile.TemporaryDirectory() as ext_dir:
            with patch.object(api_cover, '_RESOLVE_DISK_DIR', str(fx.root / 'cache' / '_resolve')):
                probe = os.path.join(ext_dir, 'pwn_id=123')
                r1 = fx.client.post('/api/batch-covers', json={'ids': [probe, '../etc/passwd', '123']})
                self.assertEqual(r1.status_code, 200)
                self.assertFalse(os.path.exists(probe + '.json'))
                self.assertEqual(list(r1.json['data']['covers'].keys()), ['123'])

                secret_base = os.path.join(ext_dir, 'secret_img')
                Path(secret_base + '.png').write_bytes(fixture_png())
                r2 = fx.client.post('/api/local/covers-batch', json={'ids': [secret_base, '202']})
                self.assertEqual(r2.status_code, 200)
                self.assertNotIn(secret_base, r2.json['data']['covers'])
                self.assertIn('202', r2.json['data']['covers'])

                # Invalid payload types return 400
                self.assertEqual(fx.client.post('/api/batch-covers', json={'ids': '12345'}).status_code, 400)
                self.assertEqual(fx.client.post('/api/local/covers-batch', json=['123']).status_code, 400)

    def test_p0_2_settings_validation_blocks_yaml_injection(self):
        with isolated_app() as fx:
            for bad in (
                {'retry_times': 'bad: [yaml'},
                {'retry_times': -1},
                {'thread_count_image': True},
                {'client_impl': 'invalid'},
                {'unknown_key': 123},
                {'proxy': 'ftp://127.0.0.1:21'},
            ):
                r = fx.client.put('/api/settings', json=bad)
                self.assertEqual(r.status_code, 400, bad)
                self.assertFalse(r.json['success'])

            # Settings file stays valid and build_option succeeds
            opt = build_option(load_settings(config.SETTINGS_FILE))
            self.assertIsNotNone(opt)

    def test_p0_3_dir_image_blocks_non_images_reserved_dirs_and_nul(self):
        with isolated_app() as fx:
            r_zip = fx.client.get('/api/local/dir-image?name=zip&file=[JM202] ZIP Fixture.zip')
            self.assertEqual(r_zip.status_code, 403)
            r_dot = fx.client.get('/api/local/dir-image?name=.&file=anything.png')
            self.assertEqual(r_dot.status_code, 403)
            # Create non-image inside valid album dir
            (fx.downloads / 'Directory Fixture' / 'note.txt').write_text('secret', encoding='utf-8')
            r_txt = fx.client.get('/api/local/dir-image?name=Directory Fixture&file=note.txt')
            self.assertEqual(r_txt.status_code, 403)
            # NUL byte raises UnsafePathError (not raw ValueError)
            with self.assertRaises(UnsafePathError):
                safe_join('/tmp', 'foo\x00bar')
            with self.assertRaises(UnsafePathError):
                safe_join('/tmp', '.')

    def test_p0_7_favorites_pagination_returns_requested_page(self):
        with isolated_app() as fx:
            fx.client.post('/api/login', json={'username': 'fixture', 'password': 'fixture'})
            real_page = JmFavoritePage(
                [('123', {'name': 'Online Fixture', 'author': 'Fixture'})],
                [{'FID': '7', 'name': 'Fixture Folder'}],
                60,
            )
            with patch.object(fx.upstream, 'favorite_folder', return_value=real_page):
                r = fx.client.get('/api/favorites?page=3')
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json['data']['current_page'], 3)
                self.assertEqual(r.json['data']['page_count'], 3)
            self.assertEqual(fx.client.get('/api/favorites?page=abc').status_code, 400)
            self.assertEqual(fx.client.get('/api/favorites?page=0').status_code, 400)

    def test_p0_8_settings_preserve_auth_for_non_auth_updates_and_create_dir(self):
        with isolated_app() as fx:
            fx.client.post('/api/login', json={'username': 'fixture', 'password': 'fixture'})
            self.assertTrue(fx.client.get('/api/login/status').json['data']['logged_in'])

            new_dl = fx.root / 'new_downloads_dir'
            r = fx.client.put('/api/settings', json={
                'max_parallel_downloads': 2,
                'download_dir': str(new_dl),
            })
            self.assertEqual(r.status_code, 200)
            self.assertTrue(new_dl.is_dir())
            # Auth session must still be logged in!
            self.assertTrue(fx.client.get('/api/login/status').json['data']['logged_in'])

            # Changing proxy invalidates auth session
            r2 = fx.client.put('/api/settings', json={'proxy': 'http://127.0.0.1:7890'})
            self.assertEqual(r2.status_code, 200)
            self.assertFalse(fx.client.get('/api/login/status').json['data']['logged_in'])

    def test_p1_1_build_option_with_extras_and_album_index(self):
        from config import DEFAULT_SETTINGS
        opt_pdf = build_option_with_extras(DEFAULT_SETTINGS, {'export_pdf': True})
        opt_long = build_option_with_extras(DEFAULT_SETTINGS, {'export_long_img': True})
        self.assertIsNotNone(opt_pdf)
        self.assertIsNotNone(opt_long)
        # Verify album_index is preferred over sort (HTML single-chapter has sort=2, album_index=1)
        fake_photo = SimpleNamespace(sort=2, album_index=1)
        fake_img = SimpleNamespace(
            from_photo=fake_photo,
            img_file_name='00001',
            img_file_suffix='.webp',
            filename='00001.webp',
            filename_without_suffix='00001',
        )
        fname = opt_pdf.decide_image_filename(fake_img)
        self.assertTrue(fname.startswith('001_'), fname)

    def test_p2_6_client_manager_signature_tracking(self):
        with isolated_app() as fx:
            c1 = jm_client_manager.get_public_client()
            # Mutate settings file directly (without calling invalidate)
            from option_builder import update_settings
            update_settings(config.SETTINGS_FILE, {'retry_times': 4})
            new_client = Mock()
            with patch('services.jm_client_manager._build_client', return_value=new_client):
                c2 = jm_client_manager.get_public_client()
            self.assertIs(c2, new_client)
            self.assertIsNot(c2, c1)

    def test_p1_2_and_p2_7_fallback_cover_descramble_and_negative_cache(self):
        with isolated_app() as fx:
            with patch.object(api_cover, '_RESOLVE_DISK_DIR', str(fx.root / 'cache' / '_resolve')):
                api_cover._resolve_cache_clear()
                calls = []
                fx.upstream.names['300000'] = 'Multi Chapter'
                orig_photo = fx.upstream.get_photo_detail

                def fake_photo(pid, fetch_album=True, **kw):
                    p = orig_photo(pid, fetch_album=fetch_album, **kw)
                    p.page_arr = ['00002.webp', '00003.webp']
                    return p

                def fake_dl(url):
                    return None if '/media/albums/' in url else fixture_png()

                def fake_descramble(img_data, scramble_id, entity_id, img_name='00001'):
                    calls.append((scramble_id, entity_id, img_name))
                    return img_data

                with patch.object(api_cover, '_download_image', side_effect=fake_dl), \
                     patch.object(api_cover, '_descramble_image', side_effect=fake_descramble), \
                     patch.object(fx.upstream, 'get_photo_detail', side_effect=fake_photo):
                    r = fx.client.get('/api/cover-img/JM300000')
                    self.assertEqual(r.status_code, 200)
                self.assertEqual(calls, [('220980', '3000001', '00002')])

                # Negative cache hit does not re-hit upstream API
                api_cover._resolve_cache_clear()
                with patch.object(fx.upstream, 'get_album_detail', return_value=None) as mock_alb:
                    self.assertEqual(api_cover._resolve_one_cover_legacy('999999'), ('999999', None, None))
                    self.assertEqual(api_cover._resolve_one_cover_legacy('999999'), ('999999', None, None))
                    self.assertEqual(mock_alb.call_count, 1)

    def test_p2_5_favorites_status_refreshes_session_on_401(self):
        with isolated_app() as fx:
            fx.client.post('/api/login', json={'username': 'fixture', 'password': 'fixture'})
            err401 = ResponseUnexpectedException('not logged in', {'resp': SimpleNamespace(status_code=401)})
            refreshed_client = Mock()
            refreshed_client.is_album_favorited.return_value = True
            with patch.object(fx.upstream, 'is_album_favorited', side_effect=err401), \
                 patch('services.jm_client_manager.refresh_auth_client', return_value=refreshed_client) as mock_refresh:
                r = fx.client.get('/api/favorites/status/123')
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.json['success'])
                self.assertTrue(r.json['data']['favorited'])
                self.assertTrue(mock_refresh.called)

    def test_p3_1_p3_2_p3_3_validation_and_cache_sweep_retry(self):
        with isolated_app() as fx:
            fx.app.config['TESTING'] = False
            self.assertEqual(fx.client.get('/api/cover/invalid').status_code, 400)
            self.assertEqual(fx.client.get('/api/ranking/daily?page=abc').status_code, 400)
            self.assertEqual(fx.client.get('/api/ranking/unknown').status_code, 400)
            self.assertEqual(fx.client.get('/api/categories?page=0').status_code, 400)
            self.assertEqual(fx.client.get('/api/search?type=99&q=a').status_code, 400)
            self.assertEqual(fx.client.get('/api/search?q=').status_code, 400)
            self.assertEqual(fx.client.post('/api/settings/test-proxy', json={'proxy': ''}).status_code, 400)
            self.assertEqual(fx.client.post('/api/settings/test-proxy', json={'proxy': 'ftp://bad'}).status_code, 400)

        # cache_files schedule_cache_sweep resets cooldown when Thread.start raises RuntimeError
        with tempfile.TemporaryDirectory() as td:
            with patch.object(cache_files.Thread, 'start', side_effect=RuntimeError('no threads')):
                cache_files.schedule_cache_sweep(td)
            key = os.path.abspath(td)
            self.assertEqual(cache_files._next_sweeps.get(key, 0.0), 0.0)


if __name__ == '__main__':
    unittest.main()
