#include "router_csi.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "driver/uart.h"
#include "driver/uart_vfs.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "mbedtls/base64.h"
#include "mbedtls/platform_util.h"
#include "nvs_flash.h"
#include "ping/ping_sock.h"
#include "provision.h"
#include "web_ota.h"

#define LLTF_BYTES 128
#define REPORT_US 2000000
#define MIN_FRAME_US 10000  // Cap output at 100 Hz even on a busy AP.

typedef struct {
    uint32_t seq;
    int64_t time_us;
    int8_t rssi;
    uint8_t channel;
    bool invalid;
    uint8_t iq[LLTF_BYTES];
} sample_t;

typedef struct {
    bool online;
    uint32_t gateway;
    uint8_t bssid[6];
} link_t;

static QueueHandle_t samples;
static QueueHandle_t links;
static portMUX_TYPE filter_lock = portMUX_INITIALIZER_UNLOCKED;
static link_t filter;

// Runs in the Wi-Fi task. The driver owns info and its buffer until we return.
static void receive_csi(void *ctx, wifi_csi_info_t *info)
{
    static uint32_t seq;
    static int64_t next_us;
    if (!info || !info->buf || info->len != LLTF_BYTES) {
        return;
    }
    int64_t now = esp_timer_get_time();
    if (now < next_us) {
        return;
    }
    portENTER_CRITICAL(&filter_lock);
    bool match = filter.online && !memcmp(info->mac, filter.bssid, sizeof(filter.bssid));
    portEXIT_CRITICAL(&filter_lock);
    if (!match) {
        return;
    }
    next_us = now + MIN_FRAME_US;
    sample_t sample = {
        .seq = seq++,
        .time_us = now,
        .rssi = info->rx_ctrl.rssi,
        .channel = info->rx_ctrl.channel,
        .invalid = info->first_word_invalid,
    };
    memcpy(sample.iq, info->buf, sizeof(sample.iq));
    xQueueSend(samples, &sample, 0);  // Sequence gaps expose a full queue.
}

static void send_sample(const sample_t *sample)
{
    unsigned char encoded[4 * ((LLTF_BYTES + 2) / 3) + 1];
    size_t len;
    if (mbedtls_base64_encode(encoded, sizeof(encoded), &len,
                              sample->iq, sizeof(sample->iq)) == 0) {
        printf("CSI1,%" PRIu32 ",%" PRId64 ",%d,%u,%u,%u,%s\n",
               sample->seq, sample->time_us, (int)sample->rssi,
               (unsigned)sample->channel, (unsigned)sample->invalid,
               (unsigned)sizeof(sample->iq), (char *)encoded);
    }
}

// Both events run on the default event loop. Only the newest state matters.
static void link_changed(void *ctx, esp_event_base_t base, int32_t id, void *data)
{
    link_t link = {0};
    if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        const ip_event_got_ip_t *ip = data;
        wifi_ap_record_t ap;
        if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
            link.online = true;
            link.gateway = ip->ip_info.gw.addr;
            memcpy(link.bssid, ap.bssid, sizeof(link.bssid));
        }
    }
    xQueueOverwrite(links, &link);
}

static void start_wifi(wifi_config_t *config)
{
    esp_log_level_set("wifi", ESP_LOG_ERROR);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    ESP_ERROR_CHECK(esp_netif_create_default_wifi_sta() ? ESP_OK : ESP_FAIL);
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED,
                                               link_changed, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP,
                                               link_changed, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    config->sta.threshold.authmode = config->sta.password[0] ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, config));
    mbedtls_platform_zeroize(config, sizeof(*config));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20));
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
}

static void enable_csi(void)
{
    wifi_csi_config_t csi = {
        .lltf_en = true,
        .htltf_en = false,
        .stbc_htltf2_en = false,
        .ltf_merge_en = false,
        .channel_filter_en = false,
        .manu_scale = true,
        .shift = 1,
    };
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&csi));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(receive_csi, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));
}

