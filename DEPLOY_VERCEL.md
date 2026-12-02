# Preparar o CARDAPIOS_AUTOMATIZADOS para a Vercel

Este repositório contém a configuração para implantação Flask na Vercel. O estado de um deployment específico deve ser confirmado no projeto da Vercel; não pode ser inferido apenas pelo conteúdo do repositório. O banco SQLite continua sendo o padrão de desenvolvimento local; a Vercel exige PostgreSQL e não executa migrações automaticamente.

## Estrutura e runtime

- Conecte o repositório GitHub à Vercel e selecione a raiz do repositório como **Root Directory**.
- A Vercel reconhece Flask por um objeto `app` em `index.py`; esse arquivo chama `create_app()`. `run.py` permanece como entrada local.
- `.python-version` fixa Python 3.12, suportado pelo runtime atual.
- Não é necessário `vercel.json` para o entrypoint atual. A configuração automática do Flask deve ser usada, sem build command customizado.
- Os arquivos em `public/static/` são servidos pela CDN da Vercel. Eles são cópias dos assets de `app/static/`; ao alterar CSS ou JavaScript, mantenha as cópias sincronizadas.
- O runtime usa o indicador de sistema `VERCEL=1` para aplicar validações de produção. Habilite **Enable access to System Environment Variables** nas configurações do projeto.
- O app mantém sessões Flask assinadas em cookie. Em produção exige HTTPS, ativa cookies `Secure`, `HttpOnly` e `SameSite=Lax`, mantém CSRF e confia em um nível dos cabeçalhos do proxy Vercel.

