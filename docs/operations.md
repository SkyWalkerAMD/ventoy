# 日常装机与发布维护

本文说明当前操作。旧测试记录中的 `ventoy-center/PXE-Auto` 是历史入口；现在从发行版目录选择同一个 ISO，再选择手动或自动安装脚本。

## 装机与 setup

1. BIOS/UEFI 从网卡启动，进入 iVentoy，选择发行版目录中的系统版本。
2. 不选择自动脚本时进入原安装器手动安装；选择自动脚本时进入本机安装流程。
3. 自动安装可选 ext4/XFS：红帽系默认 XFS，Ubuntu/Debian 默认 ext4。多盘、旧 LVM/软件 RAID 在本机选盘或 RAID1，核对分区容量后输入 `yes`；跨未选盘的存储仍会停止。
4. 系统正常重启到硬盘后，在带外确认登录提示、主机名和 IP，通过 SSH 实际登录。
5. 手动安装保留安装器的账户和网络；预置文件不等于已运行完整配置。以 root 执行 `./ventoy-linux-setup.run`，按提示设置主机名、可选 root 新密码，并检查 SSH、DHCP、内核/更新策略、E610 状态及中心软件结果。自动安装后同样可以运行 setup 获取 tools 最新软件。

setup 的各阶段有 `SETUP_STAGE` 标记。退出 0 表示本次请求完成；3 表示 DHCP/驱动/固件仍待处理；4 表示软件步骤失败，不能因为 RPM 数据库里有包记录就视为成功。详细日志在 `/var/log/ventoy-manual-init.log`，软件结果在 `/var/lib/ventoy-center/software/last-result.json`。`--check` 不重新安装，`--software` 单独重试软件。

已有系统无需重装即可升级 setup 并应用新增功能。alpha.50 起执行：

```bash
./ventoy-linux-setup.run --version
./ventoy-linux-setup.run --check-version
./ventoy-linux-setup.run --upgrade
```

`--upgrade` 使用原包中的中心 HTTPS 信任和软件读取凭据，验证长度及 SHA-256，保留 `.previous-摘要` 旧文件后原子替换，然后运行新版完整配置和检查。即使文件已是最新版，也会应用尚未执行的新配置、同步 tools、安装或升级匹配软件。下载失败停止，不用旧包继续冒充升级成功。已完成过 setup 的账户密码、现有主机名和已配置网络会保留；仍可在提示中主动改主机名或 root 密码。内核保持锁定，P95 仍是独立脚本，不自动执行。

alpha.49 的旧文件第一次升级使用下面两步（使用 `bash` 也可处理传输后丢失执行权限的文件）：

```bash
bash ventoy-linux-setup.run --update-setup
./ventoy-linux-setup.run
```

alpha.48 及更早的旧包不能识别 `--upgrade` 或 `--update-setup`。从中心 tools 目录取得 `ventoy-setup-upgrade.sh`，放在旧 setup 同目录，以 root 执行一次：

```bash
bash ventoy-setup-upgrade.sh
```

助手只解析旧包内的中心地址、读取凭据和 CA，不执行旧安装脚本；通过原有 HTTPS 信任校验下载，备份旧文件，修复执行权限和 `.sha256`，再运行新版 `--upgrade --keep-passwords`。主机名和现有密码保留，交互运行仍可主动修改。之后直接使用 `./ventoy-linux-setup.run --upgrade`。可用 `--runner /完整路径/ventoy-linux-setup.run` 指定文件，`--check-version` 只查看，`--update-setup` 只更新不应用。没有中心配置的更早包仍需从管理端下载新版一次。不要把本机的旧 setup 上传回中心 tools 覆盖已发布文件。

从 alpha.52 起，即使文件内容已经是最新版，使用 `bash ventoy-linux-setup.run --update-setup` 或 `--upgrade` 也会修复执行权限并同步校验文件。

