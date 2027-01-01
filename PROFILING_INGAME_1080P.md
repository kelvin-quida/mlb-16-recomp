# MLB The Show 16 Recomp | Referência de desempenho em partida

**01/01/2027 · 1080p · lote da FIFO desligado · sincronização original**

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

### Implementação e controle

No [processamento da FIFO](ps3recomp/libs/video/cellGcmSys.c), a variante verifica se chegaram comandos por até 16 µs após avanço, antes de recorrer ao evento e ao temporizador de 200 µs nominais. Quando PUT difere de GET e o cursor permanece no mesmo endereço após oito repetições, executa 16 instruções de pausa por nova tentativa. No [backend D3D12](ps3recomp/libs/video/rsx_d3d12_backend.c), o envio síncrono começa a aguardar sob a mesma seção crítica, liberada atomicamente pela variável de condição. A ordem dos comandos e as fences foram preservadas. O teste mede as três mudanças em conjunto.

Duas execuções independentes de Mets x Royals no Kauffman Stadium, CPU contra CPU, D3D12 em janela, 1920×1080, FPS livre, anisotrópico 8×, Edge HLE ativo. Mesmos dados iniciais, cache PSO, sequência de 13 entradas e [binário](profiling/1080p-handoff/run3.log). Apenas MLB16_FAST_HANDOFF mudou de 0 para 1. Dispatch indireto ativo em ambas. E92C experimental, agrupamento de constantes da FIFO, sobreposição RSX, GPU LOD, sinalização antecipada e iluminação alternativa na CPU desligados.

O trace de 145 a 265 s registrou 670.601 e 685.789 eventos, sem perdas. Os contadores de processo e GPU usam o log de 155 a 264 s. Excluí uma tentativa que ficou no título e outra que perdeu 5.206.832 eventos antes da agregação de contadores. Sem menus nas medições. O ajuste usa 118 janelas centrais de um segundo, faixas de 200 desenhos por flip e peso igual ao menor número de janelas por faixa comum com pelo menos três por condição. Peso total de 97 s. As cenas não são determinísticas.

### CPU-side

| Medida | Controle | Variante |
|---|---:|---:|
| CPU do processo, ms acumulados por flip | 49,03 | 55,00 |
| Trabalho SPU ajustado, ms acumulados por flip | 23,25 | 26,62 |
| FIFO ajustada, ms por flip | 4,73 | 4,81 |
| Entradas na FIFO / mesmo GET, milhões | 7,63 / 7,28 | 9,10 / 8,79 |
| Notificações PUT da PPU / SPU | 10.854 / 0 | 10.327 / 0 |
| PUT da PPU durante espera do RSX, amostras | 635 | 663 |
| PUT até sair da espera, p50 / p95 em µs | 9,60 / 28,72 | 9,70 / 93,54 |
| Publicação até retirada pela render thread, p50 / p95 em µs | 12,10 / 16,30 | 11,90 / 16,00 |
| Espera do RSX pela render thread fora da FIFO, ms por flip | 2,94 | 2,83 |
| Tempo em locks registrado, ms por flip | 0,205 | 0,222 |

A entrega ficou 0,20 µs mais rápida na mediana. O tempo até o término do trabalho continua na escala de milissegundos. A verificação ativa custou cerca de 0,016 ms por flip. Seu custo direto explica pouco da diferença. Na faixa de 1.000 a 1.199 desenhos, o trabalho SPU variou de 20,01 para 35,62 ms por flip somando threads. Na faixa mais frequente, 800 a 999, o FPS caiu de 90,12 para 86,52.

O contador de GET compara posições de entrada entre passagens e exclui o primeiro intervalo parcial. Uma posição repetida pode refletir espera legítima. A próxima passagem marcada pode ocorrer depois que a passagem anterior já consumiu o PUT. Por isso o tempo até o próximo marcador não mede a latência de ponta a ponta. A ausência de notificações SPU refere-se somente à escrita monitorada em PUT. Não houve eventos de espera de canal SPU para estimar esse tempo.

### GPU-side e travadas

| Medida | Controle | Variante |
|---|---:|---:|
| Execução GPU, ms por amostra | 3,074 | 2,998 |
| Preparação de comandos, ms por flip | 2,313 | 2,227 |
| Readbacks, ms por flip | 0,032 | 0,038 |
| Esperas de fence na troca de buffer / máxima em ms | 27 / 44,96 | 1 / 5,89 |
| Compilações DXBC / criações de PSO | 14 / 12 | 17 / 15 |

- **211,59 ms aos 249,056 s da variante.** A divisão sem sobreposição atribui 119,73 ms à espera por comandos, 86,74 ms à FIFO, 2,49 ms à espera pela render thread fora da FIFO e 2,63 ms ao restante. Dos 119,73 ms, 76,85 coincidiram com atividade SPU. Houve 85 readbacks com 34,89 ms em fences e 2,00 ms em cópia. A maior espera individual de readback foi 4,89 ms. Os readbacks estão dentro do intervalo já contabilizado.
- **129,17 ms aos 234,906 s do controle e 140,85 ms aos 163,635 s da variante.** O RSX aguardou a render thread por 121,12 e 134,86 ms. Dentro dessas esperas, a preparação dos comandos ocupou 120,57 e 134,33 ms. A retirada dos trabalhos levou 16 e 13 µs. Nenhum dos dois intervalos registrou readback.

A próxima investigação deve separar o custo de criação de PSOs, tradução de shaders e preparação de desenhos dentro de render_frame_exec. Para as sequências de readback, identificar quais resultados a PPU realmente precisa antes da próxima submissão. Não há evidência aqui para remover fences. Esta rodada usa eventos internos e tempos D3D12, sem nova coleta ETW ou de contadores de hardware. O teste unitário POSIX de PUT ficou pendente porque o WSL não localizou o disco do Ubuntu.

### Dados e reprodução

[Resultados](profiling/1080p-handoff/runs.csv) · [Densidade](profiling/1080p-handoff/density.csv) · [Notificações e entrega](profiling/1080p-handoff/handoff.csv) · [Passagens](profiling/1080p-handoff/walks.csv) · [Auditoria](profiling/1080p-handoff/checks.csv) · [Grupos](profiling/1080p-handoff/groups.csv) · [Quadros lentos](profiling/1080p-handoff/slow.csv) · [Eventos sobrepostos por quadro](profiling/1080p-handoff/slow_events.csv)

Capturas em `%USERPROFILE%\MLB16-Profiling-20270101\handoff-1421`. Para recalcular, execute `python tools/analyze_handoff.py "$HOME\MLB16-Profiling-20270101\handoff-1421" 03-0 04-1` no PowerShell. O [script de comparação](tools/fifo_ab.py) aceita `--isolated --handoff`. A [compilação incremental](profiling/1080p-handoff/build_handoff.py) usa o diretório build e os objetos de fence-etw. O [inicializador](tools/Play_FIFO_1080p.ps1) usa a build principal por padrão e seleciona a variante com `-FastHandoff`.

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

### Método e implementação

Duas execuções de Mets contra Royals, CPU contra CPU no Kauffman Stadium, mesmos comandos, dados iniciais e cache PSO. D3D12 em janela a 1920 × 1080, 8×, EDGE HLE ativo, FPS livre, RSX_CONST_BATCH=0 e D3D12_RSX_OVERLAP=0. Mesmo binário nas duas, SHA-256 `8bc0ab01eb4d53b8f6445efdb4d94d68f75e7488b9ac99c87b023170b95fd53b`. Os traces internos sem descartes foram recortados de 145 a 265 s do runtime. O ajuste usa os 118 segundos centrais e faixas de 200 registros por flip a partir de 600, com pesos 3, 60, 9, 12 e 5. As densidades brutas foram 1.116,14 e 1.157,96 e, após ajuste, 997,62 e 1.004,92. Os números da série anterior vieram de outras partidas.

No [backend](ps3recomp/libs/video/rsx_d3d12_backend.c), D3D12_EARLY_FRAME_SIGNAL=1 adianta o sinal do trabalho já submetido, para que uma demora na apresentação não adie a própria chamada a Signal. Se o sinal falhar, o caminho original tenta sinalizar depois de Present. Trabalhos sem apresentação, VSync ativo e valor zero preservam o caminho original. O evento 27 mediu 11.260 e 10.991 sinais antecipados, sem HRESULT de erro. A quantidade de sinais não precisa coincidir com o número de intervalos de flip do convidado.

### CPU-side e sincronização

