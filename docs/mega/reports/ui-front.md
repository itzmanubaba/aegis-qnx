# ui-front report

Branch `mega/ui-front` (from `mega-cook` 99b41b9). Owned files only: `host_sim/static/index.html`,
`host_sim/static/css/**`, `host_sim/static/js/**` (not `js/scene3d/**`), `host_sim/tests/test_ui_*.py`,
`docs/mega/requests/ui-front.md`, this file, and `codelab/evidence/ui-front/**`.

## What was built

The v1 single-file page is replaced by a v2 mission-control HUD written to contract §5.13. It is plain ES modules
with no build step and no third-party code. Size: index.html 334 lines, app.css 424, JS about 2,600 lines in 14
modules.

- **Header**
  - State pill with glyph, text and raw code for all 13 §4.7 states plus UNKNOWN and NOLINK. It is an
    `aria-live=assertive` region.
  - Reason-bit chips.
  - Role badge (pid shown only for PRIMARY), epoch chip and redundancy chip (N+1 / SINGLE / NONE).
  - N+1 failover phase strip: Primary → Promoted → Shadow (with a timer) → Standby → Handback.
  - Link chip: state, backoff countdown and the plant reply ratio from `telem.link`. HONESTY3-01 is visible here.
  - Sim and UTC clocks, run/boot chip, alarm/sound/theme/help buttons.
  - E-STOP is latch-only, never disabled, and sends 2 retries with a 1.5 s deadline each. RESET is a separate
    press-and-hold of 1.5 s; ENABLE is a separate button that is active only while the target reports
    `reset_armed`. This is the L-10 two-step re-arm in the UI.
  - The page title and favicon follow the state.
- **Label bar** (§1.6 strings, DEMO3-04)
  - Target label: "LINUX MOCK TARGET — NOT QNX", with a page-wide watermark when the target is the mock.
  - Policy label: neural, or SCRIPTED when `brain.scripted`.
  - SIMULATED patient/physics/sensors chip.
  - `INJECTED: <fault>` chip from `faults_active`, REPLAY label, E-STOP banner.
  - The disclaimer is in the footer.
- **Left column**
  - Scenario/model/seed selector with Load and Reset (confirm dialog, Shift+R).
  - Fault panel generated from `/api/config.faults`. It is grouped by §1.5 category (neural policy · GPU 0,
    world & people, sensors & network, QNX target). Each fault has a typed parameter editor
    (float/int/bool/enum/vec3) with client-side range checks, an "active" marker driven by telemetry, and a
    countdown.
  - QNX target card: CPU storm, kill -9 primary (confirm), respawn, handback, reset counters (confirm; the
    counters before the reset are saved in the action log), MARK.
- **Centre column**
  - World view: mounts render-3d's `mountScene3D` and feeds it pose/telem/event frames. Camera buttons come from
    `manifest.cameras`; there are overlay toggles, split and quality. If the module is missing or throws
    `Scene3DUnavailable`, a 2D side view (x–z) is drawn from the streamed body poses only, labelled
    "3D unavailable · 2D side view from streamed poses". There is a native-render PiP when
    `features.native_render`.
  - Charts: one small multiple per joint. They show AI request (dashed) against torque applied by the shield
    (solid), the ±τmax band, and the clamped-away area shaded only where the target's clamp bit is set. They also
    have event markers, a hover readout, off-scale chevrons, pause (P), 6/30/120 s windows and a τ/q̇ mode.
- **Right column**
  - N-joint margin meters (`role=meter`): distance to the nearest software limit plus the target's `h`, and the
    keep-out band.
  - Task-safety grid: probe force P/U against the limit, nurse/head separation, SSM speed scale, OOD score,
    policy age, stop category (SS1/SS2/STO vocabulary, L-10).
  - Policy latency histogram (√count, coloured by budget) with p50/p99/max/n/switch/active/standby pids.
  - QNX counter tiles with status age and a STALE tag: deadline misses, max jitter (L-15), failovers, lockstep
    `mismatch / checks`, rejects total with per-rule breakdown (L-01/L-11), clamps, watchdog trips, policy faults,
    E-STOPs, limit violations, reply ratio, drive fallback.
  - Tabs: Events (aegis.event.v1), QNX slog2, Audit, pidin (table refreshed every 2 s while visible; aegis rows and
    chaos_hog highlighted; `60s/59f` priority suffixes are explained), Alarms (latched until ACK, IEC 60601-1-8-style
    beep, muted by default), Actions, Black box (`/api/runs/<id>/blackbox` causality nodes, each with its evidence
    line), Moonshot (only when `features.moonshot`). The feed has a filter, a severity floor, JSONL export, and a
    "N new" pill when the reader has scrolled away.
- **Bottom**
  - 60 s swimlane timeline of STATE / ROLE / FAULTS / EVENTS with hover.
  - Record/replay bar: start/stop, run picker, speed, t0, Live.
