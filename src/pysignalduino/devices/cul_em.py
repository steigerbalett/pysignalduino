"""Port of FHEM/15_CUL_EM.pm (fhem-mirror): ELV EM 1000 energy monitors (EMWZ, EMEM, EMGZ)."""

from __future__ import annotations

import time
from typing import Any

from .._perl import num
from ..parser import DecodedMessage
from . import DeviceMessage, device_message, register
from ._context import DeviceContext, DeviceRecord, ReadingsUpdate

MODULE = "CUL_EM"


# Perl: CUL_EM_Define (the correction factors it derives from the code)
def _corr(record: DeviceRecord, code: int) -> tuple[float, float]:
    corr1 = record.attr("corr1")
    corr2 = record.attr("corr2")
    if 1 <= code <= 4:  # EMWZ: nRotation in 5 minutes
        return 12 / num(corr1 if corr1 is not None else 150), 12 / num(corr2 if corr2 is not None else 1800)
    if 5 <= code <= 8:  # EMEM: power, energy
        return num(corr1 if corr1 is not None else 0.01), num(corr2 if corr2 is not None else 0.001)
    if 9 <= code <= 12:  # EMGZ
        return num(corr1 if corr1 is not None else 0.01), num(corr2 if corr2 is not None else 0.01)
    return 1, 1


# Perl: CUL_EM_Parse
def parse(msg: DecodedMessage, ctx: DeviceContext) -> list[DeviceMessage]:
    # 0123456789012345678
    # E01012471B80100B80B -> Type 01, Code 01, Cnt 10
    a = msg.dmsg
    tpe = num(a[1:3])
    cde = int(a[3:5], 16)

    seqno = int(a[5:7], 16)
    total_cnt = int(a[9:11] + a[7:9], 16)
    current_cnt = int(a[13:15] + a[11:13], 16)
    peak_cnt = int(a[17:19] + a[15:17], 16)

    # these are the raw readings from the device
    val = f"CNT: {seqno} CUM: {total_cnt}  5MIN: {current_cnt}  TOP: {peak_cnt}"

    record = ctx.record(str(cde), MODULE)
    if record.ignored:
        return []
    now = ctx.clock()
    readings: dict[str, Any] = {"RAW": val}

    total_cnt_last = num(record.reading("total_cnt", 0))
    basis_cnt = num(record.reading("basis", 0))
    corr1, corr2 = _corr(record, cde)

    peak: float
    if tpe != 2:
        peak = 3000 / peak_cnt * corr1 if current_cnt and peak_cnt else 0
        # when EM detection toggles/glitches somewhere the internal EM-Counter
        # increments by one and the device registers a very hi peak value.
        # Fix this by checking against a maximum peak level.
        maxpeak = record.attr("maxPeak")
        if maxpeak is not None and peak > num(maxpeak):
            current_cnt -= 1
            # as total_cnt is "owned" by EM we decrement our basis_cnt
            basis_cnt -= 1
            readings["basis"] = basis_cnt
            peak = current_cnt * corr1
            peak_cnt = int(3000 * corr1 / peak) if peak else 0
    else:
        peak = peak_cnt * corr1

    # correct counter wraparound
    if total_cnt < total_cnt_last:
        # check: real wraparound or reset only
        basis_cnt += 65536 if total_cnt_last > 65000 else total_cnt_last
        readings["basis"] = basis_cnt
    counter_offset = num(record.attr("CounterOffset", 0))

    total = ((basis_cnt + total_cnt) * corr2) + counter_offset
    current = current_cnt * corr1
    state = f"CNT: {seqno} CUM: {total:0.3f}  5MIN: {current:0.3f}  TOP: {peak:0.3f}"

    readings.update(
        total_cnt=total_cnt,
        current_cnt=current_cnt,
        peak_cnt=peak_cnt,
        seqno=seqno,
        total=total,
        current=current,
        peak=peak,
    )

    # CUMULATE day and month
    tsecs_prev = num(record.reading("tsecs", 0))
    tsecs = int(now)
    readings["tsecs"] = tsecs
    cost = num(record.attr("CostPerUnit", 0))
    basicfee = num(record.attr("BasicFeePerMonth", 0))

    cum_day = record.reading("cum_day")
    if cum_day is None:
        readings["cum_day"] = f"CUM_DAY: {0:0.3f} CUM: {total:0.3f} COST: {0:0.2f}"
    else:
        before, after = time.localtime(tsecs_prev), time.localtime(tsecs)
        if before.tm_mday != after.tm_mday:
            cmv = str(cum_day).split()
            last = num(cmv[3]) if len(cmv) > 3 else 0
            readings["cum_day"] = f"CUM_DAY: {total - last:0.3f} CUM: {total:0.3f} COST: {(total - last) * cost:0.2f}"
            if before.tm_mon != after.tm_mon:
                cum_month = record.reading("cum_month")
                if cum_month is None:
                    readings["cum_month"] = f"CUM_MONTH: {0:0.3f} CUM: {total:0.3f} COST: {0:0.2f}"
                else:
                    cmv = str(cum_month).split()
                    last = num(cmv[3]) if len(cmv) > 3 else 0
                    readings["cum_month"] = (
                        f"CUM_MONTH: {total - last:0.3f} CUM: {total:0.3f} "
                        f"COST: {(total - last) * cost + basicfee:0.2f}"
                    )

    update = ReadingsUpdate(record, now)
    update.bulk("state", state)
    for name, value in readings.items():
        update.bulk(name, value)
    return [device_message(msg, record, _model(cde), update.values)]


def _model(code: int) -> str:
    """The ``model`` attribute FHEM's autocreate would suggest: EMWZ 1-4, EMEM 5-8, EMGZ 9-12."""
    return "EMWZ" if code <= 4 else "EMEM" if code <= 8 else "EMGZ"


register(
    MODULE,
    parse,
    match=r"^E0.................$",
    params=("corr1", "corr2", "CostPerUnit", "BasicFeePerMonth"),
)
