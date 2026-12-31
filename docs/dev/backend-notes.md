# 后端备忘：代码里看不出来的事实

> 改 `backend/` 前按函数名或常量名在这里搜。只收代码、测试和其他文档都看不出来、不知道就会改错的事；现状以代码为准。
> 查重与系列见 [dedup-series.md](../specs/dedup-series.md)，删旧本的授权见 [architecture.md](architecture.md)，踩过的坑见 [pitfalls.md](pitfalls.md)。没写目录的路径都相对 `backend/galleryvault/`。

## 查重工作进程（`services/dedup/`）

- `read_copy`（`copies.py`）先取 `_stamp` 再读内容。顺序反过来，读取期间的改动就不会被 `unchanged` 发现。
- `_listing`（`fingerprints.py`）把值为 0 的 CRC（ZIP、RAR、7z 都一样）和 RAR 加密成员的校验值当作没有：AES 加密的 ZIP 成员 CRC 记 0，RAR 加密成员记的不是明文的 CRC。直接采用的话，大小相同的两页会被判成字节相同。
- `_now`（`fingerprints.py`）取的是内核写文件时间用的粗粒度时钟，这样 `looks_checked_at` 和缩略图的修改时间才能直接比先后。
- `_has_new_thumbnail` 先看目录的修改时间，前提是缩略图都经临时文件改名写入（`services/thumbnails.py` 的 `os.replace`）。改成原地覆写，新缩略图就看不到了。
- `regenerable.py` 的 `_SIDECAR_KEYS`、`_COMIC_FIELDS`、`_EHVIEWER` 照抄三处写入方的格式：`build_galleryvault_json`、`build_comic_info_xml`、`Downloader._write_metadata`。写入方加了字段而这里没跟上，本项目自己写的文件会被当成用户文件，删除复核报 `extra_files`。
- `worker.py` 的 `logger` 不能用 `__name__`：子进程以 `-m` 启动，那时它是 `__main__`。
- `_lower_priority` 要在启动任何线程之前调用：Linux 的 nice 值和 IO 级别按线程算，已经在跑的线程不会跟着变。
- 工作进程的 `main` 只把日志写到标准输出，由后端的 `_forward` 转进日志文件；不要让它自己再写同一个文件。

## E 站请求（`services/eh/`）

归档与 GP：

- `fetch_gp_balance` 从 GP 兑换页读余额（页面以千为单位），因为 `archiver.php` 多数情况下不再显示。`_parse_archive_info` 读归档页余额用的 `ARCHIVE_FUNDS_RE` 只认 `You have … GP`，不要加「任意数字加 GP」的兜底，那会把 `Download Cost` 读成余额。
- `request_archive` 的那次 POST 就是扣 GP 的动作。`Downloader._download_archive_once` 把返回的链接存进 `.archive.json`，重试先用存下的链接，不重新申请。
- `_parse_archive_info` 遇到大小为 `N/A` 或费用未匹配（`_parse_archive_cost` 返回 `None`，与明确免费 `0` 区分）的档位会清掉它的链接：前者表示该画廊没有这一档，后者防止站点改版时把收费归档当免费扣 GP；`Downloader._download_archive_once` 也会拒绝费用为 `None` 的归档请求。
- `_stream_archive` 必须在通用状态错误之前拦截 HTTP 404/410 并抛出 `ArchiveExpiredError`，让 `Downloader._download_archive_once` 删掉 `.archive.json` 丢弃死链。
- `download_archive` 故意不设总时限，几 GB 的归档本来就慢；停住的由 30 秒读超时中断，太慢的由 `image_slow_warmup_seconds` 和 `image_min_speed_kb_s` 中断。
- 封禁和超限通知是状态码 200 的文本页。`_stream_archive` 要在动本地 zip 之前认出来，那份没下完的 zip 已经付过 GP。

页面与会话：

