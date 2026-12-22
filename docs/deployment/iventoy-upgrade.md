# iVentoy 现场升级与回退记录

## 1.0.52 专业版（2026-12-22）

中心从 **1.0.51 Pro** 升级到 **1.0.52 Pro**，Ventoy Center 继续运行 **`0.3.0-alpha.85`**。安装包 `iventoy-1.0.52-linux-x86_64-pro.tar.gz`（`28,056,785` B）本机与上传后 SHA-256 一致（`3b8cec512476de89be0fe73e2b45c35d148ef6321304d827f9c273d1df488dd0`），`iventoy.sh` 与 `lib/update.sh` 相对 `1.0.51` 零差异；专业版程序包与授权文件仅保存在私有服务器。

确认无活动安装任务与已建立 PXE/HTTP/iSCSI 连接后，原地保留 `/home/ventoy-center/iventoy` 根目录 inode、`iso/`、`user/`、`tools/`、`nvidia/`、`repo/`、`log/`、`data/config.dat` 及 `data/iventoy.lic`（避免影响 `ventoy-center.service` 的 `ReadWritePaths` 绑定挂载），仅原子替换程序目录（`lib/`、`doc/`、`driver/`、`version.txt`、`iventoy.sh`）及随包静态文件。首次演练因 `sysinfo.uuid` 实为每次进程启动随机生成的会话标识而触发自动回退（验证回退至 `1.0.51 Pro` 恢复正常）；修正断言后二次切换一次通过：

