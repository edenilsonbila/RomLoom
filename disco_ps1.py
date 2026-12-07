"""Prepara imagens de CD de PlayStation para o menu do SF3500."""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory
import zipfile
import py7zr
from py7zr.io import WriterFactory
from py7zr.callbacks import ExtractCallback

PACKAGED = {".zip", ".7z", ".bin", ".cue"}
READY = {".img", ".iso", ".pbp"}
SECTOR = 2352
MAX_DISC = 99 * 60 * 75 * SECTOR
FILE = re.compile(r'FILE\s+(?:"([^"]+)"|(\S+))\s+(\S+)', re.I)
SAFE_NAME = re.compile(r'[<>:"/\\|?*,\x00-\x1f]')


@dataclass
class Disc:
    image: Path
    cue: bytes | None = None
    note: str = ""


def file_key(name):
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or not path.parts or any(part == ".." or ":" in part for part in path.parts):
        raise ValueError(f"Caminho inválido na imagem de PS1: {name}")
    return path.as_posix().casefold()


def decode_cue(data):
    if len(data) > 256 * 1024:
        raise ValueError("O CUE é grande demais.")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def read_cue(path):
    with path.open("rb") as stream:
        return decode_cue(stream.read(256 * 1024 + 1))


def cue_files(text):
    for line in text.splitlines():
        match = FILE.fullmatch(line.strip())
        if match:
            yield match[1] or match[2]


def related_cue(path):
    sibling = path.with_suffix(".cue")
    if sibling.is_file():
        names = {file_key(name) for name in cue_files(read_cue(sibling))}
        if path.name.casefold() in names:
            return sibling
    found = []
    for cue in path.parent.iterdir():
        if cue.is_file() and cue.suffix.casefold() == ".cue" and cue != sibling:
            names = {file_key(name) for name in cue_files(read_cue(cue))}
            if path.name.casefold() in names:
                found.append(cue)
    if len(found) > 1:
        raise ValueError(f"{path.name} pertence a mais de um CUE. Selecione o CUE do disco desejado.")
    return found[0] if found else None


def has_ps_payload(stream, size, base=0, sectors=(2352, 2048)):
    for sector in sectors:
        if size % sector or size < (base + 17) * sector:
            continue
        stream.seek((base + 16) * sector)
        data = stream.read(sector)
        offsets = (24, 16) if sector == 2352 else (0,)
        for pos in offsets:
            if data[pos:pos + 7] == b"\x01CD001\x01" and data[pos + 8:pos + 40].strip() == b"PLAYSTATION":
                return True
    return False


def is_7z(path):
    with path.open("rb") as stream:
        return stream.read(6) == b"7z\xbc\xaf'\x1c"


class PrefixRead(Exception):
    pass


class PrefixBuffer(BytesIO):
    def write(self, data):
        remaining = 40 * 1024 - self.tell()
        length = super().write(data[:remaining])
        if length < len(data):
            raise PrefixRead
        return length

    def size(self):
        return self.getbuffer().nbytes

    def close(self):
        pass


class PrefixFactory(WriterFactory):
    def __init__(self):
        self.buffer = PrefixBuffer()

    def create(self, filename):
        return self.buffer


def seven_entries(archive):
    entries = {}
    for item in archive.list():
        if not item.is_file or item.is_symlink:
            continue
        name = item.filename.replace("\\", "/")
        key = file_key(name)
        for part in PurePosixPath(name).parts:
            if part.endswith((" ", ".")) or re.search(r'[<>:"|?*\x00-\x1f]', part) or Path(part).is_reserved():
                raise ValueError(f"Nome inválido dentro do arquivo compactado: {name}")
        if key in entries:
            raise ValueError("O arquivo compactado tem membros com o mesmo nome.")
        entries[key] = item
    return entries


def seven_disc(archive, entries):
    # A primeira faixa normalmente é a de dados. Leia só até o descritor ISO 9660.
    files = sorted((key, item) for key, item in entries.items()
                   if PurePosixPath(key).suffix in READY | {".bin"})
    for key, item in files[:2]:
        factory = PrefixFactory()
        try:
            archive.extract(targets=[item.filename], factory=factory)
        except PrefixRead:
            pass
        data = factory.buffer
        data.seek(0)
        if key.endswith(".pbp") and data.read(4) == b"\x00PBP" or has_ps_payload(data, item.uncompressed):
            return True
        archive.reset()
    return False


