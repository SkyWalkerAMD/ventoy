"""Run report/cache hooks in disposable roots; compare previews to native sizing."""
import importlib.util
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'internal/center/assets/install-support'
spec = importlib.util.spec_from_file_location('acceptance', ROOT/'scripts/validate_install_acceptance.py')
acceptance = importlib.util.module_from_spec(spec); spec.loader.exec_module(acceptance)


def run(script, *args, env=None, ok=True):
    p = subprocess.run(['sh', str(script), *map(str, args)], env=env, text=True, capture_output=True)
    if ok and p.returncode:
        raise AssertionError(p.stdout + p.stderr)
    return p


with tempfile.TemporaryDirectory() as directory:
    base = Path(directory)
    src = base/'support'
    shutil.copytree(ASSETS, src)
    (src/'support-version').write_text('test-release\n')
    (src/'support-cache-url').write_text('http://192.168.1.2:26081/installer-cache\n')
    target = base/'target'
    (target/'etc/apt/sources.list.d').mkdir(parents=True)
    (target/'etc/os-release').write_text('ID=ubuntu\nVERSION_ID=22.04\n')
    (target/'etc/hostname').write_text('keep-my-host\n')
    sources = target/'etc/apt/sources.list.d/ubuntu.sources'
    original = 'Types: deb\nURIs: https://archive.ubuntu.com/ubuntu/\nSuites: jammy jammy-updates\nComponents: main\nSigned-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n'
    sources.write_text(original)
    custom = target/'etc/apt/sources.list'
    custom.write_text('deb https://archiveXubuntuYcom/ubuntu jammy main\ndeb https://mirror.example/ubuntu jammy main\n')
    run(src/'support-cache.sh', target)
    wanted = original.replace('https://archive.ubuntu.com/ubuntu/', 'http://192.168.1.2:26081/installer-cache/ubuntu/')
    assert sources.read_text() == wanted
    assert sources.with_name(sources.name+'.before-ventoy-cache').read_text() == original
    run(src/'support-cache.sh', target)
    assert sources.read_text() == wanted
    assert custom.read_text().startswith('deb https://archiveXubuntuYcom')
    assert 'trusted=yes' not in sources.read_text()
    apt_config = (target/'etc/apt/apt.conf.d/90ventoy-installer-cache').read_text()
    assert 'Acquire::http::Timeout "1200"' in apt_config
    assert 'Acquire::AllowInsecureRepositories "false"' in apt_config
    probes = base/'cache-probes'
    probes.mkdir()
    probe = probes/'curl'
    probe.write_text('#!/bin/sh\nfor url do :; done\n[ "$url" = "$TEST_CACHE/healthz" ] || exit 7\necho ventoy-installer-cache\n')
    probe.chmod(0o700)
    primary = 'http://192.168.1.2:26081'
    alternate = 'http://[2001:db8::2]:26081'
    (src/'support-cache-url6').write_text(alternate+'/installer-cache\n')
    for available in (alternate, primary, ''):
        env = dict(os.environ, PATH=str(probes)+':'+os.environ['PATH'], TEST_CACHE=available)
        selected = run(src/'support-cache.sh', '--url', env=env).stdout.strip()
        assert selected == (available+'/installer-cache' if available else '')
        run(src/'support-cache.sh', target, env=env)
        assert sources.read_text() == wanted.replace(primary, available or primary)
        assert sources.with_name(sources.name+'.before-ventoy-cache').read_text() == original
        assert 'https://mirror.example/' in custom.read_text()
    installed = run(src/'support-install.sh', target)
    assert not installed.stdout
    assert (target/'etc/hostname').read_text() == 'keep-my-host\n'
    assert (target/'var/lib/ventoy-center/install-mode').read_text() == 'manual\n'
    assert (target/'usr/local/lib/ventoy-install-support/acceptance.sh').stat().st_mode & 0o777 == 0o700
    assert (target/'etc/systemd/system/timers.target.wants/ventoy-install-report.timer').is_symlink()
    profile_banner = target/'etc/profile.d/90-ventoy-install-report.sh'
    issue_banner = target/'etc/issue.d/90-ventoy.issue'
    assert not profile_banner.exists() and not issue_banner.exists()

    # Upgrading setup removes its previous generated banners, never the normal
    # distribution banners or a local customization at the old managed paths.
    profile_banner.parent.mkdir(parents=True)
    issue_banner.parent.mkdir(parents=True)
    profile_banner.write_text('case "$-" in *i*) [ ! -r /run/ventoy-install-report.txt ] || cat /run/ventoy-install-report.txt;; esac\n')
    issue_banner.write_text('\nVentoy installation report | old-release | manual\nSetup: PRELOADED\n')
    (target/'etc/issue').write_text('Distribution console login\n')
    (target/'etc/motd').write_text('Local administrator message\n')
    run(src/'support-install.sh', target)
    assert not profile_banner.exists() and not issue_banner.exists()
    assert (target/'etc/issue').read_text() == 'Distribution console login\n'
    assert (target/'etc/motd').read_text() == 'Local administrator message\n'
    for p in (profile_banner, issue_banner):
        p.write_text('Local customization\n')
    run(src/'support-install.sh', target)
    assert all(p.read_text() == 'Local customization\n' for p in (profile_banner, issue_banner))
    for p in (profile_banner, issue_banner):
        p.unlink()
        p.symlink_to(target/'etc/issue')
    run(src/'support-install.sh', target)
    assert all(p.is_symlink() for p in (profile_banner, issue_banner))
    assert (target/'etc/issue').read_text() == 'Distribution console login\n'
    for p in (profile_banner, issue_banner):
        p.unlink()
    # Never traverse a symlinked banner directory during migration.
    profile_banner.parent.rmdir()
    profile_banner.parent.symlink_to(issue_banner.parent, target_is_directory=True)
    blocked = run(src/'support-install.sh', target, ok=False)
    assert blocked.returncode and 'Unsafe support destination: /etc/profile.d' in blocked.stderr
    profile_banner.parent.unlink()
    (target/'var/lib/ventoy-center/install-mode').write_text('automatic\n')
    run(src/'support-install.sh', target)
    assert (target/'var/lib/ventoy-center/install-mode').read_text() == 'automatic\n'

    # Exercise the real reporter with every system path isolated and service
    # commands stubbed. Never change the runner's getty, hostname, APT or SSH.
    for d in ('run/lock', 'proc/sys/kernel/random', 'usr/local/sbin', 'fake-bin', 'dev'):
        (target/d).mkdir(parents=True, exist_ok=True)
    (target/'proc/sys/kernel/random/boot_id').write_text('boot-one\n')
    (target/'proc/mdstat').write_text('Personalities : [raid1]\n')
    (target/'usr/local/sbin/ventoy-center-update-policy').write_text('#!/bin/sh\nexit 0\n')
    uploads = target/'uploads'
    upload_failure = target/'upload-failure'
    (target/'usr/local/lib/ventoy-install-support/support-diagnostic.sh').write_text('#!/bin/sh\necho attempt >> "'+str(uploads)+'"\n[ ! -f "'+str(upload_failure)+'" ]\n')
    commands = target/'commands'
    stubs = {
        'findmnt': 'echo ext4', 'hostname': 'echo user-host',
        'ip': 'case "$1" in -4) echo "2: eno1 inet 192.0.2.1/24 scope global";; -6) echo "2: eno1 inet6 2001:db8::1/64 scope global";; esac',
        'systemctl': 'echo "$*" >> "'+str(commands)+'"; case "$1" in show) echo ActiveState=inactive;; esac',
        'agetty': 'echo "agetty $*" >> "'+str(commands)+'"; exit 1',
    }
    for name, body in stubs.items():
        p = target/'fake-bin'/name; p.write_text('#!/bin/sh\n'+body+'\n'); p.chmod(0o755)
    source = (ASSETS/'support-report.sh').read_text()
    source = re.sub(r'(?<![\w/])/(var|run|etc|proc|usr|dev|root)(?=/)', lambda m: str(target)+m[0], source)
    script = base/'report.sh'; script.write_text(source)
    env = dict(os.environ, PATH=str(target/'fake-bin')+':'+os.environ['PATH'])
    (target/'tmp').mkdir()
    (target/'tmp/ventoy-center-menu.log').write_text(
        'fatal EARLY-FAILURE\nPASSWORD=redaction-check\n' + 'late progress\n' * 90 + 'RECENT-FAILURE\n')
    diag_dir = target/'usr/local/lib/ventoy-install-support'
    metadata = base/'support-metadata.sh'
    metadata.write_text(re.sub(r'(?<![\w/])/(var|proc|etc|usr|root)(?=/)', lambda m: str(target)+m[0],
                               (ASSETS/'support-metadata.sh').read_text()))
    shutil.copy2(metadata, diag_dir/'support-metadata.sh')
    diagnostic = (ASSETS/'support-diagnostic.sh').read_text()
    diagnostic = re.sub(r'(?<![\w/])/(var|tmp|run|sys|proc|usr|dev|root)(?=/)', lambda m: str(target)+m[0], diagnostic)
    real_diag = diag_dir/'test-diagnostic.sh'
    real_diag.write_text(diagnostic)
    (diag_dir/'support-url').write_text('https://test.invalid/diagnostics/v1/report\n')
    for name, body in {'curl': 'exit 7', 'journalctl': 'echo first-boot-journal'}.items():
        p = target/'fake-bin'/name
        p.write_text('#!/bin/sh\n'+body+'\n')
        p.chmod(0o755)
    failed = run(real_diag, 'failure', 'First boot failed', 'first-boot-root-ssh', 7, env=env, ok=False)
    assert failed.returncode == 7
    saved = target/'var/lib/ventoy-center/installation-failure.log'
    report = saved.read_text()
    for entry in ('EARLY-FAILURE', 'RECENT-FAILURE', 'first-boot-journal',
                  'failure_stage=first-boot-root-ssh', 'exit_status=7'):
        assert entry in report
    assert 'redaction-check' not in report and saved.stat().st_mode & 0o777 == 0o600
    assert run(real_diag, 'resend', 'failure', env=env, ok=False).returncode == 7
    assert saved.read_text() == report
    assert run(real_diag, 'observed', 'Installer warning', env=env, ok=False).returncode == 7
    assert (target/'tmp/ventoy-install-observed.log').exists() and saved.read_text() == report
    (diag_dir/'support-url6').write_text('https://[2001:db8::2]/diagnostics/v1/report\n')
    (target/'fake-bin/curl').write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$TEST_CURL_LOG"\nfor url do :; done\n'
        '[ "$url" != https://test.invalid/healthz ] || exit 7\n')
    for ca in ('', 'fixture CA'):
        (diag_dir/'support-ca.crt').write_text(ca)
        log = target/'curl-probes'
        log.write_text('')
        run(real_diag, 'resend', 'failure', env=dict(env, TEST_CURL_LOG=str(log)))
        calls = log.read_text().splitlines()
        assert len(calls) == 3 and 'https://[2001:db8::2]/diagnostics/v1/report' in calls[-1]
        assert all(('--cacert' in call) == bool(ca) for call in calls)
        assert all('--config' not in call for call in calls[:-1]) and '--config' in calls[-1]
    (diag_dir/'support-url').unlink()
    saved.unlink()
    console = target/'dev/tty1'
    console.write_text('operator console content\n')
    # Type=simple stays ActiveState=active while bootstrap executes; the timer
    # must defer uploads and keep running until bootstrap finalizes.
    orig_systemctl = (target/'fake-bin/systemctl').read_text()
    (target/'fake-bin/systemctl').write_text(
        '#!/bin/sh\necho "$*" >> "'+str(commands)+'"\n'
        'case "$1:$2" in show:ventoy-center-bootstrap.service) printf "ActiveState=active\\nSubState=running\\n";; '
        'show:*) echo ActiveState=inactive;; esac\n'
    )
    active_commands_before = len(commands.read_text().splitlines()) if commands.exists() else 0
    run(script, env=env)
    active_report = (target/'run/ventoy-install-report.txt').read_text()
    assert 'First-boot initialization: yes' in active_report, active_report
    assert not uploads.exists(), 'premature upload while bootstrap ActiveState=active'
    active_cmds = commands.read_text().splitlines()[active_commands_before:]
    assert 'stop ventoy-install-report.timer' not in active_cmds, active_cmds
    assert active_cmds[-1] == 'start --no-block ventoy-install-report.timer', active_cmds
    # --finalize overrides ActiveState=active and waits for the report lock.
    (target/'var/lib/ventoy-center/automatic-checks').write_text('boot=boot-one\ncompletion=installed\n')
    (target/'var/lib/ventoy-center/completion-confirmed').write_text('installed\n')
    lock_ready = target/'lock-ready'
    lock_holder = subprocess.Popen(
        ['sh', '-c', 'exec 9>"$1"; flock 9; : >"$2"; sleep 1.2', '_', str(target/'run/lock/ventoy-install-report.lock'), str(lock_ready)]
    )
    try:
        for _ in range(50):
            if lock_ready.exists():
                break
            import time
            time.sleep(0.05)
        assert lock_ready.exists(), 'lock holder did not acquire lock'
        run(script, '--finalize', env=env)
    finally:
        lock_holder.wait(timeout=5)
        if lock_ready.exists():
            lock_ready.unlink()
    final_report = (target/'run/ventoy-install-report.txt').read_text()
    assert 'First-boot initialization: no' in final_report and 'Center completion: CONFIRMED.' in final_report, final_report
    assert uploads.read_text().splitlines() == ['attempt']
    (target/'var/lib/ventoy-center/automatic-checks').unlink()
    (target/'var/lib/ventoy-center/completion-confirmed').unlink()
    (target/'run/ventoy-install-report-uploaded').unlink()
    uploads.unlink()
    # auto-restart after automatic-checks passed reports PENDING once and stops the timer.
    (target/'var/lib/ventoy-center/automatic-checks').write_text('boot=boot-one\ncompletion=installed\n')
    (target/'fake-bin/systemctl').write_text(
        '#!/bin/sh\necho "$*" >> "'+str(commands)+'"\n'
        'case "$1:$2" in show:ventoy-center-bootstrap.service) printf "ActiveState=activating\\nSubState=auto-restart\\n";; '
        'show:*) echo ActiveState=inactive;; '
        'list-jobs:*) echo "42 ventoy-center-bootstrap.service start waiting";; esac\n'
    )
    retry_cmds_before = len(commands.read_text().splitlines())
    run(script, env=env)
    retry_report = (target/'run/ventoy-install-report.txt').read_text()
    assert 'First-boot initialization: no' in retry_report and 'Center completion: PENDING.' in retry_report, retry_report
    assert 'stop ventoy-install-report.timer' in commands.read_text().splitlines()[retry_cmds_before:]
    (target/'var/lib/ventoy-center/automatic-checks').unlink()
    (target/'run/ventoy-install-report-uploaded').unlink()
    uploads.unlink()
    (target/'fake-bin/systemctl').write_text(orig_systemctl)
    commands.write_text('')
    reported = run(script, env=env)
    assert not reported.stdout
    report = (target/'run/ventoy-install-report.txt').read_text()
    assert 'PENDING / FAILED' in report and 'PRELOADED, NOT EXECUTED' in report
    assert '192.0.2.1/24' in report and 'user-host' in report and 'VERIFIED' in report
    assert 'IPv6: eno1 2001:db8::1/64' in report
    run(script, env=env)
    assert not profile_banner.exists() and not issue_banner.exists()
    assert console.read_text() == 'operator console content\n'
    assert not any('agetty' in line or 'getty@' in line for line in commands.read_text().splitlines())
    assert uploads.read_text().splitlines() == ['attempt']
    assert not any(x.startswith(('restart ', 'kill ', 'start ')) for x in commands.read_text().splitlines())
    (target/'var/lib/ventoy-center/automatic-checks').write_text('boot=boot-one\n')
    (target/'proc/sys/kernel/random/boot_id').write_text('boot-two\n')
    run(script, env=env)
    report = (target/'run/ventoy-install-report.txt').read_text()
    assert 'Acceptance boot: boot-one' in report and 'Current boot: boot-two' in report
    assert not profile_banner.exists() and not issue_banner.exists()
    assert console.read_text() == 'operator console content\n'

    # Setup completion must refresh the center report without console output;
    # a failed upload keeps retrying instead of silently losing it.
    (target/'var/lib/ventoy-center/manual-init').mkdir()
    (target/'var/lib/ventoy-center/manual-init/status').write_text('verified\n')
    upload_failure.touch()
    stops = commands.read_text().splitlines().count('stop ventoy-install-report.timer')
    run(script, env=env)
    assert stops and commands.read_text().splitlines().count('stop ventoy-install-report.timer') == stops
    assert commands.read_text().splitlines()[-1] == 'start --no-block ventoy-install-report.timer'
    upload_failure.unlink()
    run(script, env=env)
    assert not any('agetty' in line or 'getty@' in line for line in commands.read_text().splitlines())
    assert not profile_banner.exists() and not issue_banner.exists()
    assert console.read_text() == 'operator console content\n'
    assert uploads.read_text().splitlines() == ['attempt'] * 4
    assert 'Setup result: unverified applied setup identity' in (target/'run/ventoy-install-report.txt').read_text()

    # Report scripts are deliberately inert during installation: writing their
    # systemd units must not start any service or run the full setup.
    assert (target/'var/lib/ventoy-center/manual-init/status').read_text() == 'verified\n'

    # The root LV uses md0. /boot uses md1. Both arrays are built from
    # partitions on the same two physical disks, even when disk names change.
    devices = target/'sys/devices'
    blocks = target/'sys/class/block'
    blocks.mkdir(parents=True)
    for name in ('dm-0', 'md0', 'md1', 'sda', 'sdb'):
        (devices/name/'slaves').mkdir(parents=True)
        (blocks/name).symlink_to(devices/name)
        (target/'dev'/name).touch()
    (devices/'dm-0/slaves/md0').symlink_to(devices/'md0')
    for index, array in enumerate(('md0', 'md1'), 1):
        (devices/array/'md').mkdir()
        for key, value in (('level','raid1'), ('raid_disks','2'), ('degraded','0')):
            (devices/array/'md'/key).write_text(value+'\n')
        for disk in ('sda', 'sdb'):
            part = devices/disk/(disk+str(index))
            part.mkdir()
            (part/'partition').write_text(str(index)+'\n')
            (devices/disk/'serial').write_text(disk.upper()+'-ID\n')
            (devices/array/'slaves'/part.name).symlink_to(part)
    for name, body in {
        'id': 'echo 0', 'udevadm': 'exit 0', 'lsblk': 'exit 0',
        'findmnt': 'case "$3:$4" in FSTYPE:/) echo xfs;; SOURCE:/) echo "'+str(target/'dev/dm-0')+'";; SOURCE:/boot) echo "'+str(target/'dev/md1')+'";; esac',
    }.items():
        p = target/'fake-bin'/name
        p.write_text('#!/bin/sh\n'+body+'\n')
        p.chmod(0o755)
    (target/'root').mkdir(exist_ok=True)
    runner = target/'root/ventoy-linux-setup.run'
    runner.write_bytes(b'current runner')
    checksum = hashlib.sha256(runner.read_bytes()).hexdigest()
    runner.with_name(runner.name+'.sha256').write_text(checksum+'  '+runner.name+'\n')
    source = (ASSETS/'acceptance.sh').read_text()
    snapshot = base/'snapshot.sh'
    snapshot.write_text(re.sub(r'(?<![\w/])/(var|run|proc|sys|etc|usr|dev|root)(?=/)',
                               lambda m: str(target)+m[0], source))

    def capture():
        result = run(snapshot, env=env)
        saved = next(line.split('Evidence saved: ', 1)[1] for line in result.stdout.splitlines()
                     if line.startswith('Evidence saved: '))
        return acceptance.parse(saved)

    manual = target/'var/lib/ventoy-center/manual-init'
    assert capture()['setup'] == 'unverified applied setup identity'
    for flag, reason in (('software-request', 'software request'), ('root-password-pending', 'root password request')):
        (manual/flag).write_text('1\n')
        assert capture()['setup'] == 'pending ' + reason
        run(script, env=env)
        assert 'Setup result: pending ' + reason in (target/'run/ventoy-install-report.txt').read_text()
        assert (manual/'status').read_text() == 'verified\n'
        (manual/flag).unlink()
    payload = 'f' * 64
    (manual/'status').write_text('verified boot=prev time=2026-01-01T00:00:00Z payload_sha256='+payload+' runner_sha256='+checksum+'\n')
    observed = capture()
    assert observed['format'] == 'ventoy-acceptance-v3' and observed['setup'] == 'verified'
    assert observed['setup_applied_sha256'] == checksum and observed['setup_applied_payload_sha256'] == payload
    assert observed['disk_boot'] == 'yes'
    for mount, md in (('root','md0'), ('boot','md1')):
        assert observed[mount+'_md'] == md and observed[mount+'_members'] == 'SDA-ID,SDB-ID'
        assert observed[mount+'_level'] == 'raid1' and observed[mount+'_degraded'] == '0'
    assert observed['setup_sha256'] == observed['setup_expected_sha256'] == checksum
    runner.write_bytes(b'changed runner')
    changed = hashlib.sha256(runner.read_bytes()).hexdigest()
    assert capture()['setup_sha256'] == changed and changed != checksum
    runner.with_name(runner.name+'.sha256').write_text(changed+'  '+runner.name+'\n')
    downloaded = capture()
    assert downloaded['setup_sha256'] == downloaded['setup_expected_sha256'] == changed
    assert downloaded['setup_applied_sha256'] == checksum and downloaded['setup'] != 'verified'
    fields = run(metadata, env=env).stdout.splitlines()
    assert 'VC_META setup_sha256='+changed in fields and 'VC_META setup_applied_sha256='+checksum in fields
    assert 'VC_META setup_expected_sha256='+changed in fields
    assert 'VC_META setup_applied_payload_sha256='+payload in fields and 'VC_META setup_status=verified' not in fields
    run(script, env=env)
    report = (target/'run/ventoy-install-report.txt').read_text()
    assert 'Preloaded setup SHA-256: '+changed in report and 'Expected setup SHA-256: '+changed in report
    assert 'Last applied runner SHA-256: '+checksum in report and 'Last applied payload SHA-256: '+payload in report
    runner.unlink()
    assert capture()['setup_sha256'] == ''
    # Packaged PXE host (no /root/ventoy-linux-setup.run, only /usr/bin/ventoy-linux-setup)
    (target/'usr/bin').mkdir(parents=True, exist_ok=True)
    pkg_cli = target/'usr/bin/ventoy-linux-setup'
    pkg_cli.write_bytes(b'#!/usr/bin/env bash\necho packaged\n')
    pkg_cli_sha = hashlib.sha256(pkg_cli.read_bytes()).hexdigest()
    (target/'var/lib/ventoy-center/manual-setup-preloaded').write_text(
        'PRELOADED_ONLY\nformat=deb\ncli_sha256='+pkg_cli_sha+'\n')
    (manual/'status').unlink()
    run(script, env=env)
    pkg_pre_report = (target/'run/ventoy-install-report.txt').read_text()
    assert 'Run sudo ventoy-linux-setup ' in pkg_pre_report, pkg_pre_report
    assert 'Preloaded setup SHA-256: '+pkg_cli_sha in pkg_pre_report, pkg_pre_report
    assert 'Expected setup SHA-256: '+pkg_cli_sha in pkg_pre_report, pkg_pre_report
    (manual/'status').write_text(
        'verified boot=prev time=2026-01-01T00:00:00Z payload_sha256='+payload+' runner_sha256='+pkg_cli_sha+'\n')
    pkg_obs = capture()
    assert pkg_obs['setup'] == 'verified' and pkg_obs['setup_sha256'] == pkg_cli_sha and pkg_obs['setup_expected_sha256'] == pkg_cli_sha
    pkg_meta = run(metadata, env=env).stdout.splitlines()
    assert 'VC_META setup_sha256='+pkg_cli_sha in pkg_meta, pkg_meta
    assert 'VC_META setup_expected_sha256='+pkg_cli_sha in pkg_meta, pkg_meta
    run(script, env=env)
    pkg_post_report = (target/'run/ventoy-install-report.txt').read_text()
    assert 'Preloaded setup SHA-256: '+pkg_cli_sha in pkg_post_report, pkg_post_report
    assert 'Expected setup SHA-256: '+pkg_cli_sha in pkg_post_report, pkg_post_report
    # After --update-setup upgrades the package, setup-cli.sha256 supersedes stale manual-setup-preloaded
    pkg_cli.write_bytes(b'#!/usr/bin/env bash\necho packaged-upgraded\n')
    upgraded_sha = hashlib.sha256(pkg_cli.read_bytes()).hexdigest()
    (target/'var/lib/ventoy-center/setup-cli.sha256').write_text(upgraded_sha+'  /usr/bin/ventoy-linux-setup\n')
    (manual/'status').write_text(
        'verified boot=prev time=2026-01-01T00:00:00Z payload_sha256='+payload+' runner_sha256='+upgraded_sha+'\n')
    upg_obs = capture()
    assert upg_obs['setup'] == 'verified' and upg_obs['setup_sha256'] == upgraded_sha and upg_obs['setup_expected_sha256'] == upgraded_sha
    upg_meta = run(metadata, env=env).stdout.splitlines()
    assert 'VC_META setup_expected_sha256='+upgraded_sha in upg_meta, upg_meta
    run(script, env=env)
    assert 'Expected setup SHA-256: '+upgraded_sha in (target/'run/ventoy-install-report.txt').read_text()
    (target/'var/lib/ventoy-center/setup-cli.sha256').unlink()
    pkg_cli.unlink()
    # Intel IMSM BIOS RAID: inactive container + active md126 with whole-disk slaves.
    md126 = devices/'md126'
    (md126/'md').mkdir(parents=True)
    (md126/'slaves').mkdir()
    for key, value in (('level','raid1'), ('raid_disks','2'), ('degraded','0'), ('metadata_version','external:/md127/0')):
        (md126/'md'/key).write_text(value+'\n')
    for disk in ('sda', 'sdb'):
        (md126/'slaves'/disk).symlink_to(devices/disk)
    (blocks/'md126').symlink_to(md126)
    for pnum in ('2', '4'):
        part = md126/('md126p'+pnum)
        part.mkdir()
        (part/'partition').write_text(pnum+'\n')
        (blocks/('md126p'+pnum)).symlink_to(part)
        (target/'dev'/('md126p'+pnum)).touch()
    (target/'proc/mdstat').write_text(
        'Personalities : [raid1]\n'
        'md126 : active (auto-read-only) raid1 sda[1] sdb[0]\n'
        '      445403136 blocks super external:/md127/0 [2/2] [UU]\n'
        'md127 : inactive sdb[1](S) sda[0](S)\n'
        '      10402 blocks super external:imsm\n'
    )
    (target/'fake-bin/findmnt').write_text(
        '#!/bin/sh\ncase "$3:$4" in FSTYPE:/) echo ext4;; SOURCE:/) echo "'+str(target/'dev/md126p4')+'";; SOURCE:/boot) echo "'+str(target/'dev/md126p2')+'";; esac\n'
    )
    (target/'var/lib/ventoy-center/bios-raid-target-serials').write_text('imsm:1a2b3c4d:5e6f7081:92a3b4c5:d6e7f809 SDA-ID SDB-ID\n')
    imsm_obs = capture()
    assert imsm_obs['raid'] == 'healthy-or-syncing', imsm_obs
    assert imsm_obs['disk_boot'] == 'yes'
    assert imsm_obs['root_md'] == 'md126' and imsm_obs['boot_md'] == 'md126'
    assert imsm_obs['root_members'] == 'SDA-ID,SDB-ID' and imsm_obs['boot_members'] == 'SDA-ID,SDB-ID'
    assert imsm_obs['bios_raid_target_members'] == 'SDA-ID,SDB-ID', imsm_obs
    (target/'var/lib/ventoy-center/bios-raid-target-serials').unlink()
    (target/'proc/mdstat').write_text('Personalities : [raid1]\nmd0 : inactive sda1[0]\n      10402 blocks super 1.2\n')
    assert capture()['raid'] == 'degraded'
    (target/'proc/mdstat').write_text('Personalities : [raid1]\nmd0 : active raid1 sda1[0] sdb1[1]\n      1000 blocks [2/2] [UU]\n')
    (target/'fake-bin/findmnt').write_text(
        '#!/bin/sh\ncase "$3:$4" in FSTYPE:/) echo xfs;; SOURCE:/) echo "'+str(target/'dev/dm-0')+'";; SOURCE:/boot) echo "'+str(target/'dev/md1')+'";; esac\n'
    )
    (devices/'dm-0/slaves/md0').unlink()
    assert 'root_md' not in capture()
    (target/'fake-bin/findmnt').write_text('#!/bin/sh\ncase "$3" in FSTYPE) echo nfs4;; SOURCE) echo server:/export;; esac\n')
    assert capture()['disk_boot'] == 'no'

