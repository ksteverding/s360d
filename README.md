# s360d

Linux fan control, 2.4" LCD monitor, motherboard case-fan curve, and Ubuntu top-bar tray widget for the **MSI MEG CoreLiquid S360** AIO cooler.

## Why this exists

As far as we know, MSI does not provide a native Linux driver, LCD controller, or desktop monitoring widget for the MEG CoreLiquid S360, and mainstream Linux tools (such as `liquidctl` and the in-kernel `nct6683` driver) do not support the S360's USB devices (`0DB0:6A05` / `0DB0:9BA6`) or writable PWM fan control on MSI NCT6687D motherboards out of the box. This project was created to bridge that gap on Ubuntu/Linux.

> [!WARNING]
> **Use at your own risk.** This software directly controls hardware cooling components (AIO pump, radiator fans, and motherboard case fans) and communicates with reverse-engineered, undocumented USB-HID interfaces and motherboard Super I/O registers. Firmware differences, bugs, or misconfiguration could result in incorrect fan/pump speeds, overheating, or hardware damage. Monitor your temperatures when first testing, and note that this software is provided **"AS IS"** without warranty of any kind (see [LICENSE](LICENSE)).

## Components

- **`s360d.py`** (`/usr/local/bin/s360d`, `s360d.service`):
  - **AIO Controller (`0DB0:6A05`, `hidraw`)**: sets the firmware fan curve (`smart` by default), feeds live CPU package temperature every second, and reads pump/radiator/cap-fan RPM and liquid temperature.
  - **2.4" LCD (`0DB0:9BA6`, `libusb`)**: drives the built-in hardware monitor page with live CPU, GPU, liquid, and pump telemetry plus clock sync.
  - **Case Fans (optional, Linux `hwmon`)**: drives a motherboard PWM header (default `nct6687` / `pwm3`) from `max(curve(liquid °C), curve(GPU watts))` with fast ramp-up (`5%/s`) and smooth ramp-down (`1%/s`).

## Compatibility

| Component | Support | Notes |
|---|---|---|
| **AIO & 2.4" LCD** | Any motherboard | Connects directly over USB (`0DB0:6A05` & `0DB0:9BA6`). Tested on controller FW `0x04` and LCD FW `27`. |
| **CPU** | Intel & AMD | Auto-detects Intel (`coretemp`) and AMD Ryzen (`k10temp`, `zenpower`). |
| **GPU** | NVIDIA & AMD | Uses `nvidia-smi` for NVIDIA or `amdgpu` hwmon for AMD. On other GPUs, GPU metrics are omitted gracefully. |
| **Case Fans** | Any writable `hwmon` PWM chip | Defaults to `--case-hwmon nct6687 --case-pwm 3` (MSI Z790). On other boards, point `--case-hwmon` / `--case-pwm` at your Super I/O driver (e.g. `nct6775`, `it87`), or pass `--case-pwm 0` to keep case fans on BIOS control. |
| **Top-Bar Widget** | GNOME / Ubuntu (AppIndicator) | Requires `ubuntu-appindicators` (enabled by default on Ubuntu) or any `StatusNotifierItem`-compatible panel. |
  - **Telemetry export**: writes atomic JSON snapshots every second to `/run/s360d/status.json` (tmpfs).
- **`s360-tray.py`** (`/usr/local/bin/s360-tray`, `~/.config/systemd/user/s360-tray.service`):
  - Unprivileged GNOME/AppIndicator top-bar icon that reads `/run/s360d/status.json` and displays all AIO, case-fan, CPU, and GPU figures in a live-updating dropdown menu.

## Safety fallbacks

- The S360 controller has **no feed timeout** (if feeding stops, duties freeze at the last fed temperature). On exit or crash, `ExecStopPost=/usr/local/bin/s360d --safe` switches the AIO to mode `4` (constant, pump 100%) and hands the case-fan header back to BIOS automatic control.
- The `nct6687` kernel driver's 15-second `fan_control_watchdog` automatically restores BIOS fan control even if userspace freezes.
- Commands documented in the protocol reference as unsafe (MCU reset, ISP/bootloader mode, file deletion, factory test modes, or LCD pause) are never sent.

## Prerequisites (Ubuntu)

```bash
sudo apt install python3-usb python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1
```

For motherboard case-fan PWM write support on MSI Z790 (NCT6687D), install [`Fred78290/nct6687d`](https://github.com/Fred78290/nct6687d) via DKMS, blacklist `nct6683` (`/etc/modprobe.d/blacklist-nct6683.conf`), and load `nct6687` at boot (`/etc/modules-load.d/nct6687.conf`).

## Install / Update

```bash
./install.sh
```

## Configuration

Edit `ExecStart` in `systemd/s360d.service` (then re-run `./install.sh`):

| Flag | Default | Description |
|---|---|---|
| `--mode` | `smart` | Firmware AIO curve: `silent`, `balance`, `game`, `default`, `smart` |
| `--items` | `cpu-temp,cpu-usage,liquid-temp,pump,gpu-temp` | Up to 5 LCD items |
| `--design` | `3` | Built-in LCD layout (`1`, `2`, `3`) |
| `--brightness` | `100` | LCD backlight (`0`–`100`) |
| `--case-hwmon` | `nct6687` | `hwmon` driver name for case fans (e.g. `nct6687`, `nct6775`, `it87`) |
| `--case-pwm` | `3` | `hwmon` PWM channel (`0` to disable case-fan control) |
| `--case-liquid` | `33:30,40:100` | Liquid °C → duty % curve |
| `--case-gpu` | `120:30,400:100` | GPU watts → duty % curve |
| `--case-min` | `30` | Minimum case-fan duty % |
| `--case-up` / `--case-down` | `5` / `1` | Max % slew per second up / down |

## Uninstall

```bash
./uninstall.sh
```

## Credits & Acknowledgments

All code in this repository was written from scratch, building on the reverse-engineering, protocol documentation, and open-source drivers created by the community:

- **[immortalbob/msi-coreliquid-s360-protocol](https://github.com/immortalbob/msi-coreliquid-s360-protocol)** — comprehensive USB-HID protocol documentation for both the S360 cooler controller (`0DB0:6A05`) and 2.4" LCD (`0DB0:9BA6`), including telemetry layouts and safety warnings.
- **[liquidctl](https://github.com/liquidctl/liquidctl)** & **[LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor)** — foundational MSI `0xD0` cooler controller protocol and slot mapping research.
- **[sarzeaud/coreliquid_driver](https://github.com/sarzeaud/coreliquid_driver)** — prior Linux S360 fan-mode daemon demonstrating `0xD0` mode and CPU temperature feeding under Linux.
- **[Fred78290/nct6687d](https://github.com/Fred78290/nct6687d)** — out-of-tree Linux kernel driver enabling writable PWM fan control and `fan_control_watchdog` on MSI Nuvoton NCT6687D Super I/O chips.

*Disclaimer: This is an independent community project and is not affiliated with, endorsed by, or supported by MSI (Micro-Star International Co., Ltd.).*

## License

Licensed under the [MIT License](LICENSE).