- **Behaviour**
  - Stale overlay after 250 ms without telemetry. It distinguishes "waiting for the first frame", "invalid frame"
    and "stalled". Live widgets dim and the state pill becomes NO LINK.
  - A silent open socket is recycled after 2 s. Reconnect uses exponential backoff from 250 ms to 8 s.
  - A new `boot_id` or a sim-time rewind resets the session: history cleared and a divider in the feeds.
  - Null or non-finite values render as "—", never NaN.
  - Keyboard: Space = E-STOP everywhere, including inputs and dialogs; keyup is swallowed so a focused button does
    not also fire. Also Shift+R, 1..9 cameras, X/S/G/Z, P pause, A ack, T theme, ? help.
  - Three themes: dark, high-contrast and projector, plus `prefers-contrast` and `prefers-reduced-motion`.
  - Layout is viewport-locked at desktop sizes, with breakpoints at 1500/1250/980 px. Below 980 px it becomes a
    single scrolling column with E-STOP first.
- **Security** (WEB1-06 / L-08 client side)
  - No inline script, style or `on*`. No innerHTML/outerHTML/insertAdjacentHTML/eval anywhere in `js/`. All server
    text goes through `textContent`.
  - No external URLs.
  - The token is read from `<meta name="aegis-token">` and sent as `X-Aegis-Token` and as WS subprotocol
    `token.<hex>`, never in a URL. A missing token is shown as a toast and an alarm.
  - Every fetch has an AbortController deadline. Only E-STOP retries.

## Tests: exact commands and real results

`host_sim/tests/test_ui_fixture.py` is a **TEST DOUBLE** (contract §10.3). It is a FastAPI app that serves the real
`static/` tree and the §5.12 routes, and streams SYNTHETIC frames: sinusoids plus a scripted state cycle
NOMINAL → CBF_CLAMPED → HUMAN_SLOW → WATCHDOG → RECOVERY → FAILOVER/SHADOW. It records every POST and the WS
subprotocols. `host_sim/tests/test_ui_front.py` drives headless Chromium through Playwright (main venv, browsers
in `~/.cache/ms-playwright`).

1. Static checks only (no port):
   `host_sim/.venv/bin/python -m pytest -q host_sim/tests/test_ui_front.py::test_required_ids_present … ::test_static_data_actions_in_closed_list host_sim/tests/test_ui_fixture.py::test_fixture_frames_are_strict_json`
   → **8 passed in 0.44s**.
2. Full suite, with screenshots written by the test:
   `AEGIS_UI_EVIDENCE=$PWD/codelab/evidence/ui-front/20261215T132009Z_uifront_synthetic flock /tmp/aegis-net.lock host_sim/.venv/bin/python -m pytest -v -p no:cacheprovider host_sim/tests/test_ui_front.py host_sim/tests/test_ui_fixture.py -W ignore::DeprecationWarning`
   → **39 passed in 66.74s**. The tests:
   - `test_page_boots_without_errors_and_shows_labels`: mock label, watermark, SCRIPTED policy, WS subprotocols
     `["aegis.v2","token.<hex>"]`, and no page errors. The expected scene3d 404 is the only console error filtered.
   - `test_every_fault_button_posts_its_route`: all 23 §1.5 faults post to `/api/fault/<name>` (or the chaos/slay/
     estop overrides) with the token and the schema defaults as the body. The panel is generated from
     `/api/config`.
   - `test_fault_param_validation_blocks_bad_input`: an out-of-range value sends nothing and shows an inline error.
   - `test_control_actions_post_routes[13 actions]`: estop, scenario-select/reset, chaos, slay, respawn, handback,
     reset-counters, mark, record-start/stop, replay-start/stop. Each goes to its route with the expected body.
   - `test_confirm_cancel_sends_nothing`.
   - `test_space_is_estop_even_in_inputs_then_hold_reset_and_enable`: Space in a text field sends E-STOP and types
     nothing. A 0.4 s press is cancelled; a 1.7 s hold sends `{"step":"RESET"}`; ENABLE sends
     `{"step":"ENABLE"}`; the pill leaves ESTOP.
   - `test_stale_overlay_appears_and_clears`: the overlay appears within 1.5 s of the stream stalling and clears
     when it resumes.
   - `test_null_fields_render_dash_never_nan`: the body has no NaN/undefined/Infinity/[object Object]; margin
     values are "—" or "no data"; canvas aria-labels contain no NaN.
   - `test_no_page_scroll[1920-1080]`, `[1600-1000]`: scroll size ≤ viewport, and the scene is at least 40% wide
     and 30% tall.
   - `test_mobile_layout_scrolls_vertically_only` (390×844).
   - `test_boot_id_change_resets_session`: a silent socket is recycled, a new hello arrives with a new boot_id,
     and the session resets with a divider.
   - `test_3d_unavailable_falls_back_to_2d`.
   - `test_scene3d_handle_integration`: a fake module records the calls. Checks mount options;
     `setCamera/setOverlay/setSplit/setQuality`; key 1 selects the first manifest camera; `pushPose` and
     `pushTelem` frames are passed through; scene actions post nothing.
   - `test_pidin_and_feeds_render_as_text`.
   - `test_accessible_names_and_contrast`: every visible control has an accessible name, and every visible text
     node meets WCAG AA contrast (4.5:1, or 3:1 for large text) against its effective background.
   - `test_help_dialog_and_keyboard_shortcuts`.
   - `test_missing_token_is_reported`.
   - `test_save_screenshots`.