- 站点对会话失效、封禁、限流的收藏 POST 也回 200，所以移动和移除收藏时，`_validate_favorites_write_response` 要看到收藏页特有的 `favcat` 标记才算写成功。加收藏（`add_favorite`）走弹窗页，只查登录失效和封禁。
- `remove_favorites` 与 `move_favorites`（`_mutate_favorites_batched`）在分块大于 1 且遇到非致命错误时降级逐个 gid 重试以隔离坏 gid；空白页、非收藏页、`was not confirmed`、`disallowed redirect host`、HTTP 5xx、`EhChallengeError` 及认证/限流/封禁均由 `_is_fatal_favorites_error` 判为致命错误立即停止不降级；瞬时传输错误（`httpx.RequestError` / `TimeoutError` / `OSError` 及仅以之为 `__cause__` 的异常，由 `_is_transport_favorites_error` 判定，不读取 `__context__` 以免整块超时串染后续单 gid 业务拒绝）按全局连续失败次数计数，无论前序分块是否成功，连续达到 `_TRANSPORT_CIRCUIT_BREAKER_LIMIT`（3 次）立即熔断止损；若一整块降级逐个试完仍从未成功过（`not succeeded_any`），也立即停止并将剩余全部 gid 记为失败以防整站 4xx 放大请求；单 gid 业务拒绝会清零连续传输失败计数以免前 3 个坏 gid 误杀后续有效 gid；只要已有前序分块在云端成功，后续分块遇任何错误都返回未确认的失败 gid 列表而不再抛异常，保证调用方能为已成功项更新本地 DB。
- `fetch_favorites` 离开 `/favorites.php` 就报错：首页一类的通用页面也有 `/g/` 链接，当成收藏导入后，清理会误删真实记录。
- 只有页头的数量能证明收藏夹是空的（`confirmed_empty`）或没翻完（`truncated`）。调用方在 `confirmed_empty` 为假时不能因为列表为空就删本地记录。
- 收藏页把整张标签表套在标题链接里，标题取 `<div class="glink">`，找不到这个标记才退回整个链接的文字。
- `EXHENTAI_API_CHUNK_SIZE` 是站点的上限，`gdata` 和 `modifygids[]` 每次最多 25 个。
- `parse_login_state`：`/uconfig.php` 在各种会话状态下都回 200，只能看正文，而且要有设置页特有的标记（`_UCONFIG_POSITIVE_MARKERS`）才算登录正常；按「正文非空」判断过，失效的 Cookie 被报成正常。空正文在 `exhentai.org` 上表示没有里站权限，在其他域名上只算临时失败。
- `_is_auth_failure_page` 单独认出 Sad Panda 页，它也是 200 而且没有画廊内容；混进「画廊不存在」的话，一次会话失效会把大批画廊标成已删除。
- `fetch_gallery_metadata` 把「200、没有标题、也没有新版提示」判为画廊不存在，挑战页和空页同样没有标题，所以这个判断必须排在那几个检查之后。
- 列表页和详情页 HTML 的 `Posted:` 均按 E 站登录账号设置的时区输出无时区后缀文本 `YYYY-MM-DD HH:MM`：`_search_posted_text`（`eh/parsers/search.py`）与 `_parse_posted_text`（`eh/parsers/gallery.py`）原样提取为 `posted_text` 经 `/api/eh/search`（`_gallery_payload`）和 `/api/eh/galleries/{gid}/{token}`（`_detail_payload`）透传前端按账号时区展示；兼容字段 `posted` 保留原有语义（详情页优先 `gdata` 的真实 UTC 时间戳，缺失时由 `_parse_posted` 兜底）。

取图：

