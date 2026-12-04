/* mbusb.c - MultiBoot USB Manager GRUB module: command registration and
 * generated files in (proc).
 *
 * Commands:
 *   mbusb_settings FILE            settings.ini -> $mbusb_set_<key>;
 *                                  $mbusb_settings_status = ok|bak|missing|bad_crc|syntax|too_big
 *   mbusb_images FILE              images.ini -> memory; $mbusb_images_status (same values)
 *   mbusb_image_get PATH KEY VAR   VAR = images.ini value (profile, params, sha256, title,
 *                                  category, priority, method) or "" when absent
 *   mbusb_scan  --root=DEV ...     see scan.c
 *   mbusb_menu  --out=menu|search ...   see scan.c; result in (proc)/mbusb_<out>.cfg
 *   mbusb_sysinfo --disk=hdN ...   see sysinfo.c
 *   mbusb_screen                   screen size and theme scale, see sysinfo.c
 *   mbusb_palette INDEX #RRGGBB    terminal colour of the video mode, see sysinfo.c
 *   mbusb_secureboot, mbusb_mok_check, mbusb_mok_request   (UEFI) see secureboot.c
 *   mbusb_sortwords VAR WORD...    VAR = the words sorted by byte value, space separated
 *                                  (profile files NN-name.cfg are tried in this order)
 *   mbusb_template SRC --out=theme|info
 *                                  copy SRC to (proc)/mbusb_theme.txt|mbusb_info.txt replacing
 *                                  ${name} with the value of environment variable "name"
 *
 * When FILE is unreadable or damaged, FILE.bak is tried; the status variable
 * then reads "bak" (backup in use) or the error of the main file when both
 * failed, so the menu can tell the user.
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/dl.h>
#include <grub/mm.h>
#include <grub/misc.h>
#include <grub/env.h>
#include <grub/file.h>
#include <grub/command.h>
#include <grub/procfs.h>
#include <grub/i18n.h>
#include "mbusb.h"

GRUB_MOD_LICENSE ("GPLv3+");

#define MBUSB_TEMPLATE_MAX (256 * 1024)

/* ---- generated files in (proc) ---- */

enum { SLOT_MENU, SLOT_SEARCH, SLOT_THEME, SLOT_INFO, SLOT_MAP, SLOT_PE, SLOT_COUNT };
static struct mbusb_buf slots[SLOT_COUNT];

static char *
slot_contents (int slot, grub_size_t *sz)
{
  char *r = grub_malloc (slots[slot].len + 1);

  if (!r)
    return NULL;
  if (slots[slot].len)
    grub_memcpy (r, slots[slot].data, slots[slot].len);
  r[slots[slot].len] = '\0';
  *sz = slots[slot].len;
  return r;
}

static char *get_menu (grub_size_t *sz) { return slot_contents (SLOT_MENU, sz); }
static char *get_search (grub_size_t *sz) { return slot_contents (SLOT_SEARCH, sz); }
static char *get_theme (grub_size_t *sz) { return slot_contents (SLOT_THEME, sz); }
static char *get_info (grub_size_t *sz) { return slot_contents (SLOT_INFO, sz); }
static char *get_map (grub_size_t *sz) { return slot_contents (SLOT_MAP, sz); }
static char *get_pe (grub_size_t *sz) { return slot_contents (SLOT_PE, sz); }

static struct grub_procfs_entry proc_entries[SLOT_COUNT] = {
  {.name = "mbusb_menu.cfg", .get_contents = get_menu},
  {.name = "mbusb_search.cfg", .get_contents = get_search},
  {.name = "mbusb_theme.txt", .get_contents = get_theme},
  {.name = "mbusb_info.txt", .get_contents = get_info},
  {.name = "mbusb_map.conf", .get_contents = get_map},
  {.name = "mbusb_pe.ini", .get_contents = get_pe},
};

static int
slot_by_name (const char *name)
{
  if (!name)
    return -1;
  if (grub_strcmp (name, "menu") == 0)
    return SLOT_MENU;
  if (grub_strcmp (name, "search") == 0)
    return SLOT_SEARCH;
  if (grub_strcmp (name, "theme") == 0)
    return SLOT_THEME;
  if (grub_strcmp (name, "info") == 0)
    return SLOT_INFO;
  if (grub_strcmp (name, "pe") == 0)
    return SLOT_PE;
  return -1;
}

/* ---- settings.ini / images.ini ---- */

static grub_err_t
settings_cb (const char *section __attribute__ ((unused)), const char *key,
	     const char *value, void *data __attribute__ ((unused)))
{
  char name[80], *o = name;
  const char *k;

  o += grub_strlen (grub_strcpy (name, "mbusb_set_"));
  for (k = key; *k && o < name + sizeof (name) - 1; k++)
    {
      char c = grub_tolower (*k);
      *o++ = ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')) ? c : '_';
    }
  *o = '\0';
  return grub_env_set (name, value);
}

