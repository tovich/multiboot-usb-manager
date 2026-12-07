# Тестирование

## Автотесты

```sh
make test-unit     # manager/tests: разметка, загрузочный код BIOS, INI с CRC и резервной копией
make test-vm       # tests/vm/test_menu.py: 12 конфигураций + 3 сценария повреждений (~25 мин без KVM)
make test-vm-quick # только 4 конфигурации с полным сценарием
```

`test_menu.py` для каждой конфигурации собирает образ диска 512 МиБ из
`out/payload` и тестовых файлов (`tests/vm/make-fixtures.sh`), загружает его в
QEMU с флешкой на USB-контроллере и проверяет меню через последовательную
консоль (`settings.ini: serial = yes`), а также делает скриншоты
(`out/test-runs/<конфигурация>/*.png`).

Тестовые файлы: 13 видимых образов с именами для всех категорий, кириллицей,
пробелами, скобками и апострофом в имени, файл на глубине 5 папок, «битый»
ISO (случайные байты), `.img`, образ, скрытый через `images.ini`, образ с
несуществующим профилем, и 5 файлов, которые **не должны** попасть в меню
(папки `multiboot`, `$RECYCLE.BIN`, `System Volume Information`, `.hidden`,
неподходящее расширение).

### Проверки

| Проверка | Что подтверждает |
|---|---|
| boot: menu shown | прошивка загрузила GRUB с флешки, grub.cfg и модуль отработали |
| scan: 13 images | рекурсивный поиск, исключения, `hidden` |
| data partition readable | GRUB читает раздел MBUSB с нужной ФС |
| images.ini CRC ok | CRC, записанный Python-утилитой, совпадает с проверкой в GRUB |
| platform detected | UEFI x64 / BIOS |
| user profile loaded | профили из `profiles.d` подключаются |
| menu: all expected entries | заголовки из `images.ini`, категории по имени файла и папке, размеры, экранирование `'` |
| menu: excluded folders skipped / hidden | исключения сканирования |
| menu: priority entry first | `priority` |
| profile: … | выбор профиля по `detect`, вызов `boot`, экран с причиной отказа |
| errors: … | нет файла; профиль из `images.ini` не существует; тип не поддерживается → экран с причиной и возврат в меню |
| sysinfo: F5 | экран сведений |
| search: … | F3, ввод, отфильтрованный список, запуск из результатов |
| remember / timer | последний образ и таймер сохраняются в `grubenv`; после перезагрузки последний образ запускается по таймеру |
| damage-bak / nobak | повреждённый `images.ini` → резервная копия или только автоопределение, предупреждение в меню |
| damage-nodata | раздел MBUSB не читается → меню всё равно открывается с понятным сообщением |

## Результаты этапа 2 (03.12.2026)

QEMU 10.0 (TCG, без KVM), OVMF 2025.02 (Debian), SeaBIOS из QEMU, образ 512 МиБ.

| Конфигурация | Проверок | Итог |
|---|---|---|
| uefi-mbr-exfat-xhci (полный сценарий) | 23/23 | PASS |
| bios-mbr-exfat-xhci (полный сценарий) | 24/24 | PASS (повторно после правки «с» в пункте таймера) |
| uefi-gpt-ntfs-xhci (полный сценарий) | 23/23 | PASS |
| bios-gpt-ntfs-xhci (полный сценарий) | 23/23 | PASS |
| uefi/bios-gpt-exfat-xhci | 12/12, 12/12 | PASS |
| uefi/bios-mbr-ntfs-xhci | 12/12, 12/12 | PASS |
| uefi/bios-mbr-fat32-xhci | 12/12, 12/12 | PASS |
| uefi/bios-mbr-exfat-ehci (USB 2.0) | 12/12, 12/12 | PASS |
| damage-bak / damage-nobak / damage-nodata | 3/3, 3/3, 1/1 | PASS |
| manager/tests (pytest) | 20/20 | PASS |

Модель накопителя в UEFI определяется (`QEMU QEMU USB HARDDRIVE`, `USB 3.x`
на xHCI); в BIOS показываются только режим, объём и ОЗУ — как и заложено.

![UEFI](img/menu-uefi.png) ![BIOS](img/menu-bios.png)
![Поиск](img/search.png) ![Ошибка](img/error.png) ![Нет раздела](img/no-data.png)

## Загрузка ISO (этап 3)

