"""Autoteste do RomLoom.

Valida as dependências empacotadas e o fluxo completo (importar, gravar, verificar e desfazer) em um
cartão falso criado numa pasta temporária. Nenhum cartão real é tocado.
Uso: "RomLoom.exe" --selftest [relatorio.txt]   (código de saída 0 = tudo certo)
"""
from pathlib import Path
import sys
import tempfile
import tkinter as tk


def run(report_path=None):
    lines, ok = [], True

    def check(name, test):
        nonlocal ok
        try:
            lines.append(f"OK     {name}: {test()}")
        except Exception as error:  # o relatório precisa listar todas as falhas
            ok = False
            lines.append(f"FALHA  {name}: {error!r}")

    def window():
        import gerenciador
        root = gerenciador.TkinterDnD.Tk() if gerenciador.TkinterDnD else tk.Tk()
        try:
            gerenciador.Manager(root)
            root.update()
        finally:
            root.destroy()
        return "arrastar e soltar ativo" if gerenciador.DND_FILES else "sem arrastar e soltar"

    def sevenzip():
        import py7zr
        from disco_ps1 import archive_contents, prepare_seven_cartridge
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            rom = folder / "Jogo.gba"
            rom.write_bytes(bytes(range(256)) * 64)
            kinds = {"lzma2": None, "ppmd": [{"id": py7zr.FILTER_PPMD, "order": 6, "mem": 24}]}
            for name, filters in kinds.items():
                archive = folder / f"{name}.7z"
                with py7zr.SevenZipFile(archive, "w", filters=filters) as target:
                    target.write(rom, "Jogo.gba")
                extensions, _ = archive_contents(archive)
                if ".gba" not in extensions:
                    raise ValueError(f"{name}: conteúdo não reconhecido")
                work = folder / f"saida-{name}"
                work.mkdir()
                if prepare_seven_cartridge(archive, work, {".gba"}).read_bytes() != rom.read_bytes():
                    raise ValueError(f"{name}: conteúdo extraído diferente")
        return "LZMA2 e PPMd"

    def pipeline():
        import biblioteca
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            card, games, backup = folder / "cartao", folder / "jogos", folder / "registros"
            (card / "CUBEGM").mkdir(parents=True)
            (card / "ROOTFS").mkdir()
            (card / "CUBEGM/RKGAME").write_bytes(b"boot")
            games.mkdir()
            gba = games / "Teste (USA).gba"
            gba.write_bytes(bytes(range(256)) * 128)
            disc = games / "Disco (USA).iso"
            sector = bytearray(2048 * 17)
            sector[2048 * 16:2048 * 16 + 40] = b"\x01CD001\x01\x00" + b"PLAYSTATION".ljust(32)
            disc.write_bytes(bytes(sector))
            if biblioteca.candidates(disc) != ["PS"] or biblioteca.candidates(gba) != ["GBA"]:
                raise ValueError("identificação de plataforma")
            plan = biblioteca.import_games(card, [(gba, "GBA", None, False), (disc, "PS", None, False)])
            try:
                if plan.failures:
                    raise ValueError(plan.failures[0].reason)
                journal = biblioteca.apply_plan(plan, backup)
            finally:
                plan.close()
            if (card / "GBA" / gba.name).read_bytes() != gba.read_bytes():
                raise ValueError("ROM de GBA gravada diferente")
            if (card / "PS" / disc.name).read_bytes() != disc.read_bytes():
                raise ValueError("disco de PS1 gravado diferente")
            index = (card / "CUBEGM/ALLFILES.LST").read_text("utf-8")
            if "GBA/" + gba.name not in index or "PS/" + disc.name not in index:
                raise ValueError("índice geral não atualizado")
            if gba.name not in (card / "GBA/FILELIST.CSV").read_text("utf-8"):
                raise ValueError("lista da plataforma não atualizada")
            if any(card.rglob(".sf3500-*.tmp")):
                raise ValueError("arquivo temporário esquecido no cartão")
            biblioteca.rollback(card, journal)
            if (card / "GBA" / gba.name).exists() or (card / "PS" / disc.name).exists():
                raise ValueError("a recuperação não desfez a gravação")
        return "importação, verificação e recuperação"

    def duplicates():
        import biblioteca
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            card, games = folder / "cartao", folder / "jogos"
            (card / "CUBEGM").mkdir(parents=True)
            (card / "ROOTFS").mkdir()
            (card / "CUBEGM/RKGAME").write_bytes(b"boot")
            (card / "GBA").mkdir()
            games.mkdir()
            content = bytes(range(256)) * 128
            (card / "GBA" / "Jogo (USA).gba").write_bytes(content)
            same_name = games / "Jogo (USA).gba"
            other_name = games / "Jogo (Europe).gba"
            twin_a, twin_b = games / "Novo A.gba", games / "Novo B.gba"
            different = games / "Outro.gba"
            conflict = folder / "outra" / "Jogo (USA).gba"
            conflict.parent.mkdir()
            for file in (same_name, other_name):
                file.write_bytes(content)
            for file in (twin_a, twin_b):
                file.write_bytes(bytes(reversed(range(256))) * 128)
            different.write_bytes(bytes(256) * 64)
            conflict.write_bytes(b"x" * 1000)
            events = []
            plan = biblioteca.import_games(card, [(file, "GBA", None, False) for file in
                                                  (same_name, other_name, twin_a, twin_b, different, conflict)],
                                           events.append)
            try:
                states = {Path(event.source).name: event.state for event in events
                          if isinstance(event, biblioteca.ItemStatus)}
                expected = {"Jogo (USA).gba": "Já no cartão", "Jogo (Europe).gba": "Já no cartão", "Novo A.gba": "Preparado",
                            "Novo B.gba": "Já no cartão", "Outro.gba": "Preparado"}
                if states != expected:
                    raise ValueError(f"situações: {states}")
                added = sorted(Path(change.path).name for change in plan.changes if change.kind == "Jogo")
                if added != ["Novo A.gba", "Outro.gba"]:
                    raise ValueError(f"jogos a gravar: {added}")
                if len(plan.duplicates) != 2 or not any("Europe" in item for item in plan.duplicates) \
                        or not any("Novo B" in item for item in plan.duplicates):
                    raise ValueError(f"duplicados: {plan.duplicates}")
                if [Path(failure.source).name for failure in plan.failures] != ["Jogo (USA).gba"]:
                    raise ValueError("nome igual com conteúdo diferente deveria falhar")
            finally:
                plan.close()
        return "mesmo conteúdo com outro nome é ignorado"

    def cards():
        import biblioteca
        return f"{len(biblioteca.find_cards())} cartão(ões) detectado(s)"

    def hints():
        import biblioteca
        expected = {"Roms/SNES/jogo.zip": "SFC", "GBA/x.zip": "GBA", "Arcade/x.zip": "MAME", "Outros/x.zip": None}
        for name, platform in expected.items():
            if biblioteca.platform_hint(Path("C:/") / name) != platform:
                raise ValueError(f"dica incorreta para {name}")
        return "ok"

    def art_matching():
        import biblioteca
        names = ["Final Fantasy VII (USA) (Disc 1)", "Final Fantasy VIII (USA) (Disc 1)",
                 "Legend of Zelda, The - A Link to the Past (USA)", "Super Mario World (USA)",
                 "Super Mario World (Europe)", "Mega Man X (USA)", "Pokemon - Red Version (USA)"]
        lookup = biblioteca.build_lookup(names)
        expected = {
            "Final Fantasy VII (Europe) (Disc 1)": names[0],
            "Final Fantasy IX (USA)": None,
            "Legend of Zelda - A Link to the Past (Europe)": names[2],
            "The Legend of Zelda, A Link to the Past (Brazil)": names[2],
            "Super Mario World (Europe)": names[4],
            "Super Mario World (Japan)": names[3],
            "Mega Man 10 (USA)": None,
            "Pokemon Red Version": names[6],
        }
        for title, name in expected.items():
            found = biblioteca.match_art_name(title, lookup)
            if found != name:
                raise ValueError(f"{title!r}: esperado {name!r}, obtido {found!r}")
        return "ok"

    def card_tools():
        import gzip
        import struct
        import subprocess
        import cartao
        from pyfatfs.PyFat import PyFat

        def expect_error(action, message):
            try:
                action()
            except ValueError:
                return
            raise ValueError(message)

        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            layout = cartao.fat32_layout(4_300_000)
            if layout["spc"] != 64 or (cartao.ALIGN + layout["data"]) % 64 or layout["clusters"] < 65525:
                raise ValueError("layout FAT32 com clusters de 32 KB")
            expect_error(lambda: cartao.fat32_layout(100_000), "cartão pequeno demais deveria ser recusado")

            # formatação num arquivo esparso (clusters de 1 KB para o teste ser rápido)
            image, total = folder / "cartao.img", 200_000
            image.touch()
            subprocess.run(["fsutil", "sparse", "setflag", str(image)], capture_output=True, check=False)
            with image.open("r+b") as stream:
                stream.truncate(total * 512)
            layout = cartao.format_fat32(str(image), total, "sf3500", cluster=1024)
            start = cartao.ALIGN
            with image.open("rb") as stream:
                head = stream.read((start + 40) * 512)
            boot = head[start * 512:(start + 1) * 512]
            if head[510:512] != b"\x55\xaa" or head[450] != 0x0C or struct.unpack_from("<II", head, 454) != (start, total - start):
                raise ValueError("tabela de partição incorreta")
            if boot[510:512] != b"\x55\xaa" or boot[71:82] != b"SF3500     " or boot[82:90] != b"FAT32   ":
                raise ValueError("setor de boot incorreto")
            if head[(start + 6) * 512:(start + 7) * 512] != boot:
                raise ValueError("cópia do setor de boot ausente")
            info = head[(start + 1) * 512:(start + 2) * 512]
            if struct.unpack_from("<I", info, 0)[0] != 0x41615252 or struct.unpack_from("<I", info, 484)[0] != 0x61417272:
                raise ValueError("FSInfo incorreto")
            fs = PyFat(offset=start * 512)
            fs.open(str(image), read_only=True)
            try:
                header = fs.bpb_header
                if (fs.fat_type != PyFat.FAT_TYPE_FAT32 or header["BPB_SecPerClus"] != 2 or header["BPB_NumFATs"] != 2
                        or header["BPB_FATSz32"] != layout["fat"]):
                    raise ValueError("o pyfatfs não reconheceu o FAT32 gravado")
                if len(fs.root_dir.get_entries()[2]) != 1:
                    raise ValueError("rótulo do volume ausente")
            finally:
                fs.close()

            # imagem de backup e restauração (sem e com compressão)
            disk, size = folder / "disco.bin", 9 * 1024 * 1024
            disk.write_bytes((bytes(range(256)) * 4096) * 9)
            raw, packed = folder / "copia.img", folder / "copia.img.gz"
            cartao.backup_image(str(disk), size, raw)
            cartao.backup_image(str(disk), size, packed)
            if raw.read_bytes() != disk.read_bytes() or gzip.open(packed).read() != disk.read_bytes():
                raise ValueError("imagem diferente do disco")
            expect_error(lambda: cartao.backup_image(str(disk), size, raw), "imagem existente não pode ser sobrescrita")
            for source in (raw, packed):
                target = folder / "alvo.bin"
                target.write_bytes(bytes(size))
                cartao.restore_image(source, str(target), size)
                if target.read_bytes() != disk.read_bytes():
                    raise ValueError(f"restauração de {source.name} diferente")
            raw.write_bytes(raw.read_bytes()[:-1024] + b"x" * 1024)
            expect_error(lambda: cartao.restore_image(raw, str(target), size), "imagem corrompida deveria ser recusada")

            # base do sistema e listas
            base, card, journals = folder / "base", folder / "cartao", folder / "registros"
            (base / "cubegm" / "cores" / "bios").mkdir(parents=True)
            (base / "rootfs").mkdir()
            (base / "GBA" / "images").mkdir(parents=True)
            (base / "cubegm" / "rkgame").write_bytes(b"boot" * 1000)
            (base / "rootfs" / "sistema.bin").write_bytes(bytes(range(256)) * 300)
            (base / "GBA" / "filelist.csv").write_bytes(b"")
            card.mkdir()
            count = cartao.install_base(card, base)
            if count != 3 or (card / "cubegm" / "rkgame").read_bytes() != b"boot" * 1000:
                raise ValueError("base instalada incorretamente")
            if not (card / "cubegm" / "cores" / "bios").is_dir() or not (card / "GBA" / "images").is_dir():
                raise ValueError("pasta vazia da base não foi criada")
            expect_error(lambda: cartao.install_base(card, base), "cartão com arquivos não deveria receber a base")
            expect_error(lambda: cartao.scan_base(folder), "pasta sem CUBEGM/ROOTFS deveria ser recusada")
            (card / "GBA" / "Jogo Novo (USA).gba").write_bytes(bytes(range(256)) * 64)
            if cartao.sync_lists(card, journals) is None:
                raise ValueError("a sincronização não encontrou o jogo novo")
            if "Jogo Novo (USA).gba" not in (card / "GBA" / "filelist.csv").read_text("utf-8"):
                raise ValueError("lista da plataforma não atualizada")
        return "formatação FAT32, imagens, base e listas"

    def validation():
        import random
        import cartao
        block = cartao.TEST_BLOCK
        salt = 123
        base = random.Random(salt).randbytes(block)

        def fill(folder):
            folder.mkdir()
            written, _ = cartao._fill_capacity(folder, 6 * block, salt, base, cartao._quiet, cartao._never)
            if written != 6:
                raise ValueError(f"blocos gravados: {written}")
            return folder / "bloco-00000.bin"

        def verify(folder):
            return cartao._verify_capacity(folder, 6, salt, base, cartao._quiet, cartao._never)

        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            good = folder / "bom"
            fill(good)
            report = verify(good)
            if not report.ok or report.tested != 6 * block or "Aprovado" not in report.summary():
                raise ValueError(f"cartão bom reprovado: {report.summary()}")

            fake = folder / "falso"          # o bloco 0 reaparece na posição 3, como em um cartão de capacidade falsa
            path = fill(fake)
            with path.open("r+b") as stream:
                first = stream.read(block)
                stream.seek(3 * block)
                stream.write(first)
            report = verify(fake)
            if report.ok or not report.wrapped or report.bad_blocks != 1 or report.first_error != 3 * block:
                raise ValueError(f"capacidade falsa não detectada: {report}")
            if "capacidade falsa" not in report.summary():
                raise ValueError("resumo da capacidade falsa")

            damaged = folder / "defeito"      # bytes alterados no bloco 4
            path = fill(damaged)
            with path.open("r+b") as stream:
                stream.seek(4 * block + 8192)
                stream.write(b"\xff" * 16)
            report = verify(damaged)
            if report.ok or report.wrapped or report.bad_blocks != 1 or report.bad_sectors != 1 \
                    or report.first_error != 4 * block + 8192:
                raise ValueError(f"setor defeituoso não detectado: {report}")

            card = folder / "cartao"
            card.mkdir()
            (card / "jogo.bin").write_bytes(b"x" * 5000)
            report = cartao.capacity_test(card, limit=4 * block)
            if not report.ok or report.tested != 4 * block:
                raise ValueError(f"teste completo: {report.summary()}")
            if (card / cartao.TEST_FOLDER).exists() or (card / "jogo.bin").read_bytes() != b"x" * 5000:
                raise ValueError("o teste não limpou o que criou ou mexeu em arquivos existentes")
            calls = []
            try:
                cartao.capacity_test(card, cancelled=lambda: bool(calls.append(1)) or len(calls) > 2, limit=4 * block)
                raise ValueError("cancelamento ignorado")
            except cartao.Cancelled:
                pass
            if (card / cartao.TEST_FOLDER).exists():
                raise ValueError("cancelar deixou arquivos de teste")

            levels = {level for level, _ in cartao.inspect_card(card)}
            if "erro" not in levels or not levels <= {"ok", "aviso", "erro"}:
                raise ValueError("verificação rápida de cartão sem o sistema deveria acusar erro")
            (card / "CUBEGM").mkdir()
            (card / "ROOTFS").mkdir()
            (card / "CUBEGM" / "RKGAME").write_bytes(b"boot")
            texts = " ".join(text for _, text in cartao.inspect_card(card))
            if "CUBEGM) presente" not in texts or "Gravação e leitura de teste funcionaram" not in texts:
                raise ValueError(f"verificação rápida: {texts}")
            if cartao.inspect_card(folder / "nao-existe")[0][0] != "erro":
                raise ValueError("unidade ausente deveria ser um erro")
        return "cartão bom, capacidade falsa, setor defeituoso, limpeza e cancelamento"

    check("Janela", window)
    check("7-Zip", sevenzip)
    check("Fluxo completo", pipeline)
    check("Jogos duplicados", duplicates)
    check("Ferramentas do cartão", card_tools)
    check("Validação do cartão", validation)
    check("Dicas de plataforma", hints)
    check("Busca aproximada de capas", art_matching)
    check("Detecção de cartão", cards)
    text = "\n".join(lines) + "\n"
    target = Path(report_path) if report_path else Path(tempfile.gettempdir()) / "sf3500-autoteste.txt"
    target.write_text(text, encoding="utf-8")
    if sys.stdout is not None:
        print(text)
    return 0 if ok else 1
