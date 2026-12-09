FROM python:3.12-slim

# alleen de standaardbibliotheek; tzdata zodat de tijdzone altijd klopt
RUN pip install --no-cache-dir tzdata==2025.2 && mkdir /data

WORKDIR /app
COPY app/ /app/

ENV DASHBOARD_DB=/data/accu.db \
    DASHBOARD_PORT=8080 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)"
CMD ["python", "server.py"]
