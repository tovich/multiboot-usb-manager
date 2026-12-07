/* mbusb-init - MultiBoot USB Manager: ISO file as a block device (method M3).
 *
 * GRUB adds this program to the initramfs of the booted ISO as /mbusb/init
 * together with /mbusb/map.conf (written by the mbusb_extents command) and
 * starts the kernel with rdinit=/mbusb/init. The program:
 *
 *   1. mounts /proc, /sys and /dev (devtmpfs);
 *   2. loads USB and device-mapper drivers with the modprobe of the
 *      initramfs (kernel modules always come from the ISO itself);
 *   3. waits for the partition whose file system serial number is in
 *      map.conf (USB drives appear a few seconds after boot);
 *   4. creates the read-only device-mapper device /dev/mapper/mbusb-iso
 *      ("linear" targets over the extents of the ISO file), i.e. the ISO
 *      becomes a CD-like block device with iso9660 on it;
 *   5. unmounts what it mounted and executes the original /init.
 *
 * mbusb-init --loop=DIR  (used by boot/linux/debian-installer-init)
 *   Steps 1-3 as above, then, instead of device-mapper (the Debian
 *   installer's initrd has no dm-mod), attaches the ISO with a read-only
 *   loop device over the partition (offset = the start of the only extent,
 *   size limit = the ISO size) and mounts it as iso9660 on DIR. Only an
 *   ISO in ONE extent can be attached this way; the caller must have loaded
 *   the loop and isofs modules. Exits 0 on success, 1 on failure; does not
 *   execute /init.
 *
 * mbusb-init --loop-node=FILE  (used by boot/linux/proxmox-init)
 *   The same loop device, not mounted: FILE becomes a block device node of
 *   it (the Proxmox installer mounts the ISO from such a path itself).
 *
 * The distribution then finds its installation/live medium on that device
 * with its own, unchanged logic (label, UUID or a scan of all devices).
 * On any error the reason is printed and the original /init still runs, so
 * the system shows its own "medium not found" message instead of hanging.
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <linux/dm-ioctl.h>
#include <linux/loop.h>

#define MAP_FILE "/mbusb/map.conf"
#define DM_NAME "mbusb-iso"
#define MAX_EXT 8192

struct ext { unsigned long long start, len; };

static char fs_type[16];
/* Minor of our dm device: 0 (dm-0) unless the kernel already had one. The
   anaconda profile names it "hd:dm-0" (see 34-anaconda.cfg). */
static int dm_minor = -1;
static unsigned long long fs_serial, iso_size;
static struct ext ext[MAX_EXT];
static int n_ext;
static int wait_secs = 45;
static const char *loop_dir;	/* --loop=DIR */
static const char *loop_node;	/* --loop-node=FILE */

static void
say (const char *fmt, ...)
{
  char buf[512];
  va_list ap;
  int fd, n;

  va_start (ap, fmt);
  n = vsnprintf (buf, sizeof (buf) - 1, fmt, ap);
  va_end (ap);
  if (n < 0)
    return;
  if (n > (int) sizeof (buf) - 2)
    n = sizeof (buf) - 2;
  buf[n++] = '\n';
  fd = open ("/dev/console", O_WRONLY | O_NOCTTY);
  if (fd < 0)
    fd = 2;
  if (write (fd, "MBUSB: ", 7) < 0 || write (fd, buf, n) < 0)
    { /* nothing to do */ }
  if (fd != 2)
    close (fd);
}