class ExtractionProgress(ExtractCallback):
    def __init__(self, size, progress):
        self.size = max(size, 1)
        self.progress = progress
        self.done = 0

    def report_update(self, decompressed_bytes):
        self.done += int(decompressed_bytes)
        self.progress("Descompactando 7-Zip", min(self.done / self.size, 1))

    def report_start_preparation(self): pass
    def report_start(self, processing_file_path, processing_bytes): pass
    def report_end(self, processing_file_path, wrote_bytes): pass
    def report_warning(self, message): pass
    def report_postprocess(self): pass


def copy_blocks(source, target, advance):
    for block in iter(lambda: source.read(4 * 1024 * 1024), b""):
        target.write(block)
        advance(len(block))


def extract_seven(archive, entries, targets, work, progress=None):
    size = sum(entries[key].uncompressed for key in targets)
    if size >= 2**32:
        raise ValueError("O conteúdo selecionado é grande demais para o cartão.")
    callback = ExtractionProgress(size, progress) if progress else None
    archive.extract(path=work, targets=[entries[key].filename for key in targets], callback=callback)
    files = {}
    for key in targets:
        path = work.joinpath(*PurePosixPath(entries[key].filename.replace("\\", "/")).parts)
        if not path.resolve().is_relative_to(work.resolve()) or not path.is_file():
            raise ValueError(f"Não foi possível extrair {entries[key].filename}.")
        if path.stat().st_size != entries[key].uncompressed:
            raise ValueError(f"O conteúdo está truncado: {entries[key].filename}.")
        files[key] = path
    return files


def archive_contents(path):
    try:
        if is_7z(path):
            with path.open("rb") as stream, py7zr.SevenZipFile(stream, max_extract_size=2**32) as archive:
                entries = seven_entries(archive)
                extensions = {PurePosixPath(key).suffix for key in entries}
                return extensions, seven_disc(archive, entries)
        with zipfile.ZipFile(path) as archive:
            items = [(PurePosixPath(item.filename.replace("\\", "/")).suffix.casefold(), item)
                     for item in archive.infolist() if not item.is_dir()]
            for ext, item in sorted(items, key=lambda pair: pair[1].filename.casefold()):
                if ext not in READY | {".bin"}:
                    continue
                with archive.open(item) as stream:
                    if (ext == ".pbp" and stream.read(4) == b"\x00PBP") or has_ps_payload(stream, item.file_size):
                        return {ext for ext, _ in items}, True
            return {ext for ext, _ in items}, False
    except (OSError, RuntimeError, zipfile.BadZipFile, py7zr.exceptions.ArchiveError, ValueError):
        return set(), False


def archive_has_disc(path):
    return archive_contents(path)[1]


def estimate_game(path, platform, extensions):
    suffix = path.suffix.lower()
    if suffix == ".cue" and platform == "PS":
        names = set(cue_files(read_cue(path)))
        return sum(path.parent.joinpath(*PurePosixPath(file_key(name)).parts).stat().st_size for name in names)
    if suffix in {".zip", ".7z"}:
        accepted = READY | {".bin", ".cue"} if platform == "PS" else extensions - {".zip"}
        if is_7z(path):
            with path.open("rb") as stream, py7zr.SevenZipFile(stream) as archive:
                return sum(item.uncompressed for name, item in seven_entries(archive).items()
                           if PurePosixPath(name).suffix in accepted)
        if platform == "PS":
            with zipfile.ZipFile(path) as archive:
                return sum(item.file_size for item in archive.infolist() if not item.is_dir()
                           and PurePosixPath(item.filename).suffix.lower() in accepted)
    return path.stat().st_size


def prepare_seven_cartridge(path, work, extensions, progress=None):
    with path.open("rb") as stream, py7zr.SevenZipFile(stream, max_extract_size=2**32) as archive:
        entries = seven_entries(archive)
        targets = [key for key in entries if PurePosixPath(key).suffix in extensions - {".zip"}]
        if len(targets) != 1:
            raise ValueError(f"{path.name}: selecione um 7-Zip com uma única ROM compatível.")
        return extract_seven(archive, entries, targets, work, progress)[targets[0]]