`--update-setup` 保持“只下载替换、不执行”；`--check-version` 分别显示当前文件、中心版本及上次通过系统配置检查的版本。新版按内容摘要迁移旧配置和服务，修复旧 `configured` 标记跳过新策略的问题；失败保留重试条件，正常重启不反复迁移同一版本。不创建后台自动升级任务，不要求重装或自动重启。退出 3/4 的待办或失败须继续处理，下载完成不等于所有功能验收通过。

## 版本发布与回退

管理端“版本与维护”显示版本、全部入口预置版本、setup 校验值、依赖缓存与维护快照。“校验全部入口文件”执行只读内容校验；版本文字一致不能替代文件校验。

在中心 Linux 服务器以 root 运行源码包中的维护工具。配置文件中的相对路径以该文件所在目录为基准。
暂存进程使用独立的 `data_dir`、`iso_dir` 和 `iventoy_root`，其余目录、证书和凭据沿用生产配置解析出的路径。
程序包和源码放在菜单外。临时配置、凭据和备份保存在 root 专属目录。

```bash
python3 deploy/release.py stage --releases /home/ventoy-center/releases \
  --name alpha49 --candidate /path/to/new/ventoy-center --commit COMMIT_SHA
python3 deploy/release.py verify --releases /home/ventoy-center/releases --name alpha49
python3 deploy/release.py activate --releases /home/ventoy-center/releases --name alpha49
python3 deploy/release.py activate --releases /home/ventoy-center/releases --name alpha49 --apply
```

`stage` 在生产服务运行期间，通过隔离管理进程生成各入口和 setup。它记录生产版本与二进制摘要，核对 ISO 身份、入口文件和各预置包内的 setup。停服前再次对照准备时记录的源大小和修改时间。入口 ID 或绑定变动后需重新准备候选。

iVentoy 处于 `running` 时，暂存、激活预检和正式切换均逐项核对已启用的共享入口。工具按镜像树里的完整 ISO 路径定位镜像，再用生产 iVentoy 根目录和入口准备记录计算脚本与注入包的绝对路径。自动安装列表必须包含该脚本，有注入包的入口还须选中该归档。同一镜像可保留其他手动脚本。已有绑定漂移会在停服前阻止激活，操作员可在 iVentoy 核对该入口后重试。

`activate` 默认预检，附加 `--apply` 后发布。工具检查运行版本、活动任务及镜像连接，备份实际前驱版本，再逐个原子替换受管文件。若停服时入口或任务发生变化，工具恢复原服务和 PXE 网络，保留刚写入的状态。
新控制器和预置文件通过检查后才启动 iVentoy 并验收原生绑定。若最后的验收失败时已有客户端接入，工具保留运行中的服务与待恢复事务。已发现节点的选盘票据、运行中的安装任务和已建立的介质连接均计入空闲检查。等客户端完成操作、断开连接或票据到期后，用下方的回退命令继续。

tools 中的 setup 保持 root 所有，管理数据所属组有读取权限（0740）。启动 iVentoy 前，工具以管理服务身份校验全部入口和 tools 文件。文件读取或内容校验失败时进入恢复流程，回退会恢复原来的文件权限。

发布与回退均保存并恢复 iVentoy 的网络运行状态、接口和地址参数；检查原生 PXE 状态，不能仅以 systemd 进程在线判断已恢复。原先正在服务的中心必须回到 `running`，原先主动停止的中心保持 `ready`。

暂存清单、激活预检和发布状态中的 `native_bindings` 记录 `enabled` 与实际核对的 `checked` 数量。`verified` 表示在线逐项通过，`not-applicable` 表示没有启用的共享入口。`ready` 状态仍核对可读取的原生配置，在线镜像绑定记作 `deferred`。隔离暂存期间联系不到原生服务也会记录 `deferred`。正式激活须能读取原生服务状态。

iVentoy 1.0.50 的启动信息可以同时选择 IPv4 和 IPv6。发布工具读取原生页面已选中的两个地址，并在恢复后核对。双栈部署还需在防火墙和 iVentoy systemd 服务的地址白名单中允许实际装机网段；从同网段客户端分别验证两个协议的引导文件。

发布前会记录当时可用的 IPv6 控制器和安装缓存，候选版本上线以及回退后会复查相同服务。旧发布备份缺少此记录时沿用原有恢复流程。

