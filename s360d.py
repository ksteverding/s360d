#!/usr/bin/env python3
"""s360d: fan control and LCD daemon for the MSI MEG CoreLiquid S360.

Cooler controller 0DB0:6A05 (hidraw): sets a firmware fan mode, feeds it the CPU temperature, and reads
pump/fan RPM and liquid temperature. LCD 0DB0:9BA6 (libusb, control pipe): shows the hardware-monitor page
with live values.

Protocol: https://github.com/immortalbob/msi-coreliquid-s360-protocol
Only commands documented there as captured or observed-safe are sent. Never sent: LCD 0x1C/0x2A/0x44,
display modes 3/4, controller 01 D0 / D0 FA, anything on controller interface 0.

The controller has no feed timeout, so on exit (and via ExecStopPost after a crash) this switches the cooler
to mode 4 (Default: constant, pump 100 %), which does not depend on the feed.

Case fans (motherboard header via hwmon, e.g. nct6687/nct6775/it87): duty = max(curve(liquid temperature),
curve(GPU power)), smoothed. If the driver exposes fan_control_watchdog (nct6687d), it hands the header back
to the BIOS automatically if this daemon stops refreshing it.
"""
import argparse, glob, json, logging, os, select, signal, struct, subprocess, threading, time

log = logging.getLogger('s360d')
stop = threading.Event()
stats = {}            # shared live values, written by sampler/cooler threads, read by the LCD thread
stats_lock = threading.Lock()

MODES = {'silent': 0, 'balance': 1, 'game': 2, 'default': 4, 'smart': 5}
SAFE_MODE = 4
FAILSAFE_TEMP = 100   # sent when the CPU temperature cannot be read
ITEMS = {'cpu-freq': 0, 'cpu-temp': 1, 'gpu-mem-freq': 2, 'gpu-usage': 3, 'pump': 4, 'radiator-fan': 5,
         'pump-cap-fan': 6, 'liquid-temp': 8, 'cpu-usage': 13, 'gpu-temp': 14}


def put(**kw):
    with stats_lock:
        stats.update(kw)


# ---------------------------------------------------------------- host sensors

def hwmon(name):
    for d in glob.glob('/sys/class/hwmon/hwmon*'):
        try:
            with open(d + '/name') as f:
                if f.read().strip() == name:
                    return d
        except OSError:
            pass
    return None


def read_int(path):
    with open(path) as f:
        return int(f.read().strip())


def find_cpu_temp():
    """Return (hwmon_name, temp_input_path) for Intel (coretemp) or AMD (k10temp/zenpower)."""
    prefs = (('coretemp', ('package id 0',)), ('k10temp', ('tctl', 'tdie')), ('zenpower', ('tctl', 'tdie')))
    for name, labels in prefs:
        d = hwmon(name)
        if not d:
            continue
        for lbl in sorted(glob.glob(f'{d}/temp*_label')):
            try:
                with open(lbl) as f:
                    if f.read().strip().lower() in labels:
                        inp = lbl[:-6] + '_input'
                        if os.path.exists(inp):
                            return name, inp
            except OSError:
                pass
        fallback = f'{d}/temp1_input'
        if os.path.exists(fallback):
            return name, fallback
    return None, None


