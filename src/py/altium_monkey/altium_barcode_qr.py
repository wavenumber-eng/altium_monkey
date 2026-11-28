"""
QR Code modules for PCB barcode text, as Altium makes them.

Altium encodes a QR code barcode text with the QRCoder library (1.5.1) it
bundles: `CreateQrCode(text, ECCLevel.M)`, read back without quiet zones
(Altium's QR data string). The
mode is chosen for the whole text (numeric, alphanumeric or byte), the version
is the smallest that holds it, and the mask is the one QRCoder scores lowest.
"""

from __future__ import annotations

from collections.abc import Callable

# Level M per version: ECC codewords per block, then the blocks and data
# codewords per block of each group (QRCoder `capacityECCBaseValues`).
_LEVEL_M_BLOCKS: tuple[tuple[int, int, int, int, int], ...] = (
    (10, 1, 16, 0, 0),
    (16, 1, 28, 0, 0),
    (26, 1, 44, 0, 0),
    (18, 2, 32, 0, 0),
    (24, 2, 43, 0, 0),
    (16, 4, 27, 0, 0),
    (18, 4, 31, 0, 0),
    (22, 2, 38, 2, 39),
    (22, 3, 36, 2, 37),
    (26, 4, 43, 1, 44),
    (30, 1, 50, 4, 51),
    (22, 6, 36, 2, 37),
    (22, 8, 37, 1, 38),
    (24, 4, 40, 5, 41),
    (24, 5, 41, 5, 42),
    (28, 7, 45, 3, 46),
    (28, 10, 46, 1, 47),
    (26, 9, 43, 4, 44),
    (26, 3, 44, 11, 45),
    (26, 3, 41, 13, 42),
    (26, 17, 42, 0, 0),
    (28, 17, 46, 0, 0),
    (28, 4, 47, 14, 48),
    (28, 6, 45, 14, 46),
    (28, 8, 47, 13, 48),
    (28, 19, 46, 4, 47),
    (28, 22, 45, 3, 46),
    (28, 3, 45, 23, 46),
    (28, 21, 45, 7, 46),
    (28, 19, 47, 10, 48),
    (28, 2, 46, 29, 47),
    (28, 10, 46, 23, 47),
    (28, 14, 46, 21, 47),
    (28, 14, 46, 23, 47),
    (28, 12, 47, 26, 48),
    (28, 6, 47, 34, 48),
    (28, 29, 46, 14, 47),
    (28, 13, 46, 32, 47),
    (28, 40, 47, 7, 48),
    (28, 18, 47, 31, 48),
)

# Alignment pattern centre coordinates per version (QRCoder
# `alignmentPatternBaseValues`).
_ALIGNMENT_CENTRES: tuple[tuple[int, ...], ...] = (
    (),
    (6, 18),
    (6, 22),
    (6, 26),
    (6, 30),
    (6, 34),
    (6, 22, 38),
    (6, 24, 42),
    (6, 26, 46),
    (6, 28, 50),
    (6, 30, 54),
    (6, 32, 58),
    (6, 34, 62),
    (6, 26, 46, 66),
    (6, 26, 48, 70),
    (6, 26, 50, 74),
    (6, 30, 54, 78),
    (6, 30, 56, 82),
    (6, 30, 58, 86),
    (6, 34, 62, 90),
    (6, 28, 50, 72, 94),
    (6, 26, 50, 74, 98),
    (6, 30, 54, 78, 102),
    (6, 28, 54, 80, 106),
    (6, 32, 58, 84, 110),
    (6, 30, 58, 86, 114),
    (6, 34, 62, 90, 118),
    (6, 26, 50, 74, 98, 122),
    (6, 30, 54, 78, 102, 126),
    (6, 26, 52, 78, 104, 130),
    (6, 30, 56, 82, 108, 134),
    (6, 34, 60, 86, 112, 138),
    (6, 30, 58, 86, 114, 142),
    (6, 34, 62, 90, 118, 146),
    (6, 30, 54, 78, 102, 126, 150),
    (6, 24, 50, 76, 102, 128, 154),
    (6, 28, 54, 80, 106, 132, 158),
    (6, 32, 58, 84, 110, 136, 162),
    (6, 26, 54, 82, 110, 138, 166),
    (6, 30, 58, 86, 114, 142, 170),
)

