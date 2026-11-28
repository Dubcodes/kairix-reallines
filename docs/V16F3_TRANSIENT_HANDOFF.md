# V1.6F3 — Transient rich-state handoff and experimental presentation smoothing

**Baseline:** `bce6a7d` (V1.6F2). Working milestone tag is `checkpoint/v16e-major-stutter-eliminated-20261120` (850fc18).

## A/B evidence
- The GFX recording contains three consecutive green-only frames, ~19.32–19.36 seconds, while the surrounding white graphics are visible. The rolling export shows two consecutive `tracking_valid=false`, `interpolation_status=INVALID` publications in the same period.
- In `tracking_consumer.py`, any rich mmap error was immediately promoted to invalid camera/tracking and a pose-history reset. `render.js` clears the canvas and intentionally does not draw projected items with an invalid camera. Therefore the dropout occurs across GFX and Engineering rather than only OBS.
- Dedicated owner continues ~200 Hz, so its *rich* 50-Hz mmap reader can fail while native 200-Hz shared memory remains valid. The exact source of each transient reader error was not recorded in the old build; this patch records it.
- A separate incident showed the rich mmap path missing even while owner generation advanced. This requires operational follow-up; a bounded hold must **not** conceal a sustained missing file or owner restart.

## Deferred P1 — shared-memory path loss
`TrackingWriter` can continue publishing through an already-open mapping after its filesystem path disappears, while a new web reader can no longer open that path. V1.6F3 can mask at most 75 ms of a transient rich-reader interruption when independent native identity remains valid; it does not repair, recreate or continuously verify the rich mmap path. Writer path verification and recovery belong in V1.6F4.

## Change
- Classify torn/checksum-racing read errors and retry up to three immediate reads before treating the rich snapshot as unavailable.
- If rich still fails, a 75 ms maximum visual hold of the last already-validated pose is permitted **only** when the *independent native 200-Hz pose* validates with the same producer/model/reference generations **embedded in that exact rich snapshot**, is less than 30 ms old, and the web configuration token has not changed. The held sample is identified as `handoff=HELD_NATIVE_CONFIRMED`; no new mapping, encoder observation or reference is invented. No unlimited fallback. No hold for configuration mismatches, owner restart, model/reference changes or genuinely invalid native pose.
- If evidence fails or grace expires, original fail-closed invalidation and pose-history reset remain. Rich good frames restore normal state.
- Record `dedicated_handoff_error`, `dedicated_handoff_recovered`, and `dedicated_handoff_invalidated` events plus rolling `handoff` status for exact event timestamps and causes.
- Optional graphical EMA smoothing presets (off/light/medium/strong) in Engineering, **off by default**. Applied only in GFX and Camera+Graphics Preview browser presentation, not in calibration math, shared memory, tracking validity or native HDMI. The average movement latency increases when enabled. Reference/model changes and genuine invalidation reset smoothing immediately.

## Validation
1. Run all targeted Python and JS tests on Windows and Pi. Restart web only; confirm both services and references; test `off` first.
2. Move Pan slowly, record 60–120 seconds with OBS and use **Recent 10 min (video)** from Engineering immediately afterward.
3. Inspect rolling `handoff` fields; any `INVALIDATED` event means a genuine source error or expired hold. Record both video and errors.
4. Compare Off/Light/Medium/Strong using the same motion and graphics. Evaluate perceived smoothness **and added latency**. Never confuse EMA smoothness with improved physical angular resolution.
5. Test owner restart and serial disconnect: graphics must fail closed and require re-referencing; no graceful hold across changed native producer or references.

## Scope boundaries
No changes to Pico firmware, encoder mapping, live world solver, systemd units, native 200-Hz authoritative pose calculation, or 50-Hz target frame rate. Owner rich-state payload adds three identity integers; both services must restart and require fresh physical references. No promise of frame-accurate genlock/1080i50 validation. Do not operate unvalidated experimental smoothing on-air.
