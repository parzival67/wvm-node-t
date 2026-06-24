idf_component_register(
    SRCS 
        "main.c"
    INCLUDE_DIRS "."  
    REQUIRES 
        driver
        iis3dwb
        nvs_flash
        esp_timer
        esp_wifi
        esp_https_ota
        esp_http_client
)
