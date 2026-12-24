# 查重与系列：规则、数据模型、接口与验收

> 状态：规格已定，表已建（迁移 `0048_dedup_content`），其余未实现。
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
| 页面大小 | `gallery_pages.manifest.size`；有 CRC 的一方取页面键的低 32 位（`page_sizes`） | 一方或双方没有 CRC 时的弱证据：要求相邻两页大小同时相等，且只进「待确认」 |
| 页面外观 | 已缓存的页面缩略图的 256 位梯度哈希 | 汉明距离不超过 `LOOK_MATCH_BITS` 视为同一页；接近全黑全白的页（`LOOK_MIN_POPCOUNT`）不参与 |
| 版本链 | `gallery_metadata.parent_gid` | E 站声明的新旧版本 |
| 标题 | 包里现有的标题归一化 | 只提名 |
| 作者 | 作者标签加标题里解析出的作者（3.6 的同一份定义） | 只提名 |

外观哈希的算法固定为：缩略图转灰度，用 Pillow `LANCZOS` 缩到 `LOOK_GRID`（17×16），
每行相邻两个像素左亮于右记 1，共 256 位，高位在前。缩放在主仓做，取位在包里做（`look_hash`）。

外观比对分两步：抽样页（前 `EARLY_PAGES` 页加中间三页，`sampled_pages`）用来找候选和粗筛；
被提名的一对再用全部页面按阅读顺序比对（最长递增匹配），得到两个覆盖率：占较小画廊的比例和占较大画廊的比例。
全页比对要求双方都「外观齐全」：已取到外观的页数（`looks_count`）不低于页数的 `DENSE_COMPLETE`，且页数不超过 `DENSE_MAX_PAGES`。

## 3. 规则

### 3.1 一对画廊的关系

`gallery_dedup.relate(a, b)` 是只依赖这两个画廊自身数据的纯函数，按下表自上而下取第一条成立的：

| 条件 | 级别 | 类型 `kind` | 含义 |
|---|---|---|---|
| 双方都有 CRC，共有页不少于 `MIN_SHARED_PAGES`，页面集合完全相同 | 可删 | `identical` | 字节完全相同 |
| 双方都有 CRC，共有页不少于 `MIN_SHARED_PAGES`，一方每一页都在另一方里 | 可删 | `contained` | 被完全包含，被包含方多余 |
| CRC 重合达 `NEAR_RATIO`，且占较大一方达 `MUTUAL_RATIO` | 版本 | `near` | 同一作品，个别页不同 |
| CRC 重合达 `NEAR_RATIO`，但只占较大一方的小部分 | 版本（单向） | `near_part` | 较小者基本在较大者里 |
| 全页比对：占较大一方达 `DENSE_SAME` | 版本 | `visual_dense` | 同一作品的不同版本（翻译、无修、重扫、重编码） |
| 全页比对：占较小一方达 `DENSE_PART` | 版本（单向） | `part_look` | 单话在单行本里、图集在合集里，但不是同一份文件 |
| 版本链相同 | 版本 | `chain` | E 站声明的版本 |
| 不能做全页比对时，抽样页相像达 `VISUAL_STRONG` | 版本 / 单向 | `visual` / `visual_part` | 较大一方的页数超过较小一方的两倍时按单向处理；恰好两倍记双向 |
| 页面大小重合达 `NEAR_RATIO`（至少一方没有 CRC），外观没有证实 | 待确认 | `size_match` | 双方都有 CRC 时不看大小 |
| CRC 部分重合（至少 `PARTIAL_MIN_SHARED` 页且达 `PARTIAL_RATIO`），或页面键不齐全而重合达 `NEAR_RATIO` | 待确认 | `partial` | 见下文「页面键齐全」 |
| 全页比对介于 `DENSE_DIFFERENT` 与上面两条之间 | 待确认 | `partial_look` | |
| 标题提名，内容无法比较 | 待确认 | `title` | 例如只在云端收藏夹里的条目 |
| 其余，包括标题或作者提名但比过内容、确认不同 | 不提示 | | |

表的顺序就是判定顺序。版本链先于抽样页外观：同一条链上、抽样页也相像的一对记为 `chain`（双向），
不因页数相差一倍而记成单向的 `visual_part`。
`MIN_SHARED_PAGES` 的下限对 `identical`、`contained`、`near`、`near_part`、`size_match` 都生效：共有数不到这个下限的一对
不出这些类型，哪怕一方被另一方完全包含，也不进可删级。走大小比较时共有数数的是相邻大小对（4.1），所以 `size_match` 至少要 4 页。
这个下限只在 `relate` 里，`contains` 和 `resolve_copies` 没有，删除复核（第 13 节）与同 GID 副本（3.4）照常按字节判断。
页面键齐全：`identical`、`contained`、`near`、`near_part` 还要求双方的页面键个数等于页数、没有未知页（键为 0）。
有一页没有证据，就不能说「每一页都在另一方里」。不齐全的一对不出这四种，字节证据最多给到待确认的 `partial`：
重合达 `NEAR_RATIO` 时，共有页不足 `PARTIAL_MIN_SHARED` 也记 `partial`。表里靠外观和版本链的各行不受影响，照常判定。
全页比对要求双方可用的页（不是近乎全黑全白的）都不少于 `DENSE_MIN_USABLE`，任一方不够就当作不能做全页比对。
只有全页比对能推翻抽样页的结论：开头几页相同、之后不同的两个画廊不是版本。
用户写的 `same` 决定在展示时表现为版本级、类型 `manual`（6.1），不由 `relate` 产生。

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
没有这样的副本就不给删除建议，交给用户。几份完全相同时，保留者是传入顺序里的第一份，
所以调用方把 `duplicate_policy` 选出的胜者放在最前、其余按路径排序再传入，结果才稳定，建议保留的也正是入库的那一份。

内容判断只管**删除建议**（`suggestion`，8.6），不管入库。扫描时用哪一份入库仍由现有的 `duplicate_policy` 选出，
两个引擎下都一样：现有扫描从不删副本，策略只决定用哪一份；判不出包含关系就改按 `manual` 的话，
同一 gid 的两份副本都是新扫到的时候会一份都不入库，画廊从图库里消失。

建议在扫描时算出，随组落库（`duplicate_groups.payload.suggestion`）：ZIP/CBZ 副本读中央目录，
其他形态的副本不读文件，记 `no_checksums`。算建议不看 `dedup_engine`，接口只在内容引擎下返回它。
用户手动删除副本时的复核见 13.4。

### 3.5 收藏夹重复

与跨 GID 重复用同一份关系，只取双方都在收藏夹里的对。只在云端收藏、本地没有文件的条目没有内容可比，
标题提名时列为「待确认」。不再单独维护一套收藏夹分组算法。

### 3.6 系列

在现有打分（`calculate_series_score`）上加三条：

1. 作者闸门：一个画廊的「作者」是它的作者标签加上从标题解析出的作者（`GalleryFeatures.artists`，小写）。
   两个画廊都有作者、没有相同作者、也没有相同社团标签，算作者冲突。只看标签不够：
   库里有作者标签的画廊 10,854 个，加上标题解析后有作者的 16,772 个。
   冲突按整簇判定，不只看一条边的两端：打分成立的边逐条并入，合并两个簇之前，两边已有的成员里只要有一对作者冲突，
   这条边就不并（计入 `blocked_by_author`）。只看边的两端的话，一个没有作者的画廊会把两个不同作者的簇搭到一起。
   并入的顺序：两端都有作者的边在前，一端没有作者的其次，两端都没有作者的最后；同一类里分数高的在前，再按画廊顺序。
   所以没有作者的画廊归到和它证据最强的那一侧。
   手动加入自动系列的成员不参与聚类：不打分、不连边、不参与起名，只留在它所在的系列里（6.2）。
2. 版本随作品：查重得到的双向版本关系可以把一个落单的画廊带进它另一个版本所在的系列；
   版本关系不合并两个系列，两个互为版本的落单画廊也不构成系列。`duplicate_links` 里有数据就生效，与 `dedup_engine` 无关。
   算数的是版本级的双向关系和字节完全相同的可删关系（`identical`）；单向关系、被包含（`contained`）、待确认不算。
   用户判过 `distinct` 的对不用来带入：`distinct` 也表示「都保留、各自独立」。
   用户写的 `same` 决定不在 `duplicate_links` 里，也不用来带入。带入时不再过作者闸门。
3. 人工决定是输入：见 6.2。

聚类按排序后的键遍历，系列以最小成员标识，结果与输入顺序无关。
作者的取法在主仓只有一份（`services/series.py` 的 `gallery_authors`），查重的作者键（3.7）用同一个函数。

### 3.7 候选来源

`relate` 对任意一对都能给出结果，但不能两两全算；下面六个来源决定哪些对送去算。
每个来源都是对称的（a 找得到 b，b 就找得到 a），所以先算谁结果都一样。
包里的 `candidate_pairs(items)` 是这张表的内存版参考实现，主仓用数据库实现同一张表（5.3）。

| 来源 | 条件 | 进入 `relate` 后还要过的门 |
|---|---|---|
| 页面字节 | 双方都有 CRC，至少共有一个页面键 | 无 |
| 页面大小 | 至少一方没有 CRC，且至少共有一个「相邻两页大小」键（`size_pair_keys(page_sizes(…))`）。双方都有 CRC 的对不走这个来源 | 无 |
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

五张新表，另给现有的 `series_cloud_items` 加一列，由迁移 `0048_dedup_content` 一次完成。后续批次不再加迁移；要改列先改本节。

**有效本地画廊** = `galleries` 里有 gid、`expunged=false` 且 `trashed=false` 的行；下文都用这个定义。
扫描发现文件不见了置的是 `expunged`，移进回收站置的是 `trashed`，两者都不参与查重。

`gallery_fingerprints`：每个有效本地画廊一行，只由查重工作进程写。画廊不再有效时工作进程删掉它的指纹行（5.2），
所以「有指纹行」就是「上一轮对账时有效」。

| 列 | 类型 | 含义 |
|---|---|---|
| `gallery_id` | bigint，主键，外键 `galleries.id`（级联删除） | |
| `algo` | smallint | 计算时包的 `ALGO_VERSION`；与当前不等即过期 |
| `source_sig` | varchar(64) | 计算时的 `galleries.storage_signature`；不等即文件变了 |
| `meta_sig` | varchar(32) | 文件之外的输入的摘要：标题、作者键、是否收藏、版本链分量 |
| `page_count` | int | |
| `page_keys` | bigint[] | 每页一个 `page_key(crc32, size)`（折成有符号 64 位）；没有 CRC 时放页面大小；0 表示未知。`keys_exact=false` 的行里，取过外观、以前读到过 CRC 而大小没变的页，高 32 位留着那次的 CRC（低 32 位仍是大小），只供 5.2 判断这一页换没换。读这种行一律经 `item_evidence`（`services/dedup/fingerprints.py`）转成页面大小，不直接拿去比 |
| `keys_exact` | bool | `page_keys` 是否来自 CRC |
| `size_pairs` | bigint[] | 相邻两页大小的键（`size_pair_keys(page_sizes(page_keys))`），所有画廊都填：没有 CRC 的画廊靠它找到有 CRC 的，反过来也一样（3.7） |
| `looks` | bytea | 每页 32 字节，按阅读顺序。没采用外观的页填 0；采用了而哈希恰好为 0 的纯色页记 1，以便和「没有」分开 |
| `looks_count` | int | 已取到外观的页数：有可用缩略图的页，含哈希恰好为 0 的纯色页 |
| `band_keys` | int[] | 抽样页哈希的分段键（`band_keys`） |
| `title_keys` | text[] | 标题键（`title_tokens().stored`） |
| `author_keys` | text[] | 作者键，至多 `AUTHOR_KEYS_LIMIT` 个 |
| `author_skipped` | text[] | `author_keys` 里因超过 `AUTHOR_BLOCK_LIMIT` 而不参与提名的键 |
| `revision` | bigint，默认 1 | 关系所依赖的任何内容变化时加 1 |
| `links_revision` | bigint，可空 | 上次算关系时的 `revision`；与 `revision` 不等即关系过期 |
| `error` | varchar(32)，可空 | 取不到证据的原因：`missing`、`unreadable`、`unscanned`（磁盘上的页面和上次扫描记下的对不上）、`no_pages`；前三种定时重试（5.2） |
| `updated_at` | timestamptz | 上次检查这个画廊证据的时刻，不论结果变没变；出错重试拿它比。只由写指纹的代码显式写，模型上不设自动更新：否则只改 `links_revision` 也会刷新它 |
| `looks_checked_at` | timestamptz，可空 | 上次把缩略图目录完整看过一遍的时刻；有没有新缩略图拿它比。目录列不出来的那次不更新；文件换了而目录又列不出来时置空 |

索引：`page_keys`、`size_pairs`、`band_keys`、`title_keys`、`author_keys` 各一个 GIN（数组重叠 `&&` 找候选）。
不在进程内存里维护倒排：内存倒排在这个规模上要占数 GB。

`revision`、`links_revision` 上不建索引，表的 `fillfactor` 设 70。这两列每次重算都要更新，一旦被索引引用，
更新就不能走堆内更新（HOT），每次都要给五个 GIN 索引补条目。实测 2000 行各更新两次：有引用这两列的部分索引时堆内更新 0 次；
去掉它并留出页内空间后，按一个画廊一个事务更新，4000 次全部是堆内更新。待算队列靠顺序扫描取（1.8 万行）。

`duplicate_links`：一对 gid 上次算出的关系，重算时按 gid 整批替换。以 gid 为键，不设外键（一侧可以是只在云端的收藏）。

| 列 | 类型 | 含义 |
|---|---|---|
| `gid_a`、`gid_b` | bigint，联合主键，`gid_a < gid_b` | |
| `tier` | varchar(16)，`deletable` / `version` / `review` | |
| `kind` | varchar(16) | 3.1 表里的类型 |
| `redundant_gid` | bigint，可空 | 多余的一方；只有 `tier='deletable'` 时可非空，且必须是这一对之一 |
| `inside_gid` | bigint，可空 | 被包含的一方；只有 `tier='version'` 时可非空，且必须是这一对之一 |
| `shared`、`looks_matched` | int | 共有页数、抽样页相像数。走大小比较的关系（`size_match`）里 `shared` 数的是去重后的相邻大小对，不是页 |
| `a_in_b`、`b_in_a` | real | 字节重合占各自的比例；走大小比较时是共有的相邻大小对占各自相邻大小对的比例 |
| `coverage` | real，可空 | 全页比对占较小一方的比例 |
| `computed_at` | timestamptz | |

`duplicate_decisions`：用户对一对 gid 的决定，「已忽略」的唯一记录（第 6、7 节）。重算从不写它。

| 列 | 类型 | 含义 |
|---|---|---|
| `gid_a`、`gid_b` | bigint，联合主键，`gid_a < gid_b` | |
| `verdict` | varchar(16)，`distinct` / `same` | 不是重复（或都保留）/ 按同一作品处理 |
| `source` | varchar(16)，`user` / `migrated` | `migrated`：由旧的忽略组导入 |
| `decided_at` | timestamptz | |

`series_item_removals`（`series_id`（级联外键）、`gid` 联合主键；`removed_at`）：从某个系列里手动移除的成员。
以 gid 为键，不设画廊外键：版本更新、删除后重新下载都会换一行画廊，记录不能跟着丢。

