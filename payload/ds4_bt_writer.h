/* SPDX-License-Identifier: GPL-3.0-or-later */
/* DualShock 4 rumble: the Bluetooth writer. Experimental, off by default.
 *
 * While a PS5 game runs, libScePad accepts vibration for a DualShock 4 and
 * the pad does not move. This writes the pad's own output report 0x11 on the
 * link the console already has to it. The pad stays paired as it is.
 *
 * CREDIT. Adapted from the writer Raid-evel published for PoorDS4 (branch
 * ds4-rumble-0.3.0, commit 1034ddf, GPL-3.0-or-later). Its way to the
 * console's Bluetooth chip was learned from AnyPad PS5 by elmonomalvad0
 * (GPL-3.0-or-later): the chip is a USB device that can be opened beside the
 * system's driver through its ugen node with FreeBSD's USB_FS_* ioctls.
 *
 * Reported by Raid-evel on one PS5 on 13.42 (MediaTek 0e8d:3603 at
 * /dev/ugen0.2, DualShock 4 054c:09cc), and kept here unchanged:
 *  - The first bulk OUT (0x01) takes HCI commands. ACL data goes to the OUT
 *    numbered like the ACL IN (0x02 with 0x82). Without such an endpoint
 *    nothing is written at all.
 *  - The report goes out as SET_REPORT (0x52) on the control channel 0x40
 *    with its CRC seeded with 0xA2. As DATA on the interrupt channel it also
 *    turns the motors, but the pad's speaker loses its sound.
 *  - Flags 0x03: motors and light bar. The light bar turns dim blue.
 *  - Reading the chip takes packets from the system's own reads. Pads
 *    stopped answering until a restart on three occasions, cause unknown.
 *
 * Different here, to touch the chip as little as possible:
 *  - Nothing is opened until exactly one DualShock 4 is connected.
 *  - The chip is read only to find the pad's link: once per connection, for
 *    400 ms at most, three tries at most.
 *  - A report is written when a value changes by 5 % or more, then every
 *    50 ms while a motor turns, instead of every 16 ms.
 *  - The pad keeps the input rate it had. The report carries the interval at
 *    which the pad sends input, in ms, in the low 6 bits of its second byte
 *    (Linux, hid-playstation.c). A fixed 0xC8 sets 8 ms, 125 samples a
 *    second. Here the interval is measured before the first report and sent
 *    back unchanged. 8 is used only when it could not be measured.
 *  - Nothing is written while the pad sends no input. Packets for a link that
 *    dropped would pile up in the chip, which all controllers share. The
 *    system cannot count these packets, so it cannot hold them back.
 *  - After a failure the chip is closed for good, not opened again.
 *  - The writer ends, and closes the chip, as soon as the supervisor sees
 *    sleep, shutdown or a stop request.
 *
 * Threads. A stuck Bluetooth driver must not hold up controller input, so
 * only the writer's thread touches the chip and the main thread never waits
 * for it, except (bounded) at exit. They share the atomics in g_btw. Logging
 * stays on the main thread: the writer queues its lines for
 * ds4_bt_writer_tick().
 */
#ifndef POORDS4_DS4_BT_WRITER_H
#define POORDS4_DS4_BT_WRITER_H

#include <stdint.h>
#include <string.h>

#define BTW_FRAME_LEN  87       /* 4 ACL + 4 L2CAP + 1 HID header + 78 report */
#define BTW_ACL_MAX    1100
#define BTW_FLAGS      0x03u    /* motors and light bar */
#define BTW_BLUE       0x40u    /* the light bar colour that goes with them */
#define BTW_POLL_US    8000
#define BTW_SERVE_US   2000     /* with a pad to serve: a new value goes out sooner */
#define BTW_STEP       12       /* smaller changes wait for the next repeat */
#define BTW_INTERVAL   8        /* ms, when the pad's own is not known */
#define BTW_PAIRS      3        /* measurements of it wanted */
#define BTW_PAIRS_MS   40       /* and the longest wait for them once the link is known */
#define BTW_HOLD_MS    250      /* the main thread repeats values; silence means stop */
#define BTW_PERIOD_MS  16       /* least time between two reports */
#define BTW_REFRESH_MS 50       /* repeat of an unchanged value */
#define BTW_ZEROS      3        /* reports written to stop the motors */
#define BTW_LOOK_MS    400
#define BTW_LOOKS      3
#define BTW_LOOK_GAP_MS 3000
#define BTW_TEST_MS    500      /* start-up vibration */
#define BTW_TEST_LEVEL 200
#define BTW_GIVE_UP_MS 2000

