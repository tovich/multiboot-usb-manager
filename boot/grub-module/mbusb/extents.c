/* extents.c - where a file lies on its partition (for the M3 boot method).
 *
 * mbusb_extents DEVICE PATH
 *   Reads the file system of DEVICE itself (only metadata: boot sector,
 *   directories, FAT) and finds the physical sectors of PATH without reading
 *   the file data. The result is written to (proc)/mbusb_map.conf:
 *
 *     # mbusb map v1
 *     fs=exfat                  or ntfs
 *     serial=1234abcd           volume serial number, lower-case hex
 *                               (exFAT: 32 bits, NTFS: 64 bits)
 *     size=3303444480           file size in bytes
 *     extents=2
 *     2048 4096                 start and length in 512-byte sectors,
 *     10240 6447000             relative to the start of the partition
 *
 *   and sets $mbusb_map_status (ok, unsupported_fs, not_found, is_dir,
 *   incomplete, too_fragmented, io_error) and $mbusb_map_extents.
 *
 * Supported: exFAT and NTFS (not compressed, encrypted or sparse files).
 * Other file systems give unsupported_fs.
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/disk.h>
#include <grub/env.h>
#include <grub/err.h>
#include <grub/misc.h>
#include <grub/mm.h>
#include <grub/charset.h>
#include "mbusb.h"

#define MAX_EXTENTS 8192
#define FAT_CACHE_BYTES 4096

struct extent
{
  grub_uint64_t start;		/* 512-byte sectors from partition start */
  grub_uint64_t len;
};

struct exfat
{
  grub_disk_t disk;
  unsigned sec_shift;		/* log2 bytes per sector */
  unsigned clus_shift;		/* log2 sectors per cluster */
  grub_uint32_t fat_off;	/* in fs sectors */
  grub_uint32_t heap_off;	/* in fs sectors */
  grub_uint32_t clusters;
  grub_uint32_t root;
  grub_uint32_t serial;
  /* one cached block of the FAT */
  grub_uint64_t fat_block;
  int fat_valid;
  grub_uint32_t fat_buf[FAT_CACHE_BYTES / 4];
};

enum map_status
{
  MAP_OK, MAP_UNSUPPORTED, MAP_NOT_FOUND, MAP_IS_DIR, MAP_INCOMPLETE,
  MAP_TOO_FRAGMENTED, MAP_IO_ERROR
};

static const char *const status_names[] = {
  "ok", "unsupported_fs", "not_found", "is_dir", "incomplete",
  "too_fragmented", "io_error"
};

static struct mbusb_buf *map_out;

void
mbusb_extents_set_output (struct mbusb_buf *b)
{
  map_out = b;
}

/* Byte offset in the partition -> grub_disk_read (512-byte sector units). */
static grub_err_t
part_read (grub_disk_t disk, grub_uint64_t byte, grub_size_t len, void *buf)
{
  return grub_disk_read (disk, byte >> GRUB_DISK_SECTOR_BITS,
			 byte & (GRUB_DISK_SECTOR_SIZE - 1), len, buf);
}

static grub_uint64_t
clus_byte (struct exfat *fs, grub_uint32_t c)
{
  return ((grub_uint64_t) fs->heap_off << fs->sec_shift)
    + ((grub_uint64_t) (c - 2) << (fs->sec_shift + fs->clus_shift));
}

/* FAT entry of cluster C; 0 on read error (0 is never a valid next). */
static grub_uint32_t
fat_next (struct exfat *fs, grub_uint32_t c)
{
  grub_uint64_t byte = ((grub_uint64_t) fs->fat_off << fs->sec_shift)
    + (grub_uint64_t) c * 4;
  grub_uint64_t block = byte / FAT_CACHE_BYTES;

  if (!fs->fat_valid || fs->fat_block != block)
    {
      if (part_read (fs->disk, block * FAT_CACHE_BYTES, FAT_CACHE_BYTES,
		     fs->fat_buf))
	{
	  grub_errno = GRUB_ERR_NONE;
	  return 0;
	}
      fs->fat_block = block;
      fs->fat_valid = 1;
    }
  return grub_le_to_cpu32 (fs->fat_buf[(byte % FAT_CACHE_BYTES) / 4]);
}

static int
clus_valid (struct exfat *fs, grub_uint32_t c)
{
  return c >= 2 && c - 2 < fs->clusters;
}

/* A chain of clusters as a list of extents in bytes. */
struct chain
{
  struct extent *e;		/* here: byte offsets and byte lengths */
  grub_size_t n, cap;
};

static enum map_status
chain_add (struct chain *ch, grub_uint64_t start, grub_uint64_t len)
{
  if (ch->n && ch->e[ch->n - 1].start + ch->e[ch->n - 1].len == start)
    {
      ch->e[ch->n - 1].len += len;
      return MAP_OK;
    }
  if (ch->n == MAX_EXTENTS)
    return MAP_TOO_FRAGMENTED;
  if (ch->n == ch->cap)
    {
      grub_size_t nc = ch->cap ? ch->cap * 2 : 16;
      struct extent *ne = grub_realloc (ch->e, nc * sizeof (*ne));
      if (!ne)
	return MAP_IO_ERROR;
      ch->e = ne;
      ch->cap = nc;
    }
  ch->e[ch->n].start = start;
  ch->e[ch->n].len = len;
  ch->n++;
  return MAP_OK;
}

