"""Test real updater with an isolated transport: no network or system changes."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

if sys.platform != 'linux':
    print('SKIP: Linux runner replacement tests')
    sys.exit(0)

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'internal/center/assets/manual/setup-release.py'


class SetupRelease(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='vc-setup-release-');self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();self.target=self.root/'setup.run'
        self.target.write_bytes(b'old runner');self.target.chmod(0o700)
        (self.root/'VERSION').write_text('0.3.0-alpha.48')
        (self.root/'software-client.json').write_text('{"enabled":true}')
        self.data=b'new runner, never executed'
        self.manifest=dict(version='0.3.0-alpha.49',sha256=hashlib.sha256(self.data).hexdigest(),bytes=len(self.data))
        self.calls=[];self.before_download=lambda:None
        test=self
        class Client:
            def __init__(self,config):pass
            def get(self,endpoint,params):
                test.calls.append(endpoint)
                if endpoint=='setup-release':return io.BytesIO(json.dumps(test.manifest).encode())
                test.before_download();return io.BytesIO(test.data)
        fake=types.ModuleType('software');fake.Client=Client;fake.HERE=str(self.root)
        fake.DownloadProgress=mock.Mock()
        patch=mock.patch.dict(sys.modules,{'software':fake});patch.start();self.addCleanup(patch.stop)
        spec=importlib.util.spec_from_file_location('setup_release_test',SOURCE)
        self.mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.mod)
        # CI may run as an unprivileged account. Model root ownership only for
        # these fixture files; all real writes stay under this temporary root.
        original_stat=os.stat
        def owned(path,*args,**kwargs):
            st=original_stat(path,*args,**kwargs)
            if str(path).startswith(str(self.root)):
                values=list(st);values[4]=0;return os.stat_result(values)
            return st
        patch=mock.patch.object(self.mod.os,'stat',side_effect=owned);patch.start();self.addCleanup(patch.stop)
        original_lstat=os.lstat
        def lowned(path,*args,**kwargs):
            st=original_lstat(path,*args,**kwargs)
            if str(path).startswith(str(self.root)):
                values=list(st);values[4]=0;return os.stat_result(values)
            return st
        patch=mock.patch.object(self.mod.os,'lstat',side_effect=lowned);patch.start();self.addCleanup(patch.stop)

    def test_check_does_not_download_or_change_file(self):
        self.mod.execute('--check-version',str(self.target))
        self.assertEqual(self.calls,['setup-release']);self.assertEqual(self.target.read_bytes(),b'old runner')

    def test_verified_update_backup_and_idempotent_repeat(self):
        self.mod.execute('--update-setup',str(self.target))
        self.assertEqual(self.target.read_bytes(),self.data)
        backups=list(self.root.glob('setup.run.previous-*'));self.assertEqual(len(backups),1)
        self.assertEqual(backups[0].read_bytes(),b'old runner')
        self.assertEqual(self.target.stat().st_mode&0o777,0o700)
        self.mod.execute('--update-setup',str(self.target));self.assertEqual(len(list(self.root.glob('setup.run.previous-*'))),1)

    def test_current_transferred_runner_repairs_mode_and_stale_checksum(self):
        self.target.write_bytes(self.data);self.target.chmod(0o600)
        sidecar=Path(str(self.target)+'.sha256');sidecar.write_text('stale\n');sidecar.chmod(0o600)
        self.mod.execute('--update-setup',str(self.target))
        self.assertEqual(self.calls,['setup-release'])
        self.assertEqual(self.target.stat().st_mode&0o777,0o700)
        self.assertEqual(sidecar.read_text(),self.manifest['sha256']+'  setup.run\n')

    def test_sidecar_symlink_does_not_overwrite_other_files(self):
        other=self.root/'unrelated';other.write_bytes(b'preserve')
        Path(str(self.target)+'.sha256').symlink_to(other)
        with self.assertRaisesRegex(RuntimeError,'sidecar'):self.mod.execute('--update-setup',str(self.target))
        self.assertEqual(other.read_bytes(),b'preserve')
        self.assertEqual(self.target.read_bytes(),b'old runner')

    def test_bad_checksum_preserves_original(self):
        self.manifest['sha256']='a'*64
        with self.assertRaisesRegex(RuntimeError,'checksum'):self.mod.execute('--update-setup',str(self.target))
        self.assertEqual(self.target.read_bytes(),b'old runner');self.assertFalse(list(self.root.glob('.ventoy-setup-*')))

    def test_changed_target_is_not_overwritten(self):
        self.before_download=lambda:self.target.write_bytes(b'changed by operator')
        with self.assertRaisesRegex(RuntimeError,'changed'):self.mod.execute('--update-setup',str(self.target))
        self.assertEqual(self.target.read_bytes(),b'changed by operator')

    @unittest.skipIf(sys.platform=='win32','symlink permission varies on Windows')
    def test_symlink_and_writable_runner_rejected(self):
        link=self.root/'alias';link.symlink_to(self.target)
        with self.assertRaisesRegex(RuntimeError,'symlink'):self.mod.execute('--update-setup',str(link))
        self.target.chmod(0o666)
        with self.assertRaisesRegex(RuntimeError,'root-owned'):self.mod.execute('--update-setup',str(self.target))

    def test_disabled_center_and_unknown_action(self):
        (self.root/'software-client.json').write_text('{"enabled":false}')
        with self.assertRaisesRegex(RuntimeError,'not configured'):self.mod.execute('--update-setup',str(self.target))
        with self.assertRaisesRegex(ValueError,'Unknown'):self.mod.execute('--anything',str(self.target))

    def test_package_check_sync_and_update(self):
        import re as _re
        pkg_bytes = b'fake deb payload bytes'
        pkg_sha = hashlib.sha256(pkg_bytes).hexdigest()
        pkg_name = 'ventoy-linux-setup_0.3.0~alpha.77-1_all.deb'
        # Alpha.79+ /software/v1/setup-release omits retired top-level .run sha256/bytes.
        self.manifest = {
            'version': '0.3.0-alpha.79',
            'packages': {
                'deb': dict(filename=pkg_name, version='0.3.0~alpha.77-1', sha256=pkg_sha, bytes=len(pkg_bytes)),
                'rpm': dict(filename='ventoy-linux-setup-0.3.0~alpha.77-1.noarch.rpm', version='0:0.3.0~alpha.77-1', sha256=pkg_sha, bytes=len(pkg_bytes)),
            },
        }
        self.data = pkg_bytes
        tools_dir = self.root / 'ventoy-tools'
        state_dir = self.root / 'sw-state'
        state_dir.mkdir()
        sw = sys.modules['software']
        installed_state = {'ventoy-linux-setup:all': '0.3.0~alpha.76-1'}
        commands = []
        sw.ARCHIVES = str(tools_dir)
        sw.STAGING = str(self.root)
        sw.STATE = str(state_dir)
        sw.FILENAME = _re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._+~-]{0,240}\.(deb|rpm)\Z')
        sw.target = lambda: dict(os='ubuntu', version='22.04', arch='amd64')
        sw.installed = lambda family: dict(installed_state)
        sw.current_version = lambda cur, pkg, fam: cur.get(pkg['name'] + ':' + pkg['arch'])
        sw.compare_versions = lambda a, b, fam: (0 if a == b else (-1 if a < b else 1))
        sw.metadata = lambda path, fam, arch: dict(name='ventoy-linux-setup', version='0.3.0~alpha.77-1', arch='all', target_arch=arch, file=path)
        center_state = self.root / 'center-state'
        center_state.mkdir()
        fake_cli = self.root / 'ventoy-linux-setup'
        fake_cli.write_bytes(b'#!/usr/bin/env bash\necho old-cli\n')
        new_cli_bytes = b'#!/usr/bin/env bash\necho new-cli-alpha78\n'
        new_cli_sha = hashlib.sha256(new_cli_bytes).hexdigest()
        marker = center_state / 'manual-setup-preloaded'
        marker.write_text('PRELOADED_ONLY\nformat=deb\ncli_sha256=' + ('0' * 64) + '\nrun=sudo ventoy-linux-setup\n')
        self.mod.CENTER_STATE = str(center_state)
        self.mod.CLI_BINARY = str(fake_cli)
        observed_umasks = []
        def fake_run(cmd, echo=False):
            commands.append(cmd)
            cur_mask = os.umask(0o022)
            os.umask(cur_mask)
            observed_umasks.append(cur_mask)
            if cmd[:2] == ['dpkg', '-i']:
                installed_state['ventoy-linux-setup:all'] = '0.3.0~alpha.77-1'
                fake_cli.write_bytes(new_cli_bytes)
            return ''
        sw.run = fake_run
        sw.archive_directory = lambda: tools_dir.mkdir(exist_ok=True)
        sw.read_state = lambda name, default: json.loads((state_dir/name).read_text()) if (state_dir/name).exists() else default
        sw.save_json = lambda data, name: (state_dir/name).write_text(json.dumps(data))
        sw.archive_record = lambda item, dest: item
        sw.owns_archive = lambda item, dest: item.get('managed') is True
        sw.archive_matches = lambda item: (tools_dir/item['path']).exists() and hashlib.sha256((tools_dir/item['path']).read_bytes()).hexdigest() == item['sha256']
        sw.archive_identity = lambda p: [1, 2]
        sw.atomic_replace = os.replace
        sw.sync_directory = lambda d: None
        # Check version only hits setup-release
        self.mod.execute('--check-version-package')
        self.assertEqual(self.calls, ['setup-release'])
        self.assertEqual(commands, [])
        # Sync package downloads into tools_dir and records in archive-state.json without installing
        self.mod.execute('--sync-package')
        self.assertEqual((tools_dir/pkg_name).read_bytes(), pkg_bytes)
        self.assertIn(pkg_name, json.loads((state_dir/'archive-state.json').read_text()))
        self.assertEqual(commands, [])
        # Update package under caller umask 077 must run dpkg with umask 022 and refresh CLI checksum receipts
        prev_mask = os.umask(0o077)
        try:
            self.mod.execute('--update-package')
        finally:
            os.umask(prev_mask)
        self.assertTrue(any(c[:2] == ['dpkg', '--no-act'] for c in commands))
        self.assertTrue(any(c[:2] == ['dpkg', '-i'] for c in commands))
        self.assertEqual(observed_umasks, [0o022, 0o022])
        cli_sum = center_state / 'setup-cli.sha256'
        self.assertEqual(cli_sum.read_text(), new_cli_sha + '  /usr/bin/ventoy-linux-setup\n')
        self.assertEqual(cli_sum.stat().st_mode & 0o777, 0o600)
        self.assertIn('cli_sha256=' + new_cli_sha, marker.read_text().splitlines())
        # Repeat update is a no-op because installed version is current
        commands.clear()
        self.mod.execute('--update-package')
        self.assertEqual(commands, [])


if __name__=='__main__':unittest.main()