| Métrica | Desligado | Ligado |
|---|---:|---:|
| p50 do flip em ms | 10,15 | 10,63 |
| Acima do orçamento de 60 FPS | 1,79% | 1,97% |
| Atividade SPU ajustada em ms somados por flip | 23,10 | 19,66 |
| Jobs LOD submetidos | 0 | 665.531 |
| Esperas na troca / pelo menos 20 ms | 4 / 3 | 6 / 1 |
| Espera total na troca em ms | 98,52 | 176,30 |
| Retornos de espera síncrona abaixo do alvo | 0 de 515 | 0 de 244 |

Nas dez trocas bloqueadas, o valor concluído estava uma unidade abaixo do alvo. Nenhuma esperou um alvo superior ao sinal atual. Com LOD ligado, aos 215,370 s a fila sinalizou 19.111, o buffer exigia 19.110 e a GPU havia concluído 19.109. A espera de 153,21 ms terminou em 19.110 e ocupou 91,5% de um intervalo de 167,53 ms sem readback. Não havia ETW nesse instante. Não é possível atribuir a espera ao driver ou à execução de um shader específico.

Sem LOD, a maior pausa teve 223,03 ms aos 152,465 s. A espera pela render thread ocupou 214,04 ms e a preparação de comandos coincidiu com 204,55 ms desse intervalo de flip. Em outros quadros, as sequências de 85 readbacks reapareceram com 204,89 ms e 195,75 ms. Os readbacks ocuparam 42,09 e 35,32 ms. A antecipação do sinal não eliminou essas sequências. Os marcadores podem se sobrepor.

### GPU-side · ETW e GPUView

O WPR recusou o perfil GPU com 0xc5585011. Capturamos os provedores DxgKrnl, DXGI e Direct3D12 por logman, sem mudar a política do sistema. A primeira lista de provedores foi recusada. O modo desligado teve uma repetição exclusivamente diagnóstica (03-5) e, no modo ligado (02-6), uma sessão auxiliar válida após a janela de desempenho. Os erros do controlador original em run.log referem-se às tentativas iniciais. Os dois ETLs válidos tiveram zero eventos e buffers perdidos. Xperf fez a mesclagem e GPUView gerou GuidStats e FuncStats. A análise numérica usa [ProcessTrace](tools/etw_queue.cpp) e [correlação por contexto e sequência](tools/analyze_fence_etw.py). A captura gráfica não inclui pilhas completas, trocas de contexto da CPU nem o perfil completo de kernel do WPR.

| Métrica do segmento diagnóstico | Desligado | Ligado |
|---|---:|---:|
| Duração entre primeiro e último Present em s | 31,23 | 32,05 |
| Present DXGI do processo | 2.400 | 3.050 |
| Inícios DmaPacket do sistema no GPUView | 16.457 | 19.656 |
| Pacotes tipo 0 associados ao processo | 7.221 | 9.288 |
| Submissão até início de DMA, mediana / p95 em ms | 0,071 / 4,566 | 0,060 / 4,168 |
| Duração DMA, mediana / p95 em ms | 2,667 / 4,828 | 2,405 / 4,360 |
| Pacote até conclusão, mediana / p95 em ms | 3,390 / 5,662 | 3,482 / 4,977 |
| Esperas na troca no segmento ETW | 3 | 0 |

As distribuições acima são por pacote, com várias submissões por quadro. Os eventos de início e fim de DMA são marcadores do agendador gráfico. Não representam tempo exclusivo de shader. A distância mediana do marcador interno de Present ao evento DXGI mais próximo foi 0,97 e 1,41 ms. Diferenças menores que essa escala não permitem atribuir causalidade entre relógios.

O intervalo DXGI mais longo sem LOD durou 262,12 ms. Entre os marcadores internos correspondentes, aos 157,307 s, o RSX aguardou o convidado por 238,87 ms e a FIFO ocupou 6,31 ms. As três esperas de troca no segmento ficaram entre 5,62 e 6,08 ms. **Próxima investigação** — instrumentar a publicação do ponteiro PUT pela PPU, o despertar do RSX e a preparação de comandos na render thread. Para capturar uma pausa rara de fence, usar uma sessão circular disparada pela espera longa em uma coleta diagnóstica separada.

[GPUView desligado](profiling/1080p-etw/03-5/GuidStats.txt) · [GPUView ligado](profiling/1080p-etw/02-6/GuidStats.txt) · [Trocas sem LOD](profiling/1080p-etw/01-5/switch.csv) · [Trocas com LOD](profiling/1080p-etw/02-6/switch.csv) · [Pausas](profiling/1080p-etw/pauses.csv) · [ETL local sem LOD](C:/Users/kazz0/MLB16-Profiling-20270101/fence-1352/03-5/merged.etl) · [ETL local com LOD](C:/Users/kazz0/MLB16-Profiling-20270101/fence-1352/02-6/merged.etl)

---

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

### Onde a CPU ainda trabalha

A instrumentação de diagnóstico conta o primeiro motivo pelo qual o caminho GPU recusou um job concluído pelo HLE na CPU. As chaves numéricas dos CSVs correspondem às linhas da cópia compilada em cada teste. Os motivos são exclusivos nessa contagem. Remover uma condição pode revelar outra.

| Motivo | Controle | GPU LOD |
|---|---:|---:|
| Conjunto obrigatório incompleto (3294) | 879.270 (47,40%) | 869.200 (75,53%) |
| Interpolação LOD ativa (3983 no controle) | 773.942 (41,72%) | 0 |
| Máscara excluída, todos com op34 e flags 3 (3293) | 201.848 (10,88%) | 281.586 (24,47%) |
| Total de jobs concluídos no HLE da CPU | 1.855.060 | 1.150.786 |
| Jobs submetidos à GPU | 3.436.727 | 4.461.255 |
| Total de chamadas contabilizadas | 5.448.923 | 5.706.682 |

A operação 34 recalcula normais e tangentes com contribuições de vários triângulos. Transferi-la requer preservar as costuras e a ordem das acumulações. O grupo maior falhou no teste que exige as operações 0, 4, 7, 8, 12, 39 e 42. A contagem não identifica qual delas falta em cada job. A próxima medição deve separar essas máscaras antes de admitir desenhos sem índices no caminho atual.

O contador de operação 35 corresponde a 16,38% das chamadas na variante. As quantidades de LOD variam com a cena. O denominador inclui descartes antecipados, erros e operações sem suporte. Os percentuais medem jobs, sem atribuir tempo de CPU ou ocupação da GPU. Os contadores usam a diferença entre amostras cumulativas do log em partida, entre 155 e 264 s. A CPU ainda prepara dados e comandos.

### Implementação e validação

O [parser Edge](src/spu/edge_hle.cpp) verifica ordem, intervalo e dependências. Para referências a vértices anteriores já modificados, mantém a avaliação sequencial na CPU. Os demais jobs elegíveis enviam índices big-endian, intervalo e peso em três palavras do cabeçalho. O [shader](ps3recomp/libs/video/rsx_d3d12_backend.c) decodifica o vértice de destino, aplica blendshapes e skinning quando necessários e interpola antes do empacotamento. O cálculo de posição para culling utiliza a mesma interpolação. A opção fica desligada por padrão.

O [teste de hardware](tools/test_edge_lod.py) compilou o HLSL do backend e executou-o via D3D11 em hardware. Os 5.296 componentes coincidiram com a referência escalar em 20 casos de quatro pesos e cinco tamanhos, incluindo os limites de grupo de 64 threads. A validação sintética cobre atributos float sem skinning, blendshapes ou culling. A execução em jogo usou D3D12. Ainda falta comparação visual determinística e validação numérica dos caminhos combinados.

### Fences e sincronização

O evento 25 registra o sinal da fila, os slots e o valor já concluído na troca. O evento 26 registra alvo e conclusão de cada espera síncrona de GPU. O evento 24 mede a espera de reutilização. As esperas foram preservadas.

| Contagem ou tempo | Controle | GPU LOD |
|---|---:|---:|
| Sinais de troca | 9.901 | 9.782 |
| Esperas síncronas de GPU | 441 | 428 |
| Retornos síncronos abaixo do alvo | 0 | 0 |
| Trocas que precisaram esperar | 5 | 8 |
| Espera acumulada de troca | 66,70 ms | 157,40 ms |
| Maior espera de troca | 25,47 ms | 25,92 ms |

Nas 13 trocas bloqueadas, a fence concluída estava uma unidade atrás do alvo e o sinal atual uma unidade à frente do alvo. Os oito eventos de pelo menos 20 ms terminaram no valor esperado. Quatro ocorreram em sequência entre 207,794 e 207,894 s na variante. Nesses quatro, sinalização e consulta do índice levaram menos de 0,006 ms por troca, enquanto a espera levou 25,07 a 25,92 ms. Os intervalos de flip chegaram a 32,30–34,32 ms. A demora está na conclusão observada depois do sinal. O trace não separa escalonamento do Windows, fila de apresentação e execução do driver. Os campos de GPU e Present no CSV usam o marcador anterior mais próximo e não provam dependência. A pausa de 4,38 s não reapareceu. A próxima investigação precisa correlacionar a fila DXGI/D3D12 com o escalonamento da GPU via ETW.

