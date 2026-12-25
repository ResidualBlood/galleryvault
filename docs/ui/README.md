# GalleryVault 页面与前端代码地图

> 回答“有哪些页面、从哪进、数据从哪来、代码在哪”。路由权威源是
> `frontend/src/router/routes.ts`，导航权威源是
> `frontend/src/components/shell/navigation.ts`；视觉与组件规范唯一出处是
> [DESIGN.md](../../frontend/docs/design/DESIGN.md) + `frontend/src/styles/tokens.css`。

## 页面清单

hash 路由。导航共 12 个目的地（`navigation.ts` 的 `navDestinations`：主区 5 +
探索 3 + 管理 2[更新/维护中心] + 固定底部 2；维护中心收拢查重/回收站/完整性/归档并保留全部旧路由），另有登录 / 欢迎 / 详情 / 阅读器等子页。

| 页面 | 路由 `#/` | 视图文件 | 数据源 |
|---|---|---|---|
| 登录 | `/login` | `frontend/src/views/LoginView.vue` | `POST /login`（`src/api/auth.ts`） |
| 浏览（首页） | `/browse` | `frontend/src/views/browse/BrowseView.vue` | `GET /api/galleries`；在线续读 `GET /api/eh/history`（`views/history/online/OnlineContinue.vue`） |
| 在线 | `/online`（别名 `/discover`） | `frontend/src/views/online/list/OnlineListView.vue` | `GET /api/eh/search`、`GET /api/eh/status` |
| 在线详情 | `/online/g/:gid/:token` | `frontend/src/views/online/detail/OnlineDetailView.vue` | `GET /api/eh/galleries/{gid}/{token}` |
| 在线阅读器 | `/online/g/:gid/:token/read/:page` | `frontend/src/views/online/reader/OnlineReaderView.vue` | `GET /api/eh/galleries/.../pages/{n}/resolve` |
| 本机库 | `/library` | `frontend/src/views/library/LibraryView.vue` | `GET /api/galleries` |
| 画廊详情 | `/gallery/:id` | `frontend/src/views/gallery/GalleryDetailView.vue` | `GET /api/galleries/{id}` |
| 阅读器 | `/reader/:id/:page` | `frontend/src/views/reader/ReaderView.vue`（壳 `ReaderShell.vue`） | `GET /api/galleries/{id}/pages/{n}` |
| 系列 | `/series` | `frontend/src/views/series/SeriesView.vue` | `GET /api/series`（卡片分页）、`GET /api/series/tombstones` |
| 系列详情 | `/series/:id` | `frontend/src/views/series/SeriesDetailView.vue` | `GET /api/series/{id}`（成员按卷号序分页） |
| 标签 | `/tags` | `frontend/src/views/tags/TagsView.vue` | `GET /api/tags/search`；「系列」分类走 `GET /api/series?category=all&sort=count` |
| 历史 | `/history` | `frontend/src/views/history/local/HistoryView.vue` | `GET /api/history` |
| 收藏夹 | `/favorites` | `frontend/src/views/favorites/FavoritesView.vue` | `GET /api/favorites/categories`、`GET /api/favorites/check-status` |
| 收藏单夹 | `/favorites/:id` | `frontend/src/views/favorites/FavListView.vue` | `GET /api/favorites/{id}/items` |
| 收藏夹重复 | `/favorites/manage`（别名 `/duplicates/favorites`） | `frontend/src/views/duplicates/FavoriteDuplicatesView.vue` | 收藏重复的扫描 / 状态 / 忽略端点（`src/api/duplicates.ts`） |
| 已忽略的收藏重复 | `/favorites/ignored` | `frontend/src/views/duplicates/FavoriteDuplicatesIgnoredView.vue` | 同上（ignored） |
| 下载 | `/downloads` | `frontend/src/views/downloads/DownloadsView.vue` | `GET /api/downloads` |
| 更新 | `/updates` | `frontend/src/views/updates/UpdatesView.vue` | `GET /api/updates` |
| 更新（已忽略） | `/updates/ignored` | `frontend/src/views/updates/UpdatesIgnoredView.vue` | `GET /api/updates/ignored` |
| 查重 | `/duplicates`（`RouterView` 嵌套） | `frontend/src/views/duplicates/DuplicatesView.vue` | `POST /api/scan`、`GET /api/scan`、`GET /api/scan/duplicates` |
| 跨 GID 重复 | `/duplicates/cross-gid` | `frontend/src/views/duplicates/CrossGidView.vue` | `GET /api/library/duplicates/cross-gid`、`POST /api/library/duplicates/{decisions,delete}` |
| 回收站 | `/recycle` | `frontend/src/views/recycle/RecycleView.vue` | `GET /api/galleries/trash`、`GET /api/galleries/expunged` |
| 完整性 | `/integrity` | `frontend/src/views/integrity/IntegrityView.vue` | `GET /api/galleries/integrity` |
| 归档 | `/archive` | `frontend/src/views/archive/ArchiveView.vue` | `GET /api/archive`、`GET /api/system/storage` |
| 日志 | `/logs` | `frontend/src/views/logs/LogsView.vue` | `GET /api/logs`、`GET /api/system/logs` |
| 设置 | `/settings/:group?` | `frontend/src/views/settings/SettingsView.vue` | `GET` / `POST /api/settings`（13 组，`parity/settings-map.json`）、`GET /api/library/duplicates/engine` |
| 欢迎（首登向导） | `/welcome` | `frontend/src/views/welcome/WelcomeView.vue` | `GET /api/onboarding/status` |
| 样张（设计调试） | `/_kit` | `frontend/src/views/kit/KitView.vue` + `kit/sections/*.vue` | 静态（懒加载，不进导航） |
| 兜底 | `*` | 重定向 `/browse` | — |

