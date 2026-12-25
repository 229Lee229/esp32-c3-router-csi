idf_component_register(SRCS "test_ota.c" "../../../main/ota_install.c"
                            "../../../main/ota_identity.c" "../../../main/web_ota.c"
                       INCLUDE_DIRS "../../../main"
                       EMBED_TXTFILES "../../../main/web/index.html" "../../../main/web/app.js"
                                      "../../../main/web/firmware.js"
                       PRIV_REQUIRES app_update bootloader_support esp_partition
                                     esp_https_server esp_http_server esp_http_client
                                     nvs_flash esp_netif esp_event esp_timer esp_hw_support
                                     esp_driver_uart efuse mbedtls esp_app_format vfs)
