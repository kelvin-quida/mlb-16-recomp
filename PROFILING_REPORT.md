# Profiling de MLB The Show 16 Recomp para Windows

**[Comparativo controlado em 1080p e perfil detalhado em partida](PROFILING_INGAME_1080P.md)**

## Build principal · 01/01/2027

Restaurados o [executável](build/MLB16Recomp.exe) e o mapa de símbolos do [experimento 5](build/profiling/dispatch-rb). Somente o dispatch indireto está ativo entre as otimizações avaliadas. Os readbacks de iluminação voltaram à cópia por linha. A sincronização é a original. SHA-256 verificado em `221acf38dbcfe8992869f576f0892f69dd2315fae91da263a61463f3e2c9a1fd`. A restauração não inclui nova medição de FPS.

A [variante de iluminação](build/profiling/lighting-rb) e as [outras builds de teste](build/profiling) continuam disponíveis. Em novas compilações, a cópia ARGB contígua exige `-DMLB16_LIGHTING_READBACK=ON`. As configurações descritas nos experimentos abaixo são históricas.

## Experimento 9 · PPU → FIFO → RSX → Render Thread · 01/01/2027

**Mantive apenas o dispatch indireto ligado entre as otimizações em teste.** A variante perdeu 4,55% de FPS ajustado e aumentou o p95 em 2,04 ms. A entrega do trabalho à render thread já levava cerca de 12 µs na mediana. A espera ativa de 16 µs não encontrou trabalho novo em nenhuma das 10.328 tentativas.

| 1080p em partida | Controle 03-0 | Variante 04-1 |
|---|---:|---:|
| Intervalos entre pedidos de flip | 10.853 | 10.316 |
| FPS médio | 90,45 | 85,97 |
| FPS ajustado por densidade de desenhos | 90,85 | 86,71 |
| p50 / p95 / p99 em ms | 10,68 / 14,72 / 18,26 | 11,07 / 16,76 / 19,92 |
| Acima de 16,67 ms | 1,70% | 5,33% |
| Acima de 20 ms / 50 ms | 68 / 7 | 100 / 3 |
| Pior intervalo em ms | 129,17 | 211,59 |

Uma partida por condição permite decidir se vale ativar a variante agora. A carga de SPU variou mesmo após o ajuste por desenhos, o que impede atribuir toda a diferença ao código.

O pior quadro da variante combinou 119,73 ms de espera por comandos e 86,74 ms de FIFO. No pior quadro do controle, a preparação de comandos ocupou 120,57 ms. Priorizar a investigação dessas etapas. A build principal permanece inalterada.

[Análise por CPU e GPU](PROFILING_INGAME_1080P.md) · [Resultados](profiling/1080p-handoff/runs.csv) · [Eventos por quadro lento](profiling/1080p-handoff/slow_events.csv)

## Experimento 8 · ETW, GPUView e sinalização antes de Present · 01/01/2027

**O principal custo recorrente observado foi o processamento da FIFO e sua coordenação com a render thread.** A FIFO acumulou 4,58 e 4,77 ms por flip, incluindo esperas internas. A origem das pausas longas variou. Encontramos espera por comandos do jogo, trabalho de preparação da renderização, readbacks em sequência e uma espera de fence de 153,21 ms em quadros diferentes.

A [build experimental](build/profiling/fence-etw/MLB16Recomp.exe) sinaliza a conclusão dos comandos antes de Present quando o FPS está livre. A troca de índice e a espera antes de reutilizar recursos continuam depois de Present. A sinalização foi antecipada nas duas partidas. A comparação isola a configuração de LOD, sujeita à variação das cenas. Não mede o ganho isolado da mudança de sincronização.

| Métrica em 1080p | GPU LOD desligado | GPU LOD ligado |
|---|---:|---:|
| Intervalos | 11.259 | 10.989 |
| FPS médio | 93,83 | 91,58 |
| FPS ajustado por desenho | 98,26 | 95,42 |
| p95 / p99 em ms | 15,56 / 17,43 | 15,00 / 18,05 |
| Acima de 50 ms | 5 | 3 |
| Maior espera na troca de buffer | 28,54 ms | 153,21 ms |

**Decisão.** Manter sinalização antecipada e GPU LOD opcionais. O FPS bruto com LOD ligado caiu 2,40% e o ajustado caiu 2,89%. A atividade SPU ajustada caiu 14,89%. Uma partida por modo é insuficiente para recomendar troca de padrão. A build principal segue com dispatch ligado, E92C e lote da FIFO desligados. O [atalho de teste](tools/Play_FIFO_1080p.ps1) aceita `-EarlyFrameSignal` e, opcionalmente, `-EdgeGpuLod`.

[Perfil em partida](PROFILING_INGAME_1080P.md) · [Resultados](profiling/1080p-etw/runs.csv) · [ETW sem LOD](profiling/1080p-etw/03-5/etw_summary.csv) · [ETW com LOD](profiling/1080p-etw/02-6/etw_summary.csv)

## Experimento 7 · Edge Geometry na GPU e fences · 01/01/2027, 13h32–13h42

**A interpolação de níveis de detalhe (operação 35) passou a rodar no compute shader para 934.988 jobs.** Na nova comparação, o caminho nativo de CPU caiu de 34,05% para 20,17% das chamadas Edge contabilizadas. A participação enviada à GPU subiu de 63,07% para 78,18%. Os 37,40% anteriores eram de outra partida. A carga variou entre execuções.

