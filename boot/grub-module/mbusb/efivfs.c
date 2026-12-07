/* efivfs.c - start an EFI loader with a virtual file system (UEFI only).
 *
 * mbusb_efivfs_boot [--options=TEXT] LOADER NAME:PATH...
 *   Creates an EFI handle with EFI_SIMPLE_FILE_SYSTEM_PROTOCOL whose root
 *   directory contains the files NAME (read-only), each read through GRUB
 *   from PATH on demand - e.g. "boot.wim:(loop)/sources/boot.wim". LOADER
 *   (an EFI application, e.g. wimboot) is loaded from memory with that
 *   handle as its DeviceHandle and started.
 *
 * Used by method M4 (Windows/WinPE): wimboot reads bootmgfw.efi, BCD,
 * boot.sdi and boot.wim from the device it was loaded from. With this
 * virtual device nothing has to fit into an initrd: GRUB's Linux loaders
 * place an initrd below 896 MiB, which a 1-2 GiB boot.wim never fits.
 *
 * File data stays on the USB drive; it is read when the Windows boot
 * manager asks for it (before ExitBootServices, while GRUB's drivers still
 * work). Returns only if the loader fails or exits.
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/efi/api.h>
#include <grub/efi/efi.h>
#include <grub/err.h>
#include <grub/file.h>
#include <grub/misc.h>
#include <grub/mm.h>
#include <grub/charset.h>
#include <grub/env.h>
#include "mbusb.h"

#define VFS_MAX_FILES 16
#define EFI_FILE_PROTOCOL_REVISION 0x00010000
#define EFI_FILE_MODE_READ 1ULL
#define EFI_FILE_DIRECTORY 0x10ULL
#define EFI_FILE_READ_ONLY 0x01ULL
#define FILE_INFO_HDR 80	/* EFI_FILE_INFO up to FileName */

static grub_guid_t sfs_guid = { 0x964e5b22, 0x6459, 0x11d2,
  {0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b} };
static grub_guid_t file_info_guid = { 0x09576e92, 0x6d3f, 0x11d2,
  {0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b} };
static grub_guid_t fs_info_guid = { 0x09576e93, 0x6d3f, 0x11d2,
  {0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b} };
static grub_guid_t dp_guid = GRUB_EFI_DEVICE_PATH_GUID;
/* Vendor GUID of our device path node (random, MultiBoot USB Manager). */
static grub_guid_t vendor_guid = { 0x6d627573, 0x6276, 0x4673,
  {0x9a, 0x51, 0x2e, 0x0c, 0x6f, 0x31, 0x84, 0x07} };

struct efi_file;
typedef grub_efi_status_t (__grub_efi_api *open_t) (struct efi_file *,
						     struct efi_file **,
						     grub_efi_char16_t *,
						     grub_efi_uint64_t,
						     grub_efi_uint64_t);
typedef grub_efi_status_t (__grub_efi_api *close_t) (struct efi_file *);
typedef grub_efi_status_t (__grub_efi_api *rw_t) (struct efi_file *,
						   grub_efi_uintn_t *, void *);
typedef grub_efi_status_t (__grub_efi_api *getpos_t) (struct efi_file *,
						       grub_efi_uint64_t *);
typedef grub_efi_status_t (__grub_efi_api *setpos_t) (struct efi_file *,
						       grub_efi_uint64_t);
typedef grub_efi_status_t (__grub_efi_api *info_t) (struct efi_file *,
						     grub_guid_t *,
						     grub_efi_uintn_t *, void *);
typedef grub_efi_status_t (__grub_efi_api *setinfo_t) (struct efi_file *,
							grub_guid_t *,
							grub_efi_uintn_t, void *);

/* EFI_FILE_PROTOCOL followed by our state. */
struct efi_file
{
  grub_efi_uint64_t revision;
  open_t open;
  close_t close;
  close_t delete;
  rw_t read;
  rw_t write;
  getpos_t get_position;
  setpos_t set_position;
  info_t get_info;
  setinfo_t set_info;
  close_t flush;
  /* ours */
  int index;			/* -1: root directory */
  grub_uint64_t pos;		/* byte offset, or next entry of the root */
};

struct efi_sfs
{
  grub_efi_uint64_t revision;
  grub_efi_status_t (__grub_efi_api *open_volume) (struct efi_sfs *,
						    struct efi_file **);
};

