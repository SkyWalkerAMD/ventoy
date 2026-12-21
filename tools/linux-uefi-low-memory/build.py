#!/usr/bin/env python3
"""Build, but never publish, an opt-in UEFI low-memory (rmmod tpm) boot entry
for any supported Linux installer ISO (EL 7/8/9/10, Debian 10-13, Ubuntu 20.04-26.04).

Only GRUB's TPM verifier module is unloaded, and only when the operator
explicitly selects the appended UEFI-only menu entry. Default entries, vendor
menus, AST/BMC display entries, kernels, initrds, and EFI executables are
preserved verbatim.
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

MARKER = '# ventoy-uefi-low-memory-v1'
MENU_ID = 'ventoy-uefi-low-memory'
EXISTING_MARKERS = (
    MARKER,
    MENU_ID,
    '# ventoy-rocky-uefi-low-memory-v1',
    'ventoy-rocky-uefi-low-memory',
    '# ventoy-ubuntu24043-uefi-low-memory-v1',
    'ubuntu24043-uefi-low-memory',
)
LINUX_RE = re.compile(r'^([ \t]*)(linux(?:efi)?)[ \t]+(\S+)(.*)$')
INITRD_RE = re.compile(r'^([ \t]*)(initrd(?:efi)?)[ \t]+(\S+)[ \t]*$')
ENTRY_HDR_RE = re.compile(r'''^menuentry\b(?:[^\n{]*?)(?:'([^']+)'|"([^"]+)")[^\n{]*\{\n''')


def _unsafe_line(line):
    return any(ch in line for ch in ('\n', '\r', ';', '#', '`')) or line.rstrip().endswith('\\')


def _is_forwarding_stub(data, source_name, allowed_targets, known_configs=None):
    if re.search(rb'(?im)(?:^|[;&|]\s*)\s*(?:linux|linux16|linuxefi)\b', data):
        return False
    def expand_includes(cfg_name, cfg_data):
        items = list(bmc_menus.included_menus(cfg_name, cfg_data))
        if b'${grub_cpu}' in cfg_data:
            for cpu in ('x86_64', 'i386'):
                expanded = cfg_data.replace(b'${grub_cpu}', cpu.encode('ascii'))
                for candidate in bmc_menus.included_menus(cfg_name, expanded):
                    if candidate not in items and (
                        cpu == 'x86_64' or known_configs is None or candidate.lower() in by_lower
                    ):
                        items.append(candidate)
        return items

    by_lower = {k.lower(): (k, v) for k, v in (known_configs or {}).items()}
    allowed_lower = {t.lower() for t in allowed_targets}
    if known_configs is None:
        includes = expand_includes(source_name, data)
        return bool(includes) and all(inc.lower() in allowed_lower for inc in includes)
    # Trace the include chain through known ISO/FAT grub.cfg files and require
    # every reachable branch to terminate in an actually patched target.
    seen = {source_name.lower()}
    pending = expand_includes(source_name, data)
    if not pending:
        return False
    reached_target = False
    while pending:
        inc = pending.pop()
        key = inc.lower()
        if key in allowed_lower:
            reached_target = True
            continue
        if key in seen:
            continue
        seen.add(key)
        entry = by_lower.get(key)
        if not entry:
            return False
        inc_name, inc_data = entry
        if re.search(rb'(?im)(?:^|[;&|]\s*)\s*(?:linux|linux16|linuxefi)\b', inc_data):
            return False
        nxt = expand_includes(inc_name, inc_data)
        if not nxt:
            return False
        pending.extend(nxt)
    return reached_target


def _select_primary_entry(text):
    candidates = []
    # Match only top-level menuentry blocks (column 0), leaving submenus untouched.
    for match in re.finditer(r'(?m)^menuentry [^\n]+\{\n((?:[ \t][^\n]*\n)+)\}\s*$', text):
        header = text[match.start():match.end()].splitlines()[0]
        if any(tag in header for tag in ('--id ventoy-bmc-', '--id ' + MENU_ID, 'low-memory')):
            continue
        body = match.group(1)
        lines = body.splitlines()
        kernels = [LINUX_RE.fullmatch(line) for line in lines]
        kernels = [k for k in kernels if k and bmc_menus.KERNEL.search(k.group(3))]
        initrds = [INITRD_RE.fullmatch(line) for line in lines]
        initrds = [i for i in initrds if i]
        if len(kernels) != 1 or len(initrds) != 1:
            continue
        if not all(
            LINUX_RE.fullmatch(line)
            or INITRD_RE.fullmatch(line)
            or re.match(r'^[ \t]*(?:set|echo)[ \t]+', line)
            or re.fullmatch(r'[ \t]*insmod[ \t]+[A-Za-z0-9_.+-]+[ \t]*', line)
            for line in lines
        ):
            continue
        k = kernels[0]
        it = initrds[0]
        if _unsafe_line(k.group(0)) or _unsafe_line(it.group(0)):
            raise ValueError('unsafe compound boot command in primary entry')
        kernel_path = k.group(3)
        if kernel_path.endswith('/hwe-vmlinuz') or kernel_path == 'hwe-vmlinuz':
            continue
        args = k.group(4).split()
        if (
            'nomodeset' in args
            or 'rd.live.check' in args
            or 'fips=1' in args
            or 'inst.text' in args
            or any(w.startswith(('inst.rescue', 'rescue', 'auto=true', 'oem-config/enable=true', 'ventoy.bmc=')) for w in args)
        ):
            continue
        hdr_match = ENTRY_HDR_RE.match(header + '\n')
        raw_title = (hdr_match.group(1) or hdr_match.group(2)) if hdr_match else 'Install'
        if any(c in raw_title for c in ("'", '"', '\n', '\r', '\\', '$', '`')):
            raise ValueError(f'unsafe menu title characters: {raw_title!r}')
        prefix_lines = []
        for line in lines:
            if line == k.group(0) or line == it.group(0):
                continue
            if re.match(r'^[ \t]*(?:set[ \t]+|insmod[ \t]+)', line):
                if _unsafe_line(line):
                    raise ValueError('unsafe setup line in primary entry')
                prefix_lines.append(line)
        is_gtk = '/gtk/initrd' in it.group(3)
        is_install_amd = kernel_path.startswith('/install.amd/')
        candidates.append((is_gtk, raw_title, prefix_lines, k.group(0), it.group(0), is_install_amd))

    if not candidates:
        raise ValueError('no supported top-level primary install entry found')
    # Prefer text installer over graphical installer (Debian) to avoid framebuffer issues.
    best_rank = min(c[0] for c in candidates)
    preferred = [c for c in candidates if c[0] == best_rank]
    if len(preferred) != 1:
        raise ValueError(f'ambiguous primary install entries: {[c[1] for c in preferred]!r}')
    return preferred[0]


def compatibility_entry(raw_title, prefix_lines, kernel_line, initrd_line, compact):
    if compact:
        title = 'Install (low-memory; skips GRUB TPM)'
    else:
        base = re.sub(r'^(?:Try or )?Install\s+', '', raw_title).strip() or raw_title
        title = f'{base} (low-memory compatibility; skips GRUB TPM measurement)'
    if any(c in title for c in ("'", '"', '\n', '\r', '\\', '$', '`')):
        raise ValueError(f'unsafe compatibility title: {title!r}')
    # Preserve original leading tabs on linux/linuxefi/initrd/initrdefi lines so
    # iVentoy runtime interception continues to match verbatim.
    setup = ''.join(line + '\n' for line in prefix_lines)
    block = (
        MARKER + '\n'
        'if [ "$grub_platform" = "efi" ]; then\n'
        f"menuentry '{title}' --id {MENU_ID} {{\n"
        '    echo "Compatibility mode: GRUB TPM measurement is skipped for this boot."\n'
        '    echo "Firmware TPM settings and normal boot entries are unchanged."\n'
        '    if rmmod tpm; then\n'
        + setup
        + kernel_line + '\n'
        '        if [ "$?" = "0" ]; then\n'
        + initrd_line + '\n'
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
        '    # loaded before initrd/initrdefi failed (sleep resets grub_errno).\n'
        '    exit 1\n'
        '}\n'
        'fi\n'
    )
    return block, title


def patch_config(original):
    text = original.decode('utf-8')
    if '\x00' in text or '\r' in text:
        raise ValueError('unexpected GRUB encoding or CRLF line endings')
    for marker in EXISTING_MARKERS:
        if marker in text:
            raise ValueError(f'low-memory compatibility entry is already present ({marker})')
    if re.search(r'(?:^|[;&|]\s*)\s*(?:set\s+fallback|rmmod|insmod\s+tpm|source|configfile)\b', text, re.MULTILINE):
        raise ValueError('unsupported GRUB boot policy in target config')
    defaults = re.findall(r'(?:^|[;&|]\s*)\s*set\s+default\b', text, re.MULTILINE)
    if len(defaults) > 1:
        raise ValueError('multiple set default statements require review')
    _, raw_title, prefix_lines, kernel_line, initrd_line, compact = _select_primary_entry(text)
    addition, title = compatibility_entry(raw_title, prefix_lines, kernel_line, initrd_line, compact)
    separator = b'\n' if original.endswith(b'\n') else b'\n\n'
    if original.endswith(b'\n\n'):
        separator = b''
    return original + separator + addition.encode('utf-8'), title


def has_existing_low_memory(data):
    text = data.decode('utf-8', errors='replace')
    if any(marker in text for marker in EXISTING_MARKERS):
        return True
    return bool(re.search(r'(?m)^[ \t]*(?:if[ \t]+)?rmmod[ \t]+tpm(?:[ \t;]|$)', text))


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
    checker = shutil.which('grub2-script-check') or shutil.which('grub-script-check')
    if not checker or any(not shutil.which(name) for name in ('xorriso', 'cp', 'mcopy', 'mdir')):
        raise ValueError('xorriso, GNU cp, mtools and GRUB syntax checker are required')

    output.mkdir(parents=True)
    before, after = output / 'before', output / 'after'
    before.mkdir()
    after.mkdir()
    log = output / 'build.log'
    env = dict(os.environ, LC_ALL='C', LANG='C', MTOOLS_SKIP_CHECK='1')

    def run(argv, optional=False):
        proc = subprocess.run([str(v) for v in argv], capture_output=True, text=True, env=env)
        with log.open('a', encoding='utf-8') as stream:
            stream.write(repr([str(v) for v in argv]) + '\n' + proc.stdout + proc.stderr)
        if proc.returncode and not optional:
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
    original_report = report(source)
    (output / 'source-boot-report.txt').write_text(original_report, encoding='utf-8')
    signature = bmc_build.boot_signature(original_report)
    sys_sig = bmc_build.system_signature(original_report)

    # Identify UEFI-relevant GRUB config(s): EL uses /EFI/BOOT/grub.cfg (leave
    # BIOS-only /boot/grub2/grub.cfg untouched); Debian/Ubuntu use /boot/grub/grub.cfg.
    iso_grub_targets = []
    if '/EFI/BOOT/grub.cfg' in paths:
        iso_grub_targets = ['/EFI/BOOT/grub.cfg']
    elif '/boot/grub/grub.cfg' in paths:
        iso_grub_targets = ['/boot/grub/grub.cfg']
    else:
        raise ValueError('no supported UEFI GRUB configuration (/EFI/BOOT/grub.cfg or /boot/grub/grub.cfg)')

    # Check every grub.cfg first so already-patched ISOs fail cleanly as skipped.
    all_grub_paths = [p for p in paths if p.lower().endswith('/grub.cfg') or p.lower() == '/grub.cfg']
    extracted_grubs = {}
    for p in all_grub_paths:
        dst = before / p.lstrip('/')
        extract(source, p, dst)
        data = dst.read_bytes()
        extracted_grubs[p] = data
        if has_existing_low_memory(data):
            result = {
                'status': 'already-present',
                'source': str(source),
                'source_sha256': expected_sha,
                'volume_id': label,
                'existing_in': p,
            }
            (output / 'result.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
            print(json.dumps(result, indent=2))
            return result

    changes = {}
    menu_title = None
    for target in iso_grub_targets:
        grub_before = extracted_grubs[target]
        grub_after, title = patch_config(grub_before)
        menu_title = menu_title or title
        grub_after_path = after / target.lstrip('/')
        grub_after_path.parent.mkdir(parents=True, exist_ok=True)
        grub_after_path.write_bytes(grub_after)
        run([checker, grub_after_path])
        changes[target] = (grub_before, grub_after)

    efi_before = output / 'original-efi.img'
    efi_before.write_bytes(bmc_build.efi_bytes(source, original_report))
    fat_before = fat_inventory(efi_before, output / 'fat-before')
    efi_after = output / 'updated-efi.img'
    shutil.copyfile(efi_before, efi_after)
    fat_updates = {}
    fat_forwarding_stubs = []
    for name, path in fat_before.items():
        if name.lower().endswith('/grub.cfg') or name.lower() == '::/grub.cfg':
            data = path.read_bytes()
            if has_existing_low_memory(data):
                result = {
                    'status': 'already-present',
                    'source': str(source),
                    'source_sha256': expected_sha,
                    'volume_id': label,
                    'existing_in': name,
                }
                (output / 'result.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
                print(json.dumps(result, indent=2))
                return result
            if iso_grub_targets == ['/EFI/BOOT/grub.cfg'] and data == extracted_grubs['/EFI/BOOT/grub.cfg']:
                updated_data = changes['/EFI/BOOT/grub.cfg'][1]
            elif _is_forwarding_stub(
                data,
                name,
                iso_grub_targets,
                {**extracted_grubs, **{k: v.read_bytes() for k, v in fat_before.items() if k.lower().endswith('/grub.cfg') or k.lower() == '::/grub.cfg'}},
            ):
                fat_forwarding_stubs.append(name)
                continue
            elif re.search(rb'(?im)^[ \t]*linux(?:efi)?[ \t]+', data):
                updated_data, _ = patch_config(data)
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

    for name, algo in [('/md5sum.txt', 'md5'), ('/SHA256SUMS', 'sha256'), ('/SHA512SUMS', 'sha512')]:
        if name in paths:
            orig_path = before / name.lstrip('/')
            extract(source, name, orig_path)
            orig_bytes = orig_path.read_bytes()
            patched_bytes = bmc_menus.patch_checksums(orig_bytes, changes, algo)
            if patched_bytes != orig_bytes:
                changes[name] = (orig_bytes, patched_bytes)

    if '/.treeinfo' in paths:
        ti_before_path = before / '.treeinfo'
        extract(source, '/.treeinfo', ti_before_path)
        ti_before = ti_before_path.read_bytes()
        ti_after = bmc_menus.patch_treeinfo(ti_before, changes)
        if ti_after != ti_before:
            changes['/.treeinfo'] = (ti_before, ti_after)

    maps = []
    for name, (_, data) in changes.items():
        target = after / name.lstrip('/')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if name != visible_efi:
            maps += ['-map', str(target), name]

    candidate = output / 'candidate.iso.partial'
    run(['cp', '--reflink=always', '--no-clobber', source, candidate])
    if candidate.stat().st_ino == initial.st_ino and candidate.stat().st_dev == initial.st_dev:
        raise ValueError('candidate aliases source inode')
    os.chmod(candidate, (candidate.stat().st_mode & 0o7777) | 0o200)

    grown = run(
        ['xorriso', '-abort_on', 'FAILURE', '-dev', candidate] + maps +
        ['-boot_image', 'any', 'replay', '-commit', '-end'],
        optional=True,
    )
    grown_output = (grown.stdout or '') + (grown.stderr or '')
    storage = 'reflink-grow'
    if grown.returncode and bmc_build.hidden_bios_keep(original_report, grown_output):
        candidate.rename(output / 'failed-grow.iso.partial')
        run(['cp', '--reflink=always', '--no-clobber', source, candidate])
        if candidate.stat().st_ino == initial.st_ino and candidate.stat().st_dev == initial.st_dev:
            raise ValueError('candidate aliases source inode')
        os.chmod(candidate, (candidate.stat().st_mode & 0o7777) | 0o200)
        run(
            ['xorriso', '-abort_on', 'FAILURE', '-dev', candidate] + maps +
            ['-boot_image', 'any', 'keep', '-commit', '-end']
        )
        storage = 'reflink-grow-kept-hidden-bios'
        bios = bmc_build.boot_records(original_report)['images'][0]
        with source.open('rb') as left, candidate.open('rb') as right:
            if left.read(32768) != right.read(32768):
                raise ValueError('kept hybrid system area changed')
            left.seek(int(bios[7]) * 2048)
            right.seek(int(bios[7]) * 2048)
            original_bios = left.read(65536)
            if original_bios != right.read(65536):
                raise ValueError('kept hidden BIOS extent changed')
        updated_bios = bmc_build.updated_hidden_bios(original_bios, int(bios[7]))
        with candidate.open('r+b') as stream:
            stream.seek(16 * 2048)
            if stream.read(7) != b'\x01CD001\x01':
                raise ValueError('candidate primary PVD is missing')
            stream.seek(int(bios[7]) * 2048)
            stream.write(updated_bios)
            stream.flush()
            os.fsync(stream.fileno())
            stream.seek(int(bios[7]) * 2048)
            if stream.read(len(updated_bios)) != updated_bios:
                raise ValueError('hidden BIOS boot-info readback differs')
    elif grown.returncode:
        if not args.allow_full_repack or 'Overlapping GPT entries requested' not in grown_output:
            raise ValueError('candidate growth failed; inspect ' + str(log))
        if shutil.disk_usage(output).free < initial.st_size + 2 * 1024 ** 3:
            raise ValueError('not enough free space for explicit full repack')
        candidate.rename(output / 'failed-grow.iso.partial')
        run(
            ['xorriso', '-abort_on', 'FAILURE', '-indev', source, '-outdev', candidate] + maps +
            bmc_build.appended_efi_args(source, original_report, efi_after) + ['-commit', '-end']
        )
        storage = 'full-repack-appended-efi'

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
    else:
        if bmc_build.efi_bytes(candidate, final_report) != efi_before.read_bytes():
            raise ValueError('unchanged EFI boot image was altered')

    if '/.treeinfo' in paths:
        if not shutil.which('implantisomd5') or not shutil.which('checkisomd5'):
            raise ValueError('implantisomd5 and checkisomd5 are required for EL ISOs')
        run(['implantisomd5', '--force', '--supported-iso', candidate])
        run(['checkisomd5', candidate])

    final_paths = bmc_build.paths_from_listing(run(['xorriso', '-indev', candidate, '-find', '/', '-type', 'f', '-exec', 'echo', '--']).stdout)
    if paths != final_paths:
        raise ValueError('ISO file inventory changed')

    preserved = {}
    isolinux_bin_check = 'not-present'
    for name in paths:
        if name in changes:
            continue
        base = PurePosixPath(name).name.lower()
        low = name.lower()
        check_it = (
            low.endswith('grub.cfg')
            or low.endswith(('isolinux.cfg', 'syslinux.cfg'))
            or 'initrd' in base
            or base.startswith(('vmlinuz', 'hwe-vmlinuz'))
            or name.startswith('/ventoy-e610/')
            or low.startswith('/efi/')
            or base.endswith('.efi')
            or base == 'e610-media.json'
            or low in ('/isolinux/isolinux.bin', '/boot/isolinux/isolinux.bin', '/syslinux/isolinux.bin')
        )
        if not check_it:
            continue
        left, right = output / 'preserve-before', output / 'preserve-after'
        extract(source, name, left)
        extract(candidate, name, right)
        if low in ('/isolinux/isolinux.bin', '/boot/isolinux/isolinux.bin', '/syslinux/isolinux.bin'):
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
        initial.st_dev, initial.st_ino, initial.st_size, initial.st_mtime_ns
    ) or bmc_build.digest(source) != expected_sha:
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
        'storage': storage,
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
    parser.add_argument('--allow-full-repack', action='store_true')
    args = parser.parse_args()
    try:
        build(args)
    except (OSError, ValueError) as error:
        parser.exit(1, f'Universal UEFI low-memory build FAILED: {error}\n')


if __name__ == '__main__':
    main()
