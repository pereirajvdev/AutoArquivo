# AutoArquivo

Painel desktop para executar e acompanhar automações de RH. A interface é feita em Python com PySide6 e reúne os módulos **Ficha**, **Faltas**, **Licenças** e **Férias**.

## Requisitos

- Windows e Python 3.10 ou superior.
- Os projetos de automação chamados pelo painel (AutoFicha, JMSFicha, AutoFaltas, AutoFérias e conversores) devem estar instalados ou configurados no menu **Configurações**.

## Instalação e execução

Na primeira execução, dê dois cliques em `iniciar.bat`. O arquivo cria `.venv`, instala as dependências de `requirements.txt` e abre o painel. Nas execuções seguintes, ativa o ambiente existente e inicia o programa.

Também é possível instalar e executar pelo terminal:

```bat
py -3 -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
python src\main.py
```

Para abrir o módulo **Ficha** já com uma pasta específica preenchida:

```bat
python src\main.py --pasta "D:\RH\Resultado"
```

Dependências diretas: `PySide6` (interface) e `openpyxl` (planilhas Excel).

## Módulos

- **Ficha:** importa e edita vínculos (matrícula e período), executa as automações, converte os PDFs gerados para Excel e permite abrir ou consolidar as pastas retornadas. Os registros até 2008 são enviados ao JMSFicha; de 2009 em diante, ao AutoFicha. Vínculos que cruzam 2008/2009 são divididos automaticamente.
- **Faltas:** importa e edita vínculos e executa o AutoFaltas. O painel também oferece a conversão dos PDFs de faltas para Excel quando o conversor estiver configurado.
- **Férias:** recebe nomes manualmente ou por planilha, gera `Servidores.xlsx` e executa o AutoFérias. Após uma execução bem-sucedida, pode chamar o AutoLicenca e processar faltas a partir dos vínculos da planilha atualizada.
- **Licenças:** permite montar uma lista de nomes e visualizar/importar e editar uma planilha. A execução da automação de licenças é disponibilizada pelo fluxo de Férias, após a geração de `Servidores.xlsx`.

Nos módulos com tabelas, as células podem ser editadas diretamente. O painel valida os dados antes de executar e mostra progresso, saída dos scripts e erros. Processos em andamento podem ser cancelados.

## Planilhas

São aceitos arquivos `.xlsx`, `.xlsm`, `.xltx` e `.xltm`; o formato antigo `.xls` precisa ser salvo como `.xlsx` antes da importação.

Para vínculos, a planilha usa matrícula e datas de início/fim, com cabeçalho detectado pelo painel. No fluxo de Férias, é possível importar nomes e, para faltas, ler matrícula e período aquisitivo da `Servidores.xlsx` gerada pela automação. O painel também oferece prévia de planilhas no módulo Licenças. Cabeçalhos de nomes são reconhecidos sem diferenciar acentos, caixa ou pontuação; cabeçalhos ambíguos geram erro para evitar uma importação incorreta.

## Configuração dos scripts

O painel procura os scripts em pastas irmãs do projeto, seguindo estes caminhos padrão:

```text
<pasta pai>/AutoFicha/src/main.py
<pasta pai>/JMSFicha/main.py
<pasta pai>/AutoFaltas/src/main.py
<pasta pai>/AutoFérias/src/main.py
<pasta pai>/FichaPDFToExcel/src/main.py
<pasta pai>/FaltasPDFToExcel/src/main.py
<pasta pai>/AutoLicenca/src/main.py
```

Os caminhos dos scripts e o interpretador Python podem ser alterados em **Configurações**. Para cada script, o painel usa o interpretador configurado; se estiver vazio, procura o ambiente `.venv` do projeto do script, o Python no `PATH` e, por fim, o Python do próprio painel.

O diretório padrão **Servidores** aparece na barra superior e é usado pelos fluxos que precisam dele. Configurações, preferências da janela e log técnico são gravados em `%APPDATA%\AutoArquivo` no Windows (`settings.json` e `autoarquivo.log`).

Os scripts são iniciados como processos separados, com argumentos individuais (sem shell), diretório de trabalho definido pelo painel e saída UTF-8. Os argumentos específicos de cada integração estão documentados em `src/autoarquivo/commands.py`.

## Estrutura do projeto

```text
src/main.py                    Entrada da aplicação
src/autoarquivo/config.py      Módulos, caminhos padrão e configurações
src/autoarquivo/commands.py    Argumentos enviados às automações
src/autoarquivo/launch.py      Resolução do Python e do script
src/autoarquivo/runner.py      Execução e acompanhamento dos processos
src/autoarquivo/spreadsheet.py Importação e validação de planilhas
src/autoarquivo/routing.py     Roteamento de fichas por ano
src/autoarquivo/consolidacao.py Consolidação de arquivos
src/autoarquivo/ui/            Janela, páginas, componentes e diálogos
data/                          Modelos e dados auxiliares
tests/                         Testes automatizados
```

## Testes

```bat
python -m unittest discover -s tests
```
