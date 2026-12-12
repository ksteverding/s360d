#!/usr/bin/env python3
"""s360-tray: top-bar status widget for s360d (MSI MEG CoreLiquid S360 + case fans)."""
import json, os, signal, time
import gi

gi.require_version('Gtk', '3.0')
gi.require_version('AyatanaAppIndicator3', '0.1')
from gi.repository import AyatanaAppIndicator3 as AppIndicator, GLib, Gtk

STATUS_FILE = '/run/s360d/status.json'
ICON_DIR = '/usr/local/share/s360-tray'
STALE_SEC = 10


def read_status():
    try:
        with open(STATUS_FILE) as f:
            d = json.load(f)
        age = time.time() - float(d.get('ts', 0))
        return d, age
    except Exception:
        return None, None


def fmt_int(v, suffix=''):
    return '—' if v is None else f'{round(v)}{suffix}'


def fmt_float(v, digits=1, suffix=''):
    return '—' if v is None else f'{float(v):.{digits}f}{suffix}'


class S360Tray:
    def __init__(self):
        self.ind = AppIndicator.Indicator.new_with_path(
            's360-tray',
            's360-fan-symbolic',
            AppIndicator.IndicatorCategory.HARDWARE,
            ICON_DIR,
        )
        self.ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        self.ind.set_title('S360 Cooling Monitor')

        menu = Gtk.Menu()
        self.items = {}

        def add_header(key, text):
            item = Gtk.MenuItem(label=text)
            item.set_sensitive(False)
            menu.append(item)
            self.items[key] = item

        def add_row(key, text='—'):
            item = Gtk.MenuItem(label=text)
            item.connect('activate', lambda *_: None)
            menu.append(item)
            self.items[key] = item

        def add_sep():
            menu.append(Gtk.SeparatorMenuItem())

        add_header('aio_hdr', 'AIO Cooler')
        add_row('liquid', 'Liquid: —')
        add_row('pump', 'Pump: —')
        add_row('rad', 'Radiator: —')
        add_row('cap', 'Cap Fan: —')
        add_sep()

        add_header('case_hdr', 'Case Fans')
        add_row('case_speed', 'Speed: —')
        add_row('case_driver', 'Driver: —')
        add_sep()

        add_header('sys_hdr', 'CPU & GPU')
        add_row('cpu', 'CPU: —')
        add_row('gpu', 'GPU: —')
        add_sep()

        add_header('status', 'Connecting to s360d…')
        quit_item = Gtk.MenuItem(label='Quit')
        quit_item.connect('activate', lambda *_: Gtk.main_quit())
        menu.append(quit_item)

        menu.show_all()
        self.ind.set_menu(menu)

        self.refresh()
        GLib.timeout_add_seconds(2, self.refresh)

    def refresh(self):
        d, age = read_status()
        if not d or age is None or age > STALE_SEC:
            self.items['aio_hdr'].set_label('AIO Cooler (offline)')
            for k in ('liquid', 'pump', 'rad', 'cap', 'case_speed', 'case_driver', 'cpu', 'gpu'):
                self.items[k].set_label('—')
            msg = 's360d not running' if age is None else f's360d stale ({int(age)}s ago)'
            self.items['status'].set_label(msg)
            return True

        liq = d.get('liquid_temp')
        case_duty = d.get('case_duty')

        mode = str(d.get('mode', '?')).capitalize()
        duties = d.get('duties') or [None] * 5
        rad_duty = duties[0] if len(duties) > 0 else None
        cap_duty = duties[3] if len(duties) > 3 else None
        pump_duty = duties[4] if len(duties) > 4 else None

        self.items['aio_hdr'].set_label(f'AIO Cooler ({mode})')
        self.items['liquid'].set_label(f'Liquid:   {fmt_float(liq, 1, " °C")}')
        self.items['pump'].set_label(f'Pump:   {fmt_int(d.get("pump_rpm"), " RPM")}  ({fmt_int(pump_duty, "%")})')
        self.items['rad'].set_label(f'Radiator:   {fmt_int(d.get("radiator_rpm"), " RPM")}  ({fmt_int(rad_duty, "%")})')
        self.items['cap'].set_label(f'Cap Fan:   {fmt_int(d.get("pump_cap_rpm"), " RPM")}  ({fmt_int(cap_duty, "%")})')

        if case_duty is None:
            self.items['case_speed'].set_label('Speed:   BIOS / disabled')
            self.items['case_driver'].set_label('Curve:   —')
        else:
            driver_map = {'liquid': 'Liquid temp', 'gpu': 'GPU power', 'floor': 'Idle floor'}
            drv = driver_map.get(d.get('case_driver'), str(d.get('case_driver') or '—'))
            target = d.get('case_target')
            self.items['case_speed'].set_label(
                f'Speed:   {fmt_int(d.get("case_rpm"), " RPM")}  ({fmt_int(case_duty, "%")})'
            )
            self.items['case_driver'].set_label(
                f'Curve:   {drv} (target {fmt_int(target, "%")})'
            )

        mhz = d.get('cpu_mhz')
        ghz = '—' if mhz is None else f'{mhz / 1000:.1f} GHz'
        self.items['cpu'].set_label(
            f'CPU:   {fmt_int(d.get("cpu_temp"), " °C")}  ·  {fmt_int(d.get("cpu_usage"), "%")}  ·  {ghz}'
        )
        self.items['gpu'].set_label(
            f'GPU:   {fmt_int(d.get("gpu_temp"), " °C")}  ·  {fmt_int(d.get("gpu_watts"), " W")}  ·  {fmt_int(d.get("gpu_usage"), "%")}'
        )
        self.items['status'].set_label(f'Live · updated {max(0, int(age))}s ago')
        return True


def main():
    S360Tray()
    for sig in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, Gtk.main_quit)
    Gtk.main()


if __name__ == '__main__':
    main()
