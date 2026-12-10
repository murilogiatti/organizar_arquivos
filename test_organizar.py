import errno
import os
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import organizar
from organizar import (
    calcular_arquivo,
    classificar,
    clean,
    coletar_arquivos,
    destino_seguro,
    ler_ano_exif,
    main,
    montar_destino_dir,
    mover_sem_sobrescrever,
    validar_caminhos,
)


@pytest.mark.parametrize(
    ("filename", "expected_cat", "expected_ext"),
    [
        ("photo.jpg", "Imagens", "jpg"),
        ("IMAGE.PNG", "Imagens", "png"),
        ("vector.svg", "Imagens", "svg"),
        ("movie.mp4", "Videos", "mp4"),
        ("clip.mkv", "Videos", "mkv"),
        ("song.mp3", "Audio", "mp3"),
        ("track.flac", "Audio", "flac"),
        ("script.py", "Dev", "py"),
        ("app.ts", "Dev", "ts"),
        ("data.json", "Dev", "json"),
        ("doc.pdf", "Documentos", "pdf"),
        ("mail.eml", "Documentos", "eml"),
        ("archive.zip", "Compactados", "zip"),
        ("backup.tar.gz", "Compactados", "tar.gz"),
        ("bundle.TAR.BZ2", "Compactados", "tar.bz2"),
        ("pkg.tar.xz", "Compactados", "tar.xz"),
        ("setup.exe", "Instaladores", "exe"),
        ("app.AppImage", "Instaladores", "appimage"),
        ("app.flatpakref", "Instaladores", "flatpakref"),
        ("unknown.xyz", "Outros", "xyz"),
        ("sem_extensao", "Outros", "sem_extensao"),
    ],
)
def test_classificar(filename: str, expected_cat: str, expected_ext: str):
    cat, ext = classificar(Path(filename))
    assert (cat, ext) == (expected_cat, expected_ext)


def test_montar_destino_dir(tmp_path: Path):
    assert montar_destino_dir(tmp_path, "Imagens", "jpg", 2024) == (
        tmp_path / "2024" / "Imagens" / "jpg"
    )
    assert montar_destino_dir(tmp_path, "Compactados", "tar.gz", 2023) == (
        tmp_path / "2023" / "Compactados" / "tar.gz"
    )
    assert montar_destino_dir(tmp_path, "Outros", "sem_extensao", None) == (
        tmp_path / "sem_data" / "Outros" / "sem_extensao"
    )


def test_calcular_arquivo_mtime(tmp_path: Path):
    arq = tmp_path / "nota.txt"
    arq.write_text("oi")
    ts_2024 = datetime(2024, 6, 1, 12, 0, 0).timestamp()
    os.utime(arq, (ts_2024, ts_2024))

    res = calcular_arquivo(arq)
    assert res == (arq, "Documentos", "txt", 2024)


def test_calcular_arquivo_mtime_invalido_vira_none(tmp_path: Path):
    arq = tmp_path / "antigo.txt"
    arq.write_text("oi")
    mock_stat = MagicMock()
    mock_stat.st_mtime = datetime(1980, 1, 1).timestamp()

    with patch.object(Path, "stat", return_value=mock_stat):
        res = calcular_arquivo(arq)
    assert res == (arq, "Documentos", "txt", None)


def test_calcular_arquivo_fallback_sem_exif(tmp_path: Path):
    arq = tmp_path / "foto.jpg"
    arq.write_bytes(b"nao-e-um-jpeg-valido")
    ts_2022 = datetime(2022, 5, 10, 8, 30, 0).timestamp()
    os.utime(arq, (ts_2022, ts_2022))

    res = calcular_arquivo(arq)
    assert res == (arq, "Imagens", "jpg", 2022)


def test_calcular_arquivo_exif_real(tmp_path: Path):
    pil_image = pytest.importorskip("PIL.Image")
    arq = tmp_path / "exif.jpg"
    img = pil_image.new("RGB", (4, 4), color="red")
    exif = img.getexif()
    exif[306] = "2019:03:15 10:20:30"
    img.save(arq, exif=exif)

    ts_2025 = datetime(2025, 1, 1).timestamp()
    os.utime(arq, (ts_2025, ts_2025))

    with patch.object(organizar, "Image", pil_image):
        res = calcular_arquivo(arq)
    assert res == (arq, "Imagens", "jpg", 2019)


