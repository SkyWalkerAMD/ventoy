#!/usr/bin/env python3
"""Opt-in Ubuntu/Debian user + sudo login, with a verified recovery path.

Never called by an installer. A saved policy is also read by later setup runs.
Only the interactive restore action changes login policy; --check may prepare
the root-owned SSH runtime directory but never changes login configuration.
"""
import argparse
import contextlib
import fcntl
import getpass
import glob
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import time

STATE = Path('/var/lib/ventoy-center/manual-init')
POLICY = STATE / 'login-policy.json'
CONFIG = Path('/etc/ssh/sshd_config')
CLOUD = Path('/etc/cloud/cloud.cfg.d/99-ventoy-root-ssh.cfg')
HELPER = Path('/usr/local/lib/ventoy-center/login-mode.py')
AUTO_CHECK = Path('/usr/local/sbin/ventoy-center-root-ssh')
SSH_RUNTIME = Path('/run/sshd')
BEGIN = '# BEGIN VENTOY USER LOGIN'
END = '# END VENTOY USER LOGIN'
AUTO_GUARD = '''# BEGIN VENTOY LOGIN MODE GUARD
if [ -e /var/lib/ventoy-center/manual-init/login-policy.json ] || [ -L /var/lib/ventoy-center/manual-init/login-policy.json ]; then
    exec /usr/bin/python3 /usr/local/lib/ventoy-center/login-mode.py --check
fi
# END VENTOY LOGIN MODE GUARD
'''


class PolicyError(Exception):
    pass


def run(args, data=None, env=None, timeout=30):
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env, timeout=timeout,
                            universal_newlines=True)
    if result.returncode:
        # Do not echo command arguments/input: they may contain authentication
        # data in a future caller. SSH stderr can echo a server's custom banner.
        raise PolicyError('{} failed (exit {}).'.format(Path(args[0]).name, result.returncode))
    return result.stdout


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o077:
        raise PolicyError('Unsafe private state directory: {}.'.format(path))


def snapshot(path):
    if not path.exists() and not path.is_symlink():
        return None
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_nlink != 1 or s.st_mode & 0o022:
        raise PolicyError('Expected a root-owned, non-writable regular file: {}.'.format(path))
    return (path.read_bytes(), stat.S_IMODE(s.st_mode), s.st_uid, s.st_gid)


def atomic(path, data, mode=0o600, uid=0, gid=0):
    if path.is_symlink():
        raise PolicyError('Unexpected file symlink: {}.'.format(path))
    fd, name = tempfile.mkstemp(prefix='.ventoy-login-', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            os.fchmod(stream.fileno(), mode)
            os.fchown(stream.fileno(), uid, gid)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, str(path))
    finally:
        if os.path.exists(name):
            os.unlink(name)


def saved_policy():
    saved = snapshot(POLICY)
    if saved is None:
        return None
    if saved[1] & 0o077:
        raise PolicyError('Login policy must be private (mode 0600).')
    obj = json.loads(saved[0].decode('utf-8'))
    if obj.get('schema') != 1 or obj.get('mode') != 'user-sudo':
        raise PolicyError('Unrecognized saved login policy; no changes made.')
    validate_name(obj.get('user', ''))
    return obj


def validate_name(user):
    if not isinstance(user, str) or not re.fullmatch(r'[a-z_][a-z0-9_.-]{0,31}', user) or user in ('root', 'nobody'):
        raise PolicyError('Select an existing ordinary login account, not root.')


def shadow(user):
    result = run(['getent', 'shadow', user]).strip().split(':')
    if len(result) != 9 or result[0] != user:
        raise PolicyError('Cannot inspect the selected local account.')
    return result[1]


