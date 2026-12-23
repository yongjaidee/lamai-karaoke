#!/bin/zsh
# เปิด Lamai Karaoke: ./start.sh
#   บน Mac:            http://localhost:8765
#   มือถือผ่าน Wi-Fi บ้าน: เลือก "Wi-Fi บ้าน" ในหน้า QR
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
command -v uv >/dev/null || { echo "ต้องติดตั้ง uv ก่อน: brew install uv"; exit 1; }
command -v ffmpeg >/dev/null || { echo "ต้องติดตั้ง ffmpeg ก่อน: brew install ffmpeg"; exit 1; }
PORT=${PORT:-8765}
uv sync -q

echo "Lamai Karaoke"
echo "  บน Mac:   http://localhost:$PORT"

(sleep 2 && open "http://localhost:$PORT") &
exec uv run uvicorn server.app:app --host 0.0.0.0 --port "$PORT"