Linux PXE 自动安装可额外配置 `pxe_ipv6_url`，例如
`https://[2001:db8::2]:26080`。在控制端绑定该 IPv6 地址，TLS 证书
须含两种实际地址的 IP SAN，安装器继续用已配置的部署 CA 验证证书。
IPv6 监听提供装机、首启、报告、setup 版本和软件下载接口，管理后台使用 `public_url`。
同时配置两种地址时，setup 会先探测控制端，再向可达地址发送下载凭据。
启用依赖缓存时，同一缓存也通过指定 IPv6 地址与原缓存端口提供。手动 Ubuntu
安装和目标系统的软件源钩子会探测缓存地址，保留原始源文件备份。
只在防火墙上向装机网段开放这两个端口。配置完成后重新生成共享入口，
并分别检查两种地址的控制端、依赖缓存及客户端两次硬盘启动。

iVentoy 的原生 `data/config.dat` 同样单独备份并校验，停止服务后原子恢复，再启动。这样可避免原生配置保存被中断，重启后默默回到默认 DHCP/Secure Boot 设置或丢失安装脚本绑定。运行中的中心会对全部镜像绑定及全局设置逐项回读，发现差异后按上述客户端空闲条件回退。备份期间若检测到操作员修改原生配置，发布停止。

```bash
python3 deploy/release.py rollback --releases /home/ventoy-center/releases --name alpha49
python3 deploy/release.py rollback --releases /home/ventoy-center/releases --name alpha49 --apply
```

回退预检读取实际备份，核对文件、原生配置、入口清单和发布身份。`--apply` 恢复当前发布或与现场前驱匹配的中断事务。发布目录的 `transaction.json` 记录切换阶段及事务编号。
在 `activating` 或 `rolling-back` 阶段中断后，保留目录和备份，核对客户端空闲状态后重跑该版本的回退。恢复完成后可以激活下一候选。
回退至 `0.3.0-alpha.72` 或更早版本时，已过期任务使用旧控制器识别的 `canceled` 终态。原过期事件和时间仍可查阅，旧授权保持失效，同一节点可以新建任务。
旧版也无法保存已退役的 PXE 入口。回退工具会将这些公开记录并入数据目录的 `retired-pxe-entries.json`，归档以 `schema: 1` 和 `entries` 数组保存。以后再启动 alpha.73 或更新版本，控制器会从该文件恢复退役历史。同一入口 ID 若有冲突，预检会报告错误并保留原始记录。

## 依赖预热与缓存

缓存默认最多 4 个并行下载（`installer_cache_concurrency` 可设 1–16）；同一文件合并请求。下载体开始前预留空间，失败和不完整内容不发布。容量默认 8 GiB，受限对象最大 256 MiB。APT 仍验证官方签名与包哈希；缓存不改变原始内容、不放宽过期检查。

索引缓存超过 10 分钟后会向上游刷新。有 48 小时内缓存副本时，刷新最多等待 15 秒。连接中断、上游限流、服务端故障或下载中断时，可返回最近一次完整副本（`X-Ventoy-Cache: STALE`）。上游明确返回文件不存在时，缓存保留该响应语义。断开上游仍需要预热所用发行版、仓库组件和软件包，APT 会继续拒绝过期索引和哈希不一致的内容。

预热在独立、可丢弃的 Linux 根目录执行，不在中心系统安装 APT 包。根目录需已有 apt-get、对应官方 keyring 和可用 DNS；需准备其正常运行所需的 `/dev`、`/proc`，并建议用私有 mount namespace。不要使用中心根目录或正在运行的目标机根目录。确认后在隔离根目录建立 `.ventoy-cache-disposable` 标记。

```bash
python3 deploy/warm-installer-cache.py --apt-root /path/to/disposable-apt-root \
  --origin ubuntu --suite jammy --keyring /usr/share/keyrings/ubuntu-archive-keyring.gpg \
  --cache-url http://192.168.1.2:26081/installer-cache \
  --output /var/lib/ventoy-center/data/cache-warm/ubuntu-jammy.json
```

