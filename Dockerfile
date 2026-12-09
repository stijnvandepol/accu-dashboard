FROM python:3.12-slim

LABEL org.opencontainers.image.source="https://github.com/stijnvandepol/accu-dashboard"

# alleen de standaardbibliotheek; tzdata zodat de tijdzone altijd klopt
RUN pip install --no-cache-dir tzdata==2025.2 && mkdir /data

WORKDIR /app
COPY app/ /app/

ENV DASHBOARD_DB=/data/accu.db \
    DASHBOARD_PORT=8080 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('DASHBOARD_PORT', '8080'), timeout=4)"
CMD ["python", "server.py"]
