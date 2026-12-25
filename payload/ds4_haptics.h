/* SPDX-License-Identifier: GPL-3.0-or-later */
/* DualShock 4 rumble: from a game's haptic audio to two motor values.
 * Supervisor side, optional. The figures come from haptic_tap_game.h.
 *
 * A DualShock 4 has two motors with an unbalanced weight: a large one on the
 * left and a small one on the right. They have a speed and nothing else, so
 * neither the texture nor the pitch of a haptic effect can be played. What
 * can be kept is when something happens, how strong it is and on which side.
 *
 * CREDIT. The rule is Raid-evel's, with the constants they settled on at a
 * console (branch ds4-rumble-0.3.0): lows to the large motor and highs to the
 * small one, the gate, the curve, held hits, the starting push and one-sided
 * effects on that side's motor.
 *
 * Different here: the stronger side counts, not the mean of both, in which
 * opposite phases cancel. The peak of three entries counts, not of one: an
 * entry is shorter than half a slow wave, and the pad would get a new value
 * with every one. And the length of a block is not only measured but
 * also proved from outside before the game's side reads that much.
 *
 * No console calls in here; everything is checked on a computer. */
#ifndef POORDS4_DS4_HAPTICS_H
#define POORDS4_DS4_HAPTICS_H

#include "haptic_tap_game.h"

#define HAP_GATE        2949    /* 9 % of full scale: below it nothing moves */
#define HAP_START       45      /* the least value at which a motor turns */
#define HAP_ATTACK      151     /* of 256, each entry of 5.33 ms */
#define HAP_RELEASE     128
#define HAP_SLOW        247     /* falls in about 150 ms */
#define HAP_HOLD        12      /* entries: a hit lasts at least 64 ms */
#define HAP_KICK        150     /* and is raised to at least this */
#define HAP_HIT_LARGE   150     /* a hit for the large motor: from this strength, */
#define HAP_CALM_LARGE  120     /* after less than this */
#define HAP_HIT_SMALL   60
#define HAP_CALM_SMALL  20
#define HAP_WAVE        3       /* entries: half a wave of 31 Hz fits in */
#define HAP_OTHER_SIDE  1638    /* 5 % */
#define HAP_SIDE_LARGE  40      /* the least pair, for a light tap */
#define HAP_SIDE_SMALL  20
#define HAP_PUSH_MS     200u
#define HAP_REST_MS     100u
#define HAP_SILENT_MS   60u     /* and the length of a block: the game stopped */
#define HAP_WINDOW_MS   1000u   /* counts blocks for so long */
#define HAP_PROOFS      4u      /* good copies needed for a length */
#define HAP_ODD_MAX     8u      /* entries that were no audio before it is given up */
#define HAP_BAD_MAX     200u    /* copies that failed before it is given up */

typedef struct { int32_t smooth, slow, hold, left; } HapMotor;

typedef struct {
    uint32_t handle;            /* the game's port, 0: none yet */
    uint32_t blocks, head;      /* the last ones seen */
    uint64_t block_at;
    /* the length of a block */
    uint32_t frames;            /* what the game's side was told */
    uint64_t window_at;
    uint32_t window_blocks, measured, wanted;
    unsigned proofs, bad;
    int given_up;
    /* the motors */
    HapMotor large, small;
    uint16_t band[HAP_WAVE][2]; /* low, high */
    unsigned band_at;
    uint16_t side[HAP_HOLD][2];
    unsigned side_at;
    int both, values[2];
    uint64_t large_at, push_until;
    uint32_t strongest, recent; /* sample, since the session began and since the last log line */
} HapPort;

static uint32_t
hap_root(uint32_t value)
{
    uint32_t result = 0, bit = UINT32_C(1) << 30;
    for (; bit; bit >>= 2) {
        if (value >= result + bit) {
            value -= result + bit;
            result = (result >> 1) + bit;
        } else {
            result >>= 1;
        }
    }
    return result;
}

/* The strength setting. Above 100 % it is as if the game were louder, which
 * also lifts quiet effects above the gate. Below, every effect stays and its
 * motor value comes closer to the least one that turns the motor: in GTA VI
 * the full strength is too much, but the quiet effects are wanted. */
static uint32_t
hap_loud(uint32_t sample, unsigned percent)
{
    if (percent > 100u)
        sample = sample * percent / 100u;
    return sample > 32767u ? 32767u : sample;
}

static int
hap_soft(int value, unsigned percent)
{
    if (percent >= 100u || value <= HAP_START)
        return value;
    return HAP_START + (value - HAP_START) * (int)percent / 100;
}

/* A peak as a motor value: what is above the gate, to the power of 1.5 so
 * that hits stand out from a steady effect, above the motor's start. */
