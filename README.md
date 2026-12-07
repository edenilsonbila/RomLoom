# RomLoom

**Gerenciador de ROMs para Windows**: importe, organize e valide cartões de jogos (microSD) de consoles portáteis, emuladores em geral, SF3500, Gamesticks e afins. Hoje o perfil suportado é o do **SF3500** (CubeGM); o app foi escrito para receber outros perfis no futuro.

Interface escura em Tkinter, sem instalação de serviços e sem enviar nada para a nuvem (a busca de capas é a única parte que usa a internet, e pode ser desligada).

## Recursos

### Importar jogos
- Arraste arquivos e pastas para a janela, ou escolha pelo botão.
- Identifica a plataforma pelo conteúdo e pelo nome da pasta de origem: Atari, NES/Famicom, Game Boy / Color / Advance, Game Gear, Arcade/MAME, Mega Drive, Neo Geo Pocket, PC Engine, PlayStation, Super Nintendo, Master System e WonderSwan.
- Lê ROMs dentro de `.zip` e `.7z` (LZMA2 e PPMd).
- Prepara imagens de CD de PlayStation para o menu do console.
- Busca de capas por várias fontes, com correspondência aproximada de nomes.
- Detecta jogos **duplicados pelo conteúdo** (mesmo jogo com nome diferente) e não grava de novo.
- Coluna de situação por jogo: Pendente, Preparado, Gravado, Já no cartão, Repetido, Erro. O botão "Limpar concluídos" tira os já resolvidos da lista.
- Antes de gravar, mostra uma revisão do que será alterado. Depois, confere cada arquivo gravado e guarda um registro que permite **desfazer** a operação (inclusive se ela for interrompida).

### Restaurar biblioteca
Restaura plataformas escolhidas de um backup, incluindo saves, favoritos, recentes e capas. Saves conflitantes têm uma cópia guardada no PC antes de qualquer substituição.

### Cartão SF3500
- Formata o cartão em **FAT32 com clusters de 32 KB**, como o console exige (útil quando o cartão original aparece como RAW).
- Cria e restaura imagem do cartão (com compressão opcional).
- Instala a base do sistema (versão 1.1b) em cartão vazio e atualiza as listas de jogos (equivalente ao `make-filelist.bat`).
- A formatação e a gravação de imagem em disco físico pedem permissão de administrador.

### Validar cartão
- **Verificação rápida:** sistema de arquivos, tamanho dos clusters, presença de CUBEGM e ROOTFS, e uma gravação/leitura de teste.
- **Teste de capacidade** (estilo H2testw): grava blocos únicos no espaço livre, lê tudo de volta sem passar pelo cache do Windows e apaga o teste. Detecta cartão com **capacidade falsa** e setores defeituosos, e mede velocidade de gravação e leitura. Seus jogos não são alterados e não precisa de administrador. É possível limitar o teste (1, 4 ou 16 GiB); o teste completo de um cartão grande pode demorar.

## Requisitos

- Windows 10 ou superior
- Python 3.10 ou superior (3.14 foi o usado no desenvolvimento)

Dependências (`requirements.txt`): `py7zr`, `pyfatfs`, `tkinterdnd2` e `pyinstaller` (só para gerar o executável).

## Executar a partir do código

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python gerenciador.py
```

## Gerar o executável

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\compilar.ps1
```

O script gera `dist\RomLoom\RomLoom.exe` e roda o autoteste no executável. Use `-UmArquivo` para gerar um único `.exe` (abre mais devagar).

## Autoteste

Valida dependências, importação, duplicados, formatação FAT32, imagens, validação de capacidade e a construção da janela. Usa apenas cartões falsos em pastas temporárias; nenhum cartão real é tocado.

```powershell
python gerenciador.py --selftest relatorio.txt
```

Código de saída `0` significa que tudo passou.

## Estrutura

| Arquivo | Função |
| --- | --- |
| `gerenciador.py` | Interface (Tkinter) e ponto de entrada |
| `tema.py` | Tema escuro e estilos |
| `biblioteca.py` | Importação, plataformas, capas, duplicados, registros e desfazer |
| `cartao.py` | Discos, formatação FAT32, imagens, base do sistema e validação |
| `disco_ps1.py` | Preparação de imagens de CD de PlayStation |
| `autoteste.py` | Autoteste (`--selftest`) |
| `compilar.ps1` | Build com PyInstaller |

## Dados do aplicativo

Configurações e registros de operações ficam em `%LOCALAPPDATA%\SF3500 Jogos` (nome mantido para não perder dados de versões anteriores).

## Limitações conhecidas

- Formatação e imagem de cartão foram testadas apenas com arquivos de imagem; o fluxo em um cartão físico depende de administrador.
- Apenas o perfil do SF3500 está implementado; perfis para outros consoles ainda não existem.
- A base do sistema do console **não** acompanha este repositório: você escolhe a pasta da versão 1.1b no app.
- Windows apenas.

## Aviso

Use por sua conta e risco. Faça backup do cartão (a aba "Cartão SF3500" cria uma imagem) antes de formatar ou restaurar. ROMs e a base do sistema não são distribuídos aqui; use apenas jogos que você tem o direito de usar.

## Licença

Ainda não definida. Adicione um arquivo `LICENSE` antes de aceitar contribuições.
