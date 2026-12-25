// QEMU only. Never flash this application to physical hardware.
#include <stdio.h>
#include <string.h>

#include "driver/uart.h"
#include "driver/uart_vfs.h"
#include "esp_efuse.h"
#include "esp_efuse_table.h"
#include "esp_event.h"
#include "esp_http_client.h"
#include "esp_image_format.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mbedtls/sha256.h"
#include "nvs_flash.h"
#include "ota_identity.h"
#include "ota_install.h"
#include "web_ota.h"

static void fail(int line, const char *condition)
{
    printf("OTA_TEST FAIL line %d: %s\n", line, condition);
    fflush(stdout);
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

#define CHECK(expr) do { if (!(expr)) fail(__LINE__, #expr); } while (0)

static void require_simulator(void)
{
    // Read only. The launcher supplies this marker in its simulated BLOCK3 file.
    static const char marker[] = "QEMU-OTA-TEST-v1";
    unsigned char field[sizeof(marker) - 1];
    CHECK(esp_efuse_read_field_blob(ESP_EFUSE_USER_DATA, field, sizeof(field) * 8) == ESP_OK);
    CHECK(memcmp(field, marker, sizeof(field)) == 0);
    CHECK(uart_driver_install(UART_NUM_0, 512, 0, 0, NULL, 0) == ESP_OK);
    uart_vfs_dev_use_driver(UART_NUM_0);
    puts("OTA_TEST READY");
    fflush(stdout);
    static const char command[] = "RUN-QEMU-OTA\n";
    for (size_t i = 0; i < sizeof(command) - 1; ++i) {
        unsigned char byte;
        CHECK(uart_read_bytes(UART_NUM_0, &byte, 1, pdMS_TO_TICKS(5000)) == 1);
        CHECK(byte == command[i]);
    }
}

typedef struct {
    const esp_partition_t *src;
    size_t image_len;
    size_t available;
    size_t offset;
    bool bad_header;
} stream_t;

static bool read_chunk(void *ctx, uint8_t *data, size_t count)
{
    stream_t *s = ctx;
    if (count > s->available - s->offset) {
        return false;
    }
    size_t n = s->image_len - s->offset;
    if (n > count) {
        n = count;
    }
    if (n) {
        CHECK(esp_partition_read(s->src, s->offset, data, n) == ESP_OK);
    }
    if (count > n) {
        memset(data + n, 0x5a, count - n);
    }
    if (s->bad_header && !s->offset) {
        data[0] = 0;
    }
    s->offset += count;
    return true;
}

static void stream_digest(stream_t stream, char hex[65])
{
    static uint8_t block[4096];
    uint8_t digest[32];
    mbedtls_sha256_context hash;
    mbedtls_sha256_init(&hash);
    CHECK(mbedtls_sha256_starts(&hash, 0) == 0);
    while (stream.offset < stream.available) {
        size_t n = stream.available - stream.offset;
        if (n > sizeof(block)) {
            n = sizeof(block);
        }
        CHECK(read_chunk(&stream, block, n));
        CHECK(mbedtls_sha256_update(&hash, block, n) == 0);
    }
    CHECK(mbedtls_sha256_finish(&hash, digest) == 0);
    mbedtls_sha256_free(&hash);
    ota_hex(digest, hex);
}

static void check_install(const char *name, stream_t stream, size_t declared,
                          const char *digest, install_result_t expected)
{
    const esp_partition_t *before = esp_ota_get_boot_partition();
    CHECK(before == stream.src);
    install_result_t actual = ota_install(declared, digest, read_chunk, &stream);
    if (actual != expected) {
        printf("case %s expected %d got %d\n", name, expected, actual);
    }
    CHECK(actual == expected);
    CHECK(esp_ota_get_boot_partition() == before);
    printf("OTA_TEST %s\n", name);
    fflush(stdout);
    vTaskDelay(1);
}

// The NIC is disconnected. Pin only this simulator's ephemeral certificate
// and talk to the actual embedded HTTPS server over the lwIP loopback.
static void test_https(stream_t stream, const char *digest)
{
    CHECK(nvs_flash_init() == ESP_OK);
    CHECK(esp_netif_init() == ESP_OK);
    CHECK(esp_event_loop_create_default() == ESP_OK);
    CHECK(web_ota_start() == ESP_OK);
    web_ota_check_boot(true);
    static ota_identity_t local;
    CHECK(ota_identity_load(&local) == ESP_OK);
    esp_http_client_config_t config = {
        .url = "https://127.0.0.1/",
        .cert_der = (const char *)local.cert,
        .cert_len = local.cert_len,
        .common_name = "esp32c3.local",
        .disable_auto_redirect = true,
        .timeout_ms = 20000,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    CHECK(client);
    const char *urls[] = {"https://127.0.0.1/", "https://127.0.0.1/firmware.js",
                          "https://127.0.0.1/app.js", "https://127.0.0.1/api/info"};
    static char buf[4096];
    for (int i = 0; i < 4; ++i) {
        CHECK(esp_http_client_set_url(client, urls[i]) == ESP_OK);
        CHECK(esp_http_client_open(client, 0) == ESP_OK);
        int64_t length = esp_http_client_fetch_headers(client);
        CHECK(esp_http_client_get_status_code(client) == 200);
        CHECK(length > 0);
        if (i == 3) {
            CHECK(length < sizeof(buf));
            CHECK(esp_http_client_read_response(client, buf, length) == length);
            buf[length] = 0;
            CHECK(strstr(buf, "\"slot\":\"ota_0\"") && strstr(buf, "\"next\":\"ota_1\""));
            CHECK(!strstr(buf, local.token));
        } else {
            CHECK(length > 1024);
            while (length > 0) {
                int n = esp_http_client_read(client, buf, length > sizeof(buf) ? sizeof(buf) : length);
                CHECK(n > 0);
                length -= n;
            }
        }
    }
    CHECK(esp_http_client_set_url(client, "https://127.0.0.1/api/update") == ESP_OK);
    CHECK(esp_http_client_set_method(client, HTTP_METHOD_POST) == ESP_OK);
    CHECK(esp_http_client_open(client, 0) == ESP_OK);
    int64_t length = esp_http_client_fetch_headers(client);
    CHECK(esp_http_client_get_status_code(client) == 403);
    CHECK(length > 0 && length < sizeof(buf));
    CHECK(esp_http_client_read_response(client, buf, length) == length);
    CHECK(esp_http_client_close(client) == ESP_OK);
    CHECK(!web_ota_busy() && esp_ota_get_boot_partition() == stream.src);
    puts("OTA_TEST HTTPS");
    CHECK(esp_http_client_set_header(client, "X-OTA-Key", local.token) == ESP_OK);
    CHECK(esp_http_client_set_header(client, "X-Image-SHA256", digest) == ESP_OK);
    CHECK(esp_http_client_set_header(client, "Content-Type", "application/octet-stream") == ESP_OK);
    CHECK(esp_http_client_open(client, stream.image_len) == ESP_OK);
    while (stream.offset < stream.image_len) {
        size_t n = stream.image_len - stream.offset;
        if (n > sizeof(buf)) {
            n = sizeof(buf);
        }
        CHECK(read_chunk(&stream, (uint8_t *)buf, n));
        CHECK(esp_http_client_write(client, buf, n) == n);
    }
    length = esp_http_client_fetch_headers(client);
    CHECK(esp_http_client_get_status_code(client) == 202);
    CHECK(length > 0 && length < sizeof(buf));
    CHECK(esp_http_client_read_response(client, buf, length) == length);
    buf[length] = 0;
    CHECK(!strcmp(buf, "{\"reboot\":true}"));
    CHECK(esp_http_client_cleanup(client) == ESP_OK);
    CHECK(web_ota_busy());
    CHECK(esp_ota_get_boot_partition() == esp_ota_get_next_update_partition(stream.src));
    puts("OTA_TEST INSTALLED");
}

static void run_cases(const esp_partition_t *src)
{
    const esp_partition_pos_t pos = {.offset = src->address, .size = src->size};
    esp_image_metadata_t meta = {0};
    CHECK(esp_image_verify(ESP_IMAGE_VERIFY, &pos, &meta) == ESP_OK);
    size_t n = meta.image_len;
    CHECK(n > 8192 && n < src->size);
    stream_t stream = {.src = src, .image_len = n, .available = n};
    char digest[65], modified[65];
    stream_digest(stream, digest);
    printf("OTA_TEST SOURCE %s\n", digest);

    stream.bad_header = true;
    check_install("BAD_HEADER", stream, n, digest, INSTALL_BAD_HEADER);
    stream.bad_header = false;
    memcpy(modified, digest, sizeof(modified));
    modified[0] = digest[0] == '0' ? '1' : '0';
    check_install("BAD_SHA", stream, n, modified, INSTALL_HASH_MISMATCH);
    stream.available = n / 2;
    check_install("SHORT_READ", stream, n, digest, INSTALL_INTERRUPTED);

    // Supply the correct transport digest even for the malformed images.
    stream.available = n - 1;
    stream_digest(stream, modified);
    check_install("TRUNCATED", stream, n - 1, modified, INSTALL_INVALID_IMAGE);
    stream.available = n + 1;
    stream_digest(stream, modified);
    check_install("TRAILING", stream, n + 1, modified, INSTALL_INVALID_IMAGE);
    stream.available = n;
    test_https(stream, digest);
}

static void reboot(void)
{
    fflush(stdout);
    CHECK(uart_wait_tx_done(UART_NUM_0, pdMS_TO_TICKS(1000)) == ESP_OK);
    esp_restart();
}

void app_main(void)
{
    require_simulator();
    const esp_partition_t *running = esp_ota_get_running_partition();
    CHECK(running && running == esp_ota_get_boot_partition());
    const esp_partition_t *other = esp_ota_get_next_update_partition(running);
    CHECK(other && esp_ota_get_app_partition_count() == 2);
    esp_ota_img_states_t state;
    CHECK(esp_ota_get_state_partition(running, &state) == ESP_OK);
    if (running->subtype == ESP_PARTITION_SUBTYPE_APP_OTA_1) {
        CHECK(state == ESP_OTA_IMG_PENDING_VERIFY);
        puts("OTA_TEST PENDING_VERIFY");
        reboot();  // Deliberately omit esp_ota_mark_app_valid_cancel_rollback().
        return;
    }
    CHECK(running->subtype == ESP_PARTITION_SUBTYPE_APP_OTA_0);
    CHECK(other->subtype == ESP_PARTITION_SUBTYPE_APP_OTA_1);
    CHECK(state == ESP_OTA_IMG_VALID);
    esp_err_t err = esp_ota_get_state_partition(other, &state);
    if (err == ESP_ERR_NOT_FOUND) {
        run_cases(running);
        CHECK(esp_ota_get_state_partition(other, &state) == ESP_OK);
        CHECK(state == ESP_OTA_IMG_NEW);
        puts("OTA_TEST NEW");
        reboot();
        return;
    }
    CHECK(err == ESP_OK && state == ESP_OTA_IMG_ABORTED);
    CHECK(esp_ota_get_last_invalid_partition() == other);
    puts("OTA_TEST PASS ROLLBACK ota_1 ABORTED ota_0 VALID");
    fflush(stdout);
}