class HostSampler(threading.Thread):
    """Samples CPU temperature, frequency, usage and NVIDIA/AMD GPU values once a second."""

    def __init__(self):
        super().__init__(name='sampler', daemon=True)
        self.cpu_sensor = None
        self.prev_stat = None
        self.has_nvidia = subprocess.run(['which', 'nvidia-smi'], capture_output=True).returncode == 0
        self.amdgpu = None if self.has_nvidia else hwmon('amdgpu')

    def cpu_temp(self):
        if not self.cpu_sensor:
            name, path = find_cpu_temp()
            if not path:
                return None
            self.cpu_sensor = path
            log.info('sampler: CPU sensor %s (%s)', path, name)
        try:
            return read_int(self.cpu_sensor) / 1000
        except OSError:
            self.cpu_sensor = None
            return None

    def cpu_usage(self):
        with open('/proc/stat') as f:
            v = list(map(int, f.readline().split()[1:]))
        idle, total = v[3] + v[4], sum(v[:8])
        prev, self.prev_stat = self.prev_stat, (idle, total)
        if not prev or total == prev[1]:
            return 0
        return round(100 * (1 - (idle - prev[0]) / (total - prev[1])))

    @staticmethod
    def cpu_mhz():
        f = [read_int(p) for p in glob.glob('/sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq')]
        return round(max(f) / 1000) if f else 0

    def gpu(self):
        if self.has_nvidia:
            try:
                out = subprocess.run(['nvidia-smi', '--query-gpu=temperature.gpu,utilization.gpu,clocks.mem,power.draw',
                                      '--format=csv,noheader,nounits', '-i', '0'],
                                     capture_output=True, text=True, timeout=3).stdout
                t, u, m, w = (float(x) for x in out.split(','))
                return {'gpu_temp': int(t), 'gpu_usage': int(u), 'gpu_mem_mhz': int(m), 'gpu_watts': w}
            except Exception:
                return {'gpu_watts': None}
        if self.amdgpu:
            out = {}
            try:
                out['gpu_temp'] = round(read_int(f'{self.amdgpu}/temp1_input') / 1000)
            except OSError:
                pass
            for pf in ('power1_average', 'power1_input'):
                try:
                    out['gpu_watts'] = read_int(f'{self.amdgpu}/{pf}') / 1e6
                    break
                except OSError:
                    pass
            try:
                out['gpu_usage'] = read_int(f'{self.amdgpu}/device/gpu_busy_percent')
            except OSError:
                pass
            return out
        return {}

    def run(self):
        while not stop.is_set():
            put(cpu_temp=self.cpu_temp(), cpu_usage=self.cpu_usage(), cpu_mhz=self.cpu_mhz(), **self.gpu())
            stop.wait(1)


# ---------------------------------------------------------------- cooler controller 6A05

def find_hidraw(pid):
    for d in glob.glob('/sys/class/hidraw/hidraw*'):
        with open(d + '/device/uevent') as f:
            if f'0DB0:0000{pid:04X}' in f.read().upper():
                return '/dev/' + os.path.basename(d)
    return None


class Cooler:
    def __init__(self):
        path = find_hidraw(0x6A05)
        if not path:
            raise FileNotFoundError('cooler 0DB0:6A05 not found')
        self.fd = os.open(path, os.O_RDWR)

    def close(self):
        os.close(self.fd)

    def send(self, *b):
        os.write(self.fd, bytes(b).ljust(64, b'\0'))     # report ID + 63 bytes, as the descriptor declares

    def set_mode(self, mode):
        blocks = b''.join(bytes([mode]) + b'\0' * 7 for _ in range(5))
        self.send(0xD0, 0x40, *blocks)
        time.sleep(0.06)
        self.send(0xD0, 0x41, *blocks)

    def feed(self, mhz, temp):
        temp = max(0, min(100, int(temp)))
        self.send(0xD0, 0x85, *struct.pack('<HH', mhz & 0xFFFF, temp))

    def status(self):
        while select.select([self.fd], [], [], 0)[0]:     # drop stale input reports
            os.read(self.fd, 64)
        self.send(0xD0, 0x31)
        deadline = time.monotonic() + 0.5
        while (left := deadline - time.monotonic()) > 0:
            if not select.select([self.fd], [], [], left)[0]:
                break
            r = os.read(self.fd, 64)
            if r[:2] == b'\xD0\x31':
                rpm = struct.unpack_from('<5H', r, 2)
                duty = struct.unpack_from('<5H', r, 22)
                return {'radiator_rpm': rpm[0], 'pump_cap_rpm': rpm[3], 'pump_rpm': rpm[4],
                        'liquid_temp': r[14] + r[15] / 10, 'duties': duty}
        return None


