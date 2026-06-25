"""
Testes locais (sem servidor) — valida BufferManager e ABR.
"""
import sys
import time

sys.path.insert(0, "/home/claude/dash_streaming")

from client.buffer_manager import BufferManager
from client.abr import RateBasedABR


def test_abr_cold_start():
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "360p", "bitrate_kbps": 400},
        {"quality": "720p", "bitrate_kbps": 1000},
        {"quality": "1080p", "bitrate_kbps": 1200},
    ]
    abr = RateBasedABR(reps)
    sel = abr.select_quality()
    assert sel["quality"] == "240p", f"cold start deveria ser 240p, veio {sel}"
    print("OK  cold-start → 240p")


def test_abr_picks_highest_under_budget():
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "360p", "bitrate_kbps": 400},
        {"quality": "720p", "bitrate_kbps": 1000},
        {"quality": "1080p", "bitrate_kbps": 1200},
    ]
    abr = RateBasedABR(reps, window_size=3, safety_factor=0.8)
    # vazões consistentes em torno de 800 kbps → budget = 800*0.8 = 640 kbps
    for v in [800, 800, 800]:
        abr.update_throughput(v)
    sel = abr.select_quality()
    # budget=640 → maior bitrate <=640 é 400 (360p)
    assert sel["quality"] == "360p", f"esperado 360p, veio {sel['quality']}"
    print(f"OK  budget=640 → 360p (vazão média={abr.estimated_kbps():.1f} kbps)")


def test_abr_oscillation():
    """Demonstra a deficiência conhecida do baseline: oscila com vazão instável.
    Usamos janela=1 para tornar a oscilação ainda mais visível."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "360p", "bitrate_kbps": 400},
        {"quality": "480p", "bitrate_kbps": 600},
        {"quality": "720p", "bitrate_kbps": 1000},
    ]
    abr = RateBasedABR(reps, window_size=1, safety_factor=0.9)
    # vazões oscilando: ora favorece 360p, ora 720p
    samples = [500, 1200, 500, 1200, 500, 1200]
    selections = []
    for v in samples:
        abr.update_throughput(v)
        selections.append(abr.select_quality()["quality"])
    print(f"OK  oscilação: vazões={samples} → seleções={selections}")
    changes = sum(1 for i in range(1, len(selections)) if selections[i] != selections[i-1])
    assert changes >= 4, f"deveria oscilar bastante, mas trocou {changes} vezes"


def test_buffer_normal():
    """Buffer cresce a cada segmento e diminui com o tempo."""
    buf = BufferManager(segment_duration_sec=2.0, max_buffer_sec=10.0, prebuffer_target_sec=2.0)
    # Adiciona 3 segmentos sem consumir tempo de download
    stall, _ = buf.consume_for_download(0.1)  # 100ms — primeiro consume, ainda não tocando
    assert stall == 0.0
    buf.add_segment()
    assert buf.level_sec() >= 1.99, f"buffer={buf.level_sec()}"
    # Agora estamos tocando. Vamos consumir + adicionar mais 1 segmento (dl rápido)
    stall, _ = buf.consume_for_download(0.1)
    assert stall == 0.0
    buf.add_segment()
    lvl = buf.level_sec()
    assert 3.6 < lvl <= 4.0, f"buffer fora do esperado: {lvl}"
    print(f"OK  buffer normal: nivel={lvl:.2f}s")


def test_buffer_stall():
    """Se o download demora mais que o buffer disponível, ocorre stall."""
    buf = BufferManager(segment_duration_sec=2.0, max_buffer_sec=10.0, prebuffer_target_sec=2.0)
    # primeiro segmento: pre-buffer → não conta como stall
    stall, _ = buf.consume_for_download(0.5)
    buf.add_segment()
    assert stall == 0.0

    # Agora estamos tocando, buffer = 2s. Simula download de 3s → stall = 1s.
    stall, after = buf.consume_for_download(3.0)
    buf.add_segment()
    assert 0.9 <= stall <= 1.1, f"stall esperado ~1s, veio {stall}"
    flag, dur = buf.last_event()
    assert flag is True
    print(f"OK  stall: stall={stall:.2f}s rebuffer_event={flag}")


def main():
    test_abr_cold_start()
    test_abr_picks_highest_under_budget()
    test_abr_oscillation()
    test_buffer_normal()
    test_buffer_stall()
    print("\nTodos os testes passaram ✓")


if __name__ == "__main__":
    pass  # entry point real fica no fim do arquivo


# ============================================================================
# Testes adicionais — Tarefa 2
# ============================================================================
from client.abr import BufferBasedBBA, BufferAwareABR, make_abr
from client.dash_client import ServerPool


def test_buffer_based_cold_start():
    """Buffer=0 → qualidade mínima."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "720p", "bitrate_kbps": 1500},
        {"quality": "1080p", "bitrate_kbps": 3000},
    ]
    abr = BufferBasedBBA(reps, b_low_sec=5, b_high_sec=20)
    assert abr.select_quality(0.0)["quality"] == "240p"
    print("OK  buffer-based cold start → 240p")


