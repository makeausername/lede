#!/usr/bin/env python3
"""Add legacy ESP paths to the compiled image without rebuilding its kernel/root.

Only the FAT boot partition and image metadata/gzip container are changed.
All physical disks and router connections are outside this tool's scope.
"""
import argparse
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import shlex
import shutil
import struct
import subprocess


def require(value, message):
    if not value:
        raise ValueError(message)


def run(*arguments):
    return subprocess.check_output([str(a) for a in arguments])


def digest_region(path, offset, length):
    digest = hashlib.sha256()
    with path.open('rb') as f:
        f.seek(offset)
        while length:
            block = f.read(min(length, 4 * 1024 * 1024))
            require(bool(block), 'Truncated region')
            digest.update(block)
            length -= len(block)
    return digest.hexdigest()


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--image', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--work-dir', type=Path, required=True)
    p.add_argument('--compiled-source-commit', required=True)
    p.add_argument('--assembly-source-commit', required=True)
    p.add_argument('--report', type=Path, required=True)
    a = p.parse_args()
    source = Path(__file__).resolve().parents[1]
    require(a.image.is_file(), 'Input must be a regular compiled-image file')
    spec = importlib.util.spec_from_file_location('verify', source / 'scripts/verify-hkc-n100-image.py')
    verify = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verify)
    profiles = json.loads((a.image.parent / 'profiles.json').read_text())
    recorded = [i['sha256'] for i in profiles['profiles']['hkc_n100']['images']
                if i['name'] == a.image.name]
    require(recorded == [verify.sha(a.image)], 'Compiled image differs from its build profile checksum')
    work = a.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    disk = work / 'disk.img'
    verify.decompress_image(a.image.resolve(), disk)
    with disk.open('rb') as f:
        layout = verify.inspect_gpt(f.read(34 * 512))
        verify.inspect_alternate_gpt(disk, layout)
        f.seek(132096 * 512)
        header = f.read(96)
        require(header[:4] == b'hsqs', 'Compiled root is not SquashFS')
        size = struct.unpack_from('<Q', header, 40)[0]
        require(96 < size < 1835008 * 512, 'Root exceeds audited geometry')
        f.seek(132096 * 512)
        (work / 'root.squashfs').write_bytes(f.read(size))
        f.seek(512 * 512)
        (work / 'boot.fat').write_bytes(f.read(131072 * 512))
    # Execute the packaged official fwtool with its own musl loader/libraries.
    # The tool reads/writes only the explicit regular-image paths below.
    native = work / 'native-root'
    run('unsquashfs', '-no-progress', '-d', native, work / 'root.squashfs')
    loaders = list((native / 'lib').glob('ld-musl-*.so.1'))
    require(len(loaders) == 1 and (native / 'usr/bin/fwtool').is_file(), 'Missing native metadata tool')
    wrapper = source / 'staging_dir/host/bin/fwtool'
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    wrapper.write_text('#!/bin/sh\nexec ' + shlex.quote(str(loaders[0])) + ' --library-path ' +
                       shlex.quote(str(native / 'lib') + ':' + str(native / 'usr/lib')) + ' ' +
                       shlex.quote(str(native / 'usr/bin/fwtool')) + ' "$@"\n')
    wrapper.chmod(0o755)
    metadata_file = work / 'metadata.json'
    run(wrapper, '-i', metadata_file, a.image.resolve())
    metadata = json.loads(metadata_file.read_text())
    require(metadata.get('supported_devices') == ['hkc-n100-4port', 'default-string'], 'Wrong build profile')
    require(metadata['version']['target'] == 'x86/64', 'Wrong compiled target')
    descriptor = metadata.get('hkc_n100', {})
    require(descriptor == {'bios_family': 'BKHD1264NP124LV', 'nic_pci_id': '8086:125c',
                            'wan_pci': '0000:01:00.0'}, 'Wrong compiled hardware descriptor')
    root_before = digest_region(disk, 132096 * 512, 1835008 * 512)
    protected_before = digest_region(disk, 0, 512 * 512)
    fat = work / 'boot.fat'
    if subprocess.run(['mdir', '-i', str(fat), '::/grub'], stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode:
        run('mmd', '-i', fat, '::/grub')
    aliases = {}
    for canonical, alias in (('/boot/vmlinuz', '/vmlinuz'),
                             ('/boot/grub/boot.img', '/grub/boot.img'),
                             ('/boot/grub/core.img', '/grub/core.img')):
        content = run('mtype', '-i', fat, '::' + canonical)
        local = work / ('alias-' + Path(alias).name)
        local.write_bytes(content)
        run('mcopy', '-o', '-i', fat, local, '::' + alias)
        require(run('mtype', '-i', fat, '::' + alias) == content, 'Alias differs: ' + alias)
        aliases[alias] = hashlib.sha256(content).hexdigest()
    chain = source / 'custom/hkc-n100-legacy-grub.cfg'
    run('mcopy', '-o', '-i', fat, chain, '::/grub/grub.cfg')
    require(run('mtype', '-i', fat, '::/grub/grub.cfg') == chain.read_bytes(), 'Legacy GRUB chain differs')
    require(fat.stat().st_size == 131072 * 512, 'FAT image size changed')
    with disk.open('r+b') as f, fat.open('rb') as boot:
        f.seek(512 * 512)
        shutil.copyfileobj(boot, f, 1024 * 1024)
    require(digest_region(disk, 132096 * 512, 1835008 * 512) == root_before, 'Compiled root changed')
    require(digest_region(disk, 0, 512 * 512) == protected_before, 'MBR/GPT/BIOS embedding changed')
    verify.inspect_alternate_gpt(disk, layout)
    metadata['hkc_n100'].update({'compiled_source_commit': a.compiled_source_commit,
                                  'assembly_source_commit': a.assembly_source_commit,
                                  'legacy_esp_paths': True})
    metadata_file.write_text(json.dumps(metadata, separators=(',', ':')) + '\n')
    a.output.parent.mkdir(parents=True, exist_ok=True)
    require(not a.output.exists(), 'Refusing to overwrite assembled image')
    with disk.open('rb') as raw, a.output.open('wb') as target:
        with gzip.GzipFile(filename='', fileobj=target, mode='wb', mtime=0, compresslevel=9) as gz:
            shutil.copyfileobj(raw, gz, 1024 * 1024)
    run(wrapper, '-I', metadata_file, a.output.resolve())
    report = {'compiled_source_commit': a.compiled_source_commit,
              'assembly_source_commit': a.assembly_source_commit,
              'compiled_image_sha256': verify.sha(a.image), 'assembled_image_sha256': verify.sha(a.output),
              'compiled_root_partition_sha256': root_before,
              'compiled_root_partition_unchanged': True, 'mbr_gpt_and_bios_embedding_unchanged': True,
              'legacy_esp_alias_sha256': aliases, 'legacy_grub_chains_to_canonical_config': True,
              'root_partuuid': layout['root_partuuid'],
              'image_signature': 'No image signature appended; integrity is verified by SHA256 and fwtool metadata CRC.',
              'limitations': ['This tool assembles regular image files; it does not validate physical boot.']}
    a.report.write_text(json.dumps(report, indent=2) + '\n')
    print('PASS assembled legacy ESP compatibility; compiled root/kernel and partition layout retained')


if __name__ == '__main__':
    main()
