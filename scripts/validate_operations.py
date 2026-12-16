"""Exercise lifecycle failure/rollback and retention in disposable directories."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

if sys.platform != 'linux':
    print('SKIP: Linux deployment lifecycle tests')
    sys.exit(0)
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'deploy'))
import release
import maintenance


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='vc-release-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.iv=self.root/'iventoy';self.data=self.root/'data';self.base=self.root/'releases'
        for p in [self.iv/'iso',self.iv/'data',self.iv/'user/scripts/menu',self.data,self.root/'tools']:
            p.mkdir(parents=True)
        self.native_config=self.iv/'data/config.dat';self.native_config.write_bytes(b'valid native settings and bindings');self.native_config.chmod(0o600)
        self.binary=self.root/'ventoy-center';self.binary.write_bytes(b'old binary')
        (self.root/'admin').write_text('fixture-only')
        self.setup=self.root/'tools/ventoy-linux-setup.run';self.setup.write_bytes(b'old setup')
        self.script=self.iv/'user/scripts/menu/user-data';self.script.write_bytes(b'old script')
        (self.iv/'iso/test.iso').write_bytes(b'fake ISO')
        os.utime(self.iv/'iso/test.iso', ns=(1700000000123456700, 1700000000123456700))
        self.cfg=self.root/'config.json'
        self.cfg.write_text(json.dumps(dict(iventoy_root=str(self.iv),data_dir=str(self.data),admin_token_file=str(self.root/'admin'),software_dir=str(self.root/'tools'))))
        self.entry=dict(id='entry',iso='test.iso',profile='ubuntu-22.04',enabled=True,preparation=dict(root=str(self.iv),iso_path='iso/test.iso',script_path='user/scripts/menu/user-data',files={'user-data':release.digest(self.script)}))
        self.entry['preparation'].update(source_size=8, source_modified='2023-11-14T22:13:20.1234567Z')
        release.save(self.data/'state.json',dict(jobs=[],pxe_entries=[self.entry]))
        self.r=release.Release(SimpleNamespace(config=str(self.cfg),binary=str(self.binary),releases=str(self.base),name='alpha49',apply=True))
        self.r.dir.mkdir();(self.r.dir/'.release-owned').write_text('owned')
        for name,body in [('ventoy-center',b'new binary'),('ventoy-linux-setup.run',b'new setup'),('stage/iventoy/user/scripts/menu/user-data',b'new script')]:
            p=self.r.dir/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(body)
        (self.r.dir/'stage/iventoy/iso').mkdir(parents=True)
        os.link(self.iv/'iso/test.iso',self.r.dir/'stage/iventoy/iso/test.iso')
        entry=json.loads(json.dumps(self.entry));entry['preparation']['files']['user-data']=release.digest(self.r.dir/'stage/iventoy/user/scripts/menu/user-data')
        entry['preparation']['release']='new'
        self.manifest=dict(schema=1,name='alpha49',version='new',previous_version='old',source_commit='fixture',entry_count=1,config_sha256=release.digest(self.cfg),entries=[entry],files={n:release.digest(self.r.dir/n) for n in ['ventoy-center','ventoy-linux-setup.run','stage/iventoy/user/scripts/menu/user-data']})
        release.save(self.r.dir/'manifest.json',self.manifest)
        self.calls=[]
        self.patch=mock.patch.object(release.subprocess,'run',side_effect=lambda args,**kwargs:self.calls.append(args))
        self.patch.start();self.addCleanup(self.patch.stop)
        self.check=mock.patch.object(release.subprocess,'check_output',return_value='')
        self.check.start();self.addCleanup(self.check.stop)
        version = mock.patch.object(self.r, 'running_version', return_value='old')
        version.start(); self.addCleanup(version.stop)
        self.health=mock.patch.object(self.r,'healthy');self.health.start();self.addCleanup(self.health.stop)
        self.audit=mock.patch.object(self.r,'audit_published');self.audit.start();self.addCleanup(self.audit.stop)
        self.network=mock.patch.object(self.r,'network_snapshot',return_value={'status':'running','start':{'ip':'192.168.1.2'}});self.network.start();self.addCleanup(self.network.stop)
        self.restore_net=mock.patch.object(self.r,'restore_network');self.restore_net.start();self.addCleanup(self.restore_net.stop)
        self.native_view=mock.patch.object(self.r,'native_view',return_value={'config':{'dhcp_mode':4,'sb_level':0},'images':{'test.iso':{'auto_scripts':[str(self.script)]}}});self.native_view.start();self.addCleanup(self.native_view.stop)

    def test_expired_ready_jobs_do_not_block_idle_tools(self):
        for state, expires, active in [
            ('ready', '2001-01-01T01:00:00.000000001+01:00', False),
            ('expired', None, False), ('ready', '2099-01-01T00:00:00Z', True),
            ('installing', '2001-01-01T00:00:00Z', True),
            ('enrolling', '2001-01-01T00:00:00Z', True),
            ('draft', None, True), ('ready', 'invalid', True), ('ready', None, True),
        ]:
            with self.subTest(state=state, expires=expires):
                release.save(self.r.state, {'jobs': [{'id': 'fixture', 'state': state, 'expires': expires}]})
                for idle in (self.r.idle, lambda: maintenance.idle(self.r.cfg)):
                    if active:
                        with self.assertRaisesRegex(RuntimeError, 'Active'):
                            idle()
                    else:
                        idle()

    def test_low_space_leaves_services_running(self):
        with mock.patch.object(release.shutil, 'disk_usage', return_value=SimpleNamespace(free=1)):
            with self.assertRaisesRegex(RuntimeError, 'available'):
                self.r.activate()
        self.assertFalse((self.r.dir/'backup').exists())
        self.assertFalse(any(call[:2] == ['systemctl', 'stop'] for call in self.calls))

    def test_reject_changed_iso_before_stopping(self):
        iso = self.iv/'iso/test.iso'
        self.r.verify()
        os.utime(iso, ns=(1700000000123456800, 1700000000123456800))
        with self.assertRaisesRegex(ValueError, 'ISO changed'):
            self.r.activate()
        iso.unlink()
        iso.write_bytes(b'fake ISO')
        os.utime(iso, ns=(1700000000123456700, 1700000000123456700))
        with self.assertRaisesRegex(ValueError, 'ISO changed'):
            self.r.activate()
        self.assertFalse(any('stop' in c for c in self.calls))
        self.assertEqual(release.rfc3339_ns('2023-11-14T23:13:20.1234567+01:00'),
                         1700000000123456700)

    def test_replace_recovers_after_write_sync_and_rename_failures(self):
        target = self.root/'payload'
        target.write_bytes(b'old')
        target.with_name('payload.release-next').write_bytes(b'old abandoned temporary')
        for failure in ('fsync', 'replace'):
            with mock.patch.object(release.os, failure, side_effect=OSError('injected')):
                with self.assertRaisesRegex(OSError, 'injected'):
                    release.replace(target, b'new')
            self.assertEqual(target.read_bytes(), b'old')
            self.assertEqual(list(self.root.glob('.payload.release-*')), [])
        with mock.patch.object(release.os, 'fsync', side_effect=[None, OSError('directory sync')]):
            with self.assertRaisesRegex(OSError, 'directory sync'):
                release.replace(target, b'new')
        self.assertEqual(target.read_bytes(), b'new')
        release.replace(target, b'old')
        self.assertEqual(target.read_bytes(), b'old')

    def test_stale_predecessor_and_other_unfinished_release_block_before_stop(self):
        baseline = self.r.baseline()
        self.r.running_version.return_value = 'other'
        with self.assertRaisesRegex(ValueError, 'predecessor'):
            self.r.activate()  # Previously staged schema-1 candidate with version only.
        self.r.running_version.return_value = 'old'
        self.manifest['baseline'] = baseline
        release.save(self.r.dir/'manifest.json', self.manifest)
        self.binary.write_bytes(b'other build, same version')
        with self.assertRaisesRegex(ValueError, 'predecessor'):
            self.r.activate()
        self.binary.write_bytes(b'old binary')
        other = self.base/'another-release'
        other.mkdir()
        (other/'.release-owned').touch()
        release.save(other/'transaction.json', {'state': 'activating'})
        with self.assertRaisesRegex(ValueError, 'unfinished release'):
            self.r.activate()
        self.assertFalse(any('stop' in c for c in self.calls))

    def test_state_change_at_stop_restarts_without_overwriting_entries(self):
        def service(args, **kwargs):
            self.calls.append(args)
            if args[:2] == ['systemctl', 'stop']:
                state = release.read(self.r.state)
                state['pxe_entries'].append(dict(self.entry, id='newly-added'))
                release.save(self.r.state, state)
        release.subprocess.run.side_effect = service
        with self.assertRaisesRegex(ValueError, 'State changed during stop'):
            self.r.activate()
        self.assertEqual(self.binary.read_bytes(), b'old binary')
        self.assertEqual(len(release.read(self.r.state)['pxe_entries']), 2)
        self.assertIn(['systemctl', 'start', 'ventoy-center.service', 'iventoy.service'], self.calls)
        self.r.restore_network.assert_called_once()
        self.assertEqual(release.read(self.r.dir/'transaction.json')['state'], 'rolled-back')

    def test_changed_entry_id_invalidates_stage_and_legacy_empty_state_is_supported(self):
        for entries in ([dict(self.entry, id='edited')], []):
            release.save(self.r.state, dict(jobs=[], pxe_entries=entries))
            with self.assertRaisesRegex(ValueError, 'entry inventory changed'):
                self.r.verify()
        release.save(self.r.state, dict(jobs=[]))
        self.manifest.update(entries=[], entry_count=0)
        del self.manifest['files']['stage/iventoy/user/scripts/menu/user-data']
        release.save(self.r.dir/'manifest.json', self.manifest)
        self.r.activate()
        self.r.rollback()
        self.assertEqual(release.read(self.r.state).get('pxe_entries', []), [])

    def test_interrupted_between_replacements_can_resume_from_original_backup(self):
        original_replace = release.replace
        def power_cut(path, *args, **kwargs):
            original_replace(path, *args, **kwargs)
            if path == self.binary:
                raise KeyboardInterrupt()
        with mock.patch.object(release, 'replace', side_effect=power_cut):
            with self.assertRaises(KeyboardInterrupt):
                self.r.activate()
        self.assertEqual(release.read(self.r.dir/'transaction.json')['phase'], 'replacing')
        self.assertEqual(self.binary.read_bytes(), b'new binary')
        self.assertEqual(self.setup.read_bytes(), b'old setup')
        self.r.rollback()
        self.assertEqual(self.binary.read_bytes(), b'old binary')
        self.assertEqual(release.read(self.r.dir/'transaction.json')['state'], 'rolled-back')

    def test_client_arriving_during_native_validation_defers_rollback(self):
        def late_failure():
            state = release.read(self.r.state)
            state['jobs'] = [dict(id='arrived', state='installing')]
            release.save(self.r.state, state)
            raise RuntimeError('native validation failed')
        self.r.audit_native = mock.Mock(side_effect=late_failure)
        with self.assertRaisesRegex(RuntimeError, 'Active tasks'):
            self.r.activate()
        self.assertEqual(sum(c[:2] == ['systemctl', 'stop'] for c in self.calls), 1)
        self.assertEqual(self.binary.read_bytes(), b'new binary')
        self.assertEqual(release.read(self.r.dir/'transaction.json')['state'], 'activating')
        state = release.read(self.r.state)
        state['jobs'][0]['state'] = 'installed'
        release.save(self.r.state, state)
        self.r.audit_native.side_effect = None
        self.r.rollback()
        self.assertEqual(self.binary.read_bytes(), b'old binary')
        self.assertEqual(release.read(self.r.state)['jobs'], state['jobs'])

    def test_client_waiting_for_disk_selection_defers_rollback_until_ticket_expires(self):
        def discover_then_fail():
            state = release.read(self.r.state)
            state['pxe_tickets'] = [dict(entry_id=self.entry['id'], expires='2099-01-01T00:00:00Z')]
            release.save(self.r.state, state)
            raise RuntimeError('native validation failed')
        self.r.audit_native = mock.Mock(side_effect=discover_then_fail)
        with self.assertRaisesRegex(RuntimeError, 'Active tasks'):
            self.r.activate()
        self.assertEqual(sum(c[:2] == ['systemctl', 'stop'] for c in self.calls), 1)
        self.assertEqual(self.binary.read_bytes(), b'new binary')
        state = release.read(self.r.state)
        state['pxe_tickets'][0]['expires'] = '0001-01-01T00:00:00Z'
        release.save(self.r.state, state)
        self.r.audit_native.side_effect = None
        self.r.rollback()
        self.assertEqual(self.binary.read_bytes(), b'old binary')

    def test_preflight_checks_backup_metadata_and_foreign_interrupted_transaction(self):
        self.r.activate()
        self.r.args.apply = False
        self.calls.clear()
        saved = self.r.dir/'backup/0'
        original = saved.read_bytes()
        saved.write_bytes(b'bad backup')
        with self.assertRaisesRegex(ValueError, 'integrity'):
            self.r.rollback()
        saved.write_bytes(original)
        entries = self.r.dir/'backup/entries.json'
        original = entries.read_bytes()
        entries.write_bytes(b'[]')
        with self.assertRaisesRegex(ValueError, 'metadata integrity'):
            self.r.rollback()
        entries.write_bytes(original)
        tx = release.read(self.r.dir/'transaction.json')
        tx.update(state='activating', phase='validating')
        release.save(self.r.dir/'transaction.json', tx)
        release.save(self.data/'release-status.json', dict(name='newer release'))
        with self.assertRaisesRegex(ValueError, 'currently published'):
            self.r.rollback()
        self.assertFalse(any('stop' in c for c in self.calls))

    def test_existing_published_backup_with_no_transaction_id_can_still_roll_back(self):
        self.r.activate()
        status = release.read(self.data/'release-status.json')
        status.pop('transaction_id')
        release.save(self.data/'release-status.json', status)
        release.save(self.r.dir/'transaction.json', dict(state='published', **status))
        self.r.args.apply = False
        self.r.rollback()
        self.assertEqual(self.binary.read_bytes(), b'new binary')
        self.r.args.apply = True
        self.r.rollback()
        self.assertEqual(self.binary.read_bytes(), b'old binary')

    def test_published_rollback_waits_for_its_interrupted_successor(self):
        self.r.activate()
        other = self.base/'successor'
        other.mkdir()
        (other/'.release-owned').touch()
        release.save(other/'transaction.json', {'state': 'activating', 'phase': 'stopping'})
        self.calls.clear()
        with self.assertRaisesRegex(ValueError, 'unfinished release'):
            self.r.rollback()
        self.assertFalse(any('stop' in c for c in self.calls))
        self.assertEqual(self.binary.read_bytes(), b'new binary')

    def test_setup_packages_first_publish_and_rollback(self):
        deb = self.root/'tools/ventoy-linux-setup.deb'
        rpm = self.root/'tools/ventoy-linux-setup.rpm'
        (self.r.dir/'ventoy-linux-setup.deb').write_bytes(b'new deb package')
        (self.r.dir/'ventoy-linux-setup.rpm').write_bytes(b'new rpm package')
        self.manifest['files']['ventoy-linux-setup.deb'] = release.digest(self.r.dir/'ventoy-linux-setup.deb')
        self.manifest['files']['ventoy-linux-setup.rpm'] = release.digest(self.r.dir/'ventoy-linux-setup.rpm')
        release.save(self.r.dir/'manifest.json', self.manifest)
        # First upgrade where tools/ does not yet have .deb/.rpm
        self.assertFalse(deb.exists() or rpm.exists())
        self.r.activate()
        self.assertEqual(deb.read_bytes(), b'new deb package')
        self.assertEqual(rpm.read_bytes(), b'new rpm package')
        self.assertEqual(deb.stat().st_mode & 0o777, 0o640)
        self.assertEqual(rpm.stat().st_mode & 0o777, 0o640)
        status = release.read(self.data/'release-status.json')
        self.assertEqual(status['deb_sha256'], self.manifest['files']['ventoy-linux-setup.deb'])
        self.assertEqual(status['rpm_sha256'], self.manifest['files']['ventoy-linux-setup.rpm'])
        # Rollback back to predecessor without .deb/.rpm unlinks the new files cleanly
        self.r.rollback()
        self.assertFalse(deb.exists())
        self.assertFalse(rpm.exists())
        # Second upgrade where old .deb/.rpm already exist restores old bytes/mode on rollback
        deb.write_bytes(b'old deb'); deb.chmod(0o640)
        rpm.write_bytes(b'old rpm'); rpm.chmod(0o640)
        self.r.activate()
        self.assertEqual(deb.read_bytes(), b'new deb package')
        self.assertEqual(rpm.read_bytes(), b'new rpm package')
        self.r.rollback()
        self.assertEqual(deb.read_bytes(), b'old deb')
        self.assertEqual(rpm.read_bytes(), b'old rpm')
        # Upgrade when tools/ventoy-linux-setup.run was manually removed before publish
        self.setup.unlink()
        self.r.activate()
        self.assertEqual(self.setup.read_bytes(), b'new setup')
        self.assertEqual(self.setup.stat().st_mode & 0o777, 0o740)
        self.r.rollback()
        self.assertFalse(self.setup.exists())

    def test_retire_legacy_run_on_deb_rpm_only_publish_and_restore_on_rollback(self):
        deb = self.root/'tools/ventoy-linux-setup.deb'
        rpm = self.root/'tools/ventoy-linux-setup.rpm'
        deb.write_bytes(b'old deb'); deb.chmod(0o640)
        rpm.write_bytes(b'old rpm'); rpm.chmod(0o640)
        (self.r.dir/'ventoy-linux-setup.deb').write_bytes(b'new deb package')
        (self.r.dir/'ventoy-linux-setup.rpm').write_bytes(b'new rpm package')
        (self.r.dir/'ventoy-linux-setup.run').unlink()
        del self.manifest['files']['ventoy-linux-setup.run']
        self.manifest['files']['ventoy-linux-setup.deb'] = release.digest(self.r.dir/'ventoy-linux-setup.deb')
        self.manifest['files']['ventoy-linux-setup.rpm'] = release.digest(self.r.dir/'ventoy-linux-setup.rpm')
        release.save(self.r.dir/'manifest.json', self.manifest)
        # Predecessor has legacy tools/ventoy-linux-setup.run -> activate backs up & unlinks it, rollback restores it.
        self.setup.write_bytes(b'legacy run bytes'); self.setup.chmod(0o740)
        self.r.activate()
        self.assertFalse(self.setup.exists())
        self.assertEqual(deb.read_bytes(), b'new deb package')
        self.assertEqual(rpm.read_bytes(), b'new rpm package')
        status = release.read(self.data/'release-status.json')
        self.assertNotIn('setup_sha256', status)
        self.assertEqual(status['deb_sha256'], self.manifest['files']['ventoy-linux-setup.deb'])
        self.assertEqual(status['rpm_sha256'], self.manifest['files']['ventoy-linux-setup.rpm'])
        self.r.rollback()
        self.assertEqual(self.setup.read_bytes(), b'legacy run bytes')
        self.assertEqual(self.setup.stat().st_mode & 0o777, 0o740)
        self.assertEqual(deb.read_bytes(), b'old deb')
        self.assertEqual(rpm.read_bytes(), b'old rpm')
        # Subsequent upgrade where tools/ventoy-linux-setup.run is already absent succeeds cleanly.
        self.setup.unlink()
        self.r.activate()
        self.assertFalse(self.setup.exists())
        self.r.rollback()
        self.assertFalse(self.setup.exists())

    def test_legacy_rollback_checks_entry_hash_against_actual_backup(self):
        self.r.activate()
        status = release.read(self.data/'release-status.json')
        status.pop('transaction_id')
        release.save(self.data/'release-status.json', status)
        release.save(self.r.dir/'transaction.json', dict(state='published', **status))
        entries = release.read(self.r.dir/'backup/entries.json')
        entries[0]['preparation']['files']['user-data'] = '0' * 64
        release.save(self.r.dir/'backup/entries.json', entries)
        self.calls.clear()
        self.r.args.apply = False
        with self.assertRaisesRegex(ValueError, 'entry checksum'):
            self.r.rollback()
        self.assertFalse(any('stop' in c for c in self.calls))

    def test_rollback_preserves_expiration_history_for_older_controllers(self):
        expired = dict(id='expired-grant', state='expired', token='', expires='2001-01-01T00:00:00Z',
                       request={'password': ''}, events=[dict(state='expired', time='2001-01-01T00:00:00Z')])
        installed = dict(id='completed', state='installed', events=[dict(state='installed')])
        for predecessor, expected in [('0.3.0-alpha.73', 'expired'), ('0.3.0-alpha.72', 'canceled')]:
            with self.subTest(predecessor=predecessor):
                self.manifest['previous_version'] = predecessor
                release.save(self.r.dir/'manifest.json', self.manifest)
                self.r.running_version.return_value = predecessor
                self.r.activate()
                state = release.read(self.r.state)
                state['jobs'] = [expired, installed]
                release.save(self.r.state, state)
                self.r.rollback()
                restored = release.read(self.r.state)['jobs']
                self.assertEqual(restored, [dict(expired, state=expected), installed])
                self.r.idle()
                if expected == 'canceled':
                    legacy_terminal = {'installed', 'failed', 'canceled', 'enrolled'}
                    self.assertTrue(all(j['state'] in legacy_terminal for j in restored))

    def test_rollback_archives_public_retirement_history_before_old_store_writes(self):
        self.manifest['previous_version'] = '0.3.0-alpha.72'
        release.save(self.r.dir/'manifest.json', self.manifest)
        self.r.running_version.return_value = self.manifest['previous_version']
        self.r.activate()
        when = '2026-12-08T01:00:00Z'
        prep = dict(self.entry['preparation'], iso_path='iso/test.iso', prepared_at=when)
        first = dict(id='a'*24, label='old', iso='test.iso', profile='ubuntu-22.04',
                     enabled=False, created=when, preparation=prep, retired_at=when)
        second = dict(first, id='b'*24, label='recent')
        archive = self.data/'retired-pxe-entries.json'
        original = {'schema': 1, 'entries': [first]}
        release.save(archive, original)
        state = release.read(self.r.state)
        state['retired_pxe_entries'] = [first, second]
        release.save(self.r.state, state)
        self.r.args.apply = False
        self.r.rollback()
        self.assertEqual(release.read(archive), original)
        self.assertEqual(release.read(self.r.state), state)
        self.r.args.apply = True
        self.r.rollback()
        old_state = release.read(self.r.state)
        self.assertNotIn('retired_pxe_entries', old_state)
        old_state['jobs'] = [dict(id='new-old-controller-job', state='installed')]
        release.save(self.r.state, old_state)
        self.assertEqual(release.read(archive), {'schema': 1, 'entries': [first, second]})
        self.assertEqual(archive.stat().st_mode & 0o777, self.r.state.stat().st_mode & 0o777)

        # Ambiguity or a private key must fail before switching services or modifying history.
        self.calls.clear()
        for entry in (dict(first, iso='changed.iso'), dict(first, token='fixture-private-field'),
                      dict(second, enabled=True), dict(second, retired_at='0001-01-01T00:00:00Z'),
                      dict(second, preparation=dict(prep, source_size='8')),
                      dict(second, preparation=dict(prep, files={'user-data': 23}))):
            with self.assertRaisesRegex(ValueError, 'retired PXE archive'):
                self.r.prepare_rollback_state({'retired_pxe_entries': [entry]}, '0.3.0-alpha.72', apply=True)
        with self.assertRaisesRegex(ValueError, 'Conflicting'):
            self.r.prepare_rollback_state({'pxe_entries': [dict(id=first['id'])]}, '0.3.0-alpha.72', apply=True)
        self.assertFalse(any('stop' in c for c in self.calls))
        self.assertEqual(release.read(archive), {'schema': 1, 'entries': [first, second]})

    def test_publish_and_rollback_preserve_jobs_and_modes(self):
        self.binary.chmod(0o755)
        self.setup.chmod(0o700)
        self.r.activate()
        self.assertEqual(self.binary.read_bytes(),b'new binary')
        self.assertEqual(self.setup.stat().st_mode&0o777,0o740)
        self.assertEqual(self.setup.stat().st_gid,self.r.state.stat().st_gid)
        self.r.audit_published.assert_called_once_with(1)
        state=release.read(self.r.state);state['jobs']=[dict(id='new-observation',state='installed')];release.save(self.r.state,state)
        self.r.rollback()
        self.assertEqual(self.binary.read_bytes(),b'old binary')
        self.assertEqual(self.setup.read_bytes(),b'old setup')
        self.assertEqual(self.setup.stat().st_mode&0o777,0o700)
        self.assertEqual(self.script.read_bytes(),b'old script')
        self.assertEqual(self.binary.stat().st_mode&0o777,0o755)
        self.assertEqual(release.read(self.r.state)['jobs'],state['jobs'])
        self.assertEqual((self.iv/'iso/test.iso').read_bytes(),b'fake ISO')
        self.assertEqual(self.r.restore_network.call_count,2)

    def test_native_save_interrupted_by_stop_is_restored_before_start(self):
        original=self.native_config.read_bytes()
        def service(args,**kwargs):
            self.calls.append(args)
            if args[:2]==['systemctl','stop']:self.native_config.write_bytes(b'partial native save')
            elif args[:2]==['systemctl','start']:self.assertEqual(self.native_config.read_bytes(),original)
        release.subprocess.run.side_effect=service
        self.r.activate()
        self.r.rollback()
        self.assertEqual(self.native_config.read_bytes(),original)
        self.assertEqual(self.native_config.stat().st_mode&0o777,0o600)

    def test_native_binding_reset_is_detected_and_rolled_back(self):
        expected=self.r.native_view.return_value
        self.r.native_view.side_effect=[expected,{'config':{'dhcp_mode':0,'sb_level':1},'images':{}},expected]
        with self.assertRaisesRegex(RuntimeError,'bindings changed'):self.r.activate()
        self.assertEqual(release.read(self.r.dir/'transaction.json')['state'],'rolled-back')
        self.assertEqual(self.binary.read_bytes(),b'old binary')

    def test_existing_native_drift_blocks_stage_preflight_and_activation_before_stop(self):
        native = self.r.native_view.return_value['images']['test.iso']
        native['auto_scripts'] = [str(self.iv/'user/scripts/another-entry/user-data')]
        with mock.patch.object(self.r, 'native', return_value={'status': 'running'}):
            with self.assertRaisesRegex(RuntimeError, 'auto-install script'):
                self.r.stage()
            for apply in (False, True):
                self.r.args.apply = apply
                with self.assertRaisesRegex(RuntimeError, 'auto-install script'):
                    self.r.activate()
        self.assertFalse(any(c[:2] == ['systemctl', 'stop'] for c in self.calls))
        self.assertFalse((self.r.dir/'transaction.json').exists())
        self.assertEqual(self.binary.read_bytes(), b'old binary')

    def test_running_native_bindings_match_full_paths_and_allow_other_manual_scripts(self):
        iso = 'linux/edition/media.iso'
        folder = Path('user/scripts/ventoy-center/pxe-menu/fixture')
        for name, archive in [('user-data', 'ubuntu-iventoy.tar.gz'), ('preseed.cfg', 'debian-iventoy.tar.gz'),
                              ('kickstart.cfg', 'rocky-iventoy.tar.gz'), ('preseed.cfg', None)]:
            with self.subTest(script=name, injection=archive):
                files = {name: 'fixture'}
                if archive:
                    files[archive] = 'fixture'
                prep = dict(iso_path='iso/'+iso, script_path=(folder/name).as_posix(), files=files)
                entry = dict(self.entry, iso=iso, preparation=prep)
                disabled = dict(id='draft', enabled=False)
                manual = str(self.iv/'user/scripts/operator/answer')
                expected = str(self.iv/folder/name)
                image = dict(auto_scripts=[manual, expected], injection=str(self.iv/folder/archive) if archive else manual)
                view = dict(images={iso: image, 'other/media.iso': dict(image)})
                self.assertEqual(self.r.native_bindings([entry, disabled], 'running', view),
                                 dict(status='verified', enabled=1, checked=1))
                if archive:
                    for wrong in (None, archive, str(folder/archive), str(self.iv/'user/scripts/other-entry'/archive)):
                        image['injection'] = wrong
                        with self.assertRaisesRegex(RuntimeError, 'Prepared injection'):
                            self.r.native_bindings([entry], 'running', view)
                    image['injection'] = str(self.iv/folder/archive)
                for wrong in ([manual], expected, [name], [str(folder/name)]):
                    image['auto_scripts'] = wrong
                    with self.assertRaisesRegex(RuntimeError, 'auto-install script'):
                        self.r.native_bindings([entry], 'running', view)
                del view['images'][iso]
                with self.assertRaisesRegex(RuntimeError, 'Native image missing'):
                    self.r.native_bindings([entry], 'running', view)

    def test_ready_publication_records_deferred_without_querying_image_bindings(self):
        self.r.network_snapshot.return_value = {'status': 'ready'}
        def config_only(include_images):
            self.assertFalse(include_images)
            return {'config': {'dhcp_mode': 4}}
        self.r.native_view.side_effect = config_only
        self.r.activate()
        public = self.r.public_status()['native_bindings']
        self.assertEqual((public['status'], public['enabled'], public['checked']), ('deferred', 1, 0))
        self.assertEqual(release.read(self.r.dir/'backup/native.json')['bindings'], public)
        self.r.rollback()
        self.assertEqual(self.r.native_view.call_count, 3)

    def test_uncertain_native_evidence_cannot_pass_a_running_release(self):
        entries = [self.entry]
        with mock.patch.object(self.r, 'native', side_effect=OSError('offline fixture')):
            self.assertEqual(self.r.native_bindings(entries, staging=True)['status'], 'deferred')
            with self.assertRaisesRegex(RuntimeError, 'Cannot read iVentoy status'):
                self.r.native_bindings(entries)
        with self.assertRaisesRegex(RuntimeError, 'did not provide'):
            self.r.native_bindings(entries, 'running', {'config': {}})
        self.entry['preparation']['files'].update({'a.tar.gz': 'a', 'b.tar.gz': 'b'})
        with self.assertRaisesRegex(ValueError, 'Ambiguous prepared injection'):
            self.r.native_bindings(entries, 'running', self.r.native_view.return_value)

    def test_changed_prepared_binding_since_stage_requires_restage(self):
        self.entry['preparation']['script_path'] = 'user/scripts/other-menu/user-data'
        release.save(self.r.state, dict(jobs=[], pxe_entries=[self.entry]))
        with self.assertRaisesRegex(ValueError, 'binding paths changed since staging'):
            self.r.verify()

    def test_tampered_native_backup_blocks_rollback_before_stop(self):
        self.r.activate();self.calls.clear()
        (self.r.dir/'backup/native-config.dat').write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError,'Native configuration backup integrity'):self.r.rollback()
        self.assertFalse(any('stop' in c for c in self.calls))

    def test_native_view_uses_paths_and_does_not_read_images_when_ready(self):
        config={'dhcp_mode':4,'sb_level':0}
        tree=[{'name':'Ubuntu','isParent':True,'children':[{'name':'test.iso','imgid':9}]}]
        info={'id':9,'auto_scripts':['/script'],'injection':'/preload'}
        with mock.patch.object(self.r,'native',side_effect=[config,tree,info]),mock.patch.object(release.time,'sleep'):
            self.assertEqual(release.Release.native_view(self.r,True),{'config':config,'images':{'Ubuntu/test.iso':{'auto_scripts':['/script'],'injection':'/preload'}}})
        with mock.patch.object(self.r,'native',return_value=config) as native:
            self.assertEqual(release.Release.native_view(self.r,False),{'config':config})
            native.assert_called_once_with('get_config_all')

    def test_native_config_change_during_backup_blocks_before_stop(self):
        expected=self.r.native_view.return_value
        def changing(*args):
            self.native_config.write_bytes(b'new operator settings')
            return expected
        self.r.native_view.side_effect=changing
        with self.assertRaisesRegex(ValueError,'changed during backup'):self.r.activate()
        self.assertFalse(any('stop' in c for c in self.calls))

    def test_network_snapshot_preserves_configured_interface(self):
        self.r.cfg['public_url']='https://192.168.1.2:26080'
        network=dict(ip='192.168.1.2',mask='255.255.254.0',gw='192.168.1.1',pool_begin='192.168.1.10',pool_end='192.168.1.200',dns_server='192.168.1.1')
        with mock.patch.object(self.r,'native',side_effect=[{'status':'running'},[network]]):
            self.assertEqual(release.Release.network_snapshot(self.r),{'status':'running','start':network})

    def test_restore_network_starts_pxe_after_ready_process(self):
        snapshot={'status':'running','start':{'ip':'192.168.1.2','mask':'255.255.254.0'}}
        with mock.patch.object(self.r,'native',side_effect=[release.subprocess.CalledProcessError(7,['curl']),{'status':'ready'},{'result':'success'},{'status':'running'}]) as native, mock.patch.object(release.time,'sleep'):
            release.Release.restore_network(self.r,snapshot)
            self.assertIn(mock.call('start_server',**snapshot['start']),native.call_args_list)
        with mock.patch.object(self.r,'native',return_value={'status':'ready'}) as native:
            release.Release.restore_network(self.r,{'status':'ready'})
            native.assert_called_once_with('query_status')

    def test_dual_stack_snapshot_and_fallback_use_native_selection(self):
        self.r.cfg['public_url']='https://center.example.test:26080'
        ipv4=dict(ip='192.0.2.10',mask='255.255.255.0',gw='192.0.2.1',
                  pool_begin='',pool_end='',dns_server='')
        ipv6=dict(ip='2001:db8::10',choose=True)
        addresses=dict(ipv4_enable=True,ipv6_enable=True,
                       ipv4_list=[dict(ip='192.0.2.20',choose=False),dict(ipv4,choose=True)],
                       ipv6_list=[ipv6])
        expected=dict(status='running',start=dict(ipv4,ip6=ipv6['ip'],dns6=''))
        with mock.patch.object(self.r,'native',side_effect=[{'status':'running'},addresses]):
            self.assertEqual(release.Release.network_snapshot(self.r),expected)
        with mock.patch.object(self.r,'native',side_effect=[
            {'status':'ready'},{'result':'success'},{'status':'running'},addresses,
        ]) as native, mock.patch.object(release.time,'sleep'):
            release.Release.restore_network(self.r,expected)
            self.assertIn(mock.call('start_server',**expected['start']),native.call_args_list)
        with mock.patch.object(self.r,'native',side_effect=[
            {'status':'running'},dict(addresses,ipv6_enable=False),
        ]):
            with self.assertRaisesRegex(RuntimeError,'did not restore'):
                release.Release.restore_network(self.r,expected)

    def test_failed_pxe_restore_rolls_back(self):
        self.r.restore_network.side_effect=[RuntimeError('PXE not running'),None]
        with self.assertRaisesRegex(RuntimeError,'PXE not running'):self.r.activate()
        self.assertEqual(self.binary.read_bytes(),b'old binary')
        self.assertEqual(release.read(self.r.dir/'transaction.json')['state'],'rolled-back')

    def test_api_uses_production_bind_and_loopback_staging(self):
        self.r.cfg['public_url']='https://192.168.1.2:26080'
        response=mock.Mock(status=200)
        response.read.return_value=b'{"status":"ok"}'
        with mock.patch.object(release.ssl,'create_default_context') as tls, mock.patch.object(release.socket,'create_connection') as dial, mock.patch.object(release.http.client.HTTPSConnection,'request',autospec=True,side_effect=lambda conn,*a,**kw:conn.connect()), mock.patch.object(release.http.client.HTTPSConnection,'getresponse',return_value=response):
            self.r.api('/healthz')
            self.assertEqual(dial.call_args[0][0],('192.168.1.2',26080))
            self.r.api('/healthz',port=26190)
            self.assertEqual(dial.call_args[0][0],('127.0.0.1',26190))
            self.assertEqual(tls.return_value.wrap_socket.call_args[1]['server_hostname'],'192.168.1.2')

    def test_failed_health_rolls_back(self):
        self.r.healthy.side_effect=[RuntimeError('candidate unhealthy'),None]
        with self.assertRaisesRegex(RuntimeError,'unhealthy'):self.r.activate()
        self.assertEqual(self.binary.read_bytes(),b'old binary')
        self.assertEqual(release.read(self.r.dir/'transaction.json')['state'],'rolled-back')

    def test_failed_service_file_audit_rolls_back(self):
        self.setup.chmod(0o700)
        self.r.audit_published.side_effect=RuntimeError('Published setup or entry audit failed')
        with self.assertRaisesRegex(RuntimeError,'audit failed'):self.r.activate()
        self.assertEqual(self.setup.read_bytes(),b'old setup')
        self.assertEqual(self.setup.stat().st_mode&0o777,0o700)
        self.assertEqual(release.read(self.r.dir/'transaction.json')['state'],'rolled-back')

    def test_service_file_audit_requires_setup_and_all_entries(self):
        for report in [{'entries':[{'passed':True}]},
                       {'tools_setup_matches':False,'entries':[{'passed':True}]},
                       {'tools_setup_matches':True,'entries':[]},
                       {'tools_setup_matches':True,'entries':[{'passed':False}]},
                       {'tools_deb_matches':False,'tools_rpm_matches':True,'entries':[{'passed':True}]},
                       {'tools_deb_matches':True,'tools_rpm_matches':False,'entries':[{'passed':True}]},
                       {'tools_setup_matches':False,'tools_deb_matches':True,'tools_rpm_matches':True,'entries':[{'passed':True}]}]:
            with mock.patch.object(self.r,'api',return_value=json.dumps(report).encode()):
                with self.assertRaisesRegex(RuntimeError,'audit failed'):
                    release.Release.audit_published(self.r,1)
        for report in [{'tools_setup_matches':True,'entries':[{'passed':True}]},
                       {'tools_deb_matches':True,'tools_rpm_matches':True,'entries':[{'passed':True}]},
                       {'tools_setup_matches':True,'tools_deb_matches':True,'tools_rpm_matches':True,'entries':[{'passed':True}]}]:
            with mock.patch.object(self.r,'api',return_value=json.dumps(report).encode()):
                release.Release.audit_published(self.r,1)

    def test_active_task_blocks_before_stop(self):
        state=release.read(self.r.state);state['jobs']=[dict(id='running',state='installing')];release.save(self.r.state,state)
        with self.assertRaisesRegex(RuntimeError,'Active tasks'):self.r.activate()
        self.assertFalse(any('stop' in c for c in self.calls))
        self.assertEqual(self.binary.read_bytes(),b'old binary')

    def test_tampered_release_and_configuration_fail_before_stop(self):
        self.cfg.write_text(self.cfg.read_text()+' ')
        with self.assertRaisesRegex(ValueError,'configuration changed'):self.r.activate()
        self.assertFalse(any('stop' in c for c in self.calls))
        (self.r.dir/'ventoy-center').write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError,'Release file changed'):self.r.verify()

    def test_backup_tamper_and_foreign_release_rollback_rejected(self):
        self.r.activate();self.calls.clear()
        (self.r.dir/'backup/0').write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError,'integrity'):self.r.rollback()
        self.assertFalse(any('stop' in c for c in self.calls))
        release.save(self.data/'release-status.json',dict(name='another'))
        with self.assertRaisesRegex(ValueError,'currently published'):self.r.rollback()

    def test_relative_paths_are_preserved_in_the_staged_configuration(self):
        config_dir = self.root/'config'
        config_dir.mkdir()
        path = config_dir/'center.json'
        paths = dict(iventoy_root='../iventoy', data_dir='../data', iso_dir='../iventoy/iso',
                     package_dir='../packages', software_dir='../tools', installer_cache_dir='cache',
                     admin_token_file='../admin', tls_cert_file='tls/server.crt', tls_key_file='tls/server.key',
                     bootstrap_ca_file='tls/ca.crt', node_join_config_file='join.json',
                     fyhoc_unlock_password_file='', fyhoct_install_key_file=str(self.root/'key'))
        path.write_text(json.dumps(dict(paths, public_url='https://center.example')))
        args = SimpleNamespace(config=str(path), binary=str(self.binary), candidate=str(self.binary),
                               releases=str(self.base), name='relative', port=26190, commit='fixture', apply=False)
        r = release.Release(args)
        self.assertEqual(r.data, self.data)
        self.assertEqual(r.root, self.iv)
        with mock.patch.object(release, 'require_resources'), mock.patch.object(r, 'api', return_value=b'{"version":"old"}'), \
             mock.patch.object(r, 'native', return_value={'status': 'ready'}), \
             mock.patch.object(release.subprocess, 'Popen', side_effect=RuntimeError('fixture startup boundary')):
            with self.assertRaisesRegex(RuntimeError, 'fixture startup boundary'):
                r.stage()
        staged = release.read(r.dir/'stage/config.json')
        for field, value in paths.items():
            if field not in ('data_dir', 'iso_dir', 'iventoy_root'):
                expected = os.path.normpath(str(config_dir/value)) if value else ''
                self.assertEqual(staged[field], expected, field)
        self.assertEqual(staged['data_dir'], str(r.dir/'stage/data'))
        self.assertEqual(staged['iso_dir'], str(r.dir/'stage/iventoy/iso'))
        self.assertEqual(staged['iventoy_root'], str(r.dir/'stage/iventoy'))
        self.assertEqual(staged['public_url'], 'https://center.example')
        self.assertEqual(release.read(path)['software_dir'], '../tools')

    def test_previously_healthy_ipv6_is_required_to_publish_and_restore(self):
        self.r.cfg['pxe_ipv6_url'] = 'https://[2001:db8::5]:26080'
        with mock.patch.object(self.r, 'ipv6_healthy', side_effect=lambda name, version: name == 'controller'):
            with mock.patch.object(self.r, 'verify_ipv6_health', side_effect=[RuntimeError('lost IPv6'), None]) as verify:
                with self.assertRaisesRegex(RuntimeError, 'lost IPv6'):
                    self.r.activate()
        network = release.read(self.r.dir/'backup/network.json')
        self.assertEqual(network['healthy_ipv6'], ['controller'])
        self.assertEqual(verify.call_args_list, [mock.call(network, 'new'), mock.call(network, 'old')])
        self.assertEqual(self.binary.read_bytes(), b'old binary')
        self.assertEqual(release.read(self.r.dir/'transaction.json')['state'], 'rolled-back')
        self.assertNotIn(['systemctl', 'start', 'iventoy.service'], self.calls)

    def test_successful_publication_and_operator_rollback_check_saved_ipv6_channels(self):
        self.r.cfg.update(pxe_ipv6_url='https://[2001:db8::5]:26080', installer_cache_listen='0.0.0.0:26081',
                          installer_cache_url='http://192.0.2.5:26081')
        observed = []
        def verify(network, version):
            phase = release.read(self.r.dir/'transaction.json')['state']
            observed.append((network['healthy_ipv6'], version, phase))
        with mock.patch.object(self.r, 'ipv6_healthy', side_effect=lambda name, version: name == 'installer-cache'), \
                mock.patch.object(self.r, 'verify_ipv6_health', side_effect=verify):
            self.r.activate()
            self.r.rollback()
        self.assertEqual(observed, [(['installer-cache'], 'new', 'activating'), (['installer-cache'], 'new', 'activating'),
                                    (['installer-cache'], 'old', 'rolling-back')])
        self.assertEqual(release.read(self.r.dir/'transaction.json')['state'], 'rolled-back')

    def test_maintenance_reads_active_jobs_from_config_directory(self):
        config = release.read(self.cfg)
        config.update(data_dir='data', iventoy_root='iventoy')
        self.cfg.write_text(json.dumps(config))
        release.save(self.data/'state.json', dict(jobs=[dict(state='installing')]))
        base = self.root/'maintenance-releases'
        base.mkdir()
        with mock.patch.object(sys, 'argv', ['maintenance.py', '--config', str(self.cfg),
                                           '--releases', str(base), '--apply']):
            with self.assertRaisesRegex(RuntimeError, 'Active installation task'):
                maintenance.main()

    def test_retention_counts_all_directory_entries_for_an_iso(self):
        iso = self.r.dir/'backup.ISO'
        iso.write_bytes(b'fixture')
        os.link(str(iso), str(self.r.dir/'stage/alias'))
        os.link(str(iso), str(self.r.dir/'second.iso'))
        self.assertEqual(maintenance.safe_tree(self.r.dir, []), (False, 'last ISO link'))
        os.link(str(iso), str(self.root/'retained.iso'))
        self.assertTrue(maintenance.safe_tree(self.r.dir, [])[0])

    def test_batch_retention_remembers_iso_inodes_between_candidates(self):
        for first_name, second_name in [('old.iso', 'alias'), ('alias', 'old.iso')]:
            with self.subTest(first=first_name):
                base = self.root/first_name
                base.mkdir()
                for i in range(4):
                    folder = base/str(i)
                    folder.mkdir()
                    (folder/'.release-owned').touch()
                    manifest = folder/'manifest.json'
                    manifest.write_text(json.dumps(dict(name=str(i), schema=1, version='fixture')))
                    os.utime(str(manifest), (100+i, 100+i))
                first = base/'1'/first_name
                second = base/'0'/second_name
                first.write_bytes(b'fixture')
                os.link(str(first), str(second))
                rows, _ = maintenance.inventory(base, '', [], now=2000000)
                by_name = {row['name']: row for row in rows}
                iso, alias = (first, second) if first_name.endswith('.iso') else (second, first)
                self.assertTrue(by_name[alias.parent.name]['eligible'])
                self.assertFalse(by_name[iso.parent.name]['eligible'])
                self.assertEqual(by_name[iso.parent.name]['reason'], 'last ISO link')
                alias.unlink()
                rows, _ = maintenance.inventory(base, '', [], now=2000000)
                self.assertFalse(next(row['eligible'] for row in rows if row['name'] == iso.parent.name))
                os.link(str(iso), str(self.root/('retained-'+first_name)))
                rows, _ = maintenance.inventory(base, '', [], now=2000000)
                self.assertEqual({row['name'] for row in rows if row['eligible']}, {'1', '0'})

    def test_retention_preserves_unfinished_transactions(self):
        transaction = self.r.dir/'transaction.json'
        for state in ('activating', 'rolling-back'):
            transaction.write_text(json.dumps(dict(state=state)))
            self.assertEqual(maintenance.safe_tree(self.r.dir, []), (False, 'incomplete release transaction'))
        transaction.write_text('{')
        self.assertEqual(maintenance.safe_tree(self.r.dir, []), (False, 'unreadable release transaction'))
        transaction.write_text(json.dumps(dict(state='rolled-back')))
        self.assertTrue(maintenance.safe_tree(self.r.dir, [])[0])

    def test_retention_mounts_symlinks_and_last_iso_link(self):
        for i in range(4):
            p=self.base/('old'+str(i));p.mkdir();(p/'.release-owned').touch();release.save(p/'manifest.json',dict(name=p.name,schema=1,version='old'))
            os.utime(p/'manifest.json',(100+i,100+i))
        rows,unknown=maintenance.inventory(self.base,'old0',[],now=2000000)
        candidates={r['name'] for r in rows if r['eligible']}
        self.assertEqual(candidates,{'old1','old2'})
        p=self.base/'old1';(p/'lonely.iso').write_bytes(b'only copy')
        self.assertFalse(maintenance.safe_tree(p,[])[0])
        p=self.base/'old2';(p/'outside').symlink_to(self.root)
        self.assertFalse(maintenance.safe_tree(p,[])[0])
        self.assertFalse(maintenance.safe_tree(self.r.dir,[self.r.dir/'stage'])[0])
        (self.base/'foreign').mkdir()
        self.assertIn('foreign',maintenance.inventory(self.base,'old0',[],now=2000000)[1])


class IPv6Health(unittest.TestCase):
    def setUp(self):
        self.r = release.Release.__new__(release.Release)
        self.r.cfg = dict(pxe_ipv6_url='https://[2001:db8::5]:26080', bootstrap_ca_file='fixture-ca.pem',
                          installer_cache_listen='0.0.0.0:26081', installer_cache_url='http://192.0.2.5:26081')

    def test_controller_and_cache_verify_their_own_health_responses(self):
        with mock.patch.object(release.ssl, 'create_default_context') as tls, \
                mock.patch.object(release.http.client, 'HTTPSConnection') as https, \
                mock.patch.object(release.http.client, 'HTTPConnection') as http:
            controller = https.return_value.getresponse.return_value
            controller.status = 200
            controller.read.return_value = b'{"status":"ok","version":"alpha.73"}'
            self.assertTrue(self.r.ipv6_healthy('controller', 'alpha.73'))
            self.assertFalse(self.r.ipv6_healthy('controller', 'alpha.72'))
            tls.assert_called_with(cafile='fixture-ca.pem')
            https.assert_called_with('2001:db8::5', 26080, timeout=2, context=tls.return_value)
            https.return_value.request.assert_called_with('GET', '/healthz')
            https.return_value.close.assert_called()
            cache = http.return_value.getresponse.return_value
            cache.status = 200
            cache.read.return_value = b'ventoy-installer-cache\n'
            self.assertTrue(self.r.ipv6_healthy('installer-cache', 'alpha.73'))
            http.assert_called_once_with('2001:db8::5', 26081, timeout=2)
            http.return_value.request.assert_called_once_with('GET', '/healthz')
            for status, body in [(503, b'ventoy-installer-cache'), (200, b'wrong service')]:
                cache.status, cache.read.return_value = status, body
                self.assertFalse(self.r.ipv6_healthy('installer-cache', 'alpha.73'))
            tls.side_effect = OSError('invalid CA')
            self.assertFalse(self.r.ipv6_healthy('controller', 'alpha.73'))

    def test_unconfigured_and_previously_unavailable_channels_stay_optional(self):
        self.r.cfg = {}
        with mock.patch.object(release.http.client, 'HTTPSConnection') as https, \
                mock.patch.object(release.http.client, 'HTTPConnection') as http:
            self.assertFalse(self.r.ipv6_healthy('controller', 'alpha.73'))
            self.assertFalse(self.r.ipv6_healthy('installer-cache', 'alpha.73'))
            self.r.cfg['pxe_ipv6_url'] = 'https://[2001:db8::5]:26080'
            self.assertFalse(self.r.ipv6_healthy('installer-cache', 'alpha.73'))
            self.r.verify_ipv6_health({}, 'alpha.73')
            self.r.verify_ipv6_health({'healthy_ipv6': []}, 'alpha.73')
            https.assert_not_called()
            http.assert_not_called()

    def test_alpha72_cache_without_health_route_is_identified_without_fetching_an_object(self):
        missing = mock.Mock(status=404)
        missing.read.return_value = b'404 page not found\n'
        for version, route_status, allow, expected in [
            ('0.3.0-alpha.72', 405, 'GET, HEAD', True), ('0.3.0-alpha.72', 404, '', False),
            ('0.3.0-alpha.72', 405, 'GET, POST', False), ('0.3.0-alpha.73', 405, 'GET, HEAD', False),
        ]:
            with self.subTest(version=version, allow=allow), mock.patch.object(release.http.client, 'HTTPConnection') as http:
                route = mock.MagicMock()
                route.__enter__.return_value.status = route_status
                route.__enter__.return_value.getheader.return_value = allow
                http.return_value.getresponse.side_effect = [missing, route]
                self.assertEqual(self.r.ipv6_healthy('installer-cache', version), expected)
                calls = [mock.call('GET', '/healthz')]
                if version.endswith('.72'):
                    calls.append(mock.call('OPTIONS', '/installer-cache/debian/dists/stable/Release'))
                self.assertEqual(http.return_value.request.call_args_list, calls)

    def test_persistent_loss_fails_and_temporary_loss_retries(self):
        network = {'healthy_ipv6': ['controller', 'installer-cache']}
        with mock.patch.object(release.time, 'sleep') as sleep, \
                mock.patch.object(release.time, 'monotonic', side_effect=[0, 1, 0, 46]), \
                mock.patch.object(self.r, 'ipv6_healthy', side_effect=[True, False, True, True, False, True]):
            self.r.verify_ipv6_health(network, 'alpha.73')
            sleep.assert_called_once_with(1)
            with self.assertRaisesRegex(RuntimeError, 'IPv6 endpoint unavailable: controller'):
                self.r.verify_ipv6_health(network, 'alpha.72')


if __name__=='__main__':unittest.main()
