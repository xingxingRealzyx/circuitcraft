#!/bin/bash
# Native Apple Metal renderer. Uses only previously captured pin and terminal data.
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p results/idc-film
clang++ -std=c++17 -O3 -fobjc-arc -framework Foundation -framework Metal \
  stack/film/render.mm -o results/idc-film/render
if [[ "${1:-}" != --reuse-geometry ]]; then
  python3 -B stack/film/assembly.py
fi
python3 -B stack/film/timeline.py
cd results/idc-film
./render ../../stack/film/studio.metal 1080 1920 0 2040 |
  ffmpeg -v error -y -f rawvideo -pixel_format bgra -s 1080x1920 -r 30 -i - -an \
    -c:v libx264 -threads 4 -preset veryfast -crf 15 -pix_fmt yuv420p \
    -vf scale=out_color_matrix=bt709 -color_primaries bt709 -color_trc bt709 \
    -colorspace bt709 -movflags +faststart TTL32.build.mp4
ffmpeg -v error -xerror -i TTL32.build.mp4 -f null -
ffprobe -v error -show_format -show_streams -of json TTL32.build.mp4 > video-74.json
python3 -B - <<'PY'
import json
import hashlib
from pathlib import Path
f=Path("video-74.json")
r=json.loads(f.read_bytes())
v,=r['streams']
assert (v['codec_name'],v['width'],v['height'],v['nb_frames'],v['avg_frame_rate'])==('h264',1080,1920,'2040','30/1')
r['format']['filename']='TTL32-74.mp4'
r['sha256']=hashlib.sha256(Path('TTL32.build.mp4').read_bytes()).hexdigest()
f.write_text(json.dumps(r,indent=2)+'\n')
PY
mv TTL32.build.mp4 TTL32-74.mp4
ffmpeg -v error -y -ss 32.66 -i TTL32-74.mp4 -frames:v 1 -update 1 poster.png
