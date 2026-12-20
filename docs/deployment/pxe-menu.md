# 从 PXE 菜单选择系统后自动安装

发布版本、回退、依赖预热、备份清理和验收登记见[日常装机与发布维护](../operations.md)。历史验收不等于新版所有硬件均通过。

从 `0.3.0-alpha.41` 起，手动与自动安装共用发行版目录下同一个 ISO 入口。选择系统版本后，iVentoy 显示脚本菜单：`Boot without auto install script` 进入手动安装，选择 `Boot with ...` 对应脚本进入自动安装。无需再进入 `ventoy-center/PXE-Auto`。

日常装机从客户端 BIOS / UEFI 的网卡启动项进入。Linux 自动入口采用“选择系统版本 → 选择自动安装脚本 → 选择 ext4 / XFS → 自动安装”：只有一块可用且不含旧 LVM/软件 RAID 的内置盘时直接清空安装，不再选择磁盘或输入 `yes`。多盘或已有 LVM/软件 RAID 时在 PXE 画面选择目标盘并输入 `yes`，通过成员检查后自动安装。日常安装无需提前登记 MAC、带外地址或创建专属任务。`26080` 用于准备系统入口和查看任务，目前不提供带外管理。

常规无 GUI 装机使用 Ubuntu Server / live-server、Debian 标准系统与 SSH，以及 CentOS / Rocky / AlmaLinux / RHEL 最小化环境。安装后默认启动目标为 `multi-user.target`。Ubuntu Desktop 22.04.4 和 26.04 也提供自动安装并默认 CLI 启动，但仍含桌面软件，不替代无桌面的 Server 安装。

RHEL 9.9 x86_64 完整 DVD 复用 `rhel-9` 模板和同一镜像的手动／自动选择。自动安装从 DVD 提供的 BaseOS 和 AppStream 安装，默认 XFS，可选 ext4。已校验原版介质和 RHEL 9 Kickstart，并在安装 initrd 和目标系统的内核 RPM 中确认 Intel E610 的 `ixgbe` 和 I226-V 的 `igc` PCI 匹配。实机完整安装与硬盘首启仍待验收。

## 准备一次系统入口

