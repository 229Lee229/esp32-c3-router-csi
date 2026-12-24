idf_component_register(SRCS "app_main.c" "router_csi.c" "provision.c"
                       INCLUDE_DIRS "."
                       PRIV_REQUIRES esp_driver_uart esp_driver_gpio spi_flash
                                     esp_wifi esp_event esp_netif esp_timer nvs_flash lwip mbedtls)