def parse_frames(value):
    match = re.fullmatch(r"(\d{2}):([0-5]\d):([0-7]\d)", value)
    if match is None or int(match[3]) >= 75:
        raise ValueError(f"Tempo de faixa inválido: {value}")
    minute, second, frame = map(int, match.groups())
    return (minute * 60 + second) * 75 + frame


def format_frames(frames):
    minute, rest = divmod(frames, 60 * 75)
    second, frame = divmod(rest, 75)
    return f"{minute:02d}:{second:02d}:{frame:02d}"


def merge_cue(text, locate, output, progress):
    offsets = {}
    sources = []
    tracks = []
    normalized = [f'FILE "{output.name}" BINARY']
    total = 0
    current = None
    disc_sector = None
    for item in text.splitlines():
        line = item.strip()
        if not line:
            continue
        tag = line.split(maxsplit=1)[0].upper()
        if tag == "FILE":
            entry = FILE.fullmatch(line)
            if entry is None or entry[3].upper() != "BINARY":
                raise ValueError("O CUE precisa referenciar faixas BIN em formato BINARY.")
            name = entry[1] or entry[2]
            if PurePosixPath(name.replace("\\", "/")).suffix.lower() != ".bin":
                raise ValueError("O CUE aponta para uma faixa que não é BIN.")
            current = file_key(name)
            if current in offsets:
                raise ValueError("O CUE repete um bloco FILE. Selecione um CUE com um bloco por arquivo.")
            size, opener = locate(name)
            offsets[current] = (total, size, opener)
            sources.append(current)
            total += size
            if not 0 < total <= MAX_DISC or not size:
                raise ValueError("O tamanho das faixas não é compatível com um CD de PS1.")
        elif tag == "TRACK":
            match = re.fullmatch(r"TRACK\s+(\d{2})\s+(MODE[12]/2352|MODE1/2048|AUDIO)", line, re.I)
            if current is None or match is None or int(match[1]) != len(tracks) + 1:
                raise ValueError("O CUE tem faixas ausentes, fora de ordem ou em modo incompatível.")
            mode = match[2].upper()
            if not tracks and mode == "AUDIO":
                raise ValueError("A primeira faixa precisa conter os dados do jogo.")
            sector = 2048 if mode == "MODE1/2048" else SECTOR
            if disc_sector is not None and sector != disc_sector:
                raise ValueError("O CUE mistura faixas de 2048 e 2352 bytes. Esse disco precisa de outra conversão.")
            disc_sector = sector
            tracks.append((current, mode, {}))
            normalized.append(f"  TRACK {match[1]} {mode}")
        elif tag in {"INDEX", "PREGAP", "POSTGAP", "FLAGS", "ISRC"}:
            if not tracks or tracks[-1][0] != current:
                raise ValueError("O CUE contém um comando fora de uma faixa.")
            if tag == "INDEX":
                match = re.fullmatch(r"INDEX\s+(\d{2})\s+(\S+)", line, re.I)
                if match is None:
                    raise ValueError("O CUE contém um INDEX inválido.")
                idx, frames = match[1], parse_frames(match[2])
                indexes = tracks[-1][2]
                offset, size, _ = offsets[current]
                if frames >= size // disc_sector or idx in indexes:
                    raise ValueError("O INDEX está fora da faixa ou repetido.")
                if indexes and (idx <= max(indexes) or frames < max(indexes.values())):
                    raise ValueError("Os índices da faixa estão fora de ordem.")
                indexes[idx] = frames
                normalized.append(f"    INDEX {idx} {format_frames(offset // disc_sector + frames)}")
            else:
                if tag in {"PREGAP", "POSTGAP"}:
                    parse_frames(line.split(maxsplit=1)[1] if " " in line or "\t" in line else "")
                normalized.append("    " + line)
        elif tag not in {"REM", "TITLE", "PERFORMER", "SONGWRITER", "CATALOG", "CDTEXTFILE"}:
            raise ValueError(f"Comando CUE não suportado: {tag}")
    if not tracks or {track[0] for track in tracks} != set(sources):
        raise ValueError("O CUE precisa conter ao menos uma faixa por arquivo.")
    previous_start = -1
    for name, _, indexes in tracks:
        offset, size, _ = offsets[name]
        if size % disc_sector or "01" not in indexes:
            raise ValueError("Uma faixa está truncada ou não tem INDEX 01.")
        start = offset // disc_sector + indexes["01"]
        if start <= previous_start:
            raise ValueError("As faixas do CUE estão fora de ordem.")
        previous_start = start
    first, _, indexes = tracks[0]
    _, size, opener = offsets[first]
    with opener() as stream:
        if not has_ps_payload(stream, size, indexes["01"], (disc_sector,)):
            raise ValueError("A primeira faixa não contém o cabeçalho de um CD de PlayStation reconhecido.")
    if disc_sector == 2048:
        output = output.with_suffix(".iso")
        normalized[0] = f'FILE "{output.name}" BINARY'
    with output.open("xb") as target:
        for name in sources:
            _, size, opener = offsets[name]
            start = target.tell()
            with opener() as stream:
                copy_blocks(stream, target, lambda _: progress("Montando imagem do disco", target.tell() / total))
            if target.tell() - start != size:
                raise OSError("Uma faixa mudou durante a leitura.")
    if len(tracks) == 1 and normalized[2:] == ["    INDEX 01 00:00:00"]:
        return Disc(output, note=f"Faixa única · conteúdo original preservado em {output.suffix[1:].upper()}")
    cue = ("\r\n".join(normalized) + "\r\n").encode("utf-8")
    return Disc(output, cue, f"{len(tracks)} faixas · IMG e CUE auxiliar; teste o áudio no console")