| Métrica em partida | Controle | GPU LOD |
|---|---:|---:|
| Intervalos de flip | 9.722 | 9.603 |
| FPS médio | 81,02 | 80,03 |
| FPS ajustado por desenho | 81,12 | 82,14 |
| p95 / p99 em ms | 18,17 / 24,40 | 18,09 / 20,79 |
| Acima de 16,67 ms | 8,71% | 10,09% |
| Atividade SPU ajustada em ms somados por flip | 32,04 | 27,32 |
| Esperas de troca de buffer de pelo menos 20 ms | 2 | 6 |

**Decisão.** A migração fica opcional. O FPS bruto caiu 1,23% e o ajustado subiu 1,26%. Uma partida por variante não confirma ganho. A [build principal](build/MLB16Recomp.exe) permanece a do experimento 6, com dispatch ativo, E92C e lote da FIFO desligados. Para executar o teste local, o [atalho de 1080p](tools/Play_FIFO_1080p.ps1) aceita `-EdgeGpuLod` e seleciona a [build experimental](build/profiling/edge-next/MLB16Recomp.exe) com `EDGE_GPU_LOD=1`.

[Comparativo](profiling/1080p-edge-lod/runs.csv) · [Perfil completo](PROFILING_INGAME_1080P.md) · [Fences do controle](profiling/1080p-edge-lod/02-5/switch.csv) · [Fences com LOD](profiling/1080p-edge-lod/03-6/switch.csv)

## Experimento 6 · Readbacks de iluminação, fences e Edge Geometry · 01/01/2027

**Build do experimento 6.** O [executável de iluminação](build/profiling/lighting-rb/MLB16Recomp.exe) usa dispatch indireto, E92C desligada, lote de constantes da FIFO desligado e sincronização original. O [binário anterior](build/profiling/dispatch-rb/MLB16Recomp.exe) foi preservado. A nova build copia superfícies ARGB contíguas da iluminação em uma operação, com a mesma validação do mapeamento e o mesmo mecanismo de reservas. Nenhuma barreira foi removida.

Duas partidas automáticas em 1080p somaram 19.982 intervalos. Na versão final, o tempo médio após a fence para níveis de 64 a 512 caiu de 63,38 para 46,80 µs por leitura em relação ao experimento 5. A cena variou e a sequência de 85 leituras não apareceu. **A correção da travada de 220 ms permanece sem confirmação.** Três dos cinco quadros acima de 50 ms na versão final tiveram mais de 51 ms de espera pela fence de reutilização do buffer.

O renderer é híbrido. Na partida final, 61,33% das chamadas Edge contabilizadas seguiram para a GPU, 37,40% terminaram no caminho nativo da CPU, 0,09% foram descartadas antes da submissão e 1,18% registraram operação sem suporte ou erro. São contagens de jobs. O custo de CPU da preparação dos jobs enviados à GPU continua presente.

[Análise em partida](PROFILING_INGAME_1080P.md) · [Edge](profiling/1080p-lighting/edge.csv) · [Tamanhos e tempos](profiling/1080p-lighting/levels.csv) · [Fences](profiling/1080p-lighting/lighting-rb-1320/fences.csv)

## Experimento 5 · Pausas da FIFO e readbacks em 1080p · 01/01/2027

**Configuração do experimento 5 — somente dispatch indireto ativo entre as otimizações testadas.** E92C e lote da FIFO desligados, sincronização original. O [executável principal](build/MLB16Recomp.exe) foi atualizado com a build testada. O [backup local](build/profiling/pre-dispatch-a739b419) preserva o executável anterior e os símbolos. Os padrões indicados nas seções anteriores valem para suas respectivas datas de teste.

Em dez traces, oito dos 98.826 intervalos repetiram a sequência de 85 readbacks e 85 envios sem apresentação, com mediana de 216,37 ms. A nova partida reproduziu **224,92 ms** com o dispatch isolado. O RSX aguardou trabalho do jogo por 130,75 ms. Dos 89,19 ms contabilizados na FIFO, 63,23 ms coincidiram com espera pela render thread. Dentro dessa espera, os readbacks ocuparam 32,06 ms, incluindo 29,20 ms de preparação e espera pela fence. Trocas de alvo provocaram 76 dos 85 envios. A faixa de memória aponta para a iluminação do estádio.

Houve também uma pausa de 4,38 s sem readbacks, localizada em move_to_next_frame. A causa da demora da fence permanece aberta. A prioridade é rastrear os valores por buffer e verificar quando a SPU consome cada nível de textura antes de agrupar leituras. Nenhuma barreira foi removida.

[Diagnóstico completo](PROFILING_INGAME_1080P.md) · [Sessões](profiling/1080p-dispatch-rb/sessions.csv) · [Pausas](profiling/1080p-dispatch-rb/pauses.csv) · [Log da fence](profiling/1080p-dispatch-rb/fence.log)

## Experimento 4 · E92C e dispatch separados em 1080p · 01/01/2027

**O dispatch isolado apresentou o melhor FPS nesta rodada.** Uma partida por configuração, com o lote da FIFO desligado e sincronização original, totalizou 30.845 intervalos em seis minutos de jogo. O controle teve maior densidade de desenho. Após ajuste, a vantagem da E92C caiu para 0,96% e a do dispatch para 4,84%. A ordem fixa e a variação entre partidas limitam a conclusão. Ambas as opções continuam desligadas por padrão.