def cooler_loop(mode):
    cooler, last_log = None, 0
    while not stop.is_set():
        try:
            if cooler is None:
                cooler = Cooler()
                cooler.set_mode(mode)
                cooler.feed(0, FAILSAFE_TEMP)   # as liquidctl does after a mode write; real feed follows
                log.info('cooler: mode %d set', mode)
            st = cooler.status()
            if st:
                put(**st, liquid_ts=time.monotonic())
            with stats_lock:
                t, mhz = stats.get('cpu_temp'), stats.get('cpu_mhz', 0)
            cooler.feed(mhz, FAILSAFE_TEMP if t is None else round(t))
            if st and time.monotonic() - last_log > 300:
                last_log = time.monotonic()
                log.info('cooler: cpu %s°C liquid %.1f°C pump %d rpm, radiator %d rpm, cap fan %d rpm, duties %s',
                         t, st['liquid_temp'], st['pump_rpm'], st['radiator_rpm'], st['pump_cap_rpm'], st['duties'])
        except OSError as e:
            log.warning('cooler: %s; retrying', e)
            if cooler:
                try:
                    cooler.close()
                except OSError:
                    pass
            cooler = None
            stop.wait(4)
        stop.wait(1)
    if cooler:
        try:
            cooler.set_mode(SAFE_MODE)
            log.info('cooler: switched to safe mode %d', SAFE_MODE)
        except OSError as e:
            log.error('cooler: could not set safe mode: %s', e)
        cooler.close()


# ---------------------------------------------------------------- LCD 9BA6

class LCD:
    BAD_STATUS = {0x00F1, 0x01F1, 0xFFF1, 0x00F2, 0x01F2, 0xFFF2, 0xFFF0}   # flash/reset/failure: stop writing

    def __init__(self):
        import usb.core, usb.util
        self.usb = usb
        self.dev = usb.core.find(idVendor=0x0DB0, idProduct=0x9BA6)
        if self.dev is None:
            raise FileNotFoundError('LCD 0DB0:9BA6 not found')
        if self.dev.is_kernel_driver_active(0):
            self.dev.detach_kernel_driver(0)
        usb.util.claim_interface(self.dev, 0)

    def close(self):
        try:
            self.usb.util.release_interface(self.dev, 0)
            self.dev.attach_kernel_driver(0)
        except Exception:
            pass
        self.usb.util.dispose_resources(self.dev)

    def cmd(self, op, payload=b''):
        f = bytes([0x01, 0x6B, 0x5A, op, 0x00]) + struct.pack('<I', len(payload)) + payload
        self.dev.ctrl_transfer(0x21, 0x09, 0x0201, 0, f.ljust(64, b'\0'), timeout=1000)

    def query(self, op, payload):
        for _ in range(4):
            try:
                self.cmd(op, payload)
                r = bytes(self.dev.ctrl_transfer(0xA1, 0x01, 0x0101, 0, 64, timeout=1000))
            except self.usb.core.USBTimeoutError:
                time.sleep(0.5)       # late answers after a cold power-on are documented
                continue
            r = r[1:] if r[:1] == b'\x01' else r
            if r[:2] == b'\x6B\x5A' and r[2] == op + 1:
                return r[8:8 + struct.unpack_from('<I', r, 4)[0]]
            time.sleep(0.2)
        return None

    def dev_info(self):
        r = self.query(0x14, b'\0' * 4)
        return struct.unpack_from('<4I', r) if r and len(r) >= 16 else None

    def backlight(self, pct):
        self.cmd(0x18, struct.pack('<i', pct))

    def monitor_page(self, items, design):
        screen = bytearray(16)
        for i in items:
            screen[i] = design
        self.cmd(0x50, bytes([0, 5, 0x0F]) + screen)

    def host_values(self, v):
        self.cmd(0x30, struct.pack('<16H', *(max(0, min(0xFFFF, int(x))) for x in v)))

    def host_time(self):
        local = int(time.time() + time.localtime().tm_gmtoff)    # local wall clock counted as UTC
        self.cmd(0x36, struct.pack('<ifI', 1, 0.0, local))


def lcd_values():
    v = [0] * 16
    with stats_lock:
        s = dict(stats)
    v[0] = s.get('cpu_mhz', 0)
    v[1] = round(s.get('cpu_temp') or 0)
    v[2] = s.get('gpu_mem_mhz', 0)
    v[3] = s.get('gpu_usage', 0)
    v[4] = s.get('pump_rpm', 0)
    v[5] = s.get('radiator_rpm', 0)
    v[6] = s.get('pump_cap_rpm', 0)
    v[8] = round(s.get('liquid_temp', 0))
    v[13] = s.get('cpu_usage', 0)
    v[14] = s.get('gpu_temp', 0)
    return v


