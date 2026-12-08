#!/usr/bin/env python3
"""Rebuild the offline script and source-inclusive tarball using Go and Python stdlib."""
from pathlib import Path
import argparse
import base64
import gzip
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent
SOURCE_FILES = (
    '.gitignore', 'README.txt', 'build-release.py', 'install.sh', 'setup-header.sh',
    'src/compat_test.go', 'src/go.mod', 'src/main.go', 'src/platform_linux.go',
    'src/platform_windows.go', 'src/proc.go', 'src/proc_test.go', 'src/scheduling.go',
    'src/scheduling_test.go',
)
GENERATED_FILES = ('p95-priority', 'BUILD-VERIFICATION.json', 'SHA256SUMS')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def copy_sources(source, package):
    for name in SOURCE_FILES:
        path = source/name
        if path.resolve() != path or not path.is_file():
            raise ValueError('missing or redirected release source: ' + name)
        dest = package/name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)


def build(args, package, output):
    version = re.search(r'const version = "([0-9.]+)"', (package/'src/main.go').read_text()).group(1)
    env = dict(os.environ, GOTOOLCHAIN='local', CGO_ENABLED='0')
    env.pop('GOOS', None)
    env.pop('GOARCH', None)
    subprocess.run([args.go, 'test', './...'], cwd=package/'src', env=env, check=True)
    env.update(GOOS='linux', GOARCH='amd64', GOAMD64='v1')
    subprocess.run([args.go, 'vet', './...'], cwd=package/'src', env=env, check=True)
    subprocess.run([args.go, 'build', '-trimpath', '-buildvcs=false', '-ldflags=-s -w', '-o', str(package/'p95-priority'), '.'],
                   cwd=package/'src', env=env, check=True)
    for name in ('install.sh', 'setup-header.sh'):
        subprocess.run([args.bash, '-n', str(package/name)], check=True)
    binary = (package/'p95-priority').read_bytes()
    header = struct.unpack_from('<16sHHIQQQIHHHHHH', binary)
    assert binary[:6] == b'\x7fELF\x02\x01' and header[2] == 62
    assert 3 not in [struct.unpack_from('<I', binary, header[5]+i*header[9])[0] for i in range(header[10])]
    report = dict(version=version, target='linux/amd64', static=True, cgo_enabled=False,
                  validation={'go_tests':'passed', 'linux_vet':'passed', 'linux_cross_build':'passed',
                              'bash_syntax':'passed', 'hardware_stress':'not run; verify on target after installation'},
                  scope='Independent runtime helper; Linux selfcheck executes at installation time.')
    (package/'BUILD-VERIFICATION.json').write_text(json.dumps(report,indent=2)+'\n', encoding='utf-8', newline='\n')
    files = sorted(SOURCE_FILES + GENERATED_FILES)
    manifest = ''.join(sha(package/name)+'  '+name+'\n' for name in files if name != 'SHA256SUMS')
    (package/'SHA256SUMS').write_text(manifest, encoding='ascii', newline='\n')
    archive = output/('p95-priority-helper-%s-linux-amd64.tar.gz'%version)
    with archive.open('wb') as raw:
        with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as gz:
            with tarfile.open(fileobj=gz,mode='w') as tf:
                for name in ['', 'src'] + files:
                    path = package/name
                    member='p95-priority-helper'+('/'+name if name else '')
                    info=tf.gettarinfo(str(path),arcname=member)
                    assert info.isfile() or info.isdir()
                    info.uid=info.gid=info.mtime=0
                    info.uname=info.gname='root'
                    info.mode=0o755 if path.is_dir() or path.name in ('p95-priority','install.sh','build-release.py') else 0o644
                    if path.is_file():
                        with path.open('rb') as src: tf.addfile(info,src)
                    else: tf.addfile(info)
    text=(package/'setup-header.sh').read_text(encoding='utf-8')
    for key,value in {'VERSION':version,'ARCHIVE_SHA':sha(archive),'MANIFEST_SHA':sha(package/'SHA256SUMS'),
                      'BINARY_SHA':sha(package/'p95-priority')}.items():
        text=text.replace('@'+key+'@',value)
    assert not re.search(r'@[A-Z_]+@',text)
    script=output/'p95-priority-setup.sh'
    script.write_text(text.rstrip('\n')+'\n'+base64.encodebytes(archive.read_bytes()).decode('ascii'),encoding='ascii',newline='\n')
    subprocess.run([args.bash, str(script), '--version'],check=True)
    subprocess.run([args.bash, str(script), '--help'],check=True,stdout=subprocess.DEVNULL)
    for path in (archive,script):
        Path(str(path)+'.sha256').write_text(sha(path)+'  '+path.name+'\n',encoding='ascii',newline='\n')
    with tarfile.open(archive,'r:gz') as tf:
        for line in manifest.splitlines():
            digest,name=line.split('  ',1)
            assert hashlib.sha256(tf.extractfile('p95-priority-helper/'+name).read()).hexdigest()==digest
    return version, archive, script


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--go', default='go')
    parser.add_argument('--bash', default='bash')
    parser.add_argument('--output', type=Path, default=ROOT.parent)
    args = parser.parse_args()
    output = args.output.resolve()
    if output == ROOT or ROOT in output.parents:
        parser.error('--output must be outside the helper source directory')
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.p95-build-', dir=output) as temp:
        work = Path(temp)
        package = work/'p95-priority-helper'
        copy_sources(ROOT, package)
        version, archive, script = build(args, package, work)
        # Keep the source-directory install.sh entry point usable after building.
        for name in GENERATED_FILES:
            shutil.copy2(package/name, ROOT/name)
        for item in (archive, script, Path(str(archive)+'.sha256'), Path(str(script)+'.sha256')):
            item.replace(output/item.name)
    print(json.dumps({'version':version,'script':str(output/script.name),'script_bytes':(output/script.name).stat().st_size,
                      'script_sha256':sha(output/script.name),'archive':str(output/archive.name)},indent=2))


if __name__=='__main__':
    main()
