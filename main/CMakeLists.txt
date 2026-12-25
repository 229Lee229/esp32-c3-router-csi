idf_component_register(SRCS "app_main.c" "router_csi.c" "provision.c"
                            "web_ota.c" "ota_install.c" "ota_identity.c"
                       INCLUDE_DIRS "."
                       EMBED_TXTFILES "web/index.html" "web/firmware.js" "web/app.js"
                       PRIV_REQUIRES esp_driver_uart esp_driver_gpio spi_flash
                                     esp_wifi esp_event esp_netif esp_timer nvs_flash lwip mbedtls
                                     esp_https_server esp_http_server app_update bootloader_support
                                     esp_app_format esp_partition esp_hw_support)
