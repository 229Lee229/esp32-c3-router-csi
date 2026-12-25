#include "web_ota.h"

#include <inttypes.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include "esp_app_desc.h"
#include "esp_https_server.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mbedtls/constant_time.h"
#include "mbedtls/platform_util.h"
#include "ota_identity.h"
#include "ota_install.h"

static const char *TAG = "web_ota";
static ota_identity_t identity;
static httpd_handle_t server;
static char address[32];
static char info[384];
static atomic_bool busy;
static atomic_bool reboot_requested;
static atomic_bool ready;

extern const char index_html[] asm("_binary_index_html_start");
extern const char firmware_js[] asm("_binary_firmware_js_start");
extern const char app_js[] asm("_binary_app_js_start");

static void headers(httpd_req_t *req, const char *type)
{
    httpd_resp_set_type(req, type);
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    httpd_resp_set_hdr(req, "X-Content-Type-Options", "nosniff");
    httpd_resp_set_hdr(req, "Referrer-Policy", "no-referrer");
    httpd_resp_set_hdr(req, "Content-Security-Policy",
                       "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'");
}

static esp_err_t resource(httpd_req_t *req)
{
    const char *content = req->user_ctx;
    const char *type = content == index_html ? "text/html; charset=utf-8" :
                       content == info ? "application/json" : "text/javascript; charset=utf-8";
    headers(req, type);
    return httpd_resp_sendstr(req, content);
}

static esp_err_t reject(httpd_req_t *req, const char *status, const char *reason)
{
    headers(req, "text/plain; charset=utf-8");
    httpd_resp_set_status(req, status);
    httpd_resp_set_hdr(req, "Connection", "close");
    httpd_resp_sendstr(req, reason);
    // A rejected request may still have unread bytes on the socket.
    return ESP_FAIL;
}

static bool authorized(httpd_req_t *req)
{
    char key[33] = {0};
    bool match = httpd_req_get_hdr_value_len(req, "X-OTA-Key") == sizeof(key) - 1 &&
                 httpd_req_get_hdr_value_str(req, "X-OTA-Key", key, sizeof(key)) == ESP_OK &&
                 mbedtls_ct_memcmp(key, identity.token, sizeof(key) - 1) == 0;
    mbedtls_platform_zeroize(key, sizeof(key));
    return match;
}

typedef struct {
    httpd_req_t *req;
    int64_t deadline;
} upload_t;

static bool read_exact(void *ctx, uint8_t *buf, size_t length)
{
    upload_t *up = ctx;
    while (length) {
        if (esp_timer_get_time() > up->deadline) {
            return false;
        }
        int got = httpd_req_recv(up->req, (char *)buf, length);
        if (got <= 0) {
            return false;
        }
        buf += got;
        length -= got;
    }
    return true;
}

static esp_err_t update(httpd_req_t *req)
{
    if (!authorized(req)) {
        return reject(req, "403 Forbidden", "管理密钥不正确，请从 J3 重新读取。");
    }
    char type[40], sha[65];
    if (httpd_req_get_hdr_value_str(req, "Content-Type", type, sizeof(type)) != ESP_OK ||
        strcmp(type, "application/octet-stream") ||
        httpd_req_get_hdr_value_str(req, "X-Image-SHA256", sha, sizeof(sha)) != ESP_OK ||
        strlen(sha) != 64 || strspn(sha, "0123456789abcdef") != 64) {
        return reject(req, "400 Bad Request", "需要应用镜像和完整的 SHA-256 摘要。");
    }
    if (!atomic_load(&ready) || !web_ota_claim()) {
        return reject(req, "409 Conflict", "设备忙或正在重启，请稍后刷新。");
    }
    upload_t upload = {.req = req, .deadline = esp_timer_get_time() + 180000000};
    install_result_t rc = ota_install(req->content_len, sha, read_exact, &upload);
    if (rc == INSTALL_OK) {
        headers(req, "application/json");
        httpd_resp_set_status(req, "202 Accepted");
        httpd_resp_set_hdr(req, "Connection", "close");
        esp_err_t sent = httpd_resp_sendstr(req, "{\"reboot\":true}");
        atomic_store(&reboot_requested, true);
        return sent;
    }
    web_ota_release();
    switch (rc) {
    case INSTALL_NO_SLOT:
        return reject(req, "409 Conflict", "没有可写的备用分区，请检查分区表和启动状态。");
    case INSTALL_BAD_SIZE:
        return reject(req, "413 Content Too Large", "文件长度不在分区允许范围内。");
    case INSTALL_BAD_HEADER:
        return reject(req, "422 Unprocessable Content", "芯片、工程或 OTA 版本标记不匹配。");
    case INSTALL_INTERRUPTED:
        return reject(req, "408 Request Timeout", "传输中断，未切换启动分区。");
    case INSTALL_HASH_MISMATCH:
        return reject(req, "422 Unprocessable Content", "传输摘要不一致，未切换启动分区。");
    case INSTALL_INVALID_IMAGE:
        return reject(req, "422 Unprocessable Content", "应用镜像未通过设备校验。");
    case INSTALL_BOOT_ERROR:
        return reject(req, "500 Internal Server Error", "无法设置启动分区，请检查设备。");
    default:
        return reject(req, "500 Internal Server Error", "写入失败，请检查供电和 Flash。");
    }
}

