"""Acceso a las postulaciones de cv-data (montado en CV_DATA).

La web nunca guarda nombres de carpeta: el worker las renombra cuando sabe la
empresa y el cargo, así que cada consulta lista applications/ de nuevo. El
`id` de meta.yaml es lo que no cambia.
"""

import json
import os
import re
import secrets
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import yaml

DATA = Path(os.environ.get("CV_DATA", "/data"))
APPLICATIONS = DATA / "applications"
SCRIPT = DATA / "tools" / "postulaciones.py"

MAX_UPLOAD = 10 * 1024 * 1024
NO_ANSWER = "(sin respuesta)"

IN_PROGRESS = ("received", "processing")
SENT = ("sent", "interview", "offer", "rejected", "no-response")
# Estados que se eligen en la pantalla Estado (los anteriores los pone el worker).
TRACKING = ["ready", "sent", "interview", "offer", "rejected", "no-response"]
LABELS = {
    "received": "En cola",
    "processing": "En proceso",
    "needs-input": "Necesita respuesta",
    "ready": "Lista",
    "sent": "Enviada",
    "interview": "Entrevista",
    "offer": "Oferta",
    "rejected": "Rechazada",
    "no-response": "Sin respuesta",
}
SOURCES = {"link": "Link", "pdf": "PDF", "image": "Imagen", "text": "Texto pegado"}
LANGS = {"es": "Español", "en": "Inglés"}
MONTHS = "ene feb mar abr may jun jul ago sep oct nov dic".split()


class StoreError(Exception):
    pass


# ---------- postulaciones.py ----------

def _script(*args):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=DATA, capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        raise StoreError((result.stderr or result.stdout).strip() or "postulaciones.py falló")
    return result.stdout


def summary():
    return json.loads(_script("json"))


def set_status(folder, status, note=""):
    args = ["set", folder, status]
    if note.strip():
        args += ["--note", note.strip()]
    _script(*args)


def set_notes(folder, text):
    _script("note", folder, text.strip())


# ---------- carpetas ----------

@dataclass
class App:
    folder: str
    meta: dict
    path: Path = field(repr=False)

    @property
    def id(self):
        return str(self.meta.get("id") or self.folder)

    @property
    def status(self):
        return self.meta.get("status") or "received"

    @property
    def title(self):
        return self.meta.get("company") or "Oferta sin leer"

    @property
    def role(self):
        return self.meta.get("role") or ""

    def file(self, name):
        return self.path / name

    @property
    def downloads(self):
        """Archivos que se pueden bajar, con su etiqueta."""
        options = [
            (f"{self.folder}.pdf", "CV PDF"),
            (f"{self.folder}-letter.pdf", "Carta"),
            (f"{self.folder}.md", "Markdown"),
            (f"{self.folder}-letter.md", "Carta MD"),
            ("oferta.md", "Oferta"),
            ("analisis.md", "Análisis"),
        ]
        return [(name, label) for name, label in options if (self.path / name).is_file()]

    @property
    def has_letter(self):
        return (self.path / f"{self.folder}-letter.pdf").is_file()


