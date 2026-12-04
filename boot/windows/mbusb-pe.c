/* mbusb-pe.exe - MultiBoot USB Manager helper for Windows setup (method M4).
 *
 * The Windows setup ISO is booted with wimboot: bootmgr, BCD, boot.sdi and
 * boot.wim come from the ISO itself, and wimboot adds three files to
 * X:\Windows\System32 (in memory; boot.wim and the ISO are not changed):
 *
 *   winpeshl.ini  - makes Windows PE start this program
 *   mbusb-pe.exe  - this program
 *   mbusb.ini     - written by the boot menu: "uuid=", "fs=", "iso="
 *
 * Windows setup cannot see its installation files: they are inside an ISO
 * file on the USB drive, not on a DVD. This program:
 *   1. finds the MBUSB partition by its volume serial number (waits up to
 *      60 s for USB to be ready);
 *   2. attaches the ISO file read-only as a virtual DVD drive
 *      (OpenVirtualDisk/AttachVirtualDisk, virtdisk.dll of Windows PE);
 *   3. starts Windows setup, which finds sources\install.wim on that drive.
 * On any error it shows the reason and opens a command prompt instead of
 * hanging; the log is written to X:\mbusb-pe.log.
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <virtdisk.h>
#include <stdio.h>
#include <stdarg.h>
#include <wchar.h>

#define CONFIG L"X:\\Windows\\System32\\mbusb.ini"
#define LOGFILE L"X:\\mbusb-pe.log"

static FILE *logf;
static wchar_t cfg_uuid[64], cfg_fs[16], cfg_iso[1024];

static void
say (const wchar_t *fmt, ...)
{
  va_list ap;

  va_start (ap, fmt);
  fwprintf (stdout, L"MBUSB: ");
  vfwprintf (stdout, fmt, ap);
  fwprintf (stdout, L"\n");
  va_end (ap);
  fflush (stdout);
  if (logf)
    {
      va_start (ap, fmt);
      vfwprintf (logf, fmt, ap);
      fwprintf (logf, L"\n");
      va_end (ap);
      fflush (logf);
    }
}

static void
trim (wchar_t *s)
{
  size_t n = wcslen (s);
  while (n && (s[n - 1] == L'\r' || s[n - 1] == L'\n' || s[n - 1] == L' '))
    s[--n] = 0;
}

/* mbusb.ini is UTF-8 (the ISO path may contain any characters). */
static int
read_config (void)
{
  HANDLE f = CreateFileW (CONFIG, GENERIC_READ, FILE_SHARE_READ, NULL,
			  OPEN_EXISTING, 0, NULL);
  char buf[8192];
  DWORD got = 0;
  wchar_t wbuf[8192], *line, *next;

  if (f == INVALID_HANDLE_VALUE)
    {
      say (L"%ls is missing", CONFIG);
      return -1;
    }
  ReadFile (f, buf, sizeof (buf) - 1, &got, NULL);
  CloseHandle (f);
  buf[got] = 0;
  if (!MultiByteToWideChar (CP_UTF8, 0, buf, -1, wbuf, 8192))
    return -1;
  for (line = wbuf; line && *line; line = next)
    {
      next = wcschr (line, L'\n');
      if (next)
	*next++ = 0;
      trim (line);
      if (!wcsncmp (line, L"uuid=", 5))
	wcsncpy (cfg_uuid, line + 5, 63);
      else if (!wcsncmp (line, L"fs=", 3))
	wcsncpy (cfg_fs, line + 3, 15);
      else if (!wcsncmp (line, L"iso=", 4))
	wcsncpy (cfg_iso, line + 4, 1023);
    }
  if (!cfg_uuid[0] || !cfg_iso[0])
    {
      say (L"%ls: uuid= or iso= is empty", CONFIG);
      return -1;
    }
  for (wchar_t *p = cfg_iso; *p; p++)
    if (*p == L'/')
      *p = L'\\';
  return 0;
}

/* Volume serial number as Windows reports it (32 bits):
   exFAT/FAT32 "1234-ABCD" -> 0x1234ABCD; NTFS "0123456789ABCDEF" -> the
   low 32 bits, i.e. the last 8 hex digits. */
static int
wanted_serial (DWORD *serial)
{
  wchar_t hex[32];
  int n = 0;

  for (wchar_t *p = cfg_uuid; *p && n < 31; p++)
    if (*p != L'-')
      hex[n++] = *p;
  hex[n] = 0;
  if (n != 8 && n != 16)
    return -1;
  *serial = (DWORD) wcstoul (hex + n - 8, NULL, 16);
  return 0;
}

