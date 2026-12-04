/* hook.c - add our kernel parameters and initrd files to the boot commands
 * of the ISO's own GRUB menu (boot method M1+, docs/BOOT-METHODS.md).
 *
 * mbusb_hook [--linux=PARAMS] [--initrd=FILES]
 *   Until "mbusb_hook --off", every call of linux/linux16/linuxefi gets
 *   PARAMS (words separated by spaces) appended to its arguments, and every
 *   call of initrd/initrd16/initrdefi gets FILES appended (e.g.
 *   "newc:mbusb/init:(hd0,msdos2)/multiboot/linux/mbusb-init").
 *   Parameters are inserted before a "--" argument if there is one: what
 *   follows "--" goes to init, not to the kernel.
 * mbusb_hook --off
 *   Restores the original commands.
 *
 * GRUB looks commands up before functions, so a script cannot wrap them;
 * this module swaps the handler of the registered command instead. GRUB
 * itself is not modified.
 *
 * Also registers "linuxefi"/"initrdefi" (names from distribution-patched
 * GRUB builds, used by e.g. EL grub.cfg files) as aliases of linux/initrd
 * when they do not exist.
 *
 * Copyright (C) 2026 MultiBoot USB Manager contributors
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <grub/command.h>
#include <grub/env.h>
#include <grub/err.h>
#include <grub/loader.h>
#include <grub/misc.h>
#include <grub/mm.h>
#include <grub/term.h>
#include "mbusb.h"

enum kind { K_LINUX, K_INITRD };

struct hook
{
  const char *name;
  enum kind kind;
  grub_command_t cmd;
  grub_command_func_t orig;
};

static struct hook hooks[] = {
  {"linux", K_LINUX, NULL, NULL},
  {"linux16", K_LINUX, NULL, NULL},
  {"initrd", K_INITRD, NULL, NULL},
  {"initrd16", K_INITRD, NULL, NULL},
};
#define N_HOOKS (sizeof (hooks) / sizeof (hooks[0]))

static char **extra[2];
static int n_extra[2];

static void
free_words (enum kind k)
{
  int i;

  for (i = 0; i < n_extra[k]; i++)
    grub_free (extra[k][i]);
  grub_free (extra[k]);
  extra[k] = NULL;
  n_extra[k] = 0;
}

static grub_err_t
split_words (enum kind k, const char *s)
{
  int cap = 0;

  free_words (k);
  while (s && *s)
    {
      const char *e;
      while (*s == ' ' || *s == '\t')
	s++;
      if (!*s)
	break;
      for (e = s; *e && *e != ' ' && *e != '\t'; e++)
	;
      if (n_extra[k] == cap)
	{
	  int nc = cap ? cap * 2 : 8;
	  char **nw = grub_realloc (extra[k], nc * sizeof (char *));
	  if (!nw)
	    return grub_errno;
	  extra[k] = nw;
	  cap = nc;
	}
      extra[k][n_extra[k]] = grub_strndup (s, e - s);
      if (!extra[k][n_extra[k]])
	return grub_errno;
      n_extra[k]++;
      s = e;
    }
  return GRUB_ERR_NONE;
}

static struct hook *
hook_of (grub_command_t cmd)
{
  grub_size_t i;

  for (i = 0; i < N_HOOKS; i++)
    if (hooks[i].cmd == cmd && hooks[i].orig)
      return &hooks[i];
  return NULL;
}

static grub_err_t
wrapper (grub_command_t cmd, int argc, char **args)
{
  struct hook *h = hook_of (cmd);
  char **nargs;
  int i, j = 0, at = argc;
  grub_err_t err;

  if (!h)
    return grub_error (GRUB_ERR_BUG, "mbusb_hook: unknown command");
  if (h->kind == K_LINUX)
    for (i = 1; i < argc; i++)
      if (grub_strcmp (args[i], "--") == 0)
	{
	  at = i;
	  break;
	}
  nargs = grub_calloc (argc + n_extra[h->kind] + 1, sizeof (char *));
  if (!nargs)
    return grub_errno;
  for (i = 0; i < at; i++)
    nargs[j++] = args[i];
  for (i = 0; i < n_extra[h->kind]; i++)
    nargs[j++] = extra[h->kind][i];
  for (i = at; i < argc; i++)
    nargs[j++] = args[i];
  /* Loaders register themselves only "if (grub_errno == GRUB_ERR_NONE)":
     a stale error left by an earlier command would make them return
     success without loading anything. */
  grub_errno = GRUB_ERR_NONE;
  err = h->orig (cmd, j, nargs);
  grub_free (nargs);
  /* Our files did not fit (on BIOS GRUB places an initrd below 896 MiB):
     the ISO's menu entry would go on to "boot" the kernel without them and
     end in a kernel panic. Unload the kernel so "boot" refuses, and say
     why in the user's language. */
  if (err != GRUB_ERR_NONE && h->kind == K_INITRD && n_extra[K_INITRD] > 0)
    {
      const char *msg = grub_env_get ("mbusb_t_err_hook_initrd");
      const char *key = grub_env_get ("mbusb_t_press_enter");
      char why[sizeof (grub_errmsg)];
      int c;

      /* The text is printed, not put into the error: GRUB keeps only 256
	 bytes of an error message, too few for a translated text. GRUB's
	 own reason (e.g. "the size of initrd is bigger than addr_max") is
	 shown under it. The menu would redraw the screen at once (or after
	 10 s), so the message waits for Enter or Esc. */
      grub_strncpy (why, grub_errmsg, sizeof (why) - 1);
      why[sizeof (why) - 1] = '\0';
      grub_errno = GRUB_ERR_NONE;
      grub_loader_unset ();
      grub_printf ("\n%s\n", msg ? msg : "The image could not be loaded "
		   "into memory. Start the computer in UEFI mode.");
      if (why[0])
	grub_printf ("(%s)\n", why);
      grub_printf ("\n%s\n", key ? key : "Press Enter to return to the menu");
      grub_refresh ();
      do
	c = grub_getkey ();
      while (c != '\r' && c != '\n' && c != GRUB_TERM_ESC);
      /* The reason is already on the screen: no second "error:" line and
	 no extra pause. The entry ends with nothing loaded, so the menu
	 does not run "boot", and the ISO's menu is shown again. */
      grub_errno = GRUB_ERR_NONE;
    }
  return err;
}