- `fetch_gallery` 不能拿 `gdata` 的 `filecount` 当终点，它可能过时偏小；末尾逐页往后走，连续两页没有链接才停，最多翻到第 5000 个预览页。首预览页、并发抓取与末尾续翻遇到单页失败或零链接（含首预览页有标题/总页数但 0 链接，或后续页仍有新链接，或未收满 `gdata` 的 `file_count`）时重试一次，仍失败或仍无链接则抛错，绝不静默截断或错位当成功。
- 下载用 `resolve_urls=False` 只拿页面链接，`resolve_page` 在下载每一页之前才取图片地址：地址带时效签名，过期后 H@H 节点回 403。
- `showkey` 也会过期。每次走 HTML 解析都要用新页面里的值更新 `ShowkeyState`，否则后面每一页都先失败一次再回退。
- `_showpage` 要像浏览器那样带 `Referer`（看图页地址）和 `Origin`，站点的 JSON 接口按这个来。
- 没有可用封面时站点给一张 1×1 的 GIF，`fetch_gallery_cover` 按小于 200 字节识别。封禁通知同样很短，要先过 `_check_limits`。
- 被限流的 H@H 节点会用 509 占位图代替图片，只能从地址认出来（`_is_509_placeholder`）；跳转前后的地址都要查。
- `image_download_timeout_seconds` 管整次传输。httpx 的读超时（30 秒）只管相邻两次收到数据的间隔，一直慢慢挤字节的节点不会触发它。
- `EhImageSlowError`（`eh/parsers/errors.py`）在 H@H 节点持续慢传或超时中断时抛出，调用方必须退避后重试该页，不要紧循环重打同一节点。
- `EhBannedError`（`eh/parsers/errors.py`）必须与 `EhAuthRequiredError`（会话失效 / Sad Panda）分离，让在线接口向前端透传 `state=banned` 而非提示重新登录；`EhChallengeError` 对应 302 临时反滥用 / `remoteapi.php` 挑战；`EhGpRequiredError` 表示原图所需 GP 不足，重试无效；`GalleryGoneError` 表示站端 404 画廊不存在，经终态确认后调用方应跳过而非按瞬时故障重试。

会话对象（`session.py`）：

- 请求头 `EHVIEWER_USER_AGENT`、`EHVIEWER_ACCEPT`、`EHVIEWER_ACCEPT_LANGUAGE` 照 Ehviewer 的浏览器指纹写，不要换成自定义 UA 或 httpx 默认值，有被站点限流或拦截的风险。
- 信号量按事件循环共享（`_shared_limiter`）：保存设置会重建客户端，旧客户端在宽限期内还在用。键里带着上限值，所以改了 `exhentai_max_concurrency` 之后，宽限期内新旧客户端的页面请求各用一份预算；归档的上限固定是 2，始终共用，图片的上限有下限 8，两边算出来相同时也共用。
- 长传输要自己增减 `_stream_count`。`EhClientManager.retire_client` 等它归零（最多 `_MAX_DRAIN_WAIT_SECONDS`）才关旧客户端，漏计的传输会在保存设置后被切断。
- Cookie `uh` 决定是否走 H@H，`oi` 决定是否总取原图，`nw=1` 跳过内容警告页（那一页没有画廊标题）。在线列表里只有排行榜（`kind == "toplist"`）自己带 `Cookie` 请求头，它会整个替换客户端的 Cookie，所以 `search.py` 在那里要再加一次 `nw`。
- `cooldown.exit_bans` 记的是换掉的代理出口上的封禁：换代理前建的客户端仍从旧出口发请求，`switch_exit` 清掉全局暂停后要靠它拦住。

## 接口层（`app/`）

