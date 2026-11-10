"""BlueRetro (https://github.com/HelaFaye/BlueRetroForever, from darthcloud/BlueRetro): an ESP32
adapter that takes Bluetooth controllers, Joy-Cons and Pro Controllers included, to retro
consoles. Laser Bear's internal GameCube adapter is one. It's set up over Bluetooth LE, in
the same GATT service its web configurator (blueretro.io) uses:

  56830f56-5180-fab0-314b-2fa176799a0N, N =
    1 global config (system, multitap, inquiry, bank)    7 config command (write) / answer (read)
    2 output select (u16 port)    3 output config (mode, accessories, keyboard)
    4 input select (u16 input, u16 offset)   5 input config (the mapping)         8 OTA data   10/11 memory card
    6 ABI version    9 firmware version   12 address (6, 9, 12: older; the command answers them)

A command is a 1-byte write to 7 and, for a question, a read of 7 for its answer (main/
bluetooth/att_cfg.c). Joy-Cons pair with BlueRetro itself: hold the sync button by it.
"""
import struct
import threading

BASE_UUID = "56830f56-5180-fab0-314b-2fa176799a%02x"
CHR_GLOBAL, CHR_OUT_CTRL, CHR_OUT_DATA, CHR_IN_CTRL, CHR_IN_DATA = 1, 2, 3, 4, 5
CHR_ABI, CHR_CMD, CHR_OTA, CHR_FW_VER, CHR_MC_CTRL, CHR_MC_DATA, CHR_BDADDR = 6, 7, 8, 9, 10, 11, 12
SERVICE_UUID = BASE_UUID % 0x00

CMD_GET_ABI_VER = 0x01
CMD_GET_FW_VER = 0x02
CMD_GET_BDADDR = 0x03
CMD_GET_GAMEID = 0x04
CMD_GET_CFG_SRC = 0x05
CMD_GET_FW_NAME = 0x07
CMD_GET_SYSTEM = 0x08
CMD_SET_DEFAULT_CFG = 0x10
CMD_SET_GAMEID_CFG = 0x11
CMD_SYS_DEEP_SLEEP = 0x37
CMD_SYS_RESET = 0x38
CMD_SYS_FACTORY = 0x39

# adapter/adapter.h, in order
SYSTEMS = ["Auto", "Parallel 1P", "Parallel 2P", "NES", "PC Engine / TG16", "Mega Drive / Genesis",
           "SNES", "CD-i", "CD32", "3DO", "Jaguar", "PlayStation", "Saturn", "PC-FX", "JVS",
           "Nintendo 64", "Dreamcast", "PlayStation 2", "GameCube", "Wii extension", "Virtual Boy",
           "Parallel 1P (open drain)", "Parallel 2P (open drain)", "Sea board"]
SYSTEM_GC = SYSTEMS.index("GameCube")
MULTITAP = ["None", "Slot 1", "Slot 2", "Dual", "Alternate"]
INQUIRY = ["Auto (pairing on when nothing is connected)", "Manual"]
DEV_MODES = ["Gamepad", "Gamepad (alternate)", "Keyboard", "Mouse"]
ACC_MODES = ["None", "Memory card", "Rumble", "Both"]
KB_MODES = ["Full layout", "Classic (RND-001)"]
KB_LAYOUTS = ["US", "UK", "German", "French", "Japanese"]
KB_ARRANGEMENTS = ["Mac", "PC"]
CFG_SOURCES = ["Default", "Per game"]
MAPPING_SIZE = 8                # struct map_cfg
MAPPING_MAX = 128               # ADAPTER_MAPPING_MAX
READ_WINDOW = 512               # ATT_MAX_LEN: what one (long) read gives
WRITE_CHUNK = 20                # A write at the default MTU (23)
PORTS = 12                      # WIRED_MAX_DEV


class GlobalConfig:
    """struct global_cfg: system, multitap, inquiry mode, bank."""
    FMT = "<4B"

    def __init__(self, system=0, multitap=0, inquiry=0, banksel=0):
        self.system, self.multitap, self.inquiry, self.banksel = system, multitap, inquiry, banksel

    @classmethod
    def parse(cls, data):
        return cls(*struct.unpack_from(cls.FMT, bytes(data).ljust(4, b"\0")))

    def pack(self):
        return struct.pack(self.FMT, self.system, self.multitap, self.inquiry, self.banksel)

    def __eq__(self, other):
        return isinstance(other, GlobalConfig) and self.pack() == other.pack()

    def describe(self):
        return "System: %s, multitap: %s, pairing: %s" % (
            _name(SYSTEMS, self.system), _name(MULTITAP, self.multitap), _name(INQUIRY, self.inquiry))


