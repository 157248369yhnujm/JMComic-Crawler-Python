# JMComic Web 全面排查与修复交接文档（FIX_PROGRESS.md）

> 本文档为完整交接与进度追踪文档，包含**已完成项、Git 检查点、全部未完成缺陷的详尽审计细节（文件/行号/触发条件/根因/修复方案/实测证据）、已有测试约束及验证脚本路径**。
> Stage 1–5 的实现与回归现已落在目标分支。第四节保留原审计依据，最终验证记录见第五节。

---

## 一、环境、目录与硬性约束

### 1. 关键目录与文件位置
- **仓库根目录**：`/home/jiangxing/JMComic-Crawler-Python`
- **本交接文档**：`/home/jiangxing/JMComic-Crawler-Python/FIX_PROGRESS.md`
- **Web 后端源码**：`/home/jiangxing/JMComic-Crawler-Python/web/`（路由在 `web/routes/`，服务在 `web/services/`，工具在 `web/utils/`）
- **Web 前端源码**：`/home/jiangxing/JMComic-Crawler-Python/web/frontend/src/`（构建产物输出至 `web/static/`）
- **自动化测试目录**：`/home/jiangxing/JMComic-Crawler-Python/web/tests/`
- **Python 虚拟环境**：`/home/jiangxing/JMComic-Crawler-Python/web/venv/bin/python`
- **前期完整审计报告（只读参考）**：`/home/jiangxing/.gemini/antigravity/brain/3d677723-8cd2-49b5-ad24-43da24ff135c/audit_report.md`
- **原隔离环境动态审计脚本（最终回放见第五节）**：
  - 后端 23 项复现脚本：`/home/jiangxing/.gemini/antigravity/brain/3d677723-8cd2-49b5-ad24-43da24ff135c/scratch/verify_backend.py`
  - 前端/阅读器 Playwright 复现脚本 1：`/home/jiangxing/.gemini/antigravity/brain/3d677723-8cd2-49b5-ad24-43da24ff135c/scratch/verify_frontend_e2e.py`
  - 前端/阅读器 Playwright 复现脚本 2：`/home/jiangxing/.gemini/antigravity/brain/3d677723-8cd2-49b5-ad24-43da24ff135c/scratch/verify_frontend_part2.py`

### 2. 常用命令
```bash
# 完整回归测试（Python 后端 + Playwright E2E + SDK 去重 + Node 单测）
bash web/tests/run-regression.sh

# 前端 TypeScript 类型检查 & 生产构建（输出到 web/static/）
cd web/frontend && ./node_modules/.bin/tsc --noEmit && npm run build

# 仅跑单个 Python 测试文件
PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 web/venv/bin/python -m unittest web/tests/test_audit_stage1_backend_routes.py -v

# Git 提交（仓库未配置全局 user.name/email，提交时带 -c 参数）
git -c user.name="Audit Fixer" -c user.email="audit@local" commit -m "..."
```

### 3. 硬性红线（务必遵守）
1. **严格保护真实用户数据**：禁止修改 `web/data/library.db`、`web/user_settings.json`、`web/cover_cache/` 及真实下载目录；所有测试必须通过 `web/tests/isolated_web.py` 或临时目录隔离运行。
2. **禁止在浏览器中加载真实漫画内容或真实漫画图片**：所有浏览器/Playwright 测试仅允许使用纯色合成 PNG 模拟数据（如 `isolated_web.fixture_png()` 或 `PIL.Image.new(...)`）。
3. **禁止削弱或删除已有测试**：保持原有 UI 风格、视觉布局与向后兼容性；每项修复须补充回归测试，**未经测试验证的项不得标为已完成**。
4. **已排除的误报**：审计阶段曾怀疑 `ReaderView` 90° 旋转横图会被 Flexbox `flex-shrink: 1` 挤压，已在真实 Chromium 单页模式和卷轴模式下实测**未复现**（尺寸完全正常），无需修改。

---

## 二、当前 Git 状态与阶段进度

- **当前分支**：`fix/full-audit-remediation`（基于 `master` 切出；`src/jmcomic/` 下存在用户原有的未暂存改动，请勿动它，仅提交 `web/` 及 `FIX_PROGRESS.md` 相关变更）
- **接管时的 `web/` 状态**：干净，HEAD 为交接提交 `896a09e`。保留仓库根目录和 SDK 的原有改动。