static void
unhook (void)
{
  grub_size_t i;

  for (i = 0; i < N_HOOKS; i++)
    {
      /* Restore only if the command is still the one we changed. */
      if (hooks[i].orig && grub_command_find (hooks[i].name) == hooks[i].cmd)
	hooks[i].cmd->func = hooks[i].orig;
      hooks[i].cmd = NULL;
      hooks[i].orig = NULL;
    }
  free_words (K_LINUX);
  free_words (K_INITRD);
}

grub_err_t
mbusb_cmd_hook_impl (int argc, char **args)
{
  const char *lin = mbusb_opt (argc, args, "linux");
  const char *ird = mbusb_opt (argc, args, "initrd");
  grub_size_t i;
  int k;

  for (k = 0; k < argc; k++)
    if (grub_strcmp (args[k], "--off") == 0)
      {
	unhook ();
	return GRUB_ERR_NONE;
      }
  unhook ();
  if (split_words (K_LINUX, lin) || split_words (K_INITRD, ird))
    {
      unhook ();
      return grub_errno;
    }
  for (i = 0; i < N_HOOKS; i++)
    {
      grub_command_t c = grub_command_find (hooks[i].name);
      /* Not loaded (e.g. linux16 on UEFI) or a placeholder of an unloaded
	 module: skip. */
      if (!c || (c->flags & GRUB_COMMAND_FLAG_DYNCMD) || c->func == wrapper)
	continue;
      hooks[i].cmd = c;
      hooks[i].orig = c->func;
      c->func = wrapper;
    }
  return GRUB_ERR_NONE;
}

/* ---- linuxefi / initrdefi aliases ---- */

static grub_command_t c_linuxefi, c_initrdefi;

static grub_err_t
alias (grub_command_t self, int argc, char **args)
{
  const char *target = (self == c_linuxefi) ? "linux" : "initrd";
  grub_command_t c = grub_command_find (target);

  if (!c || (c->flags & GRUB_COMMAND_FLAG_DYNCMD))
    return grub_error (GRUB_ERR_UNKNOWN_COMMAND, "%s is not loaded", target);
  grub_errno = GRUB_ERR_NONE;
  return c->func (c, argc, args);
}

/* normal.mod registers a placeholder (DYNCMD) for every command listed in
   command.lst before the module is loaded; our own aliases are listed there
   too, so a placeholder counts as "absent". Priority 1 puts the alias above
   the placeholder. */
static int
absent (const char *name)
{
  grub_command_t c = grub_command_find (name);
  return !c || (c->flags & GRUB_COMMAND_FLAG_DYNCMD);
}

void
mbusb_hook_init (void)
{
  if (absent ("linuxefi"))
    c_linuxefi = grub_register_command_prio ("linuxefi", alias, "FILE [ARGS...]",
					     "Alias of linux (for EL grub.cfg files)", 1);
  if (absent ("initrdefi"))
    c_initrdefi = grub_register_command_prio ("initrdefi", alias, "FILE...",
					      "Alias of initrd (for EL grub.cfg files)", 1);
}

void
mbusb_hook_fini (void)
{
  unhook ();
  if (c_linuxefi)
    grub_unregister_command (c_linuxefi);
  if (c_initrdefi)
    grub_unregister_command (c_initrdefi);
  c_linuxefi = c_initrdefi = NULL;
}
