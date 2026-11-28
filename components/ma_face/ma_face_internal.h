#pragma once

#include "esp_err.h"

/** Skip mode: start the stub baseline producer. D-08 mode: no-op. */
esp_err_t ma_face_baseline_start(void);
