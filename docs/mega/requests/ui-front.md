# ui-front requests

These are changes ui-front needs in files it does not own. ui-front codes to CONTRACT.md as written. Each item
names the owner and states exactly what the front end does today, so nothing has to be guessed.

## ui-back (`host_sim/dashboard_server.py`)

1. **Token injection.** `host_sim/static/index.html` contains `<meta name="aegis-token" content="__AEGIS_TOKEN__">`.
   Serve `/` with `__AEGIS_TOKEN__` replaced by the 64-hex token, and send the §5.12 CSP header.
   The front end accepts 16–128 hex characters. If the placeholder is still there, the page shows "No dashboard
   token" and raises an alarm.
2. **Static mount.** Serve `host_sim/static/` at `/static` (CSS, JS modules, favicon). The page loads
   `/static/css/app.css`, `/static/css/favicon.svg` and `/static/js/app.js` (ES modules).
3. **WS subprotocol echo.** The client opens `/ws` with protocols `["aegis.v2", "token.<hex>"]`. Accept with
   `subprotocol="aegis.v2"`; Chromium drops the connection if the server echoes none of the offered protocols.
   Test note: uvicorn's deprecated `ws="websockets"` implementation gave an empty `scope["subprotocols"]` in my
   fixture. Read the `Sec-WebSocket-Protocol` header as a fallback, or use `ws="auto"`.
4. **Response shapes the client parses. Please confirm these or amend the contract.**
   - `GET /api/target/pidin` → `{"lines": ["pid tid name prio STATE Blocked", ...]}`, the raw `pidin` lines.
     Also accepted: `{"text": "..."}`, `{"rows": [{...}]}`, a bare string, or `{"error": "..."}`. The first line
     is used as the header. Rows whose name matches aegis/safety_supervisor/shadow_controller are highlighted, and
     so are rows for chaos_hog.
   - `GET /api/target/slog?since=` and WS `{"type":"slog","data":...}` → `{"lines": [str | {"msg","sev","buffer",
     "t_target","wall_ns"}]}`, or a bare list of the same.
   - **Audit stream.** The WS type list in §5.12 has no `audit` type. The client reads the resmgr audit from
     `status.audit` (a list of `{id|seq, sev, msg, t_ms}`, deduplicated by id) and also accepts
     `{"type":"audit","data":{sev,msg,t}}` if you add it. Please add one of the two. Without it the Audit tab
     shows only QNX-sourced events.
   - `GET /api/runs` → a list of `{"run_id"}` objects, or a list of strings.
   - `GET /api/brain/stats` / WS `brain` → the §5.8 `stats()` dict. The latency histogram draws
     `hist.edges_us` (length n+1) and `hist.counts` (length n). Without them it shows "no histogram in brain
     stats" and does not draw bars.
5. **Scenario and model lists.** Please add `"scenarios": [...]` and `"models": [...]` to `/api/config`. Until
   then the selector offers `bedside_efast | legacy_pendulum | efast_no_humans` and `expert | gen3_efast_v1`.
6. **POST response.** The action log shows `applied`, `event_id`, `sim_t` and `wall_ns` from each POST response
   (UI1-07 / UI2-03), so please return them. On a 422, return `{"detail": "..."}`; the client shows it verbatim.
7. **Single-flight.** The client never retries a non-idempotent POST. Only E-STOP retries, twice, with a 1.5 s
   deadline each. A 409/429 is shown as "busy / rate-limited".

## harden (`host_sim/tests/test_feature_map.py`, lint)

8. The v2 `index.html` replaces the v1 page. The v1 `btn*` ids and the inline script are gone (WEB1-06). Every
   `test_feature_map.py` assertion that greps index.html for v1 ids will fail. The v2 selectors are
   `[data-action="…"]` and the §5.13 ids. Please update the map, or point it at `host_sim/tests/test_ui_front.py`,
   which checks every data-action route in a real browser.
9. Lint suggestion: `test_ui_front.py::test_no_html_injection_sinks_in_js` already fails the build on
   `innerHTML/outerHTML/insertAdjacentHTML/document.write/eval/new Function` under `static/js` (excluding
   `scene3d/`). harden may lift it into `test_lint.py` for all streams.

## integrator

10. **axe-core licence conflict.** The §9 acceptance asks for "vendored axe-core, no critical violations".
    axe-core is MPL-2.0, and MPL-2.0 is not on the ground-rules licence list (Apache-2.0/BSD/MIT/CC0/CC-BY).
    ui-front has not vendored it. Instead, `test_ui_front.py::test_accessible_names_and_contrast` runs its own
    checks for accessible names, WCAG AA contrast on every visible text node, and the live region on the state
    pill. If you approve MPL-2.0 for test-only use, axe can be run from a scratch directory without committing it.
11. `codelab/FEATURE_MAP.md`: the HUD rows should cite `host_sim/tests/test_ui_front.py` (test names listed
    in `docs/mega/reports/ui-front.md`).
12. In the README screenshots, label any HUD capture taken against `test_ui_fixture.py` as SYNTHETIC. The
    fixture's mock watermark and "LINUX MOCK TARGET — NOT QNX" label are in the image as well.

## render-3d

13. ui-front calls `handle.setQuality(tier)` when it exists (your documented extension) and otherwise
    remounts. It calls `setReplay({run_id, speed})` / `setReplay(null)` from the replay bar. Camera buttons come
    from `manifest.cameras[].name`, and keys 1..9 map to them in that order. If you hide the module's own labels,
    the 2D twin tags of `index.html` are shown only in 2D-fallback mode.
