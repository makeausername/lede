# HKC N100 four-port firmware

Dedicated to the inspected Intel N100 / BKHD1264NP124LV board with four Intel I226-V adapters and an NVMe system disk. Build artifacts are candidates until the exact device has booted them successfully.

- Factory network: 192.168.8.1/24, WAN eth0 with DHCP, LAN bridge eth1/eth2/eth3 with DHCP server and IPv4 NAT. Keep the existing cables in place.
- Ports are tied to their audited PCI paths through OpenWrt's preinit network-device mapping. Hardware identity requires the BIOS family, N100 CPU and all four 8086:125c PCI functions; a generic `default-string` DMI never suffices.
- GPT boot partition: LBA 512, 64 MiB. Root partition: LBA 132096, 896 MiB. BIOS GRUB partition 128: LBA 34, 478 sectors. The dedicated builder supplies FAT, UEFI bootx64.efi, BIOS GRUB and both GPT copies; generic x86 builders are unchanged.
- Use only this profile's `hkc_n100-squashfs-combined-efi.img.gz`, never a rootfs-only, PAIQ, N60, TR3000 or ARM image. Keep the exact downloaded file and SHA256 together.
- Intended initial upgrade: System / Backup and Flash Firmware, upload the dedicated image, uncheck Keep settings. Verify checksum and partition checks before final confirmation. The existing firmware uses partition-preserving writes only when starts and sizes match; a mismatch must never be forced.
- The initial QWRT reports `default-string`, and its validator checks metadata before the platform check. The image includes that legacy alias plus the verified HKC identity and a dedicated hardware descriptor, so the initial upgrade requires no force or device configuration changes. This alias does not make the image compatible with other generic x86 hardware.
- A reset creates fresh settings and does not import the previous subscription, nodes, VPNs, passwords or optional applications. Re-enter the subscription after upgrading. Initial root login follows the existing HKC default-settings package (`password`).
- Preserve the accepted HKC SSR monitoring, subscription UI, internal IPv6 loopback, LAN IPv4-only policy, automatic time sync and stability fixes. Include the established client protocol cores, databases, Intel microcode, igc, thermal monitoring and irqbalance. No Wi-Fi is fitted.
- Normal CPU power management remains enabled. Generic autocore RPS overrides are skipped on this board; netifd steering and irqbalance are used. Flow offload is disabled so it cannot bypass proxy interception.
- CI verifies the generated partition geometry and CRCs, metadata, boot files, x86-64 cores, accepted runtime hashes, and fresh configuration in an isolated chroot. Those checks do not prove hardware boot or throughput.

Before any actual write, retain the private configuration and system-partition recovery backup outside Git, compare the exact image with current device geometry, and complete the current backend validator. The online backup is not an atomic filesystem snapshot and excludes unallocated NVMe space. Flashing and rebooting require separate authorization.