class OutputConfig:
    """An output (console port): struct out_cfg, then struct kb_cfg (5 bytes; firmware from
    before the keyboard settings has only the first 2)."""

    def __init__(self, dev_mode=0, acc_mode=0, kb_mode=0, kb_layout=0, kb_arrangement=0, has_kb=True):
        self.dev_mode, self.acc_mode = dev_mode, acc_mode
        self.kb_mode, self.kb_layout, self.kb_arrangement = kb_mode, kb_layout, kb_arrangement
        self.has_kb = has_kb

    @classmethod
    def parse(cls, data):
        data = bytes(data)
        if len(data) >= 5:
            return cls(*data[:5])
        data = data.ljust(2, b"\0")
        return cls(data[0], data[1], has_kb=False)

    def pack(self):
        out = bytes([self.dev_mode, self.acc_mode])
        if self.has_kb:
            out += bytes([self.kb_mode, self.kb_layout, self.kb_arrangement])
        return out

    def describe(self):
        s = "%s, accessories: %s" % (_name(DEV_MODES, self.dev_mode), _name(ACC_MODES, self.acc_mode))
        if self.has_kb and self.dev_mode == 2:
            s += ", keyboard: %s, %s, %s" % (_name(KB_MODES, self.kb_mode), _name(KB_LAYOUTS, self.kb_layout),
                                             _name(KB_ARRANGEMENTS, self.kb_arrangement))
        return s


class Mapping:
    """struct map_cfg: a source button to a destination (button, output), its range."""

    def __init__(self, src_btn, dst_btn, dst_id=0, perc_max=100, perc_threshold=50, perc_deadzone=135,
                 turbo=0, algo=0):
        self.src_btn, self.dst_btn, self.dst_id = src_btn, dst_btn, dst_id
        self.perc_max, self.perc_threshold, self.perc_deadzone = perc_max, perc_threshold, perc_deadzone
        self.turbo, self.algo = turbo, algo

    def pack(self):
        return bytes([self.src_btn, self.dst_btn, self.dst_id, self.perc_max, self.perc_threshold,
                      self.perc_deadzone, self.turbo, self.algo])

    @classmethod
    def parse(cls, b):
        return cls(*b[:8])


class InputConfig:
    """An input (a Bluetooth device's slot): struct in_cfg, with its mapping."""

    def __init__(self, bt_dev_id=0, bt_subdev_id=0, mappings=()):
        self.bt_dev_id, self.bt_subdev_id, self.mappings = bt_dev_id, bt_subdev_id, list(mappings)

    @classmethod
    def parse(cls, data):
        data = bytes(data)
        n = data[2] if len(data) > 2 else 0
        maps = [Mapping.parse(data[3 + i * MAPPING_SIZE:3 + (i + 1) * MAPPING_SIZE])
                for i in range(n) if len(data) >= 3 + (i + 1) * MAPPING_SIZE]
        return cls(data[0] if data else 0, data[1] if len(data) > 1 else 0, maps)

    def pack(self):
        return bytes([self.bt_dev_id, self.bt_subdev_id, len(self.mappings)]) + \
            b"".join(m.pack() for m in self.mappings)


def _name(names, i):
    return names[i] if 0 <= i < len(names) else "#%d" % i


class Info:
    def __init__(self, name, version, abi, address, system, cfg_source):
        self.name, self.version, self.abi, self.address = name, version, abi, address
        self.system, self.cfg_source = system, cfg_source

    def describe(self):
        s = "%s %s (config ABI %d), %s" % (self.name or "BlueRetro", self.version, self.abi, self.address)
        if self.system is not None:
            s += "\nDriving: %s" % ("not yet known (it learns the console from the cable)"
                                    if self.system == 0 else _name(SYSTEMS, self.system))
        if self.cfg_source is not None:
            s += "\nConfiguration: %s" % _name(CFG_SOURCES, self.cfg_source)
        return s


