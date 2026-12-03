# Cardápios — plataforma SaaS

Aplicação Flask multiempresa para gestão de cardápios e pedidos de restaurantes.

## Arquitetura

- `app/models.py`: modelos SQLAlchemy para usuários, restaurantes, planos, catálogo, pedidos, assinaturas, pagamentos e auditoria.
- `app/auth.py`: autenticação por sessão e senha com hash Werkzeug.
- `app/admin.py`: painel global, parceiros, permissões manuais, planos, pagamentos e trilha de auditoria.
- `app/restaurant.py`: catálogo, perfil, taxas de entrega por cidade e bairro, personalização, relatórios, cupons e QR Code.
- `app/menu.py`: cardápio público e criação de pedidos. O servidor consulta novamente produtos, adicionais, descontos, localização de entrega e valores.
- `app/billing.py`: checkout recorrente Mercado Pago e webhooks autenticados por HMAC.
- `app/templates` e `app/static`: interface responsiva em HTML, CSS e JavaScript.
- SQLAlchemy usa SQLite por padrão e aceita PostgreSQL através de `DATABASE_URL`.
- [Preparação para hospedagem na Vercel](DEPLOY_VERCEL.md): configuração de PostgreSQL, variáveis de ambiente, assets e limitações do OCR.

No painel do restaurante, **Aparência do Cardápio** oferece seis temas prontos, modo claro/escuro e prévia móvel ao vivo. O Básico pode escolher temas; Profissional também edita as cores e o logotipo; Premium inclui banner, texto de destaque e estilo dos cards. As preferências ficam no `theme_json` de cada restaurante e são validadas no backend conforme o plano.

Nos planos com entrega, a seção **Taxas de Entrega** permite configurar uma taxa padrão por cidade e taxas opcionais por bairro. O orçamento e o pedido consultam essas regras no servidor; a taxa, a cidade e o bairro aplicados são copiados para o pedido e não mudam quando a configuração é editada ou excluída. A migration `c6e2a1b9d407_delivery_city_neighborhood_rates.py` só cria tabelas e adiciona colunas nullable ao pedido. Revise a revisão atual e faça backup antes de aplicá-la em qualquer banco compartilhado ou de produção.

O acesso manual do administrador (`free` ou `blocked`) tem precedência sobre pagamentos. No modo automático, um cardápio somente é liberado com assinatura autorizada **e** pagamento aprovado recebido e consultado no Mercado Pago; a aprovação deixa de valer após 35 dias sem nova renovação confirmada. No preparo de um banco novo, `seed-data` cria um restaurante fictício de demonstração e `configure-demo-restaurant` concede cortesia manual a ele; configure os dados do estabelecimento antes de uso real.

## Executar localmente

1. Crie um ambiente virtual e instale as dependências:

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. Copie `.env.example` para `.env` e configure ao menos:
   - `SECRET_KEY`: segredo aleatório longo; não use o exemplo em produção.
   - `ADMIN_EMAIL` e `ADMIN_PASSWORD`: e-mail e senha inicial (entre 8 e 256 caracteres) do administrador principal. Sem ambos, o bootstrap não cria conta.
   - `DATABASE_URL`: por padrão SQLite local; para PostgreSQL use uma URL como `postgresql+psycopg://usuario:senha@host:5432/banco`.
   - `APP_BASE_URL`: URL pública HTTPS usada em links de assinatura e QR Code.
   - `COOKIE_SECURE=true` quando servido em HTTPS. A Vercel força cookies seguros.
   - `TESSERACT_CMD`: opcional localmente quando o executável Tesseract não estiver no `PATH`.
3. Inicialize o esquema e os dados fixos e execute:

   ```powershell
   .\.venv\Scripts\python.exe -m flask --app run.py db upgrade
   .\.venv\Scripts\python.exe -m flask --app run.py seed-data
   .\.venv\Scripts\python.exe -m flask --app run.py configure-demo-restaurant
   .\.venv\Scripts\python.exe -m flask --app run.py create-admin
   .\.venv\Scripts\python.exe -m flask --app run.py run --host 127.0.0.1 --port 5000
   ```

   `configure-demo-restaurant` assegura plano Premium, cortesia e acesso ativo ao restaurante fictício de demonstração, registrando alterações na auditoria. `create-admin` é um bootstrap de uso único e falha caso já exista um administrador principal. Para uma troca de senha posterior, edite somente `ADMIN_PASSWORD` no `.env` local e execute `.\.venv\Scripts\python.exe -m flask --app run.py rotate-admin-password`; esse comando exige que `ADMIN_EMAIL` corresponda à única conta administrativa ativa e atualiza somente seu hash. O seed não cria contas administrativas. Não envie nem registre a senha em mensagens ou comandos compartilhados. O comando `init-db` também aplica a migração registrada e o seed sem recriar as tabelas. Em produção, use o histórico de migrações, um servidor WSGI atrás de HTTPS e configure segredos no gerenciador de secrets da hospedagem, nunca em código ou no repositório.

