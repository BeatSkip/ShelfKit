/**
 * @file scratch.c
 * @brief Bank 1 XRAM allocation (see scratch.h)
 */

#include "scratch.h"

union europa_scratch __xdata __at(0x1000) scratch;
