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
| 4. Утилита для Windows | не начат (есть Python-ядро и CLI для Linux) |
| 5. Полное тестирование | не начат |

## Быстрый старт (Linux, root)

```sh
make payload                      # GRUB 2.12 + модуль mbusb, wimboot, помощники → out/payload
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
manager/                  Python: разметка, загрузочный код BIOS, INI, CLI (утилита Windows — этап 4)
tests/vm/                 автотесты в QEMU (OVMF, SeaBIOS)
third_party/              закреплённые исходники (URL + SHA256)
```

Лицензия: GPL-3.0-or-later.
