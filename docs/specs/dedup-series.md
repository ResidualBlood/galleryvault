# 查重与系列：规则、数据模型、接口与验收

> 状态：规格已定，表已建（迁移 `0047_dedup_content`），其余未实现。
> 覆盖四项功能：重复副本（同 GID）、跨 GID 重复、收藏夹重复、系列作品。
> 判定规则和全部阈值归 `gallery-dedup` 包（0.3.0 起，第 12 节）；主仓只调用包，不复制规则，本文按常量名引用。
> 文中的测量数字来自一份 17,938 个画廊、359 万页的库（2026-12），评测脚本不随主仓发布。

## 1. 为什么要改

现状（`gallery_dedup` 包 + `services/duplicates.py`、`services/series.py`）只看标题：

- 跨 GID 与收藏夹重复：标题归一化后同核即成组，组与组只要共享一个 gid 就合并。
  同名不同内容的图集、同一刊物的不同期、同一合集的不同部分被当成重复；
  不同标题的同一作品（翻译、无修、重扫）找不到。实测自动成组的准确率 25.7%、召回 35.7%。
- 同 GID 副本：按页数、文件大小、修改时间等策略选胜者，不比较内容；
  被截断或重编码的副本会被建议保留，完整的那份被建议删除。
- 系列：同名加同原作标签就能成组，作者不同也会并到一起；
  重建时手动加入的成员丢失，手动删除的系列被重新建出来。
- 忽略记在「组」上：组里多一个成员，整组重新弹出，已经判过的对要再判一遍。
- 删除按展示行执行，不看当前文件：展示之后文件变了，照样删。

## 2. 证据

按可信度从高到低，标题和作者排在最后，只负责「提名」，不单独决定任何自动结果。

| 证据 | 来源 | 说明 |
|---|---|---|
| 页面字节 | 压缩包中央目录里每页的 `size` 与 `crc32`，不解压；文件夹画廊读文件算 | 两页键相等即字节相同 |
| 页面大小 | `gallery_pages.manifest.size` | 没有 CRC 时的弱证据：要求相邻两页大小同时相等，且只进「待确认」 |
| 页面外观 | 已缓存的页面缩略图的 256 位梯度哈希 | 汉明距离不超过 `LOOK_MATCH_BITS` 视为同一页；接近全黑全白的页（`LOOK_MIN_POPCOUNT`）不参与 |
| 版本链 | `gallery_metadata.parent_gid` | E 站声明的新旧版本 |
| 标题 | 包里现有的标题归一化 | 只提名 |
| 作者 | 作者标签加标题里解析出的作者（3.6 的同一份定义） | 只提名 |

外观哈希的算法固定为：缩略图转灰度，用 Pillow `LANCZOS` 缩到 `LOOK_GRID`（17×16），
每行相邻两个像素左亮于右记 1，共 256 位，高位在前。缩放在主仓做，取位在包里做（`look_hash`）。

外观比对分两步：抽样页（前 `EARLY_PAGES` 页加中间三页，`sampled_pages`）用来找候选和粗筛；
被提名的一对再用全部页面按阅读顺序比对（最长递增匹配），得到两个覆盖率：占较小画廊的比例和占较大画廊的比例。
全页比对要求双方都「外观齐全」：已算哈希的页数不低于页数的 `DENSE_COMPLETE`，且页数不超过 `DENSE_MAX_PAGES`。

## 3. 规则

### 3.1 一对画廊的关系

`gallery_dedup.relate(a, b)` 是只依赖这两个画廊自身数据的纯函数，按下表自上而下取第一条成立的：

| 条件 | 级别 | 类型 `kind` | 含义 |
|---|---|---|---|
| 双方都有 CRC，页面集合完全相同 | 可删 | `identical` | 字节完全相同 |
| 双方都有 CRC，一方每一页都在另一方里 | 可删 | `contained` | 被完全包含，被包含方多余 |
| CRC 重合达 `NEAR_RATIO`，且占较大一方达 `MUTUAL_RATIO` | 版本 | `near` | 同一作品，个别页不同 |
| CRC 重合达 `NEAR_RATIO`，但只占较大一方的小部分 | 版本（单向） | `near_part` | 较小者基本在较大者里 |
| 全页比对：占较大一方达 `DENSE_SAME` | 版本 | `visual_dense` | 同一作品的不同版本（翻译、无修、重扫、重编码） |
| 全页比对：占较小一方达 `DENSE_PART` | 版本（单向） | `part_look` | 单话在单行本里、图集在合集里，但不是同一份文件 |
| 版本链相同 | 版本 | `chain` | E 站声明的版本 |
| 不能做全页比对时，抽样页相像达 `VISUAL_STRONG` | 版本 / 单向 | `visual` / `visual_part` | 页数相差一倍以上按单向处理 |
| 页面大小重合达 `NEAR_RATIO`（无 CRC），外观没有证实 | 待确认 | `size_match` | |
| CRC 部分重合（至少 `PARTIAL_MIN_SHARED` 页且达 `PARTIAL_RATIO`） | 待确认 | `partial` | |
| 全页比对介于 `DENSE_DIFFERENT` 与上面两条之间 | 待确认 | `partial_look` | |
| 标题提名，内容无法比较 | 待确认 | `title` | 例如只在云端收藏夹里的条目 |
| 其余，包括标题或作者提名但比过内容、确认不同 | 不提示 | | |

只有全页比对能推翻抽样页的结论：开头几页相同、之后不同的两个画廊不是版本。
用户写的 `same` 决定在展示时表现为版本级、类型 `manual`（第 6 节），不由 `relate` 产生。

### 3.2 级别对应的行为

| 级别 `tier` | 界面行为 | 删除 |
|---|---|---|
| 可删 `deletable` | 自动成组，标明「内容已被某画廊完全包含」和保留者 | 给出删除建议，用户确认后经第 13 节的复核才删；不自动删 |
| 版本 `version` | 自动成组，只展示关系 | 不给删除建议。不同语言、有无修正是不同版本，不是多余副本 |
| 待确认 `review` | 按「对」逐条列出 | 无 |
| 不提示 | 不出现 | 无 |

「可删」只由字节证据产生。外观再像、标题再一致，也进不了这一级（`duplicate_links` 上有对应的检查约束）。

### 3.3 成组

`gallery_dedup.build_groups(links)`：

| 组 | `key` | 成员 |
|---|---|---|
| 可删（`kind='covered'`） | `keep:<保留者 gid>` | 保留者和它完全包含的画廊。包含关系一直追到最大的那一个，保证组内每个多余成员都被保留者本身包含。字节完全相同时保留者取已收藏的，其次取 gid 较大的 |
| 版本，双向 | `version:<最小 gid>` | 连通分量，一组即一个作品的各个版本 |
| 版本，单向（`kind='parts'`） | `whole:<较大画廊 gid>` | 较大的画廊和它的各个部分。部分之间不连通，也不和较大画廊的其他版本连通 |
| 待确认 | `review:<gid_a>:<gid_b>` | 不成组，一对一行。提示对第三个画廊不说明任何事 |

`key` 随成员变化，只用于列表渲染，不是持久标识；持久的只有成对的关系和成对的决定。

### 3.4 同 GID 副本

`gallery_dedup.resolve_copies`：某一份副本的页面（按字节）包含其余所有副本时，它是保留者，其余可删；
没有这样的副本就不给删除建议，交给用户。现有 `duplicate_policy` 的自动策略只在这个前提成立时才执行，
否则按 `manual` 处理。副本没有 CRC 时一律按 `manual`。用户手动删除副本时的复核见 13.4。

### 3.5 收藏夹重复

与跨 GID 重复用同一份关系，只取双方都在收藏夹里的对。只在云端收藏、本地没有文件的条目没有内容可比，
标题提名时列为「待确认」。不再单独维护一套收藏夹分组算法。

### 3.6 系列

在现有打分（`calculate_series_score`）上加三条：

1. 作者闸门：一个画廊的「作者」是它的作者标签加上从标题解析出的作者（`GalleryFeatures.artists`，小写）。
   两个画廊都有作者、没有相同作者、也没有相同社团标签时，不连边。只看标签不够：
   库里有作者标签的画廊 10,854 个，加上标题解析后有作者的 16,772 个。
2. 版本随作品：查重得到的双向版本关系可以把一个落单的画廊带进它另一个版本所在的系列；
   版本关系不合并两个系列，两个互为版本的落单画廊也不构成系列。`duplicate_links` 里有数据就生效，与 `dedup_engine` 无关。
3. 人工决定是输入：见 6.2。

聚类按排序后的键遍历，系列以最小成员标识，结果与输入顺序无关。
作者的取法在主仓只有一份（`services/series.py`），查重的作者键（3.7）用同一个函数。

