import json
import os
import re
import subprocess
from pathlib import Path
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/drive"]
FOLDER_ID = os.environ["GDRIVE_FOLDER_ID"]
EPISODE_ID = os.environ.get("EPISODE_ID", "YT-1")
WORK = Path("work")
WORK.mkdir(exist_ok=True)
credentials = service_account.Credentials.from_service_account_info(
    json.loads(os.environ["GDRIVE_SERVICE_ACCOUNT_JSON"]), scopes=SCOPES
)
drive = build("drive", "v3", credentials=credentials, cache_discovery=False)
listed = drive.files().list(
    q=f"'{FOLDER_ID}' in parents and trashed=false",
    fields="files(id,name,mimeType)", pageSize=1000,
    supportsAllDrives=True, includeItemsFromAllDrives=True
).execute().get("files", [])

def exact(name):
    for item in listed:
        if item["name"] == name:
            return item
    raise RuntimeError(f"Missing Drive file: {name}")

def download(item, path):
    data = drive.files().get_media(fileId=item["id"], supportsAllDrives=True).execute()
    Path(path).write_bytes(data)

pattern = re.compile(rf"^{re.escape(EPISODE_ID)}_(\d+)\.(png|jpg|jpeg)$", re.I)
images = []
for item in listed:
    match = pattern.match(item["name"])
    if match:
        images.append((int(match.group(1)), item))
images.sort(key=lambda pair: pair[0])
if len(images) != 15 or [n for n, _ in images] != list(range(1, 16)):
    raise RuntimeError(f"Expected 15 numbered images; found {[n for n, _ in images]}")

for n, item in images:
    download(item, WORK / f"scene_{n:02d}{Path(item['name']).suffix.lower()}")
download(exact(f"{EPISODE_ID}_narration.wav"), WORK / "narration.wav")
download(exact(f"{EPISODE_ID}_subtitles.srt"), WORK / "subtitles.srt")

concat = WORK / "images.txt"
with concat.open("w", encoding="utf-8") as fp:
    for n, item in images:
        local = (WORK / f"scene_{n:02d}{Path(item['name']).suffix.lower()}").resolve()
        fp.write(f"file '{local.as_posix()}'\nduration 4\n")
    last = (WORK / f"scene_15{Path(images[-1][1]['name']).suffix.lower()}").resolve()
    fp.write(f"file '{last.as_posix()}'\n")

output = WORK / f"{EPISODE_ID}.mp4"
cmd = [
    "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
    "-i", str(WORK / "narration.wav"),
    "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,"
           "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,"
           "subtitles=work/subtitles.srt:force_style='FontName=DejaVu Sans,FontSize=20,Outline=2,Shadow=1,Alignment=2,MarginV=90'",
    "-r", "30", "-t", "60", "-c:v", "libx264", "-preset", "veryfast",
    "-crf", "23", "-pix_fmt", "yuv420p", "-af", "apad",
    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output)
]
subprocess.run(cmd, check=True)

uploaded = drive.files().create(
    body={"name": f"{EPISODE_ID}_final.mp4", "parents": [FOLDER_ID], "mimeType": "video/mp4"},
    media_body=MediaFileUpload(str(output), mimetype="video/mp4", resumable=True),
    fields="id,name,size,webViewLink", supportsAllDrives=True
).execute()
print(json.dumps({"status": "uploaded", "file": uploaded}, ensure_ascii=False))
