#pragma once

#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>

typedef bool (*ota_reader_t)(void *ctx, uint8_t *data, size_t count);

typedef enum {
    INSTALL_OK,
    INSTALL_NO_SLOT,
    INSTALL_BAD_SIZE,
    INSTALL_BAD_HEADER,
    INSTALL_INTERRUPTED,
    INSTALL_IO_ERROR,
    INSTALL_HASH_MISMATCH,
    INSTALL_INVALID_IMAGE,
    INSTALL_BOOT_ERROR,
} install_result_t;

// Reader must deliver exactly count bytes or return false. No reboot here.
install_result_t ota_install(size_t length, const char *sha256, ota_reader_t reader, void *ctx);
void ota_hex(const uint8_t digest[32], char out[65]);