first = dict(format='ventoy-acceptance-v3',boot_id='a',hostname='node',kernel='fixed',rootfs='xfs',mode='automatic',release='test-release',system='test OS',node_id='node-a',attempt_id='install-a',setup_sha256='a'*64,setup_expected_sha256='a'*64,setup_applied_sha256='a'*64,setup_applied_payload_sha256='c'*64,disk_boot='yes',ssh_active='yes',permitrootlogin='yes',passwordauthentication='yes',dhcp_observed='yes',update_policy='verified',raid='healthy-or-syncing',setup='verified boot=a')
second = dict(first,boot_id='b')
assert not acceptance.check(first, second, True)
for changes in ({'boot_id':'a'}, {'boot_id':''}, {'setup_sha256':'unknown'}, {'setup_expected_sha256':'b'*64}, {'format':'ventoy-acceptance-v1'}, {'format':'ventoy-acceptance-v2'}, {'setup_applied_payload_sha256':''}, {'setup_applied_payload_sha256':'d'*64}, {'kernel':'new'}, {'update_policy':'failed'}, {'setup':'failed'}, {'setup':'verified-incomplete'}, {'raid':'degraded'}, {'permitrootlogin':'prohibit-password'}):
    assert acceptance.check(first, dict(second, **changes), True), changes