def test_validar_caminhos(tmp_path: Path):
    origem = tmp_path / "origem"
    destino = tmp_path / "destino"
    origem.mkdir()
    destino.mkdir()

    assert validar_caminhos(origem, destino) is None
    assert validar_caminhos(origem, origem) is not None
    assert validar_caminhos(origem, origem / "sub") is not None
    assert validar_caminhos(destino / "sub", destino) is not None
    assert validar_caminhos(Path.home(), destino) is not None
    assert validar_caminhos(Path("/"), destino) is not None
    assert validar_caminhos(tmp_path / "inexistente", destino) is not None


def test_destino_seguro_colisao_no_mesmo_lote(tmp_path: Path):
    reservados: set[Path] = set()
    d1 = destino_seguro(tmp_path, "foto.jpg", reservados)
    d2 = destino_seguro(tmp_path, "foto.jpg", reservados)
    d3 = destino_seguro(tmp_path, "foto.jpg", reservados)

    assert d1 == tmp_path / "foto.jpg"
    assert d2 == tmp_path / "foto_(1).jpg"
    assert d3 == tmp_path / "foto_(2).jpg"


def test_coletar_arquivos_ignora_symlinks(tmp_path: Path):
    real = tmp_path / "real.txt"
    real.write_text("ok")
    link = tmp_path / "atalho.txt"
    link.symlink_to(real)

    arqs, symlinks = coletar_arquivos(tmp_path)
    assert [a.name for a in arqs] == ["real.txt"]
    assert [s.name for s in symlinks] == ["atalho.txt"]


def test_integracao_simulacao_e_execucao(tmp_path: Path):
    origem = tmp_path / "inbox"
    destino = tmp_path / "Organizado"
    sub1 = origem / "a"
    sub2 = origem / "b" / "c"
    sub1.mkdir(parents=True)
    sub2.mkdir(parents=True)

    f1 = sub1 / "foto.jpg"
    f2 = sub2 / "foto.jpg"
    f3 = origem / "codigo.ts"
    f4 = origem / "backup.tar.gz"
    f5 = origem / "semext"
    for f in (f1, f2, f3, f4, f5):
        f.write_text(f.name)
        ts = datetime(2024, 7, 1).timestamp()
        os.utime(f, (ts, ts))

    link = origem / "link.txt"
    link.symlink_to(f3)

    # Simulação: nada muda
    rc_sim = main([str(origem), "--destino", str(destino)])
    assert rc_sim == 0
    assert not destino.exists()
    assert f1.exists() and f2.exists() and f3.exists() and f4.exists() and f5.exists()
    assert link.is_symlink()

    # Execução: arquivos movidos, colisão resolvida, subpastas vazias removidas, symlink intacto
    rc_exec = main([str(origem), "--destino", str(destino), "--executar"])
    assert rc_exec == 0

    assert (destino / "2024" / "Imagens" / "jpg" / "foto.jpg").exists()
    assert (destino / "2024" / "Imagens" / "jpg" / "foto_(1).jpg").exists()
    assert (destino / "2024" / "Dev" / "ts" / "codigo.ts").exists()
    assert (destino / "2024" / "Compactados" / "tar.gz" / "backup.tar.gz").exists()
    assert (destino / "2024" / "Outros" / "sem_extensao" / "semext").exists()

    assert origem.exists()
    assert not sub1.exists()
    assert not (origem / "b").exists()
    assert link.is_symlink()


def test_destino_seguro_symlink_quebrado(tmp_path: Path):
    quebrado = tmp_path / "foto.jpg"
    quebrado.symlink_to(tmp_path / "alvo_inexistente.jpg")
    assert not quebrado.exists()
    assert os.path.lexists(quebrado)

    dest = destino_seguro(tmp_path, "foto.jpg")
    assert dest == tmp_path / "foto_(1).jpg"


def test_mover_sem_sobrescrever_exdev_e_colisao(tmp_path: Path):
    orig = tmp_path / "a.txt"
    orig.write_text("conteudo")
    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()
    (dest_dir / "a.txt").write_text("existente")

    real_link = os.link

    def fake_link(src, dst):
        if Path(src) == orig:
            raise OSError(errno.EXDEV, "cross-device")
        return real_link(src, dst)

    with patch("organizar.os.link", side_effect=fake_link):
        final = mover_sem_sobrescrever(orig, dest_dir / "a.txt")

    assert final == dest_dir / "a_(1).txt"
    assert final.read_text() == "conteudo"
    assert (dest_dir / "a.txt").read_text() == "existente"
    assert not orig.exists()


