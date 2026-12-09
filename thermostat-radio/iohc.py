"""io-homecontrol demodulation and frame parsing for raw RTL-SDR samples.

Frame layout (from rtl_433's somfy_iohc.c), after preamble 0x55.. and sync ff33,
every byte UART-framed (start 0, 8 data bits LSB first, stop 1), 38.4 kbit/s FSK:

  [ctrl1: end,start,mode,len(5)] [ctrl2] [dst 3] [src 3] [cmd 1] [data ...]
  [counter 2] [MAC 6]   <- only when mode bit = 1 (one-way)
  [CRC-16/KERMIT 2]     <- over the whole frame, result 0 when valid

Written because rtl_433's own decoder fails here: the thermostat is close enough
to overload the stick (most samples clipped), and the FSK slicer below copes
with that where rtl_433's does not.

One burst often holds two frames: in the two-way mode the heat pump answers
within a millisecond of the thermostat's frame, on the same channel, so there
is no silence between them. decode_frames() reads them all.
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
    # The quietest fifth, not the median: during an exchange more than half of
    # the time is signal.
    quiet = float(np.percentile(p, 20))
    noise = quiet if noise is None else noise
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
    return out, quiet


def crc16_kermit(data):
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc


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


BAUD = 38400
DECIMATE = 4            # the bits are sliced at a quarter of the sample rate
WINDOW = 0.036          # seconds looked at per frame: the longest one and some
# Samples (after decimating) the frequency is averaged over before slicing.
# 10 reads most frames; the others each recover some that 10 does not, mostly
# the heat pump's, which start right behind the thermostat's much stronger ones.
SMOOTHINGS = (10, 8, 12, 14, 6)


def _baseband(seg, fs):
    """Centre seg on its strongest tone and keep +-100 kHz around it, at a
    quarter of the rate. One FFT does the tuning, the filter and the peak."""
    n = len(seg)
    nfft = -(-n // 4096) * 4096
    spec = np.fft.fft(seg, nfft)
    k = int(np.abs(spec).argmax())
    fpk = (k if k < nfft // 2 else k - nfft) * fs / nfft
    m = nfft // DECIMATE
    idx = (k + np.fft.fftfreq(m, 1 / m).astype(int)) % nfft
    f = np.abs(np.fft.fftfreq(m, DECIMATE / fs))
    taper = np.clip((130e3 - f) / 60e3, 0, 1)       # flat to 70 kHz, gone at 130
    return fpk, np.fft.ifft(spec[idx] * taper)[: n // DECIMATE]


def _slice(inst, spb):
    """Bits from the instantaneous frequency, the clock following the bit
    transitions. Returns the bits and where each starts, in samples of inst."""
    centre = (np.percentile(inst, 10) + np.percentile(inst, 90)) / 2
    hard = inst > centre
    trans = np.flatnonzero(np.diff(hard.astype(np.int8))) + 1
    bits, where, ti = [], [], 0
    pos = float(trans[0]) if len(trans) else 0.0
    while pos + spb / 2 < len(hard):
        bits.append("1" if hard[int(pos + spb / 2)] else "0")
        where.append(pos)
        nxt = pos + spb
        while ti < len(trans) and trans[ti] < pos + spb / 2:
            ti += 1
        if ti < len(trans) and abs(trans[ti] - nxt) < spb / 3:
            nxt = float(trans[ti])
        pos = nxt
    return "".join(bits), where


def _first_frame(seg, fs):
    """The first CRC-checked frame in seg: (freq offset, bytes, first sample,
    sample after its end). bytes is None when there is none."""
    fpk, y = _baseband(seg, fs)
    raw = np.angle(y[1:] * np.conj(y[:-1]))
    spb = fs / DECIMATE / BAUD
    for smooth in SMOOTHINGS:
        bits, where = _slice(np.convolve(raw, np.ones(smooth) / smooth, mode="same"), spb)
        best = None
        for bb in (bits, bits.translate(str.maketrans("01", "10"))):
            k = bb.find(SYNC)
            while k >= 0:
                data = _uart(bb, k + len(SYNC))
                if data:
                    n = (data[0] & 0x1F) + 3
                    frame = data[:n]
                    if len(frame) == n and n >= 11 and crc16_kermit(frame) == 0:
                        if best is None or k < best[0]:
                            best = (k, k + len(SYNC) + 10 * n, frame)
                        break
                k = bb.find(SYNC, k + 1)
        if best:
            start = int(where[best[0]] * DECIMATE)
            end = int(where[min(best[1], len(where) - 1)] * DECIMATE)
            return fpk, best[2], start, end
    return fpk, None, 0, 0


def decode_frames(seg, fs):
    """Every frame in a burst: [(freq offset in Hz, sample its sync starts at,
    parsed frame)], and the offset of the burst's strongest tone."""
    out, pos, window = [], 0, int(WINDOW * fs)
    first_fpk = None
    while len(seg) - pos >= fs * 0.002 and len(out) < 8:
        fpk, frame, start, end = _first_frame(seg[pos : pos + window], fs)
        if first_fpk is None:
            first_fpk = fpk
        if frame is None:
            break
        out.append((fpk, pos + start, parse(frame)))
        pos += end
    return out, first_fpk
