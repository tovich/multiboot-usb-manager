/* scan.c - recursive discovery of boot images and menu generation.
 *
 * mbusb_scan --root=DEV [--depth=N] [--ext=.iso,.img] [--max=N]
 *   Walks DEV recursively and remembers every file with a matching
 *   extension: path, size, category, title, priority. Skips hidden entries,
 *   Windows system folders and the program's own /multiboot folder.
 *   Sets $mbusb_count (images found), $mbusb_scan_truncated (yes/no).
 *
 * mbusb_menu [--filter=TEXT] [--sort=name|category|priority] [--lang=ru|en]
 *            [--last=PATH] --out=NAME
 *   Generates GRUB script with one menuentry per image into (proc)/NAME.
 *   Sets $mbusb_shown (number of entries written).
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/mm.h>
#include <grub/misc.h>
#include <grub/file.h>
#include <grub/fs.h>
#include <grub/device.h>
#include <grub/env.h>
#include "mbusb.h"

#define DEFAULT_DEPTH 8
#define DEFAULT_MAX 2000
#define DEFAULT_EXT ".iso,.img"

struct item
{
  char *path;			/* "/ISO/Linux/x.iso" */
  char *title;
  grub_uint64_t size;
  enum mbusb_category cat;
  int priority;
  grub_uint32_t *fold_title;
  grub_size_t fold_title_len;
  grub_uint32_t *fold_path;
  grub_size_t fold_path_len;
};

static struct item *items;
static grub_size_t n_items, cap_items;
static char *scan_root;		/* "hd0,msdos1" */

void
mbusb_scan_clear (void)
{
  grub_size_t i;

  for (i = 0; i < n_items; i++)
    {
      grub_free (items[i].path);
      grub_free (items[i].title);
      grub_free (items[i].fold_title);
      grub_free (items[i].fold_path);
    }
  grub_free (items);
  items = NULL;
  n_items = cap_items = 0;
  grub_free (scan_root);
  scan_root = NULL;
}

struct scan_ctx
{
  grub_device_t dev;
  grub_fs_t fs;
  const char *exts;
  int max_depth;
  grub_size_t max_items;
  int truncated;
};

struct dir_list
{
  char **names;
  grub_size_t n, cap;
  char **files;
  grub_size_t nf, capf;
};

static int
push (char ***arr, grub_size_t *n, grub_size_t *cap, const char *s)
{
  if (*n == *cap)
    {
      grub_size_t nc = *cap ? *cap * 2 : 16;
      char **na = grub_realloc (*arr, nc * sizeof (*na));
      if (!na)
	return 1;
      *arr = na;
      *cap = nc;
    }
  (*arr)[*n] = grub_strdup (s);
  if (!(*arr)[*n])
    return 1;
  (*n)++;
  return 0;
}

static int
has_ext (const char *name, const char *exts)
{
  const char *dot = grub_strrchr (name, '.');
  const char *p = exts;
  grub_size_t el;

  if (!dot || dot == name)
    return 0;
  el = grub_strlen (dot);
  while (*p)
    {
      const char *comma = grub_strchr (p, ',');
      grub_size_t len = comma ? (grub_size_t) (comma - p) : grub_strlen (p);
      if (len == el && grub_strncasecmp (dot, p, len) == 0)
	return 1;
      if (!comma)
	break;
      p = comma + 1;
    }
  return 0;
}

static int
skip_dir (const char *name, int depth)
{
  static const char *const system_dirs[] = {
    "System Volume Information", "$RECYCLE.BIN", "RECYCLER", "$Extend",
    "FOUND.000", "lost+found", NULL
  };
  int i;

  if (name[0] == '.' || name[0] == '$')
    return 1;
  for (i = 0; system_dirs[i]; i++)
    if (grub_strcasecmp (name, system_dirs[i]) == 0)
      return 1;
  /* Our own config/theme/profiles live there, never images. */
  if (depth == 0 && grub_strcasecmp (name, "multiboot") == 0)
    return 1;
  return 0;
}

static int
collect_hook (const char *filename, const struct grub_dirhook_info *info,
	      void *data)
{
  struct dir_list *dl = data;

  if (grub_strcmp (filename, ".") == 0 || grub_strcmp (filename, "..") == 0)
    return 0;
  if (info->dir)
    return push (&dl->names, &dl->n, &dl->cap, filename);
  return push (&dl->files, &dl->nf, &dl->capf, filename);
}

static void
free_list (char **a, grub_size_t n)
{
  grub_size_t i;

  for (i = 0; i < n; i++)
    grub_free (a[i]);
  grub_free (a);
}