/* Extents covering BYTES bytes of data that starts at cluster FIRST.
   NOFATCHAIN: the clusters are consecutive (exFAT stream flag). */
static enum map_status
chain_build (struct exfat *fs, grub_uint32_t first, int nofatchain,
	     grub_uint64_t bytes, struct chain *ch)
{
  grub_uint64_t csize = (grub_uint64_t) 1 << (fs->sec_shift + fs->clus_shift);
  grub_uint64_t nclus = (bytes + csize - 1) >> (fs->sec_shift + fs->clus_shift);
  grub_uint32_t c = first;
  grub_uint64_t i;

  if (bytes == 0)
    return MAP_OK;
  if (!clus_valid (fs, first))
    return MAP_IO_ERROR;
  if (nofatchain)
    {
      if ((grub_uint64_t) first - 2 + nclus > fs->clusters)
	return MAP_IO_ERROR;
      return chain_add (ch, clus_byte (fs, first), nclus * csize);
    }
  for (i = 0; i < nclus; i++)
    {
      enum map_status st;

      if (!clus_valid (fs, c))
	return MAP_IO_ERROR;
      st = chain_add (ch, clus_byte (fs, c), csize);
      if (st != MAP_OK)
	return st;
      if (i + 1 < nclus)
	c = fat_next (fs, c);
    }
  return MAP_OK;
}

/* Directory chain of unknown length (root): follow the FAT to the end. */
static enum map_status
chain_build_all (struct exfat *fs, grub_uint32_t first, struct chain *ch)
{
  grub_uint64_t csize = (grub_uint64_t) 1 << (fs->sec_shift + fs->clus_shift);
  grub_uint32_t c = first;
  grub_uint32_t guard = 0;

  while (clus_valid (fs, c))
    {
      enum map_status st = chain_add (ch, clus_byte (fs, c), csize);
      if (st != MAP_OK)
	return st;
      if (++guard > fs->clusters)
	return MAP_IO_ERROR;	/* loop in the FAT */
      c = fat_next (fs, c);
    }
  return (c == 0xffffffff) ? MAP_OK : MAP_IO_ERROR;
}

struct dirent_info
{
  int is_dir;
  int nofatchain;
  grub_uint32_t first;
  grub_uint64_t size;
  grub_uint64_t valid;
};

/* Look up NAME (UTF-8, case-insensitive) in the directory DIR. */
static enum map_status
dir_lookup (struct exfat *fs, struct chain *dir, const char *name,
	    struct dirent_info *out)
{
  grub_uint8_t ent[32];
  grub_uint16_t uname[255];
  grub_uint8_t uname8[255 * GRUB_MAX_UTF8_PER_UTF16 + 1];
  grub_size_t ei;
  int in_set = 0, secondaries = 0, name_len = 0, got = 0;
  struct dirent_info cur;

  grub_memset (&cur, 0, sizeof (cur));
  for (ei = 0; ei < dir->n; ei++)
    {
      grub_uint64_t off;
      for (off = 0; off < dir->e[ei].len; off += 32)
	{
	  grub_uint8_t type;

	  if (part_read (fs->disk, dir->e[ei].start + off, 32, ent))
	    {
	      grub_errno = GRUB_ERR_NONE;
	      return MAP_IO_ERROR;
	    }
	  type = ent[0];
	  if (type == 0x00)
	    return MAP_NOT_FOUND;	/* end of directory */
	  if (type == 0x85)
	    {
	      in_set = 1;
	      secondaries = ent[1];
	      name_len = 0;
	      got = 0;
	      grub_memset (&cur, 0, sizeof (cur));
	      cur.is_dir = (grub_get_unaligned16 (ent + 4) & 0x10) != 0;
	      continue;
	    }
	  if (!in_set || !(type & 0x80))
	    {
	      in_set = 0;
	      continue;
	    }
	  if (type == 0xc0)
	    {
	      cur.nofatchain = (ent[1] & 0x02) != 0;
	      name_len = ent[3];
	      cur.valid = grub_le_to_cpu64 (grub_get_unaligned64 (ent + 8));
	      cur.first = grub_le_to_cpu32 (grub_get_unaligned32 (ent + 20));
	      cur.size = grub_le_to_cpu64 (grub_get_unaligned64 (ent + 24));
	    }
	  else if (type == 0xc1)
	    {
	      int k;
	      for (k = 0; k < 15 && got < name_len; k++, got++)
		uname[got] = grub_le_to_cpu16 (grub_get_unaligned16 (ent + 2 + 2 * k));
	    }
	  if (--secondaries > 0)
	    continue;
	  in_set = 0;
	  if (name_len == 0 || got != name_len)
	    continue;
	  *grub_utf16_to_utf8 (uname8, uname, name_len) = '\0';
	  if (mbusb_streq_fold ((const char *) uname8, name))
	    {
	      *out = cur;
	      return MAP_OK;
	    }
	}
    }
  return MAP_NOT_FOUND;
}