### Condições e anexos

Duas partidas automáticas válidas em 1920 × 1080, Mets contra Royals no Kauffman Stadium, mesmos dados, cache e comandos, D3D12 em janela, 8×, FPS livre e EDGE HLE ligado. Janela 145–265 s por processo, 19.325 intervalos, 1.171.034 eventos e zero descartes. A primeira tentativa não completou a preparação enquanto outra compilação estava ativa e foi descartada. O teste sintético terminou antes da janela medida. Sem uProf ou RGP durante as medições. Densidade bruta de 949,00 e 1.022,92 registros por flip. Ajuste pelo método do experimento 2, com pesos 4, 9, 56, 9, 9 e 4 para faixas de 200 a partir de 400. Os valores ajustados ficaram em 967,63 e 962,37 registros por flip.

[Controle](profiling/1080p-edge-lod/02-5/jobs.csv) · [GPU LOD](profiling/1080p-edge-lod/03-6/jobs.csv) · [Migração](profiling/1080p-edge-lod/03-6/edge-migrate.csv) · [Densidade](profiling/1080p-edge-lod/density.csv) · [Hashes A](profiling/1080p-edge-lod/run5.log) e [B](profiling/1080p-edge-lod/run6.log) · [Analisador](tools/edge_fences.py) · [Traces locais](C:/Users/kazz0/MLB16-Profiling-20270101/edge-1329)

---

## Experimento 6 · Readbacks de iluminação, fences e Edge Geometry · 01/01/2027

**Build do experimento 6.** O [executável de iluminação](build/profiling/lighting-rb/MLB16Recomp.exe) usa dispatch indireto, E92C desligada, lote de constantes da FIFO desligado e sincronização original. O [binário anterior](build/profiling/dispatch-rb/MLB16Recomp.exe) foi preservado. A nova build copia superfícies ARGB contíguas da iluminação em uma operação, com a mesma validação do mapeamento e o mesmo mecanismo de reservas. Nenhuma barreira foi removida.

Duas partidas automáticas em 1080p somaram 19.982 intervalos. Na versão final, o tempo médio após a fence para níveis de 64 a 512 caiu de 63,38 para 46,80 µs por leitura em relação ao experimento 5. A cena variou e a sequência de 85 leituras não apareceu. **A correção da travada de 220 ms permanece sem confirmação.** Três dos cinco quadros acima de 50 ms na versão final tiveram mais de 51 ms de espera pela fence de reutilização do buffer.

O renderer é híbrido. Na partida final, 61,33% das chamadas Edge contabilizadas seguiram para a GPU, 37,40% terminaram no caminho nativo da CPU, 0,09% foram descartadas antes da submissão e 1,18% registraram operação sem suporte ou erro. São contagens de jobs. O custo de CPU da preparação dos jobs enviados à GPU continua presente.

[Análise em partida](PROFILING_INGAME_1080P.md) · [Edge](profiling/1080p-lighting/edge.csv) · [Tamanhos e tempos](profiling/1080p-lighting/levels.csv) · [Fences](profiling/1080p-lighting/lighting-rb-1320/fences.csv)

### Condições e desempenho

Mesmo roteiro CPU contra CPU, Mets e Royals no Kauffman Stadium, dados e cache PSO inicial copiados por processo. D3D12 em janela, 1920 × 1080, anisotropia 8×, FPS livre, EDGE HLE ligado, RSX_CONST_BATCH=0 e D3D12_RSX_OVERLAP=0. Cada trace cobriu 145 a 265 s, com zero descartes e saída normal. Ativamos EDGE_HLE_STATS=1 e o evento 24 de troca de buffer. As partidas não são replays idênticos e há apenas uma amostra por versão. O hash SHA-256 da build final é `eeca408eead7f1db780dd0523f9514a94061a2b1e3c125e3645132f4cd57a5a8`.

| Métrica | A · CPU para níveis pequenos | B · final com empacotamento GPU |
|---|---:|---:|
| Intervalos / eventos | 10.340 / 622.211 | 9.642 / 602.779 |
| FPS médio | 86,17 | 80,36 |
| p50 / p95 / p99 em ms | 11,12 / 15,93 / 21,94 | 11,48 / 18,78 / 25,94 |
| Máximo em ms | 97,85 | 69,70 |
| Maior sequência de readbacks por quadro | 24 | 24 |
| Esperas registradas em move_to_next_frame | 1 | 52 |

### GPU-side · iluminação

No [backend D3D12](ps3recomp/libs/video/rsx_d3d12_backend.c), superfícies já empacotadas e sem preenchimento entre linhas usam uma escrita contígua dentro da faixa de iluminação. O caminho por linha permanece disponível para os demais casos. A versão A também usou CopyTextureRegion e conversão na CPU para níveis pequenos, substituindo o shader de empacotamento em 44 leituras. Essa experiência ficou opcional com D3D12_TINY_LIGHTING_CPU=1. A média de espera mais cópia em A foi 138,31 µs para esses níveis contra 135,84 µs na referência. Mantivemos o padrão anterior de empacotamento na GPU por falta de vantagem consistente.

| Média em µs por leitura, mesmo peso para cada dimensão | Referência 5 | A | B |
|---|---:|---:|---:|
| Amostras por dimensão | 20 | 11 | 26 |
| 4–32, espera / cópia | 133,35 / 2,49 | 135,62 / 2,69 | 153,41 / 2,54 |
| 64–512, espera / cópia | 418,95 / 63,38 | 373,79 / 46,48 | 375,16 / 46,80 |
| Oito dimensões, total | 309,09 | 279,29 | 288,96 |

A queda observada para a fase de cópia de 64–512 foi de 26,2%. A fase inclui Map, publicação dos bytes e Unmap. O evento não conta quantas superfícies tinham pitch contíguo. Há variação na espera da GPU e na sequência de cenas. A redução de 6,5% no total por leitura não permite prever ganho de FPS. O [teste de cópia](tools/test_lighting_copy.py) extrai a rotina C e simula a memória do convidado. Os 64 casos passaram para larguras de 4 a 512, escalas 1 e 1,5, com e sem padding, em ARGB e RGBA. O teste não valida a iluminação visual nem a concorrência do jogo.

### Fences da troca de buffer

O evento 24 registra o slot anterior e o próximo, valor sinalizado e alvo quando o buffer ainda não está pronto. A partir de 20 ms o log inclui também o valor concluído antes e depois. Em B foram 52 esperas, 36 de pelo menos 20 ms, mediana de 24,42 ms, p95 de 45,71 ms e 1.225,11 ms acumulados. Em todas, o alvo era o valor recém-sinalizado menos um. Não observamos alvo futuro nem repetição da pausa de 4,38 s. A causa da demora da fila continua aberta.

| Início em s | Quadro em ms | Espera em ms | Readbacks |
|---|---:|---:|---:|
| 211,807 | 67,99 | 61,92 | 0 |
| 228,683 | 61,31 | 51,56 | 0 |
| 230,074 | 69,70 | 61,88 | 0 |

A espera de troca é distinta da espera síncrona por readback. A próxima investigação deve correlacionar os envios da fila com execução e apresentação no Windows antes de alterar a reutilização de buffers. [Dados A](profiling/1080p-lighting/lighting-rb-1315/fences.csv) · [Dados B](profiling/1080p-lighting/lighting-rb-1320/fences.csv) · [Valores antes e depois](profiling/1080p-lighting/lighting-rb-1320/long-fences.log)

### CPU-side e GPU-side · Edge Geometry

Diferença entre a primeira e a última das 55 leituras cumulativas nos logs em jogo de cada partida, aproximadamente 108 s por versão. O [runtime](src/spu/edge_hle_runtime.cpp) inclui no contador gpu os descartes antecipados do [Edge HLE](src/spu/edge_hle.cpp). Por isso usamos gpu menos cull para submissões e ok menos gpu para conclusões na CPU. O denominador soma ok, occ, alloc_fail, fb_unsup e fb_err. Não houve oclusões contabilizadas em occ nem falhas de alocação.

| Caminho | A | B |
|---|---:|---:|
| Chamadas contabilizadas | 6.075.813 | 5.838.380 |
| Submetidas à GPU | 3.838.564 (63,18%) | 3.580.864 (61,33%) |
| Concluídas na CPU via HLE | 2.155.126 (35,47%) | 2.183.387 (37,40%) |
| Descartes antecipados | 3.804 | 5.285 |
| Sem suporte / erro | 67.969 / 10.350 | 49.489 / 19.355 |

