# merge-clo.py

Atualiza a source AOSPA para as tags da CodeLinaro (CLO):

1. atualiza os hashes do `system.xml` (tag QSSI) e do `vendor.xml`/`wlan.xml` (tag de vendor),
   só dos projetos clonados da CLO;
2. faz merge da tag nos forks da org (`aospa.xml` / `forks.xml`) que precisam;
3. commita o manifest e, no fim, pergunta se deve fazer push;
4. gera um resumo em `merge-repos.txt` na raiz da source.

## Requisitos

Só Python 3 e `git` (nenhuma biblioteca extra).

- Rodar a partir de uma source sincronizada com `repo` (o script acha a raiz sozinho,
  pelo caminho `vendor/aospa/build/tools/merge-clo.py`).
- Acesso a `git.codelinaro.org` e a `source.android.com`.
- A pasta `manifest/` na raiz da source (no AOSPA-stuffs ela já vem pelo `forks.xml`,
  remote `stuffs`) com push configurado (SSH ou credential helper). É dela que sai o
  push do manifest; ela fica em detached HEAD, e o script descobre remote e branch pelo
  manifest. Sem essa pasta, o script usa só `.repo/manifests`.
- **Faça push dos seus forks antes de rodar**: o script roda `repo sync --force-sync`
  nos forks escolhidos antes do merge.

## Uso

```bash
cd ~/AOSPA

# 1) Ver o que será feito, sem mudar nada
python3 vendor/aospa/build/tools/merge-clo.py LA.QSSI.15.0.r1-17200-qssi.0 --dry-run

# 2) Rodar de verdade
python3 vendor/aospa/build/tools/merge-clo.py LA.QSSI.15.0.r1-17200-qssi.0

# Usar a build mais nova da mesma linha (ex.: 17200 -> 17300)
python3 vendor/aospa/build/tools/merge-clo.py LA.QSSI.15.0.r1-17200-qssi.0 --latest

# Só vendor.xml e wlan.xml, na tag de vendor mais nova da linha
python3 vendor/aospa/build/tools/merge-clo.py LA.VENDOR.15.4.0.r1 --manifest-only
```

