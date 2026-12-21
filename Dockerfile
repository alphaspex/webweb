FROM python:3.11-slim

ENV HOST=0.0.0.0 \
    PORT=8000 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pages/ ./pages/
COPY server/ ./server/
COPY assets/ ./assets/
COPY registry.json ./registry.json
COPY placement_graph.json ./placement_graph.json
COPY client_requirements.json ./client_requirements.json
COPY product_manifest.json ./product_manifest.json

RUN pip install --no-cache-dir -r client_requirements.json

EXPOSE 8000

CMD ["python", "_framework/http_server.py"]