| Configuração | FPS médio | FPS ajustado | p95 em ms | p99 em ms | Acima de 20 ms |
|---|---:|---:|---:|---:|---:|
| Controle | 82,57 | 85,16 | 17,77 | 22,29 | 2,03% |
| Só E92C | 85,88 | 85,98 | 16,92 | 21,06 | 1,41% |
| Só dispatch | 88,61 | 89,29 | 16,93 | 21,46 | 1,35% |

O [perfil detalhado](PROFILING_INGAME_1080P.md) inclui os [resultados por build](profiling/1080p-spu-isolated/runs.csv), [seis SPUs](profiling/1080p-spu-isolated/workers.csv), [489 quadros lentos](profiling/1080p-spu-isolated/slow.csv) e [CPU, GPU, DMA, lock e shaders](profiling/1080p-spu-isolated/checks.csv). Não houve nova amostragem de funções ou blocos nesta série.

## Experimento 3 · E92C e dispatch indireto em 1080p

**Manter o lote da FIFO desligado e as duas alterações de SPU opcionais.** Nas seis partidas de 01/01/2027, a mediana caiu de 83,24 para 81,89 FPS (−1,62%). Ajustada por densidade de desenho, caiu de 84,83 para 80,62 FPS (−4,97%). O p95 melhorou de 17,89 para 17,33 ms. O p99 passou de 23,01 para 23,19 ms. Os 59.147 intervalos medem a combinação das mudanças. Atribuir o resultado a uma delas exige testes isolados.

O [relatório em partida](PROFILING_INGAME_1080P.md) detalha CPU, GPU, validação da E92C, lacunas frente ao Show 26 e os [dados por partida](profiling/1080p-spu-ab/runs.csv). As opções CMake `MLB16_SPU_E92C` e `MLB16_SPU_DISPATCH` ficam desligadas. O [atalho de 1080p](tools/Play_FIFO_1080p.ps1) usa o controle com RSX_CONST_BATCH=0 e D3D12_RSX_OVERLAP=0.

## Experimento 2 · FIFO ligada e desligada em 1080p

Seis partidas automáticas, três por modo, totalizaram 59.857 intervalos em 12 minutos. A mediana das médias passou de 81,00 para 81,52 FPS com o lote ligado. Com pesos iguais por faixa de carga entre os modos, passou de 85,37 para 82,17 FPS. **Ganho em partida não confirmado.** A sincronização original permaneceu ativa. Consulte o [comparativo completo](PROFILING_INGAME_1080P.md) e o [CSV por execução](profiling/1080p-fifo-ab/runs.csv).

## Experimento 1 · Sincronização RSX e FIFO · 01/01/2027 às 05h59

**Decisão — manter a sincronização original por padrão.** A versão com as duas mudanças reduziu a espera do RSX pela render thread, mas perdeu 7,05% de FPS médio e piorou o p95. As sessões têm carga de desenho média semelhante, porém a sequência da partida não foi idêntica. A comparação não isola a contribuição de cada mudança.

| Indicador em 1080p | Referência | Duas mudanças ativas |
|---|---:|---:|
| Intervalos em 240 s | 20.466 | 19.024 |
| FPS | 85,28 | 79,27 |
| Mediana | 11,70 ms | 11,98 ms |
| p95 | 15,65 ms | 18,14 ms |
| p99 | 19,85 ms | 22,16 ms |
| Acima de 16,67 ms | 673 (3,29%) | 1.746 (9,18%) |
| Acima de 50 ms | 9 | 8 |
| FIFO RSX, média | 5,35 ms | 5,82 ms |
| Execução GPU, média | 3,15 ms | 3,30 ms |
| Motor 3D, média aproximada | 28,74% | 27,80% |

As duas sessões usaram a RX 6650 XT, janela 1920 × 1080, FPS livre, VSync desligado, EDGE HLE ligado e anisotropia solicitada 8×. O trace começou após 120 s e não houve descartes. O uProf e o RGP ficaram desligados. A cópia experimental foi vinculada separadamente com os dois objetos modificados. O executável original manteve seu SHA-256.

**Interferência na comparação.** O gerador de relatório auxiliar da primeira sessão continuava ativo durante a coleta aprofundada e a partida experimental. Entre 05h47min30s e aproximadamente 06h08min33s, acumulou 1.233 s de CPU, perto de um processador lógico em média. Esse custo externo não entra no contador do jogo. A queda observada não pode ser atribuída apenas ao novo código. Também havia trabalho de análise em segundo plano no microbenchmark.

Corrigi o [gerador de relatórios](ps3recomp/tools/ftrace_report.py) para avançar uma vez pelo trace ordenado e reter apenas os eventos ainda ativos. O resultado foi idêntico ao anterior em um trecho de 14 mil linhas com o mesmo banco de nomes. Os dois relatórios completos foram regenerados em 7,49 e 4,48 segundos. Para a próxima comparação, verificar que os processos de análise terminaram antes de abrir a partida.

### CPU-side · Onde o tempo mudou

O [comparador](tools/compare_rsx.py) agrega o tempo bruto de espera em segundos completos, excluindo o primeiro e o último segundo com flips. Nos 238 s centrais, a média de registros de desenho por flip foi de 1.276 e 1.273. A espera caiu de 3,35 para 1,94 ms por flip (−42,1%). Na versão experimental, 1,92 ms foram de espera pela preparação dos recursos e 0,02 ms de espera pela conclusão integral. A soma inclui períodos que podem coincidir com a FIFO.