static int
find_volume (DWORD serial, wchar_t *vol, DWORD vol_len)
{
  HANDLE h = FindFirstVolumeW (vol, vol_len);
  int found = 0;

  if (h == INVALID_HANDLE_VALUE)
    return 0;
  do
    {
      DWORD s = 0;
      wchar_t fsname[MAX_PATH] = L"";
      if (GetVolumeInformationW (vol, NULL, 0, &s, NULL, NULL, fsname, MAX_PATH)
	  && s == serial)
	{
	  found = 1;
	  break;
	}
    }
  while (FindNextVolumeW (h, vol, vol_len));
  FindVolumeClose (h);
  return found;
}

static void
list_volumes (void)
{
  wchar_t vol[MAX_PATH];
  HANDLE h = FindFirstVolumeW (vol, MAX_PATH);

  if (h == INVALID_HANDLE_VALUE)
    {
      say (L"  no volumes");
      return;
    }
  do
    {
      DWORD s = 0;
      wchar_t fsname[MAX_PATH] = L"";
      if (GetVolumeInformationW (vol, NULL, 0, &s, NULL, NULL, fsname, MAX_PATH))
	say (L"  %ls %ls serial %08lX", vol, fsname, (unsigned long) s);
      else
	say (L"  %ls (not ready, error %lu)", vol, GetLastError ());
    }
  while (FindNextVolumeW (h, vol, MAX_PATH));
  FindVolumeClose (h);
}

/* Drive letter of \Device\CdRomN after the ISO is attached. */
static wchar_t
letter_of (const wchar_t *physical)
{
  const wchar_t *dev = wcsrchr (physical, L'\\');
  wchar_t want[64], target[MAX_PATH];

  if (!dev)
    return 0;
  _snwprintf (want, 64, L"\\Device%ls", dev);	/* \Device\CdRom1 */
  want[63] = 0;
  for (wchar_t c = L'C'; c <= L'Z'; c++)
    {
      wchar_t name[3] = { c, L':', 0 };
      if (QueryDosDeviceW (name, target, MAX_PATH) && !_wcsicmp (target, want))
	return c;
    }
  return 0;
}

static wchar_t
attach_iso (const wchar_t *path)
{
  /* VIRTUAL_STORAGE_TYPE_VENDOR_MICROSOFT; mingw-w64 only declares it. */
  static const GUID vendor_ms = { 0xec984aec, 0xa0f9, 0x47e9,
    { 0x90, 0x1f, 0x71, 0x41, 0x5a, 0x66, 0x34, 0x5b } };
  VIRTUAL_STORAGE_TYPE type;
  OPEN_VIRTUAL_DISK_PARAMETERS op;
  ATTACH_VIRTUAL_DISK_PARAMETERS ap;
  HANDLE h = NULL;
  DWORD rc, sz;
  wchar_t phys[MAX_PATH];

  type.DeviceId = VIRTUAL_STORAGE_TYPE_DEVICE_ISO;
  type.VendorId = vendor_ms;
  ZeroMemory (&op, sizeof (op));
  op.Version = OPEN_VIRTUAL_DISK_VERSION_1;
  rc = OpenVirtualDisk (&type, path, VIRTUAL_DISK_ACCESS_READ,
			OPEN_VIRTUAL_DISK_FLAG_NONE, &op, &h);
  if (rc != ERROR_SUCCESS)
    {
      say (L"OpenVirtualDisk(%ls): error %lu", path, rc);
      return 0;
    }
  ZeroMemory (&ap, sizeof (ap));
  ap.Version = ATTACH_VIRTUAL_DISK_VERSION_1;
  rc = AttachVirtualDisk (h, NULL, ATTACH_VIRTUAL_DISK_FLAG_READ_ONLY
			  | ATTACH_VIRTUAL_DISK_FLAG_PERMANENT_LIFETIME,
			  0, &ap, NULL);
  if (rc != ERROR_SUCCESS)
    {
      say (L"AttachVirtualDisk: error %lu", rc);
      CloseHandle (h);
      return 0;
    }
  sz = sizeof (phys);
  rc = GetVirtualDiskPhysicalPath (h, &sz, phys);
  CloseHandle (h);
  if (rc != ERROR_SUCCESS)
    {
      say (L"GetVirtualDiskPhysicalPath: error %lu", rc);
      return 0;
    }
  say (L"image attached as %ls", phys);
  for (int i = 0; i < 60; i++)
    {
      wchar_t c = letter_of (phys);
      if (c)
	return c;
      Sleep (500);
    }
  say (L"the attached image got no drive letter");
  return 0;
}

/* ---- keyboard focus for Windows setup ----
   winpeshl starts us as the foreground process with a console window. The
   setup window opened later (by a child of setup.exe) does not get the
   focus by itself: keyboard input would go to our (minimized) console. This
   thread waits up to 3 minutes for a visible top-level window that is not
   our console and brings it to the foreground. */
