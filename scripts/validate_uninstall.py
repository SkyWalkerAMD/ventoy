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
            for spec in cmd[2:]:
                for key in list(self.packages):
                    if key == spec or key == spec + ':all':
                        self.packages.pop(key, None)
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
        osc = self.put('etc/tmpfiles.d/20-systemd-osc-context.conf')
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
        self.assertIn(['systemctl', 'disable', unit.name], self.log)

    def test_bad_driver_receipt(self):
        (self.state/'offline').touch()
        (self.state/'e610-installed').write_text('../untrusted\n')
        with self.assertRaisesRegex(RuntimeError, 'Invalid E610'):
            self.remove(self.args)
        self.assertEqual(self.log, [])

    def test_node_native_uninstall_purge_and_guard(self):
        (self.state/'configured').touch()
        self.packages = {'fyhocsys-node:amd64': '1.0.2-1', 'fyhoc:amd64': '1.2.0-1'}
        software.save_json({'fyhocsys-node:amd64': '1.0.2-1', 'fyhoc:amd64': '1.2.0-1'}, 'installed-by-setup.json')
        node_bin = self.put('usr/bin/fyhocsys-node')
        conn = self.put('etc/fyhocsys/node/connection.json')
        software.remember_files([str(conn)])
        service_active = [True]
        def fake_run(cmd, echo=False):
            self.log.append(cmd)
            if cmd == [str(node_bin), 'uninstall', '--help']:
                return 'usage: fyhocsys-node uninstall [--purge] [--dry-run] [--yes]\n'
            if cmd == [str(node_bin), 'uninstall', '--purge', '--yes']:
                service_active[0] = False
                self.packages.pop('fyhocsys-node:amd64', None)
                node_bin.unlink()
                conn.unlink()
                return 'fyhocsys node package, configured data and selected backups removed.\n'
            if cmd[:2] == ['dpkg', '--purge']:
                if 'fyhocsys-node:amd64' in cmd and service_active[0]:
                    raise RuntimeError('Stop this fyhocsys service before changing its package; data retained.')
                for spec in cmd[2:]:
                    self.packages.pop(spec, None)
            return ''
        with patch.object(software, 'run', fake_run), \
             patch.dict(sys.modules, {'fyhoc_unlock': SimpleNamespace(trusted_binary=lambda name: str(self.root/'usr/bin'/name))}):
            self.args.dry_run = True
            self.remove(self.args)
            self.assertIn('COMMAND: ' + str(node_bin) + ' uninstall --purge --yes', self.out.getvalue())
            self.assertTrue(service_active[0] and node_bin.exists())
            self.args.dry_run = False
            self.remove(self.args)
        self.assertFalse(service_active[0] or node_bin.exists() or conn.exists() or self.packages)
        self.assertIn([str(node_bin), 'uninstall', '--purge', '--yes'], self.log)
        self.assertNotIn(['dpkg', '--purge', 'fyhoc:amd64', 'fyhocsys-node:amd64'], self.log)
        self.assertIn(['dpkg', '--purge', 'fyhoc:amd64'], self.log)

    def test_node_legacy_stop_before_purge_and_edited_config_protection(self):
        (self.state/'configured').touch()
        self.packages = {'fyhocsys-node:amd64': '0.8.5-1', 'sckocstp-node:amd64': '1.0.2-1'}
        software.save_json(dict(self.packages), 'installed-by-setup.json')
        legacy_bin = self.put('usr/bin/fyhocsys-node')
        modern_bin = self.put('usr/bin/sckocstp-node')
        self.put('usr/lib/systemd/system/fyhocsys-node.service')
        self.put('usr/lib/systemd/system/sckocstp-node.service')
        legacy_conn = self.put('etc/fyhocsys/node/connection.json')
        edited_conn = self.put('etc/sckocstp/node/connection.json')
        software.remember_files([str(legacy_conn), str(edited_conn)])
        edited_conn.write_bytes(b'operator-edited')
        active = {'fyhocsys-node.service': True, 'sckocstp-node.service': True}
        def fake_run(cmd, echo=False):
            self.log.append(cmd)
            if cmd == [str(legacy_bin), 'uninstall', '--help']:
                raise RuntimeError('unknown command')
            if cmd == [str(modern_bin), 'uninstall', '--help']:
                return 'usage: sckocstp-node uninstall [--purge] [--dry-run] [--yes]\n'
            if cmd[:2] == ['systemctl', 'stop'] and cmd[2] in active:
                active[cmd[2]] = False
            if cmd[:2] == ['dpkg', '--purge']:
                for pkg in ('fyhocsys-node', 'sckocstp-node'):
                    if pkg + ':amd64' in cmd and active[pkg + '.service']:
                        raise RuntimeError('Stop this service before changing its package')
                self.packages.clear()
            return ''
        with patch.object(software, 'run', fake_run), \
             patch.dict(sys.modules, {'fyhoc_unlock': SimpleNamespace(trusted_binary=lambda name: str(self.root/'usr/bin'/name))}):
            self.remove(self.args)
        self.assertIn(['systemctl', 'stop', 'fyhocsys-node.service'], self.log)
        self.assertIn(['systemctl', 'stop', 'sckocstp-node.service'], self.log)
        self.assertNotIn([str(modern_bin), 'uninstall', '--purge', '--yes'], self.log)
        self.assertFalse(legacy_conn.exists())
        self.assertTrue(edited_conn.exists())

    def test_node_resume_unfinished_plan(self):
        # Resume must work even when the DEB/RPM package is already absent from
        # the package database after an interrupted native uninstall.
        (self.state/'configured').touch()
        self.packages = {}
        software.save_json({'fyhocsys-node:amd64': '1.0.2-1'}, 'installed-by-setup.json')
        plan = self.put('var/lib/fyhocsys-uninstall/node/plan.json', b'{"phase":"purging-data"}')
        resume_bin = self.put('var/lib/fyhocsys-uninstall/node/resume-bin')
        def fake_run(cmd, echo=False):
            self.log.append(cmd)
            if cmd == [str(resume_bin), 'uninstall', '--resume', '--yes']:
                plan.unlink()
            return ''
        with patch.object(software, 'run', fake_run), \
             patch.dict(self.u, {'trusted_file': lambda p: p}):
            self.remove(self.args)
        self.assertIn([str(resume_bin), 'uninstall', '--resume', '--yes'], self.log)
        self.assertFalse(plan.exists())

    def test_node_fallback_skips_absent_systemd_unit(self):
        (self.state/'configured').touch()
        self.packages = {'fyhocsys-node:amd64': '0.8.5-1'}
        software.save_json(dict(self.packages), 'installed-by-setup.json')
        def fake_run(cmd, echo=False):
            self.log.append(cmd)
            if cmd[:3] == ['systemctl', 'show', '-p']:
                return 'LoadState=not-found\n'
            if cmd[:2] == ['dpkg', '--purge']:
                self.packages.clear()
            return ''
        with patch.object(software, 'run', fake_run):
            self.remove(self.args)
        self.assertNotIn(['systemctl', 'stop', 'fyhocsys-node.service'], self.log)
        self.assertFalse(self.packages)

    def test_retained_node_preserves_connection(self):
        (self.state/'configured').touch()
        self.packages = {'fyhocsys-node:amd64': '1.0.2-1'}
        software.save_json({'fyhocsys-node:amd64': '1.0.1-1'}, 'installed-by-setup.json')
        conn = self.put('etc/fyhocsys/node/connection.json')
        software.remember_files([str(conn)])
        self.remove(self.args)
        self.assertTrue(conn.exists())
        self.assertIn('(node package retained)', self.out.getvalue())
        self.assertFalse(any(cmd[0] in ('systemctl', 'dpkg', 'rpm') or 'fyhocsys-node' in ' '.join(cmd) for cmd in self.log))

    def test_packaged_self_purge_runs_last_and_removes_current_symlink(self):
        (self.state/'configured').touch()
        (self.state/'e610-installed').write_text('6.8.0-1\n')
        self.packages = {'sckoc:amd64': '1.6.100-1', 'ventoy-linux-setup:all': '0.3.0~alpha.77-1'}
        software.save_json({'sckoc:amd64': '1.6.100-1'}, 'installed-by-setup.json')
        pkg_dir = self.root / 'usr/lib/ventoy-linux-setup'
        pkg_dir.mkdir(parents=True, exist_ok=True)
        opt_dir = self.root / 'opt/ventoy-manual'
        opt_dir.mkdir(parents=True, exist_ok=True)
        (opt_dir / 'current').symlink_to(pkg_dir)
        self.u['product_commands'] = lambda: [['/usr/bin/sckoc', 'mode', 'ro']] if 'sckoc:amd64' in self.packages else []
        with patch.dict(os.environ, {'VENTOY_SETUP_PACKAGED': '1'}):
            self.args.dry_run = True
            self.remove(self.args)
            self.assertIn('PURGE: ventoy-linux-setup:all', self.out.getvalue())
            self.assertIn('ventoy-linux-setup:all', self.packages)
            self.args.dry_run = False
            self.remove(self.args)
        self.assertFalse(self.packages)
        self.assertFalse((opt_dir / 'current').exists())
        self.assertFalse((self.state / 'uninstalling').exists())
        # Verify E610 rollback and safe-server-init removal ran BEFORE purging ventoy-linux-setup.
        rollback_idx = next(i for i, c in enumerate(self.log) if c[-1] == '--rollback')
        self_purge_idx = next(i for i, c in enumerate(self.log) if c == ['dpkg', '--purge', 'ventoy-linux-setup'])
        self.assertLess(rollback_idx, self_purge_idx)

    def test_packaged_sync_only_uninstall_purges_setup_package(self):
        self.packages = {'ventoy-linux-setup:all': '0.3.0~alpha.77-1'}
        with patch.dict(os.environ, {'VENTOY_SETUP_PACKAGED': '1'}):
            self.remove(self.args)
        self.assertFalse(self.packages)
        self.assertIn(['dpkg', '--purge', 'ventoy-linux-setup'], self.log)

    def test_packaged_preloaded_uninstall_cleans_markers_readmes_and_reports(self):
        self.packages = {'ventoy-linux-setup:all': '0.3.0~alpha.78-1'}
        marker = self.put('var/lib/ventoy-center/manual-setup-preloaded', b'PRELOADED_ONLY\nformat=deb\n')
        cli_sum = self.put('var/lib/ventoy-center/setup-cli.sha256', b'a'*64 + b'  /usr/bin/ventoy-linux-setup\n')
        doc = self.put('root/README-ventoy-setup.txt', b'setup readme\n')
        doc_sha = hashlib.sha256(doc.read_bytes()).hexdigest()
        doc_receipt = self.put('var/lib/ventoy-center/README-ventoy-setup.txt.sha256',
                               (doc_sha + '  README-ventoy-setup.txt\n').encode())
        with patch.dict(os.environ, {'VENTOY_SETUP_PACKAGED': '1'}):
            self.remove(self.args)
        self.assertIn('Scope: preloaded setup package', self.out.getvalue())
        self.assertFalse(self.packages)
        self.assertFalse(marker.exists() or cli_sum.exists() or doc.exists() or doc_receipt.exists())
        self.assertIn(['dpkg', '--purge', 'ventoy-linux-setup'], self.log)


if __name__ == '__main__':
    unittest.main()
