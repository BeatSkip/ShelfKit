#include "libmftypes.h"
#include "shelfver.h"
#include "shelfboard.h"

#define FWI_SUM (0x53 + 0x4B + 0x46 + 0x57 + SHELF_FW_MAJOR + SHELF_FW_MINOR + SHELF_FW_PATCH \
                 + (SHELF_FW_BUILD & 0xFF) + ((SHELF_FW_BUILD >> 8) & 0xFF))

__attribute__((used)) const unsigned char shelf_fw_info[SHELF_FW_INFO_LEN] = {
    'S', 'K', 'F', 'W',
    SHELF_FW_MAJOR, SHELF_FW_MINOR, SHELF_FW_PATCH,
    (SHELF_FW_BUILD & 0xFF), ((SHELF_FW_BUILD >> 8) & 0xFF),
    (0x100 - (FWI_SUM & 0xFF)) & 0xFF
};

SHELF_BOARD_INFO_DEFINE;
