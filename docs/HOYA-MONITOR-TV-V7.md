# Monitor TV HOYA V7 dentro do JRC Conversas

A tela usa a autenticação e a conta do JRC. Não existe um segundo login de TV.
O layout e os sete painéis vêm da V7 de 03/12/2026, incluindo filtros múltiplos,
equipes abaixo das filas, temas, modo TV e CSV. O documento V7 fica isolado em
um iframe sem acesso à sessão do JRC. Somente o componente Vue consulta a API
autenticada e repassa o snapshot normalizado por `postMessage`.

## Abrir e executar

- Menu: Contact Center → Monitoria → Monitor TV HOYA.
- Rota: `/app/accounts/ID/contact-center/monitor-tv`.
- Recursos e permissões: `jrc_contact_center` habilitado, conta ativa e acesso
  ao Contact Center. Usuários nativos administrador/agente podem visualizar;
  permissões de papéis personalizados seguem a política existente.
- Servidor: `bundle exec rails server`; worker: `bundle exec sidekiq -C config/sidekiq.yml`.
  O worker precisa consumir `default` e `low`.
- A imagem existente do JRC inclui os fontes Python e `python3`. Não se abre
  uma porta adicional nem se instala um segundo servidor web de monitoramento.

Antes de utilizar uma nova imagem, execute a migração pelo procedimento normal
do JRC (`RAILS_ENV=production bundle exec rails db:migrate`).

## Configuração privada por conta

O arquivo recebido deve ficar fora do repositório, dos assets e do contexto da
imagem. Importe-o diretamente no servidor:

```sh
RAILS_ENV=production bundle exec rails runner script/import_hoya_tv.rb ID /private/acesso_api.json
```

O importador aceita `base_url`, `username`, `password` e `whatsapp_campaigns`.
O cadastro fica na tabela `jrc_hoya_tv_connections`, com Active Record Encryption.
Não há senha preenchida no código, no HTML, nos exemplos ou nos argumentos dos jobs.
Preserve as chaves de criptografia da instalação entre atualizações.

Os cookies e os blocos brutos usados na normalização ficam criptografados no
Redis, separados por conta, versão de configuração e grupo de coleta. São
restaurados na memória do cliente Python em cada execução; o login é refeito
uma vez quando uma consulta identifica sessão expirada. A TV recebe apenas os
campos normalizados e os diagnósticos necessários.

Cadências são configuradas no `settings` da conexão, por um administrador do
servidor, sem alterar o arquivo de credenciais:

```ruby
c = JrcHoyaTv::Connection.find_by!(account_id: ID)
c.update!(settings: { live_interval: 5, history_interval: 120,
                      live_stale_after: 30, history_stale_after: 360 })
```

Sem configuração adicional, as metas são 5 s e 120 s, com atraso a partir de
15 s e 360 s, respectivamente. Os intervalos mínimos são 5 s para dados atuais
e 60 s para históricos. A alteração de configuração cria um novo namespace de
cache e impede a reutilização da sessão anterior.

## Coleta, cache e períodos

Agentes, usuários e filas são lidos sequencialmente no grupo `live`. Sessões e
eventos de pausa são lidos em um job separado `history`. O processo Python é
executado por stdio; não recebe segredos por argv nem produz logs com corpos
da API. A normalização e a paginação originais foram preservadas em `vendor/`.

Cada grupo tem uma trava distribuída e uma reserva de agendamento no Redis.
TVs com a mesma conta/período leem o mesmo snapshot. Períodos distintos têm
caches históricos distintos; as coletas históricas da conta são serializadas
para preservar os cookies e evitar consultas sobrepostas. Só há uma consulta
atual compartilhada por conta, independentemente do período de cada TV.

Uma leitura de tela renova a atividade por 60 s. Os jobs se encerram quando
não há TV ativa. A coleta é retomada no próximo acesso. A página consulta o
cache a cada 5 s, sem recarregar o iframe. O agendador Sidekiq e a ocupação das
filas podem acrescentar atraso à meta; cada fonte informa seu horário real e
o último intervalo observado no detalhe de atualização.

“Última hora” e “Hoje” são janelas móveis no fuso America/Sao_Paulo. Um período
fixo é mantido até nova escolha, com limite de sete dias. Não se acrescentam
resultados de consultas sobrepostas: cada consulta substitui integralmente o
recorte obtido com a paginação V7. `sessionUuid` repetidos são preservados.

