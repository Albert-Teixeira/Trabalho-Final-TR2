"""
Entry point CLI do cliente DASH.

Uso:
    # Política 1 — Rate-Based baseline (Tarefa 1)
    python run_client.py --policy rate_based --csv out/p1.csv

    # Política 2 — Buffer-Based BBA-like (Tarefa 2)
    python run_client.py --policy buffer_based --csv out/p2.csv

    # Hybrid (vazão + buffer)
    python run_client.py --policy hybrid --csv out/p3.csv

Failover é automático: se um servidor falhar, o cliente consulta /health do
próximo e migra.
"""

import argparse
import sys

from client import DASHClient, ABR_REGISTRY


def main():
    p = argparse.ArgumentParser(description="Cliente DASH adaptativo")
    p.add_argument("--server", default="http://137.131.178.229:8080",
                   help="URL do servidor primário (default: principal do projeto)")
    p.add_argument("--manifest-path", default="/manifest",
                   help="Caminho do manifest no servidor")
    p.add_argument("--health-path", default="/health",
                   help="Caminho do endpoint de health check")
    p.add_argument("--csv", default="out/run.csv",
                   help="Caminho do CSV de saída")
    p.add_argument("--policy", default="rate_based",
                   choices=list(ABR_REGISTRY.keys()),
                   help="Política ABR a usar")
    # Hiperparâmetros Rate-Based
    p.add_argument("--window", type=int, default=5,
                   help="Janela de vazão (rate_based / buffer_aware)")
    p.add_argument("--safety", type=float, default=0.92,
                   help="Fator de segurança (rate_based). Default 0.92.")
    # Hiperparâmetros Buffer-Aware (Política 2)
    p.add_argument("--b-min", type=float, default=4.0,
                   help="Buffer mínimo (s); abaixo disso = emergência -> qualidade mínima")
    p.add_argument("--b-target", type=float, default=15.0,
                   help="Buffer alvo (s); acima disso = confortável -> safety relaxado")
    p.add_argument("--safety-normal", type=float, default=0.85,
                   help="Safety na zona normal da Política 2 (default 0.85)")
    p.add_argument("--safety-relaxed", type=float, default=0.95,
                   help="Safety na zona confortável da Política 2 (default 0.95)")
    # Hiperparâmetros BBA puro (variante experimental)
    p.add_argument("--b-low", type=float, default=5.0,
                   help="(buffer_bba apenas) Buffer abaixo do qual escolhe mínima")
    p.add_argument("--b-high", type=float, default=20.0,
                   help="(buffer_bba apenas) Buffer acima do qual escolhe máxima")
    # Hiperparâmetros Predictive (Política 3)
    p.add_argument("--predictive-alpha", type=float, default=0.3,
                   help="(predictive) Peso da amostra atual no EWMA da vazão (default 0.3)")
    p.add_argument("--jitter-penalty-cap", type=float, default=0.3,
                   help="(predictive) Máximo de penalidade por jitter (default 0.3 = 30%)")
    p.add_argument("--jitter-ref-ms", type=float, default=100.0,
                   help="(predictive) Jitter de referência: penalty=jitter_ms/ref (default 100)")
    # Buffer
    p.add_argument("--max-buffer", type=float, default=30.0,
                   help="Buffer máximo em segundos")
    p.add_argument("--prebuffer-target", type=float, default=15.0,
                   help="Buffer alvo antes de iniciar playback (s)")
    p.add_argument("--max-segments", type=int, default=None,
                   help="Limita nº de segmentos baixados")
    p.add_argument("--no-playback-sim", action="store_true",
                   help="Desativa simulação de playback. Default: ativo.")
    p.add_argument("--quiet", action="store_true",
                   help="Não imprime log por segmento")
    p.add_argument("--index-mode", default=None,
                   choices=[None, "append", "none", "query"],
                   help="Forma de URL do segmento. Se ausente, auto-detect.")
    args = p.parse_args()

    cli = DASHClient(
        server_url=args.server,
        csv_path=args.csv,
        manifest_path=args.manifest_path,
        health_path=args.health_path,
        policy_name=args.policy,
        abr_window=args.window,
        abr_safety=args.safety,
        b_min_sec=args.b_min,
        b_target_sec=args.b_target,
        safety_normal=args.safety_normal,
        safety_relaxed=args.safety_relaxed,
        b_low_sec=args.b_low,
        b_high_sec=args.b_high,
        predictive_alpha=args.predictive_alpha,
        jitter_penalty_cap=args.jitter_penalty_cap,
        jitter_ref_ms=args.jitter_ref_ms,
        max_buffer_sec=args.max_buffer,
        prebuffer_target_sec=args.prebuffer_target,
        max_segments=args.max_segments,
        verbose=not args.quiet,
        segment_template_override=args.index_mode,
    )
    cli.simulate_playback = not args.no_playback_sim
    try:
        cli.run()
    except KeyboardInterrupt:
        print("\n[client] interrompido pelo usuário", file=sys.stderr)


if __name__ == "__main__":
    main()