static BOOL CALLBACK
find_window (HWND w, LPARAM out)
{
  wchar_t title[8];
  if (w == GetConsoleWindow () || !IsWindowVisible (w) || IsIconic (w)
      || GetWindow (w, GW_OWNER) || GetWindowTextW (w, title, 8) == 0)
    return TRUE;
  *(HWND *) out = w;
  return FALSE;
}

static DWORD WINAPI
focus_thread (LPVOID unused)
{
  int i;
  (void) unused;
  for (i = 0; i < 360; i++)
    {
      HWND w = NULL, fg = GetForegroundWindow ();
      if (fg && fg != GetConsoleWindow ())
        return 0;		/* someone else already has the focus */
      EnumWindows (find_window, (LPARAM) &w);
      if (w && SetForegroundWindow (w))
        {
          say (L"keyboard focus given to the setup window");
          return 0;
        }
      Sleep (500);
    }
  return 0;
}

static DWORD
run (const wchar_t *cmdline, int wait)
{
  STARTUPINFOW si;
  PROCESS_INFORMATION pi;
  wchar_t buf[1024];
  DWORD code = 1;

  wcsncpy (buf, cmdline, 1023);
  buf[1023] = 0;
  ZeroMemory (&si, sizeof (si));
  si.cb = sizeof (si);
  if (!CreateProcessW (NULL, buf, NULL, NULL, FALSE, 0, NULL, NULL, &si, &pi))
    {
      say (L"cannot start %ls (error %lu)", cmdline, GetLastError ());
      return 1;
    }
  if (wait)
    {
      WaitForSingleObject (pi.hProcess, INFINITE);
      GetExitCodeProcess (pi.hProcess, &code);
    }
  CloseHandle (pi.hThread);
  CloseHandle (pi.hProcess);
  return code;
}

static int
exists (const wchar_t *p)
{
  return GetFileAttributesW (p) != INVALID_FILE_ATTRIBUTES;
}

static void
fallback_shell (void)
{
  say (L"Opening a command prompt. Log: %ls", LOGFILE);
  run (L"X:\\Windows\\System32\\cmd.exe /k echo MultiBoot USB Manager: see X:\\mbusb-pe.log", 1);
}

int
wmain (void)
{
  DWORD serial;
  wchar_t vol[MAX_PATH], path[2048], drive;
  int i;

  logf = _wfopen (LOGFILE, L"w, ccs=UTF-8");
  say (L"MultiBoot USB Manager: preparing Windows setup");
  if (exists (L"X:\\Windows\\System32\\wpeinit.exe"))
    run (L"X:\\Windows\\System32\\wpeinit.exe", 1);

  if (read_config () || wanted_serial (&serial))
    {
      say (L"bad configuration (uuid=%ls)", cfg_uuid);
      fallback_shell ();
      return 1;
    }
  say (L"looking for the %ls partition %ls (serial %08lX)", cfg_fs, cfg_uuid,
       (unsigned long) serial);
  for (i = 0; i < 120 && !find_volume (serial, vol, MAX_PATH); i++)
    Sleep (500);
  if (i == 120)
    {
      say (L"the MBUSB partition was not found. Volumes:");
      list_volumes ();
      fallback_shell ();
      return 1;
    }
  /* vol is "\\?\Volume{...}\" */
  _snwprintf (path, 2048, L"%ls%ls", vol, cfg_iso[0] == L'\\' ? cfg_iso + 1 : cfg_iso);
  path[2047] = 0;
  say (L"image: %ls", path);
  if (!exists (path))
    {
      say (L"the image file was not found on the partition");
      fallback_shell ();
      return 1;
    }
  drive = attach_iso (path);
  if (!drive)
    {
      fallback_shell ();
      return 1;
    }
  say (L"installation files are on %lc:", drive);
  /* Setup's window must get the keyboard focus: the console would keep it. */
  ShowWindow (GetConsoleWindow (), SW_MINIMIZE);
  AllowSetForegroundWindow (ASFW_ANY);
  CloseHandle (CreateThread (NULL, 0, focus_thread, NULL, 0, NULL));

  if (exists (L"X:\\setup.exe"))
    run (L"X:\\setup.exe", 1);
  else if (exists (L"X:\\sources\\setup.exe"))
    run (L"X:\\sources\\setup.exe", 1);
  else
    {
      wchar_t cmd[64];
      _snwprintf (cmd, 64, L"%lc:\\setup.exe", drive);
      cmd[63] = 0;
      run (cmd, 1);
    }
  if (logf)
    fclose (logf);
  return 0;
}
