"""BlueRetro's configuration over its GATT service, against fake.FakeBlueRetro (which answers
as BlueRetroForever's att_cfg.c does)."""
import struct

from jctool import blueretro as br
from jctool.fake import FakeBlueRetro


def adapter(**kw):
    fake = FakeBlueRetro(**kw)
    return fake, br.BlueRetro(fake)


def test_info():
    fake, a = adapter()
    info = a.info()
    assert info.version == "v25.10-forever"
    assert info.name == "BlueRetro"
    assert info.abi == 2
    assert info.address == "AB:CD:EF:12:34:56"         # Sent least significant byte first
    assert info.system == br.SYSTEM_GC
    assert info.cfg_source == 0
    assert "GameCube" in info.describe()
    # Every question is a command write, then a read of the command characteristic
    assert fake.commands == [0x01, 0x02, 0x03, 0x07, 0x08, 0x05]


def test_info_from_older_firmware():
    """ABI 1 firmware doesn't know the system and source commands: it answers with its ABI."""
    _, a = adapter(abi=1)
    info = a.info()
    assert info.system is None and info.cfg_source is None
    assert "Driving" not in info.describe()


def test_global_config_round_trip():
    fake, a = adapter()
    cfg = br.GlobalConfig(system=br.SYSTEM_GC, multitap=0, inquiry=1, banksel=0)
    a.set_global_config(cfg)
    assert bytes(fake.global_cfg) == bytes([18, 0, 1, 0])
    assert a.global_config() == cfg
    assert "GameCube" in cfg.describe() and "Manual" in cfg.describe()


def test_output_config_selects_the_port_first():
    fake, a = adapter()
    a.set_output_config(2, br.OutputConfig(dev_mode=2, acc_mode=3, kb_mode=1, kb_layout=4, kb_arrangement=1))
    assert fake.writes[-2] == (br.CHR_OUT_CTRL, struct.pack("<H", 2))
    assert fake.writes[-1] == (br.CHR_OUT_DATA, bytes([2, 3, 1, 4, 1]))
    out = a.output_config(2)
    assert (out.dev_mode, out.acc_mode, out.kb_layout) == (2, 3, 4)
    assert a.output_config(0).dev_mode == 0
    assert "Japanese" in out.describe()


def test_output_config_without_keyboard_settings():
    fake, a = adapter(kb=False)
    out = a.output_config(0)
    assert not out.has_kb
    a.set_output_config(0, br.OutputConfig(dev_mode=0, acc_mode=2, has_kb=False))
    assert fake.writes[-1] == (br.CHR_OUT_DATA, bytes([0, 2]))


def test_input_config_long_mapping():
    """More than one write's worth (20 bytes) and more than one read's (512)."""
    fake, a = adapter()
    maps = [br.Mapping(i, (i * 7) % 64, i % 4, 100, 50, 135, 0, 0) for i in range(100)]
    a.set_input_config(1, br.InputConfig(5, 0, maps))            # A Switch controller
    assert len(fake.in_cfg[1]) == 3 + 8 * 128
    assert fake.in_cfg[1][2] == 100
    back = a.input_config(1)
    assert len(back.mappings) == 100
    assert back.mappings[99].pack() == maps[99].pack()
    # Each chunk after its own select, with the offset as the second 16-bit value
    selects = [d for n, d in fake.writes if n == br.CHR_IN_CTRL]
    assert struct.unpack("<HH", selects[1]) == (1, br.WRITE_CHUNK)


def test_commands():
    fake, a = adapter()
    a.set_global_config(br.GlobalConfig(system=3))
    a.default_config()
    assert bytes(fake.global_cfg) == bytes(4)
    a.reset()
    a.factory_reset()
    assert fake.commands[-3:] == [br.CMD_SET_DEFAULT_CFG, br.CMD_SYS_RESET, br.CMD_SYS_FACTORY]


def test_uuids():
    assert br.SERVICE_UUID == "56830f56-5180-fab0-314b-2fa176799a00"
    assert br.BASE_UUID % br.CHR_CMD == "56830f56-5180-fab0-314b-2fa176799a07"
