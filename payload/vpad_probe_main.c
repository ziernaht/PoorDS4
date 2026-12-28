/* SPDX-License-Identifier: GPL-3.0-or-later
 * Guided hardware test for issue 72: can the wireless DS4 that PoorDS4 reads
 * drive one virtual DualSense for the whole console?
 *
 * Developer tool, not part of a release. It uses PoorDS4's own reader, creates
 * a virtual DualSense for the DS4's user, makes it that user's first pad, sends
 * input to it while a PS5 game is in front, and then brings the game's
 * vibration back to the DS4. Input needs no hook in the game. Haptic effects
 * need two, in its audio functions (vpad_probe_haptics.h). The player is asked
 * what happened.
 * Everything is written to /data/poords4/vpad-probe.log.
 *
 * What earlier runs on 13.60 showed, and what the design rests on:
 * - scePadVirtualDeviceAddDevice refused a pad for the DS4's own user with
 *   0x803b0001. The driver request that AnyController uses worked, and MBus
 *   gave the new pad to that user at once, without the user screen.
 * - sceMbusDisconnectDevice does not only hide the DS4, it turns it off. The
 *   reader's handle then moved on to the virtual pad without an error, so the
 *   probe read its own output. So the DS4 stays connected.
 * - With both pads on one user, two PS5 games did not react to the virtual
 *   one, and the reader's search found no second pad for that user. libScePad
 *   seems to give a user one standard pad, here the DS4 that was there first.
 *   So the virtual pad stayed while the DS4 went off and on again, and the DS4
 *   was read by its device id, as the system's own interface does, because the
 *   user's handle is then meant to be the virtual pad. A PS5 game reacted to
 *   that, also after the DS4 had been off once more.
 * - Without turning the DS4 off, the same game did not react, though the DS4
 *   was read by its id. A test that waited for the player to get into the game
 *   led nowhere then. So nothing may depend on a game that reacts, except the
 *   part that comes after the player said that it does.
 * - With the DS4 off and on again before the game was started, the same game
 *   reacted once more. The console asks who uses the DS4 then.
 * - What the game sends for the motors arrives in bytes 3 and 4 of the virtual
 *   pad's remote setting. In that game it was next to nothing: pulses of 50 ms
 *   at a fifth of the strength, which a motor of the DS4 hardly follows. Its
 *   real effects are haptic audio, which the virtual pad does not get.
 * - In the next run one import of that game led to code that was not the
 *   system's. PoorDS4 leaves such a game alone, and so did the hooks for the
 *   haptic audio. Ordinary vibration was felt then. So the hooks go beside
 *   other ones now, and into the game while it starts.
 * - Those hooks worked then: the game asked for its pad's haptics all the
 *   time, and was told that there are some. But a real DualSense was turned on
 *   for the same user meanwhile, and the console turned the DS4 off. When the
 *   DS4 came back nobody chose a user for it. So another controller is noticed
 *   now, and a DS4 that stays without a user is assigned.
 * - In this process scePadOpen refuses the user with 0x809b0081, so which pad
 *   is the user's first one is looked up in the reader's process.
 *
 * The use of the device id as the insert handle follows Ghostcontrol (this
 * repository before 05bb715) and OmniPad CE, the driver request AnyController,
 * all GPL-3.0. The vibration goes to the DS4 through ds4_bt_writer.h; its
 * sources and its risks are named there.
 */

/* The reader and its process helpers, unchanged. Included instead of linked
 * because the helpers are private to that file. */
#ifndef VPAD_PROBE_READER
#define VPAD_PROBE_READER "wireless_ds4.c"
#endif
#include VPAD_PROBE_READER

#include <dlfcn.h>
#include <stddef.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <arpa/inet.h>

#include <ps5/payload.h>

#include "game_input_focus.h"
#include "vpad_probe.h"

#define PROBE_LOG_FILE  POORDS4_DATA_DIR "/vpad-probe.log"
#define PROBE_STOP_FILE POORDS4_DATA_DIR "/stop-vpad-probe"
/* The bridge's lock: two readers must never run side by side. */
#define PROBE_LOCK_FILE POORDS4_DATA_DIR "/game-pad-bridge-supervisor.lock"
#define PROBE_LOG_LIMIT (512u * 1024u)
#define PROBE_AUTH_PAD UINT64_C(0x3800000000010003)     /* Ghostcontrol, AnyPad */
#define PROBE_TICK_US 4000u
#define PROBE_GAP_MS UINT64_C(3000)
#define PROBE_WAKE_QUIET_MS UINT64_C(12000)
#define PROBE_TOTAL_MS (UINT64_C(45) * 60u * 1000u)
#define PROBE_GAME_MS (UINT64_C(10) * 60u * 1000u)
#define PROBE_START_MS (UINT64_C(5) * 60u * 1000u)  /* to start a game, and to answer about it */
#define PROBE_FRONT_MS UINT64_C(15000)      /* a game is open for this long before it is asked about */
#define PROBE_REMIND_MS UINT64_C(45000)
#define PROBE_OTHER_MS UINT64_C(20000)      /* between two warnings about another controller */
#define PROBE_ASSIGN_MS UINT64_C(5000)      /* the player gets this long to choose the DS4's user */
#define PROBE_ASSIGN_TRIES 3u
#define PROBE_STATUS_MS UINT64_C(15000)
#define PROBE_SETTING_MS UINT64_C(8)
#define PROBE_SILENT_MS UINT64_C(200)       /* as in PoorDS4's own rumble: the DS4 stopped sending, */
#define PROBE_LINK_OLD_MS UINT64_C(1000)    /* and its link may be another one after that */
#define PROBE_CHIP_LEAD_MS 150u
#define PROBE_RUMBLE_MS UINT64_C(45000)     /* three looks for the pad and the longest start-up test */

extern int32_t sceUserServiceInitialize(void *params);
extern int32_t sceUserServiceGetInitialUser(int32_t *user);
extern int32_t sceUserServiceGetForegroundUser(int32_t *user);
extern int32_t sceUserServiceGetLoginUserIdList(int32_t users[4]);
extern int32_t sceKernelSendNotificationRequest(int unknown, void *request, size_t size, int block);
extern uint64_t sceKernelGetProcessTime(void);
extern int sceKernelOpenEventFlag(intptr_t *flag, const char *name);
extern int sceKernelPollEventFlag(intptr_t flag, uint64_t bits, unsigned int mode, uint64_t *result);
extern int sceKernelCloseEventFlag(intptr_t flag);
extern int32_t scePadInit(void);
extern int32_t scePadClose(int32_t handle);
extern int32_t scePadReadState(int32_t handle, void *data);
extern int32_t scePadSetProcessPrivilege(int32_t privilege);
extern int32_t scePadVirtualDeviceInsertData(int32_t handle, const void *data);
extern int32_t scePadVirtualDeviceDeleteDevice(int32_t handle);
extern int32_t scePadVirtualDeviceGetRemoteSetting(int32_t handle, void *out);

typedef int32_t (*ProbeBind)(uint64_t device, int32_t user);
typedef int32_t (*ProbeDeviceOpen)(uint64_t device, int32_t type, int32_t index, const void *parameter);

static struct {
    int log_fd, lock_fd, klog_fd;
    size_t log_bytes;
    int log_line_open, log_quiet;
    uint64_t start_ms, tick_ms, tick_wall_ms, stop_check_ms, status_ms;
    int woke;

    char line[1024];
    size_t line_length;
    unsigned klog_kept, klog_lines, klog_errors;
    ProbeTable table;
    unsigned user_screens;  /* requests for the virtual pad */
    unsigned other_screens;

    struct { int32_t handle; uint32_t id; } candidate[16];
    unsigned candidate_count;
    uint32_t ds4_id;        /* the system's id of the DS4 that is read */
    uint32_t ds4_next;      /* the id of a DS4 that connected since */
    int ds4_gone;           /* until the DS4 is read again */
    uint64_t assign_ms;     /* when it came back, 0: its user is settled */
    unsigned assign_tries;
    uint64_t other_pad;     /* a real DualSense that connected meanwhile */
    uint64_t other_ms;
    int32_t own_handle;     /* the DS4 in this process, 0 when the reader has it */
    int32_t user_handle;    /* the user's pad, when the reader's process had it open before */
    PoorDS4PadSource source;
    pid_t reader_pid;
    intptr_t reader_args;
    uint32_t sequence;
    uint64_t frame_ms;
    ScePadData pad;
    unsigned frames, disconnected, intercepted, read_errors;
    unsigned pressed;       /* reports with a button, wherever it went */

