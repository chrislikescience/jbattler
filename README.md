# JBattler

Online versus for JoJo's Bizarre Adventure: Heritage for the Future, in the browser.

**No game files are in this repository or served by the site.** To host a room, a
player picks their own copy of the arcade game files on their own computer; they stay
in that browser. The host's browser runs the game and streams it to the friend who
joined (picture and sound), and the friend's button presses come back over the same
peer-to-peer connection, like remote play.

- `site/` – the static website (password screen, rooms, controls) plus
  [EmulatorJS](https://github.com/EmulatorJS/EmulatorJS) 4.2.3 (GPL-3.0, unmodified source in
  `site/data/src`, licence in `site/data/LICENSE-EmulatorJS.txt`) and its
  [FBNeo](https://github.com/libretro/FBNeo) core (non-commercial licence in
  `site/data/cores/LICENSE-FBNeo.txt`).
- `server/` – the room server (Node, socket.io): pairs a host and a guest by room
  code and relays the WebRTC connection setup. Game video never goes through it.

## Render

- Static site: publish directory `site`, build command `echo static site`.
- Web service: root directory `server`, build `npm install`, start `node server.js`.

## Game server (PLAY NOW)

`gameserver/` runs the game on a server and streams it, so visitors play with
nothing to download and never receive any game file:

- `game_server.py` – runs FBNeo (CPS3 only) through libretro, encodes H.264 video
  and Opus audio with ffmpeg, streams them over a WebSocket, takes button presses
  back. One game at a time: first two visitors play, others watch. Checks the
  password itself.
- `upload_server.py` – private upload page (`/admin?key=…`) for the owner to put
  their own game files on the server. Nothing is served back out.
- `Makefile.cps3` – FBNeo libretro subset with only the CPS3 system.
- `cloud-init.sh` – first-boot setup for an Ubuntu 24.04 VM (e.g. Oracle Cloud
  Always Free): builds the emulator, installs the services, HTTPS via Caddy on a
  `<ip>.sslip.io` name. Replace `__ADMIN_KEY__` before use; never commit the real key.
