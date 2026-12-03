from test_jmcomic import *

from jmcomic.jm_deduplicate import SimilarAlbum, SimilarAlbumDeduplicator

D = SimilarAlbumDeduplicator


def new_album(aid, name, tags=None, pub_date='', update_date=''):
    return SimilarAlbum(aid, name, tags or [], pub_date, update_date)


class Test_NormalizeAndSplit(unittest.TestCase):
    """文本标准化与核心标题/序号段拆分"""

    def test_normalize_simplified_and_punct(self):
        # 繁转简、去空格、去特殊标点
        self.assertEqual(
            D.normalize_text('監禁少女！(上) 高清版'),
            '监禁少女上高清版',
        )

    def test_split_range_seq(self):
        self.assertEqual(
            D.split_core_seq('[漢化] 監禁少女 1-6'),
            ('监禁少女', '1-6'),
        )

    def test_split_range_seq_fullwidth(self):
        # 全角波浪线区间
        self.assertEqual(
            D.split_core_seq('[中文] 監禁少女 1～12 [無修正]'),
            ('监禁少女', '1～12'),
        )

    def test_split_chapter_seq(self):
        self.assertEqual(
            D.split_core_seq('[漢化] 監禁少女 第2話'),
            ('监禁少女', '第2话'),
        )

    def test_split_en_seq(self):
        self.assertEqual(
            D.split_core_seq('My Hero Academia vol.3'),
            ('myheroacademia', 'vol.3'),
        )

    def test_split_pure_number(self):
        self.assertEqual(
            D.split_core_seq('[漢化] 監禁少女 3'),
            ('监禁少女', '3'),
        )

    def test_split_orig_name(self):
        # 项目文档示例标题：括号内为修饰标签，主体末尾 #2 为序号
        # （非括号 token 全部并入主体，因此 '繞道#2 よりみち#2' 中仅末尾 #2 被剥离）
        self.assertEqual(
            D.split_core_seq('繞道#2 [暴碧漢化組] [えーすけ（123）] よりみち#2 '
                             '(COMIC 快樂天 2024年1月號) [中國翻譯] [DL版]'),
            ('绕道2よりみち', '#2'),
        )

    def test_kana_kept(self):
        # 日文假名是标题的一部分，标准化时不能剔除
        self.assertEqual(
            D.split_core_seq('よりみち#2'),
            ('よりみち', '#2'),
        )

    def test_title_only_seq_kept(self):
        # 整个标题都是序号时不做剥离，防止误归为一组
        self.assertEqual(
            D.split_core_seq('1-6'),
            ('1-6', ''),
        )

    def test_modifier_stripped_before_seq(self):
        # 修饰词在序号之后，先剔除修饰词再剥离序号
        self.assertEqual(
            D.split_core_seq('監禁少女 1-6 合集'),
            ('监禁少女', '1-6'),
        )


