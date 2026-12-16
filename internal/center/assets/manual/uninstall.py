"""Remove software and files owned by an installed Ventoy setup."""
from __future__ import print_function

import argparse
import errno
import fcntl
import hashlib
import os
import re
import stat
import sys

sys.dont_write_bytecode = True
import software


def package_targets(current, wanted, include_legacy):
    owned = software.read_state('installed-by-setup.json', {})
    if include_legacy:
        report = software.read_state('last-result.json', {})
        if report.get('target') == wanted:
            legacy = report.get('packages', []) + [
                p for p in report.get('copy_only_packages', []) if p['name'] == 'sckoct-fyh']
            for package in legacy:
                key = package['name'] + ':' + package['arch']
                owned.setdefault(key, package['version'])
    result = []
    for key, version in sorted(owned.items()):
        name, sep, arch = key.partition(':')
        if not sep or not software.NAME.match(name) or not software.NAME.match(arch) or software.protected(name):
            raise RuntimeError('Unexpected package in setup ownership record')
        if name.startswith(('openssh', 'sudo', 'python', 'network-manager', 'NetworkManager',
                            'systemd', 'cloud-init', 'netplan', 'dhcp', 'linux-firmware')):
            print('PRESERVED_PACKAGE: %s (system policy)' % key)
            continue
        if key in current and current[key] == version:
            result.append((name, arch))
        elif key in current:
            print('PRESERVED_PACKAGE: %s (version changed outside setup)' % key)
    return result


def removal_commands(family, packages):
    if family == 'deb':
        # Use dpkg directly so dependency resolution cannot select additional
        # packages for removal. dpkg still checks reverse dependencies.
        # Architecture-independent DEBs have to be addressed without :all.
        specs = [name if arch == 'all' else name + ':' + arch for name, arch in packages]
        return ['dpkg', '--no-act', '--purge'] + specs, ['dpkg', '--purge'] + specs
    specs = [name + '.' + arch for name, arch in packages]
    return ['rpm', '-e', '--test'] + specs, ['rpm', '-e'] + specs


def unlink(path):
    try:
        os.unlink(path)
    except OSError as error:
        if error.errno != errno.ENOENT:
            raise


def remove_empty(path):
    try:
        os.rmdir(path)
    except OSError as error:
        if error.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
            raise


def managed_archives():
    if not os.path.lexists(software.ARCHIVES):
        return []
    if not os.path.isdir(software.ARCHIVES) or os.path.realpath(software.ARCHIVES) != software.ARCHIVES:
        raise RuntimeError('Unexpected tools directory; files preserved')
    result = []
    for name, item in sorted(software.read_state('archive-state.json', {}).items()):
        if (not (software.FILENAME.match(name) or software.ARCHIVE_NAME.match(name) or software.copy_name(name)) or
                name != item['path'].rsplit('/', 1)[-1]):
            raise RuntimeError('Unexpected file in setup ownership record')
        path = os.path.join(software.ARCHIVES, name)
        item = software.archive_record(item, path)
        if not software.owns_archive(item, path):
            print('PRESERVED_FILE: %s (existing file or legacy ownership unknown)' % path)
        elif software.archive_matches(item):
            result.append(item)
        elif os.path.lexists(path):
            print('PRESERVED_FILE: %s (changed since transfer)' % path)
    return result


STATE = '/var/lib/ventoy-center/manual-init'
PAYLOAD = '/opt/ventoy-manual'
SUPPORT = '/usr/local/lib/ventoy-install-support'
UNITS = '/etc/systemd/system/'
MONITORS = ('sckoc', 'sckocp', 'fyhoc')
TUNERS = ('sckoct', 'sckoctp', 'fyhoct')
PRODUCTS = set(MONITORS + TUNERS + (
    'sckoc-pub', 'sckoc-fyh', 'sckoct-pub', 'sckoct-pub-suite',
    'sckoct-fyh', 'sckoct-suite', 'sckoct-fyh-suite'))
