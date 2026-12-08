"""Run the setup E610 adapter against isolated PCI/module/installer fixtures."""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
source = (ROOT / 'internal/center/assets/manual/e610-driver.sh').read_text()
IDS = '57AE 57AF 57B0 57B1 57B2'.split()


def write_fixture(path, text):
    path.write_bytes(text.encode('utf-8'))


def run_case(name, hardware=True, native=False, mode='--apply', preflight=0,
             install=0, result=3, marker='', calls=None, corrupt=False,
             disk_src='GOOD', live_src=None, disk_version='', live_version='',
             module_path='/lib/modules/fixture/kernel/drivers/net/ethernet/intel/ixgbe/ixgbe.ko.xz',
             interface=True, delayed=False, bound_driver='ixgbe'):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        mock = root / 'bin'
        mock.mkdir()
        port = 'fixture-port' if os.name == 'nt' else '0000:01:00.0'
        pci = root / 'sys/bus/pci/devices' / port
        pci.mkdir(parents=True)
        write_fixture(pci / 'vendor', '0x8086\n')
        write_fixture(pci / 'device', '0x57b1\n' if hardware else '0x1234\n')
        (pci / 'net').mkdir()
        if interface:
            (pci / 'net/eth0').mkdir()
        driver = root / 'drivers' / bound_driver
        driver.mkdir(parents=True)
        (pci / 'driver').symlink_to(driver, target_is_directory=True)
        module = root / 'sys/module/ixgbe'
        module.mkdir(parents=True)
        if live_src is None:
            live_src = 'GOOD' if native else 'OLD'
        if live_src:
            write_fixture(module / 'srcversion', live_src + '\n')
        if live_version:
            write_fixture(module / 'version', live_version + '\n')
        if native:
            (root / 'installed').touch()
        (root / 'var/log').mkdir(parents=True)
        bundle = root / 'bundle'
        bundle.mkdir()
        installer = bundle / 'install.sh'
        write_fixture(installer, '''#!/bin/bash
set -eu
printf '%s\\n' "$*" >> "$FIXTURE/calls"
echo 'vendor detail only in the private installation log'
test "$1" = --kernel && test "$2" = 6.1-fixture
if [[ ${3:-} == --check ]]; then exit "$PREFLIGHT"; fi
if [[ $INSTALL == 0 ]]; then touch "$FIXTURE/installed"; fi
exit "$INSTALL"
''')
        import hashlib
        digest = hashlib.sha256(installer.read_bytes()).hexdigest()
        write_fixture(bundle / 'SHA256SUMS', digest + '  install.sh\n')
        if corrupt:
            write_fixture(installer, installer.read_text() + '# modified\n')
        aliases = '\n'.join('alias: pci:v00008086d0000' + x for x in IDS)
        commands = {
            'uname': '#!/bin/sh\n[ "$1" != -m ] || { echo x86_64; exit; }; echo 6.1-fixture\n',
            'modinfo': '''#!/bin/bash
[[ -f $FIXTURE/installed ]] || exit 1
case "$*" in
 *alias*) printf '%s\\n' ''' + "'" + aliases + "'" + ''';;
 *srcversion*) echo "$DISK_SRC";;
 *" -F version "*) echo "$DISK_VERSION";;
 *" -n ixgbe") echo "$MODULE_PATH";;
 *) exit 1;;
esac
''',
            'modprobe': '#!/bin/sh\necho UNEXPECTED_MODPROBE >&2; exit 1\n',
            'udevadm': '#!/bin/sh\necho UNEXPECTED_GLOBAL_UDEV >&2; exit 1\n',
        }
        if delayed:
            commands['sleep'] = '#!/bin/sh\nmkdir "$FIXTURE_PORT/net/eth0"\n'
        for name_, text in commands.items():
            path = mock / name_
            write_fixture(path, text)
            path.chmod(0o755)
        # Explicitly isolate every absolute device/log path. The real adapter
        # has no environment switch that can redirect privileged writes.
        code = source.replace('/sys/', './sys/').replace('/var/log/', './var/log/')
        code = code.replace('PATH=/usr/sbin:', 'PATH=./bin:/usr/sbin:')
        code = code.replace('[[ $EUID == 0 && ', '[[ ')
        script = root / 'adapter.sh'
        write_fixture(script, code)
        env = dict(os.environ, FIXTURE='.', FIXTURE_PORT=pci.relative_to(root).as_posix(),
                   PREFLIGHT=str(preflight), INSTALL=str(install),
                   DISK_SRC=disk_src, DISK_VERSION=disk_version, MODULE_PATH=module_path)
        p = subprocess.run(['bash', './adapter.sh', mode, './bundle'], cwd=root, env=env,
                           capture_output=True, text=True)
        assert p.returncode == result, (name, p.returncode, p.stdout, p.stderr)
        assert marker in p.stdout + p.stderr, (name, marker, p.stdout, p.stderr)
        assert 'vendor detail' not in p.stdout + p.stderr, name
        assert 'UNEXPECTED_MODPROBE' not in p.stderr, name
        assert 'UNEXPECTED_GLOBAL_UDEV' not in p.stderr, name
        got = (root / 'calls').read_text().splitlines() if (root / 'calls').exists() else []
        assert got == (calls or []), (name, got, calls)
        if os.name == 'posix':
            for log in (root / 'var/log').glob('*'):
                assert log.stat().st_mode & 0o077 == 0, (name, 'non-private log')
        print('PASS:', name)


