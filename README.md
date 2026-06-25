# DASH Streaming Adaptativo — Tarefas 1, 2 e 3

Cliente DASH em **Python puro** (matplotlib só para gráficos). Suporta:

- **Política 1**: Rate-Based ABR (baseline) — Tarefa 1
- **Política 2**: Buffer-Aware ABR (3 zonas) — Tarefa 2
- **Política 3**: Predictive ABR (EWMA + jitter penalty) — Tarefa 3
- **Failover automático** entre servidores via health check — Tarefa 2

## Estrutura

```
dash_streaming/
├── client/
│   ├── __init__.py
│   ├── abr.py              # 3 políticas + factory
│   ├── buffer_manager.py   # gestão do buffer + rebuffering
│   ├── dash_client.py      # cliente + ServerPool (failover)
│   └── metrics.py          # SegmentRecord + CSV
├── run_client.py           # CLI (todas as políticas)
├── plot.py                 # gráficos de uma corrida
├── compare.py              # gráficos sobrepostos de duas+ corridas
├── test_local.py           # testes unitários
└── README.md
```

## Instalação

```bash
pip install matplotlib   # só p/ plot.py e compare.py
```

## Como rodar

### Política 1 — Rate-Based (Tarefa 1)
```bash
python run_client.py --policy rate_based \
  --server http://137.131.178.229:8080 \
  --csv out/p1.csv
```

### Política 2 — Buffer-Based (Tarefa 2)
```bash
python run_client.py --policy buffer_based \
  --server http://137.131.178.229:8080 \
  --csv out/p2.csv
```

### Política 3 — Predictive (Tarefa 3)
```bash
python run_client.py --policy predictive \
  --server http://137.131.178.229:8080 \
  --csv out/p3.csv
```

### Comparar as três políticas
```bash
python compare.py out/p1.csv out/p2.csv out/p3.csv \
  --labels "Rate-Based" "Buffer-Aware" "Predictive" \
  --outdir out/compare
```

### Flags principais

| Flag | Default | Aplicável a | Descrição |
|---|---|---|---|
| `--policy` | `rate_based` | — | `rate_based` \| `buffer_based` \| `hybrid` |
| `--server` | servidor do projeto | — | URL do servidor primário |
| `--manifest-path` | `/manifest` | — | Path do manifest |
| `--health-path` | `/health` | — | Path do endpoint de health check |
| `--csv` | `out/run.csv` | — | Arquivo de saída |
| `--window` | `5` | rate_based, hybrid | Janela de vazão (segmentos) |
| `--safety` | `0.8` | rate_based, hybrid | Fator de segurança |
| `--b-low` | `5.0` | buffer_based, hybrid | Buffer (s) abaixo do qual vai p/ qualidade mínima |
| `--b-high` | `20.0` | buffer_based, hybrid | Buffer (s) acima do qual vai p/ qualidade máxima |
| `--max-buffer` | `30.0` | todas | Buffer máximo (s) |
| `--max-segments` | manifest | — | Limita corrida (útil em testes) |
| `--index-mode` | auto-detect | — | `append` \| `none` \| `query` |
| `--quiet` | off | — | Suprime log por segmento |

## Política 2 — Buffer-Based BBA-like

Inspirado no algoritmo de Huang et al. (Netflix, SIGCOMM 2014). Decide a
qualidade a partir do **nível do buffer**, não da vazão:

```
buffer ≤ B_LOW           → qualidade mínima
buffer ≥ B_HIGH          → qualidade máxima
B_LOW < buffer < B_HIGH  → bitrate alvo = R_min + (R_max - R_min) ·
                                          (buffer - B_LOW) / (B_HIGH - B_LOW)
                            (escolhe a maior representação ≤ alvo)
```

**Por que isso resolve as deficiências do baseline:**

| Deficiência do Rate-Based | Comportamento do Buffer-Based |
|---|---|
| Cold start sub-utiliza banda | Cold start *também* é conservador, mas sobe gradualmente sem precisar de janela cheia |
| Reage tarde a quedas (espera N amostras na média) | Drenagem do buffer → cai qualidade *preventivamente* |
| Reage tarde a subidas (amostras antigas envenenam a média) | Buffer enche rápido → sobe quase imediatamente |
| Ignora informação do buffer | É **definido em função do buffer** |
| Oscila perto de limiares | Histerese natural via zona linear |

## Política 3 — Predictive ABR (EWMA + jitter penalty)

Política estatística com dois componentes analíticos justificados:

**1. EWMA da vazão (Exponentially Weighted Moving Average)**

Substitui a média móvel simples da Política 1 por uma média ponderada que dá mais peso a amostras recentes:

```
EWMA_novo = α × vazão_atual + (1 − α) × EWMA_anterior     (α = 0,3)
```

