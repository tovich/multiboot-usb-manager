/* mbusb.h - MultiBoot USB Manager GRUB module, shared declarations.
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#ifndef MBUSB_H
#define MBUSB_H 1

#include <grub/types.h>
#include <grub/err.h>

/* ---- growable text buffer (util.c) ---- */
struct mbusb_buf
{
  char *data;
  grub_size_t len;
  grub_size_t cap;
};

grub_err_t mbusb_buf_add (struct mbusb_buf *b, const char *s, grub_size_t n);
grub_err_t mbusb_buf_puts (struct mbusb_buf *b, const char *s);
grub_err_t mbusb_buf_printf (struct mbusb_buf *b, const char *fmt, ...)
  __attribute__ ((format (GNU_PRINTF, 2, 3)));
/* Append S as a GRUB single-quoted word: 'abc'\''def'.  */
grub_err_t mbusb_buf_quote (struct mbusb_buf *b, const char *s);
void mbusb_buf_free (struct mbusb_buf *b);

/* ---- text helpers (util.c) ---- */
grub_uint32_t mbusb_crc32 (const void *buf, grub_size_t len);
/* Case-folded code points of a UTF-8 string, 0-terminated. Caller frees.  */
grub_uint32_t *mbusb_fold (const char *s, grub_size_t *out_len);
int mbusb_fold_cmp (const grub_uint32_t *a, const grub_uint32_t *b);
int mbusb_fold_contains (const grub_uint32_t *hay, grub_size_t hay_len,
			 const grub_uint32_t *needle, grub_size_t needle_len);
/* Case-insensitive (ASCII + Cyrillic + Latin-1) equality of UTF-8 strings. */
int mbusb_streq_fold (const char *a, const char *b);
/* Normalise a path: '\' -> '/', ensure leading '/', collapse "//".  */
char *mbusb_path_norm (const char *p);
char *mbusb_trim (char *s);
int mbusb_parse_bool (const char *v, int def);
void mbusb_format_size (grub_uint64_t bytes, int ru, char *out, grub_size_t outlen);
/* Strip parentheses: "(hd0,msdos1)" -> "hd0,msdos1". Caller frees. */
char *mbusb_devname (const char *s);

/* ---- INI files (ini.c) ---- */
typedef grub_err_t (*mbusb_ini_cb) (const char *section, const char *key,
				    const char *value, void *data);
enum mbusb_ini_status
{
  MBUSB_INI_OK,
  MBUSB_INI_MISSING,
  MBUSB_INI_BAD_CRC,
  MBUSB_INI_SYNTAX,
  MBUSB_INI_TOO_BIG
};
/* Parse FILE. Verifies "; mbusb-checksum: crc32=XXXXXXXX" if present.
   *LINE receives the line number of a syntax error. */
enum mbusb_ini_status mbusb_ini_parse (const char *file, mbusb_ini_cb cb,
				       void *data, int *line);
const char *mbusb_ini_status_name (enum mbusb_ini_status st);

/* ---- per-image overrides from images.ini (images.c) ---- */
struct mbusb_image_cfg
{
  char *path;			/* normalised, as written */
  char *title;
  char *category;
  char *profile;
  char *params;
  char *method;
  char *sha256;
  int priority;			/* -1 = not set */
  int hidden;
};
void mbusb_images_clear (void);
struct mbusb_image_cfg *mbusb_images_lookup (const char *path);
grub_err_t mbusb_images_add_kv (const char *section, const char *key,
				const char *value, void *data);

/* ---- categories (category.c) ---- */
enum mbusb_category
{
  MBUSB_CAT_WINDOWS,
  MBUSB_CAT_WINPE,
  MBUSB_CAT_LINUX,
  MBUSB_CAT_RESCUE,
  MBUSB_CAT_DIAGNOSTICS,
  MBUSB_CAT_VIRTUALIZATION,
  MBUSB_CAT_OTHER,
  MBUSB_CAT_COUNT
};
enum mbusb_category mbusb_category_from_id (const char *id);
const char *mbusb_category_id (enum mbusb_category c);
const char *mbusb_category_label (enum mbusb_category c, int ru);
enum mbusb_category mbusb_category_guess (const char *path);

/* ---- scan + menu (scan.c) ---- */
void mbusb_scan_clear (void);
grub_err_t mbusb_cmd_scan_impl (int argc, char **args);
grub_err_t mbusb_cmd_menu_impl (int argc, char **args, struct mbusb_buf *out);

/* ---- system information (sysinfo.c) ---- */
grub_err_t mbusb_cmd_sysinfo_impl (int argc, char **args);
grub_err_t mbusb_cmd_screen_impl (void);
grub_err_t mbusb_cmd_palette_impl (int argc, char **args);

/* ---- physical location of a file (extents.c) ---- */
void mbusb_extents_set_output (struct mbusb_buf *b);
grub_err_t mbusb_cmd_extents_impl (int argc, char **args);

/* ---- kernel/initrd argument hooks (hook.c) ---- */
grub_err_t mbusb_cmd_hook_impl (int argc, char **args);
void mbusb_hook_init (void);
void mbusb_hook_fini (void);

/* ---- EFI loader with a virtual file system (efivfs.c, UEFI only) ---- */
grub_err_t mbusb_cmd_efivfs_boot_impl (int argc, char **args);

/* ---- Secure Boot state and MOK requests (secureboot.c, UEFI only) ---- */
grub_err_t mbusb_cmd_secureboot_impl (void);
grub_err_t mbusb_cmd_mok_check_impl (int argc, char **args);
grub_err_t mbusb_cmd_mok_request_impl (int argc, char **args);

/* ---- option parsing helper: "--name=value" ---- */
const char *mbusb_opt (int argc, char **args, const char *name);

#endif
