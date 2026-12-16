"""Exercise the actual self-extracting launcher on a PTY with an inert payload."""
import errno
import hashlib
import io
import os
from pathlib import Path
import select
import subprocess
import sys
import tarfile
import tempfile
import time

if not sys.platform.startswith('linux'):
    print('SKIP: Linux PTY launcher tests')
    sys.exit(0)
import pty

ROOT = Path(__file__).resolve().parents[1]
template = (ROOT / 'internal/center/assets/manual-launcher.sh').read_text()
# CI is unprivileged. Replace only the top-level root guard; the test payload
# writes a fixture file, never system configuration or the actual hostname.
template = template.replace("[[ $EUID == 0 ]] || { echo 'Run with root or sudo.' >&2; exit 1; }", ':')

with tempfile.TemporaryDirectory(prefix='vc-prompt-') as folder:
    root = Path(folder)
    (root / 'bin').mkdir()
    (root / 'home').mkdir()
    for name, content in {
        'hostname': '#!/bin/sh\ncat "$FIXTURE_HOSTNAME"\n',
        'runuser': '#!/bin/sh\necho CALLER_ACCOUNT_REFRESH\nexit 99\n',
    }.items():
        p = root / 'bin' / name
        p.write_text(content)
        p.chmod(0o755)
    # A nested Bash reads this marker even if it happens to exit promptly.
    (root / 'home/.bashrc').write_text('echo FRESH_BASH\nexit 0\n')
    payload = b'''#!/bin/bash
set -eu
[ "$LC_ALL" = C ] || { echo SETUP_LOCALE_NOT_ENGLISH; exit 1; }
if [ "${FIXTURE_RENAME:-1}" = 1 ]; then printf 'new-host\n' > "$FIXTURE_HOSTNAME"; fi
echo SETUP_PAYLOAD_DONE
exit "${FIXTURE_RC:-0}"
'''
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w:gz') as archive:
        for name, body in [('install.sh', payload),
                           ('software.py', b'import sys, os; assert sys.argv[1:] == ["--sync-tools"]; print("TOOLS_ONLY"); sys.exit(int(os.environ["FIXTURE_RC"]))'),
                           ('setup-release.py', b'import sys; assert sys.argv[1] == "--update-setup"; print("RUNNER_ONLY")'),
                           ('root-password.sh', b'#!/bin/bash\necho UNEXPECTED_LATE_PASSWORD_DIALOG\nexit 99\n')]:
            item = tarfile.TarInfo('ventoy-manual-setup/' + name)
            item.mode = 0o755
            item.size = len(body)
            archive.addfile(item, io.BytesIO(body))
    data = stream.getvalue()
    launcher = root / 'setup.run'
    launcher.write_bytes(template.replace('@ARCHIVE_SHA256@', hashlib.sha256(data).hexdigest()).encode() + data)
    launcher.chmod(0o755)

    def run(args=(), rename=True, rc=0, terminal=True, sudo=False):
        (root / 'hostname').write_text('old-host\n')
        env = dict(os.environ, HOME=str(root / 'home'), PATH=str(root / 'bin') + ':' + os.environ['PATH'],
                   LC_ALL='POSIX', LANGUAGE='zh_CN',
                   FIXTURE_HOSTNAME=str(root / 'hostname'), FIXTURE_RENAME=str(int(rename)), FIXTURE_RC=str(rc))
        for key in ('SUDO_USER', 'SUDO_UID', 'BASH_ENV', 'ENV'):
            env.pop(key, None)
        if sudo:
            env.update(SUDO_USER='fixture-user', SUDO_UID='1234')
        command = ['/bin/bash', str(launcher), *args]
        if not terminal:
            p = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=10)
            return p.returncode, p.stdout + p.stderr
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(root)
            os.execve(command[0], command, env)
        output = b''
        status = None
        try:
            end = time.monotonic() + 10
            while time.monotonic() < end:
                ready, _, _ = select.select([fd], [], [], .1)
                if ready:
                    try:
                        output += os.read(fd, 65536)
                    except OSError as e:
                        if e.errno != errno.EIO:
                            raise
                done, value = os.waitpid(pid, os.WNOHANG)
                if done:
                    status = value
                    break
            assert status is not None, output
        finally:
            if status is None:
                os.kill(pid, 9)
                os.waitpid(pid, 0)
            os.close(fd)
        output = output.decode(errors='replace')
        assert not any(marker in output for marker in ('FRESH_BASH', 'CALLER_ACCOUNT_REFRESH',
                                                       'UNEXPECTED_LATE_PASSWORD_DIALOG', 'SETUP_SUMMARY')), output
        return os.waitstatus_to_exitcode(status), output

    for args, expected in [(['--sync-tools'], 0), (['--sync-tools', '--apply'], 2), (['--sync-tools'], 17)]:
        code, out = run(args=args, terminal=False, rc=17 if expected == 17 else 0)
        assert code == expected and 'SETUP_PAYLOAD_DONE' not in out, out
        assert ('TOOLS_ONLY' in out) == (expected != 2), out
        assert ('RUNNER_ONLY' in out) == (expected == 0), out
    code, out = run()
    assert 'SETUP_LOCALE_NOT_ENGLISH' not in out, out
    assert code == 0 and 'HOSTNAME_VERIFIED: new-host' in out and 'run exec bash' in out, out
    for options in ({'rename': False}, {'terminal': False}, {'args': ['--check']},
                    {'args': ['--resume']}, {'args': ['--software']}, {'rc': 17},
                    {'args': ['--restore-user-login']}, {'args': ['--check-login']},
                    {'rc': 4, 'terminal': False}, {'rc': 4, 'args': ['--software']}):
        code, out = run(**options)
        assert code == options.get('rc', 0) and 'FRESH_BASH' not in out and 'HOSTNAME_VERIFIED:' not in out, (options, code, out)
    code, out = run(sudo=True)
    assert code == 0 and 'HOSTNAME_VERIFIED: new-host' in out, out
    for rc in (3, 4):
        for sudo in (False, True):
            code, out = run(rc=rc, sudo=sudo)
            assert code == rc and 'HOSTNAME_VERIFIED: new-host' in out, (code, out)
        code, out = run(rc=rc, rename=False)
        assert code == rc and 'FRESH_BASH' not in out, (code, out)
