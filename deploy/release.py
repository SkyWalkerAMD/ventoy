#!/usr/bin/env python3
"""Linux release lifecycle. Stage never stops production; activation requires idle media.

All secrets stay in root-only staging/backup files. No ISO content is copied or
deleted. Run --help for commands. Requires Python 3.6+ and systemd.
"""
import argparse
import datetime
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import tarfile
import tempfile
import time
import uuid
from urllib.parse import urlsplit


def digest(p):
    h = hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda: f.read(1024*1024), b''):
            h.update(b)
    return h.hexdigest()


def read(p):
    return json.loads(Path(p).read_text(encoding='utf-8'))


def deadline_is_live(expires):
    try:
        deadline = rfc3339_ns(expires)
    except (TypeError, ValueError, OverflowError):
        return True
    # Round down on Python 3.6 where the nanosecond clock is unavailable.
    now = time.time_ns() if hasattr(time, 'time_ns') else int(time.time()) * 10**9
    return deadline > now


def has_active_jobs(jobs):
    for job in jobs:
        state = job.get('state')
        if state in ('installed', 'failed', 'canceled', 'enrolled', 'expired'):
            continue
        # Older snapshots retain ready after its deadline until the next controller write.
        if state != 'ready' or deadline_is_live(job.get('expires')):
            return True
    return False


def read_config(path):
    config = read(path)
    # Keep the same base as the controller even when a copy is written to staging.
    base = Path(path).absolute().parent
    for field in ('data_dir', 'iso_dir', 'package_dir', 'software_dir', 'installer_cache_dir',
                  'fyhoc_unlock_password_file', 'fyhoct_install_key_file', 'node_join_config_file',
                  'admin_token_file', 'tls_cert_file', 'tls_key_file', 'bootstrap_ca_file', 'iventoy_root'):
        value = config.get(field)
        if value and not os.path.isabs(value):
            config[field] = os.path.normpath(str(base / value))
    return config


def real(p):
    p = Path(p).absolute()
    if p.resolve() != p:
        raise ValueError('Symlink or noncanonical path: ' + str(p))
    return p


def child(root, name):
    p = real(root / name)
    if root not in p.parents:
        raise ValueError('Path outside managed root')
    return p


def replace(p, data, mode=0o600, metadata=None):
    p = real(p)
    st = metadata if metadata is not None else (p.stat() if p.exists() else None)
    fd, tmp = tempfile.mkstemp(prefix='.' + p.name + '.release-', dir=str(p.parent))
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            if st:
                os.fchown(f.fileno(), st.st_uid, st.st_gid)
            os.fchmod(f.fileno(), (st.st_mode & 0o777) if st else mode)
            os.fsync(f.fileno())
        os.replace(tmp, str(p))
        directory = os.open(str(p.parent), os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    if shutil.which('restorecon'):
        subprocess.run(['restorecon', str(p)], check=True)


def save(p, data, metadata=None):
    replace(p, (json.dumps(data, indent=2, ensure_ascii=False)+'\n').encode(), metadata=metadata)


def rfc3339_ns(timestamp):
    # Go serializes filesystem times as RFC3339Nano. Keep the fractional
    # nanoseconds that Python 3.6 datetime would otherwise discard.
    match = re.fullmatch(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)', timestamp or '')
    if not match:
        raise ValueError('Missing or invalid RFC3339 timestamp')
    zone = match.group(3).replace('Z', '+0000').replace(':', '')
    stamp = datetime.datetime.strptime(match.group(1) + zone, '%Y-%m-%dT%H:%M:%S%z')
    epoch = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
    seconds = (stamp - epoch) // datetime.timedelta(seconds=1)
    return seconds * 10**9 + int((match.group(2) or '').ljust(9, '0'))


def before_alpha73(version):
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)(?:-([\w.-]+))?(?:\+[\w.-]+)?', version)
    if not match:
        return False
    core = tuple(int(n) for n in match.groups()[:3])
    if core == (0, 3, 0):
        alpha = re.fullmatch(r'alpha(?:\.(\d+))?', match.group(4) or '')
        return alpha is not None and int(alpha.group(1) or 0) < 73
    return core < (0, 3, 0)


def require_resources(allocations, memory_bytes):
    # Sum needs by filesystem. /home paths often share one logical volume.
    volumes = {}
    for directory, size in allocations:
        device = directory.stat().st_dev
        path, total = volumes.get(device, (directory, 0))
        volumes[device] = path, total + size
    for path, size in volumes.values():
        needed = size + (512 << 20)
        available = shutil.disk_usage(path).free
        if available < needed:
            raise RuntimeError('Release needs %d MiB on %s; %d MiB available' % (needed >> 20, path, available >> 20))
    meminfo = Path('/proc/meminfo').read_text()
    match = re.search(r'^MemAvailable:\s+(\d+)\s+kB$', meminfo, re.M)
    if not match:
        raise RuntimeError('Cannot read Linux MemAvailable before release')
    available = int(match[1])*1024
    if available < memory_bytes:
        raise RuntimeError('Release needs %d MiB available memory; %d MiB available' % (memory_bytes >> 20, available >> 20))


