"""Exercise manual (minimal stock ISO) and automatic (native package) PXE preload hooks using disposable roots."""
from pathlib import Path
import hashlib
import os
import shutil
import subprocess
import tempfile
import asyncio
import importlib.util
import sys
import types

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'internal/center/assets/manual-preload'


def run(script, *args, ok=True, env=None):
    p = subprocess.run(['sh', str(script), *map(str, args)], capture_output=True, text=True, env=env)
    assert (p.returncode == 0) == ok, (script, p.returncode, p.stdout, p.stderr)
    return p


with tempfile.TemporaryDirectory(prefix='ventoy-preload-test-') as temp:
    base = Path(temp)
    src = base / 'payload'
    shutil.copytree(ASSETS, src)
    for support in (ROOT / 'internal/center/assets/install-support').iterdir():
        shutil.copy2(support, src / support.name)
    (src / 'support-version').write_text('validation-release\n')
    for name in ('linux-update-policy.sh', 'ubuntu-kernel.py'):
        (src / name).write_text('#!/bin/sh\n# rendered policy is supplied by Go\nexit 0\n')
    shutdown = base / 'shutdown-prepared'
    helper = src / 'ubuntu-reboot.sh'
    helper.write_text('#!/bin/sh\ntouch "' + str(shutdown) + '"\n')

    # Isolated fake `chroot`, BusyBox-strict `mv` (rejecting GNU -T), and `mount`/`umount`
    # on PATH modeling offline dpkg/rpm + update-policy execution under inherited umask 077.
    fake_bin = base / 'fake-bin'
    fake_bin.mkdir()
    chroot_log = base / 'chroot.log'
    mount_log = base / 'mount.log'
    cli_body = b'#!/usr/bin/env bash\necho Ventoy setup fixture\n'
    cli_sha = hashlib.sha256(cli_body).hexdigest()
    payload_file = b'echo inert payload\n'
    payload_sums = (hashlib.sha256(payload_file).hexdigest() + '  install.sh\n').encode()
    real_mv = shutil.which('mv') or '/bin/mv'
    (fake_bin / 'mv').write_text(f'''#!/bin/sh
for arg in "$@"; do
    case "$arg" in
        -*T*|--no-target-directory)
            echo "BusyBox mv rejects GNU -T: $*" >&2
            exit 1
            ;;
    esac
done
exec "{real_mv}" "$@"
''')
    (fake_bin / 'mv').chmod(0o755)
    (fake_bin / 'mount').write_text(f'''#!/bin/sh
echo "mount $*" >> "{mount_log}"
exit 0
''')
    (fake_bin / 'mount').chmod(0o755)
    (fake_bin / 'umount').write_text(f'''#!/bin/sh
echo "umount $*" >> "{mount_log}"
exit 0
''')
    (fake_bin / 'umount').chmod(0o755)
    (fake_bin / 'chroot').write_text(f'''#!/bin/sh
set -eu
target=$1; shift
mask=$(umask)
[ "$mask" = "0022" ] || [ "$mask" = "022" ] || {{ echo "expected umask 022 in chroot, got $mask" >&2; exit 96; }}
echo "$*" >> "{chroot_log}"
case "$1" in
    /bin/sh)
        [ "$2" = "/usr/local/sbin/ventoy-center-update-policy" ]
        [ -x "$target$2" ]
        exit 0
        ;;
    /usr/bin/dpkg)
        [ -z "${{DEBIAN_HAS_FRONTEND:-}}" ] && [ -z "${{DEBCONF_REDIR:-}}" ] || {{ echo "cdebconf vars leaked into dpkg" >&2; exit 95; }}
        [ "$2" = "--force-confold" ] && [ "$3" = "-i" ]
        pkg="$target$4"
        [ -f "$pkg" ]
        ;;
    /usr/bin/rpm)
        [ "$2" = "-Uvh" ] && [ "$3" = "--replacepkgs" ]
        pkg="$target$4"
        [ -f "$pkg" ]
        ;;
    /usr/sbin/setfiles)
        exit 0
        ;;
    *)
        echo "unexpected chroot command: $*" >&2
        exit 99
        ;;
esac
mkdir -p "$target/usr/bin" "$target/usr/lib/ventoy-linux-setup"
cp "{base}/fixture-cli.sh" "$target/usr/bin/ventoy-linux-setup"
chmod 0755 "$target/usr/bin/ventoy-linux-setup"
cp "{base}/fixture-install.sh" "$target/usr/lib/ventoy-linux-setup/install.sh"
cp "{base}/fixture-SHA256SUMS" "$target/usr/lib/ventoy-linux-setup/SHA256SUMS"
''')
    (fake_bin / 'chroot').chmod(0o755)
    (base / 'fixture-cli.sh').write_bytes(cli_body)
    (base / 'fixture-install.sh').write_bytes(payload_file)
    (base / 'fixture-SHA256SUMS').write_bytes(payload_sums)
    env = dict(os.environ, PATH=str(fake_bin) + ':' + os.environ['PATH'],
               DEBIAN_HAS_FRONTEND='1', DEBCONF_REDIR='1')

    # 1. Manual PXE mode (--manual and default): stock ISO parity.
    # - Rocky/EL: ZERO files written anywhere on target.
    # - Ubuntu/Debian: ONLY /usr/local/sbin/ventoy-center-update-policy (+ its kernel-policy
    #   and APT hold/pin state); ZERO ventoy-linux-setup, ZERO READMEs, ZERO preload/report
    #   markers, ZERO /usr/local/lib/ventoy-install-support, ZERO ventoy-install-report.*,
    #   ZERO APT source rewrites. Also rejects symlinked kernel-policy path.
    (src / 'support-cache-url').write_text('http://192.0.2.10:26081/installer-cache\n')
    for manual_args in (('--manual',), ()):
        # Rocky manual PXE
        man_rpm = base / ('manual-rpm-' + ('flag' if manual_args else 'default'))
        (man_rpm / 'etc').mkdir(parents=True)
        (man_rpm / 'etc/os-release').write_text('ID=rocky\nVERSION_ID=9.4\n')
        chroot_log.write_text('')
        run(src / 'copy-to-target.sh', *manual_args, man_rpm, env=env)
        assert chroot_log.read_text() == '', chroot_log.read_text()
        assert sorted(str(p.relative_to(man_rpm)) for p in man_rpm.rglob('*')) == ['etc', 'etc/os-release']

        # Ubuntu manual PXE
        man_deb = base / ('manual-deb-' + ('flag' if manual_args else 'default'))
        (man_deb / 'etc/apt').mkdir(parents=True)
        (man_deb / 'etc/os-release').write_text('ID=ubuntu\nVERSION_ID=22.04\n')
        orig_sources = 'deb http://archive.ubuntu.com/ubuntu jammy main\n'
        (man_deb / 'etc/apt/sources.list').write_text(orig_sources)
        chroot_log.write_text('')
        old_mask = os.umask(0o077)
        try:
            run(src / 'copy-to-target.sh', *manual_args, man_deb, env=env)
        finally:
            os.umask(old_mask)
        assert '/bin/sh /usr/local/sbin/ventoy-center-update-policy --apply --offline' in chroot_log.read_text()
        assert (man_deb / 'usr/local/sbin/ventoy-center-update-policy').is_file()
        assert (man_deb / 'etc/apt/sources.list').read_text() == orig_sources
        assert not (man_deb / 'etc/apt/apt.conf.d/90ventoy-installer-cache').exists()
        assert not (man_deb / 'usr/bin/ventoy-linux-setup').exists()
        assert not (man_deb / 'root').exists()
        assert not (man_deb / 'var').exists()
        assert not (man_deb / 'usr/local/lib/ventoy-install-support').exists()
        assert not (man_deb / 'etc/systemd').exists()

    # Symlinked /var/lib/ventoy-center/kernel-policy must be rejected by target-update-policy.sh.
    bad_kp = base / 'manual-deb-symlink-kp'
    (bad_kp / 'etc').mkdir(parents=True)
    (bad_kp / 'etc/os-release').write_text('ID=ubuntu\nVERSION_ID=22.04\n')
    (bad_kp / 'var/lib/ventoy-center').mkdir(parents=True)
    (bad_kp / 'var/lib/ventoy-center/kernel-policy').symlink_to(base)
    run(src / 'copy-to-target.sh', '--manual', bad_kp, ok=False, env=env)

    # 2. Automatic PXE mode (--automatic): offline DEB/RPM install + quiet first-boot support.
    for family, os_release, expected_mgr in (
        ('deb', 'ID=ubuntu\nVERSION_ID=22.04\n', '/usr/bin/dpkg --force-confold -i '),
        ('rpm', 'ID=rocky\nVERSION_ID=9.4\n', '/usr/bin/rpm -Uvh --replacepkgs '),
    ):
        for old_pkg in ('ventoy-linux-setup.deb', 'ventoy-linux-setup.rpm', 'ventoy-linux-setup.run'):
            p = src / old_pkg
            if p.exists():
                p.unlink()
        pkg_bytes = ('fixture-' + family + '-package-bytes\n').encode()
        pkg_name = 'ventoy-linux-setup.' + family
        pkg_sha = hashlib.sha256(pkg_bytes).hexdigest()
        (src / pkg_name).write_bytes(pkg_bytes)
        (src / 'setup.sha256').write_text(pkg_sha + '  ' + pkg_name + '\n')

        target = base / ('installed-' + family)
        (target / 'etc').mkdir(parents=True)
        (target / 'etc/os-release').write_text(os_release)
        (target / 'etc/shadow').write_text('existing password data\n')
        (target / 'etc/hostname').write_text('existing-host\n')
        baseline = {p.name: p.read_bytes() for p in (target / 'etc').iterdir()}

        chroot_log.write_text('')
        mount_log.write_text('')
        for vfs in ('dev', 'proc', 'sys'):
            (target / vfs).mkdir()
        # Simulate automatic installer templates running copy-to-target.sh under umask 077.
        old_mask = os.umask(0o077)
        try:
            run(src / 'copy-to-target.sh', '--automatic', target, env=env)
            run(src / 'copy-to-target.sh', '--automatic', target, env=env)  # Idempotent repeat
            # Trailing finish hook calling --manual after --automatic must be a harmless no-op.
            run(src / 'copy-to-target.sh', '--manual', target, env=env)
        finally:
            os.umask(old_mask)
        assert expected_mgr in chroot_log.read_text(), chroot_log.read_text()
        mlines = mount_log.read_text().splitlines()
        assert mlines[:6] == [
            f'mount -o bind /dev {target}/dev',
            f'mount -o bind /proc {target}/proc',
            f'mount -o bind /sys {target}/sys',
            f'umount {target}/sys',
            f'umount {target}/proc',
            f'umount {target}/dev',
        ], mlines
        assert (target / 'usr/bin/ventoy-linux-setup').read_bytes() == cli_body
        assert (target / 'var/lib/ventoy-center/install-mode').read_text() == 'automatic\n'
        assert (target / 'usr/local/lib/ventoy-install-support/support-report.sh').is_file()
        assert (target / 'etc/systemd/system/ventoy-install-report.timer').is_file()
        assert not (target / 'root/ventoy-linux-setup.run').exists()
        assert not (target / 'root/ventoy-linux-setup.run.sha256').exists()
        assert list((target / 'var/lib/ventoy-center').glob('.ventoy-pkg.*')) == []
        assert (target / 'root/README-ventoy-software.txt').read_bytes() == (src / 'software-README.txt').read_bytes()
        assert {name: (target / 'etc' / name).read_bytes() for name in baseline} == baseline
        cli_receipt = target / 'var/lib/ventoy-center/setup-cli.sha256'
        assert cli_receipt.read_text() == cli_sha + '  /usr/bin/ventoy-linux-setup\n'
        assert (cli_receipt.stat().st_mode & 0o777) == 0o600
        marker = (target / 'var/lib/ventoy-center/manual-setup-preloaded').read_text().splitlines()
        assert marker[0] == 'PRELOADED_ONLY'
        assert 'format=' + family in marker
        assert 'sha256=' + pkg_sha in marker
        assert 'cli_sha256=' + cli_sha in marker
        assert 'run=sudo ventoy-linux-setup' in marker

        # Non-PRELOADED_ONLY marker must fail BEFORE invoking dpkg/rpm (zero partial mutation).
        foreign = base / ('foreign-marker-' + family)
        (foreign / 'etc').mkdir(parents=True)
        (foreign / 'etc/os-release').write_text(os_release)
        (foreign / 'var/lib/ventoy-center').mkdir(parents=True)
        (foreign / 'var/lib/ventoy-center/manual-setup-preloaded').write_text('CUSTOM_OPERATOR_MARKER\n')
        chroot_log.write_text('')
        run(src / 'copy-to-target.sh', '--automatic', foreign, ok=False, env=env)
        assert chroot_log.read_text() == '', chroot_log.read_text()
        assert not (foreign / 'usr/bin/ventoy-linux-setup').exists()

        # Mismatched OS family must fail cleanly without installing.
        wrong = base / ('wrong-os-' + family)
        (wrong / 'etc').mkdir(parents=True)
        (wrong / 'etc/os-release').write_text('ID=rocky\n' if family == 'deb' else 'ID=debian\n')
        run(src / 'copy-to-target.sh', '--automatic', wrong, ok=False, env=env)
        assert not (wrong / 'usr/bin/ventoy-linux-setup').exists()

        # Legacy unused managed .run from a baked ISO is removed on refresh;
        # an unrecognized custom .run is preserved.
        legacy_target = base / ('legacy-cleanup-' + family)
        (legacy_target / 'etc').mkdir(parents=True)
        (legacy_target / 'etc/os-release').write_text(os_release)
        (legacy_target / 'root').mkdir(parents=True)
        (legacy_target / 'var/lib/ventoy-center').mkdir(parents=True)
        old_run = b'#!/bin/sh\necho old-managed-run\n'
        old_sha = hashlib.sha256(old_run).hexdigest()
        (legacy_target / 'root/ventoy-linux-setup.run').write_bytes(old_run)
        (legacy_target / 'root/ventoy-linux-setup.run.sha256').write_text(old_sha + '  ventoy-linux-setup.run\n')
        (legacy_target / 'var/lib/ventoy-center/manual-setup-preloaded').write_text('PRELOADED_ONLY\nsha256=' + old_sha + '\n')
        run(src / 'copy-to-target.sh', '--automatic', legacy_target, env=env)
        assert not (legacy_target / 'root/ventoy-linux-setup.run').exists()
        assert not (legacy_target / 'root/ventoy-linux-setup.run.sha256').exists()
        assert (legacy_target / 'usr/bin/ventoy-linux-setup').is_file()

        custom_target = base / ('custom-run-' + family)
        (custom_target / 'etc').mkdir(parents=True)
        (custom_target / 'etc/os-release').write_text(os_release)
        (custom_target / 'root').mkdir(parents=True)
        (custom_target / 'root/ventoy-linux-setup.run').write_bytes(b'operator custom file\n')
        run(src / 'copy-to-target.sh', '--automatic', custom_target, env=env)
        assert (custom_target / 'root/ventoy-linux-setup.run').read_bytes() == b'operator custom file\n'
        assert (custom_target / 'usr/bin/ventoy-linux-setup').is_file()

    # Corruption, shutdown propagation, root-target guard and symlink guard checks (using last pkg: rpm)
    target = base / 'installed-rpm'
    (src / 'ventoy-linux-setup.rpm').write_bytes(b'corrupted-bytes')
    assert shutdown.exists()
    shutdown.unlink()
    run(src / 'copy-to-target.sh', '--automatic', target, ok=False, env=env)
    assert not shutdown.exists()
    # Restore valid rpm package for remaining checks
    pkg_bytes = b'fixture-rpm-package-bytes\n'
    (src / 'ventoy-linux-setup.rpm').write_bytes(pkg_bytes)
    (src / 'setup.sha256').write_text(hashlib.sha256(pkg_bytes).hexdigest() + '  ventoy-linux-setup.rpm\n')
    helper.write_text('#!/bin/sh\nexit 97\n')
    result = run(src / 'copy-to-target.sh', '--automatic', target, ok=False, env=env)
    assert result.returncode == 97
    helper.write_text('#!/bin/sh\nexit 0\n')
    run(src / 'copy-to-target.sh', '--automatic', '/', ok=False, env=env)
    run(src / 'copy-to-target.sh', '--manual', '/', ok=False, env=env)
    bad = base / 'symlink-target'
    (bad / 'etc').mkdir(parents=True)
    (bad / 'etc/os-release').write_text('ID=rocky\n')
    (bad / 'root').symlink_to(target / 'root')
    run(src / 'copy-to-target.sh', '--automatic', bad, ok=False, env=env)
    bad_usr = base / 'symlink-usr-target'
    (bad_usr / 'etc').mkdir(parents=True)
    (bad_usr / 'etc/os-release').write_text('ID=rocky\n')
    (bad_usr / 'usr').symlink_to(target / 'usr')
    run(src / 'copy-to-target.sh', '--automatic', bad_usr, ok=False, env=env)

    # prepare-live.sh tests across all 5 live installer variants:
    # manual mode keeps live APT sources stock and skips ventoy-install-watch.timer;
    # automatic mode (ventoy-center-selected.cfg) enables both.
    for kind in ('anaconda', 'ubiquity', 'subiquity', 'subiquity20', 'desktop26'):
        live = base / kind
        (live / 'etc/apt').mkdir(parents=True)
        (live / 'etc/systemd/system').mkdir(parents=True)
        (live / 'etc/os-release').write_text('ID=ubuntu\nVERSION_ID="20.04"\n' if kind == 'subiquity20' else 'ID=ubuntu\n')
        orig_live_sources = 'deb http://archive.ubuntu.com/ubuntu jammy main\n'
        (live / 'etc/apt/sources.list').write_text(orig_live_sources)
        if kind == 'anaconda':
            (live / 'usr/share/anaconda/post-scripts').mkdir(parents=True)
            hook = live / 'usr/share/anaconda/post-scripts/99-ventoy-preload.ks'
        elif kind == 'ubiquity':
            (live / 'usr/bin').mkdir(parents=True)
            exe = live / 'usr/bin/ubiquity'
            exe.write_text('#!/bin/sh\n')
            exe.chmod(0o755)
            hook = live / 'usr/lib/ubiquity/target-config/99ventoy-preload'
        else:
            hook = live / 'etc/subiquity/postinst.d/99-ventoy-preload'
            if kind == 'desktop26':
                snap = live / 'var/lib/snapd/snaps/ubuntu-desktop-bootstrap_589.snap'
                snap.parent.mkdir(parents=True)
                snap.touch()
        run(src / 'prepare-live.sh', live)
        assert hook.is_file(), kind
        assert '--manual' in hook.read_text(), kind
        assert (live / 'etc/apt/sources.list').read_text() == orig_live_sources, kind
        assert not (live / 'etc/systemd/system/ventoy-install-watch.timer').exists(), kind
        assert (live / 'usr/local/lib/ventoy-preload/ventoy-linux-setup.rpm').read_bytes() == pkg_bytes
        assert not (live / 'usr/local/lib/ventoy-preload/ventoy-linux-setup.run').exists()
        assert (live / 'usr/local/lib/ventoy-preload/ubuntu-reboot.sh').read_bytes() == helper.read_bytes()
        assert not (live / 'root').exists()
        dropins = list((live / 'etc/systemd/system').glob('*.service.d/*.conf'))
        assert bool(dropins) == (kind in ('subiquity', 'subiquity20', 'desktop26'))
        for dropin in dropins:
            assert '--autoinstall' not in dropin.read_text()
        if kind in ('subiquity', 'subiquity20'):
            guard = live / 'etc/systemd/system/snap.subiquity.subiquity-server.service.d/80-ventoy-manual-update-policy.conf'
            assert 'ExecStartPre=' in guard.read_text()
            guard.unlink()
            (live / 'ventoy-center-selected.cfg').write_text('existing automatic answers')
            run(src / 'prepare-live.sh', live)
            assert not guard.exists()
            assert (live / 'etc/systemd/system/ventoy-install-watch.timer').is_file()
            assert '192.0.2.10:26081/installer-cache/ubuntu' in (live / 'etc/apt/sources.list').read_text()

    # A pre-postinst.d installer must pass --manual and propagate failures.
    events = []

    class Late:
        async def run(self):
            events.append('original-complete')
            return 'unchanged-result'

    async def command(args, **kwargs):
        assert args[-2:] == ['--manual', '/target'] and kwargs == {'check': True}, args
        events.append('copy-complete')

    modules = {
        'subiquity.server.controllers.cmdlist': types.SimpleNamespace(LateController=Late),
        'subiquitycore.utils': types.SimpleNamespace(arun_command=command),
    }
    saved = {name: sys.modules.get(name) for name in modules}
    try:
        sys.modules.update(modules)
        spec = importlib.util.spec_from_file_location('preload_legacy_test', ASSETS / 'subiquity-legacy.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        instance = Late()
        instance.app = types.SimpleNamespace(base_model=types.SimpleNamespace(target='/target'))
        assert asyncio.run(instance.run()) == 'unchanged-result'
        assert events == ['copy-complete', 'original-complete']

        async def failed_command(*args, **kwargs):
            raise RuntimeError('copy failed')

        module.arun_command = failed_command
        events.clear()
        try:
            asyncio.run(instance.run())
            raise AssertionError('copy failure was hidden')
        except RuntimeError as error:
            assert str(error) == 'copy failed'
        assert not events
    finally:
        for name, value in saved.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value

print('PASS: minimal manual PXE (stock ISO + Ubuntu/Debian kernel lock only) and full automatic native DEB/RPM preload')
