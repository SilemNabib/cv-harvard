# cv-worker

Procesa las postulaciones de `cv-data` sin usuario: un servicio systemd de usuario en polaris que corre `claude -p "/cv-oferta applications/<carpeta>"`, hace commit y push, y avisa por ntfy.

- **Una por vuelta.** El timer lo lanza 2 minutos después de que terminó la vuelta anterior. Elige la más vieja entre `received`, `needs-input` con todas las respuestas y `processing` a medias (la lógica de `/cv-pendientes`).
- **Modelo:** Sonnet, para cuidar el límite semanal del plan Pro. Sin ajustes de usuario (`--setting-sources project,local`, `fastMode: false`) ni MCPs.
- **Permisos:** con `--permission-mode dontAsk` se niega todo lo que no esté en `ALLOWED_TOOLS`. Lee todo; escribe solo en `applications/` y `data/`; Bash solo para `build.py`, `tools/postulaciones.py` y `mv applications/…`.
- **Límite de uso:** guarda la hora de reinicio en `~/.local/state/cv-worker/state.json`, avisa y la retoma después.
- **Fallos:** 3 intentos por postulación; después avisa y la deja.
- **Git:** solo la carpeta de la postulación y `data/`, como `cv-worker`, con la deploy key `~/.ssh/cv-data-worker`.
- **Seguimiento:** en las vueltas sin nada que procesar, sube los cambios de estado y notas hechos en la web (`meta.yaml` de postulaciones en `ready` o posterior, si es lo único que cambió en esa carpeta).

## Instalar

```bash
mkdir -p ~/.config/cv-worker && cp env.example ~/.config/cv-worker/env && chmod 600 ~/.config/cv-worker/env
systemctl --user link ~/cv-harvard/worker/cv-worker.service
systemctl --user enable --now ~/cv-harvard/worker/cv-worker.timer
```

## Operar

```bash
journalctl --user -u cv-worker -f                        # qué está haciendo
systemctl --user start cv-worker                         # una vuelta ya, sin esperar al timer
CV_DRY_RUN=1 python3 ~/cv-harvard/worker/cv-worker.py    # qué haría, sin correr nada
rm ~/.local/state/cv-worker/state.json                   # olvidar límites y fallos
```
