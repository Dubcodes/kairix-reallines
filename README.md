# Kairix RealLines

Early development skeleton for a headless Raspberry Pi camera-tracking graphics system.

## v0.0.5-dev goals

- `/engineering` is the **Setup & System** navigation hub.
- `/calibration` provides the **Camera Calibration** movement, tripod-position and venue-alignment workflows.
- `/control` is the **Graphics Editor** for live world-coordinate lines, markers, text and PNG images.
- `/preview` is **Camera + Graphics Preview**; `/gfx` is camera-free **Graphics Output**.
- `/gfx` is a clean graphics-only output.
- Simulator drives pan and tilt through the canonical tracking pipeline; FOV and camera height remain persisted camera/profile settings.
- A bounded monotonic pose history supplies an independently delayed render camera for video/graphics synchronization.
- Configuration uses infrequent full-state WebSocket messages; compact pose messages stream at about 50 Hz.
- Scene, setup-profile, direction-calibration and world-calibration state persists under the data directory.
- Heavy debugging is enabled by default and a diagnostic ZIP can be downloaded from Engineering.

## First-time camera setup

1. Open **Setup & System** and select the Pan and Tilt tracking hardware.
2. Verify that both encoder counts change when the camera moves.
3. Set the current Pan and Tilt position reference.
4. Open **Camera Calibration** and calibrate movement, gear ratio and direction.
5. Set the camera position reference again after applying movement calibration.
6. Measure the lens position relative to the tripod Pan/Tilt pivot.
7. Configure the physical calibration target and its approximate venue position.
8. Aim at and mark all 9 calibration points.
9. Calculate venue calibration.
10. Open **Graphics Editor** and create the required graphics.
11. Check alignment in **Camera + Graphics Preview**.
12. Send **Graphics Output** to the vision mixer. Camera video is intentionally not included in this output.

## Quick development run

Requires Python 3.10+.

```bash
./run-dev.sh
```

Then open:

- http://PI-IP:8080/engineering
- http://PI-IP:8080/calibration
- http://PI-IP:8080/control
- http://PI-IP:8080/preview
- http://PI-IP:8080/gfx

For offline hotspot setup, rollback-safe venue Ethernet and the fastest field
calibration procedure, see [Field Demo Runbook](docs/FIELD_DEMO_RUNBOOK.md).


## Recommended Pi development install

For the build phase, keep the repository in your normal Pi user's home directory, then run:

```bash
sudo ./installer/install-dev.sh
```

This creates a `kairix-reallines-dev.service` that runs the repository directly with Uvicorn reload enabled, and adds a writable Samba share named `reallines-dev`. Editing the files over SMB therefore changes the same checkout the Pi is running.

For stable operation without Uvicorn filesystem reload monitoring, prepare the reversible systemd drop-in without interrupting the running service:

```bash
sudo ./installer/kairix-dev-operation-mode stable
```

After confirming a maintenance window, apply it with `sudo systemctl restart kairix-reallines-dev.service`. Return to edit-and-reload development mode with `sudo ./installer/kairix-dev-operation-mode reload`, followed by the same deliberate restart. Passing `--restart` performs that restart immediately; do so only when graphics output is not in use. Both modes retain the same checkout, data path and port. The stable service disables WebSocket per-message compression so pose delivery does not compete with the event loop for deflate work on the wired production LAN. This is reversible for an isolated comparison by changing `--ws-per-message-deflate false` to `true` in the service override and restarting during a maintenance window; do not run both variants simultaneously.

After the script runs, set the Samba password once:

```bash
sudo smbpasswd -a YOUR_PI_USERNAME
```

The eventual clean-build/release path is deliberately separate (`installer/install.sh`) and installs immutable releases under `/opt/kairix-reallines`.

## Pi install

On Raspberry Pi OS Lite:

```bash
sudo ./installer/install.sh
```

The installer creates a `kairix` system user, a Python venv, `/opt/kairix-reallines`, `/var/lib/kairix-reallines`, and a systemd service listening on port 8080.

## Coordinate model

- +X = world right
- +Y = world forward
- +Z = up
- Camera position is `camera.x`, `camera.y`, `camera.z`; legacy `camera.height` mirrors Z
- Setup profiles store an intersecting-axis V1 rig offset from tripod pivot to optical centre as local right/forward/up metres. At zero Pan/Tilt these align with world +X/+Y/+Z.
- Pan 0 looks along +Y
- Tilt 0 is level
- Positive pan turns toward +X/right; positive tilt turns upward
- World orientation is `tracking angle + world-calibration offset`

For every pose, the backend computes optical-centre position as `tripod pivot + pan rotation × tilt rotation × rig offset`. Positive Tilt rotates local forward toward world up, then positive Pan rotates world +Y toward +X. A zero rig offset exactly preserves the earlier fixed-camera position model. Pose history stores the resulting moving XYZ alongside Pan/Tilt so delayed rendering interpolates a physically matching position and orientation.

Planar items use a deterministic orientation convention: yaw rotates about world +Z, pitch rotates about the yawed local right axis, then roll rotates about the resulting plane normal. A zero-rotation plane is vertical; the Floor preset uses pitch -90° so every corner has the same world Z. The lightweight Canvas renderer projects the four corners and uses tessellated texture mapping without a 3D-engine dependency.

## Graphics Editor

The Graphics Editor keeps the live camera-projected view and adds an independent orthographic **Top Down** editor. Lines, text and labelled marker objects can be selected from either viewport or the Layers tree. Drag markers, text, or a line body to move them in X/Y without changing Z; selected lines also expose fixed-size endpoint handles that can be dragged independently.

In Top Down, the mouse wheel zooms and middle-button drag or Space + left drag pans. **Fit All** frames the scene and camera origin. The metric grid can be hidden, and drag snapping can be set to Off, 0.1 m, 0.5 m, or 1.0 m. These viewport preferences are local to the browser and do not change broadcast camera state.