该工具使用空的包状态和独立源配置下载 SSH/UEFI 引导程序及其依赖，不安装软件、不执行系统升级。Debian 使用 `--origin debian --suite bookworm` 和 Debian 官方 keyring。EL 安装仍优先使用本地 DVD。预热完成是带时间的依赖验证，不能据此承诺所有版本完全离线安装；管理页面保留各次预热结果。报告文件需要允许管理服务账户读取。

## 磁盘与备份

```bash
python3 deploy/maintenance.py --releases /home/ventoy-center/releases --report
python3 deploy/maintenance.py --releases /home/ventoy-center/releases --apply --report
```

默认只列出占用和候选。清理范围限于受管版本目录，保留当前版本、最近两个版本及至少七天历史。
挂载、符号链接、未结束或无法识别的事务均保留。清理时按 inode 核对 ISO 的全部目录项，确认待删除树外仍有链接后才可移除。多个目录可共享同一份 ISO 数据，目录逻辑大小可能大于可释放空间。

备份数据目录时，将 `state.json` 和同目录已有的 `retired-pxe-entries.json` 一并保存和恢复。前者保存现役入口与作业，后者保留旧版无法写回的退役记录。两者有冲突时，控制器会报告冲突的入口 ID，保留现场文件供核对。

管理端显示快照时间，以及 85%/95% 用量提示；目录占用可现场重新核对，实际文件系统余量由维护命令更新。没有默认周期删除任务。

可使用仓库提供的只读周度快照定时器定期刷新 `/var/lib/ventoy-center/data/storage-status.json`（仅 `--report`，不执行删除）：

```bash
install -d -m 0755 /usr/local/lib/ventoy-center-ops
install -m 0755 deploy/maintenance.py deploy/release.py /usr/local/lib/ventoy-center-ops/
install -m 0644 deploy/ventoy-maintenance-report.service deploy/ventoy-maintenance-report.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ventoy-maintenance-report.timer
```

若需补齐 Windows WinPE 自动安装组件（`WinPE-WMI`、`WinPE-Scripting`、`WinPE-NetFX`、`WinPE-PowerShell`、`WinPE-StorageWMI`），须在装有 Microsoft Windows ADK 与 WinPE Add-on 的 Windows 主机上以管理员 PowerShell 5.1 运行 `deploy/inject-winpe-components.ps1` 生成新 ISO 副本（不覆盖原盘）。

## 验收记录

“实机验收”按系统、手动/自动、Intel/AMD/VM、单盘/硬 RAID/软件 RAID1+LVM 保存操作员确认。登记实际 setup 版本，不能用新管理端版本冒充旧安装的验收版本。通过需确认首次硬盘启动、再次重启、SSH、带外登录、DHCP、内核/更新策略、分区和 setup 八项。

安装报告会带 machine ID、安装 attempt ID、boot ID、版本和平台等观察信息；两次不同 boot ID 的报告便于核对重启。报告可关联，但不会自动变成实机验收通过。可导出 JSON；新版本缺少记录时显示待验收，历史通过单独标识。本轮实机验收由操作员执行。

失败报告包含失败阶段、可用的退出状态、日志中的早期错误和近期输出。安装器内的失败报告保存在 `/tmp/ventoy-install-diagnostic.log`，首启失败报告保存在 `/var/lib/ventoy-center/installation-failure.log`。这两份文件在尝试上传前先保存，且仅 root 可读。监控观察到的疑似错误另存到 `/tmp/ventoy-install-observed.log`。

首启本机校验和中心确认分别显示。完成回报可安全重试，疑似错误与硬盘首启失败可在网络恢复后补传。报告空间不足时优先保留失败证据，同一次启动的重复结果会合并，setup 或确认状态变化仍单独保留。

发布工具按文件系统估算预置生成、备份、替换和回滚空间，并读取 Linux 可用内存。准备阶段和停服务前均检查余量。IPv6 控制端启动前核验 TLS，地址暂时不可绑定时独立重试；部署网应优先使用有效且长期稳定的地址，改地址仍需更新证书和预置入口。