static enum map_status
exfat_map (grub_disk_t disk, const grub_uint8_t *bs, const char *path,
	   struct chain *file, grub_uint64_t *size, grub_uint32_t *serial)
{
  struct exfat *fs;
  struct chain dir = { 0 };
  struct dirent_info de;
  enum map_status st;
  char *p, *pathcopy, *comp, *next;

  fs = grub_zalloc (sizeof (*fs));
  if (!fs)
    return MAP_IO_ERROR;
  fs->disk = disk;
  fs->sec_shift = bs[0x6c];
  fs->clus_shift = bs[0x6d];
  fs->fat_off = grub_le_to_cpu32 (grub_get_unaligned32 (bs + 0x50));
  fs->heap_off = grub_le_to_cpu32 (grub_get_unaligned32 (bs + 0x58));
  fs->clusters = grub_le_to_cpu32 (grub_get_unaligned32 (bs + 0x5c));
  fs->root = grub_le_to_cpu32 (grub_get_unaligned32 (bs + 0x60));
  fs->serial = grub_le_to_cpu32 (grub_get_unaligned32 (bs + 0x64));
  *serial = fs->serial;
  if (fs->sec_shift < 9 || fs->sec_shift > 12
      || fs->sec_shift + fs->clus_shift > 25)
    {
      grub_free (fs);
      return MAP_IO_ERROR;
    }

  st = chain_build_all (fs, fs->root, &dir);
  pathcopy = grub_strdup (path);
  if (!pathcopy)
    st = MAP_IO_ERROR;
  p = pathcopy;
  while (st == MAP_OK)
    {
      while (p && *p == '/')
	p++;
      if (!p || !*p)
	{
	  /* Path ends with '/' or is empty: it names a directory. */
	  st = MAP_IS_DIR;
	  break;
	}
      comp = p;
      next = grub_strchr (p, '/');
      if (next)
	*next++ = '\0';
      p = next;
      st = dir_lookup (fs, &dir, comp, &de);
      if (st != MAP_OK)
	break;
      dir.n = 0;
      while (p && *p == '/')
	p++;
      if (p && *p)
	{
	  if (!de.is_dir)
	    {
	      st = MAP_NOT_FOUND;
	      break;
	    }
	  st = chain_build (fs, de.first, de.nofatchain, de.size, &dir);
	  continue;
	}
      /* last component */
      if (de.is_dir)
	{
	  st = MAP_IS_DIR;
	  break;
	}
      if (de.valid < de.size)
	{
	  st = MAP_INCOMPLETE;
	  break;
	}
      *size = de.size;
      st = chain_build (fs, de.first, de.nofatchain, de.size, file);
      break;
    }
  grub_free (pathcopy);
  grub_free (dir.e);
  grub_free (fs);
  return st;
}

/* ------------------------------------------------------------------ NTFS */

#define NTFS_AT_ATTRIBUTE_LIST 0x20
#define NTFS_AT_FILE_NAME      0x30
#define NTFS_AT_DATA           0x80
#define NTFS_AT_INDEX_ROOT     0x90
#define NTFS_AT_INDEX_ALLOC    0xa0
#define NTFS_AT_BITMAP         0xb0
#define NTFS_AT_END            0xffffffff
#define NTFS_ROOT_RECORD       5
#define NTFS_MAX_REC           (64 * 1024)

struct ntfs
{
  grub_disk_t disk;
  grub_uint32_t clus;		/* bytes per cluster */
  grub_uint32_t rec_size;	/* bytes per MFT record */
  grub_uint32_t idx_size;	/* bytes per index record */
  struct chain mft;		/* byte extents of the $MFT data */
};

/* Read LEN bytes at OFF of data described by byte extents CH. */
static int
chain_read (grub_disk_t disk, struct chain *ch, grub_uint64_t off,
	    grub_size_t len, void *buf)
{
  grub_size_t i;
  grub_uint8_t *out = buf;

  for (i = 0; i < ch->n && len; i++)
    {
      grub_size_t n;
      if (off >= ch->e[i].len)
	{
	  off -= ch->e[i].len;
	  continue;
	}
      n = ch->e[i].len - off;
      if (n > len)
	n = len;
      if (part_read (disk, ch->e[i].start + off, n, out))
	{
	  grub_errno = GRUB_ERR_NONE;
	  return -1;
	}
      out += n;
      len -= n;
      off = 0;
    }
  return len ? -1 : 0;
}