Depois: veja [Depois do merge](#depois-do-merge).

## O que acontece, passo a passo

1. **Tag mais nova:** avisa se existe build mais recente da mesma linha
   (`--latest` usa ela).
2. **SPL:** lê o `RELEASE_PLATFORM_SECURITY_PATCH` da tag (em `build/release` da CLO)
   e o do seu `build/release`.
3. **Boletins:** baixa os boletins de segurança do Android entre os dois SPLs e
   considera só as falhas da sua versão do Android (tirada da tag: `LA.QSSI.15.0` → 15).
   Desde 2026 os boletins ficam em `bulletin/<ano>/` e o AOSP só recebe código no
   2º e 4º trimestres: CVEs ainda sem link de repo aparecem como
   `CVEs without AOSP link` no resumo e são cobertos pelo critério `CLO update`.
4. **Escolha dos forks** (forks = projetos com `<remove-project>` no `aospa.xml`/`forks.xml`):
   - forks citados no boletim → `N CVE`;
   - forks que a CLO mudou nessa tag (a tag ainda não está no histórico do checkout)
     → `CLO update`. É o mesmo que a AOSPA faz ao mergear todos os forks: só nesses
     o merge traz algo;
   - `build/release` → `SPL`;
   - forks que já contêm a tag ficam de fora.
5. **system.xml:** troca `revision`/`upstream` dos projetos da CLO que mudaram.
   Forks não são tocados. Valida com `repo manifest`; se falhar, desfaz a atualização.
   Em seguida faz o mesmo com `vendor.xml` e `wlan.xml` (veja
   [vendor.xml e wlan.xml](#vendorxml-e-wlanxml)).
6. **Commit do manifest** em `manifest/` e, se necessário, em `.repo/manifests`, um para o
   system e outro para o vendor:
   ```
   system: Update to LA.QSSI.15.0.r1-17200-qssi.0

   Security patch level: 2025-09-05
   Bulletins: 2025-08, 2025-09
   ```
   ```
   vendor: Update to LA.VENDOR.15.4.0.r1-22500-pakala.QSSI16.0

   WLAN: AU_TECHPACK_WLAN.LA.1.0.R1.00.00.00.000.103
   ```
7. **Merge** da tag nos forks escolhidos.
8. **Resumo** na tela e em `merge-repos.txt`.
9. **Push do manifest:** só se nenhum merge falhou, com confirmação:
   `Push manifest to origin vauxite? [y/N]`. Push normal, nunca force.

## vendor.xml e wlan.xml

Com uma tag QSSI, o script também procura a tag mais nova da linha de vendor
`LA.VENDOR.15.4.0.r1` (constante `VENDOR_LINE` no início do script) e atualiza os hashes:

- `vendor.xml`: do manifest da própria tag de vendor;
- `wlan.xml`: da tag de WLAN que a de vendor indica (`AU_TECHPACK_WLAN...`). Só entra no
  commit se algum hash mudou.

Projetos com `<remove-project>` no `aospa.xml`, `forks.xml` ou `obsolete.xml` não são
clonados da CLO e ficam com o hash como está. Os forks de vendor não recebem merge junto com
a tag QSSI.

O final da tag (`.0` ou `.QSSI16.0`) não importa na escolha: para a mesma build, os dois
trazem os mesmos hashes. Vale o maior número de build.

```bash
TAG=LA.QSSI.15.0.r1-20200-qssi.0
python3 vendor/aospa/build/tools/merge-clo.py $TAG --no-vendor      # só system.xml
python3 vendor/aospa/build/tools/merge-clo.py $TAG --vendor-tag LA.VENDOR.15.4.0.r1-21400-pakala.0
python3 vendor/aospa/build/tools/merge-clo.py LA.VENDOR.15.4.0.r1 --manifest-only --dry-run
```

Ao mudar de versão do Android, troque `VENDOR_LINE`; o script avisa se a tag de vendor foi
lançada para outra linha QSSI.

## Pular várias tags de uma vez

Dá para ir direto para a tag mais recente (ex.: de 17200 para uma de 2026): dentro da
mesma linha (`LA.QSSI.15.0.r1-*-qssi.0`) cada tag descende da anterior, então o merge
da mais nova já traz as mudanças das intermediárias, e o script lê todos os boletins
entre o seu SPL e o da tag.

O script confere isso em cada fork: a última tag QSSI mergeada nele precisa ser
ancestral da tag nova. Se não for (CLO reescreveu o histórico ou trocou de linha),
o fork aparece como `CHECK` com `... is NOT an ancestor of ...` e não é mergeado.
Ao trocar de linha (ex.: QSSI.15 → QSSI.16), aparece um aviso no início.

## Resumo (`merge-repos.txt`)

```
# merge-clo.py — 2026-12-11 00:30

========== Selected repos (LA.QSSI.15.0.r1-17200-qssi.0, SPL 2025-09-05) ==========
Bulletins: 2025-08, 2025-09

CLO (Linaro) — fixed by the system.xml hash update (3):
  packages/apps/Contacts                          1 CVE  hash updated

vendor.xml — LA.VENDOR.15.4.0.r1-22500-pakala.QSSI16.0 (2):
  vendor/nxp/opensource/keymaster                        hash updated
  vendor/qcom/opensource/tools                           hash updated

wlan.xml — AU_TECHPACK_WLAN.LA.1.0.R1.00.00.00.000.103 (1):
  device/qcom/wlan                                       hash updated

Org forks (aospa.xml / forks.xml) — merged with LA.QSSI.15.0.r1-17200-qssi.0 (11):
  frameworks/base        4 CVE + CLO update   merged  android_frameworks_base-new (stuffs, forks.xml)
  system/sepolicy        CLO update           merged  android_system_sepolicy (aospa-kona, forks.xml)
  build/release          SPL                  merged  android_build_release (stuffs, forks.xml)

Not selected: 26 fork(s) that already contain the tag
```

Estados: `merged`, `failed` (resolver à mão), `up to date`, `not merged` (dry-run),
`CHECK` (checkout ausente ou falha ao buscar a tag; confira).

O arquivo é sobrescrito a cada execução e não é commitado. Com `--dry-run` não é gravado.

## Opções

| Opção | Efeito |
|---|---|
| `--dry-run` | Mostra seleção e mudanças sem gravar nada |
| `--latest` | Usa a build mais nova da linha da tag |
| `--manifest-only` | Só atualiza/commita o manifest e pergunta o push; sem merges |
| `--no-manifest` | Não mexe no manifest; só merges |
| `--no-vendor` | Com tag QSSI: não mexe no `vendor.xml`/`wlan.xml` |
| `--vendor-tag TAG` | Com tag QSSI: usa essa tag de vendor, ou a mais nova da linha indicada |
| `--push-forks` | Só envia os forks do `merge-repos.txt` (ou os de `--repos`), um por vez, com um login só; não faz merge |
| `--no-push` | Não pergunta sobre o push do manifest no final |
| `--bulletin-only` | Só forks do boletim (ignora `CLO update`) |
| `--all-forks` | Merge em todos os forks, sem filtro |
| `--repos A B ...` | Merge só nesses caminhos, sem filtro |
| `--sync-projects` | Também adiciona/remove projetos para os manifests ficarem iguais aos da CLO |
| `--verbose` | Lista os forks que tiveram o hash preservado |
| `-j N` | Verificações em paralelo (padrão 8) |
| `--manifest-dir DIR` | Pasta do manifest na raiz (padrão `manifest`) |
| `--manifest-branch B` | Branch do push (padrão: a que o manifest rastreia) |
| `--manifest-url URL` | Outro repo de manifest da CLO para a tag informada |
| `--bulletin-url URL` | Outro endereço de boletim (`{month}` = `YYYY-MM`, `{year}` = `YYYY`) |

Tag de vendor (`LA.VENDOR...`): atualiza só `vendor.xml` e `wlan.xml` e, sem `--manifest-only`,
faz merge dela nos forks do `aospa.xml`.

## Situações comuns

| Mensagem | O que fazer |
|---|---|
| `These repos failed to merge` | Resolver os conflitos e commitar em cada repo; depois `--manifest-only` para receber a pergunta do push |
| `Manifest push skipped` | Algum merge falhou; idem acima |
| `origin/vauxite has commits that manifest doesn't` | `git -C manifest pull --rebase` (ou `repo sync` para `.repo/manifests`) e rodar `--manifest-only` |
| `has local changes that are not this update` | Commitar ou descartar a edição manual no arquivo citado |
| `linkfile/copyfile changed in CLO` | O hash foi atualizado, mas a CLO mudou os `<linkfile>` do projeto; copiar à mão do manifest da tag |
| `was released for ..., not for ...` | A tag de vendor é de outra versão do QSSI; usar `--vendor-tag` ou `--no-vendor` |
| `Vendor tag not found` | Linha errada em `VENDOR_LINE`/`--vendor-tag` ou CLO fora do ar; nada foi alterado |
| `repo rejected the new manifest` | Normalmente `remove-project` apontando para projeto removido; ajustar `aospa.xml`/`forks.xml` |
| `merge not finished` (no `--push-forks`) | Resolver os conflitos e commitar nesse repo, depois rodar `--push-forks` de novo |
| `login refused` | Usuário ou token errado; nada mais é enviado com esse login. Rodar de novo |
| `has commits this checkout doesn't` | O branch no GitHub andou; rodar o `git pull --no-rebase` que a mensagem mostra e repetir |
| `Security bulletin check failed` | Sem acesso ao boletim ou à CLO; nada foi alterado. Tentar de novo ou usar `--all-forks` |
| `CHECK` no resumo | Fork sem checkout (`repo sync` nele) ou falha de rede |
| `manifest has no remote to push to` / `push branch unknown` | Passar `--manifest-branch vauxite` ou fazer o push à mão (passo 5 acima) |
| `In the bulletin but not in system.xml` | Repo com outro nome/caminho no Android 15 ou inexistente na source; conferir à mão |

## Depois do merge

Ordem para terminar (por exemplo com `TAG=LA.QSSI.15.0.r1-20100-qssi.0`):

1. **Resolver os forks que falharam** (`failed` no resumo). Em cada um:
   ```bash
   cd frameworks/base
   git status                     # arquivos em conflito
   # resolver, depois:
   git add -A && git commit --no-edit
   ```
   Em `build/release`, o conflito costuma ser o SPL; fique com o da Qualcomm:
   ```bash
   git checkout --theirs flag_values/*/RELEASE_PLATFORM_SECURITY_PATCH.textproto
   ```
2. **Conferir** que todos os forks têm a tag:
   ```bash
   python3 vendor/aospa/build/tools/merge-clo.py $TAG --dry-run
   ```
   Esperado: nenhum fork na lista e `Not selected: N fork(s) that already contain the tag`.
3. **Compilar e testar.**
4. **Push dos forks** mergeados, cada um para o remote/branch do manifest (sem force):
   ```bash
   python3 vendor/aospa/build/tools/merge-clo.py --push-forks --dry-run   # só lista
   python3 vendor/aospa/build/tools/merge-clo.py --push-forks
   ```
   Lê os forks `merged` e `failed` do `merge-repos.txt`, pede o login uma única vez e
   envia um repo por vez, com barra de progresso e tempo decorrido:
   ```
   [1/9] build/make -> stuffs vauxite
     ████████████████████████ 100%  00:12  pushed  9348a07..30979af

   [2/9] frameworks/base -> stuffs vauxite
     █████████████░░░░░░░░░░░  58%  01:04  Writing objects  21.94 MiB | 4.90 MiB/s
   ```
   No GitHub, a senha é um token com permissão de escrita nos repos. O login fica só na
   memória durante a execução: não é gravado nem aparece na linha de comando.
   Para enviar só alguns repos: `--push-forks --repos frameworks/base art`.
5. **Push do manifest** (mostra os commits pendentes e pergunta):
   ```bash
   python3 vendor/aospa/build/tools/merge-clo.py $TAG --manifest-only
   ```
   À mão, se preferir: `git -C manifest push stuffs HEAD:refs/heads/vauxite`.
6. **Sincronizar:**
   ```bash
   repo sync
   ```

> **Cuidado:** até os passos 4 e 5 terminarem, rode o script só com `--dry-run` ou
> `--manifest-only`, e não rode `repo sync`. Uma execução normal faz
> `repo sync --force-sync` nos forks escolhidos, e o `repo sync` deixa cada projeto
> (inclusive `manifest/`) na revisão do manifest: merges e commits ainda não enviados
> ao GitHub saem do checkout (ficam só no reflog).

Para refazer um único fork sem mexer no manifest:
```bash
python3 vendor/aospa/build/tools/merge-clo.py $TAG --repos frameworks/base --no-manifest
```
