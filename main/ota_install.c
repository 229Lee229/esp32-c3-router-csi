#include "ota_install.h"

#include <stdlib.h>
#include <string.h>
#include "esp_app_desc.h"
#include "esp_image_format.h"
#include "esp_ota_ops.h"
#include "mbedtls/sha256.h"
#include "sdkconfig.h"

#if !CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE || !CONFIG_PARTITION_TABLE_CUSTOM
#error "Web OTA needs partitions.csv and app rollback. See README for the first serial flash."
#endif

#define BLOCK_SIZE 4096

typedef struct {
    esp_image_header_t header;
    esp_image_segment_header_t first;
    esp_app_desc_t app;
} prefix_t;

_Static_assert(offsetof(prefix_t, app) == 32 && sizeof(prefix_t) == 288, "Unexpected IDF image layout");

void ota_hex(const uint8_t digest[32], char out[65])
{
    static const char digits[] = "0123456789abcdef";
    for (size_t i = 0; i < 32; ++i) {
        out[2 * i] = digits[digest[i] >> 4];
        out[2 * i + 1] = digits[digest[i] & 15];
    }
    out[64] = '\0';
}

static bool compatible(const prefix_t *p, size_t length)
{
    const esp_app_desc_t *running = esp_app_get_description();
    const char *v = p->app.version;
    if (p->header.magic != ESP_IMAGE_HEADER_MAGIC || p->header.chip_id != ESP_CHIP_ID_ESP32C3 ||
        p->header.segment_count < 1 || p->header.segment_count > ESP_IMAGE_MAX_SEGMENTS ||
        p->header.hash_appended != 1 || p->first.data_len < sizeof(p->app) ||
        p->first.data_len > length - offsetof(prefix_t, app) ||
        p->app.magic_word != ESP_APP_DESC_MAGIC_WORD ||
        memcmp(p->app.project_name, running->project_name, sizeof(p->app.project_name)) ||
        memcmp(v, "ota-", 4) || v[4] == 0) {
        return false;
    }
    for (size_t i = 4; i < sizeof(p->app.version); ++i) {
        char c = v[i];
        if (!c) {
            return true;
        }
        if (!(c >= '0' && c <= '9') && !(c >= 'A' && c <= 'Z') && !(c >= 'a' && c <= 'z') &&
            !(i > 4 && (c == '.' || c == '-' || c == '_'))) {
            return false;
        }
    }
    return false;
}

install_result_t ota_install(size_t length, const char *sha256, ota_reader_t reader, void *ctx)
{
    const esp_partition_t *running = esp_ota_get_running_partition();
    const esp_partition_t *slot = esp_ota_get_next_update_partition(NULL);
    if (!running || !slot || slot->address == running->address ||
        esp_ota_get_boot_partition() != running || esp_ota_get_app_partition_count() != 2) {
        return INSTALL_NO_SLOT;
    }
    if (length < sizeof(prefix_t) + 32 || length > slot->size) {
        return INSTALL_BAD_SIZE;
    }
    prefix_t prefix;
    if (!reader(ctx, (uint8_t *)&prefix, sizeof(prefix))) {
        return INSTALL_INTERRUPTED;
    }
    // Reject bootloaders, merged flash dumps and incompatible apps before erase.
    if (!compatible(&prefix, length)) {
        return INSTALL_BAD_HEADER;
    }

    uint8_t *block = malloc(BLOCK_SIZE);
    if (!block) {
        return INSTALL_IO_ERROR;
    }
    esp_ota_handle_t handle = 0;
    mbedtls_sha256_context hash;
    mbedtls_sha256_init(&hash);
    install_result_t result = INSTALL_IO_ERROR;
    if (mbedtls_sha256_starts(&hash, 0) != 0 ||
        esp_ota_begin(slot, OTA_WITH_SEQUENTIAL_WRITES, &handle) != ESP_OK) {
        goto done;
    }
    memcpy(block, &prefix, sizeof(prefix));
    size_t filled = sizeof(prefix);
    size_t remaining = length;
    while (remaining) {
        size_t n = remaining < BLOCK_SIZE ? remaining : BLOCK_SIZE;
        if (n > filled && !reader(ctx, block + filled, n - filled)) {
            result = INSTALL_INTERRUPTED;
            goto abort;
        }
        if (mbedtls_sha256_update(&hash, block, n) != 0 ||
            esp_ota_write(handle, block, n) != ESP_OK) {
            goto abort;
        }
        remaining -= n;
        filled = 0;
    }
    uint8_t digest[32];
    char actual[65];
    if (mbedtls_sha256_finish(&hash, digest) != 0) {
        goto abort;
    }
    ota_hex(digest, actual);
    if (strcmp(actual, sha256)) {
        result = INSTALL_HASH_MISMATCH;
        goto abort;
    }

    // esp_ota_end consumes the handle even when validation fails. IDF checks
    // the slot, so also enforce the exact image boundary of this transfer.
    const esp_partition_pos_t pos = {.offset = slot->address, .size = length};
    esp_image_metadata_t meta = {0};
    if (esp_ota_end(handle) != ESP_OK ||
        esp_image_verify(ESP_IMAGE_VERIFY, &pos, &meta) != ESP_OK ||
        meta.image_len != length) {
        result = INSTALL_INVALID_IMAGE;
        goto done;
    }
    result = esp_ota_set_boot_partition(slot) == ESP_OK ? INSTALL_OK : INSTALL_BOOT_ERROR;
    goto done;

abort:
    esp_ota_abort(handle);
done:
    mbedtls_sha256_free(&hash);
    free(block);
    return result;
}