Nos trechos com 1.600 a 1.799 registros por flip, houve 84 s de referência e 72 s de teste. A espera caiu de 4,18 para 2,55 ms, mas a FIFO subiu de 6,83 para 7,71 ms e o FPS passou de 77,48 para 69,79. Essa faixa aproxima a carga de trabalho sem controlar o conteúdo de cada desenho.

No recorte de 10 a 22 ms do caminho crítico, a espera por comandos do jogo com e sem SPU ativa somadas passou de 2,46 para 4,06 ms. A espera pela renderização caiu de 3,59 para 1,93 ms. Investigar se antecipar a FIFO aumenta as interrupções por falta de comandos. O número de trechos de processamento da FIFO passou de 7,42 para 11,81 por flip. Os dados ainda não estabelecem causalidade.

### GPU-side · Picos

O pior intervalo durou 111,59 ms, com 106,11 ms de preparação de comandos na CPU e cerca de 5,3 ms de execução na GPU. A maior execução da GPU foi 7,85 ms. A diferença de uma travada acima de 50 ms entre as partidas é insuficiente para concluir que a fluidez melhorou.

### Mudanças e validação

- [Backend D3D12](ps3recomp/libs/video/rsx_d3d12_backend.c) — o modo experimental D3D12_RSX_OVERLAP=1 verifica os destinos de leitura após o prepass. Havendo cópia síncrona para memória do jogo, aguarda sua publicação. Flushes, resets e capturas especiais mantêm a espera integral. A versão final deixa o modo experimental desligado.
- [FIFO](ps3recomp/libs/video/rsx_commands.c) — atualiza a faixa de constantes de vértice uma vez por pacote, com caminho escalar para diagnóstico e índices fora da faixa. RSX_CONST_BATCH=0 desativa o processamento em lote. Os testes test_rsx_vp_run (200 mil etapas) e test_rsx_transform_constants passaram.
- [Microbenchmark local](build/profiling/rsx-p1/bench.c) — três execuções por modo, três milhões de pacotes por tamanho. Medianas para 4, 8, 16 e 32 palavras, em ns por pacote, passaram de 25,56 / 40,82 / 76,02 / 153,23 para 9,87 / 10,62 / 10,43 / 11,56. O teste mede somente a atualização de constantes.
- [Build de controle](build/profiling/rsx-p1-default/MLB16Recomp.exe) usada nos experimentos 2 e 3. O binário antigo requer RSX_CONST_BATCH=0 para desativar o lote. No código atual, RSX_CONST_BATCH=1 ativa o lote.

[Resumo da partida](build/profiling/20270101-055926-808-15572/analysis_summary.txt) · [Caminho crítico](build/profiling/20270101-055926-808-15572/critical_path.md) · [Faixas de carga](build/profiling/20270101-055926-808-15572/compare.txt) · [Quadros](build/profiling/20270101-055926-808-15572/analysis_frames.csv) · [Executável usado na partida](build/profiling/rsx-p1/MLB16Recomp.exe)

---

## Coleta aprofundada · AMD uProf e Radeon GPU Profiler · 01/01/2027 às 05h50

**Prioridade para a próxima análise de desempenho em 1080p** — medir o tempo que a fila RSX passa aguardando a thread de renderização e identificar quais tarefas precisam terminar antes de liberar o próximo quadro. Em paralelo, investigar a rotina SPU E92C para reduzir o consumo de CPU. O impacto de otimizar essa rotina no FPS ainda precisa de validação.

A referência de desempenho continua sendo a sessão de **85,28 FPS** abaixo. A sessão aprofundada usou uma cópia Release religada com símbolos a partir dos objetos locais. A seção de código tem o mesmo tamanho, mas o conteúdo binário difere. O executável original foi preservado. A cópia tem SHA-256 `5E3DBB067C0C8E5D63F5D529541683C321B3C2DC7682D06000ED46EB3C17E8E5`. O backend confirmou 1920 × 1080, RX 6650 XT, D3D12, VSync desligado e FPS livre.

### CPU-side · AMD uProf 6.0

[Relatório detalhado](build/profiling/amd-20270101-055054/cpu/report.csv) · [Sessão uProf](build/profiling/amd-20270101-055054/cpu/session.uprof) · [Símbolos da cópia](build/profiling/symbols-0101/MLB16Recomp.pdb)

Amostragem temporal de 1 ms por 35,724 s, das 05h52min57s às 05h53min33s, com 70 threads e pilhas em modo usuário de até 128 níveis. O executável concentrou 74,69% do tempo de CPU amostrado, seguido de vcruntime140.dll (9,22%), ntdll.dll (8,22%) e amdxc64.dll (2,36%). Alguns endereços de bibliotecas do sistema ficaram sem nomes. Não foram medidos eventos de PMU como IPC ou falhas de previsão de desvio.

| Funções do jogo entre as dez mais amostradas | CPU do processo |
|---|---:|
| `jobmod_8985f4aa5d54_eF5B8_spu_func_0000E92C` | 3,69% |
| `spu_indirect_branch` | 1,97% |
| `spu_lockline_lock` | 1,30% |
| `rsx_process_method` | 1,19% |
| `spu_lifted_lookup` | 1,18% |
| `try_run_gpu_edge_job` | 1,18% |