### 3.7 候选来源

`relate` 对任意一对都能给出结果，但不能两两全算；下面六个来源决定哪些对送去算。
每个来源都是对称的（a 找得到 b，b 就找得到 a），所以先算谁结果都一样。
包里的 `candidate_pairs(items)` 是这张表的内存版参考实现，主仓用数据库实现同一张表（5.3）。

| 来源 | 条件 | 进入 `relate` 后还要过的门 |
|---|---|---|
| 页面字节 | 双方都有 CRC，至少共有一个页面键 | 无 |
| 页面大小 | 至少共有一个「相邻两页大小」键 | 无 |
| 抽样页外观 | 抽样页哈希的分段键（`band_keys`）至少共有 `MIN_SHARED_BANDS` 个 | 抽样页相像至少 `VISUAL_WEAK` 页 |
| 版本链 | 在 `parent_gid` 连成的同一分量里 | 无 |
| 标题 | 共有一个标题键（`title_tokens`），且双方作者不冲突（都有作者而没有交集才算冲突） | 无 |
| 同作者 | 共有一个未超限的作者键 | 粗筛：一方的抽样页与另一方的**全部**页面相像至少 `VISUAL_WEAK` 页（两个方向取大）；双方都不是外观齐全时不通过 |

「同作者」是为没有共同字节、标题也不同的「单行本中间某一话」加的：这一话的抽样页不是单行本的抽样页，
抽样页外观找不到它。用字节证据确凿的对反推各来源能提名多少：

| 提名来源 | 同一作品（75 对） | 被包含（87 对） |
|---|---|---|
| 抽样页外观 | 42 | 24 |
| 同作者 | 60 | 64 |
| 同社团标签 | 4 | 13 |
| 抽样页 ∪ 同作者 | 71 | 73 |
| 抽样页 ∪ 同作者 ∪ 同社团 | 71 | 73 |

同作者把两组从 42、24 补到 71、73；同社团在此之上一对也没补，不做（第 9 节）。代价：

- 全库同作者候选 520,101 对；每个画廊的候选数中位 20、P95 279、P99 464、最大 508；最大的作者块 465 个画廊。
- 粗筛每对 0.48 毫秒，全页比对每对 4.40 毫秒（纯 Python，页数中位 80）。粗筛放过约 12%（13,371 对里 1,562 对），
  字节确凿且可粗筛的 133 对里放过 132 对。全量重建因此多出约 9 分钟单核计算；增量每个画廊多出的时间中位约 20 毫秒，最多约 0.5 秒。
- 在取了全页哈希的 2,236 个画廊上，同作者提名新增 13 条版本、115 条单向包含、135 条待确认，没有一条与已有标注矛盾。

上限与记录（常量在包里）：

- `AUTHOR_BLOCK_LIMIT = 1000`：一个作者键下的画廊超过这个数，该键不参与提名。实测最大 465，目前没有键超限；
  上限用来挡住解析出错产生的「大杂烩」键和无界的计算量。
- `AUTHOR_KEYS_LIMIT = 64`：一个画廊最多取 64 个作者键（按字典序），实测最多 46 个（合集）。
- 因此每个画廊的同作者候选数硬上限是 `AUTHOR_KEYS_LIMIT × (AUTHOR_BLOCK_LIMIT − 1)`，实测最大 508。
  不按「每个画廊取前 N 个候选」截断：那样 a 选中 b 而 b 没选中 a，结果取决于先算谁，增量与全量不再相等。
- 超限不静默：被跳过的键写进该画廊的 `gallery_fingerprints.author_skipped`，`GET /api/library/duplicates/engine`
  返回被跳过的作者键、各自的画廊数和受影响画廊数（8.2），工作进程每次发现新超限的键写一条 `WARNING` 日志。
- 一个键跨过上限（或回落）时，它名下所有画廊的 `author_skipped` 一起更新并重算（5.2 第 4 步），
  所以增量结果仍与全量相同。

## 4. 数据模型与迁移

### 4.1 表

五张新表，由迁移 `0047_dedup_content` 一次建好，不改现有表。后续批次不再加迁移；要改列先改本节。

`gallery_fingerprints`：每个有 gid 的本地画廊一行，只由查重工作进程写。

| 列 | 类型 | 含义 |
|---|---|---|
| `gallery_id` | bigint，主键，外键 `galleries.id`（级联删除） | |
| `algo` | smallint | 计算时包的 `ALGO_VERSION`；与当前不等即过期 |
| `source_sig` | varchar(64) | 计算时的 `galleries.storage_signature`；不等即文件变了 |
| `meta_sig` | varchar(32) | 文件之外的输入的摘要：标题、作者键、是否收藏、版本链分量 |
| `page_count` | int | |
| `page_keys` | bigint[] | 每页一个 `page_key(crc32, size)`（折成有符号 64 位）；没有 CRC 时放页面大小；0 表示未知 |
| `keys_exact` | bool | `page_keys` 是否来自 CRC |
| `size_pairs` | bigint[] | 相邻两页大小的键（`size_pair_keys`），只给 `keys_exact=false` 的画廊填 |
| `looks` | bytea | 每页 32 字节，按阅读顺序，没有哈希的页填 0 |
| `looks_count` | int | 已算哈希的页数 |
| `band_keys` | int[] | 抽样页哈希的分段键（`band_keys`） |
| `title_keys` | text[] | 标题键（`title_tokens().stored`） |
| `author_keys` | text[] | 作者键，至多 `AUTHOR_KEYS_LIMIT` 个 |
| `author_skipped` | text[] | `author_keys` 里因超过 `AUTHOR_BLOCK_LIMIT` 而不参与提名的键 |
| `revision` | bigint，默认 1 | 关系所依赖的任何内容变化时加 1 |
| `links_revision` | bigint，可空 | 上次算关系时的 `revision`；与 `revision` 不等即关系过期 |
| `error` | varchar(32)，可空 | 取不到证据的原因：`missing`、`unreadable`、`no_pages` |
| `updated_at` | timestamptz | |

索引：`page_keys`、`size_pairs`、`band_keys`、`title_keys`、`author_keys` 各一个 GIN（数组重叠 `&&` 找候选）；
`gallery_id` 上一个部分索引，条件 `links_revision IS DISTINCT FROM revision`（工作进程取待算队列）。
不在进程内存里维护倒排：内存倒排在这个规模上要占数 GB。

`duplicate_links`：一对 gid 上次算出的关系，重算时按 gid 整批替换。以 gid 为键，不设外键（一侧可以是只在云端的收藏）。

| 列 | 类型 | 含义 |
|---|---|---|
| `gid_a`、`gid_b` | bigint，联合主键，`gid_a < gid_b` | |
| `tier` | varchar(16)，`deletable` / `version` / `review` | |
| `kind` | varchar(16) | 3.1 表里的类型 |
| `redundant_gid` | bigint，可空 | 多余的一方；只有 `tier='deletable'` 时可非空，且必须是这一对之一 |
| `inside_gid` | bigint，可空 | 被包含的一方；只有 `tier='version'` 时可非空，且必须是这一对之一 |
| `shared`、`looks_matched` | int | 共有页数、抽样页相像数 |
| `a_in_b`、`b_in_a` | real | 字节重合占各自的比例 |
| `coverage` | real，可空 | 全页比对占较小一方的比例 |
| `computed_at` | timestamptz | |

`duplicate_decisions`：用户对一对 gid 的决定，「已忽略」的唯一记录（第 6、7 节）。重算从不写它。

| 列 | 类型 | 含义 |
|---|---|---|
| `gid_a`、`gid_b` | bigint，联合主键，`gid_a < gid_b` | |
| `verdict` | varchar(16)，`distinct` / `same` | 不是重复（或都保留）/ 按同一作品处理 |
| `source` | varchar(16)，`user` / `migrated` | `migrated`：由旧的忽略组导入 |
| `decided_at` | timestamptz | |

`series_item_removals`（`series_id`、`gallery_id` 联合主键，都带级联外键；`removed_at`）：从某个系列里手动移除的成员。

`series_tombstones`（`id`；`match_key`；`member_gallery_ids bigint[]`；`deleted_at`）：手动删除的自动系列，不设外键。

体量实测：指纹表 50 MB，三个内容索引合计 325 MB（实测时给全部画廊都填了大小相邻对，按上表只给没有 CRC 的画廊填会小一半以上）。

### 4.2 迁移

`0047_dedup_content` 只建表，降级即删表，不读不改任何现有数据。
旧的忽略组导入成对级决定由应用做（7.3），不放在迁移里：导入必须与「忽略时双写」的代码同时生效，否则两者之间做的忽略会漏。

