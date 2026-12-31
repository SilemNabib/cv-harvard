# Web de cv.silemnabib.me. cv-data se monta en /data (hostPath en k3s).
FROM python:3.14-slim

# tzdata: con TZ=America/Bogota, las carpetas AAAA-MM-DD-oferta-HHMM y el historial quedan en hora local.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CV_DATA=/data TZ=America/Bogota
# Mismo uid que staruser en polaris: los archivos que crea la web son del usuario, y el worker y git los leen sin problemas.
USER 1000:1000
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
