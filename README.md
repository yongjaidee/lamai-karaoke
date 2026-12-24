# Lamai Karaoke

Personal karaoke app for macOS. Search a song on YouTube, and an AI model separates it into stems
(lead vocals, backing vocals, drums, bass, guitar, piano, other) so you can adjust each one live —
sing karaoke, keep a guide vocal, or practice an instrument. Lyrics are synced automatically.

คาราโอเกะส่วนตัวบน Mac: ค้นเพลงจาก YouTube แล้วใช้ AI แยกเสียงร้องและเครื่องดนตรีออกเป็นช่อง ๆ ปรับระดับได้ระหว่างเล่น

## What changed in this fork / สิ่งที่ต่างจากต้นฉบับ

This is [yongjaidee/lamai-karaoke](https://github.com/yongjaidee/lamai-karaoke), based on [Nattawut-dev/lamai-karaoke at `2068dd0`](https://github.com/Nattawut-dev/lamai-karaoke/tree/2068dd0d766166419867c3d25748080356c577d9).

| Area | Changes from upstream |
|---|---|
| Remote access | Mac-only mode replaces Tailscale. On trusted home Wi-Fi, pair each browser by QR or six-digit PIN. A paired Windows browser can become the main screen and invite guests. The Mac manages devices. **HTTP is not encrypted.** |
| Shared controls | Song and lyric searches stay in sync across screens. Drag a divider to resize the song list, video, lyrics or mixer. Double-click to reset it. Sizes are saved separately for player and remote mode. |
| Thai lyrics | Search Siamzone alongside LRCLIB, paste a Siamzone link, or import lyrics. Search handles common Thai typos and learns English/Thai artist names from matching selections without an LLM. |
| Timing | Whisper starts while vocals are still being separated. It checks the sung language and progressively highlights matched words, including for pasted lyrics. |
| Playback | Switch **CC** on the player, remote or fullscreen view. Selectable captions start off for each song, independently of karaoke lyrics. Key and speed controls now have a fallback for HTTP browsers without AudioWorklet. |
| Storage and downloads | Automatic cleanup removes old non-favorite media but keeps lyrics, timing and transcripts. The installer checks for a JavaScript runtime, and the player retries failed YouTube audio downloads with fresh links. |

## Requirements

- Mac with **Apple Silicon (M1 or newer)** running **macOS 14 Sonoma or newer**
- At least **10 GB free disk space** and an internet connection
- Everything else (Homebrew, uv, ffmpeg, a JavaScript runtime, Python, AI models) is installed automatically by the installer below

## Hardware limitations / ข้อจำกัดด้านอุปกรณ์

Stem separation runs AI models locally on the Mac's GPU, so it is heavy.

| | Requirement | Notes |
|---|---|---|
| Chip | **Apple Silicon (M1 or newer)** | Uses the GPU via PyTorch MPS. **Intel Macs are not supported** (current PyTorch has no Intel Mac builds). |
| macOS | **14 Sonoma or newer** | Required by PyTorch. |
| Memory | **16 GB RAM recommended** | Separation uses ~4 GB GPU memory plus ~1.6 GB for Whisper. 8 GB Macs are untested and will likely swap or be slow. |
| Disk | **~10 GB total** | Python packages ~1.5 GB + separation models ~2.6 GB + Whisper ~1.6 GB (`~/.cache/huggingface`). Each 5-min song ≈ 110 MB; regular media cache defaults to 5 GB plus space for favorites and song records (`KARAOKE_MAX_GB`). |
| Speed | Tested on Apple M5 / 16 GB only | Default model separates ~1.5× faster than real time; playback starts after ~6 s. Older chips will be slower — if separation can't keep up, pick the faster "RoFormer" model in the Library tab. |

- แอปนี้ประมวลผล AI บนเครื่องทั้งหมด ต้องใช้ **Mac ชิป Apple Silicon (M1 ขึ้นไป)** และแนะนำ **RAM 16 GB**
- ต้องเป็น **macOS 14 (Sonoma) ขึ้นไป** · **Mac ชิป Intel ใช้ไม่ได้** (PyTorch รุ่นที่ใช้ไม่มีเวอร์ชันสำหรับ Intel)
- ทดสอบแล้วเฉพาะ Apple M5 / RAM 16 GB เครื่องรุ่นเก่ากว่าอาจแยกเสียงไม่ทันเล่น ให้เลือกโมเดล "RoFormer" ที่เร็วกว่าในแท็บคลังเพลง

## Windows / Linux

**The server and native app require macOS.** A paired Windows browser can act as a remote or the main screen. The Mac still downloads and separates the audio. No native Windows or Linux version is planned.
You are welcome to port it yourself (fork it — the MIT license allows this). Main things to change:

- `start.sh` and `mac/` (Dock app in Swift) are macOS-only → write a `.bat`/PowerShell launcher or use `uv run uvicorn server.app:app --port 8765`
- `mlx-whisper` is Apple-only → replace with e.g. `faster-whisper` or `openai-whisper` (or disable with `KARAOKE_WHISPER=""`)
- GPU: change the device selection in `server/engine.py` from `mps` to `cuda` for NVIDIA GPUs


เซิร์ฟเวอร์และแอปต้องใช้ **macOS** แต่เปิดเบราว์เซอร์บน Windows แล้วจับคู่เป็นรีโมตหรือจอหลักได้ ไม่มีแผนทำแอปสำหรับ Windows/Linux ถ้าต้องการ สามารถ fork ไปพัฒนาต่อเองได้ตามสัญญาอนุญาต MIT (ดูรายการที่ต้องแก้ด้านบน)

## Install / ติดตั้ง

Open **Terminal** (Spotlight → type "Terminal"), paste the entire command, and press Enter:

เปิดแอป **Terminal** (กด ⌘ + Space พิมพ์ "Terminal") วางคำสั่งนี้แล้วกด Enter:

```bash
LAMAI_REPO=https://github.com/yongjaidee/lamai-karaoke.git \
  zsh -c "$(curl -fsSL https://raw.githubusercontent.com/yongjaidee/lamai-karaoke/main/install.sh)"
```

**Already have upstream installed?** `LAMAI_REPO` selects the repository for a new clone only. An existing checkout keeps its current remote. To keep both source trees, add `LAMAI_DIR="$HOME/lamai-karaoke-fork"` before `LAMAI_REPO` and use that directory for updates. Both builds use the same Mac app name; set `LAMAI_NO_APP=1` to try the fork in Terminal without replacing the app.

The installer ([install.sh](install.sh)):

1. Checks your Mac (Apple Silicon, macOS 14+, RAM, disk space)
2. Installs Xcode Command Line Tools, Homebrew, uv, ffmpeg and Deno (unless Node.js 22+ is available) — only if missing (Homebrew asks for your Mac password)
3. Downloads the project to `~/lamai-karaoke` and installs Python packages (~1.5 GB)
4. Builds **Lamai Karaoke.app** into Applications

Then open **Lamai Karaoke** from Launchpad. The first song downloads the AI models (~3 GB) once, so it takes a few extra minutes.

ตัวติดตั้งจะเช็กเครื่อง → ติดตั้งเครื่องมือที่ยังไม่มี (Homebrew จะขอรหัสผ่านเครื่อง) → ดาวน์โหลดโปรเจกต์ไว้ที่ `~/lamai-karaoke` → สร้างแอป **Lamai Karaoke** ใน Applications
เสร็จแล้วเปิดจาก Launchpad ได้เลย เพลงแรกจะดาวน์โหลดโมเดล AI (~3 GB) ครั้งเดียว จะช้ากว่าปกติสักพัก

> Why not a .dmg? The app runs AI models with Python and needs yt-dlp updates often, so it is built on your own Mac instead. No Apple developer signing needed, and macOS won't block it.

### Update / อัปเดต

Run the same install command again (this also updates yt-dlp to the newest version). / รันคำสั่งติดตั้งเดิมซ้ำ (อัปเดต yt-dlp ให้ด้วย)

If YouTube downloads stop working, running the install command again usually fixes it.
Or update yt-dlp only: `cd ~/lamai-karaoke && uv lock --upgrade-package yt-dlp && uv sync`

### Run without the app / เปิดด้วย Terminal

```bash
cd ~/lamai-karaoke && ./start.sh      # opens http://localhost:8765
```

### Optional Mac lyrics helper / ตัวช่วยเนื้อเพลงบน Mac

`./start.sh` builds `mac/build/LamaiProvider` with the Xcode Command Line Tools on first use or after the Swift source changes. It runs only on demand for local browser playback, then exits. There is no extra port, Dock app, API key or login. A build failure leaves standard playback available.

- Saved lyrics and confident LRCLIB/Siamzone matches win. After a miss, Lamai looks for your UTF-8 `library/lyrics/<video-id>.lrc` or `.txt` (in that order). Create that folder if needed. Use lyrics you are authorized to import. The player labels these **Local** and can align plain text with Whisper. Imported words are cached; changing the file will not overwrite a saved choice.
- On a clean miss without a file, the helper sends the title and artist or a pinned recording ID to Apple's [iTunes catalog](https://developer.apple.com/library/archive/documentation/AudioVideo/Conceptual/iTuneSearchAPI/Searching.html) for metadata. A single matching release enables a more specific [LRCLIB](https://lrclib.net/docs) lookup by album and duration. Ambiguous results leave the normal fallback intact. This is not a Shazam lyric download. Paired clients cannot invoke the helper directly, but can see lyrics shared by the main screen.
- If those lookups miss, `./start.sh` uses a second on-demand helper (`mac/build/LamaiSearch`) to search Shazam for the title and artist. A verified recording ID takes priority. Otherwise the player prefers matching recordings with an available local file, then a full title match, then Shazam’s order. It won’t auto-select by title alone.
- The browser uses Shazam for **recording metadata**, not a lyrics download. Supply your authorized UTF-8 `library/lyrics/shazam-<recording-id>.lrc` or `.txt` for automatic import and timing. Without a file, local transcription remains available. Open **ค้นหา** to see recording IDs, pick another result from LRCLIB, Siamzone or Shazam, or paste your lyrics for a recording without a file. Editing the search also lets you correct the artist.
- `LAMAI_MAC_HELPER=local ./start.sh` limits the helper to video-ID files. `LAMAI_MAC_HELPER=0 ./start.sh` disables it. Neither setting disables the existing LRCLIB and Siamzone providers.

### Manual install (developers)

```bash
brew install uv ffmpeg deno
git clone https://github.com/yongjaidee/lamai-karaoke.git && cd lamai-karaoke
./start.sh              # or ./mac/build.sh to build the app
```

Installer options: `LAMAI_DIR=<path>` (install location), `LAMAI_NO_APP=1` (skip building the app).

### Uninstall / ถอนการติดตั้ง

**If you installed both versions**, don't run the full uninstall commands below. Back up `library/` and remove only the checkout you no longer need. The app and model caches may be shared.

```bash
rm -rf ~/lamai-karaoke "/Applications/Lamai Karaoke.app" "$HOME/Applications/Lamai Karaoke.app" "$HOME/Library/Logs/Lamai Karaoke"
rm -rf ~/.cache/huggingface/hub/models--mlx-community--whisper-large-v3-turbo   # Whisper model
rm -rf ~/.cache/torch/hub/checkpoints   # Demucs models (shared with other PyTorch apps — skip if unsure)
```

This deletes the app, songs library and AI models. Homebrew, uv and ffmpeg are left installed (`brew uninstall uv ffmpeg` to remove).
ลบแอป คลังเพลง และโมเดลทั้งหมด ส่วน Homebrew/uv/ffmpeg ยังอยู่ (ลบด้วย `brew uninstall uv ffmpeg`)

### Network / ความปลอดภัยเครือข่าย

Use the Mac app or `http://localhost:8765` for administration. Choose **Wi-Fi บ้าน** in the QR dialog on a trusted home network. Choose **เฉพาะ Mac** to disconnect remotes and block remote access. Your choice is saved. New installations default to Mac only unless `KARAOKE_ALLOW_LAN=1` is set. Pairing controls access but **does not encrypt HTTP or WebSocket traffic**. Do not forward this port or use Wi-Fi mode on a shared or public network.

1. On the Mac player click **QR**. Keep the dialog open. One invitation works for one browser and expires in five minutes, after five incorrect entries, or when you close the dialog. Use **สร้างรหัสใหม่** for the next device.
2. **Windows or no camera:** type the displayed URL in a browser, enter the six-digit PIN and click Connect. Use a recognizable name and check *Remember this device* only on a private computer. **Phone:** scan the QR to connect automatically. To remember a phone, check the 30-day option on the Mac **before** scanning the updated QR.
3. Temporary sessions last up to 12 hours and end on server restart. Remembered browsers last up to 30 days on the same host and browser profile. The Mac lists devices and expiry times in the QR dialog. **ยกเลิกสิทธิ์** revokes access and disconnects the device. Device names are supplied by the browser, not verified identities. Share invitations only with trusted people: paired browsers can control playback, switch to player mode, and edit shared lyrics and favorites.
4. **Pair from a second screen:** on a paired computer select **ใช้เป็นจอหลัก** (Use as main screen), then click **QR**. A phone can scan the code or enter the PIN for temporary access only, no longer than the inviting browser's remaining session. If that browser loses its main-screen role, its unused invitation is canceled. Creating a new code replaces the previous one.
5. Only the local Mac can grant 30-day access, manage devices, change network, model or storage settings, and delete songs. Enable microphone assistance directly on the Mac player each time. No microphone activation from a remote.

บน Mac กด **QR → Wi-Fi บ้าน** แล้วสแกนด้วยมือถือ หรือเปิด URL ที่แสดงบนคอมพิวเตอร์แล้วกรอก PIN 6 หลัก รหัสใช้ได้ครั้งเดียวภายใน 5 นาที ปิดหน้าต่างเพื่อยกเลิกรหัส คอมพิวเตอร์ที่จับคู่แล้วกด **ใช้เป็นจอหลัก → QR** เพื่อเชิญแขกชั่วคราวได้ จัดการอุปกรณ์และยกเลิกสิทธิ์ได้ที่ Mac เท่านั้น ใช้เฉพาะเครือข่ายที่ไว้ใจได้ เพราะ HTTP ไม่ได้เข้ารหัส

## Basic usage / วิธีใช้งานเบื้องต้น

1. **Search** — type a song name or paste a YouTube link in the search box. / พิมพ์ชื่อเพลงหรือวางลิงก์ YouTube ในช่องค้นหา
2. **Play** — click a result. Playback starts after a few seconds while the rest of the song is separated in the background. Songs are saved in the library, so next time they play instantly. / กดเลือกเพลง รอไม่กี่วินาทีก็เริ่มเล่น ส่วนที่เหลือแยกเสียงไปพร้อมกัน เพลงที่เคยเปิดจะเก็บในคลัง เปิดครั้งหน้าเล่นได้ทันที
3. **Mix** — adjust each stem (lead vocals, backing vocals, drums, bass, guitar, piano, other) with its slider, Mute/Solo, or pick a preset: *Karaoke* (removes lead vocals, keeps backing vocals), *No vocals*, *Guide vocal*, *Drum / Guitar / Bass practice*, *Original*. / ปรับเสียงแต่ละช่องด้วยแถบเลื่อน ปุ่ม Mute/Solo หรือเลือกพรีเซ็ต เช่น คาราโอเกะ (ตัดนักร้องหลัก เก็บคอรัส) ไกด์ร้อง ซ้อมกลอง/กีตาร์/เบส
4. **Key & speed** — change key ±6 semitones or speed 0.80–1.20× without restarting the song. / ปรับคีย์ ±6 ครึ่งเสียง และความเร็ว 0.80–1.20× ได้ระหว่างเล่น
5. **Lyrics** — the player searches LRCLIB and Thai artist pages on [Siamzone](https://www.siamzone.com/music/thailyric/). If timing is off, click the line currently being sung to re-sync. If no lyrics are found, search for them manually. / เนื้อเพลงขึ้นเองและวิ่งตามจังหวะ ถ้าไม่ตรงให้คลิกบรรทัดที่กำลังร้องเพื่อตั้งจังหวะใหม่ ถ้าไม่เจอเนื้อให้พิมพ์ค้นหาเอง
6. **Queue** — press **+ คิว** on any song to queue it; songs play one after another and the next one is prepared in advance. Enter a singer name to show whose turn is next. / กด **+ คิว** เพื่อต่อคิว เพลงจะเล่นต่อกันเอง ใส่ชื่อผู้ร้องได้ จะขึ้นบนจอว่าถึงคิวใคร
7. **Phone remote** — click QR, choose home Wi-Fi and scan the code to search, queue, and control the mixer. / กดปุ่ม QR เลือก Wi-Fi บ้าน แล้วสแกนด้วยมือถือ ใช้มือถือเป็นรีโมตค้นเพลง ต่อคิว และปรับเสียงได้

Other features: auto guide on the Mac player (uses the mic to bring back the original vocal when you stop singing), favorites, dark/light theme, Thai/German UI, and model selection at the bottom of the Mac's Library tab.
ฟีเจอร์อื่น: ไกด์อัตโนมัติบน Mac (ใช้ไมค์ฟัง ถ้าเงียบจะเปิดเสียงร้องต้นฉบับช่วย) · เพลงโปรด · ธีมมืด/สว่าง · ภาษาไทย/เยอรมัน · เลือกโมเดลแยกเสียงได้ท้ายแท็บคลังเพลงบน Mac

### Library storage / พื้นที่จัดเก็บ

The limit applies to audio and video for songs without a heart. Favorites use additional disk space. Remove the heart before deleting a favorite. Removing a heart makes the song eligible for cleanup immediately if the cache is over its limit.

Automatic cleanup removes the least recently played media first. Lyrics, timing corrections, transcripts and song metadata stay in the song folder. Reopening the same YouTube video downloads and separates its audio again. Manual deletion removes the whole song folder. Favorite status is stored in both `library/user.json` and a `.favorite` marker in the song folder.

เพดานจำกัดเฉพาะแคชเสียงและวิดีโอของเพลงทั่วไป เพลงโปรดใช้พื้นที่เพิ่มต่างหาก ต้องเอาหัวใจออกก่อนจึงจะลบได้ เมื่อล้างแคชอัตโนมัติ ระบบยังเก็บเนื้อเพลงและเวลาที่ปรับไว้สำหรับวิดีโอเดิม การลบด้วยตนเองจะลบทั้งโฟลเดอร์เพลง

### Tips / ปัญหาที่พบบ่อย

- **No sound on first open** — click anywhere on the page once (browsers block audio until you interact). / ไม่มีเสียง: คลิกที่หน้าเว็บหนึ่งครั้ง
- **YouTube 403** — the player requests fresh audio links up to three times. If all fail, try again later. For full YouTube support, keep Deno or Node.js 22+ on the server PATH. / หาก YouTube ตอบ 403 ระบบจะขอลิงก์เสียงใหม่ รวมไม่เกิน 3 ครั้ง
- **YouTube downloads fail** — update yt-dlp: `uv lock --upgrade-package yt-dlp && uv sync`. / ดึงเพลงไม่ได้: อัปเดต yt-dlp ด้วยคำสั่งนี้
- **Separation can't keep up** — switch to the faster "RoFormer" model in the Library tab. / แยกเสียงไม่ทัน: เปลี่ยนเป็นโมเดล "RoFormer"
- For Thai songs, search by artist and title or paste a Siamzone song URL into the lyrics search box. Lamai cleans video titles and corrects a few common Thai spelling errors for lookup without editing the original title. / ค้นหาด้วยชื่อศิลปินและเพลง หรือวางลิงก์หน้าเพลงจาก Siamzone ในช่องค้นหาเนื้อเพลง
- Selecting a matching result can teach Lamai a Thai/English artist pair for other songs. Automatic guesses and pasted text do not teach aliases. The shared Mac library stores only the name pairs in `library/artist-aliases.json`. Remove an entry to forget it or delete that file to reset learned aliases. Built-in aliases and saved lyrics are unaffected. No oMLX or extra model is needed; new lyrics still come from online providers.
- **หาเนื้อเพลงที่ Google** opens Google in a new tab on the device you click from. It searches for the artist and track followed by “lyric”, falling back to video metadata when needed. Reading results leaves saved lyrics unchanged. / กด **หาเนื้อเพลงที่ Google** เพื่ออ่านเนื้อเพลงในแท็บใหม่ได้เลย โดยไม่ต้องวางข้อความหรือเปลี่ยนเนื้อเพลงเดิม
- **Paste lyrics** — choose **วางเนื้อเพลง** in the lyrics header. For lyrics you have permission to use, **วางจากคลิปบอร์ดและซิงก์** reads the clipboard once and saves multiline text immediately, replacing the previous lyrics. To review first, paste into the editor and press **บันทึกและซิงก์** or ⌘/Ctrl+Enter. If clipboard access is unavailable, use normal paste. / กด **วางเนื้อเพลง** แล้ววางข้อความเพื่อตรวจทานก่อนบันทึก หรือกด **วางจากคลิปบอร์ดและซิงก์** เพื่อบันทึกข้อความหลายบรรทัดแทนเนื้อเพลงเดิมทันที
- **Sync immediately** — click or tap the line being sung on the player or remote. For untimed lyrics, Lamai estimates the surrounding lines until Whisper finishes. Tap again to correct drift. Only the final timing and correction are saved. / คลิกหรือแตะบรรทัดที่กำลังร้องเพื่อซิงก์ได้ทันทีระหว่างรอ Whisper ถ้าจังหวะคลาดเคลื่อนให้แตะอีกครั้ง
- A paste that clearly changes the detected language restarts Whisper from the saved vocals. The app filters a “You might also like” list of three song and artist pairs at a section boundary and keeps the unfiltered paste in the song’s local lyrics record.
- Whisper checks the language of up to three non-silent vocal windows. Lyrics and titles help resolve close scores in the first window. If two windows favor another language, Whisper reprocesses the opening in that language.
- **Whisper · 30%** shows progress during a first play. Whisper listens in overlapping 30-second windows as vocals become available, with playback taking priority. Early highlights can change as more lines are matched. Only final timings are cached. / Whisper เริ่มจับจังหวะเมื่อมีเสียงร้องพร้อมพอ โดยไม่ต้องรอจนแยกเสียงทั้งเพลง เวลาที่แสดงระหว่างประมวลผลอาจเปลี่ยนได้
- **Whisper · จับจังหวะรายคำ** means highlights follow matched vocal timestamps, including pauses within a line. This works with LRCLIB, Siamzone and pasted lyrics. The original LRC stays intact. Lines without reliable word matches use the existing highlight estimate. / ระบบใช้ Whisper จับจังหวะจากเสียงร้องกับเนื้อเพลงทุกแหล่ง รวมถึงเพลงที่มีเวลาอยู่แล้ว โดยเก็บเวลา LRC เดิมไว้
- **LRC** results include timestamps. **TXT** results are displayed while local Whisper aligns them during vocal separation. **Whisper ≈** indicates an approximate transcription when no confident match or alignment is available. / LRC มีเวลาอยู่แล้ว ส่วน TXT ต้องรอ AI จับจังหวะ หากขึ้น Whisper ≈ เป็นข้อความถอดเสียงที่อาจผิดได้
- Searches send title and artist queries to lyrics providers. Vocal matching uses the local transcript. Opening a song keeps previously saved lyrics. Use the lyrics search button to replace a wrong match. / การค้นหาส่งคำค้นไปยังเว็บไซต์เนื้อเพลง การเทียบกับเสียงร้องทำในเครื่อง หากเคยเก็บเนื้อเพลงผิดให้กดค้นหาเพื่อเลือกใหม่

## Legal notice / Disclaimer

**This project is provided for personal, private, and educational use only.**

- This repository contains **only source code**. It does not include, host, or distribute any
  music, audio, video, lyrics, or AI model weights.
- Users are solely responsible for how they use this software, including complying with
  copyright law in their country and with the
  [YouTube Terms of Service](https://www.youtube.com/t/terms). Only process content you have
  the right to use.
- Do not use this software to redistribute, sell, or publicly perform copyrighted material
  without permission from the rights holders.
- AI models are downloaded from their original publishers and remain subject to their own
  licenses.
- The software is provided "AS IS", without warranty of any kind. The authors are not liable
  for any claim, damages, or other liability arising from its use. See [LICENSE](LICENSE).
- This project is not affiliated with, endorsed by, or sponsored by YouTube, Google, or any
  other third party mentioned here.

**ข้อจำกัดความรับผิดชอบ:** โปรเจกต์นี้เผยแพร่เฉพาะซอร์สโค้ด สำหรับใช้ส่วนตัวและเพื่อการศึกษาเท่านั้น
ไม่มีการแจกจ่ายเพลง วิดีโอ เนื้อเพลง หรือโมเดล AI ใด ๆ ผู้ใช้ต้องรับผิดชอบการใช้งานของตนเองทั้งหมด
รวมถึงการปฏิบัติตามกฎหมายลิขสิทธิ์และข้อกำหนดการใช้งานของ YouTube
ซอฟต์แวร์นี้ให้ไว้ "ตามสภาพ" โดยไม่มีการรับประกันใด ๆ และผู้พัฒนาไม่รับผิดชอบต่อความเสียหายใด ๆ ที่เกิดจากการใช้งาน

## Credits

Built on these open-source projects (each under its own license):

- [yt-dlp](https://github.com/yt-dlp/yt-dlp) — media download (Unlicense)
- [Demucs](https://github.com/facebookresearch/demucs) — stem separation (MIT)
- [python-audio-separator](https://github.com/nomadkaraoke/python-audio-separator) — RoFormer models (MIT)
- Mel-Band RoFormer vocal and karaoke models by their respective authors (incl. becruily)
- [mlx-whisper](https://github.com/ml-explore/mlx-examples) — lyric timing
- [LRCLIB](https://lrclib.net) — lyrics database
- [FastAPI](https://fastapi.tiangolo.com), [Uvicorn](https://www.uvicorn.org)

Thai lyrics and artist listings: [Siamzone](https://www.siamzone.com/music/thailyric/).

## License

Source code: [MIT](LICENSE).
