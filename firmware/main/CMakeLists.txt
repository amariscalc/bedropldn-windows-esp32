idf_component_register(
    SRCS
        "app_main.c"
        "proto.c"
        "usb_link.c"
        "radio_ap.c"
        "promisc.c"
        "static_key.c"
        "udp_relay.c"
        "tcp_relay.c"
    INCLUDE_DIRS "."
    REQUIRES esp_wifi esp_netif esp_event nvs_flash lwip driver esp_driver_usb_serial_jtag esp_timer heap esp_common
)