def ps_input_key(path):
    if path.suffix.lower() == ".bin":
        cue = related_cue(path)
        return cue.resolve() if cue else path.resolve()
    return path.resolve()


def prepare_ps(source, work, progress=lambda label, fraction: None):
    source = ps_input_key(source)
    suffix = source.suffix.casefold()

    def output(stem, ext=".img"):
        stem = stem.replace(",", " ")
        if not stem or SAFE_NAME.search(stem) or stem.endswith((" ", ".")):
            raise ValueError("Use um nome de disco sem vírgula ou caracteres especiais.")
        return work / (stem + ext)

    def copy_disc(stem, extension, size, opener, report=progress):
        limit = 2**32 - 1 if extension == ".pbp" else MAX_DISC
        if not 0 < size <= limit:
            raise ValueError("A imagem de PS1 ultrapassa o tamanho permitido.")
        with opener() as stream:
            if extension == ".img" and not has_ps_payload(stream, size, sectors=(SECTOR,)):
                if not has_ps_payload(stream, size, sectors=(2048,)):
                    raise ValueError("O BIN/IMG não tem um cabeçalho de CD de PlayStation reconhecido.")
                extension = ".iso"
            elif extension == ".iso" and not has_ps_payload(stream, size):
                raise ValueError("A ISO dentro do ZIP não tem um cabeçalho de CD de PlayStation reconhecido.")
            if extension == ".pbp" and stream.read(4) != b"\x00PBP":
                raise ValueError("O arquivo PBP não tem um cabeçalho válido.")
            stream.seek(0)
            target = output(stem, extension)
            with target.open("xb") as dest:
                copy_blocks(stream, dest, lambda _: report("Preparando imagem do disco", dest.tell() / size))
                if dest.tell() != size:
                    raise OSError("O arquivo mudou durante a leitura.")
        return Disc(target, note="BIN sem CUE · dados preservados; a disposição das faixas não pôde ser confirmada"
                    if suffix == ".bin" else "Imagem extraída do ZIP")

    if suffix == ".bin":
        return copy_disc(source.stem, ".img", source.stat().st_size, lambda: source.open("rb"))
    if suffix == ".cue":
        def locate(name):
            path = source.parent.joinpath(*PurePosixPath(file_key(name)).parts)
            if not path.resolve().is_relative_to(source.parent.resolve()) or not path.is_file():
                raise ValueError(f"Faixa BIN não encontrada perto do CUE: {name}")
            return path.stat().st_size, lambda: path.open("rb")
        return merge_cue(read_cue(source), locate, output(source.stem), progress)
    if suffix not in {".zip", ".7z"}:
        return Disc(source)
    if is_7z(source):
        with TemporaryDirectory(dir=work, prefix="faixas-") as scratch:
            with source.open("rb") as stream, py7zr.SevenZipFile(stream, max_extract_size=2**32) as archive:
                entries = seven_entries(archive)
                cues = [key for key in entries if key.endswith(".cue")]
                if len(cues) > 1:
                    raise ValueError("O 7-Zip contém mais de um disco. Extraia-o no PC e selecione os CUEs individualmente.")
                if cues:
                    cue_key = cues[0]
                    folder = PurePosixPath(cue_key).parent
                    targets = [key for key in entries if key == cue_key or
                               (PurePosixPath(key).is_relative_to(folder) and key.endswith(".bin"))]
                else:
                    targets = [key for key in entries if PurePosixPath(key).suffix in READY | {".bin"}]
                    if len(targets) != 1:
                        raise ValueError("O 7-Zip precisa conter um CUE com suas faixas ou uma imagem de PS1.")
                files = extract_seven(archive, entries, targets, Path(scratch),
                                      lambda label, fraction: progress(label, 0.7 * fraction))

            def report(label, fraction):
                progress(label, 0.7 + 0.3 * fraction)
            if cues:
                cue = files[cue_key]

                def locate(name):
                    key = (folder / file_key(name)).as_posix()
                    track = files.get(key)
                    if track is None:
                        if key + ".ecm" in entries:
                            raise ValueError(f"A faixa {name} está comprimida como .BIN.ECM. Descompacte o ECM para BIN e selecione o CUE novamente.")
                        raise ValueError(f"Faixa ausente dentro do 7-Zip: {name}")
                    return track.stat().st_size, lambda: track.open("rb")

                return merge_cue(read_cue(cue), locate, output(cue.stem), report)
            image = files[targets[0]]
            ext = ".img" if image.suffix.lower() == ".bin" else image.suffix.lower()
            return copy_disc(image.stem, ext, image.stat().st_size, lambda: image.open("rb"), report)
    if not zipfile.is_zipfile(source):
        raise ValueError(f"{source.name} não contém um ZIP ou 7-Zip válido.")
    with zipfile.ZipFile(source) as archive:
        members = {}
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            key = file_key(entry.filename)
            if key in members:
                raise ValueError("O ZIP tem arquivos com o mesmo nome.")
            members[key] = entry
        cues = [key for key in members if key.endswith(".cue")]
        if len(cues) > 1:
            raise ValueError("O ZIP tem mais de um CUE. Extraia-o no PC e selecione cada CUE desejado.")
        if cues:
            cue_key = cues[0]
            cue = members[cue_key]
            if cue.file_size > 256 * 1024:
                raise ValueError("O CUE dentro do ZIP é grande demais.")
            folder = PurePosixPath(cue_key).parent

            def locate(name):
                key = (folder / file_key(name)).as_posix()
                member = members.get(key)
                if member is None:
                    if key + ".ecm" in members:
                        raise ValueError(f"A faixa {name} está comprimida como .BIN.ECM. Descompacte o ECM para BIN e selecione o CUE novamente.")
                    raise ValueError(f"Faixa ausente dentro do ZIP: {name}")
                return member.file_size, lambda: archive.open(member)

            return merge_cue(decode_cue(archive.read(cue)), locate,
                             output(PurePosixPath(cue.filename.replace("\\", "/")).stem), progress)
        images = [member for key, member in members.items()
                  if PurePosixPath(key).suffix in READY | {".bin"}]
        if len(images) != 1:
            raise ValueError("O ZIP precisa conter um CUE com seus BINs ou uma única imagem de PS1.")
        member = images[0]
        inner = PurePosixPath(member.filename.replace("\\", "/"))
        ext = ".img" if inner.suffix.lower() == ".bin" else inner.suffix.lower()
        disc = copy_disc(inner.stem, ext, member.file_size, lambda: archive.open(member))
        if inner.suffix.lower() == ".bin":
            disc.note = f"BIN extraído em {disc.image.suffix[1:].upper()} · ZIP sem CUE para confirmar as faixas"
        return disc