O período termina no instante da consulta, sem o deslocamento fixo de dez
minutos do gerador estático. A origem aceitou essa janela no teste real. Isso
não comprova ausência de atraso de ingestão nem simultaneidade entre fontes.
Os horários e períodos efetivos das duas fontes históricas são conservados
separadamente, inclusive quando uma falha e a outra atualiza.

## Falhas e integridade visual

Cada fonte conserva a última leitura válida e a hora correspondente. Uma
falha não transforma os valores em zero. A primeira leitura ainda ausente é
identificada como pendente; totais históricos não são apresentados como
confirmados antes dessa leitura. Atrasos e falhas têm indicação própria;
“Ao vivo” depende de agentes, usuários e filas recentes, sem erro.

401 e o 400 observado para cookie inválido renovam a sessão uma vez; 403/429 interrompem as consultas restantes do
ciclo. Tentativas seguintes usam espera progressiva, limitada a 120 s para
`live` e 900 s para `history`. Um subprocesso tem prazo de 90/210 s e a trava
expira depois desses limites. Respostas sem a reserva vigente são descartadas.

Filtros, busca, aba, temas, equipes abertas, paginação e rolagem são mantidos
quando possível. Equipes são remapeadas por campanha/fila/canal, mesmo se a
ordem mudar. `pauseMediaEvidence` é invalidado a cada snapshot. Seleção vazia
continua significando Nenhum. Remoções de opções são anunciadas. O CSV é
construído sincronamente sobre uma versão do snapshot e inclui todo o recorte.

Não se extrapolam visualmente os contadores. Os tempos são as últimas leituras.
Login não define início da jornada; pausas por endpoint e tempo consolidado da
pessoa continuam separados. Cobertura parcial, canal não confirmado, identidade
de sessões e alvo de fila conservam os avisos V7.

## Validação

O pacote original passou na reconstrução offline e nos 43 grupos de verificações.
Há testes próprios para retenção da última leitura, substituição do histórico,
UUID repetido, janela da fonte que falhou, limite de requisições e renovação de
cookies. O componente Vue testa polling, iframe estável, transporte recuperável,
revogação de acesso e envio de objetos clonáveis ao iframe.

```sh
python3 -B -m unittest discover -s test/hoya_tv -p 'test_*.py'
pnpm exec vitest run app/javascript/dashboard/routes/dashboard/jrcContactCenter/views/MonitorTvPage.spec.js
```

O teste do JavaScript V7 com a amostra privada usa:

```sh
HOYA_V7_SAMPLE=/private/painel_normalizado_20261203.json node test/hoya_tv/live_refresh.cjs
```

Ele verifica filtros vazios, equipes estáveis após reordenação, modo/aba,
invalidação do cache de mídias, total de pausas (05:34:47) e CSV da amostra.
A amostra com dados reais não é incluída no Git nem na imagem.

No teste real local de 03/12: 160 endpoints, 141 filas, 444 sessões completas
na janela de 16:36:08–17:36:08. Eventos de agentes: 2.613 de 2.773, parciais
(`bounded_single_page_count_mismatch`); 79 intervalos por endpoint normalizados.
Sessões levaram ~2,45 s e eventos ~2,04 s nesse ciclo. Três leituras iniciais
completas das fontes atuais levaram 0,61–0,97 s por ciclo, e os jobs reais
demonstraram intervalo maior que a meta por causa do agendador. Esses valores
são evidência de teste, não garantia de capacidade ou limite oficial da API.

O JRC retornou 401 para acesso anônimo e por outra conta, 200 para o agente
da conta, 422 para período inválido. Duas sessões usaram a mesma versão de
cache. Senha, URL privada, cookies e blocos brutos não aparecem no payload.

A publicação usa a revisão exata validada, em tag imutável por SHA. O deploy é uma etapa separada.

Na validação real de cookie inválido, a API retornou 400; o cliente renovou uma única vez e recuperou as três fontes. O ciclo seguinte fez três consultas e nenhum login. A expiração 401 também tem teste isolado. Alguns tempos de login ficaram indisponíveis: a duração e os horários recebidos apresentaram divergência de aproximadamente 49 s em relação à observação local, além da tolerância V7 de 30 s. O sistema conserva essa validação e informa a limitação; não corrige o relógio da origem nem inventa tempos.