def check_user(user):
    validate_name(user)
    entry = run(['getent', 'passwd', user]).strip().split(':')
    if len(entry) != 7 or entry[0] != user or not 1000 <= int(entry[2]) < 65534:
        raise PolicyError('The selected user is missing or is a system account.')
    if entry[6].endswith(('/nologin', '/false', '/true')) or not os.access(entry[6], os.X_OK):
        raise PolicyError('The selected user has no usable login shell.')
    if not shadow(user) or shadow(user).startswith(('!', '*')):
        raise PolicyError('The selected user password is locked or unavailable. Set it before restoring user login.')
    run(['visudo', '-c'])
    root = run(['getent', 'passwd', 'root']).strip().split(':')
    if len(root) != 7 or root[0] != 'root' or root[2] != '0' or not os.path.isabs(root[6]) or not os.access(root[6], os.X_OK):
        raise PolicyError('Cannot verify the root login shell.')
    run(['sudo', '-l', '-U', user, '-u', 'root', '--', root[6]])


def ssh_origin():
    value = os.environ.get('SSH_CONNECTION')
    # sudo can drop SSH_CONNECTION. The originating login shell still has the
    # value that sshd supplied on exec. Read only this field from its ancestry.
    pid = os.getppid()
    while not value and pid > 1:
        proc = Path('/proc') / str(pid)
        try:
            for field in (proc / 'environ').read_bytes().split(b'\0'):
                if field.startswith(b'SSH_CONNECTION='):
                    value = os.fsdecode(field.partition(b'=')[2])
                    break
            parent = re.search(r'^PPid:\s*(\d+)$', (proc / 'status').read_text(), re.M)
        except OSError:
            break
        if not parent or int(parent[1]) == pid:
            break
        pid = int(parent[1])
    if not value:
        return None
    try:
        remote, sport, local, port = value.split()
        if not (0 < int(sport) < 65536 and 0 < int(port) < 65536):
            raise ValueError()
        return str(ipaddress.ip_address(remote.split('%')[0])), str(ipaddress.ip_address(local.split('%')[0])), int(port)
    except ValueError:
        raise PolicyError('Cannot identify this SSH connection. Keep the current administrator session open.')


def client_hostname(address):
    try:
        host = socket.gethostbyaddr(address)[0].lower().rstrip('.')
        if re.fullmatch(r'[a-z0-9_.-]+', host) and any(
                ipaddress.ip_address(item[4][0].split('%')[0]) == ipaddress.ip_address(address)
                for item in socket.getaddrinfo(host, None)):
            return host
    except (OSError, ValueError):
        pass
    return address


def effective(user, config=None, origin=None, host=None):
    args = ['/usr/sbin/sshd', '-T']
    if config is not None:
        args += ['-f', str(config)]
    connection = 'user={},host=localhost,addr=127.0.0.1'.format(user)
    if origin:
        remote, local, port = origin
        connection = 'user={},host={},addr={},laddr={},lport={}'.format(user, host or remote, remote, local, port)
    options = {}
    for line in run(args + ['-C', connection]).splitlines():
        if ' ' in line:
            key, value = line.split(None, 1)
            if key in ('allowusers', 'denyusers', 'allowgroups', 'denygroups') and key in options:
                value = options[key] + ' ' + value
            options[key] = value
    return options


def name_matches(value, pattern):
    return re.fullmatch(re.escape(pattern).replace(r'\*', '.*').replace(r'\?', '.'), value) is not None


def pattern_list_matches(value, patterns):
    parts = patterns.split(',')
    return (any(name_matches(value, p) for p in parts if not p.startswith('!')) and
            not any(name_matches(value, p[1:]) for p in parts if p.startswith('!')))


def host_matches(address, host, patterns):
    match = False
    for part in patterns.split(','):
        pattern = part.lstrip('!')
        if '/' in pattern:
            try:
                yes = ipaddress.ip_address(address) in ipaddress.ip_network(pattern, strict=False)
            except ValueError:
                raise PolicyError('Cannot verify a host network in the SSH account access list.')
        else:
            yes = name_matches(address, pattern) or name_matches(host.lower(), pattern.lower())
        if yes and part.startswith('!'):
            return False
        match |= yes
    return match


