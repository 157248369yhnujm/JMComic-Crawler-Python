"""JM 实体对象 → JSON 的序列化工具，消除多份重复代码。"""


def _episode_to_dict(ep) -> dict:
    """统一从 episode_list 的子项（list/tuple/dict）抽取字段。"""
    if isinstance(ep, (list, tuple)):
        pid = ep[0] if len(ep) >= 1 else ''
        sort = ep[1] if len(ep) >= 2 else ''
        title = ep[2] if len(ep) >= 3 else ''
        return {
            "photo_id": str(pid) if pid else '',
            "sort": str(sort) if sort else '',
            "title": str(title) if title else '',
        }
    if isinstance(ep, dict):
        return {
            "photo_id": str(ep.get('photo_id', '')),
            "sort": str(ep.get('sort', '')),
            "title": str(ep.get('title', '')),
        }
    return {"photo_id": '', "sort": '', "title": ''}


def serialize_episode_list(episodes) -> list:
    if not episodes:
        return []
    return [_episode_to_dict(ep) for ep in episodes]


def serialize_search_content_item(content_item) -> dict | None:
    """搜索/排行榜 content 的统一序列化。"""
    if not isinstance(content_item, (list, tuple)) or len(content_item) < 2:
        return None
    album_id, info = content_item[0], content_item[1]
    if not isinstance(info, dict):
        return None
    return {
        "album_id": str(album_id),
        "name": info.get('name', ''),
        "author": info.get('author', ''),
        "tags": info.get('tags', []) or [],
        "views": info.get('views', ''),
        "likes": info.get('likes', ''),
        "page_count": info.get('pages', 0) or info.get('total_pages', 0) or 0,
    }


def serialize_search_page(page, requested_page: int = 1) -> dict:
    """把 JmSearchPage（或 None）转成统一 JSON。"""
    if page is None:
        return {"items": [], "total": 0, "page_count": 0, "current_page": requested_page}
    items = []
    for content_item in getattr(page, 'content', []) or []:
        item = serialize_search_content_item(content_item)
        if item:
            items.append(item)
    return {
        "items": items,
        "total": getattr(page, 'total', 0) or 0,
        "page_count": getattr(page, 'page_count', 0) or 1,
        "current_page": getattr(page, 'page', requested_page) or requested_page,
    }


def serialize_favorites_page(page, requested_page: int = 1) -> dict:
    """收藏夹页面：多了 folder_list 字段。"""
    base = serialize_search_page(page, requested_page=requested_page)
    base["current_page"] = requested_page
    folder_list = []
    folders = getattr(page, 'folder_list', None) if page else None
    if folders:
        for f in folders:
            if isinstance(f, dict):
                folder_list.append({
                    "folder_id": str(f.get('FID', '')),
                    "name": f.get('name', ''),
                })
    base["folder_list"] = folder_list
    return base


def safe_attr(obj, attr: str, default=None):
    """安全获取属性，自动把 None 转 default。"""
    val = getattr(obj, attr, default)
    return default if val is None else val