| 阶段 | 内容 | Git Commit | 验证状态 |
| --- | --- | --- | --- |
| Checkpoint 0 | 修复前 `web/` 源码基线快照 | `6566bb5` | 已通过（94 Py + 30 SDK + Node + tsc） |
| **Stage 1（已完成）** | 后端安全、设置校验、客户端生命周期、收藏分页与 401 刷新、排行/搜索校验、封面安全与解扰、`app.py`/`cache_files.py` | `dc84552` | **已通过**（104 Py + 30 SDK + Node 全绿，新增 `web/tests/test_audit_stage1_backend_routes.py` 10 项测试） |
| **Stage 2（已完成）** | 后端核心：`tag_manager.py`、`db.py`、`download_storage.py`、`download_manager.py`、`migrate_to_db.py`、`api_album.py`、`api_download.py`、`api_stream.py`、`api_local.py` | `2c8842f` | 115 项 Web、30 项 SDK、21 项 Node 测试通过 |
| **Stage 3（已完成）** | 前端核心：`client.ts`、`routerStore.ts`、`main.tsx`、`transferStore.ts`、`selectionStore.ts`、`authStore.ts`、`libraryStore.ts`、`bookmarkStore.ts`、`coverLoader.ts`、`format.ts`、`tagLogic.ts`、`queueParser.ts`、`BookTagModal.tsx`、`TagStudioModal.tsx`、`OnlineBatchBar.tsx`、`Pagination.tsx`、`TransferDrawer.tsx` | `c264b11` | TypeScript、生产构建、27 项 Node 测试及导航浏览器回归 |
| **Stage 4（已完成）** | 前端页面与阅读器：全部 9 个页面 + `ReaderView.tsx` + `scrollPhysics.ts` + 前端构建至 `web/static/` | `6c104f4` | 类型检查、生产构建、120 项 Web 回归及 4 项新增 Chromium 用例通过 |
| **Stage 5（已完成）** | 独立复审、追加修复、动态验证和最终回归 | 本台账更新所在的提交 | 133 项 Web、30 项 SDK、27 项 Node 通过，18 个后端动态场景及 25 个浏览器场景未复现原缺陷 |

### 接管实施记录

- Stage 1 复核确认 `dc84552` 与 `896a09e` 均在目标分支，重跑交接基线通过 104 项 Web、30 项 SDK 和 21 项 Node 测试。
- Stage 2 以合成 PNG/JPEG 与临时 SQLite 数据库新增 11 项回归，覆盖标签事务与并发、归档重扫、缓存过期、混合章节与条件请求、后台同步恢复、删除互斥、导出、损坏归档和下载队列。迁移 CLI 的 `--help` 实测通过。
- ZIP 增量重建逐项完成旧文件的校验后写入新包。目录与 ZIP 共用章节识别及排序。PDF 和长图在现有暂存发布流程中生成，单章导出使用含章节编号的文件名。
- Stage 3 补齐路由返回、取消分类、下载事件一致性、账户缓存、标签编辑及覆层交互。手动标签按规范名展示，保存继续使用原始拼写。浏览器验证使用 `web/tests/isolated_web.py` 的合成图片与模拟上游。
- Stage 4 修复页面失败恢复、章节入口、书架删除同步及阅读器交互，重建静态产物。Stage 5 保留同本书的章节选择入口，同时将书签写入绑定至成功解析的当前路由。
- 独立复审发现的跨阶段缺陷已修复。重扫、详情和读图采用同一套逐章来源优先级。追加下载保留未更新章节的有效归档图片，更换后缀按页面编号更新。导出分批生成，清理过时分卷前验证内容指纹。根目录切换、空目录重扫、代理探测、收藏写入 401、空分页回退、保存时并行编辑与离线图片缓存均有修正。

---

## 三、Stage 1 已完成并验证项（Commit `dc84552`）

以下缺陷已从根因修复并通过全量回归（104 项 Python 测试 + 30 项 SDK 测试 + Node 测试）：

