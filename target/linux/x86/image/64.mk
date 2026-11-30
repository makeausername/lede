define Device/generic
  DEVICE_VENDOR := Generic
  DEVICE_MODEL := x86/64
  DEVICE_PACKAGES += kmod-amazon-ena kmod-amd-xgbe kmod-bnx2 \
	kmod-e1000e kmod-e1000 kmod-forcedeth kmod-fs-vfat \
	kmod-igb kmod-igc kmod-ixgbe kmod-r8168 kmod-tg3
  GRUB2_VARIANT := generic
endef
TARGET_DEVICES += generic

# Exact partition starts for the audited N100; generic images are unchanged.
define Device/hkc_n100
  DEVICE_VENDOR := HKC
  DEVICE_MODEL := N100 4-port I226-V
  DEVICE_PACKAGES := kmod-igc kmod-fs-vfat intel-microcode irqbalance
  # Current QWRT exposes only this generic ID. Retain it for the initial web
  # migration; the installed firmware uses the hardware-verified HKC identity.
  SUPPORTED_DEVICES := hkc-n100-4port default-string
  IMAGE_METADATA := "hkc_n100":{"bios_family":"BKHD1264NP124LV","nic_pci_id":"8086:125c","wan_pci":"0000:01:00.0"}
  GRUB2_VARIANT := generic
  IMAGE/combined-efi.img.gz := grub-config efi | combined-hkc-n100 | grub-install efi | gzip | append-metadata
endef
TARGET_DEVICES += hkc_n100