Os percentuais representam execução em todas as threads. Para estimar impacto no quadro, medir a dependência entre os jobs SPU e a liberação de comandos pelo jogo. A presença de uma função de lock no ranking, sozinha, não quantifica a contenção.

### GPU-side · Radeon GPU Profiler

[Quadro A às 05h53min53s](build/profiling/amd-20270101-055054/MLB16Recomp_2027-01-01_05-53-53.rgp) · [Quadro B às 05h54min22s](build/profiling/amd-20270101-055054/MLB16Recomp_2027-01-01_05-54-22.rgp) · [Log do RGP](build/profiling/amd-20270101-055054/rdp.log) · [Verificação dos contadores](build/profiling/amd-20270101-055054/check_counters.py)

Ambos os arquivos RDF v3 têm 220 blocos de dados de contadores SPM, 22 contadores derivados, dois blocos SQTT, 206 objetos de código e 20 eventos de fila cada. O painel alertou que a configuração parcial do ETW pode limitar a captura de Signal/Wait em D3D12. A análise abaixo usa os blocos derivados dos arquivos. Para cada cache, a soma de acertos e falhas foi conferida contra o total de solicitações.

| Acertos / solicitações | A | B |
|---|---:|---:|
| Instruções | 92,00% | 92,60% |
| Escalar | 84,93% | 83,60% |
| L0 | 89,36% | 86,74% |
| L1 | 15,10% | 11,52% |
| L2 | 65,05% | 71,64% |

Cada nível atende um conjunto diferente de solicitações. Antes de priorizar a L1, correlacionar os passes de maior duração com latência e tráfego de memória. Dois quadros não permitem generalizar para toda a partida.

### Cadência com instrumentação

[Resumo](build/profiling/amd-20270101-055054/summary.txt) · [Quadros](build/profiling/amd-20270101-055054/frames.csv) · [Caminho crítico](build/profiling/amd-20270101-055054/critical_path.md)

O trace de 120 s registrou 527.017 eventos sem descartes. Nos 7.747 intervalos, a média foi de 64,57 FPS, com p95 de 21,58 ms e p99 de 28,42 ms. Os quatro maiores picos ocorreram em dois grupos separados por 30 s, próximos aos dois disparos do RGP. Incluíram esperas de 106,6 a 176,2 ms pela GPU. É provável que a captura tenha interferido. A diferença entre as médias das sessões também depende da cena e do binário.

No recorte de 6.886 intervalos de 10 a 22 ms, a FIFO RSX ocupou 7,26 ms e a espera pela thread de renderização 5,42 ms. A execução média da GPU na janela completa foi de 3,67 ms. O próximo teste deve separar o custo da preparação dos comandos do tempo bloqueado na sincronização e repetir a cena com o painel desligado.

---

## Build atual · Partida de 01/01/2027 em 1080p

**85,28 FPS em média, p95 de 15,65 ms e p99 de 19,85 ms.** Em quatro minutos, 673 de 20.466 intervalos de flip (3,29%) ultrapassaram o orçamento de 60 FPS e nove passaram de 50 ms. O pior chegou a 102,79 ms. Os marcadores de apresentação do host confirmaram a mesma média e os mesmos percentis.

O primeiro alvo para reduzir as travadas é a preparação de comandos D3D12 na CPU. Para melhorar a cadência típica, investigar o processamento da FIFO RSX e a espera pela thread de renderização. A GPU teve margem nesta sessão.

### Condições e integridade

- Executável mais recente encontrado em `build/MLB16Recomp.exe`, SHA-256 `A739B4191FEF468DC2830423B39D333D2602B56EF35751ABB005C43D2FF709F0`. Ryzen 5 5600G, RX 6650 XT, driver 32.0.21045.16010.
- Janela, D3D12, 1920 × 1080 confirmados pelo backend, escala 3/2 sobre 1280 × 720, FPS livre, VSync desligado, EDGE HLE ligado, anisotropia solicitada 8× e profundidade de campo padrão desligada.
- Jogo iniciado às 05h40min22s. Trace dos 120 aos 360 s do runtime, 1.328.084 eventos, zero descartes. Contadores do processo filtrados entre 120 e 360 s do launcher. Coleta normal, sem Deep, uProf ou RGP.
- [Resumo completo](build/profiling/20270101-054022-158-20528/analysis_summary.txt) · [Intervalos sem filtro](build/profiling/20270101-054022-158-20528/analysis_frames.csv) · [Caminho crítico](build/profiling/20270101-054022-158-20528/critical_path.md) · [Contadores](build/profiling/20270101-054022-158-20528/host.csv) · [Trace bruto](build/profiling/20270101-054022-158-20528/timeline.txt)

### CPU-side

O processo consumiu em média o equivalente a 4,49 processadores lógicos. No conjunto completo, a FIFO RSX levou 5,35 ms por intervalo em média (p95 de 8,09 ms). A preparação de comandos na thread de renderização levou 2,72 ms (p95 de 5,06 ms). Esses tempos podem se sobrepor.

O analisador selecionou 15.880 intervalos de 10 a 22 ms com atividade da FIFO. O rótulo de rebatida no script é uma heurística de duração, sem identificação visual da cena. A média filtrada de 12,48 ms exclui também os quadros mais rápidos.