struct vfile
{
  char *name;
  grub_efi_char16_t *wname;
  grub_size_t wlen;
  grub_file_t file;
};

static struct vfile vfiles[VFS_MAX_FILES];
static int n_vfiles;
static struct efi_sfs sfs;

static struct
{
  grub_efi_vendor_media_device_path_t vendor;
  grub_efi_device_path_t end;
} GRUB_PACKED vfs_dp;

static grub_efi_status_t __grub_efi_api file_open (struct efi_file *, struct efi_file **,
						   grub_efi_char16_t *, grub_efi_uint64_t,
						   grub_efi_uint64_t);

static grub_efi_status_t __grub_efi_api
file_close (struct efi_file *f)
{
  grub_free (f);
  return GRUB_EFI_SUCCESS;
}

static grub_efi_status_t __grub_efi_api
file_delete (struct efi_file *f)
{
  grub_free (f);
  return GRUB_EFI_WARN_DELETE_FAILURE;
}

static grub_efi_status_t __grub_efi_api
file_write (struct efi_file *f __attribute__ ((unused)),
	    grub_efi_uintn_t *size __attribute__ ((unused)),
	    void *buf __attribute__ ((unused)))
{
  return GRUB_EFI_WRITE_PROTECTED;
}

static grub_efi_status_t __grub_efi_api
file_flush (struct efi_file *f __attribute__ ((unused)))
{
  return GRUB_EFI_SUCCESS;
}

static grub_efi_status_t __grub_efi_api
file_get_position (struct efi_file *f, grub_efi_uint64_t *pos)
{
  if (f->index < 0)
    return GRUB_EFI_UNSUPPORTED;
  *pos = f->pos;
  return GRUB_EFI_SUCCESS;
}

static grub_efi_status_t __grub_efi_api
file_set_position (struct efi_file *f, grub_efi_uint64_t pos)
{
  if (f->index < 0)
    {
      if (pos != 0)
	return GRUB_EFI_UNSUPPORTED;
      f->pos = 0;
      return GRUB_EFI_SUCCESS;
    }
  if (pos == ~(grub_efi_uint64_t) 0)
    pos = grub_file_size (vfiles[f->index].file);
  f->pos = pos;
  return GRUB_EFI_SUCCESS;
}

/* EFI_FILE_INFO of entry INDEX (-1: the root) into BUF. */
static grub_efi_status_t
fill_file_info (int index, grub_efi_uintn_t *size, void *buf)
{
  grub_efi_uintn_t need;
  grub_uint8_t *p = buf;
  grub_uint64_t fsize = 0, attr;
  const grub_efi_char16_t *name;
  grub_size_t wlen;
  static const grub_efi_char16_t root_name[1] = { 0 };

  if (index < 0)
    {
      name = root_name;
      wlen = 0;
      attr = EFI_FILE_DIRECTORY | EFI_FILE_READ_ONLY;
    }
  else
    {
      name = vfiles[index].wname;
      wlen = vfiles[index].wlen;
      fsize = grub_file_size (vfiles[index].file);
      attr = EFI_FILE_READ_ONLY;
    }
  need = FILE_INFO_HDR + (wlen + 1) * sizeof (grub_efi_char16_t);
  if (*size < need)
    {
      *size = need;
      return GRUB_EFI_BUFFER_TOO_SMALL;
    }
  grub_memset (p, 0, need);
  grub_set_unaligned64 (p + 0, need);
  grub_set_unaligned64 (p + 8, fsize);
  grub_set_unaligned64 (p + 16, fsize);
  grub_set_unaligned64 (p + 72, attr);
  grub_memcpy (p + FILE_INFO_HDR, name, (wlen + 1) * sizeof (grub_efi_char16_t));
  *size = need;
  return GRUB_EFI_SUCCESS;
}

