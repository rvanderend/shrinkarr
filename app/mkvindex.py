"""The keyframe times from the index (Cues) of an MKV: a few reads, instead of the whole file."""
import statistics


class NoIndex(Exception):
    pass


def _vint(b: bytes, p: int, keep_marker: bool = False) -> tuple[int, int, int]:
    """(value, next position, length) of an EBML number."""
    first, n, mark = b[p], 1, 0x80
    while n <= 8 and not first & mark:
        n, mark = n + 1, mark >> 1
    v = int.from_bytes(b[p:p + n], "big")
    return v if keep_marker else v & ((1 << 7 * n) - 1), p + n, n


def _elements(b: bytes, p: int, end: int):
    """(id, position, size) of the elements between p and end."""
    while p < end:
        i, p, _ = _vint(b, p, True)
        size, p, n = _vint(b, p)
        if size == (1 << 7 * n) - 1:  # unknown size
            size = end - p
        yield i, p, size
        p += size


def _uint(b: bytes, p: int, size: int) -> int:
    return int.from_bytes(b[p:p + size], "big")


def keyframes(path: str) -> list[float]:
    """Times of the video keyframes in an MKV written by ffmpeg (which indexes each of them). The video is
    the first track there. Raises NoIndex when the file has no index that can be read."""
    try:
        with open(path, "rb") as f:
            head = f.read(1 << 16)
            _, p, _ = _vint(head, 0, True)
            size, p, _ = _vint(head, p)
            i, p, _ = _vint(head, p + size, True)
            if i != 0x18538067:  # Segment
                raise NoIndex
            _, segment, _ = _vint(head, p)
            at, scale = None, 1_000_000
            for i, p, size in _elements(head, segment, len(head)):
                if i == 0x114D9B74:  # SeekHead
                    for i2, p2, size2 in _elements(head, p, p + size):
                        if i2 == 0x4DBB:
                            seek = {k: _uint(head, a, n) for k, a, n in _elements(head, p2, p2 + size2)}
                            if seek.get(0x53AB) == 0x1C53BB6B:
                                at = segment + seek[0x53AC]
                elif i == 0x1549A966:  # Info
                    for i2, p2, size2 in _elements(head, p, p + size):
                        if i2 == 0x2AD7B1:
                            scale = _uint(head, p2, size2)
                    break
            if at is None:
                raise NoIndex
            f.seek(at)
            start = f.read(12)
            i, p, _ = _vint(start, 0, True)
            size, p, _ = _vint(start, p)
            if i != 0x1C53BB6B or size > 1 << 28:
                raise NoIndex
            f.seek(at + p)
            cues = f.read(size)
        times = set()
        for i, p, size in _elements(cues, 0, len(cues)):
            if i != 0xBB:  # CuePoint
                continue
            t, tracks = 0, []
            for i2, p2, size2 in _elements(cues, p, p + size):
                if i2 == 0xB3:
                    t = _uint(cues, p2, size2)
                elif i2 == 0xB7:
                    tracks += [_uint(cues, a, n) for k, a, n in _elements(cues, p2, p2 + size2) if k == 0xF7]
            if 1 in tracks:
                times.add(t * scale / 1e9)
    except (IndexError, KeyError) as e:
        raise NoIndex from e
    if len(times) < 3:
        raise NoIndex
    return sorted(times)


def regular(times: list[float], audio_end: float) -> bool:
    """Whether the keyframes rule out missing picture. The hardware encoders put one at a fixed distance, so
    a longer distance is a hole, and a last one far from the end of the sound a picture that stops early.
    False says nothing yet: x265 also puts keyframes at scene changes, for example."""
    steps = [b - a for a, b in zip(times, times[1:])]
    usual = statistics.median(steps)
    fixed = sum(abs(s - usual) < 0.1 for s in steps) >= 0.9 * len(steps)
    extra = times[0] + sum(s - usual for s in steps if s > usual + 0.1)
    return fixed and extra < 1 and audio_end - times[-1] < usual + 2