static esp_ping_handle_t ping_gateway(uint32_t addr)
{
    if (!addr) {
        return NULL;
    }
    esp_ping_config_t config = ESP_PING_DEFAULT_CONFIG();
    ip_addr_set_ip4_u32(&config.target_addr, addr);
    config.count = ESP_PING_COUNT_INFINITE;
    config.interval_ms = CONFIG_ROUTER_PING_INTERVAL_MS;
    config.timeout_ms = 150;
    config.data_size = 32;
    esp_ping_callbacks_t callbacks = {0};
    esp_ping_handle_t handle = NULL;
    if (esp_ping_new_session(&config, &callbacks, &handle) != ESP_OK) {
        return NULL;
    }
    if (esp_ping_start(handle) != ESP_OK) {
        esp_ping_delete_session(handle);
        return NULL;
    }
    return handle;
}

void router_csi_run(void)
{
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, 1024, 2048, 0, NULL, 0));
    uart_vfs_dev_use_driver(UART_NUM_0);
    ESP_ERROR_CHECK(nvs_flash_init());  // Never auto-erase an existing NVS partition.
    wifi_config_t config = {0};
    if (!provision_load(&config)) {
        web_ota_check_boot(false);
        int64_t report = 0;
        for (;;) {
            provision_poll();
            if (esp_timer_get_time() >= report) {
                puts("STAT,NEED_WIFI");
                report = esp_timer_get_time() + REPORT_US;
            }
            vTaskDelay(pdMS_TO_TICKS(20));
        }
    }

    samples = xQueueCreate(16, sizeof(sample_t));
    links = xQueueCreate(1, sizeof(link_t));
    ESP_ERROR_CHECK(samples && links ? ESP_OK : ESP_ERR_NO_MEM);
    start_wifi(&config);
    // Local health check. Do not roll back solely because the AP is offline.
    bool web_ready = web_ota_start() == ESP_OK;
    web_ota_check_boot(web_ready);

    esp_ping_handle_t ping = NULL;
    int64_t retry_us = 0, report_us = 0, last_sample_us = 0;
    uint32_t gateway = 0;
    bool online = false;
    for (;;) {
        provision_poll();
        web_ota_poll();
        int64_t now = esp_timer_get_time();
        link_t link;
        if (xQueueReceive(links, &link, 0) == pdTRUE) {
            if (online) {
                ESP_ERROR_CHECK(esp_wifi_set_csi(false));
            }
            if (ping) {
                esp_ping_stop(ping);
                esp_ping_delete_session(ping);
                ping = NULL;
            }
            portENTER_CRITICAL(&filter_lock);
            filter = link;
            portEXIT_CRITICAL(&filter_lock);
            xQueueReset(samples);
            online = link.online;
            web_ota_set_online(online);
            gateway = link.gateway;
            if (online) {
                enable_csi();
            }
            retry_us = online ? now : now + REPORT_US;
            last_sample_us = now;
            report_us = 0;
        }
        if (online && !ping && gateway && now >= retry_us) {
            ping = ping_gateway(gateway);
            retry_us = now + REPORT_US;
        } else if (!online && now >= retry_us) {
            // A successful call schedules an asynchronous connection attempt.
            retry_us = esp_wifi_connect() == ESP_OK ? INT64_MAX : now + REPORT_US;
        }
        if (now >= report_us) {
            puts(!online ? "STAT,CONNECTING" :
                 now - last_sample_us >= REPORT_US ? "STAT,NO_CSI" : "STAT,ONLINE");
            report_us = now + REPORT_US;
        }
        sample_t sample;
        if (xQueueReceive(samples, &sample, pdMS_TO_TICKS(20)) == pdTRUE && !web_ota_busy()) {
            last_sample_us = sample.time_us;
            send_sample(&sample);
        }
    }
}
