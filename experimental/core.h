/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Experimental features: the framework. Sync applies the features named by
 * EXPERIMENTAL=a,b and generates resctrl_compat/experimental_features.h (the
 * list) and resctrl_compat/experimental_headers.h (their feature.h files),
 * also when the list is empty. Each built feature stays off until the
 * experimental= module parameter names it.
 */
#ifndef _RESCTRL_X_CORE_H
#define _RESCTRL_X_CORE_H

#include <linux/types.h>
#include <resctrl_compat/experimental_features.h>

/* A feature's run-time hooks, defined with RESCTRL_X_DEFINE_FEATURE() in its directory. */
struct resctrl_x_feature {
	const char *name;
	/* Before upstream init, in the listed order. May fail the load. */
	int (*init)(void);
	/* Before upstream exit, in reverse order: stop deferred work. */
	void (*stop)(void);
	/* After the scheduler hooks are gone, in reverse order. */
	void (*exit)(void);
};

#define RESCTRL_X_DEFINE_FEATURE(_name, ...)				\
	const struct resctrl_x_feature resctrl_x_feature_##_name = {	\
		.name = #_name, __VA_ARGS__ }

#define RESCTRL_X_DECLARE(name) extern const struct resctrl_x_feature resctrl_x_feature_##name;
RESCTRL_X_FOR_EACH(RESCTRL_X_DECLARE)
#undef RESCTRL_X_DECLARE

enum resctrl_x_id {
#define RESCTRL_X_ID(name) RESCTRL_X_ID_##name,
	RESCTRL_X_FOR_EACH(RESCTRL_X_ID)
#undef RESCTRL_X_ID
	RESCTRL_X_NR,
};

bool __resctrl_x_enabled(enum resctrl_x_id id);
/*
 * Whether the built feature @name is enabled: experimental= named it, and its
 * init (if any) returned 0. It is false inside the feature's own init. Inside
 * a later feature's init, it is true for an earlier feature only if
 * experimental= also named it.
 */
#define resctrl_x_enabled(name) __resctrl_x_enabled(RESCTRL_X_ID_##name)

int resctrl_x_init(void);
void resctrl_x_stop(void);
void resctrl_x_exit(void);

/* Last: a feature.h can use the declarations above, for example in inline hooks. */
#include <resctrl_compat/experimental_headers.h>

#endif
