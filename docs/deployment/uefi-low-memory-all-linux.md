# Universal Linux UEFI low-memory compatibility entry

`tools/linux-uefi-low-memory/build.py` appends an opt-in UEFI-only GRUB boot entry that skips GRUB TPM measurement (`rmmod tpm`) for a single boot across EL 7–10, Debian 10–13, and Ubuntu 20.04–26.04 (Server and Desktop) ISOs.

It generalizes the targeted workflows documented in [ubuntu-uefi-low-memory.md](ubuntu-uefi-low-memory.md) and [rocky-uefi-low-memory.md](rocky-uefi-low-memory.md), reusing `tools/linux-bmc-display/{build.py,menus.py}` without modifying firmware TPM settings, Secure Boot policy, `set default`, or existing menu entries.

## Behavior

- Appends a menu entry with `--id ventoy-uefi-low-memory` (e.g., `Ubuntu Server (low-memory compatibility; skips GRUB TPM measurement)`, `AlmaLinux 8.10 (low-memory compatibility; skips GRUB TPM measurement)`, `Install (low-memory; skips GRUB TPM)`).
- Preserves existing menu bytes, vendor entries, `AST/BMC` display entries, tab-prefixed `linux`/`linuxefi` + `initrd`/`initrdefi` iVentoy hooks, kernels, initrds, and EFI binaries verbatim.
- Rejects `linux16`/`initrd16` inside UEFI entries, guards against GRUB2 implicit `boot` without initrd via `exit 1`, and refuses symlinks or non-forwarding unknown stubs.
- Expands `${grub_cpu}` (`x86_64`/`i386`) inside forwarding stubs such as Debian 12/13 `::/efi/debian/grub.cfg` so embedded EFI images resolve `/boot/grub/grub.cfg` cleanly.

## Supported ISO layouts

| Strategy | Example ISOs | Behavior |
| --- | --- | --- |
| `reflink-grow` | Ubuntu 20.04/22.04, Debian 12, AlmaLinux 8.10, Rocky 9.4 | Reflink clone, patch GRUB config / embedded EFI FAT image (unchanged size), update `/.treeinfo` or `/md5sum.txt`, re-implant and verify `checkisomd5` |
| `reflink-grow-kept-hidden-bios` | Rocky 9.1 | Same reflink flow while keeping hidden BIOS El Torito entry untouched (`isolinux_bin_check: byte-identical`) |
| `full-repack-appended-efi` | Rocky 10.2, newer Ubuntu | Full `xorriso` repack preserving appended EFI partition layout and El Torito flags |

Every build validates generated GRUB scripts with `grub2-script-check` (or `grub-script-check`), checks preserved files under `/EFI/` (or `/efi/`), kernels, initrds, and `/isolinux/isolinux.bin` outside its 56-byte `boot-info-table` (`offsets 8..64`), and re-checks source `stat` + SHA-256 before reporting `built-not-published`.

## Usage and validation

```bash
python3 tools/linux-uefi-low-memory/build.py \
  --source /path/to/linux.iso \
  --source-sha256 REVIEWED_SOURCE_SHA256 \
  --output /path/outside/live-iso-inventory/new-candidate

VENTOY_REQUIRE_GRUB_CHECK=1 python3 scripts/validate_linux_uefi_low_memory.py
```

## Coverage status on `192.168.1.2` (2026-12-22, `0.3.0-alpha.85`)