static int
read_map (void)
{
  FILE *f = fopen (MAP_FILE, "r");
  char line[256];
  unsigned long long a, b;
  int expect = -1;

  if (!f)
    {
      say ("%s is missing", MAP_FILE);
      return -1;
    }
  while (fgets (line, sizeof (line), f))
    {
      if (line[0] == '#' || line[0] == '\n')
	continue;
      if (sscanf (line, "fs=%15s", fs_type) == 1)
	continue;
      if (sscanf (line, "serial=%llx", &fs_serial) == 1)
	continue;
      if (sscanf (line, "size=%llu", &iso_size) == 1)
	continue;
      if (sscanf (line, "extents=%d", &expect) == 1)
	continue;
      if (sscanf (line, "wait=%d", &wait_secs) == 1)
	continue;
      if (sscanf (line, "%llu %llu", &a, &b) == 2)
	{
	  if (n_ext == MAX_EXT || b == 0)
	    {
	      fclose (f);
	      say ("bad extent list in %s", MAP_FILE);
	      return -1;
	    }
	  ext[n_ext].start = a;
	  ext[n_ext].len = b;
	  n_ext++;
	}
    }
  fclose (f);
  if ((strcmp (fs_type, "exfat") && strcmp (fs_type, "ntfs"))
      || n_ext == 0 || n_ext != expect)
    {
      say ("unusable %s (fs=%s, %d of %d extents)", MAP_FILE, fs_type, n_ext,
	   expect);
      return -1;
    }
  return 0;
}

static void
run (const char *const argv[])
{
  pid_t pid = fork ();
  int st;

  if (pid == 0)
    {
      int fd = open ("/dev/null", O_RDWR);
      if (fd >= 0)
	{
	  dup2 (fd, 1);
	  dup2 (fd, 2);
	}
      execv (argv[0], (char *const *) argv);
      _exit (127);
    }
  if (pid > 0)
    waitpid (pid, &st, 0);
}

static void
load_modules (void)
{
  static const char *const tools[] = {
    "/usr/sbin/modprobe", "/sbin/modprobe", "/usr/bin/modprobe", "/bin/modprobe"
  };
  static const char *const mods[] = {
    "dm_mod", "xhci_pci", "xhci_hcd", "ehci_pci", "ehci_hcd", "ohci_pci",
    "uhci_hcd", "usb_storage", "uas", "sd_mod"
  };
  const char *tool = NULL;
  size_t i;

  for (i = 0; i < sizeof (tools) / sizeof (tools[0]); i++)
    if (access (tools[i], X_OK) == 0)
      {
	tool = tools[i];
	break;
      }
  if (!tool)
    {
      say ("no modprobe in the initramfs, using built-in drivers only");
      return;
    }
  for (i = 0; i < sizeof (mods) / sizeof (mods[0]); i++)
    {
      const char *argv[] = { tool, "-q", mods[i], NULL };
      run (argv);
    }
}

/* Serial number of the file system on DEV (exFAT or NTFS, as in
   map.conf), or -1 when DEV holds another file system. */
static int
probe_serial (const char *dev, unsigned long long *serial)
{
  unsigned char bs[512];
  int fd = open (dev, O_RDONLY | O_CLOEXEC);
  ssize_t n;
  int i, bytes, off;

  if (fd < 0)
    return -1;
  n = pread (fd, bs, sizeof (bs), 0);
  close (fd);
  if (n != (ssize_t) sizeof (bs))
    return -1;
  if (!strcmp (fs_type, "exfat") && !memcmp (bs + 3, "EXFAT   ", 8))
    off = 0x64, bytes = 4;
  else if (!strcmp (fs_type, "ntfs") && !memcmp (bs + 3, "NTFS    ", 8))
    off = 0x48, bytes = 8;
  else
    return -1;
  *serial = 0;
  for (i = bytes - 1; i >= 0; i--)
    *serial = (*serial << 8) | bs[off + i];
  return 0;
}

