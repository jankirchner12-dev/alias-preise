#!/usr/bin/env python3
"""Make a small JPEG thumbnail with the standard library only."""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

MAX_WIDTH = 240


def _png_rgb(data: bytes) -> tuple[int, int, list[bytes]]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Kein PNG")
    pos = 8
    width = height = bpp = 0
    idat = []
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
            if depth != 8 or color not in (2, 6) or interlace:
                raise ValueError("PNG")
            bpp = 4 if color == 6 else 3
        elif kind == b"IDAT":
            idat.append(chunk)
        elif kind == b"IEND":
            break
    raw = zlib.decompress(b"".join(idat))
    stride = width * bpp
    prev = bytearray(stride)
    rows = []
    offset = 0
    for _ in range(height):
        ft = raw[offset]
        line = bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        if ft == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif ft == 2:
            line = bytearray((a + b) & 255 for a, b in zip(line, prev))
        elif ft == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 255
        prev = line
        if bpp == 4:
            rgb = bytearray(width * 3)
            for x in range(width):
                rgb[x * 3:x * 3 + 3] = line[x * 4:x * 4 + 3]
            rows.append(bytes(rgb))
        else:
            rows.append(bytes(line))
    return width, height, rows


def _resize(width: int, height: int, rows: list[bytes], max_width: int) -> tuple[int, int, list[bytes]]:
    if width <= max_width:
        return width, height, rows
    new_w = max_width
    new_h = max(1, round(height * new_w / width))
    out = []
    for y in range(new_h):
        src_y = min(height - 1, int(y * height / new_h))
        src = rows[src_y]
        line = bytearray(new_w * 3)
        for x in range(new_w):
            src_x = min(width - 1, int(x * width / new_w))
            line[x * 3:x * 3 + 3] = src[src_x * 3:src_x * 3 + 3]
        out.append(bytes(line))
    return new_w, new_h, out


# Baseline JPEG, quality-like tables scaled lightly.
_QY = [
    16, 11, 10, 16, 24, 40, 51, 61,
    12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77,
    24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101,
    72, 92, 95, 98, 112, 100, 103, 99,
]
_ZZ = [
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5,
    12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
    58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63,
]


def _dct(block: list[float]) -> list[float]:
    out = [0.0] * 64
    for v in range(8):
        for u in range(8):
            s = 0.0
            for y in range(8):
                for x in range(8):
                    s += block[y * 8 + x] * _COS[u][x] * _COS[v][y]
            cu = 0.70710678118 if u == 0 else 1.0
            cv = 0.70710678118 if v == 0 else 1.0
            out[v * 8 + u] = 0.25 * cu * cv * s
    return out


def _build_cos():
    import math
    table = []
    for u in range(8):
        row = []
        for x in range(8):
            row.append(math.cos((2 * x + 1) * u * math.pi / 16))
        table.append(row)
    return table


_COS = _build_cos()

_DC_BITS = [0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0]
_DC_VAL = list(range(12))
_AC_BITS = [0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7D]
_AC_VAL = [
    0x01, 0x02, 0x03, 0x00, 0x04, 0x11, 0x05, 0x12, 0x21, 0x31, 0x41, 0x06, 0x13, 0x51, 0x61, 0x07,
    0x22, 0x71, 0x14, 0x32, 0x81, 0x91, 0xA1, 0x08, 0x23, 0x42, 0xB1, 0xC1, 0x15, 0x52, 0xD1, 0xF0,
    0x24, 0x33, 0x62, 0x72, 0x82, 0x09, 0x0A, 0x16, 0x17, 0x18, 0x19, 0x1A, 0x25, 0x26, 0x27, 0x28,
    0x29, 0x2A, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3A, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49,
    0x4A, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5A, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69,
    0x6A, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7A, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89,
    0x8A, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9A, 0xA2, 0xA3, 0xA4, 0xA5, 0xA6, 0xA7,
    0xA8, 0xA9, 0xAA, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6, 0xB7, 0xB8, 0xB9, 0xBA, 0xC2, 0xC3, 0xC4, 0xC5,
    0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA, 0xE1, 0xE2,
    0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8,
    0xF9, 0xFA,
]