- **Total healthy Linux ISOs covered: `55/55`**
  - **`50/50` newly patched & atomically published on 2026-12-21** (`failed: []`; reflink backups under `/home/ventoy-center/operations/uefi-tpm-compat-20261221/backups/`, per-ISO logs under `results/*.json`, summary in `batch-summary.json`).
  - **`4/4` previously patched kept untouched**: `Rocky/Rocky-9.6-x86_64-dvd.iso`, `Rocky/Rocky-9.7-x86_64-dvd.iso`, `Rocky/Rocky-9.8-x86_64-dvd.iso`, `Ubuntu/ubuntu-24.04.3-live-server-amd64.iso`.
  - **`1/1` RHEL 8.8 replaced, E610-baked, patched & registered on 2026-12-22**: official Red Hat `rhel-8.8-x86_64-dvd.iso` (`12,534,677,504` B, SHA-256 `517abcc67ee3b7212f57e180f5d30be3e8269e7a99e127a3399b7935c7e00a09`, `checkisomd5 PASS`) replaced the earlier truncated copy (`3,199,656,810` B) and `/mnt` partial upload (`1,111,397,742` B). Rebuilt in `/home/ventoy-center/operations/rhel88-e610-20261222/` across three `reflink-grow` layers: (1) Intel E610 `ixgbe 6.4.5` (`4.18.0-477.10.1.el8_8.x86_64` from `E610-MultiOS-6.4.5-r4`, `332/332` symbol CRCs exact match vs RHEL 8.8 `symvers.gz`, stock `srcversion=AB25EE774E8B1B0755E0E7E`, `single-main-cpio-v3`, no stale `.run`, SHA-256 `be371f8e7d8ca80c323272c81e94e5921693429fe7ebd8cbaea129829e113ddd`), (2) `tools/linux-bmc-display/build.py` (SHA-256 `ec400ddfc5badc18a5e80ee8bb74df3ee0639aa0138656a73458cd0984961993`, `12,650,151,936` B), and (3) `tools/linux-uefi-low-memory/build.py` (published SHA-256 `ed418574da424b18c99d3fa0890f7fd1f0b457dc682a807b56ab116079ef3b1e`, `12,651,921,408` B, `ventoy-center:ventoy-center 0440`). Registered as PXE entry `648d3d60b124f31707bc02b6` (`RHEL 8.8 CLI`, `rhel-8`, `username: user`, iVentoy `id=16`, `default_auto=0`, `auto_timeout=0`), bound to `kickstart.cfg` + `rocky-iventoy.tar.gz`, and verified `55/55` via `POST /api/operations/audit`. Enforcing Secure Boot requires enrolling `E610-MOK.der` (`3cc17fe1f13cf40885835e98e820b182e8634054f6bb3bffee8149b9a393b02f`); physical E610 NIC and boot acceptance remain `pending`.
  - **`Windows/` (5 ISOs) and `memtest86/` (1 ISO)**: intentionally untouched.
- **Operational note**: `Rocky/Rocky-9.4-x86_64-dvd.iso` hit a single transient `source changed during build` error; immediate verification showed live and backup both matched `ee246f5d4ec835c2682c010dea8cb8cafd9d8fa201943e050416b90a082145d9`, and the retry published cleanly in `217.4s`.

### Representative published digests

