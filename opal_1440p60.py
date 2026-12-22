"""Opal C1 Multi-Mode High-FPS UVC Webcam Daemon + Full Control Deck.

Supervisor + RAM-firmware worker architecture:
- Persistent browser Control Deck on http://127.0.0.1:8791 stays up even while switching
  resolutions, framerates, flip/mirror, or vertical framing shift.
- Exposes all regular webcam Video Proc Amp & Camera Control knobs (AE/AWB lock, all WB
  presets, metering/AF regions, shutter, ISO, focus, brightness, contrast, saturation,
  sharpness, denoise, anti-banding, scene & effect modes).
- 100% RAM-loaded via DEPTHAI_DEVICE_BINARY (zero SPI flash writes; stop anytime to revert
  instantly to stock Opal C1 4K30 UVC firmware).
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from patch_firmware import PRESETS, SENSOR_PROFILES, ensure_patched_firmware, resolve_preset_id

ROOT = Path(__file__).resolve().parent
FW_DIR = ROOT / "firmware"
SETTINGS_FILE = ROOT / "camera_settings.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    # Output mode / framing (switching these restarts the RAM worker cleanly in ~3s)
    "preset": "1440p50",
    "orientation": "upright",  # upright | upright_mirror | normal | mirror
    "y_shift": 0,              # -600..600 raw sensor rows
    # Exposure & metering (live, instant)
    "ae_auto": True,
    "ae_lock": False,
    "ae_limit_us": 19500,
    "ae_max_iso": 1600,
    "ae_comp": 0,              # -9..9
    "ae_region": "full",       # full | center | upper | lower
    "exp_us": 16000,
    "iso": 800,
    "antibanding": "60hz",     # 60hz | 50hz | auto | off
    # Focus (live, instant)
    "af_mode": "continuous_video",  # continuous_video | continuous_picture | auto | macro | manual
    "focus": 130,                   # 0..255
    "af_region": "full",            # full | center | upper | lower
    # White balance & Video Proc Amp color (live, instant)
    "awb_mode": "auto",        # auto | daylight | cloudy | shade | incandescent | fluorescent | warm_fluorescent | twilight | manual
    "awb_lock": False,
    "wb_kelvin": 4500,         # 1000..12000
    "brightness": 0,           # -10..10
    "contrast": 0,             # -10..10
    "saturation": 0,           # -10..10
    "sharpness": 1,            # 0..4
    "luma_denoise": 1,         # 0..4
    "chroma_denoise": 1,       # 0..4
    "scene_mode": "off",       # off | face_priority | portrait | night | night_portrait | candlelight | sports | action | steadyphoto
    "effect_mode": "off",      # off | mono | sepia | negative | aqua | posterize | solarize
}

CONTROL_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Opal C1 Control Deck</title>
<style>
  :root {
    color-scheme: dark;
    --bg: #0d1016; --card: #151922; --card2: #11151d; --border: #272e3b;
    --accent: #4ade80; --warn: #fbbf24; --danger: #f87171;
    --text: #e6edf3; --muted: #8b949e;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background: var(--bg); color: var(--text); padding: 18px; }
  .wrap { max-width: 980px; margin: 0 auto; }
  .top { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 6px; }
  h1 { margin: 0; font-size: 20px; }
  .pill { font-size: 12px; padding: 3px 10px; border-radius: 999px; background: #143523; color: var(--accent); border: 1px solid #245c3c; font-weight: 600; }
  .pill.busy { background: #3b2d10; color: var(--warn); border-color: #6b4e16; }
  .pill.off { background: #36171a; color: var(--danger); border-color: #6b252c; }
  .sub { color: var(--muted); font-size: 13px; margin-bottom: 16px; }
  .banner { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; margin-bottom: 14px; }
  .banner-grid { display: grid; grid-template-columns: 2fr 1.2fr 1.2fr auto; gap: 12px; align-items: end; }
  @media (max-width: 780px) { .banner-grid { grid-template-columns: 1fr; } }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 14px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }
  .card h2, .banner h2 { margin: 0 0 12px; font-size: 12px; text-transform: uppercase; letter-spacing: .07em; color: var(--muted); }
  .row { margin-bottom: 10px; }
  .row:last-child { margin-bottom: 0; }
  label { display: flex; justify-content: space-between; align-items: center; font-size: 13px; margin-bottom: 4px; gap: 8px; }
  label span.v { color: var(--accent); font-variant-numeric: tabular-nums; font-weight: 500; }
  .checkrow { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; margin: 8px 0 10px; font-size: 13px; }
  .checkrow label { display: inline-flex; align-items: center; gap: 6px; margin: 0; cursor: pointer; }
  input[type=range] { width: 100%; accent-color: var(--accent); cursor: pointer; }
  select, button { background: #0b0e14; color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 7px 10px; font-size: 13px; }
  select { width: 100%; }
  button { cursor: pointer; font-weight: 500; white-space: nowrap; }
  button:hover { border-color: var(--accent); }
  button.primary { background: #143523; border-color: #2c7a4b; color: var(--accent); }
  button.primary:hover { background: #1a472f; }
  button.danger { background: #2c1316; border-color: #6b252c; color: var(--danger); }
  button.danger:hover { background: #3e191d; }
  .bar { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 14px; align-items: center; }
  .stat { margin-left: auto; font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .hint { font-size: 11px; color: var(--muted); margin-top: 8px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <h1>Opal C1 Control Deck</h1>
    <span class="pill" id="statePill">Connecting...</span>
    <span class="stat" id="stat">Loading...</span>
  </div>
  <div class="sub">Native USB UVC camera <b id="camName">Opal C1 1440p60</b> &middot; RAM-only IMX582 firmware (zero flash writes) &middot; Replaces greyed-out Windows Video Proc Amp &amp; Camera Control</div>

  <div class="banner">
    <h2>Resolution, Framerate &amp; Framing (Applies in ~3s)</h2>
    <div class="banner-grid">
      <div>
        <label>Output Mode &amp; FOV</label>
        <select id="preset"></select>
      </div>
      <div>
        <label>Orientation / Mirror</label>
        <select id="orientation">
          <option value="upright">180° Upright (Opal C1 Default)</option>
          <option value="upright_mirror">180° Upright + Mirror</option>
          <option value="normal">Normal (Unflipped)</option>
          <option value="mirror">Normal + Mirror</option>
        </select>
      </div>
      <div>
        <label>Vertical Framing Shift <span class="v" id="v_y_shift">0</span></label>
        <input id="y_shift" type="range" min="-600" max="600" step="24"/>
      </div>
      <div>
        <button class="primary" id="btnApplyMode">Apply Mode</button>
      </div>
    </div>
    <div class="hint" id="modeHint">Tip: In OBS set <b>Resolution/FPS Type = Device Default</b>. After switching modes, Deactivate → Activate the OBS source if it freezes.</div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>Exposure &amp; Metering</h2>
      <div class="row"><label>Exposure Mode</label>
        <select id="ae_auto"><option value="true">Auto Exposure</option><option value="false">Manual Exposure</option></select>
      </div>
      <div class="checkrow">
        <label><input type="checkbox" id="ae_lock"/> Lock Auto Exposure (AE Lock)</label>
      </div>
      <div class="row"><label>Auto Shutter Cap (µs) <span class="v" id="v_ae_limit_us"></span></label><input id="ae_limit_us" type="range" min="2000" max="33000" step="500"/></div>
      <div class="row"><label>Auto Max ISO <span class="v" id="v_ae_max_iso"></span></label><input id="ae_max_iso" type="range" min="100" max="1600" step="100"/></div>
      <div class="row"><label>Exposure Compensation (EV) <span class="v" id="v_ae_comp"></span></label><input id="ae_comp" type="range" min="-9" max="9" step="1"/></div>
      <div class="row"><label>Metering Region</label>
        <select id="ae_region">
          <option value="full">Full Frame</option>
          <option value="center">Center Weighted (50%)</option>
          <option value="upper">Upper Center</option>
          <option value="lower">Lower Center</option>
        </select>
      </div>
      <div class="row"><label>Manual Shutter (µs) <span class="v" id="v_exp_us"></span></label><input id="exp_us" type="range" min="500" max="33000" step="250"/></div>
      <div class="row"><label>Manual ISO / Gain <span class="v" id="v_iso"></span></label><input id="iso" type="range" min="100" max="1600" step="50"/></div>
      <div class="row"><label>PowerLine Anti-Flicker</label>
        <select id="antibanding">
          <option value="60hz">60 Hz (US / NTSC)</option>
          <option value="50hz">50 Hz (EU / PAL)</option>
          <option value="auto">Auto</option>
          <option value="off">Off</option>
        </select>
      </div>
    </div>

    <div class="card">
      <h2>White Balance &amp; Color (Video Proc Amp)</h2>
      <div class="row"><label>White Balance Preset</label>
        <select id="awb_mode">
          <option value="auto">Auto WB</option>
          <option value="daylight">Daylight</option>
          <option value="cloudy">Cloudy</option>
          <option value="shade">Shade</option>
          <option value="incandescent">Incandescent / Warm Bulb</option>
          <option value="fluorescent">Fluorescent</option>
          <option value="warm_fluorescent">Warm Fluorescent</option>
          <option value="twilight">Twilight</option>
          <option value="manual">Manual Kelvin</option>
        </select>
      </div>
      <div class="checkrow">
        <label><input type="checkbox" id="awb_lock"/> Lock Auto White Balance (AWB Lock)</label>
      </div>
      <div class="row"><label>Manual WB Temp (K) <span class="v" id="v_wb_kelvin"></span></label><input id="wb_kelvin" type="range" min="1800" max="10000" step="100"/></div>
      <div class="row"><label>Brightness <span class="v" id="v_brightness"></span></label><input id="brightness" type="range" min="-10" max="10" step="1"/></div>
      <div class="row"><label>Contrast <span class="v" id="v_contrast"></span></label><input id="contrast" type="range" min="-10" max="10" step="1"/></div>
      <div class="row"><label>Saturation <span class="v" id="v_saturation"></span></label><input id="saturation" type="range" min="-10" max="10" step="1"/></div>
      <div class="row"><label>Sharpness <span class="v" id="v_sharpness"></span></label><input id="sharpness" type="range" min="0" max="4" step="1"/></div>
      <div class="row"><label>Luma Denoise <span class="v" id="v_luma_denoise"></span></label><input id="luma_denoise" type="range" min="0" max="4" step="1"/></div>
      <div class="row"><label>Chroma Denoise <span class="v" id="v_chroma_denoise"></span></label><input id="chroma_denoise" type="range" min="0" max="4" step="1"/></div>
    </div>

    <div class="card">
      <h2>Focus &amp; Picture Profile</h2>
      <div class="row"><label>Focus Mode</label>
        <select id="af_mode">
          <option value="continuous_video">Continuous Video AF</option>
          <option value="continuous_picture">Continuous Picture AF</option>
          <option value="auto">Single Auto Focus</option>
          <option value="macro">Macro AF</option>
          <option value="manual">Manual Focus</option>
        </select>
      </div>
      <div class="row"><label>Manual Focus (0=far, 255=near) <span class="v" id="v_focus"></span></label><input id="focus" type="range" min="0" max="255" step="1"/></div>
      <div class="row"><label>AF Focus Region</label>
        <select id="af_region">
          <option value="full">Full Frame</option>
          <option value="center">Center (50%)</option>
          <option value="upper">Upper Center (Face)</option>
          <option value="lower">Lower Center</option>
        </select>
      </div>
      <div class="row" style="margin-top:10px">
        <button id="btnAf" style="width:100%">Trigger One-Shot Auto Focus</button>
      </div>
      <div class="row"><label>Scene Profile</label>
        <select id="scene_mode">
          <option value="off">Default / Off</option>
          <option value="face_priority">Face Priority</option>
          <option value="portrait">Portrait</option>
          <option value="night">Night / Low Light</option>
          <option value="night_portrait">Night Portrait</option>
          <option value="candlelight">Candlelight</option>
          <option value="sports">Sports / Fast Motion</option>
          <option value="action">Action</option>
          <option value="steadyphoto">Steady Photo</option>
        </select>
      </div>
      <div class="row"><label>Color Effect</label>
        <select id="effect_mode">
          <option value="off">None (Natural)</option>
          <option value="mono">Monochrome / B&amp;W</option>
          <option value="sepia">Sepia</option>
          <option value="negative">Negative</option>
          <option value="aqua">Aqua</option>
          <option value="posterize">Posterize</option>
          <option value="solarize">Solarize</option>
        </select>
      </div>
    </div>
  </div>

  <div class="bar">
    <button id="btnReset">Reset Image Defaults</button>
    <button class="danger" id="btnStock">Revert to Stock Opal (4K30)</button>
    <button class="primary" id="btnReconnect" style="display:none">Reconnect Custom Firmware</button>
  </div>
</div>
<script>
const liveRanges = ["ae_limit_us","ae_max_iso","ae_comp","exp_us","iso","focus","wb_kelvin","brightness","contrast","saturation","sharpness","luma_denoise","chroma_denoise"];
const liveSelects = ["ae_auto","ae_region","antibanding","af_mode","af_region","awb_mode","scene_mode","effect_mode"];
const liveChecks = ["ae_lock","awb_lock"];
let state = {};
let presetsMeta = [];
let timer = null;

function buildPresetDropdown(presets) {
  const sel = document.getElementById("preset");
  sel.innerHTML = "";
  const groups = {};
  for (const p of presets) {
    if (!groups[p.group]) {
      groups[p.group] = document.createElement("optgroup");
      groups[p.group].label = p.group;
      sel.appendChild(groups[p.group]);
    }
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.label;
    groups[p.group].appendChild(opt);
  }
}

function render() {
  for (const k of liveRanges) {
    const el = document.getElementById(k);
    if (el && state[k] !== undefined) {
      el.value = state[k];
      document.getElementById("v_" + k).textContent = state[k];
    }
  }
  for (const k of liveSelects) {
    const el = document.getElementById(k);
    if (el && state[k] !== undefined) el.value = String(state[k]);
  }
  for (const k of liveChecks) {
    const el = document.getElementById(k);
    if (el && state[k] !== undefined) el.checked = Boolean(state[k]);
  }
  if (state.preset) document.getElementById("preset").value = state.preset;
  if (state.orientation) document.getElementById("orientation").value = state.orientation;
  if (state.y_shift !== undefined) {
    document.getElementById("y_shift").value = state.y_shift;
    document.getElementById("v_y_shift").textContent = state.y_shift;
  }
}

async function pushLive() {
  await fetch("/api/settings", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(state) });
}
function schedulePush() { clearTimeout(timer); timer = setTimeout(pushLive, 60); }

for (const k of liveRanges) {
  document.getElementById(k).addEventListener("input", e => {
    state[k] = Number(e.target.value);
    document.getElementById("v_" + k).textContent = state[k];
    schedulePush();
  });
}
for (const k of liveSelects) {
  document.getElementById(k).addEventListener("change", e => {
    state[k] = k === "ae_auto" ? (e.target.value === "true") : e.target.value;
    pushLive();
  });
}
for (const k of liveChecks) {
  document.getElementById(k).addEventListener("change", e => {
    state[k] = Boolean(e.target.checked);
    pushLive();
  });
}
document.getElementById("y_shift").addEventListener("input", e => {
  document.getElementById("v_y_shift").textContent = e.target.value;
});

document.getElementById("btnApplyMode").onclick = async () => {
  const payload = {
    preset: document.getElementById("preset").value,
    orientation: document.getElementById("orientation").value,
    y_shift: Number(document.getElementById("y_shift").value),
  };
  document.getElementById("statePill").className = "pill busy";
  document.getElementById("statePill").textContent = "Switching mode (~3s)...";
  const r = await fetch("/api/mode", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload) });
  state = await r.json();
  render();
  pollStatus();
};

document.getElementById("btnAf").onclick = () => fetch("/api/af-trigger", { method: "POST" });

document.getElementById("btnReset").onclick = async () => {
  const r = await fetch("/api/reset", { method: "POST" });
  state = await r.json();
  render();
};

document.getElementById("btnStock").onclick = async () => {
  await fetch("/api/stock", { method: "POST" });
  pollStatus();
};

document.getElementById("btnReconnect").onclick = async () => {
  await fetch("/api/reconnect", { method: "POST" });
  pollStatus();
};

async function pollStatus() {
  try {
    const s = await (await fetch("/api/status")).json();
    const pill = document.getElementById("statePill");
    document.getElementById("camName").textContent = s.camera_name;
    document.getElementById("btnStock").style.display = s.state === "stock" ? "none" : "";
    document.getElementById("btnReconnect").style.display = s.state === "stock" ? "" : "none";
    if (s.state === "live") {
      pill.className = "pill";
      pill.textContent = `${s.uvc_w}×${s.uvc_h} @ ${s.target_fps}fps · ${s.fov_note}`;
      document.getElementById("stat").textContent = `Chip: ${s.temp_c}°C | Orientation: ${s.orientation}`;
    } else if (s.state === "switching" || s.state === "booting") {
      pill.className = "pill busy";
      pill.textContent = "Booting RAM firmware...";
      document.getElementById("stat").textContent = s.message || "Switching...";
    } else if (s.state === "stock") {
      pill.className = "pill off";
      pill.textContent = "Stock Opal C1 (4K30)";
      document.getElementById("stat").textContent = "Custom firmware released — select 'Opal C1' in OBS or click Reconnect";
    } else {
      pill.className = "pill off";
      pill.textContent = "Error";
      document.getElementById("stat").textContent = s.message || "Worker stopped";
    }
  } catch {}
}

async function init() {
  presetsMeta = await (await fetch("/api/presets")).json();
  buildPresetDropdown(presetsMeta);
  state = await (await fetch("/api/settings")).json();
  render();
  await pollStatus();
  setInterval(pollStatus, 2000);
}
init();
</script>
</body>
</html>
"""


