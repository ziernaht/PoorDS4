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

from fixture_support import function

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

    CHECK(probe_going_down(300, 0) && probe_going_down(0x5550064, 0) && probe_going_down(500, 0));
    CHECK(probe_going_down(0, 0x200001) && !probe_going_down(200, 0x1fffff) && !probe_going_down(0, 0));
    CHECK(probe_rumble_line("9.1 [PoorDS4] DS4 RUMBLE chip open nodes 0.2=1286:2059/81/01\n") == PROBE_RUMBLE_OPEN);
    CHECK(probe_rumble_line("DS4 RUMBLE writer test done, the pad goes on link=0x00b") == PROBE_RUMBLE_READY);
    CHECK(probe_rumble_line("DS4 RUMBLE writer stopped: the chip is gone") == PROBE_RUMBLE_STOPPED);
    CHECK(!probe_rumble_line("DS4 RUMBLE writer closed=1 written=4") && !probe_rumble_line("chip open "));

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

# The real layout of the block in a game, and the real functions that use it.
SOURCE = (PAYLOAD / "wireless_ds4.c").read_text(encoding="utf-8-sig")
BRIDGE = SOURCE[SOURCE.index("#define POORDS4_GAME_BRIDGE_API_COUNT"):SOURCE.index("static pid_t g_game_bridge_direct_pid")]
BRIDGE = re.sub(r"__attribute__\(\(noinline, used, section[^\n]*\n(?:.*\n)*?\}\n", "", BRIDGE)
FUNCTIONS = "".join(
    kind + " " + function(SOURCE, name).replace("#if !defined(__PROSPERO__)", "#if 0") + "\n"
    for kind, name in (
        ("static int", "game_bridge_make_gateway"), ("int", "wireless_ds4_game_bridge_image_state"),
        ("int", "wireless_ds4_game_bridge_abandon"), ("static int", "game_rumble_transfer"),
        ("void", "wireless_ds4_haptic_enable"), ("static int", "haptic_target"), ("int", "wireless_ds4_haptic_read"),
        ("int", "wireless_ds4_haptic_frames"), ("int", "wireless_ds4_haptic_connect"),
        ("int", "wireless_ds4_haptic_copy"), ("int", "wireless_ds4_game_bridge_quiesce"),
        ("static int", "game_bridge_recover_stale_v1"), ("int", "wireless_ds4_game_bridge_remove")))