def lcd_loop(items, design, brightness):
    lcd = None
    while not stop.is_set():
        try:
            if lcd is None:
                lcd = LCD()
                time.sleep(2)                       # settle after (re)enumeration
                info = lcd.dev_info()
                if not info:
                    raise IOError('no GET_DEV_INFO reply')
                fw, _, _, status = info
                if status in LCD.BAD_STATUS:
                    log.error('LCD: status 0x%04X (firmware operation?), leaving it alone', status)
                    lcd.close(); lcd = None; stop.wait(60); continue
                log.info('LCD: firmware %d, status 0x%04X', fw, status)
                lcd.backlight(brightness)
                lcd.host_values(lcd_values())
                lcd.monitor_page(items, design)
                lcd.host_time()
                last_time = time.monotonic()
            lcd.host_values(lcd_values())
            if time.monotonic() - last_time >= 60:
                lcd.host_time()
                last_time = time.monotonic()
        except Exception as e:
            log.warning('LCD: %s; retrying', e)
            if lcd:
                lcd.close()
            lcd = None
            stop.wait(5)
        stop.wait(1)
    if lcd:
        lcd.close()


# ---------------------------------------------------------------- case fans (nct6687)

def parse_curve(s):
    pts = sorted(tuple(float(x) for x in p.split(':')) for p in s.split(','))
    if len(pts) < 2:
        raise ValueError('a curve needs at least two x:duty points')
    return pts


def interp(pts, x):
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


class CaseFans:
    WATCHDOG_S = 15

    def __init__(self, hwmon_name, channel):
        self.dir = hwmon(hwmon_name)
        if not self.dir:
            raise FileNotFoundError(f'hwmon {hwmon_name!r} not found')
        self.name = hwmon_name
        self.ch = channel
        self.manual = False
        self.has_watchdog = os.path.exists(f'{self.dir}/fan_control_watchdog')

    def _w(self, name, value):
        with open(f'{self.dir}/{name}', 'w') as f:
            f.write(str(value))

    def rpm(self):
        try:
            return read_int(f'{self.dir}/fan{self.ch}_input')
        except OSError:
            return None

    def set_duty(self, pct):
        if self.has_watchdog:
            self._w('fan_control_watchdog', self.WATCHDOG_S)     # refresh the lease first
        if not self.manual:
            self._w(f'pwm{self.ch}_enable', 1)
            self.manual = True
        self._w(f'pwm{self.ch}', round(max(0, min(100, pct)) * 255 / 100))

    def release(self):
        """Hand the header back to the BIOS curve."""
        self._w(f'pwm{self.ch}_enable', 2)
        self.manual = False
        if self.has_watchdog:
            self._w('fan_control_watchdog', 0)


def case_fan_loop(hwmon_name, channel, liquid_curve, gpu_curve, floor, up_rate, down_rate):
    fans, duty, last_log, missing_logged = None, None, 0, False
    while not stop.is_set():
        try:
            if fans is None:
                fans = CaseFans(hwmon_name, channel)
                missing_logged = False
                log.info('case fans: controlling %s/pwm%d (%s, watchdog=%s)',
                         fans.dir, channel, hwmon_name, 'yes' if fans.has_watchdog else 'no')
            with stats_lock:
                liquid, watts = stats.get('liquid_temp'), stats.get('gpu_watts')
                if time.monotonic() - stats.get('liquid_ts', 0) > 10:
                    liquid = None                   # stale: the cooler thread is not reading
            if liquid is None:
                if fans.manual:
                    log.warning('case fans: no liquid temperature, handing back to BIOS')
                    fans.release()
                duty = None
            else:
                liq_d = interp(liquid_curve, liquid)
                gpu_d = interp(gpu_curve, watts) if watts is not None else 0
                target = max(floor, liq_d, gpu_d)
                driver = 'floor' if target <= floor + 0.5 else ('gpu' if gpu_d >= liq_d else 'liquid')
                if duty is None:
                    duty = target
                else:                               # fast up, slow down
                    duty = min(target, duty + up_rate) if target > duty else max(target, duty - down_rate)
                fans.set_duty(duty)
                rpm = fans.rpm()
                put(case_duty=round(duty), case_target=round(target), case_driver=driver, case_rpm=rpm)
                if time.monotonic() - last_log > 300:
                    last_log = time.monotonic()
                    log.info('case fans: liquid %.1f°C gpu %s W -> %d%% (%s rpm)',
                             liquid, None if watts is None else round(watts), duty, rpm)
        except FileNotFoundError as e:
            if not missing_logged:
                log.warning('case fans: %s (use --case-hwmon or --case-pwm 0 to disable); checking again in 60s', e)
                missing_logged = True
            fans = None
            stop.wait(60)
            continue
        except OSError as e:
            log.warning('case fans: %s; retrying', e)
            fans = None
            stop.wait(5)
        stop.wait(1)
    if fans:
        try:
            fans.release()
            log.info('case fans: handed back to BIOS')
        except OSError as e:
            log.error('case fans: release failed: %s', e)