def test_mover_sem_sobrescrever_sem_hardlink(tmp_path: Path):
    orig = tmp_path / "b.txt"
    orig.write_text("dados")
    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()

    def fake_link(_src, _dst):
        raise OSError(errno.EOPNOTSUPP, "no hardlinks")

    with patch("organizar.os.link", side_effect=fake_link):
        final = mover_sem_sobrescrever(orig, dest_dir / "b.txt")

    assert final == dest_dir / "b.txt"
    assert final.read_text() == "dados"
    assert not orig.exists()


def test_executar_limpa_subpastas_vazias_sem_arquivos(tmp_path: Path):
    origem = tmp_path / "inbox"
    destino = tmp_path / "Organizado"
    vazia = origem / "sub1" / "sub2"
    vazia.mkdir(parents=True)

    rc = main([str(origem), "--destino", str(destino), "--executar"])
    assert rc == 0
    assert origem.exists()
    assert not (origem / "sub1").exists()


def test_exif_datetime_original_invalido_cai_em_datetime(tmp_path: Path):
    arq = tmp_path / "img.jpg"
    arq.write_bytes(b"fake")

    fake_exif = MagicMock()
    fake_exif.get_ifd.return_value = {36867: "0000:00:00 00:00:00"}
    fake_exif.get.side_effect = lambda tag: {306: "2021:08:10 12:00:00"}.get(tag)

    fake_img = MagicMock()
    fake_img.__enter__.return_value = fake_img
    fake_img.getexif.return_value = fake_exif

    fake_pil = MagicMock()
    fake_pil.open.return_value = fake_img

    with patch.object(organizar, "Image", fake_pil):
        assert ler_ano_exif(arq) == 2021


def test_destino_seguro_nome_maior_255_bytes_utf8(tmp_path: Path):
    nome = ("á" * 125) + ".jpg"  # 250 + 4 = 254 bytes
    (tmp_path / nome).touch()

    dest = destino_seguro(tmp_path, nome)
    assert len(dest.name.encode("utf-8")) <= 255
    assert dest.name.endswith("_(1).jpg")
    dest.name.encode("utf-8").decode("utf-8")


def test_simulacao_shlex_quote_e_clean_controle(tmp_path: Path, capsys):
    assert clean("a\x00b\n\x7fc") == "a?b??c"

    origem = tmp_path / "minha pasta"
    destino = tmp_path / "meu destino"
    origem.mkdir()
    (origem / "arq.txt").write_text("x")

    rc = main([str(origem), "--destino", str(destino)])
    assert rc == 0
    out = capsys.readouterr().out
    assert f"'{origem}'" in out
    assert f"'{destino}'" in out


def test_resumo_simulacao_rotulos(tmp_path: Path, capsys):
    origem = tmp_path / "inbox"
    destino = tmp_path / "Organizado"
    origem.mkdir()
    (origem / "arq.txt").write_text("x")

    rc = main([str(origem), "--destino", str(destino)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Arquivos a mover" in out
    assert "Pastas a remover" in out
    assert "Arquivos movidos" not in out


def test_perfil_backup_usa_categorias_do_backup(tmp_path: Path):
    origem = tmp_path / "inbox"
    destino = tmp_path / "Backup"
    origem.mkdir()
    nomes = ["foto.jpg", "video.mp4", "chamada.m4a", "pagina.html",
             "pacote.zip", "app.apk", "doc.pdf", "semext"]
    ts = datetime(2025, 3, 1).timestamp()
    for n in nomes:
        f = origem / n
        f.write_text(n)
        os.utime(f, (ts, ts))

    assert main([str(origem), "--destino", str(destino), "--perfil-backup", "--executar"]) == 0

    base = destino / "2025"
    assert (base / "Imagens" / "jpg" / "foto.jpg").exists()
    assert (base / "Vídeos" / "mp4" / "video.mp4").exists()
    assert (base / "Músicas" / "m4a" / "chamada.m4a").exists()
    for sub, n in [("html", "pagina.html"), ("zip", "pacote.zip"), ("apk", "app.apk"),
                   ("pdf", "doc.pdf"), ("sem_extensao", "semext")]:
        assert (base / "Documentos" / sub / n).exists()
    assert sorted(p.name for p in base.iterdir()) == ["Documentos", "Imagens", "Músicas", "Vídeos"]
