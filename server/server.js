// JBattler room server.
//
// Speaks the EmulatorJS netplay protocol (socket.io): a host opens a room
// under a short code, a guest joins it, and the server passes the WebRTC
// offer/answer/ICE messages between them. The game itself never goes
// through here: the host's browser streams video straight to the guest and
// the guest sends button presses back over the same peer connection.
//
// Also serves:
//   GET /healthz  -> "ok"   (wake-up / keep-alive check, CORS *)
//   GET /room?code=ABC123 -> {"exists":bool,"players":n} (CORS *)

const http = require("http");
const { Server } = require("socket.io");

const PORT = process.env.PORT || 3000;
const CODE_RE = /^[A-Z0-9]{4,8}$/;

// code -> { owner: socketId, players: { playerId: extra }, max }
const rooms = new Map();
// socketId -> { code, playerId }
const index = new Map();

function cors(res) {
	res.setHeader("Access-Control-Allow-Origin", "*");
	res.setHeader("Cache-Control", "no-store");
}

const server = http.createServer((req, res) => {
	const url = new URL(req.url, "http://x");
	cors(res);
	if (url.pathname === "/healthz") {
		res.writeHead(200, { "Content-Type": "text/plain" });
		return res.end("ok");
	}
	if (url.pathname === "/room") {
		const code = (url.searchParams.get("code") || "").toUpperCase();
		const r = rooms.get(code);
		res.writeHead(200, { "Content-Type": "application/json" });
		return res.end(JSON.stringify({ exists: !!r, players: r ? Object.keys(r.players).length : 0 }));
	}
	res.writeHead(404, { "Content-Type": "text/plain" });
	res.end("JBattler room server");
});

const io = new Server(server, { cors: { origin: "*" }, pingInterval: 20000, pingTimeout: 30000 });

function socketIds(room) {
	return Object.values(room.players).map((p) => p.socketId).filter(Boolean);
}

function sendTo(ids, event, payload, exceptId) {
	for (const id of ids) if (id !== exceptId) io.to(id).emit(event, payload);
}

function leave(socket) {
	const idx = index.get(socket.id);
	if (!idx) return;
	index.delete(socket.id);
	const room = rooms.get(idx.code);
	if (!room) return;
	delete room.players[idx.playerId];
	if (Object.keys(room.players).length === 0) {
		rooms.delete(idx.code);
		return;
	}
	if (room.owner === socket.id) {
		// The host left: the game was running in their browser, so the room
		// is over. Tell the guest and close it.
		for (const id of socketIds(room)) io.to(id).emit("users-updated", {});
		rooms.delete(idx.code);
		for (const [sid, i] of index) if (i.code === idx.code) index.delete(sid);
		return;
	}
	sendTo(socketIds(room), "users-updated", room.players, socket.id);
}

io.on("connection", (socket) => {
	socket.on("open-room", (data, ack) => {
		ack = typeof ack === "function" ? ack : () => {};
		const extra = (data && typeof data.extra === "object" && data.extra) || {};
		const code = String(extra.sessionid || "").toUpperCase();
		const playerId = String(extra.userid || extra.playerId || "");
		if (!CODE_RE.test(code) || !playerId) return ack("Invalid room code");
		const old = rooms.get(code);
		if (old) {
			// A host reconnecting with the same code replaces a stale room.
			const ownerAlive = io.sockets.sockets.has(old.owner);
			if (ownerAlive) return ack("Room already exists");
			rooms.delete(code);
		}
		extra.sessionid = code;
		extra.socketId = socket.id;
		const room = { owner: socket.id, players: { [playerId]: extra }, max: Math.min(+data.maxPlayers || 2, 4) };
		rooms.set(code, room);
		index.set(socket.id, { code, playerId });
		ack(null);
		socket.emit("users-updated", room.players);
	});

	socket.on("join-room", (data, ack) => {
		ack = typeof ack === "function" ? ack : () => {};
		const extra = (data && typeof data.extra === "object" && data.extra) || {};
		const code = String(extra.sessionid || "").toUpperCase();
		const playerId = String(extra.userid || extra.playerId || "");
		const room = rooms.get(code);
		if (!room) return ack("Room not found");
		if (!playerId) return ack("Invalid data");
		if (Object.keys(room.players).length >= room.max) return ack("Room full");
		extra.sessionid = code;
		extra.socketId = socket.id;
		room.players[playerId] = extra;
		index.set(socket.id, { code, playerId });
		ack(null, room.players);
		sendTo(socketIds(room), "users-updated", room.players);
	});

	socket.on("webrtc-signal", (data) => {
		if (!data || typeof data !== "object") return;
		const target = data.target;
		if (!target || !index.has(socket.id)) return;
		const out = { sender: socket.id };
		if (data.requestRenegotiate) out.requestRenegotiate = true;
		else {
			if (data.candidate) out.candidate = data.candidate;
			if (data.offer) out.offer = data.offer;
			if (data.answer) out.answer = data.answer;
		}
		io.to(target).emit("webrtc-signal", out);
	});

	for (const ev of ["data-message", "snapshot", "input"]) {
		socket.on(ev, (d) => {
			const idx = index.get(socket.id);
			const room = idx && rooms.get(idx.code);
			if (room) sendTo(socketIds(room), ev, d, socket.id);
		});
	}

	socket.on("chat-message", (d, ack) => { if (typeof ack === "function") ack({ ok: false, error: "Chat is off" }); });
	socket.on("leave-room", () => leave(socket));
	socket.on("disconnect", () => leave(socket));
});

server.listen(PORT, () => console.log("JBattler room server on :" + PORT));
