"""The BlueRetro screen: set up a BlueRetro adapter (Laser Bear's internal GameCube adapter and
others) over Bluetooth LE, the way its web configurator does: the console it drives, the
multitap, pairing, each port's mode and accessories; restart, default settings, factory reset.
It's a separate device: no controller needs to be connected. In --demo, an emulated adapter."""
import threading

from kivy.clock import Clock
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.widget import Widget

from .. import blueretro
from .panels import Panel
from .widgets import ACCENT, DIM, ERROR, WARN, Btn, Choice, Lbl, Section, message


class BlueRetroPanel(Panel):
    def __init__(self, app):
        super().__init__(app, orientation="vertical", spacing=dp(6))
        self.adapter = None
        self.found = []
        s = Section("BlueRetro adapter")
        self.status = Lbl("Not connected.", color=DIM, size_hint_y=None, height=dp(64))
        s.add_widget(self.status)
        row = BoxLayout(size_hint_y=None, height=dp(34), spacing=dp(6))
        self.btn_find = Btn("Find adapters", self.find)
        row.add_widget(self.btn_find)
        self.adapters = Choice(["(none found yet)"])
        row.add_widget(self.adapters)
        row.add_widget(Btn("Connect", self.connect, color=ACCENT))
        s.add_widget(row)

        def choice_row(label, names, on_change=None):
            r = BoxLayout(size_hint_y=None, height=dp(34), spacing=dp(6))
            r.add_widget(Lbl(label, size_hint_x=0.3))
            c = Choice(names, on_change=on_change)
            r.add_widget(c)
            s.add_widget(r)
            return c
        self.system = choice_row("Console:", blueretro.SYSTEMS)
        self.multitap = choice_row("Multitap:", blueretro.MULTITAP)
        self.inquiry = choice_row("Pairing:", blueretro.INQUIRY)
        self.port = choice_row("Port:", ["Port %d" % (i + 1) for i in range(blueretro.PORTS)], self.port_changed)
        self.dev_mode = choice_row("Mode:", blueretro.DEV_MODES)
        self.acc_mode = choice_row("Accessories:", blueretro.ACC_MODES)
        row = BoxLayout(size_hint_y=None, height=dp(34), spacing=dp(6))
        row.add_widget(Btn("Apply", self.apply, color=WARN))
        row.add_widget(Btn("Read again", self.read))
        row.add_widget(Btn("Restart", lambda: self.command("reset", "Restart the adapter?")))
        row.add_widget(Btn("Defaults", lambda: self.command("default_config", "Go back to the default settings?")))
        row.add_widget(Btn("Factory reset", lambda: self.command(
            "factory_reset", "Erase the settings and the paired devices?"), color=ERROR))
        s.add_widget(row)
        s.add_widget(Lbl("Joy-Cons and Pro Controllers pair with the adapter itself: with its LED blinking "
                         "(pairing), hold the controller's sync button. Close blueretro.io first: the adapter "
                         "takes one configurator at a time. Needs Bluetooth LE (pip install bleak).",
                         color=DIM, size_hint_y=None, height=dp(64)))
        s.add_widget(Widget())
        self.add_widget(s)
        self.out_cfg = None
        self.set_controls(False)

    # Work off the UI thread, the answer back on it
    def bg(self, fn, done):
        def go():
            try:
                r = fn()
            except Exception as e:      # A dropped link, a refused write
                r = e
            Clock.schedule_once(lambda *_: done(r))
        threading.Thread(target=go, daemon=True).start()

    def set_controls(self, on):
        for w in (self.system, self.multitap, self.inquiry, self.port, self.dev_mode, self.acc_mode):
            w.disabled = not on

    def find(self):
        if self.app.demo:
            self.found = [("demo", "BlueRetro (emulated)")]
            self.adapters.values = [n for _, n in self.found]
            self.adapters.index = 0
            return
        if not blueretro.ble_available():
            message("BlueRetro", "Talking to a BlueRetro needs Bluetooth LE support: pip install bleak")
            return
        self.status.text, self.status.color = "Looking for adapters...", DIM

        def done(r):
            if isinstance(r, Exception) or not r:
                self.status.text, self.status.color = ("Bluetooth LE: %s" % r if isinstance(r, Exception)
                                                       else "No BlueRetro adapter found."), WARN
                return
            self.found = r
            self.adapters.values = ["%s  %s" % (n, a) for a, n in r]
            self.adapters.index = 0
            self.status.text, self.status.color = "%d found." % len(r), ACCENT
        self.bg(blueretro.scan, done)

    def connect(self):
        if not self.found:
            self.find()
            if not self.found:
                return
        addr = self.found[self.adapters.index][0]

        def open_():
            if addr == "demo":
                from ..fake import FakeBlueRetro
                if getattr(self.app, "fake_br", None) is None:
                    self.app.fake_br = FakeBlueRetro()
                return blueretro.BlueRetro(self.app.fake_br)
            return blueretro.connect(addr)

        def done(r):
            if isinstance(r, Exception):
                self.status.text, self.status.color = "Couldn't connect: %s" % r, ERROR
                return
            self.adapter = r
            self.read()
        self.status.text, self.status.color = "Connecting...", DIM
        self.bg(open_, done)

    def read(self):
        if self.adapter is None:
            return
        a, port = self.adapter, self.port.index

        def go():
            return a.info(), a.global_config(), a.output_config(port)

        def done(r):
            if isinstance(r, Exception):
                self.status.text, self.status.color = "The adapter stopped answering: %s" % r, ERROR
                self.set_controls(False)
                return
            info, g, out = r
            self.status.text, self.status.color = info.describe(), ACCENT
            self.system.index, self.multitap.index, self.inquiry.index = g.system, g.multitap, g.inquiry
            self.show_out(out)
            self.set_controls(True)
        self.bg(go, done)

    def show_out(self, out):
        self.out_cfg = out
        self.dev_mode.index, self.acc_mode.index = out.dev_mode, out.acc_mode

    def port_changed(self, i):
        if self.adapter is None:
            return
        a = self.adapter
        self.bg(lambda: a.output_config(i), lambda r: None if isinstance(r, Exception) else self.show_out(r))

    def apply(self):
        if self.adapter is None or self.out_cfg is None:
            return
        a, port, out = self.adapter, self.port.index, self.out_cfg
        g = blueretro.GlobalConfig(self.system.index, self.multitap.index, self.inquiry.index, 0)
        out.dev_mode, out.acc_mode = self.dev_mode.index, self.acc_mode.index

        def go():
            banksel = a.global_config().banksel     # Kept as it is
            g.banksel = banksel
            a.set_global_config(g)
            a.set_output_config(port, out)

        def done(r):
            if isinstance(r, Exception):
                message("BlueRetro", "The adapter didn't take the settings: %s" % r)
                return
            self.app.set_status("BlueRetro settings saved", ACCENT)
            self.read()
        self.bg(go, done)

    def command(self, name, question):
        if self.adapter is None:
            return
        a = self.adapter

        def run():
            self.bg(lambda: getattr(a, name)(), lambda r: (
                message("BlueRetro", "The adapter didn't answer: %s" % r) if isinstance(r, Exception)
                else (self.app.set_status("BlueRetro: done", ACCENT),
                      self.read() if name == "default_config" else self.forget())))
        from .widgets import confirm
        confirm("BlueRetro", question, run)

    def forget(self):
        """After a restart or a factory reset the adapter drops the link."""
        close = getattr(self.adapter.link, "close", None)
        if close:
            try:
                close()
            except Exception:
                pass
        self.adapter = None
        self.set_controls(False)
        self.status.text, self.status.color = "Disconnected: the adapter is restarting.", DIM

    def on_device(self, *_):
        pass                    # Not about the controller
