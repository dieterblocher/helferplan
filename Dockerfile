FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data TZ=Europe/Berlin \
    FORWARDED_ALLOW_IPS="*"
WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && useradd -r -u 1000 -m helferplan \
 && mkdir -p /data && chown helferplan /data

COPY app ./app
COPY seed ./seed

ARG GIT_COMMIT=
ENV GIT_COMMIT=$GIT_COMMIT
LABEL org.opencontainers.image.title="helferplan" org.opencontainers.image.revision=$GIT_COMMIT

USER helferplan
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')" || exit 1

# --proxy-headers: echte Client-IP von Traefik (Rate-Limit, Protokoll).
# Welchem Proxy geglaubt wird, steht in FORWARDED_ALLOW_IPS (uvicorn liest die Variable selbst).
# "*" passt nur, wenn der Container ausschließlich über Traefik erreichbar ist.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