1. 添加入口，选择原始 ISO 和对应模板，填写包含具体版本的名称、本地管理员用户名、SHA-512 crypt 密码哈希及可选 SSH 公钥。
2. 点击“准备与关联”，生成安装脚本及支持手动/自动选择的启动兼容包。直接引用原始 ISO，不复制镜像或另建 ISO 硬链接。
3. 在 iVentoy 镜像管理选择页面给出的原始 ISO，例如 `Rocky/Rocky-10.0-x86_64-dvd1.iso`，关联自动安装脚本及列出的启动注入文件。此注入包同时包含手动安装的 setup 预置与策略钩子，不再绑定另一个纯手动注入包。
4. 自动安装脚本默认编号设为 `0`（手动安装），选择超时设为 `0`，等待用户明确选择。全局默认镜像保持为空、系统倒计时为 `0`，客户端自行选择版本。[iVentoy 官方说明](https://www.iventoy.com/en/doc_unattend_install.html)解释了默认镜像、脚本编号及倒计时。刷新和修改关联前，须确认没有客户端仍在使用网络镜像。
5. 在管理端启用入口。准备文件与启用入口不会自动修改 iVentoy 参数；两边都配置完成后才能使用。

未准备的草稿可以修改或删除。更正已准备的入口或让镜像退役时，先停用入口，等待关联安装任务结束，确认已经没有客户端使用该介质，并在 iVentoy 解除旧安装脚本与注入包的绑定。更正会生成使用新凭据的草稿，需要重新准备、关联并启用。编辑时留空密码哈希即可沿用现有配置。

退役后可以移走原 ISO，后续公共菜单发布从现有入口取清单。管理概览的 `retired_pxe_entries` 保存退役时间、原始路径和制品摘要，旧文件保留供管理员核对。已登记的安装任务和实机验收记录仍以原入口编号查阅。

回退到 alpha.72 等旧版时，发布工具先将退役记录保存到管理数据目录的 `retired-pxe-entries.json`。备份时将它与 `state.json` 一同保存。重新启动支持退役记录的版本时，管理端会合并两份记录并保留旧版运行期间的变更；同一入口编号有互相矛盾的记录时，需要核对备份后再启动。

## 在待装机器上操作

1. 在 BIOS / UEFI 选择接入装机网络的网卡，从 iVentoy 的 `Ubuntu`、`Debian`、`Rocky` 等发行版目录选择具体系统版本。
2. 手动安装选 `Boot without auto install script`，随后按原生安装器操作。自动安装选择 `Boot with ...` 对应脚本（Ubuntu 为 `user-data`，CentOS / Rocky 为 `kickstart.cfg`，Debian 为 `preseed.cfg`），再继续下面的步骤。
3. 选择文件系统：回车采用当前系统默认值：CentOS / Rocky / AlmaLinux / RHEL 为 XFS，Ubuntu / Debian 为 ext4；`1` 或 `ext4` 明确选择 ext4，`2` 或 `xfs` 明确选择 XFS；`q` 取消。格式用于 `/`、`/tmp`、`/var`、`/home`；`/boot` 固定 ext4、EFI 固定 FAT32、swap 不变。
4. 安装客户端检查内置盘：只有一块且可用时，自动生成绑定该磁盘序列号的任务并继续。多盘或目标盘含旧 LVM/软件 RAID 时，在 PXE 画面选择盘号、输入 `yes`，按单盘安装；需要双盘镜像时输入 `r`，选择两个盘号（如 `1 2`），再输入 `yes`，重建 RAID1 + LVM。容量、型号、序列号和不可选原因会在确认前显示。
5. 分区、安装、内核锁定、关闭 APT 自动刷新和无人值守升级、重启及首次启动回报自动进行，可在管理端“安装任务”查看状态。Ubuntu 安装配置不设置交互页面，并在启动安装器时启用 `autoinstall`；动态配置仍按[官方 early-commands 重新读取机制](https://canonical-subiquity.readthedocs-hosted.com/en/latest/reference/autoinstall-reference.html#early-commands)生成。

文件系统选择从 alpha.39 开始提供，覆盖各 Linux 自动安装模板。单盘、硬 RAID 逻辑盘和双盘软 RAID1 的数据分区使用同一选择；容量档位与 `/home` 使用余量的规则不变。后台预先创建并授权的任务使用该任务的文件系统设置，不重复询问。alpha.40 起，新任务在创建时保存解析后的默认值；历史任务未指定格式时仍为 ext4，升级管理端不会改变它们的授权。安装前确认格式化工具可用，首次硬盘启动检查各挂载点的实际格式；缺失或不符不回报安装成功。普通手动安装由安装器选择文件系统，setup 不改现有分区。

多盘选盘和清盘确认直接在安装控制台完成，后台自动登记本机并生成绑定所选磁盘序列号的一次性任务。管理员预先授权的匹配任务仍可复用，但不是日常装机的必要步骤。其他未完成任务仍会阻止新装，以免两次安装并发写盘。

安装后从硬盘启动。再次主动选择自动安装入口和脚本，将按同一规则重新安装：普通单盘直接安装，多盘或旧 LVM/软件 RAID 重新选盘和确认，不复用历史清盘授权。未迁移的旧入口保留原策略，以管理页“选盘方式”为准。

旧版 Ubuntu 安装结束时可能显示 `Failed unmounting cdrom.mount - /cdrom`。alpha.26/27 已修复 live ISO 的正常卸载顺序，覆盖自动配置及手动完成钩子；配置仅保存在安装环境 `/run`。Ubuntu 24.04.3 已补齐物理 PXE 双盘自动安装后自行启动，以及真实隔离 iVentoy 手动安装点击重启后的硬盘启动验收。重启可能等待介质连接退出，不立即强制断电；若仍无法启动，保留本次日志再排查，不直接重新选自动安装清盘。发布与验证边界见[实机验收记录](../development/progress.md)。

## 覆盖范围和保护

- 新菜单模板当前覆盖 CentOS 7.6 / 7.9 / 8.0 / 8.4 / 8.5 / Stream 8 / 9 / 10、Rocky 8 / 9 / 10、AlmaLinux 8 / 9、RHEL 7 / 8 / 9、Debian 10 / 11 / 12 / 13、Ubuntu Server 20.04 / 22.04 / 24.04 / 24.10 / 25.04 / 26.04 live-server，以及 Ubuntu Desktop 22.04.4 / 26.04 的 CLI 启动流程。模板和代码测试不等于所有硬件均已完成实装验收，具体进度见[验收记录](../development/progress.md)。
- alpha.41 为现有全部 52 个 Linux ISO 配置共享手动/自动入口，新增 Rocky 10.2 与 Ubuntu Desktop 26.04。Desktop 镜像仍含桌面软件，自动安装后默认进入 CLI。43 个 E610 成品此前各自的手动/PXE 隔离安装与重启通过；这不等于所有硬件或所有存储布局均已验收。CentOS 7.9 与 Ubuntu 22.04.3 使用普通名称下的驱动适配成品，历史 E610 命名重复入口已移除。Windows 不在本轮统一 Linux 流程内。
- 按序列号选择唯一的整块非 USB 磁盘。无序列号、重复序列号、只读盘和已挂载盘会被拒绝。活动交换空间的显式重建支持见下方 alpha.45 适配。alpha.43 起，单盘选盘并输入 `yes` 后允许重建完整位于该盘的旧 LVM/软件 RAID；跨到未选磁盘时列出其设备和序列号并停止，不修改任何盘。双盘 RAID1 重建允许清理完全落在所选两盘内的旧存储。缺失 LVM 成员或无法可靠检查时仍停止。

### 已有系统的单盘重装（alpha.43）

例如内置 SSD 上已有 Rocky 的 LVM，另外连接 USB 数据盘：选择 SSD 的盘号，输入 `yes`。安装前检查卷组全部成员仅位于该 SSD 后，由原生安装器删除旧布局并按容量档位重新分区；USB 不会加入安装目标。即使只有一块内置盘，遇到旧 LVM/软件 RAID 也要求这次确认。

alpha.45 起：旧系统的 swap 被安装环境自动启用时，也进入选盘确认流程。选择目标盘并输入 `yes` 后，先重新检查完整存储成员和占用情况，再只关闭所选范围内的 swap，由原生安装器覆盖旧系统。普通 swap 分区、LVM 和 MD 上的 swap 均适用；取消或授权失败时不关闭，未选盘的 swap 保持启用。若内存不足等原因导致关闭失败，或期间出现挂载/成员变化，则停止安装，可在解决占用问题后重新 PXE 启动。已挂载的文件系统仍需先确认用途并正确卸载，不会强行卸载当前运行系统或安装介质。

如果旧卷组跨两块内置盘，需要回到选择页用 `r` 明确选择两盘并确认重建为 RAID1 + LVM；这会删除选中两盘的数据，不保留旧布局。超过两块盘、未知存储依赖或硬件故障不属于可无条件继续的情况。普通手动安装仍由原生安装器选盘和删除旧分区，本功能不在手动入口预先清盘。

Ubuntu 安装器发生致命错误时，使用本次任务专属凭据回报 `failed`，释放已停止任务的占用。PXE 选盘后的检查失败也走同一回报；没有领到任务的错误不提交失败事件。断电、断网或回报失败仍需核实客户端已停止后结束旧任务，不根据超时自动重启安装。

### 双盘 RAID1 + LVM（alpha.24）

多盘菜单继续支持输入盘号、`yes` 后单盘安装；新增输入 `r`，选择两个盘号，再输入一次 `yes` 的双盘重建方式。选择流程覆盖 Subiquity、Debian Installer 和 Anaconda；Ubuntu 22.04 Desktop 的 Ubiquity 暂不提供该 RAID 选项。alpha.24 发布时更新了 39 个 CLI 入口，包含新增的 2 个 AlmaLinux 和 8 个 RHEL 镜像；alpha.25 扩至 52 个。双盘完整安装另按家族代表版本验收，不能把本轮 43 个成品的单盘检查扩大为所有版本的双盘或物理硬件验收。

2026-10-24，`.235` 已通过该流程的 Ubuntu 22.04.3 实机 PXE 安装、首次硬盘启动及正常重启；root/admin 密码 SSH、DHCP、CLI、内核和更新策略均检查通过。首次镜像同步在后台继续，未进行实物拔盘测试，详见[实机验收记录](../development/progress.md)。

同日 Ubuntu Server 24.04.3 完成双盘实机安装和两块盘的 EFI 入口启动；早期进入过 BIOS 的案例单独保留。随后任务 `bfc55ce64f8f2721a0e9a9ac` 已补齐从安装结束到硬盘启动的无人干预过程和上述策略检查。两盘始终连接，初次同步仍在后台进行。

两个序列号和 RAID 布局共同绑定一次性任务。安装前重新核对完整 LVM / MD 成员关系、挂载、交换分区和磁盘连接；旧存储跨到第三块未选磁盘时停止。确认只允许清空选中的两个成员，不能用单盘任务或旧确认扩大范围。

布局为两盘各自 ESP（或 BIOS 引导分区）、RAID1 `/boot`、RAID1 数据分区，再在数据镜像上创建 LVM 的 tmp、swap、var、root、home 卷。有效容量约为较小的一块盘。安装完成检查阵列、根卷及两盘启动文件；完整验收另外移除一块临时成员盘，分别验证剩余盘启动。此功能重建布局，不保留原文件、分区大小或原数据。
- 自动单盘规则排除 USB / 可移除介质，统计所有内置盘及连接位置不明的磁盘，包括暂不可安装的盘；两块内置盘中一块被占用或含 LVM，不会自动清空另一块。PCI 下的硬件 RAID 逻辑盘可计作一块内置盘；网络块设备和未知连接不作为自动目标。
- 客户端与服务端分别检查单盘规则，配置发放前后重新枚举硬件和挂载状态；最终保护脚本再次核对目标序列号。旧缓存客户端不能请求新的单盘授权；入口规则改变后旧会话失效，须重新网启。
- 菜单确认凭据 15 分钟有效且只能使用一次。发现时会绑定预授权任务 ID、目标盘、文件系统和选盘方式。管理员取消、替换或新授权任务后，旧会话须重新发现。实例安装授权 24 小时有效且只能领取一次。安装前还会检查发行版、MAC、磁盘和固件模式。
- 已领取任务可在安装授权到期后的 7 天内回报对应的完成状态。中心接受后，7 天内可以用原凭据确认同一回执。节点保留本机检查结果，遇到断网、传输超时或服务暂时不可用时每 5 分钟重试，最长 7 天。凭据被拒、证书验证失败或重试期限届满时可在节点查看 `/var/lib/ventoy-center/completion-rejected` 和 `journalctl -u ventoy-center-bootstrap`。
- 停用入口会撤销尚未开始的菜单安装授权和待确认会话；已经开始写盘的安装不会被强制中断。入口重新启用不会恢复已撤销授权。
- Ubuntu 固定镜像安装环境对应的内核，再应用内核包保留、APT 周期任务关闭和无人值守升级服务屏蔽。RPM 系统应用 kernel 包排除和相应自动更新服务屏蔽。普通 ISO 手动安装预置[完整配置包](manual-linux.md)，进入硬盘系统后手动执行以配置 SSH、DHCP 和软件；Ubuntu/Debian 的安装钩子另在首次启动前应用更新保护，预置完整 setup 不等于已运行其所有功能。
- 菜单启动文件只有该入口的有限凭据，不包含管理口令；新装账户的密码哈希和机器任务凭据在确认后通过 HTTPS 返回。MAC 和磁盘检查用于防止误装，不是硬件身份认证；应部署在受控装机局域网中。

## 默认分区容量（alpha.33）

所有 Linux 自动安装模板统一按磁盘的标称十进制容量选择档位，实际分区大小以下表的 GiB 为单位。RAID1 按较小成员盘选择档位，不把两盘容量相加。

| 标称磁盘容量 | `/boot/efi` | `/boot` | `/tmp` | swap | `/var` | `/` | `/home` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 120 / 128 GB | 1 | 2 | 1.25 | 8 | 16 | 32 | 剩余 |
| 240 / 256 GB | 1 | 2 | 2.5 | 16 | 32 | 64 | 剩余 |
| 480 / 512 GB | 1 | 2 | 5 | 32 | 64 | 128 | 剩余 |
| 960 GB / 1 TB | 1 | 2 | 10 | 64 | 128 | 256 | 剩余 |
| 1.92 / 2 TB | 1 | 2 | 20 | 128 | 256 | 512 | 剩余 |
| 3.84 / 4 TB | 1 | 2 | 40 | 256 | 512 | 1024 | 剩余 |

更大容量继续按倍增档位计算；档位下限依次为 120、240、480、960、1920、3840 GB。EFI 与 boot 大小固定。小于 120 GB 的磁盘停止，避免回退到安装器默认分区。分区前核对实际容量，并至少为 home 保留 8 GiB 及分区、RAID、LVM 元数据余量。Debian 使用十进制 MB 的原生配方，因此对齐后可能相差数 MiB。

单盘使用 GPT 直接分区；双盘保留 RAID1 + LVM 结构，只有 home 使用余下空间。UEFI 双盘各有独立 1 GiB ESP；传统 BIOS 使用 BIOS 引导分区，不挂载 `/boot/efi`。普通 ISO 手动分区仍由用户在安装器中选择，setup 不会改变分区。发布新规则不会重分区已经安装的机器。

### 自动识别 RAID 状态与软 RAID1 自动推荐（`single-or-console`）

从 `0.3.0-alpha.81` 起，服务端 `/discover` 与 Python / Debian PXE 客户端协同自动识别当前机器的 RAID 状态，对所有支持软 RAID1 的 Linux Server 自动入口（Ubuntu Server、CentOS / Rocky / AlmaLinux / RHEL 7–10、Debian 10–13；Ubuntu Desktop 保持单盘不自动推荐）生效，且**始终要求 `tty9` 上一次 `yes` 人工确认（绝不静默清盘），按 `m` 可随时切回完整手动选盘菜单**：

- **检测到健康板载 Intel IMSM BIOS RAID 单卷（且无额外内置物理盘、无未知位置磁盘）**：直接在 `tty9` 展示识别结果、逻辑卷与全部底层成员盘序列号及分区预览；输入 `yes` 保留板载 RAID 元数据直接安装，无需手动输盘号。
- **未检测到板载 RAID，且恰好存在 2 块合格内置物理盘（均 ≥ 120 GB、序列号唯一且非 `imsm:`、无挂载/只读/板载 RAID/ZFS/btrfs 等不安全元数据、容量相差 ≤ 10% 即 `hi - lo <= lo / 10`，兼容 480 GB vs 500/512 GB、960 GB vs 1 TB）**：直接在 `tty9` 推荐双盘软 **RAID1 + LVM** 并展示两盘型号、序列号与分区预览；输入 `yes` 直接创建双盘软 RAID1 + LVM 安装（无需手动输入 `r` 与 `1 2`），输入 `m` 切回手动选盘菜单。
- **未检测到板载 RAID，且为“2 块最小同规格系统盘 + N 块明显更大（> 1.5×）数据盘”**（例如 2×480/500 GB 系统 SSD + 3×4 TB 数据盘，且第 3 小盘满足 `d3 - d2 > d2 / 2`）：按原始枚举顺序推荐这 2 块最小系统盘做双盘软 **RAID1 + LVM**，在 `tty9` 明确列出 `Data disk(s) left untouched`；输入 `yes` 后仅擦除该系统盘对，其余数据盘完全不动；输入 `m` 可切回手动选盘菜单。
- **单块可用内置盘（含独立硬件 RAID 卡呈现的单逻辑卷）**：继续沿用原单盘自动安装规则，不叠加软 RAID。
- **以下场景不自动推荐，自动输出明确 `RAID Status` 原因并进入完整手动 `tty9` 菜单**：
  - 检测到 ≥ 3 块内置物理盘且不存在与其余盘严格分离（`> 1.5×`）的唯一最小系统盘对（如 3×480 GB 或 2×480 GB + 1×512 GB）；
  - 2 块内置盘容量差距超过 10%（如 480 GB + 960 GB / 4 TB）；
  - 板载 RAID 卷旁边还有额外内置盘、多卷/降级/异常 IMSM、或仅检测到未组装的 `isw_raid_member` / `ddf_raid_member` 元数据（含同时存在活动 swap 的情况，元数据优先级高于 `Active swap`）；
  - 存在位置不明（`unknown`）的磁盘、外置盘与内置盘序列号冲突、Ubuntu 20.04 / Legacy BIOS 下的 IMSM 卷，或服务端与客户端推荐结果不一致（双端不一致自动 fail-safe 回退手动菜单）。

### 主板板载 Intel IMSM BIOS RAID 逻辑卷（`bios-raid-imsm`）

主板 BIOS 开启 Intel VMD / RSTe / IMSM 板载 RAID 并创建单一逻辑卷后，安装环境会将底层物理盘识别为 `isw_raid_member`，并由 Linux `mdadm` 组装出外部 IMSM 容器（如 `/dev/md127`，`external:imsm`）与逻辑卷（如 `/dev/md126`，`external:/md127/0`）。

- **展示与选择**：健康且满足条件的 Intel IMSM 逻辑卷会显示在 `tty9` 选盘菜单首位（`1`），同时列出逻辑卷设备名、RAID 级别、IMSM UUID 与全部底层成员盘序列号；底层物理成员盘继续保留 `isw_raid_member` 阻止状态，不能直接对单块成员盘写盘，也不能被选入 `r` 双盘软件 RAID1 模式。
- **始终人工确认（绝不静默清盘）**：即便机器上只有这一个 BIOS RAID 逻辑卷，也不会在 `single-or-console` 策略下自动清空，必须经过 `tty9` 选盘并输入 `yes`（服务端校验精确确认串 `ERASE BIOSRAID <imsm:uuid> <sorted-member-serials>`）；`single-internal` 策略同样拒绝无确认安装。
- **保留阵列元数据、直接分区逻辑卷**：安装前仅在逻辑卷（及其分区/上层 LVM）范围内核对挂载、活动 swap 与旧卷组，不破坏 IMSM 容器及阵列元数据；由原生安装器按既有容量档位与所选文件系统（`ext4` / `xfs`）在逻辑卷上重建分区。安装收尾脚本 `raid-installed.sh` 核对根/引导挂载点与成员序列号、写入包含 IMSM 条目的 `mdadm.conf`、重建 initramfs，并在 UEFI 补齐 `EFI/BOOT/{BOOTX64.EFI,grubx64.efi}`、在 Legacy BIOS 安装 `i386-pc` GRUB 并检查 `grub.cfg`。
- **支持范围与拒绝边界**：
  - **Ubuntu Server 22.04 / 24.04 / 24.10 / 25.04 / 26.04**：仅支持 **UEFI**（Subiquity/Curtin 仅支持 UEFI + IMSM 引导；Ubuntu 20.04 及 Legacy BIOS 明确拒绝）。
  - **CentOS / Rocky / AlmaLinux / RHEL 7–10**：支持 **UEFI 与 Legacy BIOS**（Anaconda `ignoredisk --only-use=<md>,<members>` + `clearpart`/`bootloader`/`part` 限定于 `<md>`）。
  - **Debian 10–13**：支持 **UEFI 与 Legacy BIOS**（d-i 缺失 IMSM 时按需加载 `mdadm-udeb` 执行 `mdadm --assemble --scan`，并强制 `partman-md/device_remove_md boolean false` 保护阵列）。
  - **严格拒绝**：仅支持单容器单逻辑卷（容器成员与逻辑卷成员 1:1 严格一致）的 `raid0` / `raid1` / `raid5` / `raid10` 且容量 >= 120 GB；多逻辑卷容器、含额外热备盘容器、降级或非活动阵列、外置/只读/已挂载或含活动 swap 的成员盘、以及嵌套 MD/btrfs 或跨盘旧 LVM 均 fail-closed 停止。
- **验收边界**：模板渲染、Curtin JSON Schema（Ubuntu 22.04 / 24.04 / 26.04 原版 ISO）、Kickstart 解析（注：双盘 Legacy BIOS `raid-kickstart.sh` 故意在两盘各建一个 `biosboot` 分区以实现双盘引导冗余，`pykickstart` 输出的重复挂载点警告属预期现象）、Debian 原生客户端与 `early_command` 参数体积预算（`TestDebianEarlyCommandArgumentBudget`）、安装前保护与安装后校验及变异测试已自动化验证；`bios-raid-guard.sh` 已纳入 GitHub Actions `storage-vm` QEMU 访客验证（使用 `IMSM_NO_PLATFORM=1`）；物理机板载 Intel IMSM BIOS RAID 实装与硬盘重启仍待实机验收。多逻辑卷/含热备盘 IMSM 容器因存在误触同容器数据卷风险，仍保持 fail-closed 拒绝，待有真实多卷测试环境后单独立项。

## 磁盘未识别或发现旧存储

自动安装在未识别到内置盘或磁盘序列号时最多再探测三次。若仍没有内置盘，
检查固件是否能识别磁盘、安装镜像是否带有当前控制器的驱动，以及磁盘连接。
硬件 RAID 控制器已创建的逻辑盘按安装器看到的单盘处理；Intel IMSM 板载
BIOS RAID 逻辑卷按上节 `bios-raid-imsm` 流程选盘并确认。

旧 LVM 和 Linux MD RAID 仍走选盘、成员核对和清盘确认流程。发现非 IMSM
的 DDF RAID、ZFS、bcache 元数据，或未被组装为健康单卷容器的 `isw_raid_member`
时，安装器会指出具体类型并停止写盘；这些类型需要先核对原阵列或存储池的成员。
挂载中、只读、外置或身份不明的磁盘不能作为自动安装目标。

## 实现与验证

Kickstart 在外层 `%pre` 运行菜单客户端，领取绑定本机的配置，执行一次安装保护，再通过 `%include` 读取配置。生成的动态配置不再包含重复 `%pre`。Ubuntu 使用 `early-commands` 将 API 返回的 cloud-init 配置转换为直接的安装参数，再写入 `/autoinstall.yaml`、执行保护并由 Subiquity 重新读取。此文件不保留 `autoinstall:` 外层；22.04.3 的 Subiquity 23.08.1 不会在重新读取时解包该层，否则会忽略磁盘、软件源及内核设置而使用默认值。alpha.13 修复并增加了此项回归检查，保留现有 Ubuntu 22.04 启动兼容注入和镜像内核固定逻辑。

alpha.20 为新建 CentOS / Rocky / Debian / Ubuntu 22.04 和 24.04 入口统一保存 `disk_policy: single-internal`；缺少该字段的旧入口继续使用 `console`，不会因更新程序而隐式取消确认。迁移旧入口须备份状态和关联文件、设置策略、重新准备脚本与注入包，并在无客户端使用网络镜像时刷新 iVentoy。客户端库存协议版本为 `2`，每块盘包含 `internal` / `external` / `unknown` 连接位置；服务端不接受旧协议自动放行。单盘授权和已指定盘的任务分别记录，单次领取、停用撤销及硬件检查继续生效。

alpha.22 新入口使用 `disk_policy: single-or-console`：只有一块可用内置盘时直接安装，多盘则返回本机选盘流程。客户端把 `yes` 转换为绑定准确序列号的确认，服务端再次校验所选盘、一次性会话和现有任务。取消、空回车或重复提交不会授权写盘。原有 `single-internal` 与 `console` 策略仍按原义执行；发布时明确迁移入口和脚本，避免旧缓存客户端错误执行新策略。

管理员 API 为 `POST /api/pxe/entries`、`POST /api/pxe/entries/{id}/prepare` 和 `POST /api/pxe/entries/{id}/enabled`。菜单客户端的发现、确认接口为 `/pxe/{id}/discover` 和 `/pxe/{id}/install`，不能使用它们修改其他入口或访问管理 API。入口凭据、默认账户配置和确认会话只存在于私有状态文件，管理概览不返回它们。

## 统一 Linux 初始密码（alpha.17）

服务器私有 `config.json` 可设置 `linux_initial_password_hash`，值为 `openssl passwd -6` 生成的 SHA-512 crypt 哈希。配置后重启管理服务，新建 Linux 任务以及已有 PXE 入口新发出的任务，都将该密码同时用于普通管理员和 root。管理页面显示统一密码策略，不再要求逐入口填写密码哈希。设置 `linux_admin_username: "user"`，统一后续 Linux 安装的普通管理员账户；未设置时使用入口或任务指定的用户名，alpha.33 的新建表单默认为 `user`。

未配置此项时继续使用各任务的管理员密码，root 默认锁定。密码在创建任务时保存快照；修改服务配置不会改变已经发出的任务或已安装系统。完成或取消任务后清除两类密码哈希，管理概览只返回策略是否启用。密码不写入共享 PXE 引导文件。普通 ISO 手动安装不经过此策略。

alpha.22 起，配置统一 root 密码的 Ubuntu / Debian 新任务同时启用 root SSH 密码登录，管理员公钥仍可用。服务端在目标系统设置 OpenSSH 全局选项，并在 Ubuntu cloud-init 完成后再次核对；没有配置 root 密码时不解除锁定。CentOS / Rocky 保持原来的 root SSH 策略。已安装系统不因更新管理端自动改变账户或 SSH 配置。

alpha.33 的现场约定为普通管理员 `user / ventoy`、`root / ventoy`。root 在安装后的系统控制台（包括带外 KVM）和 SSH 均可直接登录，不需要先登录普通用户。连接使用安装后的系统 IP，例如 `ssh root@192.168.1.52`；BMC 管理网页的登录账户独立，不会被此策略更改。普通手动安装先使用安装器设定的账户，进入系统后运行预置 `./ventoy-linux-setup.run` 应用同一账户策略。

## 主机名与 DHCP 初始化

所有 Linux 自动安装模板设置任务主机名，并配置持久化 DHCP；Ubuntu 和 CentOS / Rocky 绑定启动网卡 MAC，Debian 沿用安装器识别的网络接口。通用 PXE 自动登记时默认名称为 `PXE` 加 MAC；安装过程无需另外输入。模板预置用户提供的 `safe-server-init.sh`，命令为 `/usr/local/sbin/safe-server-init`。例如：

```sh
safe-server-init hostname my-server --update-hosts
safe-server-init network --dry-run
safe-server-init network
```

脚本保留 hostname 校验、备份、hosts 可选更新和现有网络保护；只向无配置、无全局 IP 的硬件有线网卡新增 DHCP。新增配置是否立即激活取决于后端，文件后端只保存，不能把成功保存等同于已取得租约。传统 ifupdown / ifcfg 的次要接口限制继续保留，不在安装时自动放宽。完整上游说明见 [safe-server-init v3.0.0](safe-server-init-upstream.md)。本项目额外纳入 Debian 10 ifupdown，其他后端限制不变。alpha.24 的普通 ISO 注入另行预置完整配置包，由用户安装后手动执行。

alpha.18 的清盘确认使用 `yes`（不区分大小写），`no` / `q` 取消，其他输入最多重试三次。后台仍核对所选磁盘序列号与本次发现记录，提交前重新检查硬件及挂载状态。连续按回车不会确认。终端使用无缓冲读取，避免 KVM 多行输入被缓存后误判超时。确认失败不会创建安装任务或开始写盘。

Ubuntu 安装器与 Debian user-setup 均保留 `admin` 名称。Ubuntu 为此账户使用官方支持的 `autoinstall.user-data.users`，设置密码、sudo、SSH 公钥和主机名；首启回报等待 cloud-config 完成。Debian 先通过原生 user-setup 创建安装用账户，再在目标系统的 late-command 中改名为 `admin` 并迁移家目录，最后配置 SSH。其他用户名保持原有生成方式。此兼容处理不修改已安装机器的账户。

回归包括无授权、错误清盘确认、过期会话、并发重复请求、服务重启、入口停用、源镜像变化、其他未完成任务、重复序列号及不可用磁盘。`scripts/validate_pxe.py` 解析实际生成的 Kickstart / YAML、检查 shell / Python 语法，并模拟磁盘枚举、控制台选择及硬件变化时的中止，不执行真实分区。

2026-10-16 的 Ubuntu 22.04.3 实机测试发现，切换到 tty6 后，`autovt@tty6.service` 仍会启动登录程序，即使 `getty@tty6.service` 已被屏蔽；它导致确认客户端读到 EOF 并中止，未创建安装任务。修复改用 tty9，同时在安装环境中临时屏蔽两个服务名。这也避开了 [systemd 默认保留的第六终端](https://github.com/systemd/systemd/blob/main/man/logind.conf.xml)。修复后的实际安装环境已验证：后台服务能够等待并读取 KVM 输入，两个登录服务均保持 masked / inactive。

2026-10-19，alpha.13 / iVentoy 1.0.45 Pro 在 `.235` 完成 Ubuntu Server 22.04.3 / Intel X710 / UEFI 的完整通用入口验收：选择版本与 Q0Q 磁盘、输入清空确认后，自动生成任务、分区、安装并从硬盘启动，后台回报 `installed`。第二次正常重启、SSH / sudo、镜像内核 `5.15.0-78-generic` 锁定、APT 周期任务关闭、无人值守升级服务屏蔽和 Q0R 保留盘检查均通过。其他版本的通用入口仍需各自实装；详情见 [Ubuntu 验收记录](ubuntu22.md#alpha13-通用-pxe-菜单验收2026-10-19)。

Debian 使用原生 shell / udev 客户端，在 partman 启动前通过 HTTPS 领取配置；共享脚本只含锁定的占位账户，真实密码哈希随后写入安装器配置。客户端不依赖 Python；单盘不打开终端，多盘使用独立的 tty9 选盘和确认，仍复用一次性授权和目标盘核对。安装源与组件下载失败会停止，不会跳过保护继续安装。

### alpha.20 安装器兼容回归（2026-10-23）

Ubuntu Server 22.04.3、22.04.4、22.04.5、24.04.3、24.04.4、24.04.5，以及 Debian DVD 12.8.0、12.15.0、13.0.0，已在隔离 QEMU/KVM UEFI 环境中使用各自原始 ISO 和实际生成的通用菜单客户端完成自动安装。每个版本均核对两次硬盘启动、`admin` 登录与 sudo、内核锁定、APT 周期选项为 0、更新服务 masked / inactive，以及后台 `installed` 回报。虚拟机只使用新建测试磁盘，没有在安装器内补填答案。

本轮隔离测试直接启动 ISO 的内核和 initrd，再加载生成的菜单脚本；它验证安装器和任务流程，不替代物理机 BIOS、网卡 PXE 和 iVentoy 介质传输的完整验收。已有物理结果和本轮隔离结果分别记录在[进度表](../development/progress.md)。

Debian 的保护脚本兼容安装器的发行版标识和 virtio 序列号读取，并使用带类型的 preseed 答案注册尚未加载的分区问题。`admin` 由安装器临时账户在目标系统中改名获得。Debian 13 首次启动可能先到达网络就绪目标、随后才取得 DHCP 地址。alpha.20 会重试尚未建立连接的 DNS 和连接失败，当前版本另为完成回执设置了独立重试期限。

CentOS / Rocky 菜单客户端固定以 UTF-8 读写配置，兼容旧 Python 的 C locale。RHEL 9 安装器提供的 zram 内存交换设备不计作第二块内置磁盘，只有名称与 sysfs 路径共同确认的 RAM 设备会被排除；NBD、未知连接和真实第二块磁盘仍阻止自动单盘安装。
