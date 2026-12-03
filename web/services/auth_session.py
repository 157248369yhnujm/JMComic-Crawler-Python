"""A single serialized transport for a Web account's login and reads."""

from threading import Lock
from urllib.parse import urlsplit

from jmcomic.common import Postman
from curl_cffi.requests import Session


class AuthSessionPostman(Postman):
    """Retain the connection used for login across Waitress worker threads."""

    def __init__(self, postman):
        super().__init__(postman.get_meta_data())
        self._session = Session(use_thread_local_curl=False)
        self._request_lock = Lock()
        self._state_lock = Lock()
        self._busy = False
        self._closed = False

    def _request(self, method, url, options):
        with self._request_lock:
            with self._state_lock:
                if self._closed:
                    raise OSError('认证会话已关闭')
                self._busy = True
            try:
                metadata = {**self.get_meta_data(), **{
                    key: value for key, value in options.items() if value is not None
                }}
                return self._session.request(method, url, **metadata)
            finally:
                with self._state_lock:
                    self._busy = False
                    if self._closed:
                        self._session.close()

    def get(self, url, **options):
        return self._request('GET', url, options)

    def post(self, url, **options):
        if urlsplit(url).path == '/login':
            options['allow_redirects'] = False
        return self._request('POST', url, options)

    def close(self):
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            if not self._busy:
                self._session.close()
