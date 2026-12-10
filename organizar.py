#!/usr/bin/env python3
"""
organizar.py
Organiza arquivos de uma pasta de origem (padrão ~/inbox) para uma pasta de
destino (padrão ~/Organizado), agrupando por ano, categoria e extensão.

Estrutura de destino:
    DESTINO/
    └── <ano|sem_data>/
        └── <Categoria>/
            └── <extensão|sem_extensao>/
                └── arquivo

Performance:
  • Fase 1: os.scandir() paralelo para coletar arquivos (ignorando symlinks)
  • Fase 2: EXIF/stat() paralelo para calcular ano, categoria e extensão
  • Fase 3: exibe plano agrupado por destino e resolve nomes sem colisão
  • Fase 4: movimentação paralela segura (sem sobrescrever)
  • Fase 5: limpeza sequencial de subpastas vazias na origem

Uso:
    python3 organizar.py [ORIGEM] [--destino DIR]             # simulação
    python3 organizar.py [ORIGEM] [--destino DIR] --executar  # executa
"""

import argparse
import errno
import os
import shlex
import shutil
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

# ── Configuração ─────────────────────────────────────────────
ORIGEM_PADRAO  = Path.home() / "inbox"
DESTINO_PADRAO = Path.home() / "Organizado"
WORKERS = 32
ANO_MINIMO = 1990

# ── Extensões ────────────────────────────────────────────────
EXT: dict[str, set[str]] = {
    "Imagens": {
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif",
        ".ico", ".heic", ".heif", ".raw", ".cr2", ".nef", ".arw", ".svg",
    },
    "Videos": {
        ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v",
        ".mpg", ".mpeg", ".3gp", ".vob",
    },
    "Audio": {
        ".mp3", ".wav", ".flac", ".aac", ".ogg", ".wma", ".m4a", ".opus",
        ".aiff", ".mid", ".midi",
    },
    "Dev": {
        ".py", ".js", ".ts", ".html", ".htm", ".css", ".json", ".xml",
        ".yaml", ".yml", ".toml", ".sql", ".sh", ".bash",
        ".bat", ".ps1", ".psm1",
    },
    "Compactados": {
        ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz",
        ".zst", ".cab", ".ace",
    },
    "Instaladores": {
        ".exe", ".msi", ".iso", ".dmg", ".deb", ".rpm", ".appimage",
        ".apk", ".pkg", ".flatpakref", ".snap",
    },
    "Documentos": {
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
        ".txt", ".odt", ".ods", ".odp", ".csv", ".rtf", ".md", ".text",
        ".ffs_batch", ".ffs_gui", ".ffs_real", ".reg", ".ini", ".cfg",
        ".conf", ".bak", ".log", ".eml", ".msg", ".mbox",
    },
}
EXT_DUPLAS = {".tar.gz", ".tar.bz2", ".tar.xz"}
# Perfil "backup": nomes de categoria usados em ~/Backup (ANO/Tipo/ext), que
# só tem Imagens, Vídeos, Músicas e Documentos; o resto vai para Documentos.
PERFIL_BACKUP: dict[str, str] = {
    "Videos": "Vídeos",
    "Audio": "Músicas",
    "Dev": "Documentos",
    "Compactados": "Documentos",
    "Instaladores": "Documentos",
    "Outros": "Documentos",
}
EXIF_EXTS  = {".jpg", ".jpeg", ".tiff", ".tif", ".heic", ".heif", ".webp", ".png"}

# Lookup reverso: extensão → categoria (O(1))
EXT_MAP: dict[str, str] = {}
for _cat, _exts in EXT.items():
    for _e in _exts:
        EXT_MAP[_e] = _cat

# ── Cores ANSI ───────────────────────────────────────────────
V  = "\033[0;32m"
A  = "\033[1;33m"
AZ = "\033[0;34m"
R  = "\033[0;31m"
CZ = "\033[0;37m"
N  = "\033[0m"

# ── Helpers ──────────────────────────────────────────────────

def classificar(arquivo: Path) -> tuple[str, str]:
    """Retorna (categoria, extensao_pasta) para o arquivo."""
    nome = arquivo.name.lower()
    for ext_dupla in EXT_DUPLAS:
        if nome.endswith(ext_dupla):
            return ("Compactados", ext_dupla.lstrip("."))
    suf = arquivo.suffix.lower()
    ext = suf.lstrip(".") if suf else "sem_extensao"
    cat = EXT_MAP.get(suf, "Outros")
    return (cat, ext)


