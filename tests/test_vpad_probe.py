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
#include <sys/mman.h>
#include <sys/ptrace.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include "wireless_ds4.h"
#include "pad_types.h"

void poords4_log(const char *format, ...);
#define USER 0x1c15c72f
#define VPAD 0x5030d
#define GAME 0x60000042u
#define SHELL 0x60000001u
#define CROSS 0x4000u
#define USER_HANDLE 0x3030300
#define OWN_USER 0x1001
#define OWN_ID 0x1002
#define ARGS 0x9000
#define TRAP 0x7000
typedef struct { int32_t pad_handle, close_pad_on_exit; } RemotePadReaderArgs;
typedef struct { uint32_t other, disabled; } PoorDS4SourceDiscovery;
typedef struct { RemotePadReaderArgs input; PoorDS4SourceDiscovery discovery; } RemotePadReaderTransport;
typedef struct { uint32_t app_id; uint64_t unknown1; char title_id[14]; char unknown2[0x3c]; } GameBridgeAppInfo;
static struct {
    uint64_t us;
    const char *scenario;
    int klog[2], ds4_on, reader, pad, added, deleted, bound, elevated, slept, early_calls;
    uint64_t added_at, removed_line_at, added_line_at, lost_at, ds4_since;
    uint32_t ds4_id, lost_id;
    int flipped, off_requests, id_attempts, returns;
    /* the reader's process */
    RemotePadReaderTransport remote;
    int attached, protection, opened;
    struct { int32_t handle; uint32_t id; } slot[8];    /* id 0: opened through the user */
    int own_user;
    uint32_t own_id;
    uint8_t trap;
    /* what the player does */
    uint32_t button, tail;
    uint64_t tail_to, press_to, stop_at;
    int playing, dropped;
    uint64_t button_from, button_to, off_at, on_at, wake_at;
    uint64_t game_from, game_to_front, play_until, home_from, overlay_from, overlay_to;
    int muted_question, looking, questions, again;
    /* what the virtual pad shows, and what must never happen */
    ScePadData last;
    uint32_t leaked, game_presses, game_got, beside_game, early_cross, stuck;
    int wrong, second_reader;
} W;
static int is(const char *name) { return strstr(W.scenario, name) != NULL; }
static uint64_t ms(void) { return W.us / 1000; }
static int between(uint64_t from, uint64_t to) { return from && ms() >= from && ms() < to; }
static void system_call(void) { if (W.wake_at && ms() < W.wake_at + 12000) W.early_calls++; }
static int overlay(void) { return between(W.overlay_from, W.overlay_to); }
static int in_front(void) { return W.game_to_front && ms() >= W.game_to_front && !W.home_from && !overlay(); }
/* One standard pad for a user: the one that was there first. */
static int first_is_virtual(void) {
    if (!W.pad || !W.ds4_on) return W.pad;
    if (is("ds4-always-first")) return 0;
    return W.flipped || W.ds4_since > W.added_at;
}
static void klog(const char *format, ...) {
    char line[256];
    va_list list; va_start(list, format); vsnprintf(line, sizeof line, format, list); va_end(list);
    if (write(W.klog[1], line, strlen(line)) < 0) abort();
}
static void table(void) {
    klog("<118>[SceShellUI][Pss] ConnectedDeviceStatus: count=3\n");
    if (W.ds4_on) klog("<118>[SceShellUI][Pss]   [o][0x%016x][0x1c15c72f][DUALSHOCK4]\n", W.ds4_id);
    if (W.pad) klog("<118>[SceShellUI][Pss]   [o][0x000000000005030d][0x%08x][DUALSENSE ]\n",
                    W.bound ? USER : 0xffffffffu);
}

