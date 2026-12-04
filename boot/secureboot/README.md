# Secure Boot certificates

* `mbusb-sb.cer` — public certificate (DER) of the project signing key. GRUB
  (`grubx64.efi`) and wimboot on the drive are signed with this key. It is copied
  to the root of MBUSB-EFI as `ENROLL_THIS_KEY_IN_MOKMANAGER.cer`: on the first
  boot with Secure Boot, shim cannot verify GRUB yet and opens MokManager,
  where the user enrolls this file once ("Enroll key from disk"). The private
  key is never in the repository: locally `/root/mbusb-build/keys/mbusb-sb.key`,
  in GitHub Actions the secret `MBUSB_SB_KEY`.

* `distro/*.cer` — the vendor certificates that the Microsoft-signed shims of
  these distributions trust, extracted unchanged from their `.vendor_cert`
  section (04.12.2026). Kernels of these distributions are signed with keys
  issued by these CAs. Our shim (Debian) trusts only Debian's CA, so GRUB
  offers, once per computer, to enroll these certificates into the MOK list
  (`mbusb_mok_request`, confirmed in MokManager with a password shown on
  screen). Enrolling them adds no trust a computer with Microsoft's third-party
  UEFI CA does not already give: each of these shims is signed by Microsoft
  and boots kernels signed by its CA.

| File | Certificate | Taken from | SHA256 fingerprint |
|---|---|---|---|
| `canonical-master-ca.cer` | Canonical Ltd. Master Certificate Authority (Ubuntu, Linux Mint) | `ubuntu-24.04.3-live-server-amd64.iso` `/EFI/boot/bootx64.efi`; the same in `linuxmint-22.3-xfce-64bit.iso` | `ED:1F:E7:2C:B9:CA:31:C9:AF:5B:75:7A:FC:D7:33:32:3D:67:58:25:03:2E:6C:ED:7F:E1:AE:9E:B7:67:99:8C` |
| `fedora-ca.cer` | Fedora Secure Boot CA 20200709 (fedoraca) | `Fedora-Server-netinst-x86_64-44-1.7.iso` `/EFI/BOOT/BOOTX64.EFI` | `A3:B3:84:81:0D:48:F1:66:6D:5D:F0:1C:06:84:C5:F5:32:5B:57:EF:5D:EE:52:23:D9:BF:66:AE:EF:EF:33:2E` |
| `centos-ca-2.cer` | CentOS Secure Boot CA 2 | `CentOS-Stream-9-20261130.0-x86_64-boot.iso` `/EFI/BOOT/BOOTX64.EFI` | `F1:FD:F7:AE:39:24:A1:87:E0:F3:0A:50:22:71:CB:83:69:F5:F2:6B:80:32:F0:26:AE:F6:FC:E7:A1:13:D1:C4` |
| `centos-ca-8.cer` | CentOS Secure Boot CA 8 | same | `3D:9D:D4:D7:D8:6E:24:F8:E8:1D:71:E9:A3:F8:EB:66:75:E2:EC:CC:E7:E8:FA:2B:6F:79:C3:1C:01:04:72:44` |
| `almalinux-ca.cer` | AlmaLinux Secure Boot CA | `AlmaLinux-9.9-x86_64-boot.iso` `/EFI/BOOT/BOOTX64.EFI` | `3D:5C:19:8D:C5:84:9C:E4:0D:55:D6:A8:8F:CA:C3:98:32:7D:84:D6:AA:25:E0:B9:1E:89:75:7B:72:7E:6D:EA` |
| `rocky-ca.cer` | Rocky Linux Secure Boot Root CA | `shim-x64-16.1-2.el9.x86_64.rpm` (dl.rockylinux.org, BaseOS 9) `boot/efi/EFI/rocky/shimx64.efi` | `BB:EB:A8:B3:7A:B5:D2:28:9F:F1:E8:20:52:7C:85:2C:5E:9E:E7:13:AB:8D:14:FC:89:9E:E6:0D:D7:46:42:27` |
| `opensuse-ca.cer` | openSUSE Secure Boot CA | `shim-16.1-4.2.x86_64.rpm` (openSUSE Tumbleweed) `usr/share/efi/x86_64/shim-opensuse.efi` | `20:7C:5D:A8:02:26:97:33:F7:E6:9B:FB:38:DD:DC:35:DC:13:97:47:DC:75:1D:C9:BB:04:C6:9D:5B:EF:BB:7D` |
| `proxmox-ca.cer` | Proxmox Secure Boot CA | `proxmox-ve_9.3-1.iso` `/efi/boot/bootx64.efi` | `53:34:61:AE:0C:4D:22:EC:4F:47:F5:91:D1:89:99:D4:57:51:63:10:70:5C:63:AA:65:6D:F4:9D:A3:58:4B:5A` |

Debian (and Debian-based Clonezilla, GParted Live) needs nothing: "Debian
Secure Boot CA" is the vendor certificate of our shim. Arch Linux and
SystemRescue ship no Secure Boot support at all; with Secure Boot on, the menu
says so and asks to switch it off.
