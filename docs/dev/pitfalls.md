# GalleryVault 踩坑记录

> 真实踩坑，每条现象→根因→处置；新增按当天一条追加。

## 数据库 / 认证

- **测试容器 DB 认证失败（asyncpg 0.32）**：`tests/conftest.py` 全局把 `hashlib.pbkdf2_hmac` 改成 1 次迭代提速，而 asyncpg 0.32 用同函数做 SCRAM 导致 DB 认证失败。处置：只对 `galleryvault/auth.py` 的调用提速。
- **postgres 数据目录 uid**：测试 compose 的 `test-data/db-data` 属 postgres（uid 999），不可 chown（AGENTS.md）。
- **会话密钥持久化**：`auth_secret` 持久化到 DB 才能重启保持登录；改密码撤销全部会话（`backend/galleryvault/config.py` + wiki [静态加密](../wiki/Encryption.md)）。

## 下载 / 入库

- **下载完成≠入库成功**：落盘到入库之间任务显示「入库中」，只有入库成功才标记成功（`docs/wiki/Features.md` §4）。入库失败重试只重新入库、不重下、不扣 GP。
- **`[DL版] 4869` 类标题去噪后 core 为空**：跨 GID 查重对带数字后缀的标题可能抽不出核心标题。
- **启动清理 `.gv-*` 必须 fail-closed**：读不到活跃下载（无 session factory 或查询失败）就整轮跳过，别让启动期 DB 抖动删掉可续传的分片（`backend/galleryvault/app/lifespan.py` 的 `cleanup_partial_downloads`）。
- **换 GID 漏检**：定时收藏检查用「云端数量==本地已知数量」整体跳过，云端把旧 gid 换成新 gid（总数不变）时漏检。处置：跳过需同时满足数量相等 + 第一页 gid 全部已知 + 距上次完整检查 <15 天（`backend/galleryvault/services/favorites/poll.py` 的模块常量 `FAVORITES_FULL_CHECK_MAX_AGE_DAYS`）。

## ExHentai 请求

- **302 到 `remoteapi.php` 是反爬挑战，不是 Cookie 失效**：`services/eh/gallery.py` 的 `probe_challenge` 判定挑战是否解除，`services/eh/parsers/errors.py` 的 `EhChallengeError` 专表临时挑战；挑战期连接可能被 reset，按瞬时错误退避重试（暂停上限 `GV_MAX_CHALLENGE_PAUSES`，默认 5，`services/download/attempt.py`），不要因此清 Cookie 或重登。
- **图片并发预算按 host 选，不按画质**：只有 H@H（`hath.network`、`.ehgt.org`）走 `_image_semaphore`，其余域名仍算页面预算 `_semaphore`（`services/eh/images.py`）。
- **pToken 是 viewer URL 第二段**：现行 `/s/<pToken>/<gid>-<page>` 的第二段才是 `.ehviewer` 需要的 pToken，旧三段 `/s/<gid>/<pToken>/<page-token>/` 也要兼容（`services/eh/gallery.py` 的 viewer URL 解析）。
- **收藏夹缩略图在 glthumb 单元格**：标题链接的 label 里找不到 `<img>`（恒为空），要整页先建 gid→thumb 映射再回填（`services/eh/favorites.py`）。
- **未配 ExHentai Cookie 时收藏检查必然为空**：`favorites.php` 会 302 回首页，代码按「离开收藏页」报错（`services/eh/favorites.py` `fetch_favorites`）。

## 前端

- **网格 tag 浮层 chip 被挤成圆点**：`TagList` 单行 nowrap + chip 可收缩，浮层 `max=6` 时文字被压到 ~1px。处置：`TagList` 加 `layout="wrap"`。
- **语言/主题用 localStorage 键**：`gv_lang`/`gv_theme`/`gv_page_size`，与旧前端同键，便于升级/回滚保留偏好（`frontend/src/stores/settings.ts` 的 `THEME_KEY`/`LANG_KEY`/`PAGE_SIZE_KEY`）。
- **i18n 带点键名**：vue-i18n 把 `.` 当路径分隔符，48 个带点 legacy 键映射为下划线（`frontend/README.md`「i18n」）。

## 发布 / CI

- **发版合入 `main` 不能带 `[skip ci]`**：GitHub 对打在带 `[skip ci]` 提交上的 `v*` 标签也会跳过 `release-images`，导致不产出镜像；只有单独往 `main` 推文档、且内容比 `dev` 旧时才需要避免用旧内容覆盖 wiki。
- **测试栈用 `docker compose`（v2）**：宿主 2026-11-12 起装 v2 插件，旧 v1 `docker-compose` 与系统 requests 2.34 不兼容，禁用（AGENTS.md）。
- **生产 compose 跟 `:dev` + watchtower**：推 `dev` 可能被自动拉取并在启动时迁移；发布前先做生产 DB 备份。
- **登录限流**：管理员账号指数退避（5 次起最长 15 分钟）+ 每 IP 10 次/分；真实 E2E 每测重登录会触发 nginx 503，用 global-setup 一次登录 + storageState 复用（`frontend/playwright.real.config.ts`）。

## 扫描 / 归档

- **扫描根离线不得整库 expunge**：扫描根离线/不可读/本次未扫到候选时跳过「扫描失踪」标记，否则会把整库误移回收站（`docs/wiki/Library.md`「扫描库」）。
- **删除/清理的路径边界**：删除文件与清理副本时绝对路径必须落在扫描根或归档根（`archive_roots`/`archive_root`/`cold_storage_root`）内，用 `Path.resolve()` 校验，防路径遍历；目标就是扫描根本身时拒绝（`docs/wiki/Manage.md`）。
- **冷归档删源需冷包覆盖源**：按页面（大小、CRC）比对，不比页数；源里有未打进冷包且本项目无法再生的内容（附加文件、ComicInfo 备注、子目录图片、JHenTai metadata 等）或页面内容与冷包不一致时，保留源并记日志。唯一关口 `services/cold/verify.may_delete_copy`。
