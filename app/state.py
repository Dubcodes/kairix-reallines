from __future__ import annotations

import asyncio
import json
import math
import os
import re
import struct
import time
import uuid
import zlib
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import WebSocket

from .debug import DebugRecorder
from .history import PoseHistory, PoseSample
from .kinematics import RigGeometryError, camera_position, normalise_rig_offset, rig_geometry_fingerprint
from .tracking import AXES, ENCODER_SOURCES, POSITION_ENCODER_AXES, REQUIRED_AXES, SOURCE_TYPES, TrackingConfigError, acquisition_signature, default_profile, degrees_per_count, map_raw_value, map_referenced_count, merge_axis_update, normalise_axis_config, relative_position_count, tracking_fingerprint
from .world_calibration import CalibrationError, TARGET_POINTS, default_world_calibration, solve_world_calibration, synthetic_observations, target_points, utc_now, validate_target
from .dot_calibration import DotCalibrationError, default_dot_calibration, evaluate_dot_world_solution, review_only_world_eligible, metric_rectangle_model_points, model_points_from_saved_history, normalise_dot_calibration, solve_dot_calibration, solve_dot_world_reference
from .pico_processing import DEFAULT_PICO_PROCESSING, normalise_pico_processing
from .websocket_output import ClientOutput, serialize_message
from .measured_targets import default_measured_targets, normalise_measured_targets, validate_measured_target

DEFAULT_CAMERA = {"source": "simulator", "x": 0.0, "y": 0.0, "z": 1.7, "pan": 0.0, "tilt": -8.0, "roll": 0.0, "fov": 60.0, "height": 1.7, "valid": True, "world_valid": False, "raw_pan": 0, "raw_tilt": 0, "updated_mono": 0.0}
DEFAULT_CALIBRATION = {"pan_direction": None, "tilt_direction": None, "marks": {}}
DEFAULT_ENGINEERING = {"profile_name": "Development Simulator", "debug_enabled": True, "allow_provisional_gfx": False, "graphics_smoothing": "off", "preview_source": "none", "preview_url": "", "input_sources": {"pan": "simulator", "tilt": "simulator", "zoom": "simulator", "focus": "disabled"}}
DEFAULT_SYNC = {"graphics_delay_ms": 0, "history_duration_seconds": 5.0}
DEFAULT_DEVELOPMENT_OVERRIDES = {
    "enabled": False,
    "use_fixed_pose": False,
    "manual_fov_enabled": False,
    "fixed_pose": {"x": 0.0, "y": 0.0, "z": 1.7, "pan": 0.0, "tilt": -8.0,
                   "roll": 0.0, "fov": 60.0},
}


def temporary_zoom_fov(current_count: int, wide_count: int, wide_fov: float, tight_count: int, tight_fov: float, curvature: float = 0.0) -> float:
    """Map a session-relative Zoom count through a clamped focal-length proxy.

    curvature=0 preserves the original two-point focal-proxy interpolation.
    Positive/negative curvature lets repeated Dot observations model the common
    non-linear relationship between a physical zoom ring and focal length.
    """
    values = (float(wide_fov), float(tight_fov))
    if any(not math.isfinite(value) or not 0.0 < value < 180.0 for value in values):
        raise ValueError("Zoom FOV values must be greater than 0 and less than 180 degrees")
    if wide_fov <= tight_fov:
        raise ValueError("Wide FOV must be greater than Tight FOV")
    if int(wide_count) == int(tight_count):
        raise ValueError("Wide and Tight Zoom positions must use different counts")
    position = (int(current_count) - int(wide_count)) / (int(tight_count) - int(wide_count))
    position = max(0.0, min(1.0, position))
    wide_proxy = 1.0 / math.tan(math.radians(float(wide_fov)) / 2.0)
    tight_proxy = 1.0 / math.tan(math.radians(float(tight_fov)) / 2.0)
    curvature = float(curvature)
    if not math.isfinite(curvature) or not -1.0 <= curvature <= 4.0:
        raise ValueError("Zoom curvature must be finite and between -1 and +4")
    live_proxy = wide_proxy + position * (tight_proxy - wide_proxy) + curvature * position * (1.0 - position) * (tight_proxy - wide_proxy)
    if live_proxy <= 1e-9:
        raise ValueError("Zoom curve produces an invalid focal proxy")
    return math.degrees(2.0 * math.atan(1.0 / live_proxy))


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_PNG_BYTES = 10 * 1024 * 1024
ASSET_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 33 or data[:8] != PNG_SIGNATURE:
        raise ValueError("File is not a valid PNG")
    offset, dimensions, ended, has_idat = 8, None, False, False
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        chunk_type = data[offset + 4:offset + 8]
        end = offset + 12 + length
        if end > len(data):
            raise ValueError("PNG is truncated")
        payload = data[offset + 8:offset + 8 + length]
        expected = struct.unpack(">I", data[offset + 8 + length:end])[0]
        if zlib.crc32(chunk_type + payload) & 0xffffffff != expected:
            raise ValueError("PNG chunk checksum is invalid")
        if offset == 8:
            if chunk_type != b"IHDR" or length != 13:
                raise ValueError("PNG IHDR is invalid")
            dimensions = struct.unpack(">II", payload[:8])
        if chunk_type == b"IDAT":
            has_idat = True
        if chunk_type == b"IEND":
            ended = end == len(data)
            break
        offset = end
    if not ended or not has_idat or not dimensions or not all(dimensions):
        raise ValueError("PNG structure is invalid")
    return dimensions


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id() -> str:
    return str(uuid.uuid4())[:8]


def _dot_zoom_solver_identity(mapping: dict[str, Any]) -> dict[str, Any]:
    """Return only Zoom state that can change a saved-view calibration fit."""
    return deepcopy({key: mapping.get(key) for key in ("wide", "tight", "curvature", "active", "reference_id")})


def _demo_scene() -> dict[str, Any]:
    group_id = "home-run"
    items: list[dict[str, Any]] = []
    members: list[str] = []
    for label, y in (("Finish", 0.0), ("50M", 50.0), ("100M", 100.0), ("200M", 200.0)):
        line_id, marker_id = f"demo-{label.lower()}-line", f"demo-{label.lower()}-marker"
        items.extend([
            {"id": line_id, "type": "line", "name": f"{label} Line", "visible": True, "color": "#ffffff", "width": 5, "x1": -5.0, "y1": y, "z1": 0.0, "x2": 5.0, "y2": y, "z2": 0.0},
            {"id": marker_id, "type": "marker", "name": f"{label} Marker", "visible": True, "color": "#ffffff", "size": 0.5, "label": label, "show_label": True, "x": 0.0, "y": y, "z": 0.05},
        ])
        members.extend([line_id, marker_id])
    return {"background": "#00ff00", "groups": [{"id": group_id, "name": "Home Run", "visible": True, "item_ids": members}], "items": items}