When focus is outside an input, arrow keys nudge the selected object by 0.1 m, Shift + arrows by 1 m, and Alt + arrows by 0.01 m. Delete removes it; Escape cancels an active drag or otherwise clears selection. Numeric Properties remain available for exact values and commit on change, blur, or Enter.

### Groups and duplication

Groups provide one organisational level in the Layers tree. An object can belong to one group or remain under Ungrouped. Group visibility is a parent mask: hiding a group does not alter its children’s individual visibility, so individually hidden children stay hidden when the group is shown again. Selecting a group in Top Down shows its bounds and allows all children to be translated together while preserving their Z values.

Objects and groups can be duplicated from Properties or with Ctrl+D. Duplicates receive new IDs, retain group membership and other properties, and are offset by 0.5 m in X/Y. Group deletion can either keep children as ungrouped objects or remove the group and its contents.

### Named layouts and persistence

A named layout contains the complete graphics scene: background, groups, lines, text and markers. Layout controls support New, Save, Save As, Rename, Duplicate, Delete and live switching. The backend is authoritative for the active layout, so connected Control and GFX clients switch together.

Layouts are stored under the configured data directory in `layouts/<stable-id>.json`, with metadata and the active ID in `layouts/index.json`. Scene edits automatically persist to the active layout. Drag samples update memory and WebSocket clients without writing to disk; pointer-up performs one atomic layout save. The Control toolbar shows UNSAVED during transient/in-flight changes and SAVE ERROR if persistence fails.

On first launch after upgrading, an existing `scene.json` is imported into a Default Layout without deleting or modifying the legacy file. A clean installation instead receives a Home Run demo containing Finish, 50M, 100M and 200M lines and markers.

Text retains its legacy camera-facing billboard mode and can alternatively use a world-height-sized plane with Floor, Vertical, or custom rotation. PNG images preserve alpha, support billboard/world-plane modes, and use metre dimensions. Uploaded PNGs are stored under `data/assets` with generated IDs; layouts store only that ID. Deleting an item or layout deliberately does not delete its asset because other layouts may reuse it. Asset cleanup is future Engineering work.

Current group support is intentionally limited to a single grouping level and X/Y translation. Nested groups, arbitrary 3D meshes and undo/redo are not implemented.

## Tracking inputs and setup profiles

The renderer still consumes the stable `camera.pan`, `camera.tilt`, `camera.fov`, `camera.height` and `camera.valid` contract. Behind that contract, runtime `tracking.axes` records source, raw value, mapped value, health, validity, timestamp, age and sample-rate information independently for Pan, Tilt, Zoom and Focus.

Source selection is per axis. `simulator`, `disabled`, `quadrature_gpio`, and `linux_rotary` are functional; the legacy `imu` and `external` axis-source values remain recognised but unconfigured. Optional MPU-9250 assistance is a separate calibration service and is never a tracking source. Pan and Tilt are required for overall tracking validity. Zoom and Focus may be disabled. Each hardware axis has a dedicated worker; one source manager owns lifecycle, diagnostics, and retry after driver errors. Linux adapters remain import-safe on Windows.

Hardware/tracking setup profiles are separate from graphics layouts and persist under `data/profiles/<stable-id>.json`, with `data/profiles/index.json` holding metadata and the active ID. Profiles support create, select, rename, duplicate, delete and per-axis updates. A clean install starts with **Development Simulator**. Existing `engineering.json` source selections and direction calibration are imported once without deleting either legacy file.

For a quadrature axis, PPR means **A-channel cycles per encoder revolution**. The authoritative gearing field is `encoder_revs_per_camera_rev`:

```text
counts_per_camera_revolution = PPR × quadrature_multiplier × encoder_revs_per_camera_rev
degrees_per_count = 360 / counts_per_camera_revolution
mapped_angle = reference_angle + offset + direction × (raw_count - reference_count) × degrees_per_count
```

At 600 PPR the decoder yields 600, 1200, or 2400 counts per encoder revolution at ×1, ×2, or ×4. With 1 encoder revolution per camera revolution, 2400 ×4-decoded counts maps to 360°. Counts are unbounded signed integers. Illegal Gray-code transitions are diagnosed and do not move the count. Software debounce is off by default because it can discard legitimate high-rate edges.

Direction is always `+1` or `-1`. Direction marks learn only orientation; raw count motion is visible before referencing. A quadrature axis becomes valid only after the driver is alive and the operator uses **Set current angle** or **Zero** in Engineering. Each such action creates a new session-only UUID reference identity. A driver stop, disconnect, retry, explicit reference clear, or service restart discards that identity because physical movement may have occurred while acquisition was unavailable. A stationary referenced encoder remains valid because lack of edges is not stale.

Calibration also provides a known-angle movement workflow for Pan/Tilt quadrature axes. It records start/end raw counts, divides encoder turns by the signed camera movement fraction, and proposes gearing plus direction without applying either silently. Mapping-only changes such as gear ratio, direction and angle offset are applied live without restarting the acquisition worker or discarding the current raw count/reference; coordinate history is reseeded and incompatible venue calibration is marked for verification. Source/GPIO/acquisition changes still restart the affected worker and require a fresh reference.

GPIO edge processing uses the kernel's monotonic event timestamps rather than userspace read time. Engineering exposes the current A/B state, raw count, angle relative to the current reference, mapped angle, reference state and angle, edge/count/degree rates, confirmed global and per-line sequence-gap totals, illegal transitions, integrity-warning events, last-edge age, retry count, and driver status. The displayed 4096-event GPIO capacity is requested; the kernel may grant or cap it at a lower value. Relative angle is unavailable until referenced and deliberately excludes direction, offset, and the operator-entered reference angle; mapped angle applies those settings.

