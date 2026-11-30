# Web 稳定性体检与修复报告

分支为 `fix/stability-and-edge-cases`。在隔离工作树中，`f10792a` 收录现有 Web 源码与直接依赖，`a3e50fd` 锁定正常流程。源码基线仅包含源码、测试及静态资产，用户数据库、配置、备份、缓存和漫画文件均留在原工作区。

## 验证结果

初始正常基线通过 20 项 Python 测试和 88 项 JavaScript 测试。每组修复执行了相应复现与正常基线。

首次交付在干净 Python 虚拟环境中通过 **67 项 Web Python 测试、24 项 SDK 离线测试、89 项 Node 测试**。Web Python 测试包括 5 项 Playwright 场景和一次真实 Waitress 启动检查。下载中断恢复通过终止测试进程验证。上游故障、图片和收藏接口由离线替身提供，测试使用独立临时书架、配置、SQLite 和模拟账号。

正常基线覆盖首页、排行、搜索、详情、在线翻页及切章、整本及批量下载、目录及 ZIP 阅读、登录、收藏夹筛选和已有添加收藏接口。验证环境为 Linux、Python 3.14.4、Node 22.22.1 和系统 Chrome 158。Playwright Chromium 安装器在当前 Ubuntu 26.04 返回平台不受支持，浏览器测试使用系统 Chrome。

### 1. 下载任务与文件落盘

- **P0，取消单章会删除原有图片。** 原任务直接写公开目录，取消时递归删除整目录。改为任务专属暂存和限定清理范围。故障测试验证原图字节一致、队列继续运行。涉及 `download_manager.py`、`download_storage.py`。
- **P1，重复提交、单图失败、长标题和打包异常会产生重复任务或错误完成态。** 去重和入队共享同一把锁。图片及 ZIP 校验先于发布，正常布局和展示标题保留，异常文件名按字节限定。单章任务合并已有 ZIP。测试覆盖 16 次重复提交、并发上限、超时后重试、ZIP-only 合并、保留旧目录时优先使用新版 ZIP、特殊字符与长 Unicode 标题。涉及 `download_manager.py`、`download_storage.py`、`db.py`。
- **P1，重启丢队列和任务状态。** 以 SQLite 记录恢复原任务 ID 和队列顺序。中断的下载自动重跑一次，已发布流程从持久化记录继续，第二次中断标记失败。测试分别在写图和发布后落库前终止进程，并核对旧文件与恢复后的图数。涉及 `app.py`、`download_manager.py`、`download_storage.py`、`db.py`。

### 2. 持久化与并发一致性

