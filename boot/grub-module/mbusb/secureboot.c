/* secureboot.c - UEFI Secure Boot state and MOK enrollment requests.
 *
 * mbusb_secureboot
 *   $mbusb_sb  "on" when the firmware enforces Secure Boot, otherwise "off".
 *
 * mbusb_mok_check FILE...
 *   FILE: DER X.509 certificates. $mbusb_mok_missing = how many of them are
 *   not yet in the MOK list (read from shim's runtime mirror MokListRT,
 *   MokListRT1, ...). Fails when shim's mirror is absent (not booted by shim).
 *
 * mbusb_mok_request --password=DIGITS|auto FILE...
 *   Ask shim to enroll the certificates that are missing: writes MokNew (one
 *   EFI_SIGNATURE_LIST per certificate) and MokAuth = SHA256 (MokNew ||
 *   password as UCS-2), the format MokManager checks (shim 16.1,
 *   MokManager.c: match_password/compute_pw_hash). On the next start shim
 *   opens MokManager; nothing is trusted until the user confirms there and
 *   types the password. Sets $mbusb_mok_requested to the number of
 *   certificates in the request and $mbusb_mok_password to the password
 *   ("auto": 6 digits made here; it only proves that the person at the
 *   keyboard confirms the request, it is shown on screen anyway).
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/mm.h>
#include <grub/misc.h>
#include <grub/env.h>
#include <grub/err.h>
#include <grub/file.h>
#include <grub/crypto.h>
#include <grub/time.h>
#include <grub/efi/efi.h>
#include <grub/efi/sb.h>
#include "mbusb.h"

/* SHIM_LOCK_GUID: owner of MokList, MokNew, MokAuth. */
static const grub_guid_t shim_guid =
  { 0x605dab50, 0xe046, 0x4300,
    { 0xab, 0xb6, 0x3d, 0xd8, 0x10, 0xdd, 0x8b, 0x23 } };
/* EFI_CERT_X509_GUID */
static const grub_guid_t x509_guid =
  { 0xa5c059a1, 0x94e4, 0x4aa7,
    { 0x87, 0xb5, 0xab, 0x15, 0x5c, 0x2b, 0xf0, 0x72 } };
/* Signature owner we write into MokNew (any GUID is accepted). */
static const grub_guid_t owner_guid =
  { 0x7a3d6b2e, 0x5c1f, 0x4e8a,
    { 0x9b, 0x40, 0x4d, 0x42, 0x55, 0x53, 0x42, 0x01 } };

struct sig_list_header
{
  grub_guid_t type;
  grub_uint32_t list_size;
  grub_uint32_t header_size;
  grub_uint32_t sig_size;
} GRUB_PACKED;

#define MAX_CERT (64 * 1024)
#define MAX_FILES 32

grub_err_t
mbusb_cmd_secureboot_impl (void)
{
  grub_env_set ("mbusb_sb",
		grub_efi_get_secureboot () == GRUB_EFI_SECUREBOOT_MODE_ENABLED
		? "on" : "off");
  return GRUB_ERR_NONE;
}

static grub_err_t
read_cert (const char *path, grub_uint8_t **data, grub_size_t *size)
{
  grub_file_t f;
  grub_off_t n;

  f = grub_file_open (path, GRUB_FILE_TYPE_PUBLIC_KEY);
  if (!f)
    return grub_errno;
  n = grub_file_size (f);
  if (n < 16 || n > MAX_CERT)
    {
      grub_file_close (f);
      return grub_error (GRUB_ERR_BAD_FILE_TYPE, "%s: not a certificate", path);
    }
  *data = grub_malloc (n);
  if (!*data)
    {
      grub_file_close (f);
      return grub_errno;
    }
  if (grub_file_read (f, *data, n) != (grub_ssize_t) n)
    {
      grub_free (*data);
      grub_file_close (f);
      return grub_errno ? grub_errno
	: grub_error (GRUB_ERR_FILE_READ_ERROR, "%s: short read", path);
    }
  grub_file_close (f);
  /* DER X.509: SEQUENCE with a long-form length. */
  if ((*data)[0] != 0x30)
    {
      grub_free (*data);
      return grub_error (GRUB_ERR_BAD_FILE_TYPE, "%s: not DER", path);
    }
  *size = n;
  return GRUB_ERR_NONE;
}