Tracking availability, count integrity and calibration confidence are reported separately. An illegal transition, sequence discontinuity, or evdev queue overrun latches the affected axis as `SUSPECT`, records the reason and continues applying subsequent counts from the existing reference. Graphics keep operating and the world-calibration reference identity is preserved, but Control and Engineering warn that the absolute angle may be wrong. New events never silently restore trust; using **Set current angle** or **Zero** creates a verified new reference and returns the axis to `TRUSTED`. A hard acquisition failure instead reports unavailable, clears the reference and prevents valid output until acquisition and referencing are restored. Entering `SUSPECT` does not reset continuous pose history; a real reference-frame change still does.

### Encoder wiring and bench bring-up

New profiles keep Pan and Tilt on Simulator, but their Quadrature GPIO fields are pre-populated with the standard RealLines hardware mapping: Pan A=`GPIO17` (physical pin 11), Pan B=`GPIO27` (pin 13), Tilt A=`GPIO22` (pin 15), and Tilt B=`GPIO23` (pin 16), all on `/dev/gpiochip0` with bias=`as_is`. Existing saved custom GPIO mappings are preserved. Engineering requires distinct non-negative A/B **line offsets** for every quadrature axis, and the same chip/line cannot be assigned to two axes. Inspect the Pi before configuring:

```bash
gpiodetect
gpioinfo /dev/gpiochip0
```

The standard E38S6G5-600B-G24N encoders are 600 PPR and use quadrature ×4. They are powered from Pi 5 V with a common ground, while each NPN/open-collector A/B signal has its own 4.7 kΩ pull-up to Pi 3.3 V. Raspberry Pi GPIO is **3.3 V only**: never pull a signal line to 5 V or connect an incompatible 5–24 V output directly. The UI bias (`as_is`, `pull_up`, or `pull_down`) is not a substitute for correct electrical pull-ups, isolation, or level conversion.

A safe initial bench profile can use Pan=`quadrature_gpio`, Tilt=`simulator`, and Zoom/Focus=`disabled`. With power off, connect encoder ground through the chosen interface, connect A/B to the configured offsets, then power up. Confirm raw counts change, learn direction if needed, set a known current angle, and only then capture world-calibration marks. Diagnostics show event totals, illegal transitions, and sequence gaps.

### Physical Zoom encoder — raw lens position

Zoom can use the existing Direct GPIO worker as an optional full-resolution raw lens-position sensor. Its standard mapping is A=`GPIO5` (physical pin 29), B=`GPIO6` (pin 31), `/dev/gpiochip0`, bias=`as_is`, 600 PPR and quadrature ×4, giving 2400 counts per encoder shaft revolution. The E38S6G5-600B-G24N is powered from Pi 5 V with common ground; each open-collector A/B output has its own intentional 4.3 kΩ pull-up to Pi 3.3 V. Never pull either signal to 5 V.

Unlike Pan/Tilt, physical Zoom is a position encoder, not a camera-angle axis. After **Set current position as 0**, its runtime value is `direction × (raw_count - reference_count)` in counts. It has no degree unit, angle offset, degrees-per-count conversion, or encoder-turns-per-camera-turn gearing. Soft integrity warnings retain the Zoom reference and continue relative counts as `SUSPECT`; a service/driver restart, source change, request reopen or hard failure clears the session reference and requires the lens position to be set again. Zoom remains optional and does not participate in overall Pan/Tilt tracking validity or the current world-calibration fingerprint.

### Prototype wiring tolerance

Direct GPIO Pan, Tilt and Zoom axes have an optional per-axis **Prototype wiring mode** for temporary breadboard/mechanical development. It is off by default and persisted as `source_config.integrity_policy`; missing values mean `strict`. In prototype mode, sequence gaps/regressions and illegal quadrature transitions remain fully counted and reported as `SUSPECT`, but a live worker retains its session reference and continues producing untrusted position output. Driver/request restart, reopen, failure, source change, service restart and explicit reference clear always discard the reference in every mode. This mode adds no debounce, rate threshold, transition filtering, or resolution reduction.

Production operation should use a proper PCB or soldered connections, stable common ground, verified 3.3 V pull-ups/input conditioning and strict integrity mode. Disable prototype tolerance and restore trusted encoder integrity before final camera or venue calibration.

Engineering includes a development-only, session-only mapping from physical Zoom count to live horizontal FOV. Reference the Direct GPIO Zoom encoder, capture a Wide position/FOV and a different Tight position/FOV, and RealLines interpolates in focal-length proxy space (`1 / tan(FOV / 2)`) with endpoint clamping. Repeated Dot Calibration observations may propose a bounded nonlinear curvature term between those endpoints so the live curve can better match a real zoom lens without moving the operator-entered Wide/Tight FOV values. Capturing a new endpoint or changing the Zoom reference resets that learned curvature. The configured profile FOV remains unchanged and is the fallback whenever the encoder is unreferenced, its reference identity changes, or the service restarts. Soft `SUSPECT` integrity continues to drive the mapped FOV while remaining visibly untrusted. This remains development calibration rather than a complete distortion-aware production lens profile. Linux Rotary and Focus are not enabled for physical Zoom acquisition in this phase.

### Linux rotary-encoder ×4 production trial

`linux_rotary` moves quadrature decoding into the Linux `rotary-encoder` driver while preserving every quarter-period transition. One signed `EV_REL` unit is exactly one RealLines raw count. At 600 PPR and ×4 this is 2400 counts per encoder shaft revolution; at 10 encoder revolutions per camera revolution it is 24,000 counts per camera revolution, or 0.015° per count. RealLines never decimates or rescales these kernel counts.

