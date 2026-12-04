# MultiBoot USB Manager

Мультизагрузочная USB-флешка для администраторов: один раз подготовить,
затем просто копировать ISO-файлы и выбирать их в загрузочном меню
(UEFI x64 и Legacy BIOS, разметка MBR и GPT, раздел с образами exFAT, NTFS или FAT32).

## Состояние

| Этап | Статус |
|---|---|
| 1. Архитектура | готово — [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| 2. Загрузочная система и меню | готово, проверено в QEMU — [docs/TESTING.md](docs/TESTING.md) |
| 3. Загрузка ISO (профили ОС) | готово, проверено в QEMU на 15 образах (Linux, установщики EL/Debian/Proxmox, WinPE, Windows Server 2025) — [docs/COMPAT-MATRIX.md](docs/COMPAT-MATRIX.md); реальное железо не проверено |
| 4. Утилита для Windows | готово: `MultiBootUSB.exe` и `mbusb-cli.exe`, проверено на Windows Server 2022 (VHD) и загрузкой подготовленных дисков в QEMU — [docs/USER-GUIDE.md](docs/USER-GUIDE.md) |
| 5. Полное тестирование | не начат |

## Быстрый старт (Windows)

Скачайте `MultiBootUSB-<версия>-win64.zip` (артефакт сборки GitHub Actions),
распакуйте его и запустите `MultiBootUSB.exe`. Подробнее — в
[инструкции](docs/USER-GUIDE.md).

## Быстрый старт (Linux, root)

```sh
make payload                      # GRUB 2.14 + модуль mbusb, wimboot, помощники → out/payload
cd manager
python3 -m mbusb_manager.cli device prepare /dev/sdX --payload ../out/payload --confirm sdX
```

Подробности: [сборка](docs/BUILD.md), [настройки](docs/CONFIG.md),
[профили загрузки](docs/PROFILES.md), [тесты](docs/TESTING.md).

## Структура репозитория

```
boot/grub-module/mbusb/   модуль GRUB на C: поиск образов, меню, поиск, INI, сведения о системе
boot/grub/                grub.cfg и скрипты меню (lib/), профили (profiles/)
boot/linux/               помощник initramfs mbusb-init (метод M3) и скрипт для установщика Debian
boot/windows/             помощник WinPE mbusb-pe.exe (подключение ISO для установки Windows)
boot/theme/               тема gfxmenu (шаблон) и генератор картинок
boot/data/                начальное содержимое раздела MBUSB
build/                    сборка GRUB и содержимого флешки
manager/                  Python: ядро (разметка, FAT32, план записи, защита дисков), GUI PySide6, CLI
build/windows/            сборка EXE (PyInstaller), значок
tests/windows/            проверка на Windows (VHD)
.github/workflows/        сборка payload и EXE, тесты на Windows
tests/vm/                 автотесты в QEMU (OVMF, SeaBIOS)
third_party/              закреплённые исходники (URL + SHA256)
```

Лицензия: GPL-3.0-or-later.