static enum mbusb_ini_status
parse_with_backup (const char *file, mbusb_ini_cb cb, void (*reset) (void),
		   const char *status_var)
{
  enum mbusb_ini_status st;
  int line = 0;
  char *bak, lbuf[16];

  if (reset)
    reset ();
  st = mbusb_ini_parse (file, cb, NULL, &line);
  if (st == MBUSB_INI_OK)
    {
      grub_env_set (status_var, "ok");
      return st;
    }
  if (st == MBUSB_INI_SYNTAX)
    {
      char *v = grub_xasprintf ("%s_line", status_var);
      grub_snprintf (lbuf, sizeof (lbuf), "%d", line);
      if (v)
	{
	  grub_env_set (v, lbuf);
	  grub_free (v);
	}
    }
  bak = grub_xasprintf ("%s.bak", file);
  if (bak)
    {
      enum mbusb_ini_status bst;
      if (reset)
	reset ();
      bst = mbusb_ini_parse (bak, cb, NULL, NULL);
      grub_free (bak);
      if (bst == MBUSB_INI_OK)
	{
	  grub_env_set (status_var, st == MBUSB_INI_MISSING ? "ok" : "bak");
	  return MBUSB_INI_OK;
	}
      if (reset)
	reset ();
    }
  grub_errno = GRUB_ERR_NONE;
  grub_env_set (status_var, mbusb_ini_status_name (st));
  return st;
}

static grub_err_t
cmd_settings (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  if (argc != 1)
    return grub_error (GRUB_ERR_BAD_ARGUMENT, "usage: mbusb_settings FILE");
  parse_with_backup (args[0], settings_cb, NULL, "mbusb_settings_status");
  return GRUB_ERR_NONE;
}

static grub_err_t
cmd_images (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  if (argc != 1)
    return grub_error (GRUB_ERR_BAD_ARGUMENT, "usage: mbusb_images FILE");
  parse_with_backup (args[0], mbusb_images_add_kv, mbusb_images_clear,
		     "mbusb_images_status");
  return GRUB_ERR_NONE;
}

static grub_err_t
cmd_image_get (grub_command_t cmd __attribute__ ((unused)), int argc,
	       char **args)
{
  struct mbusb_image_cfg *img;
  const char *v = NULL;
  char *path, num[16];

  if (argc != 3)
    return grub_error (GRUB_ERR_BAD_ARGUMENT,
		       "usage: mbusb_image_get PATH KEY VAR");
  path = mbusb_path_norm (args[0]);
  if (!path)
    return grub_errno;
  img = mbusb_images_lookup (path);
  grub_free (path);
  if (img)
    {
      if (grub_strcmp (args[1], "title") == 0)
	v = img->title;
      else if (grub_strcmp (args[1], "category") == 0)
	v = img->category;
      else if (grub_strcmp (args[1], "profile") == 0)
	v = img->profile;
      else if (grub_strcmp (args[1], "params") == 0)
	v = img->params;
      else if (grub_strcmp (args[1], "method") == 0)
	v = img->method;
      else if (grub_strcmp (args[1], "sha256") == 0)
	v = img->sha256;
      else if (grub_strcmp (args[1], "priority") == 0 && img->priority >= 0)
	{
	  grub_snprintf (num, sizeof (num), "%d", img->priority);
	  v = num;
	}
    }
  return grub_env_set (args[2], v ? v : "");
}

static grub_err_t
cmd_scan (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  return mbusb_cmd_scan_impl (argc, args);
}

static grub_err_t
cmd_menu (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  int slot = slot_by_name (mbusb_opt (argc, args, "out"));
  struct mbusb_buf nb = { 0 };
  grub_err_t err;

  if (slot != SLOT_MENU && slot != SLOT_SEARCH)
    return grub_error (GRUB_ERR_BAD_ARGUMENT,
		       "mbusb_menu: --out=menu|search is required");
  err = mbusb_cmd_menu_impl (argc, args, &nb);
  if (!err && !nb.data)
    err = mbusb_buf_puts (&nb, "");
  if (err)
    {
      mbusb_buf_free (&nb);
      return err;
    }
  mbusb_buf_free (&slots[slot]);
  slots[slot] = nb;
  return GRUB_ERR_NONE;
}

static grub_err_t
cmd_sysinfo (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  return mbusb_cmd_sysinfo_impl (argc, args);
}

static grub_err_t
cmd_screen (grub_command_t cmd __attribute__ ((unused)),
	    int argc __attribute__ ((unused)), char **args __attribute__ ((unused)))
{
  return mbusb_cmd_screen_impl ();
}

