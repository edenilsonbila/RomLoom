"""Ferramentas do cartão SF3500: discos removíveis, imagem de backup, formatação FAT32 e base do sistema.

As operações em disco bruto exigem administrador e rodam em um processo auxiliar elevado
(`gerenciador.py --cartao-admin ...`). Todas aceitam um arquivo no lugar do disco, o que permite testá-las
sem tocar em um cartão real.
"""
import base64
import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass
from datetime import datetime
import errno
import gzip
import hashlib
import json
import mmap
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time

from biblioteca import (FORMATS, Plan, Progress, allocated, apply_plan, byte_label, card_space, compatible, roms,
                        update_lists, validate_card)

SECTOR = 512
CLUSTER = 32768       # unidade de alocação exigida pelo SF3500
ALIGN = 8192          # início da partição: 4 MiB, alinhado ao bloco de apagamento dos cartões
RESERVED = 32
CHUNK = 4 * 1024 * 1024
MAX_DISK = 1024 ** 4
BUSES = {"USB", "SD", "MMC"}
IGNORED = {"system volume information", "$recycle.bin"}


class Cancelled(Exception):
    pass


def _quiet(update):
    pass


def _never():
    return False


def _step(progress, phase, label, item, done, total, item_fraction=None):
    total = max(total, 1)
    done = min(done, total)
    progress(Progress(phase, label, item, done, total, done / total if item_fraction is None else item_fraction))


# ---------------------------------------------------------------- discos

def _powershell(script):
    script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ErrorActionPreference='Stop';" + script
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                          capture_output=True, text=True, encoding="utf-8", creationflags=0x08000000, timeout=180)
    if done.returncode:
        raise OSError((done.stderr or done.stdout).strip() or "O PowerShell não conseguiu concluir a operação.")
    return done.stdout


LIST_SCRIPT = """
$r = @(Get-Disk | ForEach-Object {
  $n = $_.Number
  [pscustomobject]@{ number = $n; name = [string]$_.FriendlyName; size = [int64]$_.Size; bus = [string]$_.BusType
    style = [string]$_.PartitionStyle; system = [bool]($_.IsSystem -or $_.IsBoot)
    letters = @(Get-Partition -DiskNumber $n -ErrorAction SilentlyContinue | Where-Object DriveLetter |
                ForEach-Object { [string]$_.DriveLetter }) }
})
ConvertTo-Json -InputObject $r -Compress -Depth 4
"""


@dataclass(frozen=True)
class Disk:
    number: int
    name: str
    size: int
    bus: str
    style: str
    system: bool
    letters: tuple

    @property
    def removable(self):
        return self.bus.upper() in BUSES and not self.system and 0 < self.size <= MAX_DISK

    @property
    def label(self):
        letters = ", ".join(f"{letter}:" for letter in self.letters) or "sem letra"
        return f"Disco {self.number} · {self.name} · {byte_label(self.size)} · {self.style} · {letters}"


def list_disks(only_removable=True):
    if os.name != "nt":
        return []
    data = json.loads(_powershell(LIST_SCRIPT).strip() or "[]")
    disks = [Disk(int(d["number"]), d["name"].strip(), int(d["size"]), d["bus"], d["style"], bool(d["system"]),
                  tuple(d["letters"] or ())) for d in data]
    return [disk for disk in disks if disk.removable] if only_removable else disks


def check_disk(number, size):
    """Trava de segurança: só aceita o mesmo cartão removível que o usuário confirmou."""
    for disk in list_disks(False):
        if disk.number == number:
            if not disk.removable:
                raise ValueError(f"O disco {number} não é um cartão removível. Operação bloqueada por segurança.")
            if disk.size != size:
                raise ValueError("O tamanho do disco mudou desde a confirmação. Selecione o cartão novamente.")
            return disk
    raise ValueError("O disco selecionado não foi encontrado. Reconecte o cartão.")


def device_path(number):
    return rf"\\.\PhysicalDrive{int(number)}"


def prepare_disk(number):
    """Remove as partições para que o Windows libere a escrita direta no disco."""
    number = int(number)
    _powershell(f"try {{ Set-Disk -Number {number} -IsReadOnly $false }} catch {{}}\n"
                f"try {{ Clear-Disk -Number {number} -RemoveData -RemoveOEM -Confirm:$false }} catch {{\n"
                f"  if (@(Get-Partition -DiskNumber {number} -ErrorAction SilentlyContinue).Count -gt 0) {{ throw }} }}")


