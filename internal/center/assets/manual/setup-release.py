#!/usr/bin/env python
from __future__ import print_function
import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
sys.dont_write_bytecode = True
import software
from software import Client, HERE
from software import DownloadProgress

MAX_SETUP_BYTES = 128 * 1024 * 1024
MANUAL_STATE = '/var/lib/ventoy-center/manual-init'


def valid_byte_size(value):
    max_file = getattr(software, 'MAX_FILE', MAX_SETUP_BYTES)
    int_types = (int,) if type(max_file) is int else (int, type(max_file))
    return type(value) in int_types and 0 < value <= MAX_SETUP_BYTES


@contextlib.contextmanager
def cli_locks(action):
    if action not in ('--sync-package', '--update-package'):
        yield
        return
    import fcntl
    paths = []
    if action == '--update-package':
        paths.append(MANUAL_STATE)
    paths.append(software.STATE)
    handles = []
    try:
        for directory in paths:
            if not os.path.isdir(directory):
                os.makedirs(directory, 0o700)
            if os.path.realpath(directory) != directory:
                raise RuntimeError('Unsafe setup state directory: ' + directory)
            lock_path = os.path.join(directory, 'lock')
            if os.path.islink(lock_path):
                raise RuntimeError('Unsafe setup lock: ' + lock_path)
            handle = open(lock_path, 'a')
            handles.append(handle)
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        for handle in reversed(handles):
            handle.close()


def checksum_target(destination):
    path = destination + '.sha256'
    if os.path.lexists(path):
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError('Unsafe setup checksum sidecar')
    return path


