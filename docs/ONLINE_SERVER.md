# MLB 16: The Show (BCUS01089) — Local Online Server

Servidor local loopback para **Diamond Dynasty (DD)** solo/local no MLB 16 (`BCUS01089`), adaptado do servidor do MLB 15 (`BCUS00236`) ao protocolo e às novidades reais do MLB 16 (HTTP/1.1 XML REST + `989fls` TCP AES-256-ECB).

## Portas Padrão

| Serviço | Endereço |
| --- | --- |
| HTTP/1.1 REST (XML) | `http://127.0.0.1:10218` |
| TCP `989fls` (AES-256-ECB) | `127.0.0.1:10219` |

(Portas distintas do MLB 15 `10215`/`10216` para evitar conflitos.)

## Funcionalidades Diamond Dynasty (MLB 16)

- **Identidade, Login e Recompensas**:
  - `mlb_login.login` / `post_update` + servidor TCP `989fls` (`127.0.0.1:10219`), ticket local `MLB16LOCAL` (`UP9000-BCUS01089_00`).
  - Ciclo diário de login (`mlb_login.check_daily`) e notificações (`inventory.check_for_rewards`).
- **Elenco, Legends e Equipamentos (`BE59` + `item_data_client.xml`)**:
  - Extração automática dos dados do próprio disco do usuário (`server/extract_disc_assets.py`): `live_roster.zip` (**1.278 jogadores reais 2016** em formato `BE59`), `item_data_client.xml` (**136 equipamentos/patrocínios**, 8 tabelas de metadados) e `services.xml` (**345 rotas REST**).
  - **55 Legends autênticas** do MLB 16 (`series_id=10003`, `i_am_legend=true`, raridades `0..4`).
  - **13 slots de equipamento** (`0..12` / `item_id_1..13`) para o DD Player (`-1`).
  - Catálogo embutido de **66 estádios** (30 MLB, 10 Classic, 26 Minor League) para `arena_buy_stadiums.*`, `inventory.view` e `marketplace.*`.
- **Novidades do Diamond Dynasty 16 (`server/dd_mlb16.py`)**:
  - **Show Shop** (`show_shop_product.*`): compra de pacotes e bundles com Stubs.
  - **Card Collection & Quick Sell** (`inventory.view_collection`, `inventory.quick_sell`, `item.view_player`): filtro por série (`1337` Live / `10003` Legend), preview e venda rápida por raridade (`5` / `25` / `100` / `1000` / `5000` Stubs).
  - **Captains & Ticket Counter** (`faction.view`, `faction.view_store`, `faction.purchase_product`): 6 Capitães (Donaldson, deGrom, Altuve, Rizzo, Hosmer, Ortiz), XP/Nível persistente e loja de Tickets.
  - **Missions** (`mlb_quest.view`, `mlb_quest.advance`, `mlb_quest.complete`): missões persistentes de Starter, Statistical, Collections e Conquest.
  - **Conquest** (`arena_quests.*`): mapa hexagonal com 30 strongholds MLB, reforços, ataque/simulação, movimento e troca de fases.
  - **Battle Royale / Gauntlet** (`arena_gauntlet.*` + `arena_squad.view_picks` / `pick_card` / `view_rewards` / `delete_gauntlet`): entrada de 1.500 Stubs, draft de 25 rodadas e marcos de recompensa (2/6/12/20 vitórias).
  - **Unified Game API & History** (`mlb_game.create` / `view` / `view_details`, `player_archive.history`, `player.deserter*`) integrada ao histórico, boxscores, stats e recuperação de energia de arremessadores.
- **Sistemas Compartilhados**:
  - My Squad, Lineup/Rotação, logos customizados/padrão com ETag/304, Play vs CPU, Extra Innings (XI), Marketplace com preenchimento offline de ordens, conquistas e energia de arremessadores.

## Componentes

- **`src/online/mlb16_online.h` / `src/online/mlb16_online.cpp`** — Bridge HLE ativada com `MLB16_LOCAL_SERVER=1` ou `--online`, incluindo os NIDs extras do MLB 16 (`0xAD6A2E5B`, `0xA1709ABD`).
- **`server/`**:
  - `server/server.py` — HTTP/1.1 loopback (`127.0.0.1:10218`).
  - `server/fls.py` — TCP `989fls` (`127.0.0.1:10219`).
  - `server/xml_proto.py` — Envelope XML, multipart e `ServiceRegistry` (`services.xml`).
  - `server/rosters.py` — Parser `BE59` para os 1.278 jogadores e 55 Legends.
  - `server/dd.py` — Core DD + 66 estádios + 13 slots de equipamento + `series_id`.
  - `server/dd_mlb16.py` — Rotas novas do MLB 16 (Show Shop, Collection/Quick Sell, Captains, Missions, Conquest, Battle Royale, `mlb_game.*`).
  - `server/routes.py` — Despachante para as **345 rotas** do `services.xml`.
  - `server/extract_disc_assets.py` — Extrator local dos assets da ISO/dump para `server/content/`.
  - `server/test_server.py` — Suíte de testes unitários e ponta a ponta.
- **`launcher/main.cpp`** — `MLB16Launcher.exe` inicia o servidor automaticamente e o encerra junto com o jogo.
- **`Play_MLB16_Online.bat`** — Atalho CLI para subir o servidor e abrir o jogo com `--online`.

## Uso Manual (CLI)

```powershell
# 1. Extrair assets do disco (se ainda não existirem em server/content/)
python -B server\extract_disc_assets.py

# 2. Rodar o servidor
python -B server\server.py --port 10218 --profile player --verbose

# 3. Ou usar o script completo
.\Play_MLB16_Online.bat

# 4. Rodar a suíte de testes
python -B -m unittest discover -s server -p "test_*.py" -v
```
