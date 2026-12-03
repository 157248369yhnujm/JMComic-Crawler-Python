import re
import unicodedata
from collections import defaultdict
from functools import lru_cache
from typing import List, NamedTuple, Tuple

from .jm_toolkit import JmcomicText

# 繁简转换后的修饰词（后缀修饰标签，标准化时剔除）。
# 注意：中文/汉化等翻译标签虽然也在这里被剔除，但中文翻译判定使用的是原始标题与标签，不受影响。
MODIFIER_WORDS = (
    '合集', '总集篇', '总集编', '大全集', '全一卷', '全一册',
    '高清', '单行本', 'pdf', '无修正', '全彩', 'dl版', '同人',
    '完整版', '完全版', '扫描版', '生肉',
    '中文', '汉化', '翻译', '中译', '中翻', '简体', '简中',
    'complete', 'chinese',
)

# 合集/总集篇标志（标题或标签中出现，即判定为合集版本）
COMPILATION_WORDS = (
    '合集', '总集篇', '总集编', '大全集', '全一卷', '全一册', '完全版', '完整版',
)

# 中文翻译标志（标题或标签中出现，即判定为中文翻译版本）
CN_TRANSLATION_WORDS = (
    '汉化', '中文', '翻译', '中译', '中翻', '简体', '简中', 'chinese', '中国翻译', '中国语',
)

# 仅当标签完全等于这些词时才视为中文翻译（避免误伤普通英文标题）
CN_TRANSLATION_EXACT_TAGS = ('cn', 'chn')

_MODIFIER_RE = re.compile('(?:' + '|'.join(MODIFIER_WORDS) + ')+$')


class SkipInfo(NamedTuple):
    """被判定为重复、应跳过的漫画信息"""
    album_id: str
    name: str
    reason: str


class SimilarAlbum:
    """相似去重所需的最小漫画信息载体"""

    __slots__ = ('album_id', 'name', 'tags', 'pub_date', 'update_date', 'authors')

    def __init__(self, album_id, name, tags=None, pub_date='', update_date='', authors=None):
        self.album_id = str(album_id)
        self.authors = [authors] if isinstance(authors, str) else list(authors or [])
        self.name = str(name or '')
        self.tags = list(tags or [])
        self.pub_date = str(pub_date or '')
        self.update_date = str(update_date or '')

    @classmethod
    def from_album(cls, album) -> 'SimilarAlbum':
        return cls(
            album_id=album.id,
            name=album.name,
            authors=getattr(album, 'authors', None),
            tags=list(getattr(album, 'tags', None) or []),
            pub_date=getattr(album, 'pub_date', ''),
            update_date=getattr(album, 'update_date', ''),
        )


class SimilarAlbumDeduplicator:
    """批量下载相似漫画去重器"""

    @classmethod
    def normalize_text(cls, text: str) -> str:
        """文本标准化：繁转简、小写、去除空格与特殊标点（保留汉字/字母/数字）"""
        return _normalize(text)

    @classmethod
    def split_core_seq(cls, title: str) -> Tuple[str, str]:
        """
        分割漫画的核心标题与末尾序号段。

        :param title: 漫画标题（原始标题）
        :return: (core, seq)。core 为标准化后的核心标题；seq 为末尾序号段（区间/章节/数字），无则为 ''
        """
        info = _title_info(title)
        return info.core, info.seq

    @classmethod
    def _text_contains_words(cls, text: str, words) -> bool:
        text = JmcomicText.to_zh_cn(text).lower()
        return any(w in text for w in words)

    @classmethod
    def is_compilation(cls, album: SimilarAlbum) -> bool:
        """是否合集/总集篇版本：标题或标签中含合集标志"""
        return cls._text_contains_words(album.name, COMPILATION_WORDS) or \
            cls._text_contains_words(' '.join(album.tags), COMPILATION_WORDS)

    @classmethod
    def is_cn_translated(cls, album: SimilarAlbum) -> bool:
        """是否为中文翻译版本：标题或标签中含中文翻译标志"""
        text = f'{album.name} {" ".join(album.tags)}'
        if cls._text_contains_words(text, CN_TRANSLATION_WORDS):
            return True

        tags = {JmcomicText.to_zh_cn(t).lower().strip() for t in album.tags}
        return bool(tags & set(CN_TRANSLATION_EXACT_TAGS))

    @classmethod
    def _date_key(cls, album: SimilarAlbum) -> Tuple[int, int]:
        """日期排序键：pub_date 优先、update_date 次之；'0'/空/非法日期视为最旧"""
        keys = []
        for date in (album.pub_date, album.update_date):
            date = str(date or '').strip()
            if not date or date == '0':
                keys.append(-1)
                continue
            try:
                y, m, d = (int(part) for part in date.split('-')[:3])
                keys.append(y * 10000 + m * 100 + d)
            except (ValueError, TypeError):
                keys.append(-1)
        return keys[0], keys[1]

    @classmethod
    def pick_best(cls, members: List[SimilarAlbum]) -> SimilarAlbum:
        """
        择优：中文翻译标签优先 → 上传/更新时间最新 → 保持输入顺序（确定性）
        """
        return min(members, key=cls.preference)

    @classmethod
    def preference(cls, album):
        published, updated = cls._date_key(album)
        return not cls.is_cn_translated(album), -published, -updated

    @classmethod
    def group_by_core(cls, albums):
        groups = defaultdict(list)
        for album in albums:
            core = _title_info(album.name).core
            groups[core or ('\0' + album.album_id)].append(album)
        return groups

    @classmethod
    def dedup(cls, albums: List[SimilarAlbum]) -> List[SkipInfo]:
        # Match each edition directly to a retained edition. A near B and B near C
        # does not establish that A is the same book as C.
        index = EditionIndex()
        retained = []
        skipped = []
        unique = {album.album_id: album for album in albums}
        # Prefer the user's original order on ties.
        for album in sorted(unique.values(), key=cls.preference):
            best = next((book for book in index.candidates(album)
                         if same_edition(album, book)), None)
            if best is None:
                retained.append(album)
                index.add(album)
            else:
                skipped.append(SkipInfo(album.album_id, album.name,
                                        f'同作品版本，保留 JM{best.album_id}《{best.name}》'))

        # Only explicit completeness or full numeric containment establishes coverage.
        for group in cls.group_by_core(retained).values():
            if len(group) < 2:
                continue
            complete = [book for book in group if cls.is_compilation(book) and not _title_info(book.name).seq]
            for book in group:
                title = _title_info(book.name)
                if not title.core or book in complete:
                    continue
                covering = next((other for other in complete
                                 if _compatible(book, other)), None)
                if covering is None and title.interval:
                    covering = next((other for other in group
                                     if _covers(_title_info(other.name), title) and _compatible(book, other)), None)
                if covering is not None:
                    skipped.append(SkipInfo(book.album_id, book.name,
                                            f'已由合集或分卷 JM{covering.album_id}《{covering.name}》覆盖'))
        return skipped


