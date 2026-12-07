"""Biblioteca CubeGM em um cartão SF3500 montado no Windows."""
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
import difflib
import errno
import hashlib
import json
import lzma
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import subprocess
import time
from tempfile import TemporaryDirectory
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4
import zipfile
import zlib
from py7zr.exceptions import AbsolutePathError, ArchiveError, PasswordRequired
from disco_ps1 import (PACKAGED, archive_contents, cue_files, estimate_game, file_key,
                       has_ps_payload, is_7z, prepare_ps, prepare_seven_cartridge, ps_input_key, read_cue)

FORMATS = {
    "ATARI": {".a26", ".a52", ".a78", ".bin", ".zip"},
    "FC": {".nes", ".fds", ".zip"}, "GB": {".gb", ".zip"},
    "GBA": {".gba", ".zip"}, "GBC": {".gbc", ".zip"}, "GG": {".gg", ".zip"},
    "MAME": {".zip", ".fba"}, "MD": {".md", ".gen", ".smd", ".bin", ".zip"},
    "NGPC": {".ngp", ".ngc", ".zip"}, "PCE": {".pce", ".zip"},
    "PS": {".iso", ".img", ".pbp"}, "SFC": {".sfc", ".smc", ".zip"},
    "SMS": {".sms", ".zip"}, "WSC": {".ws", ".wsc", ".zip"},
    "ROMS": {".nes", ".gb", ".gbc", ".gba", ".sfc", ".smc", ".md", ".gen",
             ".smd", ".gg", ".sms", ".pce", ".ngp", ".ngc", ".ws", ".wsc", ".zip",
             ".iso", ".img", ".pbp", ".a26", ".a52", ".a78", ".fds", ".fba", ".bin"},
}
CATALOG = {
    "ATARI": "Atari - 2600", "FC": "Nintendo - Nintendo Entertainment System",
    "GB": "Nintendo - Game Boy", "GBC": "Nintendo - Game Boy Color",
    "GBA": "Nintendo - Game Boy Advance", "GG": "Sega - Game Gear",
    "MAME": "MAME", "MD": "Sega - Mega Drive - Genesis",
    "NGPC": "SNK - Neo Geo Pocket Color", "PCE": "NEC - PC Engine - TurboGrafx 16",
    "PS": "Sony - PlayStation", "SFC": "Nintendo - Super Nintendo Entertainment System",
    "SMS": "Sega - Master System - Mark III", "WSC": "Bandai - WonderSwan Color",
}
ALIASES = {
    "ATARI": ("atari2600", "atari7800", "atari5200", "a2600"),
    "FC": ("nes", "famicom", "nintendoentertainmentsystem"),
    "GB": ("gameboy",),
    "GBA": ("gameboyadvance",),
    "GBC": ("gameboycolor",),
    "GG": ("gamegear",),
    "MAME": ("arcade", "fba", "fbneo", "fbalpha", "cps1", "cps2", "cps3"),
    "MD": ("megadrive", "genesis", "segagenesis", "segamegadrive"),
    "NGPC": ("ngp", "neogeopocket", "neogeopocketcolor"),
    "PCE": ("pcengine", "turbografx", "turbografx16", "tg16"),
    "PS": ("ps1", "psx", "psone", "playstation", "playstation1", "sonyplaystation"),
    "SFC": ("snes", "supernintendo", "superfamicom"),
    "SMS": ("mastersystem",),
    "WSC": ("ws", "wonderswan", "wonderswancolor"),
}
INDEX = "CUBEGM/ALLFILES.LST"
HISTORY = ("CUBEGM/favorites.lst", "CUBEGM/recent.lst")
SAVES = ("CUBEGM/SAVES", "CUBEGM/STATES", "CUBEGM/CORES/.pcsx4all/MEMCARDS")
ART_LIMIT = 8 * 1024 * 1024
INVALID = re.compile(r'[<>:"/\\|?*,\x00-\x1f]')


@dataclass(frozen=True)
class Progress:
    phase: str
    label: str
    item: str
    done: float
    total: float
    item_fraction: float


@dataclass(frozen=True)
class ItemFailure:
    source: str
    reason: str


@dataclass(frozen=True)
class ItemStatus:
    """Resultado da preparação de um jogo: "Preparado" (será gravado), "Já no cartão" ou "Repetido" (na seleção)."""
    source: str
    state: str


class NetworkDown(Exception):
    pass


