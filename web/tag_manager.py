"""Non-destructive tag projection. Unknown terms stay available for manual curation."""
import re
import unicodedata
from collections import defaultdict

CATEGORIES = {'theme': '题材', 'type': '作品类型', 'author': '作者',
              'group': '汉化组', 'language': '语言', 'work': '原作',
              'character': '角色', 'other': '其他 / 自定义'}

# Intentionally conservative: no fuzzy matching of names or ambiguous terms.
_GROUPS = {
    '全彩': ('theme', ['彩色', 'full color', 'full colour', 'fullcolor', 'カラー', '彩漫']),
    '黑白': ('theme', ['black and white', 'monochrome']),
    '校园': ('theme', ['校園', 'school life', '学園', '學園']),
    '恋爱': ('theme', ['戀愛', 'romance', '恋愛']),
    '奇幻': ('theme', ['fantasy', 'ファンタジー']),
    '科幻': ('theme', ['sci-fi', 'science fiction', 'sf']),
    '日常': ('theme', ['slice of life']),
    '冒险': ('theme', ['冒險', 'adventure']),
    '搞笑': ('theme', ['comedy', 'コメディ']),
    '同人志': ('type', ['同人', 'doujinshi', 'doujin', '同人誌']),
    '单行本': ('type', ['單行本', 'tankoubon', '単行本']),
    '短篇': ('type', ['短編', '短编', 'one-shot', 'oneshot']),
    '合集': ('type', ['anthology', '合輯']),
    '连载': ('type', ['連載', 'serial']),
    '中文': ('language', ['chinese', '中国語', '中國語', '汉化', '漢化', '中文翻译', '中文翻譯']),
    '简体中文': ('language', ['簡體中文', '简中', '簡中', 'simplified chinese']),
    '繁体中文': ('language', ['繁體中文', '繁中', 'traditional chinese']),
    '日文': ('language', ['日语', '日語', '日本語', 'japanese']),
    '英文': ('language', ['英语', '英語', 'english']),
    '韩文': ('language', ['韓文', '韩语', '韓語', 'korean', '한국어']),
}

def clean_text(value):
    text = unicodedata.normalize('NFKC', value)
    text = ''.join(c for c in text if unicodedata.category(c) != 'Cf')
    text = re.sub(r'\s+', ' ', text).strip()
    return text.strip('#＃').strip()

ALIASES = {clean_text(alias).casefold(): (name, category)
           for name, (category, aliases) in _GROUPS.items() for alias in [name, *aliases]}
PREFIXES = {'作者': 'author', 'author': 'author', 'artist': 'author',
            '汉化组': 'group', '漢化組': 'group', '翻译组': 'group', '翻譯組': 'group',
            '类型': 'type', '類型': 'type', '作品類型': 'type', '題材': 'theme', '語言': 'language',
            **{label: category for category, label in CATEGORIES.items() if category != 'other'}}
NOISE = {'', '-', '--', '?', '??', '???', '无', '無', '未知', '暂无', '暫無', '未分类', '未分類', 'null', 'none', 'n/a', 'unknown', 'test', '测试', '測試'}

def normalize_tag(raw):
    name = clean_text(raw)
    category = 'other'
    prefix = re.match(r'^([^:：]+)[:：]\s*(.+)$', name)
    if prefix and prefix[1].casefold() in PREFIXES:
        category = PREFIXES[prefix[1].casefold()]
        # Namespace names to avoid merging an author with an identically named theme.
        name = CATEGORIES[category] + '：' + clean_text(prefix[2])
    elif name.casefold() in ALIASES:
        name, category = ALIASES[name.casefold()]
    elif re.search(r'(汉化组|漢化組|汉化組|翻译组|翻譯組)$', name):
        category = 'group'
    else:
        name = name.casefold()
    hidden = (name.casefold() in NOISE or not any(c.isalnum() for c in name)
              or bool(re.match(r'https?://|www\.', name, re.I)))
    return name or '（空标签）', category, hidden


def validate_tags(value, field='tags'):
    if not isinstance(value, list) or len(value) > 5000:
        raise ValueError(f'{field} 必须是标签数组（最多 5000 项）')
    if any(not isinstance(t, str) or not t.strip() or len(t) > 200 for t in value):
        raise ValueError(f'{field} 必须是 1–200 字符的非空字符串')
    return value