The Raspberry Pi overlay parameters are documented by the official `rotary-encoder` overlay: `relative_axis` selects relative events, `steps-per-period=4` selects quarter-period mode, and `linux_axis=0`/`1` selects `REL_X`/`REL_Y`. The overlay exclusively owns the named GPIOs, so a physical axis cannot use `quadrature_gpio` and `linux_rotary` simultaneously.

Enable the overlays deliberately on the Pi; the installers do not edit boot configuration:

```bash
CONFIG=/boot/firmware/config.txt
test -f "$CONFIG" || CONFIG=/boot/config.txt
sudo cp -- "$CONFIG" "$CONFIG.kairix-backup-$(date +%Y%m%d-%H%M%S)"
sudoedit "$CONFIG"
```

Append this clearly marked block, save, and reboot:

```text
# BEGIN KAIRIX REALLINES ROTARY ENCODERS
dtoverlay=rotary-encoder,pin_a=17,pin_b=27,relative_axis=1,steps-per-period=4,linux_axis=0
dtoverlay=rotary-encoder,pin_a=22,pin_b=23,relative_axis=1,steps-per-period=4,linux_axis=1
# END KAIRIX REALLINES ROTARY ENCODERS
```

```bash
sudo reboot
```

After reboot, verify the devices before selecting **Linux Rotary Encoder** in Engineering:

```bash
grep -H . /sys/class/input/event*/device/name
grep -H . /sys/class/input/event*/device/capabilities/rel
sudo systemctl restart kairix-reallines-dev.service
sudo journalctl -u kairix-reallines-dev.service -n 100 --no-pager
```

RealLines auto-discovery accepts only a device whose name plausibly identifies the `rotary-encoder` driver and whose capability bitmap contains the expected axis. Pan requires `REL_X`; Tilt requires `REL_Y`. It refuses missing or ambiguous devices rather than attaching to a mouse. Event numbers are reported diagnostically but are not persisted in the tracking fingerprint. `SYN_DROPPED` marks the axis suspect while retaining its reference; disconnect or reopen clears the session reference and requires the operator to reference again.

For a physical ×4 torture test, reference both axes, then exercise Pan slow/medium/very-fast, Tilt slow/medium/very-fast, and finally both very fast together. Confirm raw counts continue, `SYN_DROPPED` remains zero, integrity remains `TRUSTED`, both references remain present, and the measured history rate remains near 200 Hz. One encoder shaft revolution should produce approximately 2400 counts; ten shaft revolutions should produce approximately 24,000 counts and about 360° with a measured 10:1 ratio. This is a gross check, not a precision gearing calibration.

For an A/B comparison, record maximum practical motion, reference losses, confirmed GPIO sequence loss or evdev `SYN_DROPPED`, CPU load, event rate, and measured history rate. Test `quadrature_gpio`, then stop the service, enable the overlay block, reboot, and test `linux_rotary` with the same motion. To return to libgpiod, remove only the marked Kairix block from the boot config, reboot, select **Quadrature GPIO**, and re-reference both axes. Never attempt the two sources simultaneously on the same pins.

Important profile and layout JSON writes use atomic temporary-file replacement. Diagnostic bundles include profile configuration alongside existing state and debug logs.

## World/camera calibration

World calibration is deliberately separate from setup profiles and graphics layouts. Named calibrations are stored atomically under `data/world_calibrations/<stable-id>.json`, with the active ID and metadata in `data/world_calibrations/index.json`. Each calibration references its setup-profile ID, the tracking fingerprint, and a separate rig-geometry fingerprint. A solved calibration also records the current session reference identity for every hardware-encoder Pan/Tilt axis. A profile, tracking, rig, or reference mismatch prevents world tracking and is reported as requiring recalibration. Editing rig geometry resets pose-coordinate history and invalidates the world solve without reconfiguring encoder workers or discarding encoder references. Legacy calibrations remain stored but require a new solve. Control and `/preview` continue to provide a provisional kinematic camera whenever tracking is valid; `/gfx` remains strict unless its explicit Engineering override is enabled.

V1 uses a 3×3 grid derived from a known vertical rectangular target: its corners, edge centres, and centre. The target stores its world centre, width, height and yaw. Each operator mark captures raw and mapped Pan/Tilt values, monotonic time, target identity, setup-profile ID, and encoder reference identity. Direction-learning LEFT/RIGHT/DOWN/UP marks remain a separate process.

The deterministic least-squares solver uses 18 angular residuals to estimate tripod pivot X/Y/Z, Pan and Tilt world-zero offsets, and local right/forward/up optical-centre offsets. Manual rig measurements are weak priors rather than forced answers. An offset exactly along the instantaneous optical axis does not change a crosshair bearing, so physical measurement remains the primary constraint for the forward component. Horizontal FOV and fixed roll are supplied configuration, not solver unknowns. For every observation:

```text
optical_centre = tripod_pivot + pan_rotation × tilt_rotation × rig_offset
world_pan  = atan2(point_x - optical_centre_x, point_y - optical_centre_y)
world_tilt = atan2(point_z - optical_centre_z, horizontal_distance)

world_pan  = tracking_pan  + pan_offset
world_tilt = tracking_tilt + tilt_offset
```

All 9 target observations provide 18 angular residuals for eight principal unknowns: tripod pivot X/Y/Z, Pan and Tilt world-zero offsets, and rig Right/Forward/Up. Because bearing-only observations of one coplanar target become ill-conditioned under measurement noise—particularly camera height versus Tilt offset—the operator's approximate camera pose and offset estimates are used as weak regularising constraints. Solutions report per-point residuals, RMS angular error and maximum angular error; RMS above 1 degree is rejected. A failed solve preserves the previous solution but marks the active calibration invalid until a good solve succeeds.

Engineering and Calibration expose a synthetic scenario generator that creates observations from known geometry and feeds them through the same solver. No SciPy or other numerical dependency is required.

