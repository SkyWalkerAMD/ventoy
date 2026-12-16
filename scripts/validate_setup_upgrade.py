"""Existing-node upgrades: real launch/update flow and isolated installed state.

The transports and OS helpers are inert fixtures. No host accounts, network,
services, kernels or installation files are modified.
"""
import hashlib
import errno
import io
import os
from pathlib import Path
import re
import select
import shlex
import subprocess
import sys
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

if sys.platform != 'linux':
    print('SKIP: Linux existing-node upgrade tests')
    sys.exit(0)
import pty

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'internal/center/assets'
LAUNCHER = (ASSETS / 'manual-launcher.sh').read_text().replace(
    "[[ $EUID == 0 ]] || { echo 'Run with root or sudo.' >&2; exit 1; }", ':').replace(
    '/var/tmp/ventoy-manual.XXXXXXXX', '"$UPGRADE_FIXTURE/launcher.XXXXXXXX"')


def bundle(version, payload=None):
    # Only the root ownership check is modeled for unprivileged CI fixtures.
    updater = (ASSETS / 'manual/setup-release.py').read_text().replace(
        'from software import Client, HERE', '''from software import Client, HERE
def _fixture_owned(original):
    def owned(path, *args, **kwargs):
        st = original(path, *args, **kwargs)
        if str(path).startswith(os.environ['UPGRADE_FIXTURE'] + '/'):
            values = list(st); values[4] = 0; return os.stat_result(values)
        return st
    return owned
os.stat = _fixture_owned(os.stat)
os.lstat = _fixture_owned(os.lstat)''')
    files = {
        'VERSION': version + '\n',
        'software-client.json': '{"enabled":true}',
        'setup-release.py': updater,
        'software.py': '''import io, json, hashlib, os
HERE = os.path.dirname(__file__)
class DownloadProgress:
    def __init__(self, name, total): pass
    def update(self, size): pass
class Client:
    def __init__(self, config): pass
    def get(self, endpoint, params):
        root = os.environ['UPGRADE_FIXTURE']
        with open(root+'/requests','a') as f: f.write(endpoint+'\\n')
        with open(root+'/center.run','rb') as f: data = f.read()
        if endpoint == 'setup-release':
            digest = hashlib.sha256(data).hexdigest()
            if os.environ.get('BAD_CHECKSUM'): digest = '0'*64
            data = json.dumps(dict(version='new',bytes=len(data),sha256=digest)).encode()
        elif endpoint != 'setup-release/download': raise ValueError(endpoint)
        return io.BytesIO(data)
''',
        'install.sh': '#!/bin/bash\nprintf "%s\\n" ' + shlex.quote(version) + ' "$@" >> "$UPGRADE_FIXTURE/applied"\nexit "${APPLY_RC:-0}"\n',
        'root-password.sh': '#!/bin/bash\nexit 99\n',
    }
    if payload:
        files.update(payload)
    files['SHA256SUMS'] = ''.join(hashlib.sha256(files[name].encode()).hexdigest() + '  ' + name + '\n'
                                  for name in sorted(files) if name != 'SHA256SUMS')
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w:gz') as archive:
        for name, text in files.items():
            data = text.encode()
            item = tarfile.TarInfo('ventoy-manual-setup/' + name)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
    data = stream.getvalue()
    return LAUNCHER.replace('@SETUP_VERSION@', version).replace(
        '@ARCHIVE_SHA256@', hashlib.sha256(data).hexdigest()).encode() + data


