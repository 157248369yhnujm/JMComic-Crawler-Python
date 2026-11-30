"""File names and chapter grouping shared by the local library and reader."""

import os
import re
from zipfile import BadZipFile
from zlib import error as ZlibError

IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp'}
ARCHIVE_READ_ERRORS = (BadZipFile, OSError, RuntimeError, ZlibError)


def is_image_name(name):
    return os.path.splitext(name)[1].lower() in IMAGE_SUFFIXES


def image_sort_key(name):
    parts = re.split(r'([0-9]+)', os.path.basename(name).casefold())
    return [int(part) if i % 2 else part for i, part in enumerate(parts)], name


def archive_image_names(archive):
    return {entry.filename for entry in archive.infolist()
            if not entry.is_dir() and is_image_name(entry.filename)}


def image_chapter(name):
    prefix, sep, _ = os.path.basename(name).partition('_')
    return prefix.zfill(3) if sep and prefix.isascii() and prefix.isdigit() else '001'


def group_chapter_images(names):
    chapters = {}
    for name in sorted(names, key=image_sort_key):
        chapters.setdefault(image_chapter(name), []).append(name)
    return chapters
