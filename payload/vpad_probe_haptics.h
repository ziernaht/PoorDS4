/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Virtual pad test: a game's haptic audio, for a DS4 that plays as a DualSense.
 *
 * Input and ordinary vibration go through the virtual pad and need nothing in
 * the game. Haptic effects do not: a game plays them as sound on a port of the
 * pad, and some games, such as GTA VI, play silence when the console says that
 * nothing is connected to that port. A virtual pad has no such output.
 *
 * So this redirects the two audio functions of the DS4 rumble work
 * (haptic_tap_game.h) in the running game: one is only listened to, and the
 * other tells the game that its pad has haptics. The game's controller
 * functions are left alone, unlike with PoorDS4 itself. What is heard becomes
 * two motor values as in that work (ds4_haptics.h).
 *
 * Only these two functions are copied into the game, not the 60 KB that serve
 * its controller functions. The block has PoorDS4's own layout otherwise, so
 * PoorDS4's functions can remove it, and a PoorDS4 with the same haptics
 * recognizes it when this test was killed.
 *
 * Part of vpad_probe_main.c, which has the state P. */
#ifndef POORDS4_VPAD_PROBE_HAPTICS_H
#define POORDS4_VPAD_PROBE_HAPTICS_H

#include "ds4_haptics.h"

#define PROBE_GAME_FILE POORDS4_DATA_DIR "/vpad-probe-game.txt"
#define PROBE_HOOK_FRONT_MS UINT64_C(8000)  /* a game is in front for this long before it is touched */
#define PROBE_HOOK_RETRY_MS UINT64_C(5000)
#define PROBE_HOOK_TRIES 4u
#define PROBE_HAPTICS_MS UINT64_C(8)
#define PROBE_HAPTICS_LOG_MS UINT64_C(10000)
#define PROBE_STRENGTH 25u                  /* the default of ds4_rumble.h, felt right in GTA VI */

#define PROBE_KIND_SOUND 12u    /* sceAudioOut2PortSetAttributes */
#define PROBE_KIND_STATE 13u    /* sceAudioOut2PortGetState */
_Static_assert(POORDS4_GAME_BRIDGE_PAD_API_COUNT == PROBE_KIND_SOUND &&
               POORDS4_GAME_BRIDGE_API_COUNT == PROBE_KIND_STATE + 1u, "the kinds of the bridge have changed");

static struct {
    int on;                 /* wanted: the vibration part of the test runs */
    pid_t pid;              /* the game that has the hooks, 0: none */
    intptr_t args;
    pid_t tried_pid;        /* the last game that was tried, */
    unsigned tries;         /* how often, */
    uint64_t tried_ms;      /* and when */
    int over;               /* it cannot be done in that game */
    unsigned installs;

    uint64_t poll_ms, log_ms;
    int told, unreadable;
    HapPort port[POORDS4_HAPTIC_PORTS];
    uint8_t large, small;   /* what the DS4 should do now */
    uint8_t top[2];
    uint32_t blocks, logged_blocks, strongest;
} H;

/* The answers about the last installation come from the report that PoorDS4's
 * functions write. Only its errors are worth a place in the log. */
static void
probe_haptics_errors(int fd)
{
    static char text[16384];
    off_t end = lseek(fd, 0, SEEK_END);
    off_t from = end > (off_t)sizeof(text) - 1 ? end - ((off_t)sizeof(text) - 1) : 0;
    if (end <= 0 || lseek(fd, from, SEEK_SET) < 0) return;
    ssize_t length = read(fd, text, sizeof(text) - 1);
    if (length <= 0) return;
    text[length] = 0;
    unsigned lines = 0;
    for (char *line = strtok(text, "\n"); line && lines < 12u; line = strtok(NULL, "\n"))
        if (strstr(line, "error") || strstr(line, "haptic")) {
            poords4_log("[probe] game: %.200s\n", line);
            lines++;
        }
}

/* The way of wireless_ds4_game_bridge_run_passive, with its functions, but only
 * the two audio imports are redirected. Returns 1 when that worked, 0 to try
 * again later, -1 when it cannot be done in this game. */