static grub_efi_status_t __grub_efi_api
file_read (struct efi_file *f, grub_efi_uintn_t *size, void *buf)
{
  grub_ssize_t got;
  grub_file_t gf;

  if (f->index < 0)
    {
      /* Directory: one EFI_FILE_INFO per call, size 0 at the end. */
      grub_efi_status_t st;
      if (f->pos >= (grub_uint64_t) n_vfiles)
	{
	  *size = 0;
	  return GRUB_EFI_SUCCESS;
	}
      st = fill_file_info ((int) f->pos, size, buf);
      if (st == GRUB_EFI_SUCCESS)
	f->pos++;
      return st;
    }
  gf = vfiles[f->index].file;
  if (f->pos >= grub_file_size (gf))
    {
      *size = 0;
      return GRUB_EFI_SUCCESS;
    }
  grub_errno = GRUB_ERR_NONE;
  if (grub_file_seek (gf, f->pos) == (grub_off_t) - 1)
    {
      grub_errno = GRUB_ERR_NONE;
      return GRUB_EFI_DEVICE_ERROR;
    }
  got = grub_file_read (gf, buf, *size);
  if (got < 0)
    {
      grub_errno = GRUB_ERR_NONE;
      return GRUB_EFI_DEVICE_ERROR;
    }
  f->pos += got;
  *size = got;
  return GRUB_EFI_SUCCESS;
}

static grub_efi_status_t __grub_efi_api
file_get_info (struct efi_file *f, grub_guid_t *type, grub_efi_uintn_t *size,
	       void *buf)
{
  if (grub_memcmp (type, &file_info_guid, sizeof (*type)) == 0)
    return fill_file_info (f->index, size, buf);
  if (grub_memcmp (type, &fs_info_guid, sizeof (*type)) == 0)
    {
      /* EFI_FILE_SYSTEM_INFO with an empty volume label. */
      grub_efi_uintn_t need = 36 + 2;
      grub_uint8_t *p = buf;
      grub_uint64_t total = 0;
      int i;
      if (*size < need)
	{
	  *size = need;
	  return GRUB_EFI_BUFFER_TOO_SMALL;
	}
      for (i = 0; i < n_vfiles; i++)
	total += grub_file_size (vfiles[i].file);
      grub_memset (p, 0, need);
      grub_set_unaligned64 (p + 0, need);
      p[8] = 1;			/* ReadOnly */
      grub_set_unaligned64 (p + 16, total);
      grub_set_unaligned32 (p + 32, 512);
      *size = need;
      return GRUB_EFI_SUCCESS;
    }
  return GRUB_EFI_UNSUPPORTED;
}

static grub_efi_status_t __grub_efi_api
file_set_info (struct efi_file *f __attribute__ ((unused)),
	       grub_guid_t *type __attribute__ ((unused)),
	       grub_efi_uintn_t size __attribute__ ((unused)),
	       void *buf __attribute__ ((unused)))
{
  return GRUB_EFI_WRITE_PROTECTED;
}

static struct efi_file *
new_file (int index)
{
  struct efi_file *f = grub_zalloc (sizeof (*f));

  if (!f)
    return NULL;
  f->revision = EFI_FILE_PROTOCOL_REVISION;
  f->open = file_open;
  f->close = file_close;
  f->delete = file_delete;
  f->read = file_read;
  f->write = file_write;
  f->get_position = file_get_position;
  f->set_position = file_set_position;
  f->get_info = file_get_info;
  f->set_info = file_set_info;
  f->flush = file_flush;
  f->index = index;
  return f;
}

static int
wname_eq (const grub_efi_char16_t *a, const grub_efi_char16_t *b)
{
  for (;; a++, b++)
    {
      grub_efi_char16_t x = *a, y = *b;
      if (x >= 'A' && x <= 'Z')
	x += 'a' - 'A';
      if (y >= 'A' && y <= 'Z')
	y += 'a' - 'A';
      if (x != y)
	return 0;
      if (!x)
	return 1;
    }
}

static grub_efi_status_t __grub_efi_api
file_open (struct efi_file *f, struct efi_file **out, grub_efi_char16_t *name,
	   grub_efi_uint64_t mode, grub_efi_uint64_t attr __attribute__ ((unused)))
{
  int i;

  if (mode != EFI_FILE_MODE_READ)
    return GRUB_EFI_WRITE_PROTECTED;
  while (*name == '\\')
    name++;
  if (f->index >= 0 && *name)
    return GRUB_EFI_NOT_FOUND;	/* files have no children */
  if (!*name || (name[0] == '.' && !name[1]))
    {
      *out = new_file (f->index);
      return *out ? GRUB_EFI_SUCCESS : GRUB_EFI_OUT_OF_RESOURCES;
    }
  for (i = 0; i < n_vfiles; i++)
    if (wname_eq (name, vfiles[i].wname))
      {
	*out = new_file (i);
	return *out ? GRUB_EFI_SUCCESS : GRUB_EFI_OUT_OF_RESOURCES;
      }
  return GRUB_EFI_NOT_FOUND;
}