/* ---- pure parts, also run on the host ---- */

/* CRC-32 (IEEE, reflected), carried on from crc. */
static uint32_t
btw_crc(uint32_t crc, const uint8_t *p, int n)
{
    while (n-- > 0) {
        crc ^= *p++;
        for (int k = 0; k < 8; ++k)
            crc = (crc & 1u) ? UINT32_C(0xEDB88320) ^ (crc >> 1) : crc >> 1;
    }
    return crc;
}

/* The whole ACL packet for one output report 0x11. interval: how often the
 * pad sends input, 1 to 62 ms. */
static void
btw_frame(uint8_t pkt[BTW_FRAME_LEN], unsigned handle, unsigned interval, uint8_t large, uint8_t small)
{
    static const uint8_t seed = 0xA2;
    uint8_t *rep = pkt + 9;
    memset(pkt, 0, BTW_FRAME_LEN);
    pkt[0] = (uint8_t)handle;                   /* ACL: handle, first packet (0x2000) */
    pkt[1] = (uint8_t)(((handle >> 8) & 0x0Fu) | 0x20u);
    pkt[2] = 83;                                /* ACL length: L2CAP header + 79 */
    pkt[4] = 79;                                /* L2CAP length: HID header + report */
    pkt[6] = 0x40;                              /* L2CAP channel: the pad's HID control */
    pkt[8] = 0x52;                              /* HID SET_REPORT, output */
    rep[0] = 0x11;
    rep[1] = (uint8_t)(0xC0u | (interval & 0x3Fu));
    rep[2] = 0x20;
    rep[3] = BTW_FLAGS;
    rep[4] = 0x04;
    rep[6] = small;                             /* on the right */
    rep[7] = large;                             /* on the left */
    rep[10] = BTW_BLUE;                         /* red and green stay 0 */
    uint32_t crc = ~btw_crc(btw_crc(UINT32_C(0xFFFFFFFF), &seed, 1), rep, 74);
    for (int i = 0; i < 4; ++i)
        rep[74 + i] = (uint8_t)(crc >> (8 * i));
}

/* What one look at the chip's incoming packets showed. */
typedef struct {
    int full;                   /* the link that sent input report 0x11, or -1 */
    int mixed;                  /* more than one link did */
    int minimal;                /* a link that sent report 0x01, only for the log */
    unsigned packets, other;    /* ACL packets, and HID input with another id */
    uint8_t other_id;
    /* the pad's input interval, from its own report counter and clock */
    int timed;                  /* count and clock hold an earlier report */
    unsigned count, clock;
    unsigned pairs, interval_us;
} BtwSeen;

/* Input report 0x11 of the pad: a 6-bit counter that goes up with each report
 * and a 16-bit clock in units of 16/3 us. Reports may be missing here, since
 * the system reads the chip too: only two in a row are compared. */
static void
btw_time(BtwSeen *seen, const uint8_t *report)
{
    unsigned count = report[9] >> 2, clock = (unsigned)report[12] | (unsigned)report[13] << 8;
    unsigned units = (clock - seen->clock) & 0xFFFFu;
    if (seen->timed && count == ((seen->count + 1u) & 0x3Fu) && units) {
        unsigned us = units * 16u / 3u;
        if (!seen->pairs || us < seen->interval_us)
            seen->interval_us = us;
        seen->pairs++;
    }
    seen->timed = 1;
    seen->count = count;
    seen->clock = clock;
}