- `galleries_media.get_page` 仅对三种目录扫描器及 CBZ/ZIP 扫描器使用 `GalleryQueryMixin.get_page` 点查。这些扫描器读原页时只需要路径和当前页信息。依赖全页表的扫描器仍收到完整页表。
- `routers/galleries/__init__.py` 和 `routers/favorites.py` 里标了 `noqa: F401` 的导入不是没用：它们是再导出和测试打桩点，子模块在调用时经 `_gal()`、`_fav()` 从这里取这些名字（`saved_searches.py` 的 `_settings()` 同样从 `routers/settings.py` 取 `SettingsRepository`）。删掉或改成在子模块里直接导入，测试的打桩就不生效。
- `routers/galleries/__init__.py` 里 `include_router` 的先后有意义：`DELETE /api/galleries/progress` 必须先于 `DELETE /api/galleries/{identifier}` 注册，否则被后者接走。
- 首次安装没有配置密码时，只有网页登录和登录后修改密码时的「当前密码」接受内置默认密码（`_matches_default_password`）。OPDS 和 CBZ 导出的 Basic 认证走 `verify_login_password`，没配置密码时一律拒绝，不要合成一个入口。
- `ensure_runtime_auth_secret`（`auth.py`）在第一次认证前从数据库取会话密钥。`GALLERYVAULT_ENABLE_WORKERS=0` 的进程不跑启动时的 `bootstrap_auth`，不这样做的话每个进程各用自己随机生成的密钥，互不认对方签的 Cookie。
- 删除下载任务时先调 `mark_failed_by_task` 再删任务行。`gallery_updates.download_task_id` 是 `ON DELETE SET NULL`，先删的话按任务号就找不到更新行，它会一直停在 `downloading`。
- `set_pause` 恢复运行时只解除图片配额暂停，不解除 IP 封禁：封禁期间继续请求会延长封禁。
- 保存设置时，运行中的设置用明文值（`runtime_values`），只有写进数据库的那份加密。`update_runtime_settings` 会解开 Cookie 和 Bot token 的密文，绕过它直接把密文写进 `app_state.settings`，这两项在重启前就不能用。
- `load_settings`（`config.py`）只给环境变量和内置默认值，整个进程只算一次；用户在设置页改的值在数据库里，运行时要读 `app_state.settings`（或 `get_current_settings`）。改环境变量的测试要先调 `load_settings.cache_clear()`。
- `secrets.py` 的 `_SALT`、`_ITERATIONS`、`_NONCE_BYTES` 是 `enc:v1:` 密文格式的一部分。改了任何一个，库里已有的 Cookie、Bot token、`auth_secret` 和密码哈希都解不开，而且 `decrypt` 不报错，原样返回密文。要改就换新的版本前缀，并写好旧密文的重新加密。换 `ENCRYPTION_KEY` 同样没有自动重新加密，见 wiki 的 Encryption 页。
- `online_reading_progress` 只存 E 站域名的缩略图地址，不存解析出来的图片地址：后者很快过期。
- CSRF 同源比较只比主机名不比端口（`_auth_and_csrf`）：自带的 `frontend/nginx.conf` 传 `$http_host`（带端口），但用户自己的外层反向代理常传 `$host`（不带端口），比端口会误拒这类非默认端口的部署；`X-Forwarded-Host` 仅在来源属于 `is_trusted_proxy` 时采用，避免不可信直连伪造。
- `client_ip`（`auth.py`）对可信代理优先从右往左解析 `X-Forwarded-For` 并跳过 `is_trusted_proxy` 命中的跳数（仅在缺少有效 `X-Forwarded-For` 时回落 `X-Real-IP`），防止前端 `nginx.conf` 覆写 `X-Real-IP $remote_addr` 时掩盖外层反代后的真实客户端 IP，同时不被客户端伪造左侧条目。`frontend/nginx.conf` 未配置 `set_real_ip_from`，其自身的 `limit_req_zone $binary_remote_addr` 仍按直接来访者计。
- 安全响应头有两份：`SECURITY_HEADERS`（直接访问后端时用）和 `frontend/nginx.conf`，改 CSP 的图片来源一类规则时两边都要改；`nginx.conf` 里每个写了 `add_header` 的 `location` 各有一份，也要一起改。
- `reconcile_storage_tier` 在启动时、各 worker 之前补齐 `galleries.storage_tier`（`GALLERYVAULT_ENABLE_WORKERS=0` 的进程不跑）：迁移 0044 不知道运行时配置的冷存储根，填不了。
- `AppState.background_session_factory` 发现事件循环换了会重建 worker 引擎，不能图省事一直退回接口的连接池，那样后台任务会占满接口的连接。

