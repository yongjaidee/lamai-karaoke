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

# Short-lived children, no Dock app or second server. Publish only successful builds.
prepare_provider() {
  local src=$1 bin=mac/build/$2 staging
  shift 2
  [[ $OSTYPE == darwin* && -f $src ]] || return 1
  [[ -x $bin && ! -L $bin && $bin -nt $src ]] && return 0
  xcode-select -p >/dev/null 2>&1 && command -v swiftc >/dev/null || return 1
  mkdir -p mac/build || return 1
  staging=$(mktemp -d mac/build/provider.XXXXXXXX) || return 1
  if swiftc -O -swift-version 5 "$@" "$src" -o "$staging/helper" &&
     mv -f "$staging/helper" "$bin"; then
    rmdir "$staging"
    return 0
  fi
  rm -f "$staging/helper"
  rmdir "$staging"
  return 1
}
export LAMAI_MAC_HELPER=${LAMAI_MAC_HELPER:-1}
export LAMAI_SHAZAM_SEARCH=0
case $LAMAI_MAC_HELPER in
  1|local)
    if prepare_provider mac/LamaiProvider.swift LamaiProvider -parse-as-library; then
      echo "Mac lyrics helper ready ($LAMAI_MAC_HELPER)"
      if [[ $LAMAI_MAC_HELPER == 1 ]]; then
        if prepare_provider mac/LamaiKaraoke.swift LamaiSearch -D LAMAI_SEARCH -framework Cocoa -framework WebKit -framework ServiceManagement; then
          export LAMAI_SHAZAM_SEARCH=1
          echo "Shazam recording search ready (local lyrics)"
        else
          echo "Shazam search unavailable; other providers remain enabled." >&2
        fi
      fi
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
