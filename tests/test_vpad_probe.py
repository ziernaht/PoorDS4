# SPDX-License-Identifier: GPL-3.0-or-later
"""Run the virtual pad probe against a modeled console, clock and player.

The model shows that the probe asks, forwards, refuses and cleans up as
intended. It says nothing about how a real console answers.
"""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = Path(os.environ.get("POORDS4_TEST_ROOT", ROOT)).resolve() / "payload"
CC = os.environ.get("POORDS4_HOST_CC", "gcc")

DECISIONS = r'''
#include <stdio.h>
#include "vpad_probe.h"
#define CHECK(e) do { if (!(e)) { printf("failed line %d: %s\n", __LINE__, #e); return 1; } } while (0)
#define ROW "<118>  [o][0x0000000000030300][0x1c15c72f][DUALSHOCK4]"
int main(void) {
    ProbeTable table = {0};
    ProbeDevice row;
    long type = -1;
    /* Lines from AnyController issue 1 and OmniPad CE's parser tests. */
    CHECK(probe_table_line(&table, "<118>ScePsP[TID:0x1892e]: ConnectedDeviceStatus: count=3"));
    CHECK(probe_table_line(&table, ROW));
    CHECK(probe_table_line(&table, "<118>  [o][0x000000000005030d][0xffffffff][DUALSENSE ]"));
    CHECK(table.count == 2 && table.device[1].kind == PROBE_PAD_DUALSENSE);
    CHECK(probe_table_find(&table, 0x5030d)->user == 0xffffffff);
    CHECK(probe_table_line(&table, ROW) && table.count == 2);
    CHECK(probe_table_line(&table, "ConnectedDeviceStatus: count=0") && table.count == 0);
    for (unsigned i = 1; i < 20; i++) {
        char text[96];
        snprintf(text, sizeof text, "[o][0x%016x][0x1c15c72f][%s]", i, i == 1 ? "DUALSHOCK4" : "OTHER");
        CHECK(probe_table_line(&table, text));
    }
    CHECK(table.overflow && table.count == PROBE_MAX_DEVICES);
    CHECK(!probe_device_row("[o][0x][0x1][DUALSHOCK4]", &row));
    CHECK(!probe_device_row("[o][0x30300][0x1c15", &row));
    CHECK(!probe_device_row("[o][0x0][0x1][DUALSHOCK4]", &row));

    CHECK(probe_device_event("<118>#LOGIN MGR# Receive Event : SCE_MBUS_EVENT_DEVICE_ADDED "
        "[DeviceId:0x5030d][type:1][subType:22][capabilityBattery:0]", "DEVICE_ADDED", &type) == 0x5030d && type == 22);
    /* From a console with 13.60. */
    CHECK(probe_device_event("<118>#LOGIN MGR# Receive Event : SCE_MBUS_EVENT_DEVICE_REMOVED "
        "[DeviceId:0x30300][SubType:2][REASON:1]", "DEVICE_REMOVED", &type) == 0x30300 && type == PROBE_SUBTYPE_DS4);
    CHECK(probe_device_event("<118>[Umm] processMbusEvent() event=DEVICE_REMOVED deviceId=0x30301 "
        "deviceType=7 userId=0x1c15c72f(471189295)", "DEVICE_REMOVED", &type) == 0x30301 && type == 7);
    CHECK(!probe_device_event("event=DEVICE_ADDED deviceId=0xa030d deviceType=22", "DEVICE_REMOVED", &type));
    CHECK(!probe_device_event("event=DEVICE_REMOVED deviceId=0xa030d(656141)", "DEVICE_REMOVED", &type));

    CHECK(probe_game_front(5, 5, 0) && !probe_game_front(5, 6, 0) && !probe_game_front(5, 5, 1));
    CHECK(probe_game_front(5, 0, 0) && !probe_game_front(0, 0, 0) && !probe_game_front(0, 6, 0));

    CHECK(probe_user_screen("#LOGIN MGR# uri=psaccounts:login?deviceId=328461&deviceUniqueId=4611") == 0x5030d);
    CHECK(!probe_user_screen("#LOGIN MGR# uri=psaccounts:login?deviceId=&x"));

    CHECK(probe_line_wanted(ROW));
    CHECK(!probe_line_wanted("#LOGIN MGR# uri=psaccounts:login?deviceId=328461&name=DEVICE_ADDED"));
    CHECK(!probe_line_wanted("something else"));
    char text[] = "bd 01:23:45:67:89:aB, 0x5030d 12:34";
    probe_mask_addresses(text);
    CHECK(!strcmp(text, "bd xx:xx:xx:xx:xx:xx, 0x5030d 12:34"));

    ScePadData in, out;
    memset(&in, 0, sizeof in);
    in.connected = 1; in.buttons = 0x80004006; in.leftStick.x = 9; in.analogButtons.l2 = 77;
    in.touchData.fingers = 1; in.extension[3] = 5; in.reserved2[2] = 6;
    probe_frame(&out, &in, PROBE_BTN_L3 | PROBE_BTN_R3, 5000);
    CHECK(out.buttons == 0x4000 && out.leftStick.x == 9 && out.analogButtons.l2 == 77);
    CHECK(out.quat.w == 1.0f && out.timestamp == 4000 && out.count == 1 && out.touchData.fingers == 1);
    CHECK(!out.extension[3] && !out.reserved2[2]);
    in.connected = 0;
    probe_frame(&out, &in, 0, 5000);
    CHECK(!out.buttons && out.leftStick.x == 128 && out.rightStick.y == 128 && out.connected);

    for (unsigned phase = 0; phase < 2; phase++) {
        probe_marker(&out, phase, 1);
        CHECK(probe_is_marker(&out, phase) && !probe_is_marker(&out, !phase));
    }
    ProbeLoopTest none = {{60, 60}, {0, 60}}, loop = {{60, 60}, {55, 50}}, few = {{60, 4}, {0, 0}};
    CHECK(probe_loop_result(&none) == 0 && probe_loop_result(&loop) == 1 && probe_loop_result(&few) == -1);

    /* The reader's line from a console with 13.60, shortened. */
    int32_t handle = 0;
    CHECK(probe_candidate_id("  0.4 [PoorDS4] source candidate user=0x1c15c72f index=0 handle=0x03030300 "
        "is_ds4=0x00000000 opened=1 device_id_call=0x00000000 device_id=0x00030300 device_info=0x00000000",
        &handle) == 0x30300 && handle == 0x3030300);
    CHECK(!probe_candidate_id("source candidate user=0x1c15c72f index=1 handle=0x809b0003 opened=0 "
        "device_id_call=0xffffffff device_id=0xffffffff", &handle));
    CHECK(!probe_candidate_id("source candidate user=0x1c15c72f index=1", &handle));
    CHECK(!probe_candidate_id("source selected user=0x1 handle=0x03030300", &handle));

    uint8_t descriptor[168];
    probe_hid_descriptor(descriptor, 0x01020304);
    CHECK(descriptor[0] == 3 && descriptor[0x1c] == 4 && descriptor[0x1f] == 1 && descriptor[0x20] == 1);
    ProbeHold hold = {0};
    CHECK(!probe_hold(&hold, 2, 0, 700) && !probe_hold(&hold, 2, 5000, 700)); /* held since before */
    CHECK(!probe_hold(&hold, 0, 5100, 700) && !probe_hold(&hold, 2, 5200, 700));
    CHECK(!probe_hold(&hold, 6, 5800, 700) && !probe_hold(&hold, 6, 6400, 700));
    CHECK(probe_hold(&hold, 6, 6500, 700) == 6 && !probe_hold(&hold, 6, 9000, 700));
    return 0;
}
'''

