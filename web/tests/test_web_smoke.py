"""Offline regression checks; never opens the user's database or starts downloads."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

WEB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WEB))
sys.path.insert(0, str(WEB.parent / 'src'))
from flask import Flask
from routes.api_download import download_bp
from routes.api_settings import settings_bp
from routes.api_search import search_bp
from download_manager import DownloadTask


class WebSmokeTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, template_folder=str(WEB / 'templates'), static_folder=str(WEB / 'static'))
        self.app.register_blueprint(download_bp)
        self.app.register_blueprint(settings_bp)
        self.app.register_blueprint(search_bp)
        self.manager = Mock()
        self.app.config['download_manager'] = self.manager
        self.client = self.app.test_client()

    def test_reader_and_library_entry_points(self):
        for path, content in [('/static/index.html', 'id="root"'),
                              ('/static/index.html', '/static/assets/'),
                              ('/static/reader.html', 'reader-surface'),
                              ('/static/reader.html', '/static/assets/')]:
            with self.client.get(path) as response:
                self.assertEqual(response.status_code, 200)
                self.assertIn(content, response.get_data(as_text=True))

    def test_active_count_includes_queued_tasks(self):
        self.manager.list_tasks.return_value = [
            DownloadTask(str(i), 'album', str(i), status=status)
            for i, status in enumerate(['pending', 'queued', 'running', 'completed', 'failed', 'cancelled'])
        ]
        result = self.client.get('/api/download/list').json
        self.assertTrue(result['success'])
        self.assertEqual(result['data']['active_count'], 3)

    def test_download_skipped_is_reported(self):
        self.manager.start_album_download.return_value = None
        result = self.client.post('/api/download/album/123', json={}).json
        self.assertTrue(result['data']['skipped'])
        self.assertIsNone(result['data']['task_id'])

    def test_empty_search_does_not_request_remote_service(self):
        with patch('routes.api_search.get_client') as get_client:
            result = self.client.get('/api/search?q=').json
            self.assertFalse(result['success'])
            get_client.assert_not_called()

    def test_settings_roundtrip_uses_isolated_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch('config.SETTINGS_FILE', str(Path(tmp) / 'settings.json')), patch('services.jm_client_manager.invalidate'):
            result = self.client.put('/api/settings', json={'max_parallel_downloads': 2}).json
            self.assertTrue(result['success'])
            result = self.client.get('/api/settings').json
            self.assertEqual(result['data']['max_parallel_downloads'], 2)


if __name__ == '__main__':
    unittest.main()