def finish_disk(number):
    """Pede ao Windows que releia o disco e devolve a letra da unidade (vazia se não montou)."""
    number = int(number)
    out = _powershell(
        f"Update-Disk -Number {number}\n"
        f"$end = (Get-Date).AddSeconds(20)\n"
        f"do {{ $p = Get-Partition -DiskNumber {number} -ErrorAction SilentlyContinue | Select-Object -First 1\n"
        f"     if ($p -and $p.DriveLetter) {{ break }}; Start-Sleep -Seconds 1 }} while ((Get-Date) -lt $end)\n"
        f"if ($p -and -not $p.DriveLetter) {{ try {{ $p | Add-PartitionAccessPath -AssignDriveLetter\n"
        f"  $p = Get-Partition -DiskNumber {number} | Select-Object -First 1 }} catch {{}} }}\n"
        f"if ($p -and $p.DriveLetter) {{ [string]$p.DriveLetter }}")
    return out.strip()[:1]


# ---------------------------------------------------------------- leitura e escrita bruta

def _read_exact(stream, size):
    parts, got = [], 0
    while got < size:
        block = stream.read(size - got)
        if not block:
            break
        parts.append(block)
        got += len(block)
    return b"".join(parts)


def _write_all(stream, data):
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if not written:
            raise OSError("O disco recusou a gravação.")
        view = view[written:]


def _flush(stream):
    stream.flush()
    try:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):   # em arquivos comuns o fsync só atrasa
            os.fsync(stream.fileno())
    except OSError:
        pass


def _open_image(path, mode, compressed):
    return gzip.open(path, mode, compresslevel=1) if compressed else open(path, mode)


def _image_hash(path, compressed, progress, phase, total):
    checksum, done = hashlib.sha256(), 0
    with _open_image(path, "rb", compressed) as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            checksum.update(block)
            done += len(block)
            _step(progress, phase, "Conferindo a imagem", Path(path).name, done, total)
    return checksum.hexdigest(), done


def backup_image(device, size, image, progress=_quiet, cancelled=_never):
    """Copia o disco inteiro para um arquivo .img (ou .img.gz), confere e grava o SHA-256 ao lado."""
    image = Path(image)
    if size <= 0 or size % SECTOR:
        raise ValueError("Tamanho de disco inválido.")
    if image.exists():
        raise ValueError("Já existe um arquivo com esse nome. Escolha outro nome para a imagem.")
    compressed = image.suffix.lower() == ".gz"
    if not compressed and shutil.disk_usage(image.parent).free < size + CHUNK:
        raise ValueError(f"Falta espaço para a imagem ({byte_label(size)}). Escolha outra pasta ou use .img.gz.")
    partial = image.with_name(image.name + ".parcial")
    sha = hashlib.sha256()
    try:
        with open(device, "rb", buffering=0) as source, _open_image(partial, "wb", compressed) as target:
            done = 0
            while done < size:
                if cancelled():
                    raise Cancelled()
                want = min(CHUNK, size - done)
                try:
                    block = _read_exact(source, want)
                except OSError as error:
                    raise OSError(f"Falha de leitura do cartão perto de {byte_label(done)}: {error}") from error
                if len(block) != want:
                    raise OSError(f"O cartão parou de responder perto de {byte_label(done)}.")
                sha.update(block)
                target.write(block)
                done += want
                _step(progress, "Imagem do cartão", f"Lendo o cartão · {byte_label(done)} de {byte_label(size)}",
                      image.name, done, size)
            if not compressed:
                _flush(target)
        check, count = _image_hash(partial, compressed, progress, "Conferindo a imagem", size)
        if count != size or check != sha.hexdigest():
            raise OSError("A imagem gravada não confere com o cartão.")
        partial.replace(image)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    name = image.name[:-3] if compressed else image.name
    image.with_name(image.name + ".sha256").write_text(f"{sha.hexdigest()} *{name}\n", encoding="utf-8")
    return sha.hexdigest()


def _sidecar_hash(image):
    try:
        text = Path(str(image) + ".sha256").read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.match(r"([0-9a-f]{64})\b", text.strip().lower())
    return found.group(1) if found else None