## 5. 计算

### 5.1 查重工作进程

指纹和关系只有一个写入者：后端启动的一个子进程 `python -m galleryvault.services.dedup.worker`。
它不靠事件队列，而是每一轮对比「现在的库」和「上次算的」：漏掉的通知、重启、崩溃都不会留下永久的过期数据。

每一轮按顺序做（每一步内部按 `gallery_id` 升序，一个画廊一个事务）：

1. 刷新指纹（5.2）。
2. 重算关系（5.3）：`links_revision IS DISTINCT FROM revision` 的画廊。
3. 云端收藏：「只在云端的收藏」指在收藏夹里、没有未回收本地画廊的 gid。它们的集合（gid 和标题）的摘要与
   `app_config['dedup_cloud_sig']` 不同，或本轮第 2 步重算过任何画廊时，逐个重算这些 gid 的关系（候选来源只有标题和版本链）。
4. 清理：删掉任一侧既不是本地未回收的画廊、也不在收藏夹里的关系。
5. 补文件夹画廊的页面字节：`keys_exact=false` 且存储形态是文件夹的画廊，每轮至多 `DEDUP_FOLDER_BATCH` 个，读文件算 CRC。

没有事做时每 `DEDUP_WORKER_POLL_SECONDS` 秒查一次。`dedup_worker_enabled=false` 时子进程不启动（默认）。
运行参数放在主仓 `services/dedup/worker.py`（它们不是判定规则）：`DEDUP_WORKER_POLL_SECONDS = 60`、`DEDUP_FOLDER_BATCH = 20`，
其余见 5.5。

### 5.2 刷新指纹

对每个有 gid、未回收的画廊，下列任一成立就重算它的指纹：没有指纹行；`algo` 不等于 `ALGO_VERSION`；
`source_sig` 不等于 `galleries.storage_signature`；`meta_sig` 不等于现算的值；外观不齐全而缩略图文件数比 `looks_count` 多。

1. 页面键：压缩包读中央目录；其他形态先填页面大小（`keys_exact=false`），文件夹留给 5.1 第 5 步。打不开记 `error`。
2. 外观：对每一页，缩略图缓存里有就算哈希，没有就留 0。不为查重生成缩略图，不读原图。
3. 标题键、作者键、版本链分量、是否收藏，现算。`meta_sig` 是它们的摘要。
4. 作者键超限：全库按键计数，超过 `AUTHOR_BLOCK_LIMIT` 的键集合为 S；每个画廊的 `author_skipped` 应等于 `author_keys ∩ S`，
   不等的更新。
5. 写入时，只要 `page_keys`、`keys_exact`、`size_pairs`、`looks`、`band_keys`、`title_keys`、`author_keys`、
   `author_skipped`、`meta_sig` 任一变化，`revision` 加 1。

`source_sig` 和已算的页面键、外观没变时，第 1、2 步跳过，只做便宜的第 3、4 步。
每轮判断「谁过期了」用聚合查询对全库一次求出，不逐个画廊查；空转一轮的开销在 W 批验收时实测并写进提交说明。

### 5.3 重算一个 gid 的关系

1. 读它的指纹，记下 `revision` 为 r。
2. 按 3.7 的六个来源从数据库取候选（已回收的画廊不算），读候选的指纹，拼成 `Item`（`make_item`）。
3. 对每个候选调用 `relate(a, b, skipped_authors=S)`。
4. 一个事务里：删掉这个 gid 与其他本地画廊之间的全部关系，插入新算出的，其中对端在此刻已不是本地未回收画廊的不插；
   `links_revision` 置为 r。它与只在云端的收藏之间的关系归 5.1 第 3 步管，这里不动。
5. 若此刻 `revision` 已不等于 r，这一行仍然过期，下一轮再算。

只在云端的收藏没有指纹行，它的 `Item` 只有标题、版本链和「已收藏」。5.1 第 3 步对每个这样的 gid 整批替换它的全部关系
（对端可以是本地画廊，经 `title_keys` 找到，也可以是另一个云端收藏）。本地画廊一有重算，这一步就跟着跑，所以两类关系不会互相落后。
全量重建就是把所有行的 `revision` 加 1；它与增量走同一段代码，所以结果相同。

### 5.4 计算过程中数据变了

| 情形 | 处理 |
|---|---|
| 正在算的画廊文件或元数据变了 | 下一轮 5.2 发现摘要不同，`revision` 加 1，重算；5.3 第 5 步保证不会把旧结果标成最新 |
| 候选的另一方变了 | 另一方自己会被重算，重算整批替换它的关系，覆盖掉这次写入的旧关系。工作进程串行，替换一定发生在之后 |
| 候选的另一方被删了 | 5.3 第 4 步写入时过滤；漏网的由 5.1 第 4 步清理；读取接口只返回两侧都存在的关系 |
| 用户在计算中写了决定 | 决定与关系是两张表，互不覆盖；展示时叠加 |
| 用户在计算中点了删除 | 删除只信当前文件（第 13 节），不信关系表 |
| 列表请求遇到计算进行中 | 返回已提交的关系，并带 `stale=true` |

### 5.5 回填与对生产的影响

回填没有单独的任务：打开 `dedup_worker_enabled` 后，工作进程发现所有画廊都没有指纹行，按 5.1 逐个算完。

| 方面 | 做法 |
|---|---|
| 并发 | 一个子进程、单线程、一条数据库连接。不占用请求的连接池，不与请求线程争解释器锁 |
| 优先级 | 子进程以 `nice 19` 启动；镜像里有 `ionice` 时再加 IO 空闲级（只在 BFQ 调度器下有效）。与调度器无关的限速：每处理完一个画廊，休眠同样长的时间（`DEDUP_WORKER_DUTY = 0.5`） |
| 读取量 | 压缩包只读中央目录；缩略图读已有缓存（全库约 50 GB、359 万个小文件，各读一次）；文件夹画廊的原文件放在最后、每轮限量 |
| 断点续跑 | 进度就是表里的状态：算完一个画廊提交一次，重启后从没算的继续，不重复已完成的 |
| 进度可见 | `GET /api/library/duplicates/engine`（8.2）给出总数、已有指纹数、待算数、出错数；有待算项期间在 `task_runs` 里有一条 `dedup-compute` 运行记录（`done`/`total`、心跳），日志页可见 |
| 内存 | 一次只装载一个画廊和它的候选的指纹（每页 32 字节）。子进程设地址空间上限 `DEDUP_WORKER_MEMORY_LIMIT_MB = 2048`，超过即该画廊失败、记日志、下一轮重试；验收时实测常驻内存 |
| 不拖住页面请求 | 列表接口只读 `duplicate_links`，从不触发计算；候选查询（GIN）只在工作进程自己的连接上跑，带 `statement_timeout`（`DEDUP_WORKER_STATEMENT_TIMEOUT_MS = 120000`），超时的画廊留到下一轮。实测缓存热时一个画廊的候选查询合计中位约 25 毫秒、最慢约 80 毫秒，首次碰冷索引页时个别查询到过几秒到 30 秒：这些只会让工作进程变慢 |
| 失败 | 子进程异常退出由后端按 1、2、4…分钟退避重启；连续失败记 `task_runs.last_error` |

耗时是估计，没有在生产实测：缩略图哈希约每页 2 毫秒，全库约 2 小时计算，按 0.5 占空比约 4 小时；关系首算约 15 到 20 分钟。

## 6. 人工决定的保存

### 6.1 查重

- 决定记在「对」上，不记在组上。`distinct`：这两个不是重复，或者都要保留，以后不再提示；
  `same`：按同一作品处理，没有证据也展示（版本级、类型 `manual`）。
- 重算只替换 `duplicate_links`，从不写 `duplicate_decisions`。展示 = 关系叠加决定（`apply_decisions`）。
- 忽略一个组等于给用户看到的成员两两写 `distinct`（含彼此没有直接关系的成员）。之后有新画廊进来，只出现涉及新画廊的对。
- 同一决定重复提交不报错、不产生新行；对同一对提交相反的决定，后者覆盖前者。
- 画廊被删除后它的决定保留，无害；同一 gid 重新入库时决定仍然有效。

### 6.2 系列

- 手动建的系列（没有 `match_key`）重建时完全不动。
- 手动加入的成员（`series_items.source='manual'`）留在原系列；它本该归入的聚类跟着它并入该系列。
- 手动移除的成员记入 `series_item_removals`，只是不再自动回到那个系列，不影响它进别的系列。
  现有的全局排除表 `series_exclusions` 语义不变，移除接口不再往里写。
