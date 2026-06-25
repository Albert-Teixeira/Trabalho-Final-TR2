"""
Coleta de métricas por segmento e escrita em CSV.

Campos (conforme item 8.3 do enunciado):

    segment                  : número sequencial do segmento (0..N-1)
    timestamp                : horário do download (ISO 8601)
    server_id                : ID do servidor que atendeu (A ou B)
    quality                  : qualidade selecionada pelo ABR
    bitrate_kbps             : bitrate nominal da representação
    vazao_kbps               : vazão medida neste segmento
    download_time_s          : tempo de download (s)
    jitter_network_ms        : variação de latência entre chunks do segmento
    jitter_ewma_ms           : EWMA da variação entre segmentos consecutivos
    buffer_level_s           : nível estimado do buffer (s) após o segmento
    buffer_can_play          : 1 se buffer >= 1 segment_duration na decisão ABR
    rebuffer_event           : 1 se ocorreu rebuffering neste segmento
    stall_duration_s         : duração do stall (s); 0 se não houve
    failover_total           : nº acumulado de failovers até este segmento
"""

import csv
import os
import threading
from dataclasses import dataclass, asdict, field


FIELDS = [
    "segment",
    "timestamp",
    "server_id",
    "quality",
    "bitrate_kbps",
    "vazao_kbps",
    "download_time_s",
    "jitter_network_ms",
    "jitter_ewma_ms",
    "buffer_level_s",
    "buffer_can_play",
    "rebuffer_event",
    "stall_duration_s",
    "failover_total",
]


@dataclass
class SegmentRecord:
    segment: int = 0
    timestamp: str = ""             # ISO 8601
    server_id: str = ""
    quality: str = ""
    bitrate_kbps: int = 0
    vazao_kbps: float = 0.0
    download_time_s: float = 0.0
    jitter_network_ms: float = 0.0  # variação inter-chunk DESTE segmento
    jitter_ewma_ms: float = 0.0     # EWMA da variação entre segmentos
    buffer_level_s: float = 0.0
    buffer_can_play: int = 0
    rebuffer_event: int = 0
    stall_duration_s: float = 0.0
    failover_total: int = 0


class MetricsLogger:
    def __init__(self, csv_path: str):
        self.csv_path = csv_path
        self._lock = threading.Lock()
        d = os.path.dirname(os.path.abspath(csv_path))
        if d:
            os.makedirs(d, exist_ok=True)
        self._fh = open(csv_path, "w", newline="")
        self._writer = csv.DictWriter(self._fh, fieldnames=FIELDS)
        self._writer.writeheader()
        self._fh.flush()
        self.records: list[SegmentRecord] = []

    def log(self, rec: SegmentRecord):
        with self._lock:
            self.records.append(rec)
            row = asdict(rec)
            # Garante apenas os campos do header (caso a dataclass ganhe outros)
            row = {k: row[k] for k in FIELDS}
            self._writer.writerow(row)
            self._fh.flush()

    def close(self):
        with self._lock:
            if self._fh and not self._fh.closed:
                self._fh.close()