class TagManagerMixin:
    def _init_tag_manager(self, conn):
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS tag_originals (
                album_id TEXT NOT NULL REFERENCES albums(album_id) ON DELETE CASCADE,
                tag_name TEXT NOT NULL, source TEXT NOT NULL,
                PRIMARY KEY(album_id, tag_name, source));
            INSERT OR IGNORE INTO tag_originals SELECT album_id, tag_name, source FROM album_tags;
            CREATE TABLE IF NOT EXISTS tag_rules (
                name TEXT PRIMARY KEY, target TEXT, category TEXT, hidden INTEGER);
            CREATE TABLE IF NOT EXISTS tag_exclusions (
                album_id TEXT NOT NULL REFERENCES albums(album_id) ON DELETE CASCADE,
                tag_name TEXT NOT NULL, PRIMARY KEY(album_id, tag_name));
        ''')

        # Old schema allowed only one source per name, causing site sync to erase
        # overlapping manual tags. Rebuild atomically, preserving every existing row.
        primary = [r['name'] for r in conn.execute('PRAGMA table_info(album_tags)') if r['pk']]
        if primary != ['album_id', 'tag_name', 'source']:
            conn.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE album_tags_v2 (
                    album_id TEXT NOT NULL REFERENCES albums(album_id) ON DELETE CASCADE,
                    tag_name TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'manual',
                    PRIMARY KEY(album_id, tag_name, source));
                INSERT INTO album_tags_v2 SELECT album_id, tag_name, source FROM album_tags;
                DROP TABLE album_tags;
                ALTER TABLE album_tags_v2 RENAME TO album_tags;
                CREATE INDEX idx_album_tags_name ON album_tags(tag_name);
                COMMIT;
            """)
        # One-time offline metadata backfill from already cached album details.
        conn.execute('CREATE TABLE IF NOT EXISTS tag_migrations (name TEXT PRIMARY KEY)')
        if not conn.execute("SELECT 1 FROM tag_migrations WHERE name='cached_metadata_v1'").fetchone():
            import json
            for row in conn.execute('SELECT album_id, data FROM album_cache').fetchall():
                try:
                    data = json.loads(row['data'])
                except (ValueError, TypeError):
                    continue
                if isinstance(data, dict):
                    self.set_album_metadata(row['album_id'], data)
            conn.execute("INSERT OR IGNORE INTO tag_migrations VALUES ('cached_metadata_v1')")

    def _tag_rules(self):
        return {r['name']: dict(r) for r in self._get_conn().execute('SELECT * FROM tag_rules')}

    @staticmethod
    def _resolve_tag(raw, rules):
        name, category, hidden = normalize_tag(raw)
        if raw in rules:
            name = raw
        aliases, seen = {raw, name}, set()
        while name in rules:
            if name in seen:
                raise ValueError('标签合并不能形成循环')
            seen.add(name)
            rule = rules[name]
            category = rule['category'] or category
            if rule['hidden'] is not None:
                hidden = bool(rule['hidden'])
            target = rule['target']
            if not target:
                break
            name = target
            aliases.add(name)
            _, category, hidden = normalize_tag(name)
        return name, category, hidden, aliases

    def tag_snapshot(self, album_id=None):
        conn = self._get_conn()
        rules = self._tag_rules()
        sql, params = 'SELECT * FROM album_tags', ()
        if album_id is not None:
            sql += ' WHERE album_id = ?'
            params = (album_id,)
        excluded = {(r['album_id'], r['tag_name']) for r in conn.execute('SELECT * FROM tag_exclusions')}
        albums, catalog = {}, {}
        for row in conn.execute(sql, params):
            aid, raw = row['album_id'], row['tag_name']
            if (aid, raw) in excluded:
                continue
            name, category, hidden, aliases = self._resolve_tag(raw, rules)
            # Include historic rule names for old bookmarked filters after a rename/merge.
            item = catalog.setdefault(name, {'name': name, 'category': category, 'hidden': hidden,
                                            'aliases': set(), 'albums': set()})
            item['aliases'].update(aliases)
            item['albums'].add(aid)
            albums.setdefault(aid, {})[name] = item
        for old in rules:
            name, _, _, aliases = self._resolve_tag(old, rules)
            if name in catalog:
                catalog[name]['aliases'].update(aliases)
        entries = []
        for item in catalog.values():
            item['count'] = len(item.pop('albums'))
            item['aliases'] = sorted(item['aliases'])
            entries.append(item)
        entries.sort(key=lambda t: (-t['count'], t['name']))
        projections = {}
        for aid, items in albums.items():
            details = sorted(items.values(), key=lambda t: (-t['count'], t['name']))
            projections[aid] = {
                'tags': [t['name'] for t in details if not t['hidden']],
                'tag_details': [t for t in details if not t['hidden']],
                'tag_search': sorted({alias for t in details for alias in t['aliases']}),
            }
        return projections, entries

    def tag_catalog(self):
        return {'categories': CATEGORIES, 'tags': self.tag_snapshot()[1]}

    def album_tag_info(self, album_id):
        projections, catalog = self.tag_snapshot()
        result = projections.get(album_id, {'tags': [], 'tag_details': [], 'tag_search': []}).copy()
        result['all_tags'] = [t for t in catalog if not t['hidden']]
        result['manual_tags'] = self.get_album_tags(album_id, 'manual')
        rules = self._tag_rules()
        result['manual_tags_canonical'] = sorted({
            self._resolve_tag(tag, rules)[0] for tag in result['manual_tags']
        })
        result['raw_tags'] = [dict(r) for r in self._get_conn().execute(
            'SELECT tag_name, source FROM tag_originals WHERE album_id=? ORDER BY source, tag_name', (album_id,))]
        return result

    def update_tag_rule(self, body):
        if not isinstance(body, dict):
            raise ValueError('需要 JSON 对象')
        action, name = body.get('action'), body.get('name')
        validate_tags([name])
        conn = self._get_conn()
        conn.execute('BEGIN IMMEDIATE')
        try:
            rules = self._tag_rules()
            if action == 'reset':
                # Reset all aliases in this group, including merges into it.
                target = self._resolve_tag(name, rules)[0]
                names = [n for n in rules if self._resolve_tag(n, rules)[0] == target]
                conn.executemany('DELETE FROM tag_rules WHERE name=?', [(n,) for n in names])
            else:
                name = self._resolve_tag(name, rules)[0]
                rule = dict(rules.get(name, {'target': None, 'category': None, 'hidden': None}))
                if action in ('rename', 'merge'):
                    validate_tags([body.get('target')], 'target')
                    raw_target = body['target']
                    target = clean_text(raw_target)
                    validate_tags([target], 'target')
                    existing = {t['name'] for t in self.tag_snapshot()[1]}
                    resolved_target = self._resolve_tag(raw_target, rules)[0]
                    if action == 'merge':
                        target = resolved_target
                        if target not in existing:
                            raise ValueError('请选择已有的目标标签')
                        if target == name:
                            raise ValueError('不能合并到自身或同义标签')
                    else:
                        normalized_target = normalize_tag(target)[0]
                        if '：' in normalized_target:
                            target = normalized_target
                        resolved_target = self._resolve_tag(target, rules)[0]
                        case_only = target != name and target.casefold() == name.casefold()
                        if target == name or (resolved_target == name and not case_only):
                            raise ValueError('不能合并到自身或同义标签')
                        if resolved_target != name and (target in rules or resolved_target in existing):
                            raise ValueError('名称已存在，请使用合并')
                    rule['target'] = target
                    if action == 'rename':
                        _, category, hidden, _ = self._resolve_tag(name, rules)
                        conn.execute('INSERT OR REPLACE INTO tag_rules VALUES (?, NULL, ?, ?)',
                                     (target, category, int(hidden)))
                        normalized_target = normalize_tag(target)[0]
                        if normalized_target not in (name, target):
                            conn.execute('INSERT OR REPLACE INTO tag_rules VALUES (?, ?, NULL, NULL)',
                                         (normalized_target, target))
                elif action == 'update':
                    if 'category' in body:
                        if not isinstance(body['category'], str) or body['category'] not in CATEGORIES:
                            raise ValueError('无效分类')
                        rule['category'] = body['category']
                    if 'hidden' in body:
                        if not isinstance(body['hidden'], bool):
                            raise ValueError('hidden 必须为布尔值')
                        rule['hidden'] = int(body['hidden'])
                else:
                    raise ValueError('无效操作')
                conn.execute('INSERT OR REPLACE INTO tag_rules VALUES (?, ?, ?, ?)',
                             (name, rule['target'], rule['category'], rule['hidden']))
                rules = self._tag_rules()
                for key in rules:
                    self._resolve_tag(key, rules)
            conn.execute('COMMIT')
        except Exception:
            conn.execute('ROLLBACK')
            raise
        return self.tag_catalog()

    def set_album_metadata(self, album_id, album):
        get = album.get if isinstance(album, dict) else lambda key, default: getattr(album, key, default)
        for field, prefix in [('authors', '作者'), ('works', '原作'), ('actors', '角色'), ('groups', '汉化组')]:
            values = get(field, None)
            if values is None:
                continue  # Partial metadata responses must not erase known fields.
            if isinstance(values, str):
                values = [values]
            if not isinstance(values, (list, tuple)):
                continue
            self.set_album_tags(album_id, [f'{prefix}：{v}' for v in values if isinstance(v, str) and v.strip()], 'meta:' + field)
