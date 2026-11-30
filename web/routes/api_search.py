"""搜索 API — 支持站点搜索、作者搜索、标签搜索等
高级搜索语法（JM API 原生支持）:
  全彩 +人妻      → 必须同时包含「全彩」和「人妻」(AND)
  全彩 -人妻      → 包含「全彩」但排除「人妻」(NOT)
  全彩 人妻       → 包含「全彩」或「人妻」(OR，默认行为)
"""

import logging

from flask import Blueprint, request, jsonify

from services import jm_client_manager
from utils.responses import err
from utils.upstream import source_error
from utils.serialize import serialize_search_page

search_bp = Blueprint('search', __name__)
_log = logging.getLogger('web.api_search')


def get_client():
    """获取（或懒构建）公共 client。"""
    return jm_client_manager.get_public_client()


def clear_client_cache():
    """设置变更后调用，强制重建。"""
    jm_client_manager.invalidate('settings_changed')


@search_bp.route('/api/search', methods=['GET'])
def search():
    """搜索本子
    参数说明:
      q: 搜索关键词（JM API 原生支持 +词 / -词 语法）
      type: 搜索类型 (0=站点搜索, 1=作品, 2=作者, 3=标签, 4=角色)
      page: 页码 (默认1)
      order: 排序方式 (mr=最新, mv=最多观看, mp=最多图片, tf=最多喜欢)
      time: 时间范围 (t=今天, w=本周, m=本月, a=全部)
      category: 分类
      sub_category: 子分类
    """
    query = request.args.get('q', '').strip()
    try:
        search_type = int(request.args.get('type', '0'))
        page_num = int(request.args.get('page', '1'))
        if page_num < 1 or search_type not in (0, 1, 2, 3, 4):
            raise ValueError
    except ValueError:
        return err('搜索页码或类型无效', 400, 'INVALID_QUERY')
    try:
        order_by = request.args.get('order', 'mr')
        time_range = request.args.get('time', 'a')
        category = request.args.get('category', None)
        sub_category = request.args.get('sub_category', None)

        if not query:
            return err('请输入搜索关键词', 400, 'INVALID_QUERY')

        client = get_client()

        search_funcs = {
            0: client.search_site,
            1: client.search_work,
            2: client.search_author,
            3: client.search_tag,
            4: client.search_actor,
        }
        search_func = search_funcs.get(search_type, client.search_site)

        kwargs = {
            'page': page_num,
            'order_by': order_by,
            'time': time_range,
        }
        if search_type == 0:
            if category:
                kwargs['category'] = category
            if sub_category:
                kwargs['sub_category'] = sub_category

        page = search_func(query, **kwargs)
        data = serialize_search_page(page, requested_page=page_num)
        data['current_page'] = page_num

        return jsonify({"success": True, "data": data})
    except Exception as e:
        return source_error(_log, '搜索', f'page={page_num}', e)