def check_user_rules(user, options, address=None, host=None):
    for key in ('denyusers', 'allowusers', 'denygroups', 'allowgroups'):
        if not options.get(key):
            continue
        allow = key.startswith('allow')
        names = run(['id', '-Gn', user]).split() if key.endswith('groups') else [user]
        matched = False
        uncertain = False
        for item in options[key].split():
            selector, sep, hosts = item.partition('@') if key.endswith('users') else (item, '', '')
            matches = pattern_list_matches if key.endswith('groups') else name_matches
            if not any(matches(name, selector) for name in names):
                continue
            if sep and address is None and hosts != '*':
                uncertain = True
            elif not sep or hosts == '*' or host_matches(address, host, hosts):
                matched = True
        if (allow and not matched) or (not allow and (matched or uncertain)):
            raise PolicyError('SSH {} does not establish access for {} from the management client.'.format(key, user))


def check_recovery_origin(user, config, selected, origin):
    if not origin:
        check_user_rules(user, selected)
        return
    remote = origin[0]
    host = client_hostname(remote) if selected.get('usedns') == 'yes' else remote
    external = effective(user, config, origin, host)
    check_user_rules(user, external, remote, host)
    methods = external.get('authenticationmethods', 'any').split()
    if (external.get('passwordauthentication') != 'yes' or not set(methods).intersection(('any', 'password')) or
            external.get('refuseconnection') == 'yes' or external.get('maxsessions') == '0' or
            any(external.get(key) != selected.get(key) and external.get(key, 'none') != 'none'
                for key in ('forcecommand', 'chrootdirectory'))):
        raise PolicyError('SSH policy for the management client does not allow the verified password and maintenance shell.')


def check_match_overrides(config, unknown_source_user=None):
    # A global setting can be overridden by a Match/Include applying only to a
    # remote subnet, invisible in a localhost login probe. Refuse such competing
    # root permissions instead of claiming every root SSH login is disabled.
    def visit(path, in_match=False, source_match=False, stack=()):
        resolved = path.resolve()
        if resolved in stack or len(stack) >= 16:
            raise PolicyError('Recursive SSH Include requires manual review.')
        for line in path.read_text().splitlines():
            words = shlex.split(line, comments=True)
            if not words:
                continue
            keyword = words[0].lower()
            if keyword == 'match':
                in_match = True
                criteria = dict(zip((s.lower() for s in words[1::2]), words[2::2]))
                source_match = bool(unknown_source_user and set(criteria).intersection(('address', 'host', 'localaddress', 'localport', 'rdomain')))
                for key in ('user', 'group'):
                    if not source_match or key not in criteria:
                        continue
                    names = [unknown_source_user] if key == 'user' else run(['id', '-Gn', unknown_source_user]).split()
                    source_match = any(pattern_list_matches(name, criteria[key]) for name in names)
            elif keyword == 'include':
                for pattern in words[1:]:
                    if not os.path.isabs(pattern):
                        pattern = '/etc/ssh/' + pattern
                    for name in sorted(glob.glob(pattern)):
                        in_match, source_match = visit(Path(name), in_match, source_match, stack + (resolved,))
            elif keyword == 'permitrootlogin' and in_match and words[1:] != ['no']:
                raise PolicyError('An SSH Match block permits root login. Remove that override before restoring user-only login.')
            elif source_match:
                if keyword in ('allowusers', 'denyusers', 'allowgroups', 'denygroups'):
                    check_user_rules(unknown_source_user, {keyword: ' '.join(words[1:])})
                if ((keyword == 'passwordauthentication' and words[1:] == ['no']) or
                    (keyword == 'authenticationmethods' and not set(words[1:]).intersection(('any', 'password'))) or
                    (keyword in ('chrootdirectory', 'forcecommand') and words[1:] != ['none']) or
                    (keyword == 'refuseconnection' and words[1:] == ['yes']) or (keyword == 'maxsessions' and words[1:] == ['0'])):
                    raise PolicyError('Source-specific SSH access requires verification from the management SSH session.')
        return in_match, source_match
    visit(config)


