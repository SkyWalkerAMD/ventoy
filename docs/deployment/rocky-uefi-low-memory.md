# Optional Rocky Linux 9 UEFI low-memory entry

This compatibility entry covers Rocky Linux 9.6, 9.7, and 9.8 x86_64 DVD ISOs (`Rocky-9-<minor>-x86_64-dvd`). It is not a NIC driver fix or a general firmware compatibility switch.

On the ROG MAXIMUS Z790 HERO / Core i9-14900KS (`BIOS 3107`, `64 GiB` RAM, onboard `I226-V`) test machine (`ASMB10-iKVM`), stock `Rocky-9.8-x86_64-dvd.iso` loaded via iVentoy UEFI PXE panicked at `0.733s` with `VFS: Unable to mount root fs on unknown-block(0,0)`. Inspection confirmed the ISO `initrd.img` (`xz -t` OK), iVentoy ISO9660 override, and full `newc` cpio stream were intact. Running `rmmod tpm` in the GRUB console before `linuxefi`/`initrdefi` immediately resolved the panic in both manual (`auto:0`) and automatic (`auto:1`) installs—the same GRUB TPM verifier memory-allocation failure documented in [ubuntu-uefi-low-memory.md](ubuntu-uefi-low-memory.md).

## Behavior

The builder appends this UEFI-only menu item after all existing items (preserving the default entry, vendor menus, `AST/BMC` display entries, kernel, initrd, and EFI loaders verbatim):

`Rocky Linux 9.<minor> (low-memory compatibility; skips GRUB TPM measurement)` (`--id ventoy-rocky-uefi-low-memory`)

Selecting it unloads GRUB's `tpm` module for that single boot, then executes the original tab-prefixed `linuxefi` / `initrdefi` commands (preserving iVentoy's interception hook and `inst.stage2=hd:LABEL=Rocky-9-<minor>-x86_64-dvd quiet`). It does not modify firmware TPM settings, Secure Boot policy, `set default`, or any normal menu entry.

If `rmmod tpm`, `linuxefi`, or `initrdefi` fails, the entry attempts `insmod tpm` (when `rmmod tpm` succeeded), waits 10 seconds interruptibly, and executes `exit 1` so GRUB2 never implicitly calls `boot` on a kernel lacking its initrd (`sleep` resets `grub_errno`).

## Isolated build and publication

Requires Linux with `xorriso`, GNU `cp` on a reflink-capable filesystem (`--reflink=always`), `mtools` (`mcopy`, `mdir`), `grub2-script-check` (or `grub-script-check`), and `isomd5sum` (`implantisomd5`, `checkisomd5`):

```bash
python3 tools/rocky-uefi-compat/build.py \
  --source /path/to/Rocky-9.8-x86_64-dvd.iso \
  --source-sha256 REVIEWED_SOURCE_SHA256 \
  --output /path/outside/live-iso-inventory/new-candidate
```

The builder captures `os.lstat(source)` before hashing, rejects source/output symlinks and existing output directories, verifies the exact single `set default="1"`, `search`, and primary `Install Rocky Linux 9.<minor>` entry, checks for `;`-chained policy commands, patches both `/EFI/BOOT/grub.cfg` and matching embedded FAT `grub.cfg` inside `/images/efiboot.img` (rejecting unknown non-forwarding stubs), asserts unchanged EFI image size before raw extent write, updates `/.treeinfo` checksums, runs `implantisomd5` + `checkisomd5`, verifies all preserved files under `/boot/`, `/EFI/rocky/`, `/isolinux/` (allowing only the 56-byte `boot-info-table` at offsets `8..64` inside `/isolinux/isolinux.bin`), and re-checks both `stat` and SHA-256 of the source before reporting `built-not-published`.

## Validation boundary

Run the editor and safety unit tests (set `VENTOY_REQUIRE_GRUB_CHECK=1` to require `grub2-script-check`):

```bash
python3 scripts/validate_rocky_uefi_compat.py
```

Keep reflink rollback backups outside `iso/`, replace the canonical ISO atomically preserving owner/mode, regenerate prepared PXE bindings via `deploy/release.py stage`, and restart `iventoy` via `deploy/release.py activate --apply` so iVentoy picks up the updated ISO metadata.

Note on live console UX: during `auto:1` boot on Z790 HERO, the installer console may remain on `tty1`; press `Ctrl+Alt+F9` to interact with the `tty9` disk selection prompt.

## Live acceptance status (2026-12-21, `0.3.0-alpha.83`)

- **Published ISOs on `192.168.1.2`**:
  - `Rocky-9.6-x86_64-dvd.iso`: `12,854,689,792` B, SHA-256 `674b44a952bc30b6f2744b402a99bf65130f1abb52fcb44b6823fe5769b42f17` (static/checksum verified; physical boot not yet tested)
  - `Rocky-9.7-x86_64-dvd.iso`: `13,364,101,120` B, SHA-256 `a67272b66592a9a499fc93f22cb2524de3a169e16e7e69558373c2c1cb1b0838` (static/checksum verified; physical boot not yet tested)
  - `Rocky-9.8-x86_64-dvd.iso`: `15,197,601,792` B, SHA-256 `2f9ae67adbdc5a571b9ea2dd3d84cf9567051a925a8e6f1619c1089dc14fae3a` (**physically accepted**: `auto:1` job `b3fab86907ce7a393c8d49c9` on Z790 HERO / `192.168.1.102`, zero manual `rmmod tpm`, `state.json` transitioned automatically to `installed` in 3m40s, `0` failed units, `completion-confirmed=installed`, `installation-report.txt` `CONFIRMED`)