static grub_err_t
cmd_palette (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  return mbusb_cmd_palette_impl (argc, args);
}

static grub_err_t
cmd_template (grub_command_t cmd __attribute__ ((unused)), int argc,
	      char **args)
{
  int slot = slot_by_name (mbusb_opt (argc, args, "out"));
  const char *src = NULL;
  struct mbusb_buf nb = { 0 };
  grub_file_t f;
  grub_off_t size;
  char *text, *p;
  grub_err_t err = GRUB_ERR_NONE;
  int i;

  for (i = 0; i < argc; i++)
    if (args[i][0] != '-')
      src = args[i];
  if (!src || (slot != SLOT_THEME && slot != SLOT_INFO && slot != SLOT_PE))
    return grub_error (GRUB_ERR_BAD_ARGUMENT,
		       "usage: mbusb_template SRC --out=theme|info|pe");

  f = grub_file_open (src, GRUB_FILE_TYPE_THEME | GRUB_FILE_TYPE_NO_DECOMPRESS);
  if (!f)
    return grub_errno;
  size = grub_file_size (f);
  if (size > MBUSB_TEMPLATE_MAX)
    {
      grub_file_close (f);
      return grub_error (GRUB_ERR_OUT_OF_RANGE, "template too big");
    }
  text = grub_malloc (size + 1);
  if (!text)
    {
      grub_file_close (f);
      return grub_errno;
    }
  if (grub_file_read (f, text, size) != (grub_ssize_t) size)
    {
      grub_free (text);
      grub_file_close (f);
      return grub_errno ? grub_errno
	: grub_error (GRUB_ERR_FILE_READ_ERROR, "short read");
    }
  grub_file_close (f);
  text[size] = '\0';

  for (p = text; *p && !err;)
    {
      char *start = grub_strstr (p, "${");
      char *end;

      if (!start)
	{
	  err = mbusb_buf_puts (&nb, p);
	  break;
	}
      end = grub_strchr (start + 2, '}');
      if (!end)
	{
	  err = mbusb_buf_puts (&nb, p);
	  break;
	}
      err = mbusb_buf_add (&nb, p, start - p);
      if (!err)
	{
	  char *name = grub_strndup (start + 2, end - start - 2);
	  const char *val;
	  if (!name)
	    err = grub_errno;
	  else
	    {
	      val = grub_env_get (name);
	      if (val)
		err = mbusb_buf_puts (&nb, val);
	      grub_free (name);
	    }
	}
      p = end + 1;
    }
  grub_free (text);
  if (!err && !nb.data)
    err = mbusb_buf_puts (&nb, "");
  if (err)
    {
      mbusb_buf_free (&nb);
      return err;
    }
  mbusb_buf_free (&slots[slot]);
  slots[slot] = nb;
  return GRUB_ERR_NONE;
}

static grub_err_t
cmd_sortwords (grub_command_t cmd __attribute__ ((unused)), int argc,
	       char **args)
{
  struct mbusb_buf b = { 0 };
  char **w;
  int i, j, n = argc - 1;
  grub_err_t err = GRUB_ERR_NONE;

  if (argc < 1)
    return grub_error (GRUB_ERR_BAD_ARGUMENT, "usage: mbusb_sortwords VAR WORD...");
  w = grub_calloc (n ? n : 1, sizeof (*w));
  if (!w)
    return grub_errno;
  for (i = 0; i < n; i++)
    {
      char *v = args[i + 1];
      for (j = i; j > 0 && grub_strcmp (w[j - 1], v) > 0; j--)
	w[j] = w[j - 1];
      w[j] = v;
    }
  for (i = 0; i < n && !err; i++)
    {
      if (i)
	err = mbusb_buf_add (&b, " ", 1);
      if (!err)
	err = mbusb_buf_puts (&b, w[i]);
    }
  grub_free (w);
  if (!err)
    err = grub_env_set (args[0], b.data ? b.data : "");
  mbusb_buf_free (&b);
  return err;
}

static grub_err_t
cmd_extents (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  return mbusb_cmd_extents_impl (argc, args);
}

static grub_err_t
cmd_hook (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  return mbusb_cmd_hook_impl (argc, args);
}

#ifdef GRUB_MACHINE_EFI
static grub_err_t
cmd_efivfs_boot (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  return mbusb_cmd_efivfs_boot_impl (argc, args);
}
static grub_command_t c_efivfs;

static grub_err_t
cmd_secureboot (grub_command_t cmd __attribute__ ((unused)),
		int argc __attribute__ ((unused)), char **args __attribute__ ((unused)))
{
  return mbusb_cmd_secureboot_impl ();
}

