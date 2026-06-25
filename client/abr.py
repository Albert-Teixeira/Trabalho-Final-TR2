"""
Algoritmos ABR (Adaptive Bit-Rate).

Política 1 — Rate-Based puro (baseline)
=======================================
Estimativa de vazão = média móvel das últimas N amostras.
Escolhe maior bitrate <= estimativa * safety_factor.

Política 2 — Buffer-aware (3 zonas)
===================================
Combina o nível do buffer COM a vazão estimada, em 3 zonas:

  buffer < B_MIN          -> EMERGÊNCIA: qualidade mínima, ignora vazão
  buffer > B_TARGET       -> CONFORTÁVEL: safety relaxado (default 0.95)
  B_MIN <= buf <= TARGET  -> NORMAL: safety padrão (default 0.85)

Defaults: B_MIN=4s, B_TARGET=15s. Casam com o feedback do professor.

Por que isso resolve as deficiências do baseline:
  - Cold start: começa em emergência (buffer=0) -> qualidade mínima
  - Quedas: buffer drena para B_MIN -> emergência preventiva
  - Subidas: buffer enche para acima do TARGET -> safety relaxado permite subir
  - Não ignora o buffer (deficiência principal do Rate-Based)
"""

from collections import deque
from typing import List, Protocol


class ABRPolicy(Protocol):
    name: str
    def update_throughput(self, throughput_kbps: float) -> None: ...
    def estimated_kbps(self) -> float: ...
    def select_quality(self, buffer_sec: float = 0.0) -> dict: ...


# ----------------------------------------------------------------------------
class RateBasedABR:
    """Política 1: usa apenas throughput estimado."""
    name = "rate_based"

    def __init__(self, representations: List[dict],
                 window_size: int = 5, safety_factor: float = 0.92,
                 bitrate_key: str = "bitrate_kbps"):
        self._bitrate_key = bitrate_key
        self.reps = sorted(representations, key=lambda r: r[bitrate_key])
        self.window_size = max(1, int(window_size))
        self.safety_factor = float(safety_factor)
        self.samples = deque(maxlen=self.window_size)

    def update_throughput(self, throughput_kbps: float) -> None:
        if throughput_kbps and throughput_kbps > 0:
            self.samples.append(float(throughput_kbps))

    def estimated_kbps(self) -> float:
        if not self.samples:
            return 0.0
        return sum(self.samples) / len(self.samples)

    def select_quality(self, buffer_sec: float = 0.0) -> dict:
        # buffer_sec IGNORADO de propósito (deficiência conhecida do baseline)
        if not self.samples:
            return self.reps[0]
        budget = self.estimated_kbps() * self.safety_factor
        chosen = self.reps[0]
        for rep in self.reps:
            if rep[self._bitrate_key] <= budget:
                chosen = rep
            else:
                break
        return chosen