downloaded = dict(first, setup_sha256='b'*64, setup_expected_sha256='b'*64)
assert not acceptance.check(downloaded, dict(downloaded, boot_id='b'))
assert any('last applied setup runner differs' in err for err in acceptance.check(downloaded, dict(downloaded, boot_id='b'), True))
v6_first = dict(first, ipv4_global='no', ipv6_global='yes', dhcp_observed='no')
assert acceptance.check(v6_first, dict(v6_first,boot_id='b'), True, True, True)
for mount in ('root', 'boot'):
    for key in ('source', 'md', 'level', 'raid_disks', 'degraded', 'members'):
        v6_first[mount+'_'+key] = observed[mount+'_'+key]
v6_first['raid1_target_members'] = 'SDA-ID,SDB-ID'
v6_second = dict(v6_first, boot_id='b')
assert not acceptance.check(v6_first, v6_second, True, True, True)
for changes in ({'root_level':'raid0'}, {'boot_level':'raid5'}, {'root_degraded':'1'},
                {'boot_members':'SDA-ID,OTHER'}, {'raid1_target_members':'OTHER,SDB-ID'},
                {'root_members':'SDA-ID,SDA-ID'}, {'boot_md':'md0'}, {'root_source':''}, {'node_id':''}):
    assert acceptance.check(v6_first, dict(v6_second, **changes), True, True, True), changes