- 手动删除的自动系列记入 `series_tombstones`：键相同或成员是被删集合子集的聚类不再重建；墓碑可以撤销（8.7）。
- 手动改过的名字（`name_manual`）保留，现有行为不变。

## 7. 引擎切换与回滚

### 7.1 配置项

| 配置 | 取值 | 默认 | 作用 |
|---|---|---|---|
| `dedup_worker_enabled` | bool | `false` | 启动查重工作进程（回填、增量） |
| `dedup_engine` | `title` / `content` | `title` | 跨 GID、收藏夹重复的列表来源，同 GID 副本规则（3.4） |

两项都经现有的 `POST /api/settings` 修改。`dedup_engine=content` 时不允许关掉工作进程（409 `dedup_worker_required`）。

### 7.2 切到 `content` 的条件

把 `dedup_engine` 改成 `content` 时服务端现场判断，任一不成立即拒绝（409 `dedup_not_ready`，`blockers` 列出不成立的项）：

| `blockers` 值 | 必须成立的条件（不成立时出现该值） |
|---|---|
| `worker_disabled` | `dedup_worker_enabled=true` |
| `fingerprints_missing` | 每个有 gid、未回收的画廊都有指纹行 |
| `fingerprints_stale` | 每行的 `algo`、`source_sig` 都是当前值 |
| `links_stale` | 没有 `links_revision IS DISTINCT FROM revision` 的行 |
| `look_coverage_low` | 页数不超过 `DENSE_MAX_PAGES` 且没有 `error` 的画廊里，外观齐全的占比不低于 `DEDUP_SWITCH_MIN_LOOK_COVERAGE = 0.95` |
| `import_pending` | 旧忽略组已导入（7.3） |
| `verify_missing` / `verify_failed` | 最近一次核对（下）成功，且完成时间晚于最后一次指纹或关系写入 |

有 `error` 的画廊不挡切换（坏文件是事实），数量在状态里可见。

核对（`POST /api/library/duplicates/verify`，任务名 `dedup-verify`）：

1. 每条可删关系，重新读保留者和多余者的文件清单，用 `contains` 重算；不成立的条数必须为 0。
2. 每个 `status='dismissed'` 的旧组（`cross_gid`、`favorites`），成员两两都有 `distinct` 决定；缺的对数必须为 0。
3. 把各级别、各类型的关系条数和组数写进任务结果，供负责人在切换前过目。

切回 `title` 没有前置条件。切换由负责人手动做，不自动。

### 7.3 两个引擎共用一份「已忽略」

不变量：**一对画廊是否被忽略，只看 `duplicate_decisions` 里有没有它的 `distinct`。两个引擎都读它。**

- 导入（一次，幂等）：路由批次的代码首次启动时，把每个 `status='dismissed'` 的 `cross_gid`、`favorites` 旧组的成员
  两两写成 `distinct`（`source='migrated'`，已存在的不覆盖），完成后记 `app_config['dedup_decisions_imported']`。旧行不改。
- 标题引擎下忽略或恢复一个组（现有路由）：同一事务里改旧行状态，并写入或删除成员两两的 `distinct`。
- 标题引擎扫描出组后，组的状态由决定推出：成员不少于两个且两两都是 `distinct` 即 `dismissed`，否则 `open`。
  这与现有行为一致（被忽略的组多了新成员就重新打开），只是依据从行状态换成了决定。
- 内容引擎下忽略、恢复只写决定表，不写 `duplicate_groups`。
- 任何写决定的入口写完后，都对成员同时含这对 gid 的旧组按上一条重算状态，保证旧行状态始终是决定的派生值。

由此：`title → content`，旧的忽略经导入和双写都在决定表里，内容引擎不再提示这些对；
`content → title`（回滚），内容引擎期间做的忽略也在决定表里，标题引擎出组时照此判为已忽略；
恢复同理，在哪个引擎下恢复的，另一个引擎下也是恢复的。

两个引擎的组不一样大，这一点无法消除：内容引擎下忽略了 {a, b}，回滚后标题引擎的组若是 {a, b, c}，
其中 a–c、b–c 没判过，这个组会显示。这是「新的对」，不算已忽略内容重新弹出。`same` 决定标题引擎不读。

### 7.4 回滚

- 把 `dedup_engine` 改回 `title`：列表改读 `duplicate_groups`，下一次扫描按旧规则重写；同 GID 副本回到旧的纯策略路径。
  系列的三条改动不随引擎切换（它们是对现有缺陷的修正），要撤只能回退代码。
  指纹、关系、决定三张表原样保留，工作进程可以继续跑也可以关掉。
- 迁移降级即删五张表；降级前须先回到 `title`，并接受内容引擎期间的决定和系列移除、墓碑记录丢失。
- 内容引擎期间 `duplicate_groups` 的 `cross_gid`、`favorites` 行没有被改写，标题引擎回来时接着用。

### 7.5 旧引擎保留多久

标题引擎的代码（`services/duplicates.py` 的标题路径、`services/maintain/favorite_duplicates.py` 的扫描、
`duplicate_resolver` 的纯策略路径）在生产切到 `content` 之后的下一个版本 tag 里仍然保留。
再下一个 tag 删除它们和 `dedup_engine` 配置项，前提是生产在 `content` 下连续运行满 14 天且没有回滚过。
`duplicate_groups` 里 `cross_gid`、`favorites` 的行届时不再有读者；删这些行属于删数据，另行请主人确认，不在本规格内。

## 8. 接口契约

### 8.1 约定

- 都在现有登录保护之下。gid 是整数；成对的 gid 不分先后，服务端自己排序。
- 本节新增的错误一律是 `{"detail": {"code": "<下文的值>", "message": "<给人看的话>", …}}`；
  现有路由原有的错误保持现有的字符串 `detail`。
- 「现有」= 路径和原有字段不变，只加字段或参数；「新」= 新路由。标题引擎下现有路由的行为与今天一致：
  组对象不变，顶层多出 `engine` 和分页字段。前端按 `engine` 分支。
- 列表里的每个成员 `items[]` 沿用现有字段（`gid`、`gallery_id`、`title`、`title_jpn`、`display_title`、`url`、`token`、
  `favorited`、`category`、`favcat`、`pages`、`page_count`、`file_size`、`storage_type`、`cover_url`、`cover_data`），
  内容引擎下多一个 `role`：`keeper` / `redundant` / `whole` / `part` / `member`。
- 内容引擎下的组对象（跨 GID 与收藏夹通用）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `key` | string | 3.3 的组键 |
| `id` | null | 内容引擎没有组的行号（标题引擎下是整数） |
| `status` | `open` / `dismissed` | |
| `tier` | `deletable` / `version` / `review` | |
| `kind` | string | `covered`、`parts`、各关系类型，或多个类型用 `+` 连接 |
| `artist` | string 或 null | 沿用现有字段，取首个成员的作者 |
| `keeper_gid` | int 或 null | 可删组的保留者 |
| `redundant_gids` | int[] | 可删组里多余的成员 |
| `whole_gid` | int 或 null | 单向包含组里较大的画廊 |
| `part_gids` | int[] | 单向包含组里的各部分 |
| `links` | 对象数组 | 组内每条关系：`gid_a`、`gid_b`、`tier`、`kind`、`redundant_gid`、`inside_gid`、`shared`、`a_in_b`、`b_in_a`、`looks_matched`、`coverage`、`decision`（null 或 `same`） |
| `items` | 对象数组 | 成员，保留者或较大画廊在前，其余按 gid 升序 |

- 排序固定：级别（可删、版本、待确认）→ 组内最小 gid → `key`。分页参数 `page`（从 1 起）和 `page_size`（1 到 200）；
  不传 `page_size` 即不分页（现有行为）。

### 8.2 引擎状态与核对

**新** `GET /api/library/duplicates/engine`

```json
{
  "engine": "title",
  "worker_enabled": false,
  "ready": false,
  "blockers": ["worker_disabled", "fingerprints_missing"],
  "progress": {"galleries": 0, "fingerprints": 0, "fingerprints_stale": 0, "links_stale": 0,
               "errors": 0, "look_complete": 0, "running": false},
  "nomination": {"author_block_limit": 1000, "skipped_galleries": 0,
                 "skipped_authors": [{"author": "…", "galleries": 1200}]},
  "verify": {"status": "none", "completed_at": null, "deletable_checked": 0, "deletable_failed": 0,
             "dismissed_groups": 0, "dismissed_pairs_missing": 0,
             "links": {"deletable": 0, "version": 0, "review": 0}, "by_kind": {}},
  "imported": false
}
```

`blockers` 的取值见 7.2；`verify.status`：`none` / `running` / `passed` / `failed`。