static int sim_usleep(unsigned us) {
    W.us += us;
    /* Rest mode: one pause takes twenty minutes. */
    if (W.slept == 1 && (in_front() || (is("rest-early") && W.pad && ms() > W.added_at + 300))) {
        W.slept = 2; W.us += 1200ull * 1000000; W.wake_at = ms();
    }
    if (W.off_at && ms() >= W.off_at) {
        W.off_at = 0; W.ds4_on = 0; W.lost_at = ms(); W.lost_id = W.ds4_id;
        W.removed_line_at = ms() + 15;
    }
    if (W.stop_at && ms() >= W.stop_at) {   /* in the middle of a press */
        int fd = (open)(POORDS4_DATA_DIR "/stop-vpad-probe", O_CREAT | O_WRONLY, 0600);
        if (fd >= 0) close(fd);
        W.stop_at = 0;
    }
    if (is("quiet-removal")) W.removed_line_at = 0;
    if (W.added_line_at && ms() >= W.added_line_at) {
        W.added_line_at = 0;
        klog("<118>#LOGIN MGR# Receive Event : SCE_MBUS_EVENT_DEVICE_ADDED [DeviceId:0x%x][type:1][subType:2][capabilityBattery:1]\n", W.ds4_id);
    }
    if (W.removed_line_at && ms() >= W.removed_line_at) {
        W.removed_line_at = 0;
        klog("<118>[Umm] processMbusEvent() event=DEVICE_REMOVED deviceId=0x%x deviceType=2 userId=0x1c15c72f(471189295)\n", W.lost_id);
        klog("<118>#LOGIN MGR# Receive Event : SCE_MBUS_EVENT_DEVICE_REMOVED [DeviceId:0x%x][SubType:2][REASON:1]\n", W.lost_id);
        table();
    }
    if (W.on_at && ms() >= W.on_at) {
        W.on_at = 0; W.ds4_on = 1; W.ds4_since = ms(); W.flipped = 0; W.id_attempts = 0;
        if (!is("same-id")) W.ds4_id += 0x60000;
        klog("<118>[Umm] processMbusEvent() event=DEVICE_ADDED deviceId=0x%x deviceType=2 userId=0x0(0)\n", W.ds4_id);
        W.returns++;
        if (is("quiet-removal")) W.added_line_at = ms() + 1800;     /* every connection is reported twice */
        if (W.returns == 1 && is("flickers-at-once")) {
            klog("<118>[Umm] processMbusEvent() event=DEVICE_REMOVED deviceId=0x%x deviceType=2 userId=0x0(0)\n", W.ds4_id);
            W.ds4_on = 0; W.on_at = ms() + 3000;
        }
        if (W.returns == 1 && is("flickers-late")) { W.off_at = ms() + 700; W.on_at = ms() + 4000; }
        if (is("ds4-screen")) klog("<118>#LOGIN MGR# uri=psaccounts:login?deviceId=%u&secret=1\n", W.ds4_id);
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
    if (id == W.ds4_id && user == USER) {
        if (is("rebind-refused")) return (int32_t)0x80b60002;
        if (is("rebind-flips")) W.flipped = 1;
        table();
        return 0;
    }
    if (id != VPAD || user != USER || !W.pad) W.wrong = 1;
    if (is("bind-refused") || (is("bind-late") && ms() < W.added_at + 300)) return (int32_t)0x80b60002;
    W.bound = 1;
    table();
    return 0;
}
static void *sim_dlopen(const char *name, int mode) { (void)name; (void)mode; return &W; }
static void *sim_dlsym(void *library, const char *name) {
    (void)library;
    if (strstr(name, "Unbind")) return NULL;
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

/* A connection that cannot be opened. */
static int refuses(void) {
    return (is("flickers-late") && W.returns == 1) || (is("third-refused") && W.returns == 3);
}
/* The process that the reader runs in. */
static int32_t own_device_open(uint64_t id, int32_t type, int32_t index, const void *parameter) {
    if (type || index || parameter) W.wrong = 1;
    if (is("id-refused") || refuses() || !W.ds4_on || id != W.ds4_id) return (int32_t)0x80920008;
    if (W.own_id) W.wrong = 1;
    W.own_id = (uint32_t)id;
    return OWN_ID;
}
static int remote_reader_copyout(pid_t pid, intptr_t at, void *out, size_t n) {
    if (pid != 50 || at < ARGS || at + n > ARGS + sizeof W.remote) { W.wrong = 1; return -1; }
    memcpy(out, (uint8_t *)&W.remote + (at - ARGS), n);
    return 0;
}
static int mdbg_copyout(pid_t pid, intptr_t at, void *out, size_t n) {
    if (pid != 50 || at != TRAP || n != 1) W.wrong = 1;
    *(uint8_t *)out = W.trap;
    return 0;
}
static int pt_io_write(pid_t pid, intptr_t at, const void *in, size_t n) {
    if (pid != 50 || !W.attached) W.wrong = 1;
    if (at == TRAP && n == 1 && (W.protection & PROT_WRITE)) W.trap = *(const uint8_t *)in;
    else if (at >= ARGS && at + n <= ARGS + sizeof W.remote) memcpy((uint8_t *)&W.remote + (at - ARGS), in, n);
    else W.wrong = 1;
    return 0;
}
static int sys_ptrace(int request, pid_t pid, char *address, int data) {
    (void)address; (void)data;
    system_call();
    if (pid != 50 || W.attached == (request == PT_ATTACH)) W.wrong = 1;
    W.attached = request == PT_ATTACH;
    if (!W.attached && (W.trap != 0x55 || W.protection != (PROT_READ | PROT_EXEC))) W.wrong = 1;
    return 0;
}
static pid_t sim_waitpid(pid_t pid, int *status, int options) { (void)status; (void)options; return pid; }
#define waitpid sim_waitpid
static int get_lib(pid_t pid, const char *name, uint32_t *library) {
    (void)pid; if (strcmp(name, "libScePad")) W.wrong = 1;
    *library = 66; return 0;
}
static intptr_t resolve_sym(pid_t pid, uint32_t library, const char *name) {
    if (library != 66) W.wrong = 1;
    if (pid == getpid()) return (intptr_t)own_device_open;
    return !strcmp(name, "scePadDeviceOpen") ? 1 : !strcmp(name, "scePadOpen") ? 2 : !strcmp(name, "scePadClose") ? 3 : 0;
}
static intptr_t kernel_dynlib_fini_addr(pid_t pid, uint32_t library) { (void)pid; (void)library; return is("no-fini") ? 0 : TRAP; }
static intptr_t kernel_dynlib_init_addr(pid_t pid, uint32_t library) { (void)pid; (void)library; return TRAP; }
static int kernel_get_vmem_protection(pid_t pid, intptr_t at, size_t n) { (void)pid; (void)at; (void)n; return W.protection; }
static int kernel_set_vmem_protection(pid_t pid, intptr_t at, size_t n, int protection) {
    if (pid != 50 || at != TRAP || n != 16) W.wrong = 1;
    W.protection = protection; return 0;
}
static int remote_find(int32_t handle) {
    for (int i = 0; i < 8; i++) if (handle && W.slot[i].handle == handle) return i;
    return -1;
}
static int32_t remote_open(uint32_t id) {
    for (int i = 0; i < 8; i++) if (!W.slot[i].handle) {
        W.slot[i].handle = id ? 0x5000000 + (++W.opened << 8) : USER_HANDLE;
        W.slot[i].id = id;
        return W.slot[i].handle;
    }
    W.wrong = 1;
    return -1;
}
static void remote_close(int32_t handle) {
    int i = remote_find(handle);
    if (i < 0) W.wrong = 1; else W.slot[i].handle = 0;
}
static int64_t pt_call(pid_t pid, intptr_t fn, intptr_t trap, uint64_t a, uint64_t b, uint64_t c,
                       uint64_t d, uint64_t e, uint64_t f) {
    system_call();
    if (pid != 50 || !W.attached || trap != TRAP || W.trap != 0xcc || b || c || d || e || f) W.wrong = 1;
    if (fn == 3) { remote_close((int32_t)a); return 0; }
    if (fn == 2) {
        if (a != USER || remote_find(USER_HANDLE) >= 0) W.wrong = 1;
        return remote_open(0);
    }
    W.id_attempts++;
    if (is("id-refused") || is("reader-refused") || refuses() || (is("one-handle") && remote_find(USER_HANDLE) >= 0) ||
        (is("id-late") && W.ds4_since && W.id_attempts < 5) || !W.ds4_on || a != W.ds4_id) return 0x80920008;
    return remote_open((uint32_t)a);
}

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
    W.reader = 1;
    W.remote.input.pad_handle = remote_open(0); W.remote.input.close_pad_on_exit = !is("not-the-owner");
    source->user_id = USER; source->pad_index = 0; source->pad_handle = 0x3030300; source->ds4_connected = 1;
    *pid = 50; *args = ARGS;
    poords4_log("[PoorDS4] source candidate user=0x%08x index=1 handle=0x809b0003 "
                "device_id_call=0xffffffff device_id=0xffffffff prefix64=", USER);
    poords4_log("00");
    poords4_log("\n");
    if (!is("ds4-nameless")) {
        poords4_log("[PoorDS4] source candidate user=0x%08x index=0 handle=0x03030300 "
                    "device_id_call=0x00000000 device_id=0x%08x prefix64=", USER, W.ds4_id);
        poords4_log("%02x", 1);
        poords4_log("\n");
    }
    return 0;
}
int wireless_ds4_remote_reader_stop(pid_t pid, intptr_t args) {
    system_call();
    if (pid != 50 || args != ARGS || !W.reader || W.own_id) W.wrong = 1;
    W.reader = 0;
    if (W.remote.input.close_pad_on_exit) remote_close(W.remote.input.pad_handle);
    /* A handle that was there before the reader belongs to that process. */
    if (is("not-the-owner")) remote_close(USER_HANDLE);
    for (int i = 0; i < 8; i++) if (W.slot[i].handle) W.wrong = 1;
    return 0;
}
/* The buttons that the player holds right now. */
static uint32_t player(void) {
    uint32_t buttons = 0;
    if (W.looking && W.button_from && ms() >= W.button_from) {
        /* Answers what there is to see when the button goes down. */
        int yes = W.looking == 1 ? W.beside_game != 0 : W.game_got != 0;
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
/* What a handle gives: a user's one follows the first pad, the other kind
 * belongs to one connection of one device. */
static int32_t sample(uint32_t id, ScePadData *pad) {
    memset(pad, 0, sizeof *pad);
    pad->leftStick.x = 127; pad->leftStick.y = 128; pad->rightStick.x = 129; pad->rightStick.y = 128;
    pad->timestamp = W.us / 8333 * 8333;
    if (is("reads-virtual") && W.pad) id = 0;
    if (id && (!W.ds4_on || id != W.ds4_id)) return (int32_t)0x80920008;
    if (!id && (first_is_virtual() || (is("reads-virtual") && W.pad))) {
        uint64_t at = pad->timestamp;
        *pad = W.last;
        pad->timestamp = at;
        pad->connected = 1;
    } else if (W.ds4_on) {
        pad->connected = 1;
        pad->buttons = player();
    }
    return 0;
}
int wireless_ds4_remote_reader_read(pid_t pid, intptr_t args, void *out, uint32_t n, uint32_t *sequence) {
    ScePadData pad;
    int i = remote_find(W.remote.input.pad_handle);
    if (pid != 50 || args != ARGS || i < 0 || W.attached) { W.wrong = 1; return -1; }
    if (sample(W.slot[i].id, &pad) != 0) return -1;
    if (W.slot[i].id && !W.remote.discovery.disabled) W.wrong = 1;
    memcpy(out, &pad, n);
    *sequence = (uint32_t)(W.us / 8333) * 2 + 2;
    return 0;
}
int32_t scePadOpen(int32_t user, int32_t type, int32_t index, const void *parameter) {
    if (user != USER || type || index || parameter || W.own_user) W.wrong = 1;
    if (is("open-refused")) return (int32_t)0x80920004;
    W.own_user = 1;
    return OWN_USER;
}
int32_t scePadClose(int32_t handle) {
    if (handle == OWN_USER && W.own_user) W.own_user = 0;
    else if (handle == OWN_ID && W.own_id) W.own_id = 0;
    else W.wrong = 1;
    return 0;
}
int32_t scePadReadState(int32_t handle, void *out) {
    if (handle == OWN_USER ? !W.own_user : handle != OWN_ID || !W.own_id) W.wrong = 1;
    return sample(handle == OWN_ID ? W.own_id : 0, out);
}
int32_t scePadGetDeviceId(int32_t handle, int32_t *id) {
    if (handle != OWN_USER || !W.own_user) W.wrong = 1;
    *id = first_is_virtual() ? VPAD : (int32_t)W.ds4_id;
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
        else { W.game_presses++; W.game_got += (unsigned)first_is_virtual(); }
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
        if (strstr(text, "still react") && is("home-dead")) W.button = 4;
        W.looking = strstr(text, "react now") ? 1 : strstr(text, "game react") || strstr(text, "Does it react") ? 2 : 0;
        if (strstr(text, "Does it react") && is("drops-after-return") && !W.dropped) {
            W.dropped = 1;
            W.off_at = W.press_to = ms() + 500; W.on_at = W.off_at + 5000;
        }
        if (is("lost-for-good")) { W.off_at = ms() + 500; W.button_from = W.button_to = 0; }
        W.home_from = 0;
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
        int first = W.off_requests++ == 0;
        W.home_from = 0; W.off_at = ms() + 9000;
        W.on_at = is(first ? "stays-off-first" : "stays-off-later") ? 0 : W.off_at + (is("back-at-once") ? 10 : 6000);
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
    W.ds4_id = 0x30300;
    W.slept = is("rest-early");
    W.trap = 0x55; W.protection = PROT_READ | PROT_EXEC;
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
           W.pad, W.added, W.deleted, W.reader, W.elevated, W.wrong || W.own_user || W.own_id || W.attached, W.leaked, W.early_calls, W.second_reader,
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
            "reader_before", "by_id", "reader_by_id", "add", "bind", "loop_both", "user_screen_requests",
            "first_both", "rebind", "first_rebound", "return_pad_first", "loop_pad_first", "first_pad_first",
            "home_reacts", "game_seen", "first_played", "game_reacts", "game_double_input", "ds4_message",
            "return_reconnect", "first_reconnect", "game_reacts_again", "virtual_pad_removed", "finished")}, {
            "reader_before": "ok", "by_id": "reader", "reader_by_id": "ok", "add": "ok", "bind": "ok",
            "loop_both": "no", "user_screen_requests": "0", "first_both": "ds4", "rebind": "ok",
            "first_rebound": "ds4", "return_pad_first": "yes", "loop_pad_first": "no", "first_pad_first": "virtual",
            "home_reacts": "yes", "game_seen": "yes", "first_played": "virtual", "game_reacts": "yes",
            "game_double_input": "no", "ds4_message": "no", "return_reconnect": "yes", "first_reconnect": "virtual",
            "game_reacts_again": "yes", "virtual_pad_removed": "yes", "finished": "yes"})
        self.assertIn("byte3_peak=200 byte4_peak=90", text)
        self.assertRegex(text, r"table_added=seen devices=2 ds4=1 virtual_listed=1 virtual_user=0x1c15c72f")
        self.assertRegex(text, r"by_id=reader id=0x90300")
        self.assertRegex(text, r"unbind_user=0 unbind=0")
        # The virtual pad stays when the DS4 goes off.
        self.assertEqual((world["added"], world["deleted"]), ("1", "1"))
        self.assertGreater(int(world["game_presses"]), 500)
        self.assertIn("test complete, thank you", screen)

    def test_ways_to_be_first(self):
        # Assigning the DS4 again is enough: nobody has to turn it off for that.
        results, _, _, screen = self.play("rebind-flips")
        self.assertEqual((results["first_rebound"], results["game_reacts"], results["finished"]),
                         ("virtual", "yes", "yes"))
        self.assertNotIn("return_pad_first", results)
        self.assertLess(screen.index("start a PS5 game"), screen.index("turn the DS4 off"))
        results, _, _, _ = self.play("rebind-refused")
        self.assertEqual((results["rebind"], results["game_reacts"]), ("failed", "yes"))
        # This process cannot tell: the game still gets its chance.
        results, _, _, _ = self.play("open-refused")
        self.assertEqual((results["first_pad_first"], results["game_reacts"]), ("unknown", "yes"))
        # Nothing helps: that is a result as well, and the player is done.
        results, _, _, screen = self.play("ds4-always-first")
        self.assertEqual((results["first_pad_first"], results["game_reacts"], results["finished"]),
                         ("ds4", "no", "yes"))
        self.assertNotIn("return_reconnect", results)
        self.assertEqual(screen.count("turn the DS4 off"), 1)

    def test_reading_by_id(self):
        results, _, text, _ = self.play("one-handle")
        self.assertEqual((results["by_id"], results["finished"]), ("reader", "yes"))
        self.assertIn("open by id again, first result=0x80920008", text)
        results, _, _, _ = self.play("no-fini")
        self.assertEqual((results["by_id"], results["finished"]), ("reader", "yes"))
        results, _, text, _ = self.play("id-late")
        self.assertEqual((results["return_pad_first"], results["finished"]), ("yes", "yes"))
        self.assertIn("by_id=reader id=0x90300", text)
        results, _, _, _ = self.play("not-the-owner")
        self.assertEqual((results["by_id"], results["finished"]), ("reader", "yes"))
        results, _, _, _ = self.play("reader-refused")
        self.assertEqual((results["by_id"], results["game_reacts_again"], results["finished"]), ("own", "yes", "yes"))
        # Without that there is no use in a second pad.
        for scenario in ("id-refused", "ds4-nameless"):
            with self.subTest(scenario):
                results, world, _, screen = self.play(scenario)
                self.assertEqual((world["added"], results["finished"]), ("0", "early"))
                self.assertIn("No virtual controller was added", screen)

    def test_home_screen_that_needs_the_virtual_pad(self):
        results, world, _, _ = self.play("home-dead keeps-it-on", beside_game=None)
        self.assertEqual((results["home_reacts"], results["finished"]), ("no", "yes"))
        self.assertGreater(int(world["beside_game"]), 0)

    def test_only_a_ps5_game_in_front_gets_input(self):
        # play() also checks that nothing was pressed beside the game.
        _, world, text, _ = self.play("overlay")
        self.assertIn("in front=0 focus=0x60000042 overlay=1", text)
        self.assertGreater(int(world["game_presses"]), 500)
        results, world, _, _ = self.play("ps4-game")
        self.assertEqual((results["game_seen"], results["game_reacts"], world["game_presses"]), ("no", "no", "0"))

    def test_ds4_drops_during_the_game(self):
        for scenario in ("drops-in-game", "drops-in-game same-id"):
            with self.subTest(scenario):
                results, world, text, _ = self.play(scenario)
                self.assertEqual((results["return_play"], results["return_reconnect"]), ("yes", "yes"))
                self.assertEqual((world["added"], world["deleted"]), ("1", "1"))
                self.assertIn("reported=1", text)
                self.assertEqual(results["finished"], "yes")

    def test_reconnection(self):
        results, world, _, _ = self.play("back-at-once")
        self.assertEqual((results["return_reconnect"], results["finished"]), ("yes", "yes"))
        # Once more, while a button is held and the probe only waits.
        results, world, _, _ = self.play("drops-after-return")
        self.assertEqual((results["return_question"], results["game_reacts_again"]), ("yes", "yes"))
        self.assertEqual((results["finished"], world["added"]), ("yes", "1"))
        # Back and off again before it could be read, and off without a line.
        for scenario in ("flickers-at-once", "flickers-late", "quiet-removal"):
            with self.subTest(scenario):
                results, _, _, _ = self.play(scenario)
                self.assertEqual((results["return_pad_first"], results.get("return_reconnect"), results["finished"]),
                                 ("yes", "yes", "yes"))
        # A question without the DS4 leads nowhere.
        results, _, _, _ = self.play("drops-after-return third-refused")
        self.assertEqual((results["game_reacts_again"], results["finished"]), ("lost", "early"))
        results, _, _, _ = self.play("keeps-it-on")
        self.assertEqual((results["return_pad_first"], results["game_reacts"], results["finished"]),
                         ("not-tested", "no", "yes"))
        results, world, _, _ = self.play("lost-for-good")
        self.assertEqual((results["home_reacts"], results["finished"]), ("lost", "early"))
        self.assertLess(int(world["seconds"]), 180)
        for scenario, key in (("stays-off-first", "return_pad_first"), ("stays-off-later", "return_reconnect")):
            with self.subTest(scenario):
                results, _, _, screen = self.play(scenario)
                self.assertEqual((results[key], results["finished"]), ("no", "early"))
                self.assertIn("stopped early", screen)

    def test_old_log_lines(self):
        # The log starts with an earlier removal of the DS4, under the same id.
        results, _, text, _ = self.play("ready-at-once")
        self.assertEqual((results["reader_before"], results["finished"]), ("ok", "yes"))
        # The reader writes this line in pieces.
        self.assertRegex(text, r"device_id=0x00030300 prefix64=01\n")

    def test_user_screens(self):
        results, _, _, _ = self.play("user-screen")
        self.assertEqual(results["user_screen_requests"], "1")
        _, _, text, _ = self.play("ds4-screen")
        self.assertRegex(text, r"who uses pad 0x90300 \(not ours\)")
        self.assertRegex(text, r"return_pad_first=yes after=\d+ms user_screens=0 other_screens=1")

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
        results, world, _, _ = self.play("no-flags", beside_game=None)
        self.assertEqual((results["home_reacts"], results["game_reacts"]), ("yes", "yes"))

    def test_rest_mode_waits_before_cleanup(self):
        results, world, _, _ = self.play("rest-mode")
        self.assertEqual(results["finished"], "early")
        self.assertEqual(world["deleted"], "1")
        # While the probe sends its own markers.
        results, world, _, _ = self.play("rest-early")
        self.assertEqual((results["finished"], world["deleted"]), ("early", "1"))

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