assert not acceptance.check(v6_first, dict(v6_second, root_md='md126', boot_md='md127'), True, True, True)
manual = {k:v for k,v in v6_first.items() if k != 'raid1_target_members'}
assert acceptance.check(manual, dict(manual, boot_id='b'), require_raid1=True, ipv6_only=True)
assert not acceptance.check(manual, dict(manual, boot_id='b'), raid1_targets=('SDB-ID', 'SDA-ID'), ipv6_only=True)
assert acceptance.check(manual, dict(manual, boot_id='b'), raid1_targets=('OTHER', 'SDB-ID'), ipv6_only=True)
replaced = 'OTHER,SDB-ID'
assert acceptance.check(v6_first, dict(v6_second, root_members=replaced, boot_members=replaced,
                                       raid1_target_members=replaced), True, True, True)
assert acceptance.check(v6_first, dict(v6_second, ipv4_global='yes'), True, True, True)
assert acceptance.check(v6_first, dict(v6_second, attempt_id='other-install'), True, True, True)

if len(sys.argv) > 1:
    fixtures = Path(sys.argv[1])
    client_source = (fixtures/'pxe/rocky-8/client.py').read_text()
    ns = {'__name__':'preview_test'}; exec(compile(client_source,'client.py','exec'),ns)
    shell_source = (ROOT/'internal/center/templates/storage-preview.sh').read_text()
    for capacity, expected in ((120,1),(239,1),(240,2),(480,4),(960,8),(1920,16),(3840,32)):
        disks = [dict(name='sda',serial='FIRST',size=capacity*10**9),dict(name='sdb',serial='SECOND',size=capacity*2*10**9)]
        for firmware in ('uefi','bios'):
            for fs in ('ext4','xfs'):
                preview=ns['partition_preview'](disks,fs,firmware)
                assert 'FIRST' in preview and 'SECOND' in preview and 'RAID1' in preview
                assert '%9.2f GiB' % (32768*expected/1024) in preview
                command=shell_source+'\nvc_preview %s %s %s RAID1\n' % (capacity*10**9,fs,firmware)
                output=subprocess.check_output(['sh','-eu'],input=command,text=True)
                for size in (1280,8192,16384,32768): assert str(size*expected)+' MiB' in output
    try: ns['partition_preview']([dict(name='sda',serial='a',size=119*10**9)],'xfs','uefi')
    except RuntimeError: pass
    else: raise AssertionError('small disk accepted')

print('INSTALL_SUPPORT_PASS: cache source integrity, inert hooks, quiet two-boot reports, legacy banner migration and preview tiers')