def restore_image(image, device, size, progress=_quiet, cancelled=_never):
    """Grava uma imagem no disco e confere lendo de volta. Apaga todo o conteúdo do disco."""
    image = Path(image)
    if not image.is_file():
        raise ValueError("Arquivo de imagem não encontrado.")
    compressed = image.suffix.lower() == ".gz"
    if not compressed and (image.stat().st_size % SECTOR or image.stat().st_size > size):
        raise ValueError("A imagem é inválida ou maior que o cartão.")
    expected = _sidecar_hash(image)
    if expected:
        found, _ = _image_hash(image, compressed, progress, "Conferindo a imagem", image.stat().st_size)
        if found != expected:
            raise ValueError("A imagem está corrompida (SHA-256 não confere). Nada foi gravado.")
    sha, done = hashlib.sha256(), 0
    with _open_image(image, "rb", compressed) as source, open(device, "r+b", buffering=0) as disk:
        disk.seek(0)
        for block in iter(lambda: source.read(CHUNK), b""):
            if cancelled():
                raise Cancelled()
            if len(block) % SECTOR:
                raise ValueError("Imagem inválida: o tamanho não é múltiplo de 512 bytes.")
            if done + len(block) > size:
                raise ValueError("A imagem é maior que o cartão.")
            _write_all(disk, block)
            sha.update(block)
            done += len(block)
            _step(progress, "Restaurando", f"Gravando no cartão · {byte_label(done)}", image.name, done, size)
        _flush(disk)
    check, offset = hashlib.sha256(), 0
    with open(device, "rb", buffering=0) as disk:
        while offset < done:
            want = min(CHUNK, done - offset)
            block = _read_exact(disk, want)
            if len(block) != want:
                raise OSError("Falha ao reler o cartão para conferência.")
            check.update(block)
            offset += want
            _step(progress, "Conferindo o cartão", f"Relendo o cartão · {byte_label(offset)}", image.name, offset, done)
    if check.digest() != sha.digest():
        raise OSError("O cartão não confere com a imagem após a gravação. O cartão pode estar com defeito.")
    return sha.hexdigest()


# ---------------------------------------------------------------- formatação FAT32