class Test_Dedup(unittest.TestCase):
    """分组判定与择优规则"""

    def test_group_by_core(self):
        # 核心标题一致、序号不同 → 同组；核心不同 → 不同组
        a1 = new_album('1001', '[漢化] 監禁少女 1-6')
        a2 = new_album('1002', '[漢化] 監禁少女')
        a3 = new_album('1003', '[漢化] 監禁少年')
        groups = D.group_by_core([a1, a2, a3])
        self.assertEqual(len(groups), 2)
        self.assertEqual({m.album_id for m in groups['监禁少女']}, {'1001', '1002'})
        self.assertEqual([m.album_id for m in groups['监禁少年']], ['1003'])

    def test_unnumbered_edition_cannot_replace_a_range(self):
        # 无明确章节标记的版本无法证明覆盖 1–6。
        a1 = new_album('1001', '[漢化] 監禁少女 1-6')
        a2 = new_album('1002', '[漢化] 監禁少女')
        skipped = D.dedup([a1, a2])
        self.assertEqual(skipped, [])

    def test_compilation_wins(self):
        # 存在合集/总集篇版本：仅下载合集，跳过所有分卷
        comp = new_album('2001', '[漢化] 監禁少女 合集')
        pack = new_album('2002', '[漢化] 監禁少女 1-6')
        single = new_album('2003', '[漢化] 監禁少女 第1話')
        skipped = D.dedup([comp, pack, single])
        self.assertEqual({s.album_id for s in skipped}, {'2002', '2003'})

    def test_compilation_by_tags(self):
        comp = new_album('2001', '監禁少女', tags=['合集'])
        single = new_album('2002', '監禁少女')
        skipped = D.dedup([comp, single])
        self.assertEqual(skipped[0].album_id, '2002')

    def test_cn_translation_preferred_over_date(self):
        # 中译标签优先于上传时间
        older_cn = new_album('3001', '監禁少女', pub_date='2020-01-01', tags=['漢化'])
        newer_raw = new_album('3002', '監禁少女', pub_date='2024-06-01', tags=['日文'])
        skipped = D.dedup([older_cn, newer_raw])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0].album_id, '3002')

    def test_newest_date_wins_without_cn(self):
        old = new_album('4001', '監禁少女', pub_date='2020-01-01', tags=['無修正'])
        new = new_album('4002', '監禁少女', pub_date='2024-06-01', tags=['無修正'])
        skipped = D.dedup([old, new])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0].album_id, '4001')

    def test_update_date_fallback(self):
        # pub_date 相同时回退比较 update_date
        a1 = new_album('5001', '監禁少女', pub_date='2020-01-01', update_date='2024-01-01')
        a2 = new_album('5002', '監禁少女', pub_date='2020-01-01', update_date='2023-01-01')
        skipped = D.dedup([a1, a2])
        self.assertEqual(skipped[0].album_id, '5002')

    def test_all_range_group_keep_newest(self):
        # 组内全部为区间分卷：仅保留最新一份
        old = new_album('6001', '監禁少女 1-6', pub_date='2020-01-01')
        new = new_album('6002', '監禁少女 1-12', pub_date='2024-06-01')
        skipped = D.dedup([old, new])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0].album_id, '6001')

    def test_chapters_all_kept(self):
        # 已有第 1–3 话，仍要保留覆盖第 4–6 话的版本。
        c1 = new_album('7001', '監禁少女 第1話')
        c2 = new_album('7002', '監禁少女 第2話')
        c3 = new_album('7003', '監禁少女 第3話')
        pack = new_album('7004', '監禁少女 1-6')
        skipped = D.dedup([c1, c2, c3, pack])
        self.assertEqual(skipped, [])

    def test_unknown_date_keep_first(self):
        # api impl 下日期恒为 '0'（构造时为空），无中译标签时按输入顺序保留
        a1 = new_album('8001', '監禁少女')
        a2 = new_album('8002', '監禁少女')
        skipped = D.dedup([a1, a2])
        self.assertEqual(skipped[0].album_id, '8002')

    def test_different_core_not_grouped(self):
        a1 = new_album('9001', '監禁少女')
        a2 = new_album('9002', '監禁少年')
        self.assertEqual(D.dedup([a1, a2]), [])

    def test_single_album_no_skip(self):
        self.assertEqual(D.dedup([new_album('10001', '監禁少女')]), [])

    def test_skip_info_contains_reason(self):
        comp = new_album('2001', '監禁少女 合集')
        pack = new_album('2002', '監禁少女 1-6')
        skipped = D.dedup([comp, pack])
        self.assertEqual(len(skipped), 1)
        self.assertIn('合集', skipped[0].reason)

    def test_cn_exact_tag(self):
        # cn/chn 仅当标签完全相等时视为中文翻译，避免误伤普通英文
        self.assertTrue(D.is_cn_translated(new_album('1', 'xxx', tags=['cn'])))
        self.assertTrue(D.is_cn_translated(new_album('2', 'xxx', tags=['chn'])))
        self.assertFalse(D.is_cn_translated(new_album('3', 'xxx', tags=['cool'])))


