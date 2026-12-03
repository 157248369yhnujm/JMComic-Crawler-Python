"""Staging, publication and recovery for Web downloads."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from zipfile import BadZipFile, ZIP_STORED, ZipFile
import hashlib
import json
import logging
import os
import re
import shutil

from PIL import Image

from cache_files import atomic_cache_write
from utils.local_images import ARCHIVE_READ_ERRORS, IMAGE_SUFFIXES, archive_image_names, group_chapter_images, image_chapter, image_sort_key, is_image_name
from zip_cache import replace_archive

_log = logging.getLogger(__name__)
STAGING_DIR = '.jmcomic-staging'


def staging_path(root, task_id):
    if re.fullmatch(r'[0-9a-f]{8}', task_id) is None:
        raise ValueError('Invalid download task ID')
    root = Path(root).resolve()
    staging = root / STAGING_DIR
    path = staging / task_id
    if staging.is_symlink() or path.is_symlink():
        raise OSError('Download staging path has been replaced')
    return path


def _bounded_name(value, directory, prefix='', suffix=''):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', str(value)).strip(' .')
    if not name or re.fullmatch(r'(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', name):
        name = '_' + name
    max_bytes = 250
    if hasattr(os, 'pathconf'):
        try:
            max_bytes = min(max_bytes, os.pathconf(directory, 'PC_NAME_MAX'))
        except (OSError, ValueError):
            pass
    if len(os.fsencode(prefix + name + suffix)) > max_bytes:
        while name and len(os.fsencode(prefix + name + suffix)) > max_bytes:
            name = name[:-1]
        name = name.rstrip(' .')
    return prefix + name + suffix


def _owned_path(root, value):
    """Permit real direct children of the selected download root."""
    path = Path(value)
    return path.parent.resolve() == root and not path.is_symlink()


def _image_files(folder):
    if not folder or not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir()
                  if p.suffix.lower() in IMAGE_SUFFIXES and p.is_file() and not p.is_symlink())


def _page_key(name):
    # Generated files identify a page by the numeric chapter and page stem.
    stem = Path(name).stem
    return stem if re.fullmatch(r'[0-9]+_[0-9]+', stem) else name


def _file_digest(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _discard_owned_file(parent, name, digest):
    path = _child(parent, name, allow_symlink=True)
    if path.is_symlink() or not path.is_file():
        return
    try:
        if _file_digest(path) == digest:
            path.unlink(missing_ok=True)
    except FileNotFoundError:
        pass


def _copy_prior_members(archive, previous_zip, skip_member, stage):
    try:
        prior = ZipFile(previous_zip)
    except ARCHIVE_READ_ERRORS as error:
        _log.warning('旧压缩包 %s 无法读取: %s', previous_zip.name, error)
        return set()
    copied = set()
    with prior:
        for member in prior.infolist():
            if member.is_dir() or skip_member(member.filename):
                continue
            # ZipFile commits an entry even if copying from the old archive fails.
            # Finish reading and checking the old member before opening the new entry.
            with TemporaryFile(dir=stage) as buffer:
                try:
                    with prior.open(member) as source:
                        shutil.copyfileobj(source, buffer)
                except ARCHIVE_READ_ERRORS as error:
                    _log.warning('跳过旧压缩包 %s 中无法读取的成员 %s: %s',
                                 previous_zip.name, member.filename, type(error).__name__)
                    continue
                buffer.seek(0)
                with archive.open(member.filename, 'w', force_zip64=member.file_size >= 2**31 - 1) as target:
                    shutil.copyfileobj(buffer, target)
                copied.add(member.filename)
    return copied


def _write_long_images(pages, destination):
    width = total_height = 0
    for page in pages:
        with Image.open(page) as image:
            width = max(width, image.width)
            total_height += image.height
    height_limit = min(60_000, max(1, 32_000_000 // width))
    parts = (total_height + height_limit - 1) // height_limit
    pending = iter(pages)
    image = None
    top = 0
    try:
        for part in range(1, parts + 1):
            height = min(height_limit, total_height - (part - 1) * height_limit)
            with Image.new('RGB', (width, height), 'white') as output:
                y = 0
                while y < height:
                    if image is None:
                        image = Image.open(next(pending))
                    count = min(height - y, image.height - top)
                    with image.crop((0, top, image.width, top + count)) as segment:
                        offset = ((width - image.width) // 2, y)
                        if 'A' in segment.getbands() or 'transparency' in segment.info:
                            with segment.convert('RGBA') as rgba, rgba.getchannel('A') as alpha:
                                output.paste(rgba, offset, alpha)
                        else:
                            output.paste(segment, offset)
                    y += count
                    top += count
                    if top == image.height:
                        image.close()
                        image = None
                        top = 0
                output.save(destination / f'{part}.png')
    finally:
        if image is not None:
            image.close()
    return parts


def _write_pdf(pages, destination):
    def save_batch(batch):
        with ExitStack() as stack:
            frames = []
            for page in batch:
                with Image.open(page) as source:
                    frames.append(stack.enter_context(source.convert('RGB')))
            frames[0].save(destination, 'PDF', save_all=True, append_images=frames[1:],
                           append=destination.exists())

    destination.unlink(missing_ok=True)
    batch = []
    pixels = 0
    for page in pages:
        with Image.open(page) as image:
            size = image.width * image.height
        if batch and (pixels + size > 24_000_000 or len(batch) >= 24):
            save_batch(batch)
            batch = []
            pixels = 0
        batch.append(page)
        pixels += size
    if batch:
        save_batch(batch)


def _prepare_exports(stage, root, pages, title, prefix, settings):
    exports = {}
    if settings.get('export_pdf'):
        filename = _bounded_name(title, root, prefix=prefix, suffix='.pdf')
        _write_pdf(pages, stage / 'export.pdf')
        exports[filename] = 'export.pdf'
    if settings.get('export_long_img'):
        parts = _write_long_images(pages, stage)
        stem = _bounded_name(title, root, prefix=prefix, suffix='.part-000000.png')[:-len('.part-000000.png')]
        for part in range(1, parts + 1):
            name = stem + ('.png' if part == 1 else f'.part-{part:06d}.png')
            exports[name] = f'{part}.png'
    return exports


def prepare_download(stage, root, album, settings, library, task_type, photo_id=None):
    """Validate staged pages and prepare a durable publication manifest."""
    from jmcomic.common import fix_windir_name

    pages = sorted(_image_files(stage / 'images'), key=lambda page: image_sort_key(page.name))
    if not pages:
        raise OSError('下载未生成可用图片')
    for page in pages:
        with Image.open(page) as image:
            image.verify()

    aid = str(album.album_id)
    title = album.name or f'JM{aid}'
    zip_enabled = bool(settings.get('zip_enabled', True) or settings.get('export_zip'))
    archive_only = zip_enabled and bool(settings.get('zip_delete_after', False))
    previous = library.get_album(aid) if library else None
    folder = root / _bounded_name(fix_windir_name(title), root)
    if previous and previous.get('album_dir') and _owned_path(root, previous['album_dir']):
        folder = Path(previous['album_dir'])
    elif folder.exists() or folder.is_symlink() or folder.name in {'zip', STAGING_DIR}:
        folder = root / _bounded_name(fix_windir_name(title), root, prefix=f'[JM{aid}] ')
        if not archive_only and (folder.is_symlink() or (folder.exists() and not folder.is_dir())):
            raise FileExistsError(f'下载目录已存在: {folder.name}')

    zip_dir = root / 'zip'
    if zip_dir.is_symlink():
        raise OSError('ZIP 目录已被替换')
    known_zip = Path(previous['zip_path']) if previous and previous.get('zip_path') else None
    previous_zip = next((
        path for path in sorted(zip_dir.glob(f'[[]JM{aid}[]]*.zip'))
        if path.is_file() and not path.is_symlink()
    ), None)
    if (known_zip and known_zip.parent.resolve() == zip_dir and known_zip.is_file()
            and not known_zip.is_symlink()):
        previous_zip = known_zip
    zip_path = previous_zip
    prior_archive_first = bool(previous_zip and library and library.download_prefers_archive(aid))
    existing_pages = [] if folder.is_symlink() else _image_files(folder)
    prior_directory_priority = library.directory_chapter_overrides(aid) if prior_archive_first else set()
    staged_names = {page.name for page in pages}
    staged_keys = {_page_key(name) for name in staged_names}
    replaced = [page for page in existing_pages
                if _page_key(page.name) in staged_keys and page.name not in staged_names]
    remaining_pages = [page for page in existing_pages if page not in replaced]
    directory_priority = {image_chapter(page.name) for page in pages}
    if prior_archive_first and not zip_enabled and task_type == 'photo':
        directory_priority.update(prior_directory_priority)
    else:
        directory_priority.clear()
    archived_images = set()

    if zip_enabled:
        zip_dir.mkdir(exist_ok=True)
        if not zip_path:
            zip_path = zip_dir / _bounded_name(title, zip_dir, prefix=f'[JM{aid}] ', suffix='.zip')
        enriched = {page.name: page for page in remaining_pages + pages}
        primary_directory_keys = {
            _page_key(page.name) for page in remaining_pages
            if not prior_archive_first or image_chapter(page.name) in prior_directory_priority
        }

        def replaced_member(name):
            return is_image_name(name) and _page_key(name) in (staged_keys | primary_directory_keys)

        with ZipFile(stage / 'archive.zip', 'w', ZIP_STORED) as archive:
            copied = _copy_prior_members(archive, previous_zip, replaced_member, stage) if previous_zip else set()
            copied_keys = {_page_key(name) for name in copied if is_image_name(name)}
            for name, page in enriched.items():
                if _page_key(name) not in copied_keys:
                    archive.write(page, name)
        with ZipFile(stage / 'archive.zip') as archive:
            invalid = archive.testzip()
            if invalid is not None:
                raise OSError(f'ZIP 校验失败: {invalid}')
            archived_images = archive_image_names(archive)
    elif previous_zip:
        try:
            with ZipFile(previous_zip) as archive:
                archived_images = archive_image_names(archive)
        except (BadZipFile, OSError) as error:
            _log.warning('旧压缩包 %s 已损坏，忽略旧包内图片计数: %s', previous_zip.name, error)

    directory_chapters = group_chapter_images({page.name for page in remaining_pages + pages})
    archive_chapters = group_chapter_images(archived_images)
    prefer_archive = archive_only or (prior_archive_first and task_type == 'photo')
    counts = ({**directory_chapters, **archive_chapters} if prefer_archive
              else {**archive_chapters, **directory_chapters})
    counts.update((sort, directory_chapters[sort]) for sort in directory_priority if sort in directory_chapters)
    chapters = []
    for episode in album.episode_list:
        if isinstance(episode, (list, tuple)):
            pid = episode[0] if episode else ''
            number = episode[1] if len(episode) > 1 else '1'
        else:
            pid, number = episode.get('photo_id'), episode.get('sort')
        if pid:
            sort = str(number or '1').zfill(3)
            chapters.append({'photo_id': str(pid), 'sort': sort, 'local_image_count': len(counts.get(sort, []))})
    export_prefix = f'[JM{aid}] ' if photo_id is None else f'[JM{aid} p{photo_id}] '
    exports = _prepare_exports(stage, root, pages, title, export_prefix, settings)
    return {
        'album_id': aid,
        'title': title,
        'directory': folder.name,
        'zip': zip_path.name if zip_path else None,
        'publish_zip': zip_enabled,
        'archive_only': archive_only,
        'pages': [page.name for page in pages],
        'chapters': chapters,
        'image_count': sum(map(len, counts.values())),
        'tags': list(album.tags or []),
        'authors': list(album.authors or []),
        'works': list(album.works or []),
        'actors': list(album.actors or []),
        'album_complete': task_type == 'album',
        'exports': exports,
        'prefer_archive': prefer_archive,
        'directory_priority': sorted(directory_priority),
        'replaced_pages': {} if archive_only else {page.name: _file_digest(page) for page in replaced},
        'long_export_key': (f'{aid}-{photo_id}' if photo_id else aid) if settings.get('export_long_img') else None,
    }


def _atomic_copy(source, destination, stage):
    temporary = None
    try:
        with source.open('rb') as input_file, NamedTemporaryFile(
            dir=stage, prefix='publish-', delete=False
        ) as output_file:
            temporary = Path(output_file.name)
            shutil.copyfileobj(input_file, output_file)
            output_file.flush()
            os.fsync(output_file.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _child(parent, name, *, allow_symlink=False):
    if not name or Path(name).name != name or name in {'.', '..'}:
        raise ValueError('Invalid download publication path')
    child = parent / name
    if not allow_symlink and child.is_symlink():
        raise OSError(f'下载路径已被替换: {name}')
    return child


def _publish_exports(stage, root, manifest):
    exports = manifest.get('exports', {})
    for name, source in exports.items():
        _atomic_copy(_child(stage, source), _child(root, name), stage)
    if key := manifest.get('long_export_key'):
        registry = _child(stage.parent, 'exports')
        registry.mkdir(exist_ok=True)
        index = _child(registry, f'{key}.json')
        current = {name: _file_digest(_child(stage, source)) for name, source in exports.items()
                   if name.endswith('.png')}
        album, separator, photo = key.partition('-')
        prefix = f'[JM{album} p{photo}] ' if separator else f'[JM{album}] '
        try:
            previous = json.loads(index.read_text(encoding='utf-8'))
        except (FileNotFoundError, ValueError):
            previous = {}
        if isinstance(previous, dict):
            for name, digest in previous.items():
                if name.startswith(prefix) and name.endswith('.png') and name not in current:
                    _discard_owned_file(root, name, digest)
        atomic_cache_write(index, json.dumps(current, ensure_ascii=False, sort_keys=True).encode())


def publish_download(stage, root, manifest):
    """An interrupted publication can repeat these atomic replacements."""
    folder = _child(root, manifest['directory'], allow_symlink=manifest['archive_only'])
    archive = None
    if manifest['zip']:
        zip_dir = _child(root, 'zip')
        archive = _child(zip_dir, manifest['zip'])
        if manifest['publish_zip']:
            zip_dir.mkdir(exist_ok=True)
            with replace_archive(archive):
                _atomic_copy(stage / 'archive.zip', archive, stage)

    if not manifest['archive_only']:
        folder.mkdir(exist_ok=True)
        for name in manifest['pages']:
            _atomic_copy(_child(stage / 'images', name), _child(folder, name), stage)
        for name, digest in manifest.get('replaced_pages', {}).items():
            _discard_owned_file(folder, name, digest)
    _publish_exports(stage, root, manifest)

    size = (archive.stat().st_size if archive and archive.is_file()
            else sum(page.stat().st_size for page in _image_files(folder)))
    return folder if not folder.is_symlink() and folder.is_dir() else None, archive, size