def fat32_layout(total_sectors, cluster=CLUSTER, start=ALIGN):
    spc = cluster // SECTOR
    if cluster % SECTOR or spc not in (1, 2, 4, 8, 16, 32, 64, 128):
        raise ValueError("Tamanho de cluster inválido.")
    part = total_sectors - start
    if start < 1 or part <= 0 or total_sectors >= 2 ** 32:
        raise ValueError("O disco está fora dos limites suportados (MBR, até 2 TiB).")
    fat = 1
    while True:
        clusters = (part - RESERVED - 2 * fat) // spc
        need = -(-(clusters + 2) * 4 // SECTOR)
        while (RESERVED + 2 * need) % spc:      # a área de dados começa alinhada ao cluster
            need += 1
        if need <= fat:
            break
        fat = need
    if clusters < 65525:
        raise ValueError(f"O cartão é pequeno demais para clusters de {cluster // 1024} KB "
                         f"(mínimo de {byte_label(65525 * cluster)}).")
    if clusters > 0x0FFFFFF5:
        raise ValueError("Cartão grande demais para FAT32 com esse tamanho de cluster.")
    return {"spc": spc, "start": start, "part": part, "fat": fat, "clusters": clusters,
            "data": RESERVED + 2 * fat}


def _label_bytes(label):
    label = label.upper()
    if not re.fullmatch(r"[A-Z0-9 _\-]{0,11}", label):
        raise ValueError("O rótulo aceita até 11 letras, números, espaço, _ ou -.")
    return label.ljust(11).encode("ascii") if label.strip() else b"NO NAME    "


def _chs(lba):
    cylinder, rest = divmod(lba, 255 * 63)
    if cylinder > 1023:
        return b"\xfe\xff\xff"
    head, sector = divmod(rest, 63)
    return bytes([head, (sector + 1) | (cylinder >> 8) << 6, cylinder & 255])


def format_fat32(device, total_sectors, label="SF3500", cluster=CLUSTER, start=ALIGN,
                 progress=_quiet, cancelled=_never):
    """Grava MBR e um sistema FAT32 vazio no disco todo. Não apaga a área de dados (como o fat32format)."""
    layout = fat32_layout(total_sectors, cluster, start)
    name = _label_bytes(label)
    spc, part, fat, clusters = layout["spc"], layout["part"], layout["fat"], layout["clusters"]
    now = datetime.now()
    stamp_time = now.hour << 11 | now.minute << 5 | now.second // 2
    stamp_date = (now.year - 1980) << 9 | now.month << 5 | now.day
    volume_id = int.from_bytes(os.urandom(4), "little")

    boot = bytearray(SECTOR)
    boot[0:3] = b"\xeb\x58\x90"
    boot[3:11] = b"MSWIN4.1"
    struct.pack_into("<HBHBHHBHHHII", boot, 11, SECTOR, spc, RESERVED, 2, 0, 0, 0xF8, 0, 63, 255, start, part)
    struct.pack_into("<IHHIHH", boot, 36, fat, 0, 0, 2, 1, 6)
    boot[64], boot[66] = 0x80, 0x29
    struct.pack_into("<I", boot, 67, volume_id)
    boot[71:82] = name
    boot[82:90] = b"FAT32   "
    boot[90:94] = b"\xfa\xf4\xeb\xfd"           # não inicializável: desliga e fica parado
    boot[510:512] = b"\x55\xaa"
    extra = bytearray(SECTOR)
    extra[508:512] = b"\x00\x00\x55\xaa"
    info = bytearray(SECTOR)
    struct.pack_into("<I", info, 0, 0x41615252)
    struct.pack_into("<IIII", info, 484, 0x61417272, clusters - 1, 3, 0)
    info[508:512] = b"\x00\x00\x55\xaa"
    first_fat = bytearray(SECTOR)
    struct.pack_into("<III", first_fat, 0, 0x0FFFFFF8, 0xFFFFFFFF, 0x0FFFFFFF)
    root = bytearray(SECTOR)
    if name != b"NO NAME    ":
        root[0:11] = name
        root[11] = 0x08
        struct.pack_into("<HHHHHHHH", root, 12, 0, 0, stamp_date, stamp_date, 0, stamp_time, stamp_date, 0)

    mbr = bytearray(SECTOR)
    mbr[440:444] = os.urandom(4)
    mbr[446:462] = struct.pack("<B3sB3sII", 0, _chs(start), 0x0C, _chs(total_sectors - 1), start, part)
    mbr[510:512] = b"\x55\xaa"

    fat_start = start + RESERVED
    data_start = start + layout["data"]
    zeros = [(1, start - 1), (start, RESERVED), (fat_start, 2 * fat), (data_start, spc)]
    writes = [(0, bytes(mbr)), (start, bytes(boot)), (start + 1, bytes(info)), (start + 2, bytes(extra)),
              (start + 6, bytes(boot)), (start + 7, bytes(info)), (start + 8, bytes(extra)),
              (fat_start, bytes(first_fat)), (fat_start + fat, bytes(first_fat)), (data_start, bytes(root))]
    total = sum(count for _, count in zeros) + len(writes)
    done = 0

    def report(label_text):
        _step(progress, "Formatando", label_text, f"FAT32 · clusters de {cluster // 1024} KB", done, total)

    with open(device, "r+b", buffering=0) as disk:
        for lba, count in zeros:
            for offset in range(0, count, 2048):
                if cancelled():
                    raise Cancelled()
                amount = min(2048, count - offset)
                disk.seek((lba + offset) * SECTOR)
                _write_all(disk, bytes(amount * SECTOR))
                done += amount
                report("Limpando as áreas do sistema de arquivos")
        for lba, data in writes:
            disk.seek(lba * SECTOR)
            _write_all(disk, data)
            done += 1
            report("Gravando MBR, setor de boot e tabelas FAT")
        _flush(disk)
    with open(device, "rb", buffering=0) as disk:
        for lba, data in writes:
            disk.seek(lba * SECTOR)
            if _read_exact(disk, SECTOR) != data:
                raise OSError("A formatação não confere ao reler o cartão. O cartão pode estar com defeito.")
        written = {lba for lba, _ in writes}
        for lba, count in zeros:
            for offset in range(0, count, 2048):
                amount = min(2048, count - offset)
                disk.seek((lba + offset) * SECTOR)
                block = _read_exact(disk, amount * SECTOR)
                if len(block) != amount * SECTOR or any(
                        block[i * SECTOR:(i + 1) * SECTOR].count(0) != SECTOR
                        for i in range(amount) if lba + offset + i not in written):
                    raise OSError("A formatação não confere ao reler o cartão. O cartão pode estar com defeito.")
    layout["volume_id"] = volume_id
    return layout


# ---------------------------------------------------------------- processo auxiliar com administrador

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]


