FROM python:3.12-slim

WORKDIR /app

COPY server/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY server/app /app/app
COPY src /app/src_bundle

ENV MICROSTAT_SRC_DIR=/app/src_bundle
ENV MICROSTAT_DB_PATH=/data/microstat.db

VOLUME ["/data"]
EXPOSE 8080

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
