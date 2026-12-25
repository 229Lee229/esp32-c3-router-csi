#include <inttypes.h>
#include <stdbool.h>

#include "board.h"
#include "esp_err.h"
#include "esp_flash.h"
#include "esp_log.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"
#include "router_csi.h"
#include "web_ota.h"

#ifdef CONFIG_CSI_UART_DIAGNOSTIC
static const char *TAG = "ESP32-C3-CSI";

static void stm32_uart_init(void)
{
    const uart_config_t config = {
        .baud_rate = CONFIG_CSI_STM32_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };

    ESP_ERROR_CHECK(uart_driver_install(STM32_UART, 2048, 0, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(STM32_UART, &config));
    ESP_ERROR_CHECK(uart_set_pin(STM32_UART, STM32_UART_TX, STM32_UART_RX,
                                 UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
    ESP_ERROR_CHECK(gpio_set_pull_mode(STM32_UART_RX, GPIO_PULLUP_ONLY));
}

static void run_uart_diagnostic(void)
{
    uint32_t flash_bytes;
    ESP_ERROR_CHECK(esp_flash_get_physical_size(NULL, &flash_bytes));
    ESP_LOGI(TAG, "ESP32-C3 | ESP-IDF %s | Flash %" PRIu32 " MiB",
             esp_get_idf_version(), flash_bytes / (1024U * 1024U));

    stm32_uart_init();
    ESP_LOGI(TAG, "UART1 ready: RX=GPIO%d TX=GPIO%d %d 8N1",
             STM32_UART_RX, STM32_UART_TX, CONFIG_CSI_STM32_BAUD);

    uint8_t buffer[256];
    uint64_t received = 0;
    TickType_t last_report = xTaskGetTickCount();
    while (true) {
        int count = uart_read_bytes(STM32_UART, buffer, sizeof(buffer), pdMS_TO_TICKS(100));
        if (count < 0) {
            ESP_LOGE(TAG, "UART1 read failed");
            vTaskDelay(pdMS_TO_TICKS(1000));
            continue;
        }
        // No protocol assumed. A read may contain a partial frame or multiple frames.
        received += (uint64_t)count;

        TickType_t now = xTaskGetTickCount();
        if (now - last_report >= pdMS_TO_TICKS(5000)) {
            ESP_LOGI(TAG, "Running | UART1 RX total: %" PRIu64 " bytes", received);
            last_report = now;
        }
    }
}
#endif

void app_main(void)
{
#ifdef CONFIG_CSI_UART_DIAGNOSTIC
    // UART-only images must not strand a remote upgrade without the web server.
    web_ota_check_boot(false);
    run_uart_diagnostic();
#else
    router_csi_run();
#endif
}
