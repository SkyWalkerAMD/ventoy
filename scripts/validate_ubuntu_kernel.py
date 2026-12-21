"""Test kernel selection before the destructive claim, using temporary YAML."""
import ast
import copy
from pathlib import Path
import re
import tempfile
from unittest.mock import patch

import yaml


def check_kernel_binding(config):
    early = config["early-commands"][0]
    source = re.search(r"<<'VC_UBUNTU_KERNEL'\n(.*?)\nVC_UBUNTU_KERNEL", early, re.S)
    assert source
    assert source.end() < early.index('--data \'{"state":"installing"}\'')
    namespace = {"__name__": "kernel_fixture"}
    exec(compile(source[1], "ubuntu-kernel.py", "exec"), namespace)
    lock = namespace["lock_installer_kernel"]
    media_metadata = namespace["media_kernel_metadata"]
    release = "5.15.0-78-generic"
    packages = (
        "linux-image-5.15.0-78-generic\t5.15.0-78.85\tinstalled\n"
        "linux-modules-5.15.0-78-generic\t5.15.0-78.85\tinstalled\n"
        "linux-generic\t5.15.0.78.75\tinstalled\n"
        "linux-image-5.15.0-79-generic\t5.15.0-79.86\tconfig-files\n"
        "linux-firmware\t20220329.git681281e4-0ubuntu3.14\tinstalled\n"
        "curl\t7.81.0-1ubuntu1.13\tinstalled\n"
    )
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "autoinstall.yaml"
        pool = Path(directory) / 'pool'
        pool.mkdir()
        for name in ('linux-image-' + release, 'linux-modules-' + release,
                     'linux-image-5.15.0-99-generic'):
            (pool / (name + '_5.15.0-78.85_amd64.deb')).touch()

        def metadata(args, **kwargs):
            name = Path(args[2]).name.split('_')[0]
            return {'Package': name, 'Version': '5.15.0-78.85', 'Architecture': 'amd64'}[args[3]]

        with patch.object(namespace['subprocess'], 'check_output', side_effect=metadata):
            media = media_metadata(release, pool)
            assert 'linux-image-' + release + '\t5.15.0-78.85\tinstalled' in media
            assert '5.15.0-99' not in media
            (pool / ('linux-modules-' + release + '_5.15.0-78.85_amd64.deb')).unlink()
            try:
                media_metadata(release, pool)
            except ValueError:
                pass
            else:
                raise AssertionError('Accepted media missing the exact kernel modules')
        for wrapped in (False, True):
            original = copy.deepcopy(config)
            document = {"autoinstall": original} if wrapped else original
            path.write_text(yaml.safe_dump(document), encoding="utf-8")
            lock(path, release, packages)
            result = yaml.safe_load(path.read_text(encoding="utf-8"))
            actual = result["autoinstall"] if wrapped else result
            assert actual.pop("kernel") == {"package": "linux-image-" + release}
            pins = actual["apt"].pop("preferences")
            assert len(pins) == 4
            assert pins[0] == {"package": "linux-generic", "pin": "version 5.15.0.78.75", "pin-priority": 1001}
            assert pins[-1]["pin-priority"] == -1 and "linux-image*" in pins[-1]["package"]
            assert "linux-firmware" not in str(pins) and "5.15.0-79" not in str(pins)
            apt_conf = actual["apt"].pop("conf")
            assert 'Package-Blacklist { ".*"; }' in apt_conf
            original_conf = original["apt"].pop("conf", "")
            assert apt_conf.startswith(original_conf), "Existing signature/retry policy lost"
            assert result == document, "Unrelated installer settings changed"
        for bad_release, bad_packages in (("5.15.0-99-generic", packages), (release, ""), ("../bad", packages), (release, packages.replace("5.15.0-78.85", "*"))):
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            before = path.read_bytes()
            try:
                lock(path, bad_release, bad_packages)
            except ValueError:
                pass
            else:
                raise AssertionError("Accepted missing or invalid kernel metadata")
            assert path.read_bytes() == before
        for extra in ({"kernel": {"flavor": "hwe"}}, {"apt": {"preferences": []}}):
            path.write_text(yaml.safe_dump({**config, **extra}), encoding="utf-8")
            before = path.read_bytes()
            try:
                lock(path, release, packages)
            except ValueError:
                pass
            else:
                raise AssertionError("Overwrote an unexpected kernel policy")
            assert path.read_bytes() == before
        # When linux-modules-extra-<release> is available, install and pin it
        # without duplicating entries, overwriting existing packages, or adding headers.
        extra_pkg = "linux-modules-extra-" + release
        headers_pkg = "linux-headers-" + release
        packages_with_extra = (
            packages
            + extra_pkg + "\t5.15.0-78.85\tinstalled\n"
            + headers_pkg + "\t5.15.0-78.85\tinstalled\n"
        )
        # 1) Existing packages list preserved + extra appended once.
        base_doc = copy.deepcopy(config)
        base_doc["packages"] = ["curl", "mdadm", "lvm2"]
        path.write_text(yaml.safe_dump(base_doc), encoding="utf-8")
        lock(path, release, packages_with_extra)
        got = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert got["packages"] == ["curl", "mdadm", "lvm2", extra_pkg]
        assert headers_pkg not in got["packages"]
        assert any(p["package"] == extra_pkg and p["pin-priority"] == 1001 for p in got["apt"]["preferences"])
        # 2) Already contains extra_pkg -> no duplicate.
        path.write_text(yaml.safe_dump(got), encoding="utf-8")
        got2_input = yaml.safe_load(path.read_text(encoding="utf-8"))
        got2_input.pop("kernel")
        got2_input["apt"].pop("preferences")
        path.write_text(yaml.safe_dump(got2_input), encoding="utf-8")
        lock(path, release, packages_with_extra)
        assert yaml.safe_load(path.read_text(encoding="utf-8"))["packages"].count(extra_pkg) == 1
        # 3) No packages key -> created only when extra_pkg is present.
        no_pkg = copy.deepcopy(config)
        no_pkg.pop("packages", None)
        path.write_text(yaml.safe_dump(no_pkg), encoding="utf-8")
        lock(path, release, packages)
        assert "packages" not in yaml.safe_load(path.read_text(encoding="utf-8"))
        path.write_text(yaml.safe_dump(no_pkg), encoding="utf-8")
        lock(path, release, packages_with_extra)
        assert yaml.safe_load(path.read_text(encoding="utf-8"))["packages"] == [extra_pkg]
        # 4) Invalid packages type fails closed leaving file unchanged.
        for bad_pkgs in ("curl", ["curl", 123], None):
            bad_doc = copy.deepcopy(config)
            bad_doc["packages"] = bad_pkgs
            path.write_text(yaml.safe_dump(bad_doc), encoding="utf-8")
            before = path.read_bytes()
            try:
                lock(path, release, packages_with_extra)
            except ValueError:
                pass
            else:
                raise AssertionError(f"Accepted invalid packages field: {bad_pkgs!r}")
            assert path.read_bytes() == before
        # 5) PyYAML compatibility (Ubuntu 20.04.3 lacks sort_keys keyword).
        tree = ast.parse(source[1])
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "safe_dump":
                assert all(kw.arg != "sort_keys" for kw in node.keywords), "safe_dump must not pass sort_keys"
        # 6) Mismatched linux-modules-extra version fails closed.
        mismatch_pkgs = packages + extra_pkg + "\t5.15.0-78.99\tinstalled\n"
        path.write_text(yaml.safe_dump(no_pkg), encoding="utf-8")
        before = path.read_bytes()
        try:
            lock(path, release, mismatch_pkgs)
        except ValueError:
            pass
        else:
            raise AssertionError("Accepted mismatched linux-modules-extra version")
        assert path.read_bytes() == before
        # 7) Symlinked config_path is refused.
        sym = Path(directory) / "autoinstall-link.yaml"
        sym.symlink_to(path)
        try:
            lock(sym, release, packages_with_extra)
        except ValueError:
            pass
        else:
            raise AssertionError("Accepted symlinked autoinstall.yaml")
        # 8) media_kernel_metadata includes linux-modules-extra-<release> when present.
        extra_deb = pool / (extra_pkg + "_5.15.0-78.85_amd64.deb")
        mod_deb = pool / ("linux-modules-" + release + "_5.15.0-78.85_amd64.deb")
        mod_deb.touch()
        extra_deb.touch()
        with patch.object(namespace['subprocess'], 'check_output', side_effect=metadata):
            media_extra = media_metadata(release, pool)
            assert extra_pkg + "\t5.15.0-78.85\tinstalled" in media_extra
