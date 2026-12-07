"""Interface do gerenciador de ROMs e cartões de jogos."""
from collections import Counter
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import cartao
import tema
from biblioteca import (FORMATS, ItemFailure, ItemStatus, Progress, accepts_selection, allocated, apply_plan, byte_label,
                        candidates, card_space, eject_card, find_cards, import_games, local_art, planned_space,
                        resolve_platform, restoration, rollback, title_for, valid_art, validate_card)
from disco_ps1 import PACKAGED, estimate_game, ps_input_key

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
except ImportError:
    DND_FILES = TkinterDnD = None

APP_NAME = "RomLoom"
APP_TAGLINE = "Gerenciador de ROMs · importe, organize e valide cartões de jogos"
APP_DATA = Path(os.getenv("LOCALAPPDATA", Path.home())) / "SF3500 Jogos"   # nome mantido para não perder configurações e registros
JOURNALS = APP_DATA / "Operações"
SETTINGS = APP_DATA / "config.json"
GAME_EXTENSIONS = set().union(*FORMATS.values(), PACKAGED)
FOLDER_LIMIT = 3000
GIB = 1024 ** 3
TEST_SIZES = {"Todo o espaço livre (completo)": None, "1 GiB (rápido)": GIB, "4 GiB": 4 * GIB, "16 GiB": 16 * GIB}
DONE_STATES = {"Gravado", "Já no cartão", "Repetido"}
ROW_TAGS = {"Erro": "erro", "Gravado": "gravado", "Já no cartão": "existente", "Repetido": "existente",
            "Preparado": "preparado"}
LABELS = {
    "ATARI": "Atari", "FC": "NES / Famicom", "GB": "Game Boy", "GBA": "Game Boy Advance",
    "GBC": "Game Boy Color", "GG": "Game Gear", "MAME": "Arcade / MAME", "MD": "Mega Drive",
    "NGPC": "Neo Geo Pocket", "PCE": "PC Engine", "PS": "PlayStation", "SFC": "Super Nintendo",
    "SMS": "Master System", "WSC": "WonderSwan", "ROMS": "Jogos avulsos",
}