```sh
make fetch-isos    # tests/fetch-isos.sh: скачать тестовые ISO и сверить SHA256 (tests/isos.lock)
make test-iso      # все образы × (UEFI+exFAT, BIOS+NTFS), ~5 ч без KVM
python3 tests/vm/test_iso.py --only alma                        # один образ
python3 tests/vm/test_iso.py --only ubuntu --combos uefi:exfat --fragment
python3 tests/vm/test_iso.py --only mint --combos bios:ntfs --space
```

Для каждого случая `test_iso.py` собирает образ диска (раздел MBUSB с ISO в
`/ISO/<категория>/`, ESP с `out/payload`), загружает его в QEMU с флешкой на
xHCI и запускает образ из командной строки GRUB той же функцией, что и пункт
меню (`mbusb_launch`). В `images.ini` образу добавляется
`params = console=ttyS0,115200` (кроме Windows: wimboot не принимает чужие
параметры).

Как определяется результат:

* **Успех** — текст, который загруженная система выводит после того, как
  сама нашла свой носитель («Welcome to …», `login:`, «Starting installer»).
* **Windows/WinPE** в последовательный порт ничего не пишут. Раз в 30 с
  делается скриншот (`-vga virtio`), текст распознаётся `tesseract`
  (увеличение ×2, режимы psm 3 и 6). Тест проходит шаги установщика
  клавишами и ждёт экрана выбора редакции: список читается из `install.wim`
  на ISO, подключённом помощником `mbusb-pe.exe`.
* **Ожидаемый отказ** (`REFUSE`) — проходит, если GRUB вывел нужное
  сообщение (например, boot.wim больше 850 МБ в BIOS).
* **Провал** — известное сообщение «носитель не найден», kernel panic,
  экран ошибки GRUB или тайм-аут.
* `--fragment` копирует ISO на раздел по частям вперемешку с файлами-
  заполнителями и требует, чтобы образ был собран из ≥ 10 фрагментов (M3).
* `--space` кладёт ISO в папку с пробелами в имени.

Журналы и скриншоты: `out/iso-runs/<случай>/` (`vm.serial.log`, `*.png`).
Ядрам Windows 11 24H2 / Server 2025 нужны POPCNT и SSE4.2, поэтому в TCG
используется `-cpu max` (`MBUSB_CPU`).

Результаты: [COMPAT-MATRIX.md](COMPAT-MATRIX.md). Итог 04.12.2026 на
окончательной сборке: 15 образов × 2 конфигурации, 5 дополнительных проверок
(`--fragment`, `--space`), отказы в BIOS — всё PASS. Повторно после
изменений модуля: `make test-unit` 20/20, `test_menu.py --quick` 7/7
конфигураций PASS.

## Программа для Windows (этап 4)

Три уровня проверки.

**1. Модульные тесты** (`make test-unit`, они же запускаются в CI на Linux и
на Windows). `manager/tests/test_stage4.py` проверяет:
* таблицы MBR/GPT: разбор того, что записано, CRC и резервную копию GPT;
* FAT32: длинные и кириллические имена, имя ровно из 13 символов, каталог
  больше одного кластера, ошибки;
* payload: загрузку из каталога и ZIP, отказ при изменённом файле;
* план подготовки и обновления на виртуальном диске:
  * старые сигнатуры стираются;
  * диск распознаётся как MultiBoot;
  * после обновления grubenv сохраняется, а раздел MBUSB не изменяется ни
    на байт;
  * повреждённый файл загрузчика находится проверкой;
* правила защиты дисков: каждое правило по отдельности; путь к тестовому
  VHD не делает допустимым настоящий диск;
* разбор списка дисков Windows (JSON) на примере реального системного диска;
* категории: таблица ключевых слов совпадает с `category.c`;
* `images.ini` и `settings.ini`, копирование с отменой (не остаётся `.part`),
  отказ для файлов больше 4 ГБ на FAT32.

Таблицы и FAT32 дополнительно проверены внешними средствами:
* `sfdisk -d`, `sgdisk -v` («No problems found»);
* `fsck.fat -n` без ошибок;
* том ESP монтируется в Linux, и `diff -r` с payload не находит отличий.

**2. Весь путь через окно программы** (`tests/vm/test_gui_flow.py`, Linux,
root). Использует то же окно и тот же план записи, что и в Windows:
* образ диска подключается как loop-устройство (`MBUSB_TEST_VHD`);
* в списке только он;
* в диалоге подготовки неверный номер диска оставляет кнопку
  неактивной, а верный её включает;
* подготовка, добавление ISO, настройки меню, проверка, обновление
  загрузчика;
* после этого диск загружается в QEMU: Memtest в UEFI и BIOS, AlmaLinux
  (M3).