def write_status(path):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with stats_lock:
            snap = {k: (list(v) if isinstance(v, tuple) else v) for k, v in stats.items() if k != 'liquid_ts'}
        snap['ts'] = time.time()
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(snap, f)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except OSError:
        pass


# ---------------------------------------------------------------- main

def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--mode', choices=MODES, default='smart', help='firmware fan curve (default: smart)')
    p.add_argument('--items', default='cpu-temp,cpu-usage,liquid-temp,pump,gpu-temp',
                   help='comma list, up to 5, of: ' + ', '.join(ITEMS))
    p.add_argument('--design', type=int, choices=(1, 2, 3), default=3, help='built-in monitor page design')
    p.add_argument('--brightness', type=int, default=100, help='LCD backlight 0-100')
    p.add_argument('--no-lcd', action='store_true')
    p.add_argument('--case-hwmon', default='nct6687', help='hwmon driver name for case fans (e.g. nct6687, nct6775, it87)')
    p.add_argument('--case-pwm', type=int, default=3, help='hwmon pwm channel of the case fans (0 = off)')
    p.add_argument('--case-liquid', default='33:30,40:100', help='liquid °C:duty%% points')
    p.add_argument('--case-gpu', default='120:30,400:100', help='GPU watts:duty%% points')
    p.add_argument('--case-min', type=float, default=30, help='case fan floor %%')
    p.add_argument('--case-up', type=float, default=5, help='max %% increase per second')
    p.add_argument('--case-down', type=float, default=1, help='max %% decrease per second')
    p.add_argument('--status-file', default='/run/s360d/status.json', help='JSON telemetry path (empty to disable)')
    p.add_argument('--safe', action='store_true',
                   help='set the cooler to mode 4 (pump 100 %%), return case fans to BIOS, and exit')
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')

    if a.safe:
        if a.case_pwm:
            try:
                CaseFans(a.case_hwmon, a.case_pwm).release()
                log.info('case fans handed back to BIOS')
            except FileNotFoundError:
                pass
            except OSError as e:
                log.error('case fans: %s', e)
        c = Cooler(); c.set_mode(SAFE_MODE); c.close()
        log.info('cooler set to safe mode %d', SAFE_MODE)
        return
    items = [ITEMS[i.strip()] for i in a.items.split(',') if i.strip()]
    if len(items) > 5:
        p.error('at most 5 items')

    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stop.set())
    put(mode=a.mode)
    HostSampler().start()
    threads = [threading.Thread(target=cooler_loop, args=(MODES[a.mode],), name='cooler')]
    if not a.no_lcd:
        threads.append(threading.Thread(target=lcd_loop, args=(items, a.design, a.brightness), name='lcd'))
    if a.case_pwm:
        threads.append(threading.Thread(target=case_fan_loop, name='case', args=(
            a.case_hwmon, a.case_pwm, parse_curve(a.case_liquid), parse_curve(a.case_gpu),
            a.case_min, a.case_up, a.case_down)))
    for t in threads:
        t.start()
    while not stop.is_set():
        if a.status_file:
            write_status(a.status_file)
        stop.wait(1)
    for t in threads:
        t.join(timeout=10)


if __name__ == '__main__':
    main()
