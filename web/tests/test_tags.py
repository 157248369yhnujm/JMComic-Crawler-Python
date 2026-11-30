"""Offline tag migration, projection and API regressions using isolated databases."""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WEB))
sys.path.insert(0, str(WEB.parent / 'src'))
from db import LibraryDB
from tag_manager import normalize_tag
from flask import Flask
from routes.api_local import local_bp


class TagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / 'library.db')
        self.db = LibraryDB(self.path)
        for aid in ('1', '2', '3'):
            self.db.upsert_album(aid, 'Book ' + aid, '')
        self.app = Flask(__name__)
        self.app.config['library_db'] = self.db
        self.app.register_blueprint(local_bp)
        self.client = self.app.test_client()

    def tearDown(self):
        self.db._get_conn().close()
        self.tmp.cleanup()

    def test_normalize_and_keep_unknown_names(self):
        for value in [' Full  Color ', 'ＦＵＬＬ ＣＯＬＯＲ', '#全彩', '全\u200b彩', 'カラー']:
            self.assertEqual(normalize_tag(value)[:2], ('全彩', 'theme'))
        self.assertEqual(normalize_tag('校園')[:2], ('校园', 'theme'))
        self.assertEqual(normalize_tag('作者: Alice')[:2], ('作者：Alice', 'author'))
        self.assertEqual(normalize_tag('某某漢化組')[1], 'group')
        self.assertEqual(normalize_tag('author custom tag')[1:], ('other', False))
        for value in ['unknown', '???', 'https://example.test', '']:
            self.assertTrue(normalize_tag(value)[2])

    def test_projection_deduplicates_counts_by_album_without_changing_raw(self):
        raw = [' Full Color ', '全彩', 'カラー', '???', '', '自定义甲']
        self.db.set_album_tags('1', raw)
        self.db.set_album_tags('2', ['彩色'])
        albums, tags = self.db.tag_snapshot()
        color = next(t for t in tags if t['name'] == '全彩')
        self.assertEqual(color['count'], 2)
        self.assertEqual(albums['1']['tags'], ['全彩', '自定义甲'])
        self.assertIn('???', albums['1']['tag_search'])
        self.assertEqual(set(raw), {r['tag_name'] for r in self.db.album_tag_info('1')['raw_tags']})
        self.assertEqual(len(self.db._get_conn().execute('SELECT * FROM album_tags WHERE album_id="1"').fetchall()), len(raw))

    def test_site_sync_manual_overlap_and_history(self):
        self.db.set_album_tags('1', ['全彩', 'old'])
        self.db.replace_manual_tags('1', ['全彩'])
        self.db.set_album_tags('1', ['new'])
        self.assertEqual(set(self.db.get_album_tags('1')), {'全彩', 'new'})
        self.assertEqual(self.db.get_album_tags('1', 'manual'), ['全彩'])
        self.db.replace_manual_tags('1', [])
        history = self.db.album_tag_info('1')['raw_tags']
        self.assertIn({'tag_name': 'old', 'source': 'site'}, history)
        self.assertIn({'tag_name': '全彩', 'source': 'manual'}, history)

    def test_rename_merge_hide_reset_keeps_aliases_and_unique_counts(self):
        self.db.set_album_tags('1', ['Full Color', '校园'])
        self.db.set_album_tags('2', ['彩色'])
        self.db.update_tag_rule({'action': 'rename', 'name': '全彩', 'target': '彩色作品'})
        self.db.update_tag_rule({'action': 'merge', 'name': '校园', 'target': '彩色作品'})
        self.db.update_tag_rule({'action': 'update', 'name': '彩色作品', 'category': 'type', 'hidden': True})
        albums, tags = self.db.tag_snapshot()
        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0]['count'], 2)
        self.assertEqual(tags[0]['category'], 'type')
        self.assertEqual(albums['1']['tags'], [])
        self.assertTrue({'校园', '全彩', 'Full Color', '彩色作品'} <= set(albums['1']['tag_search']))
        self.db.update_tag_rule({'action': 'reset', 'name': '彩色作品'})
        self.assertEqual(set(self.db.get_album_tags('1')), {'全彩', '校园'})
        self.assertEqual(len(self.db.album_tag_info('1')['raw_tags']), 2)

    def test_batch_exclusions_survive_sync_and_explicit_add_restores(self):
        self.db.set_album_tags('1', ['Full Color', '全彩', '自定义'])
        self.db.remove_tag_batch(['1'], ['全彩'])
        self.assertEqual(self.db.get_album_tags('1'), ['自定义'])
        self.db.set_album_tags('1', ['Full Color', '全彩', '自定义'])
        self.assertEqual(self.db.get_album_tags('1'), ['自定义'])
        self.db.add_tag_batch(['1'], ['全彩'])
        self.assertEqual(set(self.db.get_album_tags('1')), {'全彩', '自定义'})
        self.assertEqual(len(self.db.album_tag_info('1')['raw_tags']), 4)

    def test_invalid_rules_are_atomic_and_do_not_break_transaction(self):
        self.db.set_album_tags('1', ['校园', '全彩'])
        self.db.update_tag_rule({'action': 'merge', 'name': '全彩', 'target': '校园'})
        for body in [
            {'action': 'merge', 'name': '校园', 'target': '全彩'},
            {'action': 'rename', 'name': '校园', 'target': '校園'},
            {'action': 'update', 'name': '校园', 'category': 'bad'},
            {'action': 'update', 'name': '校园', 'hidden': 'false'},
            {'action': 'rename', 'name': '校园', 'target': ''},
        ]:
            with self.assertRaises(ValueError):
                self.db.update_tag_rule(body)
        self.db.update_tag_rule({'action': 'update', 'name': '校园', 'hidden': True})
        self.assertEqual(self.db.get_album_tags('1'), [])

    def test_cached_metadata_backfill_and_partial_updates(self):
        self.db.set_album_cache('1', {'authors':['旧作者'], 'groups':['旧汉化组']})
        self.db.set_album_cache('2', {'authors':123})
        self.db._get_conn().execute("DELETE FROM tag_migrations WHERE name='cached_metadata_v1'")
        self.db._get_conn().close()
        self.db = LibraryDB(self.path)
        self.assertEqual(set(self.db.get_album_tags('1')), {'作者：旧作者', '汉化组：旧汉化组'})
        self.db.set_album_metadata('1', {'authors':['新作者']})
        self.assertEqual(set(self.db.get_album_tags('1')), {'作者：新作者', '汉化组：旧汉化组'})
        self.assertIn({'tag_name':'作者：旧作者', 'source':'meta:authors'}, self.db.album_tag_info('1')['raw_tags'])
        self.db._get_conn().close()
        self.db = LibraryDB(self.path)
        self.assertIn('作者：新作者', self.db.get_album_tags('1'))

    def test_new_raw_synonyms_follow_renamed_display_spelling(self):
        self.db.set_album_tags('1', ['全彩'])
        self.db.update_tag_rule({'action':'rename', 'name':'全彩', 'target':'Art Book'})
        self.db.set_album_tags('2', ['art book', 'ＡＲＴ ＢＯＯＫ'])
        self.assertEqual(self.db.get_album_tags('2'), ['Art Book'])
        self.assertEqual(self.db.tag_catalog()['tags'][0]['count'], 2)

    def test_rename_cannot_overwrite_an_existing_alias_rule(self):
        self.db.set_album_tags('1', ['全彩', '校园'])
        self.db.update_tag_rule({'action': 'rename', 'name': '全彩', 'target': '彩色作品'})
        with self.assertRaises(ValueError):
            self.db.update_tag_rule({'action': 'rename', 'name': '校园', 'target': '全彩'})
        self.assertEqual(set(self.db.get_album_tags('1')), {'彩色作品', '校园'})

    def test_metadata_categories_do_not_merge_with_theme(self):
        self.db.set_album_tags('1', ['校园'])
        self.db.set_album_metadata('1', {'authors': ['校园'], 'works': ['故事'], 'actors': ['某角色'], 'groups': ['测试组']})
        details = self.db.album_tag_info('1')['tag_details']
        self.assertEqual({t['category'] for t in details}, {'theme', 'author', 'work', 'character', 'group'})

    def test_api_validation_and_index_fields(self):
        self.db.set_album_tags('1', ['カラー'])
        for body in [{}, False, {'tags': 'oops'}, {'tags': [None]}, {'tags': ['x'*201]}, ['oops']]:
            self.assertEqual(self.client.post('/api/local/albums/1/tags', json=body).status_code, 400)
        self.assertEqual(self.client.post('/api/local/tags', json={'action':'update', 'name':'全彩', 'hidden':'yes'}).status_code, 400)
        result = self.client.get('/api/local/albums').json['data']['albums']
        album = next(a for a in result if a['album_id'] == '1')
        self.assertEqual(album['tags'], ['全彩'])
        self.assertIn('カラー', album['tag_search'])
        self.assertEqual(album['album_title'], 'Book 1')
        self.assertIn('chapters', album)
        data = self.client.get('/api/local/albums/1/tags').json['data']
        self.assertEqual(data['manual_tags'], [])
        self.assertEqual(data['raw_tags'], [{'source':'site', 'tag_name':'カラー'}])

    def test_legacy_schema_migrates_idempotently(self):
        self.db._get_conn().executescript('''
            DROP TABLE album_tags;
            CREATE TABLE album_tags (album_id TEXT, tag_name TEXT, source TEXT DEFAULT 'manual', PRIMARY KEY(album_id, tag_name));
            INSERT INTO album_tags VALUES ('1', ' Full Color ', 'site');
        ''')
        self.db._get_conn().close()
        self.db = LibraryDB(self.path)
        self.assertEqual(self.db.get_album_tags('1'), ['全彩'])
        self.db.replace_manual_tags('1', [' Full Color '])
        self.db.set_album_tags('1', [])
        self.assertEqual(self.db.get_album_tags('1'), ['全彩'])
        self.db._get_conn().close()
        self.db = LibraryDB(self.path)
        self.assertEqual(len(self.db.album_tag_info('1')['raw_tags']), 2)

    def test_rules_persist_and_album_deletion_cascades(self):
        self.db.set_album_tags('1', ['全彩'])
        self.db.update_tag_rule({'action':'rename', 'name':'全彩', 'target':'插画'})
        self.db._get_conn().close()
        self.db = LibraryDB(self.path)
        self.assertEqual(self.db.get_album_tags('1'), ['插画'])
        self.db.remove_tag_batch(['1'], ['插画'])
        self.db.delete_album('1')
        self.assertEqual(self.db._get_conn().execute('SELECT COUNT(*) FROM tag_originals').fetchone()[0], 0)
        self.assertEqual(self.db._get_conn().execute('SELECT COUNT(*) FROM tag_exclusions').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