- 启动日志确认 `iVentoy 1.0.52 Linux x86_64 (Pro Edition) is running now ...`，`edition=1`、`program_type=1`、`status=running`。
- `get_config_all` 旧键零删除、零变更，仅新增默认关闭字段 `non_pxe_dhcp: false`（与[官方更新记录](https://www.iventoy.com/cn/doc_news.html)一致）。
- **66 个镜像**原生绑定、**68 个 `iso/` 文件**元数据（inode/大小/mtime）、**121 个 `user/` 文件**与 **29 个 `tools/` 文件**摘要及权限、`data/iventoy.lic` 摘要、IPv4/IPv6 所选接口及 `matrix_boot: []` 全部逐项核对一致；`POST /api/operations/audit` 返回 `ok: true`、**`55/55` 入口通过**（`entries_bad: []`）。
- 已知既有日志提示：`DHCP6` 报 `Failed to bind DHCPv6 proxy socket to 4011 error=98`（与升级前 `1.0.51` 行为完全一致）。
- 私有备份与验收目录：`/home/ventoy-center/operations/iventoy52-20261222/`（含 `backup-1.0.51-pro/`、`before.json`、`upgrade-acceptance.json`）。回退前确认无活动安装与客户端连接，停止 `iventoy.service` 后从 `backup-1.0.51-pro/` 恢复成套程序及 `config.dat.stopped` 并重启核验。本次完成服务、授权与绑定验收，实机 PXE 安装待复测。

## 1.0.51 专业版（2026-12-01）

中心从 **1.0.50 Pro** 升级到 **1.0.51 Pro**。升级前在隔离环境读取
新版原生 API，确认旧配置字段一致。切换后核验专业版授权、IPv4／IPv6
启动接口、60 个镜像和 53 个 Linux 手动／自动共享入口。ISO、用户脚本、
注入包和 tools 通过回读校验，保留了上一版程序及原生配置用于回退。

新版新增的 IPv4／IPv6 HTTPS Boot 和 ARM64 Secure Boot 保持默认关闭。
本次完成服务和配置验收，实机安装待复测。
[官方更新记录](https://www.iventoy.com/cn/doc_news.html)

## 1.0.50 专业版（2026-11-23）

中心已从 **1.0.49 Pro** 升级到 **1.0.50 Pro**，Ventoy Center 继续运行
**0.3.0-alpha.64**。Linux x86_64 Pro 安装包上传前后的 SHA-256 一致。

确认没有进行中的安装任务或镜像连接后，备份原生配置及专业版授权，
在独立目录准备新版，然后切换到原运行目录。
升级后核验专业版授权、PXE 运行状态、60 个镜像的原生配置及 53 个 Linux
手动／自动共享入口。ISO 和仓库文件的元数据、用户脚本、注入包、tools 文件、
管理端程序及配置均通过回读比对。本轮验收覆盖服务和绑定，实机重装待复测。

首次切换因新版原生 API 的字段变化触发自动回退，旧版服务及绑定通过回读。
第二次切换逐项处理已核实的差异。旧 `ipxe_embed_script` 为关闭状态，
新版接口移除该字段并返回关闭状态的 `ipxe_fast_boot` 和 `ipxe_fast_boot6`。
`dhcp6_mode` 为 0，各镜像的 `http_prefix6` 为空，IPv4 PXE 的原有设置和绑定
通过严格比对。IPv6 PXE 和 HTTP Boot 是上游此次新增功能。
[官方更新记录](https://www.iventoy.com/en/doc_news.html)

回退资料包括原版本程序、原生配置快照和验收结果。回退前检查 PXE 是否空闲，
将当前 ISO、tools 和 repo 切换回同一运行目录，并核对授权及所有镜像绑定。

## 1.0.49 专业版（2026-10-31）

中心 `192.168.1.2` 已从 1.0.48 Pro 升级为 **1.0.49 Pro**，管理端继续运行 `0.3.0-alpha.49`。用户提供的 `iventoy-1.0.49-linux-x86_64-pro.tar.gz` 为 24,774,685 字节，本机和服务器 SHA-256 均为 `a7da5beb41c528b79fb398eb52b6b376bb372dd0cd4d7d8991250338c448d322`。专业版包、许可证和私有配置不进入公开仓库。

确认没有活动安装任务或网络镜像连接后，在独立目录准备新程序，保存停服前稳定的 `config.dat` 及原生接口快照，短暂停止服务后切换到原路径 `/home/ventoy-center/iventoy`。ISO、tools 和 repo 整体迁移；用户脚本及注入包保留内容、所有者和权限。新服务启动日志确认专业版授权有效，两个服务均为 active，原生 PXE 为 running。

升级后逐项核对 59 个镜像的全部原生配置，以及 52 个 Linux 共享手动／自动入口的脚本、注入包、默认选择和超时；全部与升级前一致。全局配置含 DHCP ProxyNet（4）、Secure Boot（0）保持；ISO inode/大小/修改时间、用户文件和 tools 的内容摘要核对一致。管理端程序及配置未修改。本次完成服务和配置验收，没有重装客户端；完整实机安装由用户继续验收。

私有升级目录为 `/home/ventoy-center/e610-pxe-media-20261023/iventoy49-20261031/`，其中 `upgrade-acceptance.json` 保存核验结果，`backup/native-config.dat` 和 `backup/before.json` 保存稳定配置及接口快照，`backup/iventoy-1.0.48-pro/` 保存旧程序。回退前先确认无活动安装并核对之后的配置变更，成套恢复程序与有效配置，恢复当前 ISO/tools/repo 的原路径，再检查授权、网络状态及全部镜像绑定；不要用历史管理端状态覆盖后续任务。

## 1.0.48 专业版（2026-10-28）

已从 1.0.47 Pro 升级到 **1.0.48 Pro**，路径仍为 `/home/ventoy-center/iventoy`。用户提供的 Linux x86_64 专业版包位于 `/root`，大小 24,771,582 字节，SHA-256 为 `fbac78b6f36709587e05d32c4f951691884590360bd426d09a891619c6405081`。许可与程序包继续只保存在私有服务器。

用户确认三台客户端均退出安装器后完成切换。核验专业版运行状态、许可、59 个现有 ISO 路径、52 个 Linux 共享入口的脚本绑定、用户脚本及 tools 文件；ISO 的 inode、大小和修改时间保持一致。1.0.48 原生界面不再保存旧的 `def_page_lang: 0` 字段，其余全局配置核对一致。早期升级验收未通过时已恢复旧版，没有把失败尝试视为成功。

最终备份为 `/home/ventoy-center/upgrade-iventoy-1.0.48-published/switch-20261028-144938/iventoy-1.0.47-pro`，验收为其上级工作目录的 `upgrade-acceptance.json`。回退仍应先确认没有正在使用网络镜像的客户端，恢复成套程序与配置，再核对绑定和许可；不能只替换版本号或某个可执行文件。

版本与流程依据：[官方更新记录](https://www.iventoy.com/en/doc_news.html)、[官方升级说明](https://www.iventoy.com/en/doc_update.html)。这项升级核验不等于所有主板均完成重新安装；安装兼容性范围见 [Linux 平台检查](linux-platform-checks.md)。

## 1.0.47 专业版（2026-10-23）

现场已从 1.0.45 Pro 升级为 **1.0.47 Pro**，保留运行路径 `/home/ventoy-center/iventoy`。使用用户提供的 `iventoy-1.0.47-linux-x86_64-pro.tar.gz`，本机与上传后 SHA-256 均为 `419dcd591e936f157524729e3ce1589c0821ee02f13e60914d2479691d895ea6`。专业版文件与许可证不纳入公开仓库。

在用户授权清理关机测试机 `.235` 的残留镜像连接并短暂停服后，按[官方升级说明](https://www.iventoy.com/en/doc_update.html)使用独立新程序目录，迁移配置、许可证、用户脚本与 ISO。当前启动日志确认专业版许可校验成功；许可文件摘要、90 个原有镜像路径、所有原有绑定及全局参数核对一致，ISO inode/大小/修改时间与用户文件摘要、权限、所有者保持不变。

原生页面 `http://192.168.1.2:26000` 显示 iVentoy Pro / Version 1.0.47；管理端 `https://192.168.1.2:26080` 可访问，两个服务均正常运行。升级时管理端为 alpha.23，随后单独发布 alpha.24：当前目录为 100 个路径，含 39 个自动入口；54 个普通 Linux ISO 已绑定手动配置包预置。2026-10-24，`.235` 又通过 Ubuntu 22.04.3 真实 PXE 双盘 RAID1+LVM 安装及两次硬盘启动检查，范围和首次同步状态见[当前进度](../development/progress.md)。

升级备份：`/home/ventoy-center/upgrade-iventoy-1.0.47/switch-20261023-200216/`，内含 `iventoy-1.0.45-pro/`；升级验收记录为同级 `upgrade-acceptance.json`。验证器已兼容 1.0.47 不再返回旧许可存在字段的变化，启动日志与实际专业版状态共同核验。升级阶段的回退恢复旧版也已实际验证。

需要回退时先检查当前活动任务与镜像连接，并备份现状；使用上述匹配的旧程序和配置恢复，再重新核对服务、许可证、绑定和全局参数。此升级备份早于 alpha.24 的菜单发布，不能直接用旧管理端状态覆盖之后的任务或丢弃新增绑定。ISO 硬链接备份不属于独立的镜像内容备份。

## 1.0.45 历史升级（2026-10-15）

2026-10-15，Rocky Linux 9.8 装机服务器的 iVentoy 先从 1.0.44 免费版升级到 1.0.45 免费版，同日再安装配套专业版程序包并注册授权，当时为 **1.0.45 专业版**；升级当时 Ventoy Center 为 `0.3.0-alpha.8`，10 月 16 日更新至 `0.3.0-alpha.10`。

2026-10-16，运行目录已迁移为 **`/home/ventoy-center/iventoy`**。下文 10 月 15 日的版本目录仅用于说明当时的升级过程与回退资料。

同日，Rocky 9.2 已在 1.0.45 Pro 下完成无人值守安装、自动硬盘启动、登录、完成回报、保留盘检查和第二次正常重启，见 [Rocky 9 客户端验收](rocky9-client.md)。CentOS 7.9、Rocky 8.10、Ubuntu 22.04.3 的已有实装证据仍来自升级前的 1.0.44。

## 来源与迁移方式

使用 [iVentoy 官方 1.0.45 发布包](https://github.com/ventoy/PXE/releases/tag/v1.0.45)：`iventoy-1.0.45-linux-x86_64-free.tar.gz`，24,725,069 字节，SHA-256 为 `c7a94e1170d5b20eda7a16ac1308a00906b35d91f4488ffbe5ae6f9e40791f63`，与官方 GitHub 资产摘要一致。

按[官方升级说明](https://www.iventoy.com/en/doc_update.html)，先解压到独立目录，再迁移 `data/config.dat`、镜像和本站用户脚本，没有将新程序覆盖解压到旧程序目录。ISO 通过同一文件系统的硬链接迁移，不复制数百 GB 内容；旧版程序、配置和脚本独立保留。

由于管理端、systemd 和已有任务绑定使用绝对路径，切换时将新版本目录置于原运行路径 `/home/ventoy-center/iventoy-1.0.44`。目录名保留历史版本号，实际运行程序和后台版本均为 **1.0.45**。运行路径不是符号链接。

切换前确认没有待启动或安装中的管理端任务，测试机仍运行已验收的硬盘 Ubuntu，未持有网络镜像。短暂停止 iVentoy 与管理端后备份配置、切换目录并重新启动；管理端重启也刷新了 systemd 对 ISO 和脚本目录的挂载。没有重新安装客户端或修改 fyhocsys / sckocstp。

## 免费版升级后检查

- iVentoy 页面及启动日志显示 `1.0.45 Linux x86_64 (Free Edition)`；运行进程对应已校验的新二进制。
- 59 个镜像入口与升级前一致，文件 inode、大小及权限在迁移时核对一致；40 个用户文件的 SHA-256 一致。
- 23 项已有页面参数一致，包含 ProxyNet、Standard Secure Boot、服务端口及空的全局默认镜像。
- Ubuntu 22.04.3 专属任务的 user-data、注入包路径、脚本编号 1 与 5 秒超时绑定保持有效。
- 1.0.45 新增参数使用其默认值，包括 TFTP 最大块 1468 字节和目录过滤。新版本自行保存配置，因此升级后的 `config.dat` 不要求与旧版逐字一致；原始旧版配置保留在回退目录。
- iVentoy 与管理端均正常运行且保持开机启动，管理端任务状态文件未变，HTTPS 管理接口可正常读取 iVentoy 文件状态。
- 管理页面仍为 `https://192.168.1.2:26080`，iVentoy 页面仍为 `http://192.168.1.2:26000`。

本次完成软件升级与服务、配置检查。CentOS 7.9、Rocky 8.10、Ubuntu Server 22.04.3 的完整实装证据来自 **iVentoy 1.0.44**；未在 1.0.45 下重新清盘实装。官方此次包含 Ubuntu Server cloud-init 修复，本站任务注入包继续保留，不能在未复测前直接移除。

## 同日专业版注册

使用用户提供的 `iventoy-1.0.45-linux-x86_64-pro.tar.gz` 与 `iventoy.lic`。按[官方授权说明](https://www.iventoy.com/cn/doc_edition.html)，授权文件必须与专业版程序包配套，不能直接激活免费版。程序包 SHA-256 与用户提供的同目录 `sha256.txt` 一致，上传后再次核对通过。

在独立目录解压专业版后迁移配置、用户脚本和 ISO 硬链接，将授权文件置于 `data/iventoy.lic`，权限为 root 所有、`0600`。确认没有安装任务或网络镜像使用者后，短暂停止两个服务并切换到原运行路径，再启动 iVentoy 和管理端。

注册与迁移检查结果：

- 注册页面明确显示 `1.0.45 Linux x86_64`、`专业版本`，机器码与切换前一致。
- 59 个镜像入口、40 个用户文件以及 27 项当前页面参数保持一致；Ubuntu 22.04.3 专属任务的注入包、脚本编号和超时绑定保持一致。
- 两个服务均正常运行、保持开机启动，管理端 HTTPS 接口可读取 iVentoy 状态，管理端任务文件未变。
- 测试机仍运行原有硬盘 Ubuntu，启动标识未变。本次没有重装客户端；专业版新增功能与完整 PXE 安装尚未另做回归。
- 授权文件、专业版压缩包和包含注册邮箱的现场记录不进入公开代码仓库。

此次专业版切换的回退目录为 `/home/ventoy-center/register-iventoy-pro-20261015-JAbYtt/`，权限 `0700`。其中 `rollback-1.0.45-free/` 保留切换前的免费版完整目录，`before/` 保存配置及服务定义，`prepared.json`、`activation-result.json` 记录迁移与验证结果。ISO 仍为硬链接。需要回退时按下文相同停服、目录切换与检查流程操作，使用此免费版备份；不要将其与更早的 1.0.44 回退目录混用。

## 回退资料

服务器受限目录：`/home/ventoy-center/upgrade-iventoy-20261015/`。

- `rollback-1.0.44/`：旧版完整运行目录，含原始配置、脚本及 ISO 硬链接。
- `controller-config.json.before`、`controller-state.before.json` 和 `iventoy.service.before`：切换前管理端配置、状态及服务定义。
- `iso-before.json`、`user-before.json`、`upgrade-result.json`：迁移清单、文件摘要与检查结果。

回退前先确认没有客户端正在使用网络镜像，停止 iVentoy 和管理端，将当前运行目录移到另一受限目录，再把 `rollback-1.0.44` 放回原运行路径，然后启动并检查两个服务。不得覆盖当前目录、复用已领取的安装授权或不加核对地回滚管理端任务状态。备份中的 ISO 硬链接共享内容，不属于独立的镜像数据备份。

## 运行目录改名（2026-10-16）

将原真实目录 `/home/ventoy-center/iventoy-1.0.44` 原子改名为 `/home/ventoy-center/iventoy`，未保留旧路径或建立兼容符号链接。同步更新 iVentoy systemd 启停路径、管理端的 `iventoy_root` / `iso_dir`、systemd 可写目录和六个任务的 `preparation.root`。任务状态、领取记录、有效期与凭据保持不变。

改名后先以停止 PXE 的管理模式启动 iVentoy，通过其原生接口迁移六个自动安装脚本与五个注入包的绝对路径，再恢复正常开机启动方式。未直接修改 iVentoy 私有二进制配置格式。重启后 11 处绑定均指向新目录，默认脚本、超时、全局参数、专业版授权及全部原有镜像和用户文件核对通过；六个任务的管理端准备信息可以正常读取和定位。

此次回退资料位于 `/home/ventoy-center/catalog-rename-20261016/backup/`，保存两个配置文件、两个 systemd 文件、原始 `config.dat`、许可与迁移前清单。需要撤销目录改名时，先停止两个服务，将目录移回旧路径，再恢复匹配的服务、管理端路径和 iVentoy 配置。管理端状态备份只适用于本次迁移期间没有新任务或任务变化的情况；后续已有新记录时应仅迁移对应路径，不能直接覆盖整个状态文件。更早的版本回退记录也必须与当前目录配置配套。
