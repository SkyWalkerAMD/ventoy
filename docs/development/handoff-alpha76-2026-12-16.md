# 交接文档：Ventoy Center 0.3.0-alpha.76（给 Codex）

- **交接日期**：2026-12-16（Asia/Tokyo，UTC+9）
- **上一版本基线**：`0.3.0-alpha.75`（[`1247b84`](https://github.com/SkyWalkerAMD/ventoy/commit/1247b845d3a1dd7d472bf29df080638edc2d4816)）
- **当前发布版本**：`0.3.0-alpha.76`（[`c246ea4`](https://github.com/SkyWalkerAMD/ventoy/commit/c246ea40e95f439aadab15009dd068af36827fc9)）
- **本地工作仓库**：`F:\OpenAI\Codex\project\ventoy`（`main` 分支）
- **GitHub 仓库**：`https://github.com/SkyWalkerAMD/ventoy`
- **生产中心状态**：`192.168.1.2` 已正式发布 `alpha76-setup-20261216`，`ventoy-center.service` 与 `iventoy.service` 均为 `active`，54/54 个启用 PXE 入口通过原生绑定验收，回退基线 `0.3.0-alpha.75` 完整保留。

---

## 一、生产发布核对指纹（192.168.1.2）

| 项目 | 核对结果 |
| --- | --- |
| 发布名称 | `alpha76-setup-20261216` |
| 运行版本 | `0.3.0-alpha.76`（前驱：`0.3.0-alpha.75`） |
| 源码提交 | `c246ea40e95f439aadab15009dd068af36827fc9` |
| 事务 ID | `6b0e22b92cee4d5e97de650f059c77ef` |
| `ventoy-center` SHA-256 | `5f0de95383749fc48d301e1b677583b611f8176e9981660188c14d42a8d75ab5` |
| `ventoy-linux-setup.run` 大小 | `46,957,277` 字节 |
| `ventoy-linux-setup.run` SHA-256 | `92a62f03af64b90320408490867e7e890b917d9bf66617dbee4241f09282f595`（HTTPS API、中心 `tools/` 与 `release-status.json` 三处逐字节一致） |
| 原生 PXE 绑定 | `54/54 verified` |
| 发布与构建目录（中心） | `/home/ventoy-center/releases/alpha76-setup-20261216`、`/home/ventoy-center/setup-alpha76-20261216` |
| 回退能力 | `rollback_available: true`（随时可回退至 `0.3.0-alpha.75`） |

> 运维凭据与登录口令均不记录于仓库文档；中心维护请使用现场既有凭据。

---

## 二、触发本次修复的根因排查结论

1. **客户截图中的 `08;start=...;pid=00000000000000005202` 乱码**：
   - 双重触发条件：服务端 `systemd` 的 `80-systemd-osc-context.sh` 发送 UAPI.15 OSC 3008 控制序列，旧版客户端（如 SecureCRT ≤ 9.6.4，见 [systemd#42333](https://github.com/systemd/systemd/issues/42333) 与 [systemd#39114](https://github.com/systemd/systemd/issues/39114)）剥离 `\033]30` 并将剩余 `08;...` 原样打印。
   - **关键版本指纹**：20 位前导补零的 `pid=00000000000000005202` 且 `type=` 位于 `pid=` 与 `cwd=` 之间，对应上游 `systemd` 提交 [`2d738a0aeee`](https://github.com/systemd/systemd/commit/2d738a0aeee0df0e9d6c001db1aeac52f65c2190)（2026-02-16 引入 `pid=%.20d`）至 `10a356629ad`（2026-07-20 改为 `pid=%.20s`）窗口，属于 **systemd v259.x**（典型即 Ubuntu 26.04 LTS 的 `systemd 259.5-0ubuntu3`），而非原版 Ubuntu 22.04（systemd 249.11）。`ventoy`、`sckocstp-node`、`fyhocsys-node` 均不会将 Ubuntu 22.04 升级至 systemd 259。
   - **已知服务端边界**：`systemd/src/login/pam_systemd.c` 的 `open_osc_context()` 在 TTY PAM 会话（如 `sudo -i`、`su -`、本机控制台登录）会直接向 `STDOUT_FILENO` 输出 `type=session` 的 OSC 3008，**不受 `/etc/tmpfiles.d/20-systemd-osc-context.conf` 控制**（仅在 `TERM=dumb` 时跳过）。因此屏蔽 `80-systemd-osc-context.sh` 可消除每条命令的乱码，但要彻底根治 `sudo`/`su` 会话乱码仍需升级客户端（SecureCRT ≥ 9.7 或换 Windows Terminal / OpenSSH）。

2. **“脚本改名后再由人工改名报错”的三层原因**：
   - 仅执行 `hostnamectl set-hostname --static <NAME>` 只改 `/etc/hostname` 不改当前运行名，且当前 Bash 缓存 `$HOSTNAME`。
   - `fyhocsys-node` / `sckocstp-node` 的 `LoadNodeConfig()` 严格区分大小写校验 `cfg.Node == os.Hostname()`，已入网节点手动改名后节点服务、`check`、`ventoy --check-software` 均会明确报错；需中心管理的节点应经中心 Web UI 执行“重新绑定并改名”，出厂交付客户前应先完整卸载节点。
   - 旧版 `install.sh`（`alpha.75`）在遇到仅运行名与 `/etc/hostname` 不一致时，会进入 `name=${name,,}` 并调用 `safe-server-init.sh`，把管理员的大写静态主机名强制转成小写并重写 `/etc/hostname`。

3. **审计 `alpha.74`/`alpha.75` 与 `fyhocsys-node`/`sckocstp-node` `1.0.2` 联动时发现并一并修复的隐患**：
   - 生产中心 `/home/ventoy-center/iventoy/tools/` 当前已存放 `fyhocsys-node 1.0.2`（无 `0.9.15`）。
   - `alpha.75` 的 `uninstall.py` 卸载前不停止 `fyhocsys-node.service`/`sckocstp-node.service`，会被 `1.0.2` 包脚本 `guard("node")` 在 `prerm`/`%preun` 硬拒（`exit 1`）；且不调用官方 `uninstall --purge --yes`，导致残留状态在重装 `1.0.x` 时触发 `[FYHOCSYS-UPGRADE-ERR:orphan_state_unsupported]`。
   - `alpha.75` 的每日自动更新未将节点包与普通包隔离，也未处理 `< 0.9.15 -> 0.9.15 -> 1.0.x` 桥接门禁；且 RPM `%pre`/`%prein` 干净拒升时会污染 `rpm-scriptlet-failures.json` 导致后续自动更新永久卡死。

---

## 三、`0.3.0-alpha.76` 代码变更总览

### 1. 节点官方卸载与保护（`internal/center/assets/manual/uninstall.py`）
- 新增 `NODE_PROGRAMS`（`fyhocsys`、`sckocstp`）、`NODE_CONNECTIONS`、`NODE_UNINSTALL_DIRS`、`trusted_file()`、`node_supports_native_uninstall()`、`node_unit_present()`、`owned_node_programs()`、`node_commands()`。
- 当 setup 管理的 `fyhocsys-node` / `sckocstp-node` 支持 `uninstall --purge --yes` 且 `connection.json` 未被管理员改动时，在包卸载阶段前调用官方 `<binary> uninstall --purge --yes`（或检测到中断残留 `plan.json` 时调用 `resume-bin uninstall --resume --yes`——即使中断发生在包已被删除之后也能正确恢复）。
- 卸载后复核节点二进制与 `plan.json` 均已清除；确认阶段前新增 `connection.json` 突现检查（防 TOCTOU）。
- 旧版节点（不支持原生 `--purge --yes`）或管理员改过 `connection.json` 时，先经 `node_unit_present()` 确认 systemd unit 存在（兼容 EL7 systemd 219，不使用 `--value`）再 `stop`/`disable`，避免缺失 unit 时退出码 5/1 中断卸载，并保留管理员编辑过的 `connection.json`。
- 若节点包因外部升级被保留（`PRESERVED_PACKAGE`），`managed_files()` 同步保留其 `connection.json` 并输出 `(node package retained)`。

### 2. 主机名 `--static` 兼容与大小写保留（`internal/center/assets/manual/install.sh`）
- 修复 `install.sh` 在无 `hostname-pending` 且 `/etc/hostname` 已有管理员设置的名称、仅运行名 `$(hostname)` 不一致时，不再执行 `name=${name,,}` 与 `safe-server-init.sh`，改为校验合法性（允许 ASCII 大小写、拒绝多行/非法标签/纯 IP）后通过 `hostnamectl --transient set-hostname "$name"` 对齐运行名，原样保留大小写。
- 修复 `< /etc/hostname` 重定向顺序（`{ tr -d '\r' < /etc/hostname; } 2>/dev/null`），仅去 `\r` 不吞内部 `\n`（防多行 `/etc/hostname` 被静默拼接）。
- `--check` 失败提示同时打印 `runtime=...` 与 `static=...` 并提示去掉 `--static` 或重启。
- OSC 3008 屏蔽同时检查 `/usr/lib/tmpfiles.d/20-systemd-osc-context.conf` 与 `/lib/tmpfiles.d/20-systemd-osc-context.conf`，并以 `install -d -m 0755` 创建 `/etc/tmpfiles.d`（修复 `umask 077` 下创建为 `0700` 的问题）。

### 3. PXE 自动装机 OSC 3008 屏蔽（`internal/center/templates/{user-data,kickstart.cfg,debian-late.sh}`）
- 在 `user-data`（`curtin in-target`）、`kickstart.cfg`（`%post`）和 `debian-late.sh`（Debian 10–13 与 Ubuntu Ubiquity Desktop 共用）目标系统阶段同步应用相同的官方 `20-systemd-osc-context.conf -> /dev/null` 屏蔽与供应商软链清理，确保新装机首次启动登录即生效，且无供应商文件时为空操作、有本地自定义覆盖时不改动。

### 4. 自动更新隔离、0.9.15 过渡桥接与 RPM `%prein` 保护（`internal/center/assets/manual/software.py`）
- 新增 `NODE_BRIDGE_PACKAGES`、`node_version_info()`（兼容 epoch、`~` 预发布、`+` 后缀）、`needs_node_bridge()`、`find_node_bridge()`、`collect_group()`、`error_text()`（兼容 CentOS 7.9 Python 2.7 + `LC_ALL=C` 非 ASCII 异常消息）。
- `auto_update()` 将 `fyhocsys-node`/`sckocstp-node` 与普通包（如 `fyhoc`、`hwbox`）分事务执行：普通包先升级并持久化 `last-result.json`（且剥离临时 `file` 字段），节点包忙碌/缺桥/冲突时逐个降级为 `AUTO_UPDATE_DEFERRED` 并在末尾如实报错，不拖死其他软件更新。
- `--software` 与 `--auto-update` 遇到 `< 0.9.15 -> >= 1.0.0` 升级时：中心 `tools/` 同时有 `0.9.15` 则自动两段式先升 `0.9.15` 再升 `1.0.x`；缺少 `0.9.15` 则提前明确报错（`--software` 会先校验所有节点所需桥接包再执行任何事务，避免半升级）。
- `record_rpm_scriptlet_errors()` / `run_rpm_transaction()` 新增 `before` rpmdb 快照对比：若所有错误行均为 `%pre`/`%prein`/`PREIN` 拒升且 `installed('rpm') == before`，不写入 `rpm-scriptlet-failures.json`（彻底避免忙碌节点一次 `%pre` 拒升永久锁死后续更新），同时保持 `%post` 等真实落盘失败的严格追踪不变。

### 5. 回归测试与文档更新
- 更新测试：`scripts/validate_uninstall.py`（14 项）、`scripts/validate_software.py`（25 项）、`scripts/validate_hostname.py`、`scripts/validate_setup_upgrade.py`（20 项）、`scripts/validate_templates.py`（修复支持 Debian 10/11 `printf '%b'` 与 Debian 12/13 `base64 -d` 双解码）。
- 更新文档：`CHANGELOG.md`、`docs/deployment/node-software.md`、`docs/development/progress.md`。

---

## 四、已完成的验证清单

1. **Linux 隔离测试（`192.168.1.2`）**：
   - `sh -n` / `bash -n` 全部通过；
   - `go vet ./...`、`go test -count=1 ./...` 通过；
   - `validate_software.py`（25/25）、`validate_uninstall.py`（14/14）、`validate_hostname.py`、`validate_setup_upgrade.py`（20/20）、`validate_manual_setup.py`、`validate_legacy_setup_upgrade.py`、`validate_e610_driver.py`、`validate_fyhoc_unlock.py`、`validate_node_join.py`（11/11）、`validate_setup_prompt.py`、`validate_root_password.py`、`validate_login_mode.py`、`validate_manual_preload.py`、`validate_manual_update.py`、`validate_operations.py`（50/50）、`validate_setup_release.py`（8/8）、`validate_install_support.py` 全部通过；
   - 500 份渲染后的 PXE 模板（`user-data` / `kickstart.cfg` / `preseed.cfg`）OSC 断言与 `umask 077` 隔离执行测试通过；
   - Web 端 `node --check internal/center/web/app.js` 与 `node --test scripts/test_admin_web.cjs` 通过。
2. **变异验证（7/7 全部 `intact=0, broken=1, restored=0`）**：
   - `uninstall-node-native-purge`
   - `uninstall-post-removal-resume`
   - `uninstall-absent-unit-guard`
   - `uninstall-retained-node-protection`
   - `hostname-static-mixedcase`
   - `software-node-bridge`
   - `software-rpm-prein-no-poison`
3. **独立只读红队审计**：已执行一轮独立只读审计，检出的 1 个 P0、2 个 P1、4 个 P2 及 P3 边界问题已全部修复并补齐回归/变异测试。
4. **GitHub Actions CI**：[`verify-and-build` #49714961095](https://github.com/SkyWalkerAMD/ventoy/actions/runs/49714961095) **14/14 全部通过**（`test (ubuntu-24.04)` 含 `pykickstart` / `PyYAML` 完整模板校验与 `go test -race ./...`、`test (windows-2022)`、`build` 含 E610 r4 与打包验收、`storage-vm` QEMU 虚拟磁盘校验、`linux-update-policy` Ubuntu 22.04 / Debian 12 / Rocky 8 原生容器包管理测试、以及 Rocky 8/9/10 / Debian 12/13 / Ubuntu 24.04/26.04 共 7 平台启动测试）。

---

## 五、给 Codex 的待办与后续注意事项

1. **客户现场信息回传核对**：等现场返回 `cat /etc/os-release`、`systemctl --version` 与 SSH 客户端名称/版本，确认是否为 Ubuntu 26.04 + SecureCRT ≤ 9.6.4。
2. **历史 `< 0.9.15` 节点升级**：生产中心 `/home/ventoy-center/iventoy/tools/` 当前仅有 `fyhocsys-node 1.0.2`，没有 `0.9.15`。如果现场仍有 `< 0.9.15` 在网节点需通过 setup 或每日定时器升级到 `1.0.2`，将对应架构的 `fyhocsys-node 0.9.15`（DEB/RPM）同时放入 `tools/` 目录即可触发 `alpha.76` 自动两段式升级；全量节点升过 `0.9.15` 后再移走即可。
3. **已有老节点升级 setup**：已有机器需执行一次：
   ```bash
   sudo bash /root/ventoy-linux-setup.run --upgrade --keep-passwords
   ```
4. **仍待实机验收项**（当前 `physical_acceptance: pending`）：
   - 6 个监控/调优产品 + 运行中 `fyhocsys-node 1.0.2` 的实机 `--uninstall` 完整卸载与卸载后重装 `1.0.2` 验证（确认无 `orphan_state_unsupported`）；
   - Ubuntu 26.04 PXE 自动装机首启 OSC 3008 屏蔽实机复核；
   - E610 实卡回退及既有 RHEL 9.9 / Debian IPv6 / WinPE 实机验收项（保持暂停状态，按用户安排推进）。
5. **生产回退命令（如需回退至 `0.3.0-alpha.75`）**：
   ```bash
   python3 /home/ventoy-center/setup-alpha76-20261216/source/deploy/release.py rollback \
     --releases /home/ventoy-center/releases --name alpha76-setup-20261216
   python3 /home/ventoy-center/setup-alpha76-20261216/source/deploy/release.py rollback \
     --releases /home/ventoy-center/releases --name alpha76-setup-20261216 --apply
   ```