def prepare_ssh_runtime():
    parent = SSH_RUNTIME.parent.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or
            parent.st_gid != 0 or parent.st_mode & 0o022):
        raise PolicyError('Unsafe SSH runtime parent: {}.'.format(SSH_RUNTIME.parent))
    if not SSH_RUNTIME.exists() and not SSH_RUNTIME.is_symlink():
        # Explicit chmod is confined to the directory just created by us. Never
        # widen permissions or change ownership of an existing runtime path.
        try:
            SSH_RUNTIME.mkdir(mode=0o755)
        except FileExistsError:
            # A connection may have activated sshd since the existence check.
            # The same type, owner and permission checks still apply below.
            pass
        else:
            SSH_RUNTIME.chmod(0o755)
            if Path('/sbin/restorecon').is_file():
                run(['/sbin/restorecon', str(SSH_RUNTIME)])
    info = SSH_RUNTIME.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_gid != 0 or
            stat.S_IMODE(info.st_mode) != 0o755):
        raise PolicyError('Unsafe SSH runtime directory: {} (expected root:root 0755).'.format(SSH_RUNTIME))


def check_listener():
    try:
        run(['systemctl', 'is-active', '--quiet', 'ssh.service'])
        return
    except PolicyError:
        # Ubuntu can listen on ssh.socket before any client starts ssh.service.
        run(['systemctl', 'is-active', '--quiet', 'ssh.socket'])
        state = run(['systemctl', 'show', 'ssh.service', '-p', 'ActiveState', '--value']).strip()
        if state not in ('inactive', 'activating', 'active', 'reloading'):
            raise PolicyError('The socket-activated SSH daemon is not healthy.')


def check_ssh(user, config=None, restricted=True, recovery=False, origin=None):
    prepare_ssh_runtime()
    args = ['/usr/sbin/sshd', '-t']
    if config is not None:
        args += ['-f', str(config)]
    run(args)
    if restricted:
        check_match_overrides(CONFIG if config is None else config, user if recovery and not origin else None)
    if restricted and effective('root', config).get('permitrootlogin') != 'no':
        raise PolicyError('Effective root SSH policy is not disabled (check Match overrides).')
    selected = effective(user, config)
    if selected.get('passwordauthentication') != 'yes':
        raise PolicyError('Ordinary user SSH password authentication must already be enabled.')
    if recovery:
        check_recovery_origin(user, config, selected, origin)
    port = selected.get('port', '')
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise PolicyError('Cannot determine the local SSH port.')
    return port


def check(policy=None, recovery=False, origin=None):
    policy = saved_policy() if policy is None else policy
    if policy is None:
        print('LOGIN_MODE: no user-only policy selected; installation defaults are unchanged.')
        return
    check_user(policy['user'])
    check_listener()
    check_ssh(policy['user'], recovery=recovery, origin=origin)
    if not shadow('root').startswith(('!', '*')):
        raise PolicyError('Root console password is not locked.')
    print('USER_LOGIN_CONFIG_VERIFIED: user={}; root SSH disabled; root console password locked; sudo policy present.'.format(policy['user']))


@contextlib.contextmanager
def credentials(user, password, port):
    # Keep secrets out of arguments, environment values and logs. The temporary
    # root-only file is removed even after a failed SSH/sudo probe.
    with tempfile.TemporaryDirectory(prefix='ventoy-login-check.', dir=str(SSH_RUNTIME.parent)) as runtime, \
            tempfile.TemporaryDirectory(prefix='login-check.', dir=str(STATE)) as temp:
        folder = Path(temp)
        secret = Path(runtime) / 'password'
        atomic(secret, (password + '\n').encode('utf-8'))
        challenge = os.urandom(24).hex()
        proof = Path(runtime) / 'root-proof'
        atomic(proof, (challenge + '\n').encode('ascii'))
        askpass = folder / 'askpass'
        atomic(askpass, ('#!/bin/sh\nexec /bin/cat -- ' + shlex.quote(str(secret)) + '\n').encode(), 0o700)
        hosts = []
        for path in glob.glob('/etc/ssh/ssh_host_*_key.pub'):
            record = Path(path).read_text().split()
            if len(record) >= 2:
                for host in ('127.0.0.1', '[127.0.0.1]:' + port):
                    hosts.append('{} {} {}'.format(host, record[0], record[1]))
        if not hosts:
            raise PolicyError('No local SSH host keys found; cannot verify a trusted login.')
        known = folder / 'known_hosts'
        atomic(known, ('\n'.join(hosts) + '\n').encode())
        env = dict(os.environ, DISPLAY=':0', SSH_ASKPASS=str(askpass), SSH_ASKPASS_REQUIRE='force', LC_ALL='C')
        command = ['setsid', 'ssh', '-F', '/dev/null', '-p', port,
                   '-o', 'ConnectTimeout=8', '-o', 'NumberOfPasswordPrompts=1',
                   '-o', 'PubkeyAuthentication=no', '-o', 'PreferredAuthentications=password',
                   '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile=' + str(known),
                   user + '@127.0.0.1', 'id -un && sudo -k -S -p "" -i -- /bin/sh -c ' +
                   shlex.quote('id -u && cat -- ' + shlex.quote(str(proof)))]
        def verify():
            result = run(command, data=password + '\n', env=env, timeout=25)
            if result.splitlines() != [user, '0', challenge]:
                raise PolicyError('The selected SSH account could not verify a root maintenance shell.')
        yield verify