# ----------------------------------------------------------------------------
class BufferAwareABR:
    """Política 2: 3 zonas de buffer combinando vazão + nível do buffer.

    Esta é a política recomendada pelo feedback da Entrega 2:

        if buffer < B_MIN:    quality = lowest    # emergência
        elif buffer > TARGET: safety = relaxed    # confortável
        else:                  safety = normal    # padrão
    """
    name = "buffer_aware"

    def __init__(self, representations: List[dict],
                 window_size: int = 5,
                 safety_normal: float = 0.85,
                 safety_relaxed: float = 0.95,
                 b_min_sec: float = 4.0,
                 b_target_sec: float = 15.0,
                 bitrate_key: str = "bitrate_kbps"):
        self._bitrate_key = bitrate_key
        self.reps = sorted(representations, key=lambda r: r[bitrate_key])
        self.window_size = max(1, int(window_size))
        self.safety_normal = float(safety_normal)
        self.safety_relaxed = float(safety_relaxed)
        self.b_min = float(b_min_sec)
        self.b_target = float(b_target_sec)
        self.samples = deque(maxlen=self.window_size)
        # Para diagnóstico no log
        self.last_zone = "init"

    def update_throughput(self, throughput_kbps: float) -> None:
        if throughput_kbps and throughput_kbps > 0:
            self.samples.append(float(throughput_kbps))

    def estimated_kbps(self) -> float:
        if not self.samples:
            return 0.0
        return sum(self.samples) / len(self.samples)

    def select_quality(self, buffer_sec: float = 0.0) -> dict:
        # ----- Zona 1: EMERGÊNCIA -------------------------------------------
        if buffer_sec < self.b_min:
            self.last_zone = "emergency"
            return self.reps[0]

        # Sem vazão estimada ainda → conservador
        est = self.estimated_kbps()
        if est <= 0:
            self.last_zone = "no_throughput"
            return self.reps[0]

        # ----- Zona 2 ou 3: usa vazão com safety apropriado -----------------
        if buffer_sec > self.b_target:
            safety = self.safety_relaxed
            self.last_zone = "comfortable"
        else:
            safety = self.safety_normal
            self.last_zone = "normal"

        budget = est * safety
        chosen = self.reps[0]
        for rep in self.reps:
            if rep[self._bitrate_key] <= budget:
                chosen = rep
            else:
                break
        return chosen


# ----------------------------------------------------------------------------
# BBA-Like puro (mantido como alternativa de comparação, não é a Política 2 oficial)
class BufferBasedBBA:
    """BBA-like: qualidade é função linear do buffer, IGNORA vazão completamente.
    Mantido como referência teórica (BBA da Netflix, SIGCOMM 2014)."""
    name = "buffer_bba"

    def __init__(self, representations: List[dict],
                 b_low_sec: float = 5.0, b_high_sec: float = 20.0,
                 bitrate_key: str = "bitrate_kbps"):
        self._bitrate_key = bitrate_key
        self.reps = sorted(representations, key=lambda r: r[bitrate_key])
        self.r_min = self.reps[0][bitrate_key]
        self.r_max = self.reps[-1][bitrate_key]
        self.b_low = float(b_low_sec)
        self.b_high = float(b_high_sec)
        self.samples = deque(maxlen=5)

    def update_throughput(self, throughput_kbps: float) -> None:
        if throughput_kbps and throughput_kbps > 0:
            self.samples.append(float(throughput_kbps))

    def estimated_kbps(self) -> float:
        if not self.samples:
            return 0.0
        return sum(self.samples) / len(self.samples)

    def select_quality(self, buffer_sec: float = 0.0) -> dict:
        if buffer_sec <= self.b_low:
            return self.reps[0]
        if buffer_sec >= self.b_high:
            return self.reps[-1]
        frac = (buffer_sec - self.b_low) / (self.b_high - self.b_low)
        target = self.r_min + (self.r_max - self.r_min) * frac
        chosen = self.reps[0]
        for rep in self.reps:
            if rep[self._bitrate_key] <= target:
                chosen = rep
            else:
                break
        return chosen


