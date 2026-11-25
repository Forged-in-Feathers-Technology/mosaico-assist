/*
 * spike_base: what every device spike app shares (plan 01-20, D-12, D-08).
 *
 *   void app_main(void)
 *   {
 *       spike_base_start("mything");          // Iris up, image confirmed, memory marks
 *       spike_log_step("ready", "...");       // prints:  SPIKE mything ready ...
 *       if (spike_wifi_start() == ESP_OK) {   // station from the board's own NVS
 *           spike_config_t cfg;
 *           if (spike_wait_config(&cfg) == ESP_OK) { ... use cfg, it lives in RAM only ... }
 *       }
 *   }
 *
 * Rules the component keeps for the app:
 *  - the application NVS partition (`nvs`) is initialised, never erased and never written;
 *  - the Wi-Fi SSID and password are read from NVS namespace `app` (keys `wifi_ssid`,
 *    `wifi_password`), handed to the driver and wiped; they are never logged;
 *  - nothing from the provisioning exchange is logged, stored in flash or compiled in.
 *
 * Log lines start with `SPIKE <name> <step>`. Memory marks are `MAMEM` lines labelled
 * `<name>.<label>` (tools/ci/parse_mem.py reads them).
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"
#include "spike_prov.h"

#ifdef __cplusplus
extern "C" {
#endif

/* TCP port of the provisioning listener. */
#define SPIKE_PROV_PORT 7777

/* Start a spike: remember `name` (letters, digits, '_' and '-', cut at 15), count early
 * crashes, initialise the existing nvs partition without erasing it, start ESP-Iris, wait
 * for USB to settle, confirm the image (spike_mark_healthy) and print the first marks.
 * Returns ESP_OK, or the error of the NVS initialisation (the spike is still running and
 * confirmed in that case; Wi-Fi will then be unavailable). Call once, first in app_main. */
esp_err_t spike_base_start(const char *name);

/* Confirm the running image so the bootloader does not roll it back. Follows
 * main/app_recovery.c: blank otadata means a native first install and nothing to confirm. */
esp_err_t spike_mark_healthy(void);

/* One line, `SPIKE <name> <step>[ <formatted text>]`. Never pass a secret or a value that
 * came from the provisioning exchange. */
void spike_log_step(const char *step, const char *fmt, ...) __attribute__((format(printf, 2, 3)));

/* Print a MAMEM line labelled `<name>.<label>`. */
void spike_mark(const char *label);

/* Wi-Fi station with the credentials in NVS namespace `app`, blocking until an address is
 * obtained or SPIKE_WIFI_TIMEOUT_S passed. ESP_ERR_NOT_FOUND when no SSID is stored,
 * ESP_ERR_TIMEOUT when no address arrived. Logs the RSSI and that it connected, nothing else
 * about the network except the address the provisioning host needs. Idempotent. */
esp_err_t spike_wifi_start(void);

/* The one-shot provisioning exchange (D-08). Needs Wi-Fi (spike_wifi_start). Prints a
 * random 6-digit nonce on the console, listens on SPIKE_PROV_PORT for at most
 * SPIKE_PROV_WINDOW_S seconds and at most three connections, reads one JSON line, requires
 * the nonce in it, fills `out` and closes the socket. A second call, also after a failure or a
 * timeout, returns ESP_ERR_INVALID_STATE (reboot to arm it again). Returns ESP_OK,
 * ESP_ERR_TIMEOUT (nobody provisioned in time) or ESP_FAIL (every attempt was refused). On
 * anything but ESP_OK `out` is all zero. `out` is the caller's RAM and is never copied. */
esp_err_t spike_wait_config(spike_config_t *out);

#ifdef __cplusplus
}
#endif