esp_err_t web_ota_start(void)
{
    const esp_partition_t *running = esp_ota_get_running_partition();
    const esp_partition_t *next = esp_ota_get_next_update_partition(NULL);
    uint8_t digest[32];
    char image[65];
    if (!running || !next || running == next || esp_ota_get_app_partition_count() != 2 ||
        esp_partition_get_sha256(running, digest) != ESP_OK) {
        ESP_LOGE(TAG, "Invalid OTA layout or running image");
        return ESP_ERR_INVALID_STATE;
    }
    ota_hex(digest, image);
    esp_err_t err = ota_identity_load(&identity);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "Cannot load HTTPS identity (%s)", esp_err_to_name(err));
        return err;
    }
    const esp_app_desc_t *app = esp_app_get_description();
    snprintf(info, sizeof(info),
             "{\"project\":\"%.31s\",\"version\":\"%.31s\",\"slot\":\"%.16s\","
             "\"next\":\"%.16s\",\"limit\":%" PRIu32 ",\"image\":\"%s\",\"boot\":\"%08" PRIx32 "\"}",
             app->project_name, app->version, running->label, next->label, next->size, image, esp_random());
    httpd_ssl_config_t cfg = HTTPD_SSL_CONFIG_DEFAULT();
    cfg.servercert = identity.cert;
    cfg.servercert_len = identity.cert_len;
    cfg.prvtkey_pem = identity.key;
    cfg.prvtkey_len = identity.key_len;
    cfg.httpd.max_open_sockets = 2;
    cfg.httpd.lru_purge_enable = true;
    cfg.httpd.recv_wait_timeout = 12;
    cfg.httpd.stack_size = 12288;
    err = httpd_ssl_start(&server, &cfg);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "HTTPS startup failed (%s)", esp_err_to_name(err));
        return err;
    }
    const httpd_uri_t routes[] = {
        {.uri = "/", .method = HTTP_GET, .handler = resource, .user_ctx = (void *)index_html},
        {.uri = "/firmware.js", .method = HTTP_GET, .handler = resource, .user_ctx = (void *)firmware_js},
        {.uri = "/app.js", .method = HTTP_GET, .handler = resource, .user_ctx = (void *)app_js},
        {.uri = "/api/info", .method = HTTP_GET, .handler = resource, .user_ctx = info},
        {.uri = "/api/update", .method = HTTP_POST, .handler = update},
    };
    for (size_t i = 0; i < sizeof(routes) / sizeof(routes[0]); ++i) {
        err = httpd_register_uri_handler(server, &routes[i]);
        if (err != ESP_OK) {
            httpd_ssl_stop(server);
            server = NULL;
            return err;
        }
    }
    return ESP_OK;
}

void web_ota_check_boot(bool healthy)
{
    const esp_partition_t *running = esp_ota_get_running_partition();
    esp_ota_img_states_t state;
    if (running && esp_ota_get_state_partition(running, &state) == ESP_OK &&
        state == ESP_OTA_IMG_PENDING_VERIFY) {
        if (!healthy || esp_ota_mark_app_valid_cancel_rollback() != ESP_OK) {
            ESP_LOGE(TAG, "New image failed the local health check, requesting rollback");
            esp_ota_mark_app_invalid_rollback_and_reboot();
            esp_restart();
        }
    }
    atomic_store(&ready, healthy);
}

void web_ota_set_online(bool online)
{
    address[0] = '\0';
    esp_netif_ip_info_t ip;
    esp_netif_t *sta = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    if (online && atomic_load(&ready) && sta &&
        esp_netif_get_ip_info(sta, &ip) == ESP_OK && ip.ip.addr) {
        snprintf(address, sizeof(address), "https://" IPSTR, IP2STR(&ip.ip));
        printf("OTA1,URL,%s\n", address);
    }
}

void web_ota_serial_info(void)
{
    // Only an explicit request on the physical J3 console reveals the secret.
    if (address[0]) {
        printf("OTA1,INFO,%s,%s,%s\n", address, identity.token, identity.fingerprint);
    } else {
        puts("OTA1,OFFLINE");
    }
}

bool web_ota_claim(void)
{
    return !atomic_exchange(&busy, true);
}

void web_ota_release(void)
{
    atomic_store(&busy, false);
}

bool web_ota_busy(void)
{
    return atomic_load(&busy);
}

void web_ota_poll(void)
{
    if (atomic_load(&reboot_requested)) {
        vTaskDelay(pdMS_TO_TICKS(1500));
        esp_restart();
    }
}