/* The MOK list shim mirrors for the OS: MokListRT, then MokListRT1,
   MokListRT2, ... when it did not fit into one variable. */
static grub_err_t
read_mok_list (grub_uint8_t **out, grub_size_t *out_size)
{
  grub_uint8_t *all = NULL;
  grub_size_t total = 0;
  int i;

  for (i = 0; i < 16; i++)
    {
      char name[16];
      void *data = NULL;
      grub_size_t size = 0;
      grub_uint8_t *n;

      if (i == 0)
	grub_strcpy (name, "MokListRT");
      else
	grub_snprintf (name, sizeof (name), "MokListRT%d", i);
      if (grub_efi_get_variable (name, &shim_guid, &size, &data)
	  != GRUB_EFI_SUCCESS || !data)
	break;
      n = grub_realloc (all, total + size);
      if (!n)
	{
	  grub_free (data);
	  grub_free (all);
	  return grub_errno;
	}
      all = n;
      grub_memcpy (all + total, data, size);
      total += size;
      grub_free (data);
    }
  grub_errno = GRUB_ERR_NONE;
  if (i == 0)
    return grub_error (GRUB_ERR_BAD_DEVICE, "MokListRT not found (not started by shim?)");
  *out = all;
  *out_size = total;
  return GRUB_ERR_NONE;
}

/* Does the EFI_SIGNATURE_LIST sequence LIST contain the X.509 CERT? */
static int
list_has_cert (const grub_uint8_t *list, grub_size_t size,
	       const grub_uint8_t *cert, grub_size_t cert_size)
{
  grub_size_t off = 0;

  while (off + sizeof (struct sig_list_header) <= size)
    {
      struct sig_list_header h;
      grub_size_t pos, end;

      grub_memcpy (&h, list + off, sizeof (h));
      if (h.list_size < sizeof (h) || h.list_size > size - off)
	break;
      end = off + h.list_size;
      pos = off + sizeof (h) + h.header_size;
      if (grub_memcmp (&h.type, &x509_guid, sizeof (x509_guid)) == 0
	  && h.sig_size > sizeof (grub_guid_t))
	for (; pos + h.sig_size <= end; pos += h.sig_size)
	  if (h.sig_size - sizeof (grub_guid_t) == cert_size
	      && grub_memcmp (list + pos + sizeof (grub_guid_t), cert, cert_size) == 0)
	    return 1;
      off = end;
    }
  return 0;
}

/* For each FILE: read it and note whether it is already enrolled. */
static grub_err_t
scan_certs (int argc, char **args, grub_uint8_t **certs, grub_size_t *sizes,
	    int *missing)
{
  grub_uint8_t *mok = NULL;
  grub_size_t mok_size = 0;
  grub_err_t err;
  int i;

  if (argc < 1 || argc > MAX_FILES)
    return grub_error (GRUB_ERR_BAD_ARGUMENT, "1..%d certificate files expected", MAX_FILES);
  err = read_mok_list (&mok, &mok_size);
  if (err)
    return err;
  for (i = 0; i < argc; i++)
    {
      err = read_cert (args[i], &certs[i], &sizes[i]);
      if (err)
	{
	  while (i-- > 0)
	    grub_free (certs[i]);
	  grub_free (mok);
	  return err;
	}
      missing[i] = !list_has_cert (mok, mok_size, certs[i], sizes[i]);
    }
  grub_free (mok);
  return GRUB_ERR_NONE;
}

grub_err_t
mbusb_cmd_mok_check_impl (int argc, char **args)
{
  grub_uint8_t *certs[MAX_FILES];
  grub_size_t sizes[MAX_FILES];
  int missing[MAX_FILES], i, n = 0;
  char buf[8];
  grub_err_t err;

  err = scan_certs (argc, args, certs, sizes, missing);
  if (err)
    return err;
  for (i = 0; i < argc; i++)
    {
      n += missing[i];
      grub_free (certs[i]);
    }
  grub_snprintf (buf, sizeof (buf), "%d", n);
  grub_env_set ("mbusb_mok_missing", buf);
  return GRUB_ERR_NONE;
}

