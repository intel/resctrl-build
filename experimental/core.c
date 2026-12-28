// SPDX-License-Identifier: GPL-2.0
/* The experimental= parameter and the lifecycle of the built features. */
#undef pr_fmt
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/bitmap.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/slab.h>
#include <linux/string.h>

#include "core.h"

/* No zero-length arrays in a build without features. */
#define RESCTRL_X_SIZE (RESCTRL_X_NR > 0 ? RESCTRL_X_NR : 1)

/* In the order sync applied the features. */
static const struct resctrl_x_feature *const resctrl_x_table[RESCTRL_X_SIZE] = {
#define RESCTRL_X_ENTRY(name) [RESCTRL_X_ID_##name] = &resctrl_x_feature_##name,
	RESCTRL_X_FOR_EACH(RESCTRL_X_ENTRY)
#undef RESCTRL_X_ENTRY
};

#define RESCTRL_X_NAME(name) " " #name
static const char resctrl_x_built[] = "" RESCTRL_X_FOR_EACH(RESCTRL_X_NAME);
#undef RESCTRL_X_NAME

static char *experimental;
module_param(experimental, charp, 0444);
MODULE_PARM_DESC(experimental,
		 "Comma-separated experimental features to enable. Each must be built with EXPERIMENTAL=.");

/* Enabled: named by experimental=, and initialized. */
static DECLARE_BITMAP(resctrl_x_mask, RESCTRL_X_SIZE);
/* Started: initialized, and not stopped yet. Live: initialized, and not exited yet. */
static DECLARE_BITMAP(resctrl_x_started, RESCTRL_X_SIZE);
static DECLARE_BITMAP(resctrl_x_live, RESCTRL_X_SIZE);

bool __resctrl_x_enabled(enum resctrl_x_id id)
{
	if (!test_bit(id, resctrl_x_mask))
		return false;
	/* Pairs with the barrier before set_bit(): what init wrote is visible. */
	smp_rmb();
	return true;
}

static int resctrl_x_request(const char *name, unsigned long *requested)
{
	int i;

	for (i = 0; i < RESCTRL_X_NR; i++) {
		if (strcmp(name, resctrl_x_table[i]->name))
			continue;
		__set_bit(i, requested);
		return 0;
	}
	pr_err("experimental feature %s is not built into this module (built:%s); add %s to EXPERIMENTAL= in patch order and rebuild\n",
	       name, RESCTRL_X_NR ? resctrl_x_built : " none", name);
	return -EINVAL;
}

static int resctrl_x_parse(unsigned long *requested)
{
	char *copy, *rest, *name;
	int ret = 0;

	if (!experimental)
		return 0;
	copy = kstrdup(experimental, GFP_KERNEL);
	if (!copy)
		return -ENOMEM;
	rest = copy;
	while (!ret && (name = strsep(&rest, ","))) {
		name = strim(name);
		if (*name)
			ret = resctrl_x_request(name, requested);
	}
	kfree(copy);
	return ret;
}

int resctrl_x_init(void)
{
	DECLARE_BITMAP(requested, RESCTRL_X_SIZE) = { 0 };
	int ret, i;

	/* A bug report then shows that feature patches changed the sources. */
	if (RESCTRL_X_NR)
		pr_info("experimental features built:%s\n", resctrl_x_built);
	ret = resctrl_x_parse(requested);
	if (ret)
		return ret;

	for (i = 0; i < RESCTRL_X_NR; i++) {
		if (!test_bit(i, requested))
			continue;
		if (resctrl_x_table[i]->init) {
			ret = resctrl_x_table[i]->init();
			if (ret) {
				pr_err("experimental feature %s failed to start: %d\n",
				       resctrl_x_table[i]->name, ret);
				/* Module exit does not run after a failed init: stop what started. */
				resctrl_x_stop();
				return ret;
			}
		}
		/*
		 * Taint flag C and the warning first: a fault in code that sees the
		 * feature enabled then always has both in its report, also after
		 * unload or a later failed init.
		 */
		add_taint(TAINT_CRAP, LOCKDEP_STILL_OK);
		pr_warn("experimental feature %s enabled\n", resctrl_x_table[i]->name);
		/*
		 * Enabled only now: the scheduler hooks are live, and code they
		 * reach must not see a feature before its init is done. Atomic,
		 * because that code reads the mask.
		 */
		smp_mb__before_atomic();
		set_bit(i, resctrl_x_mask);
		__set_bit(i, resctrl_x_started);
		__set_bit(i, resctrl_x_live);
	}
	return 0;
}

/* Stop deferred work while upstream resctrl is still intact. */
void resctrl_x_stop(void)
{
	int i;

	for (i = RESCTRL_X_NR - 1; i >= 0; i--)
		if (test_and_clear_bit(i, resctrl_x_started) && resctrl_x_table[i]->stop)
			resctrl_x_table[i]->stop();
}

/* After upstream resctrl and the scheduler hooks are gone. */
void resctrl_x_exit(void)
{
	int i;

	for (i = RESCTRL_X_NR - 1; i >= 0; i--) {
		if (!test_and_clear_bit(i, resctrl_x_live))
			continue;
		if (resctrl_x_table[i]->exit)
			resctrl_x_table[i]->exit();
		/* Off after its own exit: a later exit hook must not reach its freed state. */
		clear_bit(i, resctrl_x_mask);
	}
}
