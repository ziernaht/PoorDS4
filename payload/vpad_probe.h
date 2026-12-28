/* SPDX-License-Identifier: GPL-3.0-or-later
 * Console-independent decisions of the virtual pad probe (vpad_probe_main.c).
 * The kernel log formats come from public reports: the device table and the
 * login request from AnyController issue 1 (4.00), the DEVICE_ADDED lines
 * from OmniPad CE's tests/test_klog_parse.c, the DEVICE_REMOVED lines from a
 * run of this probe on 13.60. The /dev/hid request is the one documented by
 * FGG-XSense and AnyController (include/vpad.h, GPL-3.0).
 */
#pragma once

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "pad_types.h"

#define PROBE_BTN_L3 UINT32_C(0x2)
#define PROBE_BTN_R3 UINT32_C(0x4)
#define PROBE_BTN_INTERCEPTED UINT32_C(0x80000000)
#define PROBE_SUBTYPE_DS4 2
#define PROBE_SUBTYPE_DUALSENSE 22
#define PROBE_ANSWER_MS UINT64_C(700)
#define PROBE_FINISH_MS UINT64_C(3000)
#define PROBE_MAX_DEVICES 16u

typedef enum { PROBE_PAD_OTHER = 0, PROBE_PAD_DS4, PROBE_PAD_DUALSENSE } ProbePadKind;

typedef struct {
    uint64_t id;
    uint32_t user;
    ProbePadKind kind;
} ProbeDevice;

/* The latest "ConnectedDeviceStatus" table that the system printed. */
typedef struct {
    ProbeDevice device[PROBE_MAX_DEVICES];
    unsigned count;
    unsigned tables;
    int overflow;
} ProbeTable;

/* "0x" and at least one digit; *end is the first character after them. */
static inline int
probe_hex(const char *text, uint64_t *value, const char **end)
{
    if (text[0] != '0' || (text[1] != 'x' && text[1] != 'X')) return -1;
    char *tail = NULL;
    *value = strtoull(text + 2, &tail, 16);
    if (tail == text + 2) return -1;
    *end = tail;
    return 0;
}

/* "  [o][0x0000000000030300][0x1c15c72f][DUALSHOCK4]" */
static inline int
probe_device_row(const char *line, ProbeDevice *out)
{
    const char *at = strstr(line, "[o][0x");
    uint64_t id = 0, user = 0;
    if (!at || probe_hex(at + 4, &id, &at) != 0 || strncmp(at, "][", 2) != 0 ||
        probe_hex(at + 2, &user, &at) != 0 || strncmp(at, "][", 2) != 0 ||
        id == 0 || user > UINT32_MAX)
        return 0;
    at += 2;
    out->id = id;
    out->user = (uint32_t)user;
    out->kind = !strncmp(at, "DUALSHOCK4", 10) ? PROBE_PAD_DS4 :
        !strncmp(at, "DUALSENSE", 9) ? PROBE_PAD_DUALSENSE : PROBE_PAD_OTHER;
    return 1;
}

/* Returns 1 when the line belonged to a table. */
static inline int
probe_table_line(ProbeTable *table, const char *line)
{
    ProbeDevice row;
    if (strstr(line, "ConnectedDeviceStatus:")) {
        table->count = 0;
        table->overflow = 0;
        table->tables++;
        return 1;
    }
    if (!probe_device_row(line, &row)) return 0;
    for (unsigned i = 0; i < table->count; ++i)
        if (table->device[i].id == row.id) {
            table->device[i] = row;
            return 1;
        }
    if (table->count == PROBE_MAX_DEVICES) {
        table->overflow = 1;
        return 1;
    }
    table->device[table->count++] = row;
    return 1;
}

static inline const ProbeDevice *
probe_table_find(const ProbeTable *table, uint64_t id)
{
    for (unsigned i = 0; i < table->count; ++i)
        if (table->device[i].id == id) return &table->device[i];
    return NULL;
}

/* "SCE_MBUS_EVENT_DEVICE_ADDED [DeviceId:0x5030d][type:1][subType:22]",
 * "SCE_MBUS_EVENT_DEVICE_REMOVED [DeviceId:0x30300][SubType:2][REASON:1]" and
 * "event=DEVICE_REMOVED deviceId=0x30300 deviceType=2". Returns the id and
 * its type; a line that names no type is not used. */