# Stands in for wireless_ds4.c: same helper names, modeled system behind them.
WORLD = r'''
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include "wireless_ds4.h"
#include "pad_types.h"

void poords4_log(const char *format, ...);
#define USER 0x1c15c72f
#define DS4 0x30300
#define VPAD 0x5030d
#define GAME 0x60000042u
#define SHELL 0x60000001u
#define CROSS 0x4000u
typedef struct { uint32_t app_id; uint64_t unknown1; char title_id[14]; char unknown2[0x3c]; } GameBridgeAppInfo;
static struct {
    uint64_t us;
    const char *scenario;
    int klog[2], ds4_on, reader, reader_moved, pad, added, deleted, bound, elevated, slept, early_calls;
    uint64_t authid, added_at, removed_line_at, lost_at;
    /* what the player does */
    uint32_t button, tail;
    uint64_t tail_to, press_to, stop_at;
    int playing, turned_off;
    uint64_t button_from, button_to, off_at, on_at, wake_at;
    uint64_t game_from, game_to_front, play_until, home_from, overlay_from, overlay_to;
    int muted_question, looking, questions, again;
    /* what the virtual pad shows, and what must never happen */
    ScePadData last;
    uint32_t leaked, game_presses, beside_game, early_cross, stuck;
    int wrong, second_reader;
} W;
static int is(const char *name) { return strstr(W.scenario, name) != NULL; }
static uint64_t ms(void) { return W.us / 1000; }
static int between(uint64_t from, uint64_t to) { return from && ms() >= from && ms() < to; }
static void system_call(void) { if (W.wake_at && ms() < W.wake_at + 12000) W.early_calls++; }
static int overlay(void) { return between(W.overlay_from, W.overlay_to); }
static int in_front(void) { return W.game_to_front && ms() >= W.game_to_front && !W.home_from && !overlay(); }
static void klog(const char *line) {
    if (write(W.klog[1], line, strlen(line)) < 0) abort();
}
static void table(void) {
    char text[256];
    klog("<118>[SceShellUI][Pss] ConnectedDeviceStatus: count=3\n");
    if (W.ds4_on) klog("<118>[SceShellUI][Pss]   [o][0x0000000000030300][0x1c15c72f][DUALSHOCK4]\n");
    if (W.pad) {
        snprintf(text, sizeof text, "<118>[SceShellUI][Pss]   [o][0x000000000005030d][0x%08x][DUALSENSE ]\n",
                 W.bound ? USER : 0xffffffffu);
        klog(text);
    }
}

static int sim_usleep(unsigned us) {
    W.us += us;
    /* Rest mode: one pause takes twenty minutes. */
    if (W.slept == 1 && in_front()) {
        W.slept = 2; W.us += 1200ull * 1000000; W.wake_at = ms();
    }
    if (W.off_at && ms() >= W.off_at) {
        W.off_at = 0; W.ds4_on = 0; W.lost_at = ms();
        if (W.reader) W.reader_moved = 1;
        W.removed_line_at = ms() + 15;
    }
    if (W.stop_at && ms() >= W.stop_at) {   /* in the middle of a press */
        int fd = (open)(POORDS4_DATA_DIR "/stop-vpad-probe", O_CREAT | O_WRONLY, 0600);
        if (fd >= 0) close(fd);
        W.stop_at = 0;
    }
    if (W.removed_line_at && ms() >= W.removed_line_at) {
        W.removed_line_at = 0;
        klog("<118>[Umm] processMbusEvent() event=DEVICE_REMOVED deviceId=0x30300 deviceType=2 userId=0x1c15c72f(471189295)\n");
        klog("<118>#LOGIN MGR# Receive Event : SCE_MBUS_EVENT_DEVICE_REMOVED [DeviceId:0x30300][SubType:2][REASON:1]\n");
        table();
    }
    if (W.on_at && ms() >= W.on_at) {
        W.on_at = 0; W.ds4_on = 1;
        klog("<118>[Umm] processMbusEvent() event=DEVICE_ADDED deviceId=0x30300 deviceType=2 userId=0x0(0)\n");
        if (is("ds4-screen")) klog("<118>#LOGIN MGR# uri=psaccounts:login?deviceId=197376&secret=1\n");
        table();
    }
    /* A pad without its DS4 may not go on pressing anything: 15 ms until the
     * system says so, and then a few ticks. */
    if (W.pad && !W.ds4_on && W.last.buttons && ms() > W.lost_at + 35) W.stuck++;
    if (W.us > 3600ull * 1000000) { printf("never ended\n"); exit(3); }
    return 0;
}
static int sim_clock_gettime(clockid_t clock, struct timespec *out) {
    (void)clock;
    out->tv_sec = (time_t)(W.us / 1000000); out->tv_nsec = (long)(W.us % 1000000) * 1000;
    return 0;
}
static int sim_open(const char *path, int flags, ...) {
    va_list list; va_start(list, flags); int mode = va_arg(list, int); va_end(list);
    if (!strcmp(path, "/dev/hid")) {
        system_call();
        if (is("no-hid")) { errno = ENOENT; return -1; }
        return dup(W.klog[0]);
    }
    if (strcmp(path, "/dev/klog")) return open(path, flags, (flags & O_CREAT) ? mode : 0);
    if (is("no-klog")) { errno = EBUSY; return -1; }
    return dup(W.klog[0]);
}
static int sim_connect(int fd, const struct sockaddr *to, socklen_t n) {
    (void)fd; (void)to; (void)n; errno = ECONNREFUSED; return -1;
}
/* A pad appears, as on 13.60: result 0 and the id at once, the lines later. */
static int sim_ioctl(int fd, unsigned long request, void *argument) {
    struct { uint32_t command, reserved; uint8_t *data; int32_t *out; } *add = argument;
    uint32_t user;
    system_call();
    memcpy(&user, add->data + 0x1c, 4);
    if (fd < 0 || request != 0xc018482aUL || add->command != 3 || add->data[0] != 3 ||
        add->data[0x20] != 1 || user != 1 || W.pad || !W.ds4_on) W.wrong = 1;
    if (is("add-refused")) { errno = EPERM; return -1; }
    W.pad = 1; W.bound = 0; W.added++; W.added_at = ms();
    memset(&W.last, 0, sizeof W.last);
    klog("<118>[Umm] processMbusEvent() event=DEVICE_ADDED deviceId=0x5030d deviceType=22 userId=0x0(0)\n");
    klog("<118>#LOGIN MGR# Receive Event : SCE_MBUS_EVENT_DEVICE_ADDED [DeviceId:0x5030d][type:1][subType:22][capabilityBattery:0]\n");
    if (is("user-screen")) klog("<118>#LOGIN MGR# uri=psaccounts:login?deviceId=328461&deviceUniqueId=46&secret=1\n");
    *add->out = is("add-nameless") ? 0 : VPAD;
    return 0;
}
static int32_t bind_device(uint64_t id, int32_t user) {
    system_call();
    if (id != VPAD || user != USER || !W.pad) W.wrong = 1;
    if (is("bind-refused") || (is("bind-late") && ms() < W.added_at + 300)) return (int32_t)0x80b60002;
    W.bound = 1;
    table();
    return 0;
}
static void *sim_dlopen(const char *name, int mode) { (void)name; (void)mode; return &W; }
static void *sim_dlsym(void *library, const char *name) {
    (void)library;
    /* Taking the DS4 from the system turns it off. */
    if (strcmp(name, "sceMbusBindDeviceWithUserId")) { W.wrong = 1; return NULL; }
    return (void *)(uintptr_t)bind_device;
}
#define usleep sim_usleep
#define clock_gettime sim_clock_gettime
#define open sim_open
#define connect sim_connect
#define dlopen sim_dlopen
#define dlsym sim_dlsym
#define ioctl(fd, request, argument) sim_ioctl(fd, request, argument)

uint64_t kernel_get_ucred_authid(pid_t pid) { (void)pid; return 7; }
int kernel_get_ucred_caps(pid_t pid, uint8_t *caps) { (void)pid; memset(caps, 1, 16); return 0; }
int kernel_set_ucred_authid(pid_t pid, uint64_t id) { (void)pid; W.elevated = id != 7; return 0; }
int kernel_set_ucred_caps(pid_t pid, const uint8_t *caps) { (void)pid; (void)caps; return 0; }
uint32_t kernel_get_fw_version(void) { return 0x13600000; }

int sceKernelOpenEventFlag(intptr_t *flag, const char *name) {
    if (is("no-flags")) return (int)0x80020002;
    *flag = strstr(name, "AppFocus") ? 1 : 2;
    return 0;
}
int sceKernelCloseEventFlag(intptr_t flag) { (void)flag; return 0; }
int sceKernelPollEventFlag(intptr_t flag, uint64_t bits, unsigned int mode, uint64_t *out) {
    (void)bits;
    system_call();
    if (mode != 2) W.wrong = 1;
    if (flag == 1) {
        *out = 0x100000000ull | (W.game_to_front && ms() >= W.game_to_front && !W.home_from ? GAME : SHELL);
        return 0;
    }
    if (!overlay()) return (int)0x80020010;
    *out = 0x04000000;
    return 0;
}
int wireless_ds4_game_bridge_find_target(pid_t *pid) {
    system_call();
    if (!W.game_from || ms() < W.game_from) return -2;
    if (ms() < W.game_from + 1500) { *pid = 90; return -4; }
    *pid = 90;
    return is("ps4-game") ? POORDS4_GAME_BRIDGE_NATIVE_PS4 : 1;
}
int sceKernelGetAppInfo(pid_t pid, GameBridgeAppInfo *info) {
    if (pid != 90) W.wrong = 1;
    info->app_id = GAME; strcpy(info->title_id, "PPSA00000");
    return 0;
}
static int game_bridge_is_native_ps4(pid_t pid, char title[15]) { (void)pid; strcpy(title, "PPSA00000"); return 0; }

int wireless_ds4_remote_reader_start(const int32_t *users, uint32_t count, PoorDS4PadSource *source,
                                     pid_t *pid, intptr_t *args) {
    system_call();
    if (W.reader) W.second_reader = 1;
    if (!count || users[0] != USER || !W.ds4_on || (ms() < 2000 && !is("ready-at-once")) || is("no-ds4")) return -1;
    W.reader = 1; W.reader_moved = 0;
    if (W.turned_off && is("drops-after-return")) {
        W.turned_off = 0;
        W.off_at = W.press_to = ms() + 2400; W.on_at = W.off_at + 5000;
    }
    source->user_id = USER; source->pad_index = 0; source->pad_handle = 0x3030300; source->ds4_connected = 1;
    *pid = 50; *args = 0x9000;
    poords4_log("[PoorDS4] source candidate user=0x%08x index=1 handle=0x809b0003 "
                "device_id_call=0xffffffff device_id=0xffffffff prefix64=", USER);
    poords4_log("00");
    poords4_log("\n");
    if (!is("ds4-nameless")) {
        poords4_log("[PoorDS4] source candidate user=0x%08x index=0 handle=0x03030300 "
                    "device_id_call=0x00000000 device_id=0x%08x prefix64=", USER, DS4);
        poords4_log("%02x", 1);
        poords4_log("\n");
    }
    return 0;
}
int wireless_ds4_remote_reader_stop(pid_t pid, intptr_t args) {
    system_call();
    if (pid != 50 || args != 0x9000 || !W.reader) W.wrong = 1;
    W.reader = 0;
    return 0;
}
/* The buttons that the player holds right now. */
static uint32_t player(void) {
    uint32_t buttons = 0;
    if (W.looking && W.button_from && ms() >= W.button_from) {
        /* Answers what there is to see when the button goes down. */
        int yes = W.looking == 1 ? W.beside_game != 0 : W.game_presses != 0;
        W.looking = 0;
        W.button = (W.button & ~6u) | (yes ? 2 : 4);
    }
    if (between(W.button_from, W.button_to)) buttons |= W.button;
    if (ms() < W.tail_to) buttons |= W.tail;
    if (ms() < W.press_to) buttons |= CROSS;
    /* Starts the game with Cross and holds it for too long. */
    if (W.game_to_front && between(W.game_from - 300, W.game_to_front + 400)) buttons |= CROSS;
    else if (W.game_to_front && ms() > W.game_to_front + 1000 && ms() < W.play_until && ms() / 500 % 2) buttons |= CROSS;
    /* Presses while something else is in front. */
    if (overlay() || W.home_from) if (ms() / 300 % 2) buttons |= CROSS;
    return buttons;
}
int wireless_ds4_remote_reader_read(pid_t pid, intptr_t args, void *out, uint32_t n, uint32_t *sequence) {
    ScePadData pad;
    (void)pid; (void)args;
    memset(&pad, 0, sizeof pad);
    pad.leftStick.x = 127; pad.leftStick.y = 128; pad.rightStick.x = 129; pad.rightStick.y = 128;
    if ((W.reader_moved || is("reads-virtual")) && W.pad) {
        /* Without its DS4 the handle moves on to the virtual pad. */
        pad = W.last;
        pad.connected = 1;
    } else if (W.ds4_on && !W.reader_moved) {
        pad.connected = 1;
        pad.buttons = player();
    }
    memcpy(out, &pad, n);
    *sequence = (uint32_t)(W.us / 8333) * 2 + 2;
    return 0;
}

int32_t sceUserServiceInitialize(void *p) { (void)p; return 0; }
int32_t sceUserServiceGetInitialUser(int32_t *u) { *u = USER; return 0; }
int32_t sceUserServiceGetForegroundUser(int32_t *u) { *u = USER; return 0; }
int32_t sceUserServiceGetLoginUserIdList(int32_t u[4]) { u[0] = USER; return 0; }
uint64_t sceKernelGetProcessTime(void) { return W.us; }
int32_t scePadInit(void) { return 0; }
int32_t scePadSetProcessPrivilege(int32_t p) { (void)p; return 0; }
int32_t scePadVirtualDeviceInsertData(int32_t handle, const void *data) {
    const ScePadData *pad = data;
    system_call();
    if (handle != VPAD || !W.pad) W.wrong = 1;
    if (is("insert-fails")) return (int32_t)0x80920023;
    if (pad->buttons && W.ds4_on) {
        if (!in_front()) W.beside_game++;
        else W.game_presses++;
        if (ms() < W.game_to_front + 400) W.early_cross++;
    }
    W.last = *pad;
    if (!W.playing && W.ds4_on) W.leaked |= pad->buttons & 6;
    W.leaked |= pad->buttons & 0x80000000;
    return 0;
}
int32_t scePadVirtualDeviceDeleteDevice(int32_t handle) {
    system_call();
    if (handle != VPAD || !W.pad) W.wrong = 1;
    if (W.last.buttons) W.leaked |= 0x40000000;
    if (is("undeletable")) return -1;
    W.pad = 0; W.deleted++;
    return 0;
}
int32_t scePadVirtualDeviceGetRemoteSetting(int32_t handle, void *out) {
    uint8_t *setting = out;
    (void)handle;
    setting[3] = in_front() && ms() % 2000 < 300 ? 200 : 0;
    setting[4] = in_front() && ms() % 2000 < 100 ? 90 : 0;
    return 0;
}

/* The player: does what the screen says, about a second later. */
int32_t sceKernelSendNotificationRequest(int a, void *request, size_t n, int b) {
    const char *text = (const char *)request + 45;
    (void)a; (void)n; (void)b;
    system_call();
    printf("SCREEN %s\n", text);
    if (strstr(text, "game found")) return 0;
    W.muted_question = strstr(text, "Hold L3 for yes") != NULL;
    /* An answer is often held for longer than needed. */
    if (between(W.button_from, W.button_to)) { W.tail = W.button; W.tail_to = W.button_to; }
    W.playing = strstr(text, "start a PS5 game") != NULL;
    if (W.muted_question) {
        W.questions++;
        W.button = strstr(text, "count twice") || strstr(text, "does not work") ? 4 : 2;
        W.looking = strstr(text, "two steps") ? 1 : strstr(text, "react to the DS4") ? 2 : 0;
        if (is("lost-for-good")) { W.off_at = ms() + 500; W.button_from = W.button_to = 0; }
        if (strstr(text, "press PS")) W.home_from = ms() + 300;
        else W.home_from = 0;
        W.button |= 0x80000000;     /* reports are flagged while the system is in front */
        W.button_from = is("silent-player") ? 0 : ms() + 1000;
        W.button_to = is("silent-player") ? 0 : ms() + 2200;
    } else if (strstr(text, "start a PS5 game")) {
        W.game_from = ms() + 5000; W.game_to_front = ms() + 7000; W.play_until = ms() + 30000;
        W.button = 6; W.button_from = ms() + 32000; W.button_to = ms() + 36000;
        if (is("overlay")) { W.overlay_from = ms() + 15000; W.overlay_to = ms() + 18000; }
        /* In the middle of a press. */
        if (is("drops-in-game")) { W.off_at = (ms() + 15000) / 1000 * 1000 + 800; W.on_at = W.off_at + 6000; }
        if (is("rest-mode")) W.slept = 1;
        if (is("stop-file")) W.stop_at = (ms() + 15000) / 1000 * 1000 + 600;
    } else if (strstr(text, "turn the DS4 off")) {
        W.turned_off = 1; W.home_from = 0; W.off_at = ms() + 9000;
        W.on_at = is("stays-off") ? 0 : W.off_at + (is("back-at-once") ? 10 : 6000);
        if (is("keeps-it-on")) W.off_at = W.on_at = 0;
    }
    return 0;
}
'''

