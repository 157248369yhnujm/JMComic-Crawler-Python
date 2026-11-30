"""Staging, publication and recovery for Web downloads."""
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZIP_STORED, ZipFile
import logging
import os
import re
import shutil

from PIL import Image

from zip_cache import replace_archive

_log = logging.getLogger(__name__)
STAGING_DIR = '.jmcomic-staging'
IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp'}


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


def prepare_download(stage, root, album, settings, library, task_type):
    """Validate staged pages and prepare a durable publication manifest."""
    from common import fix_windir_name

    pages = _image_files(stage / 'images')
    if not pages:
        raise OSError('下载未生成可用图片')
    for page in pages:
        with Image.open(page) as image:
            image.verify()

    aid = str(album.album_id)
    title = album.name or f'JM{aid}'
    previous = library.get_album(aid) if library else None
    folder = root / _bounded_name(fix_windir_name(title), root)
    if previous and previous.get('album_dir') and _owned_path(root, previous['album_dir']):
        folder = Path(previous['album_dir'])
    elif folder.exists() or folder.is_symlink() or folder.name in {'zip', STAGING_DIR}:
        folder = root / _bounded_name(fix_windir_name(title), root, prefix=f'[JM{aid}] ')
        if folder.exists() or folder.is_symlink():
            raise FileExistsError(f'下载目录已存在: {folder.name}')

    zip_dir = root / 'zip'
    if zip_dir.is_symlink():
        raise OSError('ZIP 目录已被替换')
    previous_zip = next((
        path for path in sorted(zip_dir.glob(f'[[]JM{aid}[]]*.zip'))
        if path.is_file() and not path.is_symlink()
    ), None)
    zip_path = previous_zip
    zip_enabled = bool(settings.get('zip_enabled', True))
    archive_only = zip_enabled and bool(settings.get('zip_delete_after', False))
    existing_pages = _image_files(folder)
    archived_images = set()

    if zip_enabled:
        zip_dir.mkdir(exist_ok=True)
        if not zip_path:
            zip_path = zip_dir / _bounded_name(title, zip_dir, prefix=f'[JM{aid}] ', suffix='.zip')
        rebuilt_members = {page.name: page for page in existing_pages + pages}
        with ZipFile(stage / 'archive.zip', 'w', ZIP_STORED) as archive:
            if previous_zip:
                try:
                    with ZipFile(previous_zip) as prior:
                        for member in prior.infolist():
                            if member.filename not in rebuilt_members:
                                with prior.open(member) as source, archive.open(member, 'w') as target:
                                    shutil.copyfileobj(source, target)
                except (BadZipFile, OSError) as error:
                    _log.warning('旧压缩包 %s 已损坏，将忽略旧包并重新打包: %s', previous_zip.name, error)
            for name, page in rebuilt_members.items():
                archive.write(page, name)
        with ZipFile(stage / 'archive.zip') as archive:
            invalid = archive.testzip()
            if invalid is not None:
                raise OSError(f'ZIP 校验失败: {invalid}')
            archived_images = {name for name in archive.namelist() if Path(name).suffix.lower() in IMAGE_SUFFIXES}
    elif previous_zip:
        try:
            with ZipFile(previous_zip) as archive:
                archived_images = {name for name in archive.namelist() if Path(name).suffix.lower() in IMAGE_SUFFIXES}
        except (BadZipFile, OSError) as error:
            _log.warning('旧压缩包 %s 已损坏，忽略旧包内图片计数: %s', previous_zip.name, error)

    names = archived_images | {page.name for page in existing_pages + pages}
    counts = Counter(Path(name).name.split('_', 1)[0] for name in names)
    chapters = []
    for episode in album.episode_list:
        if isinstance(episode, (list, tuple)):
            pid = episode[0] if episode else ''
            number = episode[1] if len(episode) > 1 else '1'
        else:
            pid, number = episode.get('photo_id'), episode.get('sort')
        if pid:
            sort = str(number or '1').zfill(3)
            chapters.append({'photo_id': str(pid), 'sort': sort, 'local_image_count': counts[sort]})
    return {
        'album_id': aid,
        'title': title,
        'directory': folder.name,
        'zip': zip_path.name if zip_path else None,
        'publish_zip': zip_enabled,
        'archive_only': archive_only,
        'pages': [page.name for page in pages],
        'chapters': chapters,
        'image_count': len(names),
        'tags': list(album.tags or []),
        'authors': list(album.authors or []),
        'works': list(album.works or []),
        'actors': list(album.actors or []),
        'album_complete': task_type == 'album',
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


def _child(parent, name):
    if not name or Path(name).name != name or name in {'.', '..'}:
        raise ValueError('Invalid download publication path')
    child = parent / name
    if child.is_symlink():
        raise OSError(f'下载路径已被替换: {name}')
    return child


def publish_download(stage, root, manifest):
    """An interrupted publication can repeat these atomic replacements."""
    folder = _child(root, manifest['directory'])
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

    size = (archive.stat().st_size if archive and archive.is_file()
            else sum(page.stat().st_size for page in _image_files(folder)))
    return folder if folder.is_dir() else None, archive, size