    int32_t handle;         /* virtual pad, 0 when there is none */
    uint64_t virtual_id;
    int hid_fd;
    int completed;
    int forwarding;
    int asking;             /* L3 and R3 are answers, not input */
    uint32_t muted;
    uint64_t insert_ms, setting_ms;
    unsigned inserts, insert_errors;
    int32_t insert_error;
    uint8_t setting[128];
    int setting_known;
    unsigned setting_changes, setting_errors;
    uint8_t large, small;   /* the motors, as the game wants them now */
    ProbePulse pulse[2];    /* the same, long enough to be felt */
    int vibrating;
    unsigned vibrations;    /* times that the DS4 began to vibrate for a game */
    unsigned peak_large, peak_small, pulses;

    int rumble_on;          /* the writer runs */
    ProbeRumble rumble;     /* what it said last */
    uint64_t stamp, stamp_ms;   /* the DS4's last report, and when it came */

    intptr_t focus_flag, overlay_flag, state_flag, status_flag;
    uint64_t state_ms;
    uint64_t game_ms;
    pid_t game_pid;
    uint32_t game_app, focus_app;
    int overlay, game_front, game_seen;
    uint64_t front_ms;      /* since when it is in front */
    unsigned front_frames;
    unsigned presses;       /* of these, the ones with a button pressed */
    GameFocusSlot returning;    /* controls held since before the game was in front */

    ProbeBind bind;
    uint64_t saved_authid;
    uint8_t saved_caps[16];
    int elevated;
} P;

static volatile sig_atomic_t g_probe_stop;

static uint64_t
probe_clock(clockid_t clock)
{
    struct timespec now = {0};
    (void)clock_gettime(clock, &now);
    return (uint64_t)now.tv_sec * 1000u + (uint64_t)now.tv_nsec / 1000000u;
}

static uint64_t probe_ms(void) { return probe_clock(CLOCK_MONOTONIC); }

void
poords4_log(const char *format, ...)
{
    char text[768];
    uint64_t at = probe_ms() - P.start_ms;
    /* The reader writes some lines in pieces. */
    int prefix = P.log_line_open ? 0 : snprintf(text, sizeof(text), "%4llu.%03llu ",
                          (unsigned long long)(at / 1000u), (unsigned long long)(at % 1000u));
    va_list arguments;
    va_start(arguments, format);
    (void)vsnprintf(text + prefix, sizeof(text) - (size_t)prefix, format, arguments);
    va_end(arguments);
    size_t length = strlen(text);
    int32_t handle = -1;
    uint32_t id = probe_candidate_id(text, &handle);
    if (id && P.candidate_count < sizeof(P.candidate) / sizeof(P.candidate[0])) {
        P.candidate[P.candidate_count].handle = handle;
        P.candidate[P.candidate_count++].id = id;
    }
    ProbeRumble rumble = probe_rumble_line(text);
    if (rumble != PROBE_RUMBLE_NONE) P.rumble = rumble;
    if (P.log_quiet || length == 0) return;
    P.log_line_open = text[length - 1u] != '\n';
    if (P.log_fd < 0 || P.log_bytes + length > PROBE_LOG_LIMIT) return;
    if (write(P.log_fd, text, length) == (ssize_t)length) P.log_bytes += length;
}

static void
probe_notify(const char *message)
{
    struct { char unknown[45]; char message[3075]; } request;
    memset(&request, 0, sizeof(request));
    (void)snprintf(request.message, sizeof(request.message), "%s", message);
    int32_t result = sceKernelSendNotificationRequest(0, &request, sizeof(request), 0);
    poords4_log("[probe] message=\"%s\" result=0x%08x\n", message, (uint32_t)result);
}

static void probe_signal(int number) { (void)number; g_probe_stop = 1; }

/* PoorDS4's Bluetooth writer for the DS4's motors, unchanged. It leaves its
 * messages to the program that includes it. */
static void game_bridge_notify(const char *message) { probe_notify(message); }
#ifndef VPAD_PROBE_WRITER
#define VPAD_PROBE_WRITER "ds4_bt_writer.h"
#endif
#include VPAD_PROBE_WRITER

static int
probe_elevate(void)
{
    uint8_t caps[16];
    pid_t self = getpid();
    memset(caps, 0xff, sizeof(caps));
    P.saved_authid = kernel_get_ucred_authid(self);
    if (!P.saved_authid || kernel_get_ucred_caps(self, P.saved_caps) != 0) return -1;
    if (kernel_set_ucred_authid(self, PROBE_AUTH_PAD) != 0) return -1;
    P.elevated = 1;
    return kernel_set_ucred_caps(self, caps) == 0 ? 0 : -1;
}

/* 0: the payload's own credentials, with which PoorDS4 does its work. 1: back
 * to the raised ones. */
static void
probe_credentials(int raised)
{
    uint8_t caps[16];
    if (!P.elevated) return;
    memset(caps, 0xff, sizeof(caps));
    (void)kernel_set_ucred_caps(getpid(), raised ? caps : P.saved_caps);
    (void)kernel_set_ucred_authid(getpid(), raised ? PROBE_AUTH_PAD : P.saved_authid);
}

/* ---- kernel log ------------------------------------------------------- */

static int
probe_open_klog(void)
{
    P.klog_fd = open("/dev/klog", O_RDONLY | O_NONBLOCK);
    if (P.klog_fd >= 0) {
        poords4_log("[probe] klog=device\n");
        return 0;
    }
    int device_error = errno;
    /* It has one reader. A log server that holds it passes the lines on. */
    struct sockaddr_in address;
    memset(&address, 0, sizeof(address));
    address.sin_family = AF_INET;
    address.sin_port = htons(3232);
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd >= 0 && connect(fd, (struct sockaddr *)&address, sizeof(address)) == 0 &&
        fcntl(fd, F_SETFL, O_NONBLOCK) == 0) {
        P.klog_fd = fd;
        poords4_log("[probe] klog=server device_errno=%d\n", device_error);
        return 0;
    }
    if (fd >= 0) close(fd);
    poords4_log("[probe] klog=none device_errno=%d\n", device_error);
    return -1;
}

static void
probe_klog_line(char *line)
{
    long type = -1;
    P.klog_lines++;
    (void)probe_table_line(&P.table, line);
    uint64_t id = probe_device_event(line, "DEVICE_REMOVED", &type);
    if (id && id == P.ds4_id) P.ds4_gone = 1;
    if (id && id == P.ds4_next) P.ds4_next = 0;
    if (id && id == P.other_pad) {
        P.other_pad = 0;
        poords4_log("RESULT other_controller=left id=0x%llx\n", (unsigned long long)id);
    }
    id = probe_device_event(line, "DEVICE_ADDED", &type);
    /* The line of the connection that is read already may come late. */
    if (id && type == PROBE_SUBTYPE_DS4 && (id != P.ds4_id || P.ds4_gone)) P.ds4_next = (uint32_t)id;
    /* The console keeps one real controller for a user and turns the DS4 off. */
    if (id && type == PROBE_SUBTYPE_DUALSENSE && P.virtual_id && id != P.virtual_id && id != P.other_pad) {
        P.other_pad = id;
        P.other_ms = 0;
        poords4_log("RESULT other_controller=joined id=0x%llx\n", (unsigned long long)id);
    }
    uint64_t asked = probe_user_screen(line);
    if (asked) {
        int ours = asked == P.virtual_id;
        if (ours) P.user_screens++;
        else P.other_screens++;
        poords4_log("[probe] the system asks who uses pad 0x%llx (%s)\n",
                    (unsigned long long)asked, ours ? "virtual" : "not ours");
    }
    if (probe_line_wanted(line) && P.klog_kept < 600u) {
        P.klog_kept++;
        probe_mask_addresses(line);
        poords4_log("klog: %.240s\n", line);
    }
}

static void
probe_poll_klog(void)
{
    char buffer[1024];
    for (unsigned round = 0; round < 16u && P.klog_fd >= 0; ++round) {
        ssize_t count = read(P.klog_fd, buffer, sizeof(buffer));
        if (count < 0 && errno != EAGAIN && P.klog_errors++ == 0)
            poords4_log("[probe] klog read errno=%d\n", errno);
        if (count <= 0) return;
        for (ssize_t i = 0; i < count; ++i) {
            if (buffer[i] != '\n') {
                if (P.line_length < sizeof(P.line) - 1u) P.line[P.line_length++] = buffer[i];
                continue;
            }
            P.line[P.line_length] = '\0';
            P.line_length = 0;
            probe_klog_line(P.line);
        }
    }
}

