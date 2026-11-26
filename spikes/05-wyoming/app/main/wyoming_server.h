// SPDX-License-Identifier: Apache-2.0
/* Spike S5, stage 2 (plan 01-14): the device side Wyoming listener. */
#pragma once

#include "esp_err.h"

/* Needs an IP address (spike_wifi_start). Opens the TCP listener on WYO_PORT, starts the tasks and
 * advertises `_wyoming._tcp` under the instance name WYO_NAME. Call once. */
esp_err_t wyoming_server_start(void);

/* One `WYOSPIKE event=stats ...` line with the counters. */
void wyoming_server_log_stats(void);