/* Undo the "update sequence" protection of an MFT or INDX record. */
static int
ntfs_fixup (grub_uint8_t *rec, grub_uint32_t size, const char *magic)
{
  grub_uint16_t ofs, cnt, i;

  if (grub_memcmp (rec, magic, 4) != 0)
    return -1;
  ofs = grub_le_to_cpu16 (grub_get_unaligned16 (rec + 4));
  cnt = grub_le_to_cpu16 (grub_get_unaligned16 (rec + 6));
  if (cnt < 1 || (grub_uint32_t) (cnt - 1) * 512 != size
      || ofs + (grub_uint32_t) cnt * 2 > size)
    return -1;
  for (i = 1; i < cnt; i++)
    {
      grub_uint8_t *p = rec + (grub_uint32_t) i * 512 - 2;
      if (p[0] != rec[ofs] || p[1] != rec[ofs + 1])
	return -1;
      p[0] = rec[ofs + 2 * i];
      p[1] = rec[ofs + 2 * i + 1];
    }
  return 0;
}

static int
ntfs_read_record (struct ntfs *fs, grub_uint64_t n, grub_uint8_t *rec)
{
  if (chain_read (fs->disk, &fs->mft, n * fs->rec_size, fs->rec_size, rec))
    return -1;
  if (ntfs_fixup (rec, fs->rec_size, "FILE"))
    return -1;
  if (!(grub_le_to_cpu16 (grub_get_unaligned16 (rec + 0x16)) & 0x01))
    return -1;			/* record not in use */
  return 0;
}

/* Iterate attributes of a record: returns the next one of TYPE (any if 0)
   with an empty name (or named NAME, 4 ASCII chars max), or NULL. */
static grub_uint8_t *
ntfs_find_attr (grub_uint8_t *rec, grub_uint32_t rec_size, grub_uint32_t type,
		const char *name, grub_uint8_t *after)
{
  grub_uint32_t pos = after
    ? (grub_uint32_t) (after - rec) + grub_le_to_cpu32 (grub_get_unaligned32 (after + 4))
    : grub_le_to_cpu16 (grub_get_unaligned16 (rec + 0x14));

  while (pos + 16 <= rec_size)
    {
      grub_uint8_t *a = rec + pos;
      grub_uint32_t t = grub_le_to_cpu32 (grub_get_unaligned32 (a));
      grub_uint32_t len = grub_le_to_cpu32 (grub_get_unaligned32 (a + 4));
      grub_uint8_t nlen = a[9];
      grub_uint16_t noff = grub_le_to_cpu16 (grub_get_unaligned16 (a + 10));

      if (t == NTFS_AT_END || len < 16 || pos + len > rec_size)
	return NULL;
      if (t == type || type == 0)
	{
	  int ok;
	  if (!name)
	    ok = (nlen == 0);
	  else
	    {
	      grub_size_t k, l = grub_strlen (name);
	      ok = (nlen == l && noff + 2 * l <= len);
	      for (k = 0; ok && k < l; k++)
		ok = (a[noff + 2 * k] == (grub_uint8_t) name[k] && a[noff + 2 * k + 1] == 0);
	    }
	  if (ok)
	    return a;
	}
      pos += len;
    }
  return NULL;
}

/* Decode the run list of non-resident attribute A into byte extents.
   Holes (sparse runs) are refused: a sparse ISO cannot be mapped. */
static enum map_status
ntfs_runs (struct ntfs *fs, grub_uint8_t *a, grub_uint32_t alen, struct chain *ch)
{
  grub_uint16_t roff = grub_le_to_cpu16 (grub_get_unaligned16 (a + 0x20));
  grub_uint8_t *p = a + roff, *end = a + alen;
  grub_int64_t lcn = 0;

  if (roff >= alen)
    return MAP_IO_ERROR;
  while (p < end && *p)
    {
      unsigned ls = *p & 0x0f, os = *p >> 4, k;
      grub_uint64_t len = 0;
      grub_int64_t delta = 0;
      enum map_status st;

      if (ls == 0 || ls > 8 || os > 8 || p + 1 + ls + os > end)
	return MAP_IO_ERROR;
      for (k = 0; k < ls; k++)
	len |= (grub_uint64_t) p[1 + k] << (8 * k);
      if (os == 0)
	return MAP_INCOMPLETE;	/* sparse run */
      for (k = 0; k < os; k++)
	delta |= (grub_int64_t) ((grub_uint64_t) p[1 + ls + k] << (8 * k));
      if (p[ls + os] & 0x80)	/* sign-extend */
	delta |= -((grub_int64_t) 1 << (8 * os));
      lcn += delta;
      if (lcn < 0)
	return MAP_IO_ERROR;
      st = chain_add (ch, (grub_uint64_t) lcn * fs->clus, len * fs->clus);
      if (st != MAP_OK)
	return st;
      p += 1 + ls + os;
    }
  return MAP_OK;
}

/* The unnamed (or "$I30"-named for directories) attribute TYPE of record N,
   non-resident, possibly split over several records via $ATTRIBUTE_LIST.
   Fills CH with byte extents, *SIZE with the real size and *INIT with the
   initialized size. Resident values are copied to *RES (caller frees). */
