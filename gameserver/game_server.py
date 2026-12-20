#!/usr/bin/env python3
"""JBattler game server.

Runs the arcade game on this server with the FBNeo libretro core and streams
it to visitors' browsers: H.264 video and Opus audio over a WebSocket. Button
presses come back over the same WebSocket. The game file never leaves this
machine.

One game runs at a time. The first two visitors play (P1, P2); anyone else
who connects watches until a player seat frees up.

Settings (environment variables):
  CORE        path to fbneo_libretro.so
  ROM_DIR     folder with the installed set (current.json + <set>.zip, from the upload page)
  ROM         optional: path to a set zip, overriding ROM_DIR
  PASSWORD    password visitors must send (default "jojo")
  PORT        listen port (default 8765)
  VIDEO_KBPS  H.264 bitrate (default 900)
"""
import asyncio, ctypes, json, os, struct, subprocess, sys, threading, time

import websockets

CORE = os.environ.get("CORE", "./fbneo_libretro.so")
ROM_DIR = os.environ.get("ROM_DIR", "./roms")
ROM = os.environ.get("ROM", "")


def find_rom():
    """The set installed through the upload page (roms/current.json)."""
    if ROM:
        return ROM
    p = os.path.join(ROM_DIR, "current.json")
    while not os.path.exists(p):
        print("waiting for game files (upload them on the admin page)...", flush=True)
        time.sleep(10)
    with open(p) as f:
        return os.path.join(ROM_DIR, json.load(f)["set"] + ".zip")
PASSWORD = os.environ.get("PASSWORD", "jojo")
PORT = int(os.environ.get("PORT", "8765"))
VIDEO_KBPS = int(os.environ.get("VIDEO_KBPS", "900"))

# ---------------------------------------------------------------- libretro
RETRO_ENVIRONMENT_GET_CAN_DUPE = 3
RETRO_ENVIRONMENT_GET_SYSTEM_DIRECTORY = 9
RETRO_ENVIRONMENT_SET_PIXEL_FORMAT = 10
RETRO_ENVIRONMENT_GET_VARIABLE = 15
RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE = 17
RETRO_ENVIRONMENT_GET_SAVE_DIRECTORY = 31
RETRO_ENVIRONMENT_GET_INPUT_BITMASKS = 51 | 0x10000
RETRO_DEVICE_ID_JOYPAD_MASK = 256
PIXFMT_0RGB1555, PIXFMT_XRGB8888, PIXFMT_RGB565 = 0, 1, 2

class GameInfo(ctypes.Structure):
    _fields_ = [("path", ctypes.c_char_p), ("data", ctypes.c_void_p), ("size", ctypes.c_size_t), ("meta", ctypes.c_char_p)]

class GameGeometry(ctypes.Structure):
    _fields_ = [("base_width", ctypes.c_uint), ("base_height", ctypes.c_uint), ("max_width", ctypes.c_uint),
                ("max_height", ctypes.c_uint), ("aspect_ratio", ctypes.c_float)]

class SystemTiming(ctypes.Structure):
    _fields_ = [("fps", ctypes.c_double), ("sample_rate", ctypes.c_double)]

class AVInfo(ctypes.Structure):
    _fields_ = [("geometry", GameGeometry), ("timing", SystemTiming)]

class Variable(ctypes.Structure):
    _fields_ = [("key", ctypes.c_char_p), ("value", ctypes.c_char_p)]

ENV_CB = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_uint, ctypes.c_void_p)
VIDEO_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_size_t)
AUDIO_CB = ctypes.CFUNCTYPE(None, ctypes.c_int16, ctypes.c_int16)
AUDIO_BATCH_CB = ctypes.CFUNCTYPE(ctypes.c_size_t, ctypes.POINTER(ctypes.c_int16), ctypes.c_size_t)
POLL_CB = ctypes.CFUNCTYPE(None)
STATE_CB = ctypes.CFUNCTYPE(ctypes.c_int16, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint)

# Core options: low-latency, fixed region from the set itself.
OPTIONS = {b"fbneo-frameskip": b"0", b"fbneo-cpu-speed-adjust": b"100%", b"fbneo-hiscores": b"disabled",
           b"fbneo-allow-patched-romsets": b"disabled", b"fbneo-sample-interpolation": b"2-point 1st order"}