def candidate_config(text):
    # Retain existing account/password/AllowUsers/Match policy. Prepend the
    # override for old Debian releases that do not Include sshd_config.d.
    text = re.sub(r'(?m)^' + re.escape(BEGIN) + r'\n.*?^' + re.escape(END) + r'\n?', '', text, flags=re.S)
    return BEGIN + '\nPermitRootLogin no\n' + END + '\n' + text


def guarded_auto_check(text):
    if '# BEGIN VENTOY LOGIN MODE GUARD' in text:
        return text
    if '# BEGIN VENTOY ROOT SSH' not in text or not text.startswith('#!/bin/sh\n'):
        raise PolicyError('Unrecognized installer SSH checker; retained without modification.')
    return '#!/bin/sh\n' + AUTO_GUARD + text[len('#!/bin/sh\n'):]


def restore(user):
    validate_name(user)
    # Fail before any account/SSH changes when a recovery login is unavailable.
    check_user(user)
    check_listener()
    origin = ssh_origin()
    port = check_ssh(user, restricted=False, recovery=True, origin=origin)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise PolicyError('Run this action in an interactive terminal to verify the ordinary user password.')
    print('Selected login account: {}. New logins will use this account, then sudo -i.'.format(user))
    print('Root SSH and root console password login will be disabled. Existing sessions stay open.')
    password = getpass.getpass('Current password for {} (verify SSH and sudo): '.format(user))
    if not password or '\n' in password or '\r' in password:
        raise PolicyError('Password verification canceled; login settings are unchanged.')
    with credentials(user, password, port) as verify:
        verify()
        print('USER_RECOVERY_LOGIN_VERIFIED: SSH password authentication and sudo succeeded.')
        old = {p: snapshot(p) for p in (CONFIG, CLOUD, HELPER, AUTO_CHECK, POLICY)}
        if old[CONFIG] is None:
            raise PolicyError('Missing sshd_config.')
        root_before = shadow('root')
        new = candidate_config(old[CONFIG][0].decode('utf-8')).encode('utf-8')
        auto = None if old[AUTO_CHECK] is None else guarded_auto_check(old[AUTO_CHECK][0].decode('utf-8')).encode('utf-8')
        # Syntax + Match checks against the staged config occur before publishing.
        fd, temp = tempfile.mkstemp(prefix='.ventoy-login-', dir=str(CONFIG.parent))
        os.close(fd)
        try:
            Path(temp).write_bytes(new)
            check_ssh(user, Path(temp), recovery=True, origin=origin)
        finally:
            os.unlink(temp)
        backup = Path(tempfile.mkdtemp(prefix='login-backup.', dir=str(STATE)))
        for i, (path, item) in enumerate(old.items()):
            if item is not None:
                atomic(backup / str(i), item[0])
        atomic(backup / 'files.json', json.dumps({str(i): str(p) for i, p in enumerate(old)}, indent=2).encode())
        policy = {'schema': 1, 'mode': 'user-sudo', 'user': user, 'verified_at': int(time.time())}
        changed = []
        locked = False
        try:
            HELPER.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            for path, data, metadata in (
                (HELPER, Path(__file__).read_bytes(), (0o755, 0, 0)),
                (AUTO_CHECK, auto, None if old[AUTO_CHECK] is None else old[AUTO_CHECK][1:]),
                (CLOUD, b'#cloud-config\ndisable_root: true\nssh_pwauth: true\n', (0o600, 0, 0)),
                (CONFIG, new, old[CONFIG][1:]),
                (POLICY, (json.dumps(policy) + '\n').encode(), (0o600, 0, 0)),
            ):
                if data is None or (path == CLOUD and not CLOUD.parent.is_dir()):
                    continue
                changed.append(path)
                atomic(path, data, *metadata)
            if root_before and not root_before.startswith(('!', '*')):
                # Do not expire root: sudo/system services still need that UID.
                # Mark before the operation so an interrupted command rolls back.
                locked = True
                run(['usermod', '--lock', 'root'])
            run(['systemctl', 'reload', 'ssh.service'])
            check(policy, recovery=True, origin=origin)
            # HUP reload can return before sshd has re-execed. Require a fresh
            # ordinary-user login and sudo after the lock, with bounded retries.
            for attempt in range(3):
                try:
                    verify()
                    break
                except PolicyError:
                    if attempt == 2:
                        raise
                    time.sleep(1)
        except BaseException:
            failures = []
            if locked:
                try:
                    current = shadow('root')
                    if current == '!' + root_before:
                        run(['usermod', '--unlock', 'root'])
                    elif current != root_before:
                        raise PolicyError('Root password changed concurrently; it was not overwritten.')
                except Exception as exc:
                    failures.append(str(exc))
            for path in reversed(changed):
                try:
                    if old[path] is None:
                        if path.exists() or path.is_symlink():
                            path.unlink()
                    else:
                        atomic(path, *old[path])
                except Exception:
                    failures.append('Cannot restore {}.'.format(path))
            try:
                run(['/usr/sbin/sshd', '-t'])
                run(['systemctl', 'reload', 'ssh.service'])
            except Exception:
                failures.append('Could not reload the previous SSH configuration.')
            if failures:
                print('LOGIN_ROLLBACK_INCOMPLETE: keep this session open. Backup: {}. {}'.format(backup, ' '.join(failures)), file=sys.stderr)
            else:
                print('LOGIN_ROLLED_BACK: previous root/SSH settings restored; keep this session open.', file=sys.stderr)
            raise
    print('USER_LOGIN_RESTORED: use {} for SSH/console login and sudo -i for root access.'.format(user))
    print('Root direct login is disabled. Passwords were not reset; future setup/upgrade runs retain this choice.')
    print('Backup: {}. Open another login to verify access before closing this session.'.format(backup))


