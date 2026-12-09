from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageEnhance, ImageOps

Image.MAX_IMAGE_PIXELS = 40_000_000

PRESETS = {
    'natural': {'name': '自然原色', 'contrast': 1.0, 'saturation': 1.0, 'warmth': 0, 'fade': 0},
    'soft_daylight': {'name': '柔和日光', 'contrast': .9, 'saturation': .88, 'warmth': .025, 'fade': .025},
    'warm_film': {'name': '暖调胶片', 'contrast': 1.08, 'saturation': .86, 'warmth': .065, 'fade': .035},
    'cinema': {'name': '冷调电影', 'contrast': 1.14, 'saturation': .78, 'warmth': -.045, 'fade': .015},
    'monochrome': {'name': '黑白纪实', 'contrast': 1.18, 'saturation': 0, 'warmth': 0, 'fade': .012},
}


def open_rgb(path: Path) -> Image.Image:
    with Image.open(path) as source:
        source.load()
        return ImageOps.exif_transpose(source).convert('RGB')


def analyze(path: Path) -> dict:
    with Image.open(path) as source:
        width, height = source.size
        raw_exif = source.getexif()
        tags = {271: 'make', 272: 'model', 33434: 'shutter', 33437: 'aperture',
                34855: 'iso', 37386: 'focal_length', 42036: 'lens', 36867: 'captured_at'}
        exif = {}
        # Exposure and lens live in the Exif IFD on many cameras, not the root.
        all_tags = dict(raw_exif)
        try:
            all_tags.update(raw_exif.get_ifd(0x8769))
        except (KeyError, TypeError, ValueError):
            pass
        for tag, name in tags.items():
            if tag in all_tags:
                value = all_tags[tag]
                exif[name] = str(value)[:200] if not isinstance(value, (int, float)) else value
    image = open_rgb(path)
    image.thumbnail((640, 640))
    rgb = np.asarray(image, dtype=np.float32) / 255
    luma = rgb @ np.array([.2126, .7152, .0722], dtype=np.float32)
    sharpness = float((np.diff(luma, axis=0) ** 2).mean() + (np.diff(luma, axis=1) ** 2).mean())
    mean, std = float(luma.mean()), float(luma.std())
    high, low = float((luma > .985).mean()), float((luma < .015).mean())
    # Diagnostic signal only: this is not a learned aesthetic or focus-lock score.
    technical = round(max(0, min(100, 90 - high * 120 - low * 35 - abs(mean - .48) * 45)))
    warnings = []
    if high > .03:
        warnings.append('高光可能溢出，可考虑降低曝光或改变光线。')
    if mean < .16:
        warnings.append('画面整体偏暗；请结合拍摄意图判断。')
    if sharpness < .00015:
        warnings.append('细节变化较少，可能失焦，也可能是浅景深或低纹理场景。')
    hist = np.histogram(luma, bins=64, range=(0, 1))[0]
    return {'width': width, 'height': height, 'exif': exif,
            'brightness': round(mean, 4), 'contrast': round(std, 4),
            'clipped_highlights': round(high, 4), 'crushed_shadows': round(low, 4),
            'edge_energy': round(sharpness, 6), 'technical_score': technical,
            'score_kind': '曝光统计参考，不代表审美评分或对焦确认',
            'rgb_mean': rgb.mean(axis=(0, 1)).round(5).tolist(),
            'rgb_std': rgb.std(axis=(0, 1)).round(5).tolist(),
            'histogram': hist.tolist(), 'warnings': warnings}


def grade(source: Path, output: Path, preset: str = 'natural', strength: float = .7,
          reference: Path | None = None, custom: dict | None = None) -> dict:
    if not 0 <= strength <= 1:
        raise ValueError('风格强度必须在 0–1 之间。')
    if preset not in PRESETS and custom is None:
        raise ValueError('不存在的风格。')
    original = open_rgb(source)
    params = custom or PRESETS[preset]
    image = ImageEnhance.Contrast(original).enhance(params.get('contrast', 1))
    image = ImageEnhance.Color(image).enhance(params.get('saturation', 1))
    rgb = np.asarray(image, dtype=np.float32) / 255
    warmth, fade = params.get('warmth', 0), params.get('fade', 0)
    rgb[:, :, 0] += warmth
    rgb[:, :, 2] -= warmth
    rgb = np.clip(rgb * (1 - fade * 2) + fade, 0, 1)
    if reference:
        target = open_rgb(reference)
        target.thumbnail((640, 640))
        target_rgb = np.asarray(target, dtype=np.float32) / 255
        mean, std = rgb.mean(axis=(0, 1)), np.maximum(rgb.std(axis=(0, 1)), .02)
        target_mean, target_std = target_rgb.mean(axis=(0, 1)), target_rgb.std(axis=(0, 1))
        # Bounded per-channel moment matching: color only, never geometry/content replication.
        ratio = np.clip(target_std / std, .65, 1.5)
        rgb = np.clip((rgb - mean) * ratio + target_mean, 0, 1)
    styled = Image.fromarray((rgb * 255).astype(np.uint8))
    Image.blend(original, styled, strength).save(output, quality=95, subsampling=0,
                                                exif=original.info.get('exif', b''))
    return {'preset': preset, 'strength': strength, 'reference_color_match': reference is not None,
            'method': '有界色彩统计匹配与确定性调色；不复制参考图构图、光线或内容'}