Em B houve ainda 1.892.925 indicações de skinning e 819.605 de blendshapes, categorias sobrepostas. Os erros podem incluir operações parcialmente concluídas. O contador cull mede descarte antecipado na CPU por ausência de triângulos ou teste de limites, sem medir quantos triângulos o shader descartou. A CPU interpreta o fluxo RSX, prepara dados, mantém o ring e grava comandos. A GPU usa compute e ExecuteIndirect em caminhos elegíveis. É um renderer parcialmente GPU-driven. Para estimar tempo de CPU por caminho seriam necessários temporizadores separados ou nova amostragem por função.

[Análise de captura](tools/profile_lighting.py) · [Comparação](tools/compare_lighting.py) · [Execução A](profiling/1080p-lighting/lighting-rb-1315/run.log) · [Execução B](profiling/1080p-lighting/lighting-rb-1320/run.log)

---

## Experimento 5 · Dispatch ativo e investigação de pausas · 01/01/2027, 12h55–13h00

**Configuração do experimento 5.** Dispatch indireto ligado, E92C e lote de constantes da FIFO desligados, sincronização RSX original. A [build do experimento 5](build/profiling/dispatch-rb/MLB16Recomp.exe) é a mesma da coleta, com SHA-256 `221acf38dbcfe8992869f576f0892f69dd2315fae91da263a61463f3e2c9a1fd`. O [atalho de teste](tools/Play_FIFO_1080p.ps1) acompanha a build principal. O executável anterior, mapa e PDB estão no [backup local](build/profiling/pre-dispatch-a739b419). A nova build tem mapa de símbolos, sem PDB novo. As configurações dos experimentos anteriores são históricas.

**Conclusão.** A pausa reapareceu com o dispatch isolado. Em oito quadros de sete partidas, a mesma sequência de 85 readbacks e 85 submissões sem apresentação coincidiu com intervalos de 201,88 a 258,71 ms (mediana de 216,37 ms). Essa sequência explica parte da pausa. O RSX também aguarda trabalho do jogo. Não há base para desativar a sincronização necessária ao compressor SPU.

### Método e alcance

Uma nova partida automática em 1920 × 1080, Mets contra Royals no Kauffman Stadium, D3D12 em janela, FPS livre, anisotropia 8×, EDGE HLE ativo, mesmos dados iniciais, cache PSO e comandos do experimento 4. A janela de 145 a 265 s gerou 539.112 eventos sem descartes e 8.834 intervalos. O processo encerrou com código zero. Média de 73,63 FPS, p50 de 12,07 ms, p95 de 19,94 ms e p99 de 33,36 ms. Uma pausa de 4,38 s está incluída. A finalidade desta sessão instrumentada é diagnóstico e ela não constitui outro teste A/B.

Cruzei essa janela com as nove dos experimentos 3 e 4, totalizando 98.826 intervalos. Oito dos 12 intervalos de pelo menos 150 ms tinham 85 readbacks. Os quatro demais não registraram readback. Em todos os oito, a distribuição de dimensões foi idêntica, com 11 superfícies de 512 × 512, dez de cada dimensão quadrada de 256 a 4 em potências de dois e quatro de 256 × 128. A mediana do tempo de readback foi 38,05 ms. Somente a nova partida separa fence, cópia e motivo do envio. A correspondência histórica se baseia em contagens, tamanhos e tempos.

### CPU-side · quadro de 224,924 ms iniciado em 180,820 s

| Componente sem dupla contagem | ms |
|---|---:|
| Espera do RSX por trabalho do jogo | 130,752 |
| 29 intervalos de processamento da FIFO, incluindo esperas internas | 89,187 |
| Espera pela render thread fora desses intervalos | 2,413 |
| Tempo restante sem atribuição | 2,572 |

O marcador de espera pela render thread cobre 65,645 ms, dos quais 63,232 ms já estão dentro da FIFO. Retirando essa interseção, sobram 25,955 ms da FIFO, ainda com outros custos possíveis. A espera por trabalho do jogo teve 245 intervalos, 209 sem sinal do evento da FIFO e 36 com sinal. O caminho com temporizador de alta resolução contabiliza qualquer retorno diferente do evento como ausência de sinal. Isso não prova que reduzir o timeout adiante a produção de comandos.

### GPU-side · de onde vieram os 85 readbacks

O [backend D3D12](ps3recomp/libs/video/rsx_d3d12_backend.c) registrou **76 envios por troca do alvo de renderização** e nove por sincronização explícita com argumento 0xFFFFFFFF. Os envios reuniram 5.463 registros. Das 85 leituras síncronas, 80 começaram na faixa de iluminação 0x01775200–0x018CA900 definida em [main.cpp](main.cpp). As outras cinco começaram em 0x01775180, 128 bytes antes. A repetição dos endereços e dimensões é compatível com a geração dos níveis de textura de iluminação do estádio. Falta vincular cada leitura ao consumo pela SPU.

| Etapa dentro da espera pela render thread e da FIFO | ms |
|---|---:|
| Preparação e espera por fence em wait_for_gpu | 29,204 |
| Map, cópia e Unmap após a fence | 2,851 |
| Total de readback | 32,055 |

A primeira etapa representou 91,1% do tempo de readback. Os 32,055 ms estão integralmente dentro das esperas pela render thread. Os novos eventos 21 e 22 dividem o evento 13 em duas fases. O evento 23 distingue sincronização explícita (1), capacidade (2), troca de alvo (3) e limite do Edge (4). Os códigos estão no [cabeçalho do trace](ps3recomp/include/ps3emu/ps3_ftrace.h).

### Pausa distinta de 4.384,424 ms em 148,900 s

Não houve readback. O [log do backend](profiling/1080p-dispatch-rb/fence.log) registrou em move_to_next_frame a fence 13.199 enquanto aguardava 13.200 aos 2 e 4 s, sem indicação de remoção do dispositivo. O evento 12 de razão 2 durou 4.371,70 ms. O marcador da execução GPU desse envio durou 2,95 ms e não cobre toda a espera pela reutilização do buffer. O trace localiza o bloqueio, sem determinar por que a fence demorou a avançar.

### Próximos testes técnicos

1. Correlacionar a fence sinalizada antes da troca de buffer com o índice, o valor concluído e a fila D3D12. Preservar a espera de segurança antes de reutilizar recursos.
2. Registrar a primeira leitura SPU por endereço e o label que a libera. Avaliar agrupamento dos níveis só quando nenhum consumidor precisar dos dados intermediários. Comparar os bytes devolvidos e verificar iluminação e placar.
3. Correlacionar os intervalos sem sinal com a produção da FIFO pela PPU. Medir o que acontece antes da publicação do ponteiro PUT.

[Dez sessões](profiling/1080p-dispatch-rb/sessions.csv) · [Pausas e sequências](profiling/1080p-dispatch-rb/pauses.csv) · [Fases e endereços](profiling/1080p-dispatch-rb/phases.csv) · [Eventos dos dois quadros](profiling/1080p-dispatch-rb/events.csv) · [Execução](profiling/1080p-dispatch-rb/run.log) · [Analisador](tools/readback_bursts.py) · [Trace local](C:/Users/kazz0/MLB16-Profiling-20270101/dispatch-rb-1256/01-3/timeline.txt)

---

## Experimento 4 · E92C e dispatch isolados · 01/01/2027, 12h36–12h50

**O dispatch isolado é o candidato mais promissor para validação.** Após ajuste por carga, marcou +4,84% sobre o controle. A E92C marcou +0,96%. Houve uma partida por configuração, em ordem fixa. Os ganhos são preliminares. Mantivemos o lote da FIFO e as duas opções de SPU desligados por padrão.

| Métrica | Controle (01-0) | Só E92C (02-1) | Só dispatch (03-2) |
|---|---:|---:|---:|
| Intervalos de flip | 9.908 | 10.305 | 10.632 |
| FPS médio | 82,57 | 85,88 | 88,61 |
| Variação bruta | — | +4,01% | +7,31% |
| Registros de desenho por flip | 1.185,95 | 1.051,43 | 1.065,02 |
| FPS ajustado | 85,16 | 85,98 | 89,29 |
| Variação ajustada | — | +0,96% | +4,84% |
| Registros por flip ajustados | 1.026,45 | 1.017,11 | 1.022,87 |
| p50 em ms | 11,62 | 11,17 | 10,81 |
| p95 em ms | 17,77 | 16,92 | 16,93 |
| p99 em ms | 22,29 | 21,06 | 21,46 |
| Acima de 16,67 ms | 8,67% | 5,53% | 5,64% |
| Acima de 20 ms | 201 (2,03%) | 145 (1,41%) | 143 (1,35%) |
| Acima de 50 ms | 3 | 4 | 1 |
| Máximo em ms | 220,57 | 219,71 | 51,24 |

