/* util.c - string, buffer and checksum helpers.
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/mm.h>
#include <grub/misc.h>
#include "mbusb.h"

grub_err_t
mbusb_buf_add (struct mbusb_buf *b, const char *s, grub_size_t n)
{
  if (b->len + n + 1 > b->cap)
    {
      grub_size_t ncap = b->cap ? b->cap : 4096;
      char *nd;
      while (b->len + n + 1 > ncap)
	ncap *= 2;
      nd = grub_realloc (b->data, ncap);
      if (!nd)
	return grub_errno;
      b->data = nd;
      b->cap = ncap;
    }
  grub_memcpy (b->data + b->len, s, n);
  b->len += n;
  b->data[b->len] = '\0';
  return GRUB_ERR_NONE;
}

grub_err_t
mbusb_buf_puts (struct mbusb_buf *b, const char *s)
{
  return mbusb_buf_add (b, s, grub_strlen (s));
}

grub_err_t
mbusb_buf_printf (struct mbusb_buf *b, const char *fmt, ...)
{
  va_list ap;
  char *s;
  grub_err_t err;

  va_start (ap, fmt);
  s = grub_xvasprintf (fmt, ap);
  va_end (ap);
  if (!s)
    return grub_errno;
  err = mbusb_buf_puts (b, s);
  grub_free (s);
  return err;
}

grub_err_t
mbusb_buf_quote (struct mbusb_buf *b, const char *s)
{
  grub_err_t err = mbusb_buf_add (b, "'", 1);
  for (; !err && *s; s++)
    {
      if (*s == '\'')
	err = mbusb_buf_puts (b, "'\\''");
      else if (*s == '\n' || *s == '\r')
	err = mbusb_buf_add (b, " ", 1);
      else
	err = mbusb_buf_add (b, s, 1);
    }
  if (!err)
    err = mbusb_buf_add (b, "'", 1);
  return err;
}

void
mbusb_buf_free (struct mbusb_buf *b)
{
  grub_free (b->data);
  b->data = NULL;
  b->len = b->cap = 0;
}

grub_uint32_t
mbusb_crc32 (const void *buf, grub_size_t len)
{
  const grub_uint8_t *p = buf;
  grub_uint32_t crc = 0xffffffff;
  grub_size_t i;
  int k;

  for (i = 0; i < len; i++)
    {
      crc ^= p[i];
      for (k = 0; k < 8; k++)
	crc = (crc >> 1) ^ (0xedb88320 & (-(grub_int32_t) (crc & 1)));
    }
  return ~crc;
}

/* Decode one UTF-8 sequence. Invalid bytes are returned as themselves. */
static grub_uint32_t
utf8_next (const grub_uint8_t **pp)
{
  const grub_uint8_t *p = *pp;
  grub_uint32_t c = *p;
  int extra = 0, i;

  if (c < 0x80)
    extra = 0;
  else if ((c & 0xe0) == 0xc0)
    extra = 1, c &= 0x1f;
  else if ((c & 0xf0) == 0xe0)
    extra = 2, c &= 0x0f;
  else if ((c & 0xf8) == 0xf0)
    extra = 3, c &= 0x07;
  else
    {
      *pp = p + 1;
      return c;
    }
  for (i = 1; i <= extra; i++)
    if ((p[i] & 0xc0) != 0x80)
      {
	*pp = p + 1;
	return *p;
      }
  for (i = 1; i <= extra; i++)
    c = (c << 6) | (p[i] & 0x3f);
  *pp = p + 1 + extra;
  return c;
}

static grub_uint32_t
fold_cp (grub_uint32_t c)
{
  if (c >= 'A' && c <= 'Z')
    return c + 32;
  if (c == 0x401 || c == 0x451)		/* Ё, ё -> е: search comfort */
    return 0x435;
  if (c >= 0x410 && c <= 0x42f)		/* А..Я */
    return c + 32;
  if (c >= 0x400 && c <= 0x40f)		/* Ѐ..Џ */
    return c + 80;
  if (c >= 0xc0 && c <= 0xde && c != 0xd7)	/* Latin-1 capitals */
    return c + 32;
  return c;
}

grub_uint32_t *
mbusb_fold (const char *s, grub_size_t *out_len)
{
  grub_size_t n = grub_strlen (s), i = 0;
  const grub_uint8_t *p = (const grub_uint8_t *) s;
  grub_uint32_t *r = grub_calloc (n + 1, sizeof (*r));

  if (!r)
    return NULL;
  while (*p)
    r[i++] = fold_cp (utf8_next (&p));
  r[i] = 0;
  if (out_len)
    *out_len = i;
  return r;
}

