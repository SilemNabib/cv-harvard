# cv-web

Web privada de `cv.silemnabib.me`: subir ofertas, responder las preguntas de `analisis.md`, bajar el CV y cambiar el estado. No corre IA; eso lo hace el worker en el host.

- FastAPI + plantillas Jinja, sin JavaScript.
- Lee y escribe `cv-data` montado en `CV_DATA` (por defecto `/data`). Estados y resumen con `tools/postulaciones.py` de ese repo.
- Cada postulación creada aquí lleva `id` en `meta.yaml`; las rutas `/p/<id>` siguen funcionando cuando el worker renombra la carpeta.
- Sin login: solo se llega por Tailscale. Los POST de otro origen se rechazan (`CV_ORIGINS`).

Probar en local:

```bash
pip install -r requirements.txt
CV_DATA=~/cv-data CV_ORIGINS=http://127.0.0.1:8000 uvicorn app.main:app --reload
```

La imagen la publica `.github/workflows/web-image.yml` en `ghcr.io/silemnabib/cv-web:sha-<commit>`.
