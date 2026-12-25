# ShelfKit AXSDB RP2350 debug-wire bridge, Pico SDK 2.x.
cmake_minimum_required(VERSION 3.13)

set(PICO_PLATFORM rp2350-arm-s CACHE STRING "")
set(PICO_BOARD pico2 CACHE STRING "")
include(pico_sdk_import.cmake)

project(shelfkit_axsdb C CXX ASM)
set(CMAKE_C_STANDARD 11)
pico_sdk_init()

set(COMMON ${CMAKE_CURRENT_LIST_DIR}/../../common/shelflink)
add_executable(shelfkit-axsdb
    src/main.c
    src/transport.c
    src/bulk.c
    src/usb_descriptors.c
    src/fwinfo.c
)
pico_generate_pio_header(shelfkit-axsdb ${CMAKE_CURRENT_LIST_DIR}/src/axsdb.pio)

target_include_directories(shelfkit-axsdb PRIVATE
    ${CMAKE_CURRENT_LIST_DIR}/include
    ${COMMON}/inc
)
foreach(part SHELF_FW_MAJOR SHELF_FW_MINOR SHELF_FW_PATCH SHELF_FW_BUILD)
    if(DEFINED ${part})
        target_compile_definitions(shelfkit-axsdb PRIVATE ${part}=${${part}})
    endif()
endforeach()
# build-all.py passes --define values to Pico targets as HUB_DEFINES.
if(DEFINED HUB_DEFINES)
    target_compile_definitions(shelfkit-axsdb PRIVATE ${HUB_DEFINES})
endif()
if(DEFINED AXSDB_DEFINES)
    target_compile_definitions(shelfkit-axsdb PRIVATE ${AXSDB_DEFINES})
endif()

target_compile_options(shelfkit-axsdb PRIVATE -Wall -Wextra -Wno-unused-parameter)
target_link_options(shelfkit-axsdb PRIVATE -Wl,--undefined=shelf_fw_info -Wl,--undefined=shelf_board_info)
target_compile_definitions(shelfkit-axsdb PRIVATE SHELF_BOARD_ID=SHELF_BOARD_AXSDB)
target_link_libraries(shelfkit-axsdb
    pico_stdlib
    pico_unique_id
    hardware_pio
    hardware_clocks
    tinyusb_device
)
pico_enable_stdio_uart(shelfkit-axsdb 0)
pico_enable_stdio_usb(shelfkit-axsdb 0)
pico_add_extra_outputs(shelfkit-axsdb)