/* The interval in whole ms for the pad's output report, 0: not known. */
static unsigned
btw_interval(const BtwSeen *seen)
{
    unsigned ms = (seen->interval_us + 500u) / 1000u;
    if (!seen->pairs || seen->interval_us < 500u)
        return 0;
    return ms > 62u ? 0 : ms;
}

/* One ACL packet. A DualShock 4 sends report 0x11, 78 bytes long. A DualSense
 * sends 0x31. Report 0x01 may come from any device: never written to. */
static void
btw_look(BtwSeen *seen, const uint8_t *p, int n)
{
    seen->packets++;
    if (n < 10)
        return;
    unsigned head = (unsigned)p[0] | (unsigned)p[1] << 8;
    if (((head >> 12) & 3u) == 1u || p[8] != 0xA1)      /* the rest of a split packet, or not input */
        return;
    int handle = (int)(head & 0x0FFFu);
    unsigned length = (unsigned)p[4] | (unsigned)p[5] << 8;     /* HID header and report */
    if (p[9] == 0x11 && length == 79) {
        if (seen->full >= 0 && seen->full != handle)
            seen->mixed = 1;
        seen->full = handle;
        if (n >= 8 + 79)
            btw_time(seen, p + 9);
    } else if (p[9] == 0x01) {
        seen->minimal = handle;
    } else {
        seen->other++;
        seen->other_id = p[9];
    }
}

/* The pad's link after a look, or -1. */
static int
btw_link(const BtwSeen *seen)
{
    return seen->mixed ? -1 : seen->full;
}

/* Which two endpoints of the chip to use, from its configuration
 * descriptor: the ACL IN (first bulk IN) of the first HCI function
 * (interface class e0/01/01, alternate 0, with an interrupt IN and both
 * bulks), and the OUT numbered like it. Returns 0 when there is no such
 * pair: then nothing must be written. */
static int
btw_pick_endpoints(const uint8_t *cfg, int len, uint8_t *ep_in, uint8_t *ep_out)
{
    uint8_t ev = 0, in = 0, out = 0, other[8];
    int off = 0, n_other = 0, functions = 0, inside = 0;
    for (;;) {
        const uint8_t *d = cfg + off;
        int more = off + 2 <= len && d[0] >= 2 && off + d[0] <= len;
        if (!more || (d[1] == 0x04 && d[0] >= 9)) {
            /* an interface ends here: was it a whole HCI function? */
            if (inside && ev && in && out) {
                *ep_in = in;
                if ((out & 0x0Fu) == (in & 0x0Fu)) {
                    *ep_out = out;
                    return 1;
                }
                for (int i = 0; i < n_other; ++i)
                    if (!(other[i] & 0x80u) && (other[i] & 0x0Fu) == (in & 0x0Fu)) {
                        *ep_out = other[i];
                        return 1;
                    }
                return 0;
            }
            if (!more)
                return 0;
            inside = d[5] == 0xE0 && d[6] == 0x01 && d[7] == 0x01 && d[3] == 0 && functions < 4;
            if (inside)
                functions++;
            ev = in = out = 0;
            n_other = 0;
        } else if (d[1] == 0x05 && d[0] >= 7 && inside) {
            uint8_t addr = d[2], kind = d[3] & 3u;
            if (kind == 3 && (addr & 0x80u) && !ev)
                ev = addr;
            else if (kind == 2 && (addr & 0x80u) && !in)
                in = addr;
            else if (kind == 2 && !(addr & 0x80u) && !out)
                out = addr;
            else if (kind == 2 && n_other < 8)
                other[n_other++] = addr;
        }
        off += d[0];
    }
}

/* What the pad was last told. */
typedef struct {
    uint8_t large, small;
    int zeros;                  /* stop reports still owed */
    long wrote;
} BtwMotors;

/* A start, a stop or a step that can be felt. */
static int
btw_step(uint8_t from, uint8_t to)
{
    return !from != !to || from - to >= BTW_STEP || to - from >= BTW_STEP;
}

/* Is a report due? Changes go out at once (16 ms apart at least), the present
 * value is repeated, and a stop is written BTW_ZEROS times: a lost stop would
 * leave a motor turning. */
