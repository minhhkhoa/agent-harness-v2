#!/bin/bash
#//- khởi chạy knowledge-server trên linux/macos
export PYTHONUNBUFFERED=1
exec uvicorn knowledge_server.main:app --host 0.0.0.0 --port 4008 --workers 2
