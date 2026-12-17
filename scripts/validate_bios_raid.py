"""Validate Intel IMSM BIOS RAID templates, Curtin/Kickstart/Preseed layouts,
and execute preinstall guard + post-install verification with mutation tests."""
import os
import pathlib
import re
import subprocess
import sys
import tempfile
from unittest.mock import patch
import yaml
from pykickstart.parser import KickstartParser
from pykickstart.version import makeVersion
from kickstart_profiles import KICKSTART_VERSIONS


def _extract_bios_raid_guard(preinstall_text):
    start = preinstall_text.index("# Read-only storage verification for an explicitly authorized Intel IMSM BIOS")
    end = preinstall_text.index('echo "Ventoy storage: BIOS IMSM RAID scope verified:')
    end = preinstall_text.index('\n', end) + 1
    return preinstall_text[start:end]


def check_bios_raid_guard(preinstall_text):
    if os.name == 'nt':
        return
    guard_body = _extract_bios_raid_guard(preinstall_text)
    vol_uuid = '1a2b3c4d:5e6f7081:92a3b4c5:d6e7f809'

    scenarios = [
        ('clean', True),
        ('raid0', True),
        ('existing-swap', True),
        ('existing-lvm', True),
        ('duplicate-vg', True),
        ('multi-volume-container', False),
        ('container-extra-spare', False),
        ('degraded', False),
        ('missing-degraded-raid1', False),
        ('inactive-state', False),
        ('wrong-container-meta', False),
        ('wrong-container-export', False),
        ('uuid-mismatch', False),
        ('extra-member', False),
        ('missing-member', False),
        ('external-member', False),
        ('readonly-volume', False),
        ('small-volume', False),
        ('mounted-partition', False),
        ('mounted-member', False),
        ('mounted-member-partition', False),
        ('swap-on-member', False),
        ('nested-md', False),
        ('nested-btrfs', False),
        ('lvm-spans-outside', False),
        ('lvm-missing-pv', False),
        ('post-claim-drift', False),
        ('swap-stuck', False),
    ]

    for scenario, expect_ok in scenarios:
        with tempfile.TemporaryDirectory(prefix='vc-biosraid-guard-') as tmp:
            root = pathlib.Path(tmp)
            dev = root / 'dev'
            sys_block = root / 'sys/block'
            sys_class = root / 'sys/class/block'
            pci = root / 'sys/devices/pci0000:00'
            usb = root / 'sys/devices/pci0000:00/usb1/1-1'
            virt = root / 'sys/devices/virtual/block'
            proc = root / 'proc/self'
            for d in (dev, sys_block, sys_class, pci, usb, virt, proc, dev / 'md'):
                d.mkdir(parents=True, exist_ok=True)
            (proc / 'mountinfo').write_text('')
            (root / 'proc/swaps').write_text('Filename Type Size Used Priority\n')

            def mkdisk(name, serial, devno, external=False):
                base = (usb if external else pci) / name
                (base / 'holders').mkdir(parents=True)
                (base / 'slaves').mkdir(parents=True)
                (base / 'size').write_text('937703088\n')
                (base / 'ro').write_text('0\n')
                (base / 'removable').write_text('1\n' if external else '0\n')
                (base / 'dev').write_text(devno + '\n')
                (base / 'serial').write_text(serial + '\n')
                (sys_block / name).symlink_to(base)
                (sys_class / name).symlink_to(base)
                (dev / name).touch()
                return base

            sda = mkdisk('sda', 'QA-FIRST', '8:0', external=(scenario == 'external-member'))
            sdb = mkdisk('sdb', 'QA-SECOND', '8:16')
            sdc = mkdisk('sdc', 'QA-EXTRA', '8:32')

            # Container md127
            md127 = virt / 'md127'
            for sub in ('md', 'slaves', 'holders'):
                (md127 / sub).mkdir(parents=True)
            (md127 / 'size').write_text('0\n')
            (md127 / 'ro').write_text('0\n')
            (md127 / 'dev').write_text('9:127\n')
            (md127 / 'md/metadata_version').write_text(
                'external:ddf\n' if scenario == 'wrong-container-meta' else 'external:imsm\n'
            )
            (md127 / 'slaves/sda').symlink_to(sda)
            (md127 / 'slaves/sdb').symlink_to(sdb)
            if scenario == 'container-extra-spare':
                (md127 / 'slaves/sdc').symlink_to(sdc)
            (sys_block / 'md127').symlink_to(md127)
            (sys_class / 'md127').symlink_to(md127)
            (dev / 'md127').touch()
            (dev / 'md/imsm0').symlink_to(dev / 'md127')

            # Logical volume md126
            md126 = virt / 'md126'
            for sub in ('md', 'slaves', 'holders'):
                (md126 / sub).mkdir(parents=True)
            (md126 / 'size').write_text('100000000\n' if scenario == 'small-volume' else '890806272\n')
            (md126 / 'ro').write_text('1\n' if scenario == 'readonly-volume' else '0\n')
            (md126 / 'dev').write_text('9:126\n')
            (md126 / 'md/metadata_version').write_text('external:/md127/0\n')
            (md126 / 'md/level').write_text('raid0\n' if scenario == 'raid0' else 'raid1\n')
            # Linux md.c omits md/degraded for raid0; raid1 missing md/degraded must fail.
            if scenario not in ('raid0', 'missing-degraded-raid1'):
                (md126 / 'md/degraded').write_text('1\n' if scenario == 'degraded' else '0\n')
            (md126 / 'md/array_state').write_text('inactive\n' if scenario == 'inactive-state' else 'clean\n')
            (md126 / 'slaves/sda').symlink_to(sda)
            if scenario != 'missing-member':
                (md126 / 'slaves/sdb').symlink_to(sdb)
            if scenario == 'extra-member':
                (md126 / 'slaves/sdc').symlink_to(sdc)
            (sys_block / 'md126').symlink_to(md126)
            (sys_class / 'md126').symlink_to(md126)
            (dev / 'md126').touch()

            # Partition md126p1
            p1 = md126 / 'md126p1'
            (p1 / 'holders').mkdir(parents=True)
            (p1 / 'partition').write_text('1\n')
            (p1 / 'dev').write_text('259:1\n')
            (sys_class / 'md126p1').symlink_to(p1)
            (dev / 'md126p1').touch()

            if scenario == 'multi-volume-container':
                md125 = virt / 'md125'
                for sub in ('md', 'slaves', 'holders'):
                    (md125 / sub).mkdir(parents=True)
                (md125 / 'size').write_text('890806272\n')
                (md125 / 'ro').write_text('0\n')
                (md125 / 'dev').write_text('9:125\n')
                (md125 / 'md/metadata_version').write_text('external:/md127/1\n')
                (md125 / 'slaves/sda').symlink_to(sda)
                (md125 / 'slaves/sdb').symlink_to(sdb)
                (sys_block / 'md125').symlink_to(md125)
                (sys_class / 'md125').symlink_to(md125)
                (dev / 'md125').touch()

            if scenario == 'mounted-partition':
                (proc / 'mountinfo').write_text('1 2 259:1 / /target rw - ext4 /dev/md126p1 rw\n')
            if scenario == 'mounted-member':
                (proc / 'mountinfo').write_text('1 2 8:0 / /target rw - ext4 /dev/sda rw\n')
            if scenario == 'mounted-member-partition':
                sda1 = sda / 'sda1'
                sda1.mkdir()
                (sda1 / 'partition').write_text('1\n')
                (sda1 / 'dev').write_text('8:1\n')
                (sys_class / 'sda1').symlink_to(sda1)
                (dev / 'sda1').touch()
                (proc / 'mountinfo').write_text('1 2 8:1 / /target rw - ext4 /dev/sda1 rw\n')
            if scenario == 'swap-on-member':
                (root / 'proc/swaps').write_text(
                    'Filename Type Size Used Priority\n' + str(dev / 'sda') + ' partition 1024 0 -2\n'
                )
            if scenario in ('existing-swap', 'swap-stuck'):
                (root / 'proc/swaps').write_text(
                    'Filename Type Size Used Priority\n' + str(dev / 'md126p1') + ' partition 1024 0 -2\n'
                )

            bindir = root / 'bin'
            bindir.mkdir()
            md_uuid_out = 'deadbeef:00000000:00000000:00000000' if scenario == 'uuid-mismatch' else vol_uuid
            md_cont_out = str(dev / 'md125') if scenario == 'wrong-container-export' else str(dev / 'md/imsm0')
            pvs_lines = ''
            if scenario == 'existing-lvm':
                pvs_lines = f"{dev / 'md126p1'}|oldvg|111111-aaaa\n"
            elif scenario == 'duplicate-vg':
                pvs_lines = f"{dev / 'md126p1'}|ubuntu-vg|111111-aaaa\n{dev / 'sdc'}|ubuntu-vg|222222-bbbb\n"
            elif scenario == 'lvm-spans-outside':
                pvs_lines = f"{dev / 'md126p1'}|spanvg|111111-aaaa\n{dev / 'sdc'}|spanvg|111111-aaaa\n"
            elif scenario == 'lvm-missing-pv':
                pvs_lines = f"{dev / 'md126p1'}|badvg|111111-aaaa\n[unknown]|badvg|111111-aaaa\n"

            (root / 'pvs.out').write_text(pvs_lines)
            cmds = {
                'udevadm': '''case "$1" in settle) exit 0;; esac
case "$*" in */sda) echo ID_SERIAL_SHORT=QA-FIRST; echo ID_BUS=ata;; */sdb) echo ID_SERIAL_SHORT=QA-SECOND; echo ID_BUS=ata;; */sdc) echo ID_SERIAL_SHORT=QA-EXTRA; echo ID_BUS=ata;; esac''',
                'lsblk': '''case "$*" in *TRAN*) echo sata;; esac''',
                'mdadm': f'''case "$*" in
  */md126) echo MD_UUID={md_uuid_out}; echo MD_CONTAINER={md_cont_out};;
  */md127) echo MD_METADATA=imsm; echo MD_UUID=aaaa1111:bbbb2222:cccc3333:dddd4444;;
  */md125) echo MD_UUID=99999999:88888888:77777777:66666666; echo MD_CONTAINER={dev / 'md/imsm0'};;
esac''',
                'blkid': f'''[ "$1" != -V ] || {{ echo 'blkid from util-linux 2.38'; exit 0; }}
if [ "$2" = -i ]; then echo LOGICAL_SECTOR_SIZE=512; exit 0; fi
for arg; do last=$arg; done
case "$SCENARIO:$last" in
  nested-md:*/md126p1) echo linux_raid_member;;
  nested-btrfs:*/md126p1) echo btrfs;;
  existing-lvm:*/md126p1|duplicate-vg:*/md126p1|lvm-spans-outside:*/md126p1|lvm-missing-pv:*/md126p1) echo LVM2_member;;
esac''',
                'btrfs': 'echo "num_devices 2"',
                'pvs': 'cat "$ROOT/pvs.out"',
                'swapoff': '''echo "$1" >> "$ROOT/swapoff.log"
if [ "$SCENARIO" != swap-stuck ]; then
  printf 'Filename Type Size Used Priority\\n' > "$ROOT/proc/swaps"
fi''',
                'vgrename': 'echo "$1|$2" >> "$ROOT/vgrename.log"',
            }
            for name, body in cmds.items():
                p = bindir / name
                p.write_text('#!/bin/sh\n' + body + '\n')
                p.chmod(0o755)

            script = guard_body
            script = script.replace('/sys/', str(root / 'sys') + '/')
            script = script.replace('/proc/', str(root / 'proc') + '/')
            script = script.replace('/dev/', str(root / 'dev') + '/')
            script = script.replace('/tmp/ventoy-biosraid.XXXXXX', str(root / 'scope.XXXXXX'))
            script = script.replace('/usr/sbin/blkid', str(bindir / 'blkid')).replace('/sbin/blkid', str(bindir / 'blkid'))
            script = script.replace('[ -b ', '[ -e ')

            runner = script + '\necho PRE_CLAIM_OK\n'
            if scenario == 'post-claim-drift':
                runner += f'echo 1 > "{md126 / "ro"}"\n'
            runner += 'vc_storage_prepare\necho "RESULT=$disk|$vc_imsm_container|$vc_imsm_level|$vc_imsm_members_csv"\n'
            env = dict(os.environ, ROOT=str(root), SCENARIO=scenario, PATH=str(bindir) + os.pathsep + os.environ['PATH'])
            res = subprocess.run(['/bin/sh', '-eu', '-c', runner], text=True, capture_output=True, env=env, timeout=15)
            assert (res.returncode == 0) == expect_ok, (scenario, expect_ok, res.returncode, res.stdout, res.stderr)
            if expect_ok:
                want_level = 'raid0' if scenario == 'raid0' else 'raid1'
                assert f'RESULT=md126|md127|{want_level}|sda,sdb' in res.stdout, (scenario, res.stdout)
                if scenario == 'existing-swap':
                    assert str(dev / 'md126p1') in (root / 'swapoff.log').read_text()
                if scenario == 'duplicate-vg':
                    assert '111111-aaaa|vc_rebuild_111111aaaa' in (root / 'vgrename.log').read_text()
            else:
                if scenario not in ('post-claim-drift', 'swap-stuck'):
                    assert 'PRE_CLAIM_OK' not in res.stdout, (scenario, res.stdout)
                    assert not (root / 'swapoff.log').exists()
                    assert not (root / 'vgrename.log').exists()


