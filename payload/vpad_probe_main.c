/* SPDX-License-Identifier: GPL-3.0-or-later
 * Guided hardware test for issue 72: can the wireless DS4 that PoorDS4 reads
 * drive one virtual DualSense for the whole console?
 *
 * Developer tool, not part of a release. It hooks no game. It uses PoorDS4's
 * own reader, creates a virtual DualSense, assigns it to the DS4's user, takes
 * the DS4 away from the system and asks the player what happened. Everything
 * is written to /data/poords4/vpad-probe.log.
 *
 * The order of the libScePad and MBus calls and the use of the device id as
 * the insert handle follow Ghostcontrol (this repository before 05bb715) and
 * OmniPad CE, both GPL-3.0. A first run on 13.60 got 0x803b0001 for a pad
 * that belongs to the DS4's own user, so the known ways to create one are
 * now tried in turn. AnyController's comes first: it was tested on 13.60, and
 * it is the only one that returns the new pad's id instead of leaving that to
 * the kernel log.
 */

/* The reader and its process helpers, unchanged. Included instead of linked
 * because the helpers are private to that file. */
#ifndef VPAD_PROBE_READER
#define VPAD_PROBE_READER "wireless_ds4.c"
#endif
#include VPAD_PROBE_READER

#include <dlfcn.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <arpa/inet.h>

#include <ps5/payload.h>

#include "vpad_probe.h"

#define PROBE_LOG_FILE  POORDS4_DATA_DIR "/vpad-probe.log"
#define PROBE_STOP_FILE POORDS4_DATA_DIR "/stop-vpad-probe"
/* The bridge's lock: two readers must never run side by side. */
#define PROBE_LOCK_FILE POORDS4_DATA_DIR "/game-pad-bridge-supervisor.lock"
#define PROBE_LOG_LIMIT (512u * 1024u)
#define PROBE_VIRTUAL_DUALSENSE 3
#define PROBE_ADD_PENDING UINT32_C(0x803b0006)
#define PROBE_AUTH_PAD UINT64_C(0x3800000000010003)     /* Ghostcontrol, AnyPad */
#define PROBE_AUTH_SHELL UINT64_C(0x4800000000010003)   /* OmniPad CE */
#define PROBE_TICK_US 4000u
#define PROBE_GAP_MS UINT64_C(3000)
#define PROBE_WAKE_QUIET_MS UINT64_C(12000)
#define PROBE_TOTAL_MS (UINT64_C(30) * 60u * 1000u)
#define PROBE_GAME_MS (UINT64_C(10) * 60u * 1000u)

extern int32_t sceUserServiceInitialize(void *params);
extern int32_t sceUserServiceGetInitialUser(int32_t *user);
extern int32_t sceUserServiceGetForegroundUser(int32_t *user);
extern int32_t sceUserServiceGetLoginUserIdList(int32_t users[4]);
extern int32_t sceKernelSendNotificationRequest(int unknown, void *request, size_t size, int block);
extern uint64_t sceKernelGetProcessTime(void);
extern int32_t scePadInit(void);
extern int32_t scePadSetProcessPrivilege(int32_t privilege);
extern int32_t scePadVirtualDeviceAddDevice(void *parameter, int32_t type);
extern int32_t scePadVirtualDeviceInsertData(int32_t handle, const void *data);
extern int32_t scePadVirtualDeviceDeleteDevice(int32_t handle);
extern int32_t scePadVirtualDeviceGetRemoteSetting(int32_t handle, void *out);

typedef int32_t (*ProbeBind)(uint64_t device, int32_t user);
typedef int32_t (*ProbeDisconnect)(uint64_t device);

static struct {
    int log_fd, lock_fd, klog_fd;
    size_t log_bytes;
    int log_line_open, log_quiet;
    uint64_t start_ms, tick_ms, tick_wall_ms, stop_check_ms;
    int woke;

    char line[1024];
    size_t line_length;
    unsigned klog_kept, klog_lines, klog_errors;
    ProbeTable table;
    uint64_t added[4];      /* DualSense-type devices since the last reset */
    unsigned added_count;
    unsigned user_screens;  /* requests for the virtual pad */