```sh
python3 tests/vm/test_gui_flow.py --scheme mbr --fs exfat
python3 tests/vm/test_gui_flow.py --scheme gpt --fs ntfs
```

**3. Настоящая Windows** (GitHub Actions, Windows Server 2022,
`tests/windows/test-vhd.ps1`). Проверяются собранные EXE, а не исходники:
* **системный диск раннера:** он в списке с отказами, `prepare --confirm 0`
  возвращает код 3, разделы на месте;
* **два VHD по 2 ГБ** (MBR+exFAT и GPT+NTFS):
  * без `MBUSB_TEST_VHD` диск отвергнут, потому что он не USB;
  * неверный `--confirm` отвергнут;
  * подготовка проходит, Windows видит том MBUSB с нужной ФС;
  * у MBUSB-EFI нет буквы диска;
  * `add`, `ls`, `check`, `update`, снова `check`;
  * самопроверка окна `MultiBootUSB.exe --selftest` показывает диск как
    MultiBoot USB с образом;
* VHD сохраняются как артефакт, и здесь `tests/vm/test_vhd_boot.py`
  загружает их в QEMU (UEFI и BIOS).

### Результаты этапа 4 (04.12.2026)

| Проверка | Итог |
|---|---|
| Модульные тесты: Linux | 40/40 PASS |
| Модульные тесты: Windows (CI) | 38 PASS, 2 пропущены (нужен собранный payload) |
| `test_gui_flow.py` MBR+exFAT | 18/18 PASS, включая загрузку Memtest (UEFI, BIOS) и AlmaLinux (BIOS) |
| `test_gui_flow.py` GPT+NTFS | 18/18 PASS, включая Memtest (UEFI, BIOS) и AlmaLinux (UEFI) |
| `test-vhd.ps1` на Windows Server 2022 | все проверки PASS |
| Диски, подготовленные EXE в Windows, загружаются в QEMU | 4/4 PASS (MBR+exFAT и GPT+NTFS × UEFI, BIOS) |
| Регрессия этапов 2–3 на образах нового кода | меню 7/7 конфигураций, ISO 4/4 (одна конфигурация меню упала один раз под параллельной нагрузкой и на повторе прошла 24/24) |

![Окно в Windows](img/gui-windows.png)

## Secure Boot (версия 0.2.0)

Режимы прошивки в `tests/vm/qemu.py`: `uefi-sb` — OVMF с включённым Secure
Boot и ключами Microsoft (`OVMF_CODE_4M.secboot.fd`, `OVMF_VARS_4M.ms.fd`,
`q35,smm=on`). Ключи MOK добавляются в копию переменных до загрузки
(`virt-fw-vars --add-mok`, пакет `python3-virt-firmware`).

```sh
OUT=... python3 tests/vm/test_iso.py --combos uefi-sb:exfat         # MOK: ключ проекта + ключи дистрибутивов
OUT=... python3 tests/vm/test_iso.py --combos uefi-sb0:exfat        # MOK: только ключ проекта
OUT=... python3 tests/vm/test_iso.py --only winserver --combos uefi-sb:ntfs
OUT=... python3 tests/vm/test_iso.py --only winserver --combos uefi-sbx:exfat # PCA 2011 в dbx
```

В режиме `uefi-sbx` сертификат «Microsoft Windows Production PCA 2011»,
извлечённый из `bootx64.efi` образа (`grub-fstest` и `pe-listsigs`), вносится в
dbx OVMF. Тест ожидает экран «Прошивка (Secure Boot) запретила загрузчик
Windows из образа» с сообщением wimboot `LoadImage 0x800000000000001a`.

Для неподписанных систем (Arch, SystemRescue, Memtest86+) тест ожидает
сообщение «отключите Secure Boot», для Ubuntu, Mint, Alma, CentOS, Fedora и
Proxmox в режиме `uefi-sb0` — совет «доверять ключам дистрибутивов».
Результаты — в `docs/COMPAT-MATRIX.md`, раздел «Secure Boot».

Первая загрузка без ключа (MokManager, «Enroll key from disk») и пункт меню
с запросом ключей дистрибутивов проверены вручную в QEMU; автотеста для них
нет.

### Результаты версии 0.2.0 (04.12.2026)

* Меню, `test_menu.py --quick`: 7 из 7 конфигураций PASS.
* ISO без Secure Boot, `--combos uefi:exfat,bios:ntfs`: 30 из 30 PASS
  (Hiren's PE в BIOS — ожидаемый отказ «слишком велик для режима BIOS»;
  после патча 0003, ошибка которого найдена этим прогоном).
