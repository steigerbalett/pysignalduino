"""CC1101 commands and responses.

Port of ``FHEM::Devices::SIGNALduino::SD_CC1101`` and the CC1101 response
handlers of ``00_SIGNALduino.pm`` (``CheckccConfResponse``,
``CheckccPatableResponse``, ``CheckCcregResponse``).

The functions here build firmware command strings and read responses. They do
no I/O; :class:`pysignalduino.device.Signalduino` sends the commands.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from ._perl import round_str

# Perl: @cc1101_factory_register
FACTORY_REGISTER = (
    "000D", "012E", "022D", "0347", "04D3", "0591", "063D", "0704",
    "0832", "0900", "0A00", "0B06", "0C00", "0D10", "0EB0", "0F71",
    "1057", "11C4", "1230", "1323", "14B9", "1500", "1607", "1700",
    "1818", "1914", "1A6C", "1B07", "1C00", "1D91", "1E87", "1F6B",
    "20F8", "21B6", "2211", "23E9", "242A", "2500", "261F", "2741",
    "2800",
)  # fmt: skip

# Perl: %cc1101_status_register
STATUS_REGISTER = {
    "30": "PARTNUM       ",
    "31": "VERSION       ",
    "32": "FREQEST       ",
    "33": "LQI           ",
    "34": "RSSI          ",
    "35": "MARCSTATE     ",
    "36": "WORTIME1      ",
    "37": "WORTIME0      ",
    "38": "PKTSTATUS     ",
    "39": "VCO_VC_DAC    ",
    "3A": "TXBYTES       ",
    "3B": "RXBYTES       ",
    "3C": "RCCTRL1_STATUS",
    "3D": "RCCTRL0_STATUS",
}

# Perl: %cc1101_version
CHIP_VERSION = {
    "03": "CC1100",
    "04": "CC1101",
    "14": "CC1101",
    "05": "CC1100E",
    "07": "CC110L",
    "17": "CC110L",
    "08": "CC113L",
    "18": "CC113L",
    "15": "CC115L",
}

# Perl: %cc1101_register (name and default, as FHEM prints them)
REGISTER = {
    "00": "IOCFG2   - 0x0D",
    "01": "IOCFG1   - 0x2E",
    "02": "IOCFG0   - 0x2D",
    "03": "FIFOTHR  - 0x47",
    "04": "SYNC1    - 0xD3",
    "05": "SYNC0    - 0x91",
    "06": "PKTLEN   - 0x3D",
    "07": "PKTCTRL1 - 0x04",
    "08": "PKTCTRL0 - 0x32",
    "09": "ADDR     - 0x00",
    "0A": "CHANNR   - 0x00",
    "0B": "FSCTRL1  - 0x06",
    "0C": "FSCTRL0  - 0x00",
    "0D": "FREQ2    - 0x10",
    "0E": "FREQ1    - 0xB0",
    "0F": "FREQ0    - 0x71",
    "10": "MDMCFG4  - 0x57",
    "11": "MDMCFG3  - 0xC4",
    "12": "MDMCFG2  - 0x30",
    "13": "MDMCFG1  - 0x23",
    "14": "MDMCFG0  - 0xB9",
    "15": "DEVIATN  - 0x00",
    "16": "MCSM2    - 0x07",
    "17": "MCSM1    - 0x00",
    "18": "MCSM0    - 0x18",
    "19": "FOCCFG   - 0x14",
    "1A": "BSCFG    - 0x6C",
    "1B": "AGCCTRL2 - 0x07",
    "1C": "AGCCTRL1 - 0x00",
    "1D": "AGCCTRL0 - 0x91",
    "1E": "WOREVT1  - 0x87",
    "1F": "WOREVT0  - 0x6B",
    "20": "WORCTRL  - 0xF8",
    "21": "FREND1   - 0xB6",
    "22": "FREND0   - 0x11",
    "23": "FSCAL3   - 0xE9",
    "24": "FSCAL2   - 0x2A",
    "25": "FSCAL1   - 0x00",
    "26": "FSCAL0   - 0x1F",
    "27": "RCCTRL1  - 0x41",
    "28": "RCCTRL0  - 0x00",
    "29": "FSTEST   - N/A ",
    "2A": "PTEST    - N/A ",
    "2B": "AGCTEST  - N/A ",
    "2C": "TEST2    - N/A ",
    "2D": "TEST1    - N/A ",
    "2E": "TEST0    - N/A ",
}

# Perl: %patable
PATABLE = {
    433: {
        "-30_dBm": "12",
        "-20_dBm": "0E",
        "-15_dBm": "1D",
        "-10_dBm": "34",
        "-5_dBm": "68",
        "0_dBm": "60",
        "5_dBm": "84",
        "7_dBm": "C8",
        "10_dBm": "C0",
    },
    868: {
        "-30_dBm": "03",
        "-20_dBm": "0F",
        "-15_dBm": "1E",
        "-10_dBm": "27",
        "-5_dBm": "67",
        "0_dBm": "50",
        "5_dBm": "81",
        "7_dBm": "CB",
        "10_dBm": "C2",
    },
}

# Perl: @ampllist, rAmpl in dB
AMPL_LIST = (24, 27, 30, 33, 36, 38, 40, 42)
BANDWIDTHS = (58, 68, 81, 102, 116, 135, 162, 203, 232, 270, 325, 406, 464, 541, 650, 812)
SENSITIVITIES = (4, 8, 12, 16)

# Perl: @modformat, @syncmod in 00_SIGNALduino.pm
MOD_FORMAT = ("2-FSK", "GFSK", "-", "ASK/OOK", "4-FSK", "-", "-", "MSK")
SYNC_MOD = (
    "No preamble/sync",
    "15/16 sync word bits detected",
    "16/16 sync word bits detected",
    "30/32 sync word bits detected",
    "No preamble/sync, carrier-sense above threshold",
    "15/16 + carrier-sense above threshold",
    "16/16 + carrier-sense above threshold",
    "30/32 + carrier-sense above threshold",
)

# Perl: SIGNALduino_WriteInit
WRITE_INIT = ("WS36", "WS3A", "WS34")  # SIDLE, SFRX, SRX


class CC1101Error(ValueError):
    """A CC1101 setting that the device cannot take."""


def patable_band(frequency: float) -> int:
    """The patable band (433 or 868) FHEM uses for a cc1101_frequency."""
    if 433 <= frequency <= 435:
        return 433
    if 863 <= frequency <= 870:
        return 868
    return int(frequency)


def _write(register: int, value: str) -> str:
    """Firmware command to write a configuration register (address + 2)."""
    return f"W{register + 2:02X}{value}"


# Perl: SD_CC1101::SetPatable
def set_patable(power: str, frequency: float = 433) -> list[str]:
    band = patable_band(frequency)
    table = PATABLE.get(band)
    if table is None or power not in table:
        raise CC1101Error(
            f"Frequency {frequency} MHz not supported "
            "(supported frequency ranges: 433.05-434.79 MHz, 863.00-870.00 MHz)."
        )
    return ["x" + table[power], *WRITE_INIT]


# Perl: SD_CC1101::SetRegisters
def set_registers(values: list[str]) -> list[str]:
    """``values`` like ``["0D21", "0E65"]`` (register, value)."""
    non_hex = [v for v in values if not re.fullmatch(r"[0-9A-Fa-f]{4}", v)]
    if non_hex:
        raise CC1101Error(f"wrong parameter value {' '.join(non_hex)}, only hexadecimal four digits allowed")
    wrong = [v for v in values if v[:2].upper() not in REGISTER]
    if wrong:
        raise CC1101Error(f"unknown register position {wrong[0][:2]}")
    return [_write(int(v[:2], 16), v[2:4]) for v in values] + list(WRITE_INIT)


# Perl: SD_CC1101::SetFreq
def set_freq(frequency: float) -> tuple[list[str], str]:
    """Commands for FREQ2..0 and the frequency the chip really gets (MHz, 3 decimals)."""
    f = frequency / 26 * 65536
    f2 = int(f / 65536)
    f1 = int(int(math.fmod(f, 65536)) / 256)
    f0 = int(math.fmod(f, 256))
    real = f"{(f2 * 65536 + f1 * 256 + f0) / 65536 * 26:.3f}"
    return [f"W0F{f2:02x}", f"W10{f1:02x}", f"W11{f0:02x}", *WRITE_INIT], real


# Perl: SD_CC1101::setrAmpl
def set_rampl(value: int) -> list[str]:
    if value < 24 or value > 42:
        raise CC1101Error("A numerical value between 24 and 42 is expected.")
    v = 0
    while v < len(AMPL_LIST) and AMPL_LIST[v] <= value:
        v += 1
    return [f"W1D{v - 1:02d}", *WRITE_INIT]


# Perl: SD_CC1101::SetSens
def set_sens(value: int) -> list[str]:
    if value < 4 or value > 16:
        raise CC1101Error("a numerical value between 4 and 16 is expected")
    return [f"W1F9{int(value / 4 - 1)}", *WRITE_INIT]


# Perl: SD_CC1101::SetDeviatn
def set_deviatn(value: float) -> tuple[list[str], float]:
    value = min(max(value, 1.586914), 380.859375)
    devlast = 0.0
    bitlast = 0
    done = False
    for exponent in range(8):
        for mantissa in range(8):
            deviatn = (8 + mantissa) * (2**exponent) * 26000 / (2**17)
            bits = mantissa + (exponent << 4)
            if value > deviatn:
                devlast, bitlast = deviatn, bits
            else:
                if (deviatn - value) < (value - devlast):
                    devlast, bitlast = deviatn, bits
                done = True
                break
        if done:
            break
    return [f"W17{bitlast:02x}", *WRITE_INIT], devlast


# Perl: SD_CC1101::CalcbWidthReg
def calc_bwidth_reg(reg10: str, bandwidth: float) -> tuple[str, int]:
    """New MDMCFG4 value for a bandwidth in kHz, from the current MDMCFG4."""
    ob = int(reg10, 16) & 0x0F
    bits = bw = 0
    for e in range(4):
        found = False
        for m in range(4):
            bits = (e << 6) + (m << 4)
            bw = int(26000 / (8 * (4 + m) * (1 << e)))
            if bandwidth >= bw:
                found = True
                break
        if found:
            break
    return f"{ob + bits:02x}", bw


def set_bwidth(reg10: str, bandwidth: float) -> tuple[list[str], int]:
    ob, bw = calc_bwidth_reg(reg10, bandwidth)
    return [f"W12{ob}", *WRITE_INIT], bw


# Perl: SD_CC1101::CalcDataRate
def calc_data_rate(reg10: str, data_rate: float) -> tuple[str, str]:
    """MDMCFG4 and MDMCFG3 for a data rate in kBaud."""
    data_rate = min(max(data_rate, 0.0247955), 1621.83)
    ob10 = int(reg10, 16) & 0xF0
    drate_e = int(math.log((data_rate * 1000) * (2**20) / 26000000) / math.log(2))
    drate_m_float = ((data_rate * 1000) * (2**28) / (26000000 * (2**drate_e))) - 256
    drate_mr = int(round_str(drate_m_float, 0))
    drate_m = int(drate_m_float)
    drate_m1 = drate_m + 1
    drate_e1 = drate_e
    if drate_m1 == 256:
        drate_m1 = 0
        drate_e1 += 1
    if drate_mr != drate_m:
        drate_m, drate_e = drate_m1, drate_e1
    return f"{ob10 + drate_e:02x}", f"{drate_m:02x}"


def set_data_rate(reg10: str, data_rate: float) -> list[str]:
    ob1, ob2 = calc_data_rate(reg10, data_rate)
    return [f"W12{ob1}", f"W13{ob2}", *WRITE_INIT]


# Perl: SIGNALduino_rfmode_FreqOffset
def freq_offset(register: list[str], offset_khz: float) -> list[str]:
    """Shift FREQ2..0 in a register list by an offset in kHz (crystal correction)."""
    if offset_khz == 0:
        return register
    reg = {r[:2].upper(): int(r[2:4], 16) for r in register}
    if any(r not in reg for r in ("0D", "0E", "0F")):
        return register
    steps = offset_khz * 65536 / 26000
    freq = (reg["0D"] << 16 | reg["0E"] << 8 | reg["0F"]) + int(steps + (-0.5 if steps < 0 else 0.5))
    new = {"0D": freq >> 16 & 0xFF, "0E": freq >> 8 & 0xFF, "0F": freq & 0xFF}
    return [f"{r[:2].upper()}{new[r[:2].upper()]:02X}" if r[:2].upper() in new else r for r in register]


# Perl: SIGNALduino_rfmode_WriteRegister
def rfmode_write_register(register: list[str], *, volatile: bool = False, offset_khz: float = 0) -> list[str]:
    cmd = "w" if volatile else "W"
    commands = ["WS36", "WS3A"]
    for reg in freq_offset(register, offset_khz):
        commands.append(f"{cmd}{int(reg[:2], 16) + 2:02X}{reg[2:4]}")
    return commands + list(WRITE_INIT)


@dataclass(frozen=True)
class CC1101Config:
    """Decoded answer to ``C0DnF`` (get ccconf)."""

    frequency: float  # MHz
    bandwidth: int  # kHz
    rampl: int  # dB
    sens: int  # dB
    data_rate: float  # kBaud
    modulation: str
    sync_mod: str | None
    deviation: float | None  # kHz
    text: str  # cc1101_config reading
    text_ext: str  # cc1101_config_ext reading


# Perl: SIGNALduino_CheckccConfResponse
def parse_ccconf(response: str) -> CC1101Config:
    parts = response.split("=")
    value = parts[1] if len(parts) > 1 else ""
    if not re.fullmatch(r"[A-F0-9a-f]+", value):
        raise CC1101Error("invalid value from uC. Only hexadecimal values are allowed. Please query again.")
    r: dict[str, int] = {}
    for key in ("0D", "0E", "0F", "10", "11", "12", "15", "1B", "1D"):
        part = value[(int(key, 16) - 13) * 2 : (int(key, 16) - 13) * 2 + 2]
        r[key] = int(part, 16) if part else 0
    frequency = 26 * ((r["0D"] * 256 + r["0E"]) * 256 + r["0F"]) / 65536
    bandwidth = int(26000 / (8 * (4 + ((r["10"] >> 4) & 3)) * (1 << ((r["10"] >> 6) & 3))))
    rampl = AMPL_LIST[r["1B"] & 7]
    sens = 4 + 4 * (r["1D"] & 3)
    data_rate = ((256 + r["11"]) * (2 ** (r["10"] & 15))) * 26000000 / (2**28) / 1000
    text = (
        f"Freq: {frequency:.3f} MHz, Bandwidth: {bandwidth} kHz, rAmpl: {rampl} dB, "
        f"sens: {sens} dB, DataRate: {data_rate:.2f} kBaud"
    )
    modulation = MOD_FORMAT[r["12"] >> 4 & 7]
    text_ext = f"Modulation: {modulation}"
    sync_mod = deviation = None
    if modulation != "ASK/OOK":
        sync_mod = SYNC_MOD[r["12"] & 7]
        deviation_text = round_str((8 + (r["15"] & 7)) * (2 ** ((r["15"] >> 4) & 7)) * 26000 / (2**17), 2)
        deviation = float(deviation_text)
        text_ext += f", Syncmod: {sync_mod}, Deviation: {deviation_text} kHz"
    return CC1101Config(
        frequency=float(f"{frequency:.3f}"),
        bandwidth=bandwidth,
        rampl=rampl,
        sens=sens,
        data_rate=float(f"{data_rate:.2f}"),
        modulation=modulation,
        sync_mod=sync_mod,
        deviation=deviation,
        text=text,
        text_ext=text_ext,
    )


# Perl: SIGNALduino_CheckccPatableResponse
def parse_patable(response: str, frequency: float = 433) -> tuple[str, str | None]:
    """The patable reading (``C3E = C0 ... => 10_dBm``) and the power level."""
    value = response[9:11]
    for power, code in PATABLE.get(patable_band(frequency), {}).items():
        if value == code:
            return f"{response} => {power}", power
    return response, None


# Perl: SIGNALduino_CheckCcregResponse
def parse_ccreg(response: str) -> str:
    if response.startswith("ccreg"):
        overview = re.sub(r"\s\s", "\n", response)
        msg = (
            "\nConfiguration register overview:\n"
            "---------------------------------------------------------\n" + overview + "\n\nConfiguration register "
            "detail:\n---------------------------------------------------------\nadd.  name       def.   cur.\n"
        )
        values = re.sub(r"\s\s", " ", re.sub(r"ccreg\s\d0:\s", "", response)).split(" ")
        for idx, key in enumerate(sorted(REGISTER)):
            current = values[idx] if idx < len(values) else ""
            msg += f"0x{key}  {REGISTER[key]} - 0x{current}\n"
        return "\n" + msg
    match = re.match(r"^C([A-Fa-f0-9]{2}) = ([A-Fa-f0-9]{2})$", response)
    reg, val = (match.group(1), match.group(2)) if match else ("", "")
    if re.fullmatch(r"3[0-9a-dA-D]", reg):
        msg = "\nStatus register detail:\n---------------------------\nadd.  name             cur.\n"
        msg += f"0x{reg}  {STATUS_REGISTER.get(reg.upper(), '')} - 0x{val}"
        if reg == "31" and val in CHIP_VERSION:
            msg += f" Chip {CHIP_VERSION[val]}"
    else:
        msg = "\nConfiguration register detail:\n------------------------------\nadd.  name       def.   cur.\n"
        msg += f"0x{reg}  {REGISTER.get(reg.upper(), '')} - 0x{val}"
    return "\n" + msg + "\n"


def ccreg_valid(register: str) -> bool:
    """Registers ``get ccreg`` accepts (Perl: SIGNALduino_Get_Command_CCReg)."""
    return register.upper() in REGISTER or register == "99" or bool(re.fullmatch(r"3[0-9a-dA-D]", register))


# -- own rfmode profiles (protocols_extra.json) -------------------------------
# Not in FHEM. The profiles of Data.pm are register lists written by hand; the
# own ones are built from their radio parameters, so they can be checked and
# changed: tools/build_protocols_extra.py writes the lists, a test compares.

MODULATIONS = {"2-FSK": 0x00, "GFSK": 0x10, "ASK/OOK": 0x30, "4-FSK": 0x40}
PKTCTRL0_FIXED = 0x00  # fixed length (PKTLEN), no whitening, no CRC: the decoder checks
PKTCTRL0_VARIABLE_CRC_WHITENING = 0x45  # length byte, PN9 whitening and CRC-16 in the chip
PKTCTRL0_VARIABLE_CRC = 0x05


def profile_register(
    *,
    frequency: float,
    data_rate: float,
    deviation: float,
    bandwidth: float,
    sync: str,
    pktlen: int,
    modulation: str = "2-FSK",
    pktctrl0: int = PKTCTRL0_FIXED,
    sync_30_32: bool = False,
    agcctrl1: int = 0x68,
    sync_mode: int | None = None,
    overrides: dict[int, int] | None = None,
) -> list[str]:
    """Register list ("RRVV", as in Data.pm) of an rfmode profile for the SIGNALduino firmware.

    The firmware reads the FIFO when GDO2 rises (IOCFG2 0x01: FIFO threshold
    reached or end of packet) and sends its bytes as ``MN;D=...``. The FIFO
    threshold is set above ``pktlen`` so a packet arrives in one piece.
    ``pktlen``: bytes after the sync word (fixed length) or the largest
    packet (variable length, with ``pktctrl0`` 0x45/0x05; the chip then adds
    RSSI and LQI, PKTCTRL1 0x0C drops packets with a bad CRC).
    ``sync_mode``: SYNC_MODE of MDMCFG2 (default 2, 16/16 sync bits; 3 with
    ``sync_30_32``; 4 = no sync, carrier sense, for capture profiles).
    ``overrides``: register values taken over as they are (published
    register sets of a device, e.g. Hekatron, Homematic).
    """
    if not 1 <= pktlen <= 60:
        raise CC1101Error("pktlen must be 1..60 (FIFO of 64 bytes)")
    if len(sync) != 4:
        raise CC1101Error("sync must be 4 hex digits")
    variable = pktctrl0 & 0x03 == 0x01
    f = round(frequency / 26 * 65536)
    mdmcfg4, _ = calc_bwidth_reg("00", bandwidth)
    mdmcfg4, mdmcfg3 = calc_data_rate(mdmcfg4, data_rate / 1000)
    deviatn = set_deviatn(deviation)[0][0][3:5]
    fifothr = min(0x0E, (pktlen + (3 if variable else 0)) // 4)
    values = {
        0x00: 0x01,  # IOCFG2: RX FIFO threshold or end of packet
        0x02: 0x2E,  # IOCFG0: high impedance
        0x03: 0x40 | fifothr,  # FIFOTHR
        0x04: int(sync[:2], 16),  # SYNC1
        0x05: int(sync[2:], 16),  # SYNC0
        0x06: pktlen if not variable else 0xFF,  # PKTLEN (variable: max length)
        0x07: 0x0C if variable else 0x80,  # PKTCTRL1: CRC autoflush + status / PQT 4
        0x08: pktctrl0,
        0x0D: f >> 16 & 0xFF,
        0x0E: f >> 8 & 0xFF,
        0x0F: f & 0xFF,
        0x10: int(mdmcfg4, 16),
        0x11: int(mdmcfg3, 16),
        0x12: MODULATIONS[modulation] | (sync_mode if sync_mode is not None else 0x03 if sync_30_32 else 0x02),
        0x13: 0x22,  # MDMCFG1: 4 preamble bytes, CHANSPC_E 2
        0x14: 0xF8,  # MDMCFG0
        0x15: int(deviatn, 16),
        0x19: 0x16,  # FOCCFG
        0x1B: 0x43,  # AGCCTRL2
        0x1C: agcctrl1,
    }
    values.update(overrides or {})
    return [f"{reg:02X}{value:02X}" for reg, value in sorted(values.items())]