### Condições e limites

Três execuções independentes de Mets contra Royals no Kauffman Stadium, CPU contra CPU, mesmos comandos, dados e cache PSO inicial. D3D12 em janela, 1920 × 1080 confirmados nos três logs, FPS livre, anisotropia 8× e EDGE HLE ativo. RSX_CONST_BATCH=0 e D3D12_RSX_OVERLAP=0 nas três. O modo escalar da FIFO continuou processando os comandos. Os três binários usaram a mesma lista de link e os mesmos objetos, exceto pelo job Edge na segunda partida ou pelo par spu_channels e spu_dispatch_mt na terceira. Controle recomposto com ambas as opções desligadas.

A janela de 145 a 265 s de cada partida totalizou seis minutos em jogo, **30.845 intervalos e 1.932.111 eventos sem descartes**. Todos os processos encerraram com código zero. A análise começou depois da última partida. Os percentis usam a janela inteira. O ajuste segue o método do experimento 2, com os 118 segundos centrais e pesos 4, 49, 3, 6 e 9 para faixas de 200 registros por flip iniciadas em 600, 800, 1.000, 1.200 e 1.400.

O controle teve mais trabalho gráfico. A carga bruta de desenho caiu 11,34% com E92C e 10,20% com dispatch. A faixa 800–999 concentrou 49 dos 71 pontos de peso e registrou 85,06 / 87,03 / 89,62 FPS. Na faixa 1.400–1.599, o controle liderou com 92,84 contra 79,22 e 91,45 FPS. Jogadas, cortes de câmera e clocks variam. O experimento 3 mediu as duas opções juntas em outra série. Somar os ganhos isolados ou inferir uma interação entre as opções exigiria uma comparação com as quatro configurações na mesma série.

### CPU-side · threads, DMA e sincronização

| Métrica | Controle | E92C | Dispatch |
|---|---:|---:|---:|
| CPU do processo em ms acumulados por flip | 59,41 | 55,32 | 50,77 |
| Atividade SPU em ms somados por flip | 30,79 | 26,75 | 24,33 |
| Atividade SPU ajustada em ms por flip | 31,14 | 25,88 | 24,23 |
| Tempo SPU em ms por execução do runtime | 4,18 | 3,78 | 3,37 |
| FIFO ajustada em ms por flip | 4,681 | 4,770 | 4,668 |
| Contenção do lock de coerência | 5,89% | 6,01% | 5,73% |
| Espera acumulada nesse lock em ms por flip | 0,191 | 0,232 | 0,181 |
| GET / PUT / listas DMA por flip | 17.210 / 733 / 1.375 | 17.910 / 714 / 1.430 | 16.741 / 677 / 1.332 |

As seis SPUs tiveram atividade registrada. A SPU 0 acumulou o maior tempo nas três partidas, com 70,48 / 67,65 / 64,50 s. O p95 da duração dos intervalos ativos da SPU 4 passou de 10,75 para 7,43 e 8,82 ms. A atividade ajustada caiu 16,90% e 22,19%, mas inclui trabalho simultâneo e esperas curtas. Não houve eventos de espera de canal do tipo 3. A duração dessas esperas permanece desconhecida. Os IDs representam SPUs emuladas, sem correspondência fixa com núcleos físicos.

CPU do processo, tempo por execução, locks, DMA e contadores D3D12 vêm dos logs de 155 a 264 s, com valores arredondados pelo runtime. GET, PUT e listas são operações lógicas. Apenas as linhas identificadas como ajustadas usam pesos por densidade.

### GPU-side e quadros lentos

| Métrica | Controle | E92C | Dispatch |
|---|---:|---:|---:|
| Execução GPU em ms por amostra D3D12 | 3,068 | 2,966 | 2,841 |
| Compilações DXBC / criações de PSO | 18 / 16 | 17 / 15 | 18 / 16 |
| Tempo médio dos quadros acima de 20 ms | 24,73 | 26,43 | 25,15 |
| FIFO nesses quadros em ms | 7,51 | 8,75 | 7,85 |
| Espera RSX pela render thread nesses quadros em ms | 5,99 | 8,42 | 6,45 |
| Readback nesses quadros em ms | 0,72 | 1,23 | 0,85 |

Os piores intervalos do controle (258,274 s) e da E92C (254,410 s) tiveram 90,75 e 91,54 ms na FIFO e 42,05 e 42,95 ms de readback. O pior do dispatch (164,378 s) não teve readback. A sequência pode ter mudado. A ausência de uma pausa equivalente em uma partida não prova que o dispatch a eliminou. A análise divide o tempo do RSX por prioridade dos marcadores. Encode, readback e execução GPU podem se sobrepor à divisão e não devem ser somados a ela.

**Cobertura ampliada nesta rodada.** Os anexos separam as seis SPUs, os 489 intervalos acima de 20 ms, o restante dos quadros, a contenção, o DMA e os eventos de shader. Para limitar a série a três partidas e preservar o comparativo, não houve nova coleta uProf ou RGP. Atribuição por função, bloco, proprietário de lock e contadores físicos permanece limitada às medições anteriores.

[Resultados](profiling/1080p-spu-isolated/runs.csv) · [Faixas e pesos](profiling/1080p-spu-isolated/density.csv) · [SPUs](profiling/1080p-spu-isolated/workers.csv) · [Telemetria](profiling/1080p-spu-isolated/checks.csv) · [Grupos de frames](profiling/1080p-spu-isolated/groups.csv) · [Quadros lentos](profiling/1080p-spu-isolated/slow.csv) · [Hash do controle](profiling/1080p-spu-isolated/control.log) · [Hashes das variantes](profiling/1080p-spu-isolated/run.log) · [Analisador](tools/spu_isolated_report.py) · [Traces locais](C:/Users/kazz0/MLB16-Profiling-20270101/spu-isolated-1236)

---

## Experimento 3 · SPU E92C e dispatch indireto · 11h46–12h14

**Manter o controle.** A combinação reduziu o FPS mediano em 1,62% e o ajustado por carga em 4,97%. O p95 melhorou 3,09%, mas o p99 aumentou ligeiramente. O FPS bruto caiu nos três pares. A comparação mede as duas mudanças juntas e não identifica qual delas explica a diferença.

| Mediana por execução | Controle | E92C + dispatch |
|---|---:|---:|
| FPS médio | 83,24 | 81,89 |
| p50 / p95 / p99 em ms | 11,33 / 17,89 / 23,01 | 11,54 / 17,33 / 23,19 |
| Intervalos acima de 16,67 ms | 8,35% | 6,18% |
| Registros de desenho por flip | 1.120,78 | 1.100,71 |
| FPS ajustado | 84,83 | 80,62 |
| Registros por flip ajustados | 1.027,42 | 1.033,64 |

| Ordem | Build | Intervalos | FPS | p95 ms | p99 ms | >50 ms | FPS ajustado |
|---|---|---:|---:|---:|---:|---:|---:|
| 1 | Controle | 9.988 | 83,24 | 17,13 | 23,26 | 11 | 86,08 |
| 2 | Experimental | 9.870 | 82,25 | 17,34 | 25,89 | 10 | 80,62 |
| 3 | Experimental | 9.551 | 79,60 | 18,51 | 23,19 | 6 | 80,16 |
| 4 | Controle | 10.040 | 83,67 | 17,89 | 23,01 | 11 | 84,83 |
| 5 | Controle | 9.872 | 82,27 | 18,02 | 21,06 | 4 | 84,36 |
| 6 | Experimental | 9.826 | 81,89 | 16,83 | 21,06 | 3 | 84,67 |

### CPU-side

A soma dos intervalos de atividade SPU por flip passou de 27,59 para 28,30 ms. Após ajuste por desenho, passou de 28,63 para 27,58 ms (−3,66%). São tempos de várias threads em paralelo. O indicador inclui esperas curtas e não permite atribuir o resultado à E92C. Não houve eventos de espera de canal do tipo 3. Os campos vazios no CSV indicam ausência de medição. A FIFO ajustada passou de 5,116 para 5,233 ms por flip.

Nos logs de 155 a 264 s, o tempo de CPU do processo somado entre núcleos passou de 56,96 para 57,31 ms por flip e o tempo SPU por execução do runtime de 3,89 para 3,97 ms. Essas estimativas usam os totais arredondados de GPROF. Não houve nova amostragem por função ou bloco nesta série.

### GPU-side

A mediana do tempo de execução da GPU nos logs D3D12 passou de 2,954 para 2,937 ms por amostra. Mesmo com a mesma cópia inicial do cache, houve 43 misses de PSO no controle e 32 na experimental, somando as três execuções de cada lado. A diferença de 0,017 ms é pequena e as jogadas variaram. Não há evidência suficiente para atribuir ganho à GPU.