`series_tombstones`（`id`；`match_key`；`member_gids bigint[]`；`deleted_at`）：手动删除的自动系列，
记删除时全部成员（本地的和只在云端的）与手动移除过的成员的 gid，不设外键。行数很少，重建时整表读入，不建索引。

`series_cloud_items.source`（varchar(16)，默认 `auto`）：对现有表的唯一改动。`manual` = 手动加入的云端成员，重建不清（6.2）。
迁移时已有的行一律记为 `manual`（4.2）。

体量实测：指纹表 50 MB，三个内容索引合计 325 MB（全部画廊都填大小相邻对时的数字，与上表一致）。

### 4.2 迁移

`0048_dedup_content`（接在线上的 `0047_update_confirmed_at` 之后）建五张表、加一列，降级即删列删表。对现有数据只写这一列：迁移时已有的 `series_cloud_items` 行
全部记为 `manual`，之后新写的行默认 `auto`；其余现有数据不读不改。

全记 `manual` 的原因：旧数据分不出哪些云端成员是用户手动加的，而重建会清掉 `auto` 行，按默认值填的话，
以前手动加的云端成员会在首次重建时丢失。全记成手动是超集，只在迁移时跑一次（实测现有 10 行，首次重建后全部留在原系列）。
代价有两条：

- 这些行不再被重建自动清掉，当初是自动算出来的也一样，要去掉只能手动移除。
- 全由云端成员组成的自动系列从此只有手动成员、没有自动成员：聚类靠自动成员的重叠找系列，对不上它，
  只能按 `match_key` 找回（6.2）。聚类的键和它相同时照常接收新成员；键变了（多出一话后键跟着变是常事）就接不上，
  新成员不到两个时哪个系列都不进，两个以上另成一个系列。现有 1 个。

旧的忽略组导入成对级决定由应用做（7.3），不放在迁移里：导入必须与「忽略时双写」的代码同时生效，否则两者之间做的忽略会漏。

## 5. 计算

### 5.1 查重工作进程

指纹和关系只有一个写入者：后端启动的一个子进程 `python -m galleryvault.services.dedup.worker`。
它不靠事件队列，而是每一轮对比「现在的库」和「上次算的」：漏掉的通知、重启、崩溃都不会留下永久的过期数据。

每一轮按顺序做（每一步内部按 `gallery_id` 升序，一个画廊一个事务）：

0. 补导旧的忽略组（7.3）。
1. 刷新指纹（5.2），含删掉不再有效的画廊的指纹行。
2. 重算关系（5.3）：`links_revision IS DISTINCT FROM revision` 的指纹行。
3. 云端收藏：「只在云端的收藏」指在收藏夹里、没有有效本地画廊、也没有指纹行的 gid。
   刚进回收站、指纹行还没被 5.2 删掉的画廊还不算：它的关系在那之前归第 2 步管，并随指纹行一起删掉，
   之后才由这一步接管。本步开始时算出它们的摘要
   （每个 gid 连同标题和版本链分量），与 `app_config['dedup_cloud_sig']` 不同就逐个重算这些 gid 的关系
   （候选来源只有标题和版本链）。全部算完才把摘要写回，而且只在该键仍是本步开始时读到的值时写：
   中途被清空的不覆盖，下一轮重跑。
4. 清理：删掉任一侧既没有指纹行、也不是只在云端的收藏的关系。
5. 补文件夹画廊的页面字节：`keys_exact=false`、存储形态是文件夹、不在出错等待期内（5.2）的画廊，
   每轮从队列里取至多 `DEDUP_FOLDER_BATCH` 个（`fill_folder_checksums`），读文件算 CRC。读不了的记 `error='unreadable'`，
   它因此退出队列直到重试间隔过去，排在后面的画廊轮得到；不需要另记游标。
   文件夹画廊出错后的重试只走这条队列（5.2 的重试条件不含文件夹），读原图的量因此始终受这个上限约束。

`dedup_cloud_sig` 被清空就表示「云端这一步要重跑」，有两个来源：第 2 步每个写关系的事务顺带清空它
（本地关系变了，云端条目要跟着重算；进程在第 2、3 步之间被杀也不会漏掉，因为清空和写关系在同一个事务里）；
收藏夹页面的扫描按钮由主进程清空它（8.6）。摘要里带版本链分量，是因为云端条目的 `parent_gid` 晚到时，
它的 gid 和标题都没变，库内已有的链的分量标识也没变，只有它自己的分量从无变成有。

没有事做时每 `DEDUP_WORKER_POLL_SECONDS` 秒查一次，这一次只跑一条探测语句，不逐个比画廊。探测给出四样东西：
库内输入的摘要（有效画廊的 gid、存储形态、路径、签名、标题，作者标签，收藏条目的 gid、收藏夹和标题，版本链）、
有没有到了重试时间的出错画廊（不含文件夹）、有没有待算的关系、云端摘要是否为空。
第 1 步（把全库和指纹逐个对比）只在下面的情况做：输入摘要与上次不同；距上次全量对比已过
`DEDUP_WORKER_FULL_CHECK_SECONDS = 3600` 秒（缩略图和文件不在库里，靠这次兜底，新缩略图最迟一小时后被看到）；
有出错画廊到了重试时间；上一轮还有指纹没算完。第 3、4 步在同一个函数里（`recompute_cloud`），
做过第 1 步、第 2 步算了东西或云端摘要为空时执行。第 0 步每一轮都做。

一轮什么都没算成而还有东西待算（比如某个画廊一直失败）时不立刻重来：按 1、2、4…分钟退避，上限 1 小时，
这次运行记为 `failed`，原因写待算的指纹数和关系数；输入摘要一变就取消退避。

`dedup_worker_enabled=false` 时子进程不启动（默认）。同一个库只允许一个工作进程：它另开一条空闲连接持有一把会话级咨询锁，
拿不到锁的进程直接退出；这条连接断了进程也退出，由后端重启。后端进程不在了子进程自己退出。
工作进程的每次提交前先在锁连接上查一次（`_require_lock_on_commit`），查不通就不提交、立即退出，一轮进行中也一样。
单个画廊失败后先查一次数据库（`raise_if_database_lost`），连不上就整轮停下，不逐个画廊记错。
运行参数放在主仓 `services/dedup/worker.py`（它们不是判定规则）：`DEDUP_WORKER_POLL_SECONDS = 60`、`DEDUP_FOLDER_BATCH = 20`，
其余见 5.5。

### 5.2 刷新指纹

先对账有效性：指纹行对应的画廊不再有效（进了回收站、被标成 `expunged`）时，同一事务里删掉这一行和这个 gid 的全部关系。
画廊恢复后没有指纹行，按新画廊从头算。这样不需要「关系被清过」之类的状态位：候选查询只看指纹行，
不读画廊此刻是否有效；两轮之间进出一次回收站的画廊，指纹行和关系都没被动过，本来就是对的。

然后对每个有效本地画廊，下列任一成立就重算它的指纹：

- 没有指纹行；
- `algo` 不等于 `ALGO_VERSION`；
- `source_sig` 不等于 `galleries.storage_signature`；
- `meta_sig` 不等于现算的值；
- `error` 是 `missing`、`unreadable` 或 `unscanned`，`updated_at` 早于 `DEDUP_ERROR_RETRY_SECONDS = 3600` 秒之前，且不是文件夹画廊
  （挂载盘暂时不可用时记下的错，文件恢复后签名并没有变，要靠重试才能恢复；文件夹的重试归 5.1 第 5 步的队列）；
- 还有页面没有外观（`looks_count < page_count`），且缩略图目录里有非空 `.jpg` 的修改时间不早于 `looks_checked_at`（有新生成的缩略图）。

重算的步骤：

1. 页面键：压缩包读中央目录；其他形态先填页面大小（`keys_exact=false`），文件夹留给 5.1 第 5 步。打不开记 `error`。
   中央目录里 CRC 为 0 的条目按未知处理；整个压缩包一个 CRC 都没有时按没有 CRC 的画廊处理（填大小）。
   读 CRC 之前先核对：磁盘上的页面（名字和个数）必须正是上次扫描记下的那些，对不上记 `error='unscanned'`、只填大小，
   等扫描跟上之后重试。校验值只有在正好覆盖这个画廊的页面时才能代表它。
   `source_sig` 和 `algo` 都没变的文件夹画廊保留已经算好的 CRC 键，不退回成大小：
   否则多一张缩略图、改一下收藏都会让可删关系暂时消失，原图要再读一遍。
   `size_pairs` 由页面键算出（`size_pair_keys(page_sizes(page_keys))`）。
2. 外观：对每一页，缩略图缓存里有它的非空 `.jpg` 就算哈希并计入 `looks_count`，没有就留 0。
   `.failed` 标记和 0 字节文件不算缩略图。不为查重生成缩略图，不读原图。
   文件换了而页数没变时缩略图缓存不会跟着重做，所以哪些缩略图可以采用要逐页判断：
   - 首次计算（没有指纹行）：没有旧记录可比，采用现有的全部缩略图。
   - 之后先看这一页能不能证明没换：它上次取外观时的 CRC 还记着（4.1），这次也读到了 CRC，两者相同、大小也对得上，
     就是没换：已有的外观沿用，还没有外观的直接采用现有的缩略图，不论新旧。CRC 不同就是换了。
     这次读不到 CRC（文件夹还没补算）时证明不了：`source_sig` 和页数都没变的，已有外观沿用；变了的不沿用。
   - 不能沿用的页重新取缩略图，但只采用够新的：`source_sig`、页数都没变且没被证明换过的页，
     要求缩略图的修改时间不早于 `looks_checked_at`（更早的缩略图上次都看过，当时没被采用的就是对不上当前文件的旧图）；
     其余的页要求不早于这一页现在的内容最早可能出现的时刻——压缩包取文件的修改时间，
     文件夹取页面文件和它所在目录的修改时间里较晚的那个（删掉前面的页之后，后面各页的页号前移，文件本身却没被写过）。
     被 CRC 证明换过的页还要不早于 `looks_checked_at`（`_read_looks`）：换进来的文件修改时间可以比旧缩略图早
     （移动、保留时间的复制），而上次检查时已经在的缩略图不会来自新内容。
     不够新的留 0、不计入 `looks_count`。
   - `algo` 变了：可以沿用的页不沿用旧哈希，拿现有缩略图重算。

   文件夹画廊只换了签名（冷归档成文件夹之后的下一次扫描会改写签名，内容一个字节没变）时，这一步只有页面大小，
   证明不了没换，各页按「不早于文件和目录修改时间」重新采用缩略图：文件没被改写过的页当场重新取到；
   文件被改写过而内容没变的页（冷还原）先丢掉外观，等 5.1 第 5 步补出 CRC，凭留在高 32 位的旧 CRC 认出没换，
   再把现有缩略图采用回来。
   不对所有页都要求「缩略图比文件新」：归档转存、重新打包会让文件得到新的修改时间而内容没变，CRC 相同就直接沿用。
3. 标题键、作者键、版本链分量、是否收藏，现算。`meta_sig` 是它们的摘要。
4. 作者键超限：全库按键计数，超过 `AUTHOR_BLOCK_LIMIT` 的键集合为 S；每个画廊的 `author_skipped` 应等于 `author_keys ∩ S`，
   不等的更新。
5. 写入时，只要 `algo`、`page_count`、`page_keys`、`keys_exact`、`size_pairs`、`looks`、`looks_count`、`band_keys`、`title_keys`、
   `author_keys`、`author_skipped`、`meta_sig` 任一变化，`revision` 加 1。`algo` 在清单里：只改判定规则、指纹各字段的值都不变时，
   关系也必须重算。`page_count`、`looks_count` 在清单里：外观齐不齐全由这两个数决定，`looks` 没变它们也可能变，
   全页比对能不能做跟着变。`updated_at` 每次都写成本次开始检查的时刻；例外是带着可重试错误的文件夹画廊在这一步被重算时，
   错误和 `updated_at` 都保持不变：它的原图只由 5.1 第 5 步读，也只有那次读能清掉错误，重试时间不能被这一步推后。

`algo` 没变、`source_sig` 没变、`error` 为空、每一页都有外观（`looks_count >= page_count`，比 `DENSE_COMPLETE` 严），
四条都成立时才跳过第 1、2 步，只做便宜的第 3、4 步。
出错重试和 `ALGO_VERSION` 升级必须重读文件：否则读不了的画廊在文件恢复后 `error` 永远不清（缩略图在另一处，外观可以是齐全的），
旧格式的页面键和外观会原样留下却被标成新的 `algo`。
还有页面没有外观的画廊每次重写指纹行都重读缩略图目录并记下 `looks_checked_at`，
所以 `looks_checked_at` 之前生成的缩略图一定已经看过，触发条件里的最后一条不会漏、也不会反复触发。
不用 `updated_at` 记这件事：缩略图目录列不出来的那一次也会写 `updated_at`，那之前的缩略图其实没看过。
出错重试用固定间隔，不记重试次数：读不了的画廊每小时各试一次，开销是一次打开文件。
每轮判断「谁过期了」用聚合查询对全库一次求出，不逐个画廊查；空转一轮的开销在 W 批验收时实测并写进提交说明。
`refresh_fingerprints` 的 `limit` 只数重算成功的画廊，出错被跳过的不占名额。

已知的限度，不修：文件夹画廊换成等字节数的新页、或换成大小不同但修改时间更早的内容时，外观证据可能缺失或沿用旧的。
只影响版本级和待确认，不影响可删。

### 5.3 重算一个 gid 的关系

1. 读它的指纹，记下 `revision` 为 r。
2. 按 3.7 的六个来源从 `gallery_fingerprints` 取候选，读候选的指纹，拼成 `Item`（`make_item`）。
3. 对每个候选调用 `relate(a, b, skipped_authors=S)`。
4. 一个事务里：删掉这个 gid 与其他有指纹行的 gid 之间的全部关系，插入新算出的；`links_revision` 置为 r；
   清空 `app_config['dedup_cloud_sig']`（5.1）。它与只在云端的收藏之间的关系归 5.1 第 3 步管，这里不动。
5. 若此刻 `revision` 已不等于 r，这一行仍然过期，下一轮再算。

只在云端的收藏没有指纹行，它的 `Item` 只有标题、版本链和「已收藏」。5.1 第 3 步对每个这样的 gid 整批替换它的全部关系
（对端可以是本地画廊，经 `title_keys` 找到，也可以是另一个云端收藏）。本地画廊一有重算，这一步就跟着跑，所以两类关系不会互相落后。
全量重建就是把所有行的 `revision` 加 1；它与增量走同一段代码，所以结果相同。
规则升级（`ALGO_VERSION` 加 1）经 5.2 第 5 步得到同样的效果。

### 5.4 计算过程中数据变了