# Button slots (RetroPad ids). FBNeo maps JoJo as light=Y(1), medium=X(9),
# heavy=A(8), Stand=B(0); coin=Select(2), start=Start(3).
SLOT_COIN, SLOT_START = 2, 3


class Emulator:
    def __init__(self):
        self.lib = ctypes.CDLL(os.path.abspath(CORE))
        self.pixfmt = PIXFMT_0RGB1555
        self.state = [[0] * 16 for _ in range(4)]
        self.frame = None
        self.width = self.height = 0
        self.audio = bytearray()
        self.rom = find_rom()
        here = os.path.abspath(os.path.dirname(self.rom))
        self.sysdir = ctypes.create_string_buffer(here.encode())
        self._keep = []
        self._var_bufs = {}

        def env(cmd, data):
            if cmd == RETRO_ENVIRONMENT_SET_PIXEL_FORMAT:
                self.pixfmt = ctypes.cast(data, ctypes.POINTER(ctypes.c_int)).contents.value
                return True
            if cmd in (RETRO_ENVIRONMENT_GET_SYSTEM_DIRECTORY, RETRO_ENVIRONMENT_GET_SAVE_DIRECTORY):
                ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(self.sysdir)
                return True
            if cmd == RETRO_ENVIRONMENT_GET_CAN_DUPE:
                ctypes.cast(data, ctypes.POINTER(ctypes.c_bool))[0] = True
                return True
            if cmd == RETRO_ENVIRONMENT_GET_VARIABLE:
                var = ctypes.cast(data, ctypes.POINTER(Variable)).contents
                val = OPTIONS.get(var.key)
                if val is None:
                    var.value = None
                    return False
                buf = self._var_bufs.setdefault(var.key, ctypes.create_string_buffer(val))
                var.value = ctypes.cast(buf, ctypes.c_char_p).value
                return True
            if cmd == RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE:
                ctypes.cast(data, ctypes.POINTER(ctypes.c_bool))[0] = False
                return True
            return False

        def video(data, w, h, pitch):
            if not data:
                return  # duplicated frame: keep the last one
            bpp = 4 if self.pixfmt == PIXFMT_XRGB8888 else 2
            raw = ctypes.string_at(data, pitch * h)
            if pitch != w * bpp:
                raw = b"".join(raw[y * pitch: y * pitch + w * bpp] for y in range(h))
            self.frame, self.width, self.height = raw, w, h

        def audio_batch(data, frames):
            self.audio += ctypes.string_at(data, frames * 4)
            return frames

        def audio_one(l, r):
            self.audio += struct.pack("<hh", l, r)

        def poll():
            pass

        def state(port, device, index, sid):
            if port >= 4:
                return 0
            if sid == RETRO_DEVICE_ID_JOYPAD_MASK:
                bits = 0
                for i, v in enumerate(self.state[port]):
                    if v:
                        bits |= 1 << i
                return bits
            return 1 if sid < 16 and self.state[port][sid] else 0

        self._keep = [ENV_CB(env), VIDEO_CB(video), AUDIO_CB(audio_one), AUDIO_BATCH_CB(audio_batch), POLL_CB(poll), STATE_CB(state)]
        L = self.lib
        L.retro_set_environment(self._keep[0])
        L.retro_set_video_refresh(self._keep[1])
        L.retro_set_audio_sample(self._keep[2])
        L.retro_set_audio_sample_batch(self._keep[3])
        L.retro_set_input_poll(self._keep[4])
        L.retro_set_input_state(self._keep[5])
        L.retro_init()
        info = GameInfo(os.path.abspath(self.rom).encode(), None, 0, None)
        L.retro_load_game.restype = ctypes.c_bool
        if not L.retro_load_game(ctypes.byref(info)):
            sys.exit("The core couldn't load " + self.rom + " (wrong file or set name?)")
        av = AVInfo()
        L.retro_get_system_av_info(ctypes.byref(av))
        self.fps = av.timing.fps or 60.0
        self.rate = int(av.timing.sample_rate or 48000)
        print(f"loaded {self.rom}: {av.geometry.base_width}x{av.geometry.base_height} @ {self.fps:.2f} fps, audio {self.rate} Hz", flush=True)

    def run_frame(self):
        self.lib.retro_run()