def find_cards():
    """Unidades do Windows que contêm um cartão SF3500 (CUBEGM e ROOTFS na raiz)."""
    found = []
    if os.name != "nt":
        return found
    import ctypes
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    for number in range(26):
        if not mask >> number & 1:
            continue
        root = f"{chr(65 + number)}:\\"
        if ctypes.windll.kernel32.GetDriveTypeW(root) in (0, 1, 4, 5):
            continue
        try:
            if (Path(root) / "CUBEGM/RKGAME").is_file() and (Path(root) / "ROOTFS").is_dir():
                found.append(Path(root))
        except OSError:
            pass
    return found


def eject_card(root):
    """Ejeta a unidade pelo Windows. Retorna True quando o cartão deixou de aparecer."""
    drive = Path(root).resolve().anchor.rstrip("\\")
    if os.name != "nt" or not re.fullmatch(r"[A-Za-z]:", drive):
        raise ValueError("Ejeção disponível apenas para o cartão na raiz de uma unidade.")
    script = f"(New-Object -ComObject Shell.Application).Namespace(17).ParseName('{drive}').InvokeVerb('Eject')"
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                   creationflags=0x08000000, timeout=30, check=False, capture_output=True)
    for _ in range(10):
        time.sleep(0.5)
        if not Path(drive + "\\CUBEGM").exists():
            return True
    return False


def _norm(text):
    return re.sub(r"[\s_.\-]+", "", text.casefold())


HINTS = {_norm(alias): platform for platform, names in ALIASES.items() for alias in (platform, *names)}


def platform_hint(file):
    """Plataforma sugerida pelo nome das duas pastas acima do arquivo (ex.: ...\\SNES\\jogo.zip)."""
    for folder in list(file.parents)[:2]:
        platform = HINTS.get(_norm(folder.name))
        if platform:
            return platform
    return None


def resolve_platform(file, systems):
    if len(systems) == 1:
        return systems[0]
    hint = platform_hint(file)
    if hint and (hint in systems or not systems and accepts_selection(file, hint)):
        return hint
    return None


def card_space(root):
    cluster = 4096
    if os.name == "nt":
        import ctypes
        sectors, sector_size = ctypes.c_ulong(), ctypes.c_ulong()
        free_clusters, total_clusters = ctypes.c_ulong(), ctypes.c_ulong()
        if ctypes.windll.kernel32.GetDiskFreeSpaceW(
            Path(root).resolve().anchor, ctypes.byref(sectors), ctypes.byref(sector_size),
            ctypes.byref(free_clusters), ctypes.byref(total_clusters),
        ):
            cluster = sectors.value * sector_size.value or cluster
    return shutil.disk_usage(root).free, cluster


def allocated(size, cluster):
    return (max(size, 0) + cluster - 1) // cluster * cluster