## 数据库连接与模型（`db/`）

- `GalleryQueryMixin.list_page` 以计数语句所见的结果判定空页。总数小于或等于请求偏移时直接返回该总数和空列表，避免再发一次取页查询。
- `release_session` 要在返回流式响应或发起外部请求之前显式调用：FastAPI 在响应发完之后才收尾 `yield` 依赖，否则整个传输期间都占着一条连接。它会回滚事务，已加载的 ORM 对象随之过期，后面要用的字段先取成普通值。
- `Gallery` 的标题全文索引 `idx_galleries_title_fts` 由迁移 0001 建，模型里的表达式要照 PostgreSQL 的 `pg_get_indexdef` 输出写，中间的括号也要一样，否则 `alembic check` 会报索引有变化（大小写、空格和 `::` 类型转换的差别它会忽略）。
- asyncpg 每条语句最多绑定 32767 个参数。调用方给的列表进 `in_()` 之前要切开（`_chunked`，`series.py` 里按 `_INSERT_CHUNK`），多行插入也要分批；要在一条语句里写完时用数组传参，见下面的 `_insert_arrays`。
- `alembic/env.py` 拿到迁移锁之后的 `RESET statement_timeout`、`RESET lock_timeout` 和紧跟着的 `commit()` 都不能删：超时上限只是给等锁用的，不还原，超过上限（默认 120 秒）的迁移语句会被中断；前面的语句已经自动开了事务，不提交，`connection.begin()` 会报 `InvalidRequestError`，迁移跑不起来。`commit()` 不会放掉锁，它是会话级的。`test_alembic_env_lock.py` 的 `FakeConnection` 会检查这两条 `RESET` 与 `commit()` 顺序，改这里后仍建议连真库跑一次 `alembic upgrade head`。
- `SettingsRepository.patch_statement` 删顶层键用 `jsonb - text[]`，不能换成 `#-`（那会把整个列表当成一条嵌套路径）；合并要加括号，因为 `-` 比 `||` 先结合。
- `recover_orphans` 只重置没有 `ingest_status` 的下载行。文件已在磁盘、等着入库的行归入库循环管，重置会把画廊再下载一遍。
- `prune`（`db/repositories/favorites.py`）在记录不少于 `_PRUNE_MIN_RECORDED` 条、而这次列表不到记录的一半时不清理：多半是翻页悄悄断了，不是真的大批取消收藏。删除条件用 `!= ALL(ARRAY[...])` 单数组传参，避开 `not_in` 超过 asyncpg 32767 参数上限的问题。
- `upsert_metadata` 逐字段保留旧值，因为 `gdata` 对部分画廊会少给字段，直接覆盖会把以前取全的元数据抹掉；`expunged` 一旦为真就不改回。
- `mark_tag_not_visible` 不把画廊标成已删除：表站查不到里站专属画廊，只说明没有权限。切回里站后由 `resume_not_visible` 重新排队。
- `transfer_user_data` 必须在删除旧画廊行之前、同一个事务里执行，否则阅读进度、历史、列表和系列归属会被级联删除带走。标签、页、更新记录、后台任务和收藏备注故意不迁移：前几样属于旧版本，备注是云端的镜像。
- 相似查找经 `_bitmap_only` 临时关掉顺序扫描和普通索引扫描：键有几十个时，规划器把数组重叠的命中数高估上千倍，会改走全表并解开每一行的数组。`_evidence_columns` 用标量子查询判断收藏也是为了规划，写成 `EXISTS` 会先给全部收藏建哈希。
- `SeriesRepository.lock_galleries` 跳过正在被删的画廊：删除方拿着行锁在等这里的表锁，等它就会互相死锁。`_insert_arrays` 按列传数组，语句不随行数变化，免得在系列编辑等锁时编译几千个值。