## 共用组件与导航

| 组件 / 区域 | 代码 | 出现位置 |
|---|---|---|
| 应用壳 / 顶栏 | `frontend/src/components/AppShell.vue`、`components/shell/NavLink.vue` | 全部非沉浸页（阅读器与其设置覆盖层除外） |
| 抽屉 / 侧轨 / 底栏 | 同一张导航表：`components/shell/navigation.ts`（`navGroups` / `navFixed` / `bottomDestinations`） | 全部非沉浸页 |
| 维护导航 | `frontend/src/views/updates/components/MaintenanceTabs.vue`（回收站 / 重复副本 / 收藏夹重复 / 跨 GID / 缺页体检 / 归档） | 维护类页面 |
| 视图切换 | `frontend/src/composables/useViewMode.ts` + `components/gallery/ViewModeToggle.vue`，grid / list / table 按页记忆 | 浏览类列表页 |
| 页面骨架 | `frontend/src/components/ui/{PageHeader,Toolbar,ToolbarGroup,Pager,SelectionBar}.vue` | 浏览类页面 |
| 数据视图 | `frontend/src/components/gallery/{GalleryCollection,GalleryCard,GalleryListRow,GalleryTable}.vue` | 列表 / 网格 / 表格 |

## 设计系统入口

Token 与组件规范不在这里复制：规范正文见
[DESIGN.md](../../frontend/docs/design/DESIGN.md)，色值以
`frontend/src/styles/tokens.css` 与 `tokens.required.json` 为准。

| 项 | 位置 |
|---|---|
| 设计规范正文（C01–C19，编号冻结） | `frontend/docs/design/DESIGN.md` |
| Token 来源 | `frontend/src/styles/tokens.css` |
| 必备 Token 与对比度清单 | `frontend/docs/design/tokens.required.json` |
| 静态样张 | `frontend/docs/design/specimen.html`（`#/_kit` 也渲染控件阶梯） |
| 参考与许可证边界 | `frontend/docs/design/REFERENCES.md` |
| 打包依赖许可 | `frontend/THIRD_PARTY_NOTICES.md` |
| 守门脚本 | `frontend/scripts/check-design.mjs` |