int
mbusb_fold_cmp (const grub_uint32_t *a, const grub_uint32_t *b)
{
  while (*a && *a == *b)
    a++, b++;
  if (*a == *b)
    return 0;
  return *a < *b ? -1 : 1;
}

int
mbusb_fold_contains (const grub_uint32_t *hay, grub_size_t hay_len,
		     const grub_uint32_t *needle, grub_size_t needle_len)
{
  grub_size_t i, j;

  if (needle_len == 0)
    return 1;
  if (needle_len > hay_len)
    return 0;
  for (i = 0; i + needle_len <= hay_len; i++)
    {
      for (j = 0; j < needle_len && hay[i + j] == needle[j]; j++)
	;
      if (j == needle_len)
	return 1;
    }
  return 0;
}

int
mbusb_streq_fold (const char *a, const char *b)
{
  const grub_uint8_t *pa = (const grub_uint8_t *) a;
  const grub_uint8_t *pb = (const grub_uint8_t *) b;

  while (*pa && *pb)
    if (fold_cp (utf8_next (&pa)) != fold_cp (utf8_next (&pb)))
      return 0;
  return *pa == 0 && *pb == 0;
}

char *
mbusb_path_norm (const char *p)
{
  grub_size_t n = grub_strlen (p);
  char *r = grub_malloc (n + 2), *o = r;

  if (!r)
    return NULL;
  if (*p != '/' && *p != '\\')
    *o++ = '/';
  for (; *p; p++)
    {
      char c = (*p == '\\') ? '/' : *p;
      if (c == '/' && o > r && o[-1] == '/')
	continue;
      *o++ = c;
    }
  *o = '\0';
  return r;
}

char *
mbusb_trim (char *s)
{
  char *e;

  while (*s == ' ' || *s == '\t' || *s == '\r' || *s == '\n')
    s++;
  e = s + grub_strlen (s);
  while (e > s && (e[-1] == ' ' || e[-1] == '\t' || e[-1] == '\r'
		   || e[-1] == '\n'))
    *--e = '\0';
  return s;
}

int
mbusb_parse_bool (const char *v, int def)
{
  if (!v || !*v)
    return def;
  if (grub_strcasecmp (v, "1") == 0 || grub_strcasecmp (v, "yes") == 0
      || grub_strcasecmp (v, "true") == 0 || grub_strcasecmp (v, "on") == 0)
    return 1;
  if (grub_strcasecmp (v, "0") == 0 || grub_strcasecmp (v, "no") == 0
      || grub_strcasecmp (v, "false") == 0 || grub_strcasecmp (v, "off") == 0)
    return 0;
  return def;
}

void
mbusb_format_size (grub_uint64_t bytes, int ru, char *out, grub_size_t outlen)
{
  /* grub_divmod64: i386-pc has no libgcc 64-bit division helpers. */
  static const struct { grub_uint64_t unit; const char *ru, *en; int frac; }
  units[] = {
    { 1ULL << 40, "ТиБ", "TiB", 1 },
    { 1ULL << 30, "ГиБ", "GiB", 1 },
    { 1ULL << 20, "МиБ", "MiB", 0 },
    { 1ULL << 10, "КиБ", "KiB", 0 },
  };
  unsigned i;

  for (i = 0; i < ARRAY_SIZE (units); i++)
    if (bytes >= units[i].unit || i == ARRAY_SIZE (units) - 1)
      {
	const char *u = ru ? units[i].ru : units[i].en;
	if (units[i].frac)
	  {
	    grub_uint64_t rem;
	    grub_uint64_t t = grub_divmod64 (bytes * 10 + units[i].unit / 2,
					     units[i].unit, NULL);
	    grub_uint64_t whole = grub_divmod64 (t, 10, &rem);
	    grub_snprintf (out, outlen, "%llu%s%llu %s",
			   (unsigned long long) whole, ru ? "," : ".",
			   (unsigned long long) rem, u);
	  }
	else
	  grub_snprintf (out, outlen, "%llu %s",
			 (unsigned long long)
			 grub_divmod64 (bytes + units[i].unit / 2,
					units[i].unit, NULL), u);
	return;
      }
}

char *
mbusb_devname (const char *s)
{
  grub_size_t n;

  if (*s == '(')
    s++;
  n = grub_strlen (s);
  if (n && s[n - 1] == ')')
    n--;
  return grub_strndup (s, n);
}

const char *
mbusb_opt (int argc, char **args, const char *name)
{
  grub_size_t n = grub_strlen (name);
  int i;

  for (i = 0; i < argc; i++)
    if (args[i][0] == '-' && args[i][1] == '-'
	&& grub_strncmp (args[i] + 2, name, n) == 0 && args[i][2 + n] == '=')
      return args[i] + 3 + n;
  return NULL;
}