### Repeated Dot Calibration — development

The Camera Calibration page also provides a repeated-observation Dot Calibration workflow alongside the original 9-point venue solver. A calibration target contains stable marker IDs and may be a free-point target or a measured rectangle. Rectangle targets begin with four connected corner markers and can add four edge midpoints; optional real width/height measurements provide metric scale, while approximate distance remains available when exact dimensions are unknown. Target definitions are stored with the named world calibration so a measured venue feature can be reused later.

The operator aligns at least four markers for a baseline observation, saves it, then moves Pan/Tilt/Zoom in any useful combination while keeping any subset of the same physical markers identifiable. Each stopped-camera view records the current encoder reference IDs/counts, delayed `render_camera`, and the normalized observed screen positions. Later observations may contain only one visible marker, which supports tight-zoom workflows where the rest of the target has left frame. Blue wedges are current-model predictions; gold wedges are draggable observations. Three- or four-wedge markers keep a clear mathematical centre, and a close blue prediction hides visually without moving either coordinate. A local Calibration magnifier assists fine alignment. A **Show calibration overlay on GFX** switch publishes those same markers through the normal `/gfx` animation frame, using the same delayed `render_camera` as scene graphics; it is session-only and defaults OFF after service restart.

The V1 refinement solver uses all retained correspondences to propose Pan/Tilt encoder gear ratios and, when Zoom coverage is sufficient, a nonlinear curvature correction between the existing Wide/Tight FOV endpoints. Calculation does not silently change the active camera model. The UI reports before/after pixel RMS and the proposal is applied only on explicit **Apply refinement**. Applying mapping changes preserves encoder references/counts, reseeds pose history, updates the target model to the refined geometry, and marks venue/world calibration for verification. Saved observations are tied to the encoder reference IDs under which they were captured; after a new hardware reference, clear the stale observations and realign the retained target definition. Rig-offset solving and lens-distortion coefficients are deliberately deferred for a later calibration stage.

### Ground Plane Adjustment

Engineering provides a ±500 mm **Ground Plane Adjustment** for small on-site vertical corrections. The value is stored as `ground_offset_mm` in the active named world calibration, so it follows the calibrated setup without being mixed into the hardware profile or graphics layout. Existing calibrations default to zero. Changing or resetting it does not invalidate the solve, alter surveyed venue geometry, move the camera, or rewrite any saved object coordinates.

Every scene object has an explicit `ground_attached` property, exposed in Graphics Editor as **Moves with Ground Nudge**. New lines and markers default on; new text and images default off. During legacy layout migration, near-ground lines and markers are attached, while only near-ground text/images already using the Floor orientation are attached. The renderer adds the offset only to projected Z for attached objects across Graphics Output, Camera + Graphics Preview, and the editor camera view. Camera-view selection and dragging use the same corrected plane; Top Down and stored XYZ remain unchanged. Ground Nudge is a fine correction, not a substitute for camera-position, lens, or venue calibration.

## Optional MPU-9250 calibration assistance

The IMU subsystem is independent of encoder acquisition and is disabled by default. Encoder-only operation, Windows development, the camera simulator, manual known-angle calibration, and graphics output do not import or require an I²C package. Enabling the real source lazily imports optional `smbus2`, probes the configured bus/address, and reconnects in a background thread. A missing library, absent sensor, disconnect, or failed measurement reports `NOT_CONNECTED` or a calibration message without delaying startup or changing Pan/Tilt tracking.

IMU configuration is stored independently in `data/imu.json`. Bias, temporary mounting alignment, observations and proposals are session-scoped because a removable mount may shift. The guided workflow measures stationary gyro bias, learns arbitrary sensor orientation from distinct Pan-right and Tilt-up movements, then compares multiple short encoder/gyro movements in both directions. It rejects insufficient motion, sample gaps, crossed axes, inconsistent direction/gearing, and low-confidence results. A proposal contains the existing encoder gear-ratio and direction fields and changes the active profile only when the operator explicitly applies it through the normal profile update path. Because those are mapping-only changes, applying them preserves the live acquisition worker and current encoder reference while invalidating incompatible venue calibration as needed. The magnetometer is not used and the IMU is never treated as a permanent heading reference.

For a Raspberry Pi MPU-9250 bench setup, enable I²C and install the optional adapter dependency in the RealLines environment:

```bash
sudo raspi-config nonint do_i2c 0
sudo apt-get install -y i2c-tools
/opt/kairix-reallines/venv/bin/python -m pip install smbus2
sudo reboot
i2cdetect -y 1
```

For a development install, use that checkout's `.venv/bin/python` instead of `/opt/kairix-reallines/venv/bin/python`. Connect SDA to GPIO2/physical pin 3, SCL to GPIO3/pin 5, ground to a Pi ground pin, and power a bare MPU-9250-compatible sensor from Pi 3.3 V (physical pin 1 or 17). Confirm the exact breakout board's voltage and level-shifting requirements before wiring; do not assume that every module accepts 5 V. RealLines defaults to I²C bus 1 and address `0x68`. These instructions do not qualify a particular clone or breakout electrically.

Gyroscope integration estimates relative angle only and accumulates bias/drift. Keep assisted movements short, repeat them in both directions, reject a shifted temporary mount, and fall back to manual known-angle calibration whenever agreement is poor. The simulated tests validate the mathematics and failure policy, not real MPU-9250 noise, temperature behaviour, I²C reliability, mount rigidity, or production accuracy.

## Tracking history and graphics synchronization

The compatibility `camera` object remains the instantaneous **live** calibrated pose. State also exposes `live_camera` explicitly and a separate `render_camera` used by `/gfx` and the Control Camera preview. Calibration marking always reads live per-axis tracking values and is therefore unaffected by graphics delay.

