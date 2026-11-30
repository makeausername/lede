#!/usr/bin/env python3
"""Boot the exact generated disk with OVMF/NVMe and a disposable qcow2 layer.

This checks UEFI/GRUB/kernel/rootfs startup. Emulated PCI adapters do not model
the physical I226-V hardware; factory networking has a separate packaged test.
"""
import argparse
import json
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--disk', type=Path, required=True)
    p.add_argument('--report', type=Path, required=True)
    p.add_argument('--log', type=Path, required=True)
    p.add_argument('--kernel', type=Path)
    p.add_argument('--root-partuuid')
    a = p.parse_args()
    pair = next(((Path('/usr/share/OVMF') / code, Path('/usr/share/OVMF') / variables)
                 for code, variables in (('OVMF_CODE.fd', 'OVMF_VARS.fd'),
                                         ('OVMF_CODE_4M.fd', 'OVMF_VARS_4M.fd'))
                 if (Path('/usr/share/OVMF') / code).is_file()), None)
    assert pair and pair[1].is_file(), 'OVMF code and vars are required'
    captured = bytearray()
    with tempfile.TemporaryDirectory(prefix='n100-uefi-') as temporary:
        out = Path(temporary)
        shutil.copyfile(pair[1], out / 'vars.fd')
        subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-F', 'raw',
                        '-b', str(a.disk.resolve()), str(out / 'test.qcow2')], check=True)
        command = ['qemu-system-x86_64', '-machine', 'q35,accel=tcg', '-cpu', 'max',
                   '-m', '1024', '-smp', '2', '-display', 'none', '-monitor', 'none',
                   '-serial', 'stdio', '-net', 'none', '-no-reboot',
                   '-drive', f'if=pflash,format=raw,readonly=on,file={pair[0]}',
                   '-drive', f'if=pflash,format=raw,file={out / "vars.fd"}',
                   '-drive', f'if=none,format=qcow2,id=os,file={out / "test.qcow2"}',
                   '-device', 'nvme,drive=os,serial=HKC-N100-TEST', '-boot', 'order=c']
        if a.kernel:
            assert a.root_partuuid, 'EFI-stub kernel test needs the root PARTUUID'
            command += ['-kernel', str(a.kernel.resolve()), '-append',
                        'root=PARTUUID=' + a.root_partuuid +
                        ' rootwait console=tty0 console=ttyS0,115200n8 noinitrd hkc_efi_stub_test=1']
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
        chunks = queue.Queue()
        def reader():
            while block := proc.stdout.read1(4096):
                chunks.put(block)
            chunks.put(None)
        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        deadline = time.monotonic() + 240
        activated = sent = success = False
        try:
            while time.monotonic() < deadline:
                try:
                    block = chunks.get(timeout=1)
                except queue.Empty:
                    if proc.poll() is not None:
                        break
                    continue
                if block is None:
                    break
                captured.extend(block)
                if not activated and b'Please press Enter to activate this console' in captured:
                    proc.stdin.write(b'\n'); proc.stdin.flush(); activated = True
                if not sent and re.search(rb'root@[^\r\n]{0,90}#', captured):
                    proc.stdin.write(b"cat /proc/cmdline; cat /proc/mounts; test -r /etc/openwrt_release && printf '\\nHKC_UEFI_ROOT_OK\\n'\n")
                    proc.stdin.flush(); sent = True
                if re.search(rb'(?m)^HKC_UEFI_ROOT_OK\r?$', captured):
                    success = True
                    break
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.wait(timeout=10)
            thread.join(timeout=3)
            a.log.write_bytes(captured)
        text = captured.decode('utf-8', 'replace')
        assert success, 'UEFI/NVMe boot did not reach the serial root shell; see ' + str(a.log)
        assert re.search(r' /rom squashfs ro[, ]', text), 'Packaged SquashFS root was not mounted'
        assert re.search(r' /overlay (?:f2fs|ext4) rw[, ]', text), 'Writable factory overlay was not mounted'
        assert not re.search(r'Kernel panic|not syncing|VFS: Unable to mount root', text), 'Kernel/root boot failure'
        if a.kernel:
            assert 'hkc_efi_stub_test=1' in text, 'Firmware fell back to the standard loader instead of EFI-stub handover'
        result = {'uefi_nvme_boot_passed': True, 'serial_root_shell_reached': True,
                  'squashfs_and_writable_overlay_mounted': True,
                  'host_network_access': False, 'source_disk_modified': False,
                  'boot_mode': 'EFI-stub kernel handover' if a.kernel else 'standard EFI fallback loader',
                  'tested_with': 'OVMF, QEMU q35/NVMe, disposable qcow2 backing the exact raw build image',
                  'limitations': ['This emulation does not validate physical N100/I226-V hardware or throughput.']}
        a.report.write_text(json.dumps(result, indent=2) + '\n')
        print('PASS exact disk image UEFI/NVMe boot, serial shell, SquashFS and writable factory overlay')


if __name__ == '__main__':
    main()