OBJECT = SOURCE[:SOURCE.index("} GameBridgeDynlibObjectPrefix;")]
OBJECT = OBJECT[OBJECT.rindex("typedef struct"):] + "} GameBridgeDynlibObjectPrefix;\n"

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
#include <stddef.h>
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
#define OWN_ID 0x1002
#define ARGS 0x9000
#define TRAP 0x7000
#define BTW_JOIN_MS 1000
#define PAD_READ 0x100000
#define SOUND 0x300000
#define STATE 0x300010
#define POORDS4_TARGET_PAGE_SIZE 0x4000
#define HOOKS 5
typedef struct { int32_t pad_handle, close_pad_on_exit; } RemotePadReaderArgs;
typedef struct { uint32_t other, disabled; int32_t pending_device; } PoorDS4SourceDiscovery;
typedef struct { RemotePadReaderArgs input; PoorDS4SourceDiscovery discovery; } RemotePadReaderTransport;
@BRIDGE@
typedef struct { uint32_t app_id; uint64_t unknown1; char title_id[14]; char unknown2[0x3c]; } GameBridgeAppInfo;
static struct {
    uint64_t us;
    const char *scenario;
    int klog[2], ds4_on, reader, pad, added, deleted, bound, elevated, caps, slept, early_calls;
    uint64_t added_at, removed_line_at, added_line_at, lost_at, ds4_since;
    uint32_t ds4_id, lost_id;
    int flipped, off_requests, id_attempts, returns;
    /* the reader's process */
    RemotePadReaderTransport remote;
    int attached, protection, opened;
    struct { int32_t handle; uint32_t id; int dead; } slot[8];  /* id 0: opened through the user */
    uint32_t own_id;
    /* the Bluetooth writer */
    struct {
        int started, quit, stopped, silent, opened, ready, over, plain;
        uint32_t pad;
        uint64_t fed_at, open_at, pulse_at, ready_at, quit_at, zero_at, front_at, started_at;
        const char *line[8], *screen[8];
        unsigned in, out, felt, unsafe;
        uint8_t large, small, top_large, top_small;
    } bt;
    uint8_t trap;
    /* what the player does */
    uint32_t button, tail;
    uint64_t tail_to, press_to, stop_at;
    int playing, starting, dropped;
    uint64_t button_from, button_to, off_at, on_at, wake_at;
    uint64_t game_from, game_to_front, play_until, home_from, overlay_from, overlay_to;
    int muted_question, looking, questions, tries, games, game_virtual, broken;
    uint64_t cross_from, cross_to, announce_at, sleep_at, vibrates_from;
    unsigned seen_felt;
    uint64_t join_at, takes_at, leave_at;       /* a real DualSense */
    int joined, unassigned;
    uint64_t crash_at;
    /* the game's process: its imports, and what was put into it */
    struct {
        intptr_t slot[5];       /* pad, pad, sound, state, sound in another module */
        int writable, sound_ready, scans, writes, mapped, runs_code;
        uint8_t *block, *old;   /* ours, and what a PoorDS4 left */
        uint32_t state[2];
        uint64_t sound_us, asked_us;
        int hears, was_hooked, busy;
        pid_t pid;
    } g;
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
static int game_gone(pid_t pid) { return pid != 90 + W.games || !W.game_from || ms() < W.game_from; }
/* While the motors are on. */
static uint64_t unreadable_from(void) { return (W.vibrates_from + 8000) / 2000 * 2000 + 200; }
static int unreadable(void) { return is("goes-unreadable") && W.vibrates_from && ms() > unreadable_from(); }
static int in_front(void) { return W.game_to_front && ms() >= W.game_to_front && !W.home_from && !overlay(); }
/* One standard pad for a user: the one that was there first. */
static int first_is_virtual(void) {
    if (!W.pad || !W.ds4_on) return W.pad;
    if (is("ds4-always-first")) return 0;
    if (is("new-one-first")) return 1;
    if (is("second-time") && W.returns < 2) return 0;
    return W.flipped || W.ds4_since > W.added_at;
}
/* Whether the game takes the virtual pad. Some look only when they start. */
static int in_game_ready(void) { return ms() >= W.game_from + 1500; }
static int game_takes(void) { return is("looks-once") ? W.game_virtual : first_is_virtual(); }
static void bt_says(const char *line, const char *screen) {
    W.bt.line[W.bt.in % 8] = line; W.bt.screen[W.bt.in++ % 8] = screen;
}
/* The writer's thread, as far as the probe can see it. */
static void bt_runs(void) {
    if (!W.bt.started || W.bt.quit || W.bt.over) return;
    if (W.bt.open_at && ms() >= W.bt.open_at && W.bt.pad) {
        W.bt.open_at = 0;
        W.bt.plain = !W.elevated && !W.caps;
        W.wrong |= W.last.buttons != 0;     /* it gets no input for a while now */
        if (is("bt-no-chip")) {
            bt_says("writer stopped: Bluetooth chip not opened, nodes 0.2=x", "PoorDS4: DualShock 4 rumble is not available");
            W.bt.over = 1;
            return;
        }
        W.bt.opened = 1;
        bt_says("chip open nodes 0.2=1286:2059/81/01", NULL);
        W.bt.pulse_at = is("bt-no-pad") ? 0 : ms() + 3500;
        W.bt.ready_at = is("bt-no-pad") ? 0 : ms() + 6500;
        if (is("bt-drop")) { W.off_at = ms() + 1000; W.on_at = ms() + 6000; }
    }
    /* A test that is not over does not survive the end of the input. */
    if (W.bt.ready_at && (W.bt.silent || !W.bt.pad)) {
        bt_says("writer stopped: the pad's input ended after the chip was read written=0 failed=0",
                "PoorDS4: DualShock 4 stopped answering, rumble is off");
        W.bt.ready_at = 0; W.bt.over = 1;
    }
    if (W.bt.ready_at && W.bt.pulse_at && ms() >= W.bt.pulse_at) { W.bt.pulse_at = 0; W.bt.felt++; }
    if (W.bt.ready_at && ms() >= W.bt.ready_at) {
        W.bt.ready_at = 0; W.bt.ready = 1;
        bt_says("writer test done, the pad goes on link=0x00b test_reports=4 failed=0", "PoorDS4: DualShock 4 rumble is ready");
    }
    if (in_front()) W.bt.front_at = ms();
    if (W.g.busy && W.last.buttons) W.wrong = 1;        /* the pad gets no input for a while */
    if (ms() > W.bt.fed_at + 250) W.bt.large = W.bt.small = 0;      /* BTW_HOLD_MS */
    if (W.bt.ready && W.bt.pad && !W.bt.silent && (W.bt.large || W.bt.small)) {
        W.bt.felt++;
        if (W.bt.large > W.bt.top_large) W.bt.top_large = W.bt.large;
        if (W.bt.small > W.bt.top_small) W.bt.top_small = W.bt.small;
        /* The game must want it, the DS4 must be there, and a link from before
         * it was off may not be used, even when the id is the same again. */
        if (W.g.busy || ms() > W.bt.front_at + 20 || (unreadable() && ms() > unreadable_from() + 40) ||
            /* What the last game played must not go on in the next one. */
            (is("haptics") && W.games > 1 && !W.g.was_hooked) || (!W.ds4_on && ms() > W.lost_at + 260) ||
            (W.ds4_on && W.lost_id == W.ds4_id && W.lost_at > W.bt.started_at && W.bt.zero_at < W.lost_at)) W.bt.unsafe++;
    }
}
static void klog(const char *format, ...) {
    char line[256];
    va_list list; va_start(list, format); vsnprintf(line, sizeof line, format, list); va_end(list);
    if (write(W.klog[1], line, strlen(line)) < 0) abort();
}
static void table(void) {
    klog("<118>[SceShellUI][Pss] ConnectedDeviceStatus: count=3\n");
    if (W.ds4_on) klog("<118>[SceShellUI][Pss]   [o][0x%016x][0x%08x][DUALSHOCK4]\n", W.ds4_id, W.unassigned ? 0xffffffffu : USER);
    if (W.joined) klog("<118>[SceShellUI][Pss]   [o][0x0000000000080301][0x1c15c72f][DUALSENSE ]\n");
    if (W.pad) klog("<118>[SceShellUI][Pss]   [o][0x000000000005030d][0x%08x][DUALSENSE ]\n",
                    W.bound ? USER : 0xffffffffu);
}

static void game_plays(void);
static int sim_usleep(unsigned us) {
    W.us += us;
    game_plays();
    /* Rest mode: one pause takes twenty minutes. */
    if (W.slept == 1 && (in_front() || (is("rest-early") && W.pad && ms() > W.added_at + 300))) {
        W.slept = 2; W.us += 1200ull * 1000000; W.wake_at = ms();
    }
    if (W.sleep_at && ms() >= W.sleep_at) {
        W.sleep_at = 0; W.us += 1200ull * 1000000; W.wake_at = ms();
        if (is("ends-asleep")) W.game_from = W.game_to_front = 0;
    }
    if (W.crash_at && ms() >= W.crash_at) {
        W.crash_at = 0;
        W.games++; W.game_from = ms() + 6000; W.game_to_front = ms() + 8000; W.vibrates_from = ms() + 20000;
        W.play_until = ms() + 30000; W.button_from = W.play_until + 2000; W.button_to = W.button_from + 4000;
    }
    bt_runs();
    if ((W.playing || W.starting) && W.home_from && ms() > W.home_from + 2000) W.home_from = 0;     /* back to the game */
    if (W.off_at && ms() >= W.off_at) {
        W.off_at = 0; W.ds4_on = 0; W.lost_at = ms(); W.lost_id = W.ds4_id;
        W.removed_line_at = ms() + 15;
    }
    /* As in the run of v8: it joins, gets the user, and the DS4 goes off. */
    if (W.join_at && ms() >= W.join_at) {
        W.join_at = 0; W.joined = 1; W.takes_at = ms() + 1400;
        klog("<118>[Umm] processMbusEvent() event=DEVICE_ADDED deviceId=0x80301 deviceType=22 userId=0x0(0)\n");
        klog("<118>#LOGIN MGR# Receive Event : SCE_MBUS_EVENT_DEVICE_ADDED [DeviceId:0x80301][type:1][subType:22][capabilityBattery:1]\n");
        table();
    }
    if (W.takes_at && ms() >= W.takes_at) { W.takes_at = 0; W.off_at = ms(); W.home_from = ms(); }
    if (W.leave_at && ms() >= W.leave_at) {
        W.leave_at = 0; W.joined = 0;
        klog("<118>[Umm] processMbusEvent() event=DEVICE_REMOVED deviceId=0x80301 deviceType=22 userId=0x1c15c72f(471189295)\n");
        table();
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
        W.unassigned = W.joined || is("never-chosen");
        W.on_at = 0; W.ds4_on = 1; W.ds4_since = ms(); W.flipped = 0; W.id_attempts = 0;
        W.home_from = W.game_to_front ? ms() : 0;       /* the PS button leads out of the game */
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
     * system says so, and then a few ticks. Half a second when it says nothing. */
    if (W.pad && !W.ds4_on && W.last.buttons && ms() > W.lost_at + (is("quiet-removal") ? 510 : 35)) W.stuck++;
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
        if (is("assign-refused") && W.unassigned) return (int32_t)0x80b60002;
        if (W.unassigned && ms() < W.ds4_since + 5000) W.wrong = 1;     /* the player may still choose */
        W.unassigned = 0;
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
    /* Taking the DS4 from the system turns it off. */
    if (strcmp(name, "sceMbusBindDeviceWithUserId")) { W.wrong = 1; return NULL; }
    return (void *)(uintptr_t)bind_device;
}
#define usleep sim_usleep
#define clock_gettime sim_clock_gettime
#define open sim_open
#define connect(fd, to, n) sim_connect(fd, to, n)
#define dlopen sim_dlopen
#define dlsym sim_dlsym
#define ioctl(fd, request, argument) sim_ioctl(fd, request, argument)

/* A connection that cannot be opened. */
static int refuses(void) {
    return (is("flickers-late") && W.returns == 1) || (is("second-refused") && W.returns == 2);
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
    if (strcmp(name, "libScePad")) W.wrong = 1;
    if (pid >= 90 && is("no-libpad")) return -1;
    *library = 66; return 0;
}
static intptr_t resolve_sym(pid_t pid, uint32_t library, const char *name) {
    if (library != 66) W.wrong = 1;
    if (pid == getpid()) return (intptr_t)own_device_open;
    if (pid >= 90) return !strcmp(name, "scePadReadState") ? PAD_READ : !strcmp(name, "scePadRead") ? PAD_READ + 16 : 0x200000;
    return !strcmp(name, "scePadDeviceOpen") ? 1 : !strcmp(name, "scePadOpen") ? 2 : !strcmp(name, "scePadClose") ? 3 :
        !strcmp(name, "scePadGetDeviceId") ? 4 : 0;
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
        W.slot[i].id = id; W.slot[i].dead = 0;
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
    if (pid != 50 || !W.attached || trap != TRAP || W.trap != 0xcc || (b && fn != 4) || c || d || e || f) W.wrong = 1;
    if (fn == 3) {
        remote_close((int32_t)a);
        if (is("close-ends-both") && (int32_t)a == USER_HANDLE && W.pad && !W.broken++)
            W.slot[remote_find(W.remote.input.pad_handle)].dead = 1;
        return 0;
    }
    if (fn == 4) {
        if (remote_find((int32_t)a) < 0 || b != ARGS + offsetof(RemotePadReaderTransport, discovery.pending_device) ||
            !W.remote.discovery.disabled) W.wrong = 1;
        W.remote.discovery.pending_device = first_is_virtual() ? VPAD : (int32_t)W.ds4_id;
        return 0;
    }
    if (fn == 2) {
        if (a != USER || remote_find(USER_HANDLE) >= 0) W.wrong = 1;
        if (is("open-refused") && W.remote.discovery.disabled) return 0x80920004;
        if (is("open-gives-the-same") && !first_is_virtual()) return W.remote.input.pad_handle;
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
int kernel_set_ucred_caps(pid_t pid, const uint8_t *caps) { (void)pid; W.caps = caps[0] != 1; return 0; }
uint32_t kernel_get_fw_version(void) { return 0x13600000; }

int sceKernelOpenEventFlag(intptr_t *flag, const char *name) {
    if (is("no-flags")) return (int)0x80020002;
    *flag = strstr(name, "AppFocus") ? 1 : strstr(name, "PowerControl") ? 2 : strstr(name, "MgrInfo") ? 3 : 4;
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
    if (flag > 2) {
        int down = W.announce_at && ms() >= W.announce_at && is("shutdown") == (flag == 4);
        *out = flag == 3 ? (down ? 0x7000012cull : 0x700000c8ull) : (down ? 0x200000ull : 0x40ull);
        return 0;
    }
    if (!overlay()) return (int)0x80020010;
    *out = 0x04000000;
    return 0;
}
/* ---- the running game ---- */
typedef struct { intptr_t slot, original; uint32_t protection, kind; } GameBridgeImportHook;
typedef struct { int fd, error; pid_t pid; uint32_t events; } PoorDS4GameProcessWatch;
@OBJECT@
static pid_t g_game_bridge_direct_pid = -1;
static PoorDS4GameProcessWatch g_game_process_watch = {.fd = -1, .pid = -1};
static intptr_t g_game_bridge_direct_args;
static uint32_t g_game_bridge_direct_seq, g_game_bridge_direct_packets;
static uint64_t g_game_bridge_direct_cr3, g_game_bridge_direct_dmap;
static int g_haptic_tap_enabled;
/* The code that is copied: only where it begins matters here. */
static uint8_t copied[96] = "sound code      sound code      sound code      sound code      state code      state code     ";
#define game_audio2_set_attributes_stub (&copied[0])
#define game_audio2_get_state_stub (&copied[64])
#define game_pad_bridge_stub_end (&copied[90])
static int poords4_game_process_watch_open(PoorDS4GameProcessWatch *watch, pid_t pid) {
    watch->pid = pid; watch->fd = is("no-watch") ? -1 : 3; watch->events = 0; return 0;
}
static void poords4_game_process_watch_close(PoorDS4GameProcessWatch *watch) { watch->fd = -1; watch->pid = -1; }
static int poords4_game_process_watch_poll(PoorDS4GameProcessWatch *watch, pid_t pid) {
    system_call();
    return watch->fd >= 0 && watch->pid == pid && game_gone(pid) ? 2 : 0;
}
static int sim_kill(pid_t pid, int signal) { if (signal || pid < 90) W.wrong = 1; errno = ESRCH; return game_gone(pid) ? -1 : 0; }
#define kill sim_kill
#define klog_printf(...) ((void)0)
static void report_printf(int fd, const char *format, ...) {
    va_list list; va_start(list, format); if (fd >= 0) vdprintf(fd, format, list); va_end(list);
}
/* Only a game that runs has memory, and only PoorDS4's own credentials are known to reach it. */
static int game_call(pid_t pid) {
    system_call();
    if (W.elevated || W.caps) W.wrong = 1;
    return game_gone(pid) ? -1 : 0;
}
/* Code that others put into the game. */
static const uint8_t theirs[3][16] = {
    {0x55, 0x48, 0x89, 0xe5, 1}, {0x68, 7, 0, 0, 0, 0xe9, 2}, {0x55, 0x48, 0x89, 0xe5, 3}};
#define THEIRS(n) ((intptr_t)theirs[n])
/* What the import i leads to before anything is redirected. */
static intptr_t import_of(int i) {
    static const intptr_t own[HOOKS] = {PAD_READ, PAD_READ + 16, SOUND, STATE, SOUND};
    if (is("pad-changed") && i == 1) return THEIRS(0);
    if (is("sound-changed") && (i == 2 || (i == 4 && !is("sound-changed-once")))) return THEIRS(0);
    if (is("state-changed") && i == 3) return THEIRS(2);
    if (is("not-looked-up") && i >= 2) return THEIRS(1);
    if (is("leads-nowhere") && i == 2) return 0x123450;
    return own[i];
}
static int in_game(intptr_t at, size_t n) {
    if (at >= THEIRS(0) && at + (intptr_t)n <= THEIRS(3)) return 3;
    if (W.g.old && at >= (intptr_t)W.g.old && at + (intptr_t)n <= (intptr_t)W.g.old + 2 * POORDS4_TARGET_PAGE_SIZE) return 4;
    for (int i = 0; i < HOOKS; i++) if (at == (intptr_t)&W.g.slot[i] && n == sizeof W.g.slot[0]) return 1;
    return W.g.block && at >= (intptr_t)W.g.block && at + (intptr_t)n <= (intptr_t)W.g.block + 2 * POORDS4_TARGET_PAGE_SIZE ? 2 : 0;
}
static float loud[2 * POORDS4_HAPTIC_FRAMES], silent[2 * POORDS4_HAPTIC_FRAMES];
static int game_bridge_process_read(pid_t pid, intptr_t at, void *out, size_t n) {
    system_call();
    if (game_gone(pid) || is("unreadable-game") || unreadable()) return -1;
    if (!in_game(at, n)) {
        if (is("leads-nowhere") && at == 0x123450) return -1;
        if ((at != (intptr_t)loud && at != (intptr_t)silent)) W.wrong = 1;
        if (n > sizeof loud) return -1;
    }
    memcpy(out, (const void *)at, n);
    return 0;
}
static int game_bridge_process_write(pid_t pid, intptr_t at, const void *in, size_t n) {
    system_call();
    if (game_gone(pid)) return -1;
    int where = in_game(at, n);
    /* Only the recovery writes to an import without more ado. */
    if (!where || where == 3 || (where == 1 && !W.g.writable && !W.g.old)) { W.wrong = 1; return -1; }
    if (is("args-refused") && n == sizeof(GamePadBridgeTriggerArgs)) return -1;
    memcpy((void *)at, in, n);
    return 0;
}
static int game_bridge_copy_args(pid_t pid, intptr_t at, GamePadBridgeArgs *out) {
    return game_bridge_process_read(pid, at, out, sizeof *out);
}
static int poords4_kekcall_available(void) { return !is("no-kekcall"); }
static int poords4_remote_map(pid_t pid, size_t n, intptr_t *out) {
    if (game_call(pid) || is("map-refused")) return -1;
    if (n != 2 * POORDS4_TARGET_PAGE_SIZE) W.wrong = 1;
    W.g.block = calloc(1, n);       /* a block from before stays with the game */
    W.g.mapped++; W.g.runs_code = 0;
    *out = (intptr_t)W.g.block;
    return 0;
}
static int poords4_remote_unmap(pid_t pid, intptr_t at, size_t n) {
    if (game_call(pid)) return -1;
    if (at != (intptr_t)W.g.block || n != 2 * POORDS4_TARGET_PAGE_SIZE) W.wrong = 1;
    for (int i = 0; i < HOOKS; i++) if (in_game(W.g.slot[i], 1)) W.wrong = 1;    /* the game would jump into nothing */
    free(W.g.block); W.g.block = NULL; W.g.mapped--;
    return 0;
}
static int64_t poords4_remote_mprotect(pid_t pid, intptr_t at, size_t n, int current, int wanted) {
    if (game_call(pid) || is("protect-refused")) return -1;
    if (at != (intptr_t)W.g.block || n != POORDS4_TARGET_PAGE_SIZE || current != (PROT_READ | PROT_WRITE) ||
        wanted != (PROT_READ | PROT_EXEC)) W.wrong = 1;
    W.g.runs_code = 1;
    return 0;
}
static int poords4_remote_cow_write(pid_t pid, intptr_t at, const void *in, size_t n, int protection, int64_t stages[9]) {
    if (game_call(pid)) return -1;
    memset(stages, 0, 9 * sizeof *stages);
    if (protection != PROT_READ + (int)(at - (intptr_t)W.g.slot) / 8 * 16) W.wrong = 1;
    if (at < (intptr_t)&W.g.slot[2]) W.wrong = 1;       /* the pad's imports stay as they are */
    W.g.writes++;
    if (is("write-refused") && W.g.writes == 2) return -1;
    W.g.writable = 1;
    int result = game_bridge_process_write(pid, at, in, n);
    W.g.writable = 0;
    /* It was written, but the protection could not be put back. */
    if (is("write-half") && W.g.writes == 2) return -1;
    return result;
}
static intptr_t kernel_dynlib_mapbase_addr(pid_t pid, uint32_t library) { (void)pid; (void)library; return 0xf0000; }
static intptr_t game_bridge_resolve_haptic(pid_t pid, const char *name, int fd) {
    int state = !strcmp(name, "sceAudioOut2PortGetState");
    if (pid < 90 || (!state && strcmp(name, "sceAudioOut2PortSetAttributes")) || !g_haptic_tap_enabled) W.wrong = 1;
    report_printf(fd, "haptic_import enabled=1 name=%s\n", name);
    return is("no-audio2") || (is("second-has-audio2") && W.games == 1) || (state && is("never-asks")) ? 0 : state ? STATE : SOUND;
}
static int game_bridge_target_protection(pid_t pid, intptr_t at) {
    if (game_call(pid)) return -1;
    return at == 0x123450 ? -1 : is("not-code") ? PROT_READ : PROT_READ | PROT_EXEC;
}
/* The list of the game's modules. */
static intptr_t kernel_get_proc(pid_t pid) {
    static uint8_t proc[0x3f0];
    static GameBridgeDynlibObjectPrefix modules[2];
    static void *first;
    if (game_call(pid)) return 0;
    memset(modules, 0, sizeof modules);
    modules[0].next = (uint64_t)(uintptr_t)&modules[1]; modules[0].mapbase = 0x1000; modules[0].mapsize = 0x1000;
    modules[1].mapbase = (uint64_t)THEIRS(0) - 0x20; modules[1].mapsize = 0x40;
    modules[1].path = (uint64_t)(uintptr_t)"/app0/their.prx";
    first = &modules[0];
    void **list = &first;
    memcpy(proc + 0x3e8, &list, sizeof list);
    return (intptr_t)proc;
}
static int kernel_copyout(intptr_t at, void *out, size_t n) {
    system_call();
    if (n == 95) { strncpy(out, (const char *)at, n); return 0; }       /* a path */
    memcpy(out, (const void *)at, n);
    return 0;
}
static int game_bridge_make_gateway(uint8_t gateway[16], intptr_t at, intptr_t args, intptr_t code, int which);
/* What a PoorDS4 leaves when it is killed: every import leads to its block. */
static void leave_old_hooks(const GameBridgeImportHook *hooks, uint32_t count, const intptr_t *originals) {
    GamePadBridgeArgs args = {.magic = POORDS4_GAME_BRIDGE_MAGIC, .pad_size = POORDS4_GAME_BRIDGE_PAD_SIZE,
                              .reserved1 = POORDS4_GAME_BRIDGE_LAYOUT_V1, .import_hook_count = count};
    W.g.old = aligned_alloc(POORDS4_TARGET_PAGE_SIZE, 2 * POORDS4_TARGET_PAGE_SIZE);
    memset(W.g.old, 0, 2 * POORDS4_TARGET_PAGE_SIZE);
    args.remote_block = (intptr_t)W.g.old;
    args.remote_block_size = 2 * POORDS4_TARGET_PAGE_SIZE - is("left-over-odd");
    args.read_state_address = originals[0]; args.read_state_ext_address = originals[1];
    args.read_address = originals[2]; args.read_ext_address = originals[3];
    args.data_internal_address = originals[4]; args.controller_info_address = originals[5];
    for (uint32_t i = 0; i < count; i++) {
        uint8_t gateway[16];
        args.import_hook_slots[i] = hooks[i].slot; args.import_hook_originals[i] = hooks[i].original;
        args.import_hook_protections[i] = hooks[i].protection; args.import_hook_kinds[i] = hooks[i].kind;
        args.import_hook_gateways[i] = args.remote_block + 0x100 + 16 * i;
        (void)game_bridge_make_gateway(gateway, args.import_hook_gateways[i], args.remote_block + POORDS4_TARGET_PAGE_SIZE,
                                       args.remote_block, 2);
        memcpy((void *)args.import_hook_gateways[i], gateway, 16);
        *(intptr_t *)hooks[i].slot = args.import_hook_gateways[i];
    }
    memcpy(W.g.old + POORDS4_TARGET_PAGE_SIZE, &args, sizeof args);
}
static int game_bridge_collect_import_hooks(pid_t pid, intptr_t base, const intptr_t *originals, GameBridgeImportHook *hooks,
                                            uint32_t *count, int fd, int changed_too, int all_modules) {
    static const uint32_t kinds[HOOKS] = {0, 2, 12, 13, 12};
    if (game_call(pid)) return -1;
    if (!changed_too || all_modules || base != 0xf0000 || originals[0] != PAD_READ || originals[2] != PAD_READ + 16) W.wrong = 1;
    W.g.scans++;
    W.g.busy = 1;
    for (int i = 0; i < 150; i++) sim_usleep(4000);
    W.g.busy = 0;
    if (game_gone(pid)) return -2;
    if ((is("loads-long") && W.g.scans < 3) || is("loads-forever")) {
        report_printf(fd, "import_scan_error=first_object\n");
        return -1;
    }
    *count = 0;
    for (unsigned i = 0; i < HOOKS; i++) {
        if (originals[kinds[i]] <= 0 || (is("not-imported") && kinds[i] >= 12)) continue;
        hooks[(*count)++] = (GameBridgeImportHook){(intptr_t)&W.g.slot[i], originals[kinds[i]], PROT_READ + i * 16, kinds[i]};
    }
    if (is("left-over") && W.g.scans == 1) leave_old_hooks(hooks, *count, originals);
    return 0;
}
@FUNCTIONS@
/* Where a call of the game goes: the block's arguments, or NULL for the console itself. */
static PoorDS4HapticTap *called(int import, const uint8_t *code) {
    const intptr_t slot = W.g.slot[import], original = import_of(import), system = import == 3 ? STATE : SOUND;
    /* Looked up in the first call, or by the one who put the import back. */
    const int looked_up = original == THEIRS(1);
    uint8_t *gateway = (uint8_t *)slot;
    int32_t to_args, to_code;
    if (slot == original || (looked_up && slot == system) || in_game(slot, 16) == 4 ||
        (is("covered-later") && slot == THEIRS(2))) return NULL;
    if (in_game(slot, 16) != 2 || !W.g.runs_code || memcmp(gateway, "\x4c\x8d\x15", 3) || gateway[7] != 0xe9) { W.wrong = 1; return NULL; }
    memcpy(&to_args, gateway + 3, 4); memcpy(&to_code, gateway + 8, 4);
    GamePadBridgeTriggerArgs *args = (GamePadBridgeTriggerArgs *)(gateway + 7 + to_args);
    if ((uint8_t *)args != W.g.block + POORDS4_TARGET_PAGE_SIZE || args->input.magic != POORDS4_GAME_BRIDGE_MAGIC ||
        args->magic != POORDS4_TRIGGER_ARGS_MAGIC || args->haptic.magic != POORDS4_HAPTIC_MAGIC ||
        args->haptic.fp_set_attributes != (looked_up || is("leads-nowhere") ? SOUND : import_of(2)) ||
        args->haptic.fp_get_state != (is("never-asks") ? 0 : looked_up ? STATE : import_of(3)) ||
        memcmp(gateway + 12 + to_code, code, 10)) { W.wrong = 1; return NULL; }
    return &args->haptic;
}
/* Like GTA VI: asks whether there is a pad on the port, and plays silence when
 * there is none. Goes on while the system is in front. */
static void game_plays(void) {
    struct { uint32_t id, reserved; uint64_t value, size; } entry = {0, 0, 0, 8};
    if (game_gone(90 + W.games) || !in_game_ready()) return;
    if (W.g.pid != 90 + W.games) {
        /* A new process: nothing of the old one is left. */
        if (W.g.pid) { free(W.g.block); free(W.g.old); }
        memset(&W.g, 0, sizeof W.g);
        W.g.pid = 90 + W.games;
        for (int i = 0; i < HOOKS; i++) W.g.slot[i] = import_of(i);
    }
    if (is("changes-later") && W.vibrates_from && ms() > W.vibrates_from) W.g.slot[0] = THEIRS(2);
    if (is("covered-later") && W.vibrates_from && ms() > W.vibrates_from + 5000 && in_game(W.g.slot[2], 16) == 2) W.g.slot[2] = THEIRS(2);
    if (W.us - W.g.sound_us > 1000000) W.g.sound_us = W.us;
    for (; W.g.sound_us + 5333 <= W.us; W.g.sound_us += 5333) {
        PoorDS4HapticTap *tap;
        if (is("asks-once") ? !W.g.asked_us && ms() > W.game_to_front + 5000 :
            W.g.sound_us - W.g.asked_us > 100000 && !is("never-asks")) {
            W.g.asked_us = W.g.sound_us;
            W.g.state[0] = is("console-knows") ? 0x20004 : 0; W.g.state[1] = is("console-knows") ? 100 : 0;
            tap = called(3, game_audio2_get_state_stub);
            if (tap) poords4_haptic_state(tap, 0x60001, (uint64_t)(uintptr_t)W.g.state, 0);
            W.g.hears = (W.g.state[0] & 4) && (W.g.state[0] >> 16 & 255) && (W.g.state[1] & 0xffff);
        }
        if (!is("haptics")) continue;       /* a game that only asks */
        int plays = (W.g.hears || is("never-asks")) && W.vibrates_from && ms() >= W.vibrates_from && ms() % 2000 < 300;
        uint64_t block = (uint64_t)(uintptr_t)(plays ? loud : silent);
        entry.value = (uint64_t)(uintptr_t)&block;
        tap = called(2, game_audio2_set_attributes_stub);
        if (tap) { W.g.was_hooked = 1; poords4_haptic_call(tap, 0x60001, (uint64_t)(uintptr_t)&entry, 1); }
    }
}
int wireless_ds4_game_bridge_find_target(pid_t *pid) {
    system_call();
    if (!W.game_from || ms() < W.game_from) return -2;
    *pid = 90 + W.games;
    if (ms() < W.game_from + 1500) return -4;
    return is("ps4-game") ? POORDS4_GAME_BRIDGE_NATIVE_PS4 : 1;
}
int sceKernelGetAppInfo(pid_t pid, GameBridgeAppInfo *info) {
    if (pid != 90 + W.games) W.wrong = 1;
    W.game_virtual = first_is_virtual();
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
        int yes = W.looking == 1 ? W.game_got != 0 : W.bt.felt != W.seen_felt;
        W.seen_felt = W.bt.felt;
        W.looking = 0;
        W.button = (W.button & ~6u) | (yes ? 2 : 4);
    }
    if (between(W.button_from, W.button_to)) buttons |= W.button;
    if (ms() < W.tail_to) buttons |= W.tail;
    if (ms() < W.press_to) buttons |= CROSS;
    if (between(W.cross_from, W.cross_to) && ms() / 150 % 2) buttons |= CROSS;
    /* Starts the game with Cross and holds it for too long. */
    if (W.game_to_front && between(W.game_from - 300, W.game_to_front + 400)) buttons |= CROSS;
    else if (W.game_to_front && ms() > W.game_to_front + 1000 && ms() < W.play_until && (ms() / 500 % 2 || is("holds-cross"))) buttons |= CROSS;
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
    if (W.slot[i].dead || sample(W.slot[i].id, &pad) != 0) return -1;
    if (W.slot[i].id && !W.remote.discovery.disabled) W.wrong = 1;
    memcpy(out, &pad, n);
    *sequence = (uint32_t)(W.us / 8333) * 2 + 2;
    return 0;
}
int32_t scePadClose(int32_t handle) {
    if (handle == OWN_ID && W.own_id) W.own_id = 0;
    else W.wrong = 1;
    return 0;
}
int32_t scePadReadState(int32_t handle, void *out) {
    if (handle != OWN_ID || !W.own_id) W.wrong = 1;
    return sample(W.own_id, out);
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
    if (handle != VPAD || !W.pad || !W.elevated) W.wrong = 1;
    if (is("insert-fails")) return (int32_t)0x80920023;
    if (pad->buttons && W.ds4_on) {
        if (!in_front()) W.beside_game++;
        else { W.game_presses++; W.game_got += (unsigned)game_takes(); }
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
    int on = in_front() && game_takes() && W.vibrates_from && ms() >= W.vibrates_from && !is("haptics");
    if (handle != VPAD || !W.pad || !W.elevated) W.wrong = 1;
    /* Once it was read as on, it cannot be read any more. */
    if (is("setting-breaks") && W.bt.large) W.broken = 1;
    if (W.broken && is("setting-breaks")) return (int32_t)0x80920023;
    setting[3] = on && ms() % 2000 < 900 ? 200 : 0;
    setting[4] = on && ms() % 2000 < 100 ? 90 : 0;
    /* A pulse that is over before a motor turns. */
    if (is("always-vibrates")) setting[3] = in_front() ? 200 : 0;
    if (is("short-pulses")) { setting[3] = on && ms() % 2000 < 50 ? 50 : 0; setting[4] = setting[3]; }
    /* Left over from the game. */
    if (is("keeps-vibrating") && !in_front()) setting[3] = 255;
    return 0;
}

/* The player: does what the screen says, about a second later. */
int32_t sceKernelSendNotificationRequest(int a, void *request, size_t n, int b) {
    const char *text = (const char *)request + 45;
    (void)a; (void)n; (void)b;
    system_call();
    printf("SCREEN %s\n", text);
    if (strstr(text, "game found") || strstr(text, "DS4 is off") || strstr(text, "ends here")) return 0;
    if (strstr(text, "turn the other controller off")) {
        if (!W.joined) W.wrong = 1;
        static int heard;
        if (heard++) return 0;
        if (!is("stays-on")) W.leave_at = ms() + 10000;
        W.on_at = ms() + 13000;
        return 0;
    }
    if (strstr(text, "go back to the game")) { W.home_from = 0; return 0; }
    /* Reminders. This player has understood it the first time, or not at all. */
    static char last[300];
    int reminder = !strcmp(text, last);
    snprintf(last, sizeof last, "%s", text);
    if (is("slow-player") && !reminder && !strstr(text, "Hold L3")) return 0;
    if (is("long-play") && reminder) return 0;
    W.muted_question = strstr(text, "Hold L3 for yes") != NULL;
    /* An answer is often held for longer than needed. */
    if (between(W.button_from, W.button_to)) { W.tail = W.button; W.tail_to = W.button_to; }
    W.playing = strstr(text, "hold L3 and R3 together") != NULL;
    W.starting = strstr(text, "start a PS5 game now") != NULL;
    if (W.muted_question) {
        int again = strstr(text, "Does the game react") && W.looking == 1;
        W.questions++;
        W.button = 2;
        W.looking = strstr(text, "Does the game react") ? 1 : strstr(text, "did the DS4 vibrate") || strstr(text, "did you feel") ? 2 : 0;
        W.home_from = 0;
        W.button_from = ms() + 1000;
        if (W.looking == 1) {
            if (!again) { W.game_got = 0; W.tries++; }
            /* Answers before the first press. */
            W.cross_from = (is("hasty-player") && W.tries == 1) || is("never-presses") ? 0 : ms() + 1000; W.cross_to = ms() + 2500;
            W.button_from = ms() + 3000;
        }
        if (((W.looking == 1 && is("drops-at-question")) || (W.looking == 2 && is("drops-at-vibration"))) && !W.dropped) {
            W.dropped = 1;
            W.off_at = W.press_to = ms() + 500; W.on_at = W.off_at + 5000;
        }
        if (is("lost-for-good") || (is("lost-at-vibration") && W.looking == 2)) { W.off_at = ms() + 500; W.button_from = 0; }
        W.button |= 0x80000000;     /* reports are flagged while the system is in front */
        if (is("silent-player")) W.button_from = 0;
        W.button_to = W.button_from ? W.button_from + 1200 : 0;
    } else if (W.starting) {
        if (is("no-game")) return 0;
        W.games++;
        W.game_from = ms() + 5000; W.game_to_front = ms() + 7000; W.play_until = ms() + 19000;
        if (is("overlay")) { W.overlay_from = ms() + 15000; W.overlay_to = ms() + 18000; }
        /* In the middle of a press. */
        if (is("drops-in-game")) { W.off_at = (ms() + 15000) / 1000 * 1000 + 800; W.on_at = W.off_at + 6000; }
        if (is("dualsense-joins") && W.games == 1) W.join_at = ms() + 18000;
        if (is("rest-mode")) W.slept = 1;
        if (is("stop-file")) W.stop_at = (ms() + 15000) / 1000 * 1000 + 600;
    } else if (strstr(text, "game vibrates") || strstr(text, "Play on, then") || strstr(text, "it should vibrate")) {
        if (!is("never-vibrates") && (!is("vibrates-late") || strstr(text, "it should vibrate"))) W.vibrates_from = ms() + 4000;
        W.home_from = 0;
        W.play_until = ms() + (is("long-play") ? 100000 : 20000);
        W.button = 6; W.button_from = W.play_until + 2000; W.button_to = W.button_from + 4000;
        W.seen_felt = W.bt.felt;
        /* Closes the game and starts it again. */
        if (is("restarts-game") && W.games == 1) {
            W.games++; W.game_from = ms() + 6000; W.game_to_front = ms() + 8000; W.vibrates_from = ms() + 20000;
            W.play_until = ms() + 30000; W.button_from = W.play_until + 2000; W.button_to = W.button_from + 4000;
        }
        if (is("crashes-game") && W.games == 1) W.crash_at = (ms() + 10000) / 2000 * 2000 + 200;
        if (is("closes-game")) { W.game_from = W.game_to_front = 0; }
        if (is("overlay")) { W.overlay_from = ms() + 10000; W.overlay_to = ms() + 13000; }
        /* While both motors are on. */
        if (is("drops-vibrating")) { W.off_at = (ms() + 10000) / 2000 * 2000 + 50; W.on_at = W.off_at + 6000; }
        if (is("naps")) W.sleep_at = ms() + 10000;
        if (is("announced")) {
            W.announce_at = (ms() + 10000) / 2000 * 2000 + 50;
            W.sleep_at = W.announce_at + (is("sleeps-fast") ? 200 : 2500);
        }
    } else if (strstr(text, "now the vibration")) {
        W.press_to = ms() + 2500;
    } else if (strstr(text, "turn the DS4 off")) {
        if (!is("leaves-it-open")) W.game_from = W.game_to_front = W.home_from = 0;
        W.off_at = ms() + 9000;
        W.on_at = is("stays-off") ? 0 : W.off_at + (is("back-at-once") ? 10 : is("slow-player") ? 50000 : 6000);
        if (is("keeps-it-on")) W.off_at = W.on_at = 0;
    }
    return 0;
}
'''

# Stands in for ds4_bt_writer.h, which has its own check in the rumble branch.
WRITER = r'''
static int ds4_bt_writer_start(void) {
    if (W.bt.started) W.wrong = 1;
    if (is("bt-no-thread")) return 0;
    W.bt.started = 1; W.bt.started_at = ms();
    return 1;
}
static void ds4_bt_writer_tick(void) {
    while (W.bt.out != W.bt.in) {
        unsigned i = W.bt.out++ % 8;
        poords4_log("[PoorDS4] DS4 RUMBLE %s\n", W.bt.line[i]);
        if (W.bt.screen[i]) game_bridge_notify(W.bt.screen[i]);
    }
}
static void ds4_bt_writer_pad(uint32_t connection) {
    if (!connection) W.bt.zero_at = ms();
    if (!W.bt.started || (connection && connection != W.ds4_id && connection != W.lost_id)) W.wrong = 1;
    if (connection && connection != W.bt.pad && !W.bt.opened) W.bt.open_at = ms() + BTW_JOIN_MS + 8;
    W.bt.pad = connection;
}
static void ds4_bt_writer_silent(int silent) { W.bt.silent = silent; }
static void ds4_bt_writer_input(int known, int changed) { (void)changed; if (!known) W.wrong = 1; }
static void ds4_bt_writer_feed(uint8_t large, uint8_t small) { W.bt.large = large; W.bt.small = small; W.bt.fed_at = ms(); }
static void ds4_bt_writer_quit(void) { if (!W.bt.quit) W.bt.quit_at = ms(); W.bt.quit = 1; }
static void ds4_bt_writer_stop(void) {
    if (!W.bt.started) return;
    ds4_bt_writer_quit();
    /* A console that woke up wants the chip closed at once. */
    if (W.wake_at && W.bt.opened && W.bt.quit_at > W.wake_at + 100) W.wrong = 1;
    while (ms() < W.bt.quit_at + 400) usleep(5000);
    ds4_bt_writer_tick();
    W.bt.stopped = 1;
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
    for (unsigned i = 0; i < POORDS4_HAPTIC_FRAMES; i++) loud[2 * i] = loud[2 * i + 1] = i < 128 ? 0.8f : -0.8f;
    if (pipe(W.klog) || fcntl(W.klog[0], F_SETFL, O_NONBLOCK)) return 9;
    /* Left over from an earlier connection. */
    klog("<118>[Umm] processMbusEvent() event=DEVICE_REMOVED deviceId=0x30300 deviceType=2 userId=0x1c15c72f(471189295)\n");
    int held = -1;
    if (is("bridge-running")) {
        held = (open)(PROBE_LOCK_FILE, O_RDWR | O_CREAT, 0600);
        if (flock(held, LOCK_EX | LOCK_NB)) return 9;
    }
    probe_main();
    int hooked = 0;
    static const intptr_t system[HOOKS] = {PAD_READ, PAD_READ + 16, SOUND, STATE, SOUND};
    for (int i = 0; i < HOOKS && !game_gone(W.g.pid); i++) {
        if (is("changes-later") && i == 0) hooked |= 4 * (W.g.slot[i] != THEIRS(2));
        else if (is("covered-later") && i == 2) hooked |= 4 * (W.g.slot[i] != THEIRS(2));
        else if (is("left-over-odd")) hooked |= in_game(W.g.slot[i], 16) != 4;  /* not ours to remove */
        else if (W.g.slot[i] != import_of(i) && !(import_of(i) == THEIRS(1) && W.g.slot[i] == system[i])) hooked |= 1;
    }
    GamePadBridgeTriggerArgs *left = W.g.block ? (GamePadBridgeTriggerArgs *)(W.g.block + POORDS4_TARGET_PAGE_SIZE) : NULL;
    if (left && !game_gone(W.g.pid) && left->haptic.connect) hooked |= 2;
    printf("HOOKS hooked=%d mapped=%d was_hooked=%d scans=%d\n", hooked, W.g.mapped, W.g.was_hooked, W.g.scans);
    free(W.g.block);
    free(W.g.old);
    printf("WORLD pad=%d added=%d deleted=%d reader=%d elevated=%d wrong=%d leaked=%x early=%d second=%d "
           "stuck=%u early_cross=%u beside_game=%u game_presses=%u questions=%d seconds=%llu games=%d "
           "bt_left=%d bt_plain=%d bt_unsafe=%u bt_felt=%u bt_large=%u bt_small=%u slept=%d\n",
           W.pad, W.added, W.deleted, W.reader, W.elevated, W.wrong || W.caps || W.own_id || W.attached, W.leaked, W.early_calls, W.second_reader,
           W.stuck, W.early_cross, W.beside_game, W.game_presses, W.questions, (unsigned long long)(ms() / 1000), W.games,
           W.bt.started && !W.bt.stopped, W.bt.plain, W.bt.unsafe, W.bt.felt, W.bt.top_large, W.bt.top_small, W.wake_at != 0);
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
        world = WORLD.replace("@BRIDGE@", BRIDGE).replace("@FUNCTIONS@", FUNCTIONS).replace("@OBJECT@", OBJECT)
        (root / "world.c").write_text(world)
        (root / "writer.h").write_text(WRITER)
        (root / "harness.c").write_text(HARNESS)
        (root / "decisions.c").write_text(DECISIONS)
        for name in ("harness", "decisions"):
            subprocess.run(
                [CC, "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                 "-fno-sanitize-recover=all", "-Wno-unused-function", '-DVPAD_PROBE_READER="world.c"',
                 '-DVPAD_PROBE_WRITER="writer.h"',
                 f'-DPOORDS4_DATA_DIR="{cls.data}"', "-I", str(root), "-I", str(PAYLOAD),
                 str(root / (name + ".c")), "-o", str(root / name)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def play(self, scenario, pad_left=0, beside_game=0, hooked=0):
        log = self.data / "vpad-probe.log"
        for name in ("vpad-probe.log", "stop-vpad-probe"):
            (self.data / name).unlink(missing_ok=True)
        run = subprocess.run([Path(self.directory.name) / "harness", scenario], capture_output=True,
                             text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout[-2000:] + run.stderr[-2000:])
        text = log.read_text() if log.exists() else ""
        results = dict(re.findall(r"RESULT (\w+)=([\w-]+)", text))
        world = dict(re.findall(r"(\w+)=(\w+)", run.stdout[run.stdout.index("HOOKS"):]))
        # Whatever happened, nothing may be left behind on the console.
        expected = {"pad": str(pad_left), "reader": "0", "elevated": "0", "wrong": "0", "leaked": "0",
                    "early": "0", "second": "0", "stuck": "0", "early_cross": "0", "beside_game": "0",
                    "bt_left": "0", "bt_unsafe": "0", "hooked": str(hooked)}
        if beside_game is None:
            del expected["beside_game"], expected["early_cross"]
        self.assertEqual({key: world[key] for key in expected}, expected, text[-3000:])
        self.assertNotIn("secret", text)
        # The console cuts long messages off, and the way to answer comes last.
        for message in re.findall(r"^SCREEN (.*)", run.stdout, re.M):
            self.assertLessEqual(len(message), 150, message)
        return results, world, text, run.stdout

    def test_decisions(self):
        run = subprocess.run([Path(self.directory.name) / "decisions"], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_complete_run(self):
        results, world, text, screen = self.play("plain")
        self.assertEqual({key: results.get(key) for key in (
            "reader_before", "by_id", "reader_by_id", "add", "bind", "loop_both", "user_screen_requests",
            "first_added", "rebind", "first_rebound", "return_returned", "loop_returned", "first_returned",
            "game_reacts_returned", "works", "rumble", "rumble_test_felt", "play_rumble", "game_rumble_felt",
            "reader_rumble", "virtual_pad_removed", "finished")}, {
            "reader_before": "ok", "by_id": "reader", "reader_by_id": "ok", "add": "ok", "bind": "ok",
            "loop_both": "no", "user_screen_requests": "0", "first_added": "ds4", "rebind": "ok",
            "first_rebound": "ds4", "return_returned": "yes", "loop_returned": "no", "first_returned": "virtual",
            "game_reacts_returned": "yes", "works": "yes", "rumble": "ready", "rumble_test_felt": "yes",
            "play_rumble": "game", "game_rumble_felt": "yes", "reader_rumble": "ok", "virtual_pad_removed": "yes",
            "finished": "yes"})
        self.assertRegex(text, r"motors_rumble=\d+ peaks=200/90")
        self.assertRegex(text, r"table_returned=seen devices=2 ds4=1 virtual_listed=1 virtual_user=0x1c15c72f")
        self.assertRegex(text, r"by_id=reader id=0x90300")
        # The virtual pad stays when the DS4 goes off.
        self.assertEqual((world["added"], world["deleted"], world["games"]), ("1", "1", "1"))
        self.assertEqual((world["bt_plain"], world["bt_large"], world["bt_small"]), ("1", "82", "65"))
        self.assertNotIn("no vibration from the game yet", screen)
        self.assertIn("test complete, thank you", screen)
        # A log that ends early must tell whether the DS4 was read and used.
        self.assertRegex(text, r"status ds4=1 game_in_front=1 reports=\d+ in_game=[1-9]\d+ presses=[1-9]\d+")

    def test_game_that_never_reacts(self):
        # The player gets to the end without a game that can be used.
        results, world, text, screen = self.play("ds4-always-first")
        self.assertEqual((results["game_reacts_returned"], results["game_reacts_again"], results["works"],
                          results["finished"]), ("no", "no", "no", "yes"))
        self.assertGreater(int(results["presses_returned"]), 20)
        self.assertEqual(world["games"], "2")
        self.assertNotIn("hold L3 and R3 together", screen)
        # And the Bluetooth chip is left alone.
        self.assertNotIn("DS4 RUMBLE", text)
        results, world, _, _ = self.play("second-time")
        self.assertEqual((results["game_reacts_returned"], results["game_reacts_again"], results["rumble"],
                          world["games"]), ("no", "yes", "ready", "2"))

    def test_assigning_the_ds4_again_is_only_looked_at(self):
        for scenario, rebound in (("rebind-flips", "virtual"), ("rebind-refused", "ds4"), ("looks-once", "ds4")):
            with self.subTest(scenario):
                results, _, _, screen = self.play(scenario)
                self.assertEqual((results["first_rebound"], results["works"], results["finished"]),
                                 (rebound, "yes", "yes"))
                self.assertLess(screen.index("turn the DS4 off"), screen.index("start a PS5 game now"))

    def test_player_who_does_nothing(self):
        # Is reminded, and in the end the test stops by itself.
        for scenario, message in (("keeps-it-on", "the DS4 was not turned off"),
                                  ("no-game", "no PS5 game was started"), ("ps4-game", "no PS5 game was started")):
            with self.subTest(scenario):
                results, world, _, screen = self.play(scenario)
                self.assertIn(message, screen)
                self.assertEqual((results["finished"], world["game_presses"]), ("early", "0"))
                self.assertLess(int(world["seconds"]), 420)
        self.assertGreater(self.play("no-game")[3].count("start a PS5 game now"), 5)
        results, _, _, _ = self.play("silent-player")
        self.assertEqual((results["game_reacts_returned"], results["finished"]), ("none", "early"))
        # Needs every message twice, and leaves the DS4 off for a while.
        results, _, _, screen = self.play("slow-player")
        self.assertEqual((results["works"], results["finished"]), ("yes", "yes"))
        self.assertEqual(screen.count("the DS4 is off. Press PS"), 2)
        results, _, _, screen = self.play("long-play")
        self.assertEqual((results["game_rumble_felt"], results["finished"]), ("yes", "yes"))
        self.assertEqual(screen.count("play on where the game vibrates"), 2)

    def test_a_no_without_a_press_is_asked_again(self):
        results, _, text, screen = self.play("hasty-player")
        self.assertEqual(text.count("RESULT game_reacts_returned="), 2)
        self.assertIn("presses_returned=0", text)
        self.assertIn("The question comes again", screen)
        self.assertEqual((results["game_reacts_returned"], results["works"]), ("yes", "yes"))
        # Not without end.
        results, _, text, _ = self.play("never-presses")
        self.assertEqual((text.count("RESULT game_reacts_returned="), results["works"]), (2, "no"))

    def test_first_pad(self):
        # The console may refuse it, or give out the handle that the reader has.
        results, _, _, _ = self.play("open-refused")
        self.assertEqual((results["first_added"], results["works"]), ("unknown", "yes"))
        results, _, text, _ = self.play("open-gives-the-same")
        self.assertEqual((results["first_added"], results["works"], results["finished"]), ("ds4", "yes", "yes"))
        self.assertNotIn("went quiet", text)
        # Closing it may end the other handle. Then the DS4 is opened again.
        results, _, text, _ = self.play("close-ends-both")
        self.assertIn("the reader went quiet after that", text)
        self.assertEqual((results["works"], results["finished"]), ("yes", "yes"))

    def test_reading_by_id(self):
        results, _, text, _ = self.play("one-handle")
        self.assertEqual((results["by_id"], results["finished"]), ("reader", "yes"))
        self.assertIn("open by id again, first result=0x80920008", text)
        results, _, _, _ = self.play("no-fini")
        self.assertEqual((results["by_id"], results["finished"]), ("reader", "yes"))
        results, _, text, _ = self.play("id-late")
        self.assertEqual((results["return_returned"], results["finished"]), ("yes", "yes"))
        self.assertIn("by_id=reader id=0x90300", text)
        # The process had the user's pad open itself, and keeps it.
        results, _, _, _ = self.play("not-the-owner")
        self.assertEqual((results["by_id"], results["first_added"], results["first_returned"], results["finished"]),
                         ("reader", "ds4", "virtual", "yes"))
        results, _, _, _ = self.play("reader-refused")
        self.assertEqual((results["by_id"], results["first_added"], results["works"], results["finished"]),
                         ("own", "unknown", "yes", "yes"))
        # Without that there is no use in a second pad.
        for scenario in ("id-refused", "ds4-nameless"):
            with self.subTest(scenario):
                results, world, _, screen = self.play(scenario)
                self.assertEqual((world["added"], results["finished"]), ("0", "early"))
                self.assertIn("No virtual controller was added", screen)

    def test_only_a_ps5_game_in_front_gets_input(self):
        # play() also checks that nothing was pressed or vibrated beside the game.
        _, world, text, _ = self.play("overlay")
        self.assertIn("in front=0 focus=0x60000042 overlay=1", text)
        # The question waits until the game was in front for a while without a break.
        before = text[:text.index("Does the game react")]
        times = [float(line.split()[0]) for line in before.splitlines()
                 if "in front=1" in line or "press some buttons" in line]
        self.assertGreater(times[-1] - times[-2], 14.9)
        self.assertGreater(int(world["game_presses"]), 500)

    def test_vibration(self):
        results, world, text, _ = self.play("keeps-vibrating overlay")
        self.assertEqual((results["game_rumble_felt"], world["bt_plain"]), ("yes", "1"))
        self.assertRegex(text, r"motors_rumble=\d+ peaks=200/90")
        # A game that sends nothing gets one more chance.
        results, _, _, screen = self.play("vibrates-late")
        self.assertEqual((results["game_rumble_felt"], results["finished"]), ("yes", "yes"))
        self.assertIn("no vibration from the game yet", screen)
        results, _, _, screen = self.play("never-vibrates")
        self.assertEqual((results["motors_rumble"], results["game_rumble_felt"], results["finished"]), ("0", "no", "yes"))
        self.assertEqual(screen.count("no vibration from the game yet"), 1)
        # What cannot be read any more must not go on turning.
        _, world, _, _ = self.play("setting-breaks")
        self.assertLess(int(world["bt_felt"]), 40)
        for scenario, result in (("bt-no-thread", "not-started"), ("bt-no-chip", "stopped"), ("bt-no-pad", "not-ready"),
                                 ("bt-drop", "stopped")):
            with self.subTest(scenario):
                results, world, _, screen = self.play("" + scenario)
                self.assertEqual((results["rumble"], results["finished"]), (result, "yes"))
                self.assertIn("could not be started", screen)
                self.assertNotIn("rumble_test_felt", results)

    def test_short_pulses_can_be_felt(self):
        results, world, _, _ = self.play("short-pulses")
        self.assertEqual((results["motors_rumble"], results["vibrations_rumble"]), ("10", "10"))
        # 120 ms each, looked at every 4 ms.
        self.assertGreater(int(world["bt_felt"]), 10 * 27)
        self.assertLess(int(world["bt_felt"]), 10 * 40)

    def test_haptic_audio(self):
        # The game plays its effects only when it hears that the pad has haptics.
        results, world, text, screen = self.play("haptics")
        self.assertEqual((results["haptics"], results["motors_rumble"], results["vibrations_rumble"],
                          results["game_rumble_felt"], results["haptics_removed"], results["finished"]),
                         ("installed", "0", "10", "yes", "yes", "yes"))
        self.assertRegex(text, r"haptics port=0x60001 frames=256 blocks=\d+")
        self.assertRegex(text, r"haptics 10s blocks=18\d\d strongest=100% motors=[1-9]\d+/[1-9]\d+ hooks=2/1 "
                               r"asked=\d+ said=0x0/0/0 result=0x0 changed=[1-9]\d+")
        self.assertEqual((world["was_hooked"], world["scans"], world["mapped"]), ("1", "1", "1"))
        self.assertGreater(int(world["bt_large"]), 60)
        self.assertGreater(int(world["bt_small"]), 60)
        self.assertNotIn("no vibration from the game yet", screen)
        # The game may ask only once, while it starts.
        self.assertLess(text.index("in front=1"), text.index("haptics=installed"))
        self.assertLess(text.index("haptics=installed"), text.index("game_reacts_returned"))
        self.assertIn("play on where the game vibrates", screen)
        self.assertIn("did you feel the game's effects", screen)
        self.assertNotIn("is changed", text)
        self.assertNotIn("changed meanwhile", text)
        results, _, _, _ = self.play("haptics asks-once")
        self.assertEqual((results["vibrations_rumble"], results["game_rumble_felt"]), ("10", "yes"))
        for scenario, answers in (("never-asks", "hooks=2/0 asked=0 "), ("console-knows", "said=0x4/2/100 result=0x0 changed=0")):
            with self.subTest(scenario):
                results, _, text, _ = self.play("haptics " + scenario)
                self.assertEqual((results["vibrations_rumble"], results["finished"]), ("10", "yes"))
                self.assertIn(answers, text)

    def test_haptics_follow_the_game(self):
        # play() checks that nothing vibrates beside the game or with the DS4 off.
        for scenario in ("overlay", "drops-vibrating", "drops-vibrating same-id"):
            with self.subTest(scenario):
                results, _, _, _ = self.play("haptics " + scenario)
                self.assertEqual((results["game_rumble_felt"], results["haptics_removed"], results["finished"]),
                                 ("yes", "yes", "yes"))
        for watch in ("", " no-watch"):
            with self.subTest("restarts-game" + watch):
                results, world, text, _ = self.play("haptics restarts-game" + watch)
                self.assertEqual((results["vibrations_rumble"], results["haptics_removed"], results["finished"],
                                  world["games"]), ("7", "yes", "yes", "2"))
                self.assertIn("hooked_games=2", text)
            with self.subTest("closes-game" + watch):
                results, _, _, _ = self.play("haptics closes-game" + watch)
                self.assertEqual((results["vibrations_rumble"], results["finished"]), ("0", "yes"))
                self.assertEqual(results.get("haptics_removed"), "game-closed" if watch else None)
        # Nothing is pressed or vibrates while the hooks are put in.
        results, _, _, _ = self.play("restarts-game always-vibrates holds-cross")
        self.assertEqual((results["haptics_removed"], results["finished"]), ("yes", "yes"))
        # One game that cannot do it says nothing about the next one.
        results, _, text, _ = self.play("haptics restarts-game second-has-audio2")
        self.assertEqual((text.count("haptics=not-possible"), results["haptics"], results["game_rumble_felt"]),
                         (1, "installed", "yes"))
        # A new game is left alone while it loads.
        results, _, text, _ = self.play("haptics crashes-game")
        self.assertEqual((results["haptics_removed"], results["finished"], text.count("haptics=installed")), ("yes", "yes", 2))
        front, hooked = (float(re.findall(pattern, text, re.M)[-1]) for pattern in
                         (r"^ *([\d.]+) .*in front=1", r"^ *([\d.]+) RESULT haptics=installed"))
        self.assertGreater(hooked - front, 2.9)
        # What cannot be read any more must not go on turning.
        results, _, text, _ = self.play("haptics goes-unreadable", hooked=1)
        self.assertEqual((results["haptics_removed"], results["finished"]), ("no", "yes"))
        self.assertEqual(text.count("the game cannot be read"), 1)

    def test_game_without_haptics(self):
        # The ordinary vibration works all the same, and the game is not changed.
        for scenario, stage, tries, mapped in (
                ("no-audio2", "not-in-this-game", 1, 0), ("not-imported", "not-in-this-game", 1, 0),
                ("no-kekcall", "memory", 1, 0), ("map-refused", "memory", 1, 0), ("protect-refused", "memory", 1, 0),
                ("args-refused", "memory", 1, 0), ("not-code sound-changed", "imports", 4, 0),
                ("left-over-odd", "imports", 4, 0), ("loads-forever", "imports", 4, 0),
                ("no-libpad", "symbols", 4, 0), ("write-refused", "redirect", 1, 1), ("write-half", "redirect", 1, 1),
                ("unreadable-game", "imports", 4, 0)):
            with self.subTest(scenario):
                results, world, text, screen = self.play(scenario)
                self.assertIn("no haptic effects in this game", screen)
                self.assertIn("did the DS4 vibrate in the game?", screen)
                self.assertEqual((results["haptics"], results["game_rumble_felt"], results["finished"],
                                  world["mapped"]), ("not-possible", "yes", "yes", str(mapped)))
                self.assertIn(f"RESULT haptics=not-possible stage={stage} try={tries} ", text)
                self.assertNotIn("haptics_removed", results)
        self.assertIn("game: import_scan_error=first_object", self.play("loads-forever")[2])
        for scenario, tries in (("loads-long", 3), ("left-over", 2)):
            with self.subTest(scenario):
                results, _, text, _ = self.play("haptics " + scenario)
                self.assertEqual((results["game_rumble_felt"], results["finished"]), ("yes", "yes"))
                self.assertGreaterEqual(int(results["vibrations_rumble"]), 10)
                self.assertIn(f"RESULT haptics=installed stage=done try={tries} ", text)
                self.assertIn("RESULT haptics=later stage=imports try=1 ", text)
                times = [float(at) for at in re.findall(r"^ *([\d.]+) RESULT haptics=", text, re.M)]
                self.assertGreater(min(b - a for a, b in zip(times, times[1:])), 4.9)

    def test_haptics_beside_other_hooks(self):
        # Somebody else's code in the game is no reason to give up, and it stays.
        for scenario, hooks, change in (
                ("pad-changed", "2/1", "import 1 scePadRead is changed"),
                ("sound-changed", "2/1", "import 2 sceAudioOut2PortSetAttributes is changed"),
                ("sound-changed-once", "1/1", "import 2 sceAudioOut2PortSetAttributes is changed"),
                ("state-changed", "2/1", "import 3 sceAudioOut2PortGetState is changed"),
                ("pad-changed sound-changed state-changed", "2/1", "import 1 scePadRead is changed"),
                ("not-looked-up", "2/1", "code=6807000000e90200"),
                ("changes-later", "2/1", "")):
            with self.subTest(scenario):
                results, world, text, _ = self.play("haptics " + scenario)
                self.assertEqual((results["haptics"], results["game_rumble_felt"], results["haptics_removed"],
                                  results["finished"], world["was_hooked"]), ("installed", "yes", "yes", "yes", "1"))
                self.assertGreaterEqual(int(results["vibrations_rumble"]), 10)
                self.assertIn(f"hooks={hooks} asked=", text)
                self.assertIn(change, text)
        text = self.play("haptics pad-changed")[2]
        self.assertRegex(text, r"instead of 0x100010 protection=0x5 module=/app0/their\.prx\+0x20 code=554889e50100")
        self.assertEqual(text.count("is changed"), 1)
        self.assertNotIn("changed meanwhile", text)
        # Somebody who comes later stays too, and the rest is put back.
        for scenario in ("changes-later", "covered-later"):
            results, _, text, _ = self.play("haptics " + scenario)
            self.assertEqual((results["haptics_removed"], results["finished"]), ("yes", "yes"))
            self.assertIn("changed meanwhile", text)
        # An import that leads nowhere is not touched.
        results, _, text, _ = self.play("haptics leads-nowhere")
        self.assertEqual((results["haptics"], results["haptics_removed"], results["finished"]), ("installed", "yes", "yes"))
        self.assertRegex(text, r"changed: 0x123450 instead of 0x300000 protection=0xffffffff module=none code=\n")
        self.assertIn("hooks=1/1 ", text)

    def test_hooks_are_removed_when_the_test_ends_early(self):
        # play() checks that they are, and that a console that wakes up is left alone.
        for scenario in ("naps", "announced", "announced sleeps-fast", "announced shutdown"):
            with self.subTest(scenario):
                results, world, _, _ = self.play("haptics " + scenario)
                self.assertEqual((results["finished"], results["haptics_removed"], world["was_hooked"]),
                                 ("early", "yes", "1"))
        results, _, _, _ = self.play("haptics naps ends-asleep")
        self.assertEqual((results["finished"], results["haptics_removed"]), ("early", "game-closed"))

    def test_another_controller_takes_over(self):
        # A real DualSense for the same user: the console turns the DS4 off.
        results, world, text, screen = self.play("haptics dualsense-joins")
        self.assertEqual((results["other_controller"], results["return_start"], results["works"],
                          results["game_rumble_felt"], results["finished"], world["games"]),
                         ("left", "yes", "yes", "yes", "yes", "1"))
        self.assertEqual(text.count("RESULT other_controller="), 2)
        self.assertLess(text.index("other_controller=joined id=0x80301"), text.index("DS4 is off", text.index("in front=1")))
        self.assertEqual(screen.count("turn the other controller off"), 1)
        # The game was started after the virtual pad, so it may stay open.
        self.assertEqual((screen.count("start a PS5 game now"), screen.count("go back to the game")), (1, 1))
        self.assertNotIn("assign", results)
        # It stays on, and nobody chooses a user for the DS4.
        results, world, text, screen = self.play("haptics dualsense-joins stays-on")
        self.assertEqual((results["other_controller"], results["assign"], results["works"], results["finished"], world["games"]),
                         ("joined", "ok", "yes", "yes", "1"))
        self.assertEqual(text.count("RESULT assign="), 1)
        self.assertGreater(screen.count("turn the other controller off"), 2)
        shown = [float(at) for at in re.findall(r"^ *([\d.]+) .*turn the other controller off", text, re.M)]
        self.assertGreater(min(b - a for a, b in zip(shown, shown[1:])), 19.9)

    def test_old_game_must_be_closed(self):
        # A game from before the DS4 went off again is no use.
        _, _, _, screen = self.play("ds4-always-first leaves-it-open")
        self.assertEqual((screen.count("start a PS5 game now"), screen.count("go back to the game")), (2, 0))

    def test_ds4_without_a_user(self):
        results, _, text, screen = self.play("never-chosen")
        self.assertEqual((results["assign"], results["works"], results["finished"]), ("ok", "yes", "yes"))
        self.assertNotIn("turn the other controller off", screen)
        results, _, text, _ = self.play("never-chosen assign-refused")
        self.assertEqual((text.count("RESULT assign=failed result=0x80b60002"), results["finished"]), (3, "yes"))
        self.assertRegex(self.play("plain")[2], r"status ds4=1 .* pressed=[1-9]\d* read_errors=")

    def test_ds4_drops_while_it_vibrates(self):
        # play() checks that nothing is written to it while it is off.
        for scenario in ("drops-vibrating", "drops-vibrating quiet-removal", "drops-vibrating same-id"):
            with self.subTest(scenario):
                results, world, _, _ = self.play("" + scenario)
                self.assertEqual((results["return_play"], results["game_rumble_felt"], results["finished"]),
                                 ("yes", "yes", "yes"))
                self.assertEqual((world["added"], world["deleted"]), ("1", "1"))

    def test_ds4_drops_during_the_game(self):
        for scenario in ("drops-in-game", "drops-in-game same-id"):
            with self.subTest(scenario):
                results, world, text, _ = self.play(scenario)
                self.assertEqual((results["return_start"], results["works"]), ("yes", "yes"))
                self.assertEqual((world["added"], world["deleted"]), ("1", "1"))
                self.assertIn("reported=1", text)
                self.assertEqual(results["finished"], "yes")

    def test_reconnection(self):
        results, world, _, _ = self.play("back-at-once")
        self.assertEqual((results["return_returned"], results["finished"]), ("yes", "yes"))
        # Once more, while a button is held and the probe only waits.
        results, world, _, _ = self.play("drops-at-question")
        self.assertEqual((results["return_question"], results["works"]), ("yes", "yes"))
        self.assertEqual((results["finished"], world["added"]), ("yes", "1"))
        # Without a line that it went off, after two lines that it came.
        results, _, _, _ = self.play("drops-at-question quiet-removal")
        self.assertEqual((results["return_question"], results["works"], results["finished"]),
                         ("yes", "yes", "yes"))
        # Back and off again before it could be read, and off without a line.
        for scenario in ("flickers-at-once", "flickers-late", "quiet-removal"):
            with self.subTest(scenario):
                results, _, _, _ = self.play(scenario)
                self.assertEqual((results["return_returned"], results["works"], results["finished"]),
                                 ("yes", "yes", "yes"))
        # A question without the DS4 leads nowhere.
        results, _, _, _ = self.play("drops-at-question second-refused")
        self.assertEqual((results["game_reacts_returned"], results["finished"]), ("lost", "early"))
        results, world, _, _ = self.play("lost-for-good")
        self.assertEqual((results["game_reacts_returned"], results["finished"]), ("lost", "early"))
        self.assertLess(int(world["seconds"]), 180)
        for scenario in ("lost-at-vibration", "drops-at-vibration second-refused"):
            with self.subTest(scenario):
                results, _, _, screen = self.play(scenario)
                self.assertEqual((results["rumble_test_felt"], results["finished"]), ("lost", "early"))
                self.assertNotIn("play on where", screen)
        results, _, _, screen = self.play("stays-off")
        self.assertEqual((results["return_returned"], results["finished"]), ("no", "early"))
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
        results, _, text, _ = self.play("ds4-screen")
        self.assertRegex(text, r"who uses pad 0x90300 \(not ours\)")
        self.assertRegex(text, r"return_returned=yes after=\d+ms user_screens=0 other_screens=1")
        self.assertEqual(results["works"], "yes")

    def test_assignment(self):
        _, _, text, _ = self.play("bind-late")
        self.assertRegex(text, r"bind=ok result=0x00000000 tries=4")
        results, _, _, _ = self.play("bind-refused")
        self.assertEqual((results["bind"], results["finished"]), ("failed", "yes"))

    def test_never_feeds_itself(self):
        results, world, _, screen = self.play("reads-virtual")
        self.assertNotIn("turn the DS4 off", screen)
        self.assertEqual((results["loop_both"], results["finished"]), ("yes", "early"))
        self.assertEqual(world["game_presses"], "0")

    def test_without_focus_flags(self):
        # Then a running game counts as being in front, and nothing else does.
        results, world, _, _ = self.play("no-flags", beside_game=None)
        self.assertEqual((results["works"], results["finished"]), ("yes", "yes"))

    def test_rest_mode_waits_before_cleanup(self):
        results, world, _, _ = self.play("rest-mode")
        self.assertEqual(results["finished"], "early")
        self.assertEqual(world["deleted"], "1")
        # With the Bluetooth chip open.
        results, world, _, _ = self.play("naps")
        self.assertEqual((results["rumble"], results["finished"], world["slept"]), ("ready", "early", "1"))
        # While the probe sends its own markers.
        results, world, _, _ = self.play("rest-early")
        self.assertEqual((results["finished"], world["deleted"]), ("early", "1"))

    def test_announced_rest_mode_and_shutdown(self):
        # Everything is given back before the console sleeps.
        for scenario in ("announced", "announced shutdown"):
            with self.subTest(scenario):
                results, world, text, _ = self.play("" + scenario)
                self.assertEqual((results["finished"], results["virtual_pad_removed"], world["slept"]),
                                 ("early", "yes", "0"))
                self.assertIn("rest mode or shutdown begins", text)
        # It sleeps before that is done: the rest waits until it is awake.
        results, world, _, _ = self.play("announced sleeps-fast")
        self.assertEqual((results["virtual_pad_removed"], world["slept"]), ("yes", "1"))

    def test_stop_file(self):
        results, _, _, _ = self.play("stop-file")
        self.assertEqual((results["finished"], results["virtual_pad_removed"]), ("early", "yes"))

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