# ---------------------------------------------------------------- encoders
class VideoEncoder:
    """Raw frames -> H.264 (Annex B, one access unit per frame, IDR every 2 s)."""

    def __init__(self, w, h, pixfmt, fps, on_frame):
        pix = {PIXFMT_XRGB8888: "bgr0", PIXFMT_RGB565: "rgb565le", PIXFMT_0RGB1555: "rgb555le"}[pixfmt]
        self.w, self.h = w, h
        gop = int(round(fps * 2))
        self.p = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", pix, "-s", f"{w}x{h}",
             "-r", f"{fps:.4f}", "-i", "-", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
             "-profile:v", "baseline", "-pix_fmt", "yuv420p", "-g", str(gop), "-bf", "0",
             "-b:v", f"{VIDEO_KBPS}k", "-maxrate", f"{int(VIDEO_KBPS * 1.3)}k", "-bufsize", f"{VIDEO_KBPS // 2}k",
             "-x264-params", "aud=1:repeat-headers=1:sliced-threads=0", "-f", "h264", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        self.on_frame = on_frame
        threading.Thread(target=self._read, daemon=True).start()

    def push(self, raw):
        try:
            self.p.stdin.write(raw)
        except BrokenPipeError:
            pass

    def _read(self):
        buf = b""
        aud = b"\x00\x00\x00\x01\x09"
        while True:
            chunk = self.p.stdout.read(65536)
            if not chunk:
                return
            buf += chunk
            # split on access unit delimiters
            while True:
                i = buf.find(aud, 5)
                if i < 0:
                    break
                au, buf = buf[:i], buf[i:]
                self.on_frame(au, self._is_key(au))

    @staticmethod
    def _is_key(au):
        i = 0
        while True:
            i = au.find(b"\x00\x00\x01", i)
            if i < 0 or i + 3 >= len(au):
                return False
            if au[i + 3] & 0x1F == 5:
                return True
            i += 3


class AudioEncoder:
    """PCM s16le stereo -> Opus packets (from Ogg pages), 20 ms each."""

    def __init__(self, rate, on_packet):
        self.p = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "s16le", "-ar", str(rate), "-ac", "2", "-i", "-",
             "-c:a", "libopus", "-b:a", "64k", "-application", "lowdelay", "-frame_duration", "20",
             "-ar", "48000", "-f", "ogg", "-page_duration", "20000", "-flush_packets", "1", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        self.on_packet = on_packet
        threading.Thread(target=self._read, daemon=True).start()

    def push(self, pcm):
        try:
            self.p.stdin.write(pcm)
        except BrokenPipeError:
            pass

    def _read(self):
        f = self.p.stdout
        pending = b""
        packets_seen = 0

        def readn(n):
            out = b""
            while len(out) < n:
                c = f.read(n - len(out))
                if not c:
                    return None
                out += c
            return out

        while True:
            hdr = readn(27)
            if not hdr or hdr[:4] != b"OggS":
                return
            nseg = hdr[26]
            segs = readn(nseg)
            if segs is None:
                return
            body = readn(sum(segs))
            if body is None:
                return
            pos = 0
            for s in segs:
                pending += body[pos:pos + s]
                pos += s
                if s < 255:
                    packets_seen += 1
                    if packets_seen > 2:  # skip OpusHead / OpusTags
                        self.on_packet(pending)
                    pending = b""


