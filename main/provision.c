#include "provision.h"
#include "web_ota.h"

#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "driver/uart.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "mbedtls/base64.h"
#include "mbedtls/platform_util.h"
#include "nvs.h"

#define WIFI_NAMESPACE "csi_wifi"
#define WIFI_KEY       "credentials_v1"
#define WIFI_PREFIX    "WIFI1,"

typedef struct {
    uint8_t ssid_len;
    uint8_t password_len;
    uint8_t ssid[32];
    uint8_t password[63];
} credentials_t;

static bool valid_credentials(const credentials_t *c)
{
    return c->ssid_len > 0 && c->ssid_len <= sizeof(c->ssid) &&
           (c->password_len == 0 || c->password_len >= 8) &&
           c->password_len <= sizeof(c->password) &&
           !memchr(c->ssid, 0, c->ssid_len) &&
           !memchr(c->password, 0, c->password_len);
}

bool provision_load(wifi_config_t *out)
{
    nvs_handle_t handle;
    if (!out || nvs_open(WIFI_NAMESPACE, NVS_READONLY, &handle) != ESP_OK) {
        return false;
    }
    credentials_t c;
    size_t len = sizeof(c);
    esp_err_t err = nvs_get_blob(handle, WIFI_KEY, &c, &len);
    nvs_close(handle);
    bool ok = err == ESP_OK && len == sizeof(c) && valid_credentials(&c);
    if (ok) {
        memset(out->sta.ssid, 0, sizeof(out->sta.ssid));
        memset(out->sta.password, 0, sizeof(out->sta.password));
        memcpy(out->sta.ssid, c.ssid, c.ssid_len);
        memcpy(out->sta.password, c.password, c.password_len);
    }
    mbedtls_platform_zeroize(&c, sizeof(c));
    return ok;
}

static bool save_credentials(const credentials_t *c)
{
    nvs_handle_t handle;
    if (nvs_open(WIFI_NAMESPACE, NVS_READWRITE, &handle) != ESP_OK) {
        return false;
    }
    esp_err_t err = nvs_set_blob(handle, WIFI_KEY, c, sizeof(*c));
    if (err == ESP_OK) {
        err = nvs_commit(handle);
    }
    nvs_close(handle);
    return err == ESP_OK;
}

static bool parse_and_save(const uint8_t *line, size_t len)
{
    const size_t prefix_len = sizeof(WIFI_PREFIX) - 1;
    if (len <= prefix_len || memcmp(line, WIFI_PREFIX, prefix_len) ||
        memchr(line, ' ', len)) {
        return false;
    }
    const uint8_t *ssid = line + prefix_len;
    const uint8_t *sep = memchr(ssid, ',', len - prefix_len);
    if (!sep) {
        return false;
    }
    const uint8_t *password = sep + 1;
    size_t name_chars = sep - ssid;
    size_t key_chars = line + len - password;
    if (!name_chars || name_chars > 44 || key_chars > 84 ||
        name_chars % 4 || key_chars % 4 || memchr(line, '\r', len)) {
        return false;
    }
    credentials_t c = {0};
    size_t ssid_len, password_len;
    bool ok = mbedtls_base64_decode(c.ssid, sizeof(c.ssid), &ssid_len,
                                    ssid, name_chars) == 0 &&
              mbedtls_base64_decode(c.password, sizeof(c.password), &password_len,
                                    password, key_chars) == 0;
    if (ok) {
        c.ssid_len = (uint8_t)ssid_len;
        c.password_len = (uint8_t)password_len;
        ok = valid_credentials(&c) && save_credentials(&c);
    }
    mbedtls_platform_zeroize(&c, sizeof(c));
    return ok;
}

void provision_poll(void)
{
    // Prefix, Base64 SSID, separator, Base64 password and optional CR.
    static uint8_t line[sizeof(WIFI_PREFIX) - 1 + 44 + 1 + 84 + 1];
    static size_t used;
    static bool overflow;
    uint8_t chunk[160];
    int count = uart_read_bytes(UART_NUM_0, chunk, sizeof(chunk), 0);
    if (count <= 0) {
        return;
    }
    for (int i = 0; i < count; ++i) {
        if (chunk[i] != '\n') {
            if (used < sizeof(line)) {
                line[used++] = chunk[i];
            } else {
                overflow = true;  // Discard the entire line through the next LF.
            }
            continue;
        }
        if (used && line[used - 1] == '\r') {
            --used;
        }
        if (!used) {
            continue;  // Empty synchronization line.
        }
        if (!overflow && used == sizeof("OTA1,INFO") - 1 && !memcmp(line, "OTA1,INFO", used)) {
            web_ota_serial_info();
            used = 0;
            continue;
        }
        bool claimed = !overflow && web_ota_claim();
        bool ok = claimed && parse_and_save(line, used);
        if (claimed && !ok) {
            web_ota_release();
        }
        mbedtls_platform_zeroize(line, sizeof(line));
        used = 0;
        overflow = false;
        puts(ok ? "WIFI1,OK" : "WIFI1,ERR");
        fflush(stdout);
        if (ok) {
            mbedtls_platform_zeroize(chunk, sizeof(chunk));
            uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(500));
            esp_restart();
        }
    }
    mbedtls_platform_zeroize(chunk, sizeof(chunk));
}