static int32_t
hap_level(uint32_t peak)
{
    if (peak <= HAP_GATE)
        return 0;
    uint64_t n = (uint64_t)(peak - HAP_GATE) * 65535u / (32767u - HAP_GATE);
    uint64_t y = n * hap_root((uint32_t)n * 65535u) / 65535u;
    return (int32_t)(HAP_START + y * (255u - HAP_START) / 65535u);
}

/* One entry for one motor: hold a new hit, then smooth. */
static int32_t
hap_motor(HapMotor *m, int32_t target, int32_t hit, int32_t calm)
{
    int was_calm = (m->slow >> 8) < calm;
    int32_t slow = m->slow * HAP_SLOW / 256;
    m->slow = target * 256 > slow ? target * 256 : slow;
    if (target >= hit && (target > m->hold || m->left <= 0) && (was_calm || m->left > 0)) {
        m->hold = target > HAP_KICK ? target : HAP_KICK;
        m->left = HAP_HOLD;
    }
    if (m->left > 0) {
        m->left--;
        if (m->hold > target)
            target = m->hold;
    } else {
        m->hold = 0;
    }
    int32_t step = target * 256 - m->smooth;
    m->smooth += step * (step > 0 ? HAP_ATTACK : HAP_RELEASE) / 256;
    if (!target && m->smooth < 256)
        m->smooth = 0;
    return (m->smooth + 128) / 256;
}

/* The pair that belongs to a strength in percent: the least one up to 25 %,
 * then in a straight line to 255/255 at 85 %. */
static void
hap_pair(uint32_t percent, int pair[2])
{
    int x = percent <= 25u ? 0 : percent >= 85u ? 60 : (int)percent - 25;
    pair[0] = HAP_SIDE_LARGE + x * (255 - HAP_SIDE_LARGE) / 60;
    pair[1] = HAP_SIDE_SMALL + x * (255 - HAP_SIDE_SMALL) / 60;
}

static void
hap_rest(HapPort *p)
{
    p->large = (HapMotor){0};
    p->small = (HapMotor){0};
    for (unsigned i = 0; i < HAP_HOLD; ++i)
        p->side[i][0] = p->side[i][1] = 0;
    for (unsigned i = 0; i < HAP_WAVE; ++i)
        p->band[i][0] = p->band[i][1] = 0;
    p->both = 0;
    p->values[0] = p->values[1] = 0;
}

/* One reading of a port. now in ms. The motor values are in p->values. */
static void
hap_convert(HapPort *p, const PoorDS4HapticPort *port, uint64_t now, unsigned percent)
{
    uint32_t head = port->head, fresh = head - p->head;
    int large = 0, small = 0, pair[2];
    if (now - p->block_at > HAP_SILENT_MS + p->frames / 48u) {
        p->head = head;
        hap_rest(p);
        return;
    }
    if (!fresh)
        return;                 /* as before */
    if (fresh > POORDS4_HAPTIC_RING - 2u)       /* the oldest may be written just now */
        fresh = POORDS4_HAPTIC_RING - 2u;
    for (uint32_t at = head - fresh; at != head; ++at) {
        const volatile PoorDS4HapticLevel *entry = &port->ring[at % POORDS4_HAPTIC_RING];
        uint32_t low[2] = {entry->low[0], entry->low[1]}, high[2] = {entry->high[0], entry->high[1]};
        for (unsigned i = 0; i < 2; ++i) {
            /* The two bands of one tone are a quarter turn apart. */
            uint32_t all = hap_root(low[i] * low[i] + high[i] * high[i]);
            all = all > 32767u ? 32767u : all;
            if (all > p->strongest)
                p->strongest = all;
            if (all > p->recent)
                p->recent = all;
            p->side[p->side_at][i] = (uint16_t)hap_loud(all, percent);
            low[i] = hap_loud(low[i], percent);
            high[i] = hap_loud(high[i], percent);
        }
        p->side_at = (p->side_at + 1u) % HAP_HOLD;
        p->band[p->band_at][0] = (uint16_t)(low[0] > low[1] ? low[0] : low[1]);
        p->band[p->band_at][1] = (uint16_t)(high[0] > high[1] ? high[0] : high[1]);
        p->band_at = (p->band_at + 1u) % HAP_WAVE;
        uint32_t deep = 0, light = 0;
        for (unsigned i = 0; i < HAP_WAVE; ++i) {
            if (p->band[i][0] > deep)
                deep = p->band[i][0];
            if (p->band[i][1] > light)
                light = p->band[i][1];
        }
        int l = hap_motor(&p->large, hap_level(deep), HAP_HIT_LARGE, HAP_CALM_LARGE);
        int s = hap_motor(&p->small, hap_level(light), HAP_HIT_SMALL, HAP_CALM_SMALL);
        if (l > large)
            large = l;
        if (s > small)
            small = s;
    }
    p->head = head;

    uint32_t left = 0, right = 0;
    for (unsigned i = 0; i < HAP_HOLD; ++i) {
        if (p->side[i][0] > left)
            left = p->side[i][0];
        if (p->side[i][1] > right)
            right = p->side[i][1];
    }
    uint32_t strength = (left > right ? left : right) * 100u / 32767u;
    hap_pair(strength, pair);
    int only = left > HAP_GATE && right * 4u <= left && right <= HAP_OTHER_SIDE ? 1 :
               right > HAP_GATE && left * 4u <= right && left <= HAP_OTHER_SIDE ? 2 : 0;
    /* What has been on both sides stays so until the motors rest: when a
     * shot dies away, one side falls first. */
    if (!large && !small)
        p->both = 0;
    else if (!only)
        p->both = 1;
    if (large) {
        /* From rest the large motor needs a push, or it comes late. */
        if (now - p->large_at >= HAP_REST_MS)
            p->push_until = now + HAP_PUSH_MS;
        p->large_at = now;
        if (now < p->push_until) {
            if (large < pair[0])
                large = pair[0];
            if (small < pair[1])
                small = pair[1];
        }
    }
    if (only && !p->both && (large || small)) {
        large = only == 1 ? pair[0] : 0;
        small = only == 2 ? pair[1] : 0;
    }
    p->values[0] = hap_soft(large, percent);
    p->values[1] = hap_soft(small, percent);
}