- **[P0-1] 批量封面接口路径穿越**：`api_cover.py` & `api_local.py` 对 `ids` 做 `parse_id` 校验，`_resolve_disk_path` / `_get_local_cover_cache_path` 使用 `safe_join`；非 dict/list 返回 400。
- **[P0-2] `PUT /api/settings` YAML 注入与持久化 DoS**：`option_builder.py` 新增 `validate_settings_updates` + `_coerce_int` 安全转义；`api_settings.py` 校验键白名单/类型/范围并预演 `build_option`，非法输入返回 400。
- **[P0-3] `GET /api/local/dir-image` 非图片文件泄露 & `safe_join` 空字节 500**：`utils/security.py` 拦截 `\x00` 与 `.` 并统一抛 `UnsafePathError`；`api_local.py` 限制单层非保留目录（拒绝 `zip`/`.jmcomic-staging`）及图片扩展名白名单。
- **[P0-7] `GET /api/favorites` 恒返回 `current_page: 1`**：`utils/serialize.py` `serialize_favorites_page` 支持 `requested_page`；`api_favorites.py` 透传 `page_num` 并校验 `page >= 1`（非法返回 400）。
- **[P0-8 后端部分] 保存无关设置静默登出**：`jm_client_manager.invalidate(..., keep_auth=True)`；`api_settings.py` 仅在 `proxy`/`client_impl`/`jm_username`/`jm_password` 变化时销毁登录态，变更 `download_dir` 时自动 `os.makedirs`。（前端同步见 Stage 4 的 `SettingsPage.tsx`）
- **[P1-1 / P2-10 的 `option_builder.py` 部分]**：修复 `build_option_with_extras` 的 4 空格 YAML 语法错误与 `{{Aid}}` 双括号，保留 `custom_image_filename` 并优先使用 `photo.album_index`。（Web 导出管线见 Stage 2 和 Stage 5）
- **[P1-2] 封面回退解扰参数错误**：`api_cover.py` 从 `/media/photos/{photo_id}/{img_name}` URL 提取真实 `photo_id` 与无后缀文件名传入 `_descramble_image`，并 `parse_id` 规范化 `album_id`。
- **[P2-5] 收藏状态/增删接口 401 未刷新会话**：`api_favorites.py` `_favorite_result` 补齐 `_auth_rejected` → `refresh_auth_client` 重试。
- **[P2-6] `jm_client_manager` 签名共享漏检设置变更**：拆分为 `_public_signature` 与 `_auth_signature` 独立检测，快路径同步生效；补全 `authenticate` 登录后异常的会话关闭清理；修复 `get_cdn_domain()` 不触发网络初始化。
- **[P2-7] `api_cover` 负缓存失效与无意义 stat 锁**：引入 `_RESOLVE_MISS` 哨兵区分未命中与负缓存；`_cover_exists_from_path` 改为 5 秒短 TTL 真正复用 stat 结果。
- **[P3-1 / P3-2 / P3-3 阶段一路由部分]**：`/api/cover/invalid` 返回 400 JSON、`/api/ranking` & `/api/categories` & `/api/search` 参数校验统一返回 400 与 `source_error`、`/api/settings/test-proxy` 拒绝空/非法代理并返回 400 且探测当前域名列表；`app.py` 损坏库重置 `_db_instance`、隔离 `okuma_volume_config` 的 DB 缓存异常、去重过滤 `127.*` 局域网 IP；`cache_files.py` 按目录追踪清理冷却并在线程启动失败时回滚；`api_cover._try_serve_local_image` 复用 `_find_album_dir` 与 `borrow_archive`。

---

## 四、已处理缺陷的原始技术清单

### Stage 2 已完成 · 后端核心

> **已核查的环境信息**：`web/venv` 中已安装 `Pillow 12.2.0`，**未安装 `img2pdf`**。
> **已核查的现有测试约束**：`web/tests/test_tags.py:97` 明确断言 `update_tag_rule({'action': 'rename', 'name': '校园', 'target': '校園'})`（简繁同义别名重命名）必须抛出 `ValueError`！因此修复纯大小写重命名时，**仅放行 `target.casefold() == name.casefold() and target != name`**（纯 ASCII/大小写拼写变更），不要放行简繁同义别名。

#### 1. `web/tag_manager.py` & `web/db.py`（对应 **P1-4**、**P1-5 后端**、**P1-7**、**P2-4**、**P3-3**）
- **[P1-4a] 合并到前缀标签失败**（`web/tag_manager.py:212-225`，已动态实测确认）：
  - 根因：`normalize_tag` 用全角 `：` 构造 `'作者：Alice'` 等，但 `update_tag_rule` 第 215 行 `clean_text(body['target'])` 执行 NFKC 将 `：` 转为半角 `:`，导致 `target not in existing` 恒报 `ValueError('请选择已有的目标标签')`。
  - 修复：`action == 'merge'` 时，用 `resolved_target = self._resolve_tag(body['target'], rules)[0]` 对照 `existing`，命中后令 `target = resolved_target`；再检查 `if target == name: raise ValueError('不能合并到自身或同义标签')`。
- **[P1-4b] 纯大小写重命名失败**（`web/tag_manager.py:218-233`，已动态实测确认）：
  - 根因：对已有标签 `'demo'` 执行 `rename` 到 `'DEMO'` 时，`_resolve_tag('DEMO', rules)[0]` 为 `'demo'`，触发第 218 行 `'名称已存在，请使用合并'` 与第 223 行 `'不能合并到自身或同义标签'`。
  - 修复：区分 `is_case_only = (target != name and target.casefold() == name.casefold())`。若 `is_case_only` 为真（且 `target` 不在 `rules` 中作为指向其他标签的规则），跳过同义冲突拦截，写入 `name -> target` 与 `target -> NULL` 两条规则（注意不要破坏 `test_tags.py:97` 的 `校园 -> 校園` 报错断言）。
- **[P1-4c] `类型：` / `類型：` 规范化非幂等**（`web/tag_manager.py:42-44, 54`，已动态实测确认）：
  - 根因：`normalize_tag('类型：单行本')` 输出 `'作品类型：单行本'`，但 `PREFIXES` 缺少 `'作品类型'` / `'作品類型'`，再次规范化变成 `('作品类型:单行本', 'other', False)`，导致无法移除或建规则。
  - 修复：在 `PREFIXES` 中补齐 `'作品类型': 'type', '作品類型': 'type'`（确认 `CATEGORIES` 中所有中文前缀都在 `PREFIXES` 中）。