static grub_efi_status_t __grub_efi_api
sfs_open_volume (struct efi_sfs *s __attribute__ ((unused)), struct efi_file **root)
{
  *root = new_file (-1);
  return *root ? GRUB_EFI_SUCCESS : GRUB_EFI_OUT_OF_RESOURCES;
}

static void
vfs_clear (void)
{
  int i;

  for (i = 0; i < n_vfiles; i++)
    {
      if (vfiles[i].file)
	grub_file_close (vfiles[i].file);
      grub_free (vfiles[i].name);
      grub_free (vfiles[i].wname);
    }
  grub_memset (vfiles, 0, sizeof (vfiles));
  n_vfiles = 0;
}

static grub_err_t
vfs_add (const char *spec)
{
  const char *colon = grub_strchr (spec, ':');
  struct vfile *v;
  grub_size_t len, i;

  if (!colon || colon == spec || !colon[1])
    return grub_error (GRUB_ERR_BAD_ARGUMENT, "expected NAME:PATH, got %s", spec);
  if (n_vfiles == VFS_MAX_FILES)
    return grub_error (GRUB_ERR_OUT_OF_RANGE, "too many files");
  v = &vfiles[n_vfiles];
  len = colon - spec;
  v->name = grub_strndup (spec, len);
  v->wname = grub_calloc (len + 1, sizeof (grub_efi_char16_t));
  if (!v->name || !v->wname)
    return grub_errno;
  for (i = 0; i < len; i++)
    v->wname[i] = (grub_uint8_t) spec[i];	/* names are ASCII */
  v->wlen = len;
  v->file = grub_file_open (colon + 1, GRUB_FILE_TYPE_LINUX_INITRD
			    | GRUB_FILE_TYPE_NO_DECOMPRESS);
  if (!v->file)
    {
      grub_free (v->name);
      grub_free (v->wname);
      v->name = NULL;
      v->wname = NULL;
      return grub_errno;
    }
  n_vfiles++;
  return GRUB_ERR_NONE;
}

