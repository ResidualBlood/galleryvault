# Changelog

All notable changes to GalleryVault are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

1.0.0–1.10.1 的条目已压缩为摘要，完整记录见对应 tag 的 GitHub Release。

## [Unreleased]

## [1.16.2] - 2026-12-31

本版无需数据库迁移。

### 变更

- Telegram 中文通知先显示事件和结果，画廊标题另起一行。下载和归档汇总逐本列出，失败在前，并标明省略的条数。
- 更新通知把新旧 GID 放在标题下方。ExHentai 封禁与配额告警写明暂停范围，预计恢复时间带 UTC 偏移。
- 单条通知保留最多 512 字的画廊标题，汇总中每本标题保留最多 120 字。长消息会按 Telegram 的长度上限收束。

## [1.16.1] - 2026-12-31

本版无需数据库迁移。

### 提速

- 缩略图后台巡检找到第一张缺失页就停止检查这本。在同规模合成数据中，一轮检查的中位耗时从 83.43 秒降到 13.03 秒。
- 阅读普通目录或 CBZ 时，服务端直接取当前页的记录。用同规模合成数据测量，读取千页以上目录画廊中的一页，后端中位耗时从 38–57 毫秒降到 7–9 毫秒。
- 列表没有匹配结果，或要看的页超过末页时，服务端直接返回空页。同规模合成数据下，测试场景的后端中位耗时下降约 29%–95%。

### 运维

- 前端访问日志新增请求总耗时和后端响应耗时。URL 查询参数省略，在线画廊路径中的访问令牌会打码。

## [1.16.0] - 2026-12-31

### 升级须知

- 本版没有新的数据库迁移（仍是 `0048_dedup_content`），换回 `v1.15.1` 镜像不用降级。
- 在线列表默认仍是滚动自动加载，想改成手动的到「设置 → 在线浏览与快捷操作」关闭。

### 新增

