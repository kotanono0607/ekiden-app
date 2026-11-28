FROM python:3.12-slim

WORKDIR /app
ENV TZ=Asia/Tokyo
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# ★1台・1プロセス（写しをメモリに持つため）。合言葉と SECRET_KEY は Cloud Run の環境変数（Secret Manager）で渡す
CMD exec gunicorn --bind :$PORT --workers 1 --threads 8 --timeout 0 main:app