HARNESS = r'''
#define main probe_main
#include "vpad_probe_main.c"
#undef main
void payload_exit(int code) { printf("EXIT %d\n", code); }
int main(int argc, char **argv) {
    (void)argc;
    W.scenario = argv[1];
    W.us = 1000000;
    W.ds4_on = 1;
    if (pipe(W.klog) || fcntl(W.klog[0], F_SETFL, O_NONBLOCK)) return 9;
    /* Left over from an earlier connection. */
    klog("<118>[Umm] processMbusEvent() event=DEVICE_REMOVED deviceId=0x30300 deviceType=2 userId=0x1c15c72f(471189295)\n");
    int held = -1;
    if (is("bridge-running")) {
        held = (open)(PROBE_LOCK_FILE, O_RDWR | O_CREAT, 0600);
        if (flock(held, LOCK_EX | LOCK_NB)) return 9;
    }
    probe_main();
    printf("WORLD pad=%d added=%d deleted=%d reader=%d elevated=%d wrong=%d leaked=%x early=%d second=%d "
           "stuck=%u early_cross=%u beside_game=%u game_presses=%u questions=%d seconds=%llu\n",
           W.pad, W.added, W.deleted, W.reader, W.elevated, W.wrong, W.leaked, W.early_calls, W.second_reader,
           W.stuck, W.early_cross, W.beside_game, W.game_presses, W.questions, (unsigned long long)(ms() / 1000));
    return 0;
}
'''


class VirtualPadProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        root = Path(cls.directory.name)
        cls.data = root / "data"
        (root / "ps5").mkdir()
        (root / "ps5" / "payload.h").write_text("#pragma once\nvoid payload_exit(int code);\n")
        (root / "world.c").write_text(WORLD)
        (root / "harness.c").write_text(HARNESS)
        (root / "decisions.c").write_text(DECISIONS)
        for name in ("harness", "decisions"):
            subprocess.run(
                [CC, "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                 "-fno-sanitize-recover=all", "-Wno-unused-function", '-DVPAD_PROBE_READER="world.c"',
                 f'-DPOORDS4_DATA_DIR="{cls.data}"', "-I", str(root), "-I", str(PAYLOAD),
                 str(root / (name + ".c")), "-o", str(root / name)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def play(self, scenario, pad_left=0, beside_game=0):
        log = self.data / "vpad-probe.log"
        for name in ("vpad-probe.log", "stop-vpad-probe"):
            (self.data / name).unlink(missing_ok=True)
        run = subprocess.run([Path(self.directory.name) / "harness", scenario], capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout[-2000:] + run.stderr[-2000:])
        text = log.read_text() if log.exists() else ""
        results = dict(re.findall(r"RESULT (\w+)=([\w-]+)", text))
        world = dict(re.findall(r"(\w+)=(\w+)", run.stdout[run.stdout.index("WORLD"):]))
        # Whatever happened, nothing may be left behind on the console.
        expected = {"pad": str(pad_left), "reader": "0", "elevated": "0", "wrong": "0", "leaked": "0",
                    "early": "0", "second": "0", "stuck": "0", "early_cross": "0", "beside_game": "0"}
        if beside_game is None:
            del expected["beside_game"], expected["early_cross"]
        self.assertEqual({key: world[key] for key in expected}, expected, text[-3000:])
        self.assertNotIn("secret", text)
        return results, world, text, run.stdout

    def test_decisions(self):
        run = subprocess.run([Path(self.directory.name) / "decisions"], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_complete_run(self):
        results, world, text, screen = self.play("plain")
        self.assertEqual({key: results.get(key) for key in (
            "reader_before", "add", "bind", "loop_both", "user_screen_requests", "double_input_home", "game_seen",
            "game_reacts", "game_double_input", "ds4_message", "double_input_beside_game", "return_reconnect",
            "loop_reconnect", "game_reacts_again", "virtual_pad_removed", "finished")}, {
            "reader_before": "ok", "add": "ok", "bind": "ok", "loop_both": "no", "user_screen_requests": "0",
            "double_input_home": "no", "game_seen": "yes", "game_reacts": "yes", "game_double_input": "no",
            "ds4_message": "no", "double_input_beside_game": "no", "return_reconnect": "yes",
            "loop_reconnect": "no", "game_reacts_again": "yes", "virtual_pad_removed": "yes", "finished": "yes"})
        self.assertIn("byte3_peak=200 byte4_peak=90", text)
        self.assertRegex(text, r"table_added=seen devices=2 ds4=1 virtual_listed=1 virtual_user=0x1c15c72f")
        # The virtual pad goes away with the DS4 and comes back with it.
        self.assertEqual((world["added"], world["deleted"]), ("2", "2"))
        self.assertGreater(int(world["game_presses"]), 500)
        self.assertIn("test complete, thank you", screen)

    def test_only_a_ps5_game_in_front_gets_input(self):
        # play() also checks that nothing was pressed beside the game.
        _, world, text, _ = self.play("overlay")
        self.assertIn("in front=0 focus=0x60000042 overlay=1", text)
        self.assertGreater(int(world["game_presses"]), 500)
        results, world, _, _ = self.play("ps4-game")
        self.assertEqual((results["game_seen"], results["game_reacts"], world["game_presses"]), ("no", "no", "0"))

    def test_ds4_drops_during_the_game(self):
        for scenario in ("drops-in-game", "drops-in-game ds4-nameless"):
            with self.subTest(scenario):
                results, world, text, _ = self.play(scenario)
                self.assertEqual((results["return_play"], results["return_reconnect"]), ("yes", "yes"))
                self.assertEqual((world["added"], world["deleted"]), ("3", "3"))
                self.assertIn("reported=1", text)
                self.assertEqual(results["finished"], "yes")

    def test_reconnection(self):
        results, world, text, _ = self.play("back-at-once")
        self.assertEqual((results["return_reconnect"], world["added"]), ("yes", "2"))
        # The reader writes this line in pieces.
        self.assertRegex(text, r"device_id=0x00030300 prefix64=01\n")
        # Once more, while a button is held and the probe only waits.
        results, world, _, _ = self.play("drops-after-return")
        self.assertEqual((results["return_question"], results["game_reacts_again"]), ("yes", "yes"))
        self.assertEqual((results["finished"], world["added"]), ("yes", "3"))
        results, _, _, _ = self.play("keeps-it-on")
        self.assertEqual((results["return_reconnect"], results["finished"]), ("not-tested", "yes"))
        results, world, _, _ = self.play("lost-for-good")
        self.assertEqual((results["double_input_home"], results["finished"]), ("lost", "early"))
        self.assertLess(int(world["seconds"]), 150)
        results, _, _, screen = self.play("stays-off")
        self.assertEqual((results["return_reconnect"], results["finished"]), ("no", "early"))
        self.assertIn("stopped early", screen)

    def test_old_log_lines(self):
        # The log starts with an earlier removal of the DS4, under the same id.
        results, _, _, _ = self.play("ready-at-once")
        self.assertEqual((results["reader_before"], results["finished"]), ("ok", "yes"))

    def test_user_screens(self):
        results, _, text, _ = self.play("user-screen")
        self.assertEqual(results["user_screen_requests"], "1")
        self.assertRegex(text, r"return_reconnect=yes after=\d+ms user_screens=1 other_screens=0")
        _, _, text, _ = self.play("ds4-screen")
        self.assertRegex(text, r"who uses pad 0x30300 \(not ours\)")

    def test_assignment(self):
        _, _, text, _ = self.play("bind-late")
        self.assertRegex(text, r"bind=ok result=0x00000000 tries=4")
        results, _, _, _ = self.play("bind-refused")
        self.assertEqual((results["bind"], results["finished"]), ("failed", "yes"))

    def test_never_feeds_itself(self):
        results, world, _, _ = self.play("reads-virtual")
        self.assertEqual((results["loop_both"], results["finished"]), ("yes", "early"))
        self.assertEqual(world["game_presses"], "0")

    def test_without_focus_flags(self):
        # Then a running game counts as being in front, and nothing else does.
        results, world, _, _ = self.play("no-flags keeps-it-on", beside_game=None)
        self.assertEqual((results["double_input_home"], results["game_reacts"]), ("no", "yes"))

    def test_rest_mode_waits_before_cleanup(self):
        results, world, _, _ = self.play("rest-mode")
        self.assertEqual(results["finished"], "early")
        self.assertEqual(world["deleted"], "1")

    def test_stop_file(self):
        results, _, _, _ = self.play("stop-file")
        self.assertEqual((results["finished"], results["virtual_pad_removed"]), ("early", "yes"))

    def test_no_answers(self):
        results, _, _, _ = self.play("silent-player")
        self.assertEqual((results["game_reacts"], results["finished"]), ("none", "yes"))

    def test_setup_failures_change_nothing(self):
        for scenario in ("no-klog", "no-ds4", "no-hid", "add-refused"):
            with self.subTest(scenario):
                results, world, _, _ = self.play(scenario)
                self.assertEqual((world["added"], results["finished"]), ("0", "early"))
        _, _, text, screen = self.play("bridge-running")
        self.assertEqual(text, "")
        self.assertIn("still running. Stop it first", screen)

    def test_unusable_pad(self):
        results, world, _, _ = self.play("insert-fails")
        self.assertEqual((results["add"], world["deleted"]), ("no-input", "1"))
        results, _, _, screen = self.play("add-nameless", pad_left=1)
        self.assertEqual(results["add"], "unknown")
        self.assertIn("Restart the console", screen)
        _, _, _, screen = self.play("undeletable", pad_left=1)
        self.assertIn("could not be removed. Restart", screen)


if __name__ == "__main__":
    unittest.main()