static int
btw_due(const BtwMotors *m, uint8_t large, uint8_t small, long now)
{
    long since = now - m->wrote;
    if (btw_step(m->large, large) || btw_step(m->small, small))
        return since >= BTW_PERIOD_MS;
    return (large || small || m->zeros > 0) && since >= BTW_REFRESH_MS;
}

static void
btw_wrote(BtwMotors *m, uint8_t large, uint8_t small, long now)
{
    if (large || small)
        m->zeros = BTW_ZEROS;
    else if (m->zeros > 0)
        m->zeros--;
    m->large = large;
    m->small = small;
    m->wrote = now;
}

#if defined(__PROSPERO__) || defined(POORDS4_DS4_RUMBLE_TEST)

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <dev/usb/usb.h>
#include <dev/usb/usb_ioctl.h>

#define BTW_READS   4                   /* ACL reads kept pending during a look */
#define BTW_X_OUT   BTW_READS
#define BTW_XFERS   (BTW_READS + 1)
#define BTW_LINES   16u

static struct {
    /* main thread -> writer */
    _Atomic uint32_t pad;               /* the connection to serve, 0: none */
    _Atomic uint32_t value;             /* count << 16 | large << 8 | small */
    _Atomic int silent;                 /* the pad sends nothing: write nothing */
    _Atomic int quit;
    /* writer -> main thread */
    _Atomic int done;
    _Atomic unsigned line_in, line_out;
    struct { char log[200], screen[80]; } line[BTW_LINES];
    /* main thread only */
    int started;
} g_btw;

/* Writer thread only. */
static struct {
    int fd, dead, n_reads, out_done, out_errors;
    uint8_t ep_in, ep_out;
    struct usb_fs_endpoint ep[BTW_XFERS];
    void *bufp[BTW_XFERS];
    uint32_t lenp[BTW_XFERS];
    uint8_t buf[BTW_XFERS][BTW_ACL_MAX];
    uint8_t busy[BTW_XFERS];
} g_btw_chip = {.fd = -1};

static long
btw_now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* Writer thread: a log line and perhaps a notification for the main thread
 * to put out. Dropped when 16 are waiting. */
static void btw_post(const char *screen, const char *format, ...) __attribute__((format(printf, 2, 3)));
static void
btw_post(const char *screen, const char *format, ...)
{
    unsigned in = g_btw.line_in;
    if (in - g_btw.line_out >= BTW_LINES)
        return;
    va_list ap;
    va_start(ap, format);
    vsnprintf(g_btw.line[in % BTW_LINES].log, sizeof g_btw.line[0].log, format, ap);
    va_end(ap);
    snprintf(g_btw.line[in % BTW_LINES].screen, sizeof g_btw.line[0].screen, "%s", screen ? screen : "");
    g_btw.line_in = in + 1u;
}

/* Main thread, often: puts out what the writer left. */
static void
ds4_bt_writer_tick(void)
{
    while (g_btw.line_out != g_btw.line_in) {
        unsigned out = g_btw.line_out;
        poords4_log("[PoorDS4] DS4 RUMBLE %s\n", g_btw.line[out % BTW_LINES].log);
        if (g_btw.line[out % BTW_LINES].screen[0])
            game_bridge_notify(g_btw.line[out % BTW_LINES].screen);
        g_btw.line_out = out + 1u;
    }
}

/* ---- the chip ---- */

static int
btw_chip_start(int x, int length)
{
    struct usb_fs_start st;
    g_btw_chip.lenp[x] = (uint32_t)length;
    g_btw_chip.ep[x].nFrames = 1;
    g_btw_chip.ep[x].aFrames = 0;
    g_btw_chip.ep[x].status = 0;
    memset(&st, 0, sizeof st);
    st.ep_index = (uint8_t)x;
    if (ioctl(g_btw_chip.fd, USB_FS_START, &st) != 0) {
        int e = errno;
        if (e == ENXIO || e == ENODEV || e == EIO || e == EBADF)
            g_btw_chip.dead = 1;
        return 0;
    }
    g_btw_chip.busy[x] = 1;
    return 1;
}

