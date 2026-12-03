/* category.c - automatic image categories by file and folder name.
 *
 * The rules are keyword substrings of the lower-cased file name, checked in
 * table order (more specific categories first: "Hiren's BootCD PE" is WinPE,
 * not Windows). When the file name gives nothing, the names of the parent
 * folders are compared with the category ids and labels ("ISO/Linux/x.iso").
 * images.ini "category = ..." always wins over both.
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/mm.h>
#include <grub/misc.h>
#include "mbusb.h"

struct cat_info
{
  const char *id;
  const char *label_ru;
  const char *label_en;
  const char *folder_alias[4];
};

static const struct cat_info cats[MBUSB_CAT_COUNT] = {
  [MBUSB_CAT_WINDOWS] = {"windows", "Windows", "Windows", {"win", NULL}},
  [MBUSB_CAT_WINPE] = {"winpe", "Windows PE", "Windows PE", {"pe", "win-pe", NULL}},
  [MBUSB_CAT_LINUX] = {"linux", "Linux", "Linux", {NULL}},
  [MBUSB_CAT_RESCUE] = {"rescue", "Антивирусы и Rescue", "Antivirus & Rescue",
			{"antivirus", "utilities", "tools", NULL}},
  [MBUSB_CAT_DIAGNOSTICS] = {"diagnostics", "Диагностика", "Diagnostics",
			     {"diag", "test", "tests", NULL}},
  [MBUSB_CAT_VIRTUALIZATION] = {"virtualization", "Виртуализация",
				"Virtualization", {"virt", "hypervisor", NULL}},
  [MBUSB_CAT_OTHER] = {"other", "Другие", "Other", {"misc", NULL}},
};

struct rule
{
  enum mbusb_category cat;
  const char *kw;
};

/* Order matters: first match wins. */
static const struct rule rules[] = {
  /* Windows PE builds */
  {MBUSB_CAT_WINPE, "winpe"}, {MBUSB_CAT_WINPE, "win_pe"},
  {MBUSB_CAT_WINPE, "win-pe"}, {MBUSB_CAT_WINPE, "hbcd"},
  {MBUSB_CAT_WINPE, "hiren"}, {MBUSB_CAT_WINPE, "strelec"},
  {MBUSB_CAT_WINPE, "sergei"}, {MBUSB_CAT_WINPE, "pe_x64"},
  {MBUSB_CAT_WINPE, "pex64"}, {MBUSB_CAT_WINPE, "pe-x64"},
  {MBUSB_CAT_WINPE, "medicat"}, {MBUSB_CAT_WINPE, "gandalf"},
  {MBUSB_CAT_WINPE, "anhdv"}, {MBUSB_CAT_WINPE, "bootpe"},
  /* Hypervisors */
  {MBUSB_CAT_VIRTUALIZATION, "esxi"}, {MBUSB_CAT_VIRTUALIZATION, "vmvisor"},
  {MBUSB_CAT_VIRTUALIZATION, "vmware"}, {MBUSB_CAT_VIRTUALIZATION, "proxmox"},
  {MBUSB_CAT_VIRTUALIZATION, "pve-"}, {MBUSB_CAT_VIRTUALIZATION, "pve_"},
  {MBUSB_CAT_VIRTUALIZATION, "xcp-ng"}, {MBUSB_CAT_VIRTUALIZATION, "xenserver"},
  {MBUSB_CAT_VIRTUALIZATION, "citrix-hypervisor"},
  {MBUSB_CAT_VIRTUALIZATION, "hyper-v"}, {MBUSB_CAT_VIRTUALIZATION, "hyperv"},
  {MBUSB_CAT_VIRTUALIZATION, "harvester"}, {MBUSB_CAT_VIRTUALIZATION, "ovirt"},
  /* Diagnostics */
  {MBUSB_CAT_DIAGNOSTICS, "memtest"}, {MBUSB_CAT_DIAGNOSTICS, "mt86"},
  {MBUSB_CAT_DIAGNOSTICS, "hdat2"}, {MBUSB_CAT_DIAGNOSTICS, "victoria"},
  {MBUSB_CAT_DIAGNOSTICS, "mhdd"}, {MBUSB_CAT_DIAGNOSTICS, "ubcd"},
  {MBUSB_CAT_DIAGNOSTICS, "ultimatebootcd"}, {MBUSB_CAT_DIAGNOSTICS, "passmark"},
  {MBUSB_CAT_DIAGNOSTICS, "diag"}, {MBUSB_CAT_DIAGNOSTICS, "hwinfo"},
  {MBUSB_CAT_DIAGNOSTICS, "stresslinux"}, {MBUSB_CAT_DIAGNOSTICS, "burnin"},
  {MBUSB_CAT_DIAGNOSTICS, "aida"},
  /* Antivirus & rescue */
  {MBUSB_CAT_RESCUE, "rescue"}, {MBUSB_CAT_RESCUE, "sysresccd"},
  {MBUSB_CAT_RESCUE, "kaspersky"}, {MBUSB_CAT_RESCUE, "krd"},
  {MBUSB_CAT_RESCUE, "drweb"}, {MBUSB_CAT_RESCUE, "eset_"},
  {MBUSB_CAT_RESCUE, "eset-"}, {MBUSB_CAT_RESCUE, "eset "},
  {MBUSB_CAT_RESCUE, "avira"}, {MBUSB_CAT_RESCUE, "bitdefender"},
  {MBUSB_CAT_RESCUE, "sophos"}, {MBUSB_CAT_RESCUE, "avast"},
  {MBUSB_CAT_RESCUE, "clonezilla"}, {MBUSB_CAT_RESCUE, "gparted"},
  {MBUSB_CAT_RESCUE, "boot-repair"}, {MBUSB_CAT_RESCUE, "supergrub"},
  {MBUSB_CAT_RESCUE, "super_grub"}, {MBUSB_CAT_RESCUE, "testdisk"},
  {MBUSB_CAT_RESCUE, "trinity"}, {MBUSB_CAT_RESCUE, "ophcrack"},
  {MBUSB_CAT_RESCUE, "partedmagic"}, {MBUSB_CAT_RESCUE, "pmagic"},
  {MBUSB_CAT_RESCUE, "macrium"}, {MBUSB_CAT_RESCUE, "acronis"},
  {MBUSB_CAT_RESCUE, "aomei"}, {MBUSB_CAT_RESCUE, "paragon"},
  {MBUSB_CAT_RESCUE, "veeam"},
  /* Windows (installation media) */
  {MBUSB_CAT_WINDOWS, "windows"}, {MBUSB_CAT_WINDOWS, "win10"},
  {MBUSB_CAT_WINDOWS, "win11"}, {MBUSB_CAT_WINDOWS, "win7"},
  {MBUSB_CAT_WINDOWS, "win8"}, {MBUSB_CAT_WINDOWS, "winserver"},
  {MBUSB_CAT_WINDOWS, "win_server"}, {MBUSB_CAT_WINDOWS, "_server_20"},
  {MBUSB_CAT_WINDOWS, "x64fre"}, {MBUSB_CAT_WINDOWS, "x86fre"},
  {MBUSB_CAT_WINDOWS, "amd64fre"}, {MBUSB_CAT_WINDOWS, "consumer_editions"},
  {MBUSB_CAT_WINDOWS, "business_editions"}, {MBUSB_CAT_WINDOWS, "_ltsc"},
  /* Linux */
  {MBUSB_CAT_LINUX, "linux"}, {MBUSB_CAT_LINUX, "ubuntu"},
  {MBUSB_CAT_LINUX, "debian"}, {MBUSB_CAT_LINUX, "mint"},
  {MBUSB_CAT_LINUX, "rocky"}, {MBUSB_CAT_LINUX, "alma"},
  {MBUSB_CAT_LINUX, "centos"}, {MBUSB_CAT_LINUX, "fedora"},
  {MBUSB_CAT_LINUX, "archlinux"}, {MBUSB_CAT_LINUX, "manjaro"},
  {MBUSB_CAT_LINUX, "kali"}, {MBUSB_CAT_LINUX, "opensuse"},
  {MBUSB_CAT_LINUX, "sles"}, {MBUSB_CAT_LINUX, "rhel"},
  {MBUSB_CAT_LINUX, "oraclelinux"}, {MBUSB_CAT_LINUX, "astra"},
  {MBUSB_CAT_LINUX, "redos"}, {MBUSB_CAT_LINUX, "red-os"},
  {MBUSB_CAT_LINUX, "alt-workstation"}, {MBUSB_CAT_LINUX, "alt-server"},
  {MBUSB_CAT_LINUX, "alt-education"}, {MBUSB_CAT_LINUX, "alt-kworkstation"},
  {MBUSB_CAT_LINUX, "elementary"}, {MBUSB_CAT_LINUX, "pop-os"},
  {MBUSB_CAT_LINUX, "pop_os"}, {MBUSB_CAT_LINUX, "zorin"},
  {MBUSB_CAT_LINUX, "gentoo"}, {MBUSB_CAT_LINUX, "slackware"},
  {MBUSB_CAT_LINUX, "nixos"}, {MBUSB_CAT_LINUX, "endeavouros"},
  {MBUSB_CAT_LINUX, "tails-"}, {MBUSB_CAT_LINUX, "parrot"},
  {MBUSB_CAT_LINUX, "deepin"}, {MBUSB_CAT_LINUX, "garuda"},
  {MBUSB_CAT_LINUX, "nobara"}, {MBUSB_CAT_LINUX, "cachyos"},
  {MBUSB_CAT_LINUX, "rosa"}, {MBUSB_CAT_LINUX, "calculate"},
  {MBUSB_CAT_LINUX, "mx-"}, {MBUSB_CAT_LINUX, "void-live"},
  {MBUSB_CAT_LINUX, "kubuntu"}, {MBUSB_CAT_LINUX, "xubuntu"},
};