* ISO с Secure Boot — таблица в `docs/COMPAT-MATRIX.md`.
* Флешки, подготовленные программой в Windows (GitHub Actions, VHD: GPT+NTFS
  и MBR+exFAT), `test_vhd_boot.py`: UEFI, BIOS, UEFI с Secure Boot — 6 из 6
  PASS (после патча 0004: GRUB 2.14 не читал `settings.ini` с NTFS,
  отформатированной Windows).
* Модульные тесты программы: 42 PASS.

### Результаты версии 0.2.2 (07.12.2026): Debian и Proxmox без загрузки в память (M3l)

| Образ | Режим | Результат |
|---|---|---|
| Debian netinst 13.8 | uefi:exfat, bios:exfat, uefi-sb:exfat | PASS, с флешки (M3l) |
| Debian netinst 13.8 | uefi:ntfs, bios:ntfs (ISO в 2 кусках) | PASS, в память с объяснением (M3r) |
| Debian netinst 13.8 | uefi:exfat --fragment | PASS, в память (M3r) |
| Proxmox VE 9.3 | uefi:exfat, uefi-sb:exfat, bios:exfat | PASS, с флешки (M3l); в BIOS раньше был отказ |
| Proxmox VE 9.3 | bios:ntfs (ISO в 2 кусках) | ожидаемый отказ «предел около 850 МБ» (PASS) |
| Proxmox VE 9.3 | uefi:exfat --fragment (55 кусков) | PASS, в память (M3r) |
| Программа, `test_gui_flow.py` | MBR+exFAT | 22/22 (включая окно-инструкцию Secure Boot) |

Тестовые диски NTFS создаются в Linux (ntfs-3g), и ISO на них получается в
2 кусках; на NTFS, отформатированной Windows, программа резервирует место
под файл заранее.

## Что нельзя проверить в этой среде

* **Реальные прошивки и контроллеры USB 2.0/3.0.** В QEMU используются OVMF
  и SeaBIOS и эмулируемые контроллеры EHCI (USB 2.0) и xHCI (USB 3.0); это
  проверяет логику, но не поведение конкретных BIOS. На сервере нет KVM —
  QEMU работает в режиме программной эмуляции (TCG).
* **Утилита для Windows с настоящей USB-флешкой**: в CI у Windows-раннера
  нет USB, проверка идёт на VHD. Работу с флешкой проверяет пользователь
  (чек-лист ниже).

## Чек-лист для реального железа

Для каждого компьютера: модель, версия прошивки, режим (UEFI/Legacy/CSM),
порт (USB 2.0/3.x), разметка флешки (MBR/GPT), ФС (exFAT/NTFS).

1. Флешка видна в меню загрузки прошивки (в UEFI — как «UEFI: <модель>»).
2. Меню открывается; в шапке правильный режим, модель флешки (только UEFI) и объём.
3. Все ISO на флешке есть в списке, кириллические имена читаются.
4. ↑↓, PgUp/PgDn, Enter, F2, F3 (поиск), F4, F5 работают.
5. При включённом таймере выделенный образ запускается сам.
6. Запуск ISO из списка в COMPAT-MATRIX.md: система загружается и находит
   свой носитель. Неподдерживаемый образ — экран с причиной, Enter
   возвращает в меню, компьютер не перезагружается и не зависает.
7. Пункты «Перезагрузка», «Выключение», «Настройки UEFI» работают.
8. Secure Boot включён: при первой загрузке shim показывает «Verification
   failed», ключ добавляется через MokManager (`docs/SECURE-BOOT.md`), после
   перезагрузки в шапке меню «Secure Boot»; Windows и Debian загружаются.

### Чек-лист программы для Windows

1. Программа запускается и запрашивает права администратора (UAC).
2. В списке есть только USB-накопители. Внутренние диски и системный диск
   не показываются; при отметке «Показывать карты памяти» появляются кардридеры.
3. В окне подготовки модель, серийный номер, объём и буквы совпадают с
   «Управлением дисками»; кнопка активна только после ввода номера диска.
4. После подготовки в Проводнике один новый диск MBUSB (у MBUSB-EFI нет буквы).
5. «Добавить ISO…» и перетаскивание: файл попадает в `ISO\<категория>`,
   появляется SHA256; «Проверить SHA256» сообщает «совпадает».
6. «Проверить флешку» — проблем нет; «Обновить загрузчик» — образы на месте.
7. Флешка загружается на этом же компьютере (UEFI и Legacy, если есть).