static grub_err_t
add_item (struct scan_ctx *ctx, const char *path)
{
  struct item *it;
  struct mbusb_image_cfg *cfg;
  char *full;
  grub_file_t f;
  const char *base, *dot;
  enum mbusb_category c;

  cfg = mbusb_images_lookup (path);
  if (cfg && cfg->hidden)
    return GRUB_ERR_NONE;
  if (n_items >= ctx->max_items)
    {
      ctx->truncated = 1;
      return GRUB_ERR_NONE;
    }
  if (n_items == cap_items)
    {
      grub_size_t nc = cap_items ? cap_items * 2 : 64;
      struct item *ni = grub_realloc (items, nc * sizeof (*ni));
      if (!ni)
	return grub_errno;
      items = ni;
      cap_items = nc;
    }
  it = &items[n_items];
  grub_memset (it, 0, sizeof (*it));

  full = grub_xasprintf ("(%s)%s", scan_root, path);
  if (!full)
    return grub_errno;
  f = grub_file_open (full, GRUB_FILE_TYPE_GET_SIZE
		      | GRUB_FILE_TYPE_NO_DECOMPRESS);
  grub_free (full);
  if (!f)
    {
      /* Unreadable entry (broken name, permission): skip, keep scanning. */
      grub_errno = GRUB_ERR_NONE;
      return GRUB_ERR_NONE;
    }
  it->size = grub_file_size (f);
  grub_file_close (f);

  it->path = grub_strdup (path);
  base = grub_strrchr (path, '/');
  base = base ? base + 1 : path;
  dot = grub_strrchr (base, '.');
  if (cfg && cfg->title && *cfg->title)
    it->title = grub_strdup (cfg->title);
  else
    it->title = grub_strndup (base, dot ? (grub_size_t) (dot - base)
					: grub_strlen (base));
  c = cfg ? mbusb_category_from_id (cfg->category) : MBUSB_CAT_COUNT;
  it->cat = (c == MBUSB_CAT_COUNT) ? mbusb_category_guess (path) : c;
  it->priority = (cfg && cfg->priority >= 0) ? cfg->priority : 100;
  if (!it->path || !it->title)
    return grub_errno;
  it->fold_title = mbusb_fold (it->title, &it->fold_title_len);
  it->fold_path = mbusb_fold (it->path, &it->fold_path_len);
  if (!it->fold_title || !it->fold_path)
    return grub_errno;
  n_items++;
  return GRUB_ERR_NONE;
}

static grub_err_t
scan_dir (struct scan_ctx *ctx, const char *dir, int depth)
{
  struct dir_list dl;
  grub_size_t i;
  grub_err_t err = GRUB_ERR_NONE;

  grub_memset (&dl, 0, sizeof (dl));
  if ((ctx->fs->fs_dir) (ctx->dev, dir, collect_hook, &dl))
    {
      /* An unreadable directory is not fatal for the whole scan. */
      grub_errno = GRUB_ERR_NONE;
    }

  for (i = 0; i < dl.nf && !err; i++)
    if (has_ext (dl.files[i], ctx->exts))
      {
	char *p = grub_xasprintf ("%s%s", dir, dl.files[i]);
	if (!p)
	  err = grub_errno;
	else
	  {
	    err = add_item (ctx, p);
	    grub_free (p);
	  }
      }

  if (depth < ctx->max_depth)
    for (i = 0; i < dl.n && !err; i++)
      {
	char *p;
	if (skip_dir (dl.names[i], depth))
	  continue;
	p = grub_xasprintf ("%s%s/", dir, dl.names[i]);
	if (!p)
	  err = grub_errno;
	else
	  {
	    err = scan_dir (ctx, p, depth + 1);
	    grub_free (p);
	  }
      }

  free_list (dl.names, dl.n);
  free_list (dl.files, dl.nf);
  return err;
}

grub_err_t
mbusb_cmd_scan_impl (int argc, char **args)
{
  struct scan_ctx ctx;
  const char *root = mbusb_opt (argc, args, "root");
  const char *depth = mbusb_opt (argc, args, "depth");
  const char *max = mbusb_opt (argc, args, "max");
  const char *ext = mbusb_opt (argc, args, "ext");
  grub_err_t err;
  char buf[32];

  if (!root || !*root)
    return grub_error (GRUB_ERR_BAD_ARGUMENT, "mbusb_scan: --root is required");

  mbusb_scan_clear ();
  grub_memset (&ctx, 0, sizeof (ctx));
  scan_root = mbusb_devname (root);
  if (!scan_root)
    return grub_errno;
  ctx.exts = (ext && *ext) ? ext : DEFAULT_EXT;
  ctx.max_depth = depth ? (int) grub_strtoul (depth, NULL, 10) : DEFAULT_DEPTH;
  ctx.max_items = max ? grub_strtoul (max, NULL, 10) : DEFAULT_MAX;
  grub_errno = GRUB_ERR_NONE;
  if (ctx.max_depth < 0 || ctx.max_depth > 32)
    ctx.max_depth = DEFAULT_DEPTH;
  if (ctx.max_items == 0 || ctx.max_items > 20000)
    ctx.max_items = DEFAULT_MAX;

  ctx.dev = grub_device_open (scan_root);
  if (!ctx.dev)
    return grub_errno;
  ctx.fs = grub_fs_probe (ctx.dev);
  if (!ctx.fs)
    {
      grub_device_close (ctx.dev);
      return grub_errno;
    }
  err = scan_dir (&ctx, "/", 0);
  grub_device_close (ctx.dev);

  grub_snprintf (buf, sizeof (buf), "%llu", (unsigned long long) n_items);
  grub_env_set ("mbusb_count", buf);
  grub_env_set ("mbusb_scan_truncated", ctx.truncated ? "yes" : "no");
  return err;
}