/* ---- one tick: everything that has to go on while the probe waits ------ */

static void
probe_insert(const ScePadData *frame)
{
    int32_t result = scePadVirtualDeviceInsertData(P.handle, frame);
    P.insert_ms = probe_ms();
    P.inserts++;
    if (result == 0) return;
    if (P.insert_errors++ == 0 || result != P.insert_error)
        poords4_log("[probe] insert failed result=0x%08x errors=%u\n", (uint32_t)result, P.insert_errors);
    P.insert_error = result;
}

/* What games send to the virtual pad. The two motors are in bytes 3 and 4, as
 * OmniPad CE saw it on 11.40; every change is kept, for the other bytes. */
static void
probe_poll_setting(uint64_t now)
{
    uint8_t setting[sizeof(P.setting)];
    if (now - P.setting_ms < PROBE_SETTING_MS) return;
    P.setting_ms = now;
    memset(setting, 0, sizeof(setting));
    int32_t result = scePadVirtualDeviceGetRemoteSetting(P.handle, setting);
    if (result == 0 && P.game_front && !P.large && !P.small && (setting[3] || setting[4])) P.pulses++;
    /* Nothing may go on turning because it cannot be read any more. */
    P.large = result == 0 && P.game_front ? setting[3] : 0;
    P.small = result == 0 && P.game_front ? setting[4] : 0;
    if (result != 0) {
        if (P.setting_errors++ == 0)
            poords4_log("[probe] remote setting result=0x%08x\n", (uint32_t)result);
        return;
    }
    if (P.large > P.peak_large) P.peak_large = P.large;
    if (P.small > P.peak_small) P.peak_small = P.small;
    if (P.setting_known && !memcmp(setting, P.setting, sizeof(setting))) return;
    P.setting_known = 1;
    memcpy(P.setting, setting, sizeof(setting));
    if (P.setting_changes++ < 300u) {
        char hex[129];
        for (unsigned i = 0; i < 64u; ++i)
            (void)snprintf(hex + i * 2u, 3, "%02x", setting[i]);
        poords4_log("[probe] remote setting %s\n", hex);
    }
}

static void
probe_poll_reader(uint64_t now)
{
    if (P.reader_pid <= 0) return;
    ScePadData pad;
    uint32_t sequence = P.sequence;
    memset(&pad, 0, sizeof(pad));
    if (P.own_handle > 0) {
        if (scePadReadState(P.own_handle, &pad) != 0) {
            P.read_errors++;
            return;
        }
        if (!pad.connected || pad.timestamp != P.pad.timestamp) sequence++;
    } else if (wireless_ds4_remote_reader_read(P.reader_pid, P.reader_args, &pad, sizeof(pad), &sequence) != 0) {
        P.read_errors++;
        return;
    }
    if (sequence == P.sequence) return;
    P.sequence = sequence;
    if (!pad.connected) {
        P.disconnected++;
        P.pad = pad;
        return;
    }
    P.frames++;
    P.frame_ms = now;
    if (pad.buttons & PROBE_BTN_INTERCEPTED) P.intercepted++;
    P.pressed += (pad.buttons & ~PROBE_BTN_INTERCEPTED) != 0;
    P.pad = pad;
}

static int
probe_reader_live(uint64_t now)
{
    return P.reader_pid > 0 && !P.ds4_gone && P.pad.connected && now - P.frame_ms < 500u;
}

static void probe_resume_clock(void);

/* Warns about another controller, and gives a DS4 that came back to its user
 * when the player did not. */
static void
probe_poll_pads(uint64_t now)
{
    if (P.other_pad && (!P.other_ms || now - P.other_ms >= PROBE_OTHER_MS)) {
        P.other_ms = now;
        probe_notify("PoorDS4 test: turn the other controller off, hold its PS for 10 seconds. It turns the DS4 off. "
                     "Then press PS on the DS4.");
    }
    if (!P.assign_ms || now - P.assign_ms < PROBE_ASSIGN_MS) return;
    const ProbeDevice *ds4 = probe_table_find(&P.table, P.ds4_id);
    P.assign_ms = 0;
    if (!ds4 || !P.bind || ds4->user == (uint32_t)P.source.user_id) return;
    int32_t result = P.bind(P.ds4_id, P.source.user_id);
    probe_resume_clock();
    poords4_log("RESULT assign=%s result=0x%08x\n", result == 0 ? "ok" : "failed", (uint32_t)result);
    if (++P.assign_tries < PROBE_ASSIGN_TRIES) P.assign_ms = now;
}

/* The same system flags as PoorDS4's supervisor (update_game_focus). A poll
 * clears nothing. */
static void
probe_poll_game(uint64_t now)
{
    if (!P.game_ms || now - P.game_ms >= 1000u) {
        pid_t pid = -1;
        P.game_ms = now;
        if (wireless_ds4_game_bridge_find_target(&pid) != 1) pid = -1;
        if (pid != P.game_pid) {
            P.game_pid = pid;
            P.game_app = 0;
            poords4_log("[probe] PS5 game pid=%d\n", (int)pid);
        }
        if (pid > 0 && !P.game_app) {
            GameBridgeAppInfo info;
            char title[15];
            memset(&info, 0, sizeof(info));
            if (sceKernelGetAppInfo(pid, &info) == 0 && info.app_id != UINT32_MAX) P.game_app = info.app_id;
            (void)game_bridge_is_native_ps4(pid, title);
            if (P.game_app) poords4_log("[probe] game app=0x%08x title=%s\n", P.game_app, title);
        }
    }
    uint64_t bits = 0;
    if (P.focus_flag >= 0 && sceKernelPollEventFlag(P.focus_flag, UINT64_MAX, 2u, &bits) == 0 &&
        (uint32_t)bits != 0 && (uint32_t)bits != UINT32_MAX)
        P.focus_app = (uint32_t)bits;
    bits = 0;
    if (P.overlay_flag >= 0) {
        int result = sceKernelPollEventFlag(P.overlay_flag, UINT64_MAX, 2u, &bits);
        if (result == 0) P.overlay = (bits & POORDS4_IMPOSE_OVERLAY) != 0;
        else if ((uint32_t)result == UINT32_C(0x80020010)) P.overlay = 0;   /* no bits set */
    }
    int front = probe_game_front(P.game_app, P.focus_app, P.overlay);
    if (front == P.game_front) return;
    P.game_front = front;
    P.front_ms = now;
    poords4_log("[probe] game in front=%d focus=0x%08x overlay=%d\n", front, P.focus_app, P.overlay);
    if (front && !P.game_seen) {
        P.game_seen = 1;
        probe_notify("PoorDS4 test: game found. The DS4 now plays as a DualSense.");
    }
}

/* The two system flags with which PoorDS4's supervisor notices rest mode and
 * shutdown before they happen. The Bluetooth chip has to be closed by then. */
static void
probe_poll_sleep(uint64_t now)
{
    uint64_t state = 0, status = 0;
    if (now - P.state_ms < 100u) return;
    P.state_ms = now;
    if (P.state_flag < 0 || sceKernelPollEventFlag(P.state_flag, UINT64_MAX, 2u, &state) != 0) state = 0;
    if (P.status_flag < 0 || sceKernelPollEventFlag(P.status_flag, UINT64_MAX, 2u, &status) != 0) status = 0;
    if (!probe_going_down(state, status)) return;
    poords4_log("[probe] rest mode or shutdown begins state=%u status=0x%llx, ending the test\n",
                (unsigned)(state & 0xffffu), (unsigned long long)status);
    g_probe_stop = 1;
}

#include "vpad_probe_haptics.h"

/* Tells the writer about the DS4 and passes the motors on, the stronger one of
 * the game's ordinary vibration and its haptic effects. Nothing may be written
 * to a DS4 that is off: the chip would keep it, for all pads. */
