# Changelog

## Unreleased

- Experimental, off by default: write the game's two-motor vibration to the
  DS4 over the console's Bluetooth link. Enabled by an empty
  `/data/poords4/ds4-rumble`. See [usage](docs/USAGE.md#experimental-bluetooth-rumble)
  for the risks. The first console test (13.60) failed: no vibration, and no
  controller connected until a restart. Since then pending reads are no longer
  cancelled, only known Bluetooth chips are used, and rumble turns itself off
  when the pad stops answering during the start-up test. In the second test the
  DS4 went on working but was not found, because it sent the longer report it
  uses while its microphone is on. That report is recognized now. In the third
  test the start-up test was written and both controllers went on working, but
  the DS4 did not vibrate. The writer now asks the pad for its control channel
  instead of assuming one. In the fourth test the DS4 vibrated, in the start-up
  test and in a game. Its input ended when a USB headset was plugged in, the game
  kept the last input for 17 seconds, and the DS4 did not connect again after a
  DualSense had been used. Since then the game gets a pad with nothing pressed
  when the DS4 falls silent, a DualSense is no longer taken for the DS4, and the
  light bar is left alone. In the fifth test the DS4 went on working with a
  headset and connected again after a DualSense, but it did not vibrate any more
  after that: the commands went to a channel that follows the console's count of
  connections, not the pad's. Now the channel that the pad has confirmed is kept,
  its answers are also seen while its microphone is on, and the microphone's
  setting is read before a command. In the sixth test the DS4 vibrated in GTA VI
  while its microphone was on. Later it also vibrated again after a DualSense had
  been used.
- Experimental, off by default: turn a game's DualSense haptic audio into the
  DS4's two motor speeds. Enabled by `/data/poords4/ds4-haptics` in addition to
  the file above. See [usage](docs/USAGE.md#experimental-haptics). In the first
  console test GTA VI on 13.60 played blocks on its haptic port, but nothing was
  felt. The game asks the console whether the pad has haptics and plays silence
  when it has none, as hadobedo read from its code (notes of FruityMusic). Now it
  is told that it has, as long as the DS4 is its only pad. In the second console
  test the console's own answer was indeed "no controller", GTA VI played audio
  up to full strength, and its effects were felt on the DS4. The log shows how
  strong the audio is while a game runs.
- Haptics in proportion. In the third console test every strength was too much
  in GTA VI, and `25` was not felt to be weaker than `100`. In the fourth test
  the settings were certain to have arrived, `0` was silent, but there was still
  no difference between `25` and `5`, and driving a car was too strong. The log
  shows why: at the wheel an effect is above the threshold for about 70 % of the
  time, and even a slow motor is easy to feel. Now a lasting effect fades to
  about a third and a hit does not, what is too weak for the motors is left out,
  and a motor gets only a small push at its start. In a model of that drive the
  motors run for 50 % of the time at `25` and 23 % at `5`, instead of 75 %, and
  at `25` a hit is 2.5 to 7 times as fast as the road.
- A motor test: the word `test` in the haptics file plays nine values with each
  motor, for the player to count. In the fifth haptics test all of them were
  felt, down to the least, 25, while no effect had been given less than 45. So
  effects start at 25 now, and the test at 5. The small motor was felt to be
  weaker, so highs are not reduced any more. The pad's own motion sensor was
  tried as well, but what it told did not grow with the value and differed from
  run to run, so it is not used.
- The number in the haptics file goes from 0 to 100 now, and 25 is used when
  there is none. Before, a number below 10 at startup counted as 100. The game's
  ordinary vibration follows it too; before, it always came at full strength. It
  can be changed at any time. The console's screen shows the number that counts,
  and during a game it is felt once. A file with nearly the same name is found as
  well, and the newest counts.
- In the sixth haptics test `25` had all of GTA VI's effects and felt better than
  before, so it stays the default. `5` was much softer and left some effects out,
  as intended. In the motor test all values from 5 on were felt with both motors.

## v0.3.0

Changes since [v0.2.0](https://github.com/ItsBlurf/PoorDS4/releases/tag/v0.2.0).

- Give Risk of Rain 2 (`PPSA06516`) 10 seconds after detection before
  controller setup. This addresses an intermittent startup problem.
  The wait remains interruptible during game changes or shutdown.
- Guard held input on menu return when controller reports were missing
  or reserved for the system. Each player resumes independently.
- Report normal shutdown if stopped while waiting for the first DS4.
- Reduce repeated discovery logs while preserving detection speed and
  optional detailed logging.

- Adapt carnagexix's NBA 2K27 workaround for `PPSA35889` in both controller
  information calls. Retain RC10 behavior elsewhere and for unknown native
  connection types on otherwise valid responses.
- Record the selected connection policy once in the installation report.
  Add regression checks for both players, native input and error responses.
- Expand the bug form with menu timing, return behavior and runtime details.
  See [attribution](NOTICE.md) and [release notes](RELEASE_NOTES.md).

### Controller selection and recovery

- Prefer a standard gamepad over a disconnected special port opened first
  by the same profile. Keep one recipient per physical input stream.
- Preserve assignments when players join out of order. Withhold input
  while the primary assignment is uncertain. Clear stale secondary input.
- Recover a same-profile DS4 when a disconnected DualSense leaves its ID
  behind. An inactive accessory no longer blocks this case. Preserve
  native controllers and the guard against ambiguous controller ownership.
- Count fresh DS4 reports for the reset shortcut, require release before
  repeating, and show a confirmation after a successful in-game refresh.

### Menus and game compatibility

- Check app focus and Control Center separately. Send neutral input while
  blocked and suppress controls held across menu exit or reader recovery.
- Use consistent stick, touch and trigger handling across players.
- Recognize eligible nested games after a launcher exits and check the
  selected process again before attaching. Accept controller imports in
  verified segments of applications linked above zero.
- Credit [leolobato](https://github.com/ItsBlurf/PoorDS4/pull/60) and
  [jazscale](https://github.com/ItsBlurf/PoorDS4/pull/50) for the original
  application compatibility work and tests.

### Diagnostics and feedback

- Preserve the original title ID in installation and session reports.
  Include controller port type and distinguish module discovery failures.
- Reject stale status data and warn about incomplete shutdown. Rotate
  session summaries and distinguish reader counters from game counters.
- Earlier candidates added forwarding and diagnostics for ordinary
  vibration commands. Physical DS4 rumble remains unresolved.

## v0.2.0 — 21 October 2026

- Bind newly opened game clients to their independently observed DS4 user before
  the game's first controller-information check, including multiplayer joins.
- Preserve native controller identity when handles or player indexes change;
  reject duplicate clients that would copy one physical feed to another player.
- Locate the controller table from Sony's handle lookup and retain recovery
  routing for higher client indexes.

### Fixed

- Recognize longer controller-handle lookup loops, preventing an unrelated
  synchronization record from being mistaken for the controller table and
  leaving Isaac without input despite the active notification.
- Discover callable pad imports in ordinary relocation tables as well as PLT tables.
- Preserve complete import/NID identity and padded SDK symbol boundaries.
- Keep source ownership and native controller attribution separate across users and client indexes.
- Recover reader/application changes with current process and source state.
- Keep input and controller metadata on the same connection generation.
- Validate source snapshots across non-atomic transport copies.
- Observe new DS4 devices for already signed-in users and clean up owned handles correctly.
- Allow newly opened discovery handles to acquire device metadata across bounded
  reader iterations; release pending probes on shutdown and reject uncertain cleanup.
- Preserve installed game controller identities while refreshing the source reader.
- Cache compatible trigger requests using live queued input rather than an unused receiver flag.
- Retain the real DS4 packet on empty queued reads, preventing false device-loss updates in LEGO Party and similar consumers.
- Preserve native read-argument errors and route recovery-shortcut counters by validated logical controller slot.

### Changed

- Preserve the first failed installation report and allow optional per-controller
  log summaries without restarting the bridge.
- Restore the current controller implementation to the RC51 release line.
- Add self-contained compiled host checks and a clearer source/build guide.
- Keep normal controller, status and stop payloads separate.

### Validation

The regression suite passes on Windows and Linux. Earlier builds in this
release line confirmed Eden input and Isaac Repentance gameplay with a DS4
alone or a DS4 and DualSense on 11.60. Continuing a saved co-op run still
requires controllers for its existing players. Multiplayer with several DS4s, other firmware versions and
additional connection orders need more testing. The latest controller-table
correction passes captured-code controls on a PS5, and live Isaac reads receive
connected DS4 input. Gameplay in the affected tester setup still needs a retest.
DS4 vibration does not work in this build. The DS4 also lacks the DualSense's
haptic actuators and adaptive-trigger hardware, so those effects are not supported. Vibration
support is a low priority for now, but ideas, technical findings and pull
requests are welcome.
See [testing](docs/TESTING.md) and
[compatibility](docs/FIRMWARE_SUPPORT.md).

## Published versions

- [RC51](https://github.com/ItsBlurf/PoorDS4/releases/tag/v0.1.0-rc51)
- [RC44](https://github.com/ItsBlurf/PoorDS4/releases/tag/v0.1.0-rc44)
- [All releases](https://github.com/ItsBlurf/PoorDS4/releases)

Published release notes and Git history retain the earlier version history.