| 情形 | 处理 |
|---|---|
| 正在算的画廊文件或元数据变了 | 下一轮 5.2 发现摘要不同，`revision` 加 1，重算；5.3 第 5 步保证不会把旧结果标成最新 |
| 候选的另一方变了 | 另一方自己会被重算，重算整批替换它的关系，覆盖掉这次写入的旧关系。工作进程串行，替换一定发生在之后 |
| 候选的另一方被删了、进了回收站 | 关系会短暂指向它：下一轮 5.2 删指纹行时连它的关系一起删，行已不在的由 5.1 第 4 步清理；读取接口只返回两侧此刻都有效的关系 |
| 画廊进回收站或被标成 `expunged`，之后恢复 | 恢复后没有指纹行，按新画廊重算指纹和关系，结果与全量重建相同 |
| 进程在重算关系之后、云端那一步完成之前被杀 | 摘要已在写关系的事务里清空，重启后第 3 步照常跑 |
| 用户在计算中写了决定 | 决定与关系是两张表，互不覆盖；展示时叠加 |
| 用户在计算中点了删除 | 删除只信当前文件（第 13 节），不信关系表 |
| 列表请求遇到计算进行中 | 返回已提交的关系，并带 `stale=true` |

### 5.5 回填与对生产的影响

回填没有单独的任务：打开 `dedup_worker_enabled` 后，工作进程发现所有画廊都没有指纹行，按 5.1 逐个算完。

| 方面 | 做法 |
|---|---|
| 并发 | 一个子进程；事件循环和写库在主线程，读文件在另一个线程，缩略图外观由最多 `DEDUP_LOOK_THREADS = 4` 个线程按页并行计算（`_hash_thumbnails`；解码和缩放不占解释器锁），一个画廊的各页结果按页序放回，仍是逐个画廊提交一次。严格截断开关按线程生效（`truncated_images.strict`），并行不改变结果。一条干活的数据库连接，另有一条只用来持有「唯一工作进程」咨询锁的连接，除确认连接还在外不发查询（5.1）。不占用请求的连接池，不与请求线程争解释器锁 |
| 优先级 | 子进程以 `nice 19` 启动；镜像里有 `ionice` 时再加 IO 空闲级（只在 BFQ 调度器下有效）。与调度器无关的限速只用在读文件夹画廊原文件的阶段（`folders`）：每处理完一个画廊，休眠同样长的时间（`DEDUP_WORKER_DUTY = 0.5`）。指纹和关系阶段不休眠：缩略图是小文件，压缩包只读中央目录 |
| 读取量 | 压缩包只读中央目录；缩略图读已有缓存（全库约 50 GB、359 万个小文件，各读一次）；文件夹画廊的原文件放在最后、每轮限量 |
| 断点续跑 | 进度就是表里的状态：算完一个画廊提交一次，重启后从没算的继续，不重复已完成的 |
| 进度可见 | `GET /api/library/duplicates/engine`（8.2）给出总数、已有指纹数、待算数、出错数；有待算项期间在 `task_runs` 里有一条 `dedup-compute` 运行记录（`done`/`total`、心跳，每 `DEDUP_WORKER_HEARTBEAT_SECONDS = 10` 秒一次；`stage` 依次是 `fingerprints`、`links`、`folders`，`done`/`total` 数的是当前阶段），日志页可见。全量对比过而没有东西要算时也记一条 `success`，这样空库和崩溃后重启也能显示「算过一轮」 |
| 内存 | 一次只装载一个画廊和它的候选的指纹（每页 32 字节）。子进程设地址空间上限 `DEDUP_WORKER_MEMORY_LIMIT_MB = 2048`，超过即该画廊失败、记日志、下一轮重试；验收时实测常驻内存 |
| 不拖住页面请求 | 列表接口只读 `duplicate_links`，从不触发计算；候选查询（GIN）只在工作进程自己的连接上跑，带 `statement_timeout`（`DEDUP_WORKER_STATEMENT_TIMEOUT_MS = 120000`），超时的画廊留到下一轮。实测缓存热时一个画廊的候选查询合计中位约 25 毫秒、最慢约 80 毫秒，首次碰冷索引页时个别查询到过几秒到 30 秒：这些只会让工作进程变慢 |
| 失败 | 子进程异常退出由后端按 1、2、4…分钟退避重启，上限 1 小时（`DEDUP_WORKER_RESTART_MAX_SECONDS = 3600`）；连续运行满 `DEDUP_WORKER_HEALTHY_SECONDS = 600` 秒或把开关关掉再打开，连续失败次数清零。每次退出在 `task_runs` 记一条 `failed`（原因取子进程最后一条错误日志和退出码），子进程的日志转进后端日志；状态接口的 `worker` 字段给出是否在跑、连续失败次数、最近的错误和下次重启时间（8.2） |

耗时（生产实测，16 核，缩略图缓存在固态盘，画廊在机械盘）：一页缩略图外观 2.4 毫秒（解码 0.9、缩放 0.9、读文件 0.24、
转灰度 0.16、哈希 0.17），每个画廊另有读库 12 到 17 毫秒、读压缩包中央目录约 28 毫秒。只算外观时，1、2、3、4、6、8 个线程
每秒约 410、770、1,010、1,100 到 1,200、1,130、1,090 页：4 个线程之后受解释器锁限制不再变快，占用约 2.5 个核，
所以 `DEDUP_LOOK_THREADS` 取 4。全库 359 万页，单线程加每个画廊之后休眠时每秒约 130 页（7 小时以上），
按页并行、不休眠后按 1 到 1.5 小时准备。
关系首算在实验库实测：17,938 个画廊，不休眠、机器另有负载时，首轮全量 5,599 秒（指纹约 24 分钟、关系约 69 分钟）；
评测脚本直接调同一批函数算关系是 47 到 52 分钟。关系阶段不休眠，按 50 到 70 分钟准备，不是早先估的 15 到 20 分钟。
空转的开销：10 分钟内工作进程、数据库和监督合计 2.94 秒 CPU（单核的 0.49%），每小时一次的全量对比约 3 到 3.5 秒 CPU。
工作进程内存峰值 189 MiB。

## 6. 人工决定的保存

### 6.1 查重

- 决定记在「对」上，不记在组上。`distinct`：这两个不是重复，或者都要保留，以后不再提示；
  `same`：按同一作品处理，展示为版本级、类型 `manual`——没有关系的补一条；已有待确认关系的提升上来（证据字段保留），
  于是这一行离开待确认列表；已经是版本或可删的不变。
- 重算只替换 `duplicate_links`，从不写 `duplicate_decisions`。展示 = 关系叠加决定（`apply_decisions`）。
- 忽略一个组等于给用户看到的成员两两写 `distinct`（含彼此没有直接关系的成员）。之后有新画廊进来，只出现涉及新画廊的对。
- 同一决定重复提交不报错、不产生新行；对同一对提交相反的决定，后者覆盖前者。
- 画廊被删除后它的决定保留，无害；同一 gid 重新入库时决定仍然有效。
- 版本更新把画廊换成新 gid 时，`transfer_user_data` 在同一事务里把旧 gid 的每条决定复制一份给新 gid：
  结论、来源、时间照抄，旧的保留，新 gid 上已有的不覆盖，另一端正好是新 gid 的那条跳过（两端成了同一个 gid）。
  不这样做，忽略过的对会以新 gid 再出现一次。
- 叠加决定之前先筛到当前范围：只用两侧都在范围内、此刻都有效的对（范围见 8.3）。`same` 会给没有关系的一对补出关系，
  不筛的话，跨 GID 页判成同一作品的两本没收藏的画廊会出现在收藏夹重复页，删掉其中一本后还留着一个成员已经不存在的组。

### 6.2 系列

- 手动建的系列（没有 `match_key`）重建时完全不动，含其中的云端成员（这类系列里的云端成员不看 `source`，一律当手动）。
- 手动加入的成员（`series_items.source='manual'`、`series_cloud_items.source='manual'`）留在原系列，重建不清。
  它只固定自己，不牵引聚类，也不参与聚类（3.6）：一个聚类归哪个系列，只看聚类成员与各系列**自动成员**的重叠
  （取重叠最多的，平手取 id 最小的；本地成员按画廊比，自动的云端成员按 gid 比，所以下载到本地的云端成员仍然算数）。
  例：T = {10, 11, 12}，S = {20, 21}，用户把 12 从 T 移到 S；重建后 T = {10, 11}，S = {20, 21, 12}。
  与哪个系列的自动成员都没有重叠的聚类（且没有被墓碑挡住）按 `match_key` 找回：键相同的现有自动系列接收它。
  例外是用户动过、自己还有自动成员的系列，不接收同名而无关的聚类，免得把它原有的成员挤出去。
  例：两个成员的系列被用户逐个移空，系列按下面的规则保留；聚类再算出来时与它没有重叠，靠键找回它，
  移除记录照常生效，不会另建一个同键的系列把移除的成员带回来。
  保留下来的系列先占住自己的 `match_key`，其余聚类的键撞上时才加 `::<数字>` 后缀（`series.match_key` 有唯一约束，
  撞键会让整个重建回滚）。
- 迁移前就有的云端成员都算手动加入（4.2），重建同样不清。
- 手动加入的云端成员下载到本地后（重建时发现该 gid 已有有效本地画廊）：同一事务里写入 `source='manual'` 的 `series_items` 行，
  删掉云端行。手动系列里的云端成员同样处理。
- 手动移除的成员记入 `series_item_removals`（按 gid），只是不再自动回到那个系列，不影响它进别的系列。
  版本更新换了 gid 时，`transfer_user_data` 把旧 gid 的移除记录抄给新 gid。
  重建判断某个 gid 是否被某个系列移除时，`series_item_removals` 与现有的 `series_cloud_exclusions`（云端成员的移除）合并读取。
  现有的全局排除表 `series_exclusions` 语义不变，有 gid 的画廊移除接口不再往里写。
  没有 gid 的画廊没法按 gid 记：移除它时仍写 `series_exclusions`（它从此不进任何自动系列），同时把这个系列标成 `name_manual`——
  排除记录不指向系列，不标的话重建会把它当成没被动过的系列，成员不够时直接删掉。
- 用户动过的自动系列——改过名（`name_manual`）、有手动成员、或有移除记录——重建不删它，也不清它的 `match_key`。
  它对应的聚类这一轮没有出现时，它的成员除了被别的聚类归走的以外照旧；聚类再出现时按自动成员的重叠找回它，
  名字和移除记录都还在。没被动过的自动系列，聚类不再出现就删，与现在一样。
- 手动删除的自动系列记入 `series_tombstones`：`match_key` 加当时全部成员与从它手动移除过的成员的 gid
  （`add_tombstone`；删系列会级联删掉移除记录，不并进来就会两个决定一起丢）。重建时，一个聚类
  （成员 gid 的集合 C，含云端成员）对上某个墓碑（成员集合 T）就不再生成：
  - C 与 T 有交集，且键相同（两边都去掉末尾的 `::<数字>` 再比：重建撞键时会加这种后缀，实测 801 个系列里有 9 个）；或者
  - C 里超过一半的成员在 T 里。

  C 与 T 没有交集时一律不挡，所以纯云端的聚类、同键的另一个系列不受影响。被删的系列多出一话（键可能跟着变）仍然被挡；
  新成员比原成员还多、键也变了，才当作新系列生成。墓碑可以撤销（8.7）。
  墓碑按 gid 对，成员全都没有 gid 的系列没有东西可记：不写墓碑，删除接口返回 `tombstoned=false`，下次重建会重新生成它。
  版本更新换了 gid 时，`transfer_user_data` 在同一事务里把新 gid 追加进每个含旧 gid 的墓碑的 `member_gids`（旧的保留）。
  不这样做，被删系列的成员全部被新版本替换之后，聚类与墓碑不再有交集，系列会重新生成
  （801 个系列里 488 个只有两个成员，两本都换掉并不少见）。
- 已知的限度，不修：
  - 先从系列里移出成员、再删这个系列：移出的成员也在墓碑里（上一条）。日后这些成员自己聚成的系列对得上这个墓碑
    （有交集且键相同，或过半成员在墓碑里）就不会生成；撤销墓碑即可恢复（8.7）。
  - 用户动过的自动系列（如改过名）里的自动成员，重建那一刻正被别的事务锁住（重建读画廊时跳过被锁的行，
    `skip_locked`），而它这一轮又聚不成簇时，会掉出系列，需要手动加回。两个条件同时成立的概率低。

## 7. 引擎切换与回滚

### 7.1 配置项

| 配置 | 取值 | 默认 | 作用 |
|---|---|---|---|
| `dedup_worker_enabled` | bool | `false` | 启动查重工作进程（回填、增量） |
| `dedup_engine` | `title` / `content` | `title` | 跨 GID、收藏夹重复的列表来源；同 GID 副本的删除建议和删除复核是否启用（3.4、13.4） |

两项都经现有的 `POST /api/settings` 修改。`dedup_engine=content` 时不允许关掉工作进程（409 `dedup_worker_required`）。

### 7.2 切到 `content` 的条件

把 `dedup_engine` 改成 `content` 时服务端现场判断，任一不成立即拒绝（409 `dedup_not_ready`，`blockers` 列出不成立的项）：

| `blockers` 值 | 必须成立的条件（不成立时出现该值） |
|---|---|
| `worker_disabled` | `dedup_worker_enabled=true` |
| `fingerprints_missing` | 每个有效本地画廊都有指纹行 |
| `fingerprints_stale` | 每行的 `algo`、`source_sig` 都是当前值 |
| `links_stale` | 没有 `links_revision IS DISTINCT FROM revision` 的行 |
| `errors_high` | `error` 是 `missing` 或 `unreadable` 的画廊不超过有效本地画廊的 `DEDUP_SWITCH_MAX_ERROR_RATIO = 0.01` |
| `look_coverage_low` | 页数不超过 `DENSE_MAX_PAGES` 且没有 `error` 的画廊里，外观齐全的占比不低于 `DEDUP_SWITCH_MIN_LOOK_COVERAGE = 0.95` |
| `import_pending` | 没有缺 `distinct` 对的 `dismissed` 旧组（7.3；现场查，不靠标志） |
| `verify_missing` / `verify_failed` | 最近一次核对（下）成功，且它覆盖了现有的全部关系：完成时间晚于 `duplicate_links.computed_at` 的最大值，并且核对开始时读到的那个最大值不早于现在的最大值（核对期间新写的关系算没核对过）。没核对过、正在核对、核对过期都是 `verify_missing` |

个别坏文件是事实，不挡切换，数量在状态里可见。读不了的画廊超过上面的比例说明是存储出了问题（挂载盘不可用），
这时切过去等于拿一份缺了大片证据的结果上线，所以挡。核对的新鲜度只和关系比：出错重试和缩略图检查会不断刷新指纹的
`updated_at`，拿它比的话核对永远是旧的。

核对（`POST /api/library/duplicates/verify`，任务名 `dedup-verify`），开始时先补导一次（7.3）：

1. 每条可删关系（两侧都是本地画廊），重新读保留者和多余者每一份副本的文件清单，用 `contains` 重算：
   多余者的每一份都要被保留者的某一份包含，任何一份读不出都算不成立；不成立的条数必须为 0。
2. 每个 `status='dismissed'` 的旧组（`cross_gid`、`favorites`），成员两两都有 `distinct` 决定；缺的对数必须为 0。
3. 把各级别、各类型的关系条数和两个范围（图库、收藏夹）各级别的组数写进任务结果，供负责人在切换前过目。
4. `error` 是 `missing` 或 `unreadable` 的画廊超过 `DEDUP_SWITCH_MAX_ERROR_RATIO`（上表 `errors_high` 的同一判断
   `errors_high`）时核对不通过。原因：文件读不到的画廊拿不到精确页键，算出来的关系里没有它的可删关系，第 1 项
   没东西可查；存储没挂上时第一次计算完就是这样，不拦的话会「通过」。个别坏文件仍不挡。
   已知的限度，不修：比例按画廊数算，不足 100 本的库里只要有 1 本读不出就超过 1%（`errors_high`），
   核对不通过、切换被挡，要先把坏文件处理掉（修好、重新入库或删掉该画廊）再核对。

