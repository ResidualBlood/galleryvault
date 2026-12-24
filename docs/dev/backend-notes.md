# 后端备忘：代码里看不出来的事实

> 改 `backend/` 前按函数名或常量名在这里搜。只收代码、测试和其他文档都看不出来、不知道就会改错的事；现状以代码为准。
> 查重与系列见 [dedup-series.md](../specs/dedup-series.md)，删旧本的授权见 [architecture.md](architecture.md)，踩过的坑见 [pitfalls.md](pitfalls.md)。没写目录的路径都相对 `backend/galleryvault/`。

## 查重工作进程（`services/dedup/`）

- `read_copy`（`copies.py`）先取 `_stamp` 再读内容。顺序反过来，读取期间的改动就不会被 `unchanged` 发现。
- `_listing`（`fingerprints.py`）把 ZIP 里值为 0 的 CRC、RAR 加密成员的校验值都当作没有：AES 加密的 ZIP 成员 CRC 记 0，RAR 加密成员记的不是明文的 CRC。直接采用的话，大小相同的两页会被判成字节相同。
- `_now`（`fingerprints.py`）取的是内核写文件时间用的粗粒度时钟，这样 `looks_checked_at` 和缩略图的修改时间才能直接比先后。
- `_has_new_thumbnail` 先看目录的修改时间，前提是缩略图都经临时文件改名写入（`services/thumbnails.py` 的 `os.replace`）。改成原地覆写，新缩略图就看不到了。
- `regenerable.py` 的 `_SIDECAR_KEYS`、`_COMIC_FIELDS`、`_EHVIEWER` 照抄三处写入方的格式：`build_galleryvault_json`、`build_comic_info_xml`、`Downloader._write_metadata`。写入方加了字段而这里没跟上，本项目自己写的文件会被当成用户文件，删除复核报 `extra_files`。
- `worker.py` 的 `logger` 不能用 `__name__`：子进程以 `-m` 启动，那时它是 `__main__`。
- `_lower_priority` 要在启动任何线程之前调用：Linux 的 nice 值和 IO 级别按线程算，已经在跑的线程不会跟着变。
- 工作进程的 `main` 只把日志写到标准输出，由后端的 `_forward` 转进日志文件；不要让它自己再写同一个文件。

## E 站请求（`services/eh/`）

归档与 GP：

- `fetch_gp_balance` 从 GP 兑换页读余额（页面以千为单位），因为 `archiver.php` 多数情况下不再显示。`ARCHIVE_GP_BALANCE_RE` 不设「任意数字加 GP」的兜底，那会把 `Download Cost` 读成余额。
- `request_archive` 的那次 POST 就是扣 GP 的动作。`Downloader._download_archive_once` 把返回的链接存进 `.archive.json`，重试先用存下的链接，不重新申请。
- `_parse_archive_info` 遇到大小为 `N/A` 的档位会清掉它的链接：该画廊没有这一档，不能拿去申请。
- `download_archive` 故意不设总时限，几 GB 的归档本来就慢；停住的由 30 秒读超时中断，太慢的由 `image_slow_warmup_seconds` 和 `image_min_speed_kb_s` 中断。
- 封禁和超限通知是状态码 200 的文本页。`_stream_archive` 要在动本地 zip 之前认出来，那份没下完的 zip 已经付过 GP。

页面与会话：

- 站点对会话失效、封禁、限流的收藏 POST 也回 200，所以 `_validate_favorites_write_response` 要看到收藏页特有的 `favcat` 标记才算写成功。
- `fetch_favorites` 离开 `/favorites.php` 就报错：首页一类的通用页面也有 `/g/` 链接，当成收藏导入后，清理会误删真实记录。
- 只有页头的数量能证明收藏夹是空的（`confirmed_empty`）或没翻完（`truncated`）。调用方在 `confirmed_empty` 为假时不能因为列表为空就删本地记录。
- 收藏页把整张标签表套在标题链接里，标题只取 `<div class="glink">`。
- `EXHENTAI_API_CHUNK_SIZE` 是站点的上限，`gdata` 和 `modifygids[]` 每次最多 25 个。
- `parse_login_state`：`/uconfig.php` 在各种会话状态下都回 200，只能看正文，而且要有设置页特有的标记（`_UCONFIG_POSITIVE_MARKERS`）才算登录正常；按「正文非空」判断过，失效的 Cookie 被报成正常。空正文在 `exhentai.org` 上表示没有里站权限，在其他域名上只算临时失败。
- `_is_auth_failure_page` 单独认出 Sad Panda 页，它也是 200 而且没有画廊内容；混进「画廊不存在」的话，一次会话失效会把大批画廊标成已删除。
- `fetch_gallery_metadata` 把「200 但没有标题」判为画廊不存在，挑战页和空页同样没有标题，所以这个判断必须排在那几个检查之后。
- 详情页 `Posted:` 按账号设置的时区显示，`_parse_posted` 的结果只能兜底，准确值取 `gdata` 的 `posted`。

取图：

- `fetch_gallery` 不能拿 `gdata` 的 `filecount` 当终点，它可能过时偏小；末尾逐页往后走，连续两页没有链接才停，5000 页封顶。
- 下载用 `resolve_urls=False` 只拿页面链接，`resolve_page` 在下载每一页之前才取图片地址：地址带时效签名，过期后 H@H 节点回 403。
- `showkey` 也会过期。每次走 HTML 解析都要用新页面里的值更新 `ShowkeyState`，否则后面每一页都先失败一次再回退。
- 没有可用封面时站点给一张 1×1 的 GIF，`fetch_gallery_cover` 按小于 200 字节识别。封禁通知同样很短，要先过 `_check_limits`。
- 被限流的 H@H 节点会用 509 占位图代替图片，只能从地址认出来（`_is_509_placeholder`）；跳转前后的地址都要查。
- `image_download_timeout_seconds` 管整次传输。httpx 的超时只管单个阶段，一直不发响应头或慢慢挤字节的节点不会触发它。

会话对象（`session.py`）：

- 请求头 `EHVIEWER_USER_AGENT`、`EHVIEWER_ACCEPT`、`EHVIEWER_ACCEPT_LANGUAGE` 照 Ehviewer 的浏览器指纹写，不要换成自定义 UA 或 httpx 默认值，有被站点限流或拦截的风险。
- 信号量按事件循环共享（`_shared_limiter`）：保存设置会重建客户端，旧客户端在宽限期内还在用。键里带着上限值，所以改了 `exhentai_max_concurrency` 之后，宽限期内新旧客户端各用一份预算。
- 长传输要自己增减 `_stream_count`。`EhClientManager.retire_client` 等它归零（最多 `_MAX_DRAIN_WAIT_SECONDS`）才关旧客户端，漏计的传输会在保存设置后被切断。
- Cookie `uh` 决定是否走 H@H，`oi` 决定是否总取原图，`nw=1` 跳过内容警告页（那一页没有画廊标题）。在线列表自己带 `Cookie` 请求头，会整个替换客户端的 Cookie，所以 `search.py` 里要再加一次 `nw`。
- `cooldown.exit_bans` 记的是换掉的代理出口上的封禁：换代理前建的客户端仍从旧出口发请求，`switch_exit` 清掉全局暂停后要靠它拦住。