- **P0，空删除目标可能误指下载根目录。** 验证目标并优先使用登记路径，保护下载根目录与暂存目录。真实路由测试覆盖空目标、按 ID 删除 ZIP 和其他作品保留。涉及 `routes/api_local.py`、`db.py`。
- **P0，数据库损坏可导致服务启动失败。** 保留原文件并启动降级服务。在线详情和直接文件阅读可用，书架查询和下载变更报告 503。临时损坏数据库测试核对原文件字节一致。涉及 `app.py`、`db.py`、`routes/api_album.py`、`routes/api_download.py`。
- **P1，并发保存会覆盖设置，写入中断会截断 JSON。** 设置更新和清空凭据共用加锁读改写及同目录原子替换。章节替换采用 SQLite 事务。测试覆盖不同设置键并发更新、磁盘写入故障和章节批量回滚。涉及 `option_builder.py`、`routes/api_settings.py`、`db.py`。
- **P1，外部删改后书架路径或图数滞后，重扫可能覆盖真实章节 ID。** 重扫按实际目录和 ZIP 更新索引，保留已有章节 ID、手动标签与阅读记录。测试覆盖目录移走、同 ID 的 ZIP 改名和旧目录新增图片。涉及 `db.py`、`routes/api_local.py`、`static/js/pages/local.js`。
- **P1，收藏写入超时可能二次翻转，迟到的续期可能恢复已退出的会话。** 新增收藏状态查询和取消接口，详情页及收藏夹提供操作入口。同账号同作品串行处理，达到目标状态直接成功，写入结果不明确时回读。登录刷新提交时校验会话版本。测试覆盖重复取消、写入后超时、状态缺失、退出与续期并发，以及真实浏览器操作。涉及 `routes/api_favorites.py`、`services/jm_client_manager.py`、`static/js/pages/favorites.js`、`static/js/pages/album.js` 和 SDK 的 `jm_client_impl.py`。 [上游收藏接口实现](https://raw.githubusercontent.com/hect0x7/JMComic-Crawler-Python/master/src/jmcomic/jm_client_impl.py)

### 3. 爬虫与网络容错

- **P1，失效域名或过多重试可拖住请求，缺失内容与临时故障难以区分。** 给 Web 请求设定重试预算并处理限流、域名回退、BOM 和单图超时。有效空搜索继续显示空态，缺失 ID 与服务故障返回不同状态。测试注入 429、503、图片 404、超时、缺字段和域名失效。涉及 `utils/upstream.py`、搜索、排行、详情与图片路由，以及 SDK 的 `jm_client_impl.py`、`jm_option.py`。

### 4. 在线与本地阅读器

- **P1，切章和列表旧请求继续消耗资源，迟到列表可能覆盖新版。** 后发请求取消早先请求，应用结果前检查归属。离开阅读器时释放模板请求、预取图片、观察器、计时器和监听。Playwright 验证搜索和切章实际取消，并在 160 页章节中验证图片失败重试、跳页及离屏释放。涉及 `templates/reader.html`、`static/js/pages/reader.js`、搜索、排行及收藏页面。

### 5. 前后端状态同步与日志

- **P1，多路订阅会误判状态事件，首个快照后断开会留下订阅。** 每个订阅独立序列化，先订阅再采集快照，并在队列溢出后重新同步。轮询和主动刷新共用新旧响应判定。测试覆盖多订阅者、断开、缓冲溢出和迟到快照。涉及 `routes/api_stream.py`、`static/js/app.js`。
- **P2，Web 日志被送入依赖 SDK 字段的格式器。** Web 认证和客户端管理使用各自日志命名空间。浏览器基线记录意外控制台错误、页面异常、Promise 拒绝、HTTP 4xx/5xx 和后端警告。涉及 `routes/api_favorites.py`、`services/jm_client_manager.py`、`tests/test_web_end_to_end.py`。

### 6. 依赖、句柄与缓存

- **P1，ZIP 外部替换后可能读取旧句柄，LRU 淘汰也可能关闭使用中的句柄。** 通过文件标识识别替换，在借用期间保留句柄，发布和删除前释放对应缓存。测试覆盖同时间戳替换和读取期间淘汰。涉及 `zip_cache.py`、`routes/api_local.py`、`download_storage.py`。
- **P2，HTTP 会话、元数据锁、SQLite 句柄及过期缓存可能积累。** 限量复用并关闭 CDN 会话，限制元数据缓存，释放空闲请求锁。Flask 请求、后台标签任务和完成调度的下载线程均关闭自己的 SQLite 连接。原子写入缓存，后台按原七天策略检查活跃子目录。测试验证会话淘汰、下载线程关闭连接、活跃目录中的文件过期及中断后的暂存处理。涉及 `cache_files.py`、`app.py`、`db.py`、`download_manager.py` 和图片路由。

## 登录专项复查

- 实测账号认证成功并取得会话令牌。修复前，同一会话的 8 次收藏夹读取中有 2 次收到上游 HTTP 401，旧逻辑直接提示登录过期。在同一认证主机的连接对照中，复用连接的 14 次读取均成功。每次新建连接的 7 次读取中有 6 次返回 401。不同 API 镜像对该会话的接受情况也不同，应用内无法进一步确认上游内部拒绝原因。
- 登录、收藏及状态查询共享独立的串行 HTTP 会话，并固定使用实际接受认证的镜像。偶发 401 只对只读请求做有限复查。退出、替换会话和认证失败会释放连接，公共客户端初始化与登录使用独立的锁。
- 给域名目录设置短超时和失败后的重试冷却。注入目录全部超时后，客户端用备用地址成功取得初始化 Cookie。备用地址与上游 SDK 公布的域名一致。 [上游域名配置](https://raw.githubusercontent.com/hect0x7/JMComic-Crawler-Python/master/src/jmcomic/jm_config.py)
- 修复版再次真实登录成功，连续 12 次收藏夹读取成功。全量回归通过 75 项 Web Python 测试、24 项 SDK 离线测试和 89 项 Node 测试。账号凭据仅用于本次内存验证。

## 暂缓的较大改动

- 跨进程任务租约与共享队列。恢复测试使用现有单 Waitress 进程、内部多线程的部署方式。
- 全局缓存字节配额和磁盘压力驱逐。当前按七天时效清理，持续访问的大书库需要单独选择配额策略。
- 长章节 DOM 虚拟化及原生内存预算。当前保留布局和手势，验证图片加载、解码和引用释放。
- 第三方 `zhconv` 1.4.3 首次读取词典产生一次 `ResourceWarning`。SDK 测试通过，依赖中的读文件实现可独立跟进。

## 一键回归

首次配置需要 Python 3.11+、Node 20+ 和 Chromium 或 Chrome。在分支的仓库根目录运行：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e . -r web/tests/requirements.txt
python -m playwright install chromium
```

系统已有 Chrome 或 Chromium 时可使用现有浏览器。脚本会自动查找，也支持通过 `JM_TEST_CHROMIUM` 指定浏览器可执行文件，或通过 `PYTHON` 指定测试环境的解释器。

```bash
bash web/tests/run-regression.sh
```

升级时沿用现有 JSON、SQLite 书架与漫画图片文件布局。应用创建任务记录和覆盖状态所需的附加 SQLite 表。新任务的暂存目录为下载根目录下的 `.jmcomic-staging`。