static enum map_status
ntfs_attr (struct ntfs *fs, grub_uint64_t n, grub_uint32_t type,
	   const char *name, struct chain *ch, grub_uint64_t *size,
	   grub_uint64_t *init, grub_uint8_t **res, grub_uint32_t *res_len)
{
  grub_uint8_t *rec = grub_malloc (fs->rec_size);
  grub_uint8_t *rec2 = NULL, *list = NULL, *a;
  enum map_status st = MAP_OK;
  grub_uint32_t list_len = 0;

  if (!rec)
    return MAP_IO_ERROR;
  if (ntfs_read_record (fs, n, rec))
    {
      st = MAP_IO_ERROR;
      goto out;
    }
  if (res)
    *res = NULL;

  {
    grub_uint8_t *al = ntfs_find_attr (rec, fs->rec_size, NTFS_AT_ATTRIBUTE_LIST,
				       NULL, NULL);
    a = ntfs_find_attr (rec, fs->rec_size, type, name, NULL);
    if (!a && !al)
      {
	st = MAP_NOT_FOUND;
	goto out;
      }
    /* Resident attributes are never split; without a list nothing is. */
    if (a && (!a[8] || !al))
      al = NULL;
    else
      {
	a = al;
	goto split;
      }
  }
    {
      grub_uint32_t alen;
      alen = grub_le_to_cpu32 (grub_get_unaligned32 (a + 4));
      if (!a[8])
	{
	  /* resident */
	  grub_uint32_t vl = grub_le_to_cpu32 (grub_get_unaligned32 (a + 0x10));
	  grub_uint16_t vo = grub_le_to_cpu16 (grub_get_unaligned16 (a + 0x14));
	  if (!res || vo + vl > alen)
	    {
	      st = res ? MAP_IO_ERROR : MAP_INCOMPLETE;
	      goto out;
	    }
	  *res = grub_malloc (vl ? vl : 1);
	  if (!*res)
	    {
	      st = MAP_IO_ERROR;
	      goto out;
	    }
	  grub_memcpy (*res, a + vo, vl);
	  *res_len = vl;
	  *size = *init = vl;
	  goto out;
	}
      if (grub_le_to_cpu16 (grub_get_unaligned16 (a + 12)) & 0xc001)
	{
	  st = MAP_INCOMPLETE;	/* compressed, encrypted or sparse */
	  goto out;
	}
      *size = grub_le_to_cpu64 (grub_get_unaligned64 (a + 0x30));
      *init = grub_le_to_cpu64 (grub_get_unaligned64 (a + 0x38));
      st = ntfs_runs (fs, a, alen, ch);
      goto out;
    }

  /* $ATTRIBUTE_LIST: the attribute is split over several records. */
 split:
  {
    grub_uint32_t alen = grub_le_to_cpu32 (grub_get_unaligned32 (a + 4));
    grub_uint32_t pos;
    int found = 0;

    if (!a[8])
      {
	grub_uint32_t vl = grub_le_to_cpu32 (grub_get_unaligned32 (a + 0x10));
	grub_uint16_t vo = grub_le_to_cpu16 (grub_get_unaligned16 (a + 0x14));
	if (vo + vl > alen || !(list = grub_malloc (vl ? vl : 1)))
	  {
	    st = MAP_IO_ERROR;
	    goto out;
	  }
	grub_memcpy (list, a + vo, vl);
	list_len = vl;
      }
    else
      {
	struct chain lc = { 0 };
	grub_uint64_t ls = grub_le_to_cpu64 (grub_get_unaligned64 (a + 0x30));
	if (ls > 1024 * 1024 || ntfs_runs (fs, a, alen, &lc) != MAP_OK
	    || !(list = grub_malloc (ls ? ls : 1))
	    || chain_read (fs->disk, &lc, 0, ls, list))
	  {
	    grub_free (lc.e);
	    st = MAP_IO_ERROR;
	    goto out;
	  }
	grub_free (lc.e);
	list_len = ls;
      }
    rec2 = grub_malloc (fs->rec_size);
    if (!rec2)
      {
	st = MAP_IO_ERROR;
	goto out;
      }
    /* Entries are sorted by type, name and starting VCN. */
    for (pos = 0; pos + 0x1a <= list_len;)
      {
	grub_uint8_t *e = list + pos;
	grub_uint32_t t = grub_le_to_cpu32 (grub_get_unaligned32 (e));
	grub_uint16_t elen = grub_le_to_cpu16 (grub_get_unaligned16 (e + 4));
	grub_uint8_t nlen = e[6], noff = e[7];
	grub_uint64_t vcn = grub_le_to_cpu64 (grub_get_unaligned64 (e + 8));
	grub_uint64_t ref = grub_le_to_cpu64 (grub_get_unaligned64 (e + 0x10)) & 0xffffffffffffULL;
	grub_uint16_t id = grub_le_to_cpu16 (grub_get_unaligned16 (e + 0x18));
	grub_uint8_t *x = NULL;
	int name_ok;

	if (elen < 0x1a || pos + elen > list_len)
	  break;
	pos += elen;
	if (t != type)
	  continue;
	if (!name)
	  name_ok = (nlen == 0);
	else
	  {
	    grub_size_t k, l = grub_strlen (name);
	    name_ok = (nlen == l && noff + 2 * l <= elen);
	    for (k = 0; name_ok && k < l; k++)
	      name_ok = (e[noff + 2 * k] == (grub_uint8_t) name[k] && e[noff + 2 * k + 1] == 0);
	  }
	if (!name_ok)
	  continue;
	if (ntfs_read_record (fs, ref, rec2))
	  {
	    st = MAP_IO_ERROR;
	    goto out;
	  }
	while ((x = ntfs_find_attr (rec2, fs->rec_size, type, name, x)))
	  if (grub_le_to_cpu16 (grub_get_unaligned16 (x + 14)) == id)
	    break;
	if (!x || !x[8])
	  {
	    st = MAP_IO_ERROR;	/* resident attributes are never split */
	    goto out;
	  }
	if (grub_le_to_cpu16 (grub_get_unaligned16 (x + 12)) & 0xc001)
	  {
	    st = MAP_INCOMPLETE;
	    goto out;
	  }
	if (vcn == 0)
	  {
	    *size = grub_le_to_cpu64 (grub_get_unaligned64 (x + 0x30));
	    *init = grub_le_to_cpu64 (grub_get_unaligned64 (x + 0x38));
	  }
	st = ntfs_runs (fs, x, grub_le_to_cpu32 (grub_get_unaligned32 (x + 4)), ch);
	if (st != MAP_OK)
	  goto out;
	found = 1;
      }
    if (!found)
      st = MAP_NOT_FOUND;
  }

 out:
  grub_free (list);
  grub_free (rec2);
  grub_free (rec);
  return st;
}

