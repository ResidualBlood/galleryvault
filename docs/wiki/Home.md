# GalleryVault 文档

> **中文** · [English](Home-EN)

GalleryVault 是面向 Ehviewer 导出目录的自托管画廊库。文件、索引与收藏关系保存在本机或 NAS。系统支持扫描 `<gid>-标题/` 目录与 SpiderInfo 元数据。未配置 Cookie 时可作为本地画廊库使用；配置 Cookie 后可使用在线发现、收藏夹同步、画廊下载与更新检测。功能说明见 [功能特性](Features)。

---

## 快速运行

```bash
mkdir galleryvault && cd galleryvault
curl -fsSL https://raw.githubusercontent.com/ResidualBlood/galleryvault/main/docker-compose.yml -o docker-compose.yml
docker compose up -d
```

- 访问：`http://<主机IP>:8000`
- 默认密码：`p1a2s3s4`（登录后进入 `#/browse`，使用默认密码时登录页与设置页会提示改密；首次配置向导可手动打开 `#/welcome`）
- 数据目录：`./library`、`./downloads`、`./db-data`、`./cache`

---

## 功能概要

- 本地能力：直接挂载 Ehviewer `<gid>-标题/` 目录、CBZ、7z（提取图片）与 PDF 文件；读取 SpiderInfo 与 sidecar 元数据，无需提前解压或批量重命名。
- 联网能力（需要配置 Cookie）：提供在线浏览与在线阅读（浏览器直连 H@H，代理可按设备回退）、十个收藏夹同步、逐页与官方 Archive 整包下载、重传更新检测与换 GID 迁移。
- 维护与归档：提供同 GID 重复副本清理、收藏夹查重、跨 GID 重复清理（支持标题引擎与可选按页面内容三分区查重）、系列卡片与详情管理、缺页与坏图体检、多盘冷库 CBZ 归档。
- 阅读与扩展：内置 RTL、双页、条漫阅读器与跟随动态图帧时长的幻灯片播放；支持 OPDS 协议、数据库敏感字段静态加密与 Telegram Bot 远程控制。

下载文件保存至 `downloads/` 目录；冷归档保存至配置的 `archive_roots` 目录。详细说明见 [功能特性](Features)。

---

## 上手路径

### A. 已有 Ehviewer 目录
1. 在 compose 文件中把宿主机目录挂载至 backend 容器（例如 `/data/Ehviewer:/Ehviewer:ro`）。
2. 打开 **设置 → 资料库**，将容器内挂载路径添加到库根目录并保存（会要求输入当前管理员密码确认）。
3. 进入 **本机库**（`#/library`）点击 **扫描库**。
4. 详情见 [兼容格式](Compatibility) 与 [画廊库](Library#画廊库library)。

### B. 同步收藏夹
1. 打开 **设置 → E-Hentai 站点与网络**，填写 Cookie 并点击 **测试登录** 验证状态。
2. 进入 **收藏**（`#/favorites`），启用目标文件夹并选择增量下载或仅监控模式。
3. 详情见 [收藏夹](Favorites#收藏夹favorites) 与 [下载](Downloads)。

### C. 去重与换 GID
1. 进入 **维护中心 → 收藏夹重复**（`#/duplicates/favorites`）或 **跨 GID 重复**（`#/duplicates/cross-gid`）清理重复项目；如需按页面内容查重，在 **设置 → 资料库** 启用后台页面比对并通过核对后切换。
2. 在导航点击 **更新**（`#/updates`）检测重传画廊并迁移状态。
3. 详情见 [库维护](Manage#重复副本与查重duplicates) 与 [更新画廊](Favorites#更新画廊updates)。

### D. 冷归档
1. 在 compose 中挂载归档存储卷，并在 **设置 → 归档与冷存储** 中配置 `archive_roots`（冷存储目录）。
2. 进入 **维护中心 → 归档**（`#/archive`）执行归档；归档完成后可通过设置页面存储表格清理已归档源目录。
3. 详情见 [部署指南](Deployment) 与 [冷库归档](Manage#冷库归档archive)。

### E. 系列与缺页
1. 访问导航 **系列**（`#/series`）查看同系列作品卡片并进入系列详情页。
2. 进入 **维护中心 → 完整性**（`#/integrity`）执行画廊完整性扫描与下载补页。
3. 详情见 [系列作品](Library#系列作品series-与-seriesid) 与 [缺页体检](Manage#缺页体检integrity)。

---

## 文档索引

分册见左侧导航；常用入口：[使用指南](Usage)、[功能特性](Features)、[部署指南](Deployment)。

- [前端开发与构建](Frontend-Development) — 前端架构、开发 / 构建 / 测试命令与设计规范入口
- 后端开发指南与 API 参考由 `backend/docs/DEVELOPMENT.md`、`backend/docs/API.md` 生成，分别发布为 wiki 的 `Development` 与 `API` 页。

---

## 许可

[MIT License](https://github.com/ResidualBlood/galleryvault/blob/main/LICENSE)