def planned_space(plan):
    free, cluster = card_space(plan.root)
    delta = peak = 0
    directory_entries = Counter()
    for change in plan.changes:
        path = PurePosixPath(change.path)
        directory_entries[path.parent] += 32 * (3 + len(path.name.encode("utf-16-le")) // 26)
        new = allocated(change.size, cluster)
        peak = max(peak, delta + new)
        delta += new - allocated(change.previous_size, cluster)
    overhead = sum(allocated(size, cluster) for size in directory_entries.values())
    return peak + overhead, free


def byte_label(size):
    if abs(size) >= 2**30:
        return f"{size / 2**30:.2f} GiB".replace(".", ",")
    if abs(size) >= 2**20:
        return f"{size / 2**20:.1f} MiB".replace(".", ",")
    return f"{size / 1024:.1f} KiB".replace(".", ",")


@dataclass
class Change:
    path: str
    kind: str
    content: Path | bytes
    previous_size: int = -1
    previous_mtime: int = -1

    @property
    def size(self):
        return self.content.stat().st_size if isinstance(self.content, Path) else len(self.content)


@dataclass
class Plan:
    root: Path
    changes: list[Change] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    failures: list[ItemFailure] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    work: TemporaryDirectory | None = field(default=None, repr=False)

    def close(self):
        if self.work is not None:
            self.work.cleanup()
            self.work = None

    def add(self, rel, kind, content, replace=False):
        target = card_path(self.root, rel)
        old = target.stat() if target.exists() else None
        if old is not None:
            if not target.is_file():
                raise ValueError(f"O destino existe como pasta: {rel}")
            if isinstance(content, bytes):
                if target.read_bytes() == content:
                    return
            elif old.st_size == content.stat().st_size and digest(target) == digest(content):
                return
            if not replace:
                self.notes.append(f"Arquivo existente preservado · {rel}")
                return
            if kind == "Save":
                self.notes.append(f"Save existente será substituído após backup · {rel}")
        self.changes.append(Change(rel, kind, content, old.st_size if old else -1,
                                   old.st_mtime_ns if old else -1))


def card_path(root, rel):
    path = PurePosixPath(rel)
    parts = path.parts
    if path.is_absolute() or not parts or any(part in (".", "..") or ":" in part or "\\" in part for part in parts):
        raise ValueError(f"Caminho inválido: {rel}")
    low = tuple(part.casefold() for part in parts)
    if parts[0].upper() not in FORMATS:
        allowed = rel.casefold() in {INDEX.casefold(), *(p.casefold() for p in HISTORY)} or any(
            rel.casefold().startswith(folder.casefold() + "/") for folder in SAVES)
        if not allowed:
            raise ValueError(f"Arquivo de sistema protegido: {rel}")
    target = root.joinpath(*parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Caminho fora do cartão: {rel}")
    return target


def validate_card(root):
    root = Path(root).resolve()
    if not (root / "CUBEGM/RKGAME").is_file() or not (root / "ROOTFS").is_dir():
        raise ValueError("Selecione a raiz do cartão SF3500, onde aparecem CUBEGM e ROOTFS.")
    return root


def read(path):
    return path.read_bytes() if path.is_file() else b""


def split_index(data):
    return data.removeprefix(b"\xef\xbb\xbf").split(b"\n")


def key(line, separator):
    return line.partition(separator)[0].rstrip(b"\r").decode("utf-8", "surrogateescape").casefold()


def rows(data, separator):
    return {key(line, separator): line.rstrip(b"\r") for line in split_index(data) if line.strip()}


def encode_rows(lines, template, csv=False):
    newline = b"\r\n" if b"\r\n" in template or (not template and csv) else b"\n"
    bom = b"\xef\xbb\xbf" if template.startswith(b"\xef\xbb\xbf") else b""
    return bom + b"".join(line + newline for line in lines)


def roms(path, platform):
    return {file.name.casefold(): file for file in path.iterdir()
            if file.is_file() and file.suffix.lower() in FORMATS[platform]} if path.is_dir() else {}


def compatible(file, platform):
    return (file.is_file() and file.suffix.lower() in FORMATS[platform]
            and 0 < file.stat().st_size < 2**32 and not INVALID.search(file.name)
            and not file.name.endswith((" ", ".")))


def candidates(file):
    suffix = file.suffix.lower()
    if suffix == ".cue":
        for name in cue_files(read_cue(file)):
            track = file.parent.joinpath(*PurePosixPath(file_key(name)).parts)
            if track.is_file():
                with track.open("rb") as stream:
                    if has_ps_payload(stream, track.stat().st_size):
                        return ["PS"]
            break
        return []
    if suffix in {".bin", ".img", ".iso", ".pbp"}:
        with file.open("rb") as stream:
            if (suffix == ".pbp" and stream.read(4) == b"\x00PBP") or has_ps_payload(stream, file.stat().st_size):
                return ["PS"]
        if suffix != ".bin":
            return []
    if suffix in {".zip", ".7z"}:
        extensions, playstation = archive_contents(file)
        distinctive = extensions - {".bin", ".zip", ".7z", ".cue", ".img", ".iso", ".pbp"}
        identified = set().union(*(systems_for(ext) for ext in distinctive))
        if playstation:
            identified.add("PS")
        return sorted(identified)
    return sorted(systems_for(suffix))


def systems_for(suffix):
    return {platform for platform, extensions in FORMATS.items()
            if platform != "ROMS" and suffix in extensions}


def accepts_selection(file, platform):
    suffix = file.suffix.lower()
    return (suffix in FORMATS[platform] or platform == "PS" and suffix in PACKAGED
            or suffix == ".7z" and ".zip" in FORMATS[platform])


def title_for(file):
    title = re.sub(r"\s*\((?:USA|Europe|Japan|World|Brazil|En|Rev [^)]+)\)", "", file.stem, flags=re.I)
    return title.strip() or file.stem


def default_rows(platform, file):
    name, title = file.name, title_for(file)
    return (f"{name},{title},{title}".encode(),
            f"{platform}/{name}|{title}|{title.upper()}|{title}|{title.upper()}".encode())


def local_art(file, source=None, platform=None):
    name = file.stem.casefold() + ".png"
    paths = [file.parent, file.parent / "IMAGES"]
    if source and platform:
        paths.insert(0, source / platform / "IMAGES")
    for folder in paths:
        if folder.is_dir():
            for entry in folder.iterdir():
                if entry.name.casefold() == name and entry.is_file() and valid_art(read(entry)):
                    return entry
    return None


def valid_art(data):
    if not 33 <= len(data) <= ART_LIMIT or data[:16] != b"\x89PNG\r\n\x1a\n\0\0\0\x0dIHDR":
        return False
    width, height = struct.unpack_from(">II", data, 16)
    return 0 < width <= 2048 and 0 < height <= 2048


ART_KINDS = (("Named_Boxarts", "capa"), ("Named_Titles", "tela de título"), ("Named_Snaps", "captura de tela"))
ART_CACHE = Path(os.getenv("LOCALAPPDATA", Path.home())) / "SF3500 Jogos" / "Cache"
INDEX_TTL = 30 * 24 * 3600
ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9",
         "xi": "11", "xii": "12", "xiii": "13", "xiv": "14", "xv": "15", "xvi": "16"}  # "x" sozinho fica de fora (Mega Man X)
REGIONS = ("usa", "world", "europe", "brazil", "japan")
TAGS = re.compile(r"[(\[]([^)\]]*)[)\]]")
_memory = {}


def art_key(title):
    """Chave de comparação sem região, pontuação, acentos e artigos, e os números do título."""
    text = unicodedata.normalize("NFKD", TAGS.sub(" ", title)).encode("ascii", "ignore").decode().lower()
    words = [ROMAN.get(word, word) for word in re.findall(r"[a-z0-9]+", text) if word != "the"]
    return "".join(words), [word for word in words if word.isdigit()]


def art_tags(title):
    return {tag.strip().casefold() for group in TAGS.findall(title) for tag in group.split(",")}


def build_lookup(names):
    lookup = {}
    for name in names:
        key, digits = art_key(name)
        if key:
            lookup.setdefault(key, (digits, []))[1].append(name)
    return lookup


def match_art_name(title, lookup):
    """Nome do índice que mais se parece com o título, ou None. Números diferentes (VII x VIII) nunca casam."""
    key, digits = art_key(title)
    if not key:
        return None
    group = lookup.get(key)
    if group is None:
        close = difflib.get_close_matches(key, lookup, n=5, cutoff=0.86)
        nested = [other for other in lookup if min(len(other), len(key)) >= 5
                  and (other.startswith(key) or key.startswith(other))
                  and min(len(other), len(key)) / max(len(other), len(key)) >= 0.6]
        group = next((lookup[other] for other in (*close, *nested) if lookup[other][0] == digits), None)
        if group is None:
            return None
    wanted = art_tags(title)

    def score(name):
        tags = art_tags(name)
        region = next((len(REGIONS) - REGIONS.index(tag) for tag in tags if tag in REGIONS), 0)
        return 10 * len(tags & wanted) + region - 0.1 * len(tags - wanted)
    return max(group[1], key=score)


def _github_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": "SF3500-Gerenciador"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def _cached(name, load, empty):
    """Resultado de `load` guardado em memória e em disco por 30 dias; usa o cache vencido se estiver sem internet."""
    if name in _memory:
        return _memory[name]
    path = ART_CACHE / (name + ".json")
    stale = None
    try:
        stale = json.loads(path.read_text("utf-8"))
        if time.time() - path.stat().st_mtime < INDEX_TTL:
            _memory[name] = stale
            return stale
    except (OSError, ValueError):
        pass
    try:
        data = load()
    except urllib.error.HTTPError:  # limite de consultas do GitHub, repositório ausente etc.
        data = stale if stale is not None else empty
    except (OSError, urllib.error.URLError) as error:
        if stale is None:
            raise NetworkDown from error
        data = stale
    else:
        try:
            ART_CACHE.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass
    _memory[name] = data
    return data


def art_lookup(platform, kind):
    repo = CATALOG[platform].replace(" ", "_")
    base = f"https://api.github.com/repos/libretro-thumbnails/{urllib.parse.quote(repo, safe='')}/git/trees/"
    cache = ("lookup", repo, kind)
    if cache not in _memory:
        folders = _cached(f"{repo}-raiz", lambda: {entry["path"]: entry["sha"] for entry in _github_json(base + "master")["tree"]
                                                    if entry["type"] == "tree"}, {})
        names = []
        if kind in folders:
            names = _cached(f"{repo}-{kind}", lambda: [entry["path"][:-4] for entry in _github_json(base + folders[kind])["tree"]
                                                       if entry["type"] == "blob" and entry["path"].lower().endswith(".png")], [])
        _memory[cache] = build_lookup(names)
    return _memory[cache]


def download_art(platform, kind, name):
    folder = urllib.parse.quote(CATALOG[platform].replace(" ", "_"), safe="")
    for _ in range(4):
        url = (f"https://raw.githubusercontent.com/libretro-thumbnails/{folder}/master/{kind}/"
               f"{urllib.parse.quote(name + '.png', safe='')}")
        try:
            with urllib.request.urlopen(url, timeout=8) as response:
                data = response.read(ART_LIMIT + 1)
        except urllib.error.HTTPError:
            return None
        except (OSError, urllib.error.URLError) as error:
            raise NetworkDown from error
        if len(data) > 512 or not data.lower().endswith(b".png"):
            return data if valid_art(data) else None
        # Muitos arquivos do libretro são links simbólicos do Git: o conteúdo é o caminho do arquivo real.
        parts = PurePosixPath(data.decode("utf-8", "replace").strip()).parts
        if not parts or any(part in ("", "/") for part in parts[-1:]):
            return None
        if len(parts) > 1 and parts[-2] in {entry[0] for entry in ART_KINDS}:
            kind = parts[-2]
        name = parts[-1][:-4]
    return None


def fetch_art(platform, file):
    """Procura a imagem do jogo em ordem de preferência. Retorna (PNG, aviso) ou None.

    1. capa com o nome exato; 2. capa de um nome parecido (outra região, "The", pontuação, algarismos romanos);
    3. e 4. os mesmos passos para a tela de título; 5. e 6. idem para uma captura de tela do jogo.
    O aviso é None apenas quando a capa exata foi encontrada.
    """
    if platform not in CATALOG:
        return None
    exact = re.sub(r'[&*/:`<>?\\|]', "_", file.stem)
    for kind, label in ART_KINDS:
        data = download_art(platform, kind, exact)
        if data:
            return data, None if kind == ART_KINDS[0][0] else f"Sem capa · usada {label} · {file.name}"
        match = match_art_name(file.stem, art_lookup(platform, kind))
        if match and match != exact:
            data = download_art(platform, kind, match)
            if data:
                return data, f"Imagem aproximada ({label}) · {file.name} → {match}"
    return None


def update_lists(plan, projected, source=None):
    root = plan.root
    original = read(root / INDEX)
    backup_index = rows(read(source / INDEX), b"|") if source else {}
    overall = rows(original, b"|")
    for platform, files in projected.items():
        if platform == "ROMS":
            continue
        csv_path = f"{platform}/FILELIST.CSV"
        current = read(root / csv_path)
        backup = read(source / csv_path) if source else b""
        existing = rows(current, b",")
        old = rows(backup, b",")
        valid_keys = {f"{platform.casefold()}/{name}" for name in files}
        overall = {name: line for name, line in overall.items()
                   if not name.startswith(platform.casefold() + "/") or name in valid_keys}
        entries = []
        order = dict.fromkeys([*existing, *old, *files])
        for filename in order:
            if filename not in files:
                continue
            file = files[filename]
            global_key = f"{platform.casefold()}/{filename}"
            csv_row, idx_row = default_rows(platform, file)
            entries.append(existing.get(filename, old.get(filename, csv_row)))
            overall.setdefault(global_key, backup_index.get(global_key, idx_row))
        plan.add(csv_path, "Índice", encode_rows(entries, current or backup, csv=True), replace=True)
    plan.add(INDEX, "Índice", encode_rows(overall.values(), original or (read(source / INDEX) if source else b"")),
             replace=True)


def restoration(source, root, platforms, replace_saves=False):
    source, root = validate_card(source), validate_card(root)
    if source == root or source.is_relative_to(root) or root.is_relative_to(source):
        raise ValueError("Selecione pastas independentes para o backup e o cartão.")
    plan = Plan(root)
    available = {platform: roms(root / platform, platform) for platform in FORMATS}
    affected = {}
    for platform in platforms:
        files = roms(source / platform, platform)
        if not files:
            continue
        current = available[platform]
        affected[platform] = current
        for name, file in files.items():
            plan.add(f"{platform}/{file.name}", "Jogo", file)
            if platform == "PS" and current.get(name, file) == file and file.suffix.lower() == ".img":
                cue = file.with_suffix(".cue")
                if cue.is_file():
                    plan.add(f"PS/{cue.name}", "Faixas de PS1", cue)
            current.setdefault(name, file)
        images = source / platform / "IMAGES"
        stems = {file.stem.casefold() for file in files.values()}
        if images.is_dir():
            for art in images.iterdir():
                if art.is_file() and art.suffix.lower() == ".png" and art.stem.casefold() in stems:
                    plan.add(f"{platform}/IMAGES/{art.name}", "Capa", art)
    for folder in SAVES:
        for file in (source / folder).rglob("*"):
            if file.is_file():
                plan.add(file.relative_to(source).as_posix(), "Save", file, replace=replace_saves)
    if affected:
        update_lists(plan, affected, source)
    valid = {f"{p.casefold()}/{name}" for p, files in available.items() for name in files}
    for rel in HISTORY:
        old, current = read(source / rel), read(root / rel)
        if old:
            entries = rows(current, b"|")
            for name, line in rows(old, b"|").items():
                if name in valid:
                    entries.setdefault(name, line)
            plan.add(rel, "Favoritos e recentes", encode_rows(entries.values(), current or old), replace=True)
    return plan


class GameIndex:
    """Jogos do cartão e já escolhidos na importação, por tamanho: só os de mesmo tamanho têm o conteúdo comparado."""

    def __init__(self, root):
        self.root, self.sizes, self.hashes = root, None, {}

    def load(self):
        if self.sizes is None:
            self.sizes = {}
            for platform in FORMATS:
                for file in roms(self.root / platform, platform).values():
                    try:
                        self.sizes.setdefault(file.stat().st_size, []).append((platform, file, False))
                    except OSError:
                        pass
        return self.sizes

    def add(self, platform, file):
        self.load().setdefault(file.stat().st_size, []).append((platform, file, True))

    def _hash(self, file):
        name = str(file)
        if name not in self.hashes:
            self.hashes[name] = digest(file)
        return self.hashes[name]

    def find(self, game):
        """Local de um jogo com o mesmo conteúdo, ou None."""
        candidates = self.load().get(game.stat().st_size, ())
        if not candidates:
            return None
        wanted = self._hash(game)
        for platform, file, chosen in candidates:
            try:
                if self._hash(file) == wanted:
                    return f"{platform}/{file.name}" + (" (nesta seleção)" if chosen else "")
            except OSError:
                continue
        return None


def ensure_work_space(plan, original, platform, factor):
    try:
        need = estimate_game(original, platform, FORMATS[platform]) * factor
    except Exception:
        return
    free = shutil.disk_usage(plan.work.name).free
    if need + 64 * 2**20 > free:
        raise ValueError(f"Espaço insuficiente no PC para preparar {original.name}. Necessário: cerca de "
                         f"{byte_label(need)}. Livre: {byte_label(free)}. Importe menos jogos por vez.")


def import_games(root, selected, progress=lambda message: None):
    root = validate_card(root)
    plan = Plan(root)
    projected = {}
    pending = set()
    discs = set()
    offline = False
    games = GameIndex(root)
    for index, (original, platform, art, download) in enumerate(selected):
        def report(label, fraction):
            progress(Progress("Preparação", f"{label} · jogo {index + 1}/{len(selected)}",
                              original.name, index + fraction, len(selected), fraction))

        def prepare_progress(label, fraction):
            report(label, fraction * 0.85)

        report("Conferindo arquivo", 0)
        game, cue, disc_source = original, None, None
        item = Plan(root)
        stage = None
        try:
            if platform not in FORMATS:
                raise ValueError(f"Plataforma inválida: {platform}")
            if platform == "PS" and game.suffix.lower() in PACKAGED:
                disc_source = ps_input_key(game)
                if disc_source in discs:
                    progress(ItemStatus(str(original), "Repetido"))
                    report("Arquivo já incluído", 1)
                    continue
                if plan.work is None:
                    plan.work = TemporaryDirectory(prefix="sf3500-importacao-")
                stage = Path(plan.work.name) / str(index)
                stage.mkdir()
                ensure_work_space(plan, game, platform, 2 if game.suffix.lower() in {".zip", ".7z"} else 1)
                report("Preparando disco de PS1", 0)
                disc = prepare_ps(disc_source, stage, prepare_progress)
                game, cue = disc.image, disc.cue
                item.notes.append(f"{game.name} · {disc.note}")
            elif game.suffix.lower() in {".zip", ".7z"}:
                if is_7z(game):
                    if plan.work is None:
                        plan.work = TemporaryDirectory(prefix="sf3500-importacao-")
                    stage = Path(plan.work.name) / str(index)
                    stage.mkdir()
                    ensure_work_space(plan, game, platform, 1)
                    report("Extraindo ROM", 0)
                    game = prepare_seven_cartridge(game, stage, FORMATS[platform], prepare_progress)
                elif not zipfile.is_zipfile(game):
                    raise ValueError(f"{game.name} não contém um ZIP ou 7-Zip válido.")
            if not compatible(game, platform):
                raise ValueError(f"Formato incompatível com {platform}: {game.name}")
            current = projected.get(platform)
            if current is None:
                current = roms(root / platform, platform)
            name = game.name.casefold()
            key = (platform, name)
            if key in pending:
                raise ValueError(f"Nome repetido na seleção: {game.name}")
            if name in current and digest(game) != digest(current[name]):
                raise ValueError(f"Já existe um jogo diferente com o nome {game.name} no cartão.")
            if name not in current:
                twin = games.find(game)
                if twin:
                    plan.duplicates.append(f"{original.name} = {twin}")
                    plan.notes.append(f"Já existe com o mesmo conteúdo · {original.name} = {twin} · ignorado")
                    if stage is not None:
                        shutil.rmtree(stage, ignore_errors=True)
                    progress(ItemStatus(str(original), "Já no cartão"))
                    report("Jogo já existe", 1)
                    continue
            item.add(f"{platform}/{game.name}", "Jogo", game)
            if cue:
                companion = f"PS/{game.stem}.cue"
                previous = read(card_path(root, companion))
                if previous and previous != cue:
                    raise ValueError(f"Já existe um CUE diferente para {game.name}. Revise o disco antes de aplicar.")
                item.add(companion, "Faixas de PS1", cue, replace=True)
            if art is None and original != game:
                art = local_art(original) or local_art(original.with_name(game.name))
            if art is None and download and not offline:
                report("Buscando capa", 0.9)
                try:
                    found = fetch_art(platform, game)
                except NetworkDown:
                    offline = True
                    item.notes.append("Sem conexão com a internet · capas online ignoradas no restante da seleção")
                else:
                    if found:
                        art, note = found
                        if note:
                            item.notes.append(note)
            if art is None:
                item.notes.append(f"Sem capa encontrada · {game.name}")
            else:
                item.add(f"{platform}/IMAGES/{game.stem}.png", "Capa", art)
        except (OSError, ValueError, zipfile.BadZipFile, zlib.error, lzma.LZMAError,
                ArchiveError, PasswordRequired, AbsolutePathError, NotImplementedError, RuntimeError) as error:
            if isinstance(error, OSError) and error.errno == errno.ENOSPC:
                plan.close()
                raise
            issue = ItemFailure(str(original), str(error).strip() or type(error).__name__)
            plan.failures.append(issue)
            plan.notes.append(f"Erro · {original.name} · {issue.reason}")
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)
            progress(issue)
            report("Jogo ignorado após erro", 1)
            continue

        progress(ItemStatus(str(original), "Preparado" if any(change.kind == "Jogo" for change in item.changes)
                            else "Já no cartão"))
        plan.changes.extend(item.changes)
        plan.notes.extend(item.notes)
        current[name] = game
        projected[platform] = current
        pending.add(key)
        games.add(platform, game)
        if disc_source is not None:
            discs.add(disc_source)
        report("Jogo preparado", 1)
    if projected:
        update_lists(plan, projected)
    return plan


