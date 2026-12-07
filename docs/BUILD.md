# Сборка

Сборка воспроизводима: все внешние исходники закреплены по SHA256 в
`third_party/sources.lock`. Интернет нужен только на шаге `fetch`; флешке
для загрузки ISO интернет не нужен.

## Окружение

Проверено на Debian 13 (trixie), x86-64, GCC 14.

```sh
apt-get install build-essential bison flex gettext autoconf automake autopoint \
  libtool pkg-config python3 gawk libfreetype-dev fonts-dejavu-core python3-pil \
  util-linux gdisk dosfstools exfatprogs ntfs-3g xorriso \
  perl gcc-mingw-w64-x86-64 autoconf-archive sbsigntool openssl
# для тестов в виртуальной машине (tesseract — для проверки экранов Windows,
# virt-firmware — ключи MOK для тестов Secure Boot):
apt-get install qemu-system-x86 ovmf python3-pytest tesseract-ocr python3-virt-firmware
```

## Шаги

```sh
make grub       # build/build-grub.sh: GRUB 2.14 + патчи + mbusb.mod (x86_64-efi, i386-pc), ~3 мин на 4 ядрах
make wimboot    # build/build-wimboot.sh: wimboot 2.9.0 и помощник WinPE mbusb-pe.exe → out/windows
make payload    # build/build-payload.sh: содержимое флешки в out/payload
make test-unit  # pytest для manager/
make test-vm    # tests/vm/test_menu.py: загрузка в QEMU (OVMF и SeaBIOS)
make fetch-isos # tests/fetch-isos.sh: тестовые ISO из tests/isos.lock в $ISO_DIR
make test-iso   # tests/vm/test_iso.py: загрузка настоящих ISO (этап 3)
```

Переменные: `OUT` — каталог результатов (по умолчанию `./out`),
`MBUSB_CACHE` — кэш скачанных исходников (по умолчанию `third_party/cache`),
`JOBS` — число потоков make.

## Что делает build-grub.sh

1. Скачивает `grub-2.14.tar.xz` и проверяет SHA256 из
   `third_party/sources.lock` (`bc8d3c73…6d43`). GRUB 2.14 нужен для
   Secure Boot: shim 16.1 требует поколение SBAT `grub,5`.
2. Накладывает патчи `boot/grub-patches/*.patch` (назначение каждого описано
   в его заголовке и в `docs/SECURE-BOOT.md`):
   `0001` — шрифты из встроенного memdisk при Secure Boot,
   `0002` — файловые системы UDF и NTFS при Secure Boot,
   `0003` — `initrd16` возвращает ошибку, если initrd не помещается в память
   (в 2.14 команда сообщала об успехе без initrd),
   `0004` — NTFS: чтение коротких нерезидентных файлов (в 2.14 ошибка
   «run offset out of range», например для `settings.ini`, записанного Windows).
3. Копирует `boot/grub-module/mbusb` в `grub-core/mbusb` и добавляет одну запись
   `module = { name = mbusb; … }` в `grub-core/Makefile.core.def`.
4. `./autogen.sh`, затем две сборки вне дерева исходников:
   `--with-platform=efi --target=x86_64` и `--with-platform=pc --target=i386`.

## Подпись для Secure Boot

`build-payload.sh` собирает `grubx64.efi` со всеми модулями и шрифтами внутри
и подписывает его и `wimboot` ключом проекта (`sbsign`, затем `sbverify`).
Путь к закрытому ключу (PEM) — переменная `MBUSB_SB_KEY`, по умолчанию
`/root/mbusb-build/keys/mbusb-sb.key`. Ключ должен соответствовать
сертификату `boot/secureboot/mbusb-sb.cer`, иначе сборка останавливается.
В GitHub Actions ключ берётся из секрета репозитория `MBUSB_SB_KEY`.
`MBUSB_SB_KEY=none` — неподписанная сборка только для отладки.
Подробности — `docs/SECURE-BOOT.md`.

## Что делает build-wimboot.sh

1. Скачивает исходники wimboot 2.9.0 (проект iPXE, GPL-2.0+) и проверяет
   SHA256 из `third_party/sources.lock`.
2. Накладывает патчи `boot/wimboot-patches/*.patch`. Патч 0001 передаёт
   текст фатальной ошибки вызвавшей программе как ExitData (UEFI) и
   добавляет код LoadImage() к «Could not load any bootloaders»: меню
   показывает это сообщение на экране ошибки. Режим BIOS не меняется.
3. Собирает `wimboot.x86_64` (один файл для BIOS и UEFI x64). Подписывает
   его для Secure Boot `build-payload.sh`.