static void
btw_chip_halt(int x)
{
    struct usb_fs_stop st;
    memset(&st, 0, sizeof st);
    st.ep_index = (uint8_t)x;
    (void)ioctl(g_btw_chip.fd, USB_FS_STOP, &st);
}

/* Collects the transfers that finished. seen: look at what was read, or NULL
 * to drop it. Returns whether any had finished. */
static int
btw_chip_reap(BtwSeen *seen)
{
    struct usb_fs_complete fin;
    int any = 0;
    for (;;) {
        memset(&fin, 0, sizeof fin);
        if (ioctl(g_btw_chip.fd, USB_FS_COMPLETE, &fin) != 0)
            return any;
        any = 1;
        unsigned x = fin.ep_index;
        if (x >= BTW_XFERS)
            continue;
        g_btw_chip.busy[x] = 0;
        if (x == BTW_X_OUT) {
            if (g_btw_chip.ep[x].status) {
                g_btw_chip.out_errors++;
            } else {
                g_btw_chip.out_errors = 0;
                g_btw_chip.out_done = 1;
            }
            continue;
        }
        if (!seen || g_btw_chip.ep[x].status || !g_btw_chip.ep[x].aFrames)
            continue;
        /* a finished read holds whole ACL packets */
        const uint8_t *p = g_btw_chip.buf[x];
        int n = g_btw_chip.lenp[x] > BTW_ACL_MAX ? BTW_ACL_MAX : (int)g_btw_chip.lenp[x];
        for (int off = 0; off + 4 <= n;) {
            int total = 4 + (int)((unsigned)p[off + 2] | (unsigned)p[off + 3] << 8);
            if (off + total > n)
                break;
            btw_look(seen, p + off, total);
            off += total;
        }
    }
}

static int
btw_chip_reading(void)
{
    for (int i = 0; i < BTW_READS; ++i)
        if (g_btw_chip.busy[i])
            return 1;
    return 0;
}

static void
btw_chip_close(void)
{
    struct usb_fs_uninit un;
    if (g_btw_chip.fd < 0)
        return;
    for (int i = 0; i < BTW_XFERS; ++i)
        if (g_btw_chip.busy[i]) {
            btw_chip_halt(i);
            g_btw_chip.busy[i] = 0;
        }
    memset(&un, 0, sizeof un);
    (void)ioctl(g_btw_chip.fd, USB_FS_UNINIT, &un);
    close(g_btw_chip.fd);
    g_btw_chip.fd = -1;
}

/* Opens the chip beside the system's driver: the first node that has an HCI
 * function with a safe ACL OUT. Nothing is detached, no command is sent, no
 * credentials are changed and no read is started here. trail tells what each
 * node answered: an errno, "x" when it is another device. */