O CSV é gerado no documento V7 e o download é iniciado no JRC, após verificar que a mensagem veio do iframe corrente. O modo TV ocupa a área da aplicação mesmo quando o navegador não oferece tela cheia nativa. A resolução recomendada para a visão geral horizontal é 1920×1080; em telas menores, tabelas e o modo TV podem exigir rolagem horizontal, preservando os registros e a composição V7.

## Arquivos desta integração

- `.github/workflows/build-ghcr.yml`
- `app/controllers/api/v1/accounts/jrc_contact_center/monitor_tv_controller.rb`
- `app/javascript/dashboard/api/jrcContactCenter.js`
- `app/javascript/dashboard/i18n/locale/en/jrcContactCenter.json`
- `app/javascript/dashboard/routes/dashboard/jrcContactCenter/ContactCenterLayout.vue`
- `app/javascript/dashboard/routes/dashboard/jrcContactCenter/routes.js`
- `app/javascript/dashboard/routes/dashboard/jrcContactCenter/views/MonitorTvPage.spec.js`
- `app/javascript/dashboard/routes/dashboard/jrcContactCenter/views/MonitorTvPage.vue`
- `app/jobs/jrc_hoya_tv/collect_job.rb`
- `app/models/jrc_hoya_tv/connection.rb`
- `app/services/jrc_hoya_tv/cache.rb`
- `app/services/jrc_hoya_tv/window.rb`
- `config/routes/jrc_contact_center.rb`
- `db/migrate/20261203190000_create_jrc_hoya_tv_connections.rb`
- `db/schema.rb`
- `docker/Dockerfile`
- `docs/HOYA-MONITOR-TV-V7.md`
- `script/import_hoya_tv.rb`
- `services/hoya-tv/bridge.py`
- `services/hoya-tv/frontend/layout.html`
- `services/hoya-tv/frontend/painel.css`
- `services/hoya-tv/frontend/painel.js`
- `services/hoya-tv/vendor/hoya_colab_core.py`
- `services/hoya-tv/vendor/hoya_pause_detail.py`
- `services/hoya-tv/vendor/hoya_pause_normalize.py`
- `services/hoya-tv/vendor/hoya_snapshot_collect.py`
- `services/hoya-tv/vendor/hoya_snapshot_normalize.py`
- `test/hoya_tv/dom_vm.cjs`
- `test/hoya_tv/live_refresh.cjs`
- `test/hoya_tv/test_bridge.py`

## Estado da entrega local

A compilação de produção dos assets, os seis testes Python, os seis testes Vue e as verificações de filtros/CSV estão aprovados. Foram inspecionados o JRC autenticado e a V7 em navegador real, nos temas claro/escuro, em modo TV, com duas equipes abertas, seleção vazia preservada e janela móvel. O download físico do CSV foi confirmado em 04/12/2026 no navegador Chromium: UTF-8 com BOM, 17 colunas e quatro linhas de resumo. O total de 38 intervalos e 1.629 segundos (00:27:09) coincide com o painel; os subtotais por canal fecham esse total. O download delegado ao JRC também tem teste automatizado.

Na retomada de 04/12/2026, o Docker Desktop estava parado. Foram iniciados os três contêineres isolados desta validação e concluído o teste do CSV. Nenhuma alteração foi aplicada em produção.

Cadência observada nos logs locais de jobs, excluindo pausas longas da validação (não é garantia de limite da origem):

- live: mediana 7.24 s, percentil 95 11.18 s, 2937 intervalos.
- history: mediana 122.66 s, percentil 95 126.55 s, 184 intervalos.

## Ajustes de apresentação e jornada — 04/12/2026

O monitor abre em uma janela sobre o JRC, com fechar e modo TV. O histórico usa somente Última hora e Hoje, no seletor compacto junto às abas. O detalhe de atualização de cada fonte permanece disponível no controle Coleta. Os filtros duplicados do quadro lateral de filas foram retirados; os filtros superiores continuam controlando o quadro. Os cartões de filas são compactos e o percentual antes chamado No alvo é exibido como SLA, preservando a base e a janela informadas pela origem.

