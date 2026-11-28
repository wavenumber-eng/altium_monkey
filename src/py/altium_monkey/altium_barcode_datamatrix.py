"""
Data Matrix (ECC 200) modules for PCB barcode text, as Altium makes them.

Altium encodes a Data Matrix barcode text with the barcode library it
bundles, read row by row from the top (the Texts6 record notes, "2D
Barcodes: QR Code And Data Matrix"). The encoder uses ASCII encodation only
(digit pairs and upper shift) and the first symbol size of its list that
holds the codewords, so a square symbol.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class _Size:
    rows: int
    columns: int
    regions_across: int
    regions_down: int
    ecc_count: int
    blocks: int

    @property
    def region_rows(self) -> int:
        return (self.rows - self.regions_down * 2) // self.regions_down

    @property
    def region_columns(self) -> int:
        return (self.columns - self.regions_across * 2) // self.regions_across

    @property
    def matrix_rows(self) -> int:
        return self.region_rows * self.regions_down

    @property
    def matrix_columns(self) -> int:
        return self.region_columns * self.regions_across

    @property
    def data_codewords(self) -> int:
        return self.matrix_columns * self.matrix_rows // 8 - self.ecc_count

    def block_data_codewords(self, index: int) -> int:
        if self.rows == 144 and self.columns == 144:
            return 156 if index < 8 else 155
        return self.data_codewords // self.blocks


# The encoder's symbol sizes, in its order: squares, then rectangles.
_SIZES: tuple[_Size, ...] = tuple(
    _Size(*row)
    for row in (
        (10, 10, 1, 1, 5, 1),
        (12, 12, 1, 1, 7, 1),
        (14, 14, 1, 1, 10, 1),
        (16, 16, 1, 1, 12, 1),
        (18, 18, 1, 1, 14, 1),
        (20, 20, 1, 1, 18, 1),
        (22, 22, 1, 1, 20, 1),
        (24, 24, 1, 1, 24, 1),
        (26, 26, 1, 1, 28, 1),
        (32, 32, 2, 2, 36, 1),
        (36, 36, 2, 2, 42, 1),
        (40, 40, 2, 2, 48, 1),
        (44, 44, 2, 2, 56, 1),
        (48, 48, 2, 2, 68, 1),
        (52, 52, 2, 2, 84, 2),
        (64, 64, 4, 4, 112, 2),
        (72, 72, 4, 4, 144, 4),
        (80, 80, 4, 4, 192, 4),
        (88, 88, 4, 4, 224, 4),
        (96, 96, 4, 4, 272, 4),
        (104, 104, 4, 4, 336, 6),
        (120, 120, 6, 6, 408, 6),
        (132, 132, 6, 6, 496, 8),
        (144, 144, 6, 6, 620, 10),
        (8, 18, 1, 1, 7, 1),
        (8, 32, 2, 1, 11, 1),
        (12, 26, 1, 1, 14, 1),
        (12, 36, 2, 1, 18, 1),
        (16, 36, 2, 1, 24, 1),
        (16, 48, 2, 1, 28, 1),
    )
)


class DataMatrixTooLongError(ValueError):
    """The text does not fit the largest Data Matrix symbol."""


def _gf_tables() -> tuple[list[int], list[int]]:
    exp = [0] * 256
    log = [0] * 256
    value = 1
    for power in range(256):
        exp[power] = value
        value *= 2
        if value >= 256:
            value = (value ^ 301) & 255
    for power in range(256):
        log[exp[power]] = power
    return exp, log


_EXP, _LOG = _gf_tables()


def _gf_multiply(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _EXP[(_LOG[a] + _LOG[b]) % 255]


def _generator(degree: int) -> list[int]:
    """Product of (x + 2^i) for i = 1..degree, highest power first."""

    poly = [1]
    for power in range(1, degree + 1):
        root = _EXP[power]
        out = [0] * (len(poly) + 1)
        for i, coefficient in enumerate(poly):
            out[i] ^= coefficient
            out[i + 1] ^= _gf_multiply(coefficient, root)
        poly = out
    return poly


def _reed_solomon(data: list[int], ecc_count: int) -> list[int]:
    generator = _generator(ecc_count)
    remainder = list(data) + [0] * ecc_count
    for i in range(len(data)):
        factor = remainder[i]
        if factor:
            for j, coefficient in enumerate(generator):
                remainder[i + j] ^= _gf_multiply(coefficient, factor)
    return remainder[len(data) :]


def _ascii_codewords(text: str) -> list[int]:
    """The encoder's ASCII encodation over UTF-16 code units."""

    units = text.encode("utf-16-le", "surrogatepass")
    chars = [
        int.from_bytes(units[i : i + 2], "little") for i in range(0, len(units), 2)
    ]
    out: list[int] = []
    index = 0
    while index < len(chars):
        char = chars[index]
        index += 1
        is_digit = 0x30 <= char <= 0x39
        if is_digit and index < len(chars) and 0x30 <= chars[index] <= 0x39:
            out.append((char - 0x30) * 10 + chars[index] - 0x30 + 130)
            index += 1
        elif char > 0x7F:
            out.extend((235, (char - 127) & 0xFF))
        else:
            out.append(char + 1)
    return out


def _padded(codewords: list[int], count: int) -> list[int]:
    out = list(codewords)
    if len(out) < count:
        out.append(129)
    while len(out) < count:
        value = 129 + 149 * (len(out) + 1) % 253 + 1
        out.append(value - 254 if value > 254 else value)
    return out


def _with_ecc(data: list[int], size: _Size) -> list[int]:
    out = data + [0] * size.ecc_count
    per_block = size.ecc_count // size.blocks
    for block in range(size.blocks):
        words = data[block :: size.blocks][: size.block_data_codewords(block)]
        ecc = _reed_solomon(words, per_block)
        for i, word in enumerate(ecc):
            out[len(data) + block + i * size.blocks] = word
    return out