## Mercado Pago: configuração real

Esta integração usa **Preapproval / Assinaturas** (`POST /preapproval`) com recorrência mensal em BRL. Configure explicitamente o ambiente e as credenciais correspondentes:

- `MERCADOPAGO_ENVIRONMENT`: obrigatório; use `sandbox` localmente e `production` somente no ambiente de produção. Ausência ou valor inválido desativa o checkout e os webhooks; a aplicação nunca assume produção.
- Para `sandbox`, configure `MERCADOPAGO_SANDBOX_ACCESS_TOKEN` e `MERCADOPAGO_SANDBOX_WEBHOOK_SECRET` obtidos selecionando **Teste** no painel do Mercado Pago.
- Para `production`, configure `MERCADOPAGO_PRODUCTION_ACCESS_TOKEN` e `MERCADOPAGO_PRODUCTION_WEBHOOK_SECRET` obtidos selecionando **Produção**.
- A aplicação usa somente o par correspondente a `MERCADOPAGO_ENVIRONMENT`; os dois pares podem coexistir na configuração para facilitar a separação de ambientes. As variáveis legadas genéricas `MERCADOPAGO_ACCESS_TOKEN` e `MERCADOPAGO_WEBHOOK_SECRET` não são mais utilizadas. Se estiverem definidas somente no ambiente do processo, a inicialização normal não as carrega e elas são ignoradas; se forem adicionadas diretamente à configuração Flask, o resolvedor as rejeita.
- No painel do Mercado Pago, cadastre `https://SEU_DOMINIO/cobranca/webhook` para notificações de assinaturas (`subscription_preapproval`) e pagamentos (`payment`), com HTTPS e a chave de assinatura correspondente.

Os tokens de teste e produção podem ter o mesmo prefixo `APP_USR`; portanto, não é seguro inferir o ambiente pelo formato do token. A aplicação seleciona as variáveis pelo valor exato de `MERCADOPAGO_ENVIRONMENT`, mas não consegue identificar automaticamente um token de produção colocado manualmente em `MERCADOPAGO_SANDBOX_ACCESS_TOKEN`. Obtenha cada credencial no ambiente correspondente do Mercado Pago e mantenha-a somente na variável específica indicada acima. O código usa o host oficial `https://api.mercadopago.com` para ambos os ambientes; não há URL sandbox diferente configurada.

Guarde credenciais em secrets/variáveis de ambiente, nunca em código, logs ou frontend. Checkout sem configuração válida é recusado; retorno do navegador não concede acesso. O webhook confere `x-signature`, exige que o `ts` (timestamp Unix em segundos, conforme o exemplo documentado pelo Mercado Pago) esteja dentro de uma janela de cinco minutos para o passado ou futuro, consulta o recurso na API autenticada e trata eventos repetidos. Mantenha o relógio do servidor sincronizado. Para pagamentos, transições de estado são conservadoras: notificações com estados inferiores não podem regredir um pagamento já aprovado ou estornado; uma assinatura já cancelada também não é reaberta por uma notificação atrasada. O esquema atual não persiste a data de atualização do recurso do Mercado Pago, portanto essa proteção é por precedência de estados e não constitui ordenação cronológica exata entre estados de igual precedência. Pagamentos só são registrados como aprovados quando a API confirma explicitamente status, valor e moeda `BRL`. O painel financeiro mostra apenas pagamentos confirmados pelo provedor.

Após configurar, faça a validação ponta a ponta em conta de teste do Mercado Pago antes de trocar para credenciais de produção. Também configure e teste as URLs públicas, política de retenção, backups, monitoramento e processo de recuperação de conta antes de vender assinaturas.

### Proteção contra assinaturas recorrentes duplicadas

O checkout reutiliza a assinatura pendente do mesmo restaurante e plano e conserva a mesma referência/idempotency key nas tentativas. Uma assinatura pendente de outro plano ou uma assinatura autorizada/pausada bloqueia nova contratação; a assinatura anterior deve ser cancelada no Mercado Pago e sua situação confirmada antes da troca de plano.

