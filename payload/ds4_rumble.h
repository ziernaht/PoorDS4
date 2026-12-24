/* SPDX-License-Identifier: GPL-3.0-or-later */
/* DualShock 4 rumble: the main thread's side. Included once, by the
 * supervisor. Off unless /data/poords4/ds4-rumble exists when PoorDS4 starts.
 *
 * The values are the ones a game gives scePadSetVibration. The existing
 * relay takes them from the game every 33 ms, sends them to the reader and
 * decides what is valid: menus, reconnects, failures and session ends. It is
 * unchanged. Here the same record is only read, on every turn of the session
 * loop (about 8 ms), so that a pad reacts sooner, and used only while the
 * relay's route is good. */
#ifndef POORDS4_DS4_RUMBLE_H
#define POORDS4_DS4_RUMBLE_H

#include "ds4_bt_writer.h"
#include "game_rumble_relay.h"

#define DS4_RUMBLE_FILE     POORDS4_DATA_DIR "/ds4-rumble"
#define DS4_RUMBLE_CHECK_MS 250u
#define DS4_RUMBLE_SILENT_MS 200u       /* a pad normally sends every few ms */
#define DS4_RUMBLE_LOST_MS  1000u       /* after this its link may be another one */
#define DS4_RUMBLE_PULSE_NS UINT64_C(40000000)      /* a pulse too short to be seen lasts this long */
#define DS4_RUMBLE_KEEP_NS  UINT64_C(250000000)     /* a value lasts so long when it cannot be read */
#define DS4_RUMBLE_HUNG_NS  UINT64_C(750000000)     /* the reader owes the relay an answer */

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
    /* the game's vibration request */
    uint64_t generation, seen;  /* the last one looked at */
    uint64_t read_at, pulse_until, owed, owed_since;
    uint8_t large, small;
    int route_failed;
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

/* The relay's route for the served pad while it may move its motors. */
static const PoorDS4GameRumbleRelay *
ds4_rumble_route(Ds4Rumble *r, const PoorDS4GameRumbleRelay *routes, uint64_t now)
{
    if (!routes || r->slot < 0)
        return NULL;
    for (unsigned i = 0; i < POORDS4_MAX_SLOTS; ++i) {
        const PoorDS4GameRumbleRelay *route = &routes[i];
        if ((int)route->source_slot != r->slot || route->session != r->session || route->epoch != r->epoch)
            continue;
        if (route->failed)
            r->route_failed = 1;
        if (!route->enabled || route->failed || route->muted)
            continue;
        /* The relay sends again every 250 ms and the reader answers. When it
         * hangs, its own output ends within a second, and so does this. */
        if (!route->pending || route->sent != r->owed) {
            r->owed = route->pending ? route->sent : 0;
            r->owed_since = now;
        }
        if (now - r->owed_since > DS4_RUMBLE_HUNG_NS)
            continue;
        return route;
    }
    return NULL;
}

/* What the game wants of the served pad's motors, from its last request.
 * read: whether command and published could be read this time. */
static void
ds4_rumble_request(Ds4Rumble *r, const PoorDS4GameRumbleRelay *route, int read,
                   const PoorDS4GameOutputCommand *command, uint64_t published, uint64_t now)
{
    if (!route) {
        r->large = r->small = 0;
        r->pulse_until = 0;
        return;
    }
    if (!read) {
        if (now - r->read_at > DS4_RUMBLE_KEEP_NS)
            r->large = r->small = 0;
        return;
    }
    r->read_at = now;
    if (r->generation != route->generation) {
        r->generation = route->generation;
        r->large = r->small = 0;
        r->pulse_until = 0;
    }
    if (published && published != r->seen) {
        uint64_t unseen = published - r->seen, pulse_age = (uint64_t)command->pulse_age_ms * UINT64_C(1000000);
        PoorDS4Vibration want = {0};
        r->seen = published;
        /* The relay's own tests: of this route, after the last menu, not old. */
        int good = command->generation == route->generation && command->session == route->session &&
            command->epoch == route->epoch && command->created_at > route->resume_after &&
            (command->created_at >= now || now - command->created_at <= POORDS4_OUTPUT_TIMEOUT_NS);
        if (good)
            want = command->vibration;
        if (want.large_motor || want.small_motor) {
            r->pulse_until = 0;
        } else if (good && command->pulse_back && command->pulse_back < unseen &&
                   (command->pulse.large_motor || command->pulse.small_motor) &&
                   command->created_at - route->resume_after > pulse_age) {
            /* On and off again since the last look: the game's side keeps the
             * strength of such a pulse with the request that ended it. */
            want = command->pulse;
            r->pulse_until = now + DS4_RUMBLE_PULSE_NS;
        }
        if (!good)
            r->pulse_until = 0;
        if (want.large_motor || want.small_motor || !r->pulse_until) {
            r->large = want.large_motor;
            r->small = want.small_motor;
        }
    }
    if (r->pulse_until && now >= r->pulse_until) {
        r->large = r->small = 0;
        r->pulse_until = 0;
    }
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

/* On every turn of the session loop, now in nanoseconds. routes NULL: the
 * session is over. */
static void
ds4_rumble_feed(const PoorDS4GameRumbleRelay *routes, uint64_t now)
{
    Ds4Rumble *r = &g_ds4_rumble;
    uint8_t large, small;
    if (!r->on)
        return;
    ds4_rumble_listen(r, now / UINT64_C(1000000));
    const PoorDS4GameRumbleRelay *route = ds4_rumble_route(r, routes, now);
    PoorDS4GameOutputCommand command = {0};
    uint64_t published = 0;
    int read = route && wireless_ds4_game_rumble_request(route->game_pid, route->game_args,
                                                         route->slot, &command, &published) == 0;
    ds4_rumble_request(r, route, read, &command, published, now);
    large = r->large;
    small = r->small;
    ds4_bt_writer_feed(large, small);
    if ((large || small) && !r->moving)
        r->starts++;
    r->moving = large || small;
    if (large > r->top_large)
        r->top_large = large;
    if (small > r->top_small)
        r->top_small = small;
    if (!routes) {
        poords4_log("[PoorDS4] DS4 RUMBLE session vibrations=%u strongest=%u/%u route_failed=%d\n",
                    r->starts, r->top_large, r->top_small, r->route_failed);
        r->starts = 0;
        r->route_failed = 0;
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