**新** `POST /api/library/duplicates/verify`：启动核对。202 `{"started": true}`；
409 `task_running`（核对在跑）；409 `links_stale`（还有待算的关系）；409 `worker_disabled`。

**现有** `POST /api/settings`：新增字段 `dedup_engine`、`dedup_worker_enabled`。
409 `dedup_not_ready`（带 `blockers`）；409 `dedup_worker_required`；422 取值不合法。`GET /api/settings` 返回这两项。

### 8.3 跨 GID 重复

**现有** `GET /api/library/duplicates/cross-gid`

| 参数 | 说明 |
|---|---|
| `status`（现有） | `open`（默认）/ `dismissed` |
| `tier`（新增） | `deletable` / `version` / `review`；不传即全部。标题引擎忽略 |
| `q`（新增） | 成员标题的子串，不分大小写。标题引擎忽略（前端照旧本地过滤） |
| `page`、`page_size`（新增） | 见 8.1 |

响应：原有 `ready`、`count`（本页组数）、`groups`；新增
`engine`、`total`（过滤后、分页前的组数）、`page`、`page_size`、
`counts`（`{"deletable": n, "version": n, "review": n}`，当前 `status` 下各级别组数；标题引擎下为 null）、
`stale`（有待算的关系时为 true）。

内容引擎下：`status=open` 的组 = `build_groups(apply_decisions(关系, 决定))`；
`status=dismissed` 的组 = 对「有 `distinct` 决定且仍有关系的对」做 `build_groups`。
`ready` = 关系至少完整算过一轮（`dedup-compute` 至少成功结束过一次）。只返回两侧都还存在的关系。
范围：跨 GID 页面取两侧都是本地画廊的关系；收藏夹页面（8.6）取两侧都在收藏夹里的关系，含只在云端的条目。

**现有** `POST /api/library/duplicates/cross-gid/{group_id}/dismiss`、`…/restore`：
标题引擎下行为不变，另按 7.3 双写决定。内容引擎下 409 `engine_mismatch`（改用 8.4）。

**现有** `POST /api/library/duplicates/cross-gid/refresh`：标题引擎不变。内容引擎下把全部指纹的 `revision` 加 1（全量重算），
202，响应体同 GET 第一页；409 `task_running`（已有待算项）；409 `worker_disabled`。

### 8.4 对级决定

**新** `POST /api/library/duplicates/decisions`

请求 `{"verdict": "distinct" | "same", "gids": [int, …]}`，`gids` 2 到 100 个、互不相同，对其中每两个写入决定。
忽略一个组就是把用户看到的 `items[].gid` 全部传上来：写的是用户看到的那些对，不是服务端此刻重新解析出的组。

响应 200 `{"verdict": "distinct", "pairs": 3, "written": 3}`。`written` 是新写入或改了结论的对数；
同一请求再发一次返回 `written: 0`，仍是 200。对已有相反结论的对，覆盖并把 `source` 改为 `user`。

错误：422 `invalid_request`（数量、重复、非正整数）；422 `unknown_gid`（`gids` 里有既不是本地画廊也不在收藏夹的，
`detail.gids` 列出）。两个引擎下都可用。

**新** `POST /api/library/duplicates/decisions/revoke`

请求 `{"gids": [int, …]}`（同上限制），删除其中每两个之间的决定，不论结论。
响应 200 `{"pairs": 3, "removed": 2}`；没有可删的也是 200、`removed: 0`。不校验 gid 是否存在。

不提供决定的列表接口：已忽略且仍有关系的对在 `status=dismissed` 里看得到，没有关系的决定不产生任何展示。

### 8.5 查重删除

**新** `POST /api/library/duplicates/delete`，语义和各情形见第 13 节。

请求：

```json
{"items": [{"gid": 111, "keeper_gid": 222}], "remove_favorite": false}
```

`items` 1 到 20 条（每个保留者要完整读一遍，条数多了会超出一次请求的合理时长；前端分批顺序提交）。`remove_favorite=true` 时，先从云端收藏夹移除被删的 gid，云端确认成功的才删本地。

响应 200：

```json
{"results": [{"gid": 111, "keeper_gid": 222, "status": "deleted", "reason": null}],
 "deleted": 1, "rejected": 0, "failed": 0}
```

| `status` | `reason` | 含义 |
|---|---|---|
| `deleted` | null | 复核通过，已删 |
| `rejected` | `gallery_missing` | 要删的画廊已不在库里或已回收（含重复提交：上一次已经删了） |
| `rejected` | `keeper_missing` | 保留者不在库里、已回收或文件不存在 |
| `rejected` | `keeper_unreadable` | 保留者打不开或内容校验失败 |
| `rejected` | `gallery_unreadable` | 要删的画廊读不出页面清单 |
| `rejected` | `no_checksums` | 任一方拿不到页面字节键（非压缩包、非文件夹） |
| `rejected` | `not_contained` | 保留者不包含要删的那份；`detail.missing_pages` 给出缺的页数 |
| `failed` | `cloud_failed` | 云端移除失败，本地未动 |
| `failed` | `delete_failed` | 复核通过但删除出错；`detail.failed_paths` 同现有删除接口 |

整个请求被拒（什么都不删）：422 `invalid_request`（空、超过 20 条、`gid == keeper_gid`、同一个 gid 出现两次、
同一个 gid 既是要删的又是保留者）；409 `delete_busy`（等删除锁超过 `DEDUP_DELETE_LOCK_TIMEOUT_S = 30` 秒）。

内容引擎下，查重页面删除本地文件只走这条路由；`POST /api/favorites/remove` 的 `delete_local=true` 在查重页面不再使用
（只移出收藏夹、不删本地的用法照旧）。图库页面的普通删除不受影响。

### 8.6 收藏夹重复与同 GID 副本

**现有** `GET /api/favorites/duplicates/status`：原有 `running`、`stage`、`done`、`total`、`last_error`、`groups`、
`group_count`、`item_count`、`ignored`。新增参数 `tier`、`q`、`page`、`page_size`，新增字段 `engine`、`total`、
`page`、`page_size`、`counts`、`stale`，含义同 8.3。内容引擎下 `groups` 是 8.1 的组对象，
范围是双方都在收藏夹里的关系；`running` 表示云端收藏那一步或关系重算在进行。

**现有** `GET /api/favorites/duplicates/ignored`：仍返回 `[{key, title, gids, items}]`。
内容引擎下是收藏夹范围内 `status=dismissed` 的组，`title` 取首个成员的显示标题。

**现有** `POST /api/favorites/duplicates/ignore`（`{key, title?, gids?}`）：标题引擎下行为不变，另按 7.3 双写；
没传 `gids` 时取该 `key` 现有行的成员。内容引擎下等同对 `gids` 提交 `distinct`，`gids` 少于两个时 422 `gids_required`。

**现有** `DELETE /api/favorites/duplicates/ignore?key=`、`POST /api/favorites/duplicates/unignore?key=`：
标题引擎下行为不变，另删除该组成员两两的决定。内容引擎下按 `key` 在已忽略的组里找，撤销它成员两两的决定；
找不到 404 `group_not_found`。

**现有** `POST /api/favorites/duplicates/scan`：标题引擎不变。内容引擎下只触发 5.1 第 3 步，
202 `{"started": true}`；409 `task_running`。

**现有** `GET /api/scan/duplicates`：每组新增 `suggestion`：
`{"keep_path": string|null, "redundant_paths": [string], "reason": "identical"|"contained"|"differs"|"no_checksums"}`。
只有 `identical`、`contained` 时 `keep_path` 非空。标题引擎下为 null。

**现有** `POST /api/scan/duplicates/{gid}/resolve`（`{path, delete_others}`）：新增请求字段
`confirm_not_contained`（默认 false）。`delete_others=true` 时按 13.4 复核：
409 `keeper_unreadable`；409 `not_contained`（`detail.copies` 列出每份不被包含的副本的 `path` 和 `missing_pages`，
什么都不删），带 `confirm_not_contained=true` 重发才删。原有的 404、422 不变。标题引擎下行为不变。

### 8.7 系列

**现有** `GET /api/series`：`items[].galleries[]` 每个成员新增 `source`（`auto` / `manual`）。

**现有** `POST /api/series/{id}/items/remove`：请求、响应不变。行为改为记入 `series_item_removals`（只对自动系列），
不再写全局排除。

**现有** `POST /api/series/{id}/items`：不变；加入时删掉该画廊在这个系列上的移除记录。

**现有** `DELETE /api/series/{id}`：响应新增 `tombstoned`（bool）；删的是自动系列时写墓碑。

**现有** `POST /api/series/rebuild`：响应新增 `kept_manual`、`skipped_tombstoned`、`blocked_by_author` 三个计数。