def ano_valido(ano: int | None) -> bool:
    if ano is None:
        return False
    return ANO_MINIMO <= ano <= datetime.now().year + 1


def _extrair_ano_exif(valor) -> int | None:
    if isinstance(valor, bytes):
        valor = valor.decode("utf-8", errors="ignore")
    if isinstance(valor, str) and len(valor) >= 4:
        try:
            ano = int(valor[:4])
        except ValueError:
            return None
        if ano_valido(ano):
            return ano
    return None


def ler_ano_exif(arq: Path) -> int | None:
    """Tenta ler DateTimeOriginal (36867 no IFD 0x8769) e, se inválido/ausente, DateTime (306)."""
    if Image is None:
        return None
    try:
        with Image.open(arq) as img:
            exif = img.getexif()
            if not exif:
                return None
            valor_orig = None
            try:
                exif_ifd = exif.get_ifd(0x8769)
                if exif_ifd:
                    valor_orig = exif_ifd.get(36867)
            except Exception:
                pass
            if not valor_orig:
                valor_orig = exif.get(36867)
            ano = _extrair_ano_exif(valor_orig)
            if ano is not None:
                return ano
            return _extrair_ano_exif(exif.get(306))
    except Exception:
        return None


def calcular_arquivo(arq: Path) -> tuple[Path, str, str, int | None]:
    """Retorna (arquivo, cat, ext, ano) — chamado em paralelo."""
    cat, ext = classificar(arq)
    ano: int | None = None

    if cat == "Imagens" and arq.suffix.lower() in EXIF_EXTS:
        ano = ler_ano_exif(arq)

    if not ano_valido(ano):
        try:
            mtime_ano = datetime.fromtimestamp(arq.stat().st_mtime).year
            ano = mtime_ano if ano_valido(mtime_ano) else None
        except (OSError, ValueError, OverflowError):
            ano = None

    return (arq, cat, ext, ano)


def montar_destino_dir(destino_base: Path, cat: str, ext: str, ano: int | None) -> Path:
    """Monta DESTINO/<ano|sem_data>/<Categoria>/<extensão>."""
    pasta_ano = str(ano) if ano is not None else "sem_data"
    return destino_base / pasta_ano / cat / ext


def _nome_com_sufixo(nome: str, contador: int) -> str:
    nome_lower = nome.lower()
    for ext_dupla in EXT_DUPLAS:
        if nome_lower.endswith(ext_dupla):
            ext = nome[-len(ext_dupla):]
            stem = nome[:-len(ext_dupla)]
            break
    else:
        stem = Path(nome).stem
        ext = Path(nome).suffix

    cauda = f"_({contador}){ext}"
    max_stem_bytes = 255 - len(cauda.encode("utf-8"))
    stem_bytes = stem.encode("utf-8")
    if len(stem_bytes) > max_stem_bytes:
        stem = stem_bytes[:max(0, max_stem_bytes)].decode("utf-8", errors="ignore")
    return f"{stem}{cauda}"


def destino_seguro(
    destino_dir: Path,
    nome: str,
    reservados: set[Path] | None = None,
) -> Path:
    destino = destino_dir / nome
    if not os.path.lexists(destino) and (reservados is None or destino not in reservados):
        if reservados is not None:
            reservados.add(destino)
        return destino

    contador = 1
    while True:
        candidato = destino_dir / _nome_com_sufixo(nome, contador)
        if not os.path.lexists(candidato) and (reservados is None or candidato not in reservados):
            if reservados is not None:
                reservados.add(candidato)
            return candidato
        contador += 1


