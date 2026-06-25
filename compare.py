"""
Compara duas (ou mais) corridas — útil para Tarefa 2.

Uso típico:
    python run_client.py --policy rate_based   --csv out/p1.csv
    python run_client.py --policy buffer_based --csv out/p2.csv
    python compare.py out/p1.csv out/p2.csv --labels "Rate-Based" "Buffer-Based"

Gera 4 figuras sobrepostas:
    - throughput.png    : vazão medida × bitrate escolhido
    - quality.png       : qualidade selecionada ao longo do tempo
    - buffer.png        : nível do buffer + eventos de rebuffer
    - jitter.png        : jitter_network + jitter_ewma

E imprime um quadro-resumo com métricas de QoE.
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


QUALITY_ORDER = ["240p", "360p", "480p", "720p", "1080p"]
COLORS = ["tab:blue", "tab:red", "tab:green", "tab:orange", "tab:purple"]


def load_csv(path):
    rows = []
    with open(path, "r", newline="") as f:
        for r in csv.DictReader(f):
            rows.append(r)
    return rows


def col(rows, key, cast=float):
    return [cast(r[key]) for r in rows]


def summary(rows):
    if not rows:
        return {}
    seg = col(rows, "segment", int)
    vazao = col(rows, "vazao_kbps")
    bitr = col(rows, "bitrate_kbps")
    qual = [r["quality"] for r in rows]
    rebuf = col(rows, "rebuffer_event", int)
    stall = col(rows, "stall_duration_s")
    failovers = col(rows, "failover_total", int)
    n = len(rows)
    switches = sum(1 for i in range(1, n) if qual[i] != qual[i - 1])
    return {
        "n": n,
        "avg_vazao": sum(vazao) / n,
        "avg_bitrate": sum(bitr) / n,
        "quality_switches": switches,
        "rebuffer_events": sum(rebuf),
        "total_stall_s": sum(stall),
        "max_failover": max(failovers) if failovers else 0,
        "qual_min": min(qual, key=lambda q: QUALITY_ORDER.index(q)
                        if q in QUALITY_ORDER else 99),
        "qual_max": max(qual, key=lambda q: QUALITY_ORDER.index(q)
                        if q in QUALITY_ORDER else -1),
    }


def plot_throughput_vs_bitrate(runs, labels, outdir):
    fig, ax = plt.subplots(figsize=(10, 5))
    for (rows, label, color) in zip(runs, labels, COLORS):
        seg = col(rows, "segment", int)
        ax.plot(seg, col(rows, "vazao_kbps"),
                marker="o", markersize=3, alpha=0.5,
                color=color, label=f"{label} – vazão")
        ax.step(seg, col(rows, "bitrate_kbps"), where="post",
                color=color, linestyle="--",
                label=f"{label} – bitrate escolhido")
    ax.set_xlabel("Segmento")
    ax.set_ylabel("kbps")
    ax.set_title("Vazão medida vs. bitrate escolhido")
    ax.grid(alpha=0.3)
    ax.legend(loc="best", fontsize=9)
    fig.tight_layout()
    path = os.path.join(outdir, "throughput.png")
    fig.savefig(path, dpi=120)
    plt.close(fig)
    return path


def plot_quality(runs, labels, outdir):
    fig, ax = plt.subplots(figsize=(10, 4))
    all_q = set()
    for rows in runs:
        all_q.update(r["quality"] for r in rows)
    present = [q for q in QUALITY_ORDER if q in all_q] or sorted(all_q)
    q_to_i = {q: i for i, q in enumerate(present)}

    for (rows, label, color) in zip(runs, labels, COLORS):
        seg = col(rows, "segment", int)
        y = [q_to_i.get(r["quality"], -1) for r in rows]
        ax.step(seg, y, where="post", label=label, color=color, linewidth=2)
    ax.set_yticks(range(len(present)))
    ax.set_yticklabels(present)
    ax.set_xlabel("Segmento")
    ax.set_ylabel("Qualidade")
    ax.set_title("Qualidade selecionada por segmento")
    ax.grid(alpha=0.3)
    ax.legend(loc="best")
    fig.tight_layout()
    path = os.path.join(outdir, "quality.png")
    fig.savefig(path, dpi=120)
    plt.close(fig)
    return path


def plot_buffer(runs, labels, outdir):
    fig, ax = plt.subplots(figsize=(10, 4.5))
    for (rows, label, color) in zip(runs, labels, COLORS):
        seg = col(rows, "segment", int)
        buf = col(rows, "buffer_level_s")
        rebuf = col(rows, "rebuffer_event", int)
        ax.plot(seg, buf, color=color, label=f"{label} – buffer")
        rebuf_segs = [s for s, r in zip(seg, rebuf) if r]
        if rebuf_segs:
            ax.scatter(rebuf_segs,
                       [buf[seg.index(s)] for s in rebuf_segs],
                       color=color, marker="x", s=80, zorder=5,
                       label=f"{label} – rebuffer ({len(rebuf_segs)})")
    ax.set_xlabel("Segmento")
    ax.set_ylabel("Buffer (s)")
    ax.set_title("Nível do buffer e eventos de rebuffer")
    ax.grid(alpha=0.3)
    ax.legend(loc="best")
    fig.tight_layout()
    path = os.path.join(outdir, "buffer.png")
    fig.savefig(path, dpi=120)
    plt.close(fig)
    return path


def plot_jitter(runs, labels, outdir):
    fig, ax = plt.subplots(figsize=(10, 4))
    for (rows, label, color) in zip(runs, labels, COLORS):
        seg = col(rows, "segment", int)
        ax.plot(seg, col(rows, "jitter_network_ms"),
                color=color, alpha=0.5, label=f"{label} – jitter inter-chunk")
        ax.plot(seg, col(rows, "jitter_ewma_ms"),
                color=color, linestyle="--",
                label=f"{label} – jitter EWMA")
    ax.set_xlabel("Segmento")
    ax.set_ylabel("ms")
    ax.set_title("Jitter")
    ax.grid(alpha=0.3)
    ax.legend(loc="best", fontsize=9)
    fig.tight_layout()
    path = os.path.join(outdir, "jitter.png")
    fig.savefig(path, dpi=120)
    plt.close(fig)
    return path


def print_summary_table(runs, labels):
    print("\n" + "=" * 78)
    print(f"{'Métrica':<28}" + "".join(f"{l:>16}" for l in labels))
    print("-" * 78)
    summaries = [summary(r) for r in runs]
    rows = [
        ("Segmentos baixados",      "n",                lambda v: f"{v:>16d}"),
        ("Vazão média (kbps)",       "avg_vazao",        lambda v: f"{v:>16.1f}"),
        ("Bitrate médio (kbps)",     "avg_bitrate",      lambda v: f"{v:>16.1f}"),
        ("Trocas de qualidade",     "quality_switches", lambda v: f"{v:>16d}"),
        ("Qualidade mínima",         "qual_min",         lambda v: f"{v:>16}"),
        ("Qualidade máxima",         "qual_max",         lambda v: f"{v:>16}"),
        ("Eventos de rebuffer",     "rebuffer_events",  lambda v: f"{v:>16d}"),
        ("Tempo total stall (s)",   "total_stall_s",    lambda v: f"{v:>16.2f}"),
        ("Failovers acumulados",    "max_failover",     lambda v: f"{v:>16d}"),
    ]
    for label, key, fmt in rows:
        print(f"{label:<28}" + "".join(fmt(s[key]) for s in summaries))
    print("=" * 78)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("csvs", nargs="+", help="CSVs a comparar")
    p.add_argument("--labels", nargs="*", default=None,
                   help="Rótulos (um por CSV). Default: nome do arquivo.")
    p.add_argument("--outdir", default="out/compare",
                   help="Pasta de saída das figuras")
    args = p.parse_args()

    if args.labels and len(args.labels) != len(args.csvs):
        print(f"[erro] {len(args.labels)} rótulos para {len(args.csvs)} CSVs")
        sys.exit(1)

    labels = args.labels or [os.path.splitext(os.path.basename(p))[0]
                             for p in args.csvs]
    runs = [load_csv(p) for p in args.csvs]
    os.makedirs(args.outdir, exist_ok=True)

    paths = [
        plot_throughput_vs_bitrate(runs, labels, args.outdir),
        plot_quality(runs, labels, args.outdir),
        plot_buffer(runs, labels, args.outdir),
        plot_jitter(runs, labels, args.outdir),
    ]
    print_summary_table(runs, labels)
    print("\nFiguras geradas:")
    for path in paths:
        print(f"  - {path}")


if __name__ == "__main__":
    main()