- **[P1-4d] `add_tag_batch` / `remove_tag_batch` 无事务且物理删除被排除的手动标签**（`web/db.py:296-318`，已动态实测确认）：
  - 根因：两方法均无 `with self.transaction():`；且 `add_tag_batch` 读被 `tag_exclusions` 过滤后的手动标签再整段 `DELETE + INSERT`，导致被排除的手动标签从 `album_tags` 物理消失并残留孤儿排除行。
  - 修复：两者均包裹 `with self.transaction():`；`add_tag_batch` 改为对存在的 `album_id` 直接 `INSERT OR IGNORE INTO tag_originals` 与 `INSERT OR IGNORE INTO album_tags`，再删除匹配的 `tag_exclusions`。
- **[P1-5 后端配合]**：在 `tag_manager.py:186-193` 的 `album_tag_info` 中保持 `manual_tags` 兼容旧测试（`test_tags.py:60`），可额外提供 `manual_tags_canonical` 或让前端 `BookTagModal.tsx` 在 Stage 3 通过 `all_tags[].aliases` 映射比对（两者结合最稳妥）。
- **[P1-7] 书架重扫 3 处缺陷**（`web/db.py:199-203, 504-612`，已动态实测确认）：
  1. `_find_album_in_fs` 第 607 行 `re.search(rf'JM{album_id}', entry.name)` 缺少右边界 `(?!\d)`，`resync_album('123')` 误匹配 `[JM12345] ...`；且忽略 `existing['album_dir']`（导致 `download_storage` 创建的无 `[JMxxx]` 前缀目录找不到）且未跳过 `.jmcomic-staging`。
  2. `resync_from_filesystem` 第 544 行扫完目录后将 `aid` 加入 `scanned_ids` 即跳过 ZIP，忽略 `web_download_coverage.prefers_archive=1`，导致旧目录覆盖新版完整 ZIP 的页数和章节数。
  3. 外部删除旧目录只剩 ZIP 后重扫，`_scan_album_zip` 传 `album_dir=""`，但 `upsert_album` 第 199 行 `CASE WHEN excluded.album_dir <> '' THEN ... ELSE albums.album_dir END` 拒绝清空已删目录路径。
  - 修复：正则改为 `rf'JM{re.escape(album_id)}(?!\d)'`，`_find_album_in_fs` 优先查 `existing.get('album_dir')` 并排除 `.jmcomic-staging`；`resync_from_filesystem` 查询 `prefers_archive` 集合，对 `prefers_archive=1` 的条目以 ZIP 为主统计（并保留仍存在的 `album_dir`）；`upsert_album` 增加 `clear_missing_dir: bool = False`，扫描 ZIP-only 且原目录已不存在时置空 `album_dir`。
- **[P2-4] `album_cache` / `photo_cache` 永不过期**（`web/db.py:842-904`, `web/routes/api_album.py:29-31`，已动态实测确认）：
  - 修复：`get_album_cache(album_id, max_age=6*3600)` 与 `get_photo_cache(photo_id, max_age=24*3600)` 校验 `cached_at`；`api_album.py` 支持 `?refresh=1` 强制跳过缓存（同时兼容旧测试无参调用）。
- **[P3-3 `db.py` 细节]**（`web/db.py:632-757`）：
  - `_scan_album_dir` 和 `_scan_album_zip` 写封面缓存改用 `cache_files.atomic_cache_write`；`_scan_album_dir` 第 641 行去掉 `len(prefix) == 3` 限制改为 `prefix.isdigit()`（支持 >=1000 章）；`_scan_album_zip` 第 726 行过滤允许图片扩展名并统计无 `_` 前缀图片。

#### 2. `web/download_storage.py`、`web/download_manager.py`、`web/routes/api_download.py`、`web/routes/api_stream.py`（对应 **P0-6**、**P0-9**、**P1-1**、**P1-13 后端**、**P1-14**、**P2-9**、**P2-10**、**P3-1**）
- **[P0-6] 损坏 `previous_zip` 静默注入 0 字节文件 / `zlib.error` 崩溃**（`web/download_storage.py:101-117`，已动态实测确认）：
  - 根因：先 `archive.open(member, 'w')` 再 `copyfileobj`，读坏块抛 `BadZipFile` 后退出 `with` 会提交 0 字节有效 CRC 条目进 `archive.zip`，后续不丢弃脏包直接继续写，且 `testzip()` 返回 `None` 放行；Deflate 损坏抛 `zlib.error` 未捕获。
  - 修复：先完整读入旧包成员（或捕获 `(BadZipFile, OSError, zlib.error, RuntimeError)` 后在外部重建一个全新的 `stage / 'archive.zip'` 仅打包 `rebuilt_members`），绝不复用已污染的 `archive.zip`。
- **[P0-9] 空 `download_dir` 写进源码目录**（`web/download_manager.py:365`）：
  - 修复：`raw_dir = settings.get('download_dir') or DEFAULT_SETTINGS['download_dir']` 后再 `Path(raw_dir).resolve()`。
