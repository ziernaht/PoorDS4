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
    CHECK(!probe_only_ds4(&table, 0x1c15c72f, 0));
    CHECK(probe_table_line(&table, "<118>ScePsP[TID:0x1892e]: ConnectedDeviceStatus: count=3"));
    CHECK(probe_table_line(&table, ROW));
    CHECK(probe_table_line(&table, "<118>  [o][0x000000000005030d][0xffffffff][DUALSENSE ]"));
    CHECK(table.count == 2 && table.device[1].kind == PROBE_PAD_DUALSENSE);
    CHECK(probe_only_ds4(&table, 0x1c15c72f, 0x5030d) == 0x30300);
    CHECK(!probe_only_ds4(&table, 0x1c15c730, 0x5030d));
    CHECK(!probe_only_ds4(&table, 0x1c15c72f, 0x30300));
    CHECK(probe_table_find(&table, 0x5030d)->user == 0xffffffff);
    CHECK(probe_table_line(&table, ROW) && table.count == 2);
    CHECK(probe_table_line(&table, "  [o][0x0000000000040301][0x1c15c72f][DUALSHOCK4]"));
    CHECK(!probe_only_ds4(&table, 0x1c15c72f, 0x5030d));
    CHECK(probe_table_line(&table, "ConnectedDeviceStatus: count=0") && table.count == 0);
    for (unsigned i = 1; i < 20; i++) {
        char text[96];
        snprintf(text, sizeof text, "[o][0x%016x][0x1c15c72f][%s]", i, i == 1 ? "DUALSHOCK4" : "OTHER");
        CHECK(probe_table_line(&table, text));
    }
    CHECK(table.overflow && !probe_only_ds4(&table, 0x1c15c72f, 0));
    CHECK(!probe_device_row("[o][0x][0x1][DUALSHOCK4]", &row));
    CHECK(!probe_device_row("[o][0x30300][0x1c15", &row));
    CHECK(!probe_device_row("[o][0x0][0x1][DUALSHOCK4]", &row));

    CHECK(probe_added_device("<118>#LOGIN MGR# Receive Event : SCE_MBUS_EVENT_DEVICE_ADDED "
        "[DeviceId:0x5030d][type:1][subType:22][capabilityBattery:0]", &type) == 0x5030d && type == 22);
    CHECK(probe_added_device("<118>[Umm] processMbusEvent() event=DEVICE_ADDED deviceId=0x11030d "
        "deviceType=7 userId=0x0(0)", &type) == 0x11030d && type == 7);
    CHECK(!probe_added_device("eventType=DeviceAdded / deviceId=0xa030d(656141) / userId=0xffffffff", &type));
    CHECK(!probe_added_device("event=DEVICE_FUNCTION_CHANGED deviceId=0xa030d deviceType=22", &type));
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
    ProbeHidReport report;
    const uint8_t *bytes = (const uint8_t *)&report;
    in.buttons = 0x4006; in.leftStick.x = 1; in.leftStick.y = 2; in.rightStick.x = 3; in.rightStick.y = 4;
    in.analogButtons.l2 = 5; in.analogButtons.r2 = 6; in.quat.w = 0.5f;
    probe_hid_report(&report, &in);
    CHECK(report.buttons == 0x4006 && !memcmp(bytes + 0x10, "\1\2\3\4\5\6\0\1", 8));
    CHECK(report.orientation[3] == 0.5f && !report.orientation[0]);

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
#define DS4 0x30300
#define VPAD 0x5030d
typedef int32_t (*Call)(uint64_t, int32_t);
static struct {
    uint64_t us;
    const char *scenario;
    int klog[2], ds4_on, ds4_listed, reader, reader_dead, pad, deleted, bound, removed, remote_calls;
    int trap_written, attached, elevated, slept, early_calls;
    uint64_t button_from, button_to, off_at, on_at, wake_at, remote_at;
    uint32_t button;
    ScePadData last;
    uint32_t leaked, real_inserts, right_seen;
    int questions, playing, muted_question, wrong_device, second_reader;
    int ways, hid_opened, pad_by_driver, dead_input, disconnects, looking;
    uint64_t authid, added_at;
} W;
static int is(const char *name) { return strstr(W.scenario, name) != NULL; }
static uint64_t ms(void) { return W.us / 1000; }
static void system_call(void) { if (W.wake_at && ms() < W.wake_at + 12000) W.early_calls++; }
static void klog(const char *line) {
    if (write(W.klog[1], line, strlen(line)) < 0) abort();
}
static void table(void) {
    char text[256];
    if (is("no-table") || is("silent-klog")) return;
    klog("<118>ScePsP[TID:0x1892e]: ConnectedDeviceStatus: count=3\n");
    if (W.ds4_listed) klog(is("id-of-another-pad")
        ? "<118>  [o][0x0000000000030300][0x1c15c72f][DUALSENSE ]\n"
        : "<118>  [o][0x0000000000030300][0x1c15c72f][DUALSHOCK4]\n");
    if (is("two-ds4")) klog("<118>  [o][0x0000000000030301][0x1c15c72f][DUALSHOCK4]\n");
    if (W.pad) {
        snprintf(text, sizeof text, "<118>  [o][0x000000000005030d][0x%08x][DUALSENSE ]\n",
                 W.bound ? USER : 0xffffffffu);
        klog(text);
    }
}

