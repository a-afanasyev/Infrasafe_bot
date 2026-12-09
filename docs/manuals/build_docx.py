#!/usr/bin/env python3
"""Собирает DOCX инструкций из их текстовой части (.md) — pandoc + стили DOCX менеджера.

Запуск из корня репозитория:  python3 docs/manuals/build_docx.py
Нужен pandoc (brew install pandoc). DOCX менеджера ручной и здесь не пересобирается:
он же служит образцом стилей (--reference-doc), чтобы все документы выглядели одинаково.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSION = "v2.0.0"
DATE = "2026-12-05"
# DOCX менеджера ручной и обновляется отдельно — дата образца стилей своя.
REFERENCE_DATE = "2026-10-31"
REFERENCE_DOC = HERE / f"ProFK_Инструкция_менеджера_УК_{VERSION}_{REFERENCE_DATE}.docx"

# md-источник → (имя DOCX без версии, язык pandoc)
MANUALS: dict[str, tuple[str, str]] = {
    "00-general.md": ("ProFK_Общая_справка", "ru-RU"),
    "01-resident.md": ("ProFK_Инструкция_жителя", "ru-RU"),
    "01-resident.uz.md": ("ProFK_Инструкция_жителя", "uz-Latn"),
    "03-executor.md": ("ProFK_Инструкция_исполнителя", "ru-RU"),
    "03-executor.uz.md": ("ProFK_Инструкция_исполнителя", "uz-Latn"),
    "04-inspector.md": ("ProFK_Инструкция_обходчика", "ru-RU"),
    "04-inspector.uz.md": ("ProFK_Инструкция_обходчика", "uz-Latn"),
    "05-security-operator.md": ("ProFK_Инструкция_оператора_охраны", "ru-RU"),
    "06-administrator.md": ("ProFK_Инструкция_администратора", "ru-RU"),
    "07-dispatcher.uz.md": ("ProFK_Инструкция_диспетчера", "uz-Latn"),
}

IMG_TAG = re.compile(r'<img src="([^"]+)" alt="([^"]*)" width="(\d+)">')
MD_IMG = re.compile(r'!\[([^\]]*)\]\(([^)\s]+)\)(?!\{)')


def docx_name(stem: str, md_name: str) -> str:
    suffix = "_uz" if md_name.endswith(".uz.md") else ""
    return f"{stem}_{VERSION}_{DATE}{suffix}.docx"


def to_pandoc_markdown(text: str) -> str:
    """HTML-теги <img> pandoc в DOCX не переносит — переводим в ![](){width=…}."""
    def img(m: re.Match[str]) -> str:
        width_cm = 16 if int(m.group(3)) >= 600 else 7.5
        return f"![{m.group(2)}]({m.group(1)}){{width={width_cm}cm}}"

    text = IMG_TAG.sub(img, text)
    return MD_IMG.sub(lambda m: f"![{m.group(1)}]({m.group(2)}){{width=16cm}}", text)


def lean_reference(tmp_dir: Path) -> Path:
    """Стандартный reference.docx pandoc со стилями DOCX менеджера.

    Сам DOCX менеджера образцом не годится: pandoc переносит из него все картинки
    (≈6 МБ в каждый документ). Берём только word/styles.xml.
    """
    default = tmp_dir / "default.docx"
    with default.open("wb") as fh:
        subprocess.run(["pandoc", "--print-default-data-file", "reference.docx"],
                       check=True, stdout=fh)
    with zipfile.ZipFile(REFERENCE_DOC) as src:
        styles = src.read("word/styles.xml")
    lean = tmp_dir / "reference.docx"
    with zipfile.ZipFile(default) as zin, zipfile.ZipFile(lean, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = styles if item.filename == "word/styles.xml" else zin.read(item.filename)
            zout.writestr(item, data)
    return lean


def build(md_name: str, stem: str, lang: str, reference: Path) -> Path:
    src = HERE / md_name
    out = HERE / docx_name(stem, md_name)
    with tempfile.NamedTemporaryFile("w", suffix=".md", encoding="utf-8", delete=False) as tmp:
        tmp.write(to_pandoc_markdown(src.read_text(encoding="utf-8")))
        tmp_path = Path(tmp.name)
    cmd = [
        "pandoc", str(tmp_path),
        "--from", "markdown-implicit_figures-smart",
        "--resource-path", str(HERE),
        "--reference-doc", str(reference),
        "--metadata", f"lang={lang}",
        "-o", str(out),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        sys.exit(f"pandoc failed for {md_name}: {exc.stderr.strip()}")
    finally:
        tmp_path.unlink(missing_ok=True)
    return out


def main() -> None:
    if not REFERENCE_DOC.exists():
        sys.exit(f"Нет образца стилей: {REFERENCE_DOC.name}")
    with tempfile.TemporaryDirectory() as tmp:
        reference = lean_reference(Path(tmp))
        for md_name, (stem, lang) in MANUALS.items():
            out = build(md_name, stem, lang, reference)
            print(f"{md_name} -> {out.name} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