/* Find the partition; fills major/minor and its size in 512-byte sectors. */
static int
find_partition (unsigned *maj, unsigned *min, unsigned long long *sectors,
		char *name, size_t name_sz)
{
  DIR *d = opendir ("/sys/class/block");
  struct dirent *de;
  int found = 0;

  if (!d)
    return 0;
  while (!found && (de = readdir (d)))
    {
      char path[300], dev[300], buf[64];
      unsigned long long serial;
      FILE *f;

      if (de->d_name[0] == '.' || !strncmp (de->d_name, "dm-", 3)
	  || !strncmp (de->d_name, "loop", 4) || !strncmp (de->d_name, "ram", 3))
	continue;
      snprintf (dev, sizeof (dev), "/dev/%s", de->d_name);
      if (probe_serial (dev, &serial) || serial != fs_serial)
	continue;
      snprintf (path, sizeof (path), "/sys/class/block/%s/dev", de->d_name);
      f = fopen (path, "r");
      if (!f)
	continue;
      if (!fgets (buf, sizeof (buf), f) || sscanf (buf, "%u:%u", maj, min) != 2)
	{
	  fclose (f);
	  continue;
	}
      fclose (f);
      snprintf (path, sizeof (path), "/sys/class/block/%s/size", de->d_name);
      f = fopen (path, "r");
      if (!f)
	continue;
      if (fgets (buf, sizeof (buf), f) && sscanf (buf, "%llu", sectors) == 1)
	{
	  snprintf (name, name_sz, "%s", de->d_name);
	  found = 1;
	}
      fclose (f);
    }
  closedir (d);
  return found;
}

/* Diagnostics: what the kernel sees. */
static void
list_partitions (void)
{
  DIR *d = opendir ("/sys/class/block");
  struct dirent *de;
  int n = 0;

  if (!d)
    {
      say ("/sys/class/block: %s", strerror (errno));
      return;
    }
  while ((de = readdir (d)))
    {
      char dev[300];
      unsigned char bs[16];
      int fd;
      ssize_t r = -1;

      if (de->d_name[0] == '.')
	continue;
      snprintf (dev, sizeof (dev), "/dev/%s", de->d_name);
      fd = open (dev, O_RDONLY | O_CLOEXEC);
      if (fd >= 0)
	{
	  r = pread (fd, bs, sizeof (bs), 0);
	  close (fd);
	}
      if (r == (ssize_t) sizeof (bs))
	say ("  %s: \"%.8s\"", de->d_name, (char *) bs + 3);
      else
	say ("  %s: %s", de->d_name, fd < 0 ? strerror (errno) : "read error");
      n++;
    }
  closedir (d);
  if (!n)
    say ("  no block devices");
}

static void
dm_init (struct dm_ioctl *io, size_t size, const char *name)
{
  memset (io, 0, size);
  io->version[0] = DM_VERSION_MAJOR;
  io->version[1] = 0;
  io->version[2] = 0;
  io->data_size = size;
  io->data_start = sizeof (struct dm_ioctl);
  snprintf (io->name, sizeof (io->name), "%s", name);
}