Uma restrição única parcial no banco permite apenas uma assinatura `pending`, `authorized` ou `paused` por restaurante, inclusive sob requisições concorrentes, em SQLite e PostgreSQL. A migração `e4b7c9d2a610_unique_open_subscription.py` verifica duplicidades existentes antes de criar o índice e falha sem alterar registros caso encontre alguma. Ela deve ser aplicada explicitamente após backup e inspeção; o código não executa migrações automaticamente. Sem esse índice no banco, a garantia contra concorrência entre processos não está ativa.

Para testes sandbox, use contas de teste e credenciais obtidas no ambiente **Teste**, configure uma URL HTTPS de webhook acessível pelo Mercado Pago e mantenha banco e aplicação isolados da produção. Os testes automatizados usam mocks e não enviam requisições externas.

## Preços dos planos

Os preços comerciais oficiais ficam em `app/plan_prices.py` (centavos de BRL). O painel administrativo só permite ajustar limites; o preço exibido e o valor enviado ao Mercado Pago são lidos dessa referência do código. O endpoint administrativo rejeita requisições que tentem enviar um campo `price`.

Para uma alteração futura, um desenvolvedor autorizado deve:

1. Atualizar os valores correspondentes em `PLAN_PRICES_CENTS` em `app/plan_prices.py`, revisar os testes e implantar a versão aprovada.
2. Fazer backup do banco e conferir os valores de `plan.price_cents` e os valores contratados em `subscription.amount_cents` antes de sincronizar.
3. Executar `.\.venv\Scripts\python.exe -m flask --app run.py sync-plan-prices`. O comando atualiza somente os preços dos registros de planos e informa cada mudança; não altera assinaturas, pagamentos, restaurantes ou dados de acesso.
4. Conferir os preços armazenados dos planos e testar um novo checkout em ambiente apropriado.

A alteração passa a valer para novos checkouts. Uma assinatura já criada conserva seu `amount_cents` e a integração verifica notificações do Mercado Pago contra esse valor contratado; o comando de sincronização não atualiza nem cancela assinaturas existentes. Qualquer mudança de valor de uma assinatura ativa deve ser feita separadamente pelo processo autorizado do Mercado Pago e tratada como uma decisão comercial, nunca como efeito automático da atualização dos preços dos planos.

## Controle manual de vencimentos e acesso

No painel administrativo, a seção **Gestão manual de assinaturas** permite registrar, editar ou limpar a data de vencimento de cada restaurante. As datas geram avisos para vencimentos próximos ou ultrapassados, mas nunca bloqueiam o acesso automaticamente. Para interromper o serviço, use **Bloquear restaurante** e, para restaurá-lo, **Desbloquear restaurante**; o motivo opcional e as alterações ficam registrados no histórico administrativo existente. O bloqueio não remove produtos, pedidos ou configurações.

Para operar inicialmente com Pix confirmado fora da aplicação, o administrador principal pode abrir **Administração → Restaurantes**, manter **Estabelecimento ativo** marcado e selecionar **Liberar manualmente / cortesia** em **Acesso manual**. Salvar concede acesso ao painel e ao cardápio público sem exigir credenciais ou checkout Mercado Pago; a alteração fica na auditoria administrativa como atualização do acesso. Se o restaurante estiver bloqueado, use primeiro **Desbloquear restaurante** e depois confirme o acesso manual.

Registre também a data em **Gestão manual de assinaturas** e atualize-a após cada renovação confirmada. A data gera avisos, mas **não bloqueia o acesso automaticamente**: ao vencer, o administrador precisa usar **Bloquear restaurante** até confirmar uma renovação. O modo manual não cria cobrança nem registra comprovante, valor ou identificador da transação Pix; mantenha essa comprovação no processo financeiro externo. O painel financeiro e a receita acumulada mostram pagamentos confirmados pelo Mercado Pago, não os recebimentos Pix manuais. A nova migration adiciona `restaurant.subscription_due_date` como coluna nullable. Aplique-a com `.\.venv\Scripts\python.exe -m flask --app run.py db upgrade` após backup. Restaurantes existentes ficam sem vencimento definido até que a data seja preenchida.

## Restaurante de demonstração

