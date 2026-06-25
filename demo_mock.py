"""
Mock duplo para a demo da Tarefa 2.

Dois servidores DASH idênticos, ambos respondendo ao MESMO manifest, com:
  /manifest                            -> JSON com servers A e B
  /health                              -> 200 "ok"  OU  500 quando killed
  /segment/<quality>                   -> dados (rate-limited)
  /control?bandwidth_kbps=N            -> muda a banda do servidor (ao vivo)
  /control?kill=1                      -> servidor passa a responder 500
  /control?kill=0                      -> servidor volta a responder 200

Uso:
  python demo_mock.py

  Em outro terminal, durante a demo:
    # mudar a banda do A para 300 kbps:
    curl http://127.0.0.1:8080/control?bandwidth_kbps=300

    # derrubar o A (failover dispara):
    curl http://127.0.0.1:8080/control?kill=1

    # ressuscitar:
    curl http://127.0.0.1:8080/control?kill=0
"""
import http.server, json, socketserver, threading, time, sys
from urllib.parse import urlparse, parse_qs

REPS = [
    {"quality": "240p",  "bitrate_kbps": 200,  "segment_bytes": 25000,  "url_path": "/segment/240p"},
    {"quality": "360p",  "bitrate_kbps": 400,  "segment_bytes": 50000,  "url_path": "/segment/360p"},
    {"quality": "480p",  "bitrate_kbps": 700,  "segment_bytes": 87500,  "url_path": "/segment/480p"},
    {"quality": "720p",  "bitrate_kbps": 1500, "segment_bytes": 187500, "url_path": "/segment/720p"},
    {"quality": "1080p", "bitrate_kbps": 3000, "segment_bytes": 375000, "url_path": "/segment/1080p"},
]
SEG_DUR = 2


class State:
    def __init__(self, server_id, initial_bw=1500):
        self.server_id = server_id
        self.bandwidth_kbps = initial_bw
        self.killed = False
        self.lock = threading.Lock()


def make_handler(state, port_a, port_b):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a, **k): pass

        def _send_json(self, body_dict, code=200):
            body = json.dumps(body_dict, indent=2).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path

            # ---- manifest (idêntico nos 2 servidores) ----
            if path == "/manifest":
                return self._send_json({
                    "version": "2.0",
                    "segment_duration_s": SEG_DUR,
                    "servers": [
                        {"id": "A",     "url": f"http://127.0.0.1:{port_a}", "priority": 1,
                         "bandwidth_kbps": state.bandwidth_kbps, "jitter_ms": 0},
                        {"id": "srv-B", "url": f"http://127.0.0.1:{port_b}", "priority": 2,
                         "bandwidth_kbps": None, "jitter_ms": None},
                    ],
                    "representations": REPS,
                })

            # ---- control (somente neste mock) ----
            if path == "/control":
                qs = parse_qs(parsed.query)
                with state.lock:
                    if "bandwidth_kbps" in qs:
                        try:
                            state.bandwidth_kbps = int(qs["bandwidth_kbps"][0])
                            print(f"[{state.server_id}] bandwidth_kbps -> {state.bandwidth_kbps}",
                                  flush=True)
                        except ValueError: pass
                    if "kill" in qs:
                        state.killed = qs["kill"][0] in ("1", "true", "yes")
                        print(f"[{state.server_id}] killed={state.killed}", flush=True)
                    snap = {"server_id": state.server_id,
                            "bandwidth_kbps": state.bandwidth_kbps,
                            "killed": state.killed}
                return self._send_json(snap)

            # ---- health ----
            if path == "/health":
                with state.lock:
                    if state.killed:
                        self.send_error(500, "I am down")
                        return
                return self._send_json({"status": "ok", "server_id": state.server_id})

            # ---- segment ----
            if path.startswith("/segment/"):
                with state.lock:
                    if state.killed:
                        self.send_error(500, "I am down")
                        return
                    bw = state.bandwidth_kbps

                parts = path.strip("/").split("/")
                # aceita /segment/<q> e /segment/<q>/<idx>
                if len(parts) < 2:
                    self.send_error(400); return
                q = parts[1]
                rep = next((r for r in REPS if r["quality"] == q), None)
                if not rep:
                    self.send_error(404); return
                size = rep["segment_bytes"]

                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("X-Server-Id", state.server_id)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()

                chunk = 2048
                payload = bytes(chunk)
                sent = 0
                t0 = time.monotonic()
                while sent < size:
                    n_b = min(chunk, size - sent)
                    try:
                        self.wfile.write(f"{n_b:X}\r\n".encode())
                        self.wfile.write(payload[:n_b])
                        self.wfile.write(b"\r\n"); self.wfile.flush()
                    except Exception:
                        return
                    sent += n_b
                    # Re-lê a banda a cada chunk: permite mudança AO VIVO no meio do download
                    with state.lock:
                        bw = state.bandwidth_kbps
                    if bw > 0:
                        expected = (sent * 8) / (bw * 1000.0)
                        actual = time.monotonic() - t0
                        if expected > actual:
                            time.sleep(expected - actual)
                try:
                    self.wfile.write(b"0\r\n\r\n"); self.wfile.flush()
                except Exception: pass
                return

            self.send_error(404)
    return H


class TS(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start(port, server_id, initial_bw, port_a, port_b):
    state = State(server_id, initial_bw=initial_bw)
    H = make_handler(state, port_a, port_b)
    s = TS(("127.0.0.1", port), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, state


def main():
    PORT_A = 8080
    PORT_B = 8081
    sA, stA = start(PORT_A, "A",     initial_bw=1500, port_a=PORT_A, port_b=PORT_B)
    sB, stB = start(PORT_B, "srv-B", initial_bw=1500, port_a=PORT_A, port_b=PORT_B)
    print("=" * 60)
    print(f"Servidor A em http://127.0.0.1:{PORT_A}  (primário)")
    print(f"Servidor B em http://127.0.0.1:{PORT_B}  (fallback)")
    print("=" * 60)
    print("Comandos úteis durante a demo (em outro terminal):")
    print(f"  Diminuir banda A:  curl http://127.0.0.1:{PORT_A}/control?bandwidth_kbps=300")
    print(f"  Restaurar banda A: curl http://127.0.0.1:{PORT_A}/control?bandwidth_kbps=1500")
    print(f"  Derrubar A:        curl http://127.0.0.1:{PORT_A}/control?kill=1")
    print(f"  Ressuscitar A:     curl http://127.0.0.1:{PORT_A}/control?kill=0")
    print("=" * 60)
    print("Ctrl+C para sair.")
    try:
        while True: time.sleep(1)
    except KeyboardInterrupt:
        sA.shutdown(); sB.shutdown()


if __name__ == "__main__":
    main()