切回 `title` 没有前置条件。切换由负责人手动做，不自动。

**启动时的检查**（`startup_fallback`、`check_dedup_engine`）：保存的设置是 `content`，但下面任一成立时，本次运行按 `title` 提供服务
（含同 GID 副本的删除建议和删除复核），列表不会因为没有数据而显示成「没有重复」：

| `fallback_reasons` | 条件 |
|---|---|
| `relations_missing` | 有有效本地画廊，但没有任何一行指纹算过关系（`links_revision` 全空，含指纹表为空） |
| `never_verified` | 运行记录里没有一次成功的核对 |

只看这两条，不看 7.2 的其余条件：普通重启时关系短暂过期、指纹缺几行、最近一次核对过期或失败，都不退回旧引擎。
保存的设置不改，`GET /api/settings` 仍返回 `content`；状态接口的 `engine` 是实际在用的，另给 `saved_engine` 和 `fallback_reasons`，日志记一条告警。
退回状态保持到下次启动重新判断，或者用户保存 `dedup_engine`：存 `content` 按 7.2 的全部条件现场判断，存 `title` 直接生效。
单独开关工作进程不受限制。它不随「重新读取设置」清掉（`Settings.with_dedup_fallback` 存在设置值之外）。

### 7.3 两个引擎共用一份「已忽略」

不变量：**一对画廊是否被忽略，只看 `duplicate_decisions` 里有没有它的 `distinct`。两个引擎都读它。**
旧组行（`duplicate_groups` 的 `cross_gid`、`favorites`）的 `status` 是决定的派生值：
成员不少于两个且两两都是 `distinct` 即 `dismissed`，否则 `open`。

- 补导（幂等，不设「已导入」标志）：对每个 `status='dismissed'` 的旧组，把成员两两之间还没有决定的对写成 `distinct`
  （`source='migrated'`，已有的不覆盖）。旧行不改。执行的时机：
  1. 标题引擎每次扫描落库（`DuplicateGroupRepository.sync`）：同一事务里先按旧行的成员补导，再按新成员推导状态。
     补导出错则整个事务回滚，这次什么状态都不推导。
  2. 查重工作进程每一轮的开头（5.1 第 0 步）。
  3. 核对任务的开头（7.2）。

  不用「导一次、记个标志」：标志置位之后才出现的无决定 `dismissed` 行不会再被导入，下一次扫描就把它们推导成 `open`，
  旧的忽略永久丢失。这样的行有三个来源：导入失败过一次（启动步骤出错只记日志）、扫描抢在导入之前、代码回退到旧版期间做的忽略。
  按状态对账后，`dismissed` 而缺决定的行只可能是「还没补导」，补上就是。
- 标题引擎下忽略或恢复一个组（现有路由）：同一事务里写入或删除成员两两的 `distinct`，再按派生规则写旧行状态。
  派生对两种旧组行一起做：在跨 GID 页忽略一个组，收藏夹页里成员相同（或是它的子集）的组也随之变成已忽略，反过来也一样；
  恢复同理。
- 标题引擎扫描出组后，组的状态由决定推出。
  这与现有行为一致（被忽略的组多了新成员就重新打开），只是依据从行状态换成了决定。
- 任何写决定的入口（8.4、8.6 的各路由，两个引擎下都一样）写完后，在同一事务里对成员同时含这对 gid 的旧组重算状态。
  所以内容引擎下的忽略、恢复也会改旧行的 `status`——只改这一列，成员和其余内容不动。

上线顺序：C、D、W 同一次上线，任何一批都不能先于 D 进生产，D 上线之前也不打开 `dedup_worker_enabled`。
补导不只发生在工作进程里：版本更新换 gid 时，`transfer_user_data` 先补导含旧 gid 的旧忽略组，再把决定复制给新 gid（6.1），
这一步在主进程里，关着工作进程也会跑。而 D 之前的恢复路由只改行状态、不删决定；
D 上线后第一次扫描按决定推导，用户恢复过的组又会变成已忽略。

已知的限度：代码回退到旧版期间做的「恢复」不保留。旧代码只改行状态、不删决定，再次升级后该组按决定又推导成已忽略；
同一期间做的「忽略」由补导保住。
另一条：升级前只在一个页面恢复过的旧忽略组（另一种旧组行仍是 `dismissed`），补导后两页都按已忽略处理，在任一页面恢复一次即对两页生效；
生产上同成员的这类组为 0。

由此：`title → content`，旧的忽略经导入和双写都在决定表里，内容引擎不再提示这些对；
`content → title`（回滚），内容引擎期间做的忽略也在决定表里，标题引擎出组时照此判为已忽略；
恢复同理，在哪个引擎下恢复的，另一个引擎下也是恢复的。

两个引擎的组不一样大，这一点无法消除：内容引擎下忽略了 {a, b}，回滚后标题引擎的组若是 {a, b, c}，
其中 a–c、b–c 没判过，这个组会显示。这是「新的对」，不算已忽略内容重新弹出。`same` 决定标题引擎不读。

### 7.4 回滚

- 把 `dedup_engine` 改回 `title`：列表改读 `duplicate_groups`，下一次扫描按旧规则重写；
  同 GID 副本不再返回删除建议、删除时不再复核（入库本来就不随引擎变，3.4）。
  系列的三条改动不随引擎切换（它们是对现有缺陷的修正），要撤只能回退代码。
  指纹、关系、决定三张表原样保留，工作进程可以继续跑也可以关掉。
- 迁移降级即删五张表和 `series_cloud_items.source`，从 `user_settings` 去掉 `dedup_engine`、`dedup_worker_enabled`，
  并删掉 `dedup-compute`、`dedup-verify` 的运行记录（它们说的是被删掉的数据）。再升级时按默认值从 `title`、工作进程关闭开始。
- 换回旧版镜像前必须先降级到目标版本的 head（旧代码不认识本迁移，后端起不来）。修订号随目标而定：
  v1.14.0 是 `0046_task_runs`（连带降掉 `gallery_updates.confirmed_at`），本版之前的 `dev` 镜像是 `0047_update_confirmed_at`；
  其他版本用它自己的镜像 `alembic heads` 查。步骤：停后端 → 用新镜像导出人工数据 → 用新镜像降级 → 换旧镜像。
  重新升级：停后端 → 用新镜像升级数据库 → 导回 → 启动。可直接执行的命令见 `CHANGELOG.md`『升级须知』。

回退会改动人工决定的只有两处：迁移降级，和旧版的系列重建（清空全部自动系列的本地与云端成员后按 `auto` 重填，
聚不出的系列删掉；改过名的不删，但清掉 `match_key`）。导回的原则：只写能唯一确认对象的记录，其余一律不动、
列出来让用户处理；导回命令不删除任何系列。

| 人工决定 | 自动带回 | 列出让用户处理 | 带不了 |
|---|---|---|---|
| 对级决定 | `decisions` | 回退期间有更晚选择的 | — |
| 删除自动系列 | 墓碑（`tombstones`） | 旧版建回来的系列（`returned_series`） | — |
| 移除带 gid 的系列成员 | `removals`，系列确认得了时 | 确认不了的 | — |
| 移除云端成员 | 同上（`cloud_exclusions`） | 确认不了的；成员又出现在系列里的 | — |
| 手动加入的本地、云端成员 | `manual_items`、`cloud_items`，系列确认得了时 | 确认不了、画廊已删、之后移出或挪走的 | 旧版里加的、之后旧版又重建过的 |
| 自动系列改名 | 名字本来就在旧表里 | 该系列的手动成员（匹配键被清，确认不了） | 旧版聚不出时的自动归组 |
| 查重引擎、工作进程开关 | — | — | 不带：切换条件要在重新计算、核对过的库上判断 |
| 版本更新上的「更新选中」点击 | — | — | 只在降到 `0046_task_runs` 时丢；它授权删旧副本，丢了只是要求重新点 |
| 移除无 gid 的成员、手工系列、忽略与恢复的重复组 | 旧表，旧版认得，不用带 | — | — |

- 导出、导回用 `python -m galleryvault.scripts.dedup_manual_data export|import`。
  系列「确认得了」（`_series_check`）要同时满足：编号还在、`match_key` 与导出时相同、导出时的成员（`series_members`，
  按 gid）过半还在里面。判断在写任何成员之前做一次。不满足的记录不写进任何系列（旧版重建会把编号挪给别的作品，
  同一个 `match_key` 也可能在新编号下重新出现），按 `series_gone`、`series_changed` 列出；没有 `series_members`
  的旧格式文件列 `unverifiable`，对级决定和墓碑照常导回。手工系列旧版不重建，记录本来就在，不处理。
  画廊按 gid 认，没有 gid 的按 `path_hash`。回退期间在旧版做的更晚的选择优先。跳过的行逐条列在输出里，可重复执行。
  确认得了的系列里，导出时为 `auto` 的云端成员改回 `auto`，因为升级会把现有行全记成 `manual`（4.2）。
  命令读完全部数据才写标准输出，中途失败不留半个文件。
- 回退期间旧版重建会把删过的自动系列重新建出来；已存在的系列在重建里按成员重叠认领，轮不到墓碑挡它。
  导回在写完墓碑后，对每个自动系列用重建的同一个判断（`blocked_by_tombstone`）找出对得上墓碑、且导出时不存在的，
  列在 `returned_series`（`_series_brought_back`），由用户决定删不删。不自动删：旧版不记成员级的手动操作，
  分不清用户有没有在上面动过。
  已知的限度，不修：导出时就存在的系列，如果回退期间吸收了某个已删系列的多数成员，现在的成员过半来自那个已删系列，
  它和导出时的自己对不上过半（`_series_brought_back` 按现有成员过半判断），也会被列进 `returned_series`，
  看上去像「删过又建回来」。清单只是提示，用户要先核对成员再删。
- 内容引擎期间 `duplicate_groups` 的 `cross_gid`、`favorites` 行只有 `status` 随决定变（7.3），成员没有被改写；
  标题引擎回来时接着用，下一次扫描重写成员并按决定重新推导状态。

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
  例外：标题引擎还没扫描过时，跨 GID 列表仍是原来的 `{"ready": false, "count": 0, "groups": []}`，不带新增字段。
- 列表里的每个成员 `items[]` 沿用现有字段（`gid`、`gallery_id`、`title`、`title_jpn`、`display_title`、`url`、`token`、
  `favorited`、`category`、`favcat`、`pages`、`page_count`、`file_size`、`storage_type`、`cover_url`、`cover_data`），
  内容引擎下多一个 `role`：`keeper` / `redundant` / `whole` / `part` / `member`，
  和一个 `tags`：`[{namespace, name, display}]`，`display` 是译名（没有译名时同 `name`）；
  本地画廊取库里的标签，只在云端的收藏取收藏缓存里的标签，都没有时是空数组。
  单向包含组的各部分也在 `items[]` 里（`role='part'`），没有单独的成员数组。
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
| `links` | 对象数组 | 组内每条关系：`gid_a`、`gid_b`、`tier`、`kind`、`redundant_gid`、`inside_gid`、`shared`、`a_in_b`、`b_in_a`、`looks_matched`、`coverage`、`decision`（null 或 `same`）。`kind='size_match'` 时 `shared` 是相邻大小对的个数（4.1），界面不把它显示成「共同页数」 |
| `items` | 对象数组 | 成员，保留者或较大画廊在前，其余按 gid 升序 |

- 排序固定：先按级别（可删、版本、待确认）。可删和版本组按组内最小 gid → `key`。
  待确认按证据强弱：类型依次为 `size_match`、`partial`、`partial_look`、`title`，同一类型里 `shared` 多的在前，
  其次 `coverage` 大的在前，最后按 `key`。类型的先后取自实测中「确有关系」的比例：
  `size_match` 275 对全部是包含或同一作品，`partial` 106 对全部是部分重合或包含，`partial_look` 591 对里 77 对存疑，
  `title` 41 对里 35 对存疑、6 对是不同作品。待确认在实测库上有 1012 对（跨 GID），列表按这个量级设计，必须分页。
  分页参数 `page`（从 1 起）和 `page_size`（1 到 200）；
  不传 `page_size` 即不分页（现有行为）。

### 8.2 引擎状态与核对

**新** `GET /api/library/duplicates/engine`

```json
{
  "engine": "title",
  "saved_engine": "title",
  "fallback_reasons": [],
  "worker_enabled": false,
  "ready": false,
  "blockers": ["worker_disabled", "fingerprints_missing"],
  "progress": {"galleries": 0, "fingerprints": 0, "fingerprints_stale": 0, "links_stale": 0,
               "errors": 0, "errors_retrying": 0, "look_complete": 0, "running": false},
  "nomination": {"author_block_limit": 1000, "skipped_galleries": 0,
                 "skipped_authors": [{"author": "…", "galleries": 1200}]},
  "verify": {"status": "none", "completed_at": null, "deletable_checked": 0, "deletable_failed": 0,
             "dismissed_groups": 0, "dismissed_pairs_missing": 0,
             "links": {"deletable": 0, "version": 0, "review": 0}, "by_kind": {}},
  "imported": false,
  "worker": {"alive": false, "failures": 0, "last_error": null, "retry_at": null}
}
```

`engine` 是正在提供列表的引擎，`saved_engine` 是保存的设置，两者不同时 `fallback_reasons` 说明原因（7.2）。
`blockers` 的取值见 7.2；`verify.status`：`none` / `running` / `passed` / `failed`（核对自己出错也是 `failed`）。
`ready` 是现有指纹里至少有一行算过关系（`links_ever_computed`，与启动检查的 `relations_missing` 同一判断），且 `dedup-compute` 成功结束过；`progress.running` 是此刻有一条在跑。
`worker` 是子进程的状态（只在后端内存里，后端重启即清零）：`alive` 是否在跑，`failures` 连续异常退出的次数，
`last_error` 最近一次退出的原因，`retry_at` 下次重启的时间（ISO 8601，没有待重启时为 null）。
`last_error` 和运行记录里的失败原因在写入、返回前都经线上的脱敏函数 `mask_sensitive`（`redaction.py`）处理：工作进程退出原因在 `worker._forward`，核对任务在 `verify.run_verify`，
运行记录的 `last_error`、`reason` 两列是脱敏类型 `RedactedText`；子进程自己的日志由 `configure_logging` 的格式化器脱敏，没经过它的输出（解释器直接打印的报错）由后端转发时脱敏。
查重的五张新表没有存错误文本的列，`gallery_fingerprints.error` 只存固定代码（`missing`、`unreadable`、`unscanned`）。
`progress.galleries` 是有效本地画廊数；`look_complete` 是页数大于 0 且有外观的页达到 `DENSE_COMPLETE` 的画廊数（与 7.2 同一口径）；`errors` 是有 `error` 的画廊数，`errors_retrying` 是其中 `missing`、`unreadable` 的
（会定时重试，也是 `errors_high` 看的数）。`imported` 现场算：没有缺决定的 `dismissed` 旧组即 true。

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
`engine`、`total_groups`（过滤后、分页前的组数）、`page`、`page_size`、
`counts`（`{"deletable": n, "version": n, "review": n}`，当前 `status` 下各级别组数；标题引擎下为 null）、
`stale`（有待算的关系时为 true）。