### Controle e interpretação

Seis processos independentes, Mets contra Royals no Kauffman Stadium, CPU contra CPU, mesmos comandos, cópias dos mesmos dados e cache, D3D12 em janela, FPS livre, EDGE HLE ativo e anisotropia 8×. Todos os logs confirmaram 1920 × 1080. RSX_CONST_BATCH=0 e D3D12_RSX_OVERLAP=0 em ambos os binários. A janela de 145 a 265 s somou **12 minutos, 59.147 intervalos e 3.657.145 eventos sem descartes**. O primeiro segundo teve entre 1.006 e 1.275 registros de desenho por flip. A seleção usou telemetria de jogo e imagens de preparação, sem inspeção visual contínua. Todos os processos encerraram com código zero.

O ajuste segue o método da FIFO abaixo. Nos 118 segundos centrais, as faixas 800–999, 1.000–1.199, 1.200–1.399 e 1.400–1.599 receberam pesos 52, 7, 12 e 5. A variação ajustada nos três pares foi −6,34%, −5,51% e +0,37%. A densidade de desenho não controla o trabalho de simulação, as câmeras ou os clocks. A amostra é pequena e não equivale a um replay determinístico.

### Código e validação

- [E92C](src/spu/edge_e92c.h) preenche palavras consecutivas na memória local e conserva a última iteração escalar para reproduzir os registradores finais. O [gerador](tools/build_spu.py) preserva o caminho original com interrupções habilitadas. O [teste diferencial](tools/test_edge_e92c.c) comparou todos os GPRs e os 256 KiB locais em 4.096 casos, 3.188 no caminho rápido, sem divergência.
- [Dispatch](ps3recomp/runtime/spu/spu_dispatch_mt.c) reutiliza o cache por thread de endereço e imagem, respeitando a prioridade do overlay. O [resolvedor](ps3recomp/runtime/spu/spu_channels.c) integra a consulta do cache ao desvio indireto com Clang. Falta medir acertos, colisões e custo por desvio em partida.
- As opções CMake `MLB16_SPU_E92C` e `MLB16_SPU_DISPATCH` ficam desligadas por padrão. Recompilar com ambas ativas reproduziu os três objetos SPU testados, exceto pelo timestamp. O experimento 4 avaliou as opções isoladas em uma série posterior. Usar uma captura separada para o uProf.
- O [atalho de teste](tools/Play_FIFO_1080p.ps1) força o lote desligado no binário de controle. No código atual o lote exige RSX_CONST_BATCH=1. Binários antigos preservam os padrões de compilação originais.

[Resultados](profiling/1080p-spu-ab/runs.csv) · [Faixas](profiling/1080p-spu-ab/density.csv) · [Verificações e telemetria](profiling/1080p-spu-ab/checks.csv) · [Ordem e hashes SHA-256](profiling/1080p-spu-ab/run.log) · [Capturas locais](C:/Users/kazz0/MLB16-Profiling-20270101/spu-ab-114626) · [Build experimental](build/profiling/spu-opt/MLB16Recomp.exe)

### Cobertura em relação ao relatório do Show 26

O perfil do MLB 16 já inclui traces por frame e thread, amostras de funções e blocos, DMA, alguns recursos D3D12 e um lock com identificação amostral do proprietário. O relatório de referência tem mais histórico de mudanças validadas, análise de PGO, páginas de memória, locks e detalhamento por shader. Para ampliar este perfil ainda faltam contadores de CPU como IPC e misses de cache, ocupação dinâmica e stalls de wavefronts, banda efetiva da GPU e cobertura de alocações e liberações do processo. Os testes A/B não substituem essas medições.

---

## Histórico · FIFO em lote e sincronização original

## Comparativo controlado da FIFO em 1080p · 01/01/2027 às 11h14–11h42

**Resultado — o lote de constantes de vértice não demonstrou ganho consistente em partida.** A mediana das médias de FPS subiu 0,65% com o lote ativo. Ao dar o mesmo peso às faixas de carga comuns, a mediana caiu 3,75%. Nos três pares a taxa ajustada foi menor com o lote ativo. Recomendo usar o modo desligado como controle nas próximas refatorações. A configuração padrão do jogo foi preservada.

| Mediana de três execuções por modo | Desligado | Ligado |
|---|---:|---:|
| FPS médio de cada partida | 81,00 | 81,52 |
| Tempo de quadro p50 | 11,56 ms | 11,54 ms |
| p95 | 17,63 ms | 17,66 ms |
| p99 | 21,39 ms | 20,63 ms |
| Acima do orçamento de 60 FPS | 8,39% | 8,45% |
| Intervalos acima de 50 ms | 4 | 5 |
| Registros de desenho por flip | 1.088,61 | 1.038,48 |
| Tempo na FIFO por flip | 5,21 ms | 4,83 ms |
| Espera pela render thread por flip | 3,26 ms | 3,15 ms |
| FPS ajustado por carga | 85,37 | 82,17 |
| FIFO ajustada por carga | 5,057 ms | 5,090 ms |
| Registros por flip após ajuste | 974,48 | 975,37 |

### Execuções individuais

| Par | Ordem | Lote | Intervalos | FPS | p95 ms | p99 ms | Máx. ms | >50 ms | FPS ajustado |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1 | Desligado | 11.471 | 95,60 | 14,26 | 16,91 | 138,37 | 4 | 96,96 |
| 1 | 2 | Ligado | 10.041 | 83,68 | 17,66 | 20,63 | 216,38 | 5 | 83,40 |
| 2 | 3 | Ligado | 9.782 | 81,52 | 17,97 | 20,66 | 121,90 | 5 | 82,17 |
| 2 | 4 | Desligado | 9.719 | 81,00 | 17,63 | 21,39 | 255,35 | 4 | 85,37 |
| 3 | 5 | Desligado | 9.259 | 77,20 | 20,15 | 27,04 | 272,49 | 21 | 81,39 |
| 3 | 6 | Ligado | 9.585 | 79,88 | 16,07 | 20,25 | 204,92 | 8 | 77,47 |

O primeiro par perdeu 12,46% de FPS bruto com o lote ativo. O segundo e o terceiro ganharam 0,65% e 3,47%, mas também tiveram 10,13% e 13,09% menos registros de desenho por flip. Após o ajuste, as variações de FPS foram −13,98%, −3,75% e −4,83%. O tempo ajustado de FIFO mudou +14,90%, +5,50% e −0,86%, respectivamente. O resultado do microbenchmark de constantes não se reproduziu de forma consistente no custo da FIFO inteira.

A quinta partida concentrou 21 das 29 travadas acima de 50 ms do modo desligado. O modo ligado teve 18 no total. Essa concentração e a variação de 77,20 a 95,60 FPS entre execuções do próprio controle tornam arriscado atribuir a diferença de travadas ao lote.

### Condições e método

Foram seis partidas automáticas independentes, com três execuções por modo, 120 s cada, 12 minutos úteis e **59.857 intervalos de flip**. Os traces cobrem de 145 a 265 s do runtime. Todos terminaram sem descartes. As taxas de apresentação do host diferiram das taxas de flip em menos de 0,01 FPS por execução.

- Mesmo executável rsx-p1-default, SHA-256 757A164E6E5427C6C6E10747AFFBA255E7C9CF4502F54EC4F720A3759A6F2F9E. A única opção de desempenho alternada foi RSX_CONST_BATCH=0 ou 1. D3D12_RSX_OVERLAP=0 nas seis partidas.
- Mesmos Mets e Royals, Kauffman Stadium, Play Now offline, CPU contra CPU, escalações padrão, opções e câmera automáticas iguais. Cada sessão partiu de uma nova cópia dos mesmos dados. Os 13 comandos virtuais foram consumidos em cada execução. As 49 imagens de preparação de cada partida terminaram antes da janela medida.
- D3D12 em janela, 1920 × 1080 confirmados pelo backend, VSync desligado, FPS livre, EDGE HLE ligado, anisotropia 8×. Cache PSO aquecido de 15.873 KiB, copiado do arquivo da primeira abertura antes de seu encerramento para inicializar os cinco testes seguintes. O estado interno do driver e as frequências do hardware não foram fixados.
- Sem uProf, RGP, geração de relatórios ou coleta adicional de threads durante os testes. O controlador Python aguardou entre os comandos. A análise dos traces começou após o encerramento do sexto processo.
- FPS bruto e percentis cobrem a janela inteira. O ajuste usa 118 segundos centrais por execução. Agrupei os segundos pela média de registros D3D12 por flip, em faixas de 200. Mantive as faixas presentes por pelo menos três segundos em cada sessão. Cada faixa recebeu o menor número de segundos observado entre as seis sessões como peso. As faixas 800–999, 1.000–1.199 e 1.200–1.399 receberam pesos 43, 8 e 5. Todos os segundos de cada faixa contribuíram para sua média. O ajuste representa principalmente a faixa 800–999 e exclui as cenas mais pesadas.
- A sequência de jogadas e os cortes de câmera variam. Três pares permitem identificar um sinal de regressão, sem estabelecer causalidade. Para isolar o custo do lote, o próximo teste deve repetir o mesmo fluxo de comandos e comparar ciclos por pacote e tempo por quadro.