class RunnerUpgrade(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='vc-upgrade-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.runner = self.root / 'setup.run'
        self.old, self.new = bundle('old'), bundle('new')
        self.runner.write_bytes(self.old)
        self.runner.chmod(0o700)
        (self.root / 'center.run').write_bytes(self.new)
        self.env = dict(os.environ, UPGRADE_FIXTURE=str(self.root))
        for key in ('BASH_ENV', 'ENV', 'BAD_CHECKSUM', 'APPLY_RC'):
            self.env.pop(key, None)

    def run_setup(self, *args):
        return subprocess.run(['bash', './setup.run', *args], cwd=self.root,
                              env=self.env, capture_output=True, text=True, timeout=20)

    def test_update_then_execute_new_payload_with_options(self):
        result = self.run_setup('--upgrade', '--hostname', 'kept-node', '--keep-passwords')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.runner.read_bytes(), self.new)
        self.assertEqual((self.root / 'applied').read_text(), 'new\n--apply\n--hostname\nkept-node\n--keep-passwords\n')
        backups = list(self.root.glob('setup.run.previous-*'))
        self.assertEqual([p.read_bytes() for p in backups], [self.old])
        self.assertIn('SETUP_UPGRADE:', result.stdout)

    def test_download_only_then_upgrade_already_current_still_applies(self):
        result = self.run_setup('--update-setup')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / 'applied').exists())
        (self.root / 'requests').unlink()
        result = self.run_setup('--upgrade')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'applied').read_text(), 'new\n--apply\n')
        self.assertEqual((self.root / 'requests').read_text(), 'setup-release\n')

    def test_checksum_failure_never_executes_old_or_new(self):
        self.env['BAD_CHECKSUM'] = '1'
        result = self.run_setup('--upgrade')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.runner.read_bytes(), self.old)
        self.assertFalse((self.root / 'applied').exists())

    def test_invalid_or_offline_options_do_not_contact_center(self):
        for args in [('--upgrade', '--offline'), ('--upgrade', '--check'),
                     ('--upgrade', '--hostname'), ('--upgrade', '--hostname', '--offline'),
                     ('--update-setup', '--offline')]:
            result = self.run_setup(*args)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
            self.assertFalse((self.root / 'requests').exists())
            self.assertFalse((self.root / 'applied').exists())

    def test_new_payload_exit_status_is_preserved(self):
        for status in (1, 3, 4):
            self.env['APPLY_RC'] = str(status)
            result = self.run_setup('--upgrade')
            self.assertEqual(result.returncode, status, result.stdout + result.stderr)


