FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --system app && useradd --system --gid app app \
    && install -d -o app -g app /data
COPY app.py content.json examples.json make_credentials.py ./
COPY templates ./templates
COPY static ./static
RUN chmod -R a+rX /app
USER app
ENV DATA_DIR=/data
CMD ["gunicorn", "--no-control-socket", "--bind", "0.0.0.0:8000", "--workers", "2", "--timeout", "60", "app:create_app()"]