**新** `GET /api/series/tombstones`：`[{"id": 1, "match_key": "…", "member_gallery_ids": [1, 2], "deleted_at": "…"}]`，
按 `deleted_at` 倒序，不分页。

**新** `DELETE /api/series/tombstones/{id}`：200 `{"deleted": true, "id": 1}`；404 `tombstone_not_found`。
撤销后下一次重建会重新生成该系列。

### 8.8 对应的前端页面

| 页面 | 现在 | 内容引擎下 |
|---|---|---|
| `views/duplicates/CrossGidView.vue` | 全量取组、本地过滤分页；按 `group.id` 忽略、恢复；删除走 `removeFavorites` | 按 `engine` 分支。级别三个分区（带 `counts`），服务端分页和 `q`；忽略、恢复走 8.4，传组内全部 gid；删除只出现在可删组，走 8.5；待确认行两个按钮：「不是重复 / 都保留」（`distinct`）、「是同一作品」（`same`）；`stale` 时提示结果可能不完整 |
| `views/duplicates/FavoriteDuplicatesView.vue`、`FavoriteDuplicatesIgnoredView.vue` | 按 `key` 忽略 | 同上，数据来自 8.6 |
| `views/duplicates/DuplicatesView.vue` | 选一份保留、删其余 | 显示 `suggestion`；收到 409 `not_contained` 时列出缺页数并二次确认 |
| `views/series/SeriesView.vue` | | 成员显示 `source`；删除自动系列时说明「重建不会再生成」；墓碑列表与撤销 |
| 设置页 | | `dedup_worker_enabled`、`dedup_engine`，以及 8.2 的进度、`blockers`、核对结果、被跳过的作者键 |

## 9. 不做

| 不做 | 理由 |
|---|---|
| 自动删除任何文件 | 误删不可恢复；可删级也只给建议 |
| 仅凭标题或外观给出删除建议 | 实测标题同核的对多数内容不同；外观相同的翻译版、无修版不是多余副本 |
| 读原图算哈希、为查重生成缩略图 | 缩略图已经缓存，足以区分页面；读原图要解压全部归档（约 1.6 TB） |
| 为查重向 E 站请求元数据 | 出口 IP 受限；只用库里已有的 `parent_gid` |
| 给全库每一页建近似检索索引 | 页数在百万级，倒排体量与库本身相当。改用「同作者」提名加粗筛（3.7），剩下找不到的是没有共同字节、标题不同、作者键也不同的包含关系：字节确凿的 87 对里 14 对、同一作品 75 对里 4 对 |
| 「同社团标签」作提名来源 | 实测全库多 52,987 对候选（每画廊中位 0、P95 32、最大 122），在抽样页加同作者之上一对字节确凿的对也没补到（71/75、73/87 不变） |
| 每个画廊按候选总数截断 | 截断不对称，结果会取决于计算顺序（3.7）。改为按作者键的块大小设限 |
| 没有 gid 的本地画廊参与跨 GID 查重 | 关系和决定以 gid 为键；当前库里没有这样的画廊 |
| 把「待确认」连成组 | 提示不具传递性，连起来会重新出现大而杂的组 |
| 改写标题归一化规则来提高精度 | 标题只做提名后，归一化的误合并不再产生自动结果；规则本身留给包单独演进 |
| 跨收藏夹分类的特殊处理 | 收藏夹重复只是关系的一个过滤视图 |
| 系列的内容证据 | 系列成员本来就是不同内容，页面证据帮不上；只加作者闸门 |
| 决定的列表、导出接口 | 已忽略视图够用（8.4） |
| 跨 GID 删除的「强制删除」 | 保留者不包含被删者时，这不是重复；要删请去图库页 |
| 事件队列驱动的重算 | 现有队列在任务执行中再次入队是空操作，会丢通知；改为按状态对账（5.1） |

## 10. 验收断言

实现合入前逐条用测试或评测脚本证明；每条对应第 11 节的命令见该节「断言」列。

1. 同一输入算两次，关系与分组完全相同；打乱输入顺序、换进程哈希种子后仍相同。
2. 逐个画廊增量加入、原地更新、删除再加入之后，关系与一次全量重建相同；数据库取到的候选对与包里 `candidate_pairs` 相同。
3. 每一条可删判定，用压缩包清单独立重算，被判多余的画廊每一页都在保留者里；不成立的条数为 0。
4. 非可删级的关系不带 `redundant_gid`（表上有约束）；翻译版、无修版、重编码版只会落在版本级或更低。
5. 一本合集的两个互不相交的部分之间没有关系：它们只作为被合集包含的成员列在以合集为首的组里。
6. 被忽略的对在重算后不再出现；有新画廊加入时，已判过的对不重新出现，只出现涉及新画廊的对。
7. 同 GID 副本：截断、重编码、缺一页三种情形下不给删除建议；完全相同或被完全包含时给出，且保留者包含全部页面。
8. 系列重建后：手动加入的成员仍在；手动移除的成员不回到该系列；手动删除的自动系列不重建，撤销墓碑后重建；手动系列不变。
9. 作者（标签加标题解析）不同且无共同社团的两个画廊不因同名同原作连边；只有一方靠标题解析出作者时闸门同样生效。
10. 评测脚本对真实实现（安装的包加主仓服务）退出码为 0。
11. 标题引擎下忽略的组，切到内容引擎后对应的对不出现；内容引擎下忽略的对，切回标题引擎后成员都在其中的组是已忽略状态；
    任一引擎下恢复后，另一引擎下也是恢复的。
12. 条件不满足时改 `dedup_engine=content` 被拒，`blockers` 逐项对应 7.2；满足后可以切；切回 `title` 总是可以。
13. 删除复核：展示之后保留者被删、被截断、被替换成不包含被删者的文件，删除都被拒且文件未动；
    一次删多条时逐条给结果；同一 gid 既是保留者又是被删者的请求整体被拒；
    两个并发请求互指对方为保留者时恰好删掉一个。
14. 同一决定重复提交结果不变、`written` 为 0；相反决定覆盖。
15. 重算途中画廊被改或被删，最终没有指向不存在画廊的关系，且结果与全量重建相同。
16. 作者键超过 `AUTHOR_BLOCK_LIMIT` 时写入 `author_skipped`、状态接口可见、有日志；跨过上限前后结果都与全量重建相同。
17. 工作进程中途被杀再启动，接着算且不重算已完成的画廊；进度接口的数字随之变化；列表接口在计算期间不触发计算。
18. 主仓里没有阈值常量和关系规则的副本。
19. 迁移升级、降级、再升级和 `alembic check` 通过。

## 11. 实现拆分

底座（迁移、模型）已在分支上。下表各批改的文件互不重叠；唯一例外是接口快照
`backend/docs/openapi.json` 与 `backend/tests/contract/golden/`：改了路由的批次各自重新生成，合入冲突时由协调者重新生成。
测试栈同一时间只给一个批次跑门禁。