def _huff(bits, vals):
    table = {}
    code = 0
    k = 0
    for length in range(1, 17):
        for _ in range(bits[length - 1]):
            table[vals[k]] = (code, length)
            code += 1
            k += 1
        code <<= 1
    return table


_DC = _huff(_DC_BITS, _DC_VAL)
_AC = _huff(_AC_BITS, _AC_VAL)


class _Bits:
    def __init__(self):
        self.buf = bytearray()
        self.acc = 0
        self.n = 0

    def write(self, code: int, length: int) -> None:
        self.acc = (self.acc << length) | code
        self.n += length
        while self.n >= 8:
            self.n -= 8
            byte = (self.acc >> self.n) & 255
            self.buf.append(byte)
            if byte == 255:
                self.buf.append(0)

    def finish(self) -> bytes:
        if self.n:
            self.write((1 << (8 - self.n)) - 1, 8 - self.n)
        return bytes(self.buf)


def _bits_needed(value: int) -> int:
    v = abs(value)
    n = 0
    while v:
        n += 1
        v >>= 1
    return n


def encode_jpeg(width: int, height: int, rows: list[bytes]) -> bytes:
    def marker(code: int, payload: bytes) -> bytes:
        return b"\xff" + bytes([code]) + struct.pack(">H", len(payload) + 2) + payload

    out = bytearray(b"\xff\xd8")
    out += marker(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
    out += marker(0xDB, b"\x00" + bytes(_QY))
    sof = struct.pack(">BHHB", 8, height, width, 1) + b"\x01\x11\x00"
    out += marker(0xC0, sof)
    out += marker(0xC4, b"\x00" + bytes(_DC_BITS) + bytes(_DC_VAL))
    out += marker(0xC4, b"\x10" + bytes(_AC_BITS) + bytes(_AC_VAL))
    out += marker(0xDA, b"\x01\x01\x00\x00\x3f\x00")

    bits = _Bits()
    prev_dc = 0
    for by in range(0, height, 8):
        for bx in range(0, width, 8):
            block = []
            for y in range(8):
                yy = min(height - 1, by + y)
                row = rows[yy]
                for x in range(8):
                    xx = min(width - 1, bx + x)
                    r, g, b = row[xx * 3:xx * 3 + 3]
                    block.append(0.299 * r + 0.587 * g + 0.114 * b - 128)
            coeff = _dct(block)
            quant = [int(round(coeff[i] / _QY[i])) for i in range(64)]
            dc = quant[0] - prev_dc
            prev_dc = quant[0]
            n = _bits_needed(dc)
            code, length = _DC[n]
            bits.write(code, length)
            if n:
                bits.write(dc if dc > 0 else dc + (1 << n) - 1, n)
            run = 0
            for i in range(1, 64):
                value = quant[_ZZ[i]]
                if value == 0:
                    run += 1
                    continue
                while run > 15:
                    code, length = _AC[0xF0]
                    bits.write(code, length)
                    run -= 16
                n = _bits_needed(value)
                code, length = _AC[(run << 4) | n]
                bits.write(code, length)
                bits.write(value if value > 0 else value + (1 << n) - 1, n)
                run = 0
            if run:
                code, length = _AC[0x00]
                bits.write(code, length)
    out += bits.finish()
    out += b"\xff\xd9"
    return bytes(out)


def png_to_thumb_jpeg(png: bytes, max_width: int = MAX_WIDTH) -> bytes:
    width, height, rows = _png_rgb(png)
    width, height, rows = _resize(width, height, rows, max_width)
    return encode_jpeg(width, height, rows)


def write_thumb(src_png: Path, dest_jpg: Path) -> Path:
    dest_jpg.write_bytes(png_to_thumb_jpeg(src_png.read_bytes()))
    return dest_jpg