static int
dm_create (unsigned maj, unsigned min)
{
  size_t per = sizeof (struct dm_target_spec) + 48;
  size_t size = sizeof (struct dm_ioctl) + (size_t) n_ext * per;
  struct dm_ioctl *io;
  char *p;
  unsigned long long pos = 0;
  int fd, i, rc = -1;

  fd = open ("/dev/mapper/control", O_RDWR | O_CLOEXEC);
  if (fd < 0)
    {
      mkdir ("/dev/mapper", 0755);
      /* device-mapper control is misc 10:236 */
      mknod ("/dev/mapper/control", S_IFCHR | 0600, makedev (10, 236));
      fd = open ("/dev/mapper/control", O_RDWR | O_CLOEXEC);
    }
  if (fd < 0)
    {
      say ("device-mapper is not available in this kernel (%s)", strerror (errno));
      return -1;
    }
  io = calloc (1, size);
  if (!io)
    goto out;

  dm_init (io, sizeof (struct dm_ioctl), DM_NAME);
  io->flags = DM_READONLY_FLAG;
  if (ioctl (fd, DM_DEV_CREATE, io) < 0)
    {
      say ("DM_DEV_CREATE: %s", strerror (errno));
      goto out;
    }

  dm_init (io, size, DM_NAME);
  io->flags = DM_READONLY_FLAG;
  io->target_count = n_ext;
  p = (char *) io + sizeof (struct dm_ioctl);
  for (i = 0; i < n_ext; i++)
    {
      struct dm_target_spec *t = (struct dm_target_spec *) p;
      char *params = p + sizeof (struct dm_target_spec);
      memset (t, 0, per);
      t->sector_start = pos;
      t->length = ext[i].len;
      snprintf (t->target_type, sizeof (t->target_type), "linear");
      snprintf (params, 48, "%u:%u %llu", maj, min, ext[i].start);
      t->next = per;
      pos += ext[i].len;
      p += per;
    }
  if (ioctl (fd, DM_TABLE_LOAD, io) < 0)
    {
      say ("DM_TABLE_LOAD: %s", strerror (errno));
      goto remove;
    }
  dm_init (io, sizeof (struct dm_ioctl), DM_NAME);
  if (ioctl (fd, DM_DEV_SUSPEND, io) < 0)	/* no SUSPEND flag = resume */
    {
      say ("DM_DEV_SUSPEND (resume): %s", strerror (errno));
      goto remove;
    }
  /* The node stays in devtmpfs (one instance per system) after the
     original /init mounts /dev again, so "live-media=/dev/mapper/mbusb-iso"
     works even before udev runs. */
  dm_init (io, sizeof (struct dm_ioctl), DM_NAME);
  if (ioctl (fd, DM_DEV_STATUS, io) == 0)
    {
      dm_minor = (int) minor (io->dev);
      mkdir ("/dev/mapper", 0755);
      unlink ("/dev/mapper/" DM_NAME);
      if (mknod ("/dev/mapper/" DM_NAME, S_IFBLK | 0400,
		 makedev (major (io->dev), minor (io->dev))) < 0)
	say ("mknod /dev/mapper/%s: %s", DM_NAME, strerror (errno));
    }
  rc = 0;
  goto out;

 remove:
  dm_init (io, sizeof (struct dm_ioctl), DM_NAME);
  ioctl (fd, DM_DEV_REMOVE, io);
 out:
  free (io);
  close (fd);
  return rc;
}

/* Loop device over the partition: /dev/loopN with the ISO (one extent).
   Returns the open, configured loop device or -1. */
static int
loop_create (const char *part, char *loopdev, size_t loopdev_sz)
{
  struct loop_info64 info;
  int ctl, nr, lfd = -1, pfd;

  pfd = open (part, O_RDONLY | O_CLOEXEC);
  if (pfd < 0)
    {
      say ("%s: %s", part, strerror (errno));
      return -1;
    }
  ctl = open ("/dev/loop-control", O_RDWR | O_CLOEXEC);
  if (ctl < 0)
    {
      /* loop-control is misc 10:237 */
      mknod ("/dev/loop-control", S_IFCHR | 0600, makedev (10, 237));
      ctl = open ("/dev/loop-control", O_RDWR | O_CLOEXEC);
    }
  if (ctl < 0)
    {
      say ("loop devices are not available (%s)", strerror (errno));
      close (pfd);
      return -1;
    }
  nr = ioctl (ctl, LOOP_CTL_GET_FREE);
  close (ctl);
  if (nr < 0)
    {
      say ("LOOP_CTL_GET_FREE: %s", strerror (errno));
      close (pfd);
      return -1;
    }
  snprintf (loopdev, loopdev_sz, "/dev/loop%d", nr);
  lfd = open (loopdev, O_RDONLY | O_CLOEXEC);
  if (lfd < 0)
    {
      mknod (loopdev, S_IFBLK | 0600, makedev (7, nr));
      lfd = open (loopdev, O_RDONLY | O_CLOEXEC);
    }
  if (lfd < 0)
    {
      say ("%s: %s", loopdev, strerror (errno));
      close (pfd);
      return -1;
    }
  if (ioctl (lfd, LOOP_SET_FD, pfd) < 0)
    {
      say ("LOOP_SET_FD: %s", strerror (errno));
      close (pfd);
      close (lfd);
      return -1;
    }
  close (pfd);
  memset (&info, 0, sizeof (info));
  info.lo_offset = ext[0].start * 512ULL;
  info.lo_sizelimit = iso_size;
  info.lo_flags = LO_FLAGS_READ_ONLY;
  snprintf ((char *) info.lo_file_name, sizeof (info.lo_file_name), "mbusb-iso");
  if (ioctl (lfd, LOOP_SET_STATUS64, &info) < 0)
    {
      say ("LOOP_SET_STATUS64: %s", strerror (errno));
      ioctl (lfd, LOOP_CLR_FD, 0);
      close (lfd);
      return -1;
    }
  return lfd;
}