/* A pad appears. 13.60 answered 0x803b0001 when it was to be the DS4's own user's. */
static void pad_added(void) {
    if (W.pad) W.wrong_device = 1;      /* never two */
    W.pad = 1; W.added_at = ms();
    if (is("silent-klog")) return;
    if (is("two-new-pads"))
        klog("event=DEVICE_ADDED deviceId=0x11030d deviceType=22 userId=0x0(0)\n");
    klog("<118>#LOGIN MGR# Receive Event : SCE_MBUS_EVENT_DEVICE_ADDED [DeviceId:0x5030d][type:1][subType:22][capabilityBattery:0]\n");
    klog("<118>[Umm] processMbusEvent() event=DEVICE_ADDED deviceId=0x5030d deviceType=22 userId=0x0(0)\n");
    if (is("user-screen")) klog("<118>#LOGIN MGR# uri=psaccounts:login?deviceId=328461&deviceUniqueId=46&secret=1\n");
    table();
}
static int32_t delivered(uint32_t buttons) {
    if (buttons) W.real_inserts++;
    if (W.muted_question) W.leaked |= buttons & 6;
    W.leaked |= buttons & 0x80000000;
    return 0;
}
static int32_t pad_deleted(void) {
    system_call();
    if (W.last.buttons) W.leaked |= 0x40000000;
    W.pad = 0; W.deleted++;
    return 0;
}