The backend samples all sources through one canonical `time.monotonic()` path at approximately 200 Hz and records compact poses in a RAM-only deque. Sampling and pose publication run as independent tasks, so a slow or blocked WebSocket broadcast cannot reduce acquisition cadence. Each sample contains tracking and world Pan/Tilt, camera X/Y/Z, fixed roll, FOV, validity, and the active setup-profile/world-calibration IDs. Runtime reference-identity changes reset the history before a new sample is recorded. Compact pose transport is broadcast at approximately 50 Hz; full scene/configuration state is sent only when it changes. If WebSocket transport is unavailable, clients use a slow full-state poll plus a faster `/api/pose` poll. The default history depth is five seconds.

`data/sync.json` atomically persists only:

```json
{
  "graphics_delay_ms": 0,
  "history_duration_seconds": 5.0
}
```

Delay is constrained to 0–2000 ms. Rendering requests the pose at `current_monotonic_time - graphics_delay`. X/Y/Z, Tilt, roll and FOV use timestamp-weighted linear interpolation. Pan uses shortest-arc circular interpolation, so `179° → -179°` passes through ±180°, while `359° → 1°` passes through 0°.

Invalid samples are hard boundaries: the system never interpolates through tracking loss. A request older than the retained history reports `HISTORY_UNDERRUN`; an empty or newly reset buffer reports `BUFFERING`. The render pose is invalid in either case, causing world-tracked GFX objects to be hidden until a safe pose is available. A stationary camera remains valid, and zero delay uses the newest pose.

History is cleared whenever coordinate meaning changes, including setup-profile switches, world-calibration switches or solves, source/direction/offset changes, and relevant camera configuration changes. This deliberately produces a short refill period instead of blending incompatible reference frames. No prediction or future-time extrapolation is implemented.

## V1.3 Pico processing and diagnostics

Pico UART reception owns a bounded packet queue that never blocks the UART thread. **Latest Snapshot** remains the stable default: acquisition samples the newest cumulative count at 200 Hz and counts skipped processing snapshots separately from UART sequence gaps. **Process Every Received Sample** is experimental and consumes queued packets in order at a configurable target (default 500 Hz). Limits are 20–500 Hz for Latest, 20–1000 Hz for Every Sample, and 16–4096 queued samples. Every Sample preserves chronology while capacity permits, but rejects processing snapshots older than 100 ms and catches up from the cumulative count instead of presenting an indefinitely delayed camera position. Disconnect, stop, stale-link invalidation, boot-session change, Pico-time rollback and processing-mode change clear incompatible queued samples before recovery. Settings persist independently in `data/pico_processing.json`; reset restores Latest/200 Hz, Every/500 Hz, and capacity 256.

Engineering separates source-defined firmware protocol/rate from observed packet rate and byte throughput. It reports received, consumed, processing-discarded, stale-rejected and overflow counts, queue occupancy/oldest age/resets, UART gaps, CRC/protocol/out-of-order errors, session/restart state, controller uptime, processing latency and sampling jitter. Cumulative counts mean a skipped processing or UART snapshot does not itself lose the current cumulative position; neither counter is presented as a missed encoder transition. Firmware V1 has no physical quadrature-integrity telemetry, so fresh UART data is never presented as proof that every encoder transition was captured. Communication integrity, count confidence and camera-calibration confidence remain separate.

## V1.3 calibration and measured targets

Fast pose messages update only live Dot Calibration drawing/review state; they do not rebuild marker/observation controls or replace operation feedback. Historical review retains the selected observation and uses its immutable saved image coordinates/camera pose. The protected manual target, observation schema and solver are unchanged. Pico Pan/Tilt now participates in the same known-angle gear-ratio workflow as Direct GPIO and Linux Rotary.

Vision-Assisted Calibration has a separate versioned `data/measured_targets.json`. It records marker names, optional heights above ground, every unique marker-pair distance, and a distinct ground-slant constraint type. Empty means unknown, never zero. Triangle/height conflicts and underconstrained geometry are reported. This data is preparatory only and is not passed to the current manual solver. See [Vision-assisted architecture](docs/VISION_ASSISTED_CALIBRATION.md).

## V1.3 graphics diagnostics

Each WebSocket has one bounded writer. Full state transitions use a small critical queue; obsolete compact pose messages coalesce to the newest pose. A slow client therefore cannot block acquisition or all other clients, while HTTP polling fallback remains available. GFX, Preview and Control identify rendered snapshots with `render_camera.render_timestamp`, not camera-coordinate changes. Incoming messages, animation frames, held snapshots, missing identities, transport-stale frames, invalid tracking and duplicate pose messages are separate counters. Summaries remain in same-origin storage and are also posted at most once every five seconds to a 32-client, 30-second in-memory diagnostic registry. Engineering can therefore inspect an OBS Browser Source or another laptop; add `?metrics_name=OBS` (or another label) to that client URL. This adds no per-frame traffic or on-air overlay.

The Canvas world-plane path remains unchanged apart from reporting its deterministic triangle work (8×8 subdivisions = 128 triangles per world texture; billboards use 2). Browser timing can identify local cadence/render pressure, but cannot prove Pi-to-browser latency, OBS behaviour, genlock, or 1080i50/1080p50 field synchronization because Pi monotonic and browser performance clocks are unrelated.

V1.4 adds rolling 5-second and 30-second pose/frame rates, frame-interval distributions, missed 50 Hz deadlines, recent render durations, visibility/suspension state, transport mode and aggregate server output-queue health. Each browser instance has a distinct ephemeral identity, so two GFX windows no longer overwrite one remote report. Only GFX, Preview and Control emit telemetry; Calibration and Engineering no longer generate rejected browser-metrics requests. Browser `requestAnimationFrame` cadence is still not a scan-out timestamp.

