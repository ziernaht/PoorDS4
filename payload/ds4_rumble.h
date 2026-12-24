/* SPDX-License-Identifier: GPL-3.0-or-later */
/* DualShock 4 rumble: the main thread's side. Included once, by the
 * supervisor. Off unless /data/poords4/ds4-rumble exists when PoorDS4 starts.
 *
 * The values are the ones the existing relay sends to the reader for
 * scePadSetVibration. That path is unchanged and still decides what is
 * valid: menus, stale commands, reconnects and session ends all stop the
 * motors here too. */
#ifndef POORDS4_DS4_RUMBLE_H
#define POORDS4_DS4_RUMBLE_H

#include "ds4_bt_writer.h"
#include "game_rumble_relay.h"

#define DS4_RUMBLE_FILE     POORDS4_DATA_DIR "/ds4-rumble"
#define DS4_RUMBLE_CHECK_MS 250u
#define DS4_RUMBLE_SILENT_MS 200u       /* a pad normally sends every few ms */
#define DS4_RUMBLE_LOST_MS  1000u       /* after this its link may be another one */

/* The DualShock 4 connection served by the writer. The writer can only tell
 * the pad's link by its input, so a connection is taken up only while it is
 * the only one. It is kept when another DualShock 4 joins later. */
typedef struct {
    int on, slot;               /* reader slot, -1: none */
    uint64_t session, epoch;
    uint32_t pad, last;         /* its number for the writer, and the last one given */
    unsigned connected;
    uint64_t next_check;
    pid_t reader_pid;
    intptr_t reader_args;
    uint64_t input, input_at;   /* the time stamp of its last sample, and when it changed */
    unsigned inputs;            /* how often that was seen, 2 at most */
    int silent;
    /* since the session began */
    unsigned starts;
    uint8_t moving, top_large, top_small;
} Ds4Rumble;

static Ds4Rumble g_ds4_rumble = {.slot = -1};

/* mask: the reader slots with a connected DualShock 4. Returns 1 when the
 * served connection changed. */
static int
ds4_rumble_choose(Ds4Rumble *r, const PoorDS4RumbleStatus source[POORDS4_MAX_SLOTS], unsigned mask)
{
    int only = -1;
    r->connected = 0;
    for (int i = 0; i < (int)POORDS4_MAX_SLOTS; ++i)
        if (mask & (1u << i)) {
            r->connected++;
            only = i;
        }
    if (r->slot >= 0 && (mask & (1u << r->slot)) &&
        source[r->slot].session == r->session && source[r->slot].epoch == r->epoch)
        return 0;
    if (r->connected != 1) {
        int had = r->slot >= 0;
        r->slot = -1;
        r->pad = 0;
        return had;
    }
    r->slot = only;
    r->session = source[only].session;
    r->epoch = source[only].epoch;
    r->inputs = 0;
    r->silent = 0;
    if (++r->last == 0)
        r->last = 1;
    r->pad = r->last;
    return 1;
}

/* One sample of the served pad. A pad that stops sending has dropped off or is
 * about to. Returns 1 when it came back after so long that its link must be
 * looked for again. Time stamps that never change say nothing. */
static int
ds4_rumble_input(Ds4Rumble *r, uint64_t stamp, uint64_t now)
{
    uint64_t quiet = now - r->input_at;
    int was_silent = r->silent;
    if (!r->inputs || stamp != r->input) {
        if (r->inputs < 2)
            r->inputs++;
        r->input = stamp;
        r->input_at = now;
        r->silent = 0;
        return was_silent && quiet >= DS4_RUMBLE_LOST_MS;
    }
    r->silent = r->inputs >= 2 && quiet >= DS4_RUMBLE_SILENT_MS;
    return 0;
}

/* What the motors of the served pad should do now. */
static void
ds4_rumble_value(const Ds4Rumble *r, const PoorDS4GameRumbleRelay *routes, uint64_t now, uint8_t *large, uint8_t *small)
{
    *large = *small = 0;
    if (!routes || r->slot < 0)
        return;
    for (unsigned i = 0; i < POORDS4_MAX_SLOTS; ++i)
        if ((int)routes[i].source_slot == r->slot && routes[i].session == r->session &&
            routes[i].epoch == r->epoch && poords4_game_rumble_motors(&routes[i], now, large, small))
            return;
}