def _normalize(text):
    text = JmcomicText.to_zh_cn(unicodedata.normalize('NFKC', text)).casefold()
    return ''.join(c for c in text if c.isalnum())


# These marks change the content even when a publisher puts them in a metadata bracket.
_PART = re.compile(r'(?:[上中下前后](?:卷|巻|册|篇|编|部|集|话)?|'
                   r'(?:其|第)[零〇一二两三四五六七八九十百\d]+[日夜卷巻册章节话回集部篇变]?|'
                   r'\d+(?:[-~]\d+)?[上中下前后卷巻话章节]?|番外(?:篇|编)?|特别篇|外传|续作|'
                   r'后日谈|见本|見本|样本|预览|sample|preview|体験版)')
_PROTECTED = re.compile(r'\d+|第[一二三四五六七八九十百零〇]+|[上中下前后](?:篇|编|卷|巻|册|部)|'
                        r'[上下]$|续|続|番外|特别篇|外传|见本|見本|(?:iii|ii|iv|vi|v|i)$|(?<=[^a-z])[a-z]$')
_CREDIT = re.compile(r'\[([^\[\]]*?)\s*\(([^()\[\]]+)\)\s*\]')
_RANGE = re.compile(r'(\d+)[-~～－](\d+)')
_TAIL_NUMBER = re.compile(r'(?:第|vol\.?|part|ch(?:apter)?\.?|act\.?|ep(?:isode)?\.?|no\.?|#)?'
                          r'\d+(?:\.\d+)?(?:[-~～－]\d+)?[话回章卷巻集册]?$')


class TitleInfo(NamedTuple):
    core: str
    seq: str
    numbering: str
    marks: tuple
    context: frozenset
    creators: frozenset
    credits: frozenset
    interval: tuple


def _numbering(seq):
    value = seq.replace('～', '-').replace('~', '-')
    digits = re.search(r'\d', value)
    if not digits:
        return value
    prefix, rest = value[:digits.start()].rstrip('.'), value[digits.start():]
    rest = re.sub(r'(?<![.\d])0+(?=\d)', '', rest)
    if prefix == 'vol' or rest.endswith(('卷', '巻', '册')):
        return 'vol.' + rest.rstrip('卷巻册')
    if prefix in ('ch', 'chapter', '#') or rest.endswith(('话', '章', '回')):
        return 'ch.' + rest.rstrip('话章回')
    return prefix + rest