Debug storage is bounded without touching calibration, profiles, layouts or the current debug session. By default RealLines retains the newest 10 debug-session directories and 5 downloaded diagnostic ZIPs. Set `KAIRIX_DEBUG_SESSION_RETENTION` and `KAIRIX_DIAGNOSTIC_BUNDLE_RETENTION` on the service to change those limits; cleanup runs only at application startup or after creating a bundle, never in the tracking/publication loops.

Raspberry Pi `vcgencmd get_throttled` value `0x50000` means that undervoltage (`0x10000`) and CPU throttling (`0x40000`) have occurred since boot, not necessarily that either condition is active now. Treat it as hardware evidence: inspect the regulated supply, USB-C lead, connectors, voltage drop under load and grounding. RealLines reports the flags but does not clear, reinterpret or conceal them; a software restart is not a repair for marginal power.

For a controlled OBS comparison, set the OBS project and recording to 1920×1080 at 50 FPS, set the Browser Source to 1920×1080, enable its custom frame rate explicitly at 50, and refresh/reinitialize the source after changing FPS. Configure the camera source for the capture device's actual 1080p50 format and disable avoidable buffering where the device supports it. Record the 50 FPS composite, use a repeatable camera start/stop movement, and compare the first source-frame movement with the first graphics movement frame by frame. Set RealLines graphics delay to zero for natural-pipeline measurement; report intentional delay separately. A 50 Hz WebSocket rate alone does not prove low end-to-end latency.

Graphics Editor properties report calibrated camera-to-object 3D/horizontal ground distances and both line-endpoint distances. Provisional camera/world models are labelled. Group visibility is an effective parent mask and child rows/properties explicitly say when the parent hides an otherwise-visible object; scene coordinates are never mutated by diagnostics.

## V1.4 dedicated HDMI output

V1.4.1 scheduling, encoder-filter, electrical-check, acceptance, and rollback guidance is in [`docs/V1.4.1_HANDOVER.md`](docs/V1.4.1_HANDOVER.md). V1.4.2 overlay stability, processing-consistency, Pi power-status and seatd recovery guidance is in [`docs/V1.4.2_HANDOVER.md`](docs/V1.4.2_HANDOVER.md).

The optional HDMI output reuses the clean `/gfx` renderer in a separate Cage/Wayland/Chromium service. It discovers DRM connectors from sysfs and exact refresh modes from `modetest`; Engineering accepts only modes verified by DRM. The default requested mode is `1920x1080@50.00` on `HDMI-A-2`. The output contains graphics only and has no controls, camera video or diagnostics overlay.

V1.5 also includes a disabled-by-default native SDL2/KMSDRM prototype for direct 1080p50 comparison. It uses a bounded, versioned mmap pose ring rather than per-frame HTTP/WebSocket JSON, provides internal deterministic motion plus latest/interpolated live-pose modes, and remains mutually exclusive with Cage/Chromium. It currently renders only benchmark primitives and a simple projected line/marker; it is not a feature-complete replacement. See [the V1.5 native renderer handover](docs/V1.5_NATIVE_RENDERER_HANDOVER.md) and [pose protocol](docs/NATIVE_POSE_PROTOCOL_V1.md). Physical Pi/HDMI acceptance is still required.

Installation is deliberately separate and leaves the service disabled and stopped:

```bash
cd /home/reallines/kairix-reallines
sudo ./installer/install-hdmi-output.sh
modetest -M vc4 -c
```

Review the generated `kairix-reallines-hdmi.service`, `/usr/local/lib/kairix-reallines/kairix-hdmi-launcher`, `/usr/local/sbin/kairix-hdmi-helper` and `/etc/sudoers.d/kairix-reallines-hdmi` before enabling. The helper accepts only start, stop, restart, enable or disable for that exact unit. The service runs as the RealLines user with video/render/input supplementary groups, uses a private runtime directory, restarts after Cage/Chromium failure, and fails safely while the configured display is disconnected; systemd retries and recovers when it returns.

Removal/rollback during maintenance:

```bash
sudo systemctl disable --now kairix-reallines-hdmi.service
sudo rm /etc/systemd/system/kairix-reallines-hdmi.service
sudo rm /etc/sudoers.d/kairix-reallines-hdmi
sudo rm /usr/local/sbin/kairix-hdmi-helper
sudo rm /usr/local/lib/kairix-reallines/kairix-hdmi-launcher
sudo systemctl daemon-reload
```

No boot configuration is changed. Actual mode, VSync, scan-out cadence, reconnect recovery, capture-card compatibility and latency must be validated on the physical Pi before broadcast use. This implementation does not claim genlock, deterministic field alignment, 1080i50 support or key/fill.

## V1.4 stability, performance and calibration operations

Engineering includes an opt-in **Tracking Stability** recorder. It holds at most 60,000 events in RAM for a selected 10–60 second window and records accepted Pico samples, raw axis counts/deltas, reference identities, mapped axes, tracking health, camera/render poses and publication/drop information. Live and fixed-server-pose modes separate acquisition movement from downstream presentation movement. Nothing is written per sample during normal operation; JSONL or CSV is produced only when requested. Fixed pose changes only the published diagnostic render pose for the current process. It is never a substitute for a valid encoder reference.

Runtime profiling reports rolling wall/process CPU timing and scheduling jitter for acquisition, state processing and publication stages. Static tracking and rig fingerprints are cached and invalidated on the same profile changes that invalidate their underlying models; live counts and poses are never cached. Routine diagnostics use a bounded 4,096-event RAM queue, flush at a controlled interval or batch size, preserve important errors immediately, rotate at 2 MiB with three generations, and flush on normal shutdown. A sudden power failure can still lose queued routine events; persisted profiles, layouts and calibrations remain atomic disk data.

For a reversible no-reload operating comparison:

