"""Normal-flow contract for the Web API and the actual browser UI."""
import logging
import os
import re
import shutil
import time
import unittest
import zipfile

from playwright.sync_api import expect, sync_playwright

from isolated_web import isolated_app, serve


def is_reader_page_loaded(page):
    page.wait_for_function("""() => {
        if (document.querySelector('.reader-page-spinner')) return false;
        const imgs = Array.from(document.querySelectorAll('#vp img'));
        return imgs.some(i => i.complete && i.naturalWidth > 0 && Number(getComputedStyle(i).opacity) > 0.5);
    }""")


class WarningCollector(logging.Handler):
    def __init__(self, errors):
        super().__init__(logging.WARNING)
        self.errors = errors

    def emit(self, record):
        self.errors.append(f'{record.name}: {record.getMessage()}')


class WebEndToEndTest(unittest.TestCase):
    def setUp(self):
        self.fixture = self.enterContext(isolated_app())
        self.client = self.fixture.client
        self.errors = []
        logger = logging.getLogger()
        collector = WarningCollector(self.errors)
        logger.addHandler(collector)
        self.addCleanup(logger.removeHandler, collector)

    def data(self, method, path, **kwargs):
        response = self.client.open(path, method=method, **kwargs)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        payload = response.json
        self.assertTrue(payload['success'], payload)
        return payload['data']

    def wait_for_task(self, task_id):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            task = self.data('GET', f'/api/download/status/{task_id}')
            if task['status'] in {'completed', 'failed', 'cancelled'}:
                self.assertEqual(task['status'], 'completed', task)
                return task
            time.sleep(0.02)
        self.fail(f'Download {task_id} did not finish')

    def test_api_normal_flow(self):
        self.assertEqual(self.data('GET', '/api/search?q=fixture')['items'][0]['album_id'], '123')
        self.assertEqual(self.data('GET', '/api/search?q=empty')['items'], [])
        self.assertEqual(self.data('GET', '/api/ranking/daily')['items'][0]['album_id'], '123')
        self.assertEqual(len(self.data('GET', '/api/album/123')['episode_list']), 2)
        self.assertEqual(self.client.get('/api/okuma/123/1231/config.json').json['numPages'], 2)
        for url in ('/api/view-image/1231/0', '/api/local/dir-image?name=Directory%20Fixture&file=001_00001.png',
                    '/api/local/zip-image?album_id=202&file=001_00001.png'):
            with self.client.get(url) as response:
                self.assertEqual(response.status_code, 200, url)
                self.assertTrue(response.mimetype.startswith('image/'), url)
        self.assertEqual({a['album_id'] for a in self.data('GET', '/api/local/albums')['albums']}, {'201', '202'})
        self.assertEqual(self.data('POST', '/api/login', json={'username': 'fixture', 'password': 'fixture'})['username'], 'fixture')
        self.assertEqual(self.data('GET', '/api/favorites?folder_id=7')['total'], 2)
        self.data('POST', '/api/favorites/add/125', json={'folder_id': '0'})
        self.assertEqual(self.data('GET', '/api/favorites')['total'], 3)
        self.data('POST', '/api/logout')

        self.wait_for_task(self.data('POST', '/api/download/album/123', json={})['task_id'])
        for task_id in self.data('POST', '/api/download/batch', json={'ids': ['124', '125']})['task_ids']:
            self.wait_for_task(task_id)
        with zipfile.ZipFile(self.fixture.downloads / 'zip' / '[JM123] Online Fixture.zip') as archive:
            self.assertEqual(sorted(archive.namelist()), [
                '001_00001.png', '001_00002.png', '002_00001.png', '002_00002.png',
            ])
        self.assertFalse(self.errors, self.errors)

    def browser_page(self):
        url = self.enterContext(serve(self.fixture.app))
        playwright = self.enterContext(sync_playwright())
        executable = os.environ.get('JM_TEST_CHROMIUM')
        if not executable and not os.path.isfile(playwright.chromium.executable_path):
            executable = shutil.which('google-chrome') or shutil.which('chromium') or shutil.which('chromium-browser')
        browser = playwright.chromium.launch(**({'executable_path': executable} if executable else {}))
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.set_default_timeout(8000)
        page.on('console', lambda msg: self.errors.append(msg.text) if msg.type == 'error' else None)
        page.on('pageerror', lambda error: self.errors.append(str(error)))
        page.on('response', lambda response: self.errors.append(f'{response.status} {response.url}') if response.status >= 400 else None)
        page.expose_function('recordUnhandledRejection', lambda error: self.errors.append(error))
        page.add_init_script("window.addEventListener('unhandledrejection', e => window.recordUnhandledRejection(String(e.reason)))")
        page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(url + '/') else route.abort())
        return page, url

    def test_overlay_returns_to_shelf_and_skip_link_keeps_the_route(self):
        page, url = self.browser_page()
        page.goto(url + '/#local/%E0%A4%A')
        expect(page.get_by_text('未在本地书架中找到该藏书')).to_be_visible()
        page.get_by_role('button', name='返回本地书架').click()
        expect(page).to_have_url(re.compile(r'#local$'))
        skip = page.locator('.skip-link')
        skip.focus()
        skip.press('Enter')
        expect(page.locator('#main-content')).to_be_focused()
        expect(page).to_have_url(re.compile(r'#local$'))

        folder = self.fixture.downloads / '[JM123] Overlay Fixture'
        folder.mkdir()
        (folder / '001_1.png').write_bytes(self.fixture.image)
        self.fixture.library.upsert_album('123', 'Overlay Fixture', str(folder), image_count=1)
        page.reload()
        page.get_by_text('Overlay Fixture', exact=True).first.click()
        page.get_by_role('link', name='在线详情页').click()
        expect(page).to_have_url(re.compile(r'#album/123$'))
        page.get_by_role('button', name='返回列表').click()
        expect(page).to_have_url(re.compile(r'#local/123$'))
        page.get_by_role('button', name='返回书架').click()
        expect(page).to_have_url(re.compile(r'#local$'))
        self.assertFalse(self.errors, self.errors)

    def test_library_and_settings_errors_have_explicit_retry(self):
        page, url = self.browser_page()
        library_requests = 0

        def unavailable(route):
            nonlocal library_requests
            library_requests += 1
            route.fulfill(status=503, json={'success': False, 'error': 'fixture library unavailable'})

        page.route('**/api/local/albums?*', unavailable)
        page.goto(url + '/#local/202')
        expect(page.get_by_role('alert')).to_contain_text('fixture library unavailable')
        page.wait_for_timeout(300)
        self.assertLessEqual(library_requests, 2)
        page.unroute('**/api/local/albums?*', unavailable)
        page.get_by_role('button', name='重试', exact=True).click()
        expect(page.get_by_role('heading', name='ZIP Fixture')).to_be_visible()

        page.route('**/api/settings', lambda route:
                   route.fulfill(status=503, json={'success': False, 'error': 'fixture settings unavailable'}))
        page.goto(url + '/#settings')
        expect(page.get_by_role('alert')).to_contain_text('fixture settings unavailable')
        page.unroute('**/api/settings')
        page.get_by_role('button', name='重试', exact=True).click()
        expect(page.locator('#save-settings-btn')).to_be_enabled()
        self.assertTrue(all('503' in error for error in self.errors), self.errors)

    def test_scroll_tracks_last_page_and_space_follows_reversed_axis(self):
        folder = self.fixture.downloads / 'Directory Fixture'
        for page_index in range(2, 9):
            (folder / f'001_{page_index:05}.png').write_bytes(self.fixture.image)
        page, url = self.browser_page()
        page.add_init_script("""localStorage.setItem('jmreader2_set_', JSON.stringify({
            vmode: 'scroll', seamlessScroll: false
        }))""")
        page.goto(url + '/#reader?dir=Directory+Fixture&aid=201&chapter=001')
        is_reader_page_loaded(page)
        viewport = page.locator('#vp')
        track = viewport.locator('.reader-scroll-track')
        expect(track).to_have_css('gap', '0px')
        first, second = track.locator('.spage img').all()[:2]
        first_box = first.bounding_box()
        self.assertAlmostEqual(first_box['y'] + first_box['height'], second.bounding_box()['y'])
        page.keyboard.press('r')
        expect(viewport).to_have_class(re.compile(r'\bhorizontal\b'))
        expect(track).to_have_css('gap', '0px')
        first_box = first.bounding_box()
        second_box = second.bounding_box()
        self.assertAlmostEqual(second_box['x'] + second_box['width'], first_box['x'])
        for _ in range(3):
            page.keyboard.press('r')
        expect(viewport).to_have_class(re.compile(r'\bvertical\b'))
        viewport.evaluate('(el) => { el.scrollTop = el.scrollHeight; }')
        expect(page.locator('#pg-label')).to_have_text('8 / 8')
        viewport.evaluate('(el) => { el.scrollTop = 0; }')
        expect(page.locator('#pg-label')).to_have_text('1 / 8')
        page.keyboard.press('r')
        page.keyboard.press('r')
        expect(page.locator('.folio-reader')).to_have_class(re.compile(r'rot-180'))
        viewport.evaluate('(el) => { el.scrollTop = 1200; }')
        page.keyboard.press('Space')
        page.wait_for_function("document.querySelector('#vp').scrollTop < 1100")
        viewport.evaluate('(el) => { el.scrollTop = 0; }')
        expect(page.locator('#pg-label')).to_have_text('8 / 8')
        self.assertFalse(self.errors, self.errors)

    def test_reader_falls_back_to_an_existing_chapter_and_clears_deleted_shelf_item(self):
        page, url = self.browser_page()
        page.goto(url + '/#reader?dir=Directory+Fixture&aid=201&chapter=099&chapters=001')
        is_reader_page_loaded(page)
        expect(page.locator('#pg-label')).to_have_text('1 / 1')
        page.goto(url + '/#local/201')
        page.locator('#local-read-btn').click()
        is_reader_page_loaded(page)
        page.once('dialog', lambda dialog: dialog.accept())
        page.locator('#btn-del').click()
        expect(page).to_have_url(re.compile(r'#local$'))
        expect(page.get_by_text('Directory Fixture', exact=True)).to_have_count(0)
        self.assertIsNone(self.fixture.library.get_album('201'))
        self.assertFalse(self.errors, self.errors)

    def test_double_click_zooms_without_turning_the_page(self):
        folder = self.fixture.downloads / 'Directory Fixture'
        (folder / '001_00002.png').write_bytes(self.fixture.image)
        page, url = self.browser_page()
        page.goto(url + '/#reader?dir=Directory+Fixture&aid=201&chapter=001')
        is_reader_page_loaded(page)
        viewport = page.locator('#vp')
        box = viewport.bounding_box()
        viewport.dblclick(position={'x': box['width'] * .88, 'y': box['height'] / 2})
        expect(page.locator('#reader-zoom-reset')).to_have_text('200%')
        page.wait_for_timeout(250)
        expect(page.locator('#pg-label')).to_have_text('1 / 2')

    def test_tag_selection_is_accessible_and_preserves_manual_spelling(self):
        self.fixture.library.replace_manual_tags('202', ['MyUpperTag'])
        page, url = self.browser_page()
        page.goto(url + '/#local/202')
        page.get_by_role('button', name='编辑标签').click()
        selected = page.locator('#tag-edit-grid').get_by_role('button', name=re.compile('myuppertag'))
        expect(selected).to_have_attribute('aria-pressed', 'true')
        page.get_by_role('button', name='保存更改').click()
        expect(page.locator('#tag-edit-modal')).to_have_count(0)
        self.assertEqual(self.fixture.library.get_album_tags('202', 'manual'), ['MyUpperTag'])
        self.assertFalse(self.errors, self.errors)

    def test_hybrid_reader_loads_requested_archive_and_directory_chapters(self):
        folder = self.fixture.downloads / 'Directory Fixture'
        archive_path = self.fixture.downloads / 'zip' / '[JM201] Directory Fixture.zip'
        with zipfile.ZipFile(archive_path, 'w') as archive:
            archive.writestr('001_00001.png', self.fixture.image)
            archive.writestr('002_00001.png', self.fixture.image)
        self.fixture.library.upsert_album('201', 'Directory Fixture', str(folder),
                                         zip_path=str(archive_path), image_count=2)
        self.fixture.library.add_chapters_batch('201', [
            {'photo_id': '2011', 'sort': '001', 'local_image_count': 1},
            {'photo_id': '2012', 'sort': '002', 'local_image_count': 1},
        ])
        self.fixture.library.set_download_coverage('201', True, prefers_archive=False)
        page, url = self.browser_page()
        page.goto(url + '/#local/201')
        page.locator('.chapter-entry-card').first.click()
        is_reader_page_loaded(page)
        expect(page.locator('#vp img.reader-single-img')).to_have_attribute('src', re.compile(r'/api/local/dir-image\?'))
        expect(page.locator('#btn-next')).to_be_enabled()
        page.locator('#btn-next').click()
        is_reader_page_loaded(page)
        expect(page).to_have_url(re.compile(r'chapter=002'))
        expect(page.locator('#vp img.reader-single-img')).to_have_attribute('src', re.compile(r'/api/local/zip-image\?'))
        self.assertFalse(self.errors, self.errors)

    def test_range_focus_does_not_block_reader_mode_shortcut(self):
        folder = self.fixture.downloads / 'Directory Fixture'
        (folder / '001_00002.png').write_bytes(self.fixture.image)
        page, url = self.browser_page()
        page.goto(url + '/#reader?dir=Directory+Fixture&aid=201&chapter=001')
        is_reader_page_loaded(page)
        slider = page.locator('#reader-progress')
        slider.focus()
        expect(slider).to_be_focused()
        page.keyboard.press('m')
        expect(page.locator('.folio-reader')).to_have_class(re.compile(r'\bmode-spread\b'))
        expect(slider).not_to_be_focused()
        self.assertFalse(self.errors, self.errors)

    def test_reader_shortcut_help_and_keyboard_only_display_controls(self):
        page, url = self.browser_page()
        page.set_viewport_size({'width': 700, 'height': 560})
        page.goto(url + '/#reader?edition=coast')
        is_reader_page_loaded(page)
        reader = page.locator('.folio-reader')
        counter = page.locator('#pg-label')
        page.keyboard.press('Shift+/')
        settings = page.locator('#settings-popover')
        expect(settings.get_by_role('heading', name='快捷键说明')).to_be_visible()
        expect(settings.get_by_text('上一章', exact=True)).to_be_attached()
        expect(settings.get_by_text('Shift+Delete', exact=True)).to_be_attached()
        page.keyboard.press('PageDown')
        page.wait_for_function("document.querySelector('#settings-popover').scrollTop > 0")
        page.keyboard.press('a')
        expect(settings.locator('#toggle-autohide-btn')).to_have_attribute('aria-pressed', 'false')
        page.keyboard.press('b')
        expect(reader).to_have_attribute('data-canvas', 'oled')
        hairline = settings.locator('#toggle-hairline-btn')
        initial_hairline = hairline.get_attribute('aria-pressed')
        page.keyboard.press('i')
        expect(hairline).not_to_have_attribute('aria-pressed', initial_hairline)
        page.keyboard.press('Escape')
        expect(settings).to_have_count(0)

        page.keyboard.press('End')
        expect(counter).to_have_text('3 / 3')
        page.keyboard.press('Home')
        expect(counter).to_have_text('1 / 3')
        page.keyboard.press('p')
        slider = page.locator('#reader-progress')
        expect(slider).to_be_focused()
        page.keyboard.press('ArrowRight')
        expect(counter).to_have_text('2 / 3')
        page.keyboard.press('ArrowRight')
        expect(counter).to_have_text('3 / 3')
        page.keyboard.press('Escape')
        expect(slider).not_to_be_focused()

        page.set_viewport_size({'width': 1280, 'height': 800})
        for key, mode in [('2', 'spread'), ('3', 'scroll'), ('1', 'page')]:
            page.keyboard.press(key)
            expect(reader).to_have_class(re.compile(r'\bmode-' + mode + r'\b'))
        page.keyboard.press('3')
        page.keyboard.press('Home')
        page.keyboard.press('.')
        expect(counter).to_have_text('2 / 3')
        page.keyboard.press(',')
        expect(counter).to_have_text('1 / 3')
        page.keyboard.press('1')
        for key, label in [('5', '适宽'), ('6', '适高'), ('7', '1:1'), ('4', '适合')]:
            page.keyboard.press(key)
            expect(page.get_by_role('button', name=label, exact=True)).to_have_class(re.compile(r'\bactive\b'))
        page.keyboard.press('z')
        expect(page.locator('#reader-zoom-reset')).to_have_text('200%')
        page.keyboard.press('Shift+s')
        page.wait_for_function("document.querySelector('#vp').scrollTop > 0")
        page.keyboard.press('Shift+r')
        expect(reader).to_have_class(re.compile(r'\brot-270\b'))
        page.keyboard.press('r')
        expect(reader).to_have_class(re.compile(r'\brot-0\b'))
        page.keyboard.press('v')
        page.wait_for_function('document.fullscreenElement !== null')
        page.keyboard.press('v')
        page.wait_for_function('document.fullscreenElement === null')
        self.assertFalse(self.errors, self.errors)

    def test_reader_shortcuts_navigate_chapters_and_run_work_actions(self):
        page, url = self.browser_page()
        config = '**/api/okuma/123/1231/config.json'
        page.route(config, lambda route: route.fulfill(json={'numPages': 0, 'bookmarks': []}))
        page.goto(url + '/#reader?title=123&volume=1231')
        expect(page.get_by_text('画卷未能展开')).to_be_visible()
        page.unroute(config)
        page.keyboard.press('x')
        is_reader_page_loaded(page)
        page.keyboard.press('Shift+ArrowDown')
        expect(page).to_have_url(re.compile('volume=1232'))
        is_reader_page_loaded(page)
        page.keyboard.press('Shift+ArrowUp')
        expect(page).to_have_url(re.compile('volume=1231'))
        is_reader_page_loaded(page)
        with page.expect_request(lambda req: req.method == 'POST' and req.url.endswith('/api/download/photo/1231')):
            page.keyboard.press('l')
        expect(page.locator('#toast')).to_contain_text('已加入下载队列')
        page.keyboard.press('u')
        expect(page.locator('#more-sheet')).to_be_visible()
        page.keyboard.press('Escape')
        expect(page.locator('#more-sheet')).to_have_count(0)
        page.keyboard.press('t')
        expect(page).to_have_url(re.compile(r'#album/123$'))

        page.goto(url + '/#reader?dir=Directory+Fixture&aid=201&chapter=001')
        is_reader_page_loaded(page)
        prompts = []

        def dismiss_delete(dialog):
            prompts.append(dialog.message)
            dialog.dismiss()

        page.once('dialog', dismiss_delete)
        page.keyboard.press('Delete')
        self.assertEqual(prompts, [])
        page.keyboard.press('Shift+Delete')
        self.assertEqual(len(prompts), 1)
        self.assertIn('永久删除', prompts[0])
        self.assertIsNotNone(self.fixture.library.get_album('201'))
        page.keyboard.press('n')
        expect(page).to_have_url(re.compile(r'#reader\?dir=zip%3A202&chapter=001'))
        is_reader_page_loaded(page)
        self.assertFalse(self.errors, self.errors)

    def test_theme_follows_browser_in_library_and_reader(self):
        page, url = self.browser_page()
        root = page.locator('html')
        picker = page.get_by_role('combobox', name='网站主题')
        page.emulate_media(color_scheme='dark')
        page.goto(url)
        expect(root).to_have_attribute('data-theme', 'dark')
        expect(picker).to_have_value('auto')
        expect(picker.locator('option:checked')).to_have_text('跟随浏览器（深色）')

        page.emulate_media(color_scheme='light')
        expect(root).to_have_css('color-scheme', 'light')
        expect(picker.locator('option:checked')).to_have_text('跟随浏览器（浅色）')
        picker.select_option('dark')
        page.reload()
        expect(root).to_have_css('color-scheme', 'dark')
        expect(picker).to_have_value('dark')
        picker.select_option('auto')
        page.locator('.edition-read').click()
        is_reader_page_loaded(page)
        expect(root).to_have_attribute('data-reader-canvas', 'paper')
        page.emulate_media(color_scheme='dark')
        expect(root).to_have_attribute('data-reader-canvas', 'ink')
        page.keyboard.press('Escape')
        expect(picker).to_be_visible()
        expect(root).not_to_have_attribute('data-reader-canvas', re.compile('.+'))

        page.goto(url + '/reader?edition=coast')
        is_reader_page_loaded(page)
        expect(root).to_have_attribute('data-reader-canvas', 'ink')
        page.emulate_media(color_scheme='light')
        expect(root).to_have_css('color-scheme', 'light')
        expect(page.locator('meta[name="theme-color"]')).to_have_attribute('content', '#f2efe9')
        self.assertFalse(self.errors, self.errors)

    def test_browser_normal_flow(self):
        page, url = self.browser_page()
        page.goto(url)
        expect(page.locator('#quick-id')).to_be_visible()
        expect(page.locator('#dash-comic-grid')).to_contain_text('Online Fixture')
        page.goto(url + '/#ranking')
        expect(page.locator('#ranking-comic-grid')).to_contain_text('Online Fixture')
        page.goto(url + '/#search')
        page.locator('#search-q').fill('fixture')
        page.locator('#search-btn').click()
        page.get_by_text('Online Fixture', exact=True).click()
        expect(page.locator('#view-btn')).to_be_visible()
        page.locator('#view-btn').click()
        expect(page).to_have_url(re.compile('#reader.*volume=1231'))
        is_reader_page_loaded(page)
        page.keyboard.press('ArrowRight')
        page.keyboard.press('c')
        page.get_by_role('button', name='第 2 章 · Second').click()
        expect(page).to_have_url(re.compile('volume=1232'))
        is_reader_page_loaded(page)

        page.goto(url + '/#local')
        expect(page.locator('#local-grid')).to_contain_text('Directory Fixture')
        for reader in (
            '#reader?dir=Directory%20Fixture&chapter=001&chapters=001',
            '#reader?dir=zip:202&chapter=001&chapters=001',
        ):
            page.goto(url + '/' + reader)
            is_reader_page_loaded(page)
        page.goto(url + '/#favorites')
        page.locator('#login-username').fill('fixture')
        page.locator('#login-password').fill('fixture')
        page.locator('#login-btn').click()
        expect(page.locator('#fav-content')).to_contain_text('Second Fixture')
        page.locator('#fav-folder').select_option('7')
        expect(page).to_have_url(re.compile('folder_id=7'))
        expect(page.locator('#fav-content')).to_contain_text('Second Fixture')
        self.assertFalse(self.errors, self.errors)

    def test_browser_adds_and_removes_favorites(self):
        self.data('POST', '/api/login', json={'username': 'fixture', 'password': 'fixture'})
        page, url = self.browser_page()
        page.goto(url + '/#album/125')
        favorite = page.locator('#album-favorite')
        expect(favorite).to_have_text('收藏')
        favorite.click()
        expect(favorite).to_have_text('取消收藏')
        page.goto(url + '/#favorites')
        card = page.locator('#fav-content .comic-card[data-id="125"]')
        expect(card).to_be_visible()
        card.hover()
        card.get_by_role('button', name='取消收藏').click()
        expect(card).to_have_count(0)
        expect(page.locator('#fav-content')).to_contain_text('Online Fixture')
        page.goto(url + '/#album/125')
        expect(favorite).to_have_text('收藏')
        self.assertFalse(self.errors, self.errors)

    def test_browser_cancels_superseded_search_and_keeps_latest_results(self):
        page, url = self.browser_page()
        page.goto(url + '/#search')
        page.route('**/api/search?q=slow&**', lambda route: None)
        page.locator('#search-q').fill('slow')
        with page.expect_request(lambda req: 'q=slow&' in req.url):
            page.locator('#search-btn').click()
        with page.expect_event('requestfailed', lambda req: 'q=slow&' in req.url, timeout=3000):
            page.locator('#search-q').fill('fixture')
            page.locator('#search-btn').click()
        expect(page.locator('#search-comic-grid')).to_contain_text('Online Fixture')
        self.assertFalse(self.errors, self.errors)

    def test_random_favorite_skips_corrupt_resume_image_before_leaving(self):
        page, url = self.browser_page()
        page.add_init_script("""
            Math.random = () => 0;
            localStorage.setItem('jmreader2_124', JSON.stringify({photoId:'1242', curPg:1}));
        """)
        source = '/#reader?title=123&volume=1231&source=favorites&folder_id=7'
        page.goto(url + source)
        is_reader_page_loaded(page)
        attempted = []
        page.route('**/api/favorites?*folder_id=7', lambda route: route.fulfill(json={
            'success': True, 'data': {'items': [{'album_id': aid} for aid in ('123', '124', '124', '125')]},
        }))

        def corrupt_resume(route):
            attempted.append(route.request.url)
            route.fulfill(content_type='image/png', body=b'unreadable image')

        page.route('**/api/local/image/124/1242/1', corrupt_resume)
        page.locator('#btn-random').click()
        expect(page).to_have_url(re.compile(r'#reader\?title=125&volume=1251&source=favorites&folder_id=7$'))
        is_reader_page_loaded(page)
        self.assertEqual(len(attempted), 1)
        history = page.evaluate("JSON.parse(localStorage.getItem('inkroom-recent')).map(book => book.id)")
        self.assertNotIn('124', history)
        self.assertFalse(self.errors, self.errors)

    def test_leaving_mobile_reader_cancels_random_selection(self):
        page, url = self.browser_page()
        page.set_viewport_size({'width': 390, 'height': 844})
        page.goto(url + '/#reader?title=123&volume=1231')
        is_reader_page_loaded(page)
        listing = '**/api/ranking/daily?*'
        page.route(listing, lambda route: None)
        page.locator('#btn-more').click()
        random_button = page.locator('#more-sheet [data-action="random"]')
        with page.expect_request(lambda req: '/api/ranking/daily?' in req.url):
            random_button.click()
        expect(random_button).to_be_disabled()
        with page.expect_event('requestfailed', lambda req: '/api/ranking/daily?' in req.url):
            page.goto(url + '/#local')
        expect(page.locator('#local-grid')).to_contain_text('Directory Fixture')
        self.assertFalse(self.errors, self.errors)

    def test_random_local_keeps_current_page_then_opens_repaired_archive(self):
        page, url = self.browser_page()
        source = '/reader?dir=Directory%20Fixture&aid=201&chapter=001'
        (self.fixture.downloads / 'Directory Fixture' / '001_00002.png').write_bytes(self.fixture.image)
        page.goto(url + source)
        is_reader_page_loaded(page)
        page.keyboard.press('ArrowRight')
        expect(page.locator('#pg-label')).to_have_text('2 / 2')
        broken_image = '**/api/local/zip-image?album_id=202&file=*'
        page.route(broken_image, lambda route: route.fulfill(content_type='image/png', body=b'broken'))
        page.locator('#btn-random').click()
        expect(page.locator('#toast')).to_contain_text('没有找到能打开的作品')
        expect(page).to_have_url(url + source)
        expect(page.locator('#pg-label')).to_have_text('2 / 2')
        expect(page.locator('#btn-random')).to_be_enabled()
        page.unroute(broken_image)
        page.locator('#btn-random').click()
        expect(page).to_have_url(re.compile(r'/reader\?dir=zip%3A202&chapter=001'))
        is_reader_page_loaded(page)
        self.assertFalse(self.errors, self.errors)

    def test_browser_cancels_superseded_chapter_and_stays_on_latest_selection(self):
        page, url = self.browser_page()
        page.goto(url + '/#reader?title=123&volume=1231')
        is_reader_page_loaded(page)
        page.route('**/api/okuma/123/1232/config.json', lambda route: None)
        page.keyboard.press('c')
        with page.expect_request(lambda req: '/1232/config.json' in req.url):
            page.get_by_role('button', name='第 2 章 · Second').click()
        page.keyboard.press('c')
        with page.expect_event('requestfailed', lambda req: '/1232/config.json' in req.url, timeout=3000):
            page.get_by_role('button', name='第 1 章 · First').click()
        expect(page).to_have_url(re.compile('volume=1231'))
        is_reader_page_loaded(page)
        self.assertFalse(self.errors, self.errors)

    def test_browser_long_chapter_retries_images_and_releases_offscreen_sources(self):
        page, url = self.browser_page()
        page.add_init_script("localStorage.setItem('jmreader2_set_', JSON.stringify({vmode:'scroll'}))")
        page.route('**/api/okuma/123/1231/config.json', lambda route:
                   route.fulfill(json={'numPages': 160, 'bookmarks': []}))
        zero_attempts = 0
        def serve_test_image(route):
            nonlocal zero_attempts
            if route.request.url.endswith('/0'):
                zero_attempts += 1
                if zero_attempts == 1:
                    route.fulfill(status=503, body='fixture')
                    return
            route.fulfill(body=self.fixture.image, content_type='image/png')
        page.route('**/api/local/image/123/1231/*', serve_test_image)
        page.goto(url + '/#reader?title=123&volume=1231')
        expect(page.locator('.spage[data-pg="0"] .reader-retry')).to_be_visible()
        page.keyboard.press('x')
        page.wait_for_function("document.querySelector('.spage[data-pg=\"0\"] img')?.naturalWidth > 0")
        page.locator('#reader-progress').evaluate("(input) => { input.value = '150'; input.dispatchEvent(new Event('change')); }")
        page.wait_for_function("""Number(document.querySelector('#reader-progress').value) >= 145
            && !document.querySelector('.spage[data-pg="0"] img').hasAttribute('src')""")
        self.assertLessEqual(page.locator('#vp img[src]').count(), 12)
        self.assertEqual(zero_attempts, 2)
        page.goto(url + '/#home')
        expect(page.locator('#quick-id')).to_be_visible()
        self.assertIsNone(page.evaluate('window.__readerScrollObs'))
        expected_http = f'503 {url}/api/local/image/123/1231/0'
        self.assertEqual(self.errors.count(expected_http), 1)
        remaining = [error for error in self.errors if error != expected_http]
        self.assertLessEqual(len(remaining), 1, remaining)
        if remaining:
            self.assertRegex(remaining[0], r'^Failed to load resource: .*status of 503\b')

    def test_edition_and_reader_bookmarks_survive_navigation(self):
        page, url = self.browser_page()
        page.set_viewport_size({'width': 390, 'height': 844})
        page.goto(url)
        page.locator('#edition-next').click()
        expect(page.locator('#edition-index')).to_have_text('02 / 03')
        page.locator('.edition-read').click()
        is_reader_page_loaded(page)
        page.keyboard.press('ArrowRight')
        page.keyboard.press('Escape')
        expect(page.locator('.opening').first).to_contain_text('第 2 页')
        page.reload()
        page.locator('.opening').first.click()
        is_reader_page_loaded(page)
        expect(page.locator('#pg-label')).to_have_text('2 / 3')

        page.goto(url + '/#reader?title=123&volume=1232')
        is_reader_page_loaded(page)
        page.keyboard.press('ArrowRight')
        page.goto(url + '/#home')
        expect(page.locator('.edition-resume h2')).to_have_text('Online Fixture')
        page.locator('.edition-read').click()
        is_reader_page_loaded(page)
        expect(page.locator('#pg-label')).to_have_text('2 / 2')
        expect(page).to_have_url(re.compile('volume=1232'))

        page.goto(url + '/reader?edition=coast')
        is_reader_page_loaded(page)
        expect(page.locator('#pg-label')).to_have_text('2 / 3')
        self.assertFalse(self.errors, self.errors)

    def test_album_opens_requested_chapter_in_partial_archive(self):
        archive = self.fixture.downloads / 'zip' / '[JM123] Online Fixture.zip'
        with zipfile.ZipFile(archive, 'w') as book:
            book.writestr('002_00001.png', self.fixture.image)
        page, url = self.browser_page()
        page.goto(url + '/#album/123')
        page.locator('.chapter-name').nth(1).click()
        expect(page).to_have_url(re.compile('chapter=002'))
        is_reader_page_loaded(page)
        page.keyboard.press('Escape')
        page.locator('.chapter-name').first.click()
        expect(page).to_have_url(re.compile('volume=1231'))
        is_reader_page_loaded(page)
        self.assertFalse(self.errors, self.errors)

    def test_mobile_navigation_and_stale_shelf_request(self):
        page, url = self.browser_page()
        page.set_viewport_size({'width': 360, 'height': 780})
        page.goto(url + '/#downloads')
        page.locator('#nav-hamburger').click()
        stalled = []
        page.route('**/api/local/albums?force=0', lambda route: stalled.append(route))
        with page.expect_request('**/api/local/albums?force=0'):
            page.locator('#nav-links a[href="#local"]').click()
        page.goto(url + '/#search')
        expect(page.locator('#search-q')).to_be_visible()
        stalled[0].fulfill(json={'success': True, 'data': {'albums': []}})
        page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
        expect(page.locator('#search-q')).to_be_visible()
        self.assertEqual(page.evaluate('document.documentElement.scrollWidth'), 360)
        page.locator('#nav-dl-trigger').click()
        expect(page.locator('#drawer-quick-id')).to_be_focused()
        page.keyboard.press('Escape')
        expect(page.locator('#nav-dl-trigger')).to_be_focused()
        self.assertFalse(self.errors, self.errors)

    def test_queue_retry_keeps_export_options_and_exposes_local_result(self):
        page, url = self.browser_page()
        tasks = [{'task_id': 'fixture-retry', 'type': 'album', 'jm_id': '123',
                  'status': 'failed', 'error': 'temporary failure', 'extras': {'export_zip': True}}]
        page.route('**/api/download/list', lambda route: route.fulfill(
            json={'success': True, 'data': {'tasks': tasks, 'active_count': 0}}))
        def enqueue(route):
            self.assertEqual(route.request.post_data_json, {'export_zip': True})
            tasks[0].update(status='completed', error='')
            route.fulfill(json={'success': True, 'data': {'task_id': 'new-task'}})
        page.route('**/api/download/album/123', enqueue)
        page.goto(url + '/#downloads')
        page.get_by_role('button', name='重新入列').click()
        expect(page.locator('#download-content .status-pill')).to_have_text('已完成')
        expect(page.locator('#download-content a')).to_have_attribute('href', '#local/123')
        self.assertFalse(self.errors, self.errors)

    def test_waitress_serves_real_routes_over_loopback(self):
        from threading import Thread
        from urllib.request import urlopen
        from waitress import create_server

        server = create_server(self.fixture.app, host='127.0.0.1', port=0, threads=2,
                               asyncore_loop_timeout=.1)
        worker = Thread(target=server.run, daemon=True)
        worker.start()
        try:
            url = f'http://127.0.0.1:{server.effective_port}'
            for path in ('/', '/api/local/albums', '/api/okuma/123/1231/config.json'):
                with urlopen(url + path, timeout=3) as response:
                    self.assertEqual(response.status, 200)
                    self.assertTrue(response.read())
        finally:
            server.task_dispatcher.shutdown()
            server.close()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(self.errors, self.errors)

    def test_command_palette_searches_local_and_opens_direct_id(self):
        page, url = self.browser_page()
        page.goto(url)
        expect(page.locator('#quick-id')).to_be_visible()
        page.keyboard.press('Control+k')
        palette_input = page.get_by_role('textbox', name='全域指令与检索输入')
        expect(palette_input).to_be_visible()
        palette_input.fill('ZIP Fixture')
        expect(page.locator('.folio-command-palette')).to_contain_text('ZIP Fixture')
        palette_input.fill('JM123')
        expect(page.locator('.folio-command-palette')).to_contain_text('打开作品 JM123 典藏详情')
        page.keyboard.press('Enter')
        expect(page).to_have_url(re.compile(r'#album/123$'))
        expect(page.locator('#view-btn')).to_be_visible()
        self.assertFalse(self.errors, self.errors)

    def test_reader_spread_mode_rtl_and_cover_offset(self):
        page, url = self.browser_page()
        page.goto(url + '/#reader?title=123&volume=1231')
        is_reader_page_loaded(page)
        page.keyboard.press('m')
        expect(page.locator('#toast')).to_contain_text('双页画册模式')
        expect(page.locator('.reader-spread-stage')).to_be_visible()
        page.keyboard.press('o')
        expect(page.locator('#toast')).to_contain_text('已关闭封面单置')
        expect(page.locator('.reader-spread-leaf')).to_have_count(2)
        expect(page.locator('#pg-label')).to_have_text('1-2 / 2')
        page.keyboard.press('d')
        expect(page.locator('#toast')).to_contain_text('日漫右翻')
        self.assertFalse(self.errors, self.errors)

    def test_local_shelf_catalog_view_and_status_filters(self):
        page, url = self.browser_page()
        page.goto(url + '/#local')
        expect(page.locator('#local-grid')).to_contain_text('ZIP Fixture')
        page.locator('[data-density="list"]').click()
        expect(page.locator('.archive-catalog-table')).to_be_visible()
        expect(page.locator('.catalog-item-row')).to_have_count(2)
        page.get_by_role('button', name='未读').click()
        expect(page.locator('.catalog-item-row')).to_have_count(2)
        page.locator('[data-density="normal"]').click()
        expect(page.locator('.folio-grid.density-normal')).to_be_visible()
        self.assertFalse(self.errors, self.errors)

    def test_reader_zoom_and_width_buttons_never_shift_position(self):
        page, url = self.browser_page()
        page.set_viewport_size({'width': 1280, 'height': 800})
        page.goto(url + '/#reader?edition=coast')
        is_reader_page_loaded(page)

        zoom_in = page.locator('#reader-zoom-in')
        zoom_out = page.locator('#reader-zoom-out')
        zoom_reset = page.locator('#reader-zoom-reset')
        expect(zoom_reset).to_have_text('100%')
        before_in = zoom_in.bounding_box()
        before_out = zoom_out.bounding_box()

        zoom_in.click()
        expect(zoom_reset).to_have_text('125%')
        after_in = zoom_in.bounding_box()
        after_out = zoom_out.bounding_box()
        self.assertEqual(round(before_in['x'], 1), round(after_in['x'], 1))
        self.assertEqual(round(before_out['x'], 1), round(after_out['x'], 1))

        # Switch to scroll mode and verify slider + fixed-position width steppers
        page.get_by_role('button', name='卷轴').click()
        width_more = page.locator('#reader-width-more')
        width_less = page.locator('#reader-width-less')
        width_val = page.locator('#reader-width-value')
        expect(width_val).to_have_text('100%')
        w_before_more = width_more.bounding_box()
        w_before_less = width_less.bounding_box()

        width_less.click()
        expect(width_val).to_have_text('90%')
        w_after_more = width_more.bounding_box()
        w_after_less = width_less.bounding_box()
        self.assertEqual(round(w_before_more['x'], 1), round(w_after_more['x'], 1))
        self.assertEqual(round(w_before_less['x'], 1), round(w_after_less['x'], 1))
        self.assertFalse(self.errors, self.errors)

    def test_random_next_local_and_scroll_reset_reveal_image_without_spinner_freeze(self):
        # Give Directory Fixture multiple pages so scroll mode has genuine scroll distance
        for n in range(2, 6):
            (self.fixture.downloads / 'Directory Fixture' / f'001_0000{n}.png').write_bytes(self.fixture.image)
        page, url = self.browser_page()
        page.set_viewport_size({'width': 1280, 'height': 800})
        page.goto(url + '/#reader?dir=Directory%20Fixture&aid=201&chapter=001')
        is_reader_page_loaded(page)
        expect(page.locator('#pg-label')).to_have_text('1 / 5')

        # Random-next from 001:0 -> zip:202 001:0 (predecoded into memory cache before navigate)
        page.locator('#btn-random').click()
        expect(page).to_have_url(re.compile(r'#reader\?dir=zip%3A202&chapter=001'))
        is_reader_page_loaded(page)
        expect(page.locator('.reader-page-spinner')).to_have_count(0)
        expect(page.locator('#vp img.reader-single-img')).to_have_class(re.compile(r'\bis-loaded\b'))
        expect(page.locator('#btn-random')).to_be_enabled()

        # Random-next back to Directory Fixture 001:0 (also cached in browser memory)
        page.locator('#btn-random').click()
        expect(page).to_have_url(re.compile(r'#reader\?dir=Directory(\+|%20)Fixture'))
        is_reader_page_loaded(page)
        expect(page.locator('.reader-page-spinner')).to_have_count(0)
        expect(page.locator('#vp img.reader-single-img')).to_have_class(re.compile(r'\bis-loaded\b'))

        # Switch to scroll mode, jump down to page 5, then random-next -> scrollTop must reset to 0!
        page.get_by_role('button', name='卷轴').click()
        is_reader_page_loaded(page)
        page.locator('#reader-progress').evaluate("(input) => { input.value = '5'; input.dispatchEvent(new Event('change')); }")
        page.wait_for_function("document.querySelector('#vp').scrollTop > 100")
        page.locator('#btn-random').click()
        expect(page).to_have_url(re.compile(r'#reader\?dir=zip%3A202&chapter=001'))
        is_reader_page_loaded(page)
        expect(page.locator('#pg-label')).to_have_text('1 / 1')
        self.assertEqual(page.evaluate("document.querySelector('#vp').scrollTop"), 0)
        self.assertFalse(self.errors, self.errors)

    def test_reader_common_features_comprehensive(self):
        page, url = self.browser_page()
        page.set_viewport_size({'width': 1280, 'height': 800})
        page.goto(url + '/#reader?edition=coast')
        is_reader_page_loaded(page)
        expect(page.locator('#pg-label')).to_have_text('1 / 3')
        expect(page.locator('#btn-prev')).to_be_disabled()
        expect(page.locator('#btn-next')).to_be_enabled()

        # Page turns via keyboard + buttons + scrubber (cached neighbor pages must never freeze)
        page.keyboard.press('ArrowRight')
        expect(page.locator('#pg-label')).to_have_text('2 / 3')
        is_reader_page_loaded(page)
        page.locator('#btn-prev').click()
        expect(page.locator('#pg-label')).to_have_text('1 / 3')
        is_reader_page_loaded(page)
        page.locator('#reader-progress').evaluate("(input) => { input.value = '3'; input.dispatchEvent(new Event('change')); }")
        expect(page.locator('#pg-label')).to_have_text('3 / 3')
        is_reader_page_loaded(page)
        expect(page.locator('#btn-next')).to_be_disabled()

        # Fit modes, keyboard zoom (- / + / 0), and rotation (r)
        page.get_by_role('button', name='适宽').click()
        page.keyboard.press('=')
        expect(page.locator('#reader-zoom-reset')).to_have_text('125%')
        page.keyboard.press('0')
        expect(page.locator('#reader-zoom-reset')).to_have_text('100%')
        page.get_by_role('button', name='适合').click()
        page.keyboard.press('r')
        expect(page.locator('.folio-reader')).to_have_class(re.compile(r'\brot-90\b'))
        for _ in range(3):
            page.keyboard.press('r')
        expect(page.locator('.folio-reader')).to_have_class(re.compile(r'\brot-0\b'))

        # Settings popover closes cleanly on canvas click without flipping page; center tap toggles HUD
        page.locator('#btn-rsettings').click()
        expect(page.locator('#settings-popover')).to_be_visible()
        page.locator('#settings-popover button[data-canvas="oled"]').click()
        expect(page.locator('.folio-reader')).to_have_attribute('data-canvas', 'oled')
        page.mouse.click(200, 400)
        expect(page.locator('#settings-popover')).to_have_count(0)
        expect(page.locator('#pg-label')).to_have_text('3 / 3')
        page.mouse.click(640, 400)
        expect(page.locator('#toolbar')).to_have_class(re.compile(r'\bhidden\b'))
        page.mouse.click(640, 400)
        expect(page.locator('#toolbar')).to_have_class(re.compile(r'\bvisible\b'))

        # Double-page spread mode: landscape pages stay solo, fit & zoom apply cleanly, boundary disables next
        page.locator('#reader-progress').evaluate("(input) => { input.value = '1'; input.dispatchEvent(new Event('change')); }")
        page.keyboard.press('m')
        expect(page.locator('.reader-spread-stage')).to_be_visible()
        is_reader_page_loaded(page)
        expect(page.locator('#pg-label')).to_have_text('1 / 3')
        page.keyboard.press('ArrowRight')
        expect(page.locator('#pg-label')).to_have_text('2 / 3')
        is_reader_page_loaded(page)
        page.keyboard.press('ArrowRight')
        expect(page.locator('#pg-label')).to_have_text('3 / 3')
        is_reader_page_loaded(page)
        expect(page.locator('#btn-next')).to_be_disabled()
        page.get_by_role('button', name='适宽').click()
        page.keyboard.press('=')
        expect(page.locator('#reader-zoom-reset')).to_have_text('125%')
        page.keyboard.press('0')

        # Scroll mode seamless toggle & width slider
        page.keyboard.press('m')
        expect(page.locator('.reader-scroll-track')).to_be_visible()
        is_reader_page_loaded(page)
        expect(page.locator('#vp')).to_have_class(re.compile(r'\bseamless\b'))
        page.keyboard.press('g')
        expect(page.locator('#vp')).not_to_have_class(re.compile(r'\bseamless\b'))
        expect(page.locator('.reader-scroll-track')).to_have_css('gap', '14px')
        page.reload()
        expect(page.locator('.reader-scroll-track')).to_have_css('gap', '14px')
        page.keyboard.press('g')
        expect(page.locator('#vp')).to_have_class(re.compile(r'\bseamless\b'))

        # Exit back to home cleanly
        page.keyboard.press('Escape')
        expect(page.locator('#quick-id')).to_be_visible()
        self.assertFalse(self.errors, self.errors)

    def test_reader_spread_leaf_retries_on_transient_error(self):
        page, url = self.browser_page()
        page.set_viewport_size({'width': 1280, 'height': 800})
        page.add_init_script("localStorage.setItem('jmreader2_set_', JSON.stringify({vmode:'spread', coverOffset:false}))")
        attempts = 0

        def fail_once(route):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                route.fulfill(status=503, body='transient')
                return
            route.fulfill(body=self.fixture.image, content_type='image/png')

        page.route('**/api/local/image/123/1231/1', fail_once)
        page.goto(url + '/#reader?title=123&volume=1231')
        expect(page.locator('.reader-spread-leaf .reader-retry')).to_be_visible()
        page.locator('.reader-spread-leaf .reader-retry').click()
        expect(page.locator('.reader-spread-leaf .reader-retry')).to_have_count(0)
        page.wait_for_function("Array.from(document.querySelectorAll('.reader-spread-leaf img')).every(i => i.complete && i.naturalWidth > 0 && Number(getComputedStyle(i).opacity) > 0.5)")
        self.assertEqual(attempts, 2)
        expected_http = f'503 {url}/api/local/image/123/1231/1'
        self.assertEqual(self.errors.count(expected_http), 1)
        remaining = [e for e in self.errors if e != expected_http]
        self.assertLessEqual(len(remaining), 1, remaining)
        if remaining:
            self.assertRegex(remaining[0], r'^Failed to load resource: .*status of 503\b')

    def test_reader_hud_smart_auto_hide_hotzone_scroll_and_toggle(self):
        for n in range(2, 6):
            (self.fixture.downloads / 'Directory Fixture' / f'001_0000{n}.png').write_bytes(self.fixture.image)
        page, url = self.browser_page()
        page.set_viewport_size({'width': 1280, 'height': 800})
        page.goto(url + '/#reader?dir=Directory%20Fixture&aid=201&chapter=001')
        is_reader_page_loaded(page)

        reader = page.locator('.folio-reader')
        toolbar = page.locator('#toolbar')
        bottombar = page.locator('#bottombar')
        expect(toolbar).to_have_class(re.compile(r'\bvisible\b'))

        # 1. Idle auto-hide hides both HUD and OS cursor after opening without clicking center
        expect(toolbar).to_have_class(re.compile(r'\bhidden\b'), timeout=4500)
        expect(bottombar).to_have_class(re.compile(r'\bhidden\b'))
        expect(reader).to_have_class(re.compile(r'\bcursor-hidden\b'), timeout=3500)
        expect(page.locator('#vp')).to_have_css('cursor', 'none')

        # 2. Moving cursor in the middle of canvas restores cursor immediately, but must NOT wake HUD
        page.mouse.move(640, 400)
        expect(reader).not_to_have_class(re.compile(r'\bcursor-hidden\b'))
        expect(page.locator('#vp')).not_to_have_css('cursor', 'none')
        page.mouse.move(580, 360)
        expect(toolbar).to_have_class(re.compile(r'\bhidden\b'))

        # 3. Moving cursor into top edge hotzone wakes HUD; leaving hotzone hides it again
        page.mouse.move(640, 24)
        expect(toolbar).to_have_class(re.compile(r'\bvisible\b'))
        page.mouse.move(640, 400)
        expect(toolbar).to_have_class(re.compile(r'\bhidden\b'), timeout=3000)

        # 4. Moving cursor into bottom edge hotzone wakes HUD; switching to scroll and scrolling down hides HUD immediately
        page.mouse.move(640, 770)
        expect(bottombar).to_have_class(re.compile(r'\bvisible\b'))
        page.get_by_role('button', name='卷轴').click()
        is_reader_page_loaded(page)
        page.mouse.move(640, 400)
        # Wait past programmatic scroll guard (~260ms), then user wheel scroll down
        page.wait_for_timeout(320)
        page.mouse.wheel(0, 240)
        expect(toolbar).to_have_class(re.compile(r'\bhidden\b'), timeout=1000)

        # 5. Turning off auto-hide in settings locks HUD permanently visible & persists
        page.mouse.move(640, 24)
        expect(toolbar).to_have_class(re.compile(r'\bvisible\b'))
        page.locator('#btn-rsettings').click()
        autohide_btn = page.locator('#toggle-autohide-btn')
        expect(autohide_btn).to_have_attribute('aria-pressed', 'true')
        autohide_btn.click()
        expect(autohide_btn).to_have_attribute('aria-pressed', 'false')
        page.mouse.click(200, 400)  # closes popover
        page.mouse.wheel(0, 240)
        expect(toolbar).to_have_class(re.compile(r'\bvisible\b'))
        saved = page.evaluate("JSON.parse(localStorage.getItem('jmreader2_set_')).autoHideHud")
        self.assertIs(saved, False)
        self.assertFalse(self.errors, self.errors)

    def test_search_cover_stays_visible_after_detail_return(self):
        page, url = self.browser_page()
        page.goto(url + '/#search?q=fixture')
        card = page.locator('#search-comic-grid .folio-volume[data-id="123"]')
        img = card.locator('img.folio-cover-img')
        placeholder = card.locator('.folio-cover-placeholder')

        expect(img).to_have_class(re.compile(r'\bloaded\b'))
        expect(placeholder).to_have_class(re.compile(r'\bhidden\b'))

        card.click()
        expect(page.locator('#view-btn')).to_be_visible()
        expect(page.locator('.monograph-cover-frame img')).to_be_visible()
        page.wait_for_function("""() => {
            const detailImg = document.querySelector('.monograph-cover-frame img');
            return Boolean(detailImg && detailImg.complete && detailImg.naturalWidth > 0);
        }""")

        # Return via in-app button
        page.get_by_role('button', name='返回列表').click()
        expect(card).to_be_visible()
        expect(img).to_have_class(re.compile(r'\bloaded\b'))
        expect(placeholder).to_have_class(re.compile(r'\bhidden\b'))
        expect(img).to_have_css('opacity', '1')

        # Enter detail again and return via browser back
        card.click()
        expect(page.locator('#view-btn')).to_be_visible()
        page.go_back()
        expect(card).to_be_visible()
        expect(img).to_have_class(re.compile(r'\bloaded\b'))
        expect(placeholder).to_have_class(re.compile(r'\bhidden\b'))
        expect(img).to_have_css('opacity', '1')
        self.assertFalse(self.errors, self.errors)
