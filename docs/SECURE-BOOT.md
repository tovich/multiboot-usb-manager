# UEFI Secure Boot

С версии 0.2.0 флешка загружается при **включённом** Secure Boot. Отключать
его не нужно для Windows, Windows PE и большинства дистрибутивов Linux. Для
систем без подписи (Arch Linux, SystemRescue, Memtest86+) меню прямо говорит,
что Secure Boot нужно отключить, и не зависает.

## Цепочка загрузки

```
прошивка UEFI (ключи Microsoft в db)
  └─ EFI/BOOT/BOOTX64.EFI   shim 16.1 из Debian 13, подписан Microsoft
       │                    (UEFI CA 2011 и UEFI CA 2023)
       └─ EFI/BOOT/grubx64.efi   наш GRUB 2.14, подписан ключом проекта;
            │                    все модули и шрифты встроены в образ
            ├─ ядра Linux        проверяет shim: db, ключ Debian, список MOK
            ├─ wimboot           подписан ключом проекта → Windows boot manager
            │                    (подписан Microsoft)
            └─ EFI-программы из ISO   проверяет shim
```

* **shim** — Microsoft-подписанный первичный загрузчик из пакета
  `shim-signed` Debian 13 (`third_party/shim/README.md`: версии, SHA256,
  происхождение). shim доверяет ключу Debian и списку MOK (Machine Owner Key),
  который хранится в NVRAM компьютера.
* **GRUB 2.14.** shim 16.1 требует у GRUB поколение SBAT `grub,5`
  (исправления уязвимостей 2025 года), GRUB 2.12 его не проходит. В образ
  встроена секция `.sbat`:
  ```
  grub,5,Free Software Foundation,grub,2.14,...
  grub.mbusb,1,MultiBoot USB Manager,grub,<версия>,...
  ```
* **Модули.** При Secure Boot GRUB не загружает модули с диска. Все модули,
  которые используют скрипты меню (включая `mbusb`), встроены в
  `grubx64.efi` (`EFI_MODULES` в `build/build-payload.sh`).
* **Шрифты.** При Secure Boot GRUB 2.14 запрещает загрузку шрифтов (подделанный
  шрифт был способом обойти Secure Boot, CVE-2022-2601). Патч
  `boot/grub-patches/0001-efi-sb-fonts-from-memdisk.patch` разрешает шрифты
  **только** из memdisk — архива, встроенного в подписанный образ GRUB. Шрифты с
  диска по-прежнему запрещены. `boot/grub/lib/ui.cfg` берёт шрифты из
  `(memdisk)/fonts`, если они там есть.
* **UDF и NTFS.** При Secure Boot GRUB 2.14 отключает ряд файловых систем
  (защита «на всякий случай»: известные ошибки в них исправлены в самой версии
  2.14). Без UDF не читается ни один современный ISO Microsoft (в его части
  ISO9660 есть только `readme.txt`), без NTFS — раздел данных MBUSB, если
  флешка записана в NTFS. Патч
  `boot/grub-patches/0002-fs-udf-ntfs-under-lockdown.patch` оставляет при
  Secure Boot эти две файловые системы. Остальные отключённые (affs, bfs, hfs,
  jfs, minix, nilfs2, reiserfs, romfs, sfs, ufs, cbfs) остаются выключенными.
  Это осознанный компромисс: драйверы UDF и NTFS GRUB работают и при
  Secure Boot. Если в них найдут новую ошибку, её нужно исправить в новой
  версии и обновить флешку. Отозвать уже записанные флешки на чужих
  компьютерах проект не может: для этого владелец компьютера удаляет ключ
  проекта из MOK (`mokutil --delete` или MokManager → Delete MOK).
* **Ядра и EFI-программы** GRUB передаёт на проверку shim (протокол shim
  loader). Наш модуль `mbusb` запускает EFI-программы (wimboot) тоже через
  `grub_efi_load_image`, то есть через shim, а не в обход него.
* **BIOS** не меняется: там Secure Boot нет.

## Ключ проекта

* Сертификат: `boot/secureboot/mbusb-sb.cer` (RSA 2048, CN «MultiBoot USB
  Manager Secure Boot Signing Key», действует до 2056 года). На флешке он лежит
  в корне раздела MBUSB-EFI как `ENROLL_THIS_KEY_IN_MOKMANAGER.cer`.
* Закрытый ключ в репозитории **отсутствует**. Сборка берёт его из
  `MBUSB_SB_KEY` (путь к PEM; по умолчанию
  `/root/mbusb-build/keys/mbusb-sb.key`). В GitHub Actions он хранится в
  секрете репозитория `MBUSB_SB_KEY`. Сборка проверяет, что ключ соответствует
  сертификату, и проверяет подпись (`sbverify`).
* `MBUSB_SB_KEY=none` собирает неподписанный GRUB: только для отладки, при
  включённом Secure Boot он не запустится.

