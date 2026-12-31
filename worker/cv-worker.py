#!/usr/bin/env python3
"""Worker de cv-data: procesa UNA postulación pendiente con `claude -p` y termina.

Lo lanza cada 2 minutos cv-worker.timer (systemd de usuario). En cada vuelta:
  1. Si hay un límite de uso activo, espera (no gasta nada).
  2. Elige la postulación más vieja entre las de `received`, las de `needs-input` con
     todas las respuestas escritas y las de `processing` que empezó él (o con más de
     un día ahí, que quedaron a medias): la lógica de .claude/skills/cv-pendientes.
  3. Corre `/cv-oferta applications/<carpeta>` en cv-data con Sonnet y permisos
     cerrados (sin usuario no hay a quién preguntar).
  4. Hace commit y push de esa carpeta y de data/ con la deploy key del worker.
  5. Avisa por ntfy si quedó en `ready` o `needs-input`.
  Si no hay nada que procesar, sube los cambios de seguimiento hechos en la web
  (estado y notas en meta.yaml de postulaciones ya generadas).

Configuración (variables de entorno, ver ~/.config/cv-worker/env):
  CLAUDE_CODE_OAUTH_TOKEN  token de `claude setup-token` (plan Pro, sin créditos de API)
  NTFY_URL                 https://ntfy.silemnabib.me/CV
  CV_WEB                   https://cv.silemnabib.me
  CV_DATA                  ~/cv-data
  CV_GIT_KEY               ~/.ssh/cv-data-worker (deploy key con escritura solo en cv-data)
  CV_MODEL                 sonnet
  CV_DRY_RUN               1 = solo dice qué haría (no corre claude, git ni ntfy)
"""

import fcntl
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml

HOME = Path.home()
DATA = Path(os.environ.get("CV_DATA", HOME / "cv-data")).expanduser()
APPLICATIONS = DATA / "applications"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", HOME / ".local/state")) / "cv-worker"
STATE = STATE_DIR / "state.json"
CLAUDE = os.environ.get("CLAUDE_BIN", str(HOME / ".local/bin/claude"))
MODEL = os.environ.get("CV_MODEL", "sonnet")
GIT_KEY = Path(os.environ.get("CV_GIT_KEY", HOME / ".ssh/cv-data-worker")).expanduser()
NTFY_URL = os.environ.get("NTFY_URL", "")
CV_WEB = os.environ.get("CV_WEB", "https://cv.silemnabib.me").rstrip("/")
DRY_RUN = os.environ.get("CV_DRY_RUN") == "1"

RUN_TIMEOUT = 45 * 60          # una postulación no debería pasar de esto
LIMIT_BACKOFF = 30 * 60        # si el límite no dice cuándo se reinicia
MAX_FAILURES = 3               # después de esto, deja la postulación y avisa

# Permisos definidos a mano: lo que no está aquí se niega (--permission-mode dontAsk).
# Escribir solo en applications/ y data/; Bash solo para generar el CV, cambiar el estado
# y renombrar la carpeta de la postulación.
ALLOWED_TOOLS = [
    "Read", "Glob", "Grep", "WebFetch",
    "Edit(applications/**)", "Edit(data/**)",
    "Write(applications/**)", "Write(data/**)",
    "Bash(python3 ~/cv-harvard/build.py:*)",
    f"Bash(python3 {HOME}/cv-harvard/build.py:*)",
    "Bash(python3 tools/postulaciones.py:*)",
    "Bash(mv applications/:*)",
]
NO_ANSWER = "(sin respuesta)"


def log(message):
    print(message, flush=True)


# ---------- estado del worker ----------

def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    if DRY_RUN:
        return
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2, ensure_ascii=False))


# ---------- postulaciones ----------

