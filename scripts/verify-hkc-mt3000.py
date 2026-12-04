#!/usr/bin/env python3
"""Inspect an HKC GL-MT3000 stock-layout sysupgrade, without device access."""
import argparse
import hashlib
import json
import lzma
from pathlib import Path
import struct
import subprocess
import tarfile
import zlib

BOARD = "glinet,gl-mt3000"
TAR_BOARD = "glinet_gl-mt3000"
PARTITIONS = {
    "BL2": (0, 0x100000), "u-boot-env": (0x100000, 0x80000),
    "Factory": (0x180000, 0x200000), "FIP": (0x380000, 0x200000),
    "log": (0x580000, 0x40000), "ubi": (0x5c0000, 0xf640000),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_fdt(blob):
    require(len(blob) >= 40, "Truncated FDT header")
    magic, total, off, strings_off, _, version, _, _, strings_size, size = struct.unpack_from(">10I", blob)
    require(magic == 0xd00dfeed and version >= 16, "Invalid FDT format")
    require(total <= len(blob) and off + size <= total and strings_off + strings_size <= total,
            "FDT sections outside blob")
    strings = blob[strings_off:strings_off + strings_size]
    end, stack, nodes, finished = off + size, [], {}, False
    while off + 4 <= end:
        token = struct.unpack_from(">I", blob, off)[0]
        off += 4
        if token == 1:
            nul = blob.index(b"\0", off, end)
            stack.append(blob[off:nul].decode("ascii"))
            off = (nul + 4) & ~3
            name = "/".join(stack)
            require(name not in nodes, "Duplicate FDT node")
            nodes[name] = {}
        elif token == 2:
            require(bool(stack), "Unbalanced FDT node")
            stack.pop()
        elif token == 3:
            require(bool(stack) and off + 8 <= end, "Invalid FDT property")
            length, name_off = struct.unpack_from(">II", blob, off)
            off += 8
            require(name_off < len(strings) and off + length <= end, "Invalid FDT property bounds")
            nul = strings.index(b"\0", name_off)
            name = strings[name_off:nul].decode("ascii")
            props = nodes["/".join(stack)]
            require(name not in props, "Duplicate FDT property")
            props[name] = blob[off:off + length]
            off = (off + length + 3) & ~3
        elif token == 4:
            continue
        elif token == 9:
            require(not stack, "Unclosed FDT node")
            finished = True
            break
        else:
            raise ValueError("Unknown FDT token")
    require(finished, "Missing FDT end token")
    return nodes


def text(value):
    return value.rstrip(b"\0").decode("ascii")


def verify_tree(blob):
    nodes = read_fdt(blob)
    require(nodes[""]["compatible"].split(b"\0")[0].decode() == BOARD, "Wrong kernel board identity")
    partitions = {}
    for path, props in nodes.items():
        if "/partitions/partition@" in path and "label" in props:
            require(len(props.get("reg", b"")) == 8, "Invalid partition reg")
            label = text(props["label"])
            require(label not in partitions, "Duplicate partition label")
            partitions[label] = struct.unpack(">II", props["reg"])
            if label in {"BL2", "Factory", "FIP"}:
                require("read-only" in props, "Boot/calibration partition must stay read-only")
    require(partitions == PARTITIONS, "Partition layout differs from the stock GL-MT3000")
    ethernet = "/soc/ethernet@15100000"
    require(text(nodes[ethernet + "/mac@0"]["phy-mode"]) == "2500base-x", "Wrong WAN PHY")
    require(text(nodes[ethernet + "/mac@1"]["phy-mode"]) == "gmii", "Wrong LAN PHY")
    return partitions


def verify_fit(blob):
    nodes = read_fdt(blob)
    conf = text(nodes["/configurations"]["default"])
    config = nodes["/configurations/" + conf]
    kernel_path = "/images/" + text(config["kernel"])
    fdt_path = "/images/" + text(config["fdt"])
    kernel, dt = nodes[kernel_path], nodes[fdt_path]
    require(text(kernel["type"]) == "kernel" and text(kernel["arch"]) == "arm64", "Wrong kernel type")
    require(text(kernel["compression"]) == "lzma", "Bootloader requires LZMA FIT kernel")
    require(kernel["load"] == kernel["entry"] == struct.pack(">I", 0x48000000), "Wrong kernel load/entry")
    require(text(dt["type"]) == "flat_dt" and text(dt["compression"]) == "none", "Wrong FIT DT type")
    for path in (kernel_path, fdt_path):
        data, checks = nodes[path]["data"], 0
        for child, props in nodes.items():
            if child.rsplit("/", 1)[0] != path or "algo" not in props:
                continue
            algorithm = text(props["algo"])
            require(algorithm in ("crc32", "sha1", "sha256"), "Unknown FIT hash algorithm")
            digest = (struct.pack(">I", zlib.crc32(data)) if algorithm == "crc32"
                      else hashlib.new(algorithm, data).digest())
            require(digest == props["value"], "FIT payload hash mismatch")
            checks += 1
        require(checks > 0, "Missing FIT payload hash")
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
    image = decoder.decompress(kernel["data"], max_length=64 * 1024 * 1024)
    require(decoder.eof and image[0x38:0x3c] == b"ARM\x64", "Invalid/oversized ARM64 Image")
    return {"kernel_uncompressed_bytes": len(image), "partitions": verify_tree(dt["data"])}


def verify_tar(image):
    require(image.stat().st_size <= 128 * 1024 * 1024, "Image exceeds conservative RAM upload limit")
    directory = "sysupgrade-" + TAR_BOARD
    with tarfile.open(image, "r:") as archive:
        members = archive.getmembers()
        names = [m.name.rstrip("/") for m in members]
        expected = {directory, directory + "/CONTROL", directory + "/kernel", directory + "/root"}
        require(len(names) == 4 and set(names) == expected, "Unexpected tar members or board directory")
        for member in members:
            require(member.uid == member.gid == 0 and not member.mode & 0o7000, "Unsafe tar ownership/mode")
            require(member.isdir() if member.name.rstrip("/") == directory else member.isfile(), "Unsafe tar entry type")
        control = archive.extractfile(directory + "/CONTROL").read()
        require(control == ("BOARD=" + TAR_BOARD + "\n").encode(), "Wrong CONTROL identity")
        kernel = archive.extractfile(directory + "/kernel").read()
        root = archive.extractfile(directory + "/root").read()
    require(len(root) >= 96 and root[:4] == b"hsqs", "Root is not little-endian squashfs")
    require(struct.unpack_from("<H", root, 28)[0] == 4, "Wrong squashfs version")
    used = struct.unpack_from("<Q", root, 40)[0]
    require(96 <= used <= len(root), "Truncated squashfs")
    leb = 126976
    allocated = sum(((n + leb - 1) // leb) * leb for n in (len(kernel), len(root)))
    # 1970 PEBs observed; reserve bad-block pool, internal overhead and 32MiB data.
    require(allocated + 32 * 1024 * 1024 < (1970 - 40 - 4) * leb, "Insufficient UBI overlay headroom")
    return {"kernel_bytes": len(kernel), "root_bytes": len(root), "squashfs_used_bytes": used,
            "tar_board": TAR_BOARD, **verify_fit(kernel)}


def verify_metadata(metadata):
    require(metadata.get("compat_version", "1.0") == "1.0", "Legacy LuCI cannot upload minor-compat bump")
    require(set(metadata["supported_devices"]) == {BOARD, "glinet,mt3000-snand"},
            "Wrong supported-device list")
    version = metadata.get("version", {})
    require(version.get("target") == "mediatek/filogic", "Wrong metadata target")
    require(version.get("board") == TAR_BOARD, "Wrong metadata profile")
    require(version.get("release") == version.get("version") and bool(version.get("release")), "Missing GL release field")
    import re
    require(bool(re.fullmatch(r"[0-9]{14}", version.get("date", ""))), "Missing GL date field")
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--fwtool", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    result = subprocess.run([str(args.fwtool.resolve()), "-i", "-", str(args.image.resolve())],
                            capture_output=True, check=True)
    metadata = verify_metadata(json.loads(result.stdout))
    report = {"image": args.image.name, "sha256": hashlib.sha256(args.image.read_bytes()).hexdigest(),
              "metadata": metadata, **verify_tar(args.image), "offline_checks_passed": True,
              "hardware_boot_validated": False}
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