    struct { int32_t handle; uint32_t id; } candidate[16];
    unsigned candidate_count;
    uint32_t ds4_id;        /* the system's id of the DS4 that is read */
    PoorDS4PadSource source;
    pid_t reader_pid;
    intptr_t reader_args;
    uint32_t sequence;
    uint64_t frame_ms;
    ScePadData pad;
    unsigned frames, disconnected, intercepted, read_errors;

    int32_t handle;         /* virtual pad, 0 when there is none */
    uint64_t virtual_id;
    int hid_fd;
    int hid_insert;         /* reports go to the driver, not to libScePad */
    int bound;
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
    unsigned peak_large, peak_small;

    ProbeBind bind;
    ProbeDisconnect disconnect;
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
    uint64_t id = probe_added_device(line, &type);
    if (id && type == PROBE_SUBTYPE_DUALSENSE) {
        unsigned known = 0;
        while (known < P.added_count && P.added[known] != id) known++;
        if (known == P.added_count && known < sizeof(P.added) / sizeof(P.added[0]))
            P.added[P.added_count++] = id;
    }
    /* Also compared with the new devices: both lines can arrive together,
     * before the new pad was picked up. */
    uint64_t asked = probe_user_screen(line);
    int ours = asked && asked == P.virtual_id;
    for (unsigned i = 0; asked && i < P.added_count; ++i) ours |= P.added[i] == asked;
    if (ours) {
        P.user_screens++;
        poords4_log("[probe] the system asks who uses pad 0x%llx, request=%u\n",
                    (unsigned long long)asked, P.user_screens);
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

static int32_t
probe_insert_once(int32_t handle, const ScePadData *frame)
{
    if (!P.hid_insert) return scePadVirtualDeviceInsertData(handle, frame);
    ProbeHidReport report;
    ProbeHidRequest request;
    probe_hid_report(&report, frame);
    memset(&request, 0, sizeof(request));
    request.command = (uint32_t)handle;
    request.data = &report;
    return ioctl(P.hid_fd, PROBE_HID_INSERT, &request) == 0 ? 0 : errno ? errno : -1;
}

static int32_t
probe_delete(int32_t handle)
{
    int32_t result = scePadVirtualDeviceDeleteDevice(handle);
    if (result == 0 || P.hid_fd < 0) return result;
    ProbeHidDelete request;
    memset(&request, 0, sizeof(request));
    request.command = 5;
    request.handle = (uint32_t)handle;
    return ioctl(P.hid_fd, PROBE_HID_DELETE, &request) == 0 ? 0 : result;
}

static void
probe_insert(const ScePadData *frame)
{
    int32_t result = probe_insert_once(P.handle, frame);
    P.insert_ms = probe_ms();
    P.inserts++;
    if (result == 0) return;
    if (P.insert_errors++ == 0 || result != P.insert_error)
        poords4_log("[probe] insert failed result=0x%08x errors=%u\n", (uint32_t)result, P.insert_errors);
    P.insert_error = result;
}

/* What games send to the virtual pad. OmniPad CE saw the two motors in bytes
 * 3 and 4 on 11.40; every change is kept so that can be checked here. */
static void
probe_poll_setting(uint64_t now)
{
    uint8_t setting[sizeof(P.setting)];
    if (now - P.setting_ms < 20u) return;
    P.setting_ms = now;
    memset(setting, 0, sizeof(setting));
    int32_t result = scePadVirtualDeviceGetRemoteSetting(P.handle, setting);
    if (result != 0) {
        if (P.setting_errors++ == 0)
            poords4_log("[probe] remote setting result=0x%08x\n", (uint32_t)result);
        return;
    }
    if (setting[3] > P.peak_large) P.peak_large = setting[3];
    if (setting[4] > P.peak_small) P.peak_small = setting[4];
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
    if (wireless_ds4_remote_reader_read(P.reader_pid, P.reader_args, &pad, sizeof(pad), &sequence) != 0) {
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
    P.pad = pad;
}

static int
probe_reader_live(uint64_t now)
{
    return P.reader_pid > 0 && P.pad.connected && now - P.frame_ms < 500u;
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
    if (g_probe_stop) return -1;
    probe_poll_klog();
    uint32_t before = P.sequence;
    probe_poll_reader(now);
    /* An answer is accepted while the button is still down. Its rest must not
     * reach the game either. */
    P.muted = P.asking ? PROBE_BTN_L3 | PROBE_BTN_R3 : P.muted & P.pad.buttons;
    if (P.handle > 0) {
        /* New reports at once, otherwise often enough that the pad stays
         * alive. A lost DS4 becomes neutral and leaves nothing pressed. */
        if (P.forwarding && (P.sequence != before || now - P.insert_ms >= 16u)) {
            ScePadData frame;
            uint64_t us = sceKernelGetProcessTime();
            if (probe_reader_live(now)) probe_frame(&frame, &P.pad, P.muted, us);
            else probe_neutral(&frame, us);
            probe_insert(&frame);
        }
        probe_poll_setting(now);
    }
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

/* A call inside a system process, for when our own process is refused. */
static int
probe_remote_mbus(const char *process, const char *symbol, uint64_t first,
                  uint64_t second, int64_t *result)
{
    pid_t pids[4];
    uint32_t mbus = 0;
    uint8_t original = 0, trap_byte = 0xcc;
    int done = -1;
    if (find_pids(process, pids, 4) == 0) return -1;
    pid_t pid = pids[0];
    if (sys_ptrace(PT_ATTACH, pid, 0, 0) != 0) return -1;
    if (waitpid(pid, NULL, 0) < 0) goto detach;
    if (get_lib(pid, "libSceMbus", &mbus) != 0) goto detach;
    intptr_t function = resolve_sym(pid, mbus, symbol);
    intptr_t trap = kernel_dynlib_fini_addr(pid, mbus);
    if (!trap) trap = kernel_dynlib_init_addr(pid, mbus);
    if (!function || !trap || mdbg_copyout(pid, trap, &original, 1) != 0) goto detach;
    int protection = kernel_get_vmem_protection(pid, trap, 1);
    if (protection < 0) protection = PROT_READ | PROT_EXEC;
    if (kernel_set_vmem_protection(pid, trap, 16, PROT_READ | PROT_WRITE | PROT_EXEC) != 0) goto detach;
    if (pt_io_write(pid, trap, &trap_byte, 1) == 0) {
        *result = pt_call(pid, function, trap, first, second, 0, 0, 0, 0);
        done = 0;
        for (unsigned attempt = 0; pt_io_write(pid, trap, &original, 1) != 0; ++attempt) {
            if (attempt == 9u) {
                poords4_log("[probe] could not restore %s\n", process);
                break;
            }
            usleep(1000);
        }
    }
    (void)kernel_set_vmem_protection(pid, trap, 16, protection);
detach:
    (void)sys_ptrace(PT_DETACH, pid, 0, 0);
    return done;
}

/* Our own process first; SceShellUI, as RC29 did, only if that is refused. */
static int
probe_mbus(const char *name, const char *symbol, int32_t local, uint64_t device, uint64_t second)
{
    int64_t remote = -1;
    probe_resume_clock();
    if (local == 0) {
        poords4_log("RESULT %s=ok by=own-process\n", name);
        return 0;
    }
    int called = probe_remote_mbus("SceShellUI", symbol, device, second, &remote);
    probe_resume_clock();
    int ok = called == 0 && (int32_t)remote == 0;
    poords4_log("RESULT %s=%s by=SceShellUI local=0x%08x called=%d remote=0x%08x\n",
                name, ok ? "ok" : "failed", (uint32_t)local, called == 0, (uint32_t)remote);
    return ok ? 0 : -1;
}

static void
probe_bind(const char *name)
{
    int32_t local = -1;
    uint64_t start = probe_ms();
    unsigned tries = 0;
    /* At once, to be there before the user screen, but the system may still
     * be busy with adding the pad. */
    while (P.bind) {
        tries++;
        local = P.bind(P.virtual_id, P.source.user_id);
        probe_resume_clock();
        if (local == 0 || probe_ms() - start >= 1000u) break;
        if (probe_wait(100) != 0) return;
    }
    poords4_log("[probe] %s tries=%u result=0x%08x after=%llums\n", name, tries, (uint32_t)local,
                (unsigned long long)(probe_ms() - start));
    P.bound = probe_mbus(name, "sceMbusBindDeviceWithUserId", local, P.virtual_id,
                         (uint32_t)P.source.user_id) == 0;
}

#define PROBE_REFUSED (-1)      /* certainly no new pad */
#define PROBE_UNCERTAIN (-2)    /* there may be one that cannot be named */

/* The ways that other payloads create a pad. The DS4's own user with
 * PROBE_AUTH_SHELL is the one that 13.60 refused. */
static const struct {
    const char *name;
    uint64_t authid;            /* 0: the payload's own, as AnyController */
    int ds4_user;
    int driver;
} g_probe_ways[] = {
    {"driver-user1", 0, 0, 1},
    {"libpad-user1", PROBE_AUTH_PAD, 0, 0},
    {"libpad-user1-shell", PROBE_AUTH_SHELL, 0, 0},
    {"libpad-ds4user", PROBE_AUTH_PAD, 1, 0},
};

/* One attempt. Returns 1 with P.virtual_id set, or one of the two above. */
static int
probe_try_way(unsigned way)
{
    struct { int32_t size, user, out[6]; } parameter;
    const int32_t unset = 0x7eadbeef;
    int32_t result = -1, given = 0, error = 0;
    int32_t user = g_probe_ways[way].ds4_user ? P.source.user_id : 1;
    uint64_t authid = g_probe_ways[way].authid ? g_probe_ways[way].authid : P.saved_authid;
    /* The log also holds old lines. Only what the system says about its
     * controllers from here on counts. */
    probe_poll_klog();
    P.added_count = 0;
    P.virtual_id = 0;
    memset(&P.table, 0, sizeof(P.table));
    (void)kernel_set_ucred_authid(getpid(), authid);
    uint64_t start = probe_ms();
    if (g_probe_ways[way].driver) {
        uint8_t descriptor[168];
        ProbeHidRequest request;
        P.hid_fd = open("/dev/hid", O_RDWR);
        error = errno;
        if (P.hid_fd >= 0) {
            probe_hid_descriptor(descriptor, (uint32_t)user);
            memset(&request, 0, sizeof(request));
            request.command = 3;
            request.data = descriptor;
            request.out = &given;
            result = ioctl(P.hid_fd, PROBE_HID_ADD, &request);
            error = result == 0 ? 0 : errno;
        }
    } else {
        memset(&parameter, 0, sizeof(parameter));
        parameter.size = (int32_t)sizeof(parameter);
        parameter.user = user;
        for (unsigned i = 0; i < 6u; ++i) parameter.out[i] = unset;
        result = scePadVirtualDeviceAddDevice(&parameter, PROBE_VIRTUAL_DUALSENSE);
        for (unsigned i = 0; i < 6u && given <= 0; ++i)
            if (parameter.out[i] != unset) given = parameter.out[i];
    }
    (void)kernel_set_ucred_authid(getpid(), PROBE_AUTH_PAD);
    probe_resume_clock();
    /* 0x803b0006 comes back for a pad that was created and waits for its
     * user. Anything else below zero is a refusal, unless the system reports
     * a new pad after all. */
    int refused = result < 0 && (uint32_t)result != PROBE_ADD_PENDING;
    /* The driver returns the id itself, so there is nothing to wait for. */
    if (g_probe_ways[way].driver && result == 0 && given > 0) P.virtual_id = (uint32_t)given;
    while (!P.virtual_id && !P.added_count && probe_ms() - start < (refused ? 1000u : 5000u))
        if (probe_tick() != 0) break;
    poords4_log("RESULT way_%s=0x%08x given=0x%x errno=%d new_pads=%u after=%llums klog_lines=%u\n",
                g_probe_ways[way].name, (uint32_t)result, (uint32_t)given, error, P.added_count,
                (unsigned long long)(probe_ms() - start), P.klog_lines);
    if (!P.virtual_id && P.added_count == 1u) P.virtual_id = P.added[0];
    if (P.virtual_id) return 1;
    return refused && !P.added_count ? PROBE_REFUSED : PROBE_UNCERTAIN;
}

/* Returns 0 with a working virtual pad. */
static int
probe_add_pad(void)
{
    int added = PROBE_REFUSED;
    unsigned way = 0;
    /* The next way only after a clear refusal: never two pads. */
    for (; way < sizeof(g_probe_ways) / sizeof(g_probe_ways[0]); ++way) {
        added = probe_try_way(way);
        if (added != PROBE_REFUSED || g_probe_stop) break;
    }
    if (added != 1) {
        poords4_log("RESULT add=%s\n", added == PROBE_REFUSED ? "refused" : "unknown");
        return added;
    }
    P.handle = (int32_t)P.virtual_id;
    probe_bind("bind");
    if (g_probe_stop) return PROBE_UNCERTAIN;
    /* libScePad first: its report has a documented place for the touchpad. */
    for (int driver = 0; driver < 2; ++driver) {
        ScePadData neutral;
        if (driver && P.hid_fd < 0) P.hid_fd = open("/dev/hid", O_RDWR);
        P.hid_insert = driver;
        probe_neutral(&neutral, sceKernelGetProcessTime());
        int32_t inserted = probe_insert_once(P.handle, &neutral);
        poords4_log("[probe] insert test by=%s id=0x%x result=0x%08x\n",
                    driver ? "driver" : "libpad", (uint32_t)P.handle, (uint32_t)inserted);
        if (inserted != 0) continue;
        P.insert_ms = probe_ms();
        poords4_log("RESULT add=ok way=%s insert=%s\n", g_probe_ways[way].name, driver ? "driver" : "libpad");
        return 0;
    }
    /* Not usable; probe_cleanup removes it. */
    poords4_log("RESULT add=no-input way=%s\n", g_probe_ways[way].name);
    return PROBE_UNCERTAIN;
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

/* ---- the test ---------------------------------------------------------- */

static int
probe_remove_ds4(void)
{
    /* The reader's id names exactly the DS4 that is read. The system's table
     * stands in when it is missing, and must not contradict it. */
    const ProbeDevice *row = probe_table_find(&P.table, P.ds4_id);
    uint64_t device = P.ds4_id;
    if (!device) device = probe_only_ds4(&P.table, (uint32_t)P.source.user_id, P.virtual_id);
    else if (device == P.virtual_id || (row && row->kind != PROBE_PAD_DS4)) device = 0;
    if (!device) {
        poords4_log("RESULT remove=skipped reason=ds4-not-certain reader_id=0x%x\n", P.ds4_id);
        return -1;
    }
    poords4_log("[probe] taking DS4 id=0x%llx from the system\n", (unsigned long long)device);
    int32_t local = P.disconnect ? P.disconnect(device) : -1;
    return probe_mbus("remove", "sceMbusDisconnectDevice", local, device, 0);
}

static void
probe_play(void)
{
    ProbeHold hold = {0};
    uint64_t start = probe_ms();
    unsigned inserts = P.inserts, errors = P.insert_errors, changes = P.setting_changes;
    P.frames = P.disconnected = P.intercepted = P.read_errors = 0;
    P.peak_large = P.peak_small = 0;
    probe_notify("PoorDS4 test: start a PS5 game and play with the DS4. "
                 "When you are done, hold L3 and R3 together for 3 seconds.");
    while (probe_ms() - start < PROBE_GAME_MS) {
        if (probe_tick() != 0) break;
        uint32_t buttons = probe_reader_live(probe_ms()) ? P.pad.buttons : 0;
        /* Only both together count here, so a single one never disarms it. */
        if ((buttons & (PROBE_BTN_L3 | PROBE_BTN_R3)) != (PROBE_BTN_L3 | PROBE_BTN_R3)) buttons = 0;
        if (probe_hold(&hold, buttons, probe_ms(), PROBE_FINISH_MS)) break;
    }
    poords4_log("RESULT play_seconds=%llu reports=%u disconnected=%u intercepted=%u read_errors=%u "
                "inserts=%u insert_errors=%u\n",
                (unsigned long long)((probe_ms() - start) / 1000u), P.frames, P.disconnected,
                P.intercepted, P.read_errors, P.inserts - inserts, P.insert_errors - errors);
    poords4_log("RESULT rumble_changes=%u byte3_peak=%u byte4_peak=%u read_errors=%u\n",
                P.setting_changes - changes, P.peak_large, P.peak_small, P.setting_errors);
}

/* The old reader may resume by itself; otherwise a new one is started. */
static int
probe_return_ds4(const char *when)
{
    uint64_t start = probe_ms();
    while (probe_ms() - start < 20000u && !probe_reader_live(probe_ms()))
        if (probe_tick() != 0) return -1;
    int same = probe_reader_live(probe_ms());
    if (!same) {
        P.forwarding = 0;
        if (probe_stop_reader() != 0) {
            g_probe_stop = 1;
            return -1;
        }
        probe_resume_clock();
        if (probe_start_reader(60000) != 0) {
            poords4_log("RESULT return_%s=no\n", when);
            return -1;
        }
    }
    poords4_log("RESULT return_%s=yes reader=%s after=%llums\n", when, same ? "same" : "new",
                (unsigned long long)(probe_ms() - start));
    return probe_start_forwarding(when);
}

static void
probe_reconnect(void)
{
    uint64_t start = probe_ms();
    probe_notify("PoorDS4 test: turn the DS4 off by holding PS for 10 seconds. "
                 "Then press PS once to turn it on again.");
    while (probe_ms() - start < 60000u && probe_reader_live(probe_ms()))
        if (probe_tick() != 0) return;
    if (probe_reader_live(probe_ms())) {
        poords4_log("RESULT return_reconnect=not-tested\n");
        return;
    }
    poords4_log("[probe] DS4 is off\n");
    unsigned screens = P.user_screens;
    (void)probe_return_ds4("reconnect");
    (void)probe_wait(2000);
    poords4_log("RESULT user_screens_after_reconnect=%u\n", P.user_screens - screens);
    probe_log_table("reconnect");
}

static void
probe_run(void)
{
    static const char twice[] =
        "PoorDS4 test: on the home screen, press right on the d-pad once. Did it move two steps?";
    probe_notify("PoorDS4 pad test: turn on your DS4 and wait. Do not turn on another controller.");
    if (probe_start_reader(120000) != 0) {
        poords4_log("RESULT reader=not-found\n");
        probe_notify("PoorDS4 test: no DS4 found. Nothing was changed.");
        return;
    }
    if (!probe_measure_reader("before", 3000)) return;

    int added = probe_add_pad();
    if (added != 0) {
        /* Nothing left behind: refused, or probe_cleanup removes it. */
        if (g_probe_stop && (added == PROBE_REFUSED || P.handle > 0)) return;
        probe_notify(added == PROBE_REFUSED
            ? "PoorDS4 test: the console refused the virtual controller. Nothing was changed."
            : "PoorDS4 test: the virtual controller could not be used. Restart the console before you play.");
        return;
    }
    if (probe_start_forwarding("both") != 0) return;
    if (probe_wait(3000) != 0) return;
    poords4_log("RESULT user_screen_requests=%u\n", P.user_screens);
    probe_log_table("added");
    if (probe_ask("user_screen_visible",
                  "PoorDS4 test: is a screen open that asks who is using the controller?", 60000) == 1) {
        probe_notify("PoorDS4 test: choose your own profile with the DS4 now.");
        if (probe_wait(15000) != 0) return;
        (void)probe_ask("user_screen_closed_by_ds4",
                        "PoorDS4 test: could you close that screen with the DS4?", 60000);
    }
    (void)probe_ask("double_input_before_removal", twice, 60000);
    if (g_probe_stop) return;

    int removed = probe_remove_ds4() == 0;
    /* The DS4 may have been what kept the pad from being assigned. */
    if (removed && !P.bound) probe_bind("bind_after_removal");
    int live = probe_measure_reader("after_removal", 5000);
    if (g_probe_stop) return;
    probe_log_table("removed");
    if (!live) {
        probe_notify("PoorDS4 test: the DS4 is gone. Press PS to turn it on again.");
        if (probe_return_ds4("removal") != 0) return;
    } else if (removed && probe_start_forwarding("alone") != 0) {
        return;
    }
    if (probe_ask("home_screen_reacts", "PoorDS4 test: does the home screen react to the DS4?", 60000) == 0 &&
        !P.hid_insert) {
        /* libScePad may accept reports and still not deliver them. */
        if (P.hid_fd < 0) P.hid_fd = open("/dev/hid", O_RDWR);
        P.hid_insert = P.hid_fd >= 0;
        if (P.hid_insert && probe_ask("home_screen_reacts_driver",
                                      "PoorDS4 test: and now, does the home screen react?", 60000) != 1)
            P.hid_insert = 0;
        poords4_log("[probe] input goes on by=%s\n", P.hid_insert ? "driver" : "libpad");
    }
    (void)probe_ask("double_input_after_removal", twice, 60000);
    if (g_probe_stop) return;

    probe_play();
    if (g_probe_stop) return;
    (void)probe_ask("game_reacts", "PoorDS4 test: did the game react to the DS4?", 60000);
    (void)probe_ask("game_rumble_expected", "PoorDS4 test: should the game have vibrated while you played?", 60000);
    if (g_probe_stop) return;
    probe_reconnect();
    P.completed = !g_probe_stop;
}

static void
probe_cleanup(void)
{
    P.forwarding = 0;
    if (P.woke) {
        /* Calls into the system right after rest mode have left other
         * payloads' users with a grey screen (OmniPad CE, src/rest.h). */
        uint64_t start = probe_ms();
        while (probe_ms() - start < PROBE_WAKE_QUIET_MS) usleep(100000);
    }
    if (P.handle > 0) {
        ScePadData neutral;
        probe_neutral(&neutral, sceKernelGetProcessTime());
        (void)probe_insert_once(P.handle, &neutral);
        usleep(50000);
        int32_t result = probe_delete(P.handle);
        poords4_log("RESULT virtual_pad_removed=%s result=0x%08x\n",
                    result == 0 ? "yes" : "no", (uint32_t)result);
        P.handle = 0;
        if (result != 0)
            probe_notify("PoorDS4 test: the virtual controller could not be removed. Restart the console.");
    }
    (void)probe_stop_reader();
    if (P.klog_fd >= 0) close(P.klog_fd);
    if (P.hid_fd >= 0) close(P.hid_fd);
    if (P.elevated) {
        (void)kernel_set_ucred_caps(getpid(), P.saved_caps);
        (void)kernel_set_ucred_authid(getpid(), P.saved_authid);
    }
}

int
main(void)
{
    P.log_fd = P.lock_fd = P.klog_fd = P.hid_fd = -1;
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
    poords4_log("[probe] virtual pad probe version=2 poords4=%s firmware=0x%08x\n",
                POORDS4_VERSION, kernel_get_fw_version());

    int32_t pad_result = -1;
    int elevated = probe_elevate();
    (void)sceUserServiceInitialize(NULL);
    /* libScePad's virtual device calls need libSceMbus in the process. */
    void *mbus = dlopen("/system/common/lib/libSceMbus.sprx", RTLD_NOW | RTLD_GLOBAL);
    if (!mbus) mbus = dlopen("libSceMbus.sprx", RTLD_NOW | RTLD_GLOBAL);
    if (mbus) {
        P.bind = (ProbeBind)(uintptr_t)dlsym(mbus, "sceMbusBindDeviceWithUserId");
        P.disconnect = (ProbeDisconnect)(uintptr_t)dlsym(mbus, "sceMbusDisconnectDevice");
    }
    pad_result = scePadInit();
    int32_t privilege = scePadSetProcessPrivilege(1);
    poords4_log("[probe] setup elevated=%d mbus=%d bind=%d disconnect=%d pad=0x%08x privilege=0x%08x\n",
                elevated == 0, mbus != NULL, P.bind != NULL, P.disconnect != NULL,
                (uint32_t)pad_result, (uint32_t)privilege);
    /* Without the kernel log the new pad's id stays unknown, and a pad that
     * cannot be named can be neither assigned nor removed. */
    if (elevated != 0 || pad_result != 0 || probe_open_klog() != 0) {
        poords4_log("RESULT setup=failed\n");
        probe_notify("PoorDS4 test: setup failed. Close other log viewers or restart the console, then try again.");
    } else {
        probe_resume_clock();
        probe_run();
    }
    probe_cleanup();
    poords4_log("RESULT finished=%s\n", P.completed ? "yes" : "early");
    probe_notify("PoorDS4 test ended. The result is in /data/poords4/vpad-probe.log. "
                 "Turn the DS4 off and on before you use it normally.");
    if (P.log_fd >= 0) close(P.log_fd);
    close(P.lock_fd);
    payload_exit(0);
    return 0;
}
