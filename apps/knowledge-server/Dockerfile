FROM python:3.10-slim

#//- thiết lập thư mục làm việc và biến môi trường cơ bản
WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

#//- cài đặt các thư viện phụ thuộc
COPY requirements.txt .
RUN pip install --upgrade pip && \
    pip install -r requirements.txt

#//- sao chép mã nguồn knowledge-server
COPY . .

#//- mở cổng lắng nghe api của knowledge-server
EXPOSE 4008

#//- lệnh khởi chạy dịch vụ fastapi qua uvicorn
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "4008"]
