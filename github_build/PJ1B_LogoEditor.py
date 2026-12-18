# -*- coding: utf-8 -*-
"""
PJ-1B 페인트 마킹기 로고 파일(.dat) 편집기

파일 구조(분석 결과)
  - 전체 = 302바이트 레코드 100개 = 외자(로고) No.0~99 (No.0의 이름이 파일 제목 역할)
  - 로고 레코드: [0:2] 사용표시(1) / [2:4] 슬롯번호 / [4:44] 이름(CP949, 40바이트)
                 [44:46] 열 수(폭) / [46:] 열 단위 비트맵 (열마다 16비트)
                 ※ 16비트 중 위쪽 8행과 아래쪽 8행이 바뀐 순서로 저장됨
                   (화면 1~8행 = 비트 7~0, 9~16행 = 비트 15~8). 파일 자체는 변환하지 않음.
  - 높이는 16도트 고정, 최대 128열

사용법: python PJ1B_LogoEditor.py [파일.dat]
"""
import json
import os
import queue
import re
import shutil
import struct
import sys
import threading
import time

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog
except ImportError:  # GUI 없이 핵심 기능만 쓸 때(테스트 등)
    tk = None

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

try:
    import serial
    import serial.tools.list_ports
    HAS_SERIAL = True
except ImportError:
    HAS_SERIAL = False

REC_SIZE = 302
NAME_OFF, NAME_LEN = 4, 40
W_OFF = 44
BMP_OFF = 46
MAX_COLS = (REC_SIZE - BMP_OFF) // 2  # 128
ROWS = 16
EMPTY_LABEL = "·· 빈 슬롯 ··"


def bit_of_row(y):
    """화면 행 y(0=맨 윗줄) -> 16비트 열 값에서의 비트 번호.
    파일에는 위쪽 8행과 아래쪽 8행이 서로 바뀐 순서로 저장되어 있으므로
    화면의 1~8행은 비트 7~0, 9~16행은 비트 15~8에 대응한다."""
    return (7 - y) & 15


def col_to_bits(c):
    return [(c >> bit_of_row(y)) & 1 for y in range(ROWS)]


def bits_to_col(bits):
    c = 0
    for y, v in enumerate(bits):
        if v:
            c |= 1 << bit_of_row(y)
    return c


# ----------------------------------------------------------------------------
# 핵심 데이터 구조
# ----------------------------------------------------------------------------
class Logo:
    """로고 1개 = 302바이트 레코드."""

    def __init__(self, raw=None, slot=0):
        if raw is None:
            self.raw = bytearray(REC_SIZE)
            struct.pack_into("<HH", self.raw, 0, 1, slot)
        else:
            if len(raw) != REC_SIZE:
                raise ValueError("레코드 크기가 302바이트가 아닙니다.")
            self.raw = bytearray(raw)

    @property
    def slot(self):
        return struct.unpack_from("<H", self.raw, 2)[0]

    @slot.setter
    def slot(self, v):
        struct.pack_into("<H", self.raw, 2, v)

    @property
    def name(self):
        b = bytes(self.raw[NAME_OFF:NAME_OFF + NAME_LEN]).split(b"\0")[0]
        return b.decode("cp949", "replace")

    def set_name(self, text):
        b = text.encode("cp949")  # 변환 불가 문자는 UnicodeEncodeError
        if len(b) > NAME_LEN - 1:
            raise ValueError("이름이 너무 깁니다. (한글 1자=2바이트, 최대 39바이트)")
        self.raw[NAME_OFF:NAME_OFF + NAME_LEN] = b.ljust(NAME_LEN, b"\0")

    @property
    def width(self):
        return min(struct.unpack_from("<H", self.raw, W_OFF)[0], MAX_COLS)

    def cols(self):
        return [struct.unpack_from("<H", self.raw, BMP_OFF + 2 * i)[0] for i in range(self.width)]

    def set_cols(self, cols):
        cols = [c & 0xFFFF for c in cols[:MAX_COLS]]
        struct.pack_into("<H", self.raw, W_OFF, len(cols))
        data = b"".join(struct.pack("<H", c) for c in cols)
        self.raw[BMP_OFF:] = data.ljust(REC_SIZE - BMP_OFF, b"\0")

    def get(self, x, y):
        return (struct.unpack_from("<H", self.raw, BMP_OFF + 2 * x)[0] >> bit_of_row(y)) & 1

    def set(self, x, y, v):
        off = BMP_OFF + 2 * x
        c = struct.unpack_from("<H", self.raw, off)[0]
        bit = 1 << bit_of_row(y)
        c = (c | bit) if v else (c & ~bit)
        struct.pack_into("<H", self.raw, off, c)

    def is_blank(self):
        return self.width == 0

    def rows(self):
        """16행 x 폭 열의 0/1 리스트(이미지 출력용)."""
        cols = self.cols()
        return [[(c >> bit_of_row(y)) & 1 for c in cols] for y in range(ROWS)]

    def clear_all(self):
        self.set_name("")
        self.set_cols([])

    def copy(self):
        return Logo(bytes(self.raw))


