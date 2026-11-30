/* SPDX-License-Identifier: Apache-2.0 */
#ifndef SYNCWATCH_SUBTITLE_LANGUAGE_H
#define SYNCWATCH_SUBTITLE_LANGUAGE_H

#include "../include/syncwatch_playback.h"
#include <stdbool.h>
#include <string.h>

static inline bool sw_subtitle_language(const char *value, char tag[SW_SUBTITLE_LANGUAGE_CAPACITY]) {
    memset(tag, 0, SW_SUBTITLE_LANGUAGE_CAPACITY);
    if (!value)
        return true;
    for (size_t i = 0; i < SW_SUBTITLE_LANGUAGE_CAPACITY; i++) {
        unsigned char ch = (unsigned char)value[i];
        if (!ch) {
            if (!strcmp(tag, "und"))
                memset(tag, 0, SW_SUBTITLE_LANGUAGE_CAPACITY);
            return true;
        }
        if (i == SW_SUBTITLE_LANGUAGE_CAPACITY - 1)
            return false;
        if (ch >= 'A' && ch <= 'Z')
            ch += 'a' - 'A';
        if ((ch < 'a' || ch > 'z') && (ch < '0' || ch > '9') && ch != '-')
            return false;
        tag[i] = (char)ch;
    }
    return false;
}

#endif