static int
iso_signature (int fd)
{
  unsigned char vd[8];
  return (pread (fd, vd, sizeof (vd), 32768) == (ssize_t) sizeof (vd)
	  && memcmp (vd + 1, "CD001", 5) == 0) ? 0 : -1;
}

static int
setup_loop (const char *part_name)
{
  char part[300], loopdev[64];
  int lfd;

  if (n_ext != 1)
    {
      say ("the image is in %d pieces; a loop device needs one piece", n_ext);
      return -1;
    }
  snprintf (part, sizeof (part), "/dev/%s", part_name);
  lfd = loop_create (part, loopdev, sizeof (loopdev));
  if (lfd < 0)
    return -1;
  if (iso_signature (lfd))
    {
      say ("%s does not contain an ISO 9660 image", loopdev);
      ioctl (lfd, LOOP_CLR_FD, 0);
      close (lfd);
      return -1;
    }
  if (loop_node)
    {
      struct stat st;
      if (fstat (lfd, &st) < 0
	  || (unlink (loop_node), mknod (loop_node, S_IFBLK | 0400, st.st_rdev)) < 0)
	{
	  say ("%s: %s", loop_node, strerror (errno));
	  ioctl (lfd, LOOP_CLR_FD, 0);
	  close (lfd);
	  return -1;
	}
      close (lfd);
      say ("the image is available as %s = %s (offset %llu on %s)", loop_node,
	   loopdev, ext[0].start * 512ULL, part_name);
      return 0;
    }
  mkdir (loop_dir, 0755);
  if (mount (loopdev, loop_dir, "iso9660", MS_RDONLY, NULL) < 0)
    {
      say ("mount %s on %s: %s", loopdev, loop_dir, strerror (errno));
      ioctl (lfd, LOOP_CLR_FD, 0);
      close (lfd);
      return -1;
    }
  /* The mount holds the loop device; our descriptor is no longer needed. */
  close (lfd);
  say ("the image is mounted on %s from %s (offset %llu on %s)", loop_dir,
       loopdev, ext[0].start * 512ULL, part_name);
  return 0;
}

/* Check the result: an ISO 9660 volume descriptor at 32 KiB. */
static int
verify_iso (void)
{
  unsigned char vd[8];
  int fd = open ("/dev/mapper/" DM_NAME, O_RDONLY | O_CLOEXEC);
  ssize_t n;

  if (fd < 0)
    {
      char path[64];
      struct stat st;
      /* devtmpfs names the node dm-N; /dev/mapper/NAME is made by udev. */
      for (int i = 0; i < 64 && fd < 0; i++)
	{
	  snprintf (path, sizeof (path), "/sys/block/dm-%d/dm/name", i);
	  FILE *f = fopen (path, "r");
	  char nm[128] = "";
	  if (!f)
	    continue;
	  if (fgets (nm, sizeof (nm), f))
	    nm[strcspn (nm, "\n")] = 0;
	  fclose (f);
	  if (strcmp (nm, DM_NAME) == 0)
	    {
	      snprintf (path, sizeof (path), "/dev/dm-%d", i);
	      if (stat (path, &st) == 0)
		fd = open (path, O_RDONLY | O_CLOEXEC);
	    }
	}
    }
  if (fd < 0)
    return -1;
  n = pread (fd, vd, sizeof (vd), 32768);
  close (fd);
  return (n == (ssize_t) sizeof (vd) && memcmp (vd + 1, "CD001", 5) == 0) ? 0 : -1;
}