static int
btw_chip_open(char *trail, size_t trail_size)
{
    static const char *const nodes[] = {"0.2", "0.3", "1.2", "0.1"};
    struct usb_fs_init init;
    struct usb_fs_open op;
    size_t used = 0;

    btw_chip_close();
    memset(&g_btw_chip, 0, sizeof g_btw_chip);
    g_btw_chip.fd = -1;
    trail[0] = 0;
    for (unsigned k = 0; k < sizeof nodes / sizeof nodes[0]; ++k) {
        struct usb_gen_descriptor gd;
        uint8_t cfg[512];
        char path[24];
        int n = 0, error = 0;
        snprintf(path, sizeof path, "/dev/ugen%s", nodes[k]);
        int fd = open(path, O_RDWR);
        if (fd >= 0) {
            memset(&gd, 0, sizeof gd);
            gd.ugd_data = cfg;
            gd.ugd_maxlen = sizeof cfg;
            gd.ugd_config_index = 0xFF;         /* the current configuration */
            if (ioctl(fd, USB_GET_FULL_DESC, &gd) == 0)
                n = gd.ugd_actlen < (int)sizeof cfg ? gd.ugd_actlen : (int)sizeof cfg;
            else
                error = errno;
        } else {
            error = errno;
        }
        if (n && btw_pick_endpoints(cfg, n, &g_btw_chip.ep_in, &g_btw_chip.ep_out)) {
            used += (size_t)snprintf(trail + used, trail_size - used, "%s=ok", nodes[k]);
            g_btw_chip.fd = fd;
            break;
        }
        if (fd >= 0)
            close(fd);
        if (error)
            used += (size_t)snprintf(trail + used, trail_size - used, "%s=%d ", nodes[k], error);
        else
            used += (size_t)snprintf(trail + used, trail_size - used, "%s=x ", nodes[k]);
        if (used >= trail_size)
            used = trail_size - 1;
    }
    if (g_btw_chip.fd < 0)
        return 0;
    if (used >= trail_size)
        used = trail_size - 1;
    for (int i = 0; i < BTW_XFERS; ++i) {
        g_btw_chip.bufp[i] = g_btw_chip.buf[i];
        g_btw_chip.lenp[i] = BTW_ACL_MAX;
        g_btw_chip.ep[i].ppBuffer = &g_btw_chip.bufp[i];
        g_btw_chip.ep[i].pLength = &g_btw_chip.lenp[i];
        g_btw_chip.ep[i].nFrames = 1;
        g_btw_chip.ep[i].flags = USB_FS_FLAG_SINGLE_SHORT_OK;
    }
    /* A bulk OUT transfer that is a multiple of the packet size must end
     * with a zero-length packet. */
    g_btw_chip.ep[BTW_X_OUT].flags = USB_FS_FLAG_FORCE_SHORT;
    memset(&init, 0, sizeof init);
    init.pEndpoints = g_btw_chip.ep;
    init.ep_index_max = BTW_XFERS;
    if (ioctl(g_btw_chip.fd, USB_FS_INIT, &init) != 0) {
        snprintf(trail + used, trail_size - used, " init=%d", errno);
        btw_chip_close();
        return 0;
    }
    for (int k = 0; k < BTW_XFERS; ++k) {       /* the OUT first, then the reads */
        int i = k ? k - 1 : BTW_X_OUT;
        memset(&op, 0, sizeof op);
        op.ep_index = (uint8_t)i;
        op.ep_no = i == BTW_X_OUT ? g_btw_chip.ep_out : g_btw_chip.ep_in;
        op.max_bufsize = BTW_ACL_MAX;
        op.max_frames = 1;
        if (ioctl(g_btw_chip.fd, USB_FS_OPEN, &op) != 0) {
            if (!g_btw_chip.n_reads)
                snprintf(trail + used, trail_size - used, " ep%02x=%d", op.ep_no, errno);
            break;
        }
        if (i < BTW_READS)
            g_btw_chip.n_reads++;
    }
    if (!g_btw_chip.n_reads) {                  /* no OUT, or not one read */
        btw_chip_close();
        return 0;
    }
    return 1;
}

/* Reads the chip until input reports show the pad's link and its interval, or
 * ms go by. Afterwards no read is pending: every incoming packet is the system's
 * again. Returns 0 when the chip is gone or a read could not be stopped. */
static int
btw_find_pad(int ms, BtwSeen *seen)
{
    long until = btw_now() + ms;
    int found = 0;
    *seen = (BtwSeen){.full = -1, .minimal = -1};
    while (!g_btw.quit && !g_btw_chip.dead && seen->pairs < BTW_PAIRS && btw_now() < until) {
        for (int i = 0; i < g_btw_chip.n_reads; ++i)
            if (!g_btw_chip.busy[i])
                (void)btw_chip_start(i, BTW_ACL_MAX);
        if (!btw_chip_reap(seen))
            usleep(1000);
        if (seen->full >= 0 && !found) {
            found = 1;
            if (until > btw_now() + BTW_PAIRS_MS)
                until = btw_now() + BTW_PAIRS_MS;
        }
    }
    for (int i = 0; i < BTW_READS; ++i)
        if (g_btw_chip.busy[i])
            btw_chip_halt(i);
    until = btw_now() + 200;
    while (btw_chip_reading() && btw_now() < until)
        if (!btw_chip_reap(seen))
            usleep(1000);
    return !g_btw_chip.dead && !btw_chip_reading();
}