4. Собирает `boot/windows/mbusb-pe.c` кросс-компилятором MinGW в
   `mbusb-pe.exe` (консольное приложение Win32, импортирует только
   KERNEL32, USER32, msvcrt и VirtDisk из состава WinPE).

Обе сборки воспроизводимы: при повторе SHA256 результатов совпадают.

## Что делает build-payload.sh

| Результат | Содержимое |
|---|---|
| `out/payload/esp/` | дерево раздела MBUSB-EFI: `EFI/BOOT/BOOTX64.EFI`, `boot/grub/{grub.cfg,lib,profiles,themes,fonts,x86_64-efi,i386-pc,grubenv}`, `multiboot/{VERSION,manifest.sha256}`, `multiboot/linux/` (помощник M3 `mbusb-init`, статический, и `debian-installer-init`), `multiboot/windows/` (`wimboot`, `mbusb-pe.exe`, `winpeshl.ini`, `mbusb.ini.in`) |
| `out/payload/bios/boot.img` | загрузочный код MBR из GRUB i386-pc |
| `out/payload/bios/core-mbr.img` | core.img, префикс `(,msdos2)/boot/grub` |
| `out/payload/bios/core-gpt.img` | core.img, префикс `(,gpt2)/boot/grub` |
| `out/payload/data/` | начальное содержимое раздела MBUSB: `ISO/<категории>/`, `multiboot/config/settings.ini`, `README.txt` |
| `out/payload/manifest.sha256` | SHA256 всех системных файлов |

`BOOTX64.EFI` собирается с префиксом `/boot/grub` без указания устройства:
GRUB берёт устройство, с которого прошивка загрузила сам EFI-файл, то есть
раздел MBUSB-EFI. В core.img для BIOS префикс `(,msdos2)` / `(,gpt2)`:
пустое имя диска означает «диск, с которого загрузились».

## Подготовка флешки или образа в Linux

Утилита для Windows — этап 4. Пока флешку можно подготовить в Linux (root):

```sh
cd manager
# образ диска (например, для QEMU или записи на флешку целиком):
python3 -m mbusb_manager.cli image create ../out/mbusb.img --size 2G \
    --scheme mbr --fs exfat --payload ../out/payload
# настоящая USB-флешка (только USB/съёмные диски, не системный диск;
# имя устройства нужно повторить в --confirm):
python3 -m mbusb_manager.cli device prepare /dev/sdX --payload ../out/payload \
    --fs exfat --confirm sdX
```

Схема (MBR/GPT) выбирается автоматически: GPT для дисков больше 2 ТиБ,
иначе MBR. `--scheme` её переопределяет.

Загрузочный код BIOS записывает `manager/mbusb_manager/core/bootcode.py` —
та же логика, что у `grub-bios-setup` для встроенного core.img, для
фиксированной разметки (см. комментарий в файле). Это сделано, чтобы
утилита для Windows могла записать его простыми записями секторов.

## Программа для Windows (этап 4)

EXE собирается на Windows (PyInstaller не делает кросс-сборку). Это делает
GitHub Actions (`.github/workflows/build.yml`) при каждом push:

1. **payload** (Ubuntu 24.04): `make grub wimboot payload`, модульные тесты,
   `payload.zip`.
2. **windows** (Windows Server 2022, Python 3.12, PySide6 6.12.1,
   PyInstaller 6.22.3):
   * модульные тесты на Windows;
   * значок `build/windows/make-icon.py`;
   * `build/windows/build-exe.ps1`: проверяет payload.zip по manifest,
     собирает `MultiBootUSB.exe` (окно) и `mbusb-cli.exe` (командная строка),
     оба `--onefile --uac-admin`, payload.zip внутри EXE;
   * `tests/windows/test-vhd.ps1`: проверка на VHD (см. TESTING.md);
   * артефакт `MultiBootUSB-windows`: `MultiBootUSB-<версия>-win64.zip` с
     обоими EXE, `LICENSE.txt`, `Инструкция.md` и `SHA256SUMS.txt`.

Вручную на Windows (Python 3.12, `pip install PySide6==6.12.1 pyinstaller==6.22.3 pillow`):

```powershell
python build/windows/make-icon.py build-win
./build/windows/build-exe.ps1 -Payload path\to\payload.zip -Work build-win
```

`payload.zip` делается на Linux после `make payload`:

```sh
cd manager && python3 -c "from mbusb_manager.core import payload as P; P.make_zip('../out/payload', '../out/payload.zip')"
```

Запуск из исходников (Windows или Linux, от администратора/root):
`MBUSB_PAYLOAD=out/payload python -m mbusb_manager.gui.app` в каталоге `manager`.