@lru_cache(maxsize=8192)
def _title_info(title):
    # Preserve the displayed separator for split_core_seq callers.
    text = '～'.join(unicodedata.normalize('NFKC', part) for part in title.split('～'))
    tokens = JmcomicText.tokenize(text)
    body, marks, context, creators, credits = [], [], set(), set(), set()
    for token in tokens:
        if token[0] not in JmcomicText.bracket_map:
            body.append(token)
            continue
        inner = JmcomicText.to_zh_cn(token[1:-1]).casefold().strip()
        compact = ''.join(inner.split())
        if _TAIL_NUMBER.fullmatch(compact):
            marks.append(_numbering(compact))
        elif _PART.fullmatch(compact):
            marks.append(compact)
        elif body and token.startswith('(') and not re.search(r'comic|コミック|^c\d+|^\d+p$|翻译|汉化|原创|オリジナル', inner):
            context.add(_normalize(inner))
        # A bare [name] is ambiguous by itself. It can corroborate an author
        # already identified on the other edition from metadata or a circle credit.
        if token.startswith(('[', '【')) and not re.search(r'汉化|翻译|中国语|dl版|digital|chinese', inner):
            credits.add(_normalize(inner))
        credit = _CREDIT.fullmatch(token)
        if credit and not re.search(r'汉化|翻译|机翻', inner):
            creators.add(_normalize(credit[2]))
    main = JmcomicText.to_zh_cn(''.join(body)).casefold()
    main = ''.join(main.split()).rstrip('._·・,，。、;；:：')
    main = _MODIFIER_RE.sub('', main)
    seq = ''
    match = _TAIL_NUMBER.search(main)
    if match:
        seq, main = match.group(), main[:match.start()]
    core = _normalize(_MODIFIER_RE.sub('', main))
    if not core and seq:
        core, seq = seq, ''
    # Keep edition units distinct (e.g. volume 2 and chapter 2); absorb padding.
    numbering = _numbering(seq)
    # Publishers put the same chapter number inside brackets or immediately after the title.
    if not numbering and len(marks) == 1 and _TAIL_NUMBER.fullmatch(marks[0]):
        numbering = marks.pop()
        seq = numbering
    bounds = _RANGE.search(numbering)
    interval = tuple(int(n) for n in bounds.groups()) if bounds and all(len(n)<10 for n in bounds.groups()) else ()
    return TitleInfo(core, seq, numbering, tuple(marks), frozenset(context), frozenset(creators), frozenset(credits), interval)


def _covers(outer, inner):
    if not outer.interval or not inner.interval or outer.interval == inner.interval:
        return False
    start, end = outer.interval
    left, right = inner.interval
    return (start <= left < right <= end and
            _RANGE.sub('#', outer.numbering) == _RANGE.sub('#', inner.numbering))


@lru_cache(maxsize=4096)
def _author_key(name):
    key = _normalize(name)
    return key if key not in ('unknown', 'unknownauthor', '佚名', '不详', '未知', '不明', '多人', '作者不详') else ''


def _creator_evidence(a, b):
    left = {_author_key(n) for n in a.authors if isinstance(n, str)} - {''}
    right = {_author_key(n) for n in b.authors if isinstance(n, str)} - {''}
    if left and right:
        return bool(left & right)
    x, y = _title_info(a.name), _title_info(b.name)
    left, right = left or x.creators, right or y.creators
    if left and right:
        return bool(left & right)
    if left & y.credits or right & x.credits:
        return True
    return None


def _compatible(a, b):
    x, y = _title_info(a.name), _title_info(b.name)
    return (x.marks == y.marks and not (x.context and y.context and x.context.isdisjoint(y.context))
            and _creator_evidence(a, b) is not False)


def _one_edit(a, b):
    if len(a) > len(b):
        a, b = b, a
    if len(b) - len(a) > 1:
        return False
    for i, char in enumerate(a):
        if char != b[i]:
            if len(a) == len(b):
                return a[i+1:] == b[i+1:]
            return a[i:] == b[i+1:]
    return True


def same_edition(a, b, *, require_creator=False, potential=False):
    x, y = _title_info(a.name), _title_info(b.name)
    if not x.core or x.numbering != y.numbering or not _compatible(a, b):
        return False
    if SimilarAlbumDeduplicator.is_compilation(a) != SimilarAlbumDeduplicator.is_compilation(b):
        return False
    if x.core == y.core:
        return not require_creator or _creator_evidence(a, b) is True or potential
    return (min(len(x.core), len(y.core)) >= 12
            and _PROTECTED.findall(x.core) == _PROTECTED.findall(y.core)
            and _one_edit(x.core, y.core)
            and (potential or _creator_evidence(a, b) is True))


class EditionIndex:
    """Exact keys and two end anchors avoid comparing every title against a large shelf."""
    def __init__(self):
        self.buckets = defaultdict(list)

    @staticmethod
    def _keys(album):
        title = _title_info(album.name)
        if title.core:
            yield ('=', title.core)
        if len(title.core) >= 12:
            yield ('^', title.core[:5], title.numbering)
            yield ('$', title.core[-5:], title.numbering)

    def add(self, album):
        for key in self._keys(album):
            self.buckets[key].append(album)

    def candidates(self, album):
        seen = set()
        for key in self._keys(album):
            for other in self.buckets.get(key, ()):
                if other.album_id not in seen:
                    seen.add(other.album_id)
                    yield other