[CSV das seis sessões](profiling/1080p-fifo-ab/runs.csv) · [Faixas de carga e pesos](profiling/1080p-fifo-ab/density.csv) · [Controlador](tools/fifo_ab.py) · [Analisador](tools/fifo_ab_summary.py) · [Capturas locais](C:/Users/kazz0/MLB16-Profiling-20270101/ab-1114)

---

## Perfil detalhado da partida anterior · FIFO ligada

Os dados abaixo pertencem à sessão de referência anterior e à coleta instrumentada. Não entram nas medianas do comparativo.

A partida automática entre Mets e Royals no Kauffman Stadium produziu **85,94 FPS**. Em **1.184 de 20.625 intervalos (5,74%)**, o jogo ultrapassou o orçamento de 16,67 ms. A prioridade é entender o trabalho do RSX e a dependência da thread de renderização. Entre os quadros acima de 20 ms, essas duas etapas consumiram juntas 16,45 ms em média.

## 1. O que foi medido

- **Sessão A, desempenho.** Build [rsx-p1-default](build/profiling/rsx-p1-default/MLB16Recomp.exe), SHA-256 `757A164E6E5427C6C6E10747AFFBA255E7C9CF4502F54EC4F720A3759A6F2F9E`. RSX_CONST_BATCH=1 e D3D12_RSX_OVERLAP=0. Quatro minutos dos 150 aos 390 s do runtime. O trace registrou 1.343.145 eventos sem descartes. Analisadores anteriores encerrados, sem uProf ou RGP durante a medição. O jogo exibiu uma sobreposição externa de monitoramento. Permaneceram ativos os contadores internos, a amostragem de threads e os contadores do Windows.
- **Sessão B, diagnóstico.** Outra partida no mesmo estádio com instrumentação adicional, símbolos e painel AMD. Seus tempos não entram na referência de FPS. O diagnóstico usa uma cópia compilada separadamente para registrar criação de recursos D3D12 e a thread que detinha o lock de coerência no início de contenções amostradas.
- **Cenário.** Play Now offline, escalação padrão, CPU contra CPU, apresentação híbrida, dia, céu limpo. Inclui jogadas, mudanças de câmera e transições da partida. Exclui inicialização, menus, carregamento, apresentação de abertura e tentativas interrompidas. Os dados do jogo foram copiados para C: por falta de espaço em D:. O perfil original foi preservado.
- **Ambiente.** Ryzen 5 5600G, RX 6650 XT, Windows, D3D12, 1920 × 1080 com escala 3/2, janela, VSync desligado, FPS livre, anisotropia 8× e EDGE HLE ativo. A sequência controlada pela CPU difere das partidas manuais anteriores. Houve 1.154 registros de desenho por flip nos segundos centrais contra 1.276 na referência manual. A diferença de FPS entre as sessões não isola o efeito da FIFO.

## 2. Cadência e caminho crítico por quadro

| Métrica | Resultado |
|---|---:|
| Média / mediana | 11,64 / 11,02 ms |
| p95 / p99 | 16,94 / 20,11 ms |
| Acima de 20 / 34 / 50 ms | 212 / 11 / 3 |
| Máximo | 259,92 ms |
| Apresentações do host | 20.624 intervalos, 85,94 FPS |

A tabela usa os pedidos de flip do jogo. O FPS é o inverso do intervalo médio. O [CSV por quadro](build/profiling/20270101-061526-857-15852/rsx_path.csv) contém todos os intervalos, inclusive os extremos. O [analisador](tools/rsx_frame_path.py) atribui cada trecho uma vez, priorizando FIFO, renderização, fence, semáforo, espera pelo jogo e tempo restante, nessa ordem. A soma foi verificada nos 20.625 intervalos. É uma reconstrução temporal, sem prova de dependência para cada evento.

| Tempo exclusivo em ms | Todos | Acima de 16,67 ms | Acima de 20 ms |
|---|---:|---:|---:|
| FIFO RSX | 4,895 | 7,582 | 9,144 |
| RSX esperando a render thread | 3,065 | 5,414 | 7,310 |
| Fence e semáforo fora dos itens anteriores | 0,002 | 0,003 | 0,000 |
| Espera pelo jogo com SPU ativa | 0,736 | 1,037 | 2,324 |
| Espera pelo jogo sem SPU ativa | 1,897 | 2,783 | 4,872 |
| Outros intervalos | 1,041 | 2,351 | 1,427 |
| **Tempo médio** | **11,636** | **19,171** | **25,077** |

O pico de 259,92 ms em t=252,052 s incluiu 107,65 ms de FIFO e 146,62 ms de espera pelo jogo. Houve 44,54 ms de readback sobrepostos. Os outros dois picos acima de 50 ms, em t=306,245 e 331,104 s, passaram 36,03 e 33,49 ms aguardando comandos sem SPU ativa, sem readback registrado. Investigar esses casos separadamente.

## 3. CPU-side · Threads, funções e blocos básicos

Na sessão A, entre 155 e 389 s do launcher, o processo usou em média 4,64 processadores lógicos. Os maiores tempos de CPU do Windows foram dos TIDs 22748 (219,66 s), 19184 (130,02 s), 29236 (116,63 s) e 11132 (100,13 s). O [registro por thread](build/profiling/20270101-061526-857-15852/threads.csv) usa contadores cumulativos, com resolução de cerca de um segundo. Os IDs mudam entre execuções.

No [trace do runtime](build/profiling/20270101-061526-857-15852/ftrace_report.txt), as seis SPUs somaram 26,29 ms de trabalho por quadro em paralelo. Os workloads 0x1 e 0x2 concentraram 44% e 43% desse tempo. As threads virtuais DataStream 12–15 passaram cerca de 11,6 ms por quadro esperando o semáforo em LR 0x00985358. Isso pode representar inatividade normal. Verificar dependências antes de alterar a sincronização.

### Amostragem do AMD uProf

Na sessão B, o [uProf 6.0](build/profiling/fifo-diag/capture-062238/cpu/report.csv) amostrou o processo por 25,830 s às 06h25min01s, com período de 1 ms e pilhas de usuário de até 128 níveis. O executável respondeu por 74,73% do tempo amostrado, ntdll por 9,14% e vcruntime140 por 6,19%. Algumas funções externas só têm endereço.

| Função do jogo | CPU do processo |
|---|---:|
| jobmod_8985f4aa5d54_eF5B8_spu_func_0000E92C | 3,45% |
| spu_indirect_branch | 2,26% |
| spu_lockline_lock | 1,49% |
| rsx_process_method | 1,32% |
| spu_lifted_lookup | 1,24% |
| func_005A5240 | 1,01% |
| try_run_gpu_edge_job | 0,93% |

Os TIDs 27956, 6484, 22452 e 3656 concentraram 20,91%, 10,76%, 9,41% e 6,60% da CPU. Esses percentuais incluem trabalho paralelo. Uma redução em CPU total pode não encurtar o quadro.

### Blocos básicos da build de diagnóstico

O [amostrador do runtime](build/profiling/fifo-diag/capture-062238/blocks.txt) registrou 32.452 posições de execução em lotes completos dentro dos primeiros 45 s do diagnóstico em campo. Só 1.299 caíram dentro do EXE. O restante inclui threads paradas ou em bibliotecas. A análise usa o MAP correspondente e desmontagem x64 das 80 funções mais amostradas. Agrupa endereços de instruções válidas pelo início de bloco inferido de saltos, chamadas e retornos. São amostras de posição, sem contagem exata de execuções. Os RVAs valem apenas para esse binário.

| Função | RVA do bloco | Amostras |
|---|---|---:|
| SPU E92C | 0x0FFEF730 | 57 |
| vmx_vmaddfp | 0x03CA8580 | 39 |
| spu_lifted_lookup | 0x101B5C97 | 17 |
| ppu_resv_break_line | 0x00062C67 | 14 |
| tex_csum | 0x0004EEE0 | 11 |
| d3d12_draw_indexed | 0x0000CF13 | 10 |