class Release:
    def __init__(self, args):
        self.args = args
        self.cfgpath = real(args.config)
        self.cfg = read_config(self.cfgpath)
        self.root = real(self.cfg['iventoy_root'])
        self.data = real(self.cfg['data_dir'])
        self.state = self.data / 'state.json'
        self.binary = real(args.binary)
        self.base = real(args.releases)
        self.base.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.base, 0o700)
        if not re.match(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$', args.name):
            raise ValueError('Invalid release name')
        self.dir = child(self.base, args.name)
        self.token = Path(self.cfg['admin_token_file']).read_text().strip()

    def api(self, path, body=None, port=None):
        u = urlsplit(self.cfg['public_url'])
        ctx = ssl.create_default_context(cafile=self.cfg.get('bootstrap_ca_file'))
        class LocalHTTPS(http.client.HTTPSConnection):
            def connect(conn):
                # Production may bind only its LAN address. The staging API is
                # deliberately loopback-only, with the production TLS identity.
                sock = socket.create_connection(('127.0.0.1' if port is not None else u.hostname, port or u.port or 443), conn.timeout)
                conn.sock = ctx.wrap_socket(sock, server_hostname=u.hostname)
        conn = LocalHTTPS(u.hostname, timeout=180)
        try:
            conn.request('GET' if body is None else 'POST', path,
                         None if body is None else json.dumps(body),
                         {'Authorization': 'Bearer '+self.token, 'Content-Type': 'application/json'})
            r = conn.getresponse()
            b = r.read()
            if r.status != 200:
                raise RuntimeError('Controller HTTP %s at %s' % (r.status, path))
            return b
        finally:
            conn.close()

    def idle(self):
        state = read(self.state)
        active = has_active_jobs(state['jobs'])
        # A discovered client may be at its disk selection screen without an
        # established media connection or installation job yet.
        waiting = any(deadline_is_live(t.get('expires')) for t in state.get('pxe_tickets') or [])
        connections = subprocess.check_output(['ss', '-Htn', 'state', 'established',
            '( sport = :3260 or sport = :10809 or sport = :12049 or sport = :10445 or sport = :16000 )'], universal_newlines=True)
        if active or waiting or connections.strip():
            raise RuntimeError('Active tasks or network media clients: publication deferred')

    def healthy(self, version, services=('iventoy.service', 'ventoy-center.service')):
        for _ in range(60):
            try:
                if self.running_version() == version:
                    for service in services:
                        subprocess.run(['systemctl', 'is-active', '--quiet', service], check=True)
                    return
            except Exception:
                pass
            time.sleep(.5)
        raise RuntimeError('Service health check failed')

    def running_version(self):
        return json.loads(self.api('/healthz'))['version']

    def ipv6_healthy(self, channel, version):
        origin = self.cfg.get('pxe_ipv6_url')
        if not origin:
            return False
        conn = None
        try:
            pxe = urlsplit(origin)
            if channel == 'controller':
                context = ssl.create_default_context(cafile=self.cfg.get('bootstrap_ca_file'))
                conn = http.client.HTTPSConnection(pxe.hostname, pxe.port, timeout=2, context=context)
            elif channel == 'installer-cache' and self.cfg.get('installer_cache_listen') and self.cfg.get('installer_cache_url'):
                cache_port = urlsplit(self.cfg['installer_cache_url']).port
                conn = http.client.HTTPConnection(pxe.hostname, cache_port, timeout=2)
            else:
                return False
            conn.request('GET', '/healthz')
            response = conn.getresponse()
            body = response.read(1025)
            if len(body) > 1024:
                return False
            if channel == 'installer-cache':
                if response.status == 404 and before_alpha73(version):
                    # Earlier cache listeners expose only the GET object route. OPTIONS
                    # resolves the route without retrieving or storing an object.
                    conn.request('OPTIONS', '/installer-cache/debian/dists/stable/Release')
                    with conn.getresponse() as route:
                        allow = (route.getheader('Allow') or '').split(',')
                        return route.status == 405 and {method.strip() for method in allow} == {'GET', 'HEAD'}
                return response.status == 200 and body.strip() == b'ventoy-installer-cache'
            if response.status != 200:
                return False
            status = json.loads(body)
            return isinstance(status, dict) and status.get('status') == 'ok' and status.get('version') == version
        except (OSError, ValueError, http.client.HTTPException):
            return False
        finally:
            if conn is not None:
                conn.close()

    def verify_ipv6_health(self, network, version):
        expected = network.get('healthy_ipv6', [])
        if not expected:
            return
        # The controller retries an unavailable IPv6 bind every 30 seconds.
        deadline = time.monotonic() + 45
        while True:
            failed = [name for name in expected if not self.ipv6_healthy(name, version)]
            if not failed:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError('Previously healthy IPv6 endpoint unavailable: ' + ', '.join(failed))
            time.sleep(1)

    def public_status(self):
        path = self.data/'release-status.json'
        return read(path) if path.exists() else {}

    def baseline(self):
        public = self.public_status()
        version = self.running_version()
        checksum = digest(self.binary)
        if public.get('version', version) != version or public.get('binary_sha256', checksum) != checksum:
            raise ValueError('Published status differs from the running release or binary')
        return dict(version=version, binary_sha256=checksum, name=public.get('name'),
                    published=public.get('published'), transaction_id=public.get('transaction_id'))

    def check_pending(self):
        for folder in self.base.iterdir():
            if folder.is_symlink() or not (folder/'.release-owned').is_file():
                continue
            path = folder/'transaction.json'
            if path.is_file() and read(path).get('state') in ('activating', 'rolling-back'):
                raise ValueError('Recover the unfinished release before activating another: ' + folder.name)

    def audit_published(self, count):
        audit = json.loads(self.api('/api/operations/audit', {}))
        entries = audit.get('entries', [])
        if len(entries) != count or not all(e.get('passed') for e in entries):
            raise RuntimeError('Published setup or entry audit failed')
        checked_tools = False
        if 'tools_setup_matches' in audit:
            checked_tools = True
            if not audit.get('tools_setup_matches'):
                raise RuntimeError('Published setup or entry audit failed')
        if 'tools_deb_matches' in audit or 'tools_rpm_matches' in audit:
            checked_tools = True
            if not audit.get('tools_deb_matches'):
                raise RuntimeError('Published setup DEB audit failed')
            if not audit.get('tools_rpm_matches'):
                raise RuntimeError('Published setup RPM audit failed')
        if not checked_tools:
            raise RuntimeError('Published setup or entry audit failed')

    def native(self, method, **values):
        url = self.cfg.get('iventoy_url', 'http://127.0.0.1:26000').rstrip('/')
        result = subprocess.run(['curl', '--fail', '--silent', '--show-error', '--max-time', '10',
            '-H', 'Content-Type: application/x-www-form-urlencoded; charset=UTF-8',
            '--data-binary', '@-', url+'/iventoy/json'],
            input=json.dumps(dict(method=method, **values)), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, universal_newlines=True, check=True)
        return json.loads(result.stdout)

    def network_snapshot(self):
        status = self.native('query_status')['status']
        if status not in ('ready', 'running'):
            raise RuntimeError('iVentoy network is transitioning; publication deferred')
        snapshot = dict(status=status)
        if status == 'running':
            snapshot['start'] = self.network_start()
        return snapshot

    def network_start(self):
        fields = ('ip', 'mask', 'gw', 'pool_begin', 'pool_end', 'dns_server')
        addresses = self.native('sys_ip_list')
        if isinstance(addresses, list):
            host = urlsplit(self.cfg['public_url']).hostname
            selected = [row for row in addresses if row.get('ip') == host]
            if len(selected) != 1:
                raise RuntimeError('Cannot uniquely preserve the iVentoy network interface')
            return {key: selected[0][key] for key in fields}

        def selected_address(version):
            if not addresses['ipv%d_enable' % version]:
                return {}
            selected = [row for row in addresses['ipv%d_list' % version] if row.get('choose')]
            if len(selected) != 1 or not selected[0].get('ip'):
                raise RuntimeError('Cannot uniquely preserve the iVentoy IPv%d interface' % version)
            return selected[0]

        ipv4 = selected_address(4)
        ipv6 = selected_address(6)
        if not (ipv4 or ipv6):
            raise RuntimeError('iVentoy reports running without an enabled IP interface')
        return dict({key: ipv4.get(key, '') for key in fields},
                    ip6=ipv6.get('ip', ''), dns6=ipv6.get('dns_server', ''))

    def restore_network(self, snapshot):
        # systemd active only means the web process is alive; PXE may be ready.
        # Preserve the pre-release choice, including an intentionally idle server.
        changed = False
        for _ in range(60):
            try:
                status = self.native('query_status')['status']
            except (subprocess.CalledProcessError, ValueError, KeyError):
                time.sleep(.5)
                continue
            if status == snapshot['status']:
                start = snapshot.get('start', {})
                if status == 'running' and 'ip6' in start:
                    restored = self.network_start()
                    if (restored['ip'], restored['ip6']) != (start['ip'], start['ip6']):
                        raise RuntimeError('iVentoy did not restore the saved IPv4/IPv6 interfaces')
                return
            if not changed and status in ('ready', 'running'):
                action = 'start_server' if snapshot['status'] == 'running' else 'stop_server'
                result = self.native(action, **(snapshot.get('start', {}) if action == 'start_server' else {}))
                if result.get('result') != 'success':
                    raise RuntimeError('Cannot restore iVentoy network state')
                changed = True
            time.sleep(.5)
        raise RuntimeError('iVentoy network did not restore its previous state')

    def native_view(self, include_images):
        view = dict(config=self.native('get_config_all'))
        if include_images:
            def images(nodes, base=''):
                for node in nodes:
                    path = base + node['name']
                    if node.get('isParent'):
                        yield from images(node.get('children', []), path+'/')
                    else:
                        yield path, node['imgid']
            view['images'] = {}
            for path, image_id in images(self.native('get_img_tree')):
                if path in view['images']:
                    raise ValueError('Duplicate native image path')
                # iVentoy serializes this endpoint; avoid overlapping its work.
                time.sleep(.08)
                view['images'][path] = {k: v for k, v in self.native('get_img_info', id=image_id).items() if k != 'id'}
        return view

    @staticmethod
    def prepared_bindings(entry):
        prep = entry.get('preparation') or {}
        script_name = prep.get('script_path')
        script = Path(script_name) if isinstance(script_name, str) else Path()
        files = prep.get('files')
        if (prep.get('iso_path') != 'iso/' + entry['iso'] or script.parts[:2] != ('user', 'scripts') or
                '..' in script.parts or not isinstance(files, dict) or script.name not in files):
            raise ValueError('Invalid prepared binding paths for enabled PXE entry ' + entry['id'])
        # The entry screen shows the prepared .tar.gz alongside its selected script.
        archives = [name for name in files if name.endswith('.tar.gz')]
        if len(archives) > 1 or any(Path(name).name != name for name in archives):
            raise ValueError('Ambiguous prepared injection for enabled PXE entry ' + entry['id'])
        return script, script.parent / archives[0] if archives else None

    def native_bindings(self, entries, status=None, view=None, staging=False):
        enabled = [e for e in entries if e.get('enabled')]
        result = dict(enabled=len(enabled), checked=0, status='not-applicable')
        if not enabled:
            return result
        if status is None:
            try:
                reply = self.native('query_status')
            except (OSError, subprocess.CalledProcessError):
                if staging:
                    return dict(result, status='deferred', reason='iVentoy unavailable during staging')
                raise RuntimeError('Cannot read iVentoy status to verify enabled PXE bindings')
            status = reply.get('status') if isinstance(reply, dict) else None
        if status == 'ready':
            # get_img_info blocks while ready. Leave the operator's stopped PXE network alone.
            return dict(result, status='deferred', reason='iVentoy is ready; image bindings require running PXE')
        if status != 'running':
            raise RuntimeError('iVentoy must report running or ready to verify enabled PXE bindings')
        if view is None:
            view = self.native_view(True)
        images = view.get('images') if isinstance(view, dict) else None
        if not isinstance(images, dict):
            raise RuntimeError('Running iVentoy did not provide its native image bindings')
        for entry in enabled:
            script, injection = self.prepared_bindings(entry)
            image = images.get(entry['iso'])
            if not isinstance(image, dict):
                raise RuntimeError('Native image missing for enabled PXE entry ' + entry['id'])
            # The controller stores root-relative paths. Its binding screen and the native
            # image API use full host paths for the selected script and injection.
            scripts = image.get('auto_scripts')
            if not isinstance(scripts, list) or str(self.root/script) not in scripts:
                raise RuntimeError('Prepared auto-install script is not bound to enabled PXE entry ' + entry['id'])
            if injection and image.get('injection') != str(self.root/injection):
                raise RuntimeError('Prepared injection is not bound to enabled PXE entry ' + entry['id'])
        return dict(result, status='verified', checked=len(enabled))

    def backup_native(self, network):
        # Native config writes are not atomic. A quick service rollback can
        # interrupt a save and make the next start silently use factory defaults.
        path = real(self.root/'data/config.dat')
        saved = self.dir/'backup/native-config.dat'
        st = path.stat()
        before = digest(path)
        view = self.native_view(network['status'] == 'running')
        bindings = self.native_bindings(read(self.state).get('pxe_entries') or [], network['status'], view)
        replace(saved, path.read_bytes())
        if digest(saved) != before or digest(path) != before:
            raise ValueError('Native configuration changed during backup')
        save(self.dir/'backup/native.json', dict(sha256=before, uid=st.st_uid,
             gid=st.st_gid, mode=st.st_mode & 0o777, view=view, bindings=bindings))

    def verified_native_backup(self):
        record = read(self.dir/'backup/native.json')
        saved = real(self.dir/'backup/native-config.dat')
        view = record.get('view')
        if (not isinstance(view, dict) or 'config' not in view or
                ('images' in view and not isinstance(view['images'], dict)) or
                not (0 <= record['mode'] <= 0o777 and record['uid'] >= 0 and record['gid'] >= 0) or
                digest(saved) != record['sha256']):
            raise ValueError('Native configuration backup integrity check failed')
        return record, saved

    def restore_native_file(self):
        record, saved = self.verified_native_backup()
        target = real(self.root/'data/config.dat')
        replace(target, saved.read_bytes())
        os.chown(target, record['uid'], record['gid'])
        os.chmod(target, record['mode'])

    def audit_native(self, restoring=False):
        record, _ = self.verified_native_backup()
        expected = record['view']
        # get_img_info blocks while ready, so preserve its on-disk configuration
        # without starting a server that the operator intentionally stopped.
        online = 'images' in expected
        view = self.native_view(online)
        if view != expected:
            raise RuntimeError('Native settings or image bindings changed after restart')
        if not restoring:
            return self.native_bindings(read(self.state).get('pxe_entries') or [], 'running' if online else 'ready', view)

    def stage(self):
        baseline = self.baseline()
        original = read(self.state)
        bindings = self.native_bindings(original.get('pxe_entries') or [], staging=True)
        previous_size = 0
        for entry in original.get('pxe_entries') or []:
            prep = entry.get('preparation')
            if not prep:
                raise ValueError('Prepare and bind new entries before staging a common release')
            directory = Path(prep['script_path']).parent
            previous_size += sum(child(self.root, str(directory/name)).stat().st_size for name in prep['files'])
        # ISO files are hard-linked. The bytes here are for regenerated
        # scripts, setup copies (.run/.deb/.rpm), and growth over the previous bundle.
        require_resources([(self.base, previous_size * 2 + real(self.args.candidate).stat().st_size + (200 << 20))], 2 << 30)
        self.dir.mkdir(mode=0o700)
        (self.dir/'.release-owned').write_text('ventoy-center release schema 1\n')
        stage = self.dir / 'stage'
        for name in ('data', 'iventoy/iso', 'iventoy/data', 'iventoy/user/scripts'):
            (stage / name).mkdir(parents=True, exist_ok=True)
        shutil.copy2(real(self.args.candidate), self.dir / 'ventoy-center')
        os.chmod(self.dir / 'ventoy-center', 0o700)
        cfg = dict(self.cfg)
        cfg.update(listen='127.0.0.1:%d' % self.args.port, data_dir=str(stage/'data'),
                   iso_dir=str(stage/'iventoy/iso'), iventoy_root=str(stage/'iventoy'))
        # The installed server's URL/CA/client capability remain unchanged.
        state = dict(original, jobs=[], machines=[], pxe_tickets=[])
        state['pxe_entries'] = json.loads(json.dumps(original.get('pxe_entries') or []))
        for e in state['pxe_entries']:
            e.pop('preparation', None)
            e['enabled'] = False
            src = child(self.root/'iso', e['iso'])
            dst = child(stage/'iventoy/iso', e['iso'])
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.link(str(src), str(dst))
        (stage/'iventoy/data/iventoy.dat').write_text('Isolated release preparation\n')
        save(stage/'config.json', cfg)
        save(stage/'data/state.json', state)
        with (self.dir/'stage.log').open('wb') as log:
            proc = subprocess.Popen([str(self.dir/'ventoy-center'), 'stage', '--config', str(stage/'config.json')], stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(100):
                    try:
                        version = json.loads(self.api('/healthz', port=self.args.port))['version']
                        break
                    except Exception:
                        if proc.poll() is not None:
                            raise RuntimeError('Staging controller exited; inspect stage.log')
                        time.sleep(.2)
                else:
                    raise RuntimeError('Staging controller did not become ready')
                setup_deb = self.api('/api/linux-manual-setup?format=deb', port=self.args.port)
                replace(self.dir/'ventoy-linux-setup.deb', setup_deb, 0o600)
                setup_rpm = self.api('/api/linux-manual-setup?format=rpm', port=self.args.port)
                replace(self.dir/'ventoy-linux-setup.rpm', setup_rpm, 0o600)
                for i, e in enumerate(state['pxe_entries']):
                    self.api('/api/pxe/entries/'+e['id']+'/prepare', {}, self.args.port)
                    print('Prepared %d/%d' % (i+1, len(state['pxe_entries'])), flush=True)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        entries = read(stage/'data/state.json').get('pxe_entries') or []
        files = {
            'ventoy-center': digest(self.dir/'ventoy-center'),
            'ventoy-linux-setup.deb': digest(self.dir/'ventoy-linux-setup.deb'),
            'ventoy-linux-setup.rpm': digest(self.dir/'ventoy-linux-setup.rpm'),
        }
        for e in entries:
            prep = e['preparation']
            old = next(x for x in original['pxe_entries'] if x['id'] == e['id'])
            previous = old.get('preparation')
            if not previous or prep['script_path'] != previous['script_path'] or prep['iso_path'] != 'iso/'+e['iso']:
                raise ValueError('Release requires existing shared, bound entries')
            if set(prep['files']) != set(previous['files']):
                raise ValueError('Entry filenames changed; migrate bindings separately')
            for name, checksum in prep['files'].items():
                src = child(stage/'iventoy', str(Path(prep['script_path']).parent / name))
                if digest(src) != checksum:
                    raise ValueError('Prepared checksum mismatch')
                files[str(src.relative_to(self.dir))] = checksum
                if name.endswith('.tar.gz'):
                    profile = e.get('profile', '')
                    if profile.startswith(('ubuntu-', 'debian-')):
                        expected_ext, unexpected_ext = 'deb', 'rpm'
                        expected_pkg = setup_deb
                    elif profile.startswith(('centos-', 'rocky-', 'almalinux-', 'rhel-')):
                        expected_ext, unexpected_ext = 'rpm', 'deb'
                        expected_pkg = setup_rpm
                    else:
                        raise ValueError('Unsupported Linux profile for preload setup verification: ' + str(profile))
                    with tarfile.open(str(src)) as archive:
                        names = archive.getnames()
                        if 'ventoy-manual-preload/ventoy-linux-setup.run' in names:
                            raise ValueError('Legacy .run setup unexpectedly present in preload injection')
                        if ('ventoy-manual-preload/ventoy-linux-setup.' + unexpected_ext) in names:
                            raise ValueError('Mismatched native setup package present in preload injection')
                        member = 'ventoy-manual-preload/ventoy-linux-setup.' + expected_ext
                        if member not in names:
                            raise ValueError('Preloaded native setup package missing: ' + member)
                        f = archive.extractfile(member)
                        if f.read() != expected_pkg:
                            raise ValueError('Preloaded native setup differs from release')
                        if 'ventoy-manual-preload/setup.sha256' not in names:
                            raise ValueError('Preloaded setup.sha256 missing')
                        sf = archive.extractfile('ventoy-manual-preload/setup.sha256')
                        expected_sum = '%s  ventoy-linux-setup.%s' % (hashlib.sha256(expected_pkg).hexdigest(), expected_ext)
                        if sf is None or sf.read().decode('utf-8').strip() != expected_sum:
                            raise ValueError('Preloaded setup.sha256 mismatch')
        manifest = dict(schema=1, name=self.args.name, version=version, created=datetime.datetime.utcnow().isoformat()+'Z',
                        source_commit=self.args.commit, files=files, entries=entries, config_sha256=digest(self.cfgpath),
                         baseline=baseline, previous_version=baseline['version'], entry_count=len(entries), native_bindings=bindings)
        if self.baseline() != baseline:
            raise ValueError('Production release changed during staging; restage')
        save(self.dir/'manifest.json', manifest)
        self.verify()
        print('STAGED: %s (native bindings: %s)' % (self.dir, bindings['status']), flush=True)

    def verify(self):
        m = read(self.dir/'manifest.json')
        if m.get('name') != self.args.name or m.get('schema') != 1:
            raise ValueError('Invalid release manifest')
        for name, value in m['files'].items():
            if digest(child(self.dir, name)) != value:
                raise ValueError('Release file changed: '+name)
        self.verify_media(m)
        return m

    def verify_media(self, m):
        entries = read(self.state).get('pxe_entries') or []
        enabled = {e['id']: e for e in entries if e.get('enabled')}
        keys = {(e['id'], e['iso'], e['profile']) for e in entries}
        if (len(keys) != len(entries) or len(keys) != len(m['entries']) or
                keys != {(e['id'], e['iso'], e['profile']) for e in m['entries']}):
            raise ValueError('Production entry inventory changed; restage')
        for e in m['entries']:
            if e['id'] in enabled and self.prepared_bindings(enabled[e['id']]) != self.prepared_bindings(e):
                raise ValueError('Enabled PXE binding paths changed since staging; restage')
            iso = child(self.root/'iso', e['iso']).stat()
            staged = child(self.dir/'stage/iventoy/iso', e['iso']).stat()
            prep = e['preparation']
            if (not os.path.samestat(iso, staged) or iso.st_size != prep.get('source_size') or
                    iso.st_mtime_ns != rfc3339_ns(prep.get('source_modified'))):
                raise ValueError('ISO changed since staging')

    def mappings(self, m):
        result = [(self.dir/'ventoy-center', self.binary)]
        for pkg in ('ventoy-linux-setup.run', 'ventoy-linux-setup.deb', 'ventoy-linux-setup.rpm'):
            if pkg in m.get('files', {}):
                result.append((self.dir/pkg, real(Path(self.cfg['software_dir'])/pkg)))
        for e in m['entries']:
            folder = Path(e['preparation']['script_path']).parent
            for name in e['preparation']['files']:
                result.append((child(self.dir/'stage/iventoy', str(folder/name)), child(self.root, str(folder/name))))
        return result

    def optional_package_targets(self):
        return {str(real(Path(self.cfg['software_dir'])/pkg)) for pkg in ('ventoy-linux-setup.run', 'ventoy-linux-setup.deb', 'ventoy-linux-setup.rpm')}

    def retired_legacy_targets(self, m):
        if 'ventoy-linux-setup.run' in m.get('files', {}):
            return []
        return [real(Path(self.cfg['software_dir'])/'ventoy-linux-setup.run')]

    def activate(self):
        self.check_pending()
        m = self.verify()
        self.idle()
        if digest(self.cfgpath) != m['config_sha256']:
            raise ValueError('Production configuration changed; restage')
        baseline = self.baseline()
        if m['previous_version'] != baseline['version'] or m.get('baseline', baseline) != baseline:
            raise ValueError('Production release differs from the staged predecessor; restage')
        targets = self.mappings(m)
        optional_new = self.optional_package_targets()
        retired_targets = self.retired_legacy_targets(m)
        current = [dst.stat().st_size if dst.exists() else 0 for _, dst in targets]
        retired_sizes = [p.stat().st_size if p.exists() else 0 for p in retired_targets]
        native_size = (self.root/'data/config.dat').stat().st_size
        state_size = self.state.stat().st_size
        # Back up each live file, then leave room for temporary replacements
        # and for the larger of the current and candidate versions on rollback.
        replacements = [(dst.parent, max(old, src.stat().st_size)) for (src, dst), old in zip(targets, current)]
        replacements.extend([(p.parent, sz) for p, sz in zip(retired_targets, retired_sizes) if sz])
        replacements.extend([(self.data, state_size * 2), (self.root/'data', native_size)])
        memory = max(1 << 30, 2 * max(current + retired_sizes + [src.stat().st_size for src, _ in targets]) + (256 << 20))
        require_resources([(self.dir, sum(current) + sum(retired_sizes) + native_size + state_size)] + replacements, memory)
        if not self.args.apply:
            bindings = self.native_bindings(read(self.state).get('pxe_entries') or [])
            print(json.dumps(dict(action='activate', version=m['version'], entries=m['entry_count'], native_bindings=bindings, idle=True, apply=False)))
            return
        backup = self.dir/'backup'
        transaction_path = self.dir/'transaction.json'
        previous_transaction = read(transaction_path) if transaction_path.exists() else {}
        if previous_transaction.get('state') not in (None, 'rolled-back'):
            raise ValueError('Release already has an activation transaction')
        if backup.exists():
            # A pre-stop failure can leave a partial backup. Never write into
            # a previous attempt or discard its evidence.
            retired = self.dir/('backup.previous-' + uuid.uuid4().hex)
            backup.rename(retired)
            if transaction_path.exists():
                transaction_path.rename(retired/'transaction.json')
        backup.mkdir(mode=0o700)
        state_raw = self.state.read_bytes()
        state = json.loads(state_raw)
        records = []
        for i, (_, target) in enumerate(targets):
            real(target)
            if not target.exists():
                if str(target) not in optional_new:
                    raise FileNotFoundError(str(target))
                records.append(dict(target=str(target), existed=False))
                continue
            with target.open('rb') as source, (backup/str(i)).open('xb') as saved:
                shutil.copyfileobj(source, saved)
                saved.flush()
                os.fsync(saved.fileno())
            st = target.stat()
            saved_hash = digest(backup/str(i))
            if digest(target) != saved_hash:
                raise ValueError('Managed file changed during backup')
            records.append(dict(target=str(target), saved=str(i), sha256=saved_hash, uid=st.st_uid, gid=st.st_gid, mode=st.st_mode & 0o777))
        backed_up_retired = {}
        for j, legacy in enumerate(retired_targets):
            real(legacy)
            if not legacy.exists():
                continue
            slot = 'retired-' + str(j)
            with legacy.open('rb') as source, (backup/slot).open('xb') as saved:
                shutil.copyfileobj(source, saved)
                saved.flush()
                os.fsync(saved.fileno())
            st = legacy.stat()
            saved_hash = digest(backup/slot)
            if digest(legacy) != saved_hash:
                raise ValueError('Managed legacy file changed during backup')
            backed_up_retired[str(legacy)] = saved_hash
            records.append(dict(target=str(legacy), saved=slot, sha256=saved_hash, uid=st.st_uid, gid=st.st_gid, mode=st.st_mode & 0o777, retired=True))
        save(backup/'entries.json', state.get('pxe_entries') or [])
        save(backup/'files.json', records)
        old_public = self.data/'release-status.json'
        save(backup/'release-status.json', read(old_public) if old_public.exists() else {})
        network = self.network_snapshot()
        network['healthy_ipv6'] = [name for name in ('controller', 'installer-cache')
                                   if self.ipv6_healthy(name, baseline['version'])]
        save(backup/'network.json', network)
        self.backup_native(network)
        transaction_id = uuid.uuid4().hex
        save(backup/'predecessor.json', dict(transaction_id=transaction_id, baseline=baseline))
        metadata = {name: digest(backup/name) for name in self.backup_metadata}
        transaction = dict(state='activating', phase='stopping', version=m['version'],
                           transaction_id=transaction_id, backup_sha256=metadata,
                           manifest_sha256=digest(self.dir/'manifest.json'))
        self.verified_backup(m, transaction)
        self.idle()
        require_resources(replacements, memory)
        if self.state.read_bytes() != state_raw or self.baseline() != baseline:
            raise ValueError('State changed during backup; publication deferred')
        if digest(self.root/'data/config.dat') != read(backup/'native.json')['sha256']:
            raise ValueError('Native configuration changed before stop; publication deferred')
        self.verify_media(m)
        save(transaction_path, transaction)
        try:
            subprocess.run(['systemctl', 'stop', 'iventoy.service', 'ventoy-center.service'], check=True)
            if self.state.read_bytes() != state_raw:
                raise ValueError('State changed during stop')
            self.verify_media(m)
            transaction['phase'] = 'replacing'
            save(transaction_path, transaction)
            self.restore_native_file()
            for src, target in targets:
                replace(target, src.read_bytes())
            for legacy in retired_targets:
                real(legacy)
                if legacy.exists():
                    expected_hash = backed_up_retired.get(str(legacy))
                    if expected_hash is None or digest(legacy) != expected_hash:
                        raise ValueError('Retired legacy file changed since backup: ' + str(legacy))
                    legacy.unlink()
                    directory = os.open(str(legacy.parent), os.O_DIRECTORY | os.O_RDONLY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
            # The manager hashes the actual tools copies as its service account.
            # Retain root ownership; grant only its state-file group read access.
            # Original owner/mode are recorded above and restored on rollback.
            state_gid = self.state.stat().st_gid
            for pkg, mode in (('ventoy-linux-setup.run', 0o740), ('ventoy-linux-setup.deb', 0o640), ('ventoy-linux-setup.rpm', 0o640)):
                if pkg in m.get('files', {}):
                    pkg_path = real(Path(self.cfg['software_dir'])/pkg)
                    os.chown(pkg_path, pkg_path.stat().st_uid, state_gid)
                    os.chmod(pkg_path, mode)
            staged = {e['id']: e for e in m['entries']}
            for e in state.get('pxe_entries') or []:
                e['preparation'] = staged[e['id']]['preparation']
                e['preparation']['root'] = str(self.root)
            replace(self.state, (json.dumps(state, indent=2)+'\n').encode())
            public = dict(name=m['name'], version=m['version'], previous_version=baseline['version'],
                          transaction_id=transaction_id,
                          source_commit=m['source_commit'], published=datetime.datetime.utcnow().isoformat()+'Z',
                          binary_sha256=m['files']['ventoy-center'],
                          entry_count=m['entry_count'], rollback_available=True, physical_acceptance='pending')
            if 'ventoy-linux-setup.run' in m['files']:
                public['setup_sha256'] = m['files']['ventoy-linux-setup.run']
            if 'ventoy-linux-setup.deb' in m['files']:
                public['deb_sha256'] = m['files']['ventoy-linux-setup.deb']
            if 'ventoy-linux-setup.rpm' in m['files']:
                public['rpm_sha256'] = m['files']['ventoy-linux-setup.rpm']
            transaction['phase'] = 'validating'
            save(transaction_path, transaction)
            # Complete all controller and file checks before allowing new
            # media clients. Native image bindings can be read only when PXE runs.
            subprocess.run(['systemctl', 'start', 'ventoy-center.service'], check=True)
            self.healthy(m['version'], ('ventoy-center.service',))
            self.verify_ipv6_health(network, m['version'])
            for src, target in targets:
                if digest(src) != digest(target):
                    raise ValueError('Published file mismatch')
            for legacy in retired_targets:
                if legacy.exists() or legacy.is_symlink():
                    raise ValueError('Retired legacy file still present after publication: ' + str(legacy))
            self.audit_published(m['entry_count'])
            subprocess.run(['systemctl', 'start', 'iventoy.service'], check=True)
            self.restore_network(network)
            public['native_bindings'] = self.audit_native()
            self.healthy(m['version'])
            self.verify_ipv6_health(network, m['version'])
            save(old_public, public)
            st = self.state.stat()
            os.chown(old_public, st.st_uid, st.st_gid)
            transaction.update(public, state='published', phase='complete')
            save(transaction_path, transaction)
            print('PUBLISHED %s (native bindings: %s)' % (m['version'], public['native_bindings']['status']), flush=True)
        except Exception:
            self.rollback_transaction(m, read(transaction_path), apply=True)
            raise

    backup_metadata = ('files.json', 'entries.json', 'release-status.json', 'network.json', 'native.json', 'predecessor.json')

    def verified_backup(self, m, transaction):
        backup = self.dir/'backup'
        sums = transaction.get('backup_sha256')
        if sums is not None:
            if set(sums) != set(self.backup_metadata) or any(digest(child(backup, name)) != value for name, value in sums.items()):
                raise ValueError('Backup metadata integrity check failed')
        records = read(backup/'files.json')
        allowed = {str(dst) for _, dst in self.mappings(m)}
        optional_new = self.optional_package_targets()
        allowed_retired = {str(p) for p in self.retired_legacy_targets(m)}
        active_records = [r for r in records if not r.get('retired')]
        retired_records = [r for r in records if r.get('retired')]
        saved_hashes = {r['target']: r.get('sha256') for r in active_records}
        if len(active_records) != len(allowed) or set(saved_hashes) != allowed:
            raise ValueError('Backup destinations differ from managed release')
        if any(r['target'] not in allowed_retired for r in retired_records) or len({r['target'] for r in retired_records}) != len(retired_records):
            raise ValueError('Invalid retired backup target')
        for r in records:
            if r.get('existed', True) is False:
                if r.get('retired') or r['target'] not in optional_new or 'saved' in r or 'sha256' in r:
                    raise ValueError('Invalid non-existent backup target')
                continue
            if digest(child(backup, r['saved'])) != r['sha256']:
                raise ValueError('Backup integrity check failed')
            if not (0 <= r['mode'] <= 0o777 and r['uid'] >= 0 and r['gid'] >= 0):
                raise ValueError('Invalid backup file ownership or mode')
        self.verified_native_backup()
        entries = read(backup/'entries.json')
        previous = {e['id']: e for e in entries}
        if (len(entries) != len(previous) or
                {(e['id'], e['iso'], e['profile']) for e in entries} !=
                {(e['id'], e['iso'], e['profile']) for e in m['entries']}):
            raise ValueError('Backup entry inventory differs from staged release')
        for e in m['entries']:
            prep = previous[e['id']].get('preparation') or {}
            if (prep.get('script_path') != e['preparation']['script_path'] or
                    set(prep.get('files', {})) != set(e['preparation']['files'])):
                raise ValueError('Backup entry bindings differ from managed files')
            folder = Path(prep['script_path']).parent
            for name, checksum in prep['files'].items():
                if saved_hashes[str(child(self.root, str(folder/name)))] != checksum:
                    raise ValueError('Backup entry checksum differs from its saved file')
        status = read(backup/'release-status.json')
        binary = next(r['sha256'] for r in records if r['target'] == str(self.binary))
        version = status.get('version', m['previous_version'])
        if status.get('binary_sha256', binary) != binary:
            raise ValueError('Predecessor binary differs from its backed-up release status')
        if sums is not None:
            pred = read(backup/'predecessor.json')
            if (pred['transaction_id'] != transaction.get('transaction_id') or
                    pred['baseline']['binary_sha256'] != binary or pred['baseline']['version'] != version):
                raise ValueError('Backup belongs to a different predecessor or transaction')
        network = read(backup/'network.json')
        if network.get('status') not in ('running', 'ready') or (network['status'] == 'running' and not network.get('start')):
            raise ValueError('Invalid backed-up network state')
        return records, previous, status, binary, version, network

    def start_previous(self, network, version):
        subprocess.run(['systemctl', 'start', 'ventoy-center.service', 'iventoy.service'], check=True)
        self.restore_network(network)
        self.healthy(version)
        self.verify_ipv6_health(network, version)

    def rollback_transaction(self, m, transaction, apply):
        if ('manifest_sha256' in transaction and
                transaction['manifest_sha256'] != digest(self.dir/'manifest.json')):
            raise ValueError('Release manifest differs from the activation transaction')
        current = self.public_status()
        owned = (current.get('name') == m['name'] and current.get('version') == m['version'] and
                 current.get('binary_sha256') == m['files']['ventoy-center'] and
                 current.get('transaction_id') == transaction.get('transaction_id'))
        interrupted = transaction.get('state') in ('activating', 'rolling-back')
        if not interrupted and (transaction.get('state') != 'published' or not owned):
            raise ValueError('Rollback only applies to the currently published release')
        records, previous, status, binary, version, network = self.verified_backup(m, transaction)
        current_binary = digest(self.binary)
        if (not owned and current != status or current_binary != m['files']['ventoy-center']
                and not (interrupted and current_binary == binary)):
            raise ValueError('Rollback only applies to the currently published release or its interrupted transaction')
        untouched = transaction.get('state') == 'activating' and transaction.get('phase') == 'stopping'
        if untouched and (current != status or current_binary != binary):
            raise ValueError('Live release differs from predecessor before replacement')
        if not untouched:
            state = read(self.state)
            self.check_restore_inventory(previous, state)
            self.prepare_rollback_state(state, version, apply=False)
            # During final native validation the network may already have
            # accepted clients. Leave their services running for a later retry.
            self.idle()
        if not apply:
            print('Rollback verified; add --apply to restore '+version)
            return
        transaction_path = self.dir/'transaction.json'
        if untouched:
            active = subprocess.check_output(['systemctl', 'show', '-p', 'ActiveState', 'iventoy.service'],
                                             universal_newlines=True).strip()
            if active in ('ActiveState=inactive', 'ActiveState=failed'):
                # iVentoy may have been interrupted while flushing config.dat.
                self.restore_native_file()
            self.start_previous(network, version)
            transaction.update(state='rolled-back', version=version)
            save(transaction_path, transaction)
            return
        transaction.update(state='rolling-back')
        save(transaction_path, transaction)
        try:
            subprocess.run(['systemctl', 'stop', 'iventoy.service', 'ventoy-center.service'], check=True)
            state = read(self.state)
            self.check_restore_inventory(previous, state)
            self.idle()
            self.prepare_rollback_state(state, version, apply=True)
        except Exception:
            subprocess.run(['systemctl', 'start', 'ventoy-center.service', 'iventoy.service'], check=True)
            self.restore_network(network)
            raise
        for r in records:
            target = real(Path(r['target']))
            if r.get('existed', True) is False:
                try:
                    target.unlink()
                except FileNotFoundError:
                    pass
                directory = os.open(str(target.parent), os.O_DIRECTORY | os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
                continue
            replace(target, (self.dir/'backup'/r['saved']).read_bytes())
            os.chown(target, r['uid'], r['gid'])
            os.chmod(target, r['mode'])
        for e in state.get('pxe_entries') or []:
            e['preparation'] = previous[e['id']]['preparation']
        save(self.state, state)
        public = self.data/'release-status.json'
        save(public, status)
        st = self.state.stat()
        os.chown(public, st.st_uid, st.st_gid)
        self.restore_native_file()
        self.start_previous(network, version)
        self.audit_native(restoring=True)
        transaction.update(state='rolled-back', version=version)
        save(transaction_path, transaction)
        print('ROLLED_BACK '+version, flush=True)

    def prepare_rollback_state(self, state, version, apply):
        if not before_alpha73(version):
            return
        for job in state.get('jobs') or []:
            if job.get('state') == 'expired':
                # Keep expiration events, times and cleared credentials intact.
                job['state'] = 'canceled'
        archive = real(self.data/'retired-pxe-entries.json')
        history = state.get('retired_pxe_entries', [])
        if history is None:
            history = []
        if not isinstance(history, list):
            raise ValueError('Invalid retired PXE archive')
        if not history and not archive.exists():
            return
        if archive.exists() and not archive.is_file():
            raise ValueError('Retired PXE archive must be a regular file')
        saved = read(archive) if archive.exists() else {'schema': 1, 'entries': []}
        if (not isinstance(saved, dict) or set(saved) != {'schema', 'entries'} or
                type(saved['schema']) is not int or saved['schema'] != 1 or
                not isinstance(saved['entries'], list)):
            raise ValueError('Invalid retired PXE archive')
        active = {e['id'] for e in state.get('pxe_entries') or []}
        merged = {}
        for entry in saved['entries'] + history:
            self.check_retired_entry(entry)
            key = entry['id']
            if key in active or (key in merged and merged[key] != entry):
                raise ValueError('Conflicting retired PXE archive entry: ' + key)
            merged[key] = entry
        if apply:
            # Set the service's owner and mode on the temporary inode before
            # publishing it. Either controller can restart after an interruption.
            save(archive, {'schema': 1, 'entries': list(merged.values())}, metadata=self.state.stat())
        state.pop('retired_pxe_entries', None)

    @staticmethod
    def check_retired_entry(entry):
        # Keep this schema readable by Go's strict RetiredPXEEntry decoder.
        strings = {'id', 'label', 'profile', 'iso', 'disk_policy'}
        fields = strings | {'enabled', 'created', 'preparation', 'retired_at'}
        if (not isinstance(entry, dict) or set(entry) - fields or
                any(not isinstance(entry[k], str) for k in strings.intersection(entry)) or
                not re.fullmatch(r'[0-9a-f]{24}', entry.get('id', '')) or
                entry.get('enabled', False) is not False or not isinstance(entry.get('preparation'), dict)):
            raise ValueError('Invalid retired PXE archive entry')
        prep = entry['preparation']
        strings = {'release', 'setup_sha256', 'root', 'iso_path', 'script_path'}
        fields = strings | {'prepared_at', 'source_modified', 'source_size', 'files'}
        size = prep.get('source_size', 0)
        checksums = prep.get('files')
        if (set(prep) - fields or any(not isinstance(prep[k], str) for k in strings.intersection(prep)) or
                type(size) is not int or not -(2**63) <= size < 2**63 or
                checksums is not None and (not isinstance(checksums, dict) or
                                           any(not isinstance(v, str) for v in checksums.values()))):
            raise ValueError('Invalid retired PXE archive preparation')
        if rfc3339_ns(entry.get('retired_at')) == rfc3339_ns('0001-01-01T00:00:00Z'):
            raise ValueError('Invalid retired PXE archive retirement time')
        for value in (entry.get('created'), prep.get('prepared_at'), prep.get('source_modified')):
            if value is not None:
                rfc3339_ns(value)

    @staticmethod
    def check_restore_inventory(previous, state):
        entries = state.get('pxe_entries') or []
        expected = {(e['id'], e['iso'], e['profile']) for e in previous.values()}
        if len(entries) != len(expected) or {(e['id'], e['iso'], e['profile']) for e in entries} != expected:
            raise ValueError('Entry inventory changed; do not overwrite')

    def rollback(self):
        m = read(self.dir/'manifest.json')
        if m.get('name') != self.args.name or m.get('schema') != 1:
            raise ValueError('Invalid release manifest')
        transaction = read(self.dir/'transaction.json')
        if transaction.get('state') == 'published':
            # The successor may have stopped before updating public status.
            self.check_pending()
        self.rollback_transaction(m, transaction, self.args.apply)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=['stage', 'verify', 'activate', 'rollback'])
    p.add_argument('--config', default='/var/lib/ventoy-center/config.json')
    p.add_argument('--binary', default='/usr/local/bin/ventoy-center')
    p.add_argument('--releases', required=True)
    p.add_argument('--name', required=True)
    p.add_argument('--candidate')
    p.add_argument('--commit', default='unknown')
    p.add_argument('--port', type=int, default=26190)
    p.add_argument('--apply', action='store_true')
    args = p.parse_args()
    if not 1024 <= args.port <= 65535 or (args.command == 'stage' and not args.candidate):
        p.error('stage requires --candidate; --port must be 1024..65535')
    if os.geteuid() != 0:
        p.error('Release lifecycle requires root on the center server')
    os.umask(0o077)
    release = Release(args)
    with (release.base/'release.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = getattr(release, args.command)()
        if args.command == 'verify':
            print('VERIFIED %s entries=%s' % (result['version'], result['entry_count']))


if __name__ == '__main__':
    main()
