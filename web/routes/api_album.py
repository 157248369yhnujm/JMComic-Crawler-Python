"""本子/章节详情 API"""

import logging

from flask import Blueprint, current_app, jsonify, request

from services import jm_client_manager
from utils.responses import err
from utils.upstream import parse_id, source_error
from utils.serialize import serialize_episode_list, safe_attr

album_bp = Blueprint('album', __name__)
_log = logging.getLogger('web.api_album')


def get_client():
    return jm_client_manager.get_public_client()


@album_bp.route('/api/album/<jm_id>', methods=['GET'])
def get_album(jm_id):
    """获取本子详情"""
    try:
        jm_id = parse_id(jm_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    try:
        db = current_app.config.get('library_db')
        cached = db.get_album_cache(jm_id) if db and request.args.get('refresh') != '1' else None
        if cached:
            return jsonify({"success": True, "data": cached})

        # 缓存未命中，调 JM API 并回写缓存
        client = get_client()
        album = client.get_album_detail(jm_id)

        if album is None:
            return err('作品不存在', 404, 'NOT_FOUND')

        episode_list = serialize_episode_list(getattr(album, 'episode_list', None))

        album_data = {
            "album_id": str(jm_id),
            "name": safe_attr(album, 'name') or safe_attr(album, 'title'),
            "description": safe_attr(album, 'description'),
            "authors": list(safe_attr(album, 'authors', []) or []),
            "tags": list(safe_attr(album, 'tags', []) or []),
            "works": list(safe_attr(album, 'works', []) or []),
            "actors": list(safe_attr(album, 'actors', []) or []),
            "views": safe_attr(album, 'views'),
            "likes": safe_attr(album, 'likes'),
            "comment_count": safe_attr(album, 'comment_count', 0),
            "page_count": safe_attr(album, 'page_count', 0),
            "pub_date": safe_attr(album, 'pub_date'),
            "update_date": safe_attr(album, 'update_date'),
            "episode_list": episode_list,
            "episode_count": (len(episode_list)
                               if episode_list
                               else (len(album) if hasattr(album, '__len__') else 0)),
        }

        if db:
            try:
                db.set_album_cache(jm_id, album_data)
                db.set_album_tags(jm_id, album_data.get('tags', []), 'site')
                db.set_album_metadata(jm_id, album_data)
            except Exception as error:
                _log.warning('作品 JM%s 缓存写入失败: %s', jm_id, type(error).__name__)
        return jsonify({"success": True, "data": album_data})
    except Exception as e:
        return source_error(_log, '作品详情', jm_id, e)


@album_bp.route('/api/photo/<jm_id>', methods=['GET'])
def get_photo(jm_id):
    """获取章节详情"""
    try:
        jm_id = parse_id(jm_id)
    except ValueError as error:
        return err(str(error), 400, 'INVALID_ID')
    try:
        client = get_client()
        photo = client.get_photo_detail(jm_id)

        if photo is None:
            return err('章节不存在', 404, 'NOT_FOUND')

        photo_data = {
            "photo_id": str(jm_id),
            "name": safe_attr(photo, 'name') or safe_attr(photo, 'title'),
            "album_id": str(safe_attr(photo, 'album_id', jm_id)),
            "album_name": '',
            "sort": safe_attr(photo, 'sort', 0),
            "image_count": len(photo) if hasattr(photo, '__len__') else 0,
            "page_arr": list(safe_attr(photo, 'page_arr', []) or []),
        }

        album = getattr(photo, 'from_album', None)
        if album:
            photo_data['album_name'] = (
                safe_attr(album, 'name') or safe_attr(album, 'title', '')
            )

        return jsonify({"success": True, "data": photo_data})
    except Exception as e:
        return source_error(_log, '章节详情', jm_id, e)