class StateStore:
    def __init__(self, data_dir: Path, debug: DebugRecorder) -> None:
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        legacy_engineering_exists = (self.data_dir / "engineering.json").exists()
        self.layouts_dir = self.data_dir / "layouts"
        self.layouts_dir.mkdir(parents=True, exist_ok=True)
        self.profiles_dir = self.data_dir / "profiles"
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self.world_calibrations_dir = self.data_dir / "world_calibrations"
        self.world_calibrations_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir = self.data_dir / "assets"
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        self.debug = debug
        self.camera = deepcopy(DEFAULT_CAMERA)
        self.calibration = self._load("calibration.json", DEFAULT_CALIBRATION)
        self.engineering = self._load("engineering.json", DEFAULT_ENGINEERING)
        try:
            self.pico_processing = normalise_pico_processing(self._load("pico_processing.json", DEFAULT_PICO_PROCESSING))
        except ValueError:
            self.pico_processing = deepcopy(DEFAULT_PICO_PROCESSING)
            self._save("pico_processing.json", self.pico_processing)
        original_engineering = deepcopy(self.engineering)
        self.engineering["allow_provisional_gfx"] = self.engineering.get("allow_provisional_gfx") is True
        self.engineering["preview_source"] = self.engineering.get("preview_source") if self.engineering.get("preview_source") in {"none", "mjpeg", "video"} else "none"
        self.engineering["preview_url"] = str(self.engineering.get("preview_url") or "")
        if self.engineering != original_engineering:
            self._save("engineering.json", self.engineering)
        self.profile_index = self._load_or_migrate_profiles(legacy_engineering_exists)
        self.profile = self._read_profile(self.profile_index["active_id"])
        # Presentation-only development overrides are deliberately session-only.
        # They never change tracking validity, calibration or encoder references.
        self.development_overrides = deepcopy(DEFAULT_DEVELOPMENT_OVERRIDES)
        self.development_overrides["fixed_pose"]["fov"] = float(
            self.profile.get("camera", {}).get("fov", DEFAULT_CAMERA["fov"])
        )
        self._tracking_fingerprint_cache: str | None = None
        self._rig_fingerprint_cache: str | None = None
        self._sync_calibration_from_profile()
        self.world_calibration_index = self._load_or_create_world_calibrations()
        self.world_calibration = self._read_world_calibration(self.world_calibration_index["active_id"])
        try:
            self.measured_targets = normalise_measured_targets(self._load("measured_targets.json", default_measured_targets()))
        except ValueError as exc:
            self.debug.error("measured_targets_load_failed", error=repr(exc))
            self.measured_targets = default_measured_targets()
        self.sync_config = self._normalise_sync_config(self._load("sync.json", DEFAULT_SYNC))
        self.pose_history = PoseHistory(self.sync_config["history_duration_seconds"])
        self._pose_reference_key: tuple[Any, ...] | None = None
        self._last_history_debug_mono = 0.0
        self._last_render_debug_mono = 0.0
        self._last_sync_status: str | None = None
        self.pose_sequence = 0
        self.tracking: dict[str, Any] = {
            "axes": {}, "valid": False, "available": False, "integrity": "UNKNOWN",
            "calibration_confidence": "UNAVAILABLE", "warnings": [],
            "required_axes": list(REQUIRED_AXES),
        }
        self.zoom_lens_profiles: dict[str, Any] = self._load("zoom_lens_profiles.json", {})
        saved_lens = self.zoom_lens_profiles.get(self.profile_index["active_id"]) or {}
        self.zoom_fov_mapping: dict[str, Any] = {
            "wide": None, "tight": None, "curvature": 0.0, "active": False,
            "status": "NOT CALIBRATED", "reference_id": None,
            "fov_source": "Manual / Profile", "live_fov": float(self.profile.get("camera", {}).get("fov", 60.0)),
            "saved_wide_fov": float(saved_lens.get("wide_fov", self.profile.get("camera", {}).get("fov", 60.0))),
            "saved_tight_fov": float(saved_lens.get("tight_fov", 10.0)),
        }
        # Calibration overlay is deliberately session-only and defaults OFF so
        # calibration markers cannot accidentally survive a service restart.
        self.calibration_overlay: dict[str, Any] = {
            "revision": 0,
            "enabled": False, "target_id": None, "editing": False,
            "draft_points": {}, "reference_points": {}, "reference_observation_id": None,
            "selected_marker": None,
            "marker_scale": 2.0, "marker_opacity": 0.95, "marker_wedges": 4,
            "magnifier_enabled": False, "magnifier_scale": 6.0,
            "show_labels": True, "show_vectors": False,
            "ground_grid_calibration": False, "ground_grid_gfx": False,
            "grid_spacing_m": 1.0, "grid_extent_m": 20.0, "grid_major_every": 5,
        }
        self._refresh_tracking_from_profile(initial=True)
        self.clients: set[WebSocket] = set()
        self.client_outputs: dict[WebSocket, ClientOutput] = {}
        self.lock = asyncio.Lock()
        self._dot_solver_semaphore = asyncio.Semaphore(1)
        self.layout_dirty = False
        self.layout_save_error: str | None = None
        self.layout_index = self._load_or_migrate_layouts()
        self.scene = self._read_layout(self.layout_index["active_id"])
        self.imu_service: Any = None
        self.stability_recorder: Any = None
        self.runtime_profiler: Any = None

    def _atomic_write_path(self, path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        try:
            with tmp.open("w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            tmp.replace(path)
        except Exception as exc:
            self.debug.error("persistence_error", path=str(path), error=repr(exc))
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            raise

    def _load(self, filename: str, default: dict[str, Any]) -> dict[str, Any]:
        path = self.data_dir / filename
        if not path.exists():
            self._atomic_write_path(path, default)
            return deepcopy(default)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            self.debug.error("state_load_failed", file=filename, error=repr(exc))
            return deepcopy(default)

    def _save(self, filename: str, data: dict[str, Any]) -> None:
        self._atomic_write_path(self.data_dir / filename, data)

    def _normalise_sync_config(self, value: dict[str, Any]) -> dict[str, Any]:
        try:
            delay = int(value.get("graphics_delay_ms", 0))
            duration = float(value.get("history_duration_seconds", 5.0))
        except (TypeError, ValueError):
            delay, duration = 0, 5.0
        result = {"graphics_delay_ms": max(0, min(2000, delay)), "history_duration_seconds": max(2.1, min(30.0, duration))}
        if result != value:
            self._save("sync.json", result)
        return result

    def _current_pose_reference(self) -> tuple[Any, ...]:
        solution = self.world_calibration.get("solution") or {}
        runtime_references = tuple(
            (axis, self.tracking["axes"].get(axis, {}).get("reference_id"))
            for axis in REQUIRED_AXES
            if self.profile["axes"][axis]["source"] in ENCODER_SOURCES
        )
        zoom_points = tuple(
            (name, point.get("relative_count"), point.get("fov"), point.get("reference_id"))
            for name in ("wide", "tight")
            if (point := self.zoom_fov_mapping.get(name))
        )
        return (
            self.profile_index["active_id"],
            self._tracking_fingerprint(),
            self.world_calibration_index["active_id"],
            bool(self.world_calibration.get("valid")),
            solution.get("solved_at"),
            runtime_references,
            self.profile.get("camera", {}).get("fov"),
            self.profile.get("camera", {}).get("height"),
            self._rig_geometry_fingerprint(),
            zoom_points,
        )

    def _record_pose_sample(self, timestamp: float | None = None) -> None:
        now = time.monotonic() if timestamp is None else float(timestamp)
        if self.pose_history.samples and now <= self.pose_history.samples[-1].timestamp:
            now = self.pose_history.samples[-1].timestamp + 1e-9
        pan = self.tracking["axes"].get("pan", {})
        tilt = self.tracking["axes"].get("tilt", {})
        sample = PoseSample(
            timestamp=now,
            tracking_pan=float(pan.get("value") or 0.0),
            tracking_tilt=float(tilt.get("value") or 0.0),
            pan=float(self.camera.get("pan", 0.0)),
            tilt=float(self.camera.get("tilt", 0.0)),
            x=float(self.camera.get("x", 0.0)),
            y=float(self.camera.get("y", 0.0)),
            z=float(self.camera.get("z", self.camera.get("height", 1.7))),
            roll=float(self.camera.get("roll", 0.0)),
            fov=float(self.camera.get("fov", 60.0)),
            valid=bool(self.camera.get("valid")),
            world_valid=bool(self.camera.get("world_valid")),
            profile_id=self.profile_index["active_id"],
            calibration_id=self.world_calibration_index["active_id"],
        )
        self.pose_history.append(sample)
        if now - self._last_history_debug_mono >= 1.0:
            self._last_history_debug_mono = now
            self.debug.tracking("tracking_history_sampled", samples=len(self.pose_history.samples), timestamp=now, pan=sample.pan, tilt=sample.tilt, valid=sample.valid)

    def _refresh_pose_reference_and_sample(self) -> None:
        reference = self._current_pose_reference()
        if self._pose_reference_key is not None and reference != self._pose_reference_key:
            self.pose_history.reset("tracking reference changed")
            self.debug.tracking("tracking_discontinuity", previous=repr(self._pose_reference_key), current=repr(reference))
            self.debug.tracking("tracking_history_reset", reason="tracking reference changed", generation=self.pose_history.generation)
        self._pose_reference_key = reference
        self._record_pose_sample()
        self.pose_sequence += 1

    def _render_pose_state(self, now: float) -> tuple[dict[str, Any], dict[str, Any]]:
        requested = now - self.sync_config["graphics_delay_ms"] / 1000.0
        if self.sync_config["graphics_delay_ms"] == 0 and self.pose_history.samples:
            requested = self.pose_history.samples[-1].timestamp
        result = self.pose_history.query(requested)
        pose = result.get("pose")
        if pose is None:
            render = deepcopy(self.camera)
            render.update({"valid": False, "world_valid": False, "render_timestamp": requested, "interpolation_status": result["status"]})
        else:
            render = {
                "source": self.camera.get("source"),
                "x": pose["x"], "y": pose["y"], "z": pose["z"], "height": pose["z"],
                "pan": pose["pan"], "tilt": pose["tilt"], "roll": pose["roll"], "fov": pose["fov"],
                "tracking_pan": pose["tracking_pan"], "tracking_tilt": pose["tracking_tilt"],
                "valid": result["status"] == "OK" and pose["valid"],
                "world_valid": result["status"] == "OK" and pose["world_valid"],
                "profile_id": pose["profile_id"], "world_calibration_id": pose["calibration_id"],
                "render_timestamp": pose["timestamp"], "interpolation_status": result["status"],
            }
        stats = self.pose_history.stats(now)
        newest = self.pose_history.samples[-1].timestamp if self.pose_history.samples else None
        effective = (newest - pose["timestamp"]) * 1000.0 if newest is not None and pose is not None else None
        sync = {
            **deepcopy(self.sync_config), **stats,
            "requested_render_age_ms": self.sync_config["graphics_delay_ms"],
            "interpolation": result["status"],
            "interpolation_mode": result.get("mode"),
            "effective_difference_ms": round(max(0.0, effective), 3) if effective is not None else None,
            "before_timestamp": result.get("before"), "after_timestamp": result.get("after"),
        }
        if self.stability_recorder is not None:
            original = render
            render = self.stability_recorder.override_render_pose(render, now)
            if render is not original:
                sync["diagnostic_fixed_pose"] = render.get("source") == "diagnostic_fixed_pose"
                sync["diagnostic_fixed_fov"] = render.get("diagnostic_fixed_fov") is True
        return render, sync

    def _profile_path(self, profile_id: str) -> Path:
        return self.profiles_dir / f"{profile_id}.json"

    def _profile_meta(self, profile_id: str | None = None) -> dict[str, Any] | None:
        wanted = profile_id or self.profile_index["active_id"]
        return next((entry for entry in self.profile_index["profiles"] if entry["id"] == wanted), None)

    def _normalise_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        result = deepcopy(profile)
        result.setdefault("name", "Setup Profile")
        result.setdefault("camera", {})
        result["camera"].setdefault("fov", 60.0)
        result["camera"].setdefault("height", 1.7)
        result["camera"].setdefault("rig_model", "intersecting_pan_tilt_v1")
        try:
            result["camera"]["rig_offset"] = normalise_rig_offset(result["camera"].get("rig_offset"))
        except RigGeometryError as exc:
            self.debug.error("rig_geometry_invalid", error=str(exc))
            result["camera"]["rig_offset"] = normalise_rig_offset(None)
        result.setdefault("calibration", {}).setdefault("marks", {})
        axes = result.setdefault("axes", {})
        for axis in AXES:
            try:
                axes[axis] = normalise_axis_config(axis, axes.get(axis))
            except TrackingConfigError as exc:
                self.debug.error("tracking_config_invalid", axis=axis, error=str(exc))
                axes[axis] = normalise_axis_config(axis, None)
        return result

    def _read_profile(self, profile_id: str) -> dict[str, Any]:
        return self._normalise_profile(json.loads(self._profile_path(profile_id).read_text(encoding="utf-8")))

    def _invalidate_profile_caches(self) -> None:
        self._tracking_fingerprint_cache = None
        self._rig_fingerprint_cache = None

    def _tracking_fingerprint(self) -> str:
        if self._tracking_fingerprint_cache is None:
            self._tracking_fingerprint_cache = tracking_fingerprint(self.profile)
        return self._tracking_fingerprint_cache

    def _rig_geometry_fingerprint(self) -> str:
        if self._rig_fingerprint_cache is None:
            self._rig_fingerprint_cache = rig_geometry_fingerprint(
                self.profile.get("camera", {}).get("rig_offset")
            )
        return self._rig_fingerprint_cache

    def _write_profile_index(self) -> None:
        self._atomic_write_path(self.profiles_dir / "index.json", self.profile_index)

    def _write_active_profile_locked(self) -> None:
        self._invalidate_profile_caches()
        profile_id = self.profile_index["active_id"]
        meta = self._profile_meta(profile_id)
        now = _utc_now()
        self.profile["id"] = profile_id
        self.profile["modified"] = now
        if meta:
            meta["name"] = self.profile["name"]
            meta["modified"] = now
        self._atomic_write_path(self._profile_path(profile_id), self.profile)
        self._write_profile_index()

    def _load_or_migrate_profiles(self, legacy_engineering_exists: bool) -> dict[str, Any]:
        index_path = self.profiles_dir / "index.json"
        if index_path.exists():
            try:
                index = json.loads(index_path.read_text(encoding="utf-8"))
                if index.get("profiles") and any(x["id"] == index.get("active_id") for x in index["profiles"]):
                    return index
            except Exception as exc:
                self.debug.error("state_load_failed", file="profiles/index.json", error=repr(exc))
        profile_id, now = _new_id(), _utc_now()
        profile = default_profile(self.engineering.get("profile_name") or "Development Simulator")
        for axis, source in (self.engineering.get("input_sources") or {}).items():
            if axis in AXES and source in SOURCE_TYPES:
                profile["axes"][axis]["source"] = source
        for axis in ("pan", "tilt"):
            direction = self.calibration.get(f"{axis}_direction")
            if direction in {-1, 1}:
                profile["axes"][axis]["mapping"]["direction"] = direction
                profile["axes"][axis]["mapping"]["direction_learned"] = True
        profile["calibration"]["marks"] = deepcopy(self.calibration.get("marks") or {})
        profile.update({"id": profile_id, "created": now, "modified": now})
        meta = {key: profile[key] for key in ("id", "name", "created", "modified")}
        self._atomic_write_path(self._profile_path(profile_id), profile)
        index = {"active_id": profile_id, "profiles": [meta]}
        self._atomic_write_path(index_path, index)
        self.debug.app("profile_migrated" if legacy_engineering_exists else "profile_created", profile_id=profile_id, name=profile["name"], legacy_preserved=legacy_engineering_exists)
        return index

    def _sync_engineering_compat_locked(self) -> None:
        self.engineering["profile_name"] = self.profile["name"]
        self.engineering["input_sources"] = {axis: self.profile["axes"][axis]["source"] for axis in AXES}
        self._save("engineering.json", self.engineering)

    def _sync_calibration_from_profile(self) -> None:
        self.calibration = {
            "pan_direction": self.profile["axes"]["pan"]["mapping"]["direction"] if self.profile["axes"]["pan"]["mapping"].get("direction_learned") else None,
            "tilt_direction": self.profile["axes"]["tilt"]["mapping"]["direction"] if self.profile["axes"]["tilt"]["mapping"].get("direction_learned") else None,
            "marks": deepcopy(self.profile.get("calibration", {}).get("marks") or {}),
        }

    def _world_calibration_path(self, calibration_id: str) -> Path:
        return self.world_calibrations_dir / f"{calibration_id}.json"

    def _world_calibration_meta(self, calibration_id: str | None = None) -> dict[str, Any] | None:
        wanted = calibration_id or self.world_calibration_index["active_id"]
        return next((entry for entry in self.world_calibration_index["calibrations"] if entry["id"] == wanted), None)

    def _normalise_world_calibration(self, calibration: dict[str, Any]) -> dict[str, Any]:
        profile_id = calibration.get("setup_profile_id") or self.profile_index["active_id"]
        result = default_world_calibration(calibration.get("name") or "World Calibration", profile_id)
        result.update(deepcopy(calibration))
        result["target"] = {**default_world_calibration("", profile_id)["target"], **deepcopy(calibration.get("target") or {})}
        result["target"]["center"] = {**{"x": 0.0, "y": 20.0, "z": 1.0}, **deepcopy((calibration.get("target") or {}).get("center") or {})}
        result["camera_hint"] = {**{"x": 0.0, "y": 0.0, "z": 1.8}, **deepcopy(calibration.get("camera_hint") or {})}
        result["orientation_hint"] = {**{"pan_offset": 0.0, "tilt_offset": 0.0}, **deepcopy(calibration.get("orientation_hint") or {})}
        result["observations"] = deepcopy(calibration.get("observations") or {})
        try:
            result["dot_calibration"] = normalise_dot_calibration(calibration.get("dot_calibration"))
        except DotCalibrationError as exc:
            self.debug.error("dot_calibration_invalid", error=str(exc))
            result["dot_calibration"] = default_dot_calibration()
        try:
            ground_offset = float(calibration.get("ground_offset_mm", 0.0))
            if not math.isfinite(ground_offset) or not -500.0 <= ground_offset <= 500.0:
                raise ValueError
        except (TypeError, ValueError):
            self.debug.error("ground_offset_invalid", value=repr(calibration.get("ground_offset_mm")))
            ground_offset = 0.0
        result["ground_offset_mm"] = ground_offset
        if not calibration.get("tracking_fingerprint"):
            result.update({"valid": False, "status": "TRACKING FINGERPRINT MISSING — SOLVE REQUIRED"})
        if not calibration.get("rig_geometry_fingerprint"):
            result.update({"valid": False, "status": "RIG GEOMETRY FINGERPRINT MISSING — SOLVE REQUIRED"})
        if result.get("current_target") not in TARGET_POINTS:
            result["current_target"] = TARGET_POINTS[0]
        return result

    def _read_world_calibration(self, calibration_id: str) -> dict[str, Any]:
        return self._normalise_world_calibration(json.loads(self._world_calibration_path(calibration_id).read_text(encoding="utf-8")))

    def _load_or_create_world_calibrations(self) -> dict[str, Any]:
        index_path = self.world_calibrations_dir / "index.json"
        if index_path.exists():
            try:
                index = json.loads(index_path.read_text(encoding="utf-8"))
                if index.get("calibrations") and any(item["id"] == index.get("active_id") for item in index["calibrations"]):
                    return index
            except Exception as exc:
                self.debug.error("state_load_failed", file="world_calibrations/index.json", error=repr(exc))
        calibration_id = _new_id()
        calibration = default_world_calibration("Default World Calibration", self.profile_index["active_id"])
        calibration["tracking_fingerprint"] = tracking_fingerprint(self.profile)
        calibration["rig_geometry_fingerprint"] = rig_geometry_fingerprint(self.profile.get("camera", {}).get("rig_offset"))
        calibration["id"] = calibration_id
        meta = {key: calibration[key] for key in ("id", "name", "setup_profile_id", "created", "modified")}
        self._atomic_write_path(self._world_calibration_path(calibration_id), calibration)
        index = {"active_id": calibration_id, "calibrations": [meta]}
        self._atomic_write_path(index_path, index)
        self.debug.app("world_calibration_created", calibration_id=calibration_id, profile_id=calibration["setup_profile_id"])
        return index

    def _write_world_calibration_index(self) -> None:
        self._atomic_write_path(self.world_calibrations_dir / "index.json", self.world_calibration_index)

    def _write_active_world_calibration_locked(self) -> None:
        calibration_id = self.world_calibration_index["active_id"]
        now = utc_now()
        self.world_calibration.update({"id": calibration_id, "modified": now})
        meta = self._world_calibration_meta(calibration_id)
        if meta:
            meta.update({"name": self.world_calibration["name"], "setup_profile_id": self.world_calibration["setup_profile_id"], "modified": now})
        self._atomic_write_path(self._world_calibration_path(calibration_id), self.world_calibration)
        self._write_world_calibration_index()

    def _world_calibration_matches_profile(self) -> bool:
        return self.world_calibration.get("setup_profile_id") == self.profile_index["active_id"]

    def _world_calibration_matches_tracking(self) -> bool:
        return self.world_calibration.get("tracking_fingerprint") == self._tracking_fingerprint()

    def _world_calibration_matches_rig(self) -> bool:
        return self.world_calibration.get("rig_geometry_fingerprint") == self._rig_geometry_fingerprint()

    def _current_tracking_reference_identity(self) -> dict[str, str | None]:
        return {
            axis: self.tracking["axes"].get(axis, {}).get("reference_id")
            for axis in REQUIRED_AXES
            if self.profile["axes"][axis]["source"] in ENCODER_SOURCES
        }

    def _world_calibration_matches_reference(self) -> bool:
        current = self._current_tracking_reference_identity()
        stored = self.world_calibration.get("tracking_reference_identity")
        if not current:
            return stored in (None, {})
        return stored == current and all(current.values())

    def _apply_axis_runtime(self, axis: str, raw: float | None = None, initial: bool = False) -> None:
        config = self.profile["axes"][axis]
        source = config["source"]
        previous = self.tracking["axes"].get(axis, {})
        now = time.monotonic()
        if raw is None:
            raw = previous.get("raw")
        if raw is None and source == "simulator":
            raw = self.camera.get(axis, 0.0) if axis in {"pan", "tilt"} else 0.0
        runtime = {
            "source": source,
            "enabled": source != "disabled",
            "raw": raw,
            "value": None,
            "unit": "deg" if axis in {"pan", "tilt"} else "counts" if axis in POSITION_ENCODER_AXES and source in ENCODER_SOURCES else "normalized",
            "valid": False,
            "health": "DISABLED" if source == "disabled" else "NOT_CONFIGURED",
            "status": "Disabled" if source == "disabled" else f"{source.replace('_', ' ').title()} is not implemented",
            "updated_mono": previous.get("updated_mono", 0.0),
            "update_hz": previous.get("update_hz"),
            "expects_periodic_samples": source == "pico_uart" or source not in {"simulator", "disabled", *ENCODER_SOURCES},
            "availability": "DISABLED" if source == "disabled" else "UNAVAILABLE",
            "integrity": "UNKNOWN",
            "integrity_reason": None,
            "calibration_confidence": "UNAVAILABLE",
            "integrity_policy": config.get("source_config", {}).get("integrity_policy", "strict") if source == "quadrature_gpio" else "strict",
        }
        if source == "simulator":
            try:
                runtime["value"] = map_raw_value(axis, float(raw), config)
                runtime.update({
                    "valid": True, "health": "VALID", "status": "Simulator", "updated_mono": now,
                    "availability": "AVAILABLE", "integrity": "TRUSTED",
                    "calibration_confidence": "TRUSTED",
                })
                previous_time = previous.get("updated_mono", 0.0)
                if previous_time and not initial and now > previous_time:
                    runtime["update_hz"] = round(1.0 / (now - previous_time), 2)
            except (TypeError, ValueError, TrackingConfigError) as exc:
                runtime.update({"health": "ERROR", "status": str(exc)})
                self.debug.error("tracking_mapping_error", axis=axis, error=str(exc))
        elif source in ENCODER_SOURCES:
            source_config = config.get("source_config") or {}
            configured = (
                bool(source_config.get("chip")) and source_config.get("line_a") is not None and source_config.get("line_b") is not None
                if source == "quadrature_gpio" else True
            )
            runtime.update({
                "raw_count": int(previous.get("raw_count", 0)),
                "relative_angle": previous.get("relative_angle"),
                "relative_count": previous.get("relative_count"),
                "referenced": bool(previous.get("referenced", False)),
                "reference_count": previous.get("reference_count"),
                "reference_angle": float(previous.get("reference_angle", 0.0)),
                "reference_id": previous.get("reference_id"),
                "driver_alive": bool(previous.get("driver_alive", False)),
                "configured": configured,
                "diagnostics": deepcopy(previous.get("diagnostics", {})),
                "availability": previous.get("availability", "UNAVAILABLE"),
                "integrity": previous.get("integrity", "UNKNOWN"),
                "integrity_reason": previous.get("integrity_reason"),
                "calibration_confidence": previous.get("calibration_confidence", "UNREFERENCED"),
                "health": "UNCONFIGURED" if not configured else "REFERENCE_REQUIRED",
                "status": "Select a gpiochip and A/B line offsets" if not configured else "Waiting for Pico UART" if source == "pico_uart" else "Waiting for encoder driver",
            })
            if axis in POSITION_ENCODER_AXES:
                runtime.pop("reference_angle", None)
                runtime.pop("relative_angle", None)
            else:
                runtime.pop("relative_count", None)
        self.tracking["axes"][axis] = runtime

    def _refresh_tracking_health(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        for axis, runtime in self.tracking["axes"].items():
            updated = float(runtime.get("updated_mono") or 0.0)
            runtime["age_seconds"] = round(max(0.0, now - updated), 3) if updated else None
            timeout = float(self.profile["axes"][axis].get("source_config", {}).get("stale_timeout_seconds", 0.0))
            if runtime.get("valid") and runtime.get("expects_periodic_samples") and timeout > 0 and runtime["age_seconds"] is not None and runtime["age_seconds"] > timeout:
                runtime.update({"valid": False, "health": "STALE", "status": f"No sample for {runtime['age_seconds']:.3f} seconds"})
        self.tracking["valid"] = all(self.tracking["axes"][axis]["valid"] for axis in REQUIRED_AXES)
        required = [self.tracking["axes"][axis] for axis in REQUIRED_AXES]
        self.tracking["available"] = all(runtime.get("availability") == "AVAILABLE" for runtime in required)
        integrities = {runtime.get("integrity", "UNKNOWN") for runtime in required}
        self.tracking["integrity"] = "SUSPECT" if "SUSPECT" in integrities else "UNKNOWN" if "UNKNOWN" in integrities else "TRUSTED"
        confidences = {runtime.get("calibration_confidence", "UNAVAILABLE") for runtime in required}
        self.tracking["calibration_confidence"] = (
            "UNAVAILABLE" if "UNAVAILABLE" in confidences else
            "UNREFERENCED" if "UNREFERENCED" in confidences else
            "SUSPECT" if "SUSPECT" in confidences else "TRUSTED"
        )
        self.tracking["warnings"] = [
            {
                "axis": axis,
                "reason": self.tracking["axes"][axis].get("integrity_reason") or "Possible encoder count loss",
                "tracking_operating": bool(self.tracking["axes"][axis].get("valid")),
            }
            for axis in REQUIRED_AXES
            if self.tracking["axes"][axis].get("integrity") == "SUSPECT"
        ]

    def _refresh_camera_from_tracking(self, sample: bool = True) -> None:
        tracked: dict[str, float | None] = {}
        for axis in ("pan", "tilt"):
            runtime = self.tracking["axes"][axis]
            tracked[axis] = runtime["value"] if runtime["valid"] else None
            self.camera[f"raw_{axis}"] = runtime["raw"]
        sources = {self.tracking["axes"][axis]["source"] for axis in REQUIRED_AXES}
        self.tracking["valid"] = all(self.tracking["axes"][axis]["valid"] for axis in REQUIRED_AXES)
        profile_match = self._world_calibration_matches_profile()
        fingerprint_match = self._world_calibration_matches_tracking()
        reference_match = self._world_calibration_matches_reference()
        solution = self.world_calibration.get("solution")
        required_referenced = all(self.tracking["axes"][axis].get("source") not in ENCODER_SOURCES or self.tracking["axes"][axis].get("referenced") for axis in REQUIRED_AXES)
        rig_match = self._world_calibration_matches_rig()
        calibration_valid = bool(self.world_calibration.get("valid") and solution and solution.get("solved") and profile_match and fingerprint_match and rig_match and required_referenced and reference_match)
        for axis in ("pan", "tilt"):
            if tracked[axis] is not None:
                offset = float(solution.get(f"{axis}_offset", 0.0)) if calibration_valid else 0.0
                self.camera[f"tracking_{axis}"] = tracked[axis]
                self.camera[axis] = tracked[axis] + offset
        if calibration_valid:
            pivot = solution.get("pivot") or solution["camera"]
            self.camera.update({"roll": solution.get("fixed_roll", 0.0), "fov": solution.get("horizontal_fov", self.camera["fov"])})
        else:
            pivot_height = float(self.profile.get("camera", {}).get("height", self.camera.get("height", 1.7)))
            pivot = {"x": 0.0, "y": 0.0, "z": pivot_height}
            self.camera.update({"roll": 0.0})
        self._refresh_zoom_fov_mapping()
        optical_centre = camera_position(
            pivot,
            float(self.camera.get("pan", 0.0)),
            float(self.camera.get("tilt", 0.0)),
            self.profile.get("camera", {}).get("rig_offset"),
        )
        self.camera.update({**optical_centre, "height": optical_centre["z"], "pivot": deepcopy(pivot)})
        self.camera["source"] = next(iter(sources)) if len(sources) == 1 else "mixed"
        self.camera["valid"] = self.tracking["valid"]
        self.camera["world_valid"] = self.tracking["valid"] and calibration_valid
        self.camera["tracking_integrity"] = self.tracking["integrity"]
        self.camera["calibration_confidence"] = self.tracking["calibration_confidence"]
        self.camera["world_calibration_id"] = self.world_calibration_index["active_id"]
        self.camera["calibration_profile_match"] = profile_match
        self.camera["calibration_fingerprint_match"] = fingerprint_match
        self.camera["calibration_rig_match"] = rig_match
        self.camera["calibration_reference_match"] = reference_match
        self.camera["world_status"] = "VALID" if calibration_valid else "REFERENCE MISMATCH — RECALIBRATE" if not reference_match else "NOT VALID"
        self.camera["updated_mono"] = max((self.tracking["axes"][axis]["updated_mono"] for axis in REQUIRED_AXES), default=0.0)
        if sample:
            if getattr(self, "runtime_profiler", None) is None:
                self._refresh_pose_reference_and_sample()
            else:
                with self.runtime_profiler.measure("pose_history_update"):
                    self._refresh_pose_reference_and_sample()

    def _saved_lens_fovs(self) -> dict[str, float]:
        stored = self.zoom_lens_profiles.get(self.profile_index["active_id"]) or {}
        return {
            "wide_fov": float(stored.get("wide_fov", self.profile.get("camera", {}).get("fov", 60.0))),
            "tight_fov": float(stored.get("tight_fov", 10.0)),
        }

    def _reset_zoom_lens_for_profile(self) -> None:
        saved = self._saved_lens_fovs()
        self.zoom_fov_mapping.update({
            "wide": None, "tight": None, "curvature": 0.0, "active": False,
            "status": "SET ZOOM POSITION AND CAPTURE ENDPOINTS", "reference_id": None,
            "saved_wide_fov": saved["wide_fov"], "saved_tight_fov": saved["tight_fov"],
        })

    def _invalidate_world_for_zoom_change(self) -> None:
        if self.world_calibration.get("valid"):
            self.world_calibration.update({"valid": False, "status": "LENS FOV MAPPING CHANGED — RE-SOLVE WORLD"})
            self._write_active_world_calibration_locked()
            self.pose_history.reset("zoom lens calibration changed")

    async def save_zoom_lens_fov(self, point: str, fov: float) -> dict[str, Any]:
        """Save a lens FOV without changing the physical Zoom reference/count."""
        if point not in {"wide", "tight"}:
            raise ValueError("Zoom endpoint must be wide or tight")
        try:
            fov = float(fov)
        except (TypeError, ValueError) as exc:
            raise ValueError("Zoom FOV must be numeric") from exc
        if not math.isfinite(fov) or not 5.0 <= fov <= 160.0:
            raise ValueError("Zoom FOV must be between 5 and 160 degrees")
        async with self.lock:
            saved = self._saved_lens_fovs()
            saved[f"{point}_fov"] = fov
            if saved["wide_fov"] <= saved["tight_fov"]:
                raise ValueError("Wide FOV must remain greater than Tight FOV")
            self.zoom_lens_profiles[self.profile_index["active_id"]] = saved
            self._save("zoom_lens_profiles.json", self.zoom_lens_profiles)
            self.zoom_fov_mapping[f"saved_{point}_fov"] = fov
            if self.zoom_fov_mapping.get(point):
                old_fov = float(self.zoom_fov_mapping[point]["fov"])
                self.zoom_fov_mapping[point]["fov"] = fov
                if not math.isclose(old_fov, fov, abs_tol=1e-9):
                    self._invalidate_world_for_zoom_change()
            self._refresh_camera_from_tracking()
            result = deepcopy(self.zoom_fov_mapping)
        self.debug.app("zoom_lens_fov_saved", point=point, fov=fov)
        await self.broadcast_state()
        return result

    def _refresh_zoom_fov_mapping(self) -> None:
        manual_fov = float(self.profile.get("camera", {}).get("fov", 60.0))
        zoom = self.tracking["axes"].get("zoom", {})
        current_reference = zoom.get("reference_id") if zoom.get("referenced") else None
        points = [self.zoom_fov_mapping.get(name) for name in ("wide", "tight")]
        stored_references = {point.get("reference_id") for point in points if point}
        if stored_references and (not current_reference or stored_references != {current_reference}):
            self.zoom_fov_mapping.update({
                "wide": None, "tight": None, "curvature": 0.0, "active": False, "reference_id": None,
                "status": "REFERENCE CHANGED — CAPTURE WIDE/TIGHT AGAIN",
            })
        wide, tight = self.zoom_fov_mapping.get("wide"), self.zoom_fov_mapping.get("tight")
        active = bool(
            self.profile["axes"]["zoom"]["source"] in {"quadrature_gpio", "pico_uart"}
            and zoom.get("referenced") and zoom.get("relative_count") is not None
            and wide and tight and wide.get("reference_id") == current_reference == tight.get("reference_id")
        )
        live_fov = manual_fov
        if active:
            live_fov = temporary_zoom_fov(
                int(zoom["relative_count"]), int(wide["relative_count"]), float(wide["fov"]),
                int(tight["relative_count"]), float(tight["fov"]), float(self.zoom_fov_mapping.get("curvature", 0.0)),
            )
            self.zoom_fov_mapping.update({
                "active": True, "status": "LIVE ZOOM ACTIVE", "reference_id": current_reference,
                "fov_source": "Physical Zoom — Temporary mapping", "live_fov": live_fov,
            })
        else:
            status = self.zoom_fov_mapping.get("status", "NOT CALIBRATED")
            if wide and not tight:
                status = "WIDE CAPTURED — CAPTURE TIGHT"
            elif tight and not wide:
                status = "TIGHT CAPTURED — CAPTURE WIDE"
            elif not wide and not tight and not status.startswith("REFERENCE CHANGED"):
                status = "NOT CALIBRATED"
            self.zoom_fov_mapping.update({
                "active": False, "status": status, "reference_id": current_reference,
                "fov_source": "Manual / Profile", "live_fov": manual_fov,
            })
        self.camera["fov"] = live_fov
        self.camera["fov_source"] = self.zoom_fov_mapping["fov_source"]

    async def capture_zoom_fov_point(self, point: str, fov: float) -> dict[str, Any]:
        if point not in {"wide", "tight"}:
            raise ValueError("Zoom FOV point must be wide or tight")
        try:
            fov = float(fov)
        except (TypeError, ValueError) as exc:
            raise ValueError("Zoom FOV must be numeric") from exc
        if not math.isfinite(fov) or not 0.0 < fov < 180.0:
            raise ValueError("Zoom FOV must be greater than 0 and less than 180 degrees")
        async with self.lock:
            zoom = self.tracking["axes"].get("zoom", {})
            if self.profile["axes"]["zoom"]["source"] not in {"quadrature_gpio", "pico_uart"} or not zoom.get("referenced") or zoom.get("relative_count") is None or not zoom.get("reference_id"):
                raise ValueError("Reference the physical Zoom encoder before capturing FOV points")
            candidate = deepcopy(self.zoom_fov_mapping)
            candidate[point] = {
                "relative_count": int(zoom["relative_count"]), "fov": fov,
                "reference_id": str(zoom["reference_id"]),
            }
            candidate["curvature"] = 0.0
            wide, tight = candidate.get("wide"), candidate.get("tight")
            if wide and tight:
                if wide["reference_id"] != tight["reference_id"]:
                    raise ValueError("Wide and Tight Zoom points must use the same encoder reference")
                temporary_zoom_fov(
                    int(wide["relative_count"]), int(wide["relative_count"]), float(wide["fov"]),
                    int(tight["relative_count"]), float(tight["fov"]), float(candidate.get("curvature", 0.0)),
                )
            self.zoom_fov_mapping = candidate
            saved = self._saved_lens_fovs()
            saved[f"{point}_fov"] = fov
            self.zoom_lens_profiles[self.profile_index["active_id"]] = saved
            self._save("zoom_lens_profiles.json", self.zoom_lens_profiles)
            self.zoom_fov_mapping[f"saved_{point}_fov"] = fov
            self._refresh_camera_from_tracking()
            result = deepcopy(self.zoom_fov_mapping)
        await self.broadcast_state()
        return result

    async def update_zoom_fov_point(self, point: str, fov: float) -> dict[str, Any]:
        if point not in {"wide", "tight"}:
            raise ValueError("Zoom FOV point must be wide or tight")
        try:
            fov = float(fov)
        except (TypeError, ValueError) as exc:
            raise ValueError("Zoom FOV must be numeric") from exc
        if not math.isfinite(fov) or not 0.0 < fov < 180.0:
            raise ValueError("Zoom FOV must be greater than 0 and less than 180 degrees")
        async with self.lock:
            candidate = deepcopy(self.zoom_fov_mapping)
            saved = candidate.get(point)
            if not saved:
                raise ValueError(f"Capture the {point.title()} Zoom point before adjusting its FOV")
            zoom = self.tracking["axes"].get("zoom", {})
            if not zoom.get("referenced") or saved.get("reference_id") != zoom.get("reference_id"):
                raise ValueError("Zoom reference changed — capture Wide/Tight again")
            saved["fov"] = fov
            wide, tight = candidate.get("wide"), candidate.get("tight")
            if wide and tight:
                temporary_zoom_fov(
                    int(wide["relative_count"]), int(wide["relative_count"]), float(wide["fov"]),
                    int(tight["relative_count"]), float(tight["fov"]), float(candidate.get("curvature", 0.0)),
                )
            self.zoom_fov_mapping = candidate
            saved = self._saved_lens_fovs()
            saved[f"{point}_fov"] = fov
            self.zoom_lens_profiles[self.profile_index["active_id"]] = saved
            self._save("zoom_lens_profiles.json", self.zoom_lens_profiles)
            self.zoom_fov_mapping[f"saved_{point}_fov"] = fov
            self._refresh_camera_from_tracking()
            result = deepcopy(self.zoom_fov_mapping)
        await self.broadcast_state()
        return result

    def _refresh_tracking_from_profile(self, initial: bool = False) -> None:
        self._invalidate_profile_caches()
        self.camera["fov"] = float(self.profile.get("camera", {}).get("fov", self.camera["fov"]))
        self.camera["height"] = float(self.profile.get("camera", {}).get("height", self.camera["height"]))
        for axis in AXES:
            self._apply_axis_runtime(axis, initial=initial)
        self._refresh_camera_from_tracking()

    def _remap_axis_runtime(self, axis: str) -> None:
        """Apply pure mapping changes without discarding live encoder state."""
        runtime = self.tracking["axes"][axis]
        config = self.profile["axes"][axis]
        raw_count = runtime.get("filtered_count", runtime.get("raw_count"))
        reference_count = runtime.get("reference_count")
        if raw_count is None or not runtime.get("referenced") or reference_count is None or not runtime.get("reference_id"):
            return
        if axis in POSITION_ENCODER_AXES:
            mapped = relative_position_count(config, int(raw_count), int(reference_count))
            runtime.update({"relative_count": mapped, "value": mapped})
        else:
            runtime.update({
                "relative_angle": (int(raw_count) - int(reference_count)) * degrees_per_count(config),
                "value": map_referenced_count(
                    config, int(raw_count), int(reference_count), float(runtime.get("reference_angle", 0.0)),
                ),
            })

    def apply_tracking_samples(self, samples: dict[str, dict[str, Any]], timestamp: float | None = None) -> None:
        """Canonical StateStore boundary for a combined source-manager sample."""
        now = time.monotonic() if timestamp is None else float(timestamp)
        for axis, sample in samples.items():
            if axis not in AXES or self.profile["axes"][axis]["source"] not in ENCODER_SOURCES:
                continue
            runtime = self.tracking["axes"][axis]
            previous_integrity = runtime.get("integrity")
            raw_count = int(sample.get("raw_count", runtime.get("raw_count", 0)))
            mapping_count = int(sample.get("filtered_count", raw_count))
            referenced = bool(sample.get("referenced", False))
            reference_count = sample.get("reference_count")
            reference_angle = float(sample.get("reference_angle", 0.0))
            reference_id = sample.get("reference_id")
            configured = bool(sample.get("configured", False))
            driver_alive = bool(sample.get("driver_alive", False))
            runtime.update({
                "raw": raw_count,
                "raw_count": raw_count,
                "filtered_count": mapping_count,
                "referenced": referenced,
                "reference_count": reference_count,
                "reference_angle": reference_angle,
                "reference_id": reference_id,
                "configured": configured,
                "driver_alive": driver_alive,
                "availability": sample.get("availability", "AVAILABLE" if driver_alive else "UNAVAILABLE"),
                "integrity": sample.get("integrity", "TRUSTED"),
                "integrity_reason": sample.get("integrity_reason"),
                "calibration_confidence": sample.get("calibration_confidence", "UNREFERENCED"),
                "integrity_policy": sample.get("integrity_policy", "strict"),
                "updated_mono": float(sample.get("sample_mono") or 0.0) if self.profile["axes"][axis]["source"] == "pico_uart" else now,
                "diagnostics": {key: deepcopy(value) for key, value in sample.items() if key not in {"axis", "raw_count", "filtered_count", "referenced", "reference_count", "reference_angle", "reference_id", "configured", "driver_alive", "availability", "integrity", "integrity_reason", "integrity_policy", "calibration_confidence", "health", "status"}},
            })
            if axis in POSITION_ENCODER_AXES:
                runtime["relative_count"] = relative_position_count(self.profile["axes"][axis], mapping_count, int(reference_count)) if referenced and reference_count is not None else None
                runtime.pop("relative_angle", None)
                runtime.pop("reference_angle", None)
            else:
                runtime["relative_angle"] = (mapping_count - int(reference_count)) * degrees_per_count(self.profile["axes"][axis]) if referenced and reference_count is not None else None
                runtime.pop("relative_count", None)
            if sample.get("health") == "ERROR":
                runtime.update({"valid": False, "value": None, "health": "ERROR", "status": sample.get("status", "GPIO driver error")})
            elif not configured:
                runtime.update({"valid": False, "value": None, "health": "UNCONFIGURED", "status": sample.get("status", "GPIO is not configured")})
            elif not driver_alive:
                runtime.update({"valid": False, "value": None, "health": "ERROR", "status": sample.get("status", "GPIO driver is not running")})
            elif not referenced or reference_count is None or not reference_id:
                runtime.update({"valid": False, "value": None, "health": "REFERENCE_REQUIRED", "status": sample.get("status", "Set an encoder reference")})
            else:
                mapped_value = (
                    relative_position_count(self.profile["axes"][axis], mapping_count, int(reference_count))
                    if axis in POSITION_ENCODER_AXES else
                    map_referenced_count(self.profile["axes"][axis], mapping_count, int(reference_count), reference_angle)
                )
                runtime.update({
                    "valid": True,
                    "value": mapped_value,
                    "health": "SUSPECT" if runtime["integrity"] == "SUSPECT" else "VALID",
                    "status": sample.get("status", "Referenced"),
                })
            if runtime.get("integrity") != previous_integrity:
                self.debug.tracking(
                    "axis_integrity_changed", axis=axis, before=previous_integrity,
                    after=runtime.get("integrity"), reason=runtime.get("integrity_reason"),
                    tracking_operating=runtime.get("valid"),
                )
        self._refresh_tracking_health(now)
        self._refresh_camera_from_tracking(sample=True)

    def sample_tick(self, samples: dict[str, dict[str, Any]] | None = None, timestamp: float | None = None) -> None:
        now = time.monotonic() if timestamp is None else float(timestamp)
        if samples:
            self.apply_tracking_samples(samples, now)
            return
        self._refresh_tracking_health(now)
        self._refresh_camera_from_tracking(sample=False)
        self._refresh_pose_reference_and_sample()

    def _layout_path(self, layout_id: str) -> Path:
        return self.layouts_dir / f"{layout_id}.json"

    def _normalise_scene(self, scene: dict[str, Any]) -> dict[str, Any]:
        result = deepcopy(scene)
        result.setdefault("background", "#00ff00")
        result.setdefault("groups", [])
        result.setdefault("items", [])
        for item in result["items"]:
            if "ground_attached" not in item:
                if item.get("type") == "line":
                    item["ground_attached"] = abs(float(item.get("z1", 0.0))) <= 0.1 and abs(float(item.get("z2", 0.0))) <= 0.1
                elif item.get("type") == "marker":
                    item["ground_attached"] = abs(float(item.get("z", 0.0))) <= 0.1
                else:
                    item["ground_attached"] = item.get("orientation_preset") == "floor" and abs(float(item.get("z", 0.0))) <= 0.1
            else:
                item["ground_attached"] = item["ground_attached"] is True
            if item.get("type") in {"text", "image"}:
                item.setdefault("orientation_mode", "billboard")
                item.setdefault("orientation_preset", "face_camera" if item["orientation_mode"] == "billboard" else "vertical")
                item.setdefault("yaw_deg", 0.0)
                item.setdefault("pitch_deg", 0.0)
                item.setdefault("roll_deg", 0.0)
            if item.get("type") == "text":
                item.setdefault("world_height_m", 1.0)
            if item.get("type") == "image":
                item.setdefault("width_m", 2.0)
                item.setdefault("height_m", 1.0)
        valid_ids = {item.get("id") for item in result["items"]}
        assigned: set[str] = set()
        for group in result["groups"]:
            group.setdefault("id", _new_id())
            group.setdefault("name", "Group")
            group.setdefault("visible", True)
            members = []
            for item_id in group.get("item_ids", []):
                if item_id in valid_ids and item_id not in assigned:
                    members.append(item_id); assigned.add(item_id)
            group["item_ids"] = members
        return result

    def _read_layout(self, layout_id: str) -> dict[str, Any]:
        path = self._layout_path(layout_id)
        original = json.loads(path.read_text(encoding="utf-8"))
        result = self._normalise_scene(original)
        if result != original:
            self._atomic_write_path(path, result)
        return result

    def _load_or_migrate_layouts(self) -> dict[str, Any]:
        index_path = self.layouts_dir / "index.json"
        if index_path.exists():
            try:
                index = json.loads(index_path.read_text(encoding="utf-8"))
                if index.get("layouts") and any(x["id"] == index.get("active_id") for x in index["layouts"]):
                    return index
            except Exception as exc:
                self.debug.error("state_load_failed", file="layouts/index.json", error=repr(exc))
        legacy_path = self.data_dir / "scene.json"
        migrated = legacy_path.exists()
        if migrated:
            try:
                scene = self._normalise_scene(json.loads(legacy_path.read_text(encoding="utf-8")))
            except Exception as exc:
                self.debug.error("state_load_failed", file="scene.json", error=repr(exc)); scene = _demo_scene(); migrated = False
        else:
            scene = _demo_scene()
        layout_id, now = _new_id(), _utc_now()
        metadata = {"id": layout_id, "name": "Default Layout", "created": now, "modified": now}
        self._atomic_write_path(self._layout_path(layout_id), scene)
        index = {"active_id": layout_id, "layouts": [metadata]}
        self._atomic_write_path(index_path, index)
        self.debug.app("layout_migration" if migrated else "layout_created", layout_id=layout_id, name=metadata["name"], legacy_preserved=migrated)
        return index

    def _layout_meta(self, layout_id: str | None = None) -> dict[str, Any] | None:
        wanted = layout_id or self.layout_index["active_id"]
        return next((entry for entry in self.layout_index["layouts"] if entry["id"] == wanted), None)

    def _write_index(self) -> None:
        self._atomic_write_path(self.layouts_dir / "index.json", self.layout_index)

    def _persist_active_locked(self) -> None:
        try:
            self._atomic_write_path(self._layout_path(self.layout_index["active_id"]), self.scene)
            meta = self._layout_meta()
            if meta:
                meta["modified"] = _utc_now()
            self._write_index()
            self.layout_dirty, self.layout_save_error = False, None
        except Exception as exc:
            self.layout_dirty, self.layout_save_error = True, str(exc)
            raise

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        history_now = now
        if not getattr(self, "external_pose_mode", False):
            self._refresh_tracking_health(now)
            self._refresh_camera_from_tracking(sample=False)
        tracking = deepcopy(self.tracking)
        camera = deepcopy(self.camera)
        render_camera, sync = self._render_pose_state(history_now)
        if sync["interpolation"] != self._last_sync_status:
            event = "history_underrun" if sync["interpolation"] in {"HISTORY_UNDERRUN", "BUFFERING"} else "render_pose_invalid" if sync["interpolation"] == "INVALID" else "render_pose_interpolated"
            self.debug.tracking(event, status=sync["interpolation"], delay_ms=sync["graphics_delay_ms"], samples=sync["sample_count"])
            self._last_sync_status = sync["interpolation"]
        elif sync["interpolation"] == "OK" and history_now - self._last_render_debug_mono >= 1.0:
            self._last_render_debug_mono = history_now
            self.debug.tracking("render_pose_interpolated", mode=sync["interpolation_mode"], delay_ms=sync["graphics_delay_ms"], effective_ms=sync["effective_difference_ms"], pan=render_camera.get("pan"), tilt=render_camera.get("tilt"))
        world = deepcopy(self.world_calibration)
        world["target_points"] = target_points(world["target"])
        reference_match = self._world_calibration_matches_reference()
        rig_match = self._world_calibration_matches_rig()
        if not rig_match and world.get("solution"):
            world["effective_status"] = "RIG GEOMETRY CHANGED — SOLVE REQUIRED"
        elif not reference_match and world.get("solution"):
            world["effective_status"] = "REFERENCE MISMATCH — RECALIBRATE"
        else:
            world["effective_status"] = world.get("status")
        world_state = {"active_id": self.world_calibration_index["active_id"], "items": deepcopy(self.world_calibration_index["calibrations"]), "active": world, "profile_match": self._world_calibration_matches_profile(), "fingerprint_match": self._world_calibration_matches_tracking(), "rig_match": rig_match, "reference_match": reference_match, "tracking_fingerprint": self._tracking_fingerprint(), "rig_geometry_fingerprint": self._rig_geometry_fingerprint(), "tracking_reference_identity": self._current_tracking_reference_identity()}
        transport = {
            "clients": len(self.clients),
            "queued_messages": sum(len(output.critical) + int(output.latest_pose is not None) for output in self.client_outputs.values()),
            "coalesced_poses": sum(output.coalesced_poses for output in self.client_outputs.values()),
            "critical_overflows": sum(output.critical_overflows for output in self.client_outputs.values()),
        }
        measured_targets = deepcopy(self.measured_targets)
        measured_targets["validation"] = {target["id"]: validate_measured_target(target) for target in measured_targets["targets"]}
        engineering = deepcopy(self.engineering)
        engineering["development_overrides"] = deepcopy(self.development_overrides)
        return {"pose_sequence": self.pose_sequence, "pico_controller": self.pico_source_manager.pico_status() if getattr(self, "pico_source_manager", None) else {"connected": False, "enabled_axes": [], "processing_settings": deepcopy(self.pico_processing)}, "camera": camera, "live_camera": deepcopy(camera), "render_camera": render_camera, "sync": sync, "tracking": tracking, "zoom_fov": deepcopy(self.zoom_fov_mapping), "calibration_overlay": deepcopy(self.calibration_overlay), "profiles": {"active_id": self.profile_index["active_id"], "items": deepcopy(self.profile_index["profiles"]), "active": deepcopy(self.profile)}, "world_calibrations": world_state, "measured_targets": measured_targets, "scene": deepcopy(self.scene), "calibration": deepcopy(self.calibration), "engineering": engineering, "imu": self.imu_service.snapshot() if self.imu_service else {"optional": True, "enabled": False, "source": "disabled", "health": "DISABLED", "status": "Optional IMU assistance is off", "proposals": {"pan": None, "tilt": None}, "observations": {"pan": [], "tilt": []}}, "layouts": {"active_id": self.layout_index["active_id"], "items": deepcopy(self.layout_index["layouts"]), "dirty": self.layout_dirty, "save_error": self.layout_save_error}, "clients": len(self.clients), "transport": transport, "server_mono": now}

    def pose_snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        if not getattr(self, "external_pose_mode", False):
            self._refresh_tracking_health(now)
            self._refresh_camera_from_tracking(sample=False)
        render_camera, sync = self._render_pose_state(now)
        compact_axes = {
            axis: {key: deepcopy(runtime.get(key)) for key in ("source", "raw", "raw_count", "filtered_count", "value", "unit", "valid", "health", "status", "age_seconds", "update_hz", "referenced", "reference_count", "reference_angle", "reference_id", "relative_angle", "relative_count", "driver_alive", "availability", "integrity", "integrity_reason", "integrity_policy", "calibration_confidence", "diagnostics") if key in runtime}
            for axis, runtime in self.tracking["axes"].items()
        }
        return {"pose_sequence": self.pose_sequence, "camera": deepcopy(self.camera), "live_camera": deepcopy(self.camera), "render_camera": render_camera, "tracking": {"valid": self.tracking["valid"], "available": self.tracking["available"], "integrity": self.tracking["integrity"], "handoff": deepcopy(self.tracking.get("handoff", {})), "calibration_confidence": self.tracking["calibration_confidence"], "warnings": deepcopy(self.tracking["warnings"]), "axes": compact_axes}, "zoom_fov": deepcopy(self.zoom_fov_mapping), "sync": sync, "server_mono": now}

    async def broadcast(self, message: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        serialized: str | None = None
        if self.client_outputs:
            message_type = str(message.get("type") or "unknown")
            if self.runtime_profiler is None:
                serialized = serialize_message(message)
            else:
                with self.runtime_profiler.measure(f"websocket_{message_type}_shared_serialization"):
                    serialized = serialize_message(message)
        for client in list(self.clients):
            output = self.client_outputs.get(client)
            if output is not None:
                if not output.enqueue(message, serialized):
                    dead.append(client)
                continue
            try:
                await client.send_json(message)
            except Exception:
                dead.append(client)
        for client in dead:
            await self.unregister_websocket(client)

    def register_websocket(self, client: WebSocket) -> ClientOutput:
        self.clients.add(client)
        async def failed(exc: Exception) -> None:
            self.debug.error("websocket_sender_error", error=repr(exc))
            self.clients.discard(client)
            self.client_outputs.pop(client, None)
        output = ClientOutput(client, failed, profiler=self.runtime_profiler)
        self.client_outputs[client] = output
        output.start()
        return output

    async def unregister_websocket(self, client: WebSocket) -> None:
        self.clients.discard(client)
        output = self.client_outputs.pop(client, None)
        if output is not None:
            await output.stop()

    async def broadcast_state(self) -> None:
        if getattr(self, "external_pose_mode", False):
            from .tracking_proxy import configuration
            # Low-frequency, acknowledged config sync, never in the 200 Hz producer.
            # Protect a pending operator Zoom edit from an older owner snapshot
            # while its new configuration token is being acknowledged.
            self._dedicated_config_syncing = getattr(self, "_dedicated_config_syncing", 0) + 1
            try:
                config = configuration(self)
                await asyncio.to_thread(self.pico_source_manager.sync_configuration, config)
            finally:
                self._dedicated_config_syncing -= 1
        if self.runtime_profiler is None:
            snapshot = self.snapshot()
        else:
            with self.runtime_profiler.measure("full_state_snapshot"):
                snapshot = self.snapshot()
        await self.broadcast({"type": "state", "data": snapshot})

    async def broadcast_pose(self) -> None:
        pose = self.pose_snapshot()
        if self.stability_recorder is not None:
            transport = {
                "clients": len(self.clients),
                "queued_messages": sum(len(output.critical) + int(output.latest_pose is not None) for output in self.client_outputs.values()),
                "coalesced_poses": sum(output.coalesced_poses for output in self.client_outputs.values()),
                "critical_overflows": sum(output.critical_overflows for output in self.client_outputs.values()),
            }
            self.stability_recorder.record_publication(time.monotonic(), pose, transport, {
                "world_calibration_id": self.world_calibration_index["active_id"],
                "world_valid": bool(self.world_calibration.get("valid")),
                "fov_source": self.zoom_fov_mapping.get("fov_source"),
                "live_fov": self.zoom_fov_mapping.get("live_fov"),
                "overlay_revision": self.calibration_overlay.get("revision"),
                "overlay_target_id": self.calibration_overlay.get("target_id"),
                "reference_observation_id": self.calibration_overlay.get("reference_observation_id"),
                # Keep the live publication path copy-free. The recorder snapshots
                # this mutable context only if a capture is actually active.
                "reference_points": self.calibration_overlay.get("reference_points") or {},
                "selected_marker": self.calibration_overlay.get("selected_marker"),
                "editing": bool(self.calibration_overlay.get("editing")),
            })
        await self.broadcast({"type": "pose", "data": pose})

    async def update_engineering_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        unknown = set(values) - {"allow_provisional_gfx", "graphics_smoothing", "preview_source", "preview_url"}
        if unknown:
            raise ValueError(f"Unknown Engineering setting: {sorted(unknown)[0]}")
        if "allow_provisional_gfx" in values and not isinstance(values["allow_provisional_gfx"], bool):
            raise ValueError("allow_provisional_gfx must be boolean")
        if "graphics_smoothing" in values and values["graphics_smoothing"] not in {"off", "light", "medium", "strong"}:
            raise ValueError("graphics_smoothing must be off, light, medium or strong")
        if "preview_source" in values and values["preview_source"] not in {"none", "mjpeg", "video"}:
            raise ValueError("preview_source must be none, mjpeg or video")
        if "preview_url" in values:
            if not isinstance(values["preview_url"], str) or len(values["preview_url"]) > 2048:
                raise ValueError("preview_url must be a string of at most 2048 characters")
            url = values["preview_url"].strip()
            if url and not url.lower().startswith(("http://", "https://")):
                raise ValueError("preview_url must use http:// or https://")
            values = {**values, "preview_url": url}
        async with self.lock:
            self.engineering.update(values)
            self._save("engineering.json", self.engineering)
            result = deepcopy(self.engineering)
        self.debug.app("engineering_settings_updated", allow_provisional_gfx=result["allow_provisional_gfx"], preview_source=result["preview_source"])
        await self.broadcast_state()
        return result

    async def update_development_overrides(self, values: dict[str, Any], *, reset: bool = False) -> dict[str, Any]:
        if reset:
            candidate = deepcopy(DEFAULT_DEVELOPMENT_OVERRIDES)
            candidate["fixed_pose"]["fov"] = float(self.profile.get("camera", {}).get("fov", 60.0))
        else:
            unknown = set(values) - {"enabled", "allow_provisional_gfx", "use_fixed_pose", "manual_fov_enabled", "fixed_pose"}
            if unknown:
                raise ValueError(f"Unknown development override: {sorted(unknown)[0]}")
            candidate = deepcopy(self.development_overrides)
            for key in ("enabled", "use_fixed_pose", "manual_fov_enabled"):
                if key in values:
                    if not isinstance(values[key], bool):
                        raise ValueError(f"{key} must be boolean")
                    candidate[key] = values[key]
            if "allow_provisional_gfx" in values and not isinstance(values["allow_provisional_gfx"], bool):
                raise ValueError("allow_provisional_gfx must be boolean")
            if "fixed_pose" in values:
                pose = values["fixed_pose"]
                if not isinstance(pose, dict):
                    raise ValueError("fixed_pose must be an object")
                unknown_pose = set(pose) - {"x", "y", "z", "pan", "tilt", "roll", "fov"}
                if unknown_pose:
                    raise ValueError(f"Unknown fixed-pose field: {sorted(unknown_pose)[0]}")
                limits = {
                    "x": (-10000.0, 10000.0), "y": (-10000.0, 10000.0),
                    "z": (-100.0, 1000.0), "pan": (-3600.0, 3600.0),
                    "tilt": (-180.0, 180.0), "roll": (-360.0, 360.0),
                    "fov": (0.01, 179.99),
                }
                fixed = deepcopy(candidate["fixed_pose"])
                for key, value in pose.items():
                    if isinstance(value, bool):
                        raise ValueError(f"fixed_pose.{key} must be a finite number")
                    try:
                        number = float(value)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"fixed_pose.{key} must be a finite number") from exc
                    low, high = limits[key]
                    if not math.isfinite(number) or not low <= number <= high:
                        raise ValueError(f"fixed_pose.{key} must be finite and between {low:g} and {high:g}")
                    fixed[key] = number
                candidate["fixed_pose"] = fixed
        async with self.lock:
            self.development_overrides = candidate
            if reset or "allow_provisional_gfx" in values:
                self.engineering["allow_provisional_gfx"] = False if reset else values["allow_provisional_gfx"]
                self._save("engineering.json", self.engineering)
            result = deepcopy(candidate)
        self.debug.app("development_overrides_updated", enabled=result["enabled"],
                       use_fixed_pose=result["use_fixed_pose"],
                       manual_fov_enabled=result["manual_fov_enabled"], reset=reset)
        await self.broadcast_state()
        return result

    async def update_pico_processing(self, values: dict[str, Any]) -> dict[str, Any]:
        candidate = normalise_pico_processing({**self.pico_processing, **values})
        async with self.lock:
            self.pico_processing = candidate
            self._save("pico_processing.json", candidate)
        manager = getattr(self, "pico_source_manager", None)
        if manager is not None:
            manager.configure_pico_processing(candidate)
        self.debug.app("pico_processing_updated", **candidate)
        await self.broadcast_state()
        return deepcopy(candidate)

    async def update_measured_targets(self, values: dict[str, Any]) -> dict[str, Any]:
        candidate = normalise_measured_targets(values)
        validations = {target["id"]: validate_measured_target(target) for target in candidate["targets"]}
        async with self.lock:
            self.measured_targets = candidate
            self._save("measured_targets.json", candidate)
        self.debug.app("measured_targets_updated", targets=len(candidate["targets"]))
        await self.broadcast_state()
        result = deepcopy(candidate)
        result["validation"] = validations
        return result

    async def update_calibration_overlay(self, values: dict[str, Any]) -> dict[str, Any]:
        unknown = set(values) - {
            "request_revision",
            "enabled", "target_id", "editing", "draft_points", "reference_points", "reference_observation_id",
            "selected_marker", "marker_scale", "marker_opacity", "marker_wedges",
            "magnifier_enabled", "magnifier_scale", "show_labels", "show_vectors",
            "ground_grid_calibration", "ground_grid_gfx", "grid_spacing_m", "grid_extent_m", "grid_major_every",
        }
        if unknown:
            raise ValueError(f"Unknown calibration overlay setting: {sorted(unknown)[0]}")
        requested_revision = values.get("request_revision")
        if requested_revision is not None:
            if not isinstance(requested_revision, int) or isinstance(requested_revision, bool) or requested_revision < 1:
                raise ValueError("Calibration overlay request revision must be a positive integer")
            if requested_revision <= int(self.calibration_overlay.get("revision", 0)):
                return deepcopy(self.calibration_overlay)
        candidate = deepcopy(self.calibration_overlay)
        candidate["revision"] = (requested_revision if requested_revision is not None
                                 else int(candidate.get("revision", 0)) + 1)
        if "enabled" in values:
            candidate["enabled"] = bool(values["enabled"])
        if "target_id" in values:
            candidate["target_id"] = None if values["target_id"] is None else str(values["target_id"])
        if "editing" in values:
            candidate["editing"] = bool(values["editing"])
        if "selected_marker" in values:
            candidate["selected_marker"] = None if values["selected_marker"] is None else str(values["selected_marker"])
        if "marker_scale" in values:
            scale = float(values["marker_scale"])
            if not math.isfinite(scale) or not 0.75 <= scale <= 4.0:
                raise ValueError("Calibration overlay marker_scale must be between 0.75 and 4.0")
            candidate["marker_scale"] = scale
        if "marker_opacity" in values:
            opacity = float(values["marker_opacity"])
            if not math.isfinite(opacity) or not 0.1 <= opacity <= 1.0:
                raise ValueError("Calibration overlay marker_opacity must be between 0.1 and 1.0")
            candidate["marker_opacity"] = opacity
        if "marker_wedges" in values:
            wedges = int(values["marker_wedges"])
            if wedges not in {3, 4}:
                raise ValueError("Calibration overlay marker_wedges must be 3 or 4")
            candidate["marker_wedges"] = wedges
        if "magnifier_enabled" in values:
            candidate["magnifier_enabled"] = bool(values["magnifier_enabled"])
        if "magnifier_scale" in values:
            magnification = float(values["magnifier_scale"])
            if not math.isfinite(magnification) or not 2.0 <= magnification <= 16.0:
                raise ValueError("Calibration overlay magnifier_scale must be between 2 and 16")
            candidate["magnifier_scale"] = magnification
        if "show_labels" in values:
            candidate["show_labels"] = bool(values["show_labels"])
        if "show_vectors" in values:
            candidate["show_vectors"] = bool(values["show_vectors"])
        for field in ("ground_grid_calibration", "ground_grid_gfx"):
            if field in values:
                candidate[field] = bool(values[field])
        if "grid_spacing_m" in values:
            spacing = float(values["grid_spacing_m"])
            if not math.isfinite(spacing) or not 0.1 <= spacing <= 10.0:
                raise ValueError("Calibration grid spacing must be between 0.1 and 10 m")
            candidate["grid_spacing_m"] = spacing
        if "grid_extent_m" in values:
            extent = float(values["grid_extent_m"])
            if not math.isfinite(extent) or not 2.0 <= extent <= 100.0:
                raise ValueError("Calibration grid extent must be between 2 and 100 m")
            candidate["grid_extent_m"] = extent
        if "grid_major_every" in values:
            major = int(values["grid_major_every"])
            if not 2 <= major <= 20:
                raise ValueError("Calibration grid major interval must be between 2 and 20")
            candidate["grid_major_every"] = major
        if "reference_observation_id" in values:
            candidate["reference_observation_id"] = None if values["reference_observation_id"] is None else str(values["reference_observation_id"])
        if "draft_points" in values:
            raw = values["draft_points"] or {}
            if not isinstance(raw, dict) or len(raw) > 20:
                raise ValueError("Calibration overlay supports at most 20 draft points")
            points = {}
            for marker_id, point in raw.items():
                if not isinstance(point, dict):
                    continue
                x, y = float(point.get("x")), float(point.get("y"))
                if not math.isfinite(x) or not math.isfinite(y) or not -0.25 <= x <= 1.25 or not -0.25 <= y <= 1.25:
                    raise ValueError("Calibration overlay point is outside the supported viewport")
                points[str(marker_id)] = {"x": x, "y": y}
            candidate["draft_points"] = points
        if "reference_points" in values:
            raw = values["reference_points"] or {}
            if not isinstance(raw, dict) or len(raw) > 20:
                raise ValueError("Calibration overlay supports at most 20 reference points")
            points = {}
            for marker_id, point in raw.items():
                if not isinstance(point, dict):
                    continue
                x, y = float(point.get("x")), float(point.get("y"))
                if not math.isfinite(x) or not math.isfinite(y) or not -0.25 <= x <= 1.25 or not -0.25 <= y <= 1.25:
                    raise ValueError("Calibration overlay reference point is outside the supported viewport")
                points[str(marker_id)] = {"x": x, "y": y}
            candidate["reference_points"] = points
        accepted = True
        async with self.lock:
            if (requested_revision is not None
                    and requested_revision <= int(self.calibration_overlay.get("revision", 0))):
                accepted = False
                result = deepcopy(self.calibration_overlay)
            else:
                self.calibration_overlay = candidate
                result = deepcopy(candidate)
        # Marker drags can arrive at pointer-event rate. Send only the overlay
        # payload instead of repeatedly constructing and queueing full state.
        if accepted:
            await self.broadcast({"type": "calibration_overlay", "data": result})
        return result

    async def update_dot_calibration(self, values: dict[str, Any]) -> dict[str, Any]:
        candidate = normalise_dot_calibration(values)
        async with self.lock:
            old = normalise_dot_calibration(self.world_calibration.get("dot_calibration"))
            input_fields = ("id", "type", "approx_distance_m", "width_m", "height_m", "bottom_height_m", "edge_midpoints", "markers", "observations", "model_points")
            old_input = [{k: t.get(k) for k in input_fields} for t in old["targets"]]
            new_input = [{k: t.get(k) for k in input_fields} for t in candidate["targets"]]
            if old_input != new_input:
                candidate["last_solution"] = None
                candidate["world_candidate"] = None
            else:
                # A client must not install a fabricated or stale solver result.
                # Preserve only results generated by the backend itself.
                candidate["last_solution"] = deepcopy(old.get("last_solution"))
                candidate["world_candidate"] = deepcopy(old.get("world_candidate"))
            self.world_calibration["dot_calibration"] = candidate
            self._write_active_world_calibration_locked()
            result = deepcopy(candidate)
        self.debug.app("dot_calibration_updated", calibration_id=self.world_calibration_index["active_id"], targets=len(candidate.get("targets") or []))
        await self.broadcast_state()
        return result

    async def solve_dot_calibration(self) -> dict[str, Any]:
        async with self.lock:
            dot_data = normalise_dot_calibration(self.world_calibration.get("dot_calibration"))
            current_refs = {axis: self.tracking["axes"].get(axis, {}).get("reference_id") for axis in ("pan", "tilt", "zoom")}
            for target in dot_data.get("targets") or []:
                for observation in target.get("observations") or []:
                    stored = observation.get("references") or {}
                    for axis in ("pan", "tilt"):
                        if stored.get(axis) != current_refs.get(axis):
                            raise DotCalibrationError(f"{target['name']} contains {axis.title()} observations from an older encoder reference — clear observations and realign the saved target")
                    if stored.get("zoom") is not None and stored.get("zoom") != current_refs.get("zoom"):
                        raise DotCalibrationError(f"{target['name']} contains Zoom observations from an older encoder reference — clear observations and realign the saved target")
            captured_profile_id = self.profile_index["active_id"]
            captured_calibration_id = self.world_calibration_index["active_id"]
            captured_profile = deepcopy(self.profile)
            captured_zoom = deepcopy(self.zoom_fov_mapping)
            captured_zoom_identity = _dot_zoom_solver_identity(captured_zoom)
        async with self._dot_solver_semaphore:
            solution = await asyncio.to_thread(solve_dot_calibration, captured_profile, dot_data, captured_zoom)
        async with self.lock:
            latest_refs = {axis: self.tracking["axes"].get(axis, {}).get("reference_id") for axis in ("pan", "tilt", "zoom")}
            latest_dot_data = normalise_dot_calibration(self.world_calibration.get("dot_calibration"))
            if (self.profile_index["active_id"] != captured_profile_id
                or self.world_calibration_index["active_id"] != captured_calibration_id
                or self.profile != captured_profile
                or _dot_zoom_solver_identity(self.zoom_fov_mapping) != captured_zoom_identity
                or latest_dot_data != dot_data
                or latest_refs != current_refs):
                raise DotCalibrationError("Calibration changed while solving — result discarded; calculate again")
            solution["solve_context"] = {
                "references": deepcopy(current_refs),
                "pan_ratio": float(captured_profile["axes"]["pan"]["mapping"]["encoder_revs_per_camera_rev"]),
                "tilt_ratio": float(captured_profile["axes"]["tilt"]["mapping"]["encoder_revs_per_camera_rev"]),
                "horizontal_fov": float(captured_profile.get("camera", {}).get("fov", 60.0)),
                "zoom_curvature": float(captured_zoom.get("curvature", 0.0)),
            }
            # Calculating a refinement must not change the active projection.
            # The proposed target model was built using the proposed gearing /
            # Zoom curve, so keep it inside last_solution until the operator
            # explicitly applies that proposal.
            dot_data["last_solution"] = solution
            self.world_calibration["dot_calibration"] = dot_data
            self._write_active_world_calibration_locked()
            result = deepcopy(solution)
        self.debug.app("dot_calibration_solved", rms_before=result.get("rms_before_px"), rms_after=result.get("rms_after_px"), points=result.get("matched_points"))
        await self.broadcast_state()
        return result

    async def preview_dot_world_reference(self, target_id: str | None = None) -> dict[str, Any]:
        """Recompute a candidate in a worker thread; never mutate the live pose.

        Persist only if observations, reference IDs and profile are unchanged
        since the snapshot. Tracking and web sockets are not blocked by fitting.
        """
        if not self.tracking["valid"]:
            raise DotCalibrationError("Valid Pan and Tilt tracking is required to preview the venue/world")
        async with self.lock:
            dot_data = normalise_dot_calibration(self.world_calibration.get("dot_calibration"))
            target = next((t for t in dot_data["targets"] if t["id"] == (target_id or dot_data.get("active_target_id"))), None)
            if target is None:
                raise DotCalibrationError("Select a Dot calibration target first")
            refs = {axis: self.tracking["axes"].get(axis, {}).get("reference_id") for axis in ("pan", "tilt", "zoom")}
            for observation in target.get("observations") or []:
                saved = observation.get("references") or {}
                for axis in ("pan", "tilt"):
                    if saved.get(axis) != refs.get(axis):
                        raise DotCalibrationError("Old encoder reference in observations — refresh or remove the incompatible observations")
                if saved.get("zoom") is not None and saved.get("zoom") != refs.get("zoom"):
                    raise DotCalibrationError("Old Zoom encoder reference in observations — refresh or remove the incompatible observations")
            captured_profile = deepcopy(self.profile)
            captured_zoom = deepcopy(self.zoom_fov_mapping)
            target_snapshot = deepcopy(target)
        result = await asyncio.to_thread(solve_dot_world_reference, captured_profile, dot_data, captured_zoom, target_id=target["id"])
        solution = result["solution"]
        rms = float(solution.get("rms_pixel_error", float("inf")))
        maximum = float(solution.get("max_pixel_error", float("inf")))
        good = bool(solution.get("converged") and math.isfinite(rms) and rms <= 6.0 and maximum <= 18.0)
        active_fit = None
        active_solution = self.world_calibration.get("solution") or {}
        # A three-view accepted RMS is not comparable to a five-view candidate
        # until BOTH models are evaluated against those same five views.
        if (self.world_calibration.get("valid") and active_solution.get("target_source") == target["id"]
                and self.world_calibration.get("target") == result["target"]):
            try:
                active_fit = evaluate_dot_world_solution(
                    captured_profile, dot_data, captured_zoom, target["id"], active_solution
                )
            except (DotCalibrationError, ValueError, TypeError):
                active_fit = None
        candidate_fit = evaluate_dot_world_solution(
            captured_profile, dot_data, captured_zoom, target["id"], solution
        )
        review_eligible = review_only_world_eligible(solution, active_fit) and not good
        candidate = {
            "target_id": target["id"], "observation_ids": [obs["id"] for obs in target_snapshot.get("observations") or []],
            "references": refs, "tracking_fingerprint": tracking_fingerprint(captured_profile),
            "rig_geometry_fingerprint": rig_geometry_fingerprint(captured_profile.get("camera", {}).get("rig_offset")),
            "valid": good, "precision_ready": bool(solution.get("precision_ready")),
            "rms_pixel_error": rms, "max_pixel_error": maximum,
            "view_count": solution.get("view_count"), "quality": solution.get("quality"),
            "calculated_at": solution.get("solved_at"),
            "current_fit": active_fit,
            "candidate_views": candidate_fit["views"],
            "improvement_px": (active_fit["rms_pixel_error"] - rms) if active_fit else None,
            "review_only_eligible": review_eligible,
            "acceptance_limit_rms_px": 6.0,
            "acceptance_limit_worst_px": 18.0,
        }
        async with self.lock:
            latest = normalise_dot_calibration(self.world_calibration.get("dot_calibration"))
            now_target = next((t for t in latest["targets"] if t["id"] == candidate["target_id"]), None)
            now_refs = {axis: self.tracking["axes"].get(axis, {}).get("reference_id") for axis in ("pan", "tilt", "zoom")}
            if now_target != target_snapshot or now_refs != refs or self.profile != captured_profile or self.zoom_fov_mapping != captured_zoom:
                raise DotCalibrationError("Calibration changed while solving — latest candidate discarded; save or recalculate again")
            latest["world_candidate"] = candidate
            self.world_calibration["dot_calibration"] = latest
            self._write_active_world_calibration_locked()
        self.debug.app("dot_world_preview_solved", target_id=candidate["target_id"], rms_px=rms, valid=good)
        await self.broadcast_state()
        return candidate

    async def dot_calibration_quality(
        self, target_id: str | None = None, *, observation_id: str | None = None,
        marker_id: str | None = None,
    ) -> dict[str, Any]:
        """Calculate review-only residuals, optionally testing one exclusion.

        Work is performed against deep-copied inputs in a worker thread. The
        saved observations, accepted world solution and live camera are never
        changed by this diagnostic.
        """
        async with self.lock:
            dot_data = normalise_dot_calibration(self.world_calibration.get("dot_calibration"))
            chosen = target_id or dot_data.get("active_target_id")
            target = next((item for item in dot_data["targets"] if item["id"] == chosen), None)
            if target is None:
                raise DotCalibrationError("Select a measured rectangle target first")
            captured_profile = deepcopy(self.profile)
            captured_zoom = deepcopy(self.zoom_fov_mapping)
            accepted = deepcopy(self.world_calibration.get("solution") or {})
            if accepted.get("target_source") != target["id"]:
                accepted = None

        def calculate() -> dict[str, Any]:
            baseline_result = ({"solution": accepted} if accepted else solve_dot_world_reference(
                captured_profile, dot_data, captured_zoom, target_id=target["id"]
            ))
            baseline = evaluate_dot_world_solution(
                captured_profile, dot_data, captured_zoom, target["id"], baseline_result["solution"]
            )
            response: dict[str, Any] = {
                "target_id": target["id"], "baseline": baseline,
                "review_only": True, "mutated": False, "exclusion": None,
            }
            if not observation_id:
                return response

            candidate_data = deepcopy(dot_data)
            candidate_target = next(item for item in candidate_data["targets"] if item["id"] == target["id"])
            candidate_observation = next(
                (item for item in candidate_target["observations"] if item["id"] == observation_id), None
            )
            if candidate_observation is None:
                raise DotCalibrationError("The selected observation no longer exists")
            kind = "observation"
            if marker_id:
                if marker_id not in candidate_observation["points"]:
                    raise DotCalibrationError("The selected marker no longer exists in that observation")
                del candidate_observation["points"][marker_id]
                kind = "marker"
            else:
                candidate_target["observations"] = [
                    item for item in candidate_target["observations"] if item["id"] != observation_id
                ]
            candidate_result = solve_dot_world_reference(
                captured_profile, candidate_data, captured_zoom, target_id=target["id"]
            )
            training = evaluate_dot_world_solution(
                captured_profile, candidate_data, captured_zoom, target["id"], candidate_result["solution"]
            )
            held_out = evaluate_dot_world_solution(
                captured_profile, dot_data, captured_zoom, target["id"], candidate_result["solution"]
            )
            response["exclusion"] = {
                "kind": kind, "observation_id": observation_id, "marker_id": marker_id,
                "training_fit": training, "all_observations_fit": held_out,
                "baseline_rms_px": baseline["rms_pixel_error"],
                "all_observations_rms_px": held_out["rms_pixel_error"],
                "all_observations_improvement_px": baseline["rms_pixel_error"] - held_out["rms_pixel_error"],
                "supports_exclusion": held_out["rms_pixel_error"] + 0.25 < baseline["rms_pixel_error"],
            }
            return response

        result = await asyncio.to_thread(calculate)
        self.debug.app(
            "dot_calibration_quality_review", target_id=target["id"],
            observation_id=observation_id, marker_id=marker_id,
        )
        return result

    async def apply_dot_calibration_solution(self) -> dict[str, Any]:
        async with self.lock:
            dot_data = normalise_dot_calibration(self.world_calibration.get("dot_calibration"))
            solution = dot_data.get("last_solution") or {}
            if not solution.get("solved"):
                raise DotCalibrationError("Calculate a Dot calibration refinement before applying it")
            if solution.get("apply_allowed") is not True:
                blockers = solution.get("apply_blockers") or ["The refinement did not pass the safety checks"]
                raise DotCalibrationError("Refinement is review-only and cannot be applied: " + "; ".join(str(item) for item in blockers))
            context = solution.get("solve_context") or {}
            current_refs = {axis: self.tracking["axes"].get(axis, {}).get("reference_id") for axis in ("pan", "tilt", "zoom")}
            if context.get("references") != current_refs:
                raise DotCalibrationError("Encoder reference changed after this refinement was calculated — calculate again before applying")
            expected = solution.get("current") or {}
            checks = {
                "pan_ratio": float(self.profile["axes"]["pan"]["mapping"]["encoder_revs_per_camera_rev"]),
                "tilt_ratio": float(self.profile["axes"]["tilt"]["mapping"]["encoder_revs_per_camera_rev"]),
                "horizontal_fov": float(self.profile.get("camera", {}).get("fov", 60.0)),
                "zoom_curvature": float(self.zoom_fov_mapping.get("curvature", 0.0)),
            }
            for key, current_value in checks.items():
                if key in expected and not math.isclose(float(expected[key]), current_value, rel_tol=0.0, abs_tol=1e-6):
                    raise DotCalibrationError("Camera/tracking model changed after this refinement was calculated — calculate again before applying")
            proposed = solution.get("proposed") or {}
            axis_candidates: dict[str, dict[str, Any]] = {}
            for axis, key in (("pan", "pan_ratio"), ("tilt", "tilt_ratio")):
                if key not in (solution.get("parameters") or []):
                    continue
                previous = self.profile["axes"][axis]
                axis_candidates[axis] = merge_axis_update(
                    axis, previous,
                    {"mapping": {"encoder_revs_per_camera_rev": round(float(proposed[key]), 9)}},
                )
            for axis, candidate in axis_candidates.items():
                self.profile["axes"][axis] = candidate
                self._remap_axis_runtime(axis)
            if "horizontal_fov" in (solution.get("parameters") or []):
                horizontal_fov = max(5.0, min(160.0, float(proposed["horizontal_fov"])))
                self.profile.setdefault("camera", {})["fov"] = round(horizontal_fov, 6)
                self.world_calibration["horizontal_fov"] = round(horizontal_fov, 6)
                anchor = solution.get("fov_anchor") or {}
                point_name = anchor.get("point")
                if point_name in {"wide", "tight"} and self.zoom_fov_mapping.get(point_name):
                    # Preserve the encoder count/reference captured for the endpoint;
                    # only correct the FOV attached to it when the observation set
                    # was made close enough to that endpoint for the solver to bind it.
                    self.zoom_fov_mapping[point_name]["fov"] = round(horizontal_fov, 6)
            if "wide_fov" in (solution.get("parameters") or []) and self.zoom_fov_mapping.get("wide"):
                self.zoom_fov_mapping["wide"]["fov"] = round(max(5.0, min(160.0, float(proposed["wide_fov"]))), 6)
                self.profile.setdefault("camera", {})["fov"] = self.zoom_fov_mapping["wide"]["fov"]
                self.world_calibration["horizontal_fov"] = self.zoom_fov_mapping["wide"]["fov"]
            if "tight_fov" in (solution.get("parameters") or []) and self.zoom_fov_mapping.get("tight"):
                self.zoom_fov_mapping["tight"]["fov"] = round(max(5.0, min(160.0, float(proposed["tight_fov"]))), 6)
            if "zoom_curvature" in (solution.get("parameters") or []):
                self.zoom_fov_mapping["curvature"] = max(-1.0, min(4.0, float(proposed.get("zoom_curvature", 0.0))))
            # The old averaged-bearing display model moved the blue crosses
            # immediately after Apply. Keep the LAST SAVED view pixel-anchored
            # in the new provisional reference, without modifying gold points.
            self._write_active_profile_locked()
            self._sync_calibration_from_profile()
            self._save("calibration.json", self.calibration)
            self._sync_engineering_compat_locked()
            self.world_calibration.update({"valid": False, "status": "DOT CALIBRATION APPLIED — VERIFY / SOLVE VENUE"})
            self._refresh_camera_from_tracking(sample=False)
            models = solution.get("target_models") or {}
            for target in dot_data.get("targets") or []:
                observations = target.get("observations") or []
                if observations:
                    try:
                        target["model_points"] = model_points_from_saved_history(
                            target, self.profile, self.zoom_fov_mapping
                        )
                    except (DotCalibrationError, ValueError, KeyError) as exc:
                        self.debug.error("dot_anchor_rebuild_failed", target_id=target.get("id"), error=str(exc))
                        if target.get("id") in models:
                            target["model_points"] = deepcopy(models[target["id"]])
                elif target.get("id") in models:
                    target["model_points"] = deepcopy(models[target["id"]])
            dot_data["last_solution"] = None
            dot_data["world_candidate"] = None
            self.world_calibration["dot_calibration"] = dot_data
            self._write_active_world_calibration_locked()
            self.pose_history.reset("dot calibration mapping applied")
            self._refresh_camera_from_tracking()
            result = {
                "pan_ratio": self.profile["axes"]["pan"]["mapping"]["encoder_revs_per_camera_rev"],
                "tilt_ratio": self.profile["axes"]["tilt"]["mapping"]["encoder_revs_per_camera_rev"],
                "horizontal_fov": self.profile.get("camera", {}).get("fov"),
                "zoom_curvature": self.zoom_fov_mapping.get("curvature", 0.0),
            }
        self.debug.app("dot_calibration_applied", **result)
        await self.broadcast_state()
        return result

    async def solve_dot_world_reference(self, target_id: str | None = None, *, accept_review_only: bool = False) -> dict[str, Any]:
        if not self.tracking["valid"]:
            raise DotCalibrationError("Valid Pan and Tilt tracking is required to solve the venue/world")
        async with self.lock:
            dot_data = normalise_dot_calibration(self.world_calibration.get("dot_calibration"))
            current_refs = {axis: self.tracking["axes"].get(axis, {}).get("reference_id") for axis in ("pan", "tilt", "zoom")}
            target = next(
                (item for item in dot_data.get("targets") or [] if item.get("id") == (target_id or dot_data.get("active_target_id"))),
                None,
            )
            if target is None:
                raise DotCalibrationError("Select a measured rectangle target first")
            for observation in target.get("observations") or []:
                stored = observation.get("references") or {}
                for axis in ("pan", "tilt"):
                    if stored.get(axis) != current_refs.get(axis):
                        raise DotCalibrationError(f"{target['name']} contains {axis.title()} observations from an older encoder reference — clear observations and realign the saved target")
                if stored.get("zoom") is not None and stored.get("zoom") != current_refs.get("zoom"):
                    raise DotCalibrationError(f"{target['name']} contains Zoom observations from an older encoder reference — clear observations and realign the saved target")
            captured_profile_id = self.profile_index["active_id"]
            captured_calibration_id = self.world_calibration_index["active_id"]
            captured_profile = deepcopy(self.profile)
            captured_zoom = deepcopy(self.zoom_fov_mapping)
            captured_zoom_identity = _dot_zoom_solver_identity(captured_zoom)
            captured_world = deepcopy(self.world_calibration)
            captured_target = deepcopy(target)
        async with self._dot_solver_semaphore:
            result = await asyncio.to_thread(
                solve_dot_world_reference, captured_profile, dot_data, captured_zoom, target_id=target.get("id")
            )
        solution = result["solution"]
        rms_px = float(solution.get("rms_pixel_error", float("inf")))
        max_px = float(solution.get("max_pixel_error", float("inf")))
        world_valid = bool(solution.get("converged") and math.isfinite(rms_px) and rms_px <= 6.0 and max_px <= 18.0)
        precision_ready = bool(solution.get("precision_ready"))
        experimental = False
        if not world_valid and accept_review_only:
            preview = dot_data.get("world_candidate") or {}
            if (preview.get("target_id") != captured_target["id"]
                or preview.get("observation_ids") != [obs["id"] for obs in captured_target.get("observations") or []]
                or preview.get("references") != current_refs
                or preview.get("tracking_fingerprint") != tracking_fingerprint(captured_profile)
                or preview.get("rig_geometry_fingerprint") != rig_geometry_fingerprint(captured_profile.get("camera", {}).get("rig_offset"))
                or not preview.get("review_only_eligible")):
                raise DotCalibrationError("World candidate changed or was not approved for a supervised trial — calculate again")
            active = captured_world.get("solution") or {}
            if (not captured_world.get("valid")
                or active.get("target_source") != captured_target["id"]
                or captured_world.get("target") != result["target"]):
                raise DotCalibrationError("A valid previous world calibration is required for a supervised trial")
            current_fit = await asyncio.to_thread(
                evaluate_dot_world_solution, captured_profile, dot_data, captured_zoom, captured_target["id"], active
            )
            if not review_only_world_eligible(solution, current_fit):
                raise DotCalibrationError("New world model does not improve the existing model sufficiently over the same views")
            experimental = True
        async with self.lock:
            latest_refs = {axis: self.tracking["axes"].get(axis, {}).get("reference_id") for axis in ("pan", "tilt", "zoom")}
            latest_dot_data = normalise_dot_calibration(self.world_calibration.get("dot_calibration"))
            if (self.profile_index["active_id"] != captured_profile_id
                or self.world_calibration_index["active_id"] != captured_calibration_id
                or self.profile != captured_profile
                or _dot_zoom_solver_identity(self.zoom_fov_mapping) != captured_zoom_identity
                or self.world_calibration != captured_world
                or latest_dot_data != dot_data
                or latest_refs != current_refs):
                raise DotCalibrationError("Calibration changed while solving — result discarded; calculate again")
            if world_valid and precision_ready:
                status = f"DOT TARGET WORLD CALIBRATION VALID — {rms_px:.2f} px RMS"
            elif world_valid:
                status = f"DOT TARGET WORLD CALIBRATION VALID — PRECISION REFINEMENT NEEDED ({rms_px:.2f} px RMS)"
            elif experimental:
                status = f"EXPERIMENTAL REVIEW-ONLY WORLD — NOT PRODUCTION-READY ({rms_px:.2f} px RMS)"
                solution["experimental_review_only"] = True
            else:
                # Leave the previous valid world calibration untouched.
                return {
                    "solution": deepcopy(solution), "target": deepcopy(result["target"]),
                    "valid": False,
                    "status": f"WORLD SOLVE NOT APPLIED — {rms_px:.2f} px RMS or non-converged",
                }
            # Preserve one previous camera state so an experimental solve
            # can be rolled back without deleting or changing any gold views.
            saved_fields = (
                "target", "camera_hint", "orientation_hint", "horizontal_fov",
                "solution", "valid", "status", "last_solve_error",
                "tracking_fingerprint", "rig_geometry_fingerprint", "tracking_reference_identity",
                "fixed_roll",
            )
            if (self.world_calibration.get("valid")
                and self._world_calibration_matches_tracking()
                and self._world_calibration_matches_rig()
                and self._world_calibration_matches_reference()):
                self.world_calibration["previous_dot_world"] = {
                    "fields": {name: deepcopy(self.world_calibration.get(name)) for name in saved_fields},
                    "models": {t["id"]: deepcopy(t.get("model_points") or {}) for t in dot_data.get("targets") or []},
                }
            else:
                self.world_calibration.pop("previous_dot_world", None)
            # A successful metric solve changes the coordinate frame. Rebase
            # the blue marker model to the same metric target as the camera.
            self.world_calibration["target"] = deepcopy(result["target"])
            self.world_calibration["camera_hint"] = deepcopy(solution["pivot"])
            self.world_calibration["orientation_hint"] = {
                "pan_offset": solution["pan_offset"],
                "tilt_offset": solution["tilt_offset"],
            }
            self.world_calibration["horizontal_fov"] = float(self.profile.get("camera", {}).get("fov", solution.get("horizontal_fov", 60.0)))
            dot_data["last_solution"] = None
            dot_data["world_candidate"] = None
            for dot_target in dot_data.get("targets") or []:
                if dot_target.get("id") == target.get("id"):
                    dot_target["model_points"] = metric_rectangle_model_points(dot_target)
            self.world_calibration["dot_calibration"] = dot_data
            self.world_calibration.update({
                "solution": solution,
                "valid": world_valid or experimental,
                "status": status,
                "last_solve_error": None,
                "tracking_fingerprint": tracking_fingerprint(self.profile),
                "rig_geometry_fingerprint": rig_geometry_fingerprint(self.profile.get("camera", {}).get("rig_offset")),
                "tracking_reference_identity": deepcopy(self._current_tracking_reference_identity()),
            })
            self._write_active_world_calibration_locked()
            self.pose_history.reset("dot target world calibration applied")
            self._refresh_camera_from_tracking()
            saved = {"solution": deepcopy(solution), "target": deepcopy(self.world_calibration["target"]), "valid": True, "status": status, "experimental": experimental}
        self.debug.app(
            "dot_world_calibration_solved",
            calibration_id=self.world_calibration_index["active_id"],
            target_id=target.get("id"),
            rms_px=solution.get("rms_pixel_error"),
            pivot=solution.get("pivot"),
            pan_offset=solution.get("pan_offset"),
            tilt_offset=solution.get("tilt_offset"),
        )
        await self.broadcast_state()
        return saved

    async def restore_previous_dot_world(self) -> dict[str, Any]:
        """Undo last accepted dot-world camera change; keep every gold observation."""
        async with self.lock:
            previous = self.world_calibration.get("previous_dot_world")
            if not previous or not previous.get("fields"):
                raise DotCalibrationError("No previous Dot world model is available to restore")
            fields = previous["fields"]
            if (fields.get("tracking_fingerprint") != tracking_fingerprint(self.profile)
                or fields.get("rig_geometry_fingerprint") != rig_geometry_fingerprint(self.profile.get("camera", {}).get("rig_offset"))
                or fields.get("tracking_reference_identity") != self._current_tracking_reference_identity()):
                raise DotCalibrationError("Cannot restore this camera model after the encoder reference or rig changed")
            dot_data = normalise_dot_calibration(self.world_calibration.get("dot_calibration"))
            for target in dot_data.get("targets") or []:
                if target["id"] in previous.get("models", {}):
                    target["model_points"] = deepcopy(previous["models"][target["id"]])
            dot_data["world_candidate"] = None
            for name, value in fields.items():
                self.world_calibration[name] = deepcopy(value)
            self.world_calibration["dot_calibration"] = dot_data
            self.world_calibration.pop("previous_dot_world", None)
            self._write_active_world_calibration_locked()
            self.pose_history.reset("previous dot world calibration restored")
            self._refresh_camera_from_tracking()
            result = {"valid": bool(self.world_calibration.get("valid")), "status": self.world_calibration.get("status")}
        self.debug.app("dot_world_calibration_restored", **result)
        await self.broadcast_state()
        return result

    async def update_sync_config(self, values: dict[str, Any]) -> dict[str, Any]:
        candidate = {**self.sync_config, **values}
        try:
            delay = int(candidate["graphics_delay_ms"])
            duration = float(candidate["history_duration_seconds"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Delay and history duration must be numeric") from exc
        if not 0 <= delay <= 2000:
            raise ValueError("Graphics delay must be between 0 and 2000 ms")
        if not 2.1 <= duration <= 30.0:
            raise ValueError("History duration must be between 2.1 and 30 seconds")
        async with self.lock:
            duration_changed = duration != self.sync_config["history_duration_seconds"]
            before_delay = self.sync_config["graphics_delay_ms"]
            self.sync_config = {"graphics_delay_ms": delay, "history_duration_seconds": duration}
            self._save("sync.json", self.sync_config)
            if duration_changed:
                self.pose_history = PoseHistory(duration)
                self.pose_history.reset("history duration changed")
                self._record_pose_sample()
                self.debug.tracking("tracking_history_reset", reason="history duration changed", duration_seconds=duration)
            self._last_sync_status = None
        if delay != before_delay:
            self.debug.app("graphics_delay_changed", before_ms=before_delay, after_ms=delay)
        await self.broadcast_state(); return deepcopy(self.sync_config)

    async def set_camera(self, updates: dict[str, Any]) -> dict[str, Any]:
        simulator = {axis: updates[axis] for axis in ("pan", "tilt", "zoom", "focus") if axis in updates}
        for axis in ("pan", "tilt"):
            if f"raw_{axis}" in updates:
                simulator[axis] = updates[f"raw_{axis}"]
        camera_updates = {key: float(updates[key]) for key in ("fov", "height") if key in updates}
        changed_axes: list[tuple[str, float]] = []
        async with self.lock:
            self.camera.update(camera_updates)
            if camera_updates:
                self.profile.setdefault("camera", {}).update(camera_updates)
                self._write_active_profile_locked()
            for axis, value in simulator.items():
                if self.profile["axes"][axis]["source"] != "simulator":
                    continue
                previous_valid = self.tracking["axes"][axis]["valid"]
                self._apply_axis_runtime(axis, float(value))
                changed_axes.append((axis, float(value)))
                if previous_valid != self.tracking["axes"][axis]["valid"]:
                    self.debug.tracking("axis_validity_changed", axis=axis, valid=self.tracking["axes"][axis]["valid"], health=self.tracking["axes"][axis]["health"])
            self._refresh_camera_from_tracking()
            result = deepcopy(self.camera)
        for axis, raw in changed_axes:
            runtime = self.tracking["axes"][axis]
            self.debug.input("axis_raw_update", axis=axis, source="simulator", raw=raw)
            self.debug.tracking("axis_mapped_update", axis=axis, raw=raw, value=runtime["value"], unit=runtime["unit"])
        if camera_updates:
            self.debug.input("camera_settings", **camera_updates)
            self.debug.app("profile_updated", profile_id=self.profile_index["active_id"], camera=camera_updates)
        self.debug.tracking("camera_state", **self.camera)
        if camera_updates:
            await self.broadcast_state()
        else:
            await self.broadcast_pose()
        return result

    async def create_profile(self, name: str) -> dict[str, Any]:
        profile_id, now = _new_id(), _utc_now()
        profile = default_profile(name.strip() or "New Setup Profile")
        profile.update({"id": profile_id, "created": now, "modified": now})
        meta = {key: profile[key] for key in ("id", "name", "created", "modified")}
        async with self.lock:
            self._atomic_write_path(self._profile_path(profile_id), profile)
            self.profile_index["profiles"].append(meta)
            self.profile_index["active_id"] = profile_id
            self.profile = profile
            self._reset_zoom_lens_for_profile()
            self._write_profile_index()
            self._sync_calibration_from_profile()
            self._save("calibration.json", self.calibration)
            self._sync_engineering_compat_locked()
            self._refresh_tracking_from_profile()
        self.debug.app("profile_created", profile_id=profile_id, name=profile["name"])
        await self.broadcast_state(); return deepcopy(meta)

    async def select_profile(self, profile_id: str) -> dict[str, Any] | None:
        async with self.lock:
            meta = self._profile_meta(profile_id)
            if meta is None:
                return None
            self.profile = self._read_profile(profile_id)
            self.profile_index["active_id"] = profile_id
            self._reset_zoom_lens_for_profile()
            self._write_profile_index()
            self._sync_calibration_from_profile()
            self._save("calibration.json", self.calibration)
            self._sync_engineering_compat_locked()
            self._refresh_tracking_from_profile()
        self.debug.app("profile_selected", profile_id=profile_id, name=meta["name"])
        if not self._world_calibration_matches_profile():
            self.debug.app("calibration_profile_mismatch", calibration_id=self.world_calibration_index["active_id"], calibration_profile_id=self.world_calibration.get("setup_profile_id"), active_profile_id=profile_id)
        await self.broadcast_state(); return deepcopy(meta)

    async def rename_profile(self, profile_id: str, name: str) -> dict[str, Any] | None:
        async with self.lock:
            meta = self._profile_meta(profile_id)
            if meta is None:
                return None
            profile = self.profile if profile_id == self.profile_index["active_id"] else self._read_profile(profile_id)
            before = profile["name"]
            profile["name"] = name.strip() or before
            profile["modified"] = _utc_now()
            meta["name"], meta["modified"] = profile["name"], profile["modified"]
            self._atomic_write_path(self._profile_path(profile_id), profile)
            self._write_profile_index()
            if profile_id == self.profile_index["active_id"]:
                self.profile = profile
                self._sync_engineering_compat_locked()
            saved = deepcopy(meta)
        self.debug.app("profile_renamed", profile_id=profile_id, before=before, after=saved["name"])
        await self.broadcast_state(); return saved

    async def duplicate_profile(self, profile_id: str, name: str | None = None) -> dict[str, Any] | None:
        async with self.lock:
            source_meta = self._profile_meta(profile_id)
            if source_meta is None:
                return None
            profile = self._read_profile(profile_id)
            new_id, now = _new_id(), _utc_now()
            profile.update({"id": new_id, "name": (name or f"{profile['name']} Copy").strip(), "created": now, "modified": now})
            meta = {key: profile[key] for key in ("id", "name", "created", "modified")}
            self._atomic_write_path(self._profile_path(new_id), profile)
            self.profile_index["profiles"].append(meta)
            self.profile_index["active_id"] = new_id
            self.profile = profile
            self._reset_zoom_lens_for_profile()
            self._write_profile_index()
            self._sync_calibration_from_profile()
            self._save("calibration.json", self.calibration)
            self._sync_engineering_compat_locked()
            self._refresh_tracking_from_profile()
        self.debug.app("profile_duplicated", source_id=profile_id, profile_id=new_id, name=profile["name"])
        await self.broadcast_state(); return deepcopy(meta)

    async def delete_profile(self, profile_id: str) -> bool:
        async with self.lock:
            meta = self._profile_meta(profile_id)
            if meta is None or len(self.profile_index["profiles"]) <= 1:
                return False
            self.profile_index["profiles"] = [entry for entry in self.profile_index["profiles"] if entry["id"] != profile_id]
            if self.profile_index["active_id"] == profile_id:
                self.profile_index["active_id"] = self.profile_index["profiles"][0]["id"]
                self.profile = self._read_profile(self.profile_index["active_id"])
                self._sync_calibration_from_profile()
                self._save("calibration.json", self.calibration)
                self._refresh_tracking_from_profile()
                self._sync_engineering_compat_locked()
            self._write_profile_index()
            try:
                self._profile_path(profile_id).unlink()
            except FileNotFoundError:
                pass
        self.debug.app("profile_deleted", profile_id=profile_id, name=meta["name"], active_id=self.profile_index["active_id"])
        await self.broadcast_state(); return True

    async def update_axis_config(self, profile_id: str, axis: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        if axis not in AXES:
            raise TrackingConfigError(f"Unknown tracking axis: {axis}")
        async with self.lock:
            if profile_id != self.profile_index["active_id"]:
                return None
            previous = self.profile["axes"][axis]
            candidate = merge_axis_update(axis, previous, updates)
            used_lines: dict[tuple[str, int], str] = {}
            prospective = {name: (candidate if name == axis else self.profile["axes"][name]) for name in AXES}
            for other_axis, other in prospective.items():
                if other["source"] not in ENCODER_SOURCES or other["source"] == "pico_uart":
                    continue
                source_config = other.get("source_config") or {}
                chip = str(source_config.get("chip") or "/dev/gpiochip0") if other["source"] == "quadrature_gpio" else "/dev/gpiochip0"
                keys = ("line_a", "line_b") if other["source"] == "quadrature_gpio" else ("pin_a", "pin_b")
                for key in keys:
                    line = source_config.get(key)
                    if chip and line is not None:
                        identity = (chip, int(line))
                        if identity in used_lines:
                            raise TrackingConfigError(f"GPIO {chip} line {line} conflicts with {used_lines[identity]}")
                        used_lines[identity] = f"{other_axis}.{key}"
            source_changed = previous["source"] != candidate["source"]
            acquisition_changed = acquisition_signature(previous) != acquisition_signature(candidate)
            self.profile["axes"][axis] = candidate
            self._write_active_profile_locked()
            if axis in {"pan", "tilt"}:
                self._sync_calibration_from_profile()
                self._save("calibration.json", self.calibration)
            self._sync_engineering_compat_locked()
            if acquisition_changed:
                self._apply_axis_runtime(axis)
                runtime = self.tracking["axes"][axis]
                if candidate["source"] in ENCODER_SOURCES:
                    runtime.update({
                        "valid": False, "value": None, "referenced": False,
                        "reference_count": None, "reference_id": None,
                        "health": "REFERENCE_REQUIRED", "status": "Encoder acquisition changed — set position again",
                    })
                    if axis in POSITION_ENCODER_AXES:
                        runtime["relative_count"] = None
                    else:
                        runtime.update({"reference_angle": 0.0, "relative_angle": None})
            else:
                self._remap_axis_runtime(axis)
            self._refresh_camera_from_tracking()
            saved = deepcopy(candidate)
        self.debug.app("tracking_source_selected" if source_changed else "profile_updated", profile_id=profile_id, axis=axis, source=candidate["source"])
        self.debug.tracking("tracking_source_status", axis=axis, source=candidate["source"], health=self.tracking["axes"][axis]["health"], status=self.tracking["axes"][axis]["status"])
        await self.broadcast_state(); return saved

    async def update_rig_geometry(self, profile_id: str, values: dict[str, Any]) -> dict[str, float] | None:
        if profile_id != self.profile_index["active_id"]:
            return None
        current = normalise_rig_offset(self.profile.get("camera", {}).get("rig_offset"))
        candidate = normalise_rig_offset({**current, **(values or {})})
        async with self.lock:
            if candidate != current:
                self.profile.setdefault("camera", {})["rig_model"] = "intersecting_pan_tilt_v1"
                self.profile["camera"]["rig_offset"] = candidate
                self._write_active_profile_locked()
                if self._world_calibration_matches_profile():
                    self.world_calibration.update({
                        "valid": False,
                        "status": "RIG GEOMETRY CHANGED — SOLVE REQUIRED",
                    })
                    self._write_active_world_calibration_locked()
                self._refresh_camera_from_tracking()
        self.debug.app("rig_geometry_updated", profile_id=profile_id, before=current, after=candidate)
        await self.broadcast_state()
        return deepcopy(candidate)

    async def create_world_calibration(self, name: str) -> dict[str, Any]:
        calibration_id = _new_id()
        calibration = default_world_calibration(name.strip() or "New World Calibration", self.profile_index["active_id"])
        calibration["tracking_fingerprint"] = tracking_fingerprint(self.profile)
        calibration["rig_geometry_fingerprint"] = rig_geometry_fingerprint(self.profile.get("camera", {}).get("rig_offset"))
        calibration["id"] = calibration_id
        meta = {key: calibration[key] for key in ("id", "name", "setup_profile_id", "created", "modified")}
        async with self.lock:
            self._atomic_write_path(self._world_calibration_path(calibration_id), calibration)
            self.world_calibration_index["calibrations"].append(meta)
            self.world_calibration_index["active_id"] = calibration_id
            self.world_calibration = calibration
            self._write_world_calibration_index()
            self._refresh_camera_from_tracking()
        self.debug.app("world_calibration_created", calibration_id=calibration_id, profile_id=calibration["setup_profile_id"], name=calibration["name"])
        await self.broadcast_state(); return deepcopy(meta)

    async def select_world_calibration(self, calibration_id: str) -> dict[str, Any] | None:
        async with self.lock:
            meta = self._world_calibration_meta(calibration_id)
            if meta is None:
                return None
            self.world_calibration = self._read_world_calibration(calibration_id)
            self.world_calibration_index["active_id"] = calibration_id
            self._write_world_calibration_index()
            self._refresh_camera_from_tracking()
            profile_match = self._world_calibration_matches_profile()
        self.debug.app("world_calibration_selected", calibration_id=calibration_id, profile_id=meta["setup_profile_id"], profile_match=profile_match)
        if not profile_match:
            self.debug.app("calibration_profile_mismatch", calibration_id=calibration_id, calibration_profile_id=meta["setup_profile_id"], active_profile_id=self.profile_index["active_id"])
        await self.broadcast_state(); return deepcopy(meta)

    async def update_world_calibration(self, values: dict[str, Any]) -> dict[str, Any]:
        candidate = deepcopy(self.world_calibration)
        for key in ("name", "horizontal_fov", "fixed_roll"):
            if key in values:
                candidate[key] = values[key]
        if "ground_offset_mm" in values:
            ground_offset = float(values["ground_offset_mm"])
            if not math.isfinite(ground_offset) or not -500.0 <= ground_offset <= 500.0:
                raise CalibrationError("Ground Plane Adjustment must be between -500 and +500 mm")
            candidate["ground_offset_mm"] = ground_offset
        for section in ("camera_hint", "orientation_hint"):
            if section in values:
                candidate.setdefault(section, {}).update(values[section] or {})
        if "target" in values:
            target_update = values["target"] or {}
            candidate.setdefault("target", {}).update({key: value for key, value in target_update.items() if key != "center"})
            if "center" in target_update:
                candidate["target"].setdefault("center", {}).update(target_update["center"] or {})
        validate_target(candidate["target"])
        for section, keys in (("camera_hint", ("x", "y", "z")), ("orientation_hint", ("pan_offset", "tilt_offset"))):
            for key in keys:
                number = float(candidate[section][key])
                if not math.isfinite(number):
                    raise CalibrationError(f"{section}.{key} must be finite")
                candidate[section][key] = number
        candidate["horizontal_fov"] = float(candidate["horizontal_fov"])
        candidate["fixed_roll"] = float(candidate["fixed_roll"])
        if not 5.0 <= candidate["horizontal_fov"] <= 160.0:
            raise CalibrationError("Horizontal FOV must be between 5 and 160 degrees")
        if not math.isfinite(candidate["fixed_roll"]):
            raise CalibrationError("Fixed roll must be finite")
        candidate["name"] = str(candidate["name"]).strip() or self.world_calibration["name"]
        geometry_changed = "target" in values
        if geometry_changed:
            candidate.update({"valid": False, "status": "TARGET CHANGED — SOLVE REQUIRED"})
        async with self.lock:
            self.world_calibration = candidate
            self._write_active_world_calibration_locked()
            self._refresh_camera_from_tracking()
        if "ground_offset_mm" in values:
            self.debug.app("ground_offset_updated", calibration_id=candidate["id"], millimetres=candidate["ground_offset_mm"])
        else:
            self.debug.app("calibration_target_updated", calibration_id=candidate["id"], target=candidate["target"], camera_hint=candidate["camera_hint"])
        await self.broadcast_state(); return deepcopy(candidate)

    async def select_world_target(self, target: str) -> str:
        if target not in TARGET_POINTS:
            raise CalibrationError("Unknown calibration target point")
        async with self.lock:
            self.world_calibration["current_target"] = target
            self._write_active_world_calibration_locked()
        await self.broadcast_state(); return target

    async def move_world_target(self, step: int) -> str:
        current = self.world_calibration.get("current_target", TARGET_POINTS[0])
        target = TARGET_POINTS[(TARGET_POINTS.index(current) + step) % len(TARGET_POINTS)]
        return await self.select_world_target(target)

    def _validate_observation_reference_identities(self, calibration: dict[str, Any]) -> dict[str, str | None]:
        current = self._current_tracking_reference_identity()
        if current and not all(current.values()):
            raise CalibrationError("All required quadrature axes must be referenced before solving")
        for target, observation in (calibration.get("observations") or {}).items():
            captured = observation.get("tracking_reference_identity") or {}
            if captured != current:
                raise CalibrationError(f"{target} was captured against a different encoder reference; re-mark all points")
        return current

    async def mark_world_target(self, target: str | None = None) -> dict[str, Any]:
        selected = target or self.world_calibration.get("current_target", TARGET_POINTS[0])
        if selected not in TARGET_POINTS:
            raise CalibrationError("Unknown calibration target point")
        if not self.tracking["valid"]:
            raise CalibrationError("Valid Pan and Tilt tracking is required to capture a mark")
        pan, tilt = self.tracking["axes"]["pan"], self.tracking["axes"]["tilt"]
        if not pan["valid"] or not tilt["valid"] or pan["raw"] is None or tilt["raw"] is None:
            raise CalibrationError("Pan and Tilt samples are unavailable")
        observation = {
            "target": selected,
            "captured_mono": time.monotonic(),
            "raw_pan": float(pan["raw"]),
            "raw_tilt": float(tilt["raw"]),
            "mapped_pan": float(pan["value"]),
            "mapped_tilt": float(tilt["value"]),
            "setup_profile_id": self.profile_index["active_id"],
            "tracking_reference_identity": deepcopy(self._current_tracking_reference_identity()),
            "synthetic": False,
        }
        async with self.lock:
            replaced = selected in self.world_calibration["observations"]
            self.world_calibration["observations"][selected] = observation
            self.world_calibration.update({"valid": False, "status": "MARKS CHANGED — SOLVE REQUIRED"})
            self._write_active_world_calibration_locked()
            self._refresh_camera_from_tracking()
        self.debug.app("calibration_mark_replaced" if replaced else "calibration_mark_recorded", calibration_id=self.world_calibration["id"], **observation)
        await self.broadcast_state(); return deepcopy(observation)

    async def clear_world_mark(self, target: str) -> bool:
        if target not in TARGET_POINTS:
            raise CalibrationError("Unknown calibration target point")
        async with self.lock:
            removed = self.world_calibration["observations"].pop(target, None)
            if removed is None:
                return False
            self.world_calibration.update({"valid": False, "status": "MARK CLEARED — SOLVE REQUIRED"})
            self._write_active_world_calibration_locked()
            self._refresh_camera_from_tracking()
        self.debug.app("calibration_mark_cleared", calibration_id=self.world_calibration["id"], target=target)
        await self.broadcast_state(); return True

    async def solve_active_world_calibration(self) -> dict[str, Any]:
        if not self.tracking["valid"]:
            raise CalibrationError("Valid Pan and Tilt tracking is required to solve")
        candidate = deepcopy(self.world_calibration)
        calibration_id = candidate["id"]
        self.debug.app("calibration_solve_started", calibration_id=calibration_id, observation_count=len(candidate.get("observations") or {}))
        try:
            reference_identity = self._validate_observation_reference_identities(candidate)
            solution = solve_world_calibration(candidate, rig_hint=self.profile.get("camera", {}).get("rig_offset"))
        except CalibrationError as exc:
            async with self.lock:
                self.world_calibration.update({"valid": False, "status": f"SOLVE FAILED: {exc}", "last_solve_error": str(exc)})
                self._write_active_world_calibration_locked()
                self._refresh_camera_from_tracking()
            self.debug.error("calibration_solve_failed", calibration_id=calibration_id, error=str(exc))
            await self.broadcast_state()
            raise
        current_rig = normalise_rig_offset(self.profile.get("camera", {}).get("rig_offset"))
        rig_applied = max(abs(solution["rig_offset"][key] - current_rig[key]) for key in current_rig) <= 0.001
        async with self.lock:
            self.world_calibration.update({"solution": solution, "valid": rig_applied, "status": "CALIBRATION VALID" if rig_applied else "SOLVED RIG GEOMETRY — APPLY REQUIRED", "last_solve_error": None, "tracking_fingerprint": tracking_fingerprint(self.profile), "rig_geometry_fingerprint": rig_geometry_fingerprint(self.profile.get("camera", {}).get("rig_offset")), "tracking_reference_identity": deepcopy(reference_identity)})
            self._write_active_world_calibration_locked()
            self._refresh_camera_from_tracking()
        self.debug.app("calibration_solve_success", calibration_id=calibration_id, camera=solution["camera"], pan_offset=solution["pan_offset"], tilt_offset=solution["tilt_offset"], rms=solution["rms_angular_error"], maximum=solution["max_angular_error"], residuals=solution["residuals"])
        if solution["rms_angular_error"] > 0.5:
            self.debug.app("calibration_residual_warning", calibration_id=calibration_id, rms=solution["rms_angular_error"], maximum=solution["max_angular_error"])
        await self.broadcast_state(); return deepcopy(solution)

    async def reset_world_calibration(self) -> None:
        async with self.lock:
            self.world_calibration.update({"current_target": TARGET_POINTS[0], "observations": {}, "solution": None, "valid": False, "status": "NOT CALIBRATED", "last_solve_error": None, "tracking_reference_identity": None})
            self._write_active_world_calibration_locked()
            self._refresh_camera_from_tracking()
        self.debug.app("world_calibration_reset", calibration_id=self.world_calibration["id"])
        await self.broadcast_state()

    async def generate_synthetic_world_calibration(self, values: dict[str, Any]) -> dict[str, Any]:
        camera = {axis: float((values.get("camera") or {}).get(axis, self.world_calibration["camera_hint"][axis])) for axis in ("x", "y", "z")}
        pan_offset = float(values.get("pan_offset", 0.0))
        tilt_offset = float(values.get("tilt_offset", 0.0))
        rig_offset = normalise_rig_offset(values.get("rig_offset", self.profile.get("camera", {}).get("rig_offset")))
        update: dict[str, Any] = {"camera_hint": camera, "orientation_hint": {"pan_offset": pan_offset, "tilt_offset": tilt_offset}}
        if "target" in values:
            update["target"] = values["target"]
        await self.update_world_calibration(update)
        observations = synthetic_observations(self.world_calibration, camera, pan_offset, tilt_offset, rig_offset=rig_offset)
        reference_identity = self._current_tracking_reference_identity()
        for observation in observations.values():
            observation["tracking_reference_identity"] = deepcopy(reference_identity)
        async with self.lock:
            self.world_calibration["observations"] = observations
            self.world_calibration["synthetic_ground_truth"] = {"camera": camera, "pan_offset": pan_offset, "tilt_offset": tilt_offset, "rig_offset": rig_offset}
            self.world_calibration.update({"valid": False, "status": "SYNTHETIC MARKS GENERATED"})
            self._write_active_world_calibration_locked()
        self.debug.app("synthetic_calibration_generated", calibration_id=self.world_calibration["id"], camera=camera, pan_offset=pan_offset, tilt_offset=tilt_offset, target=self.world_calibration["target"])
        await self.broadcast_state()
        return await self.solve_active_world_calibration()

    def save_png_asset(self, data: bytes) -> dict[str, Any]:
        if len(data) > MAX_PNG_BYTES:
            raise ValueError("PNG exceeds the 10 MB limit")
        width, height = png_dimensions(data)
        asset_id = uuid.uuid4().hex
        path = self.assets_dir / f"{asset_id}.png"
        tmp = path.with_suffix(".png.tmp")
        try:
            with tmp.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            tmp.replace(path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        self.debug.app("png_asset_saved", asset_id=asset_id, bytes=len(data), width=width, height=height)
        return {"id": asset_id, "width": width, "height": height, "bytes": len(data), "url": f"/api/assets/{asset_id}"}

    def asset_path(self, asset_id: str) -> Path | None:
        if not ASSET_ID_RE.fullmatch(asset_id):
            return None
        path = self.assets_dir / f"{asset_id}.png"
        return path if path.is_file() else None

    def asset_info(self, asset_id: str) -> dict[str, Any] | None:
        path = self.asset_path(asset_id)
        if path is None:
            return None
        try:
            width, height = png_dimensions(path.read_bytes())
        except ValueError:
            return None
        return {"id": asset_id, "width": width, "height": height, "url": f"/api/assets/{asset_id}"}

    async def add_image_item(self, asset: dict[str, Any]) -> dict[str, Any]:
        item = self._new_item("image")
        item["asset_id"] = asset["id"]
        aspect = asset["width"] / asset["height"]
        item["height_m"] = 1.0
        item["width_m"] = round(aspect, 6)
        async with self.lock:
            self.scene["items"].append(item)
            self._persist_active_locked()
        self.debug.app("scene_item_added", id=item["id"], type="image", asset_id=asset["id"])
        await self.broadcast_state()
        return deepcopy(item)

    def _new_item(self, item_type: str) -> dict[str, Any]:
        common = {"id": _new_id(), "type": item_type, "visible": True, "color": "#ffffff", "ground_attached": item_type in {"line", "marker"}}
        if item_type == "text":
            return {**common, "name": "Text", "text": "TEXT", "size": 42, "x": 0.0, "y": 10.0, "z": 0.1, "orientation_mode": "billboard", "orientation_preset": "face_camera", "yaw_deg": 0.0, "pitch_deg": 0.0, "roll_deg": 0.0, "world_height_m": 1.0}
        if item_type == "image":
            return {**common, "name": "Image", "asset_id": None, "x": 0.0, "y": 10.0, "z": 0.1, "orientation_mode": "billboard", "orientation_preset": "face_camera", "yaw_deg": 0.0, "pitch_deg": 0.0, "roll_deg": 0.0, "width_m": 2.0, "height_m": 1.0}
        if item_type == "marker":
            return {**common, "name": "Marker", "size": 0.5, "label": "MARKER", "show_label": True, "x": 0.0, "y": 10.0, "z": 0.0}
        return {**common, "name": "Line", "width": 5, "x1": -2.0, "y1": 10.0, "z1": 0.0, "x2": 2.0, "y2": 10.0, "z2": 0.0}

    async def add_item(self, item_type: str) -> dict[str, Any]:
        item = self._new_item(item_type)
        async with self.lock:
            self.scene["items"].append(item); self._persist_active_locked()
        self.debug.app("marker_created" if item_type == "marker" else "scene_item_added", id=item["id"], type=item_type, name=item["name"])
        await self.broadcast_state(); return deepcopy(item)

    def _set_item_group_locked(self, item_id: str, group_id: str | None) -> bool:
        before = next((g["id"] for g in self.scene["groups"] if item_id in g.get("item_ids", [])), None)
        for group in self.scene["groups"]:
            group["item_ids"] = [value for value in group.get("item_ids", []) if value != item_id]
        target = next((g for g in self.scene["groups"] if g["id"] == group_id), None) if group_id else None
        if group_id and target is None:
            raise ValueError("Group not found")
        if target:
            target["item_ids"].append(item_id)
        return before != group_id

    async def update_item(self, item_id: str, updates: dict[str, Any], persist: bool = True) -> dict[str, Any] | None:
        group_changed = False
        async with self.lock:
            item = next((x for x in self.scene["items"] if x.get("id") == item_id), None)
            if item is None:
                return None
            if "group_id" in updates:
                group_changed = self._set_item_group_locked(item_id, updates.get("group_id"))
            for key, value in updates.items():
                if key not in {"id", "type", "group_id"}:
                    item[key] = value
            if persist:
                self._persist_active_locked()
            else:
                self.layout_dirty = True
            saved = deepcopy(item)
        if group_changed:
            self.debug.app("object_group_changed", id=item_id, group_id=updates.get("group_id"))
        self.debug.app("scene_item_updated" if persist else "scene_item_transient", id=item_id, type=item.get("type"), keys=sorted(updates))
        await self.broadcast_state(); return saved

    async def delete_item(self, item_id: str) -> bool:
        async with self.lock:
            before = len(self.scene["items"]); self.scene["items"] = [x for x in self.scene["items"] if x.get("id") != item_id]
            changed = len(self.scene["items"]) != before
            if changed:
                for group in self.scene["groups"]:
                    group["item_ids"] = [value for value in group.get("item_ids", []) if value != item_id]
                self._persist_active_locked()
        if changed:
            self.debug.app("scene_item_deleted", id=item_id); await self.broadcast_state()
        return changed

    @staticmethod
    def _offset_item(item: dict[str, Any], dx: float, dy: float) -> None:
        if item["type"] == "line":
            item["x1"] = float(item["x1"]) + dx; item["y1"] = float(item["y1"]) + dy
            item["x2"] = float(item["x2"]) + dx; item["y2"] = float(item["y2"]) + dy
        else:
            item["x"] = float(item["x"]) + dx; item["y"] = float(item["y"]) + dy

    async def duplicate_item(self, item_id: str) -> dict[str, Any] | None:
        async with self.lock:
            source = next((x for x in self.scene["items"] if x.get("id") == item_id), None)
            if source is None:
                return None
            duplicate = deepcopy(source); duplicate["id"] = _new_id(); duplicate["name"] = f"{source.get('name', source['type'])} Copy"; self._offset_item(duplicate, 0.5, 0.5)
            self.scene["items"].append(duplicate)
            source_group = next((g for g in self.scene["groups"] if item_id in g.get("item_ids", [])), None)
            if source_group:
                source_group["item_ids"].append(duplicate["id"])
            self._persist_active_locked()
        self.debug.app("object_duplicated", source_id=item_id, id=duplicate["id"], group_id=source_group["id"] if source_group else None)
        await self.broadcast_state(); return deepcopy(duplicate)

    async def set_scene_background(self, color: str) -> None:
        async with self.lock:
            self.scene["background"] = color; self._persist_active_locked()
        self.debug.app("scene_background", color=color); await self.broadcast_state()

    async def add_group(self, name: str) -> dict[str, Any]:
        group = {"id": _new_id(), "name": name.strip() or "Group", "visible": True, "item_ids": []}
        async with self.lock:
            self.scene["groups"].append(group); self._persist_active_locked()
        self.debug.app("group_created", id=group["id"], name=group["name"]); await self.broadcast_state(); return deepcopy(group)

    async def update_group(self, group_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        async with self.lock:
            group = next((g for g in self.scene["groups"] if g["id"] == group_id), None)
            if group is None:
                return None
            before_visible = group["visible"]
            for key in ("name", "visible"):
                if key in updates:
                    group[key] = updates[key]
            self._persist_active_locked(); saved = deepcopy(group)
        if before_visible != group["visible"]:
            self.debug.app("group_visibility_changed", id=group_id, visible=group["visible"])
        await self.broadcast_state(); return saved

    async def delete_group(self, group_id: str, delete_contents: bool = False) -> bool:
        async with self.lock:
            group = next((g for g in self.scene["groups"] if g["id"] == group_id), None)
            if group is None:
                return False
            members = set(group.get("item_ids", [])); self.scene["groups"] = [g for g in self.scene["groups"] if g["id"] != group_id]
            if delete_contents:
                self.scene["items"] = [item for item in self.scene["items"] if item["id"] not in members]
            self._persist_active_locked()
        self.debug.app("group_deleted", id=group_id, name=group["name"], delete_contents=delete_contents, object_count=len(members)); await self.broadcast_state(); return True

    async def translate_group(self, group_id: str, dx: float, dy: float, persist: bool = True) -> dict[str, Any] | None:
        async with self.lock:
            group = next((g for g in self.scene["groups"] if g["id"] == group_id), None)
            if group is None:
                return None
            members = set(group.get("item_ids", []))
            for item in self.scene["items"]:
                if item["id"] in members:
                    self._offset_item(item, dx, dy)
            if persist:
                self._persist_active_locked()
            else:
                self.layout_dirty = True
            result = {"id": group_id, "dx": dx, "dy": dy, "object_count": len(members)}
        self.debug.app("group_drag_commit" if persist else "group_drag_sample", **result); await self.broadcast_state(); return result

    async def duplicate_group(self, group_id: str) -> dict[str, Any] | None:
        async with self.lock:
            source = next((g for g in self.scene["groups"] if g["id"] == group_id), None)
            if source is None:
                return None
            item_map = {item["id"]: item for item in self.scene["items"]}; duplicates = []
            for item_id in source.get("item_ids", []):
                if item_id in item_map:
                    item = deepcopy(item_map[item_id]); item["id"] = _new_id(); self._offset_item(item, 0.5, 0.5); duplicates.append(item)
            group = {"id": _new_id(), "name": f"{source['name']} Copy", "visible": source["visible"], "item_ids": [item["id"] for item in duplicates]}
            self.scene["items"].extend(duplicates); self.scene["groups"].append(group); self._persist_active_locked()
        self.debug.app("group_duplicated", source_id=group_id, id=group["id"], object_count=len(duplicates)); await self.broadcast_state(); return deepcopy(group)

    async def save_layout(self) -> dict[str, Any]:
        async with self.lock:
            self._persist_active_locked(); meta = deepcopy(self._layout_meta())
        self.debug.app("layout_saved", layout_id=meta["id"], name=meta["name"]); await self.broadcast_state(); return meta

    async def create_layout(self, name: str, copy_current: bool = False) -> dict[str, Any]:
        layout_id, now = _new_id(), _utc_now(); meta = {"id": layout_id, "name": name.strip() or "Untitled Layout", "created": now, "modified": now}
        scene = deepcopy(self.scene) if copy_current else {"background": self.scene.get("background", "#00ff00"), "groups": [], "items": []}
        async with self.lock:
            self._atomic_write_path(self._layout_path(layout_id), scene); self.layout_index["layouts"].append(meta); self.layout_index["active_id"] = layout_id
            self._write_index(); self.scene = scene; self.layout_dirty, self.layout_save_error = False, None
        self.debug.app("layout_created", layout_id=layout_id, name=meta["name"], copy_current=copy_current); await self.broadcast_state(); return deepcopy(meta)

    async def load_layout(self, layout_id: str) -> dict[str, Any] | None:
        async with self.lock:
            meta = self._layout_meta(layout_id)
            if meta is None:
                return None
            self.scene = self._read_layout(layout_id); self.layout_index["active_id"] = layout_id; self._write_index(); self.layout_dirty, self.layout_save_error = False, None
        self.debug.app("layout_loaded", layout_id=layout_id, name=meta["name"]); await self.broadcast_state(); return deepcopy(meta)

    async def rename_layout(self, layout_id: str, name: str) -> dict[str, Any] | None:
        async with self.lock:
            meta = self._layout_meta(layout_id)
            if meta is None:
                return None
            old_name = meta["name"]; meta["name"] = name.strip() or old_name; meta["modified"] = _utc_now(); self._write_index(); saved = deepcopy(meta)
        self.debug.app("layout_renamed", layout_id=layout_id, before=old_name, after=saved["name"]); await self.broadcast_state(); return saved

    async def duplicate_layout(self, layout_id: str, name: str) -> dict[str, Any] | None:
        async with self.lock:
            source = self._layout_meta(layout_id)
            if source is None:
                return None
            scene = self._read_layout(layout_id); new_id, now = _new_id(), _utc_now(); meta = {"id": new_id, "name": name.strip() or f"{source['name']} Copy", "created": now, "modified": now}
            self._atomic_write_path(self._layout_path(new_id), scene); self.layout_index["layouts"].append(meta); self.layout_index["active_id"] = new_id; self._write_index(); self.scene = scene; self.layout_dirty, self.layout_save_error = False, None
        self.debug.app("layout_duplicated", source_id=layout_id, layout_id=new_id, name=meta["name"]); await self.broadcast_state(); return deepcopy(meta)

    async def delete_layout(self, layout_id: str) -> bool:
        async with self.lock:
            meta = self._layout_meta(layout_id)
            if meta is None:
                return False
            remaining = [entry for entry in self.layout_index["layouts"] if entry["id"] != layout_id]
            if not remaining:
                now, new_id = _utc_now(), _new_id(); replacement = {"id": new_id, "name": "Default Layout", "created": now, "modified": now}
                self._atomic_write_path(self._layout_path(new_id), _demo_scene()); remaining = [replacement]
            self.layout_index["layouts"] = remaining
            if self.layout_index["active_id"] == layout_id:
                self.layout_index["active_id"] = remaining[0]["id"]; self.scene = self._read_layout(remaining[0]["id"])
            self._write_index()
            try:
                self._layout_path(layout_id).unlink()
            except FileNotFoundError:
                pass
            self.layout_dirty, self.layout_save_error = False, None
        self.debug.app("layout_deleted", layout_id=layout_id, name=meta["name"], active_id=self.layout_index["active_id"]); await self.broadcast_state(); return True

    async def calibration_mark(self, mark: str) -> dict[str, Any]:
        axis = "pan" if mark in {"pan_left", "pan_right"} else "tilt"
        raw = self.tracking["axes"][axis]["raw"]
        if raw is None:
            raise ValueError(f"{axis.title()} source has no raw value")
        value = float(raw)
        async with self.lock:
            marks = self.profile.setdefault("calibration", {}).setdefault("marks", {})
            marks[mark] = value
            self.calibration["marks"] = deepcopy(marks)
            learned: int | None = None
            if "pan_left" in marks and "pan_right" in marks and marks["pan_left"] != marks["pan_right"]:
                self.calibration["pan_direction"] = 1 if marks["pan_right"] > marks["pan_left"] else -1
                if axis == "pan":
                    learned = self.calibration["pan_direction"]
            if "tilt_down" in marks and "tilt_up" in marks and marks["tilt_down"] != marks["tilt_up"]:
                self.calibration["tilt_direction"] = 1 if marks["tilt_up"] > marks["tilt_down"] else -1
                if axis == "tilt":
                    learned = self.calibration["tilt_direction"]
            if learned is not None:
                self.profile["axes"][axis]["mapping"]["direction"] = learned
                self.profile["axes"][axis]["mapping"]["direction_learned"] = True
                self._apply_axis_runtime(axis)
                self._refresh_camera_from_tracking()
            # Persist every mark, not just the mark that completes a pair. This
            # keeps partially completed direction setup scoped to the profile
            # even if the operator switches profiles before taking mark two.
            self._write_active_profile_locked()
            self._save("calibration.json", self.calibration); result = deepcopy(self.calibration)
        self.debug.app("direction_mark_recorded", profile_id=self.profile_index["active_id"], axis=axis, mark=mark, value=value)
        if learned is not None:
            self.debug.app("direction_learned", profile_id=self.profile_index["active_id"], axis=axis, direction=learned)
        await self.broadcast_state(); return result

    async def reset_calibration(self) -> None:
        async with self.lock:
            self.calibration = deepcopy(DEFAULT_CALIBRATION)
            self.profile.setdefault("calibration", {})["marks"] = {}
            for axis in ("pan", "tilt"):
                self.profile["axes"][axis]["mapping"]["direction"] = 1
                self.profile["axes"][axis]["mapping"]["direction_learned"] = False
                self._apply_axis_runtime(axis)
            self._refresh_camera_from_tracking()
            self._write_active_profile_locked()
            self._save("calibration.json", self.calibration)
        self.debug.app("calibration_reset"); await self.broadcast_state()