static int sim_usleep(unsigned us) {
    W.us += us;
    /* Rest mode: one pause takes twenty minutes. */
    if (W.slept == 1 && ms() > W.button_from - 15000) {
        W.slept = 2; W.us += 1200ull * 1000000; W.wake_at = ms();
    }
    if (W.off_at && ms() >= W.off_at) { W.off_at = 0; W.ds4_on = W.ds4_listed = 0; W.removed = 0; }
    if (W.on_at && ms() >= W.on_at) {
        W.on_at = 0; W.ds4_on = W.ds4_listed = 1;
        W.reader_dead = !is("reader-resumes");
        table();
    }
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
        W.hid_opened++;
        return dup(W.klog[0]);
    }
    if (strcmp(path, "/dev/klog")) return open(path, flags, (flags & O_CREAT) ? mode : 0);
    if (is("no-klog")) { errno = EBUSY; return -1; }
    return dup(W.klog[0]);
}
static int sim_connect(int fd, const struct sockaddr *to, socklen_t n) {
    (void)fd; (void)to; (void)n; errno = ECONNREFUSED; return -1;
}
static pid_t sim_waitpid(pid_t pid, int *status, int options) { (void)status; (void)options; return pid; }
static int sim_ioctl(int fd, unsigned long request, void *argument) {
    system_call();
    if (fd < 0 || !W.hid_opened) W.wrong_device = 1;
    if (request == 0xc018482aUL) {
        struct { uint32_t command, reserved; uint8_t *data; int32_t *out; } *add = argument;
        uint32_t user;
        memcpy(&user, add->data + 0x1c, 4);
        if (add->command != 3 || add->data[0] != 3 || add->data[0x20] != 1 || user != 1) W.wrong_device = 1;
        W.ways |= 1;
        if (is("driver-refused")) { errno = EPERM; return -1; }
        pad_added();
        W.pad_by_driver = 1;
        *add->out = is("driver-nameless") ? 0 : VPAD;
        return 0;
    }
    if (request == 0x8018482cUL) {
        struct { uint32_t handle, reserved; const uint8_t *data; void *out; } *insert = argument;
        uint32_t buttons;
        if (insert->handle != VPAD || !W.pad || is("insert-dead")) { errno = EINVAL; return -1; }
        memcpy(&buttons, insert->data + 0x0c, 4);
        if (insert->data[0x17] != 1) W.wrong_device = 1;
        W.last.buttons = buttons;
        memcpy(&W.last.leftStick, insert->data + 0x10, 2);
        memcpy(&W.last.rightStick, insert->data + 0x12, 2);
        W.dead_input = 0;
        return delivered(buttons);
    }
    struct { uint32_t command, reserved, handle, reserved2; } *del = argument;
    if (request != 0x80104850UL || del->command != 5 || del->handle != VPAD || !W.pad) W.wrong_device = 1;
    if (is("undeletable")) { errno = EINVAL; return -1; }
    return pad_deleted();
}
static int32_t bind_device(uint64_t id, int32_t user) {
    system_call();
    if (id != VPAD || user != USER || !W.pad) W.wrong_device = 1;
    if (is("bind-late") && ms() < W.added_at + 300) return (int32_t)0x80b60002;
    if (is("bind-needs-removal") && !W.removed) return (int32_t)0x80b60003;
    if (is("remote-bind")) return (int32_t)0x80b60001;
    W.bound = 1;
    return 0;
}
static int32_t disconnect_device(uint64_t id) {
    system_call();
    if (id != DS4) W.wrong_device = 1;
    W.removed = 1; W.disconnects++; W.ds4_listed = 0;
    if (is("removal-powers-off")) { W.ds4_on = 0; W.on_at = ms() + 9000; }
    klog("<118>#LOGIN MGR# Receive Event : SCE_MBUS_EVENT_DEVICE_REMOVED [DeviceId:0x30300]\n");
    table();
    return 0;
}
static void *sim_dlopen(const char *name, int mode) { (void)name; (void)mode; return &W; }
static void *sim_dlsym(void *library, const char *name) {
    (void)library;
    if (!strcmp(name, "sceMbusBindDeviceWithUserId")) return (void *)(uintptr_t)bind_device;
    return (void *)(uintptr_t)disconnect_device;
}
#define usleep sim_usleep
#define clock_gettime sim_clock_gettime
#define open sim_open
#define ioctl(fd, request, argument) sim_ioctl(fd, request, argument)
#define connect sim_connect
#define waitpid sim_waitpid
#define dlopen sim_dlopen
#define dlsym sim_dlsym

