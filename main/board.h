#pragma once

#include "driver/gpio.h"
#include "driver/uart.h"

// UART0 (GPIO20/21) stays on J3 for download, provisioning and CSI.
#define STM32_UART     UART_NUM_1
#define STM32_UART_RX  GPIO_NUM_6
#define STM32_UART_TX  GPIO_NUM_7