# ----------------------------------------------------------------------------
class PredictiveABR:
    """Política 3: EWMA da vazão + penalidade por jitter.

    Dois componentes estatísticos justificados:

    1. EWMA da vazão (Exponentially Weighted Moving Average):
       Substitui a média móvel simples da Política 1. Aplica peso
       exponencialmente decrescente às amostras passadas:
           EWMA_novo = α × vazão_atual + (1 − α) × EWMA_anterior
       Com α=0,3, a amostra mais recente pesa 30%, a anterior 21%,
       e assim por diante. Resultado: reação mais rápida a mudanças
       que a média simples (que precisa de N amostras para "esquecer"
       valores antigos), sem ser tão volátil quanto usar só a última.

    2. Penalidade por jitter:
       O jitter mede a irregularidade na chegada dos chunks HTTP.
       Jitter alto significa que o tempo de download pode variar
       muito → o buffer pode drenar mais do que o esperado em uma
       única iteração ruim. Penalizar o budget proporcionalmente ao
       jitter (até 30%) torna o ABR mais conservador automaticamente
       em redes instáveis, sem ser excessivamente defensivo em redes
       estáveis (penalty ≈ 0 quando jitter ≈ 0).

           penalty = 1 − min(0.3, jitter_ewma_ms / 100)
           budget  = EWMA × safety × penalty

    Mais uma proteção mínima: se buffer < b_min, cai para qualidade
    mínima (igual à zona de emergência da Política 2). Isso evita
    rebuffering quando o buffer drena por qualquer motivo.
    """
    name = "predictive"

    def __init__(self, representations,
                 alpha: float = 0.3,
                 safety_factor: float = 0.92,
                 jitter_penalty_cap: float = 0.3,
                 jitter_ref_ms: float = 100.0,
                 b_min_sec: float = 4.0,
                 bitrate_key: str = "bitrate_kbps"):
        self._bitrate_key = bitrate_key
        self.reps = sorted(representations, key=lambda r: r[bitrate_key])
        self.alpha = float(alpha)
        self.safety_factor = float(safety_factor)
        self.jitter_penalty_cap = float(jitter_penalty_cap)
        self.jitter_ref_ms = float(jitter_ref_ms)
        self.b_min = float(b_min_sec)

        self._ewma = 0.0
        self._has_samples = False
        self._last_jitter_ms = 0.0
        # Mantém histórico curto só para o método estimated_kbps() padrão
        from collections import deque
        self.samples = deque(maxlen=5)
        # Diagnóstico
        self.last_zone = "init"
        self.last_penalty = 1.0

    def update_throughput(self, throughput_kbps: float) -> None:
        if throughput_kbps and throughput_kbps > 0:
            v = float(throughput_kbps)
            self.samples.append(v)
            if not self._has_samples:
                self._ewma = v
                self._has_samples = True
            else:
                self._ewma = self.alpha * v + (1 - self.alpha) * self._ewma

    def update_jitter(self, jitter_ewma_ms: float) -> None:
        """Chamado pelo cliente após cada download para informar o jitter."""
        if jitter_ewma_ms is not None and jitter_ewma_ms >= 0:
            self._last_jitter_ms = float(jitter_ewma_ms)

    def estimated_kbps(self) -> float:
        return self._ewma if self._has_samples else 0.0

    def select_quality(self, buffer_sec: float = 0.0) -> dict:
        # Proteção: buffer muito baixo → qualidade mínima
        if buffer_sec < self.b_min:
            self.last_zone = "emergency"
            self.last_penalty = 1.0
            return self.reps[0]

        if not self._has_samples:
            self.last_zone = "cold_start"
            self.last_penalty = 1.0
            return self.reps[0]

        # Penalidade por jitter: até `cap` (default 30%)
        raw_penalty = self._last_jitter_ms / self.jitter_ref_ms
        penalty = 1.0 - min(self.jitter_penalty_cap, raw_penalty)
        self.last_penalty = penalty

        budget = self._ewma * self.safety_factor * penalty

        self.last_zone = "normal"
        chosen = self.reps[0]
        for rep in self.reps:
            if rep[self._bitrate_key] <= budget:
                chosen = rep
            else:
                break
        return chosen


# ----------------------------------------------------------------------------
ABR_REGISTRY = {
    "rate_based":   RateBasedABR,
    "buffer_based": BufferAwareABR,   # ← Política 2 oficial (alias)
    "buffer_aware": BufferAwareABR,
    "buffer_bba":   BufferBasedBBA,   # variante teórica para experimentação
    "predictive":   PredictiveABR,    # ← Política 3
}


def make_abr(name: str, representations: List[dict], **kwargs):
    name = name.lower()
    if name not in ABR_REGISTRY:
        raise ValueError(f"política '{name}' desconhecida. "
                         f"Disponíveis: {list(ABR_REGISTRY)}")
    cls = ABR_REGISTRY[name]
    import inspect
    sig = inspect.signature(cls.__init__)
    accepted = {k: v for k, v in kwargs.items() if k in sig.parameters}
    return cls(representations, **accepted)