内容引擎下，决定先筛到当前范围（6.1：只用两侧都在范围内、此刻都有效的对，在 `load_groups` 里做），然后：
`status=open` 的组 = `build_groups(apply_decisions(关系, 决定))`；
`status=dismissed` 的组 = 对「有 `distinct` 决定且仍有关系的对」做 `build_groups`。
`ready` 与 8.2 同一判断（`relations_ready`）。只返回两侧此刻都还在的关系（本地一侧须是有效本地画廊）。
范围：跨 GID 页面取两侧都是本地画廊的关系；收藏夹页面（8.6）取两侧都在收藏夹里的关系，含只在云端的条目。

**现有** `POST /api/library/duplicates/cross-gid/{group_id}/dismiss`、`…/restore`：
标题引擎下行为不变，另按 7.3 双写决定。内容引擎下 409 `engine_mismatch`（改用 8.4）。

**现有** `POST /api/library/duplicates/cross-gid/refresh`：标题引擎不变。内容引擎下把全部指纹的 `revision` 加 1（全量重算），
202，响应体同 GET 第一页；409 `task_running`（已有待算项）；409 `worker_disabled`。

### 8.4 对级决定

**新** `POST /api/library/duplicates/decisions`

请求是下面两种形式之一：

- 按 gid：`{"verdict": "distinct" | "same", "gids": [int, …]}`，`gids` 2 到 100 个、互不相同，对其中每两个写入决定。
  待确认行的两个按钮用这种形式。两个引擎下都可用。
- 按组键：`{"verdict": "distinct", "group_key": "version:123", "scope": "library" | "favorites", "member_count": 8}`。
  服务端在该范围此刻 `status=open` 的组里按 `key` 找到这一组、展开成员，对每两个写入 `distinct`，不受 100 个的限制。
  `member_count` 是用户看到的成员数：与此刻的成员数不等说明展示之后组变了，409 `group_changed`，什么都不写，前端重新拉列表——
  写下的仍然是用户看到的那些对。只在内容引擎下可用（标题引擎 409 `engine_mismatch`，它的组按 `group_id` 走现有路由）。

整组忽略走按组键：实测最大的组在内容引擎下是 8 个成员、标题引擎下是 31 个，眼下都不到 100，
但按 gid 提交时前端一旦拆批就会漏掉跨批的对，所以不让整组操作受这个上限约束。

响应 200 `{"verdict": "distinct", "pairs": 3, "written": 3}`。`written` 是新写入或改了结论的对数；
同一请求再发一次返回 `written: 0`，仍是 200。对已有相反结论的对，覆盖并把 `source` 改为 `user`。

错误：422 `invalid_request`（数量、重复、非正整数、两种形式混用、按组键时 `verdict` 不是 `distinct`）；
422 `unknown_gid`（`gids` 里有既不是本地画廊也不在收藏夹的，`detail.gids` 列出）；
404 `group_not_found`；409 `group_changed`；409 `engine_mismatch`。

**新** `POST /api/library/duplicates/decisions/revoke`

请求 `{"gids": [int, …]}`（同上限制），或 `{"group_key": "…", "scope": "…", "member_count": n}`（在 `status=dismissed` 的组里找，
规则和错误同上）；删除其中每两个之间的决定，不论结论。
响应 200 `{"pairs": 3, "removed": 2}`；没有可删的也是 200、`removed: 0`。按 gid 时不校验 gid 是否存在。

不提供决定的列表接口：已忽略且仍有关系的对在 `status=dismissed` 里看得到，没有关系的决定不产生任何展示。

### 8.5 查重删除

**新** `POST /api/library/duplicates/delete`，语义和各情形见第 13 节。

请求：

```json
{"items": [{"gid": 111, "keeper_gid": 222}], "remove_favorite": false}
```

`items` 1 到 20 条。每个保留者要完整读一遍，耗时由字节数决定而不是条数，所以前端按字节分批、顺序提交：
一批里各保留者（去重）的 `file_size` 之和不超过 `DEDUP_DELETE_BATCH_BYTES = 2 GiB`，单个保留者超过这个数的独占一批。
这个请求的超时单独设为 `DEDUP_DELETE_TIMEOUT_MS = 110000`（默认的 30 秒不够，反代是 120 秒）。
`frontend/nginx.conf` 的 `location /api/` 的 `proxy_read_timeout`、`proxy_send_timeout` 必须大于这 110 秒，现为 120 秒；
不写时 nginx 60 秒就回 504，前端会当成失败。前面另有反代的，它的超时同样要大于 110 秒。
超时或断线时服务端可能还在删：前端不当作失败，重新拉列表，以列表为准。重复提交是安全的，已经删掉的返回 `gallery_missing`。

`remove_favorite=true` 时，复核通过后先从云端收藏夹移除被删的 gid，云端确认成功的才删本地（顺序见 13.1）。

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
| `rejected` | `keeper_unreadable` | 保留者打不开或内容校验失败；格式不支持或 ZIP64 时 `detail.message` 写明原因（13.1） |
| `rejected` | `gallery_unreadable` | 要删的画廊读不出页面清单；格式不支持或 ZIP64 时同上 |
| `rejected` | `not_contained` | 保留者不包含要删的那份的页面；`detail.missing_pages` 给出缺的页数 |
| `rejected` | `extra_files` | 页面都在，但要删的那份有保留者没有的其他内容（13.1）；`detail.files` 列出文件名，最多 5 个 |
| `rejected` | `same_file` | 保留者依赖要删的文件（软链、嵌套、硬链接），删了会连带丢失 |
| `rejected` | `has_copies` | 要删的 gid 还有同 GID 的其他副本；先到「重复副本」页处理（13.1） |
| `failed` | `cloud_failed` | 云端移除失败，本地未动 |
| `failed` | `favorite_sync_failed` | 云端已移除，本地收藏记录写入失败，未删 |
| `failed` | `transfer_failed` | 复核通过，但把用户数据转给保留者时出错（13.5），本地未删 |
| `failed` | `lock_lost` | 持锁的连接断了（13.4），这一条和它之后的各条都不删 |
| `failed` | `delete_failed` | 复核通过但删除出错；`detail.failed_paths` 同现有删除接口。`detail.files`：`kept`（文件完好，画廊已恢复原状态，可直接重试）、`partial`（画廊留在回收站，`remaining` 列出没删掉的文件，最多 5 个，`remaining_count` 为总数）、`gone` |

云端移除已经确认之后失败的各条，`detail` 另带 `cloud_removed: true` 与 `favorite_synced`。

整个请求被拒（什么都不删）：422 `invalid_request`（空、超过 20 条、`gid == keeper_gid`、同一个 gid 出现两次、
同一个 gid 既是要删的又是保留者）；409 `delete_busy`（等删除锁超过 `DEDUP_DELETE_LOCK_TIMEOUT_S = 30` 秒）。

内容引擎下，查重页面删除本地文件只走这条路由；`POST /api/favorites/remove` 的 `delete_local=true` 在查重页面不再使用
（只移出收藏夹、不删本地的用法照旧）。图库页面的普通删除不受影响。

### 8.6 收藏夹重复与同 GID 副本

**现有** `GET /api/favorites/duplicates/status`：原有 `running`、`stage`、`done`、`total`、`last_error`、`groups`、
`group_count`、`item_count`、`ignored`。新增参数 `tier`、`q`、`page`、`page_size`，新增字段 `engine`、`total_groups`、
`page`、`page_size`、`counts`、`stale`，含义同 8.3。现有的 `total` 是扫描进度的总数（进度条在用），含义不变，
所以组数另叫 `total_groups`。内容引擎下 `groups` 是 8.1 的组对象，
范围是双方都在收藏夹里的关系；`running` 表示云端收藏那一步或关系重算在进行，或者摘要已被清空、等着下一轮。

**现有** `GET /api/favorites/duplicates/ignored`：仍返回 `[{key, title, gids, items}]`。
内容引擎下是收藏夹范围内 `status=dismissed` 的组，`title` 取首个成员的显示标题。

**现有** `POST /api/favorites/duplicates/ignore`（`{key, title?, gids?}`）：标题引擎下行为不变，另按 7.3 双写；
没传 `gids` 时取该 `key` 现有行的成员。内容引擎下：传了至少两个 `gids` 就对它们提交 `distinct`；
否则按 `key` 在收藏夹范围的 `status=open` 组里展开成员（服务端展开，不受 100 个的限制），找不到 404 `group_not_found`。

**现有** `DELETE /api/favorites/duplicates/ignore?key=`、`POST /api/favorites/duplicates/unignore?key=`：
标题引擎下行为不变，另删除该组成员两两的决定。内容引擎下按 `key` 在已忽略的组里找，撤销它成员两两的决定；
找不到 404 `group_not_found`。

**现有** `POST /api/favorites/duplicates/scan`：标题引擎不变。内容引擎下主进程清空 `app_config['dedup_cloud_sig']`，
工作进程下一轮（至多 `DEDUP_WORKER_POLL_SECONDS` 之后）重跑 5.1 第 3 步；主进程不自己算，写入者仍只有工作进程。
202 `{"started": true}`，重复点击结果相同；工作进程没开时 409 `worker_disabled`。

**现有** `GET /api/scan/duplicates`：每组新增 `suggestion`：
`{"keep_path": string|null, "redundant_paths": [string], "reason": "identical"|"contained"|"differs"|"no_checksums"}`。
只有 `identical`、`contained` 时 `keep_path` 非空。它是扫描时算好存在组里的（3.4），请求里不读文件。
标题引擎下为 null；组是 E 批上线之前扫描出来的、还没有建议时也为 null，下次扫描补上。

**现有** `POST /api/scan/duplicates/{gid}/resolve`（`{path, delete_others}`）：新增请求字段
`confirm_not_contained`（默认 false）。`delete_others=true` 时按 13.4 处理，两种引擎都一样的部分：
409 `delete_busy`（等不到删除锁）；409 `same_file`（保留的那份依赖某份要删的副本：软链、嵌套、硬链接；
`detail.copies` 是 `[{path}]`，什么都不删，带 `confirm_not_contained=true` 也不删）。
内容引擎下另做内容复核：409 `keeper_unreadable`；409 `not_contained`（`detail.copies` 列出每份不被包含的副本的
`path` 和 `missing_pages`，什么都不删），带 `confirm_not_contained=true` 重发才删。读不出的副本什么都证明不了，
`missing_pages` 填它的页数（库里没有页数时填 1）。
原有的 404、422 不变。标题引擎下不做内容复核，其余同上。

### 8.7 系列

**现有** `GET /api/series`：`items[].galleries[]` 每个成员新增 `source`（`auto` / `manual`），云端成员同样带。

**现有** `POST /api/series/{id}/items/remove`：请求、响应不变。行为改为按 gid 记入 `series_item_removals`（只对自动系列），
不再写全局排除；没有 gid 的画廊例外，仍写全局排除（6.2）。

**现有** `POST /api/series/{id}/items`：只认 `gallery_ids`（画廊 id，不是 gid），缺少它时 422；加入时删掉该 gid 在这个系列上的移除记录。

**现有** `POST /api/series/{id}/cloud-items`：按 gid 手动加入走这里（`gids`），本地已有的写成手动本地成员，只在收藏里的写
`source='manual'` 的云端成员，同样删掉移除记录。

**现有** `DELETE /api/series/{id}`：响应新增 `tombstoned`（bool）；删的是自动系列、且现有成员或两张移除表里至少有一个 gid
时写墓碑，否则 `tombstoned=false`（6.2）。

**现有** `POST /api/series/rebuild`：响应新增 `kept_manual`、`skipped_tombstoned`、`blocked_by_author` 三个计数。

**新** `GET /api/series/tombstones`：`[{"id": 1, "match_key": "…", "member_gids": [111, 222], "deleted_at": "…"}]`，
按 `deleted_at` 倒序，不分页。

**新** `DELETE /api/series/tombstones/{id}`：200 `{"deleted": true, "id": 1}`；404 `tombstone_not_found`。
撤销后下一次重建会重新生成该系列。

### 8.8 对应的前端页面

| 页面 | 现在 | 内容引擎下 |
|---|---|---|
| `views/duplicates/CrossGidView.vue` | 全量取组、本地过滤分页；按 `group.id` 忽略、恢复；删除走 `removeFavorites` | 按 `engine` 分支。级别三个分区（带 `counts`、`total_groups`），服务端分页（每页 50）和 `q`，待确认分区沿用服务端给的顺序、不在前端重排；整组忽略、恢复走 8.4 的按组键形式，收到 409 `group_changed` 就重新拉列表；删除只出现在可删组，走 8.5，按字节分批、单独的超时、超时后重新拉列表，`has_copies` 时引导去「重复副本」页；待确认行两个按钮：「不是重复 / 都保留」（`distinct`）、「是同一作品」（`same`，点完这一行转到版本分区），走 8.4 的按 gid 形式；`size_match` 的行不显示「共同页数」，只显示「页面大小吻合」和占比；`stale` 时提示结果可能不完整 |
| `views/duplicates/FavoriteDuplicatesView.vue`、`FavoriteDuplicatesIgnoredView.vue` | 按 `key` 忽略 | 同上，数据来自 8.6 |
| `views/duplicates/DuplicatesView.vue` | 选一份保留、删其余 | 显示 `suggestion`；收到 409 `not_contained` 时列出缺页数并二次确认；409 `delete_busy` 时提示稍后再试 |
| `views/series/SeriesView.vue` | | 成员（含云端成员）显示 `source`；删除自动系列时说明「重建不会再生成」；墓碑列表与撤销 |
| 图库的删除、收藏夹的移除并删本地 | | 收到 409 `delete_busy` 时提示有别的删除在进行、稍后再试（13.4） |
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
| 作者闸门把不同文字写法的作者名当作「未知」放行，或做名字对应 | 被闸门挡下的 477 条边里，两边作者名文字种类不同的 56 条，能对应出同一个人的 0 条；放行后新增的归组抽样基本是误合并 |
| 决定的列表、导出接口 | 已忽略视图够用（8.4） |
| 跨 GID 删除的「强制删除」 | 保留者不包含被删者时，这不是重复；要删请去图库页 |
| 事件队列驱动的重算 | 现有队列在任务执行中再次入队是空操作，会丢通知；改为按状态对账（5.1） |
| 旧忽略组「已导入」标志 | 标志置位后才出现的无决定忽略组会永久丢失；改为每次对账补导（7.3） |
| 同 GID 判不出包含关系时改按 `manual` 入库 | 两份都是新扫到的副本时一份都不入库（3.4）；内容判断只出删除建议 |
| 跨 GID 删除时连带删同 GID 的其他副本 | 那些副本没有被复核过；有其他副本时整条拒绝，`delete_all_copies` 固定为 false（13.1） |
| 给所有删、改本地文件的路径加删除锁 | 下载入库的同 gid 替换、下载器合并不加；加了要改下载的主流程。保证范围和后果见 13.4 |
| 查重删除支持 RAR/CBR、7z、PDF | 证明不了清单完整（RAR 头损坏时静默截断），生产库只有 cbz 和文件夹（13.1） |
| 查重删除支持 ZIP64 | 现有库的 cbz 没有超过 2 GiB 的（更大的画廊是文件夹），不为它另写结尾记录检查（13.1） |
| 识别各客户端的元数据、缩略图、系统文件和额外封面 | 猜格式会把用户写的内容当成可再生；只豁免本项目自己写的三种（13.1） |
| 在本规格里定冷归档删源的内容判断 | 已由冷归档自己的修复完成（`may_delete_copy`，冷副本盖不住源就保留源），规则以那边为准；本规格只让它的三处删除取锁（13.4） |
| 冷归档删源等不到锁时自动重试、记待删清单 | 重试的时候源可能已经被换成新内容；等不到锁就保留源并写日志，留下的源由用户在「重复副本」页处理（13.4） |
| 删除时转移阅读历史、在线阅读进度、自动系列归属 | 前两者按时间和页号记录，并到另一个画廊上没有明确含义；自动归属重建时会重新算（13.5） |
| 出错重试的指数退避、失败次数列 | 固定间隔每小时各试一次，开销是一次打开文件；不为它加列（5.2） |
| 为查重清理或重做缩略图 | 缩略图缓存归缩略图服务管；查重只是不采用对不上当前文件的缩略图（5.2） |
| 把本地成员的移除也写进 `series_cloud_exclusions` | 那张表的写入路径都按「云端成员」理解；本地移除单独写一张按 gid 的表，回退到旧代码时互不影响。读取时两张表合并（6.2） |

