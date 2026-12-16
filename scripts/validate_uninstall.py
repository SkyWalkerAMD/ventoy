"""Exercise the actual removal plan in a disposable filesystem, never on the host."""
import hashlib
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import redirect_stdout

BASE = Path(__file__).resolve().parents[1] / 'internal/center/assets/manual'
sys.path.insert(0, str(BASE))
import software


class Removal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'var/lib/ventoy-center/manual-init'
        self.state.mkdir(parents=True)
        self.sw = self.root / 'var/lib/ventoy-center/software'
        self.sw.mkdir()
        self.log = []
        self.packages = {}
        self.args = SimpleNamespace(login_user=None, runner='', include_legacy_packages=False, dry_run=False)
        self.tty = io.StringIO('yes\n' * 5)
        self.out = io.StringIO()
        for ctx in (redirect_stdout(self.out), patch.object(sys, 'stdin', self.tty),
                    patch.object(self.tty, 'isatty', return_value=True),
                    patch.object(self.out, 'isatty', return_value=True),
                    patch.object(software, 'target', return_value={'os': 'ubuntu'}),
                    patch.multiple(software, STATE=str(self.sw), ARCHIVES=str(self.root/'tools'),
                                   HERE=str(self.root/'source'),
                                   installed=lambda family: dict(self.packages), run=self.run_command)):
            ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)
        source = (BASE/'uninstall.py').read_text()
        source = re.sub(r"""(['"])(/(?:etc|var|run|usr|root|opt)(?:/[^'"]*)?)\1""",
                        lambda m: repr(str(self.root / m[2][1:]) + (os.sep if m[2].endswith('/') else '')), source)
        self.u = {'__name__': 'fixture'}
        with patch.dict(sys.modules, {'fcntl': SimpleNamespace()}):
            exec(compile(source, 'isolated-uninstall.py', 'exec'), self.u)
        self.remove = self.u['uninstall']

    def run_command(self, cmd, echo=False):
        self.log.append(cmd)
        if cmd[:2] == ['dpkg', '--purge']:
            self.packages.clear()
        return ''

    def put(self, rel, data=b'fixture'):
        path = self.root/rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_sync_only(self):
        tool = self.put('tools/helper')
        item = dict(path='helper', size=7, sha256=hashlib.sha256(b'fixture').hexdigest(),
                    managed=True, file_id=software.archive_identity(str(tool)))
        software.save_json({'helper': item}, 'archive-state.json')
        mine = self.put('tools/manual')
        key = self.put('etc/ventoy-center/fyhoc-unlock.key')
        self.args.dry_run = True
        self.remove(self.args)
        self.assertTrue(tool.exists())
        self.args.dry_run = False
        self.remove(self.args)
        self.assertFalse(tool.exists())
        self.assertTrue(mine.exists() and key.exists())
        self.assertEqual(self.log, [])

    def test_payload_and_policy(self):
        (self.state/'configured').touch()
        (self.state/'accounts-set').touch()
        backup = self.put('var/lib/ventoy-center/manual-init/ssh-backup.xyz/sshd_config')
        net = self.put('var/lib/ventoy-center/manual-init/network/secondary')
        manifest = (hashlib.sha256(b'fixture').hexdigest() + '  install.sh\n' +
                    hashlib.sha256(b'fixture').hexdigest() + '  sub/changed\n').encode()
        folder = 'opt/ventoy-manual/' + hashlib.sha256(manifest).hexdigest()[:16]
        self.put(folder+'/SHA256SUMS', manifest)
        managed = self.put(folder+'/install.sh')
        changed = self.put(folder+'/sub/changed', b'custom')
        mine = self.put(folder+'/local')
        unit = self.put('etc/systemd/system/ventoy-manual-init.service', b'custom')
        self.put('source/ventoy-manual-init.service')
        hosts = self.put('etc/hosts')
        hostname = self.put('etc/hostname')
        cloud = self.put('etc/cloud/cloud.cfg.d/99-ventoy-manual-hostname.cfg', b'preserve_hostname: true\n')
        report = self.put('var/lib/ventoy-center/installation-report.txt')
        support = self.put('usr/local/lib/ventoy-install-support/support-report.sh')
        self.put('source/support-report.sh')
        self.remove(self.args)
        self.remove(self.args)
        for path in (mine, changed, unit, backup, net, hosts, hostname, self.state/'accounts-set'):
            self.assertTrue(path.exists(), path)
        for path in (managed, cloud, report, support, self.state/'configured'):
            self.assertFalse(path.exists(), path)
        self.assertFalse(any(cmd[0] == 'systemctl' for cmd in self.log))

    def test_products_failure_retry(self):
        (self.state/'offline').touch()
        (self.state/'e610-installed').write_text('6.8.0-1\n')
        self.packages = {p+':amd64': '1' for p in
                         ('sckoc', 'sckoc-pub', 'sckoc-fyh', 'sckoct', 'sckoct-pub', 'sckoct-fyh')}
        commands = [[n, 'mode', 'ro'] for n in self.u['MONITORS']] + [
            [n, 'uninstall', '--purge'] for n in self.u['TUNERS']]
        self.u['product_commands'] = lambda: commands if self.packages else []
        def fail(cmd, echo=False):
            if cmd[:2] == ['dpkg', '--purge']:
                raise RuntimeError('fixture failure')
            return self.run_command(cmd)
        with patch.object(software, 'run', fail), self.assertRaisesRegex(RuntimeError, 'fixture failure'):
            self.remove(self.args)
        self.assertTrue((self.state/'offline').exists())
        self.assertTrue((self.state/'uninstalling').exists())
        self.assertEqual(self.log[1:7], commands)
        self.log.clear()
        self.remove(self.args)
        self.assertFalse((self.state/'uninstalling').exists())
        self.assertTrue(any(c[-1] == '--rollback' for c in self.log))
        self.assertFalse(self.packages)

    def test_keep_osc_remove_completions(self):
        (self.state/'configured').touch()
        osc = self.put('etc/profile.d/90-ventoy-osc-context.sh')
        hooks = [self.put('etc/profile.d/ventoy-setup-completion.sh'),
                 self.put('usr/share/ventoy-setup/ventoy-setup-completion.bash')]
        for path in [osc] + hooks:
            self.put('source/'+path.name)
        self.args.dry_run = True
        self.remove(self.args)
        self.assertIn('PRESERVED_FILE: '+str(osc), self.out.getvalue())
        self.assertTrue(all(p.exists() for p in hooks))
        self.args.dry_run = False
        self.remove(self.args)
        self.assertEqual(osc.read_bytes(), b'fixture')
        self.assertFalse(any(p.exists() for p in hooks))

    def test_canceled(self):
        (self.state/'configured').touch()
        self.tty.seek(0, 2)
        self.remove(self.args)
        self.assertTrue((self.state/'configured').exists())
        self.assertEqual(self.log, [])

    def test_real_product_plan_and_dry_run(self):
        (self.state/'configured').touch()
        for name in ('sckoc', 'sckocp', 'fyhoc', 'sckoct', 'sckoctp', 'fyhoct'):
            self.put('usr/bin/'+name)
        self.args.dry_run = True
        with patch.dict(sys.modules, {'fyhoc_unlock': SimpleNamespace(trusted_binary=lambda name: name)}):
            self.remove(self.args)
        text = self.out.getvalue()
        for name in ('sckoc', 'sckocp', 'fyhoc'):
            self.assertIn('COMMAND: '+name+' mode ro', text)
        for name in ('sckoct', 'sckoctp', 'fyhoct'):
            self.assertIn('COMMAND: '+name+' uninstall --purge', text)
        self.assertFalse((self.state/'uninstalling').exists())
        self.assertEqual(self.log, [])

    def test_dependency_ownership(self):
        before = {'existing:amd64': '1'}
        after = dict(before, **{'app:amd64': '1', 'libnew:amd64': '1', 'other:amd64': '1',
                                'openssh-client:amd64': '1'})
        def install(*args, **kwargs):
            kwargs['dependency_names'].update(['app', 'libnew', 'openssh-client'])
        with patch.object(software, 'installed', side_effect=[before, after]), \
             patch.object(software, 'transaction', side_effect=install):
            software.tracked_transaction([dict(name='app', arch='amd64')], 'deb', str(self.root))
        self.assertEqual(software.read_state('setup-dependencies.json', {}), {'libnew:amd64': '1'})
        self.packages = after
        self.args.dry_run = True
        self.remove(self.args)
        self.assertIn('PURGE: libnew:amd64', self.out.getvalue())
        self.assertNotIn('PURGE: existing', self.out.getvalue())
        self.assertNotIn('PURGE: openssh', self.out.getvalue())

    def test_service_and_node_receipts(self):
        (self.state/'configured').touch()
        unit = self.put('etc/systemd/system/ventoy-manual-init.service')
        self.put('source/ventoy-manual-init.service')
        node = self.put('etc/fyhocsys/node/connection.json')
        edited = self.put('etc/sckocstp/node/connection.json')
        software.remember_files([str(node), str(edited)])
        edited.write_bytes(b'operator')
        self.remove(self.args)
        self.assertFalse(node.exists() or unit.exists())
        self.assertTrue(edited.exists())
        self.assertIn(['systemctl', 'disable', '--now', unit.name], self.log)

    def test_bad_driver_receipt(self):
        (self.state/'offline').touch()
        (self.state/'e610-installed').write_text('../untrusted\n')
        with self.assertRaisesRegex(RuntimeError, 'Invalid E610'):
            self.remove(self.args)
        self.assertEqual(self.log, [])


if __name__ == '__main__':
    unittest.main()
