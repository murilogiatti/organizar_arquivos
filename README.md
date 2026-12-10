# organizar.py

Script Python para organizar arquivos de uma pasta de origem (padrão `~/inbox`) em uma pasta de destino (padrão `~/Organizado`), agrupando por **ano**, **categoria** e **extensão**, com paralelismo via `ThreadPoolExecutor`.

## Estrutura de destino

```
DESTINO/
├── 2024/
│   ├── Imagens/
│   │   └── jpg/
│   │       └── foto.jpg
│   ├── Videos/
│   │   └── mp4/
│   ├── Audio/
│   │   └── mp3/
│   ├── Documentos/
│   │   └── pdf/
│   ├── Dev/
│   │   └── ts/
│   ├── Compactados/
│   │   └── tar.gz/
│   ├── Instaladores/
│   │   └── appimage/
│   └── Outros/
│       └── sem_extensao/
└── sem_data/
    └── ...
```

- A pasta de extensão usa letras minúsculas e sem ponto (ex.: `jpg`, `pdf`).
- Extensões duplas (`tar.gz`, `tar.bz2`, `tar.xz`) preservam o formato composto.
- Arquivos sem extensão vão para `sem_extensao/`.

## Uso

```bash
# Simulação (padrão: origem ~/inbox, destino ~/Organizado) — não altera nada
python3 organizar.py

# Simulação com pastas personalizadas
python3 organizar.py /caminho/origem --destino /caminho/destino

# Execução real
python3 organizar.py /caminho/origem --destino /caminho/destino --executar
```

Sempre rode a simulação primeiro para revisar o plano antes de usar `--executar`.

## Categorias e extensões

| Categoria      | Extensões                                                                      |
|----------------|--------------------------------------------------------------------------------|
| `Imagens`      | jpg, jpeg, png, gif, bmp, webp, tiff, tif, ico, heic, heif, raw, cr2, nef, arw, svg |
| `Videos`       | mp4, mkv, avi, mov, wmv, flv, webm, m4v, mpg, mpeg, 3gp, vob                  |
| `Audio`        | mp3, wav, flac, aac, ogg, wma, m4a, opus, aiff, mid, midi                     |
| `Documentos`   | pdf, doc, docx, xls, xlsx, ppt, pptx, txt, odt, ods, odp, csv, rtf, md, text, eml, msg, mbox, ini, cfg, conf, bak, log, reg, … |
| `Dev`          | py, js, ts, html, htm, css, json, xml, yaml, yml, toml, sql, sh, bash, bat, ps1, psm1 |
| `Compactados`  | zip, rar, 7z, tar, gz, bz2, xz, zst, cab, ace, tar.gz, tar.bz2, tar.xz        |
| `Instaladores` | exe, msi, iso, dmg, deb, rpm, appimage, apk, pkg, flatpakref, snap            |
| `Outros`       | Qualquer outra extensão ou arquivos sem extensão                               |

## Regra do ano

1. Para imagens com suporte a EXIF (`jpg`, `jpeg`, `tiff`, `tif`, `heic`, `heif`, `webp`, `png`), tenta ler `DateTimeOriginal` (tag `36867` no IFD `0x8769`) e, na ausência, `DateTime` (`306`) via Pillow (dependência opcional).
2. Se Pillow não estiver instalado, o arquivo não tiver EXIF ou a leitura falhar, usa a data de modificação (`mtime`).
3. Apenas anos no intervalo `1990` até `ano atual + 1` são considerados válidos; fora disso, o arquivo vai para `sem_data/`.

## Garantias de segurança

- **Sem sobrescrita:** conflitos de nome (inclusive no mesmo lote em paralelo) são resolvidos sequencialmente antes da movimentação com sufixos `_(1)`, `_(2)`, etc., e a movimentação usa `os.link` + `os.unlink` (com fallback seguro para `shutil.move` entre sistemas de arquivos).
- **Validação de caminhos:** recusa executar (código de saída `1`) se origem e destino forem iguais, se um estiver dentro do outro, ou se a origem for `/` ou a pasta home do usuário.
- **Symlinks:** links simbólicos (de arquivo ou pasta) nunca são seguidos; são ignorados e listados no plano.
- **Limpeza segura:** remove apenas subpastas vazias dentro da origem, nunca a própria pasta de origem, e somente com `--executar`.
- **Falhas parciais:** arquivos que falharem ao mover são reportados no resumo final e o script encerra com código de saída `2`.

## Requisitos

- Python 3.10+
- `Pillow` (opcional, para leitura de data EXIF em imagens)
