#!/usr/bin/env python3
"""Convert Insta360 .insp photos and .insv videos to equirectangular JPG / MP4.

Uses ffmpeg's v360 filter (dual fisheye -> equirectangular) and, when present,
exiftool to tag outputs as 360 media. Standard library only.

Run `python3 insta360.py --help` for commands.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = SKILL_DIR / "config.json"

# Starting values for the Insta360 X6. NOT verified against real X6 files:
# run `calibrate` on one of your own files and save the result with `config`.
DEFAULTS = {
    "fov": 195.0,   # field of view of each fisheye lens, degrees
    "yaw": 0.0,     # output rotation, degrees
    "pitch": 0.0,
    "roll": 0.0,
    "swap": False,  # swap left/right lens halves before stitching
}

PHOTO_EXT = {".insp"}
VIDEO_EXT = {".insv"}
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


# ---------------------------------------------------------------- helpers
def die(msg: str) -> None:
    print(f"erro: {msg}", file=sys.stderr)
    sys.exit(1)


def need(tool: str) -> str:
    path = shutil.which(tool)
    if not path:
        die(f"'{tool}' não encontrado. Instale (ex.: apt-get install -y ffmpeg).")
    return path


def run(cmd: list[str], quiet: bool = True) -> None:
    print("$ " + " ".join(_q(c) for c in cmd), file=sys.stderr)
    res = subprocess.run(cmd, stdout=subprocess.PIPE if quiet else None,
                         stderr=subprocess.PIPE if quiet else None, text=True)
    if res.returncode != 0:
        tail = (res.stderr or "")[-2000:] if quiet else ""
        die(f"comando falhou ({res.returncode}).\n{tail}")


def _q(s: str) -> str:
    return s if re.fullmatch(r"[\w@%+=:,./-]+", s) else "'" + s.replace("'", "'\\''") + "'"


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text()))
        except (OSError, ValueError) as exc:
            print(f"aviso: config.json ignorado ({exc})", file=sys.stderr)
    return cfg


def probe(path: Path) -> dict:
    need("ffprobe")
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True)
    if res.returncode != 0:
        die(f"ffprobe não conseguiu ler {path}: {res.stderr.strip()}")
    return json.loads(res.stdout)


def video_streams(info: dict) -> list[dict]:
    out = []
    for s in info.get("streams", []):
        if s.get("codec_type") != "video":
            continue
        if s.get("disposition", {}).get("attached_pic"):
            continue
        out.append(s)
    return out


def sibling_10(path: Path) -> Path | None:
    """Older Insta360 models split lenses into *_00_* and *_10_* files."""
    if "_00_" not in path.name:
        return None
    other = path.with_name(path.name.replace("_00_", "_10_", 1))
    return other if other.exists() else None


# ------------------------------------------------------------ input layout
class Layout:
    """How to build one side-by-side dual-fisheye frame from the source."""

    def __init__(self, inputs: list[Path], pre: str, lens_w: int, lens_h: int, kind: str):
        self.inputs = inputs      # ffmpeg -i inputs
        self.pre = pre            # filtergraph producing [sbs]
        self.lens_w = lens_w      # one fisheye's width in pixels
        self.lens_h = lens_h
        self.kind = kind

    def describe(self) -> str:
        return f"{self.kind}; lente {self.lens_w}x{self.lens_h}"


def detect_layout(path: Path, swap: bool) -> Layout:
    info = probe(path)
    vs = video_streams(info)
    if not vs:
        die(f"{path.name}: nenhum stream de imagem/vídeo encontrado.")

    pair = sibling_10(path)
    if pair is not None:
        s = vs[0]
        a, b = ("[1:v:0]", "[0:v:0]") if swap else ("[0:v:0]", "[1:v:0]")
        return Layout([path, pair], f"{a}{b}hstack=inputs=2[sbs]",
                      s["width"], s["height"], "dois arquivos (_00_ + _10_)")

    # Keep only full-resolution streams (ignore low-res preview tracks).
    biggest = max(s["width"] * s["height"] for s in vs)
    full = [s for s in vs if s["width"] * s["height"] == biggest]
    if len(full) >= 2:
        i, j = full[0]["index"], full[1]["index"]
        a, b = (f"[0:{j}]", f"[0:{i}]") if swap else (f"[0:{i}]", f"[0:{j}]")
        return Layout([path], f"{a}{b}hstack=inputs=2[sbs]",
                      full[0]["width"], full[0]["height"], "dois streams no mesmo arquivo")

    s = full[0]
    w, h = s["width"], s["height"]
    idx = s["index"]
    if abs(w - 2 * h) <= 2:
        if swap:
            pre = (f"[0:{idx}]split[l0][r0];[l0]crop=iw/2:ih:0:0[l];"
                   f"[r0]crop=iw/2:ih:iw/2:0[r];[r][l]hstack=inputs=2[sbs]")
        else:
            pre = f"[0:{idx}]null[sbs]"
        return Layout([path], pre, w // 2, h, "lentes lado a lado")
    if abs(h - 2 * w) <= 2:
        a, b = ("[b]", "[t]") if swap else ("[t]", "[b]")
        pre = (f"[0:{idx}]split[t0][b0];[t0]crop=iw:ih/2:0:0[t];"
               f"[b0]crop=iw:ih/2:0:ih/2[b];{a}{b}hstack=inputs=2[sbs]")
        return Layout([path], pre, w, h // 2, "lentes empilhadas (cima/baixo)")
    die(f"{path.name}: layout {w}x{h} não reconhecido (esperado 2:1 ou 1:2, ou dois streams). "
        "Talvez o arquivo já esteja costurado — use --raw para só converter.")
    raise AssertionError


def dims(out_w: int) -> tuple[int, int]:
    out_w -= out_w % 4  # keeps both width and height even
    return out_w, out_w // 2


def available_memory() -> int:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 8 * 1024**3


# v360 keeps a remap table per output pixel. Measured on a 120 MP X6 photo:
# linear ~36 bytes/pixel (4.3 GB); cubic/lanczos (4x4 kernels) ~115 bytes/pixel.
_BYTES_PER_PX = {"near": 12, "linear": 40, "cubic": 120, "lanczos": 120, "spline16": 120}


def safe_interp(want: str, out_w: int) -> str:
    w, h = dims(out_w)
    budget = 0.7 * available_memory()
    if w * h * _BYTES_PER_PX.get(want, 120) <= budget:
        return want
    for alt in ("linear", "near"):
        if w * h * _BYTES_PER_PX[alt] <= budget:
            print(f"aviso: memória insuficiente para interp={want} em {w}x{h}; usando {alt}.",
                  file=sys.stderr)
            return alt
    die(f"memória insuficiente para gerar {w}x{h}; use --width menor.")
    raise AssertionError


def v360(cfg: dict, out_w: int, interp: str) -> str:
    interp = safe_interp(interp, out_w)
    out_w, out_h = dims(out_w)
    fov = cfg["fov"]
    return (f"v360=input=dfisheye:output=equirect:ih_fov={fov}:iv_fov={fov}"
            f":yaw={cfg['yaw']}:pitch={cfg['pitch']}:roll={cfg['roll']}"
            f":w={out_w}:h={out_h}:interp={interp}")


def default_width(layout: Layout) -> int:
    # Equirectangular width ~ 2x the lens diameter keeps about the same detail.
    return 2 * layout.lens_w


def input_args(layout: Layout, seek: float | None = None) -> list[str]:
    args: list[str] = []
    for p in layout.inputs:
        if seek is not None:
            args += ["-ss", f"{seek}"]
        args += ["-i", str(p)]
    return args


# --------------------------------------------------------------- metadata
def tag_photo(src: Path, out: Path, width: int, height: int) -> None:
    if not shutil.which("exiftool"):
        print("aviso: exiftool ausente — JPG sem marcação 360 (apt-get install -y libimage-exiftool-perl)",
              file=sys.stderr)
        return
    run(["exiftool", "-q", "-overwrite_original", "-TagsFromFile", str(src),
         "-EXIF:all", "-GPS:all", "-XMP-GPano:all<XMP-GPano:all",
         "-XMP-GPano:ProjectionType=equirectangular", "-XMP-GPano:UsePanoramaViewer=True",
         f"-XMP-GPano:FullPanoWidthPixels={width}", f"-XMP-GPano:FullPanoHeightPixels={height}",
         f"-XMP-GPano:CroppedAreaImageWidthPixels={width}",
         f"-XMP-GPano:CroppedAreaImageHeightPixels={height}",
         "-XMP-GPano:CroppedAreaLeftPixels=0", "-XMP-GPano:CroppedAreaTopPixels=0",
         "-Orientation#=1", "-ThumbnailImage=", str(out)])


def tag_video(out: Path) -> None:
    if not shutil.which("exiftool"):
        print("aviso: exiftool ausente — MP4 sem marcação 360 (apt-get install -y libimage-exiftool-perl)",
              file=sys.stderr)
        return
    run(["exiftool", "-q", "-overwrite_original", "-api", "LargeFileSupport=1",
         "-XMP-GSpherical:Spherical=true", "-XMP-GSpherical:Stitched=true",
         "-XMP-GSpherical:StitchingSoftware=ffmpeg v360",
         "-XMP-GSpherical:ProjectionType=equirectangular", str(out)])


# --------------------------------------------------------------- commands
def out_path(src: Path, outdir: str | None, ext: str, suffix: str = "") -> Path:
    base = src.name.replace("_00_", "_") if "_00_" in src.name else src.name
    stem = Path(base).stem + suffix
    d = Path(outdir) if outdir else src.parent
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{stem}{ext}"


def cmd_photo(src: Path, cfg: dict, a: argparse.Namespace) -> Path:
    need("ffmpeg")
    if a.raw:
        out = out_path(src, a.out, ".jpg", "_dualfisheye")
        shutil.copyfile(src, out)
        print(f"ok (sem costura): {out}")
        return out
    lay = detect_layout(src, cfg["swap"])
    w = a.width or default_width(lay)
    out = out_path(src, a.out, ".jpg")
    graph = f"{lay.pre};[sbs]{v360(cfg, w, 'lanczos')}[o]"
    run(["ffmpeg", "-hide_banner", "-y", *input_args(lay), "-filter_complex", graph,
         "-map", "[o]", "-frames:v", "1", "-q:v", str(a.quality), str(out)])
    tag_photo(src, out, *dims(w))
    print(f"ok: {out}  ({lay.describe()})")
    return out


def cmd_video(src: Path, cfg: dict, a: argparse.Namespace) -> Path:
    need("ffmpeg")
    trim: list[str] = []
    if a.start is not None:
        trim += ["-ss", str(a.start)]
    if a.duration is not None:
        trim += ["-t", str(a.duration)]
    if a.raw:
        out = out_path(src, a.out, ".mp4", "_dualfisheye")
        run(["ffmpeg", "-hide_banner", "-y", "-i", str(src), *trim, "-map", "0:v:0", "-map", "0:a:0?",
             "-c", "copy", "-movflags", "+faststart", str(out)])
        print(f"ok (sem costura): {out}")
        return out
    lay = detect_layout(src, cfg["swap"])
    w = a.width or default_width(lay)
    out = out_path(src, a.out, ".mp4")
    graph = f"{lay.pre};[sbs]{v360(cfg, w, a.interp)},format=yuv420p[o]"
    codec = ["-c:v", "libx265", "-tag:v", "hvc1"] if a.codec == "h265" else ["-c:v", "libx264"]
    run(["ffmpeg", "-hide_banner", "-y", *input_args(lay), *trim, "-filter_complex", graph,
         "-map", "[o]", "-map", "0:a:0?", *codec, "-preset", a.preset, "-crf", str(a.crf),
         "-c:a", "aac", "-b:a", "192k", "-map_metadata", "0", "-movflags", "+faststart",
         str(out)], quiet=not a.verbose)
    tag_video(out)
    print(f"ok: {out}  ({lay.describe()})")
    return out


def cmd_frames(src: Path, cfg: dict, a: argparse.Namespace) -> None:
    need("ffmpeg")
    lay = detect_layout(src, cfg["swap"])
    w = a.width or default_width(lay)
    d = Path(a.out) if a.out else src.parent / f"{src.stem}_frames"
    d.mkdir(parents=True, exist_ok=True)
    graph = f"{lay.pre};[sbs]fps=1/{a.every},{v360(cfg, w, 'cubic')}[o]"
    pattern = d / f"{src.stem}_%04d.jpg"
    run(["ffmpeg", "-hide_banner", "-y", *input_args(lay), "-filter_complex", graph,
         "-map", "[o]", "-q:v", str(a.quality), str(pattern)], quiet=not a.verbose)
    files = sorted(d.glob(f"{src.stem}_*.jpg"))
    for f in files:
        tag_photo(src, f, *dims(w))
    print(f"ok: {len(files)} frames em {d}")


def cmd_calibrate(src: Path, cfg: dict, a: argparse.Namespace) -> None:
    need("ffmpeg")
    fovs = [float(x) for x in a.fovs.split(",")]
    lay = detect_layout(src, cfg["swap"])
    seek = a.at if src.suffix.lower() in VIDEO_EXT else None
    w = 2048
    n = len(fovs)
    parts = [f"{lay.pre};[sbs]split={n}" + "".join(f"[s{i}]" for i in range(n))]
    labels = []
    for i, fov in enumerate(fovs):
        c = dict(cfg, fov=fov)
        txt = f"fov={fov:g}"
        draw = (f",drawtext=fontfile={FONT}:text='{txt}':x=20:y=20:fontsize=48:"
                f"fontcolor=yellow:box=1:boxcolor=black@0.6") if os.path.exists(FONT) else ""
        parts.append(f"[s{i}]{v360(c, w, 'cubic')}{draw}[c{i}]")
        labels.append(f"[c{i}]")
    parts.append("".join(labels) + f"vstack=inputs={n}[o]" if n > 1 else "[c0]null[o]")
    out = Path(a.out) if a.out else src.parent / f"{src.stem}_calibracao.jpg"
    run(["ffmpeg", "-hide_banner", "-y", *input_args(lay, seek), "-filter_complex", ";".join(parts),
         "-map", "[o]", "-frames:v", "1", "-q:v", "3", str(out)])
    print(f"ok: {out}  (de cima para baixo: fov {', '.join(f'{f:g}' for f in fovs)}; "
          f"yaw={cfg['yaw']} pitch={cfg['pitch']} roll={cfg['roll']} swap={cfg['swap']})")


def cmd_info(src: Path, cfg: dict, a: argparse.Namespace) -> None:
    info = probe(src)
    for s in info.get("streams", []):
        extra = f" {s.get('width')}x{s.get('height')}" if s.get("codec_type") == "video" else ""
        print(f"stream {s['index']}: {s.get('codec_type')} {s.get('codec_name')}{extra}")
    dur = info.get("format", {}).get("duration")
    if dur:
        print(f"duração: {float(dur):.1f}s")
    try:
        print("layout: " + detect_layout(src, cfg["swap"]).describe())
    except SystemExit:
        pass
    print("config atual: " + json.dumps(cfg))


def cmd_config(a: argparse.Namespace) -> None:
    cfg = load_config()
    for k in ("fov", "yaw", "pitch", "roll"):
        v = getattr(a, k)
        if v is not None:
            cfg[k] = v
    if a.swap is not None:
        cfg["swap"] = a.swap == "on"
    if a.reset:
        cfg = dict(DEFAULTS)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2) + "\n")
    print(f"salvo em {CONFIG_PATH}: {json.dumps(cfg)}")


# ------------------------------------------------------------------- main
def expand(paths: list[str], exts: set[str]) -> list[Path]:
    found: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            found += sorted(f for f in p.rglob("*") if f.suffix.lower() in exts)
        elif p.exists():
            found.append(p)
        else:
            die(f"arquivo não encontrado: {p}")
    # *_10_* files are consumed together with their *_00_* partner.
    return [f for f in found if not ("_10_" in f.name and f.with_name(f.name.replace("_10_", "_00_", 1)).exists())]


def main() -> None:
    ap = argparse.ArgumentParser(description="Insta360 .insp/.insv -> JPG/MP4 equiretangular (ffmpeg v360).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def lens_opts(p: argparse.ArgumentParser) -> None:
        p.add_argument("--fov", type=float, help="FOV de cada lente (graus); padrão do config")
        p.add_argument("--yaw", type=float)
        p.add_argument("--pitch", type=float)
        p.add_argument("--roll", type=float)
        p.add_argument("--swap", action="store_true", default=None, help="troca as lentes de lado")
        p.add_argument("-o", "--out", help="pasta (ou arquivo, no calibrate) de saída")
        p.add_argument("-v", "--verbose", action="store_true")

    p = sub.add_parser("photo", help=".insp -> .jpg equiretangular")
    p.add_argument("inputs", nargs="+")
    lens_opts(p)
    p.add_argument("--width", type=int, help="largura da saída (altura = metade)")
    p.add_argument("--quality", type=int, default=2, help="qualidade JPEG 2 (melhor) a 31")
    p.add_argument("--raw", action="store_true", help="só copia para .jpg, sem costurar")

    p = sub.add_parser("video", help=".insv -> .mp4 equiretangular")
    p.add_argument("inputs", nargs="+")
    lens_opts(p)
    p.add_argument("--width", type=int, help="largura da saída (ex.: 5760, 3840)")
    p.add_argument("--codec", choices=["h264", "h265"], default="h264")
    p.add_argument("--crf", type=int, default=18)
    p.add_argument("--preset", default="medium")
    p.add_argument("--interp", default="linear", choices=["near", "linear", "cubic", "lanczos"])
    p.add_argument("--start", type=float, help="início (s)")
    p.add_argument("--duration", type=float, help="duração (s)")
    p.add_argument("--raw", action="store_true", help="só remuxa para .mp4, sem costurar")

    p = sub.add_parser("frames", help=".insv -> JPGs equiretangulares a cada N segundos")
    p.add_argument("inputs", nargs="+")
    lens_opts(p)
    p.add_argument("--every", type=float, default=2.0)
    p.add_argument("--width", type=int)
    p.add_argument("--quality", type=int, default=2)

    p = sub.add_parser("calibrate", help="gera comparação de FOVs para escolher o melhor")
    p.add_argument("inputs", nargs=1)
    lens_opts(p)
    p.add_argument("--fovs", default="185,190,195,200,205")
    p.add_argument("--at", type=float, default=1.0, help="segundo do vídeo a usar")

    p = sub.add_parser("info", help="mostra streams e layout detectado")
    p.add_argument("inputs", nargs="+")
    lens_opts(p)

    p = sub.add_parser("config", help="salva valores padrão de calibração")
    p.add_argument("--fov", type=float)
    p.add_argument("--yaw", type=float)
    p.add_argument("--pitch", type=float)
    p.add_argument("--roll", type=float)
    p.add_argument("--swap", choices=["on", "off"])
    p.add_argument("--reset", action="store_true")

    a = ap.parse_args()
    if a.cmd == "config":
        cmd_config(a)
        return

    cfg = load_config()
    for k in ("fov", "yaw", "pitch", "roll"):
        if getattr(a, k, None) is not None:
            cfg[k] = getattr(a, k)
    if getattr(a, "swap", None):
        cfg["swap"] = not cfg["swap"]

    exts = {"photo": PHOTO_EXT, "video": VIDEO_EXT, "frames": VIDEO_EXT,
            "calibrate": PHOTO_EXT | VIDEO_EXT, "info": PHOTO_EXT | VIDEO_EXT}[a.cmd]
    files = expand(a.inputs, exts)
    if not files:
        die("nenhum arquivo .insp/.insv encontrado.")
    fn = {"photo": cmd_photo, "video": cmd_video, "frames": cmd_frames,
          "calibrate": cmd_calibrate, "info": cmd_info}[a.cmd]
    for f in files:
        fn(f, cfg, a)


if __name__ == "__main__":
    main()