static inline uint64_t
probe_device_event(const char *line, const char *event, long *type)
{
    static const char *const forms[2][2] = {
        {"[DeviceId:", "ubType:"}, {" deviceId=", " deviceType="}};
    if (!strstr(line, event)) return 0;
    for (unsigned i = 0; i < 2; ++i) {
        const char *id_text = strstr(line, forms[i][0]);
        const char *type_text = strstr(line, forms[i][1]);
        const char *end = NULL;
        char *tail = NULL;
        uint64_t id = 0;
        if (!id_text || !type_text ||
            probe_hex(id_text + strlen(forms[i][0]), &id, &end) != 0) continue;
        type_text += strlen(forms[i][1]);
        *type = strtol(type_text, &tail, 10);
        if (tail != type_text) return id;
    }
    return 0;
}

/* Only a PS5 game in front gets input from the virtual pad. Everything else,
 * the home screen included, already reacts to the DS4 itself. */
static inline int
probe_game_front(uint32_t game, uint32_t focus, int overlay)
{
    return game != 0 && !overlay && (focus == 0 || focus == game);
}

/* SceSystemStateMgrInfo and SceSystemStateMgrStatus, with the values that
 * PoorDS4's supervisor uses: shutdown, rest mode, already in it. */
static inline int
probe_going_down(uint64_t state, uint64_t status)
{
    unsigned now = (unsigned)(state & 0xffffu);
    return now == 100u || now == 300u || now == 500u || (status & UINT64_C(0x200000)) != 0;
}

/* What the Bluetooth writer reports in its log lines (ds4_bt_writer.h). */
typedef enum { PROBE_RUMBLE_NONE, PROBE_RUMBLE_OPEN, PROBE_RUMBLE_READY, PROBE_RUMBLE_STOPPED } ProbeRumble;

static inline ProbeRumble
probe_rumble_line(const char *text)
{
    const char *at = strstr(text, "DS4 RUMBLE ");
    if (!at) return PROBE_RUMBLE_NONE;
    return strstr(at, "writer stopped:") ? PROBE_RUMBLE_STOPPED :
        strstr(at, "writer test done") ? PROBE_RUMBLE_READY :
        strstr(at, "chip open ") ? PROBE_RUMBLE_OPEN : PROBE_RUMBLE_NONE;
}

/* "uri=psaccounts:login?deviceId=328461&...": the system asks who is using
 * this controller. Returns its id, or 0 for any other line. */
static inline uint64_t
probe_user_screen(const char *line)
{
    static const char key[] = "psaccounts:login?deviceId=";
    const char *at = strstr(line, key);
    char *tail = NULL;
    if (!at) return 0;
    at += sizeof(key) - 1;
    uint64_t id = strtoull(at, &tail, 10);
    return tail != at ? id : 0;
}

/* Lines kept as they are in the report. Login lines can carry account data
 * and are only counted. */
static inline int
probe_line_wanted(const char *line)
{
    static const char *const words[] = {
        "ConnectedDeviceStatus:", "Open Pad [", "DEVICE_ADDED",
        "DEVICE_REMOVED", "DEVICE_DELETED", "RunBusTransition",
        "getControllerNum", "registerDevice:", "DUALSHOCK", "DUALSENSE"};
    if (strstr(line, "uri=") || strstr(line, "account")) return 0;
    if (strstr(line, "[o][0x")) return 1;
    for (unsigned i = 0; i < sizeof(words) / sizeof(words[0]); ++i)
        if (strstr(line, words[i])) return 1;
    return 0;
}

static inline int
probe_is_hex(char c)
{
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
}

/* Bluetooth addresses do not belong in a shared report. */
static inline void
probe_mask_addresses(char *text)
{
    size_t length = strlen(text);
    for (size_t i = 0; i + 17 <= length; ++i) {
        int match = 1;
        for (size_t k = 0; k < 17 && match; ++k)
            match = k % 3 == 2 ? (text[i + k] == ':' || text[i + k] == '-')
                               : probe_is_hex(text[i + k]);
        if (!match) continue;
        for (size_t k = 0; k < 17; ++k)
            if (k % 3 != 2) text[i + k] = 'x';
        i += 16;
    }
}

static inline void
probe_neutral(ScePadData *out, uint64_t now_us)
{
    memset(out, 0, sizeof(*out));
    out->leftStick.x = out->leftStick.y = 128;
    out->rightStick.x = out->rightStick.y = 128;
    out->quat.w = 1.0f;
    out->connected = 1;
    out->count = 1;
    out->timestamp = now_us > 1000 ? now_us - 1000 : now_us;
}

/* What the virtual pad gets for a DS4 report. */
static inline void
probe_frame(ScePadData *out, const ScePadData *in, uint32_t muted, uint64_t now_us)
{
    ScePadData frame;
    probe_neutral(&frame, now_us);
    if (in->connected) {
        frame.buttons = in->buttons & ~(PROBE_BTN_INTERCEPTED | muted);
        frame.leftStick = in->leftStick;
        frame.rightStick = in->rightStick;
        frame.analogButtons = in->analogButtons;
        if (in->quat.x != 0.0f || in->quat.y != 0.0f ||
            in->quat.z != 0.0f || in->quat.w != 0.0f)
            frame.quat = in->quat;
        frame.velocity = in->velocity;
        frame.acceleration = in->acceleration;
        frame.touchData = in->touchData;
    }
    *out = frame;
}