def _read_meta(path):
    try:
        return yaml.safe_load((path / "meta.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def all_apps():
    return [App(p.parent.name, _read_meta(p.parent), p.parent)
            for p in sorted(APPLICATIONS.glob("*/meta.yaml"))]


def find(ref):
    """Busca por id de meta.yaml o, si no tiene, por nombre de carpeta."""
    for app in all_apps():
        if ref in (app.id, app.folder):
            return app
    return None


def _q(text):
    """Texto como string YAML entre comillas dobles (JSON es YAML válido)."""
    return json.dumps(text or "", ensure_ascii=False)


def _safe_name(name, fallback):
    stem = re.sub(r"[^a-z0-9._-]+", "-", Path(name or "").name.lower()).strip("-.")
    return stem or fallback


def create(kind, *, link="", text="", upload=None, lang="", cover_letter=False, note=""):
    """Crea applications/AAAA-MM-DD-oferta-HHMM/ con oferta/ y meta.yaml en received.

    `upload` es (nombre, tipo MIME, bytes). Devuelve la App creada.
    """
    if kind == "link":
        link = link.strip()
        if not re.match(r"^https?://\S+$", link):
            raise StoreError("El link debe empezar con http:// o https://")
        source = "link"
    elif kind == "text":
        if not text.strip():
            raise StoreError("Pega el texto de la oferta")
        source = "text"
    elif kind == "file":
        if not upload or not upload[2]:
            raise StoreError("Elige un PDF o una imagen")
        name, mime, content = upload
        if len(content) > MAX_UPLOAD:
            raise StoreError("El archivo pasa de 10 MB")
        if mime == "application/pdf" or name.lower().endswith(".pdf"):
            source = "pdf"
        elif mime.startswith("image/"):
            source = "image"
        else:
            raise StoreError("Solo PDF o imágenes")
    else:
        raise StoreError("Tipo de entrada desconocido")

    now = datetime.now()
    base = f"{now:%Y-%m-%d}-oferta-{now:%H%M}"
    folder, n = base, 2
    while (APPLICATIONS / folder).exists():
        folder, n = f"{base}-{n}", n + 1
    path = APPLICATIONS / folder
    (path / "oferta").mkdir(parents=True)

    if source == "link":
        (path / "oferta" / "link.txt").write_text(link + "\n", encoding="utf-8")
    elif source == "text":
        (path / "oferta" / "texto.md").write_text(text.strip() + "\n", encoding="utf-8")
    else:
        ext = ".pdf" if source == "pdf" else (Path(name).suffix.lower() or ".jpg")
        target = _safe_name(name, "oferta" + ext)
        (path / "oferta" / target).write_bytes(content)

    app_id = f"{now:%Y%m%d-%H%M}-{secrets.token_hex(2)}"
    meta = "\n".join([
        f"id: {app_id}",
        'company: ""',
        'role: ""',
        f"url: {_q(link if source == 'link' else '')}",
        f"source: {source}",
        f"lang: {lang if lang in LANGS else _q('')}",
        f"cover_letter: {'true' if cover_letter else 'false'}",
        f"note: {_q(note.strip())}",
        "status: received",
        "match:",
        "history:",
        f"  - {{ date: {date.today().isoformat()}, status: received }}",
        'notes: ""',
        "",
    ])
    yaml.safe_load(meta)  # nunca dejar un meta.yaml inválido
    (path / "meta.yaml").write_text(meta, encoding="utf-8")
    return App(folder, yaml.safe_load(meta), path)


# ---------- analisis.md ----------

def _section(text, title):
    """Líneas de la sección `## <title>…` hasta el siguiente `## `."""
    lines = text.split("\n")
    start = next((i for i, l in enumerate(lines) if l.lower().startswith("## " + title.lower())), None)
    if start is None:
        return start, []
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start, lines[start + 1:end]


QUESTION = re.compile(r"^(\d+)\.\s+(.*)$")
ANSWER = re.compile(r"^(\s*)Respuesta:\s?(.*)$")


def questions(app):
    """Preguntas de analisis.md: [{n, text, answer}]."""
    path = app.file("analisis.md")
    if not path.is_file():
        return []
    _, lines = _section(path.read_text(encoding="utf-8"), "Preguntas")
    result, current, in_answer = [], None, False
    for line in lines:
        if m := QUESTION.match(line):
            current = {"n": int(m[1]), "text": m[2].strip(), "answer": ""}
            result.append(current)
            in_answer = False
        elif current is None:
            continue
        elif m := ANSWER.match(line):
            current["answer"] = m[2].strip()
            in_answer = True
        elif in_answer and line.strip() and line[:1].isspace():
            current["answer"] = (current["answer"] + "\n" + line.strip()).strip()
        elif not in_answer and line.strip():
            current["text"] += " " + line.strip()
    return result


def pending_questions(app):
    return sum(1 for q in questions(app) if not q["answer"])


def save_answers(app, answers):
    """Escribe cada respuesta después de su `Respuesta:`. `answers` = {n: texto}."""
    path = app.file("analisis.md")
    lines = path.read_text(encoding="utf-8").split("\n")
    start, section = _section("\n".join(lines), "Preguntas")
    if start is None:
        raise StoreError("analisis.md no tiene sección de preguntas")
    out, current, i = lines[: start + 1], None, 0
    while i < len(section):
        line = section[i]
        if m := QUESTION.match(line):
            current = int(m[1])
        if (m := ANSWER.match(line)) and current in answers:
            indent = m[1]
            parts = [p.strip() for p in answers[current].strip().splitlines() if p.strip()]
            out.append(f"{indent}Respuesta: {parts[0] if parts else ''}".rstrip())
            out += [f"{indent}  {p}" for p in parts[1:]]
            i += 1
            # Salta la respuesta anterior (líneas sangradas que la continuaban).
            while i < len(section) and section[i].strip() and section[i][:1].isspace() \
                    and not ANSWER.match(section[i]):
                i += 1
            continue
        out.append(line)
        i += 1
    out += lines[start + 1 + len(section):]
    path.write_text("\n".join(out), encoding="utf-8")


def requirements(app):
    """Tabla de requisitos: {'met': [...], 'partial': [...], 'gaps': [...]}."""
    result = {"met": [], "partial": [], "gaps": []}
    path = app.file("analisis.md")
    if not path.is_file():
        return result
    _, lines = _section(path.read_text(encoding="utf-8"), "Requisitos")
    for line in lines:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3 or set(cells[0]) <= {"-", ":", " "} or cells[0].lower() == "requisito":
            continue
        answer = cells[2].lower()
        if answer.startswith(("sí", "si", "yes")):
            result["met"].append(cells[0])
        elif answer.startswith("no"):
            result["gaps"].append(cells[0])
        else:
            result["partial"].append(cells[0])
    return result


def approach(app):
    """Líneas de "Enfoque del CV", para "Qué ajustó Claude"."""
    path = app.file("analisis.md")
    if not path.is_file():
        return []
    _, lines = _section(path.read_text(encoding="utf-8"), "Enfoque")
    return [l.strip().lstrip("-*· ").strip() for l in lines if l.strip()]


# ---------- progreso y fechas ----------

STEPS = [
    ("Recibida", "Guardada en applications/"),
    ("Oferta leída", "Transcrita y limpia en oferta.md"),
    ("Cruzando con tu perfil", "Requisitos, coincidencia y brechas"),
    ("Generando CV", "Variante, textos ajustados y PDF"),
    ("Listo para revisar", "Te llega una notificación"),
]


def progress(app):
    """Pasos del prototipo, deducidos de los archivos que ya existen."""
    done = [
        True,
        app.file("oferta.md").is_file(),
        app.file("analisis.md").is_file(),
        app.file("variant.yaml").is_file(),
        app.file(f"{app.folder}.pdf").is_file() and app.status not in IN_PROGRESS,
    ]
    at = next((i for i, d in enumerate(done) if not d), len(done))
    steps = []
    for i, (title, detail) in enumerate(STEPS):
        if i == 0 and app.status == "received":
            detail = "En cola: el worker la toma en unos minutos"
        steps.append({"title": title, "detail": detail,
                      "state": "done" if i < at else "current" if i == at else "todo"})
    return steps, round(100 * at / len(STEPS))


def short_date(value):
    try:
        d = date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    return f"{d.day} {MONTHS[d.month - 1]}"


def ago(app):
    """Hace cuánto cambió meta.yaml (las fechas del historial no tienen hora)."""
    try:
        seconds = datetime.now().timestamp() - app.file("meta.yaml").stat().st_mtime
    except OSError:
        return ""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "hace un momento"
    if minutes < 60:
        return f"hace {minutes} min"
    if minutes < 48 * 60:
        return f"hace {minutes // 60} h"
    return f"hace {minutes // 1440} días"