static int
probe_haptics_install(pid_t target, int report, const char **stage)
{
    static const char *const names[POORDS4_GAME_BRIDGE_API_COUNT] = {
        "scePadReadState", "scePadReadStateExt", "scePadRead", "scePadReadExt", "scePadGetDataInternal",
        "scePadGetControllerInformation", "scePadGetExtControllerInformation", "scePadGetTriggerEffectState",
        "scePadSetVibration", "scePadSetVibrationMode", "scePadSetTriggerEffect",
        "scePadDeviceClassGetExtendedInformation", "sceAudioOut2PortSetAttributes", "sceAudioOut2PortGetState"};
    static GamePadBridgeTriggerArgs args;
    GameBridgeImportHook hooks[POORDS4_GAME_BRIDGE_MAX_IMPORT_HOOKS];
    intptr_t originals[POORDS4_GAME_BRIDGE_API_COUNT] = {0}, mapping = 0;
    uint32_t library = 0, count = 0, patched = 0;
    int result = -1;

    (void)poords4_game_process_watch_open(&g_game_process_watch, target);
    *stage = "symbols";
    if (get_lib(target, "libScePad", &library) != 0) return 0;
    for (unsigned kind = 0; kind < POORDS4_GAME_BRIDGE_PAD_API_COUNT; ++kind) {
        originals[kind] = resolve_sym(target, library, names[kind]);
        if (kind < 6u && originals[kind] <= 0) return -1;
    }
    *stage = "not-in-this-game";
    for (unsigned kind = PROBE_KIND_SOUND; kind <= PROBE_KIND_STATE; ++kind)
        originals[kind] = game_bridge_resolve_haptic(target, names[kind], report);
    if (originals[PROBE_KIND_SOUND] <= 0) return -1;

    /* Finds the imports, and undoes what an earlier PoorDS4 left. */
    *stage = "imports";
    memset(hooks, 0, sizeof(hooks));
    int stale = game_bridge_recover_stale_v1(target, kernel_dynlib_mapbase_addr(target, library), originals,
                                             hooks, &count, report);
    if (stale != 0) return stale > 0 || stale == -2 ? 0 : -1;
    memset(&args, 0, sizeof(args));
    for (uint32_t i = 0; i < count; ++i) {
        args.haptic.hooks += hooks[i].kind == PROBE_KIND_SOUND;
        args.haptic.state_hooks += hooks[i].kind == PROBE_KIND_STATE;
    }
    *stage = "not-in-this-game";
    if (!args.haptic.hooks) return -1;

    const uintptr_t code = (uintptr_t)game_audio2_set_attributes_stub, code_end = (uintptr_t)game_pad_bridge_stub_end;
    const uintptr_t state_code = (uintptr_t)game_audio2_get_state_stub;
    const size_t page = (size_t)POORDS4_TARGET_PAGE_SIZE;
    *stage = "layout";
    if (state_code <= code || state_code >= code_end) return -1;
    const size_t gateways = (code_end - code + 15u) & ~(size_t)15u;
    if (gateways + POORDS4_GAME_BRIDGE_API_COUNT * 16u > page || sizeof(args) > page) return -1;

    *stage = "memory";
    if (g_game_bridge_direct_pid != target) g_game_bridge_direct_cr3 = g_game_bridge_direct_dmap = 0;
    g_game_bridge_direct_pid = target;
    g_game_bridge_direct_args = 0;
    if (!poords4_kekcall_available() || poords4_remote_map(target, 2u * page, &mapping) != 0) return -1;
    const intptr_t args_at = mapping + (intptr_t)page;
    if (game_bridge_process_write(target, mapping, (const void *)code, code_end - code) != 0) goto unmap;
    for (unsigned kind = 0; kind < POORDS4_GAME_BRIDGE_API_COUNT; ++kind) {
        /* Nothing leads to the ones of the pad, but PoorDS4 looks at them. */
        const intptr_t at = mapping + (intptr_t)(gateways + kind * 16u);
        const intptr_t to = mapping + (intptr_t)(kind == PROBE_KIND_STATE ? state_code - code : 0);
        uint8_t gateway[16];
        if (game_bridge_make_gateway(gateway, at, args_at, to, 2) != 0 ||
            game_bridge_process_write(target, at, gateway, sizeof(gateway)) != 0) goto unmap;
    }
    if (poords4_remote_mprotect(target, mapping, page, PROT_READ | PROT_WRITE, PROT_READ | PROT_EXEC) != 0) goto unmap;

    /* All imports are listed, as PoorDS4 does. The ones of the pad stay as
     * they are, which its recovery and its removal both accept. */
    args.input.magic = POORDS4_GAME_BRIDGE_MAGIC;
    args.input.pad_size = POORDS4_GAME_BRIDGE_PAD_SIZE;
    args.input.reserved1 = POORDS4_GAME_BRIDGE_LAYOUT_V1;
    args.input.pad_handle = -1;
    args.input.remote_block = mapping;
    args.input.remote_block_size = (uint32_t)(2u * page);
    args.input.read_state_address = originals[0];
    args.input.read_state_ext_address = originals[1];
    args.input.read_address = originals[2];
    args.input.read_ext_address = originals[3];
    args.input.data_internal_address = originals[4];
    args.input.controller_info_address = originals[5];
    args.input.import_hook_count = count;
    for (uint32_t i = 0; i < count; ++i) {
        args.input.import_hook_slots[i] = hooks[i].slot;
        args.input.import_hook_originals[i] = hooks[i].original;
        args.input.import_hook_gateways[i] = mapping + (intptr_t)(gateways + hooks[i].kind * 16u);
        args.input.import_hook_protections[i] = hooks[i].protection;
        args.input.import_hook_kinds[i] = hooks[i].kind;
    }
    args.magic = POORDS4_TRIGGER_ARGS_MAGIC;
    args.haptic.magic = POORDS4_HAPTIC_MAGIC;
    args.haptic.fp_set_attributes = originals[PROBE_KIND_SOUND];
    args.haptic.fp_get_state = originals[PROBE_KIND_STATE];
    if (game_bridge_process_write(target, args_at, &args, sizeof(args)) != 0) goto unmap;

    *stage = "redirect";
    for (; patched < count; ++patched) {
        int64_t stages[9];
        intptr_t current = 0, gateway = args.input.import_hook_gateways[patched];
        if (hooks[patched].kind < PROBE_KIND_SOUND) continue;
        if (game_bridge_process_read(target, hooks[patched].slot, &current, sizeof(current)) != 0 ||
            current != hooks[patched].original) goto undo;
        if (poords4_remote_cow_write(target, hooks[patched].slot, &gateway, sizeof(gateway),
                                     (int)hooks[patched].protection, stages) != 0) {
            patched++;      /* it can have been written all the same */
            goto undo;
        }
    }
    g_game_bridge_direct_args = args_at;
    H.args = args_at;
    return 1;

undo:
    /* The block stays: a thread of the game may be in it. */
    while (patched-- > 0) {
        int64_t stages[9];
        intptr_t current = 0;
        if (hooks[patched].kind < PROBE_KIND_SOUND ||
            game_bridge_process_read(target, hooks[patched].slot, &current, sizeof(current)) != 0 ||
            current != args.input.import_hook_gateways[patched]) continue;
        if (poords4_remote_cow_write(target, hooks[patched].slot, &hooks[patched].original, sizeof(current),
                                     (int)hooks[patched].protection, stages) != 0)
            poords4_log("[probe] an import could not be put back, close the game\n");
    }
    return result;

unmap:
    (void)poords4_remote_unmap(target, mapping, 2u * page);
    return result;
}