| Caminho crítico no recorte | ms/quadro | Participação |
|---|---:|---:|
| Processar a FIFO RSX | 5,86 | 47,0% |
| RSX aguardando a thread de renderização | 3,59 | 28,8% |
| Aguardar comandos do jogo sem SPU ativa | 1,70 | 13,6% |
| Aguardar comandos do jogo com SPU ativa | 0,76 | 6,1% |
| Transições | 0,56 | 4,5% |

Houve espera pela renderização em todos os quadros do recorte. Os 21.186 eventos de tipo 19 no trace completo têm argumento A igual a zero, correspondente a `d3d12_rt_wait_idle` no backend local. Antes de mudar a sincronização, medir separadamente preparação, submissão e sinalização de conclusão. Os 3,59 ms incluem trabalho necessário e não representam um ganho garantido.

### GPU-side

| Indicador | Média | p95 | Máximo |
|---|---:|---:|---:|
| Execução na GPU por intervalo | 3,15 ms | 4,27 ms | 10,72 ms |
| Espera do host pela GPU | 0,41 ms | 0,55 ms | 7,72 ms |
| Leitura GPU → CPU | 0,06 ms | 0,00 ms | 8,12 ms |
| Motor 3D do processo, 140 amostras | 28,74% | — | 37% |
| Memória dedicada do processo | 997,41 MiB | — | 1.005,43 MiB |

O custo de execução da GPU ficou abaixo do orçamento de 16,67 ms mesmo no maior valor atribuído a um intervalo. Os dados disponíveis não permitem atribuir custo a shaders individuais.

### Travadas e próximos testes

| Início no runtime | Flip | Encode na CPU | Execução GPU | Readback |
|---|---:|---:|---:|---:|
| 189,712 s | 102,79 ms | 96,4 ms | 6,3 ms | 0 ms |
| 145,117 s | 95,09 ms | 79,7 ms | 7,1 ms | 7,6 ms |
| 188,996 s | 91,71 ms | 82,2 ms | 7,0 ms | 0 ms |

1. **P0 — Travadas.** Capturar pilhas da thread de renderização e tempos de criação de pipelines, uploads e alocações. Os três maiores picos coincidem com encode longo. Em quatro dos nove, o encode foi inferior a 3 ms e é preciso examinar também o escalonamento e as esperas do jogo.
2. **P0 — Cadência.** Instrumentar a FIFO e a espera por conclusão da renderização. Comparar p95 e p99 com a mesma cena e o mesmo cache.
3. **P1 — GPU e readbacks.** Apenas três dos nove picos acima de 50 ms coincidiram com readback. Reavaliar com uma captura por passe se o custo aumentar em outra cena.

A comparação com dezembro é descritiva. Versão, resolução, duração e cenas mudaram. A priorização acima vale para esta coleta e substitui a histórica para decisões sobre a build atual.

---

## Histórico de 23/12/2026 · D3D12 · 720p · RX 6650 XT

## 1. Sumário executivo

A captura principal teve **68,97 FPS em média**, mas **367 de 4.827 intervalos (7,6%)** ultrapassaram o orçamento de 16,67 ms para 60 FPS. Os 67 acima de 50 ms ocuparam 7,60 s dos 70 s analisados. Esse total inclui todo o tempo dos intervalos longos, inclusive trabalho normal.

**Na rebatida estável, a primeira investigação deve ser na CPU.** O processamento da fila RSX ocupou 7,46 ms e a espera por comandos do jogo outros 4,67 ms por quadro. A GPU executou cerca de 4,92 ms em paralelo. A conclusão vale para esse cenário a 720p. O launcher atual usa 1080p por padrão.

**Para reduzir travadas, há pelo menos duas frentes.** O maior pico coincidiu com 300,16 ms na preparação de comandos pela CPU. Quatro dos cinco piores intervalos coincidiram com leituras da GPU para a CPU de 173 a 218 ms. A maioria das travadas ficou fora desse segundo grupo.

## 2. Ambiente e método

| Item | Evidência |
|---|---|
| Plataforma | Windows, backend D3D12, RX 6650 XT com 8.146 MB reportados pelo runtime |
| Configuração da captura principal | 1280 × 720, escala 1/1, VSync desligado, flip ilimitado, EDGE HLE ativo |
| Máquina consultada agora | Ryzen 5 5600G, RX 6650 XT, driver Windows 32.0.21045.16010. Versão histórica do driver sem confirmação |
| Captura A | [Resumo](build/profiling/20261223-184027-347-10564/summary.txt) · [quadros](build/profiling/20261223-184027-347-10564/frames.csv) · [caminho crítico](build/profiling/20261223-184027-347-10564/critical_path.md) · 396.873 spans, zero descartes |
| Captura B | [Resumo](build/profiling/20261223-184639-372-25476/summary.txt) · [caminho crítico](build/profiling/20261223-184639-372-25476/critical_path.md) · 243.529 spans, zero descartes |
| Estado atual | HEAD local 0aa2ff4 com alterações locais. EXE em build datado de 01/01/2027, SHA-256 A739B4191FEF468DC2830423B39D333D2602B56EF35751ABB005C43D2FF709F0. Correspondência com o código atual e com os binários históricos sem confirmação |