print('PASS: setup returns to the existing terminal after a rename and preserves payload status without a late prompt')

completion = ROOT / 'internal/center/assets/manual/ventoy-setup-completion.bash'
subprocess.run(['bash', '-ec', '''
source "$1"
complete -p ventoy-linux-setup.run
COMP_WORDS=(./ventoy-linux-setup.run --check-v)
COMP_CWORD=1
_ventoy_setup_complete
[[ ${COMPREPLY[*]} == --check-version ]]
COMP_WORDS=(/root/ventoy-linux-setup.run --upgrade --)
COMP_CWORD=2
_ventoy_setup_complete
[[ ${COMPREPLY[*]} == '--hostname --keep-passwords' ]]
''', 'completion-fixture', str(completion)], check=True)
print('PASS: Bash offers setup commands and options allowed by the selected command')

osc = completion.with_name('90-ventoy-osc-context.sh')
for mode in ('-i', '+i'):
    subprocess.run(['bash', '--noprofile', '--norc', mode, '-euc', r'''
unset PROMPT_COMMAND PS0 VENTOY_KEEP_OSC_CONTEXT
source "$1"
[[ ! -v PS0 && ! -v PROMPT_COMMAND ]]
PROMPT_COMMAND=('history -a' __systemd_osc_context_precmdline 'echo custom')
PS0='$(__systemd_osc_context_ps0)custom'
PS1='user prompt'
before=$(declare -p PROMPT_COMMAND PS0 PS1)
VENTOY_KEEP_OSC_CONTEXT=1 source "$1"
[[ $(declare -p PROMPT_COMMAND PS0 PS1) == "$before" ]]
source "$1"
source "$1"
if [[ $- == *i* ]]; then
    [[ ${PROMPT_COMMAND[*]} == 'history -a echo custom' && $PS0 == custom && $PS1 == 'user prompt' ]]
    unset PROMPT_COMMAND
    PROMPT_COMMAND='echo __systemd_osc_context_precmdline'
    source "$1"
    [[ $PROMPT_COMMAND == 'echo __systemd_osc_context_precmdline' ]]
else
    [[ $(declare -p PROMPT_COMMAND PS0 PS1) == "$before" ]]
fi
''', 'osc-fixture', str(osc)], check=True, stdin=subprocess.DEVNULL)
print('PASS: Bash filters systemd OSC 3008 while preserving unrelated prompt hooks')

# Exercise prompt expansion around consecutive commands in the same shell.
session = r'''
__systemd_osc_context_precmdline() { printf '\033]3008;end=test;exit=success\033\\'; }
__systemd_osc_context_ps0() { printf '\033]3008;start=test;type=command\033\\'; }
PROMPT_COMMAND=(__systemd_osc_context_precmdline)
PS0='$(__systemd_osc_context_ps0)'
source "$OSC_FIXTURE"
printf 'REA%s\n' DY
echo FIRST
echo SECOND
exit
'''
result = subprocess.run(['bash', '--noprofile', '--norc', '-i'], input=session, text=True,
                        env=dict(os.environ, OSC_FIXTURE=osc.as_posix(), HISTFILE='/dev/null',
                                 VENTOY_KEEP_OSC_CONTEXT='0'), stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, check=True, timeout=10)
before, after = result.stdout.split('READY\n', 1)
assert '\x1b]3008;start=' in before and '\x1b]3008;end=' in before, before
assert '\x1b]3008;' not in after and '\nFIRST\n' in after and '\nSECOND\n' in after, after