- **[P1-1] 实现 `export_zip` / `export_pdf` / `export_long_img`**（`web/download_manager.py:366-369, 615-633, 662-686`, `web/download_storage.py:91-199`，已动态实测确认）：
  - `export_zip=True` 时在任务级覆盖 `zip_enabled=True`。
  - `export_pdf=True` 时使用已安装的 Pillow 在 `stage` 阶段生成多页 PDF（`first.save(..., 'PDF', save_all=True, append_images=rest)`）并在 `publish_download` 原子发布至 `root / _bounded_name(title, root, prefix=f'[JM{aid}] ', suffix='.pdf')`。
  - `export_long_img=True` 时使用 Pillow 纵向拼接页面（若总高超过 60000px 自动分卷避免 PNG 极限）并原子发布至 `root / _bounded_name(title, root, prefix=f'[JM{aid}] ', suffix='.png')`。
- **[P2-10] `archive_only=True` 误报 `FileExistsError`**（`web/download_storage.py:74-82`）：
  - 修复：当 `archive_only=True`（发布不写目录）时不因同名目录存在报错；当 `[JM{aid}] ...` 目录已存在且非符号链接时允许复用同一 `aid` 目录。
- **[P1-13 后端] SSE 漏推排队/清空 + 队列排序与倒序统一**（`web/download_manager.py:90-144, 447-452, 742-756`, `web/routes/api_stream.py:57-58`, `web/routes/api_download.py:60-160`，已动态实测确认）：
  - `DownloadTask` 新增 `created_at: float = field(default_factory=time.time)`；`api_download.py` 与 `api_stream.py` 统一按 `created_at`（或 `start_time or created_at`）倒序排列，避免 `queued` 任务因 `start_time=0` 沉底。
  - `_enqueue` 后若任务仍为 `queued`（未立即被 `_try_start_next` 启动），显式调用 `_emit_event(task, 'status')`；`clear_history` 清理后广播 `'snapshot'`（或 `'cleared'`）事件。
  - `api_download.py` 校验 `POST /api/download/batch` 的 `ids` 必须是 `list`、`type` 必须是 `'album'`/`'photo'`，并对错误请求返回合适的 HTTP 400/404（注意核对 `web/tests/test_download_stability.py`、`test_web_smoke.py` 对 `api_download.py` 状态码的既有断言，切勿破坏现有测试）。
- **[P1-14] `ProgressDownloader.after_image` 每 0.5s 重置 `downloaded_mb` 且并发无锁**（`web/download_manager.py:188-263`，已动态实测确认）：
  - 修复：`DownloadTask` 新增 `_total_bytes: int = 0` 与 `_progress_lock = threading.Lock()`，用 `_total_bytes` 计算 `downloaded_mb`，用 `_last_bytes` 仅算 0.5s 速度窗口；按 `photo_id` 追踪每章完成图数，所有进度读写在 `_progress_lock` 下完成。
- **[P2-9] `restore_tasks` 容错与旧暂存覆盖 + `_dedup_similar` 未规范化 ID**（`web/download_manager.py:299-330, 514-583, 730-740`）：
  - 修复：`restore_tasks` 防御性校验每条 JSON（缺字段/非 dict 跳过并删除），`_remove_stage` 捕获 `(OSError, ValueError)`；同 `jm_id` 新任务发布完成时清理该 `jm_id` 残留的旧失败 `publishing` 持久化记录；`_dedup_similar` 入口统一用 `parse_id` 规范化 `jm_ids` 和 `meta`。

#### 3. `web/routes/api_local.py` & `web/migrate_to_db.py`（对应 **P1-3**、**P1-6**、**P2-1**、**P2-2**、**P2-3**、**P2-8**、**P2-11**、**P3-1**）
- **[P1-3] `serve_local_image` 拼接文件名导致 0-indexed 跳页/混合后缀失效**（`web/routes/api_local.py:936-990`，已动态实测确认）：
  - 修复：目录分支和 ZIP 分支均先过滤 `_ALLOWED_IMAGE_EXTS` 并排序为 `candidates`，直接按 `0 <= page_index < len(candidates)` 取 `candidates[page_index]`（后缀统一 `.lower()`）。
- **[P1-6] 后台标签同步遇 `None` 清空站内标签 + 无锁写计数 + 永久 409**（`web/routes/api_local.py:701-769`，已动态实测确认）：
  - 修复：若 `album is None` 抛出/计入 `failed` 不调用 `set_album_tags`；`failed += 1` 加 `_tag_sync_lock`；捕获顶层异常写 `_tag_sync_state['error']`；校验 `body` 为 dict、`album_ids` 为 list；`Thread.start()` 失败时复位 `running = False`。
- **[P2-1] `serve_local_cover` 破坏 ETag + 冷启动漏查 DB**（`web/routes/api_local.py:1037-1122`，已动态实测确认）：
  - 修复：入口 `parse_id`；单次 `os.stat` + `os.utime(cache_path, ns=(time.time_ns(), st.st_mtime_ns))` 保持 `mtime` 不变；第 1 步用 `borrow_archive` 读 ZIP；第 2 步优先查 `library_db.get_album(album_id)` 获取 `album_dir`/`title`；`atomic_cache_write` 加 `try/except OSError` 保护。
