# Opal C1 Multi-Mode High-FPS UVC Control Deck

Unlocks high-FPS native uncompressed **NV12 USB UVC** and a full browser **Control Deck** (`http://127.0.0.1:8791`) on the **Opal C1** (Intel Movidius Myriad X RVC2 + Sony IMX582 / `LCM48` 48MP sensor) — replacing the greyed-out Windows Video Proc Amp / Camera Control dialog and adding 1-click resolution, framerate, and orientation switching.

> **100% RAM-loaded / Zero brick risk:** Firmware is patched locally and loaded into Myriad X RAM over USB via `DEPTHAI_DEVICE_BINARY`. Nothing is ever written to the Opal C1's SPI flash; click **Revert to Stock Opal (4K30)** in the Control Deck, close the daemon, or unplug USB to instantly restore stock Opal C1 UVC firmware.

## Quick Start (Windows)

```powershell
.\start.ps1
```

1. Open **http://127.0.0.1:8791** for the Control Deck (Resolution/FPS switcher, Orientation/Mirror, Vertical Framing Shift, Exposure/AE Lock/Metering, Anti-Flicker, Focus/AF Region, White Balance Presets/AWB Lock/Kelvin, Brightness/Contrast/Saturation/Sharpness/Denoise, Scene & Effect profiles, and 1-click Stock Opal revert).
2. In OBS: **Add Source → Video Capture Device → `Opal C1 1440p60`** with *Resolution/FPS Type = Device Default*.

## Built-In Output Presets (1-Click Switch in Control Deck)

| Preset | Resolution | FPS | FOV / Crop | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **`1440p50`** *(default)* | `2560×1440` | **~50 fps** | **100% Zero Crop** | Full 4K FOV via IMX582 on-sensor H+V scaler (`0x0401=2, 0x0405=24`) — max zero-crop FPS on IMX582 silicon |
| **`1440p30`** | `2560×1440` | **30 fps** | **100% Zero Crop** | Stock clocks, coolest & brightest low-light (32ms shutter) |
| **`1440p60`** | `2560×1440` | **60 fps** | **1.25× Centered Wide** | Supersampled `3072×1728 → 1440p`, true locked 60.0 fps |
| **`1080p50`** | `1920×1080` | **~50 fps** | **100% Zero Crop** | Full 4K FOV supersampled to 1080p |
| **`1080p30`** | `1920×1080` | **30 fps** | **100% Zero Crop** | Stock clocks, supersampled 1080p |
| **`1080p60`** | `1920×1080` | **60 fps** | **1.25× Centered Wide** | Supersampled `3072×1728 → 1080p`, true locked 60.0 fps |
| **`720p50`** | `1280×720` | **~50 fps** | **100% Zero Crop** | Full 4K FOV downsampled to 720p |
| **`720p30`** | `1280×720` | **30 fps** | **100% Zero Crop** | Stock clocks, lowest USB load |
| **`720p60`** | `1280×720` | **60 fps** | **1.25× Centered Wide** | True locked 60.0 fps |
| **`4k18`** | `3840×2160` | **~18 fps** | **100% Zero Crop** | Native uncompressed 4K NV12 (for stock 4K30 click *Revert to Stock Opal*) |