uint64_t kernel_get_ucred_authid(pid_t pid) { (void)pid; return 7; }
int kernel_get_ucred_caps(pid_t pid, uint8_t *caps) { (void)pid; memset(caps, 1, 16); return 0; }
int kernel_set_ucred_authid(pid_t pid, uint64_t id) { (void)pid; W.authid = id; W.elevated = id != 7; return 0; }
int kernel_set_ucred_caps(pid_t pid, const uint8_t *caps) { (void)pid; (void)caps; return 0; }
uint32_t kernel_get_fw_version(void) { return 0x13600000; }
int kernel_get_vmem_protection(pid_t p, intptr_t a, size_t n) { (void)p; (void)a; (void)n; return 5; }
int kernel_set_vmem_protection(pid_t p, intptr_t a, size_t n, int x) { (void)p; (void)a; (void)n; (void)x; return 0; }
intptr_t kernel_dynlib_init_addr(pid_t p, uint32_t h) { (void)p; (void)h; return 0x5000; }
intptr_t kernel_dynlib_fini_addr(pid_t p, uint32_t h) { (void)p; (void)h; return 0x6000; }
int mdbg_copyout(pid_t p, intptr_t a, void *out, size_t n) { (void)p; (void)a; memset(out, 0x55, n); return 0; }
static size_t find_pids(const char *name, pid_t *pids, size_t max) {
    (void)max; pids[0] = 60; return !strcmp(name, "SceShellUI");
}
static int sys_ptrace(int request, pid_t pid, caddr_t address, int data) {
    (void)pid; (void)address; (void)data; system_call();
    if (request == (int)PT_ATTACH) W.attached++;
    if (request == (int)PT_DETACH) W.attached--;
    return 0;
}
static int get_lib(pid_t pid, const char *name, uint32_t *handle) { (void)pid; (void)name; *handle = 3; return 0; }
static intptr_t resolve_sym(pid_t pid, uint32_t lib, const char *name) { (void)pid; (void)lib; (void)name; return 0x7000; }
static int pt_io_write(pid_t pid, intptr_t to, const void *from, size_t n) {
    (void)pid; (void)to; (void)n; W.trap_written = *(const uint8_t *)from == 0xcc; return 0;
}
static int64_t pt_call(pid_t pid, intptr_t fn, intptr_t trap, uint64_t a, uint64_t b, uint64_t c,
                       uint64_t d, uint64_t e, uint64_t f) {
    (void)pid; (void)fn; (void)trap; (void)c; (void)d; (void)e; (void)f;
    if (a != VPAD || b != USER || !W.trap_written) W.wrong_device = 1;
    W.remote_calls++;
    if (is("bind-needs-removal") && !W.removed) return 0x80b60003;
    W.bound = 1;
    return 0;
}

