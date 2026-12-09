"""io-homecontrol demodulation and frame parsing for raw RTL-SDR samples.

Frame layout (from rtl_433's somfy_iohc.c), after preamble 0x55.. and sync ff33,
every byte UART-framed (start 0, 8 data bits LSB first, stop 1), 38.4 kbit/s FSK:

  [ctrl1: end,start,mode,len(5)] [ctrl2] [dst 3] [src 3] [cmd 1] [data ...]
  [counter 2] [MAC 6]   <- only when mode bit = 1 (one-way)
  [CRC-16/KERMIT 2]     <- over the whole frame, result 0 when valid

Written because rtl_433's own decoder fails here: the thermostat is close enough
to overload the stick (most samples clipped), and the FSK slicer below copes
with that where rtl_433's does not.
"""
import numpy as np

SYNC = "01111111110110011001"  # 0xff33 UART-framed, as transmitted


def to_complex(raw_u8):
    return (raw_u8[0::2].astype(np.float32) - 127.5) + 1j * (raw_u8[1::2].astype(np.float32) - 127.5)


def find_bursts(x, fs, factor=4.0, noise=None):
    """Return (start, end) sample indices of bursts well above the noise."""
    blk = int(fs * 0.00025)
    n = len(x) // blk
    if n == 0:
        return [], noise
    p = np.abs(x[: n * blk]).reshape(n, blk).max(1)
    noise = float(np.median(p)) if noise is None else noise
    active = np.flatnonzero(p > factor * noise)
    out, start, prev = [], None, None
    for i in active:
        if start is None or i > prev + 2:
            if start is not None:
                out.append((max(0, (start - 1) * blk), min(len(x), (prev + 2) * blk)))
            start = i
        prev = i
    if start is not None:
        out.append((max(0, (start - 1) * blk), min(len(x), (prev + 2) * blk)))
    return out, float(np.median(p))


def _lowpass(sig, cutoff, fs):
    n = 129
    t = np.arange(n) - (n - 1) / 2
    h = np.sinc(2 * cutoff / fs * t) * np.hamming(n)
    return np.convolve(sig, h / h.sum(), mode="same")


def crc16_kermit(data):
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc


def _bits(seg, fs, baud):
    spec = np.abs(np.fft.fft(seg, 1 << 16))
    freqs = np.fft.fftfreq(1 << 16, 1 / fs)
    fpk = float(freqs[spec.argmax()])
    t = np.arange(len(seg)) / fs
    y = _lowpass(seg * np.exp(-2j * np.pi * fpk * t), 100e3, fs)
    inst = np.angle(y[1:] * np.conj(y[:-1])) * fs / (2 * np.pi)
    inst = np.convolve(inst, np.ones(41) / 41, mode="same")  # 41 samples: best on the heat pump's short frames
    centre = (np.percentile(inst, 10) + np.percentile(inst, 90)) / 2
    hard = inst > centre
    spb = fs / baud
    trans = np.flatnonzero(np.diff(hard.astype(np.int8))) + 1
    bits, ti = [], 0
    pos = float(trans[0]) if len(trans) else 0.0
    while pos + spb / 2 < len(hard):
        bits.append("1" if hard[int(pos + spb / 2)] else "0")
        nxt = pos + spb
        while ti < len(trans) and trans[ti] < pos + spb / 2:
            ti += 1
        if ti < len(trans) and abs(trans[ti] - nxt) < spb / 3:
            nxt = float(trans[ti])
        pos = nxt
    return fpk, "".join(bits)


def _uart(bits, pos):
    out = []
    while pos + 10 <= len(bits):
        f = bits[pos : pos + 10]
        if f[0] != "0" or f[9] != "1":
            break
        out.append(int(f[1:9][::-1], 2))
        pos += 10
    return out


def parse(frame):
    """Split a CRC-checked frame into its fields."""
    mode = (frame[0] >> 5) & 1  # 1 = one-way: carries counter + MAC
    body = frame[9:-2]
    d = {
        "hex": bytes(frame).hex(),
        "mode": "1W" if mode else "2W",
        "start": (frame[0] >> 6) & 1,
        "end": (frame[0] >> 7) & 1,
        "ctrl2": f"{frame[1]:02x}",
        "dst": bytes(frame[2:5]).hex(),
        "src": bytes(frame[5:8]).hex(),
        "cmd": f"{frame[8]:02x}",
    }
    if mode and len(body) >= 8:
        d["counter"], d["mac"] = bytes(body[-8:-6]).hex(), bytes(body[-6:]).hex()
        body = body[:-8]
    d["data"] = bytes(body).hex()
    return d


def decode_burst(seg, fs, baud=38400):
    """Return (freq_offset_hz, parsed_frame_or_None, info)."""
    if len(seg) < fs * 0.002:
        return None, None, "short"
    fpk, bits = _bits(seg, fs, baud)
    for bb in (bits, bits.translate(str.maketrans("01", "10"))):
        k = bb.find(SYNC)
        if k < 0:
            continue
        data = _uart(bb, k + len(SYNC))
        if not data:
            continue
        msg_len = data[0] & 0x1F
        frame = data[: msg_len + 3]
        if len(frame) == msg_len + 3 and msg_len >= 8 and crc16_kermit(frame) == 0:
            return fpk, parse(frame), "ok"
        return fpk, None, "crc " + bytes(frame).hex()
    return fpk, None, "nosync"
