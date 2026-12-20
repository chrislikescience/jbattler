#!/usr/bin/env python3
"""JBattler admin upload page.

A small private page (behind ADMIN_KEY) where the owner uploads their own
copy of the game files to this server. The files are combined into one set
zip under ROM_DIR and the game server picks it up. Nothing here is ever
served back out: the page only accepts uploads.

  GET  /admin?key=KEY            upload page
  PUT  /admin/file?key=KEY&name=jojoba.zip   raw file body
  POST /admin/apply?key=KEY      combine uploaded files into the game set

Settings: ADMIN_KEY (required), ROM_DIR (default ./roms), UPLOAD_PORT (8766)
"""
import hmac, http.server, io, json, os, sys, urllib.parse, zipfile

ADMIN_KEY = os.environ.get("ADMIN_KEY", "")
ROM_DIR = os.path.abspath(os.environ.get("ROM_DIR", "./roms"))
PORT = int(os.environ.get("UPLOAD_PORT", "8766"))
INCOMING = os.path.join(ROM_DIR, "incoming")
MAX_BYTES = 200 * 1024 * 1024

# FBNeo set names recognised from checksums inside the zips.
KNOWN = [
    ("jojobar1", "JoJo's Bizarre Adventure (Europe 990927)", {0xADCD8377, 0x63CC8800}),
    ("jojobajr1", "JoJo no Kimyou na Bouken: Mirai e no Isan (Japan 990927)", {0xADCD8377, 0x3085478C}),
]

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>JBattler game server</title><style>body{font:16px system-ui;background:#120a22;color:#fff;max-width:640px;margin:40px auto;padding:0 16px}
button{font:inherit;padding:10px 16px;background:#ffd23f;border:0;cursor:pointer}#log{white-space:pre-wrap;color:#ffd23f}</style></head>
<body><h1>JBattler game server</h1>
<p>Choose your game files (<b>jojoba.zip</b>, and <b>jojobaj.zip</b> if you have it). They are stored only on this server, used to run the game, and never sent to visitors.</p>
<p><input type="file" id="f" multiple accept=".zip"> <button id="go">Upload</button></p><div id="log">%STATUS%</div>
<script>
const key=new URLSearchParams(location.search).get("key"),log=t=>document.getElementById("log").textContent=t;
document.getElementById("go").onclick=async()=>{const fs=[...document.getElementById("f").files];if(!fs.length)return log("Choose the files first.");
for(const f of fs){log("Uploading "+f.name+"...");const r=await fetch("/admin/file?key="+encodeURIComponent(key)+"&name="+encodeURIComponent(f.name),{method:"PUT",body:f});if(!r.ok)return log(await r.text());}
const r=await fetch("/admin/apply?key="+encodeURIComponent(key),{method:"POST"});log(await r.text());};
</script></body></html>"""


def current_status():
    p = os.path.join(ROM_DIR, "current.json")
    if os.path.exists(p):
        with open(p) as f:
            return "Installed: " + json.load(f).get("label", "?")
    return "No game files installed yet."


def apply_set():
    entries, seen = [], set()
    names = sorted(os.listdir(INCOMING)) if os.path.isdir(INCOMING) else []
    for n in names:
        try:
            z = zipfile.ZipFile(os.path.join(INCOMING, n))
        except zipfile.BadZipFile:
            return False, n + " isn't a zip file."
        for i in z.infolist():
            if i.CRC not in seen:
                seen.add(i.CRC)
                entries.append((i.filename, z.read(i)))
    crcs = seen
    match = next(((s, l) for s, l, need in KNOWN if need <= crcs), None)
    if not match:
        return False, "These don't look like a supported Heritage for the Future set (jojoba.zip)."
    set_name, label = match
    tmp = os.path.join(ROM_DIR, set_name + ".zip.tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as out:
        for name, data in entries:
            out.writestr(name, data)
    os.replace(tmp, os.path.join(ROM_DIR, set_name + ".zip"))
    with open(os.path.join(ROM_DIR, "current.json.tmp"), "w") as f:
        json.dump({"set": set_name, "label": label}, f)
    os.replace(os.path.join(ROM_DIR, "current.json.tmp"), os.path.join(ROM_DIR, "current.json"))  # game server restarts on this
    for n in names:
        os.remove(os.path.join(INCOMING, n))
    return True, "Installed: " + label + ". The game restarts with it in a few seconds."


class H(http.server.BaseHTTPRequestHandler):
    def _auth(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        k = (q.get("key") or [""])[0]
        if not ADMIN_KEY or not hmac.compare_digest(k, ADMIN_KEY):
            self._send(403, "Forbidden")
            return None
        return q

    def _send(self, code, body, ctype="text/plain; charset=utf-8"):
        b = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if urllib.parse.urlparse(self.path).path == "/admin" and self._auth() is not None:
            self._send(200, PAGE.replace("%STATUS%", current_status()), "text/html; charset=utf-8")
        elif not self.path.startswith("/admin"):
            self._send(404, "Not found")

    def do_PUT(self):
        if urllib.parse.urlparse(self.path).path != "/admin/file":
            return self._send(404, "Not found")
        q = self._auth()
        if q is None:
            return
        name = os.path.basename((q.get("name") or ["game.zip"])[0])
        if not name.lower().endswith(".zip"):
            return self._send(400, "Only .zip files.")
        n = int(self.headers.get("Content-Length", "0"))
        if n <= 0 or n > MAX_BYTES:
            return self._send(400, "File too large or empty.")
        os.makedirs(INCOMING, exist_ok=True)
        with open(os.path.join(INCOMING, name), "wb") as f:
            left = n
            while left:
                c = self.rfile.read(min(left, 1 << 20))
                if not c:
                    break
                f.write(c)
                left -= len(c)
        self._send(200, "ok")

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/admin/apply":
            return self._send(404, "Not found")
        if self._auth() is None:
            return
        ok, msg = apply_set()
        self._send(200 if ok else 400, msg)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    if not ADMIN_KEY:
        sys.exit("ADMIN_KEY is required")
    os.makedirs(ROM_DIR, exist_ok=True)
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