每批 UI 的硬约束（详见 DESIGN.md §0/§5）：只用 `--gv-*` token；
`node frontend/scripts/check-design.mjs` 退出码 0；亮 / 暗 × 1280 / 390 四张
截图存树外，并在回执中列出对照章节。

## 改代码前要知道的事

代码里看不出来、不知道就会改错的约束，按函数名或常量名搜。

### 请求与状态

- `getReaderPageMeta`（`src/api/reader.ts`）的路径里两个占位符都叫 `{id}`，不能用同文件的 `fill`：它会把两个都换成同一个值。
- `waitForCategoryRefresh`（`src/api/tags.ts`）先等一个间隔再查：接口返回时后台任务还没把自己标成运行中，马上查会当成已经完成。
- `useAppSettings`：要在点击里 `window.open` 的页面，挂载时先调 `ensureAppSettings` 预载，否则可能等请求等过了浏览器的用户手势时限。读到 `null` 表示按默认值处理，不是「设置已关」。保存设置后（含 `WelcomeView.vue`）要调 `resetAppSettingsCache`，它会递增代际号使在途旧请求不再写回缓存。
- `maskFromEnabled`（`src/stores/online.ts`）全不选和全选都返回 0：EH 的 `f_cats` 是「禁用哪些分类」的位掩码，0 就是不过滤。
- `size_min`、`size_max` 在本机库和收藏单夹的 URL、已存搜索里都是 MiB，接口要的是字节，只在 `toGalleryQuery` 和 `buildFavListParams` 里换算。`LibrarySaveBar.vue` 拿到的已经是字节，存之前要换回 MiB，否则套用已存搜索时会再乘一次。
- `computeGroupSave`（`src/views/settings/save.ts`）只发改过的字段，不要改成整组提交：没改的字段不该被界面上的默认值覆盖。
- `parity/settings-map.json` 的 `securitySensitiveKeys` 要和后端 `_SECURITY_SENSITIVE_KEYS` 一致，由 `scripts/check-parity.mjs` 校验。
- `ARCHIVE_PACK_DIFFERS`（`src/views/downloads/format.ts`）要和后端 `services/cold/orchestrate.py` 的 `ADOPT_REFUSED` 逐字相同，下载页靠整句比对认出这种失败。
- `CrossGidView.vue` 和 `FavoriteDuplicatesView.vue` 的 `load` 第一次请求带分页参数，因为还不知道后端用哪个引擎。返回的若是标题引擎的一页，要再不带参数取一次全量：标题引擎的筛选在前端做。
- `addFavoritesBatch`（`src/api/favorites.ts`）每批 25 个、批间停 200 毫秒，用来压低对 EH 的请求频率，别为了提速去掉；`addGalleriesToFavorites`（`src/api/library.ts`）直接复用它。`src/stores/favorites.ts` 和批量收藏只按接口返回的 `successful_gids` 改界面状态，不按请求参数先改。
- `safeHref`、`coverSrc`（`src/views/updates/url.ts`）挡掉 `javascript:` 这类地址。重复项页把后端给的链接放进 `href`、`GalleryCard.vue` / `GalleryListRow.vue` / `GalleryTableRow.vue` / `GalleryThumb.vue` / `HistoryRow.vue` / `WelcomeView.vue` / `SeriesCard.vue` / `SeriesDetailView.vue` / `OnlineContinue.vue` 把封面放进 `src` 前都过了它们，别绕开。

### 列表与虚拟滚动

