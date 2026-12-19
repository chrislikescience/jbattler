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
