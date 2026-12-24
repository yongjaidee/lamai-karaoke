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
# prepare_helper <bin> [flags...]: build mac/build/<bin> from a fixed source
# layout. LamaiProvider: mac/LamaiProvider.swift alone (-parse-as-library).
# LamaiSearch: a staged copy of mac/LamaiKaraoke.swift as main.swift compiled
# beside mac/LamaiProvider.swift (-D LAMAI_SEARCH). Rebuild when the binary is
# missing, a symlink, or older than any input; staged build, atomic final move.
prepare_helper() {
  local bin=mac/build/$1; shift
  local primary=mac/LamaiProvider.swift companion= flags=("$@") inputs
  case $bin in
    */LamaiSearch) primary=mac/LamaiKaraoke.swift; companion=mac/LamaiProvider.swift ;;
  esac
  inputs=("$primary"); [[ -n $companion ]] && inputs+=("$companion")
  local input
  for input in "${inputs[@]}"; do [[ -f $input ]] || return 1; done
  [[ $OSTYPE == darwin* ]] || return 1
  if [[ -x $bin && ! -L $bin ]]; then
    local fresh=1
    for input in "${inputs[@]}"; do [[ $bin -nt $input ]] || fresh=0; done
    [[ $fresh == 1 ]] && return 0
  fi
  xcode-select -p >/dev/null 2>&1 && command -v swiftc >/dev/null || return 1
  mkdir -p mac/build || return 1
  local staging
  staging=$(mktemp -d mac/build/helper.XXXXXXXX) || return 1
  if [[ -n $companion ]]; then
    cp "$primary" "$staging/main.swift" || { rm -rf "$staging"; return 1; }
    primary="$staging/main.swift"
  fi
  if swiftc -O -swift-version 5 "${flags[@]}" "$primary" ${companion:+"$companion"} -o "$staging/helper" &&
     mv -f "$staging/helper" "$bin"; then
    rm -rf "$staging"
    return 0
  fi
  rm -rf "$staging"
  return 1
}
export LAMAI_MAC_HELPER=${LAMAI_MAC_HELPER:-1}
export LAMAI_SHAZAM_SEARCH=0
case $LAMAI_MAC_HELPER in
  1|local)
    if prepare_helper LamaiProvider -parse-as-library; then
     echo "Mac lyrics helper ready ($LAMAI_MAC_HELPER)"
     if [[ $LAMAI_MAC_HELPER == 1 ]]; then
        # LamaiSearch shares ONE reader: LamaiProvider.swift compiled beside a
        # staged copy of LamaiKaraoke.swift (main.swift), both mtime-checked.
        if prepare_helper LamaiSearch \
             -D LAMAI_SEARCH -framework Cocoa -framework WebKit -framework ServiceManagement; then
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