# Remainder bits after the codewords, per version (QRCoder `remainderBits`).
_REMAINDER_BITS = (
    (0,) + (7,) * 5 + (0,) * 7 + (3,) * 7 + (4,) * 7 + (3,) * 7 + (0,) * 6
)
_ALPHANUMERIC = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
_NUMERIC, _ALPHA, _BYTE = 1, 2, 4
_LEVEL_M_BITS = "00"

_MASKS: tuple[Callable[[int, int], bool], ...] = (
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (y // 2 + x // 3) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
)


def _antilog_tables() -> tuple[list[int], list[int]]:
    exp = [0] * 256
    log = [0] * 256
    value = 1
    for power in range(256):
        exp[power] = value
        value *= 2
        if value > 255:
            value ^= 0x11D
    # QRCoder looks a value's exponent up as the first match, so 1 is 0.
    for power in range(254, -1, -1):
        log[exp[power]] = power
    return exp, log


_EXP, _LOG = _antilog_tables()


class QrCodeTooLongError(ValueError):
    """The text does not fit a version 40 QR code at level M."""


def _mode(text: str) -> int:
    mode = _NUMERIC
    for char in text:
        if not "0" <= char <= "9":
            mode = _ALPHA
            if char not in _ALPHANUMERIC:
                return _BYTE
    return mode


def _byte_payload(text: str) -> bytes:
    """ISO-8859-1 when every character fits it, else UTF-8 without an ECI."""

    if all(ord(char) <= 0xFF for char in text):
        return text.encode("latin-1")
    # .NET encodes a lone surrogate as U+FFFD.
    units = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return units.encode("utf-8")


def _bits(value: int, width: int) -> str:
    return format(value, "b").rjust(width, "0")


def _payload_bits(text: str, mode: int) -> tuple[str, int]:
    """The data bits and the character count the count indicator holds."""

    if mode == _NUMERIC:
        groups = [text[i : i + 3] for i in range(0, len(text), 3)]
        width = {3: 10, 2: 7, 1: 4}
        return "".join(_bits(int(g), width[len(g)]) for g in groups), len(text)
    if mode == _ALPHA:
        out = []
        for i in range(0, len(text) - 1, 2):
            pair = _ALPHANUMERIC.index(text[i]) * 45 + _ALPHANUMERIC.index(text[i + 1])
            out.append(_bits(pair, 11))
        if len(text) % 2:
            out.append(_bits(_ALPHANUMERIC.index(text[-1]), 6))
        return "".join(out), len(text)
    data = _byte_payload(text)
    return "".join(_bits(b, 8) for b in data), len(data)


def _count_bits(version: int, mode: int) -> int:
    if version < 10:
        return {_NUMERIC: 10, _ALPHA: 9}.get(mode, 8)
    if version < 27:
        return {_NUMERIC: 12, _ALPHA: 11}.get(mode, 16)
    return {_NUMERIC: 14, _ALPHA: 13}.get(mode, 16)


def _capacity(version: int, mode: int) -> int:
    ecc, g1, c1, g2, c2 = _LEVEL_M_BLOCKS[version - 1]
    free = (g1 * c1 + g2 * c2) * 8 - 4 - _count_bits(version, mode)
    if mode == _NUMERIC:
        return free // 10 * 3 + (2 if free % 10 >= 7 else 1 if free % 10 >= 4 else 0)
    if mode == _ALPHA:
        return free // 11 * 2 + (1 if free % 11 >= 6 else 0)
    return free // 8


def _version(count: int, mode: int) -> int:
    for version in range(1, 41):
        if _capacity(version, mode) >= count:
            return version
    raise QrCodeTooLongError(f"{count} characters do not fit a level M QR code")


def _generator(ecc: int) -> list[int]:
    """The generator polynomial's alpha exponents, highest power first."""

    poly = [0, 0]
    for power in range(1, ecc):
        product: dict[int, int] = {}
        for i, a in enumerate(poly):
            for j, b in enumerate((0, power)):
                degree = len(poly) - 1 - i + 1 - j
                product[degree] = product.get(degree, 0) ^ _EXP[(a + b) % 255]
        poly = [_LOG[product[d]] for d in sorted(product, reverse=True)]
    return poly


def _ecc_words(data: list[int], ecc: int) -> list[int]:
    """QRCoder's long division: the remainder window, as it leaves it.

    A zero leading term shifts the window down by one instead of shrinking
    it, and the division ends when the window's last term reaches x^0.
    """

    generator = _generator(ecc)
    window = list(data)
    lead = len(data) - 1 + ecc
    while window and lead - len(window) + 1 > 0:
        if window[0] == 0:
            window = window[1:] + [0]
        else:
            factor = _LOG[window[0]]
            scaled = [_EXP[(g + factor) % 255] for g in generator]
            width = max(len(window), len(scaled))
            window = [
                (window[i] if i < len(window) else 0)
                ^ (scaled[i] if i < len(scaled) else 0)
                for i in range(width)
            ][1:]
        lead -= 1
    return window


def _codewords(text: str) -> tuple[int, list[int]]:
    mode = _mode(text)
    payload, count = _payload_bits(text, mode)
    version = _version(count, mode)
    bits = _bits(mode, 4) + _bits(count, _count_bits(version, mode)) + payload
    ecc, g1, c1, g2, c2 = _LEVEL_M_BLOCKS[version - 1]
    capacity = (g1 * c1 + g2 * c2) * 8
    bits += "0" * min(max(capacity - len(bits), 0), 4)
    if len(bits) % 8:
        bits += "0" * (8 - len(bits) % 8)
    while len(bits) < capacity:
        bits += "1110110000010001"
    bits = bits[:capacity]
    words = [int(bits[i : i + 8], 2) for i in range(0, capacity, 8)]
    blocks = []
    start = 0
    for size in [c1] * g1 + [c2] * g2:
        blocks.append(words[start : start + size])
        start += size
    eccs = [_ecc_words(block, ecc) for block in blocks]
    out = []
    for i in range(max(c1, c2)):
        out.extend(block[i] for block in blocks if len(block) > i)
    for i in range(ecc):
        out.extend(words_[i] for words_ in eccs if len(words_) > i)
    return version, out


class _Matrix:
    def __init__(self, version: int) -> None:
        self.size = 17 + 4 * version
        self.dark = [[False] * self.size for _ in range(self.size)]
        self.blocked = [[False] * self.size for _ in range(self.size)]

    def block(self, x: int, y: int, width: int, height: int) -> None:
        for row in range(max(y, 0), min(y + height, self.size)):
            for col in range(max(x, 0), min(x + width, self.size)):
                self.blocked[row][col] = True

    def any_blocked(self, x: int, y: int, width: int, height: int) -> bool:
        return any(
            self.blocked[row][col]
            for row in range(max(y, 0), min(y + height, self.size))
            for col in range(max(x, 0), min(x + width, self.size))
        )


def _place_finders(m: _Matrix) -> None:
    for x0, y0 in ((0, 0), (m.size - 7, 0), (0, m.size - 7)):
        for j in range(7):
            for k in range(7):
                ring = j in (1, 5) and 0 < k < 6
                column = k in (1, 5) and 0 < j < 6
                if not ring and not column:
                    m.dark[k + y0][j + x0] = True
        m.block(x0, y0, 7, 7)
    s = m.size
    for rect in ((7, 0, 1, 8), (0, 7, 7, 1), (0, s - 8, 8, 1)):
        m.block(*rect)
    for rect in ((7, s - 7, 1, 7), (s - 8, 0, 1, 8), (s - 7, 7, 7, 1)):
        m.block(*rect)


def _place_alignments(m: _Matrix, version: int) -> None:
    centres = _ALIGNMENT_CENTRES[version - 1]
    for cx in centres:
        for cy in centres:
            x, y = cx - 2, cy - 2
            if m.any_blocked(x, y, 5, 5):
                continue
            for i in range(5):
                for j in range(5):
                    if j in (0, 4) or i in (0, 4) or (i == 2 and j == 2):
                        m.dark[y + j][x + i] = True
            m.block(x, y, 5, 5)


def _place_timing_and_reserved(m: _Matrix, version: int) -> None:
    s = m.size
    for i in range(8, s - 8):
        if i % 2 == 0:
            m.dark[6][i] = True
            m.dark[i][6] = True
    m.block(6, 8, 1, s - 16)
    m.block(8, 6, s - 16, 1)
    m.dark[4 * version + 9][8] = True
    m.block(8, 4 * version + 9, 1, 1)
    for rect in ((8, 0, 1, 6), (8, 7, 1, 1), (0, 8, 6, 1)):
        m.block(*rect)
    for rect in ((7, 8, 2, 1), (s - 8, 8, 8, 1), (8, s - 7, 1, 7)):
        m.block(*rect)
    if version >= 7:
        m.block(s - 11, 0, 3, 6)
        m.block(0, s - 11, 6, 3)


def _place_data(m: _Matrix, words: list[int], remainder: int) -> None:
    bits = [b == "1" for w in words for b in format(w, "08b")] + [False] * remainder
    queue = iter(bits)
    pending = len(bits)
    upward = True
    col = m.size - 1
    while col >= 0:
        if col == 6:
            col = 5
        rows = range(m.size - 1, -1, -1) if upward else range(m.size)
        for row in rows:
            for c in (col, col - 1):
                if pending and c >= 0 and not m.blocked[row][c]:
                    m.dark[row][c] = next(queue)
                    pending -= 1
        upward = not upward
        col -= 2


def _format_bits(mask: int) -> str:
    data = _LEVEL_M_BITS + _bits(mask, 3)
    value = int(data, 2) << 10
    for shift in range(4, -1, -1):
        if value & (1 << (shift + 10)):
            value ^= 0b10100110111 << shift
    word = (int(data, 2) << 10 | value) ^ 0b101010000010010
    return _bits(word, 15)


def _version_bits(version: int) -> str:
    value = version << 12
    for shift in range(5, -1, -1):
        if value & (1 << (shift + 12)):
            value ^= 0b1111100100101 << shift
    return _bits(version << 12 | value, 18)


def _place_format(dark: list[list[bool]], mask: int) -> None:
    s = len(dark)
    bits = _format_bits(mask)[::-1]
    first = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8)]
    first += [(7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
    second = [(s - 1 - i, 8) for i in range(8)] + [(8, s - 7 + i) for i in range(7)]
    for i in range(15):
        bit = bits[i] == "1"
        (x1, y1), (x2, y2) = first[i], second[i]
        dark[y1][x1] = bit
        dark[y2][x2] = bit


def _place_version(dark: list[list[bool]], version: int) -> None:
    s = len(dark)
    bits = _version_bits(version)[::-1]
    for i in range(6):
        for j in range(3):
            bit = bits[i * 3 + j] == "1"
            dark[j + s - 11][i] = bit
            dark[i][j + s - 11] = bit


def _masked(m: _Matrix, mask: int) -> list[list[bool]]:
    pattern = _MASKS[mask]
    dark = [row[:] for row in m.dark]
    for y in range(m.size):
        for x in range(m.size):
            if not m.blocked[y][x] and pattern(x, y):
                dark[y][x] = not dark[y][x]
    return dark


def _run_penalty(line: list[bool]) -> int:
    score = run = 0
    previous = line[0]
    for module in line:
        run = run + 1 if module == previous else 1
        if run == 5:
            score += 3
        elif run > 5:
            score += 1
        previous = module
    return score


_FINDER_LIKE = (
    (True, False, True, True, True, False, True, False, False, False, False),
    (False, False, False, False, True, False, True, True, True, False, True),
)


def _score(dark: list[list[bool]]) -> int:
    """QRCoder's penalty (`ModulePlacer.MaskPattern.Score`)."""

    size = len(dark)
    columns = [list(col) for col in zip(*dark)]
    score = sum(
        _run_penalty(row) + _run_penalty(col) for row, col in zip(dark, columns)
    )
    for y in range(size - 1):
        for x in range(size - 1):
            if dark[y][x] == dark[y][x + 1] == dark[y + 1][x] == dark[y + 1][x + 1]:
                score += 3
    for line in (*dark, *columns):
        for x in range(size - 10):
            if tuple(line[x : x + 11]) in _FINDER_LIKE:
                score += 40
    percent = sum(map(sum, dark)) / (size * size) * 100.0
    previous = int(percent / 5.0 // 1) * 5
    return score + min(abs(previous - 50) // 5, abs(previous - 45) // 5) * 10


def qr_code_modules(text: str) -> list[list[bool]]:
    """
    Return the QR code of `text` as Altium makes it: rows from the top, True
    for a dark module, without the quiet zone.

        Raises QrCodeTooLongError when the text does not fit version 40 at
        level M; Altium's editor refuses such text.
    """

    version, words = _codewords(text)
    m = _Matrix(version)
    _place_finders(m)
    _place_alignments(m, version)
    _place_timing_and_reserved(m, version)
    _place_data(m, words, _REMAINDER_BITS[version - 1])
    best: tuple[int, int] | None = None
    for mask in range(8):
        trial = _masked(m, mask)
        _place_format(trial, mask)
        if version >= 7:
            _place_version(trial, version)
        score = _score(trial)
        if best is None or score < best[0]:
            best = (score, mask)
    assert best is not None
    dark = _masked(m, best[1])
    _place_format(dark, best[1])
    if version >= 7:
        _place_version(dark, version)
    return dark