def _copiar_sem_hardlink(origem: Path, destino: Path) -> None:
    fd = os.open(destino, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
    try:
        with os.fdopen(fd, "wb") as dst_f, open(origem, "rb") as src_f:
            shutil.copyfileobj(src_f, dst_f)
        shutil.copystat(origem, destino)
    except Exception:
        try:
            os.unlink(destino)
        except OSError:
            pass
        raise


def _copiar_entre_fs(origem: Path, destino: Path) -> None:
    fd, tmp_str = tempfile.mkstemp(dir=destino.parent, prefix=".organizar-", suffix=".tmp")
    os.close(fd)
    tmp = Path(tmp_str)
    try:
        shutil.copy2(origem, tmp)
        try:
            os.link(tmp, destino)
        except OSError as e:
            if e.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP):
                raise
            _copiar_sem_hardlink(origem, destino)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def mover_sem_sobrescrever(origem: Path, destino: Path) -> Path:
    """Move arquivo sem sobrescrever (hardlink+unlink; cross-FS via tmp+link ou O_EXCL)."""
    max_tentativas = 1000
    nome_base = destino.name
    candidato = destino

    for tentativa in range(max_tentativas + 1):
        try:
            os.link(origem, candidato)
        except FileExistsError:
            if tentativa == max_tentativas:
                raise
            candidato = destino.parent / _nome_com_sufixo(nome_base, tentativa + 1)
            continue
        except OSError as e:
            if e.errno == errno.EXDEV:
                try:
                    _copiar_entre_fs(origem, candidato)
                except FileExistsError:
                    if tentativa == max_tentativas:
                        raise
                    candidato = destino.parent / _nome_com_sufixo(nome_base, tentativa + 1)
                    continue
                os.unlink(origem)
                return candidato
            if e.errno in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP):
                try:
                    _copiar_sem_hardlink(origem, candidato)
                except FileExistsError:
                    if tentativa == max_tentativas:
                        raise
                    candidato = destino.parent / _nome_com_sufixo(nome_base, tentativa + 1)
                    continue
                os.unlink(origem)
                return candidato
            raise
        else:
            os.unlink(origem)
            return candidato

    raise FileExistsError(f"Não foi possível reservar destino para {destino}")


def validar_caminhos(origem: Path, destino: Path) -> str | None:
    """Valida origem e destino. Retorna mensagem de erro ou None se válido."""
    if not origem.exists():
        return f"pasta de origem não encontrada: {clean(origem)}"
    if not origem.is_dir():
        return f"origem não é uma pasta: {clean(origem)}"

    orig_res = origem.resolve()
    dest_res = destino.resolve()
    home_res = Path.home().resolve()
    raiz_res = Path("/").resolve()

    if orig_res == raiz_res:
        return "origem não pode ser o diretório raiz '/'."
    if orig_res == home_res:
        return "origem não pode ser a pasta home do usuário."
    if orig_res == dest_res:
        return "origem e destino não podem ser a mesma pasta."
    if dest_res.is_relative_to(orig_res):
        return "destino não pode estar dentro da pasta de origem."
    if orig_res.is_relative_to(dest_res):
        return "origem não pode estar dentro da pasta de destino."
    return None


def barra(atual, total, largura=40):
    pct  = atual / total if total else 0
    fill = int(largura * pct)
    return f"\r  [{'█'*fill}{'░'*(largura-fill)}] {atual}/{total} ({pct*100:.0f}%)"


def clean(text):
    """Sanitiza texto para exibição segura no terminal, substituindo caracteres de controle por '?'."""
    if not isinstance(text, str):
        text = str(text)
    return "".join("?" if (ord(c) < 32 or ord(c) == 127) else c for c in text)


def separador(titulo):
    print(f"\n{AZ}━━━ {titulo} {'━' * max(1, 52 - len(titulo))}{N}")


# ── Coleta recursiva com os.scandir paralelo ─────────────────

def coletar_arquivos(raiz: Path) -> tuple[list[Path], list[Path]]:
    """Retorna (arquivos, symlinks_ignorados) sem seguir symlinks."""
    arquivos: list[Path] = []
    symlinks: list[Path] = []
    pastas:   list[Path] = [raiz]

    def escanear(d: Path):
        arqs, dirs, links = [], [], []
        try:
            for entry in os.scandir(d):
                if entry.is_symlink():
                    links.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    arqs.append(Path(entry.path))
                elif entry.is_dir(follow_symlinks=False):
                    dirs.append(Path(entry.path))
        except PermissionError:
            pass
        return arqs, dirs, links

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        while pastas:
            lote   = pastas[:WORKERS]
            pastas = pastas[WORKERS:]

            for arqs, dirs, links in ex.map(escanear, lote):
                arquivos.extend(arqs)
                pastas.extend(dirs)
                symlinks.extend(links)

    return arquivos, symlinks