| ISO | Size (bytes) | Strategy | Candidate SHA-256 | Acceptance |
| --- | ---: | --- | --- | --- |
| `RHEL/rhel-8.8-x86_64-dvd.iso` | `12,651,921,408` | `reflink-grow` (E610 + AST/BMC + UEFI TPM) | `ed418574da424b18c99d3fa0890f7fd1f0b457dc682a807b56ab116079ef3b1e` | Static/CRC (`332/332`)/checksum/`55/55` audit verified (physical boot & E610 NIC pending) |
| `Ubuntu/ubuntu-22.04.5-live-server-amd64.iso` | `2,186,412,032` | `reflink-grow` | `8f015e5a28178170f0ff61914361c84aea16d66272eea99b7986754827e20c9e` | **Physically accepted** (`alpha.84`, job `5717f2c63b115ca445c49a48`) |
| `Ubuntu/ubuntu-20.04.3-live-server-amd64.iso` | `1,472,397,312` | `reflink-grow` | `8f521e3fcae4ce4bd990d6000f55b8038abfcce6ed89a9178640a76412df137a` | Static/checksum verified |
| `Debian/debian-12.15.0-amd64-DVD-1.iso` | `4,140,892,160` | `reflink-grow` | `2bb51266f9216cb28bb58fb958f7a059f9a3865ee4b2ed83bc338281f80acb4e` | Static/checksum verified |
| `AlmaLinux/AlmaLinux-8.10-x86_64-dvd.iso` | `13,880,262,656` | `reflink-grow` | `433ba8a8b65d315c10ea642df998afc15ed6f49f979e25867a40997a70360621` | Static/checksum verified |
| `Rocky/Rocky-9.1-x86_64-dvd.iso` | `9,138,536,448` | `reflink-grow-kept-hidden-bios` | `a00ea1b70d4320153c1a33514e8baae8c5a8647b06cffa9ad39bb175ce67f632` | Static/checksum verified |
| `Rocky/Rocky-9.4-x86_64-dvd.iso` | `11,062,870,016` | `reflink-grow` | `99a7fd7ac4620207ac03699335d564c1a78e470b05a488678a769bff5ad29e67` | Static/checksum verified |
| `Rocky/Rocky-10.2-x86_64-dvd1.iso` | `10,224,599,040` | `full-repack-appended-efi` | `f3b9dd756614ead8774bd07130442753853d95a9106c8e1f537e626ce6a38244` | Static/checksum verified |

## Live Ubuntu 22.04.5 acceptance (`0.3.0-alpha.84`)

- Target: ROG MAXIMUS Z790 HERO (`BIOS 3107`, `i9-14900KS`, `64 GiB` RAM, onboard `I226-V`, single SSD `PHYF010502LQ480BGN`), DHCP `192.168.1.102`, job `5717f2c63b115ca445c49a48` (`auto:1`, `ext4`).
- Default untouched entry still panicked at `0.820944s`; selecting `*Ubuntu Server (low-memory compatibility; skips GRUB TPM measurement)` directly from GRUB booted without manual `rmmod tpm`.
- Installed and automatically transitioned `state.json` to `installed` in `4m09s` (`10:42:41.615Z` → `10:46:51.091Z`).
- Post-boot SSH verification: `Ubuntu 22.04.5 LTS`, kernel `5.15.0-119-generic`, `0` failed units, `eno2 UP 192.168.1.102/23`, `igc` loaded (`06:00.0` `8086:125c`), `linux-image`/`linux-modules`/`linux-modules-extra-5.15.0-119-generic` all `5.15.0-119.129` locked and passing `ventoy-center-update-policy --check`, all 10 active `deb` lines in `/etc/apt/sources.list` restored to `https://archive.ubuntu.com/ubuntu` and `https://security.ubuntu.com/ubuntu`, `90ventoy-installer-cache` removed, `99-ventoy-center-no-auto-updates` retained, `apt-get check` exited `0`, `completion-confirmed=installed`, `ventoy-center-bootstrap` and `ventoy-restore-apt` deleted, `ventoy-linux-setup 0.3.0~alpha.84-1` (`7f66b72c40d9bd10a1486ab36d6fafe5a06892656a6e2234603255e8a71b524f`).
- Minor cosmetic note: in `0.3.0-alpha.84`, 10 commented `# deb-src http://192.168.1.2:26081/installer-cache/...` lines remained verbatim in `/etc/apt/sources.list` because `ubuntu-restore-apt.sh` rewrote uncommented entries only (zero functional impact). Fixed in `0.3.0-alpha.85` (`12b11af` / `b0ddb33`), which also rewrites commented `# deb` / `# deb-src` cache lines while ignoring them for `90ventoy-installer-cache` removal.
- Remaining 52 Linux ISOs (other than `Rocky-9.8` accepted on `alpha.83` and `ubuntu-22.04.5` accepted on `alpha.84`) are static/checksum verified only and have not been physically booted.
