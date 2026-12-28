// SPDX-License-Identifier: GPL-2.0
/* An example feature to copy. The unit tests sync and compile it. */
#undef pr_fmt
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/moduleparam.h>
#include <linux/printk.h>

#include "../core.h"

static char *experimental_example_message = "hello";
module_param(experimental_example_message, charp, 0444);
MODULE_PARM_DESC(experimental_example_message, "Text the example feature logs.");

/*
 * A gated hook: a hook patch calls it from upstream code. Without
 * experimental=example it does nothing.
 */
void resctrl_x_example_hook(void)
{
	if (!resctrl_x_enabled(example))
		return;
	pr_info("example: hook: %s\n", experimental_example_message);
}

static int example_init(void)
{
	/* resctrl_x_enabled(example) is still false here. */
	pr_info("example: init\n");
	return 0;
}

static void example_exit(void)
{
	pr_info("example: exit\n");
}

RESCTRL_X_DEFINE_FEATURE(example, .init = example_init, .exit = example_exit);