/* The game has ended, or its hooks are gone. */
static void
probe_haptics_forget(void)
{
    (void)wireless_ds4_game_bridge_abandon();
    H.pid = 0;
    H.args = 0;
    H.told = H.unreadable = 0;
    H.large = H.small = 0;
    H.logged_blocks = 0;
    memset(H.port, 0, sizeof(H.port));
}

static void
probe_haptics_start(void)
{
    const char *stage = "";
    ScePadData neutral;
    uint64_t start = probe_ms();
    if (H.tried_pid != P.game_pid) {
        H.tried_pid = P.game_pid;
        H.tries = 0;
        H.over = 0;
    }
    H.tries++;
    /* This takes a moment, in which the virtual pad gets no input. */
    probe_neutral(&neutral, sceKernelGetProcessTime());
    probe_insert(&neutral);
    if (P.rumble_on) ds4_bt_writer_feed(0, 0);
    int report = open(PROBE_GAME_FILE, O_RDWR | O_CREAT | O_TRUNC, 0600);
    probe_credentials(0);       /* as PoorDS4 does it */
    wireless_ds4_haptic_enable(1);
    int result = probe_haptics_install(P.game_pid, report, &stage);
    probe_credentials(1);
    if (result != 1) {
        probe_haptics_forget();
        H.over = result < 0 || H.tries >= PROBE_HOOK_TRIES;
        if (report >= 0) probe_haptics_errors(report);
    } else {
        H.pid = P.game_pid;
        H.installs++;
        H.log_ms = probe_ms();
    }
    if (report >= 0) close(report);
    H.tried_ms = probe_ms();
    poords4_log("RESULT haptics=%s stage=%s try=%u ms=%llu\n",
                result == 1 ? "installed" : H.over ? "not-possible" : "later", result == 1 ? "done" : stage,
                H.tries, (unsigned long long)(probe_ms() - start));
    probe_resume_clock();
}

