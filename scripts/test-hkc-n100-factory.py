#!/usr/bin/env python3
"""Exercise packaged first-boot networking in an isolated extracted chroot.

No mounts, network interfaces, service starts, physical disks or router access.
The chroot tests configuration behavior, not hardware boot or packet forwarding.
"""
import argparse
import json
import itertools
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--rootfs', type=Path, required=True)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    require(os.geteuid() == 0, 'Isolated chroot verification requires root')
    with tempfile.TemporaryDirectory(prefix='hkc-n100-factory-') as temporary:
        root = Path(temporary) / 'root'
        subprocess.run(['unsquashfs', '-no-progress', '-d', str(root), str(args.rootfs)],
                       check=True, stdout=subprocess.DEVNULL)
        # OpenWrt's absolute /var -> /tmp link must not resolve against the
        # host while preparing the fixture outside chroot.
        if (root / 'var').is_symlink():
            (root / 'var').unlink()
            (root / 'var').symlink_to('tmp')
        def write(path, content):
            p = root / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        for path in ('tmp/sysinfo', 'tmp/.uci', 'var/lock', 'proc/sys/kernel/random',
                     'proc/sys/net/ipv6', 'dev'):
            (root / path).mkdir(parents=True, exist_ok=True)
        for name, minor in (('null', 3), ('zero', 5), ('random', 8), ('urandom', 9)):
            p = root / 'dev' / name
            if not p.exists():
                os.mknod(p, stat.S_IFCHR | 0o666, os.makedev(1, minor))
        write('tmp/sysinfo/board_name', 'hkc-n100-4port\n')
        write('tmp/sysinfo/model', 'HKC N100 (4 x Intel I226-V)\n')
        write('proc/sys/kernel/random/uuid', 'b14ea477-831e-4ab1-5f76-59e740877c02\n')
        for p in ('etc/config/network', 'etc/config/system', 'etc/board.json'):
            (root / p).unlink(missing_ok=True)
        def run(*command):
            result = subprocess.run(['chroot', str(root), *command], capture_output=True,
                                    text=True, timeout=30)
            require(result.returncode == 0, 'Chroot failed: ' + repr(command) + '\n' + result.stderr)
            return result.stdout.strip()
        run('/bin/sh', '/bin/config_generate')
        run('/bin/sh', '/etc/uci-defaults/99-default-settings')
        # Check the same public factory password the UI documentation names.
        import crypt
        root_hash = (root / 'etc/shadow').read_text().splitlines()[0].split(':')[1]
        require(crypt.crypt('password', root_hash) == root_hash and bool(root_hash), 'Factory root login differs')
        board = json.loads((root / 'etc/board.json').read_text())
        require(board['network']['lan']['ports'] == ['eth1', 'eth2', 'eth3'], 'LAN bridge ports')
        require(board['network']['wan']['device'] == 'eth0', 'WAN interface')
        paths = board['network_device']
        for index, upstream in enumerate(('1c.0', '1c.3', '1c.6', '1d.0')):
            expected = f'pci0000:00/0000:00:{upstream}/0000:0{index + 1}:00.0'
            require(paths[f'eth{index}']['path'] == expected, 'Wrong physical PCI mapping')
        # Run the actual packaged preinit code for every possible probe order.
        # Only synthetic /sys entries and a file-backed ip stub are changed.
        ip = root / 'sbin/ip'
        ip.rename(root / 'sbin/ip.factory-original')
        write('sbin/ip', '''#!/bin/sh
if [ "$1 $2" = 'link set' ] && [ "$4" = name ]; then
    old="$3"; new="$5"
    target="$(readlink "/sys/class/net/$old")"
    [ -n "$target" ] && [ ! -e "/sys/class/net/$new" ] || exit 1
    next="${target%/*}/$new"
    mv "$target" "$next" || exit 1
    rm "/sys/class/net/$old"
    ln -s "$next" "/sys/class/net/$new"
    : > /proc/net/dev
    for p in /sys/class/net/*; do echo "  ${p##*/}: 0" >> /proc/net/dev; done
fi
exit 0
''')
        ip.chmod(0o755)
        write('proc/net/dev', '')
        tested_orders = 0
        for order in itertools.permutations(range(4)):
            if (root / 'sys').exists():
                shutil.rmtree(root / 'sys')
            (root / 'sys/class/net').mkdir(parents=True)
            lines = []
            for physical, number in enumerate(order):
                path = paths[f'eth{physical}']['path']
                folder = root / 'sys/devices' / path / 'net' / f'eth{number}'
                folder.mkdir(parents=True)
                (root / f'sys/class/net/eth{number}').symlink_to('/' + str(folder.relative_to(root)))
                lines.append(f'  eth{number}: 0')
            write('proc/net/dev', '\n'.join(lines) + '\n')
            run('/bin/sh', '-c', 'boot_hook_add() { :; }; . /lib/preinit/10_indicate_preinit; preinit_config_board')
            for index in range(4):
                actual = os.readlink(root / f'sys/class/net/eth{index}')
                require(actual == '/sys/devices/' + paths[f'eth{index}']['path'] + '/net/' + f'eth{index}',
                        'PCI mapping changed under probe order ' + repr(order))
            tested_orders += 1
        ip.unlink()
        (root / 'sbin/ip.factory-original').rename(ip)
        run('/bin/sh', '-x', '/etc/uci-defaults/zz-hkc-minimal-defaults')
        run('/bin/sh', '/etc/uci-defaults/zz-hkc-lan-ipv4-only')
        def get(key):
            return run('/sbin/uci', '-q', 'get', key)
        expected = {
            'network.lan.device': 'br-lan', 'network.lan.ipaddr': '192.168.8.1',
            'network.lan.netmask': '255.255.255.0', 'network.lan.proto': 'static',
            'network.wan.device': 'eth0', 'network.wan.proto': 'dhcp',
            'network.globals.packet_steering': '1', 'system.@system[0].hostname': 'HKC',
            'dhcp.lan.interface': 'lan', 'dhcp.lan.start': '100', 'dhcp.lan.limit': '150',
            'dhcp.lan.ra': 'disabled', 'dhcp.lan.dhcpv6': 'disabled',
            'firewall.@defaults[0].flow_offloading': '0',
            'firewall.@defaults[0].flow_offloading_hw': '0',
            'firewall.@forwarding[0].src': 'lan', 'firewall.@forwarding[0].dest': 'wan',
            'irqbalance.irqbalance.enabled': '1',
        }
        for key, value in expected.items():
            require(get(key) == value, 'Factory setting differs: ' + key + ' -> ' + get(key))
        ignored = subprocess.run(['chroot', str(root), '/sbin/uci', '-q', 'get', 'dhcp.lan.ignore'],
                                 capture_output=True, text=True, timeout=10)
        require(ignored.stdout.strip() in ('', '0'), 'LAN DHCP server disabled')
        sections = run('/sbin/uci', 'show', 'network').splitlines()
        bridge = next(line.split('=')[0][:-5] for line in sections if line.endswith(".name='br-lan'"))
        require(get(bridge + '.ports') == 'eth1 eth2 eth3', 'Generated bridge membership')
        require(get(bridge + '.ipv6') == '0', 'LAN IPv6 bypass prevention')
        # Masquerade must still be enabled; do not confuse factory config with
        # a test which merely repeats values from the implementation.
        wan = None
        for line in run('/sbin/uci', 'show', 'firewall').splitlines():
            if line.endswith(".name='wan'"):
                wan = line.split('=')[0][:-5]
        require(wan is not None and get(wan + '.masq') == '1', 'WAN IPv4 NAT missing')
        # No runtime subscription, old proxy endpoint or private backup is imported.
        require(not any('PRIVATE-' in str(p.relative_to(root)) for p in root.rglob('*')), 'Private artifact leaked')
        # Re-running first boot must not duplicate domains or override user settings.
        domains = root / 'etc/ssrplus/black.list'
        first_domains = domains.read_bytes()
        run('/sbin/uci', 'set', 'system.@system[0].hostname=Customer')
        run('/sbin/uci', 'commit', 'system')
        run('/bin/sh', '/etc/uci-defaults/zz-hkc-minimal-defaults')
        require(get('system.@system[0].hostname') == 'Customer', 'Later upgrade overwrote hostname')
        require(domains.read_bytes() == first_domains, 'Duplicate proxy domains')
        result = {'factory_configuration_passed': True, 'physical_port_paths_verified': True,
                  'actual_preinit_probe_orders_tested': tested_orders,
                  'fresh_lan_address': '192.168.8.1', 'fresh_wan': 'eth0 / DHCP',
                  'fresh_lan_ports': ['eth1', 'eth2', 'eth3'],
                  'dhcp_nat_and_defaults_checked': True, 'repeat_defaults_idempotent': True,
                  'factory_root_password_verified': True,
                  'tested_with': 'Packaged config_generate, board.d, UCI, and HKC defaults in isolated chroot',
                  'limitations': ['No device boot, link negotiation or traffic forwarding performed.',
                                  'Driver detection and physical cabling still require device validation.']}
        args.report.write_text(json.dumps(result, indent=2) + '\n')
        print('PASS packaged factory configuration: PCI paths, 192.168.8.1, WAN DHCP, three LAN ports, LAN DHCP/NAT')


if __name__ == '__main__':
    main()
