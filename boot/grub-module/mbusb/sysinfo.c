/* sysinfo.c - platform, memory and boot-drive information for the menu.
 *
 * mbusb_sysinfo [--disk=hdN] [--lang=ru|en]
 *   $mbusb_sys_platform  "UEFI x64" | "BIOS"
 *   $mbusb_sys_ram       usable RAM reported by the firmware memory map
 *   $mbusb_sys_disk_size size of the boot drive
 *   $mbusb_sys_disk_model  USB vendor + product strings (UEFI only: read from
 *                          EFI_USB_IO_PROTOCOL string descriptors). BIOS INT 13h
 *                          does not expose the model, the variable is empty.
 *   $mbusb_sys_usb       "USB 2.0" / "USB 3.x" from the device descriptor bcdUSB
 *                        (what the stick supports, not the negotiated link)
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/mm.h>
#include <grub/misc.h>
#include <grub/env.h>
#include <grub/disk.h>
#include <grub/memory.h>
#include <grub/charset.h>
#include "mbusb.h"

#ifdef GRUB_MACHINE_EFI
#include <grub/efi/efi.h>
#include <grub/efi/api.h>
#include <grub/efi/disk.h>

struct usb_device_descriptor
{
  grub_uint8_t length;
  grub_uint8_t descriptor_type;
  grub_uint16_t bcd_usb;
  grub_uint8_t device_class;
  grub_uint8_t device_subclass;
  grub_uint8_t device_protocol;
  grub_uint8_t max_packet_size0;
  grub_uint16_t id_vendor;
  grub_uint16_t id_product;
  grub_uint16_t bcd_device;
  grub_uint8_t str_manufacturer;
  grub_uint8_t str_product;
  grub_uint8_t str_serial_number;
  grub_uint8_t num_configurations;
} GRUB_PACKED;

/* EFI_USB_IO_PROTOCOL, UEFI spec 2.10 §17.2.4. Only the members we call
   are typed; the order of all members must match the specification. */
struct usb_io_protocol
{
  void *usb_control_transfer;
  void *usb_bulk_transfer;
  void *usb_async_interrupt_transfer;
  void *usb_sync_interrupt_transfer;
  void *usb_isochronous_transfer;
  void *usb_async_isochronous_transfer;
  grub_efi_status_t (__grub_efi_api *usb_get_device_descriptor)
    (struct usb_io_protocol *this, struct usb_device_descriptor *desc);
  void *usb_get_config_descriptor;
  void *usb_get_interface_descriptor;
  void *usb_get_endpoint_descriptor;
  grub_efi_status_t (__grub_efi_api *usb_get_string_descriptor)
    (struct usb_io_protocol *this, grub_uint16_t lang_id,
     grub_uint8_t string_id, grub_efi_char16_t **string);
  grub_efi_status_t (__grub_efi_api *usb_get_supported_languages)
    (struct usb_io_protocol *this, grub_uint16_t **lang_id_table,
     grub_uint16_t *table_size);
  void *usb_port_reset;
};

static char *
usb_string (struct usb_io_protocol *io, grub_uint16_t lang, grub_uint8_t id)
{
  grub_efi_char16_t *s = NULL;
  grub_size_t n;
  char *r;

  if (!id || io->usb_get_string_descriptor (io, lang, id, &s) != GRUB_EFI_SUCCESS
      || !s)
    return NULL;
  for (n = 0; s[n]; n++)
    ;
  r = grub_calloc (n * GRUB_MAX_UTF8_PER_UTF16 + 1, 1);
  if (r)
    *grub_utf16_to_utf8 ((grub_uint8_t *) r, s, n) = '\0';
  grub_efi_system_table->boot_services->free_pool (s);
  return r;
}