**Contadores físicos da CPU indisponíveis.** O uProf recusou assess, cpi, branch, data_access e inst_access com WSL2 habilitado. [Log das cinco tentativas](build/profiling/20270101-061526-857-15852/pmu.log). IPC, erros de previsão de desvios, misses L1/L2/L3 e ciclos de espera por memória permanecem sem medição. Uma coleta PMU exigirá um ambiente compatível. Nenhuma configuração de virtualização foi alterada.

## 4. GPU-side · Execução, shaders e caches

Na sessão A, a GPU executou em média 3,16 ms por intervalo (p95 4,84 ms). A preparação de comandos D3D12 na CPU levou 2,49 ms (p95 5,29 ms). O maior motor 3D do processo registrou 28,97% em média e pico de 40% em 136 amostras. A métrica do Windows mede atividade do motor. A ocupação das unidades de computação exige medição própria.

### Tradução em tempo de execução

A [telemetria em campo](build/profiling/20270101-061526-857-15852/ingame.log) abrange 1.027 janelas de aproximadamente 20 flips entre 155 e 389 s do launcher. São limites aproximados pelo tamanho do log observado a cada segundo. Entre as 9.403.288 consultas de PSO houve 15 misses. Foram contabilizadas 15 decodificações de fragment shader (2,19 ms totais), 15 etapas DXBC (0,15 ms) e 15 criações de PSO (12,67 ms). O maior total de criação por janela foi 4,50 ms. O cache de vertex shaders permaneceu em 57 entradas sem novas decodificações e o de fragment shaders passou de 223 para 238. Caches aquecidos limitam a generalização desse resultado.

### Dois quadros do Radeon GPU Profiler

[Quadro 1](build/profiling/fifo-diag/capture-062238/MLB16Recomp_2027-01-01_06-25-46.rgp) e [quadro 2](build/profiling/fifo-diag/capture-062238/MLB16Recomp_2027-01-01_06-26-13.rgp) foram capturados na sessão B após o uProf. O [extrator](build/profiling/fifo-diag/rgp.py) lê metadados AMD PAL dos objetos ELF e confere acertos mais falhas contra solicitações. As estatísticas de registradores contam entradas por estágio, sem ponderar o número de vezes que cada shader executou.

| Estágio de hardware | Entradas 1 / 2 | VGPR mediana 1 / 2 | VGPR máx. | SGPR mediana | SGPR máx. | Wave |
|---|---:|---:|---:|---:|---:|---:|
| .gs | 189 / 190 | 46 / 46 | 74 | 48 | 94 | 32 |
| .ps | 189 / 190 | 17 / 17,5 | 56 | 54 | 102 | 64 |
| .cs | 6 / 6 | 11 / 11 | 64 | 24 | 62 | 32 |

| Cache | Misses 1 | Misses 2 | Acertos 1 / 2 |
|---|---:|---:|---:|
| Instruções | 765.780 | 761.409 | 89,75% / 89,73% |
| Escalar | 462.305 | 462.613 | 87,57% / 87,52% |
| L0 | 2.760.471 | 2.744.260 | 91,31% / 91,33% |
| L1 | 3.890.883 | 3.868.537 | 18,31% / 18,38% |
| L2 | 1.613.916 | 1.605.018 | 58,89% / 58,87% |

Os dois quadros têm perfil de cache semelhante. Ainda faltam ocupação dinâmica por CU, largura de banda efetiva da VRAM e stalls por wavefront. O tamanho da wave e o uso de registradores não determinam esses valores. O [painel AMD](build/profiling/fifo-diag/capture-062238/rdp.log) avisou que a configuração parcial de ETW pode omitir Signal/Wait do D3D12. Para orientar mudanças de shader, correlacionar o tempo dos passes com esses contadores antes de priorizar os misses L1.

## 5. Memória, alocações e leitura GPU → CPU

Na sessão A, a memória dedicada do processo ficou em 1.001,86 MiB em média, com pico de 1.011,45 MiB. A memória compartilhada atingiu 592,02 MiB e o conjunto residente do processo chegou a 1.571,20 MiB. O runtime registrou entre 498 e 522 alvos fora da tela (107,5 a 116,4 MiB), 1.344 a 1.576 texturas de 2.048 slots, até 191,7 MiB de vertex buffers estáticos e até 14 recursos na fila de liberação. Esses números não mostram esgotamento da VRAM pelo processo.

Nos primeiros 45 s da sessão B em campo, [510 chamadas CreateCommittedResource](build/profiling/fifo-diag/capture-062238/ALLOC.csv) tiveram sucesso. O custo agregado foi de 318,82 ms, máximo de 1,47 ms por chamada.

| Origem na cópia instrumentada | Chamadas | Tempo total |
|---|---:|---:|
| Alvo de renderização, linha 7819 | 190 | 122,28 ms |
| Upload de inicialização, linha 7890 | 190 | 97,68 ms |
| Textura, linha 6525 | 104 | 76,46 ms |
| Recurso de cubemap, linha 8092 | 26 | 22,39 ms |

O volume acumulado foi de 41,125 MiB em heaps padrão e 18,5 MiB em upload. A medição cobre chamadas de criação no backend instrumentado. Não representa crescimento líquido, liberações, alocações internas do driver ou todo o heap da CPU. Testar a reutilização dos uploads de inicialização com proteção por fence antes de alterar a política de cache.

## 6. DMA, sincronização e locks

- Na sessão A, 160 intervalos tiveram readback, com 705,69 ms acumulados. O marcador de espera do host pela GPU teve média de 0,40 ms e p95 de 0,54 ms. Os spans de CPU e GPU se sobrepõem. Os timestamps medem a duração da GPU, com posicionamento aproximado no relógio do host.
- O runtime contou 352.248.193 GETs de DMA das SPUs (180.526 MiB), 13.567.204 PUTs (11.080 MiB) e 28.391.913 listas no trecho de telemetria. São movimentos lógicos do runtime entre memória emulada e SPUs. Não medem tráfego físico de PCIe, DRAM ou VRAM.
- O lock de coerência PPU/SPU teve aproximadamente 210,37 milhões de aquisições e 12,91 milhões de contenções (6,14%). Foram 3,984 s de espera acumulada entre threads e nenhum Sleep contabilizado. Os contadores são truncados em milhares a cada janela e os tempos arredondados.
- Para identificar proprietários, a cópia de diagnóstico registrou o TID na aquisição por compare-and-exchange e amostrou uma em 4.096 contenções por thread. Entre [588 amostras](build/profiling/fifo-diag/capture-062238/OWNER.csv), os proprietários iniciais mais frequentes foram 17864 (127), 13024 (123), 25960 (114), 22452 (106) e 25556 (106). O TID 17864 também apareceu como solicitante 125 vezes. A amostra não determina quem segurou o lock durante toda a espera. As durações de referência vêm da sessão A. A cobertura de proprietários está limitada ao lock de coerência.

## 7. Ordem de investigação

1. **Quadros acima de 20 ms.** Separar no RSX o tempo de processamento efetivo, a espera pelo fim da renderização e os readbacks. Verificar se a redução de espera também reduz o p95 e o p99. Manter a barreira de publicação dos dados usados pela SPU.
2. **SPU E92C e dispatch indireto.** Medir o bloco 0x0FFEF730 e os destinos mais comuns de spu_indirect_branch. Testar uma mudança de cada vez e verificar a correção dos jobs e o tempo de CPU por quadro.
3. **Alocações D3D12.** Avaliar reutilização de buffers de upload. Comparar criações por minuto, maior duração individual, consumo de VRAM e integridade visual.
4. **Shaders.** Investigar picos de criação de PSO em cache frio em uma sessão separada. A atividade observada no cache aquecido não explica sozinha o p99.

O comparativo de seis partidas na abertura deste relatório avalia o efeito da FIFO em lote separadamente.

## 8. Evidências e limites

[Resumo por etapa](build/profiling/20270101-061526-857-15852/summary.txt) · [Intervalos de flip](build/profiling/20270101-061526-857-15852/frames.csv) · [Trace A](build/profiling/20270101-061526-857-15852/timeline.txt) · [Contadores do processo](build/profiling/20270101-061526-857-15852/host.csv) · [Trace B](build/profiling/fifo-diag/capture-062238/timeline.txt) · [Código da instrumentação](build/profiling/fifo-diag/build.py) · [Análise das amostras](build/profiling/fifo-diag/samples.py)

O trace B abrangeu 95 s, com 513.756 eventos e zero descartes. O processo permaneceu aberto depois da coleta programada e o log registrou encerramento às 11h03. As estatísticas de blocos, locks e alocações usam somente os ticks 286328406–286373406, anteriores aos disparos RGP. Os dados posteriores à janela planejada foram descartados da análise. O uProf usa o recorte próprio de 25,830 s. Os anexos em build/profiling são locais e podem faltar em outro clone.

