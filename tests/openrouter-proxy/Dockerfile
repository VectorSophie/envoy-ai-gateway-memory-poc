FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir \
    fastapi==0.136.1 \
    starlette==1.3.1 \
    "uvicorn[standard]==0.30.6" \
    "httpx<0.28" \
    openai==1.54.0

COPY app.py /app/app.py

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