def save_checksum(destination, digest):
    path = checksum_target(destination)
    fd, temporary = tempfile.mkstemp(prefix='.ventoy-checksum-', dir=os.path.dirname(destination))
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(('%s  %s\n' % (digest, os.path.basename(destination))).encode('utf-8'))
            f.flush()
            os.fsync(f.fileno())
        os.rename(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def fetch_release(client, require_legacy=False):
    response = client.get('setup-release', {})
    try:
        raw = response.read(32769)
    finally:
        response.close()
    if len(raw) > 32768:
        raise RuntimeError('Release metadata too large')
    release = json.loads(raw.decode('utf-8'))
    if not isinstance(release, dict) or not isinstance(release.get('version'), str if sys.version_info[0] >= 3 else basestring) or not release.get('version'):
        raise RuntimeError('Invalid setup release metadata')
    if require_legacy:
        if not re.match(r'^[a-f0-9]{64}\Z', release.get('sha256', '')) or not valid_byte_size(release.get('bytes')):
            raise RuntimeError('Invalid setup release metadata')
    return release


def load_client():
    with open(os.path.join(HERE, 'software-client.json')) as f:
        config = json.load(f)
    if not config.get('enabled'):
        raise RuntimeError('Central setup distribution is not configured')
    return Client(config)


def package_release_info(release, family):
    packages = release.get('packages')
    if not isinstance(packages, dict) or not isinstance(packages.get(family), dict):
        raise RuntimeError('Center does not publish native %s setup packages' % family)
    pkg = packages[family]
    filename = pkg.get('filename', '')
    version = pkg.get('version', '')
    sha = pkg.get('sha256', '')
    size = pkg.get('bytes', 0)
    ext = '.' + family
    if (not software.FILENAME.match(filename) or '/' in filename or not filename.endswith(ext) or
            not filename.startswith('ventoy-linux-setup') or not re.match(r'^[A-Za-z0-9:._+~^-]+\Z', version) or
            not re.match(r'^[a-f0-9]{64}\Z', sha) or not valid_byte_size(size)):
        raise RuntimeError('Invalid setup package metadata')
    return pkg


def download_package(client, family, pkg, dest_path):
    digest, size = hashlib.sha256(), 0
    progress = DownloadProgress(pkg['filename'], pkg['bytes'])
    response = client.get('setup-release/download', {'format': family})
    try:
        with open(dest_path, 'wb') as f:
            while True:
                block = response.read(1024*1024)
                if not block:
                    break
                size += len(block)
                if size > pkg['bytes']:
                    raise RuntimeError('Setup package size changed during download')
                digest.update(block)
                f.write(block)
                progress.update(size)
            f.flush()
            os.fsync(f.fileno())
    finally:
        response.close()
    if size != pkg['bytes'] or digest.hexdigest() != pkg['sha256']:
        raise RuntimeError('Setup package checksum mismatch')


def sync_package(client, wanted, family):
    release = fetch_release(client)
    pkg = package_release_info(release, family)
    software.archive_directory()
    name = pkg['filename']
    item = dict(path=name, size=pkg['bytes'], sha256=pkg['sha256'])
    dest = os.path.join(software.ARCHIVES, name)
    records = software.read_state('archive-state.json', {})
    previous = software.archive_record(records.get(name, {}), dest)
    owned = software.owns_archive(previous, dest)
    file_id = previous.get('file_id')
    if software.archive_matches(item):
        owned = owned and previous.get('sha256') == item['sha256']
        print('FILE_VERIFIED: %s (unchanged; no download)' % dest)
    else:
        if os.path.lexists(dest) and (not owned or not software.archive_matches(previous)):
            raise RuntimeError('Archive destination was modified or is unmanaged; move the existing file aside to receive the new copy: ' + dest)
        space = os.statvfs(software.ARCHIVES)
        if space.f_bavail * space.f_frsize < item['size'] + 128*1024**2:
            raise RuntimeError('Insufficient free space for setup package: ' + name)
        fd, temp = tempfile.mkstemp(prefix='.download-', dir=software.ARCHIVES)
        os.close(fd)
        pending_saved = published = False
        try:
            download_package(client, family, pkg, temp)
            os.chmod(temp, 0o600)
            pending = dict(item, managed=True, file_id=software.archive_identity(temp))
            records[name] = dict(previous or dict(item, managed=False), pending=pending)
            software.save_json(records, 'archive-state.json')
            pending_saved = True
            if os.path.lexists(dest):
                if not software.owns_archive(previous, dest) or not software.archive_matches(previous):
                    raise RuntimeError('Archive destination changed during download; preserved: ' + dest)
                software.atomic_replace(temp, dest)
            else:
                os.link(temp, dest)
            published = True
            software.sync_directory(software.ARCHIVES)
            owned = True
            file_id = pending['file_id']
        except Exception:
            if pending_saved and not published:
                if previous:
                    records[name] = previous
                else:
                    records.pop(name, None)
                software.save_json(records, 'archive-state.json')
            raise
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        print('FILE_SAVED: %s (SHA-256 verified; setup package not installed)' % dest)
    record = dict(item, managed=owned)
    if owned:
        record['file_id'] = file_id
    if records.get(name) != record:
        records[name] = record
        software.save_json(records, 'archive-state.json')


CENTER_STATE = '/var/lib/ventoy-center'
CLI_BINARY = '/usr/bin/ventoy-linux-setup'


def _atomic_write_private(path, content):
    parent = os.path.dirname(path)
    if os.path.islink(parent) or not os.path.isdir(parent):
        return
    if os.path.islink(path) or os.path.isdir(path):
        raise RuntimeError('Refusing unsafe setup checksum path: ' + path)
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', dir=parent)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, content.encode('utf-8'))
        os.fsync(fd)
        os.close(fd)
        fd = None
        software.atomic_replace(tmp, path)
        software.sync_directory(parent)
    finally:
        if fd is not None:
            os.close(fd)
        if os.path.exists(tmp):
            os.unlink(tmp)


def record_packaged_cli_checksum():
    if os.path.islink(CLI_BINARY) or not os.path.isfile(CLI_BINARY):
        return
    h = hashlib.sha256()
    with open(CLI_BINARY, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    cli_sha = h.hexdigest()
    if os.path.islink(CENTER_STATE):
        return
    if not os.path.isdir(CENTER_STATE):
        return
    _atomic_write_private(os.path.join(CENTER_STATE, 'setup-cli.sha256'),
                          cli_sha + '  /usr/bin/ventoy-linux-setup\n')
    marker = os.path.join(CENTER_STATE, 'manual-setup-preloaded')
    if os.path.isfile(marker) and not os.path.islink(marker):
        with open(marker, 'r') as f:
            lines = f.read().splitlines()
        if lines and lines[0] == 'PRELOADED_ONLY':
            updated = False
            out = []
            for line in lines:
                if line.startswith('cli_sha256='):
                    out.append('cli_sha256=' + cli_sha)
                    updated = True
                else:
                    out.append(line)
            if not updated:
                out.append('cli_sha256=' + cli_sha)
            _atomic_write_private(marker, '\n'.join(out) + '\n')


def update_package(client, wanted, family, check_only=False):
    release = fetch_release(client)
    pkg = package_release_info(release, family)
    with open(os.path.join(HERE, 'VERSION')) as f:
        current_ver = f.read().strip()
    pkg_arch = 'all' if family == 'deb' else 'noarch'
    current = software.installed(family)
    installed_ver = software.current_version(
        current, dict(name='ventoy-linux-setup', arch=pkg_arch, target_arch=wanted['arch']), family)
    print('SETUP_VERSION: local=%s center=%s' % (current_ver, release['version']))
    print('SETUP_PACKAGE: format=%s installed=%s center=%s file=%s' % (
        family, installed_ver or 'not-installed', pkg['version'], pkg['filename']))
    applied = '/var/lib/ventoy-center/manual-init/applied-version'
    if os.path.isfile(applied):
        with open(applied) as f:
            print('SETUP_APPLIED_VERSION: %s (last checked system configuration)' % f.read(128).strip())
    else:
        print('SETUP_APPLIED_VERSION: not recorded; installing the package alone does not apply configuration')
    if check_only:
        print('Use --upgrade to update and apply; --update-setup updates the package only, without applying configuration.')
        return False
    if installed_ver is not None and software.compare_versions(installed_ver, pkg['version'], family) >= 0:
        print('SETUP_CURRENT: ventoy-linux-setup %s is already at or newer than center %s' % (
            installed_ver, pkg['version']))
        return False
    work = tempfile.mkdtemp(prefix='ventoy-setup-pkg-', dir=software.STAGING)
    try:
        pkg_path = os.path.join(work, pkg['filename'])
        download_package(client, family, pkg, pkg_path)
        meta = software.metadata(pkg_path, family, wanted['arch'])
        if meta['name'] != 'ventoy-linux-setup' or meta['arch'] != pkg_arch or meta['version'] != pkg['version']:
            raise RuntimeError('Downloaded setup package metadata mismatch: %s %s %s' % (
                meta['name'], meta['version'], meta['arch']))
        old_mask = os.umask(0o022)
        try:
            if family == 'deb':
                software.run(['dpkg', '--no-act', '-i', pkg_path], echo=True)
                software.run(['dpkg', '-i', '--force-confold', pkg_path], echo=True)
            else:
                software.run(['rpm', '-U', '--test', pkg_path], echo=True)
                software.run_rpm_transaction(['rpm', '-Uv', '--percent', pkg_path], before=current)
        finally:
            os.umask(old_mask)
        after = software.installed(family)
        new_ver = software.current_version(
            after, dict(name='ventoy-linux-setup', arch=pkg_arch, target_arch=wanted['arch']), family)
        if new_ver is None or software.compare_versions(new_ver, pkg['version'], family) < 0:
            raise RuntimeError('Setup package installation verification failed')
        record_packaged_cli_checksum()
        print('SETUP_UPDATED: ventoy-linux-setup %s (%s); run ventoy-linux-setup when ready.' % (
            release['version'], pkg['version']))
        return True
    finally:
        shutil.rmtree(work)


def execute(action, destination=None):
    if action in ('--check-version-package', '--update-package', '--sync-package'):
        wanted = software.target()
        family = 'deb' if wanted['os'] in ('ubuntu', 'debian') else 'rpm'
        client = load_client()
        if action == '--sync-package':
            sync_package(client, wanted, family)
            return
        update_package(client, wanted, family, check_only=(action == '--check-version-package'))
        return
    if action not in ('--check-version', '--update-setup'):
        raise ValueError('Unknown setup release action')
    client = load_client()
    release = fetch_release(client, require_legacy=True)
    with open(os.path.join(HERE, 'VERSION')) as f:
        current = f.read().strip()
    print('SETUP_VERSION: local=%s center=%s' % (current, release['version']))
    applied = '/var/lib/ventoy-center/manual-init/applied-version'
    if os.path.isfile(applied):
        with open(applied) as f:
            print('SETUP_APPLIED_VERSION: %s (last checked system configuration)' % f.read(128).strip())
    else:
        print('SETUP_APPLIED_VERSION: not recorded; downloading alone does not apply configuration')
    if action == '--check-version':
        print('Use --upgrade to update and apply; --update-setup downloads only, without execution.')
        return
    destination = os.path.abspath(destination)
    if os.path.realpath(destination) != destination:
        raise RuntimeError('Refusing a symlink setup destination')
    before = os.stat(destination)
    if not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_mode & 0o022:
        raise RuntimeError('Setup file must be root-owned and not writable by other users')
    checksum_target(destination)
    with open(destination, 'rb') as f:
        original = f.read(MAX_SETUP_BYTES+1)
    if len(original) > MAX_SETUP_BYTES:
        raise RuntimeError('Original runner exceeds size limit')
    if hashlib.sha256(original).hexdigest() == release['sha256']:
        # File-transfer clients commonly save a runner as 0600. Invoking it
        # through bash must repair direct ./ execution even without a download.
        os.chmod(destination, 0o700)
        save_checksum(destination, release['sha256'])
        print('SETUP_CURRENT: this file already matches the center; executable permission and checksum verified')
        return
    fd, temporary = tempfile.mkstemp(prefix='.ventoy-setup-', dir=os.path.dirname(destination))
    try:
        h, size = hashlib.sha256(), 0
        progress = DownloadProgress('ventoy-linux-setup.run', release['bytes'])
        with os.fdopen(fd, 'wb') as f:
            response = client.get('setup-release/download', {})
            try:
                while True:
                    block = response.read(1024*1024)
                    if not block:
                        break
                    size += len(block)
                    if size > release['bytes']:
                        raise RuntimeError('Setup size changed during download')
                    h.update(block)
                    f.write(block)
                    progress.update(size)
                f.flush()
                os.fsync(f.fileno())
            finally:
                response.close()
        if size != release['bytes'] or h.hexdigest() != release['sha256']:
            raise RuntimeError('Setup checksum mismatch; original retained')
        # A concurrently replaced file must not be overwritten.
        after = os.stat(destination)
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime', 'st_mode', 'st_uid', 'st_gid')
        if os.path.realpath(destination) != destination or any(getattr(after, k) != getattr(before, k) for k in fields):
            raise RuntimeError('Setup file changed while downloading')
        with open(destination, 'rb') as f:
            if f.read() != original:
                raise RuntimeError('Setup changed while downloading')
        backup = destination+'.previous-'+hashlib.sha256(original).hexdigest()[:12]
        if not os.path.lexists(backup):
            with os.fdopen(os.open(backup, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600), 'wb') as f:
                f.write(original)
                f.flush()
                os.fsync(f.fileno())
        else:
            if os.path.islink(backup) or not os.path.isfile(backup) or os.stat(backup).st_uid != 0:
                raise RuntimeError('Unsafe previous-runner backup')
            with open(backup, 'rb') as f:
                if f.read(MAX_SETUP_BYTES+1) != original:
                    raise RuntimeError('Previous-runner backup differs from original')
        os.chmod(temporary, 0o700)
        os.rename(temporary, destination)
        save_checksum(destination, release['sha256'])
        print('SETUP_UPDATED: %s; previous copy %s; run setup again when ready.' % (release['version'], backup))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


if __name__ == '__main__':
    try:
        action = sys.argv[1]
        destination = sys.argv[2] if len(sys.argv) > 2 else None
        with cli_locks(action):
            execute(action, destination)
    except Exception as e:
        fmt = getattr(software, 'error_text', str)
        print('SETUP_UPDATE_FAILED: ' + fmt(e), file=sys.stderr)
        sys.exit(1)