def _launch_elevated(arguments):
    shell, kernel = ctypes.WinDLL("shell32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    shell.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    shell.ShellExecuteExW.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    folder = Path(sys.executable).parent
    if not getattr(sys, "frozen", False):
        script = Path(__file__).with_name("gerenciador.py")
        arguments, folder = f'"{script}" {arguments}', script.parent
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x40                      # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb, info.lpFile, info.lpParameters, info.lpDirectory = "runas", sys.executable, arguments, str(folder)
    info.nShow = 0
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        raise PermissionError("A permissão de administrador foi negada." if error == 1223
                              else f"Não foi possível iniciar o processo de administrador (erro {error}).")
    return info.hProcess, kernel


def _drain(path, position, progress):
    try:
        with open(path, "rb") as stream:
            stream.seek(position)
            data = stream.read()
    except OSError:
        return position
    end = data.rfind(b"\n") + 1
    for line in data[:end].splitlines():
        try:
            item = json.loads(line)
            progress(item["text"] if "text" in item else Progress(**item))
        except (ValueError, TypeError, KeyError):
            pass
    return position + end


def _execute(job, progress, cancelled):
    number, size = int(job["disk"]), int(job["size"])
    check_disk(number, size)
    device, letter = device_path(number), ""
    for step in job["steps"]:
        if step["op"] == "backup":
            backup_image(device, size, _safe_image(step["image"]), progress, cancelled)
        elif step["op"] == "restore":
            prepare_disk(number)
            restore_image(_safe_image(step["image"], must_exist=True), device, size, progress, cancelled)
            letter = finish_disk(number)
        elif step["op"] == "format":
            prepare_disk(number)
            format_fat32(device, size // SECTOR, step.get("label") or "SF3500", progress=progress, cancelled=cancelled)
            letter = finish_disk(number)
        else:
            raise ValueError("Operação desconhecida.")
    return {"ok": True, "letter": letter}


def _safe_image(path, must_exist=False):
    """O processo elevado só grava imagens .img/.gz fora das pastas do sistema."""
    image = Path(path).resolve()
    if image.suffix.lower() not in (".img", ".gz"):
        raise ValueError("A imagem precisa ter a extensão .img ou .img.gz.")
    for variable in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        protected = os.environ.get(variable)
        if protected and image.is_relative_to(Path(protected).resolve()):
            raise ValueError("Escolha uma pasta de usuário para a imagem.")
    if must_exist and not image.is_file():
        raise ValueError("Arquivo de imagem não encontrado.")
    return image


def run_elevated(disk, steps, progress=_quiet, cancelled=_never):
    """Executa os passos (backup, format, restore) com administrador e devolve {'ok', 'letter'}."""
    job = {"disk": disk.number, "size": disk.size, "steps": steps}
    if is_admin():
        return _execute(job, progress, cancelled)
    work = Path(tempfile.mkdtemp(prefix="sf3500-"))
    job.update(progress=str(work / "progresso.jsonl"), cancel=str(work / "cancelar"), result=str(work / "resultado.json"))
    encoded = base64.urlsafe_b64encode(json.dumps(job).encode("utf-8")).decode("ascii")
    try:
        handle, kernel = _launch_elevated("--cartao-admin " + encoded)
        position, asked = 0, False
        while True:
            finished = kernel.WaitForSingleObject(handle, 250) == 0
            position = _drain(job["progress"], position, progress)
            if cancelled() and not asked:
                Path(job["cancel"]).write_text("1")
                asked = True
            if finished:
                break
        kernel.CloseHandle(handle)
        try:
            result = json.loads(Path(job["result"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = {"ok": False, "error": "O processo de administrador terminou sem informar o resultado."}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not result.get("ok"):
        if result.get("cancelled"):
            raise Cancelled()
        raise OSError(result.get("error") or "Falha na operação com administrador.")
    return result


def helper_main(encoded):
    """Ponto de entrada do processo elevado (gerenciador.py --cartao-admin <job>)."""
    job = json.loads(base64.urlsafe_b64decode(encoded.encode("ascii")))
    paths = {key: Path(job[key]).resolve() for key in ("progress", "cancel", "result")}
    if len({path.parent for path in paths.values()}) != 1 or not next(iter(paths.values())).parent.name.startswith("sf3500-"):
        return 2
    last = [0.0]

    def report(update):
        now = time.monotonic()
        if isinstance(update, Progress):
            if now - last[0] < 0.15 and update.done < update.total:
                return
            line = asdict(update)
        else:
            line = {"text": str(update)}
        last[0] = now
        with open(paths["progress"], "a", encoding="utf-8") as stream:
            stream.write(json.dumps(line, ensure_ascii=False) + "\n")

    try:
        result = _execute(job, report, paths["cancel"].exists)
    except Cancelled:
        result = {"ok": False, "cancelled": True}
    except Exception as error:
        result = {"ok": False, "error": str(error)}
    paths["result"].write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return 0 if result.get("ok") else 1


# ---------------------------------------------------------------- validação do cartão

TEST_FOLDER = ".validacao-capacidade"
TEST_BLOCK = 1024 * 1024
TEST_FILE_BLOCKS = 128                  # cada arquivo de teste tem 128 MiB
TEST_MARGIN = 8 * TEST_BLOCK            # espaço deixado livre no fim do teste
TEST_SECTOR = 4096
MAX_BAD_BLOCKS = 64


def inspect_card(root):
    """Verificação rápida do cartão montado. Devolve [(nível, texto)] com nível "ok", "aviso" ou "erro"."""
    root = Path(root)
    if not root.is_dir():
        return [("erro", "A unidade do cartão não está acessível. Reconecte o cartão.")]
    found, name = [], ""
    if os.name == "nt":
        buffer = ctypes.create_unicode_buffer(64)
        if ctypes.windll.kernel32.GetVolumeInformationW(root.resolve().anchor, None, 0, None, None, None, buffer, 64):
            name = buffer.value
        if name.upper() == "FAT32":
            found.append(("ok", "Sistema de arquivos FAT32."))
        else:
            found.append(("erro", f"Sistema de arquivos {name or 'desconhecido'}: o console precisa de FAT32. "
                                  "Use a formatação desta aba."))
    free, cluster = card_space(root)
    total = shutil.disk_usage(root).total
    if cluster == CLUSTER:
        found.append(("ok", "Clusters de 32 KB, o tamanho exigido pelo SF3500."))
    else:
        found.append(("aviso", f"Clusters de {cluster // 1024} KB; o SF3500 exige 32 KB. Formate o cartão por esta aba."))
    found.append(("ok", f"Capacidade informada: {byte_label(total)} · livre: {byte_label(free)}."))
    if free < TEST_MARGIN:
        found.append(("aviso", "O cartão está praticamente cheio."))
    if (root / "CUBEGM" / "RKGAME").is_file():
        found.append(("ok", "Sistema do console (CUBEGM) presente."))
    else:
        found.append(("erro", "Arquivo CUBEGM/RKGAME ausente: o cartão não tem a base do sistema."))
    found.append(("ok", "Pasta ROOTFS presente.") if (root / "ROOTFS").is_dir()
                 else ("erro", "Pasta ROOTFS ausente: o cartão não tem a base do sistema."))
    probe = root / ".validacao-escrita.tmp"
    sample = os.urandom(64 * 1024)
    try:
        with open(probe, "wb") as stream:
            stream.write(sample)
            stream.flush()
            os.fsync(stream.fileno())
        same = probe.read_bytes() == sample
        found.append(("ok", "Gravação e leitura de teste funcionaram.") if same
                     else ("erro", "Os dados lidos diferem dos gravados. O cartão pode estar com defeito."))
    except OSError as error:
        found.append(("erro", f"Não foi possível gravar no cartão: {error}"))
    finally:
        probe.unlink(missing_ok=True)
    if (root / TEST_FOLDER).exists():
        found.append(("aviso", f"Sobrou a pasta {TEST_FOLDER} de um teste interrompido; ela pode ser apagada."))
    return found


def _pattern(base, index, salt):
    """Bloco de 1 MiB único: dados aleatórios fixos mais (sal, posição) no início de cada 4 KiB."""
    block = bytearray(base)
    per_block = TEST_BLOCK // TEST_SECTOR
    for sector in range(per_block):
        struct.pack_into("<QQ", block, sector * TEST_SECTOR, salt, index * per_block + sector)
    return bytes(block)


@dataclass
class CapacityReport:
    tested: int
    bad_blocks: int = 0
    bad_sectors: int = 0
    first_error: int | None = None
    wrapped: bool = False
    write_speed: float = 0.0      # bytes por segundo
    read_speed: float = 0.0

    @property
    def ok(self):
        return self.bad_blocks == 0

    def summary(self):
        if self.ok:
            speed = (f" Velocidade média: gravação {self.write_speed / 2**20:.1f} MiB/s, "
                     f"leitura {self.read_speed / 2**20:.1f} MiB/s.").replace(".", ",")
            return f"Aprovado: {byte_label(self.tested)} gravados e lidos de volta sem nenhum erro.{speed}"
        where = (f" O primeiro erro apareceu a {byte_label(self.first_error)} do início da área testada."
                 if self.first_error is not None else "")
        if self.wrapped:
            return ("Reprovado: provável cartão com capacidade falsa. Dados gravados em uma posição reapareceram em "
                    "outra, isto é, o cartão sobrescreve o que já guardou." + where +
                    " Não use este cartão para guardar jogos ou saves.")
        return (f"Reprovado: {self.bad_blocks} bloco(s) de 1 MiB voltaram diferentes do que foi gravado." + where +
                " O cartão está com defeito, desgastado ou mal encaixado: troque o cartão ou o leitor.")


class _Reader:
    """Leitura sem o cache do Windows, para o teste ler do cartão e não da memória."""

    def __init__(self, path):
        self.handle = self.stream = self.memory = self.buffer = None
        if os.name == "nt":
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateFileW.restype = ctypes.c_void_p
            kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                           wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
            kernel.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x20000000, None)   # NO_BUFFERING
            if handle not in (None, ctypes.c_void_p(-1).value):
                self.kernel, self.handle = kernel, handle
                self.memory = mmap.mmap(-1, TEST_BLOCK)      # página alinhada, exigida pela leitura direta
                self.buffer = (ctypes.c_char * TEST_BLOCK).from_buffer(self.memory)
                return
        self.stream = open(path, "rb", buffering=0)

    def read(self, size):
        if self.stream is not None:
            return _read_exact(self.stream, size)
        got = wintypes.DWORD()
        if not self.kernel.ReadFile(self.handle, ctypes.addressof(self.buffer), size, ctypes.byref(got), None):
            raise OSError("Falha de leitura do cartão.")
        return self.memory[:got.value]

    def close(self):
        if self.stream is not None:
            self.stream.close()
        if self.handle is not None:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
            self.buffer = None
            try:
                self.memory.close()
            except BufferError:
                pass


def _fill_capacity(folder, limit, salt, base, progress, cancelled):
    """Grava blocos únicos até quase encher o cartão. Devolve (blocos gravados, segundos)."""
    free = shutil.disk_usage(folder).free - TEST_MARGIN
    total = (min(free, limit) if limit else free) // TEST_BLOCK
    if total < 1:
        raise ValueError("Não há espaço livre suficiente para o teste. Libere espaço no cartão.")
    written, number, started = 0, 0, time.monotonic()
    try:
        while written < total:
            with open(folder / f"bloco-{number:05d}.bin", "wb", buffering=0) as stream:
                for _ in range(min(TEST_FILE_BLOCKS, total - written)):
                    if cancelled():
                        raise Cancelled()
                    _write_all(stream, _pattern(base, written, salt))
                    written += 1
                    if written % 4 == 0 or written == total:
                        _step(progress, "Gravando dados de teste",
                              f"Gravando · {byte_label(written * TEST_BLOCK)} de {byte_label(total * TEST_BLOCK)}",
                              "Teste de capacidade", written, total)
                os.fsync(stream.fileno())
            number += 1
    except OSError as error:
        if error.errno != errno.ENOSPC:
            raise
    return written, max(time.monotonic() - started, 0.001)


def _inspect_block(report, data, expected, index, salt):
    report.bad_blocks += 1
    per_block = TEST_BLOCK // TEST_SECTOR
    for sector in range(per_block):
        start = sector * TEST_SECTOR
        got = data[start:start + TEST_SECTOR]
        if got == expected[start:start + TEST_SECTOR]:
            continue
        report.bad_sectors += 1
        if report.first_error is None:
            report.first_error = index * TEST_BLOCK + start
        if len(got) >= 16:
            found_salt, position = struct.unpack_from("<QQ", got)
            if found_salt == salt and position != index * per_block + sector:
                report.wrapped = True       # um bloco válido, mas de outra posição: o cartão repete o espaço


def _verify_capacity(folder, blocks, salt, base, progress, cancelled):
    """Lê de volta os blocos gravados e compara com o esperado."""
    report = CapacityReport(blocks * TEST_BLOCK)
    reader = None
    try:
        for index in range(blocks):
            if cancelled():
                raise Cancelled()
            if index % TEST_FILE_BLOCKS == 0:
                if reader is not None:
                    reader.close()
                    reader = None
                try:
                    reader = _Reader(folder / f"bloco-{index // TEST_FILE_BLOCKS:05d}.bin")
                except OSError:
                    reader = None
            try:
                data = reader.read(TEST_BLOCK) if reader is not None else b""
            except OSError:
                data = b""
            expected = _pattern(base, index, salt)
            if data != expected:
                _inspect_block(report, data, expected, index, salt)
                if report.bad_blocks >= MAX_BAD_BLOCKS:
                    break
            if (index + 1) % 4 == 0 or index + 1 == blocks:
                _step(progress, "Conferindo o cartão",
                      f"Lendo de volta · {byte_label((index + 1) * TEST_BLOCK)} de {byte_label(blocks * TEST_BLOCK)}",
                      "Teste de capacidade", index + 1, blocks)
    finally:
        if reader is not None:
            reader.close()
    return report


def capacity_test(root, progress=_quiet, cancelled=_never, limit=None):
    """Teste estilo H2testw: grava dados únicos no espaço livre, lê de volta e apaga. Não mexe nos arquivos existentes."""
    root = Path(root)
    if not root.is_dir():
        raise ValueError("A unidade do cartão não está acessível.")
    folder = root / TEST_FOLDER
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir()
    salt = secrets.randbits(62)
    base = random.Random(salt).randbytes(TEST_BLOCK)
    try:
        written, seconds = _fill_capacity(folder, limit, salt, base, progress, cancelled)
        if written < 1:
            raise OSError("O cartão não aceitou a gravação dos dados de teste.")
        started = time.monotonic()
        report = _verify_capacity(folder, written, salt, base, progress, cancelled)
        report.write_speed = written * TEST_BLOCK / seconds
        report.read_speed = written * TEST_BLOCK / max(time.monotonic() - started, 0.001)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return report


# ---------------------------------------------------------------- base do sistema e listas

def _child(folder, name):
    try:
        return next((Path(folder) / entry for entry in os.listdir(folder) if entry.casefold() == name), None)
    except OSError:
        return None


def scan_base(base):
    """Confere a pasta da base e devolve (arquivos [(caminho, tamanho)], pastas), com o RKGAME por último."""
    base = Path(base)
    cube = _child(base, "cubegm")
    if not (cube and _child(cube, "rkgame") and _child(base, "rootfs")):
        raise ValueError("A pasta da base deve ter CUBEGM (com RKGAME) e ROOTFS na raiz.")
    files, folders = [], []
    for folder, subfolders, entries in os.walk(base):
        subfolders[:] = [name for name in subfolders if name.casefold() not in IGNORED]
        here = Path(folder).relative_to(base)
        folders.extend((here / name).as_posix() for name in subfolders)
        files.extend(((here / name).as_posix(), (Path(folder) / name).stat().st_size) for name in entries)
    files.sort(key=lambda item: item[0].casefold() == "cubegm/rkgame")   # só vira cartão válido no final
    return files, folders


def install_base(card, base, progress=_quiet, cancelled=_never):
    """Copia a base do sistema para um cartão vazio, conferindo cada arquivo. Devolve o número de arquivos."""
    card, base = Path(card), Path(base)
    files, folders = scan_base(base)
    if any(entry.casefold() not in IGNORED for entry in os.listdir(card)):
        raise ValueError("O cartão não está vazio. Instale a base apenas em um cartão recém-formatado.")
    free, cluster = card_space(card)
    needed = sum(allocated(size, cluster) for _, size in files) + len(folders) * cluster
    if needed > free:
        raise ValueError(f"A base precisa de {byte_label(needed)} e o cartão tem {byte_label(free)} livres.")
    total, done = max(sum(size for _, size in files) * 2, 1), 0
    for folder in sorted(folders):
        (card / folder).mkdir(parents=True, exist_ok=True)
    for number, (rel, size) in enumerate(files, 1):
        label = f"Instalando a base · arquivo {number}/{len(files)}"
        source, target = base / rel, card / rel
        sha, copied = hashlib.sha256(), 0
        with source.open("rb") as origin, target.open("wb") as output:
            for block in iter(lambda: origin.read(CHUNK), b""):
                if cancelled():
                    raise Cancelled()
                sha.update(block)
                output.write(block)
                copied += len(block)
                done += len(block)
                _step(progress, "Base do sistema", label, rel, done, total, copied / (2 * max(size, 1)))
            _flush(output)
        check, verified = hashlib.sha256(), 0
        with target.open("rb") as written:
            for block in iter(lambda: written.read(CHUNK), b""):
                check.update(block)
                verified += len(block)
                done += len(block)
                _step(progress, "Base do sistema", label, rel, done, total, 0.5 + verified / (2 * max(size, 1)))
        if copied != size or verified != size or check.digest() != sha.digest():
            raise OSError(f"Falha ao gravar {rel}. O cartão pode estar com defeito.")
    return len(files)


def sync_lists(card, journals, progress=_quiet):
    """Equivale ao make-filelist.bat: inclui nas listas os jogos que estão nas pastas e remove os ausentes."""
    root = validate_card(card)
    projected = {}
    for platform in FORMATS:
        if platform != "ROMS":
            found = {name: file for name, file in roms(root / platform, platform).items() if compatible(file, platform)}
            if found:
                projected[platform] = found
    if not projected:
        return None
    plan = Plan(root)
    update_lists(plan, projected)
    return apply_plan(plan, journals, progress) if plan.changes else None