# ---------------------------------------------------------------- server
class Game:
    def __init__(self, loop):
        self.loop = loop
        self.clients = {}  # ws -> {"player": int}
        self.need_key = set()
        self.emu = Emulator()
        self.venc = None
        self.aenc = AudioEncoder(self.emu.rate, self._audio_out)
        self.tick = 0
        self.timers = []  # (frame, player, slot, value)

    # --- players
    def seat(self):
        taken = {c["player"] for c in self.clients.values()}
        for p in (0, 1):
            if p not in taken:
                return p
        return -1

    def reseat(self):
        # promote watchers into free seats
        for ws, c in self.clients.items():
            if c["player"] < 0:
                p = self.seat()
                if p < 0:
                    break
                c["player"] = p
                self.send_json(ws, {"type": "seat", "player": p})

    def send_json(self, ws, obj):
        asyncio.run_coroutine_threadsafe(self._safe_send(ws, json.dumps(obj)), self.loop)

    async def _safe_send(self, ws, msg):
        try:
            await ws.send(msg)
        except Exception:
            pass

    def broadcast(self, data, key=False):
        for ws in list(self.clients):
            if ws in self.need_key and not key:
                continue
            self.need_key.discard(ws)
            asyncio.run_coroutine_threadsafe(self._safe_send(ws, data), self.loop)

    def _video_out(self, au, key):
        self.broadcast(b"\x01" + (b"\x01" if key else b"\x00") + struct.pack("<I", self.tick) + au, key)

    def _audio_out(self, pkt):
        data = b"\x02\x00" + struct.pack("<I", self.tick) + pkt
        for ws in list(self.clients):
            if ws not in self.need_key:
                asyncio.run_coroutine_threadsafe(self._safe_send(ws, data), self.loop)

    # --- input
    def press(self, player, slot, value):
        if not (0 <= player <= 1 and 0 <= slot < 16):
            return
        if slot == SLOT_START:
            if value != 1:
                return
            # two coins (2 per credit), then Start
            f = self.tick
            for d, s, v in ((0, SLOT_COIN, 1), (9, SLOT_COIN, 0), (19, SLOT_COIN, 1), (28, SLOT_COIN, 0), (57, SLOT_START, 1), (69, SLOT_START, 0)):
                self.timers.append((f + d, player, s, v))
            return
        self.emu.state[player][slot] = 1 if value else 0

    # --- main loop (runs in its own thread)
    def run(self):
        period = 1.0 / self.emu.fps
        nxt = time.perf_counter()
        while True:
            due = [t for t in self.timers if t[0] <= self.tick]
            if due:
                self.timers = [t for t in self.timers if t[0] > self.tick]
                for _, p, s, v in due:
                    self.emu.state[p][s] = v
            self.emu.run_frame()
            self.tick += 1
            if self.emu.frame:
                if not self.venc:
                    self.venc = VideoEncoder(self.emu.width, self.emu.height, self.emu.pixfmt, self.emu.fps, self._video_out)
                    print(f"video {self.emu.width}x{self.emu.height}", flush=True)
                if self.clients:
                    self.venc.push(self.emu.frame)
            if self.emu.audio:
                if self.clients:
                    self.aenc.push(bytes(self.emu.audio))
                self.emu.audio.clear()
            nxt += period
            delay = nxt - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            elif delay < -0.25:
                nxt = time.perf_counter()  # fell far behind: resync


async def handler(ws, game):
    # authenticate: first message must be {"type":"hello","password":...}
    try:
        msg = json.loads(await asyncio.wait_for(ws.recv(), 10))
    except Exception:
        return
    if msg.get("type") != "hello" or str(msg.get("password", "")).strip().lower() != PASSWORD.lower():
        await ws.send(json.dumps({"type": "denied"}))
        return
    player = game.seat()
    game.clients[ws] = {"player": player}
    game.need_key.add(ws)
    await ws.send(json.dumps({"type": "welcome", "player": player, "width": game.emu.width or 384,
                              "height": game.emu.height or 224, "players": len(game.clients)}))
    try:
        async for m in ws:
            if isinstance(m, (bytes, bytearray)) and len(m) == 2:
                c = game.clients.get(ws)
                if c and c["player"] >= 0:
                    game.press(c["player"], m[0], m[1])
    except Exception:
        pass
    finally:
        c = game.clients.pop(ws, None)
        game.need_key.discard(ws)
        if c and c["player"] >= 0:
            game.emu.state[c["player"]] = [0] * 16
        game.reseat()


async def main():
    loop = asyncio.get_running_loop()
    game = Game(loop)
    threading.Thread(target=game.run, daemon=True).start()

    async def health(conn, request):
        if request.path == "/healthz":
            return conn.respond(200, "ok\n")
        return None

    async with websockets.serve(lambda ws: handler(ws, game), "0.0.0.0", PORT, process_request=health,
                                max_size=2 ** 16, compression=None, ping_interval=20):
        print(f"JBattler game server on :{PORT}", flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