## 扫描与元数据（`scanners/`、`metadata/`）

- 7z 的页表按完整成员表生成（`SevenZipScanner`），量不出大小或超过单页上限的成员也占一个位置，否则页数和页序会和压缩包对不上。
- `_get_cached_zip` 的版本号除了修改时间还带 inode、大小和 ctime：保留原修改时间的替换只看 mtime 发现不了。

## 收藏、下载、入库与冷归档（`services/`）

- 有些提示文字被前端按原文识别，改了要两边一起改：`ADOPT_REFUSED`（`cold/orchestrate.py`）对应 `frontend/src/views/downloads/format.ts` 的 `ARCHIVE_PACK_DIFFERS`；更新记录的 `error_message` 里 `_WAIT_PREFIX`、`UNCONFIRMED_MESSAGE`、`STALE_MESSAGE`、`Finalize error` 和 `ambiguous: N local galleries match`（`maintain/updates_detect.py`、`updates_finalize.py`）对应 `frontend/src/views/updates/errorFormat.ts`；下载任务的 `GONE_DETAIL`（`messages.py`）对应 `format.ts` 的 `errorSummary`。
- `_PARKED_PREFIX`（`download/attempt.py`）写进任务的 `error_message`，解除暂停时 `release_parked` 按这个前缀找回被压住的任务。改文字后，已经压着的旧任务只能等到期。
- `ingest_downloaded_gallery` 新读一个下载结果里的字段，就要同时加进 `_INGEST_PAYLOAD_FIELDS`，否则入库循环从数据库恢复出来的结果里没有它。主入库阶段失败抛出 `IngestError`（`download/ingest_pump.py`），让入库泵将任务落为 `failed` 而非停在 `downloading`；更新收尾与冷归档挂钩等次级步骤只记警告不抛此异常。
- `ArchiveNotRetryableError`（`downloader.py`）用于需要用户介入才可能恢复的归档失败（如 GP 不足），避免后台 worker 消耗自动重试额度；`ArchiveBadPagesError` 表示归档含无法入库的坏页，任务直接失败由用户决定，不回退逐页下载。
- `InvalidDeleteRequest`（`dedup/deletion.py`）表示删除请求在检查或删文件前整体拒绝，不留部分删除状态。
- `_resolve_notify_old_gid` 要在入库之前算：入库后库里已经有这个 gid，每次新下载都会被通知成「更新」。
- 画廊被新版本替换、任务又改不到新 gid 时，`_finalize_replacement_skip` 必须写成终态；一直停在 `downloading` 会占着 `idx_download_tasks_active_gid`，这个 gid 以后再也排不进队。
- `_KNOWN_BAD_FILES` 只记普通文件。文件夹画廊可能只是一时读盘出错，它的签名不变，记进去就不再重试了。
- 云端收藏的封面按画廊逐个向站点取，没有失败缓存的话，挑战期间每次重试都会再打一次站点。新的取封面路径也要走 `_remote_cover_slot` 和按 gid 的失败缓存（`_cover_neg_get`、`_cover_neg_set`）；`_cover_failure_ttl` 仅在明确确认封面不存在（`GalleryGoneError`、空字节、HTTP 404/410）时使用 6 小时 `REMOTE_COVER_NEG_TTL_MISSING`，其余瞬态/网络/5xx/认证失败一律用短时长 `REMOTE_COVER_NEG_TTL_TRANSIENT`，并在更新代理、Cookie 或站点地址时调用 `clear_remote_cover_negative()`。
- `_fav_counts_cache` 里的 `None` 表示没能确认，不是收藏夹为空；确认为空是 `{favcat: 0}`。
- `COMPUTE_TASK`（`duplicate_groups.py`）必须等于 `dedup/worker.py` 的 `TASK_NAME`；直接导入会循环引用，所以写了两份。
- `_record_status` 要在改重复组的状态之前调用。组先标成已忽略的话，这些对会被记成「迁移来的」，而不是用户自己的决定。
- `runtime_auth` 一行里放着密码、会话密钥和 API token 的哈希。写它的代码都要在同一个事务里先锁住这一行再读（调 `lock_runtime_auth`；`ensure_runtime_auth_secret` 自己写了 `FOR UPDATE`），否则旧快照会把刚撤销的 token 写回去。
- 删除锁的连接在核对整包时一直空闲，所以 `_LOCK_SERVER_SETTINGS` 关掉了空闲会话超时。`_held` 里同时记着任务：子任务会继承上下文变量，但并没有持锁。
- 保存设置会新建 `Downloader`，进行中的下载还在用旧的那个，所以速度统计 `_SPEED_STATS` 按 gid 放在模块上，不能挪进实例。
- 页任务出错或被取消时，`Downloader` 要等所有写页任务停下再抛出，否则调用方删 `.gv-<gid>` 时还有人在往里写。
- `_write_metadata` 按每页 20 张缩略图计算预览页数，这是站点画廊页的排法，Ehviewer 靠它找缺少 pToken 的页；`.ehviewer` 第 2 行固定留给它的阅读位置。
- `_extract_zip` 遇到坏成员写一个空文件而不是抛错：坏页由后面的逐页检查报出来，不值得因此重新花 GP 买归档。
- `refresh_gdata` 联网前会归还数据库连接，但调用方在 `session.begin()` 块里、或会话里还有已加载的 ORM 对象时不会归还。新调用方要避开这两种写法，否则联网期间一直占着连接。
- 批量加收藏不支持每项单独写备注：`EhClient.add_favorites` 整批只收一个 `note`，放行每项的备注，本地会记下云端没有的内容。
- 画廊页说「不存在」不能直接信：标签同步 `_sync_one` 要经 `_confirm_gone` 再问一次 `gdata`，仅在 `confirmed is True` 时才标终态（查库异常、缺少 `gid` 或接口未返回该 `gid` 均视为未确认并重试，不得误标 `deleted`）；`enrich_html_newer`（`eh_metadata.py`）遇到 `GalleryGoneError` 同样须经 `_confirm_expunged_via_gdata` 确认后才写 `expunged=True`，且必须重新抛出 `GalleryGoneError` 让 `download_prepare._prepare` 命中 `html_gone` 分支。
- `gdata` 某一批失败时会原样交回缓存里的旧行，所以标签同步（`fetch_plan`）只在结果带标签，或者带分类而本来没有缓存行时才采用；直接采用会把画廊的标签清空。
- 换代理时的 `switch_exit` 要在新客户端就位之后才调用：它会解除全局的封禁暂停，新客户端没建成就调用，暂停没了，出口却还是被封的那个。
- 在线阅读换 H@H 节点只能重新取看图页并带上 `nl`，`showpage` 接口换不了节点。解析结果的有效期 `RESOLVE_TTL_SECONDS` 必须小于图片地址签名的 900 秒。
- 代理取图（`online_image_cache.py`）的解析和下载分两次占用阅读并发名额，不能把下载嵌进解析里：名额只有 1 个时会自己等自己。
- `measure_dir_bytes`（`storage_usage.py`）的 `du -sbx` 带 `-x`，只算起始目录所在的文件系统，挂在库目录下的冷存储才不会重复计入。没有 `du` 时退回的 `_walk` 不分文件系统，会算进去。
- 缩略图把 Pillow 的全局开关 `ImageFile.LOAD_TRUNCATED_IMAGES` 换成了 `_TruncationSwitch`：平时容忍残缺图，`strict` 里的线程不容忍。别处直接给这个开关赋值，会影响整个进程。
- `ThumbnailService.has_missing_pages` 用单次文件状态检查识别每页是否可用，遇到首个缺页就返回。它与 `cached` 一样跟随软链接，要求目标为非空普通文件。需要失败标记或重试所用的完整缺页编号时调用 `missing_pages`。
- `backend/scripts/fix_corrupted_gallery_pages.py` 默认就下载好页、替换坏页，只想看结果要加 `--dry-run`；`repair_cold_archives.py`、`repair_cbz_filenames.py` 相反，默认只预览，加 `--execute` 才动手。两份修复脚本先将待修记录提取为普通 `_GallerySnap` 值对象，逐条在独立会话中先 `item_session.get(Gallery, snap.id)` 加载数据库行（`get()` 失败或缺失时记录跳过且不碰磁盘），再执行 `os.replace` 与 `commit()`，提交失败时回滚会话、还原磁盘文件且只读 `_GallerySnap` 字段（避免 `rollback()` 后访问过期 ORM 属性触发 `MissingGreenlet`）并继续后续条目；无 `gid` 冷画廊经 `_stable_ungid_key` 从现有文件名提取 64 位稳定前缀以保持幂等；`cold:` 前缀经 `parse_cold_storage_info` / `_resolve_cold_target` 剥离前缀定位磁盘文件，入库仍保留 `cold:` 前缀，并以真实磁盘路径更新 `path_hash` 与 `sync_storage_tier`。
- `duplicate_records` 表已不再写入，同 gid 的副本记录都在 `duplicate_groups`（`kind='same_gid'`）。
- Telegram 消息按 HTML 解析，标题、错误文字没转义时，一个 `<` 或 `&` 就会让整条消息被拒收；新模板里的外来文字都要转义（`messages.py`）。
- `cold/verify.py` 的 `_REGENERABLE_NAMES`、`_PAGE_PARTIAL`、`_DAMAGED_PAGE` 照着 `downloader.py` 写出的文件名匹配（`_write_page_atomic`、`_set_aside_damaged`）。下载器换了命名而这里没跟上，残留文件会被当成用户内容，冷归档就不删源。
- 标题归一化（`updates_normalize.py`）里 `_BONUS_MARKERS` 和 `_COUNT_RE` 只认方括号：圆括号里的「特典」可能就是作品本身，圆括号里的页数用来区分不同图包。`_COUNT_RE` 里的页数至少要两位，因为 `[3p]` 是内容标签。`_drop_release_note` 只能留一个空格，两个空格在后面会被当成副标题分隔。