class BlueRetro:
    """The configuration of one adapter, over a link with read(n) and write(n, data, response)
    for characteristic n of the service: a BleLink, or fake.FakeBlueRetro in tests."""

    def __init__(self, link):
        self.link = link
        self.lock = threading.Lock()

    def _ask(self, cmd):
        with self.lock:
            self.link.write(CHR_CMD, bytes([cmd]))
            return bytes(self.link.read(CHR_CMD))

    def command(self, cmd):
        with self.lock:
            self.link.write(CHR_CMD, bytes([cmd]))

    def info(self):
        abi = self._ask(CMD_GET_ABI_VER)
        abi = abi[0] if abi else 0
        version = self._ask(CMD_GET_FW_VER).rstrip(b"\0").decode("utf-8", "replace")
        addr = self._ask(CMD_GET_BDADDR)
        address = ":".join("%02X" % b for b in reversed(addr[:6])) if len(addr) >= 6 else "?"
        name = self._ask(CMD_GET_FW_NAME).rstrip(b"\0").decode("utf-8", "replace")
        # Older firmware answers commands it doesn't know with its ABI version (1 byte)
        sysa = self._ask(CMD_GET_SYSTEM)
        system = sysa[0] if len(sysa) >= 2 else None
        src = self._ask(CMD_GET_CFG_SRC) if abi >= 2 else b""
        return Info(name, version, abi, address, system, src[0] if src else None)

    def global_config(self):
        with self.lock:
            return GlobalConfig.parse(self.link.read(CHR_GLOBAL))

    def set_global_config(self, cfg):
        with self.lock:
            self.link.write(CHR_GLOBAL, cfg.pack())

    def output_config(self, port):
        with self.lock:
            self.link.write(CHR_OUT_CTRL, struct.pack("<H", port))
            return OutputConfig.parse(self.link.read(CHR_OUT_DATA))

    def set_output_config(self, port, cfg):
        with self.lock:
            self.link.write(CHR_OUT_CTRL, struct.pack("<H", port))
            self.link.write(CHR_OUT_DATA, cfg.pack())

    def input_config(self, n):
        """Read in windows: one read gives at most 512 bytes (ATT), from the offset the
        select (input, offset: two 16-bit values) set."""
        data = b""
        with self.lock:
            while True:
                self.link.write(CHR_IN_CTRL, struct.pack("<HH", n, len(data)))
                part = bytes(self.link.read(CHR_IN_DATA))
                data += part
                if len(part) < READ_WINDOW or len(data) >= 3 + MAPPING_MAX * MAPPING_SIZE:
                    break
        return InputConfig.parse(data)

    def set_input_config(self, n, cfg):
        """In chunks one write carries at the default MTU, each after its offset."""
        data = cfg.pack()
        with self.lock:
            for off in range(0, len(data), WRITE_CHUNK):
                self.link.write(CHR_IN_CTRL, struct.pack("<HH", n, off))
                self.link.write(CHR_IN_DATA, data[off:off + WRITE_CHUNK])

    def reset(self):
        self.command(CMD_SYS_RESET)

    def factory_reset(self):
        self.command(CMD_SYS_FACTORY)

    def default_config(self):
        self.command(CMD_SET_DEFAULT_CFG)

    def deep_sleep(self):
        self.command(CMD_SYS_DEEP_SLEEP)


# ----------------------------------------------------------------------------------------------
# Bluetooth LE, with bleak (pip install bleak): optional, only to talk to a real adapter

def ble_available():
    try:
        import bleak  # noqa: F401
        return True
    except ImportError:
        return False


class BleLink:
    """A connection to an adapter, its asyncio loop in a thread so callers can block."""

    def __init__(self, address, timeout=10.0):
        import asyncio
        from bleak import BleakClient
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.client = BleakClient(address, timeout=timeout)
        self._run(self.client.connect())

    def _run(self, coro, timeout=15.0):
        import asyncio
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def read(self, n):
        return self._run(self.client.read_gatt_char(BASE_UUID % n))

    def write(self, n, data, response=True):
        self._run(self.client.write_gatt_char(BASE_UUID % n, bytes(data), response=response))

    def close(self):
        try:
            self._run(self.client.disconnect())
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)


def scan(timeout=6.0):
    """Adapters advertising nearby: [(address, name)]. BlueRetro advertises as "BlueRetro"
    (with its address's end on some builds) while not connected to a configurator."""
    import asyncio
    from bleak import BleakScanner

    async def go():
        found = await BleakScanner.discover(timeout=timeout, return_adv=True)
        out = []
        for addr, (dev, adv) in found.items():
            name = adv.local_name or dev.name or ""
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            if name.startswith("BlueRetro") or SERVICE_UUID in uuids:
                out.append((addr, name or "BlueRetro"))
        return out
    return asyncio.run(go())


def connect(address):
    return BlueRetro(BleLink(address))