static void
probe_drive_rumble(uint64_t now)
{
    if (!P.rumble_on) return;
    uint8_t large = probe_pulse(&P.pulse[0], hap_plain(P.large, PROBE_STRENGTH), now, P.game_front);
    uint8_t small = probe_pulse(&P.pulse[1], hap_plain(P.small, PROBE_STRENGTH), now, P.game_front);
    if (P.game_front && H.large > large) large = H.large;
    if (P.game_front && H.small > small) small = H.small;
    if ((large || small) && !P.vibrating) P.vibrations++;
    P.vibrating = large || small;
    int changed = P.pad.connected && P.pad.timestamp != P.stamp;
    if (changed) {
        P.stamp = P.pad.timestamp;
        P.stamp_ms = now;
    }
    uint64_t quiet = now - P.stamp_ms;
    ds4_bt_writer_silent(P.ds4_gone || !P.pad.connected || quiet >= PROBE_SILENT_MS);
    /* Each connection has its own id, and 0 stands for none. */
    ds4_bt_writer_pad(P.ds4_gone || !P.pad.connected || quiet >= PROBE_LINK_OLD_MS ? 0 : P.ds4_id);
    ds4_bt_writer_input(1, changed);
    ds4_bt_writer_feed(large, small);
    ds4_bt_writer_tick();
}

/* The console must be left alone while it wakes up; see probe_cleanup. */
static void
probe_check_gap(uint64_t now)
{
    uint64_t wall = probe_clock(CLOCK_REALTIME);
    if (P.tick_ms && (now - P.tick_ms > PROBE_GAP_MS || wall > P.tick_wall_ms + PROBE_GAP_MS)) {
        poords4_log("[probe] stopped for a while (rest mode?), ending the test\n");
        P.woke = 1;
        g_probe_stop = 1;
    }
    P.tick_ms = now;
    P.tick_wall_ms = wall;
}

/* After a call that may take seconds itself. */
static void
probe_resume_clock(void)
{
    P.tick_ms = probe_ms();
    P.tick_wall_ms = probe_clock(CLOCK_REALTIME);
}

/* So that a log that ends early still tells what went on. */
static void
probe_log_status(uint64_t now)
{
    if (now - P.status_ms < PROBE_STATUS_MS) return;
    P.status_ms = now;
    poords4_log("[probe] status ds4=%d game_in_front=%d reports=%u in_game=%u presses=%u pressed=%u "
                "read_errors=%u inserts=%u insert_errors=%u\n", probe_reader_live(now), P.game_front, P.frames,
                P.front_frames, P.presses, P.pressed, P.read_errors, P.inserts, P.insert_errors);
}

/* Returns 0 to go on, -1 when the test has to end. */
static int
probe_tick(void)
{
    uint64_t now = probe_ms();
    probe_check_gap(now);
    if (now - P.stop_check_ms >= 250u) {
        P.stop_check_ms = now;
        if (access(PROBE_STOP_FILE, F_OK) == 0 || now - P.start_ms > PROBE_TOTAL_MS) {
            poords4_log("[probe] stop requested or time limit reached\n");
            g_probe_stop = 1;
        }
    }
    probe_poll_sleep(now);
    if (g_probe_stop) return -1;
    probe_poll_klog();
    uint32_t before = P.sequence;
    probe_poll_reader(now);
    probe_poll_pads(now);
    probe_poll_game(now);
    /* An answer is accepted while the button is still down. Its rest must not
     * reach the game either. */
    P.muted = P.asking ? PROBE_BTN_L3 | PROBE_BTN_R3 : P.muted & P.pad.buttons;
    if (P.handle > 0) {
        /* New reports at once, otherwise often enough that the pad stays
         * alive. A lost DS4 becomes neutral and leaves nothing pressed. */
        if (P.forwarding && (P.sequence != before || now - P.insert_ms >= 16u)) {
            ScePadData frame;
            uint64_t us = sceKernelGetProcessTime();
            probe_neutral(&frame, us);
            if (probe_reader_live(now)) {
                ScePadData pad = P.pad;
                normalize_ds4_sample(&pad);
                /* A button that was held outside the game must be released
                 * before it counts there. */
                filter_returning_controls(&P.returning, &pad, !P.game_front);
                if (P.game_front) {
                    probe_frame(&frame, &pad, P.muted, us);
                    P.front_frames++;
                    P.presses += frame.buttons != 0;
                }
            }
            probe_insert(&frame);
        }
        probe_poll_setting(now);
    }
    probe_haptics_poll(now);
    probe_drive_rumble(now);
    probe_log_status(now);
    usleep(PROBE_TICK_US);
    /* Rest mode most likely fell into that pause: notice it before anything
     * else is called. */
    probe_check_gap(probe_ms());
    return g_probe_stop ? -1 : 0;
}

static int
probe_wait(uint64_t milliseconds)
{
    uint64_t start = probe_ms();
    while (probe_ms() - start < milliseconds)
        if (probe_tick() != 0) return -1;
    return 0;
}

static int probe_ds4_lost(void);
static int probe_follow_ds4(const char *when);

/* ---- questions --------------------------------------------------------- */

/* Asked on screen, answered on the DS4 itself through the reader, so an
 * answer also proves that the reader still works. */
static int
probe_ask(const char *key, const char *question, uint64_t limit_ms)
{
    char text[256];
    const char *answer = "none";
    ProbeHold hold = {0};
    uint64_t start = probe_ms(), shown = 0;
    (void)snprintf(text, sizeof(text), "%s Hold L3 for yes, R3 for no.", question);
    P.asking = 1;
    while (probe_ms() - start < limit_ms) {
        uint64_t now = probe_ms();
        if (!shown || now - shown >= 12000u) {
            probe_notify(text);
            shown = now;
        }
        if (probe_tick() != 0) {
            answer = "stopped";
            break;
        }
        if (probe_ds4_lost()) {
            if (probe_follow_ds4("question") != 0) {
                answer = "lost";
                break;
            }
            start = probe_ms();
            shown = 0;
            continue;
        }
        uint32_t held = probe_reader_live(probe_ms())
            ? probe_hold(&hold, P.pad.buttons, probe_ms(), PROBE_ANSWER_MS) : 0;
        if (held == PROBE_BTN_L3) { answer = "yes"; break; }
        if (held == PROBE_BTN_R3) { answer = "no"; break; }
    }
    P.asking = 0;
    poords4_log("RESULT %s=%s\n", key, answer);
    return answer[0] == 'y' ? 1 : answer[0] == 'n' && answer[2] == '\0' ? 0 : -1;
}

/* ---- DS4 reader -------------------------------------------------------- */

static void
probe_add_user(int32_t user, int32_t *users, uint32_t *count)
{
    if (user <= 0 || *count >= POORDS4_MAX_USER_CANDIDATES) return;
    for (uint32_t i = 0; i < *count; ++i)
        if (users[i] == user) return;
    users[(*count)++] = user;
}

static int
probe_start_reader(uint64_t limit_ms)
{
    uint64_t start = probe_ms();
    for (unsigned attempt = 0; probe_ms() - start < limit_ms; ++attempt) {
        int32_t users[POORDS4_MAX_USER_CANDIDATES], login[4] = {-1, -1, -1, -1};
        int32_t foreground = -1, initial = -1;
        uint32_t count = 0;
        memset(users, 0xff, sizeof(users));
        (void)sceUserServiceGetForegroundUser(&foreground);
        (void)sceUserServiceGetInitialUser(&initial);
        (void)sceUserServiceGetLoginUserIdList(login);
        probe_add_user(foreground, users, &count);
        for (unsigned i = 0; i < 4u; ++i) probe_add_user(login[i], users, &count);
        probe_add_user(initial, users, &count);
        /* Not the reader's own quiet mode: its candidate lines are read here
         * for the DS4's id, and only kept in the log the first time. */
        P.candidate_count = 0;
        probe_poll_klog();
        P.ds4_gone = 0;     /* only what happens from here on counts */
        P.ds4_next = 0;
        P.log_quiet = attempt != 0;
        int result = count ? wireless_ds4_remote_reader_start(
            users, count, &P.source, &P.reader_pid, &P.reader_args) : -1;
        P.log_quiet = 0;
        probe_resume_clock();
        if (result == 0) {
            P.sequence = 0;
            P.frame_ms = probe_ms();
            P.ds4_id = 0;
            for (unsigned i = 0; i < P.candidate_count; ++i)
                if (P.candidate[i].handle == P.source.pad_handle) P.ds4_id = P.candidate[i].id;
            poords4_log("[probe] DS4 user=0x%08x index=%d handle=0x%08x id=0x%x attempts=%u\n",
                        (uint32_t)P.source.user_id, P.source.pad_index,
                        (uint32_t)P.source.pad_handle, P.ds4_id, attempt + 1u);
            return 0;
        }
        P.reader_pid = -1;
        P.reader_args = 0;
        if (result == POORDS4_READER_STOP_UNCERTAIN) {
            poords4_log("[probe] an old reader may still run, not starting another\n");
            g_probe_stop = 1;
            return -1;
        }
        if (probe_wait(500) != 0) return -1;
    }
    return -1;
}