- **[P2-2] `check_local_by_id` 忽略纯目录作品 & `get_local_album_info`/`check_local_photo` 隐藏混合 ZIP 章节**（`web/routes/api_local.py:538-577, 771-893`，已动态实测确认）：
  - 修复：`check_local_by_id` 先 `parse_id`，ZIP 用 `borrow_archive` 且过滤图片后缀；无 ZIP 时回退查 `library_db.get_album(aid)` / `_find_album_dir` 返回 `has_local: True, mode: 'dir', chapters: [...]`。`get_local_album_info` 与 `check_local_photo` 先 `parse_id`，目录中该章图片为空时回退查 ZIP（使用 `borrow_archive` + 图片后缀过滤 + 排序）。
- **[P2-3] `delete_local_albums` 500/幽灵计数/内存缓存未清/缺 503 与发布锁**（`web/routes/api_local.py:1360-1523`，已动态实测确认）：
  - 修复：`request.get_json(silent=True)` 并校验 `isinstance(data, dict)`（非法返回 400）；若 `current_app.config.get('library_unavailable')` 返回 `err(..., 503, 'LIBRARY_UNAVAILABLE')`；调用 `api_cover._resolve_cache_drop(album_id)`、`_cover_exists_clear()` 并弹出 `_photo_detail_cache`；仅在实际删除了目录/ZIP/DB 行时才 `deleted_count += 1`；删除磁盘+DB 时与 `download_manager._publish_lock` 协调互斥。
- **[P2-8] `list_zip_images` & `serve_zip_image`**（`web/routes/api_local.py:1278-1358`，已动态实测确认）：
  - 修复：均调用 `parse_id`；`list_zip_images` 过滤 `_ALLOWED_IMAGE_EXTS` 并正确计算 `total_images`；两处均在 `with borrow_archive(zip_path):` 内读取 `os.path.getmtime(zip_path)`。
- **[P3-1 `api_local.py` 部分]**（`web/routes/api_local.py:605-740`）：`mark_album_read` / `set_album_tags_api` 规范化 `album_id`（`parse_id`）；`library_db` 为 `None` 时统一返回 `503 LIBRARY_UNAVAILABLE` 而非 500。
- **[P2-11] `web/migrate_to_db.py:19-22`**（已动态实测确认）：将 `os.path.dirname(__file__)`（即 `web/`）插入 `sys.path`，使 `python -m web.migrate_to_db --help` 正常运行。

---

### Stage 3 已完成 · 前端状态、工具与共享组件

1. **[P0-5] `web/frontend/src/stores/routerStore.ts:54, 64, 97`**（浏览器实测确认白屏）：封装 `safeDecodeURIComponent`，捕获 `URIError` 回退原串。
2. **[P1-15] `web/frontend/src/stores/routerStore.ts:142-192`**：维护覆盖层返回栈（或正确保留 `lastRootHash`），避免 `#local/<id>` 与 `#album/<id>` 互跳后 `navigateBackFromOverlay` 相互覆盖 `parentHash` 陷入死循环。
3. **[P1-18] `web/frontend/src/main.tsx:115-117`**（浏览器实测确认）：给 `<a className="skip-link" href="#main-content">` 加 `onClick={(e) => { e.preventDefault(); document.getElementById('main-content')?.focus(); }}`，防止改哈希跳回首页。
4. **[P1-17] `web/frontend/src/api/client.ts:69-73, 118-122, 134`**：`resp.json()` 内层 `catch` 检测 `controller.signal.aborted || err?.name === 'AbortError'` 直接重抛，避免误判为 `BAD_JSON`；`requestRawJson` 补齐 `NETWORK` 映射。
5. **[P1-13 前端] `web/frontend/src/stores/transferStore.ts:35-133, 170-266`**：所有 SSE 事件回调中递增 `appliedRequestSeq = ++listRequestSeq` 且禁止已终态任务被旧列表覆写回活跃态；`snapshot` 事件直接用 `payload.tasks` 替换列表（包含空数组 `[]`）；响应历史清空事件。
6. **[P1-5 前端] `web/frontend/src/components/BookTagModal.tsx:42-78, 115-132, 247-272`**（浏览器实测确认）：通过 `all_tags[].aliases` 将 `manual_tags` 归一化到规范名再比对勾选与区分站内标签，并将未命中候选池的原始手动标签也作为已勾选可取消芯片展示；加载 `useEffect` 加 `AbortController`。
7. **[P1-16] `web/frontend/src/components/OnlineBatchBar.tsx:43-82, 191`**：添加卸载 `useEffect` 中止 `collectAbortRef`；「取消」按钮先 `collectAbortRef.current?.abort()` 再 `clearOnlineSelection()`；汇入前检查 `onlineScopeKey` 未变化。
8. **[P2-13] `web/frontend/src/stores/selectionStore.ts:6-62, 118-179`**（浏览器实测确认）：拆分 `onlineBatchMode` 与 `localBatchMode`（或在切换作用域时重置 `batchMode: false`），并新增 `pruneLocalSelection(validKeys)` 清理已被删书籍的残留选中。
9. **[P2-16]**：
   - `authStore.ts:30-83`：`checkAuthStatus()` 登出或换号时清空 `favoriteCache`；`AuthSnapshot` 新增 `favoriteVersion` 供 `setCachedFavorite()` 产生新对象引用触发 `useSyncExternalStore` 重渲染；`logoutAccount()` 仅在接口成功时清登录态并妥善处理异常。
   - `coverLoader.ts:14-118`：清理函数直接闭包引用 `set`（避免批量发出后 `bucket.get(id)` 为 `undefined` 漏清理）；增加在途去重；导出 `invalidateLocalCoverCache(id)` 供删书调用。
   - `TagStudioModal.tsx:31-50, 107-115, 370-411`：加载加 `AbortController`；关闭时重置 `editingTag`；当 `mergeTarget` 被筛选隐藏出 `mergeCandidates` 时自动清空 `mergeTarget`。
   - `libraryStore.ts:86-90, 102-218`：`catch` 改为 `if (seq !== requestSeq)` 防止过期失败覆盖新请求；`ownedIds` 过滤 `album.local_available`；标签同步轮询容忍 2～3 次临时失败并在收到 409 时自动接管轮询。
   - `Pagination.tsx:19-103`：将 `currentPage` 钳制到 `[1, pageCount]`；存在可见 `[role="dialog"]` 时忽略 `[`/`]` 翻页快捷键。
