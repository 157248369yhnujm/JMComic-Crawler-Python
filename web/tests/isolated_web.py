"""Real Flask routes, temporary storage and deterministic JM transport."""
from contextlib import ExitStack, contextmanager
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch
import os
import sys
import zipfile

WEB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(WEB), str(WEB.parent / 'src')]

from PIL import Image
from flask import Response, request
from werkzeug.serving import make_server

import app as entry
import config
import db
from jmcomic import JmAlbumDetail, JmOption, JmPhotoDetail
from option_builder import save_settings
from routes import api_cover, api_local
from services import jm_client_manager


def fixture_png(color='orange', size=(48, 64)):
    with Image.new('RGB', size, color) as image, BytesIO() as buf:
        image.save(buf, 'PNG')
        return buf.getvalue()


class FixtureClient:
    _categories_filter_patched = True
    names = {'123': 'Online Fixture', '124': 'Second Fixture', '125': 'Batch Fixture'}

    def __init__(self, image):
        self.image = image
        self.favorite_ids = {'123', '124'}

    def get_album_detail(self, album_id):
        aid = str(album_id)
        return JmAlbumDetail(
            album_id=aid, scramble_id='220980', name=self.names[aid],
            episode_list=[(aid + '1', '1', 'First'), (aid + '2', '2', 'Second')],
            page_count=4, pub_date='', update_date='', likes='3', views='8',
            comment_count=0, works=[], actors=[], authors=['Fixture'], tags=['全彩'],
        )

    def get_photo_detail(self, photo_id, fetch_album=True, **_):
        pid = str(photo_id)
        return JmPhotoDetail(
            pid, 'Fixture chapter', pid[:-1], int(pid[-1]), scramble_id='220980',
            page_arr=['00001.png', '00002.png'], data_original_domain='images.invalid',
            from_album=self.get_album_detail(pid[:-1]),
        )

    def check_photo(self, photo):
        full = self.get_photo_detail(photo.photo_id)
        photo.page_arr = full.page_arr
        photo.data_original_domain = full.data_original_domain

    def download_by_image_detail(self, image, filepath, **_):
        Path(filepath).write_bytes(self.image)

    def get_domain_list(self, **_):
        return ['images.invalid']

    def login(self, username, password):
        if (username, password) != ('fixture', 'fixture'):
            raise ValueError('Invalid test credentials')

    def is_album_favorited(self, album_id):
        return str(album_id) in self.favorite_ids

    def add_favorite_album(self, album_id, folder_id='0'):
        self.favorite_ids.add(str(album_id))

    def delete_favorite_album(self, album_id, folder_id='0'):
        self.favorite_ids.discard(str(album_id))

    def _page(self, ids, page):
        return SimpleNamespace(
            content=[(aid, {'name': self.names[aid], 'tags': ['全彩'], 'pages': 4}) for aid in ids],
            total=len(ids), page_count=1, page=page, folder_list=[{'FID': '7', 'name': 'Fixture Folder'}],
        )

    def favorite_folder(self, page=1, **_):
        return self._page(sorted(self.favorite_ids), page)

    def categories_filter(self, page=1, **_):
        return self._page(['123'], page)

    def search_site(self, query, page=1, **_):
        return self._page([] if query == 'empty' else ['123'], page)

    search_work = search_author = search_tag = search_actor = search_site


@contextmanager
def isolated_app():
    with TemporaryDirectory(prefix='jmcomic-test-') as directory, ExitStack() as stack:
        root = Path(directory)
        downloads = root / 'downloads'
        cache = root / 'cache'
        settings = root / 'settings.json'
        save_settings(str(settings), {'download_dir': str(downloads), 'thread_count_photo': 1, 'thread_count_image': 1})
        image = fixture_png()
        upstream = FixtureClient(image)
        directory_book = downloads / 'Directory Fixture'
        directory_book.mkdir(parents=True)
        (directory_book / '001_00001.png').write_bytes(image)
        zip_book = downloads / 'zip' / '[JM202] ZIP Fixture.zip'
        zip_book.parent.mkdir()
        with zipfile.ZipFile(zip_book, 'w') as archive:
            archive.writestr('001_00001.png', image)
        local_covers = cache / 'local'
        local_covers.mkdir(parents=True)
        for aid in ('123', '124', '125', '201', '202'):
            (local_covers / f'{aid}.png').write_bytes(image)
        real_cache = WEB / 'cover_cache'

        def isolated_makedirs(path, **kwargs):
            path = Path(path).resolve()
            if path.is_relative_to(real_cache):
                path = cache / path.relative_to(real_cache)
            if not path.is_relative_to(root):
                raise AssertionError(f'Unexpected test write outside temporary storage: {path}')
            os.makedirs(path, **kwargs)

        def replace(obj, **attrs):
            stack.enter_context(patch.multiple(obj, **attrs))

        replace(db, _DB_DIR=str(root), _LOCAL_COVER_CACHE_DIR=str(local_covers))
        library = db.LibraryDB(str(root / 'library.db'))
        stack.callback(library.close)
        for aid, name, folder, zip_path in (
            ('201', 'Directory Fixture', str(directory_book), None),
            ('202', 'ZIP Fixture', '', str(zip_book)),
        ):
            library.upsert_album(aid, name, folder, zip_path=zip_path, image_count=1)
            library.add_chapter(aid, '001', '001', 1)
        db_provider = Mock(return_value=library)
        replace(db, get_db=db_provider)
        app_os = Mock(wraps=os)
        app_os.path = os.path
        app_os.makedirs.side_effect = isolated_makedirs
        replace(entry, SETTINGS_FILE=str(settings), get_db=db_provider, os=app_os,
                schedule_cache_sweep=Mock(), _prefetch_cdn_domain=Mock(), _auto_login=Mock())
        replace(config, SETTINGS_FILE=str(settings))
        replace(api_local, LOCAL_COVER_CACHE_DIR=str(local_covers), ONLINE_IMG_CACHE_DIR=str(cache / 'online'),
                _album_meta_cache=api_local.OrderedDict(), _photo_detail_cache=api_local.OrderedDict(),
                _zip_find_cache={})
        replace(api_cover, COVER_CACHE_DIR=str(cache), _RESOLVE_DISK_DIR=str(cache / '_resolve'),
                _resolve_cache=api_cover.OrderedDict(), _cover_exists_cache={},
                schedule_cache_sweep=Mock(), _download_image=Mock(return_value=image))
        stack.enter_context(patch.object(JmOption, 'new_jm_client', return_value=upstream))
        stack.callback(jm_client_manager.invalidate, 'fixture_teardown')
        jm_client_manager.invalidate('fixture_setup')
        flask_app = entry.create_app()
        flask_app.config.update(TESTING=True)
        edition_pages = {f'/static/art/coast-{index}.webp': fixture_png(color, (120, 80))
                         for index, color in enumerate(('navy', 'teal', 'gold'), 1)}

        @flask_app.before_request
        def synthetic_edition_page():
            if request.path in edition_pages:
                return Response(edition_pages[request.path], mimetype='image/png')

        yield SimpleNamespace(app=flask_app, client=flask_app.test_client(), root=root, downloads=downloads,
                              library=library, upstream=upstream, image=image)


@contextmanager
def serve(app):
    server = make_server('127.0.0.1', 0, app, threaded=True)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()