| 批 | 内容 | 改的文件 | 依赖 | 断言 |
|---|---|---|---|---|
| 0 | 五张表的迁移与模型（已完成） | `backend/alembic/versions/0047_dedup_content.py`、`backend/galleryvault/db/models.py`、`backend/tests/test_alembic_0047.py` | 无 | 4、19 |
| A | 包 0.3.0：第 12 节的全部函数与常量，由原型移植；属性测试 | `gallery-dedup` 仓：`gallery_dedup/content.py`（新）、`gallery_dedup/__init__.py`（只加导出）、`tests/test_content.py`（新）、`pyproject.toml`、`README.md` | 无 | 1、3、4、5、6、7 |
| F | 系列：作者闸门、重建按计划落库、移除表、墓碑表及其路由、版本并入（直接读 `duplicate_links`） | `backend/galleryvault/services/series.py`、`db/repositories/series.py`、`app/routers/series.py`、`tests/test_series_plan.py`（新）、`tests/test_series_author_gate.py`（新） | 0 | 8、9 |
| B | 指纹：读中央目录、缩略图哈希、标题键与作者键、5.2 全部步骤；依赖升到 `gallery-dedup>=0.3.0`；两个配置项的字段（只校验取值） | `backend/galleryvault/services/dedup/__init__.py`、`services/dedup/fingerprints.py`、`db/repositories/dedup_fingerprints.py`、`tests/test_dedup_fingerprints.py`（均新）、`backend/pyproject.toml`、`backend/requirements.txt`、`config.py`、`services/settings_service.py`、`app/schemas/__init__.py` | A | 16 |
| C | 关系：候选查询、5.3、云端收藏、清理；由关系和决定出组的读取函数 | `services/dedup/links.py`、`services/dedup/views.py`、`db/repositories/dedup_links.py`、`tests/test_dedup_links.py`、`tests/test_dedup_views.py`（均新） | A；合入在 B 之后 | 2、6、15、16 |
| E | 同 GID：扫描时先做包含判定；副本复核函数 | `services/duplicate_resolver.py`、`services/dedup/copies.py`（新）、`tests/test_duplicate_resolver.py`、`tests/test_dedup_copies.py`（新） | A；合入在 B 之后 | 7 |
| X | 删除复核与删除锁；删除路由 | `services/dedup/deletion.py`（新）、`services/deletion.py`、`app/routers/duplicates_delete.py`（新）、`app/routers/__init__.py` 与 `app/main.py`（只注册新路由）、`tests/test_dedup_deletion.py`（新） | A；合入在 B 之后 | 13 |
| W | 工作进程、进度、切换条件（改配置时的校验）、核对 | `services/dedup/worker.py`、`services/dedup/status.py`、`services/dedup/verify.py`（均新）、`app/lifespan.py`、`app/routers/settings.py`、`tests/test_dedup_worker.py`、`tests/test_dedup_status.py`（新） | B、C | 12、17 |
| D | 路由：8.2 到 8.6（8.5 除外）；7.3 的导入、双写、状态派生 | `app/routers/duplicates.py`、`app/routers/maintain/favorite_duplicates.py`、`services/duplicate_groups.py`、`services/duplicates.py`、`services/maintain/favorite_duplicates.py`、`db/repositories/duplicates.py`、`tests/test_duplicates_router.py`、`tests/test_dedup_decisions.py`（新）、`tests/test_dedup_engine_switch.py`（新） | C、E、W、X | 6、11、14 |
| G | 前端：8.8 | `frontend/src/api/duplicates.ts`、`api/series.ts`、`views/duplicates/`、`views/series/`、设置页、`locales/` | D、F、X | 界面流程 |
| H | 用评测脚本验收真实实现；检查主仓没有规则副本 | 不改主仓 | A 到 X 全部 | 1、2、3、10、18 |

可并行的波次：A 与 F → B、C、E、X（B 先合入）→ W → D → G 与 H。主仓各批的测试文件除表中列出的以外不改别人的测试。

验收命令（主仓的在测试容器 `/app` 下跑，包的在包仓库根目录跑；`::` 后是期望）：

| 批 | 命令 :: 期望 |
|---|---|
| 0 | `alembic upgrade head && alembic downgrade 0046_task_runs && alembic upgrade head && alembic check` :: 退出码 0（19） |
| 0 | `pytest -q -p no:cacheprovider tests/test_alembic_0047.py -rs` :: 4 passed，0 skipped，含非可删级不能带 `redundant_gid` 的约束（4、19） |
| A | `pytest -q tests/test_content.py` :: 全部通过，含：换顺序与哈希种子结果相同（1）、可删必被 `contains` 证实（3）、非可删不带 `redundant`（4）、两个不相交部分无关系（5）、`apply_decisions`（6）、`resolve_copies` 五种情形（7） |
| A | `python -c "import gallery_dedup as g; print(g.ALGO_VERSION, g.AUTHOR_BLOCK_LIMIT)"` :: `1 1000` |
| F | `pytest -q -p no:cacheprovider tests/test_series_plan.py tests/test_series_author_gate.py` :: 全部通过（8、9） |
| B | `pytest -q -p no:cacheprovider tests/test_dedup_fingerprints.py` :: 全部通过，含作者键超限写入 `author_skipped`、跨限后全员 `revision` 变化（16） |
| C | `pytest -q -p no:cacheprovider tests/test_dedup_links.py tests/test_dedup_views.py` :: 全部通过，含增量等于全量且候选对等于 `candidate_pairs`（2）、忽略后重算不再出现（6）、途中改删（15）、跨限前后等于全量（16） |
| E | `pytest -q -p no:cacheprovider tests/test_duplicate_resolver.py tests/test_dedup_copies.py` :: 全部通过（7） |
| X | `pytest -q -p no:cacheprovider tests/test_dedup_deletion.py` :: 全部通过，含过期展示、多条、互相依赖、并发（13） |
| W | `pytest -q -p no:cacheprovider tests/test_dedup_worker.py tests/test_dedup_status.py` :: 全部通过，含杀掉重启续跑、列表不触发计算（17）、`blockers` 逐项（12）、被跳过的作者键出现在状态里并有日志（16） |
| D | `pytest -q -p no:cacheprovider tests/test_duplicates_router.py tests/test_dedup_decisions.py tests/test_dedup_engine_switch.py tests/contract` :: 全部通过，含引擎往返（11）、重复提交（14）、新画廊只带来新的对（6） |
| G | 前端单测加查重、系列两条流程的定向 E2E :: 通过 |
| H | 评测分支（`ResidualBlood/gv-dedup-lab`，不合入）上 `python -m dedup_lab.evaluate --impl real` :: 退出码 0（1、2、3、10） |
| H | `grep -rnE "(LOOK_MATCH_BITS\|NEAR_RATIO\|MUTUAL_RATIO\|DENSE_[A-Z]+\|VISUAL_(STRONG\|WEAK)\|AUTHOR_BLOCK_LIMIT)\s*=" backend/galleryvault` :: 无输出（18） |
| 每批 | `ruff check galleryvault/ && lint-imports && alembic check` :: 退出码 0 |
| 合入前 | `pytest -q -n 2 -p no:cacheprovider --cov=galleryvault --cov-fail-under=45` :: 通过（协调者一批跑一次） |

包发版（PyPI）是对外可见动作，由负责人在 A 通过后做；发版前 B 到 X 用 A 分支的可编辑安装开发。

主仓服务对外的函数（评测脚本和各批之间靠这些名字对接，签名定了不改）：

```python
# services/dedup/fingerprints.py
async def refresh_fingerprints(session_factory, *, thumbs_root: Path, limit: int | None = None) -> int
async def store_fingerprint(session, gallery_id: int, evidence: FingerprintInput) -> bool   # 变了返回 True，并使 revision 加 1
@dataclass(frozen=True)
class FingerprintInput:        # 评测脚本用它直接灌入证据
    source_sig: str
    page_count: int
    page_keys: Sequence[int]
    keys_exact: bool
    looks: bytes
    looks_count: int
    title: str
    title_jpn: str | None
    authors: Collection[str]
    chain: int | None
    favorited: bool
    error: str | None = None

# services/dedup/links.py
async def recompute_pending(session_factory, *, limit: int | None = None) -> int       # 返回重算的画廊数
async def recompute_cloud(session_factory) -> int
async def mark_all_stale(session) -> int                                               # 全量重建

# services/dedup/views.py
async def load_links(session, *, scope: Literal["library", "favorites"]) -> list[gallery_dedup.Link]
    # library：两侧都是本地画廊；favorites：两侧都在收藏夹（含只在云端的）。不叠加决定
async def load_decisions(session) -> dict[tuple[int, int], str]
async def load_groups(session, *, scope, status: Literal["open", "dismissed"]) -> list[gallery_dedup.Group]

# services/dedup/copies.py、deletion.py
def read_page_keys(path: Path, storage_type: str) -> tuple[int, ...] | None             # 现读文件；读不出返回 None
async def delete_redundant(session_factory, items: Sequence[tuple[int, int]], *, remove_favorite: bool) -> list[DeleteResult]
```

## 12. `gallery-dedup` 包接口（0.3.0）

包保持零依赖、纯 Python。新模块 `gallery_dedup.content`，下列名字同时从 `gallery_dedup` 顶层导出；
现有的标题函数原样保留。主仓不得定义同名常量或重写其中任何判断。

常量（阈值的唯一归属，取值即评测时的取值）：

```python
ALGO_VERSION = 1            # 指纹格式或规则有不兼容变化时加 1；主仓据此判指纹过期
LOOK_GRID = (17, 16)        # 灰度图缩到的宽、高
LOOK_BITS = 256
LOOK_MATCH_BITS = 48        LOOK_MIN_POPCOUNT = 24
BAND_BITS = 16              BAND_MIN_POPCOUNT = 3      MIN_SHARED_BANDS = 2
EARLY_PAGES = 6             LOOK_MAX_OFFSET = 2
NEAR_RATIO = 0.9            MUTUAL_RATIO = 0.5
PARTIAL_RATIO = 0.2         PARTIAL_MIN_SHARED = 10    MIN_SHARED_PAGES = 3
VISUAL_STRONG = 4           VISUAL_WEAK = 1            DECISIVE_LOOKS = 4
DENSE_SAME = 0.5            DENSE_PART = 0.8           DENSE_DIFFERENT = 0.1
DENSE_MIN_USABLE = 4        DENSE_COMPLETE = 0.95      DENSE_MAX_PAGES = 600
AUTHOR_BLOCK_LIMIT = 1000   AUTHOR_KEYS_LIMIT = 64
DELETABLE, VERSION, REVIEW = "deletable", "version", "review"
DISTINCT, SAME = "distinct", "same"
```

