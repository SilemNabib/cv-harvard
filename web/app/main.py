"""cv.silemnabib.me: subir ofertas, responder preguntas, bajar el CV y seguir el estado.

Sin login: solo se llega por Tailscale. La IA la corre el worker en el host.
"""

import os
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import store

HERE = Path(__file__).parent
ORIGINS = {o.strip() for o in os.environ.get(
    "CV_ORIGINS", "https://cv.silemnabib.me").split(",") if o.strip()}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(labels=store.LABELS, sources=store.SOURCES, langs=store.LANGS,
                             short_date=store.short_date, ago=store.ago)


@app.middleware("http")
async def same_origin_posts(request: Request, call_next):
    """Sin login, un POST desde otra página (CSRF) podría crear postulaciones."""
    if request.method == "POST":
        origin = request.headers.get("origin")
        site = request.headers.get("sec-fetch-site")
        if (origin and origin not in ORIGINS) or site == "cross-site":
            return PlainTextResponse("Origen no permitido", status_code=403)
    return await call_next(request)


def render(request, name, status_code=200, **context):
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def not_found(request):
    return render(request, "error.html", 404, message="No encontré esa postulación. "
                  "Puede que la hayan renombrado o borrado.")


def to(app_, suffix=""):
    return RedirectResponse(f"/p/{quote(app_.id)}{suffix}", status_code=303)


@app.get("/healthz")
def healthz():
    return PlainTextResponse("ok" if store.APPLICATIONS.is_dir() else "sin applications/",
                             status_code=200 if store.APPLICATIONS.is_dir() else 503)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    try:
        summary = store.summary()
    except store.StoreError as error:
        return render(request, "error.html", 500, message=str(error))
    apps = {a.folder: a for a in store.all_apps()}
    groups = {"ask": [], "running": [], "ready": [], "sent": []}
    for item in sorted(summary["applications"], key=lambda a: a["folder"], reverse=True):
        app_ = apps.get(item["folder"])
        if not app_:
            continue
        row = {"app": app_, "item": item}
        status = item["status"]
        if status == "needs-input":
            row["pending"] = store.pending_questions(app_)
            groups["ask" if row["pending"] else "running"].append(row)
        elif status in store.IN_PROGRESS:
            row["percent"] = store.progress(app_)[1]
            groups["running"].append(row)
        elif status == "ready":
            groups["ready"].append(row)
        else:
            groups["sent"].append(row)
    return render(request, "inicio.html", groups=groups, total=summary["total"])


@app.get("/nueva", response_class=HTMLResponse)
def new_form(request: Request, modo: str = "link"):
    return render(request, "nueva.html", mode=modo if modo in ("link", "file", "text") else "link",
                  form={}, error=None)


@app.post("/nueva")
async def new_submit(request: Request, modo: str = Form("link"), link: str = Form(""),
                     texto: str = Form(""), archivo: UploadFile | None = None,
                     lang: str = Form(""), carta: str = Form(""), nota: str = Form("")):
    upload = None
    if modo == "file" and archivo is not None and archivo.filename:
        content = await archivo.read(store.MAX_UPLOAD + 1)
        upload = (archivo.filename, archivo.content_type or "", content)
    try:
        created = store.create(modo, link=link, text=texto, upload=upload, lang=lang,
                               cover_letter=bool(carta), note=nota)
    except store.StoreError as error:
        form = {"link": link, "texto": texto, "lang": lang, "carta": bool(carta), "nota": nota}
        return render(request, "nueva.html", 400, mode=modo, form=form, error=str(error))
    return to(created)


@app.get("/p/{ref}", response_class=HTMLResponse)
def detail(request: Request, ref: str):
    app_ = store.find(ref)
    if not app_:
        return not_found(request)
    status = app_.status
    if status == "needs-input":
        qs = store.questions(app_)
        if any(not q["answer"] for q in qs):
            return render(request, "preguntas.html", app=app_, questions=qs)
    if status in store.IN_PROGRESS or status == "needs-input":
        steps, percent = store.progress(app_)
        return render(request, "enviado.html", app=app_, steps=steps, percent=percent,
                      answered=status == "needs-input")
    return render(request, "resultado.html", app=app_, req=store.requirements(app_),
                  approach=store.approach(app_))


@app.get("/p/{ref}/preguntas", response_class=HTMLResponse)
def questions_form(request: Request, ref: str):
    """Para corregir respuestas ya enviadas mientras siga en needs-input."""
    app_ = store.find(ref)
    if not app_:
        return not_found(request)
    return render(request, "preguntas.html", app=app_, questions=store.questions(app_))


@app.post("/p/{ref}/respuestas")
async def answers_submit(request: Request, ref: str):
    app_ = store.find(ref)
    if not app_:
        return not_found(request)
    if app_.status != "needs-input":
        return to(app_)
    form = await request.form()
    skip = form.get("accion") == "saltar"
    answers = {}
    for q in store.questions(app_):
        text = str(form.get(f"r{q['n']}", "")).strip()
        answers[q["n"]] = text or (store.NO_ANSWER if skip else "")
    store.save_answers(app_, answers)
    return to(app_)


@app.get("/p/{ref}/estado", response_class=HTMLResponse)
def status_form(request: Request, ref: str):
    app_ = store.find(ref)
    if not app_:
        return not_found(request)
    return render(request, "estado.html", app=app_, options=store.TRACKING, error=None,
                  history=list(reversed(app_.meta.get("history") or [])))


@app.post("/p/{ref}/estado")
def status_submit(request: Request, ref: str, estado: str = Form(""),
                  comentario: str = Form(""), notas: str | None = Form(None)):
    app_ = store.find(ref)
    if not app_:
        return not_found(request)
    try:
        if estado and estado not in store.TRACKING:
            raise store.StoreError(f"Estado no permitido aquí: {estado}")
        if estado and (estado != app_.status or comentario.strip()):
            store.set_status(app_.folder, estado, comentario)
        if notas is not None and notas.strip() != (app_.meta.get("notes") or "").strip():
            store.set_notes(app_.folder, notas)
    except store.StoreError as error:
        return render(request, "estado.html", 400, app=app_, options=store.TRACKING,
                      error=str(error), history=list(reversed(app_.meta.get("history") or [])))
    return to(app_, "/estado")


@app.get("/p/{ref}/archivo/{name}")
def download(request: Request, ref: str, name: str):
    app_ = store.find(ref)
    if not app_:
        return not_found(request)
    allowed = dict(app_.downloads)
    if name not in allowed:
        return render(request, "error.html", 404, message="Ese archivo no existe (todavía).")
    if name.endswith(".md"):
        # Se ve en el navegador del celular en vez de descargarse.
        return FileResponse(app_.file(name), media_type="text/plain; charset=utf-8")
    return FileResponse(app_.file(name), media_type="application/pdf", filename=name,
                        content_disposition_type="inline")