def load_settings() -> dict[str, Any]:
    s = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.exists():
        try:
            saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                s.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
        except Exception:
            pass
    try:
        s["preset"] = resolve_preset_id(str(s.get("preset", "1440p50")))
    except Exception:
        s["preset"] = "1440p50"
    return s


def save_settings(s: dict[str, Any]) -> None:
    try:
        SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")
    except Exception:
        pass


def compute_region(region_name: str, w: int, h: int) -> tuple[int, int, int, int]:
    if region_name == "center":
        return (w // 4, h // 4, w // 2, h // 2)
    if region_name == "upper":
        return (w // 4, h // 8, w // 2, h // 2)
    if region_name == "lower":
        return (w // 4, (h * 3) // 8, w // 2, h // 2)
    return (0, 0, w, h)


def build_control(
    dai: Any,
    s: dict[str, Any],
    sensor_w: int,
    sensor_h: int,
    changed_keys: set[str] | None = None,
):
    """Build a CameraControl message.

    When changed_keys is provided, only emit commands for the modified fields so
    adjusting EV compensation / brightness / sliders never re-triggers setAutoExposureEnable(),
    setSceneMode(UNSUPPORTED), or setAutoFocusMode(), which otherwise cause 3A flicker/resets.
    """
    ctrl = dai.CameraControl()
    all_keys = changed_keys is None

    def want(*keys: str) -> bool:
        return all_keys or any(k in changed_keys for k in keys)  # type: ignore[arg-type]

    if s["ae_auto"]:
        if want("ae_auto"):
            ctrl.setAutoExposureEnable()
        if want("ae_auto", "ae_limit_us"):
            ctrl.setAutoExposureLimit(int(s["ae_limit_us"]))
        if want("ae_auto", "ae_max_iso"):
            ctrl.setAutoExposureMaxISO(int(s["ae_max_iso"]))
        if want("ae_auto", "ae_comp"):
            ctrl.setAutoExposureCompensation(int(s["ae_comp"]))
        if want("ae_auto", "ae_lock"):
            ctrl.setAutoExposureLock(bool(s.get("ae_lock", False)))
        if want("ae_region"):
            try:
                rx, ry, rw, rh = compute_region(str(s.get("ae_region", "full")), sensor_w, sensor_h)
                ctrl.setAutoExposureRegion(rx, ry, rw, rh)
            except Exception:
                pass
    else:
        if want("ae_auto", "exp_us", "iso"):
            ctrl.setAutoExposureLock(False)
            ctrl.setManualExposure(int(s["exp_us"]), int(s["iso"]))

    af_mode = str(s.get("af_mode", "continuous_video"))
    if af_mode == "manual":
        if want("af_mode", "focus"):
            ctrl.setManualFocus(int(s["focus"]))
    else:
        if want("af_mode"):
            af_map = {
                "continuous_video": dai.CameraControl.AutoFocusMode.CONTINUOUS_VIDEO,
                "continuous_picture": dai.CameraControl.AutoFocusMode.CONTINUOUS_PICTURE,
                "auto": dai.CameraControl.AutoFocusMode.AUTO,
                "macro": dai.CameraControl.AutoFocusMode.MACRO,
            }
            ctrl.setAutoFocusMode(af_map.get(af_mode, dai.CameraControl.AutoFocusMode.CONTINUOUS_VIDEO))
        if want("af_region"):
            try:
                fx, fy, fw, fh = compute_region(str(s.get("af_region", "full")), sensor_w, sensor_h)
                ctrl.setAutoFocusRegion(fx, fy, fw, fh)
            except Exception:
                pass

    awb_mode = str(s.get("awb_mode", "auto"))
    if awb_mode == "manual":
        if want("awb_mode", "wb_kelvin"):
            ctrl.setAutoWhiteBalanceLock(False)
            ctrl.setManualWhiteBalance(int(s["wb_kelvin"]))
    else:
        if want("awb_mode"):
            awb_map = {
                "auto": dai.CameraControl.AutoWhiteBalanceMode.AUTO,
                "daylight": dai.CameraControl.AutoWhiteBalanceMode.DAYLIGHT,
                "cloudy": dai.CameraControl.AutoWhiteBalanceMode.CLOUDY_DAYLIGHT,
                "shade": dai.CameraControl.AutoWhiteBalanceMode.SHADE,
                "incandescent": dai.CameraControl.AutoWhiteBalanceMode.INCANDESCENT,
                "fluorescent": dai.CameraControl.AutoWhiteBalanceMode.FLUORESCENT,
                "warm_fluorescent": dai.CameraControl.AutoWhiteBalanceMode.WARM_FLUORESCENT,
                "twilight": dai.CameraControl.AutoWhiteBalanceMode.TWILIGHT,
            }
            ctrl.setAutoWhiteBalanceMode(awb_map.get(awb_mode, dai.CameraControl.AutoWhiteBalanceMode.AUTO))
        if want("awb_mode", "awb_lock"):
            ctrl.setAutoWhiteBalanceLock(bool(s.get("awb_lock", False)))

    if want("antibanding"):
        ab_map = {
            "60hz": dai.CameraControl.AntiBandingMode.MAINS_60_HZ,
            "50hz": dai.CameraControl.AntiBandingMode.MAINS_50_HZ,
            "auto": dai.CameraControl.AntiBandingMode.AUTO,
            "off": dai.CameraControl.AntiBandingMode.OFF,
        }
        ctrl.setAntiBandingMode(ab_map.get(str(s["antibanding"]), dai.CameraControl.AntiBandingMode.MAINS_60_HZ))

    if want("scene_mode"):
        scene_map = {
            "off": dai.CameraControl.SceneMode.UNSUPPORTED,
            "face_priority": dai.CameraControl.SceneMode.FACE_PRIORITY,
            "portrait": dai.CameraControl.SceneMode.PORTRAIT,
            "night": dai.CameraControl.SceneMode.NIGHT,
            "night_portrait": dai.CameraControl.SceneMode.NIGHT_PORTRAIT,
            "candlelight": dai.CameraControl.SceneMode.CANDLELIGHT,
            "sports": dai.CameraControl.SceneMode.SPORTS,
            "action": dai.CameraControl.SceneMode.ACTION,
            "steadyphoto": dai.CameraControl.SceneMode.STEADYPHOTO,
        }
        sc = scene_map.get(str(s.get("scene_mode", "off")))
        if sc is not None and not (all_keys and str(s.get("scene_mode", "off")) == "off"):
            ctrl.setSceneMode(sc)

    if want("effect_mode"):
        eff_map = {
            "off": dai.CameraControl.EffectMode.OFF,
            "mono": dai.CameraControl.EffectMode.MONO,
            "sepia": dai.CameraControl.EffectMode.SEPIA,
            "negative": dai.CameraControl.EffectMode.NEGATIVE,
            "aqua": dai.CameraControl.EffectMode.AQUA,
            "posterize": dai.CameraControl.EffectMode.POSTERIZE,
            "solarize": dai.CameraControl.EffectMode.SOLARIZE,
        }
        ef = eff_map.get(str(s.get("effect_mode", "off")))
        if ef is not None:
            ctrl.setEffectMode(ef)

    if want("brightness"):
        ctrl.setBrightness(int(s["brightness"]))
    if want("contrast"):
        ctrl.setContrast(int(s["contrast"]))
    if want("saturation"):
        ctrl.setSaturation(int(s["saturation"]))
    if want("sharpness"):
        ctrl.setSharpness(int(s["sharpness"]))
    if want("luma_denoise"):
        ctrl.setLumaDenoise(int(s["luma_denoise"]))
    if want("chroma_denoise"):
        ctrl.setChromaDenoise(int(s["chroma_denoise"]))
    return ctrl


def run_worker(args: argparse.Namespace) -> int:
    """Isolated camera subprocess with DEPTHAI_DEVICE_BINARY already set by supervisor."""
    import depthai as dai  # type: ignore

    pid = resolve_preset_id(args.preset)
    preset = PRESETS[pid]
    prof = SENSOR_PROFILES[preset.sensor_profile]
    sensor_fps = float(args.sensor_fps) if args.sensor_fps is not None else prof.sensor_fps

    orient_map = {
        "upright": dai.CameraImageOrientation.ROTATE_180_DEG,
        "upright_mirror": dai.CameraImageOrientation.VERTICAL_FLIP,
        "normal": dai.CameraImageOrientation.NORMAL,
        "mirror": dai.CameraImageOrientation.HORIZONTAL_MIRROR,
    }
    orient = orient_map.get(args.orientation, dai.CameraImageOrientation.ROTATE_180_DEG)

    bc = dai.BoardConfig()
    bc.uvc = dai.BoardConfig.UVC(preset.uvc_w, preset.uvc_h)
    bc.uvc.frameType = dai.ImgFrame.Type.NV12
    bc.uvc.cameraName = args.name
    bc.uvc.enable = True

    cfg = dai.Device.Config()
    cfg.board = bc

    stop_ev = threading.Event()

    def _sig(_s, _f):
        stop_ev.set()

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    def emit(obj: dict[str, Any]) -> None:
        print("@@JSON@@" + json.dumps(obj), flush=True)

    try:
        with dai.Device(cfg) as dev:
            with dai.Pipeline(dev) as p:
                p.setBoardConfig(bc)
                cam = p.create(dai.node.Camera).build(
                    dai.CameraBoardSocket.CAM_A,
                    sensorResolution=(3840, 2160),
                    sensorFps=sensor_fps,
                )
                cam.setImageOrientation(orient)
                out = cam.requestOutput(
                    (preset.uvc_w, preset.uvc_h),
                    type=dai.ImgFrame.Type.NV12,
                    resizeMode=dai.ImgResizeMode.STRETCH,
                    fps=sensor_fps,
                )
                uvc = p.create(dai.node.UVC)
                out.link(uvc.input)
                ctrl_q = cam.inputControl.createInputQueue()

                p.start()
                emit({"event": "ready", "preset": pid})

                def stdin_loop():
                    for line in sys.stdin:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            msg = json.loads(line)
                            op = msg.get("op")
                            if op == "settings":
                                ch = set(msg["changed"]) if msg.get("changed") is not None else None
                                ctrl_q.send(build_control(dai, msg["data"], prof.out_w, prof.out_h, changed_keys=ch))
                            elif op == "af_trigger":
                                c = dai.CameraControl()
                                c.setAutoFocusMode(dai.CameraControl.AutoFocusMode.AUTO)
                                c.setAutoFocusTrigger()
                                ctrl_q.send(c)
                            elif op == "stop":
                                stop_ev.set()
                                break
                        except Exception as e:
                            emit({"event": "warn", "message": str(e)})
                    stop_ev.set()

                t_in = threading.Thread(target=stdin_loop, daemon=True)
                t_in.start()

                last_temp = 0.0
                while not stop_ev.is_set() and p.isRunning():
                    now = time.monotonic()
                    if now - last_temp >= 2.0:
                        last_temp = now
                        try:
                            temp = dev.getChipTemperature()
                            emit({"event": "temp", "temp_c": f"{temp.average:.1f}"})
                        except Exception:
                            pass
                    time.sleep(0.15)
    except Exception as e:
        emit({"event": "error", "message": str(e)})
        return 1
    return 0


class WorkerManager:
    def __init__(self, camera_name: str, sensor_fps_override: float | None):
        self.camera_name = camera_name
        self.sensor_fps_override = sensor_fps_override
        self.lock = threading.Lock()
        self.proc: subprocess.Popen[str] | None = None
        self.settings = load_settings()
        self.state = "booting"
        self.temp_c = "--"
        self.message = ""
        self.desired_running = True

    def status_dict(self) -> dict[str, Any]:
        with self.lock:
            p = PRESETS[self.settings["preset"]]
            return {
                "state": self.state,
                "camera_name": self.camera_name,
                "preset": p.id,
                "label": p.label,
                "uvc_w": p.uvc_w,
                "uvc_h": p.uvc_h,
                "target_fps": p.target_fps,
                "fov_note": p.fov_note,
                "orientation": self.settings["orientation"],
                "y_shift": self.settings["y_shift"],
                "temp_c": self.temp_c,
                "message": self.message,
            }

    def _send_to_worker(self, obj: dict[str, Any]) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None and proc.stdin is not None:
            try:
                proc.stdin.write(json.dumps(obj) + "\n")
                proc.stdin.flush()
            except Exception:
                pass

    def stop_worker(self, next_state: str = "stock") -> None:
        with self.lock:
            if next_state == "stock":
                self.desired_running = False
            proc = self.proc
            self.proc = None
            self.state = next_state
            self.temp_c = "--"
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.write(json.dumps({"op": "stop"}) + "\n")
                    proc.stdin.flush()
                proc.wait(timeout=4.0)
            except Exception:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except Exception:
                    proc.kill()
            time.sleep(1.0)

    def start_worker(self) -> None:
        with self.lock:
            self.desired_running = True

        self.stop_worker(next_state="switching")
        with self.lock:
            preset_id = self.settings["preset"]
            orientation = self.settings["orientation"]
            y_shift = int(self.settings["y_shift"])
            self.state = "booting"
            self.message = f"Preparing {preset_id}..."

        patched_fw = ensure_patched_firmware(FW_DIR, preset_id=preset_id, y_shift_raw=y_shift)
        env = os.environ.copy()
        env["DEPTHAI_DEVICE_BINARY"] = str(patched_fw)
        env.setdefault("DEPTHAI_LEVEL", "warn")

        cmd = [
            sys.executable, "-u", str(Path(__file__).resolve()),
            "--worker",
            "--preset", preset_id,
            "--orientation", orientation,
            "--name", self.camera_name,
        ]
        if self.sensor_fps_override is not None:
            cmd += ["--sensor-fps", str(self.sensor_fps_override)]

        p_meta = PRESETS[preset_id]
        print(f"[opal-deck] Booting {p_meta.id} ({p_meta.uvc_w}x{p_meta.uvc_h} @ {p_meta.target_fps}fps, {p_meta.fov_note}) -> {patched_fw.name}", flush=True)
        cflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            creationflags=cflags,
        )
        with self.lock:
            self.proc = proc

        ready_ev = threading.Event()

        def reader():
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("@@JSON@@"):
                    try:
                        ev = json.loads(line[8:])
                    except Exception:
                        continue
                    etype = ev.get("event")
                    if etype == "ready":
                        with self.lock:
                            if self.proc is proc:
                                self.state = "live"
                                self.message = ""
                                self._send_to_worker({"op": "settings", "data": self.settings})
                        print(f"[opal-deck] LIVE: '{self.camera_name}' -> {p_meta.label}", flush=True)
                        ready_ev.set()
                    elif etype == "temp":
                        with self.lock:
                            if self.proc is proc:
                                self.temp_c = str(ev.get("temp_c", "--"))
                    elif etype == "error":
                        with self.lock:
                            if self.proc is proc:
                                self.state = "error"
                                self.message = str(ev.get("message", "Unknown error"))
                        print(f"[opal-deck] Worker error: {ev.get('message')}", flush=True)
                        ready_ev.set()
                else:
                    if "error" in line.lower() or "overriding firmware" in line.lower():
                        print(f"  [worker] {line}", flush=True)
            with self.lock:
                if self.proc is proc and self.state == "live":
                    self.state = "error"
                    self.message = "Camera worker exited unexpectedly"
            ready_ev.set()

        threading.Thread(target=reader, daemon=True).start()
        ready_ev.wait(timeout=12.0)

    def apply_live_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            changed: list[str] = []
            for k, v in patch.items():
                if k in DEFAULT_SETTINGS and k not in ("preset", "orientation", "y_shift"):
                    if self.settings.get(k) != v:
                        self.settings[k] = v
                        changed.append(k)
            save_settings(self.settings)
            if changed:
                self._send_to_worker({"op": "settings", "data": self.settings, "changed": changed})
            return dict(self.settings)

    def switch_mode(self, preset: str | None, orientation: str | None, y_shift: int | None) -> dict[str, Any]:
        with self.lock:
            old_preset = self.settings["preset"]
            if preset is not None:
                self.settings["preset"] = resolve_preset_id(preset)
                if self.settings["preset"] != old_preset:
                    # Update recommended shutter cap when changing FPS tier
                    self.settings["ae_limit_us"] = PRESETS[self.settings["preset"]].default_ae_limit_us
            if orientation in ("upright", "upright_mirror", "normal", "mirror"):
                self.settings["orientation"] = orientation
            if y_shift is not None:
                self.settings["y_shift"] = max(-600, min(600, int(y_shift)))
            save_settings(self.settings)
        self.start_worker()
        with self.lock:
            return dict(self.settings)

    def trigger_af(self) -> None:
        with self.lock:
            self._send_to_worker({"op": "af_trigger"})

    def reset_image_defaults(self) -> dict[str, Any]:
        with self.lock:
            keep_preset = self.settings["preset"]
            keep_orient = self.settings["orientation"]
            keep_y = self.settings["y_shift"]
            self.settings.clear()
            self.settings.update(DEFAULT_SETTINGS)
            self.settings["preset"] = keep_preset
            self.settings["orientation"] = keep_orient
            self.settings["y_shift"] = keep_y
            self.settings["ae_limit_us"] = PRESETS[keep_preset].default_ae_limit_us
            save_settings(self.settings)
            self._send_to_worker({"op": "settings", "data": self.settings})
            return dict(self.settings)


def run_supervisor(args: argparse.Namespace) -> int:
    mgr = WorkerManager(camera_name=args.name, sensor_fps_override=args.sensor_fps)

    # Apply any explicit CLI startup overrides
    if args.mode is not None:
        mgr.settings["preset"] = resolve_preset_id(args.mode)
        if not SETTINGS_FILE.exists():
            mgr.settings["ae_limit_us"] = PRESETS[mgr.settings["preset"]].default_ae_limit_us
    if args.no_flip:
        mgr.settings["orientation"] = "normal"
    if args.y_shift is not None:
        mgr.settings["y_shift"] = max(-600, min(600, int(args.y_shift)))
    if args.exposure_us is not None:
        mgr.settings["ae_auto"] = False
        mgr.settings["exp_us"] = args.exposure_us
    if args.iso is not None:
        mgr.settings["iso"] = args.iso
    if args.focus is not None:
        mgr.settings["af_mode"] = "manual"
        mgr.settings["focus"] = args.focus
    if args.wb is not None:
        mgr.settings["awb_mode"] = "manual"
        mgr.settings["wb_kelvin"] = args.wb
    save_settings(mgr.settings)

    stop_event = threading.Event()

    def handle_sig(_sig, _frame):
        stop_event.set()

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    presets_payload = [
        {
            "id": p.id,
            "label": p.label,
            "group": p.group,
            "uvc_w": p.uvc_w,
            "uvc_h": p.uvc_h,
            "target_fps": p.target_fps,
            "fov_note": p.fov_note,
        }
        for p in PRESETS.values()
    ]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            return

        def _send_json(self, obj: Any, code: int = 200):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                raw = CONTROL_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            elif self.path == "/api/presets":
                self._send_json(presets_payload)
            elif self.path == "/api/settings":
                with mgr.lock:
                    self._send_json(dict(mgr.settings))
            elif self.path == "/api/status":
                self._send_json(mgr.status_dict())
            else:
                self.send_error(404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                data = {}

            if self.path == "/api/settings":
                try:
                    self._send_json(mgr.apply_live_settings(data))
                except Exception as e:
                    self._send_json({"error": str(e)}, 400)
            elif self.path == "/api/mode":
                try:
                    out = mgr.switch_mode(data.get("preset"), data.get("orientation"), data.get("y_shift"))
                    self._send_json(out)
                except Exception as e:
                    self._send_json({"error": str(e)}, 400)
            elif self.path == "/api/af-trigger":
                mgr.trigger_af()
                self._send_json({"ok": True})
            elif self.path == "/api/reset":
                self._send_json(mgr.reset_image_defaults())
            elif self.path == "/api/stock":
                mgr.stop_worker(next_state="stock")
                self._send_json({"ok": True})
            elif self.path == "/api/reconnect":
                mgr.start_worker()
                self._send_json({"ok": True})
            else:
                self.send_error(404)

    server = None
    if args.port > 0:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"[opal-deck] Control Deck UI: http://127.0.0.1:{args.port}", flush=True)

    mgr.start_worker()
    print("[opal-deck] Press Ctrl+C to stop and revert Opal C1 to stock 4K30 UVC.", flush=True)

    try:
        last_retry = time.monotonic()
        while not stop_event.is_set():
            time.sleep(0.5)
            now = time.monotonic()
            with mgr.lock:
                should_retry = mgr.desired_running and mgr.state == "error"
            if should_retry and now - last_retry >= 4.0:
                last_retry = now
                print("[opal-deck] Camera disconnected/waiting — retrying RAM boot...", flush=True)
                mgr.start_worker()
    finally:
        mgr.stop_worker(next_state="stock")
        if server:
            server.shutdown()
            server.server_close()

    print("[opal-deck] Stopped cleanly (Opal C1 returned to stock UVC).", flush=True)
    return 0


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Opal C1 Multi-Mode High-FPS UVC Daemon + Control Deck")
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--preset", default="1440p50", help=argparse.SUPPRESS)
    ap.add_argument("--orientation", default="upright", help=argparse.SUPPRESS)
    ap.add_argument("--mode", default=None, help=f"Startup preset ({', '.join(PRESETS)} | zerocrop50 | wide60)")
    ap.add_argument("--name", default="Opal C1 1440p60", help="Windows UVC webcam device name")
    ap.add_argument("--port", type=int, default=8791, help="Local HTTP Control Deck port (0 to disable)")
    ap.add_argument("--sensor-fps", type=float, default=None, help="Override calibrated IMX582 sensorFps")
    ap.add_argument("--no-flip", action="store_true", help="Disable default 180-degree rotation")
    ap.add_argument("--y-shift", type=int, default=None, help="Vertical analog window shift (-600..+600 raw rows)")
    ap.add_argument("--exposure-us", type=int, default=None, help="Override with manual exposure (microseconds)")
    ap.add_argument("--iso", type=int, default=None, help="Manual ISO (100-1600)")
    ap.add_argument("--focus", type=int, default=None, help="Manual focus lens position (0-255)")
    ap.add_argument("--wb", type=int, default=None, help="Manual white balance (Kelvin)")
    return ap.parse_args()


if __name__ == "__main__":
    a = parse_args()
    raise SystemExit(run_worker(a) if a.worker else run_supervisor(a))
