"""Extract and patch Luxonis RVC2 firmware for Opal C1 (LCM48 / Sony IMX582) multi-mode UVC.

All modifications are RAM-only (loaded via DEPTHAI_DEVICE_BINARY over USB).
Nothing is ever flashed to the camera; unplugging or closing the daemon reverts to stock Opal UVC.

Every preset patches the real M6 2x2 QBC base table (@ 0x50c6dc) and keeps stock MIPI PLL_IOP=369.
"""

from __future__ import annotations

import hashlib
import io
import lzma
import re
import struct
import tarfile
from dataclasses import dataclass
from pathlib import Path

EXPECTED_FWP_HASH = "8a9231764bed9b25e1d54ead3e7e79116b8df41b"
DATA_RAM_DELTA = 0x83D71210  # .data RAM base (0x8426ef80) - file payload offset (0x4fdd70)


@dataclass(frozen=True)
class SensorProfile:
    tag: str
    dig_w: int
    dig_h: int
    out_w: int
    out_h: int
    scale_mode: int  # 0x0401: 0=off, 2=H+V on-sensor scaler
    scale_m: int     # 0x0405: ratio = 16 / scale_m
    ivt_mpy: int     # 0x0306/0x0307 (stock 360)
    line_ns: int     # calibrated line_ns = 10580 * (360 / ivt_mpy)
    vts: int         # FRM_LENGTH_LINES
    sensor_fps: float


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    group: str
    uvc_w: int
    uvc_h: int
    target_fps: int
    fov_note: str
    sensor_profile: str
    default_ae_limit_us: int


SENSOR_PROFILES: dict[str, SensorProfile] = {
    # 100% zero-crop full 3840x2160 -> IMX582 on-sensor H+V scaler (2/3) -> 2560x1440 @ ~50fps
    "zc50": SensorProfile(
        tag="zc50",
        dig_w=3840, dig_h=2160,
        out_w=2560, out_h=1440,
        scale_mode=2, scale_m=24,
        ivt_mpy=426, line_ns=8941, vts=2210, sensor_fps=59.5,
    ),
    # 100% zero-crop full 3840x2160 -> IMX582 on-sensor H+V scaler (2/3) -> 2560x1440 @ 30fps (stock clocks!)
    "zc30": SensorProfile(
        tag="zc30",
        dig_w=3840, dig_h=2160,
        out_w=2560, out_h=1440,
        scale_mode=2, scale_m=24,
        ivt_mpy=360, line_ns=10580, vts=3150, sensor_fps=59.5,
    ),
    # 1.25x mild centered wide 3072x1728 -> ISP supersampled -> 60.0 fps (tear-free 60fps ceiling)
    "w60": SensorProfile(
        tag="w60",
        dig_w=3072, dig_h=1728,
        out_w=3072, out_h=1728,
        scale_mode=0, scale_m=16,
        ivt_mpy=420, line_ns=9069, vts=1838, sensor_fps=60.0,
    ),
    # 100% zero-crop native unscaled 3840x2160 (stock clocks)
    "4k": SensorProfile(
        tag="4k",
        dig_w=3840, dig_h=2160,
        out_w=3840, out_h=2160,
        scale_mode=0, scale_m=16,
        ivt_mpy=360, line_ns=10580, vts=3150, sensor_fps=59.5,
    ),
}