## 日志与指标

- `configure_logging` 把访问日志过滤器直接加到 `uvicorn.access` 记录器上：uvicorn 给它单独配了 handler 且不向上传播，只加在根 handler 上过滤不到健康检查的日志。

## 构建与 CI

- `backend/pyproject.toml` 的 ruff `select` 是把 ruff 0.17 的默认规则加上它去掉的 7 条 0.16 规则（`DTZ` 开头）逐条抄出来的，为的是升级 ruff 时闸门不悄悄变。要更新这份清单，看 `ruff check --show-settings --isolated` 的输出。
- `backend/.importlinter` 的多数契约开着 `allow_indirect_imports`，只查源模块里直接写的 import。间接导入是有的，例如 `db` 会经 `config` 导入 `services`，关掉这个选项，16 条契约里 14 条会失败。
- `backend/tests/contract/test_frontend_endpoints_exist.py` 要读 `frontend/src/api/*.ts`，目录不在就跳过。所以 `ci-backend.yml` 从仓库根跑 `backend/tests/contract`、有跳过就判失败，并且只改 `frontend/src/api/` 也会触发后端 CI。
- `entrypoint.sh` 给 uvicorn 的 `--forwarded-allow-ips` 写死为 `172.16.0.0/12` 和 `127.0.0.1`，与 `TRUSTED_PROXIES` 设置无关；改了可信网段，uvicorn 这一层不会跟着变。