grub_err_t
mbusb_cmd_mok_request_impl (int argc, char **args)
{
  grub_uint8_t *certs[MAX_FILES];
  grub_size_t sizes[MAX_FILES];
  int missing[MAX_FILES], i, n = 0;
  const char *pw;
  grub_size_t pw_len, new_size = 0, off = 0;
  grub_uint8_t *mok_new = NULL, *auth_in = NULL;
  grub_uint8_t auth[32];
  char buf[8], auto_pw[8];
  grub_err_t err;

  if (argc < 2 || grub_strncmp (args[0], "--password=", 11) != 0)
    return grub_error (GRUB_ERR_BAD_ARGUMENT,
		       "usage: mbusb_mok_request --password=DIGITS|auto FILE...");
  pw = args[0] + 11;
  if (grub_strcmp (pw, "auto") == 0)
    {
      grub_uint64_t t = grub_get_time_ms ();
      grub_uint8_t h[32];
      grub_uint32_t v;

      grub_crypto_hash (GRUB_MD_SHA256, h, &t, sizeof (t));
      v = ((grub_uint32_t) h[0] << 16 | h[1] << 8 | h[2]) % 900000 + 100000;
      grub_snprintf (auto_pw, sizeof (auto_pw), "%u", v);
      pw = auto_pw;
    }
  pw_len = grub_strlen (pw);
  /* MokManager accepts 1..256 characters; digits keep it keyboard-layout
     independent. */
  if (pw_len < 1 || pw_len > 16)
    return grub_error (GRUB_ERR_BAD_ARGUMENT, "password: 1..16 digits");
  for (i = 0; pw[i]; i++)
    if (pw[i] < '0' || pw[i] > '9')
      return grub_error (GRUB_ERR_BAD_ARGUMENT, "password: digits only");

  err = scan_certs (argc - 1, args + 1, certs, sizes, missing);
  if (err)
    return err;
  for (i = 0; i < argc - 1; i++)
    if (missing[i])
      new_size += sizeof (struct sig_list_header) + sizeof (grub_guid_t) + sizes[i];
  if (new_size == 0)
    {
      err = grub_error (GRUB_ERR_BAD_ARGUMENT, "all certificates are already enrolled");
      goto out;
    }

  mok_new = grub_zalloc (new_size);
  auth_in = grub_malloc (new_size + 2 * pw_len);
  if (!mok_new || !auth_in)
    {
      err = grub_errno;
      goto out;
    }
  for (i = 0; i < argc - 1; i++)
    {
      struct sig_list_header h;

      if (!missing[i])
	continue;
      h.type = x509_guid;
      h.header_size = 0;
      h.sig_size = sizeof (grub_guid_t) + sizes[i];
      h.list_size = sizeof (h) + h.sig_size;
      grub_memcpy (mok_new + off, &h, sizeof (h));
      grub_memcpy (mok_new + off + sizeof (h), &owner_guid, sizeof (owner_guid));
      grub_memcpy (mok_new + off + sizeof (h) + sizeof (owner_guid), certs[i], sizes[i]);
      off += h.list_size;
      n++;
    }

  /* MokAuth = SHA256 (MokNew || password as CHAR16 without terminator). */
  grub_memcpy (auth_in, mok_new, new_size);
  for (i = 0; i < (int) pw_len; i++)
    {
      auth_in[new_size + 2 * i] = (grub_uint8_t) pw[i];
      auth_in[new_size + 2 * i + 1] = 0;
    }
  grub_crypto_hash (GRUB_MD_SHA256, auth, auth_in, new_size + 2 * pw_len);

  err = grub_efi_set_variable ("MokNew", &shim_guid, mok_new, new_size);
  if (!err)
    err = grub_efi_set_variable ("MokAuth", &shim_guid, auth, sizeof (auth));
  if (err)
    {
      /* Do not leave half a request behind. */
      grub_efi_set_variable ("MokNew", &shim_guid, NULL, 0);
      grub_efi_set_variable ("MokAuth", &shim_guid, NULL, 0);
      goto out;
    }
  grub_snprintf (buf, sizeof (buf), "%d", n);
  grub_env_set ("mbusb_mok_requested", buf);
  grub_env_set ("mbusb_mok_password", pw);

 out:
  for (i = 0; i < argc - 1; i++)
    grub_free (certs[i]);
  grub_free (mok_new);
  grub_free (auth_in);
  return err;
}