/* Match index entries in BUF[from..to) against NAME; *REF gets the record. */
static int
ntfs_scan_entries (grub_uint8_t *buf, grub_uint32_t from, grub_uint32_t to,
		   const char *name, grub_uint64_t *ref)
{
  grub_uint8_t name8[255 * GRUB_MAX_UTF8_PER_UTF16 + 1];
  grub_uint16_t name16[255];

  while (from + 16 <= to)
    {
      grub_uint8_t *e = buf + from;
      grub_uint16_t elen = grub_le_to_cpu16 (grub_get_unaligned16 (e + 8));
      grub_uint16_t klen = grub_le_to_cpu16 (grub_get_unaligned16 (e + 10));
      grub_uint8_t flags = e[12];

      if (elen < 16 || from + elen > to)
	return 0;
      if (flags & 0x02)
	return 0;		/* last entry */
      if (klen >= 0x42 && 16 + klen <= elen)
	{
	  grub_uint8_t *k = e + 16;
	  grub_uint8_t nl = k[0x40], ns = k[0x41];
	  if (ns != 2 && 0x42 + 2u * nl <= klen)	/* skip DOS-only 8.3 names */
	    {
	      unsigned i;
	      for (i = 0; i < nl; i++)
		name16[i] = grub_le_to_cpu16 (grub_get_unaligned16 (k + 0x42 + 2 * i));
	      *grub_utf16_to_utf8 (name8, name16, nl) = '\0';
	      if (mbusb_streq_fold ((const char *) name8, name))
		{
		  *ref = grub_le_to_cpu64 (grub_get_unaligned64 (e)) & 0xffffffffffffULL;
		  return 1;
		}
	    }
	}
      from += elen;
    }
  return 0;
}

/* Look NAME up in directory record DIR: all entries of $INDEX_ROOT and of
   every index block in use ($BITMAP) of $INDEX_ALLOCATION. */
