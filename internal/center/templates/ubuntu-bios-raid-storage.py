import os
from pathlib import Path
import re
import sys
import tempfile

import yaml

{{.UbuntuSizes}}

ALLOWED_LEVELS = ("raid0", "raid1", "raid5", "raid10")


def bind_bios_raid(config_path, disk, container, level, members):
    uefi = {{if eq .Machine.Firmware "uefi"}}True{{else}}False{{end}}
    if not uefi:
        raise ValueError("Ubuntu automatic installation on BIOS IMSM RAID requires UEFI firmware")
    if not re.fullmatch(r"md[0-9]+", disk) or not re.fullmatch(r"md[0-9]+", container) or disk == container:
        raise ValueError("Invalid BIOS IMSM RAID volume or container name")
    if level not in ALLOWED_LEVELS:
        raise ValueError("Unsupported BIOS IMSM RAID level: " + str(level))
    if len(members) < 2 or len(set(members)) != len(members) or not all(
        re.fullmatch(r"[a-zA-Z0-9_-]+", name) for name in members
    ):
        raise ValueError("BIOS IMSM RAID requires at least two distinct verified member disk names")

    path = Path(config_path)
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("Invalid autoinstall configuration")
    config = document.get("autoinstall", document)
    if not isinstance(config, dict) or config.get("version") != 1:
        raise ValueError("Unsupported autoinstall configuration")
    storage = config.get("storage", {})
    if not isinstance(storage, dict) or set(storage) != {"layout", "grub"}:
        raise ValueError("Unexpected storage configuration")
    if storage["grub"] != {"reorder_uefi": False, "remove_duplicate_entries": False}:
        raise ValueError("Unexpected boot order configuration")
    if storage["layout"] != {"name": "direct", "match": {"path": "/dev/ventoy-center-unverified"}}:
        raise ValueError("Unexpected storage layout; refusing to select a BIOS RAID volume")

    sizes = storage_sizes()
    actions = []
    member_ids = []
    for index, name in enumerate(members):
        disk_id = "vc-imsm-disk-%d" % index
        member_ids.append(disk_id)
        actions.append({
            "id": disk_id,
            "type": "disk",
            "path": "/dev/" + name,
            "preserve": True,
            "grub_device": False,
        })
    # Preserve the existing Intel IMSM container and logical volume metadata;
    # wipe only the logical volume's partition table/superblock and create GPT.
    # Curtin's RAID schema enforces oneOf(devices, container): container carries
    # devices, while the logical volume carries only container. Both carry
    # explicit "path" so Subiquity 24.04/26.04 binds Raid._info from probe_data.
    actions.extend([
        {
            "id": "vc-imsm-container",
            "type": "raid",
            "name": container,
            "path": "/dev/" + container,
            "raidlevel": "container",
            "metadata": "imsm",
            "devices": member_ids,
            "spare_devices": [],
            "preserve": True,
        },
        {
            "id": "vc-imsm-vol",
            "type": "raid",
            "name": disk,
            "path": "/dev/" + disk,
            "raidlevel": level,
            "container": "vc-imsm-container",
            "preserve": True,
            "wipe": "superblock",
            "ptable": "gpt",
        },
        {
            "id": "vc-boot",
            "type": "partition",
            "device": "vc-imsm-vol",
            "number": 1,
            "size": 1073741824,
            "flag": "boot",
            "grub_device": True,
            "wipe": "superblock",
            "preserve": False,
        },
        {
            "id": "vc-boot-format",
            "type": "format",
            "volume": "vc-boot",
            "fstype": "fat32",
            "preserve": False,
        },
        {
            "id": "vc-boot-mount",
            "type": "mount",
            "device": "vc-boot-format",
            "path": "/boot/efi",
        },
        {
            "id": "vc-linux-boot",
            "type": "partition",
            "device": "vc-imsm-vol",
            "number": 2,
            "size": 2147483648,
            "wipe": "superblock",
            "preserve": False,
        },
        {
            "id": "vc-linux-boot-format",
            "type": "format",
            "volume": "vc-linux-boot",
            "fstype": "ext4",
            "preserve": False,
        },
        {
            "id": "vc-linux-boot-mount",
            "type": "mount",
            "device": "vc-linux-boot-format",
            "path": "/boot",
        },
    ])
    for number, (name, mib) in enumerate(sizes, 3):
        volume = "vc-" + name
        actions.extend([
            {
                "id": volume,
                "type": "partition",
                "device": "vc-imsm-vol",
                "number": number,
                "size": -1 if mib is None else mib * 1048576,
                "wipe": "superblock",
                "preserve": False,
            },
            {
                "id": volume + "-format",
                "type": "format",
                "volume": volume,
                "fstype": "swap" if name == "swap" else {{yaml .DataFilesystem}},
                "preserve": False,
            },
            {
                "id": volume + "-mount",
                "type": "mount",
                "device": volume + "-format",
                "path": "none" if name == "swap" else "/" if name == "root" else "/" + name,
            },
        ])
    storage.pop("layout")
    storage["config"] = actions

    pending = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=".ventoy-biosraid-", delete=False,
        ) as stream:
            pending = stream.name
            os.fchmod(stream.fileno(), 0o600)
            yaml.safe_dump(document, stream, default_flow_style=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, path)
        pending = None
    finally:
        if pending is not None:
            os.unlink(pending)


if __name__ == "__main__":
    bind_bios_raid("/autoinstall.yaml", sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:])
