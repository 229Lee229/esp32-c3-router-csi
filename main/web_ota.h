#pragma once

#include <stdbool.h>
#include "esp_err.h"

esp_err_t web_ota_start(void);
void web_ota_check_boot(bool healthy);
void web_ota_set_online(bool online);
void web_ota_serial_info(void);
// Serialize Flash writes and pending reboots across J3 and HTTPS.
bool web_ota_claim(void);
void web_ota_release(void);
bool web_ota_busy(void);
void web_ota_poll(void);
