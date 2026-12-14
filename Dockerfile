FROM python:3.12-slim

ARG PIP_INDEX_URL=https://pypi.org/simple

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    NIHONGO_HOST=0.0.0.0 \
    NIHONGO_PORT=8765 \
    NIHONGO_DB_PATH=/app/data/nihongo_hub.db

COPY requirements.txt .
RUN pip install --no-cache-dir -i ${PIP_INDEX_URL} --retries 5 --timeout 60 -r requirements.txt

COPY app ./app
COPY static ./static
COPY data/seed_sources ./data/seed_sources
COPY NOTICE.md README.md ./

EXPOSE 8765

# Initialize DB & seed on first boot if database does not exist yet
CMD ["sh", "-c", "if [ ! -f \"$NIHONGO_DB_PATH\" ]; then python -m app.seed.importer; fi && uvicorn app.main:app --host ${NIHONGO_HOST} --port ${NIHONGO_PORT}"]
