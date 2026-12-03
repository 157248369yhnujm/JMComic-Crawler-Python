import asyncio

from .jm_deduplicate import SimilarAlbum, SimilarAlbumDeduplicator
from .jm_downloader import *

__DOWNLOAD_API_RET = Tuple[JmAlbumDetail, JmDownloader]


def _deduplicate_similar_albums(jm_ids: Set[str], option) -> Tuple[Set[str], List]:
    """
    批量下载相似漫画去重：
    预取所有 album 详情，按标准化核心标题分组，组内择优仅保留一份。

    :param jm_ids: 待下载的 album_id 集合
    :param option: 下载选项
    :return: (过滤后的待下载 jm_id 集合, 被判定为重复跳过的 SkipInfo 列表)

    单个 album 详情获取失败时不判定、不跳过，降级为原有逻辑。
    详情预取为并行执行，避免批量较大时串行等待过久。
    """
    from concurrent.futures import ThreadPoolExecutor

    client = option.build_jm_client()

    def fetch_one(jm_id) -> Optional[SimilarAlbum]:
        try:
            return SimilarAlbum.from_album(client.get_album_detail(jm_id))
        except Exception as e:
            jm_log('batch.dedup', f'相似去重: 获取 [{jm_id}] 详情失败，不参与去重判定: [{e}]', e)
            return None

    with ThreadPoolExecutor(max_workers=min(8, len(jm_ids))) as pool:
        albums = [r for r in pool.map(fetch_one, jm_ids) if r is not None]

    skipped_infos = SimilarAlbumDeduplicator.dedup(albums)
    skipped_ids = {info.album_id for info in skipped_infos}

    for info in skipped_infos:
        jm_log('batch.dedup', f'相似去重: 跳过 [{info.album_id}] [{info.name}], 原因: {info.reason}')

    if skipped_infos:
        jm_log('batch.dedup',
               f'相似去重: 共判定重复 [{len(skipped_infos)}] 本，仅下载剩余 [{len(jm_ids) - len(skipped_ids)}] 本')

    return set(jm_ids) - skipped_ids, skipped_infos


def download_batch(download_api,
                   jm_id_iter: Union[Iterable, Generator],
                   option=None,
                   downloader=None,
                   **kwargs,
                   ) -> Set[__DOWNLOAD_API_RET]:
    """
    批量下载 album / photo

    一个album/photo，对应一个线程，对应一个option

    :param download_api: 下载api
    :param jm_id_iter: jmid (album_id, photo_id) 的迭代器
    :param option: 下载选项，所有的jmid共用一个option
    :param downloader: 下载器类
    """
    from common import multi_thread_launcher

    if option is None:
        option = JmModuleConfig.option_class().default()

    result = set()

    def callback(*ret):
        result.add(ret)

    jm_ids = set(
        JmcomicText.parse_to_jm_id(jmid)
        for jmid in jm_id_iter
    )

    # 相似漫画智能去重（可选开关，默认关闭；仅对 album 批量生效）
    if option.decide_download_deduplicate() and download_api is download_album:
        jm_ids, _ = _deduplicate_similar_albums(jm_ids, option)

    multi_thread_launcher(
        iter_objs=jm_ids,
        apply_each_obj_func=lambda aid: download_api(aid,
                                                     option,
                                                     downloader,
                                                     callback=callback,
                                                     **kwargs,
                                                     ),
        wait_finish=True
    )

    return result


def download_album(jm_album_id,
                   option=None,
                   downloader=None,
                   callback=None,
                   check_exception=True,
                   extra=None,
                   ) -> Union[__DOWNLOAD_API_RET, Set[__DOWNLOAD_API_RET]]:
    """
    下载一个本子（album），包含其所有的章节（photo）

    当jm_album_id不是str或int时，视为批量下载，相当于调用 download_batch(download_album, jm_album_id, option, downloader)

    :param jm_album_id: 本子的禁漫车号
    :param option: 下载选项
    :param downloader: 下载器类
    :param callback: 返回值回调函数，可以拿到 album 和 downloader
    :param check_exception: 是否检查异常, 如果为True，会检查downloader是否有下载异常，并上抛PartialDownloadFailedException
    :param extra: 下载特性（Feature），下载时动态挂载的附加行为上下文。会自动根据上下文（如 album/photo 来源）自适应参数行为。支持单个 Feature、FeatureChain、或列表
    :return: 对于的本子实体类，下载器（如果是上述的批量情况，返回值为download_batch的返回值）
    """

    if not isinstance(jm_album_id, (str, int)):
        return download_batch(download_album, jm_album_id, option, downloader, extra=extra)

    with new_downloader(option, downloader) as dler:
        # 注册 Feature 及来源，由 downloader 在 after_album 钩子中自动执行
        dler.add_features(extra, 'download_album')
        album = dler.download_album(jm_album_id)

        if callback is not None:
            callback(album, dler)
        if check_exception:
            dler.raise_if_has_exception()
        return album, dler