A unidade principal é o intervalo entre pedidos consecutivos de flip do jogo. FPS = 1.000 / média em ms. Percentis por interpolação linear. As janelas agrupam intervalos pelo instante de início. Na captura A, os marcadores de apresentação do host também deram 68,97 FPS, p95 de 18,31 ms e p99 de 66,40 ms. Não há medição direta da latência até a tela.

## 3. Cadência e caminho crítico

| Amostra sem filtro | Intervalos | FPS | Média ms | p50 | p95 | p99 | Máx. | >50 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A · 70–140 s | 4.827 | 68,97 | 14,50 | 12,89 | 18,07 | 69,17 | 306,09 | 67 |
| B · 70–100,12 s observados | 2.069 | 68,72 | 14,55 | 12,81 | 16,95 | 74,76 | 311,22 | 35 |

A janela configurada de B terminava em 140 s, mas os flips pararam antes. As duas sessões mostram p99 alto. Sem controle de cena e versão, a diferença entre elas não mede ganho de otimização.

| Trecho de A | FPS | p95 ms | p99 ms | Acima de 16,67 ms | Acima de 50 ms |
|---|---:|---:|---:|---:|---:|
| 70–80 s | 67,78 | 16,90 | 64,14 | 39 | 8 |
| 80–90 s | 71,31 | 15,19 | 28,10 | 21 | 6 |
| 90–100 s | 72,79 | 16,81 | 37,11 | 38 | 7 |
| 100–110 s | 67,09 | 20,67 | 81,41 | 124 | 17 |
| 110–120 s | 71,98 | 16,39 | 57,85 | 35 | 8 |
| 120–130 s | 63,53 | 18,37 | 74,69 | 60 | 13 |
| 130–140 s | 68,33 | 17,96 | 63,82 | 50 | 8 |

Os relatórios locais classificaram como rebatida estável os intervalos a partir de 85 s entre 10 e 22 ms. Esse filtro selecionou 3.379 dos 3.808 intervalos de A a partir de 85 s. Serve para estudar o fluxo típico, mas elimina as travadas. Os 75,5 FPS desse recorte superestimam a cadência da sessão.

## 4. CPU-side

### 4.1 Caminho crítico do RSX na rebatida estável

O RSX aqui representa o processamento de comandos do PS3 no host. Os valores são tempo decorrido e podem incluir bloqueios.

| Etapa | A em ms/quadro | B em ms/quadro |
|---|---:|---:|
| Processamento da FIFO RSX | 7,46 | 7,57 |
| Espera pelo jogo sem SPU ativa | 3,95 | 3,15 |
| Espera pelo jogo com SPU ativa | 0,72 | 1,43 |
| Espera pela thread de renderização | 0,01 | 0,00 |
| Espera pela fence da GPU | 0,29 | 0,08 |
| Transições com e sem SPU | 0,82 | 0,69 |
| **Total original, antes de arredondar** | **13,25** | **12,93** |

Em A, a thread de renderização esperou 8,29 ms pelo RSX e bloqueou o RSX em 11 de 3.379 quadros. O marcador GPU encode mede **trabalho do host** ao preparar comandos D3D12, com 4,14 ms no recorte. Somar esse tempo à tabela duplicaria trabalho simultâneo.

As seis SPUs acumularam 29,03 ms de tempo de threads por quadro, equivalentes a 6,89 ms de atividade quando se juntam intervalos simultâneos. Apenas 1,44 ms coincidiram com esperas ou transições classificadas como críticas. A coincidência não prova dependência.

### 4.2 Funções e uso do processo

Em uma [sessão separada de amostragem da T1](build/profiling/20261223-180559-894-30652/t1_sample_report.md), 19.889 amostras indicaram 70,47% em funções PPU recompiladas, 8,32% em auxiliares VMX e 2,62% em operações atômicas, reservas e coerência. Investigar primeiro func_004D7790 (3,73%), func_00A382C8 (1,36%) e func_005A5240 (1,32%). São amostras do endereço de execução da T1, sem pilha de chamadas. Os 13,04% fora do EXE podem incluir bibliotecas e esperas.

No [host.csv de A](build/profiling/20261223-184027-347-10564/host.csv), o processo acumulou 306,86 s de CPU em 67,87 s de relógio, equivalente a 4,52 processadores lógicos em média. Pico de memória residente de 1.413 MiB. A janela usa o relógio do launcher entre 70 e 140 s, com 40 amostras e alinhamento aproximado ao runtime.

## 5. GPU-side

| Métrica | Resultado em A | Interpretação |
|---|---:|---|
| Execução GPU, janela completa | média 5,06 ms · p95 6,98 ms · máx. 100,13 ms | Trabalho medido por timestamps da GPU e distribuído nos intervalos de flip |
| Execução GPU, rebatida estável | 4,92 ms · 37,4% de ocupação temporal estimada | Há margem na cena medida |
| Motor 3D do processo, host | média 36,7% · pico 55% | Maior valor entre motores 3D por amostra, sujeito a perder picos curtos |
| Memória dedicada do processo | média 808,61 MiB · pico 817,07 MiB | Sem sinal de esgotamento pelo processo na amostragem |
| Memória compartilhada | média 518,35 MiB · pico 520,57 MiB | Contador separado da VRAM dedicada |

O [backend D3D12](ps3recomp/libs/video/rsx_d3d12_backend.c) calcula a duração por timestamps, mas estima a posição no relógio da CPU usando submissão e conclusão observada. Os 8,33 ms sem execução atribuída no quadro estável representam uma estimativa. Para localizar bolhas reais na fila, validar com PIX ou Radeon GPU Profiler. Faltam dados por passe, shader, largura de banda, ocupação de waves, barreiras e evicções.

