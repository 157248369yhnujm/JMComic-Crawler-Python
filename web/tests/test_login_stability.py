from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from isolated_web import isolated_app
from jmcomic import JmApiClient, JmModuleConfig
from jmcomic.jm_exception import ResponseUnexpectedException
from services import jm_client_manager
from services.auth_session import AuthSessionPostman


def rejected_session():
    response = SimpleNamespace(status_code=401, json=lambda: {'code': 401})
    return ResponseUnexpectedException('fixture session rejected', {'resp': response})


class LoginStabilityTest(TestCase):
    def setUp(self):
        self.fixture = self.enterContext(isolated_app())
        self.credentials = {'username': 'fixture', 'password': 'fixture'}
        self.assertTrue(self.fixture.client.post('/api/login', json=self.credentials).json['success'])

    def test_temporary_unauthorized_reads_recover_without_relogin(self):
        upstream = self.fixture.upstream
        expected = upstream.favorite_folder()
        for rejected in (1, 2):
            with (self.subTest(rejected=rejected),
                  patch.object(upstream, 'favorite_folder',
                               side_effect=[rejected_session() for _ in range(rejected)] + [expected]) as read,
                  patch.object(jm_client_manager, 'refresh_auth_client') as refresh):
                result = self.fixture.client.get('/api/favorites?page=1')
                self.assertTrue(result.json['success'], result.json)
                self.assertEqual(result.json['data']['total'], expected.total)
                self.assertEqual(read.call_count, rejected + 1)
                refresh.assert_not_called()

    def test_persistent_rejection_reports_state_and_keeps_manual_login(self):
        upstream = self.fixture.upstream
        with patch.object(upstream, 'favorite_folder', side_effect=rejected_session()) as read:
            result = self.fixture.client.get('/api/favorites?page=1')
        self.assertEqual(result.json['code'], 'AUTH_REJECTED')
        self.assertEqual(read.call_count, 3)
        self.assertTrue(self.fixture.client.get('/api/login/status').json['data']['logged_in'])

    def test_failed_sign_in_does_not_drop_an_existing_login(self):
        with patch.object(jm_client_manager, 'new_auth_client', side_effect=TimeoutError):
            result = self.fixture.client.post('/api/login', json=self.credentials)
        self.assertFalse(result.json['success'])
        self.assertEqual(result.json['code'], 'LOGIN_TIMEOUT')
        self.assertTrue(self.fixture.client.get('/api/login/status').json['data']['logged_in'])

    def test_slow_public_client_initialization_does_not_block_login(self):
        entered = Event()
        release = Event()

        def slow_build():
            entered.set()
            if not release.wait(4):
                raise TimeoutError('test did not release public client')
            return self.fixture.upstream

        def login():
            with self.fixture.app.test_client() as client:
                return client.post('/api/login', json=self.credentials).json['success']

        with (patch.object(jm_client_manager, '_build_client', side_effect=slow_build),
              patch.object(jm_client_manager, 'new_auth_client', return_value=self.fixture.upstream),
              ThreadPoolExecutor(2) as pool):
            public = pool.submit(jm_client_manager.get_public_client)
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(pool.submit(login).result(timeout=1))
            finally:
                release.set()
            self.assertIs(public.result(timeout=2), self.fixture.upstream)

    def test_transient_directory_failure_is_retried_after_cooldown(self):
        client = object.__new__(JmApiClient)
        client.req_api_domain_server = Mock(side_effect=[TimeoutError(), ['good.invalid']])
        with (patch.object(JmModuleConfig, 'DOMAIN_API_UPDATED_LIST', None),
              patch.object(JmModuleConfig, 'DOMAIN_API_RETRY_AT', 0, create=True),
              patch.object(JmModuleConfig, 'API_URL_DOMAIN_SERVER_LIST', ['https://directory.invalid/list']),
              patch('jmcomic.jm_client_impl._time.monotonic', return_value=10) as clock):
            self.assertEqual(client.fetch_latest_api_domain_for_module(), [])
            self.assertIsNone(JmModuleConfig.DOMAIN_API_UPDATED_LIST)
            clock.return_value = 11
            self.assertEqual(client.fetch_latest_api_domain_for_module(), [])
            clock.return_value = 80
            self.assertEqual(client.fetch_latest_api_domain_for_module(), ['good.invalid'])
        self.assertEqual(client.req_api_domain_server.call_count, 2)



    def test_auth_transport_reuses_the_login_connection_and_cookie_metadata(self):
        from jmcomic.common import CurlCffiPostman

        with patch('services.auth_session.Session') as factory:
            postman = AuthSessionPostman(CurlCffiPostman({'timeout': 5}))
            try:
                postman.post('https://primary.invalid/login', data={'username': 'fixture'})
                postman['cookies'] = {'AVS': 'fixture-token'}
                postman.get('https://primary.invalid/favorite')
                factory.assert_called_once_with(use_thread_local_curl=False)
                session = factory.return_value
                self.assertEqual(session.request.call_count, 2)
                self.assertEqual(session.request.call_args.args, ('GET', 'https://primary.invalid/favorite'))
                self.assertEqual(session.request.call_args.kwargs['cookies'], {'AVS': 'fixture-token'})
            finally:
                postman.close()
            session.close.assert_called_once()

    def test_logout_retires_connection_after_the_active_request(self):
        from jmcomic.common import CurlCffiPostman

        entered = Event()
        release = Event()
        def read(*args, **options):
            entered.set()
            if not release.wait(3):
                raise TimeoutError('test read was not released')

        with patch('services.auth_session.Session') as factory, ThreadPoolExecutor(1) as pool:
            conn = factory.return_value
            conn.request.side_effect = read
            postman = AuthSessionPostman(CurlCffiPostman({}))
            pending = pool.submit(postman.get, 'https://primary.invalid/favorite')
            try:
                self.assertTrue(entered.wait(2))
                postman.close()
                conn.close.assert_not_called()
            finally:
                release.set()
            pending.result(timeout=2)
            conn.close.assert_called_once()
            with self.assertRaises(OSError):
                postman.get('https://primary.invalid/favorite')

    def test_authenticated_api_selects_the_mirror_that_accepted_the_login(self):
        from jmcomic.common import CurlCffiPostman

        with patch('services.auth_session.Session'):
            postman = AuthSessionPostman(CurlCffiPostman({}))
            self.addCleanup(postman.close)
            client = object.__new__(JmApiClient)
            client.postman = postman
            client.domain_list = ['first.invalid', 'second.invalid']
            client.login = Mock(return_value=SimpleNamespace(url='https://second.invalid/login'))
            jm_client_manager.authenticate(client, 'fixture', 'fixture')
            self.assertEqual(client.get_domain_list(), ['second.invalid'])