NODE_PROGRAMS = ('fyhocsys', 'sckocstp')
NODE_CONNECTIONS = {
    'fyhocsys': '/etc/fyhocsys/node/connection.json',
    'sckocstp': '/etc/sckocstp/node/connection.json',
}
NODE_UNINSTALL_DIRS = {
    'fyhocsys': '/var/lib/fyhocsys-uninstall/node',
    'sckocstp': '/var/lib/sckocstp-uninstall/node',
}
# OSC compatibility is a persistent terminal preference, independent of setup.
OSC_PROFILE = '/etc/tmpfiles.d/20-systemd-osc-context.conf'
HOOKS = ('/etc/profile.d/ventoy-setup-completion.sh',
         '/usr/share/ventoy-setup/ventoy-setup-completion.bash')
SERVICES = ('ventoy-package-update.timer', 'ventoy-package-update.service', 'ventoy-manual-init.service', 'ventoy-fyhoc-unlock.service',
            'ventoy-install-report.timer', 'ventoy-install-report.service')


def regular(path):
    return os.path.isfile(path) and os.path.realpath(path) == path


def digest(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()


def payload_files():
    # Never recursively delete a release directory. Unknown and edited files
    # survive even when the release manifest itself still has the correct hash.
    files, folders, known = {}, set(), {}
    if not os.path.isdir(PAYLOAD) or os.path.realpath(PAYLOAD) != PAYLOAD:
        return files, folders, known
    for name in os.listdir(PAYLOAD):
        if not re.match(r'^[a-f0-9]{16}\Z', name):
            continue
        folder = os.path.join(PAYLOAD, name)
        manifest = os.path.join(folder, 'SHA256SUMS')
        if not regular(manifest) or digest(manifest)[:16] != name:
            continue
        folders.add(folder)
        files[manifest] = digest(manifest)
        with open(manifest) as f:
            for line in f:
                match = re.match(r'^([a-f0-9]{64})  (.+)$', line)
                if not match or any(p in ('', '.', '..') for p in match.group(2).split('/')):
                    raise RuntimeError('Invalid payload manifest: ' + manifest)
                sha, rel = match.groups()
                path = os.path.join(folder, rel)
                if '/' not in rel:
                    known.setdefault(rel, set()).add(sha)
                if regular(path) and digest(path) == sha:
                    files[path] = sha
                elif os.path.lexists(path):
                    print('PRESERVED_FILE: ' + path)
                parent = os.path.dirname(path)
                while parent != folder and os.path.realpath(parent) == parent:
                    folders.add(parent)
                    parent = os.path.dirname(parent)
    return files, folders, known


def runner_files(runner):
    files = {}
    for path in set(filter(None, (runner, '/root/ventoy-linux-setup.run'))):
        path = os.path.abspath(path)
        directory, name = os.path.split(path)
        if not os.path.isdir(directory) or os.path.realpath(directory) != directory:
            continue
        for entry in os.listdir(directory):
            backup = re.match(re.escape(name) + r'\.previous-([0-9a-f]{12})\Z', entry)
            if entry != name and not backup:
                continue
            candidate = os.path.join(directory, entry)
            if not regular(candidate):
                continue
            info = os.stat(candidate)
            if info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 64*1024*1024:
                continue
            with open(candidate, 'rb') as f:
                data = f.read()
            header, marker, body = data.partition(b'__VENTOY_MANUAL_ARCHIVE__\n')
            sha = hashlib.sha256(data).hexdigest()
            side = candidate + '.sha256'
            valid_side = False
            if regular(side):
                with open(side, 'rb') as f:
                    valid_side = f.read(1024) == (sha + '  ' + entry + '\n').encode('utf-8')
            if (not marker or b'Ventoy setup ' not in header or
                    hashlib.sha256(body).hexdigest().encode('ascii') not in header or
                    (backup and not sha.startswith(backup.group(1))) or
                    (not backup and not valid_side and (os.path.lexists(side) or candidate != os.path.abspath(runner or '.')))):
                print('PRESERVED_FILE: ' + candidate)
                continue
            files[candidate] = sha
            if valid_side:
                files[side] = digest(side)
    return files


def managed_files(full, runner, active=True, retained_nodes=(), preloaded=False):
    files, folders, known = payload_files() if full else ({}, set(), {})
    files.update(runner_files(runner))
    if not active and not preloaded:
        return files, folders, []
    receipts = software.read_state('setup-files.json', {}) if active else {}
    candidates = []
    retained_connections = set()
    if active:
        candidates.extend([UNITS + 'ventoy-fyhoc-unlock.service', '/etc/ventoy-center/fyhoc-unlock.key',
                           '/usr/local/lib/ventoy-center/fyhoc_unlock.py',
                           NODE_CONNECTIONS['fyhocsys'], NODE_CONNECTIONS['sckocstp']])
        retained_connections = set(NODE_CONNECTIONS[p] for p in retained_nodes if p in NODE_CONNECTIONS)
        report = software.read_state('last-result.json', {})
        if report.get('fyhoc_unlock') and regular(candidates[0]) and regular(candidates[1]):
            # Legacy releases wrote no receipts. Require the exact generated unit
            # plus the private setup key format, never a service-name match alone.
            import fyhoc_unlock
            with open(candidates[0], 'rb') as stream:
                unit = stream.read(8192)
            match = re.search(br'^ExecStart=(/[a-zA-Z0-9_./+-]+) ', unit, re.M)
            if match and unit == fyhoc_unlock.unit_text(match.group(1).decode('ascii')).encode('ascii'):
                receipts.setdefault(candidates[0], digest(candidates[0]))
                if candidates[1] == fyhoc_unlock.KEY and candidates[1] not in receipts:
                    try:
                        fyhoc_unlock.read_key()
                        receipts[candidates[1]] = digest(candidates[1])
                    except (RuntimeError, ValueError, OSError):
                        pass
        for node in report.get('node_join') or []:
            if node.get('program') in ('fyhocsys', 'sckocstp'):
                import node_join
                path = node_join.connection_path(node)
                if path not in receipts and regular(path):
                    try:
                        node_join.connection(node)
                        receipts[path] = digest(path)
                    except RuntimeError:
                        pass
    if full or preloaded:
        if full:
            candidates.extend(HOOKS)
            candidates.extend(UNITS + name for name in SERVICES if name != 'ventoy-fyhoc-unlock.service')
            cloud = '/etc/cloud/cloud.cfg.d/99-ventoy-manual-hostname.cfg'
            candidates.append(cloud)
            known[os.path.basename(cloud)] = set([hashlib.sha256(b'preserve_hostname: true\n').hexdigest()])
        else:
            candidates.extend([UNITS + 'ventoy-install-report.timer', UNITS + 'ventoy-install-report.service'])
        candidates.extend(os.path.join(SUPPORT, n) for n in (
            'acceptance.sh support-metadata.sh support-report.sh support-diagnostic.sh support-watch.sh '
            'support-version support-url support-url6 support-ca.crt support-curl.conf support-wget.conf '
            'support-cache-url support-cache-url6').split())
        for doc in ('/root/README-ventoy-setup.txt', '/root/README-ventoy-software.txt'):
            candidates.append(doc)
            receipt = os.path.join('/var/lib/ventoy-center', os.path.basename(doc) + '.sha256')
            if regular(receipt) and regular(doc):
                with open(receipt) as stream:
                    if stream.read(256).strip() == digest(doc) + '  ' + os.path.basename(doc):
                        files[receipt] = digest(receipt)
                        receipts[doc] = digest(doc)
        # Older report units were generated inline by support-install.sh.
        support = os.path.join(software.HERE, 'support-install.sh')
        if regular(support):
            with open(support, 'rb') as f:
                for unit, body in re.findall(br"/(ventoy-install-report\.(?:timer|service))\" <<'UNIT'\n(.*?)\nUNIT", f.read(), re.S):
                    known.setdefault(unit.decode('ascii'), set()).add(hashlib.sha256(body+b'\n').hexdigest())
    leftovers = []
    for path in candidates:
        if not os.path.lexists(path):
            continue
        if path in retained_connections:
            print('PRESERVED_FILE: %s (node package retained)' % path)
            leftovers.append(path)
            continue
        name = os.path.basename(path)
        src = os.path.join(software.HERE, name)
        if regular(path):
            sha = digest(path)
            if (receipts.get(path) == sha or sha in known.get(name, ()) or
                    (regular(src) and digest(src) == sha)):
                files[path] = sha
                continue
        leftovers.append(path)
    return files, folders, leftovers


def product_commands():
    result = []
    for name in MONITORS + TUNERS:
        if any(os.path.exists(os.path.join(d, name)) for d in ('/usr/bin', '/usr/local/bin', '/usr/sbin', '/usr/local/sbin')):
            from fyhoc_unlock import trusted_binary
            binary = trusted_binary(name)
            if name in MONITORS:
                result.append([binary, 'mode', 'ro'])
            else:
                result.append([binary, 'uninstall', '--purge'])
    return result


def trusted_file(path):
    real = os.path.realpath(path)
    if real != path:
        raise RuntimeError('Untrusted symlink executable: ' + path)
    st = os.stat(real)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022 or not os.access(real, os.X_OK):
        raise RuntimeError('Executable is not root-owned and protected: ' + path)
    directory = os.path.dirname(real)
    while directory != '/':
        st = os.stat(directory)
        if st.st_uid != 0 or st.st_mode & 0o022:
            raise RuntimeError('Executable directory is not protected: ' + directory)
        directory = os.path.dirname(directory)
    return real


def node_supports_native_uninstall(binary):
    try:
        help_text = software.run([binary, 'uninstall', '--help'])
    except (RuntimeError, OSError):
        return False
    return '--purge' in help_text and '--yes' in help_text


def node_unit_present(unit):
    for directory in ('/etc/systemd/system', '/usr/lib/systemd/system', '/lib/systemd/system', '/run/systemd/system'):
        if os.path.lexists(os.path.join(directory, unit)):
            return True
    try:
        output = software.run(['systemctl', 'show', '-p', 'LoadState', unit])
    except (RuntimeError, OSError):
        return False
    return bool(output) and 'LoadState=not-found' not in output


def owned_node_programs(wanted, include_legacy, retained_nodes):
    owned = software.read_state('installed-by-setup.json', {})
    names = set(k.split(':', 1)[0] for k in owned)
    if include_legacy:
        report = software.read_state('last-result.json', {})
        if report.get('target') == wanted:
            names.update(p['name'] for p in report.get('packages', []))
    return set(p for p in NODE_PROGRAMS if (p + '-node') in names and p not in retained_nodes)


def node_commands(managed_names, leftovers, resume_programs=()):
    commands, native_purges = [], []
    leftover_set = set(leftovers)
    resume_set = set(resume_programs)
    for program in NODE_PROGRAMS:
        pkg = program + '-node'
        conn_preserved = NODE_CONNECTIONS[program] in leftover_set
        uninstall_dir = NODE_UNINSTALL_DIRS[program]
        plan_path = os.path.join(uninstall_dir, 'plan.json')
        resume_path = os.path.join(uninstall_dir, 'resume-bin')
        if (pkg in managed_names or program in resume_set) and not conn_preserved and os.path.lexists(plan_path):
            if not os.path.lexists(resume_path):
                raise RuntimeError('Unfinished node uninstall plan without resume-bin: ' + plan_path)
            commands.append([trusted_file(resume_path), 'uninstall', '--resume', '--yes'])
            native_purges.append(program)
            continue
        if pkg not in managed_names:
            continue
        if not conn_preserved and any(os.path.exists(os.path.join(d, pkg))
                                      for d in ('/usr/bin', '/usr/local/bin', '/usr/sbin', '/usr/local/sbin')):
            from fyhoc_unlock import trusted_binary
            binary = trusted_binary(pkg)
            if node_supports_native_uninstall(binary):
                commands.append([binary, 'uninstall', '--purge', '--yes'])
                native_purges.append(program)
                continue
        # Older node packages without native uninstall, or hosts with an
        # operator-edited connection.json, still require stopping the service
        # before dpkg/rpm removal so the package guard does not abort.
        unit = pkg + '.service'
        if node_unit_present(unit):
            commands.append(['systemctl', 'stop', unit])
            commands.append(['systemctl', 'disable', unit])
    return commands, native_purges


def driver_commands():
    receipt = os.path.join(STATE, 'e610-installed')
    if not regular(receipt):
        return []
    with open(receipt) as f:
        kernels = sorted(set(f.read().splitlines()))
    if not all(re.match(r'^[0-9][A-Za-z0-9._+-]*\Z', k) for k in kernels):
        raise RuntimeError('Invalid E610 receipt')
    return [['bash', os.path.join(software.HERE, 'e610/install.sh'), '--kernel', k, '--rollback'] for k in kernels]


def uninstall(args):
    wanted = software.target()
    family = 'deb' if wanted['os'] in ('ubuntu', 'debian') else 'rpm'
    full = any(regular(os.path.join(STATE, n)) for n in
               ('offline', 'configuration-release', 'configured', 'runner-request', 'uninstalling'))
    software_only = any(regular(os.path.join(software.STATE, n)) for n in
                        ('installed-by-setup.json', 'last-result.json', 'fyhoct-components.json'))
    active = full or software_only
    packaged = (os.environ.get('VENTOY_SETUP_PACKAGED') == '1' or
                os.path.realpath(software.HERE) == '/usr/lib/ventoy-linux-setup')
    preloaded = packaged and regular('/var/lib/ventoy-center/manual-setup-preloaded')
    current = software.installed(family) if (active or packaged) else {}
    setup_pkg_arch = 'all' if family == 'deb' else 'noarch'
    setup_pkg_key = 'ventoy-linux-setup:' + setup_pkg_arch
    setup_pkg = ('ventoy-linux-setup', setup_pkg_arch) if (full or packaged) and setup_pkg_key in current else None
    packages = package_targets(current, wanted, args.include_legacy_packages) if active else []
    if full:
        for key in current:
            name, arch = key.split(':', 1)
            if name in PRODUCTS and (name, arch) not in packages:
                packages.append((name, arch))
    packages.sort()
    # A reverse dependency must not block removal of the main products.
    # Add only transaction-recorded extras accepted by a native removal test.
    if active:
        for key, version in sorted(software.read_state('setup-dependencies.json', {}).items()):
            name, sep, arch = key.partition(':')
            if not sep or not software.NAME.match(name) or not software.NAME.match(arch) or software.protected(name):
                raise RuntimeError('Invalid dependency receipt')
            if key not in current or (name, arch) in packages:
                continue
            if current[key] != version:
                print('PRESERVED_PACKAGE: %s (updated dependency)' % key)
                continue
            try:
                software.run(removal_commands(family, packages + [(name, arch)])[0])
            except RuntimeError:
                print('PRESERVED_PACKAGE: %s (shared or required dependency)' % key)
            else:
                packages.append((name, arch))
    archives = managed_archives()
    managed_names = set(name for name, arch in packages)
    retained_nodes = set(
        program for program in NODE_PROGRAMS
        if any(k.split(':', 1)[0] == program + '-node' for k in current)
        and (program + '-node') not in managed_names)
    files, folders, leftovers = managed_files(full, args.runner, active, retained_nodes=retained_nodes, preloaded=preloaded)
    products = full or bool(managed_names.intersection(PRODUCTS))
    commands = product_commands() if products else []
    resume_nodes = owned_node_programs(wanted, args.include_legacy_packages, retained_nodes) if active else set()
    node_cmds, native_node_purges = node_commands(managed_names, leftovers, resume_programs=resume_nodes) if active else ([], [])
    drivers = driver_commands() if full else []
    print('Scope: ' + ('full setup' if full else 'software' if active else 'preloaded setup package' if preloaded else 'downloads only'))
    print('Preserve SSH, accounts, network, kernel policy, hostname and /etc/hosts.')
    if os.path.lexists(OSC_PROFILE):
        print('PRESERVED_FILE: %s (terminal compatibility)' % OSC_PROFILE)
    if args.include_legacy_packages:
        print('WARNING: legacy reports can include pre-existing packages.')
    if args.login_user:
        print('--login-user is obsolete for uninstall. Login policy will not change.')
    if drivers:
        print('WARNING: E610 rollback may remove connectivity after reboot. Confirm console or alternate NIC access.')
    elif full and os.path.isdir('/var/lib/e610-ixgbe'):
        print('PRESERVED_DRIVER: no setup receipt for existing E610 driver. Verify ownership before rollback.')
    for cmd in commands + node_cmds + drivers:
        print('COMMAND: ' + ' '.join(cmd))
    for name, arch in packages:
        print('PURGE: %s:%s' % (name, arch))
    if setup_pkg:
        print('PURGE: %s:%s' % setup_pkg)
    for item in archives:
        print('REMOVE_TOOL: ' + item['path'])
    for path in sorted(files):
        print('REMOVE_FILE: ' + path)
    if full:
        print('REMOVE_STATE: setup status, log, reports, driver receipts and owned safe-server-init')
    print('REMOVE_STATE: transfer receipts and software installation records')
    for path in leftovers:
        print('PRESERVED_FILE: %s (modified or unverified)' % path)
    if packages:
        software.run(removal_commands(family, packages)[0], echo=True)
    if setup_pkg:
        software.run(removal_commands(family, [setup_pkg])[0], echo=True)
    if getattr(args, 'dry_run', False):
        print('UNINSTALL_PREVIEW: no changes made.')
        return
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError('Uninstall requires an interactive terminal')
    sys.stdout.write('Type yes to uninstall: ')
    sys.stdout.flush()
    if sys.stdin.readline().strip() != 'yes':
        print('UNINSTALL_CANCELED')
        return
    if full and driver_commands() != drivers:
        raise RuntimeError('E610 installation record changed during confirmation')
    if (active or packaged) and (software.installed(family) != current or
                                 (active and ((products and product_commands() != commands) or
                                              node_commands(managed_names, leftovers, resume_programs=resume_nodes)[0] != node_cmds))):
        raise RuntimeError('Installed software changed during confirmation. Retry uninstall.')
    for program in native_node_purges:
        conn_path = NODE_CONNECTIONS[program]
        if conn_path not in files and os.path.lexists(conn_path):
            raise RuntimeError('Node configuration appeared during confirmation. Retry uninstall: ' + conn_path)
    for path, sha in files.items():
        if not regular(path) or digest(path) != sha:
            raise RuntimeError('File changed during confirmation: ' + path)
    # Complete the fallible product/package phase before deleting recovery data.
    # Suite and node uninstallers can remove their own package; recompute remaining specs.
    if full:
        marker = os.path.join(STATE, 'uninstalling')
        if not regular(marker):
            os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    for cmd in commands:
        software.run(cmd, echo=True)
        print('PRODUCT_ACTION_VERIFIED: ' + ' '.join(cmd))
    for cmd in node_cmds:
        software.run(cmd, echo=True)
        print('NODE_ACTION_VERIFIED: ' + ' '.join(cmd))
    if packages:
        remaining = software.installed(family)
        todo = []
        for name, arch in packages:
            key = name + ':' + arch
            if key in remaining:
                if remaining[key] != current[key]:
                    raise RuntimeError('Package changed: ' + key)
                todo.append((name, arch))
        if todo:
            check, remove = removal_commands(family, todo)
            software.run(check, echo=True)
            software.run(remove, echo=True)
        after = software.installed(family)
        if any(name + ':' + arch in after for name, arch in packages):
            raise RuntimeError('Package removal verification failed')
    if products:
        remaining = product_commands()
        if remaining:
            raise RuntimeError('Unmanaged product binaries remain: ' + ', '.join(c[0] for c in remaining))
    for program in native_node_purges:
        pkg = program + '-node'
        if any(os.path.exists(os.path.join(d, pkg)) for d in ('/usr/bin', '/usr/local/bin', '/usr/sbin', '/usr/local/sbin')):
            raise RuntimeError('Node binary remains after native uninstall: ' + pkg)
        plan_path = os.path.join(NODE_UNINSTALL_DIRS[program], 'plan.json')
        if os.path.lexists(plan_path):
            raise RuntimeError('Unfinished node uninstall plan remains: ' + plan_path)
    for cmd in drivers:
        software.run(cmd, echo=True)
        print('E610_ROLLED_BACK: reboot required. No live module was unloaded.')
    for name in SERVICES:
        path = UNITS + name
        if path in files and regular(path) and digest(path) == files[path]:
            software.run(['systemctl', 'stop', name], echo=True)
            if name != 'ventoy-package-update.service':
                software.run(['systemctl', 'disable', name], echo=True)
            unlink(path)
    if any(UNITS + name in files for name in SERVICES):
        software.run(['systemctl', 'daemon-reload'])
    if full:
        software.run(['bash', os.path.join(software.HERE, 'safe-server-init-file.sh'), '--remove', STATE,
                      os.path.join(software.HERE, 'safe-server-init.sh'), '/usr/local/sbin/safe-server-init'], echo=True)
    for item in archives:
        path = os.path.join(software.ARCHIVES, item['path'].rsplit('/', 1)[-1])
        if software.owns_archive(item, path) and software.archive_matches(item):
            unlink(path)
        elif os.path.lexists(path):
            leftovers.append(path)
    remove_empty(software.ARCHIVES)
    if full and os.path.realpath(PAYLOAD) == PAYLOAD:
        link = os.path.join(PAYLOAD, 'current')
        if os.path.islink(link) and (os.path.realpath(link) in folders or
                                     os.path.realpath(link) == '/usr/lib/ventoy-linux-setup'):
            unlink(link)
    # Keep manifests and the invoking runner until the rest has succeeded.
    runner_path = os.path.abspath(args.runner or '.')
    for path in sorted(files, key=lambda p: (os.path.basename(p) == 'SHA256SUMS', p)):
        if path == runner_path:
            continue
        sha = files[path]
        if regular(path) and digest(path) == sha:
            unlink(path)
        elif os.path.lexists(path):
            leftovers.append(path)
    for folder in sorted(folders, key=len, reverse=True):
        remove_empty(folder)
    if active:
        for folder in ('/etc/ventoy-center', '/usr/local/lib/ventoy-center',
                       '/etc/fyhocsys/node', '/etc/sckocstp/node'):
            if os.path.realpath(folder) == folder and any(os.path.dirname(path) == folder for path in files):
                remove_empty(folder)
    if full or preloaded:
        if full:
            for folder in (PAYLOAD, SUPPORT, '/usr/share/ventoy-setup'):
                remove_empty(folder)
        else:
            remove_empty(SUPPORT)
        for path in ('/var/log/ventoy-manual-init.log', '/run/ventoy-install-report.txt',
                     '/run/ventoy-install-report-uploaded', '/run/lock/ventoy-install-report.lock',
                     '/var/lib/ventoy-center/installation-report.txt',
                     '/var/lib/ventoy-center/install-release', '/var/lib/ventoy-center/install-mode',
                     '/var/lib/ventoy-center/install-attempt', '/var/lib/ventoy-center/install-hook-completed',
                     '/var/lib/ventoy-center/manual-setup-preloaded', '/var/lib/ventoy-center/setup-cli.sha256'):
            if regular(path):
                unlink(path)
    elif packaged and regular('/var/lib/ventoy-center/setup-cli.sha256'):
        unlink('/var/lib/ventoy-center/setup-cli.sha256')
    if full:
        for name in ('configured', 'configuration-release', 'applied-version', 'system-check-status',
                     'software-request', 'root-password-pending', 'hostname-pending', 'hostname-before-request',
                     'hostname-request', 'hostname', 'runner-request', 'setup-source', 'offline', 'keep-passwords',
                     'e610-installed', 'status'):
            unlink(os.path.join(STATE, name))
    records = ['archive-state.json']
    if active:
        records.extend(['installed-by-setup.json', 'last-result.json', 'fyhoct-components.json',
                        'setup-files.json', 'setup-dependencies.json', 'rpm-scriptlet-failures.json'])
    for name in records:
        unlink(os.path.join(software.STATE, name))
    # Purge the packaged ventoy-linux-setup last so helper scripts (e610 rollback,
    # safe-server-init removal) stay available until every managed item is cleaned.
    if setup_pkg:
        remaining = software.installed(family)
        if setup_pkg_key in remaining:
            if remaining[setup_pkg_key] != current[setup_pkg_key]:
                raise RuntimeError('Package changed: ' + setup_pkg_key)
            check, remove = removal_commands(family, [setup_pkg])
            software.run(check, echo=True)
            software.run(remove, echo=True)
        if setup_pkg_key in software.installed(family):
            raise RuntimeError('Setup package removal verification failed')
    if full:
        unlink(os.path.join(STATE, 'uninstalling'))
        remove_empty(PAYLOAD)
    for folder in (software.ARCHIVES, PAYLOAD if full else None, SUPPORT if (full or preloaded) else None):
        if folder and os.path.isdir(folder) and os.path.realpath(folder) == folder:
            leftovers.extend(os.path.join(folder, n) for n in os.listdir(folder))
    if full:
        for folder in (STATE, software.STATE):
            if os.path.isdir(folder):
                leftovers.extend(os.path.join(folder, n) for n in os.listdir(folder) if n != 'lock')
    if runner_path in files:
        if regular(runner_path) and digest(runner_path) == files[runner_path]:
            unlink(runner_path)
        else:
            leftovers.append(runner_path)
    if leftovers:
        print('UNINSTALL_PRESERVED: ' + ', '.join(sorted(set(leftovers))))
    args.finished = True
    removed = sum(not os.path.lexists(path) for path in files)
    removed += sum(not os.path.lexists(os.path.join(software.ARCHIVES, item['path'].rsplit('/', 1)[-1]))
                   for item in archives)
    pkg_count = len(packages) + (1 if setup_pkg else 0)
    print('UNINSTALL_COMPLETE: %d planned files absent, %d packages removed. Preserved entries: %d.' %
          (removed, pkg_count, len(set(leftovers))))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('runner')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--login-user')
    parser.add_argument('--include-legacy-packages', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise RuntimeError('Run as root or sudo')
    if os.path.realpath(software.STATE) != software.STATE or os.path.realpath(STATE) != STATE:
        raise RuntimeError('Unsafe setup state path')
    if args.dry_run:
        uninstall(args)
        return
    if not os.path.isdir(software.STATE):
        os.makedirs(software.STATE, 0o700)
    if os.path.islink(os.path.join(software.STATE, 'lock')):
        raise RuntimeError('Unsafe software lock')
    with open(os.path.join(software.STATE, 'lock'), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        uninstall(args)
        if getattr(args, 'finished', False):
            for folder in (software.STATE, STATE):
                unlink(os.path.join(folder, 'lock'))
                remove_empty(folder)


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print('UNINSTALL_FAILED: %s' % exc, file=sys.stderr)
        sys.exit(1)
