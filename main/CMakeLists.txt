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
)