3. Screenshots in `codelab/evidence/ui-front/20261215T132009Z_uifront_synthetic/`: `hud_1920x1080.png`,
   `hud_1600x1000.png`, `hud_390x844.png`, and `manifest.json` with sha256 values, all written by the test.
   **They show SYNTHETIC fixture data and the 2D fallback.** They are not evidence of the AEGIS system.

4. **No-port suite** (`host_sim/tests/test_ui_noport.py`). Chromium runs over Playwright's pipe; HTTP is answered
   by `page.route` and `/ws` by `route_web_socket`. Nothing listens on the network, so no lock is needed. It was
   run on the **final** code:
   `AEGIS_UI_SCENE3D_STATIC=<git archive mega/render-3d@8cd389b host_sim/static> AEGIS_UI_RENDER_FIXTURE=<render-3d fixture.jsonl, sha256 d509a4d7…> AEGIS_UI_EVIDENCE=$PWD/codelab/evidence/ui-front/20261215T144510Z_uifront_render3d_synthetic host_sim/.venv/bin/python -m pytest -v -p no:cacheprovider host_sim/tests/test_ui_noport.py`
   → **4 passed in 24.01s**:
   - `test_layout_without_network[1920-1080]`, `[1600-1000]`, `[390-844]`: no horizontal overflow at any size; no
     vertical scroll on desktop; the link chip stays visible on mobile; 2D fallback; no page errors.
   - `test_real_scene3d_without_network`: **render-3d's real scene3d module (commit 8cd389b) mounted inside the
     HUD.** Scene status "3D · ANGLE (NVIDIA, Vulkan 1.3.280 (NVIDIA Tesla P100-PCIE-16GB …) · high", `#scene2d`
     hidden, no page errors, no scroll, after 12 s of render-3d's SYNTHETIC fixture frames (toy shield, scripted
     states; not a QNX run). The screenshot and a manifest generated by the test are in
     `codelab/evidence/ui-front/20261215T144510Z_uifront_render3d_synthetic/`.

Bugs found by these runs and fixed:
- The fixture's FastAPI handlers did not resolve string annotations when imported inside a function. The result
  was an HTTP 403 on `/ws` and every browser test timing out.
- At 1600 px the header overflowed (scrollWidth 1847).
- At 390 px the page grew to 1194 px wide because the long SIMULATED label chip did not wrap.
- The "NaN" check tripped on the fault title "Policy NaN output". This was a test bug.

## What does not work yet / not verified

- **The lock-bound suite has not been rerun on the final code.** Three changes came after the 39-pass run:
  - a mobile CSS change that keeps the link chip visible;
  - the fixture's opt-in integration mode (the scene3d route became a path route);
  - `test_real_scene3d_integration`.
  The mobile CSS and the real render-3d mount were verified on the final code by the no-port suite (item 4). The
  rerun of `test_ui_front.py` and the TCP variant of the integration test waited about 85 minutes on
  `/tmp/aegis-net.lock` and never ran; I then stopped both of my queued jobs. The lock was held for that whole time by another stream's orphaned
  `python -m pytest demo/tests -q` (pid 665439: ppid 1, sleeping, 0 s CPU), started under `flock … timeout 2400`.
  I did not kill a process I did not start. Rerun with:
  `flock /tmp/aegis-net.lock host_sim/.venv/bin/python -m pytest -q host_sim/tests/test_ui_front.py host_sim/tests/test_ui_fixture.py`
- **Not run against the real ui-back or the real QNX/mock target.** ui-back's v2 server is not on this branch; the
  current `dashboard_server.py` has neither `/static` nor the v2 routes. Every browser result above is against
  the TEST DOUBLE only. The real server must be served with the token injected, with the response shapes from
  the requests file.
- **render-3d** was mounted with its own synthetic fixture only, not with live frames from a dashboard. The
  overlays, cameras and quality calls on the real module were not asserted; they were asserted only against the
  fake module.
- **axe-core was not run.** It is MPL-2.0, which is outside the allowed licence list, and it is not vendored. The
  own-code checks above (names, contrast, live region) replace it, and the conflict is filed for the integrator.
- **Not displayed** because no such fields exist in the contract frames:
  - intervention fraction and tracking RMSE (AI3-06);
  - per-joint mapping of clamp glow in the 2D fallback (body → joint is not in the stream, so a clamp lights
    the whole protected arm and names the joints in text).
- **Format assumptions** are listed in `docs/mega/requests/ui-front.md` and need ui-back to confirm them:
  - pidin, slog and audit shapes;
  - scenario/model lists in `/api/config`. The defaults shown until then are hard-coded in the UI.
- **Existing v1 test breakage.** `host_sim/tests/test_feature_map.py` (owned by harden) greps index.html for v1
  `btn*` ids, so it is expected to fail on this branch. This is filed for harden.
- **Not checked.** Real-device mobile and touch hold-to-reset (only Chromium mouse events were tested), screen
  reader output (only the ARIA attributes were checked), and Firefox/Safari.