class DatFile:
    """외자(로고) 등록 파일: 레코드 100개 = No.0~99."""

    def __init__(self, nlogos=100):
        self.logos = [Logo(slot=i) for i in range(nlogos)]

    @property
    def header(self):          # No.0 레코드(파일 제목/코멘트)
        return self.logos[0].raw

    @property
    def title(self):
        return self.logos[0].name

    def set_title(self, text):
        self.logos[0].set_name(text)

    @classmethod
    def from_bytes(cls, data):
        if len(data) % REC_SIZE != 0 or len(data) < 2 * REC_SIZE:
            raise ValueError("이 편집기가 아는 형식(302바이트 단위)이 아닙니다.")
        d = cls(0)
        d.logos = [Logo(data[i * REC_SIZE:(i + 1) * REC_SIZE]) for i in range(len(data) // REC_SIZE)]
        return d

    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            return cls.from_bytes(f.read())

    def to_bytes(self):
        for i, lg in enumerate(self.logos):
            lg.slot = i
            struct.pack_into("<H", lg.raw, 0, 1)
        return b"".join(bytes(lg.raw) for lg in self.logos)

    def save(self, path):
        with open(path, "wb") as f:
            f.write(self.to_bytes())


# ----------------------------------------------------------------------------
# 보조 함수
# ----------------------------------------------------------------------------
def parse_range(text, maximum):
    """'1-5, 8, 10-12' -> [1,2,3,4,5,8,10,11,12]"""
    result = []
    for part in re.split(r"[,\s]+", text.strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise ValueError("형식 오류: '%s'" % part)
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        if a > b:
            a, b = b, a
        for n in range(a, b + 1):
            if not 0 <= n < maximum:
                raise ValueError("번호는 0~%d 범위여야 합니다." % (maximum - 1))
            if n not in result:
                result.append(n)
    if not result:
        raise ValueError("번호가 비어 있습니다.")
    return result


def make_bmp(rows, scale=1):
    """0/1 행렬 -> 1비트 BMP 바이트(점=검정)."""
    h = len(rows) * scale
    w = len(rows[0]) * scale if rows else 0
    stride = ((w + 31) // 32) * 4
    pix = bytearray()
    for y in range(h - 1, -1, -1):
        src = rows[y // scale]
        line = bytearray(stride)
        for x in range(w):
            if src[x // scale]:
                line[x >> 3] |= 0x80 >> (x & 7)
        pix += line
    off = 14 + 40 + 8
    hdr = b"BM" + struct.pack("<IHHI", off + len(pix), 0, 0, off)
    dib = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 1, 0, len(pix), 2835, 2835, 2, 0)
    pal = bytes([255, 255, 255, 0, 0, 0, 0, 0])
    return hdr + dib + pal + bytes(pix)


def pil_to_cols(img, dark_is_dot=True):
    """PIL 이미지 -> 16도트 높이 열 리스트."""
    img = img.convert("L")
    new_w = max(1, round(img.width * ROWS / img.height))
    img = img.resize((new_w, ROWS), Image.LANCZOS)
    px = img.load()
    cols = []
    for x in range(new_w):
        c = 0
        for y in range(ROWS):
            dot = (px[x, y] < 128) if dark_is_dot else (px[x, y] >= 128)
            if dot:
                c |= 1 << bit_of_row(y)
        cols.append(c)
    return cols


def safe_filename(s):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", s).strip()
    return s or "noname"


# ----------------------------------------------------------------------------
# RS232 통신 (pyserial)
# ----------------------------------------------------------------------------
SETTINGS_PATH = os.path.join(os.path.expanduser("~"), ".pj1b_logo_editor.json")
DEFAULT_COMM = {
    "port": "", "baud": 9600, "bytesize": 8, "parity": "E", "stopbits": 1, "flow": "없음",
    "request": "",          # 수신 전에 컨트롤러로 보낼 명령(비우면 보내지 않음)
    "idle": 2.0,            # 마지막 데이터 이후 이 시간(초)이 지나면 수신 종료
    "total": 60.0,          # 전체 제한 시간(초)
    "skip_head": 0,         # 수신 데이터 앞에서 제외할 바이트 수(프로토콜 머리말 등)
    "skip_tail": 0,         # 수신 데이터 뒤에서 제외할 바이트 수(체크섬, ETX 등)
    "send_prefix": "",      # 송신 시 파일 앞에 붙일 데이터
    "send_suffix": "",      # 송신 시 파일 뒤에 붙일 데이터
    "char_delay_ms": 0,     # 송신 시 바이트 사이 간격(ms)
    "read_mode": "stream",  # stream = 요청 후 연속 수신 / block = 블록 단위 요청-응답
    "block_cmd": "",        # 블록 읽기 요청 양식. 예) hex: 02 52 {addr:04X} {len:04X} 03
    "read_total": 30200,    # 읽어 올 전체 바이트 수
    "read_block": 302,      # 요청 1회당 읽을 바이트 수
    "read_addr": 0,         # 시작 주소
    "read_step": 0,         # 요청마다 주소 증가량(0 = 블록 크기)
    "resp_head": 0,         # 각 응답 앞의 불필요한 바이트 수
    "resp_tail": 0,         # 각 응답 뒤의 불필요한 바이트 수
    "resp_timeout": 2.0,    # 응답 대기 시간(초)
    "read_retries": 2,      # 응답 실패 시 재시도 횟수
}


def load_settings():
    cfg = dict(DEFAULT_COMM)
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_settings(cfg):
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def parse_payload(text):
    """입력 문자열 -> 바이트.
    'hex: 02 52 03' 은 16진수, 그 외는 문자열(\\r \\n \\t \\xNN 사용 가능)로 해석한다."""
    if text is None:
        return b""
    if text.strip().lower().startswith("hex:"):
        h = re.sub(r"\s+", "", text.strip()[4:])
        return bytes.fromhex(h) if h else b""
    out = bytearray()
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            n = text[i + 1]
            simple = {"r": b"\r", "n": b"\n", "t": b"\t", "\\": b"\\"}
            if n in simple:
                out += simple[n]
                i += 2
                continue
            if n == "x" and i + 3 < len(text) + 0 and re.fullmatch(r"[0-9a-fA-F]{2}", text[i + 2:i + 4] or ""):
                out.append(int(text[i + 2:i + 4], 16))
                i += 4
                continue
        out += ch.encode("cp949")
        i += 1
    return bytes(out)


def open_port(cfg):
    if not HAS_SERIAL:
        raise RuntimeError("pyserial이 설치되어 있지 않습니다. (pip install pyserial)")
    flow = cfg.get("flow", "없음")
    return serial.Serial(
        port=cfg["port"], baudrate=int(cfg["baud"]), bytesize=int(cfg["bytesize"]),
        parity=cfg["parity"], stopbits=int(cfg["stopbits"]), timeout=0.1, write_timeout=5,
        rtscts=(flow == "RTS/CTS"), xonxoff=(flow == "XON/XOFF"))


def receive_stream(ser, idle, total, stop, on_progress, expected=None):
    """데이터를 받는다. 종료 조건: 첫 수신 이후 idle초 무수신 / total초 경과 /
    expected 바이트 도달 / stop 이벤트."""
    buf = bytearray()
    t0 = time.time()
    last = None
    while not stop.is_set():
        chunk = ser.read(ser.in_waiting or 1)
        now = time.time()
        if chunk:
            buf += chunk
            last = now
            on_progress(len(buf))
            if expected and len(buf) >= expected:
                break
        elif last is not None and now - last >= idle:
            break
        if now - t0 > total:
            break
    return bytes(buf)


def comm_receive_job(cfg, stop, report, opener=None):
    ser = (opener or open_port)(cfg)
    try:
        ser.reset_input_buffer()
        req = parse_payload(cfg.get("request", ""))
        if req:
            ser.write(req)
            ser.flush()
            report("요청 명령을 보냈습니다. 컨트롤러 응답을 기다리는 중...")
        else:
            report("컨트롤러가 보내는 데이터를 기다리는 중...")
        expected = REC_SIZE * 100 + int(cfg.get("skip_head", 0)) + int(cfg.get("skip_tail", 0))
        return receive_stream(ser, float(cfg["idle"]), float(cfg["total"]), stop,
                              lambda n: report("수신 중... %d 바이트" % n), expected)
    finally:
        ser.close()


def build_request(template, **kw):
    """'hex: 02 52 {addr:04X} {len:04X} 03' 같은 요청 양식에 값을 채워 바이트로 만든다.
    사용 가능한 값: {n}=블록 번호(0부터), {addr}=시작 주소, {len}=이번 요청 길이"""
    try:
        text = template.format(**kw)
    except (KeyError, IndexError, ValueError) as ex:
        raise ValueError("요청 양식 오류: %s" % ex)
    return parse_payload(text)


def read_exact(ser, need, timeout, stop):
    buf = bytearray()
    t0 = time.time()
    while len(buf) < need and time.time() - t0 < timeout and not stop.is_set():
        c = ser.read(min(ser.in_waiting or 1, need - len(buf)))
        if c:
            buf += c
    return bytes(buf)


def comm_block_read_job(cfg, stop, report, opener=None):
    """블록(또는 레코드) 단위로 요청-응답을 반복하며 로고 파일 전체를 읽어 온다."""
    tmpl = cfg.get("block_cmd", "")
    if not tmpl.strip():
        raise ValueError("블록 읽기 요청 양식이 비어 있습니다. [통신 설정]에서 입력하세요.")
    total = int(cfg.get("read_total", REC_SIZE * 100))
    block = max(1, int(cfg.get("read_block", REC_SIZE)))
    head, tail = int(cfg.get("resp_head", 0)), int(cfg.get("resp_tail", 0))
    start, step = int(cfg.get("read_addr", 0)), int(cfg.get("read_step", 0)) or block
    timeout, retries = float(cfg.get("resp_timeout", 2.0)), int(cfg.get("read_retries", 2))
    ser = (opener or open_port)(cfg)
    out = bytearray()
    try:
        n = 0
        while len(out) < total and not stop.is_set():
            ln = min(block, total - len(out))
            req = build_request(tmpl, n=n, addr=start + n * step, len=ln)
            need = head + ln + tail
            resp = b""
            for _attempt in range(retries + 1):
                ser.reset_input_buffer()
                ser.write(req)
                ser.flush()
                resp = read_exact(ser, need, timeout, stop)
                if len(resp) == need or stop.is_set():
                    break
            if len(resp) != need and not stop.is_set():
                raise RuntimeError("블록 %d 응답이 부족합니다 (%d/%d바이트). 요청 양식·응답 머리/꼬리 길이를 확인하세요."
                                   % (n, len(resp), need))
            out += resp[head:head + ln]
            n += 1
            report("읽는 중... %d / %d 바이트" % (len(out), total))
    finally:
        ser.close()
    return bytes(out)


def comm_read_logo_job(cfg, stop, report, opener=None):
    if cfg.get("read_mode") == "block":
        return comm_block_read_job(cfg, stop, report, opener)
    return comm_receive_job(cfg, stop, report, opener)


def probe_serial_params(cfg, stop, report, wait=0.6, opener=None):
    """통신 속도/패리티 조합을 차례로 시험해 응답이 오는 조합을 찾는다.
    (요청 명령이 비어 있으면 컨트롤러가 먼저 보내는 데이터만 확인한다.)"""
    req = parse_payload(cfg.get("request", "")) or PJ1_STATUS_FRAME
    for baud in (9600, 19200, 38400, 57600, 115200, 4800, 2400, 1200):
        for bs, par, sb in ((8, "N", 1), (8, "E", 1), (7, "E", 1), (8, "O", 1), (8, "N", 2)):
            if stop.is_set():
                return None
            report("시험 중: %d bps, %d%s%d" % (baud, bs, par, sb))
            ser = (opener or open_port)(dict(cfg, baud=baud, bytesize=bs, parity=par, stopbits=sb))
            try:
                ser.reset_input_buffer()
                if req:
                    ser.write(req)
                    ser.flush()
                data = bytearray()
                t0 = time.time()
                while time.time() - t0 < wait and not stop.is_set():
                    c = ser.read(ser.in_waiting or 1)
                    if c:
                        data += c
                if data:
                    return baud, bs, par, sb, bytes(data)
            finally:
                ser.close()
    return None


# ----------------------------------------------------------------------------
# PJ-1 컨트롤러 프로토콜 (원본 PJ1Term.exe 분석 결과)
#   전문 = STX(02) + 명령 + 데이터 + ETX(03) + BCC   (BCC = 명령~ETX 의 XOR)
#   '5' 외자(로고) 등록 : 데이터 = No.(10진 2자리) + 가로 열 수(16진 2자리) + 비트맵(열 수 x 2바이트)
#                         → ACK 를 받으면 확정 전문(02 35 03 36)을 한 번 더 보내고 ACK 확인
#   '2' 인쇄 데이터 송신: 데이터 = 문자열(0x20~0x5F, 최대 512자). 예) @801 = 외자 No.1 인쇄
#   '4' 상태 요구       : 데이터 없음 → STX 4 + 상태 8문자 응답
#   응답 = ACK(06) / NAK(15)+오류코드 2자리 / STX 로 시작하는 전문
#   통신 조건(원본 기본값): 9600bps, 8비트, 짝수 패리티, 정지 1비트
# ----------------------------------------------------------------------------
STX, ETX, ACK, NAK = 0x02, 0x03, 0x06, 0x15
PJ1_TIMEOUT = 5.0
PJ1_NAK_TEXT = {
    "10": "시간 초과 오류", "12": "오버런 오류", "13": "프레이밍 오류", "14": "수직 패리티 오류",
    "15": "수평 패리티(BCC) 오류", "16": "수신 데이터 바이트 수 이상", "17": "데이터 범위 밖 문자 지정 오류",
    "20": "인쇄 중에 데이터/명령을 받았습니다", "21": "오프라인 상태에서 인쇄 데이터를 받았습니다",
    "23": "플래시 ROM 쓰기 오류", "30": "문자 크기 오류", "31": "반복 인쇄 설정 오류", "32": "넘버링 설정 오류",
    "33": "2행 인쇄 설정 오류", "34": "반전 문자 인쇄 설정 오류", "35": "롱 스페이스 설정 오류",
    "36": "시간 설정 오류", "37": "외자(로고) 지정 오류 — 등록되지 않은 번호일 수 있습니다", "38": "제어 문자 오류",
    "39": "전개 데이터 과대 오류", "40": "파라미터 1 수치 이상", "41": "파라미터 2 수치 이상",
    "42": "외자 데이터 구문 오류", "43": "시각 문자 이상", "44": "데이터 문자 범위 오류",
    "45": "옵션 헤드 설정 오류", "46": "시계 데이터 설정 이상", "47": "내부 파라미터 이상",
}


def pj1_frame(cmd, payload=b""):
    body = bytes([cmd if isinstance(cmd, int) else ord(cmd)]) + bytes(payload) + bytes([ETX])
    bcc = 0
    for b in body:
        bcc ^= b
    return bytes([STX]) + body + bytes([bcc])


PJ1_COMMIT_FRAME = pj1_frame("5")      # 02 35 03 36
PJ1_STATUS_FRAME = pj1_frame("4")      # 02 34 03 37


def pj1_extchar_frame(no, width, bitmap):
    if not 0 <= no <= 99:
        raise ValueError("외자 번호는 0~99 입니다.")
    if not 1 <= width <= MAX_COLS:
        raise ValueError("가로 열 수는 1~%d 입니다." % MAX_COLS)
    if len(bitmap) < width * 2:
        raise ValueError("비트맵 데이터가 부족합니다.")
    return pj1_frame("5", b"%02d" % no + b"%02X" % width + bytes(bitmap[:width * 2]))


def logo_items(dat, numbers):
    """등록할 (No., 열 수, 비트맵) 목록. 비어 있는 로고(열 수 0)는 건너뛴다."""
    items = []
    for n in numbers:
        lg = dat.logos[n]
        if lg.width > 0:
            items.append((n, lg.width, bytes(lg.raw[BMP_OFF:BMP_OFF + 2 * lg.width])))
    return items


def check_print_text(text):
    if not text:
        raise ValueError("인쇄 데이터가 비어 있습니다.")
    if len(text) > 512:
        raise ValueError("인쇄 데이터는 512자 이하여야 합니다.")
    for ch in text:
        if not 0x20 <= ord(ch) <= 0x5F:
            raise ValueError("인쇄 데이터에 사용할 수 없는 문자가 있습니다: '%s'\n(공백~'_' 범위의 대문자·숫자·기호만 가능, 소문자는 대문자로 바꾸세요)" % ch)


def pj1_print_frame(text):
    check_print_text(text)
    return pj1_frame("2", text.encode("ascii"))


def pj1_read_response(ser, timeout, stop=None):
    buf = bytearray()
    t0 = last = time.time()
    while time.time() - t0 < timeout and not (stop and stop.is_set()):
        c = ser.read(ser.in_waiting or 1)
        now = time.time()
        if c:
            buf += c
            last = now
        if buf:
            if buf[0] == ACK:
                return bytes(buf[:1])
            if buf[0] == NAK and (len(buf) >= 3 or now - last > 0.3):
                return bytes(buf[:3])
            if buf[0] == STX and ETX in buf[1:]:
                i = buf.index(ETX, 1)
                if len(buf) > i + 1:
                    return bytes(buf[:i + 2])
    return bytes(buf)


def pj1_parse_response(data, cmd):
    """-> ('ack', None) | ('nak', 코드문자열) | ('frame', 데이터) | ('timeout'|'format'|'bcc'|'id', None)"""
    if not data:
        return "timeout", None
    if data[0] == ACK:
        return "ack", None
    if data[0] == NAK:
        return "nak", data[1:3].decode("ascii", "ignore") if len(data) >= 3 else ""
    if data[0] == STX:
        if len(data) < 4 or data[-2] != ETX:
            return "format", None
        bcc = 0
        for b in data[1:-1]:
            bcc ^= b
        if bcc != data[-1]:
            return "bcc", None
        if data[1] != ord(cmd):
            return "id", None
        return "frame", data[2:-2]
    return "format", None


def pj1_error_text(kind, val):
    if kind == "timeout":
        return "응답이 없습니다(시간 초과). 케이블·COM 포트·통신 조건을 확인하세요."
    if kind == "nak":
        if not val:
            return "컨트롤러가 NAK 를 보냈습니다."
        return "컨트롤러가 거부했습니다 (NAK %s): %s" % (val, PJ1_NAK_TEXT.get(val, "알 수 없는 오류 코드"))
    return {"format": "응답 전문 형식 이상(STX/ETX)", "bcc": "응답 BCC 오류", "id": "응답 명령 코드가 맞지 않습니다"}.get(kind, kind)


def pj1_transact(ser, frame, cmd, timeout=PJ1_TIMEOUT, stop=None):
    ser.reset_input_buffer()
    ser.write(frame)
    ser.flush()
    return pj1_parse_response(pj1_read_response(ser, timeout, stop), cmd)


def pj1_register_job(cfg, stop, report, items, opener=None):
    """외자 등록: 각 로고마다 데이터 전문 → ACK → 확정 전문 → ACK."""
    ser = (opener or open_port)(cfg)
    done = []
    try:
        for k, (no, w, bm) in enumerate(items, 1):
            if stop.is_set():
                break
            report("외자 No.%d 송신 중... (%d/%d)" % (no, k, len(items)))
            kind, val = pj1_transact(ser, pj1_extchar_frame(no, w, bm), "5", stop=stop)
            if kind != "ack":
                raise RuntimeError("No.%d 등록 실패: %s" % (no, pj1_error_text(kind, val)))
            report("외자 No.%d 확정(저장) 중... (%d/%d)" % (no, k, len(items)))
            kind, val = pj1_transact(ser, PJ1_COMMIT_FRAME, "5", stop=stop)
            if kind != "ack":
                raise RuntimeError("No.%d 확정 실패: %s" % (no, pj1_error_text(kind, val)))
            done.append(no)
    finally:
        ser.close()
    return done


def pj1_print_job(cfg, stop, report, text, items=(), opener=None):
    """(선택) 외자 등록 후 인쇄 데이터 송신."""
    frame = pj1_print_frame(text)
    done = []
    if items:
        done = pj1_register_job(cfg, stop, report, items, opener)
        if stop.is_set():
            return done, False
    ser = (opener or open_port)(cfg)
    try:
        report("인쇄 데이터 송신 중...")
        kind, val = pj1_transact(ser, frame, "2", stop=stop)
        if kind != "ack":
            raise RuntimeError("인쇄 데이터 송신 실패: %s" % pj1_error_text(kind, val))
    finally:
        ser.close()
    return done, True


def pj1_status_job(cfg, stop, report, opener=None):
    ser = (opener or open_port)(cfg)
    try:
        report("상태 확인 중...")
        kind, val = pj1_transact(ser, PJ1_STATUS_FRAME, "4", stop=stop)
    finally:
        ser.close()
    if kind != "frame":
        raise RuntimeError("상태 확인 실패: %s" % pj1_error_text(kind, val))
    return val.decode("ascii", "replace")


def comm_send_job(cfg, stop, report, payload, opener=None):
    ser = (opener or open_port)(cfg)
    try:
        delay = float(cfg.get("char_delay_ms", 0)) / 1000.0
        chunk = 1 if delay > 0 else 256
        sent = 0
        for i in range(0, len(payload), chunk):
            if stop.is_set():
                break
            part = payload[i:i + chunk]
            ser.write(part)
            sent += len(part)
            if delay > 0:
                time.sleep(delay)
            if (i // chunk) % 8 == 0:
                report("송신 중... %d / %d 바이트" % (sent, len(payload)))
        ser.flush()
        return sent
    finally:
        ser.close()


def natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def scan_ports(check_open=False):
    """사용 가능한 시리얼 포트를 찾아 [(장치, 설명, 상태)] 로 돌려준다.
    pyserial 목록 + (윈도우) 레지스트리 SERIALCOMM 을 합쳐서 찾는다."""
    found = {}
    if HAS_SERIAL:
        try:
            for p in serial.tools.list_ports.comports():
                found[p.device] = p.description or ""
        except Exception:
            pass
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as k:
                i = 0
                while True:
                    try:
                        _name, val, _t = winreg.EnumValue(k, i)
                    except OSError:
                        break
                    found.setdefault(str(val), "")
                    i += 1
        except OSError:
            pass
    else:
        import glob
        for pat in ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/tty.usb*", "/dev/cu.usb*"):
            for dev in glob.glob(pat):
                found.setdefault(dev, "")
    result = []
    for dev in sorted(found, key=natural_key):
        status = ""
        if check_open and HAS_SERIAL:
            try:
                serial.Serial(dev).close()
            except Exception:
                status = "사용 중이거나 열 수 없음"
        result.append((dev, found[dev], status))
    return result


def probe_ports(cfg, ports, stop, report, wait=1.0, opener=None):
    """각 포트를 현재 설정으로 열어 요청 명령을 보내고 응답이 오는지 확인한다.
    [(포트, 상태문구, 받은데이터)] 를 돌려준다."""
    results = []
    req = parse_payload(cfg.get("request", "")) or PJ1_STATUS_FRAME
    for dev in ports:
        if stop.is_set():
            break
        report("검사 중: %s ..." % dev)
        try:
            ser = (opener or open_port)(dict(cfg, port=dev))
        except Exception:
            results.append((dev, "열 수 없음(사용 중?)", b""))
            continue
        try:
            ser.reset_input_buffer()
            if req:
                ser.write(req)
                ser.flush()
            data = bytearray()
            t0 = time.time()
            while time.time() - t0 < wait and not stop.is_set():
                chunk = ser.read(ser.in_waiting or 1)
                if chunk:
                    data += chunk
            results.append((dev, "응답 있음 (%d바이트)" % len(data) if data else "응답 없음", bytes(data)))
        finally:
            ser.close()
    return results


def hexdump(tag, data):
    ts = time.strftime("%H:%M:%S")
    lines = []
    for i in range(0, len(data), 16):
        part = data[i:i + 16]
        hx = " ".join("%02X" % b for b in part).ljust(47)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in part)
        lines.append("%s %s  %s  |%s|" % (tag, ts if i == 0 else "        ", hx, asc))
    return "\n".join(lines) + ("\n" if lines else "")


# ----------------------------------------------------------------------------
# 로고 파일 자동 찾기 (이동식 드라이브/사용자 폴더 검색)
# ----------------------------------------------------------------------------
def is_logo_dat(path):
    """로고 DAT 형식(302바이트 단위, 슬롯 번호가 순서대로)인지 검사한다.
    맞으면 (제목, 슬롯 수, 내용이 있는 로고 수), 아니면 None."""
    try:
        size = os.path.getsize(path)
        if size % REC_SIZE or not (2 * REC_SIZE <= size <= 400 * REC_SIZE):
            return None
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    n = size // REC_SIZE
    good = named = 0
    for k in range(n):
        off = k * REC_SIZE
        flag, slot = struct.unpack_from("<HH", data, off)
        w = struct.unpack_from("<H", data, off + W_OFF)[0]
        if flag == 1 and slot == k and w <= MAX_COLS:
            good += 1
            if w > 0:
                named += 1
    if good < n * 0.9:
        return None
    title = data[NAME_OFF:NAME_OFF + NAME_LEN].split(b"\0")[0].decode("cp949", "replace")
    return title, n, named


def windows_drives(kind):
    """kind: 2=이동식(USB/SD), 3=고정 디스크"""
    roots = []
    if os.name == "nt":
        try:
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for i in range(26):
                if mask & (1 << i):
                    root = "%s:\\" % chr(65 + i)
                    if ctypes.windll.kernel32.GetDriveTypeW(root) == kind:
                        roots.append(root)
        except Exception:
            pass
    return roots


def removable_roots():
    """연결된 USB 메모리/SD 카드 등 이동식 드라이브의 최상위 경로."""
    if os.name == "nt":
        return [r for r in windows_drives(2) if os.path.isdir(r)]
    roots = []
    for base in ("/media", "/mnt", "/run/media", "/Volumes"):
        if os.path.isdir(base):
            try:
                for a in os.listdir(base):
                    pa = os.path.join(base, a)
                    if os.path.isdir(pa):
                        roots.append(pa)
                        for b in os.listdir(pa):
                            pb = os.path.join(pa, b)
                            if os.path.isdir(pb) and base in ("/run/media",):
                                roots.append(pb)
            except OSError:
                pass
    return roots


def user_dirs(extra=()):
    home = os.path.expanduser("~")
    names = ["Desktop", "바탕 화면", "Documents", "문서", "Downloads", "다운로드",
             os.path.join("OneDrive", "Desktop"), os.path.join("OneDrive", "바탕 화면"),
             os.path.join("OneDrive", "Documents"), os.path.join("OneDrive", "문서")]
    cands = [os.path.join(home, n) for n in names]
    cands += [os.path.dirname(os.path.abspath(sys.argv[0])), os.getcwd()]
    cands += list(extra)
    out, seen = [], set()
    for c in cands:
        if c and os.path.isdir(c):
            key = os.path.normcase(os.path.realpath(c))
            if key not in seen:
                seen.add(key)
                out.append(c)
    return out


SKIP_DIRS = {"windows", "program files", "program files (x86)", "$recycle.bin", "system volume information",
             "appdata", "programdata", "node_modules", ".git", "recovery"}


def find_logo_files(roots, stop, report, exts=(".dat",), max_depth=6):
    """roots 아래에서 로고 DAT 형식의 파일을 찾아 최근 수정순으로 돌려준다."""
    results, seen = [], set()
    for root in roots:
        for dp, dirs, files in os.walk(root):
            if stop.is_set():
                break
            depth = 0 if dp == root else len(os.path.relpath(dp, root).split(os.sep))
            if depth >= max_depth:
                dirs[:] = []
            else:
                dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith("$")]
            report("검색 중: %s" % dp)
            for fn in files:
                if exts is not None and os.path.splitext(fn)[1].lower() not in exts:
                    continue
                p = os.path.join(dp, fn)
                key = os.path.normcase(os.path.abspath(p))
                if key in seen:
                    continue
                seen.add(key)
                info = is_logo_dat(p)
                if info:
                    try:
                        results.append({"path": p, "title": info[0], "slots": info[1], "named": info[2],
                                        "mtime": os.path.getmtime(p), "size": os.path.getsize(p)})
                    except OSError:
                        pass
    results.sort(key=lambda r: -r["mtime"])
    return results


# ----------------------------------------------------------------------------
# 글자 → 로고 (컨트롤러 글자 크기 @1~@5, @8 에 맞춰 자동 생성)
#   @1 소문자 7×5 / @2 중문자1 10×8 / @3 중문자2 12×8 / @4 대문자 14×10 / @5 특대문자 16×12
#   @8 특수문자(외자) 16×(최대 128) : 높이 16에 맞추고 128열을 넘으면 글자를 자동 축소
#   (높이×가로 = 글자 1개가 차지하는 도트 수)
# ----------------------------------------------------------------------------
TEXT_SIZES = [("@1", "소문자", 7, 5), ("@2", "중문자1", 10, 8), ("@3", "중문자2", 12, 8),
              ("@4", "대문자", 14, 10), ("@5", "특대문자", 16, 12), ("@8", "특수문자", 16, None)]
TEXT_SIZE_MAP = {c: (n, h, w) for c, n, h, w in TEXT_SIZES}
FONT_CANDIDATES = [
    "C:/Windows/Fonts/malgunbd.ttf", "C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/gulim.ttc",
    "C:/Windows/Fonts/batang.ttc", "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
]


def find_font():
    for cand in FONT_CANDIDATES:
        if os.path.exists(cand):
            return cand
    return None


def _ref_metrics(font):
    tops, bots, widths = [], [], []
    for ch in "가H":
        b = font.getbbox(ch)
        tops.append(b[1])
        bots.append(b[3])
        widths.append(b[2] - b[0])
    return min(tops), max(bots), max(widths)


def _fit_size(font_path, max_h, max_w=None):
    """기준 글자(가·H·g)가 max_h(×max_w) 안에 들어오는 가장 큰 글꼴 크기."""
    lo, hi, best = 4, 600, 4
    while lo <= hi:
        mid = (lo + hi) // 2
        top, bot, w = _ref_metrics(ImageFont.truetype(font_path, mid))
        if bot - top <= max_h and (max_w is None or w <= max_w):
            best, lo = mid, mid + 1
        else:
            hi = mid - 1
    return best


_NARROW_CHARS = set(".,:;'`!|")


def _ink(font, ch, size):
    """글자의 실제 잉크 영역 이미지와, 글꼴 좌표계(윗선=0)에서의 잉크 윗선 위치."""
    pad = size // 2 + 4
    img = Image.new("L", (max(int(font.getlength(ch)) + 2 * pad, 8), size * 2 + 2 * pad), 255)
    ImageDraw.Draw(img).text((pad, pad), ch, font=font, fill=0)
    box = ImageOps.invert(img).getbbox()
    if not box:
        return None
    return img.crop(box), box[1] - pad


def _refs(font, size):
    """기준 글자의 크기: 영문·숫자는 'H'(대문자 높이), 한글은 '가한뙈'."""
    def ext(chars):
        tops, bots, widths = [], [], []
        for c in chars:
            im, t = _ink(font, c, size)
            tops.append(t)
            bots.append(t + im.height)
            widths.append(im.width)
        return min(tops), max(bots), max(widths)
    lt, lb, _ = ext("H")
    _, _, wl = ext("MW")
    kt, kb, wk = ext("가한뙈")
    return {"l_top": lt, "l_bot": lb, "wl": wl, "k_top": kt, "k_bot": kb, "wk": wk}


def _glyph_cols(font, size, ch, H, W, K, refs, threshold, xscale=1.0):
    """글자 1개를 칸(H×W)에 꽉 차게 그려 도트 열(각 열 = H개의 0/1)로 돌려준다.
    높이: 영문·숫자는 대문자 높이, 한글은 글자 높이가 칸 높이 H에 꽉 차도록 확대/축소.
    폭: W 가 있으면(@1~@5) 칸 폭에 꽉 채우고(좁은 글자 I·1·. 등은 비율 유지),
        W 가 None 이면(@8) 높이 확대 비율과 같게 늘려 글꼴 본래 비율을 유지한다."""
    r = _ink(font, ch, size)
    if r is None:
        return []
    im, top = r
    gw, gh = im.size
    if ord(ch) >= 0x1100:
        ref_w, sy = refs["wk"], H * K / (refs["k_bot"] - refs["k_top"])
        y_top = (top - refs["k_top"]) * sy
    else:
        ref_w, sy = refs["wl"], H * K / (refs["l_bot"] - refs["l_top"])
        y_top = H * K + (top - refs["l_bot"]) * sy
    th = max(1, round(gh * sy))
    if W is None:
        tw = max(1, round(gw * sy * xscale))
    else:
        full = W * K
        if ch in _NARROW_CHARS or gw < 0.5 * ref_w:
            tw = max(1, round(gw * full / ref_w))
        else:
            tw = full
        tw = max(1, min(tw, full))
    im = im.resize((tw, th), Image.LANCZOS)
    sw = -(-tw // K) * K
    strip = Image.new("L", (sw, H * K), 255)
    strip.paste(im, ((sw - tw) // 2, round(y_top)))
    small = strip.resize((sw // K, H), Image.BOX)
    px = small.load()
    cols = [[1 if px[x, y] < threshold else 0 for y in range(H)] for x in range(small.width)]
    while cols and not any(cols[0]):
        cols.pop(0)
    while cols and not any(cols[-1]):
        cols.pop()
    return cols


def _layout(text, font, size, H, W, K, refs, threshold, gap, limit, xscale=1.0):
    """글자 열들을 gap 열 간격으로 이어 붙인다. limit 를 넘으면 거기서 멈추고 잘림 표시."""
    out, truncated = [], False
    space_w = W if W else max(3, round(H * 0.3 * xscale))
    for ch in text:
        cols = ([[0] * H for _ in range(space_w)] if ch.isspace()
                else _glyph_cols(font, size, ch, H, W, K, refs, threshold, xscale))
        if not cols:
            continue
        if len(out) + (gap if out else 0) + len(cols) > limit:
            truncated = True
            break
        if out:
            out += [[0] * H for _ in range(gap)]
        out += cols
    return out, truncated


def render_text_cols(text, code, font_path, valign="middle", threshold=170, gap=2):
    """글자 → (열 데이터 목록, 잘리거나 축소되었는지). 높이는 16행 고정.
    글자는 선택한 크기의 칸을 꽉 채우고, 글자와 글자 사이는 gap(기본 2)열을 비운다."""
    if not HAS_PIL:
        raise RuntimeError("Pillow가 필요합니다. (pip install pillow)")
    if not font_path:
        raise RuntimeError("글꼴을 찾지 못했습니다. [글꼴 선택...]으로 .ttf 파일을 지정하세요.")
    name, H, W = TEXT_SIZE_MAP[code]
    text = text.rstrip()
    if not text.strip():
        raise ValueError("글자를 입력하세요.")
    K = 8                                      # 고해상도 배율(크게 그린 뒤 도트 크기로 축소)
    gap = max(0, int(gap))
    if W is None:
        H = ROWS
    size = max(48, H * K * 2)
    font = ImageFont.truetype(font_path, size)
    refs = _refs(font, size)
    truncated = False
    if W is not None:
        out, truncated = _layout(text, font, size, H, W, K, refs, threshold, gap, MAX_COLS)
    else:
        xscale = 1.0
        while True:
            out, _c = _layout(text, font, size, H, W, K, refs, threshold, gap, 10 ** 6, xscale)
            if len(out) <= MAX_COLS or xscale < 0.25:
                out = out[:MAX_COLS]
                break
            xscale *= MAX_COLS / len(out) * 0.97      # 128열을 넘으면 글자 폭을 자동으로 줄임
            truncated = True
    off = {"top": 0, "middle": (ROWS - H) // 2, "bottom": ROWS - H}.get(valign, (ROWS - H) // 2)
    cols = []
    for col in out:
        bits = [0] * ROWS
        for yy in range(H):
            if col[yy]:
                bits[off + yy] = 1
        cols.append(bits_to_col(bits))
    while cols and cols[-1] == 0:
        cols.pop()
    return cols, truncated


def image_to_cols(img, code, width=None, valign="middle", threshold=128, dark_is_dot=True, autocrop=True):
    """이미지 → (열 데이터 목록, 높이, 폭). 선택한 글자 크기(@1~@5, @8)의 높이에 맞춰 만든다.
    width=None 이면 원본 비율을 유지하고(높이 H 기준), 숫자를 주면 그 열 수로 가로 크기를 직접 정한다.
    비율 유지 시 128열을 넘으면 128열에 맞춰 전체를 줄인다."""
    if not HAS_PIL:
        raise RuntimeError("Pillow가 필요합니다. (pip install pillow)")
    name, H, W = TEXT_SIZE_MAP[code]
    if W is None:
        H = ROWS
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, rgba)
    gray = img.convert("L")
    # 1) 도트가 될 부분만 흰색(255)으로 표시한 이진 이미지
    if dark_is_dot:
        mask = gray.point(lambda p: 255 if p < threshold else 0)
    else:
        mask = gray.point(lambda p: 255 if p >= threshold else 0)
    box = mask.getbbox()
    if not box:
        raise ValueError("도트로 바꿀 부분이 없습니다. 진하기 값을 조절하거나 '어두운 부분을 도트로' 선택을 바꿔 보세요.")
    if autocrop:
        mask = mask.crop(box)
    cw, ch = mask.size
    # 2) 목표 크기 결정
    if width is None:
        w = max(1, round(cw * H / ch))
        h = H
        if w > MAX_COLS:
            h = max(1, round(H * MAX_COLS / w))
            w = MAX_COLS
    else:
        w, h = max(1, min(int(width), MAX_COLS)), H
    # 3) 부드럽게 줄인 뒤 일정 비율 이상 덮인 칸을 도트로 (얇은 선이 사라지지 않게 35% 기준)
    small = mask.resize((w, h), Image.BOX)
    px = small.load()
    off = {"top": 0, "middle": (ROWS - h) // 2, "bottom": ROWS - h}.get(valign, (ROWS - h) // 2)
    cols = []
    for x in range(w):
        bits = [0] * ROWS
        for y in range(h):
            if px[x, y] >= 90:
                bits[off + y] = 1
        cols.append(bits_to_col(bits))
    return cols, h, w


# ----------------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------------
class FinderMixin:
    """컨트롤러에 입력된 로고 파일(DAT)을 USB/SD 카드·폴더에서 자동으로 찾아 열기."""

    def find_logo_dialog(self, auto=False):
        if getattr(self, "finder", None):
            try:
                self.finder.lift()
                return
            except Exception:
                self.finder = None
        cfg = self.comm_cfg
        win = self.finder = tk.Toplevel(self.root)
        win.title("로고 파일 자동 찾기")
        win.geometry("860x440")
        win.transient(self.root)
        st = {"results": [], "busy": False, "alive": True, "stop": threading.Event(),
              "usb": set(removable_roots())}
        o_usb = tk.BooleanVar(value=cfg.get("find_usb", True))
        o_user = tk.BooleanVar(value=cfg.get("find_user", True))
        o_all = tk.BooleanVar(value=cfg.get("find_all", False))
        o_auto = tk.BooleanVar(value=cfg.get("find_auto_open_v2", False))
        ext_var = tk.StringVar(value=cfg.get("search_exts", ".dat"))

        opt = tk.LabelFrame(win, text="검색 위치")
        opt.pack(fill="x", padx=8, pady=4)
        tk.Checkbutton(opt, text="USB 메모리/SD 카드(이동식 드라이브)", variable=o_usb).grid(row=0, column=0, sticky="w")
        tk.Checkbutton(opt, text="바탕화면·문서·다운로드·프로그램 폴더", variable=o_user).grid(row=0, column=1, sticky="w")
        tk.Checkbutton(opt, text="모든 로컬 디스크(오래 걸림)", variable=o_all).grid(row=0, column=2, sticky="w")
        tk.Label(opt, text="확장자(쉼표 구분, * = 전체)").grid(row=1, column=0, sticky="e")
        tk.Entry(opt, textvariable=ext_var, width=18).grid(row=1, column=1, sticky="w")
        extra_lbl = tk.Label(opt, anchor="w", fg="#555")
        extra_lbl.grid(row=2, column=0, columnspan=3, sticky="w")

        def show_extra():
            d = cfg.get("search_dirs", [])
            extra_lbl.config(text=("추가 폴더: " + "; ".join(d)) if d else "추가 폴더: 없음")

        def add_dir():
            d = filedialog.askdirectory(parent=win, title="검색할 폴더 추가")
            if d:
                cfg.setdefault("search_dirs", [])
                if d not in cfg["search_dirs"]:
                    cfg["search_dirs"].append(d)
                save_settings(cfg)
                show_extra()

        def clear_dirs():
            cfg["search_dirs"] = []
            save_settings(cfg)
            show_extra()

        bar = tk.Frame(win)
        bar.pack(fill="x", padx=8)
        status = tk.Label(win, anchor="w", fg="#555")
        status.pack(fill="x", padx=8)
        mid = tk.Frame(win)
        mid.pack(fill="both", expand=True, padx=8, pady=4)
        sb = tk.Scrollbar(mid)
        sb.pack(side="right", fill="y")
        lb = tk.Listbox(mid, font=("Malgun Gothic", 10), yscrollcommand=sb.set, exportselection=False)
        lb.pack(side="left", fill="both", expand=True)
        sb.config(command=lb.yview)

        def fmt(i, r):
            t = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["mtime"]))
            return "%s%s   [%s]   로고 %d개   %s   %s바이트" % ("★ " if i == 0 else "   ", r["path"],
                                                             r["title"] or "제목 없음", r["named"], t, format(r["size"], ","))

        def save_opts():
            cfg.update(find_usb=o_usb.get(), find_user=o_user.get(), find_all=o_all.get(),
                       find_auto_open_v2=o_auto.get(), search_exts=ext_var.get())
            save_settings(cfg)

        def roots():
            r = []
            if o_usb.get():
                r += removable_roots()
            if o_user.get():
                r += user_dirs(cfg.get("search_dirs", []))
            else:
                r += [d for d in cfg.get("search_dirs", []) if os.path.isdir(d)]
            if o_all.get():
                r += windows_drives(3) or [os.path.expanduser("~")]
            out, seen = [], set()
            for x in r:
                k = os.path.normcase(os.path.realpath(x))
                if k not in seen:
                    seen.add(k)
                    out.append(x)
            return out

        def open_index(i):
            if not 0 <= i < len(st["results"]):
                return
            path = st["results"][i]["path"]
            if not self.confirm_discard():
                return
            win.destroy()
            self.load(path)

        def open_selected(_e=None):
            s = lb.curselection()
            if s:
                open_index(s[0])
            else:
                messagebox.showinfo("알림", "목록에서 파일을 선택하세요.", parent=win)

        def start():
            if st["busy"]:
                return
            rs = roots()
            if not rs:
                status.config(text="검색할 위치가 없습니다. USB를 연결하거나 폴더를 추가하세요.")
                return
            save_opts()
            ex = ext_var.get().strip()
            if ex in ("", "*"):
                exts = None
            else:
                exts = {(e.strip() if e.strip().startswith(".") else "." + e.strip()).lower() for e in ex.split(",") if e.strip()}
            st["busy"] = True
            st["stop"].clear()
            q = queue.Queue()
            btn_search.config(state="disabled")

            def run():
                try:
                    q.put(("done", find_logo_files(rs, st["stop"], lambda m: q.put(("msg", m)), exts)))
                except Exception as ex2:
                    q.put(("err", str(ex2)))
            threading.Thread(target=run, daemon=True).start()

            def poll():
                if not st["alive"]:
                    return
                try:
                    while True:
                        kind, val = q.get_nowait()
                        if kind == "msg":
                            status.config(text=val[-110:])
                        else:
                            st["busy"] = False
                            btn_search.config(state="normal")
                            if kind == "err":
                                status.config(text="검색 오류: %s" % val)
                                return
                            st["results"] = val
                            lb.delete(0, "end")
                            for i, r in enumerate(val):
                                lb.insert("end", fmt(i, r))
                            if val:
                                lb.selection_set(0)
                                status.config(text="로고 파일 %d개를 찾았습니다. (★ = 가장 최근 수정)" % len(val))
                                if o_auto.get() and not st["stop"].is_set():
                                    status.config(text="가장 최근 파일을 자동으로 엽니다: %s" % val[0]["path"])
                                    win.after(300, lambda: open_index(0))
                            else:
                                status.config(text="로고 파일을 찾지 못했습니다. USB를 연결했는지 확인하거나 폴더를 추가해 다시 검색하세요.")
                            return
                except queue.Empty:
                    pass
                win.after(100, poll)
            poll()

        def stop_search():
            st["stop"].set()

        def pick_file():
            p = filedialog.askopenfilename(parent=win, title="로고 DAT 파일 열기",
                                           filetypes=[("DAT 파일", "*.dat"), ("모든 파일", "*.*")])
            if p and self.confirm_discard():
                win.destroy()
                self.load(p)

        btn_search = tk.Button(bar, text="검색 시작", command=start)
        btn_search.pack(side="left", padx=2)
        tk.Button(bar, text="중지", command=stop_search).pack(side="left", padx=2)
        tk.Button(bar, text="선택한 파일 열기", command=open_selected).pack(side="left", padx=2)
        tk.Button(bar, text="직접 선택...", command=pick_file).pack(side="left", padx=2)
        tk.Button(bar, text="폴더 추가...", command=add_dir).pack(side="left", padx=2)
        tk.Button(bar, text="추가 폴더 비우기", command=clear_dirs).pack(side="left", padx=2)
        tk.Checkbutton(bar, text="찾으면 가장 최근 파일 자동 열기", variable=o_auto).pack(side="left", padx=8)
        lb.bind("<Double-Button-1>", open_selected)
        show_extra()

        def watch():
            if not st["alive"]:
                return
            cur = set(removable_roots())
            if cur != st["usb"]:
                added = cur - st["usb"]
                st["usb"] = cur
                if added:
                    status.config(text="새 드라이브 감지: %s — 검색하려면 [검색 시작]을 누르세요." % ", ".join(sorted(added)))
            win.after(3000, watch)

        def on_destroy(e):
            if e.widget is win:
                st["alive"] = False
                st["stop"].set()
                self.finder = None
        win.bind("<Destroy>", on_destroy)
        status.config(text="[검색 시작]을 누르면 선택한 위치에서 로고 파일을 찾습니다. (자동으로 검색하지 않습니다)")
        if auto:
            start()
        watch()


class PJ1Mixin:
    """PJ-1B 컨트롤러 제어: 로고(외자) 등록, @8 로고 지정 마킹 문구 송신, 상태 확인."""

    def _pj1_start(self, title, job, on_done):
        if not self.comm_available() or not self.comm_claim():
            return
        self.run_comm_job(title, job, on_done)

    def pj1_register_selected(self):
        lg = self.cur()
        if lg.is_blank():
            messagebox.showinfo("알림", "No.%d 는 비어 있습니다. 도트를 먼저 그려 주세요." % self.sel)
            return
        no = simpledialog.askinteger("로고 등록", "컨트롤러에 등록할 외자 No. (0~99)\n"
                                     "(마킹 문구에서 @8 + 번호 2자리로 지정합니다)",
                                     initialvalue=self.sel, minvalue=0, maxvalue=99, parent=self.root)
        if no is None:
            return
        items = [(no, lg.width, bytes(lg.raw[BMP_OFF:BMP_OFF + 2 * lg.width]))]
        if not messagebox.askyesno("로고 등록", "'%s' (%d열)을 컨트롤러의 외자 No.%d 로 등록합니다.\n"
                                   "컨트롤러에 이미 등록된 같은 번호의 로고는 덮어씌워집니다. 계속할까요?"
                                   % (lg.name, lg.width, no)):
            return
        self._pj1_start("컨트롤러에 로고 등록 중",
                        lambda cfg, stop, report: pj1_register_job(cfg, stop, report, items),
                        lambda done, cancelled: messagebox.showinfo(
                            "로고 등록", "외자 No.%s 등록을 마쳤습니다.%s\n마킹 문구에서 @8%02d 로 지정할 수 있습니다."
                            % (", ".join(map(str, done)) or "-", " (취소됨)" if cancelled else "", no)))

    def pj1_register_range(self):
        s = simpledialog.askstring("로고 일괄 등록", "컨트롤러에 등록할 외자 No. (예: 1-20, 30)\n"
                                   "파일의 같은 번호로 등록되며, 비어 있는 로고는 건너뜁니다.\n"
                                   "(전체 등록은 0-99 입력)", parent=self.root)
        if not s:
            return
        try:
            nums = parse_range(s, len(self.dat.logos))
        except ValueError as ex:
            messagebox.showerror("범위 오류", str(ex))
            return
        items = logo_items(self.dat, nums)
        if not items:
            messagebox.showinfo("알림", "선택한 번호에 등록할 로고가 없습니다.")
            return
        if not messagebox.askyesno("로고 일괄 등록", "%d개 로고를 컨트롤러에 등록합니다 (번호: %s ...).\n"
                                   "같은 번호의 기존 로고는 덮어씌워지며, 개당 수 초가 걸릴 수 있습니다. 계속할까요?"
                                   % (len(items), ", ".join(str(i[0]) for i in items[:8]))):
            return
        self._pj1_start("컨트롤러에 로고 일괄 등록 중",
                        lambda cfg, stop, report: pj1_register_job(cfg, stop, report, items),
                        lambda done, cancelled: messagebox.showinfo(
                            "로고 일괄 등록", "%d개 등록 완료%s" % (len(done), " (취소됨)" if cancelled else "")))

    def pj1_status(self):
        def done(text, _c):
            messagebox.showinfo("컨트롤러 상태", "응답 상태 문자열: %s\n(원본 프로그램의 PJ1 STATUS 화면 항목과 같은 8문자입니다)" % text)
        self._pj1_start("컨트롤러 상태 확인 중", pj1_status_job, done)

    def pj1_print_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("마킹 문구 송신 (@8 로고 지정)")
        win.transient(self.root)
        help_text = ("인쇄 데이터 제어 코드\n"
                     "  @8XX : 외자(로고) No.XX 인쇄  (예: @801)      @1~@5 : 문자 크기\n"
                     "  @R...@R 반복 인쇄 · @CnnnnnU1/D1 넘버링 · @W..@W..@W 2행 · @I..@I 반전 · @S9999 긴 공백\n"
                     "  @TYYYYMMDDHHNN@T 시각 인쇄       (사용 가능 문자: 공백~'_' = 대문자·숫자·기호, 최대 512자)")
        tk.Label(win, text=help_text, justify="left", anchor="w", fg="#333").grid(row=0, column=0, columnspan=4, padx=8, pady=6, sticky="w")
        no_var = tk.StringVar(value=str(self.sel))
        text_var = tk.StringVar(value="@8%02d" % self.sel)
        reg_var = tk.BooleanVar(value=True)
        tk.Label(win, text="로고 No.").grid(row=1, column=0, padx=8, sticky="e")
        tk.Entry(win, textvariable=no_var, width=6).grid(row=1, column=1, sticky="w")

        def insert_code():
            try:
                n = int(no_var.get())
                if not 0 <= n <= 99:
                    raise ValueError
            except ValueError:
                messagebox.showerror("번호 오류", "로고 No.는 0~99 입니다.", parent=win)
                return
            text_var.set(text_var.get() + "@8%02d" % n)
            preview()
        tk.Button(win, text="@8 로고 코드 넣기", command=insert_code).grid(row=1, column=2, padx=4, sticky="w")
        tk.Label(win, text="마킹 문구").grid(row=2, column=0, padx=8, sticky="e")
        tk.Entry(win, textvariable=text_var, width=64).grid(row=2, column=1, columnspan=3, padx=4, pady=4, sticky="w")
        tk.Checkbutton(win, text="송신 전에 문구에 쓰인 @8 로고를 컨트롤러에 먼저 등록(파일의 같은 번호 사용)",
                       variable=reg_var).grid(row=3, column=0, columnspan=4, padx=8, sticky="w")
        pv = tk.Label(win, anchor="w", justify="left", fg="#555", wraplength=640)
        pv.grid(row=4, column=0, columnspan=4, padx=8, pady=4, sticky="w")

        def used_logo_numbers(text):
            nums = []
            for m in re.finditer(r"@8(\d{2})", text):
                n = int(m.group(1))
                if n not in nums:
                    nums.append(n)
            return nums

        def preview(*_a):
            try:
                fr = pj1_print_frame(text_var.get())
                pv.config(text="송신 전문(HEX): " + " ".join("%02X" % b for b in fr[:40]) + (" ..." if len(fr) > 40 else ""))
                return True
            except ValueError as ex:
                pv.config(text=str(ex))
                return False
        preview()
        text_var.trace_add("write", preview) if hasattr(text_var, "trace_add") else None

        def send():
            txt = text_var.get().strip().upper()
            text_var.set(txt)
            try:
                check_print_text(txt)
            except ValueError as ex:
                messagebox.showerror("인쇄 데이터 오류", str(ex), parent=win)
                return
            nums = used_logo_numbers(txt)
            items = []
            if reg_var.get() and nums:
                items = logo_items(self.dat, nums)
                missing = [n for n in nums if n not in [i[0] for i in items]]
                if missing and not messagebox.askyesno("확인", "파일에 비어 있는 로고 번호가 있습니다: %s\n"
                                                       "그 번호는 등록하지 않고 계속할까요?" % ", ".join(map(str, missing)), parent=win):
                    return
            msg = "다음 마킹 문구를 컨트롤러로 보냅니다.\n\n%s\n" % txt
            if items:
                msg += "\n먼저 외자 No.%s 를 등록합니다." % ", ".join(str(i[0]) for i in items)
            if not messagebox.askyesno("송신 확인", msg + "\n계속할까요?", parent=win):
                return
            win.destroy()
            self._pj1_start("마킹 문구 송신 중",
                            lambda cfg, stop, report: pj1_print_job(cfg, stop, report, txt, items),
                            lambda res, _c: messagebox.showinfo(
                                "송신 완료", "마킹 문구를 보냈습니다: %s%s" % (txt, ("\n등록한 로고: " + ", ".join(map(str, res[0]))) if res[0] else "")))
        bar = tk.Frame(win)
        bar.grid(row=5, column=0, columnspan=4, pady=8)
        tk.Button(bar, text="송신", width=10, command=send).pack(side="left", padx=4)
        tk.Button(bar, text="닫기", width=10, command=win.destroy).pack(side="left", padx=4)


class CommMonitor:
    """송수신 내용을 16진수/문자로 보여 주고, 직접 보내 볼 수 있는 창."""

    def __init__(self, app):
        self.app = app
        self.ser = None
        self.q = queue.Queue()
        self.stop = threading.Event()
        self.thread = None
        self.alive = True
        w = self.win = tk.Toplevel(app.root)
        w.title("RS232 통신 모니터")
        w.geometry("800x480")
        top = tk.Frame(w)
        top.pack(fill="x")
        self.btn = tk.Button(top, text="연결", width=8, command=self.toggle)
        self.btn.pack(side="left", padx=2, pady=2)
        tk.Button(top, text="로그 지우기", command=self.clear).pack(side="left", padx=2)
        tk.Button(top, text="로그 저장...", command=self.save_log).pack(side="left", padx=2)
        self.status = tk.Label(top, text="연결 안 됨", fg="#a00")
        self.status.pack(side="left", padx=8)
        mid = tk.Frame(w)
        mid.pack(fill="both", expand=True)
        sb = tk.Scrollbar(mid)
        sb.pack(side="right", fill="y")
        self.text = tk.Text(mid, font=("Consolas", 10), state="disabled", wrap="none", yscrollcommand=sb.set)
        self.text.pack(side="left", fill="both", expand=True)
        sb.config(command=self.text.yview)
        bot = tk.Frame(w)
        bot.pack(fill="x")
        self.entry = tk.Entry(bot)
        self.entry.pack(side="left", fill="x", expand=True, padx=2, pady=3)
        self.entry.bind("<Return>", lambda e: self.send())
        self.crlf = tk.BooleanVar(value=False)
        tk.Checkbutton(bot, text="끝에 CR+LF 추가", variable=self.crlf).pack(side="left")
        tk.Button(bot, text="전송", command=self.send).pack(side="left", padx=2)
        tk.Label(w, anchor="w", fg="#555",
                 text="입력 예)  hex: 02 52 03   또는   GET\\r\\n   (RX=받은 데이터, TX=보낸 데이터)").pack(fill="x")
        w.protocol("WM_DELETE_WINDOW", self.close)
        self.poll()

    def log(self, s):
        self.text.config(state="normal")
        self.text.insert("end", s)
        self.text.see("end")
        self.text.config(state="disabled")

    def clear(self):
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        self.text.config(state="disabled")

    def save_log(self):
        p = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("텍스트", "*.txt")])
        if p:
            with open(p, "w", encoding="utf-8") as f:
                f.write(self.text.get("1.0", "end"))

    def toggle(self):
        if self.ser:
            self.disconnect()
            return
        if not self.app.comm_available() or not self.app.comm_claim():
            return
        try:
            self.ser = open_port(self.app.comm_cfg)
        except Exception as ex:
            self.app.comm_release()
            messagebox.showerror("연결 실패", str(ex))
            return
        self.stop.clear()
        self.thread = threading.Thread(target=self.reader, daemon=True)
        self.thread.start()
        c = self.app.comm_cfg
        self.status.config(text="연결됨: %s %s,%s,%s,%s" % (c["port"], c["baud"], c["bytesize"], c["parity"], c["stopbits"]),
                           fg="#080")
        self.btn.config(text="연결 해제")

    def reader(self):
        ser = self.ser
        while not self.stop.is_set():
            try:
                data = ser.read(ser.in_waiting or 1)
            except Exception as ex:
                self.q.put(("err", str(ex)))
                return
            if data:
                self.q.put(("rx", data))

    def disconnect(self):
        self.stop.set()
        if self.thread:
            self.thread.join(1.0)
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser = None
        self.thread = None
        self.app.comm_release()
        if self.alive:
            self.status.config(text="연결 안 됨", fg="#a00")
            self.btn.config(text="연결")

    def send(self):
        if not self.ser:
            messagebox.showinfo("알림", "먼저 [연결]을 누르세요.")
            return
        try:
            data = parse_payload(self.entry.get())
            if self.crlf.get():
                data += b"\r\n"
            self.ser.write(data)
        except Exception as ex:
            messagebox.showerror("송신 오류", str(ex))
            return
        self.log(hexdump("TX", data))

    def poll(self):
        if not self.alive:
            return
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "rx":
                    self.log(hexdump("RX", val))
                else:
                    self.log("오류: %s\n" % val)
                    self.disconnect()
        except queue.Empty:
            pass
        self.win.after(100, self.poll)

    def close(self):
        self.disconnect()
        self.alive = False
        self.app.monitor = None
        self.win.destroy()


class CommMixin:
    """RS232 통신 기능: 설정, 컨트롤러에서 불러오기(수신), 보내기(송신), 모니터."""

    def comm_claim(self):
        if self.comm_busy:
            messagebox.showinfo("알림", "다른 통신 작업(또는 통신 모니터)이 포트를 사용 중입니다.")
            return False
        self.comm_busy = True
        return True

    def comm_release(self):
        self.comm_busy = False

    def comm_available(self):
        if not HAS_SERIAL:
            messagebox.showinfo("pyserial 필요", "RS232 통신에는 pyserial이 필요합니다.\n명령 프롬프트에서: pip install pyserial")
            return False
        if not self.comm_cfg.get("port"):
            messagebox.showinfo("통신 설정", "먼저 [RS232 통신 > 통신 설정]에서 COM 포트를 선택하세요.")
            return False
        return True

    def comm_settings(self):
        from tkinter import ttk
        cfg = self.comm_cfg
        win = tk.Toplevel(self.root)
        win.title("RS232 통신 설정")
        win.transient(self.root)
        win.grab_set()
        port_var = tk.StringVar(value=str(cfg.get("port", "")))
        state = {"ports": [], "status": {}, "alive": True, "stop": threading.Event()}

        # ---- COM 포트 자동 검색 ----
        frame = tk.LabelFrame(win, text="COM 포트 (자동 검색 · 케이블을 꽂거나 뽑으면 목록이 갱신됩니다)")
        frame.grid(row=0, column=0, columnspan=4, sticky="ew", padx=8, pady=6)
        lb = tk.Listbox(frame, height=5, width=62, exportselection=False, font=("Malgun Gothic", 10))
        lb.grid(row=0, column=0, columnspan=4, padx=4, pady=4, sticky="ew")
        tk.Label(frame, text="선택한 포트(직접 입력도 가능)").grid(row=1, column=0, sticky="w", padx=4)
        tk.Entry(frame, textvariable=port_var, width=14).grid(row=1, column=1, sticky="w")
        info = tk.Label(frame, anchor="w", justify="left", fg="#555", wraplength=520)
        info.grid(row=3, column=0, columnspan=4, sticky="w", padx=4, pady=2)

        def label_of(dev, desc, st):
            return "   ".join(x for x in (dev, desc, st) if x)

        def show(ports):
            cur = port_var.get().strip()
            lb.delete(0, "end")
            for n, (dev, desc, st) in enumerate(ports):
                lb.insert("end", label_of(dev, desc, state["status"].get(dev, st)))
                if dev == cur:
                    lb.selection_set(n)
            devs = [p[0] for p in ports]
            if (not cur or cur not in devs) and len(devs) == 1:
                port_var.set(devs[0])          # 포트가 하나뿐이면 자동 선택
                lb.selection_set(0)
            msg = "감지된 포트 %d개" % len(ports)
            if not ports:
                msg += " — 컨트롤러 케이블 연결, USB-시리얼 드라이버, 장치 관리자의 'COM 포트' 항목을 확인하세요."
            if not HAS_SERIAL:
                msg += "\n※ pyserial이 설치되어 있지 않아 통신은 할 수 없습니다. (pip install pyserial 후 다시 실행)"
            info.config(text=msg)

        def refresh(check_open=False, force=False):
            ports = scan_ports(check_open)
            changed = [p[0] for p in ports] != [p[0] for p in state["ports"]]
            state["ports"] = ports
            if check_open:
                state["status"] = {}
            if force or changed or check_open:
                show(ports)

        def auto_refresh():
            if state["alive"]:
                refresh()
                win.after(2000, auto_refresh)

        def on_select(_e=None):
            s = lb.curselection()
            if s and s[0] < len(state["ports"]):
                port_var.set(state["ports"][s[0]][0])
        lb.bind("<<ListboxSelect>>", on_select)

        def on_destroy(e):
            if e.widget is win:
                state["alive"] = False
                state["stop"].set()
        win.bind("<Destroy>", on_destroy)

        # ---- 나머지 통신 설정 ----
        fields = [
            ("baud", "통신 속도(baud)", ["1200", "2400", "4800", "9600", "19200", "38400", "57600", "115200"]),
            ("bytesize", "데이터 비트", ["7", "8"]), ("parity", "패리티(N=없음,E=짝수,O=홀수)", ["N", "E", "O"]),
            ("stopbits", "정지 비트", ["1", "2"]), ("flow", "흐름 제어", ["없음", "RTS/CTS", "XON/XOFF"]),
        ]
        vs = {"port": port_var}
        for idx, (key, label, values) in enumerate(fields):
            r, cc = 1 + idx // 2, (idx % 2) * 2
            tk.Label(win, text=label, anchor="w").grid(row=r, column=cc, sticky="w", padx=8, pady=2)
            v = tk.StringVar(value=str(cfg.get(key, "")))
            vs[key] = v
            if values is not None:
                w = ttk.Combobox(win, textvariable=v, values=values, width=22)
            else:
                w = tk.Entry(win, textvariable=v, width=25)
            w.grid(row=r, column=cc + 1, padx=8, pady=2)
        last = (len(fields) + 1) // 2 + 1
        tk.Label(win, fg="#555", justify="left",
                 text="원본 PJ1Term 기본값: 9600 bps, 8비트, 짝수(E) 패리티, 정지 1비트, 흐름 제어 없음").grid(
            row=last, column=0, columnspan=4, padx=8, pady=4, sticky="w")

        def collect():
            new = dict(cfg)
            for key, v in vs.items():
                new[key] = v.get().strip()
            for key in ("baud", "bytesize", "stopbits", "skip_head", "skip_tail", "char_delay_ms",
                        "read_total", "read_block", "read_addr", "read_step", "resp_head", "resp_tail", "read_retries"):
                new[key] = int(float(new[key] or 0))
            for key in ("idle", "total", "resp_timeout"):
                new[key] = float(new[key])
            if new["read_mode"] not in ("stream", "block"):
                raise ValueError("읽기 방식은 stream 또는 block 이어야 합니다.")
            build_request(new["block_cmd"], n=0, addr=0, len=1)
            new["parity"] = new["parity"].upper()[:1] or "N"
            parse_payload(new["request"]), parse_payload(new["send_prefix"]), parse_payload(new["send_suffix"])
            return new

        def apply():
            try:
                new = collect()
            except Exception as ex:
                messagebox.showerror("설정 오류", "입력값을 확인하세요.\n%s" % ex, parent=win)
                return None
            self.comm_cfg.update(new)
            save_settings(self.comm_cfg)
            return new

        def test():
            new = apply()
            if not new:
                return
            try:
                open_port(new).close()
                messagebox.showinfo("연결 테스트", "%s 포트를 열 수 있습니다." % new["port"], parent=win)
            except Exception as ex:
                messagebox.showerror("연결 테스트", str(ex), parent=win)

        def probe():
            if not HAS_SERIAL:
                messagebox.showinfo("pyserial 필요", "pip install pyserial 후 다시 실행하세요.", parent=win)
                return
            try:
                now = collect()
            except Exception as ex:
                messagebox.showerror("설정 오류", "입력값을 확인하세요.\n%s" % ex, parent=win)
                return
            devs = [p[0] for p in state["ports"]]
            if not devs:
                messagebox.showinfo("알림", "검색된 포트가 없습니다.", parent=win)
                return
            q = queue.Queue()
            state["stop"].clear()
            probe_btn.config(state="disabled")

            def run():
                try:
                    q.put(("done", probe_ports(now, devs, state["stop"], lambda m: q.put(("msg", m)))))
                except Exception as ex:
                    q.put(("err", str(ex)))
            threading.Thread(target=run, daemon=True).start()

            def poll():
                if not state["alive"]:
                    return
                try:
                    while True:
                        kind, val = q.get_nowait()
                        if kind == "msg":
                            info.config(text=val)
                        elif kind == "err":
                            info.config(text="검사 오류: %s" % val)
                            probe_btn.config(state="normal")
                            return
                        else:
                            probe_btn.config(state="normal")
                            for dev, st, _data in val:
                                state["status"][dev] = st
                            ok = [d for d, st, _ in val if st.startswith("응답 있음")]
                            if len(ok) == 1:
                                port_var.set(ok[0])
                            show(state["ports"])
                            info.config(text="검사 완료 — 응답한 포트: %s" % (", ".join(ok) or "없음") +
                                        "\n(컨트롤러 상태 확인 전문을 보내 응답을 확인했습니다.)")
                            return
                except queue.Empty:
                    pass
                win.after(100, poll)
            poll()

        def probe_params():
            if not HAS_SERIAL:
                messagebox.showinfo("pyserial 필요", "pip install pyserial 후 다시 실행하세요.", parent=win)
                return
            try:
                now = collect()
            except Exception as ex:
                messagebox.showerror("설정 오류", "입력값을 확인하세요.\n%s" % ex, parent=win)
                return
            if not now["port"]:
                messagebox.showinfo("알림", "먼저 COM 포트를 선택하세요.", parent=win)
                return
            q = queue.Queue()
            state["stop"].clear()
            params_btn.config(state="disabled")

            def run():
                try:
                    q.put(("done", probe_serial_params(now, state["stop"], lambda m: q.put(("msg", m)))))
                except Exception as ex:
                    q.put(("err", str(ex)))
            threading.Thread(target=run, daemon=True).start()

            def poll():
                if not state["alive"]:
                    return
                try:
                    while True:
                        kind, val = q.get_nowait()
                        if kind == "msg":
                            info.config(text=val)
                        else:
                            params_btn.config(state="normal")
                            if kind == "err":
                                info.config(text="오류: %s" % val)
                            elif not val:
                                info.config(text="응답하는 통신 조건을 찾지 못했습니다. 컨트롤러 전원, 케이블(크로스/스트레이트), COM 포트를 확인하세요.")
                            else:
                                b, bs, par, sb, data = val
                                vs["baud"].set(str(b))
                                vs["bytesize"].set(str(bs))
                                vs["parity"].set(par)
                                vs["stopbits"].set(str(sb))
                                info.config(text="응답이 온 조건: %d bps, %d%s%d → 설정칸에 입력했습니다. 받은 데이터: %s"
                                            % (b, bs, par, sb, " ".join("%02X" % x for x in data[:12])))
                            return
                except queue.Empty:
                    pass
                win.after(100, poll)
            poll()

        def save():
            if apply() is not None:
                win.destroy()

        bar0 = tk.Frame(frame)
        bar0.grid(row=2, column=0, columnspan=4, sticky="w", pady=2)
        tk.Button(bar0, text="다시 검색", command=lambda: refresh(force=True)).pack(side="left", padx=3)
        tk.Button(bar0, text="사용 가능 여부 확인", command=lambda: refresh(check_open=True)).pack(side="left", padx=3)
        probe_btn = tk.Button(bar0, text="컨트롤러 응답 포트 찾기", command=probe)
        probe_btn.pack(side="left", padx=3)
        params_btn = tk.Button(bar0, text="통신 속도 자동 탐색", command=probe_params)
        params_btn.pack(side="left", padx=3)

        bar = tk.Frame(win)
        bar.grid(row=last + 1, column=0, columnspan=4, pady=8)
        tk.Button(bar, text="연결 테스트", command=test).pack(side="left", padx=3)
        tk.Button(bar, text="저장", command=save).pack(side="left", padx=3)
        tk.Button(bar, text="취소", command=win.destroy).pack(side="left", padx=3)

        refresh(force=True)
        auto_refresh()

    def run_comm_job(self, title, job, on_done):
        q = queue.Queue()
        stop = threading.Event()
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        win.resizable(False, False)
        lab = tk.Label(win, text="준비 중...", width=52, anchor="w", padx=10, pady=10)
        lab.pack()

        def cancel():
            stop.set()
            lab.config(text="취소 중...")
        tk.Button(win, text="취소", command=cancel).pack(pady=(0, 10))
        win.protocol("WM_DELETE_WINDOW", cancel)

        def runner():
            try:
                q.put(("done", job(dict(self.comm_cfg), stop, lambda m: q.put(("msg", m)))))
            except Exception as ex:
                q.put(("error", str(ex)))
        threading.Thread(target=runner, daemon=True).start()

        def poll():
            try:
                while True:
                    kind, val = q.get_nowait()
                    if kind == "msg":
                        lab.config(text=val)
                    else:
                        win.destroy()
                        self.comm_release()
                        if kind == "error":
                            messagebox.showerror("통신 오류", val)
                        else:
                            on_done(val, stop.is_set())
                        return
            except queue.Empty:
                pass
            win.after(100, poll)
        poll()

    def comm_receive(self):
        if not self.comm_available() or not self.comm_claim():
            return
        if not self.confirm_discard():
            self.comm_release()
            return
        self.run_comm_job("컨트롤러에서 로고 파일 읽어 오는 중", comm_read_logo_job, self.receive_done)

    def receive_done(self, data, cancelled):
        if cancelled and not data:
            return
        if not data:
            messagebox.showwarning("수신 없음", "제한 시간 안에 받은 데이터가 없습니다.\n"
                                   "포트·속도·요청 명령을 확인하거나 [통신 모니터]로 컨트롤러의 동작을 확인하세요.")
            return
        head = int(self.comm_cfg.get("skip_head", 0))
        tail = int(self.comm_cfg.get("skip_tail", 0))
        if self.comm_cfg.get("read_mode") == "block":
            head = tail = 0
        body = data[head:len(data) - tail if tail else len(data)]
        try:
            dat = DatFile.from_bytes(body)
        except ValueError:
            dat = None
        if dat is None:
            sample = " ".join("%02X" % b for b in data[:16])
            if messagebox.askyesno("형식 불일치",
                                   "받은 데이터: %d바이트 (제외 후 %d바이트)\n처음 16바이트: %s\n\n"
                                   "로고 파일 형식(302바이트 단위)이 아닙니다.\n"
                                   "받은 원본을 파일로 저장할까요?" % (len(data), len(body), sample)):
                p = filedialog.asksaveasfilename(defaultextension=".bin", filetypes=[("원본 수신 데이터", "*.bin")])
                if p:
                    with open(p, "wb") as f:
                        f.write(data)
            return
        self.dat = dat
        self.path = None
        self.dirty = True
        self.undo_stack.clear()
        self.sel = 0
        self.refresh_list()
        self.select(0)
        self.update_title()
        note = "" if len(dat.logos) == 100 else "\n(레코드 수가 100개가 아닙니다: %d개)" % len(dat.logos)
        messagebox.showinfo("수신 완료", "%d바이트를 받아 로고 %d개를 불러왔습니다.%s\n"
                            "저장하려면 [다른 이름으로 저장]을 사용하세요." % (len(body), len(dat.logos), note))

    def comm_send(self):
        if not self.comm_available():
            return
        try:
            payload = (parse_payload(self.comm_cfg.get("send_prefix", "")) + self.dat.to_bytes()
                       + parse_payload(self.comm_cfg.get("send_suffix", "")))
        except Exception as ex:
            messagebox.showerror("설정 오류", str(ex))
            return
        if not messagebox.askyesno("송신 확인", "현재 편집 중인 로고 파일(%d바이트)을 %s 포트로 보냅니다.\n"
                                   "컨트롤러의 로고 데이터가 바뀔 수 있습니다. 계속할까요?"
                                   % (len(payload), self.comm_cfg["port"])):
            return
        if not self.comm_claim():
            return
        self.run_comm_job("컨트롤러로 로고 파일 보내는 중",
                          lambda cfg, stop, report: comm_send_job(cfg, stop, report, payload),
                          lambda n, cancelled: messagebox.showinfo(
                              "송신", "%d바이트를 보냈습니다.%s" % (n, " (취소됨)" if cancelled else "")))

    def comm_monitor(self):
        if self.monitor:
            self.monitor.win.lift()
            return
        self.monitor = CommMonitor(self)


class App(CommMixin, FinderMixin, PJ1Mixin):
    def __init__(self, root, path=None):
        self.root = root
        self.dat = DatFile()
        self.path = None
        self.dirty = False
        self.sel = 0
        self.cs = 16           # 칸 크기(px)
        self.clip = None
        self.undo_stack = []
        self.cells = []
        self.paint_val = 1
        self.comm_cfg = load_settings()
        self.comm_busy = False
        self.monitor = None
        self.finder = None
        self.build_menu()
        self.build_ui()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Control-s>", lambda e: self.save())
        root.bind("<Control-o>", lambda e: self.open_file())
        root.bind("<Control-f>", lambda e: self.find_logo_dialog())
        root.bind("<Control-z>", lambda e: self.undo())
        root.bind("<Control-c>", lambda e: self.copy_logo())
        root.bind("<Control-v>", lambda e: self.paste_logo())
        self.refresh_list()
        self.select(0)
        self.update_title()
        if path:
            self.load(path)
        else:
            self.status.config(text="새 파일입니다. [파일 > 열기] 또는 [파일 > 로고 파일 자동 찾기]로 불러오세요.")

    # ---------------- UI 구성 ----------------
    def build_menu(self):
        m = tk.Menu(self.root)
        f = tk.Menu(m, tearoff=0)
        f.add_command(label="로고 파일 자동 찾기(USB/폴더 검색)...  Ctrl+F", command=self.find_logo_dialog)
        f.add_command(label="열기...  Ctrl+O", command=self.open_file)
        f.add_command(label="저장  Ctrl+S", command=self.save)
        f.add_command(label="다른 이름으로 저장...", command=self.save_as)
        f.add_separator()
        f.add_command(label="파일 제목(헤더) 변경...", command=self.edit_title)
        f.add_separator()
        f.add_command(label="종료", command=self.on_close)
        m.add_cascade(label="파일", menu=f)

        s = tk.Menu(m, tearoff=0)
        s.add_command(label="선택 로고를 이미지(BMP/PNG)로 저장...", command=self.export_image)
        s.add_command(label="전체 로고를 폴더에 개별 파일(.lgo + .bmp)로 저장...", command=self.export_all)
        s.add_command(label="번호 범위만 골라 새 DAT로 분할 저장...", command=self.split_dat)
        m.add_cascade(label="내보내기/분할", menu=s)

        i = tk.Menu(m, tearoff=0)
        i.add_command(label="개별 로고 파일(.lgo)을 현재 슬롯에 가져오기...", command=self.import_lgo)
        i.add_command(label="다른 DAT에서 로고 가져오기(병합)...", command=self.import_from_dat)
        i.add_command(label="이미지 파일로 로고 만들기 (글자 크기 선택)...", command=self.import_image)
        i.add_command(label="글자로 로고 만들기 (@1~@5, @8 크기)...", command=self.text_logo_dialog)
        m.add_cascade(label="가져오기/병합", menu=i)
        c = tk.Menu(m, tearoff=0)
        c.add_command(label="통신 설정...", command=self.comm_settings)
        c.add_separator()
        c.add_command(label="선택한 로고를 컨트롤러에 등록(외자 송신)...", command=self.pj1_register_selected)
        c.add_command(label="여러 로고를 컨트롤러에 일괄 등록(번호 범위)...", command=self.pj1_register_range)
        c.add_command(label="마킹 문구 송신 (@8 로고 지정)...", command=self.pj1_print_dialog)
        c.add_command(label="컨트롤러 상태 확인", command=self.pj1_status)
        c.add_separator()
        c.add_command(label="통신 모니터(송수신 확인)...", command=self.comm_monitor)
        m.add_cascade(label="RS232 통신", menu=c)
        self.root.config(menu=m)

    def build_ui(self):
        left = tk.Frame(self.root)
        left.pack(side="left", fill="y", padx=4, pady=4)
        tk.Label(left, text="외자(로고) 목록  No.0~99").pack(anchor="w")
        lf = tk.Frame(left)
        lf.pack(fill="y", expand=True)
        sb = tk.Scrollbar(lf)
        sb.pack(side="right", fill="y")
        self.listbox = tk.Listbox(lf, width=38, height=30, exportselection=False,
                                  yscrollcommand=sb.set, font=("Malgun Gothic", 10))
        self.listbox.pack(side="left", fill="y")
        sb.config(command=self.listbox.yview)
        self.listbox.bind("<<ListboxSelect>>", self.on_list_select)

        right = tk.Frame(self.root)
        right.pack(side="left", fill="both", expand=True, padx=4, pady=4)

        bar1 = tk.Frame(right)
        bar1.pack(fill="x")
        for text, cmd in [("이름 변경", self.rename), ("폭(열 수) 변경", self.change_width),
                          ("전체 지우기", self.clear_dots), ("슬롯 비우기", self.blank_slot),
                          ("글자로 로고 만들기", self.text_logo_dialog),
                          ("복사", self.copy_logo), ("붙여넣기", self.paste_logo),
                          ("▲ 슬롯 위로", lambda: self.move_slot(-1)),
                          ("▼ 슬롯 아래로", lambda: self.move_slot(1)),
                          ("되돌리기", self.undo)]:
            tk.Button(bar1, text=text, command=cmd).pack(side="left", padx=1, pady=1)

        bar2 = tk.Frame(right)
        bar2.pack(fill="x")
        for text, cmd in [("좌우 반전", lambda: self.transform("flip_lr")),
                          ("상하 반전", lambda: self.transform("flip_ud")),
                          ("흑백 반전", lambda: self.transform("invert")),
                          ("← 한 칸", lambda: self.transform("left")),
                          ("→ 한 칸", lambda: self.transform("right")),
                          ("↑ 한 칸", lambda: self.transform("up")),
                          ("↓ 한 칸", lambda: self.transform("down"))]:
            tk.Button(bar2, text=text, command=cmd).pack(side="left", padx=1, pady=1)
        tk.Label(bar2, text="  칸 크기").pack(side="left")
        self.zoom = tk.Scale(bar2, from_=6, to=28, orient="horizontal", length=120,
                             command=self.on_zoom)
        self.zoom.set(self.cs)
        self.zoom.pack(side="left")

        self.status = tk.Label(right, anchor="w", text="")
        self.status.pack(fill="x")

        cf = tk.Frame(right)
        cf.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(cf, bg="#f4f4f4", height=16 * 28 + 30)
        hs = tk.Scrollbar(cf, orient="horizontal", command=self.canvas.xview)
        self.canvas.config(xscrollcommand=hs.set)
        self.canvas.pack(side="top", fill="both", expand=True)
        hs.pack(side="top", fill="x")
        self.canvas.bind("<Button-1>", lambda e: self.on_press(e, False))
        self.canvas.bind("<B1-Motion>", lambda e: self.on_drag(e))
        self.canvas.bind("<Button-3>", lambda e: self.on_press(e, True))
        self.canvas.bind("<B3-Motion>", lambda e: self.on_drag(e))

        tk.Label(right, text="실제 비율 미리보기 (점=검정)", anchor="w").pack(fill="x")
        self.preview = tk.Canvas(right, bg="white", height=16 * 3 + 6)
        self.preview.pack(fill="x")
        tk.Label(right, anchor="w", fg="#555",
                 text="왼쪽 클릭: 점 찍기/지우기(드래그 가능) · 오른쪽 클릭: 지우기 · Ctrl+Z: 되돌리기").pack(fill="x")

    # ---------------- 상태/목록 ----------------
    def cur(self):
        return self.dat.logos[self.sel]

    def update_title(self):
        name = os.path.basename(self.path) if self.path else "(새 파일)"
        self.root.title("PJ-1B 로고 편집기 - %s%s" % (name, " *" if self.dirty else ""))

    def mark_dirty(self):
        if not self.dirty:
            self.dirty = True
            self.update_title()

    def item_text(self, i):
        lg = self.dat.logos[i]
        return "No.%02d | %s (%d열)" % (i, lg.name if not lg.is_blank() or lg.name else EMPTY_LABEL, lg.width)

    def refresh_list(self):
        y = self.listbox.yview()[0]
        self.listbox.delete(0, "end")
        for i in range(len(self.dat.logos)):
            self.listbox.insert("end", self.item_text(i))
        self.listbox.yview_moveto(y)
        if self.dat.logos:
            self.listbox.selection_clear(0, "end")
            self.listbox.selection_set(self.sel)

    def refresh_item(self):
        self.listbox.delete(self.sel)
        self.listbox.insert(self.sel, self.item_text(self.sel))
        self.listbox.selection_set(self.sel)

    def on_list_select(self, _e=None):
        s = self.listbox.curselection()
        if s:
            self.select(s[0])

    def select(self, idx):
        if not self.dat.logos:
            return
        self.sel = max(0, min(idx, len(self.dat.logos) - 1))
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(self.sel)
        self.listbox.see(self.sel)
        self.redraw()

    # ---------------- 그리기 ----------------
    def on_zoom(self, v):
        self.cs = int(v)
        self.redraw()

    def redraw(self):
        c = self.canvas
        c.delete("all")
        lg = self.cur()
        w, cs, oy = lg.width, self.cs, 16
        cols = lg.cols()
        self.cells = []
        for x in range(w):
            if x % 8 == 0:
                c.create_text(x * cs + 2, 8, text=str(x + 1), anchor="w", font=("Arial", 8), fill="#555")
            col = []
            for y in range(ROWS):
                on = (cols[x] >> bit_of_row(y)) & 1
                col.append(c.create_rectangle(x * cs, oy + y * cs, (x + 1) * cs, oy + (y + 1) * cs,
                                              fill="black" if on else "white", outline="#c8c8c8"))
            self.cells.append(col)
        if w == 0:
            c.create_text(10, 40, anchor="w", fill="#a00",
                          text="빈 슬롯입니다. '폭(열 수) 변경'으로 열 수를 정하면 편집할 수 있습니다.")
        c.config(scrollregion=(0, 0, max(w * cs, 1) + 4, oy + ROWS * cs + 4))
        self.status.config(text="No.%d · 이름: %s · %d열 × 16도트" % (self.sel, lg.name or "(없음)", w))
        self.draw_preview()

    def draw_preview(self):
        p = self.preview
        p.delete("all")
        lg = self.cur()
        s = 3
        rows = lg.rows()
        for y in range(ROWS):
            for x in range(lg.width):
                if rows[y][x]:
                    p.create_rectangle(x * s + 3, y * s + 3, (x + 1) * s + 3, (y + 1) * s + 3,
                                       fill="black", outline="")

    # ---------------- 마우스 편집 ----------------
    def pos(self, e):
        cx, cy = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        x, y = int(cx // self.cs), int((cy - 16) // self.cs)
        if 0 <= x < self.cur().width and 0 <= y < ROWS:
            return x, y
        return None

    def push_undo(self):
        self.undo_stack.append((self.sel, bytes(self.cur().raw)))
        del self.undo_stack[:-100]

    def on_press(self, e, erase):
        p = self.pos(e)
        if not p:
            return
        self.push_undo()
        lg = self.cur()
        self.paint_val = 0 if erase else (0 if lg.get(*p) else 1)
        self.paint(*p)

    def on_drag(self, e):
        p = self.pos(e)
        if p:
            self.paint(*p)

    def paint(self, x, y):
        lg = self.cur()
        if lg.get(x, y) != self.paint_val:
            lg.set(x, y, self.paint_val)
            self.canvas.itemconfig(self.cells[x][y], fill="black" if self.paint_val else "white")
            self.draw_preview()
            self.mark_dirty()

    def undo(self):
        if not self.undo_stack:
            return
        idx, raw = self.undo_stack.pop()
        self.dat.logos[idx] = Logo(raw)
        self.sel = idx
        self.refresh_list()
        self.select(idx)
        self.mark_dirty()

    # ---------------- 편집 명령 ----------------
    def edit_apply(self, fn):
        self.push_undo()
        fn(self.cur())
        self.mark_dirty()
        self.refresh_item()
        self.redraw()

    def rename(self):
        s = simpledialog.askstring("이름 변경", "로고 이름 (한글 1자=2바이트, 최대 39바이트)",
                                   initialvalue=self.cur().name, parent=self.root)
        if s is None:
            return
        try:
            self.edit_apply(lambda lg: lg.set_name(s))
        except (ValueError, UnicodeEncodeError) as ex:
            self.undo_stack.pop()
            messagebox.showerror("이름 오류", str(ex))

    def edit_title(self):
        s = simpledialog.askstring("파일 제목", "헤더에 저장된 제목", initialvalue=self.dat.title,
                                   parent=self.root)
        if s is None:
            return
        try:
            self.dat.set_title(s)
            self.mark_dirty()
        except (ValueError, UnicodeEncodeError) as ex:
            messagebox.showerror("제목 오류", str(ex))

    def change_width(self):
        lg = self.cur()
        n = simpledialog.askinteger("폭 변경", "열 수 (0~%d)\n늘리면 오른쪽에 빈 열이 붙고, 줄이면 오른쪽이 잘립니다." % MAX_COLS,
                                    initialvalue=lg.width, minvalue=0, maxvalue=MAX_COLS, parent=self.root)
        if n is None:
            return

        def fn(l):
            cols = l.cols()
            l.set_cols(cols[:n] + [0] * max(0, n - len(cols)))
        self.edit_apply(fn)

    def clear_dots(self):
        self.edit_apply(lambda lg: lg.set_cols([0] * lg.width))

    def blank_slot(self):
        if messagebox.askyesno("슬롯 비우기", "No.%d의 이름과 도트를 모두 지울까요?" % self.sel):
            self.edit_apply(lambda lg: lg.clear_all())

    def copy_logo(self):
        self.clip = self.cur().copy()
        self.status.config(text="No.%d 복사됨" % self.sel)

    def paste_logo(self):
        if not self.clip:
            return

        def fn(lg):
            lg.raw[NAME_OFF:] = self.clip.raw[NAME_OFF:]
        self.edit_apply(fn)

    def move_slot(self, d):
        j = self.sel + d
        if not 0 <= j < len(self.dat.logos):
            return
        L = self.dat.logos
        L[self.sel], L[j] = L[j], L[self.sel]
        self.undo_stack.clear()
        self.sel = j
        self.mark_dirty()
        self.refresh_list()
        self.select(j)

    def transform(self, kind):
        def fn(lg):
            cols = lg.cols()
            if kind == "flip_lr":
                cols = cols[::-1]
            elif kind == "flip_ud":
                cols = [bits_to_col(col_to_bits(c)[::-1]) for c in cols]
            elif kind == "invert":
                cols = [(~c) & 0xFFFF for c in cols]
            elif kind == "left":
                cols = cols[1:] + [0]
            elif kind == "right":
                cols = [0] + cols[:-1]
            elif kind == "up":
                cols = [bits_to_col(col_to_bits(c)[1:] + [0]) for c in cols]
            elif kind == "down":
                cols = [bits_to_col([0] + col_to_bits(c)[:-1]) for c in cols]
            lg.set_cols(cols)
        self.edit_apply(fn)

    # ---------------- 파일 열기/저장 ----------------
    def confirm_discard(self):
        if not self.dirty:
            return True
        r = messagebox.askyesnocancel("저장 확인", "변경 내용을 저장할까요?")
        if r is None:
            return False
        if r:
            return self.save()
        return True

    def open_file(self):
        if not self.confirm_discard():
            return
        p = filedialog.askopenfilename(title="로고 DAT 파일 열기",
                                       filetypes=[("DAT 파일", "*.dat"), ("모든 파일", "*.*")])
        if p:
            self.load(p)

    def load(self, p):
        try:
            self.dat = DatFile.load(p)
        except Exception as ex:
            messagebox.showerror("열기 실패", str(ex))
            return
        self.path = p
        self.dirty = False
        self.undo_stack.clear()
        self.sel = 0
        self.refresh_list()
        self.select(0)
        self.update_title()

    def save(self):
        if not self.path:
            return self.save_as()
        return self.write(self.path)

    def save_as(self):
        p = filedialog.asksaveasfilename(title="다른 이름으로 저장", defaultextension=".dat",
                                         filetypes=[("DAT 파일", "*.dat")])
        return self.write(p) if p else False

    def write(self, p):
        try:
            if os.path.exists(p) and not os.path.exists(p + ".bak"):
                shutil.copy2(p, p + ".bak")  # 최초 저장 시 원본 백업
            self.dat.save(p)
        except Exception as ex:
            messagebox.showerror("저장 실패", str(ex))
            return False
        self.path = p
        self.dirty = False
        self.update_title()
        self.status.config(text="저장했습니다: %s (원본은 .bak으로 보관)" % p)
        return True

    def on_close(self):
        if self.confirm_discard():
            if self.monitor:
                self.monitor.disconnect()
            self.root.destroy()

    # ---------------- 내보내기/분할 ----------------
    def export_image(self):
        lg = self.cur()
        if lg.is_blank():
            messagebox.showinfo("알림", "빈 슬롯입니다.")
            return
        types = [("BMP", "*.bmp")] + ([("PNG", "*.png")] if HAS_PIL else [])
        p = filedialog.asksaveasfilename(defaultextension=".bmp", filetypes=types,
                                         initialfile="%02d_%s" % (self.sel, safe_filename(lg.name)))
        if not p:
            return
        rows = lg.rows()
        if p.lower().endswith(".png") and HAS_PIL:
            sc = 8
            img = Image.new("L", (lg.width * sc, ROWS * sc), 255)
            px = img.load()
            for y in range(ROWS * sc):
                for x in range(lg.width * sc):
                    if rows[y // sc][x // sc]:
                        px[x, y] = 0
            img.save(p)
        else:
            with open(p, "wb") as f:
                f.write(make_bmp(rows, 8))

    def export_all(self):
        d = filedialog.askdirectory(title="내보낼 폴더 선택")
        if not d:
            return
        n = 0
        for i, lg in enumerate(self.dat.logos):
            if lg.is_blank():
                continue
            base = os.path.join(d, "%02d_%s" % (i, safe_filename(lg.name)))
            with open(base + ".lgo", "wb") as f:
                f.write(bytes(lg.raw))
            with open(base + ".bmp", "wb") as f:
                f.write(make_bmp(lg.rows(), 8))
            n += 1
        messagebox.showinfo("완료", "%d개 로고를 저장했습니다.\n(.lgo = 로고 원본 레코드, .bmp = 확인용 그림)" % n)

    def split_dat(self):
        s = simpledialog.askstring("분할", "새 DAT에 담을 외자 No. (예: 1-20, 30, 40-55)\n"
                                   "선택한 로고만 원래 번호 그대로 담기고 나머지는 빈 칸이 됩니다.\n"
                                   "(No.0의 제목은 항상 복사됩니다)", parent=self.root)
        if not s:
            return
        try:
            nums = parse_range(s, len(self.dat.logos))
        except ValueError as ex:
            messagebox.showerror("범위 오류", str(ex))
            return
        p = filedialog.asksaveasfilename(title="분할 DAT 저장", defaultextension=".dat",
                                         filetypes=[("DAT 파일", "*.dat")])
        if not p:
            return
        new = DatFile(len(self.dat.logos))
        new.logos[0] = self.dat.logos[0].copy()
        for n in nums:
            new.logos[n] = self.dat.logos[n].copy()
        new.save(p)
        messagebox.showinfo("완료", "%d개 로고를 담은 DAT를 저장했습니다." % len(nums))

    # ---------------- 가져오기/병합 ----------------
    def import_lgo(self):
        p = filedialog.askopenfilename(filetypes=[("로고 파일", "*.lgo"), ("모든 파일", "*.*")])
        if not p:
            return
        with open(p, "rb") as f:
            raw = f.read()
        if len(raw) != REC_SIZE:
            messagebox.showerror("오류", "302바이트 로고 레코드 파일이 아닙니다.")
            return

        def fn(lg):
            lg.raw[NAME_OFF:] = raw[NAME_OFF:]
        self.edit_apply(fn)

    def import_from_dat(self):
        p = filedialog.askopenfilename(title="가져올 DAT 선택", filetypes=[("DAT 파일", "*.dat")])
        if not p:
            return
        try:
            src = DatFile.load(p)
        except Exception as ex:
            messagebox.showerror("열기 실패", str(ex))
            return
        s = simpledialog.askstring("가져오기", "가져올 슬롯 번호 (원본 DAT 기준, 예: 1-5, 9)\n"
                                   "현재 선택한 No.%d 부터 차례로 덮어씁니다." % self.sel,
                                   parent=self.root)
        if not s:
            return
        try:
            nums = parse_range(s, len(src.logos))
        except ValueError as ex:
            messagebox.showerror("범위 오류", str(ex))
            return
        if self.sel + len(nums) > len(self.dat.logos):
            messagebox.showerror("오류", "번호가 모자랍니다. (99를 넘어갑니다)")
            return
        if not messagebox.askyesno("확인", "No.%d ~ No.%d 를 덮어씁니다. 계속할까요?"
                                   % (self.sel, self.sel + len(nums) - 1)):
            return
        for k, n in enumerate(nums):
            self.dat.logos[self.sel + k] = src.logos[n].copy()
        self.undo_stack.clear()
        self.mark_dirty()
        self.refresh_list()
        self.select(self.sel)

    def import_image(self):
        if not HAS_PIL:
            messagebox.showinfo("Pillow 필요", "이미지 가져오기는 Pillow가 필요합니다.\n명령 프롬프트에서: pip install pillow")
            return
        p = filedialog.askopenfilename(filetypes=[("이미지", "*.png *.bmp *.jpg *.jpeg *.gif"), ("모든 파일", "*.*")])
        if not p:
            return
        try:
            img = Image.open(p)
            img.load()
        except Exception as ex:
            messagebox.showerror("이미지 오류", str(ex))
            return
        self.image_logo_dialog(img, p)

    def image_logo_dialog(self, img, path):
        """이미지를 글자 크기(@1~@5, @8)를 골라 현재 슬롯의 로고로 만든다."""
        cfg = self.comm_cfg
        win = tk.Toplevel(self.root)
        win.title("이미지로 로고 만들기 — No.%d" % self.sel)
        win.transient(self.root)
        st = {"img": img, "path": path}
        size_var = tk.StringVar(value=cfg.get("img_size", "@5"))
        valign_var = tk.StringVar(value=cfg.get("img_valign", "middle"))
        thr_var = tk.IntVar(value=int(cfg.get("img_thr", 128)))
        dark_var = tk.BooleanVar(value=bool(cfg.get("img_dark", True)))
        crop_var = tk.BooleanVar(value=bool(cfg.get("img_crop", True)))
        wmode_var = tk.StringVar(value="auto")
        wval_var = tk.IntVar(value=int(cfg.get("img_width", 24)))
        info = tk.Label(win, anchor="w", fg="#555", justify="left")
        cv = tk.Canvas(win, bg="white", height=16 * 6 + 8, width=780)
        st["cols"] = []

        tk.Label(win, text="이미지").grid(row=0, column=0, padx=8, pady=6, sticky="e")
        name_lbl = tk.Label(win, text=os.path.basename(path), anchor="w")
        name_lbl.grid(row=0, column=1, columnspan=3, sticky="w")
        sz = tk.LabelFrame(win, text="글자 크기 (컨트롤러 명령과 동일) — 로고의 세로 도트 수")
        sz.grid(row=1, column=0, columnspan=4, padx=8, pady=4, sticky="ew")

        def draw(cols):
            cv.delete("all")
            s = 6
            for x, c in enumerate(cols):
                for y in range(ROWS):
                    if (c >> bit_of_row(y)) & 1:
                        cv.create_rectangle(x * s + 4, y * s + 4, (x + 1) * s + 3, (y + 1) * s + 3, fill="black", outline="")

        def width_value():
            if wmode_var.get() != "manual":
                return None
            try:
                return max(1, min(MAX_COLS, int(wval_var.get())))
            except Exception:
                return None

        def update(_e=None):
            try:
                cols, h, w = image_to_cols(st["img"], size_var.get(), width_value(), valign_var.get(),
                                           thr_var.get(), dark_var.get(), crop_var.get())
            except Exception as ex:
                st["cols"] = []
                draw([])
                info.config(text=str(ex))
                return
            st["cols"] = cols
            draw(cols)
            name, hh, ww = TEXT_SIZE_MAP[size_var.get()]
            info.config(text="결과: 가로 %d열 × 세로 %d도트   (%s %s%s)" % (
                w, h, size_var.get(), name, "  ※ 128열에 맞춰 전체를 줄였습니다" if (width_value() is None and h < hh) else ""))

        for r, (code, name, h, w) in enumerate(TEXT_SIZES):
            label = "%s  %-6s  세로 %d" % (code, name, h)
            tk.Radiobutton(sz, text=label, variable=size_var, value=code, command=update).grid(
                row=r // 3, column=r % 3, sticky="w", padx=10)
        tk.Label(win, text="가로 크기").grid(row=2, column=0, padx=8, sticky="e")
        wf = tk.Frame(win)
        wf.grid(row=2, column=1, columnspan=3, sticky="w")
        tk.Radiobutton(wf, text="원본 비율 유지(자동)", variable=wmode_var, value="auto", command=update).pack(side="left")
        tk.Radiobutton(wf, text="직접 지정(열)", variable=wmode_var, value="manual", command=update).pack(side="left", padx=(12, 0))
        tk.Spinbox(wf, from_=1, to=MAX_COLS, width=5, textvariable=wval_var, command=update).pack(side="left")
        tk.Label(win, text="세로 위치").grid(row=3, column=0, padx=8, sticky="e")
        vf = tk.Frame(win)
        vf.grid(row=3, column=1, columnspan=3, sticky="w")
        for v, t in (("top", "위"), ("middle", "가운데"), ("bottom", "아래")):
            tk.Radiobutton(vf, text=t, variable=valign_var, value=v, command=update).pack(side="left")
        tk.Checkbutton(vf, text="  어두운 부분을 도트로", variable=dark_var, command=update).pack(side="left")
        tk.Checkbutton(vf, text="  바깥 여백 자동 제거", variable=crop_var, command=update).pack(side="left")
        tk.Label(vf, text="   진하기 기준").pack(side="left")
        tk.Scale(vf, from_=30, to=230, orient="horizontal", length=130, variable=thr_var, command=lambda v: update()).pack(side="left")
        info.grid(row=4, column=0, columnspan=4, padx=8, pady=2, sticky="w")
        cv.grid(row=5, column=0, columnspan=4, padx=8, pady=4)

        def pick_other():
            p = filedialog.askopenfilename(parent=win, filetypes=[("이미지", "*.png *.bmp *.jpg *.jpeg *.gif"), ("모든 파일", "*.*")])
            if not p:
                return
            try:
                im = Image.open(p)
                im.load()
            except Exception as ex:
                messagebox.showerror("이미지 오류", str(ex), parent=win)
                return
            st["img"], st["path"] = im, p
            name_lbl.config(text=os.path.basename(p))
            update()

        def apply():
            update()
            cols = st["cols"]
            if not cols:
                messagebox.showinfo("알림", "만들어진 로고가 없습니다. 설정을 조절해 보세요.", parent=win)
                return
            if not self.cur().is_blank() and not messagebox.askyesno(
                    "덮어쓰기", "No.%d 에 이미 로고가 있습니다. 덮어쓸까요?" % self.sel, parent=win):
                return
            cfg.update(img_size=size_var.get(), img_valign=valign_var.get(), img_thr=thr_var.get(),
                       img_dark=bool(dark_var.get()), img_crop=bool(crop_var.get()),
                       img_width=int(wval_var.get() or 24) if str(wval_var.get()).isdigit() else 24)
            save_settings(cfg)
            stem = os.path.splitext(os.path.basename(st["path"]))[0]

            def fn(lg):
                lg.set_cols(cols)
                if not lg.name:
                    try:
                        lg.set_name(stem)
                    except (ValueError, UnicodeEncodeError):
                        pass
            self.edit_apply(fn)
            win.destroy()
        bar = tk.Frame(win)
        bar.grid(row=6, column=0, columnspan=4, pady=8)
        tk.Button(bar, text="다른 이미지 선택...", command=pick_other).pack(side="left", padx=4)
        tk.Button(bar, text="현재 슬롯에 적용", width=16, command=apply).pack(side="left", padx=4)
        tk.Button(bar, text="닫기", width=8, command=win.destroy).pack(side="left", padx=4)
        update()

    def text_logo_dialog(self):
        """글자를 컨트롤러 글자 크기(@1~@5, @8)에 맞춰 현재 슬롯의 로고로 만든다."""
        if not HAS_PIL:
            messagebox.showinfo("Pillow 필요", "글자로 로고 만들기는 Pillow가 필요합니다.\n명령 프롬프트에서: pip install pillow")
            return
        cfg = self.comm_cfg
        win = tk.Toplevel(self.root)
        win.title("글자로 로고 만들기 — No.%d" % self.sel)
        win.transient(self.root)
        st = {"cols": [], "font": cfg.get("font_path") or find_font()}
        text_var = tk.StringVar(value="")
        size_var = tk.StringVar(value=cfg.get("text_size", "@4"))
        valign_var = tk.StringVar(value=cfg.get("text_valign", "middle"))
        thr_var = tk.IntVar(value=int(cfg.get("text_thr", 170)))
        gap_var = tk.IntVar(value=int(cfg.get("text_gap", 2)))
        tk.Label(win, text="만들 글자").grid(row=0, column=0, padx=8, pady=6, sticky="e")
        ent = tk.Entry(win, textvariable=text_var, width=40)
        ent.grid(row=0, column=1, columnspan=3, padx=4, sticky="w")
        sz = tk.LabelFrame(win, text="글자 크기 (컨트롤러 명령과 동일)")
        sz.grid(row=1, column=0, columnspan=4, padx=8, pady=4, sticky="ew")
        info = tk.Label(win, anchor="w", fg="#555", justify="left")
        cv = tk.Canvas(win, bg="white", height=16 * 6 + 8, width=780)

        def draw(cols):
            cv.delete("all")
            s = 6
            for x, c in enumerate(cols):
                for y in range(ROWS):
                    if (c >> bit_of_row(y)) & 1:
                        cv.create_rectangle(x * s + 4, y * s + 4, (x + 1) * s + 3, (y + 1) * s + 3, fill="black", outline="")

        def update(_e=None):
            txt = text_var.get()
            st["cols"] = []
            if not txt.strip():
                draw([])
                info.config(text="글자를 입력하면 미리보기가 나타납니다.  글꼴: %s" % (os.path.basename(st["font"] or "") or "없음"))
                return
            try:
                cols, trunc = render_text_cols(txt, size_var.get(), st["font"], valign_var.get(), thr_var.get(), gap_var.get())
            except Exception as ex:
                draw([])
                info.config(text=str(ex))
                return
            st["cols"] = cols
            draw(cols)
            name, h, w = TEXT_SIZE_MAP[size_var.get()]
            note = ""
            if trunc:
                note = "  ※ 128열을 넘어 글자를 줄이거나 잘랐습니다."
            info.config(text="%d열 × 16도트  (%s %s)%s  글꼴: %s" % (len(cols), size_var.get(), name, note,
                                                                 os.path.basename(st["font"] or "")))
        for r, (code, name, h, w) in enumerate(TEXT_SIZES):
            label = "%s  %-6s  %d × %s" % (code, name, h, w if w else "(최대 %d)" % MAX_COLS)
            tk.Radiobutton(sz, text=label, variable=size_var, value=code, command=update).grid(
                row=r // 3, column=r % 3, sticky="w", padx=10)
        tk.Label(win, text="세로 위치").grid(row=2, column=0, padx=8, sticky="e")
        va = tk.Frame(win)
        va.grid(row=2, column=1, columnspan=3, sticky="w")
        for v, t in (("top", "위"), ("middle", "가운데"), ("bottom", "아래")):
            tk.Radiobutton(va, text=t, variable=valign_var, value=v, command=update).pack(side="left")
        tk.Label(va, text="     진하기(작을수록 얇게)").pack(side="left")
        tk.Scale(va, from_=80, to=220, orient="horizontal", length=140, variable=thr_var, command=lambda v: update()).pack(side="left")
        tk.Label(va, text="     글자 간격(열)").pack(side="left")
        tk.Scale(va, from_=0, to=6, orient="horizontal", length=100, variable=gap_var, command=lambda v: update()).pack(side="left")
        info.grid(row=3, column=0, columnspan=4, padx=8, pady=2, sticky="w")
        cv.grid(row=4, column=0, columnspan=4, padx=8, pady=4)

        def pick_font():
            p = filedialog.askopenfilename(parent=win, title="글꼴 파일 선택", filetypes=[("글꼴", "*.ttf *.ttc *.otf")])
            if p:
                st["font"] = p
                cfg["font_path"] = p
                update()

        def apply():
            update()
            cols = st["cols"]
            if not cols:
                messagebox.showinfo("알림", "만들어진 로고가 없습니다. 글자를 입력하세요.", parent=win)
                return
            if not self.cur().is_blank() and not messagebox.askyesno(
                    "덮어쓰기", "No.%d 에 이미 로고가 있습니다. 덮어쓸까요?" % self.sel, parent=win):
                return
            txt = text_var.get().strip()
            cfg.update(text_size=size_var.get(), text_valign=valign_var.get(), text_thr=thr_var.get(), text_gap=gap_var.get())
            save_settings(cfg)

            def fn(lg):
                lg.set_cols(cols)
                if not lg.name:
                    try:
                        lg.set_name(txt)
                    except (ValueError, UnicodeEncodeError):
                        pass
            self.edit_apply(fn)
            win.destroy()
        bar = tk.Frame(win)
        bar.grid(row=5, column=0, columnspan=4, pady=8)
        tk.Button(bar, text="글꼴 선택...", command=pick_font).pack(side="left", padx=4)
        tk.Button(bar, text="현재 슬롯에 적용", width=16, command=apply).pack(side="left", padx=4)
        tk.Button(bar, text="닫기", width=8, command=win.destroy).pack(side="left", padx=4)
        ent.bind("<KeyRelease>", update)
        update()

    def text_to_logo(self):
        if not HAS_PIL:
            messagebox.showinfo("Pillow 필요", "텍스트 로고 만들기는 Pillow가 필요합니다.\n명령 프롬프트에서: pip install pillow")
            return
        text = simpledialog.askstring("텍스트 로고", "만들 글자", parent=self.root)
        if not text:
            return
        size = simpledialog.askinteger("글자 크기", "글자 크기(px, 높이 16 안에 들어오게 8~16 권장)",
                                       initialvalue=14, minvalue=6, maxvalue=16, parent=self.root)
        if not size:
            return
        font_path = None
        for cand in ["C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/gulim.ttc",
                     "C:/Windows/Fonts/batang.ttc", "/usr/share/fonts/truetype/nanum/NanumGothic.ttf"]:
            if os.path.exists(cand):
                font_path = cand
                break
        if not font_path:
            font_path = filedialog.askopenfilename(title="글꼴 파일(.ttf) 선택", filetypes=[("글꼴", "*.ttf *.ttc *.otf")])
            if not font_path:
                return
        try:
            font = ImageFont.truetype(font_path, size)
            wpx = int(font.getlength(text)) + 4
            img = Image.new("L", (wpx, ROWS), 255)
            dr = ImageDraw.Draw(img)
            try:
                dr.text((1, ROWS // 2), text, font=font, fill=0, anchor="lm")
            except TypeError:
                dr.text((1, 1), text, font=font, fill=0)
            px = img.load()
            cols = []
            for x in range(wpx):
                c = 0
                for y in range(ROWS):
                    if px[x, y] < 128:
                        c |= 1 << bit_of_row(y)
                cols.append(c)
            while cols and cols[0] == 0:
                cols.pop(0)
            while cols and cols[-1] == 0:
                cols.pop()
        except Exception as ex:
            messagebox.showerror("글꼴 오류", str(ex))
            return
        if not cols:
            messagebox.showinfo("알림", "그려진 도트가 없습니다.")
            return
        if len(cols) > MAX_COLS:
            messagebox.showwarning("알림", "폭이 %d열을 넘어 오른쪽을 잘랐습니다." % MAX_COLS)

        def fn(lg):
            lg.set_cols(cols)
            if not lg.name:
                try:
                    lg.set_name(text)
                except (ValueError, UnicodeEncodeError):
                    pass
        self.edit_apply(fn)


def main():
    if tk is None:
        print("tkinter를 사용할 수 없습니다. Python을 python.org 설치본으로 다시 설치하세요.")
        return
    root = tk.Tk()
    root.geometry("1200x720")
    App(root, sys.argv[1] if len(sys.argv) > 1 else None)
    root.mainloop()


if __name__ == "__main__":
    main()
