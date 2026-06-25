"""
BufferManager
=============

Modelo de buffer padrão de streaming adaptativo:

    buffer (s) += segment_duration   a cada segmento recebido
    buffer (s) -= delta_wall_time    continuamente (consumo de playback)

Quando o buffer chega a zero, o player precisa pausar (stall / rebuffering)
até que ao menos 1 segmento esteja disponível novamente.

Como o cliente é sequencial (baixa um segmento por vez), o "consumo" do
buffer durante o download é simplesmente o tempo de download. Se o tempo
de download de um segmento for maior do que o buffer disponível
imediatamente antes dele, ocorre um STALL cuja duração é

    stall = max(0, download_time - buffer_before)
"""

import threading
import time


class BufferManager:
    def __init__(self, segment_duration_sec: float,
                 max_buffer_sec: float = 30.0,
                 prebuffer_target_sec: float = 15.0):
        self.segment_duration = float(segment_duration_sec)
        self.max_buffer = float(max_buffer_sec)
        # Antes de atingir esse nível, o player NÃO toca (fase de enchimento)
        self.prebuffer_target = float(prebuffer_target_sec)

        self._buffer_sec = 0.0
        self._last_tick = time.monotonic()
        self._lock = threading.Lock()

        # Estado de playback
        self._playing = False
        self._playback_started = False

        # Contadores
        self._rebuffer_events = 0
        self._rebuffer_total = 0.0
        self._last_stall_duration = 0.0   # stall do segmento mais recente
        self._last_rebuffer_flag = False  # houve rebuffer no segmento mais recente?

    # ------------------------------------------------------------------ #
    def _tick(self):
        """Aplica consumo pelo tempo decorrido. Chamar SOB lock."""
        now = time.monotonic()
        dt = now - self._last_tick
        self._last_tick = now
        if self._playing and self._buffer_sec > 0:
            self._buffer_sec = max(0.0, self._buffer_sec - dt)
            if self._buffer_sec == 0.0:
                self._playing = False

    # ------------------------------------------------------------------ #
    # API
    # ------------------------------------------------------------------ #
    def level_sec(self) -> float:
        with self._lock:
            self._tick()
            return self._buffer_sec

    def can_play(self) -> bool:
        """True se há pelo menos 1 segmento no buffer (continuous play)."""
        return self.level_sec() >= self.segment_duration

    def is_playing(self) -> bool:
        with self._lock:
            self._tick()
            return self._playing

    # ------------------------------------------------------------------ #
    def consume_for_download(self, download_time_sec: float) -> tuple[float, float]:
        """
        Chamado JUSTAMENTE ANTES de adicionar um segmento recém-baixado.

        Subtrai `download_time_sec` do buffer (consumido durante o download).
        Se o tempo de download for maior do que o buffer disponível, ocorre
        STALL e o seu tempo é contabilizado em rebuffer_total.

        NOTA: NÃO chamamos `_tick()` aqui — o tempo decorrido durante o
        download é informado explicitamente via `download_time_sec` e seria
        descontado duas vezes se `_tick` calculasse via relógio.

        Retorna (stall_duration_sec, buffer_after_consume_sec)
        """
        with self._lock:
            stall = 0.0
            if not self._playing:
                # Estamos em pré-buffer ou em rebuffer: não consumimos buffer
                # durante o download. Mas se já tínhamos iniciado playback
                # antes, todo o tempo de download conta como rebuffer.
                if self._playback_started:
                    stall = download_time_sec
            else:
                if download_time_sec <= self._buffer_sec:
                    self._buffer_sec -= download_time_sec
                    if self._buffer_sec == 0.0:
                        self._playing = False
                else:
                    stall = download_time_sec - self._buffer_sec
                    self._buffer_sec = 0.0
                    self._playing = False

            # Contabiliza evento de rebuffer (após o playback ter começado)
            self._last_stall_duration = stall
            self._last_rebuffer_flag = stall > 0
            if stall > 0:
                self._rebuffer_events += 1
                self._rebuffer_total += stall

            # Marca o relógio para o instante atual (fim do download)
            self._last_tick = time.monotonic()
            return stall, self._buffer_sec

    def add_segment(self):
        """Chamado depois de consume_for_download: insere 1 segmento no buffer.

        Não inicia o playback até o buffer atingir prebuffer_target — assim
        o cliente baixa vários segmentos seguidos no início (fase de
        enchimento) antes de começar a "tocar" e esperar entre downloads.
        """
        with self._lock:
            self._buffer_sec = min(self.max_buffer,
                                   self._buffer_sec + self.segment_duration)
            # Inicia playback só ao atingir o alvo de pré-buffer
            if not self._playing and self._buffer_sec >= self.prebuffer_target:
                self._playing = True
                self._playback_started = True
            self._last_tick = time.monotonic()

    # ------------------------------------------------------------------ #
    def consume_during_playback(self, wait_sec: float) -> float:
        """
        Chamado DEPOIS de add_segment, durante a "espera de playback" do
        cliente. Simula o player consumindo o buffer enquanto o cliente
        está parado entre downloads.

        NOTA: não chamamos `_tick()` aqui porque `add_segment` acabou de
        ressincronizar `_last_tick`. Só desconta `wait_sec` diretamente.

        Retorna o nível do buffer após o consumo.
        """
        if wait_sec <= 0:
            return self.level_sec()
        with self._lock:
            if self._playing:
                self._buffer_sec = max(0.0, self._buffer_sec - wait_sec)
                if self._buffer_sec == 0.0:
                    self._playing = False
            # Marca o relógio para o instante atual (depois do sleep)
            self._last_tick = time.monotonic()
            return self._buffer_sec

    # ------------------------------------------------------------------ #
    def last_event(self) -> tuple[bool, float]:
        """Retorna (rebuffer_event, stall_duration_sec) do último segmento."""
        return self._last_rebuffer_flag, self._last_stall_duration

    def stats(self):
        with self._lock:
            self._tick()
            return {
                "buffer_sec": self._buffer_sec,
                "playing": self._playing,
                "rebuffer_events": self._rebuffer_events,
                "rebuffer_total_sec": self._rebuffer_total,
                "playback_started": self._playback_started,
            }