/* The pad driver's own interface, below libScePad. */
#define PROBE_HID_ADD 0xc018482aUL

typedef struct {
    uint32_t command;   /* 3 */
    uint32_t reserved;
    void *descriptor;
    int32_t *id;        /* the same id that MBus uses */
} ProbeHidAdd;

_Static_assert(sizeof(ProbeHidAdd) == 24, "request ABI");

static inline void
probe_hid_descriptor(uint8_t out[168], uint32_t user)
{
    memset(out, 0, 168);
    out[0x00] = 3;
    memcpy(out + 0x1c, &user, sizeof(user));
    out[0x20] = 1;
}

/* PoorDS4's reader logs the system's id of each pad it looks at, next to the
 * handle it opened. Returns that id for this handle, or 0. */
static inline uint32_t
probe_candidate_id(const char *text, int32_t *handle)
{
    unsigned opened = 0, id = 0;
    const char *at = strstr(text, "source candidate user=");
    if (!at) return 0;
    const char *handle_text = strstr(at, " handle=");
    const char *id_text = strstr(at, " device_id_call=0x00000000 device_id=");
    if (!handle_text || !id_text || sscanf(handle_text, " handle=0x%8x", &opened) != 1 ||
        sscanf(id_text, " device_id_call=0x00000000 device_id=0x%8x", &id) != 1 ||
        id == UINT32_MAX) return 0;
    *handle = (int32_t)opened;
    return id;
}

/* Two stick positions inside every dead zone. If the DS4 reader returns them,
 * it reads the virtual pad: forwarding would then feed itself, and a pressed
 * button would never be released. */
static inline void
probe_marker(ScePadData *out, unsigned phase, uint64_t now_us)
{
    probe_neutral(out, now_us);
    out->leftStick.x = phase ? 124 : 131;
    out->leftStick.y = phase ? 132 : 125;
    out->rightStick.x = phase ? 133 : 126;
    out->rightStick.y = phase ? 123 : 130;
}

static inline int
probe_is_marker(const ScePadData *pad, unsigned phase)
{
    ScePadData marker;
    probe_marker(&marker, phase, 0);
    return pad->leftStick.x == marker.leftStick.x && pad->leftStick.y == marker.leftStick.y &&
        pad->rightStick.x == marker.rightStick.x && pad->rightStick.y == marker.rightStick.y;
}

typedef struct {
    unsigned frames[2];
    unsigned hits[2];
} ProbeLoopTest;

/* 1 loop, 0 none, -1 not enough reports to tell. */
static inline int
probe_loop_result(const ProbeLoopTest *test)
{
    if (test->hits[0] >= 3 && test->hits[1] >= 3) return 1;
    return test->frames[0] >= 10 && test->frames[1] >= 10 ? 0 : -1;
}

/* A motor of a DS4 takes a while to turn, and games send pulses for a DualSense
 * that are over by then. So each one lasts for a moment. */
#define PROBE_PULSE_MS 120u
typedef struct {
    uint8_t value;
    uint64_t until_ms;
} ProbePulse;

/* What to write for a motor value. on: the game may be felt at all. */
static inline uint8_t
probe_pulse(ProbePulse *pulse, uint8_t value, uint64_t now_ms, int on)
{
    if (!on)
        pulse->value = 0;
    else if (value > pulse->value) {
        pulse->value = value;
        pulse->until_ms = now_ms + PROBE_PULSE_MS;
    } else if (now_ms >= pulse->until_ms)
        pulse->value = value;
    return pulse->value;
}

/* Answers and the end of the game test are held stick buttons. */
typedef struct {
    int armed;
    uint32_t held;
    uint64_t since_ms;
} ProbeHold;

/* Returns the combination of L3 and R3 once it was held long enough, after a
 * moment with neither pressed. */
static inline uint32_t
probe_hold(ProbeHold *hold, uint32_t buttons, uint64_t now_ms, uint64_t need_ms)
{
    uint32_t pressed = buttons & (PROBE_BTN_L3 | PROBE_BTN_R3);
    if (!pressed) {
        hold->armed = 1;
        hold->held = 0;
        return 0;
    }
    if (!hold->armed) return 0;
    if (pressed != hold->held) {
        hold->held = pressed;
        hold->since_ms = now_ms;
        return 0;
    }
    if (now_ms - hold->since_ms < need_ms) return 0;
    hold->armed = 0;
    hold->held = 0;
    return pressed;
}