- `src/stores/library.ts` 的 `LIST_ROW_HEIGHT`、`LIST_ROW_HEIGHT_COMPACT`、`TABLE_ROW_HEIGHT` 对应 `--gv-size-list-row`、`--gv-size-table-row`，`LIST_ROW_GAP`（`8px`，对应 `--gv-space-2`）是虚拟列表行间距，`GRID_CARD_INFO_HEIGHT`（按 `GalleryCard.vue` 样式 `8 + 40 + 4 + 16 + 12` 计算为 `80`，Chromium 实测 `.gallery-card__body` 为 `80px`、含上下 `1px` 边框共 `82px`）对应 `GalleryCard.vue` 封面以下的高度。没有检查保证两边一致，改一边要改另一边，否则虚拟滚动的行位置会错。
- `VirtualGrid.vue` 的 `chainIfSentinelVisible`：追加一页后哨兵可能仍在 `IntersectionObserver` 的范围内，观察器不会再触发，要靠它接着加载下一页。
- `VirtualGrid.vue` 的 `lastLayout` 只能在新布局渲染之后更新：切换网格、列表、表格时，要用里面的旧行高和旧列数算出首个可见画廊，再滚回同一画廊。
- `table-columns.ts` 的 `hideBelow` 比的是表格容器的宽度，不是视口宽度：同样的视口，侧栏展开时能放的列更少。
- `favoriteToGalleryItem` 给出的 `id` 是 EH 的 gid，不是本地画廊 id：收藏单夹的选择、下载、移动、移除都按 gid 提交。
- `FAV_TABLE_COLUMNS` 只给标题列 `sortKey`：收藏接口的页数、大小、评分只有降序，遇到不认识的 `order_by` 不报错，直接按 `last_seen_desc` 排。要让别的列也能排，先在后端补升序。
- 共用卡片的 `posted_at` 不一定是发布时间：收藏单夹在默认/首次收藏排序下放 `first_seen_at`，按 `posted_at_desc` 排序时优先放 `posted_at`（后端未返回时留空，不以 `first_seen_at` 冒充发布时间）；历史放 `last_read_at`，回收站放 `trashed_at` 或 `updated_at`。
- 在线搜索列表（`OnlineListView.vue` / `normalizePosted`）与在线详情页（`OnlineDetailView.vue` / `formatPosted`）优先使用后端透传的账号时区原文 `posted_text`（无时区后缀的 `YYYY-MM-DD HH:MM`）：`normalizePosted`、`formatDate`（`src/stores/library.ts`）与 `formatPosted`（`src/views/gallery/format.ts`）遇到无时区后缀的墙钟日期时间字符串时不经 `new Date()` 按浏览器时区换算，保证账号时区非 UTC 时列表与详情日期完全一致、不跨日偏移；带时区后缀的 ISO 字符串（本机库 PostgreSQL 时间）与时间戳回退分支仍按浏览器本地时区格式化。
- `FavListView.vue` 的 `linkPropsFor` 为网格、列表、表格行生成真实目标（本地条目指向 `gallery_id` 对应的详情与阅读器，云端条目按 `planFavoriteOpen` 指向在线路由或外链），支持中键、右键新标签与修饰键打开；`onCollectionClick` 绑在捕获阶段，放行修饰键与非左键，仅在云端设置未预载完时拦截补拉或在 `cookieFallback` 时给出提示。`OnlineListView.vue` 的 `onTagClickCapture` 绑在捕获阶段，把标签追加到当前搜索词，而不是整个替换。

### 导航

- `NavLink.vue` 的 `targetTo` 里 `void route.path` 不能删：`lastMaintenancePath` 读的是 `localStorage`，不是响应式数据，靠它在换页后重算维护中心的去向。

### 对话框与浮层

- `FavPicker.vue` 在两种宽度下共用同一个 `<dialog>`，只换样式。打开期间跨断点时若换成另一个组件，对话框和焦点会一起丢（用例在 `frontend/e2e/dialog-review-fixes.spec.ts`）。
- `Toast.vue` 监听 `ui.toasts` 用 `flush: "pre"`：先显示 popover 宿主，再插入文字，否则读屏可能不播报。
- `TagMenu.vue` 的 `captureRestoreTarget` 要在 `onBeforeMount` 里调：焦点在 `<body>` 上时它靠 `elementFromPoint` 找标签，菜单渲染后取到的会是菜单自己，关闭后焦点就回不到原来的标签。
- `Dialog.vue`、`Sheet.vue` 关闭时在 `close()` 之后加 `aria-hidden`：离场动画期间元素还在页面上，要先对读屏隐藏。