static enum map_status
ntfs_dir_lookup (struct ntfs *fs, grub_uint64_t dir, const char *name,
		 grub_uint64_t *ref)
{
  grub_uint8_t *root = NULL, *bitmap = NULL, *blk = NULL;
  grub_uint32_t root_len = 0, bm_len = 0;
  grub_uint64_t sz, init;
  struct chain alloc = { 0 }, dummy = { 0 };
  enum map_status st;
  grub_uint64_t b, nblocks;

  st = ntfs_attr (fs, dir, NTFS_AT_INDEX_ROOT, "$I30", &dummy, &sz, &init,
		  &root, &root_len);
  grub_free (dummy.e);
  if (st != MAP_OK || !root)
    return st == MAP_OK ? MAP_IO_ERROR : st;
  if (root_len >= 32)
    {
      grub_uint32_t eo = grub_le_to_cpu32 (grub_get_unaligned32 (root + 16));
      grub_uint32_t ts = grub_le_to_cpu32 (grub_get_unaligned32 (root + 20));
      if (16 + ts <= root_len
	  && ntfs_scan_entries (root, 16 + eo, 16 + ts, name, ref))
	{
	  grub_free (root);
	  return MAP_OK;
	}
    }
  grub_free (root);

  st = ntfs_attr (fs, dir, NTFS_AT_INDEX_ALLOC, "$I30", &alloc, &sz, &init,
		  NULL, NULL);
  if (st == MAP_NOT_FOUND)
    {
      grub_free (alloc.e);
      return MAP_NOT_FOUND;	/* small directory: everything was in the root */
    }
  if (st != MAP_OK)
    goto out;
  {
    struct chain bc = { 0 };
    st = ntfs_attr (fs, dir, NTFS_AT_BITMAP, "$I30", &bc, &sz, &init,
		    &bitmap, &bm_len);
    if (st == MAP_OK && !bitmap)
      {
	if (sz > 1024 * 1024 || !(bitmap = grub_malloc (sz ? sz : 1))
	    || chain_read (fs->disk, &bc, 0, sz, bitmap))
	  st = MAP_IO_ERROR;
	bm_len = sz;
      }
    grub_free (bc.e);
    if (st != MAP_OK)
      goto out;
  }
  blk = grub_malloc (fs->idx_size);
  if (!blk)
    {
      st = MAP_IO_ERROR;
      goto out;
    }
  {
    grub_uint64_t total = 0;
    grub_size_t i;
    for (i = 0; i < alloc.n; i++)
      total += alloc.e[i].len;
    nblocks = grub_divmod64 (total, fs->idx_size, NULL);
  }
  st = MAP_NOT_FOUND;
  for (b = 0; b < nblocks && b / 8 < bm_len; b++)
    {
      grub_uint32_t eo, ts;
      if (!(bitmap[b / 8] & (1 << (b % 8))))
	continue;
      if (chain_read (fs->disk, &alloc, b * fs->idx_size, fs->idx_size, blk)
	  || ntfs_fixup (blk, fs->idx_size, "INDX"))
	{
	  st = MAP_IO_ERROR;
	  break;
	}
      eo = grub_le_to_cpu32 (grub_get_unaligned32 (blk + 0x18));
      ts = grub_le_to_cpu32 (grub_get_unaligned32 (blk + 0x1c));
      if (0x18 + ts > fs->idx_size)
	{
	  st = MAP_IO_ERROR;
	  break;
	}
      if (ntfs_scan_entries (blk, 0x18 + eo, 0x18 + ts, name, ref))
	{
	  st = MAP_OK;
	  break;
	}
    }
 out:
  grub_free (blk);
  grub_free (bitmap);
  grub_free (alloc.e);
  return st;
}

static grub_uint32_t
ntfs_size_field (grub_int8_t v, grub_uint32_t clus)
{
  if (v > 0)
    return (grub_uint32_t) v * clus;
  if (v < -31 || v == 0)
    return 0;
  return (grub_uint32_t) 1 << (-v);
}

static enum map_status
ntfs_map (grub_disk_t disk, const grub_uint8_t *bs, const char *path,
	  struct chain *file, grub_uint64_t *size, grub_uint64_t *serial)
{
  struct ntfs fs;
  grub_uint16_t bps = grub_le_to_cpu16 (grub_get_unaligned16 (bs + 0x0b));
  grub_uint8_t spc = bs[0x0d];
  grub_uint64_t mft_lcn = grub_le_to_cpu64 (grub_get_unaligned64 (bs + 0x30));
  grub_uint8_t *rec = NULL, *a;
  grub_uint64_t cur = NTFS_ROOT_RECORD, init = 0;
  enum map_status st = MAP_OK;
  char *pathcopy = NULL, *p;

  grub_memset (&fs, 0, sizeof (fs));
  fs.disk = disk;
  *serial = grub_le_to_cpu64 (grub_get_unaligned64 (bs + 0x48));
  if (bps < 512 || bps > 4096 || (bps & (bps - 1)))
    return MAP_IO_ERROR;
  fs.clus = (spc <= 0x80) ? (grub_uint32_t) bps * spc
    : (grub_uint32_t) 1 << (256 - spc);
  fs.rec_size = ntfs_size_field ((grub_int8_t) bs[0x40], fs.clus);
  fs.idx_size = ntfs_size_field ((grub_int8_t) bs[0x44], fs.clus);
  if (!fs.clus || fs.clus > (1U << 21) || fs.rec_size < 512
      || fs.rec_size > NTFS_MAX_REC || fs.idx_size < 512
      || fs.idx_size > NTFS_MAX_REC)
    return MAP_IO_ERROR;

  /* $MFT itself: record 0, its $DATA run list maps every other record. */
  rec = grub_malloc (fs.rec_size);
  if (!rec || part_read (disk, mft_lcn * fs.clus, fs.rec_size, rec)
      || ntfs_fixup (rec, fs.rec_size, "FILE")
      || !(a = ntfs_find_attr (rec, fs.rec_size, NTFS_AT_DATA, NULL, NULL))
      || !a[8])
    {
      grub_errno = GRUB_ERR_NONE;
      grub_free (rec);
      return MAP_IO_ERROR;
    }
  st = ntfs_runs (&fs, a, grub_le_to_cpu32 (grub_get_unaligned32 (a + 4)), &fs.mft);
  if (st != MAP_OK)
    goto out;