class _Layout:
    """The encoder's ECC 200 codeword placement."""

    def __init__(self, size: _Size) -> None:
        self.size = size
        self.rows = size.matrix_rows
        self.columns = size.matrix_columns
        # Flat like the encoder's bit list, whose words round the length up
        # to 32.
        length = -(-self.rows * self.columns // 32) * 32
        self.bits = [False] * length
        self.occupy = [False] * length

    def occupied(self, row: int, col: int) -> bool:
        return self.occupy[col + row * self.columns]

    def set(self, row: int, col: int, value: int, bit: int) -> None:
        if row < 0:
            row += self.rows
            col += 4 - (self.rows + 4) % 8
        if col < 0:
            col += self.columns
            row += 4 - (self.columns + 4) % 8
        self.occupy[col + row * self.columns] = True
        self.bits[col + row * self.columns] = (value >> (7 - bit)) & 1 == 1

    def utah(self, row: int, col: int, value: int) -> None:
        cells = (
            (row - 2, col - 2),
            (row - 2, col - 1),
            (row - 1, col - 2),
            (row - 1, col - 1),
            (row - 1, col),
            (row, col - 2),
            (row, col - 1),
            (row, col),
        )
        for bit, (r, c) in enumerate(cells):
            self.set(r, c, value, bit)

    def corner(self, cells: tuple[tuple[int, int], ...], value: int) -> None:
        for bit, (r, c) in enumerate(cells):
            self.set(r, c, value, bit)

    def corners(self, row: int, col: int) -> list[tuple[tuple[int, int], ...]]:
        rows, cols = self.rows, self.columns
        found = []
        if row == rows and col == 0:
            found.append(
                ((rows - 1, 0), (rows - 1, 1), (rows - 1, 2), (0, cols - 2))
                + ((0, cols - 1), (1, cols - 1), (2, cols - 1), (3, cols - 1))
            )
        if row == rows - 2 and col == 0 and cols % 4 != 0:
            found.append(
                ((rows - 3, 0), (rows - 2, 0), (rows - 1, 0), (0, cols - 4))
                + ((0, cols - 3), (0, cols - 2), (0, cols - 1), (1, cols - 1))
            )
        if row == rows - 2 and col == 0 and cols % 8 == 4:
            found.append(
                ((rows - 3, 0), (rows - 2, 0), (rows - 1, 0), (0, cols - 2))
                + ((0, cols - 1), (1, cols - 1), (2, cols - 1), (3, cols - 1))
            )
        if row == rows + 4 and col == 2 and cols % 8 == 0:
            found.append(
                ((rows - 1, 0), (rows - 1, cols - 1), (0, cols - 3), (0, cols - 2))
                + ((0, cols - 1), (1, cols - 3), (1, cols - 2), (1, cols - 1))
            )
        return found

    def place(self, data: list[int]) -> None:
        index = 0
        row, col = 4, 0
        while row < self.rows or col < self.columns:
            for cells in self.corners(row, col):
                self.corner(cells, data[index])
                index += 1
            while True:
                if row < self.rows and col >= 0 and not self.occupied(row, col):
                    self.utah(row, col, data[index])
                    index += 1
                row -= 2
                col += 2
                if not (row >= 0 and col < self.columns):
                    break
            row += 1
            col += 3
            while True:
                if row >= 0 and col < self.columns and not self.occupied(row, col):
                    self.utah(row, col, data[index])
                    index += 1
                row += 2
                col -= 2
                if not (row < self.rows and col >= 0):
                    break
            row += 3
            col += 1
        if not self.occupied(self.rows - 1, self.columns - 1):
            self.set(self.rows - 1, self.columns - 1, 255, 0)
            self.set(self.rows - 2, self.columns - 2, 255, 0)

    def symbol(self) -> list[list[bool]]:
        size = self.size
        rows, cols = size.rows, size.columns
        dark = [[False] * cols for _ in range(rows)]
        step_r, step_c = size.region_rows + 2, size.region_columns + 2
        for r in range(0, rows, step_r):
            for c in range(0, cols, 2):
                dark[r][c] = True
        for r in range(size.region_rows + 1, rows, step_r):
            for c in range(cols):
                dark[r][c] = True
        for c in range(size.region_columns + 1, cols, step_c):
            for r in range(1, rows, 2):
                dark[r][c] = True
        for c in range(0, cols, step_c):
            for r in range(rows):
                dark[r][c] = True
        for across in range(size.regions_across):
            for down in range(size.regions_down):
                for rc in range(size.region_columns):
                    for rr in range(size.region_rows):
                        row = size.region_rows * down + rr
                        bit = self.bits[
                            size.region_columns * across + rc + row * self.columns
                        ]
                        dark[step_r * down + rr + 1][step_c * across + rc + 1] = bit
        return dark


def data_matrix_modules(text: str) -> list[list[bool]]:
    """
    Return the Data Matrix of `text` as Altium makes it: rows from the top,
    True for a dark module, without the quiet zone.

        Raises DataMatrixTooLongError when the text does not fit the largest
        symbol; Altium's editor refuses such text.
    """

    codewords = _ascii_codewords(text)
    size = next((s for s in _SIZES if s.data_codewords >= len(codewords)), None)
    if size is None:
        raise DataMatrixTooLongError(
            f"{len(codewords)} codewords do not fit a Data Matrix symbol"
        )
    data = _with_ecc(_padded(codewords, size.data_codewords), size)
    layout = _Layout(size)
    layout.place(data)
    return layout.symbol()
