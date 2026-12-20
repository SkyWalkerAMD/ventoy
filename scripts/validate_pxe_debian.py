"""Run the actual generated d-i shell client against disposable hardware and API fixtures."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def debian_client_source(wrapper):
    encoded = re.search(r"printf '%s' '([A-Za-z0-9+/=]+)'", wrapper)
    if encoded:
        return base64.b64decode(encoded.group(1)).decode()
    literal = re.search(r"printf '%b' '([^']*)'", wrapper)
    assert literal, 'Missing embedded native Debian client'
    # Debian 10 uses BusyBox printf instead of its unavailable base64 applet.
    return re.sub(r"\\0([0-7]{3})", lambda m: chr(int(m.group(1), 8)), literal.group(1))


def check_debian_client(wrapper):
    source = debian_client_source(wrapper)
    if os.name == "nt":
        return
    for scenario in ("single", "xfs", "bad-fs", "cancel-fs", "usb", "multiple", "second-blocked", "unknown", "fc-path", "fc-udev", "multipath", "busybox-blkid", "probe-empty-zero", "probe-error", "probe-ambiguous", "btrfs-single", "btrfs-multi", "no-disk", "late-disk", "unsupported-storage", "mounted", "swap", "swap-mounted", "swap-readonly", "swap-cancel", "readonly", "raid", "preset", "changed", "mismatch", "select-second", "bad-choice", "cancel", "blank", "blocked-choice", "local-changed", "local-mismatch", "legacy-multiple", "no-stty", "raid-pair", "raid-duplicate", "raid-cancel", "raid-small", "raid-readonly", "single-rebuild", "rebuild-cancel", "rebuild-changed", "rebuild-usb", "slow-choice", "auth-changed", "install-unreachable", "auto-raid1", "auto-raid1-similar", "auto-raid1-os-pair", "auto-raid1-cancel", "auto-raid1-blank", "auto-raid1-size-mismatch", "auto-raid1-three-disks", "auto-raid1-unknown-third", "auto-raid1-dup-usb-serial", "auto-raid1-isw-blocked", "auto-raid1-server-mismatch", "auto-raid1-empty-server-status", "auto-raid1-reverse-mismatch", "bios-raid", "bios-raid-manual", "bios-raid-extra-disk", "bios-raid-raid0", "bios-raid-assemble", "bios-raid-multi-volume", "bios-raid-cancel", "bios-raid-degraded", "bios-raid-changed", "bios-raid-swap", "bios-raid-external-member", "bios-raid-mounted", "bios-raid-legacy-single-internal"):
        with tempfile.TemporaryDirectory(prefix="vc-debian-") as directory:
            root = Path(directory)
            devices = root / "devices/pci0000:00"
            blocks = root / "sys/block"
            blocks.mkdir(parents=True)
            (root/'dev').mkdir()
            proc = root / "proc/self"
            proc.mkdir(parents=True)
            (proc / "mountinfo").write_text("")
            (root / "proc/swaps").write_text("Filename Type Size Used Priority\n")
            (root / "proc/cmdline").write_text("BOOTIF=01-02-00-00-00-01-01\n")
            (root / "proc/uptime").write_text("12.50 0.00\n")
            net = root / "sys/class/net/eth0"
            net.mkdir(parents=True)
            (net / "address").write_text("02:00:00:00:01:01\n")
            def disk(name, serial, external=False):
                p = devices / ("usb1/1-1" if external else name) / name
                if scenario == 'fc-path':
                    p = devices / 'host2/rport-2:0-3/target2:0:3/block' / name
                p.mkdir(parents=True)
                for field, value in {"size":"268435456", "dev":"8:0" if name == "sda" else ("8:16" if name == "sdb" else ("8:32" if name == "sdc" else "8:48")), "removable":"1" if external else "0", "ro":"0", "serial":serial}.items():
                    (p / field).write_text(value+"\n")
                (blocks / name).symlink_to(p)
                (root/'dev'/name).touch()
                return p
            first = disk("sda", "FIRST")
            if scenario in ("no-disk", "late-disk"):
                (blocks / "sda").unlink()
            multi = scenario.startswith(('raid-', 'bios-raid', 'auto-raid1')) or scenario in ("multiple", "second-blocked", "preset", "usb", "select-second", "bad-choice", "cancel", "blank", "blocked-choice", "local-changed", "local-mismatch", "legacy-multiple", "no-stty", "rebuild-usb", "slow-choice", "auth-changed")
            if multi:
                second = disk("sdb", "SECOND", scenario in ("usb", "rebuild-usb", "bios-raid-external-member"))
                if scenario in ("second-blocked", "blocked-choice"): (second / "ro").write_text("1\n")
                if scenario == "auto-raid1-similar": (second / "size").write_text("280000000\n")
                if scenario in ("auto-raid1-size-mismatch", "auto-raid1-reverse-mismatch"): (second / "size").write_text("536870912\n")
            if scenario in ("auto-raid1-three-disks", "bios-raid-extra-disk"):
                disk("sdc", "THIRD")
            if scenario == "auto-raid1-os-pair":
                (first / "size").write_text("1073741824\n")
                third = disk("sdc", "THIRD")
                (third / "size").write_text("268435456\n")
                fourth = disk("sdd", "FOURTH")
                (fourth / "size").write_text("1073741824\n")
            if scenario == "auto-raid1-unknown-third":
                third = disk("sdc", "THIRD")
                (blocks / "sdc").unlink()
                unk = root / "unknown/sdc"
                unk.parent.mkdir(parents=True, exist_ok=True)
                third.rename(unk)
                (blocks / "sdc").symlink_to(unk)
            if scenario == "auto-raid1-dup-usb-serial":
                disk("sdc", "FIRST", external=True)
            if scenario.startswith('bios-raid'):
                (root / 'dev/md').mkdir(exist_ok=True)
                md127 = root / 'devices/virtual/block/md127'
                (md127 / 'md').mkdir(parents=True)
                (md127 / 'slaves').mkdir()
                (md127 / 'size').write_text('0\n')
                (md127 / 'md/metadata_version').write_text('external:imsm\n')
                (md127 / 'slaves/sda').symlink_to(first)
                (md127 / 'slaves/sdb').symlink_to(second)
                (root / 'dev/md127').touch()
                (root / 'dev/md/imsm0').symlink_to(root / 'dev/md127')
                md126 = root / 'devices/virtual/block/md126'
                (md126 / 'md').mkdir(parents=True)
                (md126 / 'slaves').mkdir()
                (md126 / 'holders').mkdir()
                (md126 / 'size').write_text('890806272\n')
                (md126 / 'ro').write_text('0\n')
                (md126 / 'dev').write_text('9:126\n')
                (md126 / 'md/metadata_version').write_text('external:/md127/0\n')
                (md126 / 'md/level').write_text('raid0\n' if scenario == 'bios-raid-raid0' else 'raid1\n')
                if scenario != 'bios-raid-raid0':
                    (md126 / 'md/degraded').write_text('1\n' if scenario == 'bios-raid-degraded' else '0\n')
                (md126 / 'md/array_state').write_text('clean\n')
                (md126 / 'slaves/sda').symlink_to(first)
                (md126 / 'slaves/sdb').symlink_to(second)
                (root / 'dev/md126').touch()
                if scenario != 'bios-raid-assemble':
                    (blocks / 'md127').symlink_to(md127)
                    (blocks / 'md126').symlink_to(md126)
                if scenario == 'bios-raid-multi-volume':
                    md125 = root / 'devices/virtual/block/md125'
                    (md125 / 'md').mkdir(parents=True)
                    (md125 / 'size').write_text('890806272\n')
                    (md125 / 'md/metadata_version').write_text('external:/md127/1\n')
                    (blocks / 'md125').symlink_to(md125)
                if scenario == 'bios-raid-mounted':
                    (proc / 'mountinfo').write_text('1 2 9:126 / /target rw - ext4 /dev/md126 rw\n')
                if scenario == 'bios-raid-swap':
                    (root / 'proc/swaps').write_text('Filename Type Size Used Priority\n/dev/md126 partition 1024 0 -2\n')
            if scenario.startswith('raid-'):
                (first/'size').write_text('268435456\n')
                if scenario!='raid-small': (second/'size').write_text('268435456\n')
                else: (second/'size').write_text('200000\n')
                if scenario=='raid-readonly': (second/'ro').write_text('1\n')
            if scenario in ("readonly", "swap-readonly"): (first / "ro").write_text("1\n")
            if scenario == "unknown":
                (blocks / "sda").unlink()
                unknown = root / "unknown/sda";unknown.parent.mkdir()
                first.rename(unknown); (blocks / "sda").symlink_to(unknown)
            if scenario in ("mounted", "swap-mounted"): (proc / "mountinfo").write_text("1 2 8:0 / /target rw - ext4 /dev/sda rw\n")
            if scenario.startswith("swap"): (root / "proc/swaps").write_text("Filename Type Size Used Priority\n/dev/sda partition 1024 0 -2\n")
            bindir = root / "bin";bindir.mkdir()
            commands = {
                "anna-install":"exit 0",
                "udevadm":'''case "$1" in settle) exit 0;; esac
echo 'ID_MODEL=Model "quoted"'
case "$SCENARIO" in fc-udev) echo ID_BUS=scsi; echo ID_PATH=pci-0000:01:00.0-fc-0x50-lun-0;; multipath) echo DM_MULTIPATH_DEVICE_PATH=1;; *) echo ID_BUS=ata;; esac''',
                "blkid":'''[ "$SCENARIO" != busybox-blkid ] || exit 0
[ "$1" != -V ] || { echo 'blkid from util-linux 2.33'; exit 0; }
if [ "$2" = -i ]; then test "$SCENARIO" = probe-empty-zero || echo LOGICAL_SECTOR_SIZE=512; exit 0; fi
for arg; do last=$arg; done
case "$SCENARIO" in probe-error) exit 4;; probe-ambiguous) exit 8;; btrfs-*) echo btrfs;; unsupported-storage|auto-raid1-isw-blocked) echo isw_raid_member;; raid) echo linux_raid_member;; bios-raid*) case "$last" in */sda|*/sdb) echo isw_raid_member;; esac;; single-rebuild|rebuild-*) case "$last" in */sda) echo LVM2_member;; esac;; esac''',
                "mdadm":'''if [ "$1" = --assemble ]; then
  if [ "$SCENARIO" = bios-raid-assemble ]; then
    ln -sf "$ROOT/devices/virtual/block/md127" "$ROOT/sys/block/md127"
    ln -sf "$ROOT/devices/virtual/block/md126" "$ROOT/sys/block/md126"
  fi
elif [ "$1" = --detail ]; then
  case "$3" in
    */md126) echo 'MD_UUID=1a2b3c4d:5e6f7081:92a3b4c5:d6e7f809'; echo "MD_CONTAINER=$ROOT/dev/md/imsm0";;
    */md127) echo 'MD_METADATA=imsm'; echo 'MD_UUID=aaaa1111:bbbb2222:cccc3333:dddd4444';;
  esac
fi''',
                "btrfs":'''if [ "$1" = filesystem ]; then printf 'Total devices 1 FS bytes used 0\\n  devid 1 size 512 used 0 path %s\\n' "$4"; exit 0; fi
echo 'flags 0x1'; echo 'csum 0x123 [match]'
if [ "$SCENARIO" = btrfs-single ]; then echo 'num_devices 1'; else echo 'num_devices 2'; fi''',
                "sleep":'''if [ "$SCENARIO" = late-disk ]; then ln -s "$ROOT/devices/pci0000:00/sda/sda" "$ROOT/sys/block/sda"; fi''',
                # cdebconf sends protocol commands on inherited fd 3 and keeps
                # original stdio on 4-6. The local chooser must preserve these.
                "debconf-set-selections":'''set -eu
printf 'SET partman-auto/disk\\n' >&3
IFS= read -r original <&4
test "$original" = preserved-input
printf 'preserved-output\\n' >&5
printf 'preserved-error\\n' >&6
cp "$1" "$ROOT/applied.cfg"''',
                "debconf-get":'printf \'touch "%s/guard-passed"\\n\' "$ROOT"',
                "stty":"exit 0",
                "chvt":'case "$SCENARIO" in local-changed|rebuild-changed) echo 1 > "$ROOT/sys/block/sda/ro";; bios-raid-changed) echo 1 > "$ROOT/sys/block/md126/ro";; esac',
                "wget":'''if [ "$1" = --version ]; then echo 'GNU Wget'; exit 0; fi
for arg; do
  case "$arg" in --post-file=*) request=${arg#--post-file=};; */discover) endpoint=discover;; */install) endpoint=install;; esac
done
while [ "$1" != -O ]; do shift; done; response=$2
if [ "$endpoint" = install ] && [ "$SCENARIO" = install-unreachable ]; then exit 4; fi
cp "$request" "$ROOT/$endpoint.json"
if [ "$endpoint" = discover ]; then
  ticket=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
  if [ -f "$ROOT/discovered" ]; then
    ticket=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
    if [ "$SCENARIO" = auth-changed ]; then PRESET=SECOND; fi
  fi
  touch "$ROOT/discovered"
  case "$SCENARIO" in slow-choice|auth-changed) printf '1001.50 0.00\\n' > "$ROOT/proc/uptime";; esac
  printf 'ticket=%s\\npreset_disk=%s\\nautomatic_disk=%s\\ndisk_policy=%s\\n' "$ticket" "$PRESET" "$AUTOMATIC" "$POLICY" > "$response"
  case "$SCENARIO" in
    auto-raid1|auto-raid1-similar|auto-raid1-cancel|auto-raid1-blank)
      printf 'recommended_mode=raid1-lvm\\nrecommended_disks=FIRST SECOND\\nraid_status=auto-soft-raid1\\n' >> "$response";;
    auto-raid1-os-pair)
      printf 'recommended_mode=raid1-lvm\\nrecommended_disks=SECOND THIRD\\nraid_status=auto-os-pair\\n' >> "$response";;
    auto-raid1-empty-server-status)
      printf 'recommended_mode=\\nrecommended_disks=\\nraid_status=\\n' >> "$response";;
    bios-raid|bios-raid-manual|bios-raid-raid0|bios-raid-assemble|bios-raid-swap|bios-raid-cancel|bios-raid-changed)
      printf 'recommended_mode=bios-raid-imsm\\nrecommended_disks=imsm:1a2b3c4d:5e6f7081:92a3b4c5:d6e7f809 FIRST SECOND\\nraid_status=onboard-imsm\\n' >> "$response";;
    auto-raid1-server-mismatch)
      printf 'recommended_mode=\\nrecommended_disks=\\nraid_status=server-manual\\n' >> "$response";;
    auto-raid1-reverse-mismatch)
      printf 'recommended_mode=raid1-lvm\\nrecommended_disks=FIRST SECOND\\nraid_status=server-eligible\\n' >> "$response";;
  esac
  if [ "$SCENARIO" = changed ]; then echo 1 > "$ROOT/sys/block/sda/ro"; fi
else
  printf 'd-i partman-auto/disk string /dev/ventoy-center-not-authorized\\n' > "$response"
fi''',
            }
            for name, content in commands.items():
                p=bindir/name;p.write_text("#!/bin/sh\n"+content+"\n");p.chmod(0o755)
            script = source.replace("/sys/", str(root/"sys")+"/").replace("/proc/",str(root/"proc")+"/")
            script = script.replace('"/dev/$name"', '"$ROOT/dev/$name"').replace('"/dev/$cont"', '"$ROOT/dev/$cont"')
            script=script.replace('/usr/sbin/blkid',str(bindir/'blkid')).replace('/sbin/blkid',str(bindir/'blkid'))
            script=script.replace('vc_storage_signature "$dev"', 'vc_storage_signature "$ROOT/dev/${node##*/}"').replace('[ -b "$vc_dev" ]', '[ -f "$vc_dev" ]')
            # Keep all temporary files in the disposable fixture; no disks or network are used.
            script=script.replace("/tmp/ventoy-pxe.XXXXXX",str(root/"work.XXXXXX"))
            script=script.replace("test -s \"$work/ca.crt\"", ":")
            if scenario == 'no-stty':
                # The real Debian 10 installer BusyBox omits this applet.
                script=script.replace('command -v stty', 'command -v missing-ssi-stty')
                (bindir/'stty').write_text('#!/bin/sh\nexit 89\n')
                script=script.replace('command -v chvt', 'command -v missing-ssi-chvt')
                (bindir/'chvt').write_text('#!/bin/sh\nexit 89\n')
            answers = '2\nyes\n' if scenario in ('select-second','local-changed','local-mismatch','auto-raid1-size-mismatch','auto-raid1-server-mismatch','auto-raid1-empty-server-status','auto-raid1-reverse-mismatch','auto-raid1-unknown-third','auto-raid1-dup-usb-serial') else '1\nyes\n'
            if scenario in ('multiple', 'select-second', 'local-changed', 'local-mismatch', 'slow-choice', 'auth-changed', 'no-stty'):
                answers = 'm\n' + answers
            if scenario == 'bad-choice': answers='m\n\n99\n2\nyes\n'
            if scenario == 'cancel': answers='m\n2\nno\n'
            if scenario in ('rebuild-cancel', 'swap-cancel'): answers='1\nno\n'
            if scenario in ('auto-raid1', 'auto-raid1-similar', 'auto-raid1-os-pair', 'bios-raid', 'bios-raid-raid0', 'bios-raid-assemble', 'bios-raid-swap', 'bios-raid-changed'): answers='yes\n'
            if scenario in ('auto-raid1-cancel', 'bios-raid-cancel'): answers='no\n'
            if scenario == 'auto-raid1-blank': answers='\n\n\n'
            if scenario == 'bios-raid-manual': answers='m\n1\nyes\n'
            if scenario in ('bios-raid-degraded', 'bios-raid-external-member', 'bios-raid-mounted', 'bios-raid-multi-volume', 'auto-raid1-isw-blocked'): answers='1\n1\n1\n'
            if scenario == 'blank': answers='m\n2\n\n\n\n'
            if scenario == 'blocked-choice': answers='2\n2\n2\n'
            if scenario=='raid-pair':answers='m\nr\n1 2\nyes\n'
            if scenario=='raid-cancel':answers='m\nr\n1 2\nno\n'
            if scenario=='raid-duplicate':answers='m\nr\n1 1\n1 1\n1 1\n'
            if scenario in ('raid-small','raid-readonly'):answers='r\n1 2\n1 2\n1 2\n'
            answers = '\n' + answers
            if scenario == 'xfs': answers='2\n'
            if scenario == 'bad-fs': answers='ntfs\next4;reboot\nbogus\n'
            if scenario == 'cancel-fs': answers='q\n'
            (root/'console-in').write_text(answers)
            script=script.replace('8</dev/tty9 9>/dev/tty9', '8<"%s" 9>"%s"' % (root/'console-in',root/'console-out'))
            automatic = '' if multi and scenario not in ('usb','preset','local-mismatch') else 'FIRST'
            if scenario=='single-rebuild' or scenario.startswith(('rebuild-', 'swap', 'bios-raid', 'auto-raid1')): automatic=''
            if scenario == 'mismatch': automatic='WRONG'
            env=dict(os.environ,ROOT=str(root),SCENARIO=scenario,PRESET="FIRST" if scenario=="preset" else "",AUTOMATIC=automatic,POLICY='single-internal' if scenario in ('legacy-multiple','bios-raid-legacy-single-internal') else 'single-or-console',PATH=str(bindir)+os.pathsep+os.environ['PATH'])
            (root/'client.sh').write_text(script+'\nprintf "CLIENT_DONE\\n" >&3\n')
            (root/'original-input').write_text('preserved-input\n')
            runner='exec 3>"$ROOT/protocol" 4<"$ROOT/original-input" 5>"$ROOT/original-output" 6>"$ROOT/original-error"; exec /bin/sh "$ROOT/client.sh"'
            result=subprocess.run(['/bin/sh','-c',runner],text=True,capture_output=True,env=env,timeout=15)
            if scenario == 'busybox-blkid':
                assert result.returncode != 0 and 'lacks util-linux blkid' in result.stderr, result
                assert not (root/'discover.json').exists() and not (root/'guard-passed').exists()
                continue
            if scenario in ('no-disk', 'unknown', 'fc-path', 'fc-udev', 'multipath'):
                assert result.returncode != 0 and 'controller driver' in result.stderr, result
                assert not (root/'discover.json').exists() and not (root/'guard-passed').exists()
                continue
            inv=json.loads((root/'discover.json').read_text())
            if scenario.startswith('bios-raid'):
                assert inv['disks'][0]['name']=='md126' and inv['disks'][0]['kind']=='bios-raid-imsm', inv
                assert inv['disks'][0]['member_serials']==['FIRST','SECOND'], inv
            else:
                assert inv['disks'][0]['serial']=='FIRST' and inv['disks'][0]['model']=='Model "quoted"', inv
            success=scenario in ('single','btrfs-single','late-disk','xfs','usb','preset','multiple','second-blocked','select-second','bad-choice','no-stty','raid-pair','single-rebuild','rebuild-usb','swap','slow-choice','auto-raid1','auto-raid1-similar','auto-raid1-os-pair','auto-raid1-size-mismatch','auto-raid1-three-disks','auto-raid1-unknown-third','auto-raid1-dup-usb-serial','auto-raid1-server-mismatch','auto-raid1-empty-server-status','auto-raid1-reverse-mismatch','bios-raid','bios-raid-manual','bios-raid-extra-disk','bios-raid-raid0','bios-raid-assemble','bios-raid-swap')
            if scenario == 'auth-changed':
                assert 'authorization changed' in result.stderr and not (root/'install.json').exists(), result
            if scenario == 'install-unreachable':
                assert 'installation authorization failed' in result.stderr, result
            if scenario == 'unsupported-storage':
                assert 'Unsupported storage metadata: isw_raid_member' in result.stderr
            if scenario in ('probe-error', 'probe-ambiguous', 'probe-empty-zero'):
                assert inv['disks'][0]['blocked'] == 'Cannot verify storage signatures'
            if scenario == 'btrfs-multi':
                assert inv['disks'][0]['blocked'] == 'Unsupported storage metadata: btrfs'
            assert (result.returncode==0)==success, (scenario,result.stdout,result.stderr)
            assert (root/'guard-passed').exists()==success, scenario
            if success:
                assert (root/'protocol').read_text()=='SET partman-auto/disk\nCLIENT_DONE\n', scenario
                assert (root/'original-output').read_text()=='preserved-output\n', scenario
                assert (root/'original-error').read_text()=='preserved-error\n', scenario
                # Inventory runs multiple times; the last disk must never overwrite the preset serial.
                installed=json.loads((root/'install.json').read_text())
                assert installed['ticket'] == ('b' if scenario == 'slow-choice' else 'a') * 48
                assert installed['filesystem'] == ('xfs' if scenario == 'xfs' else 'ext4')
                if scenario in ('bios-raid', 'bios-raid-manual', 'bios-raid-extra-disk', 'bios-raid-raid0', 'bios-raid-assemble', 'bios-raid-swap'):
                    vol_serial = 'imsm:1a2b3c4d:5e6f7081:92a3b4c5:d6e7f809'
                    assert installed['disk_serial'] == vol_serial
                    assert installed['confirmation'] == 'ERASE BIOSRAID ' + vol_serial + ' FIRST SECOND'
                    assert installed['storage_plan'] == {'mode': 'bios-raid-imsm', 'disk_serials': [vol_serial, 'FIRST', 'SECOND']}
                elif scenario == 'auto-raid1-os-pair':
                    assert installed['disk_serial'] == 'SECOND'
                    assert installed['confirmation'] == 'ERASE RAID1 SECOND THIRD'
                    assert installed['storage_plan'] == {'mode': 'raid1-lvm', 'disk_serials': ['SECOND', 'THIRD']}
                    out_txt = (root/'console-out').read_text()
                    assert 'Data disk left untouched: /dev/sda' in out_txt and 'Data disk left untouched: /dev/sdd' in out_txt, out_txt
                else:
                    assert installed['disk_serial']==('SECOND' if scenario in ('select-second','bad-choice','auto-raid1-size-mismatch','auto-raid1-server-mismatch','auto-raid1-empty-server-status','auto-raid1-reverse-mismatch','auto-raid1-unknown-third','auto-raid1-dup-usb-serial') else 'FIRST')
                    if scenario == 'auto-raid1-empty-server-status':
                        out_txt = (root/'console-out').read_text()
                        assert 'differed' in out_txt and 'eligible' not in out_txt, out_txt
                    if scenario == 'auto-raid1-reverse-mismatch':
                        out_txt = (root/'console-out').read_text()
                        assert '>10%' in out_txt and 'server-eligible' not in out_txt, out_txt
                    if scenario in ('raid-pair', 'auto-raid1', 'auto-raid1-similar'):
                        assert installed['confirmation']=='ERASE RAID1 FIRST SECOND'
                        assert installed['storage_plan']=={'mode':'raid1-lvm','disk_serials':['FIRST','SECOND']}
                    elif scenario in ('single-rebuild','rebuild-usb','swap'):
                        assert installed['confirmation']=='ERASE REBUILD FIRST'
                        assert installed['storage_plan']=={'mode':'single-rebuild','disk_serials':['FIRST']}
                    else:
                        assert installed['confirmation']==('ERASE '+installed['disk_serial'] if multi and scenario not in ('usb','preset') else '')
            else:
                assert not (root/'install.json').exists(), scenario
    print('Debian native client: unattended single disk, local multi-disk choices, yes/no, protected disks and changed hardware verified')