class TestPublisherEditions(unittest.TestCase):
    def test_translated_title_with_one_missing_character(self):
        raw = new_album('1', '[海岸社 (青木)] 在海边图书馆借住一晚的旅人 第３话')
        translated = new_album('2', '[夕阳汉化] [海岸社 (青木)] 在海边图书馆住一晚的旅人 第3話')
        self.assertEqual([s.album_id for s in D.dedup([raw, translated])], ['1'])
        raw.name = raw.name.replace('第３话', '[Ch.03]')
        self.assertEqual([s.album_id for s in D.dedup([raw, translated])], ['1'])

    def test_fuzzy_requires_confirmed_creator_and_same_part(self):
        a = '在海边图书馆借住一晚的旅人'
        b = '在海边图书馆住一晚的旅人'
        for left, right in [
            (a, b), ('[共同翻译组] ' + a, '[共同翻译组] ' + b),
            (a + ' [第七日]', b + ' [第八日]'),
            (a + ' 第2话', b + ' 第3话'), (a + ' [Vol.2]', a + ' [Vol.3]'), (a + '2.1', b + '2.01'),
            (a + ' 前编', a + ' 后编'), (a + '（其一）', a + '（其二）'),
            (a + ' 番外', a), (a + ' [見本]', a), (a + '续', a),
            ('[社 (甲)] ' + a, '[社 (乙)] ' + a),
            ('[海湾] [远行]', '[白帆] [归航]'),
        ]:
            with self.subTest(left=left, right=right):
                # First two cases lack authors. Others have creator evidence in title or metadata.
                x, y = new_album('1', left), new_album('2', right)
                if left not in (a, '[共同翻译组] ' + a) and not left.startswith('['):
                    x.authors = y.authors = ['青木']
                self.assertEqual(D.dedup([x, y]), [])

    def test_bare_credit_must_match_an_independently_known_author(self):
        x = SimilarAlbum('1', '[青木] 在海边图书馆借住一晚的旅人')
        y = SimilarAlbum('2', '[其他发布组] 在海边图书馆住一晚的旅人', authors='青木')
        self.assertEqual(len(D.dedup([x, y])), 1)
        y.authors = ['赤木']
        self.assertEqual(D.dedup([x, y]), [])

    def test_known_different_authors_veto_identical_names(self):
        self.assertEqual(D.dedup([SimilarAlbum('1', '春日特刊', authors='甲'),
                                  SimilarAlbum('2', '春日特刊', authors='乙')]), [])

    def test_similar_titles_do_not_form_a_transitive_chain(self):
        books = [SimilarAlbum(str(i), name, authors='甲') for i, name in enumerate([
            '漫长旅途之中记忆中的海边图书馆', '漫长旅途之中回忆中的海边图书馆',
            '漫长旅途之中回忆中的湖边图书馆'])]
        self.assertEqual([s.album_id for s in D.dedup(books)], ['1'])

    def test_disjoint_ranges_and_subchapters(self):
        for a,b in [('1-4','5'), ('1-4','5-8'), ('2-1','2-2'), ('第1卷','第2卷')]:
            self.assertEqual(D.dedup([new_album('1','海风'+a), new_album('2','海风'+b)]), [])



class TestBatchCallbackCompatibility(unittest.IsolatedAsyncioTestCase):
    async def test_sync_and_async_callbacks_receive_only_retained_editions(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock, Mock, patch

        editions = {
            aid: SimpleNamespace(id=aid, name=name, tags=tags)
            for aid, name, tags in [('10', 'Fixture Album', []), ('20', 'Fixture Album', ['中文']),
                                    ('30', 'Other Fixture', [])]
        }

        for is_async in (False, True):
            with self.subTest(is_async=is_async):
                option = JmOption.default()
                option.download.deduplicate = True
                source = Mock()
                source.get_album_detail.side_effect = editions.__getitem__
                callback = Mock()

                def downloader(_option):
                    instance = MagicMock()
                    instance.__enter__.return_value = instance
                    instance.__aenter__.return_value = instance
                    detail = Mock()
                    def download(aid):
                        detail.id = aid
                        return detail
                    instance.download_album = AsyncMock(side_effect=download) if is_async else download
                    instance.manifest_dict = {detail: DownloadManifest()}
                    return instance

                args = (['30', '10', '20'], option, downloader, callback)
                with patch.object(option, 'build_jm_client', return_value=source):
                    result = await download_album_async(*args) if is_async else download_album(*args)
                self.assertEqual(result.failed, {})
                self.assertEqual([entry.detail.id for entry in result], ['30', '20'])
                self.assertCountEqual([call.args for call in callback.call_args_list], list(result))


if __name__ == '__main__':
    unittest.main()