static int
probe_stop_reader(void)
{
    if (P.reader_pid <= 0) return 0;
    int result = wireless_ds4_remote_reader_stop(P.reader_pid, P.reader_args);
    poords4_log("[probe] reader stop result=%d\n", result);
    P.reader_pid = -1;
    P.reader_args = 0;
    memset(&P.pad, 0, sizeof(P.pad));
    return result;
}

/* The reader's process, stopped, so that libScePad can be called there. Same
 * steps as in the reader's own start. */
typedef struct {
    pid_t pid;
    intptr_t device_open, user_open, device_id, close_pad, trap;
    int protection;
    uint8_t byte;
} ProbeRemote;

static int
probe_remote_enter(ProbeRemote *r)
{
    const uint8_t int3 = 0xcc;
    uint32_t library = 0;
    memset(r, 0, sizeof(*r));
    r->pid = P.reader_pid;
    if (sys_ptrace(PT_ATTACH, r->pid, 0, 0) != 0) return -1;
    if (waitpid(r->pid, NULL, 0) < 0 || get_lib(r->pid, "libScePad", &library) != 0) goto detach;
    r->device_open = resolve_sym(r->pid, library, "scePadDeviceOpen");
    r->user_open = resolve_sym(r->pid, library, "scePadOpen");
    r->device_id = resolve_sym(r->pid, library, "scePadGetDeviceId");
    r->close_pad = resolve_sym(r->pid, library, "scePadClose");
    r->trap = kernel_dynlib_fini_addr(r->pid, library);
    if (!r->trap) r->trap = kernel_dynlib_init_addr(r->pid, library);
    if (!r->device_open || !r->user_open || !r->device_id || !r->close_pad || !r->trap ||
        mdbg_copyout(r->pid, r->trap, &r->byte, 1) != 0) {
        poords4_log("[probe] reader symbols device_open=%d device_id=%d trap=%d\n",
                    r->device_open != 0, r->device_id != 0, r->trap != 0);
        goto detach;
    }
    r->protection = kernel_get_vmem_protection(r->pid, r->trap, 1);
    if (r->protection < 0) r->protection = PROT_READ | PROT_EXEC;
    if (kernel_set_vmem_protection(r->pid, r->trap, 16, PROT_READ | PROT_WRITE | PROT_EXEC) != 0) goto detach;
    if (pt_io_write(r->pid, r->trap, &int3, 1) == 0) return 0;
    (void)kernel_set_vmem_protection(r->pid, r->trap, 16, r->protection);
detach:
    (void)sys_ptrace(PT_DETACH, r->pid, 0, 0);
    return -1;
}

static void
probe_remote_leave(const ProbeRemote *r)
{
    (void)pt_io_write(r->pid, r->trap, &r->byte, 1);
    (void)kernel_set_vmem_protection(r->pid, r->trap, 16, r->protection);
    (void)sys_ptrace(PT_DETACH, r->pid, 0, 0);
}

static int32_t
probe_remote_call(const ProbeRemote *r, intptr_t function, uint64_t first, uint64_t second, uint64_t third)
{
    return (int32_t)pt_call(r->pid, function, r->trap, first, second, third, 0, 0, 0);
}

/* Points the running reader at one device. It was opened through the user, and
 * such a handle follows the user's first pad. */
static int32_t
probe_switch_reader(uint32_t id)
{
    const intptr_t handle_at = P.reader_args + (intptr_t)offsetof(RemotePadReaderArgs, pad_handle);
    const intptr_t owned_at = P.reader_args + (intptr_t)offsetof(RemotePadReaderArgs, close_pad_on_exit);
    const intptr_t search_at = P.reader_args + (intptr_t)(offsetof(RemotePadReaderTransport, discovery) +
                                                          offsetof(PoorDS4SourceDiscovery, disabled));
    ProbeRemote r;
    int32_t old = -1, owned = 0, yes = 1;
    if (remote_reader_copyout(P.reader_pid, handle_at, &old, sizeof(old)) != 0 ||
        remote_reader_copyout(P.reader_pid, owned_at, &owned, sizeof(owned)) != 0 ||
        probe_remote_enter(&r) != 0) return -1;
    if (!owned) P.user_handle = old;
    int32_t handle = probe_remote_call(&r, r.device_open, id, 0, 0);
    if (handle < 0 && owned) {
        /* Perhaps a process may not have the same pad open twice. */
        int32_t first = handle;
        (void)probe_remote_call(&r, r.close_pad, (uint32_t)old, 0, 0);
        handle = probe_remote_call(&r, r.device_open, id, 0, 0);
        poords4_log("[probe] open by id again, first result=0x%08x\n", (uint32_t)first);
        owned = 0;
        if (handle < 0) {
            old = probe_remote_call(&r, r.user_open, (uint32_t)P.source.user_id, 0, (uint32_t)P.source.pad_index);
            (void)pt_io_write(r.pid, handle_at, &old, sizeof(old));
        }
    }
    if (handle >= 0) {
        /* The search for other pads would open the virtual one all the time. */
        if (pt_io_write(r.pid, search_at, &yes, sizeof(yes)) != 0 ||
            pt_io_write(r.pid, owned_at, &yes, sizeof(yes)) != 0 ||
            pt_io_write(r.pid, handle_at, &handle, sizeof(handle)) != 0) {
            poords4_log("[probe] the reader could not be changed\n");
            g_probe_stop = 1;
        }
        if (owned) (void)probe_remote_call(&r, r.close_pad, (uint32_t)old, 0, 0);
    }
    probe_remote_leave(&r);
    return handle;
}

static void
probe_close_own(void)
{
    if (P.own_handle > 0) (void)scePadClose(P.own_handle);
    P.own_handle = 0;
}

/* Reads the DS4 with this id from now on, whichever pad is the user's first. */
static int
probe_read_by_id(uint32_t id)
{
    uint64_t start = probe_ms();
    int32_t handle = -1, own = -1;
    probe_close_own();
    P.ds4_id = id;
    P.ds4_gone = 0;
    P.ds4_next = 0;
    /* A DS4 that has just connected may not be ready yet. */
    for (unsigned attempt = 0; attempt < 5u; ++attempt) {
        handle = probe_switch_reader(id);
        probe_resume_clock();
        if (handle >= 0 || g_probe_stop) break;
        if (probe_wait(500) != 0) return -1;
    }
    if (handle < 0 && !g_probe_stop) {
        uint32_t library = 0;
        ProbeDeviceOpen device_open = get_lib(getpid(), "libScePad", &library) == 0
            ? (ProbeDeviceOpen)(uintptr_t)resolve_sym(getpid(), library, "scePadDeviceOpen") : NULL;
        if (device_open) own = device_open(id, 0, 0, NULL);
        if (own > 0) P.own_handle = own;
    }
    P.frame_ms = probe_ms();
    memset(&P.pad, 0, sizeof(P.pad));
    poords4_log("RESULT by_id=%s id=0x%x reader=0x%08x own=0x%08x after=%llums\n",
                handle >= 0 ? "reader" : own > 0 ? "own" : "failed", id, (uint32_t)handle, (uint32_t)own,
                (unsigned long long)(probe_ms() - start));
    return !g_probe_stop && (handle >= 0 || own > 0) ? 0 : -1;
}

/* Counts what arrives in a quiet period. Returns 1 when the DS4 is read. */
static int
probe_measure_reader(const char *when, uint64_t milliseconds)
{
    P.frames = P.disconnected = P.intercepted = P.read_errors = 0;
    if (probe_wait(milliseconds) != 0) return 0;
    int live = probe_reader_live(probe_ms());
    poords4_log("RESULT reader_%s=%s reports=%u disconnected=%u intercepted=%u errors=%u ms=%llu\n",
                when, live ? "ok" : "lost", P.frames, P.disconnected, P.intercepted,
                P.read_errors, (unsigned long long)milliseconds);
    return live;
}

/* ---- virtual pad ------------------------------------------------------- */

static int
probe_remove_pad(void)
{
    ScePadData neutral;
    P.forwarding = 0;
    if (P.handle <= 0) return 0;
    probe_neutral(&neutral, sceKernelGetProcessTime());
    (void)scePadVirtualDeviceInsertData(P.handle, &neutral);
    usleep(50000);
    int32_t result = scePadVirtualDeviceDeleteDevice(P.handle);
    poords4_log("RESULT virtual_pad_removed=%s result=0x%08x\n",
                result == 0 ? "yes" : "no", (uint32_t)result);
    P.handle = 0;
    P.virtual_id = 0;
    if (result != 0)
        probe_notify("PoorDS4 test: the virtual controller could not be removed. Restart the console.");
    return result == 0 ? 0 : -1;
}