## 6. Travadas e sincronização CPU ↔ GPU

Cinco maiores intervalos de A em ms. As colunas se sobrepõem entre threads e filas.

| Início em s | Flip | FIFO RSX | Encode CPU | Readback | Execução GPU |
|---|---:|---:|---:|---:|---:|
| 83,986 | 306,09 | 6,05 | 300,16 | 0,00 | 5,26 |
| 103,925 | 283,22 | 277,98 | 27,81 | 218,34 | 97,87 |
| 128,400 | 282,77 | 274,49 | 28,09 | 216,74 | 100,13 |
| 103,096 | 243,73 | 236,04 | 37,30 | 172,79 | 79,59 |
| 127,553 | 238,24 | 231,43 | 25,42 | 177,82 | 80,74 |

- **10 intervalos acima de 50 ms com readback** somaram 2,00 s. Nos dez, o RSX também ultrapassou 50 ms. Separar o tempo de cópia, espera pela fence e consumo dos dados.
- **57 intervalos acima de 50 ms sem readback registrado** somaram 5,60 s. Em seis, o encode passou de 50 ms. Nos demais 51, investigar a produção dos comandos, o escalonamento e as esperas. O trace agregado não identifica uma causa única.
- Em toda A, o p95 de readback foi zero e o máximo foi 218,34 ms. A média de 0,31 ms esconde o impacto dos eventos raros.

## 7. Prioridades e validação

| Ordem | Alvo | Próximo teste | Medida de sucesso |
|---|---|---|---|
| P0.1 | Travadas sem readback | Capturar pilhas de T1, RSX e render, trocas de contexto e criação de pipelines no encode | Menos intervalos >50 ms por minuto e menor p99 |
| P0.2 | Readbacks longos | Marcar recurso, bytes, motivo, fence e ponto de consumo | Menor cauda de readback sem corrupção visual |
| P0.3 | FIFO RSX | Separar decodificação, estados, texturas e envio por lote | Menor mediana da FIFO e do flip na mesma cena |
| P1.1 | Espera por PPU e SPU | Correlacionar chamadas de envio com pilhas da T1 e conclusão de jobs | Menor espera pelo jogo sem aumentar uso de CPU por quadro |
| P1.2 | GPU em 1080p | Repetir cena a 720p e 1080p e comparar duração por passe | Identificar se o custo de GPU passa a limitar o quadro |
| P2 | Memória e locks | Registrar alocações, evicções, contenção e faltas de página | Priorizar apenas eventos correlacionados com travadas |

Nenhuma otimização foi aplicada ou validada nesta análise. Para comparar versões, repetir três vezes por configuração, alternar a ordem e separar cache frio de quente. Registrar estádio, equipes, câmera, clima, transições e replay. Comparar medianas das sessões, p95, p99 e travadas por minuto. Conferir imagem, áudio e velocidade da simulação.

## 8. Como repetir a captura de 1080p

A ISO, o EBOOT.elf, o executável e o Python foram localizados. Para uma nova coleta, abrir PowerShell na raiz e executar o bloco em uma sessão nova. O exemplo seleciona 1080p e usa o executável de build diretamente.

~~~powershell
$env:PS3RECOMP_ANISO = '8'
$env:PS3_FTRACE_CAP = '6000000'
$env:MLB16_DEPTH_OF_FIELD = $null
$env:PS3RECOMP_RENDER_WIDTH = '1920'
$env:PS3_WINDOW_WIDTH = '1920'
$env:PS3_WINDOW_HEIGHT = '1080'
.\tools\profile.ps1 -Game 'E:\mlb\MLB The Show 16 (USA).iso' -StartSecond 120 -Seconds 240 -UnlockFps -EdgeHle on
~~~

Entrar na partida antes de 120 s, jogar por toda a janela e fechar o jogo normalmente depois de 360 s desde o início do runtime. Se a preparação demorar mais, ajustar StartSecond. Confirmar a resolução efetiva em stdout.log. Repetir com largura 1280 e altura 720. Para reproduzir exatamente o launcher, conferir também anisotropia e profundidade de campo, pois profile.ps1 não repassa todos os argumentos do BAT.

Para aprofundar a CPU, gerar uma build Release separada com MLB16_PROFILE_SYMBOLS=ON, preservar EXE, MAP e PDB da mesma compilação e passar -Exe e -Deep ao script. O cache atual indica OFF e os símbolos encontrados são anteriores ao EXE. Medir o custo da instrumentação em execução separada. Usar AMD uProf ou WPR/WPA para pilhas e escalonamento. Para GPU, capturar um quadro típico e uma sequência com travada no PIX ou RGP. Esses profilers adicionais são opcionais para a medição inicial.

Para reproduzir a análise sem abrir o jogo, usar o comando abaixo e trocar a pasta pela nova captura quando disponível.

~~~powershell
python .\tools\flip_windows.py .\build\profiling\20261223-184027-347-10564
~~~

O [script de análise](tools/flip_windows.py) lê frames.csv gerado por [profile.ps1](tools/profile.ps1). Os arquivos brutos e os relatórios históricos vinculados ficam localmente em build/profiling e podem estar ausentes em outro clone.
