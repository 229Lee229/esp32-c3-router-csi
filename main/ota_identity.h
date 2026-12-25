#pragma once

#include <stddef.h>

#include "esp_err.h"

typedef struct {
    unsigned char cert[1024];
    size_t cert_len;
    unsigned char key[256];
    size_t key_len;
    char token[33];
    char fingerprint[65];
} ota_identity_t;

// Call from one task after NVS initialization and Wi-Fi startup (RF entropy).
// cert and key contain DER bytes. Only the two hex strings are NUL-terminated.
esp_err_t ota_identity_load(ota_identity_t *out);
