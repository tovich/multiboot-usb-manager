/* ini.c - INI parser with optional CRC32 integrity header.
 *
 * Format (UTF-8, optional BOM):
 *   ; mbusb-checksum: crc32=XXXXXXXX     <- optional, must be the first line;
 *                                           CRC32 of every byte after that line
 *   ; comment            # comment
 *   [section]
 *   key = value
 *   key = "value with ; and leading/trailing spaces"
 *   key = value ; comment   (" ;" or " #" after whitespace starts a comment)
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/mm.h>
#include <grub/misc.h>
#include <grub/file.h>
#include "mbusb.h"

#define MBUSB_INI_MAX (1024 * 1024)
#define CRC_TAG "; mbusb-checksum: crc32="

const char *
mbusb_ini_status_name (enum mbusb_ini_status st)
{
  switch (st)
    {
    case MBUSB_INI_OK: return "ok";
    case MBUSB_INI_MISSING: return "missing";
    case MBUSB_INI_BAD_CRC: return "bad_crc";
    case MBUSB_INI_SYNTAX: return "syntax";
    case MBUSB_INI_TOO_BIG: return "too_big";
    }
  return "unknown";
}

static char *
strip_value (char *v)
{
  char *p;

  v = mbusb_trim (v);
  if (*v == '"')
    {
      char *e = grub_strrchr (v + 1, '"');
      if (e)
	{
	  *e = '\0';
	  return v + 1;
	}
    }
  for (p = v; *p; p++)
    if ((*p == ';' || *p == '#') && p > v && (p[-1] == ' ' || p[-1] == '\t'))
      {
	*p = '\0';
	break;
      }
  return mbusb_trim (v);
}

/* Two passes: the first only validates, the second calls CB. A file with a
   syntax error is therefore rejected as a whole instead of half-applied. */
static enum mbusb_ini_status
parse_text (char *text, mbusb_ini_cb cb, void *data, int *line_out)
{
  int pass;

  for (pass = 0; pass < 2; pass++)
    {
      char *copy = grub_strdup (text), *p, *section;
      int line = 0;

      if (!copy)
	return MBUSB_INI_TOO_BIG;
      section = NULL;
      p = copy;
      while (p && *p)
	{
	  char *nl = grub_strchr (p, '\n'), *l, *eq;

	  if (nl)
	    *nl = '\0';
	  line++;
	  l = mbusb_trim (p);
	  p = nl ? nl + 1 : NULL;

	  if (*l == '\0' || *l == ';' || *l == '#')
	    continue;
	  if (*l == '[')
	    {
	      char *e = grub_strrchr (l, ']');
	      if (!e || e == l + 1)
		goto syntax;
	      *e = '\0';
	      section = mbusb_trim (l + 1);
	      continue;
	    }
	  eq = grub_strchr (l, '=');
	  if (!eq || eq == l)
	    goto syntax;
	  *eq = '\0';
	  if (pass == 1 && cb)
	    {
	      grub_err_t err = cb (section ? section : "", mbusb_trim (l),
				   strip_value (eq + 1), data);
	      if (err)
		{
		  grub_free (copy);
		  grub_errno = GRUB_ERR_NONE;
		  return MBUSB_INI_SYNTAX;
		}
	    }
	  continue;
	syntax:
	  if (line_out)
	    *line_out = line;
	  grub_free (copy);
	  return MBUSB_INI_SYNTAX;
	}
      grub_free (copy);
    }
  return MBUSB_INI_OK;
}

enum mbusb_ini_status
mbusb_ini_parse (const char *file, mbusb_ini_cb cb, void *data, int *line)
{
  grub_file_t f;
  grub_off_t size;
  char *buf, *text;
  enum mbusb_ini_status st;

  if (line)
    *line = 0;
  f = grub_file_open (file, GRUB_FILE_TYPE_CONFIG | GRUB_FILE_TYPE_NO_DECOMPRESS);
  if (!f)
    {
      grub_errno = GRUB_ERR_NONE;
      return MBUSB_INI_MISSING;
    }
  size = grub_file_size (f);
  if (size > MBUSB_INI_MAX)
    {
      grub_file_close (f);
      return MBUSB_INI_TOO_BIG;
    }
  buf = grub_malloc (size + 1);
  if (!buf)
    {
      grub_file_close (f);
      grub_errno = GRUB_ERR_NONE;
      return MBUSB_INI_TOO_BIG;
    }
  if (grub_file_read (f, buf, size) != (grub_ssize_t) size)
    {
      grub_free (buf);
      grub_file_close (f);
      grub_errno = GRUB_ERR_NONE;
      return MBUSB_INI_MISSING;
    }
  grub_file_close (f);
  buf[size] = '\0';

  text = buf;
  if (size >= 3 && (grub_uint8_t) text[0] == 0xef
      && (grub_uint8_t) text[1] == 0xbb && (grub_uint8_t) text[2] == 0xbf)
    text += 3;

  if (grub_strncmp (text, CRC_TAG, sizeof (CRC_TAG) - 1) == 0)
    {
      const char *hex = text + sizeof (CRC_TAG) - 1;
      const char *end;
      char *body = grub_strchr (text, '\n');
      grub_uint32_t want = grub_strtoul (hex, &end, 16);

      if (!body || end == hex)
	{
	  grub_free (buf);
	  return MBUSB_INI_BAD_CRC;
	}
      body++;
      if (mbusb_crc32 (body, grub_strlen (body)) != want)
	{
	  grub_free (buf);
	  return MBUSB_INI_BAD_CRC;
	}
    }

  st = parse_text (text, cb, data, line);
  grub_free (buf);
  return st;
}
