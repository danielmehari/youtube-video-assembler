import json
import os
import subprocess
from pathlib import Path
from urllib.request import Request, urlopen

manifest = json.loads(os.environ["ASSETS_MANIFEST"])
episode_id = manifest["episode_id"]
assets = manifest["files"]
work = Path("work")
work.mkdir(exist_ok=True)

required = ["narration.wav", "subtitles.srt"] + [f"{episode_id}_{i}.png" for i in range(1, 16)]
missing = [name for name in required if name not in assets]
if missing:
    raise RuntimeError(f"Missing assets in manifest: {missing}")

def download(url, destination):
    request = Request(url, headers={"User-Agent": "youtube-video-assembler"})
    with urlopen(request, timeout=120) as response:
        Path(destination).write_bytes(response.read())

for i in range(1, 16):
    download(assets[f"{episode_id}_{i}.png"], work / f"scene_{i:02d}.png")
download(assets["narration.wav"], work / "narration.wav")
download(assets["subtitles.srt"], work / "subtitles.srt")

concat = work / "images.txt"
with concat.open("w", encoding="utf-8") as fp:
    for i in range(1, 16):
        fp.write(f"file '{(work / f'scene_{i:02d}.png').resolve().as_posix()}'\nduration 4\n")
    fp.write(f"file '{(work / 'scene_15.png').resolve().as_posix()}'\n")

output = work / f"{episode_id}_final.mp4"
cmd = [
    "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
    "-i", str(work / "narration.wav"),
    "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,"
           "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,"
           "subtitles=work/subtitles.srt:force_style='FontName=DejaVu Sans,FontSize=20,Outline=2,Shadow=1,Alignment=2,MarginV=90'",
    "-r", "30", "-t", "60", "-c:v", "libx264", "-preset", "veryfast",
    "-crf", "23", "-pix_fmt", "yuv420p", "-af", "apad",
    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output)
]
subprocess.run(cmd, check=True)
print(json.dumps({"status": "rendered", "episode_id": episode_id, "output": str(output)}))