grub_err_t
mbusb_cmd_efivfs_boot_impl (int argc, char **args)
{
  grub_efi_boot_services_t *b = grub_efi_system_table->boot_services;
  const char *opts = mbusb_opt (argc, args, "options");
  grub_efi_handle_t vfs_handle = NULL, image = NULL;
  grub_efi_loaded_image_t *li;
  grub_efi_status_t st;
  grub_file_t lf = NULL;
  void *lbuf = NULL;
  grub_ssize_t lsize;
  grub_efi_char16_t *wopts = NULL;
  grub_efi_uintn_t exit_size = 0;
  grub_efi_char16_t *exit_data = NULL;
  grub_err_t err = GRUB_ERR_NONE;
  int i, first = -1;

  grub_env_set ("mbusb_exit_text", "");
  for (i = 0; i < argc; i++)
    if (grub_strncmp (args[i], "--", 2) != 0)
      {
	if (first < 0)
	  first = i;
	else if ((err = vfs_add (args[i])))
	  goto out;
      }
  if (first < 0)
    return grub_error (GRUB_ERR_BAD_ARGUMENT,
		       "usage: mbusb_efivfs_boot [--options=TEXT] LOADER NAME:PATH...");

  /* The loader itself, into memory. */
  lf = grub_file_open (args[first], GRUB_FILE_TYPE_EFI_CHAINLOADED_IMAGE);
  if (!lf)
    {
      err = grub_errno;
      goto out;
    }
  lsize = grub_file_size (lf);
  lbuf = grub_malloc (lsize);
  if (!lbuf)
    {
      err = grub_errno;
      goto out;
    }
  if (grub_file_read (lf, lbuf, lsize) != lsize)
    {
      err = grub_error (GRUB_ERR_FILE_READ_ERROR, "cannot read %s", args[first]);
      goto out;
    }

  /* Device: vendor media node + end node, Simple File System on it. */
  grub_memset (&vfs_dp, 0, sizeof (vfs_dp));
  vfs_dp.vendor.header.type = GRUB_EFI_MEDIA_DEVICE_PATH_TYPE;
  vfs_dp.vendor.header.subtype = GRUB_EFI_VENDOR_MEDIA_DEVICE_PATH_SUBTYPE;
  vfs_dp.vendor.header.length = sizeof (vfs_dp.vendor);
  grub_memcpy (&vfs_dp.vendor.vendor_guid, &vendor_guid, sizeof (vendor_guid));
  vfs_dp.end.type = GRUB_EFI_END_DEVICE_PATH_TYPE;
  vfs_dp.end.subtype = GRUB_EFI_END_ENTIRE_DEVICE_PATH_SUBTYPE;
  vfs_dp.end.length = sizeof (vfs_dp.end);
  sfs.revision = 0x00010000;
  sfs.open_volume = sfs_open_volume;

  st = b->install_protocol_interface (&vfs_handle, &dp_guid,
				      GRUB_EFI_NATIVE_INTERFACE, &vfs_dp);
  if (st == GRUB_EFI_SUCCESS)
    st = b->install_protocol_interface (&vfs_handle, &sfs_guid,
					GRUB_EFI_NATIVE_INTERFACE, &sfs);
  if (st != GRUB_EFI_SUCCESS)
    {
      err = grub_error (GRUB_ERR_BAD_DEVICE, "cannot create the virtual device (%lx)",
			(unsigned long) st);
      goto out;
    }

  /* grub_efi_load_image goes through shim's image loader when Secure Boot
     is on (GRUB 2.14): shim checks the image against db and the MOK list. */
  st = grub_efi_load_image (0, grub_efi_image_handle,
			    (grub_efi_device_path_t *) &vfs_dp, lbuf, lsize, &image);
  if (st != GRUB_EFI_SUCCESS)
    {
      err = grub_error (GRUB_ERR_BAD_OS, "cannot load %s (%lx)", args[first],
			(unsigned long) st);
      goto out;
    }
  li = grub_efi_get_loaded_image (image);
  if (!li)
    {
      err = grub_error (GRUB_ERR_BAD_OS, "no loaded image protocol");
      goto out;
    }
  li->device_handle = vfs_handle;
  if (opts && *opts)
    {
      grub_size_t n = grub_strlen (opts);
      wopts = grub_calloc (n + 1, sizeof (grub_efi_char16_t));
      if (!wopts)
	{
	  err = grub_errno;
	  goto out;
	}
      for (grub_size_t k = 0; k < n; k++)
	wopts[k] = (grub_uint8_t) opts[k];
      li->load_options = wopts;
      li->load_options_size = (n + 1) * sizeof (grub_efi_char16_t);
    }

  grub_errno = GRUB_ERR_NONE;
  st = grub_efi_start_image (image, &exit_size, &exit_data);
  if (exit_data)
    {
      /* ExitData starts with a null-terminated UCS-2 string (UEFI spec):
	 the loader's own error message (our wimboot passes it), kept in
	 mbusb_exit_text for the error screen. Printable ASCII only. */
      char text[256];
      grub_size_t n = 0, k, max = exit_size / sizeof (grub_efi_char16_t);
      for (k = 0; k < max && exit_data[k] && n + 1 < sizeof (text); k++)
	if (exit_data[k] >= 0x20 && exit_data[k] < 0x7f)
	  text[n++] = (char) exit_data[k];
	else if (exit_data[k] == '\n' && n && text[n - 1] != ' ')
	  text[n++] = ' ';
      while (n && text[n - 1] == ' ')
	n--;
      text[n] = 0;
      grub_env_set ("mbusb_exit_text", text);
      b->free_pool (exit_data);
    }
  err = grub_error (GRUB_ERR_BAD_OS, "%s returned (%lx)", args[first],
		    (unsigned long) st);

 out:
  if (image)
    grub_efi_unload_image (image);
  if (vfs_handle)
    {
      b->uninstall_protocol_interface (vfs_handle, &sfs_guid, &sfs);
      b->uninstall_protocol_interface (vfs_handle, &dp_guid, &vfs_dp);
    }
  grub_free (wopts);
  grub_free (lbuf);
  if (lf)
    grub_file_close (lf);
  vfs_clear ();
  return err;
}