O restaurante fictício inicial usa `/restaurante-demo`, recebe o plano Premium por cortesia administrativa e não exige assinatura ou pagamento. Para testar seu painel, o administrador principal deve acessar Administração e usar **Criar / redefinir acesso** com credenciais locais de teste. Substitua todos os dados de demonstração antes de usar em produção. A cortesia não desativa a precedência de bloqueio manual do administrador.

## Testes

Para instalar o runner opcional:

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
```

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Com `pytest` instalado, também execute `.\.venv\Scripts\python.exe -m pytest -q -W default` para verificar os testes e warnings. Os testes cobrem seed dos planos/cortesia, precedência administrativa, preços calculados no servidor, isolamento entre empresas, limites de plano, autenticidade de assinatura e processamento de webhooks. Os cenários de pagamento aprovado usam respostas mockadas; não fazem chamadas externas nem criam cobranças reais.

## Importar cardápio por foto ou HTML

No painel do restaurante, em **Produtos**, selecione **Importar cardápio**. O mesmo fluxo aceita até cinco arquivos JPG, JPEG, PNG, WebP, HTML ou HTM (até 2 MB cada; limite total de 10 MB). PDF não é aceito. Fotos são processadas localmente com OCR; arquivos HTML são lidos como texto e o importador procura uma declaração literal `const DATA` com categorias e itens. O parser JSON5 não executa scripts. Os nomes, preços e categorias sugeridos aparecem para revisão; categorias que ainda não existem são criadas somente após a confirmação. O sistema ignora produtos repetidos na prévia e produtos já cadastrados na mesma categoria.

O catálogo atual não tem um grupo de variações com preço próprio. Assim, tamanhos/opções extraídos do HTML são apresentados na revisão e salvos como produtos separados com o rótulo da variação no nome (por exemplo, `Suco (300ml)`). Adicionais existentes continuam sendo extras opcionais e não são usados para simular tamanhos. Corrija os valores, categorias e variações, ou remova linhas, antes de confirmar. Para testar o formato Ponto do Sabor, envie o arquivo `PONTODOSABOR.HTML` pela opção **Importar por HTML** e confira a contagem e os itens na prévia.

Nomes de produtos aceitam até 255 caracteres. Itens com nome vazio ou acima desse limite, preço inválido/ausente ou outros dados incompletos permanecem na revisão, com o campo destacado para correção ou remoção. A migração `b62f9a4c7e31_expand_product_name_limit.py` amplia a coluna sem regravar os nomes existentes; aplique-a com `flask db upgrade` antes de usar a nova versão. O downgrade se recusa a reduzir a coluna caso já existam nomes acima de 120 caracteres, para não perder dados.

Além das dependências Python instaladas com `pip install -r requirements.txt`, o Tesseract OCR e os dados de idioma português (`por`) precisam estar instalados no servidor:

- **Windows:** instale o Tesseract OCR (por exemplo, o instalador mantido pela UB Mannheim) e selecione o idioma Portuguese durante a instalação. Se o executável não estiver no `PATH`, no PowerShell defina `$env:TESSERACT_CMD = 'C:\Program Files\Tesseract-OCR\tesseract.exe'` para a sessão atual; use `setx TESSERACT_CMD "C:\Program Files\Tesseract-OCR\tesseract.exe"` para persistir e reinicie o terminal/aplicação.
- **Debian/Ubuntu Linux:** execute `sudo apt update` e `sudo apt install tesseract-ocr tesseract-ocr-por`. Em outras distribuições, instale os pacotes Tesseract e dados de idioma português equivalentes. Se necessário, defina `TESSERACT_CMD=/usr/bin/tesseract` no ambiente do processo.

O OCR é executado localmente por `pytesseract`; nenhuma imagem é enviada a serviços externos. Arquivos de imagem temporários usam nomes aleatórios e são apagados ao terminar o processamento. A Vercel não garante Tesseract ou os dados `por`, então o app recusa explicitamente OCR por foto naquele runtime em vez de presumir que os binários existam; a importação por HTML permanece disponível. Fotos desfocadas, inclinadas, com baixo contraste, fontes decorativas ou preços em formatos incomuns podem ser lidos incorretamente ou não reconhecidos. O HTML só é compatível se contiver `DATA` como literal JSON5 e as propriedades `name`, `items`, `d` e `p` (o campo `c` é opcional); estruturas que dependam de executar código, referências ou outros formatos não são interpretadas. A identificação automática de categoria por foto só ocorre quando a linha coincide com uma categoria já cadastrada. Revise os resultados: o sistema não interpreta ingredientes nem inventa descrições, nomes ou preços.
