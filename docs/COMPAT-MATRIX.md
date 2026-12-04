# Матрица совместимости

Здесь записывается только то, что **проверено**. «Не проверено» значит «не
проверено», а не «работает».

## Загрузочная среда и меню (этап 2)

Проверено в QEMU 10 (TCG), образ диска на эмулируемой USB-флешке
(`usb-storage`), автотест `tests/vm/test_menu.py`.

| Прошивка | Контроллер | Разметка | Раздел ISO | Результат |
|---|---|---|---|---|
| OVMF (UEFI x64) | xHCI (USB 3) | MBR | exFAT | меню работает (автотест PASS) |
| SeaBIOS (BIOS) | xHCI (USB 3) | MBR | exFAT | меню работает (автотест PASS) |
| OVMF | xHCI | GPT | NTFS | меню работает (автотест PASS) |
| SeaBIOS | xHCI | GPT | NTFS | меню работает (автотест PASS) |
| OVMF | xHCI | GPT | exFAT | меню работает (автотест PASS) |
| SeaBIOS | xHCI | GPT | exFAT | меню работает (автотест PASS) |
| OVMF | xHCI | MBR | NTFS | меню работает (автотест PASS) |
| SeaBIOS | xHCI | MBR | NTFS | меню работает (автотест PASS) |
| OVMF | xHCI | MBR | FAT32 | меню работает (автотест PASS) |
| SeaBIOS | xHCI | MBR | FAT32 | меню работает (автотест PASS) |
| OVMF | EHCI (USB 2) | MBR | exFAT | меню работает (автотест PASS) |
| SeaBIOS | EHCI (USB 2) | MBR | exFAT | меню работает (автотест PASS) |

Реальное железо: не проверено.

## Загрузка ISO (этап 3)

Проверено в QEMU 10 (TCG, `-cpu max`), флешка на xHCI (`usb-storage`),
разметка MBR, автотест `tests/vm/test_iso.py` (04.12.2026). Для каждого
образа две конфигурации: **UEFI + exFAT** и **BIOS + NTFS**. Так каждый
образ проходит обе прошивки и обе ФС раздела с образами. Метод — см.
[BOOT-METHODS.md](BOOT-METHODS.md); «M3 (N)» — образ подключён как
dm-устройство из N фрагментов.

Признак успеха — то, что загруженная система сама пишет после того, как
нашла свой носитель: приглашение live-системы, запуск установщика, выбор
редакции в установщике Windows (по скриншоту, OCR). Загрузка ядра или
появление меню успехом не считается.

| Образ | UEFI + exFAT | BIOS + NTFS | Признак успеха |
|---|---|---|---|
| Ubuntu Server 24.04.3 | PASS, M3 (1) | PASS, M2 `iso-scan/filename` | «Welcome to Ubuntu» |
| Linux Mint 22.3 Xfce | PASS, M3 (1) | PASS, M2 `iso-scan/filename` | «Welcome to Linux Mint» |
| Debian Live 13.8 standard | PASS, M1+ `findiso` | PASS, M3 (7) | приглашение `debian login:` |
| Debian 13.8 netinst | PASS, M3r (`debian-installer-init`) | PASS, M3r | установщик дошёл до настройки сети |
| SystemRescue 13.03 | PASS, M2 archiso | PASS, M2 archiso | «Welcome to SystemRescue» |
| Arch Linux 2026.12.01 | PASS, M2 archiso | PASS, M2 archiso | «Welcome to Arch Linux» |
| Clonezilla Live 3.3.5-3 | PASS, M1+ `findiso` | PASS, M3 (2) | приглашение пользователя live |
| GParted Live 1.8.1-6 | PASS, M1+ `findiso` | PASS, M3 (2) | live-boot смонтировал squashfs из ISO |
| AlmaLinux 9.9 boot | PASS, M3 (1) | PASS, M3 (3) | «Starting installer» (anaconda) |
| CentOS Stream 9 boot | PASS, M3 (1) | PASS, M3 (3) | «Starting installer» |
| Fedora Server 44 netinst | PASS, M3 (1) | PASS, M3 (2) | «Starting installer» |
| Proxmox VE 9.3-1 | PASS, M3r (`/proxmox.iso` в initrd; ВМ с 6 ГиБ ОЗУ) | **отказ с сообщением** (ISO 1,8 ГБ, в BIOS предел initrd ~850 МБ) — ожидаемо | «Starting the installer GUI» |
| Memtest86+ 9.00 | PASS, M7 | PASS, M7 | «Memtest86+ v» |
| Hiren's BootCD PE x64 (boot.wim 1,9 ГБ) | PASS, M4 efivfs | **отказ с сообщением** (boot.wim > 850 МБ в BIOS) — ожидаемо | рабочий стол Hiren's BootCD PE (OCR) |
| Windows Server 2025 Evaluation | PASS, M4 efivfs + `mbusb-pe.exe` | PASS, M4 initrd16 + `mbusb-pe.exe` | экран выбора редакции (Standard/Datacenter) из `install.wim` на подключённом ISO (OCR) |

Дополнительные проверки:

| Проверка | Результат |
|---|---|
| `--fragment`: Ubuntu Server, UEFI + exFAT | PASS, M3 из 100 фрагментов |
| `--fragment`: Debian Live, BIOS + NTFS | PASS, M3 из 82 фрагментов |
| `--fragment`: AlmaLinux boot, UEFI + exFAT | PASS, M3 из 49 фрагментов |
| `--space`: Linux Mint, BIOS + NTFS (`/ISO/Linux/My images/linuxmint 22.3-….iso`) | PASS: путь с пробелами нельзя передать `iso-scan/filename`, профиль выбрал M3 (7 фрагментов) |
| `--space`: Windows Server 2025, UEFI + exFAT | PASS: `mbusb-pe.exe` нашёл и подключил ISO по пути с пробелами |
| Отказ в BIOS (Hiren's, Proxmox): сообщение держится до Enter (15 с без перерисовки), после Enter ядро/wimboot не запускается | PASS |

![Отказ в BIOS](img/refusal-bios.png)

### Что не проверено

* **Реальное железо** — всё выше проверено только в QEMU (OVMF, SeaBIOS).
* **Установка Windows на диск до конца.** Проверено, что установщик
  запускается и видит `install.wim` из ISO. Полная установка в TCG заняла
  бы часы.
* **Клиентские Windows 10/11** — образов нет в тестовом наборе. Механизм тот
  же, что у Windows Server 2025, но поддержка не заявляется, пока нет теста.
* **Secure Boot** — не поддерживается: GRUB, модуль и wimboot не подписаны.
* **ESXi, Rocky Linux** — профили не проверены, поддержка не заявляется.
* **FAT32 как ФС раздела с образами** для методов M3 — пока не поддерживается
  (сообщение). M2/M1+/M4/M7 на FAT32 в этом этапе отдельно не прогонялись.
* Разметка GPT и контроллер EHCI в этом этапе не прогонялись с ISO
  (загрузочная часть с ними проверена на этапе 2).
