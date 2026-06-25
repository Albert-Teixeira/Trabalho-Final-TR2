"""
Gera gráficos a partir do CSV produzido pelo cliente.

Gráficos produzidos:
  1. Vazão (medida) por segmento + bitrate da qualidade escolhida
  2. Qualidade selecionada (steps) por segmento
  3. Nível do buffer ao longo dos segmentos + marcações de rebuffering
  4. Jitter (network + EWMA) ao longo dos segmentos

Uso:
    python plot.py out/run_rate_based.csv [--outdir out/figs]
"""

import argparse
import csv
import os
import sys

try:
    import matplotlib.pyplot as plt
except ImportError:
    print("[erro] matplotlib não instalado. Rode: pip install matplotlib")
    sys.exit(1)


# Ordem canônica das qualidades (para o eixo y categórico)
QUALITY_ORDER = ["240p", "360p", "480p", "720p", "1080p"]


def load_csv(path):
    rows = []
    with open(path, "r", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            rows.append(r)
    return rows


def _f(rows, key, cast=float):
    return [cast(r[key]) for r in rows]


def plot_all(csv_path, outdir):
    os.makedirs(outdir, exist_ok=True)
    rows = load_csv(csv_path)
    if not rows:
        print(f"[plot] CSV vazio: {csv_path}")
        return

    seg     = _f(rows, "segment", int)
    vazao   = _f(rows, "vazao_kbps")
    bitrate = _f(rows, "bitrate_kbps")
    buffer_ = _f(rows, "buffer_level_s")
    rebuf   = _f(rows, "rebuffer_event", int)
    stall   = _f(rows, "stall_duration_s")
    jit_net = _f(rows, "jitter_network_ms")
    jit_ew  = _f(rows, "jitter_ewma_ms")
    qual    = [r["quality"] for r in rows]

    # --- 1) vazão vs bitrate escolhido ----------------------------------
    fig, ax = plt.subplots(figsize=(10, 4.5))
    ax.plot(seg, vazao, label="Vazão medida (kbps)", marker="o", markersize=3)
    ax.step(seg, bitrate, where="post", label="Bitrate escolhido (kbps)",
            linestyle="--", color="tab:orange")
    ax.set_xlabel("Segmento")
    ax.set_ylabel("kbps")
    ax.set_title("Vazão medida vs. bitrate escolhido pelo ABR (Rate-Based)")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    p1 = os.path.join(outdir, "throughput_vs_bitrate.png")
    fig.savefig(p1, dpi=120)
    plt.close(fig)

    # --- 2) qualidade selecionada (categórico) --------------------------
    fig, ax = plt.subplots(figsize=(10, 3.5))
    # Mapeia qualidade para índice na ordem canônica
    present = [q for q in QUALITY_ORDER if q in qual] or sorted(set(qual))
    q_to_idx = {q: i for i, q in enumerate(present)}
    y = [q_to_idx.get(q, -1) for q in qual]
    ax.step(seg, y, where="post", color="tab:green")
    ax.set_yticks(range(len(present)))
    ax.set_yticklabels(present)
    ax.set_xlabel("Segmento")
    ax.set_ylabel("Qualidade")
    ax.set_title("Qualidade selecionada por segmento")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    p2 = os.path.join(outdir, "quality_over_time.png")
    fig.savefig(p2, dpi=120)
    plt.close(fig)

    # --- 3) buffer + rebuffering ---------------------------------------
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(seg, buffer_, label="Buffer (s)", color="tab:blue")
    ax.set_xlabel("Segmento")
    ax.set_ylabel("Buffer (s)")
    ax.set_title("Nível do buffer ao longo do tempo")
    ax.grid(alpha=0.3)
    # Marca eventos de rebuffer
    rebuf_segs = [s for s, r in zip(seg, rebuf) if r]
    if rebuf_segs:
        for rs in rebuf_segs:
            ax.axvline(rs, color="red", alpha=0.25, linestyle=":")
        ax.scatter(rebuf_segs,
                   [buffer_[seg.index(s)] for s in rebuf_segs],
                   color="red", zorder=5, label="Rebuffer event")
    ax.legend()
    fig.tight_layout()
    p3 = os.path.join(outdir, "buffer_level.png")
    fig.savefig(p3, dpi=120)
    plt.close(fig)

    # --- 4) jitter ------------------------------------------------------
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(seg, jit_net, label="Jitter inter-chunk (ms)", marker="o", markersize=3)
    ax.plot(seg, jit_ew, label="Jitter EWMA entre segmentos (ms)", linestyle="--")
    ax.set_xlabel("Segmento")
    ax.set_ylabel("ms")
    ax.set_title("Variação de atraso (jitter)")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    p4 = os.path.join(outdir, "jitter.png")
    fig.savefig(p4, dpi=120)
    plt.close(fig)

    # --- resumo ---------------------------------------------------------
    total_rebuf = sum(rebuf)
    total_stall = sum(stall)
    avg_vazao = sum(vazao) / len(vazao) if vazao else 0
    avg_bitr = sum(bitrate) / len(bitrate) if bitrate else 0
    print("=" * 60)
    print(f"CSV:                {csv_path}")
    print(f"Segmentos:          {len(rows)}")
    print(f"Vazão média:        {avg_vazao:.1f} kbps")
    print(f"Bitrate médio:      {avg_bitr:.1f} kbps")
    print(f"Trocas de qualidade:{sum(1 for i in range(1,len(qual)) if qual[i]!=qual[i-1])}")
    print(f"Rebuffer events:    {total_rebuf}")
    print(f"Stall total:        {total_stall:.2f} s")
    print(f"Figuras geradas:")
    for p in (p1, p2, p3, p4):
        print(f"  - {p}")
    print("=" * 60)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("csv")
    p.add_argument("--outdir", default="out/figs")
    args = p.parse_args()
    plot_all(args.csv, args.outdir)


if __name__ == "__main__":
    main()