def test_buffer_based_full_buffer():
    """Buffer cheio → qualidade máxima, INDEPENDENTE de vazão."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "720p", "bitrate_kbps": 1500},
        {"quality": "1080p", "bitrate_kbps": 3000},
    ]
    abr = BufferBasedBBA(reps, b_low_sec=5, b_high_sec=20)
    # Atualiza vazão para 100 kbps (péssima) — deve ser IGNORADA pelo buffer-based
    for _ in range(5):
        abr.update_throughput(100)
    assert abr.select_quality(25.0)["quality"] == "1080p", \
        "buffer cheio deveria forçar 1080p mesmo com vazão baixa"
    print("OK  buffer-based buffer cheio → 1080p (ignora vazão)")


def test_buffer_based_linear_zone():
    """Na zona linear, a qualidade escala (não-estritamente) com o buffer."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "360p", "bitrate_kbps": 400},
        {"quality": "480p", "bitrate_kbps": 700},
        {"quality": "720p", "bitrate_kbps": 1500},
        {"quality": "1080p", "bitrate_kbps": 3000},
    ]
    abr = BufferBasedBBA(reps, b_low_sec=5, b_high_sec=20)
    levels = [5.5, 8, 12.5, 16, 19.5]
    selections = [abr.select_quality(l)["quality"] for l in levels]
    indices = [reps_index(q) for q in selections]
    # Monotônica crescente (não-estrita)
    mono = all(indices[i] >= indices[i-1] for i in range(1, len(indices)))
    assert mono, f"esperava monotônica crescente: {selections}"
    # E deve haver pelo menos uma subida de qualidade no range
    assert indices[-1] > indices[0], \
        f"esperava qualidade subir de {selections[0]} para {selections[-1]}"
    print(f"OK  buffer-based zona linear: {list(zip(levels, selections))}")


def reps_index(q):
    order = ["240p", "360p", "480p", "720p", "1080p"]
    return order.index(q) if q in order else -1