**Justificativa:** a média simples trata todas as N amostras com peso igual. EWMA reage mais rápido a mudanças porque o passado é "esquecido" exponencialmente. Com α=0,3, a amostra mais recente pesa 30%, a anterior 21%, a antes dela 14,7%. Reação mais rápida que a média móvel, sem ser tão volátil quanto usar só a última amostra.

**2. Penalidade por jitter**

O jitter mede irregularidade na chegada dos chunks. Jitter alto significa que o tempo de download pode variar muito → maior risco de drenar o buffer em uma iteração ruim. A política penaliza o budget proporcionalmente ao jitter:

```
penalty = 1 − min(0.3, jitter_ewma_ms / 100)
budget  = EWMA × safety × penalty
```

Em rede estável (jitter ≈ 0), penalty ≈ 1.0 e a política se comporta como Rate-Based com EWMA. Em rede instável (jitter ≥ 30ms), a penalidade reduz progressivamente o budget — até o cap de 30% — tornando o ABR mais conservador.

**3. Proteção mínima de buffer**

Se buffer < B_MIN (4s), cai para qualidade mínima independente do que indica a vazão. Evita rebuffering em transientes.

**Por que essa política é superior ao baseline:**

| Característica | Rate-Based (P1) | Predictive (P3) |
|---|---|---|
| Sensibilidade a amostra ruim isolada | Alta (média sobe/cai com ela) | Baixa (EWMA filtra) |
| Reação a mudança sustentada de vazão | Lenta (precisa preencher janela) | Rápida (poucas amostras mudam EWMA) |
| Trata jitter | Não | Sim (penalty proporcional) |
| Trata buffer | Não | Mínima (apenas emergência) |



Lê todos os servidores do manifest, ordenados por prioridade. Loop:

1. Tenta baixar do servidor atual.
2. Em falha (`HTTPError` 4xx/5xx exceto 404 no 1º try, `URLError`,
   `TimeoutError`, `ConnectionError`, `OSError`) → consulta `GET /health`
   do próximo servidor saudável.
3. Se `/health` responde 200 → migra e **re-tenta o mesmo segmento** no
   novo servidor. Registra `failover_total += 1`.
4. Se nenhum backup responde → aborta a corrida.

**Métricas relevantes para o relatório (campos do CSV):**
- `server_id` — em qual servidor cada segmento foi baixado
- `failover_total` — contagem acumulada de failovers
- `buffer_can_play` — se o buffer no momento da decisão era suficiente
  para absorver a troca sem rebuffer

**O log também imprime a duração do failover em milissegundos**, ex.:
```
[client] FAILOVER A -> srv-B em 1 ms (motivo: HTTP 500); re-tentando segmento 4
```

## Análise das duas políticas — exemplo do mock duplo

Cenário: servidor A em :18080 falha após 4 segmentos; servidor B em :18081
sempre saudável; banda 1200 kbps; mesma corrida com cada política.

| Métrica | Rate-Based (P1) | Buffer-Based (P2) |
|---|---|---|
| Bitrate médio (kbps) | 658 | **794** |
| Qualidade máxima | 480p | **720p** |
| Trocas de qualidade | 1 | 8 |
| Rebuffer events | 0 | 0 |
| Failovers | 1 | 1 |

A P2 obteve qualidade 21% maior em média, atingindo 720p, sem causar
rebuffer. O custo: mais trocas de qualidade (8 vs 1). Esse trade-off entre
**qualidade média** e **estabilidade visual** é o que define o relatório.

## Testes locais

```bash
python test_local.py
```

Cobertura:
- ABR Rate-Based: cold start, seleção sob budget, oscilação com vazão variável
- ABR Buffer-Based: cold start, buffer cheio, zona linear, drenagem
- Factory: cria as 3 políticas
- BufferManager: contagem normal, detecção de stall
- ServerPool: estado inicial, marcação de falha

## Métricas no CSV (item 8.3 do enunciado)

| Campo | Tipo | Descrição |
|---|---|---|
| `segment` | int | Número sequencial (0..N−1) |
| `timestamp` | str | ISO 8601 do término do download |
| `server_id` | str | ID do servidor (muda em failover) |
| `quality` | str | Qualidade escolhida pelo ABR |
| `bitrate_kbps` | int | Bitrate nominal |
| `vazao_kbps` | float | Vazão medida |
| `download_time_s` | float | Tempo de download |
| `jitter_network_ms` | float | stdev dos intervalos entre chunks |
| `jitter_ewma_ms` | float | EWMA(α=0.2) da variação de jitter |
| `buffer_level_s` | float | Buffer após o segmento |
| `buffer_can_play` | 0/1 | Buffer ≥ 1 segment_duration no momento da decisão |
| `rebuffer_event` | 0/1 | Stall neste segmento |
| `stall_duration_s` | float | Duração do stall |
| `failover_total` | int | Failovers acumulados até este segmento |