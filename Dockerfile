FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BILINGUAL_DB=/data/handout.db

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py layout.py quiz.py seed_demo.py ./
COPY templates ./templates

RUN mkdir -p /data && chown -R 1001:1001 /app /data

USER 1001:1001

EXPOSE 8000
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "app:app"]