def test_buffer_based_drains_to_safety():
    """Cenário: buffer drena de 20 para 5; qualidade DEVE descer monotonicamente."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "480p", "bitrate_kbps": 700},
        {"quality": "720p", "bitrate_kbps": 1500},
        {"quality": "1080p", "bitrate_kbps": 3000},
    ]
    abr = BufferBasedBBA(reps, b_low_sec=5, b_high_sec=20)
    levels = [22, 18, 14, 10, 6, 4]
    selections = [abr.select_quality(l)["quality"] for l in levels]
    indices = [reps_index(q) for q in selections]
    # Cada nova seleção deve ser ≤ a anterior
    monotonic = all(indices[i] <= indices[i-1] for i in range(1, len(indices)))
    assert monotonic, f"esperava monotônica decrescente: {selections}"
    print(f"OK  buffer-based decresce monotonicamente: {selections}")


def test_factory():
    reps = [{"quality": "240p", "bitrate_kbps": 200}]
    a = make_abr("rate_based", reps, window_size=3, safety_factor=0.7)
    b = make_abr("buffer_bba", reps, b_low_sec=4, b_high_sec=18)
    c = make_abr("buffer_aware", reps)
    assert a.name == "rate_based"
    assert b.name == "buffer_bba"
    assert c.name == "buffer_aware"
    print("OK  factory cria as 3 políticas")


def test_server_pool_no_failover_when_first_healthy():
    pool = ServerPool([
        {"id": "A", "url": "http://srvA", "priority": 1},
        {"id": "B", "url": "http://srvB", "priority": 2},
    ])
    assert pool.current()["id"] == "A"
    assert pool.failover_count == 0
    print("OK  ServerPool: começa em A")


def test_server_pool_failover_logic():
    """Sem rede, mark_failed_and_failover não consegue health check em B,
    então retorna None — mas o estado interno é atualizado corretamente."""
    pool = ServerPool([
        {"id": "A", "url": "http://10.255.255.1", "priority": 1},  # IP inalcançável
        {"id": "B", "url": "http://10.255.255.2", "priority": 2},
    ], health_timeout=0.5)
    ev = pool.mark_failed_and_failover(reason="teste")
    # Sem rede real, ambos health checks vão falhar
    assert ev is None
    assert pool.servers[0]["healthy"] is False
    assert pool.failover_count == 0  # não migrou
    print("OK  ServerPool: marca falha mesmo quando nenhum backup responde")


# adiciona ao main
_old_main = main
def main():
    _old_main()
    print("\n--- Testes Tarefa 2 ---")
    test_buffer_based_cold_start()
    test_buffer_based_full_buffer()
    test_buffer_based_linear_zone()
    test_buffer_based_drains_to_safety()
    test_factory()
    test_server_pool_no_failover_when_first_healthy()
    test_server_pool_failover_logic()
    print("\nTodos os testes da Tarefa 2 passaram ✓")


if __name__ == "__main__":
    main()


# ============================================================================
# Testes específicos do BufferAwareABR (3 zonas) — pedido pelo feedback E2
# ============================================================================
from client.abr import BufferAwareABR


def test_buffer_aware_emergency_zone():
    """Buffer abaixo de B_MIN -> qualidade mínima, IGNORA vazão alta."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "720p", "bitrate_kbps": 1500},
        {"quality": "1080p", "bitrate_kbps": 3000},
    ]
    abr = BufferAwareABR(reps, b_min_sec=4.0, b_target_sec=15.0)
    # Alimenta vazão alta
    for _ in range(5):
        abr.update_throughput(5000)
    # Buffer baixo (emergência)
    chosen = abr.select_quality(buffer_sec=2.0)
    assert chosen["quality"] == "240p"
    assert abr.last_zone == "emergency"
    print(f"OK  buffer-aware emergência: buf=2s, vazão=5000 -> {chosen['quality']} (zone={abr.last_zone})")


def test_buffer_aware_comfortable_zone():
    """Buffer acima de TARGET -> safety relaxado (sobe qualidade)."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "720p", "bitrate_kbps": 1500},
        {"quality": "1080p", "bitrate_kbps": 3000},
    ]
    abr = BufferAwareABR(reps, b_min_sec=4.0, b_target_sec=15.0,
                         safety_normal=0.85, safety_relaxed=0.95)
    for _ in range(5):
        abr.update_throughput(1700)  # vazão suficiente para 720p com relaxed
    # Buffer alto (confortável)
    chosen_comfort = abr.select_quality(buffer_sec=20.0)
    # com safety_relaxed=0.95 -> budget=1615 -> escolhe 720p (1500)
    assert chosen_comfort["quality"] == "720p"
    assert abr.last_zone == "comfortable"
    # Com mesmo throughput e buffer normal (10s), safety_normal=0.85 -> budget=1445 -> 240p (1500>1445)
    chosen_normal = abr.select_quality(buffer_sec=10.0)
    assert chosen_normal["bitrate_kbps"] < 1500
    assert abr.last_zone == "normal"
    print(f"OK  buffer-aware confortável: buf=20s -> {chosen_comfort['quality']} (zone=comfortable)")
    print(f"OK  buffer-aware normal: buf=10s -> {chosen_normal['quality']} (zone=normal)")


def test_buffer_aware_no_throughput():
    """Sem amostras de vazão -> conservador."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "720p", "bitrate_kbps": 1500},
    ]
    abr = BufferAwareABR(reps, b_min_sec=4.0, b_target_sec=15.0)
    chosen = abr.select_quality(buffer_sec=10.0)
    assert chosen["quality"] == "240p"
    assert abr.last_zone == "no_throughput"
    print(f"OK  buffer-aware sem vazão -> {chosen['quality']} (zone=no_throughput)")


print("--- Testes BufferAware ---")
test_buffer_aware_emergency_zone()
test_buffer_aware_comfortable_zone()
test_buffer_aware_no_throughput()
print("Testes BufferAware OK")