enum mbusb_category
mbusb_category_from_id (const char *id)
{
  int i;

  if (!id)
    return MBUSB_CAT_COUNT;
  for (i = 0; i < MBUSB_CAT_COUNT; i++)
    if (grub_strcasecmp (id, cats[i].id) == 0)
      return i;
  return MBUSB_CAT_COUNT;
}

const char *
mbusb_category_id (enum mbusb_category c)
{
  return c < MBUSB_CAT_COUNT ? cats[c].id : "other";
}

const char *
mbusb_category_label (enum mbusb_category c, int ru)
{
  if (c >= MBUSB_CAT_COUNT)
    c = MBUSB_CAT_OTHER;
  return ru ? cats[c].label_ru : cats[c].label_en;
}

static enum mbusb_category
folder_category (const char *folder)
{
  int i, j;

  for (i = 0; i < MBUSB_CAT_COUNT; i++)
    {
      if (mbusb_streq_fold (folder, cats[i].id)
	  || mbusb_streq_fold (folder, cats[i].label_ru)
	  || mbusb_streq_fold (folder, cats[i].label_en))
	return i;
      for (j = 0; cats[i].folder_alias[j]; j++)
	if (mbusb_streq_fold (folder, cats[i].folder_alias[j]))
	  return i;
    }
  return MBUSB_CAT_COUNT;
}

