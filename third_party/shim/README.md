# shim (UEFI Secure Boot first stage)

Microsoft-signed `shim` and its `MokManager`, unchanged, from Debian 13
("trixie"). License: BSD-2-Clause (https://github.com/rhboot/shim).

| File | From package | Path in package | SHA256 |
|---|---|---|---|
| `shimx64.efi` | `shim-signed_1.51~1+deb13u1+16.1-2~deb13u1_amd64.deb` (SHA256 `3c802fa303c0e6bf126adee74028d1042e3120360d159c2c05181dc9b2f61005`) | `usr/lib/shim/shimx64.efi.signed` | `e103c5d02657879f141b086ed703584d28bb9e2721b423333be085ee1b4d397b` |
| `mmx64.efi` | `shim-helpers-amd64-signed_1+16.1+2~deb13u1_amd64.deb` (SHA256 `7e950d75d5a40ecc0a99f727452ce35780b47a04d9a2cc3b1ff7c2bb316c033e`) | `usr/lib/shim/mmx64.efi.signed` | `30ea13138310f0819c1d875fcf3a6cdce8a1607cfd7578053a2df894a41630ae` |

Downloaded with `apt-get download shim-signed shim-helpers-amd64-signed` on
Debian 13 (04.12.2026).

* `shimx64.efi` (shim 16.1) carries two Microsoft signatures: "Microsoft
  Corporation UEFI CA 2011" and "Microsoft UEFI CA 2023", so it starts on
  computers that trust either. Its vendor certificate is "Debian Secure Boot
  CA".
* `mmx64.efi` (MokManager) is signed by Debian; shim trusts it through its
  vendor certificate.
* SBAT policy built into this shim: `grub,5` (both "previous" and "latest").
  The GRUB we load must therefore be generation 5 or newer: GRUB 2.14.

On the drive: `EFI/BOOT/BOOTX64.EFI` (shim), `EFI/BOOT/mmx64.efi`, and our
signed GRUB as `EFI/BOOT/grubx64.efi`, the second stage shim loads. See
`docs/SECURE-BOOT.md`.
