FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 tesseract-ocr tesseract-ocr-aze tesseract-ocr-eng tesseract-ocr-rus && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# A failing test stops the build, so the previous version keeps running
RUN DJANGO_DEBUG=1 DATABASE_URL= python manage.py makemigrations registry --check --dry-run
RUN DJANGO_DEBUG=1 DATABASE_URL= python manage.py test registry
RUN chmod +x /app/entrypoint.sh
EXPOSE 10000
ENTRYPOINT ["/app/entrypoint.sh"]