## 10. 验收断言

实现合入前逐条用测试或评测脚本证明；每条对应第 11 节的命令见该节「断言」列。

1. 同一输入算两次，关系与分组完全相同；打乱输入顺序、换进程哈希种子后仍相同。
2. 逐个画廊增量加入、原地更新、删除再加入、进回收站再恢复、被标成 `expunged` 再回来之后，关系与一次全量重建相同；
   数据库取到的候选对与包里 `candidate_pairs` 相同，含「一方有 CRC、一方没有」按大小提名的对；双方都有 CRC 的对不因大小被提名。
3. 每一条可删判定，用压缩包清单独立重算，被判多余的画廊每一页都在保留者里；不成立的条数为 0。
   页面键个数与页数不等、或含未知页的画廊不出可删、`near`、`near_part`，字节证据最多到待确认。
4. 非可删级的关系不带 `redundant_gid`（表上有约束）；翻译版、无修版、重编码版只会落在版本级或更低。
5. 一本合集的两个互不相交的部分之间没有关系：它们只作为被合集包含的成员列在以合集为首的组里。
6. 被忽略的对在重算后不再出现；有新画廊加入时，已判过的对不重新出现，只出现涉及新画廊的对。
   版本更新换了 gid 之后，旧 gid 上忽略过的对在新 gid 上同样不出现；新 gid 上已有的决定没有被覆盖，没有两端相同的决定。
7. 同 GID 副本：一份完整、另一份残缺（截断、缺一页）时，完整的那份是保留者、残缺的那份可删；两份完全相同时给出建议；
   重编码、或两份各有对方没有的页时不给建议。给出建议时保留者包含其余每一份的全部页面。
   入库选中的那一份与现有 `duplicate_policy` 选的相同，不随内容判断和引擎变化：两份都是新扫到、内容不同的副本照常入库一份。
   建议随组落库，由接口返回。
8. 系列重建后：
   - 手动加入的成员（本地的、云端的）仍在；手动加入的云端成员下载到本地后是该系列的手动本地成员；手动系列不变。
   - 把一个成员从 T 手动移到 S，两个系列的其余成员都不变（6.2 的例子）。
   - 手动移除的成员不回到该系列，版本更新换了 gid 之后也不回；云端成员的移除（`series_cloud_exclusions`）同样被遵守。
   - 两个成员的系列被逐个移空后重建：还是原来那一行，两个成员都没回来，没有新建同键的系列，重建没有因撞键回滚。
   - 改过名的系列在聚类消失又出现之后还是同一行，名字还在。
   - 手动删除的自动系列不重建，多出一话也不重建；它的成员全部被版本更新换成新 gid 之后仍不重建；
     纯云端的聚类、同键而成员不相交的另一个系列不受墓碑影响；撤销墓碑后重建。
   - 判过 `distinct` 的对不把画廊带进系列。
   - 手动成员不参与聚类：它不决定同簇其他成员去哪个系列，也不把两个系列连起来。
   - 没有 gid 的画廊被移除后不回到任何自动系列，它原来的系列保留；成员全都没有 gid 的系列删除时返回 `tombstoned=false`，
     不留墓碑，重建后重新生成。
9. 作者（标签加标题解析）不同且无共同社团的两个画廊不因同名同原作连边；只有一方靠标题解析出作者时闸门同样生效。
   闸门按整簇生效：没有作者的画廊不把两个不同作者的簇连起来，它归到证据最强的一侧；任何输入顺序下都没有混作者的系列。
   一边日文名、一边罗马字名的两个作者按不同作者处理。
10. 评测脚本对真实实现（安装的包加主仓服务）退出码为 0。它要求：可删级误判 0；自动级（可删加版本）的精确率，
    跨 GID 和收藏夹都不低于 98.5%；自动级的召回，跨 GID 不低于 70%（分母 1306），收藏夹不低于 66%（分母 1089）。
    分母是评测集里已证实有关系的对。包 0.3.0 在这份库上的实测：跨 GID 99.0% / 71.3%，收藏夹 99.3% / 67.7%，可删误判 0；
    下限取在实测之下一点，当回归护栏用。
    跨 GID 扣掉的精确率来自版本组按连通分量成组时经传递带进来的 9 对：7 对「部分重合」（4 对在一个 8 个成员的组里，
    3 对在一个 4 个成员的组里）和 2 对「不同作品」（各在一个 3 个成员的组里）。这 9 对自己都没有自动级的直接关系：
    两侧都在本地的 938 条自动级直接关系里，没有一条标注为不同或部分重合。不为它调阈值。
11. 标题引擎下忽略的组，切到内容引擎后对应的对不出现；内容引擎下忽略的对，切回标题引擎后成员都在其中的组是已忽略状态；
    任一引擎下恢复后，另一引擎下也是恢复的；内容引擎下忽略、恢复之后，旧组行的 `status` 与决定一致。
12. 条件不满足时改 `dedup_engine=content` 被拒，`blockers` 逐项对应 7.2（含读不了的画廊超过比例时的 `errors_high`）；
    满足后可以切；切回 `title` 总是可以。
    保存的是 `content` 而启动时关系从未算过或从未核对通过的，按 `title` 运行、状态接口说明原因、保存的设置不变；
    只是关系过期或最近一次核对失败的仍按 `content` 运行。
13. 删除复核：展示之后保留者被删、被截断、被替换成不包含被删者的文件，删除都被拒且文件未动；
    复核期间保留者进了回收站，被拒；要删的 gid 还有同 GID 的其他副本，被拒，且哪一份都没删（确认已经不在的副本不算）；
    保留者依赖要删的文件（软链、嵌套、硬链接）被拒 `same_file`；要删的那份有保留者没有的其他文件或压缩包注释，
    被拒 `extra_files` 并列出至多 5 个名字，本项目自己写的三种文件除外；ZIP/CBZ 和文件夹以外的格式、ZIP64、
    有同名成员的压缩包按读不出拒绝；
    一次删多条时逐条给结果；同一 gid 既是保留者又是被删者的请求整体被拒；
    两个并发请求互指对方为保留者时恰好删掉一个。
14. 同一决定重复提交结果不变、`written` 为 0；相反决定覆盖。对已有待确认关系的一对提交 `same`，它变成版本级、类型 `manual`、
    证据字段不变，不再出现在待确认里；已是版本或可删的一对提交 `same`，关系不变。
    没有关系的一对判为 `same` 后：两本都没收藏时不出现在收藏夹重复页；其中一本被删或进回收站后，哪个页面都不再有这一组。
15. 重算途中画廊被改或被删，最终没有指向不存在画廊的关系，且结果与全量重建相同。
16. 作者键超过 `AUTHOR_BLOCK_LIMIT` 时写入 `author_skipped`、状态接口可见、有日志；跨过上限前后结果都与全量重建相同。
17. 工作进程中途被杀再启动，接着算且不重算已完成的画廊；进度接口的数字随之变化；列表接口在计算期间不触发计算。
18. 主仓里没有阈值常量和关系规则的副本。
19. 迁移升级、降级、再升级和 `alembic check` 通过；`gallery_fingerprints` 上没有引用 `revision` 的索引、`fillfactor` 为 70；
    `series_cloud_items.source` 升级后有、降级后没有，原有的行不丢；升级前就有的行升级后都是 `manual`，之后插入的行默认 `auto`。
    降级后 `user_settings` 里没有两项查重设置；导出、降级、升级、导回之后，没被旧版动过的库里四项人工数据一条不少。
    回退期间旧版重建出来的已删系列在导回后原样保留并列在 `returned_series`，导回不删任何系列；编号或匹配键对不上、导出时成员不足过半的系列不写入任何成员记录；导回重复执行结果不变。
20. 旧的忽略不丢：补导出错时扫描落库整体回滚，`dismissed` 行原样；旧代码写下的、没有决定的 `dismissed` 行，
    在下一次扫描落库或工作进程一轮之后决定齐全、状态仍是 `dismissed`；补导重复执行不产生新行。
21. `ALGO_VERSION` 变化后每个画廊的指纹都重读文件重算（`algo` 是新值，页面键和外观不是旧行原样留下的），关系随之重算。
    记成 `missing`、`unreadable` 的画廊过了重试间隔后重试，文件恢复后 `error` 清空、得到证据。
    磁盘上的页面与扫描记下的对不上时记 `unscanned`，不给 CRC 键。读不了的文件夹只由补 CRC 的队列重试，
    别的原因触发的重算不清它的错误、不推后它的重试时间。
    这两个用例里画廊的外观都是齐全的、`source_sig` 都没变（否则测不出跳过规则的问题）。
    文件夹补 CRC 时，排在前面的画廊一直读不了，后面的照样轮到。
22. 云端收藏：重算关系之后、云端那一步完成之前杀掉进程，重启后云端条目的关系与全量重建相同；
    云端条目的版本链晚到后，它与库内同链的画廊成为版本；扫描按钮在工作进程开着时让下一轮重跑这一步，关着时 409。
23. 外观：缩略图目录里只有 `.failed`、0 字节文件，或页面是纯色时，指纹不会每一轮都重算；
    文件换了而页数没变时，内容变了的页不采用旧缩略图，没变的页照常采用；之后签名没变而再次重算（多了一张缩略图、改了收藏）时，
    那些旧缩略图仍然不被采用。文件夹画廊只有签名变了（内容没变、文件没被改写，已有 CRC 键和齐全的外观）时，外观一页不丢；
    文件被改写过而内容没变（冷还原、压缩包解成文件夹）时，外观在补出 CRC 之后恢复；
    删掉文件夹前面的页之后，旧外观不随页号前移到别的页上。
    签名没变而再次重算时，文件夹已有的 CRC 键不被换成大小。缩略图目录列不出来的那一次不算看过，之后会再看。
24. 删除锁：持锁超过 60 秒后别的请求仍然拿不到锁；等不到锁时各入口按 13.4 的表返回——收藏移除没有调用云端，
    批量删除什么都没删，版本更新收尾按 13.4 的表处理；持锁连接断开后不再删任何文件（冷归档的三处除外）。
    归档删源、清源、还原删冷包等不到锁时跳过这次删除并写日志。
25. 查重删除 V 留 K 之后：V 所在的本地列表里有 K；V 的手动系列归属给了没有手动归属的 K；K 没有评分时得到 V 的；
    K 没有备注时得到 V 的备注，K 已有备注时 V 的接在后面，重复执行不会接两遍；K 的自建标签是两者的并集；
    阅读进度只在两者字节完全相同且 K 没有进度时转过去；转移出错时 V 没有被删。
26. 成员超过 100 个的组可以按组键整组忽略、恢复，写下的是每两个成员之间的决定；`member_count` 与此刻不符时 409、什么都不写。
    收藏夹状态接口的 `total` 仍是扫描进度的总数，组数在 `total_groups`。
27. 前端：查重删除按保留者字节数分批；请求超时后不报失败，重新拉列表。

## 11. 实现拆分

底座（迁移、模型）已在分支上。下表各批改的文件互不重叠；唯一例外是接口快照
`backend/docs/openapi.json` 与 `backend/tests/contract/golden/`：改了路由的批次各自重新生成，合入冲突时由协调者重新生成。
新路由的请求体模型写在各自的路由文件里，不放进 `app/schemas/__init__.py`（它归 B，只加两个配置字段）。
测试栈同一时间只给一个批次跑门禁。路径省略了前缀 `backend/galleryvault/`，测试在 `backend/tests/`。