class Manager:
    def __init__(self, root):
        self.root = root
        root.title(f"{APP_NAME} · Gerenciador de ROMs")
        root.geometry("1120x860")
        root.minsize(940, 720)
        tema.apply(root)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.settings = self.load_settings()
        self.busy = False
        self.cancel = threading.Event()
        self.disks = []
        self.disks_loaded = False
        self.base = tk.StringVar(value=self.settings.get("base", ""))
        self.base_info = tk.StringVar()
        self.disk_name = tk.StringVar()
        self.volume = tk.StringVar(value="SF3500")
        self.events = queue.Queue()
        self.games = {}
        self.sizes = {}
        self.failures = {}
        self.states = {}
        self.counts = tk.StringVar()
        self.last_import = None
        self.card = tk.StringVar()
        self.source = tk.StringVar(value=self.saved_folder("backup"))
        self.status = tk.StringVar(value="Conecte o cartão do console; ele será detectado automaticamente.")
        self.online = tk.BooleanVar(value=bool(self.settings.get("online", True)))
        self.overwrite = tk.BooleanVar(value=False)
        page = ttk.Frame(root, padding=(22, 18, 22, 14))
        page.pack(fill="both", expand=True)
        self.make_header(page)
        tema.gradient_bar(page).pack(fill="x")
        bar = ttk.Frame(page, style="Card.TFrame", padding=(16, 10))
        bar.pack(fill="x", pady=(12, 0))
        self.path_picker(bar, "Cartão", self.card, extra=(("Detectar", self.detect_card),), card=True).pack(fill="x")
        self.tabs = ttk.Notebook(page)
        self.tabs.pack(fill="both", expand=True, pady=(12, 0))
        self.make_import_tab()
        self.make_restore_tab()
        self.make_card_tab()
        self.make_validation()
        self.card.trace_add("write", lambda *_: (self.refresh_space(), self.update_pill()))
        footer = ttk.Frame(page, style="Card.TFrame", padding=(16, 12))
        footer.pack(side="bottom", fill="x", pady=(12, 0), before=self.tabs)
        self.item_status = tk.StringVar(value="Arquivo atual")
        self.overall_status = tk.StringVar(value="Progresso geral")
        ttk.Label(footer, textvariable=self.status, wraplength=720, style="Card.TLabel",
                  font=(tema.FONT, 10, "bold")).grid(row=0, column=0, sticky="w")
        self.cancel_button = ttk.Button(footer, text="Cancelar", state="disabled", command=self.cancel_operation)
        self.cancel_button.grid(row=0, column=1, sticky="e", padx=(12, 0))
        ttk.Button(footer, text="Ejetar cartão", command=self.eject).grid(row=0, column=2, sticky="e", padx=(6, 0))
        ttk.Button(footer, text="Recuperar operação", command=self.recover).grid(row=0, column=3, sticky="e", padx=(6, 0))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.overall_status, style="CardMuted.TLabel").grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(9, 3))
        self.overall_bar = ttk.Progressbar(footer, maximum=100)
        self.overall_bar.grid(row=2, column=0, columnspan=4, sticky="ew")
        ttk.Label(footer, textvariable=self.item_status, wraplength=900, style="CardMuted.TLabel").grid(
            row=3, column=0, columnspan=4, sticky="w", pady=(7, 3))
        self.item_bar = ttk.Progressbar(footer, maximum=100, style="Cyan.Horizontal.TProgressbar")
        self.item_bar.grid(row=4, column=0, columnspan=4, sticky="ew")
        if DND_FILES:
            root.drop_target_register(DND_FILES)
            root.dnd_bind("<<Drop>>", self.dropped)
        saved = self.saved_folder("card")
        if saved:
            self.card.set(saved)
        self.update_pill()
        self.watch_card()

    def make_header(self, page):
        header = ttk.Frame(page, style="Card.TFrame", padding=(22, 16))
        header.pack(fill="x")
        brand = ttk.Frame(header, style="Card.TFrame")
        brand.pack(side="left")
        name = ttk.Frame(brand, style="Card.TFrame")
        name.pack(anchor="w")
        ttk.Label(name, text=APP_NAME[:3], style="Brand.TLabel").pack(side="left")
        ttk.Label(name, text=APP_NAME[3:], style="BrandAccent.TLabel").pack(side="left")
        ttk.Label(brand, text=APP_TAGLINE, style="CardMuted.TLabel").pack(anchor="w")
        self.pill = ttk.Label(header, style="PillOff.TLabel", padding=(16, 8))
        self.pill.pack(side="right")

    def update_pill(self):
        card = self.card.get()
        if card:
            self.pill.configure(text=f"●  Cartão conectado · {card}", style="PillOn.TLabel")
        else:
            self.pill.configure(text="○  Nenhum cartão conectado", style="PillOff.TLabel")

    @staticmethod
    def load_settings():
        try:
            data = json.loads(SETTINGS.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def saved_folder(self, name):
        folder = self.settings.get(name)
        try:
            if isinstance(folder, str) and (Path(folder) / "CUBEGM/RKGAME").is_file():
                return folder
        except OSError:
            pass
        return ""

    def save_settings(self):
        data = {"backup": self.source.get(), "online": self.online.get(), "base": self.base.get(),
                "card": self.card.get() or self.settings.get("card", "")}
        try:
            SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def watch_card(self):
        """Seleciona o cartão assim que ele é conectado e avisa quando ele some."""
        if not self.busy:
            current = self.card.get()
            try:
                gone = bool(current) and not (Path(current) / "CUBEGM/RKGAME").exists()
            except OSError:
                gone = True
            if gone:
                self.card.set("")
                self.status.set("Cartão removido. Conecte-o novamente para continuar.")
            elif not current:
                cards = find_cards()
                if len(cards) == 1:
                    self.card.set(str(cards[0]))
                    self.status.set(f"Cartão detectado em {cards[0]}.")
        self.root.after(3000, self.watch_card)

    def detect_card(self):
        if self.busy:
            return
        cards = find_cards()
        if not cards:
            messagebox.showinfo("Cartão", "Nenhum cartão compatível encontrado. Conecte o cartão ou escolha a pasta manualmente.")
        elif len(cards) == 1:
            self.card.set(str(cards[0]))
        else:
            menu = tk.Menu(self.root, tearoff=0)
            for card in cards:
                menu.add_command(label=str(card), command=lambda card=card: self.card.set(str(card)))
            menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def eject(self):
        if self.busy:
            return
        if not self.card.get():
            messagebox.showinfo("Ejetar", "Nenhum cartão selecionado.")
            return
        card = Path(self.card.get())

        def ejected(done):
            if done:
                self.card.set("")
                self.status.set("Cartão ejetado. Pode retirá-lo com segurança.")
            else:
                self.status.set("Não foi possível ejetar o cartão.")
                messagebox.showwarning("Ejetar", "O Windows não liberou a unidade. Feche janelas que a estejam usando "
                                                 "ou ejete pela bandeja do sistema.")
        self.run("Ejetando o cartão…", lambda _: eject_card(card), ejected)

    def path_picker(self, parent, label, variable, extra=(), card=False):
        row = ttk.Frame(parent, style="Card.TFrame" if card else "TFrame")
        ttk.Label(row, text=label, width=10, style="CardMuted.TLabel" if card else "Muted.TLabel").pack(side="left")
        ttk.Entry(row, textvariable=variable, state="readonly").pack(side="left", expand=True, fill="x", padx=(4, 8))

        def choose():
            if not self.busy:
                path = filedialog.askdirectory(parent=self.root, mustexist=True)
                if path:
                    try:
                        validate_card(path)
                    except (ValueError, OSError) as error:
                        messagebox.showwarning(label, str(error))
                        return
                    variable.set(str(Path(path)))
        ttk.Button(row, text="Selecionar pasta", command=choose).pack(side="right")
        for text, command in extra:
            ttk.Button(row, text=text, command=command).pack(side="right", padx=(0, 6))
        return row

    def make_restore_tab(self):
        pane = ttk.Frame(self.tabs, padding=16)
        self.tabs.add(pane, text="Restaurar biblioteca")
        self.path_picker(pane, "Backup", self.source).pack(fill="x")
        ttk.Label(pane, text="Plataformas a restaurar").pack(anchor="w", pady=(14, 6))
        options = ttk.Frame(pane)
        options.pack(anchor="w")
        self.platforms = {}
        for i, platform in enumerate(FORMATS):
            selected = self.platforms[platform] = tk.BooleanVar(value=True)
            ttk.Checkbutton(options, text=LABELS[platform], variable=selected).grid(
                row=i // 4, column=i % 4, sticky="w", padx=(0, 22), pady=3)
        ttk.Checkbutton(pane, text="Substituir saves conflitantes após salvar uma cópia no PC",
                        variable=self.overwrite).pack(anchor="w", pady=(12, 2))
        ttk.Label(pane, text="A restauração inclui os saves, favoritos, recentes e capas do backup.").pack(anchor="w")
        ttk.Button(pane, text="Revisar restauração", command=self.review_restore).pack(anchor="e", pady=(16, 0))

    def make_card_tab(self):
        pane = ttk.Frame(self.tabs, padding=16)
        self.tabs.add(pane, text="Cart\u00e3o SF3500")
        ttk.Label(pane, wraplength=880, justify="left", text=(
            "O cart\u00e3o que vem no SF3500 costuma estar corrompido (aparece como RAW no Windows). Esta aba formata o "
            "cart\u00e3o em FAT32 com clusters de 32 KB, como o console exige, e instala a base do sistema (vers\u00e3o 1.1b) "
            "numa \u00fanica opera\u00e7\u00e3o. O Windows pedir\u00e1 permiss\u00e3o de administrador.")).pack(anchor="w")
        row = ttk.Frame(pane)
        row.pack(fill="x", pady=(14, 4))
        ttk.Label(row, text="Cart\u00e3o", width=10).pack(side="left")
        self.disk_box = ttk.Combobox(row, textvariable=self.disk_name, state="readonly")
        self.disk_box.pack(side="left", expand=True, fill="x", padx=(4, 8))
        ttk.Button(row, text="Atualizar", command=self.refresh_disks).pack(side="right")
        row = ttk.Frame(pane)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text="Base 1.1b", width=10).pack(side="left")
        ttk.Entry(row, textvariable=self.base, state="readonly").pack(side="left", expand=True, fill="x", padx=(4, 8))
        ttk.Button(row, text="Selecionar pasta", command=self.choose_base).pack(side="right")
        ttk.Label(pane, textvariable=self.base_info, style="Muted.TLabel").pack(anchor="w")
        row = ttk.Frame(pane)
        row.pack(fill="x", pady=(10, 4))
        ttk.Label(row, text="Nome", width=10).pack(side="left")
        ttk.Entry(row, textvariable=self.volume, width=16).pack(side="left", padx=4)
        ttk.Button(pane, text="Reparar cart\u00e3o: imagem de seguran\u00e7a, formatar e instalar a base",
                   command=self.repair_card, style="Accent.TButton").pack(anchor="w", pady=(12, 8))
        more = ttk.LabelFrame(pane, text="Etapas separadas", padding=10)
        more.pack(fill="x", pady=(6, 0))
        for text, command in (("Criar imagem do cart\u00e3o", self.make_image), ("Restaurar imagem", self.restore_image),
                              ("S\u00f3 formatar", self.format_only), ("Instalar base (cart\u00e3o vazio)", self.install_only),
                              ("Atualizar listas de jogos", self.sync_card_lists)):
            ttk.Button(more, text=text, command=command).pack(side="left", padx=(0, 8))
        ttk.Label(pane, wraplength=880, justify="left", style="Muted.TLabel", text=(
            "Depois de copiar jogos por qualquer meio, \"Atualizar listas de jogos\" faz o mesmo que o make-filelist.bat "
            "(requer o cart\u00e3o selecionado no topo). Se o cart\u00e3o tiver defeito de f\u00e1brica, a grava\u00e7\u00e3o e a "
            "confer\u00eancia acusam erro em vez de seguir adiante.")).pack(anchor="w", pady=(12, 0))
        self.base_info.set("Escolha a pasta com os arquivos da vers\u00e3o 1.1b (cont\u00e9m CUBEGM e ROOTFS).")
        if self.base.get():
            self.check_base(self.base.get(), quiet=True)
        self.tabs.bind("<<NotebookTabChanged>>", self.tab_changed)

    def tab_changed(self, _event):
        if not self.disks_loaded and not self.busy and self.tabs.select() == str(self.tabs.tabs()[2]):
            self.refresh_disks()

    def refresh_disks(self):
        if self.busy:
            return
        self.disks_loaded = True

        def loaded(disks):
            self.disks = disks
            self.disk_box.configure(values=[disk.label for disk in disks])
            if disks:
                self.disk_name.set(disks[0].label)
                self.status.set(f"{len(disks)} cart\u00e3o(\u00f5es) encontrado(s)." if len(disks) > 1 else "Cart\u00e3o encontrado.")
            else:
                self.disk_name.set("")
                self.status.set("Nenhum cart\u00e3o remov\u00edvel encontrado. Conecte o leitor e use Atualizar.")

        self.run("Procurando cart\u00f5es\u2026", lambda _: cartao.list_disks(), loaded)

    def selected_disk(self):
        for disk in self.disks:
            if disk.label == self.disk_name.get():
                return disk
        messagebox.showwarning("Cart\u00e3o", "Escolha o cart\u00e3o na lista. Use Atualizar se ele n\u00e3o aparecer.")
        return None

    def check_base(self, folder, quiet=False):
        try:
            files, _ = cartao.scan_base(folder)
        except (ValueError, OSError) as error:
            self.base_info.set(str(error))
            if not quiet:
                messagebox.showwarning("Base do sistema", str(error))
            return False
        self.base_info.set(f"Base v\u00e1lida: {len(files)} arquivos, {byte_label(sum(size for _, size in files))}.")
        return True

    def choose_base(self):
        if self.busy:
            return
        folder = filedialog.askdirectory(parent=self.root, mustexist=True, title="Pasta da base (vers\u00e3o 1.1b)")
        if folder and self.check_base(folder):
            self.base.set(str(Path(folder)))

    def confirm_erase(self, disk, action):
        answer = simpledialog.askstring(
            "Confirmar", f"{action}\n\n{disk.label}\n\nTODO o conte\u00fado deste disco ser\u00e1 apagado. Confira se \u00e9 o "
            f"cart\u00e3o certo.\nPara continuar, digite o n\u00famero do disco ({disk.number}):", parent=self.root)
        return (answer or "").strip() == str(disk.number)

    def volume_label(self):
        label = self.volume.get().strip() or "SF3500"
        try:
            cartao._label_bytes(label)
        except ValueError as error:
            messagebox.showwarning("Nome do cart\u00e3o", str(error))
            return None
        return label

    def ask_image_target(self):
        from datetime import date
        return filedialog.asksaveasfilename(
            parent=self.root, title="Salvar a imagem do cart\u00e3o", defaultextension=".img",
            initialfile=f"SF3500-original-{date.today():%Y%m%d}.img",
            filetypes=[("Imagem de disco", "*.img"), ("Imagem compactada", "*.img.gz")])

    def after_card_change(self, result):
        letter = result.get("letter") if isinstance(result, dict) else ""
        if letter:
            root = Path(f"{letter}:\\")
            try:
                validate_card(root)
                self.card.set(str(root))
            except (ValueError, OSError):
                pass
        self.root.after(300, self.refresh_disks)

    def repair_card(self):
        if self.busy:
            return
        disk, label = self.selected_disk(), self.volume_label()
        base = self.base.get()
        if not disk or not label:
            return
        if not base or not self.check_base(base):
            return
        steps = []
        choice = messagebox.askyesnocancel(
            "Imagem de seguran\u00e7a", "Criar antes uma imagem do cart\u00e3o atual?\n\nRecomendado: guarda uma c\u00f3pia "
            "bruta do cart\u00e3o original (mesmo ileg\u00edvel) para restaurar depois. Ocupa o tamanho total do cart\u00e3o "
            "(use .img.gz para compactar).")
        if choice is None:
            return
        if choice:
            image = self.ask_image_target()
            if not image:
                return
            steps.append({"op": "backup", "image": image})
        if not self.confirm_erase(disk, "Formatar em FAT32 (clusters de 32 KB) e instalar a base."):
            return
        steps.append({"op": "format", "label": label})

        def work(progress):
            result = cartao.run_elevated(disk, steps, progress, self.cancel.is_set)
            if not result.get("letter"):
                raise OSError("O Windows n\u00e3o montou o cart\u00e3o formatado. Desconecte e conecte o cart\u00e3o e use "
                              "\"Instalar base (cart\u00e3o vazio)\".")
            progress("Instalando a base do sistema\u2026")
            cartao.install_base(Path(f"{result['letter']}:\\"), base, progress, self.cancel.is_set)
            return result

        def done(result):
            self.after_card_change(result)
            messagebox.showinfo("Cart\u00e3o pronto", f"Cart\u00e3o formatado e base instalada em {result['letter']}:.\n"
                                "Agora use a aba \"Adicionar jogos\". Ejete o cart\u00e3o antes de retir\u00e1-lo.")

        self.run("Preparando o cart\u00e3o\u2026", work, done, cancellable=True)

    def make_image(self):
        if self.busy:
            return
        disk = self.selected_disk()
        image = disk and self.ask_image_target()
        if not image:
            return

        def done(_):
            messagebox.showinfo("Imagem criada", f"Imagem salva e conferida:\n{image}\n\nO SHA-256 est\u00e1 no arquivo .sha256 ao lado.")

        self.run("Criando a imagem do cart\u00e3o\u2026", lambda progress: cartao.run_elevated(
            disk, [{"op": "backup", "image": image}], progress, self.cancel.is_set), done, cancellable=True)

    def restore_image(self):
        if self.busy:
            return
        disk = self.selected_disk()
        if not disk:
            return
        image = filedialog.askopenfilename(parent=self.root, title="Imagem a restaurar",
                                           filetypes=[("Imagem de disco", "*.img *.gz")])
        if not image or not self.confirm_erase(disk, "Restaurar a imagem escolhida."):
            return
        self.run("Restaurando a imagem\u2026", lambda progress: cartao.run_elevated(
            disk, [{"op": "restore", "image": image}], progress, self.cancel.is_set),
            lambda result: (self.after_card_change(result), messagebox.showinfo("Restaura\u00e7\u00e3o", "Imagem gravada e conferida.")),
            cancellable=True)

    def format_only(self):
        if self.busy:
            return
        disk, label = self.selected_disk(), self.volume_label()
        if not disk or not label or not self.confirm_erase(disk, "Formatar em FAT32 (clusters de 32 KB)."):
            return
        self.run("Formatando o cart\u00e3o\u2026", lambda progress: cartao.run_elevated(
            disk, [{"op": "format", "label": label}], progress, self.cancel.is_set),
            lambda result: (self.after_card_change(result), messagebox.showinfo("Formata\u00e7\u00e3o", "Cart\u00e3o formatado.")),
            cancellable=True)

    def install_only(self):
        if self.busy:
            return
        disk, base = self.selected_disk(), self.base.get()
        if not disk:
            return
        if not base or not self.check_base(base):
            messagebox.showwarning("Base do sistema", "Selecione a pasta da base v\u00e1lida.")
            return
        if not disk.letters:
            messagebox.showwarning("Cart\u00e3o", "O cart\u00e3o n\u00e3o tem letra de unidade. Formate-o primeiro.")
            return
        root = Path(f"{disk.letters[0]}:\\")
        if not messagebox.askyesno("Instalar base", f"Copiar a base para {root}?\nO cart\u00e3o precisa estar vazio."):
            return
        self.run("Instalando a base do sistema\u2026", lambda progress: cartao.install_base(root, base, progress, self.cancel.is_set),
                 lambda _: (self.after_card_change({"letter": disk.letters[0]}),
                            messagebox.showinfo("Base instalada", "Base do sistema instalada e conferida.")),
                 cancellable=True)

    def sync_card_lists(self):
        if self.busy:
            return
        if not self.card.get():
            messagebox.showwarning("Listas", "Selecione o cart\u00e3o no topo da janela.")
            return
        card = Path(self.card.get())
        self.run("Atualizando as listas de jogos\u2026", lambda progress: cartao.sync_lists(card, JOURNALS, progress),
                 lambda journal: messagebox.showinfo("Listas", "As listas j\u00e1 estavam atualizadas." if journal is None
                                                     else "Listas de jogos atualizadas."))

    def make_validation(self):
        pane = ttk.Frame(self.tabs, padding=16)
        self.tabs.add(pane, text="Validar cartão")
        box = pane
        ttk.Label(box, wraplength=880, justify="left", style="Muted.TLabel", text=(
            "Usa o cartão selecionado no topo. A verificação rápida confere formato, clusters e estrutura. O teste de "
            "capacidade grava dados no espaço livre, lê tudo de volta e apaga o teste: acusa cartão falsificado "
            "(capacidade maior que a real) e setores defeituosos. Seus jogos não são alterados.")).pack(anchor="w")
        row = ttk.Frame(box)
        row.pack(fill="x", pady=(10, 8))
        ttk.Button(row, text="Verificação rápida", command=self.quick_check).pack(side="left")
        ttk.Button(row, text="Teste de capacidade", style="Accent.TButton", command=self.capacity_check).pack(
            side="left", padx=8)
        ttk.Label(row, text="Quantidade a testar", style="Muted.TLabel").pack(side="left", padx=(14, 6))
        self.test_size = ttk.Combobox(row, values=list(TEST_SIZES), state="readonly", width=28)
        self.test_size.current(0)
        self.test_size.pack(side="left")
        self.report = tk.Text(box, height=6, wrap="word", state="disabled", relief="flat", borderwidth=0,
                              highlightthickness=0, background=tema.SURFACE, foreground=tema.TEXT, padx=14, pady=10,
                              font=(tema.FONT, 10))
        self.report.pack(fill="both", expand=True)
        for tag, color in (("ok", tema.GOOD), ("aviso", tema.WARN), ("erro", tema.BAD), ("titulo", tema.CYAN)):
            self.report.tag_configure(tag, foreground=color)
        self.report.tag_configure("titulo", font=(tema.FONT, 10, "bold"))
        self.show_report([("titulo", "Nenhuma validação executada ainda.")])

    def show_report(self, lines):
        symbols = {"ok": "✔  ", "aviso": "▲  ", "erro": "✖  ", "titulo": ""}
        self.report.configure(state="normal")
        self.report.delete("1.0", "end")
        for tag, text in lines:
            self.report.insert("end", symbols[tag] + text + "\n", tag)
        self.report.configure(state="disabled")

    def validation_target(self):
        if self.busy:
            return None
        if not self.card.get():
            messagebox.showwarning("Validação", "Selecione o cartão no topo da janela.")
            return None
        return Path(self.card.get())

    def quick_check(self):
        card = self.validation_target()
        if card is None:
            return

        def done(findings):
            self.show_report([("titulo", f"Verificação rápida · {card}"), *findings])
            problems = sum(level == "erro" for level, _ in findings)
            self.status.set("Verificação concluída sem problemas." if not problems
                            else f"Verificação concluída: {problems} problema(s) encontrado(s).")

        self.run("Verificando o cartão…", lambda _: cartao.inspect_card(card), done)

    def capacity_check(self):
        card = self.validation_target()
        if card is None:
            return
        limit = TEST_SIZES[self.test_size.get()]
        amount = "todo o espaço livre" if limit is None else byte_label(limit)
        if not messagebox.askyesno(
                "Teste de capacidade",
                f"O teste grava até {amount} em uma pasta temporária do cartão, lê tudo de volta e apaga. Seus jogos "
                "não são alterados.\n\nNo teste completo de cartões grandes isso pode levar de dezenas de minutos a "
                "horas. Continuar?"):
            return

        def done(report):
            self.show_report([("titulo", f"Teste de capacidade · {card}"),
                              ("ok" if report.ok else "erro", report.summary())])
            (messagebox.showinfo if report.ok else messagebox.showerror)("Teste de capacidade", report.summary())

        self.run("Testando a capacidade do cartão…",
                 lambda progress: cartao.capacity_test(card, progress, self.cancel.is_set, limit), done,
                 cancellable=True, cancel_text="Teste cancelado. Os arquivos de teste foram apagados do cartão.")

    def make_import_tab(self):
        pane = ttk.Frame(self.tabs, padding=16)
        self.tabs.add(pane, text="Adicionar jogos")
        actions = ttk.Frame(pane)
        actions.pack(fill="x", pady=(0, 10))
        ttk.Button(actions, text="Selecionar arquivos", command=self.choose_games).pack(side="left")
        ttk.Button(actions, text="Adicionar pasta", command=self.choose_folder).pack(side="left", padx=6)
        ttk.Button(actions, text="Remover da seleção", command=self.remove_games).pack(side="left")
        ttk.Button(actions, text="Escolher capa PNG", command=self.choose_art).pack(side="left", padx=6)
        ttk.Button(actions, text="Limpar concluídos", command=self.clear_done).pack(side="left")
        ttk.Checkbutton(actions, text="Buscar capas online", variable=self.online).pack(side="right")
        table = ttk.Frame(pane)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("title", "file", "system", "size", "art", "status"),
                                 show="headings", height=8, selectmode="extended")
        for column, label, width in (("title", "Título", 170), ("file", "Arquivo", 210),
                                     ("system", "Plataforma", 160), ("size", "Tamanho", 80),
                                     ("art", "Capa", 55), ("status", "Situação", 100)):
            self.tree.heading(column, text=label)
            self.tree.column(column, width=width)
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.tag_configure("erro", foreground=tema.BAD)
        self.tree.tag_configure("gravado", foreground=tema.GOOD)
        self.tree.tag_configure("existente", foreground=tema.MUTED)
        self.tree.tag_configure("preparado", foreground=tema.WARN)
        self.tree.bind("<Double-1>", self.show_item_error)
        self.tree.bind("<Delete>", lambda _: self.remove_games())
        self.tree.bind("<Control-a>", lambda _: (self.tree.selection_set(self.tree.get_children()), "break")[1])
        hint = "Arraste arquivos ou pastas para esta janela, ou use os botões acima." if DND_FILES else \
            "Use \"Adicionar pasta\" para incluir uma pasta inteira de uma vez."
        ttk.Label(pane, text=hint, style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        ttk.Label(pane, textvariable=self.counts, style="Muted.TLabel").pack(anchor="w")
        bottom = ttk.Frame(pane)
        bottom.pack(fill="x", pady=(10, 0))
        ttk.Label(bottom, text="Plataforma das linhas selecionadas").pack(side="left")
        self.system = ttk.Combobox(bottom, values=list(LABELS.values()), state="readonly", width=24)
        self.system.pack(side="left", padx=8)
        self.system.bind("<<ComboboxSelected>>", self.set_platform)
        ttk.Button(bottom, text="Revisar e importar", style="Accent.TButton",
                   command=lambda: self.review_import(direct=True)).pack(side="right")
        ttk.Button(bottom, text="Só revisar", command=self.review_import).pack(side="right", padx=6)
        ttk.Button(bottom, text="Ver erro", command=self.show_item_error).pack(side="right")
        self.space = tk.StringVar(value="Selecione o cartão e os jogos para conferir o espaço.")
        ttk.Label(pane, textvariable=self.space, wraplength=850).pack(anchor="w", pady=(10, 0))

    def refresh_space(self):
        self.update_counts()
        if not self.card.get():
            self.space.set("Selecione o cartão para consultar o espaço livre.")
            return
        try:
            free, cluster = card_space(Path(self.card.get()))
        except OSError:
            self.space.set("Não foi possível consultar o espaço do cartão.")
            return
        estimates = [self.sizes.get(item) for item in self.games if self.states.get(item) not in DONE_STATES]
        chosen = sum(allocated(size, cluster) for size in estimates if size is not None)
        pending = len(estimates) - sum(size is not None for size in estimates)
        label = f"Jogos selecionados (estimativa): {byte_label(chosen)} · Livre no cartão: {byte_label(free)}"
        if chosen > free:
            label += f" · Pode faltar {byte_label(chosen - free)}"
        if pending:
            label += f" · {pending} sem estimativa"
        self.space.set(label)

    @staticmethod
    def game_size(file, platform):
        if platform is None:
            return None
        try:
            return estimate_game(file, platform, FORMATS[platform]) or None
        except Exception:
            return None

    def close(self):
        if not self.busy:
            self.save_settings()
            self.root.destroy()

    def dropped(self, event):
        if not self.busy:
            self.tabs.select(0)
            self.add_files(self.root.tk.splitlist(event.data))

    def choose_games(self):
        if self.busy:
            return
        pattern = " ".join("*" + ext for ext in sorted(GAME_EXTENSIONS))
        names = filedialog.askopenfilenames(parent=self.root, filetypes=[("Jogos", pattern)])
        if names:
            self.add_files(names)

    def choose_folder(self):
        if self.busy:
            return
        folder = filedialog.askdirectory(parent=self.root, mustexist=True, title="Pasta com jogos")
        if folder:
            self.add_files([folder])

    def add_files(self, names):
        if self.busy:
            return
        source = Path(self.source.get()) if self.source.get() else None
        existing = set(self.games)

        def scan(progress):
            found = {}
            files = []
            for name in names:
                path = Path(name)
                if path.is_dir():
                    progress(f"Procurando jogos em {path.name}…")
                    for folder, subfolders, entries in os.walk(path):
                        subfolders[:] = sorted(d for d in subfolders if not d.startswith(".") and d.upper() != "IMAGES")
                        files.extend(Path(folder, entry) for entry in sorted(entries)
                                     if Path(entry).suffix.lower() in GAME_EXTENSIONS)
                        if len(files) > FOLDER_LIMIT:
                            raise ValueError(f"A pasta tem mais de {FOLDER_LIMIT} arquivos de jogos. Escolha uma pasta menor.")
                else:
                    files.append(path)
            for number, file in enumerate(files, 1):
                progress(f"Identificando {number}/{len(files)} · {file.name}")
                try:
                    if file.suffix.lower() == ".bin":
                        file = ps_input_key(file)
                    item = str(file)
                    if item in existing or item in found:
                        continue
                    systems = candidates(file)
                except (OSError, ValueError):
                    item, systems = str(file), []
                    if item in existing or item in found:
                        continue
                platform = resolve_platform(file, systems)
                found[item] = ((file, platform, local_art(file, source, platform)), self.game_size(file, platform))
            return found

        def add(found):
            for item, (entry, size) in found.items():
                self.games[item] = entry
                self.sizes[item] = size
                self.tree.insert("", "end", iid=item, values=self.game_row(item))
            unresolved = sum(entry[1] is None for entry, _ in found.values())
            if not found:
                self.status.set("Nenhum jogo novo encontrado.")
            elif unresolved:
                self.status.set(f"{len(found)} jogo(s) adicionados. {unresolved} sem plataforma: selecione as linhas "
                                "e escolha a plataforma abaixo da lista.")
            else:
                self.status.set(f"{len(found)} jogo(s) adicionados e identificados.")
            self.refresh_space()

        self.run("Identificando os arquivos…", scan, add)

    def game_row(self, item):
        file, platform, art = self.games[item]
        size = self.sizes.get(item)
        return (title_for(file), file.name, LABELS.get(platform, "Escolha a plataforma"),
                byte_label(size) if size else "—", "Local" if art else "—", self.row_state(item))

    def row_state(self, item):
        return "Erro" if item in self.failures else self.states.get(item, "Pendente")

    def refresh_row(self, item):
        state = self.row_state(item)
        self.tree.item(item, values=self.game_row(item), tags=(ROW_TAGS[state],) if state in ROW_TAGS else ())
        self.update_counts()

    def update_counts(self):
        states = Counter(self.row_state(item) for item in self.games)
        parts = [f"{states[name]} {label}" for name, label in (
            ("Pendente", "pendente(s)"), ("Preparado", "preparado(s)"), ("Gravado", "gravado(s)"),
            ("Já no cartão", "já no cartão"), ("Repetido", "repetido(s)"), ("Erro", "com erro")) if states[name]]
        self.counts.set("Situação: " + " · ".join(parts) if parts else "")

    def reset_prepared(self):
        for item in [item for item, state in self.states.items() if state == "Preparado"]:
            del self.states[item]
            if item in self.games:
                self.refresh_row(item)

    def clear_done(self):
        if self.busy:
            return
        for item in [item for item in self.games if self.states.get(item) in DONE_STATES and item not in self.failures]:
            self.tree.delete(item)
            del self.games[item]
            self.sizes.pop(item, None)
            self.states.pop(item, None)
        self.refresh_space()

    def show_item_error(self, event=None):
        if event:
            item = self.tree.identify_row(event.y)
        else:
            item = next(iter(self.tree.selection()), "")
        if item in self.failures:
            messagebox.showwarning("Jogo ignorado", f"{self.games[item][0].name}\n\n{self.failures[item]}", parent=self.root)
        elif not event:
            messagebox.showinfo("Erros da importação", "Selecione uma linha marcada como Erro.", parent=self.root)

    def remove_games(self):
        if not self.busy:
            for item in self.tree.selection():
                self.tree.delete(item)
                del self.games[item]
                self.sizes.pop(item, None)
                self.failures.pop(item, None)
                self.states.pop(item, None)
            self.refresh_space()

    def set_platform(self, _):
        if self.busy:
            return
        platform = next(key for key, label in LABELS.items() if label == self.system.get())
        source = Path(self.source.get()) if self.source.get() else None
        for item in self.tree.selection():
            file, _old, art = self.games[item]
            if not accepts_selection(file, platform):
                messagebox.showwarning("Formato incompatível", f"{file.name} não é aceito em {LABELS[platform]}.")
                continue
            self.games[item] = (file, platform, art or local_art(file, source, platform))
            self.sizes[item] = self.game_size(file, platform)
            self.states.pop(item, None)
            self.refresh_row(item)
        self.refresh_space()

    def choose_art(self):
        selected = self.tree.selection()
        if self.busy or len(selected) != 1:
            if not self.busy:
                messagebox.showinfo("Capas", "Selecione uma linha para escolher sua capa PNG.")
            return
        name = filedialog.askopenfilename(parent=self.root, filetypes=[("Imagem PNG", "*.png")])
        if name:
            art = Path(name)
            if not valid_art(art.read_bytes()):
                messagebox.showerror("Capas", "Escolha uma imagem PNG válida de até 2048 × 2048 e 8 MB.")
                return
            item = selected[0]
            file, platform, _ = self.games[item]
            self.games[item] = (file, platform, art)
            self.states.pop(item, None)
            self.refresh_row(item)

    def review_restore(self):
        if self.busy:
            return
        if not self.card.get() or not self.source.get():
            messagebox.showwarning("Restauração", "Selecione o cartão e a pasta de backup.")
            return
        source, card = Path(self.source.get()), Path(self.card.get())
        platforms = [p for p, choice in self.platforms.items() if choice.get()]
        replace = self.overwrite.get()
        self.last_import = None
        self.run("Conferindo a biblioteca e os saves…", lambda _: restoration(source, card, platforms, replace), self.review)

    def review_import(self, direct=False):
        if self.busy:
            return
        if not self.card.get() or not self.games:
            messagebox.showwarning("Importação", "Selecione o cartão e os arquivos de jogos.")
            return
        card = Path(self.card.get())
        self.reset_prepared()
        todo = [entry for item, entry in self.games.items() if self.states.get(item) not in DONE_STATES]
        if not todo:
            messagebox.showinfo("Importação", "Todos os jogos da lista já foram gravados ou já estavam no cartão.")
            return
        selected = [(file, p, art, self.online.get()) for file, p, art in todo if p is not None]
        unresolved = len(todo) - len(selected)
        if not selected:
            messagebox.showwarning("Plataforma indeterminada", "Selecione as linhas e indique a plataforma pelo menu abaixo da lista.")
            return
        if unresolved and not messagebox.askyesno("Plataforma indeterminada",
                f"Há {unresolved} arquivo(s) sem plataforma. Revisar os {len(selected)} jogos identificados agora?"):
            return
        for file, _, _, _ in selected:
            item = str(file)
            if item in self.failures:
                del self.failures[item]
                self.refresh_row(item)
        self.last_import = {str(file) for file, *_ in selected}
        def prepare(progress):
            plan = import_games(card, selected, progress)
            if not direct:
                return plan
            try:
                if not plan.changes:
                    return None, 0, len(plan.failures), len(plan.duplicates)
                games = sum(change.kind == "Jogo" for change in plan.changes)
                return apply_plan(plan, JOURNALS, progress), games, len(plan.failures), len(plan.duplicates)
            finally:
                plan.close()

        def imported(result):
            self.refresh_space()
            journal, count, failures, skipped = result
            if journal is None:
                self.no_changes(failures, skipped)
            else:
                self.done(journal, count, failures, skipped)

        self.run("Preparando os jogos…", prepare, imported if direct else self.review, combined=direct)

    def review(self, plan):
        if not plan.changes:
            plan.close()
            self.no_changes(len(plan.failures), len(plan.duplicates))
            return
        counts = Counter(change.kind for change in plan.changes)
        summary = " · ".join(f"{count} × {kind}" for kind, count in counts.items())
        if plan.duplicates:
            summary += f" · {len(plan.duplicates)} já no cartão (ignorados)"
        size, free = planned_space(plan)
        dialog = tk.Toplevel(self.root)
        dialog.configure(background=tema.BG)
        dialog.title("Revisar alterações")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry("700x390")
        def cancel():
            dialog.destroy()
            plan.close()
            self.reset_prepared()
        dialog.protocol("WM_DELETE_WINDOW", cancel)
        space = f"Necessário: {byte_label(size)} · Livre: {byte_label(free)}"
        if size > free:
            space += f" · Faltam {byte_label(size - free)}"
        ttk.Label(dialog, text=f"Destino  {plan.root}\n{summary}\n{space}",
                  padding=12, wraplength=660).pack(anchor="w")
        notes = tk.Listbox(dialog, font=(tema.FONT, 10), activestyle="none")
        notes.pack(fill="both", expand=True, padx=12)
        for note in plan.notes:
            notes.insert("end", note)
        for change in plan.changes:
            notes.insert("end", f"{change.kind} · {change.path}")

        def confirm():
            dialog.destroy()
            def apply(progress):
                try:
                    return apply_plan(plan, JOURNALS, progress)
                finally:
                    plan.close()
            games_count = sum(change.kind == "Jogo" for change in plan.changes)
            self.run("Aplicando alterações…", apply, lambda journal: self.done(journal, games_count, len(plan.failures), len(plan.duplicates)))

        ttk.Button(dialog, text="Aplicar e verificar", command=confirm, style="Accent.TButton",
                   state="normal" if free >= size else "disabled").pack(anchor="e", padx=12, pady=12)

    def clear_imported(self):
        """Marca como gravados os jogos preparados e atualiza o espaço; as linhas permanecem na lista."""
        for item in [item for item, state in self.states.items() if state == "Preparado"]:
            self.states[item] = "Gravado"
            if item in self.games:
                self.refresh_row(item)
        self.last_import = None
        self.refresh_space()

    def no_changes(self, failures, skipped=0):
        self.clear_imported()
        extra = f" {skipped} jogo(s) já estavam no cartão (mesmo conteúdo) e foram ignorados." if skipped else ""
        if failures:
            messagebox.showwarning("Importação", f"Nenhum jogo novo gravado. {failures} arquivo(s) com erro. Confira as linhas marcadas.{extra}")
        elif skipped:
            messagebox.showinfo("Importação", f"Nada novo para gravar.{extra}")
        else:
            messagebox.showinfo("Importação", "Não há alterações para aplicar.")

    def done(self, journal, game_count=None, failures=0, skipped=0):
        self.clear_imported()
        summary = f"Jogos novos gravados e conferidos: {game_count}." if game_count else "Arquivos gravados e conferidos."
        if skipped:
            summary += f" Já estavam no cartão e foram ignorados: {skipped}."
        if failures:
            summary += f" Jogos ignorados por erro: {failures}. Veja as linhas marcadas."
        if messagebox.askyesno("Cartão verificado", f"{summary}\n\nRegistro no PC\n{journal}\n\nEjetar o cartão agora?"):
            self.eject()

    def recover(self):
        if self.busy:
            return
        if not self.card.get():
            messagebox.showwarning("Recuperação", "Selecione o mesmo cartão usado na operação.")
            return
        entry = filedialog.askopenfilename(parent=self.root, initialdir=str(JOURNALS),
                                           filetypes=[("Registro de operação", "operacao.json")])
        if entry and messagebox.askyesno("Recuperar operação", f"Desfazer as alterações registradas no cartão {self.card.get()}?"):
            card = Path(self.card.get())
            self.run("Recuperando arquivos…", lambda progress: rollback(card, Path(entry), progress),
                     lambda _: messagebox.showinfo("Recuperação", "Operação desfeita. Ejete o cartão pelo Windows."))

    def cancel_operation(self):
        if self.busy and not self.cancel.is_set():
            self.cancel.set()
            self.cancel_button.configure(state="disabled")
            self.status.set("Cancelando… aguarde o fim do trecho em andamento.")

    def run(self, status, operation, on_done, combined=False, cancellable=False, cancel_text=None):
        self.busy = True
        self.cancel.clear()
        self.cancel_button.configure(state="normal" if cancellable else "disabled")
        self.status.set(status)
        phase = None
        phase_start = time.monotonic()
        self.overall_bar.configure(value=0)
        self.item_bar.configure(value=0)
        self.overall_status.set("Progresso geral")
        self.item_status.set("Arquivo atual")

        def render(update):
            nonlocal phase, phase_start
            if isinstance(update, str):
                self.status.set(update)
                return
            if not isinstance(update, Progress):
                return
            if update.phase != phase:
                phase, phase_start = update.phase, time.monotonic()
            fraction = max(0, min(1, update.done / update.total))
            if combined:
                overall = 40 * fraction if phase == "Preparação" else 40 + 60 * fraction
            else:
                overall = 100 * fraction
            elapsed = time.monotonic() - phase_start
            estimate = "calculando tempo restante"
            if fraction >= 1:
                estimate = "etapa concluída"
            elif fraction > 0 and elapsed >= 1:
                seconds = max(1, round(elapsed * (1 - fraction) / fraction))
                minutes, seconds = divmod(seconds, 60)
                estimate = f"cerca de {minutes} min {seconds:02d} s restantes" if minutes else f"cerca de {seconds} s restantes"
            item = max(0, min(100, 100 * update.item_fraction))
            self.overall_status.set(f"Geral {overall:.0f}% · {phase}: {estimate}")
            self.item_status.set(f"{update.item} · {item:.0f}%")
            self.overall_bar.configure(value=overall)
            self.item_bar.configure(value=item)
            self.status.set(update.label)

        def worker():
            try:
                result = operation(lambda text: self.events.put(("progress", text)))
                self.events.put(("success", result))
            except cartao.Cancelled:
                self.events.put(("error", cancel_text or "Operação cancelada. Se ela já tinha começado a gravar, o cartão pode estar "
                                          "incompleto; repita a operação ou restaure a imagem de segurança."))
            except Exception as error:
                self.events.put(("error", str(error)))

        def poll():
            latest = None
            for _ in range(300):
                try:
                    kind, value = self.events.get_nowait()
                except queue.Empty:
                    break
                if kind == "progress":
                    if isinstance(value, ItemFailure):
                        if value.source in self.games:
                            self.failures[value.source] = value.reason
                            self.refresh_row(value.source)
                        continue
                    if isinstance(value, ItemStatus):
                        if value.source in self.games:
                            self.states[value.source] = value.state
                            self.refresh_row(value.source)
                        continue
                    latest = value
                    continue
                self.busy = False
                self.cancel_button.configure(state="disabled")
                if latest is not None:
                    render(latest)
                if kind == "error":
                    self.status.set("Operação interrompida.")
                    self.overall_status.set("Operação interrompida")
                    self.reset_prepared()
                    self.refresh_space()
                    messagebox.showerror(APP_NAME, value)
                else:
                    self.status.set("Operação concluída.")
                    if phase is not None:
                        self.overall_bar.configure(value=100)
                        self.item_bar.configure(value=100)
                        self.overall_status.set("Geral 100% · concluído")
                    on_done(value)
                return
            if latest is not None:
                render(latest)
            self.root.after(90, poll)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(90, poll)


def main():
    if "--cartao-admin" in sys.argv:
        index = sys.argv.index("--cartao-admin") + 1
        sys.exit(cartao.helper_main(sys.argv[index]) if index < len(sys.argv) else 2)
    if "--selftest" in sys.argv:
        from autoteste import run
        index = sys.argv.index("--selftest") + 1
        sys.exit(run(sys.argv[index] if index < len(sys.argv) else None))
    if os.name == "nt":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    window = TkinterDnD.Tk() if TkinterDnD else tk.Tk()
    Manager(window)
    window.mainloop()


if __name__ == "__main__":
    main()
