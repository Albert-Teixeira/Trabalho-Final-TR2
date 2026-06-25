"""
Cliente DASH — suporta Políticas 1, 2 e Hybrid + failover automático
====================================================================

Fluxo:
  1. GET <server>/manifest         -> JSON com servers + representations
  2. Para cada segmento i = 0..N-1:
       - Decide qualidade Q via ABR
       - GET segmento do servidor atual (failover automático em caso de falha)
       - Mede vazão (bytes/tempo) e jitter inter-chunk (ms)
       - Atualiza buffer (consume tempo de download -> adiciona 1 segmento)
       - Detecta rebuffering / stall
       - Loga 1 linha no CSV

Failover (Tarefa 2):
  - Lê todos os servidores do manifest, ordenados por prioridade.
  - Em falha do download (timeout, 5xx, ConnectionError, HTTPError 4xx/5xx),
    consulta GET /health do próximo servidor disponível.
  - Se /health responder 200, migra para ele e re-tenta o segmento.
  - failover_total no CSV é incrementado a cada migração.

Jitter de rede:
  * jitter_network_ms = stdev dos intervalos entre chunks HTTP (intra-segmento)
  * jitter_ewma_ms    = EWMA(α=0.2) de |Δjitter_network| entre segmentos
"""

from __future__ import annotations

import datetime as _dt
import json
import statistics
import time
import urllib.error
import urllib.request
from typing import Optional

from .abr import make_abr
from .buffer_manager import BufferManager
from .metrics import MetricsLogger, SegmentRecord


# --------------------------------------------------------------------------- #
# Helpers de manifest                                                         #
# --------------------------------------------------------------------------- #
def _http_get_json(url: str, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status} at {url}")
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _first_present(d: dict, *keys, default=None):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def parse_manifest(raw: dict) -> dict:
    """
    Normaliza o manifest para um formato interno consistente:

        {
          "servers": [{"id": "A", "url": "...", "priority": 1}, ...],
          "segment_duration_sec": float,
          "total_segments": int,
          "representations": [
              {"quality": "720p", "bitrate_kbps": 1000,
               "segment_size_bytes": 125000,
               "url_path": "/segment/720p"},
              ...
          ]
        }

    Aceita variantes de chave:
      - segment_duration_sec | segment_duration_s | segment_duration | duration_sec
      - total_segments | num_segments | n_segments     (opcional; default 60)
      - representations | qualities | levels
      - bitrate_kbps | bitrate | bandwidth_kbps
      - segment_bytes | segment_size_bytes | size_bytes | bytes
      - url_path | path | url                            (por representação)
    """
    out = {}

    # ----- servers
    servers = _first_present(raw, "servers", default=[])
    norm_servers = []
    for s in servers:
        norm_servers.append({
            "id": str(_first_present(s, "id", "name", default="?")),
            "url": str(_first_present(s, "url", "endpoint", default="")).rstrip("/"),
            "priority": int(_first_present(s, "priority", "prio", default=99)),
        })
    out["servers"] = sorted(norm_servers, key=lambda s: s["priority"])

    # ----- duração / total
    out["segment_duration_sec"] = float(_first_present(
        raw, "segment_duration_sec", "segment_duration_s",
        "segment_duration", "duration_sec", default=2.0))
    out["total_segments"] = int(_first_present(
        raw, "total_segments", "num_segments", "n_segments", default=60))

    # ----- representations
    reps_raw = _first_present(raw, "representations", "qualities", "levels", default=[])
    reps = []
    for r in reps_raw:
        bitrate = _first_present(r, "bitrate_kbps", "bitrate", "bandwidth_kbps")
        if bitrate is None:
            continue
        rep_obj = {
            "quality": str(_first_present(r, "quality", "name", "id",
                                          default=f"{bitrate}kbps")),
            "bitrate_kbps": int(bitrate),
            "segment_size_bytes": int(_first_present(
                r, "segment_bytes", "segment_size_bytes", "size_bytes", "bytes",
                default=int(bitrate * 1000 * out["segment_duration_sec"] / 8))),
            # Caminho específico desta qualidade (formato do servidor real)
            "url_path": _first_present(r, "url_path", "path", "url", default=None),
        }
        reps.append(rep_obj)
    if not reps:
        raise RuntimeError("manifest sem representações utilizáveis")
    out["representations"] = sorted(reps, key=lambda r: r["bitrate_kbps"])

    return out