/* Writes one report. Returns 1 when the transfer was started. */
static int
btw_write(int handle, unsigned interval, uint8_t large, uint8_t small)
{
    long until = btw_now() + 200;
    (void)btw_chip_reap(NULL);
    while (g_btw_chip.busy[BTW_X_OUT]) {
        if (btw_now() >= until)
            return 0;
        usleep(500);
        (void)btw_chip_reap(NULL);
    }
    btw_frame(g_btw_chip.buf[BTW_X_OUT], (unsigned)handle, interval, large, small);
    return btw_chip_start(BTW_X_OUT, BTW_FRAME_LEN);
}

/* ---- the writer ---- */

static void *
btw_thread(void *unused)
{
    static const char lost[] = "PoorDS4: DualShock 4 rumble stopped";
    BtwMotors motors = {0};
    BtwSeen seen;
    uint32_t pad = 0, last = g_btw.value;
    int handle = -1, looks = 0, tested = 0;
    unsigned interval = BTW_INTERVAL;
    long t_value = 0, t_look = 0, t_fail = 0, t_test = 0;
    unsigned long written = 0, failed = 0;
    char trail[96];
    (void)unused;

    while (!g_btw.quit) {
        usleep(handle >= 0 ? BTW_SERVE_US : BTW_POLL_US);
        long now = btw_now();
        uint32_t want = g_btw.pad, value = g_btw.value;
        uint8_t large = 0, small = 0;

        if (want != pad) {                      /* the pad left, or came back */
            /* A new number means that the old link may be gone: not a word to it. */
            if (handle >= 0 && !want && !g_btw.silent && (motors.large || motors.small))
                (void)btw_write(handle, interval, 0, 0);
            motors = (BtwMotors){0};
            pad = want;
            handle = -1;
            looks = 0;
            t_look = t_test = 0;
        }
        if (value != last) {
            last = value;
            t_value = now;
        }

        if (pad && handle < 0 && looks < BTW_LOOKS && now >= t_look) {
            if (g_btw_chip.fd < 0) {
                if (!btw_chip_open(trail, sizeof trail)) {
                    btw_post("PoorDS4: DualShock 4 rumble is not available",
                             "writer stopped: Bluetooth chip not opened, nodes %s", trail);
                    break;
                }
                btw_post(NULL, "chip open nodes %s acl_in=0x%02x acl_out=0x%02x reads=%d",
                         trail, g_btw_chip.ep_in, g_btw_chip.ep_out, g_btw_chip.n_reads);
            }
            looks++;
            if (!btw_find_pad(BTW_LOOK_MS, &seen)) {
                btw_post(lost, "writer stopped: chip reads failed dead=%d", g_btw_chip.dead);
                break;
            }
            now = btw_now();
            t_look = now + BTW_LOOK_GAP_MS;
            handle = btw_link(&seen);
            interval = btw_interval(&seen);
            if (!interval)
                interval = BTW_INTERVAL;
            btw_post(handle < 0 && looks == BTW_LOOKS && !tested ?
                     "PoorDS4: DualShock 4 not found for rumble" : NULL,
                     "look=%d link=0x%03x full=%d minimal=%d mixed=%d packets=%u other=%u id=0x%02x "
                     "interval_us=%u pairs=%u interval_sent=%u",
                     looks, (unsigned)handle & 0xFFFFu, seen.full, seen.minimal, seen.mixed,
                     seen.packets, seen.other, seen.other_id,
                     seen.interval_us, seen.pairs, interval);
            if (handle >= 0 && !tested)
                t_test = now + BTW_TEST_MS;
            else if (handle >= 0)
                motors.zeros = BTW_ZEROS;       /* whatever it was doing before */
        }
        if (handle < 0)
            continue;
        if (g_btw.silent) {
            (void)btw_chip_reap(NULL);
            continue;
        }

        if (t_test) {
            /* Once per run: the user feels that the writer works, whatever
             * the game does, and the chip shows that it takes the reports. */
            if (now < t_test) {
                large = small = BTW_TEST_LEVEL;
            } else if (!motors.wrote) {         /* silent all the while */
                t_test = now + BTW_TEST_MS;
            } else if (!motors.large && !motors.small && !motors.zeros) {
                (void)btw_chip_reap(NULL);
                t_test = 0;
                tested = 1;
                if (!g_btw_chip.out_done) {
                    btw_post("PoorDS4: DualShock 4 rumble is not available",
                             "writer stopped: the chip took no report written=%lu failed=%lu", written, failed);
                    break;
                }
                btw_post("PoorDS4: DualShock 4 rumble ready",
                         "writer ready link=0x%03x test_reports=%lu failed=%lu",
                         (unsigned)handle, written, failed);
            }
        } else if (now - t_value < BTW_HOLD_MS) {
            large = (uint8_t)(value >> 8);
            small = (uint8_t)value;
        }

        if (!btw_due(&motors, large, small, now)) {
            (void)btw_chip_reap(NULL);
            continue;
        }
        if (btw_write(handle, interval, large, small)) {
            written++;
            btw_wrote(&motors, large, small, now);
            if (g_btw_chip.out_errors < 10) {
                t_fail = 0;
                continue;
            }
        } else {
            failed++;
        }
        if (!t_fail)
            t_fail = now;
        if (g_btw_chip.dead || g_btw_chip.out_errors >= 10 || btw_now() - t_fail >= BTW_GIVE_UP_MS) {
            btw_post(lost, "writer stopped: reports not taken written=%lu failed=%lu errors=%d dead=%d",
                     written, failed, g_btw_chip.out_errors, g_btw_chip.dead);
            break;
        }
    }
    /* Never leave a motor turning, and let the last report out before the
     * close cancels what is pending. */
    if (g_btw_chip.fd >= 0 && !g_btw_chip.dead && handle >= 0) {
        if (!g_btw.silent && (motors.large || motors.small))
            for (int i = 0; i < 2; ++i)
                (void)btw_write(handle, interval, 0, 0);
        for (int i = 0; i < 100 && g_btw_chip.busy[BTW_X_OUT]; ++i)
            if (!btw_chip_reap(NULL))
                usleep(1000);
    }
    btw_chip_close();
    btw_post(NULL, "writer closed written=%lu failed=%lu", written, failed);
    g_btw.done = 1;
    return NULL;
}