# ============================================================================
# Testes da Política 3 — Predictive (EWMA + jitter penalty)
# ============================================================================
from client.abr import PredictiveABR


def test_predictive_cold_start():
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "720p", "bitrate_kbps": 1500},
    ]
    abr = PredictiveABR(reps)
    assert abr.select_quality(buffer_sec=10.0)["quality"] == "240p"
    assert abr.last_zone == "cold_start"
    print("OK  predictive cold-start → 240p")


def test_predictive_ewma_responds_faster_than_mean():
    """EWMA reage mais rápido que a média a uma queda brusca."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "480p", "bitrate_kbps": 700},
        {"quality": "720p", "bitrate_kbps": 1500},
    ]
    abr = PredictiveABR(reps, alpha=0.3, safety_factor=0.92)
    # Histórico de vazão alta
    for _ in range(5):
        abr.update_throughput(2000)
    abr.update_jitter(0.0)
    q_before = abr.select_quality(buffer_sec=10.0)["quality"]
    # Vazão cai bruscamente
    abr.update_throughput(500)
    abr.update_jitter(0.0)
    q_after = abr.select_quality(buffer_sec=10.0)["quality"]
    # EWMA pós-queda: 0.3*500 + 0.7*2000 = 1550 kbps
    # budget = 1550 * 0.92 = 1426 kbps
    # → maior bitrate ≤ 1426 = 700 (480p)
    # Já media simples não cairia tanto: (4*2000 + 500)/5 = 1700
    assert q_before == "720p" and q_after == "480p", \
        f"esperava 720p→480p, veio {q_before}→{q_after}"
    print(f"OK  predictive EWMA reage rápido: {q_before} → {q_after} após uma amostra ruim")


def test_predictive_jitter_penalty():
    """Jitter alto reduz a qualidade selecionada."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "480p", "bitrate_kbps": 700},
        {"quality": "720p", "bitrate_kbps": 1500},
    ]
    abr = PredictiveABR(reps, alpha=0.3, safety_factor=0.92,
                        jitter_penalty_cap=0.3, jitter_ref_ms=100.0)
    # Vazão estável de 1700 kbps
    for _ in range(5):
        abr.update_throughput(1700)

    # Sem jitter: budget = 1700 * 0.92 * 1.0 = 1564 → 720p (1500)
    abr.update_jitter(0.0)
    q_low_jit = abr.select_quality(buffer_sec=10.0)["quality"]
    pen_low = abr.last_penalty

    # Jitter alto (50 ms): penalty = 1 - 0.5 = 0.5? não, cap=0.3, então 0.7
    # budget = 1700 * 0.92 * 0.7 = 1095 → 480p (700)
    abr.update_jitter(50.0)
    q_hi_jit = abr.select_quality(buffer_sec=10.0)["quality"]
    pen_hi = abr.last_penalty

    assert q_low_jit == "720p", f"sem jitter esperava 720p, veio {q_low_jit}"
    assert q_hi_jit == "480p", f"com jitter esperava 480p, veio {q_hi_jit}"
    assert pen_low > pen_hi, f"penalty deveria reduzir com jitter alto: {pen_low} > {pen_hi}"
    print(f"OK  predictive jitter penalty: jitter=0 → {q_low_jit} (pen={pen_low:.2f}), "
          f"jitter=50 → {q_hi_jit} (pen={pen_hi:.2f})")


def test_predictive_emergency():
    """Buffer < b_min → qualidade mínima, ignora vazão."""
    reps = [
        {"quality": "240p", "bitrate_kbps": 200},
        {"quality": "720p", "bitrate_kbps": 1500},
    ]
    abr = PredictiveABR(reps, b_min_sec=4.0)
    for _ in range(5):
        abr.update_throughput(5000)
    abr.update_jitter(0.0)
    # Buffer baixo
    chosen = abr.select_quality(buffer_sec=2.0)["quality"]
    assert chosen == "240p"
    assert abr.last_zone == "emergency"
    print(f"OK  predictive emergência (buf<4s) → 240p mesmo com vazão alta")


print("--- Testes Política 3 (Predictive) ---")
test_predictive_cold_start()
test_predictive_ewma_responds_faster_than_mean()
test_predictive_jitter_penalty()
test_predictive_emergency()
print("Testes Política 3 OK")
