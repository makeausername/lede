#!/bin/sh
# DMI strings alone are generic on this board. Match the BIOS family, CPU and
# all four physical PCI functions before assigning a dedicated identity.
hkc_n100_matches() {
	local root="${1:-}" bios slot device
	[ -r "$root/sys/devices/virtual/dmi/id/bios_version" ] || return 1
	read -r bios < "$root/sys/devices/virtual/dmi/id/bios_version"
	case "$bios" in BKHD1264NP124LV*) ;; *) return 1 ;; esac
	grep -Fq 'Intel(R) N100' "$root/proc/cpuinfo" || return 1
	for slot in 01 02 03 04; do
		device="$root/sys/bus/pci/devices/0000:$slot:00.0"
		[ "$(cat "$device/vendor" 2>/dev/null)" = 0x8086 ] || return 1
		[ "$(cat "$device/device" 2>/dev/null)" = 0x125c ] || return 1
		[ "$(cat "$device/class" 2>/dev/null)" = 0x020000 ] || return 1
	done
}