| 批 | 内容 | 改的文件 | 依赖 | 断言 |
|---|---|---|---|---|
| 0 | 迁移与模型：五张表，`series_cloud_items.source`（已完成） | `backend/alembic/versions/0048_dedup_content.py`、`db/models.py`、`tests/test_alembic_0048.py` | 无 | 4、19 |
| A | 包 0.3.0：第 12 节的全部函数与常量，由原型移植；属性测试 | `gallery-dedup` 仓：`gallery_dedup/content.py`（新）、`gallery_dedup/__init__.py`（只加导出）、`tests/test_content.py`（新）、`pyproject.toml`、`README.md` | 无 | 1、2（大小提名）、3、4、5、6、7、14（`same` 的提升） |
| F | 系列（3.6、6.2、8.7）：作者闸门；重建按计划落库（手动成员只固定自己，用户动过的系列不删）；按 gid 的移除表；墓碑（成员 gid、交集规则）及其路由；云端成员的 `source`；版本并入（直接读 `duplicate_links`，跳过 `distinct` 的对）；版本更新时移除记录、墓碑成员、查重决定随 gid 迁移；作者的唯一取法 `gallery_authors` | `services/series.py`、`db/repositories/series.py`、`app/routers/series.py`、`db/repositories/galleries_transfer.py`（`transfer_user_data` 加移除记录、墓碑成员、`duplicate_decisions`）、`tests/test_series_plan.py`（新）、`tests/test_series_author_gate.py`（新）、`tests/test_gid_swap_transfer_pg.py`（加用例） | 0 | 6、8、9 |
| B | 指纹：读中央目录、现读页面键（`read_page_keys`，E、X、W 都用它）、缩略图哈希、标题键与作者键（作者用 F 的 `gallery_authors`）、5.2 全部内容（含删无效画廊的指纹行、出错重试、逐页比对旧键）、文件夹补 CRC；依赖升到 `gallery-dedup>=0.3.0`；两个配置项的字段（只校验取值） | `services/dedup/__init__.py`、`services/dedup/fingerprints.py`、`db/repositories/dedup_fingerprints.py`、`tests/test_dedup_fingerprints.py`（均新）、`backend/pyproject.toml`、`backend/requirements.txt`、`config.py`、`services/settings_service.py`、`app/schemas/__init__.py` | A、F | 2（回收再恢复）、16、21、23 |
| C | 关系：候选查询、5.3、云端收藏与摘要、清理；由关系和决定出组的读取函数；决定表的读写、补导、旧组状态派生（7.3 的数据层） | `services/dedup/links.py`、`services/dedup/views.py`、`db/repositories/dedup_links.py`、`db/repositories/dedup_decisions.py`、`tests/test_dedup_links.py`、`tests/test_dedup_views.py`、`tests/test_dedup_decisions_repo.py`（均新） | A；合入在 B 之后 | 2、6、14（`same` 的范围）、15、16、20、22 |
| E | 同 GID：扫描时算删除建议并随组落库、返回（入库选哪份不动）；副本复核函数 | `services/duplicate_resolver.py`、`services/dedup/copies.py`（新）、`db/repositories/galleries_ingest.py`（`sync_duplicates` 透传 `suggestion`）、`db/repositories/galleries_query.py`（`list_duplicates` 返回 `suggestion`）、`tests/test_duplicate_resolver.py`、`tests/test_dedup_copies.py`（新） | A、B | 7 |
| X | 删除：复核、用户数据转移、删除路由；删除锁及各入口取锁（13.4 的表） | `services/dedup/deletion.py`（新）、`db/repositories/dedup_transfer.py`（新）、`services/deletion.py`、`app/routers/duplicates_delete.py`（新）、`app/routers/__init__.py` 与 `app/main.py`（只注册新路由和 `LocalDeleteBusy` 的 409 处理）、`services/favorites_mutations.py`、`app/routers/galleries/delete.py`、`app/routers/galleries/listing.py`、`services/library/deletion.py`、`services/maintain/updates_finalize.py`、`services/cold/orchestrate.py`（这六个只加取锁）、`tests/test_dedup_deletion.py`、`tests/test_local_delete_lock.py`（均新） | A、B | 13、24、25 |
| W | 工作进程（含每轮补导）、进度、切换条件（改配置时的校验）、核对 | `services/dedup/worker.py`、`services/dedup/status.py`、`services/dedup/verify.py`（均新）、`app/lifespan.py`（只启动子进程）、`app/routers/settings.py`、`tests/test_dedup_worker.py`、`tests/test_dedup_status.py`（新） | B、C | 12、17、20、22 |
| D | 路由：8.2 到 8.6（8.5 除外），含同 GID `resolve` 的复核与取锁；7.3 在扫描落库和各忽略、恢复路由里的接线 | `app/routers/duplicates.py`、`app/routers/maintain/favorite_duplicates.py`、`services/duplicate_groups.py`、`services/duplicates.py`、`services/maintain/favorite_duplicates.py`、`db/repositories/duplicates.py`、`tests/test_duplicates_router.py`、`tests/test_dedup_decisions.py`（新）、`tests/test_dedup_engine_switch.py`（新） | C、E、W、X | 6、11、14、20、22、26 |
| G | 前端：8.8 | `frontend/src/api/duplicates.ts`、`api/series.ts`、`views/duplicates/`、`views/series/`、图库与收藏夹页的 `delete_busy` 提示、设置页、`locales/` | D、F、X | 27、界面流程 |
| H | 用评测脚本验收真实实现；检查主仓没有规则副本 | 不改主仓 | A 到 X 全部 | 1、2、3、10、18 |

不需要改、因此没有负责人的文件：`services/library/__init__.py`、`services/scan_worker.py`。删除建议在 `resolve_group` 里算
（副本的路径已经在 `Copy` 里），不看引擎，扫描不用多传参数；旧忽略的补导不放在启动步骤里（7.3），`lifespan.py` 只多启动一个子进程。

可并行的波次：A 与 F → B、C、E、X（B 先合入）→ W → D → G 与 H。主仓各批的测试文件除表中列出的以外不改别人的测试。
E 与 X 由同一个 worker 先后做。C、D、W 同一次上线，任何一批都不先于 D 进生产，D 上线之前不打开 `dedup_worker_enabled`（7.3）。

验收命令（主仓的在测试容器 `/app` 下跑，包的在包仓库根目录跑；`::` 后是期望）：

| 批 | 命令 :: 期望 |
|---|---|
| 0 | `alembic upgrade head && alembic downgrade 0047_update_confirmed_at && alembic upgrade head && alembic check` :: 退出码 0（19） |
| 0 | `pytest -q -p no:cacheprovider tests/test_alembic_0048.py -rs` :: 4 passed，0 skipped，含非可删级不能带 `redundant_gid` 的约束、指纹表没有引用 `revision` 的索引且 `fillfactor=70`、移除记录按 gid 且不随画廊行删除、`series_cloud_items.source`（现有行升级后为 `manual`，新行默认 `auto`）（4、19） |
| A | `pytest -q tests/test_content.py` :: 全部通过，含：换顺序与哈希种子结果相同（1）、大小提名的三种组合在 `candidate_pairs` 与 `relate` 里一致（2）、可删必被 `contains` 证实（3）、非可删不带 `redundant`（4）、两个不相交部分无关系（5）、`apply_decisions`（6）及 `same` 提升待确认（14）、`resolve_copies` 的各情形：完全相同、完整含残缺、重编码、各有独有页、没有 CRC（7） |
| A | `python -c "import gallery_dedup as g; print(g.ALGO_VERSION, g.AUTHOR_BLOCK_LIMIT)"` :: `1 1000` |
| F | `pytest -q -p no:cacheprovider tests/test_series_plan.py tests/test_series_author_gate.py tests/test_gid_swap_transfer_pg.py` :: 全部通过，断言 8 的各项各有用例，含移空后按键找回、墓碑成员随版本更新换 gid（8、9）、决定随版本更新复制（6） |
| B | `pytest -q -p no:cacheprovider tests/test_dedup_fingerprints.py` :: 全部通过，含作者键超限写入 `author_skipped`、跨限后全员 `revision` 变化（16）、回收后指纹行和关系被删而恢复后重建（2）、`algo` 变化使 `revision` 加 1、出错重试、文件夹补 CRC 不被读不了的画廊堵住（21）、外观不反复重算、换文件后不采用旧缩略图且之后重算也不采用、文件夹只有签名变时外观不丢、签名没变时 CRC 键不退回成大小（23）；断言 21 的两个用例用外观齐全的画廊 |
| C | `pytest -q -p no:cacheprovider tests/test_dedup_links.py tests/test_dedup_views.py tests/test_dedup_decisions_repo.py` :: 全部通过，含增量等于全量且候选对等于 `candidate_pairs`（2）、忽略后重算不再出现（6）、途中改删（15）、跨限前后等于全量（16）、补导幂等且只补缺的对（20）、写关系后云端摘要被清空、版本链晚到触发重算（22）、`same` 只在两侧都在范围内且有效时出组（14） |
| E | `pytest -q -p no:cacheprovider tests/test_duplicate_resolver.py tests/test_dedup_copies.py` :: 全部通过（7） |
| X | `pytest -q -p no:cacheprovider tests/test_dedup_deletion.py tests/test_local_delete_lock.py` :: 全部通过，含过期展示、多条、互相依赖、并发、有同 GID 其他副本时拒绝（13）、锁的各项，含冷归档删源等不到锁时保留源（24）、用户数据转移，含备注与自建标签（25） |
| W | `pytest -q -p no:cacheprovider tests/test_dedup_worker.py tests/test_dedup_status.py` :: 全部通过，含杀掉重启续跑、列表不触发计算（17）、`blockers` 逐项（12）、被跳过的作者键出现在状态里并有日志（16）、每轮补导（20）、在第 2、3 步之间杀掉后云端那一步照常跑（22） |
| D | `pytest -q -p no:cacheprovider tests/test_duplicates_router.py tests/test_dedup_decisions.py tests/test_dedup_engine_switch.py tests/contract` :: 全部通过，含引擎往返和旧行状态（11）、重复提交与 `same` 的提升（14）、新画廊只带来新的对（6）、补导出错时扫描落库回滚、旧代码写的忽略被保住（20）、扫描按钮（22）、按组键提交与 `total_groups`（26） |
| G | 前端单测（含删除分批与超时后重新拉列表，27）加查重、系列两条流程的定向 E2E :: 通过 |
| H | 评测分支（`ResidualBlood/gv-dedup-lab`，不合入）上 `python -m dedup_lab.evaluate --impl real` :: 退出码 0（1、2、3、10） |
| H | `grep -rnE "(LOOK_MATCH_BITS\|NEAR_RATIO\|MUTUAL_RATIO\|DENSE_[A-Z]+\|VISUAL_(STRONG\|WEAK)\|AUTHOR_BLOCK_LIMIT)\s*=" backend/galleryvault` :: 无输出（18） |
| 每批 | `ruff check galleryvault/ && lint-imports && alembic check` :: 退出码 0 |
| 合入前 | `pytest -q -n 2 -p no:cacheprovider --cov=galleryvault --cov-fail-under=45` :: 通过（协调者一批跑一次） |

包发版（PyPI）是对外可见动作，由负责人在 A 通过后做；发版前 B 到 X 用 A 分支的可编辑安装开发。

主仓服务对外的函数（评测脚本和各批之间靠这些名字对接，签名定了不改）：

```python
# services/series.py（F；作者的唯一取法，B 的作者键用它，3.6）
def gallery_authors(title: str | None, title_jpn: str | None, tags: Iterable[tuple[str, str]] | None) -> set[str]

# services/dedup/fingerprints.py
def read_page_keys(path: Path, storage_type: str) -> tuple[int, ...] | None             # 现读文件；读不出返回 None
async def refresh_fingerprints(session_factory, *, thumbs_root: Path, limit: int | None = None) -> int
    # 返回重算的画廊数；limit 只数重算成功的
async def fill_folder_checksums(session_factory, *, thumbs_root: Path, limit: int) -> int
    # 5.1 第 5 步：从队列里取至多 limit 个文件夹画廊读原图算 CRC，返回算成的个数
def item_evidence(row) -> dict[str, Any]
    # 指纹行到 make_item 参数的唯一转换；没有 CRC 的行只把页面大小交出去（4.1）
async def store_fingerprint(session, gallery_id: int, evidence: FingerprintInput) -> bool   # 变了返回 True，并使 revision 加 1
def paced(after_gallery) -> ContextManager[None]     # 工作进程用：其间每算完一个画廊就 await after_gallery(耗时秒数)（5.5 的心跳和 `folders` 阶段的限速）
async def gallery_done(started: float) -> None       # 指纹和关系的逐画廊循环在每个画廊之后调用；没有 paced 时什么都不做
@dataclass(frozen=True)
class FingerprintInput:        # 评测脚本用它直接灌入证据
    source_sig: str
    page_count: int
    page_keys: Sequence[int]
    keys_exact: bool
    looks: bytes
    looks_count: int           # 已取到外观的页数，含哈希为 0 的纯色页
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

# services/dedup/worker.py、status.py、verify.py（W；路由由 D 调）
async def supervise(enabled: Callable[[], bool], session_factory, *, command=None, tick: float = 5) -> None   # 后端里常驻，管子进程
def state_snapshot() -> dict[str, Any]                                                 # 8.2 的 worker 字段
async def switch_blockers(session, *, worker_enabled: bool) -> list[str]              # 7.2
async def engine_status(session, *, engine: str, worker_enabled: bool) -> dict[str, Any]   # 8.2 的响应体
async def start_verify(session_factory, *, worker_enabled: bool, spawn) -> str | None  # None 即已启动，否则是 8.2 的拒绝码
async def run_verify(session_factory, *, run_id: str) -> bool

# services/dedup/views.py
async def load_links(session, *, scope: Literal["library", "favorites"]) -> list[gallery_dedup.Link]
    # library：两侧都是有效本地画廊；favorites：两侧都在收藏夹（含只在云端的）。不叠加决定
async def load_decisions(session) -> dict[tuple[int, int], str]
async def load_groups(session, *, scope, status: Literal["open", "dismissed"]) -> list[gallery_dedup.Group]

# db/repositories/dedup_decisions.py
async def import_dismissed_groups(session, *, holding: int | None = None) -> int
    # 7.3 的补导；返回新写的对数，幂等。holding 给出时只补导成员含这个 gid 的旧组（版本更新用）
async def count_missing_dismissed_pairs(session) -> int      # import_pending、核对第 2 项
async def write_decisions(session, pairs: Iterable[tuple[int, int]], verdict: str, *, source: str = "user") -> int
async def revoke_decisions(session, pairs: Iterable[tuple[int, int]]) -> int
async def rederive_group_status(session, gids: Collection[int]) -> int   # 成员含这些 gid 的旧组按 7.3 重算 status

# services/dedup/deletion.py
async def delete_redundant(session_factory, items: Sequence[tuple[int, int]], *, remove_favorite: bool) -> list[DeleteResult]

# services/deletion.py
def local_delete_lock(*, timeout: float = DEDUP_DELETE_LOCK_TIMEOUT_S) -> AbstractAsyncContextManager[DeleteLock]
    # 13.4；同一任务内可重入；等不到抛 LocalDeleteBusy；DeleteLock.ensure_held() 在连接已断时抛 LocalDeleteLockLost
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
def page_sizes(page_keys: Sequence[int]) -> list[int]
    # 每页的大小：页面键的低 32 位。有 CRC 的键和没有 CRC 时放的页面大小都适用，所以两种画廊的大小可以互相比
def size_pair_keys(sizes: Sequence[int]) -> list[int]
    # 相邻两页大小的键，去重升序；任一为 0 的相邻对不出键
def look_hash(gray: bytes) -> int
    # gray：LOOK_GRID 尺寸的灰度像素，行优先，272 字节；长度不对抛 ValueError
def sampled_pages(page_count: int) -> list[int]
def band_keys(looks: Iterable[int]) -> list[int]
    # 抽样页哈希的分段键：段号 << 16 | 段值，去重升序。只取置位数在 BAND_MIN_POPCOUNT 与
    # BAND_BITS - BAND_MIN_POPCOUNT 之间（含两端）的段：近乎全 0 或全 1 的段在无关的页之间也相同。
    # 接近全黑全白的页（LOOK_MIN_POPCOUNT，两端对称）不出键
def title_tokens(title: str, title_jpn: str | None = None, gid: int | None = None) -> TitleTokens
    # stored：主核加前缀 "p:"、备选核加前缀 "a:"；lookup 保证「至少一方是主核」才匹配
def make_item(*, gid: int, title: str = "", title_jpn: str | None = None,
              authors: Collection[str] = (), page_count: int = 0,
              page_keys: Sequence[int] = (), exact_keys: bool = False,
              looks: bytes = b"", looks_count: int = 0,
              chain: int | None = None, favorited: bool = False) -> Item
    # looks 是每页 32 字节的拼接；按 DENSE_COMPLETE、DENSE_MAX_PAGES 决定 all_looks，按 sampled_pages 取抽样页
    # looks_count 由调用方给：已取到外观的页数，含哈希恰为 0 的纯色页；包不从 looks 里数非零项来判断齐全
def relate(a: Item, b: Item, *, skipped_authors: Collection[str] = (),
           cache: dict[int, Counter[int]] | None = None) -> Link | None
    # 3.1 的全部规则，含标题提名、同作者提名及其粗筛；结果只取决于 a、b 和 skipped_authors
    # 页面大小只在至少一方 exact_keys 为 False 时看，两边都经 page_sizes 取大小；双方都有 CRC 时不看
    # 可删、near、near_part 要求双方 page_keys 的个数等于 pages 且没有 0；不满足时字节证据最多给 REVIEW 的 partial
    # 全页比对要求双方可用的页都不少于 DENSE_MIN_USABLE（两边都查），否则按不能做全页比对处理
def candidate_pairs(items: Iterable[Item], *, skipped_authors: Collection[str] = ()) -> set[tuple[int, int]]
    # 3.7 六个来源的并集，内存版参考实现；大小来源的适用范围与 relate 相同
def contains(keeper_keys: Sequence[int], other_keys: Sequence[int]) -> bool
    # 两边都非空、都没有 0，且 other 的每个键（按重数）都在 keeper 里
def build_groups(links: Iterable[Link]) -> list[Group]
def apply_decisions(links: Iterable[Link], decisions: Mapping[tuple[int, int], str]) -> list[Link]
    # distinct 的对去掉。same 的对：没有关系时补一条 VERSION、kind="manual"；
    # 已有 REVIEW 关系时改成 VERSION、kind="manual"，shared、a_in_b、b_in_a、looks_matched、coverage 保留，
    # redundant、inside 为 None；已有 VERSION 或 DELETABLE 关系时原样返回
def find_duplicates(items: Iterable[Item], decisions: Mapping[tuple[int, int], str] | None = None, *,
                    skipped_authors: Collection[str] = ()) -> tuple[list[Link], list[Group]]
    # 内存里的全量版本：candidate_pairs → relate → apply_decisions → build_groups；供测试和评测对照
def resolve_copies(copies: Sequence[Sequence[int]]) -> tuple[int | None, list[int]]
    # 同 GID：返回保留者下标和可删下标；没有包含全部副本的那一份时返回 (None, [])
    # 几份完全相同时保留者是传入顺序里的第一份；调用方把 duplicate_policy 的胜者放最前、其余按路径排序（3.4）
```