#if defined(__PROSPERO__) || defined(POORDS4_DS4_RUMBLE_TEST)

static void
ds4_rumble_start(void)
{
    if (access(DS4_RUMBLE_FILE, F_OK) != 0) {
        poords4_log("[PoorDS4] DS4 RUMBLE off, no " DS4_RUMBLE_FILE "\n");
        return;
    }
    g_ds4_rumble.on = ds4_bt_writer_start();
    poords4_log("[PoorDS4] DS4 RUMBLE experimental writer started=%d\n", g_ds4_rumble.on);
}

/* Reads the served pad's last sample. When the reader has none, nothing is
 * known, and the age of the relay's value limits what is written. */
static void
ds4_rumble_listen(Ds4Rumble *r, uint64_t now)
{
    ScePadData pad;
    uint32_t seq = 0;
    if (r->slot < 0 || wireless_ds4_remote_reader_read_slot(r->reader_pid, r->reader_args,
            (unsigned)r->slot, &pad, sizeof pad, &seq) != 0)
        return;
    int before = r->silent;
    if (ds4_rumble_input(r, pad.timestamp, now)) {
        r->slot = -1;           /* taken up again at the next check */
        r->pad = 0;
        r->next_check = 0;
        ds4_bt_writer_pad(0);   /* and stays silent until then */
    }
    if (before != r->silent) {
        if (r->pad)
            ds4_bt_writer_silent(r->silent);
        poords4_log("[PoorDS4] DS4 RUMBLE pad input %s\n", r->silent ? "stopped" : "back");
    }
}

/* From every wait of the supervisor. */
static void
ds4_rumble_service(pid_t reader_pid, intptr_t reader_args, uint64_t now)
{
    Ds4Rumble *r = &g_ds4_rumble;
    PoorDS4RumbleStatus source[POORDS4_MAX_SLOTS];
    unsigned mask = 0;
    if (!r->on)
        return;
    ds4_bt_writer_tick();
    if (now < r->next_check)
        return;
    r->next_check = now + DS4_RUMBLE_CHECK_MS;
    r->reader_pid = reader_pid;
    r->reader_args = reader_args;
    for (unsigned i = 0; i < POORDS4_MAX_SLOTS && reader_pid > 0 && reader_args; ++i) {
        int result = wireless_ds4_reader_rumble_status_slot(reader_pid, reader_args, i, &source[i]);
        if (result == -2)       /* no reading this time: nothing is known to have changed */
            return;
        if (result == 0 && source[i].connected)
            mask |= 1u << i;
    }
    unsigned before = r->connected;
    int changed = ds4_rumble_choose(r, source, mask);
    if (changed) {
        if (r->pad)
            ds4_bt_writer_silent(0);
        ds4_bt_writer_pad(r->pad);
    }
    ds4_rumble_listen(r, now);
    if (changed || before != r->connected)
        poords4_log("[PoorDS4] DS4 RUMBLE pads=%u serving slot=%d connection=%u\n",
                    r->connected, r->slot, r->pad);
}

/* After each relay tick, now in nanoseconds. routes NULL: the session is over. */
static void
ds4_rumble_feed(const PoorDS4GameRumbleRelay *routes, uint64_t now)
{
    Ds4Rumble *r = &g_ds4_rumble;
    uint8_t large, small;
    if (!r->on)
        return;
    ds4_rumble_listen(r, now / UINT64_C(1000000));
    ds4_rumble_value(r, routes, now, &large, &small);
    ds4_bt_writer_feed(large, small);
    if ((large || small) && !r->moving)
        r->starts++;
    r->moving = large || small;
    if (large > r->top_large)
        r->top_large = large;
    if (small > r->top_small)
        r->top_small = small;
    if (!routes) {
        poords4_log("[PoorDS4] DS4 RUMBLE session vibrations=%u strongest=%u/%u\n",
                    r->starts, r->top_large, r->top_small);
        r->starts = 0;
        r->top_large = r->top_small = 0;
    }
}

/* As soon as the supervisor knows that it must end. Never waits. */
static void
ds4_rumble_quit(void)
{
    if (g_ds4_rumble.on)
        ds4_bt_writer_quit();
}

static void
ds4_rumble_stop(void)
{
    if (!g_ds4_rumble.on)
        return;
    ds4_bt_writer_stop();
    g_ds4_rumble.on = 0;
}

#endif
#endif