class InstalledMigration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='vc-migration-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / 'state'
        self.state.mkdir()
        self.here = self.root / 'payload'
        self.here.mkdir()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.env = dict(os.environ, MIGRATION_FIXTURE=str(self.root), PATH=str(self.bin) + ':' + os.environ['PATH'])
        for key in ('BASH_ENV', 'ENV', 'FAIL_POLICY', 'VENTOY_SETUP_RUNNER_IDENTITY'):
            self.env.pop(key, None)
        for name, value in [('configured', ''), ('accounts-set', 'user\n'), ('offline', '0\n'),
                            ('keep-passwords', '0\n'), ('software-request', '0\n')]:
            (self.state / name).write_text(value)
        (self.root / 'hostname').write_text('operator-name\n')
        (self.root / 'passwords').write_text('operator-root-and-user-password-hashes\n')
        (self.root / 'network').write_text('existing-static-and-dhcp-profiles\n')
        (self.root / 'os-release').write_text('ID=rocky\nVERSION_ID=9.2\n')
        (self.root / 'sbin').mkdir()
        (self.root / 'cloud').mkdir()
        (self.root / 'systemd').mkdir()
        for name, script in {
            'hostname': 'cat "$MIGRATION_FIXTURE/hostname"',
            'findmnt': 'echo xfs',
            'restorecon': ':',
            'systemctl': '''case "$1" in
get-default) echo multi-user.target;;
*) echo "systemctl $*" >> "$MIGRATION_FIXTURE/actions";;
esac''',
        }.items():
            file = self.bin / name
            file.write_text('#!/bin/sh\n' + script + '\n')
            file.chmod(0o755)
        # Exercise the real --resume state machine. Only machine paths,
        # privilege/runtime guards and helper side effects are isolated.
        source = (ASSETS / 'manual/install.sh').read_text()
        source = source.replace('export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C SYSTEMD_PAGER=cat', 'export LC_ALL=C SYSTEMD_PAGER=cat')
        for line in source.splitlines():
            if line.startswith(('[[ $EUID == 0 &&', "[[ $(stat -Lc", '[[ ! -e /run/anaconda')):
                source = source.replace(line, ': # isolated fixture runtime')
        for old, new in {
            '/var/lib/ventoy-center/manual-init': str(self.state),
            '/var/lib/ventoy-center/setup-cli.sha256': str(self.root / 'setup-cli.sha256'),
            '/usr/bin/ventoy-linux-setup': str(self.root / 'usr/bin/ventoy-linux-setup'),
            '/var/log/ventoy-manual-init.log': str(self.root / 'setup.log'),
            '/etc/os-release': str(self.root / 'os-release'),
            '/etc/hostname': str(self.root / 'hostname'),
            '/etc/cloud/cloud.cfg.d': str(self.root / 'cloud'),
            '/usr/local/sbin/safe-server-init': str(self.root / 'sbin/safe-server-init'),
            '/opt/ventoy-manual': str(self.root / 'opt/ventoy-manual'),
            '/usr/share/ventoy-setup': str(self.root / 'share/ventoy-setup'),
            '/usr/lib/tmpfiles.d': str(self.root / 'vendor-tmpfiles'),
            '/lib/tmpfiles.d': str(self.root / 'vendor-lib-tmpfiles'),
            '/etc/tmpfiles.d': str(self.root / 'tmpfiles'),
            '/usr/lib*/systemd/profile.d': str(self.root / 'vendor-profile'),
            '/lib*/systemd/profile.d': str(self.root / 'vendor-lib-profile'),
            '/etc/profile.d': str(self.root / 'profile.d'),
            '/etc/systemd/system': str(self.root / 'systemd'),
        }.items():
            source = source.replace(old, new)
        (self.here / 'install.sh').write_text(source)
        for name in ['support-install.sh', 'support-report.sh', 'e610-driver.sh',
                     'manual-network.sh', 'manual-ssh.sh', 'linux-update-policy.sh', 'safe-server-init.sh']:
            text = '#!/bin/sh\necho "' + name + ' $*" >> "$MIGRATION_FIXTURE/actions"\n'
            if name == 'manual-ssh.sh':
                # Never allow a default-password check/reset on an old node.
                text += '[ "$2" = 1 ] || exit 88\n'
            if name == 'linux-update-policy.sh':
                text += '[ "${FAIL_POLICY:-}" != "$1" ] || exit 89\n'
            (self.here / name).write_text(text)
        for name in ('ventoy-setup-completion.sh', 'ventoy-setup-completion.bash', 'safe-server-init-file.sh',
                     'ventoy-package-update.service', 'ventoy-package-update.timer'):
            (self.here / name).write_bytes((ASSETS / 'manual' / name).read_bytes())
        (self.here / 'root-password.sh').write_text('''#!/bin/bash
set -eu
case "$1" in
    --prompt) echo FIXTURE_PASSWORD_PROMPT >&2; [[ ${FIXTURE_ROOT_CHOICE:-change} != keep ]] || exit 0; echo fixture-secret;;
    --apply) IFS= read -r password; [[ $password == fixture-secret ]]; [[ -z ${FAIL_PASSWORD:-} ]]; echo FIXTURE_PASSWORD_APPLIED;;
    *) exit 99;;
esac
''')
        self.release('new')

    def release(self, version):
        (self.here / 'VERSION').write_text(version + '\n')
        (self.here / 'ventoy-manual-init.service').write_text('fixture service ' + version + '\n')
        (self.here / 'SHA256SUMS').write_text(''.join(
            hashlib.sha256(p.read_bytes()).hexdigest() + '  ' + p.name + '\n'
            for p in sorted(self.here.iterdir()) if p.name != 'SHA256SUMS'))

    def resume(self, mode='--resume', *args):
        result = subprocess.run(['bash', str(self.here / 'install.sh'), mode, *args], env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual((self.root / 'hostname').read_text(), 'operator-name\n')
        self.assertEqual((self.root / 'passwords').read_text(), 'operator-root-and-user-password-hashes\n')
        self.assertEqual((self.root / 'network').read_text(), 'existing-static-and-dhcp-profiles\n')
        return result

    def test_daily_timer_and_offline_guard(self):
        (self.here/'software.py').write_text('import sys; print("fixture action", sys.argv[1])\n')
        self.release('timer')
        result = self.resume('--apply')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('start ventoy-package-update.timer', (self.root/'actions').read_text())
        self.assertIn('fixture action --auto-update', self.resume('--auto-update').stdout)
        for name in ('uninstalling', 'offline', 'software-request'):
            path = self.state/name
            path.write_text('1')
            result = self.resume('--auto-update')
            self.assertEqual(result.returncode, 0)
            self.assertNotIn('fixture action', result.stdout)
            if name == 'uninstalling':
                path.unlink()
            else:
                path.write_text('0')

    def test_vendor_osc_mask_and_legacy_migration(self):
        profile = self.root/'profile.d'
        profile.mkdir()
        vendor = self.root/'vendor-profile/80-systemd-osc-context.sh'
        vendor.parent.mkdir()
        vendor.write_text('vendor')
        link = profile/vendor.name
        link.symlink_to(vendor)
        old = profile/'90-ventoy-osc-context.sh'
        old.write_text('fixture legacy')
        installer = self.here/'install.sh'
        installer.write_text(installer.read_text().replace(
            'c6527a48abdf68922eeb77902a0787a6ece9b603ab28d9e1b453322615055601',
            hashlib.sha256(old.read_bytes()).hexdigest()))
        self.release('osc')
        for _ in range(2):
            result = self.resume('--apply', '--offline')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(link.is_symlink() or old.exists())
            self.assertEqual(vendor.read_text(), 'vendor')
            self.assertEqual(os.readlink(self.root/'tmpfiles/20-systemd-osc-context.conf'), '/dev/null')
            self.assertEqual((self.root/'tmpfiles').stat().st_mode & 0o777, 0o755)
        link.write_text('local')
        old.write_text('custom')
        result = self.resume('--apply', '--offline')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(link.read_text(), 'local')
        self.assertEqual(old.read_text(), 'custom')
        # Also detect non-usrmerge /lib/tmpfiles.d vendor file when symlink is absent.
        (self.root/'tmpfiles/20-systemd-osc-context.conf').unlink()
        link.unlink()
        lib_vendor = self.root/'vendor-lib-tmpfiles/20-systemd-osc-context.conf'
        lib_vendor.parent.mkdir(parents=True, exist_ok=True)
        lib_vendor.write_text('L /etc/profile.d/80-systemd-osc-context.sh\n')
        result = self.resume('--apply', '--offline')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(os.readlink(self.root/'tmpfiles/20-systemd-osc-context.conf'), '/dev/null')

    def test_full_apply_replaces_installed_payload_and_service_retaining_passwords(self):
        for version in ('new', 'next'):
            self.release(version)
            result = self.resume('--apply', '--offline')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            current = self.root / 'opt/ventoy-manual/current'
            self.assertTrue(current.is_symlink())
            self.assertEqual((current / 'VERSION').read_text(), version + '\n')
            self.assertEqual((self.root / 'systemd/ventoy-manual-init.service').read_text(), 'fixture service ' + version + '\n')
            self.assertEqual((self.state / 'keep-passwords').read_text(), '1\n')
            self.assertEqual((self.state / 'applied-version').read_text(), version + '\n')
            self.assertTrue((self.root / 'profile.d/ventoy-setup-completion.sh').is_file())
            self.assertFalse((self.root / 'profile.d/90-ventoy-osc-context.sh').exists())
            self.assertFalse((self.root / 'tmpfiles/20-systemd-osc-context.conf').is_symlink())
            self.assertIn('disable ventoy-package-update.timer', (self.root/'actions').read_text())
            self.assertTrue((self.root / 'share/ventoy-setup/ventoy-setup-completion.bash').is_file())

    def interactive_apply(self, expected=0):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        with subprocess.Popen(['bash', str(self.here / 'install.sh'), '--apply', '--offline'],
                              env=self.env, stdin=slave, stdout=slave, stderr=slave) as process:
            os.close(slave)
            os.write(master, b'\n')  # Keep the existing hostname.
            output = b''
            while True:
                if not select.select([master], [], [], 10)[0]:
                    process.kill()
                    self.fail('Timed out waiting for fixture output: %r' % output)
                try:
                    output += os.read(master, 65536)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    break
            self.assertEqual(process.wait(timeout=10), expected, output)
        return output

    def test_full_apply_collects_password_before_configuration(self):
        output = self.interactive_apply()
        self.assertLess(output.index(b'New hostname'), output.index(b'FIXTURE_PASSWORD_PROMPT'), output)
        self.assertLess(output.index(b'FIXTURE_PASSWORD_PROMPT'), output.index(b'SETUP_STAGE:'), output)
        self.assertLess(output.index(b'FIXTURE_PASSWORD_APPLIED'), output.index(b'VERIFIED:'), output)
        self.assertNotIn(b'fixture-secret', output)
        self.assertFalse((self.state / 'root-password-pending').exists())

    def test_failed_explicit_password_requires_interactive_retry(self):
        self.env['FAIL_PASSWORD'] = '1'
        output = self.interactive_apply(expected=1)
        self.assertNotIn(b'VERIFIED:', output)
        self.assertIn('SSH and accounts', (self.state / 'status').read_text())
        self.assertTrue((self.state / 'root-password-pending').is_file())
        for mode in ('--resume', '--check', '--apply'):
            result = self.resume(mode)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn('Root password verification is pending', result.stdout)
        del self.env['FAIL_PASSWORD']
        self.interactive_apply()
        self.assertFalse((self.state / 'root-password-pending').exists())

    def test_first_interactive_keep_is_independent_of_new_user_defaults(self):
        (self.state / 'accounts-set').unlink()
        self.env['FIXTURE_ROOT_CHOICE'] = 'keep'
        # This fixture checks the two independent inputs received by manual-ssh.
        helper = self.here / 'manual-ssh.sh'
        helper.write_text('#!/bin/sh\n[ "$2" = 0 ] && [ -f "$MIGRATION_FIXTURE/state/root-password-custom" ]\n')
        self.release('first')
        output = self.interactive_apply()
        self.assertNotIn(b'FIXTURE_PASSWORD_APPLIED', output)
        self.assertEqual((self.state / 'keep-passwords').read_text(), '0\n')

    def test_legacy_configured_node_migrates_once_and_next_version_migrates(self):
        result = self.resume()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        actions = (self.root / 'actions').read_text()
        self.assertIn('manual-ssh.sh --apply 1', actions)
        self.assertIn('linux-update-policy.sh --apply', actions)
        self.assertTrue((self.root / 'sbin/safe-server-init').is_file())
        self.assertEqual((self.state / 'applied-version').read_text(), 'new\n')
        (self.root / 'actions').write_text('')
        self.assertEqual(self.resume().returncode, 0)
        self.assertNotIn('manual-ssh.sh --apply', (self.root / 'actions').read_text())
        self.release('next')
        self.assertEqual(self.resume().returncode, 0)
        self.assertIn('manual-ssh.sh --apply 1', (self.root / 'actions').read_text())
        self.assertEqual((self.state / 'applied-version').read_text(), 'next\n')

    def test_failed_software_survives_independent_system_check_and_resumes(self):
        client = self.here / 'software.py'
        client.write_text('import os, sys\nsys.exit(int(os.environ.get("FAIL_SOFTWARE", "0")))\n')
        self.release('new')
        self.env['FAIL_SOFTWARE'] = '1'
        (self.state / 'software-request').write_text('1\n')
        result = self.resume()
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        failed = (self.state / 'status').read_text()
        self.assertIn('failed stage=software', failed)
        self.assertTrue((self.state / 'system-check-status').read_text().startswith('verified '))
        result = self.resume('--check')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('SYSTEM_CHECK_VERIFIED:', result.stdout)
        self.assertEqual((self.state / 'status').read_text(), failed)
        # Repair a false-positive receipt produced by an old standalone check.
        (self.state / 'status').write_text('verified boot=legacy\n')
        self.assertEqual(self.resume('--check').returncode, 0)
        self.assertTrue((self.state / 'status').read_text().startswith('pending software'))
        self.assertEqual((self.state / 'software-request').read_text(), '1\n')
        self.env.pop('FAIL_SOFTWARE')
        self.assertEqual(self.resume().returncode, 0)
        self.assertTrue((self.state / 'status').read_text().startswith('verified '))
        self.assertEqual((self.state / 'software-request').read_text(), '0\n')

    def test_verified_runner_identity_advances_only_after_complete_application(self):
        def runner_bytes(version):
            self.release(version)
            return bundle(version, {p.name: p.read_text() for p in self.here.iterdir() if p.is_file()})
        self.env['UPGRADE_FIXTURE'] = str(self.root)
        runner = self.root / 'setup.run'
        old, new = runner_bytes('old'), runner_bytes('new')
        runner.write_bytes(old)
        runner.chmod(0o700)
        (self.root / 'center.run').write_bytes(new)
        def run(*args):
            return subprocess.run(['bash', str(runner), *args], env=self.env, capture_output=True, text=True, timeout=20)
        result = run('--apply', '--offline')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        status = self.state / 'status'
        old_receipt = status.read_text()
        self.assertIn('payload_sha256=' + (self.state / 'configuration-release').read_text().strip(), old_receipt)
        self.assertIn('runner_sha256=' + hashlib.sha256(old).hexdigest(), old_receipt)
        result = run('--update-setup')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(runner.read_bytes(), new)
        self.assertEqual(status.read_text(), old_receipt)
        self.assertNotEqual(run('--check').returncode, 0)
        self.assertEqual(status.read_text(), old_receipt)
        self.env['FAIL_POLICY'] = '--check'
        self.assertNotEqual(run('--apply', '--offline').returncode, 0)
        self.assertTrue(status.read_text().startswith('failed '))
        self.env.pop('FAIL_POLICY')
        # Model the service continuing after a boot. The .run is gone from
        # the execution path and only the verified, installed payload runs.
        result = subprocess.run(['bash', str(self.root / 'opt/ventoy-manual/current/install.sh'), '--resume'],
                                env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('runner_sha256=' + hashlib.sha256(new).hexdigest(), status.read_text())
        self.assertIn('payload_sha256=' + (self.state / 'configuration-release').read_text().strip(), status.read_text())
        self.assertEqual(self.resume('--apply', '--offline').returncode, 0)
        self.assertIn('runner_sha256=unknown', status.read_text())

    def remove_helper(self):
        result = subprocess.run(['bash', str(self.here / 'safe-server-init-file.sh'), '--remove', str(self.state),
                                 str(self.here / 'safe-server-init.sh'), str(self.root / 'sbin/safe-server-init')],
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_preexisting_commands_are_never_claimed(self):
        path = self.root / 'sbin/safe-server-init'
        external = self.root / 'operator-command'
        original = (self.here / 'safe-server-init.sh').read_bytes()
        external.write_bytes(b'#!/bin/sh\nexit 42\n')
        external.chmod(0o755)
        for kind in ('identical', 'custom', 'link'):
            with self.subTest(kind=kind):
                if kind == 'link':
                    path.symlink_to(external)
                else:
                    path.write_bytes(original if kind == 'identical' else external.read_bytes())
                    path.chmod(0o755)
                before = path.read_bytes()
                result = self.resume()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('PRESERVED_FILE:', result.stdout)
                self.assertFalse((self.state / 'safe-server-init.ownership').exists())
                self.remove_helper()
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(path.is_symlink(), kind == 'link')
                path.unlink()

    def test_operator_replacement_or_mode_change_releases_ownership(self):
        path = self.root / 'sbin/safe-server-init'
        for change in ('identical replacement', 'new permissions'):
            with self.subTest(change=change):
                self.assertEqual(self.resume().returncode, 0)
                if change == 'identical replacement':
                    replacement = path.with_name('operator-command')
                    replacement.write_bytes(path.read_bytes())
                    replacement.chmod(0o755)
                    replacement.replace(path)
                else:
                    path.chmod(0o700)
                before = path.stat()
                self.remove_helper()
                after = path.stat()
                self.assertEqual((after.st_ino, after.st_mode), (before.st_ino, before.st_mode))
                path.unlink()

    def test_managed_command_upgrade_removal_and_same_version_reinstall(self):
        path = self.root / 'sbin/safe-server-init'
        source = self.here / 'safe-server-init.sh'
        self.assertEqual(self.resume().returncode, 0)
        source.write_bytes(source.read_bytes() + b'# new release\n')
        self.release('next')
        self.assertEqual(self.resume().returncode, 0)
        self.assertEqual(path.read_bytes(), source.read_bytes())
        self.remove_helper()
        self.assertFalse(path.exists())
        self.assertNotEqual(self.resume('--check').returncode, 0)
        self.assertFalse((self.state / 'status').read_text().startswith('verified '))
        self.assertEqual(self.resume().returncode, 0)
        self.assertEqual(path.read_bytes(), source.read_bytes())
        self.assertTrue(os.access(path, os.X_OK))
        path.write_bytes(b'#!/bin/sh\n# operator modification\n')
        self.assertEqual(self.resume().returncode, 0)
        self.remove_helper()
        self.assertEqual(path.read_bytes(), b'#!/bin/sh\n# operator modification\n')

    def test_confirmed_uninstall_then_reinstall_same_runner(self):
        result = self.resume('--apply', '--offline')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        command = self.root / 'sbin/safe-server-init'
        shadow = self.root / 'uninstall-root'
        (shadow / 'root').mkdir(parents=True)
        mapping = {
            '/var/lib/ventoy-center/manual-init': str(self.state),
            '/usr/local/sbin/safe-server-init': str(command),
            '/opt/ventoy-manual': str(self.root / 'opt/ventoy-manual'),
            '/etc/systemd/system/': str(self.root / 'systemd') + '/',
        }
        source = (ASSETS / 'manual/uninstall.py').read_text()
        source = re.sub(r"""(['"])(/(?:etc|root|opt|usr|var|run)(?:/[^'"]*)?)\1""",
                        lambda m: repr(mapping.get(m[2], str(shadow) + m[2])), source)
        def run(args, echo=False):
            if args[0] == 'systemctl':
                return ''
            self.assertEqual(args, ['bash', str(self.here / 'safe-server-init-file.sh'), '--remove',
                                    str(self.state), str(self.here / 'safe-server-init.sh'), str(command)])
            subprocess.run(args, env=self.env, check=True, capture_output=True, timeout=10)
        software = SimpleNamespace(HERE=str(self.here), STATE=str(shadow / 'software'), ARCHIVES=str(shadow / 'archives'),
                                   target=lambda: {'os': 'rocky'}, installed=lambda family: {},
                                   read_state=lambda name, default: default, run=run)
        namespace = {'__name__': 'uninstall_fixture'}
        with patch.dict(sys.modules, {'software': software}):
            exec(compile(source, 'uninstall.py', 'exec'), namespace)
        data_in, data_out = io.StringIO('yes\nyes\n'), io.StringIO()
        with patch.object(sys, 'stdin', data_in), patch.object(sys, 'stdout', data_out), \
             patch.object(data_in, 'isatty', return_value=True), patch.object(data_out, 'isatty', return_value=True):
            for _ in range(2):
                namespace['uninstall'](SimpleNamespace(login_user=None, include_legacy_packages=False, runner=''))
                self.assertFalse((self.state / 'status').exists())
                self.assertFalse(command.exists())
                for suffix in ('timer', 'service'):
                    self.assertFalse((self.root / ('systemd/ventoy-package-update.'+suffix)).exists())
                for name in ('configured', 'applied-version', 'configuration-release', 'system-check-status'):
                    self.assertFalse((self.state / name).exists(), name)
                self.assertEqual((self.state / 'accounts-set').read_text(), 'user\n')
        result = self.resume('--apply', '--offline')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(command.is_file())
        self.assertTrue((self.state / 'status').read_text().startswith('verified '))

    def test_failed_apply_and_failed_verification_retry_migration(self):
        for stage in ('--apply', '--check'):
            self.env['FAIL_POLICY'] = stage
            result = self.resume()
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((self.state / 'configuration-release').exists())
            self.assertFalse((self.state / 'applied-version').exists())
        self.env.pop('FAIL_POLICY')
        self.assertEqual(self.resume().returncode, 0)
        self.assertEqual((self.root / 'actions').read_text().count('manual-ssh.sh --apply 1'), 3)

    def test_check_does_not_migrate_or_claim_new_version(self):
        result = self.resume('--check')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / 'configuration-release').exists())
        self.assertNotIn('--apply', (self.root / 'actions').read_text())

    def test_packaged_cli_receipt_requires_empty_dpkg_verify_and_matching_disk_cli(self):
        (self.root / 'os-release').write_text('ID=ubuntu\nVERSION_ID="22.04"\n')
        cli = self.root / 'usr/bin/ventoy-linux-setup'
        cli.parent.mkdir(parents=True, exist_ok=True)
        cli.write_bytes(b'#!/usr/bin/env bash\necho packaged-cli\n')
        cli_sha = hashlib.sha256(cli.read_bytes()).hexdigest()
        payload_sha = hashlib.sha256((self.here / 'SHA256SUMS').read_bytes()).hexdigest()
        receipt = self.root / 'setup-cli.sha256'
        fake_dpkg = self.bin / 'dpkg'

        # Case 1: dpkg --verify reports drift on stdout while exiting 0 -> must NOT write receipt.
        fake_dpkg.write_text('#!/bin/sh\necho "??5??????   /usr/bin/ventoy-linux-setup"\nexit 0\n')
        fake_dpkg.chmod(0o755)
        self.env['VENTOY_SETUP_PACKAGED'] = '1'
        self.env['VENTOY_SETUP_RUNNER_IDENTITY'] = payload_sha + ' ' + cli_sha
        result = self.resume('--apply', '--offline')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(receipt.exists(), 'Tampered dpkg --verify (exit 0 + non-empty stdout) must not bless setup-cli.sha256')

        # Case 2: dpkg --verify is clean, but runner identity does not match /usr/bin/ventoy-linux-setup on disk.
        fake_dpkg.write_text('#!/bin/sh\nexit 0\n')
        self.env['VENTOY_SETUP_RUNNER_IDENTITY'] = payload_sha + ' ' + ('a' * 64)
        result = self.resume('--apply', '--offline')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(receipt.exists(), 'Mismatched runner identity must not write setup-cli.sha256')

        # Case 3: dpkg --verify is clean AND runner identity matches /usr/bin/ventoy-linux-setup -> writes receipt.
        self.env['VENTOY_SETUP_RUNNER_IDENTITY'] = payload_sha + ' ' + cli_sha
        result = self.resume('--apply', '--offline')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(receipt.is_file())
        self.assertTrue(receipt.read_text().startswith(cli_sha + '  '))
        self.env.pop('VENTOY_SETUP_PACKAGED', None)
        self.env.pop('VENTOY_SETUP_RUNNER_IDENTITY', None)


if __name__ == '__main__':
    unittest.main()
