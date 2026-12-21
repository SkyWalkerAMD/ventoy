#!/usr/bin/env python3
"""Build, but never publish, an opt-in Rocky Linux 9 UEFI low-memory entry.

Only GRUB's TPM measurement is skipped, only after selecting the new menu entry.
The source ISO, default entry, vendor menus, AST/BMC entries, kernel, initrd and
EFI executables are preserved verbatim. Linux, xorriso, GNU cp on a
reflink-capable filesystem, mtools, grub2-script-check and isomd5sum are required.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

BMC_DIR = Path(__file__).resolve().parents[1] / 'linux-bmc-display'


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_saved_path = list(sys.path)
_had_menus = 'menus' in sys.modules
_saved_menus = sys.modules.get('menus')
try:
    sys.path.insert(0, str(BMC_DIR))
    bmc_menus = _load_module('ventoy_bmc_menus', BMC_DIR / 'menus.py')
    sys.modules['menus'] = bmc_menus
    bmc_build = _load_module('ventoy_bmc_build', BMC_DIR / 'build.py')
finally:
    sys.path[:] = _saved_path
    if _had_menus:
        sys.modules['menus'] = _saved_menus
    else:
        sys.modules.pop('menus', None)

MARKER = '# ventoy-rocky-uefi-low-memory-v1'
MENU_ID = 'ventoy-rocky-uefi-low-memory'
GRUB_CONFIG = '/EFI/BOOT/grub.cfg'
VOLUME_RE = re.compile(r'^Rocky-9-(\d+)-x86_64-dvd$')
PRESERVED_PATHS = (
    '/images/pxeboot/vmlinuz',
    '/images/pxeboot/initrd.img',
    '/EFI/BOOT/BOOTX64.EFI',
    '/EFI/BOOT/grubx64.efi',
    '/EFI/BOOT/mmx64.efi',
)


def compatibility_entry(minor, label):
    title = f'Rocky Linux 9.{minor} (low-memory compatibility; skips GRUB TPM measurement)'
    return (
        MARKER + '\n'
        'if [ "$grub_platform" = "efi" ]; then\n'
        f"menuentry '{title}' --id {MENU_ID} {{\n"
        '    echo "Compatibility mode: GRUB TPM measurement is skipped for this boot."\n'
        '    echo "Firmware TPM settings and normal boot entries are unchanged."\n'
        '    if rmmod tpm; then\n'
        f'\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL={label} quiet\n'
        '        if [ "$?" = "0" ]; then\n'
        '\tinitrdefi /images/pxeboot/initrd.img\n'
        '            if [ "$?" = "0" ]; then\n'
        '                boot\n'
        '            fi\n'
        '        fi\n'
        '        insmod tpm\n'
        '        echo "Compatibility boot failed. Returning to UEFI without starting installation."\n'
        '    else\n'
        '        echo "Cannot unload GRUB TPM module. Returning to UEFI without starting installation."\n'
        '    fi\n'
        '    sleep --interruptible 10\n'
        '    # Explicit exit prevents GRUB2 from implicitly calling boot on a kernel\n'
        '    # loaded before initrdefi failed (sleep resets grub_errno).\n'
        '    exit 1\n'
        '}\n'
        'fi\n'
    ), title


def patch_config(original, label):
    match = VOLUME_RE.fullmatch(label)
    if not match:
        raise ValueError('only Rocky-9.<minor>-x86_64-dvd volume labels are supported')
    minor = match.group(1)
    text = original.decode('utf-8')
    if '\x00' in text or '\r' in text or not text.endswith('\n'):
        raise ValueError('unexpected GRUB encoding or line endings')
    if MARKER in text or MENU_ID in text:
        raise ValueError('low-memory compatibility entry is already present')
    if re.search(r'(?:^|[;&|]\s*)\s*(?:set\s+fallback|rmmod|insmod\s+tpm|source|configfile)\b', text, re.MULTILINE):
        raise ValueError('unsupported GRUB boot policy')
    if len(re.findall(rf"(?m)^search --no-floppy --set=root -l '{re.escape(label)}'$", text)) != 1:
        raise ValueError('expected exact Rocky volume label search line')
    expected_entry = (
        f"menuentry 'Install Rocky Linux 9.{minor}' --class fedora --class gnu-linux --class gnu --class os {{\n"
        f"\tlinuxefi /images/pxeboot/vmlinuz inst.stage2=hd:LABEL={label} quiet\n"
        "\tinitrdefi /images/pxeboot/initrd.img\n"
        "}\n"
    )
    if text.count(expected_entry) != 1:
        raise ValueError('unsupported Rocky primary install entry; review instead of guessing')
    if not text.startswith('set default="1"\n') or len(re.findall(r'(?:^|[;&|]\s*)\s*set\s+default\b', text, re.MULTILINE)) != 1:
        raise ValueError('unexpected Rocky default boot entry')
    addition, title = compatibility_entry(minor, label)
    return original + b'\n' + addition.encode('ascii'), title


def build(args):
    source = args.source.absolute()
    if source.is_symlink() or not source.is_file() or source.suffix.lower() != '.iso':
        raise ValueError('source must be a regular ISO file')
    source = source.resolve(strict=True)
    raw_output = args.output.absolute()
    if raw_output.is_symlink() or raw_output.exists():
        raise ValueError('output directory already exists or is a symlink')
    output = raw_output.resolve()
    if output.exists():
        raise ValueError('output directory already exists')
    initial = os.lstat(source)
    expected_sha = args.source_sha256.lower()
    if not re.fullmatch('[0-9a-f]{64}', expected_sha) or bmc_build.digest(source) != expected_sha:
        raise ValueError('source ISO SHA256 mismatch')
    label = bmc_build.volume_id(source)
    if not VOLUME_RE.fullmatch(label):
        raise ValueError(f'unsupported Rocky volume ID: {label!r}')
    checker = shutil.which('grub2-script-check') or shutil.which('grub-script-check')
    if not checker or any(not shutil.which(name) for name in ('xorriso', 'cp', 'mcopy', 'mdir', 'implantisomd5', 'checkisomd5')):
        raise ValueError('xorriso, GNU cp (reflink-capable filesystem), mtools, GRUB syntax checker and isomd5sum tools are required')

    output.mkdir(parents=True)
    before, after = output / 'before', output / 'after'
    before.mkdir()
    after.mkdir()
    log = output / 'build.log'
    env = dict(os.environ, LC_ALL='C', LANG='C', MTOOLS_SKIP_CHECK='1')

    def run(argv):
        proc = subprocess.run([str(v) for v in argv], capture_output=True, text=True, env=env)
        with log.open('a', encoding='utf-8') as stream:
            stream.write(repr([str(v) for v in argv]) + '\n' + proc.stdout + proc.stderr)
        if proc.returncode:
            raise ValueError('command failed; inspect ' + str(log))
        return proc

    def extract(iso, name, target):
        target.parent.mkdir(parents=True, exist_ok=True)
        run(['xorriso', '-abort_on', 'FAILURE', '-osirrox', 'on', '-indev', iso, '-extract', name, target])

    def report(iso):
        proc = run(['xorriso', '-indev', iso, '-pvd_info', '-report_el_torito', 'plain', '-report_system_area', 'plain'])
        return proc.stdout + proc.stderr

    def fat_inventory(image, folder):
        folder.mkdir()
        names = run(['mdir', '-i', image, '-/', '-b', '::/']).stdout.splitlines()
        files = {}
        for index, name in enumerate(names):
            if name.endswith('/'):
                continue
            if not name.startswith('::/') or '..' in PurePosixPath(name[3:]).parts:
                raise ValueError('unrecognized FAT path')
            dest = folder / str(index)
            run(['mcopy', '-i', image, name, dest])
            files[name] = dest
        return files

    paths = bmc_build.paths_from_listing(run(['xorriso', '-indev', source, '-find', '/', '-type', 'f', '-exec', 'echo', '--']).stdout)
    if GRUB_CONFIG not in paths:
        raise ValueError('missing ' + GRUB_CONFIG)
    original_report = report(source)
    (output / 'source-boot-report.txt').write_text(original_report, encoding='utf-8')
    signature = bmc_build.boot_signature(original_report)
    sys_sig = bmc_build.system_signature(original_report)

    changes = {}
    grub_before_path = before / GRUB_CONFIG.lstrip('/')
    extract(source, GRUB_CONFIG, grub_before_path)
    grub_before = grub_before_path.read_bytes()
    grub_after, menu_title = patch_config(grub_before, label)
    grub_after_path = after / GRUB_CONFIG.lstrip('/')
    grub_after_path.parent.mkdir(parents=True, exist_ok=True)
    grub_after_path.write_bytes(grub_after)
    run([checker, grub_after_path])
    changes[GRUB_CONFIG] = (grub_before, grub_after)

    efi_before = output / 'original-efi.img'
    efi_before.write_bytes(bmc_build.efi_bytes(source, original_report))
    fat_before = fat_inventory(efi_before, output / 'fat-before')
    efi_after = output / 'updated-efi.img'
    shutil.copyfile(efi_before, efi_after)
    fat_updates = {}
    fat_forwarding_stubs = []
    for name, path in fat_before.items():
        if name.lower().endswith('/grub.cfg'):
            data = path.read_bytes()
            if data == grub_before:
                updated_data = grub_after
            elif b'search --no-floppy --set=root -l' in data and b'linuxefi ' in data:
                updated_data, _ = patch_config(data, label)
            elif (
                re.search(rb'(?im)^\s*(?:configfile|source)\s+\S*/efi/boot/grub\.cfg\s*$', data)
                and not re.search(rb'(?im)(?:^|[;&|]\s*)\s*(?:linux|linux16|linuxefi)\b', data)
            ):
                fat_forwarding_stubs.append(name)
                continue
            else:
                raise ValueError('unrecognized EFI grub.cfg: ' + name)
            replacement = output / ('fat-menu-' + str(len(fat_updates)))
            replacement.write_bytes(updated_data)
            run([checker, replacement])
            run(['mcopy', '-o', '-i', efi_after, replacement, name])
            fat_updates[name] = hashlib.sha256(updated_data).hexdigest()

    fat_after = fat_inventory(efi_after, output / 'fat-after')
    if set(fat_before) != set(fat_after):
        raise ValueError('EFI filesystem paths changed')
    for name in fat_before:
        expected_hash = fat_updates.get(name, bmc_build.digest(fat_before[name]))
        if bmc_build.digest(fat_after[name]) != expected_hash:
            raise ValueError('unexpected EFI file change: ' + name)

    record = bmc_build.boot_records(original_report)
    efi_id = next(row[0] for row in record['images'] if row[1] == 'UEFI')
    visible_efi = dict(record['paths']).get(efi_id)
    if fat_updates and visible_efi:
        vis_before = before / visible_efi.lstrip('/')
        extract(source, visible_efi, vis_before)
        if vis_before.read_bytes() != efi_before.read_bytes():
            raise ValueError('visible EFI image differs from El Torito EFI boot image')
        changes[visible_efi] = (vis_before.read_bytes(), efi_after.read_bytes())

    if '/.treeinfo' in paths:
        ti_before_path = before / '.treeinfo'
        extract(source, '/.treeinfo', ti_before_path)
        ti_before = ti_before_path.read_bytes()
        ti_after = bmc_menus.patch_treeinfo(ti_before, changes)
        if ti_after != ti_before:
            changes['/.treeinfo'] = (ti_before, ti_after)

    maps = []
    for name, (_, data) in changes.items():
        if name == visible_efi:
            continue
        target = after / name.lstrip('/')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        maps += ['-map', str(target), name]

    candidate = output / 'candidate.iso.partial'
    run(['cp', '--reflink=always', '--no-clobber', source, candidate])
    if candidate.stat().st_ino == initial.st_ino and candidate.stat().st_dev == initial.st_dev:
        raise ValueError('candidate aliases source inode')
    run(['xorriso', '-abort_on', 'FAILURE', '-dev', candidate] + maps +
        ['-boot_image', 'any', 'replay', '-commit', '-end'])

    final_report = report(candidate)
    (output / 'candidate-boot-report.txt').write_text(final_report, encoding='utf-8')
    if bmc_build.boot_signature(final_report) != signature:
        raise ValueError('El Torito loading parameters changed')
    if bmc_build.system_signature(final_report) != sys_sig:
        raise ValueError('hybrid partition scheme changed')
    if bmc_build.volume_id(candidate) != label:
        raise ValueError('volume label changed')

    if fat_updates:
        efi_before_bytes = efi_before.read_bytes()
        efi_after_bytes = efi_after.read_bytes()
        if len(efi_after_bytes) != len(efi_before_bytes):
            raise ValueError('EFI boot image size changed')
        current_efi = bmc_build.efi_bytes(candidate, final_report)
        if current_efi not in (efi_before_bytes, efi_after_bytes):
            raise ValueError('unexpected EFI extent before patch')
        efi_record = next(r for r in bmc_build.boot_records(final_report)['images'] if r[1] == 'UEFI')
        with candidate.open('r+b') as stream:
            stream.seek(int(efi_record[7]) * 2048)
            stream.write(efi_after_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        if bmc_build.efi_bytes(candidate, final_report) != efi_after_bytes:
            raise ValueError('EFI boot image readback differs')

    if '/.treeinfo' in paths:
        run(['implantisomd5', '--force', '--supported-iso', candidate])
        run(['checkisomd5', candidate])

    final_paths = bmc_build.paths_from_listing(run(['xorriso', '-indev', candidate, '-find', '/', '-type', 'f', '-exec', 'echo', '--']).stdout)
    if paths != final_paths:
        raise ValueError('ISO file inventory changed')

    preserved_targets = list(PRESERVED_PATHS)
    for name in paths:
        if name in changes or name in preserved_targets:
            continue
        if name.lower().startswith(('/boot/', '/efi/rocky/', '/isolinux/')):
            preserved_targets.append(name)
    preserved = {}
    isolinux_bin_check = 'not-present'
    for name in preserved_targets:
        if name not in paths:
            if name in ('/images/pxeboot/vmlinuz', '/images/pxeboot/initrd.img', '/EFI/BOOT/BOOTX64.EFI', '/EFI/BOOT/grubx64.efi'):
                raise ValueError('required boot file missing: ' + name)
            continue
        left, right = output / 'preserve-before', output / 'preserve-after'
        extract(source, name, left)
        extract(candidate, name, right)
        if name.lower() == '/isolinux/isolinux.bin':
            # xorriso -boot_image any replay rewrites the 56-byte boot-info-table
            # (offsets 8..64) with the updated ISO extent metadata; verify all other bytes match.
            lb, rb = left.read_bytes(), right.read_bytes()
            left.unlink()
            right.unlink()
            if len(lb) != len(rb) or len(lb) < 64 or lb[:8] != rb[:8] or lb[64:] != rb[64:]:
                raise ValueError('preserved boot file changed outside boot-info-table: ' + name)
            isolinux_bin_check = 'exact-outside-boot-info-table' if lb != rb else 'byte-identical'
            continue
        lh = bmc_build.digest(left)
        rh = bmc_build.digest(right)
        left.unlink()
        right.unlink()
        if lh != rh:
            raise ValueError('preserved boot file changed: ' + name)
        preserved[name] = lh

    for name, (_, expected_bytes) in changes.items():
        rb = output / 'readback'
        extract(candidate, name, rb)
        if rb.read_bytes() != expected_bytes:
            raise ValueError('changed file readback mismatch: ' + name)
        rb.unlink()

    now = os.lstat(source)
    if (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns) != (
            initial.st_dev, initial.st_ino, initial.st_size, initial.st_mtime_ns) or bmc_build.digest(source) != expected_sha:
        raise ValueError('source changed during build; do not publish candidate')

    final = output / 'candidate.iso'
    candidate.rename(final)
    result = {
        'status': 'built-not-published',
        'source': str(source),
        'source_sha256': expected_sha,
        'candidate': str(final),
        'candidate_sha256': bmc_build.digest(final),
        'candidate_size': final.stat().st_size,
        'volume_id': label,
        'menu_id': MENU_ID,
        'menu_title': menu_title,
        'existing_menu_bytes_preserved': True,
        'changed_files': sorted(changes),
        'efi_menu_changes': sorted(fat_updates),
        'efi_forwarding_stubs': sorted(fat_forwarding_stubs),
        'isolinux_bin_check': isolinux_bin_check,
        'preserved_files': preserved,
        'el_torito': signature,
        'syntax_check': str(checker),
    }
    (output / 'result.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--source-sha256', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        build(args)
    except (OSError, ValueError) as error:
        parser.exit(1, f'Rocky UEFI compatibility build FAILED: {error}\n')


if __name__ == '__main__':
    main()