def check_bios_raid_installed(installed_text, firmware='uefi'):
    if os.name == 'nt':
        return
    vol_uuid = '1a2b3c4d:5e6f7081:92a3b4c5:d6e7f809'
    if firmware == 'uefi':
        cases = (
            ('ok-apply', True),
            ('ok-apply-raid0', True),
            ('ok-check', True),
            ('degraded', False),
            ('missing-degraded-raid1', False),
            ('uuid-mismatch', False),
            ('wrong-member', False),
            ('boot-different-md', False),
            ('missing-efi-vendor', False),
        )
    else:
        cases = (
            ('ok-bios-apply', True),
            ('ok-bios-apply-grub1', True),
            ('ok-bios-check', True),
            ('missing-grub-cfg', False),
        )
    for scenario, expect_ok in cases:
        with tempfile.TemporaryDirectory(prefix='vc-biosraid-inst-') as tmp:
            root = pathlib.Path(tmp)
            dev = root / 'dev'
            sys_block = root / 'sys/block'
            sys_class = root / 'sys/class/block'
            virt = root / 'sys/devices/virtual/block'
            pci = root / 'sys/devices/pci0000:00'
            for d in (dev, sys_block, sys_class, virt, pci, root / 'boot/efi/EFI/ubuntu', root / 'boot/grub2', root / 'etc/mdadm', root / 'etc/initramfs-tools', root / 'run', root / 'var/lib/ventoy-center'):
                d.mkdir(parents=True, exist_ok=True)
            if firmware == 'uefi':
                if scenario != 'missing-efi-vendor':
                    (root / 'boot/efi/EFI/ubuntu/shimx64.efi').write_text('shim')
                    (root / 'boot/efi/EFI/ubuntu/grubx64.efi').write_text('grub')
                if scenario == 'ok-check':
                    (root / 'boot/efi/EFI/BOOT').mkdir(parents=True, exist_ok=True)
                    (root / 'boot/efi/EFI/BOOT/BOOTX64.EFI').write_text('shim')
                    (root / 'boot/efi/EFI/BOOT/grubx64.efi').write_text('grub')
            else:
                if scenario != 'missing-grub-cfg':
                    (root / 'boot/grub2/grub.cfg').write_text('# grub2\n')

            def mkdisk(name, serial):
                base = pci / name
                base.mkdir(parents=True)
                (base / 'serial').write_text(serial + '\n')
                (sys_block / name).symlink_to(base)
                (sys_class / name).symlink_to(base)
                (dev / name).touch()
                return base

            sda = mkdisk('sda', 'QA-FIRST')
            sdb = mkdisk('sdb', 'QA-SECOND')
            sdc = mkdisk('sdc', 'QA-OTHER')

            md127 = virt / 'md127'
            (md127 / 'md').mkdir(parents=True)
            (md127 / 'md/metadata_version').write_text('external:imsm\n')
            (sys_block / 'md127').symlink_to(md127)
            (sys_class / 'md127').symlink_to(md127)

            md126 = virt / 'md126'
            for sub in ('md', 'slaves'):
                (md126 / sub).mkdir(parents=True)
            (md126 / 'md/metadata_version').write_text('external:/md127/0\n')
            (md126 / 'md/level').write_text('raid0\n' if scenario == 'ok-apply-raid0' else 'raid1\n')
            if scenario not in ('ok-apply-raid0', 'missing-degraded-raid1'):
                (md126 / 'md/degraded').write_text('1\n' if scenario == 'degraded' else '0\n')
            (md126 / 'slaves/sda').symlink_to(sda)
            (md126 / 'slaves' / ('sdc' if scenario == 'wrong-member' else 'sdb')).symlink_to(sdc if scenario == 'wrong-member' else sdb)
            (sys_block / 'md126').symlink_to(md126)
            (sys_class / 'md126').symlink_to(md126)
            for pnum in (1, 2, 4):
                p = md126 / f'md126p{pnum}'
                p.mkdir()
                (p / 'partition').write_text(f'{pnum}\n')
                (sys_class / f'md126p{pnum}').symlink_to(p)
                (dev / f'md126p{pnum}').touch()

            md125 = virt / 'md125'
            (md125 / 'md125p2').mkdir(parents=True)
            (md125 / 'md125p2/partition').write_text('2\n')
            (sys_class / 'md125p2').symlink_to(md125 / 'md125p2')
            (dev / 'md125p2').touch()

            bindir = root / 'bin'
            bindir.mkdir()
            boot_dev = dev / ('md125p2' if scenario == 'boot-different-md' else 'md126p2')
            uuid_val = '00000000:11111111:22222222:33333333' if scenario == 'uuid-mismatch' else vol_uuid
            stubs = {
                'udevadm': 'exit 0',
                'lsblk': 'exit 0',
                'findmnt': f'''case "$4" in
  /) echo "{dev / 'md126p4'}";;
  /boot) echo "{boot_dev}";;
  /boot/efi) echo "{dev / 'md126p1'}";;
esac''',
                'mdadm': f'''if [ "$2" = --scan ]; then
  echo "ARRAY metadata=imsm UUID=aaaa1111:bbbb2222:cccc3333:dddd4444"
  echo "ARRAY /dev/md/Volume0 container=aaaa1111:bbbb2222:cccc3333:dddd4444 member=0 UUID={uuid_val}"
else
  echo "MD_UUID={uuid_val}"
fi''',
                'update-initramfs': 'echo "$*" > "$ROOT/initramfs.log"',
                'grub-install': 'echo "grub-install $*" > "$ROOT/grub.log"',
            }
            if scenario != 'ok-bios-apply-grub1':
                stubs['grub2-install'] = 'echo "grub2-install $*" > "$ROOT/grub.log"'
            for name, body in stubs.items():
                p = bindir / name
                p.write_text('#!/bin/sh\n' + body + '\n')
                p.chmod(0o755)

            script = installed_text
            if scenario == 'ok-bios-apply-grub1':
                script = script.replace('command -v grub2-install', 'false')
            for prefix in ('/sys/', '/dev/', '/boot/efi', '/boot/grub', '/etc/mdadm', '/etc/initramfs-tools', '/run/', '/var/lib/ventoy-center'):
                script = script.replace(prefix, str(root) + prefix)
            # Keep findmnt paths / /boot /boot/efi intact on the findmnt call lines.
            script = script.replace(f'partition_parent_md {root}/boot/efi', 'partition_parent_md /boot/efi')
            mode = '--check' if scenario in ('ok-check', 'ok-bios-check') else '--apply'
            env = dict(os.environ, ROOT=str(root), PATH=str(bindir) + os.pathsep + os.environ['PATH'])
            res = subprocess.run(['/bin/bash', '-c', script, 'bios-raid-installed', mode], text=True, capture_output=True, env=env, timeout=15)
            assert (res.returncode == 0) == expect_ok, (firmware, scenario, res.returncode, res.stdout, res.stderr)
            if scenario in ('ok-apply', 'ok-apply-raid0'):
                assert (root / 'boot/efi/EFI/BOOT/BOOTX64.EFI').read_text() == 'shim'
                assert 'metadata=imsm' in (root / 'etc/mdadm/mdadm.conf').read_text()
                assert (root / 'initramfs.log').read_text().strip() == '-u -k all'
                assert 'imsm:' in (root / 'var/lib/ventoy-center/bios-raid-target-serials').read_text()
            if scenario == 'ok-bios-apply':
                assert (root / 'grub.log').read_text().strip() == f'grub2-install --target=i386-pc {dev / "md126"}'
            if scenario == 'ok-bios-apply-grub1':
                assert (root / 'grub.log').read_text().strip() == f'grub-install --target=i386-pc {dev / "md126"}'


