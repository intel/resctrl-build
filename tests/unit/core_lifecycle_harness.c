// SPDX-License-Identifier: GPL-2.0
/*
 * Ordered mocks for experimental/core.c: the real parameter parsing and
 * lifecycle, with a feature without hooks and three features that log their
 * hooks (HARNESS_FEATURES), or with none. Not kernel concurrency tests.
 *
 * Usage: harness <experimental= value> <feature whose init fails | none>
 * It prints "<events>; ret=<n>". "|" separates what compat/module.c runs:
 * init, then stop, then exit; or, after a failed init, only exit. "on:<name>"
 * is a feature that is enabled after a failed init: it initialized before it.
 */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define KBUILD_MODNAME "core_harness"
#define GFP_KERNEL 0
#define module_param(name, type, perm)
#define MODULE_PARM_DESC(name, text)
#define pr_err(fmt, ...) fprintf(stderr, pr_fmt(fmt), ##__VA_ARGS__)
#define pr_info(fmt, ...) fprintf(stderr, pr_fmt(fmt), ##__VA_ARGS__)
#define pr_warn(fmt, ...) fprintf(stderr, pr_fmt(fmt), ##__VA_ARGS__)
#define BITS (8 * sizeof(unsigned long))
#define DECLARE_BITMAP(name, bits) unsigned long name[((bits) + BITS - 1) / BITS]

#define TAINT_CRAP 10
#define LOCKDEP_STILL_OK 1

static void add_taint(unsigned int flag, int lockdep)
{
	assert(flag == TAINT_CRAP && lockdep == LOCKDEP_STILL_OK);
	fputs("add_taint: C\n", stderr);
}

#define smp_rmb() do { } while (0)
#define smp_mb__before_atomic() do { } while (0)

static bool test_bit(int nr, const unsigned long *map)
{
	return map[nr / BITS] >> (nr % BITS) & 1;
}

static void __set_bit(int nr, unsigned long *map)
{
	map[nr / BITS] |= 1UL << (nr % BITS);
}

/* Single-threaded: the same as __set_bit. Only the enabled mask uses it: log it, for the order. */
static void set_bit(int nr, unsigned long *map)
{
	fprintf(stderr, "set_bit: %d\n", nr);
	__set_bit(nr, map);
}

static bool test_and_clear_bit(int nr, unsigned long *map)
{
	bool was = test_bit(nr, map);

	map[nr / BITS] &= ~(1UL << (nr % BITS));
	return was;
}

/* Single-threaded: the same as a plain clear. */
static void clear_bit(int nr, unsigned long *map)
{
	map[nr / BITS] &= ~(1UL << (nr % BITS));
}

static char *kstrdup(const char *s, int flags)
{
	(void)flags;
	return strdup(s);
}

static void kfree(void *p)
{
	free(p);
}

static char *strim(char *s)
{
	char *end;

	while (*s == ' ')
		s++;
	end = s + strlen(s);
	while (end > s && end[-1] == ' ')
		*--end = '\0';
	return s;
}

#include "core.c"

static const char *fail;
static char events[512];

static void ev(const char *what, const char *name)
{
	size_t used = strlen(events);

	assert(used + strlen(what) + strlen(name) + 3 < sizeof(events));
	snprintf(events + used, sizeof(events) - used, "%s%s%s", used ? " " : "", what, name);
}

#ifdef HARNESS_FEATURES
static bool enabled_after(int id)
{
	int i;

	for (i = id + 1; i < RESCTRL_X_NR; i++)
		if (__resctrl_x_enabled(i))
			return true;
	return false;
}

#define HOOKS(feature)							\
	static int feature##_init(void)					\
	{								\
		ev("i:", #feature);					\
		/* A feature is not enabled before its init returns 0. */\
		assert(!resctrl_x_enabled(feature));			\
		return fail && !strcmp(fail, #feature) ? -ENOMEM : 0;	\
	}								\
	static __attribute__((unused)) void feature##_stop(void) { ev("s:", #feature); }	\
	static void feature##_exit(void)				\
	{								\
		ev("e:", #feature);					\
		/* Still enabled in its own exit; the ones after it are off. */\
		assert(resctrl_x_enabled(feature));			\
		assert(!enabled_after(RESCTRL_X_ID_##feature));		\
	}

HOOKS(first)
HOOKS(middle)
HOOKS(last)

/* No hooks: every member is optional. */
RESCTRL_X_DEFINE_FEATURE(bare);
RESCTRL_X_DEFINE_FEATURE(first, .init = first_init, .stop = first_stop, .exit = first_exit);
RESCTRL_X_DEFINE_FEATURE(middle, .init = middle_init, .stop = middle_stop, .exit = middle_exit);
/* No stop: every member is optional. */
RESCTRL_X_DEFINE_FEATURE(last, .init = last_init, .exit = last_exit);

static void ev_enabled(void)
{
	if (resctrl_x_enabled(bare))
		ev("on:", "bare");
	if (resctrl_x_enabled(first))
		ev("on:", "first");
	if (resctrl_x_enabled(middle))
		ev("on:", "middle");
	if (resctrl_x_enabled(last))
		ev("on:", "last");
}

static bool any_enabled(void)
{
	/* The inline helpers of the generated feature.h files. */
	return bare_on() || first_on() || middle_on() || last_on();
}
#elif defined(HARNESS_EXAMPLE)
#include "experimental/example/example.c"

static void ev_enabled(void) {}
static bool any_enabled(void) { return resctrl_x_enabled(example); }
#else
static void ev_enabled(void) {}
static bool any_enabled(void) { return false; }
#endif

int main(int argc, char **argv)
{
	int ret;

	assert(argc == 3);
	experimental = argv[1][0] ? argv[1] : NULL;
	fail = strcmp(argv[2], "none") ? argv[2] : NULL;

	ret = resctrl_x_init();
	if (!ret) {
#ifdef HARNESS_EXAMPLE
		/* What a hook patch would call from upstream code. */
		resctrl_x_example_hook();
#endif
		ev("|", "");
		resctrl_x_stop();
		ev("|", "");
		resctrl_x_exit();
		assert(!any_enabled());
	} else {
		/* A failed init leaves exit to the error labels of compat/module.c. */
		ev_enabled();
		ev("|", "");
		resctrl_x_exit();
		assert(!any_enabled());
	}
	/* Both are idempotent: a repeated stop or exit runs no hook. */
	resctrl_x_stop();
	resctrl_x_exit();
	printf("%s; ret=%d\n", events, ret);
	return 0;
}
