/* images.c - per-image overrides loaded from images.ini.
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/mm.h>
#include <grub/misc.h>
#include "mbusb.h"

static struct mbusb_image_cfg *images;
static grub_size_t n_images, cap_images;

void
mbusb_images_clear (void)
{
  grub_size_t i;

  for (i = 0; i < n_images; i++)
    {
      grub_free (images[i].path);
      grub_free (images[i].title);
      grub_free (images[i].category);
      grub_free (images[i].profile);
      grub_free (images[i].params);
      grub_free (images[i].method);
      grub_free (images[i].sha256);
    }
  grub_free (images);
  images = NULL;
  n_images = cap_images = 0;
}

struct mbusb_image_cfg *
mbusb_images_lookup (const char *path)
{
  grub_size_t i;

  for (i = 0; i < n_images; i++)
    if (mbusb_streq_fold (images[i].path, path))
      return &images[i];
  return NULL;
}

static grub_err_t
set_str (char **dst, const char *v)
{
  char *s = grub_strdup (v);
  if (!s)
    return grub_errno;
  grub_free (*dst);
  *dst = s;
  return GRUB_ERR_NONE;
}

grub_err_t
mbusb_images_add_kv (const char *section, const char *key, const char *value,
		     void *data __attribute__ ((unused)))
{
  struct mbusb_image_cfg *img;
  char *norm;

  if (!*section)
    return GRUB_ERR_NONE;	/* keys before the first section are ignored */
  norm = mbusb_path_norm (section);
  if (!norm)
    return grub_errno;
  img = mbusb_images_lookup (norm);
  if (!img)
    {
      if (n_images == cap_images)
	{
	  grub_size_t nc = cap_images ? cap_images * 2 : 32;
	  struct mbusb_image_cfg *ni = grub_realloc (images, nc * sizeof (*ni));
	  if (!ni)
	    {
	      grub_free (norm);
	      return grub_errno;
	    }
	  images = ni;
	  cap_images = nc;
	}
      img = &images[n_images++];
      grub_memset (img, 0, sizeof (*img));
      img->path = norm;
      img->priority = -1;
    }
  else
    grub_free (norm);

  if (grub_strcmp (key, "title") == 0)
    return set_str (&img->title, value);
  if (grub_strcmp (key, "category") == 0)
    return set_str (&img->category, value);
  if (grub_strcmp (key, "profile") == 0)
    return set_str (&img->profile, value);
  if (grub_strcmp (key, "params") == 0)
    return set_str (&img->params, value);
  if (grub_strcmp (key, "method") == 0)
    return set_str (&img->method, value);
  if (grub_strcmp (key, "sha256") == 0)
    return set_str (&img->sha256, value);
  if (grub_strcmp (key, "priority") == 0)
    {
      const char *end;
      unsigned long p = grub_strtoul (value, &end, 10);
      grub_errno = GRUB_ERR_NONE;
      img->priority = (end != value && p <= 100000) ? (int) p : -1;
      return GRUB_ERR_NONE;
    }
  if (grub_strcmp (key, "hidden") == 0)
    {
      img->hidden = mbusb_parse_bool (value, 0);
      return GRUB_ERR_NONE;
    }
  /* Unknown keys are kept for forward compatibility: ignore silently. */
  return GRUB_ERR_NONE;
}