# ── CLI & Main ───────────────────────────────────────────────

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Organiza arquivos por ano, categoria e extensão.",
    )
    parser.add_argument(
        "origem",
        nargs="?",
        default=str(ORIGEM_PADRAO),
        help=f"Pasta de origem (padrão: {ORIGEM_PADRAO})",
    )
    parser.add_argument(
        "--destino",
        default=str(DESTINO_PADRAO),
        help=f"Pasta de destino (padrão: {DESTINO_PADRAO})",
    )
    parser.add_argument(
        "--executar",
        action="store_true",
        help="Executa de verdade (sem esta flag, apenas simula).",
    )
    parser.add_argument(
        "--perfil-backup",
        action="store_true",
        help="Usa as categorias de ~/Backup: Imagens, Vídeos, Músicas e Documentos.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args     = parse_args(argv)
    origem   = Path(args.origem).expanduser()
    destino  = Path(args.destino).expanduser()
    executar = args.executar

    if not executar:
        print(f"{A}⚠  MODO SIMULAÇÃO — nenhum arquivo será movido.")
        print(f"   Use: python3 organizar.py --executar{N}\n")
    else:
        print(f"{V}▶  MODO EXECUÇÃO{N}\n")

    erro_caminho = validar_caminhos(origem, destino)
    if erro_caminho:
        print(f"{R}Erro: {erro_caminho}{N}")
        return 1

    print(f"{AZ}📥 Origem : {clean(origem)}{N}")
    print(f"{AZ}📂 Destino: {clean(destino)}{N}")
    print(f"{AZ}⚡ Workers: {WORKERS}{N}\n")

    # ══════════════════════════════════════════════════════════
    # FASE 1 — Coleta todos os arquivos recursivamente
    # ══════════════════════════════════════════════════════════
    separador("FASE 1: COLETANDO ARQUIVOS")
    print(f"  {CZ}Varrendo {clean(origem)}...{N}", end="", flush=True)

    arquivos, symlinks = coletar_arquivos(origem)

    if not arquivos and not symlinks and not executar:
        print(f"\r  {CZ}Pasta de origem está vazia. Nada a fazer.{N}          ")
        return 0

    print(f"\r  {V}✓{N} {len(arquivos)} arquivo(s) encontrado(s).          ")
    if symlinks:
        print(f"  {A}⚠{N} {len(symlinks)} symlink(s) ignorado(s).")

    # ══════════════════════════════════════════════════════════
    # FASE 2 — Calcula ano + categoria + extensão em paralelo
    # ══════════════════════════════════════════════════════════
    separador("FASE 2: CALCULANDO DESTINOS")

    resultados: list[tuple[Path, str, str, int | None]] = []
    if arquivos:
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            futuros = {ex.submit(calcular_arquivo, arq): arq for arq in arquivos}
            for idx, fut in enumerate(as_completed(futuros), 1):
                print(barra(idx, len(arquivos)), end="", flush=True)
                resultados.append(fut.result())
        print()

    sem_data = sum(1 for _, _, _, ano in resultados if ano is None)
    print(
        f"  {V}✓{N} Calculados. {sem_data} sem data (irão para sem_data/)."
        if sem_data
        else f"  {V}✓{N} Todos com data detectada."
    )

    # ══════════════════════════════════════════════════════════
    # FASE 3 — Exibe plano agrupado e reserva nomes finais
    # ══════════════════════════════════════════════════════════
    separador("FASE 3: PLANO DE DISTRIBUIÇÃO")

    por_destino: dict[str, list[str]] = defaultdict(list)
    plano_mover: list[tuple[Path, Path, Path]] = []
    reservados:  set[Path] = set()

    for arq, cat, ext, ano in sorted(
        resultados,
        key=lambda x: (str(x[3]) if x[3] is not None else "sem_data", x[1], x[2], x[0].name),
    ):
        if args.perfil_backup:
            cat = PERFIL_BACKUP.get(cat, cat)
        dest_dir = montar_destino_dir(destino, cat, ext, ano)
        dest_arq = destino_seguro(dest_dir, arq.name, reservados)
        pasta_ano = str(ano) if ano is not None else "sem_data"
        chave = f"{pasta_ano}/{cat}/{clean(ext)}"
        conflito = f" {A}⚠ → {clean(dest_arq.name)}{N}" if dest_arq.name != arq.name else ""
        por_destino[chave].append(f"{clean(arq.name)}{conflito}")
        plano_mover.append((arq, dest_dir, dest_arq))

    for chave, nomes in por_destino.items():
        print(f"\n  {AZ}→ {chave}/ ({len(nomes)} arquivo(s)){N}")
        for nome in nomes[:5]:
            print(f"    {V}+{N} {nome}")
        if len(nomes) > 5:
            print(f"    {CZ}... e mais {len(nomes) - 5} arquivo(s){N}")

    if symlinks:
        print(f"\n  {A}Ignorados — symlinks ({len(symlinks)} item(ns)):{N}")
        for link in symlinks[:5]:
            print(f"    {A}↷{N} {clean(link.relative_to(origem))}")
        if len(symlinks) > 5:
            print(f"    {CZ}... e mais {len(symlinks) - 5} symlink(s){N}")

    # ══════════════════════════════════════════════════════════
    # FASE 4 — Move arquivos em paralelo
    # ══════════════════════════════════════════════════════════
    movidos = 0
    falhas: list[tuple[Path, str]] = []

    if executar and plano_mover:
        separador("FASE 4: MOVENDO ARQUIVOS")

        destinos_unicos = {dest_dir for _, dest_dir, _ in plano_mover}
        for d in destinos_unicos:
            d.mkdir(parents=True, exist_ok=True)

        def mover_arquivo(par):
            arq, _dest_dir, dest_arq = par
            try:
                mover_sem_sobrescrever(arq, dest_arq)
                return ("ok", arq, "")
            except Exception as e:
                return ("erro", arq, str(e))

        total = len(plano_mover)
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            futuros = {ex.submit(mover_arquivo, par): par for par in plano_mover}
            for idx, fut in enumerate(as_completed(futuros), 1):
                print(barra(idx, total), end="", flush=True)
                status, arq, msg = fut.result()
                if status == "ok":
                    movidos += 1
                else:
                    falhas.append((arq, msg))
        print()
    else:
        movidos = len(plano_mover)

    # ══════════════════════════════════════════════════════════
    # FASE 5 — Limpa subpastas vazias na origem
    # ══════════════════════════════════════════════════════════
    separador("FASE 5: LIMPANDO ORIGEM")
    vazias = 0

    if executar:
        origem_res = origem.resolve()
        todas_pastas = sorted(
            [Path(d) for d, _, _ in os.walk(origem, followlinks=False)],
            key=lambda p: len(p.parts),
            reverse=True,
        )
        for pasta in todas_pastas:
            if pasta.resolve() == origem_res:
                continue
            try:
                pasta.rmdir()
                print(f"  {A}🗑  {clean(pasta.relative_to(origem))}/{N}")
                vazias += 1
            except OSError:
                pass

        restantes = list(origem.iterdir())
        if restantes:
            print(f"  {A}⚠  {len(restantes)} item(ns) restante(s) — verifique manualmente.{N}")
        else:
            print(f"  {V}✓ Origem limpa.{N}")
    else:
        print(f"  {A}(simulação — origem não será limpa){N}")

    # ── Resumo ───────────────────────────────────────────────
    separador("RESUMO")
    if executar:
        print(f"  🗂  Arquivos movidos  : {movidos}")
        print(f"  ↷  Symlinks ignorados: {len(symlinks)}")
        print(f"  🗑  Pastas removidas  : {vazias}")
        print(f"  ❌ Falhas ao mover   : {len(falhas)}")
    else:
        print(f"  🗂  Arquivos a mover  : {movidos}")
        print(f"  ↷  Symlinks ignorados: {len(symlinks)}")
        print(f"  🗑  Pastas a remover  : {vazias}")
        print(f"  ❌ Falhas ao mover   : {len(falhas)}")

    if falhas:
        print(f"\n  {R}Arquivos com falha ao mover:{N}")
        for arq, msg in falhas:
            print(f"    {R}✗{N} {clean(arq.name)}: {clean(msg)}")

    if not executar:
        cmd = " ".join([
            "python3",
            "organizar.py",
            shlex.quote(str(origem)),
            "--destino",
            shlex.quote(str(destino)),
            "--executar",
        ])
        print(f"\n{A}Simulação concluída. Para executar:{N}")
        print(f"  {V}{cmd}{N}")
    print()

    return 2 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