10. **[P3-3 前端工具与小组件]**：
    - `format.ts:60-66, 92-108`：`formatElapsed` 先 `Math.round(seconds)` 再拆 `mins/secs`（避免 `1m 60s`）；`localReaderHref` 校验 `chapterOverride` 存在于 `book.chapter_prefixes`。
    - `tagLogic.ts:118-189`：`groupTagsForShelf` 检查 `isSelected` 时同时匹配 `tag.aliases`。
    - `queueParser.ts:34-38`：正则支持 `/i`（兼容 `Jm123`）、`p0*([1-9]\d*)` 及 URL 数字尾边界 `(?:[/?#]|$)`。
    - `bookmarkStore.ts:67, 130-137`：简化 67 行冗余三元式，并在所有删书路径调用 `removeRecentReading`。
    - `TransferDrawer.tsx:99-111`：重试任务检查 `res.skipped` 并对 `photo` 任务显示 `p${jm_id}`。

---

### Stage 4 已完成 · 页面、阅读器与静态产物

1. **[P0-4] `LocalDetailPage.tsx:33-37, 279-299`**（浏览器实测确认 1s 167 次请求）：`useEffect` 增加 `!library.error && !library.unavailable` 守卫并补充错误重试 UI；`!book.local_available` 时禁用章节卡片；单章页数用 `book.chapter_counts?.[ch] ?? (chapters.length === 1 ? book.image_count : 0)`；删书时同步 `removeRecentReading` 与 `invalidateLocalCoverCache`。
2. **[P0-8 前端] & [P2-15] `SettingsPage.tsx:26-59, 88-97`**（浏览器实测确认无限转圈 & 登出不同步）：`GET /api/settings` 失败显示错误卡片与重试按钮；保存成功后调用 `setDedupSimilar(Boolean(updated.dedup_similar))`、`void checkAuthStatus()`、清理视图缓存，且当 `download_dir` 变化时 `void loadLocalLibrary({ force: true })`。
3. **[P1-12] & [P2-15] `AlbumDetailPage.tsx:35-178, 267-294`**（浏览器实测确认 125 误跳本地 ZIP）：`albumId` 变更时立即重置 `localCheck`、`exportOpen`、`favorited` 及非缓存 `detail`；已有缓存 `detail` 时后台刷新失败不破坏页面；`useZip` 按章节粒度检查 `localCheck.chapters?.includes(sortPad)`。
4. **[P2-14] `LocalShelfPage.tsx:177-180, 309-340, 428-434, 788-817` & `HomePage.tsx:120-169, 594-598`**（均浏览器实测确认）：
   - `LocalShelfPage`「在读」判断结合章节总页数 `bm.totalPg || album.chapter_counts?.[bm.chapter] || album.image_count` 与是否末章。
   - `onOpenTagStudio` 回调动态读取 `getRouteSnapshot().query` 避免连续重命名闭包过期。
   - 检查 `book.local_available`（`HomePage` 同步检查 `album_dir_effective`）；删书后调 `removeRecentReading` / `invalidateLocalCoverCache`；同步裁剪 `localKeys`。
   - `HomePage` 去掉 `setPulseTab('')` hack，改为 `pulseRetryTick` 计数器，消除 404 `/api/ranking/?page=1&category=0`。