def build_segment_url(server_url: str, rep: dict, index: int,
                      index_mode: str = "append") -> str:
    """
    Constrói a URL de um segmento.

    Estratégia (manifest v2.0 do projeto):
      - cada representação traz `url_path` (ex.: "/segment/240p")
      - `index_mode` controla como aplicamos o índice:
          "append"      → server_url + url_path + "/" + index
          "none"        → server_url + url_path                 (servidor decide qual segmento mandar)
          "query"       → server_url + url_path + "?index=" + index

    Para manifests legados onde `rep["url_path"]` é None, caímos no formato
    "/segment/{quality}/{index}".
    """
    path = rep.get("url_path")
    if not path:
        path = f"/segment/{rep['quality']}/{index}"
        return server_url.rstrip("/") + path

    base = server_url.rstrip("/") + (path if path.startswith("/") else "/" + path)

    if index_mode == "none":
        return base
    if index_mode == "query":
        sep = "&" if "?" in base else "?"
        return f"{base}{sep}index={index}"
    # default: append
    return base.rstrip("/") + f"/{index}"


def probe_segment_url(server_url: str, rep: dict, timeout: float = 5.0
                      ) -> str:
    """
    Descobre qual `index_mode` o servidor usa, testando o índice 0.
    Retorna o `index_mode` que funcionou.

    Levanta RuntimeError se nenhum candidato responder 2xx.
    """
    candidates = ["append", "none", "query"]
    last_err = None
    for mode in candidates:
        url = build_segment_url(server_url, rep, 0, index_mode=mode)
        try:
            # Tenta GET com Range curto (HEAD pode não ser suportado pelo BaseHTTP)
            req = urllib.request.Request(url, headers={"Range": "bytes=0-0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    return mode
        except urllib.error.HTTPError as e:
            if 200 <= e.code < 300:
                return mode
            last_err = e
            continue
        except Exception as e:
            last_err = e
            # alguns servidores não gostam de Range; tenta GET full mas
            # com timeout pequeno (cancelamos logo depois)
            try:
                req = urllib.request.Request(url)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if 200 <= resp.status < 300:
                        return mode
            except Exception as e2:
                last_err = e2
                continue
    raise RuntimeError(
        f"não consegui descobrir o formato da URL de segmento "
        f"(último erro: {last_err})")


# --------------------------------------------------------------------------- #
# Download com medição                                                        #
# --------------------------------------------------------------------------- #
def download_segment(url: str, timeout: float = 30.0
                     ) -> tuple[int, float, float, str]:
    """
    Faz GET em `url` e retorna:
        (bytes_recebidos, tempo_total_s, jitter_inter_chunk_ms, server_id_resposta)

    jitter_inter_chunk = desvio-padrão (em ms) dos intervalos entre leituras
    sucessivas do socket. Boa proxy para variação de latência observada
    pela aplicação durante o recebimento do segmento.
    """
    req = urllib.request.Request(url)
    inter_arrival_ms: list[float] = []
    total = 0
    server_id = ""

    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        # ID lógico do servidor: apenas headers customizados (X-Server-Id, X-Server).
        # NÃO usar o header HTTP padrão "Server" — esse é metadata do software
        # (ex: "BaseHTTP/0.6 Python/3.8.10"), não o ID lógico do nó.
        server_id = (resp.headers.get("X-Server-Id")
                     or resp.headers.get("X-Server")
                     or "")
        last = time.monotonic()
        first = True
        while True:
            chunk = resp.read(4096)
            if not chunk:
                break
            now = time.monotonic()
            if not first:
                inter_arrival_ms.append((now - last) * 1000.0)
            first = False
            last = now
            total += len(chunk)

    elapsed = time.monotonic() - t0
    jitter = statistics.pstdev(inter_arrival_ms) if len(inter_arrival_ms) >= 2 else 0.0
    return total, elapsed, jitter, server_id


# --------------------------------------------------------------------------- #
# Pool de servidores com failover                                             #
# --------------------------------------------------------------------------- #
class ServerPool:
    """
    Gerencia a lista de servidores do manifest e a lógica de failover.

    - `current()` retorna o servidor atual (objeto dict).
    - `mark_failed()` marca o atual como "não saudável" e tenta migrar para
      o próximo servidor SAUDÁVEL na ordem de prioridade. Retorna o novo
      servidor (com info de duração do failover e qual respondeu /health),
      ou None se nenhum responder.
    """

    def __init__(self, servers: list[dict], health_path: str = "/health",
                 health_timeout: float = 3.0):
        # cada item: {"id", "url", "priority", "healthy": True}
        self.servers = [{**s, "healthy": True}
                        for s in sorted(servers, key=lambda s: s["priority"])]
        self.idx = 0
        self.health_path = health_path
        self.health_timeout = health_timeout
        self.failover_count = 0

    def current(self) -> dict:
        return self.servers[self.idx]

    def _health_check(self, server: dict) -> bool:
        """
        Verifica se o servidor responde {"status": "ok"} em /health, conforme
        contrato do feedback da Entrega 2.

        Aceita também 200 OK com payload não-JSON (servidores menos rigorosos)
        para compatibilidade defensiva, mas loga aviso.
        """
        url = server["url"].rstrip("/") + self.health_path
        try:
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=self.health_timeout) as resp:
                if not (200 <= resp.status < 300):
                    return False
                # Tenta parsear JSON e verificar status == "ok"
                try:
                    body = json.loads(resp.read().decode("utf-8", errors="replace"))
                    status = str(body.get("status", "")).lower()
                    return status == "ok"
                except (json.JSONDecodeError, ValueError):
                    # Payload não-JSON mas 200 — aceita defensivamente
                    return True
        except Exception:
            return False

    def mark_failed_and_failover(self, reason: str = "") -> Optional[dict]:
        """
        Marca o servidor atual como falho e tenta migrar para o próximo
        saudável. Retorna dict com info do evento:
            {"new_server": <dict>, "duration_ms": float, "reason": str,
             "old_server_id": str}
        ou None se nenhum servidor alternativo respondeu /health.
        """
        t0 = time.monotonic()
        old = self.current()
        old["healthy"] = False
        old_id = old["id"]

        # Procura o próximo servidor saudável (em prioridade crescente
        # depois do atual). Faz health check em ordem.
        for i in range(len(self.servers)):
            if i == self.idx:
                continue
            cand = self.servers[i]
            if not cand["healthy"]:
                continue
            if self._health_check(cand):
                self.idx = i
                self.failover_count += 1
                duration_ms = (time.monotonic() - t0) * 1000.0
                return {
                    "new_server": cand,
                    "duration_ms": duration_ms,
                    "reason": reason,
                    "old_server_id": old_id,
                }
            else:
                cand["healthy"] = False
        return None


# --------------------------------------------------------------------------- #
# Cliente principal                                                           #
# --------------------------------------------------------------------------- #
class DASHClient:
    def __init__(self,
                 server_url: str,
                 csv_path: str,
                 manifest_path: str = "/manifest",
                 health_path: str = "/health",
                 # Política
                 policy_name: str = "rate_based",
                 # Hiperparâmetros: Rate-Based
                 abr_window: int = 5,
                 abr_safety: float = 0.92,
                 # Hiperparâmetros: Buffer-Aware (Política 2)
                 b_min_sec: float = 4.0,
                 b_target_sec: float = 15.0,
                 safety_normal: float = 0.85,
                 safety_relaxed: float = 0.95,
                 # Hiperparâmetros: BBA puro (variante)
                 b_low_sec: float = 5.0,
                 b_high_sec: float = 20.0,
                 # Hiperparâmetros: Predictive (Política 3)
                 predictive_alpha: float = 0.3,
                 jitter_penalty_cap: float = 0.3,
                 jitter_ref_ms: float = 100.0,
                 # Buffer
                 max_buffer_sec: float = 30.0,
                 prebuffer_target_sec: float = 15.0,
                 jitter_ewma_alpha: float = 0.2,
                 verbose: bool = True,
                 max_segments: Optional[int] = None,
                 segment_template_override: Optional[str] = None):
        self.server_url = server_url.rstrip("/")
        self.csv_path = csv_path
        self.manifest_path = manifest_path
        self.health_path = health_path
        self.policy_name = policy_name
        self.abr_window = abr_window
        self.abr_safety = abr_safety
        self.b_min_sec = b_min_sec
        self.b_target_sec = b_target_sec
        self.safety_normal = safety_normal
        self.safety_relaxed = safety_relaxed
        self.b_low_sec = b_low_sec
        self.b_high_sec = b_high_sec
        self.predictive_alpha = predictive_alpha
        self.jitter_penalty_cap = jitter_penalty_cap
        self.jitter_ref_ms = jitter_ref_ms
        self.max_buffer_sec = max_buffer_sec
        self.prebuffer_target_sec = prebuffer_target_sec
        self.jitter_ewma_alpha = jitter_ewma_alpha
        self.verbose = verbose
        self.max_segments = max_segments
        self.segment_template_override = segment_template_override
        self.simulate_playback = True   # simula consumo real do player

    # ------------------------------------------------------------------ #
    def _log(self, msg: str):
        if self.verbose:
            print(msg, flush=True)

    # ------------------------------------------------------------------ #
    def run(self):
        # 1) Manifest --------------------------------------------------------
        manifest_url = self.server_url + self.manifest_path
        self._log(f"[client] GET {manifest_url}")
        raw = _http_get_json(manifest_url)
        if self.verbose:
            self._log("[client] manifest cru:")
            self._log(json.dumps(raw, indent=2)[:2000])
        manifest = parse_manifest(raw)
        self._log(f"[client] manifest: "
                  f"{len(manifest['representations'])} qualities, "
                  f"{manifest['total_segments']} segments x "
                  f"{manifest['segment_duration_sec']}s")
        for s in manifest["servers"]:
            self._log(f"          server {s['id']} prio={s['priority']} {s['url']}")
        for r in manifest["representations"]:
            self._log(f"          {r['quality']:>6}  {r['bitrate_kbps']:>5} kbps  "
                      f"~{r['segment_size_bytes']} B")

        # Pool de servidores com failover (Tarefa 2)
        if manifest["servers"]:
            pool = ServerPool(manifest["servers"], health_path=self.health_path)
        else:
            # Fallback: usa só a URL passada ao cliente
            pool = ServerPool(
                [{"id": "?", "url": self.server_url, "priority": 1}],
                health_path=self.health_path,
            )
        base_url = pool.current()["url"] or self.server_url
        primary_id = pool.current()["id"]
        self._log(f"[client] usando servidor primário id={primary_id} {base_url}")
        if len(pool.servers) > 1:
            backups = [s["id"] for s in pool.servers[1:]]
            self._log(f"[client] backups disponíveis: {backups}")

        # 2.5) Descobrir como o servidor indexa segmentos ------------------
        # url_path vem por-representação no manifest v2.0 (ex.: "/segment/240p");
        # o `index_mode` define como anexamos o índice do segmento.
        lowest_rep = manifest["representations"][0]
        if self.segment_template_override:
            # Mantém compat com versão anterior: se o usuário forçou um
            # template, usamos ele com `build_segment_url_legacy`.
            index_mode = self.segment_template_override
            self._log(f"[client] modo de URL (override): {index_mode}")
        else:
            try:
                index_mode = probe_segment_url(base_url, lowest_rep)
                self._log(f"[client] modo de URL detectado: '{index_mode}' "
                          f"(ex.: {build_segment_url(base_url, lowest_rep, 0, index_mode)})")
            except Exception as e:
                self._log(f"[client] FALHA no probe: {e}")
                raise

        # 2) Componentes -----------------------------------------------------
        # A factory filtra os kwargs aceitos por cada política — basta passar
        # tudo e deixar ela escolher.
        abr = make_abr(
            self.policy_name,
            manifest["representations"],
            # Rate-Based
            window_size=self.abr_window,
            safety_factor=self.abr_safety,
            # Buffer-Aware (Política 2)
            b_min_sec=self.b_min_sec,
            b_target_sec=self.b_target_sec,
            safety_normal=self.safety_normal,
            safety_relaxed=self.safety_relaxed,
            # BBA puro
            b_low_sec=self.b_low_sec,
            b_high_sec=self.b_high_sec,
            # Predictive (Política 3)
            alpha=self.predictive_alpha,
            jitter_penalty_cap=self.jitter_penalty_cap,
            jitter_ref_ms=self.jitter_ref_ms,
        )
        self._log(f"[client] política ABR: {abr.name}")
        buf = BufferManager(manifest["segment_duration_sec"],
                            max_buffer_sec=self.max_buffer_sec,
                            prebuffer_target_sec=self.prebuffer_target_sec)
        logger = MetricsLogger(self.csv_path)

        total_segments = manifest["total_segments"]
        if self.max_segments is not None:
            total_segments = min(total_segments, self.max_segments)

        # 3) Loop ------------------------------------------------------------
        prev_jitter_ms = 0.0
        ewma_jitter_ms = 0.0
        ewma_initialized = False

        try:
            for seg_idx in range(total_segments):
                # ABR: decide ANTES de baixar (usa nível do buffer ATUAL)
                buf_level_before = buf.level_sec()
                rep = abr.select_quality(buffer_sec=buf_level_before)

                # buffer_can_play (definição do feedback Entrega 2):
                # "1 se buffer > tempo estimado do próximo download, 0 c.c."
                # Estimamos o tempo do download como: segment_bytes / vazão_estimada.
                # Se ainda não temos vazão (cold start), caímos para a definição
                # tradicional: buffer >= segment_duration.
                est_kbps = getattr(abr, "estimated_kbps", lambda: 0.0)()
                if est_kbps and est_kbps > 0:
                    seg_bytes = rep.get("segment_size_bytes",
                                        rep["bitrate_kbps"] * 1000 *
                                        manifest["segment_duration_sec"] / 8)
                    est_download_sec = (seg_bytes * 8) / (est_kbps * 1000.0)
                    can_play_at_decision = 1 if buf_level_before > est_download_sec else 0
                else:
                    can_play_at_decision = 1 if buf.can_play() else 0

                # --------- Download com failover automático -------------
                nbytes = dur_s = jitter_net = None
                srv_hdr = ""
                attempt = 0
                last_err = None
                while True:
                    attempt += 1
                    cur = pool.current()
                    base_url = cur["url"]
                    url = build_segment_url(base_url, rep, seg_idx,
                                            index_mode=index_mode)
                    try:
                        nbytes, dur_s, jitter_net, srv_hdr = download_segment(url)
                        break  # sucesso
                    except urllib.error.HTTPError as e:
                        if e.code == 404 and attempt == 1:
                            # 404 no PRIMEIRO try costuma significar fim do vídeo.
                            # (Servidor real entrega segmentos via contador interno,
                            # mas em algum momento pára de servir.)
                            self._log(f"[client] segmento {seg_idx}: 404 -> fim do vídeo")
                            nbytes = -1
                            break
                        last_err = f"HTTP {e.code}"
                    except (urllib.error.URLError, TimeoutError,
                            ConnectionError, OSError) as e:
                        last_err = f"{type(e).__name__}: {e}"

                    # Falhou neste servidor — tenta failover
                    self._log(f"[client] seg {seg_idx} falhou em "
                              f"{cur['id']} ({last_err}); tentando failover...")
                    ev = pool.mark_failed_and_failover(reason=last_err or "?")
                    if ev is None:
                        self._log(f"[client] sem backups saudáveis "
                                  f"-> abortando após {attempt} tentativas")
                        nbytes = None
                        break
                    self._log(f"[client] FAILOVER {ev['old_server_id']} "
                              f"-> {ev['new_server']['id']} "
                              f"em {ev['duration_ms']:.0f} ms "
                              f"(motivo: {ev['reason']}); re-tentando segmento {seg_idx}")
                    # Re-probe do index_mode pode ser necessário se os servidores
                    # tiverem schemas diferentes. Vamos confiar que são iguais —
                    # foi o contrato do projeto.

                if nbytes is None:
                    self._log(f"[client] segmento {seg_idx} ABORTADO")
                    break
                if nbytes == -1:
                    break  # fim do vídeo

                # Vazão (kbps) — definida em bits-por-segundo / 1000
                vazao_kbps = (nbytes * 8 / dur_s) / 1000.0 if dur_s > 0 else 0.0
                abr.update_throughput(vazao_kbps)

                # Buffer: consome o tempo de download, depois insere o segmento
                stall_s, _ = buf.consume_for_download(dur_s)
                buf.add_segment()
                buf_level_after = buf.level_sec()
                rebuffer_flag, _ = buf.last_event()

                # EWMA do jitter ENTRE segmentos consecutivos
                # (variação absoluta do jitter inter-chunk entre i e i-1)
                if not ewma_initialized:
                    ewma_jitter_ms = jitter_net
                    ewma_initialized = True
                else:
                    delta = abs(jitter_net - prev_jitter_ms)
                    ewma_jitter_ms = (self.jitter_ewma_alpha * delta
                                      + (1 - self.jitter_ewma_alpha) * ewma_jitter_ms)
                prev_jitter_ms = jitter_net

                # Política 3 (Predictive) usa o jitter como penalidade.
                # Outras políticas não implementam update_jitter — ignoramos.
                if hasattr(abr, "update_jitter"):
                    abr.update_jitter(ewma_jitter_ms)

                # server_id: prefere o que veio no header; senão usa o do pool
                server_id = srv_hdr or pool.current()["id"]

                rec = SegmentRecord(
                    segment=seg_idx,
                    timestamp=_dt.datetime.now(_dt.timezone.utc).isoformat(),
                    server_id=str(server_id),
                    quality=rep["quality"],
                    bitrate_kbps=int(rep["bitrate_kbps"]),
                    vazao_kbps=round(vazao_kbps, 2),
                    download_time_s=round(dur_s, 4),
                    jitter_network_ms=round(jitter_net, 3),
                    jitter_ewma_ms=round(ewma_jitter_ms, 3),
                    buffer_level_s=round(buf_level_after, 3),
                    buffer_can_play=can_play_at_decision,
                    rebuffer_event=1 if rebuffer_flag else 0,
                    stall_duration_s=round(stall_s, 3),
                    failover_total=pool.failover_count,
                )
                logger.log(rec)

                zone = getattr(abr, "last_zone", "")
                self._log(
                    f"[seg {seg_idx:>3}] {rep['quality']:>6} "
                    f"({rep['bitrate_kbps']:>4} kbps)  "
                    f"vazao={vazao_kbps:7.1f} kbps  "
                    f"dl={dur_s*1000:6.0f} ms  "
                    f"jitter={jitter_net:5.1f} ms  "
                    f"buf={buf_level_after:5.2f}s  "
                    f"srv={server_id} "
                    f"{'zone='+zone if zone else ''} "
                    f"{'STALL ' + str(round(stall_s,2)) + 's' if rebuffer_flag else ''}"
                )

                # ----- Simulação de playback ----------------------------
                # Um player REAL consome 1 segmento em SEGMENT_DURATION segundos.
                # Durante a FASE DE ENCHIMENTO (antes do buffer atingir
                # prebuffer_target), o cliente baixa o mais rápido possível.
                # Depois disso, espera entre downloads para simular o player.
                seg_dur = manifest["segment_duration_sec"]
                if self.simulate_playback and buf.is_playing():
                    wait = max(0.0, seg_dur - dur_s)
                    if wait > 0:
                        time.sleep(wait)
                        buf.consume_during_playback(wait)

        finally:
            logger.close()

        s = buf.stats()
        self._log(f"[client] fim. rebuffer_events={s['rebuffer_events']} "
                  f"rebuffer_total={s['rebuffer_total_sec']:.2f}s "
                  f"failovers={pool.failover_count} "
                  f"CSV={self.csv_path}")