static void
efi_usb_info (grub_disk_t disk)
{
  static grub_guid_t usb_io_guid = GRUB_EFI_USB_IO_PROTOCOL_GUID;
  grub_efi_handle_t h, usb_h = NULL;
  grub_efi_device_path_t *dp, *dpw;
  struct usb_io_protocol *io;
  struct usb_device_descriptor dd;
  grub_uint16_t *langs = NULL, nlangs = 0, lang = 0x0409;
  char *vendor, *product, *model;

  h = grub_efidisk_get_device_handle (disk);
  if (!h)
    return;
  dp = grub_efi_get_device_path (h);
  if (!dp)
    return;
  dpw = dp;
  if (grub_efi_system_table->boot_services->locate_device_path
      (&usb_io_guid, &dpw, &usb_h) != GRUB_EFI_SUCCESS || !usb_h)
    return;
  io = grub_efi_open_protocol (usb_h, &usb_io_guid,
			       GRUB_EFI_OPEN_PROTOCOL_GET_PROTOCOL);
  if (!io || io->usb_get_device_descriptor (io, &dd) != GRUB_EFI_SUCCESS)
    return;

  if (dd.bcd_usb >= 0x0300)
    grub_env_set ("mbusb_sys_usb", "USB 3.x");
  else if (dd.bcd_usb >= 0x0200)
    grub_env_set ("mbusb_sys_usb", "USB 2.0");
  else
    grub_env_set ("mbusb_sys_usb", "USB 1.x");

  if (io->usb_get_supported_languages (io, &langs, &nlangs) == GRUB_EFI_SUCCESS
      && langs && nlangs >= 2)
    lang = langs[0];

  vendor = usb_string (io, lang, dd.str_manufacturer);
  product = usb_string (io, lang, dd.str_product);
  model = grub_xasprintf ("%s%s%s", vendor ? mbusb_trim (vendor) : "",
			  (vendor && product) ? " " : "",
			  product ? mbusb_trim (product) : "");
  if (model && *model)
    grub_env_set ("mbusb_sys_disk_model", model);
  else
    {
      char ids[32];
      grub_snprintf (ids, sizeof (ids), "USB %04x:%04x", dd.id_vendor,
		     dd.id_product);
      grub_env_set ("mbusb_sys_disk_model", ids);
    }
  grub_free (vendor);
  grub_free (product);
  grub_free (model);
}
#endif

static int
mmap_hook (grub_uint64_t addr __attribute__ ((unused)), grub_uint64_t size,
	   grub_memory_type_t type, void *data)
{
  grub_uint64_t *total = data;

  if (type == GRUB_MEMORY_AVAILABLE)
    *total += size;
  return 0;
}

grub_err_t
mbusb_cmd_sysinfo_impl (int argc, char **args)
{
  const char *diskname = mbusb_opt (argc, args, "disk");
  const char *lang = mbusb_opt (argc, args, "lang");
  int ru = !lang || grub_strcmp (lang, "en") != 0;
  grub_uint64_t ram = 0;
  char buf[64];

#ifdef GRUB_MACHINE_EFI
# if defined (__x86_64__)
  grub_env_set ("mbusb_sys_platform", "UEFI x64");
# else
  grub_env_set ("mbusb_sys_platform", "UEFI");
# endif
#else
  grub_env_set ("mbusb_sys_platform", "BIOS");
#endif

  grub_env_set ("mbusb_sys_ram", "");
  grub_env_set ("mbusb_sys_disk_size", "");
  grub_env_set ("mbusb_sys_disk_model", "");
  grub_env_set ("mbusb_sys_usb", "");

  if (grub_machine_mmap_iterate (mmap_hook, &ram) == GRUB_ERR_NONE && ram)
    {
      mbusb_format_size (ram, ru, buf, sizeof (buf));
      grub_env_set ("mbusb_sys_ram", buf);
    }
  grub_errno = GRUB_ERR_NONE;

  if (diskname && *diskname)
    {
      char *name = mbusb_devname (diskname);
      grub_disk_t disk = name ? grub_disk_open (name) : NULL;

      grub_free (name);
      if (disk)
	{
	  grub_uint64_t sectors = grub_disk_native_sectors (disk);
	  if (sectors != GRUB_DISK_SIZE_UNKNOWN)
	    {
	      mbusb_format_size (sectors << disk->log_sector_size, ru, buf,
				 sizeof (buf));
	      grub_env_set ("mbusb_sys_disk_size", buf);
	    }
#ifdef GRUB_MACHINE_EFI
	  efi_usb_info (disk);
#endif
	  grub_disk_close (disk);
	}
      grub_errno = GRUB_ERR_NONE;
    }
  return GRUB_ERR_NONE;
}
