"""Normalize Web IDs and report upstream errors without leaking response bodies."""
from jmcomic import JmcomicText
from jmcomic.jm_exception import JmcomicException, MissingAlbumPhotoException, RequestRetryAllFailException, ResponseUnexpectedException

from utils.responses import err


def parse_id(value):
    try:
        parsed = JmcomicText.parse_to_jm_id(value)
        if not parsed.isascii() or not parsed.isdecimal() or not int(parsed):
            raise ValueError
        return str(int(parsed))
    except (ValueError, TypeError, JmcomicException) as error:
        raise ValueError('无效的作品或章节编号') from error


def source_error(logger, operation, target, error):
    if isinstance(error, MissingAlbumPhotoException):
        return err('作品或章节不存在', 404, 'NOT_FOUND')
    if isinstance(error, (OSError, RequestRetryAllFailException)):
        status, code = 503, 'UPSTREAM_UNAVAILABLE'
    else:
        response = error.context.get('resp') if isinstance(error, ResponseUnexpectedException) else None
        # A SDK response can wrap the underlying transport response.
        http_status = getattr(response, 'status_code', None) or getattr(response, 'http_code', None)
        if http_status in (429, 502, 503, 504):
            status, code = 503, 'UPSTREAM_UNAVAILABLE'
        else:
            status, code = 502, 'UPSTREAM_RESPONSE'
    logger.warning('%s %s 失败: %s', operation, target, type(error).__name__)
    message = '上游服务暂时不可用，请稍后重试' if status == 503 else '上游响应无法处理，请稍后重试'
    return err(message, status, code)