- 在线搜索与关注列表可按页数范围、发布者、发布时间区间筛选（[#63](https://github.com/ResidualBlood/galleryvault/issues/63)）。页数由 E 站过滤，`GET /api/eh/search` 新增 `min_pages`、`max_pages`；发布时间区间跳到截止日期后向更早加载，一轮最多 10 次请求、间隔至少 3 秒。
- 列表视图点发布者名即可按该发布者搜索。
- 设置页新增「在线列表滚动自动加载」开关，关闭后点「加载更多」才加载。
- 在线列表新增「全选已加载」，只选已加载、可见且未入库的项。

### 变更

- 在线列表批量下载按 25 本一批提交，超过 25 本先确认；有画廊没建任务时分别列出各类数量，未成功的保持选中可重试，断线后无法确认的项不会自动重发。
- 翻页、日期跳转、改筛选会清空选择。

### 安全与依赖

- py7zr 更新到 1.1.5（安全修复）。
- FastAPI 下限 0.168.5（GET 路由起自动支持 HEAD）、uvicorn 0.58.0、SQLAlchemy 2.1.10。

## [1.15.1] - 2026-12-25

### 升级须知

- 本版没有新的数据库迁移（仍是 `0048_dedup_content`），换回 `v1.15.0` 镜像不用降级。
- 受影响的是开启了按内容查重（后台页面比对）且库较大的用户：`v1.15.0` 及之前的 `dev` 镜像上，新画廊可能一直算不出查重关系。升级后后台自动补算，不用手动操作。未开启的用户行为不变。

### 修复

- 按内容查重：库大了以后「样板页重新统计」的查询会超过语句超时，后台工作进程反复退出重启，新画廊一直算不出查重关系。查询改为只带每页外观做一次分组（结果与原来一致），全量标记关系过期改为分批写；重数即使失败，也沿用上一次的样板页继续计算关系，任务记录里可见失败原因，之后自动补数。

## [1.15.0] - 2026-12-25

### 升级须知

- 本版包含数据库迁移 `0047_update_confirmed_at` 与 `0048_dedup_content`（版本更新点击确认与按内容查重），后端启动时自动执行。升级前请备份数据库。
- 升级后已有的系列不会自动按新规则重排，需要到系列页点一次「重建系列」或执行一次「扫描库」才会按新规则重新归组与排序。
- 回退不能直接换旧镜像：旧代码不认识新的迁移，后端起不来。降到哪个修订号取决于要换回哪一版：

  | 要换回的版本 | 降级到 |
  |---|---|
  | v1.14.0 | `0046_task_runs`（另外丢掉版本更新上已记录的「更新选中」点击，之后要重新点） |
  | 含 `0047`、早于 `0048` 的 `dev` 镜像 | `0047_update_confirmed_at` |

  不确定时问目标版本的镜像本身，输出里带 `(head)` 的就是它的修订号：

  ```bash
  docker run --rm --entrypoint alembic residualblood/galleryvault-backend:v1.14.0 heads
  ```

  `dev` 标签会跟着本版移动，换回 `dev` 镜像要用它的提交号标签或升级前自己打的回滚标签。
- 回退步骤，在 compose 目录做；有自动更新工具（如 watchtower）的先停掉。
  1. 停后端：`docker compose stop backend`
  2. 仍用新镜像，先导出人工数据（查重决定、系列移除记录、已删系列记录、手动加入的系列成员），成功后才降级。`REV` 按上表填。降级会删掉这些数据和查重指纹、关系。

     ```bash
     REV=0046_task_runs
     docker compose run --rm -T --entrypoint python backend -m galleryvault.scripts.dedup_manual_data export > dedup-manual-data.json.new \
       && mv dedup-manual-data.json.new dedup-manual-data.json \
       && docker compose run --rm --entrypoint alembic backend downgrade "$REV"
     ```

  3. 把 compose 里的镜像标签改成要换回的版本，`docker compose pull backend frontend && docker compose up -d backend frontend`。保留 `dedup-manual-data.json`。
- 回退后重新升级，把人工数据导回：
  1. `docker compose stop backend`，把镜像标签改回新版，`docker compose pull backend frontend`
  2. 先升级数据库，再预演，看清会改什么，然后导回，之后才启动。预演不改任何数据：

     ```bash
     docker compose run --rm --entrypoint alembic backend upgrade head \
       && docker compose run --rm -T --entrypoint python backend -m galleryvault.scripts.dedup_manual_data import --dry-run < dedup-manual-data.json
     ```

     预演没有问题再导回：

     ```bash
     docker compose run --rm -T --entrypoint python backend -m galleryvault.scripts.dedup_manual_data import < dedup-manual-data.json
     ```

     导回只写能确认对象没变的记录，不删任何系列。输出里：
     - `restored`：各项自动带回的条数。
     - `skipped`：没写回的行和原因，需要的话到系列页或查重页手工处理。`series_gone`（原系列已不在）、`series_changed`（原系列的匹配键变了，或导出时的成员只剩一半以下）、`unverifiable`（导出文件没记该系列当时的成员）、`gallery_gone`（画廊已删或在回收站）、`removed_later` / `moved_later` / `present_again`（之后移出过、挪去了别处、又出现在系列里）、`dismissed_later` / `decided_later`（回退期间做过更晚的查重决定）。
     - `returned_series`：你删过、又被旧版建回来的系列（编号、名称、成员数）。先核对成员再删：导出时就在的系列如果在旧版里吸收了已删系列的多数成员，也会列在这里。确认是要删的，到系列页再删一次即可，删除记录已导回，以后不会再生成。
  3. `docker compose up -d backend frontend`。查重设置不导回：再升级后用默认的旧方式（`title` 引擎、工作进程关闭），要用内容引擎按设置页提示重新开启任务、核对、切换。
- 下面几种导回带不回来，请到系列页核对：
  - 手动成员占一半及以上的系列，旧版重建清掉它们后确认不了是同一个系列，相关记录列在 `skipped`。
  - 改过名的自动系列，旧版重建聚不出时会变成手工系列：名字保留，自动成员清空，手动成员列在 `skipped`。
  - 在旧版手动把画廊加进自动系列，之后旧版又重建过：这次添加没有记录。
  - 只靠手动成员撑着、没改过名的系列，可能被旧版重建整个删掉，需手动重建（记录列为 `series_gone`）。

### Added

- 界面全面改版：黑曜石与琥珀金双主题；220px 左侧边栏与顶栏单一搜索框，「管理」下收拢为「更新」与「维护中心」（含查重、回收站、完整性、归档，旧路由继续可用）；画廊卡片快捷操作栏、浏览页继续阅读条与本机库快捷筛选；画廊详情页头图、两栏标签组、缩略图跳页与管理区；下载页改版（实时状态计数、完成时间、文件体积、按状态重试）；收藏夹总览 KPI 与 7 列表格；更新页错误提示本地化。
- 系列卡片翻页与详情页：系列页（`#/series`）改为单卡分页网格，支持名称搜索、类别筛选（同人志和漫画 / 其他 / 全部）与排序（最近更新按本地入库时间最大值、本数、名称），筛选条件与页码写入网址，后退可回到原页与原滚动位置；新增系列详情页（`#/series/:id`），支持分页、网格 / 列表视图切换与跨页多选批量下载。
- 标签页「系列」与画廊详情所属系列：标签页（`#/tags`）命名空间末尾新增「系列」入口及系列总数（独立于标签表，不计入「全部」标签数），点击直达系列详情；画廊详情页（`#/gallery/:id`）元数据区显示所属系列链接，重名时带作者，加入系列下拉支持搜索。
- 按内容查重，默认关闭。两个新设置：`dedup_worker_enabled` 启动查重工作进程，后台读取每个本地画廊的页面清单和已有缩略图，算出画廊之间的关系；`dedup_engine`（`title` / `content`，默认 `title`）决定重复列表用哪种方式。切到 `content` 要先回填完成并通过一次核对，条件不满足时保存被拒并列出原因；切回 `title` 没有条件。升级后不改设置，行为与上一版相同。
- 内容方式下重复分三级：「可删」只在一份的全部页面被另一份逐字节包含时给出，并标明保留哪一份；「版本」（翻译、无修、重扫等）只展示关系，不给删除建议；「待确认」逐对列出。忽略记在一对画廊上，组里多了新成员不会让判过的对重新弹出。
- 删除重复副本：先预览要删什么，确认后在删除前重新读一遍当前文件，保留的那份不再完全包含被删的那份就拒绝。删除时把本地列表、手动系列归属、评分、备注、自建标签转给保留的那份，页面逐页相同时阅读进度也转。只支持 cbz 和文件夹画廊。
- 同 GID 副本在内容方式下按内容给删除建议，删除前同样现读复核。
- 查重回填：缩略图外观按页用最多 4 个线程并行计算；补文件夹画廊的校验和时按文件所在的盘分开读，不同的盘同时读，每块盘最多 3 个线程。并发数在运行中按处理器压力、盘的读延迟和别人对盘的使用自动增减，盘被别人使用时只留一个读线程并放慢，读不到指标时用保守值；每次调整记一条日志。结果与逐页计算相同，已算的画廊不重算。
- 内容查重不把广告页、版权页这类很多不相关画廊共有的页当证据，没有标题提名时，零散几页相像也不再提示「部分重合」；规则变了之后已算的关系自动全部重算一遍，指纹不重算，重算完成前不能切到 `content`。
- 内容方式下跨 GID 重复页不提供「重新计算」，「刷新」只重读列表：画廊有变化时后台自己更新关系，规则或指纹格式变了也由后台自己全部重算。
- 设置页新增查重分区，显示回填进度、切换条件和核对结果；日志页任务名新增 `dedup-compute`、`dedup-verify`。
- 回退用的人工数据导出导入脚本 `python -m galleryvault.scripts.dedup_manual_data export|import [--dry-run]`，用法见上面的升级须知。

### Changed

- 系列归组、命名与卷内排序：
  - 作者不同的画廊不再并进同一个系列；手动加入的成员、手动移除的成员和删掉的系列在重建后保留，删掉的系列不再被重新建出来；查重引擎为 `content` 且实际生效时，查重算出的整本版本关系可以把落单的画廊带进它另一个版本所在的系列（`title` 引擎下或退回 `title` 运行时不读这些关系）。升级后第一次重建，原来混了不同作者的系列会被拆开。
  - 重构归组与标题解析：支持括号内的上下篇、副标题后的卷号、EX 紧贴编号，跳过展会前缀、汉化组与原作名括号；同一作者按日期命名的合集按月归组（命名为「作者 YYYY.MM」）；杂志与只换角色/服装图集不归组；系列名取覆盖成员最多的主干可读形式。
  - 卷内排序与归组共用卷号和日期识别，修正无号首卷及其同名版本、汉数字、Part A/B、副标题首卷、无年份月日与 N/M 分段的顺序，带 `END` / `Final` / `完` 的完结篇排在编号各卷之后、总集篇之前。
  - 重名系列带作者：库内存在多个同名系列时，系列卡片、标签页「系列」、画廊详情页所属系列及「加入系列」下拉均附带作者区分。
- 冷归档删源保护：源目录包含冷包缺失且无法再生的文件（附加文件、非字节一致的 `ComicInfo.xml`、子目录图片、JHenTai metadata 等）或页面内容与冷包不一致时保留源并记日志，清源不再删除 `.log` 文件；旧冷包内容不同时拒绝采纳并在下载页给出原因；各个删除本地文件的入口共用一把删除锁，冷归档删源等不到锁时保留源并记录到配置，重启后与下次归档收尾再试。
- 画廊更新防误删与下载行为：只凭标题匹配不再自动删除本地旧画廊（停在待下载并提示「仅标题匹配」），仅在更新页点击确认或官方接口给出父子关系时才会替换删除；下载指定 GID 时不再自动跟随官方新版。
- 在线列表与详情时间按账号时区：在线搜索列表与在线详情页原样显示 E 站按登录账号时区输出的发布时间，不再经浏览器时区二次换算导致跨日不一致。
- 依赖 `gallery-dedup>=0.4.0`。
- 新增规格 `docs/specs/dedup-series.md`（规则、数据模型、接口契约、删除前复核、验收断言）；部署文档的回退一节改为按目标版本查降级修订号。

### Fixed

- Telegram 机器人暂停与恢复：`/pause`、`/resume` 及读取设置不再用启动时的旧设置快照覆盖运行中已修改的其他设置，Web 与机器人共用实时暂停状态。
- 收藏同步熔断：批量添加、移动或移除收藏遇到认证失效、IP 封禁、5xx 等致命错误，或连续 3 次传输失败 / 降级块零成功时立即熔断停止，失败项保持本地原状。
- 凭据脱敏与坏代理容错：日志、数据库错误与页面提示统一遮蔽 Bot Token、Cookie、代理密码与 API Token；保存无效代理地址会被拒绝，已存坏代理不再阻止后端启动、也不回落直连，改正或清空后自动恢复。
- 阅读器与前端修复：切换画廊时固定进度写入目标防止串写，页面离开（`pagehide`）补发最后阅读页码；在线详情点击第 1 张缩略图显式从第 1 页起读（`?exact=1`）；补强远程封面限流与短负缓存、可信代理 `X-Forwarded-For` 解析与前端 nginx CSP 安全头。
- 标题规范化只删整词的发布说明，不再删掉含这些词的社团名；双语标题只在括号外的 `|` 处切分。
- 处理标题等外部文本的正则不再因特殊输入长时间卡住。
- 历史页封面与列表行距：历史页在列表、网格、表格三种视图均显示本机画廊封面，仅在画廊已删、在回收站、无页或封面加载失败时显示「无封面」；虚拟滚动列表行之间恢复统一间距。
- 收藏夹总览布局：调整 7 列表格列宽，中英文下 1280 / 1440 / 1920 与 390 宽度均不再出现「检查」按钮遮挡轮询单位选择框或行内溢出。
- 画廊网格卡片底栏：窄卡片放不下上传者时隐藏上传者字段，仅保留体积与日期，避免截成单字母残缺。
- 阅读器页码浮层：工具栏显示时立即隐藏并移出底栏区域，不再与右下角设置按钮重叠透出。
- 后台任务活动日志：修复后端重启恢复历史状态后，缩略图与标签同步空转 5 秒误写幽灵完成记录（把上次开始时间算进本次导致异常超长耗时或 0/0 空记录）的问题；补全日志页 `calibrate-storage` 等全部后台任务类型的中英文名称。

### 已知问题

- 不足 100 本的库里只要有 1 本读不出，核对就不通过，要先处理坏文件再切到 `content`。
- 文件夹画廊换成等字节数的新页、或换成修改时间更早的内容时，外观证据可能缺失或沿用旧的。
- 回退到旧版期间对已忽略组做的「恢复」，再次升级后不保留。
- 其余限度见规格里标「已知的限度」的各条。

## [1.14.0] - 2026-12-23

### 升级须知

- 本版包含数据库迁移 0042–0046，后端启动时自动执行。升级前请备份数据库。回退优先恢复在目标版本上做的备份；回退到 v1.13.5 也可以先停后端，执行 `docker compose run --rm --entrypoint alembic backend downgrade 0041_backfill_gallery_uploader` 再换回旧镜像，该降级会丢失在线阅读进度、查重分组状态与任务历史。
- 前端整体重写为 Vue 3，首次打开会替换旧的页面缓存。
- 新增可选的数据库连接池、超时与迁移锁环境变量（见 `.env.example`），不配置即用默认值。

### Added

- 全新的 Vue 3 + Vite + TypeScript 前端与 PWA。
- 在线浏览与在线阅读（浏览器直连 H@H，服务器代理可按设备回退）、伴侣用户脚本与限定权限的 API token。
- 设置页按 13 个分组重组；查重分组可忽略与恢复；下载页显示「入库中 / 入库失败」并支持只重新入库。
- 画廊冷热分层可见、冷库还原到下载目录；后台任务状态持久化，重启后可查。
- ExHentai IP 封禁识别与图片配额冷却：暂停相应请求、到期自动恢复、重启后仍生效，不消耗下载重试次数；原图缺 GP 时不再重试（归档缺 GP 默认仍降级为逐页下载）；跳过内容警告页。（#54、#55）
- 归档下载逐页校验：有坏页则任务失败并列出页号，不入库，保留已购链接供手动重试；发布后同名不同扩展名的旧损坏文件改名为 `*.damaged`。（#57）
- 浏览类页面支持网格 / 列表 / 表格三种视图，在页面内切换并按页面记忆偏好（`localStorage.gv_view_mode`）；窗口小于 600px 时不提供表格，已存的表格偏好只临时回退为列表。
- 卡片、列表行与表格行显示 tag：列表行前 4 条 +「+N」、表格前 3 条 +「+N」、网格卡片悬停 / 聚焦时浮层显示；点击 tag 按本机 / 收藏 / 系列 `tags=ns:name&tag_mode=and` 筛选，在线用 `ns:"name$"` 精确搜索，长按 / 右键可复制原文；中文界面显示译名、英文显示原文，切换语言即时生效。
- 在线列表新增 tag（从列表页 HTML 同一响应的标签节点解析，零额外 EH 请求）、发布时间与上传者；本机列表接口新增 `tags_limit`（缺省 4，`0` 为全部，上限 64）与 `tag_count`（真实总数）。
- 图标改用 Material Symbols Rounded：经 `unplugin-icons` + `@iconify-json/material-symbols` 在构建期编译为内联 SVG（Apache-2.0，`unplugin-icons` MIT，声明见 `frontend/THIRD_PARTY_NOTICES.md`）；控件统一 40 / 36 / 32 高度档位，并引入页头 / 工具栏 / 分页 / 视图切换等基础组件。

### Changed

- Wiki 新增视图切换与 tag 显示 / 点击 / 语言切换说明，并在在线浏览页补充 tag 来源与「取决于 EH 列表显示模式」的限制；`backend/docs/DEVELOPMENT.md` 补充 `tags_limit` / `tag_count`、`/api/eh/search` 新字段与前端图标 / 基础组件约定入口。
- 设计参考新增 EhViewer_CN_SXJ（GPL-3.0）：仅借鉴浏览与 tag 交互行为，不复制代码、资源或字符串。
- 前端文档同步到 Vue 3 + Vite + TypeScript 新前端：新增「在线阅读」页面（在线浏览与详情、浏览器直连 / 服务器代理回退两种通道、隐私说明、伴侣脚本安装与 API token）与「前端开发与构建」页面（架构、开发 / 构建 / 测试命令、设计规范入口）。
- Wiki 设置页按 13 个分组重写，补充分组保存规则、安全敏感确认、默认收藏夹、在线并发与缓存、API token 等新键；在线浏览入口由 `#/discover` 改为 `#/online`（旧链接保留为别名）。
- `backend/docs/DEVELOPMENT.md` 的前端架构、目录、开发 / 构建 / 测试与标签显示说明更新为新前端。

### Fixed

- 缩略图任务每轮失败：解不开的页记录后不再反复排队（源文件变化或手动生成时重试），失败页写日志，计数按轮清零。（#56）
- 下载在画廊入库成功后才记为成功；重新下载不再删除库内已有副本；更新画廊替换旧版前先迁移阅读进度等用户数据。
- 数据库连接不再跨越站点网络请求持有，设置写入改为原子合并，迁移加互斥锁。
- 收藏同步、扫描、删除保护与认证加固等多项修复。

### 已知问题

- 动图只校验第一帧，后续帧损坏的 GIF/WebP 会入库。
- 有效画面之后带大量非零数据的 JPEG 会被判为坏页；带结束标记但中段数据缺失的 JPEG 会通过；使用 64 位扩展 `ftyp` 头的 AVIF 无法打开。
- 归档页复制到画廊目录失败（如磁盘已满）时，归档链接已删除，重试会重新申请归档（与旧版行为相同）。
- 复制成功后清理临时目录失败时，任务显示失败，但新页已发布、旧损坏页已改名。
- 重新下载时，已有页只做结构检查：内容损坏但结构完整的页会被跳过，需先手动删除该文件。
- 直连模式的在线阅读器遇到配额限制后，需重新进入阅读器或切换取图通道才会继续。
- Telegram `/resume` 不解除图片配额暂停；网页端需先「暂停」再「恢复」。
- 风控仍有三项只影响历史记录与恢复及时性的遗留问题，见 #55。

## [1.13.5] - 2026-10-06

- 上传者（uploader）成为可搜索标签：扫描与标签同步从元数据回填画廊 `uploader` 并持久化，生成 `uploader` 命名空间标签（迁移 0040/0041），已有画廊无需重扫；详情页标签组中 uploader 组排到底部。
- 元数据解析支持 `location`（地点）标签命名空间，并容错解析 ehviewer 侧车缺失/异常字段。
- Wiki（Library / Reading，中英）补上传者元数据的获取、回填机制与筛选用法。

## [1.13.4] - 2026-09-19

### Changed

- README 中英改成居中标题与徽章、emoji 功能行、文档表；正文按开源项目说明重写；截图直接展示；保留 Star History 与页脚。
- Wiki 中英（`docs/wiki/`）按同样口径改开篇与功能说明，操作步骤、路由与数字未改。

## [1.13.3] - 2026-09-15

### Changed

- 画廊详情横向封面：不再裁切，改用同图模糊铺底。

## [1.13.2] - 2026-09-15

### Changed

- 动图时长：GIF/WebP 用二进制扫描累加各帧 delay（不再按 50 帧截断），`duration_ms` 前后端封顶 120 秒；解析失败才走 Pillow，且仍最多 50 帧。
- Wiki 对齐本批行为：7z 内存按页解压与 128MB 上限、PDF 超限跳过、幻灯片动图快路径与 120 秒上限、删除 staged / `blocked_paths`、CSRF `Origin: null`（`docs/wiki/` 中英）。

### Fixed

- 7z 固实包按页阅读不再把前面成员累加进 128MB 限额（内存 writer，单页超限拒绝）；PDF 内嵌图同样 128MB，超限跳过。
- 本地删除：路径不在扫描根内（`blocked_paths`）则整本跳过；硬删先标回收站，磁盘删失败留下可追溯记录。
- Alembic 0039：`path_hash` 建 UNIQUE 前清洗重复行，并补 `gallery_updates.download_task_id` / `background_jobs.gallery_id` 外键。
- 收藏夹列表去掉 N+1；若干分页 COUNT 查询收紧。

### Security

- CSRF 拒绝 `Origin: null` 与无 Origin 带会话 Cookie 且无 CSRF token 的 API 变更请求。
- 封面抓取跟随重定向时校验目标 host（防 SSRF）；前端封面 URL 插值转义（防 XSS）。
- 压缩包单页解压上限 128MB，防止解压炸弹。

## [1.13.1] - 2026-09-13

### Changed

- 扫库目录签名减少 stat 风暴；sidecar 回写与 DB 事务解耦。
- `deletion` / `eh_client` 不再引用 `app.main` 状态；回收站全局 `selRecycle` 修正。

## [1.13.0] - 2026-09-13

### Added

- 库扫描支持 `.7z` / `.pdf`（7z 只收图片成员；PDF 抽内嵌图）。

### Changed

- `.galleryvault.json` 读写统一；分类 / 标签 / posted 跨扫描器规整；元数据优先 gdata。
- Wiki 设置页网络访问边界说明。

### Fixed

- 收藏夹缓存元数据调用传 `limit` 而非 `batch_size`。
- Windows 路径匹配与 gid 正则。

## [1.12.7] - 2026-09-13

### Added

- CBZ 内 `.galleryvault.json` 解析 `category`。

### Changed

- Wiki 对照代码修正：SpiderInfo / JHenTai / sidecar 样例、收藏夹三种模式与跳过启发式、Toplist 翻页、Cookie 红/橙条与 IP 封禁、冷库 500 页+2GiB、下载「全部重试」、OPDS 50 条、CBR 依赖 unrar（`docs/wiki/` 中英）。

## [1.12.6] - 2026-09-13

### Changed

- 默认十个收藏夹分类。
- Wiki 阅读器 / 幻灯片说明对齐实现：启动即全屏、退出全屏停止、动图 `duration_ms + 150ms`、缓存头与条漫例外。
- Wiki 库页注明每页条数保存在 `localStorage` 键 `gv_page_size`。

### Fixed

- Wiki 缺页体检路由改为 `POST /api/galleries/integrity/scan`；收藏封面改为 `GET /api/favorites/cover?gid={gid}`。

## [1.12.5] - 2026-09-12

### Changed

- README / Wiki 去掉与其它项目的对照表，只讲自身能力。
- 文档改为**推荐配置 Cookie**；不配也能先当本地库用。

## [1.12.4] - 2026-09-12

### Changed

- README 中英改为 Ehviewer 原生定位、对照表与截图；Wiki 纠正欢迎向导、7z 解压、缺页接口与不存在的 `ArchiverService` 名称。
- Docker Hub Overview 上传前把 README 相对图片改写成 `raw.githubusercontent.com` 绝对地址；`main` 上改 README / 图标 / 截图即可同步描述，不必发版重建镜像。

### Fixed

- 恢复原来的金色相框图标（保险库拨盘稿撤回）。

## [1.12.3] - 2026-09-12

### Added

- 下载页「全部重试」按钮，以及 pending/failed 任务的批量 retry 端点。

## [1.12.2] - 2026-09-11

### Changed

- 缩略图缓存与高并发加载路径整理。

## [1.12.1] - 2026-09-11

### Fixed

- 下载 worker 事件唤醒丢失；Cookie 状态区分 IP banned。

## [1.12.0] - 2026-09-11

### Added

- Telegram Bot 重构为模块化指令路由：全量运维/图库命令、InlineKeyboard 队列操作、启动时自动注册客户端指令菜单。
- Bot `/status` 队列概括、存储展示对齐 Web 端；`/info` `/random` 发送画廊封面（与 Web 相同的 5 级封面降级链）。

### Changed

- 数据库镜像升级为 `postgres:18-alpine`；数据卷挂载 `/var/lib/postgresql`，不再自定义 `PGDATA`。
- 画廊 URL 解析容忍首尾多余斜杠。
- `docker-compose.yml` / `docker-compose.dev.yml` 去掉说明性长注释，保留可启用的环境变量与可选归档卷；宿主归档目录示例改为 `./archive` / `./archive2`。

### Fixed

- 生产环境 Telegram 路由注入；中英指令文案统一。
- Cookie 状态判定、存储与配额展示、画廊标签本地化、队列重试。
- 封面 Path 序列化导致 Telegram 发图失败。
- H@H 无节点 key 时回退 HTML 解析换节点，并同步任务状态。
- 画廊全屏时工具条未隐藏。
- 缩略图突发加载 503、空缓存忽略、画廊缩略图无限滚动恢复。

## [1.11.1] - 2026-09-10

### Fixed

- 隔离画廊更新后的磁盘清理逻辑，避免在 DB 事务内执行文件 I/O 导致事务污染。
- 规范 Series 视图销毁时的 DOM/清理逻辑，避免悬挂引用。

## [1.11.0] - 2026-09-10

### Added

- 前端中英 locale 键对齐，去掉设置/分页等硬编码文案。

### Changed

- README 中英精简为定位 + 页面表 + 可运行命令；`ENCRYPTION_KEY` 改为任意长随机串；`./Archive` 标明 compose 默认注释。
- Wiki 按当前 SPA 路由重写：顶栏含 Series；管理 tab 为独立 hash（`#/duplicates`、`#/duplicates/favorites`、`#/duplicates/cross-gid`、`#/integrity`、`#/archive`）；Home 死链改到分册。
- 缩略图端点 O(1) 旁路、SW cache v5、画廊无限滚动；worker 使用独立 DB 连接池。

### Fixed

- `repair_cbz_filenames.py` 文档不再写成容器内 `/app/scripts/`（该脚本不在镜像里）。
- CHANGELOG 补 `[1.10.0]`，打薄误记进 1.10.1 的 1.8/1.9 特性。

## [1.10.1] - 2026-09-10

- 下载/前端修补：进度查询扩大连接池并超时回退、SW v4 静态资源加 `?v=`、日志最新在上；写入校验 GIF/WebP 防截断，停机排空连接与 worker 协同缩容，CI 兼容 asset 版本 query（py7zr 1.1.3）。

## [1.10.0] - 2026-09-09

- 归档源目录清理（`#/archive`）、分类修复端点、存储计数与离线修复脚本；`archive_fallback` 入库消除任务列表 N+1。
- 后端拆 service / UoW 并缩短 worker 会话；ExHentai 302 自动全局暂停 + Telegram 告警 + 探针恢复；`skip_hath` 轮换与坏页修复。

## [1.9.2] - 2026-09-07

- 幻灯片按动图原生总时长延长切页延迟并等解码后计时；后台任务统一 `TaskManager.track_task` 追踪。

## [1.9.1] - 2026-09-07

- 下载任务 `(status, id)` 联合索引；缩略图周期播种巡检补全缺失；并发可运行时调整，幻灯片间隔改内联输入。
- 纯数字 GID 游标翻页修复；无限滚动生命周期与缩略图平滑加载。

## [1.9.0] - 2026-09-07

- 幻灯片轮播（默认 5s，`gv_slideshow_interval`）、孤儿缩略图清理、生产日志分析脚本；Session/CSRF Cookie 10 年。
- 安全：查重路径穿越、空筛选批量删除、prune 清空与 `confirm=true` 守卫；画廊库虚拟滚动改平铺 DOM，修复 12 项并发竞态。

## [1.8.3] - 2026-09-06

- 查重三子标签（副本 / 收藏 / 跨 GID）与跨 GID 后台聚类；冷归档单卷 500 页上限 + ZipFile LRU；缺页体检拆扫描 / 修复。
- 下载写盘校验 magic header、坏图重拉继承画质；标题日文回退，纯数字 GID 目录名不再当 `title_jpn`。

## [1.8.2] - 2026-09-05

- 阅读器全屏单页 / 双页 / Webtoon 图片宽高撑满视口。

## [1.8.1] - 2026-09-05

- 多归档根目录 `archive_roots` 按剩余空间选目标（旧 `cold_storage_root` 自动升级）；路径配置移入设置页；任务入队写 `quality` 并展示画质角标。

## [1.8.0] - 2026-09-05

- 系列页 `#/series`：自动成组、云端未下载项、手工增删与重建日志；卡片封面 contain + 模糊铺底，封面 miss 回源 `remote-covers`。
- 安全：缩略图 key 路径校验、CBZ 导出鉴权与临时目录收口、日志下载路径限制、待下载任务取消即停。

## [1.7.1] - 2026-09-04

- 通知可清空；收藏夹高级筛选可折叠；设置页分区重排；精确标签筛选改走 `tag_id`；通知时间用本地时区。

## [1.7.0] - 2026-09-04

- OPDS 与 CBZ 导出支持 HTTP Basic（用户名 `galleryvault`）；存储用量改 DB + 增量快照，翻页跳转输入改 Enter/blur 触发。
- 顶栏与管理 tab 重组（回收站 / 体检 / 查重）；文档重构为单屏 README + 模块化 wiki + 运维部署指南。

## [1.6.1] - 2026-09-03

- Discover 新增 Popular/Watched/Toplist；库筛选与保存搜索、本地列表、本地评分/笔记、收藏备注；PWA 仅壳缓存、浅色主题、存储面板、7z/PDF 扫描、OPDS。
- Webtoon 阅读模式；默认口令登录死锁修复；空响应对齐 `no_exhentai_access`，Toplist 走外站。

## [1.6.0] - 2026-09-03

- 下载页批量粘贴入队 / 归档按钮、跟随替换版本、404 明确失败；收藏批量加入与移动；收藏列表内搜索排序。
- 全局暂停持久化、GP/Image Limit 缓存、回收站、缺页体检、库多字段排序 / 阅读状态 / 排除标签、cookie 健康探测 + 顶栏告警。

## [1.5.1] - 2026-09-02

- 一键清除成功下载任务；收藏查重缓存标签 dict 解析崩溃与日志 RingBuffer 过滤修复；单仓 monorepo + CI 路径过滤，依赖与 Actions 升级。

## [1.5.0] - 2026-09-02

- 阅读器 LTR/RTL/双页与手势缩放、模态焦点陷阱、开发热重载 compose；结构化日志（脱敏/RingBuffer/动态级别/导出）、PUID/PGID、收藏批量移动。
- `main.py` 拆为 <100 行工厂 + `middleware`/`lifespan`/`state`（`app_state` 为 SSOT）；repository 拆 DDD 子模块。

## [1.4.1] - 2026-09-01

- 保存设置后 `refresh_services` 同步新旧 state，下载/TG 轮询不再持有已关闭客户端；后台任务注册 `spawn_task` 统一回收。

## [1.4.0] - 2026-09-01

- 更新标题归一化（多章节/双语）与 `__not_fav__` 误判修复；UoW 事务语义、下载入库 tag 格式修复；全栈审查 P0/P1（自然排序、`esc()`、`app_state` 单写、尾页截断）。
- 安全：SSRF 白名单、CSRF Referer/Token 回退、Cookie Secure 自动、过滤删除 5000 行上限、归档成员校验统一。

## [1.3.2] - 2026-08-31

- 归档失败用 `.archive_fallback` 标记回退逐页，避免重试清空进度；ExHentai 请求补全浏览器指纹。
- 前端优化 Phase 0-3 合入（模块化、设计令牌、a11y、虚拟滚动、按需 i18n）；画廊删除不再受扫描根限制，原图升级清理旧页。

## [1.3.1] - 2026-08-30

- ExHentai 归档（zip）下载通道（GP 预览、Range 续传、按任务画质）；任务页区分 archive/逐页并显示画质；缓存 chown 只跑一次（启动 ~11s→7s）。

## [1.3.0] - 2026-08-30

- 文档站与 `docs/wiki/` 规范源；`download_title`、下载目录复用、CJK 标题截断、`__not_fav__`；画廊更新页 `#/updates`。
- 搜索按词匹配且不再猜标签；记住阅读位置与每页条数；登录测活改 `/uconfig.php` 真实校验。

## [1.2.15] - 2026-08-29

- `title_display` 应用到云端收藏与查重等全部视图；阅读器分页保留库筛选；自定义 base URL 输入恢复。

## [1.2.14] - 2026-08-29

- 库搜索支持混合标签+文本与多标签 AND；恢复原站打开与自定义 base URL；后台任务改 DB 持久队列（重启续跑），`page_concurrency` 可调（默认 4）。
- 下载自愈重试 30s→6h（`max_retries=10`）与逐页惰性 keystamp 解析；Telegram 30s 长轮询、日志降噪、慢节点看门狗与 30s read/120s 总预算。

## [1.2.13] - 2026-08-28

- 慢 H@H 节点看门狗（总时长 / 最低速率）与 `509.gif` 限流识别，失败只重下该页。
- 阅读器大页（动图 WebP）加载显著提速。

## [1.2.12] - 2026-08-28

- Telegram 通知支持 `telegram_notify_lang`（中/英）并统一 HTML 格式，下载摘要保持 4096 字符预算。

## [1.2.11] - 2026-08-28

- 新增 JHenTai 下载目录原生扫描（`jhentai_dir`，从 `metadata` 恢复 gid/token/标题/标签）。
- 文档补收藏夹三模式（incremental / watch / force）与「先查重再下载」推荐流程。

## [1.2.10] - 2026-08-27

- 扫描完成通知附带重复副本组数并暴露 `duplicate_gids`；扫描跳过计数不再翻倍。

## [1.2.9] - 2026-08-27

- 扫描按 gid 收集多副本，按 `duplicate_policy` 选主（默认 `keep_first`），其余写入 `duplicate_records` 并在「副本」页处理。

## [1.2.8] - 2026-08-27

- Telegram 摘要在批量下载进行中不再提前切分；合并设置重新走 pydantic 校验（缺 `ENCRYPTION_KEY` 不再启动崩溃）。

## [1.2.7] - 2026-08-27

- Telegram 下载通知默认改摘要模式（`telegram_notify_level` = summary / immediate / failures_only / off）。

## [1.2.6] - 2026-08-27

- 未指定 chat 的自动 Telegram 通知改为群发全部 `telegram_chat_ids`（此前被静默丢弃）。

## [1.2.5] - 2026-08-26

- 后端镜像瘦身约 25MB（去掉未用的 `uvicorn[standard]` 等），仍是单阶段 amd64/arm64 构建。

## [1.2.4] - 2026-08-26

- CSRF Origin 校验改用 `urlparse` 解析 Host，修复 IPv6 访问下写请求全部 403。

## [1.2.3] - 2026-08-26

- 挑战退避移出状态事务，避免占用连接池；收藏夹离开云端后 prune 行；元数据同步计数按次归零。

## [1.2.2] - 2026-08-26

- 下载完成改为增量入库（不跑整库扫描，签名与扫描器一致），封面排队生成。

## [1.2.1] - 2026-08-26

- 收藏本地/云端筛选、下载缺失封面按钮；封面 thumb 直接从收藏列表 glthumb 解析。
- 除画廊库外恢复编号分页（默认 24/页）；标签 chip 限两行。

## [1.2.0] - 2026-08-26

- 下载速度/ETA、阅读器全屏 `F`、无限滚动、`pg_trgm` 索引；页 URL 走 `showpage` API 并发枚举，`.ehviewer` pToken 修复，H@H 读空闲看门狗。

## [1.1.0] - 2026-08-26

- 首启欢迎向导（`#/welcome`）、`POST /api/favorites/download-selected` 批量入队、GitHub Wiki 双语文档。
- 收藏读取 DB 优先、标签同步等待收藏检查；缓存目录属主递归修复。

## [1.0.0] - 2026-08-26

- 首个 tag 版本：本地库扫描（Ehviewer 目录、CBZ/CBR、图片目录）入库 PostgreSQL，命名空间标签云与中文翻译，ExHentai 元数据/收藏监控，下载管理、阅读器、活动日志与 Telegram 通知。
- 单命令部署（amd64/arm64 双镜像 + PostgreSQL）；PBKDF2 鉴权、登录限流、跨源校验、ExHentai 域名白名单与可选 AES-256-GCM 静态加密。

[Unreleased]: https://github.com/ResidualBlood/galleryvault/compare/v1.16.2...HEAD
[1.16.2]: https://github.com/ResidualBlood/galleryvault/compare/v1.16.1...v1.16.2
[1.16.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.16.0...v1.16.1
[1.16.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.15.1...v1.16.0
[1.15.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.15.0...v1.15.1
[1.15.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.14.0...v1.15.0
[1.14.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.13.5...v1.14.0
[1.13.5]: https://github.com/ResidualBlood/galleryvault/compare/v1.13.4...v1.13.5
[1.13.4]: https://github.com/ResidualBlood/galleryvault/compare/v1.13.3...v1.13.4
[1.13.3]: https://github.com/ResidualBlood/galleryvault/compare/v1.13.2...v1.13.3
[1.13.2]: https://github.com/ResidualBlood/galleryvault/compare/v1.13.1...v1.13.2
[1.13.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.13.0...v1.13.1
[1.13.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.12.7...v1.13.0
[1.12.7]: https://github.com/ResidualBlood/galleryvault/compare/v1.12.6...v1.12.7
[1.12.6]: https://github.com/ResidualBlood/galleryvault/compare/v1.12.5...v1.12.6
[1.12.5]: https://github.com/ResidualBlood/galleryvault/compare/v1.12.4...v1.12.5
[1.12.4]: https://github.com/ResidualBlood/galleryvault/compare/v1.12.3...v1.12.4
[1.12.3]: https://github.com/ResidualBlood/galleryvault/compare/v1.12.2...v1.12.3
[1.12.2]: https://github.com/ResidualBlood/galleryvault/compare/v1.12.1...v1.12.2
[1.12.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.12.0...v1.12.1
[1.12.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.11.1...v1.12.0
[1.11.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.11.0...v1.11.1
[1.11.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.10.1...v1.11.0
[1.10.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.10.0...v1.10.1
[1.10.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.9.2...v1.10.0
[1.9.2]: https://github.com/ResidualBlood/galleryvault/compare/v1.9.1...v1.9.2
[1.9.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.9.0...v1.9.1
[1.9.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.8.3...v1.9.0
[1.8.3]: https://github.com/ResidualBlood/galleryvault/compare/v1.8.2...v1.8.3
[1.8.2]: https://github.com/ResidualBlood/galleryvault/compare/v1.8.1...v1.8.2
[1.8.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.8.0...v1.8.1
[1.8.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.7.1...v1.8.0
[1.7.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.7.0...v1.7.1
[1.7.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.6.1...v1.7.0
[1.6.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.6.0...v1.6.1
[1.6.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.5.1...v1.6.0
[1.5.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.4.1...v1.5.0
[1.4.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.3.2...v1.4.0
[1.3.2]: https://github.com/ResidualBlood/galleryvault/compare/v1.3.1...v1.3.2
[1.3.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.15...v1.3.0
[1.2.15]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.14...v1.2.15
[1.2.14]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.13...v1.2.14
[1.2.13]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.12...v1.2.13
[1.2.12]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.11...v1.2.12
[1.2.11]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.10...v1.2.11
[1.2.10]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.9...v1.2.10
[1.2.9]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.8...v1.2.9
[1.2.8]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.7...v1.2.8
[1.2.7]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.6...v1.2.7
[1.2.6]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.5...v1.2.6
[1.2.5]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.4...v1.2.5
[1.2.4]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.3...v1.2.4
[1.2.3]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.2...v1.2.3
[1.2.2]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.1...v1.2.2
[1.2.1]: https://github.com/ResidualBlood/galleryvault/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/ResidualBlood/galleryvault/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/ResidualBlood/galleryvault/releases/tag/v1.0.0