PRESETS: dict[str, Preset] = {
    "1440p50": Preset(
        id="1440p50",
        label="2K 1440p @ 50fps — Zero Crop (Recommended)",
        group="2K / 1440p",
        uvc_w=2560, uvc_h=1440, target_fps=50,
        fov_note="100% Zero Crop (Full 4K FOV)",
        sensor_profile="zc50",
        default_ae_limit_us=19500,
    ),
    "1440p30": Preset(
        id="1440p30",
        label="2K 1440p @ 30fps — Zero Crop (Stock Clocks)",
        group="2K / 1440p",
        uvc_w=2560, uvc_h=1440, target_fps=30,
        fov_note="100% Zero Crop (Full 4K FOV)",
        sensor_profile="zc30",
        default_ae_limit_us=32000,
    ),
    "1440p60": Preset(
        id="1440p60",
        label="2K 1440p @ 60fps — 1.25× Wide Supersampled",
        group="2K / 1440p",
        uvc_w=2560, uvc_h=1440, target_fps=60,
        fov_note="1.25× Centered Wide (3072×1728 → 1440p)",
        sensor_profile="w60",
        default_ae_limit_us=16000,
    ),
    "1080p50": Preset(
        id="1080p50",
        label="1080p @ 50fps — Zero Crop",
        group="1080p",
        uvc_w=1920, uvc_h=1080, target_fps=50,
        fov_note="100% Zero Crop (Full 4K FOV)",
        sensor_profile="zc50",
        default_ae_limit_us=19500,
    ),
    "1080p30": Preset(
        id="1080p30",
        label="1080p @ 30fps — Zero Crop (Stock Clocks)",
        group="1080p",
        uvc_w=1920, uvc_h=1080, target_fps=30,
        fov_note="100% Zero Crop (Full 4K FOV)",
        sensor_profile="zc30",
        default_ae_limit_us=32000,
    ),
    "1080p60": Preset(
        id="1080p60",
        label="1080p @ 60fps — 1.25× Wide Supersampled",
        group="1080p",
        uvc_w=1920, uvc_h=1080, target_fps=60,
        fov_note="1.25× Centered Wide (3072×1728 → 1080p)",
        sensor_profile="w60",
        default_ae_limit_us=16000,
    ),
    "720p50": Preset(
        id="720p50",
        label="720p @ 50fps — Zero Crop",
        group="720p",
        uvc_w=1280, uvc_h=720, target_fps=50,
        fov_note="100% Zero Crop (Full 4K FOV)",
        sensor_profile="zc50",
        default_ae_limit_us=19500,
    ),
    "720p30": Preset(
        id="720p30",
        label="720p @ 30fps — Zero Crop (Stock Clocks)",
        group="720p",
        uvc_w=1280, uvc_h=720, target_fps=30,
        fov_note="100% Zero Crop (Full 4K FOV)",
        sensor_profile="zc30",
        default_ae_limit_us=32000,
    ),
    "720p60": Preset(
        id="720p60",
        label="720p @ 60fps — 1.25× Wide Supersampled",
        group="720p",
        uvc_w=1280, uvc_h=720, target_fps=60,
        fov_note="1.25× Centered Wide (3072×1728 → 720p)",
        sensor_profile="w60",
        default_ae_limit_us=16000,
    ),
    "4k18": Preset(
        id="4k18",
        label="4K 2160p @ ~18fps — Zero Crop Native NV12",
        group="4K / 2160p",
        uvc_w=3840, uvc_h=2160, target_fps=18,
        fov_note="100% Zero Crop Native 4K (for 4K30 use Revert to Stock)",
        sensor_profile="4k",
        default_ae_limit_us=32000,
    ),
}

PRESET_ALIASES: dict[str, str] = {
    "zerocrop50": "1440p50",
    "wide60": "1440p60",
    "2k50": "1440p50",
    "2k30": "1440p30",
    "2k60": "1440p60",
    "4k": "4k18",
    "4k30": "4k18",
}


def resolve_preset_id(name: str) -> str:
    key = name.strip().lower()
    key = PRESET_ALIASES.get(key, key)
    if key not in PRESETS:
        raise ValueError(f"Unknown preset {name!r}; valid presets: {list(PRESETS)}")
    return key


def find_depthai_core_dll() -> Path:
    import depthai  # type: ignore

    pkg_dir = Path(depthai.__file__).resolve().parent
    candidates = (
        sorted(pkg_dir.glob("depthaicore*.dll"))
        + sorted(pkg_dir.glob("libdepthai-core*.so*"))
        + sorted(pkg_dir.glob("libdepthai-core*.dylib"))
    )
    if not candidates:
        raise FileNotFoundError(f"Could not locate depthai-core shared library in {pkg_dir}")
    return candidates[0]


def extract_universal_cmd(dll_path: Path, out_orig: Path) -> Path:
    data = dll_path.read_bytes()
    for m in re.finditer(re.escape(b"\xfd7zXZ\x00"), data):
        off = m.start()
        try:
            dec = lzma.LZMADecompressor()
            raw = dec.decompress(data[off : off + 16_000_000])
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
                for member in tf.getmembers():
                    if member.name.startswith("depthai-device-openvino-universal-") and member.name.endswith(".cmd"):
                        extracted = tf.extractfile(member)
                        if extracted is None:
                            continue
                        payload = extracted.read()
                        out_orig.parent.mkdir(parents=True, exist_ok=True)
                        out_orig.write_bytes(payload)
                        print(f"[patcher] Extracted {member.name} ({len(payload):,} bytes) -> {out_orig}")
                        return out_orig
        except Exception:
            continue
    raise RuntimeError(f"Failed to find depthai-device-openvino-universal-*.cmd inside {dll_path}")


