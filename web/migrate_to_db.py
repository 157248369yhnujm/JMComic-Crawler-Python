"""一次性迁移脚本：将现有文件系统中的漫画扫描入库。

用法:
    python -m web.migrate_to_db [--download-dir <path>]

会扫描 download_dir 及其 zip/ 子目录，把所有漫画及其章节写入 library.db。
已存在的记录按 album_id 做 upsert，不会丢失数据。
"""

import argparse
import logging
import os
import sys

logging.basicConfig(level=logging.INFO, format='[%(asctime)s] %(message)s', datefmt='%H:%M:%S')
_log = logging.getLogger('migrate')

# 确保 web 包可导入
web_dir = os.path.dirname(os.path.abspath(__file__))
project_dir = os.path.dirname(web_dir)
sys.path[:0] = [web_dir, project_dir, os.path.join(project_dir, 'src')]

from web.db import get_db


def main():
    parser = argparse.ArgumentParser(description='将本地漫画扫描入库')
    parser.add_argument('--download-dir', '-d', default=None,
                        help='下载目录路径（默认从 user_settings.json 读取）')
    args = parser.parse_args()

    download_dir = args.download_dir
    if not download_dir:
        from web.option_builder import load_settings
        from web.config import SETTINGS_FILE
        settings = load_settings(SETTINGS_FILE)
        download_dir = settings.get('download_dir', '')
        if not download_dir:
            _log.error('未指定 download_dir，且 user_settings.json 中也无配置')
            sys.exit(1)

    if not os.path.isdir(download_dir):
        _log.error(f'下载目录不存在: {download_dir}')
        sys.exit(1)

    db = get_db()
    _log.info(f'开始扫描: {download_dir}')
    _log.info(f'数据库: {db._db_path}')

    def on_progress(aid, name):
        _log.info(f'  [JM{aid}] {name[:60]}')

    count = db.resync_from_filesystem(download_dir, progress_callback=on_progress)

    _log.info(f'迁移完成，共写入 {count} 本漫画')
    albums = db.list_albums()
    _log.info(f'当前 DB 中共 {len(albums)} 本')
    for a in albums[:5]:
        _log.info(f'  [JM{a["album_id"]}] {a["title"][:50]}  dir={os.path.basename(a["album_dir"])}')


if __name__ == '__main__':
    main()