A tabela pode ser ordenada por nome, situação, tempo logado ou fim da jornada. A regra solicitada é primeiro login do dia + seis horas, com vermelho a partir de 5h45 e indicação de excedente após seis horas. A referência é compartilhada por usuário, mantida no cache privado no servidor e não reinicia em reconexões observadas. O contador usa o horário da última coleta; uma fonte parada não aparenta atualização ao vivo.

Limite da origem: User.LogonTime representa a sessão recebida da API. O sistema conserva o menor login observado no dia, no fuso de Brasília; não pode assegurar que não houve login anterior ao início da coleta, nem recuperar essa referência se o Redis for perdido. A tela identifica essa referência como primeiro login registrado e informa essa limitação. Login do dia anterior, futuro ou ausente não recebe fim de jornada inventado. A referência não depende de escolher histórico Última hora ou Hoje.

O motivo atual de indisponibilidade vem de Agent.freeReasonDescription, validado na API real (161 endpoints; 50 motivos preenchidos na consulta de 04/12). Só aparece para o estado indisponível; motivo ausente é informado como tal, sem reutilizar pausas históricas. Aguardando e filas com espera recebem alerta vermelho pulsante; zero em fila recebe verde. Valores ausentes não são tratados como zero. A pulsação tem ciclo de 1,6 s e respeita a preferência de movimento reduzido, mantendo o vermelho estático nesse caso.

## Indicadores por canal e filtros da equipe — 04/12/2026

A visão geral separa os indicadores atuais e históricos de Voz e WhatsApp/Chat. O canal vem do campo normalizado da API; não é inferido pelo nome do endpoint ou da campanha. Outros canais e endpoints sem canal identificado continuam em uma seção expansível. Assim, endpoints disponíveis sem canal não são atribuídos artificialmente a Voz ou WhatsApp. A abertura dessa seção e os filtros locais da tabela são preservados nas atualizações automáticas.

O card Sem usuário foi retirado da visão geral, preservando os registros históricos e os diagnósticos de cobertura. Os títulos Na coleta e Equipe na coleta passam a Em atendimento e Equipe em atendimento, respectivamente. As fontes e o significado de cada contador não mudam.

A tabela da equipe possui filtros combináveis de agente, fila/campanha e situação/motivo da pausa, além dos filtros superiores e botões de estado existentes. Limpar tabela restaura somente esses filtros locais e os botões de estado; Limpar filtros restaura também os filtros superiores. Uma seleção que deixa de ter registros fica explicitamente vazia até ser alterada. O CSV do monitor respeita os filtros locais nos endpoints e preserva o conjunto de filas selecionado pelos filtros superiores.

Para endpoints indisponíveis, a descrição atual da pausa passa a ocupar o próprio selo de situação, inclusive nas equipes abertas nas filas; quando ausente, aparece Pausa sem motivo informado. A descrição vem da mesma fonte atual já validada, sem reconstrução a partir do histórico. Caso a própria API informe Indisponível como descrição, esse texto é preservado. Os subtítulos de campanha nos cartões de fila ganham maior peso e contraste nos temas claro e escuro.

Validação: verificações existentes de filtros, atualização de snapshots, CSV e alertas passaram; foram exercitados os callbacks dos três novos filtros, combinações, seleção vazia e limpeza. Conferência em navegador local autenticado nas resoluções 1280×720 e 1920×1080, nos temas claro e escuro, confirmou motivos de pausa, filtros combinados e preservação na atualização. Não exige nova migração nem reimportação das credenciais.

## Cabeçalho único, ordenação e disponíveis — 04/12/2026

Com os dados carregados, o cabeçalho da janela externa dá lugar ao próprio cabeçalho HOYA. Tela cheia e Fechar monitor ficam nele, com mensagens aceitas somente do iframe atual. O cabeçalho externo continua disponível enquanto a integração carrega ou não tem dados. Os cartões foram reduzidos e os seletores separados de agente/fila/situação, o rodapé explicativo e a seção expansível de outros canais foram retirados da tela, conforme solicitado. A coleta e os registros de todos os canais continuam preservados nas tabelas, filtros globais e exportações.

