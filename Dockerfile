FROM python:3.11-slim
WORKDIR /app
COPY . .
EXPOSE 8000
ENV HOST=0.0.0.0
ENV PORT=8000
CMD ["python", "_framework/http_server.py"]