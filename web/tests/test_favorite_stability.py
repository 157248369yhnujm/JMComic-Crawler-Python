from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from isolated_web import isolated_app
from jmcomic import JmApiClient, JmHtmlClient


class FavoriteStabilityTest(TestCase):
    def setUp(self):
        self.fixture = self.enterContext(isolated_app())
        self.assertTrue(self.fixture.client.post('/api/login', json={
            'username': 'fixture', 'password': 'fixture',
        }).json['success'])

    def test_concurrent_duplicate_removes_change_upstream_once(self):
        original = self.fixture.upstream.delete_favorite_album
        def remove(_):
            with self.fixture.app.test_client() as client:
                return client.delete('/api/favorites/123').json
        with patch.object(self.fixture.upstream, 'delete_favorite_album', wraps=original) as write:
            with ThreadPoolExecutor(8) as pool:
                result = list(pool.map(remove, range(16)))
            self.assertTrue(all(response['success'] for response in result), result)
            self.assertEqual(write.call_count, 1)
        self.assertFalse(self.fixture.client.get('/api/favorites/status/123').json['data']['favorited'])

    def test_timeout_after_upstream_applies_mutation_is_confirmed_by_readback(self):
        def applied_then_timeout(album_id, folder_id):
            self.fixture.upstream.favorite_ids.discard(album_id)
            raise TimeoutError('test timeout after write')
        with patch.object(self.fixture.upstream, 'delete_favorite_album',
                          side_effect=applied_then_timeout) as write, self.assertLogs('web.favorites', 'WARNING'):
            result = self.fixture.client.delete('/api/favorites/123').json
            self.assertTrue(result['success'], result)
            self.assertEqual(write.call_count, 1)
        result = self.fixture.client.post('/api/favorites/add/123', json={}).json
        self.assertTrue(result['data']['favorited'])

    def test_remove_fails_safely_when_state_is_unavailable(self):
        with patch.object(self.fixture.upstream, 'is_album_favorited', side_effect=TimeoutError), \
             patch.object(self.fixture.upstream, 'delete_favorite_album') as write, \
             self.assertLogs('web.favorites', 'WARNING'):
            self.assertFalse(self.fixture.client.delete('/api/favorites/123').json['success'])
            write.assert_not_called()

    def test_api_and_html_transport_use_verified_favorite_contracts(self):
        api = object.__new__(JmApiClient)
        api.req_api = Mock(side_effect=[
            SimpleNamespace(res_data={'is_favorite': False}),
            SimpleNamespace(model_data=SimpleNamespace(status='ok', type='add')),
        ])
        self.assertFalse(api.is_album_favorited('123'))
        api.set_album_favorited('123', True)
        self.assertEqual(api.req_api.call_args.args, ('/favorite',))
        self.assertEqual(api.req_api.call_args.kwargs, {
            'get': False, 'retry_on_error': False, 'data': {'aid': '123'},
        })
        html = object.__new__(JmHtmlClient)
        html.get_jm_html = Mock(return_value=SimpleNamespace(text='<a id="album_favorite_123" class="btn btn-primary">'))
        self.assertTrue(html.is_album_favorited('123'))
        html.post = Mock(return_value=SimpleNamespace(json=lambda: {'status': 1}))
        html.delete_favorite_album('123')
        html.post.assert_called_once_with('/ajax/delete_favorite_album', retry_on_error=False,
                                          data={'album_id': '123'})

    def test_toggle_timeout_makes_only_one_transport_attempt(self):
        client = object.__new__(JmApiClient)
        client.domain_retry_strategy = None
        client.domain_list = ['first.invalid', 'second.invalid']
        client.retry_times = 5
        client.postman = Mock()
        client.postman.post.side_effect = TimeoutError('uncertain write')
        with self.assertRaises(TimeoutError):
            client.post('/favorite', retry_on_error=False, data={'aid': '123'})
        self.assertEqual(client.postman.post.call_count, 1)

    def test_logout_during_refresh_cannot_restore_the_old_login(self):
        from threading import Event
        from services import jm_client_manager

        entered, release = Event(), Event()

        class DelayedClient:
            def login(self, username, password):
                entered.set()
                if not release.wait(3):
                    raise TimeoutError('test did not release refresh')

        with patch.object(jm_client_manager, '_stored_credentials', return_value=('fixture', 'fixture')), \
             patch.object(jm_client_manager, '_build_client', return_value=DelayedClient()), \
             ThreadPoolExecutor(2) as pool:
            refresh = pool.submit(jm_client_manager.refresh_auth_client, self.fixture.upstream, 'fixture')
            try:
                self.assertTrue(entered.wait(3))
                self.assertTrue(self.fixture.client.post('/api/logout').json['success'])
            finally:
                release.set()
            self.assertIsNone(refresh.result(timeout=3))
        self.assertFalse(self.fixture.client.get('/api/login/status').json['data']['logged_in'])