/* What the game's side may read of a block, 0 to 2048 frames. Called with
 * every reading, before hap_convert. When it returns a number, a copy of so
 * many frames of the last block is needed; give the result to hap_proof.
 *
 * Every block has at least 256 frames, so that much is read as soon as it is
 * proved. How many there really are follows from how often blocks come. */
static uint32_t
hap_length(HapPort *p, const PoorDS4HapticPort *port, uint64_t now)
{
    if (p->handle != port->port) {      /* new, or the session began again */
        *p = (HapPort){.handle = port->port, .blocks = port->blocks, .head = port->head,
                       .frames = port->frames, .wanted = POORDS4_HAPTIC_FRAMES,
                       .window_at = now, .window_blocks = port->blocks,
                       .block_at = now, .large_at = now - HAP_REST_MS};
        return 0;
    }
    if (port->odd > HAP_ODD_MAX || p->bad > HAP_BAD_MAX)
        p->given_up = 1;
    if (p->given_up) {
        p->frames = 0;
        return 0;
    }
    if (port->blocks == p->blocks) {
        if (now - p->block_at > HAP_SILENT_MS + p->frames / 48u) {      /* a pause is no measure */
            p->window_at = now;
            p->window_blocks = port->blocks;
            p->measured = 0;
        }
        return 0;
    }
    p->blocks = port->blocks;
    p->block_at = now;
    uint64_t time = now - p->window_at;
    uint32_t count = port->blocks - p->window_blocks;
    /* More sound than time has passed: the blocks are shorter. */
    if (p->frames > POORDS4_HAPTIC_FRAMES && count > 2u &&
        (uint64_t)(count - 2u) * p->frames > (time + 100u) * 53u) {
        p->frames = p->wanted = POORDS4_HAPTIC_FRAMES;
        p->measured = 0;
        p->proofs = 0;
        p->window_at = now;
        p->window_blocks = port->blocks;
        return 0;
    }
    if (time >= HAP_WINDOW_MS) {
        uint32_t frames = (uint32_t)(time * 48u / count);
        uint32_t near = (frames + POORDS4_HAPTIC_FRAMES / 2u) / POORDS4_HAPTIC_FRAMES * POORDS4_HAPTIC_FRAMES;
        uint32_t off = frames > near ? frames - near : near - frames;
        if (!near || near > POORDS4_HAPTIC_FRAMES_MAX || off * 25u > near)      /* 4 % */
            near = 0;
        if (near && near == p->measured && near != p->wanted) {     /* twice the same */
            p->wanted = near;
            p->proofs = 0;
        }
        p->measured = near;
        p->window_at = now;
        p->window_blocks = port->blocks;
    }
    return p->wanted != p->frames ? p->wanted : 0;
}

/* samples: the copy that hap_length asked for, NULL when it failed. */
static void
hap_proof(HapPort *p, const uint32_t *samples)
{
    uint32_t odd = 0;
    for (uint32_t i = 0; samples && i < p->wanted * 2u; ++i)
        (void)poords4_haptic_sample(samples[i], &odd);
    if (!samples || odd) {
        p->proofs = 0;
        p->bad++;
    } else if (++p->proofs >= HAP_PROOFS) {
        p->frames = p->wanted;
        p->proofs = 0;
        p->bad = 0;
    }
}
#endif