/* ---- sorting ---- */

enum sort_mode { SORT_NAME, SORT_CATEGORY, SORT_PRIORITY };

static int
item_cmp (const struct item *a, const struct item *b, enum sort_mode m)
{
  int r;

  if (m == SORT_CATEGORY && a->cat != b->cat)
    return a->cat < b->cat ? -1 : 1;
  if (a->priority != b->priority)
    return a->priority < b->priority ? -1 : 1;
  r = mbusb_fold_cmp (a->fold_title, b->fold_title);
  if (r)
    return r;
  return mbusb_fold_cmp (a->fold_path, b->fold_path);
}

/* Stable insertion sort on an index array: n <= 20000, comparisons are on
   pre-folded keys, so this is fast enough and keeps the code obvious. */
static void
sort_index (grub_size_t *idx, grub_size_t n, enum sort_mode m)
{
  grub_size_t i, j;

  for (i = 1; i < n; i++)
    {
      grub_size_t v = idx[i];
      for (j = i; j > 0 && item_cmp (&items[idx[j - 1]], &items[v], m) > 0; j--)
	idx[j] = idx[j - 1];
      idx[j] = v;
    }
}

grub_err_t
mbusb_cmd_menu_impl (int argc, char **args, struct mbusb_buf *out)
{
  const char *filter = mbusb_opt (argc, args, "filter");
  const char *sort = mbusb_opt (argc, args, "sort");
  const char *lang = mbusb_opt (argc, args, "lang");
  const char *last = mbusb_opt (argc, args, "last");
  enum sort_mode m = SORT_NAME;
  int ru = !lang || grub_strcmp (lang, "en") != 0;
  grub_uint32_t *needle = NULL;
  grub_size_t needle_len = 0, *idx, i, shown = 0;
  grub_err_t err = GRUB_ERR_NONE;
  char buf[64];

  if (sort && grub_strcmp (sort, "category") == 0)
    m = SORT_CATEGORY;
  else if (sort && grub_strcmp (sort, "priority") == 0)
    m = SORT_PRIORITY;

  if (filter && *filter)
    {
      needle = mbusb_fold (filter, &needle_len);
      if (!needle)
	return grub_errno;
    }

  idx = grub_calloc (n_items ? n_items : 1, sizeof (*idx));
  if (!idx)
    {
      grub_free (needle);
      return grub_errno;
    }
  for (i = 0; i < n_items; i++)
    idx[i] = i;
  sort_index (idx, n_items, m);

  for (i = 0; i < n_items && !err; i++)
    {
      struct item *it = &items[idx[i]];
      char size[32];
      grub_uint32_t id;

      if (needle
	  && !mbusb_fold_contains (it->fold_title, it->fold_title_len,
				   needle, needle_len)
	  && !mbusb_fold_contains (it->fold_path, it->fold_path_len,
				   needle, needle_len))
	continue;

      id = mbusb_crc32 (it->path, grub_strlen (it->path));
      mbusb_format_size (it->size, ru, size, sizeof (size));

      if (last && *last && mbusb_streq_fold (last, it->path))
	err = mbusb_buf_printf (out, "set default='mbusb-%08x'\n", id);

      if (!err)
	err = mbusb_buf_puts (out, "menuentry ");
      if (!err)
	{
	  char *t = grub_xasprintf ("%s   ·   %s   ·   %s", it->title,
				    mbusb_category_label (it->cat, ru), size);
	  if (!t)
	    err = grub_errno;
	  else
	    {
	      err = mbusb_buf_quote (out, t);
	      grub_free (t);
	    }
	}
      if (!err)
	err = mbusb_buf_printf (out, " --class %s --class image --id 'mbusb-%08x' {\n"
				"  mbusb_launch ",
				mbusb_category_id (it->cat), id);
      if (!err)
	err = mbusb_buf_quote (out, it->path);
      if (!err)
	err = mbusb_buf_puts (out, "\n}\n");
      shown++;
    }

  grub_free (idx);
  grub_free (needle);
  grub_snprintf (buf, sizeof (buf), "%llu", (unsigned long long) shown);
  grub_env_set ("mbusb_shown", buf);
  return err;
}
