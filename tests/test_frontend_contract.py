import ast
import re
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from app.state import StateStore


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
LEGACY_ASSET_TOKENS = ("tracking1", "world1", "sync1", "layouts5")


class SilentDebug:
    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


class AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()

    def handle_starttag(self, _tag, attrs):
        values = dict(attrs)
        if values.get("id"):
            self.ids.add(values["id"])


def html_ids(path: Path) -> set[str]:
    parser = AnchorParser()
    parser.feed(path.read_text(encoding="utf-8"))
    return parser.ids


def module_target(owner: Path, reference: str) -> Path:
    clean = reference.split("?", 1)[0]
    if clean.startswith("/static/"):
        return STATIC / clean.removeprefix("/static/")
    return owner.parent / clean


class FrontendContractCase(unittest.TestCase):
    def test_engineering_static_anchors_cover_module_references_and_boot_status(self):
        html_path = STATIC / "engineering.html"
        js_path = STATIC / "js" / "engineering.js"
        html = html_path.read_text(encoding="utf-8")
        js = js_path.read_text(encoding="utf-8")
        anchors = html_ids(html_path)
        required = {
            "uiStatus", "trackingStatus", "system", "profileSelect", "profileName",
            "newProfile", "duplicateProfile", "renameProfile", "deleteProfile",
            "profileError", "trackingAxes", "pan", "panOut", "tilt", "tiltOut",
            "fov", "fovOut", "height", "heightOut", "live", "syncDiagnostics",
            "allowProvisionalGfx", "gfxProjectionStatus", "debugOn", "debugOff", "debugState", "engineeringDialog", "dialogTitle",
            "dialogMessage", "dialogInput", "dialogCancel", "dialogAccept",
        }
        self.assertTrue(required <= anchors)
        literal_references = set(re.findall(r"byId\(['\"]([^'\"]+)['\"]\)", js))
        self.assertEqual(set(), literal_references - anchors)
        initial_status = re.search(r'id="uiStatus"[^>]*>([^<]+)</span>', html)
        self.assertIsNotNone(initial_status)
        self.assertEqual("Loading", initial_status.group(1))
        self.assertIn("__kairixEngineeringLoadingLabel=document.getElementById('uiStatus').textContent.trim()", html)
        self.assertIn("!window.__kairixEngineeringInitialized", html)
        self.assertIn("el.textContent===window.__kairixEngineeringLoadingLabel", html)
        self.assertIn("window.__kairixEngineeringInitialized=true", js)
        self.assertIn("setUiStatus(window.__kairixEngineeringLoadingLabel)", js)
        self.assertNotIn("UI LOADING", html + js)
        self.assertIn("__kairixEngineeringBoot", html)
        self.assertIn("UI ERROR", html)
        for field in ("filename", "lineno", "colno"):
            self.assertIn(field, html)

    def test_page_module_graph_resolves_and_uses_one_repair_revision(self):
        references = []
        owners = list(STATIC.glob("*.html")) + list((STATIC / "js").glob("*.js"))
        for owner in owners:
            content = owner.read_text(encoding="utf-8")
            references.extend((owner, value) for value in re.findall(r"(?:src=|href=|from\s+|import\s*)['\"]([^'\"]+\.(?:js|css)(?:\?[^'\"]*)?)", content))
            for token in LEGACY_ASSET_TOKENS:
                self.assertNotIn(f"?v={token}", content, owner.name)
        versioned = {value.split("?v=", 1)[1] for _, value in references if "?v=" in value}
        self.assertEqual({"world-media1"}, versioned)
        for owner, reference in references:
            self.assertTrue(module_target(owner, reference).is_file(), f"{owner.name}: {reference}")

    def test_visible_control_ids_on_operator_pages_are_wired(self):
        for page in ("engineering", "calibration", "control"):
            html = (STATIC / f"{page}.html").read_text(encoding="utf-8")
            js = (STATIC / "js" / f"{page}.js").read_text(encoding="utf-8")
            if page == "calibration":
                js += (STATIC / "js" / "dot_calibration_ui.js").read_text(encoding="utf-8")
                js += (STATIC / "js" / "measured_target_ui.js").read_text(encoding="utf-8")
            controls = set(re.findall(r"<(?:button|input|select)[^>]+\bid=['\"]([^'\"]+)", html))
            for control_id in controls:
                self.assertRegex(js, rf"['\"]{re.escape(control_id)}['\"]", f"{page}: {control_id}")

    def test_operator_page_api_targets_resolve_to_backend_routes(self):
        tree = ast.parse((ROOT / "app" / "main.py").read_text(encoding="utf-8"))
        routes = set()
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Call) and decorator.args and isinstance(decorator.args[0], ast.Constant):
                    value = decorator.args[0].value
                    if isinstance(value, str) and value.startswith("/api/"):
                        routes.add(re.sub(r"\{[^}]+\}", "{}", value))
        for page in ("engineering", "calibration", "control"):
            js = (STATIC / "js" / f"{page}.js").read_text(encoding="utf-8")
            if page == "calibration":
                js += (STATIC / "js" / "dot_calibration_ui.js").read_text(encoding="utf-8")
            targets = re.findall(r"api\((?:`|'|\")(/api/.*?)(?:`|'|\")", js)
            for target in targets:
                shape = re.sub(r"\$\{[^}]+\}", "{}", target)
                matches = any(re.fullmatch(re.escape(route).replace(r"\{\}", "[^/]+"), shape) for route in routes)
                self.assertTrue(matches, f"{page}: {target}")

    def test_development_cache_policy_covers_pages_and_static_assets(self):
        source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn('request.url.path.startswith("/static/")', source)
        self.assertIn('"Cache-Control"] = "no-store, max-age=0"', source)
        for page in ("engineering", "calibration", "control", "gfx"):
            self.assertIn(f'"/{page}"', source)

    def test_engineering_api_targets_have_matching_routes(self):
        source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        expected = (
            '@app.get("/api/system")', '@app.post("/api/camera")',
            '@app.post("/api/profiles")', '@app.post("/api/profiles/{profile_id}/select")',
            '@app.patch("/api/profiles/{profile_id}")',
            '@app.post("/api/profiles/{profile_id}/duplicate")',
            '@app.delete("/api/profiles/{profile_id}")',
            '@app.patch("/api/profiles/{profile_id}/axes/{axis}")',
            '@app.patch("/api/profiles/{profile_id}/camera-rig")',
            '@app.post("/api/tracking/{axis}/reference")',
            '@app.delete("/api/tracking/{axis}/reference")',
            '@app.patch("/api/engineering")',
            '@app.post("/api/debug/{enabled}")',
        )
        for route in expected:
            self.assertIn(route, source)

    def test_engineering_source_choices_cover_backend_enum(self):
        tracking_tree = ast.parse((ROOT / "app" / "tracking.py").read_text(encoding="utf-8"))
        assignment = next(node for node in tracking_tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "SOURCE_TYPES" for target in node.targets))
        backend = set(ast.literal_eval(assignment.value))
        contract = (STATIC / "js" / "engineering_contract.js").read_text(encoding="utf-8")
        frontend = set(re.findall(r"value:'([^']+)'", contract))
        self.assertEqual(backend, frontend)

    def test_gpio_editor_applies_one_complete_source_config_draft(self):
        source = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        contract = (STATIC / "js" / "engineering_contract.js").read_text(encoding="utf-8")
        self.assertIn("Apply GPIO settings", source)
        self.assertIn("buildEncoderSourceConfig(draft)", source)
        self.assertIn("JSON.stringify({values})", source)
        self.assertNotRegex(source, r"updateAxis\(axis,\{source_config:\{\[key\]")
        for field in ("chip", "line_a", "line_b", "bias"):
            self.assertIn(field, contract)

    def test_websocket_runtime_dependency_and_fallback_are_explicit(self):
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        self.assertTrue(any(re.fullmatch(r"websockets==\d+\.\d+(?:\.\d+)?", line) for line in requirements))
        common = (STATIC / "js" / "common.js").read_text(encoding="utf-8")
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        self.assertIn("ws.onerror", common)
        self.assertIn("startPolling", common)
        self.assertIn("WEBSOCKET ERROR / RETRYING", engineering)
        self.assertIn("POLLING FALLBACK", engineering)

    def test_ci_syntax_checks_every_operator_javascript_file(self):
        workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        for name in ("common", "engineering", "engineering_contract", "calibration", "control", "editor", "render"):
            self.assertIn(f"node --check app/static/js/{name}.js", workflow)
        for name in ("calibration_contract", "preview", "preview_media", "development_presentation", "dot_lock", "dot_calibration_ui"):
            self.assertIn(f"node --check app/static/js/{name}.js", workflow)
        self.assertIn("node --check app/static/js/presentation_smoothing.js", workflow)
        self.assertIn("node --test tests/test_presentation_smoothing.mjs", workflow)

    def test_preview_and_clean_gfx_contracts_are_separate(self):
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        preview = (STATIC / "js" / "preview.js").read_text(encoding="utf-8")
        preview_html = (STATIC / "preview.html").read_text(encoding="utf-8")
        gfx = (STATIC / "gfx.html").read_text(encoding="utf-8")
        self.assertIn('@app.get("/preview")', main)
        self.assertIn("PresentationSmoother", preview)
        self.assertIn("const presented=applyDevelopmentPresentation(state)", preview)
        self.assertIn("renderScene(canvas,smoother.apply(presented,now)", preview)
        self.assertIn("allowProvisional:true", preview)
        renderer = (STATIC / "js" / "render.js").read_text(encoding="utf-8")
        self.assertIn("state.render_camera", renderer)
        self.assertNotIn("zoom_fov", renderer)
        self.assertNotIn("relative_count", renderer)
        self.assertIn("NO CAMERA PREVIEW SOURCE", preview_html)
        self.assertNotIn("preview-media", gfx)
        self.assertNotRegex(gfx, r"<(?:img|video)\b")

    def test_png_upload_and_asset_routes_are_safely_scoped(self):
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        state = (ROOT / "app" / "state.py").read_text(encoding="utf-8")
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn('@app.post("/api/assets/png")', main)
        self.assertIn('file.content_type != "image/png"', main)
        self.assertIn('media_type="image/png"', main)
        self.assertIn("10 * 1024 * 1024", main)
        self.assertIn("ASSET_ID_RE.fullmatch", state)
        self.assertIn('self.assets_dir / f"{asset_id}.png"', state)
        self.assertRegex(requirements, r"python-multipart==\d+\.\d+\.\d+")

    def test_movement_calibration_uses_existing_profile_update_path(self):
        calibration = (STATIC / "js" / "calibration.js").read_text(encoding="utf-8")
        html = (STATIC / "calibration.html").read_text(encoding="utf-8")
        self.assertIn("calculateMovementCalibration", calibration)
        self.assertIn("movementCard('pan')+movementCard('tilt')", calibration)
        self.assertIn("movement[axis]", calibration)
        self.assertIn("'pico_uart'", calibration)
        self.assertIn("/api/profiles/${state.profiles.active_id}/axes/${axis}", calibration)
        self.assertIn("direction_learned:true", calibration)
        self.assertIn("preserves the live encoder count and position reference", html)
        self.assertIn("venue calibration must be verified or recalculated", html)

    def test_dot_calibration_pose_updates_do_not_rebuild_interactive_controls(self):
        source = (STATIC / "js" / "dot_calibration_ui.js").read_text(encoding="utf-8")
        self.assertIn("if(event?.type==='pose')", source)
        self.assertIn("this.renderLive();", source)
        live = source[source.index("renderLive(){"):source.index("updateState(state,event)")]
        self.assertNotIn("renderMarkerList", live)
        self.assertNotIn("renderObservations", live)
        self.assertNotIn("setStatus", live)

    def test_engineering_exposes_bounded_pico_processing_controls_and_confidence_boundaries(self):
        html = (STATIC / "engineering.html").read_text(encoding="utf-8")
        source = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        for control in ("picoProcessingMode", "picoLatestRate", "picoEveryRate", "picoBufferCapacity", "picoGlitchFilter", "resetPicoProcessing"):
            self.assertIn(f'id="{control}"', html)
        self.assertIn("/api/pico/processing", source)
        self.assertIn("Samples consumed / discarded", source)
        self.assertIn("Firmware V1 does not report missed physical quadrature transitions", html)
        self.assertIn("Raw Pan / Tilt / Zoom", source)
        self.assertIn("Nominal filter delay", source)

    def test_hdmi_polling_is_cached_refreshable_and_off_event_loop(self):
        html = (STATIC / "engineering.html").read_text(encoding="utf-8")
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn('id="refreshHdmi"', html)
        self.assertIn('id="hdmiDetails"', html)
        self.assertIn('id="nativeDetails"', html)
        self.assertIn("/api/hdmi-output/refresh", engineering)
        self.assertIn("ThreadPoolExecutor(max_workers=1", main)
        self.assertIn("run_in_executor(hdmi_executor", main)
        self.assertNotIn("setInterval(refreshHdmi", engineering)
        self.assertNotIn("setInterval(refreshNative", engineering)
        self.assertIn("details.addEventListener('toggle'", engineering)

    def test_collapsed_engineering_diagnostics_do_not_poll_the_backend(self):
        html = (STATIC / "engineering.html").read_text(encoding="utf-8")
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        for control_id in (
            "stabilityDetails", "browserMetricsDetails", "systemDetails", "powerDetails",
            "refreshDiagnostics", "refreshBrowserMetrics", "refreshNetwork",
        ):
            self.assertIn(f'id="{control_id}"', html)
        for function in (
            "refreshBrowserMetrics", "refreshStability", "refreshRuntimeProfile",
            "refreshSystem", "refreshNetwork", "refreshPowerStatus",
        ):
            self.assertNotIn(f"setInterval({function}", engineering)
        self.assertIn("['stabilityDetails',[refreshStability,refreshRuntimeProfile]]", engineering)
        self.assertIn("refreshNetwork();", engineering)

    def test_marker_edit_updates_use_coalesced_overlay_messages(self):
        state = (ROOT / "app" / "state.py").read_text(encoding="utf-8")
        common = (STATIC / "js" / "common.js").read_text(encoding="utf-8")
        output = (ROOT / "app" / "websocket_output.py").read_text(encoding="utf-8")
        self.assertIn('"type": "calibration_overlay"', state)
        self.assertIn("deliverCalibrationOverlay", common)
        self.assertIn('message.get("type") == "calibration_overlay"', output)

    def test_measured_target_editor_is_separate_and_does_not_advertise_fake_vision_actions(self):
        html = (STATIC / "calibration.html").read_text(encoding="utf-8")
        source = (STATIC / "js" / "measured_target_ui.js").read_text(encoding="utf-8")
        self.assertIn("Preparatory measurements only", html)
        self.assertIn("All unique marker pairs", html)
        self.assertIn("/api/measured-targets", source)
        self.assertIn("completeMeasuredPairs", source)
        self.assertNotIn(">Capture<", html)
        self.assertNotIn(">Detect<", html)
        self.assertNotIn(">Auto-Calibrate<", html)

    def test_graphics_editor_exposes_world_distance_and_effective_visibility_diagnostics(self):
        control = (STATIC / "js" / "control.js").read_text(encoding="utf-8")
        editor = (STATIC / "js" / "editor.js").read_text(encoding="utf-8")
        self.assertIn("itemDistanceDiagnostics", editor)
        self.assertIn("Horizontal ground distance", control)
        self.assertIn("Endpoint A 3D / ground", control)
        self.assertIn("PARENT HIDDEN", control)
        self.assertIn("Effective visibility", control)

    def test_system_power_controls_require_https_and_dedicated_authentication(self):
        html = (STATIC / "engineering.html").read_text(encoding="utf-8")
        source = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        self.assertIn('type="password"', html)
        self.assertIn("Linux login password is never used", html)
        self.assertIn("location.protocol!=='https:'", source)
        self.assertIn("/api/system-power/authorize", source)
        self.assertIn("/api/system-power/execute", source)
        self.assertIn('request.url.scheme != "https"', main)
        self.assertIn('request.headers.get("x-forwarded-proto")', main.lower())
        self.assertIn("forwarded transport headers are not accepted", main.lower())

    def test_rig_geometry_ui_uses_profile_path_and_nine_marks(self):
        calibration = (STATIC / "js" / "calibration.js").read_text(encoding="utf-8")
        html = (STATIC / "calibration.html").read_text(encoding="utf-8")
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        for target in ("top_center", "middle_left", "center", "middle_right", "bottom_center"):
            self.assertIn(target, calibration)
        for field in ("right_m", "forward_m", "up_m"):
            self.assertIn(field, calibration)
            self.assertIn(f'data-rig-offset="{field}"', html)
        self.assertIn("Apply calculated camera position", html)
        self.assertIn("/camera-rig", calibration)
        endpoint = main.split('@app.patch("/api/profiles/{profile_id}/camera-rig")', 1)[1].split("@app.", 1)[0]
        self.assertNotIn("source_manager.configure", endpoint)

    def test_projection_policy_is_shared_and_gfx_override_is_explicit(self):
        render = (STATIC / "js" / "render.js").read_text(encoding="utf-8")
        control = (STATIC / "js" / "control.js").read_text(encoding="utf-8")
        gfx = (STATIC / "gfx.html").read_text(encoding="utf-8")
        state = (ROOT / "app" / "state.py").read_text(encoding="utf-8")
        self.assertIn("export function projectionMode", render)
        self.assertIn("projectItemGeometry", control)
        self.assertIn("allowProvisional:true", control)
        self.assertIn("applyDevelopmentPresentation(state)", control)
        self.assertNotIn("!camera?.valid||!camera?.world_valid", control)
        self.assertIn("effectiveProvisionalGraphics(state)", gfx)
        self.assertIn('"allow_provisional_gfx": False', state)

    def test_development_overrides_are_explicit_and_reversible(self):
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        state = (ROOT / "app" / "state.py").read_text(encoding="utf-8")
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        engineering_html = (STATIC / "engineering.html").read_text(encoding="utf-8")
        presentation = (STATIC / "js" / "development_presentation.js").read_text(encoding="utf-8")
        self.assertIn('@app.patch("/api/development-overrides")', main)
        self.assertIn('@app.post("/api/development-overrides/reset")', main)
        self.assertIn('"enabled": False', state)
        self.assertIn('id="developmentOverridesEnabled"', engineering_html)
        self.assertIn('id="returnToNormal"', engineering_html)
        self.assertIn("/api/development-overrides/reset", engineering)
        self.assertIn("return {...state,render_camera:camera", presentation)
        self.assertNotIn("tracking.valid=", presentation)

    def test_provisional_workflow_labels_are_clear(self):
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        engineering_html = (STATIC / "engineering.html").read_text(encoding="utf-8")
        calibration = (STATIC / "js" / "calibration.js").read_text(encoding="utf-8")
        self.assertIn("Gear ratio — encoder turns per full camera turn", engineering)
        self.assertIn("format(degreesPerCount,6)", engineering)
        self.assertIn("per encoder count", engineering)
        self.assertIn("Simulator inputs", engineering_html)
        self.assertIn("Simulator inactive", engineering)
        self.assertIn("Camera + Graphics Preview can use the provisional camera position", calibration)

    def test_engineering_exposes_high_rate_encoder_diagnostics(self):
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        for label in (
            "Requested GPIO event buffer", "Read batch size", "Events/sec", "Peak events/sec",
            "Total movement events", "Confirmed global gaps", "Line sequence gaps",
            "Integrity warning events", "Integrity", "Counts/sec", "Degrees/sec", "Last event age",
        ):
            self.assertIn(label, engineering)

    def test_integrity_ground_and_optional_imu_ui_stay_on_operator_pages(self):
        engineering_html = (STATIC / "engineering.html").read_text(encoding="utf-8")
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        calibration_html = (STATIC / "calibration.html").read_text(encoding="utf-8")
        control_html = (STATIC / "control.html").read_text(encoding="utf-8")
        control = (STATIC / "js" / "control.js").read_text(encoding="utf-8")
        gfx = (STATIC / "gfx.html").read_text(encoding="utf-8")
        self.assertIn('id="trackingIntegrityWarning"', control_html)
        self.assertIn("tracking?.warnings", control)
        self.assertIn("Tracking is still operating", control)
        self.assertNotIn("trackingIntegrityWarning", gfx)
        self.assertIn("Ground plane adjustment", engineering_html)
        self.assertIn('id="groundOffset"', engineering_html)
        self.assertIn("ground_offset_mm", engineering)
        self.assertIn("Optional IMU assistance", engineering_html)
        self.assertIn("IMU-assisted movement calibration", calibration_html)
        self.assertIn("Manual calibration above always remains available", calibration_html)

    def test_prototype_integrity_controls_and_calibration_warning_are_explicit(self):
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        calibration = (STATIC / "js" / "calibration.js").read_text(encoding="utf-8")
        calibration_html = (STATIC / "calibration.html").read_text(encoding="utf-8")
        self.assertIn('data-integrity-policy', engineering)
        self.assertIn('Prototype wiring mode — keep tracking through encoder warnings', engineering)
        self.assertIn('PROTOTYPE TOLERANCE ON', engineering)
        self.assertIn('Lens position is still being tracked, but may be inaccurate', engineering)
        self.assertRegex(engineering, r"positionAxis&&runtime\.referenced&&runtime\.integrity==='SUSPECT'")
        self.assertIn("supportsPrototypePolicy(axis,config.source)&&sc.integrity_policy==='prototype'", engineering)
        self.assertIn("source==='quadrature_gpio'&&runtime.integrity_policy==='prototype'", engineering)
        self.assertIn('prototypeCalibrationWarning', calibration)
        self.assertIn('Prototype encoder tolerance is active', calibration_html)

    def test_linux_rotary_ui_is_distinct_fixed_x4_and_overlay_explicit(self):
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        calibration = (STATIC / "js" / "calibration.js").read_text(encoding="utf-8")
        contract = (STATIC / "js" / "engineering_contract.js").read_text(encoding="utf-8")
        self.assertIn("Raspberry Pi Encoder — Recommended", contract)
        self.assertIn("rotary-encoder", engineering)
        self.assertIn("×4 quarter-period", engineering)
        self.assertIn("device-tree overlay", engineering)
        self.assertIn("SYN_DROPPED", engineering)
        self.assertIn("rotaryEncoder||picoEncoder?' disabled'", engineering)
        self.assertIn("'linux_rotary'", calibration)

    def test_zoom_gpio_ui_uses_raw_position_not_camera_angle_semantics(self):
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        contract = (STATIC / "js" / "engineering_contract.js").read_text(encoding="utf-8")
        self.assertIn("axes:['pan', 'tilt', 'zoom']", contract)
        self.assertIn("Relative lens position", engineering)
        self.assertIn("Set current position as 0", engineering)
        self.assertIn("Clear position reference", engineering)
        self.assertIn("×4 — Full resolution", engineering)
        self.assertIn("Encoder data was lost. Set the lens position again.", engineering)
        self.assertIn("zoomPosition?", engineering)
        self.assertIn("Live FOV endpoints", engineering)
        self.assertIn("Capture position as WIDE", engineering)
        self.assertIn("Save Wide FOV", engineering)
        self.assertIn("Capture position as TIGHT", engineering)
        self.assertIn("Save Tight FOV", engineering)
        self.assertIn("not measured lens truth", engineering)
        self.assertIn("/api/tracking/zoom/fov-points/", engineering)
        self.assertIn("/api/tracking/zoom/lens-fov/", engineering)
        self.assertIn("data-zoom-fov-step", engineering)
        self.assertIn("setZoomFovDraft", engineering)
        self.assertIn("Physical Zoom — Temporary mapping", (ROOT / "app" / "state.py").read_text(encoding="utf-8"))
        renderer = (STATIC / "js" / "render.js").read_text(encoding="utf-8")
        self.assertIn("state.render_camera", renderer)
        self.assertNotIn("zoom_fov", renderer)
        self.assertNotIn("relative_count", renderer)
        zoom_branch = engineering.split("const zoomConfig=", 1)[1].split("return `<article", 1)[0]
        self.assertNotIn("Gear ratio", zoom_branch)
        self.assertNotIn("Angle offset", zoom_branch)
        self.assertNotIn("degreesPerCount", zoom_branch)

    def test_dot_calibration_supports_repeated_observations_and_optional_gfx_overlay(self):
        html = (STATIC / "calibration.html").read_text(encoding="utf-8")
        calibration = (STATIC / "js" / "calibration.js").read_text(encoding="utf-8")
        dot_ui = (STATIC / "js" / "dot_calibration_ui.js").read_text(encoding="utf-8")
        dot_lock = (STATIC / "js" / "dot_lock.js").read_text(encoding="utf-8")
        renderer = (STATIC / "js" / "render.js").read_text(encoding="utf-8")
        gfx = (STATIC / "gfx.html").read_text(encoding="utf-8")
        self.assertIn("Dot Calibration — Repeated Observations", html)
        self.assertIn('id="dotLockCanvas"', html)
        self.assertIn('id="dotOverlayGfx"', html)
        self.assertIn('id="dotGroundGridHere"', html)
        self.assertIn('id="dotGroundGridGfx"', html)
        self.assertIn('id="dotMarkersOnly" type="checkbox" checked', html)
        self.assertIn("Saved gold observations are measurements and never move", html)
        self.assertIn("Save observation (auto-fit)", html)
        self.assertIn("this.state.render_camera", dot_ui)
        self.assertIn("projectModelPoints", dot_ui)
        self.assertIn("modelPointsFromObservation", dot_ui)
        self.assertIn("drawGfxCalibrationOverlay", gfx)
        scene_call = "renderScene(c,presented"
        overlay_call = "drawGfxCalibrationOverlay(c,presented)"
        self.assertIn("const presented=smoother.apply(applyDevelopmentPresentation(state),now)", gfx)
        self.assertIn(scene_call, gfx)
        self.assertIn(overlay_call, gfx)
        self.assertLess(gfx.index(scene_call), gfx.index(overlay_call), "GFX calibration overlay must share the same smoothed presentation frame")
        self.assertIn("state.render_camera||state.camera", dot_lock)
        self.assertIn("overlay.reference_points", dot_lock)
        self.assertIn("drawGroundGrid", renderer)
        self.assertIn("ground_grid_gfx", renderer)
        self.assertIn("projectPoint", dot_lock)
        self.assertNotIn("dotLock", renderer)
        self.assertNotIn("dot-lock", renderer)
        self.assertIn("DotCalibrationUi", calibration)
        self.assertIn("Calibration Quality", html)
        self.assertIn("Test excluding", dot_ui)
        self.assertIn("Vision Calibration (operator-triggered)", html)
        self.assertIn("captureVisionObs", dot_ui)
        self.assertIn("localStorage?.setItem(MARKERS_ONLY_STORAGE_KEY", dot_ui)
        self.assertIn("calibrationViewportPresentation", dot_ui)

    def test_timing_control_is_calibration_only_and_favicons_are_complete(self):
        calibration = (STATIC / "calibration.html").read_text(encoding="utf-8")
        control = (STATIC / "control.html").read_text(encoding="utf-8")
        self.assertIn('id="graphicsDelay"', calibration)
        self.assertIn("Saving…", (STATIC / "js" / "calibration.js").read_text(encoding="utf-8"))
        self.assertNotIn('id="graphicsDelay"', control)
        self.assertIn('id="graphicsDelayReadOnly"', control)
        for page in ("engineering.html", "calibration.html", "control.html", "preview.html", "gfx.html"):
            self.assertIn('rel="icon"', (STATIC / page).read_text(encoding="utf-8"), page)
        for asset in ("favicon.svg", "favicon-16.svg", "favicon.png", "favicon.ico"):
            self.assertGreater((STATIC / asset).stat().st_size, 100)

    def test_operator_workflow_uses_plain_language_without_breaking_control_ids(self):
        engineering_html = (STATIC / "engineering.html").read_text(encoding="utf-8")
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        calibration_html = (STATIC / "calibration.html").read_text(encoding="utf-8")
        calibration = (STATIC / "js" / "calibration.js").read_text(encoding="utf-8")
        control_html = (STATIC / "control.html").read_text(encoding="utf-8")
        preview_html = (STATIC / "preview.html").read_text(encoding="utf-8")
        gfx_html = (STATIC / "gfx.html").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")

        for text in (
            "Setup &amp; System", "Camera Setup", "Open Camera Calibration",
            "Open Graphics Editor", "Camera + Graphics Preview", "Graphics Output",
            "camera video is intentionally not included", "Graphics Output Safety",
            "Camera preview source", "Advanced encoder diagnostics",
            "Set this position as 0°",
        ):
            self.assertIn(text, engineering_html + engineering)
        for text in (
            "Camera Calibration", "1. Calibrate camera movement",
            "Calibrate gear ratio and direction", "How far did the camera move?",
            "2. Measure the camera on the tripod", "Camera position on tripod",
            "3. Place the camera in the venue", "Aim at the 9 calibration points",
            "Advanced / Legacy direction-only calibration",
            "Advanced / Development Tools", "Simulator Input",
        ):
            self.assertIn(text, calibration_html + calibration)
        self.assertIn("Graphics Editor", control_html)
        self.assertIn("Open Camera + Graphics Preview", control_html)
        self.assertIn("Graphics output background", control_html)
        self.assertIn("Camera + Graphics Preview", preview_html)
        self.assertIn("Graphics Output", gfx_html)
        self.assertNotRegex(gfx_html, r"<(?:header|nav|img|video)\b")
        self.assertIn("## First-time camera setup", readme)
        self.assertIn("mark all 9 calibration points", readme)
        self.assertIn("18 angular residuals", readme)
        self.assertIn("eight principal unknowns", readme)
        self.assertNotIn("five-unknown solve", readme)
        self.assertNotIn("Boolean(state.layouts)", engineering)
        self.assertIn("setupGraphics:{label:'Available',status:'ok'}", engineering)
        self.assertIn("setupOutput:state.camera.world_valid||effectiveProvisionalGraphics(state)", engineering)
        self.assertIn("{label:'Waiting',status:'warn'}", engineering)

        for control_id in (
            "trackingAxes", "profileSelect", "allowProvisionalGfx", "previewSource",
            "movementCalibration", "resetDirection", "pan", "tilt", "saveRigGeometry",
            "worldCalibrationSelect", "markTarget", "solveWorld", "graphicsDelay",
            "showMedia", "background",
        ):
            self.assertRegex(engineering_html + calibration_html + control_html, rf'id="{control_id}"')

    def test_engineering_mobile_defaults_keep_essentials_open_and_advanced_tools_collapsed(self):
        html = (STATIC / "engineering.html").read_text(encoding="utf-8")
        source = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        css = (STATIC / "css" / "common.css").read_text(encoding="utf-8")
        for label in (
            "Advanced — Setup profiles", "Advanced — Pico data processing and telemetry",
            "Advanced — Tracking stability diagnostic", "Advanced — Graphics delivery diagnostics",
            "Advanced — Native HDMI prototype", "Advanced — System power",
        ):
            self.assertIn(f"<summary>{label}</summary>", html)
        self.assertNotIn("<details open><summary>Advanced", html)
        self.assertIn("Advanced encoder configuration", source)
        self.assertLess(source.index("${encoder?referenceControls:''}"), source.index("Advanced encoder configuration"))
        self.assertNotIn("backgroundPollMs=", source)
        self.assertIn(".advanced-panel { order:20; }", css)
        self.assertIn("min-height:44px", css)

    def test_state_and_system_payloads_cover_engineering_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            snapshot = StateStore(Path(directory), SilentDebug()).snapshot()
        expected_state = {
            "profiles", "tracking", "camera", "render_camera", "sync",
            "world_calibrations", "engineering", "imu", "zoom_fov", "clients",
        }
        self.assertTrue(expected_state <= snapshot.keys())

        tree = ast.parse((ROOT / "app" / "main.py").read_text(encoding="utf-8"))
        function = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "system_info")
        returned = next(node.value for node in ast.walk(function) if isinstance(node, ast.Return))
        keys = {key.value for key in returned.keys if isinstance(key, ast.Constant)}
        self.assertEqual({
            "product", "version", "hostname", "platform", "python", "machine",
            "uptime_seconds", "data_dir", "debug_enabled", "debug_session",
            "debug_queue", "websocket_clients",
        }, keys)

    def test_field_network_status_is_read_only_and_preflight_is_visible(self):
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        html = (STATIC / "engineering.html").read_text(encoding="utf-8")
        engineering = (STATIC / "js" / "engineering.js").read_text(encoding="utf-8")
        self.assertIn('@app.get("/api/network-status")', main)
        self.assertNotIn('@app.post("/api/network-status")', main)
        self.assertNotIn('@app.patch("/api/network-status")', main)
        self.assertIn("run_in_executor(diagnostic_executor, network_status.status)", main)
        for control_id in ("fieldReadiness", "networkSummary", "networkStatus", "demoPreflight"):
            self.assertIn(f'id="{control_id}"', html)
        self.assertIn("buildDemoPreflight", engineering)
        self.assertIn("Network settings are read-only in Engineering", html)

    def test_synthetic_calibration_side_effect_is_explicit(self):
        html = (STATIC / "calibration.html").read_text(encoding="utf-8")
        self.assertIn("DEVELOPMENT TOOL", html)
        self.assertIn("ACTIVE calibration", html)
        self.assertIn("changes the active camera/world solution", html)
        self.assertIn("separate from Simulator Input", html)

    def test_installers_are_executable_and_restart_rewritten_services(self):
        listing = subprocess.check_output(
            ["git", "ls-files", "-s", "installer/install-dev.sh", "installer/install.sh"],
            cwd=ROOT,
            text=True,
        )
        modes = {line.split()[-1]: line.split()[0] for line in listing.splitlines()}
        self.assertEqual("100755", modes["installer/install-dev.sh"])
        self.assertEqual("100755", modes["installer/install.sh"])
        for name, service in (
            ("install-dev.sh", "kairix-reallines-dev.service"),
            ("install.sh", "kairix-reallines.service"),
        ):
            source = (ROOT / "installer" / name).read_text(encoding="utf-8")
            self.assertIn(f"systemctl restart {service}", source)
            self.assertIn(f"systemctl is-active --quiet {service}", source)
            self.assertIn("gpio,input", source)
        production_service = (ROOT / "installer" / "kairix-reallines.service").read_text(encoding="utf-8")
        self.assertIn("SupplementaryGroups=gpio input", production_service)
        self.assertIn("--ws-per-message-deflate false", production_service)
        self.assertIn("--ws-per-message-deflate false", (ROOT / "installer" / "install-dev.sh").read_text(encoding="utf-8"))

    def test_stable_development_operation_is_reversible_and_never_implicit(self):
        source = (ROOT / "installer" / "kairix-dev-operation-mode").read_text(encoding="utf-8")
        self.assertIn('MODE="${1:-}"', source)
        self.assertIn('if [[ "$MODE" == "stable" ]]', source)
        self.assertIn("--no-proxy-headers", source)
        self.assertIn("--ws-per-message-deflate false", source)
        self.assertIn("--reload", (ROOT / "installer" / "install-dev.sh").read_text(encoding="utf-8"))
        self.assertNotIn("--reload", source.split('if [[ "$MODE" == "stable" ]]', 1)[1].split("else", 1)[0])
        self.assertIn('if [[ "$RESTART" == "--restart" ]]', source)
        self.assertIn("The running service was not interrupted", source)


if __name__ == "__main__":
    unittest.main()