def read_meta(folder):
    try:
        return yaml.safe_load((folder / "meta.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as error:
        log(f"{folder.name}: meta.yaml ilegible ({error}); la salto")
        return None


def apps():
    for path in sorted(APPLICATIONS.glob("*/meta.yaml")):
        meta = read_meta(path.parent)
        if meta is not None:
            yield path.parent, meta


def find_by_id(app_id):
    return next(((f, m) for f, m in apps() if str(m.get("id")) == app_id), (None, None))


def ensure_id(folder, meta):
    """Las carpetas creadas a mano no traen id; sin él no se sigue un renombre."""
    if meta.get("id"):
        return str(meta["id"])
    app_id = f"{folder.name[:10].replace('-', '')}-{secrets.token_hex(3)}"
    if not DRY_RUN:
        path = folder / "meta.yaml"
        path.write_text(f"id: {app_id}\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    return app_id


def all_answered(folder):
    """needs-input lista para seguir: cada pregunta de analisis.md tiene texto en Respuesta:."""
    path = folder / "analisis.md"
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    match = re.search(r"^## Preguntas.*?$(.*?)(?=^## |\Z)", text, flags=re.M | re.S)
    if not match:
        return False
    answers = re.findall(r"^\s*Respuesta:[ \t]*(.*)$", match[1], flags=re.M)
    return bool(answers) and all(a.strip() for a in answers)


def last_change(meta, folder):
    dates = [str(h.get("date")) for h in (meta.get("history") or []) if h.get("date")]
    try:
        return date.fromisoformat(max(dates) if dates else folder.name[:10])
    except ValueError:
        return date.today()


def pick(state):
    """La postulación que toca, o None. Devuelve (carpeta, meta, motivo)."""
    current = state.get("current")
    if current:
        folder, meta = find_by_id(current["id"])
        if folder:
            status = meta.get("status")
            if status in ("received", "processing") or (status == "needs-input" and all_answered(folder)):
                return folder, meta, "retomo la que quedó a medias"
        state.pop("current", None)

    failures = state.get("failures", {})
    stale = date.today() - timedelta(days=1)
    candidates = []
    for folder, meta in apps():
        status = meta.get("status") or "received"
        tries = failures.get(str(meta.get("id") or folder.name), 0)
        if tries >= MAX_FAILURES:
            continue
        if status == "received":
            candidates.append((folder, meta, "nueva" if not tries else f"reintento {tries + 1}"))
        elif status == "needs-input" and all_answered(folder):
            candidates.append((folder, meta, "con respuestas"))
        elif status == "processing" and tries:
            candidates.append((folder, meta, f"reintento {tries + 1}"))
        elif status == "processing" and last_change(meta, folder) < stale:
            candidates.append((folder, meta, "en processing desde hace más de un día"))
    return candidates[0] if candidates else None


# ---------- claude ----------

def limit_reset(text):
    """Si el texto es un aviso de límite de uso, la hora (epoch) en que se puede reintentar."""
    lowered = text.lower()
    if "limit" not in lowered or not any(w in lowered for w in ("usage", "hit your", "reset", "rate")):
        return None
    if m := re.search(r"\|(\d{10})\b", text):
        return int(m[1])
    if m := re.search(r"resets?\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]m)", lowered):
        hour = int(m[1]) % 12 + (12 if m[3] == "pm" else 0)
        now = datetime.now()
        reset = now.replace(hour=hour, minute=int(m[2] or 0), second=0, microsecond=0)
        if reset <= now:
            reset += timedelta(days=1)
        return int(reset.timestamp()) + 60
    return int(time.time()) + LIMIT_BACKOFF


def run_claude(folder):
    command = [
        CLAUDE, "-p", f"/cv-oferta applications/{folder.name}",
        "--model", MODEL,
        "--output-format", "json",
        "--permission-mode", "dontAsk",
        "--allowedTools", *ALLOWED_TOOLS,
        # Sin los ajustes ni plugins de usuario (ahí vivirían fast mode o MCPs como
        # Infisical); los skills del proyecto sí se cargan.
        "--setting-sources", "project,local",
        "--settings", json.dumps({"fastMode": False}),
        "--strict-mcp-config",
    ]
    log(f"claude -p /cv-oferta applications/{folder.name} --model {MODEL}")
    if DRY_RUN:
        return {"dry_run": True}, ""
    try:
        result = subprocess.run(command, cwd=DATA, capture_output=True, text=True,
                                timeout=RUN_TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"is_error": True, "result": f"timeout de {RUN_TIMEOUT // 60} min"}, ""
    raw = (result.stdout or "") + "\n" + (result.stderr or "")
    try:
        output = json.loads(result.stdout)
    except ValueError:
        output = {"is_error": True, "result": raw.strip()[-2000:]}
    if result.returncode != 0:
        output["is_error"] = True
    return output, raw


# ---------- git ----------

def git(*args, check=True):
    env = dict(os.environ, GIT_SSH_COMMAND=f"ssh -i {GIT_KEY} -o IdentitiesOnly=yes -o BatchMode=yes")
    result = subprocess.run(["git", *args], cwd=DATA, capture_output=True, text=True, env=env)
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {(result.stderr or result.stdout).strip()}")
    return result


def commit_and_push(old_name, folder, meta):
    paths = {f"applications/{folder.name}", "data"}
    # La carpeta vieja solo si existe o git la conoce (si nunca se hizo commit y se renombró,
    # `git add` falla con un pathspec que no coincide).
    old = f"applications/{old_name}"
    if (DATA / old).exists() or (not DRY_RUN and git("ls-files", "--", old, check=False).stdout.strip()):
        paths.add(old)
    paths = sorted(paths)
    if DRY_RUN:
        log(f"git add -A -- {' '.join(paths)} && git commit && git push")
        return True
    git("add", "-A", "--", *paths)
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        log("sin cambios para commit")
        return True
    status = meta.get("status")
    who = " ".join(x for x in (meta.get("company"), meta.get("role")) if x) or folder.name
    subject = {
        "ready": f"feat(applications): add tailored CV for {who}",
        "needs-input": f"chore(applications): analyze {who}, questions pending",
    }.get(status, f"chore(applications): update {who} ({status})")
    body = []
    if git("diff", "--cached", "--quiet", "--", "data", check=False).returncode != 0:
        body.append("Adds the user's answers to the master profile in data/.")
    body.append(f"Processed by cv-worker with claude -p ({MODEL}).")
    git("-c", "user.name=cv-worker", "commit", "-q", "-m", subject, "-m", "\n".join(body))
    log(f"commit: {subject}")
    push()
    log("push hecho")
    return True


TRACKING = {"ready", "sent", "interview", "offer", "rejected", "no-response"}


def push():
    if git("push", "-q", "origin", "HEAD", check=False).returncode != 0:
        git("pull", "-q", "--rebase", "--autostash", "origin", "HEAD")
        git("push", "-q", "origin", "HEAD")


def sync_tracking():
    """Commit de los cambios de seguimiento hechos en la web (estado y notas en meta.yaml).

    Solo postulaciones ya generadas (ready o posterior) cuyo único cambio es meta.yaml:
    así no se mete en algo que estés editando a mano en una sesión.
    """
    out = git("status", "--porcelain", "-z", "--untracked-files=all", "--", "applications").stdout
    changed = {}
    for entry in filter(None, out.split("\0")):
        path = entry[3:]
        parts = path.split("/")
        if len(parts) >= 3:
            changed.setdefault(parts[1], []).append((entry[:2], "/".join(parts[2:])))

    lines = []
    for name, files in sorted(changed.items()):
        if [f for _, f in files] != ["meta.yaml"] or files[0][0] == "??":
            continue
        meta = read_meta(APPLICATIONS / name) or {}
        status = meta.get("status")
        if status not in TRACKING:
            continue
        before = git("show", f"HEAD:applications/{name}/meta.yaml", check=False)
        old = (yaml.safe_load(before.stdout) or {}) if before.returncode == 0 else {}
        who = meta.get("company") or name
        if old.get("status") != status:
            lines.append((f"mark {who} as {status}", name))
        elif (old.get("notes") or "") != (meta.get("notes") or ""):
            lines.append((f"update notes for {who}", name))
        else:
            lines.append((f"update tracking for {who}", name))
    if not lines:
        return
    if DRY_RUN:
        log(f"seguimiento: {[l for l, _ in lines]}")
        return
    git("add", "--", *[f"applications/{name}/meta.yaml" for _, name in lines])
    subject = (f"chore(applications): {lines[0][0]}" if len(lines) == 1
               else f"chore(applications): update tracking for {len(lines)} applications")
    body = "\n".join(f"- {text}" for text, _ in lines) if len(lines) > 1 else ""
    body += ("\n\n" if body else "") + "Changed from the web; committed by cv-worker."
    git("-c", "user.name=cv-worker", "commit", "-q", "-m", subject, "-m", body)
    push()
    log(f"commit: {subject}")


# ---------- ntfy ----------

def notify(title, message, app_id=None, priority=3, tags=()):
    if not NTFY_URL:
        return
    server, topic = NTFY_URL.rstrip("/").rsplit("/", 1)
    payload = {"topic": topic, "title": title, "message": message,
               "priority": priority, "tags": list(tags)}
    if app_id:
        payload["click"] = f"{CV_WEB}/p/{app_id}"
    if DRY_RUN:
        log(f"ntfy: {payload}")
        return
    request = urllib.request.Request(server, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=15).read()
    except OSError as error:
        log(f"ntfy falló: {error}")


def count_pending_questions(folder):
    path = folder / "analisis.md"
    if not path.is_file():
        return 0
    return len(re.findall(r"^\s*Respuesta:[ \t]*$", path.read_text(encoding="utf-8"), flags=re.M))


# ---------- vuelta ----------

def main():
    if not APPLICATIONS.is_dir():
        sys.exit(f"No existe {APPLICATIONS}")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(STATE_DIR / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("otra vuelta sigue corriendo")
        return

    state = load_state()
    if time.time() < state.get("not_before", 0):
        log(f"límite de uso: espero hasta {datetime.fromtimestamp(state['not_before']):%H:%M}")
        return

    chosen = pick(state)
    if not chosen:
        # Sin nada que procesar: sube lo que cambiaste en la web (estado, notas).
        try:
            sync_tracking()
        except RuntimeError as error:
            log(str(error))
            if not state.get("sync_failed"):
                notify("CV: falló el commit de seguimiento", str(error)[:500], tags=["warning"])
                state["sync_failed"] = True
                save_state(state)
        else:
            if state.pop("sync_failed", None):
                save_state(state)
        return
    folder, meta, reason = chosen
    app_id = ensure_id(folder, meta)
    old_name = folder.name
    log(f"{old_name} [{meta.get('status')}]: {reason}")
    state["current"] = {"id": app_id, "folder": old_name, "started": int(time.time())}
    save_state(state)

    output, raw = run_claude(folder)
    if DRY_RUN:
        commit_and_push(old_name, folder, meta)
        notify("CV listo: (prueba)", "dry run", app_id)
        return

    for denial in output.get("permission_denials") or []:
        log(f"permiso negado: {json.dumps(denial, ensure_ascii=False)[:300]}")

    text = str(output.get("result") or "")
    reset = limit_reset(text) if output.get("is_error") else None
    if reset is None and output.get("is_error"):
        reset = limit_reset(raw)
    if reset:
        state["not_before"] = reset
        save_state(state)  # `current` se queda: la retoma después del límite
        log(f"límite de uso alcanzado; reintento a las {datetime.fromtimestamp(reset):%H:%M}")
        notify("CV en pausa", f"Llegué al límite de uso de Claude. Sigo a las "
               f"{datetime.fromtimestamp(reset):%H:%M}.", app_id, priority=2, tags=["hourglass"])
        return

    new_folder, new_meta = find_by_id(app_id)
    if new_folder is None:
        log(f"no encuentro la postulación {app_id} después de procesarla")
        new_folder, new_meta = folder, meta
    status = new_meta.get("status")
    log(f"{new_folder.name}: {status}" + (f" · {text[:300]}" if output.get("is_error") else ""))

    try:
        commit_and_push(old_name, new_folder, new_meta)
    except RuntimeError as error:
        log(str(error))
        notify("CV: falló el push", f"{new_folder.name}: {error}"[:500], app_id, tags=["warning"])

    state.pop("current", None)
    failures = state.setdefault("failures", {})
    who = new_meta.get("company") or new_folder.name
    if status == "ready":
        failures.pop(app_id, None)
        match = new_meta.get("match")
        notify(f"CV listo: {who}", " · ".join(x for x in (
            new_meta.get("role"), f"coincidencia {match} %" if match is not None else "") if x),
            app_id, tags=["white_check_mark"])
    elif status == "needs-input":
        failures.pop(app_id, None)
        n = count_pending_questions(new_folder)
        notify(f"Preguntas: {who}", f"{n} pregunta{'s' if n != 1 else ''} antes de armar el CV",
               app_id, priority=4, tags=["question"])
    else:
        failures[app_id] = failures.get(app_id, 0) + 1
        log(f"terminó en {status}; intento {failures[app_id]} de {MAX_FAILURES}")
        if failures[app_id] >= MAX_FAILURES:
            notify(f"CV falló: {who}", f"Quedó en {status} después de {MAX_FAILURES} intentos. "
                   "Revísala con /cv-oferta en una sesión.", app_id, tags=["x"])
    save_state(state)


if __name__ == "__main__":
    main()