  pathcopy = grub_strdup (path);
  if (!pathcopy)
    {
      st = MAP_IO_ERROR;
      goto out;
    }
  p = pathcopy;
  for (;;)
    {
      char *comp, *next;
      grub_uint64_t ref;

      while (*p == '/')
	p++;
      if (!*p)
	{
	  st = MAP_IS_DIR;
	  goto out;
	}
      comp = p;
      next = grub_strchr (p, '/');
      if (next)
	*next++ = '\0';
      p = next ? next : comp + grub_strlen (comp);
      st = ntfs_dir_lookup (&fs, cur, comp, &ref);
      if (st != MAP_OK)
	goto out;
      cur = ref;
      while (*p == '/')
	p++;
      if (!*p)
	break;
    }
  if (ntfs_read_record (&fs, cur, rec))
    {
      st = MAP_IO_ERROR;
      goto out;
    }
  if (grub_le_to_cpu16 (grub_get_unaligned16 (rec + 0x16)) & 0x02)
    {
      st = MAP_IS_DIR;
      goto out;
    }
  st = ntfs_attr (&fs, cur, NTFS_AT_DATA, NULL, file, size, &init, NULL, NULL);
  if (st == MAP_OK && init < *size)
    st = MAP_INCOMPLETE;
  if (st == MAP_OK)
    {
      /* The run list may cover more clusters than the file: trim. */
      grub_uint64_t left = (*size + GRUB_DISK_SECTOR_SIZE - 1)
	& ~(grub_uint64_t) (GRUB_DISK_SECTOR_SIZE - 1);
      grub_size_t i;
      for (i = 0; i < file->n; i++)
	{
	  if (file->e[i].len >= left)
	    {
	      file->e[i].len = left;
	      file->n = left ? i + 1 : i;
	      break;
	    }
	  left -= file->e[i].len;
	}
      if (i == file->n && left && file->n && file->e[file->n - 1].len < left)
	st = MAP_IO_ERROR;
    }
 out:
  grub_free (pathcopy);
  grub_free (fs.mft.e);
  grub_free (rec);
  return st;
}

grub_err_t
mbusb_cmd_extents_impl (int argc, char **args)
{
  struct chain file = { 0 };
  enum map_status st = MAP_UNSUPPORTED;
  grub_uint8_t bs[512];
  grub_uint64_t size = 0;
  grub_uint64_t serial = 0;
  grub_uint32_t serial32 = 0;
  const char *fsname = "";
  grub_disk_t disk;
  char *name;
  char num[24];
  grub_size_t i;

  if (argc != 2)
    return grub_error (GRUB_ERR_BAD_ARGUMENT, "usage: mbusb_extents DEVICE PATH");
  if (map_out)
    map_out->len = 0;

  name = mbusb_devname (args[0]);
  if (!name)
    return grub_errno;
  disk = grub_disk_open (name);
  grub_free (name);
  if (!disk)
    {
      grub_errno = GRUB_ERR_NONE;
      st = MAP_IO_ERROR;
      goto done;
    }
  if (grub_disk_read (disk, 0, 0, sizeof (bs), bs))
    {
      grub_errno = GRUB_ERR_NONE;
      st = MAP_IO_ERROR;
    }
  else if (grub_memcmp (bs + 3, "EXFAT   ", 8) == 0)
    {
      fsname = "exfat";
      st = exfat_map (disk, bs, args[1], &file, &size, &serial32);
      serial = serial32;
    }
  else if (grub_memcmp (bs + 3, "NTFS    ", 8) == 0)
    {
      fsname = "ntfs";
      st = ntfs_map (disk, bs, args[1], &file, &size, &serial);
    }
  grub_disk_close (disk);

  if (st == MAP_OK && map_out)
    {
      grub_uint64_t left = (size + GRUB_DISK_SECTOR_SIZE - 1) >> GRUB_DISK_SECTOR_BITS;

      mbusb_buf_printf (map_out, "# mbusb map v1\nfs=%s\nserial=%llx\n"
			"size=%llu\nextents=%llu\n", fsname,
			(unsigned long long) serial,
			(unsigned long long) size,
			(unsigned long long) file.n);
      /* The last cluster is only partly used: cut the list at SIZE. */
      for (i = 0; i < file.n && left; i++)
	{
	  grub_uint64_t s = file.e[i].start >> GRUB_DISK_SECTOR_BITS;
	  grub_uint64_t l = file.e[i].len >> GRUB_DISK_SECTOR_BITS;
	  if (l > left)
	    l = left;
	  left -= l;
	  mbusb_buf_printf (map_out, "%llu %llu\n", (unsigned long long) s,
			    (unsigned long long) l);
	}
      if (grub_errno)
	st = MAP_IO_ERROR;
    }

 done:
  grub_free (file.e);
  grub_errno = GRUB_ERR_NONE;
  grub_snprintf (num, sizeof (num), "%llu",
		 (unsigned long long) (st == MAP_OK ? file.n : 0));
  grub_env_set ("mbusb_map_status", status_names[st]);
  grub_env_set ("mbusb_map_extents", num);
  return GRUB_ERR_NONE;
}