/* Main thread, once. Returns 1 when the writer runs. On 0 PoorDS4 goes on
 * exactly as without it. */
static int
ds4_bt_writer_start(void)
{
    pthread_t thread;
    if (g_btw.started)
        return 1;
    if (pthread_create(&thread, NULL, btw_thread, NULL) != 0)
        return 0;
    (void)pthread_detach(thread);
    g_btw.started = 1;
    return 1;
}

/* Main thread: which connection to serve. A new number makes the writer look
 * for the pad's link again; 0 stops it from writing at all. */
static void
ds4_bt_writer_pad(uint32_t connection)
{
    g_btw.pad = connection;
}

/* Main thread: whether the pad has stopped sending input. */
static void
ds4_bt_writer_silent(int silent)
{
    g_btw.silent = silent;
}

/* Main thread, at least every BTW_HOLD_MS while a motor should turn. */
static void
ds4_bt_writer_feed(uint8_t large, uint8_t small)
{
    uint32_t count = (g_btw.value >> 16) + 1u;
    g_btw.value = count << 16 | (uint32_t)large << 8 | small;
}

/* Main thread: asks the writer to stop the motors and close the chip. */
static void
ds4_bt_writer_quit(void)
{
    g_btw.quit = 1;
}

/* Main thread, at exit: waits for that, 1.5 s at most. */
static void
ds4_bt_writer_stop(void)
{
    if (!g_btw.started)
        return;
    ds4_bt_writer_quit();
    for (int i = 0; i < 300 && !g_btw.done; ++i)
        usleep(5000);
    ds4_bt_writer_tick();
    if (!g_btw.done)
        poords4_log("[PoorDS4] DS4 RUMBLE writer did not stop in time\n");
}

#endif
#endif
