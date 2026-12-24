#!/bin/zsh
# เปิด Lamai Karaoke: ./start.sh
#   บน Mac:            http://localhost:8765
#   มือถือผ่าน Wi-Fi บ้าน: เลือก "Wi-Fi บ้าน" ในหน้า QR
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
command -v uv >/dev/null || { echo "ต้องติดตั้ง uv ก่อน: brew install uv"; exit 1; }
command -v ffmpeg >/dev/null || { echo "ต้องติดตั้ง ffmpeg ก่อน: brew install ffmpeg"; exit 1; }
PORT=${PORT:-8765}
uv sync -q || exit 1

# A short-lived child handles each eligible Mac lookup. No Dock app or second server.
prepare_provider() {
  local src=mac/LamaiProvider.swift bin=mac/build/LamaiProvider staging
  [[ $OSTYPE == darwin* && -f $src ]] || return 1
  [[ -x $bin && ! -L $bin && $bin -nt $src ]] && return 0
  xcode-select -p >/dev/null 2>&1 && command -v swiftc >/dev/null || return 1
  mkdir -p mac/build || return 1
  staging=$(mktemp -d mac/build/provider.XXXXXXXX) || return 1
  if swiftc -O -swift-version 5 -parse-as-library "$src" -o "$staging/helper" &&
     mv -f "$staging/helper" "$bin"; then
    rmdir "$staging"
    return 0
  fi
  rm -f "$staging/helper"
  rmdir "$staging"
  return 1
}
export LAMAI_MAC_HELPER=${LAMAI_MAC_HELPER:-1}
case $LAMAI_MAC_HELPER in
  1|local)
    if prepare_provider; then
      echo "Mac lyrics helper ready ($LAMAI_MAC_HELPER)"
    else
      echo "Mac lyrics helper unavailable; continuing with standard providers." >&2
      export LAMAI_MAC_HELPER=0
    fi ;;
  *) export LAMAI_MAC_HELPER=0 ;;
esac

echo "Lamai Karaoke"
echo "  บน Mac:   http://localhost:$PORT"

(sleep 2 && open "http://localhost:$PORT") &
exec uv run uvicorn server.app:app --host 0.0.0.0 --port "$PORT"