static int
setup (void)
{
  unsigned maj = 0, min = 0;
  unsigned long long part_sectors = 0, need = 0;
  char name[256] = "";
  struct timespec ts = { 0, 250 * 1000 * 1000 };
  int i, tries;

  if (read_map ())
    return -1;
  for (i = 0; i < n_ext; i++)
    if (ext[i].start + ext[i].len > need)
      need = ext[i].start + ext[i].len;

  load_modules ();
  say ("looking for the %s partition %llx (up to %d s)", fs_type, fs_serial,
       wait_secs);
  for (tries = 0; tries < wait_secs * 4; tries++)
    {
      if (find_partition (&maj, &min, &part_sectors, name, sizeof (name)))
	break;
      nanosleep (&ts, NULL);
    }
  if (!name[0])
    {
      list_partitions ();
      say ("the partition was not found: the USB drive or its controller "
	   "is not supported by the kernel of this image");
      return -1;
    }
  if (need > part_sectors)
    {
      say ("the extent list does not fit into %s", name);
      return -1;
    }
  if (loop_dir || loop_node)
    return setup_loop (name);
  if (dm_create (maj, min))
    return -1;
  if (verify_iso ())
    {
      say ("/dev/mapper/%s does not contain an ISO 9660 image", DM_NAME);
      return -1;
    }
  say ("the image is available as /dev/mapper/%s = /dev/dm-%d (%d extent(s) on %s)",
       DM_NAME, dm_minor, n_ext, name);
  if (dm_minor != 0)
    say ("warning: not dm-0; installers given \"hd:dm-0\" will not find it");
  return 0;
}

int
main (int argc, char **argv)
{
  int m_proc, m_sys, m_dev, rc;

  if (argc == 2 && !strncmp (argv[1], "--loop=", 7) && argv[1][7] == '/')
    loop_dir = argv[1] + 7;
  else if (argc == 2 && !strncmp (argv[1], "--loop-node=", 12) && argv[1][12] == '/')
    loop_node = argv[1] + 12;
  /* initramfs-tools images do not contain these directories: their /init
     creates them. */
  mkdir ("/proc", 0755);
  mkdir ("/sys", 0755);
  mkdir ("/dev", 0755);
  m_proc = mount ("proc", "/proc", "proc", 0, NULL) == 0;
  m_sys = mount ("sysfs", "/sys", "sysfs", 0, NULL) == 0;
  m_dev = mount ("devtmpfs", "/dev", "devtmpfs", 0, "mode=0755") == 0;

  rc = setup ();
  if (rc && !loop_dir && !loop_node)
    {
      say ("the image could not be attached; the system will report a "
	   "missing medium. See docs/BOOT-METHODS.md (M3).");
      sleep (5);
    }
  if (loop_dir || loop_node)
    {
      /* Called from a script that mounted /proc, /sys and /dev itself (then
	 the mounts above failed with EBUSY and nothing is unmounted here). */
      if (m_dev)
	umount2 ("/dev", MNT_DETACH);
      if (m_sys)
	umount ("/sys");
      if (m_proc)
	umount ("/proc");
      return rc ? 1 : 0;
    }

  /* The original /init mounts these itself. */
  if (m_dev)
    umount2 ("/dev", MNT_DETACH);
  if (m_sys)
    umount ("/sys");
  if (m_proc)
    umount ("/proc");

  argv[0] = (char *) "/init";
  execv ("/init", argv);
  /* /init missing: the kernel would panic anyway; show why. */
  m_proc = errno;
  mount ("devtmpfs", "/dev", "devtmpfs", 0, NULL);
  say ("cannot execute /init: %s", strerror (m_proc));
  for (;;)
    pause ();
}