def main():
    # Parse the command verb separately: it begins with -- but is not an option.
    argv = sys.argv[1:]
    action = argv.pop(0) if argv else '--check'
    if action not in ('--restore-user-login', '--check'):
        raise PolicyError('Unknown login action.')
    options = argparse.ArgumentParser()
    options.add_argument('--login-user', default=None)
    args = options.parse_args(argv)
    if os.geteuid() != 0:
        raise PolicyError('Run as root or with sudo.')
    os.umask(0o077)
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C', SYSTEMD_PAGER='cat')
    release = dict(line.split('=', 1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
    if release.get('ID', '').strip('"\'') not in ('ubuntu', 'debian'):
        raise PolicyError('This optional login mode is only for Ubuntu and Debian.')
    if action == '--check':
        check()
        return
    if not Path('/run/systemd/system').is_dir() or any(Path(p).exists() for p in ('/run/anaconda', '/run/casper', '/lib/debian-installer')):
        raise PolicyError('Run after booting the installed system, not in the installer.')
    if os.stat('/').st_ino != os.stat('/proc/1/root').st_ino or os.stat('/').st_dev != os.stat('/proc/1/root').st_dev:
        raise PolicyError('Do not change login policy from a chroot.')
    private_dir(STATE)
    if (STATE / 'lock').is_symlink():
        raise PolicyError('Unexpected lock symlink.')
    with (STATE / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = saved_policy()
        restore(args.login_user or (previous['user'] if previous else 'user'))


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print('LOGIN_MODE_FAILED: {}'.format(exc), file=sys.stderr)
        sys.exit(1)
