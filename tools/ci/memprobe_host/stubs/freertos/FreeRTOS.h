/* Host stand-in: a critical section is a counter, so the harness can check it is balanced
 * and never held across a heap call or a print. */
#pragma once
typedef struct { int unused; } portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED {0}
extern int ma_host_critical_depth;
#define portENTER_CRITICAL(m) do { (void)(m); ma_host_critical_depth++; } while (0)
#define portEXIT_CRITICAL(m) do { (void)(m); ma_host_critical_depth--; } while (0)