void wireless_ds4_quiet_discovery(int quiet) { (void)quiet; }
int wireless_ds4_remote_reader_start(const int32_t *users, uint32_t count, PoorDS4PadSource *source,
                                     pid_t *pid, intptr_t *args) {
    system_call();
    if (W.reader) W.second_reader = 1;
    if (!count || users[0] != USER || !W.ds4_on || ms() < 2000 || is("no-ds4")) return -1;
    poords4_log("[PoorDS4] source candidate user=0x%08x index=1 handle=0x809b0003 "
                "device_id_call=0xffffffff device_id=0xffffffff prefix64=", USER);
    poords4_log("00");
    poords4_log("\n");
    if (!is("no-id")) {
        poords4_log("[PoorDS4] source candidate user=0x%08x index=0 handle=0x030d0301 "
                    "device_id_call=0x00000000 device_id=0x%08x prefix64=", USER, DS4);
        poords4_log("%02x", 1);
        poords4_log("\n");
    }
    W.reader = 1; W.reader_dead = 0;
    source->user_id = USER; source->pad_index = 0; source->pad_handle = 0x30d0301; source->ds4_connected = 1;
    *pid = 50; *args = 0x9000;
    return 0;
}
int wireless_ds4_remote_reader_stop(pid_t pid, intptr_t args) {
    system_call();
    if (pid != 50 || args != 0x9000 || !W.reader) W.wrong_device = 1;
    W.reader = 0;
    return 0;
}
int wireless_ds4_remote_reader_read(pid_t pid, intptr_t args, void *out, uint32_t n, uint32_t *sequence) {
    ScePadData pad;
    (void)pid; (void)args;
    memset(&pad, 0, sizeof pad);
    pad.leftStick.x = 127; pad.leftStick.y = 128; pad.rightStick.x = 129; pad.rightStick.y = 128;
    if (W.ds4_on && !W.reader_dead) {
        pad.connected = 1;
        /* Answers what is on screen when the button goes down. */
        if (W.looking && ms() >= W.button_from) {
            W.looking = 0;
            if (W.dead_input) W.button ^= 6;
        }
        if (ms() >= W.button_from && ms() < W.button_to) pad.buttons = W.button;
        if (W.pad && (is("loop-both") || (is("loop-alone") && W.removed))) pad = W.last;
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
int32_t scePadVirtualDeviceAddDevice(void *p, int32_t type) {
    int32_t *parameter = p;
    int shell = W.authid == 0x4800000000010003, own = parameter[1] == USER;
    system_call();
    if (parameter[0] != 32 || (parameter[1] != 1 && !own) || type != 3 ||
        (!shell && W.authid != 0x3800000000010003)) W.wrong_device = 1;
    W.ways |= own ? 8 : shell ? 4 : 2;
    if (is("all-refused") || (is("needs-shell") && !shell) || (is("needs-own-user") && !own))
        return (int32_t)0x803b0001;
    pad_added();
    return (int32_t)0x803b0006;
}
int32_t scePadVirtualDeviceInsertData(int32_t handle, const void *data) {
    const ScePadData *pad = data;
    system_call();
    if (handle != VPAD || !W.pad) return (int32_t)0x80920003;
    if (is("libpad-insert-fails") || is("insert-dead")) return (int32_t)0x80920023;
    if (is("libpad-insert-ignored")) { W.dead_input = 1; return 0; }
    W.last = *pad;
    return delivered(pad->buttons);
}
int32_t scePadVirtualDeviceDeleteDevice(int32_t handle) {
    system_call();
    if (handle != VPAD || !W.pad) W.wrong_device = 1;
    if (is("undeletable") || (is("libpad-delete-fails") && W.pad_by_driver)) return -1;
    return pad_deleted();
}
int32_t scePadVirtualDeviceGetRemoteSetting(int32_t handle, void *out) {
    uint8_t *setting = out;
    (void)handle;
    setting[3] = W.playing && ms() % 2000 < 300 ? 200 : 0;
    setting[4] = W.playing && ms() % 2000 < 100 ? 90 : 0;
    return 0;
}

/* The player: does what the screen says, about a second later. */
int32_t sceKernelSendNotificationRequest(int a, void *request, size_t n, int b) {
    const char *text = (const char *)request + 45;
    (void)a; (void)n; (void)b;
    system_call();
    printf("SCREEN %s\n", text);
    W.muted_question = strstr(text, "Hold L3 for yes") != NULL;
    if (W.muted_question) {
        W.questions++;
        W.button = strstr(text, "two steps") ? 4 : 2;
        W.looking = strstr(text, "home screen react") != NULL;
        /* The reader flags reports while the system is in front. */
        W.button |= 0x80000000;
        W.button_from = is("silent-player") ? 0 : ms() + 1000;
        W.button_to = is("silent-player") ? 0 : ms() + 2200;
    } else if (strstr(text, "start a PS5 game")) {
        W.playing = 1; W.button = 6; W.button_from = ms() + 20000; W.button_to = ms() + 24000;
        if (is("rest-mode")) W.slept = 1;
        if (is("stop-file")) {
            int fd = (open)(POORDS4_DATA_DIR "/stop-vpad-probe", O_CREAT | O_WRONLY, 0600);
            if (fd >= 0) close(fd);
        }
    } else if (strstr(text, "turn the DS4 off")) {
        W.playing = 0; W.off_at = ms() + 9000; W.on_at = ms() + 15000;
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
    W.ds4_on = W.ds4_listed = 1;
    if (pipe(W.klog) || fcntl(W.klog[0], F_SETFL, O_NONBLOCK)) return 9;
    /* Left over from an earlier connection. */
    klog("<118>ScePsP[TID:0x1892e]: ConnectedDeviceStatus: count=1\n");
    klog("<118>  [o][0x0000000000020300][0x1c15c72f][DUALSHOCK4]\n");
    klog("event=DEVICE_ADDED deviceId=0x20304 deviceType=22 userId=0x0(0)\n");
    int held = -1;
    if (is("bridge-running")) {
        held = (open)(PROBE_LOCK_FILE, O_RDWR | O_CREAT, 0600);
        if (flock(held, LOCK_EX | LOCK_NB)) return 9;
    }
    probe_main();
    printf("WORLD pad=%d deleted=%d reader=%d attached=%d trap=%d elevated=%d wrong=%d leaked=%x "
           "early=%d second=%d remote=%d removed=%d presses=%u questions=%d ways=%d seconds=%llu\n",
           W.pad, W.deleted, W.reader, W.attached, W.trap_written, W.elevated, W.wrong_device, W.leaked,
           W.early_calls, W.second_reader, W.remote_calls, W.disconnects, W.real_inserts, W.questions, W.ways,
           (unsigned long long)(ms() / 1000));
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

    def play(self, scenario, pad_left=0):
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
        expected = {"pad": str(pad_left), "reader": "0", "attached": "0", "trap": "0", "elevated": "0",
                    "wrong": "0", "leaked": "0", "early": "0", "second": "0"}
        self.assertEqual({key: world[key] for key in expected}, expected, text[-3000:])
        self.assertNotIn("secret", text)
        return results, world, text, run.stdout

    def test_decisions(self):
        run = subprocess.run([Path(self.directory.name) / "decisions"], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_complete_run(self):
        results, world, text, _ = self.play("plain")
        for key, value in {
                "reader_before": "ok", "bind": "ok", "add": "ok", "loop_both": "no", "user_screen_requests": "0",
                "user_screen_visible": "yes", "double_input_before_removal": "no", "remove": "ok",
                "reader_after_removal": "ok", "loop_alone": "no", "home_screen_reacts": "yes",
                "game_reacts": "yes", "byte3": None, "return_reconnect": "yes", "loop_reconnect": "no",
                "virtual_pad_removed": "yes", "finished": "yes"}.items():
            if value:
                self.assertEqual(results.get(key), value, key)
        self.assertIn("byte3_peak=200 byte4_peak=90", text)
        self.assertRegex(text, r"table_added=seen devices=2 ds4=1 virtual_listed=1")
        self.assertEqual(world["deleted"], "1")
        self.assertGreater(int(world["presses"]), 100)

    def test_user_screen_in_the_same_batch(self):
        results, _, _, screen = self.play("user-screen")
        self.assertEqual(results["user_screen_requests"], "1")
        self.assertIn("choose your own profile", screen)

    def test_own_process_refused(self):
        results, world, text, _ = self.play("remote-bind")
        self.assertIn("bind=ok by=SceShellUI", text)
        self.assertEqual(world["remote"], "1")

    def test_removal_turns_the_ds4_off(self):
        results, _, _, _ = self.play("removal-powers-off")
        self.assertEqual(results["reader_after_removal"], "lost")
        self.assertEqual(results["return_removal"], "yes")
        self.assertEqual(results["finished"], "yes")

    def test_reader_resumes_by_itself(self):
        _, _, text, _ = self.play("reader-resumes")
        self.assertIn("return_reconnect=yes reader=same", text)

    def test_never_feeds_itself(self):
        for scenario, key in (("loop-both", "loop_both"), ("loop-alone", "loop_alone")):
            with self.subTest(scenario):
                results, _, _, _ = self.play(scenario)
                self.assertEqual(results[key], "yes")
                self.assertNotIn("game_reacts", results)

    def test_removes_only_the_ds4_that_is_read(self):
        # The reader names it, whatever the system's table looks like.
        for scenario in ("plain", "two-ds4", "no-table", "silent-klog", "no-id"):
            with self.subTest(scenario):
                results, world, _, _ = self.play(scenario)
                self.assertEqual(results["remove"], "ok")
                self.assertEqual(world["removed"], "1")
                self.assertEqual(results["finished"], "yes")
        # Without a name, or with a contradiction, none is removed.
        for scenario in ("two-ds4 no-id", "no-table no-id", "id-of-another-pad"):
            with self.subTest(scenario):
                results, world, _, _ = self.play(scenario)
                self.assertEqual(results["remove"], "skipped")
                self.assertEqual(world["removed"], "0")
                self.assertEqual(results["finished"], "yes")

    def test_ways_to_create_the_pad(self):
        for scenario, way, tried in (
                ("plain", "driver-user1", 1), ("silent-klog", "driver-user1", 1),
                ("driver-refused", "libpad-user1", 3), ("no-hid", "libpad-user1", 2),
                ("driver-refused needs-shell", "libpad-user1-shell", 7),
                ("driver-refused needs-own-user", "libpad-ds4user", 15)):
            with self.subTest(scenario):
                results, world, text, _ = self.play(scenario)
                self.assertIn(f"add=ok way={way} insert=libpad", text)
                self.assertEqual(int(world["ways"]), tried)
                self.assertEqual(results["home_screen_reacts"], "yes")
                self.assertEqual(results["finished"], "yes")

    def test_every_way_refused(self):
        results, world, text, screen = self.play("driver-refused all-refused")
        self.assertEqual(results["add"], "refused")
        self.assertEqual(results["finished"], "early")
        self.assertEqual((world["ways"], world["deleted"], world["removed"]), ("15", "0", "0"))
        self.assertEqual(text.count("=0x803b0001"), 3)
        self.assertIn("refused the virtual controller. Nothing was changed.", screen)
        self.assertNotIn("Restart", screen)

    def test_input_path(self):
        _, _, text, _ = self.play("libpad-insert-fails")
        self.assertIn("add=ok way=driver-user1 insert=driver", text)
        self.assertIn("loop_both=no", text)
        results, world, text, _ = self.play("libpad-insert-ignored")
        self.assertEqual(results["home_screen_reacts"], "no")
        self.assertEqual(results["home_screen_reacts_driver"], "yes")
        self.assertIn("input goes on by=driver", text)
        self.assertGreater(int(world["presses"]), 100)

    def test_assignment(self):
        results, world, text, _ = self.play("bind-late")
        self.assertEqual((results["bind"], world["remote"]), ("ok", "0"))
        self.assertNotIn("bind_after_removal", results)
        results, _, _, _ = self.play("bind-needs-removal")
        self.assertEqual((results["bind"], results["bind_after_removal"]), ("failed", "ok"))

    def test_log_lines_stay_whole(self):
        _, _, text, _ = self.play("plain")
        self.assertRegex(text, r"device_id=0x00030300 prefix64=01\n")

    def test_rest_mode_waits_before_cleanup(self):
        results, world, _, _ = self.play("rest-mode")
        self.assertEqual(results["finished"], "early")
        self.assertEqual(world["deleted"], "1")

    def test_stop_file(self):
        results, _, _, _ = self.play("stop-file")
        self.assertEqual(results["finished"], "early")
        self.assertEqual(results["virtual_pad_removed"], "yes")

    def test_no_answers(self):
        results, _, _, _ = self.play("silent-player")
        self.assertEqual(results["home_screen_reacts"], "none")
        self.assertNotIn("home_screen_reacts_driver", results)

    def test_setup_failures_change_nothing(self):
        for scenario in ("no-klog", "no-ds4"):
            with self.subTest(scenario):
                _, world, _, _ = self.play(scenario)
                self.assertEqual(world["deleted"], "0")
        _, _, text, screen = self.play("bridge-running")
        self.assertEqual(text, "")
        self.assertIn("still running. Stop it first", screen)

    def test_unusable_pad(self):
        results, world, _, _ = self.play("insert-dead")
        self.assertEqual(results["add"], "no-input")
        self.assertEqual((results["finished"], world["deleted"]), ("early", "1"))
        results, _, _, _ = self.play("libpad-delete-fails")
        self.assertEqual(results["virtual_pad_removed"], "yes")
        # Nobody named the new pad, so it cannot be removed. The player is
        # told to restart, and no other way is tried on top of it.
        for scenario, tried in (("driver-refused silent-klog", "3"), ("driver-refused two-new-pads", "3"),
                                ("driver-nameless silent-klog", "1")):
            with self.subTest(scenario):
                results, world, _, screen = self.play(scenario, pad_left=1)
                self.assertEqual((results["add"], world["ways"]), ("unknown", tried))
                self.assertIn("Restart the console", screen)
        _, _, _, screen = self.play("undeletable", pad_left=1)
        self.assertIn("could not be removed. Restart", screen)


if __name__ == "__main__":
    unittest.main()