def patch_profile(orig_cmd: Path, patched_cmd: Path, profile_name: str, y_shift_raw: int = 0) -> Path:
    spec = SENSOR_PROFILES[profile_name]
    buf = bytearray(orig_cmd.read_bytes())

    def expect_eq(actual, expected, label: str) -> None:
        if actual != expected:
            raise RuntimeError(
                f"Firmware mismatch at {label}: got {actual!r}, expected {expected!r}. "
                f"Pin depthai==3.12.2 (fwp {EXPECTED_FWP_HASH})."
            )

    # 1. Unlock .rodata LCM48 THE_4_K maxFps cap (42.0 -> 70.0)
    expect_eq(struct.unpack_from("<f", buf, 0x6432A0)[0], 42.0, "rodata_maxFps@0x6432A0")
    struct.pack_into("<f", buf, 0x6432A0, 70.0)

    # 2. Patch LCM48/IMX582 M6 mode struct (@0x507084) to POST-SCALER MIPI output dims
    expect_eq(struct.unpack_from("<IIII", buf, 0x507084), (3840, 2160, 3840, 2160), "M6_dims@0x507084")
    struct.pack_into("<IIII", buf, 0x507084, spec.out_w, spec.out_h, spec.out_w, spec.out_h)
    struct.pack_into("<f", buf, 0x5070AC, 70.0)
    struct.pack_into("<I", buf, 0x5070DC, spec.line_ns)
    struct.pack_into("<I", buf, 0x5070E0, 16667)
    struct.pack_into("<I", buf, 0x5070E8, spec.vts)

    # 3. Patch M6 inline Sony IMX582 pre-scaler DIG_CROP and post-scaler X/Y_OUTPUT registers
    assert (spec.dig_w & 0xFF) == 0 and (spec.out_w & 0xFF) == 0
    expect_eq((buf[0x507218], buf[0x507210], buf[0x507208]), (0x0F, 0x08, 0x70), "M6_dig_crop")
    expect_eq((buf[0x507200], buf[0x5071F8], buf[0x5071F0]), (0x0F, 0x08, 0x70), "M6_out_size")
    buf[0x507218] = (spec.dig_w >> 8) & 0xFF
    buf[0x507210] = (spec.dig_h >> 8) & 0xFF
    buf[0x507208] = spec.dig_h & 0xFF
    buf[0x507200] = (spec.out_w >> 8) & 0xFF
    buf[0x5071F8] = (spec.out_h >> 8) & 0xFF
    buf[0x5071F0] = spec.out_h & 0xFF

    # 4. Patch REAL M6 2x2 QBC binned base table (@0x50c6dc, 518 regs, stock VTS=3622)
    expect_eq((buf[0x50e9a0], buf[0x50e998]), (0x1E, 0xC0), "real_M6_hts@0x50e9a0")
    expect_eq((buf[0x50e990], buf[0x50e988]), (0x0E, 0x26), "real_M6_vts@0x50e990")
    expect_eq((buf[0x50e8d8], buf[0x50e8d0]), (0x01, 0x68), "real_M6_ivt_mpy@0x50e8d8")
    expect_eq(buf[0x50e938], 0x10, "real_M6_scale_m@0x50e938")
    expect_eq(bytes(buf[0x50e968:0x50e970]), bytes([0x6F, 0, 0, 0, 0, 0, 0, 0]), "real_M6_pad@0x50e968")
    expect_eq(struct.unpack_from("<I", buf, 0x50e0dc + 4)[0], 0x02000344, "real_M6_reg_0x0344")
    expect_eq(struct.unpack_from("<I", buf, 0x50e0ec + 4)[0], 0x02000345, "real_M6_reg_0x0345")
    expect_eq(struct.unpack_from("<I", buf, 0x50e0fc + 4)[0], 0x02000346, "real_M6_reg_0x0346")
    expect_eq(struct.unpack_from("<I", buf, 0x50e10c + 4)[0], 0x02000347, "real_M6_reg_0x0347")
    expect_eq(struct.unpack_from("<I", buf, 0x50e1ac + 4)[0], 0x02000401, "real_M6_reg_0x0401")
    expect_eq((buf[0x50e980], buf[0x50e978]), (0x1F, 0x3F), "real_M6_X_ADD_END")
    expect_eq((buf[0x50e970], buf[0x50e968]), (0x17, 0x6F), "real_M6_Y_ADD_END")

    raw_w = spec.dig_w * 2
    raw_h = spec.dig_h * 2
    x_sta = ((8000 - raw_w) // 2) & ~15
    x_end = x_sta + raw_w - 1
    y_sta = (((6000 - raw_h) // 2) + int(y_shift_raw)) & ~7
    y_sta = max(0, min(6000 - raw_h, y_sta))
    y_end = y_sta + raw_h - 1

    buf[0x50e969] = (x_sta >> 8) & 0xFF
    buf[0x50e96a] = x_sta & 0xFF
    buf[0x50e96b] = (y_sta >> 8) & 0xFF
    buf[0x50e96c] = y_sta & 0xFF
    buf[0x50e96d] = spec.scale_mode & 0xFF
    struct.pack_into("<I", buf, 0x50e0dc + 8, 0x50e969 + DATA_RAM_DELTA)
    struct.pack_into("<I", buf, 0x50e0ec + 8, 0x50e96a + DATA_RAM_DELTA)
    struct.pack_into("<I", buf, 0x50e0fc + 8, 0x50e96b + DATA_RAM_DELTA)
    struct.pack_into("<I", buf, 0x50e10c + 8, 0x50e96c + DATA_RAM_DELTA)
    struct.pack_into("<I", buf, 0x50e1ac + 8, 0x50e96d + DATA_RAM_DELTA)

    buf[0x50e938] = spec.scale_m & 0xFF
    buf[0x50e980] = (x_end >> 8) & 0xFF
    buf[0x50e978] = x_end & 0xFF
    buf[0x50e970] = (y_end >> 8) & 0xFF
    buf[0x50e968] = y_end & 0xFF

    buf[0x50e8d8] = (spec.ivt_mpy >> 8) & 0xFF
    buf[0x50e8d0] = spec.ivt_mpy & 0xFF

    buf[0x50e990] = (spec.vts >> 8) & 0xFF
    buf[0x50e988] = spec.vts & 0xFF
    cit = max(100, spec.vts - 64)
    buf[0x50e7c0] = (cit >> 8) & 0xFF
    buf[0x50e7b8] = cit & 0xFF

    buf[0x50e930] = (spec.dig_w >> 8) & 0xFF
    buf[0x50e928] = spec.dig_w & 0xFF
    buf[0x50e920] = (spec.dig_h >> 8) & 0xFF
    buf[0x50e918] = spec.dig_h & 0xFF
    buf[0x50e910] = (spec.out_w >> 8) & 0xFF
    buf[0x50e908] = spec.out_w & 0xFF
    buf[0x50e900] = (spec.out_h >> 8) & 0xFF
    buf[0x50e8f8] = spec.out_h & 0xFF

    patched_cmd.parent.mkdir(parents=True, exist_ok=True)
    patched_cmd.write_bytes(buf)
    sha = hashlib.sha256(buf).hexdigest()[:12]
    print(
        f"[patcher] Built profile={profile_name} (dig={spec.dig_w}x{spec.dig_h} -> out={spec.out_w}x{spec.out_h} "
        f"scale=({spec.scale_mode},{spec.scale_m}) raw={x_sta}..{x_end},{y_sta}..{y_end} "
        f"ivt={spec.ivt_mpy} vts={spec.vts}) -> {patched_cmd.name} (sha256:{sha})",
        flush=True,
    )
    return patched_cmd


def ensure_patched_firmware(fw_dir: Path, preset_id: str = "1440p50", y_shift_raw: int = 0) -> Path:
    # Keep filename short: depthai-core's Windows env reader rejects DEPTHAI_DEVICE_BINARY >= 128 chars!
    pid = resolve_preset_id(preset_id)
    profile_name = PRESETS[pid].sensor_profile
    spec = SENSOR_PROFILES[profile_name]
    orig_cmd = fw_dir / "universal.cmd"
    y_norm = (int(y_shift_raw) // 8) * 8
    suffix = "" if y_norm == 0 else f"_y{y_norm:+d}"
    patched_cmd = fw_dir / f"opal_{spec.tag}{suffix}.cmd"
    if patched_cmd.exists() and patched_cmd.stat().st_size > 30_000_000:
        return patched_cmd
    if not orig_cmd.exists():
        dll = find_depthai_core_dll()
        extract_universal_cmd(dll, orig_cmd)
    return patch_profile(orig_cmd, patched_cmd, profile_name=profile_name, y_shift_raw=y_norm)


if __name__ == "__main__":
    for p_id in PRESETS:
        fw = ensure_patched_firmware(Path(__file__).resolve().parent / "firmware", preset_id=p_id)
        print(f"Ready [{p_id}]: {fw.name}")