def check_bios_raid_suite(fixtures_root):
    root = pathlib.Path(fixtures_root) / 'bios-raid'
    count = 0
    for folder in sorted(root.glob('*/*')):
        guard = (folder / 'preinstall.sh').read_text()
        installed = (folder / 'raid-installed.sh').read_text()
        for script in (guard, installed):
            subprocess.run(['bash', '-n'], input=script, text=True, check=True)
        assert guard.index('BIOS IMSM RAID scope verified') < guard.index('"state":"installing"')
        assert guard.index('\nvc_storage_prepare\n') > guard.index('"state":"installing"')
        assert '$disk2' not in guard
        assert 'wipefs ' not in guard and 'vgremove ' not in guard
        if (folder / 'user-data').exists():
            assert folder.name == 'uefi', 'Ubuntu BIOS IMSM RAID must only render for UEFI'
            source = re.search(r"<<'VC_UBUNTU_STORAGE'\n(.*?)\nVC_UBUNTU_STORAGE", guard, re.S).group(1)
            namespace = {'__name__': 'bios_raid_test'}
            exec(compile(source, 'bios-raid-storage', 'exec'), namespace)
            original = yaml.safe_load((folder / 'user-data').read_text())
            assert 'mdadm' in original['autoinstall']['packages']
            for command in original['autoinstall']['late-commands']:
                subprocess.run(['bash', '-n'], input=command, text=True, check=True)
            with tempfile.TemporaryDirectory() as directory:
                path = pathlib.Path(directory) / 'config.yaml'
                path.write_text(yaml.safe_dump(original))
                with patch.dict(os.environ, VC_STORAGE_SIZES_MIB='2560 16384 32768 65536'):
                    namespace['bind_bios_raid'](str(path), 'md126', 'md127', 'raid1', ['sda', 'sdb'])
                result = yaml.safe_load(path.read_text())['autoinstall']['storage']['config']
                disks = [x for x in result if x['type'] == 'disk']
                assert [x['path'] for x in disks] == ['/dev/sda', '/dev/sdb']
                assert all(x['preserve'] is True and x['grub_device'] is False for x in disks)
                raids = [x for x in result if x['type'] == 'raid']
                assert len(raids) == 2
                cont, vol = raids[0], raids[1]
                assert cont['name'] == 'md127' and cont['path'] == '/dev/md127' and cont['raidlevel'] == 'container' and cont['metadata'] == 'imsm'
                assert cont['devices'] == ['vc-imsm-disk-0', 'vc-imsm-disk-1'] and cont['preserve'] is True
                assert 'container' not in cont
                assert vol['name'] == 'md126' and vol['path'] == '/dev/md126' and vol['raidlevel'] == 'raid1' and vol['container'] == 'vc-imsm-container'
                assert vol['preserve'] is True and vol['wipe'] == 'superblock' and vol['ptable'] == 'gpt'
                assert 'devices' not in vol and 'spare_devices' not in vol and 'grub_device' not in vol
                parts = [x for x in result if x['type'] == 'partition']
                assert len(parts) == 7 and all(p['device'] == 'vc-imsm-vol' for p in parts)
                assert parts[0]['flag'] == 'boot' and parts[0]['grub_device'] is True
                assert parts[-1]['size'] == -1
                unchanged = path.read_bytes()
                try:
                    namespace['bind_bios_raid'](str(path), 'md126', 'md127', 'raid1', ['sdc', 'sdd'])
                except ValueError:
                    pass
                else:
                    raise AssertionError('replaced an already bound BIOS RAID layout')
                assert path.read_bytes() == unchanged
        elif (folder / 'kickstart.cfg').exists():
            profile = folder.parent.name
            version = KICKSTART_VERSIONS[profile]
            parser = KickstartParser(makeVersion(version), followIncludes=False)
            parser.readKickstart(str(folder / 'kickstart.cfg'))
            recipe = re.search(r'<<VC_SINGLE_KS\n(.*?)\nVC_SINGLE_KS', guard, re.S).group(1)
            recipe = recipe.replace('$vc_imsm_members_csv', 'sda,sdb').replace('$disk', 'md126')
            for name, size in zip(('tmp', 'swap', 'var', 'root'), (2560, 16384, 32768, 65536)):
                recipe = recipe.replace('$vc_' + name + '_mib', str(size))
            parser = KickstartParser(makeVersion(version), followIncludes=False)
            parser.readKickstartFromString(recipe)
            assert 'ignoredisk --only-use=md126,sda,sdb' in recipe
            assert 'clearpart --all --initlabel --disklabel=gpt --drives=md126' in recipe
            assert 'bootloader --boot-drive=md126' in recipe
            assert '--ondisk=md126' in recipe and 'sdc' not in recipe
        else:
            assert 'partman-lvm/device_remove_lvm boolean true' in guard
            assert 'partman-md/device_remove_md boolean false' in guard
            assert 'partman-md/device_remove_md boolean true' not in guard
            assert 'partman-auto/method string regular' in guard
        count += 1
    assert count >= 28, count
    check_bios_raid_guard((root / 'ubuntu-22.04/uefi/preinstall.sh').read_text())
    check_bios_raid_guard((root / 'debian-12/uefi/preinstall.sh').read_text())
    check_bios_raid_installed((root / 'ubuntu-22.04/uefi/raid-installed.sh').read_text(), 'uefi')
    check_bios_raid_installed((root / 'rocky-9/bios/raid-installed.sh').read_text(), 'bios')
    print('BIOS IMSM RAID layouts, guards, post-install checks and mutation tests verified:', count, 'profiles/firmware combinations')


if __name__ == '__main__':
    check_bios_raid_suite(sys.argv[1])