## Что делает пользователь

### Один раз на компьютере: ключ флешки

При первой загрузке с включённым Secure Boot shim ещё не знает ключ проекта:

1. Синий экран **«Verification failed: (0x1A) Security Violation»** → **OK**.
2. **«Press any key to perform MOK management»** — сразу нажмите любую клавишу
   (экран ждёт 10 секунд).
3. **Enroll key from disk** → раздел флешки (MBUSB-EFI) →
   **ENROLL_THIS_KEY_IN_MOKMANAGER.cer** → **Continue** → **Yes**.
4. **Reboot**. Открывается меню флешки. В заголовке меню видно «Secure Boot».

Пароль на этом шаге не нужен: добавление ключа с диска подтверждает тот, кто
сидит за клавиатурой.

### Один раз на компьютере, по желанию: ключи дистрибутивов

Ядра Debian (а также Clonezilla и GParted Live, которые на нём основаны)
запускаются сразу: shim Debian им доверяет. Ядра Ubuntu, Linux Mint, Fedora,
CentOS, AlmaLinux, Rocky Linux, openSUSE и Proxmox подписаны ключами этих
проектов. Если есть ключи, которым компьютер ещё не доверяет, в меню
появляется пункт:

**«Secure Boot: доверять ключам дистрибутивов Linux»**

1. Пункт объясняет, что произойдёт, и спрашивает подтверждение (`y`, Enter).
2. GRUB записывает запрос в переменные UEFI `MokNew`/`MokAuth` и показывает
   пароль из 6 цифр.
3. Перезагрузка → **сразу** любая клавиша → **Enroll MOK** → (можно посмотреть
   каждый ключ: **View key**) → **Continue** → **Yes** → пароль → **Reboot**.
4. Пункт меню исчезает: все ключи добавлены.

Пока запрос не подтверждён в MokManager, ничего не меняется. Если 10 секунд
пропущены, запрос можно повторить.

Сертификаты (`boot/secureboot/distro/`, происхождение и отпечатки — в
`boot/secureboot/README.md`) — это ровно те сертификаты, которым доверяют
собственные shim этих дистрибутивов, подписанные Microsoft. Компьютер, который
доверяет сторонним загрузчикам Microsoft (UEFI CA), уже запускает ядра этих
дистрибутивов через их собственные shim. Добавление этих сертификатов в MOK
новых возможностей не открывает.

### Если система не подписана

Arch Linux, SystemRescue и Memtest86+ не поддерживают Secure Boot. Если ядро
не прошло проверку, экран ошибки поясняет, что включён Secure Boot. Если не
все ключи дистрибутивов добавлены, он предлагает пункт меню из предыдущего
раздела, а иначе — отключить Secure Boot в настройках UEFI. После Enter меню
возвращается.

### Если прошивка запретила загрузчик Windows

Загрузчик Windows из образа (`bootmgfw.efi`) запускает wimboot через
LoadImage() прошивки, и проверяет его сама прошивка по своим db и dbx (MOK
тут не участвует). Прошивка может отказать, если загрузчик или его
сертификат внесены в список отзыва dbx, например сертификат «Microsoft
Windows Production PCA 2011» после шага отзыва из мер Microsoft против
BlackLotus (CVE-2023-24932). Отказать она может и тогда, когда загрузчик
подписан сертификатом «Windows UEFI CA 2023», а в db прошивки его нет.
Тогда wimboot сообщает код (0x…1a — Security Violation, 0x…0f — Access
Denied), а экран ошибки пишет «Прошивка (Secure Boot) запретила загрузчик
Windows из образа», выводит сообщение wimboot и советует взять образ
поновее или на время установки отключить Secure Boot. Обойти этот запрет
без отключения Secure Boot нельзя: именно для этого прошивка и хранит dbx.
Проверка: `tests/vm/test_iso.py --combos uefi-sbx:exfat`, где этот
сертификат внесён в dbx OVMF.

## Команды модуля `mbusb` (UEFI)

| Команда | Что делает |
|---|---|
| `mbusb_secureboot` | `$mbusb_sb` = `on`, если прошивка включила Secure Boot, иначе `off` |
| `mbusb_mok_check ФАЙЛ...` | `$mbusb_mok_missing` — сколько сертификатов (DER) ещё нет в списке MOK (`MokListRT`, `MokListRT1`…) |
| `mbusb_mok_request --password=ЦИФРЫ\|auto ФАЙЛ...` | Пишет `MokNew` (по одному EFI_SIGNATURE_LIST на недостающий сертификат) и `MokAuth` = SHA256(MokNew ‖ пароль в UCS-2), как его проверяет MokManager shim 16.1. `$mbusb_mok_requested`, `$mbusb_mok_password` |

Исходный код: `boot/grub-module/mbusb/secureboot.c`.