Consulte a documentação oficial: [Flask na Vercel](https://vercel.com/docs/frameworks/backend/flask), [runtime Python](https://vercel.com/docs/functions/runtimes/python), [versões de Python](https://vercel.com/docs/functions/runtimes/python/python-version) e [limitações das Functions](https://vercel.com/docs/functions/limitations).

## Variáveis de ambiente

Cadastre variáveis separadamente para **Preview** e **Production** na Vercel. Não use valores de produção em previews.

Obrigatórias:

| Variável | Configuração |
| --- | --- |
| `SECRET_KEY` | Segredo aleatório forte com pelo menos 32 caracteres. Gere um valor novo e privado; nunca use o exemplo local. |
| `DATABASE_URL` | URL PostgreSQL do provedor, usando uma conexão compatível com psycopg 3. As formas `postgres://...` e `postgresql://...` são normalizadas; `postgresql+psycopg://...` também é aceita. |
| `APP_BASE_URL` | URL HTTPS canônica do domínio que servirá o sistema, sem barra final. |

`COOKIE_SECURE=true` também pode ser definido, embora o app force cookies seguros quando `VERCEL=1`. Ative as variáveis de sistema da Vercel para que o app não use SQLite nem tente criar `instance/` no runtime.

Para criar o primeiro administrador em um banco novo, configure temporariamente `ADMIN_EMAIL` e `ADMIN_PASSWORD` como secrets de Production; a senha deve ter entre 8 e 256 caracteres. Essas variáveis são usadas pelo comando único `create-admin`, não criam nem alteram usuários durante o startup. Remova `ADMIN_PASSWORD` dos secrets após o bootstrap. Não execute esse comando se o banco já tiver administrador.

O app já carrega as credenciais Mercado Pago específicas por ambiente. Para o lançamento inicial com liberação manual após confirmação do Pix fora do sistema, **não é necessário configurar credenciais Mercado Pago**: checkout sem configuração válida é recusado com mensagem controlada e o webhook sem configuração retorna `503`; nenhuma dessas condições impede login, criação de cardápios ou administração. Não habilite pagamentos automáticos como parte desta preparação. Caso o administrador decida habilitá-los posteriormente, cadastre apenas as credenciais correspondentes ao ambiente e configure o webhook HTTPS em `/cobranca/webhook`; mantenha a gestão manual disponível.

Não cadastre senhas ou tokens em código, neste documento, no GitHub ou em arquivos rastreados. O `.gitignore` exclui `.env`, `instance/`, `.venv/` e `.vercel/`.

## PostgreSQL e migrações

1. Crie/configure PostgreSQL em um provedor à sua escolha. Não há provedor, conta ou credencial incluídos nesta alteração.
2. Cadastre `DATABASE_URL` como variável privada na Vercel. Prefira a URL de pooler recomendada pelo provedor para tráfego da aplicação serverless. O engine mantém no máximo uma conexão por instância e verifica conexões reutilizadas; a quantidade total de instâncias continua dependendo do provedor e do tráfego.
3. Faça backup e confirme o banco de destino antes de executar qualquer migração.
4. Com a Vercel CLI autenticada e o projeto já vinculado localmente, rode a migração de forma explícita:

   ```powershell
   vercel env run --environment production -- .\.venv\Scripts\python.exe -m flask --app run.py db upgrade
   ```

   Esse comando obtém as variáveis sem gravá-las em um arquivo local e **altera o schema do PostgreSQL de produção**. Só o execute após conferir a conexão, obter backup e decidir aplicar as migrations pendentes. Se o provedor exigir uma URL direta para DDL, use a URL direta por um mecanismo local seguro em vez da URL de pooler.

5. Confira o resultado no banco e teste a aplicação. As migrations existentes são preservadas. A aplicação não cria tabelas nem executa `db upgrade` no startup. Não use `init-db`, `db create` ou `db stamp` como substituto da revisão das migrations.

Em um banco de Production novo e vazio, depois de aplicar e conferir as migrations, crie os dados-base e a conta administrativa uma única vez:

```powershell
vercel env run --environment production -- .\.venv\Scripts\python.exe -m flask --app run.py seed-data
vercel env run --environment production -- .\.venv\Scripts\python.exe -m flask --app run.py configure-demo-restaurant
vercel env run --environment production -- .\.venv\Scripts\python.exe -m flask --app run.py create-admin
```

`seed-data` inclui os planos iniciais e o restaurante de demonstração; `configure-demo-restaurant` concede acesso de cortesia a esse restaurante. Não apaga dados, mas só execute após confirmar que essa inicialização é desejada. `create-admin` falha se já houver administrador. Para um banco existente, inspecione seu conteúdo primeiro e execute somente os comandos necessários; não copie o SQLite local para Production.

Para SQLite local, continue usando `.env` e os comandos já descritos no README. Não copie `instance/cardapios.db` para a Vercel: o filesystem do runtime não é um banco persistente.

## Backup e migração lógica de dados existentes

Uma migration Alembic atualiza o schema; ela não transfere os registros do SQLite local para o PostgreSQL. Antes de importar dados existentes:

1. Faça um backup consistente do SQLite usando o mecanismo de backup da própria SQLite (não copie o arquivo enquanto a aplicação pode estar escrevendo) e confirme `PRAGMA integrity_check`.
2. Crie um snapshot/backup restaurável do branch Neon de destino antes de qualquer escrita. Registre o branch e o identificador do snapshot; mantenha o backup fora do Git e de diretórios públicos.
3. Compare a revisão Alembic, tabelas, colunas, índices, chaves estrangeiras, contagens e identificadores dos dois bancos. Verifique também e-mails e slugs únicos antes de importar.
4. Transfira registros logicamente, em ordem compatível com as chaves estrangeiras, preservando IDs, hashes de senha e histórico. A operação deve ser transacional e idempotente; sincronize as sequências PostgreSQL após inserir IDs explícitos.
5. Se houver conflito de chave, e-mail, slug ou relacionamento, interrompa a importação antes de escrever e resolva o mapeamento com aprovação explícita. Não sobrescreva registros de destino nem descarte histórico para contornar o conflito.
6. Compare contagens e integridade referencial após a transferência e mantenha os backups até validar login, dados e rotas públicas. Não inclua arquivos de banco ou backups no repositório.

Não execute `seed-data` como forma de importar dados: além dos planos iniciais, ele cria um restaurante de demonstração. Em um banco existente, inspecione primeiro os registros e execute somente operações necessárias e aprovadas. Nunca copie o arquivo SQLite por cima do PostgreSQL.

## Liberação manual após Pix

O fluxo inicial é administrativo, sem checkout nem confirmação automática do Pix. O cadastro de cada restaurante e de sua conta é criado pelo superadministrador no painel; não há auto-cadastro público:

1. Confirme o recebimento no canal financeiro externo.
2. Em **Administração → Restaurantes**, confira o restaurante e mantenha **Estabelecimento ativo** marcado.
3. Em **Acesso manual**, escolha **Liberar manualmente / cortesia** e salve. Isso concede acesso ao painel e ao cardápio público e registra a alteração na auditoria.
4. Em **Gestão manual de assinaturas**, registre o vencimento acordado e atualize a data após cada renovação confirmada.
5. A data de vencimento é apenas informativa: ela não suspende o acesso. Ao vencer sem renovação, o administrador deve bloquear manualmente o restaurante. Para reativar um restaurante bloqueado, use **Desbloquear restaurante** e confira novamente a opção de acesso manual.

O registro de acesso não cria um pagamento no banco nem guarda comprovante, valor ou identificador Pix. O painel financeiro e a receita acumulada consideram pagamentos confirmados pelo Mercado Pago; mantenha comprovantes e conciliação de Pix fora da aplicação. Se for necessário um histórico financeiro auditável dentro do SaaS, essa funcionalidade ainda precisa ser implementada.

## Arquivos e uploads

Atualmente nenhum upload é armazenado permanentemente:

- imagens para OCR são gravadas temporariamente e removidas ao final do processamento;
- o QR Code é gerado em memória;
- imagens de produtos/logotipos são referenciadas por URL, não enviadas para o servidor.

Assim, esta versão não precisa de Supabase Storage, S3, Cloudinary ou outro serviço de arquivos. O diretório temporário do sistema é efêmero; não guarde nele dados que precisem persistir. Se futuramente forem aceitos uploads permanentes, integre armazenamento externo antes de habilitar o fluxo.

## Importação e OCR

O importador aceita imagens JPG/JPEG, PNG e WebP, além de HTML/HTM; **PDF não é suportado**. O limite local atual continua sendo até cinco arquivos, 2 MiB por arquivo e 10 MiB totais. Na Vercel, o limite total do endpoint é reduzido a 4 MiB para ficar abaixo do limite HTTP padrão de 4,5 MiB, que inclui os cabeçalhos multipartes. A tela informa o limite correspondente ao ambiente.

O processamento de HTML continua local e não executa JavaScript. A dependência Python `pytesseract` **não instala o executável Tesseract nem os dados de idioma português**. Como o runtime Python da Vercel não garante esses binários, o app recusa explicitamente OCR por foto nesse ambiente, a menos que um adaptador OCR seja configurado e validado no código. Não há adaptador ou provedor externo configurado; use importação HTML na Vercel. O OCR local continua funcionando quando Tesseract e `por.traineddata` estão instalados.

Para desenvolvimento local:

- **Windows:** instale Tesseract e os dados de idioma português. Se o executável não estiver no `PATH`, configure `TESSERACT_CMD` com o caminho local para `tesseract.exe` no `.env`.
- **Debian/Ubuntu:** instale, por exemplo, com `sudo apt-get install tesseract-ocr tesseract-ocr-por`.
- Teste com `tesseract --list-langs` e confirme que `por` está listado.

`MENU_OCR_READER` é um ponto de extensão Python para um adaptador futuro; nenhum provedor externo foi adicionado ou configurado. Não é uma variável de ambiente e não ativa OCR remoto por si só. Qualquer integração futura deve ser aprovada, ter credenciais gerenciadas fora do código e respeitar os limites de upload e privacidade.

## Domínio e validação pós-implantação

1. Configure o domínio em **Project Settings → Domains** na Vercel e conclua os registros DNS indicados.
2. Defina `APP_BASE_URL` para o domínio HTTPS canônico e faça um novo deploy para carregar essa configuração.
3. Teste login/logout, CSRF, painel administrativo, isolamento entre restaurantes, cardápio público, bloqueio administrativo, criação de pedido, importação HTML e webhooks com credenciais de teste apropriadas.
4. Faça primeiro a validação em Preview. Só promova a versão para Production após confirmar banco, domínio, migrações e fluxos críticos.
5. Configure backup, monitoramento e um processo de restauração para o PostgreSQL no provedor.

## Comandos de publicação

Depois de vincular a raiz do projeto com `vercel link` e configurar as variáveis, faça primeiro uma implantação de Preview:

```powershell
vercel deploy
```

Após validar o Preview e decidir promover a versão:

```powershell
vercel deploy --prod
```

Esses comandos não foram executados nesta preparação. A migração PostgreSQL deve ser revisada, ter backup confirmado e ser aplicada conforme a seção anterior; o deploy não inicializa nem migra o banco automaticamente.

## Limitações e passos que ainda exigem intervenção

- Criar/vincular o projeto na Vercel e conectar o repositório GitHub.
- Criar PostgreSQL, configurar secrets, obter backup e aplicar migrations após revisão.
- Configurar domínio e DNS.
- Confirmar um modo compatível de executar Tesseract e dados `por` no runtime Vercel; até isso ocorrer, OCR local continua disponível para desenvolvimento, mas OCR hospedado não é garantido.
- O limite documentado das Functions é 4,5 MiB por corpo. A opção beta de 20 MiB exige Fluid Compute, memória Performance de 4 GB (planos Pro/Enterprise), `VERCEL_SUPPORT_LARGE_REQUEST_BODY=1` no ambiente escolhido e novo deploy; mesmo habilitada, o limite próprio do app precisaria ser revisto. Consulte [limites de request body da Vercel](https://vercel.com/docs/functions/limitations#request-body-size).
- Atualizações em `app/static/` precisam ser copiadas para `public/static/`.

Nenhum serviço foi contratado, nenhuma migration foi executada em banco externo e nenhum commit, push ou deploy foi feito durante esta preparação.