/* Returns 0 with a pad that takes input. */
static int
probe_add_pad(void)
{
    uint8_t descriptor[168];
    int32_t id = 0;
    ProbeHidAdd request = {.command = 3, .descriptor = descriptor, .id = &id};
    probe_hid_descriptor(descriptor, 1);
    /* With the payload's own credentials, as in the run that worked. */
    (void)kernel_set_ucred_authid(getpid(), P.saved_authid);
    if (P.hid_fd < 0) P.hid_fd = open("/dev/hid", O_RDWR);
    int result = P.hid_fd >= 0 ? ioctl(P.hid_fd, PROBE_HID_ADD, &request) : -1;
    int error = result == 0 ? 0 : errno;
    (void)kernel_set_ucred_authid(getpid(), PROBE_AUTH_PAD);
    poords4_log("[probe] add pad result=%d errno=%d id=0x%x\n", result, error, (uint32_t)id);
    if (result != 0 || id <= 0) {
        poords4_log("RESULT add=%s\n", result != 0 ? "refused" : "unknown");
        probe_notify(result != 0
            ? "PoorDS4 test: the console refused the virtual controller."
            : "PoorDS4 test: the virtual controller has no id. Restart the console before you play.");
        return -1;
    }
    P.handle = id;
    P.virtual_id = (uint32_t)id;

    /* At once, to be there before the user screen, but the system may still
     * be busy with adding the pad. */
    int32_t bound = -1;
    uint64_t start = probe_ms();
    unsigned tries = 0;
    while (P.bind) {
        tries++;
        bound = P.bind(P.virtual_id, P.source.user_id);
        probe_resume_clock();
        if (bound == 0 || probe_ms() - start >= 1000u) break;
        if (probe_wait(100) != 0) return -1;
    }
    poords4_log("RESULT bind=%s result=0x%08x tries=%u after=%llums\n", bound == 0 ? "ok" : "failed",
                (uint32_t)bound, tries, (unsigned long long)(probe_ms() - start));

    ScePadData neutral;
    probe_neutral(&neutral, sceKernelGetProcessTime());
    int32_t inserted = scePadVirtualDeviceInsertData(P.handle, &neutral);
    P.insert_ms = probe_ms();
    poords4_log("RESULT add=%s insert=0x%08x\n", inserted == 0 ? "ok" : "no-input", (uint32_t)inserted);
    return inserted == 0 ? 0 : -1;
}

/* Forward only after the reader proved that it does not read our own pad. */
static int
probe_start_forwarding(const char *when)
{
    ProbeLoopTest test = {{0, 0}, {0, 0}};
    P.forwarding = 0;
    for (unsigned phase = 0; phase < 2u; ++phase) {
        uint64_t start = probe_ms();
        while (probe_ms() - start < 700u) {
            ScePadData marker;
            uint32_t before = P.sequence;
            probe_marker(&marker, phase, sceKernelGetProcessTime());
            probe_insert(&marker);
            if (probe_tick() != 0) return -1;
            /* The first reports may be older than the marker. */
            if (probe_ms() - start < 200u || P.sequence == before || !P.pad.connected) continue;
            test.frames[phase]++;
            test.hits[phase] += (unsigned)probe_is_marker(&P.pad, phase);
        }
    }
    ScePadData neutral;
    probe_neutral(&neutral, sceKernelGetProcessTime());
    probe_insert(&neutral);
    int loop = probe_loop_result(&test);
    poords4_log("RESULT loop_%s=%s reports=%u+%u markers=%u+%u\n", when,
                loop > 0 ? "yes" : loop == 0 ? "no" : "unknown",
                test.frames[0], test.frames[1], test.hits[0], test.hits[1]);
    if (loop != 0) return -1;
    P.forwarding = 1;
    return 0;
}

static void
probe_log_table(const char *when)
{
    const ProbeDevice *virtual_pad = probe_table_find(&P.table, P.virtual_id);
    unsigned ds4 = 0;
    for (unsigned i = 0; i < P.table.count; ++i)
        ds4 += P.table.device[i].kind == PROBE_PAD_DS4;
    poords4_log("RESULT table_%s=%s devices=%u ds4=%u virtual_listed=%d virtual_user=0x%08x ds4_user=0x%08x\n",
                when, P.table.tables ? "seen" : "none", P.table.count, ds4, virtual_pad != NULL,
                virtual_pad ? virtual_pad->user : 0, (uint32_t)P.source.user_id);
}

/* Opens the user's pad as a game does and looks which one that is. Done in the
 * reader's process: the console refuses it in this one. */
static void
probe_first_pad(const char *when)
{
    /* The search does not run any more, so its last result is free to use. */
    const intptr_t id_at = P.reader_args + (intptr_t)(offsetof(RemotePadReaderTransport, discovery) +
                                                      offsetof(PoorDS4SourceDiscovery, pending_device));
    const intptr_t reading_at = P.reader_args + (intptr_t)offsetof(RemotePadReaderArgs, pad_handle);
    const int32_t none = -1;
    int32_t handle = -1, result = -1, id = -1, reading = -1;
    ProbeRemote r;
    /* Otherwise the reader still has the user's pad open itself. */
    if (P.own_handle <= 0 && P.reader_pid > 0 &&
        remote_reader_copyout(P.reader_pid, reading_at, &reading, sizeof(reading)) == 0 &&
        probe_remote_enter(&r) == 0) {
        if (pt_io_write(r.pid, id_at, &none, sizeof(none)) == 0) {
            handle = P.user_handle > 0 ? P.user_handle :
                probe_remote_call(&r, r.user_open, (uint32_t)P.source.user_id, 0, 0);
            if (handle >= 0) {
                result = probe_remote_call(&r, r.device_id, (uint32_t)handle, (uint64_t)id_at, 0);
                /* Only what was opened here, and that may be the reader's own handle. */
                if (handle != P.user_handle && handle != reading) (void)probe_remote_call(&r, r.close_pad, (uint32_t)handle, 0, 0);
            }
        }
        probe_remote_leave(&r);
        if (result == 0) (void)remote_reader_copyout(P.reader_pid, id_at, &id, sizeof(id));
    }
    probe_resume_clock();
    poords4_log("RESULT first_%s=%s handle=0x%08x id_result=0x%08x id=0x%x\n", when,
                id <= 0 ? "unknown" : (uint32_t)id == P.virtual_id ? "virtual" :
                (uint32_t)id == P.ds4_id ? "ds4" : "other", (uint32_t)handle, (uint32_t)result, (uint32_t)id);
    /* Closing that handle must not have ended the other one. */
    uint32_t before = P.sequence;
    if (probe_wait(200) == 0 && P.sequence == before && !P.ds4_gone) {
        poords4_log("[probe] the reader went quiet after that\n");
        (void)probe_read_by_id(P.ds4_id);
    }
}

/* ---- the test ---------------------------------------------------------- */

static int
probe_ds4_lost(void)
{
    return P.ds4_gone || (P.reader_pid > 0 && probe_ms() - P.frame_ms > 3000u);
}

/* The DS4 went off. The virtual pad stays, with nothing pressed, and gets the
 * input of the DS4 again when that is back under its new id. */
static int
probe_follow_ds4(const char *when)
{
    uint64_t start = probe_ms(), shown = start;
    unsigned screens = P.user_screens, others = P.other_screens;
    P.assign_ms = 0;
    for (unsigned attempt = 0; attempt < 3u; ++attempt) {
        poords4_log("[probe] DS4 is off, reported=%d\n", P.ds4_gone);
        while (!P.ds4_next && probe_ds4_lost()) {
            if (probe_ms() - start >= 90000u) {
                poords4_log("RESULT return_%s=no\n", when);
                g_probe_stop = 1;
            }
            if (probe_ms() - shown >= 20000u) {
                shown = probe_ms();
                probe_notify("PoorDS4 test: the DS4 is off. Press PS on it to go on.");
            }
            if (probe_tick() != 0) return -1;
        }
        if (P.ds4_next && probe_read_by_id(P.ds4_next) != 0) {
            if (P.ds4_gone && !g_probe_stop) continue;
            break;
        }
        if (probe_start_forwarding(when) == 0) {
            P.assign_ms = probe_ms();
            P.assign_tries = 0;
            poords4_log("RESULT return_%s=yes after=%llums user_screens=%u other_screens=%u\n", when,
                        (unsigned long long)(probe_ms() - start), P.user_screens - screens,
                        P.other_screens - others);
            return 0;
        }
        if (g_probe_stop || !probe_ds4_lost()) break;
    }
    /* Nothing can be asked or played without the DS4. */
    g_probe_stop = 1;
    return -1;
}

