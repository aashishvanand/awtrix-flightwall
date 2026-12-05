import os
import sys
import glob
import argparse
import numpy as np
from PIL import Image, ImageEnhance, ImageFilter

INPUT_FOLDER = "./tailfin"       # folder of source .webp tail logos, named by IATA code
OUTPUT_FOLDER = "./icons"        # where the converted 8x8 .gif files go
MODES = ("emblem", "fin", "tight")


def _check_mode(mode):
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}, got {mode!r}")


def _check_size(size):
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        raise ValueError(f"size must be a positive integer, got {size!r}")


def erode(a, k):
    """Square k x k min filter with edge replication -- byte-identical to
    PIL's ImageFilter.MinFilter(k), but separable (rows, then columns) with
    window doubling, so ~15x faster on the ~3000px sources."""
    r = k // 2
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (r, r)
        windows = {1: np.pad(a, pad, mode="edge")}  # width -> min over that many cells
        w = 1
        while w * 2 <= k:
            prev = windows[w]
            n = prev.shape[axis] - w
            windows[w * 2] = np.minimum(np.take(prev, np.arange(n), axis=axis),
                                        np.take(prev, np.arange(w, w + n), axis=axis))
            w *= 2
        # Cover k cells with the binary decomposition of k.
        out, off, rem, size = None, 0, k, a.shape[axis]
        for w in sorted(windows, reverse=True):
            if rem >= w:
                part = np.take(windows[w], np.arange(off, off + size), axis=axis)
                out = part if out is None else np.minimum(out, part)
                off += w
                rem -= w
        a = out
    return a


def convert(path, out_path, mode="emblem", size=8):
    """Converts a source tail logo (.webp) into an NxN GIF icon at out_path."""
    _check_size(size)
    render(prepare(path, mode), out_path, size)


def has_transparent_background(alpha, min_fraction=0.02):
    """True when a meaningful share of the image -- and its border -- is
    transparent, i.e. the logo sits on transparency rather than on white."""
    transparent = alpha <= 15
    border = np.concatenate([transparent[0], transparent[-1], transparent[:, 0], transparent[:, -1]])
    return transparent.mean() >= min_fraction and border.mean() >= 0.5


def prepare(path, mode="emblem", alpha_aware=True):
    """
    Crops a source tail logo (.webp) and flattens it onto black. The result
    is size-independent: render() it at every icon size instead of
    re-cropping the full-resolution source for each one.

    Modes:
      - 'emblem': Smart emblem focus (default). Zooms into the actual logo mark inside the tailfin,
                  making symbols (birds, cranes, flags, kapok flowers) large and legible on the display.
      - 'fin':    Smart tailfin. Preserves the full tailfin shape while trimming empty margins and centering.
      - 'tight':  Strict bounding box crop of non-transparent content.

    alpha_aware: on a source with a transparent background, every opaque
    pixel is content -- white parts of the logo included. Only a source
    without transparency (logo on solid white) uses the near-white test to
    find the background. False restores the old "opaque and not near-white"
    rule everywhere.
    """
    _check_mode(mode)
    img = Image.open(path).convert("RGBA")
    arr = np.array(img)
    alpha = arr[:, :, 3]
    rgb = arr[:, :, :3]

    # 1. Base content bounding box
    nonwhite = np.any(rgb < 245, axis=2)
    if alpha_aware and has_transparent_background(alpha):
        content = alpha > 15
    else:
        content = (alpha > 15) & nonwhite
    ys, xs = np.where(content)
    if len(xs) == 0:
        bbox = (0, 0, img.width, img.height)
    else:
        pad = 1
        bbox = (
            int(max(xs.min() - pad, 0)),
            int(max(ys.min() - pad, 0)),
            int(min(xs.max() + pad, img.width)),
            int(min(ys.max() + pad, img.height)),
        )
    cropped = img.crop(bbox)

    # 2. Smart detail/emblem crop if in emblem or fin mode
    if mode in ("emblem", "fin") and cropped.width > 20 and cropped.height > 20:
        c_arr = np.array(cropped)
        c_rgb = c_arr[:, :, :3]
        c_alpha = c_arr[:, :, 3]

        gray = Image.fromarray(c_rgb).convert("L")
        edges = np.array(gray.filter(ImageFilter.FIND_EDGES))
        
        # Erode inner alpha mask to ignore outer boundary of fin against transparent background
        erosion_px = 19 if mode == "emblem" else 15
        inner_alpha = erode(c_alpha, erosion_px) > 150
        detail_edges = np.where(inner_alpha, edges, 0)

        e_ys, e_xs = np.where(detail_edges > 20)
        if len(e_xs) > 30:
            d_min_x, d_max_x = e_xs.min(), e_xs.max()
            d_min_y, d_max_y = e_ys.min(), e_ys.max()

            padding_ratio = 0.08 if mode == "emblem" else 0.15
            px = max(2, int((d_max_x - d_min_x) * padding_ratio))
            py = max(2, int((d_max_y - d_min_y) * padding_ratio))

            crop_box = (
                max(0, d_min_x - px),
                max(0, d_min_y - py),
                min(cropped.width, d_max_x + px + 1),
                min(cropped.height, d_max_y + py + 1),
            )
            cropped = cropped.crop(crop_box)

    # 3. Composite onto pure black background (AWTRIX display standard)
    black_bg = Image.new("RGBA", cropped.size, (0, 0, 0, 255))
    return Image.alpha_composite(black_bg, cropped).convert("RGB")


