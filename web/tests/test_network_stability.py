import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from isolated_web import isolated_app
from jmcomic import JmApiClient, JmHtmlClient, JmOption
from jmcomic.jm_exception import MissingAlbumPhotoException, ResponseUnexpectedException
from routes import api_cover


REAL_DOWNLOAD_IMAGE = api_cover._download_image
real_new_client = JmOption.new_jm_client


class NetworkStabilityTest(unittest.TestCase):
    def setUp(self):
        self.fixture = self.enterContext(isolated_app())

    def test_missing_and_temporarily_unavailable_are_distinct(self):
        for error, status, code in [
            (MissingAlbumPhotoException('missing', {}), 404, 'NOT_FOUND'),
            (TimeoutError('source timeout'), 503, 'UPSTREAM_UNAVAILABLE'),
            (KeyError('series'), 502, 'UPSTREAM_RESPONSE'),
        ]:
            with self.subTest(code=code), patch.object(self.fixture.upstream, 'get_album_detail', side_effect=error):
                response = self.fixture.client.get('/api/album/999')
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json['code'], code)

    def test_invalid_ids_do_not_call_the_source_or_enqueue(self):
        with patch.object(self.fixture.upstream, 'get_album_detail') as detail:
            response = self.fixture.client.get('/api/album/JMno')
            self.assertEqual(response.status_code, 400)
            self.assertFalse(self.fixture.client.post('/api/download/album/JMno', json={}).json['success'])
            detail.assert_not_called()
        self.assertEqual(self.fixture.app.config['download_manager'].list_tasks(), [])

    def test_cdn_retries_a_transient_error_but_not_a_missing_image(self):
        with (patch.object(api_cover, '_idle_img_postmen', []),
              patch.object(api_cover, '_get_img_postman') as postman,
              patch.object(api_cover.time, 'sleep')):
            postman.return_value.get.side_effect = [
                SimpleNamespace(status_code=429, content=b'', headers={'Retry-After': '1'}),
                SimpleNamespace(status_code=200, content=self.fixture.image, headers={}),
            ]
            self.assertEqual(REAL_DOWNLOAD_IMAGE('https://img.invalid/page.png'), self.fixture.image)
            self.assertEqual(postman.return_value.get.call_count, 2)
            postman.return_value.get.reset_mock(side_effect=True)
            postman.return_value.get.return_value = SimpleNamespace(status_code=404, content=b'', headers={})
            with self.assertLogs('web.api_cover', level='WARNING'):
                self.assertIsNone(REAL_DOWNLOAD_IMAGE('https://img.invalid/page.png'))
            self.assertEqual(postman.return_value.get.call_count, 1)

    def test_html_transport_uses_alternate_domain_on_transient_response(self):
        client = JmHtmlClient(Mock(), ['first.invalid', 'second.invalid'], retry_times=1,
                              request_retry_budget=4)
        client.postman.get.side_effect = [
            SimpleNamespace(status_code=503, headers={}),
            SimpleNamespace(status_code=200, headers={}),
        ]
        response = client.get('/search/photos')
        self.assertEqual(response.status_code, 200)
        self.assertIn('second.invalid', client.postman.get.call_args.args[0])

    def test_rate_limit_wait_beyond_budget_stops_replay(self):
        client = JmHtmlClient(Mock(), ['first.invalid', 'second.invalid'], retry_times=5,
                              request_retry_budget=4)
        client.postman.get.return_value = SimpleNamespace(status_code=429, headers={'Retry-After': '60'})
        with self.assertRaises(ResponseUnexpectedException):
            client.get('/search/photos')
        self.assertEqual(client.postman.get.call_count, 1)

    def test_json_bom_is_accepted_by_api_response_validation(self):
        response = SimpleNamespace(status_code=200, text='\ufeff {"data":"ok"}',
                                   request=SimpleNamespace(url='/album'))
        client = object.__new__(JmApiClient)
        self.assertIs(client.raise_if_resp_should_retry(response, False), response)

    def test_chapter_with_empty_images_switches_to_next_mirror(self):
        domains = ['first.invalid', 'second.invalid']
        with patch.object(JmApiClient, 'after_init'):
            client = JmApiClient(Mock(), domains, retry_times=4, request_retry_budget=4)
        path = '/chapter?id=42'
        def reply(url, **kwargs):
            return SimpleNamespace(status_code=200, content=b'{}', text='{"code":200,"data":"encoded"}',
                                   request=SimpleNamespace(url=url, headers=kwargs['headers']))
        client.postman.get.side_effect = reply
        with patch('jmcomic.JmCryptoTool.decode_resp_data', side_effect=[
            '{"name":"test","images":[]}', '{"name":"test","images":["001.webp"]}',
        ]):
            response = client.req_api(path)
        self.assertEqual(response.http_code, 200)
        self.assertEqual([call.args[0] for call in client.postman.get.call_args_list],
                         [f'https://{domain}{path}' for domain in domains])

    def test_web_option_preserves_safe_yaml_paths_and_sets_network_budget(self):
        from pathlib import Path
        from option_builder import build_option

        folder = self.fixture.root / 'Folder: # examples'
        option = build_option({'download_dir': str(folder)})
        self.assertEqual(Path(option.dir_rule.base_dir), folder)
        # Bypass the isolated route fixture's high-level client mock for this check.
        with patch.object(JmOption, 'new_jm_client', real_new_client), patch.object(JmApiClient, 'after_init'):
            client = option.new_jm_client(domain_list=['upstream.invalid'])
        self.assertEqual(client.request_retry_budget, 25)