```bash
cd /home/reallines/kairix-reallines
sudo ./installer/kairix-dev-operation-mode stable
sudo systemctl restart kairix-reallines-dev.service   # only during an authorised maintenance window
# Return to edit/reload mode later:
sudo ./installer/kairix-dev-operation-mode reload
sudo systemctl restart kairix-reallines-dev.service
```

The script only installs or removes a systemd drop-in; it does not restart unless `--restart` is explicitly supplied. Compare `systemctl status`, `/api/performance`, process CPU and loop jitter after an equal warm-up period in each mode. The previous 114% application-worker and 65% reload-process readings are historical observations, not measurements of this build.

Camera Calibration owns the editable 0–2000 ms graphics synchronization control. Graphics Editor shows the configured value read-only, while Engineering reports the effective history result. This relocation does not change `sync.json`, interpolation, pose-history safety boundaries or backend API semantics.

### Calibration quality and vision-assisted stills

**Calibration Quality** evaluates the measured-rectangle solution with the same projection model used by the solver. It lists horizontal/vertical/total pixel residual, image inclusion, manual/automatic origin, per-view RMS, worst marker and captured pose/references. Marker and whole-view exclusion tests solve copied data in a worker thread, compare the candidate on all original observations as a held-out check, and never alter saved gold points or the accepted world. An apparent improvement is review evidence only, not permission to delete or apply anything.

Vision Calibration is explicitly started and stopped on Camera Calibration. Install dependencies from `requirements.txt` to enable OpenCV template detection. Teach a measured target from a camera-only still and labelled gold markers; the independently persisted template data is stored in `data/vision_targets.json`. A later still is searched near each taught identity, reports confidence/ambiguity and enters the existing Dot editor for manual review. Uncertain identity, insufficient confidence, invalid tracking, moving video features or changing encoder counts prevents saving the automatic result. A validated result keeps an immutable encoder/reference/camera snapshot even if the camera moves while background analysis completes.

OBS capture uses WebSocket v5 `GetSourceScreenshot` only. Configure the camera input itself, not the programme scene. RealLines requests two stills 250 ms apart, checks image stability and encoder settling, and never changes OBS scene selection or programme output. OBS credentials are stored separately in `data/vision_obs_secret.json`, restricted to the service user where supported, omitted from API status and diagnostics, and never placed in static files. Manual still import remains available for offline teaching/detection, but a single imported image cannot prove exposure-time settling and is therefore review-only. Screenshot response time is not treated as camera exposure time.

The detector is intentionally a first stopped-camera implementation: it uses constrained template matching, exact identities and a bounded one-job worker rather than continuous capture. Scale/lighting changes, motion blur, lens distortion, repetitive markers and OBS buffering require physical validation. Manual Dot Calibration remains the authoritative fallback. Vision processing is inactive during normal racing graphics operation.

## Secure system power administration

Power controls are disabled unless a dedicated administrator credential exists, the allowlisted helper is available and the page is served by direct HTTPS. The Linux login password is never accepted. The root-owned credential defaults to `/etc/kairix-reallines/admin.json`, outside the repository, Samba share, data directory and diagnostics, and contains only an Argon2id hash. Provision interactively so the secret is not placed in shell history:

```bash
cd /home/reallines/kairix-reallines
sudo .venv/bin/python -m app.power_control provision
```

The resulting file is deliberately mode `0600` and must not be made readable by the service account. Install the optional systemd credential drop-in so systemd supplies a protected runtime copy to the development service:

```bash
sudo install -d -o root -g root -m 0755 /etc/systemd/system/kairix-reallines-dev.service.d
sudo install -o root -g root -m 0644 installer/kairix-power-credentials.conf /etc/systemd/system/kairix-reallines-dev.service.d/50-power-credential.conf
```

For production, use `/etc/systemd/system/kairix-reallines.service.d/50-power-credential.conf` instead. RealLines checks `$CREDENTIALS_DIRECTORY/kairix-admin.json` before the legacy direct path. Missing, unreadable and malformed credentials are reported separately; a normal installation without the drop-in continues with power controls disabled.

Use direct TLS termination at Uvicorn. The generated development and production services include `--no-proxy-headers`; retain it when adding `--ssl-keyfile /etc/kairix-reallines/tls/key.pem --ssl-certfile /etc/kairix-reallines/tls/cert.pem` to `ExecStart`. Client-supplied `Forwarded` and `X-Forwarded-Proto` headers are rejected for power authorization. A reverse proxy requires a separate reviewed design and is not enabled by these instructions.

Privileged installation is separate and manual:

```bash
sudo install -o root -g root -m 0755 installer/kairix-power-helper /usr/local/libexec/kairix-power-helper
sudo install -d -o root -g root -m 0755 /etc/kairix-reallines
sudo install -o root -g root -m 0644 installer/kairix-power-service-dev /etc/kairix-reallines/service-name
sudo install -o root -g root -m 0440 installer/kairix-power-sudoers /etc/sudoers.d/kairix-reallines-power
sudo visudo -cf /etc/sudoers.d/kairix-reallines-power
sudo systemctl daemon-reload
sudo systemctl restart kairix-reallines-dev.service
```

Install `installer/kairix-power-service-production` instead of the development template for `kairix-reallines.service`. The helper refuses missing, malformed or non-allowlisted service configuration and never accepts a service name from HTTP. Remove the sudoers file, helper, service-name file, credential drop-in and administrator credential after stopping RealLines if abandoning power controls.

Authentication is rate-limited, creates a 60-second action/client-bound single-use token, and checks direct same-origin HTTPS again on execution. After acceptance, new mutations are blocked while admitted atomic writes drain. A helper failure reopens writes and is reported; a successful helper dispatch remains labelled as dispatched rather than falsely claiming that restart/shutdown completed. Restarting or powering off stops graphics and loses session-only references. Shutdown cannot turn the Pi back on.