static grub_err_t
cmd_mok_check (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  return mbusb_cmd_mok_check_impl (argc, args);
}

static grub_err_t
cmd_mok_request (grub_command_t cmd __attribute__ ((unused)), int argc, char **args)
{
  return mbusb_cmd_mok_request_impl (argc, args);
}

static grub_command_t c_secureboot, c_mok_check, c_mok_request;
#endif

static grub_command_t c_screen, c_palette, c_settings, c_images, c_image_get, c_scan, c_menu,
  c_sysinfo, c_template, c_sortwords, c_extents, c_hook;

GRUB_MOD_INIT (mbusb)
{
  int i;

  for (i = 0; i < SLOT_COUNT; i++)
    grub_procfs_register (proc_entries[i].name, &proc_entries[i]);
  mbusb_extents_set_output (&slots[SLOT_MAP]);

  c_hook = grub_register_command ("mbusb_hook", cmd_hook,
				  "[--linux=PARAMS] [--initrd=FILES] | --off",
				  "Append to linux/initrd arguments of a foreign menu");
  mbusb_hook_init ();
#ifdef GRUB_MACHINE_EFI
  c_secureboot = grub_register_command ("mbusb_secureboot", cmd_secureboot, "",
					"Secure Boot state into $mbusb_sb");
  c_mok_check = grub_register_command ("mbusb_mok_check", cmd_mok_check, "FILE...",
				       "Count certificates not in the MOK list");
  c_mok_request = grub_register_command ("mbusb_mok_request", cmd_mok_request,
					 "--password=DIGITS|auto FILE...",
					 "Ask shim to enroll certificates");
  c_efivfs = grub_register_command ("mbusb_efivfs_boot", cmd_efivfs_boot,
				    "[--options=TEXT] LOADER NAME:PATH...",
				    "Start an EFI loader with a virtual file system");
#endif
  c_extents = grub_register_command ("mbusb_extents", cmd_extents,
				     "DEVICE PATH",
				     "Physical location of a file -> (proc)/mbusb_map.conf");
  c_settings = grub_register_command ("mbusb_settings", cmd_settings, "FILE",
				      "Load MultiBoot USB settings.ini");
  c_images = grub_register_command ("mbusb_images", cmd_images, "FILE",
				    "Load MultiBoot USB images.ini");
  c_image_get = grub_register_command ("mbusb_image_get", cmd_image_get,
				       "PATH KEY VAR",
				       "Read a per-image setting");
  c_scan = grub_register_command ("mbusb_scan", cmd_scan,
				  "--root=DEV [--depth=N] [--ext=LIST] [--max=N]",
				  "Find boot images");
  c_menu = grub_register_command ("mbusb_menu", cmd_menu,
				  "--out=menu|search [--filter=TEXT] [--sort=MODE] [--lang=ru|en] [--last=PATH]",
				  "Generate the image menu");
  c_sysinfo = grub_register_command ("mbusb_sysinfo", cmd_sysinfo,
				     "[--disk=DISK] [--lang=ru|en]",
				     "Collect system information");
  c_sortwords = grub_register_command ("mbusb_sortwords", cmd_sortwords,
				       "VAR WORD...", "Sort words into VAR");
  c_screen = grub_register_command ("mbusb_screen", cmd_screen, "",
				    "Screen size and theme scale");
  c_palette = grub_register_command ("mbusb_palette", cmd_palette, "INDEX #RRGGBB",
				     "Change a terminal colour of the video mode");
  c_template = grub_register_command ("mbusb_template", cmd_template,
				      "SRC --out=theme|info|pe",
				      "Expand ${var} in a template");
}

GRUB_MOD_FINI (mbusb)
{
  int i;

  grub_unregister_command (c_settings);
  grub_unregister_command (c_images);
  grub_unregister_command (c_image_get);
  grub_unregister_command (c_scan);
  grub_unregister_command (c_menu);
  grub_unregister_command (c_sysinfo);
  grub_unregister_command (c_template);
  grub_unregister_command (c_screen);
  grub_unregister_command (c_palette);
  grub_unregister_command (c_sortwords);
  grub_unregister_command (c_extents);
  grub_unregister_command (c_hook);
  mbusb_hook_fini ();
#ifdef GRUB_MACHINE_EFI
  grub_unregister_command (c_secureboot);
  grub_unregister_command (c_mok_check);
  grub_unregister_command (c_mok_request);
  grub_unregister_command (c_efivfs);
#endif
  for (i = 0; i < SLOT_COUNT; i++)
    {
      grub_procfs_unregister (&proc_entries[i]);
      mbusb_buf_free (&slots[i]);
    }
  mbusb_scan_clear ();
  mbusb_images_clear ();
}