static int probe_ready(void) { return !g_probe_stop && P.reader_pid > 0 && P.handle > 0; }

/* Until the player holds L3 and R3 together. Only for a game that reacts. */
static int
probe_play(const char *key, const char *text)
{
    ProbeHold hold = {0};
    uint64_t start = probe_ms(), shown = start;
    unsigned inserts = P.inserts, errors = P.insert_errors, changes = P.setting_changes;
    P.frames = P.disconnected = P.intercepted = P.read_errors = P.front_frames = P.presses = 0;
    P.peak_large = P.peak_small = P.pulses = P.vibrations = 0;
    probe_notify(text);
    while (probe_ms() - start < PROBE_GAME_MS) {
        if (probe_tick() != 0) break;
        if (probe_ds4_lost() && probe_follow_ds4("play") != 0) return -1;
        if (probe_ms() - shown >= 2u * PROBE_REMIND_MS) {
            shown = probe_ms();
            probe_notify(text);
        }
        uint32_t buttons = probe_reader_live(probe_ms()) ? P.pad.buttons : 0;
        /* Only both together count here, so a single one never disarms it. */
        if ((buttons & (PROBE_BTN_L3 | PROBE_BTN_R3)) != (PROBE_BTN_L3 | PROBE_BTN_R3)) buttons = 0;
        if (probe_hold(&hold, buttons, probe_ms(), PROBE_FINISH_MS)) break;
    }
    poords4_log("RESULT play_%s=%s seconds=%llu reports=%u in_game=%u presses=%u disconnected=%u intercepted=%u "
                "read_errors=%u inserts=%u insert_errors=%u\n", key, P.game_seen ? "game" : "no-game",
                (unsigned long long)((probe_ms() - start) / 1000u), P.frames, P.front_frames, P.presses,
                P.disconnected, P.intercepted, P.read_errors, P.inserts - inserts, P.insert_errors - errors);
    poords4_log("RESULT motors_%s=%u peaks=%u/%u setting_changes=%u setting_errors=%u\n", key,
                P.pulses, P.peak_large, P.peak_small, P.setting_changes - changes, P.setting_errors);
    poords4_log("RESULT vibrations_%s=%u haptic_blocks=%u hooked_games=%u\n", key, P.vibrations, H.blocks,
                H.installs);
    return g_probe_stop ? -1 : 0;
}

/* The DS4 goes off and comes back, now after the virtual pad. Returns -1 when
 * the test has to end. */
static int
probe_off_and_on(const char *when, const char *text)
{
    uint64_t start = probe_ms(), shown = 0;
    while (!probe_ds4_lost()) {
        uint64_t now = probe_ms();
        if (now - start >= PROBE_START_MS) {
            poords4_log("RESULT return_%s=not-tested\n", when);
            probe_notify("PoorDS4 test: the DS4 was not turned off, so the test ends here.");
            return -1;
        }
        if (!shown || now - shown >= PROBE_REMIND_MS) {
            shown = now;
            probe_notify(text);
        }
        if (probe_tick() != 0) return -1;
    }
    /* The system gives the DS4 to its user in that time. */
    return probe_follow_ds4(when) != 0 || probe_wait(2000) != 0 ? -1 : 0;
}

/* Waits for a game and asks whether it reacts. Nothing here needs a game that
 * does. A no counts only when the game got a press from the virtual pad.
 * Returns 1 for yes, 0 for no, -1 when the test has to end. */
static int
probe_try_game(const char *step)
{
    char key[48];
    int answer = -1;
    uint64_t start = probe_ms(), shown = 0, front = 0;
    const pid_t open_before = P.game_pid;
    P.frames = P.front_frames = P.presses = P.read_errors = 0;
    while (!front || probe_ms() - front < PROBE_FRONT_MS) {
        uint64_t now = probe_ms();
        if (!front && now - start >= PROBE_START_MS) {
            poords4_log("RESULT game_%s=not-started\n", step);
            probe_notify("PoorDS4 test: no PS5 game was started, so the test ends here.");
            return -1;
        }
        if (!front && (!shown || now - shown >= PROBE_REMIND_MS)) {
            shown = now;
            /* One that was started after the virtual pad is fine. */
            probe_notify(P.game_pid > 0 && P.game_pid != open_before ?
                         "PoorDS4 test: go back to the game. A question follows there." :
                         "PoorDS4 test: start a PS5 game now. If one is open already, close it first. "
                         "A question follows when it runs.");
        }
        if (probe_tick() != 0) return -1;
        if (probe_ds4_lost()) {
            if (probe_follow_ds4("start") != 0) return -1;
            shown = 0;
        }
        front = !P.game_front ? 0 : front ? front : probe_ms();
    }
    (void)snprintf(key, sizeof(key), "game_reacts_%s", step);
    for (unsigned round = 0; round < 2u && probe_ready(); ++round) {
        P.presses = 0;
        answer = probe_ask(key, "PoorDS4 test: press some buttons. Does the game react to the DS4? "
                                "Answer even if it does not.", PROBE_START_MS);
        poords4_log("RESULT presses_%s=%u\n", step, P.presses);
        if (answer != 0 || P.presses) break;
        probe_notify("PoorDS4 test: the game has not got a button from the DS4 yet. The question comes again.");
        if (probe_wait(3000) != 0) return -1;
    }
    return answer;
}

/* Makes the virtual pad the user's first one and lets the player try a game.
 * Returns as probe_try_game. */
static int
probe_find_game(void)
{
    static const struct { const char *step, *text; } rounds[] = {
        {"returned", "PoorDS4 test: turn the DS4 off by holding PS for 10 seconds. Then press PS once to turn it "
                     "on again."},
        {"again", "PoorDS4 test: once more. Close the game, turn the DS4 off by holding PS for 10 seconds, then "
                  "press PS once to turn it on again."},
    };
    /* Would less do? Assigning the DS4 again is only looked at here, without a
     * game and without the player. */
    probe_first_pad("added");
    int32_t result = P.bind ? P.bind(P.ds4_id, P.source.user_id) : -1;
    probe_resume_clock();
    poords4_log("RESULT rebind=%s result=0x%08x\n", result == 0 ? "ok" : "failed", (uint32_t)result);
    if (probe_wait(1000) != 0) return -1;
    probe_first_pad("rebound");
    /* A game gets the hooks for its haptic effects while it starts, like with
     * PoorDS4: it may ask only once whether its pad has any. */
    H.on = 1;
    int reacts = 0;
    for (unsigned round = 0; round < 2u && !reacts; ++round) {
        if (probe_off_and_on(rounds[round].step, rounds[round].text) != 0) return -1;
        probe_first_pad(rounds[round].step);
        probe_log_table(rounds[round].step);
        if (!probe_ready()) return -1;
        reacts = probe_try_game(rounds[round].step);
    }
    if (reacts >= 0) poords4_log("RESULT works=%s\n", reacts ? "yes" : "no");
    return reacts;
}

/* Starts the Bluetooth writer. Returns 1 when it is ready, 0 when it is not,
 * -1 when the test has to end. */
static int
probe_start_rumble(void)
{
    ScePadData neutral;
    probe_notify("PoorDS4 test: now the vibration. Keep the DS4 on. In a few seconds it vibrates once.");
    P.stamp_ms = probe_ms();
    P.rumble_on = ds4_bt_writer_start();
    if (P.rumble_on) {
        /* The writer gives a pad time after it was named, then it opens the
         * chip. PoorDS4 does that with the payload's own credentials. Whether
         * it works with raised ones is not known, so they are put back for
         * that moment. The virtual pad gets nothing meanwhile. */
        if (probe_wait(BTW_JOIN_MS - PROBE_CHIP_LEAD_MS) != 0) return -1;
        probe_neutral(&neutral, sceKernelGetProcessTime());
        probe_insert(&neutral);
        probe_credentials(0);
        uint64_t start = probe_ms();
        while (P.rumble == PROBE_RUMBLE_NONE && probe_ms() - start < 1000u) {
            usleep(1000);
            ds4_bt_writer_tick();
        }
        probe_credentials(1);
        probe_resume_clock();
        while (P.rumble < PROBE_RUMBLE_READY && probe_ms() - start < PROBE_RUMBLE_MS) {
            if (probe_tick() != 0) return -1;
            if (probe_ds4_lost() && probe_follow_ds4("rumble") != 0) return -1;
        }
    }
    poords4_log("RESULT rumble=%s\n", !P.rumble_on ? "not-started" : P.rumble == PROBE_RUMBLE_READY ? "ready" :
                P.rumble == PROBE_RUMBLE_STOPPED ? "stopped" : "not-ready");
    return P.rumble == PROBE_RUMBLE_READY;
}