def render(flat, out_path, size=8):
    """Scales a prepare()d logo to a size x size GIF (path or file object)."""
    _check_size(size)
    # 4. Aspect-ratio preserving target dimensions (fit within size x size max)
    w, h = flat.size
    scale = min(size / w, size / h)
    target_w = max(1, int(round(w * scale)))
    target_h = max(1, int(round(h * scale)))

    # 5. Pre-scaling contrast, color saturation boost & edge sharpening
    flat = ImageEnhance.Color(flat).enhance(1.9)
    flat = ImageEnhance.Contrast(flat).enhance(1.4)
    flat = flat.filter(ImageFilter.UnsharpMask(radius=2.2, percent=190, threshold=2))

    # 6. Multi-stage downscaling (High-res -> 32x32 intermediate -> UnsharpMask -> 8x8 target)
    mid = flat.resize((target_w * 4, target_h * 4), Image.Resampling.LANCZOS)
    mid = mid.filter(ImageFilter.UnsharpMask(radius=1.1, percent=150, threshold=1))
    small = mid.resize((target_w, target_h), Image.Resampling.BOX)

    # 7. Canvas centering on size x size black canvas
    canvas = Image.new("RGB", (size, size), (0, 0, 0))
    ox = (size - target_w) // 2
    oy = (size - target_h) // 2
    canvas.paste(small, (ox, oy))

    # 8. Final contrast polish
    canvas = ImageEnhance.Contrast(canvas).enhance(1.2)

    # 9. Clean palette quantization WITHOUT dithering (prevents noisy pixel dots on 8x8 LED matrix)
    final_img = canvas.convert("P", palette=Image.ADAPTIVE, colors=256, dither=Image.Dither.NONE)
    final_img.save(out_path, "GIF")


def main():
    parser = argparse.ArgumentParser(description="Convert tailfin logos to 8x8 AWTRIX icons.")
    parser.add_argument("--mode", choices=MODES, default="emblem",
                        help="Cropping mode: 'emblem' (zoomed logo mark, default), 'fin' (full tailfin), 'tight' (tight crop)")
    parser.add_argument("--input", default=INPUT_FOLDER, help="Input directory containing .webp files")
    parser.add_argument("--output", default=OUTPUT_FOLDER, help="Output directory for generated .gif icons")
    parser.add_argument("--size", type=int, default=8, help="Target icon size in pixels (square), default 8")
    parser.add_argument("--allow-empty", action="store_true", help="Exit 0 when the input folder has no .webp files")
    args = parser.parse_args()
    if args.size < 1:
        parser.error("--size must be at least 1")

    sources = sorted(glob.glob(os.path.join(args.input, "*.webp")))
    if not sources:
        print(f"No .webp files in {args.input}")
        return 0 if args.allow_empty else 1
    os.makedirs(args.output, exist_ok=True)
    suffix = "_logo" if args.size == 8 else f"_logo{args.size}"
    print(f"Starting batch conversion (Mode: {args.mode}, Size: {args.size}x{args.size})...")
    converted, failed = 0, []
    for path in sources:
        filename = os.path.basename(path)
        iata = os.path.splitext(filename)[0].lower()
        out_path = os.path.join(args.output, f"{iata}{suffix}.gif")
        try:
            convert(path, out_path, mode=args.mode, size=args.size)
            print(f"OK  {filename} -> {os.path.basename(out_path)}")
            converted += 1
        except Exception as e:
            print(f"FAIL {filename}: {e}", file=sys.stderr)
            failed.append(filename)
    print(f"Done! Converted {converted} icons into {args.output}"
          + (f"; {len(failed)} failed: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

