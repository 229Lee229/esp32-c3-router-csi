#pragma once

#include <stdbool.h>
#include "esp_wifi.h"

// Call after NVS initialization, before configuring the station.
bool provision_load(wifi_config_t *out);

// Call from one task after installing the UART0 driver.
void provision_poll(void);