数据类型：

```python
@dataclass(frozen=True)
class Item:
    gid: int
    title: str = ""
    title_jpn: str | None = None
    authors: frozenset[str] = frozenset()          # 作者键（小写），由调用方给
    pages: int = 0
    page_keys: tuple[int, ...] = ()                # 每页一个 page_key；exact_keys 为 False 时是页面大小；0 = 未知
    exact_keys: bool = False
    looks: tuple[tuple[int, int], ...] = ()        # 抽样页：(页号, 256 位哈希)
    all_looks: tuple[int, ...] | None = None       # 外观齐全时每页一个哈希，否则 None
    chain: int | None = None                       # 版本链分量的标识（分量内最小 gid），不在链上为 None
    favorited: bool = False

@dataclass(frozen=True, order=True)
class Link:
    a: int                                         # a < b
    b: int
    tier: str
    kind: str
    redundant: int | None = None                   # 仅 tier == DELETABLE
    inside: int | None = None                      # 仅单向的版本关系
    shared: int = 0
    a_in_b: float = 0.0
    b_in_a: float = 0.0
    looks_matched: int = 0
    coverage: float | None = None

@dataclass
class Group:
    tier: str
    kind: str
    key: str
    members: list[int]
    keeper: int | None = None                      # 可删组的保留者；单向包含组里较大的画廊
    redundant: list[int] = field(default_factory=list)
    parts: list[int] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)

class TitleTokens(NamedTuple):
    stored: tuple[str, ...]                        # 写进 gallery_fingerprints.title_keys
    lookup: tuple[str, ...]                        # 查询用：title_keys && lookup 即标题提名的候选
```

函数：

```python
def page_key(crc32: int, size: int) -> int
    # (crc32 << 32 | size & 0xFFFFFFFF) 折成有符号 64 位；(0, 0) 得 0，表示未知
def size_pair_keys(sizes: Sequence[int]) -> list[int]
    # 相邻两页大小的键，去重升序；任一为 0 的相邻对不出键
def look_hash(gray: bytes) -> int
    # gray：LOOK_GRID 尺寸的灰度像素，行优先，272 字节；长度不对抛 ValueError
def sampled_pages(page_count: int) -> list[int]
def band_keys(looks: Iterable[int]) -> list[int]
    # 抽样页哈希的分段键：段号 << 16 | 段值，只取置位数不少于 BAND_MIN_POPCOUNT 的段，去重升序
def title_tokens(title: str, title_jpn: str | None = None, gid: int | None = None) -> TitleTokens
    # stored：主核加前缀 "p:"、备选核加前缀 "a:"；lookup 保证「至少一方是主核」才匹配
def make_item(*, gid: int, title: str = "", title_jpn: str | None = None,
              authors: Collection[str] = (), page_count: int = 0,
              page_keys: Sequence[int] = (), exact_keys: bool = False,
              looks: bytes = b"", looks_count: int = 0,
              chain: int | None = None, favorited: bool = False) -> Item
    # looks 是每页 32 字节的拼接；按 DENSE_COMPLETE、DENSE_MAX_PAGES 决定 all_looks，按 sampled_pages 取抽样页
def relate(a: Item, b: Item, *, skipped_authors: Collection[str] = (),
           cache: dict[int, Counter[int]] | None = None) -> Link | None
    # 3.1 的全部规则，含标题提名、同作者提名及其粗筛；结果只取决于 a、b 和 skipped_authors
def candidate_pairs(items: Iterable[Item], *, skipped_authors: Collection[str] = ()) -> set[tuple[int, int]]
    # 3.7 六个来源的并集，内存版参考实现
def contains(keeper_keys: Sequence[int], other_keys: Sequence[int]) -> bool
    # 两边都非空、都没有 0，且 other 的每个键（按重数）都在 keeper 里
def build_groups(links: Iterable[Link]) -> list[Group]
def apply_decisions(links: Iterable[Link], decisions: Mapping[tuple[int, int], str]) -> list[Link]
    # distinct 的对去掉；same 的对没有关系时补一条 VERSION、kind="manual"
def find_duplicates(items: Iterable[Item], decisions: Mapping[tuple[int, int], str] | None = None, *,
                    skipped_authors: Collection[str] = ()) -> tuple[list[Link], list[Group]]
    # 内存里的全量版本：candidate_pairs → relate → apply_decisions → build_groups；供测试和评测对照
def resolve_copies(copies: Sequence[Sequence[int]]) -> tuple[int | None, list[int]]
    # 同 GID：返回保留者下标和可删下标；没有包含全部副本的那一份时返回 (None, [])
```

`relate`、`contains`、`resolve_copies` 判「包含」用的是同一段代码。全部函数对同样的输入给出同样的输出，
不依赖输入顺序和进程哈希种子。

## 13. 删除前复核

展示行是过去某一刻的计算结果，可能已经过期。用户点删除时，服务端只按**此刻的文件**判断，
`duplicate_links` 和请求里带来的任何展示信息都不作依据，只用来知道用户想删哪个、想留哪个。

### 13.1 单条：删 V 留 K

1. V、K 都是库里未回收的画廊，文件都在（否则 `gallery_missing` / `keeper_missing`）。
2. 现读 K 的文件：压缩包打开并整包校验（`ZipFile.testzip()`，流式，等于把 K 完整读一遍），
   得到每页的页面键；文件夹逐个文件读出算 CRC。打不开或校验失败 → `keeper_unreadable`。
3. 现读 V 的页面键（压缩包读中央目录即可；文件夹读文件）。读不出 → `gallery_unreadable`。
4. `gallery_dedup.contains(K 的键, V 的键)` 不成立 → `not_contained`。
5. 以上都通过才调用现有的 `delete_galleries_local` 删 V（`delete_files=True`），删除结果按现有语义返回。

不读数据库里存的指纹：指纹也可能过期。复核不可跳过，跨 GID 删除没有「强制」选项。

### 13.2 多条一起删

- 请求先做形式检查，不通过整个请求 422、什么都不删：同一个 gid 出现两次；`gid == keeper_gid`；
  **同一个 gid 既是某条的被删者又是某条的保留者**。
- 形式通过后逐条复核、逐条删除、逐条给结果；一条被拒不影响其他条。
- 同一个保留者只读一次、校验一次，结果在本次请求内复用。

### 13.3 保留者互相依赖

- 字节完全相同的 A、B：「删 A 留 B」和「删 B 留 A」各自都能通过复核。放在同一个请求里，被 13.2 的形式检查整体拒绝。
- 链式（A ⊂ B ⊂ C，请求「删 A 留 B、删 B 留 C」）同样被拒：B 既是保留者又是被删者。
  界面给出的可删组保留者已经是最大的那一个（3.3），正常操作发出的是「删 A 留 C、删 B 留 C」。

### 13.4 并发与同 GID 副本

- 所有删本地文件的入口共用一把 PostgreSQL 会话级咨询锁（键固定，`services/deletion.py::local_delete_lock`）：
  查重删除从复核开始到删完一直持有；现有的 `delete_galleries_local` 在入口取同一把锁（查重删除在锁内调用它时不再取）；
  同 GID 副本的 `resolve` 同样在锁内复核和删除。
- 因此两个请求「删 A 留 B」「删 B 留 A」并发时，后拿到锁的那个在第 1 步发现 B（或 A）已经不在，`keeper_missing`，恰好删掉一个。
  普通删除与查重删除并发时也不会出现「复核通过之后保留者被别的请求删掉」。
- 等锁超过 `DEDUP_DELETE_LOCK_TIMEOUT_S` 返回 409 `delete_busy`，不排长队。
- 同 GID 副本（`POST /api/scan/duplicates/{gid}/resolve`，`delete_others=true`）：现读用户选定保留的那份和其余各份的页面键；
  保留的那份读不出 → 409 `keeper_unreadable`，没有例外；其余某份不被包含 → 409 `not_contained`，列出每份缺的页数，什么都不删。
  用户看到缺页数后带 `confirm_not_contained=true` 重发，才按用户的选择删。保留这个出口的理由：
  同一 gid 的两份副本内容不同（重编码）时，用户需要一个删掉其中一份的办法；跨 GID 没有这个需要。
- `remove_favorite=true` 时顺序为：复核 → 云端移除 → 云端确认成功的才删本地；整个过程在锁内。