Cada título da tabela da equipe permite ordenar a coluna em ambos os sentidos. Mudar a ordenação retorna o quadro ao início da lista, para mostrar imediatamente os primeiros agentes da nova ordem. Tempos e registros começam do maior para o menor; valores ausentes ficam ao final em ambos os sentidos. Fim da jornada começa pelos agentes conectados cujo horário de encerramento está mais próximo, seguidos das jornadas excedidas, referências ausentes e desconectados. No próprio título, o filtro Próximos 15 minutos seleciona jornadas com zero a 900 segundos restantes; Jornada excedida seleciona as que já passaram de seis horas. Esses dois filtros exigem conexão e referência válida do dia. A seleção e a ordenação persistem nas atualizações automáticas. O estado OnHold recebido da API é considerado conectado.

Conferência somente de leitura em Agent e User: 161 endpoints e 193 usuários, com cobertura completa. Foram encontrados 31 endpoints WaitingForCall pertencentes a 30 userName distintos. Todos esses 31 endpoints estavam com mediaType=NotSpecific; endpointsStatus de Agent e User também informou NotSpecific. O campo mediaType do catálogo é a mídia da sessão, não a capacidade fixa do endpoint. Portanto, não é possível atribuir os disponíveis com segurança a Voz ou WhatsApp nesse retorno.

O indicador consolidado Agentes disponíveis, no cabeçalho da equipe, conta userName distintos com ao menos um endpoint WaitingForCall. Os dois zeros por canal foram retirados. Clicar no indicador filtra os endpoints disponíveis na tabela. Se um filtro de canal ou fila exigir uma associação que a API não informou, o indicador exibe — com a explicação no título, em vez de afirmar zero. Os demais indicadores continuam separados por Voz e WhatsApp/Chat. Não se deduz canal pelo sufixo do endpoint, nem se somam contadores de filas que podem repetir a mesma pessoa.

A entrega não muda a regra de seis horas nem a tolerância de 5h45, não requer migração e não altera os cálculos de TMA/TME em estudo.

Validação local desta revisão: sete testes Vue, verificações de sintaxe, lint dos arquivos Vue e verificação dos fontes alterados aprovados. O harness existente de atualização, filtros/CSV e alertas passou. A conferência específica exercitou os sete cabeçalhos, ordenação numérica crescente/decrescente, ausência ao final, prioridades da jornada, seleções de 15 minutos/excedidas e contagem de agentes distintos. Navegador autenticado confirmou o cabeçalho único, filtro de disponíveis, ordenação e fechar; os assets de produção foram compilados.

## Todos os atendentes e jornada só em voz — 07/12/2026

A aba Atendente oferece Todos os atendentes como primeira opção e seleção inicial. Os cartões, comparativos, detalhamento diário e CSV consolidam os registros carregados após os filtros superiores. A média continua calculada por registro; não se faz média de médias individuais. A escolha de uma pessoa mantém a visão individual anterior. Na tabela de pausas, a seleção de todos identifica o atendente de cada linha; o total soma intervalos por pessoa e pode incluir sobreposições entre pessoas. O escopo de pausas por pessoa continua independente dos filtros de campanha/fila/canal.

Fim da jornada, a cor de proximidade/excedente, a ordenação e os filtros de jornada são aplicados somente aos endpoints de voz. WhatsApp/Chat e demais canais continuam nas tabelas e nos totais, com traço neutro na coluna e sem jornada no CSV. Próximos 15 minutos e Jornada excedida incluem somente os endpoints de voz conectados com referência válida.

A identificação de voz usa o canal Voz/Voice informado. Quando a API devolve mídia não específica, a regra de jornada reconhece o identificador de endpoint terminado exatamente em .Voice, conforme a convenção dos endpoints HOYA apresentada pelo usuário. Essa regra fica restrita à jornada e não reclassifica os indicadores de canal ou a contagem de disponíveis. Um canal explícito Chat/WhatsApp prevalece sobre o nome. Endpoints sem canal e sem essa identificação ficam sem jornada.

Na amostra local previamente validada, 21 endpoints tinham canal conhecido e não houve conflito entre o identificador .Voice e outro canal explícito; havia 35 endpoints disponíveis .Voice. Isso confirma a aplicação da convenção nessa amostra, sem prometer classificação para identificadores diferentes.

O início continua sendo o primeiro login do usuário registrado no dia, compartilhado no cache, conforme a regra existente. As seis horas e o alerta a partir de 5h45 não mudam; a alteração restringe a apresentação aos endpoints de voz. Não exige migração ou reimportação de credenciais.