5. **[P2-15] `RankingPage.tsx`、`FavoritesPage.tsx`、`SearchPage.tsx`、`DownloadsPage.tsx`**：
   - `RankingPage.tsx:54-74, 221-222`：重试时 `invalidateViewCache(cacheKey)` 而非永久绕过缓存；记录每页容量避免末页排名号错算。
   - `FavoritesPage.tsx:58-80, 121-149, 375`：登出清空 `folders`、`logoutAccount` 加 `try/catch`；加 `removingIds` 防双击；第 1 页删空且 `pageCount > 1` 时重新拉取第 1 页；副作用移出 `setData` updater；分页组件正确绑定当前页。
   - `SearchPage.tsx:199-218`：对比解码后的逻辑参数而非原始哈希字符串，解决 `%20` vs `+` 导致重复点「检索」不刷新。
   - `DownloadsPage.tsx:84-96`：重试任务处理 `res.skipped` 与 `photo` 前缀。
6. **[P1-8 / P1-9 / P1-10 / P1-11 / P2-12] `ReaderView.tsx` & `scrollPhysics.ts`**（全部核心项已浏览器实测确认）：
   - **P1-8（卷轴页码回退）**：`ReaderView.tsx:1195-1236` 拆分预加载 IO（`rootMargin: '240px'`）与当前页追踪（`rootMargin: '0px'`，取视口中心/最大可见比例页，滚至底部强制 `totalPages - 1`；且不在 `initRafId` 直接污染 `visibleSet`）。
   - **P1-9（长按滚动 & 180° Space & 反向停顿）**：`ReaderView.tsx:1493-1516` 保留 `e.preventDefault()` 但 `if (e.repeat) return;` 跳过 `press()`；`Space` 方向乘 `invertSign`；`scrollPhysics.ts:138-148` 先判定 `sameDir = mode === 'tap' && activeSign === directionSign` 再更新 `activeSign`。
   - **P1-10（滑块抢焦点）**：`ReaderView.tsx:1350-1362, 2316-2445` 滑块操作结束与 HUD 隐藏时 `.blur()`，快捷键守卫放行 `type === 'range'`。
   - **P1-11（阅读器删书不刷新）**：`ReaderView.tsx:1739-1755` 删书后调用 `loadLocalLibrary({ force: false })`、`removeRecentReading`、`invalidateLocalCoverCache`、`invalidateViewCache('random:')`，若返回目标为已删 `#local/<id>` 则替换跳转 `#local`。
   - **P2-12（阅读器交互细节）**：单击翻页加 ~200ms 延迟由 `onDoubleClick` 取消；Ctrl+滚轮改原生 `vp.addEventListener('wheel', ..., { passive: false })`；跨模式书签仅在单章或章节匹配时复用；`useLayoutEffect` 监听 `pageDims` 变化做上方高度差滚动锚定并调用 `scrollMotionRef.current?.shift(delta)`；目录模式若 `targetChap` 无图自动回退 `explicitChapters[0]`。
7. **前端构建**：Stage 3 & 4 完成后务必在 `web/frontend/` 执行 `./node_modules/.bin/tsc --noEmit && npm run build`，将新编译产物同步到 `web/static/` 后再跑 Playwright 测试与提交 Checkpoint！

---

## 五、Stage 5 最终验收记录

### 完整回归与构建

- `bash web/tests/run-regression.sh` 通过 133 项 Web Python 测试（内含 30 项 Chromium 浏览器用例）、30 项 SDK 去重测试、27 项 Node 测试。
- `./node_modules/.bin/tsc --noEmit` 和 `npm run build` 通过，已更新 `web/static/`。迁移 CLI 的 `--help` 正常退出。
- 新增的回归覆盖标签批处理回滚、并发下载与流式状态、混合存储逐章选源、旧卷恢复、封面条件请求、失败页显式重试、切章取消、滚动和分卷文件归属等场景。

### 后端动态验证

- 从原 `verify_backend.py` 回放 18 个允许的功能场景，零复现、零执行错误。旧收藏会话替身补充了刷新后可返回的布尔值。
- 三项攻击式复现通过现有 Stage 1 防御回归验证。旧下载进度脚本使用空 SDK 对象，旧代理脚本假定空代理返回成功。这两项改由仓库内的并发累计字节、空代理拒绝及探测状态断言验证。

### 浏览器端到端与独立复审

- 两份原浏览器脚本使用临时适配副本回放，分别覆盖 17 和 8 个场景，全部未复现。适配项为链接角色、等待标签加载、卷轴设置键、阅读模式选择器、浏览器焦点触发方式和合成作品元数据。
- 只读独立复审的发现已通过追加修改和回归验证。最终浏览器回归全部走临时 SQLite、模拟上游和合成图片。测试也为内置画册提供同类型的合成页面。
- 仅提交 `web/` 与本台账的工作范围。已有 SDK、文档及配置改动保留在用户原工作区。