enum mbusb_category
mbusb_category_guess (const char *path)
{
  const char *base = grub_strrchr (path, '/');
  char *low, *p;
  grub_size_t i;

  base = base ? base + 1 : path;
  low = grub_strdup (base);
  if (!low)
    return MBUSB_CAT_OTHER;
  for (p = low; *p; p++)
    *p = grub_tolower (*p);
  for (i = 0; i < ARRAY_SIZE (rules); i++)
    if (grub_strstr (low, rules[i].kw))
      {
	grub_free (low);
	return rules[i].cat;
      }
  grub_free (low);

  /* Parent folders, nearest first. */
  {
    char *dirs = grub_strndup (path, base - path);
    enum mbusb_category c = MBUSB_CAT_COUNT;

    if (!dirs)
      return MBUSB_CAT_OTHER;
    while (c == MBUSB_CAT_COUNT)
      {
	char *slash;
	grub_size_t n = grub_strlen (dirs);
	if (n && dirs[n - 1] == '/')
	  dirs[--n] = '\0';
	if (!n)
	  break;
	slash = grub_strrchr (dirs, '/');
	c = folder_category (slash ? slash + 1 : dirs);
	if (!slash)
	  break;
	*slash = '\0';
      }
    grub_free (dirs);
    return c == MBUSB_CAT_COUNT ? MBUSB_CAT_OTHER : c;
  }
}
