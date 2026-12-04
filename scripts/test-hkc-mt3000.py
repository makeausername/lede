#!/usr/bin/env python3
"""Regression checks for the GL.iNet stock upload and immutable flash layout."""
import importlib.util
import io
from pathlib import Path
import struct
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("verify_mt3000", ROOT / "scripts/verify-hkc-mt3000.py")
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


def make_fdt(partitions=None, board=verify.BOARD):
    """Encode independent minimal DT fixtures, using the public FDT format."""
    names, strings = {}, bytearray()
    def prop(name, data):
        if name not in names:
            names[name] = len(strings)
            strings.extend(name.encode() + b"\0")
        return struct.pack(">III", 3, len(data), names[name]) + data + b"\0" * (-len(data) % 4)
    def node(name, properties=b"", children=b""):
        raw = name.encode() + b"\0"
        return struct.pack(">I", 1) + raw + b"\0" * (-len(raw) % 4) + properties + children + struct.pack(">I", 2)
    children = b""
    for label, (offset, size) in (partitions or verify.PARTITIONS).items():
        properties = prop("label", label.encode() + b"\0") + prop("reg", struct.pack(">II", offset, size))
        if label != "ubi":
            properties += prop("read-only", b"")
        children += node(f"partition@{offset:x}", properties)
    spi = node("spi@1100a000", children=node("flash@0", children=node("partitions", children=children)))
    eth = node("ethernet@15100000", children=node("mac@0", prop("phy-mode", b"2500base-x\0"))
               + node("mac@1", prop("phy-mode", b"gmii\0")))
    body = node("", prop("compatible", board.encode() + b"\0mediatek,mt7981\0"), node("soc", children=spi + eth))
    body += struct.pack(">I", 9)
    return struct.pack(">10I", 0xd00dfeed, 56 + len(body) + len(strings), 56, 56 + len(body), 40,
                       17, 16, 0, len(strings), len(body)) + bytes(16) + body + strings


class MT3000Tests(unittest.TestCase):
    def test_stock_gl_mt3000_layout(self):
        self.assertEqual(verify.verify_tree(make_fdt()), verify.PARTITIONS)

    def test_reject_128mb(self):
        partitions = {**verify.PARTITIONS, "ubi": (0x5c0000, 0x4000000)}
        with self.assertRaises(ValueError):
            verify.verify_tree(make_fdt(partitions))

    def test_reject_uboot_mod(self):
        partitions = {**verify.PARTITIONS, "ubi": (0x600000, 0xf000000)}
        with self.assertRaises(ValueError):
            verify.verify_tree(make_fdt(partitions))

    def test_reject_wrong_board(self):
        for board in ("netcore,n60-pro", "cudy,tr3000-v1", "glinet,mt3000-snand"):
            with self.subTest(board=board), self.assertRaises(ValueError):
                verify.verify_tree(make_fdt(board=board))

    def test_reject_truncated_dtb(self):
        with self.assertRaises(ValueError):
            verify.read_fdt(make_fdt()[:-1])

    def test_metadata_alias_and_legacy_compat(self):
        metadata = {"supported_devices": [verify.BOARD, "glinet,mt3000-snand"],
                    "version": {"target": "mediatek/filogic", "board": verify.TAR_BOARD,
                                "release": "HKC", "version": "HKC", "date": "20261204090000"}}
        verify.verify_metadata(metadata)
        for change in ({"compat_version": "1.1"}, {"supported_devices": ["cudy,tr3000-v1"]}):
            with self.assertRaises(ValueError):
                verify.verify_metadata({**metadata, **change})

    def test_reject_wrong_tar_directory_and_links(self):
        for board, linked in (("cudy_tr3000-v1-256mb", False), (verify.TAR_BOARD, True)):
            with self.subTest(board=board, linked=linked), tempfile.TemporaryDirectory() as directory:
                image = Path(directory) / "image.bin"
                with tarfile.open(image, "w") as archive:
                    prefix = "sysupgrade-" + board
                    entry = tarfile.TarInfo(prefix)
                    entry.type = tarfile.DIRTYPE
                    archive.addfile(entry)
                    for name in ("CONTROL", "kernel", "root"):
                        data = ("BOARD=" + board + "\n").encode() if name == "CONTROL" else b"data"
                        entry = tarfile.TarInfo(prefix + "/" + name)
                        entry.size = len(data)
                        if linked and name == "kernel":
                            entry.type, entry.linkname, entry.size = tarfile.SYMTYPE, "/dev/mtd0", 0
                        archive.addfile(entry, io.BytesIO(data))
                with self.assertRaises(ValueError):
                    verify.verify_tar(image)

    def test_profile_and_network_scope(self):
        config = (ROOT / "configs/hkc-gl-mt3000.config").read_text()
        devices = [line for line in config.splitlines() if line.startswith("CONFIG_TARGET_") and "_DEVICE_" in line and line.endswith("=y")]
        self.assertEqual(devices, ["CONFIG_TARGET_mediatek_filogic_DEVICE_glinet_gl-mt3000=y"])
        self.assertIn('CONFIG_TARGET_PREINIT_IP="192.168.8.1"', config)
        preinit = (ROOT / "target/linux/mediatek/base-files/lib/preinit/05_set_preinit_iface").read_text()
        block = preinit.split("glinet,gl-mt3000)")[1].split(";;")[0]
        self.assertIn("ifname=eth1", block)

    def test_reject_missing_gl_metadata_fields(self):
        version = {"target": "mediatek/filogic", "board": verify.TAR_BOARD,
                   "release": "HKC", "version": "HKC", "date": "20261204090000"}
        for field in ("board", "release", "date"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify.verify_metadata({"supported_devices": [verify.BOARD, "glinet,mt3000-snand"],
                    "version": {key: value for key, value in version.items() if key != field}})


if __name__ == "__main__":
    unittest.main(verbosity=2)