`relate`、`contains`、`resolve_copies` 判「包含」用的是同一段代码。全部函数对同样的输入给出同样的输出，
不依赖输入顺序和进程哈希种子。

## 13. 删除前复核

展示行是过去某一刻的计算结果，可能已经过期。用户点删除时，服务端只按**此刻的文件**判断，
`duplicate_links` 和请求里带来的任何展示信息都不作依据，只用来知道用户想删哪个、想留哪个。

### 13.1 单条：删 V 留 K

1. V、K 都是有效本地画廊，文件都在（否则 `gallery_missing` / `keeper_missing`）。
   V 的 gid 在同 GID 副本组里还有主路径以外的副本（`duplicate_copies_for_gid`）→ `has_copies`（确认已经不在的副本不算：
   向上最近的现存目录非空且在扫描根之内才算确认，挂载点为空、权限或读盘错误一律照旧拒绝。
   离线盘的挂载点里还有别的文件时会误认作消失：接受，后果只是盘回来后那份副本重新入库，不丢文件）：
   复核只读得到主路径那一份，别的副本没有复核过，不能连带删；留着不删的话，下次扫描 V 又会入库。
   用户先在「重复副本」页处理完再来。
2. 现读 K 的文件：压缩包打开并整包校验（`ZipFile.testzip()`，流式，等于把 K 完整读一遍），
   得到每页的页面键；文件夹逐个文件读出算 CRC。打不开或校验失败 → `keeper_unreadable`。
3. 现读 V 的页面键（压缩包读中央目录即可；文件夹读文件）。读不出 → `gallery_unreadable`。
4. K 的文件依赖 V 的文件 → `same_file`：任一方是软链、一方在另一方的目录里、K 里有软链、两边有文件是同一个硬链接，
   路径读不出时也按有牵连算。删 V 会把 K 的内容一起带走或架空。
   `gallery_dedup.contains(K 的键, V 的键)` 不成立 → `not_contained`。页面之外的文件，V 有而 K 没有相同内容的 → `extra_files`。
   只有本项目自己写的三种文件可以不在 K 里，且只认副本根目录下、名字完全一致、内容是本项目写得出来的
   （`services/dedup/regenerable.py`）：`.galleryvault.json`（只有本项目写的键和值的形状）、
   `.ehviewer`（下载器写的格式，阅读起始页为 0）、`ComicInfo.xml`（只有 `Title`、`PageCount`、`Writer`、`Genre`、`Web`，
   没有属性、嵌套、注释或另排的版式）。只改字段值、格式不变的手工修改认不出来。
   其余文件一律不猜，客户端的元数据、缩略图、系统文件都要 K 里有相同内容；额外的 `cover.*` 就是一页。
   ZIP 的归档注释和成员注释（ComicBookInfo 标签就写在归档注释里）非空时同样算 V 的内容：K 在归档上、
   或同名成员上有相同注释才放行，否则 `extra_files`，名字写「压缩包注释」。

能复核的只有 ZIP/CBZ 和文件夹，V 或 K 是别的格式时按读不出拒绝，`detail.message` 为「格式不支持」。
ZIP64（超过约 2 GiB 或 65535 个成员时才会用到）不支持，同样按读不出拒绝，`detail.message` 为「压缩包过大，暂不支持」。
ZIP 的中央目录必须正好结束在文件末尾、条目数与结尾记录一致、第一个成员从偏移 0 开始（否则 `zipfile`
会把截断或尾部追加过的文件当成完整的）；出现同名成员也按读不出处理。
5. 复核可能持续很久，结束后把前提再查一遍：K、V 仍是原来那一行、原来那个路径上的有效本地画廊（否则 `keeper_missing` / `gallery_missing`），
   V 仍然没有其他副本（否则 `has_copies`），K、V 的文件自读取以来没有变过（路径下每个文件的大小、修改时间等，
   否则 `keeper_unreadable` / `gallery_unreadable`）。
6. 确认仍持有删除锁（13.4）。`remove_favorite=true` 时从云端收藏夹移除 V；云端没确认成功 → `cloud_failed`，本地不动；
   云端已移除而本地收藏记录没写成 → `favorite_sync_failed`，不删。
7. 把 V 的用户数据转给 K（13.5）；出错 → `transfer_failed`，不删。
8. 删之前把第 5 步的检查再做一遍，不通过 → `failed` / `delete_failed`，不删（此时云端可能已经移除、用户数据已经转移，
   `detail` 里照 8.5 带 `cloud_removed`）。
9. 调用现有的 `delete_galleries_local` 删 V：`delete_files=True`，`delete_all_copies` 固定为 `False`。
   没删干净时按 8.5 的 `detail.files` 说明留下了什么；文件原样没动的，画廊恢复成删除前的状态，可以直接重试。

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

### 13.4 删除锁与同 GID 副本

一把 PostgreSQL 会话级咨询锁（键固定），由 `services/deletion.py::local_delete_lock()` 取放：

- 用一条**专用连接**持锁，AUTOCOMMIT，不在事务里。不能用请求自己的会话：它带 `lock_timeout`（接口 5 秒、后台 10 秒），
  在上面等不到 30 秒；它还带 `idle_in_transaction_session_timeout`（60 秒），持锁期间停在一个打开的事务里，
  整包校验一超过 60 秒连接就被杀，锁随之释放而没有人知道。
- 取锁用 `pg_try_advisory_lock` 轮询（间隔 `DEDUP_DELETE_LOCK_POLL_S = 0.25` 秒），
  到 `DEDUP_DELETE_LOCK_TIMEOUT_S = 30` 秒仍拿不到抛 `LocalDeleteBusy`，不排长队；`finally` 里解锁并关连接。
- 查重删除、版本更新收尾和 `delete_galleries_local` 在每次真正删文件之前在持锁连接上确认仍持锁：
  在那条连接上查 `pg_locks` 里本连接的这把咨询锁，查询失败（连接断了）或查不到都算锁已经丢了，停止删除。
  查重删除里这一条及其后各条返回 `failed` / `lock_lost`，其他入口按删除失败处理。
- 同一个任务内可重入（用 `ContextVar` 记着已经持有）：外层拿到锁后再调用 `delete_galleries_local`，里层不再取。
  `ContextVar` 里记的是持锁的任务和锁对象，重入要求是同一个任务、锁还没放：子任务会继承上下文，
  只记一个布尔值的话，父任务放了锁之后子任务还以为自己持有。

在锁内的入口，以及等不到锁时的结果（接口一律 409 `delete_busy`，格式按 8.1）：

| 入口 | 取锁的位置 | 等不到锁 |
|---|---|---|
| 查重删除（8.5） | 形式检查之后、第一条复核之前，到最后一条删完 | 409，什么都没动 |
| 同 GID 副本 `resolve`，`delete_others=true` | 复核之前，到删完 | 409，什么都没动 |
| `POST /api/favorites/remove` 带 `delete_local` 或 `delete_files` | **云端移除之前**，到本地删完 | 409，云端没动。现在的顺序是云端移除成功后才进本地删除，在那里等不到锁会留下「云端已移除、本地没删」 |
| 图库的单个删除、批量删除、按筛选删除、清空回收站、移进回收站（都经 `delete_galleries_local`） | 整个请求取一次，在第一块之前 | 409，什么都没动。不按块取锁：中途等不到会丢掉已删部分的结果和日志 |
| 版本更新收尾（`updates_finalize`：换行、删旧版文件） | 收尾事务开始之前 | 记录状态不变。点过「更新选中」的行（`confirmed_at` 非空）改写 `error_message`：`downloading` 的提示会重试（后台收尾循环下次做），其他状态（没有下载任务，循环不会回来）提示重新执行；没点过的行保留原提示，不能盖掉「仅标题匹配」一类的说明（`finalize_gallery_update`）。记录已不在或已被忽略时不写提示，按已撤回返回。取到锁之后依次锁更新记录、旧画廊行、新画廊行，再做线上 `0047_update_confirmed_at` 那批的授权检查和身份复核（未确认或画廊已换身份的不替换、不删旧副本） |
| 冷归档成功后删 SSD 上的源（`_do_archive_locked`） | 删源之前 | 保留源，写一条 `WARNING` 日志 |
| 归档源清理（批量归档收尾与手动任务） | 整趟清理持有一次（清理在工作线程里跑完，不按目录取放） | 跳过这一趟，写一条 `WARNING` 日志 |
| 冷还原删冷包 | 删冷包之前 | 保留冷包，写一条 `WARNING` 日志，还原照常成功 |

冷归档这三处在本规格里只加锁，跳过的删除不排队、不重试（第 9 节）。
能不能删由冷归档自己的判断决定（`services/cold/verify.py::may_delete_copy`：要删的那份每一页都在留下的那份里
（大小和 CRC32 相同）、其余文件也在或能重新生成才删，读不出就不删），不在本规格内。判断和删除在工作线程里做（`asyncio.to_thread`），锁包在外层，
所以读文件期间锁一直持有。归档删源等不到锁而留下的源，由用户在「重复副本」页处理。
归档删源、清理（逐个源目录）、还原删冷包也要在判断通过后、删除前确认持锁，丢锁就保留文件并停下，写一条 `WARNING` 日志。
归档删源在进工作线程前确认（`_do_archive_locked`），之后统计大小和删除期间断连不会被发现；清理和还原删冷包在线程里紧接删除前确认
（`DeleteLock.ensure_held_from_thread`），只剩删除本身这一段。
清理任务运行期间别的删除会等到超时返回 `delete_busy`。

不在保证内，这些路径删、改本地文件时不取这把锁：下载入库时替换同一 gid 的旧副本
（`ingest_pump` 的 `remove_superseded_copy`、`prune_merged_stale_pages`、`collapse_same_stem_pages`）、
下载器把新页合并进已有目录。它们做的是同一个 gid 自己的文件换新，不是按用户的选择删画廊。
复核期间或复核之后，保留者 K 的文件被这些路径改写的话，删除前的文件状态比对挡得住：查重删除在删 V 前紧接着比对
K、V（`services/dedup/deletion.py::delete_reviewed`），`resolve` 每删一份前比对保留的那份和这一份
（`app/routers/duplicates.py::_delete_if_unchanged`），变了就不删。挡不住的只有比对完到删完这一段里的改写。

- 两个请求「删 A 留 B」「删 B 留 A」并发时，后拿到锁的那个在第 1 步发现 B（或 A）已经不在，`keeper_missing`，恰好删掉一个。
  普通删除与查重删除并发时也不会出现「复核通过之后保留者被别的请求删掉」。
- 同 GID 副本（`POST /api/scan/duplicates/{gid}/resolve`，`delete_others=true`）：两种引擎下都先取锁，
  再查保留的那份是否依赖要删的某一份（软链、嵌套、硬链接，判断不了也算依赖），是则 409 `same_file`，什么都不删，没有例外。
  路径按库里存的原样比较，不先解析软链。标题引擎到此为止，不做内容复核。
  内容引擎下接着现读用户选定保留的那份和其余各份的页面键；
  保留的那份读不出 → 409 `keeper_unreadable`，没有例外；复核期间文件变成了依赖关系 → 409 `same_file`；
  其余某份不被包含 → 409 `not_contained`，列出每份缺的页数（读不出的那份按它的全部页数算），什么都不删。
  用户看到缺页数后带 `confirm_not_contained=true` 重发，才按用户的选择删。保留这个出口的理由：
  同一 gid 的两份副本内容不同（重编码）时，用户需要一个删掉其中一份的办法；跨 GID 没有这个需要。
- 已知限度：重扫入库改了某画廊的身份、同时它的版本更新正在收尾时，两边行锁顺序相反（入库先锁画廊行，再经
  `withdraw_confirmations` 锁更新记录；收尾先锁更新记录，再锁画廊行），数据库判死锁并中止其中一方。
  中止的事务整体回滚，不会误删。

### 13.5 删 V 时把用户数据转给 K

13.1 第 7 步，一个数据库事务，提交之后才删 V：

| 数据 | 规则 |
|---|---|
| 本地列表 | V 所在的每个列表都加上 K（现有的 `local_list_items_transfer_stmt`，已经在的不重复） |
| 手动系列归属 | V 的 `series_items` 行是 `source='manual'` 时转给 K：K 没有成员行或只有 `auto` 行时写入，K 已有 `manual` 行时留 K 的。冲突规则与现有的 `series_items_transfer_stmt` 相同，只是不带 V 的 `auto` 行。K 的 gid 在该系列有移除记录（`series_item_removals` 或 `series_cloud_exclusions`）时不转 |
| 评分 | K 的 `local_rating` 为空时取 V 的 |
| 备注 | K 的 `local_note` 为空时取 V 的；K 已有备注、且其中没有与 V 的备注逐行完全相同的连续段时，把 V 的接在后面（换行分隔），所以重复执行不会接两遍；按整行比较，「好看」不算已包含在「不好看，删」里 |
| 自建标签 | `local` 命名空间的标签取两者的并集：V 有而 K 没有的加给 K |
| 阅读进度 | 只在两者的页面序列逐页相同（顺序也相同）且 K 没有进度行时，把 V 的进度给 K（现有的 `reading_progress_transfer_stmt`）。否则页号对不上，不转 |

不转：阅读历史、在线阅读进度、自动系列归属、全局系列排除（第 9 节）。
任一条语句出错，事务回滚，这一条的结果是 `failed` / `transfer_failed`，V 不删。
转移提交之后删除失败时，K 已经多了这些归属而 V 还在；重试删除即可，转移重复执行结果不变。
语句写在 `db/repositories/dedup_transfer.py`，复用 `galleries_transfer.py` 里现有的构造函数，不改那个文件
（它的 `transfer_user_data` 是版本更新用的整体搬迁，归 F）。