static int
probe_try_rumble(void)
{
    int ready = probe_start_rumble();
    if (ready < 0) return -1;
    if (!ready) {
        probe_notify("PoorDS4 test: the vibration could not be started. The reason is in the log.");
        return 0;
    }
    (void)probe_ask("rumble_test_felt", "PoorDS4 test: did the DS4 vibrate just now?", 60000);
    /* Without the game's haptic effects its ordinary vibration is still worth a
     * try. */
    const char *text = H.pid ?
        "PoorDS4 test: play on where the game vibrates. When you are done, hold L3 and R3 together for 3 seconds in "
        "the game." :
        "PoorDS4 test: no haptic effects in this game, only ordinary vibration. Play on, then hold L3 and R3 "
        "together for 3 seconds.";
    for (unsigned round = 0; round < 2u && probe_ready(); ++round) {
        if (probe_play("rumble", text) != 0) return -1;
        if (P.vibrations) break;
        text = "PoorDS4 test: no vibration from the game yet. Play on where it should vibrate, then hold L3 and R3 "
               "together for 3 seconds.";
    }
    if (!probe_ready()) return -1;
    (void)probe_ask("game_rumble_felt", H.pid ?
                    "PoorDS4 test: did you feel the game's effects, such as hits, shots or the road?" :
                    "PoorDS4 test: did the DS4 vibrate in the game?", 60000);
    /* Writing to the DS4 must not have cost its input. */
    (void)probe_measure_reader("rumble", 2000);
    return 0;
}

static void
probe_run(void)
{
    probe_notify("PoorDS4 pad test: turn on your DS4 and wait. Keep all other controllers off until the end, a DualSense too.");
    if (probe_start_reader(120000) != 0) {
        poords4_log("RESULT reader=not-found\n");
        probe_notify("PoorDS4 test: no DS4 found. Nothing was changed.");
        return;
    }
    if (!probe_measure_reader("before", 3000)) return;
    /* Before there is a second pad, so that a failure changes nothing. */
    if (!P.ds4_id || probe_read_by_id(P.ds4_id) != 0 || !probe_measure_reader("by_id", 2000)) {
        probe_notify("PoorDS4 test: the DS4 could not be read by its id. No virtual controller was added.");
        return;
    }
    if (probe_add_pad() != 0 || probe_start_forwarding("both") != 0 || probe_wait(3000) != 0) return;
    poords4_log("RESULT user_screen_requests=%u\n", P.user_screens);
    int reacts = probe_find_game();
    /* Last, because it touches the console's Bluetooth chip. */
    if (reacts < 0 || (reacts && probe_try_rumble() != 0)) return;
    P.completed = probe_ready();
}

/* Calls into the system right after rest mode have left other payloads' users
 * with a grey screen (OmniPad CE, src/rest.h). */
static void
probe_let_it_wake(void)
{
    probe_check_gap(probe_ms());
    if (!P.woke) return;
    P.woke = 0;
    uint64_t start = probe_ms();
    while (probe_ms() - start < PROBE_WAKE_QUIET_MS) usleep(100000);
    probe_resume_clock();
}

static void
probe_cleanup(void)
{
    P.forwarding = 0;
    ds4_bt_writer_quit();       /* its own thread stops the motors and closes the chip */
    probe_let_it_wake();
    H.on = 0;
    probe_haptics_remove();
    (void)probe_remove_pad();
    ds4_bt_writer_stop();
    probe_let_it_wake();
    probe_close_own();
    (void)probe_stop_reader();
    if (P.klog_fd >= 0) close(P.klog_fd);
    if (P.hid_fd >= 0) close(P.hid_fd);
    if (P.focus_flag >= 0) (void)sceKernelCloseEventFlag(P.focus_flag);
    if (P.overlay_flag >= 0) (void)sceKernelCloseEventFlag(P.overlay_flag);
    if (P.state_flag >= 0) (void)sceKernelCloseEventFlag(P.state_flag);
    if (P.status_flag >= 0) (void)sceKernelCloseEventFlag(P.status_flag);
    if (P.elevated) {
        (void)kernel_set_ucred_caps(getpid(), P.saved_caps);
        (void)kernel_set_ucred_authid(getpid(), P.saved_authid);
    }
}

static intptr_t
probe_open_flag(const char *name)
{
    intptr_t flag = -1;
    int result = sceKernelOpenEventFlag(&flag, name);
    poords4_log("[probe] flag %s result=0x%08x\n", name, (uint32_t)result);
    return result == 0 ? flag : -1;
}

int
main(void)
{
    P.log_fd = P.lock_fd = P.klog_fd = P.hid_fd = -1;
    P.focus_flag = P.overlay_flag = P.state_flag = P.status_flag = -1;
    P.game_pid = -1;
    P.reader_pid = -1;
    P.start_ms = probe_ms();
    (void)mkdir(POORDS4_DATA_DIR, 0755);
    P.lock_fd = open(PROBE_LOCK_FILE, O_RDWR | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600);
    if (P.lock_fd < 0 || flock(P.lock_fd, LOCK_EX | LOCK_NB) != 0) {
        probe_notify("PoorDS4 or another pad test is still running. Stop it first, then send the pad test again.");
        payload_exit(1);
        return 1;
    }
    P.log_fd = open(PROBE_LOG_FILE, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    (void)unlink(PROBE_STOP_FILE);
    struct sigaction action;
    memset(&action, 0, sizeof(action));
    action.sa_handler = probe_signal;
    (void)sigaction(SIGTERM, &action, NULL);
    (void)sigaction(SIGINT, &action, NULL);
    (void)sigaction(SIGHUP, &action, NULL);
    poords4_log("[probe] virtual pad probe version=9 poords4=%s firmware=0x%08x\n",
                POORDS4_VERSION, kernel_get_fw_version());

    int32_t pad_result = -1;
    int elevated = probe_elevate();
    (void)sceUserServiceInitialize(NULL);
    /* libScePad's virtual device calls need libSceMbus in the process. */
    void *mbus = dlopen("/system/common/lib/libSceMbus.sprx", RTLD_NOW | RTLD_GLOBAL);
    if (!mbus) mbus = dlopen("libSceMbus.sprx", RTLD_NOW | RTLD_GLOBAL);
    if (mbus) P.bind = (ProbeBind)(uintptr_t)dlsym(mbus, "sceMbusBindDeviceWithUserId");
    pad_result = scePadInit();
    int32_t privilege = scePadSetProcessPrivilege(1);
    poords4_log("[probe] setup elevated=%d mbus=%d bind=%d pad=0x%08x privilege=0x%08x\n",
                elevated == 0, mbus != NULL, P.bind != NULL,
                (uint32_t)pad_result, (uint32_t)privilege);
    P.focus_flag = probe_open_flag("SceShellCoreUtilAppFocus");
    P.overlay_flag = probe_open_flag("SceShellCoreUtilPowerControl");
    P.state_flag = probe_open_flag("SceSystemStateMgrInfo");
    P.status_flag = probe_open_flag("SceSystemStateMgrStatus");
    /* Only the kernel log tells the id under which the DS4 comes back. */
    if (elevated != 0 || pad_result != 0 || probe_open_klog() != 0) {
        poords4_log("RESULT setup=failed\n");
        probe_notify("PoorDS4 test: setup failed. Close other log viewers or restart the console, then try again.");
    } else {
        probe_resume_clock();
        probe_run();
    }
    probe_cleanup();
    poords4_log("RESULT finished=%s\n", P.completed ? "yes" : "early");
    probe_notify(P.completed
        ? "PoorDS4 test complete, thank you. The result is in /data/poords4/vpad-probe.log."
        : "PoorDS4 test stopped early. The reason is in /data/poords4/vpad-probe.log.");
    if (P.log_fd >= 0) close(P.log_fd);
    close(P.lock_fd);
    payload_exit(0);
    return 0;
}