### 输入框

- `Input.vue` 拦掉了回车的默认提交，改发 `enter` 事件；放进 `<form>` 时要监听 `enter` 自己提交。它没有声明 `keydown` 事件，`TagSuggest.vue` 在外层监听冒泡上来的按键。

### 阅读器

- `#/reader/:id/:page` 和在线阅读路由的 `page` 都从 0 起数，在线进度接口的 `page` 从 1 起数（`OnlineReaderShell.vue` 的 `sendProgress`、`boot`）。在线路由的 `0` 默认表示接着上次的进度，无进度才从第 1 页开始；从详情页点第 1 张缩略图（`OnlineThumbGrid.vue` / `OnlineDetailView.vue`）会附带 `?exact=1`，`OnlineReaderView.vue` 据此传 `initialPage = 0` 显式从第 1 页开始，翻离第 0 页后清除 `exact`。
- 在线阅读必须给 `ReaderShell` 传 `progressSender`。`ReaderShell.vue` 在 `loadGallery` 开头先冲刷并销毁旧的 `ProgressWriter`，新建时通过 `createProgressSender` 把当时的 `galleryId`、`source` 与 `progressSender` 固定捕获进闭包（发送时不读实时 `props.galleryId`，防止切换画廊时把上一本进度串写到下一本）；在线页面源（`kind !== "local"`）没有 `saveProgress` 且漏传 `progressSender` 时直接拒绝，禁止回退写本地进度接口（避免 EH gid 撞上本地画廊 id）。
- `ProgressWriter`（`src/reader/progress.ts`）的 `flushAndDispose` 用于 `ReaderShell.vue` 卸载与重载画廊：若前一笔请求仍在途，会保留最后一笔待发进度并在在途请求结束后立即补发；`flushNow({ force: true })` 供 `pagehide` 使用，有待发进度时即使上一笔仍在途也立即以 `keepalive` 发出最终页码（后端 `GREATEST` 保证乱序无害）。
- `ReaderShell.vue` 按页缓存已解析的图片地址。在线模式下单页 `retryPage` 会先调 `source.invalidate?.(page)` 并清掉该页缓存后重新解析（`online-direct` 不拼接 `?r=n` 以免破坏 H@H URL 签名）；`OnlineReaderShell.vue` 切换取图方式或整页重试靠 `reloadKey` 加一重挂 `ReaderShell` 并重建页面源，监听 `source` 的清理函数会立即作废被替换的 `current` 实例（`OnlineDirectPageSource.dispose` 同时唤醒并拒绝排队中的 `waiters`）。`source` 里的 `void reloadKey.value` 不能删。
- `loadImageSize`（`src/reader/sources/online-direct.ts`）在显示前先把图加载一遍：加载失败，或宽高都不超过 `ONLINE_PLACEHOLDER_MAX_EDGE`（4px），就递增 `retry` 重新解析。后端只能在解析阶段按 URL 后缀拦截 `/509.gif`、`/509s.gif`，直连模式下后端不代下图片，保留 4px 阈值作为 H@H 节点返回 1×1 等极小占位或坏图时的直连兜底换节点机制。

## 交付门槛

- 文案：各页在 `frontend/src/locales/{zh,en}/<feature>.json` 或页面旁的
  `messages.ts` 定义；空态用 `EmptyState`、错误态用 `ErrorState`。
- 测试钩子：稳定 `data-testid`（`gallery-card`、`gv-page-header`、
  `gv-toolbar`、`view-mode-toggle` 等），mock / real E2E 共用。
- 无障碍：键盘可达、焦点可见、非文本对比度以 `check-design.mjs` 的扫描 +
  E2E 审计为准；未逐页核对的写“未核对”。
