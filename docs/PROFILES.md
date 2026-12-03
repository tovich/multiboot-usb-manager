# Профили загрузки

Профиль знает, как загрузить одно семейство образов (Windows Setup,
Ubuntu, Debian installer…). На этапе 2 готова только система профилей;
сами профили ОС — этап 3. Пока профиля для образа нет, меню честно
показывает «Этот тип образа пока не поддерживается».

## Где лежат

* встроенные: `MBUSB-EFI:/boot/grub/profiles/NN-имя.cfg`;
* свои: `MBUSB:/multiboot/profiles.d/NN-имя.cfg` — проверяются **раньше**
  встроенных, поэтому могут их подменять.

Внутри каждой группы файлы подключаются в порядке имён (`NN` — двузначный
номер), и в этом же порядке профили пробуют распознать образ.

## Что должен содержать файл

```sh
mbusb_profile_add имя

# 0 (true) — образ этого семейства. Здесь доступен (loop) — смонтированный
# образ — и $mbusb_iso_label. Нельзя ничего загружать.
function mbusb_detect_имя {
  if [ -f (loop)/casper/vmlinuz ]; then return 0; fi
  return 1
}

# Загрузить образ. Если загрузчик стартовал, управление сюда не вернётся.
# При неудаче: return 1, причина — в $mbusb_fail_reason, перечень
# испробованных методов — в $mbusb_tried (они попадут на экран ошибки).
function mbusb_boot_имя {
  set mbusb_tried="M2"
  if ! linux (loop)/casper/vmlinuz ...; then
    set mbusb_fail_reason="..."
    return 1
  fi
  boot
}
```

Переменные, доступные профилю:

| Переменная | Значение |
|---|---|
| `$mbusb_img` | путь образа от корня MBUSB: `/ISO/Linux/x.iso` |
| `$mbusb_img_full` | полный путь GRUB: `(hd0,msdos1)/ISO/Linux/x.iso` |
| `(loop)` | устройство GRUB с содержимым образа |
| `$mbusb_iso_label` | метка тома образа (может быть пустой) |
| `$mbusb_params` | `params` из images.ini |
| `$mbusb_data`, `$mbusb_esp` | разделы MBUSB и MBUSB-EFI |
| `$grub_platform` | `efi` или `pc` |

Явный профиль для образа: `profile = имя` в `images.ini`. Если такого
профиля нет, меню скажет об этом, а не будет угадывать.

## Проверка

`tests/vm/make-fixtures.sh` кладёт тестовый профиль
`multiboot/profiles.d/50-test.cfg` (`selftest`); `tests/vm/test_menu.py`
проверяет, что он загружается, распознаёт образ по метке и вызывается.
