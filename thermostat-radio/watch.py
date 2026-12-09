"""Two ways of noticing what is not the thermostat, for the water meter hunt.

Band: the power in every slice of the received band, once a second, like
rtl_power. A LoRaWAN uplink is far too weak to stand out as a burst, but it
raises the power in its 125 kHz channel by a few dB for a second or two.

weak_bursts: transmissions near the centre frequency (868.95 MHz, where a
wM-Bus meter broadcasts) that are too weak for the burst detector in iohc.py.
That one looks at the whole 2.4 MHz; this one only at the 300 kHz around the
centre, where there is an eighth of the noise.
"""
import numpy as np

SLICES = 128            # 18.75 kHz each at 2.4 MS/s
EVERY = 4               # use one block of samples in four: plenty to average
_HANN = np.hanning(SLICES).astype(np.float32)


class Band:
    """Averages the spectrum per clock second; add() returns a finished
    second as (time, number of samples, dB per slice, lowest first), else None."""

    def __init__(self):
        self.second, self.total, self.blocks = None, None, 0

    def add(self, t, x):
        done = None
        if self.second is not None and int(t) != self.second:
            if self.blocks:
                db = 10 * np.log10(np.fft.fftshift(self.total) / self.blocks + 1e-12)
                done = (self.second, self.blocks * SLICES, db)
            self.total, self.blocks = None, 0
        self.second = int(t)
        blocks = x[: len(x) // SLICES * SLICES].reshape(-1, SLICES)[::EVERY]
        power = (np.abs(np.fft.fft(blocks * _HANN, axis=1)) ** 2).sum(0)
        self.total = power if self.total is None else self.total + power
        self.blocks += len(blocks)
        return done


NARROW = 8              # average this many samples: 300 kHz around the centre
BLOCK = 75              # of those per power reading: 0.25 ms
FACTOR = 2.5            # times the noise power to count as signal
MIN_BLOCKS = 8          # for at least 2 ms
JOIN_BLOCKS = 6         # pieces up to 1.5 ms apart are one transmission


def weak_bursts(buf):
    """(start, end) in samples of buf for what stands out near the centre."""
    n = len(buf) // (NARROW * BLOCK) * BLOCK
    if n == 0:
        return []
    y = buf[: n * NARROW].reshape(n, NARROW).mean(1)
    # The stick's own offset sits exactly on the centre: take it out.
    y = y - (np.median(y.real) + 1j * np.median(y.imag))
    p = (y.real ** 2 + y.imag ** 2).reshape(-1, BLOCK).mean(1)
    active = np.flatnonzero(p > FACTOR * np.percentile(p, 20))
    spans, start, prev = [], None, None
    for i in active:
        if start is None or i > prev + JOIN_BLOCKS:
            if start is not None:
                spans.append((start, prev))
            start = i
        prev = i
    if start is not None:
        spans.append((start, prev))
    size = NARROW * BLOCK
    return [(a * size, (b + 1) * size) for a, b in spans
            if np.count_nonzero((active >= a) & (active <= b)) >= MIN_BLOCKS]


def peak_offset(segment, fs):
    """Offset from the centre, in Hz, of a segment's strongest frequency."""
    spec = np.abs(np.fft.fft(segment - segment.mean(), 8192))
    return float(np.fft.fftfreq(8192, 1 / fs)[spec.argmax()])
