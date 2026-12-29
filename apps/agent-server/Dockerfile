#//- dockerfile đóng gói dịch vụ agent-server chạy local/docker
FROM python:3.11-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

#//- cài đặt dependencies từ pyproject.toml trước để tận dụng docker layer cache
COPY pyproject.toml .
COPY app ./app
RUN pip install --upgrade pip && \
    pip install --no-cache-dir .

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