check = '--kernel 6.1-fixture --check'
apply = '--kernel 6.1-fixture'
run_case('no hardware: no installer invoked', hardware=False, result=0, marker='E610_NOT_PRESENT')
run_case('native module kept even with unused corrupt offline bundle', native=True,
         corrupt=True, result=0, marker='E610_DRIVER_VERIFIED')
run_case('check cannot install missing support', mode='--check', marker='E610_DRIVER_PENDING')
run_case('check validates the loaded module', native=True, mode='--check', result=0,
         marker='E610_DRIVER_VERIFIED')
run_case('corrupt vendor payload fails before execution', corrupt=True, result=1,
         marker='checksum mismatch')
run_case('unknown OS/kernel rejected by vendor preflight', preflight=1, result=1,
         marker='preflight failed', calls=[check])
run_case('MOK request stays pending without hidden interactive install', preflight=3,
         marker='E610_MOK_PENDING', calls=[check])
run_case('nested dispatcher receives exact kernel for check and install',
         marker='E610_REBOOT_REQUIRED', calls=[check, apply])
run_case('vendor installation failure is not verified', install=1, result=1,
         marker='installation failed', calls=[check, apply])
run_case('late enrollment requirement remains pending', install=3,
         marker='E610_MOK_PENDING', calls=[check, apply])
run_case('native driver without optional fingerprints verifies from a bound netdev',
         native=True, disk_src='', live_src='', result=0, marker='E610_DRIVER_VERIFIED')
run_case('native driver with only a disk fingerprint compares available versions',
         native=True, live_src='', disk_version='2', live_version='2',
         result=0, marker='E610_DRIVER_VERIFIED')
run_case('builtin driver without srcversion still checks the available version',
         native=True, module_path='(builtin)', disk_src='', live_src='',
         disk_version='2', live_version='1', marker='E610_REBOOT_REQUIRED')
run_case('missing replacement fingerprint cannot confirm new offline driver',
         native=True, module_path='/lib/modules/fixture/updates/e610/ixgbe.ko',
         disk_src='', live_src='', marker='E610_DRIVER_PENDING')
run_case('empty netdev directory is still pending', native=True, mode='--check',
         interface=False, marker='E610_PENDING')
run_case('netdev using another driver is still pending', native=True, mode='--check',
         bound_driver='other', marker='E610_PENDING')
run_case('apply waits only for the selected adapter to acquire a netdev',
         native=True, interface=False, delayed=True, result=0, marker='E610_DRIVER_VERIFIED')