/* The audio functions go back to what they were. */
static void
probe_haptics_remove(void)
{
    if (!H.pid) return;
    probe_credentials(0);
    (void)wireless_ds4_haptic_connect(H.pid, H.args, 0);
    int gone = wireless_ds4_game_bridge_image_state(H.pid) > 0;
    int result = gone ? -2 : wireless_ds4_game_bridge_remove(H.pid, H.args);     /* -2: it does not run any more */
    probe_credentials(1);
    poords4_log("RESULT haptics_removed=%s\n", result == -2 ? "game-closed" : result == 0 ? "yes" : "no");
    probe_haptics_forget();
}

static void
probe_haptics_log(const PoorDS4HapticTap *tap, const char *when)
{
    poords4_log("[probe] haptics %s blocks=%u strongest=%u%% motors=%u/%u hooks=%u/%u asked=%u said=0x%x/%u/%d "
                "result=0x%x changed=%u\n", when, H.blocks - H.logged_blocks, H.strongest * 100u / 32767u,
                H.top[0], H.top[1], tap->hooks, tap->state_hooks, tap->asked, tap->said[0] & 0xffffu,
                (tap->said[0] >> 16) & 0xffu, (int)(int16_t)tap->said[1], (unsigned)tap->said_result, tap->changed);
    H.logged_blocks = H.blocks;
    H.strongest = 0;
    H.top[0] = H.top[1] = 0;
}

/* Every tick: installs the hooks when a game has been in front for a while,
 * and turns what the game plays into two motor values. As ds4_rumble_haptics. */
static void
probe_haptics_poll(uint64_t now)
{
    static PoorDS4HapticTap tap;
    static uint32_t samples[POORDS4_HAPTIC_FRAMES_MAX * 2u];
    unsigned value[2] = {0, 0};
    if (H.pid && (wireless_ds4_game_bridge_image_state(H.pid) > 0 ||
                  (P.game_pid > 0 && P.game_pid != H.pid))) {
        poords4_log("[probe] haptics: the game has ended\n");
        probe_haptics_forget();
    }
    if (!H.on) return;
    if (!H.pid) {
        if (P.game_pid > 0 && P.game_front && now - P.front_ms >= PROBE_HOOK_FRONT_MS &&
            (P.game_pid != H.tried_pid || (!H.over && now - H.tried_ms >= PROBE_HOOK_RETRY_MS)))
            probe_haptics_start();
        return;
    }
    if (now - H.poll_ms < PROBE_HAPTICS_MS) return;
    H.poll_ms = now;
    if (wireless_ds4_haptic_read(H.pid, H.args, &tap) != 0) {
        H.large = H.small = 0;
        if (!H.unreadable++) poords4_log("[probe] haptics: the game cannot be read\n");
        return;
    }
    if (!H.told) H.told = wireless_ds4_haptic_connect(H.pid, H.args, 1) == 0;
    H.blocks = 0;
    for (unsigned i = 0; i < POORDS4_HAPTIC_PORTS; ++i) {
        HapPort *p = &H.port[i];
        const PoorDS4HapticPort *port = &tap.port[i];
        if (!port->port) continue;
        H.blocks += port->blocks;
        int given_up = p->handle == port->port && p->given_up;
        uint32_t need = hap_length(p, port, now);
        if (need)
            hap_proof(p, wireless_ds4_haptic_copy(H.pid, H.args, port->block, samples,
                                                  need * 2u * sizeof(samples[0])) == 0 ? samples : NULL);
        if (p->frames != port->frames && wireless_ds4_haptic_frames(H.pid, H.args, i, p->frames) == 0)
            poords4_log("[probe] haptics port=0x%x frames=%u blocks=%u\n", port->port, p->frames, port->blocks);
        if (p->given_up && !given_up)
            poords4_log("[probe] haptics port=0x%x given up: odd=%u unreadable=%u\n", port->port, port->odd, p->bad);
        hap_convert(p, port, now, PROBE_STRENGTH);
        if (p->recent > H.strongest) H.strongest = p->recent;
        p->recent = 0;
        for (unsigned motor = 0; motor < 2u; ++motor)
            if ((unsigned)p->values[motor] > value[motor]) value[motor] = (unsigned)p->values[motor];
    }
    for (unsigned motor = 0; motor < 2u; ++motor)
        if (value[motor] > H.top[motor]) H.top[motor] = (uint8_t)value[motor];
    H.large = (uint8_t)value[0];
    H.small = (uint8_t)value[1];
    if (now - H.log_ms >= PROBE_HAPTICS_LOG_MS) {
        H.log_ms = now;
        probe_haptics_log(&tap, "10s");
    }
}
#endif