def download_photo(jm_photo_id,
                   option=None,
                   downloader=None,
                   callback=None,
                   check_exception=True,
                   extra=None,
                   ):
    """
    下载一个章节（photo），参数同 download_album
    """
    if not isinstance(jm_photo_id, (str, int)):
        return download_batch(download_photo, jm_photo_id, option, downloader, extra=extra)

    with new_downloader(option, downloader) as dler:
        # 注册 Feature 及来源，由 downloader 在 after_photo 钩子中自动执行
        dler.add_features(extra, 'download_photo')
        photo = dler.download_photo(jm_photo_id)

        if callback is not None:
            callback(photo, dler)
        if check_exception:
            dler.raise_if_has_exception()
        return photo, dler


def new_downloader(option=None, downloader=None) -> JmDownloader:
    if option is None:
        option = JmModuleConfig.option_class().default()

    if downloader is None:
        downloader = JmModuleConfig.downloader_class()

    return downloader(option)


def create_option_by_file(filepath):
    return JmModuleConfig.option_class().from_file(filepath)


def create_option_by_env(env_name='JM_OPTION_PATH'):
    from .cli import get_env

    filepath = get_env(env_name, None)
    ExceptionTool.require_true(filepath is not None,
                               f'未配置环境变量: {env_name}，请配置为option的文件路径')
    return create_option_by_file(filepath)


def create_option_by_str(text: str, mode=None):
    if mode is None:
        mode = PackerUtil.mode_yml
    data = PackerUtil.unpack_by_str(text, mode)[0]
    return JmModuleConfig.option_class().construct(data)


create_option = create_option_by_file


def new_async_downloader(option=None, downloader=None):
    from .jm_async_downloader import JmAsyncDownloader
    if option is None:
        option = JmModuleConfig.option_class().default()

    if downloader is None:
        downloader = JmAsyncDownloader

    return downloader(option)


async def download_album_async(jm_album_id,
                               option=None,
                               downloader=None,
                               callback=None,
                               check_exception=True,
                               extra=None,
                               ):
    """
    异步下载一个本子（album），包含其所有的章节（photo）。

    - 支持批量下载（当 jm_album_id 为可迭代对象时）
    - 返回 (album, downloader) 元组
    """
    if not isinstance(jm_album_id, (str, int)):
        return await download_batch_async(download_album_async,
                                          jm_album_id,
                                          option,
                                          downloader,
                                          extra=extra
                                          )

    async with new_async_downloader(option, downloader) as dler:
        dler.add_features(extra, 'download_album')
        album = await dler.download_album(jm_album_id)

        if callback is not None:
            callback(album, dler)
        if check_exception:
            dler.raise_if_has_exception()

        return album, dler


async def download_photo_async(jm_photo_id,
                               option=None,
                               downloader=None,
                               callback=None,
                               check_exception=True,
                               extra=None,
                               ):
    """
    异步下载一个章节（photo）。
    """
    if not isinstance(jm_photo_id, (str, int)):
        return await download_batch_async(download_photo_async,
                                          jm_photo_id,
                                          option,
                                          downloader,
                                          extra=extra
                                          )

    async with new_async_downloader(option, downloader) as dler:
        dler.add_features(extra, 'download_photo')
        photo = await dler.download_photo(jm_photo_id)

        if callback is not None:
            callback(photo, dler)
        if check_exception:
            dler.raise_if_has_exception()

        return photo, dler


async def download_batch_async(download_api,
                               jm_id_iter,
                               option=None,
                               downloader=None,
                               **kwargs,
                               ):
    """
    异步批量下载 album / photo。
    - 容错机制：单个 album/photo 失败不会中止整批，也不会丢失其它已完成结果。
    """
    if option is None:
        option = JmModuleConfig.option_class().default()

    jm_ids = list(dict.fromkeys(JmcomicText.parse_to_jm_id(jmid) for jmid in jm_id_iter))

    # 相似漫画智能去重（可选开关，默认关闭；仅对 album 批量生效）
    if option.decide_download_deduplicate() and download_api is download_album_async:
        filtered_ids, _ = _deduplicate_similar_albums(set(jm_ids), option)
        jm_ids = [jm_id for jm_id in jm_ids if jm_id in filtered_ids]

    results = await asyncio.gather(
        *(download_api(jmid, option, downloader, **kwargs) for jmid in jm_ids),
        return_exceptions=True,
    )

    # 失败不抛出，但要记录，便于排查
    result_set = set()
    for jmid, r in zip(jm_ids, results):
        if isinstance(r, BaseException):
            jm_log('async.batch.failed', f'批量下载失败: [{jmid}], 异常: [{r}]', r)
        else:
            result_set.add(r)

    return result_set