def digest(path, advance=None):
    with path.open("rb") as stream:
        if advance is None:
            return hashlib.file_digest(stream, "sha256").hexdigest()
        checksum = hashlib.sha256()
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            checksum.update(block)
            advance(len(block))
        return checksum.hexdigest()


def identity(root):
    boot = digest(root / "CUBEGM/RKGAME")
    if root == Path(root.anchor):
        import ctypes
        serial = ctypes.c_ulong()
        if not ctypes.windll.kernel32.GetVolumeInformationW(str(root), None, 0, ctypes.byref(serial),
                                                            None, None, None, 0):
            raise OSError("O Windows não conseguiu identificar o volume.")
        return f"{root}|{serial.value}|{boot}"
    return f"{root}|{boot}"


def save_log(log_path, log):
    temporary = log_path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(log, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(log_path)


def rollback(root, log_path, progress=lambda message: None, expected_token=None):
    root = validate_card(root)
    log = json.loads(log_path.read_text(encoding="utf-8"))
    if identity(root) != log["card"]:
        raise ValueError("O registro pertence a outro cartão ou a outra pasta.")
    if not re.fullmatch(r"[0-9a-f]{32}", log["token"]) or (expected_token is not None and log["token"] != expected_token):
        raise ValueError("O registro da operação mudou.")
    journal = log_path.with_name("arquivos.jsonl")
    steps = journal.read_bytes().splitlines(keepends=True) if journal.exists() else []
    for line in reversed(steps):
        if not line.endswith(b"\n"):
            continue  # Uma linha incompleta precede qualquer escrita no cartão.
        step = json.loads(line)
        dest = card_path(root, step["path"])
        stage = dest.with_name(f".sf3500-{log['token']}.tmp")
        if stage.is_file():
            stage.unlink()
        before = digest(dest) if dest.is_file() else None
        if before not in (step["before_hash"], step["after_hash"]):
            raise ValueError(f"O arquivo foi modificado depois da operação: {step['path']}")
        if before != step["before_hash"]:
            progress(f"Recuperando {step['path']}")
            if step["before_hash"] is None:
                dest.unlink()
            else:
                original = card_path(log_path.parent / "originais", step["path"])
                if digest(original) != step["before_hash"]:
                    raise ValueError(f"O backup foi alterado: {step['path']}")
                shutil.copyfile(original, stage)
                stage.replace(dest)
    log["state"] = "desfeito"
    save_log(log_path, log)


def apply_plan(plan, backup_base, progress=lambda message: None):
    root = validate_card(plan.root)
    backup_base = Path(backup_base).resolve()
    if backup_base.anchor == root.anchor and root == Path(root.anchor):
        raise ValueError("A pasta de backup precisa ficar fora do cartão.")
    if backup_base.is_relative_to(root):
        raise ValueError("A pasta de backup precisa ficar fora do cartão.")
    if not plan.changes:
        raise ValueError("Nenhuma alteração para aplicar.")
    required, free = planned_space(plan)
    if required > free:
        raise ValueError(f"Espaço insuficiente no cartão. Necessário: {byte_label(required)}. "
                         f"Livre: {byte_label(free)}. Faltam {byte_label(required - free)}.")
    sizes = [change.size for change in plan.changes]
    total = sum(max(size * 2, 1) for size in sizes)
    completed = 0
    backup_base.mkdir(parents=True, exist_ok=True)
    if sum(max(change.previous_size, 0) for change in plan.changes) > shutil.disk_usage(backup_base).free:
        raise ValueError("O PC está sem espaço para o backup dos arquivos substituídos.")
    token = uuid4().hex
    folder = backup_base / (datetime.now().strftime("%Y%m%d-%H%M%S-") + token[:8])
    folder.mkdir()
    log_path = folder / "operacao.json"
    log = {"token": token, "card": identity(root), "state": "em andamento"}
    save_log(log_path, log)
    stage = None
    try:
        for number, (change, size) in enumerate(zip(plan.changes, sizes), 1):
            item_work = max(size * 2, 1)
            item_done = 0

            def report(label, amount=0):
                nonlocal item_done
                item_done += amount
                progress(Progress("Cartão", f"{label} · arquivo {number}/{len(plan.changes)}",
                                  PurePosixPath(change.path).name,
                                  completed + item_done, total, item_done / item_work))

            dest = card_path(root, change.path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            old = dest.stat() if dest.exists() else None
            if (old.st_size if old else -1, old.st_mtime_ns if old else -1) != (change.previous_size, change.previous_mtime):
                raise ValueError(f"O destino mudou após a revisão: {change.path}")
            before = None
            if old is not None:
                saved = card_path(folder / "originais", change.path)
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dest, saved)
                before = digest(saved)
                if digest(dest) != before:
                    raise OSError(f"Falha no backup de {change.path}")
            content = change.content
            stage = dest.with_name(f".sf3500-{token}.tmp")
            checksum = hashlib.sha256()
            # Uma única leitura da origem: grava no arquivo temporário e calcula o hash ao mesmo tempo.
            with stage.open("xb") as target:
                if isinstance(content, Path):
                    with content.open("rb") as source:
                        for block in iter(lambda: source.read(4 * 1024 * 1024), b""):
                            checksum.update(block)
                            target.write(block)
                            report("Gravando no cartão", len(block))
                else:
                    checksum.update(content)
                    target.write(content)
                    report("Gravando no cartão", size)
                target.flush()
                os.fsync(target.fileno())
            after = checksum.hexdigest()
            if digest(stage, lambda amount: report("Verificando no cartão", amount)) != after:
                raise OSError(f"Falha ao verificar {change.path}")
            step = {"path": change.path, "before_hash": before, "after_hash": after}
            with log_path.with_name("arquivos.jsonl").open("ab") as journal:
                journal.write(json.dumps(step, ensure_ascii=False).encode("utf-8") + b"\n")
                journal.flush()
                os.fsync(journal.fileno())
            stage.replace(dest)
            stage = None
            report("Arquivo conferido", item_work - item_done)
        if stage is not None:
            stage.unlink(missing_ok=True)
            completed += item_work
        log["state"] = "verificado"
        save_log(log_path, log)
    except Exception as error:
        try:
            rollback(root, log_path, progress, expected_token=token)
        except Exception as failure:
            raise RuntimeError(f"{error}\nRecuperação pendente: {failure}\nRegistro: {log_path}") from error
        raise RuntimeError(f"{error}\nOs arquivos alterados foram recuperados.\nRegistro: {log_path}") from error
    return log_path
