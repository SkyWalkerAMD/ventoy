#!/usr/bin/env python3
"""Verify real ventoy-linux-setup DEB/RPM packages inside a disposable Linux root.

Tests policy 3A (no system mutation on install/upgrade), policy 4A (direct
dpkg -r / rpm -e removes only setup files and unmodified setup units while
preserving business software, modified units, hostname, and OSC config),
offline zero-dependency installability, integrity verification, and v1->v2 upgrade.
"""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys


def run(cmd, check=True):
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, env=dict(os.environ, LC_ALL='C'))
    if check and proc.returncode != 0:
        raise RuntimeError('%s failed (%d):\n%s' % (' '.join(cmd), proc.returncode, proc.stdout))
    return proc.stdout


def main():
    if len(sys.argv) != 2:
        sys.exit('usage: validate_native_packages.py <pkg-dir>')
    if not os.path.isfile('/run/ventoy-policy-disposable-root'):
        sys.exit('Refusing to run outside a disposable container root')
    pkg_dir = Path(sys.argv[1])
    family = 'deb' if shutil.which('dpkg') else 'rpm'
    v1 = str(pkg_dir / ('ventoy-linux-setup-v1.' + family))
    v2 = str(pkg_dir / ('ventoy-linux-setup-v2.' + family))
    assert os.path.isfile(v1) and os.path.isfile(v2), (v1, v2)

    # Snapshot pre-install system files for Policy 3A checks.
    hostname_before = Path('/etc/hostname').read_bytes() if Path('/etc/hostname').exists() else None
    hosts_before = Path('/etc/hosts').read_bytes() if Path('/etc/hosts').exists() else None

    if family == 'deb':
        deps = run(['dpkg-deb', '-f', v2, 'Depends']).strip()
        assert deps == 'bash', 'Unexpected DEB Depends: %r' % (deps,)
        # Exercise the exact offline installer flags used by PXE copy-to-target.sh (idempotent repeat).
        run(['dpkg', '--force-confold', '-i', v1])
        run(['dpkg', '--force-confold', '-i', v1])
        verify_out = run(['dpkg', '--verify', 'ventoy-linux-setup'])
        assert verify_out.strip() == '', 'dpkg --verify reported drift: %s' % verify_out
    else:
        run(['rpm', '-Kv', v1])
        run(['rpm', '-Kv', v2])
        reqs = [line.strip() for line in run(['rpm', '-qp', '--requires', v2]).splitlines() if line.strip()]
        for r in reqs:
            assert not any(bad in r.lower() for bad in ('python', 'curl', 'zstd', 'wget')), 'Unexpected RPM Requires: %s' % r
        owned = [line.strip() for line in run(['rpm', '-qpl', v2]).splitlines() if line.strip()]
        for forbidden in ('/', '/usr', '/usr/bin', '/usr/lib', '/usr/share', '/etc', '/etc/profile.d',
                          '/usr/share/bash-completion', '/usr/share/bash-completion/completions'):
            assert forbidden not in owned, 'RPM must not own system directory: %s' % forbidden
        run(['rpm', '-Uvh', '--test', v1])
        # Exercise the exact offline installer flags used by PXE copy-to-target.sh (idempotent repeat).
        run(['rpm', '-Uvh', '--replacepkgs', v1])
        run(['rpm', '-Uvh', '--replacepkgs', v1])
        verify_out = run(['rpm', '-V', 'ventoy-linux-setup'])
        assert verify_out.strip() == '', 'rpm -V reported drift: %s' % verify_out

    # Policy 3A: install must NOT mutate hostname, /etc/hosts, or create setup state/units.
    if hostname_before is not None:
        assert Path('/etc/hostname').read_bytes() == hostname_before
    if hosts_before is not None:
        assert Path('/etc/hosts').read_bytes() == hosts_before
    assert not Path('/var/lib/ventoy-center/manual-init/configured').exists()
    assert not Path('/etc/systemd/system/ventoy-manual-init.service').exists()

    # CLI, payload integrity, and private credential permissions.
    assert '0.3.0-alpha.76' in run(['/usr/bin/ventoy-linux-setup', '--version'])
    assert 'Usage: ventoy-linux-setup' in run(['/usr/bin/ventoy-linux-setup', '--help'])
    run(['sh', '-c', 'cd /usr/lib/ventoy-linux-setup && sha256sum --status -c SHA256SUMS'])
    for priv in ('software-client.json', 'support-curl.conf', 'support-wget.conf'):
        mode = stat.S_IMODE(os.stat('/usr/lib/ventoy-linux-setup/' + priv).st_mode)
        assert mode == 0o600, '%s mode=%o want 0600' % (priv, mode)

    # Simulate an already configured packaged host with a content-addressed
    # applied snapshot under /opt/ventoy-manual/current (v1), BEFORE upgrading v1 -> v2.
    snapshot_dir = Path('/opt/ventoy-manual/0123456789abcdef')
    if snapshot_dir.exists():
        shutil.rmtree(str(snapshot_dir))
    Path('/opt/ventoy-manual').mkdir(parents=True, exist_ok=True)
    shutil.copytree('/usr/lib/ventoy-linux-setup', str(snapshot_dir))
    current_link = Path('/opt/ventoy-manual/current')
    if current_link.is_symlink() or current_link.exists():
        current_link.unlink()
    current_link.symlink_to(str(snapshot_dir))
    Path('/etc/systemd/system').mkdir(parents=True, exist_ok=True)
    unmodified_unit = Path('/etc/systemd/system/ventoy-package-update.timer')
    modified_unit = Path('/etc/systemd/system/ventoy-manual-init.service')
    fyhoc_unit = Path('/etc/systemd/system/ventoy-fyhoc-unlock.service')
    report_unit = Path('/etc/systemd/system/ventoy-install-report.timer')
    unmodified_unit.write_bytes((snapshot_dir / 'ventoy-package-update.timer').read_bytes())
    modified_unit.write_text('# admin customized unit\n')
    fyhoc_unit.write_text('# business product unit\n')
    report_unit.write_text('# boot report timer\n')
    Path('/etc/tmpfiles.d').mkdir(parents=True, exist_ok=True)
    osc = Path('/etc/tmpfiles.d/20-systemd-osc-context.conf')
    if osc.is_symlink() or osc.exists():
        osc.unlink()
    osc.symlink_to('/dev/null')
    state_dir = Path('/var/lib/ventoy-center/manual-init')
    state_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(str(state_dir), 0o700)
    (state_dir / 'configured').write_text('ok\n')
    (state_dir / 'setup-source').write_text('package\n')

    # Upgrade v1 -> v2 natively (Policy 3A): package files update to v2, while
    # the applied /opt/ventoy-manual/current snapshot stays pinned to v1 so
    # rebooting never triggers silent migration until the operator runs --upgrade.
    if family == 'deb':
        run(['dpkg', '-i', v2])
        assert run(['dpkg', '--verify', 'ventoy-linux-setup']).strip() == ''
    else:
        run(['rpm', '-Uvh', v2])
        assert run(['rpm', '-V', 'ventoy-linux-setup']).strip() == ''
    assert current_link.is_symlink() and os.path.realpath(str(current_link)) == str(snapshot_dir)
    assert '0.3.0-alpha.76' in (snapshot_dir / 'VERSION').read_text()
    assert '0.3.0-alpha.76' not in run(['/usr/bin/ventoy-linux-setup', '--version'])
    run(['sh', '-c', 'cd /usr/lib/ventoy-linux-setup && sha256sum --status -c SHA256SUMS'])
    assert unmodified_unit.exists() and modified_unit.exists() and fyhoc_unit.exists() and report_unit.exists()

    # Policy 4A: direct dpkg -r / rpm -e removes only setup package + unmodified setup units.
    if family == 'deb':
        out = run(['dpkg', '--purge', 'ventoy-linux-setup'])
    else:
        out = run(['rpm', '-e', 'ventoy-linux-setup'])
    assert 'managed software, SSH, accounts, network, kernel policy and hostname were preserved' in out, out
    assert not Path('/usr/bin/ventoy-linux-setup').exists()
    assert not Path('/usr/lib/ventoy-linux-setup').exists()
    assert not Path('/etc/profile.d/ventoy-linux-setup-completion.sh').exists()
    assert not unmodified_unit.exists(), 'Unmodified setup unit should be removed on direct package erase'
    assert modified_unit.read_text() == '# admin customized unit\n', 'Admin-modified unit must be preserved'
    assert fyhoc_unit.read_text() == '# business product unit\n', 'Business unit must be preserved'
    assert report_unit.read_text() == '# boot report timer\n', 'Boot report unit must be preserved'
    assert osc.is_symlink() and os.readlink(str(osc)) == '/dev/null', 'OSC disablement must be preserved'

    # Clean up test artifacts in disposable container
    for p in (modified_unit, fyhoc_unit, report_unit, osc, current_link, state_dir / 'configured', state_dir / 'setup-source'):
        if p.is_symlink() or p.exists():
            p.unlink()
    if snapshot_dir.exists():
        shutil.rmtree(str(snapshot_dir))
    for d in ('/opt/ventoy-manual', str(state_dir), '/var/lib/ventoy-center'):
        try:
            os.rmdir(d)
        except OSError:
            pass
    print('NATIVE_PACKAGES_VERIFIED: %s (install, verify, 3A, v1->v2 upgrade, 4A direct removal)' % family)


if __name__ == '__main__':
    main()
